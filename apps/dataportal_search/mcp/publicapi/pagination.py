"""쪽 인자로 다음 응답을 이어 받고 행과 요약을 합친다."""

from __future__ import annotations

import time

from .call_cache import _merged_cache
from .models import PublicApiError, PublicApiResult
from .responses import _preview, _shrink
from .selection import RowSelection, _merge_observed, _row_key
from .spec import OperationInfo, Paging
from .summaries import _summarize_for


# max_pages를 주지 않았을 때 match·sweep이 이어 받는 쪽수. match 없는 한 번 호출은 한 쪽만 받는다.
DEFAULT_SCAN_PAGES = 3


def _note_wait(summary: dict, waited: float) -> None:
    """슬롯·초당 한도 재시도를 기다린 초. HTTP 응답 시간은 제외한다."""
    if waited >= 1:
        summary["waited_seconds"] = round(waited)


def _next_page_hint(paging: Paging, next_page: int) -> str:
    """나머지를 받는 방법. 연산이 밝힌 쪽 인자 이름으로 말한다(pageNo만 있는 것이 아니다)."""
    if paging.page:
        return f"나머지는 {paging.page}를 {next_page}부터 주어 다시 부르세요."
    if paging.range:
        return f"나머지는 {'·'.join(paging.range)}로 다음 범위를 주어 다시 부르세요."
    return "이 연산의 명세에는 쪽 인자가 없어 나머지를 이어 받을 수 없습니다."


def _with_first_page(operation: OperationInfo, values: dict[str, str], max_pages: int) -> dict[str, str]:
    """단일 쪽도 명세가 밝힌 쪽 번호를 보낸다. offset·행 범위와 명시한 값은 바꾸지 않는다."""
    page = operation.paging.page
    if page and not values.get(page):
        return {**values, page: "1"}
    return values


