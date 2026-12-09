"""BM25 기반 렉시컬 검색기.

한국어를 형태소 분석기 없이 다루기 위해 Elasticsearch `cjk` analyzer와
같은 방식으로 CJK 문자를 bigram으로 분해하고, ASCII 단어는 그대로
토큰으로 쓴다. 외부 패키지·임베딩 모델·FAISS 인덱스가 없어도 동작하는
검색 경로를 제공한다.

코퍼스는 metadata.sqlite3(빌드 산출물)의 행을 순회하고, 없으면
평면 apidata JSON에서 직접 추출한다.
"""
import json
import sqlite3
import tempfile
import math
import re
import threading
from array import array
from bisect import bisect_left, insort
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path

from ..catalog.source_inventory import build_flat_file_index
from ..core import config
from ..core.metadata_store import MetadataStore, DocumentRows, write_metadata

# 관련도 판정(relevance)의 눈금: 같은 질의로 코퍼스를 검색한 상위 몇 건의 coverage를 기준으로 삼고, 주제 낱말은 문서 비율이 이 이하인 것이다.
REFERENCE_DEPTH = 10
DISTINCT_DF = 0.02


def top_by_coverage(matched: list[int], scores: dict[int, float], strength, limit: int) -> list[int]:
    """`sorted(matched, key=점수*(0.2+0.8*strength), reverse=True)[:limit]`와 같은 목록을 덜 계산해 돌려준다.

    strength는 0~1이라 최종 점수는 BM25 점수를 넘지 않는다. BM25 높은 순으로 덮임을 계산하다가 다음 후보의 BM25가
    지금 limit번째 최종 점수보다 작으면 멈춘다. 같은 점수는 matched 순서(코퍼스 순서)를 따른다.
    """
    kept: list[tuple[float, int]] = []  # (-최종 점수, matched 순서) 오름차순, 많아야 limit개
    order = {idx: rank for rank, idx in enumerate(matched)}
    for idx in sorted(matched, key=lambda i: -scores[i]):
        if len(kept) >= limit and scores[idx] < -kept[-1][0]:
            break
        insort(kept, (-(scores[idx] * (0.2 + 0.8 * strength(idx))), order[idx]))
        del kept[limit:]
    return [matched[rank] for _, rank in kept]

_ASCII_WORD_RE = re.compile(r"[a-z0-9]+")
_CJK_RE = re.compile(r"[가-힣ㄱ-ㆎ一-鿿]+")


def tokenize(text: str) -> list[str]:
    """소문자 ASCII 단어 토큰 + CJK 문자 bigram 토큰."""
    lowered = str(text or "").lower()
    tokens = _ASCII_WORD_RE.findall(lowered)
    for run in _CJK_RE.findall(lowered):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


# 질의에만 쓰는 정리. 문서 쪽 토큰은 그대로라 색인을 다시 만들 필요가 없다.
# 구어 조각·상대 시각은 희귀 bigram이 되어 IDF로 주제를 덮는다(요즘 → 요즘 사람들, 이번주 → ICT 이번주 동향).
_QUERY_STOPWORDS = {
    "요즘", "오늘", "어제", "내일", "모레", "이번", "이번주", "이번주말", "주말", "지금", "최근",
    "몇", "얼마", "얼마나", "있음", "있나", "있어", "있는", "없는", "해줘", "알려줘", "보여줘", "찾아줘",
    "어때", "어떤", "어떻게", "어디", "어디서", "뭐", "무엇", "언제", "좀", "궁금",
    "가는", "오는", "가려면", "가는길", "이번달", "다음달", "지난달", "이달", "다음주", "지난주", "다음", "지난", "저번",
    # 행안부 통계연보 제목마다 '연도별'이 있어 주제("화재 통계 연도별")를 덮는다. 연 단위는 조회 인자로 고른다.
    "연도별", "년도별", "연별",
}
# 명사 끝을 잘못 자르지 않는 조사·복수 접미만 뗀다(이·가·도·와·과·로·에·의·을은 어린이·국가·지도·마을처럼 명사 끝이다).
_QUERY_PARTICLES = ("에서", "으로", "까지", "부터", "에게", "한테", "처럼", "이랑", "은", "는", "를", "들")
# 시민이 자주 쓰는 말 → 문서가 쓰는 말. 줄임말은 바꾸고, 뜻이 넓은 말은 원래 말과 함께 찾는다.
QUERY_SYNONYMS = {
    "공단": "공단 산업단지",
    "달걀": "달걀 계란",
    "음쓰": "음식물쓰레기",
    "국연": "국민연금",
    "기름값": "석유 가격 주유소 가격",
    "날씨": "날씨 단기예보",
    "물때": "물때 조석예보 고조 저조",
    "만조": "만조 고조 조석예보",
    "간조": "간조 저조 조석예보",
    "밀물": "밀물 고조 조석예보",
    "썰물": "썰물 저조 조석예보",
    # 문서는 '전월세'로 묶어 쓴다. '전세'만으로는 bigram이 하나도 겹치지 않는다.
    "전세": "전세 전월세",
    "월세": "월세 전월세",
    # 줄임말 '…차'와 문서의 '…자동차'는 bigram이 거의 겹치지 않는다(전기·기차 / 전기·기자·자동·동차).
    "전기차": "전기차 전기자동차",
    "수소차": "수소차 수소자동차",
    # '입장객'을 더하면 강원랜드 카지노 입장 문서가 관광지 질의마다 앞선다. 관광지 입장객 통계는 '관광지점'으로 찾는다.
    "관광객": "관광객 방문객 관광지점 관광통계",
    "관람객": "관람객 방문객 관광지점 관광통계",
    # 교통사고 수는 도로교통공단 지자체별 교통사고 통계에 있다. 구청 월간 집계만 앞서지 않게 한다.
    "교통사고": "교통사고 교통사고통계 도로교통공단",
    # 철도·버스 문서는 '승하차'로 쓴다.
    "승객": "승객 승하차",
    "이용객": "이용객 승하차",
    "승객수": "승객수 승하차",
    "지하철": "지하철 도시철도",
    "소아과": "소아과 소아청소년과",
    "소고기": "소고기 쇠고기",
    "출생아": "출생아 출생등록",
    # 시설 종류 말은 고유명사(불국사)에 밀리지 않게 문서 제목 말을 함께 둔다.
    "주차장": "주차장 주차장정보 표준데이터",
    "놀이터": "놀이터 어린이놀이시설정보 표준데이터",
    # '학원'만으로는 견학·체육과학원 문서와 bigram이 겹친다. 문서는 '학원 및 교습소'로 쓴다.
    "학원": "학원 교습소",
    # '배편'은 그 자체로 여객선이다(상태 말 없이 "우도 배편"으로도 묻는다). '배'는 과일과 겹쳐 규칙으로만 본다.
    "배편": "배편 여객선 운항",
    # 안개 관측·발생 정보는 국립해양조사원 해무 자료에 있다(육상 안개 예보 문서는 없다).
    "안개": "안개 해무",
    "학원가": "학원가 학원 교습소",
    "어린이공원": "어린이공원 도시공원정보 표준데이터",
    "근린공원": "근린공원 도시공원정보 표준데이터",
    # '유기'만 겹치면 유기성 연료·유기질 비료·유기농이 앞선다. 문서는 '유기동물'·'구조동물'로 쓴다.
    "유기묘": "유기묘 유기동물 구조동물",
    "유기견": "유기견 유기동물 구조동물",
}


