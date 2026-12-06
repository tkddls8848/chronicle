"""Search 상세 문서를 호출 가능한 GET 연산 목록으로 줄이는 계약."""

from __future__ import annotations

import pytest

from dataportal_search.mcp.publicapi import operations_from_detail
from tests.dataportal_search.mcp.publicapi.helpers import PUBLIC_URL, detail_document, endpoint, request_field


def test_only_get_operations_with_public_urls_are_exposed():
    document = detail_document(
        [
            endpoint(operation_id="getList"),
            endpoint(method="POST", path="/putItem", operation_id="putItem"),
            endpoint(method="unverified", path="/unknown", operation_id="unknown"),
            endpoint(path="/relative", url="", operation_id="relativeOnly"),
            endpoint(path="/ftp", url="ftp://8.8.8.8/data", operation_id="ftpOnly"),
        ]
    )

    operations = operations_from_detail(document)

    assert [row.operation_id for row in operations] == ["getList"]
    assert operations[0].method == "GET"
    assert operations[0].url == PUBLIC_URL


def test_absolute_path_is_not_used_when_the_document_has_no_search_url():
    """절대 path가 있어도 Search가 별도 ``url``을 주지 않으면 호출하지 않는다."""
    absolute = "https://8.8.8.8/openapi/call.do"
    document = detail_document([endpoint(path=absolute, url="", operation_id="callDo")])

    operations = operations_from_detail(document)

    assert operations == []


@pytest.mark.parametrize("url,common", [(PUBLIC_URL, False), ("https://api.odcloud.kr/api/list", True)])
def test_key_param_on_another_host_is_the_agency_key(url, common):
    """공통 키 수신처와 나머지 기관의 키 자리를 구분한다."""
    row = endpoint(url=url)
    document = detail_document(
        [row],
        [
            request_field(row["endpoint_id"], "serviceKey", required=True),
            request_field(row["endpoint_id"], "pageNo", required=True),
        ],
    )

    operation = operations_from_detail(document)[0]

    assert operation.key_param == ("serviceKey" if common else None)
    assert operation.agency_key_param == (None if common else "serviceKey")
    assert [param["name"] for param in operation.params] == ["pageNo"]


def unverified_detail(url: str) -> dict:
    """방식을 밝히지 않은(포털 화면·표준데이터) 연산 하나. 키 자리 행이 없다."""
    path = "/" + url.split("/", 3)[3]
    return {
        "endpoints": [{"endpoint_id": f"UNVERIFIED {path}", "method": "UNVERIFIED", "path": path, "url": url}],
        "request_fields": [],
    }


@pytest.mark.parametrize("host,method,callable_", [
    ("example.go.kr", "UNVERIFIED", False), ("api.odcloud.kr", "UNVERIFIED", False),
    ("api.odcloud.kr", "POST", False), ("apis.data.go.kr", "UNVERIFIED", True),
])
def test_unverified_method_off_the_gateway_is_not_callable(host, method, callable_):
    doc = unverified_detail(f"https://{host}/x/getA")
    doc["endpoints"][0]["method"] = method
    assert bool(operations_from_detail(doc)) is callable_


@pytest.mark.parametrize("host,key,page", [
    ("api.odcloud.kr", None, None), ("apis.data.go.kr", "serviceKey", "pageNo"),
])
def test_only_gateway_has_missing_key_and_paging_fallback(host, key, page):
    from dataportal_search.mcp.publicapi.spec import gateway_common_params
    op = operations_from_detail(detail_document([endpoint(url=f"https://{host}/list")]))[0]
    assert op.key_param == key and op.agency_key_param is None
    assert op.paging.page == page
    assert bool(gateway_common_params(op.url, [])) is bool(page)


@pytest.mark.parametrize("url", [PUBLIC_URL, "https://api.odcloud.kr/api/list"])
def test_operations_that_change_agency_data_are_not_exposed(url):
    # 소상공인 상가정보의 reqStoreModify(상가업소정보 변경요청)는 게이트웨이 GET이어도 조회가 아니다.
    document = detail_document([
        endpoint(url=url, path="/storeListInDong", operation_id="storeListInDong"),
        endpoint(url=url, path="/reqStoreModify", operation_id="reqStoreModify"),
        endpoint(url=url, path="/member/v1/join_member", operation_id="getjoin_member"),
        endpoint(url=url, path="/member/v1/withdrawal_member", operation_id="getwithdrawal_member"),
        endpoint(url=url, path="/member/v1/dormancy_member", operation_id="getdormancy_member"),
        endpoint(url=url, path="/getUpdateHistory", operation_id="getUpdateHistory"),
    ])

    assert [row.operation_id for row in operations_from_detail(document)] == ["storeListInDong", "getUpdateHistory"]
