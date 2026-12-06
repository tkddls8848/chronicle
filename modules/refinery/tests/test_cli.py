import pytest

import main as refinery_main
from refinery_app.fetch import FetchOutcome
from refinery_app.legacy import LegacyOutcome
from refinery_app.process import ProcessOutcome
from tests.helpers import download, make_settings, write_doc


@pytest.fixture
def settings(tmp_path, monkeypatch):
    value = make_settings(tmp_path)
    monkeypatch.setattr(refinery_main, "get_settings", lambda: value)
    return value


def fake_fetch(action="fetched", calls=None):
    def run(settings, targets, refresh=False, on_result=None, **_kw):
        outcomes = []
        for target in targets:
            outcome = FetchOutcome(target, action, "csv" if action == "fetched" else "HTTP 500", 2048)
            outcomes.append(outcome)
            on_result(outcome)
        if calls is not None:
            calls.append(("fetch", [t.key for t in targets], refresh))
        return outcomes
    return run


def fake_process(calls=None):
    def run(settings, targets, on_result=None):
        outcomes = []
        for target in targets:
            outcome = ProcessOutcome(target.api_id, target.key, "processed", "", 1, 3)
            outcomes.append(outcome)
            on_result(outcome)
        if calls is not None:
            calls.append(("process", [t.key for t in targets]))
        return outcomes
    return run


def test_target_modes_are_exclusive(settings, capsys):
    assert refinery_main.main(["fetch", "--all", "--api-id", "15159892"]) == 2
    assert "[대상 오류]" in capsys.readouterr().out


def test_fetch_prints_each_file_and_a_summary(settings, monkeypatch, capsys):
    write_doc(settings.source_dir, "15159892", [download("FILE_1")])
    monkeypatch.setattr(refinery_main, "fetch_all", fake_fetch())

    assert refinery_main.main(["fetch", "--api-id", "15159892"]) == 0

    out = capsys.readouterr().out
    assert "[받음] 15159892 FILE_1-1 csv 2.0KB" in out
    assert "총 1 · 받음 1 · 건너뜀 0 · 지원 안 함 0 · 너무 큼 0 · 실패 0" in out


def test_failed_fetch_exits_nonzero(settings, monkeypatch):
    write_doc(settings.source_dir, "15159892", [download("FILE_1")])
    monkeypatch.setattr(refinery_main, "fetch_all", fake_fetch("failed"))
    assert refinery_main.main(["fetch", "--all"]) == 1


def test_partial_fetch_failure_still_exits_zero(settings, monkeypatch, capsys):
    """수천 건 중 몇 건의 실패로 실행 전체를 실패로 표시하지 않는다. 실패는 요약에 남는다."""
    write_doc(settings.source_dir, "15159892", [download("FILE_1"), download("FILE_2")])

    def mixed(settings_arg, targets, refresh=False, on_result=None, **_kw):
        outcomes = [FetchOutcome(t, "fetched" if i == 0 else "failed", "HTTP 500", 2048)
                    for i, t in enumerate(targets)]
        for outcome in outcomes:
            on_result(outcome)
        return outcomes

    monkeypatch.setattr(refinery_main, "fetch_all", mixed)
    assert refinery_main.main(["fetch", "--all"]) == 0
    assert "실패 1" in capsys.readouterr().out


def test_run_fetches_then_processes_the_same_targets(settings, monkeypatch, capsys):
    write_doc(settings.source_dir, "15159892", [download("FILE_1"), download("FILE_2")])
    calls: list = []
    monkeypatch.setattr(refinery_main, "fetch_all", fake_fetch(calls=calls))
    monkeypatch.setattr(refinery_main, "process_all", fake_process(calls))

    assert refinery_main.main(["run", "--start", "15159890", "--end", "15159899", "--refresh"]) == 0

    assert calls == [("fetch", ["FILE_1-1", "FILE_2-1"], True), ("process", ["FILE_1-1", "FILE_2-1"])]
    out = capsys.readouterr().out
    assert "[처리] 15159892 FILE_1-1 표 1개 3행" in out
    assert "총 2 · 처리 2 · 건너뜀 0 · 오류 0" in out


def test_documents_without_files_are_listed_as_not_targets(settings, monkeypatch, capsys):
    write_doc(settings.source_dir, "15159892", spec=False)
    monkeypatch.setattr(refinery_main, "process_all", fake_process())

    refinery_main.main(["process", "--all"])

    assert "[대상 아님] 15159892 받을 파일이 없습니다(api_spec 없음)" in capsys.readouterr().out


def test_import_legacy_uses_the_default_folder(settings, monkeypatch, capsys):
    seen = []

    def fake_import(settings_arg, folder, on_result=None):
        seen.append(folder)
        outcome = LegacyOutcome("15159892", "a.csv", "imported", "csv")
        on_result(outcome)
        return [outcome]

    monkeypatch.setattr(refinery_main, "import_legacy", fake_import)

    assert refinery_main.main(["import-legacy"]) == 0
    assert seen == [settings.legacy_dir]
    out = capsys.readouterr().out
    assert "[가져옴] 15159892 a.csv csv" in out and "총 1 · 가져옴 1" in out
