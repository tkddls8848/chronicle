"""모든 도구 응답의 공통 판정(summary.outcome)·값 범위(summary.value_scope) 계약 표.

새 표를 따로 둔 이유: 이 판정은 도구마다 흩어져 있던 진단 위에 얹는 새 공통 계약이라 기존 표에 맞는 줄이 없다.
기존 표의 서버·파일·법령·기관 문서 사례는 이 표가 같은 가짜 서버·가짜 기관으로 구동한다. 외부 네트워크·운영 저장소는 쓰지 않는다.
"""

import asyncio
import json

import httpx
import pytest

from dataportal_search.mcp import agency_documents, evidence_observations, outcome as outcome_module, server
from dataportal_search.mcp.license_ledger import LicenseLedger
from dataportal_search.mcp.publicapi.caller import MissingServiceKeyError, PublicApiResult
from dataportal_search.mcp.publicapi.models import PublicApiError
from tests.dataportal_search.mcp.helpers import use_search
from tests.dataportal_search.mcp.publicapi.helpers import detail_document, endpoint, simple_document
from tests.dataportal_search.mcp.test_file_query import NOT_FILE_SID, RESULT as FILE_RESULT, SID, TABLES, handler_for
from tests.dataportal_search.mcp import test_law_search as law_fixtures

SHAPE = {"version", "verdict", "terminal", "scope_checked", "reason", "next"}
STEP = {"kind", "tool", "state", "basis"}
STATES = {"ready", "requires_user", "deferred", "unavailable"}


def call(mcp, tool, **arguments):
    return asyncio.run(mcp.call_tool(tool, arguments))[1]


def judged(body):
    """공통 형식과 terminal·next 일관성을 확인하고 판정을 돌려준다."""
    found = body["summary"]["outcome"]
    assert set(found) == SHAPE and found["version"] == 1
    assert found["verdict"] in outcome_module.VERDICTS
    assert found["terminal"] in (True, False, None)
    assert {"kind", "universe", "extent", "limitations"} <= set(found["scope_checked"])
    for item in found["next"]:
        assert set(item) == STEP and item["state"] in STATES
    if found["terminal"] is False:
        assert found["next"], "terminal=false는 구체적인 후속 단계가 있다는 뜻이다"
    if found["terminal"] is True:
        assert not [item for item in found["next"] if item["kind"] in ("continue", "retry") and item["state"] == "ready"]
    if found["reason"] is not None:
        assert set(found["reason"]) == {"code", "source"} and found["reason"]["code"]
    return found


def expect(body, verdict, terminal, reason=None):
    found = judged(body)
    assert (found["verdict"], found["terminal"]) == (verdict, terminal), found
    assert (found["reason"] or {}).get("code") == reason, found
    return found


# --------------------------------------------------------------------------- 검색·상세·연산·지역·지침·허락

SCOPE_ALL_DISJOINT = {"version": 1, "universe": "retrieved_candidates", "inventory_complete": False,
                      "requested_scope": {"region": {"resolved": True, "name": "서울특별시", "code": "11000", "level": "sido"},
                                          "period": {"resolved": True, "start": "2023-01-01", "end": "2023-12-31"}},
                      "documents": {"checked": 2, "compatible": 0, "disjoint": 2, "unknown": 0},
                      "limitations": ["retrieved_candidates_only", "inventory_not_checked"]}
ITEM_LIST = {"service_id": "openapi_new:1", "list_id": "a", "visited_nodes": 1, "queued_nodes": 0, "max_visited_depth": 1}
# Search가 낸 지역 목록(region_inventory)의 원 모양. 서버는 목록·수만 내고 대상이 같은지는 모델이 판단한다.
INVENTORY = {"version": 1, "region": {"code": "11000", "name": "서울특별시", "unit": "sido"},
             "map": {"generation": "g", "complete": True},
             "counts": {"confirmed": 2, "jurisdiction": 1, "parent_region": 0, "nation": 3, "other_regions": 4, "unknown_scope": 9},
             "documents": {"confirmed": [{"service_id": "fileData_csv:a", "name": "가", "basis": ["declared"]},
                                         {"service_id": "fileData_csv:b", "name": "나", "basis": ["observed"]}],
                           "jurisdiction": [{"service_id": "fileData_csv:c", "name": "다", "basis": ["jurisdiction"]}]},
             "parent": None, "offset": 0, "truncated": False, "next_offset": None}
INVENTORY_EMPTY = {**INVENTORY, "counts": {**INVENTORY["counts"], "confirmed": 0, "jurisdiction": 0},
                   "documents": {"confirmed": [], "jurisdiction": []}}
