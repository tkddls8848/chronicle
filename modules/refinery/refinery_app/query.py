"""로컬 표에 대한 구조화 질의와 읽기 전용 SQL 질의.

구조화 질의의 컬럼 이름은 그 표의 스키마(또는 집계 결과 컬럼)에 있는 것만 받아
큰따옴표로 인용하고, 값은 컬럼 타입으로 바꿔 검증한 뒤 파라미터로 바인딩한다. 질의마다 새 메모리
DuckDB 연결을 쓰고 5초가 지나면 중단한다. SQL 해석·격리는 sql_query가 맡는다.
"""

from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb

from .parquet import quote_ident, quote_literal
from .store import Manifest

# 파일데이터 둘 다 받는다. 포털이 같은 파일을 오픈API로도 주는 fileData_api도 파일 내려받기 주소로 읽는다.
SERVICE_ID = re.compile(r"^(fileData_csv|fileData_api):(\d{7,8})$")
TIMEOUT = 5.0
MAX_LIMIT = 200
DEFAULT_LIMIT = 50
MAX_SELECT = 30
MAX_IN = 100
CELL_LIMIT = 200
# 한 행·한 열의 긴 글을 이어 읽는 조각 크기. 셀 하나라 응답이 작다.
TEXT_CHUNK = 4000

QUERY_KEYS = frozenset({"select", "where", "group_by", "aggregates", "order_by", "limit", "offset", "text_offset"})
TEXT_OPS = frozenset({"contains", "starts_with", "ends_with"})
COMPARE_OPS = frozenset({">", ">=", "<", "<="})
EQUAL_OPS = frozenset({"=", "!="})
NULL_OPS = frozenset({"is_null", "not_null"})
ALL_OPS = TEXT_OPS | COMPARE_OPS | EQUAL_OPS | NULL_OPS | {"in"}
AGGREGATES = frozenset({"count", "sum", "avg", "min", "max"})
NUMERIC = frozenset({"integer", "float"})
ORDERED = NUMERIC | {"date", "timestamp"}
TYPE_NAMES = {"text": "문자열", "integer": "정수", "float": "실수", "date": "날짜(YYYY-MM-DD)", "timestamp": "시각(YYYY-MM-DD HH:MM:SS)"}
_INTEGER_TEXT = re.compile(r"^-?\d+$")


class QueryError(ValueError):
    """고칠 수 있는 잘못된 질의."""

    def __init__(self, message: str, *, statement_type: str | None = None):
        super().__init__(message)
        self.statement_type = statement_type


class NotFound(LookupError):
    """그 문서·표의 로컬 사본이 없다."""


class QueryTimeout(RuntimeError):
    """질의가 시간 한도를 넘었다."""


@dataclass(frozen=True)
class TableRef:
    service_id: str
    table: str
    name: str
    sheet: str | None
    fetched_at: str | None
    origin: str | None
    rows: int
    columns: tuple[tuple[str, str], ...]
    path: Path
    file_bytes: int | None = field(default=None, kw_only=True)

    @property
    def column_types(self) -> dict[str, str]:
        return dict(self.columns)

    def describe(self) -> dict[str, Any]:
        return {
            "table": self.table, "name": self.name, "sheet": self.sheet, "fetched_at": self.fetched_at,
            "origin": self.origin, "rows": self.rows, "bytes": self.file_bytes,
            "columns": [{"name": name, "type": column_type} for name, column_type in self.columns],
        }

    def source_info(self) -> dict[str, Any]:
        return {"name": self.name, "fetched_at": self.fetched_at, "origin": self.origin, "total_rows": self.rows,
                **({"bytes": self.file_bytes} if self.file_bytes is not None else {})}


@dataclass(frozen=True)
class Condition:
    column: str
    op: str
    value: Any = None


@dataclass(frozen=True)
class Aggregate:
    fn: str
    column: str | None = None

    @property
    def label(self) -> str:
        return "count" if self.fn == "count" else f"{self.fn}({self.column})"


@dataclass(frozen=True)
class Query:
    select: tuple[str, ...]
    where: tuple[Condition, ...]
    group_by: tuple[str, ...]
    aggregates: tuple[Aggregate, ...]
    order_by: tuple[tuple[str, bool], ...]
    limit: int
    offset: int
    # 정해지면 select 한 열·한 행의 글을 이 위치부터 TEXT_CHUNK자 읽는다.
    text_offset: int | None = None


