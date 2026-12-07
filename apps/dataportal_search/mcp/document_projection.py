"""검색 카드·문서 상세·연산의 응답 축약."""

from __future__ import annotations

import re
import hashlib
from dataclasses import asdict
from typing import Any

from .doc_types import FILE_API_TYPE, FILE_DATA_TYPES, doc_type_of, page_url
from .file_profiles import project_file_profiles
from .detail_list_projection import project_detail_items


# Search `POST /search`가 한 번에 받는 top_k 상한. 넘으면 422다. 도구의 top_k 상한도 이 값이다.
SEARCH_TOP_K_LIMIT = 20
# 모델 문맥에 들어가는 양을 줄이는 기본값. 질문과 무관하게 응답 모양에서 줄인다.
# 검색은 기본 5건·설명 80자, 상위 CALL_HINT_DOCS건에는 호출 요약을 실어 상세·연산 조회를 건너뛰게 한다.
DEFAULT_TOP_K = 5
DESCRIPTION_LIMIT = 80
COVERAGE_SUMMARY_LIMIT = 160
CALL_HINT_DOCS = 3
CALL_HINT_OPERATIONS = 2
# 호출 요약에 싣는 출력값. 상세 조회 없이도 「무엇을 돌려주는가」를 답할 수 있게 한다.
OUTPUT_HINT_FIELDS = 12
OUTPUT_HINT_LIMIT = 24
# 상세의 출력값 설명. 코드값 뜻(「1:일반, 4:긴급」)이 뒤에 붙는 설명이 많아 자르지 않을 만큼 둔다(검색 힌트는 OUTPUT_HINT_LIMIT).
FIELD_DESCRIPTION_LIMIT = 300
# 게이트웨이 응답마다 붙는 공통 출력값. 문서를 고르거나 답하는 데 쓰이지 않는다.
GATEWAY_COMMON_FIELDS = frozenset({"resultCode", "resultMsg", "numOfRows", "pageNo", "totalCount"})
MAX_ENDPOINTS = 20
MAX_FIELDS = 60
# fileData_api 상세에만 붙인다. 이 서버가 부르는 것은 파일 내려받기 주소뿐이다.
FILE_API_NOTE = "포털이 이 파일데이터를 오픈API로도 제공한다(그 API는 활용신청이 필요하다). call_public_api는 파일 내려받기 주소만 부른다."


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def _text_info(text: str, field: str, offset: int, limit: int) -> dict[str, Any]:
    end = min(offset + limit, len(text))
    return {"field": field, "offset": offset, "total_chars": len(text),
            "next_offset": end if end < len(text) else None, "remaining_chars": max(0, len(text) - end),
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [row for row in (value or []) if isinstance(row, dict)]


def call_status(row: dict[str, Any]) -> dict[str, str] | None:
    """Search 색인이 정한 문서의 호출 방식(facets.callable)으로 본 카드 표시. 부를 수 있으면 None이다.

    상세를 더 읽지 않는다. 색인에 그 정보가 없는 문서는 표시하지 않는다(모름을 호출 불가로 바꾸지 않는다)."""
    from .publicapi.seoul import enabled, dataset_id
    if enabled() and dataset_id(row.get("service_id"), row):
        return None
    facets = row.get("facets")
    if not isinstance(facets, dict) or not isinstance(facets.get("callable"), list):
        return None
    kinds = set(facets["callable"])
    if kinds & {"portal_key", "keyless"}:
        return None
    if kinds == {"agency_key"}:
        return {"status": "agency_key_only", "note": "연산마다 기관이 발급한 키가 필요해 이 서버로는 부를 수 없습니다."}
    return {"status": "not_callable", "note": "부를 수 있는 GET 연산이 없습니다(호출 명세 없음 또는 외부 방식 미검증). "
            "설명·화면 안내로만 참고하세요."}


def key_call_status(current: dict[str, str] | None, operations: list[Any]) -> dict[str, str] | None:
    """받은 연산 명세로 본 기관 키 요구 표시. 색인 요약(call_status)이 키 인자만 보고 낸 agency_key_only를 바로잡는다.

    연산이 기관 키 자리를 갖지 않거나 키 없는 표본(keyless_preview)을 명세가 밝혔으면 그 연산은 키 없이 부를 수 있다.
    그런 연산이 하나라도 있으면 「기관 키가 필요해 부를 수 없음」을 단정하지 않는다. 키가 없으면 부를 수 없는 연산만 남을 때만 단정한다.
    다른 표시(활용신청 미등록 등)는 건드리지 않는다."""
    if current is not None and current.get("status") != "agency_key_only":
        return current
    keyed = [op for op in operations if op.agency_key_param]
    previews = [op for op in keyed if op.call_policy.keyless_preview_rows]
    if len(keyed) < len(operations):
        return None
    if previews:
        rows = min(op.call_policy.keyless_preview_rows for op in previews)
        return {"status": "keyless_preview", "note": f"기관 키 없이 연산마다 최대 {rows}행 표본만 부를 수 있습니다(전체 건수·쪽 조회 불가)."}
    if keyed:
        return {"status": "agency_key_only", "note": "연산마다 기관이 발급한 키가 필요해 이 서버로는 부를 수 없습니다."}
    return current


def project_search(payload: dict[str, Any], top_k: int) -> dict[str, Any]:
    rows = _dicts(payload.get("results"))[:top_k]
    projected = {
        "query": str(payload.get("query") or ""),
        "data_ready": payload.get("data_ready", True),
        "total": len(rows),
        "results": [
            {
                "service_id": str(row.get("service_id") or ""),
                "name": str(row.get("name") or ""),
                "provider": str(row.get("provider_agency_name") or ""),
                "description": _clip(row.get("description"), DESCRIPTION_LIMIT),
                **({"coverage_summary": str(row["coverage_summary"])[:COVERAGE_SUMMARY_LIMIT]}
                   if isinstance(row.get("coverage_summary"), str) else {}),
                **({"description_snippets": [{"offset": item["offset"], "text": item["text"]}
                    for item in _dicts(row.get("description_snippets"))[:2]]}
                   if row.get("description_snippets") else {}),
                "page_url": page_url(str(row.get("service_id") or "")),
                **_file_search_hint(row),
                **({"doc_role": "guidance", "note": "제목은 일반 안내이며 답은 문서 안 항목에 있습니다. 연산의 낱말 검색으로 찾으세요."}
                   if row.get("doc_role") == "guidance" else {}),
                **({"call_status": status} if (status := call_status(row)) else {}),
            }
            for row in rows
        ],
    }
    candidate = payload.get("guidance_candidate")
    if isinstance(candidate, dict) and candidate.get("service_id"):
        card = project_search({"results": [candidate]}, 1)["results"][0]
        projected["guidance_candidate"] = {**card, "note": "일반 안내 문서 후보, 관련 여부는 본문 확인 필요"}
    projected.update(project_detail_items(payload))
    return projected


def _file_search_hint(row: dict[str, Any]) -> dict[str, str]:
    from .publicapi.spec import file_info

    if doc_type_of(str(row.get("service_id") or "")) != "fileData_csv":
        return {}
    info = file_info(row)
    from .publicapi.seoul import enabled, dataset_id
    delivery = "agency_api" if enabled() and dataset_id(row.get("service_id"), row) else "agency"
    return {**({"extension": info["extension"]} if info.get("extension") else {}),
            **({"delivery": delivery} if info.get("delivery") == "agency" else {})}


def compact_operation(operation: Any, outputs: list[dict[str, Any]]) -> dict[str, Any]:
    """검색 결과에 싣는 호출 요약. 필수 인자와 출력값은 이름과 짧은 설명만 낸다."""
    row = project_operation(operation)
    params = row.get("params", [])
    hint = {
        "operation_id": row["operation_id"],
        "url": row["url"],
        # 요청인자는 필수·선택 모두, 설명도 자르지 않고 낸다. 답이 인자를 빠뜨리지 않게 한다.
        "params": [_param_line(param) for param in params],
        "outputs": [
            (f"{field['name']}" + (f"(위치 {field['path']})" if field.get("path") else "")
             + f": {_clip(field.get('description'), OUTPUT_HINT_LIMIT)}").rstrip(": ")
            for field in outputs[:OUTPUT_HINT_FIELDS]
        ],
        "needs_service_key": row["needs_service_key"],
    }
    if row.get("plan"):
        hint["plan"] = row["plan"]
    if row.get("method_note"):
        hint["method_note"] = row["method_note"]
    common = _gateway_common_params(row["url"], {str(param.get("name")) for param in params})
    if common:
        hint["gateway_common_params"] = common
    if len(outputs) > OUTPUT_HINT_FIELDS:
        hint["output_count"] = len(outputs)
    if len(outputs) > OUTPUT_HINT_FIELDS or any(len(" ".join(str(f.get("description") or "").split())) > OUTPUT_HINT_LIMIT for f in outputs[:OUTPUT_HINT_FIELDS]):
        hint["outputs_note"] = "출력 설명 일부를 줄였습니다. get_api_detail로 전문과 description_text의 이어 읽기 경로를 확인하세요."
    if row.get("needs_agency_key"):
        hint["needs_agency_key"] = True
    for key in ('agency_key_parameter', 'keyless_preview', 'page_size_max'):
        if key in row:
            hint[key] = row[key]
    if not params and not outputs:
        # 명세에 요청인자도 출력값도 없다. 인자를 짐작해 부르지 말고 그 한계를 밝힌다.
        hint["spec_incomplete"] = "명세에 요청인자·출력값이 없습니다. 추가 인자를 보낼 수 있지만 조건 적용 여부는 응답에서 확인하세요."
    return hint


_CODE_SYSTEM_LABELS = {
    "sigungu5": "시군구 코드 5자리", "bjd10": "법정동 코드 10자리", "hjd8": "행정동 코드 8자리", "sido": "시도 코드",
    "kma_grid": "기상청 격자", "latlon": "위경도", "name": "지역 이름", "projected": "평면 좌표(TM 등, 위경도 아님)",
    "agency": "기관 자체 코드(예 값 형식·같은 문서 목록 연산 참고)",
    "bjdong5": "법정동 코드 10자리의 뒤 5자리(시군구 앞 5자리와 함께 사용)",
    "sigungu3": "시군구 코드 5자리의 뒤 3자리(시도 코드와 함께 사용)",
}
_GRANULARITY_LABELS = {"Y": "연", "M": "달(1~12월)", "YM": "연월", "YMD": "연월일", "YMDH": "시각(시)", "YMDHM": "시각(분)",
                       "YMDHMS": "시각(초)", "HM": "하루 중 시각(시분)", "D": "일(1~31)"}
_REGION_LEVEL_LABELS = {"sido": "시도", "sigungu": "시군구", "emd": "읍면동"}
_SIDE_LABELS = {"start": " 시작", "end": " 끝"}
_SLICE_LABELS = {"first5": "앞 5자리", "last5": "뒤 5자리", "last3": "뒤 3자리"}
_EXACT_NOTE = ", 값이 행과 정확히 같아야 함(범위 아님)"
ENUM_HINT_VALUES = 8


def role_label(semantic: Any) -> str:
    """Search가 판단한 인자 의미를 한 구절로. 키·쪽수·형식처럼 모델이 고를 일이 없는 것은 비운다."""
    if not isinstance(semantic, dict):
        return ""
    kind = semantic.get("kind")
    exact = _EXACT_NOTE if semantic.get("match") == "exact" else ""
    if kind == "region":
        if semantic.get("form") == "short":
            return "지역: 시도 약칭(예 서울)"
        label = _CODE_SYSTEM_LABELS.get(str(semantic.get("code_system")), str(semantic.get("code_system")))
        if semantic.get("format"):
            # "기관 자체 코드(…참고)" 같은 이름에 괄호를 겹치지 않고 자릿수를 이름 바로 뒤에 둔다.
            name, bracket, rest = label.partition("(")
            label = f"{name} {semantic['format']}{bracket}{rest}"
        if semantic.get("level") == "emd":
            label += "(읍면동, lookup_region이 풀지 못함)"
        if semantic.get("bound"):
            label += f"{_SIDE_LABELS.get(str(semantic['bound']), '')} 좌표(범위의 한쪽, 대표점 하나로 채우지 않음)"
        if semantic.get("paired_param"):
            label += f", {semantic['paired_param']}와 함께 사용"
        return f"지역: {label}{exact}"
    if kind == "period":
        label = _GRANULARITY_LABELS.get(str(semantic.get("granularity")), str(semantic.get("granularity")))
        fmt = f" {semantic['format']}" if semantic.get("format") else ""
        role = "발표 시각" if semantic.get("role") == "issued" else "기간"
        schedule = f" ({semantic['schedule']})" if semantic.get("schedule") else ""
        return f"{role}: {label}{_SIDE_LABELS.get(str(semantic.get('side')), '')}{fmt}{schedule}{exact}"
    if kind == "institution":
        if semantic.get("form") == "code":
            label = f"기관 코드 {semantic['format']}(행정표준기관코드)" if semantic.get("format") else "기관 코드"
        else:
            label = "기관 이름(저장된 표기 그대로, 인자 없이 한 번 불러 표기 확인)"
        return f"{label}{exact}"
    if kind == "lot":
        return "번지: 4자리, 앞을 0으로 채운다(예 0012)"
    if kind == "enum":
        values = semantic.get("values") or []
        shown = ", ".join(f"{v['value']}={v['label']}" for v in values[:ENUM_HINT_VALUES])
        return f"코드: {shown}" + (" …" if len(values) > ENUM_HINT_VALUES else "")
    return ""


def output_label(semantic: Any) -> str:
    """Search가 판단한 출력값 의미를 한 구절로: 지역 체계·날짜 단위·수치 단위·식별자·범주·다른 열이 뜻을 정하는 값."""
    if not isinstance(semantic, dict):
        return ""
    kind = semantic.get("kind")
    if kind == "region":
        system = str(semantic.get("code_system") or "")
        level = _REGION_LEVEL_LABELS.get(str(semantic.get("level")), "")
        return f"지역: {_CODE_SYSTEM_LABELS.get(system, system)}" + (f"({level})" if level else "")
    if kind == "date":
        granularity = str(semantic.get("granularity") or "")
        return f"날짜: {_GRANULARITY_LABELS.get(granularity, granularity)}".rstrip(": ")
    if kind == "numeric":
        unit = semantic.get("unit")
        label = f"수치({_clip(unit, 12)})" if isinstance(unit, str) and unit.strip() else "수치"
        if isinstance(semantic.get("unit_field"), str):
            label += f", 단위는 같은 행의 {_clip(semantic['unit_field'], 40)} 열"
        if semantic.get("additive") is False:
            label += ", 더하지 않는 값(평균·최소·최대로 본다)"
        elif semantic.get("additive") is True:
            label += ", 합산 가능한 수량(대상·기간 축 확인)"
        elif "additive" in semantic:
            label += ", 가산성 미확인(합산할 대상·기간 축 확인)"
        else:
            label += ", 가산성 정보 없음(합산 근거 확인)"
        return label
    if kind == "collection":
        return {"column_labels": "열 설명 목록(업무행에서 분리)", "data": "자료 목록",
                "control": "제어 목록"}.get(str(semantic.get("role")), "목록 역할 미확인")
    if kind == "coded_value" and isinstance(semantic.get("keyed_by"), str):
        return f"코드값: 같은 행의 {_clip(semantic['keyed_by'], 40)} 열이 뜻을 정한다"
    return {"identifier": "식별자", "category": "범주(구분·등급·상태)",
            "direction": "방향(풍향·방위, 더하지 않는다)"}.get(str(kind), "")


def _param_line(param: dict[str, Any]) -> str:
    """요청인자 한 줄: 이름(필수|선택[, 기본 값][, 예 값][, 의미]): 설명 전문."""
    flags = "필수" if param.get("required") else "선택"
    if param.get("default") not in (None, ""):
        flags += f", 기본 {param['default']}"
    if param.get("example") not in (None, ""):
        flags += f", 예 {param['example']}"
    role = param.get("meaning") or role_label(param.get("semantic"))
    if role:
        flags += f", {role}"
    description = " ".join(str(param.get("description") or "").split())
    return f"{param.get('name')}({flags}): {description}".rstrip(": ")


def call_plan(semantics: dict[str, Any]) -> list[str]:
    """연산 요약에서 모델이 바로 쓸 안내 줄: 기간 나눠 부르기·지역 코드 체계·선행 연산."""
    lines = []
    scope = semantics.get("search_scope")
    if scope:
        lines.append(f"검색어 {scope['keyword']}를 쓰면 검색 대상 {scope['selector']}도 명세의 값으로 고른다. 생략하면 검색어 적용 여부는 미확인이다")
    sweep = semantics.get("sweep")
    if sweep:
        unit = _GRANULARITY_LABELS.get(sweep["granularity"], sweep["granularity"])
        lines.append(f"기간 나눠 부르기: sweep 인자 {sweep['param']}({unit})")
    for pair in semantics.get("period_range") or []:
        lines.append(f"기간 범위: {pair['start']}~{pair['end']}를 한 번에 준다")
    for region in semantics.get("region_params") or []:
        label = _CODE_SYSTEM_LABELS.get(region["code_system"], region["code_system"])
        slice_name = _SLICE_LABELS.get(region.get("code_slice", ""))
        paired = f" (함께 쓰는 인자 {region['paired_param']})" if region.get("paired_param") else ""
        if region.get("source_code_system") == "bjd10" and slice_name:
            lines.append(f"지역 인자 {region['param']}: 읍면동까지 확인된 bjd10의 {slice_name}{paired}."
                         " lookup_region code_system=bjd10은 시군구 대표 코드만 주므로 읍면동 코드로 나눠 쓰지 않는다."
                         " 읍면동 법정동 코드는 search_api_docs로 법정동코드 문서를 찾아 그 응답에서 얻는다.")
        elif region.get("source_code_system") and slice_name:
            lines.append(f"지역 인자 {region['param']}: lookup_region code_system={region['source_code_system']}로 받은 code의"
                         f" {slice_name}{paired}")
        elif region.get("level") == "emd" and region["code_system"] != "name":
            lines.append(f"지역 인자 {region['param']}: {label}, 읍면동 수준 코드. lookup_region은 이 수준 코드를 공급하지 못한다."
                         " 같은 체계의 읍면동 코드 목록을 확인하고, 선택 인자이면 생략해 실제 코드·지역 표기를 확인한다")
        elif region.get("level") == "emd":
            lines.append(f"지역 인자 {region['param']}: 읍면동 이름. lookup_region은 읍면동을 풀지 못하므로 사용자가 말한 이름을"
                         " 그대로 쓰거나 인자 없이 한 번 불러 실제 표기를 확인한다")
        elif region["code_system"] == "agency":
            lines.append(f"지역 인자 {region['param']}: {label}. lookup_region으로 만들 수 없다."
                         " 같은 문서의 코드 목록을 먼저 읽고, 선택 인자이면 생략해 받은 지역명·주소와 코드 열을 함께 확인한다")
        else:
            lines.append(f"지역 인자 {region['param']}: {label} (lookup_region code_system={region['code_system']})")
    box = semantics.get("coordinate_box") or []
    if box:
        lines.append(f"좌표 인자 {'·'.join(box)}: 범위(시작·끝) 좌표라 lookup_region latlon 대표점 하나로 채우지 않는다."
                     " 찾을 범위의 양 끝 좌표를 함께 준다")
    for chain in semantics.get("requires_from") or []:
        if chain.get("optional") is True:
            lines.append(f"{chain['param']}은(는) 선택 인자라 없이 먼저 불러 볼 수 있다. 값을 좁히려면"
                         f" {chain['operation_id']} 응답의 {chain['field']}에서 확인할 수 있다")
        else:
            lines.append(f"{chain['param']} 값은 먼저 {chain['operation_id']}를 불러 응답의 {chain['field']}에서 얻는다")
    for chain in semantics.get("requires_from_documents") or []:
        if chain.get("needs_verification") is True:
            lines.append(
                f"{chain['param']} 값의 확인 후보: 다른 문서 {chain['service_id']}({chain['document']})의"
                f" {chain['operation_id']} 응답 {chain['field']}. 같은 식별자 체계인지 확인 필요(출처 미확정)"
            )
            continue
        lines.append(
            f"{chain['param']} 값은 다른 문서 {chain['service_id']}({chain['document']})의 {chain['operation_id']} 응답"
            f" {chain['field']}에서 얻는다(그 문서도 활용신청이 필요할 수 있다. 여럿이면 서로 대안이다)"
        )
    return lines


# 「시군구 단위 : 2, … 단일 시군구 단위 : 6」 같은 결과 단위 코드(행정안전부 lv).
_UNIT_CODE = re.compile(r"([가-힣]+(?:\s[가-힣]+)?)\s*단위\s*[:=]\s*([0-9A-Za-z]+)")


def unit_scope_notes(params: list[dict[str, Any]]) -> list[str]:
    """설명의 결과 단위 코드에 「X 단위」와 「단일 X 단위」가 함께 있으면 둘의 차이를 plan 한 줄로 적는다.

    행정안전부 주민등록 lv=2(시군구 단위)에 시군구 코드를 넣으면 그 시도의 시군구 전체가 온다(청원구 → 충북 15행).
    그 시군구 하나만은 lv=6(단일 시군구 단위)이다.
    """
    lines = []
    for param in params:
        codes = {label: value for label, value in _UNIT_CODE.findall(str(param.get("description") or ""))}
        for label, value in codes.items():
            base = label.removeprefix("단일 ")
            if base != label and base in codes:
                lines.append(f"{param.get('name')} {codes[base]}({base} 단위)는 넣은 지역 코드가 속한 상위 지역 전체를 {base}별로"
                             f" 나눠 준다. 넣은 지역 하나만 받으려면 {value}({label} 단위)를 준다")
    return lines


# 대상을 고르는 코드(해변코드)인데 설명에 값 나열도 없는 인자. 「코드 (개 : 417000, …)」처럼 값을 밝힌 것은 뺀다.
_TARGET_CODE_DESC = re.compile(r"^[^:=(]*코드\s*$")


def unsourced_code_notes(params: list[dict[str, Any]], semantics: dict[str, Any]) -> list[str]:
    """Search가 공급 경로를 연결하지 못한 필수 코드 인자를 알린다. 문서 내 부재로 단정하지 않는다."""
    supplied = {str(chain.get("param")) for key in ("requires_from", "requires_from_documents")
                for chain in semantics.get(key) or []}
    return [
        f"{param['name']}({param['description']}): 현재 명세에서 이 인자와 연결된 공급 경로를 확인하지 못했다. "
        "같은 문서의 연산·코드 목록부터 확인하고, 필요하면 search_api_docs나 포털 참고문서에서 확인한다. "
        "예 값은 다른 대상일 수 있으므로 그대로 쓰지 않는다"
        for param in params
        if param.get("required") and not param.get("meaning") and str(param.get("name")) not in supplied
        and _TARGET_CODE_DESC.match(str(param.get("description") or "").strip())
    ]


def _gateway_common_params(url: str, documented: set[str]) -> list[str]:
    """문서 표에 없어도 조회기가 게이트웨이로 보내도록 허용하는 공통 인자(쪽수·응답 형식).

    실제로 처리하는지는 API마다 다르다. 문서가 밝힌 인자처럼 다루지 않는다. pageIndex처럼 다른 이름으로
    쪽을 넘기는 연산에는 pageNo·numOfRows를 내지 않는다.
    """
    from .publicapi.spec import gateway_common_params

    return gateway_common_params(url, documented)


def _bigrams(text: str) -> set[str]:
    grams: set[str] = set()
    for word in re.findall(r"[0-9a-z가-힣]+", text.lower()):
        grams |= {word[i:i + 2] for i in range(len(word) - 1)} or {word}
    return grams


def _overlap(wanted: set[str], text: str) -> float:
    have = _bigrams(text)
    return 2 * len(wanted & have) / (len(wanted) + len(have)) if wanted and have else 0.0


def rank_operations(operations: list[Any], query: str) -> list[Any]:
    """질의와 글자쌍이 많이 겹치는 연산부터(요약·연산 ID 중 높은 쪽). 같으면 명세 순서를 지킨다.

    길이로 나누므로 「단기예보」는 「초단기예보조회」보다 「단기예보조회」에 가깝다.
    """
    wanted = _bigrams(query)
    return sorted(
        operations, key=lambda op: max(_overlap(wanted, op.summary), _overlap(wanted, op.operation_id)), reverse=True,
    )


def _fields(rows: list[dict[str, Any]], endpoint_id: str, *, request: bool) -> list[dict[str, Any]]:
    from .publicapi.spec import is_param_name, narrow_semantic

    out = []
    for row in rows:
        if row.get("endpoint_id") != endpoint_id:
            continue
        name = str(row.get("name") or "")
        if request:
            name = name.strip()
            if not is_param_name(name):
                continue
        if not request and str(row.get("name") or "") in GATEWAY_COMMON_FIELDS:
            continue
        # 요청인자 설명은 자르지 않는다. 출력값 설명만 짧게 줄인다.
        description = row.get("description") if request else _clip(row.get("description"), FIELD_DESCRIPTION_LIMIT)
        item = {"name": name, "description": " ".join(str(description or "").split())}
        full = " ".join(str(row.get("description") or "").split())
        if not request and len(full) > FIELD_DESCRIPTION_LIMIT:
            item["description_text"] = _text_info(full, f"response_fields.{name}", 0, FIELD_DESCRIPTION_LIMIT)
        if request:
            item["required"] = bool(row.get("required"))
            for key in ("default", "example"):
                if row.get(key) not in (None, ""):
                    item[key] = _clip(row[key], 80)
            meaning = role_label(narrow_semantic(row.get("semantic")))
            if meaning:
                item["meaning"] = _clip(meaning, 200)
        else:
            if row.get("type"):
                item["type"] = str(row.get("type"))
            path = str(row.get("path") or "")
            if path and path != name and "." in path:
                # 응답 안의 위치(lawList.fullName). 목록 안 필드는 행에서 그 부모 아래에 있다.
                item["path"] = path
            meaning = output_label(row.get("semantic"))
            if meaning:
                item["meaning"] = meaning
        out.append(item)
    return out


def project_license(value: Any) -> dict[str, Any]:
    """이용허락범위를 모델이 읽을 만큼으로 줄인다.

    판단은 크롤러가 이미 해 뒀다(`domain/license.py`). 여기서는 결론과 그 근거
    문장(화면·카탈로그 표기)과 막힌 이유(카탈로그 미확인·출처 상충)만 낸다. 모델이 문장을 다시 해석하지 않도록 세부 조건은 싣지 않는다.
    없으면 모르는 것으로 두고, 모르는 것은 재배포하지 않는다.
    """
    stored = value if isinstance(value, dict) else {}
    confirmed = stored.get("known") is not False and bool(stored.get("raw") or stored.get("raw_catalog"))
    projected = {
        "redistributable": bool(stored.get("redistributable")),
        "kogl_type": stored.get("kogl_type"),
        "attribution_required": stored.get("attribution_required") if confirmed and isinstance(stored.get("attribution_required"), bool) else None,
        "third_party_rights": bool(stored.get("third_party_rights")),
        "raw": _clip(stored.get("raw"), 120),
    }
    # 「제3자 권리 포함」 경고는 카탈로그 표기에만 있다. 화면과 다를 때만 싣는다.
    catalog = _clip(stored.get("raw_catalog"), 160)
    if catalog and catalog != projected["raw"]:
        projected["raw_catalog"] = catalog
    # 카탈로그를 확인하지 못했거나 두 출처가 상충하면 재배포하지 않은 이유가 그것이다.
    if stored.get("catalog_status") and stored.get("catalog_status") != "ok":
        projected["catalog_status"] = str(stored["catalog_status"])
    if stored.get("source_conflict") is True:
        projected["source_conflict"] = True
    return projected


def project_freshness(value: Any) -> dict[str, Any]:
    """Search가 원문과 색인 체크섬을 비교한 결과. 최신이 아니면 그 이유 문장을 함께 낸다."""
    stored = value if isinstance(value, dict) else {}
    if not stored.get("status"):
        return {}
    projected = {"status": str(stored["status"])}
    for key in ("index_status", "source_status"):
        if stored.get(key):
            projected[key] = str(stored[key])
    if stored.get("index_built_at"):
        projected["index_built_at"] = str(stored["index_built_at"])
    if projected["status"] != "fresh" and stored.get("message"):
        projected["message"] = _clip(stored["message"], 120)
    return projected


def project_detail(payload: dict[str, Any], field_offset: int = 0, *, text_field: str = "description",
                   text_offset: int | None = None, operation_id: str = "") -> dict[str, Any]:
    from .publicapi.spec import (
        _key_param_name, _operation_id, document_notes, file_info, narrow_operation_semantics, non_tabular_extension,
        operations_diagnosis, operations_from_detail,
    )

    service_id = str(payload.get("service_id") or "")
    endpoints = _dicts(payload.get("endpoints"))
    request_rows = _dicts(payload.get("request_fields"))
    response_rows = _dicts(payload.get("response_fields"))
    if text_offset is not None:
        if text_offset < 0:
            raise ValueError("text_offset은 0 이상이어야 합니다.")
        if text_field == "description":
            source = payload.get("description")
        else:
            endpoint_ids = {str(e.get("endpoint_id") or "") for e in endpoints if _operation_id(e) == operation_id}
            matched = [row for row in response_rows if f"response_fields.{row.get('name')}" == text_field
                       and (not operation_id or str(row.get("endpoint_id") or "") in endpoint_ids)]
            if len(matched) != 1:
                raise ValueError("출력 설명 하나를 고르도록 text_field와 operation_id를 확인하세요.")
            source = matched[0].get("description")
        text = " ".join(str(source or "").split())
        return {"service_id": service_id, "content": text[text_offset:text_offset + 4000],
                "text": _text_info(text, text_field, text_offset, 4000)}
    # 부를 수 있는 연산은 list_operations·calls와 같은 판단(method·키 자리)으로 보인다.
    callable_ops = {op.operation_id: op for op in operations_from_detail(payload)}
    projected = []
    for endpoint in endpoints[:MAX_ENDPOINTS]:
        endpoint_id = str(endpoint.get("endpoint_id") or "")
        request_fields = _fields(request_rows, endpoint_id, request=True)
        # 키 자리는 서버가 채우므로 요청인자로 내지 않는다(needs_service_key·needs_agency_key로 알린다).
        key_name = _key_param_name([field["name"] for field in request_fields], str(endpoint.get("url") or ""))
        request_fields = [field for field in request_fields if field["name"] != key_name]
        response_fields = _fields(response_rows, endpoint_id, request=False)
        for field in response_fields:
            if "description_text" in field:
                field["description_text"]["operation_id"] = _operation_id(endpoint)
        operation = callable_ops.get(_operation_id(endpoint))
        item = {
            "operation_id": _operation_id(endpoint),
            "method": operation.method if operation else str(endpoint.get("method") or ""),
            "url": str(endpoint.get("url") or ""),
            "summary": _clip(endpoint.get("summary"), 60),
            "request_params": request_fields[field_offset:field_offset + MAX_FIELDS],
            "response_fields": response_fields[field_offset:field_offset + MAX_FIELDS],
            # 잘린 목록을 문서 전체로 읽지 않도록 실제 개수를 함께 낸다.
            "counts": {"request_params": len(request_fields), "response_fields": len(response_fields)},
        }
        longest = max(len(request_fields), len(response_fields))
        if field_offset or longest > MAX_FIELDS:
            # 필드가 창보다 많다. 같은 문서를 field_offset으로 다시 보면 뒤쪽 필드를 받는다(연산마다 따로 센다).
            item["field_window"] = {"offset": field_offset,
                                    "next_field_offset": field_offset + MAX_FIELDS
                                    if field_offset + MAX_FIELDS < longest else None}
        if operation:
            item["needs_service_key"] = bool(operation.key_param)
            if operation.agency_key_param:
                item["needs_agency_key"] = True
            item.update(_platform_hints(operation))
            if operation.method_note:
                item["method_note"] = operation.method_note
            common = _gateway_common_params(operation.url, {field["name"] for field in request_fields})
            if common:
                item["gateway_common_params"] = common
        else:
            # GET이 아니거나 주소·연산 ID가 없어 call_public_api로 부를 수 없다.
            item["callable"] = False
        semantics = narrow_operation_semantics(endpoint.get("semantics"))
        plan = unit_scope_notes(request_fields)
        if item.get("callable") is not False:
            # 부를 수 없는 연산에는 호출 순서·값 출처 안내를 내지 않는다.
            plan = call_plan(semantics) + plan + unsourced_code_notes(request_fields, semantics)
        if plan:
            item["plan"] = [_clip(line, 240) for line in plan[:12]]
        projected.append(item)
    detail = {
        "service_id": service_id,
        "name": str(payload.get("name") or ""),
        "provider": str(payload.get("provider_agency_name") or ""),
        "updated_at": str(payload.get("updated_at") or ""),
        "license": project_license(payload.get("license")),
        "description": _clip(payload.get("description"), 200),
        "page_url": page_url(service_id),
        "endpoints": projected,
        "endpoint_count": len(endpoints),
        **project_file_profiles(payload.get("file_profiles")),
        **({"coverage": payload["coverage"]} if isinstance(payload.get("coverage"), dict) else {}),
    }
    agency_source = payload.get("agency_source")
    if isinstance(agency_source, dict) and agency_source.get("url"):
        detail["agency_source"] = {"url": agency_source["url"]}
        detail["agency_source_note"] = "read_agency_document로 이 기관 원문을 읽을 수 있음. 폼·JS·다른 호스트는 읽지 않음"
    description = " ".join(str(payload.get("description") or "").split())
    if len(description) > 200:
        detail["description_text"] = _text_info(description, "description", 0, 200)
    # 화면의 갱신 정보(수집 당시): 등록일·업데이트 주기·차기 등록 예정일.
    for key in ("registered_at", "update_cycle", "next_registration_date"):
        if payload.get(key):
            detail[key] = _clip(payload[key], 40)
    file_data = doc_type_of(service_id) in FILE_DATA_TYPES
    if file_data and "실시간" in str(payload.get("update_cycle") or ""):
        detail["update_note"] = (f"화면은 업데이트 주기를 '{_clip(payload['update_cycle'], 40)}'라고 적었지만 받는 것은 등록일"
                                 f"({detail.get('registered_at') or '모름'})에 올라온 파일입니다. 지금 값으로 답하지 마세요.")
    info = file_info(payload)
    if info:
        # 화면의 확장자·전체 행(수집 당시). 파일을 받기 전에 형식과 크기를 안다.
        detail["file_info"] = info
        extension = non_tabular_extension(info)
        if file_data and extension and len(endpoints) == 1:
            detail["file_info"]["note"] = (f"확장자 {extension}는 call_public_api가 행으로 읽지 못해 내려받지 않습니다."
                                           " 문서 화면(page_url)에서 받으라고 알리세요.")
    freshness = project_freshness(payload.get("freshness"))
    if freshness:
        detail["freshness"] = freshness
    notes = document_notes(payload)
    if notes:
        detail["document_notes"] = notes
    if doc_type_of(service_id) == FILE_API_TYPE:
        detail["file_api_note"] = FILE_API_NOTE
    diagnosis = operations_diagnosis(payload)
    if diagnosis:
        detail["diagnosis"] = {**diagnosis, "page_url": page_url(service_id)}
    return detail


def _platform_hints(operation: Any) -> dict[str, Any]:
    hints = {}
    if operation.agency_key_param:
        hints['agency_key_parameter'] = operation.agency_key_param
    if operation.call_policy.keyless_preview_rows:
        hints['keyless_preview'] = {'max_rows': operation.call_policy.keyless_preview_rows,
                                    'pagination': False, 'total_count': False}
    if operation.call_policy.page_size_max:
        hints['page_size_max'] = operation.call_policy.page_size_max
    return hints


def project_operation(operation: Any) -> dict[str, Any]:
    row = asdict(operation)
    # 키 인자 이름만 알린다. 값은 서버가 넣고 결과에서도 가린다.
    row["needs_service_key"] = bool(row.pop("key_param", None))
    # 기관 키가 필요한 연산은 이 서버가 부르지 않는다(data.go.kr 키를 남의 호스트로 보내지 않는다).
    agency_param = row.pop('agency_key_param', None)
    row["needs_agency_key"] = bool(agency_param)
    row.pop('sample_preview', None)
    row.pop('call_policy', None)
    row.update(_platform_hints(operation))
    params = []
    for param in row.get("params") or []:
        item = {key: param.get(key) for key in ("name", "required", "description", "default", "example") if key in param}
        role = role_label(param.get("semantic"))
        if role:
            item["meaning"] = role
        semantic = param.get("semantic") or {}
        for key in ("source_code_system", "code_slice", "paired_param"):
            if semantic.get(key):
                item[key] = semantic[key]
        params.append(item)
    row["params"] = params
    semantics = row.pop("semantics", None) or {}
    plan = call_plan(semantics) + unit_scope_notes(params) + unsourced_code_notes(params, semantics)
    if plan:
        row["plan"] = plan
    row.pop("notes", None)
    row.pop("units", None)
    row.pop("unit_fields", None)
    row.pop("non_measures", None)
    row.pop("identifiers", None)
    row.pop("group_dimensions", None)
    row.pop("measurement_axes", None)
    row.pop("collection_roles", None)
    row.pop("additivity", None)
    row.pop("non_additive", None)
    row.pop("paging", None)
    row.pop("response_fields", None)
    if operation.file_info.get("seoul_dataset"):
        row["outputs"] = operation.file_info.get("outputs", [])
        row["transport"] = "http"
        row.pop("file_info", None)
    if not row.get("file_info"):
        row.pop("file_info", None)
    if not row.get("method_note"):
        row.pop("method_note", None)
    return row
