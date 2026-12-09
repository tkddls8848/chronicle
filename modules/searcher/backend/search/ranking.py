"""검색 채널 후보의 수집 범위와 최종 랭킹 정책."""

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable

from ..core import config
from ..core.service_id import to_canonical
from .coverage import apply_coverage_prior
from .faiss_retriever import split_query_intents
from .fusion import reciprocal_rank_fusion
from .lexical_retriever import (
    expand_synonyms, has_statistics_words, is_guidance_query, is_guidance_document, is_rule_query,
    is_legal_guidance_document,
)
from .relevance import QueryRelevance, topic_query

Candidate = dict[str, Any]
CandidateSearch = Callable[[str, int], list[Candidate]]
# 어휘 검색을 벡터 검색(faiss·ONNX는 GIL을 풀고 돈다)과 겹쳐 돌린다. 벡터 검색은 진단을 ContextVar에 남기므로
# 호출한 스레드에 두고, 어휘 검색만 이 풀로 보낸다. 어휘 작업은 다른 작업을 다시 넣지 않아 풀이 차도 교착하지 않는다.
_LEXICAL_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="lexical")
DetailAvailability = Callable[[str], bool]


@dataclass(frozen=True)
class RankingResult:
    results: list[Candidate]
    vector_candidates: list[Candidate]
    lexical_candidates: list[Candidate]
    fusion: str
    unavailable_ids: list[str]
    guidance_candidate: Candidate | None = None


@dataclass(frozen=True)
class _Intent:
    ranked: list[Candidate]
    vector_candidates: list[Candidate]
    lexical_candidates: list[Candidate]
    fusion: str
    relevance: QueryRelevance


def rank_candidates(
    *,
    query: str,
    top_k: int,
    use_vector: bool,
    vector_search: CandidateSearch,
    lexical_search: CandidateSearch,
    detail_available: DetailAvailability,
    guidance_search: Callable[[int], list[Candidate]] | None = None,
) -> RankingResult:
    """후보를 과다 수집한 뒤 지역 충돌·RRF·커버리지·주제 가산·상세 필터를 적용한다.

    "문화유산과 관광객"처럼 접속 표현으로 나뉘는 질의는 절마다 따로 순위를 매겨 RRF로 번갈아 합치고
    한 기관 묶음이 앞자리를 다 차지하지 않게 한다. 원문 그대로면 한쪽 의도가 상위를 모두 채운다.
    """
    def rank(text: str) -> _Intent:
        # 동의어는 절마다 바꾼다. "날씨와"처럼 접속 조사가 붙은 말은 나눈 뒤에야 낱말이 된다.
        # 안내는 아래에서 보충한다. 주제 검색까지 FAQ 말로 바꾸면 다른 기관 FAQ가 상위를 채운다.
        return _rank_intent(expand_synonyms(text, guidance=False), top_k, use_vector, vector_search, lexical_search,
                            subject_query=text)

    whole = rank(query)
    ranked = whole.ranked
    parts = [part for part in split_query_intents(query)[1:] if QueryRelevance(part, []).topics]
    if len(parts) > 1:
        # 지역은 보통 첫 절에만 있다("경주 문화유산과 관광객 추이"). 다른 절에도 붙여 같은 지역을 찾는다.
        regions = whole.relevance.region_words
        intents = [rank(" ".join([*(w for w in regions if w not in part.lower().split()), part])) for part in parts]
        ranked = _merge_intents([intent.ranked for intent in intents], whole.relevance)

    available = []
    unavailable_ids = []
    for candidate in ranked:
        canonical_id = to_canonical(str(candidate.get("api_id", "")), str(candidate.get("source", "")))
        if detail_available(canonical_id):
            available.append(candidate)
        else:
            unavailable_ids.append(canonical_id)
    def eligible_guides():
        pool = max(top_k, config.CANDIDATE_POOL)
        guides = guidance_search(pool) if guidance_search else lexical_search("민원정책 질의응답", pool)
        return [c for c in [*guides, *available] if _is_guide(c) and whole.relevance.in_scope(c)
                and detail_available(to_canonical(str(c.get("api_id", "")), str(c.get("source", ""))))]

    guidance_candidate = None
    if is_rule_query(query) or is_guidance_query(query):
        # 일반적인 제목 때문에 밀린 주제 안내와 범용 법령 입구를 앞 세 자리에 보충한다.
        eligible = eligible_guides()
        relevance = QueryRelevance(query, [*eligible, *ranked])
        topical = max(eligible, key=lambda c: (relevance._topic_ratio(c), is_legal_guidance_document(c)), default=None)
        legal = max((c for c in eligible if is_legal_guidance_document(c)),
                    key=lambda c: int(c.get("endpoint_count") or 0), default=None)
        selected = {}
        for guide in (topical, legal):
            if guide is not None:
                selected.setdefault(str(guide.get("api_id", "")), guide)
        selected = dict(list(selected.items())[:top_k])
        window_positions = {str(c.get("api_id", "")): i for i, c in enumerate(available[:top_k])}
        moved_ids = set(selected) - window_positions.keys()
        # 이미 창에 있던 안내도 새 안내 때문에 창 밖으로 밀리면 함께 앞에 둔다.
        moved_ids.update(identity for identity in selected if identity in window_positions
                         and window_positions[identity] + len(moved_ids) >= top_k)
        missing = [dict(guide, match_channels=["guidance"]) for identity, guide in selected.items() if identity in moved_ids]
        available = [c for c in available if str(c.get("api_id", "")) not in moved_ids]
        at = min(3 - len(missing), top_k - len(missing), len(available))
        available[at:at] = missing
    elif not has_statistics_words(query) and not any(_is_guide(c) for c in available[:top_k]):
        guidance_candidate = next(iter(eligible_guides()), None)
    available = available[:top_k]

    return RankingResult(
        results=available,
        vector_candidates=whole.vector_candidates,
        lexical_candidates=whole.lexical_candidates,
        fusion=whole.fusion if available else "none",
        unavailable_ids=unavailable_ids,
        guidance_candidate=guidance_candidate,
    )


