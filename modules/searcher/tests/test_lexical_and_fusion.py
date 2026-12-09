"""어휘 색인은 현재 원문과 맞는 메타데이터만 사용한다."""

import pytest

from backend.core import config
from backend.search.lexical_retriever import LexicalRetriever


@pytest.mark.parametrize("query,expected", [
    ("미세먼지 실시간 대기오염", [("15000001", 10.6209), ("15000003", 0.7925)]),
    ("지하철 도착 실시간", [("15000002", 1.8528), ("15000001", 1.803)]),
    ("미세먼지 기온", [("15000001", 4.4202)]),
    ("기온 미세먼지", [("15000001", 4.4202)]),
    ("실시간", [("15000001", 1.803)]),
    ("없는낱말", []),
])
def test_lexical_scan_baseline_order_and_scores(monkeypatch, fixture_apidata_dir, query, expected):
    # R16: 역색인 도입 전 전체 순회 검색기로 얻은 순서와 반환 점수다(당시 fields 가중치 0.5).
    monkeypatch.setattr(config, "BM25_FIELDS_WEIGHT", 0.5)
    monkeypatch.setattr(config, "APIDATA_ROOT", fixture_apidata_dir)
    monkeypatch.setattr(config, "STORAGE_META_PATH", fixture_apidata_dir / "missing.jsonl")
    retriever = LexicalRetriever()
    for _ in range(2):
        assert [(row["api_id"], row["score"]) for row in retriever.search(query, 20)] == expected
    retriever.reload()
    assert [(row["api_id"], row["score"]) for row in retriever.search(query, 20)] == expected


@pytest.mark.parametrize("query", ["quartz amber", "amber quartz", "quartz quartz missing", "missing"])
@pytest.mark.parametrize("storage", ["memory", "sqlite"])
def test_lexical_matches_dense_scan_including_unrounded_scores(monkeypatch, tmp_path, query, storage):
    import math

    from backend.search import lexical_retriever as lexical
    from backend.search.relevance import QueryRelevance, TopicCoverage

    # 동점은 문서 순서, 소수 TF는 원래 덧셈 순서를 보존해야 한다.
    rows = [dict(api_id=str(i), title=title, fields=fields, questions=questions)
            for i, (title, fields, questions) in enumerate([
                ("기관_quartz", "amber amber", "quartz amber"),
                ("기관_amber", "quartz", "amber"),
                ("기관_quartz", "amber amber", "quartz amber"),
                ("기관_unused", "", ""),
            ])]
    corpus = rows
    statements = []
    if storage == "sqlite":
        from backend.core.metadata_store import MetadataStore, write_metadata
        path = tmp_path / "metadata.sqlite3"
        write_metadata(path, rows)
        corpus = MetadataStore(path).documents()
        corpus.store.connection().set_trace_callback(statements.append)
    monkeypatch.setattr(lexical, "_load_current_corpus", lambda: (corpus, "fixture"))
    monkeypatch.setattr(config, "BM25_FIELDS_WEIGHT", 0.5)
    monkeypatch.setattr(config, "BM25_QUESTIONS_WEIGHT", 0.25)
    freqs = [lexical._doc_tokens(row) for row in rows]
    lengths = [sum(freq.values()) for freq in freqs]
    average = sum(lengths) / len(lengths)
    scores = [0.0] * len(rows)
    for token in lexical.query_tokens(query):
        df = sum(token in freq for freq in freqs)
        if not df:
            continue
        idf = math.log(1.0 + (len(rows) - df + 0.5) / (df + 0.5))
        for idx, freq in enumerate(freqs):
            tf = freq.get(token)
            if tf:
                norm = config.BM25_K1 * (1 - config.BM25_B + config.BM25_B * lengths[idx] / (average or 1.0))
                scores[idx] += idf * tf * (config.BM25_K1 + 1) / (tf + norm)
    matched = [i for i, score in enumerate(scores) if score > 0]
    coverage = TopicCoverage(QueryRelevance(query, []).topics, [rows[i] for i in matched])
    expected = sorted(matched, key=lambda i: scores[i] * (0.2 + 0.8 * coverage.strength(rows[i])), reverse=True)
    # 반올림 전 값도 완전히 같아야 한다. 속도는 단위 테스트에서 단언하지 않는다.
    monkeypatch.setattr(lexical, "round", lambda value, digits: value, raising=False)
    retriever = LexicalRetriever()
    retriever._ensure_loaded()
    for _ in range(2):
        statements.clear()
        assert retriever.search(query, 20) == [dict(rows[i], score=scores[i]) for i in expected]
        if storage == "sqlite":
            assert len([s for s in statements if "payload FROM documents" in s]) == bool(expected)
            assert not any("json_extract" in s for s in statements)


