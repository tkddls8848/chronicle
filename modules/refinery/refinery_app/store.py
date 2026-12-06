"""api_storage/refinery의 경로 규칙과 매니페스트. 이 형식의 소유자는 refinery 하나다.

모든 쓰기는 같은 폴더의 임시 파일(`.tmp-` 접두어)에 쓴 뒤 fsync하고 교체한다. 끊긴 실행이
남긴 임시 파일은 다음 실행이 지운다. 읽는 쪽(파일 서버)은 교체 전이나 후의 파일만 본다.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

FORMAT_VERSION = 1
MANIFEST_NAME = "manifest.json"
TEMP_PREFIX = ".tmp-"
DOWNLOAD_HOST = "www.data.go.kr"
DOWNLOAD_PATH = "/cmm/cmm/fileDownload.do"
_FILE_ID = re.compile(r"^FILE_\d+$")
_DETAIL_SN = re.compile(r"^\d+$")


def file_key(url: str) -> str | None:
    """포털 내려받기 주소의 파일키(`FILE_000000003656543-1`). 다른 주소면 None.

    문서 하나에 파일이 여럿일 수 있고 한글 파일명은 바뀔 수 있어 주소의 두 값으로 만든다.
    """
    parts = urlsplit(url)
    try:
        valid_port = parts.port in (None, 443)
    except ValueError:
        return None
    if (parts.scheme != "https" or (parts.hostname or "").lower() != DOWNLOAD_HOST or parts.path != DOWNLOAD_PATH
            or not valid_port or parts.username or parts.password):
        return None
    query = parse_qs(parts.query)
    file_id = (query.get("atchFileId") or [""])[0]
    detail = (query.get("fileDetailSn") or [""])[0]
    if not _FILE_ID.match(file_id) or not _DETAIL_SN.match(detail):
        return None
    return f"{file_id}-{detail}"


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def raw_relpath(api_id: str, key: str, ext: str) -> str:
    return f"raw/{api_id}/{key}.{ext}"


def table_relpath(api_id: str, table: str) -> str:
    return f"tables/{api_id}/{table}.parquet"


def new_temp(directory: Path) -> Path:
    """같은 폴더에 임시 파일 이름을 잡는다. 교체가 같은 디스크 안에서 일어나게 한다."""
    directory.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=directory)
    os.close(fd)
    return Path(name)


def commit_temp(temp: Path, final: Path) -> None:
    """다 쓴 임시 파일을 디스크에 내린 뒤 제자리로 바꾼다."""
    with temp.open("rb+") as handle:
        os.fsync(handle.fileno())
    final.parent.mkdir(parents=True, exist_ok=True)
    os.replace(temp, final)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    temp = new_temp(path.parent)
    try:
        with temp.open("wb") as handle:
            handle.write(data)
        commit_temp(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def clean_temp_files(storage_dir: Path) -> int:
    """끊긴 실행이 남긴 임시 파일을 지운다. 원본이나 표로 읽히지 않게 한다."""
    removed = 0
    candidates = list(storage_dir.glob(f"{TEMP_PREFIX}*"))
    for sub in ("raw", "tables"):
        if (storage_dir / sub).is_dir():
            candidates.extend((storage_dir / sub).rglob(f"{TEMP_PREFIX}*"))
    for path in candidates:
        if path.is_file():
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def new_entry(api_id: str, name: str, url: str) -> dict[str, Any]:
    """매니페스트 항목 하나. 필드 목록은 DESIGN.md 「저장 형식」과 같다."""
    return {
        "api_id": api_id,
        "name": name,
        "url": url,
        "origin": None,
        "fetched_at": None,
        "bytes": None,
        "sha256": None,
        "format": None,
        "fetch_status": None,
        "fetch_error": None,
        "raw_path": None,
        "process_status": "pending",
        "process_error": None,
        "process_notes": [],
        "processed_sha256": None,
        "normalizer_version": None,
        "tables": [],
    }


class Manifest:
    def __init__(self, path: Path, data: dict[str, Any]):
        self.path = path
        self.data = data

    @classmethod
    def load(cls, storage_dir: Path) -> "Manifest":
        path = storage_dir / MANIFEST_NAME
        if not path.is_file():
            return cls(path, {"format_version": FORMAT_VERSION, "updated_at": None, "files": {}})
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("format_version") != FORMAT_VERSION or not isinstance(data.get("files"), dict):
            raise ValueError(f"매니페스트 형식이 다릅니다: {path}")
        return cls(path, data)

    @property
    def files(self) -> dict[str, dict[str, Any]]:
        return self.data["files"]

    def entry(self, key: str) -> dict[str, Any] | None:
        return self.files.get(key)

    def put(self, key: str, entry: dict[str, Any]) -> None:
        self.files[key] = entry

    def save(self) -> None:
        self.data["updated_at"] = now_iso()
        atomic_write_bytes(self.path, json.dumps(self.data, ensure_ascii=False, indent=1).encode("utf-8"))


class ManifestCache:
    """읽는 쪽(파일 서버)이 요청마다 매니페스트를 다시 읽지 않게 한다. 수정 시각이 바뀌면 다시 읽는다."""

    def __init__(self, storage_dir: Path):
        self._storage_dir = storage_dir
        self._path = storage_dir / MANIFEST_NAME
        self._stamp: tuple[int, int] | None = None
        self._manifest: Manifest | None = None

    def get(self) -> Manifest:
        try:
            stat = self._path.stat()
            stamp: tuple[int, int] | None = (stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            stamp = None
        if self._manifest is None or stamp != self._stamp:
            self._manifest = Manifest.load(self._storage_dir)
            self._stamp = stamp
        return self._manifest
