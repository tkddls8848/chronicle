import io
import json
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import threading
import time
import zipfile

import httpx
import openpyxl
import pytest
from fastapi.testclient import TestClient

import modules.refinery.component as component_module
from refinery_app.process import process_all
from modules.refinery.component import create_component
from modules.refinery.refinery_app.query import QueryTimeout
from modules.refinery.refinery_app.on_demand import OnDemandTables
from refinery_app.fetch import make_client
from tests.helpers import download, make_settings, prepare_body, store_raw, targets_of

CSV = "관리기관명,카메라대수\n단원구청,4\n상록구청,2\n".encode("utf-8")


@pytest.mark.parametrize("override", [False, True, "data_root"])
def test_persistent_path_defaults_and_environment(monkeypatch, tmp_path, override):
    from refinery_app.config import PROJECT_ROOT, Settings
    from pathlib import Path
    entries = (("REFINERY_STORAGE_DIR", "storage_dir", "refinery"),
               ("REFINERY_SOURCE_DIR", "source_dir", "fileData_csv"),
               ("REFINERY_LEGACY_DIR", "legacy_dir", "fileData_test_csv_files"),
               ("REFINERY_LOCAL_CSV_DIR", "local_csv_dir", "fileData_csv_file"))
    monkeypatch.delenv("NARA_DATA_ROOT", raising=False)
    if override == "data_root":
        monkeypatch.setenv("NARA_DATA_ROOT", str(tmp_path / "data"))
    for env, _, _ in entries:
        if override is True:
            monkeypatch.setenv(env, str(tmp_path / env))
        else:
            monkeypatch.delenv(env, raising=False)
    settings = Settings()
    data_root = tmp_path / "data" if override == "data_root" else PROJECT_ROOT / "api_storage"
    for env, attr, folder in entries:
        assert getattr(settings, attr) == (tmp_path / env if override is True else data_root / folder)
        assert isinstance(getattr(settings, attr), Path)


@pytest.fixture
def ready(tmp_path):
    settings = make_settings(tmp_path)
    process_all(settings, [store_raw(settings, CSV)])
    broken = store_raw(settings, b"\xff\xfe\xff\n", key="FILE_2-1")
    process_all(settings, [broken])
    return settings


def test_health_counts_files_and_tables(ready):
    with TestClient(create_component(ready)) as client:
        assert client.get("/health").json() == {
            "ok": True, "tables": 1, "fetch": {"ok": 2}, "process": {"ok": 1, "error": 1},
        }


def test_tables_lists_ready_tables_and_unavailable_files(ready):
    with TestClient(create_component(ready)) as client:
        payload = client.get("/services/fileData_csv:15159892/tables").json()
    assert [t["table"] for t in payload["tables"]] == ["FILE_1-1"]
    assert payload["tables"][0]["columns"] == [{"name": "관리기관명", "type": "text"}, {"name": "카메라대수", "type": "integer"}]
    assert payload["unavailable"][0]["file"] == "FILE_2-1"


def test_bad_service_id_is_400_and_unknown_document_is_404(ready):
    with TestClient(create_component(ready)) as client:
        assert client.get("/services/15159892/tables").status_code == 400
        assert client.get("/services/fileData_csv:15159999/tables").status_code == 404


def test_query_runs_against_the_table(ready):
    with TestClient(create_component(ready)) as client:
        response = client.post("/services/fileData_csv:15159892/tables/FILE_1-1/query",
                               json={"where": [{"column": "카메라대수", "op": ">", "value": 3}]})
    assert response.status_code == 200
    assert response.json()["rows"] == [["단원구청", 4]]


