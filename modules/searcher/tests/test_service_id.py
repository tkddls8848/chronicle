import pytest

from backend.core.service_id import (
    ServiceIdError,
    normalize_service_id,
    split_service_id,
    to_canonical,
)

SOURCES = {
    "15000827": "openapi_new",
    "15001668": "openapi_link",
    "15017322": "standard",
    "15000593": "fileData_csv",
    "15076347": "fileData_api",
}


def lookup(api_id):
    return SOURCES.get(api_id)


def test_canonical_id_passes_through():
    assert normalize_service_id("openapi_new:15000827", lookup) == "openapi_new:15000827"
    assert normalize_service_id("openapi_old:15000017", lookup) == "openapi_old:15000017"


def test_pure_numeric_api_id_takes_the_source_that_holds_it():
    assert normalize_service_id("15000827", lookup) == "openapi_new:15000827"
    assert normalize_service_id("15001668", lookup) == "openapi_link:15001668"


def test_pure_numeric_api_id_without_a_document_is_not_found():
    with pytest.raises(ServiceIdError) as exc_info:
        normalize_service_id("99999999", lookup)
    assert exc_info.value.error_code == "NOT_FOUND"


def test_whitespace_is_stripped():
    assert normalize_service_id("  openapi_new:15000827  ", lookup) == "openapi_new:15000827"


def test_standard_and_file_data_canonical_ids_pass_through():
    assert normalize_service_id("standard:15017322", lookup) == "standard:15017322"
    assert normalize_service_id("fileData_csv:15000593", lookup) == "fileData_csv:15000593"
    assert normalize_service_id("fileData_api:15076347", lookup) == "fileData_api:15076347"


def test_pure_numeric_api_id_resolves_into_standard_and_file_data():
    assert normalize_service_id("15017322", lookup) == "standard:15017322"
    assert normalize_service_id("15000593", lookup) == "fileData_csv:15000593"
    assert normalize_service_id("15076347", lookup) == "fileData_api:15076347"


def test_unsupported_source_prefix():
    with pytest.raises(ServiceIdError) as exc_info:
        normalize_service_id("fileinfo:15000827", lookup)
    assert exc_info.value.error_code == "UNSUPPORTED_SOURCE"


def test_file_data_folder_split_leaves_no_old_source():
    """파일데이터 폴더는 fileData_api·fileData_csv 둘로 나뉘었다. 옛 fileData 표기는 받지 않는다."""
    with pytest.raises(ServiceIdError) as exc_info:
        normalize_service_id("fileData:15000593", lookup)
    assert exc_info.value.error_code == "UNSUPPORTED_SOURCE"


def test_source_must_match_the_folder_name_including_case():
    """source는 문서 폴더 이름이다. fileData_csv는 맞고 filedata_csv는 아니다."""
    for raw in ("filedata_csv:15000593", "FileData_api:15076347", "Standard:15017322"):
        with pytest.raises(ServiceIdError) as exc_info:
            normalize_service_id(raw, lookup)
        assert exc_info.value.error_code == "UNSUPPORTED_SOURCE"


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "abc", ":15000827", "openapi_new:", "openapi new:123", "openapi_new:abc def"],
)
def test_invalid_format(raw):
    with pytest.raises(ServiceIdError) as exc_info:
        normalize_service_id(raw, lookup)
    assert exc_info.value.error_code == "INVALID_SERVICE_ID"


def test_to_canonical_and_split_roundtrip():
    canonical = to_canonical("15001668", "openapi_link")
    assert canonical == "openapi_link:15001668"
    assert split_service_id(canonical) == ("openapi_link", "15001668")
