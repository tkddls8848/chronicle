"""기관 응답의 자료 행·메타데이터 봉투와 결과 코드 해석."""

from __future__ import annotations

import re
from typing import Any, Iterator

from .selection import RowSelection, _loose, _field
from .spec import is_control_param


_PORTAL_REASONS = {
    "01": "제공기관 시스템 오류입니다(APPLICATION_ERROR).",
    "02": "제공기관 DB 오류입니다(DB_ERROR).",
    "03": "조건에 맞는 데이터가 없습니다(NODATA_ERROR).",
    "04": "제공기관 HTTP 오류입니다(HTTP_ERROR).",
    "05": "제공기관 응답이 지연됐습니다(SERVICETIME_OUT).",
    "10": "잘못된 요청 인자입니다(INVALID_REQUEST_PARAMETER_ERROR).",
    "11": "필수 요청 인자가 빠졌습니다(NO_MANDATORY_REQUEST_PARAMETERS_ERROR).",
    "12": "폐기되었거나 없는 서비스입니다(NO_OPENAPI_SERVICE_ERROR).",
    "20": "이 서비스에 대한 접근이 거부됐습니다(SERVICE_ACCESS_DENIED_ERROR).",
    "21": "일시적으로 사용할 수 없는 서비스키입니다(TEMPORARILY_DISABLE_THE_SERVICEKEY_ERROR).",
    "22": "서비스 요청 제한 횟수를 초과했습니다(LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR).",
    "23": "초당 호출 한도를 넘었습니다(LIMITED_NUMBER_OF_SERVICE_REQUESTS_PER_SECOND_EXCEEDS_ERROR).",
    "30": "등록되지 않은 서비스키입니다(SERVICE_KEY_IS_NOT_REGISTERED_ERROR).",
    "31": "활용기간이 만료된 서비스키입니다(DEADLINE_HAS_EXPIRED_ERROR).",
    "32": "등록되지 않은 IP입니다(UNREGISTERED_IP_ERROR).",
    "33": "서명되지 않은 호출입니다(UNSIGNED_CALL_ERROR).",
    "99": "제공기관이 알 수 없는 오류를 돌려줬습니다(UNKNOWN_ERROR).",
}


def _unwrap_items(rows: list[dict]) -> list[dict]:
    """행마다 ``{"item": {...}}``로 한 번 더 감싼 목록(식약처 15056516 JSON)을 풀어 실제 필드를 보이게 한다."""
    if rows and all(len(row) == 1 and isinstance(row.get("item"), dict) for row in rows):
        return [row["item"] for row in rows]
    return rows


def _records(value: Any, envelopes: frozenset[int] = frozenset()) -> list[dict]:
    """헤더를 빼고 자료 슬롯의 행을 고른다. 목록 길이보다 슬롯 이름이 우선이다."""
    return select_rows(value, RowSelection(), envelopes)[1]


def normalize_name_value_rows(value: Any) -> tuple[Any, bool]:
    """업무 행 안의 item 이름값 배열만 푼다. 직접 온 key/value 업무 목록은 그대로 둔다.

    이름·값 열이 하나씩이고 이름이 중복되지 않아야 한다. 충돌이 있으면 원형 전체를 보존한다.
    """
    ambiguous = False

    def walk(node, row_slot=False):
        nonlocal ambiguous
        if isinstance(node, list):
            return [walk(child, True) for child in node]
        if not isinstance(node, dict):
            return node
        pairs = node.get("item") if len(node) == 1 else None
        if row_slot and isinstance(pairs, list) and pairs and any(isinstance(pair, dict)
                and {_loose(name) for name in pair} & {"key", "name"}
                and ({_loose(name) for name in pair} & {"value"} or "#text" in pair) for pair in pairs):
            result = {}
            seen = set()
            for pair in pairs:
                names = [name for name in pair if _loose(name) in {"key", "name"}] if isinstance(pair, dict) else []
                values = [name for name in pair if _loose(name) == "value" or name == "#text"] if isinstance(pair, dict) else []
                if len(names) != 1 or len(values) != 1 or len(pair) != 2:
                    ambiguous = True
                    return node
                name = pair[names[0]]
                if not isinstance(name, str) or not name.strip() or _loose(name) in seen:
                    ambiguous = True
                    return node
                seen.add(_loose(name))
                result[name.strip()] = walk(pair[values[0]])
            return result
        return {key: walk(child, _loose(key) in {"data", "row"}) for key, child in node.items()}

    normalized = walk(value)
    return (value if ambiguous else normalized), ambiguous


