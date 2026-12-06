"""받은 원본을 표로 정규화해 Parquet으로 쓴다.

같은 원본(sha256)과 같은 규칙 버전(NORMALIZER_VERSION)이면 다시 처리하지 않는다. 결과가 오류여도
같은 원본은 같은 결과를 내므로 원본이나 규칙이 바뀌기 전에는 다시 시도하지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

import duckdb

from .config import NORMALIZER_VERSION, Settings
from .archives import table_prefix, unpack_tables
from .parquet import write_parquet
from .store import Manifest, clean_temp_files, table_relpath
from .tabular import RawTable, TableError, fit_row, read_delimited, read_xlsx
from .targets import FileTarget
from .types import ColumnTracker, convert

MAX_DROPPED_RATIO = 0.05
# 원본 탓이 아닌 실패. 디스크가 차거나, 메모리가 모자라거나, Windows에서 파일 서버(:8011)가 읽고 있는 Parquet을
# 바꾸지 못한 경우다. 같은 원본도 다음에는 될 수 있으므로 결과를 기록하지 않고 다음 실행이 다시 처리한다.
TRANSIENT_ERRORS = (OSError, MemoryError, duckdb.IOException, duckdb.OutOfMemoryException)


@dataclass(frozen=True)
class ProcessOutcome:
    api_id: str
    key: str
    action: str  # processed | skipped | error
    detail: str = ""
    tables: int = 0
    rows: int = 0


def needs_processing(entry: dict[str, Any]) -> bool:
    return entry.get("fetch_status") == "ok" and (
        entry.get("processed_sha256") != entry.get("sha256")
        or entry.get("normalizer_version") != NORMALIZER_VERSION
    )


def read_tables(path: Path, fmt: str, key: str) -> tuple[list[tuple[str, RawTable]], list[str]]:
    """원본 하나의 표들과 남길 메모. CSV·TSV는 표 하나(표ID=파일키), xlsx는 시트마다 `{파일키}--s{순번}`."""
    if fmt in ("csv", "tsv"):
        return [(key, read_delimited(path, fmt))], []
    if fmt == "xlsx":
        sheets, notes = read_xlsx(path)
        if not sheets:
            raise TableError("표로 읽을 시트가 없습니다. " + "; ".join(notes))
        return [(f"{key}--s{index}", raw) for index, raw in sheets], notes
    raise TableError(f"{fmt} 형식은 표로 읽지 않습니다.")


def build_table(storage_dir: Path, api_id: str, table_id: str, raw: RawTable) -> dict[str, Any]:
    width = raw.width
    trackers = [ColumnTracker(name) for name in raw.header]
    total = dropped = 0
    for row in raw.rows():
        total += 1
        fitted = fit_row(row, width, raw.pad_short_rows)
        if fitted is None:
            dropped += 1
            continue
        for tracker, value in zip(trackers, fitted):
            tracker.add(value)
    if total and dropped / total > MAX_DROPPED_RATIO:
        raise TableError(f"칸 수가 헤더와 다른 행이 {dropped}/{total}개라 표로 읽지 않습니다.")
    types = [tracker.result() for tracker in trackers]

    def converted() -> Iterator[list[str | None]]:
        for row in raw.rows():
            fitted = fit_row(row, width, raw.pad_short_rows)
            if fitted is not None:
                yield [convert(value, column_type) for value, column_type in zip(fitted, types)]

    relpath = table_relpath(api_id, table_id)
    rows = write_parquet(storage_dir / relpath, raw.header, types, converted())
    return {
        "table": table_id,
        "sheet": raw.sheet,
        "path": relpath,
        "rows": rows,
        "dropped_rows": dropped,
        "encoding": raw.encoding,
        "delimiter": raw.delimiter,
        "header_row": raw.header_row,
        "columns": [{"name": name, "type": column_type} for name, column_type in zip(raw.header, types)],
    }


def process_entry(settings: Settings, manifest: Manifest, key: str) -> ProcessOutcome:
    entry = dict(manifest.entry(key))
    storage = settings.storage_dir
    old_paths = {table.get("path") for table in entry.get("tables") or [] if table.get("path")}
    unavailable = []
    try:
        if entry["format"] == "zip":
            from .fetch import sniff_format
            tables, notes = [], []
            with unpack_tables(storage / entry["raw_path"], settings.max_bytes, sniff_format) as (members, unavailable):
                for index, name, path, fmt in members:
                    try:
                        raws, member_notes = read_tables(path, fmt, table_prefix(key, index, name))
                        built = [build_table(storage, entry["api_id"], table_id, raw) for table_id, raw in raws]
                        for table in built:
                            table["archive_member"] = name
                        tables.extend(built)
                        notes.extend(f"{name}: {note}" for note in member_notes)
                    except TRANSIENT_ERRORS:
                        raise
                    except Exception as exc:
                        unavailable.append({"name": name, "reason": str(exc) or type(exc).__name__})
            if not tables:
                raise TableError("ZIP에서 읽을 수 있는 표가 없습니다. " + "; ".join(f"{v['name']}: {v['reason']}" for v in unavailable))
        else:
            raws, notes = read_tables(storage / entry["raw_path"], entry["format"], key)
            tables = [build_table(storage, entry["api_id"], table_id, raw) for table_id, raw in raws]
    except TRANSIENT_ERRORS as exc:
        # 매니페스트를 건드리지 않는다. 앞서 만든 표가 있으면 그대로 쓰이고, 다음 실행이 다시 처리한다.
        detail = f"일시적인 실패라 다음 실행에서 다시 처리합니다: {exc or type(exc).__name__}"
        return ProcessOutcome(entry["api_id"], key, "error", detail)
    except Exception as exc:  # noqa: BLE001 - 파일 하나의 실패로 실행 전체를 멈추지 않는다
        detail = str(exc) or type(exc).__name__
        entry.update(process_status="error", process_error=detail, process_notes=[], tables=[])
        new_paths: set[str] = set()
        outcome = ProcessOutcome(entry["api_id"], key, "error", detail)
    else:
        entry.update(process_status="ok", process_error=None, process_notes=notes, tables=tables)
        new_paths = {table["path"] for table in tables}
        outcome = ProcessOutcome(entry["api_id"], key, "processed", "", len(tables), sum(t["rows"] for t in tables))
    for stale in old_paths - new_paths:
        try:
            (storage / stale).unlink(missing_ok=True)
        except OSError:
            pass  # 읽는 쪽이 쥐고 있으면 남겨 둔다. 매니페스트가 가리키지 않으므로 질의에 쓰이지 않는다.
    entry.update(processed_sha256=entry.get("sha256"), normalizer_version=NORMALIZER_VERSION)
    entry["unavailable_members"] = unavailable
    manifest.put(key, entry)
    manifest.save()
    return outcome


def process_all(
    settings: Settings,
    targets: Iterable[FileTarget],
    on_result: Callable[[ProcessOutcome], None] | None = None,
) -> list[ProcessOutcome]:
    clean_temp_files(settings.storage_dir)
    manifest = Manifest.load(settings.storage_dir)
    outcomes: list[ProcessOutcome] = []
    for target in targets:
        entry = manifest.entry(target.key)
        if entry is None or entry.get("fetch_status") != "ok":
            outcome = ProcessOutcome(target.api_id, target.key, "skipped", "받은 원본이 없습니다")
        elif not needs_processing(entry):
            detail = "이미 처리함" if entry.get("process_status") == "ok" else f"같은 원본은 같은 결과입니다: {entry.get('process_error')}"
            outcome = ProcessOutcome(target.api_id, target.key, "skipped", detail)
        else:
            outcome = process_entry(settings, manifest, target.key)
        outcomes.append(outcome)
        if on_result is not None:
            on_result(outcome)
    return outcomes
