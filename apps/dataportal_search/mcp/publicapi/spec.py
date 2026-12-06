"""Search 상세 문서에서 호출 가능한 GET 연산만 골라 낸다.

명세의 소유자는 crawler(``api_spec``)이고 그것을 HTTP로 전달하는 소유자는 Search다.
여기서는 Search 상세 응답을 이 모듈이 쓸 좁은 타입(:class:`OperationInfo`)으로 줄인다.
남의 JSON을 원형 그대로 들고 다니지 않으므로 Search가 필드를 더해도 번지지 않는다.

서비스키 인자는 명세상 평범한 요청인자로 적혀 있지만 사람이 채울 값이 아니다.
그래서 ``params``에서 뺀다. 포털 공통 키 수신 호스트의 키 자리는 ``key_param``이고
호출부는 그 이름만 보고 서버가 가진 data.go.kr 키를 넣는다. 다른 호스트(기관 API)의 키
자리는 그 기관이 발급한 키라 ``agency_key_param``으로 따로 둔다. 여기에는 data.go.kr 키를
넣지 않는다. 남의 호스트로 내 키를 보내지 않기 위해서다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable, Iterator
from urllib.parse import parse_qsl, unquote, urldefrag, urlsplit

from ..doc_types import is_file_data
from .models import PublicApiError
from .platform_policy import CallPolicy, narrow_policy


@dataclass(frozen=True)
class Paging:
    """연산이 쪽을 넘기는 인자 이름. 기관마다 달라(pageNo·pageIndex·page·startPage) 명세가 밝힌 이름만 쓴다."""

    page: str | None = None
    size: str | None = None
    # 시작·끝 행 번호로 범위를 받는 인자(startIndex·endIndex). 이어 받지 않고 다음 범위를 줄 인자로만 알린다.
    range: tuple[str, ...] = ()


@dataclass(frozen=True)
class OperationInfo:
    """한 문서의 GET 연산 하나. URL은 서버가 정하고 클라이언트가 주지 못한다."""

    operation_id: str
    method: str
    url: str
    summary: str
    params: tuple[dict[str, Any], ...]
    # data.go.kr 서비스키를 넣을 인자 이름. 공통 키 수신 호스트에서만 정해진다.
    key_param: str | None
    # 기관키 인자 이름. local에서 호스트·인자별로 등록한 키만 사용한다.
    agency_key_param: str | None = None
    # Search가 판단한 연산 요약을 좁힌 것: sweep·period_range·region_params·coordinate_box·requires_from.
    semantics: dict[str, Any] = field(default_factory=dict)
    # 출력 필드 이름 -> 단위(Search가 설명에서 읽은 것). 수치 통계에 단위를 붙인다.
    units: dict[str, str] = field(default_factory=dict)
    # Search가 날짜·식별자·지역이라고 판단한 출력 필드. 숫자처럼 생겨도 수치 통계에서 뺀다.
    non_measures: frozenset[str] = frozenset()
    # 집계 비교에서 빼는 행 식별자와, 이름 추측보다 우선해 보존할 날짜·지역·분류·단위 차원.
    identifiers: frozenset[str] = frozenset()
    group_dimensions: frozenset[str] = frozenset()
    # 값의 측정 지표를 구분하는 축. 시설 이름과 구별한다.
    measurement_axes: frozenset[str] = frozenset()
    classification_axes: frozenset[str] = frozenset()
    # 행정 계층은 Search가 지역으로 확인한 출력 열에서만 판단한다.
    regions: frozenset[str] = frozenset()
    region_codes: frozenset[str] = frozenset()
    # Search가 더해서 뜻이 없다고 한 수치 필드(농도·비율·온도). 합 대신 평균을 낸다.
    non_additive: frozenset[str] = frozenset()
    # Search가 합산할 축을 확정하지 못한 수치 필드(additive null). 합을 내지 않고 이유를 알린다.
    unknown_additive: frozenset[str] = frozenset()
    # 가산성 키 누락과 명시 null은 따로 보존한다. 이름 추측은 의미가 없는 열에만 쓴다.
    additivity: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Search가 수치라고 판단한 출력 필드. 값이 연도·시각 꼴(피해금액 1989백만원)이어도 수치 통계에 넣는다.
    measures: frozenset[str] = frozenset()
    # Search가 날짜라고 판단한 출력 필드. 숫자로 온 값(tmEqk 20261016123532)도 날짜 열로 보인다.
    dates: frozenset[str] = frozenset()
    # HHMM은 날짜 범위로 요약하지 않고 원행의 시각으로 보존한다.
    clock_fields: frozenset[str] = frozenset()
    # 그 가운데 시설·사업의 일이 일어난 날(설립·개설·허가, Search role event). 관측 기간 축이 아니다.
    event_dates: frozenset[str] = frozenset()
    # 검증된 관측 기간만 집단 경계로 쓰고, 관측 시점은 극값 발생일에 쓴다.
    period_dates: frozenset[str] = frozenset()
    observation_dates: frozenset[str] = frozenset()
    # 대상 간 가산성과 별개로 기간 합을 내지 않는 시점 값이다.
    stock_fields: frozenset[str] = frozenset()
    date_roles: dict[str, str] = field(default_factory=dict)
    validity: dict[str, dict[str, Any]] = field(default_factory=dict)
    # 출력 필드 이름 -> 그 필드의 단위를 값으로 담은 같은 행의 열(soxRst -> soxUnit).
    unit_fields: dict[str, str] = field(default_factory=dict)
    # Search가 전체 건수라고 판단한 출력 필드(권익위 resultCount 「전체건수」). 이름이 기관마다 달라 의미로 고른다.
    total_fields: frozenset[str] = frozenset()
    # 해당 연산의 출력 경로. 자료 목록 밖의 집계 필드를 단건 업무행으로 고르지 않는 데 쓴다.
    response_paths: tuple[str, ...] = ()
    response_fields: frozenset[str] = frozenset()
    # Search가 명세 경로에 붙인 병렬 목록 역할이다.
    collection_roles: dict[str, str] = field(default_factory=dict)
    # 포털 화면이 밝힌 파일의 확장자·전체 행(수집 당시). 파일 내려받기 연산이 하나뿐인 문서에만 둔다.
    file_info: dict[str, Any] = field(default_factory=dict)
    method_source: str = "spec"
    method_note: str = ""
    paging: Paging = field(default_factory=Paging)
    # 문서 전체에 걸린 사정(제공 중단 공지·합성데이터·안심구역 샘플). 결과를 실제 자료로 읽지 않게 한다.
    notes: dict[str, str] = field(default_factory=dict)
    call_policy: CallPolicy = field(default_factory=CallPolicy)
    sample_preview: bool = False

    @property
    def spec_incomplete(self):
        return not self.params and not self.response_fields and not self.response_paths


# 서비스키 인자 이름. 포털·기관마다 표기가 달라 대소문자와 구분기호를 지운 뒤 비교한다.
_KEY_PARAM_NAMES = frozenset(
    {
        "servicekey",
        "apikey",
        "openapikey",
        "key",
        "authkey",
        "authapikey",
        "accesskey",
        "certkey",
        "crtfckey",
        "encodingkey",
        "decodingkey",
        "인증키",
        "서비스키",
        "일반인증키",
    }
)
_KEY_PARAM_SUFFIXES = ("servicekey", "apikey", "authkey", "accesskey", "crtfckey")
# 기관 호스트에서만 키 자리로 보는 이름. 법제처(law.go.kr) OC는 사용자 이메일 ID로 받는 기관 인증값이다.
# 게이트웨이 연산의 같은 이름 인자는 평범한 인자일 수 있어 키로 보지 않는다.
_AGENCY_KEY_NAMES = frozenset({"oc"})
_NORMALIZE = re.compile(r"[^0-9a-z가-힣]+")


def normalize_param_name(name: str) -> str:
    return _NORMALIZE.sub("", str(name or "").strip().lower())


def is_key_param(name: str) -> bool:
    """이 인자가 서비스키 자리인지. 확인된 표기만 인정한다."""
    normalized = normalize_param_name(name)
    if not normalized:
        return False
    if normalized in _KEY_PARAM_NAMES:
        return True
    return normalized.endswith(_KEY_PARAM_SUFFIXES)


def is_agency_key_param(name: str) -> bool:
    """기관 인증값 이름. 전송 호스트 정책은 호출부에서 따로 판단한다."""
    return normalize_param_name(name) in _AGENCY_KEY_NAMES


def _key_param_name(names: list[str], url: str = "") -> str | None:
    """서비스키 자리 하나. 이름이 분명한 것(serviceKey 등)을 먼저 고른다.

    소상공인 상가정보 storeZoneOne은 상권번호 ``key``와 ``servicekey``를 함께 받는다. 먼저 나온 ``key``를
    키 자리로 잡으면 상권번호를 못 넣고 서비스키가 일반 필수 인자로 보인다.
    공통 키 수신처 밖의 기관 호스트에서는 기관 인증값 이름(법제처 OC)도 키 자리다.
    """
    agency = bool(url) and (urlsplit(url).hostname or "").lower() not in SERVICE_KEY_HOSTS
    keys = [name for name in names
            if is_key_param(name) or (agency and is_agency_key_param(name))]
    return min(keys, key=lambda name: normalize_param_name(name) in _GENERIC_KEY_NAMES, default=None)


_GENERIC_KEY_NAMES = frozenset({"key", "인증키"})


def _text(row: Any, key: str) -> str:
    if not isinstance(row, dict):
        return ""
    value = row.get(key)
    return "" if value is None else str(value).strip()


def _operation_url(endpoint: dict[str, Any]) -> str:
    """연산의 절대 URL. 없으면 빈 문자열이고 그 연산은 노출하지 않는다.

    호출 주소의 유일한 출처는 Search 상세의 ``endpoints[].url``이다.
    """
    candidate = _text(endpoint, "url")
    parsed = urlsplit(candidate)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return candidate
    return ""


def _operation_id(endpoint: dict[str, Any]) -> str:
    stated = _text(endpoint, "operation_id")
    if stated:
        return stated
    path = urlsplit(_text(endpoint, "path")).path.rstrip("/")
    tail = path.rsplit("/", 1)[-1]
    return tail or _text(endpoint, "endpoint_id")


# 인자 이름 자리에 들어온 화면 문구('검색 결과가 없습니다.')는 인자가 아니다. 공백·문장 끝 기호가 있는 이름은 버린다.
_NOT_PARAM_NAME = re.compile(r"\s|[.。!?]$|습니다")


def is_param_name(name: str) -> bool:
    return bool(name) and not _NOT_PARAM_NAME.search(name)


def _params_by_endpoint(detail: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    rows = detail.get("request_fields")
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("role") not in (None, "request"):
            continue
        name = _text(row, "name")
        endpoint_id = _text(row, "endpoint_id")
        if not is_param_name(name):
            continue
        item = {
            "name": name,
            "type": _text(row, "type"),
            "required": row.get("required") is True,
            "description": _text(row, "description"),
        }
        for key in ("default", "example"):
            if _text(row, key):
                item[key] = _text(row, key)
        semantic = narrow_semantic(row.get("semantic"))
        if semantic:
            item["semantic"] = semantic
        grouped.setdefault(endpoint_id, []).append(item)
    return grouped


# Search 상세의 의미 표시에서 이 모듈이 쓰는 칸만 받는다. Search가 칸을 더해도 번지지 않는다.
_SEMANTIC_KEYS = ("kind", "code_system", "level", "axis", "granularity", "side", "format", "form",
                  "source_code_system", "code_slice", "paired_param", "role", "schedule", "match", "bound",
                  "measure_role", "role_evidence")
_MAX_ENUM_VALUES = 30


def narrow_semantic(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or not isinstance(value.get("kind"), str):
        return {}
    out: dict[str, Any] = {key: str(value[key]) for key in _SEMANTIC_KEYS if isinstance(value.get(key), str)}
    values = value.get("values")
    if out["kind"] == "enum" and isinstance(values, list):
        out["values"] = [
            {"value": str(v.get("value")), "label": str(v.get("label"))}
            for v in values[:_MAX_ENUM_VALUES] if isinstance(v, dict)
        ]
    return out


def narrow_operation_semantics(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, Any] = {}
    if "numbered_code_axes" in (value.get("response_structure_hints") or []):
        out["response_structure_hints"] = ["numbered_code_axes"]
    scope = value.get("search_scope")
    if isinstance(scope, dict) and _text(scope, "keyword") and _text(scope, "selector"):
        out["search_scope"] = {key: _text(scope, key) for key in ("keyword", "selector")}
    sweep = value.get("sweep")
    if isinstance(sweep, dict) and _text(sweep, "param"):
        out["sweep"] = {"param": _text(sweep, "param"), "granularity": _text(sweep, "granularity")}
    # 시작·끝 짝의 목록이다. 한 연산에 기간이 여럿일 수 있다(설치연월·최종수정시점).
    pairs = value.get("period_range")
    if isinstance(pairs, list):
        out["period_range"] = [
            {k: _text(pair, k) for k in ("start", "end", "granularity") if _text(pair, k)}
            for pair in pairs if isinstance(pair, dict) and _text(pair, "start") and _text(pair, "end")
        ]
    regions = value.get("region_params")
    if isinstance(regions, list):
        out["region_params"] = [
            {key: _text(r, key) for key in ("param", "code_system", "source_code_system", "code_slice", "paired_param", "level")
             if _text(r, key)}
            for r in regions if isinstance(r, dict) and _text(r, "param")
        ]
    box = value.get("coordinate_box")
    if isinstance(box, list):
        out["coordinate_box"] = [str(name) for name in box if isinstance(name, str) and name]
    requires = value.get("requires_from")
    if isinstance(requires, list):
        out["requires_from"] = [
            {"param": _text(r, "param"), "operation_id": _text(r, "operation_id"), "field": _text(r, "field"),
             **({"optional": True} if r.get("optional") is True else {})}
            for r in requires if isinstance(r, dict) and _text(r, "param")
        ]
    # 같은 문서에 값을 주는 연산이 없을 때 그 값을 출력하는 다른 문서(최대 3개, 서로 대안).
    documents = value.get("requires_from_documents")
    if isinstance(documents, list):
        out["requires_from_documents"] = [
            {**{key: _text(r, key) for key in ("param", "service_id", "document", "operation_id", "field")},
             **({"needs_verification": True} if r.get("needs_verification") is True else {})}
            for r in documents if isinstance(r, dict) and _text(r, "param") and _text(r, "service_id")
        ]
    return {key: item for key, item in out.items() if item}


def _output_semantics(detail: dict[str, Any]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    rows = detail.get("response_fields")
    for row in rows if isinstance(rows, list) else []:
        semantic = row.get("semantic") if isinstance(row, dict) else None
        if isinstance(semantic, dict) and _text(row, "name"):
            yield _text(row, "endpoint_id"), _text(row, "name"), semantic


def _units_by_endpoint(detail: dict[str, Any]) -> dict[str, dict[str, str]]:
    units: dict[str, dict[str, str]] = {}
    for endpoint, name, semantic in _output_semantics(detail):
        if isinstance(semantic.get("unit"), str):
            # 명세에서 온 단위라 자르지 않는다(/100㎖처럼 뒤가 잘리면 다른 단위가 된다).
            units.setdefault(endpoint, {})[name] = semantic["unit"]
    return units


def _unit_fields_by_endpoint(detail: dict[str, Any]) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for endpoint, name, semantic in _output_semantics(detail):
        if isinstance(semantic.get("unit_field"), str) and semantic["unit_field"]:
            found.setdefault(endpoint, {})[name] = semantic["unit_field"]
    return found


# 방향(풍향·방위)은 각도라 더하지 않는다.
_NON_MEASURE_KINDS = frozenset({"date", "identifier", "region", "category", "coded_value", "direction", "unknown", "total_count"})


def _names_by_endpoint(detail: dict[str, Any], wanted: Callable[[dict[str, Any]], bool]) -> dict[str, frozenset[str]]:
    names: dict[str, set[str]] = {}
    for endpoint, name, semantic in _output_semantics(detail):
        if wanted(semantic):
            names.setdefault(endpoint, set()).add(name)
    return {endpoint: frozenset(found) for endpoint, found in names.items()}


def _non_measures_by_endpoint(detail: dict[str, Any]) -> dict[str, frozenset[str]]:
    grouped = _names_by_endpoint(detail, lambda semantic: semantic.get("kind") in _NON_MEASURE_KINDS)
    kinds: dict[str, set[str]] = {}
    for _, name, semantic in _output_semantics(detail):
        kinds.setdefault(name, set()).add(str(semantic.get("kind") or ""))
    excluded = {name for name, found in kinds.items() if found <= _NON_MEASURE_KINDS}
    declared: dict[str, set[str]] = {}
    rows = detail.get("response_fields")
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict):
            declared.setdefault(_text(row, "endpoint_id"), set()).add(_text(row, "name"))
    # 목록 명세에 빠진 출력만 같은 문서의 제외 근거를 쓴다. 해당 연산의 정의와 충돌하면 빌리지 않는다.
    endpoints = detail.get("endpoints")
    for endpoint in endpoints if isinstance(endpoints, list) else []:
        if isinstance(endpoint, dict):
            key = _text(endpoint, "endpoint_id")
            grouped[key] = grouped.get(key, frozenset()) | (excluded - declared.get(key, set()))
    return grouped


def _total_fields_by_endpoint(detail: dict[str, Any]) -> dict[str, frozenset[str]]:
    """연산마다 Search가 전체 건수라고 판단한 출력 필드(kind total_count). 이름이 기관마다 달라 이름 목록으로 고르지 않는다."""
    return _names_by_endpoint(detail, lambda semantic: semantic.get("kind") == "total_count")


def _response_paths_by_endpoint(detail: dict[str, Any]) -> dict[str, tuple[str, ...]]:
    grouped: dict[str, list[str]] = {}
    for row in detail.get("response_fields") or []:
        if isinstance(row, dict) and row.get("role") in (None, "response") and _text(row, "path"):
            grouped.setdefault(_text(row, "endpoint_id"), []).append(_text(row, "path"))
    return {endpoint: tuple(paths) for endpoint, paths in grouped.items()}


def _dates_by_endpoint(detail: dict[str, Any]) -> dict[str, frozenset[str]]:
    return _names_by_endpoint(detail, lambda semantic: semantic.get("kind") == "date")


def _event_dates_by_endpoint(detail: dict[str, Any]) -> dict[str, frozenset[str]]:
    return _names_by_endpoint(detail, lambda semantic: semantic.get("kind") == "date" and semantic.get("role") == "event")


def _measures_by_endpoint(detail: dict[str, Any]) -> dict[str, frozenset[str]]:
    return _names_by_endpoint(detail, lambda semantic: semantic.get("kind") == "numeric")


def _non_additive_by_endpoint(detail: dict[str, Any]) -> dict[str, frozenset[str]]:
    return _names_by_endpoint(detail, lambda semantic: semantic.get("kind") == "numeric" and semantic.get("additive") is False)


def _unknown_additive_by_endpoint(detail: dict[str, Any]) -> dict[str, frozenset[str]]:
    return _names_by_endpoint(detail, lambda semantic: semantic.get("kind") == "numeric"
                              and "additive" in semantic and semantic["additive"] is None)


# 표 형식과 본문 문서 형식은 수신을 허용하고, 실제 형식은 파일 서명·구조로 확인한다.
TABULAR_EXTENSIONS = frozenset({"CSV", "TSV", "TXT", "JSON", "XML"})
DOCUMENT_EXTENSIONS = frozenset({"PDF", "HWPX", "DOCX", "ODT", "PPTX", "HWP", "XLSX"})


def non_tabular_extension(info: dict[str, Any]) -> str:
    """화면의 확장자가 행으로 읽을 수 없는 형식이면 그 이름. 모르거나 여러 형식이 적혀 있으면 빈 문자열이다."""
    extension = str(info.get("extension") or "")
    return extension if re.fullmatch(r"[A-Z0-9]{2,6}", extension) and extension not in TABULAR_EXTENSIONS | DOCUMENT_EXTENSIONS else ""


def row_accessible(operations: Iterable[OperationInfo]) -> bool:
    """다운로드의 존재와 전송 전 형식 거절을 구별한다. 미확인 형식은 기존처럼 둔다."""
    return any(not non_tabular_extension(operation.file_info) for operation in operations)


def file_info(detail: dict[str, Any]) -> dict[str, Any]:
    """Search 상세의 file_info(확장자·전체 행)를 좁힌 것."""
    value = detail.get("file_info")
    if not isinstance(value, dict):
        return {}
    out: dict[str, Any] = {}
    if isinstance(value.get("extension"), str) and value["extension"].strip():
        out["extension"] = value["extension"].strip().upper()[:10]
    if isinstance(value.get("total_rows"), int) and not isinstance(value["total_rows"], bool) and value["total_rows"] >= 0:
        out["total_rows"] = value["total_rows"]
    if value.get("delivery") in ("agency", "portal"):
        out["delivery"] = value["delivery"]
    url = value.get("agency_url")
    if out.get("delivery") == "agency" and isinstance(url, str):
        try:
            parts = urlsplit(url)
            if parts.scheme in {"http", "https"} and parts.hostname and not parts.username and not parts.password:
                from .service_key import redact_response_urls
                out["agency_url"] = redact_response_urls(url)[0]
        except ValueError:
            pass
    return out


# 공공데이터포털 게이트웨이(apis.data.go.kr)의 REST 연산은 모두 GET 조회다. OLD 문서 화면은
# 방식을 밝히지 않아 명세에 unverified로 남으므로, 이 호스트에 한해서만 GET으로 본다.
GATEWAY_GET_HOSTS = frozenset({"apis.data.go.kr", "api.data.go.kr"})
# Search와는 모듈 경계를 넘어 import하지 않고 각자 둔다. 키 수신 허용은 게이트웨이 동작과 별개다.
SERVICE_KEY_HOSTS = frozenset({"apis.data.go.kr", "api.data.go.kr", "api.odcloud.kr"})


def is_service_key_url(url: str) -> bool:
    """공통 키를 보낼 수 있는 정확한 호스트·HTTPS·기본 포트·사용자정보 없는 주소."""
    try:
        parts = urlsplit(url)
        return ((parts.hostname or "").lower() in SERVICE_KEY_HOSTS and parts.scheme == "https"
                and parts.port in (None, 443) and parts.username is None and parts.password is None)
    except ValueError:
        return False


def is_gateway_url(url: str) -> bool:
    return (urlsplit(url).hostname or "").lower() in GATEWAY_GET_HOSTS


FILE_DOWNLOAD_HOST = "www.data.go.kr"
FILE_DOWNLOAD_PATH = "/cmm/cmm/fileDownload.do"


# 게이트웨이(apis.data.go.kr) 연산이 공통으로 받는 쪽수·형식 인자.
GATEWAY_COMMON_PARAMS = ("pageNo", "numOfRows", "_type", "type", "returnType", "dataType", "resultType")
_GATEWAY_PAGING = ("pageNo", "numOfRows")
# 쪽 번호·쪽 크기·행 범위 인자 이름(소문자, 구분기호 없음). 앞에 나온 인자가 먼저다.
_PAGE_NAMES = frozenset({"pageno", "pageindex", "page", "currentpage", "startpage", "pindex"})
_SIZE_NAMES = frozenset({"numofrows", "pageunit", "perpage", "pagesize", "rowscount", "recordcountperpage",
                         "countperpage", "numrows", "psize", "pgsz"})
_RANGE_NAMES = frozenset({"startindex", "endindex", "startidx", "endidx", "firstindex", "lastindex",
                          "startrow", "endrow", "skiprow"})


def is_page_size_param(name: str) -> bool:
    """쪽 크기 인자(numOfRows·pageUnit·perPage 등)인지."""
    return normalize_param_name(name) in _SIZE_NAMES


_FORMAT_PARAM_NAMES = frozenset(normalize_param_name(name) for name in GATEWAY_COMMON_PARAMS)


def is_control_param(name: str) -> bool:
    """자료를 거르지 않는 인자(쪽 번호·쪽 크기·행 범위·응답 형식)인지."""
    normalized = normalize_param_name(name)
    return normalized in _PAGE_NAMES | _SIZE_NAMES | _RANGE_NAMES | _FORMAT_PARAM_NAMES


def paging_of(params: Iterable[str | dict[str, Any]], url: str) -> Paging:
    """연산 인자에서 쪽 번호·쪽 크기·행 범위 인자를 고른다. 명세에 없는 인자를 넣지 않는다.

    역할은 Search가 정한 의미(semantic kind=paging의 role: page·size·row_start·row_end·offset)를 먼저 쓴다.
    Search는 위치 이름(firstIndex·startIndex)만 설명을 따른다(명세가 「페이지 번호」라고 한 firstIndex는 쪽 번호).
    의미가 없는 인자만 이름으로 정한다.

    게이트웨이 연산이 다른 쪽 인자(pageIndex·pageUnit·startIndex)를 밝히지 않았으면 공통 인자 pageNo·numOfRows로
    본다. 다른 쪽 인자를 밝힌 연산에 pageNo를 넣으면 그 API는 1쪽을 다시 준다(15098491 pageIndex).
    """
    rows = [row if isinstance(row, dict) else {"name": row} for row in params]
    names = [str(row.get("name") or "") for row in rows]
    roles = {
        str(row.get("name") or ""): (row.get("semantic") or {}).get("role")
        for row in rows
        if isinstance(row.get("semantic"), dict) and row["semantic"].get("kind") == "paging"
    }

    def first(group: frozenset[str], role: str) -> str | None:
        declared = next((name for name in names if roles.get(name) == role), None)
        if declared:
            return declared
        return next((name for name in names if roles.get(name) is None and normalize_param_name(name) in group), None)

    page, size = first(_PAGE_NAMES, "page"), first(_SIZE_NAMES, "size")
    ranged = tuple(
        name for name in names
        if roles.get(name) in ("row_start", "row_end", "offset")
        or (roles.get(name) is None and normalize_param_name(name) in _RANGE_NAMES)
    )
    gateway = (urlsplit(url).hostname or "").lower() in GATEWAY_GET_HOSTS
    if gateway and not ranged and page in (None, "pageNo") and size in (None, "numOfRows"):
        page, size = page or "pageNo", size or "numOfRows"
    return Paging(page, size, ranged)


def gateway_common_params(url: str, documented: Iterable[str]) -> list[str]:
    """문서 표에 없어도 게이트웨이로 보내도록 허용하는 공통 인자(쪽수·응답 형식).

    pageNo·numOfRows는 그 연산이 다른 이름으로 쪽을 넘기지 않을 때만 낸다. 실제로 처리하는지는 API마다 다르다.
    """
    documented = set(documented)
    if (urlsplit(url).hostname or "").lower() not in GATEWAY_GET_HOSTS:
        return []
    paging = paging_of(documented, url)
    return [name for name in GATEWAY_COMMON_PARAMS if name not in documented
            and (name not in _GATEWAY_PAGING or name in (paging.page, paging.size))]


def is_file_download_url(url: str) -> bool:
    """포털 파일데이터의 검토된 다운로드 주소만 허용한다."""
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and parsed.netloc == FILE_DOWNLOAD_HOST
        and parsed.path == FILE_DOWNLOAD_PATH
    )


# 이름이 상태를 바꾸는 요청인 연산. 게이트웨이가 GET으로 받아도 읽기 전용 조회기에 내지 않는다
# (소상공인 상가정보의 reqStoreModify는 상가업소 정보 변경요청이다).
# 동사로 시작하거나(req 접두 포함) 동사로 끝나는 camelCase 이름만 본다. getUpdateHistory 같은 조회는 남긴다.
_WRITE_OPERATION = re.compile(
    r"^(?:req)?(?:insert|update|delete|modify|remove|save|join|withdraw|withdrawal|dormancy)(?:[A-Z_]|$)"
    r"|(?:Insert|Update|Delete|Modify|Remove|Save|Join|Withdraw|Withdrawal|Dormancy)$"
)


def is_write_operation(operation_id: str) -> bool:
    return bool(_WRITE_OPERATION.search(operation_id))


def _is_get(endpoint: dict[str, Any], url: str) -> bool:
    method = _text(endpoint, "method").upper()
    if method == "GET":
        return True
    return method == "UNVERIFIED" and (urlsplit(url).hostname or "").lower() in GATEWAY_GET_HOSTS


_EXCLUSION_HINTS = {
    "no_spec": ("수집된 호출 명세가 없습니다.", "이 문서는 명세 재수집이 필요해 현재 MCP로 호출할 수 없습니다. 주소·연산을 추측하지 말고 search_api_docs로 같은 기관·주제의 호출 가능한 다른 문서를 찾으세요. LINK는 외부 기관 명세 수집 여부도 확인하세요."),
    "no_file_download": ("호출 가능한 파일 내려받기 연산이 없습니다.", "문서 화면에서 파일 제공·내려받기 주소를 확인하세요."),
    "unverified_external_method": ("외부 호스트의 method가 미검증이라 GET으로 볼 수 없습니다.", "기관 명세에서 GET 여부를 확인하세요. 게이트웨이 GET 정책은 외부 호스트에 적용하지 않습니다."),
    "non_get": ("명세 method가 GET이 아니거나 확인되지 않았습니다.", "이 MCP는 GET 조회만 지원합니다. 문서 화면에서 읽기 전용 GET 연산을 확인하세요."),
    "invalid_url": ("명세에 절대 호출 주소가 없습니다.", "문서 화면에서 실제 API 호출 주소를 확인하세요."),
    "unsupported_portal_url": ("검토된 포털 파일 내려받기 주소가 아닙니다.", "문서 화면에서 내려받기 주소를 확인하세요. 포털 화면 주소는 호출하지 않습니다."),
    "write_operation": ("이름이 상태 변경 요청(등록·수정·삭제)인 연산이라 읽기 전용 정책상 제외했습니다.",
                        "이 MCP는 조회만 합니다. 같은 문서의 조회 연산을 고르세요."),
    "no_operation_id": ("명세에 연산 식별자가 없습니다.", "문서 화면의 연산 명세를 확인하세요."),
}


def _exclusion_reason(endpoint: dict[str, Any], file_data: bool) -> str:
    url = _operation_url(endpoint)
    if file_data and not is_file_download_url(url):
        return "no_file_download"
    if not url:
        return "invalid_url"
    if (urlsplit(url).hostname or "").lower() == FILE_DOWNLOAD_HOST and not is_file_download_url(url):
        return "unsupported_portal_url"
    if not _is_get(endpoint, url):
        return "unverified_external_method" if _text(endpoint, "method").upper() == "UNVERIFIED" else "non_get"
    operation_id = _operation_id(endpoint)
    if not operation_id:
        return "no_operation_id"
    # 수집된 식별자에는 get 접두가 붙을 수 있어 실제 경로의 마지막 동사도 같은 규칙으로 본다.
    path_name = urlsplit(_text(endpoint, "path") or url).path.rstrip("/").rsplit("/", 1)[-1]
    if is_write_operation(operation_id) or is_write_operation(path_name):
        return "write_operation"
    return ""


# 문서 설명의 제공 중단 공지(「API 서비스 제공을 일시 중단합니다」). 「서비스 중단 안내」 같은 게시판 주제나
# 「갱신이 일시 중단된 이력」, 「해당 항목의 제공이 중단됨」(열 하나)은 문서 전체의 공지가 아니므로 끝맺는 말까지 본다.
_SUSPENDED = re.compile(
    r"(?:제공|서비스)[을를이가]?\s*(?:일시\s*)?중단(?:합니다|하였습니다|했습니다|되었습니다|됐습니다|됩니다)"
)
_SYNTHETIC = re.compile(r"합성\s*데이터")
_SAFE_ZONE = re.compile(r"데이터\s*안심\s*구역")
_NOTE_TEXT = {
    "synthetic": "합성데이터입니다(실제 기록이 아니라 원본의 분포를 흉내 내 만든 자료). 값을 실제 현황으로 답하지 마세요.",
    "sample_only": "데이터안심구역에서만 쓰는 자료의 샘플입니다(문서 설명 참고). 건수·값을 전체 자료로 답하지 마세요.",
}


def _sentence(text: str, start: int, end: int) -> str:
    """찾은 표현이 든 문장(앞뒤 120자 안). 공지를 해석하지 않고 원문 그대로 보인다."""
    lefts = [text.rfind(mark, 0, start) + len(mark) for mark in ("다.", "\n", "※") if text.rfind(mark, 0, start) >= 0]
    rights = [text.find(mark, end) + len(mark) for mark in ("다.", "\n") if text.find(mark, end) >= 0]
    return " ".join(text[max(max(lefts, default=0), start - 120):min(min(rights, default=len(text)), end + 120)].split())


def document_notes(detail: dict[str, Any]) -> dict[str, str]:
    """문서 전체에 걸린 사정: 제공 중단 공지(``suspended``, 설명 원문), 제목의 합성데이터(``synthetic``),
    데이터안심구역 샘플(``sample_only``). 근거는 Search 상세의 이름·설명뿐이다."""
    name, description = _text(detail, "name"), _text(detail, "description")
    notes: dict[str, str] = {}
    found = _SUSPENDED.search(description)
    if found:
        notes["suspended"] = _sentence(description, found.start(), found.end())
    if _SYNTHETIC.search(name):
        notes["synthetic"] = _NOTE_TEXT["synthetic"]
    if _SAFE_ZONE.search(description) and "샘플" in description:
        notes["sample_only"] = _NOTE_TEXT["sample_only"]
    return notes


SUSPENDED_NEXT = "활용신청해도 쓸 수 없을 수 있습니다. 활용신청을 권하지 말고 공지 원문과 함께 다른 문서를 찾으세요."


def operations_diagnosis(detail: dict[str, Any]) -> dict[str, Any] | None:
    """빈 연산 목록의 제외 사유와 제공 중단 공지. 호출 정책과 같은 판단을 쓴다.

    연산이 있어도 설명에 제공 중단 공지가 있으면 그것을 알린다. 연산이 없으면 사유별 제외 개수를 내고, 명세에
    연산이 하나도 없으면 개수를 0으로 적지 않는다.
    """
    suspended = document_notes(detail).get("suspended")
    if operations_from_detail(detail):
        if suspended:
            return {"cause": "suspended", "message": f"문서 설명에 제공 중단 공지가 있습니다: {suspended}",
                    "next": SUSPENDED_NEXT}
        return None
    file_data = is_file_data(_text(detail, "service_id"))
    endpoints = detail.get("endpoints")
    reasons: dict[str, int] = {}
    for endpoint in endpoints if isinstance(endpoints, list) else []:
        if isinstance(endpoint, dict):
            cause = _exclusion_reason(endpoint, file_data)
            if cause:
                reasons[cause] = reasons.get(cause, 0) + 1
    excluded = [{"cause": key, "count": count} for key, count in reasons.items()]
    if not reasons:
        reasons["no_file_download" if file_data else "no_spec"] = 0
    cause = next(iter(reasons)) if len(reasons) == 1 else "no_read_operations"
    diagnosis = {"cause": cause, "message": " ".join(_EXCLUSION_HINTS[key][0] for key in reasons),
                 "next": " ".join(_EXCLUSION_HINTS[key][1] for key in reasons)}
    if excluded:
        diagnosis["excluded"] = excluded
    if suspended:
        diagnosis.update(cause="suspended", message=f"문서 설명에 제공 중단 공지가 있습니다: {suspended} "
                         + diagnosis["message"], next=SUSPENDED_NEXT)
    return diagnosis


def operations_from_detail(detail: dict[str, Any]) -> list[OperationInfo]:
    """Search 상세 문서 하나를 호출 가능한 GET 연산 목록으로 줄인다."""
    endpoints = detail.get("endpoints")
    grouped = _params_by_endpoint(detail)
    units = _units_by_endpoint(detail)
    unit_fields = _unit_fields_by_endpoint(detail)
    non_measures = _non_measures_by_endpoint(detail)
    identifiers = _names_by_endpoint(detail, lambda semantic: semantic.get("kind") == "identifier")
    regions = _names_by_endpoint(detail, lambda semantic: semantic.get("kind") == "region"
                                 and semantic.get("code_system") in (None, "", "name"))
    region_codes = _names_by_endpoint(detail, lambda semantic: semantic.get("kind") == "region"
                                      and semantic.get("code_system") not in (None, "", "name", "latlon", "kma_grid", "projected"))
    group_dimensions = _names_by_endpoint(detail, lambda semantic: semantic.get("kind") in {
        "date", "region", "category", "coded_value", "direction"})
    measurement_axes = _names_by_endpoint(detail, lambda semantic: semantic.get("role") == "measurement_axis")
    classification_axes = _names_by_endpoint(detail, lambda semantic: semantic.get("role") == "classification_axis")
    non_additive = _non_additive_by_endpoint(detail)
    unknown_additive = _unknown_additive_by_endpoint(detail)
    additivity: dict[str, dict[str, dict[str, Any]]] = {}
    validity: dict[str, dict[str, dict[str, Any]]] = {}
    date_roles: dict[str, dict[str, str]] = {}
    outputs = list(_output_semantics(detail))
    numeric_names: dict[str, set[str]] = {}
    for endpoint, name, semantic in outputs:
        if semantic.get("kind") == "numeric":
            numeric_names.setdefault(endpoint, set()).add(name)
        if semantic.get("kind") == "date":
            date_roles.setdefault(endpoint, {})[name] = semantic.get("role") if semantic.get("role") in {
                "event", "history", "observation_time", "observation_period"} else "unknown"
    for endpoint, name, semantic in outputs:
        if semantic.get("kind") != "numeric":
            continue
        contract = {}
        ratio = semantic.get("ratio")
        if (isinstance(ratio, dict) and ratio.get("scope") == "same_row" and _text(ratio, "evidence")
                and all(isinstance(ratio.get(key), str) for key in ("numerator", "denominator"))
                and {ratio.get("numerator"), ratio.get("denominator")} <= numeric_names.get(endpoint, set())
                and len({name, ratio.get("numerator"), ratio.get("denominator")}) == 3):
            contract["ratio"] = {key: _text(ratio, key) for key in ("numerator", "denominator", "scope", "evidence")}
            contract["ratio"]["subset"] = ratio.get("subset") is True
        for key in ("validity_unverified", "unit_conflict"):
            if _text(semantic, key):
                contract[key] = _text(semantic, key)
        missing = semantic.get("missing_values")
        if isinstance(missing, list):
            contract["missing_values"] = [str(value) for value in missing if isinstance(value, (str, int, float))]
        if contract:
            validity.setdefault(endpoint, {})[name] = contract
    for endpoint, name, semantic in _output_semantics(detail):
        if semantic.get("kind") == "numeric":
            state = semantic.get("additive")
            additivity.setdefault(endpoint, {})[name] = {
                "value": state if state is True or state is False else None,
                "source": "explicit" if "additive" in semantic else "missing",
                "evidence": str(semantic.get("evidence") or ""),
                "measure_role": semantic.get("measure_role") if semantic.get("measure_role") in {"quantity", "measure"} else "",
                "role_evidence": semantic.get("role_evidence") if semantic.get("role_evidence") in {"description", "unit", "structure", "name"} else "",
            }
    measures = _measures_by_endpoint(detail)
    dates = _dates_by_endpoint(detail)
    clock_fields = _names_by_endpoint(detail, lambda semantic: semantic.get("kind") == "date"
                                     and semantic.get("granularity") == "HM")
    event_dates = _event_dates_by_endpoint(detail)
    period_dates = _names_by_endpoint(detail, lambda semantic: semantic.get("kind") == "date"
                                     and semantic.get("role") == "observation_period")
    observation_dates = _names_by_endpoint(detail, lambda semantic: semantic.get("kind") == "date"
                                          and semantic.get("role") in {"observation_period", "observation_time"})
    stocks = _names_by_endpoint(detail, lambda semantic: semantic.get("kind") == "numeric"
                               and semantic.get("temporal_kind") == "stock")
    totals = _total_fields_by_endpoint(detail)
    response_paths = _response_paths_by_endpoint(detail)
    collections: dict[str, dict[str, str]] = {}
    for row in detail.get("response_fields") or []:
        if isinstance(row, dict) and (row.get("semantic") or {}).get("kind") == "collection":
            role = row["semantic"].get("role")
            if role in {"column_labels", "data", "control"} and _text(row, "path"):
                collections.setdefault(_text(row, "endpoint_id"), {})[_text(row, "path")] = role
    result: list[OperationInfo] = []
    seen: set[str] = set()
    # 파일데이터(fileData_api·fileData_csv)는 내려받기 주소만 부른다. 포털 오픈API는 부르지 않는다.
    file_data = is_file_data(_text(detail, "service_id"))
    notes = document_notes(detail)
    for endpoint in endpoints if isinstance(endpoints, list) else []:
        if not isinstance(endpoint, dict):
            continue
        url = _operation_url(endpoint)
        if _exclusion_reason(endpoint, file_data):
            continue
        operation_id = _operation_id(endpoint)
        if operation_id in seen:
            continue
        seen.add(operation_id)

        params: list[dict[str, Any]] = []
        named: set[str] = set()
        rows = []
        for row in grouped.get(_text(endpoint, "endpoint_id"), []):
            if row["name"] not in named:
                named.add(row["name"])
                rows.append(row)
        key_name = _key_param_name([row["name"] for row in rows], url)
        params = [row for row in rows if row["name"] != key_name]
        gateway = is_gateway_url(url)
        common_key = (urlsplit(url).hostname or "").lower() in SERVICE_KEY_HOSTS
        key_param = key_name if common_key else None
        if gateway and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_param or ""):
            # 게이트웨이 연산은 모두 서비스키를 받는다. 화면 표가 키 행을 빠뜨린 연산도 있고, 표준데이터 화면은
            # 키 행을 한글 항목명('서비스키')으로만 적는다. 그 이름으로 보내면 게이트웨이는 키가 없다고 한다.
            key_param = "serviceKey"
        result.append(
            OperationInfo(
                operation_id=operation_id,
                method="GET",
                url=url,
                summary=_text(endpoint, "summary"),
                params=tuple(params),
                key_param=key_param,
                agency_key_param=None if common_key else key_name,
                call_policy=narrow_policy(endpoint.get('call_policy'), params),
                semantics=narrow_operation_semantics(endpoint.get("semantics")),
                units=units.get(_text(endpoint, "endpoint_id"), {}),
                non_measures=non_measures.get(_text(endpoint, "endpoint_id"), frozenset()),
                identifiers=identifiers.get(_text(endpoint, "endpoint_id"), frozenset()),
                regions=regions.get(_text(endpoint, "endpoint_id"), frozenset()),
                region_codes=region_codes.get(_text(endpoint, "endpoint_id"), frozenset()),
                group_dimensions=group_dimensions.get(_text(endpoint, "endpoint_id"), frozenset())
                | frozenset(unit_fields.get(_text(endpoint, "endpoint_id"), {}).values()),
                measurement_axes=measurement_axes.get(_text(endpoint, "endpoint_id"), frozenset()),
                classification_axes=classification_axes.get(_text(endpoint, "endpoint_id"), frozenset()),
                non_additive=non_additive.get(_text(endpoint, "endpoint_id"), frozenset()),
                unknown_additive=unknown_additive.get(_text(endpoint, "endpoint_id"), frozenset()),
                additivity=additivity.get(_text(endpoint, "endpoint_id"), {}),
                measures=measures.get(_text(endpoint, "endpoint_id"), frozenset()),
                dates=dates.get(_text(endpoint, "endpoint_id"), frozenset()),
                clock_fields=clock_fields.get(_text(endpoint, "endpoint_id"), frozenset()),
                event_dates=event_dates.get(_text(endpoint, "endpoint_id"), frozenset()),
                period_dates=period_dates.get(_text(endpoint, "endpoint_id"), frozenset()),
                observation_dates=observation_dates.get(_text(endpoint, "endpoint_id"), frozenset()),
                stock_fields=stocks.get(_text(endpoint, "endpoint_id"), frozenset()),
                date_roles=date_roles.get(_text(endpoint, "endpoint_id"), {}),
                validity=validity.get(_text(endpoint, "endpoint_id"), {}),
                unit_fields=unit_fields.get(_text(endpoint, "endpoint_id"), {}),
                total_fields=totals.get(_text(endpoint, "endpoint_id"), frozenset()),
                response_paths=response_paths.get(_text(endpoint, "endpoint_id"), ()),
                response_fields=frozenset(str(row["name"]) for row in detail.get("response_fields", [])
                                          if isinstance(row, dict) and row.get("name")
                                          and row.get("endpoint_id", "") == _text(endpoint, "endpoint_id")),
                collection_roles=collections.get(_text(endpoint, "endpoint_id"), {}),
                method_source="gateway_policy" if _text(endpoint, "method").upper() == "UNVERIFIED" else "spec",
                method_note="명세 method 미검증, 게이트웨이 정책상 GET" if _text(endpoint, "method").upper() == "UNVERIFIED" else "",
                paging=paging_of(params, url),
                notes=notes,
            )
        )
    # 화면의 확장자·전체 행은 문서의 파일 하나를 말한다. 파일이 여럿이면 어느 것인지 몰라 붙이지 않는다.
    info = file_info(detail)
    if file_data and info and len(result) == 1:
        result[0] = replace(result[0], file_info=info)
    elif file_data and info:
        delivery = {key: info[key] for key in ("delivery", "agency_url") if key in info}
        result = [replace(operation, file_info=delivery) for operation in result]
    return result


# 기관 페이지 링크와 API 응답 속 문서 링크의 안전 검사. MCP 도구층과 응답 해석층이 함께 쓰므로
# 해석층(publicapi)에 둔다. 도구층에 두면 응답 해석이 MCP SDK에 묶인다.
def checked_url(url, host=None):
    url = re.sub(r";jsessionid=[^/?#;\s]*", "", url.strip(), flags=re.I).strip()
    parts = urlsplit(url)
    if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None or parts.password is not None
            or parts.port not in (None, 80 if parts.scheme == "http" else 443)
            or (host and parts.hostname != host)):
        raise PublicApiError("기관 원본과 같은 호스트의 기본 포트 http(s) 링크만 읽습니다.")
    if (any(is_key_param(unquote(name)) or is_agency_key_param(unquote(name))
            for name, _ in parse_qsl(parts.query)) or re.search(r'[\x00-\x20]', url)
            or '[redacted]' in unquote(url) or '***' in unquote(url)):
        raise PublicApiError("인증값이 있는 주소는 읽지 않습니다.")
    return urldefrag(url)[0]
