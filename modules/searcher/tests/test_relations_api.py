def _types(payload):
    return {edge["type"] for edge in payload["relations"]}


def test_relations_between_air_and_station(app_client):
    res = app_client.get("/relations", params={"ids": "15000001,15000003"})
    assert res.status_code == 200
    payload = res.json()
    assert payload["ids"] == ["openapi_new:15000001", "openapi_new:15000003"]
    assert payload["missing"] == []
    assert _types(payload) == {"same-agency", "same-domain", "param-overlap", "io-chain"}
    chain = [e for e in payload["relations"] if e["type"] == "io-chain"][0]
    assert chain["source"] == "openapi_new:15000003"
    assert chain["evidence"] == ["응답 sidoName → 요청 sidoName"]
    assert all(e["status"] == "derived" for e in payload["relations"])


def test_relations_reports_missing_ids(app_client):
    res = app_client.get("/relations", params={"ids": "15000001,15999999"})
    assert res.status_code == 200
    payload = res.json()
    assert payload["missing"] == ["15999999"]
    assert payload["relations"] == []


def test_relations_requires_at_least_two_ids(app_client):
    res = app_client.get("/relations", params={"ids": "15000001"})
    assert res.status_code == 400
    assert res.json()["error_code"] == "INVALID_IDS"


def test_relations_rejects_malformed_id(app_client):
    res = app_client.get("/relations", params={"ids": "15000001,bogus prefix:x"})
    assert res.status_code == 400


def test_relations_accepts_the_new_document_types(client_with_new_document_types):
    """관계 계산도 같은 상세 계약을 읽으므로 standard·파일데이터 ID를 그대로 받는다."""
    response = client_with_new_document_types.get(
        "/relations?ids=standard:15017322,fileData_csv:15000593,fileData_api:15076347,15012892"
    )

    assert response.status_code == 200
    body = response.json()
    assert body["ids"] == [
        "standard:15017322", "fileData_csv:15000593", "fileData_api:15076347", "standard:15012892",
    ]
    assert body["missing"] == []
