"""로컬 파일 표 질의 도구 등록."""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import Context

from . import outcome


def register_file_tool(mcp: Any, api: Any) -> None:
    @mcp.tool()
    async def query_file_data(
        service_id: str,
        ctx: Context,
        table: str = "",
        select: list[str] | None = None,
        where: list[dict[str, Any]] | None = None,
        group_by: list[str] | None = None,
        aggregates: list[dict[str, Any]] | None = None,
        order_by: list[dict[str, Any]] | None = None,
        limit: int = api.FILE_DEFAULT_ROWS,
        offset: int = 0,
        text_offset: int | None = None,
        request_id: str = "",
        sql: str = "",
    ) -> dict[str, Any]:
        """파일데이터(fileData_csv)를 전량 기준으로 거르고 집계한다. 표가 없으면 문서가 밝힌 포털 내려받기 주소에서 CSV·TSV·xlsx와 그 ZIP 묶음을 이 PC로 한도 안에서 받아 캐시한다.

        request_id: 한 요청(질문 하나)의 호출에 같은 값을 넣으면 이용허락범위 장부를 그 요청만 따로 모은다(get_license_report에 같은 값).

        xlsx 전량 질의·집계는 query_file_data를 먼저 쓰고, 표로 만들지 못하면(read_failed) call_public_api로 글을 읽는다.
        get_api_detail의 local_tables가 비어 있어도 쓸 수 있다.
        여러 단계 집계·비율·순위·기간 차이는 sql 하나로(표 이름 t, SELECT만, 결과 200행). 구조 인자와 함께 쓰지 않는다.
        table을 비우면 표가 하나일 때 그것을 쓴다.
        where: [{"column": "관리기관명", "op": "contains", "value": "단원"}]. op는 = != > >= < <= contains
        starts_with ends_with in is_null not_null이고 AND로만 묶는다(OR은 in).
        - =·!=·in은 값 전체가 같아야 하고, contains·starts_with·ends_with도 대소문자·공백을 구분한다(문자열 열만).
        - 크기 비교는 숫자·날짜 열만이고 날짜 값은 YYYY-MM-DD다.
        - 빈 칸(NULL)은 is_null·not_null(value 없음)로만 고른다. 다른 조건에는 맞지 않아 !=로 걸러도 빈 칸 행은 빠진다.
        값의 정확한 표기는 먼저 group_by: ["컬럼"], aggregates: [{"fn": "count"}]로 분포를 보고 고른다.
        aggregates: [{"fn": "count"}] 또는 [{"fn": "sum|avg|min|max", "column": "카메라대수"}].
        order_by: [{"column": "count", "desc": true}].
        limit: 결과 행 수 1~50(밖이면 고쳐 쓰고 limit_note로 알린다). offset: 건너뛸 결과 행 수. 결과가 잘리면(truncated)
        next_offset으로 다음 행을 받는다. basis에 출처와 일치 행 수가 있다. 0행이면 where 문자열 열에서 많이 나온 값을
        observed_values로 준다. 틀린 질의는 diagnosis에 표의 열과 op를 싣는다.
        셀은 80자에서 자르고 잘린 열을 cut_fields로 알린다. 긴 글은 select에 열 하나, where로 한 행을 고른 뒤
        text_offset=0으로 부르면 4000자씩 내고 text.next_offset·remaining_chars·sha256으로 이어 읽는다.
        """
        sid = await api.canonical_service_id(service_id)

        def done(answer: dict[str, Any], result: dict[str, Any] | None = None, table_info: dict[str, Any] | None = None,
                 offset: int = 0) -> dict[str, Any]:
            """모든 반환에 공통 판정을 얹는다. 기존 필드는 그대로 둔다."""
            judged = outcome.for_file(answer, result)
            scoped = outcome.value_scope_file(answer, result, table=table_info, offset=offset,
                                              where=bool(where)) if result is not None else None
            return outcome.attach("query_file_data", answer, judged, value_scope=scoped)

        if api.doc_type_of(sid) != api.LOCAL_TABLE_TYPE:
            wrong = await api.wrong_doc_type(sid)
            if wrong:
                return done(wrong)
            refusal = api.NOT_FILE_CSV if api.doc_type_of(sid) == api.FILE_API_TYPE else api.NOT_FILE_DATA
            return done({"service_id": sid, "ok": False, "diagnosis": {**refusal, "page_url": api.page_url(sid)}})
        base = f"/services/{api.quote(sid, safe=':')}/tables"
        acquired: dict[str, Any] = {"newly_fetched": False}
        try:
            listing = await api._files_request("GET", base)
        except api.LocalTableMissing:
            listing = {}
        tables = api.project_tables(listing)
        if not tables:
            # refinery는 저장 문서가 없는 PC에서도 돈다. 받을 주소는 Search 상세에서 읽어 요청에 싣는다.
            request = api.prepare_body(await api.service_detail(sid))
            if not request["files"]:
                return done(await api.no_local_table(sid))
            try:
                listing = await api._files_request("POST", f"/services/{api.quote(sid, safe=':')}/prepare", json=request, timeout=None)
            except api.LocalTableMissing:
                return done(await api.no_local_table(sid))
            except ValueError as exc:
                return done({"service_id": sid, "ok": False, "diagnosis": {
                    **api.NO_LOCAL_TABLE, "message": f"파일 받기 요청이 거절됐습니다: {exc}", "page_url": api.page_url(sid)}})
            acquired = {key: listing[key] for key in ("newly_fetched", "cache_hit", "failure_cached", "retry_after") if key in listing}
            if listing.get("ok") is False:
                diagnosis = dict(listing.get("diagnosis") or {**api.NO_LOCAL_TABLE, "message": "파일을 준비하지 못했습니다."})
                from .publicapi.service_key import redact_response_urls
                diagnosis = redact_response_urls(diagnosis)[0]
                if diagnosis.get("cause") == "read_failed":
                    diagnosis["next"] = "표로 만들지 못한 파일은 call_public_api로 그 문서의 내려받기 연산을 불러 내용을 읽으세요(xlsx는 fields=['content']·text_offset=0)."
                if diagnosis.get("cause") == "agency_download":
                    from .publicapi.seoul import dataset_id, enabled
                    if enabled() and dataset_id(sid, await api.service_detail(sid)):
                        diagnosis["next"] = "list_operations에서 서울 연산을 확인한 뒤 call_public_api로 조회하세요."
                return done({"service_id": sid, "ok": False, "acquisition": acquired,
                             "diagnosis": diagnosis})
            tables = api.project_tables(listing)
        if not tables and not listing:
            return done(await api.no_local_table(sid))
        if not tables:
            reasons = "; ".join(str(row.get("reason")) for row in api._dicts(listing.get("unavailable")))
            return done({"service_id": sid, "ok": False,
                         "diagnosis": {**api.NO_LOCAL_TABLE, "message": f"받은 파일을 표로 만들지 못했습니다: {reasons}",
                                       "page_url": api.page_url(sid)}})
        chosen = table.strip()
        if not chosen:
            if len(tables) != 1:
                return done({"service_id": sid, "ok": False, "error": "표가 여러 개입니다. table을 골라 다시 부르세요.",
                             "tables": tables, "acquisition": acquired})
            chosen = tables[0]["table"]
        body: dict[str, Any] = {
            key: value for key, value in {
                "select": select, "where": where, "group_by": group_by, "aggregates": aggregates, "order_by": order_by,
            }.items() if value is not None and (sql or value)
        }
        if sql:
            body["sql"] = sql
            if limit != api.FILE_DEFAULT_ROWS:
                body["limit"] = int(limit)
        else:
            body["limit"] = max(1, min(int(limit), api.FILE_ROWS_LIMIT))
        start = max(0, int(offset))
        if start:
            body["offset"] = start
        if text_offset is not None:
            body["text_offset"] = int(text_offset)
        try:
            result = await api._files_request("POST", f"{base}/{api.quote(chosen, safe='')}/query", json=body)
        except api.LocalTableMissing:
            return done({"service_id": sid, "ok": False, "error": f"표 {chosen}이(가) 없습니다.", "tables": tables})
        except ValueError as exc:
            columns = next((row["columns"] for row in tables if row["table"] == chosen), [])
            return done({"service_id": sid, "ok": False, "error": str(exc), "diagnosis": {
                "cause": "request", "next": "오류 문구가 가리킨 항목을 표의 열 이름·타입과 op에 맞춰 고쳐 다시 부르세요.",
                "columns": [f"{column['name']}({column['type']})" for column in columns], "ops": list(api.FILE_QUERY_OPS),
            }})
        if api.query_has_values(result):
            api._ledger.record(api.ledger_book(ctx, request_id), sid, source="로컬 표 질의 결과")
        answer = {"ok": True, **api.project_query(result)}
        answer["acquisition"] = acquired
        answer["source"]["newly_fetched"] = bool(acquired.get("newly_fetched"))
        if listing.get("unavailable"):
            answer["unavailable_files"] = listing["unavailable"]
        if not sql and body["limit"] != int(limit):
            answer["limit_note"] = f"limit {limit}은 1~{api.FILE_ROWS_LIMIT} 범위라 {body['limit']}로 바꿨습니다."
        if not sql and answer["truncated"] and "text" not in answer and int(result.get("matched_rows") or 0) > start + len(answer["rows"]):
            answer["next_offset"] = start + len(answer["rows"])
        if not sql and not api.query_has_values(result) and where:
            types = {column["name"]: column["type"]
                     for row in tables if row["table"] == chosen for column in row["columns"]}
            seen = await api.observed_values(base, chosen, where, types)
            if seen:
                answer["observed_values"] = seen
                answer["note"] = ("조건에 맞는 행이 없습니다. observed_values는 where 열에서 많이 나온 값(표 전체 기준)입니다."
                                  " 값 표기가 다르면 그 표기로 다시 거르고, 같으면 그 자료가 없다고 답하세요.")
        return done(answer, result, next((row for row in tables if row["table"] == chosen), None), start)