@pytest.mark.parametrize("payload,status,reason", [
    ({"sql": 'SELECT sum("카메라대수") AS n FROM t'}, 200, None),
    ({"sql": "SELECT missing FROM t"}, 400, "열"),
    ({"sql": "COPY t TO 'private.csv'"}, 400, "COPY"),
    ({"sql": "SELECT * FROM t", "where": []}, 400, "함께"),
])
def test_sql_http_contract_and_fixable_diagnosis(ready, payload, status, reason):
    with TestClient(create_component(ready)) as client:
        response = client.post("/services/fileData_csv:15159892/tables/FILE_1-1/query", json=payload)
    assert response.status_code == status
    result = response.json()
    if status == 200:
        assert result["rows"] == [[6]] and result["total_rows"] == 1 and "받은 시각" in result["basis"]
    else:
        assert reason in result["detail"]
        assert result["diagnosis"]["columns"] == ["관리기관명(text)", "카메라대수(integer)"]
        assert "LINE " not in result["detail"]
        if reason == "COPY":
            assert result["diagnosis"]["statement_type"] == "COPY"


@pytest.mark.parametrize("expression,expected", [("1.0 / 0", "inf"), ("0.0 / 0", "nan"),
                                                ("from_hex('ff')", "b'\\xff'"),
                                                ("[1, 2, 3]", "[1, 2, 3]")])
def test_sql_expression_cells_are_bounded_json_values(ready, expression, expected):
    with TestClient(create_component(ready)) as client:
        response = client.post("/services/fileData_csv:15159892/tables/FILE_1-1/query",
                               json={"sql": f"SELECT {expression} AS value"})
    assert response.status_code == 200 and response.json()["rows"] == [[expected]]


def test_invalid_query_is_400_with_a_fixable_message(ready):
    with TestClient(create_component(ready)) as client:
        response = client.post("/services/fileData_csv:15159892/tables/FILE_1-1/query", json={"select": ["없는컬럼"]})
    assert response.status_code == 400 and "없는컬럼" in response.json()["detail"]


def test_unknown_table_is_404(ready):
    with TestClient(create_component(ready)) as client:
        assert client.post("/services/fileData_csv:15159892/tables/NOPE/query", json={}).status_code == 404


@pytest.mark.parametrize("payload", [{}, {"sql": "SELECT * FROM t"}])
def test_slow_query_is_504(ready, monkeypatch, payload):
    def slow(*_a, **_k):
        raise QueryTimeout("질의가 5초를 넘어 중단했습니다.")

    monkeypatch.setattr(component_module, "run_query", slow)
    with TestClient(create_component(ready)) as client:
        response = client.post("/services/fileData_csv:15159892/tables/FILE_1-1/query", json=payload)
        assert response.status_code == 504 and response.json()["diagnosis"]["cause"] == "timeout"


def test_new_tables_are_seen_without_restart(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_component(settings)) as client:
        assert client.get("/services/fileData_csv:15159892/tables").status_code == 404
        process_all(settings, [store_raw(settings, CSV)])
        assert client.get("/services/fileData_csv:15159892/tables").status_code == 200


def demand_client(settings, monkeypatch, files, *, robots="User-agent: *\nAllow: /", clock=None):
    seen = []
    def handler(request):
        seen.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=robots)
        body = files.get(str(request.url), 404)
        return httpx.Response(body) if isinstance(body, int) else httpx.Response(200, content=body)
    manager = OnDemandTables(settings, client_factory=lambda _: httpx.Client(transport=httpx.MockTransport(handler)),
                             **({"clock": clock} if clock else {}))
    monkeypatch.setattr(component_module, "OnDemandTables", lambda settings: manager)
    return TestClient(create_component(settings)), manager, seen


def workbook_bytes():
    book = openpyxl.Workbook()
    book.active.title = "첫 시트"
    book.active.append(["이름", "값"])
    book.active.append(["가", 1])
    book.create_sheet("둘째 시트").append(["다른 이름", "다른 값"])
    book["둘째 시트"].append(["나", 2])
    stream = io.BytesIO()
    book.save(stream)
    return stream.getvalue()


