"""검색·상세·연산·조회·지역 도구의 핵심 HTTP 계약."""

import asyncio

import httpx
import pytest

from dataportal_search.mcp import server
from dataportal_search.mcp.publicapi.caller import PublicApiResult
from dataportal_search.mcp.publicapi.spec import OperationInfo
from tests.dataportal_search.mcp.helpers import isolated_dataportal, use_search  # noqa: F401

SEARCH_PAYLOAD = {
    "query": "미세먼지",
    "data_ready": True,
    "results": [
        {"service_id": "openapi_link:15086828", "api_type": "openapi_link", "name": "김해시_미세먼지 정보",
         "provider_agency_name": "경상남도 김해시", "category": "환경 - 대기", "description": "센서 " * 200, "score": 0.9},
        {"service_id": "standard:15017322", "api_type": "standard", "name": "전국지역특화거리표준데이터",
         "provider_agency_name": "지방자치단체", "category": "관광", "description": "특화거리", "score": 0.5},
        {"service_id": "fileData_csv:15000593", "api_type": "fileData_csv", "name": "하동군_의료기관안내 DB",
         "provider_agency_name": "경상남도 하동군", "category": "보건", "description": "의료기관", "score": 0.4},
    ],
}

DOWNLOAD = "https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=F1"
DETAIL_PAYLOAD = {
    "service_id": "fileData_csv:15000593",
    "api_type": "fileData_csv",
    "name": "하동군_의료기관안내 DB",
    "provider_agency_name": "경상남도 하동군",
    "keywords": ["병원"],
    "endpoints": [{"endpoint_id": f"GET {DOWNLOAD}", "method": "GET", "path": "", "url": DOWNLOAD, "summary": "의료기관 DB"}],
    "request_fields": [],
    "response_fields": [
        {"endpoint_id": f"GET {DOWNLOAD}", "name": "연번", "type": "varchar", "description": "의료기관 순서"},
        {"endpoint_id": "GET other", "name": "다른연산", "type": "", "description": ""},
    ],
}


