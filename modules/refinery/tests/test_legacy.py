import hashlib
import json
import os
from datetime import datetime

import pytest

from refinery_app.legacy import import_legacy
from refinery_app.store import Manifest
from tests.helpers import download, make_settings, write_doc

CSV = "이름,값\n가,1\n".encode("utf-8")


def legacy_dir(tmp_path, items, files):
    folder = tmp_path / "legacy"
    folder.mkdir(exist_ok=True)
    for name, body in files.items():
        (folder / name).write_bytes(body)
    (folder / "_manifest.json").write_text(json.dumps({"files": items}, ensure_ascii=False), encoding="utf-8")
    return folder


def item(api_id, file_id, name, status="ok"):
    return {"api_id": api_id, "url": download(file_id), "file": name, "status": status}


def test_matching_file_is_imported_with_its_original_time(tmp_path):
    settings = make_settings(tmp_path)
    write_doc(settings.source_dir, "15159892", [download("FILE_1")])
    folder = legacy_dir(tmp_path, [item("15159892", "FILE_1", "a.csv")], {"a.csv": CSV})
    stamp = datetime(2026, 10, 1, 9, 30).timestamp()
    os.utime(folder / "a.csv", (stamp, stamp))

    [outcome] = import_legacy(settings, folder)

    assert outcome.action == "imported"
    entry = Manifest.load(settings.storage_dir).entry("FILE_1-1")
    assert entry["origin"] == "legacy-import" and entry["fetch_status"] == "ok"
    assert entry["sha256"] == hashlib.sha256(CSV).hexdigest()
    assert entry["fetched_at"].startswith("2026-10-01T09:30:00")
    assert entry["process_status"] == "pending"
    assert (folder / "a.csv").read_bytes() == CSV  # 원본 폴더는 그대로다


def test_files_without_a_matching_document_are_reported(tmp_path):
    """오픈API로도 주는 파일(crawler가 fileData_api에 둔 문서)이나 아직 수집하지 않은 문서다."""
    settings = make_settings(tmp_path)
    write_doc(settings.source_dir, "15159893", [download("FILE_3")])
    folder = legacy_dir(
        tmp_path,
        [item("15159892", "FILE_1", "a.csv"), item("15159893", "FILE_9", "c.csv")],
        {"a.csv": CSV, "c.csv": CSV},
    )

    outcomes = import_legacy(settings, folder)

    assert [o.action for o in outcomes] == ["no-document", "no-document"]
    assert Manifest.load(settings.storage_dir).files == {}


@pytest.mark.parametrize("name", ["missing.csv", "../outside.csv"])
def test_missing_or_escaping_file_is_not_read(tmp_path, name):
    settings = make_settings(tmp_path)
    write_doc(settings.source_dir, "15159892", [download("FILE_1")])
    (tmp_path / "outside.csv").write_bytes(CSV)
    folder = legacy_dir(tmp_path, [item("15159892", "FILE_1", name)], {})

    [outcome] = import_legacy(settings, folder)

    assert outcome.action == "missing-file"


def test_already_present_file_and_non_ok_rows_are_skipped(tmp_path):
    settings = make_settings(tmp_path)
    write_doc(settings.source_dir, "15159892", [download("FILE_1"), download("FILE_2")])
    folder = legacy_dir(
        tmp_path,
        [item("15159892", "FILE_1", "a.csv"), item("15159892", "FILE_2", "b.pdf"), item("15159892", "FILE_2", "x", "error")],
        {"a.csv": CSV, "b.pdf": b"%PDF-1.4"},
    )
    import_legacy(settings, folder)

    outcomes = import_legacy(settings, folder)

    assert [o.action for o in outcomes] == ["skipped", "unsupported"]


def test_missing_legacy_manifest_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        import_legacy(make_settings(tmp_path), tmp_path / "nowhere")
