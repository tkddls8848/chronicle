import asyncio
import copy
import json

import httpx
import pytest

from dataportal_search.mcp import server
from dataportal_search.mcp.license_ledger import LicenseLedger
from tests.dataportal_search.mcp.helpers import use_search

SID = "fileData_csv:15159892"
TABLES = {"service_id": SID, "unavailable": [], "tables": [
    {"table": "FILE_1-1", "name": "CCTV 현황", "sheet": None, "fetched_at": "2026-10-12T10:00:00+09:00",
     "origin": "fetch", "rows": 1200, "columns": [{"name": "관리기관명", "type": "text"}, {"name": "카메라대수", "type": "integer"}]},
]}
RESULT = {"service_id": SID, "table": "FILE_1-1",
          "source": {"name": "CCTV 현황", "fetched_at": "2026-10-12T10:00:00+09:00", "origin": "fetch", "total_rows": 1200},
          "aggregated": True, "filtered_rows": 1200, "matched_rows": 3, "columns": ["관리기관명", "카메라대수"],
          "rows": [["단원구청" + "가" * 100, 4], ["상록구청", 2], ["단원구청", 1]], "truncated": False}
DOWNLOAD = "https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_1&fileDetailSn=1"
DETAIL = {"service_id": SID, "name": "CCTV 현황", "provider_agency_name": "안산시",
          "endpoints": [{"endpoint_id": f"GET {DOWNLOAD}", "method": "GET", "path": "", "url": DOWNLOAD, "summary": "CCTV 현황"}],
          "file_info": {"extension": "CSV", "delivery": "portal"},
          "request_fields": [], "response_fields": [], "license": {"raw": "이용허락범위 제한 없음"}}
# 준비 요청에 실려야 하는 것: Search 상세가 밝힌 내려받기 주소·이름·제공형태(refinery는 저장 문서가 없는 PC에서 돈다).
PREPARE_BODY = {"files": [{"url": DOWNLOAD, "name": "CCTV 현황"}], "delivery": "portal"}
# 포털이 오픈API로도 주는 파일데이터. 로컬 표를 만들지 않는다.
API_SID = "fileData_api:15160547"
NOT_FILE_SID = "openapi_new:15000001"
DOCS = {SID: DETAIL, API_SID: {**DETAIL, "service_id": API_SID}, NOT_FILE_SID: {**DETAIL, "service_id": NOT_FILE_SID}}


def handler_for(tables=TABLES, result=RESULT, seen=None):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if seen is not None:
            seen.append((request.method, path, request.content))
        if path.startswith("/data/files/"):
            if tables is None:
                return httpx.Response(404, json={"detail": "로컬 표가 없습니다."})
            if path.endswith("/query"):
                if isinstance(result, int):
                    return httpx.Response(result, json={"detail": "select: 표에 없는 컬럼입니다: 'x'"})
                return httpx.Response(200, json=result)
            return httpx.Response(200, json=tables)
        # Search처럼 번호만 받으면 유형을 붙이고, 유형이 틀린 정식 ID는 찾지 못한다.
        asked = path.rsplit("/services/", 1)[1]
        found = next((doc for sid, doc in DOCS.items() if asked in (sid, sid.partition(":")[2])), None)
        return httpx.Response(200, json=found) if found else httpx.Response(404, json={"detail": "service_id not found"})
    return handler


@pytest.fixture
def mcp(monkeypatch):
    monkeypatch.setattr(server, "_ledger", LicenseLedger())
    use_search(monkeypatch, handler_for())
    return server.create_server()


def call(mcp, tool, arguments):
    _, result = asyncio.run(mcp.call_tool(tool, arguments))
    return result


def test_single_table_is_chosen_and_the_answer_names_its_source(mcp):
    description = next(tool.description for tool in asyncio.run(mcp.list_tools()) if tool.name == "query_file_data")
    assert "get_api_detail의 local_tables가 비어 있어도 쓸 수 있다." in description
    result = call(mcp, "query_file_data", {"service_id": SID, "group_by": ["관리기관명"], "aggregates": [{"fn": "count"}]})

    assert result["ok"] is True
    assert result["basis"] == (
        "로컬 사본 기준: CCTV 현황(받은 시각 2026-10-12T10:00:00+09:00), 전체 1200행 중 조건에 맞는 1200행을 집계해 결과 3행"
    )
    assert result["columns"] == ["관리기관명", "카메라대수"]
    assert len(result["rows"][0][0]) <= server.FILE_CELL_LIMIT + 1


