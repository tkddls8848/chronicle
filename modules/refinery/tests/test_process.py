from datetime import date, datetime
import io
import zipfile
import stat
import struct

import pytest

from refinery_app import process as process_module
from refinery_app.process import process_all
from refinery_app.store import Manifest
from tests.helpers import make_settings, read_table, store_raw


def test_zip_tables_keep_good_members_and_report_failed_members(tmp_path):
    from refinery_app.query import list_tables
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("자료/first.csv", "name,value\na,1\n")
        archive.writestr("second.tsv", "name\tvalue\nb\t2\n")
        archive.writestr("broken.csv", b"\xff\xfe,\xff\n")
        archive.writestr("../escape.csv", "name,value\nx,9\n")
        archive.writestr("nested.zip", b"PK\x03\x04")
    settings = make_settings(tmp_path)
    outcome = run(settings, stream.getvalue(), "zip")
    assert outcome.action == "processed" and outcome.tables == outcome.rows == 2
    tables, unavailable = list_tables(Manifest.load(settings.storage_dir), settings.storage_dir, "fileData_csv:15159892")
    assert len(tables) == 2 and any("first.csv" in t.name for t in tables)
    assert {v["name"] for v in unavailable} == {"broken.csv", "../escape.csv", "nested.zip"}
    assert not (tmp_path / "escape.csv").exists()


@pytest.mark.parametrize("case,reason", [
    ("absolute", "경로"), ("drive", "경로"), ("backslash", "경로"), ("depth", "경로"),
    ("ratio", "압축비"), ("encrypted", "암호"), ("symlink", "링크"), ("disguised_zip", "ZIP 안의 ZIP"),
])
def test_zip_member_security_contract_keeps_other_tables(tmp_path, case, reason):
    from refinery_app.query import list_tables
    name = {"absolute": "/outside.csv", "drive": "C:/outside.csv", "backslash": "..\\outside.csv",
            "depth": "/".join(["dir"] * 9) + "/data.csv"}.get(case, "bad.csv")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("good.csv", "a,b\n1,2\n")
        if case == "symlink":
            info = zipfile.ZipInfo(name)
            info.create_system, info.external_attr = 3, (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "outside.csv")
        else:
            archive.writestr(name, b"x" * 100000 if case == "ratio" else b"PK\x03\x04" if case == "disguised_zip" else b"a,b\n1,2\n")
    body = bytearray(buffer.getvalue())
    if case == "encrypted":
        for signature, offset in [(b"PK\x03\x04", 6), (b"PK\x01\x02", 8)]:
            first = body.find(signature)
            second = body.find(signature, first + 4)
            flags = struct.unpack_from("<H", body, second + offset)[0]
            struct.pack_into("<H", body, second + offset, flags | 1)
    settings = make_settings(tmp_path)
    result = run(settings, bytes(body), "zip")
    assert result.action == "processed" and result.tables == 1
    _, unavailable = list_tables(Manifest.load(settings.storage_dir), settings.storage_dir, "fileData_csv:15159892")
    assert len(unavailable) == 1 and reason in unavailable[0]["reason"]


def test_zip_cp949_member_name_and_xlsx_sheets_are_stable(tmp_path):
    import openpyxl
    from refinery_app.query import list_tables
    class Cp949Info(zipfile.ZipInfo):
        def _encodeFilenameFlags(self):
            return self.filename.encode("cp949"), self.flag_bits & ~0x800
    book = openpyxl.Workbook()
    book.active.append(["name", "value"])
    book.active.append(["a", 2])
    workbook = io.BytesIO()
    book.save(workbook)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(Cp949Info("통계/현황.csv"), "name,value\na,1\n")
        archive.writestr("other.xlsx", workbook.getvalue())
    settings = make_settings(tmp_path)
    assert run(settings, stream.getvalue(), "zip").tables == 2
    manifest = Manifest.load(settings.storage_dir)
    tables, unavailable = list_tables(manifest, settings.storage_dir, "fileData_csv:15159892")
    assert not unavailable and "통계/현황.csv" in tables[0].name
    assert "현황" in tables[0].table and tables[1].table.endswith("--s1")
    before = [t.table for t in tables]
    assert process_all(settings, [store_raw(settings, stream.getvalue(), "zip")])[0].action == "skipped"
    assert [t.table for t in list_tables(Manifest.load(settings.storage_dir), settings.storage_dir, "fileData_csv:15159892")[0]] == before


