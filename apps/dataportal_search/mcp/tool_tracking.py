"""도구 등록 경계에서 호출마다 근거 증가를 재고 ``summary.progress``를 얹는다. 예외로 끝난 호출에는 ``summary.outcome``을 붙인다.

도구 본체·투영은 고치지 않는다. ``create_server``가 ``mcp`` 대신 이 모듈의 등록 래퍼를 도구 등록 함수에 넘기면
각 도구의 함수 서명·Context 주입·동기/비동기 여부를 그대로 둔 채 감싼다. 감싼 호출이 열린 sink
(``evidence_observations.capture``)에서 도구가 낸 판정을 받고, 최종 응답에서 새 후보·읽은 근거·행·본문 구간을 읽어
``ProgressLedger``에 기록한다. 이 래퍼는 추가 HTTP 호출·상세 조회·원문 재독을 하지 않는다.

request_id·Context가 없던 도구(법령·지역·지침)에는 선택 인자만 서명에 더한다. 도구 본체는 그 인자를 받지 않는다.
신호만 내며 어떤 호출도 막지 않는다.
"""

from __future__ import annotations

import functools
import inspect
import json
import logging
import uuid
from typing import Any

from mcp.server.fastmcp import Context
from mcp.server.fastmcp.utilities.context_injection import find_context_parameter

from . import evidence_observations, outcome
from .progress import Evidence, Listing, QueryRegion, disabled

# 표시 창·쪽·읽기 위치는 같은 경로 안의 커서다. 다른 경로가 아니다.
CURSORS = frozenset({"row_offset", "text_offset", "offset", "field_offset", "page", "page_start", "page_count",
                     "page_size", "top_k", "limit", "max_pages", "retry_failed"})
# 이 호출들은 탐색이 아니라 마무리·지침이다. 연속 무진전 횟수에 넣지도 되돌리지도 않는다.
EXCLUDED_TOOLS = frozenset({"get_license_report", "read_playbook"})
ADDED_REQUEST_ID_NOTE = "\n\nrequest_id: 한 질문의 호출에 같은 값을 넣으면 질문 단위 진행 신호(summary.progress)를 모은다."


class ToolFailure(RuntimeError):
    """예외로 끝난 호출. 원래 문장을 그대로 앞에 두고 구조화한 판정을 뒤에 JSON 한 줄로 붙인다."""


