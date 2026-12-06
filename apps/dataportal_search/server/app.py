"""dataportal 서버 앱의 조립점. 서버가 둘이다.

검색 서버(:8010, ``python -m dataportal_search.server``)는 Search 모듈만 `/data/search/` 아래에 읽기 경로로 낸다
(검색·상세·관계·목록·상태). 색인을 다시 만드는 `/build`는 내지 않는다. 색인을 다시 만들면 이 서버를
재시작해야 새 색인을 읽는다. 검색을 중앙에 둘 때는 이 서버가 그 자리에 선다.

파일 서버(:8011, ``python -m dataportal_search.server.files``)는 refinery 질의 컴포넌트만 `/data/files/` 아래에
허용 목록으로 낸다(로컬 표 목록·질의·상태와 요청이 실어 온 포털 파일을 받는 prepare). refinery는 언제나
MCP와 같은 PC에서 돈다. 그래서 MCP가 첫 파일 요청에 따로 떨어진 프로세스로 띄우며, 색인이나 저장 문서를 읽지 않는다.
여러 MCP가 하나를 함께 쓰고, 붙어 있는 MCP(생존 신호)와 진행 중 요청이 없어지면 스스로 내려간다(`presence.py`).

두 모듈에 경로가 새로 생겨도 여기에 적기 전에는 나가지 않는다.

둘 다 재배포 필터가 없다. 그래서 loopback에만 연다(`config.server_bind`가 거부하고 파일 서버는 주소가 고정이다).
"""

from __future__ import annotations

import importlib
import sys
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute

from ..config import FILES_PATH, PROJECT_ROOT, SEARCH_PATH
from .presence import CLIENT_PATH, InFlight, Presence

SEARCH_PREFIX = SEARCH_PATH
FILES_PREFIX = FILES_PATH
# 검색 모듈에서 내보내는 읽기 경로. 여기 없는 경로(색인을 고치는 `/build` 등)는 내지 않는다.
READ_PATHS = {"/health", "/search", "/services/{service_id:path}", "/relations", "/catalog"}
# refinery 질의 컴포넌트가 내는 읽기 경로. 질의는 JSON 본문이라 POST지만 상태를 바꾸지 않는다.
FILE_READ_PATHS = {"/health", "/services/{service_id}/tables", "/services/{service_id}/tables/{table}/query"}
# 요청이 실어 온 포털 파일 주소만 한도 안에서 받는 유일한 캐시 쓰기 경로.
FILE_PATHS = FILE_READ_PATHS | {"/services/{service_id}/prepare"}
FILES_SERVICE = "dataportal-files"


def _import_component(module: str) -> FastAPI:
    """모듈의 공개 조립 함수만 부른다. 내부 함수·색인·저장 파일에는 닿지 않는다."""
    root = str(PROJECT_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    return importlib.import_module(module).create_component()


def load_search_component() -> FastAPI:
    return _import_component("modules.searcher.backend.component")


def load_files_component() -> FastAPI:
    return _import_component("modules.refinery.component")


def read_only(component: FastAPI, paths: set[str] = READ_PATHS) -> FastAPI:
    component.router.routes[:] = [
        route for route in component.router.routes
        if isinstance(route, APIRoute) and route.path in paths
    ]
    return component


def create_app(search: Any = None) -> FastAPI:
    """검색 서버. 검색 모듈의 읽기 경로만 `/data/search`에 올린다."""
    search = read_only(search if search is not None else load_search_component())

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with search.router.lifespan_context(search):
            yield

    application = FastAPI(
        title="dataportal search", lifespan=lifespan,
        openapi_url=None, docs_url=None, redoc_url=None,
    )

    @application.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "service": "dataportal-search", "search": SEARCH_PREFIX}

    application.mount(SEARCH_PREFIX, search)
    return application


def create_files_app(files: Any = None, presence: Presence | None = None) -> FastAPI:
    """파일 서버. refinery 질의 컴포넌트의 허용 경로만 `/data/files`에 올린다.

    `/clients/{id}`는 이 서버를 쓰는 MCP의 생존 신호(POST)와 떠남 알림(DELETE)이다(상태는 `presence`).
    """
    files = read_only(files if files is not None else load_files_component(), FILE_PATHS)
    presence = presence if presence is not None else Presence()
    application = FastAPI(title="dataportal files", openapi_url=None, docs_url=None, redoc_url=None)
    application.state.presence = presence
    application.add_middleware(InFlight, presence=presence)

    @application.post(CLIENT_PATH + "/{client_id}")
    def client_beat(client_id: str) -> dict[str, Any]:
        presence.beat(client_id)
        return {"ok": True}

    @application.delete(CLIENT_PATH + "/{client_id}")
    def client_leave(client_id: str) -> dict[str, Any]:
        presence.leave(client_id)
        return {"ok": True}

    @application.get("/health")
    def health() -> dict[str, Any]:
        # MCP가 이 포트의 주인이 파일 서버인지 가르는 표지다(`service`).
        return {"ok": True, "service": FILES_SERVICE, "files": FILES_PREFIX}

    application.mount(FILES_PREFIX, files)
    return application
