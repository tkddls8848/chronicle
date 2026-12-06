"""명세가 허용한 연산·인자·키만 받아 GET 주소를 만든다."""

from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit

import httpx

from .models import MissingServiceKeyError, PublicApiError
from .platform_policy import prepare_policy
from .selection import _field
from .spec import OperationInfo, gateway_common_params, is_key_param, is_agency_key_param, is_service_key_url, non_tabular_extension
from .value_formats import calendar_problem, _NUMBER, _SEPARATED_DATE, _date_key, _period_shape


# 필수 인자인데 설명이 비우면 전체라고 밝힌 것(「공백시 전체」). 빈 값으로 보낸다.
_BLANK_MEANS_ALL = re.compile(r"(?:공백|빈\s*값|미\s*입력|생략)\s*(?:시|일\s*때|하면|이면)?\s*전체")
# 한 건을 고르는 상세 연산. 필수 식별자가 비면 목록 연산에서 먼저 그 값을 얻어야 한다.
_SINGLE_ITEM = re.compile(r"상세|단건|detail|dtl", re.IGNORECASE)


def _find_operation(operations: list, operation_id: str):
    """정확한 연산, 없으면 밑줄·하이픈·대소문자만 다른 연산 하나(get-tmr-forecast → get_tmr-forecast)."""
    exact = next((row for row in operations if row.operation_id == operation_id), None)
    if exact is not None:
        return exact
    loose = [row for row in operations if re.sub(r"[-_\s]", "", row.operation_id).lower()
             == re.sub(r"[-_\s]", "", str(operation_id)).lower()]
    return loose[0] if len(loose) == 1 else None


def _unfiltered_params(
    values: dict[str, str], rows: list[dict], operation: OperationInfo, skip: set[str] | frozenset[str] = frozenset()
) -> dict:
    """보낸 거르기 인자와 이름이 같은 출력 열의 표기 차이. 조건 동등성이나 원인은 판정하지 않는다.

    KOSHA 15121001은 business=제조업에도 건설업 행을 준다. 명세에 있는 인자만 보고, 숫자 코드(출력이 이름일 수
    있다)·날짜·기간·쪽·키·형식 인자는 보지 않는다. 값이 서로를 포함하면(검색어) 같은 값으로 본다.
    """
    if not rows:
        return {}
    kinds = {row["name"]: (row.get("semantic") or {}).get("kind") for row in operation.params}
    ignore = {operation.paging.page, operation.paging.size, operation.key_param, *skip}
    found: dict = {}
    for name, sent in values.items():
        wanted = sent.strip().casefold()
        if (not wanted or name in ignore or name not in kinds or kinds[name] in ("period", "paging", "key", "format")
                or _NUMBER.match(wanted) or _date_key(wanted) or _SEPARATED_DATE.match(wanted)):
            continue
        cells = [str(_field(row, name)).strip() for row in rows if str(_field(row, name, "") or "").strip()]
        if len(set(cells)) <= 1:
            # 한 종류 표기는 기관의 코드 변환일 수 있다. 섞여 온 값만 경고한다.
            continue
        others = [cell for cell in cells if wanted not in cell.casefold() and cell.casefold() not in wanted]
        if others:
            found[name] = {"sent": sent, "other_rows": len(others), "other_values": list(dict.fromkeys(others))[:5]}
    out: dict = {}
    if found:
        out.update(params=found, note="보낸 인자와 이름이 같은 열에 다른 값이 든 행이 왔습니다. 보낸 값과 관측값을 확인하세요."
                   " 인자와 출력 값의 역할·선택자·표기 변환이 같다는 근거가 없어 원인은 확인하지 못했습니다.")
    return out


