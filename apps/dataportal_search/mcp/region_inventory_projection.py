"""Search `region_inventory`(질의 지역의 닫힌 문서 목록)를 모델 문맥 예산 안으로 줄이는 투영.

항목은 service_id·이름·근거 종류만 싣고, 예산을 넘으면 항목을 줄이고 `next_offset`으로 이어 받게 한다.
이 투영은 목록을 다시 해석하지 않는다. 「없음」을 판정하지도 않는다(대상 일치는 모델이 목록 전체를 보고 판단한다).
"""

from __future__ import annotations

import json
from typing import Any

# Search에 요청하는 한 쪽의 크기. 예산이 먼저 차면 그보다 적게 싣고 next_offset이 그 자리를 가리킨다.
REGION_INVENTORY_PAGE = 60
REGION_INVENTORY_BYTES = 8 * 1024
NAME_LIMIT = 40
COUNT_KEYS = ("confirmed", "jurisdiction", "parent_region", "nation", "other_regions", "unknown_scope")
BANDS = ("high", "low", "none")
NOTE = ("confirmed는 문서가 선언·관측으로 그 지역을 가리키는 것, jurisdiction은 제공기관만 그 지역인 것(덮음 증명 아님)이다. "
        "order가 relevance면 목록은 질의 관련도 순이고 band는 질의 낱말이 문서의 제목·설명 등에 걸린 정도다(high 많이, low 조금, none 전혀 아님). "
        "bands는 목록 전체의 구간별 건수다. 대상이 같은지는 모델이 판단한다. unknown_scope는 이 목록으로 배제할 수 없는 문서 수다. "
        "시도 단위는 children(시군구별 건수, 한 문서가 여러 곳에 셀 수 있음)만 주며 문서는 offset을 명시해야 받는다.")


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _card(row: dict[str, Any]) -> dict[str, Any]:
    name = " ".join(str(row.get("name") or "").split())
    card = {"service_id": str(row.get("service_id") or ""), "name": name if len(name) <= NAME_LIMIT else name[:NAME_LIMIT] + "…",
            "basis": "+".join(str(kind) for kind in row.get("basis") or [] if isinstance(kind, str))}
    if row.get("relevance_band") in BANDS:
        card["band"] = row["relevance_band"]
    return card


def project_region_inventory(payload: Any, budget: int = REGION_INVENTORY_BYTES) -> dict[str, Any] | None:
    """Search 응답의 region_inventory를 좁혀 읽어 예산 안으로. 형식이 맞지 않으면 None이다."""
    if not isinstance(payload, dict) or payload.get("version") != 1 or not isinstance(payload.get("region"), dict):
        return None
    region = {key: str(payload["region"].get(key) or "") for key in ("code", "name", "unit", "former_name") if payload["region"].get(key)}
    state = payload.get("map") if isinstance(payload.get("map"), dict) else {}
    if state.get("complete") is not True:
        # 지도가 현재 색인과 맞지 않으면 목록·수를 믿을 수 없다. 완전하지 않다는 사실만 낸다.
        return {"region": region, "complete": False,
                "reasons": [str(reason) for reason in state.get("reasons") or [] if isinstance(reason, str)][:4]}
    counts = payload.get("counts") if isinstance(payload.get("counts"), dict) else {}
    documents = payload.get("documents") if isinstance(payload.get("documents"), dict) else {}
    parent = payload.get("parent") if isinstance(payload.get("parent"), dict) else None
    children = [{"name": str(child.get("name") or ""), "confirmed": _count(child.get("confirmed")), "jurisdiction": _count(child.get("jurisdiction"))}
                for child in payload.get("children") or [] if isinstance(child, dict)]
    flat = [(kind, row) for kind in ("confirmed", "jurisdiction") for row in documents.get(kind) or [] if isinstance(row, dict)]
    # Search는 종류별로 나눠 주지만 쪽 순서는 종류를 섞은 한 줄(position)이다. 예산으로 자를 때도 그 줄의 앞쪽부터 싣는다.
    flat.sort(key=lambda item: _count(item[1].get("position")) if _count(item[1].get("position")) is not None else len(flat))
    offset = _count(payload.get("offset")) or 0
    bands = payload.get("bands") if isinstance(payload.get("bands"), dict) else {}
    relevant = payload.get("order") == "relevance" and all(_count(bands.get(band)) is not None for band in BANDS)
    result: dict[str, Any] = {
        "region": region, "complete": True,
        **({"doc_types": [str(kind) for kind in payload["doc_types"]]} if isinstance(payload.get("doc_types"), list) else {}),
        "counts": {key: counts[key] for key in COUNT_KEYS if _count(counts.get(key)) is not None},
        **({"parent": {"code": str(parent.get("code") or ""), "name": str(parent.get("name") or ""), "count": parent.get("count")}}
           if parent else {}),
        **({"children": children, "sido_level_only": _count(payload.get("sido_level_only"))} if children else {}),
        **({"order": "relevance", "bands": {band: bands[band] for band in BANDS}} if relevant else {}),
        "documents": {"confirmed": [], "jurisdiction": []}, "documents_listed": payload.get("documents_listed") is not False,
        "offset": offset, "note": NOTE,
        "shown": 0, "truncated": False, "next_offset": None}
    # 뒤에 채우는 shown·next_offset의 자릿수만큼 여유를 둔다.
    used = len(json.dumps(result, ensure_ascii=False).encode("utf-8")) + 16
    shown = 0
    for kind, row in flat:
        card = _card(row)
        used += len(json.dumps(card, ensure_ascii=False).encode("utf-8")) + 2   # 쉼표·공백
        if shown and used > budget:
            break
        result["documents"][kind].append(card)
        shown += 1
    more = shown < len(flat) or _count(payload.get("next_offset")) is not None
    result.update(shown=shown, truncated=more, next_offset=offset + shown if more else None)
    return result
