"""바깥 응답 거름(중앙 검색 서비스용, B안): 이용허락상 재배포가 허용되지 않은 문서의 설명 본문을 응답에서만 숨긴다.

색인·순위·상세 계산은 그대로 두고 라우트가 반환하기 직전에 한 번씩 부른다. 켜는 설정은 `config.PUBLIC_VIEW`(`NARA_SEARCH_PUBLIC_VIEW=1`) 하나이고
꺼져 있으면 이 파일은 불리지 않는다(응답이 바이트 단위로 같다).

판정은 `license.redistributable is True` 하나다. 이 값이 아니거나 모르면 숨긴다. 숨기는 방식은 허용 목록이다. 비재배포 문서는 아래 목록의 키만 남기고
나머지는 구조적으로 버리므로 응답에 새 필드가 생겨도 기본이 「숨김」이다.

남기는 것: 이름·기관·유형·`license`·포털 화면 주소, 그리고 사용자 PC의 MCP가 자기 키로 호출하고 파일을 받는 데 필요한 호출 명세(연산 주소·`operation_id`·
요청·출력 필드 이름과 형식·필수 여부)와 파일 내려받기 주소. 숨기는 것: 설명·요약·필드 설명·예시·키워드·분류·파일 프로파일·표본 값.
수집 메타데이터(`freshness`, `coverage`)는 우리가 만든 값이라 남기되 `coverage.region.observed_values`(파일 표본 값)만 뺀다.
숨긴 문서에는 `restricted: true`와 안내문을 붙여 소비자가 「본문 미공개, 포털 원문 확인」으로 안내하게 한다.
"""
from typing import Any, Callable

RESTRICTED_NOTE = "이용허락범위상 재배포가 허용되지 않아 설명·분류·필드 설명은 제공하지 않습니다. 호출 명세와 파일 주소만 남기며 설명은 포털 화면(info_url·source.url)에서 확인하세요."
UNKNOWN_LICENSE = {"known": False, "redistributable": False, "raw": ""}

CARD_KEYS = ("service_id", "api_type", "name", "provider_agency_name", "score", "license", "file_info")
DETAIL_KEYS = ("service_id", "api_type", "data_type", "name", "provider_agency_name", "info_url", "license", "file_info",
               "agency_source", "agency_source_status", "counts", "detail_source", "freshness")
ENDPOINT_KEYS = ("endpoint_id", "method", "path", "url", "operation_id", "call_policy", "semantics")
FIELD_KEYS = ("field_id", "endpoint_id", "name", "path", "role", "type", "required", "default", "semantic")
INVENTORY_ROW_KEYS = ("service_id", "doc_type", "name", "position", "relevance_band")
CATALOG_ROW_KEYS = ("service_id", "api_id", "name", "provider", "redistributable")
# detail_items_status에서 목록(service_id)마다 한 줄씩 나오는 칸
STATUS_LIST_KEYS = ("quarantined_lists", "collecting_lists", "enrichment_lists")


def open_license(license_value: Any) -> bool:
    return isinstance(license_value, dict) and license_value.get("redistributable") is True


def _pick(source: dict, keys) -> dict:
    return {key: source[key] for key in keys if key in source}


def _restricted(shown: dict) -> dict:
    return {**shown, "restricted": True, "restricted_note": RESTRICTED_NOTE}


def card(result: dict, allowed, license_of: Callable[[str], dict]) -> dict:
    """검색 결과 카드. 재배포 문서는 그대로, 아니면 허용 목록 키만(순위·점수는 유지)."""
    if result.get("service_id") in allowed:
        return result
    shown = _pick(result, CARD_KEYS)
    shown["license"] = license_of(result["service_id"]) if result.get("service_id") else dict(UNKNOWN_LICENSE)
    source = result.get("source")
    if isinstance(source, dict) and source.get("url"):
        shown["source"] = {"url": source["url"]}
    return _restricted(shown)


