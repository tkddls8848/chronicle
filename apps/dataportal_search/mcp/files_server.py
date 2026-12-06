"""MCP가 이 PC의 파일 서버(refinery 표 질의)를 띄우고 쓰는 일.

파일 받기·전처리·표 질의는 언제나 MCP와 같은 PC에서 돈다. 그래서 첫 파일 요청 때 같은 PC의 고정 주소
(``config.files_base()``)를 확인해 이미 우리 파일 서버가 떠 있으면 쓰고, 없으면 따로 떨어진 프로세스로 띄운다.

- 서버 코드를 import하지 않는다. ``python -m dataportal_search.server.files``를 프로세스로만 부른다(HTTP 계약만).
- 서버는 여러 MCP가 함께 쓴다. 이 MCP는 서버를 죽이지 않는다(자기가 띄운 것도). 대신 주기적으로 생존 신호를
  보내고(`HEARTBEAT_SECONDS`), 정상 종료하면 떠남을 알린다. 붙어 있는 MCP와 진행 중 요청이 없어지면 서버가 스스로 내려간다.
  그래서 띄운 MCP가 먼저 끝나도 다른 MCP가 신호를 보내는 동안 서버는 산다. 표준 출력은 MCP의 통신 채널이라 물려주지 않는다.
- 서버가 내려간 뒤의 요청은 연결 실패를 신호로 다시 띄운다(`forget` 뒤 `ensure`).
- 확인한 환경은 Windows 11이다. 다른 OS의 분리 실행(`start_new_session`)은 코드만 있다.
"""

from __future__ import annotations

import asyncio
import atexit
import os
import subprocess
import sys
import tempfile
import time
import uuid
from typing import Any, Callable

import httpx

from .. import config

SERVICE = "dataportal-files"
STARTUP_SECONDS = 60.0
PROBE_TIMEOUT = 2.0
STOP_SECONDS = 5.0
# 생존 신호 주기. 서버(`server/presence.py`)는 이 3.5배(35초) 동안 신호가 없으면 이 MCP가 떠난 것으로 본다. 서버 코드를
# import하지 않으므로 값을 각자 갖는다.
HEARTBEAT_SECONDS = 10.0
CLIENT_PATH = "/clients"
# 파일 서버가 시작에 실패했을 때 오류 문구에 싣는 표준 오류의 뒷부분 길이.
LOG_TAIL_CHARS = 800


class FilesServerUnavailable(RuntimeError):
    """파일 서버를 쓸 수 없다(띄우지 못했거나 그 포트를 다른 프로그램이 쓴다)."""


def command() -> list[str]:
    return [sys.executable, "-m", "dataportal_search.server.files", "--spawned"]


def spawn_environment() -> dict[str, str]:
    env = dict(os.environ)
    # python -P(안전 경로)로 MCP를 띄워도 자식이 서비스 패키지를 찾게 한다.
    env["PYTHONPATH"] = os.pathsep.join(part for part in (str(config.APPS_DIR), env.get("PYTHONPATH", "")) if part)
    env["PYTHONUTF8"] = "1"
    return env


