"""상세 HTTP가 의미 판단 결과를 그대로 전달한다."""


import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.catalog.detail_service import _parse_endpoints, _parse_fields
from backend.catalog.semantics import param_semantic


def test_unknown_additivity_survives_search_http(app_client, monkeypatch, tmp_path):
    from backend import main
    from backend.core import config

    root = tmp_path / "documents"
    folder = root / "openapi_new"
    folder.mkdir(parents=True)
    doc = {"api_id": "15000001", "info": {"목록명": "임의 통계"}, "api_spec": {"operations": [{
        "operation_id": "getSample", "method": "GET", "path": "/sample", "url": "https://example.org/sample",
        "request_params": [], "response_fields": [
            {"name": "sampleDate", "path": "sampleDate", "type": "string", "description": "수치값"},
            {"name": "quantity", "path": "quantity", "description": "사업장별 연간 배출량(단위: kg/년)"},
            {"name": "observed", "path": "observed", "description": "전운량"},
            {"name": "dimension", "path": "dimension", "description": "시설 높이(단위: m)"},
            {"name": "limit", "path": "limit", "description": "허용 하중(단위: ton)"},
            {"name": "cloud", "path": "cloud", "description": "최저운고"},
            {"name": "length", "path": "length", "description": "길이(단위: m)"},
            {"name": "amount", "path": "amount", "description": "운송 총량(단위: ton), 대상 간 합산 가능"},
        ],
    }]}}
    (folder / "15000001.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", root)
    main.detail_provider.reload()
    response = app_client.get("/services/openapi_new:15000001")
    assert response.status_code == 200
    fields = {row["name"]: row["semantic"] for row in response.json()["response_fields"]}
    assert fields["sampleDate"]["kind"] == "numeric"
    assert fields["quantity"]["additive"] is None
    assert fields["observed"]["additive"] is False
    assert fields["dimension"]["additive"] is False
    assert fields["dimension"]["unit"] == "m"
    assert fields["limit"]["additive"] is False
    assert fields["limit"]["unit"] == "ton"
    assert fields["cloud"]["kind"] == "numeric"
    assert fields["cloud"]["additive"] is False
    assert fields["length"]["additive"] is None
    assert fields["amount"]["additive"] is True


def test_matching_example_format_confirms_through_real_provider_index(app_client, monkeypatch, tmp_path):
    from backend import main
    from backend.core import config

    root = tmp_path / "documents"
    folder = root / "openapi_new"
    folder.mkdir(parents=True)
    for api_id, agency, op in [
        ("101", "기관 가", {"operation_id": "readEntry", "request_params": [
            {"name": "arbitraryNo", "description": "인증서 번호", "required": True, "example": "AX-001234"}],
            "response_fields": []}),
        ("202", "기관 나", {"operation_id": "listEntries", "request_params": [], "response_fields": [
            {"name": "arbitraryNo", "description": "인증서 번호", "example": "AX-005678"}]}),
    ]:
        doc = {"api_id": api_id, "info": {"목록명": agency + "_인증서", "제공기관": agency},
               "api_spec": {"operations": [{"url": "https://example.org/entries", "method": "GET", **op}]}}
        (folder / (api_id + ".json")).write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", root)
    main.detail_provider.reload()
    main.detail_provider.prepare()
    response = app_client.get("/services/openapi_new:101")
    assert response.status_code == 200
    rows = response.json()["endpoints"][0]["semantics"]["requires_from_documents"]
    assert len(rows) == 1
    assert not rows[0].get("needs_verification")


def test_load_and_name_value_meaning_survive_search_http(app_client, monkeypatch, tmp_path):
    from backend import main
    from backend.core import config

    folder = tmp_path / "documents" / "openapi_new"
    folder.mkdir(parents=True)
    fields = [
        {"name": "alpha", "description": "적재하중", "type": "string"},
        {"name": "beta", "description": "항목1명"}, {"name": "gamma", "description": "항목1값"},
        {"name": "delta", "description": "처리 건수"},
    ]
    doc = {"api_id": "303", "info": {"목록명": "임의 설비 자료"}, "api_spec": {"operations": [{
        "operation_id": "listItems", "method": "GET", "url": "https://example.org/items",
        "request_params": [], "response_fields": [{"path": "body.items." + f["name"], **f} for f in fields],
    }]}}
    (folder / "303.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", folder.parent)
    main.detail_provider.reload()
    response = app_client.get("/services/openapi_new:303")
    assert response.status_code == 200
    projected = {f["name"]: f.get("semantic") for f in response.json()["response_fields"]}
    assert projected["alpha"]["additive"] is False
    assert projected["gamma"] == {"kind": "coded_value", "keyed_by": "beta", "evidence": "structure"}
    assert projected["delta"].get("additive", True) is True


