"""질문 단위 진행 장부(summary.progress) 계약 표.

새 표를 따로 둔 이유: 진행 장부는 도구 본체가 아니라 등록 경계와 메모리 장부가 소유하는 새 계약이라 기존 표에 맞는 줄이 없다.
장부 규칙은 가짜 시계·가짜 증거로, 등록 경계는 가짜 검색 서버로 구동한다. 외부 네트워크·운영 저장소는 쓰지 않는다.
"""

import asyncio
import json
import threading
from types import SimpleNamespace

import httpx
import pytest

from dataportal_search.mcp import server
from dataportal_search.mcp.progress import (PLATEAU_AT, REGION_ABSENT_AT, REPEATED_ROUTE_AT, DELTA_KEYS, Evidence, Listing,
                                            ProgressLedger, QueryRegion)
from tests.dataportal_search.mcp.helpers import use_search

ZERO = dict.fromkeys(DELTA_KEYS, 0)


def ev(route="r1", **found):
    return Evidence(route=route, **found)


def step(evidence, signal=None, streak=0, delta=None, advanced=False):
    return evidence, signal, streak, delta or {}, advanced


# 한 request_id 안에서 호출을 차례로 넣고 호출마다 (신호, 질문 연속 무진전 횟수, 일부 delta, 작업 진전)을 확인한다.
CASES = [
    ("new-evidence-is-progress", [
        step(ev(candidates=("a", "b")), None, 0, {"new_candidates": 2}),
        step(ev("r2", sources=("s",), checks=("c",)), None, 0, {"new_sources_read": 1, "new_checks": 1}),
    ]),
    # 같은 경로의 무진전이 연속 2번이면 repeated_route. 질문 전체 3번 전에 먼저 난다.
    ("repeated-route-after-two", [
        step(ev(candidates=("a",)), None, 0, {"new_candidates": 1}),
        step(ev(candidates=("a",)), None, 1, ZERO),
        step(ev(candidates=("a",)), "repeated_route", 2, ZERO),
    ]),
    ("plateau-after-three-across-routes", [
        step(ev("r1", candidates=("a",)), None, 0, {"new_candidates": 1}),
        step(ev("r2", candidates=("a",)), None, 1),
        step(ev("r3", candidates=("a",)), None, 2),
        step(ev("r4", candidates=("a",)), "plateau", 3),
        step(ev("r5", candidates=("a",)), "plateau", 4),
    ]),
    ("new-evidence-resets-both-counters", [
        step(ev(candidates=("a",))),
        step(ev(candidates=("a",)), None, 1),
        step(ev(candidates=("b",)), None, 0, {"new_candidates": 1}),
        step(ev(candidates=("b",)), None, 1),
        step(ev(candidates=("b",)), "repeated_route", 2),
    ]),
    # 다른 경로의 호출이 끼어도 경로별 연속 횟수는 그 경로의 호출만 센다.
    ("route-streak-is-per-route-history", [
        step(ev("r1", candidates=("a",))),
        step(ev("r1", candidates=("a",)), None, 1),
        step(ev("r2", candidates=("b",)), None, 0, {"new_candidates": 1}),
        step(ev("r1", candidates=("a",)), "repeated_route", 1),
        step(ev("r2", candidates=("b",)), None, 2),
    ]),
    # 후보만 늘어도 값·본문 진전이 아니라는 판정은 서버가 하지 않는다. 후보도 새 근거로 센다.
    ("text-windows-count-the-union", [
        step(ev(text=(("d", 0, 100),)), None, 0, {"new_text_chars": 100}),
        step(ev(text=(("d", 50, 150),)), None, 0, {"new_text_chars": 50}),
        step(ev(text=(("d", 0, 150),)), None, 1, {"new_text_chars": 0}),
        step(ev(text=(("d", 200, 260), ("other", 0, 10))), None, 0, {"new_text_chars": 70}),
    ]),
    ("rows-are-a-multiset-by-maximum-count", [
        step(ev(rows=("x", "x")), None, 0, {"new_rows": 2}),
        step(ev(rows=("x",)), None, 1, {"new_rows": 0}),
        step(ev(rows=("x", "x", "x", "y")), None, 0, {"new_rows": 2}),
    ]),
    ("same-check-is-not-new-evidence", [
        step(ev(checks=("empty",)), None, 0, {"new_checks": 1}),
        step(ev("r2", checks=("empty",)), None, 1, {"new_checks": 0}),
        step(ev("r3", checks=("blocked",)), None, 0, {"new_checks": 1}),
    ]),
    # 처리 중 대기·처리 진전·마무리 호출은 탐색 연속 횟수에 넣지도 되돌리지도 않는다.
    ("waiting-and-excluded-do-not-count", [
        step(ev(candidates=("a",))),
        step(ev("r2", candidates=("a",)), None, 1),
        step(ev("r3", waiting=True), "waiting", 1),
        step(ev("r3", waiting=True), "waiting", 1),
        step(ev("r4", kind="excluded"), None, 1),
        step(ev("r2", candidates=("a",)), "repeated_route", 2),
    ]),
    ("advancing-work-is-progress-without-streak", [
        step(ev("r1", candidates=("a",))),
        step(ev("r2", candidates=("a",)), None, 1),
        step(ev("r3", waiting=True, counters=(("pdf", 2),)), "advancing_work", 1, ZERO, True),
        step(ev("r3", waiting=True, counters=(("pdf", 2),)), "waiting", 1, ZERO, False),
        step(ev("r3", waiting=True, counters=(("pdf", 5),)), "advancing_work", 1, ZERO, True),
    ]),
    ("delivery-work-counts-once", [
        step(ev(work=("export:abc",)), None, 0, ZERO, True),
        step(ev(work=("export:abc",)), None, 1, ZERO, False),
        step(ev("r2", work=("export:def",)), None, 0, ZERO, True),
    ]),
    ("progress-on-a-waiting-call-resets", [
        step(ev("r1", candidates=("a",))),
        step(ev("r2", candidates=("a",)), None, 1),
        step(ev("r3", waiting=True, rows=("new",)), None, 0, {"new_rows": 1}),
    ]),
]


