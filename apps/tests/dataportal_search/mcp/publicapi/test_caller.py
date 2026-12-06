"""호출 경계: 인자 검증, 주소 검증, 크기 제한, 응답 해석, 키 비노출."""

from __future__ import annotations

import json

import httpx
import pytest

from dataportal_search.mcp.publicapi import CallLimits, PublicApiError
from tests.dataportal_search.mcp.publicapi.helpers import PUBLIC_URL, call, caller, detail_document, endpoint, file_call, file_document, request_field, run, simple_document


# ── 호출 전 거절 ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("params,send_without,error", [
    ({}, None, "필수 인자"),
    ({"pageNo": "1", "area": " "}, ["area"], None),
    ({"area": "alpha"}, ["pageNo"], None),
    ({}, ["area"], "pageNo"),
    ({"pageNo": "1"}, ["outside"], "send_without"),
    ({"pageNo": "1"}, ["numOfRows"], "send_without"),
    ({"pageNo": "1", "area": "alpha"}, ["area"], "send_without"),
    ({"pageNo": "1"}, ["serviceKey"], "send_without"),
    ({"pageNo": "1"}, ["crtfcKey"], "send_without"),
    ({"pageNo": "1", "period": "20260230"}, ["area"], "달력"),
])
def test_missing_required_param_is_refused_before_any_request(params, send_without, error):
    seen: list[httpx.Request] = []
    doc = simple_document()
    doc["request_fields"].extend([request_field("GET /getList", "area", required=True),
                                  request_field("GET /getList", "period")])
    doc["request_fields"][-1]["semantic"] = {"kind": "period", "format": "YYYYMMDD"}
    if send_without == ["crtfcKey"]:
        doc["endpoints"][0]["url"] = PUBLIC_URL
        doc["request_fields"].append(request_field("GET /getList", "crtfcKey", required=True))
    api = caller(recorded=seen, document=doc)
    api._agency_key_resolver = lambda host, param: "test-agency-key"
    args = {"send_without": send_without} if send_without is not None else {}
    if error:
        with pytest.raises(PublicApiError, match=error) as refused:
            run(api.call(doc["service_id"], "getList", params, **args))
        assert seen == []
        if send_without is None:
            assert "send_without" in str(refused.value)
    else:
        assert run(api.call(doc["service_id"], "getList", params, **args)).ok
        assert len(seen) == 1 and all(name not in seen[0].url.params for name in send_without)
        assert seen[0].url.params["serviceKey"] == "test-key"


def test_client_cannot_name_an_operation_outside_the_document():
    seen: list[httpx.Request] = []
    api = caller(recorded=seen)

    with pytest.raises(PublicApiError, match="호출 가능한 GET 연산이 아닙니다"):
        call(api, operation_id="https://evil.example/x")

    assert seen == []


@pytest.mark.parametrize("host", ["127.0.0.1", "10.0.0.7", "169.254.169.254", "[::1]"])
def test_private_and_loopback_hosts_are_refused(host):
    seen: list[httpx.Request] = []
    document = detail_document(
        [endpoint(url=f"http://{host}/internal/getList")],
        [request_field("GET /getList", "pageNo", required=True)],
    )
    api = caller(document=document, recorded=seen)

    with pytest.raises(PublicApiError, match="사설·루프백·링크로컬·예약 주소"):
        call(api)

    assert seen == []


# ── 서비스키 ─────────────────────────────────────────────────────────────────


def test_encoded_key_is_sent_verbatim_instead_of_double_encoded():
    seen: list[httpx.Request] = []
    api = caller(service_key="AbC%2Fxyz%2B%3D", recorded=seen)

    assert call(api).ok

    query = seen[0].url.query.decode()
    assert "serviceKey=AbC%2Fxyz%2B%3D" in query
    assert "%25" not in query
    assert seen[0].url.params["serviceKey"] == "AbC/xyz+="


def test_decoded_key_is_encoded_exactly_once():
    seen: list[httpx.Request] = []
    api = caller(service_key="AbC/xyz+=", recorded=seen)

    assert call(api).ok

    assert seen[0].url.params["serviceKey"] == "AbC/xyz+="
    assert "AbC/xyz+=" not in seen[0].url.query.decode()


def test_operation_without_a_key_param_is_called_without_a_key():
    seen: list[httpx.Request] = []
    document = detail_document(
        [endpoint()], [request_field("GET /getList", "pageNo", required=True)]
    )
    api = caller(document=document, service_key=None, recorded=seen)

    assert call(api).ok
    assert "serviceKey" not in seen[0].url.query.decode()