def _query_word(word: str) -> str:
    for particle in _QUERY_PARTICLES:
        if len(word) > len(particle) + 1 and word.endswith(particle):
            return word[: -len(particle)]
    return word


# 함께 나올 때만 문서 말을 더하는 시민 말. "내일 아침 최저기온"은 단기예보를, "김해공항 출발 지연"은
# 항공기 운항정보를 찾는 말이다. 한 말만으로는 더하지 않는다("지연"은 열차·민원 처리에도 쓴다).
_SHORT_RANGE_WORDS = {"오늘", "내일", "모레", "지금", "이번주", "주말", "오전", "오후", "아침", "저녁", "밤"}
_WEATHER_WORDS = {
    "날씨", "기온", "최저기온", "최고기온", "강수", "강수확률", "강수량", "비", "눈", "바람", "풍속", "습도", "소나기", "폭우",
    "호우", "우박", "천둥", "번개", "뇌우", "비바람", "눈보라", "적설", "한파", "폭염", "더위", "추위", "우산",
}
_FLIGHT_WORDS = {"항공편", "비행기", "국내선", "국제선", "항공"}
_FLIGHT_STATUS_WORDS = {"지연", "결항", "출발", "도착", "운항", "출발편", "도착편"}
_SAILING_WORDS = {"여객선", "배편", "운항", "결항", "뱃길"}
# 지금·최근을 묻는 관측값은 통계연보·경보 이력이 아니라 실시간 측정·통보 문서에 있다.
_RECENT_WORDS = {"지금", "현재", "실시간", "최근", "오늘", "어제", "방금"}
_AIR_WORDS = {
    "미세먼지", "초미세먼지", "대기질", "공기질", "오존", "황사", "이산화질소", "일산화탄소", "아황산가스", "대기오염", "공기",
}
# 지난 기간의 평균은 측정소별 실시간 값이 아니라 에어코리아 대기오염통계(일·월 평균)에 있다.
_AVERAGE_WORDS = {"평균", "월평균", "일평균", "연평균", "통계"}
_QUAKE_WORDS = {"지진", "여진"}
# 지진 때 갈 곳은 지진옥외대피장소다(지진해일대피소는 바닷가 해일용). 대피를 물으면 지진 발생 통보문을 더하지 않는다.
_SHELTER_WORDS = {"대피소", "대피장소", "대피", "피난", "피난처", "대피처"}
# 연령대 인구는 성·연령별 주민등록 인구 문서에 있다.
_AGE_WORDS = {"노인", "고령", "고령자", "어르신", "노년", "청년", "청소년", "아동", "어린이", "유소년", "연령", "연령별", "나이",
              "65세", "65세이상", "20대", "30대", "40대", "50대", "60대", "70대"}
# 어제·오늘 난 불과 화재 이력·통계는 소방청 국가화재정보에 있다. '화재'만으로는 문화재 문서와, '이력'은 이력추적
# 문서와 bigram이 겹친다.
_FIRE_WORDS = {"화재", "불"}
_WATER_QUALITY_WORDS = {"수온", "수질", "녹조", "탁도"}


