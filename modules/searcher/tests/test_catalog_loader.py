import json


def _write_jsonl(path, records):
    from backend.core import config
    from backend.catalog.data_loader import write_catalog_assets
    write_catalog_assets(config.STORAGE_DIR / "catalog.sqlite3", {path.stem: records})


def _patch_catalog_paths(monkeypatch, tmp_path):
    from backend.core import config

    monkeypatch.setattr(config, "STORAGE_DIR", tmp_path / "index")
    monkeypatch.setattr(config, "CATALOG_DIR", tmp_path / "02_catalog")
    monkeypatch.setattr(config, "SEMANTIC_DIR", tmp_path / "03_semantic")
    monkeypatch.setattr(config, "SERVING_DIR", tmp_path / "04_output")
    monkeypatch.setattr(config, "MINIMAL_DOCS_PATH", tmp_path / "minimal" / "documents.jsonl")
    return config


def test_repository_loads_catalog_services(monkeypatch, tmp_path):
    config = _patch_catalog_paths(monkeypatch, tmp_path)
    _write_jsonl(
        config.CATALOG_DIR / "services.jsonl",
        [
            {
                "service_id": "openapi_new:15000001",
                "name": "카탈로그 대기오염정보",
                "description": "카탈로그 기반 설명",
                "provider_agency_name": "한국환경공단",
                "category": "환경기상",
                "source_portal": "data.go.kr",
                "source_object_id": "15000001",
            }
        ],
    )
    from backend.catalog.data_loader import DataRepository

    repo = DataRepository()
    assert repo.health()["services_total"] == 1
    assert repo.service_exists("openapi_new:15000001") is True


def test_document_builder_uses_catalog(monkeypatch, tmp_path):
    config = _patch_catalog_paths(monkeypatch, tmp_path)
    _write_jsonl(
        config.CATALOG_DIR / "services.jsonl",
        [
            {
                "service_id": "openapi_new:15000001",
                "name": "카탈로그 대기오염정보",
                "description": "카탈로그 기반 설명",
                "provider_agency_name": "한국환경공단",
                "category": "환경기상",
            }
        ],
    )
    _write_jsonl(
        config.CATALOG_DIR / "endpoints.jsonl",
        [
            {
                "endpoint_id": "ep-1",
                "service_id": "openapi_new:15000001",
                "method": "GET",
                "path": "/getData",
                "summary": "데이터 조회",
            }
        ],
    )
    from backend.catalog.data_loader import DataRepository
    from backend.catalog.document_builder import DocumentBuilder

    builder = DocumentBuilder(DataRepository())
    payload = builder.build("openapi_new:15000001")
    assert payload is not None
    assert payload["name"] == "카탈로그 대기오염정보"
    assert payload["counts"]["endpoints"] == 1
    assert builder.build("openapi_new:00000000") is None


def test_offline_catalog_import_preserves_minimal_merge_and_queries_by_id(monkeypatch, tmp_path):
    from backend.catalog.data_loader import build_catalog_assets, DataRepository
    config = _patch_catalog_paths(monkeypatch, tmp_path)
    source = tmp_path / "inputs"
    (source / "02_catalog").mkdir(parents=True)
    (source / "minimal").mkdir()
    (source / "02_catalog/services.jsonl").write_text(json.dumps({"service_id": "openapi_new:1", "name": "catalog"}) + "\n", encoding="utf-8")
    (source / "minimal/documents.jsonl").write_text("\n".join(json.dumps(row) for row in (
        dict(id="1", title="ignored"), dict(id="2", title="minimal", text="body"))), encoding="utf-8")
    build_catalog_assets(source, config.STORAGE_DIR / "catalog.sqlite3")
    repo = DataRepository()
    assert repo.health()["services_total"] == 2
    queries = []
    repo.services.database.connection().set_trace_callback(queries.append)
    assert repo.services_by_id.get("openapi_new:1")["name"] == "catalog"
    assert repo.documents_by_service.get("openapi_new:2")["body"] == "body"
    assert all("service_id='openapi_new:" in query for query in queries)
