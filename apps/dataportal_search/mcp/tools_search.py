"""문서 검색·상세·연산과 이용허락 보고·지역 변환 도구 등록."""

from __future__ import annotations

import re
from typing import Any

from mcp.server.fastmcp import Context

from . import outcome
from .region_inventory_projection import REGION_INVENTORY_PAGE, project_region_inventory


# 같은 이름이 가장 많은 구(중구·동구·서구·남구·북구)도 한 번에 모두 낸다. 넘으면 resolution.more로 알린다.
REGION_LOOKUP_LIMIT = 10
_PERIOD_ARGUMENT = re.compile(r"\d{4}(-?\d{2}|-?[QqHh][1-4])?(~\d{4}(-?\d{2}|-?[QqHh][1-4])?)?")
REGION_CODE_SYSTEMS = ("sigungu5", "bjd10", "bjdong5", "sido", "kma_grid", "latlon", "name")


def _former_codes(region: Any, code_system: str) -> list[str]:
    codes = [former.lawd_cd for former in region.former if former.lawd_cd]
    if code_system == "sido":
        codes = [code[:2] for code in codes if code[:2] != region.sido_code]
    elif code_system == "bjd10":
        codes = [code + "00000" for code in codes]
    return list(dict.fromkeys(codes))


def region_code(region: Any, code_system: str) -> dict[str, Any]:
    """연산의 지역 인자 체계에 맞는 값. 표에 없는 단위는 지어내지 않고 주석으로 알린다."""
    from .regions import region_names, sido_short_name

    if code_system in ("sigungu5", "bjd10") and region.level == "sido":
        # 시도 행의 5·10자리(36000)는 시군구 코드가 아니다. 그대로 넣으면 0건이나 오류가 난다.
        return {"code_note": f"시도 단위라 시군구 코드가 없습니다. 시군구 이름으로 다시 찾으세요(시도 전체를 받는 "
                             f"인자라면 {region.sido_code}00000000 형식을 씁니다)."}
    if code_system == "sigungu5":
        result: dict[str, Any] = {"code": region.lawd_cd}
    elif code_system == "bjd10":
        # 지역표는 시도·시군구 단위다. 시군구의 법정동 10자리 대표 코드는 뒤 다섯 자리가 0이다.
        result = {"code": region.lawd_cd + "00000", "code_note": "시군구 대표 코드다. 읍면동 단위 코드는 이 표에 없다."}
    elif code_system == "bjdong5":
        return {"code_note": "법정동 10자리의 뒤 5자리다. 읍면동 코드는 이 표에 없어 code를 제공하지 않습니다."}
    elif code_system == "sido":
        result = {"code": region.sido_code, "code_note": "기관마다 시도 코드 표기가 다를 수 있다(예: 11, 11000)."}
    elif code_system == "kma_grid":
        return {"code": {"nx": region.nx, "ny": region.ny}}
    elif code_system == "latlon":
        return {"code": {"lat": region.lat, "lon": region.lon}}
    else:
        # 기관은 시군구 이름 인자에 시도 없이 이름만(마포구) 받는다. 시도 이름 인자는 정식 이름이나 약칭이다.
        names = region_names(region)
        return {"code": names.get("sigungu", names["sido"]), "code_full": region.full_name,
                "code_short": sido_short_name(region)}
    former = _former_codes(region, code_system)
    if former:
        result["former_codes"] = former
    return result


