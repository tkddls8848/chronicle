"""크롤한 명세만으로 공공 API GET 연산을 호출하는 진입점.

요청·전송·해석·쪽 이어받기·기간 조회는 책임별 모듈에 둔다. 이 파일은 조회기를 조립하고
기존 import 이름을 계속 제공한다. 전송 전 거절은 PublicApiError, 받은 응답의 실패는
ok=False인 PublicApiResult로 돌려준다.
"""

from __future__ import annotations

import asyncio
import calendar
import csv
import hashlib
import html.parser
import io
import ipaddress
import json
import re
import socket
import statistics
import time
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterator
from urllib.parse import quote, unquote, urlsplit, urlunsplit
from xml.etree import ElementTree

import httpx

from .call_cache import _CachedReader, _merged_cache
from .file_data import (
    MAX_DECODE_ERROR_RATIO, _FILE_SIGNATURES, _OOXML_ESCAPE, _clean_cell, _clean_file_cells, _decode_file,
    _drop_partial_csv_line, _file_format, _file_records,
)
from .models import (
    CallLimits, CallWindow, MissingServiceKeyError, PublicApiError, PublicApiResult, _ResponseRejected,
)
from .pagination import DEFAULT_SCAN_PAGES, _PageReader, _next_page_hint, _note_wait, _with_first_page
from .readable_text import (
    TABLE_MAX_COLUMNS, TABLE_MAX_DEPTH, TABLE_MAX_ROWS, _CDATA_VALUE, _HTML_ENTITY, _MARKUP, _ReadableText,
    _readable_values,
)
from .records import (
    select_rows, _CODE_KEYS, _DATA_SLOTS, _ENVELOPE_KEYS, _MESSAGE_KEYS, _METADATA_SLOTS, _NODATA_CODES,
    _NODATA_MESSAGE, _PORTAL_NAME_ONLY, _PORTAL_REASONS, _SUCCESS_CODE, _SUCCESS_MESSAGE, _TOTAL_KEYS,
    _code_and_message, _envelope_total, _headers_in, _is_header, _is_metadata, _is_status_envelope,
    _provider_error, _provider_status, _record_slot, _record_slots, _records, _row_ids,
    _single_record_slot, _slot_rows, _unwrap_items, _verdict,
)
from .requests import (
    _BLANK_MEANS_ALL, _FORMAT_DIGITS, _RequestBuilder, _SINGLE_ITEM, _find_operation,
    _format_mismatches, _unfiltered_params, _value_sources,
)
from .responses import (
    _AGENCY_KEY_REFUSAL, _HTML_PAGE, _ResponseReader, _XML_DECLARATION, _content_kind, _element_data,
    _head, _local_name, _preview, _shrink, _size_label, _xml_to_data,
)
from .selection import (
    MAX_MATCH_FIELDS, MAX_SELECT_FIELDS, RowSelection, _FLATTENED_FIELD, _check_date_match, _field,
    _field_names, _loose, _merge_observed, _nested_paths, _parent_aliases, _row_key,
)
from .spec import (
    GATEWAY_GET_HOSTS, OperationInfo, Paging, gateway_common_params, is_file_download_url, is_gateway_url,
    non_tabular_extension, operations_diagnosis, operations_from_detail,
)
from .summaries import (
    CONSTANT_MIN_ROWS, MAX_DATE_FIELDS, MAX_NUMERIC_FIELDS, summarize, _CENSORED, _DATE_NAME,
    _DOTTED_MONTH, _EPOCH_MS, _IDENTIFIER_SUFFIX, _KST, _LEADING_ZERO, _LOWER_IDENTIFIER, _NAME_TOKENS,
    _NATIONAL_LABELS, _NON_ADDITIVE_TOKENS, _NON_ADDITIVE_WORDS, _NOT_MEASURE_TOKENS, _NOT_MEASURE_WORDS,
    _PARENT_SUFFIX, _SENTINEL, _SEPARATED_MOMENT, _SIDO_NAMES, _STATUS_TEXT, _STRONG_TOTAL_LABELS,
    _TIME_NAME, _TOTAL_LABELS, _UNIT_COLUMN, _aggregates, _attach_units, _date_or_time, _excluded_rows,
    _extreme_labels, _is_sido_name, _label_fields, _measure_columns, _moment, _name_tokens, _non_additive,
    _not_measure, _number, _period_key, _summarize_for, _requested_statistics, _validate_aggregates,
)
from .sweeping import _KEY_REFUSAL, _PERIOD_INDEPENDENT_PORTAL_CODES, _PeriodReader, _shown_first
from .transport import _HttpReader, _REDIRECT_CODES, _REQUEST_HEADERS, _is_public_address, _location
from .value_formats import (
    MAX_SWEEP_PERIODS, calendar_problem, sweep_periods, _COMPARISON, _DATE_OPERAND, _DATE_PART,
    _DIGIT_MOMENT, _MONTH, _NUMBER, _OPERAND, _PATTERNS, _PLAIN_DATE, _RANGE, _SEPARATED_DATE,
    _SEPARATED_MOMENT_TEXT, _TIME_PART, _YEAR, _alternative_matches, _compare, _date_key, _number_or_none,
    _operands, _period_shape, _period_value,
)


