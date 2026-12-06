"""전체 응답 행의 수치·날짜 통계와 단위 표시."""

from __future__ import annotations

import re
import math
import json
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

from .records import _envelope_total, _records
from .selection import RowSelection, _field, _loose, _resolve_field
from .spec import OperationInfo
from .value_formats import _NUMBER
from .models import PublicApiError
from .file_data import _large_integer


_LEADING_ZERO = re.compile(r"^-?0[0-9]")
# epoch 밀리초(2001~2033년)와 그런 값을 담는 열 이름(resDate·updateTime·등록일시).
_EPOCH_MS = re.compile(r"^1[0-9]{12}$")
_DOTTED_MONTH = re.compile(r"^(?:19|20)\d{2}\.(?:0[1-9]|1[0-2])$")
_TIME_NAME = re.compile(r"date|time|일자|일시|시각|(?:tm|dt)$", re.IGNORECASE)
_KST = timezone(timedelta(hours=9))
_IDENTIFIER_SUFFIX = re.compile(r"(?:Cd|Code|Id|Pk|Sn|Seq)$", re.IGNORECASE)
# 날짜·연도·연월 열로 볼 이름. 값이 2024·202405처럼 수와 구별되지 않을 때 이름으로 가른다.
_DATE_NAME = re.compile(
    r"date|time|year|month|ymd|(?:ym|yr|yy|tm|dt|de|dttm)$|일자|일시|시각|날짜|년월|연월|연도|년도|기준일|[일월년]$", re.IGNORECASE
)
_SEPARATED_MOMENT = re.compile(r"^(\d{4})[-./](\d{1,2})(?:[-./](\d{1,2}))?(?:[ T](\d{1,2}):(\d{2})(?::\d{2})?)?$")
_NAME_TOKENS = re.compile(r"[A-Z]{2,}(?=[A-Z][a-z]|[^A-Za-z]|$)|[A-Z]?[a-z]+|[A-Z]+")
# 양이 아닌 열: 순번·식별자·차수·분기·층·순위·좌표·위경도·격자·등급·구분·방향(F2). 이름 끝말로만 본다
# ('1등급인원수'는 수량이다).
_NOT_MEASURE_TOKENS = frozenset({
    "rnum", "rn", "rownum", "no", "seq", "sn", "idx", "key", "id", "cd", "code", "pk", "lv", "lvl", "level", "ord",
    "order", "rank", "floor", "flr", "x", "y", "lat", "lon", "lng", "lot", "la", "lo", "latitude", "longitude", "nx",
    "ny", "xcrd", "ycrd", "xpos", "ypos", "mapx", "mapy", "qrtr", "quarter", "zip", "zipcode", "tel", "telno",
    "phone", "callsign", "vec", "wd", "dir", "direction", "grade", "yn", "se", "gbn", "div", "jibun", "bunji", "bun", "ji",
    "bonbun", "bubun", "pnu", "sz", "size", "nth", "seqno",
    # 상태·유형 코드(충전기 stat 2·3, chgerType 06)는 더하지 않는다.
    "stat", "status", "sttus", "state", "type", "kind",
})
_NOT_MEASURE_WORDS = re.compile(
    r"(연번|순번|번호|차수|분기|좌표|위도|경도|층|코드|순위|레벨|등급|구분|여부|방향|풍향|지번|번지|본번|부번|규격|상태|유형|종류|[XY])\s*(?:\([^)]*\))?$"
)
# 행마다 단위를 담는 열(unit·단위). 값이 여럿이면 다른 단위의 값을 한데 센 것이다(10kg 망과 1포기).
_UNIT_COLUMN = re.compile(r"^(?:unit|unitnm|unitname|단위|단위명)$", re.IGNORECASE)
_LOWER_IDENTIFIER = re.compile(r"(?:no|seq|cd|code|id|key)$")
# 지역 코드·등급과 달리 행을 식별하는 이름만 쓴다. 이름 추측은 모든 행의 값이 다를 때만 적용한다.
_ROW_ID_TOKENS = frozenset({"rnum", "rn", "rownum", "rownumber", "rowno", "seq", "seqno", "sn", "idx", "id", "pk"})
_ROW_ID_WORDS = re.compile(r"(?:연번|순번|행번호|일련번호)$")
# 더해서 뜻이 없는 양(F5): 평균·농도·비율·지수·최고/최저·단가·기온·습도·속도. Search가 additive=false로 밝힌
# 열과 이름이 이런 말인 열은 평균·최소·최대·중앙값만 낸다.
_NON_ADDITIVE_WORDS = re.compile(
    r"평균|농도|[율률]|지수|최고|최대|최저|최소|단가|요금|기온|온도|습도|속도|기준|%|ppm|㎍|℃|avg|average|mean|ratio|percent|pct|temp",
    re.IGNORECASE,
)
# 단가·요금(charge·fee·fare·price·prc)은 행끼리 더하지 않는다. 금액 합계는 amount·amt로 쓴다.
_NON_ADDITIVE_TOKENS = frozenset({"rate", "rt", "ta", "hm", "ws", "pa", "ps", "rh", "tmp", "stdr", "std", "limit",
                                  "charge", "fee", "fare", "price", "prc"})
# 소계·합계 행(F1). 이 값을 담은 행은 다른 행을 이미 더한 것이라 통계에서 뺀다.
_TOTAL_LABELS = frozenset({"합계", "소계", "계", "총계", "전체", "합", "총합", "누계", "총", "total", "subtotal", "sum", "all"})
# '전국'은 같은 열에 시도 행이 함께 올 때 그 행들을 모은 값이다(aT 소매가격의 전국·서울·부산). 전국 행만 오면 센다.
_NATIONAL_LABELS = frozenset({"전국"})
# 시도·시군구 이름 열에서 아래 단위 행이 함께 있는 위 단위('창원시'와 '창원시 의창구').
_PARENT_SUFFIX = ("시", "도", "군", "구")
# 수치 열의 값 자리에 든 상태 문구: 숫자 없는 한글 문구, '-', N/A.
_STATUS_TEXT = re.compile(r"^(?:-+|–|N/?A|null|[^\d]*[가-힣][^\d]*)$", re.IGNORECASE)
_CENSORED = re.compile(r"^[<>]=?\s*-?\d[\d,]*(?:\.\d+)?$")
# 측정값 자리에 넣는 결측 표시(-999, 9999). 다른 값보다 10배 넘게 크면 값으로 세지 않는다(F6).
_SENTINEL = re.compile(r"^(?:-9{2,}|9{4,})(?:\.(?:0+|9+))?$")
MAX_NUMERIC_FIELDS = 30
MAX_DATE_FIELDS = 10
CONSTANT_MIN_ROWS = 5


MAX_REQUESTED_GROUPS = 50


