"""파일 프로파일을 Search가 공개하는 필드로 좁힌다."""
import math
from itertools import islice
from typing import Any, TypedDict

from ..core import config


class TopValue(TypedDict):
    value: str
    count: int


class ProfileColumn(TypedDict):
    name: str
    type: str
    missing_ratio: float | None
    distinct_count: int | None
    minimum: int | float | str | None
    maximum: int | float | str | None
    mean: int | float | None
    top_values: list[TopValue]


class SampleRows(TypedDict):
    columns: list[str]
    rows: list[list[str]]


class FileProfile(TypedDict):
    name: str
    mode: str | None
    profiled_at: str | None
    status: str
    format: str | None
    encoding: str | None
    content_length: int | None
    observed_rows: int | None
    columns: list[ProfileColumn]
    constant_columns: list[str]
    sample_rows: SampleRows


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _number(value: Any) -> int | float | None:
    return value if type(value) is int or type(value) is float and math.isfinite(value) else None


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _column(raw: dict) -> ProfileColumn:
    ratio = _number(raw.get('missing_ratio'))
    top_values: list[TopValue] = []
    for item in _list(raw.get('top_values')):
        if isinstance(item, dict) and isinstance(item.get('value'), str) and _count(item.get('count')) is not None:
            top_values.append({'value': item['value'][:200], 'count': item['count']})
            if len(top_values) == 5:
                break
    return {
        'name': raw['name'], 'type': _text(raw.get('type')) or '',
        'missing_ratio': ratio if ratio is not None and 0 <= ratio <= 1 else None,
        'distinct_count': _count(raw.get('distinct_count')),
        'minimum': _text(raw.get('minimum')) or _number(raw.get('minimum')),
        'maximum': _text(raw.get('maximum')) or _number(raw.get('maximum')),
        'mean': _number(raw.get('mean')), 'top_values': top_values,
    }


def file_profiles(doc: dict[str, Any], source: str) -> list[FileProfile]:
    raw_profiles = doc.get('file_profiles')
    if source not in config.FILE_DATA_SOURCES or not isinstance(raw_profiles, dict):
        return []
    profiles: list[FileProfile] = []
    for name, raw in raw_profiles.items():
        if not _text(name) or not isinstance(raw, dict):
            continue
        columns = []
        names = set()
        for column in _list(raw.get('columns')):
            if isinstance(column, dict) and _text(column.get('name')) and column['name'] not in names:
                columns.append(_column(column))
                names.add(column['name'])
        sample = raw.get('sample_rows')
        sample = sample if isinstance(sample, dict) else {}
        positions = [(i, label) for i, label in enumerate(_list(sample.get('columns'))) if _text(label)]
        rows = [
            [row[i][:200] if i < len(row) and isinstance(row[i], str) else '' for i, _ in positions]
            for row in islice((row for row in _list(sample.get('rows')) if isinstance(row, list)), 20)
        ]
        mode, status = raw.get('mode'), raw.get('status')
        profiles.append({
            'name': name, 'mode': mode if mode in ('sample', 'full') else None,
            'profiled_at': _text(raw.get('profiled_at')),
            'status': status if status in ('ok', 'unverified', 'unsupported', 'error') else 'unverified',
            'format': _text(raw.get('format')), 'encoding': _text(raw.get('encoding')),
            'content_length': _count(raw.get('content_length')),
            'observed_rows': _count(raw.get('observed_rows')), 'columns': columns,
            'constant_columns': list(dict.fromkeys(
                value for value in _list(raw.get('constant_columns')) if isinstance(value, str) and value in names
            )),
            'sample_rows': {'columns': [label for _, label in positions], 'rows': rows},
        })
    return profiles