__all__ = ["CallLimits", "CallWindow", "PublicApiCaller", "PublicApiError", "PublicApiResult", "RowSelection"]
# sweep이 분당 한도를 기다리는 최대 시간(초). 넘으면 거기까지 받은 기간만 돌려준다.
SWEEP_WAIT_SECONDS = 150.0
# 한 번 호출이 분당 한도를 기다리는 최대 시간(초). 여러 대화가 한도를 함께 쓰면 바로 실패하지 않게 한다.
CALL_WAIT_SECONDS = 60.0
# 이어 받는 최대 쪽수. numOfRows 1000이면 1만 행이다.
MATCH_SCAN_PAGES = 10
PER_SECOND_RETRIES = 2
# 테스트가 기다림을 건너뛰게 바꿔 끼울 수 있다.
_sleep = asyncio.sleep


def _per_second_limited(result: PublicApiResult, operation: OperationInfo) -> bool:
    """게이트웨이가 초당 호출 한도(코드 23)로 거절했는가. 기관 자체 23은 뜻이 달라 보지 않는다."""
    if result.ok or not is_gateway_url(operation.url):
        return False
    code = str((result.summary.get("provider_result") or {}).get("returnReasonCode") or "").zfill(2)
    return code == "23" or "PER_SECOND" in f"{result.error or ''} {result.preview or ''}"


