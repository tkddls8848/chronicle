"""상세 응답의 의미 표시와 /search 거르기."""


def test_detail_marks_parameters_fields_and_operations(app_client):
    body = app_client.get("/services/openapi_new:15000001").json()

    params = {row["name"]: row for row in body["request_fields"]}
    assert params["serviceKey"]["semantic"]["kind"] == "key"
    assert params["sidoName"]["semantic"] == {"kind": "region", "code_system": "name", "level": "sido", "evidence": "name"}
    assert params["numOfRows"]["semantic"]["kind"] == "paging"
    assert params["sidoName"]["example"] == ""
    # 호출 주소가 없는 연산은 부를 방식을 판단하지 않는다.
    assert body["endpoints"][0]["semantics"] == {
        "region_params": [{"param": "sidoName", "code_system": "name", "required": True}]}


def _meta(api_id, **facets):
    return {
        "api_id": api_id, "source": "openapi_new", "title": f"문서 {api_id}", "provider": "기관",
        "category": "", "description": "", "url": "", "source_path": "", "score": 0.5, **facets,
    }


def test_search_filters_by_facets_and_reports_them(app_client, monkeypatch):
    from backend import main

    rows = [
        _meta("15000001", callable=["portal_key"], region_codes=["name"], periods=[], sweepable=False),
        _meta("15000002", callable=[], region_codes=[], periods=["YM"], sweepable=True),
    ]
    monkeypatch.setattr(main.retriever, "search", lambda query, top_k: rows)
    monkeypatch.setattr(main.lexical_retriever, "search", lambda query, top_k: [])

    body = app_client.post("/search", json={"query": "대기오염", "callable": "portal_key"}).json()
    assert [row["service_id"] for row in body["results"]] == ["openapi_new:15000001"]
    assert body["results"][0]["facets"]["callable"] == ["portal_key"]

    body = app_client.post("/search", json={"query": "대기오염", "period": "YM"}).json()
    assert [row["service_id"] for row in body["results"]] == ["openapi_new:15000002"]

    assert app_client.post("/search", json={"query": "대기오염", "period": "Q"}).status_code == 422


def test_search_filters_by_indexed_bjdong5(app_client, monkeypatch, fixture_apidata_dir):
    import copy
    import json
    from pathlib import Path

    from backend import main
    from backend.indexing.index_builder import _extract_metadata

    cases = json.loads((Path(__file__).parent / "fixtures/civic_semantics.json").read_text(encoding="utf-8"))
    building = {
        "api_id": "15000001", "info": {"목록명": "건축물대장"},
        "api_spec": {"operations": cases["openapi_new:15137093"]},
    }
    sigungu_only = copy.deepcopy(building)
    sigungu_only["api_id"] = "15000002"
    op = sigungu_only["api_spec"]["operations"][0]
    op["request_params"] = [p for p in op["request_params"] if p["name"] != "bjdongCd"]
    rows = [
        {**_extract_metadata(doc, fixture_apidata_dir / "openapi_new" / f"{doc['api_id']}.json"), "score": 0.5}
        for doc in (building, sigungu_only)
    ]
    assert rows[0]["region_codes"] == ["bjdong5", "sigungu5"]
    assert rows[1]["region_codes"] == ["sigungu5"]
    monkeypatch.setattr(main.retriever, "search", lambda query, top_k: rows)
    monkeypatch.setattr(main.lexical_retriever, "search", lambda query, top_k: [])

    response = app_client.post("/search", json={"query": "건축물대장", "region_code": "bjdong5"})
    assert response.status_code == 200
    body = response.json()
    assert [row["service_id"] for row in body["results"]] == ["openapi_new:15000001"]
    assert body["results"][0]["facets"]["region_codes"] == ["bjdong5", "sigungu5"]