class _PageReader:
    @staticmethod
    def _page_summary(summary: dict, values: dict[str, str], paging: Paging) -> None:
        """받은 쪽 앞뒤의 행 수와 이어 받을 방법을 적는다. 쪽 인자는 연산이 밝힌 이름(``paging``)만 쓴다.

        전체 건수가 있으면 남은 행(``unscanned_rows``)을, 마지막 쪽을 지나 0건이면 ``past_last_page``를 적는다.
        전체 건수를 알리지 않는 API가 쪽 크기만큼 채워 주면 더 있을 수 있다(``more_possible``).
        """
        if summary.get("partial_file") or summary.get('sample_preview'):
            return
        try:
            page = max(1, int(values.get(paging.page) or 1)) if paging.page else 1
            size = int(values.get(paging.size) or 0) if paging.size else 0
        except ValueError:
            return
        scanned = int(summary.get("scanned_rows") or 0)
        count = str(summary.get("total_count", "")).replace(",", "")
        total = int(count) if count.isdigit() else None
        skipped = (page - 1) * (size or scanned)
        if skipped:
            summary["skipped_rows"] = skipped
        if summary.get("row_structure"):
            return
        if total and not scanned and skipped < total:
            summary.pop("unscanned_rows", None)
            if (summary.get("row_collection") or {}).get("empty") and not summary.get("row_structure"):
                summary["empty_page"] = True
                summary["total_count_mismatch"] = {"reported_total": total, "page": page, "skipped_rows": skipped,
                                                   "observed_rows": 0}
                summary["note"] = (f"{page}쪽의 자료 목록 경로를 읽었으나 빈 배열입니다. 기관 전체건수 {total}와 현재 쪽 응답이 "
                                   "불일치합니다. 총수의 최신성·쪽 인자 수용 여부는 미확인입니다. 자동으로 다시 받지 않습니다.")
                return
            summary["row_structure"] = True
            summary["note"] = "기관이 양의 전체 건수를 알렸지만 행 구조를 읽지 못했습니다. 응답 구조와 명세 경로를 확인하세요."
            return
        summary.pop("row_structure", None)
        summary.pop("empty_page", None)
        summary.pop("unscanned_rows", None)
        summary.pop("note", None)
        if total is not None and total > skipped + scanned:
            summary["unscanned_rows"] = total - skipped - scanned
            summary["note"] = f"전체 {total}건 중 {scanned}건을 받았습니다. {_next_page_hint(paging, page + 1)}"
        elif total and skipped >= total and not scanned:
            summary["past_last_page"] = True
            summary["note"] = (
                f"전체 {total}건은 {paging.page} {page}쪽 앞에서 끝납니다(마지막 쪽을 지났습니다). "
                f"{paging.page}를 1부터 주어 다시 부르세요."
            )
        elif total is None and size and scanned >= size:
            summary["more_possible"] = True
            summary["note"] = (
                f"한 쪽({paging.size} {size})이 가득 찼고 전체 건수를 알리지 않는 API라 더 있을 수 있습니다. "
                f"{_next_page_hint(paging, page + 1)}"
            )

    async def _scan_rest(
        self,
        service_id: str,
        operation: OperationInfo,
        values: dict[str, str],
        selection: RowSelection,
        first: PublicApiResult,
        max_pages: int = DEFAULT_SCAN_PAGES,
        fill_stop: bool = True,
        deadline: float | None = None,
    ) -> PublicApiResult:
        """다음 쪽을 이어 받아 합친다. ``match``가 있으면 쪽마다 거른다.

        ``fill_stop``이면 일치 행이 ``max_list_items``만큼 차면 멈춘다(보여 줄 행은 찼다). 사용자가 쪽수를 정했으면
        끝까지 받는다. 그때 멈추면 건수·통계가 앞쪽 행만의 것이 된다.

        필터 인자가 없는 큰 목록(브랜드 1만 건, 레이팅 1.7만 건)에서 원하는 행이 뒤쪽에 있으면 첫 쪽만
        걸러서는 "없다"가 된다. ``max_pages``쪽까지 받고, 분당 한도는 sweep처럼 기다린다.
        쪽 번호는 연산이 밝힌 인자(pageNo·pageIndex·page·startPage)로만 넘기고, 명세에 쪽 번호 인자가 없으면
        이어 받지 않는다. 받은 쪽의 첫 행이 앞 쪽과 같으면 그 API가 쪽 인자를 받지 않는 것이므로 그 쪽을 세지 않고
        멈춘다. 전체 건수가 없으면 쪽 크기보다 적게 온 쪽을 마지막 쪽으로 본다.
        """
        paging = operation.paging
        if not paging.page:
            return first
        try:
            page = max(1, int(values.get(paging.page) or 1))
            size = int(values.get(paging.size) or 0) if paging.size else 0
        except ValueError:
            return first
        count = str(first.summary.get("total_count", "")).replace(",", "")
        total = int(count) if count.isdigit() else None
        rows = list(first.rows)
        summary_rows = list(first.summary_rows or first.rows)
        scanned = int(first.summary.get("scanned_rows") or 0)
        size = size or scanned
        # 쪽 번호를 뒤쪽부터 주었으면 그 앞쪽은 이번에 보지 않았다. 남은 수와 이어 받을 쪽을 그만큼 당긴다.
        skipped = int(first.summary.get("skipped_rows") or 0)
        pages, attempted_pages, stopped, ended, repeated = 1, 1, "", False, False
        next_page = page + 1
        mark = first.page_mark
        provider_requests = first.summary.get("provider_requests", 0)
        caches = [first.summary.get("cache")]
        source_receipts = list(first.source_receipts)
        collections = [{**note, "page": page} for note in first.summary.get("response_collections") or []]
        redactions = int(first.summary.get("redacted_url_values", 0))
        row_totals = [{"page": page, **first.summary["row_total_count"]}] if first.summary.get("row_total_count") else []
        retried = int(first.summary.get("per_second_retries") or 0)
        observed = first.summary.get("observed_values") or {}
        # 지켜보는 열의 첫 출현 순서는 쪽마다 거르기 전 응답에서 센 값을 잇는다. 한 쪽이라도 못 셌으면 버린다.
        watched = list(first.summary["watched_values"]) if "watched_values" in first.summary else None
        waited = first.waited_seconds
        scan_diagnosis = None
        # 실시간 목록은 받는 사이 건수가 바뀌어 쪽 경계가 밀린다. 그때만 앞 쪽과 똑같은 행을 뺀다.
        first_total, last_rows, duplicates = total, list(first.rows), 0
        # sweep 안에서 부르면 sweep의 절대 기한을 그대로 쓴다(쪽마다 기한을 늘리지 않는다).
        deadline = deadline if deadline is not None else time.monotonic() + self._sweep_wait_seconds
        while (pages < max_pages and (total is None or skipped + scanned < total)
               and (not (fill_stop and selection.match) or len(rows) < self.limits.max_list_items)):
            page = next_page
            attempted_pages += 1
            try:
                result = await self._fetch(
                    service_id, operation, self._build_url(operation, {**values, paging.page: str(page)}), selection,
                    deadline=deadline
                )
            except PublicApiError as exc:
                if exc.cause in ('rate_limit', 'timeout'):
                    provider_requests += exc.provider_requests
                    waited += exc.waited_seconds
                    retried += exc.per_second_retries
                    stopped = f"{next_page}쪽부터는 받지 못했습니다. {exc} {_next_page_hint(paging, next_page)}"
                    scan_diagnosis = {"cause": exc.cause, "message": stopped,
                                      "next": _next_page_hint(paging, next_page), "page": next_page}
                    break
                exc.provider_requests += provider_requests
                exc.waited_seconds += waited
                exc.per_second_retries += retried
                raise
            waited += result.waited_seconds
            provider_requests += result.summary.get("provider_requests", 0)
            caches.append(result.summary.get("cache"))
            source_receipts.extend(result.source_receipts)
            collections.extend({**note, "page": page} for note in result.summary.get("response_collections") or [])
            redactions += int(result.summary.get("redacted_url_values", 0))
            retried += int(result.summary.get("per_second_retries") or 0)
            if not result.ok:
                cause = result.summary.get("failure_cause") or "provider"
                resume = _next_page_hint(paging, page)
                if cause == "too_large":
                    resume += (f" 위 쪽 번호는 기존 쪽 크기({size}) 기준입니다. {paging.size or '쪽 크기 인자'}를 줄일 때는"
                               " 같은 자료 위치에서 이어 받도록 쪽 번호도 직접 다시 계산하세요(fields는 수신 크기를 줄이지 못합니다).")
                stopped = f"{page}쪽은 받지 못했습니다: {result.error} {resume}"
                scan_diagnosis = {"cause": cause, "message": stopped, "next": resume, "page": page}
                if cause == "too_large":
                    scan_diagnosis["page_size"] = size
                    scan_diagnosis["max_response_bytes"] = result.summary.get("max_response_bytes")
                if result.summary.get("provider_result"):
                    scan_diagnosis["provider_result"] = result.summary["provider_result"]
                break
            if result.summary.get("row_structure"):
                stopped = f"{page}쪽: {result.summary['note']}"
                scan_diagnosis = {"cause": "provider", "message": stopped}
                break
            if result.summary.get("empty_page"):
                pages += 1
                stopped = f"{page}쪽: {result.summary['note']}"
                scan_diagnosis = {"cause": "empty_page", "message": stopped, "next": result.summary["note"],
                                  "page": page, "row_collection": result.summary.get("row_collection"),
                                  "total_count_mismatch": result.summary.get("total_count_mismatch")}
                break
            got = int(result.summary.get("scanned_rows") or 0)
            if got and result.page_mark == mark:
                # 쪽 인자를 받지 않고 같은 쪽을 다시 줬다. 같은 행을 두 번 세지 않는다.
                stopped = (f"{paging.page} {page}쪽이 앞 쪽과 같은 행을 돌려줘 이어 받기를 멈췄습니다. "
                           f"이 API는 {paging.page}로 쪽을 넘기지 않는 것으로 보입니다.")
                remaining = (f"남은 {max(0, total - skipped - scanned)}행은 미확인입니다." if total is not None else
                             "전체 건수와 뒤쪽 범위는 미확인입니다.")
                start_page = values.get(paging.page) or "1"
                scan_diagnosis = {
                    "cause": "repeated_page", "page": page, "message": stopped,
                    "next": f"{start_page}~{page - 1}쪽 {scanned}행만 받았습니다. {remaining} "
                            "같은 쪽 인자로 재개해도 진행을 보장할 수 없습니다. 받은 범위만 답하고 명세의 쪽 처리 방식을 확인하세요.",
                }
                ended = repeated = True
                break
            pages += 1
            next_page = page + 1
            mark = result.page_mark
            page_rows = list(result.rows)
            page_summary_rows = list(result.summary_rows or result.rows)
            page_total = str(result.summary.get("total_count", "")).replace(",", "")
            if result.summary.get("row_total_count"):
                row_totals.append({"page": page, **result.summary["row_total_count"]})
            if any(note["status"] != "verified" for note in row_totals):
                total = None
            if total is not None and page_total.isdigit() and int(page_total) != total:
                total = int(page_total)
            if total != first_total:
                previous = {_row_key(row) for row in last_rows}
                kept = [index for index, row in enumerate(page_rows) if _row_key(row) not in previous]
                page_rows = [page_rows[index] for index in kept]
                page_summary_rows = [page_summary_rows[index] for index in kept]
                duplicates += len(result.rows) - len(page_rows)
            last_rows = list(result.rows)
            rows.extend(page_rows)
            summary_rows.extend(page_summary_rows)
            observed = _merge_observed(observed, result.summary.get("observed_values") or {})
            if watched is not None:
                more_watched = result.summary.get("watched_values")
                watched = None if more_watched is None else watched + [v for v in dict.fromkeys(more_watched) if v not in watched][:64 - len(watched)]
            scanned += got
            if not got or (total is None and got < size):
                ended = True
                break
        data, shrunk = _shrink(rows, self.limits)
        summary = _summarize_for(summary_rows, operation, complete=not scan_diagnosis and (total is None or skipped + scanned >= total),
                                 collections=collections)
        summary.pop("total_count", None)
        if row_totals:
            summary["row_total_counts"] = row_totals
            summary["row_total_count"] = next((note for note in row_totals if note["status"] != "verified"), row_totals[-1])
        if collections:
            summary["response_collections"] = collections
        if total is not None:
            summary["total_count"] = str(total)
            if any(note["role"] == "column_labels" for note in collections):
                summary["total_count_note"] = "기관 전체 건수에 열 설명이 포함되는지는 미확인입니다. 업무행 건수는 rows·scanned_rows를 보세요."
        summary.update({"scanned_rows": scanned, "pages": pages, "attempted_pages": attempted_pages,
                        "provider_requests": provider_requests})
        if redactions:
            summary["redacted_url_values"] = redactions
        if cache := _merged_cache(caches):
            summary["cache"] = cache
        if retried:
            # 쪽마다 초당 한도로 다시 부른 수의 합. 실제 GET 수(provider_requests)에 이미 들어 있다.
            summary["per_second_retries"] = retried
        if scan_diagnosis:
            summary["scan_diagnosis"] = scan_diagnosis
        if total != first_total and first_total is not None and total is not None:
            summary["list_changed"] = {
                "total_before": first_total, "total_after": total, "duplicate_rows": duplicates,
                "note": f"받는 사이 전체 건수가 {first_total}에서 {total}로 바뀌어 쪽 경계가 밀렸습니다. 앞 쪽과 똑같은 행 "
                        f"{duplicates}개를 뺐고, 경계에서 빠진 행이 있을 수 있습니다.",
            }
        if skipped:
            summary["skipped_rows"] = skipped
        hint = "" if repeated else f" {_next_page_hint(paging, next_page)}"
        if total is not None and total > skipped + scanned:
            summary["unscanned_rows"] = total - skipped - scanned
            summary["note"] = f"전체 {total}건 중 {scanned}건({pages}쪽)을 받았습니다.{hint}"
        elif total is None and (not ended or repeated):
            summary["more_possible"] = True
            summary["note"] = f"{pages}쪽 {scanned}건을 받았고 전체 건수를 알리지 않는 API라 더 있을 수 있습니다.{hint}"
        if stopped:
            summary["stopped"] = stopped
        if selection:
            summary["selection"] = selection.describe()
        if first.summary.get("unknown_fields"):
            summary["unknown_fields"] = first.summary["unknown_fields"]
            summary["response_fields"] = first.summary.get("response_fields", [])
        if observed and not rows:
            summary["observed_values"] = observed
        if watched is not None:
            summary["watched_values"] = watched
        _note_wait(summary, waited)
        preview = _preview(data, self.limits.max_preview_chars)
        return PublicApiResult(
            service_id, operation.operation_id, True, first.status, first.content_type,
            data, preview, shrunk or (not rows and len(preview) >= self.limits.max_preview_chars), "", summary, rows,
            waited_seconds=waited,
            summary_rows=summary_rows,
            source_receipts=tuple(source_receipts),
        )
