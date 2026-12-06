"""공개 주소·호출 한도·리다이렉트·응답 크기를 검사하는 GET 전송."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import time
from dataclasses import replace
from urllib.parse import urlsplit

import httpx

from .file_data import _decode_file, _file_format
from .document_text import document_signature, document_error, extract_document
from .models import CallLimits, PublicApiError, PublicApiResult
from .selection import RowSelection
from .spec import OperationInfo, is_file_download_url


_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
_REQUEST_HEADERS = {
    "accept": "application/json, application/xml;q=0.9, text/plain;q=0.8, */*;q=0.5",
    "user-agent": "dataportal-publicapi/1",
}


def _is_public_address(raw: str) -> bool:
    """공인 IP일 때만 True. 사설·루프백·링크로컬·예약·멀티캐스트는 거절한다."""
    try:
        address = ipaddress.ip_address(raw.split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    tunnelled = getattr(address, "sixtofour", None)
    if tunnelled is not None:
        address = tunnelled
    if address.is_private or address.is_loopback or address.is_link_local:
        return False
    if address.is_reserved or address.is_multicast or address.is_unspecified:
        return False
    return address.is_global


def _location(url: str) -> str:
    """오류에 넣어도 되는 주소. 쿼리 문자열은 통째로 버린다(키가 그 안에 있다)."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}" if parts.netloc else url


