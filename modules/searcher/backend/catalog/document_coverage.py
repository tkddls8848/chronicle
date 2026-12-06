"""저장 문서의 범위. 명세의 차원과 관측 표본을 실제 전수 제공 범위로 넓히지 않는다."""
import calendar
import re
from datetime import date, datetime

from .coverage_regions import provider_region
from .file_profiles import file_profiles
from .semantics_fields import field_semantic


# 일반 스키마 어휘 한 표. 출처: 저장 api_spec의 이름/설명, 공공데이터 컬럼 표의
# 행정구역·날짜 표기와 ISO 8601 날짜 형식. 특정 API 이름/필드 약어 사전은 쓰지 않는다.
# 새 외부 사전으로 검증한 표가 아니며, 어휘 근거가 없거나 모호하면 unknown이다.
SCHEMA_TERMS = {
    "emd": r"읍[\s·ㆍ/]*면[\s·ㆍ/]*동|법정동|행정동|\bemd\b",
    "sigungu": r"시[\s·ㆍ/]*군[\s·ㆍ/]*구|시[\s·ㆍ/]*군|시[\s·ㆍ/]*구|\b(?:sigungu|signgu|district)\b",
    "sido": r"시[\s·ㆍ/]*도|광역자치|\b(?:sido|province)\b",
    "address": r"주소|소재지|\baddress\b",
    "region": r"지역|행정구역|법정동|행정동|시[\s·ㆍ/]*군[\s·ㆍ/]*구|시[\s·ㆍ/]*도|\b(?:region|area)\b",
    "code": r"코드|\b(?:code|cd)\b",
    "latitude": r"위도|\b(?:latitude|lat)\b",
    "longitude": r"경도|\b(?:longitude|long|lon)\b",
    "day": r"일자|일시|날짜|년월일|연월일|일별|\b(?:datetime|date|yyyymmdd|yyyy-mm-dd)\b",
    "month": r"년월|연월|월별|월간|\b(?:month|yyyymm|yyyy-mm)\b",
    "year": r"연도|년도|연별|연간|\b(?:year|yyyy)\b",
    "history": r"등록|수정|갱신|생성|입력|업데이트|\b(?:created?|modified|updated?|registered?)\b",
    "quantity": r"(?:건수|횟수|인원수?|금액|수량|비율|면적|개수)\s*(?:\([^)]*\))?$",
}
_TERMS = {key: re.compile(value, re.I) for key, value in SCHEMA_TERMS.items()}


def _text(value):
    return str(value).strip() if value is not None and value != "-" else ""


