"""refinery 설정. 운영 기본값은 여기서 정하고 `.env`는 읽지 않는다."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def find_project_root(start: Path) -> Path:
    """가장 가까운 `.nara-root` 표식 폴더를 돌려준다. 없으면 start의 부모다.

    모듈마다 자기 탐색기를 갖는 원칙대로 일부러 복제했다. refinery는 portal_login(수집 도구의 부품)을
    import하지 않아 이 폴더만 떼어 내도 선다. 경로는 resolve하지 않고 글자 그대로 다룬다.
    """
    for candidate in (start, *start.parents):
        if (candidate / ".nara-root").is_file():
            return candidate
    return start.parent


BASE_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = find_project_root(BASE_DIR)

# 전처리 규칙(인코딩·헤더·타입 판별)을 바꾸면 올린다. 올리면 다음 process가 모든 표를 다시 만든다.
NORMALIZER_VERSION = 1

# 데이터 루트 아래의 기본 폴더. 루트는 기본이 저장소의 `api_storage`이고 `NARA_DATA_ROOT`로 저장소 밖에 둘 수 있다.
DATA_FOLDERS = {
    "REFINERY_STORAGE_DIR": "refinery",
    # crawler의 파일로만 받는 파일데이터 문서 폴더. fileData_api 폴더는 읽지 않는다.
    "REFINERY_SOURCE_DIR": "fileData_csv",
    # 저장소 밖 스크립트가 원본 CSV와 _manifest.json을 받아 둔 곳.
    "REFINERY_LEGACY_DIR": "fileData_test_csv_files",
    "REFINERY_LOCAL_CSV_DIR": "fileData_csv_file",
}

DEFAULTS = {
    "REFINERY_ON_DEMAND_MAX_BYTES": str(200 * 1024 * 1024),
    "REFINERY_ON_DEMAND_DAILY_REQUESTS": "20",
    "REFINERY_ON_DEMAND_DAILY_BYTES": str(1024 * 1024 * 1024),
    "REFINERY_ON_DEMAND_CACHE_BYTES": str(2 * 1024 * 1024 * 1024),
    "REFINERY_ON_DEMAND_FAILURE_TTL": "3600",
}


def _setting(name: str) -> str:
    value = os.environ.get(name)
    if value:
        return value
    if name in DATA_FOLDERS:
        root = os.environ.get("NARA_DATA_ROOT", "").strip() or PROJECT_ROOT / "api_storage"
        return str(Path(root) / DATA_FOLDERS[name])
    return DEFAULTS[name]


@dataclass(frozen=True)
class Settings:
    storage_dir: Path = field(default_factory=lambda: Path(_setting("REFINERY_STORAGE_DIR")))
    # crawler의 fileData_csv 문서 폴더. 데이터 계약으로만 읽는다.
    source_dir: Path = field(default_factory=lambda: Path(_setting("REFINERY_SOURCE_DIR")))
    legacy_dir: Path = field(default_factory=lambda: Path(_setting("REFINERY_LEGACY_DIR")))
    local_csv_dir: Path = field(default_factory=lambda: Path(_setting("REFINERY_LOCAL_CSV_DIR")))
    request_delay: float = 1.0
    timeout: float = 60.0
    max_bytes: int = 200 * 1024 * 1024
    user_agent: str = "NaraRefinery/1.0 (+data.go.kr fileData tables)"
    on_demand_max_bytes: int = field(default_factory=lambda: int(_setting("REFINERY_ON_DEMAND_MAX_BYTES")))
    on_demand_daily_requests: int = field(default_factory=lambda: int(_setting("REFINERY_ON_DEMAND_DAILY_REQUESTS")))
    on_demand_daily_bytes: int = field(default_factory=lambda: int(_setting("REFINERY_ON_DEMAND_DAILY_BYTES")))
    on_demand_cache_bytes: int = field(default_factory=lambda: int(_setting("REFINERY_ON_DEMAND_CACHE_BYTES")))
    on_demand_failure_ttl: int = field(default_factory=lambda: int(_setting("REFINERY_ON_DEMAND_FAILURE_TTL")))


def get_settings() -> Settings:
    return Settings()