class _HttpReader:
    @staticmethod
    def _check_deadline(deadline: float) -> None:
        if time.monotonic() >= deadline:
            raise PublicApiError("호출 기한이 만료되어 요청을 보내지 않았습니다(미수신).", cause="timeout")

    async def _wait_slot(self, deadline: float) -> float | None:
        """분당 한도의 빈 자리를 잡는다. 기다린 초를 돌려주고, 기한까지 자리가 없으면 None이다."""
        started = time.monotonic()
        while True:
            # 기한이 이미 지났으면 자리를 잡지 않는다(잡고 나서 기한 뒤에 보내지 않게).
            if time.monotonic() >= deadline:
                return None
            try:
                self._reserve_slot()
                return time.monotonic() - started
            except PublicApiError:
                if time.monotonic() >= deadline:
                    return None
                await asyncio.sleep(1.0)

    def _reserve_slot(self) -> None:
        now = time.monotonic()
        while self._call_times and now - self._call_times[0] >= 60.0:
            self._call_times.popleft()
        if len(self._call_times) >= self.limits.calls_per_minute:
            raise PublicApiError(
                f"분당 호출 한도({self.limits.calls_per_minute}회)를 넘어 호출하지 않았습니다."
            )
        shared = self._shared_window
        if shared is not None and shared.full(now):
            raise PublicApiError(
                f"서버 전체의 분당 호출 한도({shared.calls_per_minute}회)를 넘어 호출하지 않았습니다."
            )
        self._call_times.append(now)
        if shared is not None:
            shared.add(now)

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                timeout=self.limits.timeout_seconds, follow_redirects=False, trust_env=False
            )
        return self._http

    async def aclose(self) -> None:
        if documents := getattr(self, '_response_documents', None):
            await documents.aclose()
        if exports := getattr(self, "_result_exports", None):
            exports.close()
        if self._portal_pdf is not None:
            await self._portal_pdf.aclose()
        if self._owns_client and self._http is not None:
            await self._http.aclose()
            self._http = None

    async def _require_public_host(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise PublicApiError(f"공개 http(s) 주소가 아니라 호출하지 않았습니다: {_location(url)}")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(
                parts.hostname, port, type=socket.SOCK_STREAM
            )
        except (OSError, UnicodeError, ValueError) as exc:
            raise PublicApiError(
                f"호스트 이름을 해석하지 못해 호출하지 않았습니다: {parts.hostname}"
            ) from exc
        addresses = [str(info[4][0]) for info in infos]
        if not addresses or not all(_is_public_address(address) for address in addresses):
            raise PublicApiError(
                f"사설·루프백·링크로컬·예약 주소로는 호출하지 않습니다: {parts.hostname}"
            )

    async def _fetch_response(
        self, service_id: str, operation: OperationInfo, url: str, selection: RowSelection | None,
        requests: list[int],
        *, deadline: float, cache_key: str | None = None, document_range=None,
    ) -> PublicApiResult:
        if self._seoul.handles(operation):
            return await self._seoul.fetch(service_id, operation, url, selection, requests, deadline, cache_key)
        limits = self.limits
        client = self._client()
        location = url
        for hop in range(limits.max_redirects + 1):
            self._check_deadline(deadline)
            await self._require_public_host(location)
            self._check_deadline(deadline)
            request = client.build_request(
                "GET", location, headers=_REQUEST_HEADERS, timeout=limits.timeout_seconds
            )
            try:
                self._check_deadline(deadline)
                if self._before_request is not None:
                    await self._before_request()
                    self._check_deadline(deadline)
                requests[0] += 1
                response = await client.send(request, stream=True, follow_redirects=False)
            except httpx.TimeoutException:
                result = self._failed(
                    service_id, operation, 0, "",
                    f"제공기관이 {limits.timeout_seconds:g}초 안에 응답하지 않았습니다(시간 초과).",
                )
                result.summary["failure_cause"] = "timeout"
                return result
            except httpx.HTTPError as exc:
                return self._failed(
                    service_id, operation, 0, "", f"공공 API에 연결하지 못했습니다: {self._mask(str(exc))}"
                )
            try:
                status = response.status_code
                content_type = response.headers.get("content-type", "")
                if status in _REDIRECT_CODES:
                    target = response.headers.get("location", "")
                    if not target:
                        return self._failed(
                            service_id,
                            operation,
                            status,
                            content_type,
                            "이동 위치가 없는 리다이렉트 응답입니다.",
                        )
                    if hop >= limits.max_redirects:
                        break
                    location = str(httpx.URL(location).join(target))
                    if operation.agency_key_param or operation.key_param:
                        original = urlsplit(url)
                        redirected = urlsplit(location)
                        if (redirected.scheme != 'https' or redirected.hostname != original.hostname
                                or redirected.port not in (None, 443)
                                or redirected.username is not None or redirected.password is not None):
                            return self._failed(service_id, operation, status, content_type,
                                                '키가 있는 요청은 다른 호스트·비보안 주소·별도 포트·사용자정보가 있는 주소로 이동하지 않습니다.')
                        location = self._build_url(replace(operation, url=location), {})
                    if is_file_download_url(operation.url) and not is_file_download_url(location):
                        return self._failed(
                            service_id,
                            operation,
                            status,
                            content_type,
                            "파일 다운로드가 허용되지 않은 주소로 이동해 중단했습니다.",
                        )
                    continue
                try:
                    body, oversized = await self._read_body(response, limits, file_download=is_file_download_url(operation.url))
                except httpx.TimeoutException:
                    result = self._failed(service_id, operation, status, content_type,
                                          "기관 응답 본문을 읽는 중 시간 상한을 넘었습니다.")
                    result.summary["failure_cause"] = "timeout"
                    return result
                except httpx.TransportError:
                    result = self._failed(service_id, operation, status, content_type,
                                          "기관 응답 본문을 읽는 중 연결이 끊기거나 전송에 실패했습니다.")
                    result.summary["failure_cause"] = "provider"
                    return result
                except httpx.DecodingError:
                    result = self._failed(service_id, operation, status, content_type,
                                          "기관 응답의 압축 본문을 해석하지 못했습니다.")
                    result.summary["failure_cause"] = "parse"
                    return result
            finally:
                await response.aclose()
            file_download = is_file_download_url(operation.url)
            if oversized and not file_download:
                result = self._failed(
                    service_id,
                    operation,
                    status,
                    content_type,
                    f"응답이 {limits.max_response_bytes}바이트 제한을 넘어 중단했습니다.",
                )
                result.summary["failure_cause"] = "too_large"
                result.summary["max_response_bytes"] = limits.max_response_bytes
                return result
            decode_errors = 0
            document = None
            if file_download:
                if not body:
                    result = self._failed(service_id, operation, status, content_type, "포털이 빈 파일을 돌려줌(0바이트).")
                    result.summary["failure_cause"] = "empty_file"
                    return result
                if document_signature(bytes(body[:8])):
                    pdf_key = None
                    if body.startswith(b'%PDF-') and not oversized:
                        pdf_key = self._portal_pdf.key(service_id, operation, url)
                        self._portal_pdf.put(pdf_key, bytes(body), status, content_type)
                        if document_range:
                            return await self._portal_pdf.read(pdf_key, service_id, operation, selection, document_range)
                        if selection and len(selection.match) == 1 and selection.match[0][0].lower() == 'content':
                            return await self._portal_pdf.read(pdf_key, service_id, operation, selection, (None, 5, False))
                    elif document_range and not body.startswith(b'%PDF-'):
                        raise PublicApiError("PDF 쪽 범위는 PDF 파일에만 쓸 수 있습니다.")
                    parsed_document = ({"error": "size_limit"} if oversized else await extract_document(
                        bytes(body), limits, timeout=min(limits.document_timeout_seconds, max(0.001, deadline - time.monotonic()))))
                    if oversized:
                        length = response.headers.get("content-length", "")
                        known = length.isdigit() and not response.headers.get("content-encoding") and int(length) > len(body)
                        parsed_document.update(actual_bytes=int(length) if known else len(body) + 1,
                                               size_is_lower_bound=not known)
                    if parsed_document.get("error"):
                        if pdf_key is not None:
                            self._portal_pdf.pdf.entries[pdf_key]['full_error'] = parsed_document['error']
                            return self._portal_pdf.failure(pdf_key, service_id, operation)
                        return document_error(self, service_id, operation, status, content_type, parsed_document)
                    from .document_text import clean_document_pages
                    pages = clean_document_pages(self, parsed_document.pop("pages"))
                    if pdf_key is not None:
                        entry = self._portal_pdf.pdf.entries[pdf_key]
                        entry.update(pages=dict(enumerate(pages, 1)), total=len(pages), chars=sum(map(len, pages)))
                    text = json.dumps(pages, ensure_ascii=False)
                    document = parsed_document
                    file_download = False
                else:
                    if document_range:
                        raise PublicApiError("PDF 쪽 범위는 PDF 파일에만 쓸 수 있습니다.")
                    found = _file_format(bytes(body[:2048]))
                    if found:
                        return self._failed(
                            service_id, operation, status, content_type,
                            f"이 파일데이터는 CSV가 아니라 {found} 파일이라 행으로 읽을 수 없습니다.",
                        )
                    file_body = bytes(body)
                    if oversized and file_body.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] not in (b"{", b"[", b"<"):
                        file_body = self._drop_partial_csv_line(file_body)
                    decoded, decode_errors = _decode_file(file_body)
                    if decoded is None:
                        return self._failed(
                            service_id, operation, status, content_type,
                            f"파일 인코딩을 판별하지 못했습니다(utf-8·cp949가 아니고 깨진 글자 {decode_errors}개). "
                            "깨진 글자를 값으로 내지 않습니다.",
                        )
                    text = self._mask(decoded)
            else:
                charset = response.charset_encoding or "utf-8"
                text = self._mask(bytes(body).decode(charset, errors="replace"))
            from datetime import datetime, timezone
            import hashlib
            from .service_key import redact_response_urls
            received_at = datetime.now(timezone.utc).isoformat()
            safe_url, _ = redact_response_urls(self._mask(str(url)))
            source_request_sha256 = hashlib.sha256(safe_url.encode("utf-8")).hexdigest()
            result = self._interpret(
                service_id,
                operation,
                status,
                content_type,
                text,
                file_download=file_download,
                partial_file=oversized,
                decode_errors=decode_errors,
                selection=selection,
                document=document,
                received_at=received_at,
                source_request_sha256=source_request_sha256,
            )
            if cache_key and self._response_cache is not None and result.ok and not oversized:
                self._response_cache.put(cache_key, {'status': status, 'content_type': content_type, 'text': text,
                    'file_download': file_download, 'partial_file': oversized, 'decode_errors': decode_errors,
                    'received_at': received_at, 'source_request_sha256': source_request_sha256,
                    **({'document': document} if document is not None else {})})
            return result
        return self._failed(
            service_id, operation, 0, "", f"리다이렉트가 {limits.max_redirects}회를 넘어 중단했습니다."
        )

    async def _read_body(self, response: httpx.Response, limits: CallLimits, *, file_download=False) -> tuple[bytearray, bool]:
        body = bytearray()
        cap = limits.max_file_bytes if file_download else limits.max_response_bytes
        chunk_size = min(64 * 1024, max(64, cap))
        async for chunk in response.aiter_bytes(chunk_size=chunk_size):
            if not body and file_download and document_signature(chunk[:8]):
                cap = limits.max_document_bytes
            remaining = cap - len(body)
            if len(chunk) > remaining:
                body.extend(chunk[:remaining])
                return body, True
            body.extend(chunk)
            if len(body) == cap:
                content_length = response.headers.get("content-length", "")
                if content_length.isdigit() and int(content_length) > len(body):
                    return body, True
                # 정확히 상한인 응답도 스트림 끝을 확인해야 완전한 문서로 센다.
        return body, False