def _validate_aggregates(aggregates: dict[str, list[str]] | None, group_by: list[str] | None = None) -> None:
    if group_by is not None:
        if (not aggregates or not isinstance(group_by, list) or not 1 <= len(group_by) <= 2
                or any(not isinstance(name, str) or not name.strip() or len(name) > 64 for name in group_by)
                or len(set(group_by)) != len(group_by)):
            raise PublicApiError("group_by는 aggregates와 함께 서로 다른 열 이름 1~2개를 지정하세요(64자 이내).")
    if aggregates is None:
        return
    if not isinstance(aggregates, dict) or not 1 <= len(aggregates) <= 5:
        raise PublicApiError('aggregates는 최대 5개 열의 통계 목록이어야 합니다. 예: {"열이름": ["sum"]}')
    for name, metrics in aggregates.items():
        if not isinstance(name, str) or not name.strip() or len(name) > 64:
            raise PublicApiError('aggregates 열 이름은 빈 값 없이 64자 이내로 지정하세요. 예: {"열이름": ["sum"]}')
        if (not isinstance(metrics, list) or not metrics or len(metrics) > 5
                or any(not isinstance(metric, str) or metric not in {"sum", "mean", "median", "min", "max"} for metric in metrics)):
            raise PublicApiError('aggregates 통계는 sum·mean·median·min·max만 지정하세요. 예: {"열이름": ["sum"]}')


def _requested_statistics(rows: list[dict], operation: OperationInfo, aggregates: dict[str, list[str]], summary: dict,
                          group_by: list[str] | None = None) -> dict:
    partial = {key: summary[key] for key in ("sample_preview", "partial_file", "unscanned_rows", "skipped_rows", "more_possible", "not_called_periods", "scan_diagnosis", "list_changed")
               if summary.get(key)}
    if (summary.get("period_counts") or {}).get("failed"):
        partial["failed_periods"] = summary["period_counts"]["failed"]
    if any(entry.get("more_possible") for entry in summary.get("periods", [])):
        partial["more_possible"] = True
    if summary.get("row_structure") or summary.get("empty_page"):
        partial["row_structure"] = True
    total = str(summary.get("total_count", "")).replace(",", "")
    complete = False if partial else True if total.isdigit() and summary.get("scanned_rows", 0) >= int(total) else None
    if not partial and summary.get("periods"):
        periods = summary["periods"]
        complete = True if all(str(entry.get("total_count", "")).isdigit() and
                               entry.get("scanned_rows", 0) >= int(entry["total_count"]) for entry in periods) else None
    result = {"basis": "client_specified", "semantic_validation": "unverified", "rows": len(rows),
              "partial": bool(partial), "complete": complete, "scope": "received_matched_rows"}
    if partial:
        result["partial_reasons"] = partial
    keys = dict.fromkeys(key for row in rows for key in row)
    if group_by:
        sources = {name: _resolve_field(keys, name) for name in group_by}
        if rows and any(source is None for source in sources.values()):
            raise PublicApiError("group_by 열이 응답에 없습니다. 응답의 열 이름을 확인하세요.")
        if len(set(sources.values())) != len(sources) and rows:
            raise PublicApiError("group_by에 같은 원 열을 두 번 지정했습니다. 서로 다른 열을 지정하세요.")
        groups = {}
        missing_rows = 0
        for row in rows:
            conditions = {name: row.get(source) for name, source in sources.items()}
            conditions = {name: None if value is None or isinstance(value, str) and not value.strip() else value
                          for name, value in conditions.items()}
            if any(isinstance(value, (dict, list)) for value in conditions.values()):
                raise PublicApiError("group_by는 문자열·수·빈 값인 열만 묶을 수 있습니다.")
            missing_rows += any(value is None for value in conditions.values())
            key = json.dumps(conditions, ensure_ascii=False, default=str)
            groups.setdefault(key, (conditions, []))[1].append(row)
        result.update(group_by=list(group_by), groups_total=len(groups), truncated=len(groups) > MAX_REQUESTED_GROUPS,
                      omitted_groups=max(0, len(groups) - MAX_REQUESTED_GROUPS), missing_group_rows=missing_rows,
                      missing_group_policy="null_bucket", groups=[])
        for conditions, group in list(groups.values())[:MAX_REQUESTED_GROUPS]:
            fields = _requested_fields(group, operation, aggregates, summary, keys)
            result["groups"].append({"conditions": conditions, "rows": len(group), "fields": fields})
    else:
        result["fields"] = _requested_fields(rows, operation, aggregates, summary, keys)
    return result


def _requested_fields(rows, operation, aggregates, summary, keys):
    units = {_loose(name): unit for name, unit in operation.units.items()}
    fields = {}
    for name, metrics in aggregates.items():
        entry: dict = {"count": 0}
        fields[name] = entry
        source = _resolve_field(keys, name)
        if source is None or name in summary.get("unknown_fields", []):
            entry["reason"] = "수신한 행에 해당 열이 없습니다."
            continue
        contract = next((value for field, value in operation.validity.items() if _loose(field) == _loose(name)), {})
        if contract.get("unit_conflict"):
            entry["reason"] = "명세의 단위 선언이 충돌합니다."
            continue
        columns = [column for field, column in operation.unit_fields.items() if _loose(field) == _loose(name)]
        if not columns and _loose(name) not in units:
            columns = [field for row in rows for field in row if _UNIT_COLUMN.match(_loose(field))]
        unit_values = {str(_field(row, column, "")).strip() for column in set(columns) for row in rows}
        if columns and (len(set(columns)) != 1 or len(unit_values) != 1 or "" in unit_values):
            entry["reason"] = "단위가 섞였거나 단위 열의 대응이 미확인입니다."
            continue
        raw = [str(row.get(source, "")).strip() for row in rows]
        if any(_large_integer(value) for value in raw):
            entry.update(excluded_rows=len(rows), reason="안전 정수 범위를 넘는 정수 표기는 수량으로 계산하지 않습니다.")
            continue
        missing = set(contract.get("missing_values", []))
        numbers = [float(value.replace(",", "")) for value in raw if value not in missing and _NUMBER.fullmatch(value)]
        numbers = [value for value in numbers if math.isfinite(value)]
        entry.update(count=len(numbers), excluded_rows=len(rows) - len(numbers))
        if unit := units.get(_loose(name)) or next(iter(unit_values), ""):
            entry["unit"] = unit
        if not numbers:
            entry["reason"] = "유효한 수치가 없어 계산하지 않았습니다."
            continue
        calculations = {"sum": lambda: sum(numbers), "mean": lambda: statistics.fmean(numbers),
                        "median": lambda: statistics.median(numbers), "min": lambda: min(numbers), "max": lambda: max(numbers)}
        for metric in dict.fromkeys(metrics):
            try:
                value = calculations[metric]()
            except (OverflowError, statistics.StatisticsError):
                entry["reason"] = "산술 결과가 유한한 수 범위를 벗어났습니다."
                continue
            if math.isfinite(value):
                entry[metric] = round(value, 4)
            else:
                entry["reason"] = "산술 결과가 유한한 수 범위를 벗어났습니다."
    return fields


def _date_or_time(text: str) -> bool:
    """날짜·시각처럼 생긴 숫자는 양으로 더하지 않는다. 열 전체가 2024.05 꼴이면 연월이지 소수가 아니다."""
    if _DOTTED_MONTH.match(text):
        return True
    if not text.isdigit():
        return False
    if len(text) == 4:
        # HHMM 시각(하루 끝 2400 포함)과 1900~2100년(연도를 더하지 않는다).
        return int(text[:2]) <= 23 and int(text[2:]) <= 59 or text == "2400" or 1900 <= int(text) <= 2100
    if len(text) not in (8, 10, 12, 14):
        return False
    return 1 <= int(text[4:6]) <= 12 and 1 <= int(text[6:8]) <= 31


