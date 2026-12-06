"""검색 품질의 대표 질의와 순위 계약."""

import pytest

from backend.search.ranking import rank_candidates


def _doc(api_id, title, provider, description=""):
    return {
        "api_id": api_id, "source": "openapi_link", "title": title,
        "provider": provider, "description": description, "score": 0.8,
    }


def _rank(query, records, channel):
    return rank_candidates(
        query=query, top_k=3, use_vector=channel != "lexical",
        vector_search=lambda q, k: records if channel != "lexical" else [],
        lexical_search=lambda q, k: records if channel != "vector" else [],
        detail_available=lambda sid: True,
    ).results


def test_vector_only_semantic_match_survives_without_literal_subject():
    record = _doc("15073861", "한국환경공단_에어코리아_대기오염정보", "한국환경공단")
    assert _rank("미세먼지 조회", [record], "vector") == [dict(record, match_channels=["vector"])]


def _rank_k(query, vector, lexical, top_k=5, seen=None):
    def lexical_search(q, k):
        if seen is not None:
            seen.append(q)
        return lexical(q)[:k]

    return [
        record["api_id"] for record in rank_candidates(
            query=query, top_k=top_k, use_vector=True,
            vector_search=lambda q, k: vector(q)[:k], lexical_search=lexical_search,
            detail_available=lambda sid: True,
        ).results
    ]


def test_region_filter_runs_before_candidate_cut():
    """지역이 충돌하는 후보가 채널 앞자리를 다 채워도 그 뒤의 문서로 결과를 채운다."""
    junk = [_doc(str(16000000 + i), f"부산광역시 서구_시설{i}", "부산광역시 서구") for i in range(30)]
    right = _doc("15154973", "행정안전부_대기오염물질배출시설 조회", "행정안전부", "배출시설")
    ids = _rank_k("인천 서구 배출시설", vector=lambda q: junk, lexical=lambda q: [*junk, right])
    assert ids == ["15154973"]


def _sides(query):
    kcti = [_doc(str(16000000 + i), f"한국문화관광연구원_관광통계{i}", "한국문화관광연구원") for i in range(10)]
    kma = [_doc(str(17000000 + i), f"기상청_단기예보{i}", "기상청") for i in range(3)]
    if "관광" in query and "기상청" not in query:
        return kcti
    if "기상청" in query and "관광" not in query:
        return kma
    return [*kcti, *kma]


def test_two_intent_query_has_both_sides():
    """두 의도를 한 문장에 물으면 절마다 따로 찾아 번갈아 합친다. 원문만 쓰면 한쪽 기관이 상위를 다 채운다."""
    ids = _rank_k("한국문화관광연구원 관광통계와 기상청 단기예보", vector=_sides, lexical=_sides)
    assert any(api_id.startswith("17") for api_id in ids[:3])
    assert sum(api_id.startswith("16") for api_id in ids) <= 3


def test_family_cap_spills_over_only_for_multi_intent_queries():
    family = [_doc(str(16000000 + i), f"기상청_예보{i}", "기상청") for i in range(8)]
    others = [_doc(str(17000000 + i), f"기관{i}_자료", f"기관{i}") for i in range(3)]

    def search(q):
        return [*family, *others]

    capped = _rank_k("단기예보와 중기예보", vector=search, lexical=search)
    assert len(capped) == 5 and sum(api_id.startswith("16") for api_id in capped) == 3
    # 남는 자리가 없으면 넘긴 문서로 채운다(버리지 않는다).
    assert _rank_k("단기예보와 중기예보", vector=lambda q: family, lexical=lambda q: family) == [
        record["api_id"] for record in family[:5]
    ]
    # 한 의도 질의는 기관이 같아도 자르지 않는다(날씨는 기상청 문서가 맞다).
    assert _rank_k("단기예보 강수확률", vector=search, lexical=search) == [record["api_id"] for record in family[:5]]


def test_ranking_does_not_depend_on_how_many_results_are_asked():
    """top_k 3과 5의 융합 폭이 달라 1위가 바뀌었다(R1-8)."""
    vector = [_doc(str(16000000 + i), f"기관{i}_자료{i}", f"기관{i}") for i in range(30)]
    lexical = list(reversed(vector))
    first = [_rank_k("자료", vector=lambda q: vector, lexical=lambda q: lexical, top_k=k)[:3] for k in (3, 5, 8)]
    assert first[0] == first[1] == first[2]


