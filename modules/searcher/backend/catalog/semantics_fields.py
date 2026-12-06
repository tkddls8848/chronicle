"""의미 판단 내부 부품: 출력값·단위·합산 가능 여부."""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable

from .semantics_params import (
    _DESC_ADMIN_CODE,
    _DESC_BJD10,
    _DESC_GRID,
    _DESC_LATLON,
    _DESC_NOT_POINT,
    _DESC_REGION_CODE,
    _DESC_SIGUNGU5,
    _DESC_SYSTEM_WORDS,
    _GRID_NAMES,
    _LATLON_NAMES,
    _REGION_CODE_NAMES,
    _REGION_NAME_NAMES,
    _region_code_system,
    param_semantic,
)
from .semantics_periods import (
    _DESC_COMPOUND_YM,
    _DESC_COMPOUND_YMD,
    _DESC_DATE_HINT,
    _DESC_DAY_WORDS,
    _DESC_FORMAT,
    _PERIOD_NAMES,
    _code_table_value,
    example_period,
)
from .semantics_values import (
    _DESC_IDENTIFIER,
    _ENUM_PAIR,
    _PAGING_NAMES,
    _name_tokens,
    _text,
    normalize,
    parse_enum,
)


# 출력 필드 설명이 응답 전체의 건수를 뜻하는가(「전체건수」「총 건수」「데이터 총 개수」「전체 결과 수」「total count」).
# 「총직원수」「총인구수」처럼 다른 낱말이 끼면 자료 값이다.
_DESC_TOTAL_COUNT = re.compile(
    r"(?:전체|총)\s*(?:결과|데이터|자료|조회)?\s*(?:건수|개수|건|수|행\s*수|레코드\s*수)(?![가-힣])|total\s*(?:count|records|rows)",
    re.IGNORECASE,
)

# ── 출력값 ──────────────────────────────────────────────────────────────────

_NUMERIC_TYPES = frozenset({"number", "integer", "int", "double", "float", "long", "decimal", "numeric", "bigdecimal"})
# 단위는 「단위: X」나 괄호·대괄호 안의 짧은 토큰에서 읽고, 호환 문자(㎥ ㎍ ㎜)를 NFKC로 푼 모양이 아래 단위
# 사전의 조합(배수 접두 + 단위 + 제곱 숫자, '/'·'_'·'·'로 연결)일 때만 단위로 본다. '추가단위요금'의 '요금',
# '(PM10)'·'(1/2)'·'(YYYYMMDD)'는 단위가 아니다. 열 이름의 '면적(제곱미터)'·'사업비(천원)'도 같은 규칙이다.
_UNIT_LABELED = re.compile(r"(?<![가-힣])단위\s*[:：]?\s*\(?\s*([^\s,()\[\]]{1,14})")
_UNIT_BRACKETED = re.compile(r"[(\[]\s*([^()\[\]]{1,14}?)\s*[)\]]")
_UNIT_PART = re.compile(r"(\d+)?(천|만|백만|천만|억|십억|조)?(\D+?)([23])?")
_UNIT_BASES = frozenset({
    "%", "‰", "ppm", "ppb", "pphm", "mm", "cm", "m", "km", "ha", "kg", "g", "mg", "μg", "ug", "ng", "ton", "l", "ml",
    "kl", "kw", "kwh", "mw", "mwh", "gw", "gwh", "wh", "kv", "hpa", "pa", "kpa", "mpa", "db", "°c", "ph", "ntu", "el.m",
    "s", "sec", "min", "h", "hr", "ms", "toe", "tco2", "tco2eq", "kcal", "mj", "gj", "mbps", "gb", "mb", "cfu", "teu",
    "degree", "deg", "°", "celsius", "celcius", "μs",
    "psu", "fnu", "ftu", "bq", "gy", "sv", "hz",
    "원", "명", "건", "개", "개소", "곳", "대", "회", "가구", "세대", "호", "척", "마리", "그루", "권", "편", "병상", "필지",
    "톤", "퍼센트", "미터", "센티미터", "밀리미터", "킬로미터", "제곱미터", "세제곱미터", "제곱킬로미터", "헥타르", "킬로그램",
    "그램", "밀리그램", "마이크로그램", "리터", "밀리리터", "피피엠", "피피비", "도", "일", "년", "월", "개월", "주", "시간",
    "분", "초", "평", "배", "점", "인", "동", "와트", "픽셀", "바이트", "pt", "포인트",
})
# 혼자 쓰이면 단위인지 알 수 없는 한 글자(분모로만 받는다: m/s, mg/L).
_UNIT_DENOMINATOR_ONLY = frozenset({"l", "s", "h"})
# 시간 길이 단위. 이 단위가 붙은 *time·*day 열은 시각이 아니라 걸린 시간이다(도착예상시간[초]).
_DURATION_UNITS = frozenset({"s", "sec", "min", "h", "hr", "ms", "초", "분", "시간"})
_DATE_UNITS = frozenset({"년", "월", "일", "주", "개월"})
_CURRENCY_UNITS = frozenset({"원", "천원", "만원", "백만원", "억원", "십억원", "달러", "usd", "krw"})
# 더해서 뜻이 없는 양(농도·비율·온도·기압·표고). 통계는 평균·최소·최대만 낸다.
_NON_ADDITIVE_UNITS = frozenset({
    "%", "‰", "ppm", "ppb", "pphm", "db", "°c", "celsius", "celcius", "hpa", "pa", "kpa", "mpa", "ph", "ntu", "el.m",
    "degree", "deg", "°", "도", "퍼센트", "피피엠", "피피비", "μs", "pt", "포인트",
    "psu", "fnu", "ftu", "gy", "sv", "hz",
})
_NON_ADDITIVE_DESC = re.compile(r"농도|단가|요금|기온|온도|습도|속도|대기\s*시간|소요\s*시간|조위|수위|운량|관측\s*스케일|시간당|초당|분당")
# 통계 한정은 측정 대상에 붙을 때만 비가산 근거다. 그 값으로 나눈 빈도에는 전파하지 않는다.
_DESC_STATISTIC = re.compile(r"평균|최[고저대소다]")
# 도착·잔여 시간은 대상마다 남은 길이다. 작업시간의 누계와 구별한다.
_DESC_REMAINING_DURATION = re.compile(r"(?:도착\s*(?:예상|예정)?|남은|잔여)\s*시간")
_INDICATOR_WORD = re.compile(r"(?<![가-힣])([가-힣]*(?:지수|[율률]))(?![가-힣])")
# 행위를 세는 명사·사람을 가리키는 '자' 뒤의 수다. 해지+수의 글자를 지수로 나누지 않는다.
_COMPOUND_COUNT_WORD = re.compile(r"(?:해지|정지|중지|가입|등록|[가-힣]+자)\s*수$")
_INDEX_BASELINE = re.compile(r"기준\s*(?:값|연도|년도)|[=＝]\s*100")
# 기간 총량·누계와 뜻을 밝히지 않은 수치는 합산할 축을 알 수 없다.
_UNKNOWN_ADDITIVE_DESC = re.compile(r"누계|누적|(?:연간|월간|일간|년간).*?(?:량|건수|금액|총액)|^\s*수치\s*(?:값)?\s*$")
_ADDITIVE_DESC = re.compile(r"(?:대상|행)\s*간\s*합산\s*가능")
# 물리량 단위만으로는 대상의 속성인지 여러 대상의 양인지 모른다.
_PHYSICAL_QUANTITY_UNITS = frozenset({
    "mm", "cm", "m", "km", "mg", "g", "kg", "μg", "ug", "ng", "ton", "톤",
    "미터", "센티미터", "밀리미터", "킬로미터", "킬로그램", "그램", "밀리그램", "마이크로그램",
    "l", "ml", "kl", "리터", "밀리리터", "세제곱미터", "ha", "헥타르", "평", "제곱미터", "제곱킬로미터",
    "kcal", "mj", "gj", "wh", "kwh", "mwh", "gwh", "toe", "tco2", "tco2eq",
})
_SI_PHYSICAL_UNIT = re.compile(r"(?:[fpnμumcdhkgt]|da)?(?:g|m|l|j|cal|wh)")
# 물질량은 SI 접두와 전하 기호를 함께 읽는다. 판정에만 정규화하고 원 표기는 보존한다.
_SI_AMOUNT_UNIT = re.compile(r"(?:[qryzafpnμumcdhkgtpe]|da)?mol[+-]?")
_DESC_ADDITIVE_TOTAL = re.compile(r"합계|총계|총량|전체|총\s*(?:생산|배출|운송|공급|소비|면적|중량|무게|용량|길이|연장|열량|에너지)")
# 구간 조건 뒤의 대상만 잰다. '온도 구간의 면적'에서 온도는 면적을 나누는 조건이다.
_DESC_QUANTITY_SUBJECT = re.compile(r"(?:면적|건수|개수|인원(?:수)?|금액|수량|횟수|[가-힣]수)\s*$")
_DESC_DISTRIBUTION = re.compile(r"(?:구간|계급)(?:별|의)?|이하|이상|미만|초과")
_DESC_FREQUENCY_HEAD = re.compile(r"^(?:구간|계급)별\s*([가-힣]+수)\s+")
# '…에 도달한 대상의 개수'는 앞의 값이 아니라 조건을 만족한 대상을 센다.
_DESC_COUNTED_CONDITION = re.compile(r"(?:에|을|를)\s*[가-힣]*(?:한|된|하는|되는)\s+|동률\s*")
_DESC_PROPERTY = re.compile(r"(?:높이|너비|폭|두께|직경|지름|반경|[가-힣A-Za-z0-9]\s*길이)\s*$")
_DESC_LIMIT = re.compile(
    r"(?:허용|제한|한계|한도)[가-힣\s]*(?:하중|중량|무게|길이|높이|폭|너비|인원|수량|용량)\s*$"
    r"|(?:하중|중량|무게|적재|통행|인원|수량|용량)\s*(?:한도|한계|상한)\s*$"
)
_DESC_LOAD_PROPERTY = re.compile(r"하중\s*$|(?:적재|탑재)\s*(?:능력|중량|무게)\s*$|[가-힣A-Za-z0-9]\s*용량\s*$")
_DESC_PERFORMED_WEIGHT = re.compile(r"(?:총|누계|누적)|(?:한|된)\s*(?:하중|중량|무게)")
_DESC_WEIGHT = re.compile(r"(?:하중|중량|무게|용량)\s*(?:값)?\s*$")
_DESC_TOTAL_WEIGHT = re.compile(r"총\s*(?:하중|중량|무게|용량)\s*$")
_DESC_TOTAL_LENGTH = re.compile(r"(?:총\s*길이|길이\s*(?:총계|합계|합산)|총\s*연장)\s*$")
_DESC_UNCLEAR_QUANTITY = re.compile(r"^(?:길이|중량|무게|측정\s*값|관측\s*값)\s*$")
# 년·월 같은 기간 분모만으로는 총량인지 비율인지 모른다.
_PERIOD_DENOMINATORS = _DATE_UNITS
_DESC_PER_TARGET = re.compile(r"(?:[가-힣A-Za-z0-9]{2,}|명|인|건|개|대|회|초|분|일|월|년)(?<!담)(?<!해)당\s+")
_DESC_QUANTITY_TOTAL = re.compile(r"(?:건수|금액|총액|인원|총량|(?:공급|사용|소비|운송)량)\s*$")
_FIELD_OBSERVATION_DESC = re.compile(
    r"(?:비율|백분율|퍼센트|농도|전도도|함수율|토양\s*수분|주기|각도|(?:경사|굴절|입사|반사|회절|접촉)\s*각)\s*(?:값|치)?\s*$"
)
_FIELD_FEE_DESC = re.compile(r"(?:요금|(?:이용|대여|관람|임대|입장|사용|주차|대관|수강)료)\s*(?:\([^)]*\))?\s*$")
# 단위 없이도 수치인 지점 측정값. 행끼리 더해도 뜻이 없다(지진 규모·깊이, 조위·수위·파고).
# 설명이 오염물질 이름뿐인 열(부산 대기질 o3 '오존', pm10 '미세먼지')은 농도다. 경보 횟수 같은 다른 말이 붙으면 보지 않는다.
_FIELD_POLLUTANT = re.compile(
    r"^(?:미세먼지|초미세먼지|오존|이산화질소|아황산가스|일산화탄소|(?:총|분원성)?\s*대장균(?:군)?수?|PM-?10|PM-?2\.5|O3|NO2|SO2|CO)\s*(?:\([^)]*\))?\s*(?:농도|값|측정값)?\s*$",
    re.I,
)
# '대장균 측정값'·'수위 관측치'는 한 지점·시점에서 잰 값이다. 행끼리 더하지 않는다. 대상 말 없는 '관측 값'은
# 같은 행의 범주 열이 뜻을 정하는 값(기상청 obsrValue)일 수 있어 여기서 정하지 않는다.
_FIELD_MEASURED_DESC = re.compile(r"[가-힣A-Za-z0-9)]\s*(?:측정|관측)\s*(?:값|치)\s*$")
_FIELD_PAREN_MEASURE = re.compile(
    r"\s*(?:측정|관측)\s*(?:값|치)\s*\(([^()]*)\)\s*"
    r"(?:\(\s*단위\s*[:：]\s*([^()]*)\)\s*)?"
)
_FIELD_POINT_MEASURE = re.compile(
    # 최고풍속·최저기온·최대파고·평균수온·순간풍속처럼 한정어가 붙어도 같은 측정값이다(더하지 않는다).
    # '측정값-pH'처럼 측정값 머리말 뒤의 물리량도 같다.
    r"^(?:측정\s*값\s*[-:]?\s*)?(?:발생\s*)?(?:(?:일\s*)?(?:최고|최저|최대|최소|평균|순간)\s*)?"
    r"(?:(?:지하|깊이|심도)?\s*\d+(?:\.\d+)?\s*(?:cm|mm|m|미터|센티미터|층)\s*|(?:상|중|하)(?:부|층)\s*)?"
    r"(?:규모|진도|깊이|심도|조위|예측\s*조위|수위|파고|유의파고|수심|수온|기온|기압|풍속|염분|유속|운고|(?:전|중하층)?운량|관측\s*스케일|[pP][hH]|수소이온\s*농도"
    r"|이슬점\s*(?:온도)?|지면\s*온도|지중\s*온도|온도|증기압|시정|습도|상대\s*습도|(?:현지|해면)\s*기압)"
    r"(?:\s|\(|$)", re.I,
)
_NON_ADDITIVE_NAME = re.compile(r"(avg|average|mean|rate|ratio|pct|percent|temp|humid)")
_NUMERIC_NAME = re.compile(r"(amount|amt|price|prc|cnt|count|qty|area|ar$|rate|ratio|sum|tot|money|cost|fee|pay|val$|vl$)", re.I)

