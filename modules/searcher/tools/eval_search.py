"""검색 회귀 질의 세트(eval_queries.json)로 실행 중인 Search의 recall@k를 잰다.

실제 색인과 실제 api_storage를 쓰는 측정이다. 테스트가 아니므로 pytest가 모으지 않는다.
바꾸기 전후로 같은 명령을 돌려 숫자를 비교한다. 색인을 바꾸는 일은 하지 않는다(POST /search만 부른다).

    python tools/eval_search.py --url http://127.0.0.1:8010 [--k 3 10] [--json out.json]
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

QUERIES = Path(__file__).with_name("eval_queries.json")


def search(url: str, query: str, top_k: int) -> dict:
    request = urllib.request.Request(
        url.rstrip("/") + "/search",
        data=json.dumps({"query": query, "top_k": top_k}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read().decode("utf-8"))


def evaluate(url: str, ks: list[int]) -> dict:
    cases = json.loads(QUERIES.read_text(encoding="utf-8"))["queries"]
    depth = max(ks)
    rows = []
    for case in cases:
        body = search(url, case["query"], depth)
        ranked = []
        for result in body.get("results", []):
            ranked.append(result["service_id"])
        rank = next((i + 1 for i, sid in enumerate(ranked) if sid in case["expected"]), None)
        rows.append({
            "query": case["query"], "tags": case.get("tags", []), "rank": rank, "top": ranked[:3],
            "fusion": body.get("diagnostics", {}).get("fusion", ""),
        })
    summary = {f"recall@{k}": round(sum(1 for r in rows if r["rank"] and r["rank"] <= k) / len(rows), 3) for k in ks}
    region_period = [r for r in rows if r["tags"]]
    if region_period:
        summary.update({
            f"recall@{k}(지역·기간)": round(sum(1 for r in region_period if r["rank"] and r["rank"] <= k) / len(region_period), 3)
            for k in ks
        })
    summary["fusion"] = sorted({r["fusion"] for r in rows})
    return {"summary": summary, "cases": rows}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", default="http://127.0.0.1:8010")
    parser.add_argument("--k", type=int, nargs="+", default=[3, 10])
    parser.add_argument("--json", type=Path, help="결과 전체를 저장할 파일")
    args = parser.parse_args(argv)
    result = evaluate(args.url, args.k)
    if args.json:
        args.json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False))
    for row in result["cases"]:
        mark = "-" if row["rank"] is None else row["rank"]
        print(f"{mark!s:>3}  {row['query']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
