"""재생성은 바뀐 청크만 임베딩하고, 조회 조건 청크·문서 요약을 색인에 싣는다."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from backend.core import config, faiss_io
from backend.indexing import index_builder

TRADE_DOC = {
    "api_id": "15126469",
    "crawled_url": "https://www.data.go.kr/data/15126469/openapi.do",
    "info": {"목록명": "아파트 매매 실거래가 자료", "제공기관": "국토교통부", "설명": "아파트 매매 신고 자료"},
    "api_spec": {"spec_version": 1, "source": "data.go.kr_swagger", "operations": [{
        "operation_id": "getRTMSDataSvcAptTrade", "method": "GET", "path": "/getRTMSDataSvcAptTrade",
        "url": "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade",
        "summary": "아파트 매매 실거래가 조회",
        "request_params": [
            {"name": "LAWD_CD", "description": "법정동코드 10자리 중 앞 5자리", "example": "11110", "required": True},
            {"name": "DEAL_YMD", "description": "계약년월(6자리)", "example": "201512", "required": True},
        ],
        "response_fields": [{"name": "dealAmount", "description": "거래금액(만원)"}],
    }]},
}


class FakeIndex:
    def __init__(self, dim):
        self.vectors = np.zeros((0, dim), dtype="float32")

    @property
    def ntotal(self):
        return len(self.vectors)

    def add(self, embeddings):
        self.vectors = np.vstack([self.vectors, embeddings]).astype("float32")

    def reconstruct_n(self, start, count):
        return self.vectors[start:start + count]


class CountingEmbedder:
    encoded: list = []

    def __init__(self, _model_path, *, device="cpu", max_seq_length=256):
        pass

    def encode(self, batch):
        CountingEmbedder.encoded.extend(batch)
        out = np.array([[float(len(text)), float(sum(map(ord, text)) % 97), 1.0] for text in batch], dtype="float32")
        return out / np.linalg.norm(out, axis=1, keepdims=True)


@pytest.fixture
def build_env(monkeypatch, tmp_path):
    root = tmp_path / "api_storage"
    (root / "openapi_new").mkdir(parents=True)
    (root / "openapi_new" / "15126469.json").write_text(json.dumps(TRADE_DOC, ensure_ascii=False), encoding="utf-8")
    storage = tmp_path / "storage"
    monkeypatch.setattr(config, "APIDATA_ROOT", root)
    monkeypatch.setattr(config, "STORAGE_DIR", storage)
    monkeypatch.setattr(config, "FAISS_INDEX_PATH", storage / "faiss.index")
    monkeypatch.setattr(config, "STORAGE_META_PATH", storage / "metadata.sqlite3")
    monkeypatch.setattr(config, "BUILD_MANIFEST_PATH", storage / "build_manifest.json")
    monkeypatch.setattr(config, "ensure_local_model", lambda: "fake-model")
    monkeypatch.setitem(sys.modules, "faiss", SimpleNamespace(IndexFlatIP=FakeIndex))
    monkeypatch.setattr(index_builder, "OnnxTextEmbedder", CountingEmbedder)
    monkeypatch.setattr(index_builder, "resolve_device", lambda device: "cpu")
    saved = {}
    monkeypatch.setattr(faiss_io, "write_index", lambda index, path: (saved.__setitem__(str(path), index), Path(path).write_bytes(b"x")))
    monkeypatch.setattr(faiss_io, "read_index", lambda path: saved[str(path)])
    CountingEmbedder.encoded = []
    yield root, storage
    index_builder.build_status.update(state="idle")


def _rows(path, chunks=False):
    from backend.core.metadata_store import MetadataStore
    store = MetadataStore(path)
    try:
        return [store.chunk(i) for i in range(store.chunk_count())] if chunks else list(store.documents())
    finally:
        store.close()


def test_conditions_chunk_and_facets_reach_the_index(build_env):
    _, storage = build_env

    index_builder.run_build()

    rows = _rows(storage / "metadata.sqlite3", chunks=True)
    assert [row["chunk_type"] for row in rows][:2] == ["overview", "conditions"]
    assert all(row["text_hash"] for row in rows)
    [meta] = _rows(storage / "metadata.sqlite3")
    assert meta["callable"] == ["portal_key"]
    assert (meta["region_codes"], meta["periods"], meta["sweepable"]) == (["sigungu5"], ["YM"], True)
    assert meta["conditions"] == "[조회 조건] 지역 시군구 코드(5자리) / 기간 월별"


def test_second_build_reuses_every_unchanged_vector(build_env):
    root, storage = build_env
    index_builder.run_build()
    first = len(CountingEmbedder.encoded)
    CountingEmbedder.encoded = []

    index_builder.run_build()
    assert CountingEmbedder.encoded == []
    assert first == len(_rows(storage / "metadata.sqlite3", chunks=True))

    changed = {**TRADE_DOC, "info": {**TRADE_DOC["info"], "설명": "바뀐 설명"}}
    (root / "openapi_new" / "15126469.json").write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
    index_builder.run_build()
    assert len(CountingEmbedder.encoded) == 1  # 설명이 든 개요 청크 하나만 다시 만든다


def test_coverage_map_is_rewritten_with_every_build_and_bound_to_its_generation(build_env):
    from backend.catalog.coverage_map import lookup
    root, storage = build_env
    path = storage / "metadata.sqlite3"
    index_builder.run_build()
    first = lookup(path, "11110", "sigungu")
    assert first["map"]["complete"] and first["population"] == 1 and first["unknown"] == 1  # 중앙부처 문서는 범위 미상이다

    # 증분 재색인(캐시 재사용)도 지도를 새로 쓰고, 문서가 바뀌면 세대가 달라진다
    index_builder.run_build()
    assert lookup(path, "11110", "sigungu")["map"] == first["map"]
    changed = {**TRADE_DOC, "info": {**TRADE_DOC["info"], "제공기관": "서울특별시 종로구"}}
    (root / "openapi_new" / "15126469.json").write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
    index_builder.run_build()
    found = lookup(path, "11110", "sigungu")
    assert found["map"]["complete"] and found["map"]["generation"] != first["map"]["generation"]
    assert [row["api_id"] for row in found["jurisdiction"]] == ["15126469"] and found["unknown"] == 0


def test_legacy_index_without_hashes_is_adopted_only_when_samples_match(build_env):
    _, storage = build_env
    index_builder.run_build()
    rows = _rows(storage / "metadata.sqlite3", chunks=True)
    legacy = [{k: v for k, v in row.items() if k != "text_hash"} for row in rows]
    from backend.core.metadata_store import write_metadata
    write_metadata(storage / "metadata.sqlite3", _rows(storage / "metadata.sqlite3"),
                   [{k: row[k] for k in ("api_id", "chunk_type", "chunk_index")} for row in legacy])
    CountingEmbedder.encoded = []

    index_builder.run_build()

    # 표본 대조에 쓴 임베딩만 있고 본 임베딩은 없다.
    assert len(CountingEmbedder.encoded) == len(rows)
    assert {row["text_hash"] for row in _rows(storage / "metadata.sqlite3", chunks=True)} == {row["text_hash"] for row in rows}


def test_legacy_vectors_that_do_not_match_are_rebuilt(build_env, monkeypatch):
    _, storage = build_env
    index_builder.run_build()
    rows = _rows(storage / "metadata.sqlite3", chunks=True)
    legacy = [{k: v for k, v in row.items() if k != "text_hash"} for row in rows]
    from backend.core.metadata_store import write_metadata
    write_metadata(storage / "metadata.sqlite3", _rows(storage / "metadata.sqlite3"),
                   [{k: row[k] for k in ("api_id", "chunk_type", "chunk_index")} for row in legacy])
    stale = faiss_io.read_index(config.FAISS_INDEX_PATH)
    stale.vectors = np.tile(np.array([[1.0, 0.0, 0.0]], dtype="float32"), (len(rows), 1))
    CountingEmbedder.encoded = []

    index_builder.run_build()

    assert len(CountingEmbedder.encoded) == 2 * len(rows)  # 표본 대조 + 전부 다시 임베딩


def test_file_profile_changes_only_embed_changed_profile_chunk(build_env, file_data_document):
    root, storage = build_env
    directory = root / "fileData_csv"
    directory.mkdir()
    path = directory / "15000593.json"
    path.write_text(json.dumps(file_data_document), encoding="utf-8")
    index_builder.run_build()
    before = _rows(storage / "metadata.sqlite3", chunks=True)
    CountingEmbedder.encoded = []

    profile = {"status": "ok", "mode": "sample", "columns": [{"name": "데이터기준일자",
        "top_values": [{"value": "2026-10-01", "count": 2}]}], "constant_columns": ["데이터기준일자"]}
    file_data_document["file_profiles"] = {"자전거.csv": profile}
    path.write_text(json.dumps(file_data_document), encoding="utf-8")
    index_builder.run_build()
    assert index_builder.build_status.state == "done"
    assert len(CountingEmbedder.encoded) == 1
    assert "2026-10-01" in CountingEmbedder.encoded[0]
    after = _rows(storage / "metadata.sqlite3", chunks=True)
    assert {row["text_hash"] for row in before} <= {row["text_hash"] for row in after}

    CountingEmbedder.encoded = []
    profile["profiled_at"] = "2026-10-12T00:00:00Z"
    path.write_text(json.dumps(file_data_document), encoding="utf-8")
    index_builder.run_build()
    assert CountingEmbedder.encoded == []

    profile["columns"][0]["top_values"][0]["value"] = "2026-10-02"
    path.write_text(json.dumps(file_data_document), encoding="utf-8")
    index_builder.run_build()
    assert len(CountingEmbedder.encoded) == 1
    assert "2026-10-02" in CountingEmbedder.encoded[0]



def test_coverage_and_field_names_change_without_changing_embedding_chunks():
    import copy
    before = index_builder._build_search_chunks(TRADE_DOC)
    changed = copy.deepcopy(TRADE_DOC)
    changed["info"].update({"공간범위": "전국", "시간범위": "2020~2025", "전체행": "12345"})
    changed["api_spec"]["operations"][0]["response_fields"][0]["name"] = "anotherMeasure"
    changed["jsonld_datasets"] = [{"variableMeasured": [{"name": "관측온도", "unitText": "℃"}]}]
    assert index_builder._build_search_chunks(changed) == before
    meta = index_builder._extract_metadata(changed, config.APIDATA_ROOT / "openapi_new" / "19999999.json")
    assert meta["coverage"]["region"]["level"] == "sigungu"
    assert meta["coverage"]["time"]["granularity"] == "month"
    assert meta["coverage"]["rows"] == 12345
    assert "anotherMeasure" in meta["fields"] and "관측온도" in meta["fields"]


def test_coverage_report_counts_document_types_and_missing_coverage():
    from backend.indexing.coverage_report import coverage_distribution
    result = coverage_distribution([
        {"source": "fileData_csv", "coverage": {"region": {"level": "address"}, "time": {"granularity": "month"}}},
        {"source": "fileData_csv"}, {"source": "openapi_new", "coverage": {"region": {"level": "none"}}}])
    assert result["fileData_csv"] == {"documents": 2, "level": {"address": 1, "unknown": 1},
        "granularity": {"month": 1, "unknown": 1}, "region_unknown_ratio": 0.5, "time_unknown_ratio": 0.5}
    assert result["openapi_new"]["time_unknown_ratio"] == 1


def test_metadata_only_rebuild_reuses_existing_vectors(build_env):
    root, storage = build_env
    index_builder.run_build()
    CountingEmbedder.encoded = []
    doc_path = root / "openapi_new" / "15126469.json"
    changed = json.loads(doc_path.read_text(encoding="utf-8"))
    changed["info"]["전체행"] = "12000"
    changed["api_spec"]["operations"][0]["response_fields"][0]["name"] = "anotherMeasure"
    doc_path.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
    index_builder.run_build()
    assert index_builder.build_status.state == "done"
    assert CountingEmbedder.encoded == []
    [meta] = _rows(storage / "metadata.sqlite3")
    assert meta["coverage"]["rows"] == 12000 and "anotherMeasure" in meta["fields"]


def _question_generation(storage, name="generation-a", *, stale=False, mismatch=False, complete=True):
    from backend.indexing.doc2query.inputs import make_input
    directory = storage / "doc2query" / name
    directory.mkdir(parents=True)
    row = make_input(TRADE_DOC, "openapi_new")
    identity = dict(prompt_sha256="test-prompt", questions=3, input_version=3)
    (directory / "inputs.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    (directory / "state.json").write_text(json.dumps(dict(identity=identity, selection={"sample": None, "seed": 0},
        requests={"job": {"status": "done" if complete else "ready"}}, batches=[])), encoding="utf-8")
    record = dict(service_id=row["service_id"], input_sha256="old" if stale else row["input_sha256"],
                  questions=["quartz"], generator="ollama", model="test-model", prompt_sha256=identity["prompt_sha256"])
    if mismatch:
        record["prompt_sha256"] = "other-prompt"
    (directory / "questions.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
    return directory


@pytest.mark.parametrize("case,applied,stale", [("valid", 1, 0), ("stale", 0, 1),
    ("mismatch", 0, 0), ("absent", 0, 0), ("disabled", 1, 0)])
def test_questions_build_binding_and_embedding_reuse(build_env, monkeypatch, case, applied, stale):
    _, storage = build_env
    monkeypatch.setattr(config, "DOC2QUERY_GENERATION", "generation-a", raising=False)
    if case == "disabled":
        monkeypatch.setattr(config, "BM25_QUESTIONS_WEIGHT", 0)
    index_builder.run_build()
    before = _rows(storage / "metadata.sqlite3", chunks=True)
    CountingEmbedder.encoded = []
    if case != "absent":
        _question_generation(storage, stale=case == "stale", mismatch=case == "mismatch")
    index_builder.run_build()
    assert index_builder.build_status.state == "done"
    [meta] = _rows(storage / "metadata.sqlite3")
    assert meta["questions"] == ("quartz" if applied else "")
    report = json.loads((storage / "build_manifest.json").read_text(encoding="utf-8"))["questions"]
    assert report["applied_documents"] == applied
    assert report["stale_documents"] == stale
    assert report["generation_id"] == (None if case == "absent" else "generation-a")
    assert CountingEmbedder.encoded == []
    assert [r["text_hash"] for r in before] == [r["text_hash"] for r in _rows(storage / "metadata.sqlite3", chunks=True)]
    index_builder.run_build(incremental=True)  # 세대 결속 캐시를 만든다.
    index_builder.run_build(incremental=True)
    cached_report = json.loads((storage / "build_manifest.json").read_text(encoding="utf-8"))
    assert cached_report["documents"] == {"reused": 1, "calculated": 0}
    assert cached_report["questions"] == report
    from backend.search.lexical_retriever import LexicalRetriever
    assert bool(LexicalRetriever().search("quartz")) == (bool(applied) and case != "disabled")
    monkeypatch.setattr(config, "STORAGE_META_PATH", storage / "missing.sqlite3")
    assert bool(LexicalRetriever().search("quartz")) == (bool(applied) and case != "disabled")


def test_questions_latest_complete_and_apidata_fallback(build_env, monkeypatch):
    import os
    from backend.search.lexical_retriever import LexicalRetriever
    _, storage = build_env
    monkeypatch.setattr(config, "DOC2QUERY_GENERATION", "", raising=False)
    old = _question_generation(storage, "old")
    newest = _question_generation(storage, "new")
    pending = _question_generation(storage, "pending", complete=False)
    for directory, stamp in [(old, 100), (newest, 200), (pending, 300)]:
        os.utime(directory / "questions.jsonl", (stamp, stamp))
    assert LexicalRetriever().search("quartz")
    index_builder.run_build()
    report = json.loads(config.BUILD_MANIFEST_PATH.read_text(encoding="utf-8"))["questions"]
    assert report["generation_id"] == "new"
    assert LexicalRetriever().corpus_source() == "storage_metadata_verified"
    assert LexicalRetriever().search("quartz")
    monkeypatch.setattr(config, "DOC2QUERY_GENERATION", "old")
    index_builder.run_build()
    report = json.loads(config.BUILD_MANIFEST_PATH.read_text(encoding="utf-8"))["questions"]
    assert report["generation_id"] == "old"


@pytest.mark.parametrize("change,calculated,reused", [
    ("none", 0, 2), ("one", 1, 1), ("new", 1, 2),
    ("delete", 0, 1), ("rules", 2, 0), ("full", 2, 0),
    ("missing_manifest", 2, 0), ("missing_cache", 2, 0),
    ("corrupt_cache", 1, 1),
    ("chunk_limit", 2, 0), ("questions", 2, 0), ("whitespace", 0, 2),
])
def test_document_incremental_matches_full_build(build_env, monkeypatch, change, calculated, reused):
    """입력/규칙 결속과 삭제·신규·전체 계산을 같은 문서/청크/FAISS 순서로 검증한다."""
    import copy
    import sqlite3
    root, storage = build_env
    second = copy.deepcopy(TRADE_DOC)
    second["api_id"] = "15126470"
    second["info"]["설명"] = "다른 문서 설명"
    second_path = root / "openapi_new" / "15126470.json"
    second_path.write_text(json.dumps(second, ensure_ascii=False), encoding="utf-8")
    index_builder.run_build(incremental=True)
    assert index_builder.build_status.state == "done"
    if change == "one":
        second["info"]["설명"] = "길이가 달라진 문서 설명"
        second_path.write_text(json.dumps(second, ensure_ascii=False), encoding="utf-8")
    elif change == "new":
        second["api_id"] = "15126471"
        (second_path.parent / "15126471.json").write_text(json.dumps(second), encoding="utf-8")
    elif change == "delete":
        second_path.unlink()
    elif change == "rules":
        original = index_builder.rules_fingerprint
        monkeypatch.setattr(index_builder, "rules_fingerprint", lambda q: original(q) + "changed")
    elif change == "missing_manifest":
        config.BUILD_MANIFEST_PATH.unlink()
    elif change == "missing_cache":
        with sqlite3.connect(config.STORAGE_META_PATH) as conn:
            conn.execute("DROP TABLE build_inputs")
    elif change == "corrupt_cache":
        with sqlite3.connect(config.STORAGE_META_PATH) as conn:
            conn.execute("UPDATE build_inputs SET chunks='\"invalid\"' WHERE api_id=?", (second["api_id"],))
    elif change == "chunk_limit":
        monkeypatch.setattr(config, "VECTOR_MAX_CHUNKS_PER_DOCUMENT", 2)
    elif change == "questions":
        _question_generation(storage)
        monkeypatch.setattr(config, "DOC2QUERY_GENERATION", "generation-a")
    elif change == "whitespace":
        second_path.write_text(json.dumps(second, indent=4, sort_keys=True), encoding="utf-8")

    calls = []
    original_chunks = index_builder._build_search_chunks
    def chunks(doc, source=None):
        calls.append(doc["api_id"])
        return original_chunks(doc, source)
    monkeypatch.setattr(index_builder, "_build_search_chunks", chunks)
    index_builder.run_build(incremental=change != "full")
    assert index_builder.build_status.state == "done"
    assert len(calls) == calculated
    if change == "one":
        assert calls == ["15126470"]
    manifest = json.loads(config.BUILD_MANIFEST_PATH.read_text(encoding="utf-8"))
    assert manifest["documents"] == {"calculated": calculated, "reused": reused}

    def snapshot():
        with sqlite3.connect(config.STORAGE_META_PATH) as conn:
            rows = [conn.execute(f"SELECT * FROM {table} ORDER BY ordinal").fetchall()
                    for table in ("documents", "chunks")]
        index = faiss_io.read_index(config.FAISS_INDEX_PATH)
        vectors = index.reconstruct_n(0, index.ntotal).copy()
        report = json.loads(config.BUILD_MANIFEST_PATH.read_text(encoding="utf-8"))["questions"]
        return rows, vectors, report
    before = snapshot()
    index_builder.run_build(incremental=False)
    assert index_builder.build_status.state == "done"
    after = snapshot()
    assert before[0] == after[0]
    np.testing.assert_array_equal(before[1], after[1])
    assert before[2] == after[2]


def test_rule_sources_and_question_record_content_invalidate_cache(build_env, monkeypatch):
    from backend.indexing.build_cache import rules_fingerprint
    from backend.indexing.doc2query.binding import QuestionBinding
    binding = QuestionBinding(generation_id="same", records={"id": {"questions": ["a"]}})
    before = rules_fingerprint(binding)
    binding.records["id"]["questions"] = ["b"]
    assert rules_fingerprint(binding) != before
    before = rules_fingerprint(binding)
    read = Path.read_bytes
    def changed_source(path):
        content = read(path)
        return content + b"\n# changed rule" if path.name == "semantics_values.py" else content
    monkeypatch.setattr(Path, "read_bytes", changed_source)
    assert rules_fingerprint(binding) != before
