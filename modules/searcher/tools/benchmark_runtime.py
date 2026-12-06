"""Search 임베딩 런타임의 기동·검색·메모리 비용을 재현 가능하게 측정한다.

저장소 루트나 ``modules/searcher`` 어디서 실행해도 되며, 결과는 JSON으로 stdout에
남긴다. 첫 fresh process는 별도로 기록하고, 비교용 p50은 뒤의 5회를 사용한다.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path


SEARCH_ROOT = Path(__file__).resolve().parents[1]
if str(SEARCH_ROOT) not in sys.path:
    sys.path.insert(0, str(SEARCH_ROOT))

QUERY = "미세먼지 대기오염"
SAMPLE_COUNT = 5
RESULT_PREFIX = "NARA_BENCHMARK="


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def working_set_bytes() -> int:
    """현재 Windows process의 RSS(working set)를 반환한다."""
    counters = _ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    get_current_process = ctypes.windll.kernel32.GetCurrentProcess
    get_current_process.restype = ctypes.c_void_p
    get_process_memory_info = ctypes.windll.psapi.GetProcessMemoryInfo
    get_process_memory_info.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_ProcessMemoryCounters),
        ctypes.c_ulong,
    ]
    get_process_memory_info.restype = ctypes.c_int
    process = get_current_process()
    ok = get_process_memory_info(
        process,
        ctypes.byref(counters),
        counters.cb,
    )
    if not ok:
        raise ctypes.WinError()
    return int(counters.WorkingSetSize)


def directory_size(path: Path) -> int:
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def _startup_child() -> int:
    started = time.perf_counter()
    from backend import main  # noqa: F401

    result = {
        "seconds": time.perf_counter() - started,
        "rss_bytes": working_set_bytes(),
    }
    print(f"{RESULT_PREFIX}{json.dumps(result)}")
    return 0


def startup_samples() -> list[dict[str, float | int]]:
    samples = []
    for _ in range(SAMPLE_COUNT + 1):
        completed = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--startup-child"],
            cwd=SEARCH_ROOT,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        result_line = next(
            line for line in completed.stdout.splitlines() if line.startswith(RESULT_PREFIX)
        )
        samples.append(json.loads(result_line.removeprefix(RESULT_PREFIX)))
    return samples


def timed(callable_) -> float:
    started = time.perf_counter()
    callable_()
    return time.perf_counter() - started


def request_samples() -> dict[str, list[float]]:
    from fastapi.testclient import TestClient

    from backend import main

    if main.retriever.collection_count() is None:
        raise RuntimeError(f"vector index is unavailable: {main.retriever.last_error()}")

    client = TestClient(main.app)

    cold_search = []
    for _ in range(SAMPLE_COUNT):
        main.lexical_retriever.reload()
        cold_search.append(
            timed(
                lambda: _require_ok(
                    client.post("/search", json={"query": QUERY, "top_k": 20})
                )
            )
        )

    _require_ok(client.post("/search", json={"query": QUERY, "top_k": 20}))
    warm_search = [
        timed(
            lambda: _require_ok(
                client.post("/search", json={"query": QUERY, "top_k": 20})
            )
        )
        for _ in range(SAMPLE_COUNT)
    ]

    main.retriever.search(QUERY, 20)
    warm_vector = [
        timed(lambda: main.retriever.search(QUERY, 20)) for _ in range(SAMPLE_COUNT)
    ]
    return {
        "cold_search_seconds": cold_search,
        "warm_search_seconds": warm_search,
        "warm_vector_seconds": warm_vector,
    }


def _require_ok(response) -> None:
    if response.status_code != 200:
        raise RuntimeError(f"search returned HTTP {response.status_code}: {response.text}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--startup-child", action="store_true", help=argparse.SUPPRESS)
    arguments = parser.parse_args()
    if arguments.startup_child:
        return _startup_child()

    startups = startup_samples()
    requests = request_samples()
    warm_startups = [float(item["seconds"]) for item in startups[1:]]
    warm_rss = [int(item["rss_bytes"]) for item in startups[1:]]
    result = {
        "python": sys.version,
        "venv_bytes": directory_size(Path(sys.prefix)),
        "first_fresh_process_seconds": startups[0]["seconds"],
        "fresh_process_seconds": warm_startups,
        "fresh_process_p50_seconds": statistics.median(warm_startups),
        "startup_rss_bytes": warm_rss,
        "startup_rss_p50_bytes": statistics.median(warm_rss),
        **requests,
    }
    for key in ("cold_search_seconds", "warm_search_seconds", "warm_vector_seconds"):
        result[key.replace("_seconds", "_p50_seconds")] = statistics.median(result[key])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
