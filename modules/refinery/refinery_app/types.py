"""컬럼 타입 판별과 변환.

표 전체 값을 한 번 훑어 타입을 정하고(ColumnTracker), 두 번째 훑기에서 그 타입으로 바꾼다
(convert). 비결측 값이 **모두** 한 타입 규칙을 만족할 때만 그 타입이고, 하나라도 어긋나면 text다.
앞자리 0이 있는 코드(`0101`)·하이픈이 든 전화번호·`+82`는 숫자·날짜 규칙에 맞지 않아 text로 남는다.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, time
from typing import Any

MISSING_TEXT = frozenset({"", "-"})
DATE_NAME_HINTS = ("일자", "날짜", "일시", "date")
INT64_MIN, INT64_MAX = -(2**63), 2**63 - 1

_INT = re.compile(r"^-?(?:0|[1-9]\d*)$")
_INT_COMMA = re.compile(r"^-?[1-9]\d{0,2}(?:,\d{3})+$")
_FLOAT = re.compile(r"^-?(?:0|[1-9]\d*)\.\d+$")
_FLOAT_COMMA = re.compile(r"^-?[1-9]\d{0,2}(?:,\d{3})+\.\d+$")
_DATE = re.compile(r"^(\d{4})[-./](\d{1,2})[-./](\d{1,2})$")
_TIMESTAMP = re.compile(r"^(\d{4})[-./](\d{1,2})[-./](\d{1,2}) (\d{1,2}):(\d{2})(?::(\d{2}))?$")
_DATE8 = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
# 판별 우선순위. date8은 이름이 날짜처럼 생긴 컬럼의 8자리 숫자이며 결과는 date다.
_PRIORITY = ("date8", "integer", "float", "date", "timestamp")


def is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip() in MISSING_TEXT)


def _date(year: str, month: str, day: str) -> date | None:
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def parse_text_date(text: str) -> date | None:
    match = _DATE.match(text)
    return _date(*match.groups()) if match else None


def parse_date8(text: str) -> date | None:
    match = _DATE8.match(text)
    return _date(*match.groups()) if match else None


def parse_text_timestamp(text: str) -> datetime | None:
    match = _TIMESTAMP.match(text)
    if not match:
        return None
    year, month, day, hour, minute, second = match.groups()
    try:
        return datetime(int(year), int(month), int(day), int(hour), int(minute), int(second or 0))
    except ValueError:
        return None


def _as_int(text: str) -> int | None:
    if not (_INT.match(text) or _INT_COMMA.match(text)):
        return None
    number = int(text.replace(",", ""))
    return number if INT64_MIN <= number <= INT64_MAX else None


def _as_float(text: str) -> float | None:
    if _as_int(text) is not None or _FLOAT.match(text) or _FLOAT_COMMA.match(text):
        return float(text.replace(",", ""))
    return None


def _fits(value: Any) -> set[str]:
    """값 하나가 만족하는 타입 규칙들."""
    if isinstance(value, bool):
        return set()
    if isinstance(value, int):
        return {"integer", "float"} if INT64_MIN <= value <= INT64_MAX else set()
    if isinstance(value, float):
        if not math.isfinite(value):
            return set()
        return {"integer", "float"} if value.is_integer() and INT64_MIN <= value <= INT64_MAX else {"float"}
    if isinstance(value, datetime):
        return {"timestamp", "date"} if value.time() == time(0) else {"timestamp"}
    if isinstance(value, date):
        return {"date"}
    text = str(value).strip()
    fits: set[str] = set()
    if _as_int(text) is not None:
        fits |= {"integer", "float"}
    elif _as_float(text) is not None:
        fits.add("float")
    if parse_text_date(text):
        fits.add("date")
    if parse_text_timestamp(text):
        fits.add("timestamp")
    if parse_date8(text):
        fits.add("date8")
    return fits


class ColumnTracker:
    """한 컬럼의 값을 훑으며 아직 가능한 타입만 남긴다."""

    def __init__(self, name: str):
        self.name = name
        hinted = any(hint in name.lower() for hint in DATE_NAME_HINTS)
        self.candidates = {"integer", "float", "date", "timestamp"} | ({"date8"} if hinted else set())
        self.seen = 0

    def add(self, value: Any) -> None:
        if is_missing(value):
            return
        self.seen += 1
        if self.candidates:
            self.candidates &= _fits(value)

    def result(self) -> str:
        if self.seen:
            for name in _PRIORITY:
                if name in self.candidates:
                    return "date" if name == "date8" else name
        return "text"


def _text_of(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    return str(value).strip()


def convert(value: Any, column_type: str) -> str | None:
    """정규화 CSV 한 칸. 결측은 None. 타입은 ColumnTracker가 이미 전부 만족한다고 확인했다."""
    if is_missing(value):
        return None
    if column_type == "integer":
        number = int(value) if isinstance(value, (int, float)) else _as_int(str(value).strip())
        return str(number)
    if column_type == "float":
        number = float(value) if isinstance(value, (int, float)) else _as_float(str(value).strip())
        return repr(number)
    if column_type == "date":
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        text = str(value).strip()
        return (parse_text_date(text) or parse_date8(text)).isoformat()
    if column_type == "timestamp":
        if isinstance(value, datetime):
            return value.isoformat(sep=" ", timespec="seconds")
        return parse_text_timestamp(str(value).strip()).isoformat(sep=" ", timespec="seconds")
    return _text_of(value)
