"""자연어 요청에 맞는 공공데이터포털 API 문서를 찾아 주는 MCP 서버.

Claude Code 같은 MCP 클라이언트의 터미널에서 쓴다. 문서 선택은 여기서 끝난다. 사람과
모델이 고른 뒤 호출까지 해 볼 수 있도록 호출 주소·요청인자·출력값까지 낸다.

검색·상세는 실행 중인 검색 전용 서버(``python -m dataportal_search.server``)의 Search HTTP 계약만 쓴다
(``NARA_DATAPORTAL_SEARCH_URL``). 원문 파일이나 색인을 직접 읽지 않는다.
실제 조회는 읽기 전용 조회기(``publicapi``)를 쓴다. 호출 주소는
Search 상세의 ``endpoints[].url``에서만 고르고, GET만·키 비노출·분당 30회 제한도 그대로다.
외부 상태를 바꾸는 일(활용신청 등)은 하지 않는다.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
import sys
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import httpx
from mcp.server.fastmcp import Context

from ..config import (
    action_enabled, detail_items_enabled, files_url, load_settings, mcp_transport_settings, progress_enabled, search_url,
)
from .doc_types import DOC_TYPES, FILE_API_TYPE, FILE_DATA_TYPES, doc_type_of, is_file_data, page_url
from .file_profiles import project_file_profiles
from .license_ledger import EMPTY_NOTE, LicenseLedger, render_markdown, report_row
from .instructions import PROMPT_GUIDE, LOCAL_KEY_HINT, AGENCY_KEY_HINT, CORE_INSTRUCTIONS
from .document_projection import (
    SEARCH_TOP_K_LIMIT, DEFAULT_TOP_K, DESCRIPTION_LIMIT, CALL_HINT_DOCS, CALL_HINT_OPERATIONS,
    OUTPUT_HINT_FIELDS, OUTPUT_HINT_LIMIT, FIELD_DESCRIPTION_LIMIT, GATEWAY_COMMON_FIELDS, MAX_ENDPOINTS,
    MAX_FIELDS, FILE_API_NOTE, _clip, _dicts, call_status, project_search, compact_operation,
    _CODE_SYSTEM_LABELS, _GRANULARITY_LABELS, _REGION_LEVEL_LABELS, _SIDE_LABELS, _SLICE_LABELS, _EXACT_NOTE,
    ENUM_HINT_VALUES, role_label, output_label, _param_line, call_plan, _UNIT_CODE, unit_scope_notes,
    _TARGET_CODE_DESC, unsourced_code_notes, _gateway_common_params, _bigrams, _overlap, rank_operations,
    _fields, project_license, project_freshness, project_detail, project_operation, key_call_status,
)
from .file_projection import (
    FILE_ROWS_LIMIT, FILE_CELL_LIMIT, TEXT_CHARS_LIMIT, FILE_DEFAULT_ROWS,
    NOT_FILE_DATA, NO_LOCAL_TABLE, NO_LOCAL_TABLE_NO_DOWNLOAD,
    no_local_table_by_extension, FILE_QUERY_OPS, OBSERVED_COLUMNS, OBSERVED_VALUES, project_tables, _cut, prepare_body,
    project_query, query_has_values, quota_diagnosis,
)
from .call_diagnostics import (
    REGISTRATION_ERROR, NO_DATA_HINT, _CAUSES, DISTRICTS_NOTE, KMA_LAND_GRID_NOTE,
    EMPTY_BODY_HINT, EMPTY_HINT, STANDARD_EXACT_HINT, AGENCY_KEY_REFUSED, _PAGE_SIZE_TEXT, _page_size_advice,
    _format_note, _standard_filters, diagnose, _PERIOD_LIMIT_DAYS, _YMD_VALUE, retry_plan, _close_fields,
    _with_summary, _diagnose, KST,
)
from .call_projection import (
    MAX_PREVIEW, MAX_CALL_BYTES, _cell_text, NESTED_COLUMNS_LIMIT, NESTED_ITEMS_LIMIT, _flatten_cell,
    _PAIR_LIST, PAIR_LIST_LIMIT, _pair_list, _flat_row, _content_notes, now_kst, has_values,
)
from .file_document_projection import project_call
from .tools_search import (
    REGION_LOOKUP_LIMIT, REGION_CODE_SYSTEMS, _former_codes, region_code, register_search_tools,
    register_support_tools,
)
from .tools_call import register_call_tool
from .experience import ExperienceStore, attach_experience, all_unregistered
from .tools_file import register_file_tool
from .files_server import FilesServer, FilesServerUnavailable
from .progress import ProgressLedger
from .tool_tracking import TrackedRegistry

SERVER_NAME = "dataportal_search"
REQUEST_TIMEOUT = 30.0


def _search_url() -> str:
    load_settings()
    return search_url()


def _set_status(row: dict[str, Any], status: dict[str, str] | None) -> None:
    if status is None:
        row.pop("call_status", None)
    else:
        row["call_status"] = status


async def attach_call_hints(results: list[dict[str, Any]], query: str = "") -> None:
    """상위 문서에 호출 요약을 붙인다. 연산은 질의에 맞는 것부터 고른다. 하나가 실패해도 검색 결과는 그대로 낸다."""
    from .publicapi.spec import operations_from_detail

    async def hint(row: dict[str, Any], include_calls: bool) -> None:
        try:
            detail = await _SearchDetail().detail(row["service_id"])
        except Exception:  # 상세를 못 읽은 문서는 요약 없이 둔다(get_api_detail로 다시 볼 수 있다).
            return
        operations = rank_operations(operations_from_detail(detail if isinstance(detail, dict) else {}), query)
        if not operations:
            return
        if not include_calls:
            if all_unregistered(row["service_id"], operations):
                row["call_status"] = {"status": "registration_required",
                                      "note": "최근 모든 연산이 활용신청 미등록으로 거절됐습니다."}
            else:
                _set_status(row, key_call_status(row.get("call_status"), operations))
            return
        endpoints = project_detail(detail)["endpoints"]
        by_url = {endpoint["url"]: endpoint["response_fields"] for endpoint in endpoints}
        fallback = endpoints[0]["response_fields"] if endpoints else []
        row["calls"] = [
            compact_operation(op, by_url.get(op.url, fallback)) for op in operations[:CALL_HINT_OPERATIONS]
        ]
        attach_experience(row["service_id"], row["calls"], operations)
        if all_unregistered(row["service_id"], operations):
            row["call_status"] = {"status": "registration_required",
                                  "note": "최근 모든 연산이 활용신청 미등록으로 거절됐습니다."}
        if len(operations) > CALL_HINT_OPERATIONS:
            row["call_count"] = len(operations)
        if row.get("call_status", {}).get("status") != "registration_required":
            # 받은 연산 명세가 색인 요약보다 확실한 근거다. 키 없이 부를 수 있는 연산이 있으면 기관 키 필요를 단정하지 않는다.
            _set_status(row, key_call_status(row.get("call_status"), operations))
        if operations[0].notes:
            row["document_notes"] = dict(operations[0].notes)

    await asyncio.gather(*(hint(row, index < CALL_HINT_DOCS) for index, row in enumerate(results)))


class SearchUnavailable(RuntimeError):
    """실행 중인 검색 서버에 닿지 못했을 때."""


class ServiceNotFound(ValueError):
    """Search에 그 service_id의 문서가 없다."""

    cause = "not_found"


class WrongDocType(ServiceNotFound):
    """그 번호의 문서는 있지만 유형(service_id 앞부분)이 다르다. 정식 service_id를 알린다."""

    cause = "wrong_doc_type"

    def __init__(self, given: str, real: str):
        super().__init__(f"{given} 문서는 없습니다. 문서번호 {real.partition(':')[2]}는 {doc_type_of(real)} 유형입니다."
                         f" service_id를 {real}로 다시 부르세요.")
        self.service_id = real


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=REQUEST_TIMEOUT)


async def _request(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    url = f"{_search_url()}{path}"
    try:
        async with _client() as client:
            response = await client.request(method, url, **kwargs)
    except httpx.TimeoutException as exc:
        # 연결은 됐지만 늦은 것이다. 서버가 꺼진 것과 구별해야 원인을 찾고, 같은 호출을 잠시 뒤 다시 할 수 있다.
        raise SearchUnavailable(
            f"공공데이터 검색 서버({_search_url()})가 {REQUEST_TIMEOUT:.0f}초 안에 응답하지 않았습니다. "
            "서버는 실행 중일 수 있으니 잠시 뒤 같은 호출을 한 번 다시 하세요."
        ) from exc
    except httpx.HTTPError as exc:
        raise SearchUnavailable(
            f"공공데이터 검색 서버({_search_url()})에 연결하지 못했습니다. "
            "검색 서버(`python -m dataportal_search.server`)가 실행 중인지 확인하세요."
        ) from exc
    if response.status_code == 404:
        raise ServiceNotFound("해당 service_id의 문서를 찾지 못했습니다.")
    if response.status_code >= 400:
        raise SearchUnavailable(f"검색 서버가 HTTP {response.status_code}를 돌려줬습니다: {response.text[:200]}")
    payload = response.json()
    return payload if isinstance(payload, dict) else {}


class LocalTableMissing(LookupError):
    """그 문서·표의 로컬 사본이 없다."""


class FilesConnectionLost(SearchUnavailable):
    """파일 서버에 연결하지 못했다. 서버가 그새 내려갔을 수 있어 한 번 다시 띄워 본다."""


# 이 PC의 파일 서버(refinery). 첫 파일 요청에 확인하고, 없으면 따로 띄운다. 여러 MCP가 함께 쓰며 내리는 일은 서버가 스스로 한다.
_files_server = FilesServer()


async def _ensure_files_server() -> None:
    try:
        await _files_server.ensure()
    except FilesServerUnavailable as exc:
        raise SearchUnavailable(str(exc)) from exc


async def _files_once(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    url = f"{files_url()}{path}"
    try:
        async with _client() as client:
            response = await client.request(method, url, **kwargs)
    except httpx.TimeoutException as exc:
        raise SearchUnavailable(
            f"로컬 표 주소({files_url()})가 {REQUEST_TIMEOUT:.0f}초 안에 응답하지 않았습니다. "
            "서버는 실행 중일 수 있으니 잠시 뒤 같은 호출을 한 번 다시 하세요."
        ) from exc
    except httpx.ConnectError as exc:
        raise FilesConnectionLost(
            f"로컬 표 주소({files_url()})에 연결하지 못했습니다. 파일 서버는 MCP가 이 PC에서 자동으로 띄웁니다. "
            "띄우지 못했다면 `python -m dataportal_search.server.files`를 직접 실행해 오류를 확인하세요."
        ) from exc
    except httpx.HTTPError as exc:
        raise SearchUnavailable(f"로컬 표 주소({files_url()})와 통신하지 못했습니다: {type(exc).__name__}") from exc
    detail = ""
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if isinstance(payload, dict):
        detail = str(payload.get("detail") or "")
    if response.status_code == 404:
        raise LocalTableMissing(detail or "로컬 표가 없습니다.")
    if response.status_code in (400, 504):
        raise ValueError(detail or f"로컬 표 질의가 HTTP {response.status_code}로 거절됐습니다.")
    if response.status_code >= 400:
        raise SearchUnavailable(f"로컬 표 주소가 HTTP {response.status_code}를 돌려줬습니다: {response.text[:200]}")
    return payload if isinstance(payload, dict) else {}


async def _files_request(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    """이 PC의 파일 서버 `/data/files`(refinery 로컬 표 질의)만 부른다. 검색 주소와 무관하다."""
    await _ensure_files_server()
    try:
        return await _files_once(method, path, **kwargs)
    except FilesConnectionLost:
        _files_server.forget()
        await _ensure_files_server()
        return await _files_once(method, path, **kwargs)


async def attach_local_tables(detail: dict[str, Any], service_id: str, has_download: bool) -> None:
    """fileData_csv 상세에 refinery 로컬 표 목록을 붙인다. 못 읽어도 상세는 그대로 낸다."""
    from .publicapi.spec import non_tabular_extension

    extension = non_tabular_extension(detail.get("file_info") or {}) if not has_download else ""
    unsupported = no_local_table_by_extension(extension) if extension else None
    try:
        listing = await _files_request("GET", f"/services/{quote(service_id, safe=':')}/tables")
    except LocalTableMissing:
        detail["local_tables"] = []
        detail["local_tables_note"] = (unsupported["message"] + " " + unsupported["next"]) if unsupported else "로컬 표가 없습니다. " + (
            "값은 call_public_api(앞 4MB까지)로 조회합니다." if has_download
            else "호출 가능한 파일 내려받기 연산도 없습니다. 문서 화면에서 파일 제공 여부를 확인하세요."
        )
        return
    except (SearchUnavailable, ValueError) as exc:
        detail["local_tables"] = []
        detail["local_tables_note"] = f"로컬 표를 확인하지 못했습니다: {exc}"
        return
    detail["local_tables"] = project_tables(listing)
    if listing.get("unavailable"):
        detail["local_tables_unavailable"] = listing["unavailable"]
    if detail["local_tables"]:
        detail["local_tables_note"] = "값은 query_file_data로 이 표에서 파일 전량 기준으로 거르고 집계한다(call_public_api는 앞 4MB까지)."
    else:
        reasons = "; ".join(str(row.get("reason")) for row in _dicts(listing.get("unavailable")))
        detail["local_tables_note"] = (unsupported["message"] + " " + unsupported["next"]) if unsupported else f"받은 파일을 표로 만들지 못했습니다: {reasons}"


async def service_detail(service_id: str) -> dict[str, Any]:
    """Search 상세. 번호만 주면 Search가 유형을 붙여 준다. 유형이 틀렸으면 그 번호의 실제 유형을 알린다."""
    sid = service_id.strip()
    try:
        return await _request("GET", f"/services/{quote(sid, safe=':')}")
    except ServiceNotFound as missing:
        api_id = sid.partition(":")[2]
        real = ""
        if api_id.isdigit():
            try:
                real = str((await _request("GET", f"/services/{api_id}")).get("service_id") or "")
            except ServiceNotFound:
                pass
        if real and real != sid:
            raise WrongDocType(sid, real) from None
        raise missing


async def canonical_service_id(service_id: str) -> str:
    """번호만 받은 service_id를 Search가 붙여 준 정식 `{유형}:{번호}`로 한 번 바꾼다.

    장부·유형 판단·문서 화면 링크는 모두 정식 ID로 한다. 같은 문서가 두 줄로 적히거나 번호만으로 유형을 잘못 읽지 않게 한다.
    """
    sid = service_id.strip()
    if ":" in sid:
        return sid
    return str((await service_detail(sid)).get("service_id") or sid)


class _SearchDetail:
    """조회기가 연산을 고를 때 쓰는 Search 상세. 이 서버의 HTTP 경로를 그대로 쓴다."""

    async def detail(self, service_id: str) -> dict[str, Any]:
        return await service_detail(service_id)


_caller = None
# 닫는 중인 조회기 작업. 참조를 쥐고 있어야 끝나기 전에 사라지지 않는다.
_closing: set[asyncio.Task] = set()


def _caller_for(ctx: Any):
    """조회기. 이 사용자가 저장한 서비스키를 쓴다.

    부를 때마다 키 파일을 다시 읽는다. MCP를 띄운 뒤에 키를 저장하거나 바꿔도 재시작 없이
    다음 호출부터 새 키를 쓴다. 키가 바뀌면 이전 조회기의 연결은 닫는다.
    """
    global _caller
    from .publicapi import PublicApiCaller, resolve_service_key
    from .publicapi.service_key import resolve_agency_key
    from .publicapi.response_cache import ResponseCache

    key = resolve_service_key()
    if _caller is None or _caller._service_key != key:
        if _caller is not None:
            _close_later(_caller)
        _caller = PublicApiCaller(_SearchDetail(), key, missing_key_hint=LOCAL_KEY_HINT,
                                 agency_key_resolver=resolve_agency_key, response_cache=ResponseCache(), experience=ExperienceStore())
    return _caller

# 작업 동안 다룬 문서. 답을 쓰기 직전에 get_license_report가 꺼내 비운다.
_ledger = LicenseLedger()


def ledger_session(ctx: Any) -> str:
    """장부를 나눌 단위. HTTP는 MCP 세션 헤더로, stdio처럼 요청이 없으면 프로세스 하나에 장부 하나다.

    stdio 요청에는 호출한 에이전트를 가를 표지가 없다. 같은 stdio 서버를 쓰는 에이전트들은 장부도 함께 쓴다.
    그래서 장부는 문서마다 마지막으로 다룬 시각을 두고 오래된 문서를 따로 뺀다(`LicenseLedger.IDLE_SECONDS`).

    """
    try:
        request = getattr(getattr(ctx, "request_context", None), "request", None)
    except ValueError:  # 요청 밖(직접 호출)에서는 컨텍스트가 없다.
        request = None
    headers = getattr(request, "headers", None)
    session_id = headers.get("mcp-session-id") if headers is not None else None
    if session_id:
        return f"mcp:{session_id}"
    return "local"


_REQUEST_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


def ledger_book(ctx: Any, request_id: str = "") -> str:
    """장부 하나. ``request_id``를 주면 세션 안에서도 그 요청만 따로 모은다.

    stdio·한 세션을 여러 작업(질문·에이전트)이 함께 쓰면 세션 장부가 섞이고, 한 작업의 보고가 남의 문서까지
    비운다. 클라이언트가 요청마다 고른 값으로 장부를 나누면 서로 독립이다. 세션 구분은 그대로 앞에 둔다
    (다른 세션의 같은 request_id가 섞이지 않는다).
    """
    session = ledger_session(ctx)
    value = str(request_id or "").strip()
    if not value:
        return session
    if not _REQUEST_ID.fullmatch(value):
        # 조회를 마친 뒤에 기록하므로 거절하지 않는다. 같은 값은 같은 장부가 되도록 해시로 바꾼다.
        value = "h" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]
    return f"{session}#request:{value}"


# 질문 단위 진행 장부. 이용허락 장부와 저장 객체를 나눈다(보고가 장부를 비워도 진행 기록은 남는다).
_progress = ProgressLedger()


def progress_request_id(request_id: Any) -> str:
    """진행 장부의 질문 식별자. 허락 장부와 같은 규칙으로 정규화하고, 비면 빈 문자열(추적 없음)이다."""
    value = str(request_id or "").strip()
    if value and not _REQUEST_ID.fullmatch(value):
        value = "h" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]
    return value


def progress_owner(ctx: Any, local_owner: str) -> tuple[str, str]:
    """진행 장부의 (소유자, 세션). 소유자는 이 프로세스가 정한 값 하나다."""
    try:
        request = getattr(getattr(ctx, "request_context", None), "request", None)
    except ValueError:  # 요청 밖(직접 호출)에서는 컨텍스트가 없다.
        request = None
    headers = getattr(request, "headers", None)
    session = (headers.get("mcp-session-id") if headers is not None else None) or ""
    return local_owner, session


async def license_report(service_ids: list[str], *, sources: dict[str, str] | None = None) -> dict[str, Any]:
    """장부의 문서마다 Search 상세를 다시 읽어 이용허락범위 원문을 모은다."""
    async def read(service_id: str) -> dict[str, Any] | None:
        try:
            payload = await _request("GET", f"/services/{quote(service_id, safe=':')}")
        except Exception:  # 하나를 못 읽어도 나머지는 보고한다. 못 읽은 문서는 그렇다고 적는다.
            return None
        return payload if isinstance(payload, dict) else None

    details = await asyncio.gather(*(read(service_id) for service_id in service_ids))
    rows = [report_row(sid, found, page_url(sid)) for sid, found in zip(service_ids, details)]
    for row in rows:
        if source := (sources or {}).get(row["service_id"]):
            row["source_notice"] = source
    report: dict[str, Any] = {"documents": rows, "markdown": render_markdown(rows)}
    if not rows:
        report["note"] = EMPTY_NOTE
    return report


def _close_later(caller: Any) -> None:
    """쫓겨난 조회기의 연결을 닫는다. 도구는 이벤트 루프 안에서 부르므로 그 루프에 맡긴다."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # 루프 밖(테스트에서 직접 부른 경우)이면 그 조회기는 아직 연결을 만들지 않았다.
        return
    task = loop.create_task(caller.aclose())
    _closing.add(task)
    task.add_done_callback(_closing.discard)