@pytest.mark.parametrize("name,steps", CASES, ids=[case[0] for case in CASES])
def test_progress_rules(name, steps):
    ledger = ProgressLedger()
    for number, (evidence, signal, streak, delta, advanced) in enumerate(steps, 1):
        block = ledger.observe("local", "", "q", evidence)
        assert block["enabled"] and block["request_id"] == "q" and block["sequence"] == number, (name, number, block)
        assert block["signal"] == signal and block["no_progress_streak"] == streak, (name, number, block)
        assert {key: block["delta"][key] for key in delta} == delta, (name, number, block)
        assert set(block["delta"]) == set(DELTA_KEYS) and block["tracking_complete"] is True
        assert block["work_advanced"] is advanced, (name, number, block)
    assert (REPEATED_ROUTE_AT, PLATEAU_AT) == (2, 3)


# --------------------------------------------------------------------------- 목록 하강: 질의 지역 단위가 없는 계열(region_scope)
#
# 시군구를 물었는데 그보다 큰 단위(시도)의 이름이 든 행에서 시작한 목록 사슬이 지역 마디 없이 깊어지는 부류의 계약 표다.
# 지명·연산·인자 이름은 시험 재료일 뿐 판정에 쓰이지 않는다(칸 값이 다음 호출의 요청 값으로 되돌아가는 구조만 본다).

CITY = QueryRegion(unit="sigungu", label="갑도 을시", names=("을시",), codes=("11110",),
                   ancestors=(("sido", ("갑도", "갑")), ("nation", ("전국",))))


def listing(op, links, *rows, **found):
    found.setdefault("rows", tuple(f"{op}|{'|'.join(row)}" for row in rows))  # 새 행이라 정체 신호는 끼지 않는다.
    return ev(f"{op}|{'/'.join(links)}", listing=Listing(op=op, links=tuple(links), rows=tuple(tuple(row) for row in rows)), **found)


