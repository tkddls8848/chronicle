"""dataportal 테스트가 개발자의 실제 서비스키·스킬 폴더·프로세스 환경을 건드리지 않게 막는다.

`config.load_settings()`는 ``NARA_*`` 기본값을 `os.environ`에 `setdefault`로 채운다. 그대로 두면
한 테스트가 부른 값이 세션 끝까지 남는다. 서비스키는 사용자 설정 폴더에서 읽고
`default_registry()`는 실제 `api_storage/dataportal/skills`를 읽는다. 그래서 테스트마다
키 파일 위치와 사용자 스킬 폴더를 빈 임시 폴더로 바꾸고, 그 환경변수를 비운 채 시작해
끝나면 원래대로 되돌린다. MCP 서버의 모듈 전역 조회기도 테스트마다 새로 둔다.
"""

from __future__ import annotations

import pytest

from dataportal_search import config
from dataportal_search.mcp import server
from dataportal_search.mcp.progress import ProgressLedger
from dataportal_search.mcp.skills import registry
from tests.dataportal_search.mcp.helpers import RunningFilesServer

ISOLATED_ENV = (*config.SETTINGS, *config.AGENCY_KEY_ENV)


@pytest.fixture(autouse=True)
def isolated_dataportal(monkeypatch, tmp_path):
    # 루트 경로 계약은 유지하고 기관키 .env 읽기만 테스트별로 격리한다.
    monkeypatch.setattr(config, "AGENCY_ENV_PATH", tmp_path / ".env")
    for name in ISOLATED_ENV:
        # setenv가 원래 값(없음 포함)을 기록하므로 load_settings가 테스트 중에 채운 값도 끝나면 지워진다.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    # 키 파일은 사용자 설정 폴더 아래다. Windows는 APPDATA, 그 밖은 XDG_CONFIG_HOME을 본다.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "config"))
    monkeypatch.setattr(registry, "USER_DIR", tmp_path / "user-skills")
    # 장부·경험 같은 영속 자료도 실제 api_storage가 아니라 임시 폴더에 둔다.
    monkeypatch.setattr(config, "STORAGE_DIR", tmp_path / "storage")
    monkeypatch.setattr(server, "_caller", None)
    monkeypatch.setattr(server, "_progress", ProgressLedger())
    # 파일 서버는 MCP가 하위 프로세스로 띄운다. 시험은 그 프로세스를 띄우지 않고 가짜 전송으로 대신한다.
    monkeypatch.setattr(server, "_files_server", RunningFilesServer())
