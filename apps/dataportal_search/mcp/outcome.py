"""모든 도구 응답에 붙는 공통 판정 ``summary.outcome``과 값 범위 ``summary.value_scope``.

판정은 그 호출이 실제로 받은 응답·확인한 범위에만 적용한다. 질문 전체나 수집 자료 전체의 판정이 아니다.
기존 진단(diagnosis.cause·data_status·text_status·search_complete 등)을 바꾸지 않고 그 위에 투영만 한다.
원천이 이유를 주지 않으면 verdict는 unknown이고 이유를 만들어 붙이지 않는다. 강한 전역 부정(수집 자료 전체의 부재)은
여기서 내지 않는다. 기관·문서·주제를 가르는 분기도 두지 않고 응답의 구조(필드 유무·수·원인 코드)만 본다.

형식: ``{version, verdict, terminal, scope_checked, reason, next}``
- verdict: available / absent / out_of_scope / partial / inaccessible / unknown
- terminal: true는 이 경로·조건에서 더 할 자율 확인이 없다는 뜻, false는 구체적인 후속 단계가 있다는 뜻, null은 모름.
- reason: ``{code, source}`` 또는 null. source는 기존 진단 필드의 위치다.
- next: ``[{kind, tool, state, basis}]``. state는 ready / requires_user / deferred / unavailable.
"""

from __future__ import annotations

from typing import Any

from . import evidence_observations
from .call_diagnostics import STANDARD_EXACT_HINT
from .doc_types import is_file_data
from .file_projection import NO_LOCAL_TABLE

VERSION = 1
VERDICTS = ("available", "absent", "out_of_scope", "partial", "inaccessible", "unknown")

# 원인 코드 -> (verdict, terminal, 후속 종류, 후속 상태, 후속 도구). 원천이 준 코드의 뜻만 옮긴다.
_REQUIRES_USER = ("user_action", "requires_user", None)
_CHANGE_INPUT = ("change_input", "ready", None)
_RETRY = ("retry", "ready", None)
_CAUSES: dict[str, tuple[str, bool | None, tuple[str, str, str | None] | None]] = {
    "agency_key": ("inaccessible", True, _REQUIRES_USER),
    "configuration": ("inaccessible", True, _REQUIRES_USER),
    "access": ("inaccessible", True, _REQUIRES_USER),
    "registration": ("inaccessible", True, _REQUIRES_USER),
    "suspended": ("inaccessible", True, None),
    "key_missing": ("inaccessible", True, ("alternative_document", "ready", "search_api_docs")),
    "retired": ("inaccessible", True, ("alternative_document", "ready", "search_api_docs")),
    "file_format": ("inaccessible", True, _REQUIRES_USER),
    "file_encoding": ("inaccessible", True, _REQUIRES_USER),
    "unsupported_zip": ("inaccessible", True, _REQUIRES_USER),
    "unsupported": ("inaccessible", True, None),
    "empty_file": ("inaccessible", True, _REQUIRES_USER),
    "agency_download": ("inaccessible", True, _REQUIRES_USER),
    "no_text": ("inaccessible", True, None),
    "encrypted": ("inaccessible", True, None),
    "parse": ("inaccessible", True, None),
    "robots_unavailable": ("inaccessible", True, None),
    "download_failed": ("inaccessible", True, None),
    # 크기 상한은 받을 수 없는 장벽이다. 쪽 크기를 줄여 고칠 수 있는 API 응답 초과만 too_large_by_request로 따로 본다.
    "too_large": ("inaccessible", True, _REQUIRES_USER),
    "too_large_by_request": ("inaccessible", False, _CHANGE_INPUT),
    "limit": ("inaccessible", False, ("retry", "deferred", None)),
    "daily_requests": ("inaccessible", False, ("retry", "deferred", None)),
    "daily_bytes": ("inaccessible", False, ("retry", "deferred", None)),
    "timeout": ("inaccessible", False, _RETRY),
    "provider": ("inaccessible", False, _RETRY),
    "read_failed": ("inaccessible", False, ("alternative_route", "ready", "call_public_api")),
    "no_agency_url": ("out_of_scope", True, None),
    "not_file_csv": ("out_of_scope", False, ("alternative_route", "ready", "call_public_api")),
    "period_limit": ("out_of_scope", False, _CHANGE_INPUT),
    "request": ("unknown", False, _CHANGE_INPUT),
    "page_size": ("unknown", False, _CHANGE_INPUT),
    "invalid_operation": ("unknown", False, _CHANGE_INPUT),
    "not_found": ("unknown", False, _CHANGE_INPUT),
    "wrong_doc_type": ("unknown", False, _CHANGE_INPUT),
    "display_budget": ("partial", False, _CHANGE_INPUT),
    "unknown": ("unknown", None, None),
}


