"""P7b/P7c 저장 계약·증분 색인·독립 검색·HTTP 계약 표."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.catalog.detail_lists import byte_digest, digest, encode, load_list
from backend.indexing import detail_list_builder as builder
from backend.search.detail_list_retriever import DetailListRetriever


# P7 연결 전 Search에서 가짜 채널로 받은 실제 HTTP bytes. 필드 순서도 고정한다.
BASELINE = b'{"query":"help","results":[{"service_id":"openapi_new:19990001","api_type":"openapi_new","name":"document","provider_agency_name":"agency","category":"","description":"description","coverage_summary":"\xeb\xb2\x94\xec\x9c\x84 \xeb\xaf\xb8\xed\x99\x95\xec\x9d\xb8","display_text":"description","score":0.0,"match_reasons":["vector similarity (ko-sroberta-multitask)"],"domain_ids":[],"concept_ids":[],"endpoints":[],"request_fields":[],"response_fields":[],"counts":{"request_fields":0,"response_fields":0},"facets":{"callable":[],"region_codes":[],"periods":[],"sweepable":false},"source":{"refined_path":"","raw_path":"","url":""}}],"data_ready":true,"diagnostics":{"vector_enabled":false,"vector_candidates":0,"vector_error":"","vector_search":{},"vector_rrf_weight":0.9,"lexical_rrf_weight":1.1,"coverage_prior_bonus":0.004,"lexical_candidates":1,"lexical_source":"fake","fusion":"lexical","unavailable_candidates":[]}}'


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode(value))


def ref(root, path):
    return {"path": path.relative_to(root).as_posix(), "sha256": byte_digest(path.read_bytes()), "bytes": path.stat().st_size}


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    from backend.core import config
    docs, source, output = tmp_path / "docs", tmp_path / "source", tmp_path / "derived"
    monkeypatch.setattr(config, "APIDATA_ROOT", docs)
    monkeypatch.setattr(config, "DETAIL_LIST_SOURCE_DIR", source)
    monkeypatch.setattr(config, "DETAIL_LIST_STORAGE_DIR", output)
    return docs, source, output


def publish(corpus, rows, *, api_id="19990001", source="openapi_new", list_id="flat", generation="one", license=True, max_age=None,
            parent_title="hub", parent_provider="agency", classification_paths=None):
    docs, storage, _ = corpus
    listing = {"operation_id": "List", "method": "GET", "url": "https://apis.data.go.kr/fake/List",
               "request_params": [{"name": "serviceKey", "required": True}, {"name": "pageNo"}, {"name": "numOfRows"}],
               "response_fields": [{"name": n, "path": n} for n in ("id", "title", "total")]}
    detail = {"operation_id": "Item", "method": "GET", "url": "https://apis.data.go.kr/fake/Item",
              "request_params": [{"name": "id", "required": True}], "response_fields": []}
    spec = {"spec_version": 1, "operations": [listing, detail]}
    parent_path = docs / source / (api_id + ".json")
    document = {"api_id": api_id, "api_type": source,
                "info": {"license": {"known": True, "redistributable": license}, "목록명": parent_title, "제공기관": parent_provider}, "api_spec": spec}
    put(parent_path, document)
    profile = {"schema_version": 1, "source": source, "api_id": api_id, "list_id": list_id, "profile_id": list_id,
               "api_spec_hash": digest(spec), "scope": {}, "traversal": "flat", "list_operation_id": "List", "detail_operation_id": "Item",
               "paging": {"page_param": "pageNo", "size_param": "numOfRows", "mode": "page_number", "size": 10},
               "fields": {"title": "title", "identifiers": ["id"]}, "detail_params": {"id": {"field": "id"}}}
    parent = {"path": f"{source}/{api_id}.json", "checksum": byte_digest(parent_path.read_bytes()),
              "api_spec_hash": digest(spec), "license_hash": digest(document["info"]["license"]), "license": document["info"]["license"]}
    root = storage / source / api_id / list_id
    target = root / "generations" / generation
    stored = []
    for key, title in rows:
        row = {"schema_version": 1, "source": source, "api_id": api_id, "list_id": list_id, "item_id": key,
               "title": title, "agency": "가상 기관", "dates": {}, "identifiers": {"id": key},
               "origin": {"operation_id": "List", "params": {"pageNo": "1"}},
               "detail": {"operation_id": "Item", "params": {"id": key}},
               "license_ref": {"parent_checksum": parent["checksum"], "license_hash": parent["license_hash"]}}
        if classification_paths and key in classification_paths:
            row["classification_paths"] = classification_paths[key]
        stable = {**row, "origin": {"operation_id": "List"}}
        row.update(row_hash=digest(stable), collected_at="2000-01-01T00:00:00+00:00")
        stored.append(row)
    target.mkdir(parents=True, exist_ok=True)
    (target / "rows.jsonl").write_bytes(b"".join(encode(r) + b"\n" for r in stored))
    (target / "changes.jsonl").write_bytes(b"")
    manifest = {"schema_version": 1, "state": "complete", "source": source, "api_id": api_id, "list_id": list_id,
                "generation": generation, "run_id": generation, "scope": {}, "profile": profile, "profile_hash": digest(profile), "parent": parent,
                "published_rows": len(stored), "coverage": {"scope": {}, "scan_complete": True}, "consistency": "unverified",
                "max_age_seconds": max_age, "rows": ref(root, target / "rows.jsonl"), "changes": ref(root, target / "changes.jsonl")}
    put(target / "manifest.json", manifest)
    put(root / "current.json", ref(root, target / "manifest.json"))
    return root, parent_path


def build(corpus):
    return builder.build(corpus[1], corpus[0], corpus[2])


@pytest.mark.parametrize("field,param", [("서비스ID", "cond[서비스ID::EQ]"), ("recordId", "cond[recordId::EQ]")])
def test_profile_condition_identifier_description_classification_and_public_boundary(corpus, field, param):
    root, parent_path = publish(corpus, [("0007", "생활 안내")], source="openapi_old", license=False)
    manifest_path = root / "generations/one/manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    document = json.loads(parent_path.read_bytes())
    listing, detail = document["api_spec"]["operations"]
    listing["url"], detail["url"] = "https://api.odcloud.kr/api/fake/list", "https://api.odcloud.kr/api/fake/detail"
    listing["request_params"] = [{"name": n} for n in ("page", "perPage", "serviceKey")]
    listing["response_fields"][0] = {"name": field, "path": "data." + field}
    detail["request_params"] = [{"name": param}, {"name": "page"}, {"name": "perPage"}]
    profile = manifest["profile"]
    profile["fields"]["identifiers"] = [field]
    profile["fields"].update(description=["summary"], classification=["category"])
    profile["detail_params"] = {param: {"field": field}, "page": {"value": "1"}, "perPage": {"value": "1"}}
    profile["paging"].update(page_param="page", size_param="perPage")
    put(parent_path, document)
    profile["api_spec_hash"] = digest(document["api_spec"])
    manifest["profile_hash"] = digest(profile)
    manifest["parent"].update(checksum=byte_digest(parent_path.read_bytes()), api_spec_hash=profile["api_spec_hash"])
    row_path = root / manifest["rows"]["path"]
    [row] = [json.loads(line) for line in row_path.read_bytes().splitlines()]
    row["identifiers"] = {field: "0007"}
    row["detail"]["params"] = {param: "0007", "page": "1", "perPage": "1"}
    row["license_ref"]["parent_checksum"] = manifest["parent"]["checksum"]
    row.update(description="학습 비용 지원", classification_paths=[[{"id": "category", "name": "교육"}]])
    stable = {k: v for k, v in row.items() if k not in ("row_hash", "collected_at", "origin")}
    stable["origin"] = {k: v for k, v in row["origin"].items() if k != "params"}
    row["row_hash"] = digest(stable)
    row_path.write_bytes(encode(row) + b"\n")
    manifest["rows"] = ref(root, row_path)
    put(manifest_path, manifest)
    put(root / "current.json", ref(root, manifest_path))
    assert build(corpus)["rows"] == 1
    rows, status = DetailListRetriever().search("학습")
    assert status["state"] == "ready" and rows[0]["description"] == "학습 비용 지원"
    assert rows[0]["detail_call"] == {"operation_id": "Item", "params": {param: "0007", "page": "1", "perPage": "1"},
                                       "status": "ready", "missing_params": []}
    assert DetailListRetriever().search("교육")[0][0]["item_id"] == "0007"
    assert DetailListRetriever().search("학습", redistributable_only=True)[0] == []
    # 조건 안의 다른 출력 필드에 잘못 결속하면 제외한다.
    detail["request_params"][0]["name"] = "cond[missing::EQ]"
    profile["detail_params"]["cond[missing::EQ]"] = profile["detail_params"].pop(param)
    put(parent_path, document)
    profile["api_spec_hash"] = digest(document["api_spec"])
    manifest["profile_hash"] = digest(profile)
    manifest["parent"].update(checksum=byte_digest(parent_path.read_bytes()), api_spec_hash=profile["api_spec_hash"])
    put(manifest_path, manifest)
    put(root / "current.json", ref(root, manifest_path))
    assert build(corpus)["excluded_lists"][0]["reason"] == "provider_mismatch"


def partialize(root, generation="partial"):
    manifest = json.loads((root / "generations" / generation / "manifest.json").read_bytes())
    manifest["profile"].update(traversal="tree", partial_publish=True, tree={"parent_param": "parent"})
    manifest.update(state="partial", profile_hash=digest(manifest["profile"]),
                    coverage={"scope": {}, "scan_complete": False, "partial": True, "extent": "partial_traversal",
                              "visited_nodes": 3, "queued_nodes": 7, "max_visited_depth": 2})
    path = root / "partials" / generation / "manifest.json"
    put(path, manifest)
    put(root / "partial.json", ref(root, path))
    (root / "current.json").unlink()
    return path


@pytest.mark.parametrize("partial,state,stop_kind,failed", [
    (True, "partial", "limit", False), (True, "partial", "error", True),
    (True, "failed", "limit", True), (False, "partial", "limit", True),
    (True, "partial", None, True),
])
def test_partial_budget_pause_is_not_refresh_failure_but_errors_and_complete_refresh_are(corpus, partial, state, stop_kind, failed):
    root, _ = publish(corpus, [("01", "주거 통계")], generation="one")
    if partial:
        partialize(root, "one")
    build(corpus)
    put(root / "last_attempt.json", {"state": state, "stop_kind": stop_kind,
                                    "finished_at": "2026-11-10T10:21:18+00:00", "reason": "opaque_crawler_reason"})
    rows, _ = DetailListRetriever().search("주거")
    assert rows[0]["freshness"]["status"] == "unknown"
    assert rows[0]["freshness"]["last_refresh_failed"] is failed
    assert rows[0]["coverage"].get("partial", False) is partial


@pytest.mark.parametrize("public", [False, True])
def test_partial_index_is_additive_reports_collecting_with_zero_cards_and_obeys_public_permission(corpus, public):
    root, _ = publish(corpus, [("01", "주거 통계"), ("02", "생활 통계")], generation="first", license=not public)
    partialize(root, "first")
    assert build(corpus)["rows"] == 2
    rows, status = DetailListRetriever().search("주거", redistributable_only=public)
    if public:
        assert rows == [] and status["collecting_lists"] == []
    else:
        assert len(rows) == 1 and rows[0]["coverage"]["partial"] is True
        assert rows[0]["coverage"]["scan_complete"] is False
        assert status["collecting_lists"] == [{"service_id": "openapi_new:19990001", "list_id": "flat",
                                               "visited_nodes": 3, "queued_nodes": 7, "max_visited_depth": 2}]
        empty, zero = DetailListRetriever().search("없는검색어")
        assert empty == [] and zero["collecting_lists"] == status["collecting_lists"]
    # 새 부분 스냅샷에 없는 기존 행도 삭제하지 않는다.
    publish(corpus, [("03", "추가 통계")], generation="second", license=not public)
    path = partialize(root, "second")
    manifest = json.loads(path.read_bytes())
    # 무자료 선언은 수집 사실·상세 결속을 바꾸지 않으므로 부재 삭제의 근거가 아니다.
    manifest["profile"]["no_data_responses"] = [{"path": "header.resultCode", "values": ["EMPTY"]}]
    manifest["profile_hash"] = digest(manifest["profile"])
    put(path, manifest)
    put(root / "partial.json", ref(root, path))
    assert build(corpus)["rows"] == 3
    assert len(DetailListRetriever().search("생활")[0]) == 1
    # 완료본이 생기면 부분 포인터가 남아 있어도 완료본만 사용한다.
    publish(corpus, [("04", "완료 통계")], generation="complete", license=not public)
    assert build(corpus)["rows"] == 1
    assert load_list(root, corpus[0]).manifest["coverage"]["scan_complete"] is True
    assert DetailListRetriever().search("통계")[1]["collecting_lists"] == []


def test_partial_generation_cross_document_binding_is_validated_before_indexing(corpus):
    root = cross_document_generation(corpus)
    partialize(root, "one")
    assert build(corpus)["rows"] == 1
    rows, status = DetailListRetriever().search("주거")
    assert rows[0]["detail_call"]["binding"] == "cross_document" and status["collecting_lists"]
    path = corpus[0] / "openapi_new/19990002.json"
    raw = json.loads(path.read_bytes())
    raw["api_spec"]["operations"][0]["request_params"].append({"name": "unbound", "required": True})
    put(path, raw)
    assert build(corpus)["excluded_lists"][0]["reason"] == "target_binding_changed"


@pytest.mark.parametrize("failure", ["opt_out", "bad_progress", "checksum"])
def test_partial_pointer_must_be_declared_complete_progress_and_checked_artifacts(corpus, failure):
    root, _ = publish(corpus, [("01", "주거 통계")], generation="one")
    path = partialize(root, "one")
    manifest = json.loads(path.read_bytes())
    if failure == "opt_out":
        manifest["profile"]["partial_publish"] = False
        manifest["profile_hash"] = digest(manifest["profile"])
    elif failure == "bad_progress":
        manifest["coverage"]["queued_nodes"] = -1
    else:
        (root / manifest["rows"]["path"]).write_bytes(b'{}\n')
    put(path, manifest)
    put(root / "partial.json", ref(root, path))
    result = build(corpus)
    assert result["rows"] == 0 and result["excluded_lists"]


def test_incremental_build_zero_tokenization_no_embeddings_and_no_document_artifact_changes(corpus, monkeypatch):
    root, _ = publish(corpus, [("0001", "청년 주거 지원"), ("0002", "교통 지원")])
    artifacts = corpus[2].parent / "faiss.index"
    artifacts.write_bytes(b"existing-document-index")
    assert build(corpus)["tokenized"] == 2
    pointer = (corpus[2] / "current.json").read_bytes()
    monkeypatch.setattr(builder, "row_terms", lambda row: pytest.fail("unchanged input tokenized"))
    assert build(corpus) == {"changed": False, "rows": 2, "tokenized": 0, "embeddings": 0, "excluded_lists": []}
    assert (corpus[2] / "current.json").read_bytes() == pointer
    assert artifacts.read_bytes() == b"existing-document-index"


def test_changed_and_absent_rows_reuse_unchanged_tokens(corpus):
    publish(corpus, [("01", "자립 지원"), ("02", "주거 지원"), ("03", "대출 지원")])
    build(corpus)
    publish(corpus, [("01", "자립 지원"), ("02", "수정된 주거 지원")], generation="two")
    result = build(corpus)
    assert result["rows"] == 2 and result["tokenized"] == 1


def test_sqlite_item_match_fields_keep_persisted_field_order(corpus, monkeypatch):
    from backend.indexing.detail_list_store import IndexedRows
    def unexpected_lookup(self, index):
        raise AssertionError("후보에서 읽은 항목을 다시 개별 조회하면 안 된다")
    monkeypatch.setattr(IndexedRows, "__getitem__", unexpected_lookup)
    publish(corpus, [("01", "지원 안내")])
    build(corpus)
    rows, _ = DetailListRetriever().search("기관 지원")
    assert rows[0]["match"]["fields"] == ["agency", "title"]


@pytest.mark.parametrize("query,expected", [
    ("청년 주거", {"01"}), ("00003", {"00003"}), ("스마트폰", set()),
    ("산림 수확량", {"path", "noise"}),
])
def test_bm25_titles_exact_ids_duplicates_and_no_synonym_expansion(corpus, query, expected):
    paths = [[{"id": "forest", "name": "산림생산동향조사"}]]
    publish(corpus, [("01", "청년 주거 지원"), ("02", "청년 주거 지원"), ("00003", "휴대전화 서비스"),
                     ("path", "분야별 통계"), ("noise", "곡물 수확량")], classification_paths={"path": paths})
    build(corpus)
    rows, status = DetailListRetriever().search(query)
    assert {r["item_id"] for r in rows} == expected
    if query == "청년 주거":
        assert rows[0]["same_title_count"] == 2
    assert status["state"] == "ready"
    if query == "00003":
        assert "identifier_exact" in rows[0]["match"]["fields"]
    if query == "산림 수확량":
        # 구체 지표어가 없어도 분류 복합어의 bigram으로 이미 후보가 된다.
        _, indexed = builder.read_index(corpus[2])
        target = next(r for r in indexed if r["row"]["item_id"] == "path")
        assert "산림" in target["terms"]["classification"]
        row = next(r for r in rows if r["item_id"] == "path")
        assert row["classification_paths"] == paths and row["match"]["fields"] == ["classification"]
        assert row["detail_call"] == {"operation_id": "Item", "params": {"id": "path"},
                                      "status": "ready", "missing_params": []}
        assert "수확량" not in row["title"] and "수확량" not in paths[0][0]["name"]
    assert all("sibling_call" not in row for row in rows)


@pytest.mark.parametrize("limit,query,paths", [
    (3, "청년", None), (8, "청년", None),
    (3, "산림 수확량", [[{"id": "forest", "name": "산림생산동향조사"}]]),
])
def test_filters_and_public_license_are_applied_before_configured_item_limit(corpus, monkeypatch, limit, query, paths):
    from backend.core import config
    monkeypatch.setattr(config, "DETAIL_LIST_RESULT_LIMIT", limit)
    classifications = {str(i): paths for i in range(12)} if paths else None
    publish(corpus, [(str(i), f"청년 지원 {i}") for i in range(12)], license=False, classification_paths=classifications)
    publish(corpus, [(str(i), f"청년 지원 {i}") for i in range(12)], api_id="19990002", source="openapi_old", license=True,
            classification_paths=classifications)
    publish(corpus, [("unrelated", "관광 행사")], api_id="19990003", license=True)
    build(corpus)
    rows, status = DetailListRetriever().search(query, redistributable_only=True)
    assert len(rows) == limit and status["truncated"]
    assert all(r["service_id"] == "openapi_old:19990002" for r in rows)
    rows, _ = DetailListRetriever().search(query, matches=lambda m: m["source"] == "openapi_old")
    assert len(rows) == limit and all(r["service_id"].startswith("openapi_old:") for r in rows)


@pytest.mark.parametrize("public", [False, True])
def test_identical_titles_collapse_within_list_and_fill_from_next_distinct_titles(corpus, monkeypatch, public):
    publish(corpus, [("01", "지원 안내"), ("02", "지원 안내"), ("03", "지원   안내"), ("04", " 지원 안내 "),
                     ("99", "지원 안내"), ("05", "지원 범위"), ("06", "지원 조건")])
    publish(corpus, [("private", "지원 안내"), ("private2", "지원 안내")], api_id="19990002", license=False)
    build(corpus)
    retriever = DetailListRetriever()
    manifest, records = retriever._load(corpus[2])
    candidates = records.candidates
    def repeated(tokens, identifier, **kwargs):
        for candidate in candidates(tokens, identifier, **kwargs):
            yield candidate
            if candidate[1]["row"]["item_id"] == "02":
                yield copy.deepcopy(candidate)
    monkeypatch.setattr(records, "candidates", repeated)
    rows, status = retriever.search("지원", redistributable_only=public)
    assert len(rows) == (3 if public else 4) and not status["truncated"]
    [item] = [row for row in rows if row["item_id"] == "01"]
    assert item["same_title_count"] == 5
    assert [a["item_id"] for a in item["same_title_alternatives"]] == ["02", "03", "04"]
    for alternative in item["same_title_alternatives"]:
        assert alternative == {"service_id": item["service_id"], "list_id": item["list_id"],
                               "item_id": alternative["item_id"], "license": item["license"],
                               "detail_call": {"operation_id": "Item", "params": {"id": alternative["item_id"]},
                                               "status": "ready", "missing_params": []}}
    assert {row["title"] for row in rows} == {"지원 안내", "지원 범위", "지원 조건"}
    assert all(a["license"]["redistributable"] for row in rows for a in row.get("same_title_alternatives", [])) is public


def test_compact_item_ranking_matches_exhaustive_scores_groups_and_reads_only_winners(corpus, monkeypatch):
    from backend.indexing.detail_list_store import IndexedRows
    # 흔한 낱말·동점·여러 길이·같은 제목·정확 ID·제외 목록을 함께 비교한다.
    publish(corpus, [(f"{i:04}", "지원 안내 분류 " + "가나다 " * (i % 7) + str(i % 31)) for i in range(240)])
    publish(corpus, [("exact", "다른 제목"), ("private", "지원 안내 분류")], api_id="19990002", license=False)
    build(corpus)
    retriever = DetailListRetriever()
    _, records = retriever._load(corpus[2])
    original = IndexedRows.candidates
    for query, public in [("지원 안내 분류", False), ("기관 지원 안내 분류 가나다", False),
                          ("지원", True), ("0001", False), ("exact", False), ("없는말", False)]:
        # 원래 전체 후보 경로가 순위·점수·필드·제목 대안·상태의 기준이다.
        with monkeypatch.context() as patch:
            patch.setattr(records, "candidates", lambda t, i, **kw: original(records, t, i))
            expected = retriever.search(query, redistributable_only=public)
        assert retriever.search(query, redistributable_only=public) == expected
    # 순위용 준비가 끝난 뒤 흔한 토큰으로 전체 payload를 다시 읽으면 실패한다.
    fetched = []
    read = records.database.rows
    def track(sql, params=()):
        for row in read(sql, params):
            if "payload" in sql:
                fetched.append(row)
            yield row
    monkeypatch.setattr(records.database, "rows", track)
    retriever.search("지원 안내 분류")
    assert len(fetched) < 100, "상위 제목 묶음 밖의 전체 JSON을 읽으면 안 된다"


def test_item_query_reuses_document_query_cleanup_without_rewriting_index(corpus, monkeypatch):
    from backend.search import detail_list_retriever as retriever
    from backend.search.lexical_retriever import query_tokens
    publish(corpus, [("01", "청년 주거")])
    build(corpus)
    seen = []
    def shared(query):
        seen.append(query)
        return query_tokens(query)
    monkeypatch.setattr(retriever, "query_tokens", shared)
    rows, _ = retriever.DetailListRetriever().search("오늘 청년들은 주거를 알려줘")
    assert rows and seen == ["오늘 청년들은 주거를 알려줘"]


def test_known_permission_without_redistribution_is_local_only(corpus):
    publish(corpus, [("01", "로컬 지원")], license=False)
    build(corpus)
    local, _ = DetailListRetriever().search("로컬")
    public, _ = DetailListRetriever().search("로컬", redistributable_only=True)
    assert len(local) == 1 and local[0]["license"]["redistributable"] is False
    assert public == []


def test_search_status_reports_per_list_quarantine_counts_without_private_values(corpus):
    root, _ = publish(corpus, [("01", "지원")])
    pointer = json.loads((root / "current.json").read_bytes())
    path = root / pointer["path"]
    manifest = json.loads(path.read_bytes())
    manifest.update(quarantined=2, quarantine_reasons={"privacy_review": 1, "invalid_metadata_field": 1})
    put(path, manifest)
    put(root / "current.json", ref(root, path))
    build(corpus)
    rows, status = DetailListRetriever().search("지원")
    assert len(rows) == 1
    assert status["quarantined_lists"] == [{"service_id": "openapi_new:19990001", "list_id": "flat", "quarantined": 2,
                                          "quarantine_reasons": {"privacy_review": 1, "invalid_metadata_field": 1}}]


def test_refresh_failure_freshness_and_new_crawler_generation_never_revives_old_rows(corpus):
    root, _ = publish(corpus, [("01", "지원")], max_age=60)
    build(corpus)
    retriever = DetailListRetriever()
    rows, _ = retriever.search("지원")
    assert rows[0]["freshness"]["status"] == "stale"
    put(root / "last_attempt.json", {"state": "partial", "finished_at": "2026-01-01T00:00:00+00:00", "reason": "requests_budget"})
    rows, status = retriever.search("지원")
    assert rows[0]["freshness"]["last_refresh_failed"] and status["incomplete_lists"] == 1
    publish(corpus, [("02", "지원")], generation="two", max_age=60)
    rows, status = retriever.search("지원")
    assert rows == [] and status["state"] == "out_of_date"
    build(corpus)
    rows, _ = retriever.search("지원")
    assert [r["item_id"] for r in rows] == ["02"]


def test_parent_region_scope_is_applied_without_promoting_item_title_examples(corpus):
    publish(corpus, [("01", "주거 지원")], parent_title="부산광역시_주거 지원", parent_provider="부산광역시")
    publish(corpus, [("02", "부산 주거 예시")], api_id="19990002", parent_title="일반 주거 안내", parent_provider="중앙 기관")
    build(corpus)
    rows, _ = DetailListRetriever().search("서울 주거")
    assert [r["item_id"] for r in rows] == ["02"]


def test_source_corruption_after_build_is_excluded_without_retokenizing(corpus):
    root, _ = publish(corpus, [("01", "지원")])
    build(corpus)
    retriever = DetailListRetriever()
    assert retriever.search("지원")[0]
    (root / "generations/one/rows.jsonl").write_bytes(b"bad")
    rows, status = retriever.search("지원")
    assert rows == [] and status["excluded_lists"]


@pytest.mark.parametrize("changed,keep_stat,detected", [
    # 원문 문서는 매번 바이트를 확인한다. 크기·수정 시각을 되돌려도 잡는다.
    ("parent", True, True),
    # 장부는 다시 쓰면(수정 시각이 바뀌면) 다시 해시해 잡는다.
    ("manifest", False, True),
    ("attempt", False, True),
    # 크기·수정 시각·파일 번호까지 그대로인 장부 변조는 놓친다. 검색마다 큰 장부를 다시 해시하지 않으려고 받아들인 한계다.
    ("manifest", True, False),
    ("attempt", True, False),
])
def test_item_manifest_projection_reuses_verification_until_file_stat_changes(corpus, monkeypatch, changed, keep_stat, detected):
    import os
    from backend.catalog import detail_lists
    root, parent = publish(corpus, [("01", "지원")])
    manifest_path = root / "generations/one/manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["nodes"] = ["large ledger"] * 1000
    put(manifest_path, manifest)
    put(root / "current.json", ref(root, manifest_path))
    path = root / "runs/latest/manifest.json"
    put(path, {"run_id": "latest", "state": "complete", "unused": ["large ledger"] * 1000})
    put(root / "last_attempt.json", {"run_id": "latest", "state": "complete", "manifest": ref(root, path)})
    build(corpus)
    loads, calls = json.loads, {"manifest": 0, "attempt": 0}
    inputs = {"manifest": manifest_path.read_bytes(), "attempt": path.read_bytes()}
    def checked(value, *args, **kwargs):
        for kind, data in inputs.items():
            if value == data:
                calls[kind] += 1
        return loads(value, *args, **kwargs)
    monkeypatch.setattr(detail_lists.json, "loads", checked)
    retriever = DetailListRetriever()
    assert retriever.search("지원")[0]
    reads, read_checked = [], detail_lists.read_checked
    monkeypatch.setattr(detail_lists, "read_checked", lambda *a: reads.append(a[1]["path"]) or read_checked(*a))
    assert retriever.search("지원")[0]
    assert calls == {"manifest": 1, "attempt": 1}, "같은 공개/실행 장부 전체를 반복 해석하면 안 된다"
    assert reads == [], "파일이 그대로면 큰 장부를 다시 읽어 해시하지 않는다"
    target = {"parent": parent, "manifest": manifest_path, "attempt": path}[changed]
    stat = target.stat()
    target.write_bytes(target.read_bytes().replace(b'"hub"', b'"hut"') if changed == "parent"
                       else target.read_bytes().replace(b'large ledger', b'large ledges'))
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns + (0 if keep_stat else 1_000_000_000)))
    rows, status = retriever.search("지원")
    if detected:
        assert not rows and status["excluded_lists"][0]["reason"] == ("parent_changed" if changed == "parent" else "checksum_mismatch")
    else:
        assert rows and not status["excluded_lists"]


def test_concurrent_readers_observe_only_complete_generations_and_writer_is_exclusive(corpus):
    from concurrent.futures import ThreadPoolExecutor
    publish(corpus, [("old1", "지원 첫째"), ("old2", "지원 둘째")])
    build(corpus)
    retriever = DetailListRetriever()
    assert len(retriever.search("지원")[0]) == 2
    with ThreadPoolExecutor(max_workers=4) as executor:
        pending = [executor.submit(retriever.search, "지원") for _ in range(24)]
        publish(corpus, [("new1", "지원 첫째"), ("new2", "지원 둘째"), ("new3", "지원 셋째")], generation="two")
        build(corpus)
        pending += [executor.submit(retriever.search, "지원") for _ in range(12)]
        for future in pending:
            identifiers = {r["item_id"] for r in future.result()[0]}
            assert identifiers in (set(), {"old1", "old2"}, {"new1", "new2", "new3"})
    lock = corpus[2] / ".writer.lock"
    lock.write_text("fake writer")
    try:
        with pytest.raises(ValueError, match="index_writer_busy"):
            build(corpus)
    finally:
        lock.unlink()


@pytest.mark.parametrize("failure", ["transient_windows_reader", "persistent_windows_reader", "permission"])
def test_atomic_publication_retries_only_windows_sharing_and_preserves_old_on_failure(tmp_path, monkeypatch, failure):
    path = tmp_path / "current.json"
    path.write_bytes(b"old complete pointer")
    original, calls = builder.os.replace, []
    def replace(source, target):
        calls.append(target)
        if failure != "transient_windows_reader" or len(calls) == 1:
            error = PermissionError("fake denied")
            if failure != "permission":
                error.winerror = 5
            raise error
        return original(source, target)
    monkeypatch.setattr(builder.os, "replace", replace)
    if failure == "transient_windows_reader":
        builder.atomic_bytes(path, b"new complete pointer")
        assert path.read_bytes() == b"new complete pointer" and len(calls) == 2
    else:
        with pytest.raises(PermissionError):
            builder.atomic_bytes(path, b"new complete pointer")
        assert path.read_bytes() == b"old complete pointer"
        assert len(calls) == 1 if failure == "permission" else 1 < len(calls) < 10
    assert list(tmp_path.glob(".tmp-*")) == []


@pytest.mark.parametrize("damage", ["parent_license", "parent_spec", "rows", "pointer", "partial"])
def test_invalid_or_partial_inputs_are_excluded_without_affecting_documents(corpus, damage):
    root, parent = publish(corpus, [("01", "지원")])
    if damage.startswith("parent"):
        doc = json.loads(parent.read_bytes())
        if damage == "parent_license":
            doc["info"]["license"]["redistributable"] = False
        else:
            doc["api_spec"]["operations"][0]["operation_id"] = "changed"
        put(parent, doc)
    elif damage == "rows":
        (root / "generations/one/rows.jsonl").write_bytes(b"corrupt")
    elif damage == "pointer":
        put(root / "current.json", {"path": "../../outside.json", "sha256": "wrong"})
    else:
        (root / "current.json").unlink()
        put(root / "last_attempt.json", {"state": "partial"})
    result = build(corpus)
    assert result["rows"] == 0 and len(result["excluded_lists"]) == 1
    assert DetailListRetriever().search("지원")[0] == []


def test_search_without_include_detail_items_is_byte_identical_to_pre_p7(app_client, monkeypatch):
    from backend import main
    meta = {"api_id": "19990001", "source": "openapi_new", "title": "document", "description": "description", "provider": "agency"}
    monkeypatch.setattr(main, "rank_candidates", lambda **kw: SimpleNamespace(results=[meta], guidance_candidate=None,
                        vector_candidates=[], lexical_candidates=[meta], fusion="lexical", unavailable_ids=[]))
    monkeypatch.setattr(main, "retriever", SimpleNamespace(search=lambda *a: [], last_error=lambda: "", index_warning=lambda: ""))
    monkeypatch.setattr(main, "lexical_retriever", SimpleNamespace(search=lambda *a: [], guidance_candidates=lambda *a: [], corpus_source=lambda: "fake", reload=lambda: None))
    monkeypatch.setattr(main, "detail_provider", SimpleNamespace(has_detail=lambda sid: True, data_ready=lambda: True,
                        search_description=lambda sid: "description", reload=lambda: None))
    monkeypatch.setattr(main.detail_list_retriever, "search", lambda *a, **k: pytest.fail("default path read lists"))
    # 문서 경로의 바이트는 그대로고, 범위 사실(scope_check)만 끝에 더해졌다.
    body = app_client.post("/search", json={"query": "help", "use_vector": False}).json()
    assert body.pop("scope_check")["universe"] == "retrieved_candidates"
    assert json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode() == BASELINE


@pytest.mark.parametrize("top_k", [1, 3, 5, 8, 10, 20])
def test_opt_in_preserves_document_bytes_and_guidance_independent_of_top_k(app_client, monkeypatch, corpus, top_k):
    from backend import main
    publish(corpus, [(str(i), f"청년 주거 지원 {i}") for i in range(8)], api_id="19990008")
    build(corpus)
    monkeypatch.setattr(main, "detail_list_retriever", DetailListRetriever())
    body = {"query": "청년 주거 지원", "top_k": top_k, "use_vector": False}
    before = app_client.post("/search", json=body)
    after = app_client.post("/search", json={**body, "include_detail_items": True})
    payload = after.json()
    assert len(payload.pop("detail_items")) == 5
    assert payload.pop("detail_items_status")["truncated"]
    assert json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode() == before.content


def test_detail_failure_preserves_results_and_existing_guidance(app_client, monkeypatch):
    from backend import main
    meta = {"api_id": "19990001", "source": "openapi_new", "title": "document"}
    guide = {**meta, "api_id": "19990002", "title": "guidance"}
    monkeypatch.setattr(main, "rank_candidates", lambda **kw: SimpleNamespace(results=[meta], guidance_candidate=guide,
                        vector_candidates=[], lexical_candidates=[meta], fusion="lexical", unavailable_ids=[]))
    before = app_client.post("/search", json={"query": "지원", "use_vector": False}).json()
    def fail(*a, **kw):
        raise RuntimeError("fake detail subsystem failure")
    monkeypatch.setattr(main.detail_list_retriever, "search", fail)
    after = app_client.post("/search", json={"query": "지원", "use_vector": False, "include_detail_items": True}).json()
    assert after.pop("detail_items") == []
    assert after.pop("detail_items_status")["state"] == "unavailable"
    assert after == before and "guidance_candidate" in after


def cross_document_generation(corpus, extra_required=False, data_required=("id", "period", "classification"),
                              data_optional=(), detail_fields=()):
    root, _ = publish(corpus, [("001", "주거 통계")])
    manifest_path = root / "generations/one/manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    profile = manifest["profile"]
    targets = {}
    for key, api_id, op_name, required in (
        ("detail_target", "19990002", "Metadata", ["id"] + (["missing"] if extra_required else [])),
        ("data_target", "19990003", "ReadData", list(data_required)),
    ):
        params = [{"name": n, "required": True} for n in required]
        fields = []
        if key == "data_target":
            params += [{"name": n, "required": False} for n in data_optional]
        else:
            fields = [{"name": n} for n in detail_fields]
        raw = {"api_id": api_id, "api_type": "openapi_new", "info": {"license": {"redistributable": False}},
               "api_spec": {"operations": [{"operation_id": op_name, "method": "GET", "url": "https://apis.data.go.kr/fake/" + op_name,
                                             "request_params": params, "response_fields": fields}]}}
        path = corpus[0] / "openapi_new" / (api_id + ".json")
        put(path, raw)
        profile[key] = {"source": "openapi_new", "api_id": api_id, "api_spec_hash": digest(raw["api_spec"])}
        if key == "data_target":
            profile[key].update(operation_id=op_name, params={"id": {"field": "id"}})
        targets[key] = {"path": "openapi_new/" + api_id + ".json", "checksum": byte_digest(path.read_bytes()),
                        "api_spec_hash": digest(raw["api_spec"])}
    profile["detail_operation_id"] = "Metadata"
    manifest.update(profile_hash=digest(profile), targets=targets)
    row_path = root / manifest["rows"]["path"]
    row = json.loads(row_path.read_bytes())
    row["detail"].update(source="openapi_new", api_id="19990002", operation_id="Metadata")
    row["classification_paths"] = [[{"id": "root-a", "name": "분류 경로"}], [{"id": "root-b", "name": "두 번째 분류"}]]
    stable = {k: v for k, v in row.items() if k not in ("row_hash", "collected_at", "origin")}
    stable["origin"] = {k: v for k, v in row["origin"].items() if k != "params"}
    row["row_hash"] = digest(stable)
    row_path.write_bytes(encode(row) + b"\n")
    manifest["rows"] = ref(root, row_path)
    put(manifest_path, manifest)
    put(root / "current.json", ref(root, manifest_path))
    return root


def test_cross_document_binding_is_ready_only_for_metadata_and_keeps_source_permission(corpus):
    cross_document_generation(corpus)
    assert build(corpus)["rows"] == 1
    rows, _ = DetailListRetriever().search("분류 경로")
    assert len(rows) == 1 and rows[0]["license"]["redistributable"]
    assert rows[0]["service_id"] == "openapi_new:19990001"
    assert rows[0]["detail_call"] == {"operation_id": "Metadata", "params": {"id": "001"}, "status": "ready",
                                     "missing_params": [], "binding": "cross_document", "service_id": "openapi_new:19990002"}
    assert rows[0]["data_access"]["status"] == "needs_input"
    assert set(rows[0]["data_access"]["missing_params"]) == {"period", "classification"}
    # 값 호출 틀에 필요한 이미 아는 값(식별자·쪽·형식 인자)을 카드가 싣고, 모르는 필수 인자와 겹치지 않는다
    assert rows[0]["data_access"]["supplied_params"] == {"id": "001"}
    assert not set(rows[0]["data_access"]["supplied_params"]) & set(rows[0]["data_access"]["missing_params"])
    assert len(rows[0]["classification_paths"]) == 2


@pytest.mark.parametrize("cycles,query,filled,basis", [
    # 수록주기 표기마다 조회 주기 코드가 정해지고, 질의 기간을 덮으면 요청 시점으로 채운다
    ([("년", "2005", "2024")], "분류 경로 2024년", {"prdSe": "Y", "startPrdDe": "2024", "endPrdDe": "2024"}, "requested"),
    ([("월", "2012.07", "2026.10")], "분류 경로 2025년", {"prdSe": "M", "startPrdDe": "202501", "endPrdDe": "202512"}, "requested"),
    ([("5년", "2010", "2020")], "분류 경로 2020년", {"prdSe": "F", "startPrdDe": "2020", "endPrdDe": "2020"}, "requested"),
    # 수록 끝이 질의 기간보다 앞이면 수록 끝 시점으로 채우고 요청 시점의 대체임을 표시한다
    ([("년", "2005", "2024")], "분류 경로 2026년", {"prdSe": "Y", "startPrdDe": "2024", "endPrdDe": "2024"}, "nearest_covered_not_requested"),
    # 질의에 기간이 없으면 수록 끝 시점
    ([("년", "2005", "2024")], "분류 경로", {"prdSe": "Y", "startPrdDe": "2024", "endPrdDe": "2024"}, "latest_covered"),
    # 요청 일부만 덮으면 표가 가진 부분만 부른다
    ([("년", "2005", "2024")], "분류 경로 2023~2025", {"prdSe": "Y", "startPrdDe": "2023", "endPrdDe": "2024"}, "partial_covered"),
    ([("월", "2012.07", "2026.10")], "분류 경로 2026년", {"prdSe": "M", "startPrdDe": "202601", "endPrdDe": "202610"}, "partial_covered"),
    # 분기 요청도 월 주기 표는 그 분기의 달로 채운다
    ([("월", "2012.07", "2026.10")], "분류 경로 2024년 1분기", {"prdSe": "M", "startPrdDe": "202401", "endPrdDe": "202403"}, "requested"),
])
def test_period_enrichment_fills_period_params_of_data_access(corpus, cycles, query, filled, basis):
    cross_document_generation(corpus, data_required=("id", "objL1", "prdSe", "newEstPrdCnt"))
    enrich(corpus[1] / "openapi_new/19990001/flat", "span", [periods("001", *cycles)])
    build(corpus)
    [row] = DetailListRetriever().search(query)[0]
    access = row["data_access"]
    assert set(access["missing_params"]) == {"objL1"} and access["period_params"] == filled and access["period_basis"] == basis


def test_data_access_is_not_filled_when_the_table_cycle_is_coarser_than_the_requested_unit(corpus):
    cross_document_generation(corpus, data_required=("id", "objL1", "prdSe", "newEstPrdCnt"))
    enrich(corpus[1] / "openapi_new/19990001/flat", "span", [periods("001", ("년", "2005", "2024"))])
    build(corpus)
    [row] = DetailListRetriever().search("분류 경로 2024년 3분기")[0]
    assert row["period_fit"] == "coarser_cycle"
    assert set(row["data_access"]["missing_params"]) == {"objL1", "prdSe", "newEstPrdCnt"} and "period_params" not in row["data_access"]


@pytest.mark.parametrize("period", [None, [("분기", "2000 1/4", "2024 4/4")]])
def test_data_access_without_known_period_code_keeps_old_shape(corpus, period):
    cross_document_generation(corpus, data_required=("id", "objL1", "prdSe", "newEstPrdCnt"))
    if period:
        enrich(corpus[1] / "openapi_new/19990001/flat", "span", [periods("001", *period)])
    build(corpus)
    [row] = DetailListRetriever().search("분류 경로 2024년")[0]
    assert set(row["data_access"]["missing_params"]) == {"objL1", "prdSe", "newEstPrdCnt"}
    assert "period_params" not in row["data_access"] and "period_basis" not in row["data_access"]


AXIS_FAMILY = ("id", "objL1", "prdSe", "newEstPrdCnt"), tuple(f"objL{n}" for n in range(2, 9))


@pytest.mark.parametrize("required,optional,detail_fields,expected", [
    # 번호 붙은 인자가 첫째만 필수인 연산에 메타 호출이 분류 구분·코드 열을 내면 묶음을 싣는다
    (*AXIS_FAMILY, ("OBJ_ID", "ITM_ID", "OBJ_NM"), [f"objL{n}" for n in range(1, 9)]),
    # 반대 사례: 묶음이 없거나, 둘뿐이거나, 번호가 이어지지 않거나, 메타 호출이 열을 내지 않으면 싣지 않는다
    (AXIS_FAMILY[0], (), ("OBJ_ID", "ITM_ID"), None),
    (AXIS_FAMILY[0], ("objL2",), ("OBJ_ID", "ITM_ID"), None),
    (AXIS_FAMILY[0], ("objL2", "objL4", "objL5"), ("OBJ_ID", "ITM_ID"), None),
    (AXIS_FAMILY[0], AXIS_FAMILY[1], (), None),
    (AXIS_FAMILY[0], AXIS_FAMILY[1], ("OBJ_ID",), None),
    # 둘째부터도 필수라고 명세가 적었으면 이미 필수 목록에 있어 따로 싣지 않는다
    (("id", "objL1", "objL2", "objL3", "prdSe"), (), ("OBJ_ID", "ITM_ID"), None),
])
def test_data_access_names_the_axis_params_the_spec_marks_optional_after_the_first(corpus, required, optional, detail_fields, expected):
    cross_document_generation(corpus, data_required=required, data_optional=optional, detail_fields=detail_fields)
    build(corpus)
    [row] = DetailListRetriever().search("분류 경로")[0]
    access = row["data_access"]
    assert (access["axes"]["params"] if "axes" in access else None) == expected
    if expected:
        assert access["axes"] == {"params": expected, "axis_field": "OBJ_ID", "code_field": "ITM_ID"}
        assert "objL2" not in access["missing_params"]   # 선택 인자는 필수 누락 목록에 섞지 않는다


def test_cross_document_missing_required_input_and_changed_target_are_excluded(corpus):
    cross_document_generation(corpus, extra_required=True)
    result = build(corpus)
    assert result["rows"] == 0 and result["excluded_lists"][0]["reason"] == "unresolved_detail_input"
    cross_document_generation(corpus)
    build(corpus)
    target = corpus[0] / "openapi_new/19990002.json"
    raw = json.loads(target.read_bytes())
    raw["api_spec"]["operations"][0]["request_params"].append({"name": "new_required", "required": True})
    put(target, raw)
    rows, status = DetailListRetriever().search("주거")
    assert rows == [] and status["excluded_lists"][0]["reason"] == "target_binding_changed"


@pytest.mark.parametrize("mode", ["tree", "chain"])
def test_graph_generations_use_profile_supplies_without_changing_parent_identity(corpus, mode):
    root, parent = publish(corpus, [("001", "주거 규정")])
    path = root / "generations/one/manifest.json"
    manifest = json.loads(path.read_bytes())
    raw = json.loads(parent.read_bytes())
    profile = manifest["profile"]
    profile["traversal"] = mode
    ops = raw["api_spec"]["operations"]
    if mode == "tree":
        profile["tree"] = {"parent_param": "parent"}
        ops[0]["request_params"].append({"name": "parent", "required": True})
    else:
        ops[0]["request_params"].append({"name": "id", "required": True})
        ops += [{"operation_id": "Roots", "request_params": [], "response_fields": [{"name": "seed"}]},
                {"operation_id": "Topics", "request_params": [{"name": "seed", "required": True}], "response_fields": [{"name": "id"}]}]
        profile["stages"] = [{"operation_id": "Roots", "next_params": {"seed": {"field": "seed"}}},
                             {"operation_id": "Topics", "next_params": {"id": {"field": "id"}}},
                             {"operation_id": "List", "next_params": {}}]
    put(parent, raw)
    profile["api_spec_hash"] = digest(raw["api_spec"])
    manifest["parent"].update(checksum=byte_digest(parent.read_bytes()), api_spec_hash=digest(raw["api_spec"]))
    manifest["profile_hash"] = digest(profile)
    row_path = root / manifest["rows"]["path"]
    row = json.loads(row_path.read_bytes())
    row["license_ref"]["parent_checksum"] = manifest["parent"]["checksum"]
    row["classification_paths"] = [[{"id": "ancestor", "name": "분류 경로"}]]
    stable = {k: v for k, v in row.items() if k not in ("row_hash", "collected_at", "origin")}
    stable["origin"] = {k: v for k, v in row["origin"].items() if k != "params"}
    row["row_hash"] = digest(stable)
    row_path.write_bytes(encode(row) + b"\n")
    manifest["rows"] = ref(root, row_path)
    put(path, manifest)
    put(root / "current.json", ref(root, path))
    result = build(corpus)
    assert result["rows"] == 1 and result["excluded_lists"] == []
    [found], _ = DetailListRetriever().search("분류 경로")
    assert found["service_id"] == "openapi_new:19990001" and found["detail_call"]["status"] == "ready"
    assert found["sibling_call"] == {"service_id": "openapi_new:19990001", "operation_id": "List", "status": "ready",
                                     "params": {"pageNo": "1", "numOfRows": "10", ("parent" if mode == "tree" else "id"): ("ancestor" if mode == "tree" else "001")}}


def test_numbered_code_pairs_and_period_codes_are_http_semantics_not_measures(app_client, monkeypatch, tmp_path):
    from backend import main
    from backend.core import config
    fields = [{"name": n, "path": n, "type": "string", "description": d} for n, d in [
        ("X1", "분류값 1"), ("X1_NM", "분류값명 1"), ("X2", "분류값 2"), ("X2_NM", "분류값명 2"),
        ("PRD_SE", "수록주기"), ("PRD_DE", "수록시점"), ("DT", "수치값")]]
    raw = {"api_id": "19990100", "api_type": "openapi_new", "info": {}, "api_spec": {"operations": [{
        "operation_id": "Read", "method": "GET", "url": "https://apis.data.go.kr/fake/Read", "request_params": [], "response_fields": fields}]}}
    folder = tmp_path / "axis-docs"
    put(folder / "openapi_new/19990100.json", raw)
    monkeypatch.setattr(config, "APIDATA_ROOT", folder)
    main.detail_provider.reload()
    detail = app_client.get("/services/openapi_new:19990100").json()
    meanings = {f["name"]: f.get("semantic") for f in detail["response_fields"]}
    assert meanings["X1"]["role"] == meanings["X2"]["role"] == "classification_axis"
    assert meanings["X1_NM"]["role"] == "classification_label"
    assert meanings["PRD_SE"]["kind"] == "category" and meanings["PRD_SE"]["role"] == "period_code"
    assert meanings["PRD_DE"]["role"] == "observation_period"
    assert "measure_role" not in meanings["DT"] and meanings["DT"]["kind"] == "numeric"
    assert detail["endpoints"][0]["semantics"]["response_structure_hints"] == ["numbered_code_axes"]
    assert "X1_OBJ_NM" not in meanings


# --- 목록 항목 보강 결과(수록 기간) 결속: 일반 결속·미확인/없음 구별·period_fit·대안·범위 표시 ---
def enrich(root, name, lines):
    path = root / "enrichments" / name / "results.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(json.dumps(line, ensure_ascii=False).encode() + b"\n" for line in lines))


def periods(item, *rows, status="ok", at="2026-11-28T20:11:49+00:00"):
    values = [{"A": cycle, "B": start, "C": end} for cycle, start, end in rows]    # 필드 이름은 보지 않는다
    return {"item_id": item, "status": status, "reason": "", "values": values, "collected_at": at}


def card_of(rows, item_id):
    [found] = [row for row in rows if row["item_id"] == item_id]
    return found


def test_enrichment_results_bind_by_item_and_project_period_with_missing_unknown_and_no_data_distinguished(corpus):
    root, _ = publish(corpus, [("01", "지원 하나"), ("02", "지원 둘"), ("03", "지원 셋"), ("04", "지원 넷"), ("05", "지원 다섯")])
    enrich(root, "span", [periods("01", ("년", "2015", "2023")),
                          periods("02", ("년", "2015", "2020"), ("월", "2012.07", "2026.10"), ("분기", "1970 1/4", "2026 3/4")),
                          {"item_id": "03", "status": "failed", "reason": "total_missing", "values": []},
                          {"item_id": "04", "status": "no_data", "reason": "", "values": []}])     # 05는 결과 없음
    enrich(root, "other", [{"item_id": "01", "status": "ok", "values": [{"label": "가", "count": "12"}]}])
    assert build(corpus)["rows"] == 5
    rows, status = DetailListRetriever().search("지원")
    assert card_of(rows, "01")["period"] == [{"cycle": "년", "start": "2015", "end": "2023"}]
    assert card_of(rows, "01")["period_as_of"] == "2026-11-28"
    assert [(p["cycle"], p["start"], p["end"]) for p in card_of(rows, "02")["period"]] == [
        ("년", "2015", "2020"), ("월", "2012.07", "2026.10"), ("분기", "1970 1/4", "2026 3/4")]
    assert card_of(rows, "04")["period"] == [] and "period_as_of" not in card_of(rows, "04")        # 확인한 자료 없음
    assert "period" not in card_of(rows, "03") and "period" not in card_of(rows, "05")              # 미확인
    assert all("enrichments" not in row and "period_fit" not in row for row in rows)               # 질의에 기간이 없으면 fit도 없다
    [scope] = status["enrichment_lists"]
    assert scope == {"service_id": "openapi_new:19990001", "list_id": "flat", "enrichments": {
        "span": {"ok": 2, "no_data": 1, "failed": 1, "items": 5}, "other": {"ok": 1, "no_data": 0, "failed": 0, "items": 5}}}
    # 모양이 기간이 아닌 보강 값은 좁혀 저장만 하고 period로 읽지 않는다
    stored = {r["row"]["item_id"]: r["row"] for r in DetailListRetriever()._load(corpus[2])[1]}
    assert stored["01"]["enrichments"]["other"]["values"] == [{"label": "가", "count": "12"}] and "period" in stored["01"]


def test_period_fit_states_and_same_title_alternatives_carry_period(corpus, monkeypatch):
    from backend.core import config
    monkeypatch.setattr(config, "DETAIL_LIST_RESULT_LIMIT", 20)
    root, _ = publish(corpus, [("01", "지원 하나"), ("02", "지원 둘"), ("03", "지원 셋"), ("04", "지원 넷"), ("05", "지원 다섯"), ("06", "지원 여섯"),
                               ("11", "연도별 안내"), ("12", "연도별 안내"), ("13", "연도별 안내")])
    enrich(root, "span", [periods("01", ("년", "2015", "2023")), periods("02", ("년", "2015", "2030")), periods("03", ("년", "2030", "2031")),
                          periods("04", ("년", "2015", "2020"), ("년", "2027", "2030")),     # 요청 연도가 두 행 사이
                          periods("05", ("년", "2020", "2025 3/4"), ("월", "2024.07", "2026.12")),
                          {"item_id": "06", "status": "failed", "reason": "x", "values": []},
                          periods("11", ("년", "2015", "2023")), periods("12", ("년", "2015", "2026")), periods("13", ("년", "2030", "2040"))])
    build(corpus)
    rows, status = DetailListRetriever().search("지원 2025년")
    fits = {row["item_id"]: row["period_fit"] for row in rows}
    assert fits == {"01": "ends_before", "02": "covers", "03": "starts_after", "04": "unknown", "05": "covers", "06": "unknown"}
    rows, _ = DetailListRetriever().search("지원 2025년 이전")        # 열린 기간 표기는 정하지 않는다
    assert all("period_fit" not in row for row in rows)
    assert "period" not in card_of(DetailListRetriever().search("지원 2025년")[0], "06")      # failed는 미확인이라 unknown
    [group], _ = DetailListRetriever().search("연도별 안내 2025년")
    assert group["same_title_count"] == 3 and group["period_fit"] in ("ends_before", "covers", "starts_after")
    alternatives = {a["item_id"]: (a["period"][0]["end"], a["period_fit"]) for a in group["same_title_alternatives"]}
    own = {group["item_id"]: (group["period"][0]["end"], group["period_fit"])}
    assert {**own, **alternatives} == {"11": ("2023", "ends_before"), "12": ("2026", "covers"), "13": ("2040", "starts_after")}


def test_query_period_ranks_covering_cards_before_ends_before_cards_ahead_of_the_limit(corpus, monkeypatch):
    from backend.core import config
    monkeypatch.setattr(config, "DETAIL_LIST_RESULT_LIMIT", 2)
    root, _ = publish(corpus, [(f"0{n}", f"지원 항목{n}") for n in range(1, 8)])
    # 01~04는 수록 끝이 질의 연도보다 앞, 05는 덮음, 06은 보강 칸 없음(미확인), 07은 보강 없는 시작 이후
    enrich(root, "span", [periods(f"0{n}", ("년", "2015", "2020")) for n in range(1, 5)] +
           [periods("05", ("년", "2015", "2026")), periods("07", ("년", "2030", "2031"))])
    build(corpus)
    ranked = [row["item_id"] for row in DetailListRetriever().search("지원 2025년")[0]]
    assert ranked == ["05", "06"]                      # covers·미확인이 ends_before·starts_after 앞, 같은 부류 안은 기존 순서
    plain = [row["item_id"] for row in DetailListRetriever().search("지원")[0]]
    assert plain == ["01", "02"]                      # 질의에 기간이 없으면 순서 불변
    undated = [row["item_id"] for row in DetailListRetriever().search("지원 항목")[0]]
    assert undated == ["01", "02"]


def test_lists_without_results_keep_old_behavior_and_changed_results_rebuild_without_retokenizing(corpus, monkeypatch):
    root, _ = publish(corpus, [("01", "지원 하나"), ("02", "지원 둘")])
    build(corpus)
    manifest, _ = DetailListRetriever()._load(corpus[2])
    assert "enrichment_coverage" not in manifest and all("enrichment_hash" not in v for v in manifest["inputs"].values())
    rows, status = DetailListRetriever().search("지원 2025년")
    assert all(not {"period", "period_as_of", "period_fit", "enrichments"} & row.keys() for row in rows) and "enrichment_lists" not in status
    enrich(root, "span", [periods("01", ("년", "2015", "2023"))])
    monkeypatch.setattr(builder, "row_terms", lambda row: pytest.fail("보강 결과만 바뀌어도 토큰화하면 안 된다"))
    assert build(corpus)["changed"] is True and build(corpus)["changed"] is False
    enrich(root, "span", [periods("01", ("년", "2015", "2026"))])
    assert build(corpus)["changed"] is True
    rows, _ = DetailListRetriever().search("지원 2025년")
    assert card_of(rows, "01")["period_fit"] == "covers" and card_of(rows, "02")["period_fit"] == "unknown"
    # 결과가 사라지면 이전 기간이 남지 않는다
    (root / "enrichments" / "span" / "results.jsonl").unlink()
    build(corpus)
    rows, _ = DetailListRetriever().search("지원 2025년")
    assert all(not {"period", "period_fit"} & row.keys() for row in rows)


def test_public_view_hides_items_of_non_redistributable_parents_and_marks_their_lists(app_client, monkeypatch, corpus):
    """바깥 응답 거름: 부모 허락이 재배포가 아닌 허브는 항목 자리를 내지 않고 상태에 목록만 표시한다. 재배포 부모의 항목·상태는 그대로다."""
    from backend import main
    from backend.core import config
    publish(corpus, [("1", "청년 지원 비공개")], license=False)
    publish(corpus, [("2", "청년 지원 공개")], api_id="19990002", source="openapi_old", license=True)
    build(corpus)
    monkeypatch.setattr(main, "detail_list_retriever", DetailListRetriever())
    body = {"query": "청년 지원", "use_vector": False, "include_detail_items": True}
    off = app_client.post("/search", json=body).json()
    assert {row["service_id"] for row in off["detail_items"]} == {"openapi_new:19990001", "openapi_old:19990002"}
    monkeypatch.setattr(config, "PUBLIC_VIEW", True)
    monkeypatch.setattr(main.catalog_listing, "redistributable_ids", lambda: frozenset({"openapi_old:19990002"}))
    on = app_client.post("/search", json=body).json()
    assert [row["service_id"] for row in on["detail_items"]] == ["openapi_old:19990002"]
    assert on["detail_items"] == [row for row in off["detail_items"] if row["service_id"] == "openapi_old:19990002"]
    assert on["detail_items_status"]["restricted_lists"] == [{"service_id": "openapi_new:19990001", "list_id": "flat"}]
    assert on["detail_items_status"]["searched_lists"] == 1 and on["detail_items_status"]["state"] == "ready"
    assert "청년 지원 비공개" not in json.dumps(on, ensure_ascii=False)


def test_public_view_filters_items_before_the_limit_so_hidden_parents_do_not_take_slots(app_client, monkeypatch, corpus):
    from backend import main
    from backend.core import config
    monkeypatch.setattr(config, "DETAIL_LIST_RESULT_LIMIT", 3)
    publish(corpus, [(str(i), f"청년 지원 비공개 {i}") for i in range(6)], license=False)
    publish(corpus, [(str(i), f"청년 지원 공개 {i}") for i in range(6)], api_id="19990002", source="openapi_old", license=True)
    build(corpus)
    monkeypatch.setattr(main, "detail_list_retriever", DetailListRetriever())
    body = {"query": "청년 지원 비공개", "use_vector": False, "include_detail_items": True}
    off = app_client.post("/search", json=body).json()
    assert any(row["service_id"] == "openapi_new:19990001" for row in off["detail_items"]) and "restricted_lists" not in off["detail_items_status"]
    monkeypatch.setattr(config, "PUBLIC_VIEW", True)
    on = app_client.post("/search", json=body).json()
    assert len(on["detail_items"]) == 3 and {row["service_id"] for row in on["detail_items"]} == {"openapi_old:19990002"}
    assert on["detail_items_status"]["restricted_lists"] == [{"service_id": "openapi_new:19990001", "list_id": "flat"}]


def test_period_rerank_does_not_overturn_topic_relevance_beyond_a_band(corpus):
    # 주제 낱말이 모두 걸린 ends_before 카드(01)가 낱말 하나만 걸린 covers 카드(02·03)에 밀리지 않고, 비슷한 관련도에선 covers가 앞선다.
    root, _ = publish(corpus, [("01", "청년 창업 지원금"), ("02", "청년 안내"), ("03", "창업 안내"), ("04", "청년 창업 지원금 현황")])
    enrich(root, "span", [periods("01", ("년", "2015", "2020")), periods("02", ("년", "2015", "2026")),
                          periods("03", ("년", "2015", "2026")), periods("04", ("년", "2015", "2026"))])
    build(corpus)
    ranked = [row["item_id"] for row in DetailListRetriever().search("청년 창업 지원금 2025년")[0]]
    assert ranked[:2] == ["04", "01"] and ranked.index("01") < ranked.index("02")


def test_period_argument_drives_period_fit_and_ranking_like_a_year_in_the_query(corpus):
    root, _ = publish(corpus, [(f"0{n}", f"지원 항목{n}") for n in range(1, 4)])
    enrich(root, "span", [periods("01", ("년", "2015", "2020")), periods("02", ("년", "2015", "2020")),
                          periods("03", ("년", "2015", "2026"))])
    build(corpus)
    retriever = DetailListRetriever()
    by_year = retriever.search("지원 2025년")[0]
    by_argument = retriever.search("지원 항목", period="2025")[0]
    assert [(r["item_id"], r["period_fit"]) for r in by_argument] == [(r["item_id"], r["period_fit"]) for r in by_year] \
        == [("03", "covers"), ("01", "ends_before"), ("02", "ends_before")]
    overridden = retriever.search("지원 2018년", period="2025")[0]
    assert [r["item_id"] for r in overridden] == ["03", "01", "02"]
    # 인자가 없으면 현행과 같다: 연도 없는 질의는 period_fit도 순서 바꿈도 없다
    plain = retriever.search("지원 항목")[0]
    assert [r["item_id"] for r in plain] == ["01", "02", "03"] and all("period_fit" not in r for r in plain)


def test_period_fit_partial_and_coarser_cycle_carry_facts_and_coarser_cards_rank_behind(corpus):
    root, _ = publish(corpus, [("01", "지원 연표"), ("02", "지원 월표"), ("03", "지원 분기표"), ("04", "지원 짧은표")])
    enrich(root, "span", [periods("01", ("년", "2015", "2026")), periods("02", ("월", "2015.01", "2026.10")),
                          periods("03", ("분기", "2015 1/4", "2025 3/4")), periods("04", ("년", "2015", "2024"))])
    build(corpus)
    retriever = DetailListRetriever()
    # 분기 요청: 연 주기 표는 기간이 맞아도 값이 없다(coarser_cycle). 월·분기 주기 표는 덮는다
    rows, _ = retriever.search("지원", period="2025Q3")
    assert {r["item_id"]: r["period_fit"] for r in rows} == {"01": "coarser_cycle", "02": "covers", "03": "covers", "04": "ends_before"}
    assert [r["item_id"] for r in rows][:2] == ["02", "03"]            # 덮는 표가 앞, 연 주기 표는 관련도 띠 밖이 아니어도 뒤로
    # 연 요청 범위: 일부만 덮는 표는 partial과 덮는 끝을 싣는다
    rows, _ = retriever.search("지원", period="2024~2025")
    by_id = {r["item_id"]: r for r in rows}
    assert by_id["04"]["period_fit"] == "partial" and by_id["04"]["covered_until"] == "2024"
    assert by_id["03"]["period_fit"] == "partial" and by_id["03"]["covered_until"] == "2025 3/4"
    assert by_id["01"]["period_fit"] == "covers" and "covered_until" not in by_id["01"]
    # 질의 문자열의 분기 표기도 같다
    rows, _ = retriever.search("지원 2025년 3분기")
    assert {r["item_id"]: r["period_fit"] for r in rows}["01"] == "coarser_cycle"


def folder(*ids):
    return [[{"id": i, "name": f"분류 {i}"} for i in ids]]


def test_same_folder_derived_cards_are_capped_so_other_folders_fill_the_slots_and_folded_siblings_are_summarized(corpus):
    root, _ = publish(corpus, [("A1", "청년 인구 현황 가"), ("A2", "청년 인구 현황 나"), ("A3", "청년 인구 현황 다"), ("A4", "청년 인구 현황 라"),
                               ("B1", "인구 현황 마"), ("C1", "청년 현황 바"), ("D1", "청년 인구 사"), ("E1", "인구 아")],
                      classification_paths={**{k: folder("top", "a") for k in ("A1", "A2", "A3", "A4")}, "B1": folder("top", "b"),
                                            "C1": folder("top", "c"), "D1": folder("top", "d"), "E1": folder("top", "e")})
    enrich(root, "span", [periods("A3", ("년", "2015", "2021")), periods("A4", ("년", "2019", "2023")),
                          periods("A1", ("년", "2015", "2023")), periods("A2", ("년", "2015", "2023"))])
    build(corpus)
    rows, status = DetailListRetriever().search("청년 인구 현황")
    ids = [r["item_id"] for r in rows]
    assert len(rows) == 5 and [i for i in ids if i.startswith("A")] == ["A1", "A2"]          # 계열당 둘, 관련도 1위는 그대로
    assert ids[0] == "A1" and len({i[0] for i in ids}) == 4 and status["truncated"]
    folded = rows[0]["family_folded"]
    assert folded["count"] == 2 and folded["titles"] == ["청년 인구 현황 다", "청년 인구 현황 라"]
    assert folded["period"] == {"start": "2015", "end": "2023"} and "covering" not in folded
    assert sum("family_folded" in r for r in rows) == 1
    dated, _ = DetailListRetriever().search("청년 인구 현황 2022년")                          # 요청 기간을 덮는 접힌 표 수
    assert dated[0]["family_folded"]["covering"] == 1                                       # A4(2019~2023)만 덮고 A3(~2021)은 아니다


def test_a_single_folder_or_short_paths_keep_the_old_order_and_do_not_fold_away_slots(corpus, monkeypatch):
    from backend.core import config
    monkeypatch.setattr(config, "DETAIL_LIST_RESULT_LIMIT", 3)
    # 폴더가 하나뿐이면 모자라는 칸을 접힌 카드로 채워 순서가 그대로다. 마디 하나짜리 경로(최상위 분류 이름)는 묶지 않는다
    publish(corpus, [(f"S{n}", f"지원 현황 {n}") for n in range(1, 6)],
            classification_paths={f"S{n}": folder("top", "only") for n in range(1, 6)})
    publish(corpus, [(f"T{n}", f"복지 안내 {n}") for n in range(1, 6)], api_id="19990002", list_id="flat",
            classification_paths={f"T{n}": folder("category") for n in range(1, 6)})
    build(corpus)
    same, _ = DetailListRetriever().search("지원 현황")
    assert [r["item_id"] for r in same] == ["S1", "S2", "S3"] and same[0]["family_folded"]["count"] == 2
    short, _ = DetailListRetriever().search("복지 안내")
    assert [r["item_id"] for r in short] == ["T1", "T2", "T3"] and all("family_folded" not in r for r in short)


def named(*names):
    return [[{"id": f"n{i}", "name": name} for i, name in enumerate(names)]]


PAD = " 가가 나나 다다 라라 마마 바바 사사 아아 자자 차차"


def test_cards_published_for_another_region_rank_behind_unnamed_and_same_region_cards_only_when_the_query_names_a_region(corpus):
    # 경로가 다른 도시를 발행 지역으로 적은 카드(X)는 관련도가 앞서도 질의 도시가 같거나(S) 지역을 안 적은(N) 카드 뒤로 간다. 지역을 안 적은 질의는 순서가 그대로다.
    root, _ = publish(corpus, [("X1", "인구 현황"), ("X2", "인구 현황 하"), ("N1", "인구 현황" + PAD + " 하하"), ("S1", "인구 현황" + PAD)],
                      classification_paths={"X1": named("지역통계", "경상남도", "경상남도창원시기본통계"),
                                            "X2": named("지역통계", "경기도", "경기도성남시기본통계"),
                                            "N1": named("통계", "동향"),
                                            "S1": named("지역통계", "경기도", "경기도수원시기본통계")})
    build(corpus)
    retriever = DetailListRetriever()
    plain = [r["item_id"] for r in retriever.search("인구 현황")[0]]
    assert plain.index("X1") < plain.index("N1") and plain.index("X2") < plain.index("S1")   # 지역이 없는 질의는 관련도 순서 그대로
    city = [r["item_id"] for r in retriever.search("수원시 인구 현황")[0]]
    assert set(city[:2]) == {"N1", "S1"} and set(city[2:]) == {"X1", "X2"}                  # 창원·성남(다른 시군구)은 뒤
    province = [r["item_id"] for r in retriever.search("경기도 인구 현황")[0]]
    assert province.index("X1") > province.index("N1") and province.index("X2") < province.index("X1")   # 시도만 지목: 같은 시도 안 다른 시는 충돌 아님


def test_region_conflict_is_judged_from_path_nodes_not_titles(corpus):
    root, _ = publish(corpus, [("C1", "인구 현황"), ("T1", "창원시 인구 현황" + PAD), ("S1", "인구 현황" + PAD + " 하하"), ("W1", "인구 현황" + PAD)],
                      classification_paths={"C1": named("지역통계", "경상남도", "경상남도김해시기본통계"),
                                            "T1": named("인구", "동향"),                           # 제목에만 다른 도시 이름: 경로가 지역을 안 적었으니 충돌 아님
                                            "S1": named("경제일반ㆍ경기", "경기종합지수"),           # 시도 약칭이 마디 가운데에 있는 분류 이름은 지역이 아니다
                                            "W1": named("지역통계", "경기도", "경기도수원시기본통계")})
    build(corpus)
    ids = [r["item_id"] for r in DetailListRetriever().search("수원시 인구 현황")[0]]
    assert ids.index("C1") == 3 and set(ids[:3]) == {"T1", "S1", "W1"}
    assert [r["item_id"] for r in DetailListRetriever().search("인구 현황")[0]][0] == "C1"
