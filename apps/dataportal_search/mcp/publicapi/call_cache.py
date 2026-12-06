"""성공 응답 재사용과 기관이 명시한 일일 한도 차단."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .models import PublicApiResult
from .selection import RowSelection
from .spec import OperationInfo


def _merged_cache(caches: list[Any]) -> dict | None:
    """여러 쪽·기간 응답의 캐시 표시를 합친다. 응답마다 실제로 받은 시각이 다르므로 가장 이른·늦은 시각과
    캐시에서 꺼낸 응답 수를 함께 낸다. 하나도 캐시가 아니면 None이다. 합친 표시(``responses``)도 다시 합칠 수 있다."""
    responses = hits = 0
    times: list[str] = []
    ttl = None
    for cache in caches:
        if isinstance(cache, dict) and "responses" in cache:
            responses += int(cache["responses"])
            hits += int(cache["hit_responses"])
            times += [cache["fetched_at_earliest"], cache["fetched_at_latest"]]
            ttl = cache.get("ttl_seconds", ttl)
            continue
        responses += 1
        if isinstance(cache, dict) and cache.get("hit"):
            hits += 1
            times.append(str(cache.get("fetched_at")))
            ttl = cache.get("ttl_seconds", ttl)
    if not hits:
        return None
    return {"hit": hits == responses, "hit_responses": hits, "responses": responses,
            "fetched_at_earliest": min(times), "fetched_at_latest": max(times), "ttl_seconds": ttl,
            "note": "캐시에서 꺼낸 응답이 섞여 있습니다. 그 응답은 fetched_at 시각에 받은 값입니다."}


class _CachedReader:
    # -- 네트워크 -----------------------------------------------------------

    def _daily_block(self, service_id: str) -> PublicApiResult | None:
        now = datetime.now(timezone.utc)
        for sid, (until, _) in list(self._daily_blocks.items()):
            if until <= now:
                self._daily_blocks.pop(sid, None)
        entry = self._daily_blocks.get(service_id)
        if entry is None:
            return None
        until, saved = entry
        # 로컬 차단은 이번에 대기하거나 다시 보낸 요청이 아니다.
        summary = {key: value for key, value in saved.summary.items()
                   if key not in ("waited_seconds", "per_second_retries")}
        return replace(saved, waited_seconds=0.0, summary={**summary, "provider_requests": 0,
            "blocked_by": "provider_daily_limit", "retry_at_kst": until.isoformat(),
            "retry_after_seconds": max(0, int((until - now).total_seconds()))})

    def _remember_daily_limit(self, result: PublicApiResult) -> None:
        fields = result.summary.get("provider_result") or {}
        code = str(fields.get("returnReasonCode") or fields.get("resultCode") or "").zfill(2)
        text = " ".join(str(value) for value in fields.values())
        if result.ok or code != "22" or not re.search(r"일일|하루|daily", text, re.IGNORECASE):
            return
        now = datetime.now(timezone(timedelta(hours=9)))
        until = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        result.summary["retry_at_kst"] = until.isoformat()
        result.summary["retry_after_seconds"] = max(0, int((until - now).total_seconds()))
        if len(self._daily_blocks) >= 128:
            self._daily_blocks.pop(next(iter(self._daily_blocks)))
        self._daily_blocks[result.service_id] = (until, result)

    async def _fetch(
        self, service_id: str, operation: OperationInfo, url: str, selection: RowSelection | None = None,
        *, deadline: float | None = None, document_range=None,
    ) -> PublicApiResult:
        from .spec import is_file_download_url
        if is_file_download_url(operation.url):
            from .portal_pdf import PortalPdfReads
            if self._portal_pdf is None:
                self._portal_pdf = PortalPdfReads(self)
            key = self._portal_pdf.key(service_id, operation, url)
            async with self._portal_pdf.lock(key):
                entry = self._portal_pdf.pdf.entries.get(key)
                if (entry is not None and document_range is None and selection
                        and len(selection.match) == 1 and selection.match[0][0].lower() == 'content'):
                    return await self._portal_pdf.read(key, service_id, operation, selection, (None, 5, False))
                if entry is not None and document_range:
                    return await self._portal_pdf.read(key, service_id, operation, selection, document_range)
                if entry is not None and entry.get('full_error'):
                    return self._portal_pdf.failure(key, service_id, operation)
                if (entry is not None and document_range is None and entry['total'] is not None
                        and len(entry['pages']) == entry['total']):
                    return await self._portal_pdf.read(key, service_id, operation, selection, (None, 5, False))
                if document_range:
                    return await self._fetch_uncached(service_id, operation, url, selection, deadline=deadline,
                                                      document_range=document_range)
                return await self._fetch_cached(service_id, operation, url, selection, deadline=deadline)
        return await self._fetch_cached(service_id, operation, url, selection, deadline=deadline)

    async def _fetch_cached(self, service_id, operation, url, selection, *, deadline):
        if self._seoul.handles(operation):
            return await self._seoul.cached(service_id, operation, url, selection, deadline)
        cache = self._response_cache
        if cache is None:
            return await self._fetch_uncached(service_id, operation, url, selection, deadline=deadline)
        parsed = httpx.URL(url)
        canonical = [service_id, operation.operation_id, parsed.scheme, parsed.host, parsed.port, parsed.path,
                     sorted(parsed.params.multi_items())]
        identity = hashlib.sha256(json.dumps(canonical, ensure_ascii=False).encode()).hexdigest()
        async with cache.lock(identity):
            saved = cache.get(identity)
            if saved:
                payload, metadata = saved
                result = self._interpret(service_id, operation, selection=selection, **payload)
                return replace(result, summary={**result.summary, 'provider_requests': 0, 'cache': metadata})
            return await self._fetch_uncached(service_id, operation, url, selection, cache_key=identity, deadline=deadline)
