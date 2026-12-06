import io
from datetime import date, datetime

import openpyxl

from refinery_app.process import process_all
from refinery_app.store import Manifest
from tests.helpers import make_settings, read_table, store_raw


def workbook_bytes(build) -> bytes:
    book = openpyxl.Workbook()
    build(book)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def run(settings, build):
    target = store_raw(settings, workbook_bytes(build), "xlsx")
    [outcome] = process_all(settings, [target])
    return outcome


def test_title_rows_above_the_header_are_skipped(tmp_path):
    def build(book):
        sheet = book.active
        sheet.append(["경기도 안산시 CCTV 현황"])
        sheet.append(["작성 기관: 안산시"])
        sheet.append(["관리기관", "대수", "비고"])
        sheet.append(["단원구청", 4, "신규"])
        sheet.append(["상록구청", 2, None])

    settings = make_settings(tmp_path)
    outcome = run(settings, build)

    table, names, rows, _ = read_table(settings)
    assert outcome.action == "processed"
    assert table["table"] == "FILE_1-1--s1" and table["header_row"] == 3 and table["sheet"] == "Sheet"
    assert names == ["관리기관", "대수", "비고"]
    assert rows == [("단원구청", 4, "신규"), ("상록구청", 2, None)]


def test_each_sheet_is_a_table_and_unreadable_sheets_are_noted(tmp_path):
    def build(book):
        book.active.title = "자료"
        book.active.append(["a", "b"])
        book.active.append([1, 2])
        book.create_sheet("빈 시트").append(["제목만"])
        hidden = book.create_sheet("숨김")
        hidden.sheet_state = "hidden"
        hidden.append(["x", "y"])
        hidden.append([3, 4])

    settings = make_settings(tmp_path)
    outcome = run(settings, build)

    entry = Manifest.load(settings.storage_dir).entry("FILE_1-1")
    assert outcome.tables == 2
    assert [t["table"] for t in entry["tables"]] == ["FILE_1-1--s1", "FILE_1-1--s3"]
    assert entry["process_notes"] == ["빈 시트: 헤더 행을 찾지 못해 건너뜀"]


def test_native_cell_types_are_kept(tmp_path):
    def build(book):
        sheet = book.active
        sheet.append(["설치일", "측정시각", "대수", "비율", "코드"])
        sheet.append([datetime(2024, 1, 31), datetime(2024, 1, 31, 10, 0), 4, 0.5, "0101"])
        sheet.append([datetime(2023, 12, 1), datetime(2023, 12, 1, 9, 30), 2, 1.25, "1100"])

    settings = make_settings(tmp_path)
    run(settings, build)

    table, _, rows, _ = read_table(settings)
    assert [c["type"] for c in table["columns"]] == ["date", "timestamp", "integer", "float", "text"]
    assert rows[0] == (date(2024, 1, 31), datetime(2024, 1, 31, 10, 0), 4, 0.5, "0101")


def test_formula_without_a_cached_value_is_empty(tmp_path):
    def build(book):
        book.active.append(["이름", "합계"])
        book.active.append(["가", "=1+1"])

    settings = make_settings(tmp_path)
    run(settings, build)

    _, _, rows, _ = read_table(settings)
    assert rows == [("가", None)]


def test_values_beyond_the_header_width_drop_the_row(tmp_path):
    def build(book):
        book.active.append(["a", "b"])
        for index in range(29):
            book.active.append([index, index])
        book.active.append([1, 2, "넘침"])

    settings = make_settings(tmp_path)
    run(settings, build)

    table, _, rows, _ = read_table(settings)
    assert table["dropped_rows"] == 1 and len(rows) == 29


def test_broken_xlsx_is_an_error(tmp_path):
    settings = make_settings(tmp_path)
    target = store_raw(settings, b"PK\x03\x04broken", "xlsx")

    [outcome] = process_all(settings, [target])

    assert outcome.action == "error" and "xlsx" in outcome.detail


def test_a_wrong_dimension_tag_does_not_cut_the_sheet(tmp_path):
    """read_only 모드는 시트의 <dimension>을 믿는다. 이 값을 틀리게 쓰는 내보내기 도구가 있다."""
    import re
    import zipfile

    def build(book):
        book.active.append(["이름", "값", "비고"])
        for index in range(100):
            book.active.append([f"가{index}", index, "x"])

    source = io.BytesIO(workbook_bytes(build))
    patched = io.BytesIO()
    with zipfile.ZipFile(source) as reader, zipfile.ZipFile(patched, "w") as writer:
        for item in reader.infolist():
            data = reader.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                data = re.sub(rb'<dimension ref="[^"]*"', b'<dimension ref="A1:B10"', data)
            writer.writestr(item, data)
    settings = make_settings(tmp_path)
    target = store_raw(settings, patched.getvalue(), "xlsx")

    process_all(settings, [target])

    table, names, rows, _ = read_table(settings)
    assert names == ["이름", "값", "비고"] and len(rows) == 100
