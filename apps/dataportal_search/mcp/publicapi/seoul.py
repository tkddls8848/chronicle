"""승인된 서울 예외만 처리한다. 경로 키·호스트·로그·명세·일일 비용의 경계는 이 파일이다."""
from __future__ import annotations

import hashlib
import asyncio
import json
import logging
import re
import threading
import time
import unicodedata
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qs, quote, unquote, urlsplit
from xml.etree import ElementTree

import httpx

from ... import config
from .models import PublicApiError
from .response_cache import ResponseCache
from .spec import OperationInfo, Paging

ORIGIN = "http://openapi.seoul.go.kr:8088"
HOST = urlsplit(ORIGIN).hostname
SPEC_SERVICE = "SearchOpenAPIIOValueService"
DEFAULT_WINDOW = 100
_NAME = re.compile(r"[A-Za-z0-9_]{1,64}\Z", re.ASCII)
_OA = re.compile(r"OA-[0-9]{1,7}\Z", re.ASCII)
_LOG_LOCK = threading.RLock()


def enabled():
    return config.seoul_openapi_enabled()


def next_step(cause, *, missing_key=False, no_spec=False, agency_url=""):
    command = f"python -m dataportal_search.mcp.key set --host {HOST} --parameter KEY"
    if cause == "agency_key":
        return (f"서울 키가 없습니다. 자기 터미널에서 {command}로 일반 키를 저장하세요." if missing_key else
                f"저장한 서울 키를 확인하고 필요하면 재발급한 뒤 자기 터미널에서 {command}로 다시 저장하세요.")
    if cause == "limit":
        return "UTC 날짜가 바뀐 뒤 다시 부르거나 NARA_DATAPORTAL_SEOUL_DAILY_REQUESTS 상한·일일 장부 상태를 확인하세요."
    if cause == "spec_parse":
        return "서울 명세 응답을 받았지만 해석하지 못했습니다. 기관 명세의 서비스명·인자 순서·전체 건수를 확인하세요."
    if cause in {"timeout", "provider"}:
        return "서울 제공기관 응답을 받지 못했습니다. 잠시 뒤 다시 시도하세요."
    if cause == "no_data" and no_spec:
        from .service_key import redact_response_urls
        url = redact_response_urls(agency_url)[0] if agency_url else ""
        return "이 데이터셋은 OpenAPI가 없으니 기관 주소에서 제공 여부를 확인하세요." + (" " + url if url else "")
    if cause == "no_data":
        return "조회 조건에 맞는 자료가 없습니다. list_operations의 범위·선택 인자를 확인하세요."
    return "list_operations의 범위·인자를 확인하세요."


def dataset_id(sid, detail):
    if not str(sid).startswith("fileData_csv:") or not isinstance(detail, dict):
        return None
    info = detail.get("file_info")
    if not isinstance(info, dict) or info.get("delivery") != "agency":
        return None
    url = info.get("agency_url")
    if not isinstance(url, str) or any(ord(c) < 33 for c in url) or unicodedata.normalize("NFKC", url) != url:
        return None
    try:
        parts = urlsplit(url)
        if (parts.hostname != "data.seoul.go.kr" or parts.scheme not in {"http", "https"}
                or parts.username or parts.password or parts.fragment
                or parts.port not in (None, 80 if parts.scheme == "http" else 443)):
            return None
        path = re.fullmatch(r"/dataList/(OA-[0-9]{1,7})/[A-Z]/[0-9]/datasetView\.do", parts.path)
        values = parse_qs(parts.query).get("infId", [])
        value = path[1] if path else values[0] if parts.path == "/dataList/datasetView.do" and len(values) == 1 else ""
        return value if _OA.fullmatch(value) else None
    except ValueError:
        return None


def _segment(value):
    value = str(value)
    decoded = unquote(value)
    if (not value.strip() or len(value) > 256 or unicodedata.normalize("NFKC", value) != value or decoded != value
            or ".." in value or any(c in value for c in "/\\?#@")
            or any(unicodedata.category(c).startswith("C") for c in value)):
        raise PublicApiError("선택 인자는 안전한 경로 한 칸이어야 합니다(빈 값·경로 문자 불가).")
    return quote(value, safe="")


