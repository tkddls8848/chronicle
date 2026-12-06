"""의미 판단 내부 부품: 날짜 형식·기간 단위·시작과 끝의 짝."""
from __future__ import annotations

import re
from datetime import date
from itertools import combinations
from typing import Any

from .semantics_values import (
    _common_prefix,
    _name_tokens,
    _text,
    normalize,
)


# ── 기간 ────────────────────────────────────────────────────────────────────

_PERIOD_NAMES = {
    "dealymd": "YM", "basdt": "YMD", "basedate": "YMD", "basedt": "YMD", "stdrde": "YMD", "crtrymd": "YMD",
    "searchdate": "YMD", "inqrybgndt": "YMD", "inqryenddt": "YMD", "bgnde": "YMD", "endde": "YMD",
    "startdate": "YMD", "enddate": "YMD", "fromdate": "YMD", "todate": "YMD", "stdt": "YMD", "eddt": "YMD",
    "year": "Y", "yyyy": "Y", "baseyear": "Y", "fyr": "Y", "sumyy": "Y", "stdyy": "Y", "fromyear": "Y",
    "toyear": "Y", "startyear": "Y", "endyear": "Y", "critryr": "Y", "yr": "Y",
    "yearmonth": "YM", "yyyymm": "YM", "basym": "YM", "baseym": "YM", "stdrym": "YM", "startym": "YM",
    "endym": "YM", "month": "M", "inqbginmm": "YM", "inqendmm": "YM", "tmfc": "YMDHM",
}
_NAME_DATE_HINT = re.compile(r"(ymd|ym$|^ym|yyyy|date|dt$|(?<!co)de$|day|month|year|yr$|yy$|period|time$|tm$|ymdh|dttm)")
# '일자리'는 날짜가 아니다.
_DESC_DATE_HINT = re.compile(r"(년월일|년월|연월|일자(?!리)|날짜|기준일|기간|연도|년도|시각|시점|일시(?!적)|조회\s*(시작|종료)일|계약월|월\b|YYYY|yyyy)")
# 코드 본값 뒤에 붙은 참조표의 연도는 조회 기간이 아니다.
_DESC_CODE_VALUE = re.compile(r"(?:코드|식별자|아이디|번호|기호)\s*$", re.I)
_DESC_PERIOD_VALUE = re.compile(
    r"(?:조회|검색|기준|대상)\s*(?:시작\s*|종료\s*)?(?:기간|시점|일자|날짜|[년연]도|연월|년월|일시|시각|일|월)"
    r"|(?:[년연]도|연월|년월|일자|날짜)\s*(?:별\s*)?(?:조회|검색)"
)


def _code_table_value(description: str) -> bool:
    """설명의 본값은 코드이고 연도는 참조표 보충일 때만 고른다."""
    head = re.split(r"[:：(\[;；\n]", description, maxsplit=1)[0].strip()
    # 보충의 '코드표 기준연도'와 인자 자체의 '조회 연도'를 구별한다.
    query_period = any(match.group().startswith(("조회", "검색")) or match.group().endswith(("조회", "검색"))
                       for match in _DESC_PERIOD_VALUE.finditer(description))
    return bool(_DESC_CODE_VALUE.search(head) and re.search(r"코드\s*표", description)
                and not (_DESC_PERIOD_VALUE.search(head) or query_period))