def _dicts(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def schema_fields(doc):
    """응답 필드·JSON-LD 변수·표준 항목을 Search의 공통 행으로 좁힌다."""
    spec = doc.get("api_spec") or {}
    rows = [row for op in _dicts(spec.get("operations")) for row in _dicts(op.get("response_fields"))]
    for dataset in _dicts(doc.get("jsonld_datasets")):
        variables = dataset.get("variableMeasured")
        for row in variables if isinstance(variables, list) else []:
            if isinstance(row, str):
                rows.append({"name": row})
            elif isinstance(row, dict):
                rows.append({"name": row.get("name"), "description": row.get("description"),
                             "unit": row.get("unitText")})
    rows.extend({"name": row.get("항목명"), "description": row.get("설명")}
                for row in _dicts(doc.get("standard_grid_table")))
    unique = {}
    for row in rows:
        name, description = _text(row.get("name")), _text(row.get("description"))
        if name or description:
            unique.setdefault((name, description), {**row, "name": name, "description": description})
    return list(unique.values())


def fields_text(doc):
    return "\n".join(dict.fromkeys(" ".join(filter(None, (row["name"], row["description"])))
                                   for row in schema_fields(doc)))


def _label(row):
    # camelCase·밑줄을 낱말로 나눠 일반 어휘의 경계를 보존한다.
    name = re.sub(r"([a-z])([A-Z])", r"\1 \2", _text(row.get("name")))
    return (name + " " + _text(row.get("description"))).replace("_", " ")


def _date(value):
    text = _text(value)
    if not re.fullmatch(r"(?:19|20)\d{2}(?:(?:[-./]?\d{2}){1,2})?", text):
        return None
    digits = re.sub(r"\D", "", text)
    fmt = {4: ("%Y", "year"), 6: ("%Y%m", "month"), 8: ("%Y%m%d", "day")}.get(len(digits))
    if fmt:
        try:
            datetime.strptime(digits, fmt[0])
            return fmt[1], digits, text
        except ValueError:
            pass
    return None


def _time_role(row):
    # 값 모양을 보기 전에 기존 의미 판정기로 수량·식별자와 날짜 역할의 충돌을 확인한다.
    field = {key: row[key] for key in ("name", "description", "type") if key in row}
    if row.get("unit"):
        field["description"] = _text(field.get("description")) + " (" + _text(row["unit"]) + ")"
    semantic = field_semantic(field) or {}
    if semantic and semantic.get("kind") != "date":
        return None
    if semantic.get("role") == "history":
        return None
    granularity = {"Y": "year", "YM": "month", "YMD": "day"}.get(semantic.get("granularity"))
    if granularity:
        return granularity
    text = _label(row) + " " + _text(row.get("format"))
    role = next((key for key in ("day", "month", "year") if _TERMS[key].search(text)), None)
    if role:
        return role
    if (row.get("type") in ("date", "datetime") or row.get("declared_type") in ("date", "datetime")
            or row.get("format") in ("date", "date-time")):
        return "day"
    return "unverified" if semantic.get("kind") == "date" or re.search(r"\bperiod\b", text, re.I) else None


def _dimension(rows):
    regions, times, latitude, longitude = [], [], [], []
    for row in rows:
        text, name = _label(row), _text(row.get("name"))
        values = row.get("values", [row.get("example")])
        values = [_text(value) for value in values if value is not None and _text(value)]
        match = lambda key: bool(_TERMS[key].search(text))
        if match("quantity"):
            continue  # '시군구별인원수', '연간금액'은 차원 열이 아니라 수량이다.
        region = next((key for key in ("emd", "sigungu", "sido", "address") if match(key)), None)
        if match("region") and match("code"):
            shapes = {len(value) for value in values if value.isdigit()}
            # 값 모양은 지역 코드라는 역할이 먼저 확인된 경우에만 쓴다.
            if shapes == {10}:
                region = "emd"
            elif shapes == {5}:
                region = "sigungu"
        if region:
            regions.append((region, name, values))
        if match("latitude"):
            latitude.append(name)
        if match("longitude"):
            longitude.append(name)
        if match("history"):
            continue
        role = _time_role(row)
        if not role:
            continue
        dates = [_date(value) for value in values]
        dates = [date for date in dates if date]
        # 잘못된 예 값이 있으면 이름만으로 덮지 않는다.
        granularity = max((date[0] for date in dates), key=("year", "month", "day").index) if dates else None
        if not values:
            granularity = role if role != "unverified" else None
        if granularity:
            times.append((granularity, name, dates))
    if latitude and longitude:
        regions.extend(("coordinate", name, []) for name in [*latitude, *longitude])
    return regions, times


def _observations(doc, source):
    rows = []
    for profile in file_profiles(doc, source):
        if profile["status"] != "ok":
            continue
        sample = profile["sample_rows"]
        for column in profile["columns"]:
            name = column["name"]
            values = [item["value"] for item in column["top_values"]]
            if name in sample["columns"]:
                pos = sample["columns"].index(name)
                values.extend(row[pos] for row in sample["rows"] if row[pos])
            values.extend(value for value in (column["minimum"], column["maximum"]) if value is not None)
            if values:
                rows.append({"name": name, "type": column["type"], "values": list(dict.fromkeys(values))})
    return rows


def coverage_parts(doc, source):
    """(coverage, parts). parts는 범위 지도가 같은 관측값을 다시 읽지 않도록 넘기는 지역 열 값과 관측 열이다."""
    # 포털 속성의 '전체 행'/'전체행', '공간 범위'/'공간범위'는 같은 머리글이다.
    info = {re.sub(r"\s+", "", key): value for key, value in (doc.get("info") or {}).items()}
    fields = schema_fields(doc)
    spec = doc.get("api_spec") or {}
    params = [row for op in _dicts(spec.get("operations")) for row in _dicts(op.get("request_params"))]
    regions, times = _dimension([*fields, *params])
    observed = _observations(doc, source)
    definitions = {}
    for field in fields:
        definition = tuple(_text(field.get(key)) for key in ("description", "type", "format", "unit"))
        definitions.setdefault(field["name"], set()).add(definition)
    for row in observed:
        same_name = definitions.get(row["name"], set())
        if len(same_name) == 1:
            description, declared_type, fmt, unit = next(iter(same_name))
            row.update(description=description, declared_type=declared_type, format=fmt, unit=unit)
            row["type"] = row["type"] or declared_type
    profile_regions, profile_times = _dimension(observed)
    regions, times = profile_regions or regions, profile_times or times
    region_level = next((key for key in ("emd", "sigungu", "sido", "address", "coordinate")
                         if any(row[0] == key for row in regions)), "unknown")
    granularity = next((key for key in ("day", "month", "year") if any(row[0] == key for row in times)), "unknown")
    declared_region, declared_time = _text(info.get("공간범위")), _text(info.get("시간범위"))
    if region_level == "unknown" and declared_region in ("없음", "해당없음", "해당 없음"):
        region_level = "none"
    if granularity == "unknown" and declared_time in ("없음", "해당없음", "해당 없음"):
        granularity = "none"
    region = {"level": region_level, "evidence": list(dict.fromkeys(row[1] for row in regions if row[1])),
              "declared": declared_region, "provider_region": provider_region(info.get("제공기관"))}
    time = {"granularity": granularity, "evidence": list(dict.fromkeys(row[1] for row in times if row[1])),
            "declared": declared_time, "update_cycle": _text(info.get("업데이트주기") or info.get("갱신주기")),
            "next_update": _text(info.get("차기등록예정일"))}
    if profile_regions:
        region["observed_values"] = list(dict.fromkeys(value for _, _, values in profile_regions for value in values))[:20]
    # 같은 단위끼리만 최소/최대를 비교한다. 표본 통계이며 모집단의 시작/끝이 아니다.
    dates = [date for kind, _, values in profile_times if kind == granularity for date in values if date[0] == granularity]
    if dates:
        time.update(observed_min=min(dates, key=lambda date: date[1])[2],
                    observed_max=max(dates, key=lambda date: date[1])[2])
    measures = []
    for field in fields:
        # JSON-LD의 명시 단위도 기존 Search 수치 판정기로 검증한다.
        measure_field = {**field, "description": field["description"] + " (" + _text(field["unit"]) + ")"} if field.get("unit") else field
        semantic = field_semantic(measure_field) or {}
        if semantic.get("kind") == "numeric":
            measure = {"name": field["name"], "unit": semantic.get("unit") or _text(field.get("unit"))}
            if measure not in measures:
                measures.append(measure)
        if len(measures) == 8:
            break
    raw_rows = re.sub(r",", "", _text(info.get("전체행")))
    coverage = {"region": region, "time": time, "measures": measures,
                "rows": int(raw_rows) if raw_rows.isdigit() else None,
                "basis": "profile" if observed else "metadata"}
    return coverage, {"info": info, "region_columns": profile_regions, "observed": observed}


def document_coverage(doc, source):
    return coverage_parts(doc, source)[0]


# 명시한 연·연월·날짜 표기만 읽는다. 상대 시점("작년")·시기 범위("2020년대")는 해석하지 않는다.
_YEAR = r"(?:19|20)\d{2}"
_RANGE_MARK = r"[~∼–-]"
_PERIOD = re.compile(
    rf"(?<!\d)(?P<ra>{_YEAR})\s*(?:년)?\s*{_RANGE_MARK}\s*(?P<rb>{_YEAR})(?:\s*년)?(?!\d)"
    rf"|(?<!\d)(?P<iy>{_YEAR})\s*[-./]\s*(?P<im>\d{{1,2}})(?:\s*[-./]\s*(?P<id>\d{{1,2}}))?(?!\d)"
    rf"|(?<!\d)(?P<ky>{_YEAR})\s*년(?:\s*(?P<km>\d{{1,2}})\s*월(?:\s*(?P<kd>\d{{1,2}})\s*일)?)?")
_BARE_NUMBER = re.compile(rf"(?<!\d){_YEAR}(?:\d{{2}}(?:\d{{2}})?)?(?!\d)")
_LOOSE_UNIT = re.compile(r"(?<!\d)\d{1,2}\s*[월일]")


def _span(year, month=None, day=None):
    """달력에 있는 (시작일, 끝일, 정밀도). 없는 날짜는 None."""
    try:
        if month is None:
            return date(year, 1, 1), date(year, 12, 31), "year"
        if day is None:
            return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1]), "month"
        return date(year, month, day), date(year, month, day), "day"
    except ValueError:
        return None


