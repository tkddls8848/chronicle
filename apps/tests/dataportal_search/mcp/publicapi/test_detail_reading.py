"""상세 본문과 하위 목록을 함께 읽고 긴 안내문을 끝까지 확인한다."""

import asyncio
import json

import httpx

from dataportal_search.mcp import server
from tests.dataportal_search.mcp.publicapi.helpers import caller


def test_text_read_still_masks_service_keys(monkeypatch):
    secret = "private-test-service-key"
    handler = lambda request: httpx.Response(200, json={"body": {"text": "가" * 4000 + secret + " 끝"}})
    monkeypatch.setattr(server, "_caller_for", lambda ctx: caller(handler, service_key=secret))
    _, result = asyncio.run(server.create_server().call_tool("call_public_api", {
        "service_id": "openapi_new:15000001", "operation_id": "getList", "params": {"pageNo": "1"},
        "fields": ["text"], "text_offset": 4000,
    }))

    assert result["ok"] and secret not in json.dumps(result)