def _inventory(inventory: dict, allowed) -> dict:
    """개수·counts·bands는 전체 기준 그대로 두고 문서 행만 거른다."""
    documents = inventory.get("documents")
    if not isinstance(documents, dict):
        return inventory
    rows = {kind: [row if row.get("service_id") in allowed else _restricted(_pick(row, INVENTORY_ROW_KEYS)) for row in found]
            for kind, found in documents.items()}
    return {**inventory, "documents": rows}


def _items(items: list, status: dict, allowed) -> tuple[list, dict]:
    """허브 항목은 부모(상속 허락)가 재배포가 아니면 항목 자리 자체를 내지 않고 상태에 목록만 표시한다."""
    kept, hidden = [], {}
    # 항목 검색이 상한 전에 거르며 목록은 status["restricted_lists"]에 이미 있다. 여기서는 새는 행이 없게 한 번 더 확인만 한다.
    for row in items:
        if open_license(row.get("license")):
            kept.append({**row, "same_title_alternatives": [a for a in row["same_title_alternatives"] if open_license(a.get("license"))]}
                        if row.get("same_title_alternatives") else row)
        else:
            hidden[(row.get("service_id"), row.get("list_id"))] = None
    shown = dict(status)
    for name in STATUS_LIST_KEYS:
        if isinstance(shown.get(name), list):
            shown[name] = [line for line in shown[name] if line.get("service_id") in allowed]
    known = {(line["service_id"], line["list_id"]) for line in shown.get("restricted_lists", [])}
    extra = [{"service_id": sid, "list_id": lid} for sid, lid in hidden if (sid, lid) not in known]
    if extra:
        shown["restricted_lists"] = [*shown.get("restricted_lists", []), *extra]
    return kept, shown


def search(response: dict, allowed, license_of: Callable[[str], dict]) -> dict:
    out = dict(response)
    out["results"] = [card(row, allowed, license_of) for row in response.get("results") or []]
    if response.get("guidance_candidate"):
        out["guidance_candidate"] = card(response["guidance_candidate"], allowed, license_of)
    if isinstance(response.get("region_inventory"), dict):
        out["region_inventory"] = _inventory(response["region_inventory"], allowed)
    if "detail_items" in response:
        out["detail_items"], out["detail_items_status"] = _items(response["detail_items"], response.get("detail_items_status") or {}, allowed)
    return out


def detail(payload: dict) -> dict:
    """GET /services/{id}. 재배포 문서는 그대로, 아니면 허용 목록 필드와 호출 명세만."""
    if open_license(payload.get("license")):
        return payload
    shown = _pick(payload, DETAIL_KEYS)
    shown.setdefault("license", dict(UNKNOWN_LICENSE))
    if isinstance(payload.get("coverage"), dict):
        coverage = payload["coverage"]
        region = {k: v for k, v in (coverage.get("region") or {}).items() if k != "observed_values"}
        shown["coverage"] = {**coverage, "region": region} if "region" in coverage else coverage
    shown["endpoints"] = [_pick(row, ENDPOINT_KEYS) for row in payload.get("endpoints") or []]
    shown["request_fields"] = [_pick(row, FIELD_KEYS) for row in payload.get("request_fields") or []]
    shown["response_fields"] = [_pick(row, FIELD_KEYS) for row in payload.get("response_fields") or []]
    source = payload.get("source")
    if isinstance(source, dict) and source.get("url"):
        shown["source"] = {"url": source["url"]}
    return _restricted(shown)


def relations(payload: dict, allowed) -> dict:
    """양끝이 모두 재배포 문서인 엣지만 남긴다. 근거 문장이 숨긴 문서의 필드 이름을 담기 때문이다."""
    ids = payload.get("ids") or []
    edges = [edge for edge in payload.get("relations") or [] if edge.get("source") in allowed and edge.get("target") in allowed]
    return {**payload, "relations": edges, "restricted": [sid for sid in ids if sid not in allowed]}


def catalog_row(row: dict) -> dict:
    """GET /catalog 행. 키워드·분류는 설명 신호라 비재배포 문서에서 뺀다."""
    return row if row.get("redistributable") is True else _restricted(_pick(row, CATALOG_ROW_KEYS))
