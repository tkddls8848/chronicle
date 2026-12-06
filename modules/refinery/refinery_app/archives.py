"""표 묶음 ZIP의 한도·이름·임시 수신. 다른 모듈의 문서 파서와 정책을 공유하지 않는다."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
from pathlib import Path, PurePosixPath
import re
import stat
import tempfile
import zipfile
import zlib

MAX_ENTRIES = 128
MAX_DEPTH = 8
MAX_RATIO = 100
TABULAR_SUFFIXES = {".csv", ".tsv", ".xlsx"}


class ArchiveError(ValueError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def member_name(info):
    name = info.orig_filename
    if not info.flag_bits & 0x800:
        try:
            name = name.encode("cp437").decode("cp949")
        except (UnicodeError, LookupError):
            pass
    return name


def archive_size(path, cap):
    """지원하지 않는 항목도 합산한다. 압축된 원본과 풀린 총 크기 모두 파일 상한 이하다."""
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ENTRIES:
                raise ArchiveError("zip_entries", f"ZIP 항목 수가 상한 {MAX_ENTRIES}개를 넘습니다.")
            total = sum(info.file_size for info in entries)
            if total > cap:
                raise ArchiveError("too_large", f"ZIP 풀린 총 크기가 파일 상한 {cap}바이트를 넘습니다.")
            return total
    except (zipfile.BadZipFile, UnicodeError, ValueError, EOFError) as exc:
        if isinstance(exc, ArchiveError):
            raise
        raise ArchiveError("zip_invalid", "ZIP 구조를 읽지 못했습니다.") from exc


def member_error(info, name):
    normalized = name.replace("\\", "/")
    parts = normalized.split("/")
    if ("\x00" in name or normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized)
            or ".." in parts or len(parts) > MAX_DEPTH):
        return "안전하지 않은 ZIP 경로(절대 경로·..·깊이 상한)입니다."
    mode = info.external_attr >> 16
    if stat.S_ISLNK(mode) or mode and stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
        return "ZIP 링크·특수 파일은 읽지 않습니다."
    if info.flag_bits & 1:
        return "암호 걸린 ZIP 항목은 읽지 않습니다."
    if info.file_size > MAX_RATIO * max(1, info.compress_size):
        return f"ZIP 항목 압축비가 상한 {MAX_RATIO}:1을 넘습니다."
    if info.is_dir():
        return ""
    suffix = PurePosixPath(normalized).suffix.lower()
    if suffix == ".zip":
        return "ZIP 안의 ZIP은 읽지 않습니다."
    if suffix not in TABULAR_SUFFIXES:
        return "ZIP 항목이 지원하는 표 형식(CSV·TSV·xlsx)이 아닙니다."
    return ""


def table_prefix(key, index, name):
    stem = re.sub(r"[^\w.-]", "_", PurePosixPath(name.replace("\\", "/")).stem).strip(".")[:48] or "table"
    tag = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    return f"{key}--z{index}-{stem}-{tag}"


@contextmanager
def unpack_tables(path, cap, sniff):
    archive_size(path, cap)
    with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory(prefix="nara-refinery-zip-") as directory:
        members, unavailable, names = [], [], set()
        total = 0
        for index, info in enumerate(archive.infolist(), 1):
            name = member_name(info)
            error = member_error(info, name)
            if info.is_dir() and not error:
                continue
            if name in names:
                error = "같은 이름의 ZIP 항목이 여러 개입니다."
            names.add(name)
            suffix = PurePosixPath(name.replace("\\", "/")).suffix.lower()
            target = Path(directory) / (str(index) + (suffix if suffix in TABULAR_SUFFIXES else ""))
            if not error:
                try:
                    size = 0
                    with archive.open(info) as source, target.open("wb") as sink:
                        while chunk := source.read(65536):
                            size += len(chunk)
                            total += len(chunk)
                            if total > cap or size > info.file_size:
                                raise ArchiveError("too_large", "ZIP을 푸는 중 크기 상한을 넘었습니다.")
                            sink.write(chunk)
                    if size != info.file_size:
                        raise ValueError("ZIP 항목 크기가 명세와 다릅니다.")
                    fmt = sniff(target)
                    if fmt not in {"csv", "tsv", "xlsx"}:
                        error = "ZIP 안의 ZIP은 읽지 않습니다." if fmt == "zip" else f"ZIP 항목을 표로 읽지 못합니다({fmt})."
                    else:
                        members.append((index, name, target, fmt))
                except (zipfile.BadZipFile, RuntimeError, NotImplementedError, ValueError, EOFError, zlib.error) as exc:
                    if isinstance(exc, ArchiveError):
                        raise
                    error = f"ZIP 항목을 읽지 못했습니다: {type(exc).__name__}"
            if error:
                unavailable.append({"name": name, "reason": error})
        yield members, unavailable