@pytest.mark.parametrize("body,count", [
    (("이름,값\n" + "가" * 400000 + ",1\n뒤쪽,2\n").encode("utf-8"), 1),
    (b"name\tvalue\na\t1\n", 1),
    (workbook_bytes(), 2),
], ids=["csv_tail", "tsv", "xlsx_sheets"])
def test_on_demand_prepares_once_and_queries_the_entire_csv_tsv_or_all_xlsx_sheets(tmp_path, monkeypatch, body, count):
    settings = make_settings(tmp_path)
    request = prepare_body([download("FILE_1")])
    client, manager, seen = demand_client(settings, monkeypatch, {download("FILE_1"): body})
    base = "/services/fileData_csv:15159892"
    with client:
        assert client.get(base + "/tables").status_code == 404
        assert seen == [] and not manager.root.exists()
        result = client.post(base + "/prepare", json=request).json()
        assert result["ok"] and result["newly_fetched"] and len(result["tables"]) == count
        assert all(t["bytes"] == len(body) and t["fetched_at"] and t["origin"] == "on_demand" for t in result["tables"])
        again = client.post(base + "/prepare", json=request).json()
        assert again["ok"] and not again["newly_fetched"] and again["cache_hit"]
        assert seen.count(download("FILE_1")) == 1
        table = result["tables"][0]["table"]
        payload = {"where": [{"column": "이름", "op": "=", "value": "뒤쪽"}]} if len(body) > 1000000 else {}
        queried = client.post(base + f"/tables/{table}/query", json=payload).json()
        assert queried["source"]["bytes"] == len(body) and queried["source"]["total_rows"] == (2 if len(body) > 1000000 else 1)
        if payload:
            assert queried["rows"] == [["뒤쪽", 2]] and queried["matched_rows"] == 1
    assert not (settings.storage_dir / "manifest.json").exists()


@pytest.mark.parametrize("body,robots,changes,reason", [
    (b"a,b\n1,2\n", "User-agent: *\nDisallow: /cmm/", {}, "robots_denied"),
    (b"a,b\n1,2\n", "User-agent: *\nAllow: /", {"on_demand_max_bytes": 3}, "too_large"),
    (b"%PDF-1.4 ...", "User-agent: *\nAllow: /", {}, "unsupported"),
    (b"\xd0\xcf\x11\xe0old xls or hwp", "User-agent: *\nAllow: /", {}, "unsupported"),
    (b"a,b\n\xff,\xff\n", "User-agent: *\nAllow: /", {}, "read_failed"),
    (503, "User-agent: *\nAllow: /", {}, "download_failed"),
])
def test_on_demand_failure_reason_is_cached_until_expiry(tmp_path, monkeypatch, body, robots, changes, reason):
    settings = make_settings(tmp_path, on_demand_failure_ttl=10, **changes)
    request = prepare_body([download("FILE_1")])
    now = [1000]
    client, manager, seen = demand_client(settings, monkeypatch, {download("FILE_1"): body}, robots=robots, clock=lambda: now[0])
    with client:
        first = client.post("/services/fileData_csv:15159892/prepare", json=request).json()
        assert not first["ok"] and first["diagnosis"]["cause"] == reason
        calls = len(seen)
        again = client.post("/services/fileData_csv:15159892/prepare", json=request).json()
        assert again["failure_cached"] and len(seen) == calls
        now[0] += 11
        assert not client.post("/services/fileData_csv:15159892/prepare", json=request).json().get("failure_cached")
        assert len(seen) > calls
    assert not list((manager.root / "documents").glob("*/manifest.json"))
    assert not list((manager.root / "staging").glob("*"))