# 출력 전용 명명 관례. 요청인자의 기간·선행 연산 계약에는 쓰지 않는다.
_FIELD_DATE_SUFFIXES = (("year", "Y"), ("month", "M"), ("ym", "YM"), ("date", "YMD"),
                        ("dt", "YMD"), ("day", "YMD"), ("time", "HM"))
# 접미사는 이름 조각(camelCase·밑줄) 경계에서만 본다. 소문자 한 덩어리 이름의 끝 글자(sunrise의 se, utilcndt의
# dt, rjctResn의 sn)는 그 말이 아니다. 소문자 한 덩어리 식별자(nodeno·routeid)만 글자 끝으로 본다.
_FIELD_IDENTIFIER_TOKENS = frozenset({"pk", "sn", "seq", "id", "cd", "code", "no", "key"})
_FIELD_IDENTIFIER_SUFFIX = re.compile(r"(pk|sn|seq|id|cd|code|no|key)$")
_FIELD_IDENTIFIER_DESC = re.compile(r"(?:코드|식별자?|아이디|번호|기호|(?<![A-Za-z])ID)\s*$", re.I)
_FIELD_UNIT_SYMBOL_DESC = re.compile(r"(?:단위|수학|연산|부호)\s*기호\s*$")
_FIELD_NOT_IDENTIFIER_DESC = re.compile(r"사유|구분|기준\s*[년연]도")
_FIELD_CATEGORY_SUFFIX = re.compile(r"(grade(?:\d+h)?|flag|yn|type|category)$")
# '구분·등급·유형·여부·상태'가 한 낱말로 끝날 때만 범주다('연구분야수'의 '구분'은 아니다). 건수·인원·금액으로
# 끝나는 설명('1등급인원수')은 그 범주의 수량이다.
_FIELD_CATEGORY_DESC = re.compile(r"(상태|구분|등급|유형|여부)\s*(?:코드|명칭|명|값|정보)*(?![가-힣])")
_FIELD_CATEGORY_ROLE = re.compile(
    r"(?:분류|구분|등급|유형|여부|상태|반기|시간대|시각\s*구간|시간\s*구간)\s*(?:값|명칭|명|정보)?\s*\d*\s*$"
)
_FIELD_COUNT_DESC = re.compile(r"(?:(?<![호변])수|금액|액|량|인원|[율률])\s*$")
_FIELD_CODE_NAME_DESC = re.compile(r"코드\s*명")
# 무엇의 이름인 설명('단위명'·'품목명'). 인원을 세는 말(인원·인구·명수)이 있으면 아니다.
_DESC_NAME_LABEL = re.compile(r"[가-힣]{1,10}명$")
_DESC_PERSON_COUNT = re.compile(r"인원|인구|명수|사람\s*수|\d\s*명")
# 단위 크기와 가격 극값·단가. 행끼리 더해도 총량이 아니다.
_DESC_UNIT_SIZE = re.compile(r"^단위\s*(?:물량|중량|수량|용량|크기|무게|량)$")
_DESC_UNIT_PRICE = re.compile(r"(?:단가|(?:최고|최저|최대|최소|평균|중간|대표)\s*(?:가|가격|판매가|거래가|낙찰가|단가))$")
# 개수 단위와 그 개수를 직접 말하는 설명(운송건수(건)·근무인원(명)).
_COUNT_UNITS = frozenset({"건", "명", "개", "대", "회", "가구", "세대", "곳", "개소"})
_DESC_COUNT_WORD = re.compile(r"(?:건수|인원|개수|대수|횟수|가구\s*수|세대\s*수|수량|명수)")
# 순서를 매기는 값(순번·회차·차수)은 수량이 아니라 식별자다.
_FIELD_SERIAL_DESC = re.compile(r"순번|연번|일련|회차|차수|순서")
_FIELD_CODE_DESC = re.compile(r"자료\s*구분\s*코드|항목\s*코드")
_FIELD_CODE_REFERENCE = re.compile(r"코드값\s*(?:정보\s*)?참조|해당\s*코드의?\s*값")
_FIELD_NUMERIC_NAME = re.compile(r"value$")
_FIELD_NUMERIC_DESC = re.compile(r"수치\s*(?:값)?|금액|가격|면적|수량|건수|인원|비율|개수|합계|누계|농도|지수")
# 쉼표·빗금·쌍점이 든 괄호는 나열·코드표다('측정망 (도시대기, 국가배경농도)', '(1/2)'). 수치·범주 말은 그 밖에서만
# 본다. '(개수)' 같은 보충은 남긴다.
_PARENTHESIZED = re.compile(r"\([^()]*\)")
_PARENTHESIZED_LIST = re.compile(r"\([^()]*[,/:][^()]*\)")
_COLUMN_META = re.compile(r"\s·\s*(?:영문명|도메인\s*분류|최대\s*길이|단위)")
# 설명 전체가 지역 차원을 가리킬 때만 읽는다. '지역별 시설명'의 대상은 시설이다.
_FIELD_REGION_DIMENSION = re.compile(
    r"(?:지역|시\s*[·ㆍ/,-]?\s*도|시\s*[·ㆍ/,-]?\s*군\s*[·ㆍ/,-]?\s*구|행정\s*구역)"
    r"\s*(?:의\s*)?(?:명칭|이름|명|별(?:\s*(?:구분|분류|명칭|이름|명))?)?"
)
_DESC_LABEL_PAIR = re.compile(r"(.+?)(?:명칭|이름|명)\s*$")
_DESC_VALUE_PAIR = re.compile(r"(.+?)값\s*$")
_DESC_ITEM = re.compile(r"항목|지표")
# 단위 나열은 복합 단위의 '/'와 구별한다. 톤수·갯수도 단위를 가리키는 말이다.
_LISTED_UNIT_ALIASES = {"톤수": "톤", "ton": "톤", "t": "톤", "갯수": "개", "개수": "개"}
_UNIT_LIST_BRACKETED = re.compile(r"[(\[]([^()\[\]]+)[)\]]")
_UNIT_LIST_LABELED = re.compile(r"(?<![가-힣])단위\s*[:：]?\s*([^()\[\]\n]+)")
_UNIT_LIST_TRAILING = re.compile(r"([^\s,，()\[\]]+(?:\s*[,，]\s*[^\s,，()\[\]]+)+)\s*$")
# 파일데이터 컬럼 표의 「도메인분류: 수량_수」. 날짜/시간이 아닌 도메인이면 설명 문장의 날짜 말을 따르지 않는다.
_FIELD_DOMAIN = re.compile(r"도메인\s*분류\s*[:：]\s*([^\s·,]+)")
_SEPARATED_DATE = re.compile(r"\d{4}[-./]\d{2}(?:[-./]\d{2})?")
_FIELD_DATE_DESC = (
    (re.compile(r"[년연]\s*[-/]\s*월\s*[-/]\s*일.*시간\s*:\s*분"), "YMDHM"),
    # '배출요일'은 요일 나열(일+월+화)이고 '일시적다량폐기물'은 날짜가 아니다.
    # '이메일'·'첨부파일'의 끝 글자 '일'도 날짜가 아니다.
    (re.compile(r"[년연]\s*[-/]\s*월\s*[-/]\s*일|일자(?!리)|날짜|[가-힣]+(?<!요)(?<!메)(?<!파)일\s*$"), "YMD"),
    (re.compile(r"일시(?!적)"), "YMDHM"),
    # 시각장애·시각적·시각화의 '시각'은 시간이 아니다.
    (re.compile(r"시각(?!\s*(?:장애|적|화|디자인))|HH24MI|HHMM|시분", re.I), "HM"),
    # '2022년 12월'의 끝말은 달 번호가 아니다. 월 역할과 독립된 1~12 범위만 읽는다.
    (re.compile(r"(?:^|[^\d\s개])\s*월\s*(?:번호|1\s*~\s*12)?\s*$|^\s*1\s*~\s*12\s*월\s*$"), "M"),
    (re.compile(r"^\s*일\s*$"), "D"),
)
_FIELD_DATE_ROLE = re.compile(
    r"(?:일자|날짜|시각|일시|시분|[가-힣]+(?<!요)(?<!메)(?<!파)일|(?<!개)월\s*(?:번호)?)\s*\]?\s*$"
)
# 설명이 '…시간'으로 끝나면 시각일 수도 걸린 시간일 수도 있다(일조시간 8.3). 예 값이 시각 꼴일 때만 시각이다.
_DESC_HOURS = re.compile(r"시간\s*$")
_DESC_DURATION = re.compile(r"(소요|일조|대기|처리|운행|작업|체류|누적|합계|총|평균|걸리는|걸린)\s*시간\s*$")
# 요금표의 기본·추가·단위 시간(주차 10분 500원)은 걸린 시간이지만 단위가 분인 경우가 많다. 단위를 짐작하지 않는다.
_DESC_FEE_DURATION = re.compile(r"(기본|추가|단위|회차|무료)\s*시간\s*$")
_DESC_CLOCK_WORDS = re.compile(r"시각(?!\s*(?:장애|적|화|디자인))|일시(?!적)|시분")
# 일이 일어난 순간을 말하는 '…시간'(통보시간·측정시간·도착시간)은 시각이다.
_DESC_TIME_POINT = re.compile(r"(통보|측정|발표|발령|해제|관측|기준|도착|출발|시작|종료|개시|마감|접수|발생|입력|수신|갱신|생성|예보|등록|처리)\s*시간\s*$")
# 되풀이되는 쉬는 날(휴관일·휴무일·정기휴일). 예 값이 날짜가 아니면 요일·규칙 범주다.
_DESC_RECURRING_DAY = re.compile(r"(?:휴무|휴관|휴업|휴장|정기\s*휴|쉬는)\s*(?:일|요일|날)\s*$")
_DESC_CLOCK_FORMAT = re.compile(r"HH\s*:?\s*MI|HHMM|hhmm|HH24|\d{1,2}:\d{2}")
# 연락처(전화·팩스·이메일·누리집)는 수도 날짜도 아닌 식별 값이다(문의전화 129를 더하지 않는다).
_DESC_CONTACT = re.compile(r"(전화|연락처|문의처|팩스|휴대\s*폰|핸드폰|이메일|전자\s*우편|e-?mail|누리집|홈페이지)", re.I)
_CONTACT_TOKENS = frozenset({"tel", "telno", "phone", "fax", "faxno", "email", "mail", "hmpg", "homepage", "url"})
# 요일 나열('평일+토요일')은 날짜가 아니라 범주다.
_DESC_WEEKDAY = re.compile(r"요일\s*$")
# 시설·사업의 일이 일어난 날(설립·개설·허가). 자료가 관측한 기간 축이 아니므로 기간 합산 경고에 쓰지 않는다.
_DESC_EVENT_DATE = re.compile(r"(설립|개설|설치|준공|개원|개관|창립|지정|인가|허가|등록|취득|폐업|휴업|착공)")
# 자료 이력은 관측 기간이나 업무 분류가 아니다.
_DESC_HISTORY = re.compile(r"(?:자료|데이터)\s*(?:최종\s*)?(?:수정|갱신|등록|생성|변경)|(?:최종\s*)?(?:수정|갱신)\s*(?:일|시|구분)")
_DESC_OBSERVATION = re.compile(r"관측|측정|통계|집계|기준\s*(?:년|연|월|일|시|날짜)")
_DESC_STOCK = re.compile(r"(?:재고(?:량|수량|수)?|저수량|보유\s*(?:수량|대수|인원)|(?:현재|시점|잔여)\s*(?:수량|인원|대수)|인구\s*수?)\s*$")
_DESC_SNAPSHOT_PERSON = re.compile(r"(?:시점|현재|월말|연말|기준일).*?(?:인원|인구|사람\s*수|[가-힣]+자\s*수)")
_DESC_REFERENCE_VALUE = re.compile(r"(?:제도\s*)?기준\s*[가-힣]*(?:금액|단가|한도|값)|(?:단가|상한액|한도액)\s*$")
_CLOCK_EXAMPLE = re.compile(r"(?:[01][0-9]|2[0-3]):?[0-5][0-9]")
_NUMBER_EXAMPLE = re.compile(r"-?\d+(?:\.\d+)?")
# 월별로 펼친 열(1월~12월, jan~dec)은 그 달의 수량이지 날짜가 아니다.
_MONTH_PIVOT_DESC = re.compile(r"^\s*(?:[1-9]|1[0-2])\s*월\s*$")
_AMBIGUOUS_PERIOD_DESC = re.compile(r"^\s*(?:당|해당|전|이번|지난)\s*(?:년\s*동\s*월|월|년|분기)\s*(?:누계|누적)?\s*$")
_MONTH_NAMES = frozenset({"jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
                          "january", "february", "march", "april", "june", "july", "august", "september", "october",
                          "november", "december"})