def test_mixed_unit_meanings_survive_search_http(app_client, monkeypatch, tmp_path):
    from backend import main
    from backend.core import config

    fields = [{"name": "alpha", "description": "중량, TEU 소계, 수량 소계"},
              {"name": "beta", "description": "각 항목의 처리 수량 (톤수, 갯수, TEU)"},
              {"name": "gamma", "description": "처리 수량 (kg, 개, m3)", "path": "other.gamma"},
              {"name": "delta", "description": "처리 수량 (TEU)"}]
    folder = tmp_path / "documents" / "openapi_new"
    folder.mkdir(parents=True)
    doc = {"api_id": "405", "info": {"목록명": "임의 수량 자료"}, "api_spec": {"operations": [{
        "operation_id": "listEntries", "url": "https://example.org/entries", "method": "GET",
        "request_params": [], "response_fields": fields}]}}
    (folder / "405.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", folder.parent)
    main.detail_provider.reload()
    response = app_client.get("/services/openapi_new:405")
    assert response.status_code == 200
    semantics = {f["name"]: f.get("semantic") for f in response.json()["response_fields"]}
    assert semantics["beta"] == {"kind": "coded_value", "keyed_by": "alpha", "evidence": "structure"}
    assert semantics["gamma"] == {"kind": "numeric", "evidence": "description", "additive": None,
                                  "measure_role": "quantity", "role_evidence": "description"}
    assert semantics["delta"]["unit"] == "TEU"
    assert semantics["delta"].get("additive", True) is True


def test_parenthesized_measurement_meanings_survive_search_http(app_client, monkeypatch, tmp_path):
    from backend import main
    from backend.core import config

    fields = [
        {"name": "alpha", "type": "string", "description": "측정값(임의입자군)(단위: 임의입자군수/100㎖)"},
        {"name": "beta", "type": "string", "description": "관측값(가상부유체)(단위: 가상부유체수/100㎖)"},
        {"name": "gamma", "type": "string", "description": "관측값(별도반응량)"},
        {"name": "delta", "description": "검사건수(임의입자군)"},
    ]
    folder = tmp_path / "documents" / "openapi_new"
    folder.mkdir(parents=True)
    doc = {"api_id": "406", "info": {"목록명": "임의 관측 자료"}, "api_spec": {"operations": [{
        "operation_id": "listEntries", "url": "https://example.org/entries", "method": "GET",
        "request_params": [], "response_fields": fields}]}}
    (folder / "406.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", folder.parent)
    main.detail_provider.reload()
    response = app_client.get("/services/openapi_new:406")
    assert response.status_code == 200
    semantics = {f["name"]: f.get("semantic") for f in response.json()["response_fields"]}
    for name, unit in (("alpha", "임의입자군수/100㎖"), ("beta", "가상부유체수/100㎖")):
        assert semantics[name] == {
            "kind": "numeric", "evidence": "description", "unit": unit, "additive": False,
            "measure_role": "measure", "role_evidence": "description"}
    assert semantics["gamma"] == {"kind": "numeric", "evidence": "description", "additive": False,
                                  "measure_role": "measure", "role_evidence": "description"}
    assert semantics["delta"].get("additive", True) is True


def _region_pair_operation(description="시군구 코드(current 필수입력)", example="320", reverse=False):
    parents = [
        {"name": "legacy", "description": "미사용항목(삭제예정-시도 코드 대체)", "example": "11"},
        {"name": "current", "description": "시도 코드", "example": "26"},
    ]
    return {"operation_id": "entries", "method": "GET", "url": "https://example.org/entries",
            "request_params": [*(reversed(parents) if reverse else parents),
                               {"name": "district", "description": description, "example": example}]}


def test_explicit_region_pair_survives_search_http(app_client, monkeypatch, tmp_path):
    from backend import main
    from backend.core import config

    source = tmp_path / "documents" / "openapi_new"
    source.mkdir(parents=True)
    document = {"api_id": "15000001", "info": {"목록명": "임의 지역 조회"},
                "api_spec": {"operations": [_region_pair_operation()]}}
    (source / "15000001.json").write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", source.parent)
    main.detail_provider.reload()
    response = app_client.get("/services/openapi_new:15000001")
    assert response.status_code == 200
    endpoint = response.json()["endpoints"][0]
    param = next(p for p in response.json()["request_fields"] if p["name"] == "district")
    assert param["semantic"]["paired_param"] == "current"
    region = next(r for r in endpoint["semantics"]["region_params"] if r["param"] == "district")
    assert region["paired_param"] == "current"