@pytest.mark.parametrize("scores,strengths,limit", [
    # BM25 동점·최종 점수 동점이 섞여도 코퍼스 순서로 가른다.
    ([3.0, 3.0, 2.0, 2.0, 1.0, 1.0, 0.5], [0.0, 1.0, 1.0, 0.0, 1.0, 1.0, 1.0], 3),
    # 덮임이 낮은 상위 BM25를 덮임이 높은 하위 BM25가 넘는다(끊는 지점보다 뒤의 후보가 들어온다).
    ([10.0, 9.0, 8.0, 3.0, 2.5, 2.4, 0.1], [0.0, 0.0, 0.0, 1.0, 1.0, 1.0, 1.0], 4),
    # 최종 점수가 BM25와 같은 후보(덮임 1)는 끊는 기준과 동점이어도 빠지지 않는다.
    ([2.0, 1.0, 1.0, 1.0, 1.0], [1.0, 0.0, 1.0, 1.0, 1.0], 2),
    ([float(i % 7) + 0.25 for i in range(60)], [((i * 37) % 11) / 10 for i in range(60)], 10),
])
def test_top_by_coverage_equals_full_sort_prefix(scores, strengths, limit):
    from backend.search.lexical_retriever import top_by_coverage

    matched = list(range(len(scores)))
    score_of = dict(enumerate(scores))
    expected = sorted(matched, key=lambda i: scores[i] * (0.2 + 0.8 * strengths[i]), reverse=True)[:limit]
    assert top_by_coverage(matched, score_of, strengths.__getitem__, limit) == expected


def test_topic_field_cache_reuses_loaded_records_and_resets_on_reload(monkeypatch):
    from backend.search import lexical_retriever as lexical, relevance

    rows = [dict(api_id="1", title="기관_Quartz", description="AMBER", keywords="", file_profile_text="")]
    monkeypatch.setattr(lexical, "_load_current_corpus", lambda: (rows, "fixture"))
    normalizations = []
    normalize = relevance._topic_text

    def counted(text):
        normalizations.append(text)
        return normalize(text)

    monkeypatch.setattr(relevance, "_topic_text", counted)
    retriever = LexicalRetriever()
    assert retriever.corpus_size() == 1
    assert len(normalizations) == 4
    assert retriever.search("quartz") == retriever.search("quartz")
    assert len(normalizations) == 4
    # ID가 같아도 다른 dict의 벡터 메타데이터는 캐시와 결속하지 않는다.
    vector = dict(rows[0], title="기관_Amber", description="")
    cached = relevance.TopicCoverage(["quartz", "amber"], [rows[0], vector], field_cache=retriever._topic_fields)
    plain = relevance.TopicCoverage(["quartz", "amber"], [rows[0], vector])
    assert cached.weights == plain.weights
    assert cached.ratio(vector) == plain.ratio(vector)
    assert cached.strength(vector) == plain.strength(vector)
    assert rows[0]["title"] == "기관_Quartz"
    retriever.reload()
    assert retriever._topic_fields == {} and retriever._postings == {}
    before = len(normalizations)
    retriever.search("quartz")
    assert len(normalizations) == before + 4


