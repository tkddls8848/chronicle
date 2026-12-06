"""P7c 실제 등록 도구 → HTTP 투영 → 기존 상세 호출·장부 계약 표."""
import asyncio
import copy
import json

import httpx
import pytest

from dataportal_search.mcp import server
from dataportal_search.mcp.detail_list_projection import project_detail_items
from dataportal_search.mcp.license_ledger import LicenseLedger
from dataportal_search.mcp.publicapi.caller import PublicApiResult
from tests.dataportal_search.mcp.helpers import isolated_dataportal, use_search  # noqa: F401


def card(sid="openapi_new:19990001", item_id="00001"):
    return {"service_id": sid, "list_id": "flat", "item_id": item_id, "title": "주거 지원", "provider_agency_name": "가상 기관",
            "page_url": "https://evil.test/ignored", "source_operation_id": "List", "detail_call": {
                "operation_id": "Item", "params": {"servId": item_id}, "status": "ready", "missing_params": []},
            "collected_at": "2000-01-01T00:00:00+00:00", "coverage": {"scope": {}, "scan_complete": True, "consistency": "unverified"},
            "freshness": {"status": "stale", "max_age_seconds": 60, "last_refresh_failed": True, "last_attempt_at": "2026-01-01T00:00:00+00:00"},
            "license": {"mode": "parent", "redistributable": True, "license_hash": "sha256:fake"}, "dates": {}, "classification_paths": []}


@pytest.fixture
def search(monkeypatch):
    monkeypatch.setenv("NARA_DATAPORTAL_DETAIL_ITEMS", "1")
    monkeypatch.setattr(server, "_ledger", LicenseLedger())
    state = {"items": [card()], "requests": []}
    def handler(request):
        state["requests"].append(request)
        if request.url.path.endswith("/catalog"):
            return httpx.Response(200, json={"docs": [{"service_id": "openapi_new:19990001", "redistributable": True}]})
        if request.url.path.endswith("/search"):
            return httpx.Response(200, json={"query": "지원", "results": [], "guidance_candidate": {"service_id": "openapi_new:19990002", "name": "문서 후보"},
                "detail_items": state["items"], "detail_items_status": {"state": "ready", "method": "bm25", "returned": len(state["items"]), "excluded_lists": []}})
        return httpx.Response(200, json={"service_id": request.url.path.rsplit("/", 1)[-1], "name": "가상 문서", "license": {"raw": "가상 허락", "redistributable": True}})
    use_search(monkeypatch, handler)
    return state


def call(mcp, tool, args):
    return asyncio.run(mcp.call_tool(tool, args))[1]


def test_opt_in_http_projection_call_mapping_and_request_ledger(search, monkeypatch):
    class Caller:
        async def call(self, sid, operation, params, selection=None, max_pages=3):
            assert (sid, operation, params) == ("openapi_new:19990001", "Item", {"servId": "00001"})
            return PublicApiResult(sid, operation, True, 200, "application/json", {"value": "detail"}, "detail", False,
                                   summary={"rows": 1, "total_count": 1})
    monkeypatch.setattr(server, "_caller_for", lambda ctx: Caller())
    mcp = server.create_server()
    result = call(mcp, "search_api_docs", {"query": "지원", "top_k": 1, "request_id": "one"})
    body = json.loads(search["requests"][0].content)
    assert body["include_detail_items"] is True and "detail_items_redistributable_only" not in body
    assert result["results"] == [] and result["total"] == 0
    [item] = result["detail_items"]
    assert item["item_id"] == "00001" and item["stale"] is True
    [metadata] = result["detail_items_status"]["lists"]
    assert metadata["freshness"]["status"] == "stale" and metadata["freshness"]["last_refresh_failed"]
    assert metadata["page_url"].startswith("https://www.data.go.kr/")
    assert len(search["requests"]) == 1  # 목록 카드를 위해 상세를 자동 조회하지 않는다.
    assert call(mcp, "get_license_report", {"request_id": "other"})["documents"] == []
    assert call(mcp, "get_license_report", {"request_id": "one"})["documents"] == []
    assert call(mcp, "get_license_report", {"request_id": "one"})["documents"] == []
    found = call(mcp, "call_public_api", {"service_id": item["service_id"], "operation_id": item["detail_call"]["operation_id"],
                                          "params": item["detail_call"]["params"], "request_id": "one"})
    assert found["ok"] is True
    assert [d["service_id"] for d in call(mcp, "get_license_report", {"request_id": "one"})["documents"]] == [item["service_id"]]


