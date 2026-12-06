"""규칙·안내 질문은 결과 안에, 나머지는 별도 안내 후보로 보충한다."""

from copy import deepcopy

import pytest

from backend.search import lexical_retriever as lexical
from backend.search.ranking import rank_candidates
from backend.search.relevance import QueryRelevance


def doc(number, title="별빛 자료", **extra):
    return {"api_id": str(19990000 + number), "source": "openapi_new", "title": title,
            "provider": "하늬지원원", "score": 0.8, "callable": ["keyless"], **extra}


def rank(query="별빛 자원 반환", *, guides=None, window=None, available=lambda sid: True, top_k=3):
    seen = []
    rows = window if window is not None else [doc(i) for i in range(1, 8)]

    def search(text, k):
        seen.append(text)
        return (guides or []) if text == "민원정책 질의응답" else rows

    result = rank_candidates(query=query, top_k=top_k, use_vector=False,
                             vector_search=lambda q, k: [], lexical_search=search, detail_available=available)
    return result, seen


@pytest.mark.parametrize("top_k", [1, 3, 5, 8, 10])
@pytest.mark.parametrize("query", ["별빛 자원 반환", "시군별 비율 비교", "별빛 통계"])
def test_separate_candidate_preserves_every_result_and_count(top_k, query):
    guide = doc(90, "하늬지원원_민원정책 질의응답")
    original = deepcopy(guide)
    baseline, _ = rank(query=query, top_k=top_k)
    result, seen = rank(query=query, top_k=top_k, guides=[guide])
    assert result.results == baseline.results
    if lexical.has_statistics_words(query):
        assert result.guidance_candidate is None
        assert "민원정책 질의응답" not in seen
    else:
        assert result.guidance_candidate["api_id"] == guide["api_id"]
        assert seen.count("민원정책 질의응답") == 1
    assert guide == original


def test_statistics_skip_the_extra_search():
    result, seen = rank(query="별빛 통계", guides=[doc(90, "민원사무편람")])
    assert result.guidance_candidate is None
    assert "민원정책 질의응답" not in seen


def test_already_supplemented_query_has_no_separate_candidate():
    result, seen = rank(query="공공 신청 방법", guides=[doc(90, "민원사무편람")])
    assert result.guidance_candidate is None
    assert any(row["api_id"] == "19990090" for row in result.results)
    assert seen.count("민원정책 질의응답") == 1


@pytest.mark.parametrize("query,law_in_window,expected", [
    ("보훈병원 진료비 감면 대상", False, ["19990090", "19990092"]),
    ("보훈병원 진료인원 통계", False, []),
    ("보훈병원 자료 반환", False, []),
    ("보훈병원 진료비 감면 대상", True, ["19990090", "19990092"]),
])
@pytest.mark.parametrize("top_k", [1, 2, 3, 8])
def test_rule_question_has_general_law_beside_subject_guide(monkeypatch, query, law_in_window, expected, top_k):
    topical = doc(90, "보훈병원 진료 질의응답", description="보훈병원 진료비 감면 대상")
    policy = doc(91, "민원정책 질의응답")
    law = doc(92, "생활법령 정보조회", endpoint_count=10)
    short_law = doc(93, "생활법령 백문백답", endpoint_count=3)
    corpus = [short_law, topical, policy, law]
    monkeypatch.setattr(lexical, "_load_current_corpus", lambda: (corpus, "fixture"))
    retriever = lexical.LexicalRetriever()
    rows = [doc(1), law, *[doc(i) for i in range(2, 10)]] if law_in_window else [doc(i) for i in range(1, 10)]
    result = rank_candidates(
        query=query, top_k=top_k, use_vector=False, vector_search=lambda q, k: [],
        lexical_search=lambda q, k: rows, guidance_search=retriever.guidance_candidates,
        detail_available=lambda sid: True,
    )
    assert (result.guidance_candidate or {}).get("api_id") == ("19990091" if query == "보훈병원 자료 반환" else None)
    ids = [row["api_id"] for row in result.results]
    assert len(ids) == top_k and len(set(ids)) == len(ids)
    assert all(identity in ids[:3] for identity in expected[:top_k])
    baseline, _ = rank(query=query, window=rows, top_k=top_k)
    assert [identity for identity in ids if identity not in expected] == [
        row["api_id"] for row in baseline.results if row["api_id"] not in expected
    ][:len(ids) - len(set(ids) & set(expected))]


