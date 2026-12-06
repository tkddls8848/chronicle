"""질의에서 지역으로 읽는 '시·군·구'를 뗀 시군구 이름("통영", "수원")과 그 시도.

'시·군·구'가 붙은 이름은 ``relevance._is_locality``가 모양으로 알아본다. 뗀 이름은 모양으로 가를 수 없어
이름 목록을 둔다. 2026-07-01 개편 뒤 시군구(일반구 포함)에서 뽑았다. 시도를 함께 두어 "강릉 해수욕장"이
경상남도 문서와 충돌하는 것을 후보에 강릉시 문서가 없어도 안다.

뗀 이름 목록은 dataportal_search MCP의 지역표(``apps/dataportal_search/mcp/regions/regions.json``)와 의도한 복제다. 그 표는
코드·좌표·격자를 소유하는 서비스 쪽 자료이고, searcher는 질의의 낱말이 어느 시도의 지역인지만 알면 된다.
모듈 경계를 넘어 읽지 않으므로 한쪽이 바뀌어도 다른 쪽이 따라 멈추지 않는다. 시군구가 바뀌면 둘 다 고친다.

시·군·구가 붙은 이름(``DISTRICT_PROVINCES``)은 손으로 옮기지 않고 Search가 가진 행정구역 표(``catalog/coverage_regions``)에서 만든다.
표의 시군구 이름은 하나도 빠지지 않으며(옛 이름 포함), 이름이 모자라 「달성군에」 같은 조사 붙은 낱말이 지역으로 읽히지 않던 일이 없다.
"""
from ..catalog.coverage_regions import regions, sido_region

# 시도 정식 이름 -> 그 시도의 시군구 이름(시·군·구를 뗀 것). 강서·고성은 두 시도에 있다.
_PLACES_BY_PROVINCE = {
    "강원특별자치도": """
        강릉 고성 삼척 속초 양구 양양 영월 원주 인제 정선 철원 춘천 태백 평창 홍천 화천 횡성
    """,
    "경기도": """
        가평 고양 과천 광명 군포 권선 기흥 김포 남양주 덕양 동두천 동탄 만안 병점 부천 분당 성남 수원 시흥 안산 안성 안양 양주 양평 여주 연천 영통 오산 오정 용인 원미
        의왕 의정부 이천 일산 처인 파주 팔달 평택 포천 하남 화성
    """,
    "경상남도": """
        거제 거창 고성 김해 마산 밀양 사천 산청 양산 의령 의창 진주 진해 창녕 창원 통영 하동 함안 함양 합천
    """,
    "경상북도": """
        경산 경주 구미 김천 문경 봉화 성주 안동 영덕 영주 영천 예천 울릉 울진 의성 청도 청송 칠곡 포항
    """,
    "대구광역시": """
        군위 달서 수성
    """,
    "대전광역시": """
        대덕 유성
    """,
    "부산광역시": """
        강서 금정 기장 동래 부산진 사상 사하 연제 영도 해운대
    """,
    "서울특별시": """
        강남 강동 강북 강서 관악 광진 구로 금천 노원 도봉 동대문 마포 서대문 서초 성동 성북 송파 양천 영등포 용산 은평 종로 중랑
    """,
    "울산광역시": """
        울주
    """,
    "인천광역시": """
        검단 계양 미추홀 부평 영종 옹진 제물포
    """,
    "전남광주통합특별시": """
        강진 고흥 곡성 광양 구례 나주 담양 목포 무안 보성 순천 신안 여수 영광 영암 완도 장성 장흥 함평 해남 화순
    """,
    "전북특별자치도": """
        고창 군산 김제 남원 덕진 무주 부안 순창 완산 익산 임실 전주 정읍 진안
    """,
    "제주특별자치도": """
        서귀포
    """,
    "충청남도": """
        계룡 공주 금산 논산 당진 보령 서산 서천 아산 천안 청양 태안 홍성
    """,
    "충청북도": """
        괴산 단양 보은 영동 옥천 제천 증평 진천 청주 충주 흥덕
    """,
}

# 뺀 이름: 홀로 쓰이는 일반 낱말과 겹친다(예산 집행·영양 성분·고령 인구·음성 인식·구리 가격·지진 진도·장수 기업·
# 수영장·강화 학습·광산·남동/동해/남해/서해 해역·상주 인구·수정·동안·상당·서원·청원·단원·수지 등).
# 지역으로 읽으면 BM25 주제에서 빠지고 다른 시군구 문서를 지역 충돌로 뺀다.

PLACE_PROVINCES: dict[str, frozenset[str]] = {}
for _province, _stems in _PLACES_BY_PROVINCE.items():
    for _stem in _stems.split():
        PLACE_PROVINCES[_stem] = PLACE_PROVINCES.get(_stem, frozenset()) | {_province}

SIGUNGU_STEMS = frozenset(PLACE_PROVINCES)


def _district_provinces() -> dict[str, frozenset[str]]:
    """시·군·구가 붙은 표 안 시군구 이름 → 그 이름이 현행으로 속한 시도 정식 이름. 옛 이름만 있는 이름은 시도가 빈 집합이다."""
    found: dict[str, set[str]] = {}
    for row in regions():
        name = row["name"]
        province = sido_region(row)
        # 세종특별자치시처럼 시도와 시군구가 같은 이름인 행은 시도다.
        if row["level"] != "sigungu" or name[-1] not in "시군구" or len(name) < 2 or province is None or province["full_name"] == name:
            continue
        homes = found.setdefault(name, set())
        if "valid_until" not in row:
            homes.add(province["full_name"])
    return {name: frozenset(homes) for name, homes in found.items()}


DISTRICT_PROVINCES = _district_provinces()


def home_provinces(name: str) -> frozenset[str]:
    """시군구 이름(줄기든 시·군·구가 붙은 이름이든)이 속한 시도들. 모르면 빈 집합."""
    return PLACE_PROVINCES.get(name) or PLACE_PROVINCES.get(name[:-1]) or DISTRICT_PROVINCES.get(name, frozenset())
