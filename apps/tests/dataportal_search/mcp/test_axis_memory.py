"""메타 호출 응답에서 센 분류축 수가 값 호출 틀·진단에 쓰이는 부류의 계약 표."""
import pytest

from dataportal_search.mcp import axis_memory
from dataportal_search.mcp.call_diagnostics import diagnose
from dataportal_search.mcp.publicapi import PublicApiResult, operations_from_detail
from tests.dataportal_search.mcp.publicapi.helpers import detail_document, endpoint, request_field

AXES = {"params": [f"objL{n}" for n in range(1, 9)], "axis_field": "OBJ_ID", "code_field": "ITM_ID"}
CARD = {"service_id": "openapi_new:2",
        "detail_call": {"operation_id": "getITM", "service_id": "openapi_new:1",
                        "params": {"orgId": "101", "tblId": "DT_1", "format": "json"}},
        "data_access": {"axes": AXES}}


@pytest.fixture(autouse=True)
def clean():
    axis_memory._specs.clear()
    axis_memory._tables.clear()


def meta(kinds, ok=True, *, watched=None, **summary):
    """watched: 거르기 전 전체 응답에서 센 열 값(없으면 rows가 거르기 전 전체 행)."""
    rows = [{"OBJ_ID": kind, "ITM_ID": f"c{n}"} for n, kind in enumerate(kinds)]
    summary = {"rows": len(rows), **summary}
    if watched is not None:
        summary["watched_values"] = watched
    return PublicApiResult("openapi_new:1", "getITM", ok, 200, "application/json", {}, "", False, "", summary, rows=rows)


SENT = {"orgId": "101", "tblId": "DT_1", "format": "json", "pageNo": "1", "numOfRows": "1000"}


def test_axis_count_is_read_from_the_meta_response_and_returned_as_a_structure():
    axis_memory.note_cards([CARD])
    counted = axis_memory.observe(meta(["ITEM", "A", "A", "B", "ITEM", "C"]), SENT)
    assert counted["count"] == 3 and counted["params"] == ["objL1", "objL2", "objL3"]
    assert counted["order"] == ["A", "B", "C"]
    assert counted["call_frame"] == {"objL1": "ALL", "objL2": "ALL", "objL3": "ALL"}
    assert "3개" in counted["note"] and "complete" not in counted
    # 항목뿐인 응답(분류 구분 0개)은 센 값이 아니다
    assert axis_memory.observe(meta(["ITEM"]), SENT) is None


def test_axis_count_survives_match_and_column_selection_because_it_is_read_before_selection():
    """재현: match·fields로 행·열을 줄인 메타 호출에도 axes가 붙는다. 센 범위는 거르기 전 전체 응답이다."""
    axis_memory.note_cards([CARD])
    filtered = meta(["ITM_X"], watched=["ITEM", "A", "B", "C"], selection={"match": {"ITM_ID": "c1"}})
    counted = axis_memory.observe(filtered, SENT)
    assert counted["count"] == 3 and counted["order"] == ["A", "B", "C"] and counted["call_frame"]["objL3"] == "ALL"
    # 반대: 거르기 전 값을 못 보면(거른 행뿐이면) 센 값이라 하지 않는다
    assert axis_memory.observe(meta(["A"], selection={"match": {"ITM_ID": "c1"}}), SENT) is None


def test_axis_count_of_a_truncated_response_is_marked_incomplete_and_never_remembered_as_the_table():
    """응답이 쪽으로 잘렸으면 센 범위가 불완전하다. 개수를 단정하지 않고 값 호출 틀·진단에도 쓰지 않는다."""
    axis_memory.note_cards([CARD])
    counted = axis_memory.observe(meta(["ITEM", "A", "B"], unscanned_rows=900), SENT)
    assert counted["complete"] is False and counted["count"] == 2 and counted["order"] == ["A", "B"]
    assert "call_frame" not in counted and "이상" in counted["note"]
    assert axis_memory.required_for(SENT) is None
    # 반대: 끝까지 받았으면 불완전 표시가 없다
    assert "complete" not in axis_memory.observe(meta(["ITEM", "A", "B"]), SENT)


@pytest.mark.parametrize("case", ["unknown_operation", "column_missing", "failed", "too_many", "no_identity"])
def test_axis_count_is_not_claimed_when_it_cannot_be_trusted(case):
    if case != "unknown_operation":
        axis_memory.note_cards([CARD])
    result, sent = meta(["ITEM", "A", "B"]), SENT
    if case == "column_missing":
        result = PublicApiResult("openapi_new:1", "getITM", True, 200, "application/json", {}, "", False, "", {}, rows=[{"ITM_ID": "x"}])
    elif case == "failed":
        result = meta(["ITEM", "A"], ok=False)
    elif case == "too_many":
        result = meta(["ITEM"] + [f"A{n}" for n in range(9)])
    elif case == "no_identity":
        sent = {"format": "json", "pageNo": "1"}
    assert axis_memory.observe(result, sent) is None


