"""fileData 원본을 받아 질의할 수 있는 표로 만드는 CLI.

    python main.py fetch --api-id 15159892            # 원본 받기
    python main.py process --start 15159800 --end 15159999
    python main.py run --all                           # 받은 뒤 표로 만들기
    python main.py fetch --all --refresh               # 이미 받은 파일도 다시 받기
    python main.py import-legacy                       # 받아 둔 원본 CSV 가져오기
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parents[1]
for _path in (BASE_DIR, PROJECT_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from refinery_app.config import get_settings  # noqa: E402
from refinery_app.fetch import RobotsUnavailable, fetch_all  # noqa: E402
from refinery_app.legacy import import_legacy  # noqa: E402
from refinery_app.process import process_all  # noqa: E402
from refinery_app.targets import TargetError, select  # noqa: E402

FETCH_LABELS = {"fetched": "받음", "skipped": "건너뜀", "unsupported": "지원 안 함", "too-large": "너무 큼", "failed": "실패"}
PROCESS_LABELS = {"processed": "처리", "skipped": "건너뜀", "error": "오류"}
LEGACY_LABELS = {
    "imported": "가져옴", "skipped": "건너뜀", "no-document": "문서 없음",
    "missing-file": "파일 없음", "unsupported": "지원 안 함", "too-large": "너무 큼",
}


def _configure_stdio() -> None:
    """한글 출력은 콘솔이 cp949로 리디렉션돼도 UTF-8로 나간다."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def _size(value: int) -> str:
    return f"{value / 1024:.1f}KB" if value < 1024 * 1024 else f"{value / (1024 * 1024):.1f}MB"


def _summary(outcomes, labels: dict[str, str]) -> str:
    counts = " · ".join(f"{label} {sum(o.action == action for o in outcomes)}" for action, label in labels.items())
    return f"총 {len(outcomes)} · {counts}"


def _selection(args, settings):
    selection = select(
        settings.source_dir,
        api_ids=tuple(args.api_id or ()), start=args.start, end=args.end, all_docs=args.all,
    )
    for skip in selection.skipped:
        print(f"[대상 아님] {skip.api_id} {skip.reason}")
    return selection


def _print_fetch(outcome) -> None:
    size = f" {_size(outcome.size)}" if outcome.size is not None else ""
    print(f"[{FETCH_LABELS[outcome.action]}] {outcome.target.api_id} {outcome.target.key} {outcome.detail}{size}".rstrip())


def _print_process(outcome) -> None:
    if outcome.action == "processed":
        print(f"[처리] {outcome.api_id} {outcome.key} 표 {outcome.tables}개 {outcome.rows}행")
    else:
        print(f"[{PROCESS_LABELS[outcome.action]}] {outcome.api_id} {outcome.key} {outcome.detail}".rstrip())


def _print_legacy(outcome) -> None:
    print(f"[{LEGACY_LABELS[outcome.action]}] {outcome.api_id} {outcome.file} {outcome.detail}".rstrip())


def _all_failed(outcomes, action: str) -> bool:
    """모두 실패했을 때만 실행을 실패로 끝낸다.

    수천 건 중 몇 건의 실패로 실행 전체를 실패로 표시하지 않는다. 실패 건은 결과 줄과
    요약에 남는다.
    """
    return bool(outcomes) and all(o.action == action for o in outcomes)


def _fetch(args, settings, targets) -> bool:
    outcomes = fetch_all(settings, targets, refresh=args.refresh, on_result=_print_fetch)
    print(_summary(outcomes, FETCH_LABELS))
    return not _all_failed(outcomes, "failed")


def _process(settings, targets) -> bool:
    outcomes = process_all(settings, targets, on_result=_print_process)
    print(_summary(outcomes, PROCESS_LABELS))
    return not _all_failed(outcomes, "error")


def cmd_fetch(args) -> int:
    settings = get_settings()
    return 0 if _fetch(args, settings, _selection(args, settings).targets) else 1


def cmd_process(args) -> int:
    settings = get_settings()
    return 0 if _process(settings, _selection(args, settings).targets) else 1


def cmd_run(args) -> int:
    settings = get_settings()
    targets = _selection(args, settings).targets
    fetched = _fetch(args, settings, targets)
    processed = _process(settings, targets)
    return 0 if fetched and processed else 1


def cmd_import_legacy(args) -> int:
    settings = get_settings()
    folder = Path(args.source) if args.source else settings.legacy_dir
    outcomes = import_legacy(settings, folder, on_result=_print_legacy)
    print(_summary(outcomes, LEGACY_LABELS))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="fileData 원본을 질의할 수 있는 표로 만든다")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, func, help_text in (
        ("fetch", cmd_fetch, "원본을 받는다"),
        ("process", cmd_process, "받은 원본을 표로 만든다"),
        ("run", cmd_run, "원본을 받은 뒤 표로 만든다"),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("--api-id", action="append", help="fileData_csv 문서번호 또는 fileData_csv:{번호} (여러 번)")
        command.add_argument("--start", help="시작 문서번호(포함)")
        command.add_argument("--end", help="끝 문서번호(포함)")
        command.add_argument("--all", action="store_true", help="로컬 fileData_csv 문서 전체")
        if name != "process":
            command.add_argument("--refresh", action="store_true", help="이미 받은 파일도 다시 받는다")
        command.set_defaults(func=func)
    legacy = sub.add_parser("import-legacy", help="받아 둔 원본 CSV를 한 번 가져온다")
    legacy.add_argument("--from", dest="source", help="가져올 폴더(기본 api_storage/fileData_test_csv_files)")
    legacy.set_defaults(func=cmd_import_legacy)
    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except TargetError as exc:
        print(f"[대상 오류] {exc}")
        return 2
    except (RobotsUnavailable, FileNotFoundError, ValueError) as exc:
        print(f"[오류] {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
