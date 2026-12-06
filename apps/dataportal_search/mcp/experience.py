"""연산별 호출 관측. 사용자 인자 값·응답 값·URL·키는 저장하지 않는다."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path

from .. import config
from .call_diagnostics import diagnose, REGISTRATION_ERROR
from .doc_types import DOC_TYPES
from .publicapi.spec import is_key_param

_LOCK = threading.RLock()
_NAME = re.compile(r"[\w.\[\]@#:-]{1,128}\Z", re.UNICODE)
OUTCOMES = frozenset({"success", "empty", "registration_required", "agency_key", "provider", "timeout", "request", "parse"})
FILE_READABLE = frozenset({"table", "text", "agency_api"})
FILE_QUOTAS = frozenset({"daily_requests", "daily_bytes"})
FILE_OUTCOMES = FILE_READABLE | FILE_QUOTAS | frozenset({"needs_input", "agency_key", "limit", "no_data", "spec_parse", "agency_download", "empty_file", "read_failed", "zip_no_tables", "too_large", "unsupported", "no_download", "provider", "timeout"})
FILE_CAUSES = FILE_OUTCOMES | frozenset({"download_failed", "download_timeout", "robots_denied", "robots_unavailable", "parse", "file_encoding", "file_format", "no_file_download", "no_spec", "zip_entries", "zip_invalid", "cache_full", "no_document", "no_local_table", "request", "configuration", "unknown"})
FILE_COUNTS = ("table_count", "row_count", "char_count", "request_units", "success_count", "failure_count")
FILE_DOCUMENT_STATUSES = frozenset({"", "encrypted", "protected", "no_text", "timeout", "size_limit", "unpacked_limit", "entries_limit", "depth_limit", "text_limit", "pages_limit", "xml_declaration", "unsupported_zip", "unsupported_ole", "invalid_document"})


def valid_file_cause(value):
    return isinstance(value, str) and (value in FILE_CAUSES or bool(re.fullmatch(r"exception:[A-Za-z_][A-Za-z0-9_]{0,63}", value)))


def utcnow():
    return datetime.now(timezone.utc)


def safe_name(name):
    return (isinstance(name, str) and bool(_NAME.fullmatch(name)) and not is_key_param(name)
            and not name.lower().endswith(("token", "password", "secret"))
            and name.lower() not in {"url", "authorization", "headers", "endpoint"})


def names(values):
    return sorted({n for n in values if safe_name(n)})[:64]


def field_names(values):
    return sorted({n for n in values if isinstance(n, str) and n.strip() and len(n) <= 128
                   and n.isprintable() and "://" not in n})[:64]


def outcome(result, operation=None):
    """진단의 cause·기존 인증 차단/파싱 신호만 사용한다. 오류 문자열은 재판정하지 않는다."""
    # call_projection.project_call의 기존 활용신청 판정을 그대로 따른다.
    if ((REGISTRATION_ERROR in str(result.error or "") or REGISTRATION_ERROR in str(result.preview or ""))
            and not result.summary.get("agency_key_refused")):
        return "registration_required"
    cause = (diagnose(result, operation=operation) or {}).get("cause")
    cause = result.summary.get("failure_cause") or cause
    if cause in {"registration", "registration_required"}:
        return "registration_required"
    if cause == "agency_key":
        return "agency_key"
    if cause == "timeout":
        return "timeout"
    if cause in {"parse", "file_encoding", "file_format", "too_large"} or result.summary.get("row_structure"):
        return "parse"
    if cause in {"request", "period_limit", "page_size", "key_missing", "access", "limit", "empty_body"}:
        return "request"
    if result.ok and cause in {None, "no_match", "past_last_page", "empty", "no_data"}:
        return "success" if result.summary.get("scanned_rows", result.summary.get("rows", len(result.rows))) else "empty"
    if cause in {"no_data", "empty"}:
        return "empty"
    return "provider"


def probe_params(operation):
    """명세 예시·기본값과 Search의 제어 역할만 쓴다. 빠진 필수 값은 추측하지 않는다."""
    values, controls, missing = {}, {}, []
    for row in operation.params:
        name, semantic = row["name"], row.get("semantic") or {}
        if not safe_name(name):
            continue
        kind, role = semantic.get("kind"), semantic.get("role")
        if kind == "paging" and role in {"page", "size", "row_start", "row_end", "offset"}:
            controls[name] = "0" if role == "offset" else "1"
        elif kind == "format":
            controls[name] = "json"
        value = row.get("example") if row.get("example") not in (None, "") else row.get("default")
        if name in controls:
            values[name] = controls[name]
        elif row.get("required"):
            if isinstance(value, (str, int, float)) and str(value).strip() and len(str(value)) <= 256 and "://" not in str(value):
                values[name] = str(value)
            else:
                missing.append(name)
    return (controls if missing else values), bool(missing)


class ExperienceStore:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else config.experience_dir()

    def _path(self, sid, operation):
        source, sep, api_id = sid.partition(":")
        if source not in DOC_TYPES or not sep or not api_id.isdigit() or not operation or len(operation) > 256:
            raise ValueError("invalid_operation_identity")
        return self.root / "operations" / (hashlib.sha256((sid + "\0" + operation).encode()).hexdigest() + ".json")

    @contextmanager
    def locked(self):
        # CLI와 MCP가 동시에 갱신해도 횟수와 일일 비용이 유실되지 않게 한다.
        with _LOCK:
            self.root.mkdir(parents=True, exist_ok=True)
            with (self.root / ".lock").open("a+b") as stream:
                if os.name == "nt":
                    import msvcrt
                    stream.seek(0)
                    if not stream.read(1):
                        stream.write(b"0")
                        stream.flush()
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    if os.name == "nt":
                        stream.seek(0)
                        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(stream, fcntl.LOCK_UN)

    @staticmethod
    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def read(self, sid, operation):
        try:
            row = json.loads(self._path(sid, operation).read_bytes())
            if (row["version"] != 1 or row["service_id"] != sid or row["operation_id"] != operation
                    or row["last_outcome"] not in OUTCOMES
                    or any(type(row[n]) is not int or row[n] < 0 for n in ("success_count", "failure_count", "received_rows"))):
                return None
            if datetime.fromisoformat(row["last_at"]).tzinfo is None:
                return None
            for name in ("success_param_names", "successful_omissions", "response_fields"):
                narrow = field_names if name == "response_fields" else names
                if not isinstance(row.get(name), list) or narrow(row[name]) != sorted(set(row[name])):
                    return None
            examples = row.get("verified_examples")
            if (not isinstance(examples, dict) or len(examples) > 64
                    or any(not safe_name(k) or not isinstance(v, str) or len(v) > 256 or "://" in v for k, v in examples.items())):
                return None
            if row.get("last_success_at") is not None and datetime.fromisoformat(row["last_success_at"]).tzinfo is None:
                return None
            if (row.get("probe_mode", "user") not in {"user", "examples", "authorization"}
                    or row.get("authorization", "unknown") not in {"unknown", "accepted", "registration_required"}):
                return None
            return {k: row[k] for k in ("version", "service_id", "operation_id", "last_at", "last_outcome", "last_success_at",
                                       "success_count", "failure_count", "received_rows", "response_fields", "success_param_names",
                                       "successful_omissions", "verified_examples", "probe_mode", "authorization") if k in row}
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def recent(self, row, days=30):
        return bool(row and utcnow() - datetime.fromisoformat(row["last_at"]) < timedelta(days=days))

    def _file_path(self, sid):
        if not isinstance(sid, str) or not sid.startswith("fileData_csv:") or not sid.partition(":")[2].isdigit():
            raise ValueError("invalid_file_identity")
        return self.root / "files" / (hashlib.sha256(sid.encode()).hexdigest() + ".json")

    def read_file(self, sid):
        try:
            row = json.loads(self._file_path(sid).read_bytes())
            if (row["version"] != 1 or row["service_id"] != sid or row["last_outcome"] not in FILE_OUTCOMES
                    or not valid_file_cause(row["cause"]) or row["delivery"] not in {"portal", "agency", "unknown"}
                    or row["document_status"] not in FILE_DOCUMENT_STATUSES
                    or not isinstance(row["extension"], str) or not re.fullmatch(r"[A-Z0-9]{1,10}", row["extension"])
                    or datetime.fromisoformat(row["last_at"]).tzinfo is None
                    or any(type(row[n]) is not int or row[n] < 0 for n in FILE_COUNTS)
                    or any(type(row[n]) is not bool for n in ("partial", "newly_fetched"))):
                return None
            keys = ("version", "service_id", "last_at", "last_outcome", "cause", "document_status", "delivery", "extension", "partial", "newly_fetched", *FILE_COUNTS)
            return {k: row[k] for k in keys}
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def record_file(self, sid, observation):
        classification = observation.get("last_outcome")
        if classification not in FILE_OUTCOMES:
            raise ValueError("invalid_file_outcome")
        with self.locked():
            previous = self.read_file(sid) or {"success_count": 0, "failure_count": 0}
            extension = str(observation.get("extension") or "UNKNOWN").upper()
            row = {"version": 1, "service_id": sid, "last_at": utcnow().isoformat(), "last_outcome": classification,
                   "cause": observation.get("cause") if valid_file_cause(observation.get("cause")) else "unknown",
                   "document_status": observation.get("document_status") if observation.get("document_status") in FILE_DOCUMENT_STATUSES else "",
                   "delivery": observation.get("delivery") if observation.get("delivery") in {"portal", "agency"} else "unknown",
                   "extension": extension if re.fullmatch(r"[A-Z0-9]{1,10}", extension) else "UNKNOWN",
                   "partial": observation.get("partial") is True, "newly_fetched": observation.get("newly_fetched") is True,
                   "success_count": previous["success_count"], "failure_count": previous["failure_count"]}
            row.update({name: observation.get(name) if type(observation.get(name)) is int and observation[name] >= 0 else 0
                        for name in FILE_COUNTS[:4]})
            row["success_count" if classification in FILE_READABLE else "failure_count"] += 1
            self.write(self._file_path(sid), row)

    def file_report(self):
        rows, groups = [], {}
        for path in sorted((self.root / "files").glob("*.json")):
            try:
                sid = json.loads(path.read_bytes())["service_id"]
                row = self.read_file(sid) if path == self._file_path(sid) else None
            except (OSError, ValueError, TypeError, KeyError):
                continue
            if row:
                rows.append(row)
                groups.setdefault((row["delivery"], row["extension"]), []).append(row)
        def counts(values):
            outcomes = Counter(r["last_outcome"] for r in values)
            blocked = sum(outcomes[k] for k in FILE_QUOTAS)
            assessed = len(values) - blocked
            readable = sum(outcomes[k] for k in FILE_READABLE)
            partial = sum(r["partial"] and r["last_outcome"] in FILE_READABLE for r in values)
            return {"documents": len(values), "assessed": assessed, "blocked": blocked, "readable": readable, "partial": partial,
                    "readable_ratio": readable / assessed if assessed else None,
                    "full_readable_ratio": (readable - partial) / assessed if assessed else None,
                    "outcomes": dict(outcomes), "causes": dict(Counter(r["cause"] for r in values)),
                    "document_statuses": dict(Counter(r["document_status"] for r in values if r["document_status"]))}
        return {**counts(rows), "strata": [{"delivery": delivery, "extension": extension, **counts(values)}
                                           for (delivery, extension), values in sorted(groups.items())]}

    def record(self, result, operation, sent, *, mode=None):
        if not result.summary.get("provider_requests"):
            return
        classification = outcome(result, operation)
        success = classification in {"success", "empty"}
        params = names(n for n, v in sent.items() if str(v).strip())
        fields = field_names(result.observed_fields or result.summary.get("response_fields") or
                             (n for row in result.rows if isinstance(row, dict) for n in row))
        timestamp = utcnow().isoformat()
        with self.locked():
            row = self.read(result.service_id, operation.operation_id) or {
                "version": 1, "service_id": result.service_id, "operation_id": operation.operation_id,
                "success_count": 0, "failure_count": 0, "last_success_at": None,
                "success_param_names": [], "successful_omissions": [], "verified_examples": {}}
            row.update(last_at=timestamp, last_outcome=classification, received_rows=max(0, int(result.summary.get("scanned_rows", result.summary.get("rows", len(result.rows))) or 0)),
                       response_fields=fields, probe_mode=mode or "user")
            row["success_count" if success else "failure_count"] += 1
            if mode == "authorization":
                row["authorization"] = "registration_required" if classification == "registration_required" else (
                    "accepted" if success or classification == "request" else "unknown")
            if success:
                row.update(last_success_at=timestamp, success_param_names=params)
                omissions = [p["name"] for p in operation.params if p.get("required") and not str(sent.get(p["name"], "")).strip()]
                row["successful_omissions"] = names([*row.get("successful_omissions", []), *omissions])
                expected, missing = probe_params(operation)
                if mode == "examples" and not missing and sent == expected:
                    row["verified_examples"] = {n: v for n, v in expected.items() if safe_name(n)}
            self.write(self._path(result.service_id, operation.operation_id), row)

    def summary(self, sid, operation):
        row = self.read(sid, operation.operation_id)
        if row is None:
            return None
        state = "unknown" if not self.recent(row) else "verified" if row["last_outcome"] in {"success", "empty"} else "failing"
        result = {"status": state, "last_success_at": row.get("last_success_at"),
                  "undocumented_response_fields": len(set(field_names(row.get("response_fields", []))) - operation.response_fields)}
        examples = row.get("verified_examples")
        if isinstance(examples, dict) and examples:
            # 예시가 바뀐 명세·연산에는 오래된 검증 예시를 전달하지 않는다.
            expected, missing = probe_params(operation)
            if not missing and examples == expected:
                result["verified_examples"] = examples
        return result

    def report(self):
        outcomes, types, modes, authorization = Counter(), {}, Counter(), Counter()
        for path in sorted((self.root / "operations").glob("*.json")):
            try:
                identity = json.loads(path.read_bytes())
                row = self.read(identity["service_id"], identity["operation_id"])
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if row:
                result = row["last_outcome"]
                outcomes[result] += 1
                source = row["service_id"].partition(":")[0]
                types.setdefault(source, Counter())[result] += 1
                modes[row.get("probe_mode", "user")] += 1
                if row.get("probe_mode") == "authorization":
                    authorization[row.get("authorization", "unknown")] += 1
        return {"operations": sum(outcomes.values()), "outcomes": dict(outcomes),
                "doc_types": {k: dict(v) for k, v in types.items()}, "modes": dict(modes),
                "authorization": dict(authorization), "files": self.file_report()}


def attach_experience(sid, projected, operations):
    store, by_id = ExperienceStore(), {op.operation_id: op for op in operations}
    for row in projected:
        op = by_id.get(row.get("operation_id"))
        if op:
            value = store.summary(sid, op)
            if value:
                row["experience"] = value


def all_unregistered(sid, operations):
    store = ExperienceStore()
    return bool(operations) and all(store.recent(row := store.read(sid, op.operation_id))
                                    and row["last_outcome"] == "registration_required" for op in operations)
