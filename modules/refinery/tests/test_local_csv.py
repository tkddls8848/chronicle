from dataclasses import replace
import hashlib
import os

from fastapi.testclient import TestClient
import pytest

from modules.refinery.component import create_component
from tests.helpers import make_settings


SID = "fileData_csv:15159892"


@pytest.fixture
def local(tmp_path, monkeypatch):
    directory = tmp_path / "csv"
    directory.mkdir()
    monkeypatch.setenv("REFINERY_LOCAL_CSV_DIR", str(directory))
    return make_settings(tmp_path), directory


def tables(client):
    response = client.get(f"/services/{SID}/tables")
    assert response.status_code == 200, response.text
    return response.json()


def ask(client, table, **query):
    response = client.post(f"/services/{SID}/tables/{table}/query", json=query)
    assert response.status_code == 200, response.text
    return response.json()


def test_document_number_csv_is_queried_past_one_megabyte_without_writing_source(local):
    settings, directory = local
    path = directory / "15159892.csv"
    text = "지역,금액,설명\n" + ("서울,10," + "가" * 1000 + "\n") * 400 + "부산,25,마지막행\n"
    path.write_text(text, encoding="utf-8-sig")
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    assert path.stat().st_size > 1024 * 1024

    with TestClient(create_component(settings)) as client:
        listing = tables(client)
        table = listing["tables"][0]
        result = ask(client, table["table"], where=[{"column": "지역", "op": "=", "value": "부산"}])
        total = ask(client, table["table"], aggregates=[{"fn": "count"}, {"fn": "sum", "column": "금액"}])
        sql = ask(client, table["table"], sql='SELECT count(*), sum("금액") FROM t')

    assert result["rows"] == [["부산", 25, "마지막행"]]
    assert total["rows"] == [[401, 4025]]
    assert sql["rows"] == total["rows"] and sql["total_rows"] == 1
    assert "로컬 CSV 기준" in sql["basis"] and "파일 수정 시각" in sql["basis"] and "받은 시각 미확인" in sql["basis"]
    assert result["source"]["origin"] == "local_csv"
    assert result["source"]["fetched_at"] is None
    assert result["source"]["modified_at"]
    assert table["rows"] == 401
    assert table["origin"] == "local_csv"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert sorted(p.name for p in directory.iterdir()) == [path.name]
    assert not settings.storage_dir.exists()


def test_cp949_csv_uses_existing_types_and_filters(local):
    settings, directory = local
    (directory / "15159892.csv").write_bytes("지역,인원\n부산,2\n부산,3\n서울,4\n".encode("cp949"))
    with TestClient(create_component(settings)) as client:
        table = tables(client)["tables"][0]
        result = ask(client, table["table"], group_by=["지역"], aggregates=[{"fn": "sum", "column": "인원"}],
                     order_by=[{"column": "sum(인원)", "desc": True}])
    assert result["rows"] == [["부산", 5], ["서울", 4]]
    assert result["source"]["encoding"] == "cp949"


def test_split_csv_files_are_separate_tables_and_nearby_ids_are_ignored(local):
    settings, directory = local
    for name in ("15159892__001__첫째.csv", "15159892__002__둘째.csv", "151598920.csv"):
        (directory / name).write_text("지역,인원\n서울,1\n", encoding="utf8")
    (directory / "15159892.zip").write_bytes(b"not an archive")
    with TestClient(create_component(settings)) as client:
        listing = tables(client)
    assert sorted(t["name"] for t in listing["tables"]) == ["15159892__001__첫째.csv", "15159892__002__둘째.csv"]
    assert len({t["table"] for t in listing["tables"]}) == 2


def test_changed_and_deleted_csv_do_not_return_cached_old_rows(local):
    settings, directory = local
    path = directory / "15159892.csv"
    path.write_text("지역,인원\n서울,1\n", encoding="utf8")
    with TestClient(create_component(settings)) as client:
        table = tables(client)["tables"][0]["table"]
        assert ask(client, table)["rows"] == [["서울", 1]]
        path.write_text("지역,인원\n부산,20\n", encoding="utf8")
        assert ask(client, table)["rows"] == [["부산", 20]]
        path.unlink()
        assert client.get(f"/services/{SID}/tables").status_code == 404


