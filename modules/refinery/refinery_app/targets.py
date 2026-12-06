"""받을 파일을 고른다. 출처는 둘이다.

CLI(`select`)는 crawler fileData_csv 문서를 공개 데이터 계약(`api_spec.operations[].url`·`summary`)으로만
읽고 FileTarget으로 좁힌다. crawler를 import하지 않는다. 포털이 오픈API로도 주는 파일데이터(`fileData_api`)는
crawler가 다른 폴더에 두므로 CLI(`select`)는 읽지 않는다. 질의 서버의 요청 본문 준비는 두 유형 모두 받는다.

질의 서버의 `prepare`(`targets_from_request`)는 저장 문서를 읽지 않는다. 사용자 PC에는 그 폴더가 없다.
요청 본문이 실어 온 주소를 `file_key`의 포털 내려받기 주소 규칙으로 검사해 좁힌다.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .store import DOWNLOAD_HOST, DOWNLOAD_PATH, file_key

DOC_TYPE = "fileData_csv"
_API_ID = re.compile(r"^\d{7,8}$")
# 준비 요청이 받는 항목과 한도. 문서 하나의 파일은 많아야 열댓 개라 넉넉히 잡았다.
_REQUEST_KEYS = frozenset({"files", "delivery", "agency_url"})
MAX_REQUEST_FILES = 32
MAX_NAME_CHARS = 200
MAX_URL_CHARS = 2000

REASON_NO_DOCUMENT = "로컬 fileData_csv 문서가 없습니다"
REASON_UNREADABLE = "문서를 읽지 못했습니다"
REASON_NO_SPEC = "받을 파일이 없습니다(api_spec 없음)"
REASON_NO_DOWNLOAD = "포털 내려받기 주소가 없습니다"


class TargetError(ValueError):
    """대상 지정이 계약에 맞지 않는다."""


@dataclass(frozen=True)
class FileTarget:
    api_id: str
    key: str
    url: str
    name: str
    delivery: str = ""
    agency_url: str = ""

    @property
    def service_id(self) -> str:
        return f"{DOC_TYPE}:{self.api_id}"


@dataclass(frozen=True)
class Skip:
    api_id: str
    reason: str


@dataclass
class Selection:
    targets: list[FileTarget] = field(default_factory=list)
    skipped: list[Skip] = field(default_factory=list)


def normalize_api_id(value: str) -> str:
    text = str(value).strip()
    if text.startswith(f"{DOC_TYPE}:"):
        text = text[len(DOC_TYPE) + 1:]
    if not _API_ID.match(text):
        raise TargetError(f"fileData_csv 문서 ID는 7~8자리 숫자입니다: {value!r}")
    return text


def _agency_url(value: object) -> str:
    """제공기관 안내 주소. 읽거나 받지 않고 안내문에만 싣는다. http(s)·인증정보 없음이 아니면 버린다."""
    text = value.strip() if isinstance(value, str) else ""
    if len(text) > MAX_URL_CHARS:
        return ""
    try:
        parts = urlsplit(text)
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
            return ""
    except ValueError:
        return ""
    return text


def targets_from_request(api_id: str, payload: dict[str, Any] | None) -> list[FileTarget]:
    """준비 요청 본문의 내려받기 주소를 FileTarget으로 좁힌다.

    주소는 요청한 쪽(MCP)이 Search 상세에서 받아 보낸 것이라 신뢰하지 않는다. 포털의 파일 내려받기 주소
    (`file_key`가 인정하는 https·www.data.go.kr·443·fileDownload.do)가 아니면 요청 전체를 거절한다.
    기관 사이트 주소는 받을 곳이 아니라 안내문용이다. 본문이 비면 빈 목록이다.
    """
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise TargetError("준비 요청 본문은 객체여야 합니다.")
    extra = sorted(str(key) for key in set(payload) - _REQUEST_KEYS)
    if extra:
        raise TargetError(f"받지 않는 항목입니다: {', '.join(extra)}. files·delivery·agency_url만 지정하세요.")
    delivery = payload.get("delivery") or ""
    if delivery not in ("", "portal", "agency"):
        raise TargetError("delivery는 portal 또는 agency입니다.")
    files = payload.get("files") or []
    if not isinstance(files, list) or len(files) > MAX_REQUEST_FILES:
        raise TargetError(f"files는 {MAX_REQUEST_FILES}개 이하의 목록이어야 합니다.")
    agency_url = _agency_url(payload.get("agency_url"))
    targets: list[FileTarget] = []
    seen: set[str] = set()
    for index, item in enumerate(files):
        if not isinstance(item, dict) or set(item) - {"url", "name"} or not isinstance(item.get("url"), str):
            raise TargetError(f"files[{index}]는 url(문자열)과 선택 name만 가진 객체여야 합니다.")
        url = item["url"]
        try:
            key = file_key(url) if len(url) <= MAX_URL_CHARS else None
        except ValueError:
            key = None
        if key is None:
            raise TargetError(f"files[{index}]는 포털 파일 내려받기 주소(https://{DOWNLOAD_HOST}{DOWNLOAD_PATH})가 아닙니다.")
        if key in seen:
            continue
        seen.add(key)
        name = item.get("name")
        name = name.strip()[:MAX_NAME_CHARS] if isinstance(name, str) else ""
        targets.append(FileTarget(api_id, key, url, name or key, "agency" if delivery == "agency" else "", agency_url))
    return targets


def targets_from_document(api_id: str, doc: dict[str, Any]) -> tuple[list[FileTarget], str | None]:
    spec = doc.get("api_spec")
    if not isinstance(spec, dict):
        return [], REASON_NO_SPEC
    targets: list[FileTarget] = []
    info = doc.get("info") or {}
    if not isinstance(info, dict):
        info = {}
    delivery = "agency" if str(info.get("제공형태", "")).startswith("기관자체에서 다운로드") else ""
    agency_url = _agency_url(info.get("URL"))
    seen: set[str] = set()
    for operation in spec.get("operations") or []:
        if not isinstance(operation, dict) or not isinstance(operation.get("url"), str):
            continue
        key = file_key(operation["url"])
        if key is None or key in seen:
            continue
        seen.add(key)
        summary = operation.get("summary")
        name = summary.strip() if isinstance(summary, str) and summary.strip() else key
        targets.append(FileTarget(api_id, key, operation["url"], name, delivery, agency_url))
    return targets, (None if targets else REASON_NO_DOWNLOAD)


def _read(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def select(
    source_dir: Path,
    *,
    api_ids: tuple[str, ...] = (),
    start: str | None = None,
    end: str | None = None,
    all_docs: bool = False,
) -> Selection:
    """ID 목록·번호 범위·전체 중 하나로 대상을 고른다.

    ID로 직접 고른 문서가 없거나 받을 파일이 없으면 즉시 실패한다.
    범위·전체에서 계약에 맞지 않는 문서는 사유와 함께 건너뛴다. enlister와 같은 규칙이다.
    """
    ranged = start is not None or end is not None
    if sum([bool(api_ids), ranged, all_docs]) != 1:
        raise TargetError("대상은 ID 목록·번호 범위·전체 중 하나만 고릅니다.")
    selection = Selection()
    if api_ids:
        for api_id in dict.fromkeys(normalize_api_id(value) for value in api_ids):
            path = source_dir / f"{api_id}.json"
            if not path.is_file():
                raise TargetError(f"{api_id}: {REASON_NO_DOCUMENT}")
            doc = _read(path)
            if doc is None:
                raise TargetError(f"{api_id}: {REASON_UNREADABLE}")
            targets, reason = targets_from_document(api_id, doc)
            if reason:
                raise TargetError(f"{api_id}: {reason}")
            selection.targets.extend(targets)
        return selection

    low = high = 0
    if ranged:
        if start is None or end is None:
            raise TargetError("범위는 시작·끝 번호를 모두 줍니다.")
        low, high = int(normalize_api_id(start)), int(normalize_api_id(end))
        if low > high:
            raise TargetError("시작 번호가 끝 번호보다 큽니다.")
    paths = [path for path in source_dir.glob("*.json") if _API_ID.match(path.stem)]
    for path in sorted(paths, key=lambda item: int(item.stem)):
        if ranged and not low <= int(path.stem) <= high:
            continue
        doc = _read(path)
        if doc is None:
            selection.skipped.append(Skip(path.stem, REASON_UNREADABLE))
            continue
        targets, reason = targets_from_document(path.stem, doc)
        if reason:
            selection.skipped.append(Skip(path.stem, reason))
        selection.targets.extend(targets)
    return selection
