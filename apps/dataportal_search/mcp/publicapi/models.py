"""공공 API 호출의 제한·결과·오류와 공유 호출 창."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any


class PublicApiError(ValueError):
    """호출 정책·인자 거절. 이동 주소 검사까지 보낸 GET 수도 남긴다."""

    def __init__(self, message: str, *, cause: str = "request"):
        super().__init__(message)
        self.cause = cause
        self.provider_requests = 0
        self.waited_seconds = 0.0
        self.per_second_retries = 0


class MissingServiceKeyError(PublicApiError):
    """기관 오류가 아닌 사용자 서비스키 설정 누락."""


class _ResponseRejected(Exception):
    """받은 응답을 쓸 수 없다는 내부 신호. 밖으로는 ``ok=False``로 나간다."""


@dataclass(frozen=True)
class CallLimits:
    timeout_seconds: float = 15.0
    max_response_bytes: int = 1024 * 1024
    max_file_bytes: int = 4 * 1024 * 1024
    calls_per_minute: int = 30
    max_redirects: int = 3
    max_list_items: int = 50
    max_string_chars: int = 500
    max_preview_chars: int = 2000
    max_depth: int = 12
    max_document_bytes: int = 20 * 1024 * 1024
    max_document_unpacked_bytes: int = 32 * 1024 * 1024
    max_document_entries: int = 2048
    max_document_depth: int = 64
    max_document_chars: int = 2_000_000
    max_document_pages: int = 1000
    document_timeout_seconds: float = 10.0


class CallWindow:
    """여러 조회기가 함께 세는 분당 호출 수."""

    def __init__(self, calls_per_minute: int):
        self.calls_per_minute = calls_per_minute
        self._times: deque[float] = deque()

    def full(self, now: float) -> bool:
        while self._times and now - self._times[0] >= 60.0:
            self._times.popleft()
        return len(self._times) >= self.calls_per_minute

    def add(self, now: float) -> None:
        self._times.append(now)


@dataclass(frozen=True)
class PublicApiResult:
    service_id: str
    operation_id: str
    ok: bool
    status: int
    content_type: str
    data: Any
    preview: str
    truncated: bool
    error: str = ""
    # 자르기 전 전체 응답에서 계산한 요약. 모델이 건수·최댓값을 잘린 미리보기로 세지 않게 한다.
    summary: dict = field(default_factory=dict)
    # 거른 뒤의 전체 행(자르기 전). sweep 집계와 MCP의 제한된 rows 투영에 쓴다.
    rows: list = field(default_factory=list, repr=False)
    # 거르기 전 첫 행의 지문. 쪽 인자를 무시하고 같은 쪽을 다시 주는 API를 이어 받기에서 알아본다.
    page_mark: str = field(default="", repr=False)
    # 쪽·기간을 합칠 때 반올림 전 대기를 더한다. 공개 summary에는 기존 초 단위 표시를 쓴다.
    waited_seconds: float = field(default=0.0, repr=False)
    # fields로 숨긴 명시 단위 열도 통계에서는 보존한다. 공개 rows에는 넣지 않는다.
    summary_rows: list = field(default_factory=list, repr=False)
    observed_fields: tuple[str, ...] = field(default=(), repr=False)
    document_spans: tuple[tuple[int, int, int], ...] = field(default=(), repr=False)
    # 선택 산출물을 이미 받은 응답에 결속한다. 원문·URL·인증값은 담지 않는다.
    source_receipts: tuple[dict, ...] = field(default=(), repr=False)