# (이름, 질의 지역을 먼저 정하는가, [(호출, 기대 region_scope 단계 수 또는 None)])
SCOPE_CASES = [
    # 상위(시도) 행에서 3단계 내려가도록 응답에 지역 마디가 없으면 셋째 단계에서 신호가 뜬다.
    ("ancestor-chain-without-region-signals-at-the-third-level", True, [
        (listing("ls", ["root", "json"], ["갑도", "L1"], ["병도", "L2"]), None),
        (listing("ls", ["L1", "json"], ["갑도기본", "L11"]), None),
        (listing("ls", ["L11", "json"], ["토지", "L111"], ["인구", "L112"]), None),
        (listing("ls", ["L112", "json"], ["성별", "L1121"]), 3),
        (listing("ls", ["L1121", "json"], ["연령", "L11211"]), 4),
    ]),
    # 반대: 다음 깊이의 응답에 지역 마디가 실제로 있으면 신호가 없다.
    ("a-region-row-in-the-response-means-no-signal", True, [
        (listing("ls", ["root"], ["갑도", "L1"]), None),
        (listing("ls", ["L1"], ["갑도기본", "L11"]), None),
        (listing("ls", ["L11"], ["토지", "L111"], ["을시기본", "L112"]), None),
    ]),
    # 반대: 지역 마디 아래로 내려간 가지는 지역 안이라 세지 않는다. 같은 응답의 다른 가지(상위 행)는 계속 센다.
    ("below-a-region-row-is-inside-the-region", True, [
        (listing("ls", ["root"], ["갑도", "L1"]), None),
        (listing("ls", ["L1"], ["갑도기본", "L11"], ["을시기본", "L12"]), None),
        (listing("ls", ["L12"], ["토지", "L121"]), None),
        (listing("ls", ["L121"], ["지목", "L1211"]), None),
        (listing("ls", ["L1211"], ["세목", "L12111"]), None),
        (listing("ls", ["L11"], ["토지", "L111"]), None),
        (listing("ls", ["L111"], ["지목", "L1111"]), 3),
    ]),
    # 반대: 상위 단위 행을 거치지 않은 계열(주제 폴더)은 지역 이름이 없어도 붙지 않는다.
    ("a-chain-that-never-met-an-ancestor-row-has-no-signal", True, [
        (listing("ls", ["root"], ["인구", "A"]), None),
        (listing("ls", ["A"], ["가구", "B"]), None),
        (listing("ls", ["B"], ["구성", "C"]), None),
        (listing("ls", ["C"], ["형태", "D"]), None),
        (listing("ls", ["D"], ["유형", "E"]), None),
    ]),
    # 반대: 질의 지역이 정해지지 않았으면 판정하지 않는다.
    ("no-resolved-query-region-no-signal", False, [
        (listing("ls", ["root"], ["갑도", "L1"]), None),
        (listing("ls", ["L1"], ["갑도기본", "L11"]), None),
        (listing("ls", ["L11"], ["토지", "L111"]), None),
        (listing("ls", ["L111"], ["지목", "L1111"]), None),
    ]),
    # 요청마다 같은 값(형식·보기 코드)은 하강이 아니다. 매번 응답 칸에도 있는 상수여도 사슬을 잇지 않는다.
    ("a-constant-sent-every-time-is-not-a-descent", True, [
        (listing("ls", ["x", "VIEW"], ["갑도", "L1", "VIEW"]), None),
        (listing("ls", ["y", "VIEW"], ["갑도기본", "L11", "VIEW"]), None),
        (listing("ls", ["z", "VIEW"], ["토지", "L111", "VIEW"]), None),
        (listing("ls", ["w", "VIEW"], ["지목", "L1111", "VIEW"]), None),
    ]),
    # 다른 연산의 응답은 다른 계열이다.
    ("another-operation-is-another-series", True, [
        (listing("a", ["root"], ["갑도", "L1"]), None),
        (listing("b", ["L1"], ["갑도기본", "L11"]), None),
        (listing("b", ["L11"], ["토지", "L111"]), None),
        (listing("b", ["L111"], ["지목", "L1111"]), None),
    ]),
    # 지역 코드가 칸 값 그대로 있어도 지역 마디다.
    ("a-region-code-cell-is-a-region-row", True, [
        (listing("ls", ["root"], ["갑도", "L1"]), None),
        (listing("ls", ["L1"], ["갑도기본", "L11"]), None),
        (listing("ls", ["L11"], ["토지", "L111"], ["코드", "11110"]), None),
    ]),
]


@pytest.mark.parametrize("name,resolved,steps", SCOPE_CASES, ids=[case[0] for case in SCOPE_CASES])
def test_region_scope_signals_a_descent_that_has_no_query_region_unit(name, resolved, steps):
    ledger = ProgressLedger()
    if resolved:
        ledger.observe("local", "", "q", ev("search", region=CITY, candidates=("doc",)))
    for number, (evidence, levels) in enumerate(steps, 1):
        block = ledger.observe("local", "", "q", evidence)
        scope = block.get("region_scope")
        if levels is None:
            assert scope is None and block["signal"] is None, (name, number, block)
            continue
        assert block["signal"] == "region_scope", (name, number, block)
        assert scope["status"] == "unit_absent" and scope["checked"]["levels_below_nearest_unit"] == levels, (name, number, scope)
        assert scope["query_region"] == {"name": "갑도 을시", "unit": "sigungu"}
        assert scope["nearest_unit"] == {"unit": "sido", "name": "갑도"} and scope["next"]
    assert REGION_ABSENT_AT == 3