# 방향(풍향·방위)은 각도·16방위라 더하지 않는다.
_DESC_DIRECTION = re.compile(r"(풍향|파향|유향|방위|방향)\s*(각(?:도)?|코드|명|값)?\s*$")
_DIRECTION_TOKENS = frozenset({"dir", "direction", "wdir"})
# 평면 직각 좌표(TM·UTM-K·중부원점, X·Y좌표). 위경도가 아니고 더하지 않는다.
_DESC_PROJECTED = re.compile(
    r"(?<![A-Za-z])U?TM(?![A-Za-z])|중부\s*원점|EPSG|GRS\s*80|(?<![A-Za-z])[XY]\s*좌표|좌표\s*\(?\s*[XY](?![A-Za-z])|좌표\s*값", re.I
)
_COORDINATE_TOKENS = {"x": "x", "y": "y", "xcrd": "x", "ycrd": "y", "xcord": "x", "ycord": "y", "crdx": "x", "crdy": "y",
                      "xcnts": "x", "ydnts": "y"}
_DESC_LAT = re.compile(r"위도")
_LAT_NAMES = frozenset({"lat", "latitude", "mapy", "ypos", "wgs84lat", "gpslati", "la"})


def _unit_key(token: str) -> str:
    """단위 토큰을 비교용 모양으로(㎥ → m3, ㎍ → μg, ℃ → °c)."""
    return unicodedata.normalize("NFKC", token).lower().replace("µ", "μ").strip()