INVENTORY_STALE = {"version": 1, "region": INVENTORY["region"], "map": {"generation": "g", "complete": False, "reasons": ["generation_mismatch"]}}
INVENTORY_PAGED = {**INVENTORY, "truncated": True, "next_offset": 3}
# 관련도 순 목록(order=relevance): 구간별 건수는 목록 전체 기준이다. high가 0이어도 서버가 absent를 내지 않는다
INVENTORY_NONE_ONLY = {**INVENTORY, "order": "relevance", "bands": {"high": 0, "low": 0, "none": 3}}
SEARCH_CASES = [
    # id, 검색 응답, 항목 검색 켜짐, 판정
    ("hits", {"results": [{"service_id": "openapi_new:1", "name": "문서"}]}, False, ("available", False, None)),
    ("no-candidates", {"results": []}, False, ("absent", False, "no_candidates")),
    ("index-not-ready", {"results": [], "data_ready": False}, False, ("inaccessible", False, "data_not_ready")),
    ("zero-hits-but-lists-collecting", {"results": [], "detail_items": [], "detail_items_status": {
        "state": "ready", "searched_lists": 1, "collecting_lists": [ITEM_LIST]}}, True, ("partial", False, "lists_collecting")),
    ("hits-with-truncated-items", {"results": [{"service_id": "openapi_new:1"}], "detail_items": [], "detail_items_status": {
        "state": "ready", "truncated": True}}, True, ("available", False, None)),
    # Search가 후보에 대해 계산한 지역·기간 범위 사실(scope_check). 후보 전부가 서로소일 때만 out_of_scope다.
    ("scope-all-candidates-disjoint", {"results": [{"service_id": "openapi_new:1"}], "scope_check": SCOPE_ALL_DISJOINT}, False,
     ("out_of_scope", False, "candidates_outside_requested_scope")),
    ("scope-some-candidates-disjoint", {"results": [{"service_id": "openapi_new:1"}], "scope_check": {
        **SCOPE_ALL_DISJOINT, "documents": {"checked": 3, "compatible": 1, "disjoint": 2, "unknown": 0}}}, False,
     ("available", False, None)),
    ("scope-disjoint-but-unknown-remain", {"results": [{"service_id": "openapi_new:1"}], "scope_check": {
        **SCOPE_ALL_DISJOINT, "documents": {"checked": 3, "compatible": 0, "disjoint": 2, "unknown": 1}}}, False,
     ("available", False, None)),
    ("scope-never-trusts-a-collection-wide-claim", {"results": [{"service_id": "openapi_new:1"}], "scope_check": {
        **SCOPE_ALL_DISJOINT, "universe": "eligible_collection", "inventory_complete": True}}, False, ("available", False, None)),
    ("scope-without-hits-keeps-absent", {"results": [], "scope_check": SCOPE_ALL_DISJOINT}, False, ("absent", False, "no_candidates")),
    ("scope-index-not-ready-wins", {"results": [{"service_id": "openapi_new:1"}], "data_ready": False, "scope_check": SCOPE_ALL_DISJOINT},
     False, ("inaccessible", False, "data_not_ready")),
    # 지역 목록: 후보가 없어도 목록이 있으면 문서를 열어 판단하게 하고, 어떤 경우에도 absent를 내지 않는다.
    ("region-list-without-hits-is-not-absent", {"results": [], "region_inventory": INVENTORY}, False, ("available", False, None)),
    ("region-list-with-hits", {"results": [{"service_id": "openapi_new:1"}], "region_inventory": INVENTORY}, False, ("available", False, None)),
    ("region-list-empty-is-not-absent", {"results": [], "region_inventory": INVENTORY_EMPTY}, False,
     ("unknown", False, "region_inventory_target_unjudged")),
    ("region-list-stale-is-not-absent", {"results": [], "region_inventory": INVENTORY_STALE}, False,
     ("unknown", False, "region_inventory_target_unjudged")),
    ("region-list-paged", {"results": [], "region_inventory": INVENTORY_PAGED}, False, ("available", False, None)),
    ("region-list-ranked-with-only-none-is-not-absent", {"results": [], "region_inventory": INVENTORY_NONE_ONLY}, False,
     ("available", False, None)),
]


@pytest.mark.parametrize("case,payload,items,expected", SEARCH_CASES, ids=[row[0] for row in SEARCH_CASES])
def test_search_outcome_judges_only_the_candidates_it_returned(monkeypatch, case, payload, items, expected):
    if items:
        monkeypatch.setenv("NARA_DATAPORTAL_DETAIL_ITEMS", "1")
    use_search(monkeypatch, lambda request: httpx.Response(200, json=payload if request.url.path.endswith("/search") else {}))
    mcp = server.create_server()
    body = call(mcp, "search_api_docs", query="테스트")
    found = expect(body, *expected)
    # 후보는 값 근거가 아니며 범위는 이번 검색이 돌려준 후보뿐이다. 수집 자료 전체의 부재를 말하지 않는다.
    assert found["scope_checked"]["universe"] == "retrieved_candidates" and found["scope_checked"]["kind"] == "candidates"
    assert "candidates_not_value_evidence" in found["scope_checked"]["limitations"]
    assert body["total"] == len(body["results"]) and "data_ready" in body
    if case == "hits-with-truncated-items":
        assert body["summary"]["outcome_checks"][0]["verdict"] == "partial"
    if case == "scope-all-candidates-disjoint":
        # 후보 집합에 대한 판정이다. 요청 범위를 밝히고 수집 자료 전체를 검사하지 않았다고 적는다.
        assert found["scope_checked"]["target"] == {"region": "서울특별시", "period": "2023-01-01/2023-12-31"}
        assert "inventory_not_checked" in found["scope_checked"]["limitations"]
        assert found["scope_checked"]["units"]["scope_disjoint"] == 2 and found["next"][0]["kind"] == "change_input"
    if case == "scope-some-candidates-disjoint":
        assert [row["check"] for row in body["summary"]["outcome_checks"]] == ["requested_scope"]
    if case.startswith("scope-never") or case == "scope-disjoint-but-unknown-remain":
        assert found["scope_checked"]["universe"] == "retrieved_candidates" and found["verdict"] != "out_of_scope"
    if case.startswith("region-list"):
        assert found["verdict"] != "absent"
        shown, limits = found["scope_checked"]["units"], found["scope_checked"]["limitations"]
        if case in ("region-list-without-hits-is-not-absent", "region-list-with-hits", "region-list-paged",
                    "region-list-ranked-with-only-none-is-not-absent"):
            # 「지역 목록 N건 전부」와 완전성·남은 범위 미상을 scope_checked에 싣는다
            assert (shown["region_inventory_documents"], shown["region_inventory_shown"], shown["region_unknown_scope"]) == (3, 3, 9)
            assert {"region_inventory_complete", "region_unknown_scope_remains"} <= set(limits) and "region_inventory_incomplete" not in limits
            assert found["next"][0]["basis"] in ("region_inventory.documents[].service_id", "results[].service_id")
            assert found["scope_checked"]["target"] == {"region": "서울특별시"}
        # 관련도 구간별 건수는 목록이 관련도 순일 때만 싣는다(순서를 주장하지 않는 목록에는 없다)
        assert ("region_inventory_high" in shown) is (case == "region-list-ranked-with-only-none-is-not-absent")
        if case == "region-list-ranked-with-only-none-is-not-absent":
            assert (shown["region_inventory_high"], shown["region_inventory_low"], shown["region_inventory_none"]) == (0, 0, 3)
            assert body["region_inventory"]["bands"] == {"high": 0, "low": 0, "none": 3} and body["region_inventory"]["order"] == "relevance"
        if case == "region-list-paged":
            assert "region_inventory_paged" in limits and body["summary"]["outcome_checks"][0]["reason"]["code"] == "region_inventory_paged"
            assert body["region_inventory"]["next_offset"] == 3 and body["region_inventory"]["truncated"] is True
        if case == "region-list-stale-is-not-absent":
            assert "region_inventory_incomplete" in limits and "region_inventory_complete" not in limits
            assert body["summary"]["outcome_checks"][0]["reason"]["code"] == "region_inventory_incomplete"
            assert set(body["region_inventory"]) == {"region", "complete", "reasons"}


