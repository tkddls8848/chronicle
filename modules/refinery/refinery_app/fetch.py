"""포털 내려받기 주소에서 fileData 원본을 받는다.

한 번에 한 건, 요청 사이 1초를 둔다. 받은 파일은 임시 파일로 스트리밍하면서 sha256을 계산하고
다 받은 뒤에만 제자리로 바꾼다. 다시 받기(--refresh)가 실패하면 앞서 받은 원본과 표를 그대로 둔다.
crawler `profiling/fetcher.py`와 하는 일이 겹치지만 가져다 쓰지 않는다. 포털 서비스끼리는 서로
import하지 않고, 이쪽은 표본이 아니라 전량을 받아 남기는 다른 정책이라 갈라져도 된다.
"""

from __future__ import annotations

import hashlib
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable
from urllib.robotparser import RobotFileParser

import httpx

from .config import Settings
from .archives import ArchiveError, archive_size
from .store import Manifest, clean_temp_files, commit_temp, new_entry, new_temp, now_iso, raw_relpath
from .targets import FileTarget

ROBOTS_URL = "https://www.data.go.kr/robots.txt"
SUPPORTED_FORMATS = frozenset({"csv", "tsv", "xlsx", "zip"})


class RobotsUnavailable(RuntimeError):
    """robots.txt를 읽지 못했다. 읽지 못하면 받지 않는다."""


@dataclass(frozen=True)
class FetchOutcome:
    target: FileTarget
    action: str  # fetched | skipped | unsupported | too-large | failed
    detail: str = ""
    size: int | None = None
    reason: str = ""
    charged_bytes: int | None = None


# 포털이 파일 대신 주는 것들. 파일이 없으면 HTTP 200으로 HTML 오류 화면을 주고, 때로는 이미지를 준다.
IMAGE_SIGNATURES = (b"\x89PNG", b"\xff\xd8\xff", b"GIF8")
HTML_STARTS = (b"<!doctype html", b"<html")
TEXT_PROBE_BYTES = 4096


def sniff_format(path: Path) -> str:
    """앞 바이트로 형식을 가린다. 확장자나 Content-Type은 믿지 않는다.

    HTML 화면(`html`)과 이미지·NUL이 든 바이너리(`binary`)는 텍스트로 보지 않는다. 표로 만들면
    오류 화면이 `ok`인 표가 되고, 다시 받기에서는 앞서 받은 좋은 원본을 덮어쓴다.
    """
    with path.open("rb") as handle:
        probe = handle.read(TEXT_PROBE_BYTES)
    head = probe[:8]
    if not head:
        return "unknown"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        try:
            with zipfile.ZipFile(path) as archive:
                return "xlsx" if "xl/workbook.xml" in archive.namelist() else "zip"
        except (zipfile.BadZipFile, UnicodeError, ValueError):
            return "zip"
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "ole"
    if head.startswith(IMAGE_SIGNATURES) or b"\x00" in probe:
        return "binary"
    if probe.lstrip(b"\xef\xbb\xbf \t\r\n").lower().startswith(HTML_STARTS):
        return "html"
    with path.open("rb") as handle:
        first = handle.readline(65536)
    return "tsv" if first.count(b"\t") > first.count(b",") else "csv"


def load_robots(client: httpx.Client) -> RobotFileParser:
    try:
        response = client.get(ROBOTS_URL)
    except httpx.HTTPError as exc:
        raise RobotsUnavailable(f"robots.txt를 읽지 못해 받지 않습니다: {exc}") from exc
    parser = RobotFileParser()
    if response.status_code == 404:
        parser.parse([])  # robots.txt가 없으면 막은 것이 없다.
        return parser
    if response.status_code != 200:
        raise RobotsUnavailable(f"robots.txt를 읽지 못해 받지 않습니다(HTTP {response.status_code}).")
    parser.parse(response.text.splitlines())
    return parser


def make_client(settings: Settings) -> httpx.Client:
    def portal_only(request):
        if (request.url.scheme != "https" or request.url.host != "www.data.go.kr"
                or request.url.port not in (None, 443) or request.url.username or request.url.password):
            raise httpx.RequestError("포털 밖 주소로 이동하지 않습니다.", request=request)
    return httpx.Client(
        headers={"User-Agent": settings.user_agent}, timeout=settings.timeout, follow_redirects=True,
        event_hooks={"request": [portal_only]},
    )


def fetch_all(
    settings: Settings,
    targets: Iterable[FileTarget],
    *,
    refresh: bool = False,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
    on_result: Callable[[FetchOutcome], None] | None = None,
) -> list[FetchOutcome]:
    own_client = client is None
    client = client or make_client(settings)
    try:
        robots = load_robots(client)
        clean_temp_files(settings.storage_dir)
        manifest = Manifest.load(settings.storage_dir)
        outcomes: list[FetchOutcome] = []
        requested = False
        for target in targets:
            entry = manifest.entry(target.key)
            if entry and entry.get("fetch_status") == "ok" and not refresh:
                outcome = FetchOutcome(target, "skipped", "이미 받음")
            else:
                if requested:
                    sleep(settings.request_delay)
                requested = True
                outcome = _download(settings, client, robots, manifest, target)
            outcomes.append(outcome)
            if on_result is not None:
                on_result(outcome)
        return outcomes
    finally:
        if own_client:
            client.close()