# 결과 코드·문구 키. 기관마다 철자·대소문자가 달라(RESULT_CODE, header.result_Code, ERR_CD, ReturnCode) ``_loose``로 견준다.
_CODE_KEYS = frozenset({"resultcode", "returnreasoncode", "errcd", "returncode"})
_MESSAGE_KEYS = frozenset({"resultmsg", "resultmessage", "returnauthmsg", "errmsg"})
# 한 건짜리 응답에서 행이 아닌 쪽수 봉투.
_ENVELOPE_KEYS = frozenset({
    "numOfRows", "pageNo", "totalCount", "items", "item", "pageIndex", "pageSize", "pIndex", "pSize", "perPage",
    "currentCount", "page", "offset", "limit",
})
# 헤더 자리. ``result``는 결과 코드를 담을 때만 헤더다(재정경제부 1051000 기관은 그 아래에 행을 둔다).
_METADATA_SLOTS = frozenset({"head", "header", "cmmmsgheader", "resheader"})
# LH 봉투 ``[{dsSch}, {resHeader}, {dsList}]``는 dsList만 자료다. 비어 있으면 0건이다.
_DATA_SLOTS = frozenset({"item", "items", "row", "rows", "list", "data", "dslist", "resultlist"})
# 전체 건수 키(서울 list_total_count, B552520 totalCnt). 조건에 맞는 수(odcloud matchCount)를 먼저 본다.
_TOTAL_KEYS = ("matchcount", "totalcount", "listtotalcount", "totalcnt")
_CONTROL_KEYS = ({_loose(name) for name in _ENVELOPE_KEYS} - _DATA_SLOTS) | set(_TOTAL_KEYS) | {"count", "rownum"}
# 결과 봉투가 스스로 붙인 키(resultCount·resultDebug·returnTime). 자료 슬롯(resultList)은 따로 본다.
_RESULT_PREFIXES = ("result", "return")


def _is_result_meta(name: str) -> bool:
    return name.startswith(_RESULT_PREFIXES) and name not in _RESULT_PREFIXES and name not in _DATA_SLOTS


def _is_result_count(name: str) -> bool:
    return _is_result_meta(name) and name.endswith(("count", "cnt"))


def _schema_envelopes(value: Any, paths: tuple[str, ...], totals: frozenset[str]) -> frozenset[int]:
    """명세가 자료 목록과 그 밖의 필드를 구분한 건수 봉투. 응답 원형과 업무행의 0은 보존한다."""
    declared = [tuple(_loose(part) for part in path.split(".")) for path in paths]
    fields: dict[tuple[str, ...], set[str]] = {}
    for path in declared:
        if len(path) > 1:
            fields.setdefault(path[:-1], set()).add(path[-1])
    # 같은 부모 아래 명시 자료 슬롯을 거쳐 내려가는 경로가 있어야 봉투 경로로 인정한다.
    containers = {parent: names for parent, names in fields.items() if any(
        len(path) > len(parent) + 1 and path[:len(parent)] == parent
        and any(part in _DATA_SLOTS for part in path[len(parent):-1]) for path in declared)}
    if not containers:
        return frozenset()
    total_names = set(_TOTAL_KEYS) | {_loose(name) for name in totals}
    envelopes = set()
    stack = [((), value)]
    while stack:
        path, node = stack.pop()
        if isinstance(node, list):
            stack.extend((path, child) for child in node)
        elif isinstance(node, dict):
            stack.extend(((*path, _loose(key)), child) for key, child in node.items()
                         if isinstance(child, (dict, list)))
            allowed = next((names for parent, names in containers.items()
                            if len(path) >= len(parent) and path[-len(parent):] == parent), None)
            if allowed is None or not any(_loose(key) in total_names
                    and str(child).replace(",", "").isdigit() for key, child in node.items()):
                continue
            # 명세의 봉투 필드와 제어값 외에 업무 스칼라가 있으면 단건일 수 있으므로 보존한다.
            if all(isinstance(child, (dict, list)) or child is None or child == ""
                   or _loose(key) in allowed | _CONTROL_KEYS | _CODE_KEYS | _MESSAGE_KEYS
                   for key, child in node.items()):
                envelopes.add(id(node))
    return frozenset(envelopes)


