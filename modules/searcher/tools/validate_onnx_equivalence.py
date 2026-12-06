"""torch 기준과 ONNX Runtime 이식의 벡터·API 순위 동등성을 검증한다."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np


SEARCH_ROOT = Path(__file__).resolve().parents[1]
if str(SEARCH_ROOT) not in sys.path:
    sys.path.insert(0, str(SEARCH_ROOT))

from backend.core import config
from backend.embedding_runtime import OnnxTextEmbedder
from backend.indexing.index_builder import _build_search_chunks
from backend.search.faiss_retriever import FAISSRetriever


QUERIES = (
    "미세먼지",
    "대기오염 측정소",
    "버스 노선",
    "날씨 예보",
    "주차장",
    "도서관 장서",
    "부동산 실거래가",
    "의약품 정보",
    "전기차 충전소",
    "산불 위험",
)


class TorchReferenceEmbedder:
    """동등성 검증에서만 쓰는 기존 SentenceTransformer 기준기."""

    def __init__(self, model_dir: str | Path, *, revision: str) -> None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:  # pragma: no cover - 개발 환경 의존
            raise RuntimeError(
                "tools/requirements-onnx-export.txt를 설치한 환경에서 실행하세요."
            ) from exc
        model_value = str(model_dir)
        model_kwargs = {"device": "cpu"}
        if not Path(model_value).exists():
            model_kwargs["revision"] = revision
        self._model = SentenceTransformer(model_value, **model_kwargs)
        self._model.max_seq_length = config.MODEL_MAX_SEQ_LENGTH

    def encode(self, texts) -> np.ndarray:
        return self._model.encode(
            list(texts),
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        ).astype(np.float32)


def corpus_texts(limit: int) -> list[str]:
    texts: list[str] = []
    for path in sorted(config.APIDATA_DIR.glob("**/*.json")):
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        texts.extend(text for _kind, text in _build_search_chunks(document))
        if len(texts) >= limit:
            return texts[:limit]
    raise RuntimeError(f"동등성 검증 문장이 부족합니다: {len(texts)} < {limit}")


def encode_in_batches(embedder, texts: list[str], batch_size: int) -> np.ndarray:
    batches = [
        embedder.encode(texts[start : start + batch_size])
        for start in range(0, len(texts), batch_size)
    ]
    return np.vstack(batches)


def loaded_retriever(embedder) -> FAISSRetriever:
    retriever = FAISSRetriever(eager=False)
    retriever._embedder = embedder
    retriever._load()
    if retriever.collection_count() is None:
        raise RuntimeError(retriever.last_error())
    if retriever.index_warning():
        raise RuntimeError(retriever.index_warning())
    return retriever


def api_rankings(torch_embedder, onnx_embedder) -> dict[str, list[str]]:
    from fastapi.testclient import TestClient

    from backend import main as search_app

    torch_retriever = loaded_retriever(torch_embedder)
    onnx_retriever = loaded_retriever(onnx_embedder)
    original = search_app.retriever
    client = TestClient(search_app.app)
    results: dict[str, list[str]] = {}
    try:
        for query in QUERIES:
            search_app.retriever = torch_retriever
            torch_response = client.post(
                "/search", json={"query": query, "top_k": 20, "use_vector": True}
            )
            torch_response.raise_for_status()
            torch_ids = [row["service_id"] for row in torch_response.json()["results"]]

            search_app.retriever = onnx_retriever
            onnx_response = client.post(
                "/search", json={"query": query, "top_k": 20, "use_vector": True}
            )
            onnx_response.raise_for_status()
            onnx_ids = [row["service_id"] for row in onnx_response.json()["results"]]
            if onnx_ids != torch_ids:
                raise AssertionError(
                    f"top-20 순서가 다릅니다: {query}\n"
                    f"torch={torch_ids}\nonnx={onnx_ids}"
                )
            results[query] = onnx_ids
    finally:
        search_app.retriever = original
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sentences", type=int, default=500)
    parser.add_argument("--batch-size", type=int, default=config.EMBEDDING_BATCH_SIZE)
    parser.add_argument(
        "--torch-model",
        default=config.HF_MODEL_ID,
        help="SentenceTransformer 기준 model ID 또는 directory",
    )
    parser.add_argument(
        "--onnx-model-dir",
        type=Path,
        default=None,
        help="검증할 ONNX model directory (기본: runtime model directory)",
    )
    parser.add_argument("--torch-revision", default=config.HF_MODEL_REVISION)
    arguments = parser.parse_args()

    runtime_model_path = Path(config.ensure_local_model())
    onnx_model_path = arguments.onnx_model_dir or runtime_model_path
    torch_embedder = TorchReferenceEmbedder(
        arguments.torch_model,
        revision=arguments.torch_revision,
    )
    onnx_embedder = OnnxTextEmbedder(
        onnx_model_path,
        max_seq_length=config.MODEL_MAX_SEQ_LENGTH,
    )

    texts = corpus_texts(arguments.sentences)
    torch_vectors = encode_in_batches(torch_embedder, texts, arguments.batch_size)
    onnx_vectors = encode_in_batches(onnx_embedder, texts, arguments.batch_size)
    cosine = np.sum(torch_vectors * onnx_vectors, axis=1)
    minimum = float(np.min(cosine))
    if minimum < 0.9999:
        failing = np.flatnonzero(cosine < 0.9999).tolist()
        raise AssertionError(
            f"벡터 cosine 기준 미달: min={minimum:.9f}, failing={failing[:20]}"
        )

    rankings = api_rankings(torch_embedder, onnx_embedder)
    result = {
        "sentences": len(texts),
        "cosine_min": minimum,
        "cosine_p50": float(np.median(cosine)),
        "cosine_max": float(np.max(cosine)),
        "queries": len(rankings),
        "top_20_exact_order": True,
        "existing_faiss_index_compatible": True,
        "index_rebuild_required": False,
        "ranking_ids": rankings,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
