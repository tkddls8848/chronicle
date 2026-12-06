"""서비스키 해석(사용자가 저장한 키를 한 번 디코드)과 로그 가림."""

from __future__ import annotations

import logging

import pytest

from dataportal_search.mcp.publicapi.service_key import RedactKey


@pytest.mark.parametrize("name", ["serviceKey", "crtfcKey", "apiKey", "authKey", "KEY", "crtfc_key"])
def test_log_redaction_hides_any_key_param(name):
    """httpx 요청 줄의 키 값은 인자 이름이 무엇이든 로그에 남지 않는다."""
    record = logging.LogRecord(
        "httpx", logging.INFO, __file__, 1, "HTTP Request: %s %s \"%s\"",
        ("GET", f"https://openapi.example.org/x?q=1&{name}=SECRET%2BKEY&pageNo=2", "HTTP/1.1 200 OK"), None,
    )

    RedactKey().filter(record)

    message = record.getMessage()
    assert "SECRET" not in message
    assert f"{name}=[redacted]" in message
    assert "q=1" in message and "pageNo=2" in message
