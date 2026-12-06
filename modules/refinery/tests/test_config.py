"""refinery 자기 루트 탐색기. portal_login의 것과 같은 규칙을 복제해 갖는다."""

from __future__ import annotations

from pathlib import Path

from refinery_app.config import find_project_root


def test_nearest_marker_wins(tmp_path: Path) -> None:
    (tmp_path / ".nara-root").write_text("outer", encoding="utf-8")
    nearer = tmp_path / "services" / "refinery"
    nearer.mkdir(parents=True)
    (nearer / ".nara-root").write_text("nearer", encoding="utf-8")
    start = nearer / "refinery_app"
    start.mkdir()

    assert find_project_root(start) == nearer


def test_marker_directory_is_not_a_marker(tmp_path: Path) -> None:
    (tmp_path / ".nara-root").mkdir()
    start = tmp_path / "service" / "module"
    start.mkdir(parents=True)

    # 표식은 파일이어야 한다. 폴더는 건너뛴다(위쪽에 진짜 표식이 있으면 그것이 잡힌다).
    assert find_project_root(start) != tmp_path