_FUTURE_WORDS = {"내일", "모레", "이번주", "주말", "다음주"}
# 사흘 뒤부터 열흘까지는 중기예보다("다음 주 비"). '다음'은 날씨 말과 함께일 때만 본다.
_WEEK_WORDS = {"다음주", "다음", "일주일", "열흘", "주간", "글피"}
_EMERGENCY_WORDS = {"응급실", "응급", "병상"}
# 어종 이름. '대구'(도시)·'김'(성씨)·'조기'(이른)처럼 다른 뜻이 흔한 말은 넣지 않는다.
_SEAFOOD_WORDS = {
    "대게", "홍게", "꽃게", "킹크랩", "오징어", "고등어", "갈치", "광어", "넙치", "우럭", "조피볼락", "전어", "문어",
    "새우", "대하", "전복", "굴", "멸치", "명태", "꽁치", "삼치", "방어", "참치", "연어", "장어", "붕장어", "낙지",
    "주꾸미", "쭈꾸미", "바지락", "홍합", "해삼", "성게", "도다리", "가자미", "아귀", "굴비", "미역", "다시마",
    "과메기", "청어", "꼬막", "소라", "멍게", "가리비", "참돔", "도미", "농어", "숭어", "임연수", "황태", "코다리",
}
_PRICE_WORDS = {"가격", "시세", "값", "얼마", "경락가", "단가"}
# 농산물 이름. '배'는 가격 말과 함께일 때 과일이다(배편 규칙과 겹치지 않는다).
_PRODUCE_WORDS = {
    "사과", "배", "감귤", "귤", "포도", "복숭아", "딸기", "수박", "참외", "단감", "배추", "무", "양파", "마늘", "고추",
    "대파", "감자", "고구마", "쌀", "토마토", "오이", "상추", "시금치", "당근", "양배추", "애호박", "버섯", "건고추",
}
# 고기 이름. 시민이 묻는 값은 aT 도·소매 가격이다. '축산물'을 더하면 축산물품질평가원 문서(등급판정·이력)가
# 모두 앞서고, 경락가격 문서는 더하지 않아도 벡터가 찾는다.
_MEAT_WORDS = {
    "한우", "소고기", "쇠고기", "육우", "돼지고기", "한돈", "삼겹살", "목살", "등심", "안심", "갈비", "닭고기", "오리고기",
}
_CLINIC_WORDS = {"병원", "의원", "소아과", "소아청소년과", "내과", "치과", "이비인후과", "피부과", "안과", "약국"}
_CLINIC_TIME_WORDS = {"야간", "진료시간", "주말", "일요일", "공휴일", "문여는", "토요일", "늦게", "밤"}
# '배'는 과일(배 생육)과 겹친다. 뜨다·운항 말과 함께일 때만 배편으로 읽는다.
_BOAT_WORDS = {"배", "배편", "여객선", "뱃길"}
_BOAT_STATUS_WORDS = {
    "뜨나", "뜨니", "뜰까", "뜨는지", "뜨나요", "운항", "결항", "출항", "통제",
    # 섬에 가는 배("욕지도 가는 배")도 배편이다.
    "가는", "타는", "타고", "가려면", "들어가는", "나가는",
}
# 가게 수를 묻는 말. 업종별 업소 목록은 소상공인 상가(상권)정보에 있다.
_SHOP_WORDS = {"식당", "음식점", "맛집", "가게", "점포", "업소", "카페", "빵집", "편의점", "미용실", "약국"}
_COUNT_WORDS = {"수", "개수", "몇", "몇곳", "몇개", "현황"}
# 쓰레기를 언제·어떻게 내놓는지는 지자체별 생활쓰레기 배출정보에 있다. '수거'만으로는 수거업체 문서를 찾는 말이다.
_WASTE_WORDS = {"쓰레기", "재활용", "재활용품", "분리수거", "음식물쓰레기", "대형폐기물", "종량제"}
_DISPOSAL_WORDS = {"버리는", "버리기", "버려", "버리면", "내놓는", "배출", "배출일", "요일", "날", "시간"}
# 바다 물결은 단기예보 파고와 해수욕장 날씨에 있다.
_WAVE_WORDS = {"파도", "파고", "물결", "너울"}
# 지하철이 붐비는지는 혼잡도 문서가 없으면 역별 승하차인원이 근거다. '2호선'만 겹치면 첫차·막차 문서가 앞선다.
_SUBWAY_WORDS = {"지하철", "전철", "도시철도", "경전철"}
_CROWD_WORDS = {"혼잡", "혼잡도", "붐비는", "붐비나", "붐비는지", "복잡", "사람많은", "북적"}
# '닭갈비집'·'횟집'·'국밥집'은 음식점이다. '…집'이어도 가게가 아닌 말은 뺀다.
_NOT_SHOP_HOUSE = ("어린이집", "자료집", "사례집", "작품집", "모음집", "논문집", "문집", "시집", "전집", "화보집", "우리집",
                   "헌혈의집", "보고서집", "요약집", "질의응답집")
# 연료 값은 주유소 판매가격 문서에 있다. '휘발유'만 겹치면 석유판매업 인허가 목록이 앞선다.
_FUEL_WORDS = {"휘발유", "경유", "등유", "유가", "기름", "lpg"}
# 도서관이 어디 있는지는 전국도서관표준데이터에 있다. '공공도서관'만 겹치면 열람실 좌석·소장도서 문서가 앞선다.
_LIBRARY_WORDS = {"도서관", "공공도서관", "작은도서관", "어린이도서관"}
_WHERE_WORDS = {"위치", "어디", "주소", "목록", "근처", "가까운", "개수", "몇곳"}
# 아파트·토지 경매는 법원 경매가 아니라 온비드 공매 물건만 공공데이터에 있다.
_HOUSING_WORDS = {"아파트", "부동산", "주택", "토지", "상가", "빌라", "오피스텔", "건물"}
_AUCTION_WORDS = {"경매", "공매", "낙찰"}
_PRESALE_WORDS = {"분양", "청약", "신규분양", "분양가", "모집공고", "입주자모집"}
# '노후'는 노년(노후 준비)과 낡음(노후 건물) 두 뜻이다. 집·건물 말과 함께면 낡은 건물이다.
_BUILDING_WORDS = {"주택", "건물", "건축물", "아파트", "빌라", "다세대", "단독주택", "공동주택"}
_DEAL_WORDS = {"매매", "거래", "실거래", "매매가", "거래가", "시세", "전세", "월세", "전월세"}
_ABROAD_WORDS = {"국가", "국가별", "세계", "나라", "나라별", "해외", "외국", "국제"}
# 신청 조건은 수급자 수·발급 건수가 아니라 서비스 안내 문서에서도 찾는다.
_GUIDANCE_WORDS = {"방법", "절차", "조건", "자격", "서류", "구비서류", "제출서류", "준비서류", "문의", "가능", "여부",
                   "신청방법", "신청자격", "신청조건"}
