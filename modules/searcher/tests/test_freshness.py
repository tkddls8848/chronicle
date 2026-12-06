import json
from types import SimpleNamespace

import pytest

from backend.catalog.freshness import document_freshness
from backend.core import config
from backend.core.metadata_store import write_metadata
from backend.indexing.index_builder import _extract_metadata


@pytest.mark.parametrize("next_date,status", [("2000-01-01", "stale"), ("2999-01-01", "fresh"), ("미정", "fresh")])
def test_registration_due_date_does_not_claim_current_data(monkeypatch, next_date, status):
    from backend.catalog import freshness
    doc = {"info": {"차기 등록 예정일": next_date}}
    monkeypatch.setattr(config, "BUILD_MANIFEST_PATH", SimpleNamespace(read_text=lambda **kw: '{"built_at":"2026-11-08"}'))
    monkeypatch.setattr(config, "STORAGE_META_PATH", SimpleNamespace(stat=lambda: SimpleNamespace(st_mtime_ns=1, st_size=1)))
    monkeypatch.setattr(freshness, "indexed_checksum", lambda *a: freshness.document_checksum(doc))
    report = document_freshness("fileData_api:19990009", doc)
    assert report["status"] == status
    assert report["index_status"] == "fresh"
    if status == "stale":
        assert report["source_status"] == "overdue" and "예정일" in report["message"]
    from unittest.mock import patch
    from fastapi.testclient import TestClient

    payload = {"service_id": "openapi_new:19990009", "next_registration_date": next_date, "freshness": report}
    provider = SimpleNamespace(source_for=lambda _: "openapi_new", get_detail=lambda _: payload)
    with patch("backend.search.faiss_retriever.FAISSRetriever._load", return_value=None):
        from backend import main
    with patch.object(main, "detail_provider", provider):
        response = TestClient(main.app).get("/services/openapi_new:19990009")
    assert response.status_code == 200 and response.json()["freshness"] == report
    assert response.json()["next_registration_date"] == next_date


def test_indexed_source_checksum_detects_field_changes(monkeypatch, tmp_path):
    metadata = tmp_path / "metadata.sqlite3"
    manifest = tmp_path / "build_manifest.json"
    monkeypatch.setattr(config, "STORAGE_META_PATH", metadata)
    monkeypatch.setattr(config, "BUILD_MANIFEST_PATH", manifest)
    doc = {"api_id": "15142085", "info": {"목록명": "교통"}, "endpoints": []}
    write_metadata(metadata, [_extract_metadata(doc, "source.json")])
    manifest.write_text(json.dumps({"built_at": "2026-09-22T00:00:00+00:00"}), encoding="utf-8")

    assert document_freshness("openapi_new:15142085", doc)["status"] == "fresh"
    doc["endpoints"].append({"path": "/changed"})
    assert document_freshness("openapi_new:15142085", doc)["status"] == "stale"


def test_missing_baseline_is_never_reported_as_fresh(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "BUILD_MANIFEST_PATH", tmp_path / "absent.json")
    assert document_freshness("openapi_new:1", {"api_id": "1"})["status"] == "unverified"


def test_checksum_comparison_covers_the_new_source_folders(
    monkeypatch, tmp_path, file_data_document, document_without_api_spec
):
    """체크섬은 api_id로 맞춘다. standard·파일데이터도 같은 비교를 받는다."""
    metadata = tmp_path / "metadata.sqlite3"
    manifest = tmp_path / "build_manifest.json"
    monkeypatch.setattr(config, "STORAGE_META_PATH", metadata)
    monkeypatch.setattr(config, "BUILD_MANIFEST_PATH", manifest)
    write_metadata(metadata, [_extract_metadata(doc, f"{doc['api_id']}.json") for doc in (file_data_document, document_without_api_spec)])
    manifest.write_text(json.dumps({"built_at": "2026-02-02T00:00:00+00:00"}), encoding="utf-8")

    assert document_freshness("fileData_csv:15000593", file_data_document)["status"] == "fresh"
    assert document_freshness("standard:15012892", document_without_api_spec)["status"] == "fresh"

    file_data_document["api_spec"]["operations"][0]["url"] += "&changed=1"
    assert document_freshness("fileData_csv:15000593", file_data_document)["status"] == "stale"


def test_indexed_checksum_queries_only_requested_ids_across_threads_and_processes(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import subprocess
    import sys
    from backend.catalog import freshness
    from backend.core.metadata_store import MetadataStore, ReadDatabase
    metadata = tmp_path / "metadata.sqlite3"
    checksum = "sha256:" + "a" * 64
    write_metadata(metadata, [{"api_id": str(i), "source_checksum": checksum, "description": "x" * 10000} for i in range(100)])
    monkeypatch.setattr(config, "STORAGE_META_PATH", metadata)
    queries = []
    original = ReadDatabase.connection
    def traced(self):
        conn = original(self)
        conn.set_trace_callback(queries.append)
        return conn
    monkeypatch.setattr(ReadDatabase, "connection", traced)
    with ThreadPoolExecutor(max_workers=5) as pool:
        assert list(pool.map(freshness.indexed_checksum, ["1"] * 10)) == [checksum] * 10
    assert queries and all("SELECT source_checksum FROM documents WHERE api_id='1'" == q for q in queries)
    # 부모와 두 자식이 같은 DB의 RO 연결을 동시에 보유한다.
    code = ("from backend.core.metadata_store import MetadataStore; import sys; "
            "store=MetadataStore(sys.argv[1]); print(store.checksum('2'),flush=True); "
            "input(); print(store.checksum('2')); store.close()")
    parent = MetadataStore(metadata)
    assert parent.checksum("1") == checksum
    children = []
    try:
        for _ in range(2):
            child = subprocess.Popen([sys.executable, "-c", code, str(metadata)],
                cwd=str(__import__('pathlib').Path(__file__).resolve().parents[1]),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            children.append(child)
            assert child.stdout.readline().strip() == checksum
        assert parent.checksum("2") == checksum
        for child in children:
            output, error = child.communicate("\n", timeout=10)
            assert child.returncode == 0 and output.strip() == checksum, error
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.communicate()
        parent.close()