class FilesServer:
    def __init__(self, *, popen: Callable[..., Any] = subprocess.Popen,
                 client_factory: Callable[[], httpx.AsyncClient] | None = None) -> None:
        self._popen = popen
        self._client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=PROBE_TIMEOUT))
        self._process: Any = None
        self._log: Any = None
        self._verified = False
        self._pending: asyncio.Future | None = None
        self._registered = False
        self._client_id = uuid.uuid4().hex
        self._beating: asyncio.Task | None = None

    def forget(self) -> None:
        """연결이 끊겼다. 다음 `ensure`가 다시 확인하고 필요하면 띄운다."""
        self._verified = False

    async def ensure(self) -> None:
        if self._verified:
            return
        pending = self._pending
        if pending is None or pending.done():
            pending = self._pending = asyncio.ensure_future(self._start())
        # 기다리던 호출 하나가 취소돼도 기동 자체는 이어 간다.
        await asyncio.shield(pending)

    async def _probe(self) -> str:
        """``ours``(우리 파일 서버), ``absent``(아무도 안 듣는다), ``foreign``(다른 프로그램이 그 포트를 쓴다)."""
        try:
            async with self._client_factory() as client:
                response = await client.get(f"{config.files_base()}/health")
        except httpx.HTTPError:
            return "absent"
        try:
            body = response.json()
        except ValueError:
            return "foreign"
        return "ours" if isinstance(body, dict) and body.get("ok") is True and body.get("service") == SERVICE else "foreign"

    def _foreign(self) -> FilesServerUnavailable:
        host, port = config.files_bind()
        return FilesServerUnavailable(
            f"파일 서버 주소({host}:{port})를 다른 프로그램이 쓰고 있어 표 질의를 할 수 없습니다. "
            "그 프로그램을 끝낸 뒤 다시 부르세요.")

    async def _start(self) -> None:
        state = await self._probe()
        if state == "ours":
            await self._attach()
            return
        if state == "foreign":
            raise self._foreign()
        self._spawn()
        deadline = time.monotonic() + STARTUP_SECONDS
        while True:
            await asyncio.sleep(0.25)
            state = await self._probe()
            if state == "ours":
                self._release()
                await self._attach()
                return
            if state == "foreign":
                self._stop()
                raise self._foreign()
            if self._process.poll() is not None:
                # 동시에 시작한 다른 MCP의 서버가 그 포트를 먼저 잡았다면 우리 것은 실패해도 쓸 수 있다.
                if await self._probe() == "ours":
                    self._discard()
                    await self._attach()
                    return
                detail = self._log_tail()
                code = self._process.returncode
                self._discard()
                raise FilesServerUnavailable(
                    f"파일 서버가 시작 중에 종료됐습니다(코드 {code}). 필요한 패키지(duckdb·openpyxl)가 이 파이썬에 설치됐는지 확인하세요."
                    + (f" 표준 오류: {detail}" if detail else ""))
            if time.monotonic() > deadline:
                self._stop()
                raise FilesServerUnavailable(f"파일 서버가 {STARTUP_SECONDS:.0f}초 안에 응답하지 않아 내렸습니다.")

    async def _attach(self) -> None:
        """서버를 쓸 수 있게 됐다. 생존 신호를 보내기 시작하고 종료 때 떠남을 알리도록 해 둔다."""
        self._verified = True
        if not self._registered:
            self._registered = True
            atexit.register(self.close)
        await self._beat()  # 첫 신호를 먼저 보낸다. 그래야 서버가 "붙은 MCP가 있었다"고 알고 나중에 내려갈 수 있다.
        if self._beating is None or self._beating.done():
            self._beating = asyncio.ensure_future(self._beat_forever())

    async def _beat(self) -> None:
        try:
            async with self._client_factory() as client:
                await client.post(f"{config.files_base()}{CLIENT_PATH}/{self._client_id}")
        except httpx.HTTPError:
            # 서버가 내려갔다. 다음 파일 요청이 다시 확인해 띄운다.
            self._verified = False

    async def _beat_forever(self) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            await self._beat()

    def _spawn(self) -> None:
        self._discard()
        self._log = tempfile.TemporaryFile()
        # MCP가 끝나거나 그 프로세스 묶음(작업 객체·세션)이 정리돼도 다른 MCP가 쓰는 서버는 남아야 하므로 떼어서 띄운다.
        if os.name == "nt":
            detach: dict[str, Any] = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
                                      | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)}
        else:
            detach = {"start_new_session": True}
        try:
            self._process = self._start_process(detach)
        except OSError as exc:
            self._discard()
            raise FilesServerUnavailable(f"파일 서버를 시작하지 못했습니다: {exc}") from exc

    def _start_process(self, detach: dict[str, Any]) -> Any:
        def launch(extra: dict[str, Any]) -> Any:
            return self._popen(command(), cwd=str(config.APPS_DIR), env=spawn_environment(), stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=self._log, **extra)
        try:
            return launch(detach)
        except OSError:
            if os.name != "nt":
                raise
            # 작업 객체가 분리를 허용하지 않으면 분리 없이 띄운다(그 MCP의 묶음이 정리될 때 서버도 함께 내려갈 수 있다).
            return launch({"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP})

    def _log_tail(self) -> str:
        if self._log is None:
            return ""
        try:
            self._log.flush()
            self._log.seek(0)
            return self._log.read().decode("utf-8", "replace").strip()[-LOG_TAIL_CHARS:]
        except (OSError, ValueError):
            return ""

    def _discard(self) -> None:
        """끝난(또는 버릴) 프로세스의 자원만 정리한다. 살아 있는 프로세스는 `_stop`이 내린다."""
        self._process = None
        log, self._log = self._log, None
        if log is not None:
            log.close()

    def _release(self) -> None:
        """기동에 성공했다. 서버는 이제 여러 MCP의 것이라 이 MCP는 프로세스를 붙들지 않는다."""
        self._discard()

    def _stop(self) -> None:
        """기동 실패 때만 쓴다. 다른 프로그램의 포트이거나 응답이 없는 우리 자식을 치운다."""
        process = self._process
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=STOP_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        self._discard()

    def close(self) -> None:
        """MCP를 끝낼 때 떠남을 알린다. 서버는 내리지 않는다. 남은 MCP가 없으면 서버가 스스로 내려간다."""
        self._verified = False
        if self._beating is not None:
            self._beating.cancel()
        if not self._registered:
            return
        try:
            httpx.delete(f"{config.files_base()}{CLIENT_PATH}/{self._client_id}", timeout=PROBE_TIMEOUT)
        except httpx.HTTPError:
            pass
