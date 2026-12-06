"""API 문서 간 관계(엣지) 도출 — 순수 함수 모듈.

detail_service 상세조회 계약(request_fields/response_fields/provider_agency_name/category)을
입력으로 받아 derived 관계만 계산한다. LLM 제안(llm-suggested)은 여기서 만들지 않는다.

인자 이름이 같다는 것만으로는 관계가 아니다. 상세의 ``semantic``이 키·쪽수·형식이라고 판단한
인자는 근거에서 뺀다. 지역 코드는 이름이 달라도 코드 체계가 맞으면 잇는다(예: 응답 법정동코드
10자리 → 요청 LAWD_CD 5자리, 앞 5자리를 쓴다).
"""
from collections import defaultdict
from datetime import date
from itertools import combinations
from typing import Any
from urllib.parse import urlsplit

# 거의 모든 공공 API에 공통이라 관계의 근거가 될 수 없는 이름 (소문자 비교)
COMMON_REQUEST_PARAMS = {
    "servicekey", "numofrows", "pageno", "resulttype", "type", "_type",
    "returntype", "pagesize", "startindex", "endindex",
}
COMMON_RESPONSE_FIELDS = {"resultcode", "resultmsg", "totalcount", "numofrows", "pageno"}

ALL_TYPES = {"same-agency", "same-domain", "param-overlap", "io-chain"}
# 근거가 될 수 없는 인자 종류(semantics.py의 kind).
_NOT_EVIDENCE = {"key", "paging", "format"}
# 응답 지역 코드 체계 → 그 값을 받을 수 있는 요청 코드 체계와 변환.
_REGION_FEEDS = {
    ("bjd10", "bjd10"): "", ("bjd10", "sigungu5"): "앞 5자리", ("sigungu5", "sigungu5"): "",
}
_SYSTEM_LABELS = {"bjd10": "법정동 코드 10자리", "sigungu5": "시군구 코드 5자리"}


def signature_from_detail(detail: dict[str, Any]) -> dict[str, Any]:
    """상세조회 payload에서 관계 계산에 필요한 서명만 뽑는다."""

    def _named(fields: Any, common: set[str]) -> dict[str, str]:
        named: dict[str, str] = {}
        for field in fields or []:
            name = str(field.get("name", "")) if isinstance(field, dict) else ""
            semantic = field.get("semantic") if isinstance(field, dict) else None
            if isinstance(semantic, dict) and semantic.get("kind") in _NOT_EVIDENCE | {"period"}:
                continue
            if name and name.lower() not in common:
                named[name.lower()] = name
        return named

    def _identifiers(fields: Any) -> dict[str, str]:
        """식별자로 판단된 출력값(관리번호·ID·코드). 전량 배치의 io-chain은 이것만 잇는다."""
        return {
            str(f.get("name")).lower(): str(f.get("name"))
            for f in fields or []
            if isinstance(f, dict) and f.get("name") and isinstance(f.get("semantic"), dict)
            and f["semantic"].get("kind") == "identifier"
        }

    def _chain_params(fields: Any) -> dict[str, str]:
        """다른 문서의 출력으로 채워야 하는 인자: 필수이고 기간·지역·키·쪽수·형식이 아닌 것."""
        named: dict[str, str] = {}
        for field in fields or []:
            if not isinstance(field, dict) or field.get("required") is not True:
                continue
            semantic = field.get("semantic")
            if isinstance(semantic, dict) and semantic.get("kind") in (_NOT_EVIDENCE | {"period", "region"}):
                continue
            name = str(field.get("name", ""))
            if name and name.lower() not in COMMON_REQUEST_PARAMS:
                named[name.lower()] = name
        return named

    def _region_codes(fields: Any) -> dict[str, str]:
        """지역 코드 체계 -> 그 체계를 쓰는 첫 필드 이름."""
        codes: dict[str, str] = {}
        for field in fields or []:
            semantic = field.get("semantic") if isinstance(field, dict) else None
            if isinstance(semantic, dict) and semantic.get("kind") == "region" and semantic.get("code_system") in _SYSTEM_LABELS:
                codes.setdefault(semantic["code_system"], str(field.get("name", "")))
        return codes

    endpoints = [e for e in detail.get("endpoints") or [] if isinstance(e, dict)]
    return {
        "service_id": str(detail.get("service_id", "")),
        "host": next((urlsplit(str(e.get("url") or "")).hostname or "" for e in endpoints if e.get("url")), "").lower(),
        "provider": str(detail.get("provider_agency_name", "")).strip(),
        "category": str(detail.get("category", "")).strip(),
        "request_params": _named(detail.get("request_fields"), COMMON_REQUEST_PARAMS),
        "response_fields": _named(detail.get("response_fields"), COMMON_RESPONSE_FIELDS),
        "chain_params": _chain_params(detail.get("request_fields")),
        "id_outputs": _identifiers(detail.get("response_fields")),
        "region_in": _region_codes(detail.get("request_fields")),
        "region_out": _region_codes(detail.get("response_fields")),
    }


