"""Compare current source content with the document actually used by the index."""

import hashlib
import json
import sqlite3
import threading
from datetime import date, datetime, timedelta, timezone

from ..core import config
from ..core.metadata_store import MetadataStore


def document_checksum(doc: dict) -> str:
    # Hash the parsed input used by indexing, independent of JSON whitespace.
    content = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()


_stores = threading.local()


def indexed_checksum(api_id: str):
    path = config.STORAGE_META_PATH
    if getattr(_stores, "path", None) != path:
        _stores.store = MetadataStore(path)
        _stores.path = path
    return _stores.store.checksum(api_id)


def _index_freshness(service_id: str, doc: dict) -> dict:
    report = {
        "service_id": service_id,
        "status": "unverified",
        "message": "색인 원문 체크섬이 없습니다. 검색 인덱스를 다시 생성하면 최신성을 검증할 수 있습니다.",
        "checksum": document_checksum(doc),
    }
    try:
        manifest = json.loads(config.BUILD_MANIFEST_PATH.read_text(encoding="utf-8"))
        built_at = manifest.get("built_at")
        if not built_at:
            return report
        report["index_built_at"] = built_at
        baseline = indexed_checksum(service_id.partition(":")[2])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error):
        return report
    if baseline:
        same = baseline == report["checksum"]
        report.update(
            status="fresh" if same else "stale",
            message=("현재 원문이 검색 색인에 사용한 원문 체크섬과 일치합니다."
                     if same else "현재 원문이 검색 색인에 사용한 원문과 다릅니다. 검색 인덱스를 다시 생성하세요."),
        )
    return report


def document_freshness(service_id: str, doc: dict) -> dict:
    report = _index_freshness(service_id, doc)
    report["index_status"] = report["status"]
    info = doc.get("info") or {}
    try:
        due = date.fromisoformat(str(info.get("차기 등록 예정일") or "").strip())
    except ValueError:
        return report
    if due < datetime.now(timezone(timedelta(hours=9))).date():
        report.update(status="stale", source_status="overdue",
                      message=f"수집 당시 차기 등록 예정일({due})이 지났습니다. 기관의 갱신 여부는 미확인입니다.")
    return report