def test_tools_call_search_http_contract(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path.startswith("/data/files/"):
            return httpx.Response(404, json={})
        if request.url.path.endswith("/search"):
            return httpx.Response(200, json=SEARCH_PAYLOAD)
        return httpx.Response(200, json=DETAIL_PAYLOAD)

    use_search(monkeypatch, handler)
    mcp = server.create_server()
    _, found = asyncio.run(mcp.call_tool("search_api_docs", {"query": "미세먼지", "top_k": 2}))
    _, detail = asyncio.run(mcp.call_tool("get_api_detail", {"service_id": "fileData_csv:15000593"}))
    assert found["results"][0]["service_id"] == "openapi_link:15086828"
    assert detail["service_id"] == "fileData_csv:15000593" and detail["name"] == DETAIL_PAYLOAD["name"]

    # 검색은 상위 문서의 상세를 읽어 호출 요약을 붙인다. 순서는 동시 요청이라 정해지지 않는다.
    assert seen[0] == ("POST", "/data/search/search")
    assert sorted(seen[1:3]) == [
        ("GET", "/data/search/services/openapi_link:15086828"), ("GET", "/data/search/services/standard:15017322"),
    ]
    assert seen[3:] == [
        ("GET", "/data/search/services/fileData_csv:15000593"),
        ("GET", "/data/files/services/fileData_csv:15000593/tables"),
    ]


@pytest.mark.parametrize("source,info,expected", [
    ("fileData_csv", {"extension": "csv", "delivery": "agency", "agency_url": "PRIVATE_URL", "total_rows": 9}, {"extension": "CSV", "delivery": "agency"}),
    ("fileData_csv", {"extension": "PDF", "delivery": "portal"}, {"extension": "PDF"}),
    ("fileData_csv", {"extension": "SHP", "delivery": "unknown"}, {"extension": "SHP"}),
    ("fileData_csv", {"delivery": "agency"}, {"delivery": "agency"}),
    ("fileData_api", {"extension": "CSV", "delivery": "agency"}, {}),
    ("standard", {"extension": "CSV", "delivery": "agency"}, {}),
    ("openapi_new", {"extension": "CSV", "delivery": "agency"}, {}),
    ("fileData_csv", "malformed", {}),
])
def test_search_cards_show_only_csv_file_format_and_agency_delivery(source, info, expected):
    row = {"service_id": source + ":15000001", "file_info": info}
    card = server.project_search({"results": [row]}, 1)["results"][0]
    assert {k:card[k] for k in ("extension", "delivery") if k in card} == expected
    assert "file_info" not in card and "agency_url" not in card and "total_rows" not in card


@pytest.mark.parametrize("separate", [False, True])
def test_search_description_snippets_preserve_detail_reading_offsets(separate):
    source = "배경 안내. " * 40 + "거래횟수 50회 미만. 간이과세자는 제외한다."
    offset = source.index("거래횟수")
    snippets = [{"offset": offset, "text": source[offset:offset + 160]}]
    row = {"service_id": "openapi_new:19990009", "description": source, "description_snippets": snippets}
    payload = {"results": [], "guidance_candidate": row} if separate else {"results": [row]}
    result = server.project_search(payload, 1)
    card = result["guidance_candidate"] if separate else result["results"][0]
    assert card["description_snippets"] == snippets
    assert card["description"] == source[:80] + "…"
    detail = server.project_detail(row)
    assert detail["description_text"]["total_chars"] == len(source)
    part = server.project_detail(row, text_offset=card["description_snippets"][0]["offset"])
    assert part["content"].startswith(snippets[0]["text"])


@pytest.mark.parametrize('source', [None, {'url': 'https://agency.go.kr/page',
    'origin': 'portal_info_url', 'purpose': 'external_document', 'validation': 'agency-source-v1'}])
def test_detail_agency_source_projection_and_hint(monkeypatch, source):
    payload = {'service_id': 'openapi_link:1', 'endpoints': []}
    if source is not None:
        payload['agency_source'] = source
    use_search(monkeypatch, lambda request: httpx.Response(200, json=payload))
    mcp = server.create_server()
    _, result = asyncio.run(mcp.call_tool('get_api_detail', {'service_id': 'openapi_link:1'}))
    if source is None:
        assert 'agency_source' not in result and 'agency_source_note' not in result
    else:
        assert result['agency_source'] == {'url': source['url']}
        assert result['agency_source_note'] == 'read_agency_document로 이 기관 원문을 읽을 수 있음. 폼·JS·다른 호스트는 읽지 않음'


def test_file_search_hint_below_call_window_needs_no_extra_detail(monkeypatch):
    rows = [{"service_id": f"openapi_new:{n}"} for n in range(3)] + [
        {"service_id": "fileData_csv:4", "file_info": {"extension": "XLSX", "delivery": "agency"}},
        {"service_id": "fileData_csv:5", "file_info": {"extension": "CSV", "delivery": "portal"}}]
    seen = []
    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(200, json={"results": rows} if request.url.path.endswith("/search") else {})
    use_search(monkeypatch, handler)
    body = asyncio.run(server.create_server().call_tool("search_api_docs", {"query": "파일", "top_k": 5}))[1]
    assert body["results"][3]["delivery"] == "agency" and body["results"][4]["extension"] == "CSV"
    assert "delivery" not in body["results"][4] and len(seen) == 6
    assert seen[0].endswith("/search") and all("/services/" in path for path in seen[1:])
    assert [r["service_id"] for r in body["results"]] == [r["service_id"] for r in rows]


def test_lookup_region_gives_the_code_the_operation_wants():
    mcp = server.create_server()

    _, five = asyncio.run(mcp.call_tool("lookup_region", {"name": "강동구", "code_system": "sigungu5"}))
    _, ten = asyncio.run(mcp.call_tool("lookup_region", {"name": "강동구", "code_system": "bjd10"}))
    _, grid = asyncio.run(mcp.call_tool("lookup_region", {"name": "강동구", "code_system": "kma_grid"}))

    assert five["regions"][0]["code"] == "11740"
    assert ten["regions"][0]["code"] == "1174000000"
    assert set(grid["regions"][0]["code"]) == {"nx", "ny"}
    with pytest.raises(Exception, match="code_system"):
        asyncio.run(mcp.call_tool("lookup_region", {"name": "강동구", "code_system": "zip"}))


@pytest.mark.parametrize("error,expected", [
    (httpx.ConnectError, "dataportal_search.server"),
    # 늦은 응답은 꺼진 서버와 구별한다(기동 직후 부하로 30초를 넘던 사례를 연결 실패로 보고했다).
    (httpx.ReadTimeout, "초 안에 응답하지 않았습니다"),
])
def test_search_down_explains_how_to_start_it(monkeypatch, error, expected):
    def handler(request: httpx.Request) -> httpx.Response:
        raise error("refused", request=request)

    use_search(monkeypatch, handler)
    with pytest.raises(Exception, match=expected):
        asyncio.run(server.create_server().call_tool("search_api_docs", {"query": "미세먼지"}))


# --------------------------------------------------------- 조회 도구


class _FakeCaller:
    def __init__(self):
        self.calls = []

    async def operation_listing(self, service_id):
        return [OperationInfo("getList", "GET", "https://apis.data.go.kr/x/getList", "목록",
                              ({"name": "pageNo", "required": False, "description": "쪽", "type": "string"},),
                              "serviceKey")], None

    async def call(self, service_id, operation_id, params, selection=None, max_pages=3):
        self.calls.append((service_id, operation_id, params))
        self.selection = selection
        if operation_id == "missing":
            raise ValueError("'missing'은 호출 가능한 GET 연산이 아닙니다.")
        return PublicApiResult(service_id, operation_id, True, 200, "application/json",
                               {"rows": []}, "x" * (server.MAX_PREVIEW + 10), False,
                               summary={"rows": 3, "total_count": 3})


def test_operations_hide_the_key_parameter_name(monkeypatch):
    fake = _FakeCaller()
    monkeypatch.setattr(server, "_caller_for", lambda ctx: fake)
    mcp = server.create_server()

    _, result = asyncio.run(mcp.call_tool("list_operations", {"service_id": "openapi_new:1"}))

    [operation] = result["operations"]
    assert operation["needs_service_key"] is True
    assert operation["needs_agency_key"] is False
    assert "key_param" not in operation and "agency_key_param" not in operation
    assert operation["params"] == [{"name": "pageNo", "required": False, "description": "쪽"}]
    assert "non_measures" not in operation and "units" not in operation


def test_call_public_api_passes_params_and_clips_preview(monkeypatch):
    fake = _FakeCaller()
    monkeypatch.setattr(server, "_caller_for", lambda ctx: fake)
    mcp = server.create_server()

    _, result = asyncio.run(mcp.call_tool(
        "call_public_api",
        {"service_id": "standard:15017322", "operation_id": "getList", "params": {"pageNo": "1"}},
    ))
    assert fake.calls == [("standard:15017322", "getList", {"pageNo": "1"})]
    assert result["ok"] is True and result["summary"]["rows"] == 3
    assert len(result["preview"]) == server.MAX_PREVIEW and result["truncated"] is True

    _, refused = asyncio.run(mcp.call_tool(
        "call_public_api", {"service_id": "standard:15017322", "operation_id": "missing"}))
    assert refused["ok"] is False and "호출 가능한 GET 연산이 아닙니다" in refused["error"]
    assert "registration" not in result and "registration" not in refused


# --- 이용허락범위 -----------------------------------------------------------
# 판단은 크롤러가 한다(domain/license.py). MCP는 결론과 근거 문장만 낸다.


@pytest.mark.parametrize("license_value,attribution", [(None, None), ({"raw": "", "known": False, "attribution_required": True}, None),
    ({"raw": "출처표시", "attribution_required": True}, True),
    ({"raw": "", "raw_catalog": "출처표시", "known": True, "attribution_required": True}, True),
    ({"raw": "이용허락범위 제한 없음", "attribution_required": False}, False)])
def test_a_missing_license_is_never_redistributable(license_value, attribution, monkeypatch):
    """포털이 값을 주지 않는 표준데이터가 여기로 온다. 모르는 것은 막는다."""
    projected = server.project_license(license_value)

    assert projected["redistributable"] is False
    assert projected["kogl_type"] is None
    assert projected["attribution_required"] is attribution
    seen = []
    def reply(request):
        seen.append((request.method, request.url.path))
        return httpx.Response(200, json={"service_id": "openapi_new:19990009", "license": license_value})
    use_search(monkeypatch, reply)
    _, detail = asyncio.run(server.create_server().call_tool("get_api_detail", {"service_id": "openapi_new:19990009"}))
    assert seen == [("GET", "/data/search/services/openapi_new:19990009")]
    assert detail["license"]["attribution_required"] is attribution
    assert detail["license"]["redistributable"] is False


@pytest.mark.parametrize("field,length", [("description", 4500), ("response_fields.facet", 4500),
                                         ("description", 12), ("response_fields.facet", 12)])
def test_document_text_can_be_read_to_the_end(monkeypatch, field, length):
    import hashlib
    from dataportal_search.mcp.document_projection import compact_operation
    from dataportal_search.mcp.publicapi import operations_from_detail
    payload = {"service_id": "openapi_new:19990009", "description": "가" * length,
               "next_registration_date": "2000-01-01",
               "freshness": {"status": "stale", "index_status": "fresh", "source_status": "overdue", "message": "등록 예정일 초과"},
               "endpoints": [{"endpoint_id": "e", "operation_id": "read", "method": "GET", "url": "https://8.8.8.8/read"}],
               "response_fields": [{"endpoint_id": "e", "name": "facet", "description": "나" * length}]}
    seen = []
    def reply(request):
        seen.append((request.method, request.url.path))
        return httpx.Response(200, json=payload)
    use_search(monkeypatch, reply)
    mcp = server.create_server()
    _, first = asyncio.run(mcp.call_tool("get_api_detail", {"service_id": payload["service_id"]}))
    assert first["freshness"] == payload["freshness"]
    assert first["next_registration_date"] == "2000-01-01"
    assert seen == [("GET", "/data/search/services/openapi_new:19990009")]
    source = payload["description"] if field == "description" else payload["response_fields"][0]["description"]
    shown = first if field == "description" else first["endpoints"][0]["response_fields"][0]
    if length > 300:
        assert shown["description_text"]["next_offset"] > 0
        assert shown["description"].endswith("…")
    else:
        assert "description_text" not in shown
    chunks, offset, hashes = [], 0, set()
    while offset is not None:
        _, part = asyncio.run(mcp.call_tool("get_api_detail", {"service_id": payload["service_id"],
            "text_field": field, "operation_id": "read", "text_offset": offset}))
        chunks.append(part["content"])
        hashes.add(part["text"]["sha256"])
        offset = part["text"]["next_offset"]
    assert "".join(chunks) == source
    assert hashes == {hashlib.sha256(source.encode("utf-8")).hexdigest()}
    hint = compact_operation(operations_from_detail(payload)[0], payload["response_fields"])
    assert bool(hint.get("outputs_note")) == (length > 24)


class _AgencyKeyCaller(_FakeCaller):
    """명세가 다른 호스트의 키 인자를 밝힌 연산. 저장된 기관키가 없어 보내기 전에 거절한다."""

    async def call(self, service_id, operation_id, params, selection=None, max_pages=3):
        from dataportal_search.mcp.publicapi.caller import PublicApiError

        refused = PublicApiError("이 연산은 api.example.org 기관이 발급한 키(인자 authToken)가 필요해 호출하지 않았습니다.",
                                 cause="agency_key")
        refused.key_host, refused.key_param = "api.example.org", "authToken"
        raise refused


def test_agency_key_refusal_offers_the_local_key_command(monkeypatch):
    monkeypatch.setattr(server, "_caller_for", lambda ctx: _AgencyKeyCaller())
    use_search(monkeypatch, lambda request: httpx.Response(200, json={"service_id": "openapi_link:1", "endpoints": []}))
    _, result = asyncio.run(server.create_server().call_tool(
        "call_public_api", {"service_id": "openapi_link:1", "operation_id": "getList"}))
    assert "key set --host api.example.org --parameter authToken" in result["diagnosis"]["next"]


def test_regulation_tools_registered_with_schemas():
    mcp = server.create_server()
    tools = {tool.name: tool.inputSchema for tool in asyncio.run(mcp.list_tools())}
    assert set(tools['search_regulations']['properties']) == {
        'query', 'corpus', 'jurisdiction', 'scope', 'status', 'page', 'page_size', 'request_id'}
    assert set(tools['search_regulations']['required']) == {'query', 'corpus'}
    assert set(tools['read_regulation']['properties']) == {'regulation_ref', 'article', 'match', 'text_offset', 'request_id'}
    # 진행 장부(tool_tracking)가 request_id가 없던 도구에 더하는 선택 인자. 필수 인자는 늘지 않는다.
    assert set(tools['read_law']['properties']) == {'law_serial', 'effective_date', 'article', 'annex', 'annex_kind', 'match', 'text_offset', 'request_id'}
    for name in ('search_laws', 'read_law', 'lookup_region', 'read_playbook'):
        assert tools[name]['properties']['request_id']['default'] == ''
        assert 'request_id' not in tools[name].get('required', [])
        assert 'ctx' not in tools[name]['properties']


def test_coverage_projection_is_search_owned_and_bounded():
    from dataportal_search.mcp.document_projection import project_search, project_detail
    coverage = {"region": {"level": "sigungu", "evidence": ["지역명"]}, "basis": "metadata"}
    card = project_search({"results": [{"service_id": "openapi_new:19999999", "coverage_summary": "가" * 300}]}, 1)["results"][0]
    assert card["coverage_summary"] == "가" * 160
    detail = project_detail({"service_id": "openapi_new:19999999", "coverage": coverage})
    assert detail["coverage"] == coverage


# --------------------------------------------------------------------------- 지역 목록(region_inventory) 투영
# 항목은 service_id·이름·근거만, 예산을 넘으면 줄이고 next_offset으로 이어 받는다. 목록을 다시 해석하거나 없음을 판정하지 않는다.

def _closed_list(total):
    return [{"service_id": f"fileData_csv:{index:05d}", "name": "가나다라" * 20 + str(index), "basis": ["declared", "observed"],
             "doc_type": "fileData_csv", "relation": "exact", "period": {"start": "2020-01-01"}} for index in range(total)]


def _search_with_closed_list(monkeypatch, docs, bodies):
    """Search가 닫힌 목록을 offset·limit으로 나눠 주는 가짜 서버."""
    import json

    def handler(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/search"):
            return httpx.Response(200, json={})
        body = json.loads(request.content)
        bodies.append(body)
        offset, limit = body.get("region_inventory_offset", 0), body["region_inventory_limit"]
        window = docs[offset:offset + limit]
        end = offset + len(window)
        return httpx.Response(200, json={"query": "q", "results": [], "data_ready": True, "region_inventory": {
            "version": 1, "region": {"code": "11000", "name": "서울특별시", "unit": "sido"}, "map": {"generation": "g", "complete": True},
            "counts": {"confirmed": len(docs), "jurisdiction": 0, "parent_region": 0, "nation": 1, "other_regions": 2, "unknown_scope": 3},
            "documents": {"confirmed": window, "jurisdiction": []}, "parent": None, "offset": offset,
            "truncated": end < len(docs), "next_offset": end if end < len(docs) else None}})

    use_search(monkeypatch, handler)


def test_region_inventory_projection_stays_in_budget_and_resumes_without_gaps(monkeypatch):
    import json
    from dataportal_search.mcp.region_inventory_projection import NAME_LIMIT, REGION_INVENTORY_BYTES, REGION_INVENTORY_PAGE
    docs, bodies = _closed_list(200), []
    _search_with_closed_list(monkeypatch, docs, bodies)
    mcp = server.create_server()
    seen, offset, pages, first = [], None, 0, True
    while offset is not None or first:
        arguments = {"query": "서울 q", **({} if offset is None else {"region_inventory_offset": offset})}
        first = False
        _, body = asyncio.run(mcp.call_tool("search_api_docs", arguments))
        found = body["region_inventory"]
        assert len(json.dumps(found, ensure_ascii=False).encode("utf-8")) <= REGION_INVENTORY_BYTES
        cards = found["documents"]["confirmed"]
        assert found["offset"] == (offset or 0) and found["shown"] == len(cards) and found["counts"]["unknown_scope"] == 3
        assert all(set(card) == {"service_id", "name", "basis"} and len(card["name"]) <= NAME_LIMIT + 1 for card in cards)
        assert cards[0]["basis"] == "declared+observed"
        seen += [card["service_id"] for card in cards]
        assert found["truncated"] is (found["next_offset"] is not None)
        offset, pages = found["next_offset"], pages + 1
    assert seen == [doc["service_id"] for doc in docs] and pages > 200 // REGION_INVENTORY_PAGE     # 예산이 쪽 크기보다 먼저 찬다
    assert all(body["region_inventory_limit"] == REGION_INVENTORY_PAGE for body in bodies)
    assert "region_inventory_offset" not in bodies[0] and len(bodies) == pages


def test_period_argument_is_forwarded_as_time_range_and_checked(monkeypatch):
    bodies = []
    _search_with_closed_list(monkeypatch, _closed_list(2), bodies)
    mcp = server.create_server()
    asyncio.run(mcp.call_tool("search_api_docs", {"query": "서울 q", "period": "2023~2025"}))
    asyncio.run(mcp.call_tool("search_api_docs", {"query": "서울 q"}))
    assert bodies[0]["time_range"] == "2023~2025" and "time_range" not in bodies[1]    # 인자 없음은 현행과 같다
    with pytest.raises(Exception, match="period"):
        asyncio.run(mcp.call_tool("search_api_docs", {"query": "서울 q", "period": "작년"}))


def test_region_inventory_offset_is_forwarded_and_checked(monkeypatch):
    bodies = []
    _search_with_closed_list(monkeypatch, _closed_list(5), bodies)
    mcp = server.create_server()
    _, body = asyncio.run(mcp.call_tool("search_api_docs", {"query": "서울 q", "region_inventory_offset": 3}))
    assert bodies[0]["region_inventory_offset"] == 3 and [card["service_id"] for card in body["region_inventory"]["documents"]["confirmed"]] == [
        "fileData_csv:00003", "fileData_csv:00004"] and body["region_inventory"]["next_offset"] is None
    with pytest.raises(Exception, match="0 이상"):
        asyncio.run(mcp.call_tool("search_api_docs", {"query": "서울 q", "region_inventory_offset": -1}))


@pytest.mark.parametrize("payload", [None, [], {"version": 2, "region": {"name": "x"}}, {"version": 1}, {"version": 1, "region": "서울"}])
def test_region_inventory_projection_ignores_a_shape_it_does_not_know(payload):
    from dataportal_search.mcp.region_inventory_projection import project_region_inventory
    assert project_region_inventory(payload) is None


def test_region_inventory_for_a_province_projects_children_and_waits_for_an_explicit_offset(monkeypatch):
    import json
    from dataportal_search.mcp.region_inventory_projection import REGION_INVENTORY_BYTES
    children = [{"code": f"4{index:04d}", "name": f"{index}시", "confirmed": index, "jurisdiction": 1} for index in range(31)]
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/search"):
            return httpx.Response(200, json={})
        body = json.loads(request.content)
        bodies.append(body)
        return httpx.Response(200, json={"query": "q", "results": [], "data_ready": True, "region_inventory": {
            "version": 1, "region": {"code": "41000", "name": "경기도", "unit": "sido"}, "map": {"generation": "g", "complete": True},
            "counts": {"confirmed": 3000, "jurisdiction": 200, "parent_region": 0, "nation": 1, "other_regions": 2, "unknown_scope": 3},
            "children": children, "sido_level_only": 7, "documents": {"confirmed": [], "jurisdiction": []},
            "documents_listed": "region_inventory_offset" in body, "parent": None, "offset": 0, "truncated": True, "next_offset": 0}})

    use_search(monkeypatch, handler)
    mcp = server.create_server()
    _, body = asyncio.run(mcp.call_tool("search_api_docs", {"query": "경기 q"}))
    found = body["region_inventory"]
    assert "region_inventory_offset" not in bodies[0]
    assert (found["documents_listed"], found["shown"], found["next_offset"], found["truncated"]) == (False, 0, 0, True)
    assert len(found["children"]) == 31 and set(found["children"][0]) == {"name", "confirmed", "jurisdiction"} and found["sido_level_only"] == 7
    assert len(json.dumps(found, ensure_ascii=False).encode("utf-8")) <= REGION_INVENTORY_BYTES
    # 문서 목록은 offset을 명시했을 때만 요청한다. 시도 질의는 문서를 아직 받지 않았으므로 absent가 아니라 부분 판정이다
    outcome = body["summary"]["outcome"]
    assert (outcome["verdict"], outcome["reason"]["code"]) == ("partial", "region_inventory_children_only")
    assert "region_inventory_children_only" in outcome["scope_checked"]["limitations"]
    asyncio.run(mcp.call_tool("search_api_docs", {"query": "경기 q", "region_inventory_offset": 0}))
    assert bodies[1]["region_inventory_offset"] == 0


def test_region_inventory_projection_follows_the_relevance_line_across_kinds_and_resumes_without_gaps(monkeypatch):
    """관련도 순 목록: 종류(confirmed·jurisdiction)와 무관하게 position 한 줄의 앞쪽부터 싣고, 예산으로 잘려도 next_offset 뒤에 빠짐이 없다."""
    import json
    from dataportal_search.mcp.region_inventory_projection import REGION_INVENTORY_BYTES
    total = 150
    docs = [{"service_id": f"fileData_csv:{index:05d}", "name": "가나다라" * 20 + str(index), "basis": ["jurisdiction" if index % 3 == 0 else "declared"],
             "position": index, "relevance_band": "high" if index < 70 else "low" if index < 100 else "none"} for index in range(total)]
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/search"):
            return httpx.Response(200, json={})
        body = json.loads(request.content)
        bodies.append(body)
        offset, limit = body.get("region_inventory_offset", 0), body["region_inventory_limit"]
        window = docs[offset:offset + limit]
        end = offset + len(window)
        return httpx.Response(200, json={"query": "q", "results": [], "data_ready": True, "region_inventory": {
            "version": 1, "region": {"code": "11110", "name": "서울특별시 종로구", "unit": "sigungu"}, "map": {"generation": "g", "complete": True},
            "counts": {"confirmed": 100, "jurisdiction": 50, "parent_region": 0, "nation": 1, "other_regions": 2, "unknown_scope": 3},
            "order": "relevance", "bands": {"high": 70, "low": 30, "none": 50},
            "documents": {"confirmed": [doc for doc in window if doc["basis"] == ["declared"]],
                          "jurisdiction": [doc for doc in window if doc["basis"] == ["jurisdiction"]]},
            "parent": None, "offset": offset, "truncated": end < total, "next_offset": end if end < total else None}})

    use_search(monkeypatch, handler)
    mcp = server.create_server()
    offset, covered, first = 0, [], None
    while offset is not None:
        _, body = asyncio.run(mcp.call_tool("search_api_docs", {"query": "종로구 q", "region_inventory_offset": offset}))
        found = body["region_inventory"]
        assert len(json.dumps(found, ensure_ascii=False).encode("utf-8")) <= REGION_INVENTORY_BYTES
        cards = [card for kind in ("confirmed", "jurisdiction") for card in found["documents"][kind]]
        ids = {card["service_id"] for card in cards}
        # 이 쪽이 실은 것은 position 줄의 offset부터 shown개이고 그 뒤부터 이어 받는다(종류별 나열에 끌려 건너뛰지 않는다)
        assert ids == {doc["service_id"] for doc in docs[offset:offset + found["shown"]]} and found["shown"] == len(cards)
        assert found["order"] == "relevance" and found["bands"] == {"high": 70, "low": 30, "none": 50}
        assert all(card["band"] in ("high", "low", "none") for card in cards)
        first = first or cards
        covered += sorted(ids)
        offset = found["next_offset"]
    assert sorted(covered) == [doc["service_id"] for doc in docs] and len(bodies) > total // 60
    # 첫 쪽은 high만이다(high가 쪽보다 많다)
    assert {card["band"] for card in first} == {"high"}


def test_caller_reads_the_stored_key_on_every_call_and_picks_up_a_new_one(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from dataportal_search import config

    # 키 파일은 사용자 설정 폴더에 쓰므로 임시 폴더로 옮긴다.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))

    ctx = SimpleNamespace(request_context=SimpleNamespace(request=None))
    assert server._caller_for(ctx)._service_key is None

    config.store_service_key("OWNER-KEY")
    assert server._caller_for(ctx)._service_key == "OWNER-KEY"

    config.store_service_key("NEW-KEY")
    assert server._caller_for(ctx)._service_key == "NEW-KEY"