def register_search_tools(mcp: Any, api: Any) -> None:
    @mcp.tool()
    async def search_api_docs(query: str, ctx: Context, top_k: int = api.DEFAULT_TOP_K, doc_type: str = "",
                              request_id: str = "", region_inventory_offset: int | None = None, period: str = "") -> dict[str, Any]:
        """자연어로 공공데이터포털 API 문서를 검색한다.

        query: 한국어 자연어 요청이나 키워드(예: "서울 따릉이 대여소 실시간").
        top_k: 돌려받을 문서 수(1~20, 기본 5). 후보가 모자랄 때만 늘린다.
        doc_type: 비우면 전체. 특정 문서 묶음으로 좁힐 때만 쓴다. 값은 openapi_new·openapi_old·openapi_link·
        standard·fileData_api·fileData_csv 중 하나다(파일데이터는 fileData_api·fileData_csv 둘로 나뉜다).
        결과마다 service_id·이름·기관·짧은 설명·화면 링크와 fileData_csv의 extension을 주며, delivery=agency_api는 기관 API로 읽을 수 있어 list_operations → call_public_api를 쓰고, delivery=agency는 기관 주소 안내만 나올 수 있으니 같은 내용의 포털 제공·API 후보부터 본다. 상위 3건에는 calls(호출 가능한
        연산의 operation_id·호출 주소·요청인자 전부(필수·선택·기본값·설명)·주요 출력값·키 필요 여부)가 있어
        get_api_detail·list_operations 없이 바로 답하거나 call_public_api를 부를 수 있다.
        description_snippets는 질의와 맞는 상세 설명 원문 최대 2구간(text·문자 offset)이다. 구간이 있거나 잘린 설명의 대상·기관이 맞으면 제외하기 전에 상세를 열고 offset을 text_offset으로 이어 읽는다.
        call_status가 not_callable(호출 명세 없음·외부 방식 미검증)·agency_key_only(기관 발급 키 필요)면 그 문서는 이 서버로 부를
        수 없다. keyless_preview는 기관 키 없이 표본 행만 부를 수 있다. calls의 spec_incomplete는 명세에 인자·출력이 없는 연산이다.
        doc_role이 guidance인 결과는 일반 안내 문서다. 답은 문서 안 항목에 있으므로 연산의 낱말 검색으로 찾는다.
        guidance_candidate가 있으면 검색 순위와 구별한 일반 안내 문서 후보이며, 관련 여부는 본문 확인이 필요하다.
        detail_items는 기본 켜짐인 제목 낱말 검색이라 놓칠 수 있으며, 수집 중인 detail_items_status.collecting_lists와 partial:true 카드에 없다고 자료가 없다고 판단하지 말고 해당 문서의 목록 연산으로 직접 찾는다.
        같은 분류의 다른 항목은 sibling_call 또는 classification_paths의 id로 해당 문서의 목록 연산을 부른다.
        카드의 period는 표의 수록 기간(주기·시작·끝, period_as_of 시점 확인)이고 빈 목록은 자료 없음 확인, 칸이 없으면 미확인이다. 질의에 연도가 있으면 period_fit(covers·partial·coarser_cycle·ends_before·starts_after·unknown)이 붙는다.
        ends_before면 그 표에 요청 시점 값은 없으니 최신 시점(period.end)을 밝히고 same_title_alternatives의 period로 해당 연도 표를 고른다. partial은 요청 일부만 덮는 표이고 covered_until·covered_from이 덮는 끝·시작 시점이다. coarser_cycle은 표 주기가 요청 단위(분기·월 등)보다 굵어 그 시점 값이 없다는 뜻이다. unknown은 미확인이다. 같은 분류 폴더의 파생표는 카드 두 장까지만 싣고 나머지는 대표 카드의 family_folded(개수·앞선 제목·수록 기간·요청을 덮는 수)로 접는다. 접힌 표는 sibling_call로 찾는다. detail_items_status.lists[].enrichment는 보강 결과가 일부만 있다는 뜻이다(ok/total).
        detail_call의 operation_id·params를 call_public_api에 쓰되 필수 입력을 다시 확인한다. 수집 시각·낡음·갱신 실패·허락·범위는 detail_items_status.lists의 해당 목록 행에서 본다.
        binding=cross_document이면 detail_call.service_id의 메타 문서를 부른다. data_access는 추가 입력 안내이며 바로 호출할 준비가 됐다는 뜻이 아니다.
        period: 질문이 찾는 시점(2025, 2025-03, 2025Q1, 2025H2, 2023~2025). 있으면 질의에 연도를 쓰지 않아도 period_fit·순위에 쓰인다.
        request_id: 다른 조회 도구와의 일관을 위해 받으며 검색 후보는 장부에 기록하지 않는다. 실제 상세·메타 조회에 같은 값을 넣어 장부를 모은다.
        질의에 시도·시군구 하나가 정해지면 region_inventory가 붙는다. 검색 순위와 무관한 그 지역의 닫힌 문서 목록이다(documents.confirmed는 문서가
        그 지역을 선언·관측, jurisdiction은 제공기관만 그 지역이며 덮음 증명이 아님). counts는 확인·소관·상위 지역·전국·다른 지역·범위 미상(unknown_scope)
        문서 수, complete=false면 지도가 색인과 맞지 않아 목록·수를 믿을 수 없다. 목록은 질의 관련도 순이다(order=relevance이면 문서마다 band와 목록 전체의
        bands 건수가 있고, high는 질의 주제 낱말을 수집 자료 전체 검색의 상위 문서만큼 덮는 문서, none은 주제 낱말이 하나도 안 걸린 문서다). 후보에 답이 없으면 high부터 목록을 보고 대상이 같은지 판단한다.
        목록이 잘리면(next_offset) 같은 query·doc_type에 region_inventory_offset=next_offset을 넣어 이어 받는다.
        시도 단위는 문서 대신 수와 하위 시군구별 건수(children)만 주므로 시군구를 정해 다시 검색하거나, 문서가 꼭 필요하면 region_inventory_offset=0부터 명시한다. 항목은 후보와 같이 장부에 기록하지 않는다.
        """
        if doc_type and doc_type not in api.DOC_TYPES:
            raise ValueError(f"doc_type은 {', '.join(api.DOC_TYPES)} 중 하나이거나 비워야 합니다.")
        if region_inventory_offset is not None and region_inventory_offset < 0:
            raise ValueError("region_inventory_offset은 0 이상이어야 합니다.")
        if period and not _PERIOD_ARGUMENT.fullmatch(period.strip()):
            raise ValueError("period는 2025, 2025-03, 2025Q1, 2025H2, 2023~2025 꼴이어야 합니다.")
        size = max(1, min(int(top_k), api.SEARCH_TOP_K_LIMIT))
        body = {"query": query, "top_k": size, "use_vector": True, "region_inventory_limit": REGION_INVENTORY_PAGE}
        if period:
            body["time_range"] = period.strip()
        if doc_type:
            body["doc_type"] = doc_type
        if region_inventory_offset is not None:
            body["region_inventory_offset"] = region_inventory_offset
        include_items = api.detail_items_enabled()
        if include_items:
            body["include_detail_items"] = True
        payload = await api._request("POST", "/search", json=body)
        if not include_items:
            payload = {k: v for k, v in payload.items() if k not in ("detail_items", "detail_items_status")}
        projected = api.project_search(payload, size)
        if inventory := project_region_inventory(payload.get("region_inventory")):
            projected["region_inventory"] = inventory
        await api.attach_call_hints(projected["results"], query)
        from .axis_memory import note_cards
        note_cards(projected.get("detail_items"))
        judged = outcome.for_search(projected, scope_check=payload.get("scope_check"))
        return outcome.attach("search_api_docs", projected, judged["outcome"], checks=judged["checks"])

    @mcp.tool()
    async def get_api_detail(service_id: str, ctx: Context, request_id: str = "", field_offset: int = 0,
                             text_field: str = "description", text_offset: int | None = None,
                             operation_id: str = "") -> dict[str, Any]:
        """service_id(예: openapi_new:15073861) 문서의 호출 주소·요청인자·출력값을 조회한다.

        request_id: 한 요청(질문 하나)의 호출에 같은 값을 넣으면 이용허락범위 장부를 그 요청만 따로 모은다(get_license_report에 같은 값).

        agency_source가 있는 LINK 문서는 read_agency_document로 기관 원문을 읽을 수 있다.
        file_profiles가 있으면 수집 당시 파일의 컬럼·결측률·범위·상위값과 샘플 최대 5행도 낸다.
        샘플 기준 통계이며 모집단 추정이 아니다. 큰 파일데이터는 call_public_api의 표 수신 4MB 제한에
        걸리므로 구조만 필요하면 저장된 프로파일을 먼저 참고한다. 프로파일이 없을 수도 있다.
        연산마다 요청인자·출력값은 60개씩 보인다. counts가 그보다 크면 endpoints[].field_window.next_field_offset을
        field_offset으로 주어 다시 부르면 뒤쪽 필드를 받는다(필드 이름을 짐작하지 않는다).
        description_text가 있으면 설명이 잘린 것이다. text_field에 그 field, 출력 설명이면 operation_id도 넣고
        text_offset=0 또는 검색 description_snippets의 offset부터 4000자씩 읽는다. text.next_offset으로 이어 읽고 sha256이 같을 때만 합친다.
        성공적으로 반환한 상세 설명은 파일 행 읽기 지원과 별개로 장부에 「포털 상세 설명」 출처로 기록한다. 파일 본문 수신을 뜻하지 않는다.
        같은 항목의 공식 자료 값이 다르면 법령·고시·약관·요금표 원문의 적용 시점을 읽어 적용값을 밝히고, 못 읽었으면 두 값과 미확인을 남긴다.
        """
        from .publicapi.spec import operations_from_detail, row_accessible

        sid = await api.canonical_service_id(service_id)
        payload = await api.service_detail(sid)
        if field_offset < 0:
            raise ValueError("field_offset은 0 이상이어야 합니다.")
        projected = api.project_detail(payload, field_offset, text_field=text_field, text_offset=text_offset,
                                       operation_id=operation_id)
        api.attach_experience(sid, projected.get("endpoints", []), operations_from_detail(payload))
        detail = projected if text_offset is None else api.project_detail(payload, field_offset)
        callable_ops = row_accessible(operations_from_detail(payload))
        if api.is_file_data(sid):
            await api.attach_local_tables(detail, sid, callable_ops)
        from .publicapi.seoul import dataset_id, enabled
        if enabled() and dataset_id(sid, payload):
            detail["endpoints"] = []
            detail.pop("diagnosis", None)
            detail.setdefault("file_info", {})["note"] = "서울 자료는 list_operations에서 서울 연산을 확인한 뒤 call_public_api로 조회하세요."
            detail["local_tables_note"] = detail["file_info"]["note"]
        description_read = bool(projected.get("description") if text_offset is None else
                                projected.get("content") if text_field == "description" else "")
        if description_read:
            api._ledger.record(api.ledger_book(ctx, request_id), sid, source="포털 상세 설명")
        elif callable_ops or detail.get("local_tables"):
            api._ledger.record(api.ledger_book(ctx, request_id), sid)
        judged = outcome.for_detail(projected)
        return outcome.attach("get_api_detail", projected, judged["outcome"], value_scope=judged["value_scope"],
                              checks=judged["checks"])

    @mcp.tool()
    async def list_operations(service_id: str, ctx: Context, request_id: str = "") -> dict[str, Any]:
        """문서에서 실제로 호출할 수 있는 GET 연산과 각 연산의 요청인자를 본다.

        request_id: 한 요청(질문 하나)의 호출에 같은 값을 넣으면 이용허락범위 장부를 그 요청만 따로 모은다(get_license_report에 같은 값).

        call_public_api에 넘길 operation_id와 params 이름을 여기서 고른다.
        needs_service_key가 true면 data.go.kr 서비스키(서버가 넣음)와 그 API의 활용신청이 필요하다.
        needs_agency_key가 true면 전체 조회에는 그 기관의 키를 자기 터미널에서 저장해야 한다.
        keyless_preview가 있으면 키 없이 그 행 상한 안의 표본만 읽을 수 있고 전체 건수·쪽 조회는 지원하지 않는다.
        """
        sid = await api.canonical_service_id(service_id)
        operations, diagnosis = await api._caller_for(ctx).operation_listing(sid)
        from .publicapi.spec import row_accessible

        if row_accessible(operations):
            api._ledger.record(api.ledger_book(ctx, request_id), sid)
        result = {"service_id": sid, "operations": [api.project_operation(row) for row in operations]}
        api.attach_experience(sid, result["operations"], operations)
        if operations and operations[0].notes:
            result["document_notes"] = dict(operations[0].notes)
        if diagnosis:
            result["diagnosis"] = {**diagnosis, "page_url": api.page_url(sid)}
        return outcome.attach("list_operations", result, outcome.for_operations(result))


