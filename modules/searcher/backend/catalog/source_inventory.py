"""Authoritative inventory for flat detail documents.

Documents live in one folder per source (``openapi_new``, ``openapi_old``,
``openapi_link``, ``standard``, ``fileData_api``, ``fileData_csv``) under
``config.APIDATA_ROOT``. The
folder name is the source part of the canonical service_id, spelled exactly as
the folder is. crawler assigns every API ID to exactly one source, so an API ID
is unique across folders.
"""

from functools import lru_cache
from pathlib import Path

from ..core import config


def source_dirs() -> dict[str, Path]:
    """source -> folder, for the folders that exist."""
    root = config.APIDATA_ROOT
    return {source: root / source for source in config.API_SOURCES if (root / source).is_dir()}


def source_of(path: Path) -> str:
    """The source whose folder holds ``path``. Empty when it is outside all of them."""
    resolved = Path(path).resolve()
    for source, directory in source_dirs().items():
        if _resolved_dir(str(directory)) in resolved.parents:
            return source
    return ""


@lru_cache(maxsize=64)
def _resolved_dir(directory: str) -> Path:
    # 원천 폴더는 몇 개뿐이고 실행 중 바뀌지 않는다. 결과 카드마다 다시 풀면 질의당 수십 ms가 든다.
    return Path(directory).resolve()


def build_flat_file_index() -> dict[str, Path]:
    """Return the newest JSON file for each API ID across every source folder.

    Crawler output is named either ``{api_id}.json`` or
    ``{api_id}_{timestamp}.json``.  Search results must be limited to this
    inventory because these are the documents the detail endpoint can serve.
    """
    files_by_id: dict[str, Path] = {}
    for directory in source_dirs().values():
        for path in sorted(directory.glob("**/*.json")):
            api_id = path.stem.split("_", 1)[0].strip()
            if api_id:
                files_by_id[api_id] = path
    return files_by_id