def _value_sources(operation: OperationInfo, missing: list[str]) -> str:
    """빈 필수 인자의 값을 얻는 곳(Search가 밝힌 선행 연산·다른 문서). 한 건을 고르는 상세 연산이면 그렇다고 알린다."""
    lines = []
    if _SINGLE_ITEM.search(f"{operation.operation_id} {operation.summary}"):
        lines.append("이 연산은 한 건을 고르는 상세 조회라 그 값이 꼭 필요합니다. 목록 조회 응답에서 먼저 얻으세요.")
    for chain in operation.semantics.get("requires_from") or []:
        if chain["param"] in missing:
            lines.append(f"{chain['param']} 값은 먼저 {chain['operation_id']}를 불러 응답의 {chain['field']}에서 얻습니다.")
    for chain in [row for row in operation.semantics.get("requires_from_documents") or [] if row["param"] in missing][:3]:
        if chain.get("needs_verification") is True:
            lines.append(f"{chain['param']} 값의 확인 후보는 다른 문서 {chain['service_id']}의 {chain['operation_id']} 응답"
                         f" {chain['field']}입니다. 같은 식별자 체계인지 확인이 필요하며 출처는 미확정입니다.")
            continue
        lines.append(f"{chain['param']} 값은 다른 문서 {chain['service_id']}의 {chain['operation_id']} 응답"
                     f" {chain['field']}에서 얻을 수 있습니다.")
    return "".join(f" {line}" for line in lines)


# 기간 형식의 자리 글자. 나머지(-./: 공백)는 그대로 맞춘다.
_FORMAT_DIGITS = frozenset("YMDHIhms9")


def _format_mismatches(values: dict[str, str], operation: OperationInfo) -> list[dict]:
    """보낸 기간 값이 명세 형식(Search 의미의 format, 의미가 없으면 예 값의 모양)과 다른 인자.

    getMidFcst tmFc는 YYYYMMDDHHMM(예 201310170600)인데 20261016을 보내면 기관이 오류·0건을 준다. 그 원인은 요청이다.
    형식을 밝힌 근거가 없는 인자는 보지 않는다.
    """
    found = []
    for row in operation.params:
        sent, semantic = values.get(row["name"], ""), row.get("semantic") or {}
        if not sent or (semantic and semantic.get("kind") != "period"):
            continue
        form = semantic.get("format") or ("" if semantic else (_period_shape(row) or ("", "", ""))[1])
        if not form or not set(form) <= _FORMAT_DIGITS | set("-./: "):
            continue
        pattern = "".join(r"\d" if ch in _FORMAT_DIGITS else re.escape(ch) for ch in form)
        if not re.fullmatch(pattern, sent):
            item = {"param": row["name"], "sent": sent, "expected": form}
            if row.get("example"):
                item["example"] = row["example"]
            found.append(item)
    return found


