"""공공 API GET 조회 도구 등록."""

from __future__ import annotations

import dataclasses
from typing import Any

from mcp.server.fastmcp import Context

from . import axis_memory, outcome


def register_call_tool(mcp: Any, api: Any) -> None:
    async def call_public_api(
        service_id: str,
        operation_id: str,
        ctx: Context,
        params: dict[str, str | int | float] | None = None,
        match: dict[str, str | int | float] | None = None,
        fields: list[str] | None = None,
        sweep: dict[str, str | int] | None = None,
        max_pages: int | None = None,
        text_offset: int | None = None,
        row_offset: int = 0,
        aggregates: dict[str, list[str]] | None = None,
        group_by: list[str] | None = None,
        send_without: list[str] | None = None,
        request_id: str = "",
        page_start: int | None = None,
        page_count: int = 5,
        retry_failed: bool = False,
    ) -> dict[str, Any]:
        """공공 API를 실제로 조회한다(GET, 읽기 전용).

        서버는 역할이 확인된 열만 스스로 집계한다.
        그 밖의 열은 뜻을 확인한 뒤 aggregates로 sum·mean·median·min·max를 최대 5열에 요청하고 group_by 1~2열로 묶는다(최대 50묶음, 수신 후 match 일치 행 전체, 추가 수신 없음).
        aggregates 모양 예: {"열이름": ["sum"]}.

        request_id: 한 요청(질문 하나)의 호출에 같은 값을 넣으면 이용허락범위 장부를 그 요청만 따로 모은다(get_license_report에 같은 값).

        service_id·operation_id는 list_operations에서 고른다. params는 그 연산의 요청인자 이름과 값이다
        검색의 detail_items[].detail_call이 있으면 그 연산·인자를 쓸 수 있다. 필수 입력·시점·현재 조건 검증은 같다.
        (예: {"pageNo": 1, "numOfRows": "10", "type": "json"}, 수는 글자로 바꾸고 앞뒤 공백은 뗀다). 서비스키는 넣지 않는다.
        send_without: 다른 인자가 대신한다고 판단한 빈 필수 인자 이름 목록을 명시해 한 번 보내 본다(명세상 필수·빈 값만, 서비스키·기관키 제외). 성공은 기존 생략 경험에 기록한다.
        보낸 인자와 이름이 같은 출력 열에 다른 값이 오면 summary.unfiltered_params로 표기 차이를 알린다.
        match: 응답 행을 서버가 전체 응답에서 먼저 거른다. 필드 이름 -> 값, `|`는 대안, `*`는 어디서나 0자 이상의
        아무 글자다(예: {"umdNm": "천호동", "jibun": "123|123-*", "addr": "*광주*남구*"}). `>0`·`<=40`·`1..60`은 수로,
        날짜 값은 날짜로, 시각이 붙으면 시각까지 비교한다(예: {"monthlyRent": ">0", "종료일": ">=2026-10-16", "기준일":
        "2026-01-01..2026-03-31", "관측시각": ">=2026-10-24 12:00"}). 날짜만 주면 그날 전체와 맞는다. 비교 기호 뒤 값을
        수·날짜·시각으로 못 읽으면 보내기 전에 거절한다.
        Search가 날짜로 확정한 열은 exact의 각 | 대안도 날짜 형식을 맞추고 달력 검증한다(YYYY-MM-DD와 YYYYMMDD).
        빈 값 ""은 빈 칸과 맞는다(예: 해제되지 않은 거래만 {"cdealType": ""}). 미리보기가 잘려도 원하는 행을 놓치지 않는다. 0건이면 summary.observed_values에 match 열에서 본 값이 있다.
        fields: 남길 열 이름(예: ["dealYear", "dealMonth", "dealAmount", "excluUseAr"]). sweep 인자 이름(DEAL_YMD)을
        넣으면 그 기간 열을 그 자리에 둔다.
        상세 본문에 부속 목록이 있어도 본문을 한 행으로 보존한다. 자격·선정 기준이 없다고 단정하기 전에 본문 필드를 확인한다.
        summary.document_links가 있으면 같은 service_id·request_id로 read_agency_document에 link_id를
        넣어 지침서·고시 원문을 읽고 match로 답 쪽을 찾는다. URL을 직접 넣지 않는다. 링크는 300초 유효·최대 20개다.
        긴 안내문·서식 링크가 잘리면 fields에 한 필드만 지정하고 text_offset=0으로 다시 부른다(한 행만 가능).
        최대 4000자를 공백·줄바꿈 그대로 내고 summary.text.next_offset이 있으면 그 값으로 이어 읽는다.
        각 호출은 기관을 다시 조회하므로 summary.text.sha256이 같을 때만 조각을 합친다.
        기준 연도·서비스 ID를 확인하며, 여러 행이면 match로 한 행을 고른다.
        max_pages: 시작 쪽을 포함해 이어 받을 쪽수 상한(최대 10). 기본은 match·sweep이 있으면 3, 없으면 1이다.
        2 이상을 주면 match 없이도 다음 쪽을 이어 받아 합친다. 쪽은 그 연산이 밝힌 쪽 인자(pageNo·pageIndex·page
        등)로 넘기고, 같은 쪽이 다시 오면 멈춘다. params의 쪽 번호는 그 쪽부터 시작한다는 뜻이다. max_pages를 주지
        않으면 match 일치 행 50개를 채울 때 멈추고, 주면 건수·통계를 위해 그 쪽수까지 다 받는다. 전체 건수가 없는 API가 쪽을 가득 채우면 summary.more_possible과 note로
        더 있을 수 있다고 알린다.
        summary.pages는 정상 수신한 쪽수, attempted_pages는 실패·반복을 포함한 시도 쪽수다. too_large 부분실패는
        쪽 크기를 줄여 수동 재개하되, 기존 쪽 번호에서 같은 자료 위치가 되도록 새 쪽 번호도 직접 환산한다.
        rows는 최대 50행·셀 80자이고 summary.returned_rows는 반환 행 수, provider_requests는 이번 기관 GET 수다.
        행·summary·groups·진단 전체의 UTF-8 JSON 표시 예산은 24KiB다(원자료 수신 상한과 별개).
        50행 또는 표시 예산을 넘으면 실제 반환 행에 맞춘 summary.selected_rows(전체 고른 행)·next_row_offset·result_sha256이 있다. 같은 인자·match·
        fields·sweep·max_pages에 row_offset=next_row_offset을 더해 다시 부르면 뒤쪽 행을 받는다(같은 응답은 캐시에서 꺼낸다).
        result_sha256이 앞 호출과 다르면 자료가 바뀐 것이니 row_offset=0부터 다시 읽는다. 이것은 이미 받은 행의 표시 창이고,
        기관에서 아직 받지 않은 행(unscanned_rows)은 쪽 인자로 받는다.
        선택이 50행 또는 표시 예산을 넘으면 summary.export에 축약 없는 UTF-8 BOM CSV의 절대 경로가 있다.
        사용자가 전체 목록을 요청했고 summary.export가 있으면 파일 경로·행 수·유효시간·partial 여부를 답에 적고 표시 창을 모두 넘겨 읽지 않는다. 추가 기관 조회는 없다.
        partial_source이면 전체 원천이 아닌 받은 범위 전체다. 파일은 수신시각 기준 최대 {export_ttl_seconds}초 보관한다.
        요약 또는 한 행도 예산에 담지 못하면 display_budget 실패다. fields·match로 줄이고 긴 본문은 text_offset으로 읽는다.
        sweep: 한 인자를 기간 범위로 나눠 차례로 부르고 합친다. {"param": "DEAL_YMD", "from": "202401",
        "to": "202609"}처럼 YYYYMM 또는 YYYY, 최대 36개. 연산 요약(plan)에 「기간 나눠 부르기」가 있으면 param을
        생략해도 된다. 보내는 값은 그 인자의 형식(YYYYMMDD·YYYY-MM 등)에 맞추고, 단위가 맞지 않으면(일 단위 인자에
        월 범위) 부르기 전에 거절한다. 기간 범위의 시작·끝 인자면 기간마다 양쪽을 함께 바꾼다(summary.swept_params).
        행마다 그 인자 열이 붙고 summary.periods에 기간별 결과, summary.units에 수치 단위가 있다. 합친 행이 50행을
        넘으면 기간마다 고르게(최근 기간 우선) 골라 rows에 담고 summary.rows_note에 일부만 담은 기간을 적는다.
        분당 한도로 기다렸으면 summary.waited_seconds에 기다린 초가 있다.
        파일데이터(fileData_api·fileData_csv)는 키 없이 CSV·JSON·XML 파일을 받아 행으로 돌려준다. summary에 전체 응답의
        건수·수치 통계가 있다(numeric_fields: 역할 확인 후 소계·합계·위 단위 행과 결측 표시 -999를 빼고 세며, 확인된 비가산 열은 합
        대신 평균. date_fields는 날짜 열의 처음·마지막 값, constant_fields는 모든 행이 같은 열, period_note는 관측 역할이나
        조회 기간 결속이 확인된 여러 기간의 합계 주의). 역할 미확인 날짜는 기간 경고에 쓰지 않는다.
        명시 단위가 여럿이면 by_unit으로 나누고, 단위 대응이 모호하면 합·평균·극값을 보류한다.
        일반 API 응답은 1MB, 파일 표는 4MB이며 잘린 표는 summary.partial_file로 알리고 전체 건수는 없다(화면값 file_total_rows).
        PDF·HWPX·DOCX·ODT·PPTX·xlsx는 20MiB까지 본문을 content로 읽어 fields=["content"]·text_offset=0부터 이어 읽고
        match={"content":"*낱말*"}로 주변을 찾는다(PDF 조각은 summary.document.page_range, 옛 HWP는 PrvText 일부).
        문서 match는 text_offset 생략 시에도 긴 본문 창으로 보이며 같은 match·fields에 summary.text.next_offset을 더해 구간 단위로 이어 읽는다.
        포털 PDF는 page_start(1부터 물리 쪽)·page_count(기본 5, 최대 10)로 파싱 범위를 제한한다.
        명시한 쪽 범위는 전체 match 작업이 돌고 있어도 먼저 읽어 바로 돌려준다.
        summary.document.progress의 완료·실패·미처리 쪽과 resume 인자로 이어 읽는다. processing이면 같은 범위로
        진행을 확인한다. 완료 쪽·원본은 조회기 메모리에서 재사용하고 실패 쪽은 retry_failed=true로만 재시도한다.
        쪽 범위 없이 match={"content":"*낱말*"}를 주면 전체 문서(최대 1000쪽)를 찾아 matched_pages를 낸다.
        processing이면 같은 인자로 진행을 확인하며 search_complete=false인 결과를 전체 부재로 해석하지 않는다.
        쪽 범위를 주면 그 범위 안에서만 찾는다. 부분 본문을 전체 문서로 해석하지 않는다.
        xlsx 전량 질의·집계는 query_file_data를 먼저 쓰고, 표로 만들지 못하면(read_failed) call_public_api로 글을 읽는다. truncated는 행·셀을 보여 주려고 줄였다는 뜻이고 cut_fields가 80자에서 자른
        열이다. 큰 파일데이터의 구조는 get_api_detail의 file_profiles가 있으면
        다운로드 없이 참고할 수 있다(수집 당시 샘플 기준 통계이며 모집단 추정이 아님).
        summary.now_kst는 지금 한국 시각이다(오늘·내일·예보 발표 시각을 셀 때 쓴다). summary.document_notes가 있으면
        (합성데이터·데이터안심구역 샘플·제공 중단 공지) 답에 그 사실을 밝힌다.
        기관이 쪽 크기 상한이나 일 단위 조회 기간 상한을 밝혔거나, 0건인데 보낸 지역 이름이 개편 전
        이름이면 서버가 그 인자만 고쳐 한 번 다시 부른다. 그때 summary.retried에 바꾼 인자·보낸 값·고친 값이 있으니 답에
        줄인 범위나 바꾼 이름을 밝힌다.
        """
        from .publicapi.caller import MissingServiceKeyError, RowSelection
        from .publicapi.summaries import _validate_aggregates

        sid = service_id.strip()
        try:
            _validate_aggregates(aggregates, group_by)
            aggregate_args = {"aggregates": aggregates} if aggregates else {}
            if page_start is not None or page_count != 5 or retry_failed:
                if sweep:
                    raise ValueError("PDF 쪽 범위는 sweep과 함께 쓰지 않습니다.")
                aggregate_args.update(page_start=page_start, page_count=page_count, retry_failed=retry_failed)
            if send_without is not None:
                aggregate_args["send_without"] = send_without
            if group_by is not None:
                aggregate_args["group_by"] = group_by
            if text_offset is not None and (text_offset < 0 or len(fields or []) != 1):
                raise ValueError("text_offset은 0 이상이고 fields에 한 필드만 지정해야 합니다.")
            if row_offset < 0 or (row_offset and text_offset is not None):
                raise ValueError("row_offset은 0 이상이고 text_offset과 함께 쓸 수 없습니다.")
            sid = await api.canonical_service_id(sid)
            caller = api._caller_for(ctx)
            values = {str(key): str(value) for key, value in (params or {}).items()}
            match = {str(key): str(value) for key, value in match.items()} if match else None
            selection = RowSelection.build(match, fields)
            if watch := axis_memory.watch_field(sid, operation_id.strip()):
                # 분류축을 세는 열은 행 선택 전의 전체 응답에서 읽는다(match·fields를 써도 센다).
                selection = dataclasses.replace(selection, watch=watch)
            operation = None
            operation_checked = False
            if sweep:
                sweep = {str(key): str(value) for key, value in sweep.items()}
                if not sweep.get("from") or not sweep.get("to"):
                    raise ValueError('sweep에는 from·to가 필요합니다(예: {"param": "DEAL_YMD", "from": "202401", "to": "202609"}).')
                result = await caller.sweep(
                    sid, operation_id.strip(), values,
                    sweep.get("param", "").strip(), sweep["from"], sweep["to"], selection, max_pages=max_pages, **aggregate_args,
                )
            else:
                result = await caller.call(sid, operation_id.strip(), values, selection, max_pages=max_pages, **aggregate_args)
                if not result.ok:
                    operation_checked = True
                    try:
                        operations, _ = await caller.operation_listing(sid)
                        operation = next((row for row in operations if row.operation_id == result.operation_id), None)
                    except (ValueError, api.SearchUnavailable):
                        pass
                plan = None if send_without else api.retry_plan(result, values, operation=operation)
                if plan:
                    fixed, retried = plan
                    first_requests = (result.summary or {}).get("provider_requests", 0)
                    first_waited = result.waited_seconds or (result.summary or {}).get("waited_seconds", 0)
                    first_retries = (result.summary or {}).get("per_second_retries", 0)
                    retried["first"] = (api.diagnose(result, values, operation=operation) or {}).get("cause", "")
                    retried["first_error"] = str(result.error or "")
                    retried["first_status"] = result.status
                    if (result.summary or {}).get("provider_result"):
                        retried["first_provider_result"] = result.summary["provider_result"]
                    try:
                        result = await caller.call(sid, operation_id.strip(), fixed, selection, max_pages=max_pages, **aggregate_args)
                    except ValueError as exc:
                        exc.provider_requests = getattr(exc, "provider_requests", 0) + first_requests
                        exc.waited_seconds = getattr(exc, "waited_seconds", 0) + first_waited
                        exc.per_second_retries = getattr(exc, "per_second_retries", 0) + first_retries
                        exc.retried = retried
                        raise
                    values = fixed
                    summary = dict(result.summary or {})
                    summary["provider_requests"] = summary.get("provider_requests", 0) + first_requests
                    waited = (result.waited_seconds or summary.get("waited_seconds", 0)) + first_waited
                    if waited >= 1:
                        summary["waited_seconds"] = round(waited)
                    if first_retries:
                        summary["per_second_retries"] = summary.get("per_second_retries", 0) + first_retries
                    summary["retried"] = retried
                    result = api.replace(result, summary=summary, waited_seconds=waited)
        except ValueError as exc:
            # 요청을 보내기 전에 거절한 사유다. 키가 들어 있지 않은 문장이라 그대로 알린다.
            requests = getattr(exc, "provider_requests", 0)
            rejected = {"service_id": sid, "operation_id": operation_id, "ok": False, "error": str(exc),
                        "summary": {"provider_requests": requests, "returned_rows": 0}}
            waited = getattr(exc, "waited_seconds", 0)
            if waited >= 1:
                rejected["summary"]["waited_seconds"] = round(waited)
            if retries := getattr(exc, "per_second_retries", 0):
                rejected["summary"]["per_second_retries"] = retries
            if retried := getattr(exc, "retried", None):
                rejected["summary"]["retried"] = retried
            cause = getattr(exc, "cause", "request")
            next_step = {"agency_key": "기관에서 발급한 키와 이용 방법을 확인하세요. data.go.kr 키로는 부를 수 없습니다.",
                         "invalid_operation": "get_api_detail·list_operations의 정확한 operation_id를 확인하세요.",
                         "file_format": "다시 부르지 말고 그 형식을 밝혀 문서 화면(page_url)에서 내려받아 보라고 알리세요.",
                         "request": "명세의 필수 인자·예시값과 match·fields·sweep·max_pages를 확인하세요.",
                         "not_found": "search_api_docs로 문서를 다시 찾아 결과의 service_id를 그대로 쓰세요.",
                         "wrong_doc_type": "message에 적힌 정식 service_id로 다시 부르세요."}.get(cause,
                         "오류 문구와 요청한 조건을 확인하세요.")
            key_host, key_param = getattr(exc, "key_host", ""), getattr(exc, "key_param", "")
            if cause == "agency_key" and key_host and key_param:
                next_step = api.AGENCY_KEY_HINT.format(host=key_host, param=key_param)
            if getattr(exc, "seoul_openapi", False):
                from .publicapi.seoul import next_step as seoul_next
                next_step = getattr(exc, "seoul_next", "") or seoul_next(cause, missing_key=getattr(exc,"seoul_key_missing",False))
            rejected["diagnosis"] = {"cause": cause, "sent": bool(requests), "message": str(exc),
                                     "next": next_step, "page_url": api.page_url(getattr(exc, "service_id", sid))}
            if isinstance(exc, MissingServiceKeyError):
                rejected["diagnosis"] = {"cause": "configuration", "sent": False, "message": "서비스키가 설정되지 않았습니다.",
                                         "next": api.LOCAL_KEY_HINT,
                                         "page_url": api.page_url(sid)}
            # 보내기 전에 거절했거나 기관 거절로 끝난 호출의 판정. 거절 사유는 기존 diagnosis.cause에서 그대로 옮긴다.
            return outcome.attach("call_public_api", rejected, outcome.for_call(rejected))
        if send_without:
            result = api.replace(result, summary={**(result.summary or {}), "send_without": send_without})
        if api.has_values(result):
            if result.summary.get("seoul_openapi"):
                api._ledger.record(api.ledger_book(ctx, request_id), sid, source="서울특별시 공공데이터")
            else:
                source = "파일 데이터·본문" if api.doc_type_of(sid) in api.FILE_DATA_TYPES else "API 조회 응답"
                api._ledger.record(api.ledger_book(ctx, request_id), sid, source=source)
        if not operation_checked and (not result.ok or result.summary.get("unknown_fields")
                                      or (api.diagnose(result, values) or {}).get("cause") in ("empty", "no_data")):
            # 실패 진단도 같은 연산의 명세를 쓴다. 목록 조회는 기관 GET을 보내지 않는다.
            try:
                operations, _ = await caller.operation_listing(sid)
                operation = next((row for row in operations if row.operation_id == result.operation_id), None)
            except (ValueError, api.SearchUnavailable):
                pass
        if result.ok and (documents := getattr(caller, '_response_documents', None)):
            links = documents.issue(result, api.ledger_book(ctx, request_id))
            if links:
                result = api.replace(result, summary={**result.summary, 'document_links': links})
        if result.ok and text_offset is None:
            counted = axis_memory.observe(result, values)
            if counted or "watched_values" in result.summary:
                summary = {key: value for key, value in result.summary.items() if key != "watched_values"}
                result = api.replace(result, summary={**summary, **({"axes": counted} if counted else {})})
        projected = api.project_call(result, values, text_offset=text_offset, row_offset=row_offset, operation=operation)
        if result.ok and text_offset is None and not result.summary.get("document"):
            from .call_projection import FILE_ROWS_LIMIT, selected_rows
            from .publicapi.service_key import redact_response_urls
            from .result_delivery import ResultExports

            rows = selected_rows(result)
            first_window = api.project_call(result, values, operation=operation) if row_offset and len(rows) <= FILE_ROWS_LIMIT else projected
            if rows and (len(rows) > FILE_ROWS_LIMIT or first_window["summary"].get("display_budget_bytes") or
                         (first_window.get("diagnosis") or {}).get("cause") == "display_budget"):
                try:
                    store = getattr(caller, "_result_exports", None)
                    if store is None:
                        store = caller._result_exports = ResultExports()
                    conditions = {"params": values, "match": match, "fields": fields, "sweep": sweep,
                                  "max_pages": max_pages, "send_without": send_without}
                    conditions, _ = redact_response_urls(conditions)
                    # 조건 원문은 저장하지 않는다. URL·인증값은 응답과 같은 규칙으로 가린 뒤 지문화한다.
                    import json
                    conditions = json.loads(caller._mask(json.dumps(conditions, ensure_ascii=False)))
                    exported = store.create(result, rows, conditions, api.ledger_book(ctx, request_id))
                    summary = {**result.summary, "export": exported}
                except (OSError, ValueError) as exc:
                    # 파일 생성 실패로 이미 받은 조회 결과를 버리거나 다시 받지 않는다.
                    summary = {**result.summary, "export_error": {"cause": "result_export",
                               "message": str(exc) if isinstance(exc, ValueError) else "선택 파일을 저장하지 못했습니다. 로컬 폴더 권한·용량을 확인하세요."}}
                result = api.replace(result, summary=summary)
                projected = api.project_call(result, values, text_offset=text_offset, row_offset=row_offset, operation=operation)
        return projected

    from .. import config
    call_public_api.__doc__ = call_public_api.__doc__.replace("{export_ttl_seconds}", str(config.RESULT_EXPORT_TTL_SECONDS))
    mcp.tool()(call_public_api)
