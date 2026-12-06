"""
서비스 상세조회 제공자.

우선순위:
1. catalog.sqlite3 산출물이 있으면 DataRepository + DocumentBuilder 사용
2. 없으면 평면 apidata JSON({api_id}_{date}.json)을 파싱하는 fallback

두 경로 모두 같은 상세조회 계약(service_id, name, description,
provider_agency_name, category, endpoints, request_fields,
response_fields, source)을 반환한다.
"""
import json
import ipaddress
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, unquote, parse_qsl, urldefrag

from ..core import config
from ..core.service_id import split_service_id
from .data_loader import DataRepository, clean_text
from .document_builder import DocumentBuilder
from .source_inventory import build_flat_file_index, source_dirs, source_of
from .freshness import document_freshness
from .field_providers import FieldProviders
from .file_profiles import file_profiles
from .document_coverage import document_coverage
from .semantics import ProviderLookup, field_semantic, operation_param_semantics, operation_semantics


class DetailUnavailableError(RuntimeError):
    """상세조회 데이터 소스가 준비되지 않았을 때(503) 발생."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _relative_to_base(path: str | Path) -> str:
    """응답에 로컬 절대 경로를 남기지 않도록 BASE_DIR 기준 상대 경로로 변환."""
    if not path:
        return ""
    try:
        return str(Path(path).resolve().relative_to(config.BASE_DIR))
    except (ValueError, OSError):
        return Path(str(path)).name


def _safe(d: Any, key: str, default: str = "") -> str:
    if not isinstance(d, dict):
        return default
    value = d.get(key, default)
    if value is None or value == "-":
        return default
    return str(value)


def _operations(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """crawler가 소유한 공통 명세(api_spec)의 연산 목록.

    출처(포털 swagger, 포털 화면, 기관 포털 메타, 기관 페이지 표, 파일 컬럼 표,
    표준데이터 오픈API 탭)와 관계없이 같은 모양이다. 원본 swagger는 근거로만 남아
    있고 여기서는 읽지 않는다. 명세가 없는 문서는 api_spec이 null이라 연산이 없다.
    """
    spec = doc.get("api_spec")
    operations = spec.get("operations") if isinstance(spec, dict) else None
    return [op for op in operations or [] if isinstance(op, dict)]


def _endpoint_id(op: dict[str, Any]) -> str:
    """연산 식별자. 경로가 없는 연산(파일 내려받기)은 호출 주소로 구분한다."""
    locator = _safe(op, "path") or _safe(op, "url")
    return f"{_safe(op, 'method').upper()} {locator}".strip()


def _document_context(canonical_id: str, doc: dict[str, Any]) -> dict[str, Any]:
    """다른 문서에서 값의 출처를 고를 때 쓰는 이 문서의 기관·호스트."""
    from urllib.parse import urlsplit

    info = doc.get("info") or {}
    host = next(((urlsplit(_safe(op, "url")).hostname or "").lower() for op in _operations(doc) if _safe(op, "url")), "")
    return {
        "service_id": canonical_id,
        "document": clean_text(_safe(info, "목록명")),
        "agency": clean_text(_safe(info, "제공기관")),
        "host": host,
    }


def _parse_endpoints(
    doc: dict[str, Any], providers: ProviderLookup | None = None, context: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    endpoints: list[dict[str, Any]] = []
    seen: set[str] = set()
    operations = _operations(doc)
    for op in operations:
        endpoint_id = _endpoint_id(op)
        if not (_safe(op, "path") or _safe(op, "url")) or endpoint_id in seen:
            continue
        seen.add(endpoint_id)
        endpoints.append(
            {
                "endpoint_id": endpoint_id,
                "method": _safe(op, "method").upper(),
                "path": _safe(op, "path"),
                "url": _safe(op, "url"),
                "summary": clean_text(_safe(op, "summary")),
                "operation_id": _safe(op, "operation_id"),
                "tool_spec": None,
                **_call_policy(op),
                # 부를 수 있는 방식·기간 나눠 부르기·지역 인자·선행 연산(같은 문서·다른 문서, semantics.py가 판단).
                "semantics": operation_semantics(op, operations, providers, context),
            }
        )
    return endpoints


def _call_policy(op: dict[str, Any]) -> dict[str, Any]:
    """Crawler-owned platform declarations, limited to the public detail contract."""
    policy = op.get('call_policy')
    if not isinstance(policy, dict):
        return {}
    narrow = {}
    for name in ('keyless_preview_rows', 'page_size_max'):
        if type(policy.get(name)) is int and policy[name] > 0:
            narrow[name] = policy[name]
    for name in ('request_defaults', 'result_codes'):
        values = policy.get(name)
        if isinstance(values, dict):
            narrow[name] = {key: val for key, val in values.items() if isinstance(key, str) and isinstance(val, str)}
    return {'call_policy': narrow} if narrow else {}


def _parse_fields(
    doc: dict[str, Any], role: str, providers: ProviderLookup | None = None, context: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """요청인자(request) 또는 출력값(response)을 연산별로 편다."""
    key = "request_params" if role == "request" else "response_fields"
    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    operations = _operations(doc)
    for op in operations:
        endpoint_id = _endpoint_id(op)
        # 요청인자의 의미는 연산 단위로 판단한다(같은 문서의 목록 연산이 값을 내면 기관 자체 코드다).
        judged = (
            {id(p): s for p, s, _, _ in operation_param_semantics(op, operations, providers, context)}
            if role == "request" else {}
        )
        for row in op.get(key) or []:
            if not isinstance(row, dict):
                continue
            name = _safe(row, "name")
            path = _safe(row, "path") or name
            field_id = f"{endpoint_id}:{path}"
            if not name or field_id in seen:
                continue
            seen.add(field_id)
            item = {
                "field_id": field_id,
                "endpoint_id": endpoint_id,
                "name": name,
                "path": path,
                "role": role,
                "type": _safe(row, "type"),
                "required": row.get("required") is True,
                "description": clean_text(_safe(row, "description")),
            }
            if role == "request":
                item["default"] = _safe(row, "default")
                item["example"] = _safe(row, "example")
                semantic = judged.get(id(row))
            else:
                semantic = field_semantic(row, op.get("response_fields") or [], doc, op)
            if semantic:
                item["semantic"] = semantic
            fields.append(item)
    return fields


def _license(info: dict[str, Any]) -> dict[str, Any]:
    """크롤러가 넣은 license 판단을 그대로 통과시킨다.

    형식의 소유자는 크롤러다(`domain/license.py`). 여기서 다시 해석하지 않는다.
    없으면 모르는 것으로 두고, 모르는 것은 재배포하지 않는다.
    """
    stored = info.get("license")
    if isinstance(stored, dict):
        return stored
    return {"known": False, "redistributable": False, "raw": ""}


def _file_info(info: dict[str, Any]) -> dict[str, Any]:
    """포털 화면이 밝힌 파일의 확장자와 전체 행 수(수집 당시). 파일을 받기 전에 형식과 크기를 알게 한다.

    화면의 「확장자」·「전체 행」 칸이 있는 문서(파일데이터·표준데이터)에만 있다.
    """
    out: dict[str, Any] = {}
    extension = clean_text(_safe(info, "확장자"))
    rows = _safe(info, "전체 행").replace(",", "").strip()
    if extension:
        out["extension"] = extension.upper()
    if rows.isdigit():
        out["total_rows"] = int(rows)
    delivery = clean_text(_safe(info, "제공형태"))
    if delivery.startswith("기관자체에서 다운로드"):
        out["delivery"] = "agency"
    elif delivery.startswith("공공데이터포털에서 다운로드"):
        out["delivery"] = "portal"
    if out.get("delivery") == "agency":
        url = _safe(info, "URL").strip()
        try:
            parts = urlsplit(url)
            if parts.scheme in {"http", "https"} and parts.hostname and not parts.username and not parts.password:
                out["agency_url"] = url
        except ValueError:
            pass
    return out


def _agency_source(source: str, info: dict[str, Any]) -> dict[str, Any]:
    """LINK의 명시적 출발 주소만 검사한다. DNS·기관 소유·자동 수신 허가는 판정하지 않는다."""
    if source != 'openapi_link':
        return {}
    url = info.get('URL') if isinstance(info, dict) else None
    if not isinstance(url, str) or not url:
        return {'agency_source_status': 'missing'}
    try:
        decoded = unquote(url)
        if (len(url) > 4096 or re.search(r'%(?![0-9a-fA-F]{2})|%25', url, re.I)
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in decoded)
                or '\\' in decoded or len(re.findall(r'https?://', decoded, re.I)) != 1):
            raise ValueError('multiple or malformed URL')
        parts = urlsplit(url)
        host = (parts.hostname or '').encode('idna').decode('ascii').lower()
        # 기관 안내 페이지는 http로만 열린 곳이 많다. 읽기 쪽이 공용 호스트만 받고 인증값을 보내지 않으므로 기본 포트의 http도 받는다.
        if (parts.scheme not in ('http', 'https') or parts.username is not None or parts.password is not None
                or parts.port not in (None, 80 if parts.scheme == 'http' else 443) or not host or '.' not in host
                or host.endswith('.') or host == 'localhost'
                or host.endswith(('.localhost', '.local', '.internal', '.test', '.invalid', '.example', '.home.arpa'))
                or re.fullmatch(r'(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+)){0,3}', host)
                or not re.search(r'[a-z]', host.rsplit('.', 1)[-1])
                or host == 'data.go.kr' or host.endswith('.data.go.kr')
                or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                           for label in host.split('.'))):
            raise ValueError('invalid origin')
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise ValueError('IP literal')
        # 세션 경로·인증 쿼리와 리다이렉트용 주소 값도 출발점으로 삼지 않는다.
        if re.search(r';(?:jsessionid|sessionid)=|/(?:login|signin|oauth|authorize)(?:[/.;]|$)', decoded, re.I):
            raise ValueError('authentication path')
        secrets = {'servicekey', 'key', 'token', 'apikey', 'oc', 'jsessionid', 'sessionid',
                   'accesstoken', 'authtoken', 'refreshtoken', 'authorization', 'password', 'secret',
                   'clientsecret', 'authkey', 'credential', 'session', 'sid', 'csrf', 'csrftoken',
                   'signature', 'sig', 'xamzsignature', 'xamzcredential', 'xamzsecuritytoken',
                   'xgoogsignature', 'xgoogcredential', 'samlresponse', 'ticket'}
        for name, value in parse_qsl(parts.query, keep_blank_values=True):
            name = re.sub(r'[^a-z0-9]', '', unquote(name).lower())
            value = unquote(value).strip()
            if (name in secrets or name in {'url', 'redirect', 'redirecturl', 'redirecturi', 'returnurl', 'targeturl', 'callbackurl', 'proxyurl'}
                    or re.search(r'(?:[a-z][a-z0-9+.-]*:|^/|^\.\./)', value, re.I)):
                raise ValueError('credential or URL query')
    except (ValueError, UnicodeError):
        return {'agency_source_status': 'rejected'}
    return {'agency_source': {'url': urldefrag(url)[0], 'origin': 'portal_info_url',
                              'purpose': 'external_document', 'validation': 'agency-source-v1'}}


def catalog_fields(canonical_id: str, doc: dict[str, Any]) -> dict[str, Any]:
    """목록(/catalog)과 상세가 함께 쓰는 문서 머리 정보. 명세·의미를 풀지 않아 문서 10만 건을 훑어도 빠르다."""
    info = doc.get("info") or {}
    return {
        "service_id": canonical_id,
        "name": clean_text(_safe(info, "목록명")),
        "provider_agency_name": clean_text(_safe(info, "제공기관")),
        "category": clean_text(_safe(info, "분류체계")),
        "keywords": [k.strip() for k in _safe(info, "키워드").split(",") if k.strip()],
        # 크롤러가 판단해 둔 이용허락범위. 소비자는 redistributable 만 보면 된다.
        "license": _license(info),
    }


def _build_flat_detail(
    canonical_id: str, doc: dict[str, Any], source_path: Path, providers: ProviderLookup | None = None
) -> dict[str, Any]:
    info = doc.get("info") or {}
    head = catalog_fields(canonical_id, doc)
    context = _document_context(canonical_id, doc)
    endpoints = _parse_endpoints(doc, providers, context)
    request_fields = _parse_fields(doc, "request", providers, context)
    response_fields = _parse_fields(doc, "response")
    source, api_id = split_service_id(canonical_id)

    return {
        "service_id": head["service_id"],
        "freshness": document_freshness(canonical_id, doc),
        "api_type": source,
        "data_type": "openapi",
        "name": head["name"],
        "description": clean_text(_safe(info, "설명")),
        "provider_agency_name": head["provider_agency_name"],
        "category": head["category"],
        "keywords": head["keywords"],
        "updated_at": clean_text(_safe(info, "수정일")),
        # 화면의 갱신 정보(수집 당시). 「실시간」이라고 적은 문서도 수집 시점의 파일일 수 있다.
        "registered_at": clean_text(_safe(info, "등록일")),
        "update_cycle": clean_text(_safe(info, "업데이트 주기")),
        "next_registration_date": clean_text(_safe(info, "차기 등록 예정일")),
        "info_url": clean_text(_safe(info, "목록 URL")),
        "file_info": _file_info(info),
        **_agency_source(source, info),
        "license": head["license"],
        "endpoints": endpoints,
        "request_fields": request_fields,
        "response_fields": response_fields,
        "file_profiles": file_profiles(doc, source),
        "coverage": document_coverage(doc, source),
        "source": {
            "source_portal": "data.go.kr",
            "source_object_id": api_id,
            "raw_path": _relative_to_base(source_path),
            "refined_path": "",
            "url": _safe(doc, "crawled_url"),
        },
        "counts": {
            "endpoints": len(endpoints),
            "request_fields": len(request_fields),
            "response_fields": len(response_fields),
        },
        "detail_source": "apidata_flat",
    }


class ServiceDetailProvider:
    def __init__(self) -> None:
        self._repo: DataRepository | None = None
        self._builder: DocumentBuilder | None = None
        self._catalog_checked = False
        self._flat_files: dict[str, Path] | None = None
        # 요청은 저장본만 읽는다. 전체 서명 확인·갱신은 빌드와 기동 warm에서 한다.
        self._field_providers = FieldProviders()

    def prepare(self) -> None:
        self._field_providers.prepare()

    def _catalog_builder(self) -> DocumentBuilder | None:
        """catalog 산출물이 존재할 때만 DocumentBuilder를 준비한다."""
        if not self._catalog_checked:
            self._catalog_checked = True
            repo = DataRepository()
            if repo.services:
                self._repo = repo
                self._builder = DocumentBuilder(repo)
        return self._builder

    def reload(self) -> None:
        self._repo = None
        self._builder = None
        self._catalog_checked = False
        self._flat_files = None
        self._field_providers.reload()

    def _flat_file_index(self) -> dict[str, Path]:
        if self._flat_files is None:
            self._flat_files = build_flat_file_index()
        return self._flat_files

    def _find_flat_file(self, canonical_id: str) -> Path | None:
        """정식 service_id의 문서 파일. 다른 유형 폴더의 같은 번호는 돌려주지 않는다."""
        source, api_id = split_service_id(canonical_id)
        files = self._flat_file_index()
        current = files.get(api_id)
        if current is not None and current.is_file():
            return current if source_of(current) == source else None
        if current is not None:
            files.pop(api_id, None)

        # The crawler may add a document while Search is running.  Refresh only
        # the requested ID on a cache miss so new data is visible without a
        # process restart, while keeping normal detail lookups inexpensive.
        directory = source_dirs().get(source)
        if directory is None:
            return None
        matches: list[Path] = []
        for pattern in (f"{api_id}.json", f"{api_id}_*.json"):
            matches.extend(directory.glob(f"**/{pattern}"))
        if not matches:
            return None
        latest = sorted(matches)[-1]
        files[api_id] = latest
        return latest

    def source_for(self, api_id: str) -> str | None:
        """순수 api_id를 가진 문서의 source. service_id 정규화에 쓴다."""
        path = self._flat_file_index().get(api_id)
        return source_of(path) if path is not None and path.is_file() else None

    def has_detail(self, canonical_id: str) -> bool:
        """Whether ``canonical_id`` can immediately be served by ``get_detail``."""
        builder = self._catalog_builder()
        if builder is not None and self._repo is not None:
            if self._repo.service_exists(canonical_id):
                return True
        return self._find_flat_file(canonical_id) is not None

    def data_ready(self) -> bool:
        """상세 조회 가능한 서비스가 하나 이상 준비됐는지 반환한다."""
        if self._catalog_builder() is not None:
            return True
        return bool(self._flat_file_index())

    def file_search_info(self, canonical_id: str) -> dict[str, str]:
        """파일 검색 응답에 형식·기관 제공 여부와 검증된 기관 주소를 낸다. 원문·색인은 바꾸지 않는다."""
        if split_service_id(canonical_id)[0] != "fileData_csv":
            return {}
        path = self._find_flat_file(canonical_id)
        if path is None:
            return {}
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        info = doc.get("info") if isinstance(doc, dict) else None
        if not isinstance(info, dict):
            return {}
        value = _file_info(info)
        return {**({"extension": value["extension"]} if value.get("extension") else {}),
                **({"delivery": "agency", **({"agency_url": value["agency_url"]} if value.get("agency_url") else {})}
                   if value.get("delivery") == "agency" else {})}

    def search_description(self, canonical_id: str) -> str:
        """색인의 옛 설명 대신 현재 상세와 같은 설명만 가볍게 읽는다."""
        if self._catalog_builder() is not None and self._repo is not None:
            service = self._repo.services_by_id.get(canonical_id)
            if service is not None:
                document = self._repo.documents_by_service.get(canonical_id, {})
                return clean_text(service.get("description") or document.get("body"))
        path = self._find_flat_file(canonical_id)
        if path is None:
            return ""
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        return clean_text(_safe(doc.get("info"), "설명")) if isinstance(doc, dict) else ""

    def get_detail(self, canonical_id: str) -> dict[str, Any] | None:
        """정규화된 service_id의 상세 문서를 반환한다. 미존재 시 None.

        catalog와 apidata가 모두 준비되지 않았으면 DetailUnavailableError.
        """
        builder = self._catalog_builder()
        if builder is not None:
            payload = builder.build(canonical_id)
            if payload is not None:
                payload.setdefault("detail_source", "catalog")
                payload["file_profiles"] = []
                source_name = split_service_id(canonical_id)[0]
                flat_file = self._find_flat_file(canonical_id)
                doc = {}
                if flat_file is not None:
                    try:
                        stored = json.loads(flat_file.read_text(encoding="utf-8"))
                        doc = stored if isinstance(stored, dict) else {}
                    except (OSError, json.JSONDecodeError):
                        pass
                payload["coverage"] = document_coverage(doc, source_name)
                if any(isinstance(op.get('call_policy'), dict) for op in _operations(doc)):
                    # Imported catalogs may predate offline LINK enrichment. The
                    # crawler's bound api_spec is authoritative for these calls.
                    context = _document_context(canonical_id, doc)
                    payload['endpoints'] = _parse_endpoints(doc, self._field_providers.lookup, context)
                    payload['request_fields'] = _parse_fields(doc, 'request', self._field_providers.lookup, context)
                    payload['response_fields'] = _parse_fields(doc, 'response')
                    payload['license'] = _license(doc.get('info') or {})
                    payload['counts'] = {name: len(payload[name]) for name in ('endpoints', 'request_fields', 'response_fields')}
                payload.pop('agency_source', None)
                if doc and (source_name in config.FILE_DATA_SOURCES or source_name == 'openapi_link'):
                    info = doc.get('info') or {}
                    payload.update(_agency_source(source_name, info))
                    if source_name in config.FILE_DATA_SOURCES:
                        payload["file_profiles"] = file_profiles(doc, source_name)
                        payload["file_info"] = _file_info(info)
                source = payload.get("source")
                if isinstance(source, dict):
                    for key in ("raw_path", "refined_path"):
                        if source.get(key):
                            source[key] = _relative_to_base(source[key])
                return payload

        flat_file = self._find_flat_file(canonical_id)
        if flat_file is None:
            if builder is None and not source_dirs():
                raise DetailUnavailableError(
                    "no detail data source: catalog assets and apidata directory are both missing"
                )
            return None
        try:
            doc = json.loads(flat_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return _build_flat_detail(canonical_id, doc, flat_file, self._field_providers.lookup)