@dataclass(frozen=True)
class SqlQuery:
    sql: str


def parse_service_id(service_id: str) -> str:
    match = SERVICE_ID.match(str(service_id).strip())
    if not match:
        raise QueryError("service_id는 fileData_csv:{문서번호} 또는 fileData_api:{문서번호} 꼴이어야 합니다.")
    return match.group(2)


def list_tables(manifest: Manifest, storage_dir: Path, service_id: str) -> tuple[list[TableRef], list[dict[str, Any]]]:
    """문서의 질의할 수 있는 표와, 표가 없는 파일의 사유."""
    api_id = parse_service_id(service_id)
    doc_type = service_id.strip().partition(":")[0]
    tables: list[TableRef] = []
    unavailable: list[dict[str, Any]] = []
    for key, entry in manifest.files.items():
        if entry.get("api_id") != api_id:
            continue
        unavailable.extend({"file": key, **member} for member in entry.get("unavailable_members") or [])
        if entry.get("fetch_status") != "ok" or entry.get("process_status") != "ok":
            reason = entry.get("process_error") or entry.get("fetch_error") or "아직 전처리하지 않았습니다"
            unavailable.append({"file": key, "name": entry.get("name"), "reason": reason})
            continue
        for table in entry.get("tables") or []:
            tables.append(TableRef(
                f"{doc_type}:{api_id}", table["table"], (entry.get("name") or key) +
                (" / " + table["archive_member"] if table.get("archive_member") else ""), table.get("sheet"),
                entry.get("fetched_at"), entry.get("origin"), int(table.get("rows") or 0),
                tuple((column["name"], column["type"]) for column in table.get("columns") or []),
                storage_dir / table["path"],
                file_bytes=entry.get("bytes"),
            ))
    if not tables and not unavailable:
        raise NotFound(f"{service_id.strip()}의 로컬 표가 없습니다.")
    return tables, unavailable


def coerce(value: Any, column_type: str, column: str) -> Any:
    if not isinstance(value, bool):
        if column_type == "text" and isinstance(value, (str, int, float)):
            return str(value)
        if column_type == "integer":
            if isinstance(value, int):
                return value
            if isinstance(value, float) and value.is_integer():
                return int(value)
            if isinstance(value, str) and _INTEGER_TEXT.match(value.strip()):
                return int(value.strip())
        if column_type == "float":
            if isinstance(value, (int, float)):
                return float(value)
            if isinstance(value, str):
                try:
                    return float(value.strip())
                except ValueError:
                    pass
        if column_type == "date" and isinstance(value, str):
            try:
                return date.fromisoformat(value.strip())
            except ValueError:
                pass
        if column_type == "timestamp" and isinstance(value, str):
            try:
                return datetime.fromisoformat(value.strip())
            except ValueError:
                pass
    raise QueryError(f"{column}: {TYPE_NAMES[column_type]} 값이 아닙니다: {value!r}")