def count(value: Any) -> int | None:
    """``2,345``처럼 글자로 온 건수도 수로. 수가 아니면 None이다(모르는 건수를 0으로 바꾸지 않는다)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value if value is not None else "").replace(",", "").strip()
    return int(text) if text.isdigit() else None


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [row for row in (value or []) if isinstance(row, dict)] if isinstance(value, list) else []


def scope(kind: str, universe: str, *, target: dict[str, Any] | None = None, conditions_ref: str | None = None,
          extent: str | None = None, basis: str | None = None, units: dict[str, Any] | None = None,
          limitations: list[str] | tuple[str, ...] = ()) -> dict[str, Any]:
    """확인한 범위. 알 수 없는 단위 수는 키를 빼고, 한계는 중복 없이 순서를 지킨다."""
    return {"kind": kind, "universe": universe,
            "target": {key: value for key, value in (target or {}).items() if value not in (None, "")},
            "conditions_ref": conditions_ref, "extent": extent, "basis": basis,
            "units": {key: value for key, value in (units or {}).items() if value is not None},
            "limitations": list(dict.fromkeys(limitations))}


def step(kind: str, *, tool: str | None = None, state: str = "ready", basis: str | None = None) -> dict[str, Any]:
    return {"kind": kind, "tool": tool, "state": state, "basis": basis}


def outcome(verdict: str, terminal: bool | None, checked: dict[str, Any], *,
            reason: tuple[str, str] | None = None, next_steps: list[dict[str, Any]] | tuple = ()) -> dict[str, Any]:
    if verdict not in VERDICTS:
        raise ValueError(f"알 수 없는 verdict: {verdict}")
    return {"version": VERSION, "verdict": verdict, "terminal": terminal, "scope_checked": checked,
            "reason": {"code": reason[0], "source": reason[1]} if reason else None, "next": list(next_steps)}


def compact(full: dict[str, Any]) -> dict[str, Any]:
    """표시 예산이 모자랄 때의 최소 판정. 단위·한계 목록을 줄이고 verdict·terminal·reason·next는 그대로 둔다."""
    checked = full.get("scope_checked") or {}
    return {**full, "scope_checked": {"kind": checked.get("kind"), "universe": checked.get("universe"),
                                      "extent": checked.get("extent"), "limitations": list(checked.get("limitations") or [])[:4],
                                      "compacted": True}}


def attach(tool: str, response: dict[str, Any], verdict_outcome: dict[str, Any], *,
           value_scope: dict[str, Any] | None = None, checks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """응답 summary에 판정을 얹는다. summary가 없는 도구에는 객체만 만든다. 기존 필드는 건드리지 않는다."""
    summary = response.get("summary")
    if not isinstance(summary, dict):
        summary = response["summary"] = {}
    summary["outcome"] = verdict_outcome
    if value_scope:
        summary["value_scope"] = value_scope
    if checks:
        summary["outcome_checks"] = checks
    evidence_observations.emit(tool, verdict_outcome)
    return response


def check(name: str, verdict: str, *, code: str | None = None, source: str | None = None) -> dict[str, Any]:
    """대표 판정이 가리는 세부 판정 하나. 같은 verdict 어휘를 쓴다."""
    return {"check": name, "verdict": verdict, "reason": {"code": code, "source": source} if code else None}


def failure(cause: Any, checked: dict[str, Any], *, source: str = "diagnosis.cause",
            basis: str = "diagnosis.next", tool: str | None = None, as_cause: str | None = None) -> dict[str, Any]:
    """원천이 준 원인 코드로 만든 부정 판정. 모르는 코드는 unknown이고 이유를 만들어 붙이지 않는다.

    ``as_cause``는 같은 코드라도 응답 구조 때문에 뜻이 다른 경우(API 응답 크기 초과)에 표의 다른 줄을 고른다. reason.code는 원천 코드 그대로다.
    """
    code = str(cause or "unknown")
    verdict, terminal, follow = _CAUSES.get(as_cause or code, ("unknown", None, None))
    steps = [step(follow[0], tool=tool or follow[2], state=follow[1], basis=basis)] if follow else []
    return outcome(verdict, terminal, checked, reason=(code, source), next_steps=steps)


# --------------------------------------------------------------------------- 검색·상세·연산

def _scope_fact(scope_check: Any, response: dict[str, Any]) -> dict[str, Any] | None:
    """Search가 낸 범위 사실을 좁혀 읽는다. 후보 집합에 대한 사실만 받고, 수집 자료 전체의 사실은 받지 않는다.

    disjoint가 검사한 후보 전부이고 compatible·unknown이 없을 때만 ``all_disjoint``다.
    목록 항목이 함께 오면 항목은 범위를 검사하지 않았으므로 전부 서로소라고 하지 않는다(Search도 항목을 검사하지 않는다).
    """
    if not isinstance(scope_check, dict) or scope_check.get("version") != 1:
        return None
    if scope_check.get("universe") != "retrieved_candidates" or scope_check.get("inventory_complete") is not False:
        return None
    docs = scope_check.get("documents") if isinstance(scope_check.get("documents"), dict) else {}
    checked, disjoint = docs.get("checked"), docs.get("disjoint")
    if not all(isinstance(value, int) and not isinstance(value, bool) for value in (checked, disjoint)) or not checked:
        return None
    items = bool(_dicts(response.get("detail_items")))
    all_disjoint = (disjoint == checked and not docs.get("compatible") and not docs.get("unknown")
                    and not items and len(_dicts(response.get("results"))) <= checked)
    requested = scope_check.get("requested_scope") if isinstance(scope_check.get("requested_scope"), dict) else {}
    region, period = requested.get("region") or {}, requested.get("period") or {}
    return {"all_disjoint": all_disjoint, "some_disjoint": 0 < disjoint,
            "units": {"scope_documents": checked, "scope_disjoint": disjoint},
            "target": {"region": region.get("name") if region.get("resolved") else None,
                       "period": f"{period['start']}/{period['end']}" if period.get("resolved") else None},
            "limitations": [str(value) for value in (scope_check.get("limitations") or []) if isinstance(value, str)]}


def _inventory_fact(inventory: Any) -> dict[str, Any] | None:
    """투영된 region_inventory(질의 지역의 닫힌 문서 목록)의 확인 범위. 대상이 같은지는 모델이 판단하므로 부재를 말하지 않는다."""
    if not isinstance(inventory, dict) or not isinstance(inventory.get("region"), dict):
        return None
    complete = inventory.get("complete") is True
    counts = inventory.get("counts") if complete and isinstance(inventory.get("counts"), dict) else {}
    parts = [count(counts.get(key)) for key in ("confirmed", "jurisdiction")]
    listed = sum(parts) if None not in parts else None
    unknown = count(counts.get("unknown_scope"))
    limitations = ["region_inventory_complete" if complete else "region_inventory_incomplete"]
    if complete and (unknown is None or unknown > 0):
        limitations.append("region_unknown_scope_remains")
    paged = count(inventory.get("next_offset")) is not None
    if paged:
        limitations.append("region_inventory_paged")
    if complete and listed and inventory.get("children") and not count(inventory.get("shown")):
        limitations.append("region_inventory_children_only")
    bands = inventory.get("bands") if complete and inventory.get("order") == "relevance" and isinstance(inventory.get("bands"), dict) else {}
    relevance = {f"region_inventory_{band}": count(bands.get(band)) for band in ("high", "low", "none")} if bands else {}
    return {"listed": listed or 0, "shown": count(inventory.get("shown")) or 0, "children": bool(inventory.get("children")),
            "paged": paged, "complete": complete, "region": inventory["region"].get("name"),
            "has_parent": isinstance(inventory.get("parent"), dict),
            "units": {"region_inventory_documents": listed, "region_inventory_shown": count(inventory.get("shown")),
                      "region_unknown_scope": unknown, **relevance},
            "limitations": limitations}


def for_search(response: dict[str, Any], *, scope_check: Any = None) -> dict[str, Any]:
    """문서 후보 검색. 후보는 정답 값이 아니며, 미적중도 이번 검색이 돌려준 후보 안에서만의 판정이다.

    scope_check는 Search가 후보에 대해 계산한 지역·기간 범위 사실이다. 후보 전부가 요청 범위의 닫힌 선언과
    서로소일 때만 out_of_scope로 올리고, 수집 자료 전체의 부재는 말하지 않는다(inventory_complete는 항상 False).
    response의 region_inventory(질의 지역의 닫힌 문서 목록)는 scope_checked에 목록 건수·완전성으로만 반영한다.
    그 지역의 대상이 목록에 있는지는 모델이 목록 전체를 보고 판단하므로 목록이 있으면 absent를 내지 않는다.
    """
    results, items = _dicts(response.get("results")), _dicts(response.get("detail_items"))
    status = response.get("detail_items_status") if isinstance(response.get("detail_items_status"), dict) else {}
    pending = []
    if status.get("collecting_lists"):
        pending.append("lists_collecting")
    if status.get("incomplete_lists"):
        pending.append("lists_incomplete")
    if status.get("quarantined_lists"):
        pending.append("lists_quarantined")
    if status.get("truncated"):
        pending.append("detail_items_truncated")
    if status and status.get("state") != "ready":
        pending.append(f"detail_items_{status.get('state')}")
    inventory = _inventory_fact(response.get("region_inventory"))
    checked = scope("candidates", "retrieved_candidates", target={"region": inventory["region"]} if inventory else None,
                    conditions_ref="query", extent="top_k", basis="search_index",
                    units={"documents": len(results), "detail_items": len(items) if status or "detail_items" in response else None,
                           "searched_lists": status.get("searched_lists") if status else None,
                           **(inventory["units"] if inventory else {})},
                    limitations=["candidates_not_value_evidence", *pending, *(inventory["limitations"] if inventory else [])])
    checks = [check("detail_items", "partial", code=pending[0], source="detail_items_status")] if pending and (results or items) else None
    if inventory and not inventory["complete"]:
        checks = [*(checks or []), check("region_inventory", "partial", code="region_inventory_incomplete", source="region_inventory.complete")]
    elif inventory and inventory["paged"]:
        checks = [*(checks or []), check("region_inventory", "partial", code="region_inventory_paged", source="region_inventory.next_offset")]
    fact = _scope_fact(scope_check, response) if results and response.get("data_ready") is not False else None
    if fact and fact["some_disjoint"] and not fact["all_disjoint"]:
        checks = [*(checks or []), check("requested_scope", "partial", code="some_candidates_outside_scope", source="scope_check.documents")]
    if response.get("data_ready") is False:
        result = outcome("inaccessible", False, checked, reason=("data_not_ready", "data_ready"),
                         next_steps=[step("retry", state="deferred", basis="data_ready")])
    elif fact and fact["all_disjoint"]:
        # 후보 전부가 요청한 지역·기간과 서로소다. 이 후보 집합에 대한 판정이며 다른 질의·후보는 닫지 않는다.
        scoped = scope("candidates", "retrieved_candidates", target=fact["target"], conditions_ref="query", extent="top_k",
                       basis="declared_scope", units={**checked["units"], **fact["units"]},
                       limitations=[*checked["limitations"], *fact["limitations"]])
        result = outcome("out_of_scope", False, scoped, reason=("candidates_outside_requested_scope", "scope_check.documents"),
                         next_steps=[step("change_input", tool="search_api_docs", basis="scope_check.requested_scope")])
    elif results or items:
        steps = [step("read_detail", tool="get_api_detail", basis="results[].service_id")] if results else []
        if items:
            steps.append(step("call_item_operation", tool="call_public_api", basis="detail_items[].detail_call"))
        result = outcome("available", False, checked, next_steps=steps)
    elif inventory and inventory["shown"]:
        # 검색 후보는 없어도 그 지역의 닫힌 목록이 있다. 목록의 문서를 열어 대상이 같은지 판단한다.
        result = outcome("available", False, checked,
                         next_steps=[step("read_detail", tool="get_api_detail", basis="region_inventory.documents[].service_id")])
    elif pending:
        basis = "detail_items_status.collecting_lists" if "lists_collecting" in pending else "detail_items_status"
        result = outcome("partial", False, checked, reason=(pending[0], "detail_items_status"),
                         next_steps=[step("call_list_operation", tool="call_public_api", basis=basis)])
    elif inventory and inventory["listed"] and inventory["children"]:
        # 시도 단위는 하위 시군구별 건수만 받았다. 시군구를 정해 다시 검색하거나 문서 목록을 명시해 받는다.
        result = outcome("partial", False, checked, reason=("region_inventory_children_only", "region_inventory.children"),
                         next_steps=[step("change_input", tool="search_api_docs", basis="region_inventory.children"),
                                     step("continue", tool="search_api_docs", basis="region_inventory.next_offset")])
    elif inventory:
        # 지역 목록이 비었거나 완전하지 않다. 후보가 없다는 것만으로 부재를 말하지 않는다.
        result = outcome("unknown", False, checked, reason=("region_inventory_target_unjudged", "region_inventory"),
                         next_steps=[step("change_input", tool="search_api_docs",
                                          basis="region_inventory.parent" if inventory["has_parent"] else "query_or_doc_type")])
    else:
        result = outcome("absent", False, checked, reason=("no_candidates", "results"),
                         next_steps=[step("change_input", tool="search_api_docs", basis="query_or_doc_type")])
    return {"outcome": result, "checks": checks}


def for_detail(response: dict[str, Any]) -> dict[str, Any]:
    """문서 상세. 설명·명세 확보는 업무 값 확보가 아니다."""
    service_id = response.get("service_id")
    if "content" in response and "endpoints" not in response:
        text = response.get("text") if isinstance(response.get("text"), dict) else {}
        more = text.get("next_offset") is not None
        checked = scope("document_text", "document_description", target={"service_id": service_id}, extent="window",
                        basis="search_detail", units={"total_chars": text.get("total_chars"), "offset": text.get("offset")},
                        limitations=["text_window"] if more else [])
        steps = [step("continue", tool="get_api_detail", basis="text.next_offset")] if more else []
        return {"outcome": outcome("available", not more, checked, next_steps=steps), "value_scope": None, "checks": None}
    endpoints = _dicts(response.get("endpoints"))
    diagnosis = response.get("diagnosis") if isinstance(response.get("diagnosis"), dict) else {}
    limits, steps, checks = ["metadata_not_value_evidence"], [], []
    windowed = any((row.get("field_window") or {}).get("next_field_offset") is not None for row in endpoints)
    if windowed:
        limits.append("fields_windowed")
        steps.append(step("continue", tool="get_api_detail", basis="endpoints[].field_window.next_field_offset"))
    if response.get("description_text"):
        limits.append("description_truncated")
        steps.append(step("continue", tool="get_api_detail", basis="description_text.next_offset"))
    if response.get("file_profiles") or response.get("file_profile"):
        limits.append("profile_is_sample")
    freshness = response.get("freshness") if isinstance(response.get("freshness"), dict) else {}
    if freshness.get("status") and freshness["status"] != "fresh":
        limits.append(f"freshness_{freshness['status']}")
    if any(row.get("callable") is not False for row in endpoints):
        steps.append(step("call_operation", tool="list_operations", basis="endpoints[].operation_id"))
    if response.get("local_tables"):
        steps.append(step("query_local_table", tool="query_file_data", basis="local_tables"))
    if diagnosis:
        code = str(diagnosis.get("cause") or "unknown")
        checks.append(check("operations", "inaccessible" if code == "suspended" else "absent", code=code, source="diagnosis.cause"))
        limits.append("no_callable_operation" if code != "suspended" else "suspension_notice")
    checked = scope("document_metadata", "document_detail", target={"service_id": service_id}, extent="metadata",
                    basis="search_detail", units={"endpoint_count": response.get("endpoint_count"),
                                                  "endpoints_shown": len(endpoints)}, limitations=limits)
    coverage = response.get("coverage") if isinstance(response.get("coverage"), dict) else None
    value_scope = {"version": VERSION, "metadata_only": True,
                   "coverage_ref": "coverage" if coverage else None,
                   "coverage_basis": coverage.get("basis") if coverage else None,
                   "sample_profile": bool(response.get("file_profiles") or response.get("file_profile")),
                   "limitations": ["coverage_is_declaration_or_sample"] if coverage else []}
    return {"outcome": outcome("available", not steps, checked, next_steps=steps),
            "value_scope": value_scope, "checks": checks or None}


def for_operations(response: dict[str, Any]) -> dict[str, Any]:
    """GET 연산 목록. 부정은 이 문서의 저장된 명세에서 부를 수 있는 GET 연산이 없다는 뜻뿐이다."""
    operations = _dicts(response.get("operations"))
    diagnosis = response.get("diagnosis") if isinstance(response.get("diagnosis"), dict) else {}
    checked = scope("operations", "stored_spec", target={"service_id": response.get("service_id")}, extent="complete",
                    basis="search_detail", units={"operations": len(operations)},
                    limitations=["key_need_not_checked"] if any(row.get("needs_service_key") for row in operations) else [])
    if operations:
        limits = list(checked["limitations"])
        if diagnosis.get("cause") == "suspended":
            limits.append("suspension_notice")
        checked["limitations"] = list(dict.fromkeys(limits))
        return outcome("available", False, checked, next_steps=[
            step("call_operation", tool="call_public_api", basis="operations[].operation_id")])
    code = str(diagnosis.get("cause") or "")
    if not code:
        return outcome("unknown", None, checked, reason=("empty_listing_without_cause", "diagnosis"))
    if code == "suspended":
        return outcome("inaccessible", True, checked, reason=(code, "diagnosis.cause"))
    return outcome("absent", True, checked, reason=(code, "diagnosis.cause"),
                   next_steps=[step("alternative_document", tool="search_api_docs", basis="diagnosis.next")])


# --------------------------------------------------------------------------- 공공 API 조회

_PARTIAL_FLAGS = ("unscanned_rows", "more_possible", "partial_file", "scan_diagnosis", "not_called_periods",
                  "list_changed", "stopped")


def _call_partials(summary: dict[str, Any]) -> list[str]:
    found = [key for key in _PARTIAL_FLAGS if summary.get(key)]
    if (summary.get("period_counts") or {}).get("failed"):
        found.append("failed_periods")
    if any(entry.get("more_possible") or entry.get("unscanned_rows") for entry in _dicts(summary.get("periods"))):
        found.append("period_more_possible")
    document = summary.get("document") if isinstance(summary.get("document"), dict) else {}
    if document.get("partial") or document.get("status") == "processing":
        found.append("document_partial")
    return list(dict.fromkeys(found))


def for_call(response: dict[str, Any]) -> dict[str, Any]:
    """공공 API 조회. 받은 응답과 행 선택에 대한 판정이다. 기관 전체의 자료 부재가 아니다."""
    summary = response.get("summary") if isinstance(response.get("summary"), dict) else {}
    diagnosis = response.get("diagnosis") if isinstance(response.get("diagnosis"), dict) else {}
    cause = str(diagnosis.get("cause") or "")
    rows = response.get("rows") if isinstance(response.get("rows"), list) else []
    selected = summary.get("selected_rows", summary.get("rows"))
    received = count(summary.get("scanned_rows"))
    total = count(summary.get("total_count"))
    document = summary.get("document") if isinstance(summary.get("document"), dict) else {}
    partials = _call_partials(summary)
    limits = list(partials)
    if summary.get("sample_preview"):
        limits.append("sample_preview")
    if response.get("truncated") and summary.get("next_row_offset") is not None:
        limits.append("display_window")
    if isinstance(summary.get("text"), dict) and summary["text"].get("next_offset") is not None:
        limits.append("text_window")
    if summary.get("cut_cells"):
        limits.append("cells_cut")
    if summary.get("missing_values"):
        limits.append("missing_value_markers")
    export = summary.get("export") if isinstance(summary.get("export"), dict) else None
    if export and export.get("partial_source"):
        limits.append("export_partial_source")
    kind = "document_text" if document else "rows"
    extent = ("partial" if partials or summary.get("sample_preview") else
              "complete" if total is not None and received is not None and received >= total else "received")
    checked = scope(kind, "provider_response", target={"service_id": response.get("service_id"),
                                                       "operation_id": response.get("operation_id")},
                    conditions_ref="summary.selection" if summary.get("selection") else None, extent=extent,
                    basis="provider_total" if total is not None else "received",
                    units={"received": received, "total": total, "selected": count(selected),
                           "returned": count(summary.get("returned_rows")) if "returned_rows" in summary else len(rows),
                           "pages": count(summary.get("pages"))},
                    limitations=limits)

    if not response.get("ok"):
        if isinstance(response.get("registration"), dict) and response["registration"].get("needed"):
            return outcome("inaccessible", True, checked, reason=("registration", "registration"),
                           next_steps=[step("user_action", state="requires_user", basis="registration.message")])
        if document.get("status") == "processing" or cause == "processing":
            return outcome("partial", False, checked, reason=("processing", "summary.document.status"),
                           next_steps=[step("continue", tool="call_public_api", basis="summary.document.resume")])
        if document.get("progress") and (document.get("progress") or {}).get("failed_pages"):
            return outcome("inaccessible", False, checked, reason=("page_failed", "summary.document.progress.failed_pages"),
                           next_steps=[step("retry_failed_pages", tool="call_public_api", basis="summary.document.resume")])
        if cause:
            return failure(cause, checked, as_cause="too_large_by_request" if cause == "too_large" and not document else None)
        return outcome("unknown", None, checked, reason=("failed_without_cause", "error" if response.get("error") else "ok"))

    # ok=True
    if summary.get("sample_preview") or cause == "sample_preview":
        return outcome("partial", True, checked, reason=("sample_preview", "summary.sample_preview"),
                       next_steps=[step("user_action", state="requires_user", basis="diagnosis.next")])
    if partials:
        csv_only = partials == ["partial_file"] and is_file_data(str(response.get("service_id") or ""))
        scan = summary.get("scan_diagnosis") if isinstance(summary.get("scan_diagnosis"), dict) else {}
        scan_cause = scan.get("cause")
        # 같은 쪽을 되풀이해 주는 응답은 재개해도 진행이 없다. 빈 쪽·구조 불일치는 재개 가능성을 확인하지 못한다.
        resumable = scan_cause not in ("repeated_page", "empty_page", "provider")
        has_resume = bool(summary.get("unscanned_rows") or summary.get("more_possible") or summary.get("not_called_periods")
                          or summary.get("stopped") or (scan.get("next") and resumable) or document.get("resume"))
        if scan_cause == "repeated_page":
            terminal, follow = True, []
        elif csv_only:
            terminal, follow = False, [step("query_local_table", tool="query_file_data", basis="diagnosis.next")]
        elif has_resume:
            basis = ("summary.scan_diagnosis.next" if scan.get("next") and resumable else
                     "summary.document.resume" if document.get("resume") else
                     "summary.note" if summary.get("note") else "diagnosis.next")
            terminal, follow = False, [step("continue", tool="call_public_api", basis=basis)]
        else:
            terminal, follow = (True if partials == ["partial_file"] else None), []
        if export:
            follow = [*follow, step("deliver_export", basis="summary.export")]
        return outcome("partial", terminal, checked, reason=(partials[0], f"summary.{partials[0]}"), next_steps=follow)
    if rows:
        unknown_fields = list(summary.get("unknown_fields") or [])
        match_names = set((summary.get("selection") or {}).get("match") or {})
        if unknown_fields and set(unknown_fields) & match_names:
            return outcome("unknown", False, checked, reason=("match_field_missing", "summary.unknown_fields"),
                           next_steps=[step("change_input", tool="call_public_api", basis="diagnosis.next")])
        steps = []
        if summary.get("next_row_offset") is not None:
            steps.append(step("continue", tool="call_public_api", basis="summary.next_row_offset"))
        if isinstance(summary.get("text"), dict) and summary["text"].get("next_offset") is not None:
            steps.append(step("continue", tool="call_public_api", basis="summary.text.next_offset"))
        if export:
            steps.append(step("deliver_export", basis="summary.export"))
        if unknown_fields:
            checked["limitations"] = list(dict.fromkeys([*checked["limitations"], "fields_missing"]))
        return outcome("available", False if steps else True, checked, next_steps=steps)
    # ok=True이고 보여 줄 행이 없다.
    if document and "search_complete" in document:
        checked["kind"], checked["universe"] = "document_text", "document"
        if document.get("search_complete"):
            return outcome("absent", True, checked, reason=("no_match", "summary.document.search_complete"))
        return outcome("partial", False, checked, reason=("search_incomplete", "summary.document.search_complete"),
                       next_steps=[step("continue", tool="call_public_api", basis="summary.document.resume")])
    if summary.get("window_past_end") or summary.get("selection_status") == "no_display_fields":
        code = "window_past_end" if summary.get("window_past_end") else "no_display_fields"
        return outcome("unknown", False, checked, reason=(code, f"summary.{'window_past_end' if code == 'window_past_end' else 'selection_status'}"),
                       next_steps=[step("change_input", tool="call_public_api", basis="summary.row_offset")])
    if cause == "no_data" and diagnosis.get("set_params"):
        # 코드를 직접 지정한 축이 있어 값 없음이 자료 부재인지 코드 불일치인지 아직 모른다. 전부(ALL)로 한 번 더 부르면 가려진다.
        return outcome("unknown", False, checked, reason=(cause, "diagnosis.cause"),
                       next_steps=[step("change_input", tool="call_public_api", basis="diagnosis.set_params")])
    if cause in ("no_data", "no_match", "empty") and diagnosis.get("next") != STANDARD_EXACT_HINT:
        if cause != "no_match" and total is None and not summary.get("provider_result"):
            checked["extent"] = "unverified"
        return outcome("absent", True, checked, reason=(cause, "diagnosis.cause"))
    if cause:
        # 0건이지만 빈 봉투·마지막 쪽 뒤·표준 정확일치 같은 모호함은 자료 없음으로 읽지 않는다.
        verdict, terminal, follow = _CAUSES.get(cause, ("unknown", None, None))
        steps = [step(follow[0], tool=follow[2] or "call_public_api", state=follow[1], basis="diagnosis.next")] if follow else (
            [step("change_input", tool="call_public_api", basis="diagnosis.next")] if cause != "provider" else [])
        return outcome("unknown", False if steps else None, checked, reason=(cause, "diagnosis.cause"), next_steps=steps)
    return outcome("unknown", None, checked, reason=("empty_without_diagnosis", "rows"))


def value_scope_call(response: dict[str, Any]) -> dict[str, Any] | None:
    """받은 값의 시점·수신·선택·표시 범위. 응답이 직접 낸 수와 관측만 옮기고 지역·모집단은 확인한 적이 없으면 null이다."""
    summary = response.get("summary") if isinstance(response.get("summary"), dict) else {}
    rows = response.get("rows") if isinstance(response.get("rows"), list) else []
    if not response.get("ok") or (not rows and not summary.get("periods")):
        return None
    selection = summary.get("selection") if isinstance(summary.get("selection"), dict) else {}
    roles = summary.get("date_roles") if isinstance(summary.get("date_roles"), dict) else {}
    observed = {name: {"min": entry.get("min"), "max": entry.get("max"), "role": roles.get(name, "unknown")}
                for name, entry in (summary.get("date_fields") or {}).items() if isinstance(entry, dict)}
    periods = _dicts(summary.get("periods"))
    limits = ["region_not_identified", "population_not_identified"]
    if summary.get("sample_preview"):
        limits.append("sample_preview")
    if _call_partials(summary):
        limits.append("partial_receive")
    if summary.get("next_row_offset") is not None:
        limits.append("display_window")
    if summary.get("missing_values"):
        limits.append("missing_value_markers")
    return {"version": VERSION,
            "requested": {"conditions_ref": "summary.selection" if selection else None,
                          "match_fields": sorted((selection.get("match") or {})) or None,
                          "periods": ({"count": len(periods), "first": periods[0].get("period"), "last": periods[-1].get("period"),
                                       "not_called": count(len(summary.get("not_called_periods") or [])) or None}
                                      if periods else None)},
            "provided": {"time": observed or None, "time_basis": "observed_in_received_rows" if observed else None,
                         "region": None, "population": None,
                         "units_ref": "summary.units" if summary.get("units") else None},
            "received": {"rows": count(summary.get("scanned_rows")), "total": count(summary.get("total_count")),
                         "pages": count(summary.get("pages")), "skipped_rows": count(summary.get("skipped_rows")),
                         "unscanned_rows": count(summary.get("unscanned_rows"))},
            "selected": {"rows": count(summary.get("selected_rows", summary.get("rows")))},
            "displayed": {"rows": count(summary.get("returned_rows")) if "returned_rows" in summary else len(rows),
                          "row_offset": count(summary.get("row_offset")), "next_row_offset": summary.get("next_row_offset")},
            "limitations": limits}


# --------------------------------------------------------------------------- 파일 표 질의

def for_file(answer: dict[str, Any], result: dict[str, Any] | None = None) -> dict[str, Any]:
    """로컬 표 질의. 판정 대상은 고른 표 하나다. 묶음 전체·원기관 전체의 판정이 아니다."""
    service_id = answer.get("service_id")
    diagnosis = answer.get("diagnosis") if isinstance(answer.get("diagnosis"), dict) else {}
    if not answer.get("ok"):
        cause = str(diagnosis.get("cause") or "")
        checked = scope("table_query", "local_table", target={"service_id": service_id}, basis="local_copy",
                        extent=None)
        if cause == "no_local_table":
            follow = diagnosis.get("next") == NO_LOCAL_TABLE["next"]
            return outcome("inaccessible", not follow, checked, reason=(cause, "diagnosis.cause"),
                           next_steps=[step("alternative_route", tool="call_public_api", basis="diagnosis.next")] if follow else [])
        if cause in ("daily_requests", "daily_bytes") and diagnosis.get("retry_at"):
            # 같은 문서를 읽는 연산이 있으면 지금 갈 수 있는 길이 있고, 없으면 상한이 풀릴 때까지 이 경로에서 할 일이 없다.
            if isinstance(diagnosis.get("alternative"), dict):
                return outcome("inaccessible", False, checked, reason=(cause, "diagnosis.cause"),
                               next_steps=[step("alternative_route", tool="call_public_api", basis="diagnosis.alternative"),
                                           step("retry", tool="query_file_data", state="deferred", basis="diagnosis.retry_at")])
            return outcome("inaccessible", True, checked, reason=(cause, "diagnosis.cause"),
                           next_steps=[step("retry", tool="query_file_data", state="deferred", basis="diagnosis.retry_at")])
        if cause:
            return failure(cause, checked)
        if "tables" in answer:
            return outcome("unknown", False, checked, reason=("table_selection_required", "tables"),
                           next_steps=[step("change_input", tool="query_file_data", basis="tables")])
        return outcome("unknown", False, checked, reason=("request_rejected", "error"),
                       next_steps=[step("change_input", tool="query_file_data", basis="error")])
    payload = result or {}
    source = payload.get("source") if isinstance(payload.get("source"), dict) else {}
    aggregated = bool(payload.get("aggregated"))
    sql = payload.get("mode") == "sql"
    filtered = count(payload.get("filtered_rows") if aggregated else payload.get("matched_rows"))
    matched = count(payload.get("matched_rows"))
    total_rows = count(source.get("total_rows"))
    unavailable = _dicts(answer.get("unavailable_files"))
    limits = ["selected_table_only"]
    if unavailable:
        limits.append("bundle_files_unavailable")
    if answer.get("truncated"):
        limits.append("display_window" if answer.get("next_offset") is not None else "result_window")
    if answer.get("cut_fields"):
        limits.append("cells_cut")
    if source.get("dropped_rows"):
        limits.append("rows_dropped_at_read")
    checked = scope("table_query", "selected_table", target={"service_id": service_id, "table": answer.get("table")},
                    extent="complete", basis="local_copy",
                    units={"source_rows": total_rows, "filtered": filtered, "matched": matched,
                           "returned": len(answer.get("rows") or [])}, limitations=limits)
    text = answer.get("text") if isinstance(answer.get("text"), dict) else None
    more = answer.get("next_offset") is not None or (text is not None and text.get("next_offset") is not None)
    found = (bool(answer.get("rows")) or text is not None) and (filtered != 0 if not sql else matched != 0)
    if found:
        steps = [step("continue", tool="query_file_data", basis="next_offset" if answer.get("next_offset") is not None else "text.next_offset")] if more else []
        return outcome("available", False if steps else True, checked, next_steps=steps)
    if total_rows == 0:
        return outcome("inaccessible", True, checked, reason=("empty_table", "source.total_rows"))
    if unavailable:
        return outcome("partial", True, checked, reason=("bundle_files_unavailable", "unavailable_files"))
    seen = bool(answer.get("observed_values"))
    return outcome("absent", not seen, checked, reason=("no_matching_rows", "basis"),
                   next_steps=[step("change_input", tool="query_file_data", basis="observed_values")] if seen else [])


def value_scope_file(answer: dict[str, Any], result: dict[str, Any], *, table: dict[str, Any] | None = None,
                     offset: int = 0, where: bool = False) -> dict[str, Any] | None:
    """로컬 표 질의가 낸 수치 사실. basis 문장을 되파싱하지 않고 질의 서버가 준 필드를 그대로 쓴다."""
    if not answer.get("ok"):
        return None
    source = result.get("source") if isinstance(result.get("source"), dict) else {}
    sql = result.get("mode") == "sql"
    aggregated = bool(result.get("aggregated"))
    limits = ["selected_table_only"]
    if answer.get("unavailable_files"):
        limits.append("bundle_files_unavailable")
    if answer.get("cut_fields"):
        limits.append("cells_cut")
    return {"version": VERSION,
            "requested": {"mode": "sql" if sql else "structured", "filtered": where or None},
            "provided": {"table": answer.get("table"), "sheet": (table or {}).get("sheet"),
                         "source": {key: source.get(key) for key in ("name", "origin", "fetched_at", "modified_at", "bytes", "encoding", "dropped_rows")
                                    if source.get(key) is not None},
                         "region": None, "population": None, "time": None},
            "received": {"source_rows": count(source.get("total_rows"))},
            "selected": {"filtered_rows": count(result.get("filtered_rows")) if aggregated else count(result.get("matched_rows")),
                         "matched_rows": count(result.get("matched_rows")), "aggregated": aggregated},
            "displayed": {"rows": len(answer.get("rows") or []), "offset": offset,
                          "next_offset": answer.get("next_offset")},
            "limitations": limits}


# --------------------------------------------------------------------------- 기관 문서

def for_agency(result: dict[str, Any]) -> dict[str, Any]:
    """기관 문서 읽기. 확보한 글과 요청한 쪽 범위에 대한 판정이다. 사이트·첨부 전체의 판정이 아니다."""
    source = result.get("source") if isinstance(result.get("source"), dict) else {}
    progress = result.get("progress") if isinstance(result.get("progress"), dict) else None
    diagnosis = result.get("diagnosis") if isinstance(result.get("diagnosis"), dict) else {}
    fmt = source.get("format")
    limits = ["agency_text_only"]
    if fmt == "html":
        limits.append("static_html_only")
        if source.get("render_notice"):
            limits.append("js_rendering_possible")
    if source.get("partial"):
        limits.append("preview_only")
    if fmt == "pdf":
        limits.append("no_ocr")
    units = {"total_chars": result.get("total_chars"), "text_offset": result.get("text_offset")}
    if progress:
        units.update(completed_pages=len(progress.get("completed_pages") or []), failed_pages=len(progress.get("failed_pages") or []),
                     unread_pages=len(progress.get("unread_pages") or []), total_pages=progress.get("total_pages"))
    matching = "match_found" in result
    extent = ("complete" if result.get("search_complete") else "partial") if matching else (
        "page_range" if progress and not progress.get("document_complete") else "document")
    checked = scope("document_text", "agency_document", target={"format": fmt, "start_origin": result.get("start_origin") or None},
                    extent=extent, basis="received_text", units=units, limitations=limits)
    if not result.get("ok") and not progress:
        cause = str(diagnosis.get("cause") or "")
        return failure(cause, checked) if cause else outcome("unknown", None, checked, reason=("failed_without_cause", "ok"))
    if progress:
        if progress.get("out_of_range"):
            return outcome("unknown", False, checked, reason=("page_out_of_range", "progress.out_of_range"),
                           next_steps=[step("change_input", tool="read_agency_document", basis="progress.total_pages")])
        status = result.get("status")
        if status == "processing":
            return outcome("partial", False, checked, reason=("processing", "status"),
                           next_steps=[step("continue", tool="read_agency_document", basis="progress")])
        failed, unread = progress.get("failed_pages") or [], progress.get("unread_pages") or []
        if failed and not result.get("ok"):
            return outcome("inaccessible", False, checked, reason=("page_failed", "progress.failed_pages"),
                           next_steps=[step("retry_failed_pages", tool="read_agency_document", basis="progress.failed_pages")])
        if matching and result.get("match_found"):
            more = result.get("next_offset") is not None
            return outcome("available", not more, checked, next_steps=[
                step("continue", tool="read_agency_document", basis="next_offset")] if more else [])
        if matching and result.get("search_complete"):
            return outcome("absent", True, checked, reason=("no_match", "search_complete"))
        if failed or unread or matching:
            return outcome("partial", False, checked, reason=("pages_remaining" if unread else "page_failed" if failed else "search_incomplete",
                                                              "progress"),
                           next_steps=[step("continue", tool="read_agency_document", basis="progress.next_page")])
    if matching:
        if result.get("match_found"):
            more = result.get("next_offset") is not None
            return outcome("available", not more, checked, next_steps=[
                step("continue", tool="read_agency_document", basis="next_offset")] if more else [])
        if result.get("search_complete"):
            return outcome("absent", True, checked, reason=("no_match", "search_complete"))
        return outcome("partial", True, checked, reason=("preview_only", "source.partial"))
    more = result.get("next_offset") is not None
    return outcome("available", not more, checked, next_steps=[
        step("continue", tool="read_agency_document", basis="next_offset")] if more else [])


# --------------------------------------------------------------------------- 법령·행정규칙·자치법규

_OFFICIAL = ("official_source", "requires_user", None)


def for_listing(result: dict[str, Any], *, tool: str, kind: str) -> dict[str, Any]:
    """법령·규칙 목록 검색. 공급자 목록 질의의 판정이며 본문 수신이 아니다."""
    diagnosis = result.get("diagnosis") if isinstance(result.get("diagnosis"), dict) else {}
    rows = _dicts(result.get("rows"))
    total, received = count(result.get("total")), count(result.get("received_rows"))
    received = len(rows) if received is None else received  # 법령 목록은 거르지 않으므로 받은 행이 곧 보낸 행이다.
    page = count(result.get("page"))
    limits = ["list_only_body_not_fetched"]
    if result.get("jurisdiction"):
        limits.append("agency_name_filter_on_received_rows")
    if result.get("next_page") is not None:
        limits.append("later_pages")
    if count(result.get("excluded_mismatches")):
        limits.append("rows_excluded_by_filter")
    checked = scope(kind, "provider_list_query", target={"scope": result.get("scope"), "status": result.get("status_filter")},
                    conditions_ref="query", extent="page", basis="provider_total" if total is not None else None,
                    units={"total": total, "received": received, "returned": len(rows),
                           "page": page}, limitations=limits)
    if not result.get("ok"):
        cause = str(diagnosis.get("cause") or "")
        return failure(cause, checked) if cause else outcome("unknown", None, checked, reason=("failed_without_cause", "ok"))
    more = result.get("next_page") is not None
    if rows:
        steps = [step("continue", tool=tool, basis="next_page")] if more else []
        return outcome("available", not more, checked, next_steps=steps)
    if total == 0:
        checked["extent"] = "complete"
        return outcome("absent", True, checked, reason=("provider_total_zero", "total"))
    if total and received == 0:
        return outcome("unknown", False, checked, reason=("page_past_last", "page"),
                       next_steps=[step("change_input", tool=tool, basis="page")])
    # 공급자는 양의 건수를 알렸지만 받은 쪽 안의 필터가 모두 걸렀다.
    if more or (page or 1) > 1 or (total is not None and received < total):
        steps = ([step("continue", tool=tool, basis="next_page")] if more else
                 [step("change_input", tool=tool, basis="page")] if (page or 1) > 1 else [])
        return outcome("partial", False if steps else True, checked, reason=("filtered_page_empty", "excluded_mismatches"),
                       next_steps=steps)
    return outcome("absent", True, checked, reason=("filtered_all_received_rows", "excluded_mismatches"))


def for_text_read(result: dict[str, Any], *, tool: str, kind: str) -> dict[str, Any]:
    """법령·규칙 본문 읽기. 확보한 글에 대한 판정이며 법적 적용·현행 여부의 결론이 아니다."""
    diagnosis = result.get("diagnosis") if isinstance(result.get("diagnosis"), dict) else {}
    status = result.get("text_status")
    mode = result.get("mode")
    limits = ["text_obtained_only", "no_legal_conclusion"]
    if mode == "toc":
        limits.append("table_of_contents_not_body")
    if status in ("partial", "unavailable"):
        limits.append("units_unavailable")
    if result.get("body_scope") == "article":
        limits.append("single_article_body")
    unavailable = len(result.get("unavailable_units") or [])
    units = {"total_units": result.get("total_units"), "text_units": result.get("text_units"), "unavailable_units": unavailable or None,
             "total_chars": result.get("total_chars"), "text_offset": result.get("text_offset")}
    if mode == "match":
        units.update(total_matches=result.get("total_matches"), omitted_matches=result.get("omitted_matches"))
    checked = scope(kind, "obtained_text", target={"mode": mode, "serial": result.get("law_serial") or result.get("serial")},
                    extent="complete" if mode == "match" and result.get("search_complete") else
                    "window" if result.get("next_offset") is not None else "obtained" if status == "available" else "partial",
                    basis="official_text", units=units, limitations=limits)
    official = [step("official_source", state="requires_user", basis="source.url")]
    if status is None:
        cause = str(diagnosis.get("cause") or "")
        return failure(cause, checked) if cause else outcome("unknown", None, checked, reason=("failed_without_cause", "ok"))
    if status == "unavailable":
        return outcome("unknown", True, checked, reason=(str(diagnosis.get("cause") or "no_text"), "diagnosis.cause"), next_steps=official)
    more = result.get("next_offset") is not None
    if mode == "match":
        total = count(result.get("total_matches"))
        if total:
            omitted = bool(count(result.get("omitted_matches")))
            steps = [step("continue", tool=tool, basis="guidance")] if omitted else []
            if omitted:
                checked["limitations"] = list(dict.fromkeys([*checked["limitations"], "matches_omitted"]))
            return outcome("available", False if steps else True, checked, next_steps=steps)
        if result.get("search_complete"):
            checked["limitations"] = list(dict.fromkeys([*checked["limitations"], "literal_match_only"]))
            return outcome("absent", True, checked, reason=("no_literal_match", "search_complete"))
        return outcome("partial", True, checked, reason=("partial_text", "diagnosis.cause"), next_steps=official)
    steps = [step("continue", tool=tool, basis="continuation")] if more else []
    if status == "partial":
        return outcome("partial", False if steps else True, checked, reason=("partial_text", "diagnosis.cause"),
                       next_steps=steps or official)
    return outcome("available", False if steps else True, checked, next_steps=steps)


def value_scope_text(result: dict[str, Any]) -> dict[str, Any] | None:
    """본문 읽기가 확보한 글의 판본·읽은 구간. 시행일이 사건에 적용된다는 뜻이 아니다."""
    if result.get("text_status") is None:
        return None
    law = result.get("law") if isinstance(result.get("law"), dict) else result.get("regulation") if isinstance(result.get("regulation"), dict) else {}
    return {"version": VERSION,
            "requested": {"mode": result.get("mode")},
            "provided": {"effective_date": law.get("effective_date") or None, "promulgation_date": law.get("promulgation_date") or None,
                         "current_marker": law.get("current") or None, "body_scope": result.get("body_scope"),
                         "source_url": (result.get("source") or {}).get("url")},
            "received": {"total_units": result.get("total_units"), "text_units": result.get("text_units"),
                         "unavailable_units": len(result.get("unavailable_units") or [])},
            "selected": {"number": result.get("number"), "kind": result.get("kind")},
            "displayed": {"offset": result.get("text_offset"), "total_chars": result.get("total_chars"),
                          "next_offset": result.get("next_offset"), "sha256": result.get("sha256")},
            "limitations": ["effective_date_not_case_applicability"]}


# --------------------------------------------------------------------------- 지역·지침·허락

def for_region(response: dict[str, Any]) -> dict[str, Any]:
    """지역 이름표. 이름표 안에서의 판정이며 장소 자체의 존재 여부가 아니다."""
    regions = _dicts(response.get("regions"))
    resolution = response.get("resolution") if isinstance(response.get("resolution"), dict) else {}
    checked = scope("region_table", "supported_region_table", extent="complete", basis="static_table",
                    units={"matches": count(resolution.get("match_count")), "returned": len(regions)},
                    limitations=["sido_sigungu_only", "representative_point_only"])
    if not regions:
        return outcome("out_of_scope", False, checked, reason=("no_match_in_table", "resolution.match_count"),
                       next_steps=[step("change_input", tool="lookup_region", basis="resolution.note")])
    if resolution.get("complete"):
        return outcome("available", True, checked)
    if resolution.get("ambiguous"):
        return outcome("unknown", False, checked, reason=("ambiguous", "resolution.ambiguous"),
                       next_steps=[step("change_input", tool="lookup_region", basis="resolution.note")])
    code = "unresolved_sub_level" if resolution.get("unresolved") else "requested_level_mismatch"
    return outcome("partial", False, checked, reason=(code, "resolution.unresolved" if code.startswith("unres") else "resolution.complete"),
                   next_steps=[step("change_input", tool="lookup_region", basis="resolution.note")])


def for_playbook(result: dict[str, Any]) -> dict[str, Any]:
    """내장 지침 이름표. 공공자료의 부재와 다른 대상이다."""
    names = len(result.get("playbooks") or [])
    checked = scope("guidance_table", "builtin_playbook_names", extent="complete", basis="static_table",
                    units={"playbooks": names or None})
    if result.get("ok") and "content" in result:
        return outcome("available", True, checked)
    if result.get("ok"):
        return outcome("available", True, checked)
    return outcome("absent", False, checked, reason=("unknown_playbook_name", "error"),
                   next_steps=[step("change_input", tool="read_playbook", basis="playbooks")])


def for_license_report(report: dict[str, Any]) -> dict[str, Any]:
    """이용허락 보고. 업무 값의 부재와 다른 대상이며, 보고를 받으면 장부가 비워지므로 같은 호출을 반복할 일이 없다."""
    from .license_ledger import UNCHECKED, UNREADABLE

    rows = _dicts(report.get("documents"))
    unreadable = [row for row in rows if row.get("license") in (UNREADABLE, UNCHECKED)]
    checked = scope("license_report", "request_ledger", extent="complete", basis="portal_license_text",
                    units={"documents": len(rows), "unreadable": len(unreadable) or None},
                    limitations=["ledger_cleared_after_report"])
    if not rows:
        return outcome("absent", True, checked, reason=("empty_ledger", "documents"))
    if unreadable:
        return outcome("partial", True, checked, reason=("license_unreadable_or_unchecked", "documents[].license"))
    return outcome("available", True, checked)