def test_cross_document_candidate_is_not_recorded_and_actual_metadata_call_records_target(search, monkeypatch):
    item = search["items"][0]
    item["detail_call"].update(binding="cross_document", service_id="openapi_new:19990003")
    item["data_access"] = {"service_id": "openapi_new:19990004", "operation_id": "ReadData", "status": "needs_input",
                           "missing_params": ["period", "classification"]}
    class Caller:
        async def call(self, sid, operation, params, selection=None, max_pages=3):
            assert (sid, operation, params) == ("openapi_new:19990003", "Item", {"servId": "00001"})
            return PublicApiResult(sid, operation, True, 200, "application/json", {"value": "metadata"}, "metadata", False,
                                   summary={"rows": 1, "total_count": 1})
    monkeypatch.setattr(server, "_caller_for", lambda ctx: Caller())
    mcp = server.create_server()
    [projected] = call(mcp, "search_api_docs", {"query": "지원", "request_id": "cross"})["detail_items"]
    assert len(search["requests"]) == 1
    assert projected["detail_call"]["binding"] == "cross_document"
    assert projected["detail_call"]["service_id"] == "openapi_new:19990003"
    assert projected["data_access"]["status"] == "needs_input"
    assert call(mcp, "get_license_report", {"request_id": "cross"})["documents"] == []
    result = call(mcp, "call_public_api", {"service_id": projected["detail_call"]["service_id"], "operation_id": "Item",
                                           "params": projected["detail_call"]["params"], "request_id": "cross"})
    assert result["ok"]
    assert [d["service_id"] for d in call(mcp, "get_license_report", {"request_id": "cross"})["documents"]] == ["openapi_new:19990003"]


def test_default_off_does_not_request_project_or_record_lists(search, monkeypatch):
    monkeypatch.setenv("NARA_DATAPORTAL_DETAIL_ITEMS", "0")
    mcp = server.create_server()
    result = call(mcp, "search_api_docs", {"query": "지원"})
    assert "include_detail_items" not in json.loads(search["requests"][0].content)
    assert "detail_items" not in result and "detail_items_status" not in result
    assert call(mcp, "get_license_report", {})["documents"] == []


def test_detail_items_default_on_and_partial_status_survives_zero_cards(search, monkeypatch):
    monkeypatch.delenv("NARA_DATAPORTAL_DETAIL_ITEMS")
    from dataportal_search.config import detail_items_enabled
    assert detail_items_enabled()
    mcp = server.create_server()
    result = call(mcp, "search_api_docs", {"query": "지원"})
    assert json.loads(search["requests"][0].content)["include_detail_items"] is True
    progress = {"service_id": "openapi_new:19990001", "list_id": "flat", "visited_nodes": 3,
                "queued_nodes": 7, "max_visited_depth": 2}
    item = card()
    item["coverage"].update(scan_complete=False, partial=True, extent="partial_traversal",
                            **{n: progress[n] for n in ("visited_nodes", "queued_nodes", "max_visited_depth")})
    raw = {"detail_items": [item], "detail_items_status": {"state": "ready", "collecting_lists": [progress]}}
    projected = project_detail_items(raw)
    assert projected["detail_items"][0]["partial"] is True
    assert projected["detail_items_status"]["lists"][0]["coverage"]["partial"] is True
    collecting = projected["detail_items_status"]["collecting_lists"]
    assert {k: v for k, v in collecting[0].items() if k != "note"} == progress
    assert collecting[0]["note"] == "수집 중이라 일부만 있습니다. 여기에 없다고 자료가 없다고 판단하지 말고 그 문서의 목록 연산으로 직접 찾으세요."
    raw["detail_items"] = []
    assert project_detail_items(raw)["detail_items_status"]["collecting_lists"] == collecting


@pytest.mark.parametrize("failed", [False, True])
def test_partial_unknown_freshness_marks_stale_only_for_real_refresh_failure(failed):
    item = card()
    item["coverage"].update(scan_complete=False, partial=True)
    item["freshness"] = {"status": "unknown", "last_refresh_failed": failed}
    projected = project_detail_items({"detail_items": [item]})
    assert projected["detail_items"][0]["partial"] is True
    assert projected["detail_items"][0].get("stale", False) is failed