_WELFARE_WORDS = {"복지", "복지로", "기초생활수급자", "기초생활보장", "차상위계층", "차상위", "생계급여", "의료급여",
                  "주거급여", "교육급여", "청년월세", "긴급복지", "장애수당", "아동수당", "양육수당", "기초연금"}
_STATISTICS_WORDS = {"통계", "현황", "건수", "인원", "수급자수", "발급건수", "신청건수", "추이"}
_CIVIC_WORDS = re.compile(r"민원|주민등록|등본|초본|전입|인감|여권|가족관계|공시지가|복지|급여|수당|보육|보건소|신고|과태료|지방세|지원|허가|보험|등록|공공|보장|장학금|규정|돌봄|장기요양|검사|정부|공제|보상|환급")
# 문장으로 묻는 담당·신청·자료 충돌. '기관' 하나만으로는 제공기관 통계를 안내 질문으로 바꾸지 않는다.
_RESPONSIBILITY_QUESTION = re.compile(
    r"(?:어느|어떤)\s*기관|(?:누가|어디).*(?:책임|담당|관리|조사|설치|부담|신고|신청|문의|요청|마련|지원)|"
    r"기관마다.*(?:다르|다른)|무엇을\s*우선\s*적용"
)
_PROCEDURE_QUESTION = re.compile(
    r"(?:동시|중복|함께|한\s*번|통합|연계|공동).*(?:받|지원|신청|허가|처리|수\s*있)|"
    r"(?:자료|정보|기준|안내|자격).*(?:다르|다른|달라|일치하지|반영되지|따라야)|"
    r"하나의\s*사업|한\s*기관.*처리|어떤.*보상.*받|급여.*중단|"
    r"계속\s*받|인정받|어떻게\s*(?:하|되|신청)|어디에.*정정"
)
_RULE_QUESTION = re.compile(
    r"신청하(?:나|려|는|면)|"
    r"(?:감면|면제|지원|수급|신청|지급)\s*(?:대상|자격|조건|기준|절차|방법)|"
    r"(?:부과|적용)\s*기준|(?:자격|절차|방법)\s*(?:확인|안내|문의|요건)|자격.*(?:신고|청구)|"
    r"(?:내야|해야|받아야|돼야|되어야)\s*(?:하나|하는지|하는가|하겠)|"
    r"(?:제한|부과|적용|감면|면제)[^.!?\n]*(?:되나|되는지|되는가|됩니까)|"
    r"해도\s*(?:되나|되는지|되는가|됩니까)|"
    r"(?:신청|신고|등록)[^.!?\n]*(?:어디|어떻게)[^.!?\n]*(?:하나|하는지|하나요|해)"
)
_LEGAL_GUIDE_TITLE = re.compile(r"생활\s*법령|법령\s*해설|백문백답")
_GUIDE_TITLE = re.compile(r"질의\s*응답|민원(?:사무)?편람|민원서식|자주\s*묻는\s*질문|FAQ|" + _LEGAL_GUIDE_TITLE.pattern, re.I)


def _has_rule_ability(text: str) -> bool:
    for match in re.finditer(r"([가-힣]+)\s*수\s*있", text):
        verb = match.group(1)
        # 정보를 찾는 동사와 뒤 명사를 꾸미는 '수 있는 …'은 자격·허용 질문이 아니다.
        # '수 있는지'는 의문이므로 남기고, 한 문장의 다른 '수 있'도 끝까지 확인한다.
        if verb.endswith(("확인할", "조회할", "알", "볼", "찾을")):
            continue
        if re.match(r"는\s+\w", text[match.end():]):
            continue
        if verb.endswith(("받을", "할", "될", "낼")):
            return True
    return False


def is_rule_query(query: str) -> bool:
    text = str(query or "")
    return not has_statistics_words(text) and bool(_RULE_QUESTION.search(text) or _has_rule_ability(text))


def is_guidance_document(candidate: dict) -> bool:
    return bool(_GUIDE_TITLE.search(str(candidate.get("title", ""))) and candidate.get("callable", True))


def is_legal_guidance_document(candidate: dict) -> bool:
    return bool(_LEGAL_GUIDE_TITLE.search(str(candidate.get("title", ""))) and candidate.get("callable", True))


def is_guidance_query(query: str) -> bool:
    """행정 절차를 묻는가. 건수·추이·현황 질문에는 안내 문서를 끌어오지 않는다."""
    text = str(query or "")
    words = {_query_word(word.strip("?!.,")) for word in text.split()}
    if words & _STATISTICS_WORDS:
        return False
    return bool(is_rule_query(text) or _RESPONSIBILITY_QUESTION.search(text) or _CIVIC_WORDS.search(text) and (
        words & _GUIDANCE_WORDS or _PROCEDURE_QUESTION.search(text)))


