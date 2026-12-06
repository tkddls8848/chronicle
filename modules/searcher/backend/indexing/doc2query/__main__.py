"""python -m backend.indexing.doc2query"""
import argparse
import json
import os
from itertools import chain

from .inputs import read_inputs
from .runner import Settings, run


def main(argv=None):
    parser = argparse.ArgumentParser(description="문서별 시민 질문 생성(오프라인 계획/재개)")
    parser.add_argument("--generator", choices=("anthropic_batch", "ollama"),
                        default=os.environ.get("NARA_DOC2QUERY_GENERATOR", "anthropic_batch"))
    parser.add_argument("--model", default=os.environ.get("NARA_DOC2QUERY_MODEL"))
    parser.add_argument("--questions", type=int, default=3)
    parser.add_argument("--documents-per-request", type=int)
    parser.add_argument("--sample", type=int)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--max-requests", type=int)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--ollama-url", default=os.environ.get("NARA_DOC2QUERY_OLLAMA_URL", "http://127.0.0.1:11434"))
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--input-price", type=float, help="입력 USD/MTok (batch); 모델별 기본값")
    parser.add_argument("--output-price", type=float, help="출력 USD/MTok (batch); 모델별 기본값")
    parser.add_argument("--max-usd", type=float, help="세대의 API 지출 + 미회수 제출 추정액 상한")
    parser.add_argument("--ollama-num-ctx-max", type=int, default=16384)
    parser.add_argument("--progress-every", type=int, default=10, help="Ollama 진행 출력 간격(요청 수)")
    parser.add_argument("--storage-dir", help="기본 NARA_SEARCH_STORAGE_DIR/doc2query 아래에 저장")
    parser.add_argument("--generation-id")
    parser.add_argument("--recover-batch-id", help="응답 유실로 ID를 못 저장한 제출을 콘솔에서 확인한 뒤 연결")
    args = vars(parser.parse_args(argv))
    storage = args.pop("storage_dir")
    if args["model"] is None:
        args["model"] = "claude-haiku-5-5" if args["generator"] == "anthropic_batch" else "qwen3:8b"
    settings = Settings(**args)
    try:
        settings.validate()
    except ValueError as exc:
        # 설정 검사는 고정 안내만 만들고 입력값을 복사하지 않는다.
        print(f"doc2query 설정 오류: {exc}")
        return 2
    try:
        errors = []
        inputs = iter(read_inputs(errors))
        first = next(inputs, None)
        if first is None:
            if errors:
                print(f"입력 변환 실패 {len(errors)}개(내용 비출력)")
            print("생성할 문서가 없습니다.")
            return 1
        result = run(chain([first], inputs), settings, storage=storage)
        if errors:
            print(f"입력 변환 실패 {len(errors)}개(내용 비출력)")
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:
        # SDK/HTTP 예외에는 요청 본문/키가 있을 수 있다. 타입만 출력한다.
        print(f"doc2query 중단: {type(exc).__name__}. state.json과 README의 재개 절차를 확인하세요.")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
