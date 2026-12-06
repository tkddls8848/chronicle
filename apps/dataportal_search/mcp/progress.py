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


@dataclass
class _Route:
    streak: int = 0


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

    def cost(self) -> int:
        return (_BOOK_BYTES + _FINGERPRINT_BYTES * (len(self.seen) + len(self.rows) + len(self.counters))
                + _INTERVAL_BYTES * sum(len(spans) for spans in self.spans.values()) + _ROUTE_BYTES * len(self.routes))

    def fingerprints(self) -> int:
        return len(self.seen) + len(self.rows) + len(self.counters) + sum(len(spans) for spans in self.spans.values())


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
            complete = not book.reset and not book.saturated
            if not complete:
                signal = "unknown"
            block: dict[str, Any] = {
                "enabled": True, "request_id": request_id, "sequence": book.sequence, "delta": delta,
                "work_advanced": advanced, "no_progress_streak": book.streak, "signal": signal,
                "tracking_complete": complete,
            }
            if book.reset:
                block["reset"] = True
            self._enforce(key)
            return block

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