class _RequestBuilder:
    async def _prepare(
        self, service_id: str, operation_id: str, params: dict[str, str], *, send_without: list[str] | None = None
    ) -> tuple[OperationInfo, dict[str, str]]:
        operations, diagnosis = await self.operation_listing(service_id)
        if not operations and diagnosis and diagnosis.get("seoul_openapi"):
            exc = PublicApiError(diagnosis["message"], cause=diagnosis["cause"])
            exc.seoul_openapi, exc.seoul_next = True, diagnosis["next"]
            if exc.cause == "agency_key":
                from .seoul import HOST
                exc.key_host, exc.key_param = HOST, "KEY"
            raise exc
        operation = _find_operation(operations, operation_id)
        if operation is None:
            available = ", ".join(row.operation_id for row in operations) or "없음"
            raise PublicApiError(
                f"'{operation_id}'은 {service_id} 문서의 호출 가능한 GET 연산이 아닙니다. 사용 가능: {available}",
                cause="invalid_operation",
            )
        omissions = self._validate_send_without(operation, params, send_without)
        if self._seoul.handles(operation):
            return self._seoul.prepare(operation, params)
        preview = bool(operation.agency_key_param and not self._agency_value(operation)
                       and operation.call_policy.keyless_preview_rows)
        if operation.agency_key_param and not preview and not self._agency_value(operation):
            host = urlsplit(operation.url).hostname or ""
            refused = PublicApiError(
                f"이 연산은 {host} 기관이 발급한 키(인자 {operation.agency_key_param})가 필요해 호출하지 않았습니다. "
                "data.go.kr 서비스키는 포털이 운영하는 허용 호스트에만 HTTPS로 보냅니다.", cause="agency_key",
            )
            # 사용자가 저장할 정확한 호스트·인자. 키 값이 아니라 저장 명령을 안내하는 데만 쓴다.
            refused.key_host, refused.key_param = host, operation.agency_key_param
            raise refused
        extension = non_tabular_extension(operation.file_info)
        if extension:
            # 화면이 밝힌 형식으로 이미 행으로 읽지 못함을 안다. 내려받지 않는다.
            raise PublicApiError(
                f"이 파일데이터는 포털 화면에 확장자 {extension}로 적혀 있어 CSV가 아니라 행으로 읽을 수 없습니다. "
                "내려받지 않았습니다.", cause="file_format",
            )
        known = self._experience.read(service_id, operation.operation_id) if self._experience is not None else None
        missing_allowed = set(known.get("successful_omissions", [])) if known else set()
        if self._probe_mode == "authorization":
            missing_allowed.update(row["name"] for row in operation.params)
        missing_allowed.update(omissions)
        values = self._validated_params(operation, params, missing_allowed=missing_allowed)
        for name in omissions:
            values.pop(name, None)
        if operation.key_param and not self._service_key:
            message = "서비스키가 설정되지 않아 이 연산을 호출할 수 없습니다."
            raise MissingServiceKeyError(f"{message} {self._missing_key_hint}".strip())
        operation, values = prepare_policy(operation, values, preview=preview)
        for name in omissions:
            values.pop(name, None)
        return operation, values

    @staticmethod
    def _validate_send_without(operation: OperationInfo, params: dict[str, str], names: list[str] | None) -> set[str]:
        if names is None:
            return set()
        if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
            raise PublicApiError("send_without은 비워 보낼 필수 인자 이름의 문자열 목록이어야 합니다.")
        declared = {row["name"]: row for row in operation.params}
        values = {str(name).strip(): str(value).strip() for name, value in (params or {}).items() if value is not None}
        invalid = [name for name in names if name not in declared or not declared[name].get("required")
                   or values.get(name) or is_key_param(name) or is_agency_key_param(name)
                   or name in (operation.key_param, operation.agency_key_param)
                   or (declared[name].get("semantic") or {}).get("kind") == "key"]
        if invalid:
            raise PublicApiError("send_without에는 명세상 필수이고 이번 params에서 빈 인자만 지정하세요"
                                 f"(서비스키·기관키 제외): {', '.join(invalid)}.")
        return set(names)

    def _agency_value(self, operation: OperationInfo) -> str | None:
        if not operation.agency_key_param or self._agency_key_resolver is None:
            return None
        parts = urlsplit(operation.url)
        legacy_http = (parts.scheme == 'http' and parts.hostname in {'law.go.kr', 'www.law.go.kr'}
                       and parts.port in (None, 80))
        if (parts.username is not None or parts.password is not None
                or parts.port not in ((None, 80) if legacy_http else (None, 443))):
            raise PublicApiError('기관키 주소에는 사용자정보나 별도 포트를 허용하지 않습니다.', cause='agency_key')
        if parts.scheme != 'https' and not legacy_http:
            raise PublicApiError('기관키는 HTTPS 주소에만 보냅니다.', cause='agency_key')
        value = self._agency_key_resolver(parts.hostname or '', operation.agency_key_param)
        if value:
            self._masks = tuple(dict.fromkeys(self._masks + self._mask_variants(value)))
        return value

    def _validated_params(self, operation: OperationInfo, params: dict[str, str] | None, *, missing_allowed=frozenset()) -> dict[str, str]:
        allowed = {row["name"]: row for row in operation.params}
        # 게이트웨이 연산은 쪽수·형식 인자를 공통으로 받는데, 문서 표가 빠뜨린 경우가 많다.
        # 다른 이름으로 쪽을 넘기는 연산(pageIndex·pageUnit)에는 pageNo·numOfRows를 받지 않는다.
        for name in gateway_common_params(operation.url, allowed):
            allowed[name] = {"name": name, "required": False}
        # 앞뒤 공백은 뗀다('마포구 '는 완전일치 API에서 0건이 된다). 수 값은 글자로 바꿔 보낸다.
        params = {str(name).strip(): str(value).strip() for name, value in (params or {}).items() if value is not None}
        unknown = [name for name in params if name not in allowed]
        if operation.spec_incomplete:
            from ..experience import safe_name
            for name in unknown[:]:
                if safe_name(name):
                    allowed[name] = {"name": name, "required": False}
                    unknown.remove(name)
        values = {name: value for name, value in params.items() if name in allowed}
        # 설명이 「공백시 전체」라고 밝힌 필수 인자는 비워도 빈 값으로 보낸다(15058311 siDo는 비우면 전국).
        blank_ok = {name for name, row in allowed.items()
                    if row["required"] and _BLANK_MEANS_ALL.search(str(row.get("description") or ""))}
        for name in blank_ok:
            values.setdefault(name, "")
        missing = sorted(name for name, row in allowed.items()
                         if row["required"] and not values.get(name) and name not in blank_ok and name not in missing_allowed)
        # 고칠 것을 한 번에 알린다. 하나씩 알리면 모델이 같은 호출을 여러 번 거절당한다.
        problems = []
        if unknown:
            names = ", ".join(sorted(allowed)) or "없음"
            problems.append(f"'{', '.join(unknown)}'은 이 연산의 명세에 없는 인자입니다. 명세의 인자: {names}")
        if missing:
            problems.append(f"필수 인자가 비어 호출하지 않았습니다: {', '.join(missing)}." + _value_sources(operation, missing)
                            + " 명세가 필수로 적었지만 이번 요청의 다른 인자(예: 기간 범위)가 대신한다고 판단되면"
                            " send_without에 그 이름을 넣어 한 번 보내 볼 수 있습니다.")
        # 기간 인자의 날짜가 달력에 없으면(2026-02-29) 기관이 DB 오류·0건을 준다. 보내기 전에 알린다.
        invalid = [f"{name}: {problem}" for name, value in values.items()
                   if ((allowed[name].get("semantic") or {}).get("kind") == "period" or _period_shape(allowed[name]))
                   and (problem := calendar_problem(value, compact=True))]
        if invalid:
            problems.append("달력에 없는 기간 값이라 호출하지 않았습니다: " + "; ".join(invalid))
        if problems:
            raise PublicApiError(" / ".join(problems))
        return values

    def _build_url(self, operation: OperationInfo, values: dict[str, str]) -> str:
        if self._seoul.handles(operation):
            return self._seoul.safe_url(operation, values)
        parts = urlsplit(operation.url)
        query = httpx.QueryParams(parts.query)
        for name, value in values.items():
            query = query.set(name, value)
        text = str(query)
        key = self._service_key
        agency = self._agency_value(operation)
        if agency:
            if parts.scheme == 'http':
                parts = parts._replace(scheme='https', netloc=parts.hostname or '')
            query = query.set(operation.agency_key_param, agency)
            text = str(query)
        # 명세의 키 분류와 별개로 실제 전송 주소의 호스트·TLS·포트·사용자정보를 검사한다.
        if operation.key_param and key:
            if not is_service_key_url(operation.url):
                raise PublicApiError('서비스키는 포털 허용 호스트의 사용자정보 없는 HTTPS 기본 포트에만 보냅니다.')
            query = query.remove(operation.key_param)
            text = str(query)
            if "%" in key:
                # 포털이 인코딩해 배포한 키다. 다시 인코딩하면 서버가 다른 키로 읽는다.
                pair = f"{operation.key_param}={key}"
                text = f"{text}&{pair}" if text else pair
            else:
                text = str(query.set(operation.key_param, key))
        return urlunsplit((parts.scheme, parts.netloc, parts.path, text, ""))
