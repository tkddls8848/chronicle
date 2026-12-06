from backend.relations.extractor import derive_relations, signature_from_detail


def _semantic_detail(service_id, request, response, url="https://apis.data.go.kr/x/op"):
    return {
        "service_id": service_id, "provider_agency_name": "", "category": "",
        "endpoints": [{"url": url}],
        "request_fields": request, "response_fields": response,
    }


LISTING = _semantic_detail(
    "openapi_new:1",
    [{"name": "pageNo", "semantic": {"kind": "paging"}}, {"name": "basDt", "semantic": {"kind": "period"}}],
    [{"name": "hpid", "semantic": {"kind": "identifier"}}, {"name": "dutyName"},
     {"name": "sggCd", "semantic": {"kind": "region", "code_system": "bjd10"}}],
)
DETAIL = _semantic_detail(
    "openapi_new:2",
    [{"name": "HPID", "required": True}, {"name": "dutyName", "required": True},
     {"name": "basDt", "required": True, "semantic": {"kind": "period"}},
     {"name": "LAWD_CD", "required": True, "semantic": {"kind": "region", "code_system": "sigungu5"}}],
    [],
)


def test_paging_and_period_parameters_are_not_evidence():
    sig = signature_from_detail(LISTING)
    assert sig["request_params"] == {}
    assert sig["host"] == "apis.data.go.kr"


def test_region_codes_link_across_names_with_the_transform():
    [chain] = derive_relations([signature_from_detail(LISTING), signature_from_detail(DETAIL)], types={"io-chain"})
    assert chain["source"] == "openapi_new:1" and chain["target"] == "openapi_new:2"
    assert "응답 sggCd(법정동 코드 10자리) → 요청 LAWD_CD(시군구 코드 5자리, 앞 5자리)" in chain["evidence"]
    assert "응답 dutyName → 요청 dutyName" in chain["evidence"]


def test_batch_chains_only_identifiers_into_required_non_condition_inputs():
    [chain] = derive_relations(
        [signature_from_detail(LISTING), signature_from_detail(DETAIL)], types={"io-chain"}, batch=True)
    assert chain["evidence"] == ["응답 hpid → 요청 HPID"]