def _physical_unit(base: str) -> bool:
    return base in _PHYSICAL_QUANTITY_UNITS or bool(_SI_PHYSICAL_UNIT.fullmatch(base) or _SI_AMOUNT_UNIT.fullmatch(base))


def _is_unit(token: str) -> bool:
    parts = re.split(r"[/_·*]", _unit_key(token))
    for index, part in enumerate(parts):
        found = _UNIT_PART.fullmatch(part.strip())
        if not found or not (found.group(3) in _UNIT_BASES or _physical_unit(found.group(3))) or found.group(1) and index == 0:
            return False
        if len(parts) == 1 and found.group(3) in _UNIT_DENOMINATOR_ONLY:
            return False
    return True


def _listed_unit_key(token: str) -> str:
    key = _unit_key(token)
    return _LISTED_UNIT_ALIASES.get(key, key if _is_unit(token) else "")


def _multiple_units(description: str) -> bool:
    """나열한 말이 모두 단위이며 서로 다를 때만 혼합 단위다."""
    explicit = {_unit_key(match[1]) for rx in (_UNIT_LABELED, _UNIT_BRACKETED)
                for match in rx.finditer(description) if _is_unit(match[1])}
    if len(explicit) > 1:
        return True
    # 톤(t)의 괄호 보충은 별도 단위가 아니다. 바깥 나열만 남긴다.
    text = _PARENTHESIZED.sub(
        lambda found: "" if _listed_unit_key(found.group()[1:-1]) else found.group(), description)
    for rx in (_UNIT_LIST_BRACKETED, _UNIT_LIST_LABELED, _UNIT_LIST_TRAILING):
        for found in rx.finditer(text):
            listed = re.sub(r"^\s*단위\s*[:：]?\s*", "", found.group(1))
            parts = re.split(r"[,，]", listed)
            units = [_listed_unit_key(part.strip()) for part in parts]
            if len(parts) > 1 and all(units) and len(set(units)) > 1:
                return True
    return False


def _parenthesized_measure(description: str) -> re.Match[str] | None:
    """측정값(대상)의 대상은 남긴다. 단위·코드표·총량 보충은 아니다."""
    found = _FIELD_PAREN_MEASURE.fullmatch(_COLUMN_META.split(description)[0])
    if not found:
        return None
    subject = found.group(1).strip()
    if (not subject or re.search(r"[,，/:：]|단위|코드|참조", subject)
            or _is_unit(subject) or _DESC_QUANTITY_TOTAL.search(subject)):
        return None
    return found


def field_unit(name: str, description: str) -> str:
    """설명·열 이름의 단위. 관측 대상 뒤의 명시 단위는 대상수/100㎖도 읽는다."""
    if _multiple_units(description):
        return ""
    for text in (description, name):
        for rx in (_UNIT_LABELED, _UNIT_BRACKETED):
            for found in rx.finditer(text):
                if found.group(1) == "MM" and (_DESC_COMPOUND_YM.search(text) or _DESC_COMPOUND_YMD.search(text)):
                    continue  # 연도(YYYY)와 월(MM)의 MM은 밀리미터가 아니다.
                if _is_unit(found.group(1)):
                    return found.group(1).strip()
    if measured := _parenthesized_measure(description):
        unit = (measured.group(2) or "").strip()
        numerator, slash, denominator = unit.partition("/")
        # 대상 이름인 분자는 사전에 없어도 된다. 분모는 알려진 단위 조합이어야 한다.
        if slash and re.fullmatch(r"[가-힣A-Za-z][가-힣A-Za-z0-9]*", numerator) and _is_unit("개/" + denominator):
            return unit
    return ""


def _unit_column(name: str, normalized: str, response_fields: Iterable[dict[str, Any]]) -> str:
    """같은 연산에서 이 열의 단위를 값으로 담은 열(soxRst ↔ soxUnit, mesurValue ↔ mesurUnit).

    단위 열 이름에서 unit·단위를 뗀 줄기가 이 열 이름의 앞부분일 때만 잇는다. 줄기 없는 'unit' 열은 수치 열이
    하나뿐일 때만 그 열의 단위로 본다.
    """
    stems: dict[str, str] = {}
    for field in response_fields:
        other = _text(field, "name") if isinstance(field, dict) else ""
        key = normalize(other)
        if other and key != normalized and key.endswith(("unit", "단위")) and key not in _PAGING_NAMES:
            stems[key[: -4 if key.endswith("unit") else -2]] = other
    if normalized in _PAGING_NAMES:
        return ""
    for stem, other in stems.items():
        if stem and len(stem) >= 2 and normalized.startswith(stem):
            return other
    if "" in stems:
        names = [normalize(_text(f, "name")) for f in response_fields if isinstance(f, dict)]
        measures = [key for key in names if _NUMERIC_NAME.search(key) or _FIELD_NUMERIC_NAME.search(key)]
        if measures == [normalized]:
            return stems[""]
    return ""


def _coordinate(name: str, normalized: str, description: str, example: str) -> dict[str, Any] | None:
    """위경도·평면 좌표 출력. 이름이 위경도 사전에 있거나 설명이 위도·경도·X/Y 좌표를 말할 때만 본다."""
    if normalized in _LATLON_NAMES:
        lat = normalized in _LAT_NAMES
        return {"kind": "region", "code_system": "latlon", "axis": "lat" if lat else "lon", "evidence": "name"}
    if _DESC_NOT_POINT.search(description) or _DESC_DATE_HINT.search(description) or _FIELD_COUNT_DESC.search(
        _PARENTHESIZED.sub("", description)) or "개수" in description:
        return None
    tokens = _name_tokens(name)
    last = tokens[-1] if tokens else ""
    axis = _COORDINATE_TOKENS.get(last) or _COORDINATE_TOKENS.get(normalized)
    if axis and description and not re.search(r"좌표|[XY]|위치", description):
        # 이름이 x·y여도 설명이 다른 양(배출량)을 말하면 좌표가 아니다.
        axis = None
    try:
        value = float(example) if example else None
    except ValueError:
        value = None
    if _DESC_LATLON.search(description):
        return {"kind": "region", "code_system": "latlon", "axis": "lat" if _DESC_LAT.search(description) else "lon",
                "evidence": "description"}
    if axis and "예보" in description and _DESC_GRID.search(description):
        return {"kind": "region", "code_system": "kma_grid", "axis": axis, "evidence": "description"}
    projected = bool(_DESC_PROJECTED.search(description))
    if not (axis or projected):
        return None
    if value is not None and (33 <= value <= 39 or 124 <= value <= 132):
        # X·Y로 적었지만 값이 위경도 범위다(posX 127.03 같은 경도).
        return {"kind": "region", "code_system": "latlon", "axis": "lat" if value <= 39 else "lon", "evidence": "example"}
    if not axis:
        axis = "x" if "X" in description and "Y" not in description else "y" if "Y" in description and "X" not in description else ""
    semantic: dict[str, Any] = {"kind": "region", "code_system": "projected", "evidence": "description" if projected else "name"}
    if axis:
        semantic["axis"] = axis
    return semantic


def _identifier_name(name: str, normalized: str, description: str) -> bool:
    """이름 끝의 식별자 말. 여러 조각 이름에서 sn은 그 조각일 때만이다(rjctResn 사유·bizDvsn 구분)."""
    tokens = [token for token in _name_tokens(name) if not token.isdigit()]
    last = tokens[-1] if len(tokens) > 1 else normalized
    found = _FIELD_IDENTIFIER_SUFFIX.search(last)
    if not found:
        return False
    if len(tokens) > 1 and last in _FIELD_IDENTIFIER_TOKENS:
        return True
    # 조각 안의 짧은 끝 글자(sn·no·id)는 설명이 사유·구분·기준년도를 말하면 그 말이다(wrttimeid 기준년도).
    return not (found.group(1) in ("sn", "no", "id") and (
        _FIELD_NOT_IDENTIFIER_DESC.search(description) or len(tokens) > 1 and found.group(1) == "sn"))


def _date_suffix(name: str, normalized: str, example: str, description: str) -> str:
    """날짜 접미사는 이름 조각 전체일 때만 본다. 설명 없는 dt 약어는 기존 관례를 따른다."""
    tokens = _name_tokens(name)
    for suffix, granularity in _FIELD_DATE_SUFFIXES:
        if not normalized.endswith(suffix):
            continue
        if normalized == suffix or tokens and tokens[-1] == suffix or suffix == "dt" and not description:
            return granularity
    return ""


def _object_measure(description: str) -> bool:
    """대상의 크기·한계다. 초과 건수나 총 길이와 구별한다."""
    bare = _PARENTHESIZED.sub("", _COLUMN_META.split(description)[0]).strip()
    return bool(_DESC_LIMIT.search(bare) or _DESC_PROPERTY.search(bare) and not _DESC_TOTAL_LENGTH.search(bare)
                or _DESC_LOAD_PROPERTY.search(bare) and not (_DESC_PERFORMED_WEIGHT.search(bare) or _DESC_QUANTITY_TOTAL.search(bare)))