def test_on_demand_without_addresses_fails_and_keeps_existing_csv_and_preloaded_tables(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    process_all(settings, [store_raw(settings, CSV)])
    before = (settings.storage_dir / "manifest.json").read_bytes()
    client, manager, seen = demand_client(settings, monkeypatch, {})
    with client:
        assert client.post("/services/fileData_csv:15159892/prepare", json={}).json()["newly_fetched"] is False
        assert client.post("/services/openapi_new:15159892/prepare", json={}).status_code == 400
        assert client.post("/services/fileData_csv:15159999/prepare", json={"url": "http://127.0.0.1"}).status_code == 400
        assert client.post("/services/fileData_csv:15159999/prepare", json={}).json()["diagnosis"]["cause"] == "no_download"
        assert client.post("/services/fileData_csv:15159999/prepare", json=prepare_body([])).json()["diagnosis"]["cause"] == "no_download"
        settings.local_csv_dir.mkdir()
        direct = settings.local_csv_dir / "15159998.csv"
        direct.write_bytes(b"name,value\na,1\n")
        assert client.post("/services/fileData_csv:15159998/prepare", json={}).json()["newly_fetched"] is False
        assert direct.read_bytes() == b"name,value\na,1\n"
    assert seen == [] and (settings.storage_dir / "manifest.json").read_bytes() == before


@pytest.mark.parametrize("quota,reason", [("requests", "daily_requests"), ("bytes", "daily_bytes")])
def test_on_demand_daily_limits_survive_new_instances_and_reset_on_utc_day(tmp_path, quota, reason):
    settings = make_settings(tmp_path, on_demand_daily_requests=1 if quota == "requests" else 20,
                             on_demand_daily_bytes=len(CSV) if quota == "bytes" else 100000)
    now, seen = [100000], []
    def factory(_):
        def handler(request):
            seen.append(str(request.url))
            return httpx.Response(200, text="User-agent: *\nAllow: /") if request.url.path == "/robots.txt" else httpx.Response(200, content=CSV)
        return httpx.Client(transport=httpx.MockTransport(handler))
    def manager():
        return OnDemandTables(settings, client_factory=factory, clock=lambda: now[0])
    assert manager().prepare("fileData_csv:15159991", targets_of("15159991", [download("FILE_1")]))["ok"]
    denied = manager().prepare("fileData_csv:15159992", targets_of("15159992", [download("FILE_2")]))
    assert denied["diagnosis"]["cause"] == reason and len(seen) == 2
    book = json.loads((settings.storage_dir / "on_demand/state.json").read_bytes())
    assert book["requests"] == 1 and book["bytes"] == len(CSV)
    now[0] += 86400
    assert manager().prepare("fileData_csv:15159992", targets_of("15159992", [download("FILE_2")]))["ok"]


def test_on_demand_lru_only_evicts_its_own_raw_and_tables(tmp_path):
    settings = make_settings(tmp_path)
    process_all(settings, [store_raw(settings, CSV, api_id="15159892", key="FILE_9-1")])
    protected = {p: p.read_bytes() for p in settings.storage_dir.rglob("*") if p.is_file()}
    now = [1000]
    def factory(_):
        return httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(
            200, text="User-agent: *\nAllow: /") if request.url.path == "/robots.txt" else httpx.Response(200, content=CSV)))
    def prepare(index):
        return manager.prepare(f"fileData_csv:1515999{index}", targets_of(f"1515999{index}", [download(f"FILE_{index}")]))
    manager = OnDemandTables(settings, client_factory=factory, clock=lambda: now[0])
    assert prepare(1)["ok"]
    size = manager._load()["documents"]["15159991"]["bytes"]
    manager.settings = replace(settings, on_demand_cache_bytes=2 * size + 50)
    now[0] += 1
    assert prepare(2)["ok"]
    now[0] += 1
    with manager.reading():
        assert manager.list_tables("fileData_csv:15159991")
    now[0] += 1
    assert prepare(3)["ok"]
    state = manager._load()
    assert set(state["documents"]) == {"15159991", "15159993"}
    assert sum(row["bytes"] for row in state["documents"].values()) <= manager.settings.on_demand_cache_bytes
    assert not manager._directory("15159992").exists()
    assert all(path.read_bytes() == original for path, original in protected.items())


