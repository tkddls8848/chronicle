# Architecture (공개판)

문서 JSON(`api_storage/<유형>/`)을 색인(searcher)해 읽기 전용 검색 서버와 MCP로 내보내고, 파일데이터는 refinery 표로 질의한다.
문서를 수집하는 도구는 이 저장소에 없다(개발판은 별도의 비공개 저장소다).

## 구성

```text
api_storage/<유형>/{api_id}.json ─▶ modules/searcher (색인 생성) ─▶ api_storage/search/index/
file data (포털 내려받기)        ─▶ modules/refinery (요청 시 수신·전처리) ─▶ api_storage/refinery/

apps/dataportal_search
  config.py        서비스 설정 한 곳(저장소 루트·검색 서버 주소·서비스키 위치·파일 서버 고정 주소)
  server/ :8010    검색 서버(loopback). searcher의 공개 component를 읽기 경로만 올린다
  server/files :8011  파일 서버(127.0.0.1 고정). MCP가 `--spawned`로 띄우고 여러 MCP가 공유한다. refinery 질의 component의 허용 경로만 올린다
  mcp/             MCP 서버(stdio 기본). 검색 서버와 파일 서버를 HTTP로 부르고, 명세에 있는 읽기(GET) 연산만 조회한다
```

## 규칙

- 의존 방향은 `modules/ <- apps/` 한 방향이다. 서비스의 `server`와 `mcp`는 서로 import하지 않고 HTTP로만 만난다.
  `modules/searcher`와 `modules/refinery`도 서로 import하지 않는다. 조립점은 `apps/dataportal_search/server/app.py` 하나이고
  두 모듈의 공개 `create_component()`를 문자열로 import해 lifecycle과 API 경로만 연결한다.
- 교차 기능 데이터의 소유자는 하나다. 소비자는 소유자의 문서를 자기 타입으로 좁혀 읽는다.
- 저장소 루트는 `.nara-root` 표식으로 찾는다. 탐색기는 모듈마다 자기 것을 둔 의도한 복제다.
- 검색 서버는 loopback에만 연다. 재배포 불가 문서의 설명 본문은 `NARA_SEARCH_PUBLIC_VIEW=1`(B안, `modules/searcher/backend/public_view.py`)에서
  응답에서만 숨긴다. 색인·순위는 그대로이고 허용 목록으로 투영한다. 꺼져 있으면 응답은 바이트 단위로 같다.
- 이용허락 판정: 여러 표기는 엄격한 쪽, 표기가 없으면 불가다. searcher는 `license.redistributable is True`만 열린 문서로 본다.
- 서비스키는 공공데이터포털 호스트(`apis.data.go.kr`·`api.data.go.kr`·`api.odcloud.kr`)에만 HTTPS로 보낸다.
- 파일 서버는 한 PC에 하나다. MCP는 10초마다 생존 신호를 보내고, 붙은 MCP도 진행 중 요청도 없으면 서버가 스스로 내려간다
  (`server/presence.py`). 확인한 환경은 Windows 11뿐이다.
- 영속 데이터는 루트 `api_storage/`(git 제외)에 둔다. `NARA_DATA_ROOT`로 저장소 밖에 옮길 수 있다. 테스트는 임시 폴더를 쓴다.

## 영속 데이터

| 내용 | 위치 | 쓰는 쪽 |
| --- | --- | --- |
| 문서 JSON | `api_storage/{openapi_new,openapi_old,openapi_link,standard,fileData_api,fileData_csv}/` | 이 저장소 밖의 수집 도구 |
| 색인·카탈로그 | `api_storage/search/index/` | searcher |
| 임베딩 모델(ONNX) | `api_storage/search/models/ko-sroberta-multitask/` | searcher(Hugging Face에서 내려받음) |
| 파일 원본·표·요청 캐시 | `api_storage/refinery/` | refinery |
| 호출 경험·export·서울 일일 장부·사용자 스킬 | `api_storage/dataportal/` | MCP |
| 서비스키·기관키 | 사용자 설정 폴더 `nara/dataportal/` | 사람(`dataportal_search.mcp.key`) |

## 중앙 검색(설계, 아직 없음)

첫 공개 구성은 운영자가 색인을 가진 중앙 검색 서버를 두고 사용자는 자기 PC에서 MCP와 파일 서버만 돌리는 것이다. 설계는 이렇다.

- 바깥에는 HTTPS 프록시 뒤의 게이트웨이(127.0.0.1:8015)만 보이고, 안쪽 검색 서버는 계속 127.0.0.1:8010이다. 게이트웨이는 접근 키·
  한도·경로 허용 목록만 확인하며 검색 서버·MCP를 import하지 않는다.
- 재배포 거름은 중앙 검색 응답 한 곳(B안)에 둔다. 위 `NARA_SEARCH_PUBLIC_VIEW`다.
- 이 저장소에 게이트웨이 코드는 아직 없다. 구현되기 전에는 검색 서버를 바깥에 열지 않는다.

세부 계약은 각 모듈 README(`modules/*/README.md`, `apps/dataportal_search/mcp/README.md`)가 소유한다.