def _wrong_type_result(service_id: str, exc: WrongDocType) -> dict[str, Any]:
    return {"service_id": service_id, "ok": False, "diagnosis": {
        "cause": exc.cause, "message": str(exc), "next": f"service_id를 {exc.service_id}로 다시 부르세요.",
        "page_url": page_url(exc.service_id),
    }}


async def wrong_doc_type(service_id: str) -> dict[str, Any] | None:
    """유형이 틀린 service_id면 실제 유형을 적은 거절 결과. 맞으면 None이다."""
    try:
        await service_detail(service_id)
    except WrongDocType as exc:
        return _wrong_type_result(service_id, exc)
    return None


async def no_local_table(service_id: str) -> dict[str, Any]:
    """로컬 표가 없을 때의 거절. 내려받기 연산이 있을 때만 call_public_api·refinery 대안을 말한다."""
    from .publicapi.spec import non_tabular_extension, operations_from_detail

    try:
        payload = await service_detail(service_id)
    except WrongDocType as exc:
        return _wrong_type_result(service_id, exc)
    operations = operations_from_detail(payload)
    extension = non_tabular_extension(operations[0].file_info) if len(operations) == 1 else ""
    if extension:
        diagnosis = no_local_table_by_extension(extension)
    else:
        diagnosis = NO_LOCAL_TABLE if operations else NO_LOCAL_TABLE_NO_DOWNLOAD
    return {"service_id": service_id, "ok": False, "diagnosis": {**diagnosis, "page_url": page_url(service_id)}}