@pytest.mark.parametrize("same_document", [True, False])
def test_on_demand_concurrent_requests_share_download_and_only_one_is_active(tmp_path, same_document):
    settings = make_settings(tmp_path)
    counts = {"active": 0, "maximum": 0, "downloads": 0}
    guard, start = threading.Lock(), threading.Barrier(2)
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        with guard:
            counts["active"] += 1
            counts["maximum"] = max(counts["maximum"], counts["active"])
            counts["downloads"] += 1
        time.sleep(0.05)
        with guard:
            counts["active"] -= 1
        return httpx.Response(200, content=CSV)
    def prepare(index):
        manager = OnDemandTables(settings, client_factory=lambda _: httpx.Client(transport=httpx.MockTransport(handler)))
        start.wait(timeout=5)
        return manager.prepare(f"fileData_csv:1515999{index}", targets_of(f"1515999{index}", [download(f"FILE_{index}")]))
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(prepare, index) for index in (1, 1 if same_document else 2)]
        assert all(future.result(timeout=10)["ok"] for future in futures)
    assert counts["maximum"] == 1 and counts["downloads"] == (1 if same_document else 2)


@pytest.mark.parametrize("body,expected", [(b"", "agency_download"), (CSV, None)])
def test_agency_delivery_still_tries_portal_and_guides_only_for_empty_file(tmp_path, monkeypatch, body, expected):
    settings = make_settings(tmp_path)
    request = prepare_body([download("FILE_1")], delivery="agency", agency_url="http://agency.example.test/files?id=7")
    client, _, seen = demand_client(settings, monkeypatch, {download("FILE_1"): body})
    with client:
        result = client.post("/services/fileData_csv:15159892/prepare", json=request).json()
    assert seen.count(download("FILE_1")) == 1 and all("agency.example" not in url for url in seen)
    if expected:
        assert result["diagnosis"]["cause"] == expected
        assert "http://agency.example.test/files?id=7" in result["diagnosis"]["next"]
    else:
        assert result["ok"] and result["tables"]


def test_zip_on_demand_exposes_partial_tables_and_charges_expanded_daily_bytes(tmp_path, monkeypatch):
    stream = io.BytesIO()
    content = b"name,value\n" + b"a,1\n" * 500
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("good.csv", content)
        archive.writestr("bad.csv", b"\xff\xfe,\xff\n")
    body = stream.getvalue()
    settings = make_settings(tmp_path, on_demand_daily_bytes=3500)
    request = prepare_body([download("FILE_1")])
    client, manager, seen = demand_client(settings, monkeypatch, {download("FILE_1"): body})
    with client:
        prepared = client.post("/services/fileData_csv:15159892/prepare", json=request).json()
        assert prepared["ok"] and len(prepared["tables"]) == 1
        assert prepared["unavailable"][0]["name"] == "bad.csv"
        assert manager._load()["bytes"] == len(content) + 5
        table = prepared["tables"][0]["table"]
        query = client.post(f"/services/fileData_csv:15159892/tables/{table}/query", json={"aggregates": [{"fn": "count"}]}).json()
        assert query["rows"] == [[500]]
        blocked = client.post("/services/fileData_csv:15159893/prepare", json=request).json()
        assert blocked["diagnosis"]["cause"] == "daily_bytes"
    assert seen.count(download("FILE_1")) == 2


PORTAL = "https://www.data.go.kr/cmm/cmm/fileDownload.do"


