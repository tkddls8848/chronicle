"""요청인자·출력값·연산의 의미를 api_spec에서 판단한다(순수 함수).

모델이 여러 단계 조회(지역 코드 얻기 → 기간별 조회 → 행 거르기)를 짐작 없이 잇게 하려고
인자마다 무엇을 받는지를 붙인다. 판단의 공개 진입점은 여기 한 곳이다. 상세 응답(`/services/{id}`)과
색인 메타데이터가 이 모듈을 부르고, 소비자는 결과만 읽는다.

내부 규칙은 같은 catalog 안의 semantics_values(이름·키·쪽), semantics_periods(기간),
semantics_params(요청인자·지역), semantics_fields(출력값), semantics_providers(값 출처)에 둔다.
기존 이름은 여기서 그대로 제공하고, 문서 안의 판단을 조합하는 연산 요약은 여기에 남긴다.

근거가 있을 때만 붙인다. 근거는 세 가지이고 앞의 것이 우선한다.

1. ``example``: crawler가 포털 표의 샘플 값을 옮긴 것(``11110``은 5자리 코드, ``201512``는 연월).
2. ``name``: 확인된 인자 이름 사전(``LAWD_CD``, ``DEAL_YMD``, ``pageNo`` 등).
3. ``description``: 설명 문장의 표현(``법정동코드 10자리 중 앞 5자리``, ``YYYYMMDD``).

어느 것도 맞지 않으면 아무것도 붙이지 않는다. 틀린 표시는 빈 표시보다 해롭다.

dataportal_search MCP의 ``publicapi/spec.py``도 키 인자 이름과 게이트웨이 호스트를 판단한다.
서비스 경계를 넘어 import하지 않으므로 같은 목록을 여기에도 둔다(의도한 복제).
"""
from __future__ import annotations

from functools import lru_cache
import re
from typing import Any
from urllib.parse import urlsplit
from .semantics_fields import numbered_code_axes