def decode_response(body, service):
    """기관의 설명 문장은 쓰지 않는다. HTTP 200의 JSON·XML 오류 코드를 같은 부류로 좁힌다."""
    try:
        payload = json.loads(body)
        block = payload.get(service) if isinstance(payload, dict) else None
        if isinstance(payload, dict) and service not in payload:
            candidates = [v for v in payload.values() if isinstance(v, dict) and ("RESULT" in v or "row" in v)]
            block = candidates[0] if len(candidates) == 1 else None
        result = (block or payload).get("RESULT", {}) if isinstance(block or payload, dict) else {}
        result = result if isinstance(result, dict) else {}
        code = str(result.get("CODE") or "")
    except (ValueError, UnicodeError, RecursionError):
        if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
            raise PublicApiError("서울 응답 XML 선언을 허용하지 않습니다.", cause="provider") from None
        try:
            xml = ElementTree.fromstring(body)
            envelope = xml if xml.tag == service else xml.find(service)
            if envelope is None:
                candidates = ([xml] if xml.find("RESULT") is not None or xml.find("row") is not None else
                              [v for v in xml if v.find("RESULT") is not None or v.find("row") is not None])
                envelope = candidates[0] if len(candidates) == 1 else None
            code = envelope.findtext("RESULT/CODE") if envelope is not None else (xml.findtext("CODE") if xml.tag == "RESULT" else "")
            total = envelope.findtext("list_total_count") or "" if envelope is not None else ""
            block = {"list_total_count":int(total), "row":[{node.tag:"".join(node.itertext()) for node in row}
                     for row in envelope.findall("row")]} if code == "INFO-000" and total.isascii() and total.isdigit() else None
        except (ElementTree.ParseError, ValueError):
            code, block = "", None
    if code != "INFO-000":
        cause = ("agency_key" if code == "INFO-100" else "no_data" if code == "INFO-200" else
                 "request" if re.fullmatch(r"ERROR-3[0-9]{2}", code) else "provider")
        label = code if re.fullmatch(r"(?:INFO|ERROR)-[0-9]{3}", code or "") else "응답 해석 실패"
        raise PublicApiError("서울 OpenAPI: " + label, cause=cause)
    if not isinstance(block, dict) or not isinstance(block.get("row"), list) or any(not isinstance(r, dict) for r in block["row"]):
        raise PublicApiError("서울 응답의 행 목록을 읽지 못했습니다.", cause="provider")
    total = block.get("list_total_count")
    if isinstance(total, str) and total.isascii() and total.isdigit():
        total = int(total)
    if type(total) is not int or total < len(block["row"]):
        raise PublicApiError("서울 응답의 전체 건수를 확인하지 못했습니다.", cause="provider")
    return {service: {"list_total_count": total, "row": block["row"]}}


class _LogMask(logging.Filter):
    def __init__(self):
        super().__init__()
        self.values = ()

    def mask(self, text):
        for value in self.values:
            text = text.replace(value, "(인증키)")
        return text

    def filter(self, record):
        try:
            record.msg, record.args = self.mask(record.getMessage()), ()
            if record.exc_info:
                record.exc_text = self.mask(logging.Formatter().formatException(record.exc_info))
                record.exc_info = None
            elif record.exc_text:
                record.exc_text = self.mask(record.exc_text)
            if record.stack_info:
                record.stack_info = self.mask(record.stack_info)
        except Exception:
            record.msg, record.args = "서울 HTTP 로그를 안전하게 조립하지 못했습니다.", ()
            record.exc_info = record.exc_text = record.stack_info = None
        return True


_LOG_MASK = _LogMask()


def mask_logs(values):
    # 끝난 요청의 늦은 로그와 겹친 요청도 가린다. 필터는 제거하지 않고 이전 키도 보존한다.
    with _LOG_LOCK:
        expanded = set(_LOG_MASK.values)
        for value in values:
            encoded = quote(value, safe="")
            expanded.update((value, encoded, re.sub(r"%[0-9A-F]{2}", lambda m:m[0].lower(), encoded), unquote(value),
                             json.dumps(value, ensure_ascii=True)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1]))
        _LOG_MASK.values = tuple(sorted((v for v in expanded if v), key=len, reverse=True))
        names = {"httpx", "httpcore", "httpcore.connection", "httpcore.http11", "httpcore.http2",
                 "httpcore.proxy", "httpcore.socks", *logging.Logger.manager.loggerDict}
        for name in names:
            if name == "httpx" or name.startswith(("httpx.", "httpcore.")) or name == "httpcore":
                logger = logging.getLogger(name)
                if _LOG_MASK not in logger.filters:
                    logger.addFilter(_LOG_MASK)


