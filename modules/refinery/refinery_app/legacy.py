"""저장소 밖 스크립트가 받아 둔 원본 CSV(기본 api_storage/fileData_test_csv_files)를 한 번 가져온다.

그 폴더의 `_manifest.json`은 파일마다 내려받기 URL을 적어 두었으므로 URL로 문서·파일키를 맞춘다.
원본 폴더는 건드리지 않는다(지우는 것은 사람이 한다). fileData_csv 문서와 맞는 파일만 가져온다
(오픈API로도 주는 파일데이터는 crawler가 fileData_api에 두므로 맞는 문서가 없다).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .config import Settings
from .fetch import SUPPORTED_FORMATS, sniff_format
from .store import Manifest, clean_temp_files, commit_temp, file_key, new_entry, new_temp, raw_relpath
from .targets import FileTarget, select

LEGACY_MANIFEST = "_manifest.json"
COPY_CHUNK = 1 << 20


@dataclass(frozen=True)
class LegacyOutcome:
    api_id: str
    file: str
    action: str  # imported | skipped | no-document | missing-file | unsupported | too-large
    detail: str = ""


def import_legacy(
    settings: Settings, legacy_dir: Path, on_result: Callable[[LegacyOutcome], None] | None = None
) -> list[LegacyOutcome]:
    listing = legacy_dir / LEGACY_MANIFEST
    if not listing.is_file():
        raise FileNotFoundError(f"가져올 매니페스트가 없습니다: {listing}")
    items = json.loads(listing.read_text(encoding="utf-8")).get("files") or []
    universe = select(settings.source_dir, all_docs=True)
    by_key = {target.key: target for target in universe.targets}
    clean_temp_files(settings.storage_dir)
    manifest = Manifest.load(settings.storage_dir)
    root = legacy_dir.resolve()
    outcomes: list[LegacyOutcome] = []
    for item in items:
        if not isinstance(item, dict) or item.get("status") != "ok":
            continue
        outcome = _import_one(settings, manifest, root, item, by_key)
        outcomes.append(outcome)
        if on_result is not None:
            on_result(outcome)
    return outcomes


def _import_one(
    settings: Settings,
    manifest: Manifest,
    root: Path,
    item: dict[str, Any],
    by_key: dict[str, FileTarget],
) -> LegacyOutcome:
    api_id = str(item.get("api_id") or "")
    name = str(item.get("file") or "")
    url = item.get("url")
    key = file_key(url) if isinstance(url, str) else None
    target = by_key.get(key) if key else None
    if target is None:
        return LegacyOutcome(api_id, name, "no-document", "URL과 맞는 로컬 fileData_csv 문서가 없습니다.")
    existing = manifest.entry(target.key)
    if existing and existing.get("fetch_status") == "ok":
        return LegacyOutcome(api_id, name, "skipped", "이미 있음")
    source = (root / name).resolve()
    if source.parent != root or not source.is_file():
        return LegacyOutcome(api_id, name, "missing-file", "파일이 없습니다.")
    size = source.stat().st_size
    if size > settings.max_bytes:
        return LegacyOutcome(api_id, name, "too-large", f"{settings.max_bytes // (1024 * 1024)}MB를 넘습니다.")
    fmt = sniff_format(source)
    if fmt not in SUPPORTED_FORMATS:
        return LegacyOutcome(api_id, name, "unsupported", f"{fmt} 형식은 표로 읽지 않습니다.")

    relpath = raw_relpath(target.api_id, target.key, fmt)
    temp = new_temp(settings.storage_dir / "raw" / target.api_id)
    digest = hashlib.sha256()
    with source.open("rb") as reader, temp.open("wb") as writer:
        for chunk in iter(lambda: reader.read(COPY_CHUNK), b""):
            digest.update(chunk)
            writer.write(chunk)
    commit_temp(temp, settings.storage_dir / relpath)
    sha = digest.hexdigest()
    fetched_at = datetime.fromtimestamp(source.stat().st_mtime).astimezone().isoformat(timespec="seconds")
    record = dict(existing or new_entry(target.api_id, target.name, target.url))
    record.update(
        origin="legacy-import", fetched_at=fetched_at, bytes=size, sha256=sha, format=fmt,
        fetch_status="ok", fetch_error=None, raw_path=relpath,
    )
    if record.get("processed_sha256") != sha:
        record.update(process_status="pending", process_error=None)
    manifest.put(target.key, record)
    manifest.save()
    return LegacyOutcome(target.api_id, name, "imported", fmt)
