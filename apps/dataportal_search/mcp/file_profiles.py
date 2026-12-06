"""검색 상세의 파일 프로파일을 모델용 표와 샘플로 좁힌다."""

import math
from typing import Any

MAX_FILES = 3
MAX_COLUMNS = 20
MAX_ROWS = 5
CELL_LIMIT = 80


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _scalar(value: Any) -> Any:
    if isinstance(value, str):
        return value[:CELL_LIMIT] + ("…" if len(value) > CELL_LIMIT else "")
    if type(value) in (int, bool) or (type(value) is float and math.isfinite(value)):
        return value
    return None


def _count(value: Any) -> bool:
    return type(value) is int and value >= 0


def _column(value: dict) -> dict:
    result = {}
    for key in ("name", "type"):
        if isinstance(value.get(key), str):
            result[key] = _scalar(value[key])
    ratio = value.get("missing_ratio")
    if type(ratio) in (int, float) and 0 <= ratio <= 1:
        result["missing_ratio"] = ratio
    if _count(value.get("distinct_count")):
        result["distinct_count"] = value["distinct_count"]
    for key in ("minimum", "maximum", "mean"):
        scalar = _scalar(value.get(key))
        if scalar is not None:
            result[key] = scalar
    top = []
    for row in _list(value.get("top_values")):
        if not isinstance(row, dict) or _scalar(row.get("value")) is None:
            continue
        item = {"value": _scalar(row["value"])}
        if _count(row.get("count")):
            item["count"] = row["count"]
        top.append(item)
        if len(top) == 3:
            break
    if top:
        result["top_values"] = top
    return result


def project_file_profiles(value: Any) -> dict[str, Any]:
    profiles = [row for row in _list(value) if isinstance(row, dict) and row]
    if not profiles:
        return {}
    projected = []
    for profile in profiles[:MAX_FILES]:
        item = {}
        for key in ("name", "mode", "profiled_at", "status", "format", "encoding"):
            if isinstance(profile.get(key), str):
                item[key] = _scalar(profile[key])
        for key in ("content_length", "observed_rows"):
            if _count(profile.get(key)):
                item[key] = profile[key]
        item["statistics_note"] = "샘플 기준 통계이며 모집단 추정이 아니다. observed_rows는 분석한 행 수다."
        columns = [row for row in _list(profile.get("columns")) if isinstance(row, dict)]
        item["columns"] = [_column(row) for row in columns[:MAX_COLUMNS]]
        item["column_count"] = len(columns)
        constants = [name for name in _list(profile.get("constant_columns")) if isinstance(name, str)]
        item["constant_columns"] = [_scalar(name) for name in constants[:MAX_COLUMNS]]
        item["constant_column_count"] = len(constants)
        sample = profile.get("sample_rows")
        if isinstance(sample, dict):
            headers = _list(sample.get("columns"))
            rows = [row for row in _list(sample.get("rows")) if isinstance(row, list)]
            width = min(len(headers), MAX_COLUMNS)
            if width:
                # 알 수 없는 셀도 자리를 유지해 열과 값이 어긋나지 않게 한다.
                item["sample_rows"] = {
                    "columns": [_scalar(cell) for cell in headers[:width]],
                    "rows": [[_scalar(row[i]) if i < len(row) else None for i in range(width)]
                             for row in rows[:MAX_ROWS]],
                }
        projected.append(item)
    return {
        "file_profiles": projected,
        "file_profile_count": len(profiles),
        "file_profiles_note": "저장된 프로파일로 파일을 내려받지 않고 수집 당시 구조를 참고할 수 있다. "
                              "content_length는 파일 크기(바이트)이며, call_public_api는 표 수신 4MB 제한으로 "
                              "큰 파일데이터 전체를 조회할 수 없다. 표·상수 목록은 파일당 최대 20열, "
                              "상위값은 3개, 샘플은 5행, 셀은 80자, 파일은 3개까지 표시한다.",
    }
