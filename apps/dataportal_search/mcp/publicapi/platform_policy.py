"""Narrow explicit platform properties received through the Search detail contract."""
from dataclasses import dataclass, field, replace

from .models import PublicApiError


@dataclass(frozen=True)
class CallPolicy:
    keyless_preview_rows: int = 0
    page_size_max: int = 0
    request_defaults: dict[str, str] = field(default_factory=dict)
    result_codes: dict[str, str] = field(default_factory=dict)


def narrow_policy(value, params):
    value = value if isinstance(value, dict) else {}
    integer = lambda name, cap: value[name] if type(value.get(name)) is int and 0 < value[name] <= cap else 0
    allowed = {row['name'] for row in params if (row.get('semantic') or {}).get('kind') in {'paging', 'format'}}
    defaults = value.get('request_defaults') or {}
    codes = value.get('result_codes') or {}
    return CallPolicy(integer('keyless_preview_rows', 1000), integer('page_size_max', 10000),
                      {name: val for name, val in defaults.items() if name in allowed and isinstance(val, str)}
                      if isinstance(defaults, dict) else {},
                      {code: cause for code, cause in codes.items() if isinstance(code, str) and isinstance(cause, str) and cause in {
                          'agency_key', 'request', 'retired', 'page_size', 'limit', 'no_data'}}
                      if isinstance(codes, dict) else {})


def prepare_policy(operation, values, *, preview):
    policy = operation.call_policy
    values = {**policy.request_defaults, **values}
    for name in (operation.paging.page, operation.paging.size) if policy.page_size_max else ():
        if name and name in values:
            try:
                number = int(values[name])
            except ValueError:
                raise PublicApiError(f'{name}는 양의 정수여야 합니다.')
            if number < 1 or (name == operation.paging.size and policy.page_size_max and number > policy.page_size_max):
                raise PublicApiError(f'{name}는 양의 정수이고 쪽 크기는 최대 {policy.page_size_max}입니다.')
    if preview:
        # Keep one canonical sample request; caller-supplied page numbers have no meaning.
        if operation.paging.page:
            values[operation.paging.page] = '1'
        if operation.paging.size:
            values[operation.paging.size] = str(policy.keyless_preview_rows)
        operation = replace(operation, sample_preview=True)
    return operation, values


def mark_preview(summary, max_rows):
    for name in ('total_count', 'row_total_count', 'unscanned_rows', 'skipped_rows', 'more_possible',
                 'past_last_page', 'empty_page', 'row_structure', 'total_count_mismatch'):
        summary.pop(name, None)
    summary.update(sample_preview=True, pagination_supported=False, total_count_available=False,
                   note=f'기관키 없이 받은 최대 {max_rows}행 sample 미리보기입니다. 전체 건수·쪽 조회·필터 적용은 확인할 수 없으며 '
                        '표본에 없는 값을 전체 자료에 없다고 해석하거나 통계를 전체로 확대하지 마세요.')


def head_row_status(data):
    """Recognize status envelopes, never CODE columns inside business rows."""
    if not isinstance(data, dict):
        return None
    if set(data) == {'RESULT'} and isinstance(data['RESULT'], dict):
        return data['RESULT']
    found = []
    for sections in data.values():
        if not isinstance(sections, list):
            continue
        heads = [part['head'] for part in sections if isinstance(part, dict) and isinstance(part.get('head'), list)]
        if len(heads) != 1:
            continue
        for part in heads[0]:
            if isinstance(part, dict) and isinstance(part.get('RESULT'), dict):
                found.append(part['RESULT'])
    return found[0] if len(found) == 1 else None
