"""명세 예시의 GET 연산과 파일 문서 도달률을 검증한다. python -m dataportal_search.mcp.probe [report]."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import time
from collections import deque
from datetime import timezone
from pathlib import Path

from .experience import ExperienceStore, FILE_QUOTAS, FILE_READABLE, probe_params, utcnow
from .doc_types import DOC_TYPES
from .publicapi import PublicApiCaller, CallLimits, PublicApiError, resolve_service_key
from .publicapi.models import MissingServiceKeyError
from .publicapi.service_key import resolve_agency_key
from .publicapi.spec import operations_from_detail
from .file_probe import file_metadata, probe_file, sample_file_docs, stratum, unexpected_failure


class ProbeStop(PublicApiError):
    pass


def sample_docs(docs, size):
    """고정 시드의 유형→기관 순환. 입력 카탈로그 순서와 무관하다."""
    def rank(value):
        return hashlib.sha256(("nara-probe-42:" + value).encode()).hexdigest()
    grouped = {}
    for row in docs:
        sid = str(row.get("service_id") or "")
        source = sid.partition(":")[0]
        if source not in DOC_TYPES or not sid.partition(":")[2].isdigit():
            continue
        grouped.setdefault(source, {}).setdefault(str(row.get("provider") or ""), []).append(row)
    queues = {}
    for source, providers in grouped.items():
        queues[source] = deque(deque(sorted(rows, key=lambda r: rank(r["service_id"])))
                               for _, rows in sorted(providers.items(), key=lambda p: rank(p[0])))
    types = deque(sorted(queues, key=rank))
    result = []
    while types and len(result) < size:
        source = types.popleft()
        providers = queues[source]
        rows = providers.popleft()
        result.append(rows.popleft())
        if rows:
            providers.append(rows)
        if providers:
            types.append(source)
    return result


class ProbeBudget:
    def __init__(self, store, maximum, daily=500, rate=30, *, sleep=asyncio.sleep, clock=time.monotonic):
        self.store, self.maximum, self.daily, self.rate = store, maximum, daily, rate
        self.requests, self.last = 0, None
        self.sleep, self.clock = sleep, clock

    async def reserve(self, units=1):
        if type(units) is not int or units < 1:
            raise ValueError("invalid_request_units")
        if self.requests + units > self.maximum:
            raise ProbeStop("max_requests", cause="probe_budget")
        if self.last is not None:
            delay = 60 / self.rate - (self.clock() - self.last)
            if delay > 0:
                await self.sleep(delay)
        day = utcnow().astimezone(timezone.utc).date().isoformat()
        path = self.store.root / "probe-daily.json"
        with self.store.locked():
            try:
                book = json.loads(path.read_bytes())
                if not isinstance(book, dict) or type(book.get("used")) is not int or book["used"] < 0:
                    raise ValueError()
            except FileNotFoundError:
                book = {}
            except (OSError, ValueError, TypeError):
                raise ProbeStop("daily_budget_unreadable", cause="probe_budget") from None
            used = book.get("used", 0) if book.get("day") == day else 0
            if used + units > self.daily:
                raise ProbeStop("daily_budget", cause="probe_budget")
            # 실제 전송 직전에 차감한다. 중단·타임아웃도 무료 재요청으로 만들지 않는다.
            self.store.write(path, {"day": day, "used": used + units})
        self.requests += units
        self.last = self.clock() + (units - 1) * 60 / self.rate


class SearchHTTP:
    async def request(self, method, path):
        from .server import _request
        return await _request(method, path)

    async def detail(self, sid):
        from urllib.parse import quote
        return await self.request("GET", "/services/" + quote(sid, safe=""))


class FilesHTTP:
    async def request(self, method, path, **kwargs):
        from .server import _files_request, LocalTableMissing
        try:
            return await _files_request(method, path, **kwargs)
        except LocalTableMissing:
            return {"tables": [], "diagnosis": {"cause": "no_download"}}


async def run(args, *, search=None, files=None, store=None, caller_factory=PublicApiCaller, budget=None):
    search, store = search or SearchHTTP(), store or ExperienceStore()
    budget = budget or ProbeBudget(store, args.max_requests, args.daily_budget, args.requests_per_minute)
    docs = (await search.request("GET", "/catalog")).get("docs", [])
    if args.service_ids_file:
        selected = set(args.service_ids_file.read_text(encoding="utf-8-sig").split())
        docs = [d for d in docs if d.get("service_id") in selected]
        if selected - {d.get("service_id") for d in docs}:
            raise ValueError("service_ids_not_in_catalog")
    if args.doc_type:
        docs = [d for d in docs if d.get("service_id", "").partition(":")[0] in args.doc_type]
    only_files = all(d.get("service_id", "").startswith("fileData_csv:") for d in docs) and (bool(docs) or set(args.doc_type or []) == {"fileData_csv"})
    if args.stratify and not only_files:
        raise ValueError("stratify_requires_fileData_csv")
    population_strata = []
    if only_files:
        if args.stratify:
            enriched = []
            for doc in docs:
                try:
                    detail = await search.detail(doc["service_id"])
                    enriched.append({**doc, "file_info": file_metadata(detail)})
                except Exception as exc:
                    if isinstance(exc, PublicApiError) and exc.cause == "probe_budget":
                        raise
                    enriched.append({**doc, "file_info": {}})
            docs = enriched
            from collections import Counter
            population_strata = [{"delivery": d, "extension": e, "documents": n}
                                 for (d, e), n in sorted(Counter(stratum(doc) for doc in docs).items())]
        size = min(args.sample or len(docs), args.limit or len(docs))
        docs = sample_file_docs(docs, size, seed=args.seed, stratify=args.stratify)
    else:
        docs = sample_docs(docs, args.sample) if args.sample else sorted(docs, key=lambda d: d.get("service_id", ""))
    if args.limit:
        docs = docs[:args.limit]
    summary = {"requests": 0, "checked": 0, "skipped_recent": 0, "preflight_rejected": 0,
               "preflight_causes": {}, "authorization_checks": 0, "stop": "complete", "file_outcomes": {},
               "selected_documents": len(docs), "file_checked": 0, "file_readable": 0,
               "seed": args.seed, "stratified": args.stratify, "population_strata": population_strata}
    consecutive = 0
    # 기존 로더만 사용하며 값은 출력·저장하지 않는다.
    key, key_loaded = None, False
    for doc in docs:
        sid = doc["service_id"]
        if sid.startswith("fileData_csv:"):
            previous = store.read_file(sid)
            if previous and previous["last_outcome"] not in FILE_QUOTAS and store.recent(previous, args.max_age_days):
                summary["skipped_recent"] += 1
                continue
            start = budget.requests
            try:
                detail = await search.detail(sid)
                observation = await probe_file(sid, detail, search=search, files=files or FilesHTTP(), budget=budget, caller_factory=caller_factory)
            except Exception as exc:
                if isinstance(exc, PublicApiError) and exc.cause == "probe_budget":
                    summary.update(stop=str(exc), requests=budget.requests)
                    return summary
                observation = {**file_metadata(doc), **unexpected_failure(exc, budget.requests - start)}
            store.record_file(sid, observation)
            classification = observation["last_outcome"]
            summary["file_outcomes"][classification] = summary["file_outcomes"].get(classification, 0) + 1
            summary["checked"] += 1
            summary["file_checked"] += 1
            summary["file_readable"] += int(classification in FILE_READABLE)
            summary["requests"] = budget.requests
            if classification in FILE_QUOTAS:
                summary["stop"] = classification
                return summary
            consecutive = consecutive + 1 if classification in {"provider", "timeout"} else 0
            if consecutive >= 10:
                summary["stop"] = "consecutive_transport_failures"
                return summary
            continue
        operations = operations_from_detail(await search.detail(sid))
        if not args.all_operations:
            operations = operations[:1]
        for operation in operations:
            if store.recent(store.read(sid, operation.operation_id), args.max_age_days):
                summary["skipped_recent"] += 1
                continue
            if budget.requests >= args.max_requests:
                summary.update(stop="max_requests", requests=budget.requests)
                return summary
            params, missing = probe_params(operation)
            mode = "authorization" if missing else "examples"
            if not key_loaded:
                key, key_loaded = resolve_service_key(), True
            caller = caller_factory(search, key, experience=store, probe_mode=mode, before_request=budget.reserve,
                                    agency_key_resolver=resolve_agency_key,
                                    limits=CallLimits(calls_per_minute=args.requests_per_minute))
            try:
                result = await caller.call(sid, operation.operation_id, params, max_pages=1)
            except ProbeStop as exc:
                summary.update(stop=str(exc), requests=budget.requests)
                return summary
            except PublicApiError as exc:
                summary["preflight_rejected"] += 1
                cause = "configuration" if isinstance(exc, MissingServiceKeyError) else exc.cause
                summary["preflight_causes"][cause] = summary["preflight_causes"].get(cause, 0) + 1
                continue
            finally:
                await caller.aclose()
            sent = result.summary.get("provider_requests", 0)
            if sent:
                summary["checked"] += 1
                summary["authorization_checks"] += int(missing)
                # 상태 0은 기존 전송기의 타임아웃/연결 실패 결과다. 기관의 4xx·5xx와 구별한다.
                consecutive = consecutive + 1 if not result.ok and result.status == 0 else 0
            if consecutive >= 10:
                summary.update(stop="consecutive_transport_failures", requests=budget.requests)
                return summary
    summary["requests"] = budget.requests
    return summary


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", nargs="?", choices=("report", "run"), default="run")
    p.add_argument("--doc-type", nargs="+", choices=("openapi_new", "openapi_old", "openapi_link", "standard", "fileData_api", "fileData_csv"))
    p.add_argument("--limit", type=int)
    p.add_argument("--sample", type=int)
    p.add_argument("--seed", type=int, default=42, help="파일 표본의 고정 시드(기본 42)")
    p.add_argument("--stratify", action="store_true", help="fileData_csv 제공형태×확장자 비례 층화(전체 상세 메타데이터 조회)")
    p.add_argument("--service-ids-file", type=Path)
    p.add_argument("--all-operations", action="store_true")
    p.add_argument("--max-requests", type=int)
    p.add_argument("--daily-budget", type=int, default=500)
    p.add_argument("--requests-per-minute", type=int, default=30)
    p.add_argument("--max-age-days", type=float, default=30)
    return p


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    if args.command == "report":
        print(json.dumps(ExperienceStore().report(), ensure_ascii=False))
        return 0
    if (args.max_requests is None or args.max_requests < 0 or args.daily_budget <= 0
            or not 1 <= args.requests_per_minute <= 30 or not math.isfinite(args.max_age_days) or args.max_age_days < 0
            or any(n is not None and n <= 0 for n in (args.limit, args.sample))):
        p.error("--max-requests 필수; 예산·표본은 양수, 분당 상한은 1~30")
    try:
        result = asyncio.run(run(args))
    except (ValueError, OSError, RuntimeError):
        print('{"error":"probe_unavailable"}')
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return int(result["stop"] not in {"complete", "max_requests"})


if __name__ == "__main__":
    raise SystemExit(main())
