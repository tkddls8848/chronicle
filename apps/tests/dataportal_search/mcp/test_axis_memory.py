"""메타 호출 응답에서 센 분류축 수가 값 호출 틀·진단에 쓰이는 부류의 계약 표."""
import pytest

from dataportal_search.mcp import axis_memory
from dataportal_search.mcp.call_diagnostics import diagnose
from dataportal_search.mcp.publicapi import PublicApiResult, operations_from_detail
from tests.dataportal_search.mcp.publicapi.helpers import detail_document, endpoint, request_field

AXES = {"params": [f"objL{n}" for n in range(1, 9)], "axis_field": "OBJ_ID", "code_field": "ITM_ID"}
CARD = {"service_id": "openapi_new:2", "detail_call": {"operation_id": "getITM", "service_id": "openapi_new:1"},
        "data_access": {"axes": AXES}}


@pytest.fixture(autouse=True)
def clean():
    axis_memory._specs.clear()
    axis_memory._tables.clear()


def meta(kinds, ok=True):
    rows = [{"OBJ_ID": kind, "ITM_ID": f"c{n}"} for n, kind in enumerate(kinds)]
    return PublicApiResult("openapi_new:1", "getITM", ok, 200, "application/json", {}, "", False, "", {"rows": len(rows)}, rows=rows)


SENT = {"orgId": "101", "tblId": "DT_1", "format": "json", "pageNo": "1", "numOfRows": "1000"}


def test_axis_count_is_read_from_the_meta_response_and_returned_as_a_structure():
    axis_memory.note_cards([CARD])
    counted = axis_memory.observe(meta(["ITEM", "A", "A", "B", "ITEM", "C"]), SENT, filtered=False)
    assert counted["count"] == 3 and counted["params"] == ["objL1", "objL2", "objL3"]
    assert counted["call_frame"] == {"objL1": "ALL", "objL2": "ALL", "objL3": "ALL"}
    assert "3개" in counted["note"]
    # 항목뿐인 응답(분류 구분 0개)은 센 값이 아니다
    assert axis_memory.observe(meta(["ITEM"]), SENT, filtered=False) is None


@pytest.mark.parametrize("case", ["unknown_operation", "filtered", "column_missing", "failed", "too_many", "no_identity"])
def test_axis_count_is_not_claimed_when_it_cannot_be_trusted(case):
    if case != "unknown_operation":
        axis_memory.note_cards([CARD])
    result, sent, filtered = meta(["ITEM", "A", "B"]), SENT, False
    if case == "filtered":
        filtered = True
    elif case == "column_missing":
        result = PublicApiResult("openapi_new:1", "getITM", True, 200, "application/json", {}, "", False, "", {}, rows=[{"ITM_ID": "x"}])
    elif case == "failed":
        result = meta(["ITEM", "A"], ok=False)
    elif case == "too_many":
        result = meta(["ITEM"] + [f"A{n}" for n in range(9)])
    elif case == "no_identity":
        sent = {"format": "json", "pageNo": "1"}
    assert axis_memory.observe(result, sent, filtered=filtered) is None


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
    axis_memory.observe(meta(["ITEM", "A", "B", "C"]), SENT, filtered=False)
    sent = {"orgId": "101", "tblId": "DT_1", "objL1": "ALL", "itmId": "ALL"}
    found = diagnose(refusal(), sent, operation=operation())
    assert found["cause"] == "axis_param_missing" and found["add_params"] == {"objL2": "ALL", "objL3": "ALL"}
    assert "3개" in found["next"]


def test_axis_gap_keeps_the_one_step_hint_without_a_counted_table():
    axis_memory.note_cards([CARD])
    axis_memory.observe(meta(["ITEM", "A", "B", "C"]), SENT, filtered=False)
    # 반대 사례: 다른 표(tblId가 다름)로 보낸 값 호출은 센 값을 쓰지 않는다
    other = {"orgId": "101", "tblId": "DT_2", "objL1": "ALL"}
    assert diagnose(refusal(), other, operation=operation())["add_params"] == {"objL2": "ALL"}
    # 반대 사례: 센 축 수만큼 이미 보냈으면(거절 원인이 다른 것) 더 얹지 않는다
    full = {"orgId": "101", "tblId": "DT_1", "objL1": "ALL", "objL2": "ALL", "objL3": "ALL"}
    assert diagnose(refusal(), full, operation=operation()).get("add_params") != {"objL2": "ALL", "objL3": "ALL"}
    # 반대 사례: 센 축 수(4)가 이 연산의 묶음 크기(3)보다 크면 쓰지 않고 한 칸 안내로 둔다
    axis_memory.observe(meta(["ITEM", "A", "B", "C", "D"]), {**SENT, "tblId": "DT_3"}, filtered=False)
    found = diagnose(refusal(), {"orgId": "101", "tblId": "DT_3", "objL1": "ALL"}, operation=operation(last=3))
    assert found["add_params"] == {"objL2": "ALL"}
