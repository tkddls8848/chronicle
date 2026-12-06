"""검색 전용 서버. 검색 모듈을 품고 읽기 경로만 낸다."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dataportal_search.server.app import create_app, create_files_app


def fake_search() -> FastAPI:
    search = FastAPI()

    @search.post("/search")
    def run_search(body: dict):
        return {"query": body.get("query"), "results": []}

    @search.get("/catalog")
    def catalog():
        return {"docs": []}

    @search.post("/build")
    def build():
        return {"started": True}

    @search.get("/build/status")
    def build_status():
        return {"state": "idle"}

    @search.post("/reindex-something")
    def new_write_path():
        return {"changed": True}

    @search.get("/services/{service_id:path}")
    def detail(service_id: str):
        return {"service_id": service_id}

    return search


def fake_files() -> FastAPI:
    files = FastAPI()

    @files.get("/health")
    def health():
        return {"ok": True, "tables": 0}

    @files.get("/services/{service_id}/tables")
    def tables(service_id: str):
        return {"service_id": service_id, "tables": []}

    @files.post("/services/{service_id}/tables/{table}/query")
    def query(service_id: str, table: str, body: dict):
        return {"table": table, "rows": []}

    @files.post("/rebuild")
    def rebuild():
        return {"changed": True}

    @files.post("/services/{service_id}/prepare")
    def prepare(service_id: str):
        return {"service_id": service_id, "newly_fetched": True}

    return files


def test_search_paths_are_served_under_data_search():
    with TestClient(create_app(fake_search())) as client:
        assert client.get("/health").json()["ok"] is True
        assert client.post("/data/search/search", json={"query": "주차"}).json()["query"] == "주차"
        assert client.get("/data/search/catalog").status_code == 200


def test_index_rebuild_is_not_exposed():
    with TestClient(create_app(fake_search())) as client:
        assert client.post("/data/search/build").status_code in (404, 405)
        assert client.get("/data/search/build/status").status_code == 404


def test_only_listed_read_paths_are_exposed():
    """검색 모듈이 새 경로를 더해도 허용 목록에 없으면 나가지 않는다."""
    with TestClient(create_app(fake_search())) as client:
        assert client.get("/data/search/services/openapi_new:1").json()["service_id"] == "openapi_new:1"
        assert client.post("/data/search/reindex-something").status_code == 404


def test_file_query_paths_are_served_under_data_files():
    with TestClient(create_files_app(fake_files())) as client:
        # MCP가 이 포트의 주인이 우리 파일 서버인지 가르는 표지다.
        assert client.get("/health").json() == {"ok": True, "service": "dataportal-files", "files": "/data/files"}
        assert client.get("/data/files/health").json()["ok"] is True
        assert client.get("/data/files/services/fileData_csv:1/tables").json()["service_id"] == "fileData_csv:1"
        assert client.post("/data/files/services/fileData_csv:1/tables/T/query", json={}).json()["table"] == "T"
        assert client.post("/data/files/services/fileData_csv:1/prepare", json={}).json()["newly_fetched"]


def test_other_file_component_paths_are_not_exposed():
    with TestClient(create_files_app(fake_files())) as client:
        assert client.post("/data/files/rebuild").status_code == 404


def test_the_search_server_no_longer_carries_the_file_query_and_the_file_server_carries_no_search():
    with TestClient(create_app(fake_search())) as client:
        assert "files" not in client.get("/health").json()
        assert client.get("/data/files/health").status_code == 404
        assert client.post("/data/files/services/fileData_csv:1/prepare", json={}).status_code == 404
    with TestClient(create_files_app(fake_files())) as client:
        assert client.get("/data/search/catalog").status_code == 404
        assert client.get("/health").json().get("search") is None