def test_region_scope_does_not_override_a_stall_signal_and_is_dropped_when_tracking_is_lost():
    ledger = ProgressLedger(book_fingerprints=3)
    ledger.observe("local", "", "q", ev("search", region=CITY))
    for links, rows in ((["root"], [["갑도", "L1"]]), (["L1"], [["갑도기본", "L11"]]), (["L11"], [["토지", "L111"]]),
                        (["L111"], [["지목", "L1111"]])):
        block = ledger.observe("local", "", "q", listing("ls", links, *rows, candidates=tuple(r[1] for r in rows)))
    assert block["signal"] == "unknown" and "region_scope" not in block


def test_a_new_query_region_starts_the_descent_over():
    ledger = ProgressLedger()
    ledger.observe("local", "", "q", ev("search", region=CITY))
    for links, row in ((["root"], ["갑도", "L1"]), (["L1"], ["갑도기본", "L11"]), (["L11"], ["토지", "L111"])):
        ledger.observe("local", "", "q", listing("ls", links, row))
    other = QueryRegion(unit="sigungu", label="갑도 정시", names=("정시",), ancestors=CITY.ancestors)
    ledger.observe("local", "", "q", ev("search2", region=other))
    block = ledger.observe("local", "", "q", listing("ls", ["L111"], ["지목", "L1111"]))
    assert "region_scope" not in block


def test_listing_cells_are_kept_as_fingerprints_not_text():
    ledger = ProgressLedger()
    secret = "고유한-칸-마커-77c1"
    ledger.observe("a", "", "q", ev("search", region=CITY))
    ledger.observe("a", "", "q", listing("ls", ["root"], ["갑도", secret]))
    book = next(iter(ledger._books.values()))
    dumped = repr([{key: value for key, value in vars(tree).items()} for tree in book.trees.values()]).encode("utf-8", "replace")
    assert secret.encode() not in dumped and book.trees


# --------------------------------------------------------------------------- 격리·수명·상한·동시성

def test_books_are_isolated_by_owner_session_and_request_id():
    ledger = ProgressLedger()
    first = ledger.observe("a", "s", "q", ev(candidates=("x",)))
    assert first["delta"]["new_candidates"] == 1
    for owner, session, request_id in (("b", "s", "q"), ("a", "t", "q"), ("a", "s", "other")):
        other = ledger.observe(owner, session, request_id, ev(candidates=("x",)))
        assert other["sequence"] == 1 and other["delta"]["new_candidates"] == 1
    assert ledger.observe("a", "s", "q", ev(candidates=("x",)))["delta"]["new_candidates"] == 0


@pytest.mark.parametrize("owner,request_id", [(None, "q"), ("", "q"), ("a", ""), ("a", None)])
def test_untracked_calls_do_not_merge_questions(owner, request_id):
    ledger = ProgressLedger()
    block = ledger.observe(owner, "", request_id, ev(candidates=("x",)))
    assert block["enabled"] is False and block["signal"] == "unknown" and block["tracking_complete"] is False
    assert block["sequence"] is None and block["delta"] is None
    assert ledger.stats() == {"books": 0, "bytes": 0}


def test_idle_books_expire_and_tell_the_client_tracking_was_lost():
    idle = 1800
    now = [0.0]
    ledger = ProgressLedger(clock=lambda: now[0])
    ledger.observe("a", "", "q", ev(candidates=("x",)))
    now[0] = idle - 1
    assert ledger.observe("a", "", "q", ev(candidates=("x",)))["tracking_complete"] is True
    now[0] = idle - 1 + idle
    block = ledger.observe("a", "", "q", ev(candidates=("x",)))
    assert block["tracking_complete"] is False and block["signal"] == "unknown" and block["reset"] is True
    assert block["sequence"] == 1


