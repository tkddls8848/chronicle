"""Search가 소유한 문서 경로와 유형 목록을 확인한다."""

import importlib
from pathlib import Path

import pytest


def test_apidata_default_points_to_shared_storage(monkeypatch):
    from backend.core import config

    monkeypatch.delenv("NARA_SEARCH_APIDATA_ROOT", raising=False)
    monkeypatch.delenv("NARA_DATA_ROOT", raising=False)
    try:
        importlib.reload(config)
        assert config.APIDATA_ROOT == config.PROJECT_ROOT / "api_storage"
        assert config.API_SOURCES == (
            "openapi_new", "openapi_old", "openapi_link", "standard", "fileData_api", "fileData_csv",
        )
        assert config.FILE_DATA_SOURCES == ("fileData_api", "fileData_csv")
    finally:
        importlib.reload(config)


@pytest.mark.parametrize("override", [False, True, "data_root"])
def test_persistent_paths_and_environment_overrides(monkeypatch, tmp_path, override):
    from backend.core import config

    names = ("NARA_SEARCH_APIDATA_ROOT", "NARA_SEARCH_STORAGE_DIR", "NARA_SEARCH_MODEL_DIR",
             "NARA_SEARCH_DATA_DIR", "NARA_SEARCH_DETAIL_LIST_SOURCE_DIR", "NARA_SEARCH_DETAIL_LIST_STORAGE_DIR")
    # context를 먼저 종료해 환경을 복원한 다음 reload한다.
    try:
        with monkeypatch.context() as env:
            env.delenv("NARA_DATA_ROOT", raising=False)
            if override == "data_root":
                env.setenv("NARA_DATA_ROOT", str(tmp_path / "data"))
            for name in names:
                if override is True:
                    env.setenv(name, str(tmp_path / name))
                else:
                    env.delenv(name, raising=False)
            importlib.reload(config)
            root = tmp_path / "data" if override == "data_root" else config.PROJECT_ROOT / "api_storage"
            expected = (root, root / "search/index", root / "search/models/ko-sroberta-multitask",
                        root / "search/data", root / "detail_lists", root / "search/index/detail_lists")
            actual = (config.APIDATA_ROOT, config.STORAGE_DIR, Path(config.LOCAL_MODEL_PATH), config.DATA_DIR,
                      config.DETAIL_LIST_SOURCE_DIR, config.DETAIL_LIST_STORAGE_DIR)
            assert actual == (tuple(tmp_path / n for n in names) if override is True else expected)
            assert config.FAISS_INDEX_PATH == config.STORAGE_DIR / "faiss.index"
            assert config.BUILD_MANIFEST_PATH == config.STORAGE_DIR / "build_manifest.json"
            assert config.CATALOG_DIR == config.DATA_DIR / "02_catalog"
    finally:
        importlib.reload(config)