def _download(settings: Settings, client: httpx.Client, robots: RobotFileParser, manifest: Manifest, target: FileTarget) -> FetchOutcome:
    previous = manifest.entry(target.key)
    if not robots.can_fetch(settings.user_agent, target.url):
        return _record_failure(manifest, target, previous, "failed", "robots.txt가 이 주소를 막습니다.", reason="robots_denied")
    temp = new_temp(settings.storage_dir / "raw" / target.api_id)
    digest = hashlib.sha256()
    size = 0
    started = time.monotonic()
    try:
        with client.stream("GET", target.url) as response:
            if response.status_code != 200:
                temp.unlink(missing_ok=True)
                return _record_failure(manifest, target, previous, "failed", f"HTTP {response.status_code}")
            length = response.headers.get("content-length", "")
            if length.isdigit() and int(length) > settings.max_bytes:
                temp.unlink(missing_ok=True)
                return _record_failure(manifest, target, previous, "too-large", "파일 크기가 수신 상한을 넘습니다.", reason="too_large")
            with temp.open("wb") as handle:
                for chunk in response.iter_bytes(chunk_size=min(65536, settings.max_bytes + 1)):
                    size += len(chunk)
                    if time.monotonic() - started > settings.timeout:
                        raise httpx.ReadTimeout("파일 수신 시간 상한을 넘었습니다.")
                    if size > settings.max_bytes:
                        break
                    digest.update(chunk)
                    handle.write(chunk)
    except httpx.HTTPError as exc:
        temp.unlink(missing_ok=True)
        return _record_failure(manifest, target, previous, "failed", f"받지 못했습니다: {exc}", size=size,
                               reason="download_timeout" if isinstance(exc, httpx.TimeoutException) else "download_failed")
    if size > settings.max_bytes:
        temp.unlink(missing_ok=True)
        limit = settings.max_bytes // (1024 * 1024)
        return _record_failure(manifest, target, previous, "too-large", f"{limit}MB를 넘습니다.", size=size, reason="too_large")
    if size == 0:
        temp.unlink(missing_ok=True)
        if target.delivery == "agency":
            return _record_failure(manifest, target, previous, "failed",
                                   "포털에 파일이 없고 제공기관 사이트에서 내려받는 문서입니다.", "unknown",
                                   size=0, reason="agency_download")
        return _record_failure(manifest, target, previous, "failed", "포털이 빈 파일을 돌려줌(0바이트).", "unknown",
                               size=0, reason="empty_file")
    fmt = sniff_format(temp)
    unpacked = None
    if fmt == "zip":
        try:
            unpacked = archive_size(temp, settings.max_bytes)
        except ArchiveError as exc:
            temp.unlink(missing_ok=True)
            return _record_failure(manifest, target, previous, "too-large" if exc.reason == "too_large" else "failed",
                                   str(exc), fmt, size=size, reason=exc.reason)
    if fmt not in SUPPORTED_FORMATS:
        temp.unlink(missing_ok=True)
        return _record_failure(manifest, target, previous, "unsupported", f"{fmt} 형식은 표로 읽지 않습니다.", fmt,
                               size=size, reason="unsupported")

    relpath = raw_relpath(target.api_id, target.key, fmt)
    commit_temp(temp, settings.storage_dir / relpath)
    record = dict(previous or new_entry(target.api_id, target.name, target.url))
    old_raw = record.get("raw_path")
    if old_raw and old_raw != relpath:
        (settings.storage_dir / old_raw).unlink(missing_ok=True)
    sha = digest.hexdigest()
    record.update(
        name=target.name, url=target.url, origin="fetch", fetched_at=now_iso(), bytes=size,
        sha256=sha, format=fmt, fetch_status="ok", fetch_error=None, raw_path=relpath,
        unpacked_bytes=unpacked,
    )
    if record.get("processed_sha256") != sha:
        record.update(process_status="pending", process_error=None)
    manifest.put(target.key, record)
    manifest.save()
    return FetchOutcome(target, "fetched", fmt, size, charged_bytes=max(size, unpacked or 0))


def _record_failure(
    manifest: Manifest, target: FileTarget, previous: dict | None, action: str, detail: str, fmt: str | None = None,
    *, size: int = 0, reason: str = "download_failed",
) -> FetchOutcome:
    """앞서 받은 원본이 있으면(다시 받기 실패) 매니페스트를 건드리지 않는다."""
    if not (previous and previous.get("fetch_status") == "ok"):
        record = dict(previous or new_entry(target.api_id, target.name, target.url))
        record.update(fetch_status=action, fetch_error=detail, format=fmt or record.get("format"), raw_path=None)
        manifest.put(target.key, record)
        manifest.save()
    return FetchOutcome(target, action, detail, size, reason)