# 연도와 월을 따로 적어도 연월이다. 연도 말보다 먼저 본다.
_COMPOUND_PERIOD_LINK = r"\s*(?:\([^)]*\)\s*)?(?:(?:및|와|과|의|[-/+·,])\s*)?"
_COMPOUND_YEAR_MONTH = rf"(?:연도|년도|년|연){_COMPOUND_PERIOD_LINK}월"
_DESC_COMPOUND_YMD = re.compile(rf"{_COMPOUND_YEAR_MONTH}{_COMPOUND_PERIOD_LINK}일(?!자리)")
_DESC_COMPOUND_YM = re.compile(rf"{_COMPOUND_YEAR_MONTH}(?!\s*[-/+·,]?\s*일)")
_DESC_FORMAT = (
    (re.compile(r"YYYYMMDDHHMMSS|yyyyMMddHHmmss|[년연]월일\s*시분초", re.I), "YMDHMS"),
    (re.compile(r"YYYY-?MM-?DD\s*HH\s*:?\s*MI|YYYYMMDDHHMI|yyyyMMddHHmm|[년연]월일\s*시분"
                rf"|{_DESC_COMPOUND_YMD.pattern}.*시간\s*:\s*분", re.I), "YMDHM"),
    (re.compile(r"YYYY-?MM-?DD\s*HH|YYYYMMDDHH|yyyyMMddHH|[년연]월일\s*시(?!각|간)", re.I), "YMDH"),
    (re.compile(r"YYYY[-./]?MM[-./]?DD|yyyyMMdd|[년연]월일|8\s*자리", re.I), "YMD"),
    (_DESC_COMPOUND_YMD, "YMD"),
    (re.compile(r"YYYY[-./]?MM(?![-./]?DD)|yyyyMM(?!dd)|년월|연월|6\s*자리", re.I), "YM"),
    (_DESC_COMPOUND_YM, "YM"),
    (re.compile(r"YYYY(?![-./]?MM)|yyyy(?!MM)|연도|년도|4\s*자리\s*연", re.I), "Y"),
)
# 상대 시점 말(전년도·전월·전일)은 단위가 아니다. "전년도(선택날짜 기준) 전년날짜"는 날짜 하나다.
_DESC_RELATIVE = re.compile(r"전(?:년도|년|월|일)")
# "오늘일자(D) ='0', 내일일자(D+1) ='1'": 상대 일자 이름과 그 번호.
_DESC_RELATIVE_DAY = re.compile(r"(오늘|내일|모레|어제)[^='\"]{0,12}=\s*['\"]?(\d)")
# 형식을 밝히지 않은 "일자·날짜"는 포털 관례상 YYYYMMDD다. 이름이 밝힌 단위보다 약한 근거다.
_DESC_DAY_WORDS = re.compile(r"일자(?!리)|날짜|기준일|시작일|종료일")
# 설명에 적힌 형식 그대로(YYYY-MM-DD, (YYYYMMDD), yyyyMMdd, YYYYMMDD0600). 이름이 짐작한 단위보다 앞선다.
_EXPLICIT_FORMAT = re.compile(
    r"(?<![A-Za-z])(?P<y>YYYY|yyyy)(?:(?P<s1>[-./]?)(?P<m>MM|mm))?(?:(?P<s2>[-./]?)(?P<d>DD|dd))?"
    r"(?:(?P<s3> ?)(?P<h>HH24|HH|hh|[01]\d|2[0-3]))?(?:(?P<s4>:?)(?P<mi>MI|mi|MM|mm|[0-5]\d))?(?:(?P<s5>:?)(?P<sec>SS|ss))?"
    r"(?![A-Za-z0-9])"
)
_DESC_HHMM = re.compile(r"(?<![A-Za-z])(HH24MI|HHMI|HHMM|hhmm|HH:MM|HH:MI)(?![A-Za-z])")
# 같은 이름이 쓰는 쪽 말. 이름 조각(camelCase·밑줄)에서 처음 나오는 것이 쪽을 정한다(srchEnd…Bgng…는 끝).
_SIDE_WORDS = {
    "start": "start", "strt": "start", "st": "start", "bgn": "start", "bgng": "start", "begin": "start", "bgin": "start",
    "fr": "start", "from": "start", "min": "start", "end": "end", "ed": "end", "to": "end", "max": "end",
}
_DATE_TAIL = r"(de|dt|dd|ymd|ymdh|ymdhm|ym|yymm|date|day|yr|year|yy|mm|month|tm|time|dttm|hm)"
# 한 조각 전체가 쪽 말+날짜 꼬리(bgnde·enddt·stdt)이거나, 조각 끝이 긴 쪽 말+날짜 꼬리(inqrybgndt)인 것.
_SIDE_TOKEN = re.compile(rf"^(start|strt|st|bgng|bgn|begin|bgin|fr|from|min|end|ed|to|max){_DATE_TAIL}?$")
_SIDE_INSIDE = re.compile(rf"(start|strt|bgng|bgn|begin|bgin|from|end){_DATE_TAIL}$")
# 짝 두 이름이 한 조각만 다를 때 그 조각의 다른 부분(stdt/endt의 st·en, sdt/edt의 s·e, EdBg/EdEd의 bg·ed).
_DIFF_START = frozenset({"start", "strt", "st", "s", "bgn", "bgng", "bg", "begin", "bgin", "fr", "from", "min"})
_DIFF_END = frozenset({"end", "ed", "e", "en", "to", "max", "sp", "stop"})
# odcloud 형식 조건 인자(cond[LCPMT_YMD::GTE])는 연산자가 쪽을 정한다.
_COND_OPERATOR = re.compile(r"::(GTE|GT|LTE|LT|EQ)\]?$", re.I)
_COND_FIELD = re.compile(r"\[([^:\]]+)::")
_DESC_START = re.compile(r"(시작|부터|이후|\bFrom\b)", re.I)
_DESC_END = re.compile(r"(종료|까지|이전|끝|\bTo\b)", re.I)
_DESC_SIDE_WORDS = re.compile(r"시작|종료|부터|까지|이후|이전|끝|\b(?:from|to)\b", re.I)
# 이름이 코드·구분으로 끝나는 인자(dateCd 'DAY', dateGbn, nihcOdCd)는 예 값·형식·연도 말이 없으면 기간이 아니다.
_CODE_SUFFIX = re.compile(r"(cd|code|type|gbn|gubun|dvsn|div|kind|sort|order|ordr)$")
# 생년월일은 조회 기간이 아니다.
_BIRTH = re.compile(r"(birth|brdt|brthdy|bthdy)")
# 발표 시각 인자(base_time·tmFc). 값이 정해진 회차에만 있다.
_ISSUE_NAMES = frozenset({"tmfc"})
_DESC_ISSUED = re.compile(r"발표\s*(시각|일자|일시|시간)")
# 기상청 단기예보 조회서비스의 발표 회차와 제공 지연(조회서비스 활용가이드).
_ISSUE_SCHEDULES = {
    "getvilagefcst": "02·05·08·11·14·17·20·23시 발표, 약 10분 뒤부터 조회된다",
    "getultrasrtncst": "매시 정시 발표, 약 40분 뒤부터 조회된다",
    "getultrasrtfcst": "매시 30분 발표, 약 45분 뒤부터 조회된다",
}
_DESC_CLOCK = re.compile(r"(?<!\d)([01]\d|2[0-3]):?([0-5]\d)(?!\d)")
# 표준데이터 API(tn_pubr_*)는 인자마다 값이 정확히 같은 행만 준다. 날짜 칸은 YYYY-MM-DD로 저장된다.
_STANDARD_PATH = re.compile(r"/tn_pubr_", re.I)


