REQUIRED_DETAIL_FIELDS = [
    "service_id",
    "name",
    "description",
    "provider_agency_name",
    "category",
    "endpoints",
    "request_fields",
    "response_fields",
    "source",
]


def test_details_remain_available_while_startup_warms_providers(app_client, monkeypatch, tmp_path):
    import json
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from backend import component, main
    from backend.catalog import field_providers
    from backend.core import config

    root = tmp_path / "documents"
    folder = root / "openapi_new"
    folder.mkdir(parents=True)
    doc = {"api_id": "101", "info": {"목록명": "항목 상세"}, "api_spec": {"operations": [{
        "operation_id": "detail", "method": "GET", "url": "https://apis.data.go.kr/svc/detail",
        "request_params": [{"name": "entryId", "required": True, "example": "12345678"}],
        "response_fields": [{"name": "entryId"}],
    }]}}
    (folder / "101.json").write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", root)
    main.detail_provider.reload()
    monkeypatch.setattr(main.catalog_listing, "prepare", lambda: None)
    # 기동 미리 읽기는 검색을 한 번 실행해 첫 요청의 지연 적재 비용을 없앤다.
    warmed = []
    monkeypatch.setattr(main, "search", lambda request: warmed.append(request.include_detail_items))
    entered, release = Event(), Event()
    original = field_providers._document_rows
    def blocked(*args):
        entered.set()
        assert release.wait(10)
        return original(*args)
    monkeypatch.setattr(field_providers, "_document_rows", blocked)
    main.warm_started.set()
    main.warm_done.clear()
    with ThreadPoolExecutor(max_workers=2) as pool:
        warm = pool.submit(component._warm_catalog)
        try:
            assert entered.wait(5)
            assert app_client.get("/health").json()["warming"] is True
            response = pool.submit(app_client.get, "/services/openapi_new:101").result(timeout=2)
            assert response.status_code == 200
            detail = response.json()
            assert all(key in detail for key in REQUIRED_DETAIL_FIELDS)
            assert detail["endpoints"][0]["semantics"].get("requires_from_documents", []) == []
        finally:
            release.set()
            warm.result(timeout=5)
            main.warm_started.clear()
    assert warmed == [True]
    assert app_client.get("/health").json()["warming"] is False


