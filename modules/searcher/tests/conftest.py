import copy
import json
import shutil
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"

# 테스트가 어느 작업 디렉터리에서 돌든 backend 패키지를 찾을 수 있도록
# 프로젝트 루트를 sys.path에 넣는다.
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


@pytest.fixture
def fixture_apidata_dir() -> Path:
    """문서 유형 폴더(openapi_new 등)를 담은 루트."""
    return FIXTURES_DIR / "apidata"


@pytest.fixture
def app_client(monkeypatch, tmp_path, fixture_apidata_dir):
    """fixture apidata를 바라보고 인덱스·카탈로그는 없는 TestClient."""
    from backend.core import config

    monkeypatch.setattr(config, "APIDATA_ROOT", fixture_apidata_dir)
    monkeypatch.setattr(config, "STORAGE_DIR", tmp_path / "storage")
    monkeypatch.setattr(config, "FAISS_INDEX_PATH", tmp_path / "storage" / "faiss.index")
    monkeypatch.setattr(config, "STORAGE_META_PATH", tmp_path / "storage" / "metadata.sqlite3")
    monkeypatch.setattr(
        config,
        "BUILD_MANIFEST_PATH",
        tmp_path / "storage" / "build_manifest.json",
    )
    monkeypatch.setattr(config, "CATALOG_DIR", tmp_path / "no_catalog")
    monkeypatch.setattr(config, "SEMANTIC_DIR", tmp_path / "no_semantic")
    monkeypatch.setattr(config, "SERVING_DIR", tmp_path / "no_serving")
    monkeypatch.setattr(config, "MINIMAL_DOCS_PATH", tmp_path / "no_minimal" / "documents.jsonl")

    from fastapi.testclient import TestClient

    from backend import main

    main.detail_provider.reload()
    main.lexical_retriever.reload()
    main.catalog_listing.reload()
    client = TestClient(main.app)
    yield client
    main.detail_provider.reload()
    main.lexical_retriever.reload()
    main.catalog_listing.reload()


# ── 표준데이터·파일데이터 문서 ────────────────────────────────────────────────
# crawler가 OpenAPI 문서와 같은 모양의 api_spec을 채운다. 표준데이터는 화면이 방식을
# 밝히지 않아 method가 unverified이고, 파일데이터는 경로 없이 내려받기 URL만 있다.
# 오픈API 탭이나 컬럼 표가 없는 문서는 api_spec이 null이다.

STANDARD_DOC = {
    "api_id": "15017322",
    "api_type": "standard",
    "crawled_url": "https://www.data.go.kr/data/15017322/standard.do",
    "info": {
        "목록명": "전국 특화거리 표준데이터",
        "제공기관": "행정안전부",
        "분류체계": "문화체육관광 - 관광",
        "키워드": "특화거리,상점가",
        "설명": "전국 특화거리의 위치와 운영 정보를 제공하는 표준데이터",
        "수정일": "2026-02-01",
    },
    "operation_ids": ["uddi:0b0cd6cf-standard"],
    "api_spec": {
        "spec_version": 1,
        "source": "data.go.kr_standard_page",
        "operations": [
            {
                "operation_id": "uddi:0b0cd6cf-standard",
                "method": "unverified",
                "path": "/openapi/tn_pubr_public_area_spcliz_stret_api",
                "url": "https://api.data.go.kr/openapi/tn_pubr_public_area_spcliz_stret_api",
                "summary": "",
                "request_params": [
                    {"name": "serviceKey", "type": "", "required": True, "description": "인증키", "default": ""},
                    {"name": "pageNo", "type": "", "required": False, "description": "페이지 번호", "default": "1"},
                ],
                "response_fields": [
                    {"path": "spclizStretNm", "name": "spclizStretNm", "type": "", "description": "특화거리명"},
                    {"path": "rdnmadr", "name": "rdnmadr", "type": "", "description": "소재지도로명주소"},
                ],
                "result_codes": [{"code": "00", "description": "정상"}],
            }
        ],
    },
}

STANDARD_DOC_WITHOUT_SPEC = {
    "api_id": "15012892",
    "api_type": "standard",
    "crawled_url": "https://www.data.go.kr/data/15012892/standard.do",
    "info": {
        "목록명": "전국 도시공원 표준데이터",
        "제공기관": "행정안전부",
        "분류체계": "국토관리 - 국토및도시",
        "키워드": "도시공원,어린이공원",
        "설명": "오픈API 없이 파일로만 제공하는 표준데이터",
        "수정일": "2026-02-01",
    },
    "api_spec": None,
}

