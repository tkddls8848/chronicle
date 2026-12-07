"""명세의 대표 근거와 그 반대 사례를 함께 지킨다."""
import pytest

from backend.catalog.semantics import (
    callable_kind,
    field_semantic,
    operation_param_semantics,
    operation_semantics,
    param_semantic,
    parse_enum,
    rank_document_providers,
)


@pytest.mark.parametrize("row, expected", [
    pytest.param({"name": "관측일자", "description": "2022년 1월 - 2022년 12월 · 최대길이:10"},
                 None, id="coverage-range-not-cell-month"),
    pytest.param({"name": "observationDate", "description": "2023년 1 월 ~ 2023년 12 월"},
                 {"kind": "date", "granularity": "YMD", "evidence": "name"}, id="coverage-range-keeps-date-name"),
    pytest.param({"description": "2021년 1월 - 2021년 12월 (YYYY-MM-DD)", "example": "2021-03-05"},
                 {"kind": "date", "granularity": "YMD", "evidence": "example"}, id="coverage-range-explicit-date"),
    pytest.param({"description": "월 번호", "example": "07"},
                 {"kind": "date", "granularity": "M"}, id="actual-month-number"),
    pytest.param({"description": "1~12월"},
                 {"kind": "date", "granularity": "M"}, id="actual-month-number-domain"),
    pytest.param({"description": "기준 연월(YYYY-MM)", "example": "2022-03"},
                 {"kind": "date", "granularity": "YM"}, id="actual-year-month"),
    pytest.param({"description": "최대 기온 시각", "example": "7"},
                 {"kind": "date", "granularity": "HM", "measure_role": None}, id="occurrence-clock-description"),
    pytest.param({"description": "1시간 최다 일사량 시각", "example": "0001"},
                 {"kind": "date", "granularity": "HM", "measure_role": None}, id="measurement-prefixed-clock"),
    pytest.param({"description": "최대 기온 시간(HHMM)"},
                 {"kind": "date", "granularity": "HM", "measure_role": None}, id="formatted-occurrence-time"),
    pytest.param({"description": "최대 풍속 일시"},
                 {"kind": "date", "granularity": "YMDHM", "measure_role": None}, id="measurement-prefixed-datetime"),
    pytest.param({"description": "최대 기온 날짜"},
                 {"kind": "date", "granularity": "YMD", "measure_role": None}, id="measurement-prefixed-date"),
    pytest.param({"description": "최대 풍속 시분"},
                 {"kind": "date", "granularity": "HM", "measure_role": None}, id="measurement-prefixed-hour-minute"),
    pytest.param([
        {"description": "구간별 최다 발생건수", "type": "number"},
        {"description": "구간별 실제 발생 총량", "type": "number"},
    ], [
        {"kind": "numeric", "measure_role": "measure", "role_evidence": "description", "additive": False},
        {"kind": "numeric", "measure_role": "quantity", "role_evidence": "description", "additive": True},
    ], id="extreme-subject-versus-actual-total"),
    pytest.param([
        {"description": "최다 발생건수 계급별 일수", "type": "number"},
        {"description": "최다 발생건수에 도달한 대상의 개수", "type": "number"},
        {"description": "계급별 일수 1시간 최다 발생건수", "type": "number"},
        {"description": "최다발생동률대상수", "type": "number"},
        {"description": "최다 발생건수 발생시각", "example": "2055"},
        {"description": "최다 발생건수[시각]", "example": "2055"},
    ], [
        {"kind": "numeric", "measure_role": "quantity", "additive": True},
        {"kind": "numeric", "measure_role": "quantity", "additive": True},
        {"kind": "numeric", "measure_role": "quantity", "additive": True},
        {"kind": "numeric", "measure_role": "quantity", "additive": True},
        {"kind": "date", "granularity": "HM", "measure_role": None},
        {"kind": "date", "granularity": "HM", "measure_role": None},
    ], id="extreme-distribution-subject-and-clock"),
    pytest.param({"description": "운영시간(분)", "type": "number"},
                 {"kind": "numeric", "measure_role": "measure", "role_evidence": "description"}, id="operating-duration"),
    pytest.param({"description": "소요 시간", "type": "number"},
                 {"kind": "numeric", "measure_role": "measure", "role_evidence": "description"}, id="elapsed-duration"),
    pytest.param({"description": "강수 계속시간(hr)", "type": "number"},
                 {"kind": "numeric", "measure_role": "measure", "role_evidence": "description"}, id="rain-duration"),
    pytest.param({"description": "단위: 원", "type": "number"},
                 {"kind": "numeric", "additive": None, "role_evidence": "unit"}, id="currency_unit_only"),
    pytest.param({"name": "세대수", "description": ""},
                 {"kind": "numeric", "additive": True, "measure_role": "quantity", "role_evidence": "description"}, id="korean-name-is-description"),
    pytest.param({"name": "발급건수", "description": ""},
                 {"kind": "numeric", "measure_role": "quantity", "role_evidence": "description"}, id="confirmed_peer_quantity_92"),
    pytest.param({"name": "총인구수", "description": ""},
                 {"kind": "numeric", "measure_role": "quantity", "role_evidence": "description"}, id="korean-population-count"),
    pytest.param({"name": "qty", "type": "number"},
                 {"kind": "numeric", "measure_role": None, "role_evidence": "name"}, id="abbreviation-not-description"),
    pytest.param({"description": "수치값", "type": "number"},
                 {"kind": "numeric", "measure_role": None, "role_evidence": "structure"}, id="generic_value_mixed_levels"),
    pytest.param({"description": "관측 최고기온 발생시각", "example": "7"},
                 {"kind": "date", "granularity": "HM"}, id="clock_hhmm_three_digits"),
    pytest.param({"description": "해당 기준연도의 제도 기준금액(원)"},
                 {"kind": "numeric", "additive": False, "temporal_kind": "reference"}, id="annual-reference-value"),
    pytest.param({"description": "그 기간 실제 지급 총액(원), 대상 간 합산 가능"},
                 {"kind": "numeric", "additive": True}, id="actual-period-payment"),
    pytest.param({"description": "선고일자", "type": "number"},
                 {"kind": "date", "granularity": "YMD"}, id="date-numeric-storage"),
    pytest.param({"description": "과년도수입_금액", "type": "number", "example": "2024"},
                 {"kind": "numeric", "additive": True}, id="year-modifies-quantity"),
    pytest.param({"description": "시군구별 · 도메인분류: 명칭 · 최대길이: 30"},
                 {"kind": "region", "code_system": "name"}, id="region-dimension"),
    pytest.param({"description": "지역별 인원"},
                 {"kind": "numeric", "additive": True}, id="region-modifies-quantity"),
    pytest.param({"description": "적재하중"},
                 {"kind": "numeric", "additive": False}, id="capacity-not-additive"),
    pytest.param({"description": "하중 초과 건수"},
                 {"kind": "numeric", "additive": True}, id="capacity-exceedance-count"),
    pytest.param({"description": "함량(kcal)"},
                 {"kind": "numeric", "unit": "kcal", "additive": None}, id="physical-unit-unknown"),
    pytest.param({"description": "총생산량(kcal)"},
                 {"kind": "numeric", "unit": "kcal", "additive": True}, id="physical-total-additive"),
    pytest.param({"description": "성분 함량(cmol+/kg)"},
                 {"kind": "numeric", "unit": "cmol+/kg", "additive": False}, id="compound-concentration"),
    pytest.param({"description": "총생산량(kg/년)"},
                 {"kind": "numeric", "unit": "kg/년", "additive": None}, id="compound-period-unknown"),
    pytest.param({"description": "도착예정시간(초)"},
                 {"kind": "numeric", "unit": "초", "additive": False}, id="arrival-not-additive"),
    pytest.param({"description": "누적 작업시간(초)"},
                 {"kind": "numeric", "unit": "초", "additive": None}, id="work-duration-unknown"),
    pytest.param({"description": "0:정상,1:비정상", "type": "number", "example": "0"},
                 {"kind": "category"}, id="numeric-enum-category"),
    pytest.param({"description": "분류별 건수(0:정상,1:비정상)", "type": "number"},
                 {"kind": "numeric", "additive": True}, id="enum-modifies-count"),
    pytest.param({"description": "시설기호", "type": "number", "example": "202610"},
                 {"kind": "identifier"}, id="identifier-before-date-shape"),
    pytest.param({"description": "기호별 건수", "type": "number", "example": "123"},
                 {"kind": "numeric", "additive": True}, id="identifier-group-count"),
    pytest.param({"description": "관측 값(psu)"},
                 {"kind": "numeric", "unit": "psu"}, id="explicit-standard-unit"),
    pytest.param({"description": "관측 값(psu)(mg/L)"},
                 {"kind": "numeric", "unit": None}, id="conflicting-units-absent"),
    pytest.param({"description": "응답자 분류명"}, {"kind": "category", "role": "classification_axis"}, id="classification-axis"),
    pytest.param({"description": "시설명"}, {"kind": "category", "role": None}, id="facility-not-classification"),
    pytest.param({"name": "facetType", "description": "구분"}, {"kind": "category", "role": "classification_axis"}, id="category-axis-without-unit-description"),
    pytest.param({"name": "공급량(사용량_리터)", "description": "사용량 · 최대길이: 100"}, {"kind": "numeric", "additive": True}, id="performed-quantity-not-capacity"),
    pytest.param({"description": "저장 용량 · 최대길이: 100"}, {"kind": "numeric", "additive": False}, id="capacity-with-column-metadata"),
    pytest.param({"name": "alphaCd", "description": "가상 성분 농도(μg/L)", "type": "number"}, {"kind": "numeric", "additive": False}, id="measurement-before-weak-code-name"),
    pytest.param({"name": "alphaSe", "description": "가상 반응 측정값", "type": "number"}, {"kind": "numeric", "additive": False}, id="measurement-before-weak-category-name"),
    pytest.param({"name": "alphaMonth", "description": "전년동월", "type": "numeric"}, {"kind": "numeric", "additive": None}, id="relative-period-quantity"),
    pytest.param({"description": "경도", "type": "number"}, {"kind": "unknown"}, id="ambiguous-coordinate-word"),
    pytest.param({"name": "alphaCd", "description": "표본 코드", "type": "number", "example": "001"}, {"kind": "identifier"}, id="explicit-numeric-code"),
    pytest.param({"description": "동쪽 경도 좌표", "type": "number"}, {"kind": "region", "code_system": "latlon"}, id="explicit-longitude"),
    pytest.param({"description": "위도(deg)", "type": "number"}, {"kind": "region", "code_system": "latlon"}, id="explicit-coordinate-unit"),
    pytest.param({"description": "관측일자(kg)", "type": "number"}, {"kind": "unknown"}, id="date-measure-conflict"),
])
def test_output_meaning_uses_the_measured_subject(row, expected):
    cases = zip(row, expected, strict=True) if isinstance(row, list) else [(row, expected)]
    for field, meaning in cases:
        semantic = field_semantic({"name": "alphaValue", **field})
        if meaning is None:
            assert semantic is None
            continue
        assert semantic is not None
        assert {key: semantic.get(key) for key in meaning} == meaning
        if "additive" in meaning:
            assert "additive" in semantic
        if meaning.get("unit", "present") is None:
            assert "unit" not in semantic