def _label_column(row: dict[str, Any], response_fields: list[dict[str, Any]]) -> str:
    """설명이 같은 항목의 이름/값 짝을 밝힐 때만 잇는다."""
    source = _text(row, "description")
    bare = _PARENTHESIZED.sub("", _COLUMN_META.split(source)[0]).strip()
    mixed = _multiple_units(source) and not _DESC_LABEL_PAIR.fullmatch(bare)
    value = _DESC_VALUE_PAIR.fullmatch(bare)
    if not value and not mixed:
        return ""
    stem = normalize(value.group(1)) if value else ""
    parent = _text(row, "path").rpartition(".")[0]
    labels = []
    values = [] if row in response_fields else [_text(row, "name")]
    for field in response_fields:
        if not isinstance(field, dict):
            continue
        if parent != _text(field, "path").rpartition(".")[0]:
            continue
        if mixed and _text(field, "name") == _text(row, "name"):
            continue
        description = _PARENTHESIZED.sub("", _COLUMN_META.split(_text(field, "description"))[0]).strip()
        label = _DESC_LABEL_PAIR.fullmatch(description)
        other_value = _DESC_VALUE_PAIR.fullmatch(description)
        if mixed:
            # 혼합 단위 값은 여러 열이어도 된다. 같은 객체의 유일한 항목 이름만 잇는다.
            enumerated = [part.strip() for part in re.split(r"[,，]", description)]
            label_matches = label and (normalize(label.group(1)) == stem if value
                                       else _DESC_ITEM.fullmatch(label.group(1).strip()))
            if (label_matches or
                    not value and _DESC_ITEM.search(bare) and len(enumerated) > 1 and all(enumerated)
                    and not _multiple_units(description)):
                labels.append(_text(field, "name"))
            continue
        if label and normalize(label.group(1)) == stem:
            labels.append(_text(field, "name"))
        if other_value and normalize(other_value.group(1)) == stem:
            values.append(_text(field, "name"))
    return labels[0] if len(labels) == 1 and (mixed or len(values) == 1) and labels[0] else ""


def _observation_measure(description: str) -> bool:
    """깊이·층 보충이 붙어도 같은 관측량이다. 관측 건수·금액은 따로 센다."""
    bare = _PARENTHESIZED.sub("", _COLUMN_META.split(description)[0]).strip()
    return not _DESC_QUANTITY_TOTAL.search(bare) and bool(
        _parenthesized_measure(description)
        or _FIELD_POINT_MEASURE.search(bare) or _FIELD_OBSERVATION_DESC.search(bare)
        or _FIELD_MEASURED_DESC.search(bare) or _FIELD_POLLUTANT.match(bare))


def _measured_subject(description: str) -> str:
    """구간 조건은 덜고 값의 대상과 그 뒤의 한정어를 남긴다."""
    plain = _PARENTHESIZED_LIST.sub("", _COLUMN_META.split(description)[0])
    bare = _PARENTHESIZED.sub("", plain).strip()
    frequency = _DESC_FREQUENCY_HEAD.match(bare)
    if frequency:
        return frequency.group(1)
    subject = _DESC_QUANTITY_SUBJECT.search(bare.split(",", 1)[0].strip())
    if subject:
        prefix = bare[:subject.start()]
        conditions = [*_DESC_DISTRIBUTION.finditer(prefix), *_DESC_COUNTED_CONDITION.finditer(prefix)]
        if conditions:
            return bare[max(match.end() for match in conditions):].lstrip("별의 _-:：")
    return plain


def _measure_role(semantic: dict[str, Any], unit: str, description: str, normalized: str) -> None:
    """수치 형식과, 무엇을 센 값인지 확인한 설명을 구별한다."""
    plain = _measured_subject(description)
    bare = _PARENTHESIZED.sub("", plain).strip()
    semantic.pop("measure_role", None)
    semantic["role_evidence"] = "unit" if unit else "name" if semantic.get("evidence") == "name" else "structure"
    if _FIELD_DATE_ROLE.search(bare) or _DESC_HOURS.search(bare) and _DESC_CLOCK_FORMAT.search(description):
        return
    if _DESC_HOURS.search(bare) and (_unit_key(unit) in _DURATION_UNITS or _DESC_DURATION.search(bare)):
        semantic.update(measure_role="measure", role_evidence="description")
        return
    indicator = any(not _COMPOUND_COUNT_WORD.search(match.group(1)) for match in _INDICATOR_WORD.finditer(plain))
    if (_DESC_STATISTIC.search(plain) or _NON_ADDITIVE_DESC.search(plain) or indicator or _DESC_PER_TARGET.search(bare)
            or _observation_measure(plain) or _object_measure(plain) or _FIELD_FEE_DESC.search(plain)
            or _DESC_REFERENCE_VALUE.search(bare) or _DESC_UNIT_SIZE.search(bare) or _DESC_UNIT_PRICE.search(bare)):
        semantic.update(measure_role="measure", role_evidence="description")
    elif (_ADDITIVE_DESC.search(plain) or _DESC_QUANTITY_TOTAL.search(bare) or _DESC_COUNT_WORD.search(bare)
          or _DESC_ADDITIVE_TOTAL.search(bare) or _DESC_TOTAL_WEIGHT.search(bare) or bare.endswith("수") and not indicator):
        semantic.update(measure_role="quantity", role_evidence="description")
    elif (_DESC_WEIGHT.search(bare) or _DESC_STOCK.search(bare)
          or any(not re.fullmatch(r"수치\s*(?:값)?", match.group()) for match in _FIELD_NUMERIC_DESC.finditer(bare))):
        semantic.update(measure_role="measure", role_evidence="description")


def _numeric(semantic: dict[str, Any], unit: str, description: str, unit_column: str, normalized: str) -> dict[str, Any]:
    _measure_role(semantic, unit, description, normalized)
    if unit:
        semantic["unit"] = unit
    if unit_column:
        semantic["unit_field"] = unit_column
    key = _unit_key(unit)
    plain = _measured_subject(description)
    bare = _PARENTHESIZED.sub("", plain).strip()
    if _DESC_STOCK.search(bare):
        # 대상 간 합산 가능성과 시점 값의 기간 합산은 별개다.
        semantic["temporal_kind"] = "stock"
    if _DESC_SNAPSHOT_PERSON.search(bare):
        semantic["temporal_kind"] = "stock"
    if _DESC_REFERENCE_VALUE.search(bare) and not re.search(r"실제|지급\s*(?:총액|총금액)", bare):
        semantic.update(temporal_kind="reference", additive=False)
        return semantic
    parts = re.split(r"[/_·*]", key)
    denominators = [_UNIT_PART.fullmatch(part) for part in parts[1:]]
    rate = any(part and (part.group(3) not in _PERIOD_DENOMINATORS or part.group(4)) for part in denominators)
    indicator = any(not _COMPOUND_COUNT_WORD.search(match.group(1)) for match in _INDICATOR_WORD.finditer(plain))
    if indicator and not _INDEX_BASELINE.search(plain) and key in _COUNT_UNITS:
        # 셈 단위가 약한 지표 말보다 앞선다. 정수 예 값만으로 지수를 건수로 바꾸지는 않는다.
        indicator = False
    non_additive_desc = _DESC_STATISTIC.search(plain) or (
        (_NON_ADDITIVE_DESC.search(plain) or indicator) and not _DESC_QUANTITY_TOTAL.search(bare))
    if (key in _NON_ADDITIVE_UNITS or rate or non_additive_desc or _DESC_PER_TARGET.search(bare)
            or key in _DURATION_UNITS and _DESC_REMAINING_DURATION.search(plain)
            or _observation_measure(plain)
            or _object_measure(plain)
            or not bare and _NON_ADDITIVE_NAME.search(normalized) or _FIELD_FEE_DESC.search(description)):
        # 관측값·대상 속성·한계·단가는 행끼리 더해도 총량이 아니다.
        semantic["additive"] = False
    elif _ADDITIVE_DESC.search(plain):
        semantic["additive"] = True
    elif re.search(r"[가-힣]+자\s*수\s*$", bare) and not semantic.get("temporal_kind") and not re.search(r"기간\s*(?:발생|신규)|실제\s*발생", bare):
        semantic["additive"] = None
    elif (len(parts) > 1 or _UNKNOWN_ADDITIVE_DESC.search(plain) or _DESC_UNCLEAR_QUANTITY.fullmatch(bare)
          or _DESC_WEIGHT.search(bare) and not (_DESC_TOTAL_WEIGHT.search(bare) or _DESC_QUANTITY_TOTAL.search(bare))
          or (physical := _UNIT_PART.fullmatch(key)) and _physical_unit(physical.group(3)) and not (
              _DESC_QUANTITY_TOTAL.search(bare) or _DESC_COUNT_WORD.search(bare) or _DESC_ADDITIVE_TOTAL.search(bare))):
        # 빗금만으로 비가산이라 하지 않는다. kg/년 같은 기간 총량은 합산할 축이 불명이다.
        semantic["additive"] = None
    elif (_DESC_QUANTITY_TOTAL.search(bare) or _DESC_COUNT_WORD.search(bare)
          or _DESC_ADDITIVE_TOTAL.search(bare) or _DESC_TOTAL_WEIGHT.search(bare)
          or bare.endswith("수") and not indicator):
        semantic["additive"] = True
    elif key in _COUNT_UNITS | _CURRENCY_UNITS:
        semantic.update(additive=None, role_evidence="unit")
    else:
        semantic["additive"] = None
    return semantic


