"""문서번호로 저장된 CSV를 원본 변경 없이 임시 표로 읽는다."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from typing import Any

import duckdb

from .config import Settings
from .process import build_table
from .query import TableRef, parse_service_id
from .tabular import TableError, read_delimited

MAX_TABLES = 16
MAX_CACHE_BYTES = 256 * 1024 * 1024


@dataclass(frozen=True)
class CsvTableRef(TableRef):
    modified_at: str
    encoding: str
    dropped_rows: int
    # 질의 중 캐시에서 빠져도 이 참조가 살아 있는 동안 임시 파일을 보존한다.
    directory: TemporaryDirectory = field(repr=False, compare=False)

    def describe(self) -> dict[str, Any]:
        return {**super().describe(), "modified_at": self.modified_at, "encoding": self.encoding,
                "dropped_rows": self.dropped_rows}

    def source_info(self) -> dict[str, Any]:
        return {**super().source_info(), "modified_at": self.modified_at, "encoding": self.encoding,
                "dropped_rows": self.dropped_rows}


def _stamp(path: Path) -> tuple[int, int, int]:
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns


class LocalCsvTables:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._cache: OrderedDict[Path, tuple[tuple[int, int, int], CsvTableRef, int]] = OrderedDict()
        self._lock = threading.Lock()

    def _read(self, path: Path, api_id: str) -> CsvTableRef:
        root = self._settings.local_csv_dir.resolve()
        if path.resolve().parent != root:
            raise TableError("설정된 CSV 폴더 밖의 파일은 읽지 않습니다.")
        before = _stamp(path)
        if before[1] > self._settings.max_bytes:
            raise TableError(f"로컬 CSV 크기가 읽기 한도({self._settings.max_bytes}바이트)를 넘습니다.")
        cached = self._cache.get(path)
        if cached and cached[0] == before:
            self._cache.move_to_end(path)
            return cached[1]
        self._cache.pop(path, None)
        directory = TemporaryDirectory(prefix="nara-local-csv-")
        try:
            raw = read_delimited(path, "csv")
            table_id = "local-csv-" + hashlib.sha256(path.name.encode("utf8")).hexdigest()[:16]
            prepared = build_table(Path(directory.name), api_id, table_id, raw)
            if _stamp(path) != before:
                raise TableError("읽는 동안 CSV가 변경되었습니다. 다시 조회하세요.")
            table = CsvTableRef(
                f"fileData_csv:{api_id}", table_id, path.name, None, None, "local_csv", prepared["rows"],
                tuple((c["name"], c["type"]) for c in prepared["columns"]),
                Path(directory.name) / prepared["path"],
                datetime.fromtimestamp(before[0] / 1_000_000_000, timezone.utc).isoformat(),
                raw.encoding or "", prepared["dropped_rows"], directory,
            )
        except BaseException:
            directory.cleanup()
            raise
        size = table.path.stat().st_size
        if size <= MAX_CACHE_BYTES:
            self._cache[path] = (before, table, size)
            while len(self._cache) > MAX_TABLES or sum(v[2] for v in self._cache.values()) > MAX_CACHE_BYTES:
                self._cache.popitem(last=False)
        return table

    def list_tables(self, service_id: str) -> tuple[list[TableRef], list[dict[str, Any]]] | None:
        api_id = parse_service_id(service_id)
        # 사용자가 둔 로컬 CSV는 파일로만 받는 fileData_csv 문서의 것이다. fileData_api 번호로 불러도 이어 주지 않는다.
        if not service_id.strip().startswith("fileData_csv:"):
            return None
        root = self._settings.local_csv_dir
        with self._lock:
            for path in list(self._cache):
                if not path.is_file():
                    self._cache.pop(path)
            direct = root / f"{api_id}.csv"
            paths = ([direct] if direct.is_file() else []) + sorted(root.glob(f"{api_id}__*.csv"))
            if not paths:
                return None
            tables, unavailable = [], []
            for path in paths:
                try:
                    tables.append(self._read(path, api_id))
                except (TableError, OSError, ValueError, duckdb.Error) as exc:
                    reason = exc.strerror if isinstance(exc, OSError) else str(exc)
                    unavailable.append({"file": path.name, "name": path.name, "reason": reason})
            return tables, unavailable
