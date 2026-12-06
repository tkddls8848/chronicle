"""이 사용자의 data.go.kr 서비스키를 저장·확인·삭제하는 터미널 명령.

    python -m dataportal_search.mcp.key set       # 키를 입력받아 저장한다(입력이 화면에 보이지 않는다)
    python -m dataportal_search.mcp.key status    # 저장 여부와 파일 위치만 보인다
    python -m dataportal_search.mcp.key delete    # 저장한 키를 지운다

MCP는 이 파일의 키로만 조회한다. 저장소를 받은 사람마다 자기 키를 넣는다.
키는 대화형 터미널에서만 받는다. 모델이 셸로 이 명령을 불러 키를 문맥에 흘리는 길을 막기
위해서다. 어떤 출력에도 키 값을 찍지 않는다.
"""

from __future__ import annotations

import argparse
import getpass
import sys

from ..config import delete_service_key, key_path, read_service_key, store_service_key
from ..config import agency_key_path, read_agency_key, store_agency_key
from ..config import AGENCY_KEY_ENV, read_agency_env_key


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _set() -> int:
    if not _interactive():
        print("키는 대화형 터미널에서만 저장합니다. 사람이 직접 터미널에서 실행하세요.", file=sys.stderr)
        return 2
    if read_service_key():
        print(f"이미 저장된 키가 있습니다: {key_path()}")
        if input("새 키로 바꿀까요? [y/N] ").strip().lower() != "y":
            print("바꾸지 않았습니다.")
            return 1
    value = getpass.getpass("data.go.kr 서비스키(일반 인증키, Encoding·Decoding 어느 쪽이든): ")
    try:
        path = store_service_key(value)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"저장했습니다: {path}")
    print("MCP를 다시 띄우지 않아도 다음 조회부터 이 키를 씁니다.")
    return 0


def _env_status(host: str | None = None, parameter: str | None = None) -> bool:
    configured = False
    for bound_host, bound_parameter in AGENCY_KEY_ENV.values():
        if host and host.strip().lower() != bound_host:
            continue
        if parameter is not None and parameter != bound_parameter:
            continue
        if not agency_key_path(bound_host).exists() and read_agency_env_key(bound_host, bound_parameter):
            print(f'{bound_host} {bound_parameter}: 설정됨(.env)')
            configured = True
    return configured


def _status() -> int:
    path = key_path()
    saved = bool(read_service_key())
    if saved:
        print(f"저장됨: {path}")
    if _env_status() or saved:
        return 0
    print(f"저장된 키가 없습니다. `python -m dataportal_search.mcp.key set`으로 저장하세요. 위치: {path}")
    return 1


def _delete() -> int:
    if delete_service_key():
        print(f"지웠습니다: {key_path()}")
        return 0
    print("저장된 키가 없습니다.")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m dataportal_search.mcp.key", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("set", "status", "delete"))
    parser.add_argument('--host', help='기관키를 사용할 정확한 호스트 이름')
    parser.add_argument('--parameter', help='명세의 기관키 인자 이름(예: OC)')
    args = parser.parse_args(argv)
    command = args.command
    if args.host:
        try:
            path = agency_key_path(args.host)
            if command == 'status':
                exists = path.exists()
                if not exists and _env_status(args.host, args.parameter):
                    return 0
                print(f'{"저장됨" if exists else "저장 안 됨"}: {path}')
                return 0 if exists else 1
            if command == 'delete':
                exists = path.exists()
                path.unlink(missing_ok=True)
                print(f'{"지웠습니다" if exists else "저장 안 됨"}: {path}')
                return 0 if exists else 1
            if not _interactive():
                print('키는 대화형 터미널에서만 저장합니다.', file=sys.stderr)
                return 2
            if not args.parameter:
                raise ValueError('기관키 저장에는 --parameter가 필요합니다.')
            from .publicapi.seoul import HOST
            if args.host.strip().lower() == HOST:
                print('이 키는 암호화되지 않은 HTTP로 전송됩니다. 서울 일반 인증키만 저장하세요(실시간 지하철 키 제외).')
                if input('평문 전송에 동의하나요? [y/N] ').strip().lower() != 'y':
                    return 1
            if path.exists() and input('기존 기관키를 바꿀까요? [y/N] ').strip().lower() != 'y':
                return 1
            value = getpass.getpass(f'{args.host}의 {args.parameter} 값: ')
            store_agency_key(args.host, args.parameter, value)
            print(f'저장했습니다: {path}')
            return 0
        except (ValueError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    if args.parameter:
        parser.error('--parameter는 --host와 함께 사용하세요.')
    return {"set": _set, "status": _status, "delete": _delete}[command]()


if __name__ == "__main__":
    raise SystemExit(main())
