"""검색이 돌려준 후보가 요청한 지역·기간을 덮는지의 보수적 사실.

판정 대상은 이번에 돌려준 후보뿐이다(universe=retrieved_candidates). 수집 자료 전체를 검사하지 않으므로
inventory_complete는 항상 False이고, 이 사실로 「수집 범위에 자료가 없다」고 말하지 않는다. 순위·점수에는 쓰지 않는다.

문서 쪽 근거는 닫힌 선언만 쓴다. 공간범위·시간범위 선언 전체가 하나의 지역·닫힌 기간으로 읽히면 비교하고,
제공기관 소재지·관측 표본·스키마 차원은 발견 근거일 뿐 제외 근거가 아니므로 unknown으로 둔다.
요청 쪽도 명시 표기(질의 지역 낱말·연·연월·날짜)가 하나로 정해질 때만 쓴다.
"""
import calendar
import re
from datetime import date

from .coverage_regions import declared_region, query_scope_region, region_relation
from .document_coverage import _BARE_NUMBER, declared_time_span, period_relation, scan_periods
from .enrichment_results import UNIT_RANK

UNIVERSE = "retrieved_candidates"
LIMITATIONS = ["retrieved_candidates_only", "inventory_not_checked", "index_generation_not_bound"]
RELATIONS = ("covers", "overlaps", "disjoint", "unknown")

# 연도 뒤에 붙어 범위가 열리는 한국어 어미. 이 표기가 있으면 명시 연도만으로 기간을 닫지 않는다.
_OPEN_AFTER = re.compile(r"\s*(?:이후|이전|이래|이상|이하|이내|전후|무렵|쯤|초과|미만)|[대경]")
_FROM, _UNTIL = re.compile(r"\s*부터"), re.compile(r"\s*까지")


# 년 표기 없는 단독 4자리 연도꼴 숫자: 앞은 글머리·공백·한글, 뒤는 공백·글끝일 때만 연으로 읽는다.
# 붙은 숫자·구분자·단위(번호·금액·날짜 조각)는 연이 아니다.
_BARE_YEAR = re.compile(r"(?<![^\s가-힣])(?P<y>(?:19|20)\d{2})(?=\s|$)")


def _bare_year_period(query, scan):
    """다른 기간 표기·연도꼴 숫자가 없고 단독 연도꼴 숫자가 하나뿐일 때 그 연의 기간. 아니면 None."""
    if scan["tokens"] or scan["invalid"] or len(_BARE_NUMBER.findall(query)) != 1:
        return None
    found = _BARE_YEAR.search(query)
    if not found:
        return None
    year = int(found.group("y"))
    return {"resolved": True, "start": date(year, 1, 1).isoformat(), "end": date(year, 12, 31).isoformat(),
            "precision": "year"}


# 분기·반기 표기: 'Q1'·'1분기'·'제1분기'·'H2'·'상반기'·'1반기'. 묶음 이름에 접미를 붙여 한 정규식에 두 번 쓴다.
_SEP = r"[~∼–-]"
_YEAR_AT = r"(?:19|20)\d{2}"


def _part(suffix):
    return (rf"(?:(?<!\d)(?:제\s*)?(?P<q{suffix}>[1-4])\s*분기|[Qq]\s*(?P<k{suffix}>[1-4])(?![A-Za-z0-9])|(?<![\dA-Za-z])(?P<n{suffix}>[1-4])[Qq](?![A-Za-z0-9])"
            rf"|(?P<s{suffix}>상|하)반기|[Hh]\s*(?P<h{suffix}>[12])(?![A-Za-z0-9])|(?<!\d)(?:제\s*)?(?P<j{suffix}>[12])\s*반기)")


def _part_span(year, found, suffix):
    """분기·반기 묶음의 (시작일, 끝일, 정밀도). 묶음에 걸린 것이 없으면 None."""
    quarter = found.get("q" + suffix) or found.get("k" + suffix) or found.get("n" + suffix)
    if quarter:
        first = (int(quarter) - 1) * 3 + 1
        return date(year, first, 1), date(year, first + 2, calendar.monthrange(year, first + 2)[1]), "quarter"
    half = found.get("h" + suffix) or found.get("j" + suffix) or {"상": "1", "하": "2"}.get(found.get("s" + suffix) or "")
    if half:
        first = 1 if half == "1" else 7
        return date(year, first, 1), date(year, first + 5, calendar.monthrange(year, first + 5)[1]), "half"
    return None


def _finest(units):
    return min(units, key=UNIT_RANK.get)