# 파일로만 받는 파일데이터(fileData_csv). 포털이 오픈API로 자동변환하지 않았다.
FILE_DATA_DOC = {
    "api_id": "15000593",
    "api_type": "fileData_csv",
    "crawled_url": "https://www.data.go.kr/data/15000593/fileData.do",
    "file_api": {"available": False},
    "info": {
        "목록명": "경기도 공공자전거 보관소 현황",
        "제공기관": "경기도",
        "분류체계": "교통물류 - 도로",
        "키워드": "공공자전거,보관소",
        "설명": "경기도 공공자전거 보관소의 위치와 거치대 수",
        "수정일": "2026-02-01",
    },
    "operation_ids": ["uddi:c84bf24a-file"],
    "api_spec": {
        "spec_version": 1,
        "source": "data.go.kr_file_columns",
        "operations": [
            {
                "operation_id": "uddi:c84bf24a-file",
                "method": "GET",
                "path": "",
                "url": "https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_0001&fileDetailSn=1",
                "summary": "경기도 공공자전거 보관소 현황_20260101",
                "request_params": [],
                "response_fields": [
                    {"path": "연번", "name": "연번", "type": "varchar", "description": "영문명: SN · 최대길이: 5"},
                    {"path": "명칭", "name": "명칭", "type": "varchar", "description": "보관소 명칭"},
                ],
                "result_codes": [],
            },
            {
                "operation_id": "uddi:c84bf24a-file",
                "method": "GET",
                "path": "",
                "url": "https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_0002&fileDetailSn=1",
                "summary": "경기도 공공자전거 보관소 현황_20250101",
                "request_params": [],
                "response_fields": [
                    {"path": "연번", "name": "연번", "type": "varchar", "description": "영문명: SN · 최대길이: 5"},
                    {"path": "명칭", "name": "명칭", "type": "varchar", "description": "보관소 명칭"},
                ],
                "result_codes": [],
            },
        ],
    },
}

# 포털이 파일을 오픈API로 자동변환한 파일데이터(fileData_api). 문서 모양은 fileData_csv와 같고
# file_api에 자동변환 명세 주소만 더 있다.
FILE_DATA_API_DOC = {
    "api_id": "15076347",
    "api_type": "fileData_api",
    "crawled_url": "https://www.data.go.kr/data/15076347/fileData.do",
    "file_api": {
        "available": True,
        "spec_url": "https://infuser.odcloud.kr/oas/docs?namespace=15076347/v1",
    },
    "info": {
        "목록명": "서울특별시 공영주차장 현황",
        "제공기관": "서울특별시",
        "분류체계": "교통물류 - 도로",
        "키워드": "공영주차장,주차면수",
        "설명": "서울특별시 공영주차장의 주소와 주차면수",
        "수정일": "2026-03-01",
    },
    "operation_ids": ["uddi:5e1f0a2b-file"],
    "api_spec": {
        "spec_version": 1,
        "source": "data.go.kr_file_columns",
        "operations": [
            {
                "operation_id": "uddi:5e1f0a2b-file",
                "method": "GET",
                "path": "",
                "url": "https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_0101&fileDetailSn=1",
                "summary": "서울특별시 공영주차장 현황_20260301",
                "request_params": [],
                "response_fields": [
                    {"path": "주차장명", "name": "주차장명", "type": "varchar", "description": "주차장 이름"},
                    {"path": "주차면수", "name": "주차면수", "type": "number", "description": "총 주차면수"},
                ],
                "result_codes": [],
            },
        ],
    },
}


@pytest.fixture
def file_data_document() -> dict:
    """파일 하나가 연산 하나인 파일데이터 문서(fileData_csv)."""
    return copy.deepcopy(FILE_DATA_DOC)


@pytest.fixture
def file_data_api_document() -> dict:
    """오픈API로 자동변환된 파일데이터 문서(fileData_api)."""
    return copy.deepcopy(FILE_DATA_API_DOC)


@pytest.fixture
def document_without_api_spec() -> dict:
    """오픈API도 컬럼 표도 없어 api_spec이 null인 문서."""
    return copy.deepcopy(STANDARD_DOC_WITHOUT_SPEC)


@pytest.fixture
def apidata_root_with_new_document_types(tmp_path, fixture_apidata_dir) -> Path:
    """openapi 문서 옆에 standard·fileData_api·fileData_csv 문서를 둔 문서 루트."""
    root = tmp_path / "apidata_all_sources"
    shutil.copytree(fixture_apidata_dir / "openapi_new", root / "openapi_new")
    for source, document in (
        ("standard", STANDARD_DOC),
        ("standard", STANDARD_DOC_WITHOUT_SPEC),
        ("fileData_csv", FILE_DATA_DOC),
        ("fileData_api", FILE_DATA_API_DOC),
    ):
        directory = root / source
        directory.mkdir(exist_ok=True)
        (directory / f"{document['api_id']}.json").write_text(
            json.dumps(document, ensure_ascii=False), encoding="utf-8"
        )
    return root


@pytest.fixture
def client_with_new_document_types(app_client, monkeypatch, apidata_root_with_new_document_types):
    """standard·fileData_api·fileData_csv 문서까지 담은 문서 루트를 바라보는 TestClient."""
    from backend import main
    from backend.core import config

    monkeypatch.setattr(config, "APIDATA_ROOT", apidata_root_with_new_document_types)
    main.detail_provider.reload()
    main.lexical_retriever.reload()
    main.catalog_listing.reload()
    return app_client
