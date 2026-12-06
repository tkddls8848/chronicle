"""통계표 카드의 자료 조회 틀(data_access)을 수록기간 보강으로 채운다.

보강(`period`: 주기 표기·시작·끝)이 있는 카드는 조회에 필요한 기간·주기 인자를 이미 안다. 그 인자를
미충족 목록에서 빼고 `period_params`(주기 코드·시작·끝 시점)로 싣는다. 보강이 없는 카드는 건드리지 않는다.
질의 기간이 수록기간 밖(ends_before·starts_after)이면 요청 시점이 아니라 수록 끝(또는 시작) 시점으로 채우고
`period_basis`로 그 사실을 밝힌다. 호출 틀은 값 대신 시점을 고르는 도움이며 값이 질의 시점의 대체라는 뜻이 아니다.
"""
import re
from datetime import date

from .enrichment_results import _point

# 주기 표기 -> 조회 주기 코드와 시점 표기 단위. 수록주기라는 한 차원 전체의 표기를 덮는다.
# verified=True는 실제 호출(2026-12-06, 통계자료 연산)에서 해당 코드로 자료가 돌아온 것만이다.
# 나머지는 확인 전이라 채우지 않는다(틀린 코드는 NODATA를 늘린다).
# 출처: 수록기간 보강 결과의 주기 값 분포(년·2~5·10년·월·분기·반기·부정기·일)와 통계자료 연산 호출 확인.
CYCLE_CODES = {
    "년": ("Y", "year", True),
    "월": ("M", "month", True),
    "다년": ("F", "year", True),     # 2년·3년·4년·5년·10년처럼 숫자가 앞에 붙은 년 주기 전부
    "분기": ("Q", "quarter", False),
    "반기": ("H", "half", False),
    "일": ("D", "day", False),
    "부정기": ("IR", "irregular", False),
}
_MULTI_YEAR = re.compile(r"[2-9]\d?\s*년")
FILLED = ("prdSe", "newEstPrdCnt", "startPrdDe", "endPrdDe")
OUT_OF_PERIOD = ("ends_before", "starts_after")


def cycle_of(label):
    label = str(label or "").strip()
    return "다년" if _MULTI_YEAR.fullmatch(label) else label


def _stamp(day, unit):
    return f"{day.year}" if unit == "year" else f"{day.year}{day.month:02d}"


def fill(access, periods, fit, requested):
    """채운 data_access 사본. 채울 수 없으면 access 그대로. 표 주기가 요청 단위보다 굵으면(coarser_cycle) 채우지 않는다."""
    missing = access.get("missing_params", [])
    if not periods or "prdSe" not in missing or fit == "coarser_cycle":
        return access
    rows = []
    for row in periods:
        entry = CYCLE_CODES.get(cycle_of(row.get("cycle")))
        first, last = _point(row.get("start", "")), _point(row.get("end", ""))
        if entry and entry[2] and entry[1] in ("year", "month") and first and last:
            rows.append((entry, first[0], last[1]))
    if not rows:
        return access
    want = None
    if requested and fit not in OUT_OF_PERIOD:
        want = date.fromisoformat(requested["start"]), date.fromisoformat(requested["end"])
        if fit == "partial":
            overlapping = [r for r in rows if r[1] <= want[1] and want[0] <= r[2]]
            if not overlapping:
                return access
            rows = overlapping
        else:
            covering = [r for r in rows if r[1] <= want[0] and want[1] <= r[2]]
            rows = covering or rows
    (code, unit, _), first, last = max(rows, key=lambda r: r[2])
    if want and fit == "partial":
        # 일부만 덮는 표: 요청 중 표가 가진 부분만 부른다.
        start, end, basis = max(want[0], first), min(want[1], last), "partial_covered"
    elif want and fit not in OUT_OF_PERIOD:
        start, end, basis = want[0], want[1], "requested"
    elif fit == "starts_after":
        start = end = first
        basis = "nearest_covered_not_requested"
    else:
        start = end = last
        basis = "nearest_covered_not_requested" if fit == "ends_before" else "latest_covered"
    result = dict(access)
    result["missing_params"] = [name for name in missing if name not in FILLED]
    result["period_params"] = {"prdSe": code, "startPrdDe": _stamp(start, unit), "endPrdDe": _stamp(end, unit)}
    result["period_basis"] = basis
    return result
