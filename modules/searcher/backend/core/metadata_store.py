"""Search 소유 SQLite 산출물. 독자는 스레드별 읽기 전용 연결만 연다."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Sequence
from pathlib import Path


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class ReadDatabase:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self._local = threading.local()
        self._connections = []
        self._lock = threading.Lock()

    def connection(self):
        key = (os.getpid(), str(self.path))
        if getattr(self._local, "key", None) != key:
            old = getattr(self._local, "connection", None)
            if old is not None:
                old.close()
            conn = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, check_same_thread=False, timeout=60)
            try:
                conn.execute("PRAGMA query_only=ON")
                conn.execute("PRAGMA cache_size=-8192")
                conn.execute("PRAGMA mmap_size=0")
            except sqlite3.Error:
                conn.close()
                raise
            with self._lock:
                self._connections.append(conn)
            self._local.connection, self._local.key = conn, key
        return self._local.connection

    def rows(self, sql, params=()):
        cursor = self.connection().execute(sql, params)
        try:
            yield from cursor
        finally:
            cursor.close()

    def scalar(self, sql, params=()):
        return next(self.rows(sql, params))[0]

    def close(self):
        with self._lock:
            for conn in self._connections:
                conn.close()
            self._connections.clear()
        self._local.key = None

    def __del__(self):
        self.close()


def writer(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=60)
    try:
        conn.execute("PRAGMA cache_size=-4096")
    except sqlite3.Error:
        conn.close()
        raise
    return conn


class MetadataStore(ReadDatabase):
    def documents(self):
        return DocumentRows(self)

    def chunks(self):
        for ordinal, api_id, payload in self.rows("SELECT ordinal,api_id,payload FROM chunks ORDER BY ordinal"):
            yield dict(json.loads(payload), api_id=api_id)

    def chunk_count(self):
        return self.scalar("SELECT count(*) FROM chunks")

    def api_ids(self):
        return {row[0] for row in self.rows("SELECT api_id FROM documents")}

    def chunk(self, ordinal):
        row = next(self.rows("SELECT d.payload,c.payload FROM chunks c JOIN documents d USING(api_id) WHERE c.ordinal=?",
                             (int(ordinal),)), None)
        if row is None:
            raise IndexError(ordinal)
        return {**json.loads(row[0]), **json.loads(row[1])}

    def chunk_batch(self, ordinals):
        indices = list(dict.fromkeys(int(i) for i in ordinals))
        result, documents = {}, {}
        for start in range(0, len(indices), 500):
            batch = indices[start:start + 500]
            placeholders = ",".join("?" for _ in batch)
            for ordinal, api_id, document, chunk in self.rows(
                "SELECT c.ordinal,c.api_id,d.payload,c.payload FROM chunks c JOIN documents d USING(api_id) "
                f"WHERE c.ordinal IN ({placeholders})", batch
            ):
                if api_id not in documents:
                    documents[api_id] = json.loads(document)
                result[ordinal] = {**documents[api_id], **json.loads(chunk)}
        return result

    def checksum(self, api_id):
        row = next(self.rows("SELECT source_checksum FROM documents WHERE api_id=?", (api_id,)), None)
        return row[0] if row else None


class DocumentRows(Sequence):
    def __init__(self, store):
        self.store = store

    def __len__(self):
        return self.store.scalar("SELECT count(*) FROM documents")

    def __iter__(self):
        for (payload,) in self.store.rows("SELECT payload FROM documents ORDER BY ordinal"):
            yield json.loads(payload)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        row = next(self.store.rows("SELECT payload FROM documents WHERE ordinal=?", (int(index),)), None)
        if row is None:
            raise IndexError(index)
        return json.loads(row[0])

    def project(self, indices, fields):
        # 필드 이름은 Search 내부 상수다. 누락과 명시적 null도 구별한다.
        columns = ",".join(f"json_type(payload,'$.{name}'),json_extract(payload,'$.{name}')" for name in fields)
        for start in range(0, len(indices), 500):
            batch = indices[start:start + 500]
            placeholders = ",".join("?" for _ in batch)
            for row in self.store.rows(f"SELECT ordinal,{columns} FROM documents WHERE ordinal IN ({placeholders})", batch):
                record = {}
                for i, name in enumerate(fields):
                    kind, value = row[1 + i * 2:3 + i * 2]
                    if kind is None:
                        continue
                    if kind in ("object", "array"):
                        value = json.loads(value)
                    elif kind in ("true", "false"):
                        value = kind == "true"
                    record[name] = value
                yield row[0], record

    def batch(self, indices):
        result = {}
        for start in range(0, len(indices), 500):
            batch = indices[start:start + 500]
            placeholders = ",".join("?" for _ in batch)
            for ordinal, payload in self.store.rows(
                f"SELECT ordinal,payload FROM documents WHERE ordinal IN ({placeholders})", batch
            ):
                result[ordinal] = json.loads(payload)
        return result


def write_metadata(path, documents, chunks=(), *, build_inputs=(), derived=None):
    """순번은 FAISS add 순서 그대로다. 문서 정보는 청크에 복제하지 않는다.

    derived(conn)는 문서·청크와 같은 트랜잭션에서 문서에서 파생한 표를 다시 쓴다(같은 세대에 결속).
    """
    conn = writer(path)
    try:
        with conn:
            conn.execute("CREATE TABLE IF NOT EXISTS documents (ordinal INTEGER UNIQUE NOT NULL, api_id TEXT PRIMARY KEY, source TEXT, source_checksum TEXT, payload TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS chunks (ordinal INTEGER PRIMARY KEY, api_id TEXT NOT NULL REFERENCES documents(api_id), payload TEXT NOT NULL)")
            conn.execute("CREATE INDEX IF NOT EXISTS chunks_document ON chunks(api_id)")
            conn.execute("CREATE TABLE IF NOT EXISTS build_inputs (source_path TEXT PRIMARY KEY, raw_checksum TEXT NOT NULL, source_checksum TEXT NOT NULL, api_id TEXT NOT NULL, chunks TEXT NOT NULL, question_counts TEXT NOT NULL)")
            conn.execute("DELETE FROM build_inputs")
            conn.execute("DELETE FROM chunks")
            conn.execute("DELETE FROM documents")
            conn.executemany("INSERT INTO documents VALUES (?,?,?,?,?)", (
                (i, str(row["api_id"]), row.get("source", ""), row.get("source_checksum", ""), encode(row))
                for i, row in enumerate(documents)))
            conn.executemany("INSERT INTO chunks VALUES (?,?,?)", (
                (i, str(row["api_id"]), encode({k: v for k, v in row.items() if k != "api_id"}))
                for i, row in enumerate(chunks)))
            conn.executemany("INSERT INTO build_inputs VALUES (?,?,?,?,?,?)", build_inputs)
            if conn.execute("SELECT count(*) FROM chunks c LEFT JOIN documents d USING(api_id) WHERE d.api_id IS NULL").fetchone()[0]:
                raise ValueError("chunk_document_missing")
            if derived:
                derived(conn)
            conn.execute("PRAGMA user_version=1")
    finally:
        conn.close()