def test_nonredistributable_item_is_returned_with_its_license(search):
    search["items"][0]["license"]["redistributable"] = False
    mcp = server.create_server()
    local = call(mcp, "search_api_docs", {"query": "지원", "request_id": "local"})
    assert len(local["detail_items"]) == 1
    assert local["detail_items_status"]["lists"][0]["license"]["redistributable"] is False


@pytest.mark.parametrize("change", [
    {"detail_call": {"operation_id": "https://evil.test", "params": {"id": "1"}}},
    {"detail_call": {"operation_id": "Item", "params": {"serviceKey": "NEVER_EXPOSE"}, "status": "ready"}},
    {"detail_call": {"operation_id": "Item", "params": {"url": "https://evil.test"}, "status": "ready"}},
    {"detail_call": {"operation_id": "Item", "params": {"cond[serviceKey::EQ]": "NEVER_EXPOSE"}, "status": "ready"}},
    {"collected_at": "not-a-date"}, {"item_id": ""}, {"classification_paths": [[{}] * 18]},
    {"sibling_call": {"service_id": "openapi_new:19990001", "operation_id": "List", "params": {"serviceKey": "NEVER_EXPOSE"}}},
    {"sibling_call": {"service_id": "openapi_new:19990002", "operation_id": "List", "params": {"parent": "1"}}},
])
def test_invalid_cards_do_not_leak_or_enter_the_ledger(search, change):
    search["items"] = [{**card(), **change}]
    mcp = server.create_server()
    result = call(mcp, "search_api_docs", {"query": "지원", "request_id": "invalid"})
    assert result["detail_items"] == [] and result["detail_items_status"]["invalid_items"] == 1
    assert "NEVER_EXPOSE" not in json.dumps(result)
    assert call(mcp, "get_license_report", {"request_id": "invalid"})["documents"] == []


def test_missing_required_values_are_needs_input_without_guessing(search):
    item = card()
    item["detail_call"]["params"]["servId"] = ""
    item["detail_call"]["missing_params"] = ["servId"]
    projected = project_detail_items({"detail_items": [item]})["detail_items"][0]
    assert projected["detail_call"] == {"operation_id": "Item", "params": {"servId": ""}, "status": "needs_input", "missing_params": ["servId"]}


def test_quarantine_status_projects_only_counts_and_known_reasons():
    result = project_detail_items({"detail_items": [], "detail_items_status": {"state": "ready", "quarantined_lists": [
        {"service_id": "openapi_new:19990001", "list_id": "flat", "quarantined": 1,
         "quarantine_reasons": {"privacy_review": 1, "PRIVATE_TITLE": 1}, "title": "PRIVATE_TITLE"}]}})
    assert result["detail_items_status"]["quarantined_lists"] == [
        {"service_id": "openapi_new:19990001", "list_id": "flat", "quarantined": 1, "quarantine_reasons": {"privacy_review": 1}}]
    assert "PRIVATE_TITLE" not in json.dumps(result)


def test_same_title_count_survives_http_card_projection(search):
    item = {**card(), "same_title_count": 6}
    alternatives = []
    for item_id in ("00999", "00002", "00003", "00004"):
        alternative = card(item_id=item_id)
        alternatives.append({k: alternative[k] for k in ("service_id", "list_id", "item_id", "detail_call", "license")})
    alternatives[0]["detail_call"].update(binding="cross_document", service_id="openapi_new:19990003")
    alternatives[1]["license"]["redistributable"] = False
    item["same_title_alternatives"] = alternatives
    search["items"] = [item]
    mcp = server.create_server()
    result = call(mcp, "search_api_docs", {"query": "지원", "request_id": "alternatives"})
    [projected] = result["detail_items"]
    assert projected["same_title_count"] == 6
    assert projected["same_title_alternatives"] == alternatives[:3]
    assert len(search["requests"]) == 1
    assert call(mcp, "get_license_report", {"request_id": "alternatives"})["documents"] == []
    # 대안도 같은 호출 검증을 거치고 다른 목록·문서로 확장하지 않는다.
    for change in ({"detail_call": {"operation_id": "Item", "params": {"serviceKey": "NEVER_EXPOSE"}, "status": "ready"}},
                   {"detail_call": {"operation_id": "https://evil.test", "params": {"id": "1"}, "status": "ready"}},
                   {"service_id": "openapi_new:19990002"}, {"list_id": "other"}, {"item_id": ""}):
        item["same_title_alternatives"] = [{**alternatives[0], **change}]
        checked = call(mcp, "search_api_docs", {"query": "지원"})
        assert not checked["detail_items"][0].get("same_title_alternatives")
        assert "NEVER_EXPOSE" not in json.dumps(checked)


