"""``python -m dataportal_search.server.files`` — 이 PC의 파일 서버(refinery 표 질의)를 띄운다.

주소는 ``config.files_bind()``의 loopback 고정값이다. 보통 직접 띄우지 않는다. MCP가 첫 파일 요청에 띄우고,
여러 MCP가 하나를 함께 쓴다. MCP들이 보내던 생존 신호가 모두 끊기거나 떠남을 알렸고 진행 중인 요청도
없으면 스스로 내려간다(`presence.py`). 신호를 한 번도 받지 못한 서버(터미널에서 직접 띄운 것)는 Ctrl+C까지 계속 돈다.
MCP는 ``--spawned``를 붙여 띄운다. 그 서버는 35초 안에 첫 신호가 없으면(띄운 MCP가 죽은 경우) 내려간다.

이 서버는 검색 색인이나 저장 문서 폴더를 읽지 않는다. 받을 파일 주소는 요청이 싣고 온다.
"""

from __future__ import annotations

import sys
import threading
import time

import uvicorn

from ..config import files_bind
from .app import FILES_PREFIX, create_files_app
from .presence import Presence

CHECK_SECONDS = 2.0


def _exit_when_idle(server: uvicorn.Server, presence: Presence) -> None:
    while True:
        time.sleep(CHECK_SECONDS)
        if server.should_exit:
            return
        if presence.idle():
            server.should_exit = True
            return


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:] if argv is None else argv
    unknown = [arg for arg in args if arg != "--spawned"]
    if unknown:
        raise SystemExit(f"알 수 없는 인자: {' '.join(unknown)}. 쓸 수 있는 것은 --spawned 하나입니다.")
    host, port = files_bind()
    presence = Presence(spawned="--spawned" in args)
    server = uvicorn.Server(uvicorn.Config(create_files_app(presence=presence), host=host, port=port, log_level="warning"))
    threading.Thread(target=_exit_when_idle, args=(server, presence), daemon=True, name="exit-when-idle").start()
    print(f"dataportal 파일 서버: http://{host}:{port}{FILES_PREFIX}", flush=True)
    server.run()


if __name__ == "__main__":
    main()
