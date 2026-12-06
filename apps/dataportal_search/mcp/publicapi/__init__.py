"""dataportal_search.mcp.publicapi — 크롤한 명세만으로 공공 API GET 연산을 부르는 조회기.

새 커넥터를 쓰지 않고도 문서의 GET 연산을 부를 수 있게 하되, 부를 대상은 서버가 정한다.
연산 목록은 Search 상세(``GET /services/{id}``)에서만 나오고 클라이언트는 URL을 주지 못한다.
"""

from .caller import CallLimits, CallWindow, PublicApiCaller, PublicApiError, PublicApiResult
from .service_key import resolve_service_key
from .spec import OperationInfo, operations_from_detail

__all__ = [
    "CallLimits",
    "CallWindow",
    "OperationInfo",
    "PublicApiCaller",
    "PublicApiError",
    "PublicApiResult",
    "operations_from_detail",
    "resolve_service_key",
]
