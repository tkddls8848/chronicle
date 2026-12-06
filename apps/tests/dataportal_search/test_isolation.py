"""dataportal_search: 상대 서비스(dataportal_action) 소스가 없는 저장소에서 기동과 테스트 수집을 확인한다.

서비스마다 자기 파일을 갖는다(공개판과 개발판이 따로 갈라질 수 있어 일부러 복제했다).
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap

import pytest

APPS = Path(__file__).resolve().parents[2]
SERVICE = "dataportal_search"
OTHER = "dataportal_action"


@pytest.fixture
def isolated_service(tmp_path):
    service = SERVICE
    (tmp_path / ".nara-root").touch()
    apps = tmp_path / "apps"
    shutil.copytree(
        APPS / service, apps / service,
        ignore=shutil.ignore_patterns("venv", ".venv", "__pycache__"),
    )
    shutil.copytree(APPS / "tests" / service, apps / "tests" / service)
    (apps / "tests" / "test_unrelated.py").write_text(
        "raise AssertionError('다른 테스트를 수집했습니다')\n", encoding="utf-8",
    )
    shutil.copyfile(APPS / "pytest.ini", apps / "pytest.ini")
    if (APPS / "tests" / "conftest.py").exists():
        shutil.copyfile(APPS / "tests" / "conftest.py", apps / "tests" / "conftest.py")
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("NARA_", "DATAPORTAL_ACTION_", "PYTEST_"))
           and key != "DATA_GO_KR_SERVICE_KEY"}
    env.update(PYTHONPATH=str(apps), PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8",
               PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    env.update(APPDATA=str(tmp_path / "config"), XDG_CONFIG_HOME=str(tmp_path / "config"))
    env.update({f"DATAPORTAL_ACTION_ENABLE_{flag}": "0" for flag in (
        "CIVIC_TASKS", "ENLISTER", "REFRESHER", "DATA_EXECUTION", "STATIC_PUBLISH",
    )})
    return service, apps, env


def run_isolated(apps, env, script):
    script = ("from importlib.util import find_spec\n"
              f"assert find_spec('{OTHER}') is None\n" + textwrap.dedent(script))
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=apps, env=env,
        capture_output=True, text=True, encoding="utf-8", timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_collect_tests_without_the_other_service(isolated_service):
    service, apps, env = isolated_service
    # 공통 초기화의 상대 패키지 import와 서비스 밖 테스트 수집을 함께 막는다.
    run_isolated(apps, env, f"""
        import pytest
        raise SystemExit(pytest.main([
            '--collect-only', '-qq', '-p', 'no:cacheprovider',
            '-c', '{service}/pytest.ini',
            'tests/{service}',
        ]))
    """)


def test_start_server_and_mcp_without_the_other_service(isolated_service):
    _, apps, env = isolated_service
    script = """
        import asyncio
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from dataportal_search.server.app import create_app, create_files_app
        from dataportal_search.mcp.server import create_server
        application = create_app(search=FastAPI())
        with TestClient(create_files_app(files=FastAPI())) as files_client:
            assert files_client.get('/health').json()['ok'] is True
        expected = 13
        with TestClient(application) as client:
            assert client.get('/health').json()['ok'] is True
        assert len(asyncio.run(create_server().list_tools())) == expected
    """
    run_isolated(apps, env, script)