def test_invalid_query_returns_the_fixable_reason(monkeypatch):
    use_search(monkeypatch, handler_for(result=400))
    result = call(server.create_server(), "query_file_data", {"service_id": SID, "select": ["x"]})

    assert result["ok"] is False and result["error"] == "select: 표에 없는 컬럼입니다: 'x'"
    assert result["diagnosis"]["columns"] == ["관리기관명(text)", "카메라대수(integer)"]
    assert "contains" in result["diagnosis"]["ops"] and "is_null" in result["diagnosis"]["ops"]


def test_sql_is_forwarded_alone_and_preserves_200_rows_basis_and_license_record(monkeypatch):
    seen = []
    sql = 'WITH a AS (SELECT "관리기관명" FROM t) SELECT * FROM a'
    result = {**RESULT, "mode": "sql", "total_rows": 201, "matched_rows": 201,
              "basis": "로컬 사본 기준: CCTV 현황(받은 시각 2026-10-12T10:00:00+09:00), 전체 1200행에서 SQL 결과 201행",
              "columns": ["기관"], "rows": [["기관 " * 40] for _ in range(200)], "truncated": True}
    use_search(monkeypatch, handler_for(result=result, seen=seen))
    monkeypatch.setattr(server, "_ledger", LicenseLedger())
    mcp = server.create_server()
    answer = call(mcp, "query_file_data", {"service_id": SID, "sql": sql, "request_id": "sql-query"})
    posted = [json.loads(body) for method, path, body in seen if path.endswith("/query")]
    assert posted == [{"sql": sql}]
    assert answer["ok"] and answer["mode"] == "sql" and answer["total_rows"] == 201
    assert len(answer["rows"]) == 200 and len(answer["rows"][0][0]) <= 81
    assert answer["basis"] == result["basis"] and answer["truncated"] and "next_offset" not in answer
    report = call(mcp, "get_license_report", {"request_id": "sql-query"})
    assert SID in json.dumps(report)


@pytest.mark.parametrize("structured", [{"limit": 7}, {"where": []}])
def test_sql_with_structured_arguments_reaches_the_owner_for_rejection(monkeypatch, structured):
    seen = []
    use_search(monkeypatch, handler_for(result=400, seen=seen))
    answer = call(server.create_server(), "query_file_data", {"service_id": SID, "sql": "SELECT * FROM t", **structured})
    assert not answer["ok"] and answer["diagnosis"]["columns"] == ["관리기관명(text)", "카메라대수(integer)"]
    assert json.loads(next(body for _, path, body in seen if path.endswith("/query"))) == {"sql": "SELECT * FROM t", **structured}


@pytest.mark.parametrize("first_listing", ["missing", "unavailable"])
@pytest.mark.parametrize("query", [{}, {"sql": "SELECT * FROM t"}])
def test_local_query_prepares_a_missing_table_and_exposes_full_file_receipt(monkeypatch, first_listing, query):
    seen = []
    prepared = {"done": False}
    tables, result = copy.deepcopy(TABLES), copy.deepcopy(RESULT)
    tables["tables"][0].update(origin="on_demand", bytes=2000000)
    result["source"].update(origin="on_demand", bytes=2000000)
    def handler(request):
        seen.append((request.method, request.url.path, request.content))
        if request.url.path.endswith("/prepare"):
            assert json.loads(request.content) == PREPARE_BODY
            prepared["done"] = True
            return httpx.Response(200, json={**tables, "ok": True, "newly_fetched": True, "cache_hit": False})
        if request.url.path.startswith("/data/files/") and not prepared["done"]:
            return (httpx.Response(404, json={"detail": "missing"}) if first_listing == "missing" else
                    httpx.Response(200, json={"tables": [], "unavailable": [{"reason": "not processed"}]}))
        return handler_for(tables, result)(request)
    use_search(monkeypatch, handler)
    mcp = server.create_server()
    answer = call(mcp, "query_file_data", {"service_id": SID, **query})
    assert answer["ok"] and answer["acquisition"]["newly_fetched"]
    assert answer["source"] == {**result["source"], "newly_fetched": True}
    answer = call(mcp, "query_file_data", {"service_id": SID, **query})
    assert answer["ok"] and answer["source"]["newly_fetched"] is False
    assert sum(path.endswith("/prepare") for _, path, _ in seen) == 1