def has_statistics_words(query: str) -> bool:
    """안내 보충과 같은 기준으로 통계 질의를 구분한다."""
    return bool({_query_word(word.strip("?!.,")) for word in str(query or "").split()} & _STATISTICS_WORDS)

# 함께 나올 때만 더하는 문서 말: (모두 하나 이상 있어야 하는 말 묶음들, 더할 문서 말).
_CONTEXT_RULES = (
    # '단기예보'만으로는 중기예보와 bigram(기예·예보)이 겹친다. 단기예보 문서만 쓰는 말을 함께 둔다.
    # 중기예보 설명도 '단기예보 이후'·'최고·최저기온'과 시도 이름을 담는다. 격자·읍면동은 단기예보 문서에만 있다.
    ((_SHORT_RANGE_WORDS, _WEATHER_WORDS), "단기예보 동네예보 초단기예보 격자 읍면동"),
    ((_SHORT_RANGE_WORDS, _SAILING_WORDS), "운항상태"),
    ((_WEEK_WORDS, _WEATHER_WORDS), "중기예보 육상예보"),
    ((_BOAT_WORDS, _BOAT_STATUS_WORDS), "여객선 운항예보 운항상태"),
    # 영문 서비스 제목('측정소별 실시간 측정정보 영문')을 그대로 쓰면 영문판이 앞선다.
    ((_RECENT_WORDS, _AIR_WORDS), "대기오염정보 실시간"),
    # 예보통보는 에어코리아 대기오염정보 문서의 한 연산이다. 그 문서 설명의 말(대기질 예보 통보 내역)을 함께 둔다.
    ((_FUTURE_WORDS, _AIR_WORDS), "대기오염정보 예보통보 대기질 통보 내역"),
    ((_AVERAGE_WORDS, _AIR_WORDS), "대기오염통계 측정소별"),
    # '통보문'만 쓰면 다른 기상 통보문이, 기관 없이 쓰면 행안부 지진발생 통계가 앞선다.
    ((_RECENT_WORDS, _QUAKE_WORDS), "기상청 지진정보"),
    ((_QUAKE_WORDS, _SHELTER_WORDS), "지진옥외대피장소 옥외"),
    ((_AGE_WORDS, {"인구", "인구수"}), "연령별 인구수"),
    ((_RECENT_WORDS, _EMERGENCY_WORDS), "응급실 실시간 가용병상"),
    ((_RECENT_WORDS | {"이력", "통계", "건수", "현황", "발생", "횟수"}, _FIRE_WORDS), "소방청 국가화재정보 화재발생현황"),
    ((_SEAFOOD_WORDS, _PRICE_WORDS), "수산물 위판 경락 가격"),
    ((_PRODUCE_WORDS, _PRICE_WORDS), "농산물 도소매 가격정보"),
    ((_MEAT_WORDS, _PRICE_WORDS), "소매가격 도소매 가격정보"),
    ((_CLINIC_WORDS, _CLINIC_TIME_WORDS), "병·의원 찾기 진료과목"),
    ((_FLIGHT_STATUS_WORDS, _FLIGHT_WORDS), "항공기 운항정보"),
    ((_SHOP_WORDS, _COUNT_WORDS), "상가 상권정보 업소"),
    ((_SUBWAY_WORDS, _CROWD_WORDS), "승하차인원 혼잡도"),
    ((_LIBRARY_WORDS, _WHERE_WORDS), "전국도서관표준데이터"),
    ((_HOUSING_WORDS, _AUCTION_WORDS), "온비드 공매 물건"),
    # 지역 둘("용인 수지구")이 붙으면 벡터가 그 지역 아파트 문서(분양가·미분양)로 기운다. 거래 값은 실거래가 문서에 있다.
    ((_HOUSING_WORDS, _DEAL_WORDS), "실거래가"),
    # 국토교통부 실거래가는 주택 유형만 다른 같은 제목이 스무 개쯤이라 벡터가 유형을 놓친다("성북구 아파트 전세" →
    # 오피스텔·연립). 아파트 전월세는 문서 제목 그대로 둔다.
    (({"아파트"}, {"전세", "월세", "전월세"}), "아파트 전월세 실거래가 자료"),
    ((_HOUSING_WORDS, _PRESALE_WORDS), "청약홈 분양정보"),
    (({"노후", "낡은", "오래된", "노후화"}, _BUILDING_WORDS), "노후건물 노후 건축물 사용승인"),
    ((_FUEL_WORDS, _PRICE_WORDS | {"평균", "평균가격", "판매가격"}), "주유소 판매가격 유가"),
    ((_WASTE_WORDS, _DISPOSAL_WORDS), "생활쓰레기배출정보"),
    ((_SHORT_RANGE_WORDS, _WAVE_WORDS), "해수욕장 날씨 단기예보 파고"),
)