@pytest.mark.parametrize("payload", [
    {"files": [{"url": download("FILE_1").replace("https:", "http:")}]},
    {"files": [{"url": download("FILE_1").replace("www.data.go.kr", "data.go.kr.evil.test")}]},
    {"files": [{"url": download("FILE_1").replace("www.data.go.kr", "www.data.go.kr.evil.test")}]},
    {"files": [{"url": download("FILE_1").replace("www.data.go.kr", "user:pw@www.data.go.kr")}]},
    {"files": [{"url": download("FILE_1").replace("www.data.go.kr", "www.data.go.kr:8443")}]},
    {"files": [{"url": "https://www.data.go.kr/other/fileDownload.do?atchFileId=FILE_1&fileDetailSn=1"}]},
    {"files": [{"url": PORTAL + "?fileDetailSn=1"}]},
    {"files": [{"url": PORTAL + "?atchFileId=FILE_1&fileDetailSn=x"}]},
    {"files": [{"url": download("FILE_1")}, {"url": "http://127.0.0.1/private"}]},
    {"files": [{"url": download(f"FILE_{n}")} for n in range(33)]},
    {"files": [{"url": download("FILE_1"), "extra": 1}]},
    {"files": ["not an object"]},
    {"files": [{"url": download("FILE_1")}], "delivery": "elsewhere"},
    {"files": [{"url": download("FILE_1")}], "output": "/tmp/x"},
], ids=["http", "suffix_host", "prefix_host", "userinfo", "port", "path", "no_file_id", "bad_sn",
        "one_bad_rejects_all", "too_many", "extra_file_key", "file_not_object", "bad_delivery", "unknown_key"])
def test_prepare_refuses_addresses_outside_the_portal_download_rule_before_any_request(tmp_path, monkeypatch, payload):
    settings = make_settings(tmp_path)
    client, manager, seen = demand_client(settings, monkeypatch, {})
    with client:
        response = client.post("/services/fileData_csv:15159892/prepare", json=payload)
    assert response.status_code == 400 and response.json()["detail"]
    assert seen == [] and not manager.root.exists()


def test_prepare_works_without_any_stored_document_folder_and_dedupes_files(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    request = prepare_body([download("FILE_1"), download("FILE_1", 1), download("FILE_2")])
    request["files"][1]["name"] = "같은 파일의 다른 이름"
    client, _, seen = demand_client(settings, monkeypatch, {download("FILE_1"): CSV, download("FILE_2"): CSV})
    with client:
        result = client.post("/services/fileData_csv:15159892/prepare", json=request).json()
    assert result["ok"] and [t["table"] for t in result["tables"]] == ["FILE_1-1", "FILE_2-1"]
    assert result["tables"][0]["name"] == "파일 0"
    assert seen.count(download("FILE_1")) == 1 and not settings.source_dir.exists()


def test_prepare_does_not_follow_a_redirect_out_of_the_portal(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    seen = []
    def handler(request):
        seen.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        return httpx.Response(302, headers={"location": "https://internal.example.test/private.csv"})
    def factory(current):
        # 운영 클라이언트와 같은 요청 검사(포털 밖 주소로 이동하지 않는다)를 가짜 전송에 건다.
        with make_client(current) as configured:
            hooks = configured.event_hooks
        return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True, event_hooks=hooks)
    manager = OnDemandTables(settings, client_factory=factory)
    monkeypatch.setattr(component_module, "OnDemandTables", lambda settings: manager)
    with TestClient(create_component(settings)) as client:
        result = client.post("/services/fileData_csv:15159892/prepare", json=prepare_body([download("FILE_1")])).json()
    assert not result["ok"] and result["diagnosis"]["cause"] == "download_failed"
    assert seen == ["https://www.data.go.kr/robots.txt", download("FILE_1")]


def test_on_demand_prepares_and_queries_a_file_api_document_under_its_own_service_id(tmp_path, monkeypatch):
    """포털이 오픈API로도 주는 fileData_api도 같은 내려받기 경로로 받고, 응답은 요청한 service_id를 되돌린다."""
    settings = make_settings(tmp_path)
    client, manager, seen = demand_client(settings, monkeypatch, {download("FILE_1"): b"name,value\na,1\n"})
    base = "/services/fileData_api:15159892"
    with client:
        result = client.post(base + "/prepare", json=prepare_body([download("FILE_1")])).json()
        assert result["ok"] and result["newly_fetched"]
        listed = client.get(base + "/tables").json()
        assert listed["service_id"] == "fileData_api:15159892" and listed["tables"]
        queried = client.post(base + f"/tables/{listed['tables'][0]['table']}/query", json={}).json()
        assert queried["service_id"] == "fileData_api:15159892" and queried["matched_rows"] == 1
