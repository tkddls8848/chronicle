import json
import sys
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import public_view
from .catalog.detail_service import DetailUnavailableError, ServiceDetailProvider
from .catalog.listing import CatalogListing
from .core import config
from .core.service_id import ServiceIdError, normalize_service_id, to_canonical
from .indexing.index_builder import build_status, resolve_device, run_build
from .relations.extractor import derive_relations, signature_from_detail
from .search.faiss_retriever import FAISSRetriever
from .search.lexical_retriever import LexicalRetriever, expand_synonyms, is_guidance_document
from .search.detail_list_retriever import DetailListRetriever
from .search.ranking import rank_candidates
from .search.description_snippets import description_snippets
from .search.relevance import QueryRelevance, topic_query
from .catalog.scope_eligibility import scope_check
from .catalog.region_inventory import MAX_LIMIT as REGION_INVENTORY_MAX, PAGE_LIMIT as REGION_INVENTORY_PAGE, region_inventory

STATIC_DIR = config.BASE_DIR / "frontend"


def _configure_stdio() -> None:
    """콘솔이 리다이렉트돼도(cp949) 한글·기호 출력이 깨지지 않게 한다.

    인덱스가 없을 때의 안내 메시지에는 cp949로 인코딩되지 않는 문자가 있다.
    stdout이 파이프면 그 print가 UnicodeEncodeError를 내는데, 하필 예외 처리
    안에서 터지므로 아래 FAISSRetriever() 한 줄에서 앱 import가 끊긴다.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


_configure_stdio()

retriever = FAISSRetriever()
lexical_retriever = LexicalRetriever()
detail_provider = ServiceDetailProvider()
catalog_listing = CatalogListing()
# 조립된 서버의 카탈로그 서명 확인·필요 시 재생성 상태(component.py)를 health.warming으로 알린다.
warm_started, warm_done = threading.Event(), threading.Event()
detail_list_retriever = DetailListRetriever()

CHANNEL_REASONS = {
    "vector": "vector similarity (ko-sroberta-multitask)",
    "lexical": "lexical BM25 (cjk bigram)",
}

# 화면과 API가 같은 origin이라 CORS를 열지 않는다. 열면 다른 웹페이지가 /build를 부를 수 있다.
app = FastAPI(title="Nara API Document Search", version="0.4.0")
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=2, max_length=config.MAX_QUERY_LENGTH)
    top_k: int = Field(default=config.DEFAULT_TOP_K, ge=1, le=config.MAX_TOP_K)
    use_vector: bool = True
    include_detail_items: bool = False
    # 질의가 찾는 시점(2025, 2025-03, 2023~2025). 있으면 질의 문자열의 기간 해석보다 앞서 period_fit·재순위·scope_check에 쓴다.
    time_range: str | None = Field(default=None, pattern=r"^\d{4}(-?\d{2}|-?[QqHh][1-4])?(~\d{4}(-?\d{2}|-?[QqHh][1-4])?)?$")
    # 질의 지역의 닫힌 문서 목록(region_inventory)의 쪽. 순위로 자르지 않고 service_id 순으로 나눈다.
    # 비우면 시군구는 첫 쪽, 시도는 수와 하위 시군구별 건수만 준다(문서 목록은 offset을 명시해야 받는다).
    region_inventory_offset: int | None = Field(default=None, ge=0)
    region_inventory_limit: int = Field(default=REGION_INVENTORY_PAGE, ge=1, le=REGION_INVENTORY_MAX)
    # 문서 요약(semantics.py)과 유형으로 거른다. 비우면 거르지 않는다.
    callable: str | None = Field(default=None, pattern="^(any|portal_key|keyless|agency_key)$")
    region_code: str | None = Field(default=None, pattern="^(sigungu5|bjdong5|bjd10|hjd8|sido|kma_grid|latlon|name)$")
    period: str | None = Field(default=None, pattern="^(Y|M|YM|YMD|YMDH|YMDHM|YMDHMS)$")
    sweepable: bool | None = None
    # 문서 유형(폴더 이름). 후보를 자르기 전에 거르므로 적은 유형도 top_k를 채운다.
    doc_type: str | None = Field(default=None, pattern="^(" + "|".join(config.API_SOURCES) + ")$")

    def matches(self, meta: dict) -> bool:
        if self.doc_type and meta.get("source") != self.doc_type:
            return False
        kinds = meta.get("callable") or []
        if self.callable == "any" and not kinds:
            return False
        if self.callable not in (None, "any") and self.callable not in kinds:
            return False
        if self.region_code and self.region_code not in (meta.get("region_codes") or []):
            return False
        if self.period and self.period not in (meta.get("periods") or []):
            return False
        return self.sweepable is None or bool(meta.get("sweepable")) == self.sweepable

    def filtered(self) -> bool:
        return any(
            v is not None for v in (self.callable, self.region_code, self.period, self.sweepable, self.doc_type)
        )


# 거를 때 채널마다 먼저 받는 후보 수. 거른 뒤에도 top_k를 채우도록 넉넉히 받는다.
FILTER_POOL = 400


class BuildRequest(BaseModel):
    device: str = Field(default="cpu", pattern="^(cpu|gpu|cuda)$")


def _relative_source_path(path: str) -> str:
    if not path:
        return ""
    try:
        return str(Path(path).resolve().relative_to(config.BASE_DIR))
    except (ValueError, OSError):
        return Path(path).name


def _to_result(meta: dict, query: str) -> dict:
    from .catalog.document_coverage import coverage_summary

    channels = meta.get("match_channels") or ["vector"]
    sid = to_canonical(str(meta.get("api_id", "")), str(meta.get("source", "")))
    file_info = detail_provider.file_search_info(sid) if meta.get("source") == "fileData_csv" else {}
    # 상세 설명을 못 읽으면 색인의 설명으로 돌아간다(빈 설명을 내보내지 않는다).
    description = detail_provider.search_description(sid) or str(meta.get("description") or "")
    snippets = description_snippets(description, query)
    return {
        "service_id":          sid,
        "api_type":            str(meta.get("source", "")),
        "name":                meta.get("title", ""),
        "provider_agency_name": meta.get("provider", ""),
        "category":            meta.get("category", ""),
        "description":         description,
        "coverage_summary":    coverage_summary(meta.get("coverage")),
        **({"description_snippets": snippets} if snippets else {}),
        **({"file_info": file_info} if file_info else {}),
        **({"doc_role": "guidance"} if is_guidance_document(meta) else {}),
        "display_text":        meta.get("description", ""),
        "score":               meta.get("score", 0.0),
        "match_reasons":       [CHANNEL_REASONS.get(c, c) for c in channels],
        "domain_ids":          [],
        "concept_ids":         [],
        "endpoints":           [],
        "request_fields":      [],
        "response_fields":     [],
        "counts":              {"request_fields": 0, "response_fields": 0},
        "facets": {
            "callable":     meta.get("callable") or [],
            "region_codes": meta.get("region_codes") or [],
            "periods":      meta.get("periods") or [],
            "sweepable":    bool(meta.get("sweepable")),
        },
        "source": {
            "refined_path": _relative_source_path(meta.get("source_path", "")),
            "raw_path":     "",
            "url":          meta.get("url", ""),
        },
    }


def _error_response(status_code: int, error_code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"ok": False, "error_code": error_code, "message": message},
    )


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


def index_built_at() -> str:
    """마지막으로 성공한 인덱스 빌드의 완료 시각을 반환한다.

    빌드 manifest는 모든 산출물 기록과 완료 콜백이 성공한 뒤에만 생성된다.
    manifest가 없거나 손상됐으면 완료된 빌드 기록이 없는 것으로 본다.
    """
    try:
        manifest = json.loads(config.BUILD_MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return ""
    built_at = manifest.get("built_at") if isinstance(manifest, dict) else None
    return built_at if isinstance(built_at, str) else ""


@app.get("/health")
def health():
    chunk_count = retriever.collection_count()
    service_count = retriever.service_count()
    return {
        "ok":                    chunk_count is not None,
        "index_built_at":        index_built_at(),
        "services_total":        service_count or 0,
        "chunks_total":          chunk_count or 0,
        "index_collection_total": chunk_count,
        "data_path":             retriever._openapi_dir,
        "index_error":           retriever.last_error() if chunk_count is None else "",
        "index_warning":         retriever.index_warning(),
        "build_state":           build_status.state,
        "warming":               warm_started.is_set() and not warm_done.is_set(),
        "diagnostics":           retriever.diagnostics(),
        "lexical_corpus_total":  lexical_retriever.corpus_size(),
        "lexical_source":        lexical_retriever.corpus_source(),
    }


@app.post("/search")
def search(request: SearchRequest):
    """하이브리드 검색: 벡터(FAISS) + 렉시컬(BM25/cjk bigram)을 RRF로 융합.

    - 두 채널 모두 결과가 있으면 RRF(k=60)로 순위 융합 (score는 RRF 점수)
    - 한 채널만 가용하면 그 채널의 원 점수를 그대로 사용
    - 인덱스·모델이 없어도 렉시컬 채널로 검색이 동작한다
    """
    query = request.query.strip()
    if len(query) < 2:
        raise HTTPException(status_code=400, detail="query must be at least 2 characters")

    vector_search, lexical_search = retriever.search, lexical_retriever.search
    guidance_search = lexical_retriever.guidance_candidates
    if request.filtered():
        def vector_search(q, k):
            return [m for m in retriever.search(q, FILTER_POOL) if request.matches(m)][:k]

        def lexical_search(q, k):
            return [m for m in lexical_retriever.search(q, FILTER_POOL) if request.matches(m)][:k]

        def guidance_search(k):
            return [m for m in lexical_retriever.guidance_candidates(FILTER_POOL) if request.matches(m)][:k]

    ranked = rank_candidates(
        query=query,
        top_k=request.top_k,
        use_vector=request.use_vector,
        vector_search=vector_search,
        lexical_search=lexical_search,
        detail_available=detail_provider.has_detail,
        guidance_search=guidance_search,
    )

    results = [_to_result(m, query) for m in ranked.results]
    response = {
        "query": query,
        "results": results,
        **({"guidance_candidate": _to_result(ranked.guidance_candidate, query)} if ranked.guidance_candidate else {}),
        "data_ready": detail_provider.data_ready(),
        "diagnostics": {
            "vector_enabled":     request.use_vector,
            "vector_candidates":  len(ranked.vector_candidates),
            "vector_error":       (retriever.last_error() or retriever.index_warning()) if not ranked.vector_candidates else "",
            "vector_search":      retriever.search_diagnostics() if request.use_vector else {},
            "vector_rrf_weight":  config.VECTOR_RRF_WEIGHT,
            "lexical_rrf_weight": config.LEXICAL_RRF_WEIGHT,
            "coverage_prior_bonus": config.COVERAGE_PRIOR_BONUS,
            "lexical_candidates": len(ranked.lexical_candidates),
            "lexical_source":     lexical_retriever.corpus_source(),
            "fusion":             ranked.fusion,
            "unavailable_candidates": ranked.unavailable_ids,
        },
    }
    if request.include_detail_items:
        try:
            items, status = detail_list_retriever.search(
                query, matches=request.matches, redistributable_only=config.PUBLIC_VIEW, period=request.time_range,
            )
        except Exception:
            items, status = [], {"state": "unavailable", "method": "bm25", "returned": 0,
                                 "truncated": False, "excluded_lists": [], "incomplete_lists": 0,
                                 "note": "목록 검색을 확인하지 못했습니다. 원기관 자료 부재가 아닙니다."}
        response.update(detail_items=items, detail_items_status=status)
    candidates = [*ranked.results, *([ranked.guidance_candidate] if ranked.guidance_candidate else [])]
    region_words = _region_words(query, candidates)
    response["scope_check"] = _scope_check(query, candidates, region_words, request.time_range)
    if inventory := _region_inventory(request, query, region_words, ranked):
        response["region_inventory"] = inventory
    if config.PUBLIC_VIEW:
        return public_view.search(response, catalog_listing.redistributable_ids(), _license_of)
    return response


def _license_of(service_id: str) -> dict:
    """바깥 응답 카드에 싣는 허락 판단. 상세를 못 읽으면 모르는 것으로 본다."""
    try:
        return (detail_provider.get_detail(service_id) or {}).get("license") or dict(public_view.UNKNOWN_LICENSE)
    except DetailUnavailableError:
        return dict(public_view.UNKNOWN_LICENSE)


def _region_words(query, candidates):
    try:
        return QueryRelevance(query, candidates).region_words
    except Exception:
        return None


def _scope_check(query, candidates, region_words, period=None):
    """돌려준 후보의 지역·기간 범위 사실. 계산이 실패해도 검색 결과는 그대로 돌려준다."""
    try:
        return scope_check(query, candidates, region_words=region_words, period=period)
    except Exception:
        return {"version": 1, "state": "unavailable", "universe": "retrieved_candidates", "inventory_complete": False}


def _inventory_relevance(query, api_ids):
    """목록 문서마다 주제 낱말 관련도. 검색의 BM25와 같은 낱말(동의어 확장·지역 낱말 제외)을 쓰며 새 후보를 찾지 않는다."""
    return lexical_retriever.relevance(topic_query(expand_synonyms(query, guidance=False)), api_ids)


def _region_inventory(request, query, region_words, ranked):
    """질의 지역의 닫힌 문서 목록. 지역이 모호하거나 지도가 없으면 내지 않고, 계산이 실패하면 완전하지 않다고만 알린다.

    순서만 질의 관련도로 정한다. 같은 검색이 이미 뽑은 의미·낱말 후보(top_k와 무관한 채널 후보)는 낱말이 안 걸려도 high다.
    """
    try:
        strong = {to_canonical(str(row.get("api_id", "")), str(row.get("source", "")))
                  for row in [*ranked.vector_candidates, *ranked.lexical_candidates]}
        return region_inventory(query, region_words, config.STORAGE_META_PATH, offset=request.region_inventory_offset,
                                limit=request.region_inventory_limit, sources=[request.doc_type] if request.doc_type else None,
                                relevance=_inventory_relevance, strong=strong)
    except Exception:
        return {"version": 1, "map": {"generation": None, "complete": False, "reasons": ["unavailable"]}}


@app.post("/build")
def trigger_build(request: BuildRequest | None = None):
    device = (request.device if request else "cpu")
    # 빌드 스레드를 띄우기 전에 디바이스 가용성을 확인해 즉시 오류를 반환한다.
    # 자리를 잡기 전에 확인해야 실패했을 때 running으로 붙잡아 두지 않는다.
    try:
        resolved = resolve_device(device)
    except (RuntimeError, ValueError) as exc:
        return {"ok": False, "message": str(exc)}

    # 검사와 예약을 한 번에 한다. 나눠 두면 두 요청이 모두 idle을 보고 각자
    # 스레드를 띄워 같은 FAISS·메타데이터 파일을 덮어쓴다.
    if not build_status.try_start():
        return {"ok": False, "message": "이미 빌드 중입니다."}

    def _on_complete():
        retriever.reload()
        lexical_retriever.reload()
        detail_provider.reload()
        catalog_listing.reload()

    thread = threading.Thread(
        target=run_build,
        kwargs={"on_complete": _on_complete, "device": device},
        daemon=True,
    )
    try:
        thread.start()
    except RuntimeError as exc:
        # 스레드를 못 띄우면 잡아 둔 자리를 놓아준다.
        build_status.update(state="error", message=f"빌드를 시작하지 못했습니다: {exc}")
        return {"ok": False, "message": str(exc)}
    label = "GPU" if resolved == "cuda" else "CPU"
    return {"ok": True, "message": f"{label} 빌드를 시작했습니다.", "device": resolved}


@app.get("/build/status")
def get_build_status():
    return build_status.to_dict()


@app.get("/services/{service_id:path}")
def service_detail(service_id: str):
    try:
        canonical_id = normalize_service_id(service_id, detail_provider.source_for)
    except ServiceIdError as exc:
        status = 404 if exc.error_code == "NOT_FOUND" else 400
        return _error_response(status, exc.error_code, exc.message)

    try:
        detail = detail_provider.get_detail(canonical_id)
    except DetailUnavailableError as exc:
        return _error_response(503, "SERVICE_UNAVAILABLE", exc.message)

    if detail is None:
        return _error_response(404, "NOT_FOUND", "service_id not found")
    return public_view.detail(detail) if config.PUBLIC_VIEW else detail


@app.get("/relations")
def relations(ids: str = ""):
    """요청된 service_id들 사이의 derived 관계를 즉석 계산해 반환한다.

    같은 추출기를 relations.jsonl 프리컴퓨트(backend.relations.builder)와 공유하므로
    엣지 스키마는 항상 동일하다.
    """
    raw_ids = [part.strip() for part in ids.split(",") if part.strip()]
    if not 2 <= len(raw_ids) <= 20:
        return _error_response(400, "INVALID_IDS", "ids는 쉼표로 구분한 2~20개의 service_id여야 합니다")

    canonical_ids: list[str] = []
    signatures, missing = [], []
    for raw in raw_ids:
        try:
            cid = normalize_service_id(raw, detail_provider.source_for)
        except ServiceIdError as exc:
            if exc.error_code != "NOT_FOUND":
                return _error_response(400, exc.error_code, exc.message)
            # 어느 유형에도 없는 번호는 정식 ID로 만들 수 없으므로 입력 그대로 알린다.
            missing.append(raw)
            continue
        if cid not in canonical_ids:
            canonical_ids.append(cid)

    for cid in canonical_ids:
        try:
            detail = detail_provider.get_detail(cid)
        except DetailUnavailableError as exc:
            return _error_response(503, "SERVICE_UNAVAILABLE", exc.message)
        if detail is None:
            missing.append(cid)
        else:
            signatures.append(signature_from_detail(detail))

    found = {"ids": canonical_ids, "missing": missing, "relations": derive_relations(signatures)}
    return public_view.relations(found, catalog_listing.redistributable_ids()) if config.PUBLIC_VIEW else found


@app.get("/catalog")
def catalog():
    return StreamingResponse(
        content=catalog_listing.response_content(detail_provider.data_ready(), public_view.catalog_row if config.PUBLIC_VIEW else None),
        media_type="application/json",
    )