def _moment(text: str) -> str | None:
    """날짜·연월·연도·시각 값의 정렬 키(숫자열). 날짜가 아니면 None이다."""
    found = _SEPARATED_MOMENT.match(text)
    if found:
        year, month, day, hour, minute = found.groups()
        # 점 하나로 이은 값(1020.8 hPa)은 연도 범위가 아니면 연월이 아니라 소수다.
        if not 1 <= int(month) <= 12 or (day and not 1 <= int(day) <= 31) or (
                not day and not 1900 <= int(year) <= 2100):
            return None
        return f"{year}{int(month):02d}" + (f"{int(day):02d}" if day else "") + (f"{int(hour):02d}{minute}" if hour else "")
    if not text.isdigit():
        return None
    if len(text) == 6:
        return text if 1900 <= int(text[:4]) <= 2100 and 1 <= int(text[4:]) <= 12 else None
    return text if _date_or_time(text) else None


def _period_key(text: str) -> bool:
    """연(YYYY)·연월(YYYYMM) 값이면 True. 네 자리 시각(0600)은 연도가 아니다."""
    key = _moment(str(text)) or ""
    return len(key) in (4, 6) and 1900 <= int(key[:4]) <= 2100


def _name_tokens(name: str) -> list[str]:
    return [token.lower() for token in _NAME_TOKENS.findall(re.sub(r"[^0-9A-Za-z]+", " ", str(name)))]


def _not_measure(name: str) -> bool:
    """이름이 순번·식별자·차수·층·좌표·등급·방향인 열(nodeno·rnum·연번·X좌표·lv)."""
    tokens = _name_tokens(name)
    if _loose(name) in {"floornum", "floornumber"}:
        return True
    if tokens and tokens[-1] in _NOT_MEASURE_TOKENS:
        return True
    if len(tokens) == 1 and not re.search(r"[A-Z]", str(name)[1:]) and _LOWER_IDENTIFIER.search(tokens[0]):
        return True
    return bool(_IDENTIFIER_SUFFIX.search(str(name)) or _NOT_MEASURE_WORDS.search(str(name).strip()))


def _label_fields(rows: list[dict]) -> list[str]:
    """행 이름 열(stationName·지점명). 한 열로 행이 거의 갈리지 않으면(단지 이름이 되풀이되는 거래) 앞 두 글자 열을 합친다.

    글자 열은 모든 행에 있고 수·날짜가 아니며 40자 이하이고 값이 둘 이상인 열이다. 이름 열을 먼저 쓴다.
    """
    if len(rows) < 2:
        return []
    texts = []
    for name in dict.fromkeys(key for row in rows for key in row):
        values = [str(row.get(name) or "").strip() for row in rows]
        if (all(values) and not any(_NUMBER.match(value) or _moment(value) for value in values)
                and max(map(len, values)) <= 40 and len(set(values)) > 1):
            texts.append((str(name), len(set(values))))
    if not texts:
        return []
    # 설비 여부·설치장소가 앞에 와도 시설명(RSTRM_NM)으로 행을 부른다.
    texts.sort(key=lambda item: not (
        (_name_tokens(item[0]) or [""])[-1] in {"name", "nm", "title"}
        or item[0].endswith(("명", "이름"))
    ))
    if texts[0][1] > len(rows) / 2 or len(texts) == 1:
        return [texts[0][0]]
    return [texts[0][0], texts[1][0]]


def _extreme_labels(rows: list[dict], name: str, labels: list[str]) -> dict:
    pairs = []
    for row in rows:
        text = str(row.get(name, "")).strip()
        if _NUMBER.match(text) and not _SENTINEL.match(text):
            pairs.append((float(text.replace(",", "")), " ".join(str(row.get(label, "")).strip() for label in labels)))
    if not pairs:
        return {}
    top, bottom = max(pairs)[0], min(pairs)[0]
    # 같은 이름이 여러 행이면 한 번만 둔다.
    return {"max_at": list(dict.fromkeys(lab for value, lab in pairs if value == top))[:3],
            "min_at": list(dict.fromkeys(lab for value, lab in pairs if value == bottom))[:3],
            "label_field": " + ".join(labels)}


def _non_additive(name: str) -> bool:
    return bool(_NON_ADDITIVE_WORDS.search(str(name)) or set(_name_tokens(name)) & _NON_ADDITIVE_TOKENS)


def _measure_columns(rows: list[dict], skip: frozenset[str] = frozenset(), known: frozenset[str] = frozenset()) -> list[str]:
    """집계행을 검증할 수치 열: 값의 8할 이상이 수이고 이름·앞자리 0·날짜 꼴로 보아 양인 열.
    ``skip``은 Search가 날짜·식별자·지역 등 양이 아니라고 한 열이다(정규화한 이름)."""
    found = []
    for name in dict.fromkeys(key for row in rows for key in row):
        if _loose(name) in skip or _loose(name) not in known and _not_measure(str(name)):
            continue
        texts = [str(row.get(name, "")).strip() for row in rows]
        texts = [text for text in texts if text]
        if any(_large_integer(text) for text in texts):
            continue
        numbers = [text for text in texts if _NUMBER.match(text)
                   and (_loose(name) in known or not _LEADING_ZERO.match(text))]
        if len(texts) >= 2 and len(numbers) >= 0.8 * len(texts) and (
                _loose(name) in known or not all(_date_or_time(text) for text in numbers)):
            found.append(name)
    return found


def _number(row: dict, name: str) -> float | None:
    text = str(row.get(name, "")).strip()
    return float(text.replace(",", "")) if _NUMBER.match(text) and not _large_integer(text) else None


def _aggregates(parents: list[dict], children: list[dict], measures: list[str],
                averaged: frozenset[str] = frozenset()) -> bool:
    """위 단위 행의 값이 아래 행들을 모은 값인가. 한 수치 열이라도 합(허용 오차 1%)이어야 한다.
    ``averaged``는 더해서 뜻이 없는 양(소매가격) 열이다. 그 열은 아래 행 산술평균의 5% 안이어도 모은 값으로 본다."""
    for name in measures:
        values = [value for value in (_number(row, name) for row in children) if value is not None]
        if len(values) < 1:
            continue
        if not any(values):
            # 아래 행이 모두 0이면 0=0 등식은 모은 값이라는 근거가 아니다.
            continue
        for parent in parents:
            total = _number(parent, name)
            if total is None:
                continue
            mean = sum(values) / len(values)
            if (name not in averaged and abs(total - sum(values)) <= max(1.0, 0.01 * abs(total))) or (
                    name in averaged and len(values) >= 2 and mean and abs(total - mean) <= 0.05 * abs(mean)):
                return True
    return False


# 시도 이름(정식·약칭). 집계행 판정의 지역 차원 구조에만 쓴다. MCP 지역표와 같은 목록이다.
_SIDO_NAMES = frozenset({
    "서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종", "경기", "강원", "충북", "충남", "전북", "전남", "경북",
    "경남", "제주", "전남광주",
})


def _is_sido_name(text: str) -> bool:
    from ..regions import sido_by_name

    return text in _SIDO_NAMES or sido_by_name(text) is not None


# 행 전체를 모은 값이라고 말하는 낱말. '전체'·'합'·'총'·all은 목록의 일반 값('지원대상 전체')에도 나와 합 검증을 거친다.
_STRONG_TOTAL_LABELS = frozenset({"합계", "소계", "계", "총계", "누계", "총합", "total", "subtotal", "sum"})


