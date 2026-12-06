"""파일 문서 도달 조사. 사용자와 같은 파일 준비 HTTP·본문 조회 경로만 쓴다."""
from __future__ import annotations

import hashlib
import sys
from collections import defaultdict
from urllib.parse import quote

from .call_diagnostics import diagnose
from .experience import FILE_OUTCOMES
from .file_projection import prepare_body
from .publicapi import PublicApiError
from .publicapi.selection import RowSelection
from .publicapi.spec import TABULAR_EXTENSIONS, file_info, is_file_download_url, operations_from_detail

TABLE_EXTENSIONS = frozenset({"CSV", "TSV", "XLSX", "ZIP"})
TEXT_EXTENSIONS = frozenset({"PDF", "HWPX", "DOCX", "ODT", "PPTX", "HWP"})
ROW_EXTENSIONS = TABULAR_EXTENSIONS - TABLE_EXTENSIONS


def unexpected_failure(exc, units=0):
    # 오류 문장·인자에는 URL·키가 섞일 수 있으므로 종류만 남긴다.
    return {"last_outcome": "timeout" if isinstance(exc, TimeoutError) else "provider",
            "cause": "exception:" + type(exc).__name__, "request_units": units}


def file_metadata(detail):
    info = file_info(detail)
    return {"delivery": info.get("delivery", "unknown"), "extension": info.get("extension") or "UNKNOWN"}


def stratum(row):
    info = file_metadata(row)
    return info["delivery"], info["extension"]