def test_scope_verdict_ignores_documents_when_list_items_were_returned():
    # 목록 항목은 Search가 범위를 검사하지 않는다. 문서 후보가 전부 서로소여도 항목이 있으면 범위 밖이라고 하지 않는다.
    projected = {"results": [{"service_id": "openapi_new:1"}], "detail_items": [{"service_id": "openapi_new:1", "list_id": "a"}]}
    assert outcome_module.for_search(projected, scope_check=SCOPE_ALL_DISJOINT)["outcome"]["verdict"] == "available"
    assert outcome_module.for_search({"results": projected["results"]}, scope_check=SCOPE_ALL_DISJOINT)["outcome"]["verdict"] == "out_of_scope"


DOC = {"service_id": "openapi_new:19990009", "name": "문서", "description": "가" * 500, "coverage": {"basis": "metadata"},
       "endpoints": [{"endpoint_id": "e", "operation_id": "read", "method": "GET", "url": "https://8.8.8.8/read"}]}


@pytest.mark.parametrize("case,payload,arguments,expected", [
    ("callable-and-long-description", DOC, {}, ("available", False, None)),
    ("no-endpoints-keeps-metadata-verdict", {"service_id": "openapi_new:1", "endpoints": []}, {}, ("available", True, None)),
    ("description-window", {**DOC, "description": "가" * 5000}, {"text_offset": 0}, ("available", False, None)),
    ("last-description-window", {**DOC, "description": "짧다"}, {"text_offset": 0}, ("available", True, None)),
])
def test_detail_outcome_separates_metadata_from_operations_and_windows(monkeypatch, case, payload, arguments, expected):
    use_search(monkeypatch, lambda request: httpx.Response(200, json=payload))
    body = call(server.create_server(), "get_api_detail", service_id=payload["service_id"], **arguments)
    found = expect(body, *expected)
    assert found["scope_checked"]["kind"] in ("document_metadata", "document_text")
    if case == "no-endpoints-keeps-metadata-verdict":
        [check] = body["summary"]["outcome_checks"]
        assert check["verdict"] == "absent" and check["reason"]["code"] == body["diagnosis"]["cause"] == "no_spec"
    if case == "callable-and-long-description":
        assert body["summary"]["value_scope"]["metadata_only"] is True
        assert body["summary"]["value_scope"]["coverage_basis"] == "metadata"
        assert "description_truncated" in found["scope_checked"]["limitations"]


def _listing_payload(case):
    if case == "get":
        return detail_document([endpoint()])
    if case == "no-spec":
        return {"service_id": "openapi_new:1", "endpoints": []}
    return detail_document([endpoint(method="POST")])


@pytest.mark.parametrize("case,expected", [
    ("get", ("available", False, None)),
    ("no-spec", ("absent", True, "no_spec")),
    ("non-get", ("absent", True, "non_get")),
])
def test_operations_outcome_denies_only_the_stored_get_spec(monkeypatch, case, expected):
    payload = _listing_payload(case)
    use_search(monkeypatch, lambda request: httpx.Response(200, json=payload))
    body = call(server.create_server(), "list_operations", service_id=payload["service_id"])
    found = expect(body, *expected)
    assert found["scope_checked"]["universe"] == "stored_spec" and found["scope_checked"]["kind"] == "operations"
    if case != "get":
        assert body["diagnosis"]["cause"] == found["reason"]["code"]