def _canon(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


# --------------------------------------------------------------------------- 근거 추출
# 도구가 낸 최종 응답(가림 후)에서 읽는다. 응답 구조(필드 유무·수·판정)만 보고 기관·문서·주제는 가리지 않는다.

def _window(document: str, offset: Any, text: Any) -> tuple[tuple[str, int, int], ...]:
    if not isinstance(text, str) or not isinstance(offset, int) or isinstance(offset, bool):
        return ()
    return ((document, offset, offset + len(text)),)


def _search(result: dict[str, Any], *_: Any) -> dict[str, Any]:
    found = [f"doc|{row.get('service_id')}" for row in _dicts(result.get("results"))]
    found += [f"item|{row.get('service_id')}|{row.get('list_id')}|{row.get('item_id')}"
              for row in _dicts(result.get("detail_items"))]
    guidance = result.get("guidance_candidate")
    if isinstance(guidance, dict) and guidance.get("service_id"):
        found.append(f"doc|{guidance['service_id']}")
    return {"candidates": tuple(found)}


def _detail(result: dict[str, Any], values: dict[str, Any], sid: str, **_: Any) -> dict[str, Any]:
    text = result.get("text")
    if "content" in result and isinstance(text, dict):
        document = f"detail_text|{sid}|{text.get('field')}|{values.get('operation_id', '')}|{text.get('sha256')}"
        return {"sources": (document,), "text": _window(document, text.get("offset"), result.get("content"))}
    return {"sources": (f"detail|{sid}|{values.get('operation_id', '')}|{values.get('field_offset', 0)}",)}


def _operations(result: dict[str, Any], values: dict[str, Any], sid: str, **_: Any) -> dict[str, Any]:
    return {"sources": (f"operations|{sid}",)} if result.get("operations") else {}


def _call(result: dict[str, Any], values: dict[str, Any], sid: str, **_: Any) -> dict[str, Any]:
    summary = result.get("summary") if isinstance(result.get("summary"), dict) else {}
    operation = result.get("operation_id") or values.get("operation_id", "")
    rows = _dicts(result.get("rows"))
    found: dict[str, Any] = {}
    work = []
    export = summary.get("export")
    if isinstance(export, dict) and (export.get("csv_sha256") or export.get("path")):
        work.append(f"export|{export.get('csv_sha256') or export.get('path')}")
    document = summary.get("document") if isinstance(summary.get("document"), dict) else {}
    progress = document.get("progress") if isinstance(document.get("progress"), dict) else {}
    counters = ((f"pdf|{sid}|{operation}", len(progress.get("completed_pages") or [])),) if progress else ()
    text = summary.get("text")
    if isinstance(text, dict) and isinstance(text.get("offset"), int) and rows:
        chunk = next(iter(rows[0].values()), "")
        name = f"call_text|{sid}|{operation}|{text.get('field')}|{text.get('sha256')}"
        found.update(sources=(name,), text=_window(name, text["offset"], chunk))
    elif rows:
        found.update(sources=(f"call|{sid}|{operation}",),
                     rows=tuple(f"{sid}|{operation}|{_canon(row)}" for row in rows),
                     listing=_listing_of(f"{sid}|{operation}", values.get("params"), rows))
    return {**found, "work": tuple(work), "counters": counters}


LISTING_ROWS = 500
LISTING_CELL_CHARS = 120


def _listing_of(op: str, params: Any, rows: list[dict[str, Any]]) -> Listing:
    """목록 하강을 따라갈 재료. 요청 인자 값(쪽 번호 같은 짧은 숫자는 뺀다)과 행마다의 문자열 칸."""
    links = tuple(value.strip() for value in (params.values() if isinstance(params, dict) else ())
                  if isinstance(value, str) and len(value.strip()) >= 3 and not (value.strip().isdigit() and len(value.strip()) < 4))
    return Listing(op=op, links=links, rows=tuple(
        tuple(value.strip() for value in row.values()
              if isinstance(value, str) and value.strip() and len(value.strip()) <= LISTING_CELL_CHARS)
        for row in rows[:LISTING_ROWS]))


def _query_region(code: Any) -> QueryRegion | None:
    """검색·지역 조회가 정한 시군구 하나를 찾는 이름·코드와 상위 단위로 옮긴다. 시군구보다 큰 단위·모르는 코드는 None이다."""
    from .regions import by_code, region_names
    region = by_code(str(code or "")) if code else None
    if region is None or region.level == "sido":
        return None
    names = region_names(region)
    own = {"".join(region.name.split())}
    own.update("".join(part.split()) for part in region.name.split()[-1:])
    sido = names["sido"]
    return QueryRegion(unit=region.level, label=region.full_name, names=tuple(sorted(own, key=len, reverse=True)),
                       codes=(region.lawd_cd, region.lawd_cd + "00000"),
                       ancestors=(("sido", (sido, names["sido_short"])), ("nation", ("전국",))))


def _search_region(result: dict[str, Any]) -> QueryRegion | None:
    inventory = result.get("region_inventory")
    region = inventory.get("region") if isinstance(inventory, dict) else None
    return _query_region(region.get("code")) if isinstance(region, dict) else None


def _file(result: dict[str, Any], values: dict[str, Any], sid: str, **_: Any) -> dict[str, Any]:
    table = result.get("table", "")
    columns = result.get("columns") or []
    rows = [row for row in result.get("rows") or [] if isinstance(row, list)]
    text = result.get("text")
    if isinstance(text, dict) and isinstance(text.get("offset"), int) and rows and rows[0]:
        name = f"file_text|{sid}|{table}|{text.get('column')}|{text.get('sha256')}"
        return {"sources": (name,), "text": _window(name, text["offset"], rows[0][0])}
    if not rows:
        return {}
    return {"sources": (f"table|{sid}|{table}",), "rows": tuple(f"{sid}|{table}|{_canon([columns, row])}" for row in rows)}


def _agency(result: dict[str, Any], values: dict[str, Any], sid: str, **_: Any) -> dict[str, Any]:
    progress = result.get("progress") if isinstance(result.get("progress"), dict) else {}
    link = values.get("link_id", "")
    counters = ((f"pdf|{sid}|{link}", len(progress.get("completed_pages") or [])),) if progress else ()
    content = result.get("content")
    if not isinstance(content, str) or not content:
        return {"counters": counters}
    digest = result.get("text_sha256") or result.get("document_sha256") or result.get("total_chars")
    name = f"agency|{sid}|{link}|{values.get('match', '')}|{digest}"
    return {"sources": (name,), "text": _window(name, result.get("text_offset"), content), "counters": counters}


def _law(tool: str, key: str):
    def read(result: dict[str, Any], values: dict[str, Any], sid: str, **_: Any) -> dict[str, Any]:
        base = f"{tool}|{values.get(key, '')}"
        if isinstance(result.get("matches"), list):
            spans = tuple(span for row in _dicts(result["matches"]) for span in _window(
                f"{base}|{row.get('kind')}|{row.get('number')}|{row.get('sha256')}", row.get("text_offset"), row.get("snippet")))
            return {"sources": (f"{base}|match|{values.get('match', '')}",), "text": spans}
        if isinstance(result.get("content"), str):
            name = f"{base}|{values.get('article', '')}|{values.get('annex', '')}|{result.get('sha256')}"
            return {"sources": (name,), "text": _window(name, result.get("text_offset"), result["content"])}
        return {}

    return read


def _listing(tool: str):
    def read(result: dict[str, Any], values: dict[str, Any], sid: str, **_: Any) -> dict[str, Any]:
        return {"candidates": tuple(f"{tool}|{_canon(row)}" for row in _dicts(result.get("rows")))}

    return read


def _region(result: dict[str, Any], *_: Any, **__: Any) -> dict[str, Any]:
    names = sorted(str(row.get("full_name")) for row in _dicts(result.get("regions")))
    return {"sources": (f"region|{'|'.join(names)}",)} if names else {}


_READERS = {
    "search_api_docs": _search, "get_api_detail": _detail, "list_operations": _operations,
    "call_public_api": _call, "query_file_data": _file, "read_agency_document": _agency,
    "search_laws": _listing("search_laws"), "read_law": _law("read_law", "law_serial"),
    "search_regulations": _listing("search_regulations"),
    "read_regulation": _law("read_regulation", "regulation_ref"), "lookup_region": _region,
}
# 값이 있다고 판정되지 않은 응답(0건·차단·미확보)의 행·본문은 근거로 세지 않는다. 0건 질의의 count(0) 한 행도 여기서 걸러진다.
_HAS_VALUES = ("available", "partial")


def evidence_of(tool: str, values: dict[str, Any], result: Any, seen: list[evidence_observations.Observation]) -> Evidence:
    """호출 인자·최종 응답·도구가 낸 판정에서 이 호출의 근거를 만든다."""
    observed = seen[-1] if seen else None
    verdict = observed.verdict if observed else None
    sid = str((observed.target.get("service_id") if observed else None) or values.get("service_id") or "")
    material = {key: value for key, value in values.items() if key not in CURSORS}
    if sid and "service_id" in material:
        material["service_id"] = sid
    route = f"{tool}|{_canon(material)}"
    if tool in EXCLUDED_TOOLS:
        return Evidence(route=route, kind="excluded")
    found: dict[str, Any] = {}
    if isinstance(result, dict) and (verdict in _HAS_VALUES or (verdict is None and result.get("ok"))):
        read = _READERS.get(tool)
        if read:
            found = read(result, values, sid)
    checks: tuple[str, ...] = ()
    if verdict and verdict != "available":
        # 검색은 검색어가 아니라 돌려준 후보 집합으로 구별한다. 같은 판정을 다른 표현으로 반복해도 새 검사가 아니다.
        scope = "" if tool == "search_api_docs" else route
        checks = (f"{tool}|{scope}|{verdict}|{observed.reason_code}",)
    waiting = bool(observed and observed.reason_code == "processing")
    return Evidence(route=route, waiting=waiting, checks=checks, region=_resolved_region(tool, result), **found)


def _resolved_region(tool: str, result: Any) -> QueryRegion | None:
    """검색이 질의에서 정한 지역이나 지역 조회가 하나로 좁힌 지역. 여럿이면 정하지 않는다."""
    if not isinstance(result, dict):
        return None
    if tool == "search_api_docs":
        return _search_region(result)
    regions = _dicts(result.get("regions")) if tool == "lookup_region" else []
    return _query_region(regions[0].get("lawd_cd")) if len(regions) == 1 else None


# --------------------------------------------------------------------------- 예외로 끝난 호출의 판정

def failure_outcome(api: Any, tool: str, values: dict[str, Any], exc: Exception) -> dict[str, Any]:
    """등록 경계에서 본 예외를 같은 verdict 어휘의 판정으로 옮긴다. 확인한 자료는 없으므로 범위는 비어 있다."""
    target = {"service_id": getattr(exc, "service_id", None) or values.get("service_id")}
    checked = outcome.scope("tool_call", "rejected_before_data", target=target, extent=None, basis="exception",
                            limitations=["no_data_checked"])
    if getattr(exc, "cause", None) in ("not_found", "wrong_doc_type"):
        return outcome.failure(exc.cause, checked, source="exception", basis="message")
    if isinstance(exc, api.SearchUnavailable):
        return outcome.outcome("inaccessible", False, checked, reason=("search_unavailable", "exception"),
                               next_steps=[outcome.step("retry", basis="message")])
    if isinstance(exc, ValueError):
        return outcome.failure("request", checked, source="exception", basis="message")
    return outcome.outcome("unknown", None, checked, reason=("tool_error", "exception"))


def _failure_observation(tool: str, verdict: dict[str, Any]) -> evidence_observations.Observation:
    checked = verdict.get("scope_checked") or {}
    reason = verdict.get("reason") or {}
    return evidence_observations.Observation(
        tool=tool, verdict=verdict["verdict"], terminal=verdict.get("terminal"), scope_kind=checked.get("kind"),
        target=dict(checked.get("target") or {}), units={}, reason_code=reason.get("code"))


# --------------------------------------------------------------------------- 등록 래퍼

def _signature(fn: Any) -> tuple[inspect.Signature, str, str, frozenset[str]]:
    """원래 서명에 없는 ctx·request_id만 선택 인자로 더한 서명. 더한 이름은 도구 본체에 넘기지 않는다."""
    try:
        signature = inspect.signature(fn, eval_str=True)
    except (NameError, TypeError):
        signature = inspect.signature(fn)
    params = list(signature.parameters.values())
    names = {param.name for param in params}
    added: list[str] = []
    ctx_name = find_context_parameter(fn)
    if ctx_name is None:
        ctx_name = "ctx"
        params.append(inspect.Parameter(ctx_name, inspect.Parameter.POSITIONAL_OR_KEYWORD, default=None,
                                        annotation=Context | None))
        added.append(ctx_name)
    if "request_id" not in names:
        params.append(inspect.Parameter("request_id", inspect.Parameter.POSITIONAL_OR_KEYWORD, default="",
                                        annotation=str))
        added.append("request_id")
    return signature.replace(parameters=params), ctx_name, "request_id", frozenset(added)


def track(fn: Any, api: Any, ledger_owner: str, tool: str | None = None) -> Any:
    """도구 함수 하나를 감싼다. 서명·이름·설명을 보존하고 같은 종류(동기/비동기)로 돌려준다."""
    name = tool or fn.__name__
    signature, ctx_name, rid_name, added = _signature(fn)

    def prepare(args: tuple, kwargs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        values = dict(bound.arguments)
        return values, {key: value for key, value in values.items() if key not in added}

    def record(values: dict[str, Any], evidence: Evidence) -> dict[str, Any]:
        ctx = values.get(ctx_name)
        request_id = api.progress_request_id(values.get(rid_name))
        owner, session = api.progress_owner(ctx, ledger_owner)
        if not api.progress_enabled():
            return disabled(request_id)
        return api._progress.observe(owner, session, request_id, evidence)

    def finish(values: dict[str, Any], result: Any, seen: list[Any]) -> Any:
        if isinstance(result, dict):
            try:
                block = record(values, evidence_of(name, _plain(values, ctx_name, rid_name), result, seen))
            except Exception:  # 진행 신호의 오류로 조회 결과를 잃지 않는다.
                logging.getLogger(__name__).warning("진행 장부 기록 실패: %s", name, exc_info=True)
                return result
            summary = result.get("summary")
            if not isinstance(summary, dict):
                summary = result["summary"] = {}
            summary["progress"] = block
        return result

    def fail(values: dict[str, Any], exc: Exception) -> Exception:
        try:
            plain = _plain(values, ctx_name, rid_name)
            verdict = failure_outcome(api, name, plain, exc)
            block = record(values, evidence_of(name, plain, None, [_failure_observation(name, verdict)]))
            payload = _canon({"summary": {"outcome": verdict, "progress": block}})
        except Exception:  # 판정을 만들지 못하면 원래 오류를 그대로 낸다.
            logging.getLogger(__name__).warning("실패 판정 기록 실패: %s", name, exc_info=True)
            return exc
        failure = ToolFailure(f"{exc}\n{payload}")
        failure.original = exc
        return failure

    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            values, call_args = prepare(args, kwargs)
            with evidence_observations.capture() as seen:
                try:
                    result = await fn(**call_args)
                except Exception as exc:
                    raise fail(values, exc) from exc
            return finish(values, result, seen)
    else:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            values, call_args = prepare(args, kwargs)
            with evidence_observations.capture() as seen:
                try:
                    result = fn(**call_args)
                except Exception as exc:
                    raise fail(values, exc) from exc
            return finish(values, result, seen)

    wrapper.__signature__ = signature
    wrapper.__annotations__ = {param.name: param.annotation for param in signature.parameters.values()
                               if param.annotation is not inspect.Parameter.empty}
    if signature.return_annotation is not inspect.Signature.empty:
        wrapper.__annotations__["return"] = signature.return_annotation
    if "request_id" in added:
        wrapper.__doc__ = (fn.__doc__ or "").rstrip() + ADDED_REQUEST_ID_NOTE
    return wrapper


def _plain(values: dict[str, Any], ctx_name: str, rid_name: str) -> dict[str, Any]:
    return {key: value for key, value in values.items() if key not in (ctx_name, rid_name)}


class TrackedRegistry:
    """``mcp.tool()`` 등록을 감싸는 얇은 대리자. 그 밖의 속성은 FastMCP에 그대로 위임한다."""

    def __init__(self, mcp: Any, api: Any):
        self._mcp = mcp
        self._api = api
        self._owner = f"local:{uuid.uuid4().hex}"

    def tool(self, *args: Any, **kwargs: Any):
        register = self._mcp.tool(*args, **kwargs)
        name = kwargs.get("name")

        def decorate(fn: Any) -> Any:
            return register(track(fn, self._api, self._owner, name))

        return decorate

    def __getattr__(self, attribute: str) -> Any:
        return getattr(self._mcp, attribute)
