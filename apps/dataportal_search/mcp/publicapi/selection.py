"""응답 행의 match·fields 조건과 실제 열 이름 탐색."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import Any

from .models import PublicApiError
from .spec import OperationInfo
from .value_formats import calendar_problem, _COMPARISON, _RANGE, _alternative_matches


MAX_MATCH_FIELDS = 10
MAX_SELECT_FIELDS = 30


@dataclass(frozen=True)
class RowSelection:
    """응답 행을 자르기 전에 거르고 열을 줄이는 조건.

    큰 응답(한 시군구의 한 달 거래 수백 건)은 미리보기에 앞쪽 몇 건만 남는다. 원하는 행이 잘린 쪽에
    있으면 모델은 "없다"고 답하게 되므로, 거르기는 전체 응답에서 먼저 한다.
    ``match``는 필드 이름 -> 조건이다. 조건은 ``|``로 나눈 대안 중 하나와 같으면 맞고, 끝이 ``*``인
    대안은 앞부분이 같으면 맞는다(예: ``"123|123-*"``는 본번 123의 모든 부번). ``*``는 어디에 있든 0자 이상의
    아무 글자다(예: ``"*새우*"``는 ``냉동흰다리새우살``, ``"*광주*남구*"``).
    빈 값(``""``)은 빈 칸과 맞는다. ``>0``·``<=40``처럼 비교 기호로 시작하거나 ``1..60``처럼 두 값을 ``..``로 이은 대안은 수로 비교한다.
    피연산자나 셀이 날짜(``2026-10-16``·``2026-10``·``20261016``)면 날짜로 비교한다(``>=2026-10-16``).
    쉼표를 뗀 값이 수가 아닌 행은 맞지 않는다. 전세(월세 0)를 빼고 월세만 세는 일이 미리보기로는 안 된다.
    """

    match: tuple[tuple[str, tuple[str, ...]], ...] = ()
    fields: tuple[str, ...] = ()
    date_fields: frozenset[str] = frozenset()
    resolved_fields: tuple[tuple[str, str], ...] = ()
    # 거르기·열 줄이기 전 전체 응답에서 첫 출현 순서를 셀 열 이름. 조건이 아니라 관찰이라 bool·describe에 들지 않는다.
    watch: str = ""

    @classmethod
    def build(cls, match: dict[str, str] | None, fields: list[str] | None) -> "RowSelection":
        match = match or {}
        fields = list(fields or [])
        if len(match) > MAX_MATCH_FIELDS or len(fields) > MAX_SELECT_FIELDS:
            raise PublicApiError(
                f"거르기 조건은 {MAX_MATCH_FIELDS}개, 남길 열은 {MAX_SELECT_FIELDS}개까지입니다."
            )
        rules = []
        for name, pattern in match.items():
            name, pattern = str(name), str(pattern).strip()
            if not name.strip() or len(name) > 64 or len(pattern) > 200:
                raise PublicApiError("거르기 조건은 필드 이름이 있어야 하고 이름·값이 각각 64자·200자 이내입니다.")
            # 빈 값은 빈 칸(또는 없는 칸)과 맞는다. 해제되지 않은 거래(cdealType "")만 남길 때 쓴다.
            # 'A|'·'|A'처럼 빈 대안이 끼어 있으면 빈 칸도 맞는다는 뜻이다. 빈 대안을 버리지 않는다.
            alternatives = tuple(dict.fromkeys(part.strip() for part in pattern.split("|"))) or ("",)
            for alternative in alternatives:
                # 비교 기호로 시작했는데 값을 수·날짜·시각으로 못 읽으면 글자 그대로 견주어 조용히 0건이 된다. 보내기 전에 알린다.
                if alternative[:1] in "<>" and alternative and not _COMPARISON.match(alternative):
                    raise PublicApiError(
                        f"거르기 조건 {name}의 '{alternative}'를 수·날짜·시각 비교로 읽지 못했습니다. "
                        "예: >=40, <=2026-10-24, >=2026-10-24 12:00, 1..60"
                    )
                operands = ((comparison := _COMPARISON.match(alternative)) and [comparison.group(2)]) or (
                    (bounds := _RANGE.match(alternative)) and list(bounds.groups())) or []
                for operand in operands:
                    if problem := calendar_problem(operand.strip()):
                        raise PublicApiError(f"거르기 조건 {name}의 {problem}. 날짜·시각을 고쳐 다시 주세요.")
            rules.append((name, alternatives))
        names = tuple(dict.fromkeys(str(name) for name in fields if str(name).strip()))
        if any(len(name) > 64 for name in names):
            raise PublicApiError("남길 열 이름은 64자 이내입니다.")
        return cls(tuple(rules), names)

    def __bool__(self) -> bool:
        return bool(self.match or self.fields)

    def value(self, row: dict, name: str, default: Any = None) -> Any:
        source = dict(self.resolved_fields).get(name)
        return row.get(source, default) if source is not None else _field(row, name, default)

    def accepts(self, row: dict) -> bool:
        for name, alternatives in self.match:
            found = self.value(row, name)
            value = str(found if found is not None else "").strip()
            dated = _loose(name) in {_loose(column) for column in self.date_fields}
            if not any(_alternative_matches(value, alt, date_exact=dated) for alt in alternatives):
                return False
        return True

    def project(self, row: dict) -> dict:
        if not self.fields:
            return row
        return {name: self.value(row, name, "") for name in self.fields}

    def unknown_fields(self, rows: list[dict]) -> list[str]:
        """어느 행에도 없는 match·fields 이름. 명세(RDNMADR)와 응답(rdnmadr) 표기가 다르면 조용히 0건이 된다."""
        return self.unknown_match(rows) + [name for name in self.unknown_projection(rows) if name not in self.unknown_match(rows)]

    def unknown_match(self, rows: list[dict]) -> list[str]:
        """어느 행에도 없는 match 이름. 이 이름이 있으면 거르기 결과 0건을 믿을 수 없다."""
        if not rows:
            return []
        seen = {_loose(key) for row in rows for key in row}
        return [name for name in dict.fromkeys(name for name, _ in self.match) if _loose(name) not in seen]

    def unknown_projection(self, rows: list[dict]) -> list[str]:
        """어느 행에도 없는 fields 이름. 그 열이 빈 칸으로 나올 뿐 거르기 결과는 그대로다."""
        if not rows:
            return []
        seen = {_loose(key) for row in rows for key in row}
        return [name for name in dict.fromkeys(self.fields) if _loose(name) not in seen]

    def observed(self, rows: list[dict]) -> dict[str, list[str]]:
        """match 열마다 본 값(서로 다른 값 최대 5개). 0건일 때 표기가 다른지 자료가 없는지 가르게 한다."""
        found: dict[str, list[str]] = {}
        for name, _ in self.match:
            values = found.setdefault(name, [])
            for row in rows:
                if len(values) >= 5:
                    break
                value = self.value(row, name)
                text = str(value).strip()[:40] if value not in (None, "") else ""
                if text and text not in values:
                    values.append(text)
        return {name: values for name, values in found.items() if values}

    def watched(self, rows: list[dict]) -> list[str] | None:
        """watch 열의 서로 다른 값을 첫 출현 순서로(최대 64개). 열이 없는 행이 있으면 믿을 수 없어 None."""
        if not self.watch:
            return None
        found: list[str] = []
        for row in rows:
            if not isinstance(row, dict) or self.watch not in row:
                return None
            value = str(row[self.watch]).strip()
            if value and value not in found and len(found) < 64:
                found.append(value)
        return found

    def describe(self) -> dict:
        found: dict = {}
        if self.match:
            found["match"] = {name: "|".join(alternatives) for name, alternatives in self.match}
        if self.fields:
            found["fields"] = list(self.fields)
        return found


def _loose(name: Any) -> str:
    """대소문자와 밑줄·공백을 무시한 이름. 표준데이터 명세(SGG_NM·RDNMADR)와 응답(sggNm·rdnmadr)을 잇는다."""
    return re.sub(r"[^0-9a-z가-힣]", "", str(name).lower())


def _merge_observed(found: dict[str, list[str]], more: dict[str, list[str]]) -> dict[str, list[str]]:
    merged = {name: list(values) for name, values in found.items()}
    for name, values in more.items():
        merged[name] = list(dict.fromkeys(merged.get(name, []) + list(values)))[:5]
    return merged


def _row_key(row: Any) -> str:
    return json.dumps(row, ensure_ascii=False, sort_keys=True, default=str)


def _field_names(rows: list[dict]) -> list[str]:
    """응답 행의 실제 필드 이름(최대 30개). 없는 이름으로 거른 호출에 고칠 이름을 보인다."""
    return list(dict.fromkeys(str(key) for row in rows for key in row))[:30]


def _resolve_field(keys, name: str) -> str | None:
    """정확한 이름을 우선하고 공백·기존 별칭은 유일할 때만 잇는다."""
    if name in keys:
        return name
    candidates = [key for key in keys if " ".join(str(key).split()) == " ".join(name.split())]
    if not candidates:
        candidates = [key for key in keys if _loose(key) == _loose(name)]
    if len(candidates) > 1:
        raise PublicApiError(f"열 이름 {name!r}이 모호합니다. 응답의 정확한 이름을 지정하세요: {candidates[:5]}")
    return candidates[0] if candidates else None


def _field(row: dict, name: str, default: Any = None) -> Any:
    source = _resolve_field(row, name)
    return row.get(source, default) if source is not None else default


# rows가 보여 준 펼친 열 이름('baslawList[0].servSeDetailNm'·'details.detail'). 'PM2.5'처럼 점 뒤가 숫자면 아니다.
_FLATTENED_FIELD = re.compile(r"^([^\[.]+)(?:\[\d+\])?\.(?!\d).+$")


def _parent_aliases(selection: "RowSelection", records: list[dict]) -> tuple["RowSelection", dict[str, str]]:
    """fields의 펼친 열 이름을 그 최상위 필드로 바꾼다. 응답에 그 이름 그대로인 열이 있으면 그 열이 먼저다."""
    if not selection or not records:
        return selection, {}
    keys = {str(key) for row in records for key in row}
    parents: dict[str, str] = {}
    for name in selection.fields:
        found = _FLATTENED_FIELD.match(name)
        if name not in keys and found and found.group(1) in keys:
            parents[name] = found.group(1)
    fields = tuple(dict.fromkeys(parents.get(name, name) for name in selection.fields))
    names = dict.fromkeys([name for name, _ in selection.match] + list(fields))
    resolved = tuple((name, source) for name in names if (source := _resolve_field(keys, name)) is not None)
    return replace(selection, fields=fields, resolved_fields=resolved), parents


def _check_date_match(operation: OperationInfo, selection: "RowSelection") -> None:
    """Search가 날짜라고 한 출력 열의 각 대안을 구분자 없는 숫자까지 달력으로 검사한다.
    수치·불명 열의 8자리 숫자는 수로 비교하므로 보지 않는다."""
    dates = {_loose(name) for name in operation.dates}
    for name, alternatives in selection.match:
        if _loose(name) not in dates:
            continue
        for alternative in alternatives:
            found = _COMPARISON.match(alternative) or _RANGE.match(alternative)
            operands = ([found.group(2)] if found and found.re is _COMPARISON else list(found.groups()) if found else
                        [alternative] if "*" not in alternative else [])
            for operand in operands:
                if problem := calendar_problem(operand.strip(), compact=True):
                    raise PublicApiError(f"거르기 조건 {name}의 {problem}. 날짜·시각을 고쳐 다시 주세요.")


def _nested_paths(records: list[dict], names: list[str], limit: int = 3) -> dict[str, list[str]]:
    """응답 행 안의 중첩 값에서 ``names``와 끝 이름이 같은 경로(lawList[0].fullName). 행 50개·깊이 4까지만 본다."""
    wanted = {_loose(name): name for name in names}
    found: dict[str, list[str]] = {}

    def walk(value: Any, path: str, depth: int) -> None:
        if depth > 4:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                here = f"{path}.{key}" if path else str(key)
                original = wanted.get(_loose(key))
                if original and path and here not in found.get(original, []) and len(found.get(original, [])) < limit:
                    found.setdefault(original, []).append(here)
                walk(child, here, depth + 1)
        elif isinstance(value, list):
            for child in value[:3]:
                walk(child, f"{path}[0]", depth + 1)

    for row in records[:50]:
        walk(row, "", 0)
    return found