def test_guide_already_in_window_needs_no_extra_search():
    result, seen = rank(window=[doc(90, "민원사무편람"), doc(1)])
    assert result.guidance_candidate is None and "민원정책 질의응답" not in seen


@pytest.mark.parametrize("case", ["none", "uncallable", "no_detail", "out_of_scope", "wrong_title"])
@pytest.mark.parametrize("query,title", [("별빛 자원 반환", "민원사무편람"), ("별빛 감면 대상", "생활법령 정보조회")])
def test_ineligible_candidates_are_absent(monkeypatch, case, query, title):
    guide = doc(90, title, **({"callable": []} if case == "uncallable" else {}))
    if case == "out_of_scope":
        monkeypatch.setattr(QueryRelevance, "in_scope", lambda self, row: row["api_id"] != guide["api_id"])
    if case == "wrong_title":
        guide["title"] = "별빛 시설 목록"
    result, _ = rank(query=query, guides=[] if case == "none" else [guide],
                     available=lambda sid: case != "no_detail" or not sid.endswith(guide["api_id"]))
    assert result.guidance_candidate is None
    assert guide["api_id"] not in [row["api_id"] for row in result.results]


def test_guidance_search_cache_reuses_bm25_and_reload_invalidates(monkeypatch):
    monkeypatch.setattr(lexical, "_load_current_corpus", lambda: ([doc(90, "민원사무편람")], "fixture"))
    retriever = lexical.LexicalRetriever()
    seen = []
    original = retriever.search

    def counted(query, top_k):
        seen.append((query, top_k))
        return original(query, top_k)

    monkeypatch.setattr(retriever, "search", counted)
    first = retriever.guidance_candidates(40)
    assert retriever.guidance_candidates(20) == first[:20]
    assert len(seen) == 1
    retriever.reload()
    retriever.guidance_candidates(40)
    assert len(seen) == 2


@pytest.mark.parametrize("query,separate", [("별빛 감면 대상", False), ("별빛 자원 반환", True)])
def test_http_projects_guidance_in_results_or_separately(monkeypatch, query, separate):
    from backend.search.faiss_retriever import FAISSRetriever

    monkeypatch.setattr(FAISSRetriever, "_load", lambda self: None)
    from backend import main
    from fastapi.testclient import TestClient

    guide = doc(90, "민원사무편람")
    monkeypatch.setattr(main, "lexical_retriever", lexical.LexicalRetriever())
    monkeypatch.setattr(main.lexical_retriever, "search", lambda q, k: [guide] if q == "민원정책 질의응답" else [doc(1)])
    monkeypatch.setattr(main.lexical_retriever, "corpus_source", lambda: "fixture")
    monkeypatch.setattr(main.detail_provider, "has_detail", lambda sid: True)
    monkeypatch.setattr(main.detail_provider, "data_ready", lambda: True)
    response = TestClient(main.app).post("/search", json={"query": query, "use_vector": False})
    body = response.json()
    assert response.status_code == 200 and len(body["results"]) == (1 if separate else 2)
    assert ("guidance_candidate" in body) is separate
    guide_row = body["guidance_candidate"] if separate else next(
        row for row in body["results"] if row["service_id"] == "openapi_new:19990090")
    assert guide_row["service_id"] == "openapi_new:19990090"
    assert guide_row["doc_role"] == "guidance"
    assert "doc_role" not in body["results"][0]


@pytest.mark.parametrize("title", ["별빛 시설 목록", "민원사무편람"],
                         ids=["no-guide", "guide-in-results"])
def test_http_omits_guidance_candidate_when_no_separate_guide_is_needed(monkeypatch, title):
    from backend.search.faiss_retriever import FAISSRetriever

    monkeypatch.setattr(FAISSRetriever, "_load", lambda self: None)
    from backend import main
    from fastapi.testclient import TestClient

    monkeypatch.setattr(main, "lexical_retriever", lexical.LexicalRetriever())
    monkeypatch.setattr(main.lexical_retriever, "search", lambda q, k: [doc(1, title)])
    monkeypatch.setattr(main.lexical_retriever, "corpus_source", lambda: "fixture")
    monkeypatch.setattr(main.detail_provider, "has_detail", lambda sid: True)
    monkeypatch.setattr(main.detail_provider, "data_ready", lambda: True)
    response = TestClient(main.app).post("/search", json={"query": "별빛 자원 반환", "use_vector": False})
    assert response.status_code == 200
    assert len(response.json()["results"]) == 1
    assert "guidance_candidate" not in response.json()
    assert response.json()["results"][0].get("doc_role") == ("guidance" if title == "민원사무편람" else None)