from .semantics_fields import (
    _CLOCK_EXAMPLE,
    _COLUMN_META,
    _CONTACT_TOKENS,
    _COORDINATE_TOKENS,
    _COUNT_UNITS,
    _CURRENCY_UNITS,
    _DATE_UNITS,
    _DESC_CLOCK_FORMAT,
    _DESC_CLOCK_WORDS,
    _DESC_CONTACT,
    _DESC_COUNT_WORD,
    _DESC_DIRECTION,
    _DESC_DURATION,
    _DESC_EVENT_DATE,
    _DESC_FEE_DURATION,
    _DESC_HOURS,
    _DESC_LAT,
    _DESC_NAME_LABEL,
    _DESC_PERSON_COUNT,
    _DESC_PROJECTED,
    _DESC_RECURRING_DAY,
    _DESC_TIME_POINT,
    _DESC_TOTAL_COUNT,
    _DESC_UNIT_PRICE,
    _DESC_UNIT_SIZE,
    _DESC_WEEKDAY,
    _DIRECTION_TOKENS,
    _DURATION_UNITS,
    _FIELD_CATEGORY_DESC,
    _FIELD_CATEGORY_SUFFIX,
    _FIELD_CODE_DESC,
    _FIELD_CODE_NAME_DESC,
    _FIELD_CODE_REFERENCE,
    _FIELD_COUNT_DESC,
    _FIELD_DATE_DESC,
    _FIELD_DATE_SUFFIXES,
    _FIELD_DOMAIN,
    _FIELD_FEE_DESC,
    _FIELD_IDENTIFIER_SUFFIX,
    _FIELD_IDENTIFIER_TOKENS,
    _FIELD_MEASURED_DESC,
    _FIELD_NOT_IDENTIFIER_DESC,
    _FIELD_NUMERIC_DESC,
    _FIELD_NUMERIC_NAME,
    _FIELD_POINT_MEASURE,
    _FIELD_POLLUTANT,
    _FIELD_SERIAL_DESC,
    _LAT_NAMES,
    _MONTH_NAMES,
    _MONTH_PIVOT_DESC,
    _NON_ADDITIVE_DESC,
    _NON_ADDITIVE_NAME,
    _NON_ADDITIVE_UNITS,
    _NUMBER_EXAMPLE,
    _NUMERIC_NAME,
    _NUMERIC_TYPES,
    _PARENTHESIZED,
    _PARENTHESIZED_LIST,
    _SEPARATED_DATE,
    _UNIT_BASES,
    _UNIT_BRACKETED,
    _UNIT_DENOMINATOR_ONLY,
    _UNIT_LABELED,
    _UNIT_PART,
    _coordinate,
    _date_suffix,
    _identifier_name,
    _is_unit,
    _numeric,
    _unit_column,
    _unit_key,
    field_semantic,
    field_unit,
)
from .semantics_params import (
    _CODE_OR_NAME,
    _DESC_ADMIN_CODE,
    _DESC_BJD10,
    _DESC_DIGITS,
    _DESC_GRID,
    _DESC_LATLON,
    _DESC_LISTED_CODE,
    _DESC_NOT_POINT,
    _DESC_ORG_CODE,
    _DESC_REGION_CODE,
    _DESC_REGION_NAME,
    _DESC_SIGUNGU5,
    _DESC_SYSTEM_WORDS,
    _DIGIT_SYSTEMS,
    _FORMAT_NAMES,
    _FORMAT_STRONG,
    _FORMAT_VALUES,
    _GRID_NAMES,
    _INSTITUTION_NAMES,
    _LATLON_NAMES,
    _LOT_NAMES,
    _REGION_CODE_NAMES,
    _REGION_NAME_NAMES,
    _SIDO_SHORT_NAMES,
    _listed_digits,
    _region_code_system,
    _sido_pair,
    param_semantic,
)
from .semantics_periods import (
    _BIRTH,
    _CODE_SUFFIX,
    _COND_FIELD,
    _COND_OPERATOR,
    _DATE_TAIL,
    _DESC_CLOCK,
    _DESC_DATE_HINT,
    _DESC_DAY_WORDS,
    _DESC_END,
    _DESC_FORMAT,
    _DESC_HHMM,
    _DESC_ISSUED,
    _DESC_MONTH_ONLY,
    _DESC_RELATIVE,
    _DESC_RELATIVE_DAY,
    _DESC_SIDE_WORDS,
    _DESC_START,
    _DESC_TIME_OF_DAY,
    _DESC_YEAR_WORD,
    _DIFF_END,
    _DIFF_START,
    _EXPLICIT_FORMAT,
    _ISSUE_NAMES,
    _ISSUE_SCHEDULES,
    _MONTH_ONLY_EXAMPLE,
    _NAME_DATE_HINT,
    _PERIOD_NAMES,
    _SIDE_INSIDE,
    _SIDE_TOKEN,
    _SIDE_WORDS,
    _STANDARD_PATH,
    _clock_schedule,
    _description_side,
    _diff_sides,
    _explicit_format,
    _name_side,
    _period_pairs,
    _period_side,
    _valid_date,
    example_period,
)
from .semantics_providers import (
    CROSS_AGENCY_MAX_DOCUMENTS,
    CROSS_AGENCY_MIN_LENGTH,
    MAX_DOCUMENT_PROVIDERS,
    ProviderLookup,
    _DESC_ENUMERATED,
    _DESC_FIELD_NAME,
    _DESC_REFERENCE,
    _ENVELOPE_FIELDS,
    _FREE_TEXT_DESC,
    _FREE_TEXT_NAME,
    _GENERIC_BIGRAMS,
    _GENERIC_DESC_BIGRAMS,
    _accepts,
    _free_text,
    _meaning_bigrams,
    _operation_id,
    _provider_cycles,
    _reference_field,
    _referenced_provider,
    _requires_same,
    _sibling_provider,
    _supplying_field,
    _topic_bigrams,
    rank_document_providers,
)
from .semantics_values import (
    FILE_DOWNLOAD,
    GATEWAY_HOSTS,
    _AGENCY_KEY_NAMES,
    _DESC_IDENTIFIER,
    _DESC_PAGE_NUMBER,
    _DESC_PAGE_SIZE,
    _DESC_ROW_END,
    _DESC_ROW_START,
    _ENUM_PAIR,
    _GENERIC_IDENTIFIERS,
    _IDENTIFIER_NAME,
    _KEY_NAMES,
    _KEY_SUFFIXES,
    _NAME_PARTS,
    _NORMALIZE,
    _PAGING_NAMES,
    _PAGING_ROLE_NAMES,
    _POSITION_ROLES,
    _common_prefix,
    _described_paging_role,
    _name_tokens,
    _text,
    callable_kind,
    is_key_param,
    normalize,
    paging_role,
    parse_enum,
)