def _is_header(node: Any, bare: bool = False) -> bool:
    """결과 코드·문구를 담은 dict. ``bare``면 서울 열린데이터광장의 ``RESULT {CODE, MESSAGE}``도 헤더다."""
    if not isinstance(node, dict):
        return False
    names = {_loose(key) for key in node}
    return bool(names & (_CODE_KEYS | _MESSAGE_KEYS)) or (bare and {"code", "message"} <= names)


def _is_status_envelope(child: Any) -> bool:
    """코드·문구, 제어용 쪽수/건수, 빈 자료 슬롯이 함께 있는 봉투만 고른다.

    업무 스칼라·본문·부속목록이 있으면 단건 상세를 우선 보존한다.
    """
    if not isinstance(child, dict):
        return False
    code, message = _code_and_message(child, False)
    if code is None or not message:
        return False
    names = {_loose(key) for key in child}
    lists = [value for key, value in child.items() if _loose(key) in _DATA_SLOTS]
    known = _CODE_KEYS | _MESSAGE_KEYS | _CONTROL_KEYS | _DATA_SLOTS
    return (bool(names & _CONTROL_KEYS or any(_is_result_count(name) for name in names)) and bool(lists)
            and all(name in known or _is_result_meta(name) for name in names)
            and all(value is None or value == [] or value == "" for value in lists))


def _is_metadata(key: Any, child: Any) -> bool:
    name = _loose(key)
    if name in _METADATA_SLOTS:
        return True
    # 봉투 판정이 업무 필드를 배제하므로 자료 슬롯 아래든 최상위든 같은 검사를 쓴다.
    if _is_status_envelope(child):
        return True
    # 결과·오류 봉투(서울 RESULT, 기관 {"Error": {code, message}}).
    if name not in ("result", "error", "errors"):
        return False
    # 행 목록의 code 열과 섞이지 않게 result 아래 CODE·MESSAGE 짝은 dict 하나일 때만 헤더로 본다.
    # 오류 봉투 이름 아래의 code·message 짝은 목록이어도 자료 행이 아니다.
    bare_list = name != "result"
    if name == "result" and isinstance(child, dict) and any(
            isinstance(value, (dict, list)) and value and not _is_metadata(key, value)
            for key, value in child.items()):
        return False
    return _is_header(child, bare=True) if isinstance(child, dict) else (
        isinstance(child, list) and any(_is_header(item, bare=bare_list) for item in child))


def _is_control_container(node: Any) -> bool:
    """제어 스칼라와 중첩 목록만 든 포장. 업무 스칼라가 하나라도 있으면 단건을 보존한다."""
    if not isinstance(node, dict):
        return False
    if not any(_loose(key) in _TOTAL_KEYS or _is_result_count(_loose(key)) or is_control_param(key)
               or (_loose(key) == "count" and str(value) == "0") for key, value in node.items()):
        return False
    for key, value in node.items():
        if isinstance(value, (dict, list)) or value is None or value == "":
            continue
        name = _loose(key)
        if (name in _CONTROL_KEYS | _CODE_KEYS | _MESSAGE_KEYS or is_control_param(key)
                or _is_result_meta(name) or (name.endswith(("count", "length")) and str(value).isdigit())):
            continue
        return False
    # 상세의 부속 목록과 달리, 이 포장은 그 자체의 업무 값이 없다.
    stack = [value for value in node.values() if isinstance(value, (dict, list))]
    while stack:
        child = stack.pop()
        if isinstance(child, list):
            return True
        stack.extend(value for value in child.values() if isinstance(value, (dict, list)))
    return False


