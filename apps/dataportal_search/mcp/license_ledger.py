"""작업 동안 다룬 문서를 모았다가 이용허락범위를 포털 표기 그대로 보고한다.

MCP 서버는 최종 답변을 보지도 쓰지도 못한다. 그래서 어떤 문서를 다뤘는지는 서버가 도구
호출로 모으고, 모델은 답을 쓰기 직전에 `get_license_report`를 불러 그 목록을 받아 붙인다.
보고하면 장부를 비운다. 그 호출이 작업의 끝이다.

이용허락범위 문장은 크롤러가 화면(`info["이용허락범위"]`)과 카탈로그에서 옮겨 둔 원문
(Search 상세의 `license.raw`·`license.raw_catalog`)을 그대로 인용한다. 여기서 해석하지 않는다.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from typing import Any, Callable

NO_LICENSE_TEXT = "포털에 이용허락범위 표기 없음"
CATALOG_LABEL = "카탈로그 표기"
UNREADABLE = "이용허락범위를 읽지 못했습니다. 문서 화면에서 확인하세요."
UNCHECKED = "이용허락범위 미확인. 문서 화면에서 확인하세요."
EMPTY_NOTE = "이번 작업에서 상세·연산·조회로 다룬 문서가 없습니다."


class LicenseLedger:
    """세션마다 다룬 service_id를 처음 다룬 순서대로 모은다."""

    # 모델이 보고를 부르지 않고 끝낸 작업이 다음 작업에 섞이지 않게 한다. 문서마다 마지막으로 다룬
    # 시각에서 잰다. stdio처럼 여러 에이전트가 한 장부를 쓰면 새 작업이 기록해도 남의 옛 문서는 빠진다.
    IDLE_SECONDS = 1800.0

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._books: dict[str, OrderedDict[str, float]] = {}
        self._sources: dict[str, dict[str, list[str]]] = {}

    def record(self, session: str, service_id: str, *, source: str = "") -> None:
        now = self._clock()
        self._drop_idle(now)
        # 이미 있는 문서는 순서를 지키고 시각만 새로 한다.
        self._books.setdefault(session, OrderedDict())[service_id] = now
        if source:
            notices = self._sources.setdefault(session, {}).setdefault(service_id, [])
            if source not in notices:
                notices.append(source)

    def take_sources(self, session: str) -> dict[str, str]:
        self._drop_idle(self._clock())
        return {sid: " / ".join(notices) for sid, notices in self._sources.pop(session, {}).items()}

    def take(self, session: str) -> list[str]:
        self._drop_idle(self._clock())
        self._sources.pop(session, None)
        return list(self._books.pop(session, {}))

    def _drop_idle(self, now: float) -> None:
        for session, book in list(self._books.items()):
            for service_id in [key for key, used_at in book.items() if now - used_at >= self.IDLE_SECONDS]:
                del book[service_id]
                self._sources.get(session, {}).pop(service_id, None)
            if not book:
                del self._books[session]
                self._sources.pop(session, None)


def _text(value: Any) -> str:
    return " ".join(str(value).split()) if isinstance(value, str) else ""


def report_row(service_id: str, detail: dict[str, Any] | None, page_url: str) -> dict[str, Any]:
    """문서 하나의 보고 행. 상세를 읽지 못했으면(None) 그 사실만 적는다."""
    row: dict[str, Any] = {"service_id": service_id, "page_url": page_url}
    if detail is None:
        row["license"] = UNREADABLE
        return row
    row["name"] = _text(detail.get("name"))
    row["provider"] = _text(detail.get("provider_agency_name"))
    stored = detail.get("license") if isinstance(detail.get("license"), dict) else {}
    portal = stored.get("raw") if isinstance(stored.get("raw"), str) and stored["raw"].strip() else ""
    catalog = stored.get("raw_catalog") if isinstance(stored.get("raw_catalog"), str) and stored["raw_catalog"].strip() else ""
    status = _text(stored.get("catalog_status"))
    if status:
        row["catalog_status"] = status
    if status == "absent":
        missing = NO_LICENSE_TEXT
    elif status in {"request_failed", "timeout", "unreadable_body"} or status.startswith("http_"):
        missing = UNREADABLE
    else:
        missing = UNCHECKED
    # 화면 표기가 없고 카탈로그 표기만 있으면 화면 표기로 읽히지 않게 출처를 붙인다.
    row["license"] = portal or (f"{CATALOG_LABEL}: {catalog}" if catalog else missing)
    if portal and catalog and catalog != portal:
        # 「제3자 권리 포함」 경고는 카탈로그 표기에만 있다.
        row["catalog_license"] = catalog
    return row


def render_markdown(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return ""
    lines = ["**이용허락범위** (공공데이터포털 표기 그대로)"]
    for row in rows:
        title = " · ".join(part for part in (row.get("name"), row.get("provider")) if part) or row["service_id"]
        terms = row["license"]
        if row.get("catalog_license"):
            terms += f" / {CATALOG_LABEL}: {row['catalog_license']}"
        link = f" — {row['page_url']}" if row.get("page_url") else ""
        source = f" · 출처 표시: {row['source_notice']}" if row.get("source_notice") else ""
        lines.append(f"- {title} ({row['service_id']}): {terms}{link}{source}")
    return "\n".join(lines)


__all__ = ["EMPTY_NOTE", "LicenseLedger", "NO_LICENSE_TEXT", "UNREADABLE", "render_markdown", "report_row"]
