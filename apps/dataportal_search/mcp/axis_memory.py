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
_tables: OrderedDict[tuple[tuple[str, str], ...], list[str]] = OrderedDict()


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
    while len(_specs) > _MAX_SPECS:
        _specs.popitem(last=False)


def observe(result: Any, sent: dict[str, Any] | None, *, filtered: bool) -> dict[str, Any] | None:
    """메타 호출 응답이면 축 수를 세어 기억하고 응답 요약에 실을 `axes`를 돌려준다. 아니면 None.

    행을 고르거나(match) 열을 줄여 분류 구분 열이 빠졌으면 센 값을 믿을 수 없어 쓰지 않는다.
    """
    axes = _specs.get((str(getattr(result, "service_id", "")), str(getattr(result, "operation_id", ""))))
    if not axes or filtered or not getattr(result, "ok", False):
        return None
    field = axes["axis_field"]
    seen: list[str] = []
    for row in getattr(result, "rows", None) or []:
        if not isinstance(row, dict) or field not in row:
            return None
        value = str(row[field]).strip()
        if value and value.upper() != _ITEM_VALUE and value not in seen:
            seen.append(value)
    params = list(axes["params"])
    identity = _identity(sent)
    if not seen or len(seen) > len(params) or not identity:
        return None
    _tables[identity] = params[:len(seen)]
    _tables.move_to_end(identity)
    while len(_tables) > _MAX_TABLES:
        _tables.popitem(last=False)
    first, last = params[0], params[len(seen) - 1]
    return {"count": len(seen), "params": params[:len(seen)], "call_frame": {name: "ALL" for name in params[:len(seen)]},
            "note": f"이 표의 값 호출에는 분류축 인자 {len(seen)}개({first}~{last})를 모두 보냅니다. 코드를 모르면 ALL입니다."
                    " 이보다 적거나 많으면 기관이 거절합니다."}


def required_for(sent: dict[str, Any] | None) -> list[str] | None:
    """이 값 호출이 가리키는 표에서 이미 센 축 인자 이름(번호순). 보낸 인자가 그 표를 가리키지 않으면 None."""
    given = dict(_identity(sent))
    for identity, params in reversed(_tables.items()):
        if identity and all(given.get(name) == value for name, value in identity):
            return params
    return None
