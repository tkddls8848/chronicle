from datetime import date

import duckdb
import pytest

from refinery_app.parquet import write_parquet
from refinery_app.query import (
    CELL_LIMIT,
    NotFound,
    QueryError,
    QueryTimeout,
    TableRef,
    list_tables,
    parse_query,
    parse_service_id,
    run_query,
)
from refinery_app.store import Manifest, new_entry

HEADER = ["관리기관명", '설치 "장소"', "카메라대수", "설치일자", "select"]
TYPES = ["text", "text", "integer", "date", "integer"]
ROWS = [
    ["단원구청", "고잔동 1", "4", "2024-01-31", "1"],
    ["상록구청", "사동 2", "2", "2023-12-01", "2"],
    ["단원구청", "초지동 3", "1", None, "3"],
]


@pytest.fixture
def table(tmp_path) -> TableRef:
    path = tmp_path / "t.parquet"
    write_parquet(path, HEADER, TYPES, ROWS)
    return TableRef("fileData_csv:15159892", "FILE_1-1", "CCTV 현황", None, "2026-10-12T10:00:00+09:00",
                    "fetch", len(ROWS), tuple(zip(HEADER, TYPES)), path)


def ask(table, **payload):
    return run_query(table, parse_query(payload, table))


def test_service_id_must_be_a_canonical_file_data_id():
    assert parse_service_id(" fileData_csv:15159892 ") == "15159892"
    assert parse_service_id("fileData_api:15159892") == "15159892"
    for bad in ("15159892", "openapi_new:15159892", "fileData_csv:12"):
        with pytest.raises(QueryError):
            parse_service_id(bad)


def test_list_tables_separates_unavailable_files(tmp_path):
    manifest = Manifest.load(tmp_path)
    ready = new_entry("15159892", "현황", "u")
    ready.update(fetch_status="ok", process_status="ok", fetched_at="t", origin="fetch",
                 tables=[{"table": "FILE_1-1", "sheet": None, "path": "tables/15159892/FILE_1-1.parquet", "rows": 3,
                          "columns": [{"name": "a", "type": "text"}]}])
    broken = new_entry("15159892", "깨진 파일", "u")
    broken.update(fetch_status="ok", process_status="error", process_error="인코딩을 판별하지 못했습니다")
    manifest.put("FILE_1-1", ready)
    manifest.put("FILE_2-1", broken)

    tables, unavailable = list_tables(manifest, tmp_path, "fileData_csv:15159892")

    assert [t.table for t in tables] == ["FILE_1-1"]
    assert tables[0].path == tmp_path / "tables/15159892/FILE_1-1.parquet"
    assert unavailable == [{"file": "FILE_2-1", "name": "깨진 파일", "reason": "인코딩을 판별하지 못했습니다"}]
    with pytest.raises(NotFound):
        list_tables(manifest, tmp_path, "fileData_csv:15159999")


def test_filter_select_and_order(table):
    result = ask(table, select=["관리기관명", "카메라대수"],
                 where=[{"column": "관리기관명", "op": "contains", "value": "단원"},
                        {"column": "카메라대수", "op": ">=", "value": 1}],
                 order_by=[{"column": "카메라대수", "desc": True}])

    assert result["columns"] == ["관리기관명", "카메라대수"]
    assert result["rows"] == [["단원구청", 4], ["단원구청", 1]]
    assert result["matched_rows"] == 2
    assert result["source"] == {"name": "CCTV 현황", "fetched_at": "2026-10-12T10:00:00+09:00",
                                "origin": "fetch", "total_rows": 3}


def test_column_names_with_quotes_spaces_and_keywords_work(table):
    result = ask(table, select=['설치 "장소"', "select"], order_by=[{"column": "select", "desc": True}])
    assert result["rows"][0] == ["초지동 3", 3]


def test_injection_attempts_stay_values_or_are_refused(table):
    with pytest.raises(QueryError):
        parse_query({"select": ['"; DROP TABLE x; --']}, table)
    result = ask(table, where=[{"column": "관리기관명", "op": "contains", "value": "'; DROP TABLE x; --"}])
    assert result["matched_rows"] == 0


