"""빌드 시작 경로와 인덱스 없는 첫 실행을 확인한다."""

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _install_fake_build_dependencies(monkeypatch):
    import numpy as np

    from backend.core import config, faiss_io
    from backend.indexing import index_builder

    class FakeIndex:
        def __init__(self, _dim):
            self.ntotal = 0

        def add(self, embeddings):
            self.ntotal = len(embeddings)

    class FakeOnnxTextEmbedder:
        def __init__(self, _model_path, *, device, max_seq_length):
            self.device = device
            self.max_seq_length = max_seq_length

        def encode(self, batch):
            return np.ones((len(batch), 2), dtype="float32")

    monkeypatch.setitem(sys.modules, "faiss", SimpleNamespace(IndexFlatIP=FakeIndex))
    monkeypatch.setattr(index_builder, "OnnxTextEmbedder", FakeOnnxTextEmbedder)
    monkeypatch.setattr(index_builder, "resolve_device", lambda device: "cpu")
    monkeypatch.setattr(config, "ensure_local_model", lambda: "fake-model")
    monkeypatch.setattr(
        faiss_io,
        "write_index",
        lambda _index, path: Path(path).write_bytes(b"fake-index"),
    )


@pytest.fixture(autouse=True)
def idle_build_status():
    """build_status는 모듈 전역이다. 테스트가 running을 남기면 뒤가 물린다."""
    from backend.indexing.index_builder import build_status

    build_status.update(state="idle", started_at=None, finished_at=None, message="")
    yield
    build_status.update(state="idle", started_at=None, finished_at=None, message="")


def test_second_build_is_rejected_while_one_is_reserved(app_client, monkeypatch):
    """자리 잡기는 스레드가 아니라 엔드포인트에서 끝나야 한다.

    running을 스레드 안에서 세우면, 그 스레드가 뜨기 전에 들어온 두 번째 요청도
    idle을 보고 통과한다. 빌드 두 개가 같은 FAISS·메타데이터 파일을 덮어쓴다.
    여기서는 run_build이 아무것도 하지 않으므로, 스레드가 상태를 세워 주는 일이
    없다. 그래도 두 번째 요청은 막혀야 한다.
    """
    from backend import main

    monkeypatch.setattr(main, "resolve_device", lambda device: "cpu")
    monkeypatch.setattr(main, "run_build", lambda **kwargs: None)

    first = app_client.post("/build", json={"device": "cpu"})
    second = app_client.post("/build", json={"device": "cpu"})

    assert first.json()["ok"] is True
    assert second.json()["ok"] is False
    assert "이미 빌드 중" in second.json()["message"]


def test_device_failure_does_not_hold_the_build_slot(app_client, monkeypatch):
    """디바이스 확인에서 막히면 자리를 잡은 적이 없어야 한다."""
    from backend import main
    from backend.indexing.index_builder import build_status

    def _no_gpu(device):
        raise RuntimeError("CUDA를 쓸 수 없습니다.")

    monkeypatch.setattr(main, "resolve_device", _no_gpu)

    response = app_client.post("/build", json={"device": "gpu"})

    assert response.json()["ok"] is False
    assert build_status.state == "idle"


