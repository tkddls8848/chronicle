"""질문 단위 진행 장부. 같은 request_id의 도구 호출이 새 근거를 더했는지만 센다.

MCP 프로세스 메모리에만 둔다. 질의·행·본문 원문은 저장하지 않고, 프로세스 임의 salt로 만든 짧은 지문과 계수만
남긴다. 디스크·experience·api_storage에 쓰지 않는다.

이 장부는 신호만 낸다. 호출을 막거나 늦추지 않고, 질문이 답됐는지·불가능한지도 판단하지 않는다(관련성과 충분성은
클라이언트 몫). 기록 상한은 작업 상한이 아니다. TTL·LRU·상한으로 기록을 잃으면 ``tracking_complete=false``이고
그때는 정체·중복을 확정하지 않는다(signal=unknown).

규칙(초기 실험값이다. 최대 호출 수도 전송 차단 조건도 아니다):
- 완료된 탐색 호출이 새 후보·읽은 근거·행·본문 구간·검사·작업 진전을 하나도 더하지 못하면 무진전이다.
- 같은 경로에서 무진전이 연속 2번이면 ``repeated_route``, 질문 전체에서 연속 3번이면 ``plateau``.
- 새 근거가 나오면 그 경로와 질문의 연속 횟수를 0으로 되돌린다.
- 처리 중 대기(``waiting``)·처리 진전(``advancing_work``)·이용허락 보고·지침 읽기는 연속 횟수에 넣지 않는다.

목록 계열 하강(``region_scope``): 같은 연산의 응답 행 값을 다음 호출의 요청 인자로 되넘기며 내려가는 호출 사슬을 행 단위로 따라간다.
행 하나는 질의 지역(검색·지역 조회가 해석한 것)의 이름·코드가 들면 「지역 마디」, 질의 지역의 상위 단위 이름이 들면 「상위 마디」이고,
상위 마디에서 내려간 행은 지역 마디를 만나기 전까지 ``levels_below``가 늘어난다. 지역 마디 아래는 지역 안이라 세지 않는다.
상위 마디에서 ``REGION_ABSENT_AT``단계 내려가도록 응답에 지역 마디가 없으면 「이 계열에는 질의 지역 단위가 없음」을 구조로 싣는다.
지역 이름·코드 같은 공개 지명은 이 책 안에만 두고 행 값은 지문으로만 둔다. 상위 마디를 거치지 않은 계열(주제 폴더 등)에는 붙이지 않는다.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable

LOCAL_IDLE_SECONDS = 1800.0
OWNER_BOOKS = 64
TOTAL_BOOKS = 512
TOTAL_BYTES = 64 * 1024 * 1024
BOOK_ROUTES = 128
BOOK_FINGERPRINTS = 10_000
REPEATED_ROUTE_AT = 2
PLATEAU_AT = 3
REGION_ABSENT_AT = 3
_ANCESTOR, _REGION = 1, 2
REGION_SCOPE_NEXT = ("이 목록 계열은 질의 지역보다 큰 단위(nearest_unit)에서 내려왔고 질의 지역 마디가 없습니다. 이미 확인한 그 단위의 값이 "
                     "있으면 질의 지역 값이 아니라 그 단위의 값임을 밝혀 답하고 더 내려가지 마세요. 다음 깊이에 질의 지역 마디가 나오면 이 신호는 사라집니다.")
LISTING_CELL_FINGERPRINTS = 2000
TOMBSTONES = 4096
# 지문 하나·구간 하나·경로 하나가 차지하는 메모리의 어림값. 상한 계산에만 쓴다.
_FINGERPRINT_BYTES = 120
_INTERVAL_BYTES = 96
_ROUTE_BYTES = 200
_BOOK_BYTES = 600

DELTA_KEYS = ("new_candidates", "new_sources_read", "new_rows", "new_text_chars", "new_checks")


@dataclass(frozen=True)
class Evidence:
    """도구 호출 하나가 이 호출에서 관측한 근거. 값은 원문이 아니라 지문으로 만들 재료 문자열이다."""

    route: str
    kind: str = "explore"  # explore | excluded
    waiting: bool = False
    candidates: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    rows: tuple[str, ...] = ()  # 같은 행이 여러 번 오면 그만큼 적는다(다중집합)
    text: tuple[tuple[str, int, int], ...] = ()  # (문서 재료, 시작, 끝) 문자 구간
    checks: tuple[str, ...] = ()
    work: tuple[str, ...] = ()
    counters: tuple[tuple[str, int], ...] = ()  # 늘기만 하는 진행량(처리 완료 쪽 수 등)
    listing: Listing | None = None
    region: QueryRegion | None = None  # 이 호출이 해석해 낸 질의 지역. 있으면 책의 질의 지역을 바꾼다.


@dataclass(frozen=True)
class QueryRegion:
    """검색·지역 조회가 해석한 질의 지역. ``names``·``codes``는 그 지역, ``ancestors``는 가까운 상위부터의 (단위, 이름들)이다."""

    unit: str
    label: str
    names: tuple[str, ...]
    codes: tuple[str, ...] = ()
    ancestors: tuple[tuple[str, tuple[str, ...]], ...] = ()


@dataclass(frozen=True)
class Listing:
    """목록 응답 하나. ``links``는 이 호출이 요청 인자로 보낸 값, ``cells``는 응답 행의 문자열 칸이다."""

    op: str
    links: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()  # 행마다 문자열 칸


@dataclass
class _Route:
    streak: int = 0


@dataclass
class _Tree:
    cells: dict[bytes, tuple[int, int, int, int]] = field(default_factory=dict)  # 칸 지문 -> (깊이, 종류, 상위 아래 단계, 상위 단위 순번)
    sent: set[bytes] = field(default_factory=set)  # 이미 요청에 보낸 값. 매번 같은 값(형식·보기 코드)은 하강이 아니다.
    nodes: int = 0


@dataclass
class _Book:
    touched: float
    sequence: int = 0
    streak: int = 0
    reset: bool = False
    saturated: bool = False
    seen: set[bytes] = field(default_factory=set)
    rows: dict[bytes, int] = field(default_factory=dict)
    spans: dict[bytes, list[tuple[int, int]]] = field(default_factory=dict)
    counters: dict[bytes, int] = field(default_factory=dict)
    routes: OrderedDict[bytes, _Route] = field(default_factory=OrderedDict)
    region: QueryRegion | None = None
    trees: dict[bytes, _Tree] = field(default_factory=dict)

    def cells(self) -> int:
        return sum(len(tree.cells) + len(tree.sent) for tree in self.trees.values())

    def cost(self) -> int:
        return (_BOOK_BYTES + _FINGERPRINT_BYTES * (len(self.seen) + len(self.rows) + len(self.counters) + self.cells())
                + _INTERVAL_BYTES * sum(len(spans) for spans in self.spans.values()) + _ROUTE_BYTES * len(self.routes))

    def fingerprints(self) -> int:
        return (len(self.seen) + len(self.rows) + len(self.counters) + self.cells()
                + sum(len(spans) for spans in self.spans.values()))


def _merge(spans: list[tuple[int, int]], start: int, end: int) -> tuple[list[tuple[int, int]], int]:
    """구간 합집합에 [start, end)를 더한다. 새로 덮은 글자 수를 함께 돌려준다."""
    if end <= start:
        return spans, 0
    merged: list[tuple[int, int]] = []
    new_start, new_end, covered = start, end, 0
    for left, right in spans:
        if right < new_start or left > new_end:
            merged.append((left, right))
            continue
        covered += max(0, min(right, end) - max(left, start))
        new_start, new_end = min(new_start, left), max(new_end, right)
    merged.append((new_start, new_end))
    merged.sort()
    return merged, (end - start) - covered


class ProgressLedger:
    """소유자·세션·request_id마다 책 하나. 호출은 여러 스레드에서 동시에 들어와도 안전하다."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic, salt: bytes | None = None,
                 idle: float = LOCAL_IDLE_SECONDS,
                 owner_books: int = OWNER_BOOKS, total_books: int = TOTAL_BOOKS, total_bytes: int = TOTAL_BYTES,
                 book_routes: int = BOOK_ROUTES, book_fingerprints: int = BOOK_FINGERPRINTS):
        self._clock = clock
        self._salt = salt or os.urandom(32)
        self._idle = idle
        self._owner_books, self._total_books, self._total_bytes = owner_books, total_books, total_bytes
        self._book_routes, self._book_fingerprints = book_routes, book_fingerprints
        self._lock = threading.RLock()
        self._books: OrderedDict[tuple[str, str, str], _Book] = OrderedDict()
        self._lost: OrderedDict[tuple[str, str, str], None] = OrderedDict()

    # ------------------------------------------------------------------ 지문

    def _digest(self, *parts: Any) -> bytes:
        material = "\x1f".join(str(part) for part in parts).encode("utf-8", "replace")
        return hmac.new(self._salt, material, hashlib.sha256).digest()[:12]

    # ------------------------------------------------------------------ 책 관리

    def _forget(self, key: tuple[str, str, str], *, lost: bool) -> None:
        self._books.pop(key, None)
        if lost:
            self._lost[key] = None
            while len(self._lost) > TOMBSTONES:
                self._lost.popitem(last=False)

    def _expire(self, now: float) -> None:
        for key, book in list(self._books.items()):
            if now - book.touched >= self._idle:
                self._forget(key, lost=True)

    def _enforce(self, keep: tuple[str, str, str]) -> None:
        """소유자당·전체 책 수와 메모리 상한을 지킨다. 지금 쓰는 책은 남기고 가장 오래 안 쓴 책부터 버린다."""
        owner = keep[0]
        mine = [key for key in self._books if key[0] == owner]
        for key in mine:
            if len(mine) <= self._owner_books:
                break
            if key != keep:
                self._forget(key, lost=True)
                mine.remove(key)
        while len(self._books) > self._total_books:
            victim = next((key for key in self._books if key != keep), None)
            if victim is None:
                break
            self._forget(victim, lost=True)
        while sum(book.cost() for book in self._books.values()) > self._total_bytes:
            victim = next((key for key in self._books if key != keep), None)
            if victim is None:
                break
            self._forget(victim, lost=True)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {"books": len(self._books), "bytes": sum(book.cost() for book in self._books.values())}

    # ------------------------------------------------------------------ 기록

    def observe(self, owner: str | None, session: str, request_id: str, evidence: Evidence) -> dict[str, Any]:
        """호출 하나를 기록하고 ``summary.progress`` 값을 돌려준다. 소유자·request_id가 없으면 추적하지 않는다."""
        if not owner or not request_id:
            return disabled(request_id)
        key = (owner, session, request_id)
        with self._lock:
            now = self._clock()
            self._expire(now)
            book = self._books.get(key)
            if book is None:
                book = _Book(touched=now, reset=key in self._lost)
                self._lost.pop(key, None)
                self._books[key] = book
            book.touched = now
            self._books.move_to_end(key)
            book.sequence += 1
            delta, advanced = self._add(book, evidence)
            progressed = advanced or any(delta.values())
            signal = None
            if evidence.kind == "excluded":
                pass
            elif evidence.waiting and not progressed:
                signal = "waiting"
            elif evidence.waiting and advanced:
                signal = "advancing_work"
            else:
                route = book.routes.pop(self._digest("route", evidence.route), None) or _Route()
                book.routes[self._digest("route", evidence.route)] = route
                while len(book.routes) > self._book_routes:
                    book.routes.popitem(last=False)
                    book.reset = True
                if progressed:
                    book.streak = route.streak = 0
                else:
                    book.streak += 1
                    route.streak += 1
                if book.streak >= PLATEAU_AT:
                    signal = "plateau"
                elif route.streak >= REPEATED_ROUTE_AT:
                    signal = "repeated_route"
            scope = self._descend(book, evidence) if evidence.kind != "excluded" else None
            complete = not book.reset and not book.saturated
            if not complete:
                signal = "unknown"
                scope = None
            elif scope and signal is None:
                signal = "region_scope"
            block: dict[str, Any] = {
                "enabled": True, "request_id": request_id, "sequence": book.sequence, "delta": delta,
                "work_advanced": advanced, "no_progress_streak": book.streak, "signal": signal,
                "tracking_complete": complete,
            }
            if book.reset:
                block["reset"] = True
            if scope:
                block["region_scope"] = scope
            self._enforce(key)
            return block

    def _descend(self, book: _Book, evidence: Evidence) -> dict[str, Any] | None:
        """질의 지역을 기록하고, 상위 마디에서 지역 마디 없이 깊어진 하강 사슬이 있으면 그 사실을 돌려준다."""
        region = evidence.region
        if region is not None and region != book.region:
            book.region, book.trees = region, {}
        listing, region = evidence.listing, book.region
        if listing is None or region is None or not listing.rows:
            return None
        tree = book.trees.setdefault(self._digest("tree", listing.op), _Tree())
        links = [self._digest("cell", link) for link in dict.fromkeys(listing.links)]
        parents = [tree.cells[fingerprint] for fingerprint in links if fingerprint not in tree.sent and fingerprint in tree.cells]
        if book.cells() < LISTING_CELL_FINGERPRINTS:
            tree.sent.update(links)
        parent = max(parents, default=None)  # 가장 깊은 행에서 이어진다.
        depth = parent[0] + 1 if parent else 0
        tree.nodes += len(listing.rows)
        states, region_rows = [], 0
        for cells in listing.rows:
            state = self._row_state(region, parent, depth, cells)
            region_rows += state[1] == _REGION and any(self._mentions(cell, region.names, region.codes) for cell in cells)
            states.append(state)
            for cell in cells:
                fingerprint = self._digest("cell", cell)
                if fingerprint in tree.cells or (book.cells() < LISTING_CELL_FINGERPRINTS
                                                 and book.fingerprints() < self._book_fingerprints):
                    tree.cells[fingerprint] = max(state, tree.cells.get(fingerprint, state))
        if parent is None or parent[1] != _ANCESTOR or region_rows or parent[2] + 1 < REGION_ABSENT_AT:
            return None
        unit, names = region.ancestors[parent[3]]
        return {"status": "unit_absent", "query_region": {"name": region.label, "unit": region.unit},
                "checked": {"depth": depth, "levels_below_nearest_unit": parent[2] + 1, "nodes": tree.nodes},
                "nearest_unit": {"unit": unit, "name": names[0]}, "next": REGION_SCOPE_NEXT}

    def _row_state(self, region: QueryRegion, parent: tuple[int, int, int, int] | None, depth: int,
                   cells: tuple[str, ...]) -> tuple[int, int, int, int]:
        if any(self._mentions(cell, region.names, region.codes) for cell in cells) or (parent and parent[1] == _REGION):
            return depth, _REGION, 0, 0
        if parent and parent[1] == _ANCESTOR:
            return depth, _ANCESTOR, parent[2] + 1, parent[3]
        for index, (_, names) in enumerate(region.ancestors):
            if any(self._mentions(cell, names, ()) for cell in cells):
                return depth, _ANCESTOR, 0, index
        return depth, 0, 0, 0

    @staticmethod
    def _mentions(cell: str, names: tuple[str, ...], codes: tuple[str, ...]) -> bool:
        text = "".join(cell.split())
        return text in codes or any(name in text for name in names)

    def _add(self, book: _Book, evidence: Evidence) -> tuple[dict[str, int], bool]:
        delta = dict.fromkeys(DELTA_KEYS, 0)
        advanced = False

        def room() -> bool:
            if book.fingerprints() >= self._book_fingerprints:
                book.saturated = True  # 더 기록하지 못한다. 이후 정체·중복은 확정하지 않는다.
                return False
            return True

        for name, items in (("new_candidates", evidence.candidates), ("new_sources_read", evidence.sources),
                            ("new_checks", evidence.checks)):
            for item in dict.fromkeys(items):
                fingerprint = self._digest(name, item)
                if fingerprint in book.seen:
                    continue
                delta[name] += 1
                if room():
                    book.seen.add(fingerprint)
        counts: dict[bytes, int] = {}
        for item in evidence.rows:
            fingerprint = self._digest("row", item)
            counts[fingerprint] = counts.get(fingerprint, 0) + 1
        for fingerprint, count in counts.items():
            known = book.rows.get(fingerprint, 0)
            if count > known:
                delta["new_rows"] += count - known
                if fingerprint in book.rows or room():
                    book.rows[fingerprint] = count
        for document, start, end in evidence.text:
            fingerprint = self._digest("text", document)
            spans, added = _merge(book.spans.get(fingerprint, []), int(start), int(end))
            if added:
                delta["new_text_chars"] += added
                if fingerprint in book.spans or room():
                    book.spans[fingerprint] = spans
        for item in dict.fromkeys(evidence.work):
            fingerprint = self._digest("work", item)
            if fingerprint not in book.seen:
                advanced = True
                if room():
                    book.seen.add(fingerprint)
        for item, value in evidence.counters:
            fingerprint = self._digest("counter", item)
            if value > book.counters.get(fingerprint, 0):
                advanced = True
                if fingerprint in book.counters or room():
                    book.counters[fingerprint] = value
        return delta, advanced


def disabled(request_id: str = "") -> dict[str, Any]:
    """추적하지 않는 호출의 응답. request_id가 없으면 질문을 가를 수 없어 상태를 합치지 않는다."""
    return {"enabled": False, "request_id": request_id or None, "sequence": None, "delta": None,
            "work_advanced": None, "no_progress_streak": None, "signal": "unknown", "tracking_complete": False}
