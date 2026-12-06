"""ONNX Runtime + FAISS 기반 검색기.

faiss / onnxruntime은 이 모듈 import 시점이 아니라 실제 로딩 시점에 import한다.
의존성·데이터·모델·인덱스가 없어도 앱은 기동하고, /health가 원인을 진단할 수
있는 오류 문자열을 노출한다.
"""
import re
from contextvars import ContextVar

from ..catalog.source_inventory import build_flat_file_index
from ..core import config, faiss_io
from ..core.metadata_store import MetadataStore
from ..embedding_runtime import OnnxTextEmbedder


_QUERY_CONNECTOR_RE = re.compile(
    r"(?:\s*[,/+\n]\s*|\s+(?:및|또는|하고|그리고)\s+|(?<=[가-힣])(?:와|과)\s+)"
)


def split_query_intents(query: str) -> list[str]:
    """복합 질의를 원문과 하위 의도로 확장한다."""
    normalized = " ".join(str(query or "").split())
    if not normalized:
        return []
    parts = [part.strip() for part in _QUERY_CONNECTOR_RE.split(normalized) if len(part.strip()) >= 2]
    if len(parts) < 2:
        return [normalized]
    return list(dict.fromkeys([normalized, *parts]))


class FAISSRetriever:
    def __init__(self, eager: bool = True) -> None:
        self._index = None
        self._metadata = None
        self._embedder = None
        self._load_error = ""
        # AnyIO copies the request context into each search worker thread.
        self._search_state = ContextVar("vector_search", default=None)
        self._openapi_dir = ""
        self._metadata_path = None
        self._indexed_api_ids: set[str] = set()
        self._available_api_ids: set[str] = set()
        self._index_compatible = False
        self._index_warning = ""
        if eager:
            self._load()

    def _load(self) -> None:
        self._index = None
        self._metadata = None
        self._metadata_path = None
        self._indexed_api_ids = set()
        self._available_api_ids = set()
        self._index_compatible = False
        self._index_warning = ""
        try:
            self._openapi_dir = str(config.APIDATA_ROOT) if config.APIDATA_ROOT.exists() else ""

            # 모델 다운로드 전에 인덱스 존재부터 확인해 원인을 명확히 한다.
            if not config.FAISS_INDEX_PATH.exists():
                raise FileNotFoundError(
                    f"FAISS 인덱스가 없습니다: {config.FAISS_INDEX_PATH.name} — POST /build로 생성하세요"
                )
            metadata_path = config.STORAGE_META_PATH
            if not metadata_path.exists():
                raise FileNotFoundError(
                    f"메타데이터 파일이 없습니다: {metadata_path.name} — POST /build로 생성하세요"
                )

            import faiss

            if self._embedder is None:
                model_path = config.ensure_local_model()
                print(f"[retriever] ONNX 모델 로딩: {model_path}")
                self._embedder = OnnxTextEmbedder(
                    model_path,
                    max_seq_length=config.MODEL_MAX_SEQ_LENGTH,
                )
            print(f"[retriever] 인덱스 로딩: {config.FAISS_INDEX_PATH}")
            # 한글 경로는 faiss가 직접 읽지 못하므로 헬퍼로 읽는다.
            self._index = faiss_io.read_index(config.FAISS_INDEX_PATH)
            self._metadata = MetadataStore(metadata_path)
            count = self._metadata.chunk_count()
            if self._index.ntotal != count:
                raise ValueError(f"FAISS ???? ?? ????? ??? ????: {self._index.ntotal} != {count}")
            self._indexed_api_ids = self._metadata.api_ids()
            if self._metadata.scalar("SELECT count(*) FROM documents WHERE source IS NULL OR source=''"):
                raise ValueError("?? ?????? ?? ??(source)? ????. POST /build? ?? ?????")
            self._available_api_ids = set(build_flat_file_index())
            self._index_compatible = self._indexed_api_ids == self._available_api_ids
            if self._index_compatible:
                self._index_warning = ""
            else:
                missing = len(self._indexed_api_ids - self._available_api_ids)
                unindexed = len(self._available_api_ids - self._indexed_api_ids)
                self._index_warning = (
                    "FAISS 인덱스와 현재 api_storage 원본이 일치하지 않습니다: "
                    f"상세 문서가 없는 인덱스 서비스 {missing}건, "
                    f"인덱스에 없는 현재 서비스 {unindexed}건. "
                    "데이터 수집 완료 후 POST /build로 다시 생성하세요."
                )
            self._metadata_path = metadata_path
            print(
                f"[retriever] 준비 완료. 서비스 {self.service_count()}건 / "
                f"벡터 청크 {self._index.ntotal}건"
            )
            if self._index_warning:
                print(f"[retriever] 경고: {self._index_warning}")
            self._load_error = ""
        except ImportError as exc:
            self._index = None
            self._load_error = f"검색 의존성이 설치되지 않았습니다: {exc.name} (pip install -r backend/requirements.txt)"
            print(f"[retriever] 로딩 실패: {self._load_error}")
        except Exception as exc:
            self._index = None
            self._load_error = str(exc)
            print(f"[retriever] 로딩 실패: {exc}")

    def reload(self) -> None:
        """빌드 완료 후 인덱스·메타데이터만 다시 읽는다. 모델은 재사용."""
        print("[retriever] 인덱스 리로드 중...")
        self._load()

    def collection_count(self) -> int | None:
        return None if self._index is None else self._index.ntotal

    def last_error(self) -> str:
        return (self._search_state.get() or {}).get("error", self._load_error)

    def service_count(self) -> int | None:
        if self._index is None:
            return None
        return len(self._available_api_ids)

    def index_warning(self) -> str:
        return self._index_warning

    def search_diagnostics(self) -> dict:
        return dict(self._search_state.get() or {})

    def diagnostics(self) -> dict:
        """health 응답용 준비 상태 진단."""
        from pathlib import Path

        model_dir = Path(config.LOCAL_MODEL_PATH)
        return {
            "apidata_exists": config.APIDATA_ROOT.exists(),
            "index_exists": config.FAISS_INDEX_PATH.exists(),
            "metadata_exists": config.STORAGE_META_PATH.exists(),
            "vector_metadata_exists": config.STORAGE_META_PATH.exists(),
            "model_max_seq_length": config.MODEL_MAX_SEQ_LENGTH,
            "vector_min_score": config.VECTOR_MIN_SCORE,
            "model_exists": model_dir.exists() and any(model_dir.iterdir()),
            "index_compatible": self._index_compatible,
            "indexed_services": len(self._indexed_api_ids),
            "detail_services": len(self._available_api_ids),
            "stale_index_services": len(self._indexed_api_ids - self._available_api_ids),
            "unindexed_detail_services": len(self._available_api_ids - self._indexed_api_ids),
        }

    def search(self, query: str, top_k: int = 10) -> list[dict]:
        if self._index is None or self._embedder is None:
            self._search_state.set({
                "query_intents": 0,
                "raw_candidates": 0,
                "accepted_services": 0,
                "min_score": config.VECTOR_MIN_SCORE,
            })
            return []
        if not self._index_compatible:
            self._search_state.set({
                "query_intents": 0,
                "raw_candidates": 0,
                "accepted_services": 0,
                "min_score": config.VECTOR_MIN_SCORE,
                "index_compatible": False,
                "reason": self._index_warning,
            })
            return []
        try:
            intents = split_query_intents(query)
            q_vec = self._embedder.encode(intents)
            k = min(
                max(top_k, top_k * config.VECTOR_OVERSAMPLE),
                self._index.ntotal,
            )
            scores, ids = self._index.search(q_vec, k)
            candidates = self._metadata.chunk_batch(
                idx for score_row, id_row in zip(scores, ids) for score, idx in zip(score_row, id_row)
                if 0 <= idx < self._index.ntotal and float(score) >= config.VECTOR_MIN_SCORE
            )
            best_by_service: dict[str, dict] = {}
            matched_intents: dict[str, set[str]] = {}
            raw_candidates = 0
            for intent_index, intent in enumerate(intents):
                for score, idx in zip(scores[intent_index], ids[intent_index]):
                    if idx == -1 or idx >= self._index.ntotal:
                        continue
                    raw_candidates += 1
                    numeric_score = float(score)
                    if numeric_score < config.VECTOR_MIN_SCORE:
                        continue
                    record = candidates[int(idx)]
                    api_id = str(record.get("api_id", "") or "")
                    if not api_id:
                        continue
                    matched_intents.setdefault(api_id, set()).add(intent)
                    current = best_by_service.get(api_id)
                    if current is None or numeric_score > current["score"]:
                        best_by_service[api_id] = {
                            **record,
                            "score": numeric_score,
                            "matched_chunk_type": record.get("chunk_type", "document"),
                        }

            results = sorted(
                best_by_service.values(),
                key=lambda row: row["score"],
                reverse=True,
            )[: max(1, top_k)]
            for result in results:
                result["matched_intents"] = sorted(matched_intents[result["api_id"]])
            self._search_state.set({
                "query_intents": len(intents),
                "raw_candidates": raw_candidates,
                "accepted_services": len(best_by_service),
                "min_score": config.VECTOR_MIN_SCORE,
            })
            return results
        except Exception as exc:
            self._search_state.set({"error": str(exc)})
            return []
