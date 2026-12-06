import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..core import config
from ..core.metadata_store import ReadDatabase, writer, encode


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    text = re.sub(r"<[^>]+>", " ", str(value))
    text = text.replace("\n", " ").replace("\r", " ")
    return re.sub(r"\s+", " ", text).strip()


def _make_minimal_service(doc: dict[str, Any]) -> dict[str, Any]:
    service_id = f"openapi_new:{doc['id']}"
    return {
        "service_id": service_id,
        "source_portal": "data.go.kr",
        "data_type": "openapi",
        "api_type": "openapi_new",
        "source_object_id": doc["id"],
        "name": doc.get("title", ""),
        "description": doc.get("description", ""),
        "provider_agency_id": f"agency:{doc.get('provider', 'unknown')}",
        "provider_agency_name": doc.get("provider", ""),
        "category": doc.get("category", ""),
        "keywords": [k.strip() for k in doc.get("keywords", "").split(",") if k.strip()],
        "updated_at": "",
        "raw_path": "",
        "refined_path": "",
    }


ASSET_KINDS = ("services", "documents", "endpoints", "fields", "service_tags", "field_mappings", "concepts", "chunks", "tool_specs", "recommender")
ASSET_KEYS = ("service_id", "endpoint_id", "field_id", "concept_id", "chunk_id")


def write_catalog_assets(path, assets):
    conn = writer(path)
    try:
        with conn:
            conn.execute("CREATE TABLE IF NOT EXISTS assets (kind TEXT, ordinal INTEGER, service_id TEXT, endpoint_id TEXT, field_id TEXT, concept_id TEXT, chunk_id TEXT, payload TEXT, PRIMARY KEY(kind,ordinal))")
            for key in ASSET_KEYS:
                conn.execute(f"CREATE INDEX IF NOT EXISTS asset_{key} ON assets(kind,{key},ordinal)")
            for kind, records in assets.items():
                if kind not in ASSET_KINDS:
                    raise ValueError(kind)
                conn.execute("DELETE FROM assets WHERE kind=?", (kind,))
                conn.executemany("INSERT INTO assets VALUES (?,?,?,?,?,?,?,?)", (
                    (kind, i, *(row.get(key) for key in ASSET_KEYS), encode(row)) for i, row in enumerate(records)))
    finally:
        conn.close()


def build_catalog_assets(data_dir=None, output=None):
    """명시적 오프라인 가져오기. 요청 경로에서는 호출하지 않는다."""
    data_dir = Path(data_dir or config.DATA_DIR)
    output = Path(output or config.STORAGE_DIR / "catalog.sqlite3")
    folders = ["02_catalog"] * 4 + ["03_semantic"] * 3 + ["04_output"] * 3
    names = ["services", "documents", "endpoints", "fields", "service_tags", "field_mappings", "concepts",
             "retrieval_chunks", "api_tool_specs", "recommender_catalog"]

    def records(path):
        if path.exists():
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    if line.strip():
                        yield json.loads(line)

    write_catalog_assets(output, {kind: records(data_dir / folder / (name + ".jsonl"))
                                 for kind, folder, name in zip(ASSET_KINDS, folders, names)})
    conn = writer(output)
    try:
        with conn:
            existing = {row[0] for row in conn.execute("SELECT service_id FROM assets WHERE kind='services'")}
            ordinal = conn.execute("SELECT coalesce(max(ordinal)+1,0) FROM assets WHERE kind='services'").fetchone()[0]
            doc_ordinal = conn.execute("SELECT coalesce(max(ordinal)+1,0) FROM assets WHERE kind='documents'").fetchone()[0]
            for row in records(data_dir / "minimal/documents.jsonl"):
                service = _make_minimal_service(row)
                sid = service["service_id"]
                if sid in existing:
                    continue
                document = {"document_id": f"doc:{sid}:overview", "service_id": sid,
                            "title": row.get("title", ""), "body": row.get("text", "")}
                for kind, i, payload in (("services", ordinal, service), ("documents", doc_ordinal, document)):
                    conn.execute("INSERT INTO assets VALUES (?,?,?,?,?,?,?,?)",
                                 (kind, i, *(payload.get(key) for key in ASSET_KEYS), encode(payload)))
                ordinal += 1
                doc_ordinal += 1
    finally:
        conn.close()
    return output