@pytest.mark.parametrize("payload", [
    {"where": [{"column": "카메라대수", "op": "contains", "value": "4"}]},
    {"where": [{"column": "관리기관명", "op": ">", "value": "가"}]},
    {"where": [{"column": "설치일자", "op": "=", "value": "2024/01/31"}]},
    {"where": [{"column": "카메라대수", "op": "in", "value": list(range(101))}]},
    {"where": [{"column": "카메라대수", "op": "like", "value": "1"}]},
    {"aggregates": [{"fn": "sum", "column": "관리기관명"}]},
    {"select": ["관리기관명"], "group_by": ["관리기관명"]},
    {"order_by": [{"column": "카메라대수"}], "select": ["관리기관명"]},
    {"limit": 0}, {"limit": 201}, {"limit": True}, {"offset": -1},
    {"unknown": 1},
])
def test_invalid_queries_are_refused_with_a_reason(table, payload):
    with pytest.raises(QueryError):
        parse_query(payload, table)


def test_group_by_with_count_gives_the_value_distribution(table):
    result = ask(table, group_by=["관리기관명"],
                 aggregates=[{"fn": "count"}, {"fn": "sum", "column": "카메라대수"}],
                 order_by=[{"column": "count", "desc": True}])

    assert result["columns"] == ["관리기관명", "count", "sum(카메라대수)"]
    assert result["rows"] == [["단원구청", 2, 5], ["상록구청", 1, 2]]
    assert result["matched_rows"] == 2


def test_dates_and_nulls_are_json_ready(table):
    result = ask(table, select=["설치일자"], where=[{"column": "설치일자", "op": "not_null"}],
                 order_by=[{"column": "설치일자"}])
    assert result["rows"] == [["2023-12-01"], ["2024-01-31"]]
    null = ask(table, where=[{"column": "설치일자", "op": "is_null"}])
    assert null["matched_rows"] == 1


def test_limit_offset_and_matched_rows(table):
    result = ask(table, select=["카메라대수"], order_by=[{"column": "카메라대수"}], limit=1, offset=1)
    assert result["rows"] == [[2]] and result["matched_rows"] == 3 and result["truncated"] is True


def test_long_text_cells_are_clipped(tmp_path):
    path = tmp_path / "long.parquet"
    write_parquet(path, ["설명"], ["text"], [["가" * 300]])
    ref = TableRef("fileData_csv:15159892", "T", "n", None, None, "fetch", 1, (("설명", "text"),), path)

    [[cell]] = ask(ref)["rows"]

    assert len(cell) == CELL_LIMIT


def test_slow_query_is_interrupted(tmp_path):
    path = tmp_path / "big.parquet"
    con = duckdb.connect()
    con.execute(f"COPY (SELECT range AS n, md5(range::VARCHAR) AS t FROM range(5000000)) TO '{path}' (FORMAT parquet)")
    con.close()
    ref = TableRef("fileData_csv:15159892", "T", "n", None, None, "fetch", 5000000,
                   (("n", "integer"), ("t", "text")), path)
    query = parse_query({"where": [{"column": "t", "op": "contains", "value": "zzzz"}]}, ref)

    with pytest.raises(QueryTimeout):
        run_query(ref, query, timeout=0.01)


def test_aggregates_report_the_rows_that_matched_before_grouping(table):
    """집계 결과의 행 수(그룹 수)와 조건에 맞는 원본 행 수는 다르다. 답에는 둘 다 필요하다."""
    result = ask(table, where=[{"column": "관리기관명", "op": "contains", "value": "단원"}],
                 aggregates=[{"fn": "count"}])

    assert result["rows"] == [[2]]
    assert (result["aggregated"], result["filtered_rows"], result["matched_rows"]) == (True, 2, 1)

    plain = ask(table, where=[{"column": "관리기관명", "op": "contains", "value": "단원"}])
    assert (plain["aggregated"], plain["filtered_rows"], plain["matched_rows"]) == (False, 2, 2)


