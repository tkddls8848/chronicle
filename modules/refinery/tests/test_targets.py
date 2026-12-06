import pytest

from refinery_app.targets import (
    REASON_NO_DOWNLOAD,
    REASON_NO_SPEC,
    TargetError,
    normalize_api_id,
    select,
    targets_from_document,
)
from tests.helpers import download, write_doc


def test_api_id_accepts_a_number_or_the_canonical_service_id():
    assert normalize_api_id("15159892") == "15159892"
    assert normalize_api_id(" fileData_csv:1515989 ") == "1515989"


@pytest.mark.parametrize("value", ["1234", "openapi_new:15159892", "fileData_api:15159892", "abc", "151598921"])
def test_bad_api_id_is_refused(value):
    with pytest.raises(TargetError):
        normalize_api_id(value)


def test_only_portal_download_urls_become_targets():
    doc = {"api_spec": {"operations": [
        {"url": download("FILE_1"), "summary": "첫 파일"},
        {"url": "https://example.com/x.csv", "summary": "다른 호스트"},
        {"url": download("FILE_1"), "summary": "중복"},
        {"url": download("FILE_2", 3), "summary": "  "},
    ]}}

    targets, reason = targets_from_document("15159892", doc)

    assert reason is None
    assert [(t.key, t.name) for t in targets] == [("FILE_1-1", "첫 파일"), ("FILE_2-3", "FILE_2-3")]
    assert targets[0].service_id == "fileData_csv:15159892"


def test_documents_without_files_say_why():
    assert targets_from_document("1", {"api_spec": None}) == ([], REASON_NO_SPEC)
    assert targets_from_document("1", {"api_spec": {"operations": [{"url": "https://x"}]}}) == ([], REASON_NO_DOWNLOAD)


def test_ids_fail_fast_for_unusable_documents(tmp_path):
    write_doc(tmp_path, "15159891", spec=False)
    with pytest.raises(TargetError, match="15159890"):
        select(tmp_path, api_ids=("15159890",))
    with pytest.raises(TargetError, match="api_spec"):
        select(tmp_path, api_ids=("15159891",))


def test_ids_accept_the_canonical_service_id(tmp_path):
    write_doc(tmp_path, "15159893", [download("FILE_2")])

    selection = select(tmp_path, api_ids=("fileData_csv:15159893",))

    assert [t.api_id for t in selection.targets] == ["15159893"]


def test_range_scans_local_documents_and_reports_skips(tmp_path):
    write_doc(tmp_path, "15159890", [download("FILE_1")])
    write_doc(tmp_path, "15159891", spec=False)
    write_doc(tmp_path, "15159999", [download("FILE_9")])
    (tmp_path / "15159893.json").write_text("{", encoding="utf-8")
    (tmp_path / "_manifest.json").write_text("{}", encoding="utf-8")  # 받아 둔 CSV의 목록. 문서가 아니다.

    selection = select(tmp_path, start="15159890", end="15159895")

    assert [t.api_id for t in selection.targets] == ["15159890"]
    assert [s.api_id for s in selection.skipped] == ["15159891", "15159893"]


def test_all_selects_every_local_document_in_number_order(tmp_path):
    write_doc(tmp_path, "15159999", [download("FILE_9")])
    write_doc(tmp_path, "1515989", [download("FILE_1")])

    selection = select(tmp_path, all_docs=True)

    assert [t.api_id for t in selection.targets] == ["1515989", "15159999"]


@pytest.mark.parametrize(
    "kwargs",
    [{}, {"api_ids": ("15159892",), "all_docs": True}, {"api_ids": ("15159892",), "start": "15159890", "end": "15159899"}],
)
def test_exactly_one_target_mode(tmp_path, kwargs):
    with pytest.raises(TargetError):
        select(tmp_path, **kwargs)


def test_range_needs_both_ends_in_order(tmp_path):
    with pytest.raises(TargetError):
        select(tmp_path, start="15159890")
    with pytest.raises(TargetError):
        select(tmp_path, start="15159899", end="15159890")