def test_zip_with_no_readable_members_has_specific_diagnosis(tmp_path):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("nested.zip", b"PK\x03\x04")
    result = run(make_settings(tmp_path), stream.getvalue(), "zip")
    assert result.action == "error" and "읽을 수 있는 표가 없습니다" in result.detail and "ZIP 안의 ZIP" in result.detail


def run(settings, content: bytes, fmt: str = "csv"):
    target = store_raw(settings, content, fmt)
    [outcome] = process_all(settings, [target])
    return outcome


def test_cp949_file_becomes_a_typed_table(tmp_path):
    settings = make_settings(tmp_path)
    body = "관리기관명,카메라대수,설치일자\n단원구청,4,2024-01-31\n상록구청,2,2023-12-01\n".encode("cp949")

    outcome = run(settings, body)

    assert (outcome.action, outcome.tables, outcome.rows) == ("processed", 1, 2)
    table, names, rows, types = read_table(settings)
    assert table["encoding"] == "cp949" and table["delimiter"] == ","
    assert [c["type"] for c in table["columns"]] == ["text", "integer", "date"]
    assert names == ["관리기관명", "카메라대수", "설치일자"]
    assert rows == [("단원구청", 4, date(2024, 1, 31)), ("상록구청", 2, date(2023, 12, 1))]
    assert types == {"관리기관명": "VARCHAR", "카메라대수": "BIGINT", "설치일자": "DATE"}


def test_bom_empty_and_duplicate_headers_are_cleaned(tmp_path):
    settings = make_settings(tmp_path)
    run(settings, "\ufeff이름,,이름\n가,1,2\n".encode("utf-8"))
    _, names, _, _ = read_table(settings)
    assert names == ["이름", "컬럼_2", "이름_2"]


def test_undecodable_file_is_an_error_not_garbled_text(tmp_path):
    settings = make_settings(tmp_path)

    outcome = run(settings, b"\xff\xfe\xff,\xff\n\xff,\xff\n")

    assert outcome.action == "error" and "인코딩" in outcome.detail
    entry = Manifest.load(settings.storage_dir).entry("FILE_1-1")
    assert entry["process_status"] == "error" and entry["tables"] == []


@pytest.mark.parametrize(("body", "fmt", "delimiter"), [
    (b"a;b\n1;2\n3;4\n", "csv", ";"),
    (b"a|b\n1|2\n3|4\n", "csv", "|"),
    (b"a\tb\n1\t2\n3\t4\n", "tsv", "\t"),
])
def test_delimiter_is_detected(tmp_path, body, fmt, delimiter):
    settings = make_settings(tmp_path)
    run(settings, body, fmt)
    table, names, rows, _ = read_table(settings)
    assert table["delimiter"] == delimiter and names == ["a", "b"] and rows == [(1, 2), (3, 4)]


def test_codes_with_leading_zeros_and_phone_numbers_stay_text(tmp_path):
    settings = make_settings(tmp_path)
    run(settings, "법정동코드,전화\n0101,010-1234-5678\n1100,02-123-4567\n".encode())
    table, _, rows, _ = read_table(settings)
    assert [c["type"] for c in table["columns"]] == ["text", "text"]
    assert rows[0] == ("0101", "010-1234-5678")


def test_thousand_separators_become_numbers(tmp_path):
    settings = make_settings(tmp_path)
    run(settings, '금액,비율\n"1,234",0.5\n56,"1,234.5"\n'.encode())
    table, _, rows, _ = read_table(settings)
    assert [c["type"] for c in table["columns"]] == ["integer", "float"]
    assert rows == [(1234, 0.5), (56, 1234.5)]


def test_eight_digit_dates_need_a_date_like_column_name(tmp_path):
    settings = make_settings(tmp_path)
    run(settings, "기준일자,코드,잘못된일자\n20240131,20240131,20241399\n20231201,12345678,20240101\n".encode())
    table, _, rows, _ = read_table(settings)
    assert [c["type"] for c in table["columns"]] == ["date", "integer", "integer"]
    assert rows[0] == (date(2024, 1, 31), 20240131, 20241399)


def test_timestamps_and_missing_markers(tmp_path):
    settings = make_settings(tmp_path)
    run(settings, "측정일시,값\n2024-01-31 10:00,-\n2024.2.1 9:05:30,3\n2024/02/02 00:00,\n".encode())
    table, _, rows, _ = read_table(settings)
    assert [c["type"] for c in table["columns"]] == ["timestamp", "integer"]
    assert rows == [
        (datetime(2024, 1, 31, 10, 0), None),
        (datetime(2024, 2, 1, 9, 5, 30), 3),
        (datetime(2024, 2, 2, 0, 0), None),
    ]