@pytest.mark.parametrize("name,code,expected", [
    ("강동구", "sigungu5", ("available", True, None)),
    ("강동구", "bjdong5", ("partial", False, "requested_level_mismatch")),
    ("없는나라의도시", "", ("out_of_scope", False, "no_match_in_table")),
    ("중구", "", ("unknown", False, "ambiguous")),
    ("강동구 천호동", "", ("partial", False, "unresolved_sub_level")),
])
def test_region_outcome_is_about_the_region_table_not_the_place(name, code, expected):
    body = call(server.create_server(), "lookup_region", name=name, **({"code_system": code} if code else {}))
    found = expect(body, *expected)
    assert found["scope_checked"]["universe"] == "supported_region_table"
    assert {"regions", "resolution"} <= set(body)


@pytest.mark.parametrize("name,expected", [
    ("value_lookup", ("available", True, None)),
    ("", ("available", True, None)),
    ("없는지침", ("absent", False, "unknown_playbook_name")),
])
def test_playbook_outcome_is_about_the_guidance_table(name, expected):
    body = call(server.create_server(), "read_playbook", name=name)
    found = expect(body, *expected)
    assert found["scope_checked"]["universe"] == "builtin_playbook_names"
    assert body["ok"] is (expected[0] == "available")


@pytest.mark.parametrize("license_value,expected", [
    ({"raw": "이용허락범위 제한 없음"}, ("available", True, None)),
    (None, ("partial", True, "license_unreadable_or_unchecked")),
])
def test_license_report_outcome_and_empty_ledger(monkeypatch, license_value, expected):
    monkeypatch.setattr(server, "_ledger", LicenseLedger())
    payload = {**DOC, "license": license_value}
    use_search(monkeypatch, lambda request: httpx.Response(200, json=payload))
    mcp = server.create_server()
    empty = call(mcp, "get_license_report", request_id="empty")
    expect(empty, "absent", True, "empty_ledger")
    assert "note" in empty and empty["markdown"] == ""
    call(mcp, "get_api_detail", service_id=DOC["service_id"], request_id="r1")
    body = call(mcp, "get_license_report", request_id="r1")
    expect(body, *expected)
    assert body["documents"][0]["service_id"] == DOC["service_id"]


# --------------------------------------------------------------------------- call_public_api

SID_API = "openapi_new:15000001"


class Scripted:
    """정해 둔 조회 결과(또는 오류)만 돌려주는 조회기. 실제 전송은 없다."""

    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    @staticmethod
    def _mask(text):
        return text

    async def operation_listing(self, service_id):
        return [], None

    async def call(self, service_id, operation_id, params, selection=None, max_pages=None, **kwargs):
        self.calls.append(params)
        if self.error:
            raise self.error
        return self.result


def done(rows=None, summary=None, *, ok=True, error="", preview="", sid=SID_API):
    rows = [] if rows is None else rows
    return PublicApiResult(sid, "getList", ok, 200, "application/json", {}, preview, False, error, summary or {}, rows)


def wide_row():
    return {f"c{i}": "가" * 70 for i in range(400)}


MATCH = {"selection": {"match": {"a": "x"}}}
CALL_CASES = [
    # id, 결과, 오류, 판정(verdict, terminal, reason), 기존 diagnosis.cause
    ("rows-all-received", done([{"a": 1}], {"rows": 1, "scanned_rows": 1, "total_count": "1"}), None, ("available", True, None), None),
    ("provider-nodata", done([], {"rows": 0, "scanned_rows": 0, "provider_result": {"CODE": "INFO-200"}}), None,
     ("absent", True, "no_data"), "no_data"),
    ("zero-total", done([], {"rows": 0, "scanned_rows": 0, "total_count": "0"}), None, ("absent", True, "empty"), "empty"),
    ("filter-after-full-receive", done([], {"rows": 0, "scanned_rows": 10, "total_count": "10", **MATCH}), None,
     ("absent", True, "no_match"), "no_match"),
    ("zero-in-first-pages-only", done([], {"rows": 0, "scanned_rows": 100, "total_count": "250", "unscanned_rows": 150,
                                           "note": "다음 쪽을 이어 받으세요.", **MATCH}), None,
     ("partial", False, "unscanned_rows"), "partial_scan"),
    ("full-page-without-total", done([], {"rows": 0, "scanned_rows": 100, "more_possible": True, "note": "더 있을 수 있음", **MATCH}), None,
     ("partial", False, "more_possible"), "partial_scan"),
    ("file-prefix-only-with-local-table-api-type", done([], {"rows": 0, "scanned_rows": 100, "partial_file": True, **MATCH}, sid="fileData_api:1"), None,
     ("partial", False, "partial_file"), "partial_file"),
    ("file-prefix-only-with-local-table", done([], {"rows": 0, "scanned_rows": 100, "partial_file": True, **MATCH}, sid="fileData_csv:1"), None,
     ("partial", False, "partial_file"), "partial_file"),
    ("page-repeated-by-provider", done([{"a": 1}], {"rows": 1, "scanned_rows": 1, "scan_diagnosis": {
        "cause": "repeated_page", "next": "쪽 인자를 받지 않습니다."}}), None, ("partial", True, "scan_diagnosis"), "partial_scan"),
    ("keyless-sample", done([{"a": 1}], {"rows": 1, "scanned_rows": 1, "sample_preview": True, "note": "표본"}), None,
     ("partial", True, "sample_preview"), "sample_preview"),
    ("past-last-page", done([], {"rows": 0, "scanned_rows": 0, "total_count": "10", "past_last_page": True, "note": "마지막 쪽 뒤"}), None,
     ("unknown", False, "past_last_page"), "past_last_page"),
    ("empty-envelope", done([], {"rows": 0, "scanned_rows": 0}, preview="{}"), None, ("unknown", False, "empty_body"), "empty_body"),
    ("pdf-processing", done([], {"document": {"format": "pdf", "status": "processing", "progress": {}}, "failure_cause": "processing"},
                            ok=False, error="처리 중"), None, ("partial", False, "processing"), "processing"),
    ("display-budget", done([wide_row()], {"rows": 1, "scanned_rows": 1, "total_count": "1"}), None,
     ("partial", False, "display_budget"), "display_budget"),
    ("provider-error", done([], {}, ok=False, error="APPLICATION_ERROR"), None, ("inaccessible", False, "provider"), "provider"),
    ("rate-limit", done([], {}, ok=False, error="LIMITED_NUMBER_OF_SERVICE_REQUESTS"), None, ("inaccessible", False, "limit"), "limit"),
    ("not-registered", done([], {}, ok=False, error="SERVICE_KEY_IS_NOT_REGISTERED_ERROR"), None,
     ("inaccessible", True, "registration"), None),
    ("agency-key-missing", None, PublicApiError("기관 키 필요", cause="agency_key"), ("inaccessible", True, "agency_key"), "agency_key"),
    ("service-key-missing", None, MissingServiceKeyError("키 없음"), ("inaccessible", True, "configuration"), "configuration"),
    ("rejected-before-sending", None, ValueError("필수 인자 누락"), ("unknown", False, "request"), "request"),
    ("unclassified-failure", done([], {}, ok=False, error="알 수 없는 문구"), None, ("unknown", None, "unknown"), "unknown"),
]


