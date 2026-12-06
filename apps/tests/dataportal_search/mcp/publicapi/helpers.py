"""publicapi 테스트가 함께 쓰는 가짜 Search와 문서 모양.

네트워크를 쓰지 않는다. 문서는 Search 상세 계약 모양 그대로 손으로 만들고, HTTP는
``httpx.MockTransport``로만 답한다. SSRF 검사는 실제 ``getaddrinfo``를 타므로 호스트는
숫자 IP만 쓴다(숫자 IP는 DNS 조회 없이 그 자리에서 해석된다).
"""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import urlsplit

import httpx

from dataportal_search.mcp.publicapi import CallLimits, PublicApiCaller

# 공인 IP 리터럴. MockTransport가 가로채므로 실제로 연결되지는 않는다.
PUBLIC_HOST = "8.8.8.8"
PUBLIC_URL = f"https://{PUBLIC_HOST}/B000/Service/getList"
# 공통 서비스키를 확인할 게이트웨이. ``caller()``는 이 호스트의 DNS만 건너뛴다.
GATEWAY_HOST = "apis.data.go.kr"
GATEWAY_URL = f"https://{GATEWAY_HOST}/B000/Service/getList"


class FakeNara:
    """Search 상세(``GET /services/{id}``)만 흉내 내는 상류. 그 밖의 계약은 쓰지 않는다."""

    def __init__(self, detail: dict[str, Any]):
        self.detail_payload = detail
        self.requested: list[str] = []

    async def detail(self, service_id: str) -> dict[str, Any]:
        self.requested.append(service_id)
        return self.detail_payload


def endpoint(
    *,
    method: str = "GET",
    path: str = "/getList",
    url: str = PUBLIC_URL,
    operation_id: str = "getList",
    summary: str = "목록 조회",
) -> dict[str, Any]:
    return {
        "endpoint_id": f"{method} {path}",
        "method": method,
        "path": path,
        "url": url,
        "summary": summary,
        "operation_id": operation_id,
        "tool_spec": None,
    }


def request_field(
    endpoint_id: str,
    name: str,
    *,
    required: bool = False,
    type_: str = "string",
    description: str = "",
) -> dict[str, Any]:
    return {
        "field_id": f"{endpoint_id}:{name}",
        "endpoint_id": endpoint_id,
        "name": name,
        "path": name,
        "role": "request",
        "type": type_,
        "required": required,
        "description": description,
    }


def detail_document(
    endpoints: list[dict[str, Any]], request_fields: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {
        "service_id": "openapi_new:15000001",
        "name": "테스트 서비스",
        "endpoints": endpoints,
        "request_fields": request_fields or [],
        "response_fields": [],
    }


def simple_document(*, key_param: str = "serviceKey") -> dict[str, Any]:
    """필수 인자 하나·선택 인자 하나·서비스키 인자 하나를 가진 게이트웨이 GET 연산 한 개."""
    row = endpoint(url=GATEWAY_URL)
    return detail_document(
        [row],
        [
            request_field(row["endpoint_id"], key_param, required=True, description="인증키"),
            request_field(row["endpoint_id"], "pageNo", required=True, description="페이지 번호"),
            request_field(row["endpoint_id"], "numOfRows", description="한 페이지 결과 수"),
        ],
    )


def transport(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)


def run(coroutine):
    return asyncio.run(coroutine)


def caller(
    handler=None,
    *,
    document=None,
    service_key: str | None = "test-key",
    limits: CallLimits | None = None,
    recorded: list[httpx.Request] | None = None,
) -> PublicApiCaller:
    """가짜 Search 문서와 MockTransport로 만든 조회기. 보낸 요청은 ``recorded``에 쌓인다."""
    seen = recorded if recorded is not None else []

    def default(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    api = PublicApiCaller(
        FakeNara(document or simple_document()),
        service_key,
        http=transport(default if handler is None else wrapped),
        limits=limits,
    )
    real_check = api._require_public_host

    async def check(url: str) -> None:
        # 게이트웨이 이름은 DNS를 타지 않게 통과시킨다. 숫자 IP는 실제 검사를 그대로 탄다.
        if urlsplit(url).hostname != GATEWAY_HOST:
            await real_check(url)

    api._require_public_host = check
    return api


def skip_dns(api: PublicApiCaller) -> PublicApiCaller:
    """호스트 이름 해석을 통째로 건너뛴다. 게이트웨이 밖의 data.go.kr 이름을 쓰는 테스트용."""

    async def no_dns(_url: str) -> None:
        return None

    api._require_public_host = no_dns
    return api


def call(api: PublicApiCaller, params=None, operation_id: str = "getList"):
    values = {"pageNo": "1"} if params is None else params
    return run(api.call("openapi_new:15000001", operation_id, values))


def file_document(url="https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_1&fileDetailSn=1",
                  service_id="fileData_csv:15000593"):
    """내려받기 URL 하나를 GET 연산으로 가진 파일데이터 상세."""
    return {
        "service_id": service_id,
        "endpoints": [
            {
                "endpoint_id": "GET fileDownload",
                "operation_id": "download",
                "method": "GET",
                "path": "",
                "url": url,
                "summary": "CSV 다운로드",
            }
        ],
        "request_fields": [],
        "response_fields": [],
    }


def file_call(api: PublicApiCaller, service_id="fileData_csv:15000593"):
    return run(skip_dns(api).call(service_id, "download", {}))