def operation(last=8):
    doc = detail_document([endpoint()], [request_field("GET /getList", "orgId", required=True),
                                          request_field("GET /getList", "tblId", required=True),
                                          request_field("GET /getList", "objL1", required=True),
                                          *[request_field("GET /getList", f"objL{n}") for n in range(2, last + 1)]])
    return operations_from_detail(doc)[0]


def refusal():
    return PublicApiResult("openapi_new:1", "getList", False, 200, "application/json", {}, "", False,
                           "필수 요청 인자가 빠졌습니다(NO_MANDATORY_REQUEST_PARAMETERS_ERROR).",
                           {"provider_result": {"resultCode": "11", "resultMsg": "NO_MANDATORY_REQUEST_PARAMETER_ERROR"}})


def test_axis_gap_fills_every_missing_axis_at_once_when_the_table_was_counted():
    axis_memory.note_cards([CARD])
    axis_memory.observe(meta(["ITEM", "A", "B", "C"]), SENT)
    sent = {"orgId": "101", "tblId": "DT_1", "objL1": "ALL", "itmId": "ALL"}
    found = diagnose(refusal(), sent, operation=operation())
    assert found["cause"] == "axis_param_missing" and found["add_params"] == {"objL2": "ALL", "objL3": "ALL"}
    assert "3개" in found["next"]


def test_axis_gap_keeps_the_one_step_hint_without_a_counted_table():
    axis_memory.note_cards([CARD])
    axis_memory.observe(meta(["ITEM", "A", "B", "C"]), SENT)
    # 반대 사례: 다른 표(tblId가 다름)로 보낸 값 호출은 센 값을 쓰지 않는다
    other = {"orgId": "101", "tblId": "DT_2", "objL1": "ALL"}
    assert diagnose(refusal(), other, operation=operation())["add_params"] == {"objL2": "ALL"}
    # 반대 사례: 센 축 수만큼 이미 보냈으면(거절 원인이 다른 것) 더 얹지 않는다
    full = {"orgId": "101", "tblId": "DT_1", "objL1": "ALL", "objL2": "ALL", "objL3": "ALL"}
    assert diagnose(refusal(), full, operation=operation()).get("add_params") != {"objL2": "ALL", "objL3": "ALL"}
    # 반대 사례: 센 축 수(4)가 이 연산의 묶음 크기(3)보다 크면 쓰지 않고 한 칸 안내로 둔다
    axis_memory.observe(meta(["ITEM", "A", "B", "C", "D"]), {**SENT, "tblId": "DT_3"})
    found = diagnose(refusal(), {"orgId": "101", "tblId": "DT_3", "objL1": "ALL"}, operation=operation(last=3))
    assert found["add_params"] == {"objL2": "ALL"}


def invalid():
    return PublicApiResult("openapi_new:1", "getList", False, 200, "application/json", {}, "", False,
                           "기관이 인자를 거절했습니다(INVALID_REQUEST_PARAMETER_ERROR).",
                           {"provider_result": {"resultCode": "10", "resultMsg": "INVALID_REQUEST_PARAMETER_ERROR"}})


def test_invalid_request_on_a_counted_table_carries_the_axis_order_and_the_needed_frame():
    axis_memory.note_cards([CARD])
    axis_memory.observe(meta(["ITEM", "A", "B", "C"]), SENT)
    sent = {"orgId": "101", "tblId": "DT_1", "objL1": "13102", "objL2": "ALL", "itmId": "ALL"}
    found = diagnose(invalid(), sent, operation=operation())
    assert found["cause"] == "request"
    assert found["axes"] == {"count": 3, "order": ["A", "B", "C"], "call_frame": {"objL1": "ALL", "objL2": "ALL", "objL3": "ALL"}}
    assert "objL1=A" in found["next"] and "objL3=C" in found["next"]
    # 반대: 다른 표는 센 순서를 붙이지 않고 필터 없는 메타 호출을 가리킨다
    other = diagnose(invalid(), {**sent, "tblId": "DT_2"}, operation=operation())
    assert "axes" not in other


def test_invalid_request_on_an_uncounted_table_points_to_the_unfiltered_meta_call():
    axis_memory.note_cards([CARD])
    sent = {"orgId": "101", "tblId": "DT_9", "objL1": "13102", "objL2": "ALL", "itmId": "ALL"}
    found = diagnose(invalid(), sent, operation=operation())
    assert found["cause"] == "request" and "axes" not in found
    assert found["next_call"] == {"purpose": "axis_order", "service_id": "openapi_new:1", "operation_id": "getITM",
                                  "params": {"orgId": "101", "tblId": "DT_9", "format": "json"}, "without": ["match", "fields"]}
    assert "match·fields 없이" in found["next"]
    # 반대: 번호 인자 묶음이 없는 연산의 인자 거절에는 붙지 않는다
    plain = diagnose(invalid(), {"orgId": "101", "tblId": "DT_9"}, operation=operation())
    assert "next_call" not in plain and "axes" not in plain
