"""정규화한 행을 Parquet으로 쓴다.

UTF-8 CSV 임시 파일로 쓰고, DuckDB가 모든 칸을 문자열로 읽은 뒤 판별한 타입으로 CAST해 쓴다.
값은 ColumnTracker가 이미 그 타입에 맞는지 확인했으므로 CAST가 실패하지 않는다.
"""

from __future__ import annotations

import csv
import os
from pathlib import Path
from typing import Iterable

import duckdb

from .store import new_temp

SQL_TYPES = {"integer": "BIGINT", "float": "DOUBLE", "date": "DATE", "timestamp": "TIMESTAMP", "text": "VARCHAR"}


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def quote_literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def write_parquet(target: Path, header: list[str], types: list[str], rows: Iterable[list[str | None]]) -> int:
    """행을 쓰고 행 수를 돌려준다. 결측(None)은 빈 칸으로 쓰고 DuckDB가 NULL로 읽는다."""
    csv_temp = new_temp(target.parent)
    parquet_temp = new_temp(target.parent)
    parquet_temp.unlink()  # 이름만 잡는다. DuckDB가 새로 쓴다.
    count = 0
    try:
        with csv_temp.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(header)
            for row in rows:
                writer.writerow(["" if value is None else value for value in row])
                count += 1
        columns = ", ".join(
            quote_ident(name) if column_type == "text"
            else f"CAST({quote_ident(name)} AS {SQL_TYPES[column_type]}) AS {quote_ident(name)}"
            for name, column_type in zip(header, types)
        )
        source = (
            f"read_csv({quote_literal(str(csv_temp))}, header=true, all_varchar=true, "
            "delim=',', quote='\"', escape='\"')"
        )
        con = duckdb.connect()
        try:
            con.execute(
                f"COPY (SELECT {columns} FROM {source}) TO {quote_literal(str(parquet_temp))} "
                "(FORMAT parquet, COMPRESSION zstd)"
            )
        finally:
            con.close()
        with parquet_temp.open("rb+") as handle:
            os.fsync(handle.fileno())
        os.replace(parquet_temp, target)
    finally:
        csv_temp.unlink(missing_ok=True)
        parquet_temp.unlink(missing_ok=True)
    return count