def sample_file_docs(docs, size, *, seed=42, stratify=False):
    """기본은 해시 순서의 단순 무작위, 층화는 비례 배분 뒤 최대 나머지 방식이다."""
    def rank(value):
        return hashlib.sha256((f"nara-file-probe-{seed}:" + value).encode()).hexdigest()
    unique = {row["service_id"]: row for row in docs
              if str(row.get("service_id", "")).startswith("fileData_csv:") and row["service_id"].partition(":")[2].isdigit()}
    ordered = sorted(unique.values(), key=lambda r: rank(r["service_id"]))
    size = min(size, len(ordered))
    if not stratify or not size:
        return ordered[:size]
    groups = defaultdict(list)
    for row in ordered:
        groups[stratum(row)].append(row)
    quotas = {key: size * len(rows) // len(ordered) for key, rows in groups.items()}
    missing = size - sum(quotas.values())
    remainders = sorted(groups, key=lambda key: (-(size * len(groups[key]) % len(ordered)), rank(str(key))))
    for key in remainders[:missing]:
        quotas[key] += 1
    selected = [row for key, rows in groups.items() for row in rows[:quotas[key]]]
    return sorted(selected, key=lambda row: rank(row["service_id"]))


def preparation_failure(payload):
    diagnosis = payload.get("diagnosis") or {}
    cause = diagnosis.get("cause")
    cause = cause if isinstance(cause, str) else "unknown"
    if cause == "read_failed" and str(diagnosis.get("message", "")).startswith("ZIP에서 읽을 수 있는 표가 없습니다."):
        return {"last_outcome": "zip_no_tables", "cause": cause}
    classification = {"download_timeout": "timeout", "no_file_download": "no_download", "no_document": "no_download",
                      "parse": "read_failed", "file_encoding": "read_failed", "file_format": "read_failed",
                      "unsupported": "read_failed", "zip_invalid": "read_failed", "zip_entries": "read_failed"}.get(cause, cause)
    if classification not in FILE_OUTCOMES:
        classification = "provider"
    return {"last_outcome": classification, "cause": cause}


def table_observation(payload):
    tables = payload.get("tables") or []
    if not tables:
        return None
    if any(not isinstance(t, dict) or type(t.get("rows")) is not int or t["rows"] < 0 for t in tables):
        return {"last_outcome": "read_failed", "cause": "read_failed"}
    return {"last_outcome": "table", "cause": "table", "table_count": len(tables),
            "row_count": sum(t["rows"] for t in tables), "partial": bool(payload.get("unavailable")) or any(t.get("dropped_rows") for t in tables),
            "newly_fetched": payload.get("newly_fetched") is True}


async def read_tables(files, sid, payload):
    observation = table_observation(payload)
    if not observation or observation["last_outcome"] != "table":
        return observation
    good = rows = 0
    partial = observation["partial"]
    for table in payload["tables"]:
        try:
            result = await files.request("POST", "/services/" + quote(sid, safe=":") + "/tables/" + quote(str(table.get("table") or ""), safe="") + "/query",
                                         json={"aggregates": [{"fn": "count"}], "limit": 1})
            count = result["rows"][0][0]
            if result.get("columns") != ["count"] or result.get("ok") is False or type(count) is not int or count < 0:
                raise ValueError("invalid_table_count")
            good += 1
            rows += count
        except (OSError, ValueError, RuntimeError, LookupError, TypeError, KeyError, IndexError):
            partial = True
    if not good:
        return {"last_outcome": "read_failed", "cause": "read_failed"}
    return {**observation, "table_count": good, "row_count": rows, "partial": partial}


async def probe_file(sid, detail, *, search, files, budget, caller_factory):
    metadata = file_metadata(detail)
    start = budget.requests
    if caller_factory is None:
        return await _probe_portal(sid, detail, search=search, files=files, budget=budget, caller=None)
    from .publicapi.service_key import resolve_agency_key
    class DocumentSearch:
        async def detail(self, service_id):
            return detail if service_id == sid else await search.detail(service_id)
    caller = caller_factory(DocumentSearch(), None, record_experience=False, before_request=budget.reserve,
                            agency_key_resolver=resolve_agency_key)
    try:
        operations, diagnosis = await caller.operation_listing(sid)
        agency = [o for o in operations if not is_file_download_url(o.url)]
        if diagnosis and diagnosis.get("cause") in {"agency_key", "limit", "provider", "timeout", "spec_parse"}:
            return {**metadata, **preparation_failure({"diagnosis": diagnosis}), "request_units": budget.requests - start}
        if agency:
            ready = [o for o in agency if not any(p.get("required") and p.get("default") in (None, "") for p in o.params)]
            if not ready:
                return {**metadata, "last_outcome": "needs_input", "cause": "needs_input", "request_units": budget.requests - start}
            op = ready[0]
            params = {p["name"]: str(p["default"]) for p in op.params if p.get("default") not in (None, "")}
            result = await caller.call(sid, op.operation_id, params, RowSelection(), max_pages=1)
            observation = ({"last_outcome": "agency_api", "cause": "agency_api", "row_count": len(result.rows),
                            "partial": bool(result.summary.get("unscanned_rows") or result.summary.get("more_possible"))}
                           if result.ok and result.rows else preparation_failure({"diagnosis": {
                               "cause": result.summary.get("failure_cause") or "no_data"}}))
            return {**metadata, **observation, "request_units": budget.requests - start}
        # 명세가 없으면 저장된 포털 연산만 쓴다. 동적 목록을 다시 받지 않는다.
        async def listing(service_id):
            return operations_from_detail(detail), None
        caller.operation_listing = listing
        observation = await _probe_portal(sid, detail, search=search, files=files, budget=budget, caller=caller)
        observation["request_units"] = budget.requests - start
        if diagnosis and diagnosis.get("cause") in {"no_data", "no_spec"}:
            observation["cause"] = diagnosis["cause"]
        return observation
    except PublicApiError as exc:
        if exc.cause == "probe_budget":
            raise
        return {**metadata, **preparation_failure({"diagnosis": {"cause": exc.cause}}), "request_units": budget.requests - start}
    except Exception as exc:
        return {**metadata, **unexpected_failure(exc, budget.requests - start)}
    finally:
        pending = sys.exception() is not None
        try:
            await caller.aclose()
        except Exception:
            if not pending:
                raise


async def _probe_portal(sid, detail, *, search, files, budget, caller):
    """준비 요청은 내려받기 후보 수만큼 보수적으로 예약한다. 본문 GET은 전송 콜백에서 센다."""
    metadata = file_metadata(detail)
    extension = metadata["extension"]
    if extension not in TABLE_EXTENSIONS | TEXT_EXTENSIONS | ROW_EXTENSIONS:
        return {**metadata, "last_outcome": "unsupported", "cause": "unsupported", "request_units": 0}
    operations = [o for o in operations_from_detail(detail) if is_file_download_url(o.url)]
    start = budget.requests
    if extension in TABLE_EXTENSIONS:
        base = "/services/" + quote(sid, safe=":")
        try:
            listing = await files.request("GET", base + "/tables")
            if observation := await read_tables(files, sid, listing):
                return {**metadata, **observation, "request_units": 0}
            if operations:
                # 여러 파일을 받는 문서가 단일 준비 HTTP로 예산을 우회하지 못한다.
                cost = len({operation.url for operation in operations})
                await budget.reserve(cost)
                prepared = await files.request("POST", base + "/prepare", json=prepare_body(detail), timeout=None)
                observation = await read_tables(files, sid, prepared)
                if observation:
                    return {**metadata, **observation, "request_units": budget.requests - start}
                failure = preparation_failure(prepared)
                if extension != "XLSX" or failure["last_outcome"] != "read_failed":
                    return {**metadata, **failure, "request_units": budget.requests - start}
            else:
                return {**metadata, "last_outcome": "no_download", "cause": "no_download", "request_units": 0}
        except PublicApiError as exc:
            if exc.cause == "probe_budget":
                raise
            return {**metadata, "last_outcome": "provider", "cause": exc.cause, "request_units": budget.requests - start}
        except Exception as exc:
            return {**metadata, **unexpected_failure(exc, budget.requests - start)}
    if not operations:
        return {**metadata, "last_outcome": "no_download", "cause": "no_download", "request_units": budget.requests - start}
    operation = operations[0]
    try:
        result = await caller.call(sid, operation.operation_id, {}, RowSelection() if extension in ROW_EXTENSIONS else
                                   RowSelection.build(None, ["content"]), max_pages=1)
        document = result.summary.get("document") or {}
        content = result.rows[0].get("content") if len(result.rows) == 1 else None
        if extension in ROW_EXTENSIONS and result.ok and result.rows:
            observation = {"last_outcome": "table", "cause": "table", "row_count": len(result.rows),
                           "partial": bool(result.summary.get("partial_file") or result.summary.get("unscanned_rows"))}
        elif result.ok and isinstance(content, str) and content.strip():
            observation = {"last_outcome": "text", "cause": "text", "char_count": len(content),
                           "partial": bool(document.get("partial") or result.summary.get("partial_file"))}
        else:
            diagnosis = diagnose(result, operation=operation) or {}
            cause = ("agency_download" if diagnosis.get("cause") == "agency_download" else
                     result.summary.get("failure_cause") or diagnosis.get("cause") or "read_failed")
            observation = preparation_failure({"diagnosis": {"cause": cause}})
            observation["document_status"] = document.get("status", "")
            if observation["last_outcome"] not in {"agency_download", "empty_file", "too_large", "timeout", "no_download", "provider"}:
                observation["last_outcome"] = "read_failed"
        return {**metadata, **observation, "request_units": budget.requests - start}
    except PublicApiError as exc:
        if exc.cause == "probe_budget":
            raise
        return {**metadata, "last_outcome": "timeout" if exc.cause == "timeout" else "provider", "cause": exc.cause, "request_units": budget.requests - start}
    except Exception as exc:
        return {**metadata, **unexpected_failure(exc, budget.requests - start)}