def _excluded_rows(rows: list[dict], skip: frozenset[str] = frozenset(),
                   non_additive: frozenset[str] = frozenset(), complete: bool = True,
                   identifiers: frozenset[str] = frozenset(),
                   group_dimensions: frozenset[str] = frozenset(),
                   regions: frozenset[str] = frozenset(),
                   region_codes: frozenset[str] = frozenset(),
                   known: frozenset[str] = frozenset()) -> tuple[set[int], dict]:
    """통계에서 뺄 행: 소계·합계 행과, 아래 단위 행이 함께 온 위 단위 행(F1).

    수치 열이 없는 목록(질의응답·공고·시설)에는 셀 집계가 없으므로 아무 행도 빼지 않는다. '전국' 행과 위 단위 행은
    한 수치 열이라도 실제로 아래 행들을 모은 값일 때만 뺀다. 검증되지 않으면 원행과 보류 이유를 남긴다.
    """
    excluded: set[int] = set()
    notes: dict = {}
    identity = set(identifiers)
    for name in dict.fromkeys(key for row in rows for key in row):
        if _loose(name) in known:
            continue
        if _loose(name) in group_dimensions or _DATE_NAME.search(str(name)) or _UNIT_COLUMN.match(str(name)):
            continue
        values = [str(row.get(name, "")).strip() for row in rows]
        tokens = _name_tokens(name)
        if (values and all(values) and len(set(values)) == len(rows)
                and (tokens and tokens[-1] in _ROW_ID_TOKENS or _ROW_ID_WORDS.search(str(name))
                     or _loose(name) in {"rownumber", "rowno", "rownum"})):
            identity.add(_loose(name))
    measures = _measure_columns(rows, skip | frozenset(identity), known)
    if not measures:
        return excluded, notes

    def compact(value: Any) -> str:
        return re.sub(r"\s+", "", str(value)).lower()

    subtotal: set[int] = set()
    dimensions = list(dict.fromkeys(key for row in rows for key in row
                                    if key not in measures and _loose(key) not in identity))
    additive_measures = [name for name in measures if _loose(name) not in non_additive
                         and (_loose(name) in known or not _non_additive(str(name)))]
    candidates: set[int] = set()
    for name in dimensions:
        values = [str(row.get(name, "")).strip() for row in rows]
        for index, text in enumerate(values):
            if compact(text) in _STRONG_TOTAL_LABELS | _NATIONAL_LABELS and any(
                    other and compact(other) not in _STRONG_TOTAL_LABELS | _TOTAL_LABELS | _NATIONAL_LABELS
                    for other in values):
                candidates.add(index)

    regional_values = {name: [str(row.get(name, "")).strip() for row in rows]
                       for name in dimensions if _loose(name) in regions}

    def regional_children(index, name):
        values = regional_values[name]
        text = values[index]
        prefixed = [spot for spot, value in enumerate(values) if value.startswith(text + " ")]
        if text.endswith(_PARENT_SUFFIX) and prefixed:
            return prefixed
        return []

    regional = {(index, name): regional_children(index, name)
                for name in regional_values for index in range(len(rows))}
    candidates.update(index for (index, name), children in regional.items() if children)

    aliases = {dimension: {dimension} for dimension in dimensions}
    # 이름·코드가 하나씩이고 일대일로 대응할 때만 같은 축으로 읽는다.
    code_columns = [name for name in dimensions if _loose(name) in region_codes]
    for dimension in dimensions:
        if _loose(dimension) not in regions or len(regional_values) != 1 or len(code_columns) != 1:
            continue
        for name in code_columns:
            pairs = {(str(row.get(dimension, "")), str(row.get(name, ""))) for row in rows}
            if (all(left and right for left, right in pairs)
                    and len(pairs) == len({left for left, _ in pairs}) == len({right for _, right in pairs})):
                aliases[dimension].add(name)

    def same_group(parent, child, dimension):
        return all(child.get(name) == parent.get(name) for name in dimensions if name not in aliases[dimension])

    for index, row in enumerate(rows) if complete else ():
        for dimension in dimensions:
            label = compact(row.get(dimension, ""))
            if label not in _STRONG_TOTAL_LABELS | _TOTAL_LABELS:
                continue
            # 같은 기간·단위·다른 분류를 가진 하위 행만 비교한다. 고정 총계 열은 하위 행이 없다.
            children = [other for spot, other in enumerate(rows) if spot != index
                        and compact(other.get(dimension, "")) not in _STRONG_TOTAL_LABELS | _TOTAL_LABELS
                        and dimension in other
                        and same_group(row, other, dimension)]
            if children and _aggregates([row], children, additive_measures):
                subtotal.add(index)
                break
    # 받지 못한 쪽이 남았으면 아래 행이 다 오지 않았다. 합 검증으로 빼는 전국·위 단위 행은 그대로 센다.
    for name in dimensions if complete else ():
        values = {compact(row.get(name, "")) for row in rows if isinstance(row.get(name), str)}
        if values & _NATIONAL_LABELS and values - _NATIONAL_LABELS:
            national = [index for index, row in enumerate(rows) if compact(row.get(name, "")) in _NATIONAL_LABELS]
            for index in national:
                others = [row for spot, row in enumerate(rows) if spot not in national and spot not in subtotal
                          and same_group(rows[index], row, name)]
                names = [compact(row.get(name, "")) for row in others]
                # 같은 비교 집단에서 시도 이름이 한 번씩 나온 평균 양만 검증한다.
                regional_mean = len(names) >= 2 and len(set(names)) == len(names) and all(_is_sido_name(text) for text in names)
                averaged = frozenset(column for column in measures
                                     if regional_mean and (_loose(column) in non_additive
                                         or _loose(column) not in known and _non_additive(str(column))))
                if _aggregates([rows[index]], others, additive_measures + list(averaged), averaged):
                    subtotal.add(index)
    if subtotal:
        excluded |= subtotal
        notes["subtotal_rows"] = len(subtotal)
    for name in dimensions if complete else ():
        found = set()
        for (index, dimension), spots in regional.items():
            if dimension != name or not spots:
                continue
            # 중간 단위가 다시 하위 행을 포함하면 전체 합만으로 부모를 확정하지 않는다.
            if any(regional.get((spot, name)) for spot in spots):
                continue
            # 접두 없는 부모가 여러 개면 어느 하위 집단인지 알 수 없다.
            peers = [spot for (spot, key), children in regional.items() if key == name and children == spots]
            if len({str(rows[spot].get(name, "")) for spot in peers}) > 1:
                continue
            children = [rows[spot] for spot in spots if same_group(rows[index], rows[spot], name)]
            if children and _aggregates([rows[index]], children, additive_measures):
                found.add(index)
        if found:
            parents = sorted({str(rows[index][name]).strip() for index in found})
            excluded |= found
            notes["parent_rows"] = {"field": str(name), "values": parents[:5], "rows": len(found)}
            break
    if candidates - excluded:
        notes["unverified_groups"] = {
            "rows": len(candidates - excluded),
            "note": "집계 후보의 관계가 미확인이라 합·평균·중앙값·최소·최대와 라벨을 보류했습니다."
                    + (" 받지 못한 범위가 있어 전체 집계 관계도 미확인입니다." if not complete else ""),
        }
    return excluded, notes


