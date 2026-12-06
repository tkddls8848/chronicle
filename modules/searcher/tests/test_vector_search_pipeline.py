from backend.core import config
from backend.indexing.index_builder import _build_search_chunks
from backend.search.faiss_retriever import FAISSRetriever, split_query_intents


def test_split_query_intents_keeps_full_query_and_korean_sub_intents():
    query = "재난 대피소와 실시간 기상 정보"
    assert split_query_intents(query) == [
        query,
        "재난 대피소",
        "실시간 기상 정보",
    ]


def test_single_intent_query_is_not_split():
    assert split_query_intents("미세먼지 측정소") == ["미세먼지 측정소"]


def test_stale_vector_index_is_disabled_before_model_search():
    retriever = FAISSRetriever(eager=False)
    retriever._index = object()
    retriever._embedder = object()
    retriever._index_compatible = False
    retriever._index_warning = "stale index"

    assert retriever.search("여행경보", top_k=5) == []
    assert retriever.search_diagnostics()["index_compatible"] is False
    assert retriever.search_diagnostics()["reason"] == "stale index"


def test_sqlite_chunks_keep_faiss_ordinals_and_join_document_metadata(tmp_path):
    import json
    import sqlite3
    from types import SimpleNamespace
    import pytest
    from backend.core.metadata_store import MetadataStore, write_metadata

    path = tmp_path / "metadata.sqlite3"
    documents = [dict(api_id="1", source="openapi_new", title="first"),
                 dict(api_id="2", source="standard", title="second")]
    chunks = [dict(api_id="2", chunk_type="overview", text_hash="a"),
              dict(api_id="1", chunk_type="overview", text_hash="b"),
              dict(api_id="1", chunk_type="conditions", text_hash="c")]
    write_metadata(path, documents, chunks)
    store = MetadataStore(path)
    assert [store.chunk(i)["api_id"] for i in range(3)] == ["2", "1", "1"]
    assert all("title" not in json.loads(row[0]) for row in store.rows("SELECT payload FROM chunks"))
    with pytest.raises(sqlite3.OperationalError):
        store.connection().execute("DELETE FROM documents")

    retriever = FAISSRetriever(eager=False)
    retriever._metadata = store
    retriever._index_compatible = True
    retriever._index = SimpleNamespace(ntotal=3, search=lambda vectors, k: ([[0.9, 0.8, 0.7]], [[2, 0, 1]]))
    retriever._embedder = SimpleNamespace(encode=lambda texts: texts)
    statements = []
    store.connection().set_trace_callback(statements.append)
    results = retriever.search("quartz", top_k=2)
    assert [(row["api_id"], row["title"], row["text_hash"], row["matched_chunk_type"])
            for row in results] == [("1", "first", "c", "conditions"), ("2", "second", "a", "overview")]
    assert len([s for s in statements if "JOIN documents" in s]) == 1
    # 같은 풀 스레드의 연속 요청은 연결을 재사용하고 다른 스레드와는 나눈다.
    from concurrent.futures import ThreadPoolExecutor
    import threading
    barrier = threading.Barrier(2)
    def connections(_):
        first = store.connection()
        barrier.wait(timeout=10)
        return first, store.connection()
    with ThreadPoolExecutor(max_workers=2) as pool:
        pairs = list(pool.map(connections, range(2)))
    assert all(first is second for first, second in pairs)
    assert pairs[0][0] is not pairs[1][0]
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(store.connection).result() is pool.submit(store.connection).result()
    store.close()


def test_search_chunks_repeat_identity_and_preserve_interface_fields(monkeypatch):
    monkeypatch.setattr(config, "VECTOR_MAX_CHUNKS_PER_DOCUMENT", 12)
    monkeypatch.setattr(config, "VECTOR_CHUNK_MAX_CHARS", 80)
    document = {
        "api_id": "15000001",
        "info": {
            "목록명": "미세먼지 조회",
            "제공기관": "환경기관",
            "분류체계": "환경",
            "키워드": "미세먼지,측정소",
            "설명": "측정소별 실시간 대기질을 제공합니다.",
        },
        "api_spec": {
            "spec_version": 1,
            "source": "data.go.kr_swagger",
            "operations": [
                {
                    "method": "GET",
                    "path": "/air",
                    "summary": "측정소별 실시간 조회",
                    "response_fields": [
                        {"path": "body.items.item.pm10", "name": "pm10", "description": "미세먼지 농도"},
                        {"path": "body.items.item.station", "name": "station", "description": "측정소 이름"},
                    ],
                }
            ],
        },
    }

    chunks = _build_search_chunks(document)
    chunk_types = [chunk_type for chunk_type, _ in chunks]
    assert chunk_types == ["overview", "endpoints", "response_fields"]
    assert all("[제목] 미세먼지 조회" in text for _, text in chunks)
    assert "GET /air" in chunks[1][1]
    assert "미세먼지 농도" in chunks[2][1]


def test_file_data_chunks_use_the_download_url_as_the_endpoint(monkeypatch, file_data_document):
    """파일데이터 연산은 경로가 없다. 엔드포인트 청크는 내려받기 URL로 적는다."""
    monkeypatch.setattr(config, "VECTOR_CHUNK_MAX_CHARS", 650)

    chunks = dict(_build_search_chunks(file_data_document))

    assert set(chunks) == {"overview", "endpoints", "response_fields"}
    assert "GET https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_0001" in chunks["endpoints"]
    assert "보관소 명칭" in chunks["response_fields"]


def test_document_without_api_spec_still_has_an_overview_chunk(document_without_api_spec):
    """api_spec이 null이면 엔드포인트·응답필드 청크만 없다. 개요로 검색된다."""
    chunks = _build_search_chunks(document_without_api_spec)

    assert [chunk_type for chunk_type, _ in chunks] == ["overview"]
    assert "[제목] 전국 도시공원 표준데이터" in chunks[0][1]