def _single_record_slot(value: Any, envelopes: frozenset[int] = frozenset()) -> tuple[Any, Any] | None:
    """한 건짜리 본문이 든 (부모, 키). 부속 목록이 있어도 본문을 보존한다.

    XML 한 건은 ``item``이 dict 하나로 오고, 기관 봉투는 이름이 제각각이다(``body_Pulp > result_Pulp``,
    ``body > dtaCo``). ``item``을 먼저 보고, 없으면 본문 필드와 부속 목록을 가진 dict를 보존한다.
    헤더·쪽수만 있는 봉투와 값이 빈 응답(0건)은 행으로 치지 않는다.
    """
    best: tuple[Any, Any] | None = None
    best_score = (0, 0, 0)
    metadata = {_loose(name) for name in _ENVELOPE_KEYS} | _CODE_KEYS | _MESSAGE_KEYS | set(_TOTAL_KEYS)
    stack: list[Any] = [{"": value}]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
        if not isinstance(node, dict):
            continue
        for key, child in node.items():
            if _is_metadata(key, child):
                continue
            if isinstance(child, list):
                stack.append(child)
            if not isinstance(child, dict):
                continue
            stack.append(child)
            if id(child) in envelopes or _is_control_container(child):
                continue
            nested = any(isinstance(item, (dict, list)) for item in child.values())
            # 찬 items·row는 목록 응답이다. 빈 목록만으로 상세 본문을 버리지 않는다.
            if any(_loose(name) in _DATA_SLOTS and isinstance(item, (dict, list)) and item
                   for name, item in child.items()):
                continue
            if key == "" and not nested:
                continue
            own = [name for name, item in child.items()
                   if _loose(name) not in metadata and not isinstance(item, (dict, list))]
            score = (int(_loose(key) in _DATA_SLOTS), int(nested), len(own))
            if own and any(str(child[name] if child[name] is not None else "").strip()
                           for name in own) and score > best_score:
                best, best_score = (node, key), score
    return best


def _record_slot(value: Any, envelopes: frozenset[int] = frozenset()) -> tuple[Any, Any] | None:
    """``_records``가 고르는 행 목록이 들어 있는 (부모, 키). 거른 목록으로 바꿔 끼우는 데 쓴다."""
    best: tuple[Any, Any] | None = None
    best_score = (0, 0)
    stack: list[Any] = [value]
    while stack:
        node = stack.pop()
        children = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
        for key, child in children:
            if isinstance(node, dict) and _is_metadata(key, child):
                continue
            if isinstance(child, list):
                rows = sum(isinstance(row, dict) and id(row) not in envelopes for row in child)
                score = (int(_loose(key) in _DATA_SLOTS), rows)
                if (rows or score[0]) and score > best_score:
                    best, best_score = (node, key), score
            if isinstance(child, (dict, list)):
                stack.append(child)
    single = _single_record_slot(value, envelopes) if best_score[0] == 0 or best_score[1] == 0 else None
    if single is not None and (_loose(single[1]) in _DATA_SLOTS or any(
        isinstance(item, (dict, list)) for item in single[0][single[1]].values()
    )):
        return single
    return best if best is not None else single


