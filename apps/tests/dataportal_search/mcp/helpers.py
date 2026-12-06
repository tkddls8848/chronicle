"""MCP 서버 테스트가 함께 쓰는 가짜 검색 서버 연결."""

from __future__ import annotations

import httpx
import pytest

from dataportal_search.mcp import server


class RunningFilesServer:
    """시험에서는 파일 서버 프로세스를 띄우지 않는다. 파일 서버로 가는 HTTP는 가짜 전송이 받는다."""

    async def ensure(self):
        pass

    def forget(self):
        pass

    def close(self):
        pass


@pytest.fixture(autouse=True)
def isolated_dataportal(monkeypatch):
    """파일이 필요 없는 계약 검사는 메모리만 격리한다."""
    from pathlib import Path
    import tempfile

    from dataportal_search import config
    from dataportal_search.mcp.skills import registry

    absent = Path(__file__).parent / "_unused_contract_storage"
    for name in config.SETTINGS:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(absent / "config"))
    monkeypatch.setenv("APPDATA", str(absent / "config"))
    monkeypatch.setattr(registry, "USER_DIR", absent / "skills")
    monkeypatch.setattr(config, "STORAGE_DIR", absent / "storage")
    monkeypatch.setattr(config, "LOCAL_DATA_DIR", Path(tempfile.gettempdir()) / "nara-mcp-test-data")
    from dataportal_search.mcp.progress import ProgressLedger

    monkeypatch.setattr(server, "_caller", None)
    monkeypatch.setattr(server, "_progress", ProgressLedger())
    monkeypatch.setattr(server, "_files_server", RunningFilesServer())

    def blocked(*args, **kwargs):
        raise AssertionError("실제 HTTP 전송 금지")

    async def blocked_async(*args, **kwargs):
        raise AssertionError("실제 HTTP 전송 금지")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked_async)

SEARCH_URL = "http://search.test/data/search"


def use_search(monkeypatch, handler) -> None:
    """MCP 서버가 검색 서버 대신 ``handler``에 HTTP 요청을 보내게 한다."""
    monkeypatch.setenv("NARA_DATAPORTAL_SEARCH_URL", SEARCH_URL)
    monkeypatch.setattr(server, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