class PublicApiCaller(_PeriodReader, _PageReader, _CachedReader, _HttpReader, _RequestBuilder, _ResponseReader):
    """Search 상세가 정한 GET 연산만 부르는 읽기 전용 조회기."""

    def __init__(
        self,
        nara: Any,
        service_key: str | None,
        *,
        http: httpx.AsyncClient | None = None,
        limits: CallLimits | None = None,
        shared_window: CallWindow | None = None,
        missing_key_hint: str = "",
        agency_key_resolver: Any = None,
        response_cache: Any = None,
        experience: Any = None,
        record_experience: bool = True,
        probe_mode: str | None = None,
        before_request: Any = None,
    ):
        self._nara = nara
        self._service_key = (service_key or "").strip() or None
        self._agency_key_resolver = agency_key_resolver
        self._response_cache = response_cache
        self._experience = experience
        self._record_experience = record_experience
        self._probe_mode = probe_mode
        self._before_request = before_request
        self._http = http
        self._owns_client = http is None
        self.limits = limits or CallLimits()
        self._call_times: deque[float] = deque()
        # 키별 한도와 별도로 함께 세는 상한. 헤더 값을 바꿔 새 조회기를 받아도 여기는 그대로다.
        self._shared_window = shared_window
        self._masks = self._mask_variants(self._service_key)
        # 키가 없을 때 오류에 덧붙일 안내. 모드마다 키를 받는 곳이 달라 호출하는 쪽이 정한다.
        self._missing_key_hint = missing_key_hint
        # 기관이 일일 한도를 명시한 문서만 자정까지 막는다. 키별 조회기 안에만 둔다.
        self._daily_blocks: dict[str, tuple[datetime, PublicApiResult]] = {}
        self._portal_pdf = None
        from .seoul import SeoulOpenAPI
        self._seoul = SeoulOpenAPI(self)

    def __repr__(self) -> str:
        state = "설정됨" if self._service_key else "없음"
        return f"PublicApiCaller(service_key={state}, limits={self.limits})"

    __str__ = __repr__

    # -- 키 가리기 ----------------------------------------------------------

    @staticmethod
    def _mask_variants(key: str | None) -> tuple[str, ...]:
        if not key:
            return ()
        variants = {key, quote(key, safe=""), unquote(key)}
        return tuple(sorted((value for value in variants if value), key=len, reverse=True))

    def _mask(self, text: str) -> str:
        for variant in self._masks:
            text = text.replace(variant, "***")
        return text

    # -- 연산 목록 ----------------------------------------------------------

    async def operations(self, service_id: str) -> list[OperationInfo]:
        operations, _ = await self.operation_listing(service_id)
        return operations

    async def operation_listing(self, service_id: str) -> tuple[list[OperationInfo], dict[str, Any] | None]:
        """같은 상세 응답에서 연산과 빈 목록의 이유(또는 제공 중단 공지)를 함께 만든다."""
        detail = await self._nara.detail(service_id)
        detail = detail if isinstance(detail, dict) else {}
        seoul = await self._seoul.listing(service_id, detail)
        if seoul is not None:
            return seoul
        return operations_from_detail(detail), operations_diagnosis(detail)

    # -- 호출 ---------------------------------------------------------------

    async def call(
        self, service_id: str, operation_id: str, params: dict[str, str], selection: RowSelection | None = None,
        max_pages: int | None = None,
        aggregates: dict[str, list[str]] | None = None,
        group_by: list[str] | None = None,
        send_without: list[str] | None = None,
        page_start: int | None = None,
        page_count: int = 5,
        retry_failed: bool = False,
    ) -> PublicApiResult:
        """한 연산을 부른다. ``max_pages``가 2 이상이면 남은 쪽을 이어 받는다.

        ``max_pages``를 주지 않으면 match가 있을 때 ``DEFAULT_SCAN_PAGES``쪽까지, 없으면 한 쪽만 받는다.
        주지 않았을 때만 일치 행이 한 번에 보일 만큼(50행) 차면 멈춘다. 준 쪽수는 통계를 위해 끝까지 받는다.
        """
        selection = selection or RowSelection()
        document_range = None
        if page_start is not None:
            from ...config import AGENCY_PDF_RANGE_PAGES
            if (isinstance(page_start, bool) or not isinstance(page_start, int)
                    or not 1 <= page_start <= self.limits.max_document_pages
                    or isinstance(page_count, bool) or not isinstance(page_count, int)
                    or not 1 <= page_count <= AGENCY_PDF_RANGE_PAGES):
                raise PublicApiError(f"page_start는 1~{self.limits.max_document_pages}, page_count는 1~{AGENCY_PDF_RANGE_PAGES}입니다.")
            document_range = (page_start, min(page_count, self.limits.max_document_pages - page_start + 1), retry_failed)
        elif page_count != 5 or retry_failed:
            raise PublicApiError("page_count·retry_failed를 쓰려면 page_start를 지정하세요.")
        _validate_aggregates(aggregates, group_by)
        original_selection = selection
        if aggregates and selection.fields:
            selection = replace(selection, fields=tuple(dict.fromkeys((*selection.fields, *aggregates, *(group_by or [])))))
        fill_stop = max_pages is None
        if max_pages is None:
            max_pages = DEFAULT_SCAN_PAGES if selection.match and document_range is None else 1
        self._validate_max_pages(max_pages)
        operation, values = await self._prepare(service_id, operation_id, params, send_without=send_without)
        if document_range and (not is_file_download_url(operation.url) or max_pages != 1 or aggregates or group_by):
            raise PublicApiError("PDF 쪽 범위는 포털 파일 내려받기 연산에서만 쓰며 max_pages·집계와 함께 쓰지 않습니다.")
        _check_date_match(operation, selection)
        if operation.paging.page not in (send_without or []):
            values = _with_first_page(operation, values, max_pages)
        # 첫 쪽부터 이어 받기·재시도까지 하나의 절대 기한을 쓴다(쪽마다 기한을 새로 늘리지 않는다).
        deadline = time.monotonic() + (SWEEP_WAIT_SECONDS if max_pages > 1 else CALL_WAIT_SECONDS)
        fetch_selection = RowSelection() if self._seoul.handles(operation) else selection
        result = await self._fetch(service_id, operation, self._build_url(operation, values), fetch_selection,
                                   deadline=deadline, **({'document_range': document_range} if document_range else {}))
        result.summary.update(pages=int(result.ok and not result.summary.get("row_structure")), attempted_pages=1)
        if operation.spec_incomplete and values:
            result.summary["spec_warning"] = "명세가 불완전해 명세에 없는 인자도 보냈습니다. 실제 조건 적용 여부는 응답에서 확인하세요."
        if self._seoul.handles(operation):
            result = await self._seoul.more(service_id, operation, values, selection, result, max_pages, fill_stop, deadline)
        else:
            self._page_summary(result.summary, values, operation.paging)
        match_names = {name for name, _ in selection.match}
        # 거르는 필드가 응답에 없으면 다음 쪽을 받아도 맞는 행이 없다. 호출을 아끼고 바로 알린다.
        lost = match_names & set(result.summary.get("unknown_fields") or [])
        more = result.summary.get("unscanned_rows") or result.summary.get("more_possible")
        if max_pages > 1 and result.ok and more and not lost and not result.summary.get('sample_preview') and not self._seoul.handles(operation):
            result = await self._scan_rest(service_id, operation, values, selection, result, max_pages, fill_stop,
                                           deadline=deadline)
        _attach_units(result.summary, operation, result.summary_rows or result.rows)
        ignored = _unfiltered_params(values, result.rows, operation)
        if ignored:
            result.summary["unfiltered_params"] = ignored
        if not result.ok or not result.rows:
            mismatch = _format_mismatches(values, operation)
            if mismatch:
                result.summary["format_mismatch"] = mismatch
        if operation.notes:
            result.summary["document_notes"] = dict(operation.notes)
        scope = operation.semantics.get("search_scope") or {}
        if values.get(scope.get("keyword")) and not values.get(scope.get("selector")):
            result.summary["parameter_warnings"] = [
                f"{scope['keyword']}를 주었지만 검색 대상을 고르는 {scope['selector']}가 없습니다. "
                "검색어 적용 여부는 미확인입니다. 명세의 검색 대상 값을 함께 주어 확인하세요."]
        return self._finish_aggregates(result, operation, original_selection, aggregates, group_by)

    async def sweep(self, service_id, operation_id, params, sweep_param, start, end, selection=None, max_pages=None,
                    aggregates: dict[str, list[str]] | None = None, group_by: list[str] | None = None,
                    send_without: list[str] | None = None):
        _validate_aggregates(aggregates, group_by)
        original = selection or RowSelection()
        selected = replace(original, fields=tuple(dict.fromkeys((*original.fields, *aggregates, *(group_by or []))))) if aggregates and original.fields else original
        result = await super().sweep(service_id, operation_id, params, sweep_param, start, end, selected, max_pages,
                                     send_without=send_without)
        if not aggregates:
            return result
        operations = await self.operations(service_id)
        operation = next(row for row in operations if row.operation_id == result.operation_id)
        return self._finish_aggregates(result, operation, original, aggregates, group_by)

    @staticmethod
    def _finish_aggregates(result, operation, selection, aggregates, group_by=None):
        if not aggregates:
            return result
        rows = result.summary_rows or result.rows
        result.summary["requested_statistics"] = _requested_statistics(rows, operation, aggregates, result.summary, group_by)
        if not result.ok:
            result.summary["requested_statistics"]["partial"] = True
            result.summary["requested_statistics"]["complete"] = False
        if not selection.fields:
            return result
        auxiliary = set(aggregates) | set(group_by or [])
        auxiliary -= set(selection.fields)
        public_rows = [{name: value for name, value in row.items() if name not in auxiliary} for row in result.rows]
        # 계산에만 추가한 열은 표시·자발적 요약에 노출하지 않는다.
        def restore(summary):
            for key in ("numeric_fields", "date_fields", "constant_fields", "partial_constant_fields", "units"):
                if isinstance(summary.get(key), dict):
                    summary[key] = {name: value for name, value in summary[key].items() if name not in auxiliary}
                    if not summary[key]:
                        summary.pop(key)
            if "selection" in summary:
                summary["selection"] = selection.describe()
            if "unknown_fields" in summary:
                summary["unknown_fields"] = [name for name in summary["unknown_fields"] if name not in auxiliary]
            for entry in summary.get("periods", []) + summary.get("comparison_groups", []):
                restore(entry)
        restore(result.summary)
        return replace(result, rows=public_rows)

    @staticmethod
    def _validate_max_pages(max_pages: int) -> None:
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or not 1 <= max_pages <= MATCH_SCAN_PAGES:
            raise PublicApiError(f"max_pages는 1~{MATCH_SCAN_PAGES} 정수여야 합니다.")

    async def _fetch_uncached(self, service_id, operation, url, selection, *, cache_key=None, deadline=None, document_range=None):
        blocked = self._daily_block(service_id)
        if blocked is not None:
            return replace(blocked, operation_id=operation.operation_id)
        limit = deadline if deadline is not None else time.monotonic() + CALL_WAIT_SECONDS
        waited = 0.0
        requests = [0]
        remembered_requests = 0
        retries = 0
        result = None
        try:
            while True:
                try:
                    self._check_deadline(limit)
                    started = time.monotonic()
                    try:
                        slot = await self._wait_slot(limit)
                    finally:
                        waited += time.monotonic() - started
                    if slot is None:
                        raise PublicApiError("호출 기한 안에 자리를 얻지 못해 요청을 보내지 않았습니다(미수신).", cause="timeout")
                    self._check_deadline(limit)
                    before = requests[0]
                    retrying = result is not None
                    try:
                        result = await self._fetch_response(service_id, operation, url, selection, requests,
                                                            deadline=limit, cache_key=cache_key,
                                                            **({'document_range': document_range} if document_range else {}))
                        self._remember_experience(result, operation, url, requests[0] - remembered_requests)
                        remembered_requests = requests[0]
                    finally:
                        # 주소 검사에서 멈춘 재시도는 실제로 보낸 retry가 아니다.
                        if retrying and requests[0] > before:
                            retries += 1
                except PublicApiError as exc:
                    if exc.cause != "timeout" or result is None:
                        raise
                    result.summary["per_second_note"] = "초당 호출 한도 뒤 다시 부를 기한이 만료되어 멈췄습니다(미수신)."
                    break
                # 게이트웨이 23만 1초·2초 기다려 두 번까지 다시 부른다. 최초 기한을 늘리지 않는다.
                delay = retries + 1
                if retries >= PER_SECOND_RETRIES or not _per_second_limited(result, operation):
                    break
                if time.monotonic() + delay >= limit:
                    result.summary["per_second_note"] = "초당 호출 한도 뒤 다시 부를 시간이 기한 안에 없어 멈췄습니다."
                    break
                started = time.monotonic()
                try:
                    await _sleep(delay)
                finally:
                    waited += time.monotonic() - started
        except PublicApiError as exc:
            exc.provider_requests += requests[0]
            exc.waited_seconds += waited
            exc.per_second_retries += retries
            self._remember_experience(self._failed(service_id, operation, 0, "", str(exc)), operation, url,
                                      requests[0] - remembered_requests)
            raise
        result = replace(result, summary={**result.summary, "provider_requests": requests[0]}, waited_seconds=waited)
        if retries:
            result.summary["per_second_retries"] = retries
            if _per_second_limited(result, operation) and "per_second_note" not in result.summary:
                result.summary["per_second_note"] = (f"초당 호출 한도로 {retries}번 다시 불렀지만 계속 거절됐습니다. 잠시 뒤 같은"
                                                     " 인자로 다시 부르세요(자료가 없다는 뜻이 아닙니다).")
        _note_wait(result.summary, waited)
        self._remember_daily_limit(result)
        return result

    def _remember_experience(self, result, operation, url, requests):
        if self._experience is None or not self._record_experience or not requests:
            return
        from ..experience import safe_name
        try:
            # URL 전체와 키 값은 저장소에 전달하지 않는다.
            sent = {n: v for n, v in httpx.URL(url).params.items()
                    if safe_name(n) and n not in (operation.key_param, operation.agency_key_param)}
            result = replace(result, summary={**result.summary, "provider_requests": requests})
            mode = self._probe_mode
            if mode == "examples" and any(mask in v for v in sent.values() for mask in self._masks):
                mode = None
            self._experience.record(result, operation, sent, mode=mode)
        except (OSError, ValueError, TypeError):
            pass  # 경험 파일의 장애가 조회 결과를 바꾸지 않는다.

    @property
    def _sweep_wait_seconds(self) -> float:
        # caller에서 조정한 대기 한도를 이어 받기와 기간 조회에도 쓴다.
        return SWEEP_WAIT_SECONDS