# 구조화 기간 인자: 연(2025)·연월(2025-03, 202503)·분기(2025Q1)·반기(2025H2)이거나 '~'로 이은 둘(2023~2025). 질의 문자열 해석과 같은 모양의 요청을 만든다.
_ARG_POINT = re.compile(rf"(?P<y>{_YEAR_AT})(?:\s*년)?(?:-?(?P<m>0[1-9]|1[0-2])|[-\s]?{_part('')})?")
# 질의 속 분기·반기: 연이 붙은 표기와 그 뒤에 이은 범위('2024 1분기~3분기', '2024 1분기~2025 2분기').
_CAL_POINT = re.compile(rf"(?<!\d)(?P<y>{_YEAR_AT})\s*(?:년)?\s*[-./]?\s*{_part('')}"
                        rf"(?:\s*{_SEP}\s*(?:(?P<y2>{_YEAR_AT})\s*(?:년)?\s*[-./]?\s*)?{_part('2')})?")
_YEARLESS_PART = re.compile(_part(""))
# 같은 해 연월 범위: '2024년 3월~5월'. 뒤쪽 달에 연이 없을 때만 따로 읽는다(연이 있으면 기간 표기가 둘이라 기존 해석이다).
_MONTH_TAIL = re.compile(rf"(?<!\d)(?P<y>{_YEAR_AT})\s*년\s*(?P<a>\d{{1,2}})\s*월\s*{_SEP}\s*(?P<b>\d{{1,2}})\s*월(?!\s*\d*\s*일)")


def period_argument(text):
    """구조화 기간 인자를 요청 기간으로 읽는다. 비었거나 모양이 틀리면 None(질의 해석으로 넘어간다)."""
    parts = [part.strip() for part in re.split(r"\s*[~∼–]\s*", str(text or ""))]
    points = [_ARG_POINT.fullmatch(part) for part in parts]
    if len(parts) > 2 or not all(points):
        return None
    spans = []
    for point in points:
        year, month = int(point.group("y")), point.group("m")
        if month:
            last = calendar.monthrange(year, int(month))[1]
            spans.append((date(year, int(month), 1), date(year, int(month), last), "month"))
        else:
            spans.append(_part_span(year, point.groupdict(), "") or (date(year, 1, 1), date(year, 12, 31), "year"))
    start, end = spans[0][0], spans[-1][1]
    if start > end:
        return None
    return {"resolved": True, "start": start.isoformat(), "end": end.isoformat(),
            "precision": _finest(span[2] for span in spans)}


def _calendar_tokens(query):
    """질의의 분기·반기 표기를 기간 토큰으로. (토큰들, 그 표기를 같은 길이 공백으로 가린 질의, 거꾸로 된 범위가 있는가)."""
    tokens, masked, invalid = [], query, False
    for found in _MONTH_TAIL.finditer(query):
        year, first, last = int(found.group("y")), int(found.group("a")), int(found.group("b"))
        if not (1 <= first <= last <= 12):
            invalid = True
            continue
        tokens.append({"start": date(year, first, 1), "end": date(year, last, calendar.monthrange(year, last)[1]),
                       "precision": "month", "span": found.span()})
        masked = masked[:found.start()] + " " * (found.end() - found.start()) + masked[found.end():]
    for found in _CAL_POINT.finditer(masked):
        groups = found.groupdict()
        low = _part_span(int(groups["y"]), groups, "")
        ranged = any(groups.get(name + "2") for name in "qkshj")
        high = _part_span(int(groups["y2"] or groups["y"]), groups, "2") if ranged else low
        if low[0] > high[1]:
            invalid = True
            continue
        tokens.append({"start": low[0], "end": high[1], "precision": _finest((low[2], high[2])), "span": found.span()})
        masked = masked[:found.start()] + " " * (found.end() - found.start()) + masked[found.end():]
    return tokens, masked, invalid


