"""GET /catalog의 요약 행을 SQLite에 두고 응답 때 순서대로 전송한다.

파일 목록·mtime·크기 서명이 어긋나면 원문을 한 문서씩 읽어 재생성한다.
"""
import hashlib
import json
import sqlite3
import threading
from pathlib import Path

from ..core import config
from ..core.metadata_store import ReadDatabase, writer, encode
from ..core.service_id import to_canonical
from .detail_service import catalog_fields
from .source_inventory import build_flat_file_index, source_of

# 3: 문서마다 license 판단이 붙었다. 올리지 않으면 저장된 목록이 그대로 쓰인다.
# 4: 목록 행에 재배포 가능 여부(`redistributable`)를 더했다.
CACHE_VERSION = 4


def latest_apidata_files() -> dict[str, Path]:
    """api_id → 최신 파일. 문서 유형 폴더를 모두 본다."""
    return build_flat_file_index()


def _cache_path() -> Path:
    """STORAGE_DIR에서 그때그때 파생한다. 빌드 산출물과 같은 자리에 두고,
    테스트가 STORAGE_DIR만 바꿔도 아티팩트가 따라오게 하려는 것이다."""
    return config.STORAGE_DIR / "catalog_listing.sqlite3"


def _inventory_signature(files: dict[str, Path]) -> str:
    """파일 내용을 읽지 않고 목록이 같은지 판정한다. 4,177개 stat에 46ms다.

    id 집합만 보면 crawler가 같은 api_id의 내용만 바꿨을 때 낡은 값을 낸다.
    mtime과 크기까지 넣어야 그 경우가 걸린다."""
    digest = hashlib.sha256()
    for api_id, path in sorted(files.items()):
        try:
            stat = path.stat()
        except OSError:
            return ""
        digest.update(f"{api_id}\x1f{stat.st_mtime_ns}\x1f{stat.st_size}\x1e".encode("utf-8"))
    return digest.hexdigest()


class CatalogListing:
    def __init__(self) -> None:
        self._ready = False
        self._scan_lock = threading.Lock()
        self._database = None
        self._redistributable = None

    def reload(self) -> None:
        self._ready = False
        self._database = None
        self._redistributable = None

    def prepare(self):
        if self._ready:
            return self._database
        with self._scan_lock:
            if not self._ready:
                files = latest_apidata_files()
                signature = _inventory_signature(files)
                database = ReadDatabase(_cache_path())
                try:
                    valid = bool(signature) and database.scalar("SELECT value FROM settings WHERE name='signature'") == signature
                    valid = valid and database.scalar("SELECT value FROM settings WHERE name='version'") == str(CACHE_VERSION)
                except sqlite3.Error:
                    database.close()
                    valid = False
                if not valid:
                    self._persist(signature, self._scan(files))
                self._database, self._ready = database, True
        return self._database

    def list_docs(self):
        database = self.prepare()
        for (payload,) in database.rows("SELECT payload FROM listing ORDER BY ordinal"):
            yield json.loads(payload)

    def redistributable_ids(self):
        """재배포 가능으로 판단된 문서의 service_id 집합. 목록이 바뀌면(reload) 다시 읽는다."""
        if self._redistributable is None:
            self._redistributable = frozenset(doc["service_id"] for doc in self.list_docs() if doc.get("redistributable") is True)
        return self._redistributable

    def response_content(self, data_ready: bool, project=None):
        # 건수와 행은 같은 읽기 트랜잭션에 결속한다.
        database = self.prepare()
        # 스트림은 다음 실행이 다른 스레드일 수 있어 응답 전용 연결을 쓴다.
        conn = sqlite3.connect(database.path.resolve().as_uri() + "?mode=ro", uri=True, check_same_thread=False)
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA cache_size=-2048")
        conn.execute("BEGIN")
        try:
            total = conn.execute("SELECT count(*) FROM listing").fetchone()[0]
            yield ('{"total":' + str(total) + ',"docs":[').encode()
            separator = b""
            # 행마다 스레드풀 작업을 만들지 않도록 전송 크기로 묶는다.
            parts, size = [], 0
            for (payload,) in conn.execute("SELECT payload FROM listing ORDER BY ordinal"):
                part = separator + (encode(project(json.loads(payload))) if project else payload).encode("utf-8")
                parts.append(part)
                size += len(part)
                separator = b","
                if size >= 65536:
                    yield b"".join(parts)
                    parts, size = [], 0
            if parts:
                yield b"".join(parts)
            yield b'],"data_ready":' + (b'true}' if data_ready else b'false}')
        finally:
            conn.rollback()
            conn.close()

    def _persist(self, signature, docs):
        path = _cache_path()
        try:
            conn = writer(path)
            conn.execute("PRAGMA schema_version").fetchone()
        except sqlite3.DatabaseError:
            path.unlink(missing_ok=True)
            conn = writer(path)
        try:
            with conn:
                conn.execute("CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT)")
                conn.execute("CREATE TABLE IF NOT EXISTS listing (ordinal INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
                conn.execute("DELETE FROM listing")
                conn.executemany("INSERT INTO listing VALUES (?,?)", ((i, encode(doc)) for i, doc in enumerate(docs)))
                conn.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)", [("signature", signature), ("version", str(CACHE_VERSION))])
        finally:
            conn.close()

    def _scan(self, files: dict[str, Path]):
        for api_id, path in sorted(files.items()):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                # 상세 전체(명세·의미)를 풀지 않는다. 문서 10만 건에서 첫 응답이 10분을 넘겼다.
                detail = catalog_fields(to_canonical(api_id, source_of(path)), raw)
            except (OSError, json.JSONDecodeError, AttributeError, TypeError):
                continue
            yield {
                "service_id": detail["service_id"],
                "api_id": api_id,
                "name": detail["name"],
                "provider": detail["provider_agency_name"],
                "category": detail["category"],
                "keywords": detail["keywords"],
                # 크롤러의 판단을 그대로 옮긴다. 모르는 것은 False다.
                "redistributable": bool(detail["license"].get("redistributable")),
            }
