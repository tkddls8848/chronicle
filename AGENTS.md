# 작업 안내 (공개판)

## 작업별 시작점

| 하고 싶은 일 | 시작점 |
| --- | --- |
| MCP 도구·응답 | `apps/dataportal_search/mcp/` (`server.py`, `tools_*.py`, `*_projection.py`, `publicapi/`) |
| 검색 서버·파일 서버 조립과 읽기 경로 허용 목록 | `apps/dataportal_search/server/app.py` |
| 설정·모드·키 위치·포트 | `apps/dataportal_search/config.py` |
| 검색 순위·의미 판단·색인 | `modules/searcher/backend/` (`search/`, `catalog/`, `indexing/`) |
| 파일 표 질의·원본 수신 | `modules/refinery/` (`refinery_app/`, `component.py`) |

## 테스트

묶음마다 그 폴더에서 돌린다. `-p no:cacheprovider`를 붙이고 `--basetemp`는 저장소 밖 임시 경로를 준다. 테스트는 네트워크를
쓰지 않고 실제 `api_storage`를 열지 않는다.

| 묶음 | 실행 폴더 | 명령 |
| --- | --- | --- |
| dataportal_search | `apps` | `python -m pytest -c dataportal_search/pytest.ini tests/dataportal_search -q -p no:cacheprovider` |
| searcher | `modules/searcher` | `python -m pytest -q tests -p no:cacheprovider` |
| refinery | `modules/refinery` | `python -m pytest -q tests -p no:cacheprovider` |

## 변경 파급 범위

- MCP 응답 요약(`*_projection.py`, `publicapi/summaries.py`)을 바꾸면 `modules/searcher` 계약 표도 같이 돌린다.
- 색인 규칙을 바꾸면 재색인이 필요하고, 상세 의미 규칙은 서버 재시작이 필요하다.
- refinery 질의·수신 계약을 바꾸면 MCP `query_file_data`와 `apps/tests/dataportal_search/mcp/test_file_query.py`를 같이 확인한다.
- 파일 서버(:8011) 기동·종료 규칙(`server/presence.py`, MCP의 `--spawned`·생존 신호)을 바꾸면 `apps/tests/dataportal_search`의 파일 서버 시험을 같이 돌린다.
- 재배포 거름(`NARA_SEARCH_PUBLIC_VIEW`, `modules/searcher/backend/public_view.py`)의 허용 목록을 바꾸면 searcher 계약 표와 MCP 응답 시험을 같이 돌린다.
- 데이터 위치를 바꾸는 설정은 `NARA_DATA_ROOT` 하나가 세 곳(검색 설정·searcher 설정·refinery 설정)을 함께 옮긴다.
