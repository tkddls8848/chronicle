"""서비스키 저장 명령(`python -m dataportal_search.mcp.key`). 키는 대화형 터미널에서만 받고 어디에도 찍지 않는다."""

from __future__ import annotations

import pytest

from dataportal_search import config
from dataportal_search.mcp import key


def interactive(monkeypatch, value: bool) -> None:
    monkeypatch.setattr(key, "_interactive", lambda: value)


def test_set_refuses_without_a_terminal(monkeypatch):
    """모델이 셸로 키를 흘려 넣는 길을 막는다."""
    interactive(monkeypatch, False)
    monkeypatch.setattr(key.getpass, "getpass", lambda _prompt: pytest.fail("키를 물었다"))

    assert key.main(["set"]) == 2
    assert config.read_service_key() == ""


def test_set_stores_the_key_without_printing_it(monkeypatch, capsys):
    interactive(monkeypatch, True)
    monkeypatch.setattr(key.getpass, "getpass", lambda _prompt: "SECRET%2BKEY")

    assert key.main(["set"]) == 0
    assert config.read_service_key() == "SECRET%2BKEY"
    assert "SECRET" not in capsys.readouterr().out


def test_set_keeps_the_old_key_unless_confirmed(monkeypatch):
    config.store_service_key("OLD")
    interactive(monkeypatch, True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "")
    monkeypatch.setattr(key.getpass, "getpass", lambda _prompt: pytest.fail("키를 물었다"))

    assert key.main(["set"]) == 1
    assert config.read_service_key() == "OLD"


def test_status_and_delete_never_print_the_key(capsys):
    assert key.main(["status"]) == 1
    config.store_service_key("SECRET")

    assert key.main(["status"]) == 0
    assert key.main(["delete"]) == 0
    assert key.main(["delete"]) == 1
    assert "SECRET" not in capsys.readouterr().out
    assert config.read_service_key() == ""
