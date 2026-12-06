"""기간을 나눠 조회하고 기간별 결과와 행을 합친다."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, replace
from typing import Any

from .call_cache import _merged_cache
from .models import PublicApiError, PublicApiResult
from .pagination import DEFAULT_SCAN_PAGES, _note_wait, _with_first_page
from .records import _PORTAL_REASONS
from .requests import _find_operation, _unfiltered_params
from .responses import _preview, _shrink
from .selection import RowSelection, _check_date_match, _field, _loose, _merge_observed
from .spec import is_gateway_url
from .summaries import _attach_units, _summarize_for
from .value_formats import sweep_periods, _PATTERNS, _period_shape, _period_value


# 기간과 무관하게 같은 답이 나오는 거절(키·활용신청·권한).
_KEY_REFUSAL = re.compile(
    r"SERVICE_KEY_IS_NOT_REGISTERED|등록되지 않은 서비스키|SERVICE_ACCESS_DENIED|DEADLINE_HAS_EXPIRED|UNREGISTERED_IP|인증이?\s?실패"
)
# 게이트웨이 표준 거절 중 기간과 무관한 것(서비스 없음·접근 거부·키 일시 정지·한도 초과·미등록·만료·IP·서명).
_PERIOD_INDEPENDENT_PORTAL_CODES = frozenset({"12", "20", "21", "22", "23", "30", "31", "32", "33"})


@dataclass(frozen=True)
class _PeriodSelection(RowSelection):
    """원행을 거른 뒤, 같은 이름의 원 열이 없을 때만 기간 열을 붙인다."""

    sweep_param: str = ""
    period: str = ""

    def __bool__(self) -> bool:
        # match·fields가 없어도 project에서 기간 열 충돌을 검사한다.
        return True

    def project(self, row: dict) -> dict:
        synthetic = not any(_loose(name) == _loose(self.sweep_param) for name in row)
        labelled = {self.sweep_param: self.period, **row} if synthetic else row
        projected = super().project(labelled)
        if synthetic and self.fields and not any(_loose(name) == _loose(self.sweep_param) for name in self.fields):
            return {self.sweep_param: self.period, **projected}
        return projected

    def unknown_projection(self, rows: list[dict]) -> list[str]:
        # 없는 원 열은 합성 기간으로 채울 수 있다. match는 언제나 원행에서 검사한다.
        return [name for name in super().unknown_projection(rows) if _loose(name) != _loose(self.sweep_param)]


def _shown_first(rows: list[dict], labels: list[str], limit: int) -> tuple[list[dict], list[str]]:
    """``limit``행을 넘으면 보여 줄 행을 앞에 둔다. 기간마다 고르게 고르고 남는 몫은 최근 기간부터 채운다.

    앞에서 자르면 추이 질문의 최근 기간이 빠진다. 고른 행은 기간 순서를 지키고 나머지 행은 그 뒤에 둔다.
    ``labels``는 행마다 그 기간이다. 일부 행만 고른 기간 목록을 함께 돌려준다.
    """
    if len(rows) <= limit:
        return rows, []
    groups: dict[str, list[int]] = {}
    for index, label in enumerate(labels):
        groups.setdefault(label, []).append(index)
    quota = dict.fromkeys(groups, 0)
    budget = limit
    while budget:
        before = budget
        for period in reversed(list(groups)):
            if budget and quota[period] < len(groups[period]):
                quota[period] += 1
                budget -= 1
        if budget == before:
            break
    chosen = {index for period, indexes in groups.items() for index in indexes[: quota[period]]}
    shown = [row for index, row in enumerate(rows) if index in chosen]
    rest = [row for index, row in enumerate(rows) if index not in chosen]
    return shown + rest, [period for period in groups if quota[period] < len(groups[period])]


class _PeriodReader:
    async def sweep(
        self,
        service_id: str,
        operation_id: str,
        params: dict[str, str],
        sweep_param: str,
        start: str,
        end: str,
        selection: RowSelection | None = None,
        max_pages: int | None = None,
        send_without: list[str] | None = None,
    ) -> PublicApiResult:
        """한 인자(예: DEAL_YMD)를 기간 범위로 바꿔 가며 차례로 부르고 행을 합친다.

        월 단위(YYYYMM)나 연 단위(YYYY) 범위만 받는다. 같은 이름의 원 열이 없으면 기간 열을 붙이고,
        원 열과 충돌하면 기간은 summary.periods에 남긴다. 분당 한도에 닿으면 기다렸다가 잇고, 기다린 초를 알린다.
        보내는 값은 그 인자의 단위·형식(Search 의미 또는 예 값)에 맞춘다. 기간 범위의 한쪽 인자면 짝 인자도
        기간마다 그 기간의 끝(시작)으로 함께 바꾼다. 한쪽만 바꾸면 고정한 다른 쪽과 겹쳐 같은 행이 여러 번 온다.
        한 기간이 한 쪽을 넘으면 그 기간 안에서 ``max_pages``(기본 ``DEFAULT_SCAN_PAGES``)쪽까지 이어 받는다.
        """
        fill_stop = max_pages is None
        max_pages = DEFAULT_SCAN_PAGES if max_pages is None else max_pages
        self._validate_max_pages(max_pages)
        periods = sweep_periods(start, end)
        sweep_param, sides = await self._sweep_sides(
            service_id, operation_id, sweep_param, "YM" if len(periods[0]) == 6 else "Y"
        )

        def period_values(period: str) -> dict[str, str]:
            return {name: _period_value(period, granularity, form, side) for name, granularity, form, side in sides}

        # 기간 인자도 명세에 있는 인자여야 한다. 첫 기간으로 한 번 검증한다.
        operation, values = await self._prepare(service_id, operation_id, {**params, **period_values(periods[0])},
                                                send_without=send_without)
        if operation.sample_preview:
            raise PublicApiError('키 없는 sample 미리보기는 기간·필터 적용과 전체 범위를 확인할 수 없어 기간 나눠 조회하지 않습니다.')
        # 조회 기간은 발생 위치다. 원 열이 있으면 그 값과 역할을 우선한다.
        operation = replace(operation, dates=operation.dates | {sweep_param},
                            date_roles={sweep_param: "request_period", **operation.date_roles})
        if selection:
            _check_date_match(operation, selection)
        if operation.paging.page not in (send_without or []):
            values = _with_first_page(operation, values, max_pages)
        deadline = time.monotonic() + self._sweep_wait_seconds
        combined: list[dict] = []
        combined_summary: list[dict] = []
        summary_periods: list[str] = []
        labels: list[str] = []
        by_period: list[dict] = []
        errors: list[str] = []
        provider_requests = 0
        caches: list[Any] = []
        source_receipts: list[dict] = []
        collections: list[dict] = []
        redactions = 0
        retried = 0
        counts = {"success": 0, "empty": 0, "failed": 0}
        stopped = ""
        summary_not_called: list[str] = []
        waited = 0.0
        observed: dict[str, list[str]] = {}
        # 행을 받은 모든 기간에 없던 match·fields 이름. 한 기간이라도 있으면 없는 이름이 아니다.
        unknown: list[str] | None = None
        response_fields: list[str] = []
        for period in periods:
            fetch_selection = _PeriodSelection(
                match=selection.match if selection else (), fields=selection.fields if selection else (),
                sweep_param=sweep_param, period=period)
            period_params = {**values, **period_values(period)}
            try:
                result = await self._fetch(service_id, operation, self._build_url(operation, period_params), fetch_selection,
                                           deadline=deadline)
                result.summary.update(pages=int(result.ok and not result.summary.get("row_structure")), attempted_pages=1)
                self._page_summary(result.summary, period_params, operation.paging)
                if result.ok and (result.summary.get("unscanned_rows") or result.summary.get("more_possible")):
                    # 한 기간이 한 쪽(numOfRows)을 넘으면 그 기간 안에서 다음 쪽을 이어 받는다.
                    result = await self._scan_rest(service_id, operation, period_params, fetch_selection,
                                                   result, max_pages, fill_stop, deadline=deadline)
            except PublicApiError as exc:
                if exc.cause in ('rate_limit', 'timeout'):
                    provider_requests += exc.provider_requests
                    waited += exc.waited_seconds
                    retried += exc.per_second_retries
                    stopped = f"{period}부터는 부르지 못했습니다. {exc} 남은 기간으로 다시 부르세요."
                    summary_not_called = periods[periods.index(period):]
                    break
                exc.provider_requests += provider_requests
                exc.waited_seconds += waited
                exc.per_second_retries += retried
                raise
            provider_requests += result.summary.get("provider_requests", 0)
            caches.append(result.summary.get("cache"))
            source_receipts.extend(result.source_receipts)
            collections.extend({**note, "period": period} for note in result.summary.get("response_collections") or [])
            redactions += int(result.summary.get("redacted_url_values", 0))
            retried += int(result.summary.get("per_second_retries") or 0)
            waited += result.waited_seconds
            observed = _merge_observed(observed, result.summary.get("observed_values") or {})
            if result.ok and result.summary.get("scanned_rows"):
                names = result.summary.get("unknown_fields") or []
                unknown = names if unknown is None else [name for name in unknown if name in names]
                response_fields = response_fields or result.summary.get("response_fields") or []
            cause = "provider" if not result.ok else "success" if result.rows else (
                "no_data" if result.summary.get("provider_result") else "empty")
            code = str((result.summary.get("provider_result") or {}).get("resultCode") or
                       (result.summary.get("provider_result") or {}).get("returnReasonCode") or "").zfill(2)
            # 포털 코드표로 옮긴 오류(게이트웨이 응답)만 코드로 가른다. 기관 API의 30은 다른 뜻이다.
            if not result.ok and code in _PORTAL_REASONS and _PORTAL_REASONS[code] in result.error:
                cause = {"10": "request", "11": "request", "20": "access", "21": "access", "22": "limit",
                         "30": "registration", "31": "access", "32": "access", "33": "access"}.get(code, cause)
            diagnosis = result.summary.get("scan_diagnosis") or {"cause": cause}
            if result.error:
                diagnosis["message"] = result.error
            if result.summary.get("provider_result"):
                diagnosis["provider_result"] = result.summary["provider_result"]
            if (result.summary.get("unscanned_rows") or result.summary.get("more_possible")) and not result.rows:
                if not result.summary.get("scan_diagnosis"):
                    diagnosis["cause"] = "partial_scan"
            elif result.summary.get("unknown_fields"):
                diagnosis["cause"] = "request"
            counts["failed" if not result.ok or result.summary.get("scan_diagnosis") else "empty" if not result.rows else "success"] += 1
            entry: dict = {"period": period, "ok": result.ok, "diagnosis": diagnosis,
                           "provider_requests": result.summary.get("provider_requests", 0)}
            if not result.ok:
                entry["error"] = result.error
                errors.append(f"{period}: {result.error}")
                if _KEY_REFUSAL.search(result.error) or (
                        is_gateway_url(operation.url) and code in _PERIOD_INDEPENDENT_PORTAL_CODES
                        and _PORTAL_REASONS.get(code, "\0") in result.error):
                    # 키·활용신청 거절과 게이트웨이의 서비스 없음·접근 거부·한도 초과는 기간을 바꿔도 같다.
                    # 남은 기간은 부르지 않고 미호출로 남긴다(같은 거절을 기간 수만큼 되풀이하지 않는다).
                    by_period.append(entry)
                    left = [later for later in periods[periods.index(period) + 1:]]
                    stopped = (f"{period}에서 기간과 무관한 거절({result.error})을 받아 나머지 기간은 부르지 않았습니다"
                               f"(미호출 {len(left)}개).")
                    summary_not_called = left
                    break
            else:
                entry.update(
                    {key: result.summary[key] for key in ("total_count", "scanned_rows", "rows", "unscanned_rows",
                                                          "more_possible", "pages", "attempted_pages") if key in result.summary}
                )
                rows = result.rows
                summary_rows = result.summary_rows or result.rows
                if selection and selection.fields:
                    entry["numeric_fields"] = _summarize_for(
                        summary_rows, operation, min_count=1, extra_skip=frozenset({sweep_param})).get("numeric_fields", {})
                combined.extend(rows)
                combined_summary.extend(summary_rows)
                summary_periods.extend([period] * len(summary_rows))
                labels.extend([period] * len(result.rows))
            by_period.append(entry)
        combined, partial = _shown_first(combined, labels, self.limits.max_list_items)
        data, shrunk = _shrink(combined, self.limits)
        period_field = sweep_param
        if any(str(_field(row, sweep_param, "")) != period for row, period in zip(combined_summary, summary_periods)):
            # 원 날짜와 조회 기간이 다르면 요약에만 별도 위치를 남긴다.
            period_field = "_sweep_period"
            occupied = {_loose(name) for row in combined_summary for name in row}
            while _loose(period_field) in occupied:
                period_field = "_" + period_field
            combined_summary = [{**row, period_field: period} for row, period in zip(combined_summary, summary_periods)]
            operation = replace(operation, dates=operation.dates | {period_field},
                                date_roles={**operation.date_roles, period_field: "request_period"})
        summary = _summarize_for(combined_summary, operation, extra_skip=frozenset({sweep_param, period_field}), collections=collections,
                                 complete=not counts["failed"] and not any(entry.get("unscanned_rows") or entry.get("more_possible")
                                                  for entry in by_period))
        summary.pop("total_count", None)
        if collections:
            summary["response_collections"] = collections
        summary["periods"] = by_period
        summary["sweep_period_field"] = period_field
        summary["period_counts"] = counts
        summary["provider_requests"] = provider_requests
        if redactions:
            summary["redacted_url_values"] = redactions
        if retried:
            summary["per_second_retries"] = retried
        if cache := _merged_cache(caches):
            summary["cache"] = cache
        summary["scanned_rows"] = sum(entry.get("scanned_rows", 0) for entry in by_period)
        if len(sides) > 1:
            summary["swept_params"] = [name for name, *_ in sides]
        remaining = sum(entry.get("unscanned_rows", 0) for entry in by_period)
        if remaining:
            summary["unscanned_rows"] = remaining
        _attach_units(summary, operation, combined)
        if selection:
            summary["selection"] = selection.describe()
        if unknown:
            summary["unknown_fields"] = unknown
            summary["response_fields"] = response_fields
        if observed and not combined:
            summary["observed_values"] = observed
        if partial:
            summary["rows_note"] = (
                f"rows에는 {self.limits.max_list_items}행까지만 담아 기간마다 고르게, 남는 몫은 최근 기간부터 골랐습니다. "
                f"일부 행만 담은 기간: {', '.join(partial)}. 기간별 전체 건수는 periods에 있습니다."
            )
        if stopped:
            summary["stopped"] = stopped
        if summary_not_called:
            summary["not_called_periods"] = summary_not_called
        if any(entry.get("unscanned_rows") or entry.get("more_possible") for entry in by_period):
            grow = f"{operation.paging.size}를 늘리거나 " if operation.paging.size else ""
            summary["note"] = (f"일부 기간은 전체 행을 다 받지 못했습니다(unscanned_rows·more_possible). {grow}"
                               "max_pages를 늘려 다시 부르세요.")
        ignored = _unfiltered_params(values, combined, operation, {name for name, *_ in sides})
        if ignored:
            summary["unfiltered_params"] = ignored
        if operation.notes:
            summary["document_notes"] = dict(operation.notes)
        _note_wait(summary, waited)
        ok = any(entry["ok"] for entry in by_period)
        error = "" if ok else ("; ".join(errors[:3]) or stopped)
        preview = _preview(data, self.limits.max_preview_chars)
        return PublicApiResult(
            service_id, operation.operation_id, ok, 200 if ok else 0, "application/json",
            data, preview, shrunk or (not combined and len(preview) >= self.limits.max_preview_chars), error, summary, combined,
            waited_seconds=waited,
            summary_rows=combined_summary,
            source_receipts=tuple(source_receipts),
        )

    async def _sweep_sides(
        self, service_id: str, operation_id: str, sweep_param: str, unit: str
    ) -> tuple[str, list[tuple[str, str, str, str]]]:
        """나눠 부를 인자와 기간마다 바꿀 (인자, 단위, 형식, 쪽) 목록.

        비우면 Search가 연산의 단일 기간 인자로 판단한 것을 쓴다. 이름과 관계없이 그 인자의 단위·형식(Search 의미,
        없으면 예 값의 모양)을 범위 단위(``unit``: YM·Y)와 견주고, 맞지 않으면 부르기 전에 거절한다. 기간 범위의
        한쪽 인자면 Search가 밝힌 짝(``period_range``의 그 인자가 든 짝)과 함께 바꾸고, 짝을 모르면 거절한다.
        """
        operations = await self.operations(service_id)
        operation = _find_operation(operations, operation_id)
        if operation is None:
            available = ", ".join(row.operation_id for row in operations) or "없음"
            raise PublicApiError(
                f"'{operation_id}'은 {service_id} 문서의 호출 가능한 GET 연산이 아닙니다. 사용 가능: {available}",
                cause="invalid_operation",
            )
        known = operation.semantics.get("sweep") or {}
        pairs = operation.semantics.get("period_range") or []
        # 단일 기간 인자가 없고 시작·끝 짝이 하나뿐이면 그 짝을 기간마다 함께 바꾼다.
        name = (sweep_param or "").strip() or known.get("param", "") or (pairs[0]["start"] if len(pairs) == 1 else "")
        if not name:
            raise PublicApiError("이 연산의 기간 인자를 하나로 정할 수 없습니다. sweep.param에 인자 이름을 주세요.")
        matching = [row for row in pairs if name in (row.get("start"), row.get("end"))]
        if len(matching) > 1:
            raise PublicApiError(f"{name}의 기간 범위 짝을 하나로 정할 수 없어 나눠 부르지 않았습니다. 명세를 확인하세요.")
        pair = matching[0] if matching else {}
        rows = {row["name"]: row for row in operation.params}
        shape = _period_shape(rows.get(name), known.get("granularity", "") if known.get("param") == name else "")
        semantic = (rows.get(name) or {}).get("semantic") or {}
        # 형식이 없어도 Search가 밝힌 시작·끝 역할은 잃지 않는다. 예 값만 읽어 single로 되돌리지 않는다.
        side = semantic.get("side") if semantic.get("kind") == "period" else ""
        side = side or (shape[2] if shape else "single")
        if side == "single" and name not in (pair.get("start"), pair.get("end")):
            if shape is None:
                # 단위를 알 근거가 없다. 받은 범위 그대로 보낸다.
                return name, [(name, unit, "", "single")]
            granularity, form, _ = shape
            if granularity != unit:
                if granularity in ("Y", "YM"):
                    raise PublicApiError(f"{name}은 {form} 형식입니다. from·to를 {_PATTERNS[granularity]}로 주세요.")
                raise PublicApiError(
                    f"{name}은 {form} 형식의 한 시점 값이라 월·연 범위로 나눠 부를 수 없습니다. "
                    "params에 그 형식의 값을 주어 한 번씩 부르세요."
                )
            return name, [(name, granularity, form, "single")]
        if not (pair.get("start") and pair.get("end")) or name not in (pair["start"], pair["end"]):
            raise PublicApiError(
                f"{name}은 기간 범위의 한쪽 인자인데 짝 인자를 알 수 없어 나눠 부르지 않았습니다. 한쪽만 바꾸고 다른 쪽을 "
                "고정하면 기간이 겹쳐 같은 행이 여러 번 옵니다. 시작·끝 인자를 params에 함께 주어 기관이 허용하는 기간"
                "(예: 3개월) 안에서 한 번씩 부르세요."
            )
        sides = []
        for role in ("start", "end"):
            param = pair[role]
            found = _period_shape(rows.get(param), pair.get("granularity", ""))
            if param not in rows or found is None:
                raise PublicApiError(
                    f"{param}의 기간 형식을 알 수 없어 나눠 부르지 않았습니다. 시작·끝 인자"
                    f"({pair['start']}·{pair['end']})의 명세 형식을 확인하고 params에 함께 주어 한 번씩 부르세요."
                )
            granularity, form = found[0], found[1]
            if granularity not in ("Y", "YM", "YMD") or (granularity == "Y" and unit == "YM"):
                raise PublicApiError(
                    f"{param}은 {form or granularity} 형식이라 {_PATTERNS[unit]} 범위로 나눠 부를 수 없습니다. "
                    f"시작·끝 인자({pair['start']}·{pair['end']})를 params에 함께 주어 한 번씩 부르세요."
                )
            sides.append((param, granularity, form, role))
        return name, sides