def test_topic_ratio_is_reused_within_evidence_but_not_for_unseen_metadata():
    from backend.search.relevance import TopicCoverage

    row = dict(api_id="1", title="기관_quartz")
    coverage = TopicCoverage(["quartz", "amber"], [row])
    iterations = []

    class CountedWeights(list):
        def __iter__(self):
            iterations.append(True)
            return super().__iter__()

    coverage.weights = CountedWeights(coverage.weights)
    ratio = coverage.ratio(row)
    assert coverage.ratio(dict(row)) == ratio
    assert coverage.strength(row) == min(1.0, 2.0 * ratio)
    assert len(iterations) == 1
    # evidence 밖의 같은 ID라도 필드가 다르면 기존 계산 결과를 각각 보존한다.
    assert coverage.ratio(dict(api_id="2", title="기관_quartz")) > 0
    assert coverage.ratio(dict(api_id="2", title="기관_unused")) == 0
    assert TopicCoverage([], [row]).strength(row) == 0


@pytest.mark.parametrize("topics,evidence", [
    # 제목·키워드에 있으면 세고, 설명에만 있으면 세지 않는다. 한 문서에 두 번 나와도 한 번이다.
    (["quartz", "amber", "없는말"], [dict(api_id="1", title="quartz quartz"), dict(api_id="2", keywords="amber"),
                                    dict(api_id="3", description="quartz amber"), dict(api_id="4", title="amberquartz")]),
    # 같은 ID의 근거가 여럿이면 ID 하나로 센다. 정규식 특수문자·빈 주제어도 문자 그대로 센다.
    (["a.b", "(x", "", "기관"], [dict(api_id="1", title="a.b"), dict(api_id="1", keywords="(x"),
                                dict(api_id="2", title="axb 기관"), dict(api_id="3", title="기관")]),
])
def test_topic_weights_count_documents_whose_title_or_keywords_hold_the_topic(topics, evidence):
    import math

    from backend.search.relevance import TopicCoverage

    coverage = TopicCoverage(topics, evidence)
    groups: dict[str, list] = {}
    for item in evidence:
        groups.setdefault(item["api_id"], []).append(TopicCoverage._fields(item))
    expected = []
    for topic in topics:
        frequency = sum(any(topic in title or topic in keywords for title, keywords, _, _ in texts) for texts in groups.values())
        expected.append(math.log1p(len(groups) / frequency) if frequency else 0.25)
    assert coverage.weights == expected
    # 검색기가 미리 만든 머리 문자열로 받는 경로도 ID가 겹치지 않으면 같은 가중치·덮임을 낸다.
    if len(groups) == len(evidence):
        from backend.search.relevance import topic_head
        prepared = TopicCoverage.prepared(topics, {item["api_id"]: item for item in evidence},
                                          "\x00".join(topic_head(TopicCoverage._fields(item)) for item in evidence),
                                          field_cache={})
        assert prepared.weights == expected
        assert [prepared.strength(item) for item in evidence] == [coverage.strength(item) for item in evidence]


@pytest.mark.parametrize("evidence", [[], [
    dict(api_id="1", title="기관_quartz", description="amber"),
    dict(api_id="1", keywords="amber", file_profile_text="quartz"),
    dict(api_id="2", description="quartz", file_profile_text="amber"),
]])
def test_topic_strength_matches_field_credit_scan(evidence):
    from backend.search.relevance import TopicCoverage
    coverage = TopicCoverage(["quartz", "amber", "missing"], evidence)
    for record in [*evidence, dict(api_id="unseen", keywords="quartz", file_profile_text="amber")]:
        texts = [coverage._fields(r) for r in evidence if r["api_id"] == record["api_id"]] or [coverage._fields(record)]
        expected = sum(weight * max((credit for fields in texts for text, credit in zip(fields, (1.0, 0.75, 0.25, 0.1))
                                     if topic in text), default=0.0)
                       for topic, weight in zip(coverage.topics, coverage.weights)) / coverage._weight_sum
        primary = any(topic in text for fields in texts for text in fields[:2] for topic in coverage.topics)
        assert coverage.ratio(record) == expected
        assert coverage.strength(record) == (min(1.0, 2.0 * expected) if primary else expected)


