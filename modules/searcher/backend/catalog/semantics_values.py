"""의미 판단 내부 부품: 이름·인증키·쪽 인자·코드표·호출 방식."""
from __future__ import annotations

import re
from typing import Any, Iterable
from urllib.parse import urlsplit


GATEWAY_HOSTS = frozenset({"apis.data.go.kr", "api.data.go.kr"})
# MCP와는 모듈 경계를 넘어 import하지 않고 각자 둔다. 키 수신 허용은 게이트웨이 동작과 별개다.
SERVICE_KEY_HOSTS = frozenset({"apis.data.go.kr", "api.data.go.kr", "api.odcloud.kr"})
FILE_DOWNLOAD = ("www.data.go.kr", "/cmm/cmm/fileDownload.do")

_NORMALIZE = re.compile(r"[^0-9a-z가-힣]+")

_KEY_NAMES = frozenset({
    "servicekey", "apikey", "openapikey", "key", "authkey", "authapikey", "accesskey", "certkey",
    "crtfckey", "encodingkey", "decodingkey", "인증키", "서비스키", "일반인증키",
})
_KEY_SUFFIXES = ("servicekey", "apikey", "authkey", "accesskey", "crtfckey")
# 기관 호스트에서만 키 자리인 이름. 법제처(law.go.kr) OC는 기관 인증값이다. MCP 조회기의 같은 목록과 의도한 복제다
# (호출 가능 여부를 색인과 조회기가 다르게 말하지 않게 한다).
_AGENCY_KEY_NAMES = frozenset({"oc"})

_PAGING_NAMES = frozenset({
    "pageno", "numofrows", "pindex", "psize", "pageindex", "pagesize", "pageunit", "perpage", "page",
    "currentpage", "startindex", "endindex", "startidx", "endidx", "firstindex", "startpage", "rows",
    "display", "rowcnt", "numrows", "listcount", "lastindex", "recordcountperpage", "countperpage",
    "startrow", "endrow", "skiprow", "offset", "limit",
})
# 쪽 인자의 역할. 이름이 쪽을 직접 말하면(pageNo·numOfRows·startPage) 이름을 따른다. 명세 설명은 이 이름들을
# 「페이지 수」「검색 시작위치」처럼 느슨하게 적는 일이 흔하다(pageNo 「페이지 수」 512건). 위치 이름(firstIndex·
# startIndex·offset)은 쪽인지 행인지 이름만으로 갈리지 않으므로 설명이 밝히면 설명을 따른다(권익위 firstIndex
# 「페이지 번호」는 쪽 번호).
_PAGING_ROLE_NAMES = {
    **dict.fromkeys(("pageno", "pageindex", "page", "currentpage", "startpage", "pindex"), "page"),
    **dict.fromkeys(("numofrows", "psize", "pagesize", "pageunit", "perpage", "rows", "display", "rowcnt", "numrows",
                     "listcount", "recordcountperpage", "countperpage"), "size"),
    **dict.fromkeys(("startindex", "startidx", "firstindex", "startrow"), "row_start"),
    **dict.fromkeys(("endindex", "endidx", "lastindex", "endrow"), "row_end"),
    **dict.fromkeys(("offset", "skiprow"), "offset"),
    "limit": "size",
}
_POSITION_ROLES = frozenset({"row_start", "row_end", "offset"})
# 쪽 크기. 「페이지 수」만으로는 쪽 번호를 그렇게 적은 것과 갈리지 않으므로 쪽당·한 쪽·결과 같은 말이 있어야 한다.
_DESC_PAGE_SIZE = re.compile(
    r"(?:페이지|쪽)\s*(?:당|별)\s*(?:결과|출력|목록|표시|자료|데이터|조회)?\s*(?:수|건수|개수)(?![가-힣])"
    r"|한\s*(?:페이지|쪽)\s*(?:당)?\s*(?:결과|출력|목록|표시|자료|데이터|조회)?\s*(?:수|건수|개수)(?![가-힣])"
    r"|(?:페이지|쪽)\s*(?:결과|출력|목록|표시|자료|데이터|조회)\s*(?:수|건수|개수)(?![가-힣])|(?:페이지|쪽)\s*크기"
    r"|결과\s*수|목록\s*건수|출력\s*건수|page\s*size|per\s*page|rows?\s*per",
    re.IGNORECASE,
)
_DESC_PAGE_NUMBER = re.compile(r"(?:페이지|쪽)\s*(?:번호|위치|인덱스)|page\s*(?:no|num|number|index)", re.IGNORECASE)
_DESC_ROW_START = re.compile(r"시작\s*(?:행|위치|건|레코드|인덱스|번호|순번)|start\s*(?:row|index)", re.IGNORECASE)
_DESC_ROW_END = re.compile(r"(?:끝|종료|마지막)\s*(?:행|위치|건|레코드|인덱스|번호|순번)|end\s*(?:row|index)", re.IGNORECASE)


def short_paging_role(description: str) -> str | None:
    """짧은 항목 설명만 읽는다. 다른 대상을 설명하거나 역할이 섞이면 정하지 않는다."""
    if len(description) > 40:
        return None
    label = re.split(r"[:：;(（]", description, maxsplit=1)[0].strip()
    found = [(match, role) for pattern, role in (
        (_DESC_PAGE_SIZE, "size"), (_DESC_PAGE_NUMBER, "page"),
        (_DESC_ROW_START, "row_start"), (_DESC_ROW_END, "row_end"),
    ) if (match := pattern.search(label))]
    if len(found) != 1:
        return None
    match, role = found[0]
    prefix, suffix = label[:match.start()], label[match.end():]
    if (re.fullmatch(r"(?:(?:요청|현재|조회|출력|반환)\s*)*", prefix)
            and re.fullmatch(r"\s*(?:번호|순번)?\s*(?:입니다|이다)?[.。]?", suffix)):
        return role
    return None


