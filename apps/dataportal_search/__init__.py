"""dataportal 서비스 — 공공데이터포털 API 문서를 찾고 공공 API를 조회하는 읽기 전용 서비스.

두 부분으로 이루어진다.

- ``server``: 검색 모듈을 품고 읽기 경로만 내는 검색 서버(:8010) (``python -m dataportal_search.server``)
- ``mcp``: MCP 클라이언트의 모델이 문서를 찾고 공공 API를 조회하는 MCP 서버 (``python -m dataportal_search.mcp``)

둘은 서로 import하지 않고 HTTP로만 대화한다. 함께 쓰는 것은 ``config.py``(저장소 루트·
검색 서버 주소·서비스키)뿐이다. ``dataportal_action`` 서비스와는 아무것도 나누지 않는다.
"""
