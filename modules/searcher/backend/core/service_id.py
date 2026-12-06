"""
서비스 ID 계약.

정식 형식은 "{source}:{api_id}" (예: "openapi_new:15000827")이며,
source는 crawler가 문서를 저장한 유형 폴더다. 폴더 이름을 그대로 쓰므로 대소문자까지
같아야 한다("fileData_csv:15000593"은 맞고 "filedata_csv:15000593"은 아니다). 순수 api_id 입력의
정규화는 Search만 담당한다. 다른 프로젝트는 받은 정식 ID를 재해석하지 않고 그대로 전달한다.
"""
import re
from typing import Callable, Optional

from . import config

SUPPORTED_SOURCES = frozenset(config.API_SOURCES)

_CANONICAL_RE = re.compile(r"^(?P<source>[A-Za-z][A-Za-z0-9_]*):(?P<api_id>[A-Za-z0-9][A-Za-z0-9_-]*)$")
_PURE_API_ID_RE = re.compile(r"^\d+$")


class ServiceIdError(ValueError):
    """400으로 매핑되는 서비스 ID 입력 오류."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message


def normalize_service_id(raw: str, source_for: Callable[[str], Optional[str]]) -> str:
    """입력을 정식 service_id로 정규화한다.

    - 정식 형식("{source}:{api_id}")은 source 검증 후 그대로 반환
    - 순수 숫자 api_id는 그 문서를 가진 source를 ``source_for``로 찾아 붙인다.
      어느 유형에도 없으면 ServiceIdError(NOT_FOUND)
    - 지원하지 않는 source prefix → ServiceIdError(UNSUPPORTED_SOURCE)
    - 그 외 형식 → ServiceIdError(INVALID_SERVICE_ID)
    """
    value = (raw or "").strip()
    if not value:
        raise ServiceIdError("INVALID_SERVICE_ID", "service_id is empty")

    if _PURE_API_ID_RE.match(value):
        source = source_for(value)
        if not source:
            raise ServiceIdError("NOT_FOUND", f"no document for api_id: {value}")
        return f"{source}:{value}"

    match = _CANONICAL_RE.match(value)
    if not match:
        raise ServiceIdError(
            "INVALID_SERVICE_ID",
            "service_id must be '{source}:{api_id}' or a numeric api_id",
        )

    source = match.group("source")
    if source not in SUPPORTED_SOURCES:
        raise ServiceIdError("UNSUPPORTED_SOURCE", f"unsupported source prefix: {source}")
    return value


def to_canonical(api_id: str, source: str) -> str:
    """api_id를 정식 service_id 문자열로 만든다."""
    return f"{source}:{api_id}"


def split_service_id(canonical: str) -> tuple[str, str]:
    """정식 service_id를 (source, api_id)로 분해한다. 정규화 이후에만 호출한다."""
    source, _, api_id = canonical.partition(":")
    return source, api_id
