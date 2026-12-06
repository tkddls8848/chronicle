import json
import os

import pytest

from refinery_app.store import (
    MANIFEST_NAME,
    TEMP_PREFIX,
    Manifest,
    ManifestCache,
    clean_temp_files,
    file_key,
    new_entry,
    raw_relpath,
    table_relpath,
)

URL = (
    "https://www.data.go.kr/cmm/cmm/fileDownload.do"
    "?atchFileId=FILE_000000003656543&fileDetailSn=1&insertDataPrcus=N"
)


def test_file_key_comes_from_the_download_url():
    assert file_key(URL) == "FILE_000000003656543-1"


@pytest.mark.parametrize(
    "url",
    [
        URL.replace("https://", "http://"),
        URL.replace("www.data.go.kr", "data.go.kr.evil.example"),
        URL.replace("www.data.go.kr", "www.data.go.kr:8080"),
        URL.replace("www.data.go.kr", "user:password@www.data.go.kr"),
        URL.replace("fileDownload.do", "fileList.do"),
        "https://www.data.go.kr/cmm/cmm/fileDownload.do?fileDetailSn=1",
        URL.replace("FILE_000000003656543", "../x"),
        URL.replace("fileDetailSn=1", "fileDetailSn=a"),
    ],
)
def test_other_urls_have_no_file_key(url):
    assert file_key(url) is None


def test_paths_follow_the_storage_layout():
    assert raw_relpath("15159892", "FILE_1-1", "csv") == "raw/15159892/FILE_1-1.csv"
    assert table_relpath("15159892", "FILE_1-1--s2") == "tables/15159892/FILE_1-1--s2.parquet"


def test_new_entry_carries_every_manifest_field():
    entry = new_entry("15159892", "이름", URL)
    assert set(entry) == {
        "api_id", "name", "url", "origin", "fetched_at", "bytes", "sha256", "format",
        "fetch_status", "fetch_error", "raw_path", "process_status", "process_error",
        "process_notes", "processed_sha256", "normalizer_version", "tables",
    }
    assert entry["process_status"] == "pending"


def test_manifest_round_trips_and_leaves_no_temp_file(tmp_path):
    manifest = Manifest.load(tmp_path)
    assert manifest.files == {}
    manifest.put("FILE_1-1", new_entry("15159892", "이름", URL))
    manifest.save()

    again = Manifest.load(tmp_path)
    assert again.entry("FILE_1-1")["name"] == "이름"
    assert again.data["updated_at"]
    assert not list(tmp_path.glob(f"{TEMP_PREFIX}*"))


def test_unknown_manifest_format_is_refused(tmp_path):
    (tmp_path / MANIFEST_NAME).write_text(json.dumps({"format_version": 99, "files": {}}), encoding="utf-8")
    with pytest.raises(ValueError):
        Manifest.load(tmp_path)


def test_cache_rereads_only_after_the_file_changes(tmp_path):
    cache = ManifestCache(tmp_path)
    assert cache.get().files == {}

    manifest = Manifest.load(tmp_path)
    manifest.put("FILE_1-1", new_entry("15159892", "a", URL))
    manifest.save()

    first = cache.get()
    assert "FILE_1-1" in first.files
    assert cache.get() is first


def test_leftover_temp_files_are_cleaned(tmp_path):
    raw = tmp_path / "raw" / "15159892"
    raw.mkdir(parents=True)
    (raw / f"{TEMP_PREFIX}abc").write_bytes(b"partial")
    (raw / "FILE_1-1.csv").write_bytes(b"a,b\n")
    (tmp_path / f"{TEMP_PREFIX}manifest").write_bytes(b"{")

    assert clean_temp_files(tmp_path) == 2
    assert [path.name for path in raw.iterdir()] == ["FILE_1-1.csv"]
    assert not list(tmp_path.glob(f"{TEMP_PREFIX}*"))