def test_metro_city_data_for_another_district_is_a_conflict():
    """'부산광역시_서구 어린이집 현황'은 서구 자료다(R28-8). 사하구 질의에서 빼고, 구를 말하지 않은 질의에는 둔다."""
    west = _doc("15147936", "부산광역시_서구 어린이집 현황", "부산광역시", "어린이집")
    national = _doc("15098813", "보건복지부_보건·복지현황_어린이집 현황", "보건복지부", "어린이집")
    assert [r["api_id"] for r in _rank("부산 사하구 어린이집", [west, national], "lexical")] == ["15098813"]
    assert "15147936" in [r["api_id"] for r in _rank("부산 서구 어린이집", [west, national], "lexical")]
    assert "15147936" in [r["api_id"] for r in _rank("부산 어린이집", [west, national], "lexical")]


@pytest.mark.parametrize("query,expected", [
    ("체불사업주 명단공개 대표자명 상호 주소 체불액", "19000002"),
    ("다단계판매사업자 대표자명 상호", "19000001"),
])
def test_subject_match_precedes_output_field_overlap(query, expected):
    rows = [
        _doc("19000001", "기관_다단계판매사업자", "기관", "대표자명 상호 주소 체불액 조회"),
        _doc("19000002", "기관_체불사업주 명단공개", "기관", "체불사업주 공개 자료"),
    ]
    assert _rank(query, rows, "rrf")[0]["api_id"] == expected


@pytest.mark.parametrize("query,title,description,keywords,other_title,other_keywords", [
    ("서울 지하철 열차 실시간 도착", "지하철 실시간 도착정보", "열차종류 도착정보", "지하철",
     "도시철도 열차운행시각표", "지하철 열차 도착"),
    ("공공 와이파이 설치 장소", "무료와이파이정보", "설치장소 및 위치", "공공와이파이 공공장소",
     "공공장소 와이파이 이용현황", "공공장소 와이파이"),
    ("지역 축제 행사 일정", "전국문화축제표준데이터", "매년 개최되는 축제 시작일자 종료일자", "축제",
     "홈페이지 축제행사", "축제행사 행사일정"),
])
def test_topic_coverage_keeps_channel_agreement(query, title, description, keywords, other_title, other_keywords):
    right = dict(_doc("19000003", f"기관_{title}", "기관", description), keywords=keywords)
    other = dict(_doc("19000004", f"기관_{other_title}", "기관"), keywords=other_keywords)
    assert _rank(query, [right, other], "rrf")[0]["api_id"] == right["api_id"]


@pytest.mark.parametrize("query,expected", [
    ("보훈병원 진료비 감면 대상", "19000012"),
    ("보훈병원 진료인원 통계", "19000011"),
])
def test_rule_question_supplements_explanation_but_statistics_keeps_subject(monkeypatch, query, expected):
    from backend.search import lexical_retriever as lexical

    rows = [_doc("19000011", "기관_보훈병원 진료인원", "기관")]
    guide = _doc("19000012", "기관_생활법령 정보조회", "기관", "백문백답 법령해석례")
    monkeypatch.setattr(lexical, "_load_current_corpus", lambda: ([*rows, guide], "fixture"))
    retriever = lexical.LexicalRetriever()
    result = rank_candidates(
        query=query, top_k=3, use_vector=False, vector_search=lambda q, k: [],
        lexical_search=lambda q, k: rows, guidance_search=retriever.guidance_candidates,
        detail_available=lambda sid: True,
    )
    assert expected in [row["api_id"] for row in result.results]
    assert (guide["api_id"] in [row["api_id"] for row in result.results]) == (expected == guide["api_id"])
    assert result.guidance_candidate is None