def test_lexical_prefers_authoritative_apidata_over_stale_storage_metadata(
    monkeypatch, fixture_apidata_dir, tmp_path
):
    import json

    from backend.core import config

    meta_path = tmp_path / "storage" / "metadata.sqlite3"
    meta_path.parent.mkdir(parents=True)
    from backend.core.metadata_store import write_metadata
    write_metadata(meta_path, [{"api_id": "77777777", "title": "stale metadata"}])
    monkeypatch.setattr(config, "APIDATA_ROOT", fixture_apidata_dir)
    monkeypatch.setattr(config, "STORAGE_META_PATH", meta_path)

    retriever = LexicalRetriever()
    assert retriever.corpus_source() == "apidata_scan"
    assert retriever.corpus_size() == 3
    assert retriever.search("메타데이터") == []


@pytest.mark.parametrize("query,expected", [
    ("체불사업주 명단공개 대표자명 상호 주소 체불액", "19000022"),
    ("다단계판매사업자 대표자명 상호", "19000021"),
])
def test_lexical_subject_coverage_before_candidate_cut(monkeypatch, query, expected):
    from backend.search import lexical_retriever as lexical

    rows = [dict(api_id="19000021", title="기관_다단계판매사업자", description="대표자명 상호 주소 체불액 명단공개 대표자명 상호 주소 체불액")]
    rows += [dict(api_id=str(19000030 + i), title=f"기관{i}_체불사업주 현황") for i in range(8)]
    rows += [dict(api_id="19000022", title="기관_체불사업주 명단공개", description="공개 자료")]
    monkeypatch.setattr(lexical, "_load_current_corpus", lambda: (rows, "fixture"))
    assert LexicalRetriever().search(query, top_k=1)[0]["api_id"] == expected