async def with_quota_next(service_id: str, diagnosis: dict[str, Any]) -> dict[str, Any]:
    """하루 수신 상한 거절이면 같은 문서의 대체 읽기 경로 또는 재시도 시각을 붙인다. 다른 원인은 그대로 둔다."""
    from .publicapi.spec import operations_from_detail

    if diagnosis.get("cause") not in ("daily_requests", "daily_bytes"):
        return diagnosis
    try:
        operations = operations_from_detail(await service_detail(service_id))
    except (WrongDocType, ServiceNotFound, SearchUnavailable):
        operations = []
    return quota_diagnosis(diagnosis, service_id, operations, datetime.now(timezone.utc))


async def observed_values(base: str, table: str, where: list[dict[str, Any]] | None,
                          types: dict[str, str]) -> dict[str, list[str]]:
    """0행 질의의 where 문자열 열마다 표 전체에서 많이 나온 값(최대 5개, 건수). 표기가 다른지 자료가 없는지 가른다."""
    columns = [str(item.get("column")) for item in where or [] if isinstance(item, dict)
               and types.get(str(item.get("column"))) == "text" and item.get("op") not in ("is_null", "not_null")]
    found: dict[str, list[str]] = {}
    for column in list(dict.fromkeys(columns))[:OBSERVED_COLUMNS]:
        body = {"group_by": [column], "aggregates": [{"fn": "count"}], "order_by": [{"column": "count", "desc": True}],
                "limit": OBSERVED_VALUES}
        try:
            payload = await _files_request("POST", f"{base}/{quote(table, safe='')}/query", json=body)
        except (LocalTableMissing, ValueError, SearchUnavailable):
            continue
        values = [f"{_cut(str(row[0]), 40)}({row[1]}행)" for row in payload.get("rows") or []
                  if isinstance(row, list) and len(row) == 2 and row[0] is not None]
        if values:
            found[column] = values
    return found