def _period_request(query):
    calendar_tokens, masked, reversed_range = _calendar_tokens(query)
    scan = scan_periods(masked)
    tokens = sorted([*scan["tokens"], *calendar_tokens], key=lambda token: token["span"][0])
    if not calendar_tokens and not scan["invalid"] and len(scan["tokens"]) == 1 and scan["tokens"][0]["precision"] == "year":
        # '2024년 서울 3분기 매출'처럼 연과 분기·반기가 떨어져 있으면 그 연의 분기·반기다.
        yearless = list(_YEARLESS_PART.finditer(masked))
        if len(yearless) == 1 and not scan["ambiguous"]:
            groups, year = yearless[0].groupdict(), scan["tokens"][0]["start"].year
            found = _part_span(year, groups, "")
            if found:
                calendar_tokens = [{"start": found[0], "end": found[1], "precision": found[2], "span": yearless[0].span()}]
                tokens = calendar_tokens
    if scan["invalid"] or scan["ambiguous"] or reversed_range:
        return (None if calendar_tokens or reversed_range else _bare_year_period(query, scan)) or {"resolved": False, "reason": "ambiguous_period"}
    if not tokens:
        return None
    starts, ends = [], []
    for index, token in enumerate(tokens):
        after = query[token["span"][1]:]
        if _OPEN_AFTER.match(after):
            return {"resolved": False, "reason": "open_ended_period"}
        if _FROM.match(after):
            starts.append(index)
        elif _UNTIL.match(after):
            ends.append(index)
    # '부터'는 뒤에 '까지'가 있을 때만 닫힌 범위다.
    if (starts or ends) and not (starts and ends and max(starts) < max(ends) and min(starts) < min(ends)):
        return {"resolved": False, "reason": "open_ended_period"}
    start, end = min(t["start"] for t in tokens), max(t["end"] for t in tokens)
    if scan["loose"]:
        # 연이 없는 '5월' 같은 표기가 섞이면 정확한 달·날을 알 수 없어 연 단위로 넓힌다.
        start, end = start.replace(month=1, day=1), end.replace(month=12, day=31)
    return {"resolved": True, "start": start.isoformat(), "end": end.isoformat(),
            "precision": "year" if scan["loose"] else _finest(t["precision"] for t in tokens)}


def _region_request(region_words):
    if not region_words:
        return None
    row = query_scope_region(region_words)
    if not row:
        return {"resolved": False, "reason": "region_not_unique"}
    return {"resolved": True, "code": row["code"], "name": row["full_name"], "level": row["level"], "row": row}


def requested_scope(query, region_words, period=None):
    """period는 구조화 기간 인자다. 읽히면 질의 문자열의 기간 해석보다 앞선다."""
    return {"region": _region_request(region_words), "period": period_argument(period) or _period_request(query)}


def document_scope(coverage, requested):
    """문서 하나의 요청 대비 관계. 요청한 차원 중 하나라도 선언과 서로소이면 disjoint."""
    coverage = coverage if isinstance(coverage, dict) else {}
    region, time = coverage.get("region") or {}, coverage.get("time") or {}
    dimensions = {}
    want = requested["region"]
    if want and want.get("resolved"):
        dimensions["region"] = region_relation(want["row"], declared_region(region.get("declared")))
    want = requested["period"]
    if want and want.get("resolved"):
        span = declared_time_span(time.get("declared"))
        dimensions["period"] = period_relation(
            (date.fromisoformat(want["start"]), date.fromisoformat(want["end"])), span,
            open_ended=bool(time.get("update_cycle") or time.get("next_update")))
    values = set(dimensions.values())
    if "disjoint" in values:
        relation = "disjoint"
    elif dimensions and values <= {"covers", "overlaps"}:
        relation = "compatible"
    else:
        relation = "unknown"
    return relation, dimensions


def scope_check(query, candidates, *, region_words, period=None):
    """돌려준 후보 전체(guidance 포함)에 대한 지역·기간 범위 사실. 순위와 무관한 읽기 전용 계산.

    region_words는 검색이 이미 해석한 질의 지역 낱말(QueryRelevance.region_words)이다. 목록 항목(detail_items)은
    범위를 검사하지 않으며 이 사실에 섞지 않는다(항목 검색을 켜도 꺼도 같은 값이어야 한다).
    """
    requested = requested_scope(query, region_words, period)
    counts = {"checked": 0, "compatible": 0, "disjoint": 0, "unknown": 0}
    dimensions = {name: dict.fromkeys(RELATIONS, 0)
                  for name in ("region", "period") if (requested[name] or {}).get("resolved")}
    for candidate in candidates:
        relation, found = document_scope(candidate.get("coverage"), requested)
        counts["checked"] += 1
        counts[relation] += 1
        for name, value in found.items():
            dimensions[name][value] += 1
    shown = {name: ({key: value for key, value in want.items() if key != "row"} if want else None)
             for name, want in requested.items()}
    check = {"version": 1, "universe": UNIVERSE, "inventory_complete": False,
             "requested_scope": shown, "documents": counts, "dimensions": dimensions,
             "limitations": list(LIMITATIONS)}
    return check