@pytest.mark.parametrize("labels, expected", [
    pytest.param([{"name": "alpha", "description": "항목명"}],
                 {"kind": "coded_value", "keyed_by": "alpha", "evidence": "structure"},
                 id="mixed-units-unique-label"),
    pytest.param([{"name": "alpha", "description": "항목명"},
                  {"name": "gamma", "description": "항목 이름"}],
                 {"kind": "numeric", "evidence": "description", "additive": None,
                  "measure_role": "quantity", "role_evidence": "description"},
                 id="mixed-units-ambiguous-label"),
])
def test_mixed_units_need_one_item_label(labels, expected):
    value = {"name": "beta", "description": "처리 수량 (kg, 개, m3)"}
    assert field_semantic(value, [*labels, value]) == expected


@pytest.mark.parametrize("row, expected", [
    pytest.param({"description": "관측 연도 및 월"},
                 {"kind": "period", "granularity": "YM"}, id="compound-period-month"),
    pytest.param({"description": "업무분류 코드(년도별 코드표 참조)", "example": "202610"},
                 None, id="code-table-year-not-period"),
    pytest.param({"name": "alphaCode", "description": "행정동 코드", "example": "7312345678"},
                 {"kind": "region", "code_system": "agency"}, id="administrative-code"),
    pytest.param({"name": "alphaCode", "description": "법정동 코드", "example": "7312345678"},
                 {"kind": "region", "code_system": "bjd10"}, id="legal-code"),
    pytest.param({"name": "alphaCode", "description": "법정동 코드(동/리 단위)", "example": "7312345678"},
                 {"kind": "region", "code_system": "bjd10", "level": "emd"}, id="emd-level"),
    pytest.param({"name": "alphaCode", "description": "시군구 코드", "example": "73123"},
                 {"kind": "region", "code_system": "sigungu5", "level": None}, id="district-not-emd"),
    pytest.param({"description": "요청 페이지 번호"},
                 {"kind": "paging", "role": "page", "role_evidence": "description"}, id="described-page"),
    pytest.param({"description": "페이지 번호와 한 페이지 결과 수"},
                 None, id="conflicting-page-roles"),
])
def test_input_meaning_needs_a_current_role(row, expected):
    semantic = param_semantic({"name": "alpha", **row})
    if expected is None:
        assert semantic is None
    else:
        assert {key: semantic.get(key) for key in expected} == expected


@pytest.mark.parametrize("description, expected", [
    ("질병검색타입(SICK_CD: 상병코드, SICK_NM: 상병명)",
     [{"value": "SICK_CD", "label": "상병코드"}, {"value": "SICK_NM", "label": "상병명"}]),
    ("측정시각 HH:MI", []),
], ids=["documented-code-tokens", "clock-not-enum"])
def test_code_enumeration_keeps_documented_tokens(description, expected):
    assert parse_enum(description) == expected


def _op(name, params=(), outputs=(), method="GET"):
    return {"operation_id": name, "summary": name, "method": method,
            "url": "https://api.example.org/" + name,
            "request_params": list(params), "response_fields": list(outputs)}


@pytest.mark.parametrize("required, method, circular, expected", [
    (True, "GET", False, [{"param": "alphaId", "operation_id": "alphaList", "field": "alphaId"}]),
    (False, "GET", False, [{"param": "alphaId", "operation_id": "alphaList", "field": "alphaId", "optional": True}]),
    (True, "POST", False, None),
    (True, "GET", True, None),
], ids=["required-link", "optional-link", "uncallable-excluded", "cycle-excluded"])
def test_same_document_supply_marks_optional_and_excludes_unusable_sources(required, method, circular, expected):
    target = _op("alphaDetail", [{"name": "alphaId", "required": required, "description": "alphaList 참조"}],
                 [{"name": "betaId"}])
    source = _op("alphaList", [{"name": "betaId", "required": True}] if circular else (),
                 [{"name": "alphaId"}], method)
    semantics = operation_semantics(target, [target, source])
    assert semantics.get("requires_from") == expected


@pytest.mark.parametrize("example, verified", [("AX-005678", True), ("BX-001234", False)],
                         ids=["matching-identifier-format", "different-prefix-unverified"])
def test_other_document_supply_requires_matching_identifier_evidence(example, verified):
    context = {"service_id": "openapi_new:101", "document": "기관 가_인증서 조회",
               "agency": "기관 가", "host": "example.org"}
    candidate = {"service_id": "openapi_new:202", "operation_id": "listEntries", "field": "arbitraryNo",
                 "document": "기관 나_인증서 목록", "agency": "기관 나", "host": "example.org",
                 "description": "인증서 번호", "example": example, "required_params": 0}
    [row] = rank_document_providers("arbitraryno", [candidate], context, "인증서 번호", "AX-001234")
    assert bool(row.get("needs_verification")) is not verified


@pytest.mark.parametrize("end_description, expected", [
    ("접수 종료월(예시: 202512)", [{"start": "alpha", "end": "beta", "granularity": "YM"}]),
    ("수정 종료월(예시: 202512)", None),
], ids=["same-period-range", "different-period-subjects"])
def test_period_range_pairs_only_the_same_subject(end_description, expected):
    op = _op("listEntries", [{"name": "alpha", "description": "접수 시작월(예시: 202501)"},
                              {"name": "beta", "description": end_description}])
    assert operation_semantics(op, [op]).get("period_range") == expected


@pytest.mark.parametrize("description, parent", [
    ("시군구 코드(current 필수입력)", "current"), ("시군구 코드", None),
], ids=["explicit-region-parent", "ambiguous-region-parent"])
def test_region_pair_requires_a_unique_current_parent(description, parent):
    op = _op("entries", [{"name": "legacy", "description": "시도 코드", "example": "11"},
                         {"name": "current", "description": "시도 코드", "example": "26"},
                         {"name": "district", "description": description, "example": "320"}])
    semantic = operation_param_semantics(op, [op])[-1][1]
    assert semantic["code_system"] == "sigungu3"
    assert semantic.get("paired_param") == parent


@pytest.mark.parametrize("description, expected", [
    ("지역명", {"kind": "region", "code_system": "name", "evidence": "sibling", "form": "short", "level": "sido"}),
    ("자료구분(코드):B014참조", None),
], ids=["same-role-borrows-format", "different-role-stays-local"])
def test_sibling_examples_supply_format_only_for_the_same_role(description, expected):
    shown = _op("shown", [{"name": "alpha", "description": "지역명", "example": "대전"}])
    target = _op("target", [{"name": "alpha", "description": description}])
    assert operation_param_semantics(target, [shown, target])[0][1] == expected


@pytest.mark.parametrize("url,method,params,expected", [
    ("https://api.example.org/list", "GET", [], "keyless"),
    ("https://api.example.org/list", "unverified", [], ""),
    ("https://api.example.org/list", "GET", [{"name": "serviceKey"}], "agency_key"),
    ("https://api.odcloud.kr/list", "GET", [{"name": "serviceKey"}], "portal_key"),
    ("https://api.odcloud.kr/list", "GET", [], "keyless"),
    ("https://api.odcloud.kr/list", "UNVERIFIED", [{"name": "serviceKey"}], ""),
    ("https://api.odcloud.kr/list", "POST", [{"name": "serviceKey"}], ""),
    ("https://apis.data.go.kr/list", "UNVERIFIED", [], "portal_key"),
    ("http://api.odcloud.kr/list", "GET", [{"name": "serviceKey"}], ""),
    ("https://api.odcloud.kr:8443/list", "GET", [{"name": "serviceKey"}], ""),
    ("https://user@api.odcloud.kr/list", "GET", [{"name": "serviceKey"}], ""),
    ("https://infuser.odcloud.kr/list", "GET", [{"name": "serviceKey"}], "agency_key"),
])
def test_external_callability_requires_a_documented_get(url, method, params, expected):
    assert callable_kind(url, method, params) == expected


# R16: 문서 범위는 명세·선언·관측 표본으로만 판단한다.
@pytest.mark.parametrize("field,level,granularity", [
    ({"name": "시군구명"}, "sigungu", "unknown"),
    ({"name": "시·군·구명"}, "sigungu", "unknown"),
    ({"name": "emd_cd"}, "emd", "unknown"),
    ({"name": "area", "description": "행정구역 코드", "example": "11110"}, "sigungu", "unknown"),
    ({"name": "area", "description": "지역 코드", "example": "1111010100"}, "emd", "unknown"),
    ({"name": "itemId", "example": "11110"}, "unknown", "unknown"),
    ({"name": "시도명"}, "sido", "unknown"),
    ({"name": "소재지도로명주소"}, "address", "unknown"),
    ({"name": "집계년월"}, "unknown", "month"),
    ({"name": "관측연도"}, "unknown", "year"),
    ({"name": "기준일자"}, "unknown", "day"),
    ({"name": "datetime"}, "unknown", "day"),
    ({"name": "period", "example": "202503"}, "unknown", "month"),
    ({"name": "period", "example": "20250230"}, "unknown", "unknown"),
    ({"name": "등록일", "example": "20250301"}, "unknown", "unknown"),
    ({"name": "modifiedDate", "description": "자료 수정일", "example": "2025-03-01"}, "unknown", "unknown"),
    ({"name": "noise"}, "unknown", "unknown"),
    ({"name": "candidateName"}, "unknown", "unknown"),
])
def test_document_coverage_dimensions(field, level, granularity):
    from backend.catalog.document_coverage import document_coverage
    doc = {"api_spec": {"operations": [{"request_params": [field]}]}}
    coverage = document_coverage(doc, "openapi_new")
    assert coverage["region"]["level"] == level
    assert coverage["time"]["granularity"] == granularity


