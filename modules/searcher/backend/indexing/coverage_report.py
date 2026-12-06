"""빌드된 문서 메타데이터만 읽어 유형별 범위 분포를 출력한다. 색인 빌드는 하지 않는다."""
import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from ..core import config
from ..core.metadata_store import MetadataStore


def coverage_distribution(records):
    groups = defaultdict(list)
    for record in records:
        groups[str(record.get("source") or "unknown")].append(record.get("coverage") or {})
    result = {}
    for source, rows in sorted(groups.items()):
        levels = Counter((row.get("region") or {}).get("level", "unknown") for row in rows)
        times = Counter((row.get("time") or {}).get("granularity", "unknown") for row in rows)
        result[source] = {"documents": len(rows), "level": dict(sorted(levels.items())),
                          "granularity": dict(sorted(times.items())),
                          "region_unknown_ratio": levels["unknown"] / len(rows),
                          "time_unknown_ratio": times["unknown"] / len(rows)}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--metadata", type=Path, default=config.STORAGE_META_PATH)
    args = parser.parse_args()
    report = coverage_distribution(MetadataStore(args.metadata).documents())
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
