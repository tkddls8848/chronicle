"""Search 문서 유형(service_id 앞부분)과 data.go.kr 문서 화면.

유형 이름은 crawler 폴더 이름이고 Search가 service_id의 source로 그대로 낸다(대소문자까지 같다).
파일데이터는 둘이다. ``fileData_api``는 포털이 같은 파일을 오픈API(활용신청 필요)로도 주는 것이고
``fileData_csv``는 파일로만 받는 것이다. 이 MCP에서 둘은 똑같이 다룬다. 부를 수 있는 연산은 파일
내려받기 주소뿐이고 문서 화면은 fileData.do다. 파일데이터 판별은 이 파일 한 곳에서 한다.

같은 목록이 다른 서비스에도 따로 있을 수 있다. 서비스끼리 import하지 않으므로 의도한 복제다.
"""

from __future__ import annotations

FILE_DATA_TYPES = ("fileData_api", "fileData_csv")
# 포털이 같은 파일을 오픈API로도 주는 유형. 이 MCP는 그 오픈API를 부르지 않는다.
FILE_API_TYPE = "fileData_api"
DOC_TYPES = ("openapi_new", "openapi_old", "openapi_link", "standard", *FILE_DATA_TYPES)


def doc_type_of(service_id: str) -> str:
    return service_id.partition(":")[0]


def is_file_data(service_id: str) -> bool:
    """파일데이터 문서인가. 두 유형 모두 내려받기 주소만 부른다."""
    return doc_type_of(service_id) in FILE_DATA_TYPES


def page_url(service_id: str) -> str:
    """service_id의 data.go.kr 문서 화면 주소. 기관 API(LINK)도 포털 소개 화면은 openapi.do다."""
    doc_type, _, api_id = service_id.partition(":")
    if not api_id.isdigit():
        return ""
    page = "fileData" if doc_type in FILE_DATA_TYPES else "standard" if doc_type == "standard" else "openapi"
    return f"https://www.data.go.kr/data/{api_id}/{page}.do"