def _edge(rtype: str, source: str, target: str, evidence: list[str],
          confidence: float, generated_at: str) -> dict[str, Any]:
    return {
        "id": f"rel:{rtype}:{source}:{target}",
        "source": source,
        "target": target,
        "type": rtype,
        "evidence": evidence,
        "confidence": confidence,
        "status": "derived",
        "generatedAt": generated_at,
    }


def _pair_edges(a: dict, b: dict, generated_at: str,
                min_shared_params: int, types: set[str], batch: bool = False) -> list[dict[str, Any]]:
    edges: list[dict[str, Any]] = []
    # 무방향 관계는 service_id 사전순으로 source를 고정해 결정적으로 만든다
    lo, hi = sorted((a, b), key=lambda sig: sig["service_id"])

    if "same-agency" in types and a["provider"] and a["provider"] == b["provider"]:
        edges.append(_edge("same-agency", lo["service_id"], hi["service_id"],
                           [f"제공기관: {a['provider']}"], 1.0, generated_at))

    if "same-domain" in types and a["category"] and a["category"] == b["category"]:
        edges.append(_edge("same-domain", lo["service_id"], hi["service_id"],
                           [f"분류체계: {a['category']}"], 1.0, generated_at))

    if "param-overlap" in types:
        shared = sorted(set(lo["request_params"]) & set(hi["request_params"]))
        if len(shared) >= min_shared_params:
            names = [lo["request_params"][key] for key in shared]
            edges.append(_edge("param-overlap", lo["service_id"], hi["service_id"],
                               [f"공유 요청 파라미터: {', '.join(names)}"],
                               round(min(0.9, 0.3 + 0.2 * len(names)), 2), generated_at))

    if "io-chain" in types:
        # 방향성: source의 응답 필드 → target의 요청 파라미터
        for src, tgt in ((a, b), (b, a)):
            wanted = tgt.get("chain_params", {}) if batch else tgt["request_params"]
            offered = src.get("id_outputs", {}) if batch else src["response_fields"]
            links = sorted(set(offered) & set(wanted))
            evidence = [
                f"응답 {src['response_fields'][key]} → 요청 {wanted[key]}"
                for key in links
            ]
            for (out_system, in_system), transform in (() if batch else _REGION_FEEDS.items()):
                out_name = src.get("region_out", {}).get(out_system)
                in_name = tgt.get("region_in", {}).get(in_system)
                if out_name and in_name and out_name.lower() not in links:
                    evidence.append(
                        f"응답 {out_name}({_SYSTEM_LABELS[out_system]}) → 요청 {in_name}({_SYSTEM_LABELS[in_system]}"
                        + (f", {transform}" if transform else "") + ")"
                    )
                    links.append(out_name.lower())
            if links:
                edges.append(_edge("io-chain", src["service_id"], tgt["service_id"],
                                   evidence,
                                   round(min(0.9, 0.4 + 0.2 * len(links)), 2), generated_at))
    return edges