@pytest.fixture
def long_table(tmp_path) -> TableRef:
    path = tmp_path / "long.parquet"
    rows = [["가", "안내 " * 1500], ["나", "짧은 안내"]]
    write_parquet(path, ["구분", "내용"], ["text", "text"], rows)
    return TableRef("fileData_csv:15159893", "FILE_1-1", "안내", None, "2026-10-12T10:00:00+09:00",
                    "fetch", 2, (("구분", "text"), ("내용", "text")), path)


def test_long_cells_are_marked_and_can_be_read_in_slices(long_table):
    listed = ask(long_table)
    assert listed["cut_columns"] == ["내용"] and len(listed["rows"][0][1]) == CELL_LIMIT

    where = [{"column": "구분", "op": "=", "value": "가"}]
    offset, pieces, hashes = 0, [], set()
    while offset is not None:
        found = ask(long_table, select=["내용"], where=where, text_offset=offset)["text"]
        pieces.append(found["chunk"])
        hashes.add(found["sha256"])
        offset = found["next_offset"]
    assert "".join(pieces) == "안내 " * 1500 and len(pieces) > 1 and len(hashes) == 1


def test_text_offset_needs_one_column_and_one_row(long_table):
    with pytest.raises(QueryError):
        ask(long_table, select=["구분", "내용"], text_offset=0)
    with pytest.raises(QueryError):
        ask(long_table, select=["내용"], text_offset=0)


@pytest.mark.parametrize("sql,columns,rows", [
    ('SELECT sum("카메라대수") AS "합계" FROM t', ["합계"], [[7]]),
    ('SELECT "관리기관명", sum("카메라대수") AS n FROM t GROUP BY 1 ORDER BY n DESC',
     ["관리기관명", "n"], [["단원구청", 5], ["상록구청", 2]]),
    ('WITH a AS (SELECT "관리기관명", sum("카메라대수") AS n FROM t GROUP BY 1) '
     'SELECT "관리기관명", n / sum(n) OVER () AS ratio, rank() OVER (ORDER BY n DESC) AS r '
     'FROM a ORDER BY r', ["관리기관명", "ratio", "r"], [["단원구청", 5 / 7, 1], ["상록구청", 2 / 7, 2]]),
    ('/* 앞 주석 */ SELECT "설치 ""장소""", "select" FROM t WHERE "카메라대수" = 4; -- 끝 주석',
     ['설치 "장소"', "select"], [["고잔동 1", 1]]),
    ('SELECT date_diff(\'day\', min("설치일자"), max("설치일자")) AS days FROM t', ["days"], [[61]]),
    ("SELECT '; COPY x' AS literal FROM t LIMIT 1", ["literal"], [["; COPY x"]]),
    ('SELECT "관리기관명", "카메라대수" FROM t '
     'QUALIFY row_number() OVER (PARTITION BY "관리기관명" ORDER BY "카메라대수" DESC) = 1 '
     'ORDER BY "카메라대수" DESC', ["관리기관명", "카메라대수"], [["단원구청", 4], ["상록구청", 2]]),
    ("SELECT 1 AS _nara_total_rows, 2 AS _nara_total_rows FROM t LIMIT 1",
     ["_nara_total_rows", "_nara_total_rows"], [[1, 2]]),
])
def test_sql_select_grouping_cte_and_original_column_names(table, sql, columns, rows):
    result = ask(table, sql=sql)
    assert result["columns"] == columns and result["rows"] == rows
    assert result["mode"] == "sql" and result["total_rows"] == len(rows)
    assert result["source"] == table.source_info()
    assert "로컬 사본 기준" in result["basis"] and table.fetched_at in result["basis"]