def _record_slots(value: Any, envelopes: frozenset[int] = frozenset()) -> list[tuple[Any, Any]]:
    """행이 든 (부모, 키)들. 고른 목록과 같은 부모에 나란히 놓인 다른 행 목록도 함께 낸다.

    코드 목록 API(15064971 getCodeList_v2)는 한 본문에 종류별 목록(spciesCode·exprAreaCode·…)을 나란히 둔다.
    하나만 고르면 나머지 목록의 값은 match로도 찾을 수 없다.
    """
    slot = _record_slot(value, envelopes)
    if slot is None:
        return []
    parent, key = slot
    if not isinstance(parent, dict) or not isinstance(parent[key], list):
        return [slot]
    return [(parent, name) for name, child in parent.items() if name == key or (
        isinstance(child, list) and any(isinstance(row, dict) and id(row) not in envelopes for row in child)
        and not _is_metadata(name, child))]


def _slot_rows(parent: Any, key: Any, envelopes: frozenset[int] = frozenset()) -> list[dict]:
    rows = parent[key]
    found = _unwrap_items([row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else [rows])
    return [row for row in found if id(row) not in envelopes]


def _row_ids(value: Any, envelopes: frozenset[int] = frozenset()) -> set[int]:
    """자료 행 dict의 id. 헤더·건수를 찾을 때 행 안의 같은 이름 열(code·totalCnt)을 보지 않게 한다."""
    slots = _record_slots(value, envelopes)
    if not slots:
        return {id(row) for row in value if isinstance(row, dict)} - envelopes if isinstance(value, list) else set()
    return {id(row) for parent, key in slots for row in _slot_rows(parent, key, envelopes)}


def _envelope_total(value: Any, declared: frozenset[str] = frozenset(),
                    envelopes: frozenset[int] = frozenset()) -> Any:
    """자료 행 밖에서 찾은 전체 건수. ``declared``는 명세 설명이 전체 건수라고 밝힌 필드다.

    조건에 맞는 수(odcloud matchCount)를 먼저, 다음으로 명세가 밝힌 필드, 마지막으로 흔한 이름을 본다.
    """
    keys = ("matchcount",) + tuple(sorted(_loose(name) for name in declared)) + _TOTAL_KEYS[1:]
    skip = _row_ids(value, envelopes)
    found: dict[str, Any] = {}
    stack: list[Any] = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict) and id(node) not in skip:
            for key, child in node.items():
                if isinstance(child, (dict, list)):
                    stack.append(child)
                elif _loose(key) in keys and str(child if child is not None else "").strip():
                    found.setdefault(_loose(key), child)
    return next((found[name] for name in keys if name in found), None)


def row_total_count(rows: list[dict], declared: frozenset[str], envelope: Any = None) -> dict:
    """선택 전 같은 자료 목록에서 명시 전체건수의 일치와 범위를 확인한다."""
    fields = [name for name in sorted(declared) if any(_field(row, name, None) is not None for row in rows)]
    if not fields:
        return {}
    sources = [{"field": name, "values": list(dict.fromkeys(str(_field(row, name, "")) for row in rows))[:5]}
               for name in fields]
    values = [str(_field(row, name, "")).strip().replace(",", "") for name in fields for row in rows]
    status = "verified"
    if len({row.get("_list", "") for row in rows}) > 1:
        status = "scope_unverified"
    elif not all(value.isascii() and value.isdigit() for value in values):
        status = "invalid"
    elif len({int(value) for value in values}) != 1 or (
            envelope is not None and str(envelope).replace(",", "") != str(int(values[0]))):
        status = "conflict"
    elif int(values[0]) < len(rows):
        status = "invalid"
    note = {"status": status, "sources": sources, "scope": "before_selection"}
    if status == "verified":
        note["value"] = int(values[0])
    else:
        note["note"] = "명시 전체건수의 일치·유효성·자료 범위를 확인하지 못해 쪽 제어에 쓰지 않았습니다."
    return note