def test_lexical_uses_metadata_when_inventory_exactly_matches(
    monkeypatch, fixture_apidata_dir, tmp_path
):
    import json

    from backend.indexing.index_builder import _extract_metadata

    meta_path = tmp_path / "storage" / "metadata.sqlite3"
    meta_path.parent.mkdir(parents=True)
    records = []
    for path in sorted((fixture_apidata_dir / "openapi_new").glob("*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        records.append(_extract_metadata(doc, path))
    from backend.core.metadata_store import write_metadata
    write_metadata(meta_path, records)
    monkeypatch.setattr(config, "APIDATA_ROOT", fixture_apidata_dir)
    monkeypatch.setattr(config, "STORAGE_META_PATH", meta_path)

    retriever = LexicalRetriever()
    assert retriever.corpus_source() == "storage_metadata_verified"
    assert retriever.corpus_size() == 3



def test_fields_slot_searches_names_variables_and_standard_items(monkeypatch):
    from pathlib import Path
    from backend.indexing.index_builder import _extract_metadata
    from backend.search import lexical_retriever as lexical
    doc = {"api_id": "19999991", "info": {"목록명": "자료 목록"},
           "api_spec": {"operations": [{"response_fields": [{"name": "oxygenMeasure", "description": "산소 측정값"}]}]},
           "jsonld_datasets": [{"variableMeasured": [{"name": "수소농도"}]}],
           "standard_grid_table": [{"항목명": "침투속도", "설명": "유체 속도"}]}
    meta = _extract_metadata(doc, Path("standard/19999991.json"))
    assert "coverage" in meta and "oxygenMeasure" in meta["fields"]
    monkeypatch.setattr(lexical, "_load_current_corpus", lambda: ([meta], "fixture"))
    # 기본값은 0(dev 개선 없음)이다. 켜면 응답 필드 이름으로 찾는 계약을 본다.
    monkeypatch.setattr(config, "BM25_FIELDS_WEIGHT", 0.5)
    for query in ["oxygenMeasure", "산소 측정값", "수소농도", "침투속도"]:
        assert LexicalRetriever().search(query)[0]["api_id"] == "19999991"
    monkeypatch.setattr(config, "BM25_FIELDS_WEIGHT", 0)
    assert LexicalRetriever().search("oxygenMeasure") == []


def test_questions_slot_uses_weighted_tf_and_zero_disables(monkeypatch):
    from backend.search import lexical_retriever as lexical
    meta = dict(api_id="19999992", title="자료", questions="quartz quartz")
    monkeypatch.setattr(lexical, "_load_current_corpus", lambda: ([meta], "fixture"))
    monkeypatch.setattr(config, "BM25_QUESTIONS_WEIGHT", 0.25, raising=False)
    assert lexical._doc_tokens(meta)["quartz"] == 0.5
    assert LexicalRetriever().search("quartz")[0]["api_id"] == "19999992"
    monkeypatch.setattr(config, "BM25_QUESTIONS_WEIGHT", 0)
    assert LexicalRetriever().search("quartz") == []


@pytest.mark.parametrize("storage", ["memory", "sqlite"])
def test_relevance_reads_topic_word_evidence_of_given_documents_on_the_scale_of_the_corpus_wide_top(monkeypatch, tmp_path, storage):
    """목록 정렬용 관련도: 새 후보를 찾지 않고 주어진 문서의 주제 낱말 덮임(coverage)·BM25를 읽는다. 눈금은 코퍼스 전체 검색 상위 문서다."""
    from backend.search import lexical_retriever as lexical

    topics = [("무인회수기 현황", "재활용품"), ("무인회수기", "회수"), ("재활용품 수거함", "회수기"), ("도서관 목록", "안내")]
    rows = [dict(api_id=str(i), title="기관_" + title, description=description) for i, (title, description) in enumerate(topics)]
    # 주제와 무관한 일반 문서가 많아야 질의 낱말이 코퍼스의 2% 이하(주제 낱말)가 된다
    rows += [dict(api_id=f"g{i}", title=f"기관_통계표 {i}", description="현황 안내") for i in range(400)]
    corpus = rows
    if storage == "sqlite":
        from backend.core.metadata_store import MetadataStore, write_metadata
        write_metadata(tmp_path / "metadata.sqlite3", rows)
        corpus = MetadataStore(tmp_path / "metadata.sqlite3").documents()
    monkeypatch.setattr(lexical, "_load_current_corpus", lambda: (corpus, "fixture"))
    retriever = LexicalRetriever()
    ids = ["0", "1", "2", "3", "missing"]
    found = retriever.relevance("무인회수기의 위치", ids)
    docs = found["documents"]
    # 낱말 끝 조사(의)는 떼고 읽는다. 질의 주제 낱말을 모두 가진 문서가 가장 높고, 일부만 가진 문서·하나도 없는 문서·모르는 문서가 그 아래다
    assert docs["0"]["coverage"] > docs["2"]["coverage"] > 0 and docs["1"]["coverage"] > 0
    assert docs["3"] == docs["missing"] == {"score": 0.0, "coverage": 0.0}
    assert docs["0"]["score"] > docs["2"]["score"] > 0
    # 눈금은 같은 질의로 코퍼스 전체를 검색한 상위 문서들의 coverage 중앙값이다(그 질의의 검색 결과를 먼저 만들 필요는 없다)
    top = sorted(retriever.relevance("무인회수기의 위치", [row["api_id"] for row in retriever.search("무인회수기의 위치", 10)])["documents"][i]["coverage"]
                 for i in [row["api_id"] for row in retriever.search("무인회수기의 위치", 10)])
    assert found["reference"] == top[len(top) // 2] > 0
    # 같은 입력은 같은 값이고, 요청한 문서만 읽는다
    assert retriever.relevance("무인회수기의 위치", ["1"])["documents"] == {"1": docs["1"]}
    # 코퍼스에 없거나 흔해서(2% 초과) 주제 근거가 못 되는 낱말뿐이면 비교할 근거가 없다
    assert retriever.relevance("zzzz", ids) is None and retriever.relevance("현황 안내", ids) is None