def _call_with(monkeypatch, scripted, sid=SID_API):
    monkeypatch.setattr(server, "_caller_for", lambda ctx: scripted)
    mcp = server.create_server()
    return call(mcp, "call_public_api", service_id=sid, operation_id="getList")


@pytest.mark.parametrize("case,result,error,expected,diag_cause", CALL_CASES, ids=[row[0] for row in CALL_CASES])
def test_call_outcome_projects_existing_diagnosis_without_changing_it(monkeypatch, case, result, error, expected, diag_cause):
    if case == "not-registered":
        result = done([], {}, ok=False, error="SERVICE_KEY_IS_NOT_REGISTERED_ERROR", preview="SERVICE_KEY_IS_NOT_REGISTERED_ERROR")
    sid = result.service_id if result is not None else SID_API
    body = _call_with(monkeypatch, Scripted(result, error), sid)
    found = expect(body, *expected)
    if diag_cause is not None:
        assert body["diagnosis"]["cause"] == diag_cause  # 기존 진단은 그대로다.
    # 판정은 받은 응답에만 적용된다. 수집 자료 전체의 부재가 아니다.
    assert found["scope_checked"]["universe"] == "provider_response"
    assert len(json.dumps(body, ensure_ascii=False, indent=2).encode()) <= server.MAX_CALL_BYTES
    if found["verdict"] == "absent":
        assert found["scope_checked"]["kind"] in ("rows", "document_text")


def test_value_scope_reports_what_was_received_selected_and_shown_without_inventing_region(monkeypatch):
    summary = {"rows": 60, "scanned_rows": 80, "total_count": "100", "unscanned_rows": 20, "pages": 1,
               "selection": {"match": {"a": "*"}}, "units": {"a": "명"},
               "date_fields": {"d": {"min": "2026-01-01", "max": "2026-01-31", "distinct": 31}}, "date_roles": {"d": "observation_time"}}
    body = _call_with(monkeypatch, Scripted(done([{"a": index, "d": "2026-01-01"} for index in range(60)], summary)))
    scope = body["summary"]["value_scope"]
    assert scope["received"]["rows"] == 80 and scope["received"]["total"] == 100 and scope["received"]["unscanned_rows"] == 20
    assert scope["selected"]["rows"] == body["summary"]["selected_rows"] == 60
    assert scope["displayed"]["rows"] == len(body["rows"]) == 50 and scope["displayed"]["next_row_offset"] == 50
    assert scope["provided"]["time"] == {"d": {"min": "2026-01-01", "max": "2026-01-31", "role": "observation_time"}}
    assert scope["provided"]["time_basis"] == "observed_in_received_rows"
    # 서버가 확인하지 않은 지역·모집단은 값을 지어내지 않고 null과 한계로 남긴다.
    assert scope["provided"]["region"] is None and scope["provided"]["population"] is None
    assert {"region_not_identified", "population_not_identified", "partial_receive", "display_window"} <= set(scope["limitations"])
    found = judged(body)
    assert found["verdict"] == "partial" and {"unscanned_rows", "display_window"} <= set(found["scope_checked"]["limitations"])
    assert found["scope_checked"]["units"]["received"] == 80 and found["scope_checked"]["units"]["returned"] == 50


# --------------------------------------------------------------------------- query_file_data

def _agg(filtered, matched, rows, **extra):
    return {**FILE_RESULT, "aggregated": True, "filtered_rows": filtered, "matched_rows": matched, "rows": rows, "truncated": False, **extra}


def _plain(matched, rows, **extra):
    return {**FILE_RESULT, "aggregated": False, "filtered_rows": matched, "matched_rows": matched, "rows": rows, **extra}


