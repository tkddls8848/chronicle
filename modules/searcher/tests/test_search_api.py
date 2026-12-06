import pytest


@pytest.mark.parametrize("failure", [False, True], ids=["counts", "error"])
def test_concurrent_search_diagnostics_are_request_local(app_client, monkeypatch, failure):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from types import SimpleNamespace
    from backend import main
    from backend.search.faiss_retriever import FAISSRetriever

    retriever = FAISSRetriever(eager=False)
    retriever._index_compatible = True
    retriever._embedder = SimpleNamespace(encode=lambda texts: texts)
    def vector_search(texts, k):
        if failure and texts[0] == "amber":
            raise ValueError("amber failed")
        count = 1 if texts[0] == "quartz" else 2
        return [[0.9] * count], [list(range(count))]
    retriever._index = SimpleNamespace(ntotal=2, search=vector_search)
    retriever._metadata = SimpleNamespace(chunk_batch=lambda ids: {
        int(i): dict(_fake_search_results()[0], api_id=str(15000001 + int(i))) for i in ids})
    monkeypatch.setattr(main, "retriever", retriever)
    monkeypatch.setattr(main.lexical_retriever, "search", lambda *args: [])
    monkeypatch.setattr(main.lexical_retriever, "guidance_candidates", lambda *args: [])
    monkeypatch.setattr(main.detail_provider, "has_detail", lambda *args: True)
    queries = ["quartz", "amber"]
    def request(query):
        response = app_client.post("/search", json={"query": query})
        assert response.status_code == 200
        return response.json()
    expected = [request(query) for query in queries]
    barrier = Barrier(2)
    rank = main.rank_candidates
    def overlapping_rank(**kwargs):
        result = rank(**kwargs)
        # Both searches finish before either response reads retriever diagnostics.
        barrier.wait(timeout=10)
        return result
    monkeypatch.setattr(main, "rank_candidates", overlapping_rank)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(request, queries)) == expected
    assert retriever.last_error() == ""
    assert retriever.search_diagnostics() == {}


def _fake_search_results():
    return [
        {
            "api_id": "15000001",
            "source": "openapi_new",
            "title": "한국환경공단_에어코리아_대기오염정보",
            "provider": "한국환경공단",
            "category": "환경기상",
            "description": "시도별 실시간 대기오염 측정정보",
            "url": "https://www.data.go.kr/data/15000001/openapi.do",
            "source_path": "/somewhere/apidata/15000001_20260101120000.json",
            "score": 0.87,
        }
    ]


def test_search_returns_canonical_service_id(app_client, monkeypatch):
    from backend import main

    monkeypatch.setattr(main.retriever, "search", lambda query, top_k: _fake_search_results())
    response = app_client.post("/search", json={"query": "미세먼지 조회"})
    assert response.status_code == 200
    body = response.json()
    assert body["query"] == "미세먼지 조회"
    result = body["results"][0]
    assert result["service_id"] == "openapi_new:15000001"
    assert result["api_type"] == "openapi_new"
    assert result["name"]
    assert "score" in result


