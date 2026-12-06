"""ko-sroberta transformer를 token-level ONNX graph로 내보낸다.

이 도구의 optimum·torch 의존성은 오프라인 export에만 필요하다. 서비스 런타임
requirements에는 넣지 않는다.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path


SEARCH_ROOT = Path(__file__).resolve().parents[1]
if str(SEARCH_ROOT) not in sys.path:
    sys.path.insert(0, str(SEARCH_ROOT))

from backend.core import config


TOKENIZER_FILES = (
    "config.json",
    "special_tokens_map.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.txt",
)


def export_model(
    source: str,
    destination: Path,
    *,
    revision: str,
    opset: int | None = None,
) -> Path:
    try:
        from optimum.exporters.onnx import main_export
    except ImportError as exc:  # pragma: no cover - 개발 환경 의존
        raise RuntimeError(
            "tools/requirements-onnx-export.txt를 설치한 환경에서 실행하세요."
        ) from exc

    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="nara-onnx-export-") as temporary:
        export_dir = Path(temporary)
        main_export(
            model_name_or_path=source,
            output=export_dir,
            task="feature-extraction",
            framework="pt",
            library_name="transformers",
            revision=revision,
            opset=opset,
        )
        graph = export_dir / "model.onnx"
        if not graph.is_file():
            raise FileNotFoundError(f"Optimum export가 model.onnx를 만들지 않았습니다: {export_dir}")

        onnx_dir = destination / "onnx"
        onnx_dir.mkdir(parents=True, exist_ok=True)
        target_graph = onnx_dir / "model.onnx"
        shutil.copy2(graph, target_graph)
        for name in TOKENIZER_FILES:
            source_file = export_dir / name
            if source_file.is_file():
                shutil.copy2(source_file, destination / name)
    return target_graph


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        default=config.HF_MODEL_ID,
        help="Hugging Face model ID 또는 PyTorch model directory",
    )
    parser.add_argument(
        "--destination",
        type=Path,
        default=Path(config.LOCAL_MODEL_PATH),
        help="ONNX graph와 tokenizer를 둘 runtime model directory",
    )
    parser.add_argument("--revision", default=config.HF_MODEL_REVISION)
    parser.add_argument("--opset", type=int, default=None)
    arguments = parser.parse_args()

    graph = export_model(
        arguments.source,
        arguments.destination,
        revision=arguments.revision,
        opset=arguments.opset,
    )
    print(f"ONNX graph: {graph} ({graph.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
