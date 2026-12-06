"""완료된 문서·청크 결과만 재사용한다. 원문 바이트와 파생 규칙을 함께 결속한다."""
import hashlib
import json
import sqlite3
from pathlib import Path

from ..core import config
from ..core.metadata_store import MetadataStore, encode


QUESTION_COUNTS = ("applied_documents", "stale_documents", "rejected_documents")


def rules_fingerprint(questions):
    # 판정의 간접 의존성·정적 지역표도 포함한다. 관련 없는 catalog 수정은 안전한 전체 계산이다.
    root = Path(__file__).resolve().parents[1]
    paths = [*root.joinpath("catalog").glob("*.py"), *root.joinpath("catalog").glob("*.json"),
             *root.joinpath("indexing/doc2query").glob("*.py"),
             Path(__file__), root / "indexing/index_builder.py", root / "core/config.py",
             root / "core/service_id.py", root / "core/metadata_store.py"]
    digest = hashlib.sha256()
    for path in sorted(set(paths)):
        digest.update(encode(str(path.relative_to(root))).encode("utf-8"))
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    digest.update(encode([config.VECTOR_CHUNK_MAX_CHARS, config.VECTOR_MAX_CHUNKS_PER_DOCUMENT,
                          config.FILE_DATA_SOURCES, config.API_SOURCES]).encode("utf-8"))
    # 같은 세대 id의 질문 파일도 바뀔 수 있다. 선택 완료 후 실제로 읽은 기록에 결속한다.
    digest.update(encode([questions.generation_id, questions.identity]).encode("utf-8"))
    for key, row in sorted(questions.records.items()):
        digest.update(encode([key, row]).encode("utf-8"))
    return digest.hexdigest()


class BuildCache:
    def __init__(self, fingerprint, enabled):
        self.store = None
        if not enabled:
            return
        try:
            manifest = json.loads(config.BUILD_MANIFEST_PATH.read_text(encoding="utf-8"))
            if not manifest.get("built_at") or manifest.get("rules_fingerprint") != fingerprint:
                return
            store = MetadataStore(config.STORAGE_META_PATH)
            try:
                store.scalar("SELECT count(*) FROM build_inputs")
            except Exception:
                store.close()
                raise
            self.store = store
        except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error):
            pass  # 옛 산출물·없는 캐시는 전체 계산으로 복구한다.

    def get(self, path, raw_checksum, source_checksum=None):
        if self.store is None:
            return None
        try:
            row = next(self.store.rows(
                "SELECT d.payload,b.chunks,b.question_counts FROM build_inputs b "
                "JOIN documents d ON d.api_id=b.api_id AND d.source_checksum=b.source_checksum "
                "WHERE b.source_path=? AND (b.raw_checksum=? OR b.source_checksum=?)",
                (str(path), raw_checksum, source_checksum)), None)
            if row:
                metadata, chunks, counts = map(json.loads, row)
                if (isinstance(metadata, dict) and metadata.get("source_path") == str(path)
                        and isinstance(chunks, list) and chunks
                        and all(isinstance(chunk, list) and len(chunk) == 2
                                and all(isinstance(value, str) for value in chunk) for chunk in chunks)
                        and isinstance(counts, list) and len(counts) == len(QUESTION_COUNTS)
                        and all(isinstance(count, int) and count >= 0 for count in counts)):
                    return metadata, chunks, counts
        except (ValueError, KeyError, TypeError, sqlite3.Error):
            pass
        return None

    def close(self):
        if self.store is not None:
            self.store.close()


def input_row(path, raw_checksum, metadata, chunks, counts):
    return (str(path), raw_checksum, metadata["source_checksum"], str(metadata["api_id"]),
            encode(chunks), encode(counts))