def _valid_date(text: str, granularity: str) -> bool:
    try:
        year = int(text[:4])
        month = int(text[4:6]) if granularity != "Y" else 1
        day = int(text[6:8]) if granularity in ("YMD", "YMDH", "YMDHM", "YMDHMS") else 1
        if granularity in ("YMDH", "YMDHM", "YMDHMS") and int(text[8:10]) > 24:
            return False
        if granularity in ("YMDHM", "YMDHMS") and int(text[10:12]) > 59:
            return False
        date(year, month, day)
    except ValueError:
        return False
    return 1900 <= year <= 2100


_MONTH_ONLY_EXAMPLE = re.compile(r"0[1-9]|1[0-2]")
_DESC_MONTH_ONLY = re.compile(r"(?<![년연])월\s*$")
_DESC_EXAMPLE = re.compile(r"(?<![가-힣A-Za-z])(?:샘플|예시|예|example)\s*[:：]?\s*['\"]?(\d+(?:[-./:]\d+)*)(?!\d)", re.I)


def _description_example(description: str) -> str:
    """명시한 예시만 읽는다. 코드표 보충과 달력에 없는 값은 형식 근거가 아니다."""
    examples = []
    bare = re.sub(r"\([^()]*\)", "", description).strip()
    for section in re.split(r"[()\[\]]", description):
        if re.search(r"코드\s*표|참조", section):
            continue
        for found in _DESC_EXAMPLE.finditer(section):
            value = found.group(1)
            shape = example_period(value)
            if not shape and _MONTH_ONLY_EXAMPLE.fullmatch(value) and _DESC_MONTH_ONLY.search(bare):
                shape = ("M", "MM")
            if not shape:
                return ""
            examples.append((value, shape))
    return examples[0][0] if examples and len({shape for _, shape in examples}) == 1 else ""