@pytest.mark.parametrize(
    ("session_providers", "falls_back"),
    [
        # CUDA 라이브러리를 못 찾으면 ONNX Runtime은 경고만 남기고 CPU 세션을 만든다.
        (["CPUExecutionProvider"], True),
        (["CUDAExecutionProvider", "CPUExecutionProvider"], False),
    ],
)
def test_gpu_embedder_refuses_a_cpu_session(tmp_path, monkeypatch, session_providers, falls_back):
    """GPU를 요청했으면 실제 세션도 GPU여야 한다. 조용히 CPU로 돌면 빌드가 몇 배 느려진다."""
    from backend import embedding_runtime

    class FakeSession:
        def __init__(self, _path, providers):
            pass

        def get_providers(self):
            return session_providers

        def get_inputs(self):
            return []

    class FakeTokenizer:
        padding = "set"

        @staticmethod
        def from_file(_path):
            return FakeTokenizer()

        def enable_truncation(self, max_length):
            pass

    monkeypatch.setitem(sys.modules, "onnxruntime", SimpleNamespace(
        get_available_providers=lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"],
        InferenceSession=FakeSession,
    ))
    monkeypatch.setitem(sys.modules, "tokenizers", SimpleNamespace(Tokenizer=FakeTokenizer))
    (tmp_path / "onnx").mkdir()
    (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")
    (tmp_path / "onnx" / "model.onnx").write_bytes(b"fake")

    if falls_back:
        with pytest.raises(RuntimeError, match="CPU"):
            embedding_runtime.OnnxTextEmbedder(tmp_path, device="gpu")
    else:
        assert embedding_runtime.OnnxTextEmbedder(tmp_path, device="gpu").device == "cuda"


def test_failed_build_does_not_publish_build_time(app_client, monkeypatch):
    from backend import main
    from backend.core import config
    from backend.indexing.index_builder import build_status, run_build

    _install_fake_build_dependencies(monkeypatch)
    config.BUILD_MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.BUILD_MANIFEST_PATH.write_text(
        json.dumps({"built_at": "2026-01-01T00:00:00+09:00"}),
        encoding="utf-8",
    )

    def fail_after_artifacts_are_written():
        raise RuntimeError("reload failed")

    run_build(on_complete=fail_after_artifacts_are_written)

    assert build_status.state == "error"
    assert main.index_built_at() == ""


def test_successful_build_publishes_manifest_build_time(app_client, monkeypatch):
    from backend import main
    from backend.core import config
    from backend.indexing.index_builder import build_status, run_build

    _install_fake_build_dependencies(monkeypatch)

    run_build()

    manifest = json.loads(config.BUILD_MANIFEST_PATH.read_text(encoding="utf-8"))
    assert build_status.state == "done"
    assert manifest["built_at"] == main.index_built_at()
    assert manifest["questions"] == build_status.to_dict()["questions"]
    assert manifest["questions"]["applied_documents"] == 0
    assert len(manifest["rules_fingerprint"]) == 64
    assert manifest["documents"]["calculated"] > 0
    from backend.catalog.field_providers import _signature, build_flat_file_index
    from backend.core.metadata_store import ReadDatabase
    database = ReadDatabase(config.STORAGE_DIR / "field_providers.sqlite3")
    try:
        assert database.scalar("SELECT value FROM settings WHERE name='signature'") == _signature(build_flat_file_index())
    finally:
        database.close()
    datetime.fromisoformat(manifest["built_at"])
    assert app_client.get("/health").json()["index_built_at"] == manifest["built_at"]


def test_build_indexes_every_document_type(
    app_client, monkeypatch, apidata_root_with_new_document_types
):
    """표준데이터·파일데이터도 같은 색인 경로를 탄다. 명세가 없는 문서도 빠지지 않는다."""
    from backend.core import config
    from backend.indexing.index_builder import build_status, run_build

    _install_fake_build_dependencies(monkeypatch)
    monkeypatch.setattr(config, "APIDATA_ROOT", apidata_root_with_new_document_types)

    run_build()

    assert build_status.state == "done"
    from backend.core.metadata_store import MetadataStore
    rows = list(MetadataStore(config.STORAGE_META_PATH).documents())
    by_id = {row["api_id"]: row for row in rows}
    assert by_id["15017322"]["source"] == "standard"
    assert by_id["15017322"]["endpoint_count"] == 1
    assert by_id["15000593"]["source"] == "fileData_csv"
    assert by_id["15000593"]["endpoint_count"] == 2
    assert by_id["15076347"]["source"] == "fileData_api"
    assert by_id["15076347"]["endpoint_count"] == 1
    # 명세가 없는 문서도 메타데이터만으로 색인된다.
    assert by_id["15012892"]["source"] == "standard"
    assert by_id["15012892"]["endpoint_count"] == 0
    assert by_id["15012892"]["title"] == "전국 도시공원 표준데이터"
    assert all(row["source_checksum"].startswith("sha256:") for row in rows)


def test_app_imports_without_an_index_on_a_cp949_pipe(tmp_path):
    """인덱스가 없는 첫 실행에서 앱이 기동해야 한다.

    안내 문구에는 cp949로 인코딩되지 않는 문자가 있다. stdout이 파이프면
    (콘솔 리다이렉트·서비스 실행) 그 print가 UnicodeEncodeError를 내는데,
    하필 예외 처리 안에서 터지므로 backend.main import 자체가 끊긴다.
    """
    environment = {
        **os.environ,
        "PYTHONIOENCODING": "cp949",
        "NARA_SEARCH_STORAGE_DIR": str(tmp_path / "empty-storage"),
    }
    environment.pop("PYTHONUTF8", None)

    result = subprocess.run(
        [sys.executable, "-c", "import backend.main; print('imported')"],
        cwd=str(PROJECT_ROOT),
        env=environment,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert b"imported" in result.stdout