def test_document_coverage_pair_declarations_and_measures():
    from backend.catalog.document_coverage import document_coverage, coverage_summary
    fields = [{"name": "latitude"}, {"name": "longitude"}] + [
        {"name": f"측정값{i}", "description": "농도(mg/L)", "type": "number"} for i in range(12)]
    doc = {"info": {"공간범위": "전국", "시간범위": "2020~2025", "갱신주기": "매월",
                    "차기 등록 예정일": "2026-12-01", "전체행": "12,000"},
           "api_spec": {"operations": [{"response_fields": fields}]}}
    cov = document_coverage(doc, "openapi_new")
    assert cov["region"]["level"] == "coordinate"
    assert cov["region"]["evidence"] == ["latitude", "longitude"]
    assert cov["region"]["declared"] == "전국"
    assert cov["time"]["declared"] == "2020~2025"
    assert cov["time"]["update_cycle"] == "매월"
    assert cov["time"]["next_update"] == "2026-12-01"
    assert len(cov["measures"]) == 8 and cov["measures"][0]["unit"] == "mg/L"
    assert cov["rows"] == 12000 and cov["basis"] == "metadata"
    assert "12,000행" in coverage_summary(cov)


@pytest.mark.parametrize("provider,code,name", [
    ("경기도 수원시", "41110", "경기도 수원시"),
    ("서울특별시교육청", "11000", "서울특별시"),
    ("부산광역시 해운대구청", "26350", "부산광역시 해운대구"),
    ("충청북도교육청", "43000", "충청북도"),
    ("경기도 수원교육지원청", "41110", "경기도 수원시"),
    ("통계청", None, None), ("서울교통공사", None, None),
    ("중구", None, None),
])
def test_document_coverage_provider_region(provider, code, name):
    from backend.catalog.document_coverage import document_coverage
    found = document_coverage({"info": {"제공기관": provider}}, "fileData_api")["region"]["provider_region"]
    assert found == ({"code": code, "name": name} if code else None)


@pytest.mark.parametrize("case", ["original", "quantity-and-untyped", "dates-with-quantities"])
def test_coverage_profile_observations_override_metadata_without_claiming_population(case):
    from backend.catalog.document_coverage import document_coverage
    doc = {"info": {"전체행": "12000"}, "api_spec": {"operations": [{"response_fields": [{"name": "연도"}]}]},
           "file_profiles": {"sample.csv": {"status": "ok", "mode": "sample", "observed_rows": 2,
               "columns": [{"name": "시군구명", "top_values": [{"value": "수원시", "count": 2}]},
                           {"name": "기준일자", "minimum": "2025-01-01", "maximum": "2025-03-01"}],
               "sample_rows": {"columns": ["시군구명", "기준일자"],
                               "rows": [["수원시", "2025-01-01"], ["수원시", "2025-03-01"]]}}}}
    if case != "original":
        fields = [{"name": "alpha", "description": "관측량(단위: 개)"},
                  {"name": "beta"}, {"name": "yearCode", "description": "분류 식별번호"}]
        columns = [{"name": field["name"], "type": "integer", "minimum": 1988, "maximum": 2022}
                   for field in fields]
        if case == "dates-with-quantities":
            fields += [{"name": "gamma", "description": "기준연도"},
                       {"name": "delta", "description": "관측년월"},
                       {"name": "epsilon", "description": "관측 시점", "format": "date"}]
            columns += [{"name": "gamma", "type": "integer", "minimum": 2023, "maximum": 2024},
                        {"name": "delta", "type": "integer", "minimum": "202401", "maximum": "202412"},
                        {"name": "epsilon", "type": "date", "minimum": "2024-01-02", "maximum": "2024-12-03"}]
        doc["api_spec"]["operations"][0]["response_fields"] = fields
        profile = doc["file_profiles"]["sample.csv"]
        profile["columns"] = [profile["columns"][0], *columns]
        profile["sample_rows"] = {"columns": [], "rows": []}
    cov = document_coverage(doc, "fileData_csv")
    assert cov["basis"] == "profile" and cov["rows"] == 12000
    assert cov["region"]["observed_values"] == ["수원시"]
    if case == "quantity-and-untyped":
        assert cov["time"]["granularity"] == "unknown" and cov["time"]["evidence"] == []
        assert "observed_min" not in cov["time"] and "observed_max" not in cov["time"]
        assert {"name": "alpha", "unit": "개"} in cov["measures"]
    else:
        assert cov["time"]["granularity"] == "day"
        assert cov["time"]["observed_min"] == ("2025-01-01" if case == "original" else "2024-01-02")
        assert cov["time"]["observed_max"] == ("2025-03-01" if case == "original" else "2024-12-03")
        if case == "dates-with-quantities":
            assert cov["time"]["evidence"] == ["gamma", "delta", "epsilon"]
            from backend.catalog.document_coverage import _dimension
            assert [row[0] for row in _dimension(fields)[1]] == ["year", "month", "day"]
    assert doc["file_profiles"]["sample.csv"]["columns"][1]["minimum"] == ("2025-01-01" if case == "original" else 1988)



def test_coverage_absence_and_empty_profiles_remain_unknown():
    from backend.catalog.document_coverage import document_coverage
    unknown = document_coverage({"info": {"수정일": "2025-01-01", "전체행": "미확인"},
                                "file_profiles": {"bad.csv": {"status": "error", "columns": [{"name": "시도명"}]}}}, "fileData_csv")
    assert unknown["region"]["level"] == unknown["time"]["granularity"] == "unknown"
    assert unknown["rows"] is None and unknown["basis"] == "metadata"
    none = document_coverage({"info": {"공간범위": "해당없음", "시간범위": "없음", "전체행": "0"}}, "openapi_new")
    assert none["region"]["level"] == none["time"]["granularity"] == "none" and none["rows"] == 0


def test_coverage_reads_response_and_jsonld_dimensions_without_request_params():
    from backend.catalog.document_coverage import document_coverage
    cov = document_coverage({"api_spec": {"operations": [{"response_fields": [{"name": "소재지주소"},
         {"name": "createdAt", "description": "등록일"}]}]},
         "jsonld_datasets": [{"variableMeasured": [{"name": "기준년월"}, {"name": "농도", "unitText": "mg/L"}]}]}, "fileData_api")
    assert cov["region"]["level"] == "address" and cov["region"]["evidence"] == ["소재지주소"]
    assert cov["time"]["granularity"] == "month" and cov["time"]["evidence"] == ["기준년월"]
    assert {"name": "농도", "unit": "mg/L"} in cov["measures"]



def test_coverage_portal_attribute_spacing_and_schema_quantities():
    from backend.catalog.document_coverage import document_coverage
    cov = document_coverage({"info": {"전체 행": "9,000", "업데이트 주기": "분기별"},
        "api_spec": {"operations": [{"response_fields": [{"name": "시군구별인원수"}, {"name": "연간금액"}]}]}}, "fileData_api")
    assert cov["rows"] == 9000 and cov["time"]["update_cycle"] == "분기별"
    assert cov["region"]["level"] == cov["time"]["granularity"] == "unknown"



# --------------------------------------------------------------------------- 후보의 요청 범위 검사(scope_eligibility)
# 문서 쪽은 닫힌 선언만, 요청 쪽은 명시 표기만 읽는다. 표본·제공기관 소재지·상대 시점은 unknown이다.

@pytest.mark.parametrize("declared,span", [
    ("2020년 1월 ~ 2021년 12월", ("2020-01-01", "2021-12-31")),
    ("2020-01-01 ~ 2020-12-31", ("2020-01-01", "2020-12-31")),
    ("2022년~2024년", ("2022-01-01", "2024-12-31")),
    ("2020~2025", ("2020-01-01", "2025-12-31")),
    ("2023년 5월 ~ 6월", ("2023-05-01", "2023-06-30")),
    ("2025년", ("2025-01-01", "2025-12-31")),
    ("2025년 9월", ("2025-09-01", "2025-09-30")),
    ("2023년 3월 ~ 현재", None),
    ("2020년 이후", None),
    ("2025년 12월 29일 기준", None),
    ("2025-12-29", None),
    ("~2025년 3월", None),
    ("2023년 13월", None),
    ("2024년 2월 30일 ~ 2024년 3월 1일", None),
    ("2025년 ~ 2020년", None),
    ("2020년 1월 ~ 2021년 12월 (분기)", None),
    ("", None),
])
def test_declared_time_span_reads_only_closed_ranges(declared, span):
    from backend.catalog.document_coverage import declared_time_span
    found = declared_time_span(declared)
    assert (tuple(day.isoformat() for day in found) if found else None) == span


