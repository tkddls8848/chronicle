"""dataportal_search: 서버와 MCP는 서로 코드를 import하지 않고, 상대 서비스(dataportal_action)도 import하지 않는다.

한 서비스 안에서 서버와 MCP의 대화는 HTTP로만 한다. 함께 쓰는 것은 그 서비스의 `__init__`·`config`뿐이다.
상대 import까지 실제 모듈 이름으로 풀어서 확인한다. 테스트 코드는 검사 대상이 아니다.
서비스마다 자기 파일을 갖는다(공개판과 개발판이 따로 갈라질 수 있어 일부러 복제했다).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

APPS = Path(__file__).resolve().parents[2]
SERVICE = "dataportal_search"
OTHER = "dataportal_action"
PARTS = ("server", "mcp")


def module_name(path: Path) -> str:
    parts = list(path.relative_to(APPS).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def imported_modules(path: Path) -> set[str]:
    """파일이 import하는 모듈 이름. 상대 import는 절대 이름으로 푼다."""
    name = module_name(path)
    package = name if path.name == "__init__.py" else name.rpartition(".")[0]
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[: len(base) - (node.level - 1)]
                prefix = ".".join(base)
                target = f"{prefix}.{node.module}" if node.module else prefix
            else:
                target = node.module or ""
            found.add(target)
            # `from pkg import sub` 꼴은 sub도 모듈일 수 있으므로 함께 본다.
            found.update(f"{target}.{alias.name}" for alias in node.names)
    return found


def sources(directory: Path):
    return [path for path in directory.rglob("*.py")
            if not {"__pycache__", "venv", ".venv"}.intersection(path.parts)]


def under(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


def test_service_does_not_import_the_other_service():
    for path in sources(APPS / SERVICE):
        crossing = {module for module in imported_modules(path) if under(module, OTHER)}
        assert not crossing, (str(path), crossing)


@pytest.mark.parametrize("part", PARTS)
def test_server_and_mcp_do_not_import_each_other(part):
    other = f"{SERVICE}.{next(name for name in PARTS if name != part)}"
    for path in sources(APPS / SERVICE / part):
        crossing = {module for module in imported_modules(path) if under(module, other)}
        assert not crossing, (str(path), crossing)


def test_no_code_outside_the_services():
    """서비스 밖 `apps/` 바로 아래에는 실행 코드를 두지 않는다."""
    assert not list(APPS.glob("*.py"))