def numbered_code_axes(fields):
    """번호 붙은 코드/이름 짝. 두 짝 이상일 때 구조 근거로 분류 축을 확인한다."""
    names = {str(f.get("name") or "") for f in fields if isinstance(f, dict)}
    groups = {}
    for name in names:
        matched = re.fullmatch(r"([A-Za-z]+)([1-9][0-9]*)", name)
        if matched and name + "_NM" in names:
            groups.setdefault(matched[1], []).append(name)
    return sorted(name for values in groups.values() if len(values) >= 2 for name in values)


def field_semantic(
    row: dict[str, Any], response_fields: Iterable[dict[str, Any]] = (),
    document: dict[str, Any] | None = None, operation: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """문서 정의를 같은 연산의 유일한 출력 열에만 결속한다."""
    if not _text(row, "description") and re.search(r"[가-힣]", _text(row, "name")):
        row = {**row, "description": _text(row, "name")}
    fields = list(response_fields) or [row]
    info = (document or {}).get("info") or {}
    texts = [_text(info, key) for key in ("설명", "유의사항", "기타 유의사항")]
    texts += [_text(operation or {}, key) for key in ("summary", "description")]
    aliases: dict[str, set[str]] = {}
    for field in fields:
        name = _text(field, "name")
        description = _PARENTHESIZED.sub("", _COLUMN_META.split(_text(field, "description"))[0]).strip()
        for alias in (name, description):
            if alias:
                aliases.setdefault(alias, set()).add(name)
    names = list(dict.fromkeys(_text(field, "name") for field in fields))
    tokens = {name: f"@{index}@" for index, name in enumerate(names)}
    resolved = {alias: tokens[next(iter(found))] for alias, found in aliases.items() if len(found) == 1}
    pattern = (re.compile(r"(?<![가-힣A-Za-z0-9_])(?:" + "|".join(
        re.escape(alias) for alias in sorted(resolved, key=len, reverse=True))
        + r")(?=$|[\s:：,/(]|[은는이가의를에])") if resolved else None)
    clauses = []
    for text in texts:
        for clause in re.split(r"(?<=[.!?])\s+|[\n;]", text):
            if clause.strip():
                clauses.append((clause.strip(), pattern.sub(lambda match: resolved[match.group()], clause) if pattern else clause))
    token = tokens.get(_text(row, "name"), "")
    scoped = [(raw, marked) for raw, marked in clauses if token and token in marked]
    # 한 열만 정의한 문장은 수치의 시간 성격을 밝히는 근거로도 쓴다.
    definitions = [raw for raw, marked in scoped if set(re.findall(r"@\d+@", marked)) == {token}
                   and re.match(re.escape(token) + r"(?:은|는|이란|의|\s*[:：])", marked)]
    description = _text(row, "description")
    semantic = _field_semantic(row, fields)
    if semantic and semantic.get("kind") == "numeric" and definitions:
        semantic = _numeric(dict(semantic), semantic.get("unit", ""), " ".join(definitions) + " " + description,
                            semantic.get("unit_field", ""), normalize(_text(row, "name")))
    if not semantic or semantic.get("kind") == "category" and not semantic.get("role"):
        enumerations = [marked for _, marked in scoped if re.match(re.escape(token) + r"\s*[:：]", marked)
                        and len(re.split(r"[,，]", marked)) >= 2 and not re.search(r"단위|결측|누락", marked)]
        if enumerations and (not _DESC_NAME_LABEL.search(_COLUMN_META.split(description)[0].strip())
                             or any(re.search(r"분류|지표", raw) for raw, _ in scoped)):
            semantic = {"kind": "category", "role": "measurement_axis" if any(
                re.search(r"지표|측정\s*항목", raw) for raw, _ in scoped) else "classification_axis", "evidence": "document"}
    if not semantic:
        return None
    if semantic.get("kind") != "numeric":
        return semantic
    units = set()
    if _multiple_units(description):
        units.update(match[1] for regex in (_UNIT_LABELED, _UNIT_BRACKETED)
                     for match in regex.finditer(description) if _is_unit(match[1]))
    for _, marked in scoped:
        match = re.search(re.escape(token) + r"(?:은|는|의)?\s*(?:수량\s*)?(?:단위\s*(?:는|은|[:：])?\s*([^\s.,]+)|([^\s.,]+)\s*단위)", marked)
        if match:
            unit = (match.group(1) or match.group(2)).rstrip("이다")
            if _is_unit(unit):
                units.add(unit)
    if semantic.get("unit"):
        units.add(semantic["unit"])
    if len(units) == 1:
        semantic = _numeric(semantic, next(iter(units)), " ".join(definitions) + " " + description,
                            semantic.get("unit_field", ""), normalize(_text(row, "name")))
        if scoped:
            semantic["unit_evidence"] = "document"
    elif len(units) > 1:
        semantic.pop("unit", None)
        semantic["unit_conflict"] = "열 설명과 문서의 단위 선언이 충돌합니다."
    missing = []
    local_missing = re.search(r"(?:결측값|누락값)\s*[:：=]\s*(-?\d+(?:\.\d+)?)", description)
    if local_missing:
        missing.append(local_missing.group(1))
    for raw, marked in scoped:
        match = re.search(re.escape(token) + r"(?:의|은|는)?\s*(?:결측값|누락값)\s*(?:은|는|[:：])?\s*(-?\d+(?:\.\d+)?)", marked)
        if match:
            missing.append(match.group(1))
    if missing:
        semantic["missing_values"] = list(dict.fromkeys(missing))
    # 비율과 부분집합은 별도 정의다. 이름이나 숫자 모양으로 관계를 채우지 않는다.
    ratios = []
    inverse = {value: key for key, value in tokens.items()}
    for raw, marked in scoped:
        match = re.search(re.escape(token) + r"(?:은|는|\s*[:：=])\s*(@\d+@)\s*대비\s*(@\d+@)(?:의)?\s*비율", marked)
        formula = re.search(re.escape(token) + r"\s*[:：=]\s*(@\d+@)\s*/\s*(@\d+@)", marked)
        if match or formula:
            denominator, numerator = match.groups() if match else tuple(reversed(formula.groups()))
            subset = any(re.search(re.escape(numerator) + r"(?:은|는)\s*" + re.escape(denominator)
                                  + r"의\s*부분집합", clause) for _, clause in clauses)
            ratios.append({"numerator": inverse[numerator], "denominator": inverse[denominator],
                           "subset": subset, "scope": "same_row", "evidence": raw})
    pairs = {(item["numerator"], item["denominator"]) for item in ratios}
    if len(pairs) == 1 and _text(row, "name") not in next(iter(pairs)):
        semantic["ratio"] = ratios[0]
    elif re.search(r"비율|[율률]\s*$", description) or semantic.get("unit") in {"%", "퍼센트"}:
        semantic["validity_unverified"] = "분자·분모의 유일한 대응 근거가 없어 0의 유효성을 확인하지 못했습니다."
    if scoped:
        semantic["document_evidence"] = [raw for raw, _ in scoped]
    previous_role = {key: semantic[key] for key in ("measure_role", "role_evidence") if key in semantic}
    _measure_role(semantic, semantic.get("unit", ""), description, normalize(_text(row, "name")))
    if semantic.get("role_evidence") != "description" and previous_role.get("role_evidence") == "description":
        semantic.update(previous_role)
    return semantic


def _field_semantic(
    row: dict[str, Any], response_fields: Iterable[dict[str, Any]] = ()
) -> dict[str, Any] | None:
    """출력값 하나의 의미. 다른 열에 뜻을 맡긴 값은 같은 연산의 출력에서만 확인한다."""
    name = _text(row, "name")
    normalized = normalize(name)
    description = _text(row, "description")
    if _text(row, "type").lower() in {"array", "list", "object"}:
        roles = [role for role, pattern in (
            ("column_labels", r"(?:열|컬럼|필드|항목)\s*(?:이름|명칭|라벨|설명)\s*(?:목록|매핑|정보)"),
            ("data", r"(?:자료|데이터|업무)\s*(?:행\s*)?목록"),
            ("control", r"(?:제어|요청\s*조건|검색\s*조건)\s*(?:목록|정보)"),
        ) if re.search(pattern, description)]
        if len(roles) == 1:
            return {"kind": "collection", "role": roles[0], "evidence": "description"}
    if not normalized or normalized in ("resultcode", "resultmsg", "totalcount", "numofrows", "pageno"):
        return None
    if _DESC_TOTAL_COUNT.search(_COLUMN_META.split(description)[0]):
        # 응답 봉투의 전체 건수(권익위 resultCount 「전체건수」). 소비자는 이 표시로 건수 필드를 고른다.
        return {"kind": "total_count", "evidence": "description"}
    response_fields = list(response_fields)
    example = _text(row, "example") or _text(row, "default")
    # 괄호 안 나열('(SO2, O3 농도)')·보충과 파일 컬럼 표의 꼬리(· 영문명 · 도메인분류 · 최대길이)는
    # 수치·범주 판단에 쓰지 않는다.
    plain = _PARENTHESIZED_LIST.sub("", _COLUMN_META.split(description)[0])
    bare = _PARENTHESIZED.sub("", _COLUMN_META.split(description)[0]).strip()
    unit = field_unit(name, description)
    numeric_type = _text(row, "type").lower() in _NUMERIC_TYPES
    measured = bool(_observation_measure(description) or _FIELD_NUMERIC_DESC.search(plain)
                    or _FIELD_COUNT_DESC.search(bare) or unit and _unit_key(unit) not in _DATE_UNITS | _DURATION_UNITS)
    paired_axes = numbered_code_axes(response_fields)
    if not measured and name in paired_axes:
        return {"kind": "category", "role": "classification_axis", "label_field": name + "_NM", "evidence": "structure"}
    if not measured and name.endswith("_NM") and name[:-3] in paired_axes:
        return {"kind": "category", "role": "classification_label", "keyed_by": name[:-3], "evidence": "structure"}
    if re.fullmatch(r"(?:수록|관측|통계|자료)?\s*(?:주기|기간\s*구분)\s*(?:부호|코드)?", bare):
        return {"kind": "category", "role": "period_code", "evidence": "description"}
    if re.fullmatch(r"(?:수록|관측|통계|자료)\s*시점", bare):
        return {"kind": "date", "role": "observation_period", "granularity": "unverified", "evidence": "description"}
    if _DESC_HISTORY.search(bare) and _FIELD_CATEGORY_DESC.search(bare) and not measured:
        return {"kind": "category", "role": "history", "evidence": "description"}
    system = _REGION_CODE_NAMES.get(normalized)
    if system == "agency" or _DESC_ADMIN_CODE.search(description):
        return param_semantic(row)
    if system == "bjdong5":
        system = param_semantic(row)["code_system"]
    if system or _DESC_SIGUNGU5.search(description) or _DESC_BJD10.search(description) or _DESC_REGION_CODE.search(description):
        if example and system != "bjdong5" and (example_system := _region_code_system(example)):
            return {"kind": "region", "code_system": example_system, "evidence": "example"}
        system = system or ("sigungu5" if _DESC_SIGUNGU5.search(description) else "bjd10")
        if normalized not in _REGION_CODE_NAMES and not (_DESC_SIGUNGU5.search(description) or _DESC_BJD10.search(description)):
            system = next((s for word, s in _DESC_SYSTEM_WORDS if word in description), "agency")
        return {"kind": "region", "code_system": system, "evidence": "name" if normalized in _REGION_CODE_NAMES else "description"}
    level = _REGION_NAME_NAMES.get(normalized)
    if level:
        return {"kind": "region", "code_system": "name", "level": level, "evidence": "name"}
    region_description = _COLUMN_META.split(description)[0].strip()
    if _FIELD_REGION_DIMENSION.fullmatch(region_description):
        return {"kind": "region", "code_system": "name", "evidence": "description"}
    if normalized in _GRID_NAMES and (_DESC_GRID.search(description) or example.isdigit() or not description):
        # 기상청 예보 격자 nx·ny. 더하지 않는다.
        return {"kind": "region", "code_system": "kma_grid", "axis": normalized[-1], "evidence": "name"}
    if (bare == "경도" and not unit and normalized not in _LATLON_NAMES
            and not any(_text(other, "description").strip() == "위도" for other in response_fields)):
        return {"kind": "unknown", "evidence": "description", "reason": "좌표인지 측정량인지 명세 근거 부족"}
    coordinate_hint = bool(normalized in _LATLON_NAMES or re.search(r"좌표|위치|WGS|GPS|위도", description, re.I))
    coordinate = _coordinate(name, normalized, description, example) if not measured or coordinate_hint else None
    if coordinate:
        if measured and _unit_key(unit) not in {"deg", "도", "°"}:
            return {"kind": "unknown", "evidence": "conflict", "reason": "측정 설명과 좌표 역할이 충돌"}
        return coordinate
    tokens = _name_tokens(name)
    # '처분시작일(영업정지의경우)'·'풍향(16방위)'처럼 괄호 보충이 끝에 붙은 설명도 끝말로 본다.
    bare = _PARENTHESIZED.sub("", _COLUMN_META.split(description)[0]).strip()
    if re.fullmatch(r"(?:(?:응답자|표본|비교|대상)\s*)?(?:세부\s*)?(?:분류|집단)\s*(?:축|구분|명칭|이름|명)?", bare):
        return {"kind": "category", "role": "classification_axis", "evidence": "description"}
    if label := _label_column(row, response_fields):
        return {"kind": "coded_value", "keyed_by": label, "evidence": "structure"}
    if _DESC_DIRECTION.search(bare) or (tokens and tokens[-1] in _DIRECTION_TOKENS):
        return {"kind": "direction", "evidence": "description" if _DESC_DIRECTION.search(bare) else "name"}
    if not measured and (_FIELD_CATEGORY_SUFFIX.search(normalized) or normalized == "se" or (len(tokens) > 1 and tokens[-1] == "se")):
        if numeric_type and description and not _FIELD_CATEGORY_ROLE.search(bare) and not parse_enum(description):
            return {"kind": "unknown", "evidence": "conflict", "reason": "수치 형식과 이름의 범주 추측이 충돌"}
        return {"kind": "category", "role": "classification_axis", "evidence": "name"}
    if _DESC_CONTACT.search(bare) and not _FIELD_COUNT_DESC.search(bare) or (tokens and tokens[-1] in _CONTACT_TOKENS):
        return {"kind": "identifier", "evidence": "description" if _DESC_CONTACT.search(bare) else "name"}
    if _DESC_NAME_LABEL.search(bare) and not _DESC_PERSON_COUNT.search(bare):
        # '단위명·품목명·시설명'은 무엇의 이름이다. 끝 '명'을 인원 단위로 읽지 않는다.
        return {"kind": "category", "evidence": "description", **(
            {"role": "measurement_axis"} if re.fullmatch(
                r"(?:측정|관측)?\s*(?:항목|지표)\s*(?:명칭|이름|명)", bare) else {})}
    if _DESC_UNIT_SIZE.search(bare) or _DESC_UNIT_PRICE.search(bare):
        # 단위 크기(단위물량·단위중량)와 단가·최고가·최저가는 행마다 더해도 총량이 아니다.
        return {"kind": "numeric", "evidence": "description", "additive": False}
    if _DESC_WEEKDAY.search(bare) or (_DESC_RECURRING_DAY.search(bare) and not example_period(example)):
        return {"kind": "category", "evidence": "description"}
    enumerated = parse_enum(description)
    if len(enumerated) >= 2 and all(not str(pair["value"]).isdigit() for pair in enumerated):
        # 설명이 영문 코드값을 나열한 열('주차료(Y:무료, N:유료)')은 금액이 아니라 그 코드 중 하나다.
        return {"kind": "category", "evidence": "description"}
    if _multiple_units(description):
        return {"kind": "numeric", "evidence": "description", "additive": None}
    unit = field_unit(name, description)
    unit_column = "" if unit else _unit_column(name, normalized, response_fields)
    enum_subject = _ENUM_PAIR.sub("", bare).strip(" ,;")
    if (len(enumerated) >= 2 and not unit
            and not (_FIELD_NUMERIC_DESC.search(enum_subject) or _FIELD_COUNT_DESC.search(enum_subject))
            and all(re.search(r"[가-힣A-Za-z]", pair["label"])
                    and not re.match(r"[+−-]?(?:\d|\.\d)", pair["label"]) for pair in enumerated)):
        # 숫자 코드도 값→뜻 대응이면 범주다. 숫자로 시작하는 뜻과 실제 수량의 보충은 제외한다.
        return {"kind": "category", "evidence": "description"}
    if _FIELD_CATEGORY_ROLE.search(bare) and not unit:
        return {"kind": "category", "evidence": "description"}
    if (_MONTH_PIVOT_DESC.match(description) or normalized in _MONTH_NAMES) and not example_period(example):
        # 1월~12월로 펼친 열은 그 달의 수량이다.
        return _numeric({"kind": "numeric", "evidence": "description" if _MONTH_PIVOT_DESC.match(description) else "name"},
                        unit, description, unit_column, normalized)
    if _code_table_value(description) or (
        _FIELD_IDENTIFIER_DESC.search(bare) and not _FIELD_UNIT_SYMBOL_DESC.search(bare)
        and not any(rx.search(bare) for rx, _ in _FIELD_DATE_DESC)
    ):
        # 명시한 코드·번호는 날짜처럼 생긴 이름이나 예 값보다 앞선다.
        return {"kind": "identifier", "evidence": "description"}
    if (numeric_type and re.fullmatch(r"\d+\s*[~–-]\s*\d+\s*(?:년|개월|월|일|시간)", name)
            and not example_period(example) and any(
                _text(other, "name") != name and _text(other, "type").lower() in _NUMERIC_TYPES
                for other in response_fields)):
        # 기간 구간으로 펼친 수치 열이다. 무엇을 센 양인지는 추측하지 않는다.
        return {"kind": "numeric", "additive": None, "evidence": "structure"}
    if measured and unit and _unit_key(unit) not in _DATE_UNITS | _DURATION_UNITS and _FIELD_DATE_ROLE.search(bare):
        return {"kind": "unknown", "evidence": "conflict", "reason": "측정 단위와 날짜 역할이 충돌"}
    explicit_moment = _FIELD_DATE_ROLE.search(bare) or _DESC_HOURS.search(bare) and _DESC_CLOCK_FORMAT.search(description)
    if (measured and not explicit_moment and not example_period(example)
            or numeric_type and _AMBIGUOUS_PERIOD_DESC.fullmatch(bare) and not example_period(example)):
        return _numeric({"kind": "numeric", "evidence": "description"}, unit, description,
                        "" if unit else _unit_column(name, normalized, response_fields), normalized)
    named_granularity = _PERIOD_NAMES.get(normalized) or _date_suffix(name, normalized, example, description)
    if named_granularity == "HM" and (_DESC_HOURS.search(description) or _DESC_HOURS.search(bare)) and not (
            _CLOCK_EXAMPLE.fullmatch(example) or _DESC_CLOCK_WORDS.search(description) or _DESC_CLOCK_FORMAT.search(description)
            or _DESC_TIME_POINT.search(bare)):
        # 이름 끝 time과 '…시간' 설명만으로는 시각인지 걸린 시간·자유 문장('24시간 이용가능')인지 모른다.
        named_granularity = ""
    described_granularity = next(
        (g for rx, g in (*_DESC_FORMAT, (_DESC_DAY_WORDS, "YMD"), *_FIELD_DATE_DESC) if rx.search(description) or rx.search(bare)), ""
    )
    if _AMBIGUOUS_PERIOD_DESC.fullmatch(bare) and not example_period(example):
        named_granularity = described_granularity = ""
    clock = bool(_CLOCK_EXAMPLE.fullmatch(example))
    if not unit and _DESC_FEE_DURATION.search(description) and not clock:
        return {"kind": "numeric", "evidence": "description"}
    if not unit and _DESC_HOURS.search(description) and not clock and (
        _DESC_DURATION.search(description) or _NUMBER_EXAMPLE.fullmatch(example)
        or _text(row, "type").lower() in _NUMERIC_TYPES
    ):
        # 일조시간 8.3·소요시간은 걸린 시간이다. 측정시간·통보시간처럼 시점을 말하면 시각으로 둔다.
        unit = "시간"
    elif not described_granularity and (_DESC_HOURS.search(description) or _DESC_HOURS.search(bare)) and clock:
        # '…시간'만으로는 시각인지 걸린 시간·범주('상시')인지 모른다. 예 값이 시각 꼴일 때만 시각이다.
        described_granularity = "HM"
    domain = _FIELD_DOMAIN.search(description)
    quantity = bool(_FIELD_NUMERIC_DESC.search(bare) or _FIELD_COUNT_DESC.search(bare)
                    or domain and domain.group(1).startswith(("수량", "금액")))
    # 연도 말은 설명 끝에 올 때만 값의 날짜 역할이다. 뒤에 다른 말이 이어지면('연도별 인구') 수식어다.
    # 날짜 형식·일자 역할은 그대로 둔다.
    date_role = bool(_FIELD_DATE_ROLE.search(bare) or _DESC_CLOCK_FORMAT.search(description)
                     or any(match.group() not in ("연도", "년도") or (not quantity and not bare[match.end():].strip())
                            for rx, _ in _DESC_FORMAT for match in rx.finditer(bare)))
    if _observation_measure(description) and not date_role and not example_period(example):
        # 관측 스케일 같은 양의 끝 글자 '일'은 날짜가 아니다.
        named_granularity = described_granularity = ""
    date_example = example_period(example)
    counted = False
    if quantity and (not date_example or date_example[0] == "Y") and not date_role:
        # 수량의 괄호 보충(지수의 기준연도 등)을 그 열의 날짜로 읽지 않는다.
        described_granularity, counted = "", bool(described_granularity)
    if named_granularity and quantity and not described_granularity and not (date_example and date_example[0] != "Y"):
        # 수치값·건수·금액 설명은 이름 끝 날짜 말보다 강한 근거다.
        named_granularity = ""
    if described_granularity and not named_granularity and not example_period(example) and (
        (domain and not domain.group(1).startswith("날짜"))
        or not date_role
        and (_text(row, "type").lower() in _NUMERIC_TYPES or _NUMERIC_NAME.search(normalized))
    ):
        # 수량 도메인·숫자 형식·건수 이름은 설명의 '시각 기준'·'날짜'보다 앞선다(주차대수, 매립량).
        described_granularity, counted = "", not domain
    if (named_granularity or described_granularity) and _unit_key(unit) in _DURATION_UNITS and not clock and not (
        example_period(example) or _DESC_CLOCK_WORDS.search(description) or _DESC_CLOCK_FORMAT.search(description)
    ):
        # 도착예상시간[초]·소요시간(분)은 걸린 시간이다.
        named_granularity = described_granularity = ""
    elif unit and _unit_key(unit) not in _DATE_UNITS | _DURATION_UNITS:
        # 「단위: 건」인 '전월이월'은 날짜가 아니라 건수다. 화폐 단위는 이름 끝 day·time(PRICEDAY 일일요금(원))보다도
        # 앞선다(금액은 날짜일 수 없다). 개수 같은 다른 단위는 이름이 정한 날짜를 바꾸지 않는다.
        described_granularity = ""
        if _unit_key(unit) in _CURRENCY_UNITS or (
                _unit_key(unit) in _COUNT_UNITS and _DESC_COUNT_WORD.search(bare)):
            # 개수 단위라도 설명이 건수·인원·개수를 직접 말하면(운송건수(건)·근무인원(명)) 이름 끝 day가 아니라 수량이다.
            named_granularity = ""
    if not named_granularity and not measured and _identifier_name(name, normalized, description):
        if numeric_type and description:
            return {"kind": "unknown", "evidence": "conflict", "reason": "수치 형식과 이름의 식별자 추측이 충돌"}
        return {"kind": "identifier", "evidence": "name"}
    # 2024.05 같은 구분자 있는 연월·연월일 예 값은 이름·설명이 없어도 날짜다(합산하지 않는다).
    dotted = bool(_SEPARATED_DATE.fullmatch(example)) and bool(example_period(example))
    if named_granularity or described_granularity or dotted:
        shape = None
        # HHMM은 연도가 아니다. 날짜 전체 예 값과 하루 안의 시각을 구분한다.
        if (described_granularity or named_granularity) == "HM" and clock:
            shape = "HM"
        elif found := example_period(example):
            shape = found[0]
        found = {"kind": "date", "granularity": shape or described_granularity or named_granularity,
                 "evidence": "example" if shape else ("description" if described_granularity else "name")}
        if _DESC_HISTORY.search(bare):
            found["role"] = "history"
        elif _DESC_EVENT_DATE.search(bare):
            found["role"] = "event"
        elif _DESC_OBSERVATION.search(bare):
            found["role"] = "observation_period" if found["granularity"] in {"Y", "YM", "M"} else "observation_time"
        return found
    if _FIELD_CODE_REFERENCE.search(description) or (
        _FIELD_NUMERIC_NAME.search(normalized) and response_fields and not unit
    ):
        # 값의 뜻을 같은 행의 항목 코드 열이 정한다(fcstValue·obsrValue ← category '자료구분코드').
        # 설명이 코드값을 가리키지 않으면 '자료구분코드·항목 코드' 열이 있을 때만 그렇게 본다.
        referenced = bool(_FIELD_CODE_REFERENCE.search(description))
        codes, categories = [], []
        for field in response_fields:
            if not isinstance(field, dict) or normalize(_text(field, "name")) == normalized:
                continue
            if _FIELD_CODE_DESC.search(_text(field, "description")):
                codes.append(_text(field, "name"))
            elif referenced and (semantic := field_semantic(field)) and semantic["kind"] == "category":
                categories.append(_text(field, "name"))
        # 설명이 밝힌 코드 열이 앞선다. 이름만 범주인 열(dataType 응답자료형식)은 그런 열이 없을 때만 본다.
        codes = codes or categories
        # 어느 열을 가리키는지 모르면 추측하지 않는다.
        if len(codes) == 1 and codes[0]:
            return {"kind": "coded_value", "keyed_by": codes[0], "evidence": "description" if referenced else "structure"}
        if referenced:
            return None
    if _FIELD_CODE_NAME_DESC.search(plain) or (len(tokens) > 1 and tokens[-2:] in (["cd", "nm"], ["code", "nm"])):
        # '…코드명'은 코드의 이름(범주 표기)이지 식별자가 아니다.
        return {"kind": "category", "evidence": "description" if _FIELD_CODE_NAME_DESC.search(plain) else "name"}
    # 상태별 건수 같은 수량은 구분 그 자체가 아니다.
    if _FIELD_CATEGORY_DESC.search(plain) and not (
        unit or _NUMERIC_NAME.search(normalized) or _FIELD_NUMERIC_DESC.search(plain) or _FIELD_COUNT_DESC.search(plain)
    ):
        return {"kind": "category", "role": "classification_axis", "evidence": "description"}
    if not unit and (_object_measure(description) or _observation_measure(description) or _DESC_PER_TARGET.search(bare)
                     or _DESC_STOCK.search(bare)):
        return _numeric({"kind": "numeric", "evidence": "description"}, unit, description, unit_column, normalized)
    if unit or _text(row, "type").lower() in _NUMERIC_TYPES and (_NUMERIC_NAME.search(normalized) or _FIELD_NUMERIC_NAME.search(normalized)):
        return _numeric({"kind": "numeric", "evidence": "description" if unit else "name"}, unit, description, unit_column, normalized)
    if (_FIELD_NUMERIC_DESC.search(plain) or _FIELD_FEE_DESC.search(plain) or _DESC_WEIGHT.search(bare)
            or _NUMERIC_NAME.search(normalized) and "총" in description or _FIELD_COUNT_DESC.search(plain)):
        return _numeric({"kind": "numeric", "evidence": "description"}, unit, description, unit_column, normalized)
    if counted:
        return _numeric({"kind": "numeric", "evidence": "name"}, unit, description, unit_column, normalized)
    if _DESC_IDENTIFIER.search(plain) or _FIELD_SERIAL_DESC.search(plain):
        return {"kind": "identifier", "evidence": "description"}
    if domain and domain.group(1).startswith("코드"):
        return {"kind": "category", "evidence": "description"}
    if unit_column or domain and domain.group(1).startswith(("수량", "금액")):
        # 같은 행의 단위 열이 있거나 파일 컬럼 표가 수량·금액 도메인이라고 밝힌 열.
        return _numeric({"kind": "numeric", "evidence": "description"}, unit, description, unit_column, normalized)
    return None
