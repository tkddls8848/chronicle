"""``python -m dataportal_search.server`` — 검색 전용 서버를 띄운다."""

from __future__ import annotations

import sys

import uvicorn

from .app import SEARCH_PREFIX, create_app
from ..config import server_bind as bind


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    host, port = bind()
    print(f"dataportal 검색 서버: http://{host}:{port}{SEARCH_PREFIX}", flush=True)
    uvicorn.run(create_app(), host=host, port=port)


main()
