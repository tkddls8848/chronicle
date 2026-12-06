"""Search는 다른 기능 모듈의 내부 코드를 가져오지 않는다."""
import ast
from pathlib import Path


def test_searcher_imports_no_other_application_or_module():
    backend = Path(__file__).resolve().parents[1] / "backend"
    foreign = {"apps", "dataportal_search", "dataportal_action", "combiner", "dataportal",
               "crawler", "enlister", "enlister_app", "refresher", "refinery", "refinery_app",
               "portal_login", "app"}
    violations = []
    for path in sorted(backend.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        depth = len(path.relative_to(backend).parent.parts) + 1
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    if node.level > depth:
                        violations.append(f"{path.name}:{node.lineno}: 상대 import 경계 초과")
                    continue
                names = [node.module or ""]
            else:
                continue
            for name in names:
                if name.split(".")[0] in foreign or (
                    name.split(".")[0] == "modules" and not name.startswith("modules.searcher.")
                ):
                    violations.append(f"{path.name}:{node.lineno}: {name}")
    assert violations == []
