"""출력값 이름 -> 그 값을 내는 다른 문서 연산 색인(field_providers.py)."""
import json

import pytest

from backend.catalog.field_providers import FieldProviders, build_field_providers
from backend.core import config


def _stored(path):
    import sqlite3
    from contextlib import closing
    providers = {}
    with closing(sqlite3.connect(path)) as conn:
        signature = conn.execute("SELECT value FROM settings WHERE name='signature'").fetchone()[0]
        for name, payload in conn.execute("SELECT name,payload FROM providers ORDER BY ordinal"):
            providers.setdefault(name, []).append(json.loads(payload))
    return {"signature": signature, "providers": providers}


def _doc(api_id, title, agency, operations):
    return {"api_id": api_id, "info": {"목록명": title, "제공기관": agency}, "api_spec": {"operations": operations}}


def _op(name, required=(), outputs=(), url="https://apis.data.go.kr/B553664/svc/"):
    return {
        "operation_id": name, "method": "GET", "url": url + name,
        "request_params": [{"name": "serviceKey", "required": True}]
        + [{"name": p, "required": True, "description": ""} for p in required],
        "response_fields": [{"name": "resultCode"}] + [{"name": o} for o in outputs],
    }


def _write(root, source, doc):
    folder = root / source
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{doc['api_id']}.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def test_lookup_never_scans_or_builds_missing_database(monkeypatch, tmp_path):
    from backend.catalog import field_providers as module
    monkeypatch.setattr(config, "STORAGE_DIR", tmp_path / "storage")
    monkeypatch.setattr(module, "build_flat_file_index", lambda: pytest.fail("request scanned sources"))
    monkeypatch.setattr(module, "_build_database", lambda *a: pytest.fail("request rebuilt database"))
    assert FieldProviders().lookup("alphaid") == []
    assert not config.STORAGE_DIR.exists()


@pytest.mark.parametrize("existing", [True, False])
def test_warm_deduplicates_builds_and_keeps_lookup_available(monkeypatch, tmp_path, existing):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from backend.catalog import field_providers as module

    root = tmp_path / "apidata"
    monkeypatch.setattr(config, "APIDATA_ROOT", root)
    monkeypatch.setattr(config, "STORAGE_DIR", tmp_path / "storage")
    cached = FieldProviders()
    if existing:
        _write(root, "openapi_new", _doc("101", "목록", "기관", [_op("old", outputs=["alphaId"])]))
        cached.prepare()
        assert cached.lookup("alphaid")[0]["operation_id"] == "old"
    _write(root, "openapi_new", _doc("101", "목록", "기관", [_op("new", outputs=["alphaId"])]))
    entered, release = Event(), Event()
    original = module._document_rows
    calls = []

    def blocked(*args):
        calls.append(1)
        entered.set()
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(module, "_document_rows", blocked)
    with ThreadPoolExecutor(max_workers=4) as pool:
        first = pool.submit(cached.prepare)
        try:
            assert entered.wait(5)
            second = pool.submit(FieldProviders().prepare)
            # writer의 DELETE 이후에도 기존 연결과 새 연결 모두 기다리지 않는다.
            rows = pool.submit(cached.lookup, "alphaid").result(timeout=2)
            fresh = pool.submit(FieldProviders().lookup, "alphaid").result(timeout=2)
            assert rows == fresh
            assert [row["operation_id"] for row in rows] == (["old"] if existing else [])
        finally:
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert calls == [1]
    assert cached.lookup("alphaid")[0]["operation_id"] == "new"


def test_failed_warm_preserves_completed_rows(monkeypatch, tmp_path):
    from backend.catalog import field_providers as module
    root = tmp_path / "apidata"
    monkeypatch.setattr(config, "APIDATA_ROOT", root)
    monkeypatch.setattr(config, "STORAGE_DIR", tmp_path / "storage")
    _write(root, "openapi_new", _doc("101", "목록", "기관", [_op("old", outputs=["alphaId"])]))
    cached = FieldProviders()
    cached.prepare()
    before = cached.lookup("alphaid")
    _write(root, "openapi_new", _doc("101", "새 목록", "기관", [_op("new", outputs=["alphaId"])]))
    def fail(*args):
        raise RuntimeError("build failed")
    monkeypatch.setattr(module, "_document_rows", fail)
    with pytest.raises(RuntimeError, match="build failed"):
        cached.prepare()
    assert FieldProviders().lookup("alphaid") == before


