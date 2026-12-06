"""refinery 테스트가 함께 쓰는 문서·설정 도우미."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import duckdb

from refinery_app.config import Settings
from refinery_app.store import Manifest, new_entry, raw_relpath
from refinery_app.targets import FileTarget, targets_from_request


def download(file_id: str, sn: int = 1) -> str:
    return f"https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId={file_id}&fileDetailSn={sn}&insertDataPrcus=N"


def prepare_body(urls, *, delivery: str = "", agency_url: str = "") -> dict:
    """MCP가 Search 상세에서 받아 prepare에 싣는 본문(내려받기 주소·이름·제공형태)."""
    body: dict = {"files": [{"url": url, "name": f"파일 {index}"} for index, url in enumerate(urls)]}
    if delivery:
        body["delivery"] = delivery
    if agency_url:
        body["agency_url"] = agency_url
    return body


def targets_of(api_id: str, urls, **extra) -> list[FileTarget]:
    return targets_from_request(api_id, prepare_body(urls, **extra))


def write_doc(source: Path, api_id: str, urls=(), spec: bool = True) -> Path:
    """crawler fileData_csv 문서의 데이터 계약만 흉내낸다(api_spec.operations[].url·summary)."""
    doc: dict = {"api_id": api_id, "api_type": "fileData_csv"}
    doc["api_spec"] = {
        "spec_version": 1,
        "source": "data.go.kr_file_columns",
        "operations": [
            {"operation_id": f"uddi:{index}", "method": "GET", "path": "", "url": url, "summary": f"파일 {api_id}-{index}"}
            for index, url in enumerate(urls)
        ],
    } if spec else None
    source.mkdir(parents=True, exist_ok=True)
    path = source / f"{api_id}.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


def make_settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        storage_dir=tmp_path / "store",
        source_dir=tmp_path / "docs",
        legacy_dir=tmp_path / "legacy",
        local_csv_dir=tmp_path / "csv",
        request_delay=0.0,
    )
    values.update(overrides)
    return Settings(**values)


def store_raw(settings: Settings, content: bytes, fmt: str = "csv", api_id: str = "15159892", key: str = "FILE_1-1") -> FileTarget:
    """받은 원본 하나를 저장소에 둔다(fetch를 거치지 않는 전처리 테스트용)."""
    relpath = raw_relpath(api_id, key, fmt)
    path = settings.storage_dir / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    target = FileTarget(api_id, key, download(key.rsplit("-", 1)[0]), f"파일 {key}")
    manifest = Manifest.load(settings.storage_dir)
    entry = manifest.entry(key) or new_entry(api_id, target.name, target.url)
    entry.update(origin="fetch", fetched_at="2026-10-12T10:00:00+09:00", bytes=len(content),
                 sha256=hashlib.sha256(content).hexdigest(), format=fmt, fetch_status="ok", raw_path=relpath)
    manifest.put(key, entry)
    manifest.save()
    return target


def read_table(settings: Settings, key: str = "FILE_1-1", index: int = 0):
    """전처리가 쓴 표 하나를 DuckDB로 읽는다: (매니페스트 표 기록, 컬럼 이름, 행, 컬럼 타입)."""
    table = Manifest.load(settings.storage_dir).entry(key)["tables"][index]
    path = str(settings.storage_dir / table["path"]).replace("'", "''")
    con = duckdb.connect()
    try:
        cursor = con.execute(f"SELECT * FROM read_parquet('{path}')")
        names = [column[0] for column in cursor.description]
        rows = cursor.fetchall()
        types = dict(con.execute(f"SELECT column_name, column_type FROM (DESCRIBE SELECT * FROM read_parquet('{path}'))").fetchall())
    finally:
        con.close()
    return table, names, rows, types
