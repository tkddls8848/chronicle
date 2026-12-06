# dataportal_search

문서 검색·공공 API GET 조회·파일데이터 표 질의를 제공하는 독립된 읽기 전용 서비스다.
다른 서비스(별도 비공개 개발판의 실행 서비스)의 패키지·환경·프로세스를 사용하지 않는다.

`apps` 폴더에서 이 서비스의 환경을 설치한다.

```powershell
cd C:\chronicle\apps
python -m venv dataportal_search\venv
.\dataportal_search\venv\Scripts\python.exe -m pip install -r dataportal_search\requirements.txt
.\dataportal_search\venv\Scripts\python.exe -m dataportal_search.server
```

검색 서버(:8010)는 Search의 공개 컴포넌트를 직접 올리고 `/data/search`의 읽기 경로만 제공한다.
파일 받기·표 질의(refinery)는 이 서버에 없다. 언제나 MCP와 같은 PC의 파일 서버(:8011,
`python -m dataportal_search.server.files`)가 맡고, MCP가 첫 파일 요청에 하위 프로세스로 띄우고 내린다.
문서·색인은 먼저 준비해야 한다. 색인은 standalone searcher(:8000)의 `/build`로
만들 수 있고 갱신 후 검색 서버를 재시작한다. 문서 수집은 이 서비스 밖의 일이다.

MCP 클라이언트는 별도 프로세스인 `python -m dataportal_search.mcp`를 띄운다. 등록할 때도
위 서비스의 Python을 지정한다. 기본 transport는 stdio이며 도구는 7개다.
설정과 등록 방법은 [MCP 안내](mcp/README.md)를 따른다.

`requirements.txt`의 순수 Python `pypdf`는 내려받은 PDF의 글 층을 읽는 데 쓴다(OCR·외부 변환기 없음).

설정은 `config.py`가 소유한다. `.env`를 읽지 않는다. 키는 대화형 터미널에서
`python -m dataportal_search.mcp.key set`으로 사용자 설정 폴더에 저장한다. HTTP 서버는 loopback에만 바인딩한다.

영속 데이터는 기본적으로 루트 `api_storage/`에 모은다. Search 색인·모델·카탈로그는
`search/{index,models,data}/`, MCP 경험·사용자 스킬·LobeHub 출력은 기존 `dataportal/`,
CSV export는 `dataportal/data/exports/`, 서울 일일 장부는 `dataportal/seoul_openapi/`다.
refinery 원본·표·요청 캐시는 기존 `refinery/`를 쓴다. 기존 경로를 자동으로 읽는 호환 분기는 없다.
코드 갱신 전 모든 reader/writer를 멈추고 일회 이전한 뒤 재기동한다. 환경변수 경로 재정의는 유지한다.
키·법령 OC는 이번 이전에서 제외한다.

테스트도 같은 서비스의 환경에서 실행한다(`apps` 폴더 기준).

```powershell
.\dataportal_search\venv\Scripts\python.exe -m pip install -r dataportal_search\requirements-dev.txt
.\dataportal_search\venv\Scripts\python.exe -m pytest -c dataportal_search\pytest.ini tests/dataportal_search -q --basetemp C:\tmp\nara-pytest-search -p no:cacheprovider
```

`../tests/dataportal_search/conftest.py`가 키·스킬·등록 저장소·설정을 임시 경로로 격리한다.
실행 서비스의 초기화를 불러오지 않는다. 서비스 경계 검증은 [apps 안내](../README.md)를 따른다.

## dataportal_search 구현 진입점

`config.py`, `server/app.py`, `mcp/server.py`, `mcp/publicapi/`
