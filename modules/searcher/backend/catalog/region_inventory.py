"""질의 지역의 닫힌 문서 목록 `region_inventory`: 「이 지역의 자료는 이 N건이 전부」를 소비자가 직접 보게 한다.

서버는 「없음」을 판정하지 않는다. 문서가 그 지역의 어떤 대상을 재는지는 구조로 증명되지 않으므로, 범위 지도(`coverage_map.lookup`)가
말할 수 있는 것(확인·소관 목록, 상위 지역·전국·범위 미상 수)을 검색 순위와 무관한 닫힌 집합 그대로 내고 대상 일치는 소비자가 판단한다.
- confirmed는 선언·관측이 그 지역(또는 하위 지역)인 문서, jurisdiction은 제공기관만 그 지역으로 풀리는 문서다(상한이지 덮음 증명이 아니다).
- 목록은 질의 관련도 순으로 정렬해 쪽으로 나눈다(offset·limit). 집합·수·완전성은 정렬과 무관하고 순서만 다르다. 관련도는 주제 낱말이
  문서의 색인 필드에 걸리는 정도(coverage, IDF 비중)로 구간(high·low·none)을 가르고 구간 안은 BM25 점수, 동점은 service_id다.
  high의 눈금은 같은 질의로 수집 자료 전체를 검색한 상위 문서의 coverage 중앙값이다(`_ranked`).
  같은 질의·같은 색인 세대에서는 어느 쪽을 몇 번 받아도 같다. 질의에 비교할 주제 낱말이 없으면 service_id 순이다(`order`).
- 시도 단위는 수천 건이 되므로 문서 목록 대신 수와 하위 시군구별 건수(`children`)만 낸다. 문서 목록은 offset을 명시해 요청할 때만 준다.
- 지도가 현재 색인과 맞지 않으면(`map.complete=false`) 목록·수를 내지 않는다. 지도가 없으면 아무것도 내지 않는다.
"""
from ..core.metadata_store import MetadataStore
from ..core.service_id import to_canonical
from .coverage_map import UNITS, lookup
from .coverage_regions import inventory_region, region_ancestors

PAGE_LIMIT = 200
MAX_LIMIT = 1000
KINDS = ("confirmed", "jurisdiction")
BANDS = ("high", "low", "none")


def _items(rows, kind):
    items = []
    for row in rows:
        service_id = to_canonical(row["api_id"], row["source"])
        item = {"service_id": service_id, "doc_type": row["source"], "api_id": row["api_id"],
                "relation": row["relation"], "basis": list(row.get("via") or [kind]), "children": row.get("children") or []}
        if row.get("period"):
            item["period"] = row["period"]
        items.append(item)
    return sorted(items, key=lambda item: item["service_id"])


def _ranked(query, flat, relevance, strong):
    """(kind, item) 열을 질의 관련도 순으로. 관련도를 계산할 수 없으면(주제 낱말 없음·계산 실패) None이다.

    relevance(query, api_ids)는 {reference, documents: {api_id: {score, coverage}}} 또는 None이다. coverage는 질의 주제 낱말의 몫,
    reference는 같은 질의로 수집 자료 전체를 검색한 상위 문서의 coverage 중앙값이다.
    구간은 낱말이 하나도 안 걸리면 none, 걸리고 reference 이상이면(전체 검색 상위 문서만큼 주제를 덮으면) high, 그 사이는 low다.
    strong은 같은 질의의 검색이 이미 후보로 뽑은 문서(service_id)로, 낱말이 안 걸려도(의미 일치) high다.
    구간 → 검색 후보 → BM25 점수 → service_id 순이라 같은 입력이면 순서가 같다.
    """
    try:
        found = relevance(query, [item["api_id"] for _, item in flat])
    except Exception:
        return None
    if not found:
        return None
    reference, scored = found.get("reference") or 0.0, found.get("documents") or {}
    ordered = []
    for kind, item in flat:
        row, hit = scored.get(item["api_id"]) or {}, item["service_id"] in strong
        coverage = row.get("coverage") or 0.0
        band = "high" if hit or (reference > 0 and coverage >= reference) else "low" if coverage > 0 else "none"
        ordered.append(((BANDS.index(band), not hit, -(row.get("score") or 0.0), item["service_id"]), kind, {**item, "relevance_band": band}))
    ordered.sort(key=lambda entry: entry[0])
    return [(kind, item) for _, kind, item in ordered]


def _titles(path, api_ids):
    found, store = {}, MetadataStore(path)
    try:
        for start in range(0, len(api_ids), 500):
            batch = api_ids[start:start + 500]
            marks = ",".join("?" for _ in batch)
            found.update(store.rows(f"SELECT api_id,json_extract(payload,'$.title') FROM documents WHERE api_id IN ({marks})", batch))
    finally:
        store.close()
    return found