def test_observations_and_period_ranges_survive_search_http(app_client, monkeypatch, tmp_path):
    from backend import main
    from backend.core import config

    fields = [
        {"name": "alpha", "description": "30cm 토양수분"},
        {"name": "beta", "description": "소요량(단위: kWh/㎡·년)"},
        {"name": "gamma", "description": "파향(deg)"},
        {"name": "delta", "description": "경사각"},
        {"name": "epsilon", "description": "지급 금액"},
        {"name": "zeta", "description": "수치값"},
    ]
    op = {"operation_id": "listEntries", "url": "https://example.org/entries", "method": "GET", "request_params": [
        {"name": "alphaPeriodFrom", "description": "기간 시작 연도+월"},
        {"name": "alphaPeriodTo", "description": "기간 끝 연도+월"}], "response_fields": fields}
    folder = tmp_path / "documents" / "openapi_new"
    folder.mkdir(parents=True)
    doc = {"api_id": "404", "info": {"목록명": "임의 관측 자료"}, "api_spec": {"operations": [op]}}
    (folder / "404.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", folder.parent)
    main.detail_provider.reload()
    response = app_client.get("/services/openapi_new:404")
    assert response.status_code == 200
    detail = response.json()
    semantics = {field["name"]: field["semantic"] for field in detail["response_fields"]}
    assert semantics["alpha"] == {"kind": "numeric", "evidence": "description", "additive": False,
                                  "measure_role": "measure", "role_evidence": "description"}
    assert semantics["beta"]["unit"] == "kWh/㎡·년"
    assert semantics["beta"]["additive"] is False
    assert semantics["gamma"]["kind"] == "direction"
    assert semantics["delta"]["additive"] is False
    assert semantics["epsilon"].get("additive", True) is True
    assert semantics["zeta"]["additive"] is None
    endpoint = detail["endpoints"][0]
    assert len(detail["request_fields"]) == 2
    assert all(param["semantic"]["granularity"] == "YM" for param in detail["request_fields"])
    assert endpoint["semantics"]["period_range"] == [{
        "start": "alphaPeriodFrom", "end": "alphaPeriodTo", "granularity": "YM"}]


def test_code_and_period_meanings_survive_search_http(app_client, monkeypatch, tmp_path):
    from backend import main
    from backend.core import config

    operation = {"operation_id": "target", "method": "GET", "url": "https://example.org/target",
                 "request_params": [{"name": "alpha", "description": "업무분류 코드(년도별 코드표 참조)"}],
                 "response_fields": [{"name": "betaValue", "description": "시설기호", "example": "001234"},
                                     {"name": "gammaValue", "description": "수용 인원", "example": "20"}]}
    folder = tmp_path / "documents" / "openapi_new"
    folder.mkdir(parents=True)
    document = {"api_id": "507", "info": {"목록명": "임의 조회 자료"}, "api_spec": {"operations": [operation]}}
    (folder / "507.json").write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", folder.parent)
    main.detail_provider.reload()
    response = app_client.get("/services/openapi_new:507")
    assert response.status_code == 200
    detail = response.json()
    fields = {field["name"]: field.get("semantic") for field in detail["response_fields"]}
    assert fields["betaValue"]["kind"] == "identifier"
    assert fields["gammaValue"]["kind"] == "numeric"
    assert not detail["endpoints"][0].get("semantics", {}).get("sweep")


def _sibling_operation(operation, description="", example=""):
    return {"operation_id": operation, "method": "GET", "url": "https://example.org/" + operation,
            "request_params": [{"name": "alpha", "description": description, "example": example}]}


def test_identifier_and_count_roles_survive_search_http(app_client, monkeypatch, tmp_path):
    from backend import main
    from backend.core import config

    shown = _sibling_operation("shown", "지역명", "대전")
    target = _sibling_operation("target", "자료구분(코드):B014참조")
    target["response_fields"] = [
        {"name": "alphaRhym", "description": "시설 식별 코드", "example": "202610"},
        {"name": "beta", "description": "예상 지역 1개월"},
        {"name": "gamma", "description": "서비스해지수"},
        {"name": "delta", "description": "물가지수"},
    ]
    folder = tmp_path / "documents" / "openapi_new"
    folder.mkdir(parents=True)
    document = {"api_id": "505", "info": {"목록명": "임의 조회 자료"}, "api_spec": {"operations": [shown, target]}}
    (folder / "505.json").write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", folder.parent)
    main.detail_provider.reload()
    response = app_client.get("/services/openapi_new:505")
    assert response.status_code == 200
    detail = response.json()
    fields = {field["name"]: field.get("semantic") for field in detail["response_fields"]}
    assert fields["alphaRhym"]["kind"] == "identifier"
    assert (fields["beta"] or {}).get("kind") != "date"
    assert fields["gamma"].get("additive", True) is True
    assert fields["delta"]["additive"] is False
    endpoint = next(row for row in detail["endpoints"] if row["operation_id"] == "target")
    assert not endpoint.get("semantics", {}).get("region_params")


