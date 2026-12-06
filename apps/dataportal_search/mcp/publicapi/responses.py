"""받은 본문을 해석하고 행 선택·요약·미리보기를 만든다."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from typing import Any
from xml.etree import ElementTree

from .file_data import _clean_file_cells, _drop_partial_csv_line, _file_records, _json_integer
from .models import CallLimits, PublicApiResult, _ResponseRejected
from .readable_text import _readable_values
from .records import normalize_name_value_rows, select_rows, row_total_count, row_collection, _envelope_total, _provider_error, _provider_status, _records, _schema_envelopes
from .response_collections import separate_collections
from .selection import RowSelection, _field_names, _nested_paths, _parent_aliases
from .spec import OperationInfo, is_gateway_url
from .summaries import _summarize_for, _summary_rows
from .service_key import redact_response_urls
from .platform_policy import head_row_status, mark_preview


_HTML_PAGE = re.compile(r"\s*(?:<!doctype\s+html|<html[\s>])", re.IGNORECASE)
# 기관 키를 거절한 문구. 명세에 키 인자가 빠진 기관 API(KIPRIS accessKey)를 키 없이 부르면 이렇게 답한다.
_AGENCY_KEY_REFUSAL = re.compile(r"(?:access|api|auth|service|crtfc)[ _]?key|인증\s*키", re.IGNORECASE)
# DTD·엔티티 선언은 파일과 내부망을 읽을 수 있어 거절한다.
_XML_DECLARATION = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)", re.IGNORECASE)


def _content_kind(content_type: str, text: str) -> str:
    lowered = content_type.lower()
    if "json" in lowered:
        return "json"
    if "xml" in lowered:
        return "xml"
    head = text.lstrip()[:1]
    if head in ("{", "["):
        return "json"
    if head == "<":
        return "xml"
    return "text"


def _size_label(size: int) -> str:
    return f"{size // (1024 * 1024)}MB" if size % (1024 * 1024) == 0 else f"{size:,}바이트"


def _local_name(tag: Any) -> str:
    name = str(tag)
    return name.rsplit("}", 1)[-1] if name.startswith("{") else name


def _element_data(element: ElementTree.Element, depth: int, limits: CallLimits) -> Any:
    children = list(element)
    if depth >= limits.max_depth or (not children and not element.attrib):
        return (element.text or "").strip()
    result: dict[str, Any] = {}
    for child in children:
        name = _local_name(child.tag)
        value = _element_data(child, depth + 1, limits)
        if name in result:
            existing = result[name]
            if isinstance(existing, list):
                existing.append(value)
            else:
                result[name] = [existing, value]
        else:
            result[name] = value
    child_names = set(result)
    for key, value in element.attrib.items():
        name = _local_name(key)
        name = f"@{name}" if name in child_names else name
        if name in result:
            previous = result[name]
            result[name] = [*previous, value] if isinstance(previous, list) else [previous, value]
        else:
            result[name] = value
    text = "".join([element.text or "", *(child.tail or "" for child in children)]).strip()
    if text:
        result["#text"] = text
    return result


def _xml_to_data(text: str, limits: CallLimits) -> Any:
    if _XML_DECLARATION.search(text):
        raise _ResponseRejected("DTD·엔티티 선언이 있는 XML 응답은 해석하지 않습니다.")
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise _ResponseRejected("XML 응답을 해석하지 못했습니다.") from exc
    return {_local_name(root.tag): _element_data(root, 0, limits)}


def _shrink(value: Any, limits: CallLimits) -> tuple[Any, bool]:
    """사람과 모델이 읽을 만한 크기로 자른다. 자른 사실은 ``truncated``로 알린다."""
    cut = False

    def walk(node: Any, depth: int) -> Any:
        nonlocal cut
        if depth >= limits.max_depth:
            cut = True
            return None
        if isinstance(node, str):
            if len(node) > limits.max_string_chars:
                cut = True
                return node[: limits.max_string_chars]
            return node
        if isinstance(node, list):
            if len(node) > limits.max_list_items:
                cut = True
                node = node[: limits.max_list_items]
            return [walk(item, depth + 1) for item in node]
        if isinstance(node, dict):
            return {str(key): walk(item, depth + 1) for key, item in node.items()}
        return node

    return walk(value, 0), cut


def _head(text: str, limit: int = 160) -> str:
    """해석하지 못한 응답의 앞부분. 원인(HTML 오류 화면, 잘린 본문)을 보이게 한다. 키는 이미 가렸다."""
    return " ".join(text.split())[:limit] or "(빈 응답)"


def _preview(data: Any, limit: int) -> str:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2, default=str)
    return text[:limit]


class _ResponseReader:
    _drop_partial_csv_line = staticmethod(_drop_partial_csv_line)
    _file_records = staticmethod(_file_records)

    def _interpret(
        self,
        service_id: str,
        operation: OperationInfo,
        status: int,
        content_type: str,
        text: str,
        *,
        file_download: bool = False,
        partial_file: bool = False,
        decode_errors: int = 0,
        selection: RowSelection | None = None,
        document: dict | None = None,
        document_clean: bool = False,
        received_at: str = "",
        source_request_sha256: str = "",
    ) -> PublicApiResult:
        if document is not None:
            from .document_text import interpret_document
            return interpret_document(self, service_id, operation, status, content_type, text, document, selection)
        # 파싱 실패·HTML 오류도 출력 전에 가린다. 정상 본문은 파싱 뒤 검사해 escape된 URL도 읽는다.
        safe_text, raw_redactions = redact_response_urls(text, count_masked=True)
        from datetime import datetime, timezone
        receipt = {"sha256": hashlib.sha256(self._mask(safe_text).encode("utf-8")).hexdigest(),
                   "basis": "masked_received_text_utf8", "received_at": received_at or datetime.now(timezone.utc).isoformat(),
                   "request_sha256": source_request_sha256}

        def failed_response(error, *, cause=None):
            result = self._failed(service_id, operation, status, content_type, error)
            if cause:
                result.summary["failure_cause"] = cause
            if raw_redactions:
                result.summary["redacted_url_values"] = raw_redactions
            return result

        # 파일은 Content-Type을 믿지 않고 본문 앞 글자로 CSV·JSON·XML을 가린다.
        kind = _content_kind("" if file_download else content_type, text)
        if _HTML_PAGE.match(text):
            # 데이터 대신 점검·오류 화면을 준 경우다. XML로 읽히더라도 자료가 아니다.
            return failed_response(
                f"기관이 데이터가 아니라 HTML 페이지(점검·오류 화면)를 돌려줬습니다. 응답 앞부분: {_head(safe_text)}",
            )
        if file_download and partial_file and kind != "text":
            # 잘린 JSON·XML은 끝이 없어 읽을 수 없다. CSV만 마지막 온전한 줄까지 읽는다.
            return failed_response(
                f"파일이 {_size_label(self.limits.max_file_bytes)}를 넘어 잘렸고 {kind.upper()} 파일은 잘린 채로 읽을 수 없습니다.",
            )
        parsed: Any
        if file_download and kind != "xml":
            parsed = self._file_records(text, kind)
        elif kind == "json":
            try:
                # 문자열 안의 줄바꿈·탭을 그대로 보내는 기관이 있다.
                parsed = json.loads(text, strict=False, parse_int=_json_integer)
            except ValueError:
                # JSON을 달라 해도 XML을 주는 기관이 있다(15084303 getCondBrtcCd3). XML로 한 번 더 읽는다.
                try:
                    parsed = _xml_to_data(text, self.limits)
                except _ResponseRejected:
                    return failed_response(
                        f"JSON 응답을 해석하지 못했습니다. 응답 앞부분: {_head(safe_text)}", cause="parse",
                    )
        elif kind == "xml":
            try:
                parsed = _xml_to_data(text, self.limits)
            except _ResponseRejected as exc:
                return failed_response(f"{exc} 응답 앞부분: {_head(safe_text)}", cause="parse")
        else:
            parsed = text
        parsed, redactions = redact_response_urls(parsed, count_masked=True)
        markup: set[str] = set()
        markup_notes: set[str] = set()
        # XML의 표준 엔티티는 파서에서 한 번 풀었다.
        if not document_clean:
            parsed = _clean_file_cells(parsed, entities=kind != "xml") if file_download else _readable_values(parsed, markup, notes=markup_notes)
        # 원 열 이름을 보존한다. 공백 별칭은 selection에서 유일할 때만 해석한다.
        parsed, extra_redactions = redact_response_urls(parsed)
        redactions += extra_redactions
        parsed, ambiguous_rows = normalize_name_value_rows(parsed)

        envelopes = _schema_envelopes(parsed, operation.response_paths, operation.total_fields)
        metadata, collection_notes = separate_collections(parsed, operation.collection_roles,
                                                         operation.measures, operation.non_measures)
        envelopes |= metadata
        verdict, provider_result = _provider_status(parsed, envelopes)
        platform_status = head_row_status(parsed)
        declared_cause = operation.call_policy.result_codes.get(str((platform_status or {}).get('CODE') or ''))
        if declared_cause:
            provider_result = {key: str(platform_status[key]) for key in ('CODE', 'MESSAGE') if key in platform_status}
            verdict = 'no_data' if declared_cause == 'no_data' else 'failed'
        portal = ""
        failed: dict = {"provider_result": provider_result}
        if declared_cause:
            failed['failure_cause'] = declared_cause
        if redactions:
            failed["redacted_url_values"] = redactions
        if verdict == "failed":
            gateway = is_gateway_url(operation.url)
            portal = self._mask(_provider_error(provider_result, gateway))
            if not gateway and _AGENCY_KEY_REFUSAL.search(" ".join(provider_result.values())):
                # 키 인자가 명세에 없어 키 없이 보낸 기관 API다. data.go.kr 활용신청으로 풀리지 않는다.
                failed["agency_key_refused"] = True
        elif verdict == "ok" and isinstance(parsed, dict) and "OpenAPI_ServiceResponse" in parsed:
            portal = "공공데이터포털이 서비스 오류 응답을 돌려줬습니다."
        if portal:
            return PublicApiResult(
                service_id, operation.operation_id, False, status, content_type, None, portal, False, portal, failed,
            )
        selection = replace(selection or RowSelection(), date_fields=operation.dates)
        records = [] if ambiguous_rows else _records(parsed, envelopes)
        collection = row_collection(parsed, operation.response_paths, operation.collection_roles)
        control_total = _envelope_total(parsed, operation.total_fields, envelopes)
        if verdict == 'no_data':
            control_total = 0
        row_total = row_total_count(records, operation.total_fields, control_total)
        if row_total:
            control_total = row_total.get("value")
        selection, parents = _parent_aliases(selection, records)
        missing = selection.unknown_fields(records) if selection else []
        page_mark = hashlib.sha256(
            json.dumps(records[0], ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest() if records else ""
        if ambiguous_rows:
            rows, scanned = [], 0
            summary_rows = []
        else:
            summary_rows = _summary_rows(records, selection, operation) if selection.fields else None
            parsed, rows, scanned = select_rows(parsed, selection, envelopes)
            summary_rows = rows if summary_rows is None else summary_rows
        data, shrunk = _shrink(parsed, self.limits)
        preview = _preview(data, self.limits.max_preview_chars)
        envelope = str(control_total if control_total is not None else "").replace(",", "")
        overview = _summarize_for(parsed, operation, records=summary_rows,
                                  complete=not operation.sample_preview and not (envelope.isdigit() and int(envelope) > scanned), envelopes=envelopes,
                                  collections=collection_notes)
        if row_total:
            overview["row_total_count"] = row_total
            overview.pop("total_count", None)
            if control_total is not None:
                overview["total_count"] = str(control_total)
        if collection_notes:
            overview["response_collections"] = collection_notes
            if envelope and any(note["role"] == "column_labels" for note in collection_notes):
                overview["total_count_note"] = "기관 전체 건수에 열 설명이 포함되는지는 미확인입니다. 업무행 건수는 rows·scanned_rows를 보세요."
        if redactions:
            overview["redacted_url_values"] = redactions
        if ambiguous_rows:
            overview["row_structure"] = True
            overview["note"] = "이름·값 열의 짝이 모호하여 행 구조를 읽지 못했습니다. 응답 구조와 명세 경로를 확인하세요."
        if provider_result:
            overview["provider_result"] = provider_result
        overview["scanned_rows"] = scanned
        overview["row_collection"] = collection
        total = str(overview.get("total_count", "")).replace(",", "")
        if total.isdigit() and int(total) > scanned:
            # 한 쪽(page)만 받았다. 거른 결과가 전부라고 말하지 않게 남은 수를 알린다.
            overview["unscanned_rows"] = int(total) - scanned
            overview["note"] = f"전체 {total}건 중 {scanned}건만 받았습니다. 쪽 인자로 나머지를 받으세요."
            if not scanned:
                overview.pop("unscanned_rows", None)
                if collection["empty"] and not ambiguous_rows:
                    overview["empty_page"] = True
                    overview["note"] = "자료 목록 경로를 읽었으나 빈 배열입니다. 기관 전체건수와 현재 쪽 응답이 맞는지, 쪽 인자가 수용됐는지는 미확인입니다."
                else:
                    overview["row_structure"] = True
                    overview["note"] = "기관이 양의 전체 건수를 알렸지만 행 구조를 읽지 못했습니다. 응답 구조와 명세 경로를 확인하세요."
        if file_download and partial_file:
            # 앞부분만 받았다. 받은 행 수를 전체 건수로 내면 모델이 파일 전체로 읽는다.
            overview.pop("total_count", None)
            overview["partial_file"] = True
            whole = operation.file_info.get("total_rows")
            count_note = f"{scanned}행을 받았고 현재 전체 행 수는 미확인입니다."
            if whole is not None:
                overview["file_screen_total_rows"] = whole
                overview["file_count_source"] = "portal_screen_at_collection"
            if whole is not None and whole < scanned:
                overview["file_total_mismatch"] = {"screen_rows": whole, "observed_min_rows": scanned}
                count_note = (f"수집 당시 화면 행 수는 {whole}행이나 실제로는 최소 {scanned}행을 받았습니다. "
                              "화면값과 관측이 불일치하며 현재 전체 행 수는 미확인입니다.")
            elif whole is not None:
                overview["file_total_rows"] = whole
                count_note = f"화면 기준 전체 {whole}행 중 앞 {scanned}행을 받았습니다(수집 당시 화면값)."
            overview["file_count_note"] = count_note
            overview["note"] = (
                f"파일이 {_size_label(self.limits.max_file_bytes)}를 넘어 앞 {_size_label(self.limits.max_file_bytes)}"
                f"만 읽었습니다. {count_note} 나머지 행은 보지 못했습니다."
            )
        elif file_download:
            # 파일은 쪽 없이 한 번에 받는다. 건수는 거르기 전 행 수다(거른 뒤 수는 rows).
            overview["total_count"] = str(scanned)
        if operation.sample_preview:
            mark_preview(overview, operation.call_policy.keyless_preview_rows)
        if decode_errors:
            # 인코딩이 맞지 않는 바이트를 바꾼 글자 수다. 그 칸의 값은 원본과 다를 수 있다.
            overview["decode_errors"] = decode_errors
        if markup - {""}:
            # 편집기 HTML(태그·주석·서식)을 걷어 낸 글로 낸 필드. 길이·hash는 그 글 기준이다.
            overview["markup_fields"] = sorted(markup - {""})[:10]
            if markup_notes:
                overview["markup_notes"] = sorted(markup_notes)
        if selection:
            overview["selection"] = selection.describe()
            if parents:
                # 펼친 열 이름으로 준 fields는 그 최상위 필드 전체를 고른 것이다. 바꾼 사실을 숨기지 않는다.
                overview["selection"]["fields_parent"] = parents
        regions = [{"param": row["name"], **row["semantic"]} for row in operation.params
                   if (row.get("semantic") or {}).get("kind") == "region"]
        if regions:
            overview["region_params"] = regions
        if selection.watch and (watched := selection.watched(records)) is not None and not ambiguous_rows:
            overview["watched_values"] = watched
        if selection.match and not rows:
            observed = selection.observed(records)
            if observed:
                overview["observed_values"] = observed
        if missing:
            overview["unknown_fields"] = missing
            overview["response_fields"] = _field_names(records)
            nested = _nested_paths(records, missing)
            if nested:
                # 행 안의 목록·객체 아래에 같은 끝 이름이 있다. 고르지는 않고 후보로만 알린다(부모 이름을 fields에 준다).
                overview["nested_candidates"] = nested
        error = "" if status < 400 else f"공공 API가 HTTP {status}로 응답했습니다."
        if not error and not document_clean:
            from ..response_documents import ResponseDocuments
            if getattr(self, '_response_documents', None) is None:
                self._response_documents = ResponseDocuments()
            self._response_documents.observe(receipt, records)
        # match 진단이 요청 값을 되풀이할 때도 응답의 URL 비밀값을 다시 드러내지 않는다.
        overview, _ = redact_response_urls(overview)
        return PublicApiResult(
            service_id,
            operation.operation_id,
            not error,
            status,
            content_type,
            data,
            preview,
            shrunk or len(preview) >= self.limits.max_preview_chars,
            error,
            overview,
            rows,
            page_mark,
            summary_rows=summary_rows,
            observed_fields=tuple(_field_names(records)),
            source_receipts=(receipt,),
        )

    def _failed(
        self, service_id: str, operation: OperationInfo, status: int, content_type: str, error: str
    ) -> PublicApiResult:
        safe, redactions = redact_response_urls(self._mask(error))
        return PublicApiResult(
            service_id, operation.operation_id, False, status, content_type, None, safe, False, safe,
            {"redacted_url_values": redactions} if redactions else {},
        )