def example_period(example: str) -> tuple[str, str] | None:
    """예시 값이 날짜 모양이면 (단위, 형식)."""
    text = example.strip()
    plain = re.sub(r"[-./:\s]", "", text)
    if not plain.isdigit():
        return None
    by_length = {4: "Y", 6: "YM", 8: "YMD", 10: "YMDH", 12: "YMDHM", 14: "YMDHMS"}
    granularity = by_length.get(len(plain))
    if granularity is None or not _valid_date(plain, granularity):
        return None
    separator = next((ch for ch in text if ch in "-./"), "")
    if separator and granularity not in ("YM", "YMD"):
        pattern_text = re.sub(r"\d", "9", text)
        return granularity, pattern_text
    pattern = {"Y": "YYYY", "YM": "YYYYMM", "YMD": "YYYYMMDD", "YMDH": "YYYYMMDDHH", "YMDHM": "YYYYMMDDHHMM",
               "YMDHMS": "YYYYMMDDHHMMSS"}[granularity]
    if separator and granularity in ("YM", "YMD"):
        pattern = separator.join(("YYYY", "MM", "DD")[: len(granularity)])
    return granularity, pattern
# 하루 안의 시각을 뜻하는 설명. 네 자리 예 값(2100)을 연도로 읽지 않게 한다.
_DESC_TIME_OF_DAY = re.compile(r"(시간|시각|시분|HHMM|HH24|hhmm)")
_DESC_YEAR_WORD = re.compile(r"(연도|년도|년|연\b|YYYY|yyyy)")


def _explicit_format(description: str) -> tuple[str, str] | None:
    """설명에 적힌 날짜 형식(YYYY-MM-DD·(YYYYMMDD)·yyyyMMdd·YYYYMMDD0600)의 (단위, 형식)."""
    formats = []
    for found in _EXPLICIT_FORMAT.finditer(description):
        parts = [bool(found.group(key)) for key in ("y", "m", "d", "h", "mi", "sec")]
        if parts != sorted(parts, reverse=True):
            continue  # 앞 단위 없이 뒤 단위만 있는 것(YYYYDD)은 형식이 아니다.
        text = "YYYY" + "".join(
            (found.group(separator) or "") + token
            for key, separator, token in (("m", "s1", "MM"), ("d", "s2", "DD"), ("h", "s3", "HH"), ("mi", "s4", "MM"), ("sec", "s5", "SS"))
            if found.group(key)
        )
        formats.append((("Y", "YM", "YMD", "YMDH", "YMDHM", "YMDHMS")[sum(parts) - 1], text))
    if formats:
        # 연도(YYYY)와 월(MM)의 형식 조각은 따로 적혀도 한 기간이다.
        if _DESC_COMPOUND_YMD.search(description):
            formats.append(("YMD", ""))
        elif _DESC_COMPOUND_YM.search(description):
            formats.append(("YM", ""))
    return max(formats, key=lambda item: (len(item[0]), len(item[1]))) if formats else None


def _name_side(name: str) -> tuple[str, str]:
    """이름이 밝힌 쪽(start·end·single)과 쪽 말을 뺀 줄기. 이름에 쪽 말이 없으면 ("", 정규화한 이름).

    조건 인자(cond[X::GTE])는 연산자가, 끝의 _to·_from은 그 접미가 정한다. 나머지는 이름 조각(camelCase·밑줄)
    중 처음 나오는 쪽 말이 정한다. srchEndXcseSiteBgngYmd는 '검색 끝'이고 Bgng는 그 뒤 필드 이름의 일부다.
    """
    operator = _COND_OPERATOR.search(name)
    if operator:
        field = _COND_FIELD.search(name)
        side = {"GTE": "start", "GT": "start", "LTE": "end", "LT": "end"}.get(operator.group(1).upper(), "single")
        return side, normalize(field.group(1) if field else name)
    for pattern, side in ((r"(_to|To|TO)$", "end"), (r"(_fr|_from|From|FROM)$", "start")):
        suffix = re.search(pattern, name)
        if suffix:
            return side, normalize(name[: suffix.start()])
    tokens = _name_tokens(name)
    for index, token in enumerate(tokens):
        found = _SIDE_TOKEN.match(token) or _SIDE_INSIDE.search(token)
        if found:
            rest = token[: found.start(1)] + token[found.end(1):]
            return _SIDE_WORDS[found.group(1)], "".join([*tokens[:index], rest, *tokens[index + 1:]])
    return "", normalize(name)