# 예 값으로 체계가 확인된 근거: 이 인자의 예 값, 같은 문서 같은 이름 인자의 예 값, 설명이 나열한 값.
_CONFIRMED = frozenset({"example", "sibling", "listed"})


def _coded_by_provider(semantic: dict[str, Any] | None, example: str) -> bool:
    """예 값 없이 이름·설명만으로 체계를 짐작한 지역 코드인가. 값을 내는 연산이 있으면 그쪽이 옳다."""
    return bool(
        semantic and semantic["kind"] == "region" and semantic["code_system"] not in ("name", "kma_grid", "latlon", "agency")
        and semantic.get("evidence") not in _CONFIRMED and not example
    )


def _agency_region(semantic: dict[str, Any], evidence: str) -> dict[str, Any]:
    """기관 코드로 좁혀도 입력이 밝힌 지역 수준은 남긴다."""
    return {"kind": "region", "code_system": "agency", "evidence": evidence,
            **({"level": semantic["level"]} if semantic.get("level") else {})}


@lru_cache(maxsize=64)
def _confirmed_semantics(rows: tuple[tuple[str, str, str], ...]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    shapes: dict[str, dict[str, Any]] = {}
    conflicts: set[str] = set()
    for name, description, example in rows:
        key = normalize(name)
        if key in conflicts:
            continue
        semantic = param_semantic({"name": name, "description": description, "example": example})
        shape = {k: v for k, v in (semantic or {}).items() if k not in ("evidence", "side")}
        if (not semantic or semantic["kind"] not in ("region", "period")
                or key in shapes and shapes[key] != shape):
            # 역할·형식이 충돌하거나 확인되지 않으면 다른 연산에서 빌리지 않는다.
            conflicts.add(key)
            found.pop(key, None)
            continue
        shapes[key] = shape
        if semantic.get("evidence") in ("example", "listed"):
            found[key] = semantic
    return found


def _document_semantics(siblings: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """같은 문서에서 예 값·나열한 값의 형식이 일치하는 이름만 모은다. 읽기만 한다."""
    rows = tuple(
        (_text(p, "name"), _text(p, "description"), _text(p, "example") or _text(p, "default"))
        for op in siblings for p in op.get("request_params") or []
        if isinstance(p, dict) and (_text(p, "example") or _text(p, "default") or _DESC_LISTED_CODE.search(_text(p, "description")))
    )
    return _confirmed_semantics(rows)


def _judged_params(op: dict[str, Any], siblings: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    """연산의 요청인자마다 문서 안에서 맞춘 의미."""
    confirmed = _document_semantics(siblings)
    standard = bool(_STANDARD_PATH.search(urlsplit(_text(op, "url")).path))
    judged: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    for p in op.get("request_params") or []:
        if not isinstance(p, dict):
            continue
        semantic = param_semantic(p)
        lent = confirmed.get(normalize(_text(p, "name")))
        own_example = _text(p, "example") or _text(p, "default")
        same_role = semantic and lent and semantic["kind"] == lent["kind"]
        if same_role and semantic["kind"] == "region":
            fixed_systems = {"name", "latlon", "kma_grid"}
            if _DESC_ADMIN_CODE.search(_text(p, "description")) or _REGION_CODE_NAMES.get(normalize(_text(p, "name"))) == "agency":
                # 명시한 행정 코드 체계를 다른 연산의 법정동 예 값으로 바꾸지 않는다.
                fixed_systems.add("agency")
            same_role = ((semantic["code_system"] == lent["code_system"]
                          or not {semantic["code_system"], lent["code_system"]} & fixed_systems)
                         and (not semantic.get("level") or semantic.get("level") == lent.get("level")))
        if (same_role and not own_example and semantic.get("evidence") in ("name", "description")
                and not semantic.get("format")):
            # 역할은 현재 연산이 밝혀야 한다. 다른 연산에서는 일치하는 형식만 빌린다.
            semantic = {**lent, "evidence": "sibling"}
        judged.append((p, semantic))
    paired = _diff_sides([_text(p, "name") for p, s in judged if s and s["kind"] == "period"])
    judged = [(p, {**s, "side": paired[_text(p, "name")][0]} if s and _text(p, "name") in paired else s) for p, s in judged]
    sidos = [_text(p, "name") for p, s in judged if s and s["kind"] == "region" and s["code_system"] == "sido"]
    rows = []
    for p, semantic in judged:
        description = _text(p, "description")
        if semantic and semantic["kind"] == "region":
            sido, explicit = _sido_pair(description, sidos)
            if (semantic["code_system"] == "sigungu5" and semantic["evidence"] in ("name", "description") and sido
                    and (explicit or normalize(_text(p, "name")) == "gugun")):
                # 시도 인자를 먼저 정해야 받는 시군구 코드(lDongSignguCd)는 5자리 코드의 뒤 3자리다.
                # 시도 인자와 짝인 구군(guGun, 도로교통공단)도 그렇다. 예 값이 5자리면 여기 오지 않는다.
                semantic = {**semantic, "code_system": "sigungu3", "source_code_system": "sigungu5", "code_slice": "last3"}
            if semantic["code_system"] == "sigungu3" and sido:
                semantic = {**semantic, "paired_param": sido}
        if semantic and semantic.get("role") == "issued":
            schedule = (_ISSUE_SCHEDULES.get(normalize(_operation_id(op)), "") if semantic["granularity"] == "HM" else "")
            schedule = schedule or _clock_schedule(description)
            if schedule:
                semantic = {**semantic, "schedule": schedule}
        if standard and semantic and semantic["kind"] not in ("key", "paging", "format"):
            # 표준데이터 인자는 행의 값과 정확히 같아야 걸린다. 날짜 범위가 아니다.
            semantic = {**semantic, "match": "exact"}
            if semantic["kind"] == "period":
                semantic["side"] = "single"
                if semantic["granularity"] == "YMD" and not semantic.get("format"):
                    semantic["format"] = "YYYY-MM-DD"
        rows.append((p, semantic))
    return rows


def _referenced_codes(siblings: list[dict[str, Any]]) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    """설명이 같은 문서의 출처 연산을 밝힌 지역 코드 인자 이름 -> (출처 연산, {operation_id, field})."""
    found: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for op in siblings:
        for p in op.get("request_params") or []:
            if not isinstance(p, dict) or not _DESC_REFERENCE.search(_text(p, "description")):
                continue
            wanted = normalize(_text(p, "name"))
            if wanted in found or not _coded_by_provider(param_semantic(p), _text(p, "example") or _text(p, "default")):
                continue
            provider = _referenced_provider(op, siblings, p)
            if provider:
                found[wanted] = provider
    return found


def operation_param_semantics(
    op: dict[str, Any],
    siblings: list[dict[str, Any]],
    providers: ProviderLookup | None = None,
    document: dict[str, Any] | None = None,
) -> list[tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, list[dict[str, Any]]]]:
    """연산의 요청인자마다 (인자, 의미, 같은 문서의 출처, 다른 문서의 출처들).

    인자 하나만 보고 시군구 5자리라고 짐작한 코드도, 같은 문서의 다른 연산(시군구 목록)이 그 값을 내면
    기관 자체 코드다. 다른 문서라도 같은 기관의 코드 조회 문서가 내면 그렇게 본다. 설명이 같은 문서의 연산을
    가리키면(「코드목록 조회 서비스 참조」) 선택 인자라도 그 연산을 출처로 낸다.
    """
    referenced = _referenced_codes(siblings)
    rows = []
    for p, semantic in _judged_params(op, siblings):
        wanted = normalize(_text(p, "name"))
        description = _text(p, "description")
        example = _text(p, "example") or _text(p, "default")
        guessed_region = _coded_by_provider(semantic, example)
        if guessed_region and wanted in referenced and referenced[wanted][0] is not op:
            # 같은 문서의 다른 연산에서 설명이 이 이름의 출처 연산을 밝혔다. 문서 안에서 같은 이름은 같은 코드다.
            semantic, guessed_region = _agency_region(semantic, "sibling"), False
            rows.append((p, semantic, referenced[wanted][1], []))
            continue
        # 예 값으로 체계가 확인된 지역 코드는 lookup_region이 준다. 같은 문서 연산을 출처로 내지 않는다.
        looked_up = bool(semantic and semantic["kind"] == "region" and semantic["code_system"] != "agency"
                         and (semantic.get("evidence") in _CONFIRMED or semantic["code_system"] in ("latlon", "kma_grid")))
        required_value = (
            bool(p.get("required")) and not (semantic and semantic["kind"] in ("key", "paging", "format", "period"))
            and not looked_up and not _free_text(p, semantic)
        )
        # lookup_region이 주는 값(예 값으로 체계가 확인된 지역 코드·이름)은 다른 문서에서 찾지 않는다.
        regional = bool(semantic and semantic["kind"] == "region" and semantic["code_system"] != "agency")
        identifier = bool(_IDENTIFIER_NAME.search(wanted) or _DESC_IDENTIFIER.search(description))
        found = _referenced_provider(op, siblings, p)
        if found is None and (required_value or guessed_region):
            found = _sibling_provider(op, siblings, wanted, normalize(description) if identifier else "")
        if found is None and required_value:
            # 문서 안에서 같은 이름은 같은 값이다. 다른 연산의 같은 이름 인자 설명('시도 코드')으로도 출처를 찾는다
            # (질병청 getOrgList3 brtcCd 설명은 '키값(목록 조회 기능에서 확인 가능)'뿐이다).
            for other in siblings:
                if other is op:
                    continue
                for q in other.get("request_params") or []:
                    if isinstance(q, dict) and normalize(_text(q, "name")) == wanted and _text(q, "description"):
                        found = found or _sibling_provider(op, siblings, wanted, normalize(_text(q, "description")))
        if found is None and not p.get("required") and wanted.endswith("id") and wanted not in _GENERIC_IDENTIFIERS:
            # 필수 표시 없이 수집된 내부 식별자(부산 버스 bstopid·lineid)도 같은 이름을 내는 연산을 출처로 둔다.
            # 사용자가 아는 번호(정류소 번호 arsno·버스 번호 lineno)는 출처를 붙이지 않는다.
            # 그 값을 받기도 하는 연산(도착정보끼리)은 출발점이 아니므로 뺀다.
            starters = [other for other in siblings if other is op or not _accepts(other, wanted)]
            found = _sibling_provider(op, starters, wanted)
        sibling = found[1] if found else None
        others: list[dict[str, Any]] = []
        # 다른 문서에서 찾는 것은 식별자처럼 생긴 값(승강기 번호·단지 코드)만이다. 시각·검색어는 사용자가 정하고,
        # 설명이 값을 나열한 인자(중기예보 지점번호)는 그 목록에서 고른다.
        identifier = identifier and wanted not in _GENERIC_IDENTIFIERS
        enumerated = bool(parse_enum(description)) or len(_DESC_ENUMERATED.findall(description)) >= 2
        if (providers is not None and sibling is None and identifier and not enumerated
                and ((required_value and not regional) or guessed_region)):
            others = rank_document_providers(wanted, providers(wanted), document, description, example)
        if guessed_region:
            if sibling or any(not o.get("needs_verification") and "코드" in o["document"] for o in others):
                semantic = _agency_region(semantic, "sibling" if sibling else "document")
            else:
                others = []  # 지역 코드는 lookup_region으로 얻는다. 우연히 같은 이름을 내는 문서로 보내지 않는다.
            if not required_value and found and _accepts(found[0], wanted):
                # 선택 거르기 인자를 서로 거르기로 받는 연산끼리 가리키면 안내가 돌기만 한다.
                sibling = None
        rows.append((p, semantic, sibling, others))
    return rows


def _summary(op: dict[str, Any], detailed: list[tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, list]]) -> dict[str, Any]:
    params = [p for p, _, _, _ in detailed]
    roles = [(p, s) for p, s, _, _ in detailed]
    out: dict[str, Any] = {}
    kind = callable_kind(_text(op, "url"), _text(op, "method"), params)
    if kind:
        out["callable"] = kind
    singles = [(p, s) for p, s in roles if s and s["kind"] == "period" and s["side"] == "single"]
    if len(singles) == 1 and singles[0][1]["granularity"] in ("Y", "YM"):
        p, s = singles[0]
        out["sweep"] = {"param": _text(p, "name"), "granularity": s["granularity"]}
    pairs = _period_pairs(roles)
    if pairs:
        out["period_range"] = pairs
    # 기관 자체 코드는 lookup_region으로 만들 수 없다. 지역 인자 안내에서 빼고 출처(requires_from)로 알린다.
    # 범위·구간 끝 좌표와 표준데이터의 같은 값 거르기 좌표도 대표점 하나로 채울 수 없어 뺀다.
    regions = []
    box = []
    for p, s in roles:
        if not s or s["kind"] != "region" or s["code_system"] == "agency":
            continue
        if s["code_system"] == "latlon" and (s.get("bound") or s.get("match") == "exact"):
            if s.get("bound"):
                box.append(_text(p, "name"))
            continue
        region = {"param": _text(p, "name"), "code_system": s["code_system"], **({"required": True} if p.get("required") else {})}
        for key in ("source_code_system", "code_slice", "paired_param"):
            if s.get(key):
                region[key] = s[key]
        if s.get("level") == "emd":
            # lookup_region은 읍면동 이름을 풀지 못한다. 소비자가 그렇게 알리도록 표시한다.
            region["level"] = "emd"
        regions.append(region)
    if regions:
        sigungu = next((r for r in regions if r["code_system"] == "sigungu5"), None)
        dong = next((r for r in regions if r["code_system"] == "bjdong5"), None)
        if sigungu and dong:
            for region, part, paired in ((sigungu, "first5", dong), (dong, "last5", sigungu)):
                region.update({"source_code_system": "bjd10", "code_slice": part, "paired_param": paired["param"]})
        out["region_params"] = regions
    if box:
        out["coordinate_box"] = box
    requires = [
        {"param": _text(p, "name"), **sibling, **({"optional": True} if not p.get("required") else {})}
        for p, _, sibling, _ in detailed if sibling is not None
    ]
    if requires:
        out["requires_from"] = requires
    elsewhere = [
        {"param": _text(p, "name"), **other}
        for p, _, sibling, others in detailed if sibling is None for other in others
    ]
    if elsewhere:
        out["requires_from_documents"] = elsewhere
    # 검색어와 검색 대상 선택이 각각 하나일 때만 연결한다. 필수 인자로 바꾸지는 않는다.
    words = [p for p in params if re.fullmatch(r"(?:검색어|검색\s*키워드)(?:\s*[:：].*)?", _text(p, "description"))]
    scopes = [p for p in params if re.match(r"검색\s*(?:구분|대상|항목|조건)\s*[:：]", _text(p, "description"))
              and len(parse_enum(_text(p, "description"))) >= 2]
    if len(words) == len(scopes) == 1:
        out["search_scope"] = {"keyword": _text(words[0], "name"), "selector": _text(scopes[0], "name")}
    return out


def operation_semantics(
    op: dict[str, Any],
    siblings: list[dict[str, Any]],
    providers: ProviderLookup | None = None,
    document: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """연산 하나의 요약. ``op``·``siblings``는 api_spec 연산 모양(request_params·response_fields)이다.

    ``providers``는 정규화한 이름 -> 그 값을 응답으로 내는 다른 문서 연산 목록(field_providers 색인)이다.
    주면 같은 문서에 출처가 없는 필수 값의 출처를 다른 문서에서 찾아 ``requires_from_documents``에 싣는다.
    ``period_range``는 시작·끝 짝의 목록이다(한 연산에 기간이 여럿일 수 있다).
    """
    result = _summary(op, operation_param_semantics(op, siblings, providers, document))
    if numbered_code_axes(op.get("response_fields", [])):
        result["response_structure_hints"] = ["numbered_code_axes"]
    return result


def document_facets(operations: list[dict[str, Any]]) -> dict[str, Any]:
    """색인 메타데이터용 문서 요약: 부를 수 있는 방식·지역 코드 체계·기간 단위."""
    callable_kinds: set[str] = set()
    systems: set[str] = set()
    granularities: set[str] = set()
    sweepable = False
    for op in operations:
        detailed = operation_param_semantics(op, operations)
        semantics = _summary(op, detailed)
        # 하루 안의 발표 시각(HM)은 기간 단위가 아니다.
        granularities.update(
            semantic["granularity"] for _, semantic, _, _ in detailed
            if semantic and semantic["kind"] == "period" and semantic["granularity"] != "HM"
        )
        if semantics.get("callable"):
            callable_kinds.add(semantics["callable"])
        systems.update(r["code_system"] for r in semantics.get("region_params", []))
        if "sweep" in semantics:
            sweepable = True
    return {
        "callable": sorted(callable_kinds),
        "region_codes": sorted(systems),
        "periods": sorted(granularities),
        "sweepable": sweepable,
    }


_SYSTEM_LABELS = {
    "sigungu5": "시군구 코드(5자리)", "bjd10": "법정동 코드(10자리)", "hjd8": "행정동 코드(8자리)", "sido": "시도 코드",
    "kma_grid": "기상청 격자", "latlon": "위경도", "name": "지역 이름", "bjdong5": "법정동 읍면동 부분 코드(5자리)",
    "sigungu3": "시군구 코드 뒤 3자리",
}
_GRANULARITY_LABELS = {"Y": "연", "M": "달(1~12월)", "YM": "월", "YMD": "일", "YMDH": "시간", "YMDHM": "분", "YMDHMS": "초"}


def facet_text(facets: dict[str, Any]) -> str:
    """검색 청크에 넣는 한 줄. 질의의 "구별·월별" 같은 표현이 이 문서에 닿게 한다."""
    parts = []
    if facets.get("region_codes"):
        parts.append("지역 " + "·".join(_SYSTEM_LABELS.get(s, s) for s in facets["region_codes"]))
    if facets.get("periods"):
        parts.append("기간 " + "·".join(_GRANULARITY_LABELS.get(g, g) + "별" for g in facets["periods"]))
    return f"[조회 조건] {' / '.join(parts)}" if parts else ""


__all__ = [
    "callable_kind",
    "document_facets",
    "example_period",
    "facet_text",
    "field_semantic",
    "is_key_param",
    "normalize",
    "operation_param_semantics",
    "operation_semantics",
    "rank_document_providers",
    "param_semantic",
    "parse_enum",
]