@pytest.mark.parametrize("query,expected", [
    ("공원에서 술 마시면 과태료 내야 하나요", True),
    ("등록하려면 확인을 해야 하나요", True),
    ("사전에 승인을 받아야 하나요", True),
    ("면제가 적용되는지 알고 싶어요", True),
    ("신고 없이 이용해도 되나요", True),
    ("신청 전에 등록이 돼야 하나요", True),
    ("농업용 면세유 신청 어디서 하나요", True),
    ("지난 공고의 변경 내용을 조회할 수 있나요", False),
    ("물품을 기증할 수 있는 창구 목록을 주세요", False),
    ("계약이 끝나도 수당을 받을 수 있나요", True),
    ("휴직 중에도 연장을 신청할 수 있는지 궁금합니다", True),
    ("접수 내역을 확인할 수 있는 화면에서 연장을 신청할 수 있나요", True),
    ("세금 감면되는 건수 통계", False),
    ("열차 도착 안내 되나요", False),
])
def test_rule_question_intent(query, expected):
    from backend.search.lexical_retriever import is_guidance_query, is_rule_query

    assert is_rule_query(query) is expected
    assert is_guidance_query(query) is expected



@pytest.mark.parametrize("channel", ["lexical", "vector", "rrf"])
def test_metadata_coverage_region_demotion_and_disable(monkeypatch, channel):
    from backend.core import config
    from backend.catalog.document_coverage import document_coverage
    records = []
    for i, provider in enumerate(["부산광역시", "서울특별시", "통계청"]):
        row = _doc(str(19999990 + i), "월별 측정 자료", provider)
        row["coverage"] = document_coverage({"info": {"제공기관": provider, "공간범위": "전국" if i == 2 else ""},
            "api_spec": {"operations": [{"response_fields": [{"name": "시군구명"}]}]}}, "openapi_new")
        records.append(row)
    ids = [r["api_id"] for r in _rank("서울 월별 측정 자료", records, channel)]
    assert ids == ["19999991", "19999992", "19999990"]
    monkeypatch.setattr(config, "COVERAGE_REGION_PENALTY", 0)
    assert [r["api_id"] for r in _rank("서울 월별 측정 자료", records, channel)] == [r["api_id"] for r in records]



@pytest.mark.parametrize("query,provider,declared,level,conflict", [
    ("서울 측정 자료", "부산광역시", "전국", "sigungu", False),
    ("서울 측정 자료", "부산광역시", "전국", "unknown", True),
    ("서울 측정 자료", "서울특별시", "", "unknown", False),
    ("서울 측정 자료", "경기도 수원시", "", "sigungu", True),
    ("충북 장비 목록", "대전광역시 유성구", "", "unknown", True),
    ("충북 장비 목록", "충청북도 보은군", "", "unknown", False),
    ("보은 장비 목록", "대전광역시", "", "unknown", True),
    ("보은 장비 목록", "충청북도", "", "unknown", False),
    ("충북 장비 목록", "대전광역시 유성구", "전국", "sigungu", False),
    ("전라남도 장비 목록", "전라남도 장흥군", "", "unknown", False),
    ("전라남도 장비 목록", "전남광주통합특별시 장흥군", "", "unknown", True),
    ("장흥 장비 목록", "전남광주통합특별시", "", "unknown", False),
    ("중구 장비 목록", "대전광역시", "", "unknown", False),
    ("충북 장비 목록", "중구", "", "unknown", False),
])
def test_coverage_nationwide_dimension_exemption(query, provider, declared, level, conflict):
    from backend.catalog.document_coverage import document_coverage
    from backend.search.relevance import QueryRelevance
    cov = document_coverage({"info": {"제공기관": provider, "공간범위": declared}}, "fileData_api")
    cov["region"]["level"] = level
    factor = QueryRelevance(query, [])._region_factor({"coverage": cov})
    assert (factor < 1) is conflict


def test_coverage_district_query_uses_existing_place_parsing():
    from backend.catalog.document_coverage import document_coverage
    from backend.search.relevance import QueryRelevance
    relevance = QueryRelevance("경기도 수원 자료", [])
    right = document_coverage({"info": {"제공기관": "경기도 수원시"}}, "fileData_api")
    wrong = document_coverage({"info": {"제공기관": "경기도 용인시"}}, "fileData_api")
    assert relevance._region_factor({"coverage": right}) == 1
    assert relevance._region_factor({"coverage": wrong}) < 1