def test_sql_caps_rows_and_cells_and_counts_before_the_cap(table):
    result = ask(table, sql="SELECT repeat('가 ', 100) AS text FROM t CROSS JOIN range(100) ORDER BY 1")
    assert len(result["rows"]) == 200 and result["total_rows"] == 300 and result["truncated"]
    assert result["rows"][0][0] == "가 " * 40 and result["cut_columns"] == ["text"]
    empty = ask(table, sql="SELECT * FROM t WHERE false")
    assert empty["rows"] == [] and empty["total_rows"] == 0 and not empty["truncated"]


@pytest.mark.parametrize("sql,kind", [
    ("SELECT 1; SELECT 2", "하나"),
    ("COPY t TO 'should-not-exist.csv'", "COPY"),
    ("ATTACH ':memory:' AS other", "ATTACH"),
    ("PRAGMA version", "PRAGMA"),
    ("SET enable_external_access=true", "SET"),
    ("INSTALL httpfs", "INSTALL"),
    ("LOAD httpfs", "LOAD"),
    ("CREATE TABLE other AS SELECT * FROM t", "CREATE"),
    ("DELETE FROM t", "DELETE"),
    ("WITH a AS (SELECT 1) DELETE FROM t", "DELETE"),
    ("EXPLAIN SELECT * FROM t", "EXPLAIN"),
    ("VALUES (1)", "SELECT"),
])
def test_sql_refuses_multiple_or_unsupported_statements(table, sql, kind):
    with pytest.raises(QueryError, match=kind):
        ask(table, sql=sql)


@pytest.mark.parametrize("structured", [{"where": []}, {"select": ["관리기관명"]}, {"limit": 20}, {"offset": 0},
                                         {"group_by": []}, {"aggregates": []}, {"order_by": []}, {"text_offset": 0}])
def test_sql_cannot_be_combined_with_structured_arguments(table, structured):
    with pytest.raises(QueryError, match="함께"):
        ask(table, sql="SELECT * FROM t", **structured)


@pytest.mark.parametrize("sql", ["", None, 123, "SELECT missing FROM t", "SELECT FROM", "SELECT * FROM missing",
                                  "SELECT CAST('private-value' AS INTEGER)"])
def test_sql_errors_have_short_reasons_without_duckdb_details(table, sql):
    with pytest.raises(QueryError) as caught:
        ask(table, sql=sql)
    assert "LINE " not in str(caught.value) and "private-value" not in str(caught.value)


@pytest.mark.parametrize("reader", ["read_csv", "read_parquet", "glob", "read_text", "read_blob"])
def test_sql_cannot_read_another_existing_file_or_a_glob(table, tmp_path, reader):
    other = tmp_path / ("private.parquet" if reader == "read_parquet" else "private.csv")
    if reader == "read_parquet":
        write_parquet(other, ["private"], ["integer"], [[999]])
    else:
        other.write_text("private\n999\n", encoding="utf-8")
    target = str(tmp_path / "*") if reader == "glob" else str(other)
    with pytest.raises(QueryError, match="외부"):
        ask(table, sql=f"SELECT * FROM {reader}('{target}')")


def test_sql_connection_locks_external_access_and_resource_limits(table):
    result = ask(table, sql="SELECT current_setting('enable_external_access'), current_setting('lock_configuration'), "
                           "current_setting('threads'), current_setting('memory_limit'), "
                           "array_length(current_setting('allowed_directories')), current_setting('python_enable_replacements'), "
                           "current_setting('autoload_known_extensions'), current_setting('autoinstall_known_extensions')")
    assert result["rows"] == [[False, True, 2, "244.1 MiB", 0, False, False, False]]
    # 선택한 표만 예외다. 같은 폴더의 다른 파일·와일드카드는 위 표에서 거절한다.
    assert ask(table, sql=f"SELECT count(*) FROM read_parquet('{table.path}')")["rows"] == [[3]]


def test_sql_timeout_interrupts_and_the_next_query_is_independent(table):
    query = parse_query({"sql": "WITH RECURSIVE a(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM a) SELECT max(n) FROM a"}, table)
    with pytest.raises(QueryTimeout):
        run_query(table, query, timeout=0.05)
    assert ask(table, sql="SELECT count(*) FROM t")["rows"] == [[3]]