@pytest.mark.parametrize("query,expected", [
    ("2023년 인구", ("2023-01-01", "2023-12-31", "year")),
    ("2023년 5월 3일 날씨", ("2023-05-03", "2023-05-03", "day")),
    ("2023년 전국 통계", ("2023-01-01", "2023-12-31", "year")),
    ("2020년부터 2022년까지 통계", ("2020-01-01", "2022-12-31", "year")),
    ("2020~2022 통계", ("2020-01-01", "2022-12-31", "year")),
    ("2023-05 ~ 2023-07 통계", ("2023-05-01", "2023-07-31", "month")),
    # 분기·반기·연월 범위: 연이 붙은 표기를 그 단위의 기간으로 읽는다(연으로 뭉개지 않는다)
    ("2024년 1분기 인구", ("2024-01-01", "2024-03-31", "quarter")),
    ("2024 3Q 통계", ("2024-07-01", "2024-09-30", "quarter")),
    ("2024Q2 통계", ("2024-04-01", "2024-06-30", "quarter")),
    ("2024년 상반기 매출", ("2024-01-01", "2024-06-30", "half")),
    ("2024H2 통계", ("2024-07-01", "2024-12-31", "half")),
    ("2024년 1분기~3분기 통계", ("2024-01-01", "2024-09-30", "quarter")),
    ("2024년 1분기부터 2025년 2분기까지 통계", ("2024-01-01", "2025-06-30", "quarter")),
    ("2024년 3월~5월 통계", ("2024-03-01", "2024-05-31", "month")),
    ("2024년 서울 3분기 매출", ("2024-07-01", "2024-09-30", "quarter")),       # 연과 분기가 떨어져 있어도 그 연의 분기
    ("2024년 3분기 이후 통계", "open_ended_period"),
    ("2024년 4분기~1분기 통계", "ambiguous_period"),                            # 거꾸로 된 범위
    ("2024년 3월~13월 통계", "ambiguous_period"),
    ("2024년 1분기 2023 통계", "ambiguous_period"),
    ("3분기 매출 통계", None),                                                 # 연이 없으면 정하지 않는다
    ("H2O 2024 통계", ("2024-01-01", "2024-12-31", "year")),                    # 반기·분기 표기가 아닌 알파벳은 그대로
    ("2023년 3월과 5월 통계", ("2023-01-01", "2023-12-31", "year")),
    ("2020년부터 통계", "open_ended_period"),
    ("2020년 이후 통계", "open_ended_period"),
    ("2020년대 통계", "open_ended_period"),
    ("2022년까지 통계", "open_ended_period"),
    ("2023년과 2019 통계", "ambiguous_period"),
    ("2023년 2월 30일 통계", "ambiguous_period"),
    ("지방세 2024 군세", ("2024-01-01", "2024-12-31", "year")),
    ("통계 2019", ("2019-01-01", "2019-12-31", "year")),
    ("2024 2023 통계", "ambiguous_period"),
    ("2024001 통계", None),
    ("20240131 통계", "ambiguous_period"),
    ("예산 2000원 통계", "ambiguous_period"),
    ("1,2024 통계", "ambiguous_period"),
    ("2024번 통계", "ambiguous_period"),
    ("최근 3년 통계", None),
    ("서울 인구", None),
])
def test_requested_period_resolves_only_explicit_closed_expressions(query, expected):
    from backend.catalog.scope_eligibility import requested_scope
    found = requested_scope(query, [])["period"]
    if expected is None:
        assert found is None
    elif isinstance(expected, str):
        assert found == {"resolved": False, "reason": expected}
    else:
        assert (found["start"], found["end"], found["precision"]) == expected


@pytest.mark.parametrize("words,expected", [
    (["서울", "강남구"], "서울특별시 강남구"),
    (["경기도", "수원시"], "경기도 수원시"),
    (["광주"], "region_not_unique"),            # 현행·옛 이름과 동명 시군구에 걸친다
    (["부산", "서울"], "region_not_unique"),    # 지역이 둘이면 하나로 정하지 않는다
    ([], None),
])
def test_requested_region_must_be_unique_and_current(words, expected):
    from backend.catalog.scope_eligibility import requested_scope
    found = requested_scope("질의", words)["region"]
    assert (found["name"] if found and found["resolved"] else found["reason"] if found else None) == expected


def _scope_doc(region="", time="", cycle="", provider=""):
    from backend.catalog.document_coverage import document_coverage
    return document_coverage({"info": {"공간범위": region, "시간범위": time, "갱신주기": cycle, "제공기관": provider}}, "fileData_csv")


@pytest.mark.parametrize("query,words,doc,relation", [
    # 지역: 닫힌 선언만 근거다
    ("서울 통계", ["서울"], _scope_doc(region="대한민국 부산광역시"), "disjoint"),
    ("서울 통계", ["서울"], _scope_doc(region="전국"), "compatible"),
    ("부산 중구", ["부산", "중구"], _scope_doc(region="서울특별시 중구"), "disjoint"),
    ("경기도 수원시", ["경기도", "수원시"], _scope_doc(region="경기도 수원시 장안구"), "compatible"),
    ("경기도 수원시 영통구", ["경기도", "수원시", "영통구"], _scope_doc(region="경기도 수원시 장안구"), "disjoint"),
    ("서울 강남구", ["서울", "강남구"], _scope_doc(region="서울특별시"), "compatible"),
    ("서울 통계", ["서울"], _scope_doc(provider="부산광역시"), "unknown"),                 # 제공기관 소재지는 제외 근거가 아니다
    ("서울 통계", ["서울"], _scope_doc(region="광주광역시"), "unknown"),                   # 옛 이름은 읽지 않는다
    ("서울 통계", ["서울"], _scope_doc(region="제주도"), "unknown"),                       # 선언 전체가 이름 하나로 읽혀야 한다
    ("서울 통계", ["서울"], _scope_doc(region="부산, 울산"), "unknown"),
    ("서울 통계", ["서울"], _scope_doc(), "unknown"),
    # 기간
    ("2023년 통계", [], _scope_doc(time="2019년"), "disjoint"),
    ("2023년 통계", [], _scope_doc(time="2024년 1월 ~ 2025년 12월"), "disjoint"),        # 시작 전은 갱신 주기와 무관하다
    ("2023년 통계", [], _scope_doc(time="2019년", cycle="매월"), "unknown"),              # 선언 끝 뒤는 갱신될 수 있다
    ("2023년 통계", [], _scope_doc(time="2020년 ~ 2025년"), "compatible"),
    ("2023년 통계", [], _scope_doc(time="2023년 3월 ~ 현재"), "unknown"),
    ("2023년 통계", [], _scope_doc(), "unknown"),
    # 두 차원: 하나라도 서로소이면 disjoint, 하나만 알면 unknown
    ("서울 2023년 통계", ["서울"], _scope_doc(region="부산광역시", time="2023년"), "disjoint"),
    ("서울 2023년 통계", ["서울"], _scope_doc(region="전국", time="2019년"), "disjoint"),
    ("서울 2023년 통계", ["서울"], _scope_doc(region="전국"), "unknown"),
    ("서울 2023년 통계", ["서울"], _scope_doc(region="전국", time="2023년"), "compatible"),
    ("통계", [], _scope_doc(region="부산광역시", time="2019년"), "unknown"),               # 요청 범위가 없으면 판정하지 않는다
])
def test_document_scope_requires_closed_declaration_on_a_requested_dimension(query, words, doc, relation):
    from backend.catalog.scope_eligibility import document_scope, requested_scope
    assert document_scope(doc, requested_scope(query, words))[0] == relation


def test_document_scope_ignores_observed_samples():
    from backend.catalog.document_coverage import document_coverage
    from backend.catalog.scope_eligibility import document_scope, requested_scope
    doc = {"info": {"전체행": "100"}, "api_spec": {"operations": [{"response_fields": [{"name": "연도"}]}]},
           "file_profiles": {"sample.csv": {"status": "ok", "mode": "sample", "observed_rows": 2,
               "columns": [{"name": "시군구명", "top_values": [{"value": "부산광역시 중구", "count": 2}]},
                           {"name": "기준일자", "minimum": "2019-01-01", "maximum": "2019-03-01"}],
               "sample_rows": {"columns": [], "rows": []}}}}
    cov = document_coverage(doc, "fileData_csv")
    assert cov["basis"] == "profile" and cov["time"]["observed_min"] == "2019-01-01"
    assert document_scope(cov, requested_scope("서울 2023년 통계", ["서울"]))[0] == "unknown"


def test_scope_check_is_a_candidate_set_fact_and_never_claims_the_collection():
    import json
    from backend.catalog.scope_eligibility import scope_check
    docs = [{"coverage": _scope_doc(region="부산광역시")}, {"coverage": _scope_doc(region="전국")},
            {"coverage": _scope_doc()}, {}]
    found = scope_check("서울 통계", docs, region_words=["서울"])
    assert (found["universe"], found["inventory_complete"]) == ("retrieved_candidates", False)
    assert found["documents"] == {"checked": 4, "compatible": 1, "disjoint": 1, "unknown": 2}
    assert found["dimensions"] == {"region": {"covers": 1, "overlaps": 0, "disjoint": 1, "unknown": 2}}
    assert "inventory_not_checked" in found["limitations"] and "row" not in found["requested_scope"]["region"]
    json.dumps(found)


def test_region_table_nesting_follows_official_names():
    # region_relation은 하위 지역의 정식 이름이 상위 정식 이름으로 시작한다는 데 기댄다.
    from backend.catalog.coverage_regions import regions, sido_region
    for row in regions():
        if row["level"] == "sigungu" and "valid_until" not in row:
            parent = sido_region(row)
            assert parent and (row["full_name"] == parent["full_name"]
                               or row["full_name"].startswith(parent["full_name"] + " ")), row["full_name"]


# --------------------------------------------------------------------------- 범위 지도(coverage_map)
# 선언·관측·소관을 구별해 저장하고, 소관은 상한이지 덮음 증명이 아니다. 옛 이름은 계보로 잇고 세종은 한 지역이다.

def _map_scope(info=None, columns=()):
    from backend.catalog.coverage_map import region_scope
    from backend.catalog.document_coverage import coverage_parts
    profile = {"status": "ok", "mode": "full", "observed_rows": 10, "sample_rows": {"columns": [], "rows": []},
               "columns": [{"name": name, "type": "string", "minimum": min(values), "maximum": max(values),
                            "top_values": [{"value": value, "count": 1} for value in values if isinstance(value, str)]}
                           for name, values in columns]}
    doc = {"info": info or {}, "file_profiles": {"a.csv": profile} if columns else {}}
    return region_scope(coverage_parts(doc, "fileData_csv")[1])


def _map_names(scope):
    from backend.catalog.coverage_map import entries
    from backend.catalog.coverage_regions import region_by_code
    return {(item["basis"], "전국" if item["level"] == "nation" else region_by_code(item["code"], item["level"])["full_name"],
             item["former"]) for item in entries(scope)}