def summarize(
    value: Any, skip: frozenset[str] = frozenset(), min_count: int = 2, non_additive: frozenset[str] = frozenset(),
    preferred: frozenset[str] = frozenset(), measures: frozenset[str] = frozenset(),
    date_columns: frozenset[str] = frozenset(), total_fields: frozenset[str] = frozenset(),
    records: list[dict] | None = None, event_dates: frozenset[str] = frozenset(), complete: bool = True,
    unknown_additive: frozenset[str] = frozenset(),
    identifiers: frozenset[str] = frozenset(), group_dimensions: frozenset[str] = frozenset(),
    unit_fields: dict[str, str] | None = None,
    fixed_units: frozenset[str] = frozenset(),
    envelopes: frozenset[int] = frozenset(),
    regions: frozenset[str] = frozenset(),
    region_codes: frozenset[str] = frozenset(),
    additivity: dict[str, dict] | None = None,
    observation_dates: frozenset[str] = frozenset(),
    stock_fields: frozenset[str] = frozenset(),
    date_roles: dict[str, str] | None = None,
    validity: dict[str, dict] | None = None,
    clock_columns: frozenset[str] = frozenset(),
) -> dict:
    """전체 응답의 건수와 설명으로 역할을 확인한 수치 열의 통계.

    Search가 밝힌 날짜·식별자·지역·등급·코드별 값과 sweep 기간 열은 뺀다. 이름이 순번·코드·ID·좌표·층·차수로
    끝나는 열, 날짜·시각 꼴인 열, 앞자리 0이 있는 값이 하나라도 있는 미확정 열, 모든 값이 같은 열도 수치 통계에서 뺀다.
    소계·합계 행과 아래 단위 행이 함께 온 위 단위 행은 세지 않고, 결측 표시(-999)는 값에서 뺀다. 더해서 뜻이
    없는 양은 합 대신 평균을 낸다. 역할 미확인은 수치 건수만, 날짜 열은 처음·마지막 값을 낸다.
    """
    # ``records``는 이미 고른 자료 행이다. 필드만 남긴 상세 행에서 부속 목록을 행으로 다시 고르지 않게 한다.
    rows = records if records is not None else _records(value, envelopes)
    # 큰 정수 표기는 이름·명세 역할과 무관하게 수량 통계에서 뺀다.
    skip |= frozenset(name for row in rows for name, item in row.items() if _large_integer(str(item).strip()))
    meanings = {_loose(name): state for name, state in (additivity or {}).items()}
    unknown_additive |= frozenset(name for name, state in (additivity or {}).items() if state["value"] is None)
    summary: dict = {"rows": len(rows)}
    validity = validity or {}
    blocked: set[str] = set()
    diagnostics = {}
    for name, contract in validity.items():
        ratio = contract.get("ratio")
        if ratio:
            numerator, denominator = ratio["numerator"], ratio["denominator"]
            suspect = unknown = 0
            reasons: dict[str, int] = {}
            population_conflict = False
            for row in rows:
                values = []
                for column in (numerator, denominator):
                    raw = str(_field(row, column, "")).strip()
                    values.append(None if raw in validity.get(column, {}).get("missing_values", []) else _number({column: raw}, column))
                n, d = values
                if n is None or d is None:
                    unknown += 1
                    reason = "missing_or_non_numeric"
                elif d == 0 or ratio["subset"] and (d < 0 or n < 0 or n > d):
                    suspect += 1
                    reason = "zero_denominator" if d == 0 else "subset_contradiction"
                    population_conflict |= ratio["subset"] and (d < 0 or n > d)
                else:
                    continue
                reasons[reason] = reasons.get(reason, 0) + 1
            diagnostics[name] = {"rows": len(rows), "suspect_rows": suspect, "unknown_rows": unknown,
                                 "status": "unverified" if suspect or unknown else "consistent",
                                 "numerator": numerator, "denominator": denominator, "reasons": reasons,
                                 "evidence": ratio["evidence"], "scope": "selected_rows",
                                 "note": "원값은 보존합니다. 분모·분자 관계 검증이며 실제값 복원이나 전체 비율 계산이 아닙니다."}
            if suspect or unknown:
                blocked.add(_loose(name))
            if population_conflict:
                blocked.add(_loose(denominator))
        elif contract.get("validity_unverified"):
            diagnostics[name] = {"rows": len(rows), "status": "unverified",
                                 "zero_rows": sum(_number({name: _field(row, name, "")}, name) == 0 for row in rows),
                                 "note": contract["validity_unverified"], "scope": "selected_rows"}
        if contract.get("unit_conflict"):
            blocked.add(_loose(name))
            summary.setdefault("unit_conflicts", {})[name] = contract["unit_conflict"]
    if diagnostics:
        summary["observation_validity"] = diagnostics
    total = _envelope_total(value, total_fields, envelopes)
    if total in (None, "") and isinstance(value, list):
        total = len(rows)
    count = str(total).replace(",", "")
    if count.isdigit() and int(count) < len(rows):
        # 받은 행보다 적은 전체 건수(AirKorea totalCount 0에 5행)는 쓰지 않는다. 건수가 맞다고 말하지 않게 한다.
        summary["total_count_ignored"] = str(total)
        total = None
    if total not in (None, ""):
        summary["total_count"] = str(total)
    excluded, notes = _excluded_rows(rows, frozenset(_loose(name) for name in skip | date_columns),
                                     frozenset(_loose(name) for name in non_additive | unknown_additive), complete,
                                     frozenset(_loose(name) for name in identifiers),
                                     frozenset(_loose(name) for name in group_dimensions | date_columns),
                                     frozenset(_loose(name) for name in regions),
                                     frozenset(_loose(name) for name in region_codes),
                                     frozenset(_loose(name) for name in measures))
    unverified = notes.pop("unverified_groups", None)
    if unverified:
        summary["unverified_groups"] = unverified
    if notes:
        summary["excluded_rows"] = {**notes, "note": "소계·합계 행과 아래 단위 행이 함께 온 위 단위 행은 수치 통계에서"
                                    " 뺐습니다(두 번 세지 않게)."}
    measured = [row for index, row in enumerate(rows) if index not in excluded]
    # 기간 합 경고는 Search의 관측 역할이나 sweep이 결속한 요청 기간만 근거로 쓴다.
    period_names = {_loose(name) for name in observation_dates}
    period_names.update(_loose(name) for name, role in (date_roles or {}).items()
                        if role in {"observation_period", "observation_time", "request_period"})
    # 시점 값의 합은 더 조심한다. 역할 미확인 날짜가 여럿이어도 보류하고, 이력·사건 날짜만 뺀다.
    spanning = any(len({str(_field(row, name, "")) for row in measured}) > 1
                   for name in date_columns | observation_dates
                   if (date_roles or {}).get(name) not in {"history", "event"})
    stocks = {_loose(name) for name in stock_fields}
    # 한 행뿐인 결과도 그 값과 단위를 낸다(F3).
    min_count = min(min_count, max(len(measured), 1))
    stats: dict = {}
    dates: dict = {}
    constants: dict = {}
    partial_constants: dict = {}
    sentinels: dict = {}
    limits: dict = {}
    status_rows: dict = {}
    skip_names = {_loose(name) for name in skip}
    # Search가 수치라고 밝힌 열(피해금액(백만원) 1989)은 연도·시각 꼴이어도 양이다.
    measure_names = {_loose(name) for name in measures}
    date_names = {_loose(name) for name in date_columns}
    unit_columns = [name for name in dict.fromkeys(key for row in measured for key in row)
                    if _loose(name) not in measure_names and _UNIT_COLUMN.match(re.sub(r"[_\s]", "", str(name)))]
    mapped_units = {_loose(name): column for name, column in (unit_fields or {}).items()}
    labels = _label_fields(measured)
    labels = list(dict.fromkeys([*labels, *sorted(observation_dates)]))
    for name in dict.fromkeys(key for row in rows for key in row):
        if _loose(name) in skip_names and _loose(name) not in date_names:
            # Search가 식별자·지역·범주라고 한 열(법정동 코드 10자리)은 값이 날짜처럼 생겨도 날짜가 아니다.
            continue
        texts = [str(row.get(name, "")).strip() for row in rows]
        texts = [text for text in texts if text]
        if _loose(name) not in measure_names and texts and _TIME_NAME.search(str(name)) and all(_EPOCH_MS.match(text) for text in texts):
            # epoch 밀리초(1760000000000)는 양이 아니다. 첫 값을 한국 시각으로 풀어 보인다.
            moment = datetime.fromtimestamp(int(texts[0]) / 1000, _KST).strftime("%Y-%m-%d %H:%M")
            summary.setdefault("epoch_ms_fields", {})[name] = f"epoch 밀리초로 보입니다({texts[0]} = {moment} KST)"
            continue
        keys = [_moment(text) for text in texts]
        # Search가 수치라고 밝힌 열은 값 모양으로 날짜를 짐작하지 않는다(Search가 날짜라고 한 열은 그대로 날짜).
        if texts and all(keys) and (_loose(name) in date_names or _loose(name) not in measure_names and (
                _DATE_NAME.search(str(name)) or any(not text.isdigit() for text in texts))):
            # 날짜 열은 더하지 않고 처음·마지막 값을 낸다. 정렬되지 않은 응답에서도 최신 시점을 알 수 있다(F8).
            ordered = sorted(zip(keys, texts))
            if _loose(name) not in {_loose(column) for column in clock_columns}:
                dates[name] = {"min": ordered[0][1], "max": ordered[-1][1], "distinct": len(set(keys))}
            continue
        if _loose(name) in skip_names or _loose(name) not in measure_names and _not_measure(name):
            continue
        texts = [str(row.get(name, "")).strip() for row in measured]
        texts = [text for text in texts if text]
        contract = next((item for key, item in validity.items() if _loose(key) == _loose(name)), {})
        missing = contract.get("missing_values", [])
        missing_count = sum(text in missing for text in texts)
        if missing_count:
            summary.setdefault("missing_values", {})[name] = {"count": missing_count, "values": missing,
                                                               "scope": "selected_rows", "evidence": "search_semantic"}
            texts = [text for text in texts if text not in missing]
        # 측정값 자리의 상태 문구('측정자료확인중(가동중지)', '-')는 값이 없는 행이다. 열을 버리지 않는다.
        statuses = [text for text in texts if _STATUS_TEXT.match(text)]
        if statuses and len(statuses) < len(texts):
            status_rows.setdefault(name, {"count": len(statuses), "values": list(dict.fromkeys(statuses))[:3]})
            texts = [text for text in texts if not _STATUS_TEXT.match(text)]
        if _loose(name) not in measure_names and (
            any(_LEADING_ZERO.match(text) for text in texts) or texts and all(_date_or_time(text) for text in texts)
        ):
            continue
        numbers = [float(text.replace(",", "")) for text in texts if _NUMBER.match(text)]
        # 검출한계 미만·초과 표기('<1', '>1600')는 수가 아니지만 측정값이다. 그 행 수를 따로 알리고 열을 버리지 않는다.
        censored = [text for text in texts if _CENSORED.match(text)]
        if not texts or len(numbers) + len(censored) < 0.8 * len(texts) or len(numbers) + len(censored) < min_count:
            continue
        if censored:
            limits.setdefault(name, {"count": len(censored), "values": list(dict.fromkeys(censored))[:3]})
        if not numbers:
            continue
        flagged = [text for text in texts if _SENTINEL.match(text)]
        if flagged:
            plain = [float(text.replace(",", "")) for text in texts if _NUMBER.match(text) and not _SENTINEL.match(text)]
            if not plain or abs(float(flagged[0])) >= 10 * max(abs(number) for number in plain):
                sentinels[name] = {"value": flagged[0], "count": len(flagged)}
                numbers = plain
        if not numbers:
            continue
        if unverified or _loose(name) in blocked:
            stats[name] = {"count": len(numbers), "note": unverified["note"] if unverified else
                           "명세 관계의 모순·검증 불가 또는 단위 충돌로 분포 통계를 보류했습니다. 원행을 확인하세요."}
            continue
        # 명시 단위가 여럿이면 같은 단위의 행만 묶는다. 대응 열이 모호하거나 단위가 빠지면 통계를 내지 않는다.
        columns = ([mapped_units[_loose(name)]] if _loose(name) in mapped_units else []
                   if _loose(name) in {_loose(item) for item in fixed_units} else unit_columns)
        mixed = {column: list(dict.fromkeys(str(_field(row, column, "")).strip() for row in measured))
                 for column in columns}
        mixed = {column: values for column, values in mixed.items() if len([v for v in values if v]) > 1}
        if mixed:
            column, values = next(iter(mixed.items()))
            entry = {"count": len(numbers), "note": "단위가 섞여 전체 합·평균을 내지 않았습니다. 단위별 값을 보세요."}
            if len(columns) == 1 and "" not in values:
                groups = {}
                for unit in values:
                    group = [row for row in measured if str(_field(row, column, "")).strip() == unit]
                    overview = summarize(group, skip, 1, non_additive, preferred, measures, date_columns,
                                         records=group, event_dates=event_dates, complete=complete,
                                         unknown_additive=unknown_additive, identifiers=identifiers,
                                         group_dimensions=group_dimensions, unit_fields=unit_fields, fixed_units=fixed_units,
                                         regions=regions, region_codes=region_codes, additivity=additivity,
                                         observation_dates=observation_dates, stock_fields=stock_fields,
                                         date_roles=date_roles, validity=validity, clock_columns=clock_columns)
                    # 한 행·상수도 가짜 합계를 만들지 않고 원값과 건수로 알린다.
                    grouped = (overview.get("numeric_fields") or {}).get(name)
                    if grouped is None:
                        raw = [_number(row, name) for row in group]
                        raw = [value for value in raw if value is not None]
                        grouped = {"count": len(raw), "value": raw[0]} if raw and len(set(raw)) == 1 else {"count": len(raw)}
                    groups[unit] = grouped
                entry["by_unit"] = groups
            else:
                entry["note"] = "단위 열의 대응이 모호하거나 단위가 비어 합·평균을 내지 않았습니다. match로 한 단위만 남겨 확인하세요."
            stats[name] = entry
            summary["mixed_units"] = {"field": column, "values": [v for v in values if v][:5], "note": entry["note"]}
            continue
        if len(numbers) >= CONSTANT_MIN_ROWS and min(numbers) == max(numbers) and not spanning:
            # 모든 행이 같은 값(차수 1, 0.00)은 측정값 통계가 아니라 그 값 하나로 알린다. 빈 행이 섞이면 '모든 행'이 아니다.
            if len(numbers) == len(measured):
                constants[name] = numbers[0]
            else:
                # 실제 빈 칸과, 상태 문구·검출한계·결측 표시로 수에서 빠진 행을 따로 센다.
                blank = sum(1 for row in measured if row.get(name) is None or not str(row.get(name)).strip())
                partial_constants[name] = {"value": numbers[0], "rows": len(numbers), "empty_rows": blank}
                if len(measured) - len(numbers) - blank:
                    partial_constants[name]["non_numeric_rows"] = len(measured) - len(numbers) - blank
            continue
        meaning = meanings.get(_loose(name), {})
        if meaning.get("role_evidence") != "description" or meaning.get("measure_role") not in {"quantity", "measure"}:
            stats[name] = {"count": len(numbers), "note": "수치 역할이 미확인이라 통계를 내지 않았습니다. 뜻을 확인한 뒤 aggregates로 요청하세요."}
            continue
        entry: dict = {"count": len(numbers), "min": min(numbers), "max": max(numbers)}
        if labels and name not in labels:
            # 가장 큰·작은 값의 행 이름(측정소·지점, 동+단지). 행이 잘려도 어디인지 안다.
            valid_rows = [row for row in measured if str(row.get(name, "")).strip() not in missing]
            entry.update(_extreme_labels(valid_rows, name, labels))
            provenance = sorted(group_dimensions | identifiers | date_columns | frozenset(unit_fields.values() if unit_fields else ()))
            for kind, extreme in (("min", min(numbers)), ("max", max(numbers))):
                sources = [{key: _field(row, key, "") for key in provenance if _field(row, key, "") not in (None, "")}
                           for row in valid_rows if _number(row, name) == extreme]
                sources = [row for row in sources if row][:3]
                if sources:
                    entry[kind + "_rows"] = sources
        if _loose(name) in {_loose(item) for item in unknown_additive}:
            entry.update(median=round(statistics.median(numbers), 4), mean=round(statistics.fmean(numbers), 4),
                         additive=None, additivity_source=meanings.get(_loose(name), {}).get("source", "explicit"),
                         note="명세상 가산성이 불명이라 합을 내지 않았습니다(합산할 대상·기간 축 확인 필요).")
        elif meaning.get("measure_role") != "quantity" or meaning.get("value") is not True:
            entry.update(median=round(statistics.median(numbers), 4), mean=round(statistics.fmean(numbers), 4),
                         additive=False)
        else:
            entry.update(sum=round(sum(numbers), 4), median=round(statistics.median(numbers), 4))
        if spanning and _loose(name) in stocks:
            entry.pop("sum", None)
            entry["note"] = "시점 값은 기간을 더하지 않습니다. 극값과 발생 시점을 확인하세요."
        stats[name] = entry
    if len(measured) == 1:
        # 한 행뿐이면 통계가 행 값을 되풀이할 뿐이다. 값은 행에 있고 단위는 summary.units가 알린다(F3).
        stats = {}
    if stats:
        # 단위가 밝혀진 열(주요 측정값)을 먼저, 나머지는 이름순으로 30개까지 낸다.
        order = sorted(stats, key=lambda key: (key not in preferred, str(key)))
        summary["numeric_fields"] = {key: stats[key] for key in order[:MAX_NUMERIC_FIELDS]}
        if len(order) > MAX_NUMERIC_FIELDS:
            summary["omitted_numeric_fields"] = len(order) - MAX_NUMERIC_FIELDS
    if dates:
        summary["date_fields"] = dict(list(dates.items())[:MAX_DATE_FIELDS])
        summary["date_roles"] = {name: (date_roles or {}).get(name, "unknown") for name in dates}
        # 연·연월만 기간이다. 하루 안의 시각(fcstTime 0600~1800)은 더해도 기간이 겹치지 않는다.
        # 역할 미확인·이력·사건 날짜는 값의 범위만 남기고 기간 경고에 쓰지 않는다.
        spans = {name: entry for name, entry in dates.items() if entry["distinct"] > 1
                 and _loose(name) in period_names
                 and _period_key(entry["min"])
                 and _period_key(entry["max"])}
        if spans and any("sum" in entry for entry in stats.values()):
            # 여러 달·해의 행을 더하면 인구·대수 같은 시점 값(재고)은 기간 수만큼 부풀려진다(F1).
            name, entry = next(iter(spans.items()))
            summary["period_note"] = (f"행이 {name} 기준 {entry['distinct']}개 기간({entry['min']}~{entry['max']})에 걸쳐 있습니다."
                                      " sum은 그 기간을 모두 더한 값이라 인구·대수 같은 시점 값에는 쓰지 말고 기간별로 보세요.")
    if constants:
        summary["constant_fields"] = dict(list(constants.items())[:10])
    if partial_constants:
        # 값이 있는 행만 같은 값이다. 빈 행이 많으면 표 전체의 값으로 말하지 않는다.
        summary["partial_constant_fields"] = dict(list(partial_constants.items())[:10])
    if sentinels:
        summary["sentinel_values"] = sentinels
    if status_rows and (stats or partial_constants):
        kept = {name: entry for name, entry in status_rows.items() if name in stats or name in partial_constants}
        if kept:
            summary["status_values"] = {**kept, "note": "값 대신 상태 문구가 든 행은 수치 통계에서 뺐습니다(그 시각 측정값 없음)."}
    if limits:
        summary["detection_limit_values"] = {**limits, "note": "검출한계 표기('<1' 등) 행은 수치 통계(min·max·합)에 넣지"
                                                             " 않았습니다. 그 행은 한계값 미만·초과로 읽으세요."}
    return summary