def _list(value: Any, field: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise QueryError(f"{field}는 목록이어야 합니다.")
    return value


def _columns(value: Any, field: str, types: dict[str, str]) -> list[str]:
    names = []
    for name in _list(value, field):
        if not isinstance(name, str) or name not in types:
            raise QueryError(f"{field}: 표에 없는 컬럼입니다: {name!r}")
        names.append(name)
    return names


def _condition(item: Any, types: dict[str, str]) -> Condition:
    if not isinstance(item, dict):
        raise QueryError("where의 조건은 {column, op, value} 객체여야 합니다.")
    [column] = _columns([item.get("column")], "where", types)
    op = item.get("op")
    column_type = types[column]
    if op not in ALL_OPS:
        raise QueryError(f"where: 모르는 연산입니다: {op!r}")
    if op in NULL_OPS:
        return Condition(column, op)
    if op in TEXT_OPS and column_type != "text":
        raise QueryError(f"{column}: {op}는 문자열 컬럼에만 씁니다.")
    if op in COMPARE_OPS and column_type not in ORDERED:
        raise QueryError(f"{column}: 크기 비교는 숫자·날짜 컬럼에만 씁니다.")
    if op == "in":
        values = item.get("value")
        if not isinstance(values, list) or not values or len(values) > MAX_IN:
            raise QueryError(f"{column}: in의 값은 1~{MAX_IN}개 목록이어야 합니다.")
        return Condition(column, op, tuple(coerce(value, column_type, column) for value in values))
    return Condition(column, op, coerce(item.get("value"), column_type, column))


def _aggregate(item: Any, types: dict[str, str]) -> Aggregate:
    if not isinstance(item, dict) or item.get("fn") not in AGGREGATES:
        raise QueryError(f"aggregates의 fn은 {', '.join(sorted(AGGREGATES))} 중 하나입니다.")
    fn = item["fn"]
    if fn == "count":
        if item.get("column") is not None:
            raise QueryError("count는 column을 받지 않습니다(행 수를 셉니다).")
        return Aggregate("count")
    [column] = _columns([item.get("column")], "aggregates", types)
    if fn in ("sum", "avg") and types[column] not in NUMERIC:
        raise QueryError(f"{column}: {fn}는 숫자 컬럼에만 씁니다.")
    return Aggregate(fn, column)


def _int(value: Any, field: str, low: int, high: int | None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < low or (high is not None and value > high):
        limit = f"{low}~{high}" if high is not None else f"{low} 이상"
        raise QueryError(f"{field}는 {limit}의 정수여야 합니다.")
    return value


def parse_query(payload: Any, table: TableRef) -> Query | SqlQuery:
    if not isinstance(payload, dict):
        raise QueryError("질의는 JSON 객체여야 합니다.")
    if "sql" in payload:
        if len(payload) != 1:
            raise QueryError("sql은 구조 인자·다른 항목과 함께 쓸 수 없습니다.")
        sql = payload["sql"]
        if not isinstance(sql, str) or not sql.strip():
            raise QueryError("sql은 비어 있지 않은 SELECT 문자열이어야 합니다.")
        return SqlQuery(sql)
    unknown = set(payload) - QUERY_KEYS
    if unknown:
        raise QueryError(f"모르는 항목입니다: {', '.join(sorted(unknown))}")
    types = table.column_types
    select = tuple(_columns(payload.get("select"), "select", types))
    if len(select) > MAX_SELECT:
        raise QueryError(f"select는 최대 {MAX_SELECT}개입니다.")
    group_by = tuple(_columns(payload.get("group_by"), "group_by", types))
    aggregates = tuple(_aggregate(item, types) for item in _list(payload.get("aggregates"), "aggregates"))
    if group_by and select:
        raise QueryError("group_by를 쓰면 select는 비웁니다(결과 컬럼은 group_by와 집계입니다).")
    where = tuple(_condition(item, types) for item in _list(payload.get("where"), "where"))
    if group_by or aggregates:
        result = list(group_by) + [aggregate.label for aggregate in aggregates]
    else:
        result = list(select or [name for name, _ in table.columns][:MAX_SELECT])
    order_by = []
    for item in _list(payload.get("order_by"), "order_by"):
        if not isinstance(item, dict) or item.get("column") not in result:
            raise QueryError(f"order_by는 결과 컬럼({', '.join(result)}) 중에서 고릅니다.")
        order_by.append((item["column"], bool(item.get("desc", False))))
    limit = _int(payload.get("limit", DEFAULT_LIMIT), "limit", 1, MAX_LIMIT)
    offset = _int(payload.get("offset", 0), "offset", 0, None)
    text_offset = None
    if "text_offset" in payload:
        text_offset = _int(payload["text_offset"], "text_offset", 0, None)
        if len(select) != 1 or group_by or aggregates:
            raise QueryError("text_offset은 select에 열 하나만 두고 group_by·aggregates 없이 씁니다.")
    return Query(select, where, group_by, aggregates, tuple(order_by), limit, offset, text_offset)


def _where_sql(condition: Condition) -> tuple[str, list[Any]]:
    column = quote_ident(condition.column)
    if condition.op == "is_null":
        return f"{column} IS NULL", []
    if condition.op == "not_null":
        return f"{column} IS NOT NULL", []
    if condition.op == "in":
        return f"{column} IN ({', '.join('?' for _ in condition.value)})", list(condition.value)
    if condition.op in TEXT_OPS:
        return f"{condition.op}({column}, ?)", [condition.value]
    return f"{column} {condition.op} ?", [condition.value]


def _filter_sql(table: TableRef, query: Query) -> tuple[str, list[Any]]:
    """표 원본과 WHERE 절. 집계 전의 조건에 맞는 행이다."""
    parts = [_where_sql(condition) for condition in query.where]
    where = (" WHERE " + " AND ".join(sql for sql, _ in parts)) if parts else ""
    params = [value for _, values in parts for value in values]
    return f"FROM read_parquet({quote_literal(str(table.path))}){where}", params


def build_sql(table: TableRef, query: Query) -> tuple[str, list[Any], list[str]]:
    """LIMIT·ORDER BY를 뺀 질의, 파라미터, 결과 컬럼 이름."""
    source, params = _filter_sql(table, query)
    if query.group_by or query.aggregates:
        items = [quote_ident(column) for column in query.group_by]
        items += [
            ("count(*)" if a.fn == "count" else f"{a.fn}({quote_ident(a.column)})") + f" AS {quote_ident(a.label)}"
            for a in query.aggregates
        ]
        columns = list(query.group_by) + [a.label for a in query.aggregates]
        group = (" GROUP BY " + ", ".join(quote_ident(column) for column in query.group_by)) if query.group_by else ""
    else:
        columns = list(query.select or [name for name, _ in table.columns][:MAX_SELECT])
        items = [quote_ident(column) for column in columns]
        group = ""
    return f"SELECT {', '.join(items)} {source}{group}", params, columns


def _cell(value: Any, limit: int = CELL_LIMIT) -> Any:
    if isinstance(value, str):
        return value[:limit]
    if isinstance(value, (date, datetime)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    return value


def run_query(table: TableRef, query: Query | SqlQuery, timeout: float | None = None) -> dict[str, Any]:
    if isinstance(query, SqlQuery):
        from .sql_query import run_sql_query

        return run_sql_query(table, query.sql, TIMEOUT if timeout is None else timeout)
    sql, params, columns = build_sql(table, query)
    order = (
        " ORDER BY " + ", ".join(f"{quote_ident(column)}{' DESC' if desc else ''}" for column, desc in query.order_by)
        if query.order_by else ""
    )
    aggregated = bool(query.group_by or query.aggregates)
    con = duckdb.connect()
    timer = threading.Timer(timeout if timeout is not None else TIMEOUT, con.interrupt)
    timer.start()
    try:
        matched = con.execute(f"SELECT count(*) FROM ({sql})", params).fetchone()[0]
        if aggregated:
            source, filter_params = _filter_sql(table, query)
            filtered = con.execute(f"SELECT count(*) {source}", filter_params).fetchone()[0]
        else:
            filtered = matched
        rows = con.execute(f"{sql}{order} LIMIT ? OFFSET ?", [*params, query.limit, query.offset]).fetchall()
    except duckdb.InterruptException as exc:
        raise QueryTimeout(f"질의가 {timeout if timeout is not None else TIMEOUT:g}초를 넘어 중단했습니다.") from exc
    finally:
        timer.cancel()
        con.close()
    result = {
        "service_id": table.service_id,
        "table": table.table,
        "source": table.source_info(),
        "aggregated": aggregated,
        "filtered_rows": filtered,
        "matched_rows": matched,
        "columns": columns,
    }
    if query.text_offset is not None:
        if matched != 1:
            raise QueryError(f"긴 글 읽기는 where로 한 행만 골라야 합니다(지금 {matched}행).")
        value = rows[0][0] if rows else None
        text = value if isinstance(value, str) else "" if value is None else str(_cell(value))
        end = min(query.text_offset + TEXT_CHUNK, len(text))
        result["text"] = {"column": columns[0], "offset": query.text_offset, "chunk": text[query.text_offset:end],
                          "total_chars": len(text), "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                          "next_offset": end if end < len(text) else None}
        return result
    cut = [column for index, column in enumerate(columns)
           if any(isinstance(row[index], str) and len(row[index]) > CELL_LIMIT for row in rows)]
    result["rows"] = [[_cell(value) for value in row] for row in rows]
    result["truncated"] = query.offset + len(rows) < matched
    if cut:
        # 셀을 CELL_LIMIT자에서 잘랐다. 전문은 text_offset으로 한 행·한 열씩 읽는다.
        result["cut_columns"] = cut
    return result