def _diff_sides(names: list[str]) -> dict[str, tuple[str, str]]:
    """한 조각만 다르고 그 차이가 시작·끝 말인 두 이름 -> {이름: (쪽, 짝 이름)}.

    CERT_VLD_END_YMD_S·_E(둘 다 END를 품는다)나 appr_sdt·appr_edt처럼 쪽 말이 짧거나 겹쳐도 짝을 찾는다.
    """
    tokens = {name: _name_tokens(name) for name in names if not _COND_OPERATOR.search(name)}
    found: dict[str, tuple[str, str]] = {}
    for a, b in combinations(tokens, 2):
        if len(tokens[a]) != len(tokens[b]):
            continue
        differ = [(x, y) for x, y in zip(tokens[a], tokens[b]) if x != y]
        if len(differ) != 1:
            continue
        x, y = differ[0]
        tail = _common_prefix(x[::-1], y[::-1])
        x, y = x[: len(x) - tail], y[: len(y) - tail]
        for rx, ry in ((x, y), (x[_common_prefix(x, y):], y[_common_prefix(x, y):])):
            if rx in _DIFF_START and ry in _DIFF_END:
                found.setdefault(a, ("start", b)), found.setdefault(b, ("end", a))
                break
            if rx in _DIFF_END and ry in _DIFF_START:
                found.setdefault(a, ("end", b)), found.setdefault(b, ("start", a))
                break
    return found


def _description_side(description: str) -> str:
    if re.search(r"\bTO\b", description):
        return "end"
    if re.search(r"\bFROM\b", description):
        return "start"
    start, end = _DESC_START.search(description), _DESC_END.search(description)
    if start and end:
        return "start" if start.start() < end.start() else "end"
    return "start" if start else "end" if end else ""


def _period_side(name: str, normalized: str, description: str) -> str:
    """이름이 밝힌 쪽이 설명의 '이후·까지'보다 앞선다(end_de의 설명 '… 이후 제외'는 끝 쪽이다)."""
    return _name_side(name)[0] or _description_side(description) or "single"


def _clock_schedule(description: str) -> str:
    """설명에 적힌 발표 시각 둘 이상(06:00·18:00)."""
    clocks = list(dict.fromkeys(f"{h}:{m}" for h, m in _DESC_CLOCK.findall(description)))
    return f"{'·'.join(clocks)} 발표" if len(clocks) >= 2 else ""


def _period_pairs(roles: list[tuple[dict[str, Any], dict[str, Any] | None]]) -> list[dict[str, str]]:
    """시작·끝 인자를 한 조각만 다른 이름끼리, 그다음 같은 줄기(이름에서 쪽 말을 뺀 것, 쪽 말을 뺀 설명)끼리 짝짓는다.

    한 연산에 기간이 여럿(설치연월·최종수정시점, 구조일·수정일)이어도 짝과 단위가 섞이지 않는다.
    줄기가 다른 시작·끝(확인서 발급일 이상·만료일 이하)은 한 기간이 아니므로 짝짓지 않는다.
    """
    sides: dict[str, list[tuple[str, str, str, str, dict[str, Any]]]] = {"start": [], "end": []}
    ranged = [(p, s) for p, s in roles if s and s["kind"] == "period" and s["side"] in sides]
    partners = _diff_sides([_text(p, "name") for p, _ in ranged])
    for p, s in ranged:
        name = _text(p, "name")
        side, stem = _name_side(name)
        description = re.sub(r"\([^()]*\)", "", _text(p, "description"))
        description = _DESC_EXAMPLE.split(description, maxsplit=1)[0]
        described = normalize(_DESC_SIDE_WORDS.sub("", description))
        # 짝 열쇠: 한 조각만 다른 이름 짝 > 이름 줄기 > 설명 줄기.
        partner = "\x1f".join(sorted((name, partners[name][1]))) if name in partners else ""
        sides[s["side"]].append((partner, stem if side else "", described, name, s))
    pairs = []
    for index in (0, 1, 2):
        for start in list(sides["start"]):
            candidates = [e for e in sides["end"] if start[index] and e[index] == start[index]
                          and e[4]["granularity"] == start[4]["granularity"]]
            end = candidates[0] if len(candidates) == 1 else None
            if end is not None:
                sides["start"].remove(start)
                sides["end"].remove(end)
                pairs.append({"start": start[3], "end": end[3], "granularity": start[4]["granularity"]})
    return pairs
