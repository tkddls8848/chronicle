import hashlib
import io
import zipfile

import httpx
import openpyxl
import pytest

from refinery_app.fetch import ROBOTS_URL, RobotsUnavailable, fetch_all, make_client, sniff_format
import refinery_app.fetch as fetch_module
from refinery_app.store import TEMP_PREFIX, Manifest
from refinery_app.targets import FileTarget
from tests.helpers import download, make_settings

CSV = "이름,값\n가,1\n".encode("utf-8")
ALLOW_ALL = "User-agent: *\nAllow: /\n"


def target(n: int = 1) -> FileTarget:
    return FileTarget("15159892", f"FILE_{n}-1", download(f"FILE_{n}"), f"파일 {n}")


def client_for(files: dict, robots=ALLOW_ALL, seen: list | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if seen is not None:
            seen.append(url)
        if url == ROBOTS_URL:
            return httpx.Response(robots) if isinstance(robots, int) else httpx.Response(200, text=robots)
        body = files.get(url, 404)
        return httpx.Response(body) if isinstance(body, int) else httpx.Response(200, content=body, headers={"content-type": "text/html"} if body == b"" else {})

    return httpx.Client(transport=httpx.MockTransport(handler))


def xlsx_bytes() -> bytes:
    book = openpyxl.Workbook()
    book.active.append(["이름", "값"])
    book.active.append(["가", 1])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def zip_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("data.csv", "a,b\n")
    return buffer.getvalue()


def test_csv_is_stored_with_its_digest_and_waits_for_processing(tmp_path):
    settings = make_settings(tmp_path)

    [outcome] = fetch_all(settings, [target()], client=client_for({target().url: CSV}))

    assert (outcome.action, outcome.detail, outcome.size) == ("fetched", "csv", len(CSV))
    entry = Manifest.load(settings.storage_dir).entry("FILE_1-1")
    assert entry["fetch_status"] == "ok" and entry["origin"] == "fetch"
    assert entry["sha256"] == hashlib.sha256(CSV).hexdigest()
    assert entry["raw_path"] == "raw/15159892/FILE_1-1.csv"
    assert entry["process_status"] == "pending"
    assert (settings.storage_dir / entry["raw_path"]).read_bytes() == CSV


def test_file_over_the_size_cap_is_not_kept(tmp_path):
    settings = make_settings(tmp_path, max_bytes=10)

    [outcome] = fetch_all(settings, [target()], client=client_for({target().url: CSV}))

    assert outcome.action == "too-large"
    assert Manifest.load(settings.storage_dir).entry("FILE_1-1")["fetch_status"] == "too-large"
    assert not [p for p in (settings.storage_dir / "raw").rglob("*") if p.is_file()]


def test_robots_disallow_blocks_the_download(tmp_path):
    settings = make_settings(tmp_path)
    seen: list = []
    client = client_for({target().url: CSV}, robots="User-agent: *\nDisallow: /cmm/\n", seen=seen)

    [outcome] = fetch_all(settings, [target()], client=client)

    assert outcome.action == "failed" and "robots" in outcome.detail
    assert target().url not in seen


def test_unreadable_robots_stops_the_run(tmp_path):
    settings = make_settings(tmp_path)
    with pytest.raises(RobotsUnavailable):
        fetch_all(settings, [target()], client=client_for({target().url: CSV}, robots=500))
    assert not (settings.storage_dir / "manifest.json").exists()


def test_missing_robots_means_allowed(tmp_path):
    settings = make_settings(tmp_path)
    [outcome] = fetch_all(settings, [target()], client=client_for({target().url: CSV}, robots=404))
    assert outcome.action == "fetched"


@pytest.mark.parametrize(
    ("body", "action", "fmt"),
    [
        (xlsx_bytes(), "fetched", "xlsx"),
        (b"a\tb\n1\t2\n", "fetched", "tsv"),
        (zip_bytes(), "fetched", "zip"),
        (b"%PDF-1.4 ...", "unsupported", "pdf"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest", "unsupported", "ole"),
        (b"", "failed", "unknown"),
    ],
)
def test_format_is_read_from_the_first_bytes(tmp_path, body, action, fmt):
    settings = make_settings(tmp_path)

    [outcome] = fetch_all(settings, [target()], client=client_for({target().url: body}))

    assert outcome.action == action
    assert Manifest.load(settings.storage_dir).entry("FILE_1-1")["format"] == fmt
    if body == b"":
        assert outcome.reason == "empty_file" and outcome.detail == "포털이 빈 파일을 돌려줌(0바이트)."
    if action == "unsupported":
        assert not [p for p in (settings.storage_dir / "raw").rglob("*") if p.is_file()]


def test_already_fetched_file_is_skipped_unless_refreshed(tmp_path):
    settings = make_settings(tmp_path)
    seen: list = []
    client = client_for({target().url: CSV}, seen=seen)

    fetch_all(settings, [target()], client=client)
    [again] = fetch_all(settings, [target()], client=client)
    [refreshed] = fetch_all(settings, [target()], client=client, refresh=True)

    assert again.action == "skipped" and refreshed.action == "fetched"
    assert seen.count(target().url) == 2


def test_failed_refresh_keeps_the_previous_file(tmp_path):
    settings = make_settings(tmp_path)
    fetch_all(settings, [target()], client=client_for({target().url: CSV}))
    before = Manifest.load(settings.storage_dir).entry("FILE_1-1")

    [outcome] = fetch_all(settings, [target()], client=client_for({target().url: 500}), refresh=True)

    assert outcome.action == "failed"
    after = Manifest.load(settings.storage_dir).entry("FILE_1-1")
    assert after == before
    assert (settings.storage_dir / after["raw_path"]).read_bytes() == CSV


def test_http_error_is_recorded_for_a_new_file(tmp_path):
    settings = make_settings(tmp_path)

    [outcome] = fetch_all(settings, [target()], client=client_for({target().url: 503}))

    assert outcome.action == "failed" and "503" in outcome.detail
    entry = Manifest.load(settings.storage_dir).entry("FILE_1-1")
    assert entry["fetch_status"] == "failed" and "503" in entry["fetch_error"]


def test_requests_are_spaced_but_skips_do_not_wait(tmp_path):
    settings = make_settings(tmp_path, request_delay=1.0)
    files = {target(n).url: CSV for n in (1, 2, 3)}
    fetch_all(settings, [target(2)], client=client_for(files), sleep=lambda _s: None)
    waits: list = []

    fetch_all(settings, [target(1), target(2), target(3)], client=client_for(files), sleep=waits.append)

    assert waits == [1.0]  # 1과 3을 받는 사이 한 번. 이미 받은 2는 기다리지 않는다.


def test_leftover_temp_from_an_interrupted_run_is_removed(tmp_path):
    settings = make_settings(tmp_path)
    leftover = settings.storage_dir / "raw" / "15159892" / f"{TEMP_PREFIX}partial"
    leftover.parent.mkdir(parents=True)
    leftover.write_bytes(b"half")

    fetch_all(settings, [target()], client=client_for({target().url: CSV}))

    assert not leftover.exists()


def test_sniff_reads_tabs_versus_commas(tmp_path):
    path = tmp_path / "x"
    path.write_bytes("a,b,c\n".encode())
    assert sniff_format(path) == "csv"


@pytest.mark.parametrize(
    ("body", "fmt"),
    [
        (b'<!DOCTYPE html><html><script>alert("\xed\x8c\x8c\xec\x9d\xbc\xec\x9d\xb4 \xec\x97\x86\xec\x8a\xb5\xeb\x8b\x88\xeb\x8b\xa4")</script>', "html"),
        (b"\xef\xbb\xbf \n<HTML><body>error</body></HTML>", "html"),
        (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", "binary"),
        (b"\xff\xd8\xff\xe0\x00\x10JFIF", "binary"),
        (b"GIF89a\x01\x00", "binary"),
        (b"a,b\n1,\x00\x002\n", "binary"),
    ],
)
def test_error_pages_and_images_are_not_stored_as_csv(tmp_path, body, fmt):
    """포털은 파일이 없을 때 HTTP 200으로 HTML 오류 화면을, 때로는 이미지를 준다. 표로 만들지 않는다."""
    settings = make_settings(tmp_path)

    [outcome] = fetch_all(settings, [target()], client=client_for({target().url: body}))

    assert outcome.action == "unsupported"
    assert Manifest.load(settings.storage_dir).entry("FILE_1-1")["format"] == fmt
    assert not [p for p in (settings.storage_dir / "raw").rglob("*") if p.is_file()]


def test_refresh_that_gets_an_error_page_keeps_the_previous_file(tmp_path):
    settings = make_settings(tmp_path)
    fetch_all(settings, [target()], client=client_for({target().url: CSV}))
    before = Manifest.load(settings.storage_dir).entry("FILE_1-1")

    page = b"<!DOCTYPE html><html><body>not found</body></html>"
    [outcome] = fetch_all(settings, [target()], client=client_for({target().url: page}), refresh=True)

    assert outcome.action == "unsupported"
    assert Manifest.load(settings.storage_dir).entry("FILE_1-1") == before
    assert (settings.storage_dir / before["raw_path"]).read_bytes() == CSV


def test_redirect_cannot_send_a_stored_portal_download_to_another_host(tmp_path):
    settings = make_settings(tmp_path)
    seen = []
    def handler(request):
        seen.append(str(request.url))
        if str(request.url) == ROBOTS_URL:
            return httpx.Response(200, text=ALLOW_ALL)
        return httpx.Response(302, headers={"location": "http://127.0.0.1/private"})
    with make_client(settings) as configured:
        with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True,
                          event_hooks=configured.event_hooks) as fake:
            [result] = fetch_all(settings, [target()], client=fake)
    assert result.action == "failed" and result.reason == "download_failed"
    assert seen == [ROBOTS_URL, target().url]


def test_slow_stream_stops_at_the_whole_file_time_limit(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    clock = iter([0, settings.timeout + 1])
    monkeypatch.setattr(fetch_module.time, "monotonic", lambda: next(clock))
    [result] = fetch_all(settings, [target()], client=client_for({target().url: CSV}))
    assert result.action == "failed" and result.reason == "download_timeout"
    assert not Manifest.load(settings.storage_dir).entry(target().key).get("raw_path")


@pytest.mark.parametrize("case,reason", [("entries", "zip_entries"), ("unpacked", "too_large"), ("invalid", "zip_invalid")])
def test_zip_envelope_limits_do_not_replace_a_previous_good_file(tmp_path, case, reason):
    settings = make_settings(tmp_path, max_bytes=4000 if case == "unpacked" else 200000)
    fetch_all(settings, [target()], client=client_for({target().url: CSV}))
    before = Manifest.load(settings.storage_dir).entry(target().key)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for n in range(129 if case == "entries" else 1):
            archive.writestr(f"data{n}.csv", b"x" * 6000 if case == "unpacked" else CSV)
    body = b"PK\x03\x04broken" if case == "invalid" else stream.getvalue()
    [outcome] = fetch_all(settings, [target()], client=client_for({target().url: body}), refresh=True)
    assert outcome.reason == reason and outcome.action in {"failed", "too-large"}
    assert Manifest.load(settings.storage_dir).entry(target().key) == before