@pytest.mark.parametrize("info,columns,expected", [
    # 소관: 지자체·교육청으로 유일하게 풀릴 때만. 소관은 덮음이 아니라 jurisdiction 칸이다
    ({"제공기관": "경기도 성남시"}, [], {("jurisdiction", "경기도 성남시", "")}),
    ({"제공기관": "서울특별시교육청"}, [], {("jurisdiction", "서울특별시", "")}),
    ({"제공기관": "국토교통부"}, [], set()),
    # 선언: 전국이거나 이름 하나일 때만
    ({"공간범위": "대한민국 전국"}, [], {("declared", "전국", "")}),
    ({"공간범위": "경기도 수원시 장안구"}, [], {("declared", "경기도 수원시 장안구", "")}),
    ({"공간범위": "부산, 울산"}, [], set()),
    # 세종은 시도와 시군구가 같은 이름이라 한 지역(시도 행)으로 묶는다
    ({"제공기관": "세종특별자치시"}, [], {("jurisdiction", "세종특별자치시", "")}),
    ({"제공기관": "세종특별자치시교육청", "공간범위": "세종특별자치시"}, [],
     {("jurisdiction", "세종특별자치시", ""), ("declared", "세종특별자치시", "")}),
    # 개편 이름: 같은 끝 이름의 현행 행으로, 갈라진 구는 개편 구 전체를 상한으로
    ({"제공기관": "광주광역시 서구"}, [], {("jurisdiction", "전남광주통합특별시 서구", "29140")}),
    ({"공간범위": "전라남도 곡성군"}, [], {("declared", "전남광주통합특별시 곡성군", "46720")}),
    ({"제공기관": "인천광역시 중구"}, [], {("jurisdiction", name, "28110") for name in (
        "인천광역시 제물포구", "인천광역시 영종구", "인천광역시 서해구", "인천광역시 검단구")}),
    # 관측: 지역 열 값이 하나의 지역으로만 읽힐 때. 동명 시군구·시도 동명 약칭은 읽지 않는다
    ({}, [("시군구명", ["서울특별시 강남구", "경기도 수원시 장안구 정자동", "중구", "광주"])],
     {("observed", "서울특별시 강남구", ""), ("observed", "경기도 수원시", "")}),
    ({}, [("수량", ["서울특별시 강남구"])], set()),   # 지역 열이 아니다
    # 옛 이름과 현행 이름이 같은 행으로 모이면 한 칸이다(옛 코드가 달라도 같은 기본키)
    ({}, [("시군구명", ["전라남도 곡성군", "전남광주통합특별시 곡성군"])],
     {("observed", "전남광주통합특별시 곡성군", "46720")}),
    # 소관: 제공기관 표기가 지자체 이름(시·군·구·시도 이름 그대로)으로 시작하는 산하·소속 기관은 그 지자체다. 짧은 약칭·동명은 읽지 않는다
    ({"제공기관": "서울특별시서대문구도시관리공단"}, [], {("jurisdiction", "서울특별시 서대문구", "")}),
    ({"제공기관": "김해시도시개발공사"}, [], {("jurisdiction", "경상남도 김해시", "")}),
    ({"제공기관": "경기도교육청 경기도김포교육지원청"}, [], {("jurisdiction", "경기도", "")}),
    ({"제공기관": "중구시설관리공단"}, [], set()),
    ({"제공기관": "서울대학교병원"}, [], set()),
    # 관측: 개편 전후 두 행이 계보로 같은 현행 행이면 그 행(「곡성」은 전남광주통합특별시 곡성군), 여러 곳으로 갈리면 읽지 않는다
    ({}, [("시군구명", ["곡성", "담양군", "동구"])],
     {("observed", "전남광주통합특별시 곡성군", ""), ("observed", "전남광주통합특별시 담양군", "")}),
    # 관측: 한글 뒤 로마자 병기와 주소 앞 우편번호 머리표기는 뗀다
    ({}, [("시도명", ["서울Seoul", "경기도(Gyeonggi-do)", "Seoul"])],
     {("observed", "서울특별시", ""), ("observed", "경기도", "")}),
    ({}, [("소재지", ["(16488) 경기도 수원시 팔달구 인계로 170 (인계동)", "[08507] 서울 금천구 가산디지털1로 128"])],
     {("observed", "경기도 수원시", ""), ("observed", "서울특별시", "")}),
    # 세 칸은 서로 다른 근거로 함께 남는다(소관이 관측 밖이어도 지우지 않는다)
    ({"제공기관": "경기도 성남시", "공간범위": "경기도"}, [("시군구", ["경기도 수원시"])],
     {("jurisdiction", "경기도 성남시", ""), ("declared", "경기도", ""), ("observed", "경기도 수원시", "")}),
])
def test_region_scope_keeps_declared_observed_and_jurisdiction_apart(info, columns, expected):
    assert _map_names(_map_scope(info, columns)) == expected


def test_region_lineage_covers_every_former_row():
    from backend.catalog.coverage_regions import current_units, regions
    former = [row for row in regions() if "valid_until" in row]
    assert former and all(current_units(row) and all("valid_until" not in unit for unit in current_units(row))
                          for row in former)
    # 옛 시도는 하위 옛 시군구가 간 현행 행의 합이다
    assert {unit["code"] for unit in current_units(next(row for row in former if row["code"] == "29000"))} == {
        "12210", "12240", "12270", "12300", "12330"}


@pytest.mark.parametrize("columns,expected", [
    ([("기준일자", ["2020-01-01", "2020-03-01"])], {"start": "2020-01-01", "end": "2020-03-01", "unit": "day"}),
    ([("관측년월", ["202001", "202112"])], {"start": "2020-01-01", "end": "2021-12-31", "unit": "month"}),
    ([("기준연도", [2010.0, 2026.0])], {"start": "2010-01-01", "end": "2026-12-31", "unit": "year"}),  # 숫자 열의 최소·최대
    ([("기준일자", ["2020-03-01"])], None),                                # 한 값뿐인 열은 스냅샷 기준일일 수 있다
    ([("설립일자", ["2001-01-01", "2010-05-05"])], None),                  # 속성일은 관측 기간이 아니다
    ([("등록일자", ["2020-01-01", "2021-02-02"])], None),                  # 자료 이력
    ([("연도", ["2019", "2021"])], None),                                  # 역할을 확인하지 못한 날짜 열
    ([], None),
])
def test_region_scope_period_needs_a_confirmed_observation_column(columns, expected):
    assert _map_scope({}, columns)["period"] == expected


def _map_db(tmp_path, docs):
    from backend.catalog.coverage_map import write_map
    from backend.core.metadata_store import write_metadata
    rows = [{"api_id": api_id, "source": "fileData_csv", "source_checksum": "c" + api_id, "title": "문서 " + api_id,
             "region_scope": scope} for api_id, scope in docs.items()]
    path = tmp_path / "metadata.sqlite3"
    write_metadata(path, rows, derived=lambda conn: write_map(conn, rows))
    return path


def test_coverage_map_lookup_is_a_closed_partition_that_separates_jurisdiction_from_cover(tmp_path):
    from backend.catalog.coverage_map import lookup
    path = _map_db(tmp_path, {
        "a": _map_scope({}, [("시군구", ["경기도 수원시"])]),                  # 관측 = 그 지역
        "b": _map_scope({"공간범위": "경기도 수원시 장안구"}),                   # 선언 = 하위 지역
        "c": _map_scope({"제공기관": "경기도 수원시"}),                         # 소관만: 덮음이 아니다
        "d": _map_scope({"제공기관": "경기도"}),                                # 소관이 상위
        "e": _map_scope({"공간범위": "전국"}),
        "f": _map_scope({"공간범위": "경기도"}),
        "g": _map_scope({"제공기관": "경기도 성남시"}),                         # 상한이 다른 가지
        "h": _map_scope({}, [("시군구", ["경기도 성남시"])]),                    # 다른 지역 관측은 하한이라 배제 근거가 아니다
        "i": _map_scope({}),
    })
    found = lookup(path, "41110", "sigungu")
    assert [(row["api_id"], row["relation"], row["via"]) for row in found["confirmed"]] == [
        ("a", "exact", ["observed"]), ("b", "inside", ["declared"])]
    assert [(row["api_id"], row["relation"]) for row in found["jurisdiction"]] == [("c", "exact")]
    assert found["ancestor"] == {"nation": 1, "declared_or_observed": 1, "jurisdiction": 1}
    assert (found["other_regions"], found["unknown"], found["population"]) == (1, 2, 9)
    assert len(found["confirmed"]) + len(found["jurisdiction"]) + sum(found["ancestor"].values()) \
        + found["other_regions"] + found["unknown"] == found["population"]
    assert found["map"]["complete"] is True
    # 시도 질의: 하위 지역 근거도 그 시도의 문서다
    province = lookup(path, "41000", "sido")
    assert {row["api_id"] for row in province["confirmed"]} == {"a", "b", "f", "h"}
    assert {row["api_id"] for row in province["jurisdiction"]} == {"c", "d", "g"} and province["unknown"] == 1


def test_coverage_map_lookup_follows_renames_and_treats_sejong_as_one_region(tmp_path):
    from backend.catalog.coverage_map import lookup
    path = _map_db(tmp_path, {
        "gwangju": _map_scope({"제공기관": "광주광역시 서구"}),
        "sejong": _map_scope({"제공기관": "세종특별자치시교육청"}),
    })
    assert [row["api_id"] for row in lookup(path, "12240", "sigungu")["jurisdiction"]] == ["gwangju"]
    old = lookup(path, "29140", "sigungu")      # 옛 코드로 물어도 같은 현행 행으로 이어진다
    assert [row["api_id"] for row in old["jurisdiction"]] == ["gwangju"] and old["region"]["former"] == "29140"
    for code, unit in (("36000", "sido"), ("36110", "sigungu")):
        assert [row["api_id"] for row in lookup(path, code, unit)["jurisdiction"]] == ["sejong"]
    with pytest.raises(ValueError):
        lookup(path, "41110", "sido")


def test_coverage_map_is_bound_to_the_index_generation(tmp_path):
    import sqlite3
    from backend.catalog.coverage_map import lookup
    path = _map_db(tmp_path, {"a": _map_scope({"제공기관": "경기도 수원시"})})
    assert lookup(path, "41110", "sigungu")["map"]["complete"] is True
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE documents SET source_checksum='changed'")
    found = lookup(path, "41110", "sigungu")
    assert found["map"]["complete"] is False and found["map"]["reasons"] == ["generation_mismatch"]
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE coverage_map_meta")
    assert lookup(path, "41110", "sigungu")["map"]["reasons"] == ["map_missing"]


