"""분류축 묶음 표의 축 수를 메타 호출 응답에서 세어 두고 값 호출 틀·진단에 쓴다.

수집 자료에는 표별 축 수가 없고 같은 카드의 메타 호출 응답(분류 구분 열)이 안다. 검색 결과 카드의 `axes`(묶음 이름·분류 구분
열·코드 열)를 메타 호출(연산)에 묶어 기억하고, 그 연산 응답이 오면 분류 구분의 종류 수를 센다. 센 결과는 응답 요약에 구조로
돌려주고(`summary.axes`), 같은 표의 값 호출이 축 인자 부족으로 거절되면 진단이 부족한 축을 한 번에 채운다.
프로세스 안에서만 기억하며 못 세면 아무것도 하지 않는다(현행 안내 그대로).
"""
from __future__ import annotations

from collections import OrderedDict
from typing import Any

# 분류 구분 열에서 분류축이 아니라 항목(값 열의 구분)을 뜻하는 값.
_ITEM_VALUE = "ITEM"
_MAX_SPECS = 64
_MAX_TABLES = 256
_specs: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
# 메타 호출(서비스·연산)의 카드 인자. 값을 비운 칸도 이름은 남아 표를 가리키는 인자를 알려 준다.
_metas: dict[tuple[str, str], dict[str, str]] = {}
_tables: OrderedDict[tuple[tuple[str, str], ...], dict[str, list[str]]] = OrderedDict()
# 이 요약 칸 중 하나라도 있으면 전체 응답을 다 받지 못한 것이다.
_INCOMPLETE_KEYS = ("unscanned_rows", "more_possible", "stopped", "scan_diagnosis", "partial_file", "sample_preview")


def _identity(sent: dict[str, Any] | None) -> tuple[tuple[str, str], ...]:
    """보낸 인자에서 표를 가리키는 것만(쪽·형식 인자 말고). 이름순."""
    from .publicapi.spec import is_control_param

    return tuple(sorted((str(k), str(v).strip()) for k, v in (sent or {}).items()
                        if str(v).strip() and not is_control_param(str(k)) and str(k).lower() != "format"))


def note_cards(items: list[dict[str, Any]] | None) -> None:
    """검색 결과 카드의 axes를 그 카드 메타 호출(서비스·연산)에 묶어 기억한다."""
    for card in items or []:
        axes = (card.get("data_access") or {}).get("axes")
        call = card.get("detail_call") or {}
        sid, op = call.get("service_id") or card.get("service_id"), call.get("operation_id")
        names = axes.get("params") if isinstance(axes, dict) else None
        if sid and op and isinstance(names, list) and names:
            _specs[(str(sid), str(op))] = axes
            _specs.move_to_end((str(sid), str(op)))
            if isinstance(call.get("params"), dict):
                _metas[(str(sid), str(op))] = {str(k): str(v) for k, v in call["params"].items()}
    while len(_specs) > _MAX_SPECS:
        _metas.pop(_specs.popitem(last=False)[0], None)


def watch_field(service_id: str, operation_id: str) -> str:
    """이 메타 호출의 응답에서 거르기 전에 첫 출현 순서를 세어야 할 분류 구분 열 이름. 모르면 빈 문자열."""
    axes = _specs.get((str(service_id), str(operation_id)))
    return str(axes["axis_field"]) if axes else ""


def observe(result: Any, sent: dict[str, Any] | None) -> dict[str, Any] | None:
    """메타 호출 응답이면 축 수를 세어 기억하고 응답 요약에 실을 `axes`를 돌려준다. 아니면 None.

    센 대상은 행 선택(match·fields) 전의 전체 응답이다(요약의 `watched_values`). 그것을 못 얻었고 행을 골랐으면 센 값을 믿을 수
    없어 쓰지 않는다. 쪽이 잘려 일부만 받았으면 개수를 단정하지 않고 `complete: False`로 알린다(표로 기억하지 않는다).
    """
    axes = _specs.get((str(getattr(result, "service_id", "")), str(getattr(result, "operation_id", ""))))
    if not axes or not getattr(result, "ok", False):
        return None
    summary = getattr(result, "summary", None) or {}
    values = summary.get("watched_values")
    if values is None:
        if summary.get("selection"):
            return None
        field = axes["axis_field"]
        values = []
        for row in getattr(result, "rows", None) or []:
            if not isinstance(row, dict) or field not in row:
                return None
            values.append(str(row[field]).strip())
    seen: list[str] = []
    for value in values:
        if value and value.upper() != _ITEM_VALUE and value not in seen:
            seen.append(value)
    params = list(axes["params"])
    identity = _identity(sent)
    if not seen or len(seen) > len(params) or not identity:
        return None
    used = params[:len(seen)]
    if any(summary.get(key) for key in _INCOMPLETE_KEYS):
        return {"count": len(seen), "complete": False, "params": used, "order": seen,
                "note": f"받은 범위까지만 센 값이라 분류축은 {len(seen)}개 이상입니다. 순서는 처음 나온 대로 {used[0]}부터입니다."
                        " 나머지 쪽까지 받아야 개수를 알 수 있어 값 호출 틀은 주지 않습니다."}
    _tables[identity] = {"params": used, "order": seen}
    _tables.move_to_end(identity)
    while len(_tables) > _MAX_TABLES:
        _tables.popitem(last=False)
    first, last = params[0], used[-1]
    return {"count": len(seen), "params": used, "order": seen, "call_frame": {name: "ALL" for name in used},
            "note": f"이 표의 값 호출에는 분류축 인자 {len(seen)}개({first}~{last})를 모두 보냅니다. 코드를 모르면 ALL입니다."
                    f" {first}부터 order의 순서대로 축이 대응합니다. 이보다 적거나 많으면 기관이 거절합니다."}


def table_for(sent: dict[str, Any] | None) -> dict[str, list[str]] | None:
    """이 값 호출이 가리키는 표에서 이미 센 축 {params(번호순), order(분류 구분 값, 같은 순서)}. 가리키지 않으면 None."""
    given = dict(_identity(sent))
    for identity, found in reversed(_tables.items()):
        if identity and all(given.get(name) == value for name, value in identity):
            return found
    return None


def required_for(sent: dict[str, Any] | None) -> list[str] | None:
    """이 값 호출이 가리키는 표에서 이미 센 축 인자 이름(번호순). 보낸 인자가 그 표를 가리키지 않으면 None."""
    found = table_for(sent)
    return found["params"] if found else None


def meta_call_for(service_id: str, sent: dict[str, Any] | None) -> dict[str, Any] | None:
    """같은 서비스의 메타 호출(필터 없이 부르면 축 순서를 알 수 있다)을 표를 가리키는 보낸 인자로 채운 틀. 모르면 None."""
    for (sid, op), params in reversed(_metas.items()):
        if sid == str(service_id) and (sid, op) in _specs:
            given = {str(k): str(v).strip() for k, v in (sent or {}).items() if str(v).strip()}
            filled = {name: given.get(name) or value for name, value in params.items()}
            return {"purpose": "axis_order", "service_id": sid, "operation_id": op, "params": filled,
                    "without": ["match", "fields"]}
    return None
