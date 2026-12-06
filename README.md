# dataportal-search

공공데이터포털(data.go.kr)의 API·파일·통계표 문서 10만여 건을 MCP 클라이언트에서 검색하고, 본인의 서비스키로 읽기 전용(GET)
조회를 하는 검색 서버와 MCP다. 문서를 찾고, 명세를 읽고, 파일데이터는 전량 기준으로 질의한다.

> English: a read-only MCP server to search and query data.go.kr (Korean public data portal) documents with your own
> service key. It never submits applications or changes anything at the portal or at an agency.

## 지금 상태

- **중앙 검색 서버는 아직 없다.** 이 저장소에는 수집한 포털 데이터도 색인도 없고 문서를 수집하는 도구도 없다. 그래서 지금은
  문서 JSON을 직접 갖고 색인을 만들 수 있는 사람만 쓸 수 있다. 중앙 검색(색인을 가진 서버를 운영자가 두고 사용자는 URL만 설정)은
  준비 중이며, 서비스 주소와 접근 방법은 정해지면 이 문서에 적는다.
- 확인한 환경은 **Windows 11** 하나다. 다른 OS는 확인하지 않았다.
- 패키지(PyPI 등)로 배포하지 않는다. 저장소를 받아 `apps/dataportal_search/venv`를 만들어 쓴다.
- 이 저장소는 조회 전용이다. 개발판(실행·수집·갱신 도구)은 별도의 비공개 저장소이며 여기에 없다.

## 구성

- **검색 서버**(`apps/dataportal_search/server`, 127.0.0.1:8010): 문서 색인을 읽어 검색·상세·관계를 낸다. 루프백에만 열린다.
- **MCP**(`python -m dataportal_search.mcp`, 도구 13개): 클라이언트가 띄우는 별도 프로세스. 검색 서버를 HTTP로 부르고,
  명세에 있는 읽기 연산만 조회한다. 서비스키는 사용자가 이 PC에 저장한 자기 것이다.
- **파일 서버**(127.0.0.1:8011, 주소는 설정이 아니라 고정): 파일데이터 CSV·XLSX 표 질의. MCP가 첫 파일 요청 때 이 PC에서
  `--spawned`로 띄운다. 한 PC에 하나이고 여러 MCP(창 두 개 등)가 함께 쓴다. MCP는 10초마다 생존 신호를 보내고, 붙은 MCP도
  진행 중 요청도 없으면 서버가 스스로 내려간다. 마지막 MCP가 떠나면 종료된다. 검색 주소를 중앙으로 돌려도 파일 서버는 늘 이 PC다.
- `modules/searcher`는 색인·검색, `modules/refinery`는 파일 표 질의다. 구조는 [ARCHITECTURE.md](ARCHITECTURE.md).

## 쓰는 방법

1. 환경을 만든다(저장소 루트에서).

   ```sh
   cd apps
   python -m venv dataportal_search/venv
   dataportal_search/venv/bin/python -m pip install -r dataportal_search/requirements.txt   # Windows: dataportal_search\venv\Scripts\python.exe
   ```

2. 검색 서버 주소를 `NARA_DATAPORTAL_SEARCH_URL`로 준다. 비우면 이 PC의 검색 서버(:8010)다. 중앙 검색 주소는 아직 없다.
3. 서비스키를 대화형 터미널에서 저장한다. 저장소에는 두지 않는다.

   ```sh
   dataportal_search/venv/bin/python -m dataportal_search.mcp.key set
   ```

4. MCP 클라이언트에 등록한다(경로는 바꿔 쓴다). 설정과 다른 클라이언트는 [MCP 안내](apps/dataportal_search/mcp/README.md)를 본다.

   ```sh
   claude mcp add --scope user dataportal \
     -e PYTHONPATH=/path/to/chronicle/apps -e PYTHONIOENCODING=utf-8 \
     -e NARA_DATAPORTAL_SEARCH_URL=<검색 서버 주소> \
     -- /path/to/chronicle/apps/dataportal_search/venv/bin/python -m dataportal_search.mcp
   ```

서비스키는 공공데이터포털 호스트(`apis.data.go.kr`·`api.data.go.kr`·`api.odcloud.kr`)에만 HTTPS로 보낸다. 조회하려는 API마다
포털에서 활용신청이 되어 있어야 키가 동작한다.

## 색인을 직접 갖고 싶다면

색인 생성(`modules/searcher`)은 이 저장소에 있지만 원료인 문서 JSON(`api_storage/<유형>/{api_id}.json`)을 모으는 도구는 없다.
문서 형식 계약은 [searcher README](modules/searcher/README.md)에 있다. 데이터는 기본이 저장소 루트의 `api_storage/`이고
`NARA_DATA_ROOT`로 저장소 밖에 둘 수 있다(검색 설정·searcher·refinery 세 곳이 함께 옮겨 간다).

## 이용허락

문서마다 이용허락범위가 다르다. 서버는 그 표기를 `get_license_report`로 돌려준다. 판정 규칙은 이렇다.

- 한 문서에 이용허락 표기가 여럿이면 가장 엄격한 쪽을 따른다.
- 표기가 없거나 읽지 못하면 재배포 불가로 본다.
- 열린 문서는 `license.redistributable`이 참인 것 하나뿐이다. 이 값이 아니거나 모르면 닫힌 것이다.

중앙 서버를 운영할 때는 `NARA_SEARCH_PUBLIC_VIEW=1`을 켠다(B안). 색인에는 모든 문서를 두되 재배포가 허용되지 않은 문서는 응답에서
설명·요약·필드 설명·예시·분류 같은 본문을 숨기고 `restricted: true`로 표시한다. 호출 명세와 파일 주소는 사용자가 자기 키로
조회하는 데 필요해 남긴다. 이 저장소의 라이선스([LICENSE](LICENSE))는 코드에만 적용되며 포털에서 가져온 데이터와 캡처한 테스트
자료는 각자의 이용조건을 따른다.

## 한계

- 데이터의 최신성은 검색 서버 쪽 마지막 수집 시점에 묶인다. 서버는 저장본의 최신성을 알려 줄 뿐 기관의 현재 값을 보증하지 않는다.
- 서비스키 미설정·API별 활용신청 누락·기관 장애가 있으면 조회가 막힌다. 이때는 값을 지어내지 않고 진단을 돌려준다.
- 도구 설명과 모듈 README는 한국어다. 호스팅 인스턴스와 패키지 배포는 아직 없다.
- 테스트는 가짜 전송으로 오프라인에서 돈다. 특정 기관 API가 오늘 동작함을 증명하지 않는다.

## 테스트

[AGENTS.md](AGENTS.md)의 명령을 본다.