def test_corrected_output_meanings_survive_search_http(app_client, monkeypatch, tmp_path):
    from backend import main
    from backend.core import config

    fields = [
        {"name": "alpha", "description": "과년도수입_금액", "type": "number"},
        {"name": "beta", "description": "과년도수입_증감률", "type": "number"},
        {"name": "gamma", "description": "연도·대상별 장착 건수", "type": "numeric"},
        {"name": "delta", "description": "성분 함량(cmol+/kg)", "type": "number"},
        {"name": "epsilon", "description": "0:정상,1:비정상", "type": "string", "example": "0"},
        {"name": "zeta", "description": "01:정상,02:비정상", "example": "01"},
        {"name": "eta", "description": "선고일자", "type": "number"},
    ]
    op = {"operation_id": "readEntries", "method": "GET", "path": "/entries",
          "url": "https://example.org/entries", "request_params": [], "response_fields": fields}
    document = {"api_id": "607", "info": {"목록명": "임의 자료"}, "api_spec": {"operations": [op]}}
    folder = tmp_path / "documents" / "openapi_new"
    folder.mkdir(parents=True)
    (folder / "607.json").write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", folder.parent)
    main.detail_provider.reload()
    response = app_client.get("/services/openapi_new:607")
    assert response.status_code == 200
    output = {field["name"]: field for field in response.json()["response_fields"]}
    assert [output[name]["semantic"]["kind"] for name in output] == [
        "numeric", "numeric", "numeric", "numeric", "category", "category", "date"]
    assert output["beta"]["semantic"]["additive"] is False
    assert output["delta"]["semantic"]["unit"] == "cmol+/kg"
    assert output["delta"]["semantic"]["additive"] is False
    assert output["eta"]["semantic"]["granularity"] == "YMD"


def _period_operation(params):
    return {"operation_id": "listEntries", "method": "GET", "url": "https://example.org/entries",
            "request_params": params, "response_fields": []}


def test_categories_dates_and_unknown_additivity_survive_search_http(app_client, monkeypatch, tmp_path):
    from backend import main
    from backend.core import config

    op = _period_operation([
        {"name": "alphaFrom", "description": "검색시작월(샘플: 202501)"},
        {"name": "alphaTo", "description": "검색종료월(샘플: 202512)"},
    ])
    op["response_fields"] = [
        {"name": "alphaValue", "description": "분류값 1", "type": "number"},
        {"name": "beta", "description": "선고일자", "type": "number"},
        {"name": "gamma", "description": "pH 구간의 면적(ha)"},
        {"name": "delta", "description": "함량(kcal)"},
    ]
    folder = tmp_path / "documents" / "openapi_new"
    folder.mkdir(parents=True)
    document = {"api_id": "606", "info": {"목록명": "임의 자료"}, "api_spec": {"operations": [op]}}
    (folder / "606.json").write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", folder.parent)
    main.detail_provider.reload()
    response = app_client.get("/services/openapi_new:606")
    assert response.status_code == 200
    detail = response.json()
    fields = {field["name"]: field["semantic"] for field in detail["response_fields"]}
    assert fields["alphaValue"]["kind"] == "category"
    assert fields["beta"]["kind"] == "date"
    assert fields["gamma"]["additive"] is None
    assert fields["delta"]["additive"] is None
    assert detail["endpoints"][0]["semantics"]["period_range"] == [
        {"start": "alphaFrom", "end": "alphaTo", "granularity": "YM"}]


def _region_detail_over_http(doc):
    from backend.catalog import detail_service
    from backend.search.faiss_retriever import FAISSRetriever
    from fastapi.testclient import TestClient

    # 색인·원문 파일 대신 메모리 명세를 넣고 실제 상세 라우트를 지난다.
    with patch.object(FAISSRetriever, "_load"):
        from backend import main
    with patch.object(detail_service, "document_freshness", return_value={}), patch.object(
        main.detail_provider, "get_detail",
        side_effect=lambda service_id: detail_service._build_flat_detail(service_id, doc, Path("sample.json")),
    ):
        response = TestClient(main.app).get("/services/fileData_csv:19990001")
    assert response.status_code == 200
    return response.json()


def test_description_region_role_reaches_http_without_changing_inputs():
    row = {"name": "facet", "description": "시군구별 · 도메인분류: 명칭 · 최대길이: 30"}
    before = param_semantic(row)
    doc = {"api_spec": {"operations": [{"method": "GET", "url": "https://example.org/sample.csv",
        "operation_id": "download", "response_fields": [row]}]}}
    detail = _region_detail_over_http(doc)
    assert detail["response_fields"][0]["semantic"] == {
        "kind": "region", "code_system": "name", "evidence": "description"}
    assert param_semantic(row) == before


