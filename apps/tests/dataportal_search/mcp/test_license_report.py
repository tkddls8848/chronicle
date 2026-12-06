"""작업 동안 다룬 문서의 이용허락범위를 서버가 모았다가 포털 표기 그대로 보고한다."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from dataportal_search.mcp import server
from dataportal_search.mcp.license_ledger import LicenseLedger
from dataportal_search.mcp.publicapi.caller import PublicApiResult
from dataportal_search.mcp.publicapi.spec import OperationInfo
from tests.dataportal_search.mcp.helpers import use_search

UNRESTRICTED = "이용허락범위 제한 없음"
TYPE_ONE = "공공누리 제1유형(출처표시)"
TYPE_ONE_THIRD_PARTY = "공공누리 제1유형(출처표시), 제3자 권리 포함"

LICENSES = {
    "fileData_api:15159903": {"raw": UNRESTRICTED, "raw_catalog": UNRESTRICTED},
    "openapi_new:15000001": {"raw": TYPE_ONE, "raw_catalog": TYPE_ONE_THIRD_PARTY},
    "standard:15017322": {"known": False, "redistributable": False, "raw": ""},
    "fileData_csv:15152300": {"raw": "", "raw_catalog": TYPE_ONE_THIRD_PARTY},
    "openapi_old:15084084": {"raw": TYPE_ONE},
    "standard:15000099": {"raw": UNRESTRICTED},
}
# 명세가 없어 부를 연산이 없는 문서(오픈API 없는 표준데이터).
NO_SPEC = "standard:15000099"
NAMES = {
    "fileData_api:15159903": ("인천광역시_응급의료 전용헬기 인계점 현황", "인천광역시"),
    "openapi_new:15000001": ("기상청_단기예보 조회서비스", "기상청"),
    "standard:15017322": ("전국지역특화거리표준데이터", "지방자치단체"),
    "fileData_csv:15152300": ("전력거래소_계통한계가격", "한국전력거래소"),
    "openapi_old:15084084": ("한국관광공사_국문 관광정보", "한국관광공사"),
    "standard:15000099": ("전국도서관표준데이터", "지방자치단체"),
}


def detail(service_id: str) -> dict:
    name, provider = NAMES[service_id]
    if service_id == NO_SPEC:
        endpoints = []
    elif service_id.startswith("fileData_"):
        endpoints = [{"endpoint_id": "e1", "operation_id": "download", "method": "GET",
                      "url": "https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_1&fileDetailSn=1"}]
    else:
        endpoints = [{"endpoint_id": "e1", "operation_id": "getList", "method": "GET", "url": "https://apis.data.go.kr/x/getList"}]
    return {"service_id": service_id, "name": name, "provider_agency_name": provider,
            "license": LICENSES[service_id], "endpoints": endpoints, "request_fields": [], "response_fields": []}


def search_handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path.startswith("/data/files/"):
        return httpx.Response(404, json={"detail": "로컬 표가 없습니다."})
    if path.endswith("/search"):
        return httpx.Response(200, json={"query": "q", "results": [
            {"service_id": sid, "name": NAMES[sid][0], "provider_agency_name": NAMES[sid][1]} for sid in NAMES
        ]})
    # Search처럼 번호만 받으면 유형을 붙이고, 유형이 틀린 정식 ID는 찾지 못한다.
    asked = path.rsplit("/services/", 1)[1]
    found = next((sid for sid in NAMES if asked in (sid, sid.partition(":")[2])), None)
    if found is None:
        return httpx.Response(404, json={"detail": "service_id not found"})
    return httpx.Response(200, json=detail(found))


class FakeCaller:
    """실제 조회기처럼 Search 상세(이 서버의 `_SearchDetail`)로 문서를 먼저 확인한다."""

    async def operation_listing(self, service_id):
        await server._SearchDetail().detail(service_id)
        if service_id == NO_SPEC:
            return [], {"cause": "no_spec", "message": "명세가 없습니다.", "next": "문서 화면을 확인하세요."}
        return [OperationInfo("getList", "GET", "https://apis.data.go.kr/x/getList", "목록", (), "serviceKey")], None

    async def call(self, service_id, operation_id, params, selection=None, max_pages=3):
        await server._SearchDetail().detail(service_id)
        ok = operation_id != "broken"
        rows = [] if operation_id == "empty" else [{"value": 1}]
        return PublicApiResult(service_id, operation_id, ok, 200 if ok else 500, "application/json",
                               {"rows": rows}, "[]", False, summary={"rows": len(rows)},
                               error="" if ok else "기관 오류", rows=rows)


@pytest.fixture
def mcp(monkeypatch):
    use_search(monkeypatch, search_handler)
    monkeypatch.setattr(server, "_caller_for", lambda ctx: FakeCaller())
    monkeypatch.setattr(server, "_ledger", LicenseLedger())
    return server.create_server()


def call(mcp, tool, arguments=None):
    _, result = asyncio.run(mcp.call_tool(tool, arguments or {}))
    return result


def test_report_lists_documents_handled_by_detail_operations_and_calls(mcp):
    call(mcp, "get_api_detail", {"service_id": "fileData_api:15159903"})
    call(mcp, "list_operations", {"service_id": "openapi_new:15000001"})
    call(mcp, "call_public_api", {"service_id": "standard:15017322", "operation_id": "getList"})
    call(mcp, "get_api_detail", {"service_id": "fileData_api:15159903"})  # 두 번 다뤄도 한 번만 적는다

    report = call(mcp, "get_license_report")

    assert [row["service_id"] for row in report["documents"]] == [
        "fileData_api:15159903", "openapi_new:15000001", "standard:15017322",
    ]
    first = report["documents"][0]
    assert first["name"] == "인천광역시_응급의료 전용헬기 인계점 현황"
    assert first["provider"] == "인천광역시"
    assert first["license"] == UNRESTRICTED
    assert first["page_url"] == "https://www.data.go.kr/data/15159903/fileData.do"
    assert UNRESTRICTED in report["markdown"] and "fileData_api:15159903" in report["markdown"]


def test_unreadable_detail_at_report_time_is_said_plainly(monkeypatch, mcp):
    call(mcp, "get_api_detail", {"service_id": "fileData_api:15159903"})
    use_search(monkeypatch, lambda request: httpx.Response(503, json={"detail": "down"}))

    [row] = call(mcp, "get_license_report")["documents"]

    assert row["service_id"] == "fileData_api:15159903"
    assert "읽지 못했습니다" in row["license"]


def test_two_sessions_separate_ledgers():
    """HTTP는 MCP 세션 헤더마다 장부가 따로다."""
    def ctx(session_id):
        request = SimpleNamespace(headers={"mcp-session-id": session_id})
        return SimpleNamespace(request_context=SimpleNamespace(request=request))

    assert server.ledger_session(ctx("a")) == "mcp:a"
    assert server.ledger_session(ctx("b")) == "mcp:b"


def test_sessions_keep_separate_books():
    ledger = LicenseLedger()
    ledger.record("a", "fileData_csv:1")
    ledger.record("b", "fileData_csv:2")

    assert ledger.take("a") == ["fileData_csv:1"]
    assert ledger.take("b") == ["fileData_csv:2"]


def test_each_request_id_keeps_its_own_ledger(mcp):
    """같은 서버를 여러 작업이 함께 써도 요청마다 장부가 따로다. 한 요청의 보고가 남의 문서를 비우지 않는다."""
    call(mcp, "get_api_detail", {"service_id": "fileData_api:15159903", "request_id": "q1"})
    call(mcp, "list_operations", {"service_id": "openapi_new:15000001", "request_id": "q2"})
    call(mcp, "call_public_api", {"service_id": "standard:15017322", "operation_id": "getList", "request_id": "q2"})
    call(mcp, "get_api_detail", {"service_id": "fileData_csv:15152300"})  # request_id 없는 세션 장부

    q2 = [row["service_id"] for row in call(mcp, "get_license_report", {"request_id": "q2"})["documents"]]
    assert q2 == ["openapi_new:15000001", "standard:15017322"]
    q1 = [row["service_id"] for row in call(mcp, "get_license_report", {"request_id": "q1"})["documents"]]
    assert q1 == ["fileData_api:15159903"]
    session = [row["service_id"] for row in call(mcp, "get_license_report")["documents"]]
    assert session == ["fileData_csv:15152300"]
    assert call(mcp, "get_license_report", {"request_id": "q2"})["documents"] == []
