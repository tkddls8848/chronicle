"""선택한 Parquet 한 표만 읽는 SQL 실행 경계."""

from __future__ import annotations

import math
import re
import threading
from datetime import date, datetime
from typing import Any

import duckdb

from .parquet import quote_literal
from .query import MAX_LIMIT, QueryError, QueryTimeout, TableRef, _cell

SQL_CELL_LIMIT = 80
SQL_THREADS = 2
SQL_MEMORY_LIMIT = "256MB"


def _select_statement(con: duckdb.DuckDBPyConnection, sql: str) -> duckdb.Statement:
    statements = con.extract_statements(sql)
    if len(statements) != 1:
        raise QueryError("SQL 문장은 하나만 지정하세요(SELECT 또는 WITH … SELECT).")
    statement = statements[0]
    kind = statement.type.name
    # PRAGMA 일부는 파서가 SELECT로 바꾼다. 원문 첫 토큰도 확인한다(위치는 UTF-8 바이트 기준).
    tokens = duckdb.tokenize(sql)
    first = re.match(rb"[A-Za-z_]+", sql.encode("utf-8")[tokens[0][0]:]) if tokens else None
    keyword = first.group().decode("ascii").upper() if first else ""
    if kind != "SELECT" or keyword not in {"SELECT", "WITH"}:
        reported = keyword if keyword in {"PRAGMA", "INSTALL"} else kind
        raise QueryError(f"지원하지 않는 문장 종류: {reported}. SELECT 또는 WITH … SELECT만 쓰세요.",
                         statement_type=reported)
    return statement


def _reason(exc: duckdb.Error) -> str:
    """엔진 메시지의 경로·SQL·값·내부 정보를 응답으로 내보내지 않는다."""
    if isinstance(exc, duckdb.PermissionException):
        return "외부 파일·주소·확장에는 접근할 수 없습니다. 선택한 표 t만 조회하세요."
    if isinstance(exc, duckdb.ParserException):
        return "SQL 문법을 확인하세요. SELECT 또는 WITH … SELECT 한 문장만 씁니다."
    if isinstance(exc, duckdb.BinderException):
        return "SQL의 열 이름·타입·집계식을 확인하세요. 한국어 열 이름은 큰따옴표로 인용하세요."
    if isinstance(exc, duckdb.CatalogException):
        return "SQL의 표·함수 이름을 확인하세요. 표 이름은 t이며 외부 확장은 쓰지 않습니다."
    if isinstance(exc, duckdb.OutOfMemoryException):
        return "SQL이 메모리 한도(256MB)를 넘었습니다. 중간 결과 크기를 줄이세요."
    if isinstance(exc, (duckdb.ConversionException, duckdb.InvalidTypeException)):
        return "SQL 값 변환에 실패했습니다. 표의 열 타입과 변환식을 확인하세요."
    return "SQL을 실행하지 못했습니다. 표의 열 이름·타입과 질의식을 확인하세요."


def _basis(table: TableRef, total: int) -> str:
    source = table.source_info()
    label = "로컬 CSV 기준" if table.origin == "local_csv" else "로컬 사본 기준"
    stamp = f"받은 시각 {table.fetched_at}" if table.fetched_at else "받은 시각 미확인"
    if table.origin == "local_csv":
        stamp = f"파일 수정 시각 {source.get('modified_at') or '미확인'}, {stamp}"
    if source.get("dropped_rows"):
        stamp += f", 형식이 맞지 않는 {source['dropped_rows']}행 제외"
    return f"{label}: {table.name}({stamp}), 전체 {table.rows}행에서 SQL 결과 {total}행"


def _value(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if value is None or isinstance(value, (str, int, float, date, datetime)):
        return value
    # SQL이 만든 배열·구조체·바이트·구간·정밀 소수도 셀 하나의 짧은 표시값으로 낸다.
    return str(value)


def run_sql_query(table: TableRef, sql: str, timeout: float) -> dict[str, Any]:
    con = duckdb.connect(config={
        "threads": SQL_THREADS, "memory_limit": SQL_MEMORY_LIMIT, "temp_directory": "",
        "python_enable_replacements": False,
        "autoload_known_extensions": False, "autoinstall_known_extensions": False,
    })
    timer = threading.Timer(timeout, con.interrupt)
    timer.start()
    try:
        # 1.5.6은 allowed_paths를 연결 생성 후·외부 접근 차단 전에만 설정할 수 있다.
        path = str(table.path.resolve())
        con.execute("SET allowed_paths = ?", [[path]])
        con.execute("SET enable_external_access = false")
        con.execute(f"CREATE VIEW t AS SELECT * FROM read_parquet({quote_literal(path)})")
        con.execute("SET lock_configuration = true")
        statement = _select_statement(con, sql)
        result = con.sql(statement.query)
        columns = result.columns
        # 원래 SQL을 한 번 평가하며 결과 행 수를 센다. 비결정적 조건도 행/건수가 같은 실행에서 나온다.
        counted = result.project("*, count(*) OVER () AS _nara_total_rows").limit(MAX_LIMIT).fetchall()
        total = counted[0][-1] if counted else 0
        rows = [[_value(value) for value in row[:-1]] for row in counted]
    except duckdb.InterruptException as exc:
        raise QueryTimeout(f"질의가 {timeout:g}초를 넘어 중단했습니다.") from exc
    except duckdb.Error as exc:
        raise QueryError(_reason(exc)) from exc
    finally:
        timer.cancel()
        timer.join()
        con.close()
    cut = [column for index, column in enumerate(columns)
           if any(isinstance(row[index], str) and len(row[index]) > SQL_CELL_LIMIT for row in rows)]
    return {
        "service_id": table.service_id, "table": table.table, "mode": "sql", "source": table.source_info(),
        "basis": _basis(table, total), "columns": columns,
        "rows": [[_cell(value, SQL_CELL_LIMIT) for value in row] for row in rows],
        "total_rows": total, "matched_rows": total, "truncated": total > len(rows),
        **({"cut_columns": cut} if cut else {}),
    }
