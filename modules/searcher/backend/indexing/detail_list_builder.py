"""python -m backend.indexing.detail_list_builder — 목록만 증분 토큰화한다."""
from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
import uuid
from pathlib import Path

from ..catalog.detail_lists import (VERSION, byte_digest, digest, encode, exclusion, failure_reason, load_list, read_checked, check_file, roots)
from ..catalog.enrichment_results import bind, read_all
from ..core import config
from .detail_list_store import IndexedRows, write_rows
from ..search.lexical_retriever import tokenize

TOKEN_VERSION = 2
# 카드 투영(data_access 등 행에서 만드는 칸)이 바뀌면 올린다. 입력이 같아도 색인을 다시 만들게 한다.
CARD_VERSION = 2


def atomic_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # Windows 독자가 짧게 연 파일도 같은 이름의 원자 교체를 막을 수 있다.
        for attempt in range(6):
            try:
                os.replace(temporary, path)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 5:
                    raise
                time.sleep(0.005 * (attempt + 1))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_index(output):
    pointer = json.loads((Path(output) / "current.json").read_bytes())
    manifest = json.loads(read_checked(output, pointer))
    if manifest.get("schema_version") != VERSION or manifest.get("token_version") != TOKEN_VERSION:
        raise ValueError("index_version_changed")
    if manifest.get("storage_version") != 1:
        raise ValueError("index_storage_changed")
    rows = IndexedRows(check_file(output, manifest["rows"]))
    if len(rows) != manifest["row_count"]:
        raise ValueError("index_rows_invalid")
    return manifest, rows


def row_terms(row):
    result = {"title": tokenize(row["title"]) * 3,
            "agency": tokenize(row["provider_agency_name"]),
            "classification": tokenize(" ".join(str(n.get("name", "")) for p in row["classification_paths"] for n in p)),
            "identifiers": tokenize(" ".join(row["identifiers"].values()))}
    if row.get("description"):
        result["description"] = tokenize(row["description"])
    return result


def build(source_root=None, document_root=None, output=None):
    document_root = Path(document_root or config.APIDATA_ROOT)
    source_root = Path(source_root or config.DETAIL_LIST_SOURCE_DIR)
    output = Path(output or config.DETAIL_LIST_STORAGE_DIR)
    output.mkdir(parents=True, exist_ok=True)
    lock = output / ".writer.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise ValueError("index_writer_busy") from None
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(str(os.getpid()))
        previous, old_rows = {}, []
        try:
            previous, old_rows = read_index(output)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        lists, excluded, enrichments = {}, [], {}
        for root in roots(source_root):
            try:
                item = load_list(root, document_root)
                lists[item.key] = item
                enrichments[item.key] = read_all(root)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                excluded.append(exclusion(root, failure_reason(exc)))
        inputs = {key: {"input_hash": item.input_hash, "root": item.root.relative_to(source_root).as_posix(),
                        "parent_hash": item.manifest["parent"]["checksum"],
                        "profile_hash": item.manifest["profile_hash"],
                        "binding_hash": digest({k: v for k, v in item.manifest["profile"].items()
                                                if k not in ("no_data_responses", "partial_publish")})}
                  for key, item in sorted(lists.items())}
        for key, found in enrichments.items():
            if found and key in inputs:
                # 보강 결과가 바뀌면 행은 그대로여도 파생 세대를 다시 만든다. 결과가 없으면 입력은 기존과 같다.
                inputs[key]["enrichment_hash"] = digest({name: value["digest"] for name, value in found.items()})
        signature = digest({"version": VERSION, "tokens": TOKEN_VERSION, "card": CARD_VERSION, "inputs": inputs, "excluded": excluded})
        if previous.get("signature") == signature:
            return {"changed": False, "rows": len(old_rows), "tokenized": 0, "embeddings": 0, "excluded_lists": excluded}
        old = {r["row"]["key"]: r for r in old_rows}
        records, tokenized, coverage = [], 0, {}
        for key, item in sorted(lists.items()):
            current = {row["key"]: row for row in item.rows}
            if item.manifest["coverage"].get("partial") is True:
                old_input = previous.get("inputs", {}).get(key, {})
                if all(old_input.get(n) == inputs[key][n] for n in ("parent_hash", "binding_hash")):
                    quarantined = set(item.manifest.get("quarantined_identity_hashes", []))
                    for cached in old_rows:
                        row = cached["row"]
                        if cached["list_key"] == key and row["key"] not in current and digest(row["item_id"]) not in quarantined:
                            # 부분 스캔의 부재는 삭제 근거가 아니다. 공개된 새 범위만 덧씌운다.
                            current[row["key"]] = {**row, "coverage": {**item.manifest["coverage"], "consistency": item.manifest["consistency"]}}
            if found := bind(current, enrichments.get(key, {})):
                coverage[key] = found
            for row in current.values():
                cached = old.get(row["key"])
                if cached and cached["row"]["row_hash"] == row["row_hash"]:
                    terms = cached["terms"]
                else:
                    terms = row_terms(row)
                    tokenized += 1
                records.append({"list_key": key, "row": row, "terms": terms})
        generation = uuid.uuid4().hex
        target = output / "generations" / generation
        write_rows(target / "rows.sqlite3", records)
        row_path = target / "rows.sqlite3"
        import hashlib
        hasher = hashlib.sha256()
        with row_path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                hasher.update(block)
        manifest = {"schema_version": VERSION, "token_version": TOKEN_VERSION, "storage_version": 1, "generation": generation,
                    "signature": signature, "inputs": inputs, "excluded_lists": excluded, "row_count": len(records),
                    **({"enrichment_coverage": coverage} if coverage else {}),
                    "rows": {"path": f"generations/{generation}/rows.sqlite3", "sha256": "sha256:" + hasher.hexdigest(), "bytes": row_path.stat().st_size}}
        manifest_bytes = encode(manifest)
        atomic_bytes(target / "manifest.json", manifest_bytes)
        atomic_bytes(output / "current.json", encode({"path": f"generations/{generation}/manifest.json",
                                                     "sha256": byte_digest(manifest_bytes)}))
        return {"changed": True, "rows": len(records), "tokenized": tokenized, "embeddings": 0, "excluded_lists": excluded}
    finally:
        lock.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--document-root", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    result = build(args.source_root, args.document_root, args.output)
    print(json.dumps(result, ensure_ascii=False))
    return int(bool(result["excluded_lists"]))


if __name__ == "__main__":
    raise SystemExit(main())