def test_sibling_call_and_cards_beyond_five_survive_http_projection_with_missing_item_warning():
    item = {**card(), "sibling_call": {"service_id": "openapi_new:19990001", "operation_id": "List",
                                       "params": {"parent": "00012", "pageNo": "1"}, "status": "ready"}}
    projected = project_detail_items({"detail_items": [item, *[card(item_id=str(i)) for i in range(5)]]})
    assert len(projected["detail_items"]) == 6
    assert projected["detail_items"][0]["sibling_call"] == item["sibling_call"]
    assert "없다고 해당 문서에 없다고 판단하지" in projected["detail_items_status"]["note"]
    assert all("note" not in row for row in projected["detail_items"])


def test_list_metadata_is_shared_compact_cards_warn_only_for_stale_lists_and_keep_overrides():
    first, second, other = card(), card(item_id="00002"), card("openapi_new:19990002", item_id="00003")
    first["freshness"]["last_refresh_failed"] = second["freshness"]["last_refresh_failed"] = False
    other["freshness"] = {"status": "within_window", "max_age_seconds": 60, "last_refresh_failed": False}
    access = {"service_id": "openapi_new:19990003", "operation_id": "ReadData", "missing_params": []}
    first["data_access"], second["data_access"] = copy.deepcopy(access), copy.deepcopy(access)
    payload = {"detail_items": [first, second, other], "detail_items_status": {"state": "ready"}}
    projected = project_detail_items(payload)
    rows, status = projected["detail_items"], projected["detail_items_status"]
    assert len(status["lists"]) == 2 and [m["service_id"] for m in status["lists"]] == [first["service_id"], other["service_id"]]
    shared = {"provider_agency_name", "page_url", "source_operation_id", "collected_at", "coverage", "freshness", "license"}
    assert all(shared <= m.keys() for m in status["lists"])
    assert all(not (shared | {"note", "match", "dates", "classification_paths"}) & row.keys() for row in rows)
    assert [row.get("stale", False) for row in rows] == [True, True, False]
    assert all("missing_params" not in row["detail_call"] for row in rows)
    assert status["data_access_note"]
    assert all("note" not in row["data_access"] and "missing_params" not in row["data_access"] for row in rows[:2])
    # 같은 목록의 다른 수집 시각·기관·최신성 및 항목 날짜는 카드에 덧씌워 정보가 남는다.
    second.update(provider_agency_name="다른 기관", collected_at="2026-11-10T00:00:00+00:00",
                  freshness=other["freshness"], dates={"updated": {"value": "20261110", "field": "regDate"}})
    different = project_detail_items(payload)
    later = different["detail_items"][1]
    assert later["provider_agency_name"] == "다른 기관" and later["collected_at"] == second["collected_at"]
    assert later["freshness"]["status"] == "within_window" and "stale" not in later
    assert later["dates"] == second["dates"]
    assert different["detail_items_status"]["lists"][0]["collected_at"] == first["collected_at"]
    assert first["data_access"] == access  # 원 HTTP 행은 바꾸지 않는다.
    other["freshness"] = {"status": "unknown", "last_refresh_failed": True}
    assert project_detail_items(payload)["detail_items"][2]["stale"] is True