def test_bad_csv_explains_why_it_cannot_be_read(local):
    settings, directory = local
    (directory / "15159892.csv").write_bytes(b"\xff\xfe\xff\n")
    with TestClient(create_component(settings)) as client:
        listing = tables(client)
    assert listing["tables"] == []
    assert "인코딩" in listing["unavailable"][0]["reason"]


def test_oversized_csv_is_not_partially_reported_as_a_full_table(local):
    settings, directory = local
    (directory / "15159892.csv").write_text("지역,인원\n" + "서울,1\n" * 100, encoding="utf8")
    with TestClient(create_component(replace(settings, max_bytes=64))) as client:
        listing = tables(client)
    assert listing["tables"] == []
    assert "크기" in listing["unavailable"][0]["reason"]


def test_csv_symlink_outside_configured_directory_is_not_read(local, tmp_path):
    settings, directory = local
    outside = tmp_path / "outside.csv"
    outside.write_text("비밀,값\n밖,1\n", encoding="utf8")
    try:
        os.symlink(outside, directory / "15159892.csv")
    except OSError:
        pytest.skip("심볼릭 링크를 만들 권한이 없습니다.")
    with TestClient(create_component(settings)) as client:
        listing = tables(client)
    assert listing["tables"] == []
    assert "폴더 밖" in listing["unavailable"][0]["reason"]


def test_file_data_api_type_does_not_alias_csv_file(local):
    settings, directory = local
    (directory / "15159892.csv").write_text("지역,인원\n서울,1\n", encoding="utf8")
    with TestClient(create_component(settings)) as client:
        response = client.get("/services/fileData_api:15159892/tables")
    assert response.status_code == 404


def test_unchanged_csv_reuses_preparation_and_reports_dropped_rows(local, monkeypatch):
    from modules.refinery.refinery_app import local_csv

    settings, directory = local
    (directory / "15159892.csv").write_text("지역,인원\n" + "서울,1\n" * 20 + "부산,2,추가칸\n", encoding="utf8")
    original = local_csv.build_table
    calls = []

    def build(*args):
        calls.append(args[1])
        return original(*args)

    monkeypatch.setattr(local_csv, "build_table", build)
    with TestClient(create_component(settings)) as client:
        table = tables(client)["tables"][0]
        result = ask(client, table["table"], aggregates=[{"fn": "count"}])
        tables(client)
    assert calls == ["15159892"]
    assert result["rows"] == [[20]]
    assert result["source"]["dropped_rows"] == 1


def test_invalid_local_csv_does_not_fall_back_to_an_older_manifest(local):
    from refinery_app.process import process_all
    from tests.helpers import store_raw

    settings, directory = local
    process_all(settings, [store_raw(settings, "지역,인원\n옛값,99\n".encode("utf8"))])
    (directory / "15159892.csv").write_bytes(b"\xff\xfe\xff\n")
    with TestClient(create_component(settings)) as client:
        listing = tables(client)
    assert listing["tables"] == []
    assert "인코딩" in listing["unavailable"][0]["reason"]


def test_evicted_table_stays_alive_for_a_query_that_already_selected_it(local, monkeypatch):
    from modules.refinery.refinery_app import local_csv
    from modules.refinery.refinery_app.query import parse_query, run_query

    settings, directory = local
    for identity in ("15159892", "15159893"):
        (directory / f"{identity}.csv").write_text("지역,인원\n서울,1\n", encoding="utf8")
    monkeypatch.setattr(local_csv, "MAX_TABLES", 1)
    cache = local_csv.LocalCsvTables(settings)
    first = cache.list_tables(SID)[0][0]
    cache.list_tables("fileData_csv:15159893")
    assert run_query(first, parse_query({}, first))["rows"] == [["서울", 1]]


def test_a_csv_changed_during_preparation_is_not_used(local, monkeypatch):
    from modules.refinery.refinery_app import local_csv

    settings, directory = local
    path = directory / "15159892.csv"
    path.write_text("지역,인원\n서울,1\n", encoding="utf8")
    original = local_csv.build_table

    def change(*args):
        table = original(*args)
        path.write_text("지역,인원\n부산,20\n", encoding="utf8")
        return table

    monkeypatch.setattr(local_csv, "build_table", change)
    with TestClient(create_component(settings)) as client:
        listing = tables(client)
    assert listing["tables"] == []
    assert "읽는 동안 CSV가 변경" in listing["unavailable"][0]["reason"]