@pytest.mark.parametrize("cause", ["no_download", "robots_denied", "too_large", "unsupported", "read_failed", "daily_bytes", "empty_file", "agency_download"])
def test_file_preparation_failure_is_a_reasoned_diagnosis_not_an_empty_answer(monkeypatch, cause):
    def handler(request):
        if request.url.path.endswith("/prepare"):
            return httpx.Response(200, json={"ok": False, "tables": [], "newly_fetched": False,
                "failure_cached": True, "retry_after": 12345, "diagnosis": {"cause": cause, "message": "수신 불가",
                **({"next": "제공기관 사이트에서 내려받으세요: http://agency.example.test/files?id=7"} if cause == "agency_download" else {})}})
        return handler_for(tables=None)(request)
    use_search(monkeypatch, handler)
    result = call(server.create_server(), "query_file_data", {"service_id": SID})
    assert result["ok"] is False and result["diagnosis"]["cause"] == cause
    assert result["acquisition"] == {"newly_fetched": False, "failure_cached": True, "retry_after": 12345}
    if cause == "read_failed":
        hint = result["diagnosis"]["next"]
        assert "표로 만들지 못한 파일" in hint and "call_public_api" in hint and "내려받기 연산" in hint
        assert "xlsx" in hint and "fields=['content']" in hint and "text_offset=0" in hint
    if cause == "agency_download":
        assert "http://agency.example.test/files?id=7" in result["diagnosis"]["next"]


def _quota_handler(cause, detail):
    def handler(request):
        if request.url.path.endswith("/prepare"):
            return httpx.Response(200, json={"ok": False, "tables": [], "newly_fetched": False,
                                             "diagnosis": {"cause": cause, "message": "하루 상한"}})
        if request.url.path.startswith("/data/files/"):
            return httpx.Response(404, json={"detail": "missing"})
        return httpx.Response(200, json=detail)
    return handler


@pytest.mark.parametrize("cause", ["daily_requests", "daily_bytes"])
def test_daily_quota_refusal_names_the_other_way_to_read_the_same_document(monkeypatch, cause):
    use_search(monkeypatch, _quota_handler(cause, DETAIL))
    result = call(server.create_server(), "query_file_data", {"service_id": SID})
    diagnosis = result["diagnosis"]
    assert diagnosis["cause"] == cause
    assert diagnosis["alternative"]["tool"] == "call_public_api" and diagnosis["alternative"]["service_id"] == SID
    assert diagnosis["alternative"]["operation_id"] and diagnosis["retry_at"].endswith("+00:00")
    steps = result["summary"]["outcome"]["next"]
    assert result["summary"]["outcome"]["terminal"] is False
    assert [s["kind"] for s in steps] == ["alternative_route", "retry"] and steps[0]["tool"] == "call_public_api"


def test_daily_quota_alternative_carries_a_ready_call_frame_from_the_operation_spec(monkeypatch):
    fields = [{"endpoint_id": f"GET {DOWNLOAD}", "name": "sido", "required": True, "example": "서울"},
              {"endpoint_id": f"GET {DOWNLOAD}", "name": "year", "required": True},
              {"endpoint_id": f"GET {DOWNLOAD}", "name": "note", "required": False, "example": "x"}]
    use_search(monkeypatch, _quota_handler("daily_requests", {**DETAIL, "request_fields": fields}))
    alternative = call(server.create_server(), "query_file_data", {"service_id": SID})["diagnosis"]["alternative"]
    # 필수 인자만 예 값(없으면 빈 칸)으로 채운 틀. 선택 인자는 싣지 않는다
    assert alternative["params"] == {"sido": "서울", "year": ""}
    # 반대 사례: 인자가 없는 내려받기 연산은 빈 틀(그대로 부르면 된다)
    use_search(monkeypatch, _quota_handler("daily_requests", DETAIL))
    assert call(server.create_server(), "query_file_data", {"service_id": SID})["diagnosis"]["alternative"]["params"] == {}