def _is_guide(candidate: Candidate) -> bool:
    return is_guidance_document(candidate)


def _rank_intent(
    query: str,
    top_k: int,
    use_vector: bool,
    vector_search: CandidateSearch,
    lexical_search: CandidateSearch,
    *, subject_query: str,
) -> _Intent:
    """채널마다 넉넉한 후보 풀에서 지역이 충돌하는 문서를 먼저 빼고 융합할 수만큼 자른다.

    충돌 문서가 앞자리를 채워 결과가 몇 건으로 줄어드는 일을 막는다. BM25에는 지역 단어를 뺀 주제만 넘긴다.
    """
    pool = max(top_k, config.CANDIDATE_POOL)
    # 융합 폭은 돌려줄 건수와 무관하다. top_k마다 폭이 달라지면 같은 질의의 1위가 바뀐다.
    candidate_k = max(top_k, config.MAX_TOP_K)
    if use_vector:
        lexical_future = _LEXICAL_POOL.submit(lexical_search, topic_query(query), pool)
        vector_pool = vector_search(query, pool)
        lexical_pool = lexical_future.result()
    else:
        vector_pool, lexical_pool = [], lexical_search(topic_query(query), pool)
    relevance = QueryRelevance(subject_query, vector_pool + lexical_pool)
    # 걸러 낸 뒤에도 채널의 원래 순위로 융합한다. 깊은 순위 문서가 빈자리를 채워 앞 순위처럼 점수를 받지 않게 한다.
    vector_ranks, vector_candidates = _in_scope(vector_pool, relevance, candidate_k)
    lexical_ranks, lexical_candidates = _in_scope(lexical_pool, relevance, candidate_k)

    if vector_candidates and lexical_candidates:
        ranked = reciprocal_rank_fusion(
            {"vector": vector_candidates, "lexical": lexical_candidates},
            top_k=candidate_k,
            weights={
                "vector": config.VECTOR_RRF_WEIGHT,
                "lexical": config.LEXICAL_RRF_WEIGHT,
            },
            ranks={"vector": vector_ranks, "lexical": lexical_ranks},
        )
        ranked = apply_coverage_prior(
            ranked,
            query,
            config.COVERAGE_PRIOR_BONUS,
        )
        fusion = "rrf"
    elif vector_candidates or lexical_candidates:
        channel = "vector" if vector_candidates else "lexical"
        ranked = [
            dict(candidate, match_channels=[channel])
            for candidate in (vector_candidates or lexical_candidates)
        ]
        fusion = channel
    else:
        ranked = []
        fusion = "none"

    ranked = _soften_uncallable(_demote_uncallable_twins(relevance.apply(ranked, fusion=fusion)))
    if is_guidance_query(subject_query):
        ranked = _prefer_guidance(ranked)
    return _Intent(ranked, vector_candidates, lexical_candidates, fusion, relevance)