def test_lru_and_owner_caps_report_lost_tracking_and_never_hide_the_current_book():
    ledger = ProgressLedger(owner_books=2, total_books=3)
    for request_id in ("q1", "q2", "q3"):
        ledger.observe("a", "", request_id, ev(candidates=(request_id,)))
    assert ledger.stats()["books"] == 2  # 소유자당 2책. 가장 오래 안 쓴 q1을 버린다.
    assert ledger.observe("a", "", "q1", ev(candidates=("q1",)))["signal"] == "unknown"
    for owner in ("b", "c", "d"):
        ledger.observe(owner, "", "q", ev(candidates=("x",)))
    assert ledger.stats()["books"] <= 3
    assert ledger.observe("d", "", "q", ev(candidates=("x",)))["tracking_complete"] is True


def test_byte_cap_evicts_old_books_not_the_current_one():
    ledger = ProgressLedger(total_bytes=4000)
    for number in range(20):
        block = ledger.observe("a", "", f"q{number}", ev(candidates=tuple(f"c{i}" for i in range(5))))
        assert block["enabled"] and block["delta"]["new_candidates"] == 5
    assert 1 <= ledger.stats()["books"] < 20


def test_full_fingerprint_book_stops_confirming_stalls():
    ledger = ProgressLedger(book_fingerprints=3)
    ledger.observe("a", "", "q", ev(candidates=("1", "2", "3", "4")))
    for number in range(4):
        block = ledger.observe("a", "", "q", ev(f"r{number}", candidates=("1",)))
        assert block["tracking_complete"] is False and block["signal"] == "unknown"


def test_parallel_calls_count_the_same_new_evidence_once():
    ledger = ProgressLedger()
    totals, barrier = [], threading.Barrier(8)

    def worker():
        barrier.wait()
        for _ in range(25):
            block = ledger.observe("a", "", "q", ev(candidates=("a", "b", "c"), rows=("r", "r"), text=(("d", 0, 40),)))
            totals.append((block["sequence"], block["delta"]))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(sequence for sequence, _ in totals) == list(range(1, 201))
    assert sum(delta["new_candidates"] for _, delta in totals) == 3
    assert sum(delta["new_rows"] for _, delta in totals) == 2
    assert sum(delta["new_text_chars"] for _, delta in totals) == 40


def test_no_text_or_row_values_are_kept_in_memory():
    ledger = ProgressLedger()
    secret = "고유한-원문-마커-9f3a"
    ledger.observe("a", "", "q", ev(candidates=(secret,), rows=(secret,), text=((secret, 0, 5),), checks=(secret,),
                                    work=(secret,)))
    dumped = repr([vars(book) for book in ledger._books.values()]).encode("utf-8", "replace")
    assert secret.encode() not in dumped and b"\xea\xb3\xa0" not in dumped


# --------------------------------------------------------------------------- 등록 경계(도구 호출)

def call(mcp, tool, **arguments):
    return asyncio.run(mcp.call_tool(tool, arguments))[1]


def failing(mcp, tool, **arguments):
    with pytest.raises(Exception) as caught:
        asyncio.run(mcp.call_tool(tool, arguments))
    message = str(caught.value)
    return message, json.loads(message.rsplit("\n", 1)[1])["summary"]


SEARCH_ONE = {"results": [{"service_id": "openapi_new:1", "name": "문서", "api_type": "openapi_new"}]}


def search_server(monkeypatch, payload=SEARCH_ONE):
    def handler(request):
        if request.url.path.endswith("/catalog"):
            return httpx.Response(200, json={"docs": [{"service_id": "openapi_new:1", "redistributable": True},
                                                      {"service_id": "openapi_new:2", "redistributable": False}]})
        if request.url.path.endswith("/search"):
            return httpx.Response(200, json=payload)
        if request.url.path.endswith("9"):
            return httpx.Response(404, json={})
        return httpx.Response(200, json={"service_id": request.url.path.rsplit("/", 1)[-1], "endpoints": []})

    use_search(monkeypatch, handler)


def test_tools_report_progress_per_request_and_signal_a_repeated_route(monkeypatch):
    search_server(monkeypatch)
    mcp = server.create_server()
    seen = [call(mcp, "search_api_docs", query="질의", request_id="q1")["summary"]["progress"] for _ in range(3)]
    assert [block["sequence"] for block in seen] == [1, 2, 3]
    assert seen[0]["delta"]["new_candidates"] == 1 and seen[0]["signal"] is None
    assert [block["delta"]["new_candidates"] for block in seen[1:]] == [0, 0]
    assert [block["signal"] for block in seen] == [None, None, "repeated_route"]
    assert seen[2]["no_progress_streak"] == 2 and seen[2]["tracking_complete"] is True
    other = call(mcp, "search_api_docs", query="질의", request_id="q2")["summary"]["progress"]
    assert other["sequence"] == 1 and other["delta"]["new_candidates"] == 1
    # 신호만 낸다. 호출은 막히지 않고 결과도 같다.
    again = call(mcp, "search_api_docs", query="질의", request_id="q1")
    assert [row["service_id"] for row in again["results"]] == ["openapi_new:1"]
    assert again["summary"]["progress"]["signal"] == "plateau"  # 질문 전체 연속 3번째 무진전