def _context_words(words: list[str], *, guidance: bool = True) -> list[str]:
    found = set(words)
    extra = [doc_words for groups, doc_words in _CONTEXT_RULES if all(found & group for group in groups)]
    if guidance and is_guidance_query(" ".join(words)):
        extra.append("민원정책 질의응답 민원사무편람")
    if found & _GUIDANCE_WORDS and not found & _STATISTICS_WORDS:
        if found & _WELFARE_WORDS:
            extra.append("중앙부처복지서비스 복지로")
    if found & _SHELTER_WORDS and "기상청 지진정보" in extra:
        extra.remove("기상청 지진정보")
    if "황사" in found and not found & _FUTURE_WORDS:
        # 황사 관측은 기상청 황사정보에 있다(에어코리아 오존황사 발생 이력만 앞서지 않게 한다). 내일 황사는
        # 대기질 예보통보(_AIR_WORDS 규칙)가 답한다.
        extra.append("기상청 황사정보")
    if any(word.endswith("공항") for word in found) and found & _FLIGHT_STATUS_WORDS and "항공기 운항정보" not in extra:
        extra.append("항공기 운항정보")
    if any(len(word) >= 3 and word.endswith("집") and not word.endswith(_NOT_SHOP_HOUSE) for word in found):
        extra.append("음식점 상가 상권정보 업소")
    if "인구" in found and not found & _ABROAD_WORDS:
        # 시민이 묻는 지역 '인구'는 주민등록 인구다. 국가·세계 인구는 외교부 자료다.
        extra.append("주민등록")
    if found & _WATER_QUALITY_WORDS and any(len(word) >= 3 and word.endswith(("호", "호수", "저수지", "댐")) for word in found):
        # 호수·저수지 수온은 물환경 수질측정망에 있다. 바다 수온(동해 수온)에는 붙이지 않는다.
        extra.append("호소 수질측정망")
    elif "수온" in found:
        # 바다 수온은 국립해양조사원 조위관측소 실측 수온·해양관측부이에 있다.
        extra.append("조위관측소 실측 수온 해양관측부이")
    return extra


def expand_synonyms(query: str, *, guidance: bool = True) -> str:
    """시민 말을 문서 말로 바꾼다. 벡터·BM25·주제 가산이 같은 말을 쓴다."""
    words = str(query or "").split()
    # 여러 시민 말이 같은 문서 말로 펼쳐지면(만조·간조 → 조석예보) 앞 말이 이미 둔 것은 다시 두지 않는다.
    parts: list[str] = []
    for word in words:
        mapped = QUERY_SYNONYMS.get(_query_word(word), word).split()
        before = set(parts)
        parts.extend(token for token in mapped if token not in before)
    expanded = " ".join(parts)
    present = set(expanded.split())
    extra = [" ".join(w for w in group.split() if w not in present) for group in _context_words(
        [_query_word(w) for w in words], guidance=guidance)]
    extra = [group for group in extra if group]
    return " ".join([expanded, *extra]) if extra else expanded


# "이번 달"·"다음 주"·"지난 해"의 뒤 글자는 시점이다. 한 글자라 희귀 토큰('달')이 되어 월령·헌재 문서를 끌어왔다.
_RELATIVE_TIME_LEADS = {"이번", "다음", "지난", "저번", "올", "이", "한"}
_RELATIVE_TIME_UNITS = {"달", "주", "해", "날"}
# "10월"·"3일"·"9시"는 시점이다. 쪼개면 한 글자 '월'이 희귀 토큰이 되어 '월별' 문서를 끌어왔다(연도 2026년은 둔다).
_LOCALITY_SUFFIXES = ("구", "군", "시")
_DATE_WORD = re.compile(r"^\d{1,2}(?:월|일|시|분)(?:부터|까지|에)?$")


# 낱말 끝에 붙어 bigram을 망치는 한 글자 조사(…기의·…신을). 관련도 판정에서만 뗀다(순위 검색은 문서 토큰과 맞추려고 그대로 둔다).
_TRAILING_PARTICLES = "의와과을를이가은는도로에만"


def query_tokens(query: str, *, trim_particles: bool = False) -> list[str]:
    """질의 bigram. 구어 조각·조사를 빼고, 한 글자 조각은 이웃 단어와 붙여 띄어쓰기 오타를 잇는다.

    trim_particles면 세 글자 이상 한글 낱말의 끝 조사 한 글자를 떼 낱말 경계 bigram이 생기지 않게 한다."""
    raw = [_query_word(word) for word in str(query or "").lower().split()]
    words = [word for index, word in enumerate(raw) if word not in _QUERY_STOPWORDS and not _DATE_WORD.match(word) and not (
        word in _RELATIVE_TIME_UNITS and index and raw[index - 1] in _RELATIVE_TIME_LEADS)]
    # '수지구'·'관악구'의 끝 bigram(지구·악구)은 지역이 아니라 흔한 말 조각이다('지구'는 지구단위계획·개발지구).
    # 지역 낱말은 접미 글자를 뗀 줄기 bigram만 쓴다. 문서 토큰은 그대로라 '관악'으로 관악구 문서를 찾는다.
    words = [word[:-1] if len(word) >= 3 and word.endswith(_LOCALITY_SUFFIXES) and _CJK_RE.fullmatch(word) else word
             for word in words]
    if trim_particles:
        words = [word[:-1] if len(word) >= 3 and word[-1] in _TRAILING_PARTICLES and _CJK_RE.fullmatch(word) else word for word in words]
    tokens = tokenize(" ".join(words))
    # "도시공 원" → "공원". 한 글자 조각과 그 앞뒤 단어 사이의 bigram만 더한다.
    for left, right in zip(words, words[1:]):
        if (len(left) == 1 or len(right) == 1) and _CJK_RE.fullmatch(left) and _CJK_RE.fullmatch(right):
            tokens.append(left[-1] + right[0])
    return list(dict.fromkeys(tokens))


def _doc_tokens(meta: dict) -> Counter:
    tokens = Counter()
    for field, weight in config.BM25_FIELD_WEIGHTS:
        value = meta.get(field, "")
        if not value:
            continue
        # fields는 소수 가중치다. 반복/반올림하면 0.5가 사라지므로 TF를 실수로 합친다.
        weight = config.BM25_FIELDS_WEIGHT if field == "fields" else weight
        weight = config.BM25_QUESTIONS_WEIGHT if field == "questions" else weight
        if weight > 0:
            for token, count in Counter(tokenize(value)).items():
                tokens[token] += count * weight
    return tokens


