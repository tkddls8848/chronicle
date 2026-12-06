"""apidata 전체의 derived 관계를 프리컴퓨트해 storage/relations.jsonl로 저장한다.

파일에는 param-overlap과 io-chain만 기록한다(스펙 4장). 전량을 보므로 포털·호스트 공통 틀 이름을
근거에서 뺀다(strip_boilerplate). same-agency/same-domain은
쌍 수가 폭증하고 메타데이터에서 자명하므로 GET /relations가 요청 ID들 사이에서
즉석 계산한다. 전량(3,500여 건) 기준 수 분이 걸릴 수 있는 배치 작업이다.

실행: python -m backend.relations.builder
"""
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from ..catalog.detail_service import _build_flat_detail
from ..catalog.listing import latest_apidata_files
from ..catalog.source_inventory import source_of
from ..core import config
from ..core.service_id import to_canonical
from .extractor import derive_relations, signature_from_detail

PRECOMPUTED_TYPES = {"param-overlap", "io-chain"}
MIN_SHARED_PARAMS = 2  # 전량 배치에서는 우연한 1개 공유를 잡음으로 본다
# 전체 문서의 이 비율보다 많이 나오는 이름은 관계의 근거가 될 수 없다(포털 공통 틀).
GLOBAL_BOILERPLATE_RATIO = 0.01
GLOBAL_BOILERPLATE_MIN = 20
# 한 호스트 문서의 이 비율 이상에 나오는 이름은 그 호스트의 틀이다(예: 경기도 KEY·pIndex·pSize·SIGUN_CD).
HOST_BOILERPLATE_RATIO = 0.5
HOST_MIN_DOCUMENTS = 10


def strip_boilerplate(signatures: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """전량 배치에서만 알 수 있는 틀 이름을 서명에서 지운다. 지역 코드 연결은 그대로 둔다."""
    total = len(signatures)
    overall: Counter = Counter()
    per_host: dict[str, Counter] = defaultdict(Counter)
    host_size: Counter = Counter()
    for sig in signatures:
        names = set(sig["request_params"]) | set(sig["response_fields"])
        overall.update(names)
        host_size[sig.get("host", "")] += 1
        per_host[sig.get("host", "")].update(names)
    limit = max(total * GLOBAL_BOILERPLATE_RATIO, GLOBAL_BOILERPLATE_MIN)
    global_common = {name for name, count in overall.items() if count > limit}
    stripped = []
    for sig in signatures:
        host = sig.get("host", "")
        host_common = (
            {name for name, count in per_host[host].items() if count >= host_size[host] * HOST_BOILERPLATE_RATIO}
            if host and host_size[host] >= HOST_MIN_DOCUMENTS else set()
        )
        drop = global_common | host_common
        stripped.append({
            **sig,
            "request_params": {k: v for k, v in sig["request_params"].items() if k not in drop},
            "response_fields": {k: v for k, v in sig["response_fields"].items() if k not in drop},
            "chain_params": {k: v for k, v in sig.get("chain_params", {}).items() if k not in drop},
            "id_outputs": {k: v for k, v in sig.get("id_outputs", {}).items() if k not in drop},
        })
    return stripped


def build_relations(output_path: Path | None = None) -> dict[str, Any]:
    output_path = output_path or (config.STORAGE_DIR / "relations.jsonl")
    signatures = []
    for api_id, path in sorted(latest_apidata_files().items()):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            detail = _build_flat_detail(to_canonical(api_id, source_of(path)), raw, path)
        except (OSError, json.JSONDecodeError, AttributeError, TypeError):
            continue
        signatures.append(signature_from_detail(detail))

    edges = derive_relations(
        strip_boilerplate(signatures), min_shared_params=MIN_SHARED_PARAMS, types=PRECOMPUTED_TYPES,
        batch=True,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as fh:
        for edge in edges:
            fh.write(json.dumps(edge, ensure_ascii=False) + "\n")
    return {"documents": len(signatures), "relations": len(edges), "output": output_path.name}


def main() -> None:
    summary = build_relations()
    print(f"[relations] 문서 {summary['documents']}건 → 관계 {summary['relations']}건 저장: {summary['output']}")


if __name__ == "__main__":
    main()
