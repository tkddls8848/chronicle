"""의미 판단 내부 부품: 같은 문서·다른 문서의 값 출처."""
from __future__ import annotations

import re
from typing import Any, Callable

from .semantics_params import (
    param_semantic,
)
from .semantics_values import (
    _IDENTIFIER_NAME,
    _common_prefix,
    _text,
    callable_kind,
    normalize,
    parse_enum,
)


def _operation_id(op: dict[str, Any]) -> str:
    return _text(op, "operation_id") or _text(op, "path").rstrip("/").rsplit("/", 1)[-1]


def _requires_same(op: dict[str, Any], wanted: str) -> bool:
    return any(
        isinstance(q, dict) and q.get("required") and normalize(_text(q, "name")) == wanted
        for q in op.get("request_params") or []
    )


def _can_be_called(op: dict[str, Any]) -> bool:
    """주소가 없거나 GET이 아니면 아무도 부를 수 없으니 값의 출처로 안내하지 않는다."""
    params = [q for q in op.get("request_params") or [] if isinstance(q, dict)]
    return bool(callable_kind(_text(op, "url"), _text(op, "method"), params))


def _accepts(op: dict[str, Any], wanted: str) -> bool:
    return any(isinstance(q, dict) and normalize(_text(q, "name")) == wanted for q in op.get("request_params") or [])


# 사용자가 정하는 글자 값(사업장명·검진기관명·검색어). 다른 연산이 공급하는 값이 아니다.
_FREE_TEXT_NAME = re.compile(r"(nm|name|keyword|kwd|word|query|text|txt|ttl|title|srchwrd)$")
_FREE_TEXT_DESC = re.compile(r"(명|이름|검색어|키워드|제목)$")
_ENVELOPE_FIELDS = frozenset({"resultcode", "resultmsg", "totalcount", "numofrows", "pageno", "errormsg", "reqno"})
# 「코드목록 조회 서비스 참조」·「시도 조회 OPEN API 참조」·「주소코드조회(getAddrCodeList)에서 확인」.
_DESC_REFERENCE = re.compile(r"([0-9A-Za-z가-힣 >()_]{2,60}?)\s*(?:을|를)?\s*(?:참조|참고|에서\s*(?:확인|조회))")
_DESC_FIELD_NAME = re.compile(r"\(\s*([A-Za-z][A-Za-z0-9_]*)\s*\)")
# 설명이 값을 나열한 인자(「108 전국, 109 서울」 「11B00000 서울」)는 다른 문서에서 값을 찾지 않는다.
_DESC_ENUMERATED = re.compile(
    r"(?<![0-9A-Za-z])\d[0-9A-Z]{1,9}\s*[:=\-]?\s*(?!자리|개|건|일|월|년|시|분|초|회|명|번|만|천|억|원|미만|이상|이하|이내|초과)[가-힣]"
)
# 설명 비교에서 뜻을 가리지 못하는 두 글자 조각.
_GENERIC_DESC_BIGRAMS = frozenset({"코드", "번호", "정보", "식별", "일련", "련번", "고유", "유번", "아이", "이디", "관리", "리번"})


def _free_text(param: dict[str, Any], semantic: dict[str, Any] | None) -> bool:
    if semantic is not None:
        return False
    name = normalize(_text(param, "name"))
    description = re.sub(r"\(.*?\)|\[.*?\]", "", _text(param, "description")).strip()
    return not _IDENTIFIER_NAME.search(name) and bool(_FREE_TEXT_NAME.search(name) or _FREE_TEXT_DESC.search(description))


def _provider_cycles(op: dict[str, Any], siblings: list[dict[str, Any]], visiting: frozenset[int]) -> bool:
    """필수 입력 공급 경로가 이미 방문한 연산으로 돌아오는가. 사용자가 정하는 글자 값은 공급이 필요 없다."""
    if id(op) in visiting:
        return True
    visiting = visiting | {id(op)}
    for param in op.get("request_params") or []:
        if not isinstance(param, dict) or not param.get("required"):
            continue
        semantic = param_semantic(param)
        if semantic and semantic["kind"] in ("key", "paging", "format", "period") or _free_text(param, semantic):
            continue
        description = _text(param, "description")
        if parse_enum(description) or len(_DESC_ENUMERATED.findall(description)) >= 2:
            # 설명이 값을 나열한 인자(전북 향토음식점 Area '01-고창군 02-군산시')는 사용자가 고른다.
            continue
        needed = normalize(_text(param, "name"))
        for candidate in siblings:
            if candidate is op or _requires_same(candidate, needed):
                continue
            supplies = any(isinstance(f, dict) and normalize(_text(f, "name")) == needed
                           for f in candidate.get("response_fields") or [])
            if supplies and _provider_cycles(candidate, siblings, visiting):
                return True
    return False


