def _stored(path):
    import json
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(path)) as conn:
        settings = dict(conn.execute("SELECT name,value FROM settings"))
        docs = [json.loads(row[0]) for row in conn.execute("SELECT payload FROM listing ORDER BY ordinal")]
    return {"version": int(settings["version"]), "signature": settings["signature"], "docs": docs}


def test_catalog_lists_fixture_docs(app_client):
    res = app_client.get("/catalog")
    assert res.status_code == 200
    payload = res.json()
    assert payload["total"] == 3
    assert payload["data_ready"] is True
    by_id = {doc["api_id"]: doc for doc in payload["docs"]}
    air = by_id["15000001"]
    assert set(air) == {
        "service_id",
        "api_id",
        "name",
        "provider",
        "category",
        "keywords",
        "redistributable",
    }
    # 픽스처 문서에는 크롤러의 license 판단이 없다. 모르는 것은 재배포하지 않는다.
    assert air["redistributable"] is False
    assert air["service_id"] == "openapi_new:15000001"
    assert air["provider"] == "한국환경공단"
    assert air["keywords"]


def test_catalog_lists_every_document_type(client_with_new_document_types):
    """카탈로그는 상세와 같은 인벤토리를 쓰므로 새 유형 폴더도 함께 나온다."""
    payload = client_with_new_document_types.get("/catalog").json()

    assert payload["total"] == 7
    by_id = {doc["api_id"]: doc for doc in payload["docs"]}
    assert by_id["15017322"]["service_id"] == "standard:15017322"
    assert by_id["15000593"]["service_id"] == "fileData_csv:15000593"
    assert by_id["15076347"]["service_id"] == "fileData_api:15076347"
    assert by_id["15012892"]["name"] == "전국 도시공원 표준데이터"


def test_catalog_empty_when_apidata_missing(app_client, monkeypatch, tmp_path):
    from backend.core import config
    from backend import main

    monkeypatch.setattr(config, "APIDATA_ROOT", tmp_path / "none")
    main.catalog_listing.reload()
    res = app_client.get("/catalog")
    assert res.status_code == 200
    assert res.json() == {"total": 0, "docs": [], "data_ready": False}


def test_catalog_skips_non_object_json(app_client, monkeypatch, tmp_path, fixture_apidata_dir):
    import shutil
    from backend.core import config
    from backend import main

    apidata = tmp_path / "apidata"
    (apidata / "openapi_new").mkdir(parents=True)
    shutil.copy(fixture_apidata_dir / "openapi_new" / "15000001_20260101120000.json", apidata / "openapi_new" / "15000001_20260101120000.json")
    (apidata / "openapi_new" / "15999998_20260101120000.json").write_text("[1, 2, 3]", encoding="utf-8")

    monkeypatch.setattr(config, "APIDATA_ROOT", apidata)
    main.catalog_listing.reload()
    res = app_client.get("/catalog")
    assert res.status_code == 200
    payload = res.json()
    assert payload["total"] == 1
    assert payload["docs"][0]["api_id"] == "15000001"


def test_catalog_reuses_persisted_listing_when_inventory_is_unchanged(app_client):
    """두 번째 프로세스가 151MB를 다시 파싱하지 않도록 스캔 결과를 저장해 둔다."""
    import json

    from backend.catalog import listing as listing_module
    from backend import main

    first = app_client.get("/catalog").content
    artifact = listing_module._cache_path()
    assert artifact.is_file(), "첫 스캔 뒤 아티팩트가 남아야 한다"
    persisted = _stored(artifact)
    assert persisted["version"] == listing_module.CACHE_VERSION

    # 메모리 캐시를 비워도 저장본으로 같은 응답이 나와야 한다.
    main.catalog_listing.reload()
    assert app_client.get("/catalog").content == first


def test_catalog_ignores_previous_cache_version(app_client):
    """무거운 필드를 담은 구버전 저장본은 같은 inventory라도 재사용하지 않는다."""
    import json

    from backend.catalog import listing as listing_module
    from backend import main

    files = listing_module.latest_apidata_files()
    app_client.get("/catalog")
    import sqlite3
    from contextlib import closing
    with sqlite3.connect(listing_module._cache_path()) as conn:
        conn.execute("UPDATE settings SET value=? WHERE name='version'", (str(listing_module.CACHE_VERSION - 1),))
    main.catalog_listing.reload()

    payload = app_client.get("/catalog").json()
    assert payload["total"] == 3
    expected_keys = {
        "service_id",
        "api_id",
        "name",
        "provider",
        "category",
        "keywords",
        "redistributable",
    }
    assert all(set(doc) == expected_keys for doc in payload["docs"])


def test_catalog_rescans_when_a_source_file_changes(app_client, fixture_apidata_dir):
    """api_id가 그대로여도 내용이 바뀌면 저장본을 쓰지 않는다."""
    import json
    import os

    from backend.catalog import listing as listing_module
    from backend import main

    app_client.get("/catalog")
    assert listing_module._cache_path().is_file()

    target = sorted((fixture_apidata_dir / "openapi_new").glob("15000001_*.json"))[0]
    original_bytes = target.read_bytes()
    original_stat = target.stat()
    raw = json.loads(original_bytes)
    # 목록 이름의 출처는 info["목록명"]이다 (detail_service._build_flat_detail).
    raw["info"]["목록명"] = "이름이 바뀐 서비스"
    try:
        target.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        main.catalog_listing.reload()
        payload = app_client.get("/catalog").json()
        names = {doc["api_id"]: doc["name"] for doc in payload["docs"]}
        assert names["15000001"] == "이름이 바뀐 서비스"
    finally:
        target.write_bytes(original_bytes)
        os.utime(target, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        main.catalog_listing.reload()


def test_catalog_survives_a_corrupt_persisted_listing(app_client):
    """깨진 저장본은 조용히 무시하고 원본을 다시 스캔한다."""
    from backend.catalog import listing as listing_module
    from backend import main

    expected = app_client.get("/catalog").content
    listing_module._cache_path().write_text("{ not json", encoding="utf-8")
    main.catalog_listing.reload()

    assert app_client.get("/catalog").content == expected