FILE_CASES = [
    # id, 질의 응답(None=표 없음), 표 목록, 호출 인자, 판정
    ("found", FILE_RESULT, TABLES, {}, ("available", True, None)),
    ("count-zero-is-not-a-found-row", _agg(0, 1, [[0]], columns=["count"]), TABLES, {}, ("absent", True, "no_matching_rows")),
    ("plain-zero-rows", _plain(0, [], truncated=False), TABLES, {}, ("absent", True, "no_matching_rows")),
    ("empty-table", _plain(0, [], source={**FILE_RESULT["source"], "total_rows": 0}), TABLES, {}, ("inaccessible", True, "empty_table")),
    ("bundle-file-unreadable", _plain(0, []), {**TABLES, "unavailable": [{"name": "b.csv", "reason": "읽지 못함"}]}, {},
     ("partial", True, "bundle_files_unavailable")),
    ("result-window", _plain(120, [["a", 1]] * 50, truncated=True), TABLES, {}, ("available", False, None)),
    # 상세에 받을 주소는 있는데 파일 서버에 표가 없다: call_public_api 대안이 남아 있어 끝이 아니다. 주소가 아예 없는 경우는 test_file_query.
    ("no-local-table", None, None, {}, ("inaccessible", False, "no_local_table")),
    ("wrong-kind-of-document", FILE_RESULT, TABLES, {"service_id": NOT_FILE_SID}, ("out_of_scope", False, "not_file_csv")),
    ("several-tables-need-a-choice", FILE_RESULT, {**TABLES, "tables": TABLES["tables"] * 2}, {}, ("unknown", False, "table_selection_required")),
    ("rejected-query", 400, TABLES, {"select": ["x"]}, ("unknown", False, "request")),
]


@pytest.mark.parametrize("case,result,tables,arguments,expected", FILE_CASES, ids=[row[0] for row in FILE_CASES])
def test_file_query_outcome_judges_the_selected_table_only(monkeypatch, case, result, tables, arguments, expected):
    use_search(monkeypatch, handler_for(tables=tables, result=result))
    mcp = server.create_server()
    body = call(mcp, "query_file_data", **{"service_id": SID, **arguments})
    found = expect(body, *expected)
    assert found["scope_checked"]["universe"] in ("selected_table", "local_table")
    if case == "count-zero-is-not-a-found-row":
        assert body["ok"] is True and body["rows"] == [[0]]  # 기존 응답은 그대로, 판정만 부재다.
    if body.get("ok"):
        scope = body["summary"]["value_scope"]
        assert scope["selected"]["matched_rows"] == body["summary"]["outcome"]["scope_checked"]["units"]["matched"]
        assert scope["received"]["source_rows"] == found["scope_checked"]["units"]["source_rows"]
        assert "selected_table_only" in scope["limitations"]


def test_file_value_scope_uses_numeric_facts_and_local_csv_properties(monkeypatch):
    source = {**FILE_RESULT["source"], "origin": "local_csv", "modified_at": "2026-10-01T00:00:00+09:00", "encoding": "cp949",
              "dropped_rows": 3}
    result = {**FILE_RESULT, "source": source}
    tables = {**TABLES, "tables": [{**TABLES["tables"][0], "sheet": "시트1", "origin": "local_csv"}]}
    use_search(monkeypatch, handler_for(tables=tables, result=result))
    body = call(server.create_server(), "query_file_data", service_id=SID, group_by=["관리기관명"], aggregates=[{"fn": "count"}])
    scope = body["summary"]["value_scope"]
    assert scope["selected"] == {"filtered_rows": 1200, "matched_rows": 3, "aggregated": True}
    assert scope["provided"]["source"]["encoding"] == "cp949" and scope["provided"]["source"]["dropped_rows"] == 3
    assert scope["provided"]["sheet"] == "시트1" and scope["received"]["source_rows"] == 1200
    assert "rows_dropped_at_read" in judged(body)["scope_checked"]["limitations"]
    assert "basis" in body  # 기존 문장 필드는 그대로다.


# --------------------------------------------------------------------------- read_agency_document

AGENCY_DETAIL = {"service_id": "fileData_csv:15000001", "file_info": {"delivery": "agency", "agency_url": "https://agency.go.kr/page"}}
PDF = {"format": "pdf", "sha256": "h"}
PROGRESS = {"requested_pages": [1, 5], "total_pages": 14, "completed_pages": [1, 2, 3, 4, 5], "failed_pages": [], "unread_pages": [],
            "document_complete": False, "next_page": 6, "out_of_range": False}