def test_a_different_phrase_with_the_same_candidates_is_a_stall_not_a_new_route_of_progress(monkeypatch):
    search_server(monkeypatch)
    mcp = server.create_server()
    blocks = [call(mcp, "search_api_docs", query=text, request_id="q")["summary"]["progress"]
              for text in ("가", "나", "다", "라")]
    assert [block["signal"] for block in blocks] == [None, None, None, "plateau"]
    assert blocks[3]["no_progress_streak"] == 3 and blocks[3]["delta"]["new_checks"] == 0


def test_without_a_request_id_tracking_is_off_and_the_answer_is_unchanged(monkeypatch):
    search_server(monkeypatch)
    mcp = server.create_server()
    body = call(mcp, "search_api_docs", query="질의")
    assert body["summary"]["progress"]["enabled"] is False and body["summary"]["progress"]["signal"] == "unknown"
    assert [row["service_id"] for row in body["results"]] == ["openapi_new:1"]


def test_progress_can_be_switched_off_by_setting(monkeypatch):
    search_server(monkeypatch)
    monkeypatch.setenv("NARA_DATAPORTAL_PROGRESS", "0")
    block = call(server.create_server(), "search_api_docs", query="질의", request_id="q")["summary"]["progress"]
    assert block["enabled"] is False and block["request_id"] == "q"


def test_completion_calls_do_not_count_as_stalls(monkeypatch):
    search_server(monkeypatch)
    mcp = server.create_server()
    call(mcp, "search_api_docs", query="질의", request_id="q")
    for _ in range(4):
        playbook = call(mcp, "read_playbook", name="value_lookup", request_id="q")["summary"]["progress"]
        report = call(mcp, "get_license_report", request_id="q")["summary"]["progress"]
        assert playbook["signal"] is None and report["signal"] is None
        assert playbook["no_progress_streak"] == report["no_progress_streak"] == 0


def test_optional_request_id_is_added_to_tools_that_had_none_and_the_body_never_sees_it(monkeypatch):
    mcp = server.create_server()
    region = call(mcp, "lookup_region", name="마포구", request_id="q")
    assert region["summary"]["progress"]["request_id"] == "q" and region["summary"]["progress"]["delta"]["new_sources_read"] == 1
    again = call(mcp, "lookup_region", name="마포구", request_id="q")["summary"]["progress"]
    assert again["delta"]["new_sources_read"] == 0 and again["no_progress_streak"] == 1
    listing = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}
    assert "request_id" in listing["lookup_region"].inputSchema["properties"]
    assert "summary.progress" in listing["lookup_region"].description
    assert "summary.progress" not in listing["call_public_api"].description  # 원래 있던 인자는 설명을 건드리지 않는다.


def test_exception_ending_calls_carry_an_outcome_and_keep_the_original_message(monkeypatch):
    search_server(monkeypatch)
    mcp = server.create_server()
    message, summary = failing(mcp, "get_api_detail", service_id="openapi_new:9", request_id="q")
    assert message.splitlines()[0].endswith("해당 service_id의 문서를 찾지 못했습니다.")
    found = summary["outcome"]
    assert (found["verdict"], found["terminal"], found["reason"]["code"]) == ("unknown", False, "not_found")
    assert found["next"] and found["scope_checked"]["limitations"] == ["no_data_checked"]
    assert summary["progress"]["sequence"] == 1 and summary["progress"]["delta"]["new_checks"] == 1
    _, second = failing(mcp, "get_api_detail", service_id="openapi_new:9", request_id="q")
    assert second["progress"]["delta"]["new_checks"] == 0 and second["progress"]["no_progress_streak"] == 1