@pytest.mark.parametrize("name", ["crtfcKey", "apiKey", "serviceKey", "KEY"])
def test_non_gateway_host_never_receives_the_portal_key(name):
    """기관 호스트의 키 자리는 그 기관의 키다. data.go.kr 키를 넣어 보내지 않는다."""
    seen: list[httpx.Request] = []
    row = endpoint(url=PUBLIC_URL)
    document = detail_document(
        [row],
        [
            request_field(row["endpoint_id"], name, required=True),
            request_field(row["endpoint_id"], "pageNo", required=True),
        ],
    )
    api = caller(document=document, service_key="SECRET-PORTAL-KEY", recorded=seen)

    with pytest.raises(PublicApiError, match="기관") as refused:
        call(api)

    assert seen == []
    assert "SECRET-PORTAL-KEY" not in str(refused.value)


def test_missing_key_refuses_an_operation_that_needs_one():
    api = caller(service_key=None)

    with pytest.raises(PublicApiError, match="서비스키가 설정되지 않아"):
        call(api)


def test_the_key_never_reaches_results_errors_or_repr():
    secret = "SECRET-KEY-VALUE"

    def handler(request: httpx.Request) -> httpx.Response:
        # 포털이 본문으로 키를 되비추는 응답을 흉내 낸다.
        return httpx.Response(200, json={"echo": secret, "url": str(request.url)})

    api = caller(handler, service_key=secret)
    result = call(api)

    assert secret not in json.dumps(result.data, ensure_ascii=False)
    assert result.data["echo"] == "***"
    assert secret not in result.preview
    assert secret not in repr(api) and secret not in str(api)

    with pytest.raises(PublicApiError) as refused:
        call(api, params={"pageNo": "1", "callback": "x"})
    assert secret not in str(refused.value)


def test_transport_failure_error_hides_the_key():
    secret = "SECRET-KEY-VALUE"

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"연결 실패: {request.url}")

    result = call(caller(handler, service_key=secret))

    assert result.ok is False
    assert secret not in result.error and "***" in result.error


# ── 응답 해석 ────────────────────────────────────────────────────────────────


def test_xml_with_a_dtd_or_entity_declaration_is_refused():
    body = '<!DOCTYPE foo [<!ENTITY x SYSTEM "file:///etc/passwd">]><response>&x;</response>'
    handler = lambda request: httpx.Response(200, text=body, headers={"content-type": "text/xml"})

    result = call(caller(handler))

    assert result.ok is False
    assert "DTD" in result.error


def test_oversized_response_stops_at_the_byte_limit():
    handler = lambda request: httpx.Response(200, content=b"x" * 5000, headers={"content-type": "text/plain"})

    result = call(caller(handler, limits=CallLimits(max_response_bytes=1000)))

    assert result.ok is False
    assert "제한을 넘어" in result.error
    assert result.data is None


# ── 리다이렉트 ───────────────────────────────────────────────────────────────


def test_redirect_into_a_private_host_is_refused():
    handler = lambda request: httpx.Response(302, headers={"location": "http://127.0.0.1:9000/internal"})

    with pytest.raises(PublicApiError, match="사설·루프백"):
        call(caller(handler, document=detail_document([endpoint()])), params={})


def test_redirects_stop_after_three_hops():
    seen: list[httpx.Request] = []
    handler = lambda request: httpx.Response(302, headers={"location": "/again"})

    result = call(caller(handler, recorded=seen))

    assert result.ok is False
    assert "리다이렉트가 3회를 넘어" in result.error
    assert len(seen) == 4


@pytest.mark.parametrize(
    "url",
    [
        "https://www.data.go.kr/cmm/cmm/another.do?atchFileId=FILE_1",
        "https://files.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_1",
        "https://example.com/cmm/cmm/fileDownload.do?atchFileId=FILE_1",
    ],
)
@pytest.mark.parametrize("service_id", ["fileData_api:15000593", "fileData_csv:15000593"])
def test_file_data_refuses_other_hosts_and_paths(url, service_id):
    seen: list[httpx.Request] = []
    api = caller(document=file_document(url, service_id), service_key=None, recorded=seen)

    with pytest.raises(PublicApiError):
        file_call(api, service_id)

    assert seen == []