# --------------------------------------------------------------------------- 지역 목록(region_inventory)
# 서버는 「없음」을 판정하지 않는다. 닫힌 목록(확인·소관)과 수를 그대로 낸다. 모호한 지역·어긋난 지도에서는 낸 것이 없다.

def _inventory_db(tmp_path, count=5):
    scopes = {f"n{i}": _map_scope({"공간범위": "경기도 수원시"}) for i in range(count)}
    scopes.update({"jur": _map_scope({"제공기관": "경기도 수원시"}), "up": _map_scope({"공간범위": "경기도"}),
                   "nat": _map_scope({"공간범위": "전국"}), "far": _map_scope({"공간범위": "부산광역시"}), "none": _map_scope({})})
    return _map_db(tmp_path, scopes)


def test_region_inventory_gives_the_closed_confirmed_and_jurisdiction_lists(tmp_path):
    from backend.catalog.region_inventory import region_inventory
    path = _inventory_db(tmp_path)
    found = region_inventory("수원시 현황", ["수원시"], path)
    assert found["region"] == {"code": "41110", "name": "경기도 수원시", "unit": "sigungu"}
    assert found["map"]["complete"] is True
    assert found["counts"] == {"confirmed": 5, "jurisdiction": 1, "parent_region": 1, "nation": 1,
                               "other_regions": 1, "unknown_scope": 1}
    assert [row["service_id"] for row in found["documents"]["confirmed"]] == [f"fileData_csv:n{i}" for i in range(5)]
    assert found["documents"]["jurisdiction"] == [{"service_id": "fileData_csv:jur", "doc_type": "fileData_csv", "relation": "exact",
                                                   "basis": ["jurisdiction"], "position": 5, "name": "문서 jur"}]
    assert found["order"] == "service_id" and "bands" not in found        # 관련도를 주지 않으면 service_id 순
    assert found["documents"]["confirmed"][0]["basis"] == ["declared"] and found["documents"]["confirmed"][0]["name"] == "문서 n0"
    assert found["parent"] == {"code": "41000", "name": "경기도", "count": 1}
    assert (found["truncated"], found["next_offset"]) == (False, None)
    # 계수 합이 수집한 문서 수와 같다(닫힌 분할이다)
    assert sum(found["counts"][key] for key in ("confirmed", "jurisdiction", "parent_region", "nation",
                                                "other_regions", "unknown_scope")) == 10


@pytest.mark.parametrize("words", [[], ["중구"], ["광주"], ["없는곳"]])
def test_region_inventory_is_silent_when_the_region_is_not_one_unique_current_area(tmp_path, words):
    from backend.catalog.region_inventory import region_inventory
    assert region_inventory(" ".join(words), words, _inventory_db(tmp_path)) is None


def test_region_inventory_paging_is_deterministic_and_never_cut_by_rank(tmp_path):
    from backend.catalog.region_inventory import region_inventory
    path = _inventory_db(tmp_path)
    whole = region_inventory("수원시 현황", ["수원시"], path)
    flat = [row["service_id"] for kind in ("confirmed", "jurisdiction") for row in whole["documents"][kind]]
    seen, offset = [], 0
    while offset is not None:
        page = region_inventory("수원시 현황", ["수원시"], path, offset=offset, limit=2)
        assert page == region_inventory("수원시 현황", ["수원시"], path, offset=offset, limit=2)
        assert page["counts"] == whole["counts"] and page["offset"] == offset
        seen += [row["service_id"] for kind in ("confirmed", "jurisdiction") for row in page["documents"][kind]]
        assert page["truncated"] is (page["next_offset"] is not None)
        offset = page["next_offset"]
    assert seen == flat and len(flat) == 6
    past = region_inventory("수원시 현황", ["수원시"], path, offset=99)
    assert past["documents"] == {"confirmed": [], "jurisdiction": []} and past["next_offset"] is None


def _fake_relevance(table, calls=None, reference=0.5):
    def relevance(query, api_ids):
        if calls is not None:
            calls.append(list(api_ids))
        return {"reference": reference, "documents": {api_id: table.get(api_id, {"score": 0.0, "coverage": 0.0}) for api_id in api_ids}}
    return relevance


def _by_position(found):
    return sorted((row for kind in ("confirmed", "jurisdiction") for row in found["documents"][kind]), key=lambda row: row["position"])


RELEVANCE = {"n3": {"score": 5.0, "coverage": 0.9}, "n1": {"score": 3.0, "coverage": 0.6}, "jur": {"score": 2.0, "coverage": 0.3},
             "n4": {"score": 1.0, "coverage": 0.2}}


def test_region_inventory_orders_by_query_relevance_and_never_changes_the_set(tmp_path):
    from backend.catalog.region_inventory import region_inventory
    path = _inventory_db(tmp_path)
    plain = region_inventory("수원시 현황", ["수원시"], path)
    found = region_inventory("수원시 현황", ["수원시"], path, relevance=_fake_relevance(RELEVANCE))
    # 집합·수·완전성은 같고 순서만 다르다. 구간 안은 점수, 같은 구간·점수는 service_id 순
    assert {key: found[key] for key in ("counts", "map", "truncated", "next_offset", "parent")} == {
        key: plain[key] for key in ("counts", "map", "truncated", "next_offset", "parent")}
    assert {row["service_id"] for row in _by_position(found)} == {row["service_id"] for row in _by_position(plain)}
    assert [(row["service_id"][len("fileData_csv:"):], row["relevance_band"]) for row in _by_position(found)] == [
        ("n3", "high"), ("n1", "high"), ("jur", "low"), ("n4", "low"), ("n0", "none"), ("n2", "none")]
    assert [row["position"] for row in _by_position(found)] == list(range(6))
    assert found["order"] == "relevance" and found["bands"] == {"high": 2, "low": 2, "none": 2}
    assert sum(found["bands"].values()) == found["counts"]["confirmed"] + found["counts"]["jurisdiction"]
    # 소관 문서도 같은 한 줄에서 섞여 정렬된다(종류가 순서를 정하지 않는다)
    assert [row["basis"] for row in _by_position(found)][2] == ["jurisdiction"]
    # high의 눈금(reference)은 수집 자료 전체 검색 상위 문서의 coverage다. 눈금을 못 잡으면(0) 낱말만으로는 high가 없다
    scaleless = region_inventory("수원시 현황", ["수원시"], path, relevance=_fake_relevance(RELEVANCE, reference=0.0))
    assert scaleless["bands"] == {"high": 0, "low": 4, "none": 2}
    assert region_inventory("수원시 현황", ["수원시"], path, relevance=_fake_relevance(RELEVANCE, reference=0.25))["bands"] == {"high": 3, "low": 1, "none": 2}
    # 같은 검색이 이미 뽑은 후보(strong)는 낱말이 안 걸려도 high의 맨 앞이다
    strong = region_inventory("수원시 현황", ["수원시"], path, relevance=_fake_relevance(RELEVANCE), strong={"fileData_csv:n2"})
    assert [(row["service_id"][-2:], row["relevance_band"]) for row in _by_position(strong)][:3] == [("n2", "high"), ("n3", "high"), ("n1", "high")]
    assert strong["bands"] == {"high": 3, "low": 2, "none": 1}


def test_region_inventory_relevance_order_is_deterministic_across_pages_and_falls_back_to_service_id(tmp_path):
    from backend.catalog.region_inventory import region_inventory
    path = _inventory_db(tmp_path)
    kwargs = {"relevance": _fake_relevance(RELEVANCE)}
    whole = [row["service_id"] for row in _by_position(region_inventory("수원시 현황", ["수원시"], path, **kwargs))]
    seen, offset = [], 0
    while offset is not None:
        page = region_inventory("수원시 현황", ["수원시"], path, offset=offset, limit=2, **kwargs)
        assert page == region_inventory("수원시 현황", ["수원시"], path, offset=offset, limit=2, **kwargs)
        assert page["bands"] == {"high": 2, "low": 2, "none": 2} and page["offset"] == offset
        seen += [row["service_id"] for row in _by_position(page)]
        offset = page["next_offset"]
    assert seen == whole and len(whole) == 6
    # 비교할 주제 낱말이 없거나(None) 계산이 실패하면 관련도를 주장하지 않고 service_id 순이다
    def failing(query, api_ids):
        raise RuntimeError("no index")
    for relevance in (lambda query, api_ids: None, failing):
        found = region_inventory("수원시 현황", ["수원시"], path, relevance=relevance)
        assert found["order"] == "service_id" and "bands" not in found
        assert all("relevance_band" not in row for row in _by_position(found))
    # 시도 요약은 문서를 내지 않으므로 관련도를 계산하지 않는다
    calls = []
    summary = region_inventory("경기도 병원", ["경기도"], path, relevance=_fake_relevance({}, calls))
    assert calls == [] and "order" not in summary and "bands" not in summary


def test_region_inventory_gives_only_incompleteness_when_the_map_is_off_the_index(tmp_path):
    import sqlite3
    from backend.catalog.region_inventory import region_inventory
    path = _inventory_db(tmp_path)
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE documents SET source_checksum='changed'")
    found = region_inventory("수원시 현황", ["수원시"], path)
    assert found["map"]["complete"] is False and found["map"]["reasons"] == ["generation_mismatch"]
    assert not {"counts", "documents", "parent"} & set(found)
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE coverage_map_meta")
    assert region_inventory("수원시 현황", ["수원시"], path) is None      # 지도가 없으면 내지 않는다


def test_region_inventory_narrows_by_doc_type_without_touching_other_counts(tmp_path):
    from backend.catalog.region_inventory import region_inventory
    path = _inventory_db(tmp_path)
    assert region_inventory("수원시 현황", ["수원시"], path, sources=["openapi_new"])["counts"]["confirmed"] == 0
    assert region_inventory("수원시 현황", ["수원시"], path, sources=["fileData_csv"])["counts"]["unknown_scope"] == 1