def _prefer_guidance(candidates: list[Candidate]) -> list[Candidate]:
    """안내 후보가 있을 때만 통계가 앞 두 자리를 양보한다. 후보와 원 점수는 보존한다."""
    if not any(_is_guide(c) or re.search(r"민원사무|복지서비스", str(c.get("title", "")))
               for c in candidates):
        return candidates
    keyed = [(index + (2.5 if re.search(r"통계|발급\s*건수|수급자\s*수|지급현황", str(c.get("title", ""))) else 0), index)
             for index, c in enumerate(candidates)]
    return [candidates[index] for _, index in sorted(keyed)]


def _in_scope(
    pool: list[Candidate], relevance: QueryRelevance, limit: int,
) -> tuple[list[int], list[Candidate]]:
    kept = [(rank, candidate) for rank, candidate in enumerate(pool, start=1) if relevance.in_scope(candidate)][:limit]
    return [rank for rank, _ in kept], [candidate for _, candidate in kept]


def _merge_intents(lists: list[list[Candidate]], relevance: QueryRelevance) -> list[Candidate]:
    """절별 순위를 같은 가중의 RRF로 합친다. 두 절에 모두 나온 문서가 앞선다. 채널 근거는 절별 근거를 합친다."""
    channels: dict[str, list[str]] = {}
    for ranked in lists:
        for candidate in ranked:
            found = channels.setdefault(str(candidate.get("api_id", "")), [])
            found.extend(c for c in candidate.get("match_channels") or [] if c not in found)
    merged = reciprocal_rank_fusion({str(i): ranked for i, ranked in enumerate(lists)}, top_k=sum(map(len, lists)))
    merged = [
        dict(candidate, match_channels=channels[str(candidate.get("api_id", ""))])
        for candidate in merged if relevance.in_scope(candidate)
    ]
    return _cap_families(merged)


def _family(candidate: Candidate) -> str:
    title_prefix = str(candidate.get("title", "")).split("_", 1)[0]
    return "".join(str(candidate.get("provider") or title_prefix).split())


def _cap_families(candidates: list[Candidate]) -> list[Candidate]:
    """한 기관 문서는 앞자리에 FAMILY_CAP건까지만 두고 나머지는 뒤로 넘긴다(버리지 않는다)."""
    counts: dict[str, int] = {}
    head, spill = [], []
    for candidate in candidates:
        family = _family(candidate)
        counts[family] = counts.get(family, 0) + 1
        (head if counts[family] <= config.FAMILY_CAP else spill).append(candidate)
    return head + spill


def _twin_key(candidate: Candidate) -> str:
    # 포털이 게이트웨이로 옮긴 문서는 같은 제목 뒤에 _GW·(GW)를 붙인다.
    title = re.sub(r"[\s_]*\(?GW\)?\s*$", "", str(candidate.get("title", "")), flags=re.IGNORECASE)
    return "".join(title.split())


# 부를 연산이 없는 문서(명세 없는 LINK·외부 방식 미검증)는 근거로만 쓴다. 이만큼 아래로 자리를 양보해, 관련성이
# 비슷하면 값을 줄 수 있는 문서가 앞선다. 더 내리면 지역을 정확히 가리키는 문서가 지역 열 없는 전국 통계에 밀린다
# ("광주 북구 어린이집" → 광주광역시 어린이집 정보조회가 보건복지부 통계 셋 아래로).
_UNCALLABLE_SLACK = 2


def _soften_uncallable(candidates: list[Candidate]) -> list[Candidate]:
    keyed = [(index + (_UNCALLABLE_SLACK + 0.5 if "callable" in candidate and not candidate["callable"] else 0), index)
             for index, candidate in enumerate(candidates)]
    return [candidates[index] for _, index in sorted(keyed)]


def _demote_uncallable_twins(candidates: list[Candidate]) -> list[Candidate]:
    """부를 연산이 없는 문서는 같은 제목의 호출 가능한 문서 바로 뒤로 보낸다.

    색인 요약의 callable이 비어 있을 때만 호출 불가로 본다. 값이 없는 옛 메타데이터는 건드리지 않는다.
    """
    pending = {_twin_key(c) for c in candidates if c.get("callable")}
    result: list[Candidate] = []
    waiting: dict[str, list[Candidate]] = {}
    for candidate in candidates:
        key = _twin_key(candidate)
        if "callable" in candidate and not candidate["callable"] and key in pending:
            waiting.setdefault(key, []).append(candidate)
            continue
        result.append(candidate)
        if candidate.get("callable") and key in pending:
            pending.discard(key)
            result.extend(waiting.pop(key, []))
    return result