@pytest.mark.parametrize("detail", [
    {**DETAIL, "file_info": {"delivery": "agency", "agency_url": "http://agency.example.test/f", "extension": "CSV"}},
    {**DETAIL, "file_info": {"extension": "HWP5", "delivery": "portal"}},
], ids=["agency_delivery", "non_tabular"])
def test_daily_quota_refusal_without_another_way_is_terminal_with_a_retry_time(monkeypatch, detail):
    use_search(monkeypatch, _quota_handler("daily_requests", detail))
    result = call(server.create_server(), "query_file_data", {"service_id": SID})
    diagnosis, outcome = result["diagnosis"], result["summary"]["outcome"]
    assert "alternative" not in diagnosis and diagnosis["retry_at"]
    assert outcome["terminal"] is True and [s["kind"] for s in outcome["next"]] == ["retry"]
    assert outcome["next"][0]["state"] == "deferred"


def test_other_preparation_failures_get_no_quota_fields(monkeypatch):
    use_search(monkeypatch, _quota_handler("too_large", DETAIL))
    diagnosis = call(server.create_server(), "query_file_data", {"service_id": SID})["diagnosis"]
    assert "retry_at" not in diagnosis and "alternative" not in diagnosis


def test_file_delivery_is_exposed_before_any_portal_download(monkeypatch):
    seen = []
    def handler(request):
        seen.append((request.method, request.url.path))
        if "/services/" in request.url.path and "/data/search/" in request.url.path:
            return httpx.Response(200, json={**DETAIL, "file_info": {"delivery": "agency", "agency_url": "http://agency.example.test/files?id=7", "extension": "CSV"}})
        return httpx.Response(404, json={"detail": "표 없음"})
    use_search(monkeypatch, handler)
    result = call(server.create_server(), "get_api_detail", {"service_id": SID})
    assert result["file_info"]["delivery"] == "agency"
    assert result["file_info"]["agency_url"] == "http://agency.example.test/files?id=7"
    assert all(method == "GET" and "fileDownload" not in path for method, path in seen)


def test_prepared_workbook_requires_a_sheet_table_choice_and_preserves_receipt(monkeypatch):
    tables = copy.deepcopy(TABLES)
    tables["tables"][0].update(sheet="첫 시트", bytes=54321)
    tables["tables"].append({**tables["tables"][0], "table": "FILE_1-1--s2", "sheet": "둘째 시트"})
    def handler(request):
        if request.url.path.endswith("/prepare"):
            return httpx.Response(200, json={**tables, "ok": True, "newly_fetched": True})
        return handler_for(tables=None)(request)
    use_search(monkeypatch, handler)
    result = call(server.create_server(), "query_file_data", {"service_id": SID})
    assert not result["ok"] and "표가 여러 개" in result["error"]
    assert [t["sheet"] for t in result["tables"]] == ["첫 시트", "둘째 시트"]
    assert all(t["bytes"] == 54321 and t["fetched_at"] and t["rows"] == 1200 for t in result["tables"])
    assert result["acquisition"]["newly_fetched"]


def test_prepare_request_carries_the_detail_addresses_delivery_and_agency_url(monkeypatch):
    agency = "http://agency.example.test/files?id=7"
    detail = {**DETAIL, "endpoints": [*DETAIL["endpoints"], {"url": DOWNLOAD.replace("FILE_1", "FILE_2"), "summary": None}],
              "file_info": {"delivery": "agency", "agency_url": agency, "extension": "CSV"}}
    seen = []
    def handler(request):
        if request.url.path.endswith("/prepare"):
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={**TABLES, "ok": True, "newly_fetched": True})
        if request.url.path.startswith("/data/files/"):
            return handler_for(tables=TABLES if seen else None)(request)
        return httpx.Response(200, json=detail)
    use_search(monkeypatch, handler)
    assert call(server.create_server(), "query_file_data", {"service_id": SID})["ok"]
    assert seen == [{"files": [{"url": DOWNLOAD, "name": "CCTV 현황"}, {"url": DOWNLOAD.replace("FILE_1", "FILE_2")}],
                     "delivery": "agency", "agency_url": agency}]