def _summary_rows(records: list[dict], selection: RowSelection, operation: OperationInfo) -> list[dict]:
    """보일 열과 통계에 필요한 단위·비교 차원을 남긴다. 원행과 공개 rows는 바꾸지 않는다."""
    units = {_loose(name) for name in operation.unit_fields.values()}
    dimensions = {_loose(name) for name in operation.group_dimensions | operation.dates}
    dimensions |= {_loose(column) for contract in operation.validity.values() for column in (
        contract.get("ratio", {}).get("numerator"), contract.get("ratio", {}).get("denominator")) if column}
    selected = []
    for row in records:
        if not selection.accepts(row):
            continue
        projected = {}
        sources = set()
        for name, value in selection.project(row).items():
            # 같은 원 열을 고른 별칭은 첫 표시 이름만 남긴다.
            source = name if name in row else next((key for key in row if _loose(key) == _loose(name)), _loose(name))
            if source not in sources:
                projected[name] = value
                sources.add(source)
        for name, value in row.items():
            structural_label = ("numbered_code_axes" in operation.semantics.get("response_structure_hints", [])
                                and name.endswith("_OBJ_NM") and name[:-7] in row and name[:-7] + "_NM" in row)
            if name not in sources and (name == "_list" or structural_label or _loose(name) in units | dimensions or _UNIT_COLUMN.match(_loose(name))):
                projected[name] = value
        selected.append(projected)
    return selected


