"""이미 받은 선택을 local CSV로 전달한다. 네트워크·임의 경로 입력은 없다."""
from __future__ import annotations

import atexit
import codecs
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import secrets
import time
from datetime import datetime, timezone

from .. import config
from .call_projection import result_sha256


# 서버가 만드는 CSV의 인코딩. BOM이 붙는 UTF-8이라 엑셀이 한글을 바로 읽는다.
CSV_ENCODING = "utf-8-sig"


def _json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")


def _sha(value) -> str:
    return hashlib.sha256(_json(value)).hexdigest()


def _csv_cell(value) -> tuple[str, bool]:
    if value is None:
        return "", False
    if not isinstance(value, (str, int, float, bool)) or isinstance(value, float) and not math.isfinite(value):
        raise ValueError("중첩 값이나 유한하지 않은 수는 CSV로 전달하지 않습니다. fields로 표 형태의 열을 고르세요.")
    text = str(value)
    start = 0
    while start < len(text) and (text[start].isspace() or ord(text[start]) < 32 or text[start] == "\ufeff"):
        start += 1
    stripped = text[start:]
    dangerous = text.startswith(("\t", "\r", "\n")) or stripped.startswith(("=", "+", "-", "@"))
    # 접두 문자는 manifest에 밝힌다. 선택 지문은 이 처리 전 값에 결속한다.
    return ("'" + text if dangerous else text), dangerous


def _plain(path: Path) -> bool:
    return not path.is_symlink() and not path.is_junction() and (not path.is_file() or path.stat().st_nlink == 1)


