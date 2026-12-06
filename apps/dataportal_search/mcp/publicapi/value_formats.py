"""숫자·날짜 비교와 기간 인자의 형식·달력 검사."""

from __future__ import annotations

import calendar
import re
from datetime import date
from typing import Any

from .models import PublicApiError


# 비교 피연산자: 수, 또는 구분자가 있는 날짜(2026-10-16·2026-10·2026/10/16·2026.10.16)와 그 뒤 시각
# (2026-10-24 12:00·2026-10-24T12:00:30). 시각까지 견줘야 '정오 이후'가 날짜만 같은 행과 섞이지 않는다.
_DATE_PART = r"\d{4}-\d{1,2}(?:-\d{1,2})?|\d{4}/\d{1,2}(?:/\d{1,2})?|\d{4}\.\d{1,2}\.\d{1,2}"
_TIME_PART = r"[ T]\d{1,2}:\d{2}(?::\d{2})?"
_DATE_OPERAND = rf"(?:{_DATE_PART})(?:{_TIME_PART})?"
_OPERAND = rf"(?:{_DATE_OPERAND}|\d{{12}}(?:\d{{2}})?|-?[0-9][0-9,]*(?:\.[0-9]+)?)"
_COMPARISON = re.compile(rf"^(>=|<=|>|<)\s*({_OPERAND})$")
_RANGE = re.compile(rf"^({_OPERAND})\s*\.\.\s*({_OPERAND})$")
# 셀의 날짜와 뒤에 붙은 시각(2026-10-16 09:00). 점은 세 마디일 때만 날짜다(1234.5는 수).
_SEPARATED_DATE = re.compile(rf"^({_DATE_PART})(?:({_TIME_PART}))?(?=$|[ T.+Z])")
_PLAIN_DATE = re.compile(r"^\d{4}(?:0[1-9]|1[0-2])(?:(?:0[1-9]|[12][0-9]|3[01])(?:[01][0-9]|2[0-4])[0-5][0-9](?:[0-5][0-9])?"
                         r"|0[1-9]|[12][0-9]|3[01])?$")


def _number_or_none(text: str) -> float | None:
    return float(text.replace(",", "")) if _NUMBER.match(text) else None


def _date_key(text: str) -> str | None:
    """날짜를 YYYYMM·YYYYMMDD 숫자열로, 시각이 붙으면 YYYYMMDDHHMM(SS)까지. 날짜가 아니면 None이다."""
    found = _SEPARATED_DATE.match(text)
    if found:
        year, month, *day = re.split(r"[-./]", found.group(1))
        if not 1 <= int(month) <= 12 or (day and not 1 <= int(day[0]) <= 31):
            return None
        key = f"{year}{int(month):02d}" + (f"{int(day[0]):02d}" if day else "")
        if found.group(2) and day:
            hour, minute, *second = found.group(2).strip(" T").split(":")
            if int(hour) > 24 or int(minute) > 59 or (second and int(second[0]) > 59):
                return None
            key += f"{int(hour):02d}{int(minute):02d}" + (f"{int(second[0]):02d}" if second else "")
        return key
    return text if _PLAIN_DATE.match(text) else None


def _operands(value: str, operand: str) -> tuple[Any, Any] | None:
    """견줄 두 값. 한쪽이 구분자 있는 날짜이거나 둘이 자릿수가 다른 날짜(202610·20261016)면 날짜로, 아니면 수로 견준다.

    날짜는 덜 자세한 쪽 자릿수까지만 본다(``>=2026-10``은 2026-10-01도 맞는다). 날짜 셀을 수로 읽지 못해
    ``>=2026-10-16``이 조용히 0건이 되던 것을 막는다.
    """
    left, right = _date_key(value), _date_key(operand)
    dated = _SEPARATED_DATE.match(value) or _SEPARATED_DATE.match(operand) or (
        left and right and len(left) != len(right))
    if dated:
        if left is None or right is None:
            return None
        size = min(len(left), len(right))
        return left[:size], right[:size]
    left, right = _number_or_none(value), _number_or_none(operand)
    return None if left is None or right is None else (left, right)


def _compare(value: str, operator: str, operand: str) -> bool:
    pair = _operands(value, operand)
    if pair is None:
        return False
    left, right = pair
    return {">": left > right, ">=": left >= right, "<": left < right, "<=": left <= right}[operator]


def _alternative_matches(value: str, alternative: str, *, date_exact: bool = False) -> bool:
    comparison = _COMPARISON.match(alternative)
    bounds = _RANGE.match(alternative)
    if bounds:
        low, high = bounds.groups()
        if _compare(low, ">", high):
            low, high = high, low
        return _compare(value, ">=", low) and _compare(value, "<=", high)
    if comparison:
        return _compare(value, comparison.group(1), comparison.group(2))
    if "*" in alternative:
        # ``*``는 어디에 있든 0자 이상의 아무 글자다(``*광주*남구*``).
        return re.fullmatch(".*".join(map(re.escape, alternative.split("*"))), value, re.DOTALL) is not None
    if date_exact and alternative:
        # 날짜만 지정하면 그날의 시각도 맞는다. 식별자·일반 수의 exact는 문자열 그대로다.
        left, right = _date_key(value), _date_key(alternative)
        if left and right:
            size = min(len(left), len(right))
            return (not calendar_problem(value, compact=True) and not calendar_problem(alternative, compact=True)
                    and left[:size] == right[:size])
    return value == alternative