def _summarize_for(
    value: Any, operation: OperationInfo, min_count: int = 2, extra_skip: frozenset[str] = frozenset(),
    records: list[dict] | None = None, complete: bool = True, envelopes: frozenset[int] = frozenset(),
    collections: list[dict] | None = None,
) -> dict:
    """연산의 Search 의미(날짜·식별자 등 뺄 열, 더하지 않을 열, 단위가 밝혀진 주요 열)로 요약한다."""
    rows = records if records is not None else _records(value, envelopes)
    structural_axes = []
    if "numbered_code_axes" in operation.semantics.get("response_structure_hints", []):
        names = set().union(*(set(row) for row in rows)) if rows else set()
        for name in sorted(operation.classification_axes):
            if re.fullmatch(r"[A-Za-z]+[1-9][0-9]*", name) and {name, name + "_NM"} <= names:
                entry = {"code_field": name, "name_field": name + "_NM", "evidence": "response_structure",
                         "hierarchy": "unverified", "additivity": "unverified"}
                object_name = name + "_OBJ_NM"
                if object_name in names:
                    entry.update(axis_name_field=object_name, axis_names=list(dict.fromkeys(
                        str(row[object_name])[:200] for row in rows if row.get(object_name)))[:3])
                structural_axes.append(entry)
    summary = summarize(value, operation.non_measures | extra_skip, min_count, operation.non_additive,
                     frozenset(operation.units) | frozenset(operation.unit_fields), operation.measures, operation.dates,
                     operation.total_fields, records, operation.event_dates, complete, operation.unknown_additive,
                     operation.identifiers, operation.group_dimensions, operation.unit_fields, frozenset(operation.units),
                     envelopes, operation.regions, operation.region_codes, operation.additivity, operation.observation_dates,
                     operation.stock_fields, operation.date_roles, operation.validity, clock_columns=operation.clock_fields)
    axes = operation.period_dates | operation.measurement_axes
    if structural_axes:
        summary["response_axes"] = structural_axes
    varied = [name for name in operation.measurement_axes if len({str(_field(row, name, "")) for row in rows}) > 1]
    if varied:
        for key in ("constant_fields", "partial_constant_fields"):
            summary.pop(key, None)
        for name, entry in (summary.get("numeric_fields") or {}).items():
            for statistic in ("sum", "mean", "median", "min", "max", "min_at", "max_at", "min_rows", "max_rows", "label_field", "by_unit"):
                entry.pop(statistic, None)
            entry["note"] = "측정 지표 축이 달라 통합 통계를 보류했습니다. 같은 지표의 원행끼리 확인하세요."
    classes = sorted(operation.classification_axes)
    if classes and any(len({str(_field(row, name, "")) for row in rows}) > 1 for name in classes):
        # 분류·기간·지표·단위가 같은 행끼리만 비교한다. 빠진 조건도 별도 집단이다.
        dimensions = sorted(set(classes) | axes | set(operation.unit_fields.values()))
        groups = {}
        for row in rows:
            key = tuple(str(_field(row, name, "")) for name in dimensions)
            groups.setdefault(key, []).append(row)
        comparable = [(key, group) for key, group in groups.items() if len(group) > 1]
        for key in ("numeric_fields", "constant_fields", "partial_constant_fields"):
            for entry in (summary.get(key) or {}).values():
                if isinstance(entry, dict):
                    for statistic in ("sum", "mean", "median", "min", "max", "min_at", "max_at", "min_rows", "max_rows", "label_field", "by_unit", "value"):
                        entry.pop(statistic, None)
                    entry["note"] = ("명세의 분류축이 달라 통합 비교를 보류했습니다. "
                                     + ("comparison_groups를 보세요." if comparable else "집단마다 한 행이므로 원행을 확인하세요."))
            if key != "numeric_fields":
                summary.pop(key, None)
        summary["comparison_groups_total"] = len(groups)
        if comparable:
            summary["comparison_groups"] = []
            for key, group in comparable[:50]:
                overview = _summarize_for(group, operation, min_count, extra_skip,
                                          records=group, complete=complete, collections=collections)
                if overview.get("response_axes") == summary.get("response_axes"):
                    overview.pop("response_axes", None)
                summary["comparison_groups"].append({"conditions": dict(zip(dimensions, key)), "evidence": "search_semantic",
                                                      "relation": "unverified", **overview})
        if len(comparable) > 50:
            summary["comparison_groups_note"] = "분류 집단이 많아 앞 50집단만 표시했습니다. 조건을 좁혀 나머지 집단을 확인하세요."
    for name, entry in (summary.get("status_values") or {}).items():
        if not isinstance(entry, dict):
            continue
        paths = sorted({note["path"] for note in collections or [] if note["role"] == "unknown"
                        and any(row.get("_list") == note["path"].rsplit(".", 1)[-1]
                                and str(_field(row, name, "")).strip() in entry["values"] for row in rows)})
        if paths:
            entry.update(evidence="unverified", source_paths=paths)
            summary["status_values"]["note"] = "역할 미확인 병렬 목록의 문자열 값이 포함됐습니다. 측정 상태인지는 미확인이므로 원행을 확인하세요."
    notation = {}
    for name in operation.measures:
        values = [str(_field(row, name, "")).strip() for row in rows]
        scientific = [value for value in values if re.fullmatch(r"[+-]?\d+(?:\.\d+)?[eE][+-]?\d+", value)]
        if scientific:
            notation[name] = {"count": len(scientific), "values": list(dict.fromkeys(scientific))[:3],
                              "note": "지수 표기가 있습니다. 원자료 변환에 따른 정밀도 손실 여부는 미확인입니다. 원값을 확인하세요."}
    if notation:
        summary["numeric_notation_values"] = notation
    return summary