def test_search_unavailable_is_a_retryable_inaccessible_outcome(monkeypatch):
    use_search(monkeypatch, lambda request: httpx.Response(500, text="boom"))
    _, summary = failing(server.create_server(), "search_api_docs", query="질의", request_id="q")
    assert (summary["outcome"]["verdict"], summary["outcome"]["terminal"]) == ("inaccessible", False)
    assert summary["outcome"]["reason"]["code"] == "search_unavailable"


def test_a_tracking_failure_never_breaks_a_call(monkeypatch):
    search_server(monkeypatch)
    mcp = server.create_server()
    monkeypatch.setattr(server, "_progress", SimpleNamespace(observe=lambda *a, **k: 1 / 0))
    body = call(mcp, "search_api_docs", query="질의", request_id="q")
    assert [row["service_id"] for row in body["results"]] == ["openapi_new:1"] and "progress" not in body["summary"]


def ctx_with(session=None):
    headers = {"mcp-session-id": session} if session else {}
    return SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(headers=headers)))


def test_owner_is_separate_per_session_and_per_server_instance():
    owner, session = server.progress_owner(ctx_with("s9"), "local:one")
    assert (owner, session) == ("local:one", "s9")
    assert server.progress_owner(ctx_with(), "local:two") == ("local:two", "")
    assert server.progress_request_id("  ") == "" and server.progress_request_id(None) == ""
    assert server.progress_request_id("q-1") == "q-1"
    hashed = server.progress_request_id("공백 있는 값")
    assert hashed.startswith("h") and len(hashed) == 33


def test_progress_ledger_is_independent_of_the_license_ledger(monkeypatch):
    search_server(monkeypatch)
    mcp = server.create_server()
    call(mcp, "search_api_docs", query="질의", request_id="q")
    call(mcp, "get_license_report", request_id="q")  # 허락 보고가 장부를 비워도 진행 기록은 남는다.
    assert call(mcp, "search_api_docs", query="질의", request_id="q")["summary"]["progress"]["sequence"] == 3


# --------------------------------------------------------------------------- 응답 구조에서 읽는 근거

def test_file_rows_are_new_once_and_a_count_zero_row_is_not_evidence(monkeypatch):
    from tests.dataportal_search.mcp.test_file_query import RESULT, SID, TABLES, handler_for

    use_search(monkeypatch, handler_for())
    mcp = server.create_server()
    first = call(mcp, "query_file_data", service_id=SID, request_id="q")["summary"]["progress"]
    again = call(mcp, "query_file_data", service_id=SID, request_id="q")["summary"]["progress"]
    assert first["delta"]["new_rows"] == len(RESULT["rows"]) and first["delta"]["new_sources_read"] == 1
    assert again["delta"] == ZERO and again["signal"] is None and again["no_progress_streak"] == 1
    zero = {**RESULT, "filtered_rows": 0, "matched_rows": 1, "rows": [[0]], "columns": ["count"]}
    use_search(monkeypatch, handler_for(tables=TABLES, result=zero))
    counted = call(server.create_server(), "query_file_data", service_id=SID, request_id="z")["summary"]
    assert counted["outcome"]["verdict"] == "absent"
    assert counted["progress"]["delta"] == {**ZERO, "new_checks": 1}


# 응답 모양(도구 투영)에서 읽는 근거. 도구가 판정을 낸 것처럼 관측 하나를 열어 두고 evidence_of를 부른다.
def observed(tool, verdict, reason=None, **target):
    from dataportal_search.mcp.evidence_observations import Observation

    return [Observation(tool=tool, verdict=verdict, terminal=False, scope_kind="x", target=target, reason_code=reason)]