AGENCY_CASES = [
    ("html-page", {"ok": True, "source": {"format": "html"}, "content": "본문", "next_offset": None, "total_chars": 2, "links": []},
     ("available", True, None)),
    ("long-text", {"ok": True, "source": {"format": "text"}, "content": "본", "next_offset": 6000, "total_chars": 9000, "links": []},
     ("available", False, None)),
    ("match-found-passages", {"ok": True, "source": PDF, "match_found": True, "search_complete": True, "next_offset": 4000,
                              "content": "x", "progress": PROGRESS, "status": "available"}, ("available", False, None)),
    ("match-absent-whole-text", {"ok": True, "source": {"format": "html"}, "match_found": False, "search_complete": True,
                                 "next_offset": None, "content": ""}, ("absent", True, "no_match")),
    ("match-absent-preview-only", {"ok": True, "source": {"format": "hwp", "partial": True}, "match_found": False,
                                   "search_complete": False, "next_offset": None, "content": ""}, ("partial", True, "preview_only")),
    ("pdf-processing", {"ok": False, "source": PDF, "status": "processing", "progress": {**PROGRESS, "completed_pages": []}},
     ("partial", False, "processing")),
    ("pdf-pages-remaining", {"ok": True, "source": PDF, "status": "partial", "progress": {**PROGRESS, "unread_pages": [4, 5]},
                             "next_offset": None, "content": "x"}, ("partial", False, "pages_remaining")),
    ("pdf-first-page-past-end", {"ok": False, "source": PDF, "status": "available", "progress": {**PROGRESS, "out_of_range": True,
                                                                                             "completed_pages": []}},
     ("unknown", False, "page_out_of_range")),
    ("pdf-whole-document-absent", {"ok": True, "source": PDF, "status": "available", "match_found": False, "search_complete": True,
                                   "next_offset": None, "content": "", "progress": {**PROGRESS, "document_complete": True}},
     ("absent", True, "no_match")),
    ("no-agency-address", {"ok": False, "diagnosis": {"cause": "no_agency_url"}}, ("out_of_scope", True, "no_agency_url")),
    ("file-too-large", {"ok": False, "diagnosis": {"cause": "too_large"}}, ("inaccessible", True, "too_large")),
    ("provider-error", {"ok": False, "diagnosis": {"cause": "provider"}}, ("inaccessible", False, "provider")),
]


@pytest.mark.parametrize("case,canned,expected", AGENCY_CASES, ids=[row[0] for row in AGENCY_CASES])
def test_agency_document_outcome_covers_text_and_page_ranges_only(monkeypatch, case, canned, expected):
    use_search(monkeypatch, lambda request: httpx.Response(200, json=AGENCY_DETAIL))

    async def read(self, *args, **kwargs):
        return dict(canned)

    monkeypatch.setattr(agency_documents.AgencyDocuments, "read", read)
    arguments = {"service_id": AGENCY_DETAIL["service_id"]}
    if case == "no-agency-address":
        use_search(monkeypatch, lambda request: httpx.Response(200, json={"service_id": AGENCY_DETAIL["service_id"]}))
    body = call(server.create_server(), "read_agency_document", **arguments)
    found = expect(body, *expected)
    assert found["scope_checked"]["kind"] == "document_text"
    assert body.get("start_origin", "") in ("file_info", "agency_source", "")
    if "PDF" in case.upper() or canned.get("source") == PDF:
        assert "no_ocr" in found["scope_checked"]["limitations"]
    if case == "html-page":
        assert "static_html_only" in found["scope_checked"]["limitations"]  # JS·로그인은 읽지 않았다고만 말한다.


# --------------------------------------------------------------------------- 법령·행정규칙·자치법규

LAW_LIST = law_fixtures.RESULT


@pytest.mark.parametrize("raw,arguments,expected", [
    (LAW_LIST, {"page_size": 1}, ("available", False, None)),
    ("<LawSearch><totalCnt>0</totalCnt></LawSearch>", {}, ("absent", True, "provider_total_zero")),
    ("<LawSearch><totalCnt>2</totalCnt></LawSearch>", {"page": 5, "page_size": 1}, ("unknown", False, "page_past_last")),
    ("<html>점검</html>", {}, ("inaccessible", False, "provider")),
], ids=["more-pages", "zero-total", "past-last-page", "unreadable-envelope-is-not-zero"])
def test_law_search_outcome_is_about_the_provider_list_query(monkeypatch, raw, arguments, expected):
    law_fixtures._wire(monkeypatch, raw=raw.encode())
    body = asyncio.run(law_fixtures._tools()["search_laws"]("법", **arguments))
    found = expect(body, *expected)
    assert found["scope_checked"]["universe"] == "provider_list_query"
    assert "list_only_body_not_fetched" in found["scope_checked"]["limitations"]
    assert body.get("body_fetched", False) is False


def _read_law(monkeypatch, **arguments):
    return asyncio.run(law_fixtures._tools()["read_law"]("123", **arguments))


@pytest.mark.parametrize("case,arguments,expected", [
    ("toc", {}, ("available", True, None)),
    ("article", {"article": "2"}, ("available", True, None)),
    ("match-found", {"match": "채혈"}, ("available", True, None)),
    ("match-none-in-complete-text", {"match": "없는낱말"}, ("absent", True, "no_literal_match")),
    ("article-not-in-body", {"article": "9999"}, ("unknown", False, "not_found")),
])
def test_read_law_outcome_separates_toc_text_and_literal_absence(monkeypatch, case, arguments, expected):
    law_fixtures._wire(monkeypatch)
    body = _read_law(monkeypatch, **arguments)
    found = expect(body, *expected)
    assert "no_legal_conclusion" in found["scope_checked"]["limitations"]
    if case == "toc":
        assert "table_of_contents_not_body" in found["scope_checked"]["limitations"]
    if case == "match-none-in-complete-text":
        assert body["search_complete"] is True and body["total_matches"] == 0
        assert "literal_match_only" in found["scope_checked"]["limitations"]
    if body.get("law"):
        scope = body["summary"]["value_scope"]
        assert scope["provided"]["effective_date"] == body["law"]["effective_date"]
        assert scope["limitations"] == ["effective_date_not_case_applicability"]


