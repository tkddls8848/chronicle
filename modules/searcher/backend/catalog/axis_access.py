"""통계표 카드의 자료 조회 틀(data_access)에 분류축 인자 묶음을 알린다.

명세가 번호 붙은 같은 이름의 인자(`x1`, `x2`, ...)를 첫째만 필수, 나머지는 선택으로 적어도 실제로는 표의 분류축
수만큼 모두 필수이고 그보다 많이 보내면 거절하는 연산이 있다. 축 수는 표마다 다르고 수집한 목록에는 없다. 그래서
카드는 그 묶음의 이름과 축 수·코드를 읽을 곳(같은 카드의 메타 호출 응답의 분류 구분·코드 열)만 싣는다.
묶음은 호출 명세의 모양으로만 판정하고, 메타 호출이 그 열을 내는 경우에만 싣는다(축 수를 셀 수 없으면 틀리게 안내한다).
"""
import re

AXIS_FIELD = "OBJ_ID"
CODE_FIELD = "ITM_ID"
MIN_FAMILY = 3
_NUMBERED = re.compile(r"(.*\D)(\d+)")


def axis_family(params):
    """번호순 이름 목록. 첫째 번호(1)만 필수이고 나머지는 선택인 묶음이 3개 이상일 때만 있다. 없으면 []."""
    groups = {}
    for p in params or []:
        match = _NUMBERED.fullmatch(str(p.get("name") or ""))
        if match:
            groups.setdefault(match[1], []).append((int(match[2]), p))
    for stem, found in groups.items():
        found.sort(key=lambda item: item[0])
        numbers = [number for number, _ in found]
        if (len(found) >= MIN_FAMILY and numbers == list(range(1, len(found) + 1))
                and found[0][1].get("required") is True and all(p.get("required") is not True for _, p in found[1:])):
            return [f"{stem}{number}" for number in numbers]
    return []


def axes(data_params, detail_fields):
    """data_access에 더할 `axes`(없으면 None). detail_fields는 메타 호출의 응답 필드 이름 목록이다."""
    family = axis_family(data_params)
    names = {str(f.get("name") or "") for f in detail_fields or []}
    if not family or not {AXIS_FIELD, CODE_FIELD} <= names:
        return None
    return {"params": family, "axis_field": AXIS_FIELD, "code_field": CODE_FIELD}