def _supplying_field(other: dict[str, Any], wanted: str, described: str) -> dict[str, Any] | None:
    """``other``의 출력 중 ``wanted`` 값. 이름이 달라도 설명이 같으면(sn ← 채용공시일련번호) 같은 값이다."""
    fields = [f for f in other.get("response_fields") or [] if isinstance(f, dict)]
    match = next((f for f in fields if normalize(_text(f, "name")) == wanted), None)
    if match is None and len(described) >= 4:
        match = next((f for f in fields if normalize(_text(f, "description")) == described), None)
    return match


def _sibling_provider(
    op: dict[str, Any], siblings: list[dict[str, Any]], wanted: str, described: str = ""
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """같은 문서에서 ``wanted`` 값을 응답으로 내는 (연산, {operation_id, field}).

    여럿이면 이름이 가장 많이 겹치는 연산(국내 상세 -> 국내 목록)을 고른다. ``described``(정규화한 인자 설명)가
    있으면 이름이 다른 출력도 설명이 같을 때 받는다.
    """
    own = _operation_id(op)
    found = []
    for order, other in enumerate(siblings):
        if other is op or not _can_be_called(other):
            continue
        # 같은 값을 필수로 받는 연산은 출발점이 될 수 없다. 서로를 가리키면 어디서도 시작하지 못한다.
        if _requires_same(other, wanted):
            continue
        match = _supplying_field(other, wanted, described)
        if match is not None:
            # 공급 연산의 필수 입력까지 따라가서 닫힌 순환을 제외한다.
            if _provider_cycles(other, siblings, frozenset({id(op)})):
                continue
            found.append((-_common_prefix(own, _operation_id(other)), order, other, match))
    if not found:
        return None
    _, _, other, match = min(found, key=lambda item: item[:2])
    return other, {"operation_id": _operation_id(other), "field": _text(match, "name")}


def _reference_field(param: dict[str, Any], other: dict[str, Any]) -> str:
    """설명이 가리킨 연산의 출력 중 이 인자에 넣을 값: 같은 이름 > 설명 괄호 속 이름 > 같은 뜻 > 유일한 식별자."""
    fields: dict[str, str] = {}
    for f in other.get("response_fields") or []:
        key = normalize(_text(f, "name")) if isinstance(f, dict) else ""
        if key and key not in _ENVELOPE_FIELDS:
            fields.setdefault(key, _text(f, "name"))
    description = _text(param, "description")
    for key in (normalize(_text(param, "name")), *(normalize(n) for n in _DESC_FIELD_NAME.findall(description))):
        if key in fields:
            return fields[key]
    head = normalize(re.split(r"[(\[:]", description)[0])
    same = [f for f in other.get("response_fields") or [] if isinstance(f, dict) and head
            and normalize(_text(f, "description")) == head and normalize(_text(f, "name")) in fields]
    if same:
        return _text(same[0], "name")
    identifiers = [name for key, name in fields.items() if _IDENTIFIER_NAME.search(key)]
    return identifiers[0] if len(identifiers) == 1 else ""


def _referenced_provider(
    op: dict[str, Any], siblings: list[dict[str, Any]], param: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """설명이 이름(요약·연산 ID)으로 가리키는 같은 문서 연산과 그 출력. 인자가 선택이어도 설명이 출처를 밝힌 것이다."""
    wanted = normalize(_text(param, "name"))
    for reference in _DESC_REFERENCE.findall(_text(param, "description")):
        text = normalize(reference)
        candidates = []
        for other in siblings:
            if other is op or _requires_same(other, wanted) or not _can_be_called(other):
                continue
            names = (normalize(_text(other, "summary")), normalize(_operation_id(other)))
            hit = max((len(n) for n in names if len(n) >= 4 and n in text), default=0)
            if hit:
                candidates.append((-hit, len(candidates), other))
        for _, _, other in sorted(candidates, key=lambda item: item[:2]):
            field = _reference_field(param, other)
            if field and not _provider_cycles(other, siblings, frozenset({id(op)})):
                return other, {"operation_id": _operation_id(other), "field": field}
    return None


# 체계 근거가 없는 타 기관 후보는 드문 이름·같은 주제일 때만 확인 후보로 남긴다.
CROSS_AGENCY_MAX_DOCUMENTS = 15
CROSS_AGENCY_MIN_LENGTH = 5
MAX_DOCUMENT_PROVIDERS = 3
# 문서 이름에서 주제를 가리지 못하는 두 글자 조각.
_GENERIC_BIGRAMS = frozenset({
    "정보", "조회", "서비", "비스", "현황", "목록", "제공", "데이", "이터", "자료", "통계", "보조", "보제", "회서",
    "공서", "보서", "황조", "록제", "오픈", "픈A", "API",
})


def _topic_bigrams(document_name: str) -> set[str]:
    """문서 이름(기관_주제)의 주제 부분 두 글자 조각. 감귤 문서와 배 문서의 농장 코드를 섞지 않게 한다."""
    topic = re.sub(r"\s+|\(.*?\)", "", document_name.rsplit("_", 1)[-1])
    return {topic[i:i + 2] for i in range(len(topic) - 1)} - _GENERIC_BIGRAMS


def _meaning_bigrams(description: str) -> set[str]:
    """설명의 한글 두 글자 조각(코드·번호 같은 흔한 말 제외)."""
    text = "".join(re.findall(r"[가-힣]+", re.split(r"[(\[:]", description)[0]))
    return {text[i:i + 2] for i in range(len(text) - 1)} - _GENERIC_DESC_BIGRAMS


_IDENTIFIER_SYSTEM = re.compile(
    r"([가-힣A-Za-z0-9_ -]{2,60}?)\s*(?:코드\s*표|코드\s*체계|발급\s*체계|번호\s*체계)"
    r"|(?:namespace|코드표|코드체계|발급체계|번호체계)\s*[:：=]\s*([가-힣A-Za-z0-9_-]+)", re.I
)
_GENERIC_SYSTEM_LABELS = frozenset({"공통", "통합", "표준", "해당", "동일", "같은", "인증", "인증서", "등록", "관리"})


def _identifier_systems(description: str) -> set[str]:
    # '공통 코드표'만으로는 어떤 코드표인지 알 수 없다.
    names = {normalize(before or after) for before, after in _IDENTIFIER_SYSTEM.findall(description)}
    return names - _GENERIC_SYSTEM_LABELS


def _example_format(example: str) -> str:
    """숫자 자리수와 문자 접두·구분자를 보존한다. 단순 글자 예시는 근거로 쓰지 않는다."""
    example = example.strip()
    if not re.fullmatch(r"[A-Za-z0-9./:_-]+", example) or not re.search(r"\d", example):
        return ""
    return re.sub(r"\d+", lambda m: "#" * len(m.group()), example)


def _same_identifier_system(description: str, example: str, candidate: dict[str, Any]) -> bool:
    own = _identifier_systems(description)
    offered = _identifier_systems(str(candidate.get("description") or ""))
    if own and offered:
        return bool(own & offered)
    shape = _example_format(example)
    return bool(shape and shape == _example_format(str(candidate.get("example") or "")))


def rank_document_providers(
    wanted: str, candidates: list[dict[str, Any]], document: dict[str, Any] | None, description: str = "", example: str = ""
) -> list[dict[str, Any]]:
    """다른 문서의 후보(field_providers 색인 행) 중 이 문서에 맞는 것을 고른다.

    명세의 코드표·발급 체계나 예시 형식이 같을 때만 출처로 확정한다. 이름·기관·주제만 맞으면
    확인 필요 후보로 남긴다. 확정 출처가 앞서고, 그 안에서 주제·기관·호스트·필수 인자 수를 본다.
    """
    document = document or {}
    own_id = str(document.get("service_id") or "")
    agency = str(document.get("agency") or "")
    host = str(document.get("host") or "")
    topic = _topic_bigrams(str(document.get("document") or ""))
    meaning = _meaning_bigrams(description)
    distinct = {str(c.get("service_id")) for c in candidates}
    rare = len(distinct) <= CROSS_AGENCY_MAX_DOCUMENTS and len(wanted) >= CROSS_AGENCY_MIN_LENGTH
    scored = []
    for c in candidates:
        if str(c.get("service_id")) == own_id:
            continue
        offered = _meaning_bigrams(str(c.get("description") or ""))
        confirmed = _same_identifier_system(description, example, c)
        if not confirmed and meaning and offered and not meaning & offered:
            continue
        overlap = len(topic & _topic_bigrams(str(c.get("document") or "")))
        same_agency = bool(agency) and c.get("agency") == agency
        if not confirmed and not same_agency and not (rare and overlap):
            continue
        score = (
            4 * same_agency + 2 * (bool(host) and c.get("host") == host)
            + (not c.get("required_params")) + any(word in str(c.get("document") or "") for word in ("코드", "목록"))
        )
        scored.append((-confirmed, -bool(overlap), -score, -overlap, str(c.get("service_id")), c))
    if any(item[1] for item in scored):
        scored = [item for item in scored if item[0] or item[1]]
    picked: list[dict[str, Any]] = []
    seen: set[str] = set()
    for confirmation, *_, service_id, c in sorted(scored, key=lambda item: item[:5]):
        if service_id in seen:
            continue
        seen.add(service_id)
        picked.append({
            "service_id": service_id,
            "document": str(c.get("document") or ""),
            "operation_id": str(c.get("operation_id") or ""),
            "field": str(c.get("field") or ""),
            **({"needs_verification": True} if not confirmation else {}),
        })
        if len(picked) >= MAX_DOCUMENT_PROVIDERS:
            break
    return picked


ProviderLookup = Callable[[str], list[dict[str, Any]]]