EVIDENCE_CASES = [
    ("call-text-window", "call_public_api", {"service_id": "openapi_new:1", "operation_id": "op", "text_offset": 100},
     {"operation_id": "op", "rows": [{"본문": "가" * 40}], "summary": {"text": {"field": "본문", "offset": 100, "sha256": "h"}}},
     "available", {"text": (("call_text|openapi_new:1|op|본문|h", 100, 140),)}),
    ("call-rows-and-export", "call_public_api", {"service_id": "openapi_new:1", "operation_id": "op"},
     {"operation_id": "op", "ok": True, "rows": [{"a": 1}, {"a": 1}], "summary": {"export": {"csv_sha256": "e1"}}},
     "available", {"rows": ('openapi_new:1|op|{"a":1}',) * 2, "work": ("export|e1",)}),
    ("call-zero-rows-is-a-check-only", "call_public_api", {"service_id": "openapi_new:1", "operation_id": "op"},
     {"operation_id": "op", "ok": True, "rows": [{"a": 1}]}, "absent", {}),
    ("pdf-pages-are-a-counter", "call_public_api", {"service_id": "openapi_new:1", "operation_id": "op"},
     {"operation_id": "op", "summary": {"document": {"progress": {"completed_pages": [1, 2, 3]}}}},
     "partial", {"counters": (("pdf|openapi_new:1|op", 3),)}),
    ("law-matches-use-unit-windows", "read_law", {"law_serial": "1", "match": "x"},
     {"matches": [{"kind": "article", "number": "2", "sha256": "s", "text_offset": 10, "snippet": "가" * 20}]}, "available",
     {"text": (("read_law|1|article|2|s", 10, 30),)}),
    ("agency-content-window", "read_agency_document", {"service_id": "fileData_csv:1", "link_id": "l"},
     {"content": "가" * 6000, "text_offset": 0, "total_chars": 9000}, "available",
     {"text": (("agency|fileData_csv:1|l||9000", 0, 6000),)}),
    ("listing-rows-are-candidates", "search_laws", {"query": "q"}, {"rows": [{"serial": "1"}]}, "available",
     {"candidates": ('search_laws|{"serial":"1"}',)}),
    ("detail-description-window", "get_api_detail", {"service_id": "openapi_new:1", "text_offset": 0},
     {"content": "가" * 10, "text": {"field": "description", "offset": 0, "sha256": "d"}}, "available",
     {"text": (("detail_text|openapi_new:1|description||d", 0, 10),)}),
    ("region-table-read", "lookup_region", {"name": "마포구"}, {"regions": [{"full_name": "서울 마포구"}]}, "available",
     {"sources": ("region|서울 마포구",)}),
]


def test_call_rows_become_a_listing_and_search_resolves_the_query_region():
    from dataportal_search.mcp.tool_tracking import evidence_of

    rows = [{"LIST_NM": "충청북도", "LIST_ID": "V_1_212", "VW_CD": "Z"}, {"LIST_NM": "서울특별시", "LIST_ID": "V_1_201", "VW_CD": "Z"}]
    values = {"service_id": "openapi_new:1", "operation_id": "list",
              "params": {"format": "json", "pageNo": "1", "numOfRows": "100", "parentListId": "V_1"}}
    found = evidence_of("call_public_api", values, {"ok": True, "operation_id": "list", "rows": rows}, [])
    assert found.listing.op == "openapi_new:1|list" and found.listing.links == ("json", "V_1")
    assert found.listing.rows[0] == ("충청북도", "V_1_212", "Z") and len(found.listing.rows) == 2
    inventory = {"region": {"code": "43110", "name": "충청북도 청주시", "unit": "sigungu"}}
    region = evidence_of("search_api_docs", {"query": "q"}, {"results": [], "region_inventory": inventory}, []).region
    assert region.unit == "sigungu" and region.label == "충청북도 청주시" and "청주시" in region.names and "43110" in region.codes
    assert region.ancestors[0] == ("sido", ("충청북도", "충북")) and region.ancestors[1][0] == "nation"
    sido = {"region": {"code": "43000", "name": "충청북도", "unit": "sido"}}
    assert evidence_of("search_api_docs", {"query": "q"}, {"results": [], "region_inventory": sido}, []).region is None
    one = {"regions": [{"full_name": "충청북도 청주시", "lawd_cd": "43110"}]}
    assert evidence_of("lookup_region", {"name": "청주"}, one, []).region.label == "충청북도 청주시"
    two = {"regions": one["regions"] + [{"full_name": "충청남도 천안시", "lawd_cd": "44130"}]}
    assert evidence_of("lookup_region", {"name": "x"}, two, []).region is None


@pytest.mark.parametrize("case,tool,values,result,verdict,expected", EVIDENCE_CASES, ids=[row[0] for row in EVIDENCE_CASES])
def test_evidence_is_read_from_the_projected_response(case, tool, values, result, verdict, expected):
    from dataportal_search.mcp.tool_tracking import evidence_of

    found = evidence_of(tool, values, result, observed(tool, verdict, **({"service_id": values["service_id"]} if "service_id" in values else {})))
    for field in ("candidates", "sources", "rows", "text", "work", "counters"):
        if field in expected:
            assert getattr(found, field) == expected[field], (case, field)
    if verdict == "absent":
        assert not found.rows and len(found.checks) == 1
    if "text" not in expected:
        assert not found.text