def _load_metadata_corpus():
    if not config.STORAGE_META_PATH.exists():
        return []
    return MetadataStore(config.STORAGE_META_PATH).documents()


def _load_apidata_corpus(paths: Iterable[Path] | None = None):
    from ..indexing.index_builder import _extract_metadata
    from ..indexing.doc2query.binding import load_binding

    questions = load_binding()
    source_paths = paths if paths is not None else build_flat_file_index().values()

    def records():
        for path in sorted(source_paths):
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
                meta = _extract_metadata(doc, path, questions)
                if meta.get("api_id"):
                    yield meta
            except (OSError, ValueError):
                continue

    # 영속 색인이 없어도 원문 전체를 메모리에 보관하지 않는다.
    temporary = tempfile.TemporaryDirectory(prefix="nara-lexical-")
    store = MetadataStore(Path(temporary.name) / "metadata.sqlite3")
    store.temporary = temporary
    write_metadata(store.path, records())
    return store.documents()


def _load_current_corpus():
    if not config.APIDATA_ROOT.exists():
        metadata = _load_metadata_corpus()
        return metadata, "storage_metadata" if metadata else ""
    flat_files = build_flat_file_index()
    try:
        metadata = _load_metadata_corpus()
        metadata_ids = metadata.store.api_ids() if isinstance(metadata, DocumentRows) else set()
        if metadata and len(metadata) == len(flat_files) and metadata_ids == set(flat_files):
            return metadata, "storage_metadata_verified"
    except (OSError, ValueError, sqlite3.Error):
        pass
    metadata = _load_apidata_corpus(flat_files.values())
    return metadata, "apidata_scan" if metadata else ""