def row_collection(value: Any, paths: tuple[str, ...], roles: dict[str, str]) -> dict:
    """자료 목록 경로의 발견과 빈 배열을 따로 기록한다."""
    found = []
    def walk(node, path=""):
        if roles.get(path) in {"column_labels", "control"}:
            return
        if isinstance(node, list):
            leaf = path.rsplit(".", 1)[-1]
            declared = any(source.replace("[]", "").startswith(path + ".") for source in paths)
            if not path or _loose(leaf) in _DATA_SLOTS or declared or roles.get(path) == "data":
                found.append({"path": path or "$", "empty": not node})
            return
        if isinstance(node, dict):
            for name, child in node.items():
                if _loose(name) not in _METADATA_SLOTS | {"error", "errors"}:
                    walk(child, f"{path}.{name}".lstrip("."))
    walk(value)
    return {"found": bool(found), "empty": bool(found) and all(note["empty"] for note in found), "paths": found}


def select_rows(parsed: Any, selection: RowSelection,
                envelopes: frozenset[int] = frozenset()) -> tuple[Any, list[dict], int]:
    """행을 걸러 (바꾼 응답, 거른 행 전체, 거르기 전 행 수)를 돌려준다. 응답 봉투는 그대로 둔다.

    나란한 행 목록이 여럿이면 모두 행으로 내고, 행마다 온 목록 이름을 ``_list``에 적는다.
    """
    slots = _record_slots(parsed, envelopes)
    if not slots:
        rows = _unwrap_items([row for row in parsed if isinstance(row, dict)
                              and id(row) not in envelopes]) if isinstance(parsed, list) else []
        kept = [selection.project(row) for row in rows if selection.accepts(row)] if selection else rows
        return (kept if selection and isinstance(parsed, list) else parsed), kept, len(rows)
    rows, kept = [], []
    for parent, key in slots:
        found = _slot_rows(parent, key, envelopes)
        if len(slots) > 1:
            found = [{"_list": key, **row} for row in found]
        chosen = [selection.project(row) for row in found if selection.accepts(row)] if selection else found
        if selection:
            parent[key] = chosen
        rows.extend(found)
        kept.extend(chosen)
    return parsed, kept, len(rows)


def _headers_in(data: Any, envelopes: frozenset[int] = frozenset()) -> Iterator[tuple[dict[str, Any], bool]]:
    """결과 코드가 든 dict와 그것이 헤더 자리(head·header·…) 안인지.

    헤더 자리 밖에서는 둘째 단계까지만 본다(해경 ``response.resultCode``). 자료 행과 자료 슬롯 아래는 보지 않는다.
    """
    rows = _row_ids(data, envelopes)

    def walk(node: Any, level: int, header: bool) -> Iterator[tuple[dict[str, Any], bool]]:
        if level > 12:
            return
        if isinstance(node, list):
            for child in node:
                yield from walk(child, level + 1, header)
        elif isinstance(node, dict) and id(node) not in rows:
            if (header or level <= 2) and _code_and_message(node, header)[0] is not None:
                yield node, header
            for key, child in node.items():
                if _loose(key) not in _DATA_SLOTS or _is_metadata(key, child):
                    status = _is_metadata(key, child) or (_loose(key) == "result" and _is_header(child, True))
                    yield from walk(child, level + 1, header or status)

    yield from walk(data, 0, False)


def _code_and_message(header: dict[str, Any], bare: bool) -> tuple[str | None, str]:
    """결과 코드(없으면 None)와 문구. ``code``·``message`` 한 단어는 헤더 자리 안에서만 본다(자료 행의 code 열)."""
    code, messages = None, []
    for key, value in header.items():
        if isinstance(value, (dict, list)):
            continue
        name, text = _loose(key), str(value if value is not None else "").strip()
        if code is None and (name in _CODE_KEYS or (bare and name == "code")):
            code = text
        elif text and (name in _MESSAGE_KEYS or (bare and name == "message")):
            messages.append(text)
    return code, " ".join(messages)