def test_coverage_map_lookup_carries_observed_period_and_a_cached_generation_follows_changes(tmp_path):
    import sqlite3
    from backend.catalog.coverage_map import lookup
    period = _map_scope({"공간범위": "경기도 수원시"}, [("기준일자", ["2020-01-01", "2020-03-01"])])
    path = _map_db(tmp_path, {"a": period, "b": _map_scope({"공간범위": "경기도 수원시"})})
    rows = {row["api_id"]: row for row in lookup(path, "41110", "sigungu")["confirmed"]}
    assert rows["a"]["period"] == {"start": "2020-01-01", "end": "2020-03-01", "unit": "day"} and "period" not in rows["b"]
    assert lookup(path, "41110", "sigungu", cache=True) == lookup(path, "41110", "sigungu")
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE documents SET source_checksum='changed'")
    assert lookup(path, "41110", "sigungu", cache=True)["map"]["reasons"] == ["generation_mismatch"]


def test_enrichment_results_are_read_narrowly_and_a_missing_file_is_inactive(tmp_path):
    import json
    from backend.catalog.enrichment_results import read_results, results_path
    assert read_results(tmp_path, "period") == {}
    path = results_path(tmp_path, "period")
    path.parent.mkdir(parents=True)
    lines = [{"item_id": "t1", "status": "failed", "reason": "timeout", "values": []},
             {"item_id": "t1", "status": "ok", "values": [{"start": "2010", "end": 2020, "nested": {"x": 1}, "flag": True}], "extra": 1},
             {"item_id": "t2", "status": "no_data", "values": []}, {"item_id": "t3", "status": "mystery"}, ["not a row"]]
    text = "\n".join(json.dumps(line) for line in lines)
    path.write_text(text + '\n{"item_id": "t4", "sta', encoding="utf-8")
    assert read_results(tmp_path, "period") == {"t1": {"status": "ok", "values": [{"start": "2010", "end": 2020}]},
                                                "t2": {"status": "no_data", "values": []}}


@pytest.mark.parametrize("values,expected", [
    # 값 모양만 본다: 시점 둘(연·연월·연월일·연 n/m)과 시점이 아닌 짧은 문자열 하나 이하(주기). 필드 이름·순서는 보지 않는다
    ([{"a": "년", "b": "2015", "c": "2023"}], [{"cycle": "년", "start": "2015", "end": "2023"}]),
    ([{"x": "2023", "cycle": "년", "y": "2015"}], [{"cycle": "년", "start": "2015", "end": "2023"}]),
    ([{"a": "월", "b": "2012.07", "c": "2026.10"}, {"a": "분기", "b": "1970 1/4", "c": "2026 3/4"},
      {"a": "반기", "b": "2017 1/2", "c": "2024 2/2"}, {"a": "일", "b": "19970101", "c": "20251231"}],
     [{"cycle": "월", "start": "2012.07", "end": "2026.10"}, {"cycle": "분기", "start": "1970 1/4", "end": "2026 3/4"},
      {"cycle": "반기", "start": "2017 1/2", "end": "2024 2/2"}, {"cycle": "일", "start": "19970101", "end": "20251231"}]),
    ([{"from": 2010, "to": 2020}], [{"start": "2010", "end": "2020"}]),
    # 기간이 아닌 모양: 시점 하나·셋, 시점 아닌 값이 둘 이상·숫자, 범위 밖 숫자, 없는 달·분기, 한 행이라도 아니면 전체가 아니다
    ([{"a": "2015"}], None), ([{"a": "2015", "b": "2016", "c": "2017"}], None), ([{"a": "2015", "b": "2023", "c": "x", "d": "y"}], None),
    ([{"a": "2015", "b": "2023", "c": 12}], None), ([{"count": "1500", "other": "2020"}], None), ([{"a": "2015.13", "b": "2023"}], None),
    ([{"a": "2020 5/4", "b": "2023"}], None), ([{"a": "2015", "b": "2023"}, {"a": "x", "b": "y"}], None), ([], None),
])
def test_period_shape_is_read_from_values_not_field_names(values, expected):
    from backend.catalog.enrichment_results import period_rows
    assert period_rows(values) == expected


@pytest.mark.parametrize("periods,request_span,expected", [
    ([("2015", "2023")], ("2025-01-01", "2025-12-31"), "ends_before"),
    ([("2015", "2023")], ("2023-01-01", "2023-12-31"), "covers"),
    ([("2015", "2023")], ("2010-01-01", "2012-12-31"), "starts_after"),
    ([("2015", "2023")], ("2022-01-01", "2024-12-31"), "partial"),            # 일부만 겹침
    ([("2015.01", "2026.10")], ("2026-12-01", "2026-12-31"), "ends_before"),   # 연월 끝은 그 달 말일
    ([("2015.01", "2026.10")], ("2026-10-01", "2026-10-31"), "covers"),
    ([("2020 1/4", "2025 3/4")], ("2025-10-01", "2025-12-31"), "ends_before"),  # 분기 끝은 그 분기 말일
    ([("2015", "2020"), ("2027", "2030")], ("2025-01-01", "2025-12-31"), "unknown"),
    ([("2015", "2020"), ("2015.01", "2026.10")], ("2025-01-01", "2025-12-31"), "covers"),
    ([("2015", "2020"), ("2015.01", "2016.12")], ("2025-01-01", "2025-12-31"), "ends_before"),
    ([], ("2025-01-01", "2025-12-31"), "unknown"), (None, ("2025-01-01", "2025-12-31"), "unknown"),
])
def test_period_fit_compares_request_with_each_period_row(periods, request_span, expected):
    from backend.catalog.enrichment_results import fit
    rows = None if periods is None else [{"start": a, "end": b} for a, b in periods]
    assert fit(rows, {"start": request_span[0], "end": request_span[1]}) == expected


@pytest.mark.parametrize("query,words,expected", [
    # 가장 구체적인 지역: 시도와 시군구를 함께 말하면 시군구다. 검색의 이름 목록에 없는 시군구도 표에서 잡는다
    ("대구 달성군에 있는 재활용품", ["대구", "달성군"], "대구광역시 달성군"),
    ("대구 재활용품", ["대구"], "대구광역시"),
    ("경기 수원시 병원", ["경기", "수원시"], "경기도 수원시"),
    # 개편 전 이름은 계보로 현행에 잇는다(시도 이름이 바뀌어도 시군구가 유일하면 막지 않는다)
    ("전남 곡성군에서 임신", ["전남", "곡성군"], "전라남도 곡성군"),
    ("전남광주통합특별시 곡성군", ["전남광주통합특별시", "곡성군"], "전남광주통합특별시 곡성군"),
    # 시도와 시군구의 조합이 이름으로도 계보로도 맞지 않으면 정하지 않는다
    ("경북 곡성군에서", ["경북", "곡성군"], None),
    ("서울 수원시 병원", ["서울", "수원시"], None),
    # 동명·시도만 겹치는 모호한 이름은 정하지 않는다
    ("광주 병원", ["광주"], None),
    ("중구 병원", ["중구"], None),
])
def test_inventory_region_prefers_the_most_specific_area_and_follows_renames(query, words, expected):
    from backend.catalog.coverage_regions import inventory_region
    row = inventory_region(words)
    assert (row["full_name"] if row else None) == expected


def test_every_district_name_in_the_region_table_is_read_as_a_place_in_a_query():
    """검색이 읽는 시군구 이름은 행정구역 표의 시군구 전부(옛 이름 포함)다. 조사가 붙어도, 일반 낱말과 겹치는 줄기여도 지역이다."""
    from backend.catalog.coverage_regions import regions
    from backend.search.relevance import QueryRelevance, _split_place
    # 세종특별자치시처럼 시도와 이름이 같은 행은 시군구가 아니다
    names = {row["name"] for row in regions() if row["level"] == "sigungu" and row["name"][-1] in "시군구" and row["full_name"] != row["name"]}
    assert len(names) >= 240          # 표의 시군구는 현행 269(이름 중복 제외 248)와 옛 이름이다
    assert [name for name in names if _split_place(name + "에서")[0] != name] == []
    # 이름 목록에 줄기가 없던 시군구(일반 낱말과 겹치는 줄기)도 시도와 함께 말하면 그 지역 낱말로 읽힌다
    for query, expected in [("대구 달성군에 있는 재활용품", ["대구", "달성군"]), ("충남 예산군에서 주차장", ["충남", "예산군"]),
                            ("경기 수원시 장안구 병원", ["경기", "수원시", "장안구"]), ("경남 창원시 마산합포구 시설", ["경남", "창원시", "마산합포구"])]:
        assert QueryRelevance(query, []).region_words == expected, query


def test_region_inventory_names_the_current_area_for_a_pre_reform_name(tmp_path):
    from backend.catalog.region_inventory import region_inventory
    path = _map_db(tmp_path, {"old": _map_scope({"공간범위": "전라남도 곡성군"}), "far": _map_scope({"공간범위": "부산광역시"})})
    found = region_inventory("전남 곡성군에서 임신", ["전남", "곡성군"], path)
    assert found["region"]["name"] == "전남광주통합특별시 곡성군" and found["region"]["former_name"] == "전라남도 곡성군"
    assert found["region"]["code"] == "12720"
    assert [row["service_id"] for row in found["documents"]["confirmed"]] == ["fileData_csv:old"]


def test_region_inventory_for_a_province_gives_counts_and_children_and_lists_documents_only_when_asked(tmp_path):
    from backend.catalog.region_inventory import region_inventory
    path = _map_db(tmp_path, {
        "a": _map_scope({"공간범위": "경기도 수원시"}), "b": _map_scope({"공간범위": "경기도 수원시 장안구"}),
        "c": _map_scope({"공간범위": "경기도 성남시"}), "d": _map_scope({}, [("시군구", ["경기도 수원시", "경기도 성남시"])]),
        "e": _map_scope({"공간범위": "경기도"}), "f": _map_scope({"제공기관": "경기도 성남시"}), "g": _map_scope({"공간범위": "부산광역시"})})
    summary = region_inventory("경기도 병원", ["경기도"], path)
    assert summary["region"]["unit"] == "sido" and summary["documents_listed"] is False
    assert summary["documents"] == {"confirmed": [], "jurisdiction": []}
    assert (summary["truncated"], summary["next_offset"]) == (True, 0)
    assert summary["counts"]["confirmed"] == 5 and summary["counts"]["jurisdiction"] == 1
    children = {child["name"]: (child["confirmed"], child["jurisdiction"]) for child in summary["children"]}
    # 하위 구는 시군구에 들고, 한 문서가 여러 시군구를 가리키면 각각에 센다. 시도 자체만 가리킨 문서는 따로 센다
    assert children["수원시"] == (3, 0) and children["성남시"] == (2, 1) and len(children) == 31
    assert summary["sido_level_only"] == 1
    listed = region_inventory("경기도 병원", ["경기도"], path, offset=0)
    assert listed["documents_listed"] is True and len(listed["documents"]["confirmed"]) == 5
    assert "children" in listed and all("children" not in row for row in listed["documents"]["confirmed"])
    # 시군구 질의는 그대로 첫 쪽부터 목록을 준다
    assert region_inventory("수원시 현황", ["수원시"], path)["documents_listed"] is True


