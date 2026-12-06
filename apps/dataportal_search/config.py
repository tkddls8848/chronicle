"""dataportal 서비스에서 검색 서버와 MCP가 함께 쓰는 설정 한 곳.

검색 서버가 열 포트와 MCP가 붙을 검색 주소는 같은 사실이다. 그래서 여기 한 곳에 두고,
검색 주소는 따로 정하지 않으면 서버 포트에서 만든다. 파일 서버(refinery)의 주소는 설정이 아니라
상수다(``FILES_HOST``·``FILES_PORT``).

이 서비스는 ``dataportal_action`` 서비스를 import하지 않는다. 저장소 루트 탐색도 그쪽에서 빌려
오지 않고 여기에 따로 둔다. 같은 일을 하지만 의도한 복제다. 공유하면 한 서비스의 설정을
고칠 때마다 다른 서비스가 따라 멈춘다. 복제본은 갈라져도 된다.

- 서비스키는 저장소 `.env`가 아니라 **사용자마다 자기 설정 폴더**에 저장한다
  (``python -m dataportal_search.mcp.key set``). 저장소를 받은 사람이 각자 자기 키를 넣고, 저장소
  주인의 키가 남의 조회에 쓰이는 길을 만들지 않는다.
- 기관키는 보호 저장소를 먼저 읽고, 없으면 아래 허용 표의 정확한 호스트·인자에만 프로세스 환경,
  루트 `.env` 순으로 읽는다.
- 운영 설정(``NARA_*``)은 프로세스 환경(MCP 클라이언트 등록의 ``env``)에서만 받는다.
- 검색 서버는 loopback에만 연다. 검색 서버에는 재배포 필터가 없어서 바깥에 열면 안 된다.
  MCP도 loopback에만 연다. 내 키로 남이 조회하게 된다.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
from pathlib import Path
from typing import Any

SERVICE_DIR = Path(__file__).resolve().parent
APPS_DIR = SERVICE_DIR.parent
# FastMCP가 지원하는 값. `sse`는 구형이라 쓰지 않는다.
SUPPORTED_TRANSPORTS = ("stdio", "streamable-http")
RESPONSE_CACHE_TTL_SECONDS = 300
RESPONSE_CACHE_MAX_BYTES = 4 * 1024 * 1024
AGENCY_DOCUMENT_MAX_BYTES = 40 * 1024 * 1024
AGENCY_DOCUMENT_UNPACKED_BYTES = 128 * 1024 * 1024
AGENCY_PDF_CACHE_BYTES = 80 * 1024 * 1024
AGENCY_PDF_RANGE_PAGES = 10
# 쪽 파싱이 진행 중일 때 호출이 요청 쪽의 완료를 기다리는 상한(초)
AGENCY_PDF_WAIT_SECONDS = 3.0
# 사용자 지정 인증값 결속(2026-11-26). 이 표 밖의 이름·호스트·인자는 읽지 않는다.
AGENCY_KEY_ENV = {"GG_OPENAPI_KEY": ("openapi.gg.go.kr", "KEY")}
LAW_SEARCH_URL = "https://www.law.go.kr/DRF/lawSearch.do"
LAW_SEARCH_MAX_BYTES = 2 * 1024 * 1024
LAW_SERVICE_URL = "https://www.law.go.kr/DRF/lawService.do"
LAW_BODY_MAX_BYTES = 8 * 1024 * 1024
LAW_BODY_CACHE_ENTRIES = 8
LAW_BODY_CACHE_MAX_BYTES = 32 * 1024 * 1024
LAW_BODY_CACHE_TTL_SECONDS = 300

SETTINGS = {
    "NARA_DATAPORTAL_SEOUL_OPENAPI": "0",
    "NARA_DATAPORTAL_SEOUL_DAILY_REQUESTS": "1000",
    "NARA_DATAPORTAL_EXPERIENCE_DIR": "",
    "NARA_DATAPORTAL_DETAIL_ITEMS": "1",
    # 질문 단위 진행 신호(summary.progress). 0이면 추적하지 않고 응답에 enabled=false만 싣는다.
    "NARA_DATAPORTAL_PROGRESS": "1",
    # 실행 서버(별도 개발판)를 함께 쓸 때만 1. 꺼져 있으면 requires에 그 서버가 든 스킬을 등록하지 않는다.
    "NARA_DATAPORTAL_ACTION_ENABLED": "0",
    # 검색 서버 바인딩. loopback이 기본이다. 밖에서 받는 것은 그 앞의 MCP다.
    "NARA_DATAPORTAL_SERVER_HOST": "127.0.0.1",
    "NARA_DATAPORTAL_SERVER_PORT": "8010",
    # MCP가 붙을 검색 주소. 비우면 위 서버 주소에서 만든다. 검색 서버를 다른 곳에 둘 때만 정한다.
    "NARA_DATAPORTAL_SEARCH_URL": "",
    # MCP transport. 기본은 stdio다. `streamable-http`는 주소로 붙는 경우에만 쓰고,
    # 그때는 인증하는 프록시를 앞에 세운다.
    "NARA_MCP_TRANSPORT": "stdio",
    "NARA_MCP_HOST": "127.0.0.1",
    "NARA_MCP_PORT": "8030",
}


def find_project_root(start: Path) -> Path:
    """``.nara-root`` 표식이 붙은 가장 가까운 디렉터리. 없으면 입력의 부모."""
    for candidate in (start, *start.parents):
        if (candidate / ".nara-root").is_file():
            return candidate
    return start.parent


PROJECT_ROOT = find_project_root(SERVICE_DIR)
AGENCY_ENV_PATH = PROJECT_ROOT / ".env"
# 데이터 루트. 기본은 저장소의 `api_storage`이고 `NARA_DATA_ROOT`로 저장소 밖에 둘 수 있다(Search·refinery도 같은 변수).
DATA_ROOT = Path(os.environ.get("NARA_DATA_ROOT", "").strip() or PROJECT_ROOT / "api_storage")
STORAGE_DIR = DATA_ROOT / "dataportal"
LOCAL_DATA_DIR = STORAGE_DIR / "data"
RESULT_EXPORT_TTL_SECONDS = 3600
RESULT_EXPORT_MAX_FILES = 64
RESULT_EXPORT_MAX_BYTES = 32 * 1024 * 1024


def result_export_dir() -> Path:
    """local 조회 선택 파일. 수집 원문·키 보관 경로와 분리한다."""
    return LOCAL_DATA_DIR / "exports"


def _setting(name: str) -> str:
    return (os.environ.get(name) or "").strip() or SETTINGS[name]


def detail_items_enabled() -> bool:
    return _setting("NARA_DATAPORTAL_DETAIL_ITEMS") == "1"


def progress_enabled() -> bool:
    return _setting("NARA_DATAPORTAL_PROGRESS") == "1"


def action_enabled() -> bool:
    return _setting("NARA_DATAPORTAL_ACTION_ENABLED") == "1"


def seoul_openapi_enabled() -> bool:
    return _setting("NARA_DATAPORTAL_SEOUL_OPENAPI") == "1"


def seoul_daily_requests() -> int:
    value = _setting("NARA_DATAPORTAL_SEOUL_DAILY_REQUESTS")
    if not value.isascii() or not value.isdigit():
        raise ValueError("서울 일일 상한은 0 이상의 정수여야 합니다.")
    return int(value)


def experience_dir() -> Path:
    return Path(_setting("NARA_DATAPORTAL_EXPERIENCE_DIR")).expanduser() if _setting("NARA_DATAPORTAL_EXPERIENCE_DIR") else STORAGE_DIR / "experience"


def seoul_budget_dir() -> Path:
    """키가 없는 일일 요청 장부. 사용자 비밀값 폴더와 분리한다."""
    return STORAGE_DIR / "seoul_openapi"


def _port(name: str) -> int:
    port = _setting(name)
    try:
        number = int(port)
    except ValueError as exc:
        raise ValueError(f"{name}는 정수여야 합니다: {port!r}") from exc
    if not 1 <= number <= 65535:
        raise ValueError(f"{name} 범위를 벗어났습니다: {number}")
    return number


def is_loopback(host: str) -> bool:
    """이 컴퓨터 안에서만 닿는 주소인지. ``0.0.0.0``·빈 값은 모든 주소라 아니다."""
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip().strip("[]")).is_loopback
    except ValueError:
        return False


def server_bind() -> tuple[str, int]:
    """검색 서버를 열 주소와 포트. 범위 밖 포트와 loopback이 아닌 주소는 거부한다."""
    number = _port("NARA_DATAPORTAL_SERVER_PORT")
    host = _setting("NARA_DATAPORTAL_SERVER_HOST")
    if not is_loopback(host):
        raise ValueError(
            "NARA_DATAPORTAL_SERVER_HOST는 loopback(127.0.0.1 등)이어야 합니다. 검색 서버에는 "
            f"재배포 필터가 없어 바깥에 열면 안 됩니다: {host!r}"
        )
    return host, number


SEARCH_PATH = "/data/search"
FILES_PATH = "/data/files"
# 파일 받기·전처리·표 질의(refinery)는 언제나 MCP와 같은 PC에서 돈다. 검색을 중앙에 두어도 같다.
# 그래서 주소를 정하는 설정을 두지 않는다. MCP가 이 주소에 파일 서버를 하위 프로세스로 띄운다.
FILES_HOST = "127.0.0.1"
FILES_PORT = 8011


def search_url() -> str:
    """MCP가 붙을 검색 주소. 따로 정하지 않았으면 검색 서버 주소에서 만든다."""
    explicit = (os.environ.get("NARA_DATAPORTAL_SEARCH_URL") or "").strip()
    if explicit:
        return explicit.rstrip("/")
    host, port = server_bind()
    return f"http://{host}:{port}{SEARCH_PATH}"


def files_bind() -> tuple[str, int]:
    """파일 서버(refinery)를 열 주소와 포트. 언제나 이 PC의 loopback 고정값이고 바꾸는 설정은 없다."""
    return FILES_HOST, FILES_PORT


def files_base() -> str:
    return f"http://{FILES_HOST}:{FILES_PORT}"


def files_url() -> str:
    """MCP가 로컬 표 질의(refinery)에 붙을 주소. 검색 주소·검색 서버 설정과 무관하다."""
    return files_base() + FILES_PATH


def mcp_transport_settings() -> tuple[str, dict[str, Any]]:
    """MCP를 어떤 transport로 띄울지와 HTTP일 때의 바인딩을 환경에서 읽는다.

    기본 `stdio`는 MCP 클라이언트가 자식 프로세스로 띄우는 경로라 네트워크가 없다.
    `streamable-http`는 주소로 붙는 클라이언트용이다. **MCP에는 인증이 없고** 저장된 내 키로
    조회하므로 loopback이 아닌 주소에는 열지 않는다(stdio·streamable-http 모두).
    """
    transport = _setting("NARA_MCP_TRANSPORT")
    if transport not in SUPPORTED_TRANSPORTS:
        raise ValueError(
            "NARA_MCP_TRANSPORT는 "
            + ", ".join(sorted(SUPPORTED_TRANSPORTS))
            + f" 중 하나여야 합니다: {transport!r}"
        )
    if transport == "stdio":
        return transport, {}
    port = _port("NARA_MCP_PORT")
    host = _setting("NARA_MCP_HOST")
    if not is_loopback(host):
        raise ValueError(
            "MCP는 loopback(127.0.0.1 등)에만 엽니다. 내 서비스키로 남이 조회하게 됩니다: "
            f"NARA_MCP_HOST={host!r}"
        )
    return transport, {"host": host, "port": port}


def config_dir() -> Path:
    """이 사용자의 키 폴더. 저장소 밖, OS 사용자마다 따로다."""
    appdata = os.environ.get("APPDATA") if os.name == "nt" else None
    base = Path(appdata) if appdata else Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "nara" / "dataportal"


def key_path() -> Path:
    """이 사용자의 서비스키 파일."""
    return config_dir() / "service_key"


def read_service_key() -> str:
    """저장된 서비스키. 없으면 빈 문자열. 값은 로그·repr에 남기지 않는다."""
    path = key_path()
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def store_service_key(value: str) -> Path:
    """서비스키를 소유자 전용 파일에 원자적으로 쓴다(임시 파일 → fsync → 교체)."""
    value = value.strip()
    if not value or any(char.isspace() for char in value):
        raise ValueError("서비스키가 비었거나 공백이 들어 있습니다.")
    path = key_path()
    return _store_key_file(path, value)


def _store_key_file(path: Path, value: str) -> Path:
    """키 파일은 같은 설정 폴더 안에서 원자 교체한다."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(value + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    if os.name != "nt":
        # 예전에 다른 권한으로 만든 폴더도 소유자 전용으로 좁힌다. Windows는 사용자 폴더 ACL을 따른다.
        os.chmod(path.parent, 0o700)
    return path