@pytest.mark.parametrize("host", ["apis.data.go.kr", "api.odcloud.kr"])
def test_index_keeps_list_operations_and_skips_operations_that_need_the_value(monkeypatch, tmp_path, host):
    root = tmp_path / "apidata"
    listing = _op("getInstallationElvtrListV2", outputs=["elevatorNo", "buldNm"], url=f"https://{host}/svc/")
    listing["request_params"].append({"name": "alpha", "description": "요청 페이지 번호", "required": True})
    _write(root, "openapi_new", _doc("15151216", "한국승강기안전공단_승강기설치정보 조회 서비스", "한국승강기안전공단", [
        listing,
    ]))
    _write(root, "openapi_new", _doc("15151247", "한국승강기안전공단_검사유효만료승강기정보 조회 서비스", "한국승강기안전공단", [
        _op("getInspctExpV1", required=["elevator_no"], outputs=["elevatorNo"]),
    ]))
    # 기관 키 주소의 연산은 조회기가 부를 수 없으니 출처가 될 수 없다.
    agency_op = _op("list", outputs=["elevatorNo"], url="https://openapi.example.go.kr/")
    agency_op["request_params"] = [{"name": "KEY", "required": True}]
    _write(root, "openapi_link", _doc("15000001", "기관_승강기", "기관", [agency_op]))
    monkeypatch.setattr(config, "APIDATA_ROOT", root)
    monkeypatch.setattr(config, "STORAGE_DIR", tmp_path / "storage")

    providers = build_field_providers()

    assert [row["service_id"] for row in providers["elevatorno"]] == ["openapi_new:15151216"]
    assert providers["elevatorno"][0]["required_params"] == 0
    assert "resultcode" not in providers

    cached = FieldProviders()
    cached.prepare()
    assert cached.lookup("elevatorno")[0]["operation_id"] == "getInstallationElvtrListV2"
    stored = _stored(tmp_path / "storage" / "field_providers.sqlite3")
    assert set(stored) == {"signature", "providers"}
    assert len(stored["signature"]) == 64
    assert stored["providers"] == providers
    assert stored["providers"]["elevatorno"] == [{
        "service_id": "openapi_new:15151216",
        "document": "한국승강기안전공단_승강기설치정보 조회 서비스",
        "agency": "한국승강기안전공단", "host": host,
        "operation_id": "getInstallationElvtrListV2", "field": "elevatorNo",
        "description": "", "example": "", "required_params": 0,
    }]

    # 새 객체도 저장본을 그대로 쓴다.
    import backend.catalog.field_providers as module

    monkeypatch.setattr(module, "_build_database", lambda *args: pytest.fail("저장본을 다시 만들었습니다"))
    assert FieldProviders().lookup("elevatorno") == providers["elevatorno"]


@pytest.mark.parametrize("change", ["format", "inventory", "corrupt"])
def test_provider_cache_rebuilds_when_its_contract_or_sources_change(monkeypatch, tmp_path, change):
    from backend.catalog import field_providers as module

    root = tmp_path / "apidata"
    _write(root, "openapi_new", _doc("101", "인증서 목록", "기관", [
        _op("listEntries", outputs=["alphaId"]),
    ]))
    monkeypatch.setattr(config, "APIDATA_ROOT", root)
    monkeypatch.setattr(config, "STORAGE_DIR", tmp_path / "storage")
    cached = FieldProviders()
    cached.prepare()
    assert cached.lookup("alphaid")
    cached.reload()
    path = config.STORAGE_DIR / "field_providers.sqlite3"
    before = _stored(path)

    if change == "format":
        monkeypatch.setattr(module, "FORMAT_VERSION", module.FORMAT_VERSION + 1)
    elif change == "inventory":
        _write(root, "openapi_new", _doc("202", "다른 인증서 목록", "기관", [
            _op("listOtherEntries", outputs=["alphaId"]),
        ]))
    else:
        path.write_text("{", encoding="utf-8")

    cached.prepare()
    rows = cached.lookup("alphaid")
    after = _stored(path)
    assert after["providers"]["alphaid"] == rows
    if change == "corrupt":
        assert after == before
    else:
        assert after["signature"] != before["signature"]
    assert {row["service_id"] for row in rows} == (
        {"openapi_new:101", "openapi_new:202"} if change == "inventory" else {"openapi_new:101"}
    )


def test_detail_points_a_required_identifier_to_another_document(app_client, monkeypatch, tmp_path):
    from backend.catalog import detail_service

    found = {"elevatorno": [{
        "service_id": "openapi_new:15151216", "document": "한국승강기안전공단_승강기설치정보 조회 서비스",
        "agency": "한국승강기안전공단", "host": "apis.data.go.kr", "operation_id": "getInstallationElvtrListV2",
        "field": "elevatorNo", "required_params": 0,
        "example": "8088382",
    }]}
    doc = _doc("15151247", "한국승강기안전공단_검사유효만료승강기정보 조회 서비스", "한국승강기안전공단", [
        _op("getInspctExpV1", required=["elevator_no"], outputs=["elevatorNo"]),
    ])
    # 문서 사이의 같은 번호 형식이 확인된 출처다.
    doc["api_spec"]["operations"][0]["request_params"][1]["example"] = "8088381"
    detail = detail_service._build_flat_detail("openapi_new:15151247", doc, tmp_path / "x.json", lambda n: found.get(n, []))

    assert detail["endpoints"][0]["semantics"]["requires_from_documents"] == [{
        "param": "elevator_no", "service_id": "openapi_new:15151216",
        "document": "한국승강기안전공단_승강기설치정보 조회 서비스",
        "operation_id": "getInstallationElvtrListV2", "field": "elevatorNo",
    }]