def test_a_pre_reform_province_scope_is_ancestor_evidence_for_a_district_not_a_cover(tmp_path):
    from backend.catalog.region_inventory import region_inventory
    path = _map_db(tmp_path, {"province": _map_scope({"공간범위": "전라남도"}), "district": _map_scope({"공간범위": "전라남도 곡성군"}),
                              "provider": _map_scope({"제공기관": "전라남도"})})
    found = region_inventory("전남 곡성군에서 임신", ["전남", "곡성군"], path)
    assert [row["service_id"] for row in found["documents"]["confirmed"]] == ["fileData_csv:district"]
    assert found["documents"]["jurisdiction"] == [] and found["counts"]["parent_region"] == 2    # 시도 단위 선언·소관은 상위 지역
    # 옛 시도로 물으면 그 시도 문서는 그대로 덮음이다
    province = region_inventory("전남 병원", ["전남"], path, offset=0)
    assert {row["service_id"] for row in province["documents"]["confirmed"]} >= {"fileData_csv:province", "fileData_csv:district"}


@pytest.mark.parametrize("argument,query,expected", [
    ("2025", "통계", ("2025-01-01", "2025-12-31", "year")),
    ("2023~2025", "통계", ("2023-01-01", "2025-12-31", "year")),
    ("2025-03", "통계", ("2025-03-01", "2025-03-31", "month")),
    ("2025Q1", "통계", ("2025-01-01", "2025-03-31", "quarter")),
    ("2025-Q3", "통계", ("2025-07-01", "2025-09-30", "quarter")),
    ("2025H2", "통계", ("2025-07-01", "2025-12-31", "half")),
    ("2025 1분기", "통계", ("2025-01-01", "2025-03-31", "quarter")),
    ("2024Q4~2025Q2", "통계", ("2024-10-01", "2025-06-30", "quarter")),
    ("2025H1~2024H2", "2019년 통계", ("2019-01-01", "2019-12-31", "year")),
    ("2025Q5", "통계", None),
    ("202503", "통계", ("2025-03-01", "2025-03-31", "month")),
    ("2024-01~2025-06", "통계", ("2024-01-01", "2025-06-30", "month")),
    ("2025", "2019년 통계", ("2025-01-01", "2025-12-31", "year")),     # 인자가 질의 문자열의 기간보다 앞선다
    (None, "2019년 통계", ("2019-01-01", "2019-12-31", "year")),       # 인자 없음은 현행과 같다
    ("", "2019년 통계", ("2019-01-01", "2019-12-31", "year")),
    ("2025~2023", "2019년 통계", ("2019-01-01", "2019-12-31", "year")),  # 읽히지 않는 인자는 질의 해석으로 넘어간다
    ("2025-13", "통계", None),
    ("작년", "통계", None),
])
def test_period_argument_takes_precedence_over_the_query_text(argument, query, expected):
    from backend.catalog.scope_eligibility import requested_scope
    found = requested_scope(query, [], argument)["period"]
    if expected is None:
        assert found is None
    else:
        assert (found["start"], found["end"], found["precision"]) == expected


@pytest.mark.parametrize("periods,request_span,facts", [
    # 일부만 덮는 표는 partial과 덮는 끝(covered_until)·시작(covered_from)을 싣는다
    ([("년", "2015", "2023")], (("2022-01-01", "2024-12-31", "year")), ("partial", {"covered_until": "2023"})),
    ([("년", "2024", "2030")], (("2023-01-01", "2025-12-31", "year")), ("partial", {"covered_from": "2024"})),
    ([("분기", "2020 1/4", "2025 3/4")], (("2025-01-01", "2025-12-31", "year")), ("partial", {"covered_until": "2025 3/4"})),
    ([("월", "2015.01", "2026.10")], (("2026-09-01", "2026-12-31", "month")), ("partial", {"covered_until": "2026.10"})),
    # 반대 사례: 모두 덮으면 covers, 모두 밖이면 ends_before·starts_after, 이어 붙여야 덮으면 판정 불가
    ([("년", "2015", "2026")], (("2022-01-01", "2024-12-31", "year")), ("covers", {})),
    ([("년", "2015", "2020")], (("2022-01-01", "2024-12-31", "year")), ("ends_before", {})),
    ([("년", "2020", "2022"), ("년", "2023", "2026")], (("2022-01-01", "2023-12-31", "year")), ("unknown", {})),
    # 표 주기가 요청 단위보다 굵으면(연 주기 표에 분기·월 요청) 기간이 맞아도 coarser_cycle
    ([("년", "2015", "2023")], (("2023-07-01", "2023-09-30", "quarter")), ("coarser_cycle", {})),
    ([("년", "2015", "2023")], (("2023-05-01", "2023-05-31", "month")), ("coarser_cycle", {})),
    ([("분기", "2020 1/4", "2025 3/4")], (("2023-05-01", "2023-05-31", "month")), ("coarser_cycle", {})),
    ([("반기", "2017 1/2", "2024 2/2")], (("2023-01-01", "2023-03-31", "quarter")), ("coarser_cycle", {})),
    ([("5년", "2010", "2020")], (("2020-01-01", "2020-03-31", "quarter")), ("coarser_cycle", {})),
    # 같거나 더 잔 주기는 덮는다
    ([("월", "2015.01", "2026.10")], (("2023-07-01", "2023-09-30", "quarter")), ("covers", {})),
    ([("분기", "2020 1/4", "2025 3/4")], (("2023-07-01", "2023-09-30", "quarter")), ("covers", {})),
    ([("분기", "2020 1/4", "2025 3/4")], (("2023-01-01", "2023-06-30", "half")), ("covers", {})),
    ([("일", "20150101", "20251231")], (("2023-05-01", "2023-05-31", "month")), ("covers", {})),
    ([("년", "2015", "2023")], (("2023-01-01", "2023-12-31", "year")), ("covers", {})),
    ([("2년", "2015", "2023")], (("2023-01-01", "2023-12-31", "year")), ("covers", {})),
    # 기간이 밖이면 주기와 상관없이 밖이다. 굵은 행과 잔 행이 섞이면 잔 행으로 본다
    ([("년", "2015", "2020")], (("2023-07-01", "2023-09-30", "quarter")), ("ends_before", {})),
    ([("년", "2015", "2026"), ("월", "2015.01", "2026.10")], (("2023-07-01", "2023-09-30", "quarter")), ("covers", {})),
    # 주기를 모르면 연 요청은 기간대로, 더 잔 요청은 판정 불가. 표기가 비면 끝 시점 모양이 년보다 잘 때만 단위로 쓴다
    ([("부정기", "2015", "2023")], (("2023-01-01", "2023-12-31", "year")), ("covers", {})),
    ([("부정기", "2015", "2023")], (("2023-07-01", "2023-09-30", "quarter")), ("unknown", {})),
    ([("", "2015", "2023")], (("2023-07-01", "2023-09-30", "quarter")), ("unknown", {})),
    ([("", "2015.01", "2026.10")], (("2023-07-01", "2023-09-30", "quarter")), ("covers", {})),
])
def test_period_fit_facts_judge_range_and_cycle_unit_explicitly(periods, request_span, facts):
    from backend.catalog.enrichment_results import fit_facts
    rows = [{"cycle": cycle, "start": start, "end": end} if cycle else {"start": start, "end": end} for cycle, start, end in periods]
    start, end, precision = request_span
    assert fit_facts(rows, {"start": start, "end": end, "precision": precision}) == facts
    # 정밀도가 없는 요청(옛 호출)은 주기를 보지 않는다
    assert fit_facts(rows, {"start": start, "end": end})[0] in ("covers", "partial", "ends_before", "starts_after", "unknown")


@pytest.mark.parametrize("names,provinces,localities", [
    (["지역통계", "경상남도", "경상남도김해시기본통계"], {"경남"}, {"김해시"}),
    (["지역통계", "경기도", "광주시기본통계"], {"경기"}, {"광주시"}),
    (["대구광역시", "대구광역시사회조사", "동구"], {"대구"}, {"동구"}),
    (["전남광주통합특별시", "전라남도", "전라남도순천시기본통계"], {"전남", "광주"}, {"순천시"}),
    (["서울특별시", "서울특별시청년통계"], {"서울"}, set()),
    # 반대: 마디 가운데나 분류 이름 속 지역 낱말·시군구 단위 표시는 발행 지역이 아니다
    (["경제일반ㆍ경기", "경기종합지수"], set(), set()),
    (["인구", "국내인구이동통계"], set(), set()),
    (["시군구", "시도·시군구별 징수실적"], set(), set()),
])
def test_path_regions_reads_only_the_region_a_path_node_starts_with(names, provinces, localities):
    from backend.search.relevance import path_regions
    assert path_regions(names) == (provinces, localities)


@pytest.mark.parametrize("query,provinces,localities,expected", [
    ("수원시 인구", {"경기"}, set(), False),
    ("수원시 인구", {"경남"}, {"창원시"}, True),
    ("수원시 인구", set(), {"성남시"}, True),
    ("경기도 인구", {"경기"}, {"성남시"}, False),
    ("경기도 인구", {"경남"}, set(), True),
    ("인구 현황", {"경남"}, {"창원시"}, False),
    ("수원시 인구", set(), set(), False),
])
def test_query_region_conflicts_only_with_a_named_other_region(query, provinces, localities, expected):
    from backend.search.relevance import QueryRelevance
    assert QueryRelevance(query, []).conflicts_with(provinces, localities) is expected