def scan_periods(text):
    """글 속 명시 기간 표기를 모두 읽는다.

    tokens: 위치·시작·끝·정밀도. invalid: 달력에 없는 날짜나 거꾸로 된 범위. ambiguous: 어느 표기에도
    들지 않은 연도꼴 숫자. loose: 연이 붙지 않은 'n월·n일'(있으면 호출자가 범위를 넓혀 읽는다).
    """
    tokens, invalid, last = [], False, 0
    rest = []
    for match in _PERIOD.finditer(text):
        group = match.groupdict()
        if group["ra"]:
            low, high = _span(int(group["ra"])), _span(int(group["rb"]))
            found = (low[0], high[1], "year") if low[0] <= high[1] else None
        elif group["iy"]:
            found = _span(int(group["iy"]), int(group["im"]), int(group["id"]) if group["id"] else None)
        else:
            found = _span(int(group["ky"]), int(group["km"]) if group["km"] else None,
                          int(group["kd"]) if group["kd"] else None)
        if found is None:
            invalid = True
            continue
        tokens.append({"start": found[0], "end": found[1], "precision": found[2], "span": match.span()})
        rest.append(text[last:match.start()])
        last = match.end()
    rest.append(text[last:])
    leftover = " ".join(rest)
    return {"tokens": tokens, "invalid": invalid, "ambiguous": bool(_BARE_NUMBER.search(leftover)),
            "loose": bool(_LOOSE_UNIT.search(leftover))}