def create_server(**settings: Any):
    import logging

    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP(SERVER_NAME, instructions=CORE_INSTRUCTIONS, **settings)

    # 도구도 이 모듈의 조회기·장부·HTTP 연결을 사용한다.
    # 도구 등록은 등록 래퍼를 거친다. 호출마다 근거 증가를 재고 예외로 끝난 호출에 판정을 붙인다(tool_tracking).
    api = sys.modules[__name__]
    tools = TrackedRegistry(mcp, api)
    register_search_tools(tools, api)
    register_call_tool(tools, api)
    register_file_tool(tools, api)
    from .agency_documents import register_agency_tool
    register_agency_tool(tools, api)
    from .law_search import register_law_search_tool
    law_reader = register_law_search_tool(tools, api)
    from .regulation_search import register_regulation_tools
    register_regulation_tools(tools, api, law_reader)
    register_support_tools(tools, api)
    from .skills.playbooks import register_playbook_tool
    register_playbook_tool(tools)


    @mcp.prompt(name=SERVER_NAME, description="자연어 요청에 맞는 공공데이터포털 API 문서를 찾는다")
    def dataportal(request: str) -> str:
        return PROMPT_GUIDE.format(request=request)

    def register_skill_prompt(name: str, description: str, instructions: str) -> None:
        @mcp.prompt(name=name, description=description)
        def skill_prompt() -> str:
            return instructions

    try:
        from .skills import default_registry

        skills = default_registry().all()
    except Exception:
        logging.getLogger(__name__).warning("스킬을 읽지 못해 기본 prompt와 도구만 제공한다.", exc_info=True)
    else:
        for skill in skills:
            if "dataportal_action" in skill.requires and not action_enabled():
                continue
            register_skill_prompt(skill.name, skill.description, skill.instructions)

    return mcp


def main() -> None:
    load_settings()
    transport, settings = mcp_transport_settings()
    create_server(**settings).run(transport=transport)


if __name__ == "__main__":
    main()
