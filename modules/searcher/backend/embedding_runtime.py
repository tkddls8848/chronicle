"""ONNX Runtime 기반 문장 임베딩.

``jhgan/ko-sroberta-multitask``의 transformer 출력에 SentenceTransformer의
mean pooling과 L2 정규화를 그대로 적용한다. 검색과 인덱스 빌드가 이 구현 하나를
공유해 런타임별 미세한 전처리 차이가 생기지 않게 한다.
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import numpy as np


CPU_PROVIDER = "CPUExecutionProvider"
CUDA_PROVIDER = "CUDAExecutionProvider"
EMBEDDING_DIMENSION = 768


def resolve_device(device: str) -> str:
    """요청 디바이스를 ONNX Runtime provider가 보장되는 이름으로 정규화한다."""
    value = (device or "cpu").strip().lower()
    if value not in {"", "cpu", "gpu", "cuda"}:
        raise ValueError(f"알 수 없는 디바이스: {device!r} (cpu 또는 gpu)")

    try:
        import onnxruntime as ort
    except ImportError as exc:  # pragma: no cover - 설치 환경 의존
        raise RuntimeError(
            "임베딩 실행을 위해 onnxruntime이 필요합니다. "
            "backend/requirements.txt를 설치하세요."
        ) from exc

    if value in {"", "cpu"}:
        return "cpu"
    if CUDA_PROVIDER not in ort.get_available_providers():
        raise RuntimeError(
            "GPU 빌드를 요청했지만 ONNX Runtime CUDAExecutionProvider를 사용할 수 "
            "없습니다. onnxruntime 대신 onnxruntime-gpu를 설치하고 CUDA provider를 "
            "확인하세요."
        )
    return "cuda"


def _mean_pool(last_hidden_state: np.ndarray, attention_mask: np.ndarray) -> np.ndarray:
    """attention mask가 1인 token만 평균 내 SentenceTransformer pooling을 재현한다."""
    mask = attention_mask.astype(np.float32, copy=False)[..., None]
    summed = np.sum(last_hidden_state * mask, axis=1)
    counts = np.clip(np.sum(mask, axis=1), 1e-9, None)
    return summed / counts


def _l2_normalize(embeddings: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
    return embeddings / np.clip(norms, 1e-12, None)


class OnnxTextEmbedder:
    """tokenizer.json과 ONNX graph만으로 정규화된 768차원 벡터를 만든다."""

    def __init__(
        self,
        model_dir: str | Path,
        *,
        device: str = "cpu",
        max_seq_length: int = 256,
    ) -> None:
        model_path = Path(model_dir)
        tokenizer_path = model_path / "tokenizer.json"
        onnx_path = model_path / "onnx" / "model.onnx"
        missing = [path for path in (tokenizer_path, onnx_path) if not path.is_file()]
        if missing:
            names = ", ".join(str(path.relative_to(model_path)) for path in missing)
            raise FileNotFoundError(f"ONNX 임베딩 모델 자산이 없습니다: {names}")

        normalized_device = resolve_device(device)
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as exc:  # pragma: no cover - 설치 환경 의존
            raise RuntimeError(
                f"ONNX 임베딩 의존성이 설치되지 않았습니다: {exc.name}"
            ) from exc

        self.device = normalized_device
        self.max_seq_length = int(max_seq_length)
        self._tokenizer = Tokenizer.from_file(str(tokenizer_path))
        self._tokenizer.enable_truncation(max_length=self.max_seq_length)
        if self._tokenizer.padding is None:
            self._tokenizer.enable_padding(
                direction="right",
                pad_id=1,
                pad_type_id=0,
                pad_token="[PAD]",
            )

        providers = [CPU_PROVIDER]
        if normalized_device == "cuda":
            providers = [CUDA_PROVIDER, CPU_PROVIDER]
        self._session = ort.InferenceSession(str(onnx_path), providers=providers)
        # CUDA 라이브러리를 못 찾으면 ONNX Runtime은 경고만 남기고 CPU 세션을 만든다.
        # GPU를 요청했는데 CPU로 돌면 빌드가 몇 배 느려지므로 여기서 멈춘다.
        if normalized_device == "cuda" and self._session.get_providers()[:1] != [CUDA_PROVIDER]:
            raise RuntimeError(
                "GPU 빌드를 요청했지만 CUDA 세션을 만들지 못해 CPU로 바뀌었습니다. "
                "CUDA·cuDNN 버전이 onnxruntime-gpu와 맞는지 확인하세요."
            )
        self._input_names = {item.name for item in self._session.get_inputs()}

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        """문장을 float32 L2-normalized embedding 행렬로 변환한다."""
        normalized = [str(text or "") for text in texts]
        if not normalized:
            return np.empty((0, EMBEDDING_DIMENSION), dtype=np.float32)

        encodings = self._tokenizer.encode_batch(normalized)
        input_ids = np.asarray([item.ids for item in encodings], dtype=np.int64)
        attention_mask = np.asarray(
            [item.attention_mask for item in encodings], dtype=np.int64
        )
        inputs = {
            "input_ids": input_ids,
            "attention_mask": attention_mask,
        }
        if "token_type_ids" in self._input_names:
            inputs["token_type_ids"] = np.asarray(
                [item.type_ids for item in encodings], dtype=np.int64
            )
        inputs = {name: value for name, value in inputs.items() if name in self._input_names}

        last_hidden_state = self._session.run(None, inputs)[0]
        pooled = _mean_pool(last_hidden_state, attention_mask)
        return _l2_normalize(pooled).astype(np.float32, copy=False)