_NUMBER = re.compile(r"^-?[0-9][0-9,]*(\.[0-9]+)?([eE][-+]?[0-9]+)?$")
# 한 번의 sweep이 부르는 기간 수 상한. 3년치 월 자료다.
MAX_SWEEP_PERIODS = 36
_MONTH = re.compile(r"^(\d{4})(0[1-9]|1[0-2])$")
_YEAR = re.compile(r"^\d{4}$")


def sweep_periods(start: str, end: str) -> list[str]:
    """YYYYMM~YYYYMM 또는 YYYY~YYYY 범위를 기간 목록으로 편다."""
    start, end = str(start).strip(), str(end).strip()
    if _MONTH.match(start) and _MONTH.match(end):
        first = int(start[:4]) * 12 + int(start[4:]) - 1
        last = int(end[:4]) * 12 + int(end[4:]) - 1
        periods = [f"{index // 12:04d}{index % 12 + 1:02d}" for index in range(first, last + 1)]
    elif _YEAR.match(start) and _YEAR.match(end):
        periods = [str(year) for year in range(int(start), int(end) + 1)]
    else:
        raise PublicApiError("기간은 YYYYMM~YYYYMM 또는 YYYY~YYYY 형식으로 주세요(예: 202401~202609).")
    if not periods:
        raise PublicApiError("기간의 시작이 끝보다 늦습니다.")
    if len(periods) > MAX_SWEEP_PERIODS:
        raise PublicApiError(f"한 번에 {MAX_SWEEP_PERIODS}개 기간까지 부릅니다. 범위를 나눠 부르세요.")
    return periods


_PATTERNS = {"Y": "YYYY", "YM": "YYYYMM", "YMD": "YYYYMMDD", "YMDH": "YYYYMMDDHH", "YMDHM": "YYYYMMDDHHMM",
             "YMDHMS": "YYYYMMDDHHMMSS"}


def _period_shape(row: dict | None, granularity: str = "") -> tuple[str, str, str] | None:
    """기간 인자의 (단위, 형식, 쪽: single·start·end). 모르면 None이다.

    Search 의미를 먼저 보고, 없으면 예 값·기본값의 모양(2026·202610·2026-10-16), 그다음 Search 연산 요약의 단위를 쓴다.
    """
    row = row or {}
    semantic = row.get("semantic") or {}
    if semantic.get("kind") == "period" and semantic.get("granularity"):
        found = semantic["granularity"]
        return found, semantic.get("format") or _PATTERNS.get(found, found), semantic.get("side") or "single"
    sample = str(row.get("example") or row.get("default") or "").strip()
    digits = re.sub(r"[-./]", "", sample)
    if digits.isdigit() and (_PLAIN_DATE.match(digits) or (len(digits) == 4 and 1900 <= int(digits) <= 2100)):
        found = {4: "Y", 6: "YM", 8: "YMD"}[len(digits)]
        separator = next((ch for ch in sample if ch in "-./"), "")
        return found, separator.join(("YYYY", "MM", "DD")[: len(found)]), "single"
    return (granularity, _PATTERNS.get(granularity, granularity), "single") if granularity else None


def _period_value(period: str, granularity: str, form: str, side: str) -> str:
    """기간(YYYYMM·YYYY)을 인자의 단위·형식으로 쓴 값. 끝 쪽 인자는 그 기간의 마지막 달·날이다."""
    year, month = period[:4], period[4:]
    if granularity == "Y":
        return year
    month = month or ("12" if side == "end" else "01")
    separator = next((ch for ch in form if ch in "-./"), "")
    if granularity == "YM":
        return f"{year}{separator}{month}"
    day = f"{calendar.monthrange(int(year), int(month))[1]:02d}" if side == "end" else "01"
    return separator.join((year, month, day))


_DIGIT_MOMENT = re.compile(r"^(\d{4})(\d{2})(?:(\d{2})(?:(\d{2})(\d{2})(\d{2})?)?)?$")
_SEPARATED_MOMENT_TEXT = re.compile(
    r"^(\d{4})[-./](\d{1,2})(?:[-./](\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?)?$")


def calendar_problem(text: str, compact: bool = False) -> str:
    """연월(일·시분초) 꼴인데 달력에 없는 값(2026-02-29·2026-13)이면 그 이유. 날짜 꼴이 아니면 빈 문자열이다.

    ``compact``면 구분자 없는 숫자(202613·20260229)도 날짜로 본다. 형식이 기간이라고 밝혀진 인자에만 쓴다.
    거르기 값의 8자리 숫자(10000000)는 수일 수 있어 구분자가 있을 때만 날짜로 본다.
    """
    found = _SEPARATED_MOMENT_TEXT.match(text) or (compact and _DIGIT_MOMENT.match(text))
    if not found:
        return ""
    year, month, day, hour, minute, second = (int(part) if part else None for part in found.groups())
    try:
        date(year, month, day or 1)
    except ValueError:
        return f"{text}은(는) 달력에 없는 날짜입니다"
    if hour is not None and (hour > 24 or minute > 59 or (second or 0) > 59 or (hour == 24 and (minute or second))):
        return f"{text}은(는) 없는 시각입니다"
    return ""