def declared_time_span(text):
    """시간범위 선언 전체가 닫힌 연·연월·날짜 범위일 때만 (시작일, 끝일). 그 밖은 None.

    '현재'·'이후'·'기준'이 붙거나 날짜 하나만 있는 선언(조회 기준일일 수 있다)은 읽지 않는다.
    """
    text = _text(text)
    scan = scan_periods(text) if text else None
    if not scan or scan["invalid"] or scan["ambiguous"] or not 1 <= len(scan["tokens"]) <= 2:
        return None
    tokens = scan["tokens"]
    before, after = text[:tokens[0]["span"][0]], text[tokens[-1]["span"][1]:]
    if before.strip():
        return None
    if len(tokens) == 1:
        tail = re.fullmatch(rf"\s*{_RANGE_MARK}\s*(\d{{1,2}})\s*월\s*", after)
        first = tokens[0]
        if tail and first["precision"] == "month":
            # '2023년 5월 ~ 6월'은 같은 해의 끝 달이다.
            end = _span(first["start"].year, int(tail.group(1)))
            return (first["start"], end[1]) if end and end[1] >= first["start"] else None
        return (first["start"], first["end"]) if not after.strip() and first["precision"] != "day" else None
    between = text[tokens[0]["span"][1]:tokens[1]["span"][0]]
    if after.strip() or not re.fullmatch(rf"\s*{_RANGE_MARK}\s*", between):
        return None
    start, end = tokens[0]["start"], tokens[1]["end"]
    return (start, end) if start <= end else None


def period_relation(requested, declared, *, open_ended=False):
    """요청 기간과 선언 기간의 관계: covers/overlaps/disjoint/unknown.

    선언 끝보다 나중인 기간은 갱신되는 자료일 수 있어 open_ended(갱신 주기 선언)이면 unknown이다.
    """
    if not requested or not declared:
        return "unknown"
    if requested[1] < declared[0]:
        return "disjoint"
    if requested[0] > declared[1]:
        return "unknown" if open_ended else "disjoint"
    return "covers" if declared[0] <= requested[0] and requested[1] <= declared[1] else "overlaps"


def coverage_summary(coverage):
    if not isinstance(coverage, dict):
        return "범위 미확인"
    region, time = coverage["region"], coverage["time"]
    level = {"sido": "시도", "sigungu": "시군구", "emd": "읍면동", "address": "주소", "coordinate": "좌표"}.get(region["level"])
    parts = [f"지역 {level} 단위" if level else "지역 차원 없음" if region["level"] == "none" else "지역 미확인"]
    if region["declared"]:
        parts.append("선언 " + region["declared"])
    parts.append({"year": "연별", "month": "월별", "day": "일별", "none": "기간 차원 없음"}.get(time["granularity"], "기간 미확인"))
    if coverage["rows"] is not None:
        parts.append(f"약 {coverage['rows']:,}행")
    if time["update_cycle"]:
        parts.append(time["update_cycle"] + " 갱신")
    if coverage["basis"] == "profile":
        parts.append("관측 표본 기준")
    return " · ".join(parts)[:160]
