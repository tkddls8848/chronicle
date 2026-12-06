"""출력값 이름 -> 그 값을 응답으로 내는 연산(문서 전체) 색인.

필수 인자(승강기 번호·단지 코드·보호구역 관리번호)의 값이 같은 문서에 없고 다른 문서의 목록 연산에서만
나올 때, 상세의 연산 요약이 그 문서를 가리키게 하려고 쓴다. 판단(어느 후보가 맞는가)은
``semantics.rank_document_providers``가 하고, 여기는 원문을 읽어 후보를 모으기만 한다.

결과를 ``STORAGE_DIR/field_providers.sqlite3``에 문서 목록 서명과 함께 저장한다.
빌드·기동 warm에서 서명을 확인하고 갱신한다. 상세는 저장본만 읽고 없으면 빈 후보를 낸다.
warm 중에는 health.warming으로 준비 상태를 알린다. 따로 만들려면
``python -m backend.catalog.field_providers``.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..core import config
from ..core.metadata_store import ReadDatabase, writer, encode
from ..core.service_id import to_canonical
from .semantics import callable_kind, normalize, param_semantic
from .source_inventory import build_flat_file_index, source_of

FORMAT_VERSION = 5
# 전체 문서의 이 비율보다 많은 문서가 내는 이름은 포털 공통 틀이다(relations 배치와 같은 기준).
BOILERPLATE_RATIO = 0.01
BOILERPLATE_MIN = 20
_ENVELOPE = frozenset({"resultcode", "resultmsg", "totalcount", "numofrows", "pageno", "errormsg", "reqno"})
_build_lock = threading.Lock()


def _path() -> Path:
    return config.STORAGE_DIR / "field_providers.sqlite3"


def _signature(files: dict[str, Path]) -> str:
    digest = hashlib.sha256(f"v{FORMAT_VERSION}".encode())
    for api_id, path in sorted(files.items()):
        try:
            stat = path.stat()
        except OSError:
            return ""
        digest.update(f"{api_id}\x1f{stat.st_mtime_ns}\x1f{stat.st_size}\x1e".encode("utf-8"))
    return digest.hexdigest()


def _document_rows(service_id: str, doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """이 문서가 내는 이름 -> 대표 연산 하나. 그 값을 필수로 받는 연산은 출발점이 아니라 뺀다."""
    info = doc.get("info") if isinstance(doc.get("info"), dict) else {}
    spec = doc.get("api_spec") if isinstance(doc.get("api_spec"), dict) else {}
    found: dict[str, dict[str, Any]] = {}
    for op in spec.get("operations") or []:
        if not isinstance(op, dict):
            continue
        params = [p for p in op.get("request_params") or [] if isinstance(p, dict)]
        url = str(op.get("url") or "")
        if callable_kind(url, str(op.get("method") or ""), params) not in ("portal_key", "keyless"):
            continue
        required = sorted(
            str(p.get("name")) for p in params
            if p.get("required") and (param_semantic(p) or {}).get("kind") not in ("key", "paging", "format")
        )
        required_names = {normalize(name) for name in required}
        for field in op.get("response_fields") or []:
            if not isinstance(field, dict):
                continue
            name = normalize(field.get("name"))
            if not name or name in _ENVELOPE or name in required_names:
                continue
            row = {
                "service_id": service_id,
                "document": str(info.get("목록명") or ""),
                "agency": str(info.get("제공기관") or ""),
                "host": (urlsplit(url).hostname or "").lower(),
                "operation_id": str(op.get("operation_id") or "") or str(op.get("path") or "").rstrip("/").rsplit("/", 1)[-1],
                "field": str(field.get("name")),
                # 인자 설명과 뜻이 겹치는지 보는 근거(이름만 같은 다른 값을 잇지 않는다).
                "description": " ".join(str(field.get("description") or "").split()),
                "example": str(field.get("example") or field.get("default") or ""),
                "required_params": len(required),
            }
            current = found.get(name)
            # 필수 인자가 적은 연산(목록)을 대표로 둔다.
            if current is None or len(required) < current["required_params"]:
                found[name] = row
    return found


def build_field_providers(files: dict[str, Path] | None = None) -> dict[str, list[dict[str, Any]]]:
    files = files if files is not None else build_flat_file_index()
    by_name: dict[str, list[dict[str, Any]]] = {}
    documents = 0
    for api_id, path in sorted(files.items()):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(doc, dict):
            continue
        documents += 1
        for name, row in _document_rows(to_canonical(api_id, source_of(path)), doc).items():
            by_name.setdefault(name, []).append(row)
    limit = max(documents * BOILERPLATE_RATIO, BOILERPLATE_MIN)
    counts = Counter({name: len(rows) for name, rows in by_name.items()})
    return {name: rows for name, rows in by_name.items() if counts[name] <= limit}


def _write(path: Path, signature: str, providers, boilerplate_limit=None) -> None:
    conn = writer(path)
    try:
        # 갱신 트랜잭션 중에도 상세는 이전 완료본을 읽는다. commit도 독자를 기다리지 않는다.
        conn.execute("PRAGMA journal_mode=WAL")
        with conn:
            conn.execute("CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT)")
            conn.execute("CREATE TABLE IF NOT EXISTS providers (ordinal INTEGER PRIMARY KEY, name TEXT, payload TEXT)")
            conn.execute("CREATE INDEX IF NOT EXISTS provider_name ON providers(name,ordinal)")
            conn.execute("DELETE FROM providers")
            conn.executemany("INSERT INTO providers VALUES (?,?,?)", (
                (i, name, encode(row)) for i, (name, row) in enumerate(providers)))
            if boilerplate_limit is not None:
                conn.execute("DELETE FROM providers WHERE name IN (SELECT name FROM providers GROUP BY name HAVING count(*)>?)", (boilerplate_limit(),))
            conn.execute("INSERT OR REPLACE INTO settings VALUES ('signature',?)", (signature,))
    finally:
        conn.close()


def _build_database(path, files, signature):
    documents = [0]

    def records():
        for api_id, source in sorted(files.items()):
            try:
                doc = json.loads(source.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(doc, dict):
                continue
            documents[0] += 1
            yield from _document_rows(to_canonical(api_id, source_of(source)), doc).items()

    _write(path, signature, records(), lambda: max(documents[0] * BOILERPLATE_RATIO, BOILERPLATE_MIN))


def save_field_providers(path: Path | None = None) -> dict[str, Any]:
    """빌드·기동 warm 전용. 요청은 서명 확인이나 재생성을 하지 않는다."""
    with _build_lock:
        files = build_flat_file_index()
        signature = _signature(files)
        path = path or _path()
        database = ReadDatabase(path)
        try:
            valid = database.scalar("SELECT value FROM settings WHERE name='signature'") == signature
        except sqlite3.Error:
            valid = False
        finally:
            database.close()
        if not valid:
            try:
                _build_database(path, files, signature)
            except sqlite3.DatabaseError as exc:
                # 잠금·디스크 오류에는 정상 저장본을 지우지 않는다.
                if getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                    raise
                path.unlink(missing_ok=True)
                _build_database(path, files, signature)
        database = ReadDatabase(path)
        try:
            return {"names": database.scalar("SELECT count(DISTINCT name) FROM providers"), "output": path.name}
        finally:
            database.close()


class FieldProviders:
    def __init__(self) -> None:
        self._database = None
        self._lock = threading.Lock()

    def reload(self) -> None:
        self._database = None

    def prepare(self) -> None:
        save_field_providers()
        self.reload()

    def _load(self):
        if self._database is not None:
            return self._database
        with self._lock:
            if self._database is not None:
                return self._database
            database = ReadDatabase(_path())
            try:
                database.scalar("SELECT count(*) FROM (SELECT 1 FROM providers LIMIT 1)")
            except sqlite3.Error:
                database.close()
                return None
            self._database = database
            return database

    def lookup(self, normalized_name: str) -> list[dict[str, Any]]:
        database = self._load()
        if database is None:
            return []
        return [json.loads(row[0]) for row in database.rows(
            "SELECT payload FROM providers WHERE name=? ORDER BY ordinal", (normalized_name,))]


def main() -> None:
    summary = save_field_providers()
    print(f"[field_providers] 이름 {summary['names']}개 저장: {summary['output']}")


if __name__ == "__main__":
    main()