def test_data_access_projects_period_params_only_with_a_known_basis():
    row = card()
    row["data_access"] = {"service_id": "openapi_new:19990003", "operation_id": "ReadData", "missing_params": ["objL1"],
                          "period_params": {"prdSe": "Y", "startPrdDe": "2024", "endPrdDe": "2024"},
                          "period_basis": "nearest_covered_not_requested"}
    [projected] = project_detail_items({"detail_items": [row], "detail_items_status": {"state": "ready"}})["detail_items"]
    assert projected["data_access"]["period_params"] == row["data_access"]["period_params"]
    assert projected["data_access"]["period_basis"] == "nearest_covered_not_requested"
    row["data_access"]["period_basis"] = "unknown_basis"       # 모르는 근거면 채움 틀을 싣지 않는다
    [plain] = project_detail_items({"detail_items": [row], "detail_items_status": {"state": "ready"}})["detail_items"]
    assert "period_params" not in plain["data_access"] and "period_basis" not in plain["data_access"]


def test_needs_input_card_carries_a_call_frame_and_the_ordered_plan_is_stated_once():
    row = card()
    row["data_access"] = {"service_id": "openapi_new:19990003", "operation_id": "ReadData", "missing_params": ["objL1", "itmId"],
                          "period_params": {"prdSe": "Y", "startPrdDe": "2024", "endPrdDe": "2024"}, "period_basis": "latest_covered"}
    payload = project_detail_items({"detail_items": [row, copy.deepcopy(row)], "detail_items_status": {"state": "ready"}})
    assert all(item["data_access"]["call_frame"] == {"prdSe": "Y", "startPrdDe": "2024", "endPrdDe": "2024", "objL1": "", "itmId": ""}
               for item in payload["detail_items"])
    plan = payload["detail_items_status"]["data_access_plan"]
    assert [step["step"] for step in plan] == [1, 2, 3] and plan[0]["use"] == "detail_call" and plan[2]["use"] == "data_access"
    assert "data_access_plan" not in str(payload["detail_items"])  # 단계 목록은 카드마다 되풀이하지 않는다
    # 반대 사례: 값 호출로 이어지는 data_access가 없는 카드(detail_call만 ready)는 틀도 단계 목록도 갖지 않는다
    plain = project_detail_items({"detail_items": [card()], "detail_items_status": {"state": "ready"}})
    assert "call_frame" not in str(plain["detail_items"]) and "data_access_plan" not in plain["detail_items_status"]


def test_call_frame_carries_the_card_known_required_values_and_keeps_secrets_out():
    row = card()
    supplied = {"format": "json", "numOfRows": "1000", "pageNo": "1", "orgId": "101", "tblId": "DT_1"}
    row["data_access"] = {"service_id": "openapi_new:19990003", "operation_id": "ReadData", "missing_params": ["objL1", "itmId"],
                          "supplied_params": supplied, "period_params": {"prdSe": "Y", "startPrdDe": "2024", "endPrdDe": "2024"},
                          "period_basis": "latest_covered"}
    [item] = project_detail_items({"detail_items": [row], "detail_items_status": {"state": "ready"}})["detail_items"]
    # 명세 필수 인자(쪽·형식·표 식별자)가 틀에 이미 들어 있고, 채울 것만 빈 값이다
    assert item["data_access"]["call_frame"] == {**supplied, "prdSe": "Y", "startPrdDe": "2024", "endPrdDe": "2024",
                                                 "objL1": "", "itmId": ""}
    assert "supplied_params" not in item["data_access"]    # 같은 값을 두 번 싣지 않는다
    # 반대 사례: 인증값·주소를 감싼 값은 틀에서 빠지고 카드는 남는다
    row["data_access"]["supplied_params"] = {**supplied, "serviceKey": "x", "tblId": "http://a.example/x"}
    [safe] = project_detail_items({"detail_items": [row], "detail_items_status": {"state": "ready"}})["detail_items"]
    assert "serviceKey" not in safe["data_access"]["call_frame"] and safe["data_access"]["call_frame"]["orgId"] == "101"
    assert safe["data_access"]["call_frame"].get("tblId", "") == ""
    # 반대 사례: 옛 카드(supplied_params 없음)는 이전 틀 그대로다
    del row["data_access"]["supplied_params"]
    [old] = project_detail_items({"detail_items": [row], "detail_items_status": {"state": "ready"}})["detail_items"]
    assert old["data_access"]["call_frame"] == {"prdSe": "Y", "startPrdDe": "2024", "endPrdDe": "2024", "objL1": "", "itmId": ""}