class ResultExports:
    def __init__(self):
        self.root = config.result_export_dir().absolute()
        self.generation = secrets.token_hex(8)
        self.entries: dict[str, tuple[dict, str]] = {}
        self.closed = False
        atexit.register(self.close)

    def _directory(self, path: Path) -> None:
        # 기존 링크·junction을 따라 저장소 밖으로 쓰지 않는다.
        for parent in reversed((path, *path.parents)):
            if parent.exists() and not _plain(parent):
                raise ValueError("선택 파일 경로에 링크가 있어 생성하지 않았습니다.")
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not _plain(path) or path.resolve() != path.absolute():
            raise ValueError("선택 파일 저장 경로를 확인하지 못했습니다.")

    def _files(self):
        if not self.root.exists():
            return []
        if not _plain(self.root):
            raise ValueError("선택 파일 보관 폴더가 링크입니다.")
        found = []
        for generation in self.root.iterdir():
            if len(generation.name) != 16 or not all(c in "0123456789abcdef" for c in generation.name):
                continue
            if not _plain(generation) or not generation.is_dir():
                continue
            for scope in generation.iterdir():
                if len(scope.name) != 16 or any(c not in "0123456789abcdef" for c in scope.name):
                    continue
                if not _plain(scope) or not scope.is_dir():
                    continue
                manifests = {path.with_suffix(".json") for path in scope.iterdir() if path.suffix in (".csv", ".json")}
                for manifest in manifests:
                    csv_path = manifest.with_suffix(".csv")
                    if not _plain(manifest) or not _plain(csv_path):
                        continue
                    if len(manifest.stem) != 64 or any(c not in "0123456789abcdef" for c in manifest.stem):
                        continue
                    found.append((manifest, csv_path))
        return found

    @staticmethod
    def _remove(pair):
        for path in pair:
            path.unlink(missing_ok=True)
        try:
            pair[0].parent.rmdir()
            pair[0].parent.parent.rmdir()
        except OSError:
            pass

    def _prune(self, needed: int, reserve: int = 1):
        if needed > config.RESULT_EXPORT_MAX_BYTES or config.RESULT_EXPORT_MAX_FILES < 1:
            raise ValueError("선택 파일의 보관 용량 상한을 넘었습니다. 축약 파일은 만들지 않았습니다.")
        now = time.time()
        entries = []
        for pair in self._files():
            try:
                meta = json.loads(pair[0].read_text(encoding="utf-8"))
                expired = float(meta["expires_at_epoch"]) <= now
                size = sum(path.stat().st_size for path in pair)
            except (OSError, ValueError, KeyError, TypeError):
                expired, size = True, 0
            if expired:
                self._remove(pair)
            else:
                entries.append((pair[0].stat().st_mtime, size, pair))
        entries.sort(key=lambda entry: entry[0])
        while entries and (len(entries) + reserve > config.RESULT_EXPORT_MAX_FILES or
                           sum(entry[1] for entry in entries) + needed > config.RESULT_EXPORT_MAX_BYTES):
            self._remove(entries.pop(0)[2])

    def create(self, result, rows, conditions, scope: str) -> dict:
        if self.closed:
            raise ValueError("조회기가 닫혀 선택 파일을 만들지 않았습니다.")
        receipts = result.source_receipts
        if not receipts or any(not receipt.get("request_sha256") for receipt in receipts):
            raise ValueError("실제 수신 원문·조건의 결속 정보가 없어 선택 파일을 만들지 않았습니다.")
        self._directory(self.root)
        self._prune(0, reserve=0)
        now = time.time()
        expires = min(datetime.fromisoformat(receipt["received_at"]).timestamp() for receipt in receipts)
        expires += config.RESULT_EXPORT_TTL_SECONDS
        if expires <= now:
            raise ValueError("수신 응답의 보관 기간이 만료되어 선택 파일을 만들지 않았습니다.")
        columns = list(rows[0])
        if not all(isinstance(name, str) for name in columns) or any(set(row) != set(columns) for row in rows):
            raise ValueError("열 구성이 일정한 표만 CSV로 전달합니다. fields로 열을 고르세요.")
        digest = result_sha256(rows)
        condition_sha = _sha({"version": 1, "service_id": result.service_id, "operation_id": result.operation_id,
                              "conditions": conditions, "selection": result.summary.get("selection"),
                              "requests": [receipt["request_sha256"] for receipt in receipts]})
        binding = _sha({"scope": scope, "result": digest, "conditions": condition_sha, "sources": receipts})
        prior = self.entries.get(binding)
        if prior:
            meta, manifest_sha = prior
            path = Path(meta["path"])
            if (path.exists() and _plain(path) and _plain(path.parent) and _plain(path.parent.parent) and
                    _plain(path.with_suffix(".json"))):
                saved = path.with_suffix(".json").read_bytes()
                if hashlib.sha256(saved).hexdigest() == manifest_sha:
                    manifest = json.loads(saved)
                    if hashlib.sha256(path.read_bytes()).hexdigest() == manifest["csv_sha256"]:
                        return dict(meta)
            raise ValueError("기존 선택 파일의 지문이 달라 재사용하지 않았습니다.")
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        escaped = []
        for row_index, values in enumerate([columns, *([row[name] for name in columns] for row in rows)]):
            cells = []
            for col_index, value in enumerate(values):
                text, changed = _csv_cell(value)
                cells.append(text)
                if changed:
                    escaped.append([row_index, col_index])
            writer.writerow(cells)
        payload = output.getvalue().encode(CSV_ENCODING)
        partial = bool(result.summary.get("partial_file") or result.summary.get("unscanned_rows") or
                       result.summary.get("more_possible") or result.summary.get("scan_diagnosis") or
                       result.summary.get("not_called_periods") or result.summary.get("skipped_rows") or
                       (result.summary.get("period_counts") or {}).get("failed"))
        directory = self.root / self.generation / binding[:16]
        path = directory / f"{digest}.csv"
        created_at = datetime.now(timezone.utc).isoformat()
        meta = {"path": str(path), "rows": len(rows), "columns": columns, "result_sha256": digest,
                # 이 서버가 쓴 파일의 실제 속성이다. 값은 위 writer와 인코딩 상수에서 읽고 원기관 원파일의 속성이 아니다.
                "format": "csv", "encoding": CSV_ENCODING, "bom": payload.startswith(codecs.BOM_UTF8),
                "delimiter": writer.dialect.delimiter, "line_ending": writer.dialect.lineterminator,
                "bytes": len(payload), "csv_sha256": hashlib.sha256(payload).hexdigest(),
                "column_count": len(columns), "formula_escaped_cells": len(escaped),
                "partial_source": partial, "created_at": created_at,
                "ttl_seconds": config.RESULT_EXPORT_TTL_SECONDS,
                "expires_at": datetime.fromtimestamp(expires, timezone.utc).isoformat(),
                "source_scope": {key: result.summary.get(key) for key in (
                    "scanned_rows", "skipped_rows", "total_count", "unscanned_rows", "pages", "periods", "not_called_periods")},
                "note": ("받은 범위 전체의 선택 결과입니다. 전체 원천은 아닙니다. " if partial else "받은 응답에서 고른 전체 행입니다. ") +
                        "사용자가 전체 목록을 요청하면 파일 경로·행 수·유효시간·partial 여부를 답에 적으세요. 유효시간은 ttl_seconds·expires_at, 수신 범위는 source_scope를 확인하세요. 이 파일은 이번 호출에서 받은 범위만 담으며 다른 호출과 누적 병합하지 않습니다. 표시 창을 모두 넘겨 읽지 마세요."}
        if partial:
            meta["unscanned_rows"] = result.summary.get("unscanned_rows")
        manifest = {**meta, "service_id": result.service_id, "operation_id": result.operation_id,
                    "conditions_sha256": condition_sha, "source_receipts": receipts,
                    "scope_sha256": _sha(scope), "generation": self.generation,
                    "result_basis": "selected_rows_json_ensure_ascii_false_sort_keys_default_str_utf8",
                    "expires_at_epoch": expires,
                    "formula_escape": {"prefix": "'", "cells": escaped, "coordinates": "header=0; data rows from 1; columns from 0"},
                    "scope": {key: result.summary[key] for key in (
                        "scanned_rows", "total_count", "partial_file", "unscanned_rows", "more_possible", "skipped_rows",
                        "pages", "attempted_pages", "scan_diagnosis", "periods", "not_called_periods", "decode_errors") if key in result.summary},
                    "currentness": "unverified"}
        encoded = _json(manifest)
        self._directory(self.root)
        self._prune(len(payload) + len(encoded))
        self._directory(directory)
        made = []
        try:
            for target, content in ((path, payload), (path.with_suffix(".json"), encoded)):
                with target.open("xb") as stream:
                    made.append(target)
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
        except OSError:
            for target in made:
                target.unlink(missing_ok=True)
            try:
                directory.rmdir()
                directory.parent.rmdir()
            except OSError:
                pass
            raise
        self.entries = {key: entry for key, entry in self.entries.items() if Path(entry[0]["path"]).exists()}
        self.entries[binding] = (meta, hashlib.sha256(encoded).hexdigest())
        return dict(meta)

    def close(self):
        for meta, _ in self.entries.values():
            path = Path(meta["path"])
            try:
                if all(_plain(parent) for parent in path.parents):
                    self._remove((path.with_suffix(".json"), path))
            except OSError:
                pass
        self.entries.clear()
        self.closed = True
        atexit.unregister(self.close)
