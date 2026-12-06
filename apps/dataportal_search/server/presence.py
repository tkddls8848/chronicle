"""파일 서버(:8011)를 쓰는 MCP의 생존 신호를 모으고, 아무도 안 남으면 내려갈 때를 알려 준다.

파일 서버는 한 PC에 하나이고 여러 MCP가 함께 쓴다. 그래서 띄운 MCP가 끝났다고 내려가지 않는다.
각 MCP는 자기 ID로 주기적으로 신호(heartbeat)를 보내고, 정상 종료하면 떠남을 알린다. 강제로 죽으면 신호가
끊기고 `TIMEOUT_SECONDS`가 지나면 떠난 것으로 본다. 진행 중인 요청(prepare 등)이 있으면 내려가지 않는다.
한 번도 신호를 받지 못한 서버(터미널에서 직접 띄운 것)는 자동으로 내려가지 않는다.
다만 MCP가 띄운 서버(`--spawned`)는 기동 뒤 `TIMEOUT_SECONDS` 안에 첫 신호가 없으면(띄운 MCP가 그새 죽은 경우) 내려간다.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

# MCP가 신호를 보내는 주기와, 그 3.5배인 "떠났다고 보는" 침묵 시간.
HEARTBEAT_SECONDS = 10.0
TIMEOUT_SECONDS = 35.0
CLIENT_PATH = "/clients"


class Presence:
    def __init__(self, clock: Callable[[], float] = time.monotonic, spawned: bool = False) -> None:
        self._clock = clock
        self._spawned = spawned
        self._born = clock()
        self._lock = threading.Lock()
        self._clients: dict[str, float] = {}
        self._busy = 0
        self._seen_any = False

    def beat(self, client_id: str) -> None:
        with self._lock:
            self._clients[client_id] = self._clock()
            self._seen_any = True

    def leave(self, client_id: str) -> None:
        with self._lock:
            self._clients.pop(client_id, None)

    def request_started(self) -> None:
        with self._lock:
            self._busy += 1

    def request_finished(self) -> None:
        with self._lock:
            self._busy -= 1

    def idle(self) -> bool:
        """신호가 있던 서버에서 붙은 MCP도 진행 중 요청도 없으면 True."""
        with self._lock:
            now = self._clock()
            for client_id in [key for key, at in self._clients.items() if now - at > TIMEOUT_SECONDS]:
                del self._clients[client_id]
            if not self._seen_any:
                return self._spawned and self._busy == 0 and now - self._born > TIMEOUT_SECONDS
            return not self._clients and self._busy == 0


class InFlight:
    """처리 중인 요청 수를 센다(생존 신호 경로는 제외). 순수 ASGI라 응답 스트림을 건드리지 않는다."""

    def __init__(self, app, presence: Presence) -> None:
        self._app = app
        self._presence = presence

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].startswith(CLIENT_PATH):
            await self._app(scope, receive, send)
            return
        self._presence.request_started()
        try:
            await self._app(scope, receive, send)
        finally:
            self._presence.request_finished()