def _parsed_detail_over_http(doc):
    sid = "openapi_new:19990009"
    payload = {"service_id": sid, "endpoints": _parse_endpoints(doc),
               "request_fields": _parse_fields(doc, "request"), "response_fields": _parse_fields(doc, "response")}
    provider = SimpleNamespace(source_for=lambda value: "openapi_new", get_detail=lambda value: payload)
    with patch("backend.search.faiss_retriever.FAISSRetriever._load", return_value=None):
        from backend import main
    with patch.object(main, "detail_provider", provider):
        response = TestClient(main.app).get(f"/services/{sid}")
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize("case", ["units", "classification", "peer-regions", "peer-facilities", "measurement-conflicts", "row-total", "category-values", "quantity", "capacity", "search-scope", "independent-search", "scientific-value", "large-value", "history-classification", "hidden-axes", "stock-flow-series", "flow-totals", "invalid-ratio", "valid-zero-ratio", "document-axes", "document-peer-regions", "snapshot-months", "snapshot-peers", "reference-series", "payment-series"])
def test_parser_supplies_collection_units_and_additivity_over_http(case, monkeypatch):
    fields = [{"name": "alpha", "path": "wrap.alpha", "type": "array", "description": "열 설명 목록"},
              {"name": "omega", "type": "number", "description": "관측 값(psu)"},
              {"name": "beta", "type": "number", "description": "총 생산량(㎥)"},
              {"name": "gamma", "type": "number", "description": "생산량"}]
    rows = [{"omega": 12}, {"omega": 24}]
    if case != "units":
        fields = [{"name": "facet", "description": "응답자 분류명" if case == "classification" else "지역명"},
                  {"name": "label", "description": "대상명"},
                  {"name": "amount", "description": "보유 비율(%)", "type": "number"}]
        if case == "peer-facilities":
            fields[0]["description"] = "시설명"
        rows = [{"facet": group, "label": label, "amount": value} for group, label, value in (
            [("거주집단", "a", 20), ("거주집단", "b", 40), ("표본집단", "c", 80), ("표본집단", "d", 100)]
            if case == "classification" else [("가온시", "a", 20), ("나래구", "b", 40)])]
        if case == "measurement-conflicts":
            fields = [{"name": "alphaCd", "type": "number", "description": "가상 농도(μg/L)"},
                      {"name": "betaSe", "type": "number", "description": "가상 반응 측정값"},
                      {"name": "gammaMonth", "type": "numeric", "description": "전년동월"},
                      {"name": "delta", "type": "number", "description": "경도"},
                      {"name": "epsilon", "type": "number", "description": "10~20 구간의 면적(ha)"},
                      {"name": "3~7년", "type": "numeric", "description": "경과기간 3~7년"}]
            rows = [{field["name"]: value * (100 if field["name"] == "3~7년" else 1) for field in fields} for value in (12, 24)]
        elif case == "row-total":
            fields = [{"name": "amount", "type": "number", "description": "보유 수량"},
                      {"name": "allRows", "type": "number", "description": "전체 조회 건수"}]
            rows = [{"amount": value, "allRows": 8} for value in (12, 24)]
    params = []
    if case == "category-values":
        fields = [{"name": "facetType", "description": "구분"}, {"name": "label", "description": "대상명"},
                  {"name": "amount", "description": "건수", "type": "number"}]
        rows = [{"facetType": group, "label": label, "amount": value} for group, label, value in
                [("panelA", "a", 12), ("panelA", "b", 24), ("panelB", "c", 19.2)]]
        params = [{"name": "stamp", "description": "조회 연월", "example": "202601"}]
    elif case in {"quantity", "capacity"}:
        fields = [{"name": "amount", "description": ("사용량" if case == "quantity" else "저장 용량") + " · 최대길이: 100"}]
        rows = [{"amount": value, "label": " 가상사무소 "} for value in (12, 24)]
    elif case in {"search-scope", "independent-search"}:
        params = [{"name": "queryText", "description": "검색어"},
                  {"name": "scopeChoice", "description": "검색구분: 1: 제목, 2: 내용" if case == "search-scope" else "자료유형: 1: 목록, 2: 상세"}]
    elif case in {"scientific-value", "large-value"}:
        fields = [{"name": "amount", "description": "금액"}]
        rows = [{"amount": "6.00E+12" if case == "scientific-value" else "6000000000000"}, {"amount": "24"}]
    elif case in {"history-classification", "hidden-axes"}:
        fields = [{"name": "facetType", "description": "분류명"},
                  {"name": "revisedAt", "description": "자료 최종 수정일시", "example": "202601011000"},
                  {"name": "createdAt", "description": "자료 등록일시", "example": "202601011000"},
                  {"name": "changeType", "description": "자료 갱신 구분"},
                  {"name": "token", "description": "행 식별자"},
                  {"name": "observedAt", "description": "관측일시", "example": "202601011000"},
                  {"name": "period", "description": "관측 연월", "example": "202601"},
                  {"name": "metric", "description": "측정 항목명"},
                  {"name": "amount", "type": "number", "description": "건수" if case == "hidden-axes" else "수치값"},
                  {"name": "amountUnit", "description": "단위"}]
        rows = [{"facetType": "a" if i < 4 else "b", "revisedAt": f"2026010{i + 1}1000",
                 "createdAt": f"2026010{i + 1}0900", "changeType": "I" if i % 2 else "U", "token": str(i),
                 "observedAt": f"2026010{i + 1}0800", "period": "202601", "amount": i + 12,
                 "metric": "alpha" if case == "history-classification" or i % 4 < 2 else "beta",
                 "amountUnit": "kg" if case == "history-classification" or i % 4 < 2 else "g"} for i in range(8)]
    elif case in {"stock-flow-series", "flow-totals"}:
        fields = [{"name": "observedAt", "description": "관측일자", "example": "20260101"},
                  {"name": "label", "description": "지점명"},
                  {"name": "amount", "type": "number", "description": "보유 수량(개)" if case == "stock-flow-series" else "운송 건수"},
                  {"name": "stored", "type": "number", "description": "저수량"},
                  {"name": "speed", "type": "number", "description": "유입량(m3/s)"}]
        rows = [{"observedAt": f"2026010{i + 1}", "label": "가상지점", "amount": value,
                 "stored": value, "speed": value} for i, value in enumerate((12, 36, 24))]
    description = ""
    if case in {"invalid-ratio", "valid-zero-ratio"}:
        fields = [{"name": "amount", "description": "표본 비율(%)"},
                  {"name": "alpha", "description": "대상 인원", "type": "number"},
                  {"name": "beta", "description": "전체 인원", "type": "number"},
                  {"name": "delta", "description": "보조 수량", "type": "number"}]
        description = "표본 비율은 전체 인원 대비 대상 인원의 비율이다. 대상 인원은 전체 인원의 부분집합이다. 보조 수량의 결측값은 -123이다."
        rows = [{"amount": 0, "alpha": 12 if case == "invalid-ratio" else 0,
                 "beta": 0 if case == "invalid-ratio" else 24, "delta": -123},
                {"amount": 50, "alpha": 12, "beta": 24, "delta": 12}]
    elif case in {"document-axes", "document-peer-regions"}:
        fields = [{"name": "alpha", "description": "대상 항목"},
                  {"name": "beta", "description": "지원 항목"},
                  {"name": "place", "description": "지역명"},
                  {"name": "amount", "description": "지출 금액", "type": "number"},
                  {"name": "other", "description": "별도 금액", "type": "number"}]
        fields += [{"name": "ambiguous", "description": "미확인 수량", "type": "number"},
                   {"name": "ambiguousPeer", "description": "미확인 수량", "type": "number"},
                   {"name": "conflict", "description": "별도 지출(원)", "type": "number"}]
        description = "대상 항목: 집단가, 집단나. 지원 항목: 지원가, 지원나. 지출 금액은 백만원 단위이다. 별도 금액의 단위는 원이다. 미확인 수량은 천원 단위이다. 별도 지출은 백만원 단위이다."
        rows = [{"alpha": "가", "beta": "하나" if case == "document-peer-regions" else str(i),
                 "place": place, "amount": value, "other": value} for i, (place, value) in enumerate((("가온시", 12), ("나래구", 24)))]
    elif case in {"snapshot-months", "snapshot-peers"}:
        fields = [{"name": "period", "description": "연월", "example": "202601"},
                  {"name": "place", "description": "지역명"},
                  {"name": "amount", "description": "대상 인원(명)", "type": "number"},
                  {"name": "flow", "description": "기간 발생 지원 건수, 대상 간 합산 가능", "type": "number"},
                  {"name": "unclear", "description": "참여자수", "type": "number"}]
        description = "대상 인원은 월말 기준 시점의 인원이다."
        rows = [{"period": period, "place": place, "amount": value, "flow": value, "unclear": value}
                for period, place, value in ([("202601", "가온시", 12), ("202602", "가온시", 24), ("202603", "나래구", 24)]
                if case == "snapshot-months" else [("202601", "가온시", 12), ("202601", "나래구", 24)])]
    elif case in {"reference-series", "payment-series"}:
        fields = [{"name": "period", "description": "기준연도", "example": "2026"},
                  {"name": "amount", "description": "해당 기준연도의 제도 기준금액(원)" if case == "reference-series" else "그 기간 실제 지급 총액(원), 대상 간 합산 가능"}]
        rows = [{"period": str(2025 + i), "amount": value} for i, value in enumerate((12, 24))]
    document = {"info": {"설명": description}, "api_spec": {"operations": [{"method": "GET", "path": "/getList",
        "url": "https://8.8.8.8/read", "response_fields": fields, "request_params": params}]}}
    body = _parsed_detail_over_http(document)
    meanings = {row["name"]: row.get("semantic", {}) for row in body["response_fields"]}
    if case == "units":
        assert meanings["alpha"]["role"] == "column_labels"
        assert meanings["omega"]["unit"] == "psu"
        assert meanings["beta"]["additive"] is True
        assert meanings["gamma"]["additive"] is None
    else:
        # 실제 Search 파싱·HTTP 결과를 MCP 연산과 요약까지 잇는다.
        import asyncio
        import httpx
        monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "apps"))
        from dataportal_search.mcp.publicapi import PublicApiCaller, operations_from_detail
        from dataportal_search.mcp.publicapi.selection import RowSelection
        operation = operations_from_detail(body)[0]
        async def detail(_):
            return body
        requests = []
        def reply(request):
            requests.append(request)
            return httpx.Response(200, json={"items": rows})
        api = PublicApiCaller(SimpleNamespace(detail=detail), None,
            http=httpx.AsyncClient(transport=httpx.MockTransport(reply)))
        shown = [field["name"] for field in fields] if case == "measurement-conflicts" else ["amount"]
        if case in {"stock-flow-series", "flow-totals"}:
            shown += ["stored", "speed"]
        if case in {"snapshot-months", "snapshot-peers"}:
            shown += ["flow", "unclear"]
        if case in {"invalid-ratio", "valid-zero-ratio"}:
            shown += ["delta"]
        if case in {"quantity", "capacity"}:
            shown.append("label")
        match = {"label": "가상사무소"} if case in {"quantity", "capacity"} else None
        sent = {"queryText": "조건"} if case in {"search-scope", "independent-search"} else {}
        result = asyncio.run(api.call(body["service_id"], operation.operation_id, sent, RowSelection.build(match, shown)))
        if case in {"search-scope", "independent-search"}:
            assert requests[0].url.params["queryText"] == "조건" and "scopeChoice" not in requests[0].url.params
            assert bool(result.summary.get("parameter_warnings")) == (case == "search-scope")
            if case == "search-scope":
                assert operation.semantics["search_scope"]["selector"] == "scopeChoice"
                complete = asyncio.run(api.call(body["service_id"], operation.operation_id,
                    {**sent, "scopeChoice": "1"}, RowSelection.build(None, shown)))
                assert not complete.summary.get("parameter_warnings")
                assert requests[1].url.params["scopeChoice"] == "1"
            return
        if case == "measurement-conflicts":
            assert result.rows == rows
            assert all(meanings[name]["kind"] == "numeric" for name in ("alphaCd", "betaSe", "gammaMonth", "epsilon"))
            assert meanings["delta"]["kind"] == "unknown"
            stats = result.summary["numeric_fields"]
            assert stats["alphaCd"]["mean"] == stats["betaSe"]["mean"] == 18
            assert set(stats["gammaMonth"]) == {"count", "note"}
            assert "delta" not in stats and stats["epsilon"]["max"] == 24
            assert meanings["3~7년"]["kind"] == "numeric" and set(stats["3~7년"]) == {"count", "note"}
            return
        stats = result.summary["numeric_fields"]["amount"]
        assert result.rows == [{name: row[name] for name in shown} for row in rows]
        if case in {"invalid-ratio", "valid-zero-ratio"}:
            relation = meanings["amount"]["ratio"]
            assert relation["numerator"] == "alpha" and relation["denominator"] == "beta" and relation["subset"] is True
            assert relation["scope"] == "same_row" and relation["evidence"]
            assert result.summary["observation_validity"]["amount"]["suspect_rows"] == (1 if case == "invalid-ratio" else 0)
            if case == "invalid-ratio":
                assert not {"sum", "mean", "median", "min", "max"} & stats.keys()
            else:
                assert stats["min"] == 0
                # 같은 설명의 후보가 둘이면 대응을 확정하지 않고 정상 0은 남긴다.
                document["api_spec"]["operations"][0]["response_fields"] = [*fields,
                    {"name": "betaPeer", "description": "전체 인원", "type": "number"}]
                uncertain = _parsed_detail_over_http(document)
                assert "ratio" not in uncertain["response_fields"][0]["semantic"]
                body = uncertain
                unchecked = asyncio.run(api.call(body["service_id"], operation.operation_id, {}, RowSelection.build(None, ["amount"])))
                assert unchecked.summary["numeric_fields"]["amount"]["min"] == 0
                assert unchecked.summary["observation_validity"]["amount"]["status"] == "unverified"
            assert result.summary["missing_values"]["delta"]["count"] == 1
            assert "sum" not in result.summary.get("numeric_fields", {}).get("delta", {}) or result.summary["numeric_fields"]["delta"]["sum"] == 12
            return
        elif case in {"document-axes", "document-peer-regions"}:
            assert meanings["alpha"]["role"] == meanings["beta"]["role"] == "classification_axis"
            assert meanings["amount"]["unit"] == "백만원" and meanings["other"]["unit"] == "원"
            assert result.summary["units"]["amount"] == "백만원"
            assert "unit" not in meanings["ambiguous"] and "unit" not in meanings["ambiguousPeer"]
            assert "unit" not in meanings["conflict"] and meanings["conflict"]["unit_conflict"]
            if case == "document-axes":
                assert result.summary["comparison_groups_total"] == 2
                assert not {"sum", "mean", "median", "min", "max"} & stats.keys()
            else:
                assert stats["sum"] == 36
        elif case in {"snapshot-months", "snapshot-peers"}:
            assert meanings["amount"]["temporal_kind"] == "stock"
            assert stats.get("sum") == (None if case == "snapshot-months" else 36)
            assert result.summary["numeric_fields"]["flow"]["sum"] == (60 if case == "snapshot-months" else 36)
            assert stats["max"] == 24 and not any("20260" in label for label in stats["max_at"])
            assert meanings["unclear"]["additive"] is None
            assert "sum" not in result.summary["numeric_fields"]["unclear"]
            assert stats["max_rows"][0]["place"] in {"가온시", "나래구"}
            if case == "snapshot-months":
                assert stats["max_at"] == ["가온시", "나래구"]
                assert result.summary["date_roles"]["period"] == "unknown"
            assert "comparison_groups" not in result.summary
            if case == "snapshot-months":
                rows = [{**rows[0], "period": f"20260{i + 1}", "amount": 12} for i in range(5)]
                tied = asyncio.run(api.call(body["service_id"], operation.operation_id, {}, RowSelection.build(None, shown)))
                assert tied.summary["numeric_fields"]["amount"]["min"] == tied.summary["numeric_fields"]["amount"]["max"] == 12
                assert "max_at" not in tied.summary["numeric_fields"]["amount"]
        elif case in {"reference-series", "payment-series"}:
            assert stats.get("sum") == (None if case == "reference-series" else 36)
            assert stats["max_at"] == ["2026"]
        elif case in {"history-classification", "hidden-axes"}:
            assert result.summary["comparison_groups_total"] == (2 if case == "history-classification" else 4)
            assert meanings["revisedAt"]["role"] == meanings["createdAt"]["role"] == meanings["changeType"]["role"] == "history"
            assert meanings["observedAt"]["role"] == "observation_time"
            assert meanings["period"]["role"] == "observation_period"
            assert meanings["token"]["kind"] == "identifier"
            groups = result.summary["comparison_groups"]
            assert all(set(group["conditions"]) == {"facetType", "period", "metric", "amountUnit"} for group in groups)
            assert all(group["numeric_fields"]["amount"]["count"] == (4 if case == "history-classification" else 2) for group in groups)
            assert all(("max" in group["numeric_fields"]["amount"]) is (case == "hidden-axes") for group in groups)
            assert not {"sum", "mean", "median", "min", "max"} & stats.keys()
            if case == "hidden-axes":
                mixed = asyncio.run(api.call(body["service_id"], operation.operation_id, {},
                    RowSelection.build({"facetType": "a"}, ["amount"])))
                assert not {"sum", "mean", "median", "min", "max"} & mixed.summary["numeric_fields"]["amount"].keys()
                assert "comparison_groups" not in mixed.summary
        elif case in {"stock-flow-series", "flow-totals"}:
            assert stats["max"] == 36
            assert meanings["stored"]["kind"] == "numeric" and meanings["stored"]["temporal_kind"] == "stock"
            assert meanings["amount"].get("temporal_kind") == ("stock" if case == "stock-flow-series" else None)
            assert stats.get("sum") == (None if case == "stock-flow-series" else 72)
            for name in shown:
                entry = result.summary["numeric_fields"][name]
                if name == "speed":
                    assert set(entry) == {"count", "note"}
                    continue
                assert entry["max"] == 36 and entry["min"] == 12
                assert entry["max_at"] == ["20260102"] and entry["min_at"] == ["20260101"]
                if name != "amount":
                    assert "sum" not in entry
        elif case in {"quantity", "capacity"}:
            assert meanings["amount"]["additive"] is (case == "quantity")
            assert stats.get("sum") == (36 if case == "quantity" else None)
            assert result.rows[0]["label"] == " 가상사무소 "
        elif case in {"scientific-value", "large-value"}:
            assert bool(result.summary.get("numeric_notation_values")) == (case == "scientific-value")
            assert stats["sum"] == 6000000000024
        elif case == "category-values":
            assert meanings["facetType"]["role"] == "classification_axis"
            assert "sum" not in stats and "mean" not in stats
            assert result.summary["comparison_groups"][0]["numeric_fields"]["amount"]["sum"] == 36
            assert result.summary["comparison_groups_total"] == 2
            swept = asyncio.run(api.sweep(body["service_id"], operation.operation_id, {}, "stamp", "202601", "202602",
                                         RowSelection.build(None, ["amount"]), max_pages=1))
            assert "sum" not in swept.summary["numeric_fields"]["amount"]
            assert swept.summary["comparison_groups_total"] == 2
            assert swept.summary["comparison_groups"][0]["numeric_fields"]["amount"]["sum"] == 72
        elif case == "row-total":
            assert meanings["allRows"]["kind"] == "total_count"
            assert operation.total_fields == frozenset({"allRows"})
            assert result.summary["total_count"] == "8" and "allRows" not in result.summary["numeric_fields"]
        elif case == "classification":
            assert meanings["facet"]["role"] == "classification_axis"
            assert not {"sum", "mean", "median", "min", "max"} & stats.keys()
            assert [entry["numeric_fields"]["amount"]["mean"] for entry in result.summary["comparison_groups"]] == [30, 90]
        else:
            assert stats["mean"] == 30 and "unverified_groups" not in result.summary