class LexicalRetriever:
    """metadata 코퍼스 위의 BM25. 인덱스는 메모리에 lazy 구축."""

    def __init__(self) -> None:
        self._loaded = False
        self._load_lock = threading.Lock()
        self._source = ""
        self._metadata: list[dict] = []
        self._postings: dict[str, tuple[array, array]] = {}
        self._topic_fields: dict[int, tuple[str, ...]] = {}
        self._topic_records: list[dict] = []
        # 주제어 가중치용 문서별 머리 문자열과 ID. 검색마다 후보 수만 개를 다시 모으지 않으려고 적재 때 만든다.
        self._topic_heads: list[str] = []
        self._topic_ids: list[str] = []
        self._norms: list[float] = []
        self._guides: list[dict] = []
        self._doc_lens: list[float] = []
        self._avg_len = 0.0
        self._df: dict[str, int] = defaultdict(int)
        self._positions: dict[str, int] | None = None
        self._tops: dict[str, list[int]] = {}
        self._tops_lock = threading.Lock()
        self._guidance_lock = threading.Lock()
        self._guidance_pool: list[dict] | None = None
        self._guidance_limit = 0

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._load_lock:
            if self._loaded:
                return
            # 완성 전에는 다른 요청이 빈 코퍼스나 일부 토큰만 읽지 못하게 한다.
            metadata, source = _load_current_corpus()
            from .relevance import TopicCoverage, topic_head

            postings: dict[str, tuple[array, array]] = {}
            topic_fields = {}
            topic_records, guides = [], []
            topic_heads, topic_ids = [], []
            doc_lens = []
            df: dict[str, int] = defaultdict(int)
            for idx, meta in enumerate(metadata):
                tokens = _doc_tokens(meta)
                freqs = Counter(tokens)
                doc_lens.append(sum(freqs.values()))
                # SQLite 본문 대신 ID와 정규화한 주제 네 필드만 보관한다.
                record = {"api_id": meta.get("api_id", "")} if isinstance(metadata, DocumentRows) else meta
                topic_records.append(record)
                topic_fields[id(record)] = TopicCoverage._fields(meta)
                topic_heads.append(topic_head(topic_fields[id(record)]))
                topic_ids.append(str(record.get("api_id", "")))
                if is_guidance_document(meta):
                    guides.append(dict(meta, score=0.0))
                for token, tf in freqs.items():
                    posting = postings.get(token)
                    if posting is None:
                        # 튜플 객체를 문서마다 만들지 않고 문서 번호·소수 TF를 저장한다.
                        posting = postings[token] = (array("I"), array("d"))
                    posting[0].append(idx)
                    posting[1].append(tf)
                    df[token] += 1
            self._metadata, self._source = metadata, source
            self._postings, self._topic_fields = postings, topic_fields
            self._topic_records, self._guides = topic_records, guides
            self._topic_heads, self._topic_ids = topic_heads, topic_ids
            self._doc_lens, self._df = doc_lens, df
            self._avg_len = (sum(doc_lens) / len(doc_lens)) if doc_lens else 0.0
            # 문서 길이 정규화 값은 질의와 무관하다. 검색 반복문과 같은 식으로 한 번만 계산한다.
            self._norms = [config.BM25_K1 * (1 - config.BM25_B + config.BM25_B * length / (self._avg_len or 1.0))
                           for length in doc_lens]
            self._loaded = True

    def reload(self) -> None:
        self.__init__()

    def corpus_size(self) -> int:
        self._ensure_loaded()
        return len(self._metadata)

    def corpus_source(self) -> str:
        self._ensure_loaded()
        return self._source

    def guidance_candidates(self, top_k: int) -> list[dict]:
        """고정 안내 질의는 색인 교체까지 재사용한다. 지역·필터는 호출 쪽에서 적용한다."""
        with self._guidance_lock:
            if self._guidance_pool is None or top_k > self._guidance_limit:
                found = self.search("민원정책 질의응답", top_k)
                # 세부 주제가 없는 범용 안내도 같은 캐시에 둔다.
                guides = self._guides
                general = [row for row in guides if is_legal_guidance_document(row)
                           or re.search(r"민원정책.*질의응답", str(row.get("title", "")))]
                positions = {str(row.get("api_id", "")): index for index, row in enumerate(found)}
                general.sort(key=lambda row: positions.get(str(row.get("api_id", "")), len(found)))
                merged = {str(row.get("api_id", "")): row for row in [*general, *found, *guides]}
                self._guidance_pool = list(merged.values())
                self._guidance_limit = top_k
            return [dict(row) for row in self._guidance_pool[:top_k]]

    def _remember_top(self, query: str, top: list[int]) -> None:
        with self._tops_lock:
            if len(self._tops) >= 16:
                self._tops.pop(next(iter(self._tops)))
            self._tops[query] = top

    def relevance(self, query: str, api_ids: Iterable[str]) -> dict | None:
        """주어진 문서마다 질의 주제 낱말과의 관련도. 새 후보를 찾지 않고 이미 만든 역색인에서 그 문서의 줄만 읽는다.

        주제 낱말은 코퍼스 문서의 2% 이하에 나오는 낱말 안쪽 bigram이다(조사·서술어 조각·일반 낱말은 주제 근거가 아니다).
        score는 그 낱말만의 BM25, coverage는 그 낱말의 IDF 비중 중 문서에 있는 몫(0~1)이다. 0이면 주제 낱말이 어느 색인 필드에도 없다.
        reference는 같은 질의로 코퍼스 전체를 검색한 상위 문서들의 coverage 중앙값으로, 문서 수와 질의 말투(군더더기 낱말)에 따라
        달라지는 coverage의 눈금을 맞춘다. 낱말이 모두 흔하거나 코퍼스에 없으면 비교할 근거가 없어 None이다.
        """
        self._ensure_loaded()
        n_docs = len(self._metadata)
        tokens = [t for t in query_tokens(query, trim_particles=True) if t in self._df and self._df[t] <= DISTINCT_DF * n_docs]
        if not tokens or not n_docs:
            return None
        if self._positions is None:
            self._positions = {str(record.get("api_id", "")): idx for idx, record in enumerate(self._topic_records)}
        idf = {token: math.log(1.0 + (n_docs - self._df[token] + 0.5) / (self._df[token] + 0.5)) for token in tokens}
        total = sum(idf.values())

        def read(idx):
            score = covered = 0.0
            for token in tokens:
                docs, freqs = self._postings[token]
                at = bisect_left(docs, idx)
                if at < len(docs) and docs[at] == idx and freqs[at]:
                    norm = config.BM25_K1 * (1 - config.BM25_B + config.BM25_B * self._doc_lens[idx] / (self._avg_len or 1.0))
                    score += idf[token] * freqs[at] * (config.BM25_K1 + 1) / (freqs[at] + norm)
                    covered += idf[token]
            return {"score": round(score, 4), "coverage": round(covered / total, 4)}

        if query not in self._tops:
            self.search(query, REFERENCE_DEPTH)
        top = sorted(read(idx)["coverage"] for idx in self._tops.get(query, []))
        reference = top[len(top) // 2] if top else 0.0
        found = {}
        for api_id in api_ids:
            idx = self._positions.get(api_id)
            found[api_id] = read(idx) if idx is not None else {"score": 0.0, "coverage": 0.0}
        return {"reference": reference, "documents": found}

    def search(self, query: str, top_k: int = 10) -> list[dict]:
        self._ensure_loaded()
        if not self._metadata:
            return []

        tokens = [t for t in query_tokens(query) if t in self._df]
        if not tokens:
            return []

        n_docs = len(self._metadata)
        scores: dict[int, float] = {}
        for token in tokens:
            df = self._df[token]
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            # 문서마다 더하는 순서는 기존과 같은 질의 토큰 순서다.
            norms, k1_plus = self._norms, config.BM25_K1 + 1
            for idx, tf in zip(*self._postings[token]):
                if not tf:
                    continue
                scores[idx] = scores.get(idx, 0.0) + (idf * tf * k1_plus / (tf + norms[idx]))

        from .relevance import QueryRelevance, TopicCoverage

        # 점수가 같으면 기존 전체 순회처럼 코퍼스 순서를 보존한다.
        matched = sorted(idx for idx, score in scores.items() if score > 0)
        candidates = {idx: self._topic_records[idx] for idx in matched}
        topics = QueryRelevance(query, []).topics
        identities = {self._topic_ids[idx]: self._topic_records[idx] for idx in matched}
        if len(identities) == len(matched):
            heads = "\x00".join([self._topic_heads[idx] for idx in matched])
            coverage = TopicCoverage.prepared(topics, identities, heads, field_cache=self._topic_fields)
        else:
            coverage = TopicCoverage(topics, list(candidates.values()), field_cache=self._topic_fields)
        ordered = top_by_coverage(matched, scores, lambda idx: coverage.strength(candidates[idx]),
                                  max(1, top_k, REFERENCE_DEPTH))
        ranked = ordered[: max(1, top_k)]
        self._remember_top(query, ordered[:REFERENCE_DEPTH])

        results = []
        selected = self._metadata.batch(ranked) if isinstance(self._metadata, DocumentRows) else None
        for idx in ranked:
            record = dict(selected[idx] if selected is not None else self._metadata[idx])
            record["score"] = round(scores[idx], 4)
            results.append(record)
        return results