def test_link_platform_spec_detail_facets_and_license_stay_consistent(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from backend.catalog.detail_service import ServiceDetailProvider, _build_flat_detail, _parse_endpoints
    from backend.catalog.semantics import document_facets
    params = [{'name': 'KEY', 'description': '인증키'}, {'name': 'Type', 'description': '응답 형식 json'},
              {'name': 'pIndex', 'description': '페이지 번호'}, {'name': 'pSize', 'description': '한 페이지 결과 수'}]
    policy = {'keyless_preview_rows': 5, 'page_size_max': 1000,
              'request_defaults': {'Type': 'json', 'pSize': '100'}, 'result_codes': {'ERROR-290': 'agency_key'}}
    op = {'operation_id': 'unrelated', 'method': 'GET', 'path': '/unrelated',
          'url': 'https://arbitrary.example/unrelated', 'request_params': params,
          'response_fields': [{'name': 'value', 'path': 'unrelated.row.value'}], 'call_policy': policy}
    doc = {'api_id': '123', 'api_type': 'openapi_link', 'info': {'license': {'known': True, 'redistributable': False}},
           'api_spec': {'spec_version': 1, 'source': 'portal_openapi_meta', 'operations': [op]}}
    detail = _build_flat_detail('openapi_link:123', doc, tmp_path / '123.json')
    assert detail['endpoints'][0]['semantics']['callable'] == 'agency_key'
    assert detail['endpoints'][0]['call_policy'] == policy
    assert detail['license']['redistributable'] is False
    assert document_facets([op])['callable'] == ['agency_key']
    roles = {p['name']: p.get('semantic', {}) for p in detail['request_fields']}
    assert roles['pIndex']['role'] == 'page' and roles['pSize']['role'] == 'size'
    assert roles['Type']['kind'] == 'format'
    assert _parse_endpoints({'api_spec': None}) == []
    path = tmp_path / '123.json'
    path.write_text(json.dumps(doc), encoding='utf-8')
    provider = ServiceDetailProvider()
    monkeypatch.setattr(provider, '_find_flat_file', lambda sid: path)
    monkeypatch.setattr(provider, '_catalog_builder', lambda: SimpleNamespace(build=lambda sid: {
        'service_id': sid, 'endpoints': [], 'request_fields': [], 'response_fields': []}))
    for mode in ('stale-catalog', 'flat'):
        if mode == 'flat':
            monkeypatch.setattr(provider, '_catalog_builder', lambda: None)
        projected = provider.get_detail('openapi_link:123')
        for key in ('endpoints', 'request_fields', 'response_fields', 'license'):
            assert projected[key] == detail[key]


def test_link_agency_source_uses_only_explicit_safe_info_url(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from backend.catalog.detail_service import ServiceDetailProvider, _build_flat_detail

    path = tmp_path / 'link.json'
    provider = ServiceDetailProvider()
    monkeypatch.setattr(provider, '_find_flat_file', lambda sid: path)
    monkeypatch.setattr(provider, '_catalog_builder', lambda: SimpleNamespace(build=lambda sid: {'service_id': sid}))
    cases = [
        ('https://agency.go.kr/page?id=1', True),
        ('http://agency.go.kr/page', True), ('http://agency.go.kr:8080/page', False), ('ftp://agency.go.kr/page', False),
        ('http://10.0.0.1/page', False), ('https://10.0.0.1/page', False),
        ('https://[::1]/page', False), ('https://user@agency.go.kr/page', False),
        ('https://agency.go.kr:444/page', False), ('https://agency.go.kr/page?serviceKey=x', False),
        ('https://agency.go.kr/page?OC=x', False), ('https://agency.go.kr/page;jsessionid=x', False),
        ('https://agency.go.kr/page?next=https%3A%2F%2Fother.go.kr', False),
        ('https://agency.go.kr/a https://other.go.kr/b', False),
        ('https://agency.go.kr/a,https://other.go.kr/b', False),
        ('https://127.0.0x1/page', False), ('https://private.local/page', False),
        ('https://localhost/page', False), ('https://www.data.go.kr/data/1/openapi.do', False),
        ('https://agency.go.kr/\\evil', False), ('https://agency.go.kr/a\n', False),
    ]
    for url, accepted in cases:
        doc = {'info': {'URL': url}, 'api_spec': None}
        path.write_text(json.dumps(doc), encoding='utf-8')
        flat = _build_flat_detail('openapi_link:1', doc, path)
        catalog = provider.get_detail('openapi_link:1')
        assert ('agency_source' in flat) is accepted, url
        assert flat.get('agency_source') == catalog.get('agency_source'), url
        if accepted:
            assert flat['agency_source'] == {'url': url, 'origin': 'portal_info_url',
                'purpose': 'external_document', 'validation': 'agency-source-v1'}
        assert 'agency_source' not in _build_flat_detail('fileData_csv:1', doc, path)
    path.unlink()
    assert 'agency_source' not in provider.get_detail('openapi_link:1')


def test_detail_with_canonical_id(app_client):
    response = app_client.get("/services/openapi_new:15000001")
    assert response.status_code == 200
    body = response.json()
    for field in REQUIRED_DETAIL_FIELDS:
        assert field in body, f"missing field: {field}"
    assert body["service_id"] == "openapi_new:15000001"
    assert body["name"] == "한국환경공단_에어코리아_대기오염정보"
    assert body["provider_agency_name"] == "한국환경공단"
    assert body["detail_source"] == "apidata_flat"


def test_detail_endpoints_and_fields_parsed(app_client):
    body = app_client.get("/services/openapi_new:15000001").json()

    assert body["counts"]["endpoints"] == 1
    endpoint = body["endpoints"][0]
    assert endpoint["method"] == "GET"
    assert endpoint["path"] == "/getCtprvnRltmMesureDnsty"

    request_names = {f["name"] for f in body["request_fields"]}
    assert {"serviceKey", "sidoName", "numOfRows"} <= request_names
    service_key = next(f for f in body["request_fields"] if f["name"] == "serviceKey")
    assert service_key["required"] is True
    assert service_key["role"] == "request"

    response_names = {f["name"] for f in body["response_fields"]}
    assert {"pm10Value", "pm25Value", "dataTime"} <= response_names


def test_detail_source_has_no_absolute_path(app_client):
    body = app_client.get("/services/openapi_new:15000001").json()
    raw_path = body["source"]["raw_path"]
    assert raw_path
    assert not raw_path.startswith("/")
    assert ":\\" not in raw_path
    assert body["source"]["url"].startswith("https://www.data.go.kr/")


def test_detail_with_pure_api_id_is_normalized(app_client):
    response = app_client.get("/services/15000001")
    assert response.status_code == 200
    assert response.json()["service_id"] == "openapi_new:15000001"


def test_detail_with_sparse_document(app_client):
    """endpoints/swagger가 빈 문서도 최소 계약 필드를 채워 반환한다."""
    response = app_client.get("/services/openapi_new:15000002")
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "국토교통부_버스도착정보"
    assert body["endpoints"] == []
    assert body["request_fields"] == []
    assert body["response_fields"] == []


def test_detail_unsupported_prefix_is_400(app_client):
    response = app_client.get("/services/filedata:15000001")
    assert response.status_code == 400
    body = response.json()
    assert body["ok"] is False
    assert body["error_code"] == "UNSUPPORTED_SOURCE"


def test_detail_invalid_format_is_400(app_client):
    response = app_client.get("/services/not-a-valid-id")
    assert response.status_code == 400
    body = response.json()
    assert body["ok"] is False
    assert body["error_code"] == "INVALID_SERVICE_ID"


def test_detail_missing_id_is_404(app_client):
    response = app_client.get("/services/openapi_new:99999999")
    assert response.status_code == 404
    body = response.json()
    assert body["ok"] is False
    assert body["error_code"] == "NOT_FOUND"
    assert body["message"] == "service_id not found"


def test_detail_without_any_data_source_is_503(app_client, monkeypatch, tmp_path):
    from backend import main
    from backend.core import config

    monkeypatch.setattr(config, "APIDATA_ROOT", tmp_path / "missing_apidata")
    main.detail_provider.reload()
    response = app_client.get("/services/openapi_new:15000001")
    assert response.status_code == 503
    body = response.json()
    assert body["ok"] is False
    assert body["error_code"] == "SERVICE_UNAVAILABLE"


def test_link_and_old_documents_are_served_with_the_same_contract(app_client, monkeypatch, tmp_path, fixture_apidata_dir):
    """문서 유형이 달라도 api_spec이 같은 모양이므로 상세 계약도 같다."""
    import json
    import shutil

    from backend import main
    from backend.core import config

    root = tmp_path / "apidata"
    shutil.copytree(fixture_apidata_dir / "openapi_new", root / "openapi_new")
    (root / "openapi_link").mkdir()
    (root / "openapi_old").mkdir()
    link_doc = {
        "api_id": "15005231",
        "api_type": "openapi_link",
        "crawled_url": "https://www.data.go.kr/data/15005231/openapi.do",
        "info": {"목록명": "경기도 정기간행물 현황", "제공기관": "경기도", "분류체계": "문화관광", "키워드": "간행물"},
        "api_spec": {
            "spec_version": 1,
            "source": "portal_openapi_meta",
            "operations": [
                {
                    "operation_id": "Pdical",
                    "method": "GET",
                    "path": "/Pdical",
                    "url": "https://openapi.gg.go.kr/Pdical",
                    "summary": "경기도 정기간행물 현황",
                    "request_params": [
                        {"name": "KEY", "type": "string", "required": False, "description": "인증키", "default": ""},
                        {"name": "PUBLCTN_TITLE", "type": "string", "required": False, "description": "간행물명", "default": ""},
                    ],
                    "response_fields": [{"path": "PUBLCTN_TITLE", "name": "PUBLCTN_TITLE", "type": "", "description": "간행물명"}],
                    "result_codes": [{"code": "000", "description": "[INFO] 정상 처리되었습니다."}],
                }
            ],
        },
    }
    (root / "openapi_link" / "15005231.json").write_text(json.dumps(link_doc, ensure_ascii=False), encoding="utf-8")
    old_doc = {**link_doc, "api_id": "15000017", "api_type": "openapi_old"}
    (root / "openapi_old" / "15000017.json").write_text(json.dumps(old_doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", root)
    main.detail_provider.reload()

    body = app_client.get("/services/15005231").json()
    assert body["service_id"] == "openapi_link:15005231"
    assert body["api_type"] == "openapi_link"
    assert body["endpoints"][0]["endpoint_id"] == "GET /Pdical"
    assert [f["name"] for f in body["request_fields"]] == ["KEY", "PUBLCTN_TITLE"]
    assert body["response_fields"][0]["field_id"] == "GET /Pdical:PUBLCTN_TITLE"

    assert app_client.get("/services/openapi_old:15000017").json()["api_type"] == "openapi_old"
    # 번호가 같아도 다른 유형으로는 찾지 않는다.
    assert app_client.get("/services/openapi_new:15005231").status_code == 404


def test_standard_document_is_served_with_the_same_contract(client_with_new_document_types):
    """표준데이터 오픈API 탭도 같은 api_spec이라 상세 계약이 같다."""
    body = client_with_new_document_types.get("/services/standard:15017322").json()

    assert body["service_id"] == "standard:15017322"
    assert body["api_type"] == "standard"
    assert body["name"] == "전국 특화거리 표준데이터"
    assert body["counts"]["endpoints"] == 1
    endpoint = body["endpoints"][0]
    # 화면이 호출 방식을 밝히지 않으므로 방식은 unverified로 남는다.
    assert endpoint["method"] == "UNVERIFIED"
    assert endpoint["url"] == "https://api.data.go.kr/openapi/tn_pubr_public_area_spcliz_stret_api"
    assert endpoint["path"] == "/openapi/tn_pubr_public_area_spcliz_stret_api"
    assert [f["name"] for f in body["request_fields"]] == ["serviceKey", "pageNo"]
    assert [f["name"] for f in body["response_fields"]] == ["spclizStretNm", "rdnmadr"]


def test_file_data_document_endpoints_are_download_urls(client_with_new_document_types):
    """파일데이터는 파일 하나가 연산 하나다. 경로가 없으므로 내려받기 URL이 호출 주소다."""
    body = client_with_new_document_types.get("/services/fileData_csv:15000593").json()

    assert body["service_id"] == "fileData_csv:15000593"
    assert body["api_type"] == "fileData_csv"
    assert body["counts"]["endpoints"] == 2
    assert {endpoint["method"] for endpoint in body["endpoints"]} == {"GET"}
    assert [endpoint["url"] for endpoint in body["endpoints"]] == [
        "https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_0001&fileDetailSn=1",
        "https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_0002&fileDetailSn=1",
    ]
    # 경로가 비어도 파일마다 다른 연산으로 남아야 한다.
    assert body["endpoints"][0]["endpoint_id"] != body["endpoints"][1]["endpoint_id"]
    assert body["request_fields"] == []
    # 영문 항목명이 없는 표가 대부분이라 출력값 이름은 한글 항목명이다.
    assert [f["name"] for f in body["response_fields"][:2]] == ["연번", "명칭"]
    assert body["response_fields"][0]["field_id"].startswith("GET https://www.data.go.kr/")


def test_file_data_api_document_is_served_with_the_same_contract(client_with_new_document_types):
    """오픈API로 자동변환된 파일데이터(fileData_api)도 파일로만 받는 것과 같은 상세 계약이다."""
    body = client_with_new_document_types.get("/services/fileData_api:15076347").json()

    for field in REQUIRED_DETAIL_FIELDS:
        assert field in body, f"missing field: {field}"
    assert body["service_id"] == "fileData_api:15076347"
    assert body["api_type"] == "fileData_api"
    assert body["name"] == "서울특별시 공영주차장 현황"
    assert [endpoint["url"] for endpoint in body["endpoints"]] == [
        "https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_0101&fileDetailSn=1",
    ]
    assert body["endpoints"][0]["method"] == "GET"
    assert [f["name"] for f in body["response_fields"]] == ["주차장명", "주차면수"]
    assert body["file_profiles"] == []


def test_document_without_api_spec_keeps_the_metadata_contract(client_with_new_document_types):
    """오픈API가 없는 표준데이터(api_spec null)도 메타데이터는 그대로 돌려준다."""
    body = client_with_new_document_types.get("/services/standard:15012892").json()

    for field in REQUIRED_DETAIL_FIELDS:
        assert field in body, f"missing field: {field}"
    assert body["name"] == "전국 도시공원 표준데이터"
    assert body["keywords"] == ["도시공원", "어린이공원"]
    assert body["endpoints"] == []
    assert body["request_fields"] == []
    assert body["response_fields"] == []


def test_pure_api_id_resolves_into_the_new_source_folders(client_with_new_document_types):
    client = client_with_new_document_types
    assert client.get("/services/15017322").json()["service_id"] == "standard:15017322"
    assert client.get("/services/15000593").json()["service_id"] == "fileData_csv:15000593"
    assert client.get("/services/15076347").json()["service_id"] == "fileData_api:15076347"
    # 번호가 같아도 다른 유형으로는 찾지 않는다. 두 파일데이터 폴더 사이도 마찬가지다.
    assert client.get("/services/openapi_new:15000593").status_code == 404
    assert client.get("/services/fileData_api:15000593").status_code == 404
    assert client.get("/services/fileData_csv:15076347").status_code == 404


def test_detail_exposes_screen_freshness_and_file_info(client_with_new_document_types, apidata_root_with_new_document_types):
    """화면의 등록일·업데이트 주기·차기 등록 예정일·목록 URL과 파일의 확장자·전체 행을 그대로 낸다(B30)."""
    import json

    path = apidata_root_with_new_document_types / "fileData_csv" / "15000593.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["info"].update({
        "등록일": "2026-01-01", "업데이트 주기": "연간", "차기 등록 예정일": "2027-01-01",
        "목록 URL": "https://www.data.go.kr/data/15000593/fileData.do", "확장자": "csv", "전체 행": "299,727",
        "제공형태": "기관자체에서 다운로드(제공데이터URL기재)", "URL": "http://agency.example.test/files?id=7",
    })
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    body = client_with_new_document_types.get("/services/fileData_csv:15000593").json()

    assert body["registered_at"] == "2026-01-01"
    assert body["update_cycle"] == "연간"
    assert body["next_registration_date"] == "2027-01-01"
    assert body["info_url"] == "https://www.data.go.kr/data/15000593/fileData.do"
    assert body["file_info"] == {"extension": "CSV", "total_rows": 299727, "delivery": "agency", "agency_url": "http://agency.example.test/files?id=7"}
    # 파일 칸이 없는 문서(오픈API)는 비어 있다.
    assert client_with_new_document_types.get("/services/standard:15017322").json()["file_info"] == {}


def test_file_delivery_does_not_expose_non_http_or_credential_urls():
    from backend.catalog.detail_service import _file_info
    for url in ["javascript:alert(1)", "http://user:password@agency.example.test/file", "http://[invalid"]:
        assert _file_info({"제공형태": "기관자체에서 다운로드", "URL": url}) == {"delivery": "agency"}
    assert _file_info({"제공형태": "공공데이터포털에서 다운로드", "URL": "https://agency.example.test"}) == {"delivery": "portal"}



def test_coverage_detail_and_search_card(client_with_new_document_types):
    client = client_with_new_document_types
    detail = client.get("/services/fileData_api:15076347").json()
    assert detail["coverage"]["region"]["provider_region"] == {"code": "11000", "name": "서울특별시"}
    cards = client.post("/search", json={"query": "주차장", "use_vector": False}).json()["results"]
    assert cards and all(isinstance(card["coverage_summary"], str) for card in cards)