def register_support_tools(mcp: Any, api: Any) -> None:
    @mcp.tool()
    async def get_license_report(ctx: Context, request_id: str = "") -> dict[str, Any]:
        """이번 작업에서 다룬 문서의 이용허락범위를 공공데이터포털 표기 그대로 돌려준다.

        request_id를 주면 그 요청에서 다룬 문서만 돌려주고 그 요청의 장부만 비운다. 같은 서버를 여러 작업이 함께 써도
        섞이지 않는다. 비우면 세션 장부(request_id 없이 다룬 문서)를 쓴다.

        질문 하나에 대한 답을 쓰기 직전에 한 번 부르고, markdown을 답 끝에 그대로 붙인다(비어 있으면
        붙이지 않는다). 목록은 get_api_detail로 읽은 「포털 상세 설명」(파일 본문 수신과 별개),
        get_api_detail·list_operations(부를 연산이나 로컬 표가 있는 문서)와
        call_public_api·query_file_data(1행 이상 받은 조회)로 실제 다룬 문서다.
        문서 검색 후보·detail_items·guidance_candidate는 넣지 않는다. 부르면 목록을 비운다.
        """
        book = api.ledger_book(ctx, request_id)
        sources = api._ledger.take_sources(book)
        report = await api.license_report(api._ledger.take(book), **({"sources":sources} if sources else {}))
        return outcome.attach("get_license_report", report, outcome.for_license_report(report))

    @mcp.tool()
    def lookup_region(name: str, code_system: str = "") -> dict[str, Any]:
        """지역 이름(예: 마포구, 부산 해운대)을 법정동코드(lawd_cd)·위경도·기상청 격자(nx, ny)로 바꾼다.

        code_system: 연산 요약(plan)의 「지역 인자」가 밝힌 체계(sigungu5·bjd10·bjdong5·sido·kma_grid·latlon·name).
        시도·시군구 안에서만 찾는다. resolution은 요청·해결 단위·complete·여러 후보(ambiguous·more), names는 단계별 이름이다.
        2026-07-01 개편 등으로 바뀐 지역은 지금 코드를 code로, 옛 코드·이름을 former(former_codes)로 낸다.
        좌표·격자는 대표점이고 읍면동은 해결하지 못한다. bjdong5는 동 코드가 없어 code를 주지 않는다.
        """
        from .regions import districts, lookup_region as find_regions, region_names, region_resolution

        if code_system and code_system not in api.REGION_CODE_SYSTEMS:
            raise ValueError(f"code_system은 {', '.join(api.REGION_CODE_SYSTEMS)} 중 하나이거나 비워야 합니다.")
        rows = []
        regions = find_regions(name, limit=api.REGION_LOOKUP_LIMIT)
        resolution = region_resolution(name, regions)
        if code_system == "bjdong5":
            resolution.update(requested_level="dong", complete=False)
        if code_system in ("sigungu5", "bjd10") and any(region.level == "sido" for region in regions):
            resolution.update(requested_level="sigungu", complete=False)
        for region in regions:
            row = {"full_name": region.full_name, "level": region.level, "lawd_cd": region.lawd_cd,
                   "lat": region.lat, "lon": region.lon, "nx": region.nx, "ny": region.ny,
                   "names": region_names(region),
                   "coordinate_note": "시도·시군구 대표 좌표·격자이며 특정 시설·읍면동의 위치가 아닙니다."}
            if region.former:
                row["former"] = [{key: value for key, value in api.asdict(former).items() if value}
                                 for former in region.former]
            if code_system:
                row.update(api.region_code(region, code_system))
            if code_system == "kma_grid":
                row["grid_note"] = api.KMA_LAND_GRID_NOTE
            parts = districts(region)
            if parts and code_system in ("sigungu5", "bjd10", "sigungu3", ""):
                # 전주시 52110로는 실거래가 0건이었다. 구 단위로 받는 API에는 구 코드를 넣어야 한다.
                row["districts"] = [{"full_name": part.full_name,
                                     **({"code": api.region_code(part, code_system)["code"]} if code_system else {}),
                                     "lawd_cd": part.lawd_cd} for part in parts]
                resolution["note"] = (resolution.get("note", "") + " " + api.DISTRICTS_NOTE).strip()
            rows.append(row)
        found = {"regions": rows, "resolution": resolution}
        return outcome.attach("lookup_region", found, outcome.for_region(found))