class SeoulOpenAPI:
    def __init__(self, owner):
        self.owner = owner
        self.specs = {}
        self.missing = {}
        self.cache = ResponseCache()
        self.key = None
        self.lock = asyncio.Lock()

    @staticmethod
    def handles(op):
        return bool(enabled() and _OA.fullmatch(str(op.file_info.get("seoul_dataset", "")))
                    and op.url.startswith(ORIGIN + "/(인증키)/json/"))

    def _key(self):
        if not enabled():
            raise PublicApiError("서울 OpenAPI 연결이 꺼져 있습니다.", cause="agency_key")
        resolver = self.owner._agency_key_resolver
        try:
            value = resolver(HOST, "KEY") if resolver else ""
        except Exception:
            raise self._key_error("서울 기관키 파일을 읽지 못했습니다.") from None
        if not isinstance(value, str) or not value:
            raise self._key_error("서울 기관키가 없어 전송하지 않았습니다.", missing=True)
        # 키도 경로 한 칸이다. 키의 구분자를 인코딩하되 경로 이동·제어 문자는 저장 실수로 거절한다.
        if any(c in value for c in "/\\?#@") or ".." in value or any(c.isspace() or unicodedata.category(c).startswith("C") for c in value):
            raise self._key_error("서울 키의 형식이 올바르지 않습니다.")
        self.owner._masks = tuple(dict.fromkeys((*self.owner._masks, *self.owner._mask_variants(value))))
        mask_logs((value, self.owner._service_key or ""))
        self.owner._masks = tuple(dict.fromkeys((*self.owner._masks, *_LOG_MASK.values)))
        if self.key != value:
            self.specs.clear()
            self.missing.clear()
            self.cache = ResponseCache()
            self.key = value
        return value

    @staticmethod
    def _key_error(message, *, missing=False):
        refused = PublicApiError(message, cause="agency_key")
        refused.key_host, refused.key_param = HOST, "KEY"
        refused.seoul_openapi, refused.seoul_key_missing = True, missing
        return refused

    def _reserve(self):
        try:
            self._reserve_file()
        except OSError:
            raise PublicApiError("서울 일일 장부를 잠그거나 쓰지 못해 전송하지 않았습니다.", cause="limit") from None

    def _reserve_file(self):
        from ..experience import ExperienceStore
        root = config.seoul_budget_dir()
        store = ExperienceStore(root)
        with store.locked():
            path = root / "daily.json"
            try:
                book = json.loads(path.read_bytes())
                if not isinstance(book, dict) or type(book.get("used")) is not int or book["used"] < 0:
                    raise ValueError()
            except FileNotFoundError:
                book = {}
            except (OSError, ValueError):
                raise PublicApiError("서울 일일 장부를 읽지 못해 전송하지 않았습니다.", cause="limit") from None
            day = datetime.now(timezone.utc).date().isoformat()
            used = book.get("used", 0) if book.get("day") == day else 0
            if used >= config.seoul_daily_requests():
                raise PublicApiError("서울 일일 요청 상한에 도달했습니다.", cause="limit")
            store.write(path, {"day": day, "used": used + 1})

    async def _request(self, service, start, end, extras, *, wait=False, deadline=None, requests=None):
        key = self._key()
        if not _NAME.fullmatch(service) or not 1 <= start <= end or end - start + 1 > 1000:
            raise PublicApiError("서울 서비스명·요청 범위가 올바르지 않습니다.")
        extras = [_segment(unquote(value)) for value in extras]
        tail = "/".join(["json", service, str(start), str(end), *extras])
        deadline = deadline or time.monotonic() + 45
        self.owner._check_deadline(deadline)
        await self.owner._require_public_host(ORIGIN)
        if wait:
            if await self.owner._wait_slot(deadline) is None:
                raise PublicApiError("서울 요청의 분당 대기 기한이 만료됐습니다.", cause="timeout")
        self.owner._check_deadline(deadline)
        client = self.owner._client()
        mask_logs(())
        request = client.build_request("GET", ORIGIN + "/" + quote(key, safe="") + "/" + tail,
                                       headers={"accept": "application/json"}, timeout=self.owner.limits.timeout_seconds)
        if self.owner._before_request:
            await self.owner._before_request()
        self._reserve()
        if requests is not None:
            requests[0] += 1
        response = None
        try:
            response = await client.send(request, stream=True, follow_redirects=False)
            if 300 <= response.status_code < 400:
                raise PublicApiError("서울 리다이렉트는 같은 호스트도 따르지 않습니다.", cause="provider")
            if response.status_code != 200:
                raise PublicApiError("서울 제공기관 HTTP 오류입니다.", cause="provider")
            body, oversized = await self.owner._read_body(response, self.owner.limits)
            if oversized:
                raise PublicApiError("서울 응답이 1MB 수신 상한을 넘었습니다. 행 범위를 줄이세요.", cause="too_large")
            text = self.owner._mask(bytes(body).decode("utf-8", errors="replace"))
            return decode_response(text.encode("utf-8"), service)
        except PublicApiError:
            raise
        except httpx.TimeoutException:
            raise PublicApiError("서울 제공기관 응답 시간 초과입니다.", cause="timeout") from None
        except httpx.HTTPError:
            raise PublicApiError("서울 제공기관 전송에 실패했습니다.", cause="provider") from None
        except Exception:
            raise PublicApiError("서울 응답 처리에 실패했습니다.", cause="provider") from None
        finally:
            if response is not None:
                try:
                    await response.aclose()
                except Exception:
                    pass

    async def listing(self, sid, detail):
        dataset = dataset_id(sid, detail) if enabled() else None
        if not dataset:
            return None
        base = self._operation("seoul_openapi", dataset, (), ())
        try:
            self._key()
        except PublicApiError as exc:
            if exc.cause == "agency_key":
                return [base], {"cause":"agency_key", "message":str(exc), "seoul_openapi":True,
                                "next":next_step("agency_key", missing_key=getattr(exc,"seoul_key_missing",False))}
            raise
        async with self.lock:
            if dataset in self.missing:
                return [], self.missing[dataset]
            if dataset not in self.specs:
                try:
                    raw = await self._request(SPEC_SERVICE, 1, 1000, [_segment(dataset)], wait=True)
                    block = raw[SPEC_SERVICE]
                    if block["list_total_count"] != len(block["row"]):
                        raise PublicApiError("서울 명세를 전량 읽지 못해 연산을 만들지 않았습니다.", cause="spec_parse")
                    services = {}
                    for row in block["row"]:
                        name = row.get("API_SERVICE_NM")
                        if row.get("INF_ID") != dataset or not isinstance(name, str) or not _NAME.fullmatch(name):
                            continue
                        services.setdefault(name, []).append(row)
                    operations = []
                    for name, rows in sorted(services.items()):
                        params, outputs = [], []
                        for row in rows:
                            column = row.get("COL_ENG_NM")
                            if not isinstance(column, str) or not _NAME.fullmatch(column):
                                continue
                            if row.get("PTYPE_NM") == "요청인자":
                                if column in {"KEY", "TYPE", "SERVICE", "START_INDEX", "END_INDEX"}:
                                    continue
                                try:
                                    order = Decimal(str(row["V_ORDER"]))
                                    if not order.is_finite() or order != order.to_integral_value() or order <= 5:
                                        raise ValueError()
                                except (KeyError, ValueError, TypeError, InvalidOperation):
                                    raise PublicApiError("서울 선택 인자의 순서를 확인하지 못했습니다.", cause="spec_parse") from None
                                params.append({"name": column, "order": int(order), "required": "필수" in str(row.get("REQ_VALTYPE", "")),
                                               "description": self.owner._mask(" · ".join(dict.fromkeys(str(row.get(k) or "") for k in ("COL_KOR_NM","COL_EXP") if row.get(k))))[:300]})
                            else:
                                outputs.append({"name": column, "description": self.owner._mask(" · ".join(dict.fromkeys(str(row.get(k) or "") for k in ("COL_KOR_NM","COL_EXP") if row.get(k))))[:300]})
                        params.sort(key=lambda p:p["order"])
                        if len({p["order"] for p in params}) != len(params) or len({p["name"] for p in params}) != len(params):
                            raise PublicApiError("서울 선택 인자의 순서가 모호합니다.", cause="spec_parse")
                        operations.append(self._operation(name, dataset, params, outputs))
                    if not operations:
                        raise PublicApiError("서울 명세에 안전한 서비스 이름이 없습니다.", cause="spec_parse")
                    if len(self.specs) >= 64:
                        self.specs.pop(next(iter(self.specs)))
                    self.specs[dataset] = operations
                except PublicApiError as exc:
                    if exc.cause == "probe_budget":
                        raise
                    diagnosis = {"cause": exc.cause, "message": str(exc), "seoul_openapi":True,
                                 "next":next_step(exc.cause, no_spec=exc.cause == "no_data",
                                                  agency_url=self.owner._mask(detail["file_info"]["agency_url"]))}
                    if exc.cause == "no_data":
                        self.missing[dataset] = diagnosis
                    return [], diagnosis
            return self.specs[dataset], None

    def _operation(self, name, dataset, optional, outputs):
        params = ({"name":"START_INDEX", "required":False, "default":"1", "description":"시작 행(1부터)"},
                  {"name":"END_INDEX", "required":False, "default":str(DEFAULT_WINDOW), "description":"끝 행(포함, 창 최대 1000행)"}, *optional)
        return OperationInfo(name, "GET", ORIGIN + "/(인증키)/json/" + name, "서울 열린데이터광장 조회", tuple(params), None,
                             agency_key_param="KEY", response_fields=frozenset(r["name"] for r in outputs),
                             response_paths=(name + ".row",), total_fields=frozenset({"list_total_count"}),
                             paging=Paging(range=("START_INDEX", "END_INDEX")),
                             file_info={"seoul_dataset":dataset, "outputs":list(outputs)})

    def prepare(self, operation, params):
        self._key()
        allowed = {p["name"] for p in operation.params}
        if set(params) - allowed:
            raise PublicApiError("서울 명세에 없는 인자는 보내지 않습니다.")
        try:
            start = int(params.get("START_INDEX", 1))
            end = int(params.get("END_INDEX", start + DEFAULT_WINDOW - 1))
        except (ValueError, TypeError):
            raise PublicApiError("서울 행 범위는 양의 정수입니다.") from None
        if not 1 <= start <= end or end - start + 1 > 1000:
            raise PublicApiError("서울 요청 창은 1~1000행입니다.")
        values = {"START_INDEX":str(start), "END_INDEX":str(end)}
        absent = False
        for p in operation.params[2:]:
            if p["name"] not in params:
                absent = True
                if p["required"]:
                    raise PublicApiError("서울 명세의 필수 선택 인자가 없습니다.")
            else:
                if absent:
                    raise PublicApiError("앞 경로 인자를 생략하고 뒤 인자를 보낼 수 없습니다.")
                _segment(params[p["name"]])
                values[p["name"]] = str(params[p["name"]])
        return operation, values

    def safe_url(self, operation, values):
        extras = [_segment(values[p["name"]]) for p in operation.params[2:] if p["name"] in values]
        return operation.url + "/" + "/".join([values["START_INDEX"], values["END_INDEX"], *extras])

    def stamp(self, result):
        result.summary.update(transport="http", seoul_openapi=True, source_notice="서울특별시 공공데이터")
        return result

    async def cached(self, sid, operation, url, selection, deadline):
        self._key()
        identity = hashlib.sha256(self.owner._mask(url).encode()).hexdigest()
        async with self.cache.lock(identity):
            saved = self.cache.get(identity)
            if saved:
                payload, metadata = saved
                result = self.owner._interpret(sid, operation, 200, "application/json", payload["text"], selection=selection,
                    received_at=payload.get("received_at", metadata["fetched_at"]), source_request_sha256=identity)
                result.summary.update(provider_requests=0, cache=metadata)
                return self.stamp(result)
            return await self.owner._fetch_uncached(sid, operation, url, selection, cache_key=identity, deadline=deadline)

    async def fetch(self, sid, operation, url, selection, requests, deadline, cache_key):
        parts = urlsplit(url)
        tail = parts.path.split("/")[4:]
        try:
            raw = await self._request(operation.operation_id, int(tail[0]), int(tail[1]), tail[2:], deadline=deadline, requests=requests)
            text = json.dumps(raw, ensure_ascii=False)
            from datetime import datetime, timezone
            received_at = datetime.now(timezone.utc).isoformat()
            source_request_sha256 = hashlib.sha256(self.owner._mask(url).encode()).hexdigest()
            result = self.owner._interpret(sid, operation, 200, "application/json", text, selection=selection,
                received_at=received_at, source_request_sha256=source_request_sha256)
            if result.ok and cache_key:
                self.cache.put(cache_key, {"text":text, "received_at":received_at})
        except PublicApiError as exc:
            if exc.cause == "probe_budget":
                raise
            result = self.owner._failed(sid, operation, 0, "", str(exc))
            result.summary["failure_cause"] = exc.cause
            if getattr(exc, "seoul_key_missing", False):
                result.summary["seoul_key_missing"] = True
        return self.stamp(result)

    async def more(self, sid, operation, values, selection, first, max_pages, fill_stop, deadline):
        # 먼저 거르면 일치 0행을 빈 쪽으로 오해한다. 원본 행을 공통 해석기에 한 번 넘긴다.
        from .call_cache import _merged_cache
        from .selection import RowSelection
        from .summaries import _summarize_for
        if not first.ok:
            return self.stamp(first)
        start = int(values["START_INDEX"])
        size = int(values["END_INDEX"]) - start + 1
        rows, scanned, requests, pages = list(first.rows), int(first.summary.get("scanned_rows", 0)), first.summary.get("provider_requests", 0), 1
        total = int(first.summary.get("total_count", 0))
        mark = first.page_mark
        diagnosis, attempted = None, 1
        caches, waited = [first.summary.get("cache")], first.waited_seconds
        source_receipts = list(first.source_receipts)
        while pages < max_pages and start - 1 + scanned < total:
            if selection.unknown_match(rows):
                break
            if fill_stop and selection.match and sum(selection.accepts(row) for row in rows) >= self.owner.limits.max_list_items:
                break
            next_start = start + scanned
            following = {**values, "START_INDEX":str(next_start), "END_INDEX":str(next_start + size - 1)}
            attempted += 1
            page = await self.owner._fetch(sid, operation, self.safe_url(operation, following), RowSelection(), deadline=deadline)
            requests += page.summary.get("provider_requests", 0)
            waited += page.waited_seconds
            caches.append(page.summary.get("cache"))
            source_receipts.extend(page.source_receipts)
            got = int(page.summary.get("scanned_rows", 0))
            if not page.ok or not got or page.page_mark == mark:
                diagnosis = {"cause":page.summary.get("failure_cause", "provider"), "message":page.error or "다음 범위가 비었거나 같은 행을 반복해 멈췄습니다."}
                break
            mark = page.page_mark
            rows.extend(page.rows)
            scanned += got
            pages += 1
        text = json.dumps({operation.operation_id:{"list_total_count":total, "row":rows}}, ensure_ascii=False)
        first = self.owner._interpret(sid, operation, 200, "application/json", text, selection=selection)
        remaining = max(0, total - (start - 1) - scanned)
        first.summary.update(_summarize_for(first.summary_rows or first.rows, operation, complete=not diagnosis and not remaining))
        first.summary.update(total_count=str(total), scanned_rows=scanned, provider_requests=requests,
                             pages=pages, attempted_pages=attempted, skipped_rows=start-1)
        first.summary.pop("unscanned_rows", None)
        first.summary.pop("more_possible", None)
        if not first.summary.get("row_structure"):
            first.summary.pop("note", None)
        if remaining:
            first.summary.update(unscanned_rows=remaining, more_possible=True,
                                 note=f"남은 범위는 START_INDEX={start+scanned}부터 END_INDEX와 함께 부르세요.")
        if diagnosis:
            first.summary["scan_diagnosis"] = diagnosis
        if cache := _merged_cache(caches):
            first.summary["cache"] = cache
        if waited >= 1:
            first.summary["waited_seconds"] = round(waited)
        from dataclasses import replace
        return self.stamp(replace(first, waited_seconds=waited, source_receipts=tuple(source_receipts)))