def _attach_units(summary: dict, operation: OperationInfo, rows: list[dict] | None = None) -> None:
    """수치 통계가 있는 필드에 명세가 밝힌 단위를 붙인다(예: dealAmount 만원).

    단위를 같은 행의 다른 열(soxUnit)이 담는 필드는 받은 행의 그 열 값을 쓴다. 행마다 다르면 그 열을 보라고 적는다.
    """
    numeric = {**(summary.get("numeric_fields") or {}), **(summary.get("constant_fields") or {})}
    for entry in summary.get("periods") or []:
        numeric = {**numeric, **(entry.get("numeric_fields") or {})}
    if rows and len(rows) == 1 and isinstance(rows[0], dict):
        # 한 행 결과는 수치 통계를 내지 않는다. 그 행의 열에 단위를 붙인다(F3).
        numeric = {**numeric, **{name: None for name in rows[0]}}

    def shown_name(name):
        return name if name in numeric else next((key for key in numeric if _loose(key) == _loose(name)), None)

    units = {}
    for name, unit in operation.units.items():
        shown = shown_name(name)
        if shown is not None:
            units.setdefault(shown, unit)
    for name, column in operation.unit_fields.items():
        shown = shown_name(name)
        if shown is None or shown in units:
            continue
        seen = {str(_field(row, column, "")).strip() for row in rows or [] if isinstance(row, dict)} - {""}
        # 행 값은 길이를 묶되, 단위 하나가 잘리지 않을 만큼 둔다.
        units[shown] = next(iter(seen))[:40] if len(seen) == 1 else f"{column} 열 참고"
    if units:
        summary["units"] = units
