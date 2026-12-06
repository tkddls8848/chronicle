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


# 구조화 기간 인자: 연(2025)·연월(2025-03, 202503)이거나 '~'로 이은 둘(2023~2025). 질의 문자열 해석과 같은 모양의 요청을 만든다.
_ARG_POINT = re.compile(r"(?P<y>(?:19|20)\d{2})(?:-?(?P<m>0[1-9]|1[0-2]))?")


def period_argument(text):
    """구조화 기간 인자를 요청 기간으로 읽는다. 비었거나 모양이 틀리면 None(질의 해석으로 넘어간다)."""
    parts = [part.strip() for part in str(text or "").split("~")]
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
            spans.append((date(year, 1, 1), date(year, 12, 31), "year"))
    start, end = spans[0][0], spans[-1][1]
    if start > end:
        return None
    return {"resolved": True, "start": start.isoformat(), "end": end.isoformat(),
            "precision": "month" if any(span[2] == "month" for span in spans) else "year"}


def _period_request(query):
    scan = scan_periods(query)
    tokens = scan["tokens"]
    if scan["invalid"] or scan["ambiguous"]:
        return _bare_year_period(query, scan) or {"resolved": False, "reason": "ambiguous_period"}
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
            "precision": "year" if scan["loose"] else max((t["precision"] for t in tokens),
                                                         key=("year", "month", "day").index)}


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
