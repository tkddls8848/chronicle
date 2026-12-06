"""dataportal 설정 한 곳: 검색 서버 바인딩, MCP transport·모드, 서비스키 저장."""

import os
import stat
from pathlib import Path

import pytest

from dataportal_search import config


def test_persistent_defaults_are_under_shared_storage(monkeypatch):
    # autouse fixture는 STORAGE_DIR를 격리하므로 export의 import 시 기본값에서 검증한다.
    root = config.PROJECT_ROOT / "api_storage" / "dataportal"
    assert config.LOCAL_DATA_DIR == root / "data"
    assert config.result_export_dir() == root / "data" / "exports"
    monkeypatch.setattr(config, "STORAGE_DIR", root)
    assert config.experience_dir() == root / "experience"
    assert config.seoul_budget_dir() == root / "seoul_openapi"


def test_data_root_environment_moves_the_persistent_folder(tmp_path):
    """`NARA_DATA_ROOT`는 api_storage 자리를 저장소 밖으로 옮긴다. import 시점에 읽으므로 새 프로세스로 본다."""
    import subprocess
    import sys

    apps = Path(config.__file__).resolve().parents[1]
    script = "from dataportal_search import config; print(config.STORAGE_DIR)"
    env = {**os.environ, "NARA_DATA_ROOT": str(tmp_path / "data"), "PYTHONPATH": str(apps), "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run([sys.executable, "-c", script], env=env, cwd=apps, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()) == tmp_path / "data" / "dataportal"


def test_experience_directory_environment_override(monkeypatch, tmp_path):
    selected = tmp_path / "observations"
    monkeypatch.setenv("NARA_DATAPORTAL_EXPERIENCE_DIR", str(selected))
    assert config.experience_dir() == selected
    monkeypatch.setenv("NARA_DATAPORTAL_EXPERIENCE_DIR", "~/observations")
    assert config.experience_dir() == Path("~/observations").expanduser()


def test_progress_tracking_is_on_by_default_and_can_be_switched_off(monkeypatch):
    assert config.progress_enabled() is True
    monkeypatch.setenv("NARA_DATAPORTAL_PROGRESS", "0")
    assert config.progress_enabled() is False


# --- 검색 서버 바인딩 --------------------------------------------------------


def test_server_bind_defaults_to_loopback():
    assert config.server_bind() == ("127.0.0.1", 8010)


def test_server_bind_refuses_a_non_loopback_host(monkeypatch):
    """검색 서버에는 재배포 필터가 없다. 바깥에 열면 안 된다."""
    monkeypatch.setenv("NARA_DATAPORTAL_SERVER_HOST", "0.0.0.0")
    with pytest.raises(ValueError, match="loopback"):
        config.server_bind()


# --- 파일 서버(refinery) 주소 -------------------------------------------------
# 파일 받기·표 질의는 언제나 이 PC의 고정 주소다. 검색 주소나 서버 설정으로 옮기지 못한다.


@pytest.mark.parametrize("env", [
    {},
    {"NARA_DATAPORTAL_SEARCH_URL": "https://central.example.test/data/search"},
    {"NARA_DATAPORTAL_SEARCH_URL": "http://127.0.0.1:9999/other/path"},
    {"NARA_DATAPORTAL_SERVER_PORT": "9010", "NARA_DATAPORTAL_SERVER_HOST": "localhost"},
    {"NARA_DATAPORTAL_FILES_URL": "http://elsewhere.test/data/files", "NARA_DATAPORTAL_FILES_PORT": "9999"},
], ids=["default", "central_search", "odd_search_path", "moved_search_server", "files_envs_do_not_exist"])
def test_files_address_is_local_and_fixed_whatever_the_search_settings(monkeypatch, env):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert config.files_url() == "http://127.0.0.1:8011/data/files"
    assert config.files_bind() == ("127.0.0.1", 8011)
    assert not [name for name in config.SETTINGS if "FILES" in name]


# --- MCP transport ----------------------------------------------------------
# 주소로 붙는 클라이언트는 streamable-http를 쓴다. 기본은 stdio로 두어 MCP
# 클라이언트가 자식 프로세스로 띄우는 경로를 깨지 않는다.


def test_stdio_carries_no_network_binding(monkeypatch):
    """stdio는 포트를 열지 않는다. host/port를 줘도 무시한다."""
    monkeypatch.setenv("NARA_MCP_TRANSPORT", "stdio")
    monkeypatch.setenv("NARA_MCP_HOST", "0.0.0.0")
    monkeypatch.setenv("NARA_MCP_PORT", "9999")

    assert config.mcp_transport_settings() == ("stdio", {})


def test_http_transport_defaults_to_loopback(monkeypatch):
    """실수로 공개되지 않도록 기본 바인딩은 loopback이다."""
    monkeypatch.setenv("NARA_MCP_TRANSPORT", "streamable-http")

    assert config.mcp_transport_settings() == ("streamable-http", {"host": "127.0.0.1", "port": 8030})


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.0.10", "example.com"])
def test_mcp_refuses_a_non_loopback_binding(monkeypatch, host):
    """MCP는 저장한 내 키로 조회한다. 밖으로 열면 남이 내 키로 부른다."""
    monkeypatch.setenv("NARA_MCP_TRANSPORT", "streamable-http")
    monkeypatch.setenv("NARA_MCP_HOST", host)

    with pytest.raises(ValueError, match="loopback"):
        config.mcp_transport_settings()


# --- 서비스키 저장 -----------------------------------------------------------


def test_service_key_is_stored_owner_only_and_read_back():
    path = config.store_service_key("  my%2Bkey  ")

    assert config.read_service_key() == "my%2Bkey"
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert not [p for p in path.parent.iterdir() if p.name.endswith(".tmp")]


def test_key_lives_in_the_user_config_folder_not_the_repository(tmp_path, monkeypatch):
    # 저장소 안에 둔 --basetemp에서도 사용자 설정과 프로젝트 경계를 따로 검증한다.
    monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path / "project")
    assert config.key_path() == tmp_path / "config" / "nara" / "dataportal" / "service_key"
    assert config.PROJECT_ROOT not in config.key_path().parents


def test_environment_key_is_not_used(monkeypatch):
    """환경변수(저장소 `.env`를 읽은 다른 프로세스 포함)에 키가 있어도 읽지 않는다. 각자 자기 키를 저장한다."""
    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", "OWNER-KEY")

    assert config.read_service_key() == ""