def test_data_access_projects_axes_once_and_drops_malformed_ones():
    row = card()
    axes = {"params": [f"objL{n}" for n in range(1, 9)], "axis_field": "OBJ_ID", "code_field": "ITM_ID"}
    row["data_access"] = {"service_id": "openapi_new:19990003", "operation_id": "ReadData", "missing_params": ["objL1"], "axes": axes}
    payload = project_detail_items({"detail_items": [row, copy.deepcopy(row)], "detail_items_status": {"state": "ready"}})
    assert all(item["data_access"]["axes"] == axes for item in payload["detail_items"])
    note = payload["detail_items_status"]["data_access_axes_note"]
    assert "objL1~objL8" in note and "OBJ_ID" in note and "ITM_ID" in note and note.count("objL1~objL8") == 1
    for bad in ({"params": ["objL1", "objL2"], "axis_field": "OBJ_ID", "code_field": "ITM_ID"},       # 3개 미만
                {**axes, "axis_field": "bad field"}, {**axes, "params": ["objL1", "x y", "objL3"]}, "objL1"):
        row["data_access"]["axes"] = bad
        plain = project_detail_items({"detail_items": [row], "detail_items_status": {"state": "ready"}})
        assert "axes" not in plain["detail_items"][0]["data_access"] and "data_access_axes_note" not in plain["detail_items_status"]


@pytest.mark.parametrize("param", ["cond[서비스ID::EQ]", "cond[recordId::EQ]"])
def test_condition_detail_call_keeps_unicode_params_and_bounded_description(search, monkeypatch, param):
    item = card()
    params = {param: "00001", "page": "1", "perPage": "1", "returnType": "JSON"}
    item["detail_call"]["params"] = params
    item["description"] = "지원대상: 학습 비용 지원 " * 100
    search["items"] = [item]
    class Caller:
        async def call(self, sid, operation, supplied, selection=None, max_pages=3):
            assert supplied == params
            return PublicApiResult(sid, operation, True, 200, "application/json", {"value": "detail"}, "detail", False)
    monkeypatch.setattr(server, "_caller_for", lambda ctx: Caller())
    mcp = server.create_server()
    result = call(mcp, "search_api_docs", {"query": "지원"})
    [projected] = result["detail_items"]
    assert projected["detail_call"]["params"] == params
    assert len(projected["description"]) == 160 and projected["description_truncated"] is True
    assert not {"coverage", "license", "freshness", "note", "match", "missing_params"} & projected.keys()
    assert call(mcp, "call_public_api", {"service_id": projected["service_id"],
                                       "operation_id": projected["detail_call"]["operation_id"],
                                       "params": projected["detail_call"]["params"]})["ok"] is True


def test_zero_rows_and_empty_request_id_keep_existing_session_ledger(search):
    mcp = server.create_server()
    search["items"] = []
    call(mcp, "search_api_docs", {"query": "지원"})
    assert call(mcp, "get_license_report", {})["documents"] == []
    search["items"] = [card(), card(item_id="00002")]
    call(mcp, "search_api_docs", {"query": "지원"})
    assert call(mcp, "get_license_report", {})["documents"] == []
    tools = asyncio.run(mcp.list_tools())
    schema = next(t.inputSchema for t in tools if t.name == "search_api_docs")
    assert set(schema["properties"]) == {"query", "top_k", "doc_type", "request_id", "region_inventory_offset", "period"}