@pytest.mark.parametrize("endpoints", [[], [{"url": ""}, {"summary": "주소 없음"}]], ids=["no_endpoints", "no_address"])
def test_no_download_address_in_the_detail_means_no_prepare_request(monkeypatch, endpoints):
    seen = []
    def handler(request):
        seen.append(request.url.path)
        if request.url.path.startswith("/data/files/"):
            return httpx.Response(404, json={"detail": "로컬 표가 없습니다."})
        return httpx.Response(200, json={**DETAIL, "endpoints": endpoints})
    use_search(monkeypatch, handler)
    result = call(server.create_server(), "query_file_data", {"service_id": SID})
    assert result["ok"] is False and result["diagnosis"]["cause"] == "no_local_table"
    assert "호출 가능한 파일 내려받기 연산도 없습니다" in result["diagnosis"]["message"]
    assert result["summary"]["outcome"]["terminal"] is True  # 부를 대안도 없으므로 같은 호출을 되풀이하지 않는다.
    assert not any(path.endswith("/prepare") for path in seen)


def test_prepare_refused_by_the_file_server_is_a_reasoned_diagnosis(monkeypatch):
    def handler(request):
        if request.url.path.endswith("/prepare"):
            return httpx.Response(400, json={"detail": "files[0]는 포털 파일 내려받기 주소가 아닙니다."})
        return handler_for(tables=None)(request)
    use_search(monkeypatch, handler)
    result = call(server.create_server(), "query_file_data", {"service_id": SID})
    assert result["ok"] is False and result["diagnosis"]["cause"] == "no_local_table"
    assert "포털 파일 내려받기 주소가 아닙니다" in result["diagnosis"]["message"]


# --------------------------------------------------------------------------- 문서 유형별 전량 질의 경로

def test_file_api_document_with_download_address_is_prepared_and_queried_like_a_file_only_one(monkeypatch):
    """fileData_api도 포털 내려받기 주소가 있으면 거절하지 않고 같은 파일 서버 경로로 받아 질의한다."""
    seen = []
    prepared = {"done": False}
    def handler(request):
        seen.append((request.method, request.url.path))
        if request.url.path.endswith("/prepare"):
            assert json.loads(request.content) == PREPARE_BODY
            prepared["done"] = True
            return httpx.Response(200, json={**TABLES, "service_id": API_SID, "ok": True, "newly_fetched": True})
        if request.url.path.startswith("/data/files/") and not prepared["done"]:
            return httpx.Response(404, json={"detail": "missing"})
        return handler_for({**TABLES, "service_id": API_SID}, {**RESULT, "service_id": API_SID})(request)
    use_search(monkeypatch, handler)
    answer = call(server.create_server(), "query_file_data", {"service_id": API_SID, "group_by": ["관리기관명"], "aggregates": [{"fn": "count"}]})
    assert answer["ok"] and answer["acquisition"]["newly_fetched"] and answer["service_id"] == API_SID
    assert any(path == f"/data/files/services/{API_SID}/prepare" for _, path in seen)


def test_file_api_document_without_download_address_ends_with_a_reason_not_a_wrong_type_refusal(monkeypatch):
    def handler(request):
        if request.url.path.startswith("/data/files/"):
            return httpx.Response(404, json={"detail": "missing"})
        return httpx.Response(200, json={**DETAIL, "service_id": API_SID, "endpoints": []})
    use_search(monkeypatch, handler)
    result = call(server.create_server(), "query_file_data", {"service_id": API_SID})
    assert result["ok"] is False and result["diagnosis"]["cause"] == "no_local_table"
    assert result["summary"]["outcome"]["terminal"] is True


def test_non_file_document_is_still_refused_with_the_next_route(monkeypatch):
    use_search(monkeypatch, handler_for())
    result = call(server.create_server(), "query_file_data", {"service_id": NOT_FILE_SID})
    assert result["ok"] is False and result["diagnosis"]["cause"] == "not_file_csv"
    assert "list_operations" in result["diagnosis"]["next"]
