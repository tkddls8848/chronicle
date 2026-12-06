"""로컬 표의 안내와 질의 응답 축약."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .document_projection import MAX_FIELDS, _dicts


FILE_ROWS_LIMIT = 50
FILE_SQL_ROWS_LIMIT = 200
FILE_CELL_LIMIT = 80
TEXT_CHARS_LIMIT = 4000
FILE_DEFAULT_ROWS = 20
# 로컬 표를 만드는 유형은 파일데이터 둘(doc_types.FILE_DATA_TYPES)이다. 같은 파일을 오픈API로도 주는 fileData_api도 내려받기 주소로 받는다.
# 파일데이터가 아닌 문서(오픈API·표준데이터). 로컬 표가 없을 뿐이고 활용신청 안내는 맞지 않는다.
NOT_FILE_DATA = {
    "cause": "not_file_csv",
    "message": "query_file_data는 파일데이터(fileData_csv·fileData_api)의 로컬 표만 묻습니다. 이 문서는 파일데이터가 아닙니다.",
    "next": "list_operations로 연산을 고르고 call_public_api로 조회하세요.",
}
NO_LOCAL_TABLE = {
    "cause": "no_local_table",
    "message": "이 문서는 refinery로 받아 둔 로컬 표가 없습니다. call_public_api(파일 내려받기)는 앞 4MB까지 읽고"
               " CSV·JSON·XML만 행으로 읽습니다(다른 형식이면 그 형식을 알려 줍니다).",
    "next": "call_public_api로 읽어 보세요. 4MB를 넘는 파일을 전량 기준으로 답해야 하면 운영자가 refinery로 받아 둬야"
            " 한다고 알리세요.",
}
# 로컬 표도, 부를 내려받기 연산도 없다. refinery·call_public_api 대안을 권하지 않는다.
NO_LOCAL_TABLE_NO_DOWNLOAD = {
    "cause": "no_local_table",
    "message": "이 문서는 로컬 표도, 호출 가능한 파일 내려받기 연산도 없습니다.",
    "next": "문서 화면에서 파일 제공 여부와 형식을 확인하라고 알리세요.",
}
def _frame(operation: Any) -> dict[str, str]:
    """연산 명세의 필수 인자(서비스키·기관키 말고)를 예 값·기본값으로, 없으면 빈 칸으로 채운 호출 틀."""
    from .publicapi.spec import is_agency_key_param, is_key_param

    return {row["name"]: str(row.get("default") or row.get("example") or "") for row in operation.params
            if row.get("required") is True and not is_key_param(row["name"]) and not is_agency_key_param(row["name"])}


def quota_diagnosis(diagnosis: dict[str, Any], service_id: str, operations: list[Any], now: datetime) -> dict[str, Any]:
    """하루 수신 상한(daily_requests·daily_bytes) 거절에 다음 단계를 붙인다.

    판정은 문서의 연산 구조뿐이다. 제공기관 사이트에서 받는 문서가 아니고 행으로 읽을 수 있는 내려받기 연산이 하나 이상 있으면
    같은 문서를 call_public_api로 읽는 길(alternative)을 주고, 없으면 상한이 풀리는 시각(retry_at, UTC 날짜 경계)만 준다.
    """
    from .publicapi.spec import non_tabular_extension

    resets = (now.astimezone(timezone.utc) + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    usable = [row for row in operations if row.file_info.get("delivery") != "agency" and not non_tabular_extension(row.file_info)]
    if usable:
        operation = usable[0].operation_id
        return {**diagnosis, "retry_at": resets.isoformat(),
                "alternative": {"tool": "call_public_api", "service_id": service_id, "operation_id": operation,
                                "params": _frame(usable[0])},
                "next": f"오늘 파일 수신 상한에 걸려 표를 받지 못했습니다. 같은 문서를 call_public_api(service_id={service_id},"
                        f" operation_id={operation}, params는 alternative.params)로 한 번에 읽을 수 있습니다(앞 4MB까지, CSV·JSON·XML만 행으로 읽고 전량 집계는 아닙니다)."
                        f" 전량 질의는 {resets.isoformat()} 이후에 query_file_data로 다시 부르세요."}
    return {**diagnosis, "retry_at": resets.isoformat(),
            "next": f"오늘 파일 수신 상한에 걸렸고 같은 문서를 읽을 다른 연산이 없습니다. {resets.isoformat()} 이후에 다시 부를 수 있다고"
                    " 알리고, 그 전에는 이 문서의 값을 확인하지 못했다고 답하세요."}


def no_local_table_by_extension(extension: str) -> dict[str, str]:
    """화면의 확장자가 행으로 읽을 수 없는 형식일 때의 no_local_table. 읽지 못할 대안을 권하지 않는다."""
    return {"cause": "no_local_table",
            "message": f"이 문서는 로컬 표가 없고, 화면의 파일 형식이 {extension}라 표로 읽을 수 없습니다(call_public_api·refinery 모두).",
            "next": "다시 부르지 말고 그 형식을 밝혀 문서 화면에서 내려받아 보라고 알리세요."}


# where에 쓰는 비교. refinery 질의 계약(refinery_app/query.py)과 같다.
FILE_QUERY_OPS = ("=", "!=", ">", ">=", "<", "<=", "contains", "starts_with", "ends_with", "in", "is_null", "not_null")
# 0행일 때 실제 값을 보일 where 열 수와 열마다 값 수.
OBSERVED_COLUMNS = 3
OBSERVED_VALUES = 5


def prepare_body(detail: dict[str, Any]) -> dict[str, Any]:
    """refinery 준비 요청 본문. Search 상세가 밝힌 내려받기 주소·이름과 제공형태만 싣는다.

    refinery는 저장 문서를 읽지 않고(이 PC에는 그 폴더가 없다) 이 본문의 주소만 받는다. 포털 파일 내려받기 주소인지는
    받는 쪽이 검사하므로 여기서 거르지 않는다. 상세에 주소가 없으면 files는 빈 목록이다.
    """
    files = [{"url": row["url"], **({"name": row["summary"]} if isinstance(row.get("summary"), str) else {})}
             for row in _dicts(detail.get("endpoints")) if isinstance(row.get("url"), str) and row["url"]]
    body: dict[str, Any] = {"files": files}
    info = detail.get("file_info") if isinstance(detail.get("file_info"), dict) else {}
    if info.get("delivery") in ("agency", "portal"):
        body["delivery"] = info["delivery"]
    if isinstance(info.get("agency_url"), str) and info["agency_url"]:
        body["agency_url"] = info["agency_url"]
    return body


def project_tables(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "table": str(row.get("table") or ""),
            "sheet": row.get("sheet"),
            "rows": row.get("rows"),
            "fetched_at": row.get("fetched_at"),
            "bytes": row.get("bytes"),
            "name": row.get("name"),
            "origin": row.get("origin"),
            "columns": [
                {"name": str(column.get("name") or ""), "type": str(column.get("type") or "")}
                for column in _dicts(row.get("columns"))[:MAX_FIELDS]
            ],
            **({key: row[key] for key in ("name", "origin", "modified_at", "encoding", "dropped_rows") if key in row}
               if row.get("origin") == "local_csv" else {}),
        }
        for row in _dicts(payload.get("tables"))
    ]


def _cut(text: str, limit: int) -> str:
    """길이만 자른다. 로컬 표의 값은 그대로 where에 넣어 거르므로 공백을 줄이지 않는다."""
    return text if len(text) <= limit else text[:limit] + "…"


def project_query(payload: dict[str, Any]) -> dict[str, Any]:
    source = payload.get("source") if isinstance(payload.get("source"), dict) else {}
    stamp = f"받은 시각 {source['fetched_at']}" if source.get("fetched_at") else "받은 시각 미확인"
    label = "로컬 사본 기준"
    if source.get("origin") == "local_csv":
        label = "로컬 CSV 기준"
        stamp = f"파일 수정 시각 {source.get('modified_at') or '미확인'}, {stamp}"
    excluded = f", 형식이 맞지 않는 {source['dropped_rows']}행 제외" if source.get("dropped_rows") else ""
    columns = [str(column) for column in payload.get("columns") or []]
    text = payload.get("text") if isinstance(payload.get("text"), dict) else None
    sql = payload.get("mode") == "sql"
    row_limit = FILE_SQL_ROWS_LIMIT if sql else FILE_ROWS_LIMIT
    source_rows = [row for row in payload.get("rows") or [] if isinstance(row, list)][:row_limit]
    rows = [[_cut(cell, FILE_CELL_LIMIT) if isinstance(cell, str) else cell for cell in row] for row in source_rows]
    # 이 서버가 자른 열과 표 질의 서버의 cut_columns. 잘린 셀을 전부로 읽지 않게 한다.
    cut = [column for index, column in enumerate(columns)
           if any(index < len(row) and isinstance(row[index], str) and len(row[index]) > FILE_CELL_LIMIT
                  for row in source_rows)]
    cut += [str(column) for column in payload.get("cut_columns") or [] if str(column) not in cut]
    if text is not None:
        chunk = str(text.get("chunk") or "")
        end = int(text.get("offset") or 0) + len(chunk)
        rows = [[chunk]]
    projected = {
        "service_id": str(payload.get("service_id") or ""),
        "table": str(payload.get("table") or ""),
        "source": {key: source.get(key) for key in ("name", "origin", "fetched_at", "bytes", "total_rows")},
        "basis": (
            f"{label}: {source.get('name')}({stamp}{excluded}), 전체 {source.get('total_rows')}행 중 "
            + (
                # 집계면 결과 행 수는 그룹 수다. 조건에 맞는 원본 행 수를 따로 밝힌다.
                f"조건에 맞는 {payload.get('filtered_rows')}행을 집계해 결과 {payload.get('matched_rows')}행"
                if payload.get("aggregated") else f"{payload.get('matched_rows')}행 일치"
            )
        ),
        "columns": columns,
        "rows": rows,
        "truncated": bool(payload.get("truncated")) or bool(cut),
    }
    if sql:
        projected.update(mode="sql", basis=str(payload.get("basis") or ""), total_rows=payload.get("total_rows"))
    if text is not None:
        total = int(text.get("total_chars") or 0)
        projected["truncated"] = text.get("next_offset") is not None
        projected["text"] = {"column": text.get("column"), "offset": text.get("offset"), "total_chars": total,
                             "next_offset": text.get("next_offset"), "remaining_chars": max(total - end, 0),
                             "sha256": text.get("sha256")}
    elif cut:
        projected["cut_fields"] = cut[:10]
        projected["cut_note"] = ("잘린 SQL 결과 셀이 있습니다. sql에서 필요한 문자열 구간만 선택해 다시 조회하세요." if sql else
                                 "잘린 셀이 있습니다. 전문은 select에 그 열 하나, where로 한 행을 고르고 text_offset=0부터"
                                 " text.next_offset으로 이어 읽으세요(같은 sha256일 때만 합칩니다).")
    return projected


def query_has_values(payload: dict[str, Any]) -> bool:
    """1행 이상 일치한 질의인가. 집계는 결과 행이 있어도 조건에 맞는 원본 행 수로 본다(count 0도 한 행이다)."""
    matched = payload.get("filtered_rows") if payload.get("aggregated") else payload.get("matched_rows")
    return (bool(payload.get("rows")) or isinstance(payload.get("text"), dict)) and matched != 0