# 같은 코드가 기관마다 뜻이 다르다(해경 40은 정상, B554287 40은 NO DATA FOUND). 그래서 문구를 코드보다 먼저 본다.
# 정상: 0으로만 된 코드(영문 접두 K0·SC000·N0000·INFO-0 포함)·OK·200, 또는 정상·성공·NORMAL·SUCCESS 문구.
_SUCCESS_CODE = re.compile(r"^(?:[A-Z]+[-_]?)?0+$|^(?:OK|200)$", re.IGNORECASE)
_SUCCESS_MESSAGE = re.compile(r"(?<!비)정상|성공|(?<![a-z])(?:NORMAL|SUCCESS|(?:NON?|WITHOUT)[ _-]?ERROR(?![a-z]))", re.IGNORECASE)
# 자료 없음은 실패가 아니라 0건이다. 원래 코드는 provider_result에 남는다.
# 한글은 '조회된·해당하는 데이터가 없다'처럼 결과가 없다는 문구만 본다. '필수 요청 데이터가 없습니다'는 요청 오류다.
_NODATA_MESSAGE = re.compile(
    r"NO[ _]?DATA|NO MORE DATA"
    r"|(?:해당하는|해당|조회된|검색된|조회할|출력할)\s*(?:데이터|자료|결과)[가는]?\s*없"
    r"|조회\s*결과[가는]?\s*없|(?:데이터|자료)[가는]?\s*존재하지\s*않",
    re.IGNORECASE,
)
_NODATA_CODES = frozenset({"03", "3", "K3", "ERR_03", "SC001", "INFO-200", "301", "50", "153"})
# 포털 오류 이름만 되풀이하는 문구(SERVICE ERROR, UNKNOWN_ERROR). 이것 말고는 기관이 적은 사유를 오류에 남긴다.
_PORTAL_NAME_ONLY = re.compile(r"[A-Z_ .]*")


def _verdict(code: str, message: str) -> str:
    if _NODATA_MESSAGE.search(message):
        return "no_data"
    if not code or _SUCCESS_MESSAGE.search(message) or _SUCCESS_CODE.match(code):
        return "ok"
    return "no_data" if code.upper() in _NODATA_CODES else "failed"


def _provider_status(data: Any, envelopes: frozenset[int] = frozenset()) -> tuple[str, dict[str, str]]:
    """응답 헤더의 판정(ok·no_data·failed)과 판정한 헤더의 원래 코드·문구. 실패가 자료 없음보다 앞선다."""
    status, fields = "ok", {}
    for header, bare in _headers_in(data, envelopes):
        code, message = _code_and_message(header, bare)
        verdict = _verdict(code or "", message)
        if verdict == "ok" or verdict == status:
            continue
        names = _CODE_KEYS | _MESSAGE_KEYS | ({"code", "message"} if bare else set())
        status, fields = verdict, {key: str(value) for key, value in header.items() if _loose(key) in names}
        if verdict == "failed":
            break
    if status == "ok" and isinstance(data, dict) and data and {_loose(key) for key in data} <= {"error", "errors"}             and not any(data.values()):
        # 자료 없이 빈 오류 봉투만 왔다({"Error": []}). 0건이 아니라 기관이 사유 없이 거절한 것이다.
        status, fields = "failed", {"message": f"기관이 사유 없는 빈 오류 봉투({next(iter(data))})를 돌려줬습니다."}
    return status, fields


def _provider_error(fields: dict[str, str], gateway: bool) -> str:
    """기관이 본문에 담아 200으로 돌려준 실패의 한국어 사유. 포털 코드표는 게이트웨이 응답에만 쓴다."""
    code, message = _code_and_message(fields, True)
    code = code or ""
    if not code:
        return message or "제공기관이 실패 응답을 돌려줬습니다."
    reason = _PORTAL_REASONS.get(code.zfill(2) if code.isdigit() else code) if gateway else None
    if reason is None:
        return f"제공기관이 결과 코드 {code}를 돌려줬습니다. {message}".strip()
    if message and not _PORTAL_NAME_ONLY.fullmatch(message):
        reason = f"{reason} 기관 문구: {message}"
    return reason
