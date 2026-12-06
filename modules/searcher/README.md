# Nara Search

공공데이터 API 문서를 BM25/CJK bigram과 ONNX Runtime+FAISS로 검색하는 FastAPI
서비스다. 임베딩 모델은 `jhgan/ko-sroberta-multitask` 그대로이며, tokenizer와
token-level ONNX graph 뒤에 mean pooling·L2 정규화를 적용한다. 포트는 `8000`이며
데이터는 저장소 루트 `api_storage/`에서 읽는다.

입력 유형·명세 해석은 [색인·검색·의미 계약](#색인검색의미-계약)을 따른다.
상세의 파일데이터 연산은 내려받기 URL·`GET`, 표준데이터의 방식은 `UNVERIFIED`다.
`freshness.index_status`는 색인할 때 저장한 원문 체크섬과 현재 원문을 비교한 결과다.
`status`는 그 결과에 수집 당시 차기 등록 예정일도 반영한다. 한국 날짜로 예정일 다음 날부터
`status: stale`, `source_status: overdue`로 알리며 기관 갱신 여부는 미확인이다. 체크섬 일치는 기관 자료의 최신성을 보장하지 않는다.

파일데이터(두 유형 모두) 상세의 `file_profiles[]`는 파일명(`name`)·분석 시점/모드/상태·형식/인코딩/크기·관측 행 수·컬럼 통계(`top_values` 최대 5개)·상수 컬럼·표본 행(최대 20행, 셀 200자)을 제공하며 없으면 모든 유형에서 빈 리스트다.
컬럼 이름·상수 값은 별도 검색 청크와 BM25 메타데이터에 반영한다. `mode=sample` 통계는 관측 표본 범위이며, 누락·잘못된 통계는 `null`로 남긴다.

통합 실행에서는 따로 띄우지 않는다. `backend/component.py`의 `create_component()`가 API 경로만
내보내고(단독 UI·정적 파일은 빼고), 두 서비스가 각자 같은 프로세스에 붙인다.

- dataportal 검색 서버(`python -m dataportal_search.server`, :8010): 읽기 경로
  (`/health`·`/search`·`/services/{id}`·`/relations`·`/catalog`)만 남기고 `/build`는 빼서 붙인다.

그래서 색인이 메모리에 두 번 올라간다. 아래 단독 실행은 이 모듈만 개발·확인할 때 쓴다.

조립된 서버의 `/health.warming`은 백그라운드 카탈로그 저장본 서명 확인·필요 시 재생성이 진행 중이라는 뜻이다.
체크섬은 요청한 문서 ID의 열만 조회하므로 전량 미리 읽기가 없다. 저장본이 유효하면 카탈로그 행도 미리 읽지 않는다.
평가·부하 측정은 `warming`이 거짓이 된 뒤 시작한다. 이 값은 BM25·항목 검색의 준비 완료를 보장하지 않는다.

런타임 메타데이터는 `api_storage/search/index/`의 SQLite 산출물에서 필요한 행만 읽는다.
`metadata.sqlite3`의 `documents`는 문서당 한 행, `chunks.ordinal`은 FAISS 벡터 순번(0부터)이다.
청크는 문서 ID와 청크 유형·순번·텍스트 해시만 저장하고 검색 후보를 문서 표와 조인한다.
빌드 전용 `build_inputs`는 원문 바이트 해시·정규화 원문 체크섬·청크 텍스트·질문 적용 집계를
문서 행에 결속한다. 기본값인 `run_build(incremental=True)`는 완료 manifest의 `rules_fingerprint`가 같을 때
동일 원문의 JSON 파싱·의미 판정·BM25 입력·청크 생성을 건너뛴다. JSON 공백만 바뀌면 파싱 후
정규화 체크섬을 비교해 판정·청크 결과를 재사용한다. 새 문서와 변경 문서는 계산하고 삭제 문서는
새 산출물에서 제외한다. 파일 탐색·원문 읽기/해시·SQLite 쓰기·FAISS 전체 재구성은 남는다.
규칙 지문은 catalog 소스/지역표, 빌드·생성 질문 관련 소스와 청크 설정, 실제 선택한 질문 기록을
포함한다. 관련 코드·설정·질문이 바뀌거나 manifest/캐시가 없으면 전체 계산한다.
`run_build(incremental=False)`로 재사용 없이 문서 파생 결과를 다시 계산할 수 있다.
양쪽 모두 같은 텍스트 해시의 벡터는 재사용하며, `build_manifest.json`에 규칙 지문과
문서 `reused`/`calculated` 수를 기록한다. 캐시는 런타임 검색이 읽지 않는다.
BM25는 문서를 한 행씩 읽어 기존 배열 역색인을 만들며 문서 본문 dict 전체를 보관하지 않는다.
문서 ID와 정규화한 주제 네 필드만 재사용하고 최종 후보의 전체 메타데이터를 일괄 조회한다.
FAISS 적중 청크도 순번을 모아 일괄 조인하며 같은 문서 JSON은 요청 안에서 한 번만 해석한다. BM25 토큰화 비용은 첫 준비 때 남아 있다.

`field_providers.sqlite3`는 정규화한 출력 이름, `catalog_listing.sqlite3`는 목록 순번으로 조회한다.
`/catalog`는 같은 JSON 계약을 64KiB 단위로 전송하며 전체 목록 객체·응답 bytes를 캐시하지 않는다.
선택 카탈로그는 `catalog.sqlite3`에서 service/endpoint/field ID로 읽는다. 원문 대체 경로의 임시 문서·생성 질문도 SQLite로 좁혀 읽는다.
선택 카탈로그 입력을 갱신한 뒤에는 `python -m backend.catalog.data_loader --data-dir <data> --output <index>/catalog.sqlite3`로 오프라인 가져오기를 수행한다.
스레드마다 읽기 전용 연결(`mode=ro`, `query_only`, 연결당 페이지 캐시 8MiB, mmap 비활성)을 풀 스레드 수명 동안 재사용하므로 여러 프로세스가 같은 파일을 읽을 수 있다.
목록 HTTP 스트림은 응답 전용 연결과 읽기 트랜잭션을 사용한다. SQLite 작성자는 트랜잭션으로 교체하며, FAISS·완료 manifest와의 다중 파일 교체는 여전히 비원자다.
색인 파일의 삭제·이동·실데이터 변환은 모든 독자·빌더를 중지한 뒤 수행한다.

옛 `metadata.jsonl`·`vector_metadata.jsonl`을 읽는 런타임 호환 경로는 없다. 기존 배포는 색인을 다시 만들어 바꾼다.
변환 도구는 저장소에 두지 않는다.

## 실행

```powershell
cd C:\chronicle\modules\searcher
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

`http://127.0.0.1:8000/`의 단독 UI에서 인덱스를 빌드할 수 있다. UI와 API가 같은 origin이라
CORS를 열지 않는다(열면 다른 웹페이지가 `/build`를 부를 수 있다). 위 명령처럼 `127.0.0.1`에 바인딩한다. 모델이나 FAISS
인덱스가 없어도 lexical 검색은 동작한다. 첫 vector 기동이나 build 때 필요한 ONNX
graph와 tokenizer만 루트 `api_storage/search/models/ko-sroberta-multitask/`에 내려받는다. 서비스 런타임에는
torch·transformers·sentence-transformers가 필요 없다.

기존 SentenceTransformer로 만든 FAISS 인덱스와 질의 10개의 상위 20 순서가 완전히
같음을 확인했으므로, 런타임 교체 때문에 인덱스를 다시 빌드할 필요는 없다. corpus가
바뀐 경우에만 평소처럼 `POST /build`를 실행한다.

GPU build는 CPU `onnxruntime`을 CUDA provider package로 교체한 환경에서만 열린다.

```powershell
.\venv\Scripts\python.exe -m pip uninstall -y onnxruntime
.\venv\Scripts\python.exe -m pip install -r backend\requirements-gpu.txt
.\venv\Scripts\python.exe -c "import onnxruntime as o; print(o.get_available_providers())"
```

마지막 출력에 `CUDAExecutionProvider`가 없으면 GPU build 요청은 즉시 실패한다. 목록에 있어도 CUDA·cuDNN
라이브러리를 못 찾으면 ONNX Runtime은 CPU 세션을 만드는데, 이때도 CPU로 이어 돌지 않고 빌드가 오류로 끝난다.

## API

| 메서드 | 경로 | 설명 |
|---|---|---|
| `GET` | `/health` | 데이터·모델·인덱스 상태 |
| `POST` | `/search` | `{query, top_k, use_vector, callable?, region_code?, period?, sweepable?, doc_type?}` 검색. 결과마다 `facets`, fileData_csv에만 `file_info`(화면 `extension`, 기관 자체 제공이면 `delivery=agency`와 검증된 `agency_url`), 선택 응답 `guidance_candidate` |
| `POST` | `/build` | 백그라운드 인덱스 빌드 |
| `GET` | `/build/status` | 빌드 진행률 |
| `GET` | `/catalog` | 문서 목록(행마다 `redistributable`) |
| `GET` | `/services/{service_id}` | 문서 상세(`endpoints[].url`·`semantics`, 인자의 `example`·`semantic`, `freshness`, 화면의 `registered_at`·`update_cycle`·`next_registration_date`·`info_url`, 파일의 `file_info`(`extension`·`total_rows`) 포함) |
| `GET` | `/relations?ids=...` | 문서 관계 |

검색의 파일 정보는 순위를 정한 뒤 저장 문서에서 상세와 같은 규칙으로 읽고, 기관 제공 문서에만 상세와 같은 검증된 기관 주소를 싣는다(MCP 카드는 주소를 판별에만 사용). 포털 제공 표시·전체 행 수를 `file_info`에는 내지 않으며, 색인한 전체 행 수는 아래 `coverage_summary`에 표시한다. 표시가 없으면 미확인이며 기관 자체 제공도 포털 사본이 있을 수 있다. 파일 정보를 표시하려고 파일을 내려받지 않는다.

### 범위 색인과 BM25 출력 필드

빌드의 `metadata.sqlite3` 문서 행에 `coverage`와 `fields`를 저장한다. Search가 소유한 파생 정보이며
crawler 문서·원본을 변경하거나 외부 API·파일을 요청하지 않는다. 검색 카드에는 최대 160자의
`coverage_summary` 한 줄, 상세에는 `coverage` 전체를 제공한다. 예: `지역 시군구 단위 · 월별 · 약 12,000행 · 매월 갱신`.
색인에 범위가 없는 이전 카드에는 `범위 미확인`을 표시한다. 상세는 현재 저장 문서로 계산하므로
재색인 전에는 카드와 상세의 범위가 다를 수 있다.

`coverage`의 계약은 다음과 같다.

| 칸 | 값과 근거 |
| --- | --- |
| `region.level` | `sido/sigungu/emd/address/coordinate/none/unknown`. 응답 필드·JSON-LD 변수·표준 항목과 요청 인자의 이름·설명, 요청 예 값의 모양. 행정코드 5/10자리는 지역 코드 역할을 먼저 확인하고, 좌표는 위도·경도 쌍이 있어야 한다 |
| `region.evidence`, `region.declared` | 차원 근거의 필드 이름 목록, 원문 `공간범위`. 주소 열만으로 시군구를 추론하지 않는다 |
| `region.provider_region` | 지자체·교육청을 유일하게 해석할 때 `{code, name}`, 그 외 `null`. 제공기관 지역이며 실제 행의 지역을 보장하지 않는다 |
| `time.granularity` | `year/month/day/none/unknown`. 유효한 날짜/연월 예 값이 이름보다 먼저다. 등록·수정·갱신·생성 같은 메타 날짜와 차원 이름을 포함한 수량 열은 제외한다 |
| `time.evidence`, `time.declared` | 필드 이름 목록, 원문 `시간범위` |
| `time.update_cycle`, `time.next_update` | 원문 `업데이트 주기` 또는 `갱신주기`, `차기 등록 예정일` |
| `measures` | 기존 Search 수치·단위 판정으로 확인한 `{name, unit}` 최대 8개. 단위 미확인은 빈 문자열 |
| `rows` | 수집 당시 `전체 행`/`전체행`의 비음수 정수, 미확인은 `null`. 표본 행 수로 대체하지 않는다 |
| `basis` | 관측값이 있는 성공 `file_profiles`는 `profile`, 그 외 `metadata` |

일반 스키마 어휘는 `catalog/document_coverage.py`의 `SCHEMA_TERMS` 한 표에 둔다.
영문 어휘는 camelCase·밑줄을 나눈 낱말 경계에서 읽고, 행정 차원 이름의 공백·가운뎃점·슬래시는 허용한다.
근거가 없으면 `unknown`이며, `none`은 선언이 `없음/해당없음`을 명시한 경우만 사용한다.
여러 차원이 있으면 지역은 읍면동→시군구→시도→주소→좌표 순으로 표시하고 근거 이름은 모두 남긴다.
기간은 가장 세밀한 단위를 표시한다. 선언한 지역·기간은 원문을 보존하며 값 존재를 추측하지 않는다.

`file_profiles`의 성공한 컬럼에 관측값이 있으면 해당 차원은 메타데이터보다 우선한다.
`region.observed_values` 최대 20개와 동일 기간 단위의 `time.observed_min/observed_max`를 추가하며
`top_values`·표본 행·최소/최대에서 얻는다. 이는 관측 표본 범위다. 다른 파일·연산의 행들을 서로 결합하거나
전수 범위로 확장하지 않는다. 실패·빈 프로파일은 근거로 쓰지 않는다.

지역 참조표 `catalog/coverage_regions.json`은 MCP 지역표 전체(현행·former, 검증 여부 포함)의
Search 내부 복제다. 출처·복제 이유는 `coverage_regions.py`에 적는다. 새 행정구역을 외부 조회하지 않는다.
기존 질의 해석의 지역 낱말을 유일한 시도·시군구로 좁힌 뒤, `coverage`가 있는 문서는
질의 지역과 제공기관 지역이 행정 위계의 다른 가지에 있으면 정렬 점수를 약하게 감점한다.
같은 단계는 코드가 다르면 충돌이고, 시도와 시군구의 비교는 시군구의 상위 시도가 다를 때만 충돌이다.
상위 시도는 이름으로 확정한 지역 행의 코드 앞 두 자리와 일치하는 지역표의 유일한 시도 행에서 얻는다.
현행·옛 이름은 기존 이름 해석 규칙(정식 전체 이름 우선, 아니면 현행 행 우선)을 따르며 코드를 현행으로 바꾸지 않는다.
같은 지역·그 상하위 지역, 유일하게 해석하지 못한 지역,
그리고 `전국` 선언과 질의 지역 단계 이하의 지역 차원이 함께 있는 문서는 감점하지 않는다.
원 점수·후보는 보존한다. 범위 색인이 없는 옛 문서는 기존 지역 충돌 필터를 따른다.

#### 후보의 요청 범위 사실 `scope_check`

`POST /search` 응답 끝에 `scope_check`가 붙는다(`catalog/scope_eligibility.py`). 순위가 정해진 뒤 돌려준 후보
(안내 후보 포함)가 요청한 지역·기간을 덮는지만 읽기 전용으로 계산하며 순위·점수·후보는 바꾸지 않는다.
계산이 실패하면 `{"state":"unavailable"}`로 대체하고 검색 결과는 그대로 돌려준다. 항목 검색(`include_detail_items`)을
켜고 꺼도 값이 같고, 목록 항목은 범위를 검사하지 않는다.

- 판정 대상은 이번에 돌려준 후보뿐이다(`universe=retrieved_candidates`). 수집 자료 전체를 검사하지 않으므로
  `inventory_complete`는 항상 `false`이며, 이 필드로 「수집 범위에 자료가 없다」고 말하지 않는다.
  `universe=eligible_collection`은 전체 문서 목록·세대·신선도 결속이 갖춰지기 전에는 켜지 않는다.
- 요청 쪽은 명시 표기만 읽는다. 지역은 질의 지역 낱말이 옛 이름·동명과 갈리지 않는 유일한 현행 시도·시군구일 때
  (`query_scope_region`), 기간은 연·연월·날짜·`부터…까지` 닫힌 범위일 때(`scan_periods`)다. 상대 시점, `이후`처럼
  열린 범위, 연이 없는 월·일이 섞인 표기는 연 단위로 넓히거나 풀지 않는다(`resolved:false` + `reason`).
- 문서 쪽 근거는 닫힌 선언만이다. 공간범위 선언 전체가 전국이거나 이름 하나의 현행 지역이고
  (`declared_region`), 시간범위 선언 전체가 닫힌 연·연월·날짜 범위일 때(`declared_time_span`)만 비교한다.
  제공기관 소재지, 관측 표본(`observed_*`), 스키마 차원(`level`·`granularity`), 옛 이름, 일부 이름, 여러 지역,
  `현재`·`기준`이 붙은 선언은 `unknown`이다. 선언 끝보다 나중인 기간은 갱신 주기·차기 등록 예정일이 선언돼 있으면
  갱신됐을 수 있어 `unknown`이다(선언 시작보다 앞선 기간은 `disjoint`다).
- 문서별 관계는 요청한 차원 중 하나라도 선언과 서로소이면 `disjoint`, 요청한 차원이 모두 `covers`·`overlaps`이면
  `compatible`, 그 밖은 `unknown`이다. 응답은 `documents{checked,compatible,disjoint,unknown}`와 차원별
  `covers/overlaps/disjoint/unknown` 수, `requested_scope`, `limitations`를 낸다. `covers`도 범위를 선언했다는 뜻이며
  정답 값이 있다는 보장이 아니다.

#### 범위 지도 `coverage_map`

「이 지역을 덮는 문서는 이 집합이 전부」를 말하기 위한 색인 산출물이다(`catalog/coverage_map.py`). 검색 응답에는 아래
「지역 목록 `region_inventory`」로만 연결한다. 판정은 구조(제공기관의 행정 단위 해석, 열의 값 모양, 선언 구조)로만 하고
기관·문서·키워드 분기를 두지 않는다. 문서별 `region_scope`(색인 문서 행)를 만들고, 같은 `write_metadata` 트랜잭션에서
`metadata.sqlite3`의 세 표(`coverage_map_documents`·`coverage_map_regions`·`coverage_map_meta`)를 다시 쓴다. `run_build`는
증분 재색인에서도 이 표를 새로 쓴다.

| 칸 | 근거와 말할 수 있는 것 |
| --- | --- |
| `declared` | 문서의 `공간범위` 선언 전체가 전국(`KR`)이거나 이름 하나일 때. 덮음 확인이자 상한 |
| `observed` | 파일 프로파일의 지역 열 값(앞 두 낱말 `시도 시군구`, 아니면 첫 낱말)이 하나의 지역으로만 읽힐 때. 주소 앞 우편번호 머리표기와 한글 뒤 로마자 병기는 떼고, 개편 전후 두 행이 계보로 같은 현행 행이면 그 행이다. 표본이라 있음의 증거(하한)이고 배제 근거가 아니다 |
| `jurisdiction` | 제공기관이 지자체·교육청으로 유일하게 풀리거나, 지자체 이름(시·군·구·시도 이름 그대로, 동명이면 제외)으로 시작하는 산하·소속 기관일 때. 「그 지역 자료일 가능성」(상한)이며 덮음의 증명이 아니다 |
| 관측 기간 | 날짜 열의 역할이 `observation_period/time`으로 확인되고 값이 둘 이상 갈릴 때의 최소·최대(`start`·`end`·`unit`). 속성일·자료 이력·한 값뿐인 열·역할 미확인 열은 쓰지 않아 `null`(`unknown`) |

색인 문서 행의 `region_scope`는 칸 하나를 `기본문자+코드[<옛 코드]` 문자열(`D`선언·`O`관측·`J`소관)로 적어 payload가 부풀지 않게 한다. 관측 기간은
`coverage_map_documents.period_start/end/unit`에 저장하며(`null`=unknown) `lookup`의 확인·소관 목록 행에 `period`로 싣는다(확인된 문서만).

행정구역 표는 `coverage_regions.json`(현행 16시도·269시군구 + 개편 전 시도 포함, 위 복제표)을 그대로 쓰고, 개편 이름 계보
`region_lineage.json`(출처·확인일·`verified:false` 표기)을 더한다. 계보는 표의 `valid_until` 옛 행 전부를 덮는다. 옛 광주·전남은
같은 끝 이름의 `전남광주통합특별시` 행으로, 갈라진 옛 인천 구는 개편 구 전체로 잇는다(상한을 넓히는 방향). 이어진 칸은 `former`에
옛 코드를 남긴다. 세종은 시도·시군구가 한 쌍이라 시도 행 하나(`36000`)로 묶어 어느 단위로 물어도 같은 문서가 나온다.

`lookup(metadata_path, code, unit, sources=None)`(`unit`은 `sido`·`sigungu`, 옛 코드도 계보로 풀린다)는 문서를 한 번만, 아래 순서의
첫 칸에 넣는다. `confirmed`(선언·관측이 그 지역이거나 하위 지역; `relation` exact/inside, `via`)·`jurisdiction`(나머지 중 소관이 그 지역·
하위 지역)은 목록이고, `ancestor`(상위 지역·전국 선언: `nation`·`declared_or_observed`·`jurisdiction` 수)·`other_regions`(선언·소관 상한이
있는데 모두 다른 가지)·`unknown`(선언·소관이 없어 배제할 수 없는 범위 미상. 다른 지역 관측만 있는 문서도 여기)은 수다. 다섯 칸의 합이
`population`이다. `map`은 `generation`(문서 `(api_id, source_checksum)` 목록의 해시)·`complete`·`reasons`·`documents`·`mapped`이며,
저장 세대가 현재 문서와 다르거나(`generation_mismatch`)·지역표가 바뀌었거나(`region_table_changed`)·지도가 없으면(`map_missing`)
`complete:false`다. 완전하지 않은 지도의 `unknown`·`other_regions`로 「없음」을 말하지 않는다.
`cache=True`(검색 경로)는 색인 파일이 바뀌지 않는 동안(SQLite 변경 횟수·크기·수정 시각) 세대 해시를 다시 계산하지 않고, `other_regions`·`unknown`은 칸에 든 문서만 읽고 전체 수에서 뺀다.

#### 지역 목록 `region_inventory`

`POST /search` 응답에 질의 지역이 시도·시군구 하나(`query_scope_region`: 옛 이름·동명과 갈리지 않는 현행 지역)로 정해질 때만 `region_inventory`가
붙는다(`catalog/region_inventory.py`). 「이 지역의 자료는 이 N건이 전부」를 모델이 직접 보게 하는 닫힌 목록이며, **서버는 「없음」을 판정하지 않는다**.
문서가 그 지역의 어떤 대상을 재는지는 구조로 증명되지 않으므로 대상 일치는 목록 전체를 본 소비자가 판단한다. 검색 순위·점수·후보·`scope_check`는 바꾸지 않는다.

- 모양: `{version, region{code,name,unit}, map{generation,complete}, counts{confirmed,jurisdiction,parent_region,nation,other_regions,unknown_scope},
  order, bands{high,low,none}, documents{confirmed[],jurisdiction[]}, parent{code,name,count}|null, offset, truncated, next_offset[, doc_types]}`.
  목록 행은 `service_id`·`name`·`doc_type`·`relation`(exact/inside)·`basis`(declared·observed·jurisdiction)·`position`(정렬된 한 줄의 0부터 번호)·
  `relevance_band`(`order=relevance`일 때)이며 관측 기간이 확인된 문서만 `period`가 있다. `documents`는 종류별로 나뉘지만 쪽의 순서는 `position` 한 줄이다.
  `parent_region`은 상위 지역 선언·관측·소관 문서 수, `nation`은 전국 선언 수, `unknown_scope`는 범위 미상(지도로 배제할 수 없는 문서) 수다.
- 목록은 검색 순위로 자르지 않는다. 확인·소관을 섞은 하나의 열을 질의 관련도 순으로 정렬해 `region_inventory_offset`·
  `region_inventory_limit`(기본 200, 최대 1000)으로 나누며 같은 질의·같은 색인 세대에서는 어느 쪽을 몇 번 받아도 같다. `next_offset`으로 이어 받는다.
  **순서만 관련도로 정하고 집합·`counts`·완전성은 정렬과 무관하다.** 관련도는 `LexicalRetriever.relevance`가 이미 만든 BM25 역색인에서 목록 문서의
  줄만 읽어 정한다(새 후보 검색·모델 호출 없음). 주제 낱말은 질의 낱말(조사 한 글자 뗀 낱말 안쪽 bigram) 중 코퍼스 문서의 2% 이하에 나오는 것이고
  지역 낱말·동의어 확장은 검색과 같다. 구간은 낱말이 하나도 안 걸리면 `none`, 걸리고 주제 낱말 IDF 몫(coverage)이 같은 질의로 코퍼스 전체를 검색한 상위
  10건의 coverage 중앙값 이상이면 `high`(그 중앙값이 0이면 낱말로는 `high` 없음), 그 사이는 `low`다. 같은 검색의 벡터·BM25 후보로 이미 뽑힌 문서는 낱말이 안 걸려도
  `high`다. 구간 → 검색 후보 → BM25 점수 → `service_id` 순이다. `order`는 `relevance`이고 `bands`는 목록 전체의 구간별 건수(합=확인+소관 수)다.
  질의에 주제 낱말이 없거나 계산이 실패하면 `order:"service_id"`(확인·소관 순 service_id)이고 `bands`·`relevance_band`가 없다. 시도 요약은 문서가 없어 둘 다 없다.
  `none`은 낱말이 색인 필드(제목·설명·키워드·열 이름·생성 질문 등)에 안 걸린 문서라 의미만 맞는 문서는 놓칠 수 있다. 서버는 이것으로 「없음」을 판정하지 않는다.
- 지역은 가장 구체적인 것으로 정한다(`coverage_regions.inventory_region`): 시도와 시군구를 함께 말하면 시군구다. 검색의 시군구 이름 읽기(`search/place_names.DISTRICT_PROVINCES`)는
  행정구역 표(`coverage_regions`)의 시군구 이름 전부(옛 이름 포함)를 표에서 만들어 조사가 붙어도(「달성군에」) 지역 낱말로 읽는다. 줄기만 쓰는 낱말(`SIGUNGU_STEMS`)은 그대로다.
  개편 전 이름만 유일하면 계보로 현행에 이어 `region.name`=현행 이름·`former_name`=옛 이름이고, 시도와 시군구의 조합이 이름으로도 계보로도 맞지 않을 때만 내지 않는다.
  시도 질의는 `region_inventory_offset`을 명시하지 않으면 문서 없이 `counts`·`children`(하위 시군구별 건수)·`sido_level_only`·`documents_listed:false`·`next_offset:0`만 낸다.
- 요청 필드 `doc_type`은 목록·수를 그 유형 안의 닫힌 집합으로 좁힌다. 공개 거름(`NARA_SEARCH_PUBLIC_VIEW=1`)이 켜져도 `counts`·`bands`·순서는 수집 전체 기준 그대로고
  비재배포 문서 행만 `service_id`·`doc_type`·`name`·`position`·`relevance_band`와 `restricted`로 좁아진다.
- 지도가 현재 색인과 맞지 않으면(`generation_mismatch` 등) `{region, map{complete:false, reasons}}`만 낸다. 지도가 없으면 필드를 내지 않는다.
  계산이 실패하면 `map.reasons=["unavailable"]`로 완전하지 않다고만 알린다. 지역이 모호하면 내지 않는다.
- 목록 항목(`detail_items`)의 보강 결과(`<목록 폴더>/enrichments/<id>/results.jsonl`, 형식은 crawler 소유)는 `catalog/enrichment_results.py`가
  필요한 칸만 좁혀 읽고, 목록 builder가 항목 식별자(`item_id`)로 행에 결속한다(`enrichments{id:{status,values,collected_at}}`). 보강 id·필드 이름으로 분기하지 않는다.
  보강의 `ok` 값 행이 모두 기간 모양(시점 둘 — 연·연월·연월일·`연 n/m`(m은 12의 약수) — 과 시점 아닌 짧은 문자열 하나 이하)이면 그 보강은 기간 보강이고
  공통 칸 `period:[{cycle?,start,end}]`(여러 주기 행은 모두, 시점은 이른 쪽이 start)와 `period_as_of`(결과 수집일)를 둔다. **칸 없음은 미확인**(결과 없음·`failed`·`pending`)이고
  `period:[]`는 그 기간 보강이 자료 없음(`no_data`)으로 확인한 항목이다. 기간 모양이 아닌 보강 값은 저장만 하고 읽지 않는다. 결과가 바뀌면 행이 같아도
  `inputs[].enrichment_hash`가 달라져 파생 세대를 다시 만들며(토큰은 재사용) 결과 파일이 없으면 기존 입력·세대와 같다. 세대 manifest의 `enrichment_coverage`가
  목록·보강별 `{ok,no_data,failed,items,period}`를 담고, `/search`의 `detail_items_status.enrichment_lists[]`가 검색된 목록의 같은 수치(`period` 제외)를 낸다.
  질의에서 기존 `scope_eligibility.requested_scope`가 하나의 기간(명시 연·연월·날짜)을 정하면 카드와 `same_title_alternatives`에 `period_fit`을 붙인다:
  요청 전체가 어느 기간 행 안이면 `covers`, 모든 행이 요청보다 먼저 끝나면 `ends_before`·나중에 시작하면 `starts_after`, 일부만 겹치거나 행마다 갈리거나 미확인이면 `unknown`
  (기간 보강이 있는 목록의 카드만, 없는 목록에는 붙이지 않는다). 순위는 바뀌지 않는다. 끝 시점은 `period_as_of`의 수집일 기준이라 그 뒤 갱신된 표의 값은 모를 수 있다.
  운영 반영은 목록 builder 재실행뿐이다(`python -m backend.indexing.detail_list_builder`).

`fields`에는 응답 이름·설명, `jsonld_datasets[].variableMeasured` 이름·설명,
`standard_grid_table[].항목명`·설명을 중복 제거해 넣는다. 별도 검색 슬롯이 아닌 문서 BM25의 한 칸이다.
소수 가중치를 토큰 빈도에 곱하며 기존 문서 길이 정규화를 유지한다. 임베딩 청크·텍스트 해시는 바꾸지 않는다.

| 환경변수 (Search 설정) | 기본값 | 끄기 |
| --- | --- | --- |
| `NARA_SEARCH_BM25_FIELDS_WEIGHT` (`BM25_FIELDS_WEIGHT`) | `0` (검색 평가 dev에서 도달률 개선 없음) | `0`보다 크면 fields TF를 더함 |
| `NARA_SEARCH_BM25_QUESTIONS_WEIGHT` (`BM25_QUESTIONS_WEIGHT`) | `1.0` | `0`이면 questions TF를 제외 |
| `NARA_SEARCH_COVERAGE_REGION_PENALTY` (`COVERAGE_REGION_PENALTY`) | `0.3` (정렬 점수 30% 감점, 0~1로 제한, 검색 평가 dev 조정값) | `0`이면 새 지역 감점 해제 |
| `NARA_SEARCH_PUBLIC_VIEW` (`PUBLIC_VIEW`) | `0`(꺼짐, 응답은 바이트 단위로 같음) | `1`이면 `backend/public_view.py`가 바깥 응답(`/search`·`/services/{id}`·`/relations`·`/catalog`)에서 `license.redistributable`이 `true`가 아닌 문서의 설명 본문을 허용 목록으로 숨기고 `restricted:true`를 붙인다. 호출 명세와 파일 주소는 남긴다. 중앙 서버만 켠다 |

범위·필드 칸을 채우려면 기존 `POST /build` 또는 이 폴더에서
`.\venv\Scripts\python.exe -c "from backend.indexing.index_builder import run_build; run_build()"`로 재색인한다.
모델 조건과 청크 텍스트가 같으면 기존 벡터를 재사용한다. 이후 아래 명령은 빌드 산출물만 읽어
유형별 level·granularity 분포와 각각의 unknown 비율(0~1)을 JSON으로 출력한다.

```powershell
.\venv\Scripts\python.exe -m backend.indexing.coverage_report
# 격리된 빌드 산출물도 가능
.\venv\Scripts\python.exe -m backend.indexing.coverage_report --metadata C:\path\metadata.sqlite3
```

검색 결과와 `guidance_candidate`의 `description_snippets`는 질의에 맞는 설명 구간 최대 2개다.
`[{"offset": 160, "text": "…"}]` 모양이며 각 text는 최대 160자의 연속된 설명 원문이다(요약·재작성 없음).
설명은 색인의 옛 값 대신 현재 상세와 같은 출처·HTML/공백 정리 규칙으로 읽고, offset은 그 상세
`description`의 0부터 시작하는 문자 위치다. BM25의 `query_tokens`·`tokenize`로 겹치는 서로 다른 토큰을
세어 고르고, 맞는 토큰이 앞 80자에 이미 모두 있거나 맞는 토큰이 없으면 필드 자체를 생략한다. 겹치는 구간과
이미 보인 토큰만 반복하는 구간은 더 싣지 않는다. MCP `get_api_detail(text_offset=offset)`과 좌표가 같다.
검색 시점에 만드는 표시이므로 색인 재생성은 필요 없다.

인자·출력값·연산의 의미(`semantic`·`semantics`)와 문서 요약(`facets`)은 `backend/catalog/semantics.py`가
판단한다. 입력은 crawler가 옮긴 예시값·기존 이름 사전·설명 표현을, 출력은 아래 일반 규칙을 근거로 삼는다.
출력값은 날짜·시각과 그 조각(`date`, `granularity`), 식별자(`identifier`),
등급·상태·구분(`category`), 방향(`direction`, 풍향·방위), 위경도·평면 좌표·예보 격자(`region`의 `latlon`·
`projected`·`kma_grid`, `axis`), 측정값(`numeric`)을 구분한다. 측정값은 단위(`unit`), 단위를 값으로 담은 같은 행의 열
(`unit_field`, soxRst ↔ soxUnit), 더해서 뜻이 없는 양(`additive: false`: ppm·%·℃·hPa·EL.m·'/' 단위, 평균·농도·율·지수·
최고/최저·단가·요금·기온·습도·속도)을 함께 낸다.
초·분 단위의 도착예상·도착예정·남은 시간도 대상별 값이므로 `additive: false`다.
시간 단위만으로 비가산을 정하지 않으며 누적 작업시간의 기존 판정은 유지한다.

출력 수치 의미의 `measure_role`은 `quantity`·`measure`이고 `role_evidence`는
`description`·`unit`·`structure`·`name`이다. 설명 문법으로 확인한 역할만 `description`이며,
설명이 없는 기관의 한글 열 이름에도 같은 문법을 적용한다. 원·명·건 같은 단위뿐 근거는
`unit`과 `additive=null`로 남긴다. 영문 약어·숫자 형식은 확인 근거가 아니다.
소비자는 확인된 역할만 자발적으로 집계하고, 기존 기간·단위·분류·관계의 보류 조건을 함께 적용한다.
역할과 가산성은 같은 측정 대상을 기준으로 정한다. 구간·계급별 빈도와 조건을 만족한 대상 수는
조건의 극값 한정과 구별하며, 행별 극값인 측정량은 수량 접미사가 있어도 자동 합산하지 않는다.
평면 문서 상세의 역할·가산성은 조회 때 계산하므로 이 값의 반영에 재색인은 필요하지 않다.

설명의 마지막 역할이 시각·일시·날짜·시분이나 HHMM 형식의 시간이면 앞의 기온·풍속 같은 측정 낱말로 수치 역할을 주지 않는다.
기존 날짜·시각 의미로 제공하며, 운영시간(분)·소요 시간·강수 계속시간(hr)처럼 길이를 재는 값은 측정값으로 구별한다.
대상 하나의 하중·적재능력·정격 용량은 단위나 허용/제한 접두가 없어도 `additive: false`다.
수행한 중량·단위 없는 생산량처럼 합산할 축이 불명인 값은 `additive: null`로 두며, 건수·금액·인원·총량은
`additive: true`로 밝힌다. 근거는 기존 `evidence`와 원 설명·단위다. 수량을 밝힌 설명에 이름의 약어로 비가산을 덧씌우지 않는다.
공급량·사용량·소비량·운송량도 수행한 양으로 읽는다. 사용량 끝의 글자를 대상의 용량으로 읽지 않으며,
저장 용량·허용량과 평균·최대·누적·기간 한정의 기존 비가산·불명 규칙은 유지한다.
측정 항목·지표의 이름 열은 `category`의 `role: measurement_axis`다. 지표나 단위가 다르면 통합 크기 비교를 보류한다.
날짜의 관측·측정·통계·집계·기준 설명은 연·월이면 `role: observation_period`, 일·시각이면 `observation_time`이다.
자료 수정·갱신·등록 시각과 자료 변경 구분은 `role: history`, 행 식별자는 `identifier`로 구분한다.
업무 사건 날짜의 `role: event`는 유지한다. 이력·사건·역할 미확인 날짜와 개별 관측 시각은 분류 집단의 자동 경계가 아니다.
가산성과 극값 비교는 별개다. 같은 지표·단위의 시계열은 비가산이어도 최소·최대와 관측 시점을 비교할 수 있다.
저수량·재고·보유 수량 같은 시점 값은 `numeric.temporal_kind: stock`으로 밝힌다.
대상 간 가산성이 true여도 여러 관측 시점을 합산하는 근거가 되지 않는다.
월말·기준 시점의 대상 인원도 `stock`이다. 사람을 세는 「…자수」에 시간·발생량 근거가 없으면 가산성을 미확인으로 두며,
기간에 실제 발생한 건수·지급 총액과 구별한다. 제도 기준금액·단가·한도는 `temporal_kind: reference`,
`additive: false`로 보내 같은 통화의 실제 지급액과 구별한다.
출력 판단에는 같은 연산의 출력 열과 문서 `info`의 설명·유의사항, 연산 설명을 함께 전달한다.
문서의 「항목: 값 나열」과 특정 열의 단위 선언은 이름 또는 짧은 설명이 유일하게 대응할 때만
분류·지표 축과 단위로 결속한다. `document_evidence`에 원문 근거를 남기고, 단위가 충돌하면
단위를 고르지 않고 `unit_conflict`를 낸다. 같은 설명의 열이 여러 개면 단위를 전파하지 않는다.
비율의 「분모 대비 분자의 비율」 또는 분수식과 별도의 부분집합 정의는 수치 열에
`ratio`(`numerator`, `denominator`, `subset`, `scope: same_row`, `evidence`)로 보낸다.
명시 결측값은 `missing_values`로 전달한다. 대응이 없거나 모호한 비율은 `validity_unverified`로
남기며, 0의 빈도나 특정 열 이름으로 관계·결측을 추정하지 않는다. 입력 인자 의미는 바꾸지 않는다.
설명이 분류·집단 축을 명시하거나 기존 범주 접미사·구분 설명으로 범주를 판단한 열은
`category`의 `role: classification_axis`다. 시설 이름과 구별하며 집단 간 부모·자식 관계는 밝히지 않는다.
그 열의 값이 다르면 분리할 근거가 되지만, 값의 모양만으로 마릿수·비율 같은 측정 단위나 의미를 추측하지 않는다.
출력의 측정 설명은 약한 이름 접미보다 앞선다.
수치 형식과 이름 추측, 측정 단위와 날짜·좌표 역할이 충돌하면 `unknown`과 근거·사유를 낸다.
경도라는 말만 있고 좌표 문맥이 없으면 불명으로 두며, 수치 형식의 상대 기간 수량은 달 번호로 읽지 않는다.
자료 수록 기간 설명(「2024년 1월 - 2024년 12월」)의 끝말만으로 셀의 달 번호(M)를 확정하지 않는다.
숫자 기간 구간으로 펼친 열은 같은 연산의 다른 수치 열과 수치 형식을 확인하면 수치로 보존하되 가산성은 불명으로 둔다.
명세가 배열·객체 경로의 역할을 설명하면 `collection`의 `role: data|column_labels|control`로 보낸다.
원응답에서만 드러나는 병렬 열 대응은 MCP가 구조 증거로 구분하며, Search의 설명 판단을 다시 만들지 않는다.
한 연산에 설명이 「검색어」인 인자와 값이 둘 이상 나열된 「검색구분·검색대상·검색항목·검색조건」 인자가
각각 하나면 `semantics.search_scope`의 `keyword`·`selector`로 연결한다. 이는 검색어 적용을 확인할 조합이며
필수 인자나 기관의 실제 검색 동작을 확정하지 않는다. 소비자는 검색어만 보냈을 때 적용 미확인으로 알린다.
출력은 특정 API의 필드 이름 목록을 쓰지 않고 일반 접미사(Date·Time·Cd·Id·Grade·Yn·Se·Type 등),
설명 표현과 날짜·시각 예시값을 근거로 판단한다. 날짜 단위는 예시값, 설명, 일반 접미사 순으로 좁힌다.
접미사는 이름 조각(camelCase·밑줄) 경계에서만 본다. sunrise·noise의 se, utilcndt의 dt(설명·예 값이 날짜일 때만),
rjctResn·bizDvsn의 sn은 그 말이 아니다. 소문자 한 덩어리 식별자(nodeno·routeid)는 글자 끝으로 보되 설명이 사유·구분·
기준년도면 아니다(wrttimeid 기준년도).
단위는 「단위: X」와 괄호·대괄호 안 짧은 토큰을 NFKC로 풀어(㎥ → m3, ㎍ → μg) 단위 사전의 조합(배수 접두 천·만·백만 +
단위 + 제곱 숫자, '/'·'_'로 둘까지)일 때만 읽는다. 열 이름의 `면적(제곱미터)`·`사업비(천원)`도 같다. '추가단위요금'의
'요금', `(PM10)`·`(1/2)`은 단위가 아니다. 걸린 시간 단위(`[초]`·`(분)`)가 붙은 *time·*day는 시각이 아니고,
'…시간'으로 끝나는 설명은 시각 꼴 예 값이 아니면서 소요·일조·대기·처리처럼 길이를 말하거나 수 예 값이면 시간 길이다.
명시 표준 단위에는 psu·FNU·FTU와 Bq·Gy·Sv·Hz도 포함한다. 원표기를 보존하며, 다른 단위를 여러 번 밝히거나
단위가 없으면 하나를 고르거나 환산하지 않는다. 괄호 안 임의 약어·설명은 단위가 아니다.
1월~12월·jan~dec로 펼친 열은 그 달의 수량이다.
범주 말(구분·등급·유형·여부·상태)은 한 낱말로 끝날 때만 보고('연구분야수'는 아니다) 수·건수·인원·금액·율로 끝나는
설명('1등급인원수')은 수량이다. '…코드명'은 범주 표기다. 쉼표·빗금·쌍점이 든 괄호(나열·코드표)와 파일 컬럼 표의 꼬리
(· 영문명 · 도메인분류 · 최대길이)는 수치·범주 말로 보지 않는다. 컬럼 표의 「도메인분류: 코드」는 범주, 「수량·금액」은
측정값이다.
설명의 날짜 말만 있는 출력은 숫자 형식·건수 이름(cnt)·「도메인분류: 수량」·날짜가 아닌 단위(「단위: 건」)가 있으면
날짜가 아니다(주차대수, 매립량, 전월이월).
이름·설명에 근거가 없어도 예시값이 구분자 있는 연월(2024.05)이면 날짜다.
`coded_value`는 설명에 「코드값 참조」·「해당 코드의 값」이 있고
같은 연산 출력에서 범주 열(`category`) 또는 「자료구분코드」·「항목 코드」 열 하나를 확인할 때 붙인다. 설명이 없어도
이름이 …value이고 단위가 없으며 같은 연산에 「자료구분코드」·「항목 코드」 열이 하나뿐이면 붙인다(fcstValue·obsrValue,
`evidence: structure`). 코드의 뜻(SKY·PTY 값표)은 명세에 없어 싣지 않는다.
`keyed_by`는 그 열의 실제 이름이다. 근거가 없거나 후보가 여럿이면 뜻을 추측하지 않는다.
같은 출력 객체의 설명이 같은 항목의 이름/값 짝을 유일하게 밝힐 때도 값 열에
`coded_value`·`keyed_by: <이름 열>`을 붙인다(`evidence: structure`). 열 이름만으로 짝을 만들지 않는다.
범주 코드·방향·좌표와 날짜를 수치로 합산하지 않게 하기 위한 표시다.
출력 전용 규칙은 요청인자의 의미나 색인 요약(`callable`·`region_codes`·`periods`·`sweepable`)을
바꾸지 않는다. 상세 응답에는 서버 재시작으로 반영된다. 관계 배치(`relations.jsonl`)는 이 모듈에서
`python -m backend.relations.builder`로 따로 만든다.
출력 설명이 지역·시도·시군구·행정구역의 이름/명칭 또는 「지역별」 같은 차원 자체를 밝히면
`region`·`code_system: name`으로 보낸다. 파일 컬럼 메타 꼬리는 떼고 읽으며, 시설·기관 이름·주소·일반 분류나
지역별 수량을 지역 차원으로 바꾸지 않는다. 지역 코드는 기존 코드 체계 판단을 유지한다.
코드표는 `SICK_CD` 같은 밑줄 포함 값을 보존한다. 시작·끝 인자는 `period_range`(짝의 목록)로 묶는다.
짝은 한 조각만 다른 이름(stdt·endt, sdt·edt, `_S`·`_E`), 쪽 말을 뺀 이름 줄기(inqryBgnDt·inqryEndDt,
`cond[X::GTE]`·`cond[X::LT]`), 쪽 말을 뺀 설명 순으로 맞춘다. 줄기가 다른 시작·끝(발급일 이상·만료일 이하)은
짝짓지 않는다. 쪽은 이름 조각 중 처음 나오는 쪽 말(srchEnd…Bgng…는 끝)이 정하고 설명의 이후·까지는 그다음이다.
기간 단위·형식은 예 값 > 설명의 형식(`(YYYYMMDD)`·`YYYY-MM-DD`·`yyyyMMdd`·`YYYYMMDD0600`) > 설명의 단위 말(년월·연도)
> 이름 사전 > 설명의 일자·날짜 순이다. 예 값이 없으면 같은 문서의 같은 이름 인자 예 값(`evidence: sibling`)을 쓴다.
코드·구분으로 끝나는 이름(dateCd 'DAY')·코드표 설명·생년월일 한 값·일자리는 기간이 아니다. 발표 시각(base_time·tmFc,
설명의 발표시각)은 `role: issued`이고 알려진 발표 회차를 `schedule`에 적는다(단기예보 02·05·…·23시 약 10분 뒤,
초단기실황 매시 약 40분 뒤, 초단기예보 매시 30분 약 45분 뒤, 설명의 06:00·18:00). 표준데이터(`tn_pubr_*`) 인자는
`match: exact`이고 기간은 범위가 아닌 한 값(`YYYY-MM-DD`)이다.
`sweep` 후보는 호출기가 지원하는 연·연월(`Y`·`YM`)만 낸다. 일 단위 인자는 기간 요약에 남지만
값을 하나씩 호출해야 한다. from/to 인자는 단일 sweep 후보로 내지 않는다.
건축물대장의 `bjdongCd`는 읍면동 부분 코드(`bjdong5`)다. `sigunguCd`와 함께 받으면
`region_params`에 `source_code_system: bjd10`, `code_slice: first5/last5`, 서로의 `paired_param`을
붙인다. 10자리 법정동 코드의 앞 5자리는 시군구, 뒤 5자리는 읍면동 부분이며 지역 대표 코드의
뒤 5자리를 특정 동의 코드로 쓰면 안 된다. 시도 코드와 함께 받는 3자리 시군구 코드(예 값 320, 설명의 「강남구 680」,
설명이 시도 인자를 먼저 요구하는 lDongSignguCd)는 `sigungu3`(`source_code_system: sigungu5`, `code_slice: last3`)다.
지역 코드 체계는 예 값 > 같은 문서 같은 역할·이름 인자의 예 값 > 설명이 나열한 값·자릿수 > 이름 > 설명 순으로 정한다.
현재 연산이 역할을 밝히고 다른 연산의 역할·형식이 일치할 때만 형식을 공유한다. 예 값이 어느 체계 자릿수에도 맞지 않거나(6자리) 같은 문서의
목록 연산이 그 값을 내면 기관 자체 코드(`code_system: agency`)로 보고 `region_params`에서 뺀다.
행정기관·행정동 코드는 자릿수가 법정동 코드와 같아도 `agency`로 둔다. 동·리·읍면동 수준을 밝힌 코드 인자와
읍면동 이름 인자는 `level: emd`를 붙인다. 위경도는 한 점(근처 찾기)일 때만 `region_params`에 두고, 시작·끝 좌표는 `bound`와
연산의 `coordinate_box`로, 좌표계(srs)·bbox는 위경도가 아니다. 기관 이름·코드(instt_nm·insttNm·institutionNm·instt_code,
행정표준기관코드 7자리)는 `institution`, 건축물대장 번·지는 `lot`(4자리)이다.
선행 연산은 설명이 같은 문서 연산을 가리키면(「코드목록 조회 서비스 참조」) 선택 인자라도 그 연산이고, 이름이 달라도
설명이 같은 출력(sn ← 채용공시일련번호)을 잇는다.
선택 인자의 `requires_from` 항목에는 `optional: true`를 붙이고 연결은 보존한다. 필수 인자의 항목 모양은 그대로다.
사용자가 정하는 글자 값(사업장명·검색어)은 공급이 필요 없어 출처를 찾지 않고 순환 판단에서도 뺀다.
부를 수 없는 연산(`callable`이 비는 연산)은 출처로 삼지 않는다. 필수 식별자의 출처가 같은 문서에 없으면
다른 문서에서 찾아 `semantics.requires_from_documents`(최대 3개)에 싣는다.
같은 코드표·발급 체계가 명세에 있거나 숫자 자리수·문자 접두·구분자가 같은 예시값이 있을 때만 확정 출처다.
이름·기관·주제만 맞는 후보는 각 항목에 `needs_verification: true`를 붙인다. 이 후보를 필수 선행 조회로 안내하지 않는다.
동일 체계 근거가 있으면 기관·주제가 달라도 받으며 명세의 체계가 충돌하면 예시 형식만으로 확정하지 않는다.
다른 문서 후보는 인자와 출력의 설명이 둘 다 있으면 뜻이 겹쳐야 하고, 설명이 값을 나열한 인자(중기예보 지점번호)는
찾지 않는다. 같은 문서의 선행 연산은 필수 입력 공급 경로에 순환이 있는 후보를 제외한다.
그 후보 색인(출력 이름·설명·예시값)은 `api_storage/search/index/field_providers.sqlite3`이고 문서 목록이나 형식 버전이 바뀌면 처음 상세를 만들 때 한 문서씩 읽어 다시 만든다
(수십 초). 미리 만들려면 `python -m backend.catalog.field_providers`.
공통 키 수신 호스트 추가로 공급 후보가 달라져 `field_providers.FORMAT_VERSION`을 올렸다. 저장된 후보는 다음 로드 때 다시 만든다.

`POST /build`는 청크 텍스트 해시가 같은 벡터를 이전 색인에서 그대로 쓰고 바뀐 청크만 임베딩한다.
모델·리비전·최대 길이가 바뀌면 해시가 달라져 전부 다시 만든다. 검색 품질은 실행 중인 서버에
`python tools/eval_search.py --url http://127.0.0.1:8010`으로 잰다(회귀 질의 `tools/eval_queries.json`의 recall@k).

`backend/search/ranking.py`는 채널마다 40개(`CANDIDATE_POOL`)의 문서 후보를 모아 지역이 충돌하는 후보를 먼저 빼고,
남은 후보를 채널마다 `min(20, top_k * 4)`개로 자른다. 충돌 후보가 앞자리를 채워 결과가 몇 건으로 줄지 않게 하려는 것이다.
걸러 낸 뒤에도 RRF에는 채널의 원래 순위를 쓴다. 풀을 100으로 넓히고 빈자리를 앞 순위로 당기면 깊은 순위 문서가
지역 질의의 전국 문서를 밀어내 회귀 질의 세트의 recall@3이 떨어졌다.
벡터 채널은 원문과 접속 표현으로 나눈 질의를 각각 검색하고, 문서 안에서 가장 높은 청크 점수를 쓴다.
BM25는 CJK bigram을 쓰며 제목 토큰은 3회, 키워드는 2회, 나머지 검색 필드는 1회 넣는다(`fields`는 기본 0.5배, `questions`는 기본 1.0배 TF).
필드마다 길이를 따로 정규화하는 방식은 아니다. 응답 이름·설명은 BM25 `fields`에서도 찾고, 연산 요약 청크는 벡터로 찾는다.
적재할 때 토큰별 문서 번호·TF 역색인을 메모리에 만든다. 검색은 질의 토큰 순서대로 해당 목록만 더하며,
문서 길이·평균 길이·IDF·부동소수 덧셈 순서는 전체 순회 방식과 같다. 적중 문서만 점수를 보관하고 동점은 코퍼스 순서다.
주제 텍스트 네 필드는 적재한 문서 객체별로 정규화해 재사용하며 다른 후보 dict는 기존 방식으로 계산한다.
덮임 비율은 질의 객체 안에서 문서 ID별로 기억하고, 역색인·텍스트 캐시는 reload 때 함께 비운다. 재색인은 필요 없다.
두 채널이 있으면 RRF(`k=60`, 벡터 0.9·BM25 1.1)로 합친 뒤 같은 후보 수로 먼저 자른다.
그 뒤 커버리지 prior, 주제 가산, 호출 쌍둥이 정렬, 상세 문서 존재 확인을 거쳐 요청한 수만큼 돌려준다.
커버리지 prior는 질의에 시도 표현이 없을 때 지역 기관 접두가 없는 기관에 0.004를 더한다.
색인 요약의 `callable`이 빈 문서는 제목이 같은(뒤의 `_GW`·`(GW)`만 다른) 호출 가능한 문서 바로 뒤로 보낸다.
`doc_type`을 주면 다른 필터와 같이 채널마다 400건에서 그 유형만 남긴 뒤 순위를 매긴다.

질의 정리는 검색 시점에만 한다(문서 토큰은 그대로다). `lexical_retriever.py`의 `expand_synonyms`가 시민 말을 문서 말로
바꾸고(음쓰→음식물쓰레기, 국연→국민연금, 달걀→달걀 계란, 공단→공단 산업단지, 기름값→석유 가격 주유소 가격) 두 채널에서
검색한다. 최종 주제 가산은 원래 질의로 계산해 추가된 동의어를 독립 요구로 세지 않는다.
BM25 질의는 시도·시군구 이름(`충주시`, `서울`, `세종시`)을 빼고(`relevance.topic_query`),
구어 조각·상대 시각(요즘·오늘·이번주말·얼마나·알려줘 등)과 끝 조사(은·는·를·에서·으로·들 등. 이·가·의·을은 명사 끝이라
떼지 않는다)를 뺀다. 한 글자 조각이 있으면 이웃 단어와 잇는 bigram을 더해 띄어쓰기 오타("도시공 원"→공원)를 잇는다.
지역 이름만 있는 질의는 그대로 둔다. '주시'(충주시·전주시·경주시)처럼 지역 bigram이 주제를 덮지 않게 하려는 것이다.

접속 표현(와·과·및·또는·하고·그리고·쉼표·슬래시)으로 나뉘고 절마다 주제어가 있으면 절마다 따로 순위를 매겨 같은 가중의
RRF로 번갈아 합친다. 원문에만 있는 지역 단어는 다른 절에도 붙이고, 원문의 지역 범위로 다시 거른다. 이때 한 기관
(제공기관, 없으면 제목 접두) 문서는 앞자리에 3건(`FAMILY_CAP`)까지만 두고 나머지는 뒤로 넘긴다. 한 의도 질의는 기관이 같아도
자르지 않는다(날씨는 기상청 문서가 맞다). 두 기관 질의 16개에서 양쪽이 상위 5에 함께 든 비율은 7에서 14로 늘었다.

`backend/search/relevance.py`는 명시한 시도·시군구와 문서 기관·제목 접두의 지역 범위가 명백히 충돌하는
후보만 제외한다. 시도 없는 시군구 질의의 상위 시도는 후보에 적힌 지역 조합에서만 얻고, 범위가 불명확하거나
지역 접두가 없는 전국 자료는 남긴다. 설명이나 제목 본문의 지역 예시는 범위 근거로 쓰지 않는다.
지방공기업은 시도 약칭 뒤 공사·공단 이름(부산교통공사, 서울시설공단, 제주관광공사)과 시군구 이름 뒤 공사·공단 이름
(화성도시공사, 강북구도시관리공단)으로 지역을 읽는다.
주제 덮임은 지역·구어 조각을 뺀 질의의 모든 낱말을 함께 센다. 제목 앞 `기관명_`은 주제에서 빼고,
제목·키워드에서 낱말을 포함하는 문서 수를 세어 `log(1 + 후보 문서 수 / 포함 문서 수)`로 희소성을 반영한다.
제목·키워드에 없는 말은 가중치 0.25로 제한한다. 일치 강도는 제목 1, 키워드 0.75, 설명 0.25,
파일 프로파일 0.1 중 최댓값이다. 설명에 나열된 출력 필드만 여럿 맞는 문서와 주제 문서를 구별한다.
CJK bigram 검색 뒤에는 낱말 전체가 포함되는지를 확인하며, 가중 일치 합을 질의 전체 가중치 합으로 나눈다.
실시간처럼 자료의 성격을 가르는 말도 주제로 센다. 제목·키워드의 주제 일치가 있으면 덮임 비율을 두 배로 하되
1에서 멈춰, 이미 주제를 덮은 후보가 추가 낱말 수 때문에 밀리는 폭을 줄인다. 설명·프로파일에만 맞으면 원래 비율을 쓴다.
이 보정 비율은 BM25 후보를 자르기 전에 `원 점수 × (0.2 + 0.8 × 보정 비율)`로 적용하고, 최종 단일 BM25
정렬에도 적용한다. RRF에는 최대 0.001, 벡터 단독에는 최대 0.01을 보정 비율만큼 더한다.
글자 불일치만으로 후보를 버리거나 벡터 근거를 무효로 하지 않으며, 보정은 정렬에만 쓰고 반환 원 점수·채널을 보존한다.
기관명으로 판단하는 전국 prior는 유지하며, `coverage`가 있는 문서는 위 범위 색인의 약한 지역 감점을 적용한다.
후보 수·가중치·질의 정리는 검색 시점에 적용한다. `coverage`·`fields`를 처음 채울 때는 재색인이 필요하고,
그 뒤 가중치 조정은 프로세스 재시작으로 반영한다. 청크 텍스트를 바꾸면 색인을 다시 만들어야 한다.

정식 `service_id`는 `{source}:{api_id}` 형식이다. 예:
`openapi_new:15000827`, `standard:15017322`, `fileData_csv:15000593`. source는 문서 폴더
이름이라 대소문자까지 같아야 한다. 검색 결과의 ID를 상세·관계 API에 그대로 전달한다.

경로 설정은 `backend/core/config.py`가 소유한다. 데이터 루트 전체를 옮길 때는 `NARA_DATA_ROOT`(기본 루트 `api_storage/`)를 쓰고,
아래 개별 변수가 있으면 그것이 우선한다. 기본값을 바꿔야 할 때만
`NARA_SEARCH_APIDATA_ROOT`(문서 폴더), `NARA_SEARCH_STORAGE_DIR`(색인),
`NARA_SEARCH_MODEL_DIR`(ONNX 모델), `NARA_SEARCH_DATA_DIR`를 프로세스 환경변수로 넘긴다.
기본값은 각각 루트 `api_storage/`, `api_storage/search/index/`,
`api_storage/search/models/ko-sroberta-multitask/`, `api_storage/search/data/`다.
목록 원본/색인은 `NARA_SEARCH_DETAIL_LIST_SOURCE_DIR`(기본 `api_storage/detail_lists/`)와
`NARA_SEARCH_DETAIL_LIST_STORAGE_DIR`(기본 색인 폴더의 `detail_lists/`)로 재정의한다.
기존 폴더 자동 fallback은 없다. 이전은 reader/writer를 멈춘 상태에서 한 번 수행한다.
코드·테스트 작업은 운영 `api_storage/`에 쓰지 않으며 Search 런타임만 자기 폴더에 쓴다.
`.env`는 읽지 않는다.

## 시민 질문 생성기(doc2query)

`backend/indexing/doc2query/`는 색인과 같은 여섯 문서 폴더의 인벤토리를 읽어 문서마다
시민 질문을 미리 만드는 독립 CLI다. 색인 빌더는 아래 검증을 거쳐 질문을 문서 BM25의 `questions` 칸에 연결한다.
원문은 읽기만 하며 산출물은 Search의 `STORAGE_DIR`(환경변수 `NARA_SEARCH_STORAGE_DIR`) 아래
`doc2query/<생성 id>/`(기본 루트 `api_storage/search/index/doc2query/`)에 쓴다. `--storage-dir`로 격리할 수 있고,
`api_storage/` 안에서는 Search 소유의 `search/` 하위만 허용한다. 원문·refinery 등 다른 소유자 경로는 거절한다.
`.env`나 키 파일을 읽지 않는다. Anthropic 키는 SDK 기본 인증 해석에 맡기며 상태·출력에 복사하지 않는다.

기본 생성기는 `anthropic_batch`, 모델은 `claude-haiku-5-5`, effort는 `low`다.
SDK는 생성기를 호출할 때만 import하며 선택 의존성은 `backend/requirements-doc2query.txt`에 있다.
Search 서버·dry-run·미승인 계획·Ollama는 이 의존성 없이 동작한다.
고정 지시문 `doc2query_prompt.txt`와 문서별 JSON 스키마를 두 생성기가 함께 사용한다.
Anthropic에서는 system 지시문에 `cache_control=ephemeral`을 붙인다(캐시 적중·할인은 보장하지 않는다).

아래 명령은 `modules/searcher`에서 실행한다. 기본값은 문서당 질문 3개, 요청당 문서는 API 20개·Ollama 4개다.
먼저 유형별 비례 층화 표본과 비용을 검토하고, 실행하려면 `--yes`를 붙인다.

```powershell
# 표본 계획: 입력·요청·추정 비용만 만들며 모델을 호출하지 않는다
.\venv\Scripts\python.exe -m backend.indexing.doc2query --sample 1000 --seed 16 --dry-run
# 같은 표본 1,000개 제출; 다시 실행하면 저장한 배치 결과부터 회수
.\venv\Scripts\python.exe -m backend.indexing.doc2query --sample 1000 --seed 16 --yes
# 전량: 이미 완료한 표본의 같은 입력은 재사용
.\venv\Scripts\python.exe -m backend.indexing.doc2query --yes
```

Anthropic은 GPU가 필요 없다. 요청을 100,000개·256MB 이하의 여러 배치로 나눈다.
명령 한 번은 각 배치 상태를 한 번 확인하고 반환하므로, 처리 중이면 같은 명령을 나중에 다시 실행한다.
Anthropic 배치 공식 문서의 안내는 보통 1시간 이내, 최대 24시간,
결과 보존 29일이다. 실제 시간·비용은 이번 구현에서 원격 호출로 측정하지 않았다.
실측 전에는 입력 UTF-8 바이트 수와 thinking을 포함한 출력 `max_tokens` 전부로 보수적으로 추정한다.
회수한 성공 응답의 usage가 있으면 같은 모델의 요청 바이트당 입력 토큰·요청당 출력 토큰 평균에 1.2배를 적용한다.
배치 단가(입력/출력 USD/MTok)는 모델 이름에 `sonnet`이면 1/5, `haiku`이면 0.05/0.25,
`opus`이면 2.5/12.5다. `--input-price`·`--output-price`로 바꿀 수 있고, 다른 모델은 두 가격을 명시해야 한다.
`--max-usd`는 이 세대에서 회수한 usage 비용과 미회수 제출분의 예약 추정액에 새 요청 추정액을 더해
상한 직전까지만 제출한다. cache 입력 토큰도 입력 단가로 계산하며 캐시 할인은 가정하지 않는다.
계정의 다른 작업에서 쓴 크레딧은 알 수 없으므로 남은 크레딧에 맞춰 상한을 정한다.
추정에 기반한 제출 제한이며 공급자의 실제 청구 상한은 아니다. 남은 요청은 `ready`로 보존하고 로컬 재개 명령을 출력한다.

API로 상한까지 만든 뒤 같은 세대를 로컬로 이어 하는 예다. 처리 중인 API 배치는 같은 명령을 다시 실행해 회수한다.

```powershell
.\venv\Scripts\python.exe -m backend.indexing.doc2query --generation-id civic-v3 --model claude-sonnet-4-6 --max-usd 80 --yes
.\venv\Scripts\python.exe -m backend.indexing.doc2query --generation-id civic-v3 --generator ollama --model qwen3:8b --concurrency 2
```

Ollama는 설치·기동된 로컬 서버의 `/api/chat`을 쓰며 모델 기본값은 `qwen3:8b`다.
GPU 사용 여부는 Ollama가 결정하고 GPU가 없으면 CPU를 쓴다. 코드는 장치를 지정하지 않는다.
시간은 모델·하드웨어·동시성에 따라 달라지므로 먼저 표본으로 잰다. Ollama의 기본 추정 단가는 0이다.
실행 전에 `/api/tags`로 서버와 모델을 확인한다. 없으면 `ollama serve` 또는 `ollama pull <model>` 안내 후 멈추며 설치·pull은 하지 않는다.
`think: false`로 요청하고, 요청 UTF-8 바이트의 절반과 출력 예산을 합쳐 다음 2의 거듭제곱을 `options.num_ctx`로 정한다.
`--ollama-num-ctx-max`(기본 16384)를 넘으면 전송하지 않고 `retry/context_too_large`로 남긴다.
이 경우 `--documents-per-request`를 줄인다. `--progress-every N`(기본 10)마다 완료 문서 수·평균 요청 시간·남은 예상 시간을 출력한다.

```powershell
.\venv\Scripts\python.exe -m backend.indexing.doc2query --generator ollama --model qwen3:8b --sample 1000 --seed 16 --dry-run
.\venv\Scripts\python.exe -m backend.indexing.doc2query --generator ollama --model qwen3:8b --sample 1000 --seed 16 --concurrency 2
.\venv\Scripts\python.exe -m backend.indexing.doc2query --generator ollama --model qwen3:8b --concurrency 2
```

`--generator`·`--model`·`--ollama-url`의 기본값은 각각 `NARA_DOC2QUERY_GENERATOR`·
`NARA_DOC2QUERY_MODEL`·`NARA_DOC2QUERY_OLLAMA_URL`로 지정할 수 있다.
`--questions`, `--documents-per-request`, `--sample N --seed S`, `--max-requests`(이번 명령의 새 요청 수 상한),
`--concurrency`(Ollama), `--timeout`(Ollama 요청 초)도 지원한다.
`--yes`는 Anthropic의 새 유료 제출에만 필요하고, 저장 배치 회수에는 필요 없다.
`--dry-run`은 두 생성기 모두 외부 호출·기존 배치 회수를 하지 않는다.

입력에는 제목·기관·분류·설명 앞부분, 응답/표 열 이름 최대 20개, 선언된 공간·시간 범위,
전체 행 수, 성공한 파일 프로파일 최대 3개의 표본 합계 3행·상수 값을 넣는다.
키·개인정보 역할의 열과 연락처·키 모양·민감한 대입값을 걸러 내며 수집 시각만 바뀌면 입력 해시는 같다.
질문은 한국어 한 문장, 문서 값으로 답할 수 있는 내용으로 제한한다. 금지 낱말·문서 제목·원시 필드 이름,
개인정보 모양과 여러 문장을 기계 검사하고 부족한 문서만 재생성한다.
지역·기간의 답변 가능성과 시민 말투 같은 의미 품질은 지시문·표본 검토·검색 벤치마크로 검증해야 한다.

상태와 재개 계약은 다음과 같다.

- `inputs.jsonl`: 비식별화한 입력을 한 줄씩 쓰며 메모리에는 식별자·해시·표본 층·바이트 위치만 둔다.
- `state.json`(version 2): 질문 정의 `identity`·현재 실행 설정 `execution`·표본 계획(`sample`·`seed`)·배치 정보·재시도 목록과 요청별
  `custom_id`·상태·사유·`documents: [[service_id, input_sha256], …]`만 저장하며, 본문은 제출 직전 재생성해 해시를 검증한다.
  배치는 원래 생성기·모델·가격·예약 비용과 회수한 usage 토큰 합계·추정용 실측 합계를 보존한다.
  `documents_by_generator`는 실제 저장된 현재 입력의 질문 문서 수를 생성기별로 집계한다. 키·응답 본문·오류 메시지는 저장하지 않는다.
- `results/*.json`: 요청별 성공 문서의 원자 저장. 부분 성공은 보존하며 중단 뒤 같은 입력의 성공 문서는 건너뛴다.
  옛 입력의 배치가 늦게 끝나도 현재 입력 해시와 다른 기록은 최종 파일에 싣지 않는다.
- `questions.jsonl`: 문서별 `service_id`, `input_sha256`, `questions`, `generator`, `model`, `prompt_sha256`, `created_at`.

`errored:<오류 유형>`·`expired`·`canceled`·누락/형식 실패는 회수한 실행에서 재제출 목록에 남기고 다음 명령에서 재시도한다.
제출이 SDK `APIStatusError` 계열의 확정 응답 오류로 거절되면 배치를 `rejected`로 남기고 작업은 `ready`로 돌린다.
오류 클래스·HTTP 상태만 기록하고 추가 제출을 멈추며, 크레딧 부족을 포함한 거절에도 로컬 재개 명령을 출력한다.
연결 오류에 담긴 원문은 로그·상태에 저장하지 않는다. 유료 제출 직전 `submitting`을 먼저 기록하고 SDK의
자동 재시도를 끄므로, 제출 응답을 잃으면 중복 제출을 막기 위해 멈춘다. 이 경우 공급자 콘솔에서 해당 요청 묶음의
배치 id를 확인한 뒤 같은 명령에 `--recover-batch-id msgbatch_...`를 한 번 붙여 회수한다.
확인 없이 상태 파일을 지우고 다시 제출하지 않는다. 정상적으로 id를 저장한 뒤 중단됐으면 같은 명령만으로 재개된다.
생성 id는 `prompt_sha256`·`questions`·`input_version=3`만으로 정한다.
생성기·모델·묶음 크기·Ollama 주소를 바꿔도 같은 세대이며, API와 로컬 결과가 함께 들어갈 수 있다.
미제출 계획은 현재 설정으로 다시 묶고, 제출한 배치는 원래 생성기로 회수해 행마다 원래 생성기·모델을 남긴다.
`--generation-id`로 이름을 고정했을 때 질문 정의가 다르면 거절하며, 같은 세대 동시 쓰기는 잠금으로 막는다.

색인 빌드 시작 시 `NARA_SEARCH_DOC2QUERY_GENERATION`(`DOC2QUERY_GENERATION`)의 생성 id를
`STORAGE_DIR/doc2query/<id>/`에서 읽는다. 기본값은 빈 문자열이며, 이때는 완료 세대 중
`questions.jsonl` 수정 시각(ns)이 가장 최근인 세대를 고른다(동률은 생성 id 사전순 최댓값).
완료는 `state.json`의 요청이 모두 `done`/`superseded`, 배치가 모두 `collected`/`rejected`이고,
`inputs.jsonl`에서 표본 계획으로 선택한 비어 있지 않은 입력의 모든 해시에 대응하는 질문 기록이 있는 상태다.
부분 결과를 색인에 쓰려면 `NARA_SEARCH_DOC2QUERY_GENERATION`으로 세대를 고정한다.
명시한 id는 다른 세대로 폴백하지 않는다. 생성 id는 CLI와 같은 문자·길이 제한을 따른다.

`backend.indexing.doc2query.load_questions(path)`로 읽은 질문 배열을 정식 service_id로 연결한다.
현재 `make_input`의 입력 해시가 다른 질문은 제외한다. 기록의 지시문 해시가 `state.json.identity`와 다르거나
생성기·모델이 비어 있거나 문자열이 아닌 기록, 질문 배열이 잘못된 기록도 제외한다. 산출물이 없거나 읽을 수 없으면 빈 칸으로 정상 빌드한다.
빌드 로그, `/build/status`의 `questions`, `build_manifest.json.questions`에 생성 id·고정 identity·
`applied_documents`(채운 문서 수)·`stale_documents`(입력 해시 불일치)·`rejected_documents`(세대/배열 불일치)·`documents_by_generator`를 기록한다.

`questions`는 `metadata.sqlite3` 문서 행에 공백으로 합쳐 저장하며 `fields`와 같은 문서 BM25 가중 TF로 읽는다.
기본 1.0은 요청한 설정 기본값이며 검색 품질 최적값을 측정한 결과는 아니다. `0`이면 질문 TF만 제외하며 저장된 칸은 유지한다.
저장 메타데이터를 쓰는 경로와 원문 폴백 경로 모두 지원한다. 폴백은 코퍼스를 읽을 때 같은 세대 선택·입력 검증을 수행한다.
질문·세대 선택 변경 후 저장 메타데이터를 갱신하려면 위 `run_build()` 명령으로 재색인한다.
임베딩 청크·텍스트 해시는 바꾸지 않아 기존 벡터를 재사용하며, 검색 카드·상세 응답에는 생성 질문을 싣지 않는다.

## ONNX export와 동등성 검증

export용 optimum·torch는 런타임과 분리되어 있다. 모델 graph를 다시 만들거나 이식
동등성을 재검증할 때만 별도 개발 환경에 설치한다.

```powershell
.\venv\Scripts\python.exe -m pip install -r tools\requirements-onnx-export.txt
.\venv\Scripts\python.exe tools\export_onnx_model.py
.\venv\Scripts\python.exe tools\validate_onnx_equivalence.py
```

검증 도구는 실제 corpus 문장 500개의 torch↔ONNX cosine이 모두 `0.9999` 이상인지,
고정 질의 10개의 실제 `/search` 상위 20 순서가 전부 같은지, 기존 FAISS 인덱스를
재빌드하지 않아도 되는지를 함께 확인한다.

## 테스트

```powershell
.\venv\Scripts\python.exe -m pytest -q tests --basetemp C:\tmp\nara-pytest-searcher -p no:cacheprovider
```

검색 서비스 환경에서도 같은 폴더에서 확인한다.

```powershell
..\..\apps\dataportal_search\venv\Scripts\python.exe -m pytest -q tests --basetemp C:\tmp\nara-pytest-searcher-search -p no:cacheprovider
```

## 색인·검색·의미 계약

| 어휘 검색 속도 계약 | 검증 |
| --- | --- |
| 전체 순회 기준선과 역색인의 순서·반환 점수 일치 | `tests/test_lexical_and_fusion.py::test_lexical_scan_baseline_order_and_scores` — 기존 작은 말뭉치에서 변경 전 확보한 결과를 반복 조회·reload 뒤에도 보존 |
| 소수 TF·질의 토큰 순서·동점·미적중 보존 | 같은 파일의 `test_lexical_matches_dense_scan_including_unrounded_scores` — 전체 순회 계산과 반올림 전 점수까지 정확히 비교. 시간은 단언하지 않음 |
| 동시 검색의 벡터 진단·오류 분리 | `tests/test_search_api.py::test_concurrent_search_diagnostics_are_request_local` — 성공/성공·성공/실패 요청을 진단 읽기 직전 겹쳐도 전체 응답이 각 순차 응답과 같고 호출자 컨텍스트에는 진단·오류가 남지 않음 |

- 입력 데이터는 crawler 결과인 `api_storage/openapi_new/`·`openapi_old/`·`openapi_link/`·
  `standard/`·`fileData_api/`·`fileData_csv/` 여섯 폴더다. 둘 다 여섯 유형을 같은 코드로 읽는다. `api_spec`이 null인
  문서(오픈API 없는 표준데이터 등)도 메타데이터로 색인·검색하되 엔드포인트는 없다. 파일데이터
  연산은 path가 비어 있어 내려받기 URL로 엔드포인트를 구별한다. searcher가 파일데이터로 다루는 곳(파일
  프로파일)은 `config.FILE_DATA_SOURCES` 한 곳만 본다. fresh clone에는 데이터가 없으므로
  crawler 실행 전 검색 결과를 가정하지 않는다.

- service_id는 `{문서유형}:{api_id}`다(`openapi_new:…`, `openapi_old:…`, `openapi_link:…`,
  `standard:…`, `fileData_api:…`, `fileData_csv:…`). 유형은 폴더 이름 그대로라 대소문자까지 같아야 한다.
  crawler가 api_id 하나를 한 유형에만 저장하므로 번호만 받으면 searcher가 그 유형을 찾아 붙인다.
  API 활용신청(Enlister)은 data.go.kr 신청 폼이 있는 `openapi_new`·`openapi_old`와 오픈API 탭이
  있는 `standard`·`fileData_api`만 대상이다.

- standalone search(`modules/searcher/backend/main.py`, :8000)는 CORS를 열지 않는다. 화면은 같은
  origin에서만 부른다. 색인 재생성은 이 README의 「색인·검색·의미 계약」 절을 따른다.

- search의 문서 목록(`GET /catalog`) 행마다 `redistributable`이 있다. 크롤러의 license 판단을
  그대로 옮긴 값이고 판단이 없으면 False다. 공개 서비스는 이 값 하나로 문서를 거른다.

- searcher의 상세(엔드포인트·요청인자·출력값)·색인과 combiner의 엔드포인트는 문서의 `api_spec`만 읽는다.
  LINK의 플랫폼 메타 변환도 같은 경로를 쓴다. 상세 엔드포인트는 명세의 `call_policy` 중
  키 없는 표본 행 상한·쪽 크기 상한·요청 기본값·결과코드 분류만 전달한다.
  명시 GET과 KEY 인자가 있는 HTTPS 기관 연산은 기존 `agency_key` 호출 가능 판정을 받으며,
  카드·필터는 색인의 facets를 읽으므로 원문 변환 뒤 재색인이 필요하다. 이용허락은 그대로 유지한다.
  `swagger_json`을 직접 해석하지 않는다. 출처가 달라도 같은 품질로 apps에 전달하기 위해서다.

- 인자·출력값·연산의 의미 판단은 `backend/catalog/semantics.py` 한 곳이 소유한다. 상세의 요청인자에
  `semantic`(키·쪽수와 쪽 역할 `role`(쪽 번호·쪽 크기·시작/끝 행·offset, 이름이 쪽 번호·크기를 밝히면 이름대로, 시작 행 같은 위치 이름만 설명을 따른다)·형식·지역 코드 체계·기간 단위와 쪽·형식·발표 시각 `role: issued`·표준데이터의 같은 값 거르기
  `match: exact`·기관 이름/코드·코드표), 출력값에 `semantic`(지역·위경도/평면 좌표(`projected`)/예보 격자·날짜와 날짜 조각·
  수치와 단위·전체 건수 `total_count`(설명이 전체 건수라고 밝힌 필드, 이름 무관)·설립·허가처럼 일이 일어난 날 `role: event`·연락처(전화·이메일)는 식별자·요일 나열은 범주·같은 행의 단위 열 `unit_field`·더해서 뜻이 없는 양 `additive: false`·식별자·등급/상태/구분 범주 `category`·
  방향 `direction`·같은 연산의 코드 열이 뜻을 정하는 값 `coded_value`(`keyed_by`)),
  엔드포인트에 `semantics`(부를 수 있는 방식·기간 나눠 부르기 인자·기간 범위 짝의 목록 `period_range`·지역 인자·범위 좌표·
  같은 문서의 선행 연산)를 싣는다. 출력 의미는 특정 API 필드 이름 목록 없이 접미사·설명·예시값 모양·같은 연산 출력 열의 구조로만 판단한다.
  접미사는 이름 조각 경계에서만 보고(sunrise의 se·utilcndt의 dt·Resn의 sn은 아니다), 단위는 「단위: X」·괄호 토큰을 NFKC로
  풀어 단위 사전 조합일 때만 읽으며(열 이름 `면적(제곱미터)` 포함, '추가단위요금'의 '요금'은 아니다), 범주 말은 한 낱말로 끝날
  때만·수량 꼬리가 없을 때만 본다. 명시 코드·식별자 근거는 날짜처럼 생긴 이름·예시보다 앞서고, 전망 길이의 개월은 달 번호가 아니다.
  지수·율은 낱말 끝에서 보고, 행위 명사·사람 명사 뒤의 수와 구별한다. 정수 예시만으로 실제 지수·율을 건수로 바꾸지 않는다.
  상세는 화면의 등록일·업데이트 주기·차기 등록 예정일·목록 URL과 파일의 `file_info`(확장자·전체 행, 수집 당시)도 싣는다.
  `file_info.delivery`는 저장 문서의 제공형태를 `portal`·`agency`로 좁히며 기관 제공이면 유효한 http(s)
  `info.URL`을 `agency_url`로 함께 낸다. 주소는 안내용이고 자동 수신하지 않으며 저장 문서를 바꾸지 않는다.
  LINK(`openapi_link`) 상세에는 명시적인 `info.URL` 하나만 `agency_source={url, origin: portal_info_url, purpose: external_document, validation: agency-source-v1}`로 낸다.
  절대 HTTPS·정상 hostname·기본 포트만 허용하고 userinfo·IP literal·localhost/로컬 대상·제어문자·공백·백슬래시·복수 URL·포털 자기 주소·인증/세션 경로·쿼리·URL 값 쿼리·모호한 퍼센트 인코딩은 거절한다. fragment는 제거하며 HTTP를 HTTPS로 바꾸지 않는다.
  LINK의 누락/거절은 `agency_source_status=missing|rejected`로 구별한다. 이 검사는 기관 소유·원문 존재·자동 수신 허가를 보장하지 않는다.
  flat/catalog 모두 상세 시점의 원문으로 판단하고 원문을 못 얻은 catalog에는 필드를 내지 않는다. 검색 카드·file_info·색인·순위는 바꾸지 않으며 색인 재생성은 필요 없다.
  짧은 항목 설명의 「요청 페이지 번호」·「현재 조회 쪽 번호」·쪽 크기·시작/끝 행도 paging 역할로 전달한다.
  다른 대상을 설명하는 문장이나 한 항목의 상충 역할은 추측하지 않는다.
  근거(예시값 > 같은 문서 같은 역할·이름 인자의 예시값 > 설명의 형식·나열 값 > 이름 > 설명)가 없으면 비운다.
  지역·기간 역할은 현재 연산에서 정하며, 같은 이름만으로 다른 연산의 역할을 빌리지 않는다. 지역 코드 자릿수는 이름이 가리키는 전체·부분
  코드 범위 안에서 해석하고, 건축물대장의 시군구·읍면동 부분 코드(`bjdong5`)는 10자리 법정동 코드의 앞·뒤 5자리 관계를,
  시도 코드와 함께 받는 3자리 시군구 코드(`sigungu3`)는 시군구 5자리의 뒤 3자리 관계를 함께 낸다. 기간 범위 짝은 이름
  줄기가 같은 시작·끝끼리만 묶는다. 선행 연산은 필수 입력 공급 경로가 순환하면 내지 않고(사용자가 정하는 글자 값·설명이 나열한 값은 공급이
  필요 없다), 설명이 가리키는 같은 문서 연산은 선택 인자라도 낸다. 기간 나눠 부르기 후보는 조회기가 지원하는 연·연월만 낸다.

- 색인 메타데이터는 문서 요약(`callable`·`region_codes`·`periods`·`sweepable`)과 조회 조건 한 줄을 갖고,
  조회 조건은 별도 청크로 임베딩한다. `/search`는 이 요약과 문서 유형으로 후보를 자르기 전에 거른다(`callable`·`region_code`·`period`·
  `sweepable`·`doc_type`). 부를 연산이 없는 문서(명세 없는 LINK·외부 방식 미검증)는 두 자리까지만 호출 가능한 문서에 양보한다.
  호출 주소가 같은 문서를 하나로 묶지 않는다. 기관 API는 같은 주소·같은 명세로 서로 다른
  자료(WMS 레이어, 법제처 target)를 내기 때문이다. 재생성은 청크 텍스트 해시(모델·리비전·최대 길이 포함)로
  이전 벡터를 재사용하고 바뀐 청크만 임베딩한다. 해시가 없던 옛 색인은 표본을 다시 임베딩해 맞을 때만
  받아들인다.

  공통 키 수신 호스트(`apis.data.go.kr`·`api.data.go.kr`·`api.odcloud.kr`)와 게이트웨이의 미확인 방식 GET 인정은 분리한다.
  odcloud는 명시 GET·명세의 키 자리가 있으면 `portal_key`이며 HTTPS·443·사용자정보 없음이 필요하다.
  키 자리가 없는 odcloud GET은 `keyless`다. 상세의 연산 의미는 조회 시 계산하지만 검색 카드·필터의 `callable`은
  색인 메타데이터를 쓰므로 기존 색인은 재생성해야 한다. 게이트웨이의 GET 인정 범위는 기존 두 호스트다.

- `coverage`가 없는 옛 색인의 검색 순위는 질의에 명시한 시도·시군구와 문서 기관·제목 접두의 지역이 명백히 충돌하는 후보만 뺀다(다른 시도의
  같은 이름 구 등, 시도가 낸 구·군 자료는 제목 주제의 구·군 이름도 범위). 범위가 불명확하거나 지역 접두가 없는 전국 자료는 남긴다. 충돌 후보는 채널마다 넉넉한 풀에서 먼저 빼고
  자르며, 지역 이름은 BM25 주제 bigram에 넣지 않는다. 주제어 글자 일치는 제목 중심의 가중 덮임으로 순위를 보정하며,
  글자가 달라도 벡터 근거가 있는 후보를 버리지 않는다(동의어 질의 보존). 접속 표현(와·과·및·그리고·하고·쉼표)으로 나뉘는
  질의는 절마다 따로 찾아 번갈아 합치고 한 기관 문서를 앞자리 3건으로 제한한다. 질의 정리(구어 조각·조사·시민 말 동의어·
  띄어쓰기 오타)는 질의 쪽에서만 하므로 색인을 다시 만들 필요가 없다. '시·군·구'를 뗀 이름(통영·김해공항의 김해)과 그 시도는
  `search/place_names.py` 목록으로 읽는다(MCP 지역표와 의도한 복제, 일반 낱말과 겹치는 이름은 뺀다). 시·군·구가 붙은 이름은 같은 모듈의 행정구역 표(`catalog/coverage_regions`)에서 만들어 표의 시군구를 빠짐없이 덮는다. 함께 나올 때만 문서 말을
  더하는 시민 말 짝(내일+기온 → 단기예보, 지금+미세먼지 → 실시간 측정)은 `lexical_retriever._CONTEXT_RULES` 한 표에 있다.
  제목 주제가 시도 정식 이름으로 시작하면 범위로 보고, 「시도별·전국」 자료는 지역 기관 것이라도 충돌로 보지 않는다.
  융합 폭은 돌려줄 건수와 무관하다. 세부 규칙은 `modules/searcher/README.md`에 있다.
  기관 책임·동시 지원·자료 불일치와 신청·감면 대상·자격·부과 기준 같은 안내 질문은 실제 색인에서 찾은 안내 문서
  중 주제 안내 한 건과 범용 법령 입구 한 건을 상위3건에 보충한다. 제목의 질의응답·자주 묻는 질문·백문백답·생활법령·법령 해설 같은 자료 역할로 안내를
  판별하며 문서 ID·제공기관은 판정에 쓰지 않는다. 고정 안내 검색에서 빠진 범용 안내도 기존 캐시에 합친다.
  규칙·자격 질문은 이 풀에서 주제 덮임이 높은 안내를 먼저 고르고, 같으면 법령 해설 역할을 우선한다.
  의무·제한을 묻는 ‘내야/해야/받아야 하나’, ‘적용되는지’, ‘해도 되나’, ‘돼야 하나’도 규칙 질문으로 본다.
  ‘받을/할/될/낼 수 있’은 자격·허용을 묻는 종결·내포 의문이면 규칙 질문으로 본다. 확인·조회·알다·보다·찾다의
  정보 접근 표현과 ‘수 있는 + 명사’ 관형절은 제외하되, ‘수 있는지’는 내포 의문으로 남긴다.
  한 문장에 두 쓰임이 섞여도 자격·허용 표현이 하나라도 있으면 규칙 질문이다.
  범용 법령 입구는 생활법령·법령 해설·백문백답 역할 중 연산 수가 많은 문서 한 건을 고른다.
  주제어 일치는 이 선택에 쓰지 않으며, 선택 문서가 결과 창 안에 있으면 중복 보충하지 않는다.
  통계 질의에는 보충하지 않는다. 그 밖에 상위 보충을 받지 않는 비통계 질의에는 호출 가능·상세 있음·지역 범위를 통과한 안내 문서가 결과 창 밖에 있을 때만
  `guidance_candidate`를 별도로 낸다(결과 한 건과 같은 모양). `results`의 순서·개수는 바꾸지 않는다.
  비규칙 질의는 창 안에 안내가 있거나 후보가 없으면 필드를 생략한다. 안내 후보 풀은 메모리에 보관하고
  색인 reload 때 비운다. 지역·요청 필터와 상세 존재 여부는 매 요청에 확인한다.
  주제 검색 자체를 범용 FAQ 검색어로 바꾸지 않으며, 어휘 코퍼스는 초기화가 끝난 뒤 동시 요청에 공개한다.

- 관계는 상세의 `semantic`이 키·쪽수·형식이라고 한 인자를 근거로 쓰지 않는다. 지역 코드는 이름이 달라도
  체계가 맞으면 잇는다(법정동 10자리 → 시군구 5자리는 앞 5자리). 전량 배치(`relations.jsonl`)는 전체
  문서의 1%를 넘거나 한 호스트 문서의 절반 이상에 나오는 이름을 틀로 보고 뺀다.

## 알려진 색인 제약

- Search 색인 교체는 다중 파일 비원자, 내부 키는 source 없는 `api_id`다(알려진 부채, 후속 작업).

## searcher 구현 진입점

`backend/component.py`, `indexing/index_builder.py`, `catalog/{detail_service,listing,freshness}.py`, `search/ranking.py`

목록 검색은 제목·분류 경로의 복합어도 CJK bigram으로 부분 일치시킨다(예: `산림` ↔ `산림생산동향조사`).
후보가 되어도 전체 목록의 공통 상한 밖이면 카드에 나오지 않는다. 제목·경로에 없는 세부 지표어를
동의어로 추정하지 않으므로, 미노출 시 후보 누락과 상한 밖 순위를 구별하고 분류 목록을 이어 확인한다.

허브 목록은 이 폴더에서 `.\venv\Scripts\python.exe -m backend.indexing.detail_list_builder`로 별도 갱신한다(`--source-root`, `--document-root`, `--output`으로 격리 가능). crawler의 `api_storage/detail_lists/` 완료 포인터(없으면 명시적으로 공개된 부분 포인터)·행/변경 해시·상위 문서·명세·허락과 같은 문서 공급 관계 또는 프로필의 다른 문서 상세 필수값 결속을 검증하고 `api_storage/search/index/detail_lists/`에 독립 BM25 세대를 만든다. 변경이 없으면 쓰기·토큰화가 없고 행 해시가 같은 토큰은 재사용하며 임베딩·문서 `/build`·FAISS·관계 그래프와 결속하지 않는다. `/search`는 `include_detail_items=true`일 때만 기존 문서 결과와 별개로 설정 `DETAIL_LIST_RESULT_LIMIT=5` 이하의 `detail_items`와 상태를 내며 같은 문서·목록의 공백 정규화 제목은 최고 순위 하나로 접고 다음 제목으로 채운다. 같은 `item_id` 중복은 제거하며 서로 다른 식별자 수를 `same_title_count`로 표시한다. 대표 외 다른 식별자는 기존 순위대로 최대 3개(`SAME_TITLE_ALTERNATIVE_LIMIT`)의 `same_title_alternatives`에 `service_id`·`list_id`·`item_id`·검증된 `detail_call`·상속 `license`로 남긴다. 제목이나 ID 숫자로 표 사이 신구 관계를 추정하지 않는다. 이 묶기는 검색 시점에 하므로 기존 목록 색인 재생성이 필요 없다. 문서 검색의 질의 전용 `query_tokens`를 재사용하며 행 토큰이나 동의어는 늘리지 않는다. 목록별 상한은 실제 연 항목 적중을 낮춰 채택하지 않았고 전체 순위를 유지한다. 트리·연쇄에는 검증한 프로필·부모 식별자로 `sibling_call`을 요청 시 조립하므로 기존 색인은 다시 쓰지 않는다.  공개 거름(`NARA_SEARCH_PUBLIC_VIEW=1`)이 켜지면 상한 전에 상속 허락이 재배포가 아닌 목록을 걸러 항목 자리를 내지 않고 `detail_items_status.restricted_lists`에 목록만 표시한다(상한은 재배포 항목으로 채운다). 문서 `top_k`·순서·개수·`guidance_candidate`는 그대로이고 기존 요청에는 새 필드가 없다. 부분 목록은 같은 결속의 이전 행을 부재만으로 삭제하지 않고 카드가 0장이어도 필터·public 허락을 통과한 `collecting_lists`에 진행 범위를 알리며 checkpoint는 읽지 않는다. 검색마다 작은 공개 포인터와 상위 결속을 확인해 완성된 파생 세대만 교환하며 수집 세대가 앞서면 그 목록은 `out_of_date`로 제외한다. 이전 완료본의 최근 갱신 실패도 표시하며 최대 나이가 미설정이면 최신성은 `unknown`이다. 부분 스냅샷의 마지막 partial이 crawler의 `stop_kind=limit`이면 계획된 중단으로 보아 갱신 실패로 표시하지 않고, 오류·failed·부류 미확인 및 완료본의 갱신 중단은 기존 실패 판정을 유지한다. 다른 문서 상세에는 대상 ID와 `binding=cross_document`를 표시하되 상속 허락은 목록 문서를 따르고, 자료 조회는 추가 입력 안내만 낸다. 상태에 목록별 행 격리 건수를 표시한다. 번호 코드/이름 짝은 분류 축이며 실제 응답 열 확인용 구조 힌트를 HTTP로 전달한다. 계층·소계는 추론하지 않는다. 0건은 저장된 범위에서의 미적중이고 제목은 답의 본문 근거가 아니다.


항목 목록의 평면 분류와 짧은 설명은 crawler 프로필에서 선택한 값만 받는다. 제목·기관·분류·식별자와 함께 설명도 독립 BM25에 넣으며 문서 순위는 바꾸지 않는다. 같은 문서 상세의 `cond[출력필드::EQ]`는 명세에 있는 출력 식별자와 상세 인자에 결속한다. 항목 `detail_call`은 프로필의 상수 쪽 인자까지 보존한다. 설명은 Search HTTP에서 최대 720자이며 MCP 소비 경계는 별도로 축약한다. 이 토큰 계약 변경 뒤 기존 목록 builder를 한 번 실행해야 한다.

항목 검색은 첫 사용 때 불변 세대를 한 번 읽어 숫자 역색인·길이 보정·Counter 키 순서·제목 묶음 순번을 준비한다. 요청마다 모든 적중의 점수를 계산하되, 부동소수점 가산 순서의 오차 범위가 상위 경계에 닿는 행은 원래 순서로 다시 계산한다. 정확 ID 우선·미반올림 점수·행 키 동점 순서를 유지하고, 상위 제목 묶음과 잘림 확인용 다음 묶음의 전체 적중만 SQLite에서 일괄 읽는다. 같은 제목의 개수·대안·일치 필드는 기존 계산을 따른다. 원문 payload·호출·허락은 메모리에 복제하지 않으며 필터·public 허락·원본 결속 검증은 순위 제한 전에 적용한다. 공개·최근 실행 manifest는 요청마다 전체 바이트·해시를 검증한다. 해시가 같으면 공개본은 Search가 쓰는 메타데이터, 실행본은 run ID·상태·중단 종류 세 값의 해석만 재사용한다. 큰 수집 진행 장부는 보관하지 않으며 상위·교차 문서 결속도 계속 검증한다. mtime만으로 내용이 같다고 보지 않는다. 이 검색 최적화는 기존 `rows.sqlite3`를 그대로 읽으므로 재색인이 필요 없다. 첫 항목 검색과 세대 교체에는 준비 비용이 남는다.