@pytest.mark.parametrize("hint", [True, False])
def test_numbered_response_axes_keep_actual_axis_names_and_unknown_measure_statistics_off(hint):
    from dataportal_search.mcp.publicapi.selection import RowSelection
    from dataportal_search.mcp.publicapi.spec import operations_from_detail
    from dataportal_search.mcp.publicapi.summaries import _summary_rows
    from tests.dataportal_search.mcp.publicapi.helpers import caller, detail_document, endpoint
    ep = endpoint()
    ep["semantics"] = {"response_structure_hints": ["numbered_code_axes"]} if hint else {}
    document = detail_document([ep])
    meanings = {
        "X1": {"kind": "category", "role": "classification_axis", "label_field": "X1_NM", "evidence": "structure"},
        "X1_NM": {"kind": "category", "role": "classification_label", "keyed_by": "X1", "evidence": "structure"},
        "X2": {"kind": "category", "role": "classification_axis", "label_field": "X2_NM", "evidence": "structure"},
        "X2_NM": {"kind": "category", "role": "classification_label", "keyed_by": "X2", "evidence": "structure"},
        "PRD_SE": {"kind": "category", "role": "period_code", "evidence": "description"},
        "PRD_DE": {"kind": "date", "role": "observation_period", "granularity": "unverified", "evidence": "description"},
        "DT": {"kind": "numeric", "additive": None, "evidence": "description"},
    }
    document["response_fields"] = [{"name": name, "path": name, "endpoint_id": ep["endpoint_id"], "type": "string",
                                    "semantic": meaning} for name, meaning in meanings.items()]
    rows = [{"X1": "00", "X1_NM": "전국", "X1_OBJ_NM": "행정구역", "X2": "00", "X2_NM": "계", "X2_OBJ_NM": "성별",
             "PRD_SE": "A", "PRD_DE": "2025", "DT": "300"},
            {"X1": "31", "X1_NM": "경기도", "X1_OBJ_NM": "행정구역", "X2": "01", "X2_NM": "남자", "X2_OBJ_NM": "성별",
             "PRD_SE": "A", "PRD_DE": "2025", "DT": "200"}]
    operation = operations_from_detail(document)[0]
    assert operation.classification_axes == {"X1", "X2"} and operation.measures == {"DT"}
    selected = _summary_rows(rows, RowSelection.build(match=None, fields=["DT"]), operation)
    assert all("X1" in row and "PRD_SE" in row for row in selected)
    assert ("X1_OBJ_NM" in selected[0]) is hint
    api = caller(lambda request: httpx.Response(200, json={"items": rows}), document=document)
    async def execute():
        try:
            return await api.call(document["service_id"], "getList", {}, selection=RowSelection.build(match=None, fields=["DT"]))
        finally:
            await api.aclose()
    result = asyncio.run(execute())
    assert result.ok
    summary = result.summary
    if hint:
        assert summary["response_axes"][0] == {"code_field": "X1", "name_field": "X1_NM", "evidence": "response_structure",
            "hierarchy": "unverified", "additivity": "unverified", "axis_name_field": "X1_OBJ_NM", "axis_names": ["행정구역"]}
    else:
        assert "response_axes" not in summary
    assert summary["comparison_groups_total"] == 2
    assert "comparison_groups" not in summary  # 각 집단 한 행은 원행만 남긴다.
    for group in [summary]:
        assert "excluded_rows" not in group
        for entry in (group.get("numeric_fields") or {}).values():
            assert not {"sum", "mean", "median", "min", "max"} & entry.keys()


def test_period_facts_survive_http_projection_for_cards_and_alternatives_and_bad_values_are_dropped(search):
    item = {**card(), "period": [{"cycle": "년", "start": "2015", "end": "2023"}, {"start": "2012.07", "end": "2026.10", "x": 1}],
            "period_as_of": "2026-11-28", "period_fit": "ends_before", "enrichments": {"period": {"status": "ok"}}}
    alternatives = []
    for item_id, extra in (("00002", {"period": [{"cycle": "년", "start": "2015", "end": "2026"}], "period_fit": "covers"}),
                           ("00003", {"period": [], "period_fit": "unknown"}),
                           ("00004", {"period": [{"cycle": "년", "start": "2015", "end": "2026"}], "period_fit": "covers"})):
        alternative = card(item_id=item_id)
        alternatives.append({**{k: alternative[k] for k in ("service_id", "list_id", "item_id", "detail_call", "license")}, **extra})
    alternatives[2]["license"]["redistributable"] = False
    item["same_title_alternatives"] = alternatives
    search["items"] = [item]
    [projected] = call(server.create_server(), "search_api_docs", {"query": "지원 2025년"})["detail_items"]
    assert projected["period"] == [{"cycle": "년", "start": "2015", "end": "2023"}, {"start": "2012.07", "end": "2026.10"}]
    assert projected["period_as_of"] == "2026-11-28" and projected["period_fit"] == "ends_before" and "enrichments" not in projected
    found = {a["item_id"]: a for a in projected["same_title_alternatives"]}
    assert found["00002"]["period"] == [{"cycle": "년", "start": "2015", "end": "2026"}] and found["00002"]["period_fit"] == "covers"
    assert found["00003"]["period"] == [] and found["00003"]["period_fit"] == "unknown"      # 빈 목록은 자료 없음 확인
    assert "00004" in found
    # 모르는 판정값·모양이 틀린 기간은 싣지 않고 칸이 없으면 미확인으로 남긴다
    for change, kept in (({"period_fit": "bogus"}, False), ({"period": [{"start": "2015"}]}, False), ({"period": "2015~2023"}, False),
                         ({"period": [{"start": "2015", "end": "2023"}], "period_as_of": "어제"}, True)):
        bad = project_detail_items({"detail_items": [{**card(), **change}]})["detail_items"][0]
        assert "period_fit" not in bad and "period_as_of" not in bad and ("period" in bad) is kept
    assert "period" not in project_detail_items({"detail_items": [card()]})["detail_items"][0]