def agency_key_path(host: str) -> Path:
    host = host.strip().lower()
    if not re.fullmatch(r'(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}', host):
        raise ValueError('기관키 호스트는 포트·경로 없는 공개 도메인 이름이어야 합니다.')
    return config_dir() / 'agency_keys' / (host + '.json')


def read_agency_key(host: str, parameter: str) -> str:
    try:
        stored = json.loads(agency_key_path(host).read_text(encoding='utf8'))
    except FileNotFoundError:
        stored = {}
    if stored.get('parameter', '').casefold() == parameter.casefold() and stored.get('value'):
        return stored['value']
    return read_agency_env_key(host, parameter)


def read_agency_env_key(host: str, parameter: str) -> str:
    """허용된 기관키 하나만 읽는다. 환경을 변경하거나 값·파싱 오류를 기록하지 않는다."""
    name = next((name for name, binding in AGENCY_KEY_ENV.items()
                 if binding == (host.strip().lower(), parameter)), None)
    if name is None:
        return ''
    value = (os.environ.get(name) or '').strip()
    if not value:
        # PROJECT_ROOT는 이 서비스의 find_project_root(.nara-root)로 결정한다.
        try:
            with AGENCY_ENV_PATH.open(encoding='utf-8-sig') as handle:
                for line in handle:
                    candidate, separator, raw = line.partition('=')
                    if separator and candidate.strip().removeprefix('export ').strip() == name:
                        raw = raw.strip()
                        if raw.startswith(('"', "'")):
                            end = raw.find(raw[0], 1)
                            value = raw[1:end] if end > 0 and (not raw[end + 1:].strip()
                                    or raw[end + 1:].lstrip().startswith('#')) else ''
                        else:
                            value = re.split(r'\s+#', raw, maxsplit=1)[0].strip()
        except (OSError, UnicodeError):
            return ''
    # 동일한 저장 키 계약. 잘못된 값은 조용히 거절하며 원문을 예외에 넣지 않는다.
    return value if value and not any(char.isspace() for char in value) else ''


def store_agency_key(host: str, parameter: str, value: str) -> Path:
    path = agency_key_path(host)
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}', parameter):
        raise ValueError('기관키 인자 이름이 올바르지 않습니다.')
    value = value.strip()
    if not value or any(char.isspace() for char in value):
        raise ValueError('기관키가 비었거나 공백이 들어 있습니다.')
    return _store_key_file(path, json.dumps({'parameter': parameter, 'value': value}, ensure_ascii=False))


def delete_service_key() -> bool:
    """저장된 서비스키를 지운다. 지운 것이 있었는지 돌려준다."""
    try:
        key_path().unlink()
    except FileNotFoundError:
        return False
    return True


def load_settings() -> None:
    """운영 기본값을 프로세스 환경에 채운다. 이미 있는 값은 덮지 않는다."""
    for name, value in SETTINGS.items():
        if value:
            os.environ.setdefault(name, value)