def _broken_law(broken_only=False):
    article = ('<조문단위><조문번호>1</조문번호><조문여부>조문</조문여부><조문내용>첫 조문 본문</조문내용></조문단위>')
    bad = article.replace('<조문번호>1</조문번호>', '<조문번호>손상의의번호</조문번호>')
    return ('<법령><기본정보><법령명_한글>합성 법률</법령명_한글></기본정보><조문>'
            + ('' if broken_only else article) + bad + '</조문></법령>').encode()


@pytest.mark.parametrize("raw,arguments,expected", [
    (_broken_law(), {}, ("partial", True, "partial_text")),
    (_broken_law(), {"match": "없는낱말"}, ("partial", True, "partial_text")),
    (_broken_law(broken_only=True), {}, ("unknown", True, "no_text")),
    (b'<\xeb\x95\x8c><\xea\xb8\xb0\xeb\xb3\xb8\xec\xa0\x95\xeb\xb3\xb4><\xeb\xb2\x95\xeb\xa0\xb9\xeb\xaa\x85_\xed\x95\x9c\xea\xb8\x80>x</\xeb\xb2\x95\xeb\xa0\xb9\xeb\xaa\x85_\xed\x95\x9c\xea\xb8\x80></\xea\xb8\xb0\xeb\xb3\xb8\xec\xa0\x95\xeb\xb3\xb4></\xeb\x95\x8c>', {}, ("inaccessible", False, "provider")),
], ids=["some-units-unreadable", "partial-text-match-miss", "no-readable-unit", "unexpected-xml"])
def test_read_law_outcome_never_turns_missing_units_into_absence(monkeypatch, raw, arguments, expected):
    law_fixtures._wire(monkeypatch, raw=raw)
    body = _read_law(monkeypatch, **arguments)
    found = expect(body, *expected)
    if "text_status" in body:
        assert body["diagnosis"]["cause"] == found["reason"]["code"]  # 원천 진단 그대로다.
        assert any(item["kind"] == "official_source" and item["state"] == "requires_user" for item in found["next"])


def test_law_tools_without_key_are_inaccessible(monkeypatch):
    monkeypatch.setattr(law_fixtures.module, "resolve_agency_key", lambda *args: "")
    body = asyncio.run(law_fixtures._tools()["search_laws"]("법"))
    expect(body, "inaccessible", True, "agency_key")
    assert body["summary"]["outcome"]["next"][0]["state"] == "requires_user"


@pytest.mark.parametrize("case,args,expected", [
    ("list", ("검정고시", "ordinance"), ("available", True, None)),
    ("jurisdiction-filters-every-received-row", ("검정고시", "ordinance", "경기도 수원시"), ("absent", True, "filtered_all_received_rows")),
])
def test_regulation_listing_outcome_does_not_read_filtered_rows_as_regional_absence(monkeypatch, case, args, expected):
    from dataportal_search.mcp import regulation_search
    reader, _, seen = law_fixtures._regulations(monkeypatch)
    result = asyncio.run(reader.search(*args))
    body = outcome_module.attach("search_regulations", result, outcome_module.for_listing(result, tool="search_regulations", kind="regulation_list"))
    found = expect(body, *expected)
    if case.startswith("jurisdiction"):
        assert result["received_rows"] > 0 and result["total"] > 0 and not result["rows"]
        assert "agency_name_filter_on_received_rows" in found["scope_checked"]["limitations"]
        assert found["scope_checked"]["units"]["total"] == result["total"]


def test_regulation_filter_with_more_pages_is_partial(monkeypatch):
    reader, shared, _ = law_fixtures._regulations(monkeypatch)

    async def org_page(params):
        return (law_fixtures.FIXTURES / "ordin_list_org.xml").read_text(encoding="utf-8")

    monkeypatch.setattr(shared, "fetch", org_page)
    result = asyncio.run(reader.search("수수료", "ordinance", jurisdiction="경기 수원시", page_size=5))
    assert not result["rows"] and result["total"] > result["received_rows"] and result["more"]
    body = outcome_module.attach("search_regulations", result, outcome_module.for_listing(result, tool="search_regulations", kind="regulation_list"))
    found = expect(body, "partial", False, "filtered_page_empty")
    assert found["next"][0]["tool"] == "search_regulations"


def test_regulation_read_outcome(monkeypatch):
    reader, shared, _ = law_fixtures._regulations(monkeypatch)
    listing = asyncio.run(reader.search("검정고시", "ordinance"))
    read = asyncio.run(reader.read(listing["rows"][0]["regulation_ref"]))
    body = outcome_module.attach("read_regulation", read, outcome_module.for_text_read(read, tool="read_regulation", kind="regulation_text"))
    expect(body, "available", True if read["next_offset"] is None else False, None)


# --------------------------------------------------------------------------- 관측 인터페이스

def test_observations_flow_only_into_an_open_per_call_sink(monkeypatch):
    use_search(monkeypatch, lambda request: httpx.Response(200, json={"results": []}))
    mcp = server.create_server()
    call(mcp, "search_api_docs", query="닫힌 sink")  # sink가 닫혀 있으면 아무 일도 없다.
    with evidence_observations.capture() as seen:
        call(mcp, "search_api_docs", query="열린 sink")
        call(mcp, "read_playbook", name="value_lookup")
    assert [(row.tool, row.verdict, row.scope_kind) for row in seen] == [
        ("search_api_docs", "absent", "candidates"), ("read_playbook", "available", "guidance_table")]
    assert all(isinstance(row, evidence_observations.Observation) and not hasattr(row, "rows") for row in seen)
    with evidence_observations.capture() as after:
        pass
    assert after == []