def test_list_enrichment_scope_is_shown_only_for_partial_results():
    first, second = card(), card("openapi_new:19990002", item_id="00003")
    status = {"state": "ready", "enrichment_lists": [
        {"service_id": "openapi_new:19990001", "list_id": "flat", "enrichments": {
            "period": {"ok": 190291, "no_data": 0, "failed": 8, "items": 267273}, "bad name!": {"ok": 1, "no_data": 0, "failed": 0, "items": 9}}},
        {"service_id": "openapi_new:19990002", "list_id": "flat", "enrichments": {"period": {"ok": 8, "no_data": 2, "failed": 0, "items": 10}}}]}
    lists = project_detail_items({"detail_items": [first, second], "detail_items_status": status})["detail_items_status"]["lists"]
    assert lists[0]["enrichment"] == {"period": {"ok": 190291, "total": 267273}}      # 일부만 받음 → ok/전체
    assert "enrichment" not in lists[1]                                               # 모두 확인됐으면 싣지 않는다
    partial = {"enrichment_lists": [{"service_id": "openapi_new:19990002", "list_id": "flat",
                                     "enrichments": {"period": {"ok": 5, "no_data": 2, "failed": 0, "items": 10}}}]}
    assert project_detail_items({"detail_items": [second], "detail_items_status": partial})[
        "detail_items_status"]["lists"][0]["enrichment"] == {"period": {"ok": 5, "no_data": 2, "total": 10}}
    assert all("enrichment" not in m for m in project_detail_items({"detail_items": [first]})["detail_items_status"]["lists"])


def test_partial_fit_facts_and_folded_family_survive_http_card_projection():
    row = {**card(), "period": [{"cycle": "년", "start": "2015", "end": "2024"}], "period_fit": "partial", "covered_until": "2024",
           "covered_from": "2016", "family_folded": {"count": 4, "titles": ["가", "나", "다", "라"], "period": {"start": "2010", "end": "2024"}, "covering": 3}}
    [projected] = project_detail_items({"detail_items": [row]})["detail_items"]
    assert projected["period_fit"] == "partial" and projected["covered_until"] == "2024" and projected["covered_from"] == "2016"
    assert projected["family_folded"] == {"count": 4, "titles": ["가", "나", "다"], "period": {"start": "2010", "end": "2024"}, "covering": 3}
    # 반대 사례: partial이 아니면 덮는 시점 칸을 싣지 않고, 모양이 틀린 접힘·모르는 적합은 뺀다
    plain = {**row, "period_fit": "covers"}
    assert "covered_until" not in project_detail_items({"detail_items": [plain]})["detail_items"][0]
    coarse = {**row, "period_fit": "coarser_cycle"}
    assert project_detail_items({"detail_items": [coarse]})["detail_items"][0]["period_fit"] == "coarser_cycle"
    for bad in ({"count": 0}, {"count": "4"}, "많음", {"count": 2, "covering": 3}):
        card_out = project_detail_items({"detail_items": [{**row, "family_folded": bad}]})["detail_items"][0]
        assert "covering" not in card_out.get("family_folded", {}) and (bad == {"count": 2, "covering": 3} or "family_folded" not in card_out)
    filled = {**row, "data_access": {"service_id": "openapi_new:19990001", "operation_id": "Data", "status": "needs_input", "missing_params": [],
                                     "period_params": {"prdSe": "Y", "startPrdDe": "2023", "endPrdDe": "2024"}, "period_basis": "partial_covered"}}
    assert project_detail_items({"detail_items": [filled]})["detail_items"][0]["data_access"]["period_basis"] == "partial_covered"