@pytest.mark.parametrize("description,expected", [
    ("배경 안내. " * 40 + "거래횟수 50회 미만이며 간이과세자는 제외한다.", 1),
    ("거래횟수 50회 미만이며 간이과세자는 제외한다. " + "배경 안내. " * 40, 0),
    ("배경 안내. " * 40, 0),
    ("배경 안내. " * 40 + "거래횟수 " + "중간 설명. " * 50 + "간이과세자", 2),
    ("간이과세자 " + "배경 안내. " * 40 + "거래횟수", 1),
], ids=["late-match", "prefix-match", "no-match", "two-passages", "new-term-after-prefix"])
def test_search_description_snippets_match_detail_offsets(app_client, monkeypatch, tmp_path, description, expected):
    import json
    from backend import main
    from backend.core import config
    root = tmp_path / "apidata"
    directory = root / "openapi_new"
    directory.mkdir(parents=True)
    # 색인 설명이 낡아도 현재 상세와 같은 설명 좌표를 써야 한다.
    (directory / "15000001.json").write_text(json.dumps({"api_id": "15000001",
        "info": {"설명": description.replace("배경 안내.", "<p>배경  안내.</p>\n")}}), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", root)
    main.detail_provider.reload()
    monkeypatch.setattr(main.retriever, "search", lambda *args: _fake_search_results())
    monkeypatch.setattr(main.lexical_retriever, "search", lambda *args: [])
    result = app_client.post("/search", json={"query": "거래횟수 간이과세자"}).json()["results"][0]
    detail = app_client.get("/services/" + result["service_id"]).json()
    snippets = result.get("description_snippets", [])
    assert len(snippets) == expected
    if not expected:
        assert "description_snippets" not in result
    for item in snippets:
        assert 0 < len(item["text"]) <= 160
        assert item["offset"] >= 80
        assert item["text"] == detail["description"][item["offset"]:item["offset"] + len(item["text"])]
    if expected:
        assert any(word in item["text"] for word in ("거래횟수", "간이과세자") for item in snippets)
    if expected == 2:
        assert any("간이과세자" in item["text"] for item in snippets)


@pytest.mark.parametrize("agency_url", ["https://PRIVATE_URL.test", "https://user:password@example.test", "file:///private"])
@pytest.mark.parametrize("source,delivery,expected", [
    ("fileData_csv", "기관자체에서 다운로드(제공데이터URL기재)", {"extension": "CSV", "delivery": "agency", "agency_url": "https://PRIVATE_URL.test"}),
    ("fileData_csv", "공공데이터포털에서 다운로드", {"extension": "CSV"}),
    ("fileData_csv", "기타", {"extension": "CSV"}),
    ("fileData_api", "기관자체에서 다운로드", {}),
    ("openapi_new", "기관자체에서 다운로드", {}),
])
def test_search_file_hint_is_narrow_and_does_not_change_ranking(app_client, monkeypatch, tmp_path, source, delivery, expected, agency_url):
    import json
    from backend import main
    from backend.core import config
    root = tmp_path / "apidata"
    directory = root / source
    directory.mkdir(parents=True)
    (directory / "15000001.json").write_text(json.dumps({"api_id": "15000001", "api_type": source,
        "info": {"확장자": "csv", "제공형태": delivery, "URL": agency_url, "전체 행": "9"}}), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", root)
    main.detail_provider.reload()
    meta = {**_fake_search_results()[0], "source": source}
    monkeypatch.setattr(main.retriever, "search", lambda *args: [meta])
    monkeypatch.setattr(main.lexical_retriever, "search", lambda *args: [])
    result = app_client.post("/search", json={"query": "자료"}).json()["results"][0]
    assert result["service_id"] == source + ":15000001" and result["score"] == meta["score"]
    if agency_url != "https://PRIVATE_URL.test":
        expected = {k: v for k, v in expected.items() if k != "agency_url"}
    assert result.get("file_info", {}) == expected
    if not expected: assert "file_info" not in result


def test_search_result_id_works_for_detail(app_client, monkeypatch):
    """계약 핵심: /search가 준 service_id를 /services/{id}에 그대로 넣으면 성공."""
    from backend import main

    records = [dict(row, questions="indexonlyquartz") for row in _fake_search_results()]
    monkeypatch.setattr(main.retriever, "search", lambda query, top_k: records)
    monkeypatch.setattr(main.lexical_retriever, "search", lambda *args: [])
    search_body = app_client.post("/search", json={"query": "미세먼지 조회"}).json()
    service_id = search_body["results"][0]["service_id"]

    detail = app_client.get(f"/services/{service_id}")
    assert detail.status_code == 200
    assert detail.json()["service_id"] == service_id
    for body in (search_body["results"][0], detail.json()):
        assert "questions" not in body
        assert "indexonlyquartz" not in str(body)


def test_search_filters_candidates_without_detail(app_client, monkeypatch):
    """검색 결과로 반환된 모든 ID는 즉시 상세 조회가 가능해야 한다."""
    from backend import main

    stale = dict(_fake_search_results()[0], api_id="15112307")
    valid = _fake_search_results()[0]
    monkeypatch.setattr(main.retriever, "search", lambda query, top_k: [stale, valid])
    monkeypatch.setattr(main.lexical_retriever, "search", lambda query, top_k: [])

    body = app_client.post("/search", json={"query": "미세먼지 조회"}).json()
    assert [row["service_id"] for row in body["results"]] == ["openapi_new:15000001"]
    assert body["diagnostics"]["unavailable_candidates"] == ["openapi_new:15112307"]


def test_search_source_path_is_not_absolute(app_client, monkeypatch):
    from backend import main

    monkeypatch.setattr(main.retriever, "search", lambda query, top_k: _fake_search_results())
    body = app_client.post("/search", json={"query": "미세먼지 조회"}).json()
    refined_path = body["results"][0]["source"]["refined_path"]
    assert refined_path
    assert not refined_path.startswith("/")


def test_search_query_too_short_is_rejected(app_client):
    assert app_client.post("/search", json={"query": "a"}).status_code == 422
    assert app_client.post("/search", json={"query": " a "}).status_code == 400


def test_search_top_k_bounds(app_client):
    assert app_client.post("/search", json={"query": "버스", "top_k": 0}).status_code == 422
    assert app_client.post("/search", json={"query": "버스", "top_k": 21}).status_code == 422


def test_search_without_index_falls_back_to_lexical(app_client):
    """벡터 인덱스·모델이 없어도 렉시컬 BM25 채널로 검색이 동작한다."""
    response = app_client.post("/search", json={"query": "미세먼지"})
    assert response.status_code == 200
    body = response.json()
    diag = body["diagnostics"]
    assert diag["vector_candidates"] == 0
    assert diag["vector_error"]
    assert diag["fusion"] == "lexical"
    assert diag["lexical_source"] == "apidata_scan"
    assert body["results"], "lexical fallback이 결과를 반환해야 한다"
    top = body["results"][0]
    assert top["service_id"] == "openapi_new:15000001"
    assert "lexical BM25 (cjk bigram)" in top["match_reasons"]


def test_search_lexical_ranks_relevant_doc_first(app_client):
    body = app_client.post("/search", json={"query": "버스 도착"}).json()
    assert body["results"][0]["service_id"] == "openapi_new:15000002"


def test_search_no_match_returns_empty(app_client):
    body = app_client.post("/search", json={"query": "zzqqxx"}).json()
    assert body["results"] == []
    assert body["data_ready"] is True
    assert body["diagnostics"]["fusion"] == "none"


def test_search_reports_data_not_ready_when_sources_are_missing(
    app_client, monkeypatch, tmp_path
):
    from backend import main
    from backend.core import config

    monkeypatch.setattr(config, "APIDATA_ROOT", tmp_path / "missing_apidata")
    main.detail_provider.reload()
    main.lexical_retriever.reload()
    main.catalog_listing.reload()

    response = app_client.post("/search", json={"query": "미세먼지"})

    assert response.status_code == 200
    assert response.json()["results"] == []
    assert response.json()["data_ready"] is False


def test_search_rrf_fuses_vector_and_lexical(app_client, monkeypatch):
    """두 채널 모두 결과가 있으면 RRF로 융합하고 채널 근거를 표시한다."""
    from backend import main

    monkeypatch.setattr(main.retriever, "search", lambda query, top_k: _fake_search_results())
    body = app_client.post("/search", json={"query": "미세먼지 조회"}).json()
    diag = body["diagnostics"]
    assert diag["fusion"] == "rrf"
    assert diag["vector_candidates"] == 1
    assert diag["lexical_candidates"] >= 1
    top = body["results"][0]
    # 15000001은 두 채널 모두 1위 → 융합 1위, 두 근거 표시
    assert top["service_id"] == "openapi_new:15000001"
    assert set(top["match_reasons"]) == {
        "vector similarity (ko-sroberta-multitask)",
        "lexical BM25 (cjk bigram)",
    }


def test_search_ranking_contract_with_conflicting_channels_coverage_and_stale_detail(
    app_client, monkeypatch
):
    """채널 불일치·커버리지 prior·상세 필터를 거친 최종 순서를 고정한다."""
    from backend import main

    regional = dict(
        _fake_search_results()[0],
        api_id="15000002",
        title="광주 병원 정보",
        provider="광주교통공사",
    )
    nationwide = dict(
        _fake_search_results()[0],
        api_id="15000001",
        title="전국 병원 정보",
        provider="건강보험심사평가원",
    )
    stale = dict(
        _fake_search_results()[0],
        api_id="15999999",
        title="상세 없는 병원 정보",
        provider="국립의료데이터원",
    )

    monkeypatch.setattr(
        main.retriever,
        "search",
        lambda query, top_k: [regional, nationwide, stale],
    )
    monkeypatch.setattr(main.retriever, "search_diagnostics", lambda: {})
    monkeypatch.setattr(
        main.lexical_retriever,
        "search",
        lambda query, top_k: [stale, regional, nationwide],
    )

    body = app_client.post(
        "/search",
        json={"query": "전국 병원 위치", "top_k": 2},
    ).json()

    assert [row["service_id"] for row in body["results"]] == [
        "openapi_new:15000001",
        "openapi_new:15000002",
    ]
    assert [row["score"] for row in body["results"]] == [0.035976, 0.032496]
    assert body["diagnostics"] == {
        "vector_enabled": True,
        "vector_candidates": 3,
        "vector_error": "",
        "vector_search": {},
        "vector_rrf_weight": 0.9,
        "lexical_rrf_weight": 1.1,
        "coverage_prior_bonus": 0.004,
        "lexical_candidates": 3,
        "lexical_source": "apidata_scan",
        "fusion": "rrf",
        "unavailable_candidates": ["openapi_new:15999999"],
    }


def test_search_scope_check_describes_returned_candidates_and_never_changes_ranking(app_client, monkeypatch):
    """범위 사실은 돌려준 후보에 대한 것이고, 계산이 실패해도 순위·점수·진단은 그대로다."""
    from backend import main
    from backend.catalog.document_coverage import document_coverage

    def candidate(api_id, region, time):
        coverage = document_coverage({"info": {"공간범위": region, "시간범위": time}}, "openapi_new")
        return dict(_fake_search_results()[0], api_id=api_id, title="병원 정보 " + api_id, coverage=coverage)

    rows = [candidate("15000001", "대한민국 부산광역시", "2019년"), candidate("15000002", "전국", "2023년"),
            candidate("15000003", "", "")]
    monkeypatch.setattr(main.retriever, "search", lambda query, top_k: rows)
    monkeypatch.setattr(main.retriever, "search_diagnostics", lambda: {})
    monkeypatch.setattr(main.lexical_retriever, "search", lambda query, top_k: list(reversed(rows)))
    request = {"query": "서울 2023년 병원 정보", "top_k": 3}

    body = app_client.post("/search", json=request).json()
    check = body.pop("scope_check")
    assert (check["universe"], check["inventory_complete"]) == ("retrieved_candidates", False)
    assert check["requested_scope"]["region"]["name"] == "서울특별시"
    assert check["requested_scope"]["period"]["start"] == "2023-01-01"
    assert check["documents"] == {"checked": len(body["results"]), "compatible": 1, "disjoint": 1, "unknown": 1}

    # 구조화 기간 인자는 질의 문자열의 연도보다 앞서 범위 사실에 쓰이고, 없으면 질의 해석 그대로다.
    given = app_client.post("/search", json={**request, "time_range": "2019"}).json()["scope_check"]
    assert given["requested_scope"]["period"]["start"] == "2019-01-01" and given["documents"]["disjoint"] == 2
    assert app_client.post("/search", json={**request, "time_range": "작년"}).status_code == 422

    def failing(*args, **kwargs):
        raise RuntimeError("scope failed")
    monkeypatch.setattr(main, "scope_check", failing)
    failed = app_client.post("/search", json=request).json()
    assert failed.pop("scope_check")["state"] == "unavailable"
    assert failed == body


def _inventory_index(path, scopes):
    from backend.catalog.coverage_map import region_scope, write_map
    from backend.catalog.document_coverage import coverage_parts
    from backend.core.metadata_store import write_metadata
    rows = [{"api_id": api_id, "source": "fileData_csv", "source_checksum": "c" + api_id, "title": "문서 " + api_id,
             "region_scope": region_scope(coverage_parts({"info": info, "file_profiles": {}}, "fileData_csv")[1])}
            for api_id, info in scopes.items()]
    write_metadata(path, rows, derived=lambda conn: write_map(conn, rows))


def test_search_attaches_the_closed_region_list_and_never_changes_results(app_client, monkeypatch):
    """질의 지역이 정해지면 검색 순위와 무관한 닫힌 목록이 붙고, 나머지 응답(순위·점수·scope_check)은 그대로다."""
    from backend import main
    from backend.core import config

    rows = [dict(_fake_search_results()[0], api_id="15000001", title="병원 정보 1")]
    monkeypatch.setattr(main.retriever, "search", lambda query, top_k: rows)
    monkeypatch.setattr(main.retriever, "search_diagnostics", lambda: {})
    monkeypatch.setattr(main.lexical_retriever, "search", lambda query, top_k: rows)
    request = {"query": "경기 수원시 병원 정보", "top_k": 3}
    before = app_client.post("/search", json=request).json()
    assert "region_inventory" not in before        # 지도가 없으면 내지 않는다

    _inventory_index(config.STORAGE_META_PATH, {f"s{i}": {"공간범위": "경기도 수원시"} for i in range(5)}
                     | {"j": {"제공기관": "경기도 수원시"}, "far": {"공간범위": "부산광역시"}})
    body = app_client.post("/search", json=request).json()
    inventory = body.pop("region_inventory")
    assert body == before
    assert inventory["region"]["name"] == "경기도 수원시" and inventory["map"]["complete"] is True
    assert (inventory["counts"]["confirmed"], inventory["counts"]["jurisdiction"], inventory["counts"]["other_regions"]) == (5, 1, 1)

    # 쪽 나눔: 같은 요청은 같은 쪽을 주고 next_offset으로 이어 받으면 닫힌 목록을 빠짐없이 얻는다. 순서는 질의 관련도다
    table = {"s3": {"score": 5.0, "coverage": 0.9}, "s1": {"score": 2.0, "coverage": 0.3}}
    monkeypatch.setattr(main.lexical_retriever, "relevance", lambda query, api_ids: {"reference": 0.5, "documents": {
        api_id: table.get(api_id, {"score": 0.0, "coverage": 0.0}) for api_id in api_ids}})
    seen, offset = [], 0
    while offset is not None:
        page = app_client.post("/search", json={**request, "region_inventory_offset": offset, "region_inventory_limit": 4}).json()
        page = page["region_inventory"]
        assert page["order"] == "relevance" and page["bands"] == {"high": 1, "low": 1, "none": 4}
        seen += [row["service_id"] for row in sorted((row for kind in ("confirmed", "jurisdiction") for row in page["documents"][kind]),
                                                     key=lambda row: row["position"])]
        offset = page["next_offset"]
    assert seen == ["fileData_csv:s3", "fileData_csv:s1", "fileData_csv:j", "fileData_csv:s0", "fileData_csv:s2", "fileData_csv:s4"]
    # 관련도를 계산하지 못하면(주제 낱말 없음) 순서만 service_id로 돌아가고 목록은 그대로다
    monkeypatch.setattr(main.lexical_retriever, "relevance", lambda query, api_ids: None)
    plain = app_client.post("/search", json=request).json()["region_inventory"]
    assert plain["order"] == "service_id" and "bands" not in plain and plain["counts"] == inventory["counts"]

    # 문서 유형 거름은 목록도 그 유형 안의 닫힌 집합으로 좁힌다
    assert app_client.post("/search", json={**request, "doc_type": "openapi_new"}).json()["region_inventory"]["counts"]["confirmed"] == 0
    # 모호한 지역(동명 시군구)은 내지 않는다
    assert "region_inventory" not in app_client.post("/search", json={"query": "중구 병원 정보"}).json()
    # 시도만 말하면 문서 목록 없이 수와 하위 시군구별 건수만 준다. 시군구를 함께 말하면 시군구(가장 구체적인 지역)다
    province = app_client.post("/search", json={"query": "경기 병원 정보"}).json()["region_inventory"]
    assert province["region"]["unit"] == "sido" and province["documents_listed"] is False and province["counts"]["confirmed"] == 5
    assert app_client.post("/search", json={"query": "경기 병원 정보", "region_inventory_offset": 0}).json()["region_inventory"]["documents_listed"] is True
    assert app_client.post("/search", json={"query": "경기 수원시 병원 정보"}).json()["region_inventory"]["region"]["unit"] == "sigungu"


def test_search_region_list_is_incomplete_only_when_the_map_is_off_the_index(app_client, monkeypatch):
    import sqlite3
    from backend import main
    from backend.core import config

    monkeypatch.setattr(main.retriever, "search", lambda query, top_k: [])
    _inventory_index(config.STORAGE_META_PATH, {"a": {"공간범위": "경기도 수원시"}, "b": {"공간범위": "경기도 수원시"}})
    request = {"query": "경기 수원시 병원 정보"}
    with sqlite3.connect(config.STORAGE_META_PATH) as conn:
        conn.execute("UPDATE documents SET source_checksum='changed'")
    stale = app_client.post("/search", json=request).json()["region_inventory"]
    assert stale["map"] == {"generation": stale["map"]["generation"], "complete": False, "reasons": ["generation_mismatch"]}
    assert "documents" not in stale and "counts" not in stale

    def failing(*args, **kwargs):
        raise RuntimeError("inventory failed")
    monkeypatch.setattr(main, "region_inventory", failing)
    failed = app_client.post("/search", json=request).json()
    assert failed["region_inventory"]["map"] == {"generation": None, "complete": False, "reasons": ["unavailable"]}


def test_search_use_vector_false_is_lexical_only(app_client, monkeypatch):
    from backend import main

    def _must_not_call(query, top_k):
        raise AssertionError("use_vector=false면 벡터 채널을 호출하지 않는다")

    monkeypatch.setattr(main.retriever, "search", _must_not_call)
    body = app_client.post("/search", json={"query": "미세먼지", "use_vector": False}).json()
    assert body["diagnostics"]["vector_enabled"] is False
    assert body["diagnostics"]["fusion"] == "lexical"
    assert body["results"]


def test_health_reports_diagnostics_without_index(app_client):
    response = app_client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["index_error"]
    diag = body["diagnostics"]
    assert diag["apidata_exists"] is True
    assert diag["index_exists"] is False
    assert diag["metadata_exists"] is False
    assert body["lexical_corpus_total"] == 3
    assert body["lexical_source"] == "apidata_scan"
    # 인덱스가 없으면 빌드 시각을 지어내지 않는다.
    assert body["index_built_at"] == ""


def test_health_does_not_report_build_time_without_manifest(app_client):
    from backend.core import config

    config.FAISS_INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.FAISS_INDEX_PATH.write_bytes(b"stub index")

    assert app_client.get("/health").json()["index_built_at"] == ""


def test_documents_without_api_spec_are_still_searchable_by_metadata(client_with_new_document_types):
    """명세가 없는 문서(api_spec null)도 메타데이터로 검색된다. 엔드포인트만 비어 있다."""
    body = client_with_new_document_types.post(
        "/search", json={"query": "도시공원", "use_vector": False}
    ).json()

    assert body["diagnostics"]["lexical_source"] == "apidata_scan"
    result = next(row for row in body["results"] if row["service_id"] == "standard:15012892")
    assert result["api_type"] == "standard"
    assert result["name"] == "전국 도시공원 표준데이터"


def test_file_data_documents_are_searchable_by_metadata(client_with_new_document_types):
    body = client_with_new_document_types.post(
        "/search", json={"query": "공공자전거 보관소", "use_vector": False}
    ).json()

    assert [row["service_id"] for row in body["results"]][:1] == ["fileData_csv:15000593"]

    body = client_with_new_document_types.post(
        "/search", json={"query": "공영주차장 주차면수", "use_vector": False}
    ).json()

    top = body["results"][0]
    assert (top["service_id"], top["api_type"]) == ("fileData_api:15076347", "fileData_api")


def test_doc_type_filters_candidates_before_the_cut(client_with_new_document_types, monkeypatch):
    """적은 유형도 top_k를 채운다. 다른 유형 후보가 앞자리를 다 채워도 자르기 전에 거른다."""
    from backend import main

    target = main.lexical_retriever.search("공공자전거 보관소")[0]
    others = [dict(target, api_id=str(16000000 + i), source="openapi_new") for i in range(30)]
    monkeypatch.setattr(main.lexical_retriever, "search", lambda query, top_k: [*others, target][:top_k])

    def ids(**body):
        response = client_with_new_document_types.post(
            "/search", json={"query": "공공자전거", "top_k": 1, "use_vector": False, **body},
        )
        return [row["service_id"] for row in response.json()["results"]]

    assert ids(doc_type="fileData_csv") == ["fileData_csv:15000593"]
    assert ids() == []
    assert client_with_new_document_types.post(
        "/search", json={"query": "공공자전거", "doc_type": "csv"},
    ).status_code == 422


# ── 바깥 응답 거름(public_view, 중앙 검색 서비스용 B안) ───────────────────────────────
# 판정은 license.redistributable is True 하나다. 비재배포·모르는 허락 문서는 허용 목록 필드만 내보내고,
# 재배포 문서와 꺼진 상태의 응답은 그대로다. SECRET 문자열은 숨길 칸에만, OPEN은 보여 줄 칸에도 심었다.

def _public_doc(api_id, license, tag):
    info = {"목록명": f"거름시험조회 {api_id}", "제공기관": "거름시험기관", "분류체계": f"{tag}_CATEGORY", "키워드": f"거름시험,{tag}_KEYWORD",
            "설명": f"거름시험조회 설명 {tag}_DESCRIPTION", "목록 URL": f"https://www.data.go.kr/data/{api_id}/openapi.do"}
    if license is not None:
        info["license"] = {"known": True, "redistributable": license, "raw": "허락 원문"}
    return {"api_id": api_id, "api_type": "openapi_new", "crawled_url": f"https://www.data.go.kr/data/{api_id}/openapi.do", "info": info,
            "api_spec": {"spec_version": 1, "operations": [{
                "operation_id": f"op{api_id}", "method": "GET", "url": f"https://apis.data.go.kr/test/{api_id}/get",
                "summary": f"{tag}_SUMMARY",
                "request_params": [{"name": "stationName", "type": "string", "required": True,
                                    "description": f"{tag}_PARAM_DESC", "example": f"{tag}_EXAMPLE", "default": ""}],
                "response_fields": [{"name": "value", "path": "value", "type": "string", "description": f"{tag}_FIELD_DESC"}]}]}}


@pytest.fixture
def public_client(app_client, tmp_path, monkeypatch):
    import json as _json
    from backend import main
    from backend.core import config
    root = tmp_path / "public_docs"
    (root / "openapi_new").mkdir(parents=True)
    for api_id, license, tag in (("15100001", True, "OPEN"), ("15100002", False, "SECRETNO"), ("15100003", None, "SECRETUNKNOWN"),
                                 ("15100004", True, "OPENTWO")):
        (root / "openapi_new" / f"{api_id}.json").write_text(_json.dumps(_public_doc(api_id, license, tag), ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", root)
    for part in (main.detail_provider, main.lexical_retriever, main.catalog_listing):
        part.reload()
    return app_client


def _public_responses(client):
    ids = "15100001,15100002,15100003,15100004"
    return {"search": client.post("/search", json={"query": "거름시험조회", "top_k": 4, "use_vector": False}).json(),
            "open": client.get("/services/openapi_new:15100001").json(),
            "hidden": client.get("/services/openapi_new:15100002").json(),
            "unknown": client.get("/services/openapi_new:15100003").json(),
            "relations": client.get("/relations", params={"ids": ids}).json(),
            "catalog": client.get("/catalog").json()}


def test_public_view_off_is_the_same_and_on_hides_only_non_redistributable_text(public_client, monkeypatch):
    import json as _json
    from backend.core import config
    off = _public_responses(public_client)
    assert "SECRETNO_DESCRIPTION" in _json.dumps(off, ensure_ascii=False)       # 꺼져 있으면 지금과 같다
    monkeypatch.setattr(config, "PUBLIC_VIEW", True)
    on = _public_responses(public_client)

    # sentinel: 숨길 문자열은 어느 경로 응답에도 없고, 호출 명세와 이름·허락은 남는다
    dump = _json.dumps(on, ensure_ascii=False)
    assert "SECRET" not in dump
    assert "OPEN_DESCRIPTION" in dump and "OPEN_CATEGORY" in dump
    # 재배포 문서는 그대로
    assert on["open"] == off["open"]
    open_cards = {row["service_id"]: row for row in on["search"]["results"] if "restricted" not in row}
    assert open_cards == {row["service_id"]: row for row in off["search"]["results"] if row["service_id"] in open_cards} and open_cards

    # 검색 카드: 순위·점수는 같고 비재배포 카드는 허용 목록 키만(모르는 허락도 숨김)
    assert [r["service_id"] for r in on["search"]["results"]] == [r["service_id"] for r in off["search"]["results"]]
    assert [r["score"] for r in on["search"]["results"]] == [r["score"] for r in off["search"]["results"]]
    hidden_cards = [r for r in on["search"]["results"] if r.get("restricted")]
    assert {r["service_id"] for r in hidden_cards} == {"openapi_new:15100002", "openapi_new:15100003"}
    for row in hidden_cards:
        assert set(row) <= {"service_id", "api_type", "name", "provider_agency_name", "score", "license", "file_info", "source",
                            "restricted", "restricted_note"}
        assert set(row.get("source", {})) <= {"url"}
    assert {r["service_id"]: r["license"]["redistributable"] for r in hidden_cards} == {"openapi_new:15100002": False, "openapi_new:15100003": False}

    # 상세: 설명은 숨기고 호출 명세(주소·연산·인자 이름·필수·출력 필드)와 허락·포털 주소는 남긴다
    for key, tag in (("hidden", "SECRETNO"), ("unknown", "SECRETUNKNOWN")):
        shown, full = on[key], off[key]
        assert shown["restricted"] is True and shown["restricted_note"] and "description" not in shown
        assert shown["name"] == full["name"] and shown["license"] == full["license"] and shown["info_url"] == full["info_url"]
        endpoint = shown["endpoints"][0]
        assert (endpoint["url"], endpoint["operation_id"], endpoint["method"]) == tuple(full["endpoints"][0][k] for k in ("url", "operation_id", "method"))
        assert "summary" not in endpoint
        assert [(f["name"], f["required"], f["type"]) for f in shown["request_fields"]] == [("stationName", True, "string")]
        assert [f["name"] for f in shown["response_fields"]] == ["value"]
        assert not {"description", "example"} & {k for f in (*shown["request_fields"], *shown["response_fields"]) for k in f}
        assert not {"category", "keywords", "file_profiles"} & set(shown)
        assert shown["freshness"] == full["freshness"] and "observed_values" not in shown["coverage"]["region"]
    assert on["unknown"]["license"]["redistributable"] is False

    # 관계: 양끝이 재배포인 엣지만, 숨긴 id는 restricted 배열에
    assert off["relations"]["relations"]
    assert all({e["source"], e["target"]} <= {"openapi_new:15100001", "openapi_new:15100004"} for e in on["relations"]["relations"])
    assert on["relations"]["relations"] and on["relations"]["restricted"] == ["openapi_new:15100002", "openapi_new:15100003"]
    # 목록: 키워드·분류는 비재배포 행에서만 뺀다
    rows = {row["service_id"]: row for row in on["catalog"]["docs"]}
    assert rows["openapi_new:15100001"]["keywords"] and "keywords" not in rows["openapi_new:15100002"] and rows["openapi_new:15100002"]["restricted"]
    assert on["catalog"]["total"] == off["catalog"]["total"]


def test_public_view_region_inventory_keeps_counts_and_bands_and_filters_only_document_rows(app_client, monkeypatch):
    from backend import main
    from backend.core import config
    monkeypatch.setattr(main.retriever, "search", lambda query, top_k: [])
    _inventory_index(config.STORAGE_META_PATH, {"a": {"공간범위": "경기도 수원시"}, "b": {"공간범위": "경기도 수원시"}})
    request = {"query": "경기 수원시 병원 정보"}
    off = app_client.post("/search", json=request).json()["region_inventory"]
    monkeypatch.setattr(config, "PUBLIC_VIEW", True)
    monkeypatch.setattr(main.catalog_listing, "redistributable_ids", lambda: frozenset({"fileData_csv:b"}))
    on = app_client.post("/search", json=request).json()["region_inventory"]
    assert {key: on[key] for key in on if key != "documents"} == {key: off[key] for key in off if key != "documents"}
    rows = {row["service_id"]: row for row in on["documents"]["confirmed"]}
    assert rows["fileData_csv:b"] == next(r for r in off["documents"]["confirmed"] if r["service_id"] == "fileData_csv:b")
    assert set(rows["fileData_csv:a"]) <= {"service_id", "doc_type", "name", "position", "relevance_band", "restricted", "restricted_note"}
    assert rows["fileData_csv:a"]["restricted"] is True and rows["fileData_csv:a"]["name"] == "문서 a"


def test_public_view_detail_drops_only_sampled_values_from_coverage():
    from backend import public_view
    detail = {"service_id": "x:1", "license": {"redistributable": False}, "freshness": {"status": "fresh"},
              "coverage": {"region": {"level": "sigungu", "declared": "경기", "observed_values": ["SECRET_SAMPLE"]}, "time": {"granularity": "day"}}}
    shown = public_view.detail(detail)
    assert shown["coverage"] == {"region": {"level": "sigungu", "declared": "경기"}, "time": {"granularity": "day"}}
    assert shown["freshness"] == {"status": "fresh"} and "SECRET_SAMPLE" not in str(shown)