def test_malformed_rows_are_dropped_up_to_five_percent(tmp_path):
    good = "".join(f"{i},{i}\n" for i in range(99))
    settings = make_settings(tmp_path / "ok")
    outcome = run(settings, f"a,b\n{good}1,2,3\n".encode())
    table, _, rows, _ = read_table(settings)
    assert outcome.action == "processed" and table["dropped_rows"] == 1 and len(rows) == 99

    many_bad = "".join(f"{i},{i}\n" for i in range(94)) + "1,2,3\n" * 6
    outcome = run(make_settings(tmp_path / "bad"), f"a,b\n{many_bad}".encode())
    assert outcome.action == "error" and "6/100" in outcome.detail


def test_trailing_delimiter_is_not_a_malformed_row(tmp_path):
    settings = make_settings(tmp_path)
    outcome = run(settings, b"a,b,\n1,2,\n3,4,\n")
    table, names, rows, _ = read_table(settings)
    assert outcome.action == "processed"
    assert names == ["a", "b"] and rows == [(1, 2), (3, 4)] and table["dropped_rows"] == 0


def test_quoted_fields_round_trip_exactly(tmp_path):
    settings = make_settings(tmp_path)
    body = '"이름, 별칭","설명 ""인용"""\n"가, 나","첫 줄\n둘째 줄, ""따옴표"""\n'.encode()
    run(settings, body)
    _, names, rows, _ = read_table(settings)
    assert names == ["이름, 별칭", '설명 "인용"']
    assert rows == [("가, 나", '첫 줄\n둘째 줄, "따옴표"')]


def test_header_only_file_becomes_an_empty_table(tmp_path):
    settings = make_settings(tmp_path)
    outcome = run(settings, "이름,값\n".encode())
    table, names, rows, _ = read_table(settings)
    assert outcome.action == "processed" and names == ["이름", "값"] and rows == [] and table["rows"] == 0


def test_unchanged_original_is_not_processed_again(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    target = store_raw(settings, b"a,b\n1,2\n")
    process_all(settings, [target])

    assert process_all(settings, [target])[0].action == "skipped"

    monkeypatch.setattr(process_module, "NORMALIZER_VERSION", 2)
    assert process_all(settings, [target])[0].action == "processed"


def test_a_failed_original_is_not_retried_until_it_changes(tmp_path):
    settings = make_settings(tmp_path)
    target = store_raw(settings, b"\xff\xfe\xff\n")
    process_all(settings, [target])

    [again] = process_all(settings, [target])
    assert again.action == "skipped" and "인코딩" in again.detail

    store_raw(settings, b"a,b\n1,2\n")
    assert process_all(settings, [target])[0].action == "processed"


def test_files_not_fetched_are_skipped(tmp_path):
    settings = make_settings(tmp_path)
    target = store_raw(settings, b"a\n1\n")
    manifest = Manifest.load(settings.storage_dir)
    manifest.entry(target.key)["fetch_status"] = "failed"
    manifest.save()
    assert process_all(settings, [target])[0].action == "skipped"


def test_headers_differing_only_in_case_keep_both_columns(tmp_path):
    """DuckDB는 따옴표로 감싼 이름도 대소문자를 가리지 않는다. 한 컬럼이 다른 컬럼 값으로 덮이면 안 된다."""
    settings = make_settings(tmp_path)
    run(settings, b"ID,id\n1,x\n2,y\n")
    table, names, rows, _ = read_table(settings)
    assert names == ["ID", "id_2"] and [c["name"] for c in table["columns"]] == names
    assert rows == [(1, "x"), (2, "y")]


def test_a_temporary_failure_is_retried_on_the_next_run(tmp_path, monkeypatch):
    """디스크가 차거나 다른 프로세스가 파일을 쥔 실패는 원본 탓이 아니다. 다음 실행이 다시 처리한다."""
    settings = make_settings(tmp_path)
    target = store_raw(settings, b"a,b\n1,2\n")

    def disk_full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(process_module, "write_parquet", disk_full)
    [first] = process_all(settings, [target])
    assert first.action == "error" and "다음 실행" in first.detail
    entry = Manifest.load(settings.storage_dir).entry(target.key)
    assert entry["processed_sha256"] is None and entry["process_status"] == "pending"

    monkeypatch.undo()
    assert process_all(settings, [target])[0].action == "processed"