def derive_relations(signatures: list[dict[str, Any]], *,
                     generated_at: str | None = None,
                     min_shared_params: int = 1,
                     types: set[str] | None = None,
                     batch: bool = False) -> list[dict[str, Any]]:
    """``batch``(전량 프리컴퓨트)면 io-chain을 좁힌다. 대상의 필수 인자 중 기간·지역이 아닌 것(다른 문서의
    출력으로만 채울 수 있는 값)만 잇고, 지역 코드 체계 연결은 만들지 않는다. 지역 코드를 내는 문서와 받는
    문서는 수백 건씩이라 전량에서는 수십만 쌍이 되고, 지역 코드는 지역표(lookup_region)로도 얻는다.
    몇 개 문서 사이를 묻는 GET /relations는 이름이 같은 인자와 지역 코드 체계까지 모두 잇는다."""
    stamp = generated_at or date.today().isoformat()
    active = ALL_TYPES if types is None else (set(types) & ALL_TYPES)
    if not active or len(signatures) < 2:
        return []

    candidate_pairs: set[tuple[int, int]] = set()

    def _add_group_pairs(groups: dict[str, list[int]]) -> None:
        for indices in groups.values():
            candidate_pairs.update(combinations(indices, 2))

    if "same-agency" in active:
        agencies: dict[str, list[int]] = defaultdict(list)
        for index, signature in enumerate(signatures):
            if signature["provider"]:
                agencies[signature["provider"]].append(index)
        _add_group_pairs(agencies)

    if "same-domain" in active:
        domains: dict[str, list[int]] = defaultdict(list)
        for index, signature in enumerate(signatures):
            if signature["category"]:
                domains[signature["category"]].append(index)
        _add_group_pairs(domains)

    request_indices: dict[str, list[int]] = defaultdict(list)
    if "param-overlap" in active or "io-chain" in active:
        for index, signature in enumerate(signatures):
            for name in signature["request_params"]:
                request_indices[name].append(index)

    if "param-overlap" in active:
        if min_shared_params <= 0:
            candidate_pairs.update(combinations(range(len(signatures)), 2))
        elif min_shared_params == 1:
            _add_group_pairs(request_indices)
        else:
            shared_counts: dict[tuple[int, int], int] = defaultdict(int)
            for indices in request_indices.values():
                for pair in combinations(indices, 2):
                    shared_counts[pair] += 1
            candidate_pairs.update(
                pair for pair, count in shared_counts.items()
                if count >= min_shared_params
            )

    if "io-chain" in active:
        response_indices: dict[str, list[int]] = defaultdict(list)
        for index, signature in enumerate(signatures):
            for name in (signature.get("id_outputs", {}) if batch else signature["response_fields"]):
                response_indices[name].append(index)
        chain_indices: dict[str, list[int]] = defaultdict(list)
        for index, signature in enumerate(signatures):
            for name in (signature.get("chain_params", {}) if batch else signature["request_params"]):
                chain_indices[name].append(index)
        for name, sources in response_indices.items():
            for source in sources:
                for target in chain_indices.get(name, ()):
                    if source != target:
                        candidate_pairs.add(
                            (source, target) if source < target else (target, source)
                        )
        region_out: dict[str, list[int]] = defaultdict(list)
        region_in: dict[str, list[int]] = defaultdict(list)
        for index, signature in enumerate(() if batch else signatures):
            for system in signature.get("region_out", {}):
                region_out[system].append(index)
            for system in signature.get("region_in", {}):
                region_in[system].append(index)
        for out_system, in_system in _REGION_FEEDS:
            for source in region_out.get(out_system, ()):
                for target in region_in.get(in_system, ()):
                    if source != target:
                        candidate_pairs.add(
                            (source, target) if source < target else (target, source)
                        )

    edges: list[dict[str, Any]] = []
    # Input-index order matches itertools.combinations, preserving JSONL order.
    for first, second in sorted(candidate_pairs):
        a, b = signatures[first], signatures[second]
        if a["service_id"] and b["service_id"] and a["service_id"] != b["service_id"]:
            edges.extend(_pair_edges(a, b, stamp, min_shared_params, active, batch))
    return edges