def _described_paging_role(description: str) -> str | None:
    """설명이 밝힌 쪽 역할. 여럿이 나오면 앞에 나온 것(「페이지 번호: 한 페이지 결과 수」는 쪽 번호)."""
    found = [(match.start(), role) for pattern, role in (
        (_DESC_PAGE_SIZE, "size"), (_DESC_PAGE_NUMBER, "page"),
        (_DESC_ROW_START, "row_start"), (_DESC_ROW_END, "row_end"),
    ) if (match := pattern.search(description))]
    return min(found)[1] if found else None


def paging_role(normalized: str, description: str) -> tuple[str, str] | None:
    """쪽 인자의 (역할, 근거). 역할은 page(쪽 번호)·size(쪽 크기)·row_start·row_end(행 범위)·offset이다."""
    named, described = _PAGING_ROLE_NAMES.get(normalized), _described_paging_role(description)
    if named and named not in _POSITION_ROLES:
        return named, "description" if described == named else "name"
    if described:
        return described, "description"
    return (named, "name") if named else None
_NAME_PARTS = re.compile(r"[A-Z]{2,}(?=[A-Z][a-z]|[^A-Za-z]|$)|[A-Z]?[a-z]+|[A-Z]+|\d+")

# ── 코드표 ──────────────────────────────────────────────────────────────────

_ENUM_PAIR = re.compile(r"(?<![0-9A-Za-z_가-힣])([A-Za-z0-9_]{1,32})\s*[:=]\s*([^,;:=/()\[\]\n]{1,30}?)\s*(?=[,;/)\]\n]|\s+[A-Za-z0-9_]{1,32}\s*[:=]|$)")
_IDENTIFIER_NAME = re.compile(r"(id|cd|code|no|sn|seq|key)$", re.I)
# 이름만으로는 무엇의 코드인지 알 수 없는 인자. 다른 문서의 같은 이름 출력값과 잇지 않는다
# (기상청 황사정보의 code는 '황사지수(IDI)' 고정값인데 지진·꽃가루 문서의 code로 이어졌다).
_GENERIC_IDENTIFIERS = frozenset({"code", "cd", "id", "no", "sn", "seq", "key", "type"})
_DESC_IDENTIFIER = re.compile(r"(코드|아이디|ID|식별|번호|키)")


def normalize(name: Any) -> str:
    return _NORMALIZE.sub("", str(name or "").strip().lower())


def _text(row: Any, key: str) -> str:
    value = row.get(key) if isinstance(row, dict) else None
    return "" if value is None else str(value).strip()


def is_key_param(name: Any) -> bool:
    normalized = normalize(name)
    return bool(normalized) and (normalized in _KEY_NAMES or normalized.endswith(_KEY_SUFFIXES))


def parse_enum(description: str) -> list[dict[str, str]]:
    """설명 안의 ``값:뜻`` 목록. 두 쌍 이상이고 값이 겹치지 않을 때만 코드표로 본다."""
    if re.search(r"YYYY|yyyy|HH\s*:\s*MI|\d{1,2}:\d{2}", description):
        return []
    pairs = [
        (code, label.strip(" -"))
        for code, label in _ENUM_PAIR.findall(description)
        if label.strip(" -") and code.lower() not in ("default", "query", "http", "https") and not label.lstrip().startswith(('"', "'"))
    ]
    codes = [code for code, _ in pairs]
    if len(pairs) < 2 or len(set(codes)) != len(codes):
        return []
    return [{"value": code, "label": label} for code, label in pairs]


def _name_tokens(name: str) -> list[str]:
    return [token.lower() for part in re.split(r"[^0-9A-Za-z]+", name) for token in _NAME_PARTS.findall(part)]


def callable_kind(url: str, method: str, params: Iterable[dict[str, Any]]) -> str:
    """이 연산을 누가 부를 수 있는가: portal_key·keyless·agency_key·""(GET이 아니거나 주소 없음)."""
    parsed = urlsplit(url or "")
    host = (parsed.hostname or "").lower()
    method = (method or "").upper()
    if parsed.scheme not in ("http", "https") or not host:
        return ""
    params = list(params)
    common_key = host in SERVICE_KEY_HOSTS and any(is_key_param(_text(p, "name")) for p in params)
    if host in GATEWAY_HOSTS or common_key:
        try:
            if (parsed.scheme != "https" or parsed.port not in (None, 443)
                    or parsed.username is not None or parsed.password is not None):
                return ""
        except ValueError:
            return ""
    if host in GATEWAY_HOSTS:
        return "portal_key" if method in ("GET", "UNVERIFIED") else ""
    if method != "GET":
        return ""
    if common_key:
        return "portal_key"
    if (host, parsed.path) == FILE_DOWNLOAD:
        return "keyless"
    return "agency_key" if any(is_key_param(_text(p, "name")) or normalize(_text(p, "name")) in _AGENCY_KEY_NAMES
                               for p in params) else "keyless"


def _common_prefix(a: str, b: str) -> int:
    size = 0
    for x, y in zip(a, b):
        if x != y:
            break
        size += 1
    return size