class AssetRows(Sequence):
    def __init__(self, database, kind):
        self.database, self.kind = database, kind

    def __len__(self):
        if not self.database.path.exists():
            return 0
        return self.database.scalar("SELECT count(*) FROM assets WHERE kind=?", (self.kind,))

    def __iter__(self):
        if not self.database.path.exists():
            return
        for (payload,) in self.database.rows("SELECT payload FROM assets WHERE kind=? ORDER BY ordinal", (self.kind,)):
            yield json.loads(payload)

    def __getitem__(self, index):
        row = next(self.database.rows("SELECT payload FROM assets WHERE kind=? AND ordinal=?", (self.kind, index)), None)
        if row is None:
            raise IndexError(index)
        return json.loads(row[0])


class AssetLookup:
    def __init__(self, rows, key, many=False):
        self.rows, self.key, self.many = rows, key, many

    def get(self, value, default=None):
        if not self.rows.database.path.exists():
            return default
        if self.many:
            rows = self.rows.database.rows(f"SELECT payload FROM assets WHERE kind=? AND {self.key}=? ORDER BY ordinal", (self.rows.kind, value))
            found = [json.loads(row[0]) for row in rows]
            return found if found else default
        found = next(self.rows.database.rows(f"SELECT payload FROM assets WHERE kind=? AND {self.key}=? ORDER BY ordinal DESC LIMIT 1", (self.rows.kind, value)), None)
        return json.loads(found[0]) if found else default

    def __contains__(self, value):
        return self.get(value) is not None


class DataRepository:
    def __init__(self) -> None:
        self.reload()

    def reload(self) -> None:
        database = ReadDatabase(config.STORAGE_DIR / "catalog.sqlite3")
        for kind in ASSET_KINDS:
            setattr(self, kind, AssetRows(database, kind))
        for attr, kind, key, many in (
            ("services_by_id", "services", "service_id", False),
            ("documents_by_service", "documents", "service_id", False),
            ("tags_by_service", "service_tags", "service_id", False),
            ("concepts_by_id", "concepts", "concept_id", False),
            ("chunks_by_id", "chunks", "chunk_id", False),
            ("endpoints_by_service", "endpoints", "service_id", True),
            ("fields_by_service", "fields", "service_id", True),
            ("fields_by_endpoint", "fields", "endpoint_id", True),
            ("mappings_by_field", "field_mappings", "field_id", False),
            ("mappings_by_service", "field_mappings", "service_id", True),
            ("chunks_by_service", "chunks", "service_id", True),
            ("tool_specs_by_endpoint", "tool_specs", "endpoint_id", False),
        ):
            setattr(self, attr, AssetLookup(getattr(self, kind), key, many))

    def health(self) -> dict[str, Any]:
        indexable = (self.chunks.database.scalar("SELECT count(*) FROM assets WHERE kind='chunks' AND coalesce(json_type(payload,'$.indexable'),'')!='false'")
                     if self.chunks.database.path.exists() else 0)
        return {"services_total": len(self.services), "documents_total": len(self.documents),
                "endpoints_total": len(self.endpoints), "fields_total": len(self.fields), "chunks_total": len(self.chunks),
                "indexable_chunks_total": indexable}

    def service_exists(self, service_id: str) -> bool:
        return service_id in self.services_by_id


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="선택 카탈로그 오프라인 SQLite 가져오기")
    parser.add_argument("--data-dir", type=Path, default=config.DATA_DIR)
    parser.add_argument("--output", type=Path, default=config.STORAGE_DIR / "catalog.sqlite3")
    args = parser.parse_args()
    print(build_catalog_assets(args.data_dir, args.output))