def _parent(row):
    parents = region_ancestors(row)
    return max(parents, key=lambda parent: len(parent["full_name"])) if parents else None


def _region(found):
    """응답의 지역. 개편 전 이름이면 계보로 이은 현행 이름을 name으로, 옛 이름을 former_name으로 낸다."""
    region = found["region"]
    shown = {"code": region["code"], "name": region["name"], "unit": region["unit"]}
    if region["former"] and len(region["unit_names"]) == 1:
        shown.update(code=region["units"][0], name=region["unit_names"][0], former_name=region["name"])
    elif region["former"]:
        shown.update(former_name=region["name"], current_names=region["unit_names"][:30])
    return shown


def _breakdown(found, lists):
    """시도 단위의 하위 시군구별 건수. 한 문서가 여러 시군구를 가리키면 각각에 세므로 합이 전체와 다를 수 있다."""
    names = {child["code"]: child["name"] for child in found["children"]}
    counts = {code: {"confirmed": 0, "jurisdiction": 0} for code in names}
    only = 0
    for kind in KINDS:
        for item in lists[kind]:
            only += not item["children"]
            for code in item["children"]:
                counts[code][kind] += 1
    prefix = found["region"]["name"] + " "
    return {"children": [{"code": code, "name": name[len(prefix):] if name.startswith(prefix) else name, **counts[code]}
                         for code, name in names.items()], "sido_level_only": only}


def region_inventory(query, region_words, metadata_path, *, offset=None, limit=PAGE_LIMIT, sources=None,
                     relevance=None, strong=frozenset()):
    """질의 지역이 시도·시군구 하나로 정해질 때의 닫힌 목록 한 쪽. 지역이 모호하거나 지도가 없으면 None.

    offset을 비우면 시군구는 첫 쪽, 시도는 문서 목록 없이 수와 하위 시군구별 건수만 준다(next_offset=0으로 목록을 받는다).
    sources는 문서 유형 거름(목록·수 모두 그 유형 안의 닫힌 집합)이다.
    relevance(query, api_ids)는 문서별 {score, coverage}를 주는 함수(없으면 service_id 순)이고 strong은 검색이 이미 뽑은 후보의 service_id 집합이다.
    """
    row = inventory_region(region_words)
    if not row or row["level"] not in UNITS:
        return None
    found = lookup(metadata_path, row["code"], row["level"], sources=sources, cache=True)
    if found["region"] is None:
        return None
    region = _region(found)
    state = found["map"]
    if not state["complete"]:
        return {"version": 1, "region": region, "map": {"generation": state["generation"], "complete": False,
                                                          "reasons": state["reasons"]}}
    lists = {"confirmed": _items(found["confirmed"], "confirmed"),
             "jurisdiction": _items(found["jurisdiction"], "jurisdiction")}
    total = sum(len(lists[kind]) for kind in KINDS)
    summary_only = offset is None and row["level"] == "sido"
    offset = offset or 0
    flat = [(kind, item) for kind in KINDS for item in lists[kind]]
    # 시도 요약은 문서를 내지 않으므로 관련도를 계산하지 않는다.
    ranked = None if summary_only or relevance is None else _ranked(query, flat, relevance, strong)
    by_relevance = ranked is not None
    flat = ranked if by_relevance else flat
    window = [] if summary_only else [(kind, {**item, "position": offset + index})
                                      for index, (kind, item) in enumerate(flat[offset:offset + limit])]
    titles = _titles(metadata_path, [item["api_id"] for _, item in window])
    page = {kind: [] for kind in KINDS}
    for kind, item in window:
        shown = {key: value for key, value in item.items() if key not in ("api_id", "children")}
        page[kind].append({**shown, "name": titles.get(item["api_id"]) or ""})
    ended = offset + len(window)
    ancestor = found["ancestor"]
    parent = _parent(row)
    parent_count = ancestor["declared_or_observed"] + ancestor["jurisdiction"]
    return {"version": 1, "region": region, "map": {"generation": state["generation"], "complete": True},
            **({"doc_types": sorted(sources)} if sources else {}),
            "counts": {"confirmed": len(lists["confirmed"]), "jurisdiction": len(lists["jurisdiction"]),
                       "parent_region": parent_count, "nation": ancestor["nation"],
                       "other_regions": found["other_regions"], "unknown_scope": found["unknown"]},
            **({"order": "relevance" if by_relevance else "service_id"} if not summary_only else {}),
            **({"bands": {band: sum(item["relevance_band"] == band for _, item in ranked) for band in BANDS}} if by_relevance else {}),
            **(_breakdown(found, lists) if found["children"] else {}),
            "documents": page, "documents_listed": not summary_only,
            "parent": {"code": parent["code"], "name": parent["full_name"], "count": parent_count} if parent else None,
            "offset": offset, "truncated": ended < total, "next_offset": ended if ended < total else None}
