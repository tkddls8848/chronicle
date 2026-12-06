# Refinery

파일로만 받는 파일데이터(crawler `fileData_csv` 문서)의 원본(CSV·TSV·xlsx 및 ZIP 표 묶음)을 받아 표마다 Parquet으로
정규화하고, 파일 전량을 기준으로 거르고 집계하는 읽기 전용 질의 API를 낸다. MCP의 `call_public_api`는
파일을 매번 내려받아 앞 1MB만 보므로 큰 파일은 "0건"이나 부분 집계가 정답처럼 나온다. refinery로 받아 둔
표는 크기와 관계없이 전량을 기준으로 답하고, 답에는 원본 이름·받은 시각·전체 행 수·일치 행 수가 붙는다.

## 결정 사항

| 항목 | 결정 |
|---|---|
| 쓰임새 | 파일 안 값 조회·집계. 여러 파일을 합친 비교(컬럼 매핑)는 범위 밖 |
| 모듈 | `modules/refinery/`. 원본 수신·전처리·저장·질의를 모두 소유 |
| 실행 표면 | CLI. 브라우저 제어 UI는 이 모듈에 없다. 필요하면 바깥 도구가 이 CLI를 하위 프로세스로 부른다 |
| 질의 제공 | 사용자 PC의 파일 서버(:8011, `dataportal_search.server.files`, MCP가 하위 프로세스로 띄움)의 `/data/files`에 질의와 `prepare` 경로만 올린다. loopback 고정 |
| 요청 시 받기 | MCP `query_file_data`는 표가 없으면 CSV·TSV·xlsx와 그 ZIP 묶음을 한 번 받아 전처리한다 |
| 요청 캐시 | `on_demand/`에 별도 보관하고 크기 상한 안에서 오래 안 쓴 문서부터 삭제한다. 미리 준비한 표·문서번호 CSV는 삭제하지 않는다 |
| 저장 형식 | 표마다 Parquet(zstd) 하나 + `manifest.json`. 질의는 메모리 DuckDB |
| 형식 범위 | CSV·TSV·xlsx 및 그 파일을 담은 ZIP. 옛 xls·hwp(OLE)·pdf는 `unsupported` |
| 대상 | CLI(`select`)는 crawler `fileData_csv` 문서만 읽는다. 질의 서버는 `fileData_csv`·`fileData_api`(포털이 오픈API로도 주는 파일데이터) 둘 다 요청 본문의 포털 주소로 받는다 |
| 받아 둔 원본 CSV | 저장소 밖 스크립트가 받아 둔 `api_storage/fileData_test_csv_files`를 `import-legacy`로 한 번 가져온다 |
| 문서번호 CSV 조회 | `api_storage/fileData_csv_file/{api_id}.csv`와 `{api_id}__*.csv`를 요청 시 읽어 임시 표로 제공한다. 원본·매니페스트를 수정하지 않는다 |
| 의존성 | `duckdb`, `openpyxl` |

## 구조와 경계

```text
modules/refinery/
  main.py               CLI: fetch · process · run(fetch 후 process) · import-legacy
  component.py          질의 API(create_component). 파일 서버(:8011)가 문자열 import한다
  refinery_app/
    config.py           저장 경로·수신 한도·규칙 버전(NORMALIZER_VERSION)
    store.py            매니페스트·경로 규칙·원자 쓰기
    targets.py          crawler fileData_csv 문서(CLI) 또는 준비 요청 본문(서버) -> FileTarget
    fetch.py            원본 수신
    archives.py         ZIP 항목 안전 검사·이름 복원·임시 풀기
    legacy.py           받아 둔 원본 CSV 가져오기
    local_csv.py        문서번호 CSV를 찾아 임시 표로 읽기·변경 감지·캐시
    on_demand.py        요청 시 수신·전처리, 일일 예산·실패 만료·LRU 캐시
    types.py · tabular.py · parquet.py · process.py   전처리(타입 판별·읽기·쓰기·조율)
    query.py            구조화 질의·SQL 모드 선택 -> DuckDB SQL
    sql_query.py        읽기 전용 SQL 해석·파일 접근 격리·결과 제한
  tests/
```

- `api_storage/refinery/`의 형식과 질의 해석은 refinery만 바꾼다.
  검색 서비스의 저장소 통합 후에도 이 배치와 `REFINERY_*` 경로 재정의는 유지한다.
  Search·MCP의 새 폴더와 같은 루트 볼륨을 쓴다. 테스트·코드 작업은 운영 자료에 쓰지 않고,
  refinery 런타임의 자기 폴더 쓰기는 정상 동작이다.
- crawler 문서는 데이터 계약(`api_spec.operations[].url`·`summary`)으로만 읽는다. crawler를 import하지
  않는다. 수신·인코딩 판별처럼 crawler `profiling/`과 겹치는 코드는 복제했고 그 이유를 각 파일에 적었다.
- 다른 포털 서비스(crawler·refresher·enlister)나 `portal_login`을 import하지 않는다. 이 폴더만 떼어 내도 선다.
  경계 테스트가 이 폴더의 import를 확인한다.
- `refinery_app/` 안에서는 상대 import만 쓴다. 파일 서버가 `modules.refinery.component`로 올릴 때와
  CLI가 `refinery_app`으로 올릴 때 같은 코드가 돈다.
- 질의 API는 `fileData_csv:{api_id}` 정규형만 받는다. service_id 정규화는 searcher가 한다.
- `.env`를 읽지 않는다. 경로는 `REFINERY_STORAGE_DIR`·`REFINERY_SOURCE_DIR`·`REFINERY_LEGACY_DIR`·`REFINERY_LOCAL_CSV_DIR`
  환경변수로만 바꿀 수 있다(기본은 저장소 `api_storage/` 아래이고, `NARA_DATA_ROOT`를 주면 그 아래다).

## 문서번호 CSV 직접 조회

`/services/fileData_csv:{api_id}/tables`는 문서번호 CSV를 먼저 찾는다. ZIP에서 이미 추출된 분할 CSV는
각각 별도 표로 내며 표 ID는 목록 응답에서 선택한다. 원본 CSV가 없으면 기존 refinery 매니페스트의 표를
사용한다. 파일이 있지만 인코딩·형식·크기 등의 문제로 읽지 못하면 `unavailable`에 원인을 남긴다.
이때 옛 매니페스트의 값으로 바꾸어 답하지 않는다.

직접 조회도 기존 전처리 규칙과 파일 크기 한도(기본 200MB)를 따른다. 질의용 Parquet은 시스템 임시
폴더에만 만들고, 원본과 `api_storage/refinery`에는 쓰지 않는다. 성공한 임시 표는 최대 16개·256MB까지
보관하며 원본의 크기·수정 시각이 바뀌면 다시 읽는다. 조회 중 캐시에서 빠진 표는 해당 조회가 끝날 때까지
보존한다. `modified_at`은 파일 수정 시각이며 내려받은 시각(`fetched_at`)이 아니다. 형식이 달라 제외한
행 수와 읽지 못한 분할 파일도 응답에 표시한다.

## 요청 시 파일 받기

`POST /services/fileData_csv:{api_id}/prepare`는 받을 파일 주소를 요청 본문에 싣는다. 이 서버는 저장 문서
(`api_storage/fileData_csv`)를 읽지 않는다. 사용자 PC에는 그 폴더가 없기 때문이다. MCP가 Search 상세에서 읽은 값을 그대로 싣는다.

```json
{"files": [{"url": "https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_…&fileDetailSn=1", "name": "표시 이름"}],
 "delivery": "portal", "agency_url": "https://제공기관/…"}
```

`files`(최대 32개, 항목은 `url`과 선택 `name`만)가 받을 파일이고 `delivery`(`portal`·`agency`)·`agency_url`은 기관 자체 제공 문서의
안내문에만 쓴다(기관 주소는 받지 않는다). **주소 검사**(`targets_from_request`·`file_key`): `https`·호스트 `www.data.go.kr`(접미·접두 변형 불가)·
포트 443·사용자정보 없음·경로 `/cmm/cmm/fileDownload.do`·`atchFileId`(`FILE_숫자`)와 `fileDetailSn`(숫자)이 있어야 한다.
하나라도 어긋나거나 모르는 항목·모양이면 요청 전체를 400으로 거절하고 아무것도 받지 않는다. 받는 중 리다이렉트도 요청마다 같은
규칙(https·`www.data.go.kr`·443)을 검사해 포털 밖으로는 따라가지 않는다. 본문 `{}`(주소 없음)은 이미 있는 표가 있으면 그대로 돌려주고,
받아야 하면 `no_download`로 실패한다. 같은 요청(주소·이름·제공형태)의 실패만 만료까지 캐시하고 요청이 달라지면 다시 시도한다.
문서번호 CSV와 미리 준비된 표가 없을 때 요청의 포털 내려받기 연산만 골라 기존 `fetch`·`process`를
실행한다. xlsx는 읽을 수 있는 시트마다 별도 표가 되고 ZIP은 아래 안전 규칙으로 항목을 읽는다. ZIP 안의
일부 항목만 읽히면 그 표와 `unavailable` 사유를 함께 낸다. 여러 내려받기 연산 중 하나라도 수신·전처리에 실패하면
그 요청의 임시 결과는 공개하지 않고 실패 사유를 낸다. `fileData_api`도 같은 방식으로 받는다(사용자 로컬 CSV는 `fileData_csv`만 잇는다).

MCP `query_file_data`가 표가 없을 때 이 경로를 먼저 부르고, 성공하면 바로 전량 질의한다.
파일 서버는 loopback 고정 주소(`127.0.0.1:8011`)에만 바인딩한다. robots를 읽지 못하거나 거절되면 파일을 받지 않는다.

| 환경변수(설정 필드) | 기본값 | 기준 |
|---|---|---|
| `REFINERY_ON_DEMAND_MAX_BYTES` (`on_demand_max_bytes`) | 200MiB/파일 | 기존 수신 상한 유지. `max_bytes`와 남은 일일 바이트 중 더 작은 값도 적용 |
| `REFINERY_ON_DEMAND_DAILY_REQUESTS` (`on_demand_daily_requests`) | 20회/UTC 일 | 개인용 요청 수신이 전량 수집으로 번지지 않도록 파일 시도 횟수 제한. 실패도 포함 |
| `REFINERY_ON_DEMAND_DAILY_BYTES` (`on_demand_daily_bytes`) | 1GiB/UTC 일 | 파일 시도 상한과 별도로 큰 파일 수신량 제한 |
| `REFINERY_ON_DEMAND_CACHE_BYTES` (`on_demand_cache_bytes`) | 2GiB | 공개 캐시의 원본·Parquet·문서 매니페스트 합. 수신 당일 한도의 두 배로 재사용 여유 확보 |
| `REFINERY_ON_DEMAND_FAILURE_TTL` (`on_demand_failure_ttl`) | 3600초 | 같은 오류로 반복 수신하지 않되 일시적 포털 실패를 다시 시도할 기회 제공 |

수신은 동시에 하나이며 같은 문서의 중복 요청은 첫 결과를 함께 쓴다. 프로세스 간 파일 잠금으로 예산도
같이 보호한다. UTC 날짜가 바뀌면 일일 예산을 새로 계산한다. 수신 전 바이트를 예약하고 정상 종료 때
받은 양으로 정산하므로 중단으로 비용이 사라지지 않는다. ZIP은 압축 원본과 선언된 풀린 총 크기 중 큰 값으로
정산한다(지원하지 않는 항목도 포함). 풀린 크기가 남은 일일 예산보다 크면 풀기 전에 거절하고, 이 경우 받은
압축 원본 바이트만 센다. robots·HTTP 헤더는 파일 바이트에 포함하지 않는다.
파일 수신에는 기존 60초 상한과 요청 간격을 적용한다. 전처리·대기 시간은 별도이므로 MCP의 준비 요청에는
일반 조회의 30초 HTTP 제한을 쓰지 않는다.

성공은 `ok=true`, `newly_fetched`, `cache_hit`, `tables`를 낸다. 표마다 `fetched_at`·`bytes`·`rows`가 있고,
질의의 `source`에도 받은 시각·원본 크기·전체 행 수를 보존한다. LRU는 표 목록·질의 접근 시각을 쓴다.
질의 중에는 그 캐시를 지우지 않는다. 전처리 중 결과는 `staging`에만 있고 성공할 때 문서 단위로 공개한다.
중단 후 남은 임시 문서·공개되지 않은 사본은 다음 준비 요청에서 정리한다.

실패는 `ok=false`, `diagnosis.cause`로 `no_download`·`robots_denied`·`robots_unavailable`·
`too_large`·`unsupported`·`read_failed`·`download_failed`·`download_timeout`·`daily_requests`·`daily_bytes`·
`cache_full`을 구분한다. 같은 문서 내용의 실패는 만료까지 `failure_cached=true`와 `retry_after`(Unix 시각)를
내며 다시 받지 않는다. 요청이 달라지면(예: 문서가 새 파일 주소를 밝힘) 다시 시도한다. xls·hwp(OLE)·pdf는 `unsupported`다.

## 저장 형식

```text
api_storage/refinery/
  manifest.json
  raw/{api_id}/{파일키}.{csv|tsv|xlsx}
  tables/{api_id}/{표ID}.parquet
  on_demand/
    state.json           UTC 일일 예산·접근 시각·만료 있는 실패 기록
    documents/{api_id}/   해당 문서의 manifest.json·raw/·tables/ (같은 파일/표 형식)
    staging/{임시ID}/      수신·전처리가 끝나기 전 임시 문서 (성공 시 documents로 교체)
```

**파일키**는 내려받기 URL의 `atchFileId`와 `fileDetailSn`으로 만든다(`FILE_000000003656543-1`). 문서 하나에
파일이 여럿일 수 있고 한글 파일명은 바뀔 수 있어서다. **표ID**는 CSV·TSV는 파일키 그대로, xlsx는 시트마다
`{파일키}--s{시트순번}`(1부터)이다.

```json
{
  "format_version": 1,
  "updated_at": "2026-10-11T23:00:00+09:00",
  "files": {
    "FILE_000000003656543-1": {
      "api_id": "15159892",
      "name": "경기도 안산시_무단투기쓰레기 감시용 CCTV 현황_20260615",
      "url": "https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_000000003656543&fileDetailSn=1&insertDataPrcus=N",
      "origin": "fetch",
      "fetched_at": "2026-10-11T23:00:00+09:00",
      "bytes": 15515,
      "sha256": "…",
      "format": "csv",
      "fetch_status": "ok",
      "fetch_error": null,
      "raw_path": "raw/15159892/FILE_000000003656543-1.csv",
      "process_status": "ok",
      "process_error": null,
      "process_notes": [],
      "processed_sha256": "…",
      "normalizer_version": 1,
      "tables": [
        {
          "table": "FILE_000000003656543-1",
          "sheet": null,
          "path": "tables/15159892/FILE_000000003656543-1.parquet",
          "rows": 123,
          "dropped_rows": 0,
          "encoding": "cp949",
          "delimiter": ",",
          "header_row": 1,
          "columns": [{"name": "관리기관명", "type": "text"}]
        }
      ]
    }
  }
}
```

| 필드 | 값 |
|---|---|
| `origin` | `fetch` \| `legacy-import` \| `on_demand`(요청 캐시 안에서만) |
| `format` | `csv` \| `tsv` \| `xlsx` \| `zip` \| `pdf` \| `ole`(옛 xls·hwp) \| `html`(포털 오류 화면) \| `binary`(이미지·NUL이 든 파일) \| `unknown`(빈 파일 등) |
| `fetch_status` | `ok` \| `unsupported` \| `too-large` \| `failed` |
| `process_status` | `pending` \| `ok` \| `error`. 원본이 없으면(`fetch_status`가 `ok`가 아니면) `pending` |
| `process_notes` | 표로 만들었지만 남길 메모(예: 헤더를 찾지 못해 건너뛴 xlsx 시트) |
| 컬럼 `type` | `text` \| `integer` \| `float` \| `date` \| `timestamp` |

- 값 분포나 범주 목록은 매니페스트에 넣지 않는다. 질의 API가 그때그때 계산한다.
- 매니페스트·원본·Parquet은 모두 같은 폴더의 임시 파일(`.tmp-` 접두어) → fsync → 교체로 쓴다. 끊긴
  실행이 남긴 임시 파일은 다음 실행이 지운다. 쓰는 쪽은 한 번에 한 실행이다(CLI를 동시에
  두 번 돌리는 것은 사용자 책임이다). 읽는 쪽(파일 서버)은 매니페스트의 수정 시각이 바뀌었을 때만 다시 읽는다.

## 설치

의존성은 `duckdb`·`openpyxl`(질의 컴포넌트는 FastAPI도 쓴다)이다. 검색 서비스 환경(`apps/dataportal_search/requirements.txt`)에
모두 들어 있다. 아래 명령은 이 패키지를 설치한 파이썬으로 돌린다.

## CLI

```powershell
cd modules\refinery
python main.py fetch --api-id 15159892            # 원본 받기
python main.py process --start 15159800 --end 15159999
python main.py run --all                           # 받은 뒤 표로 만들기
python main.py fetch --all --refresh               # 이미 받은 파일도 다시 받기
python main.py import-legacy                       # 받아 둔 원본 CSV 가져오기(--from 폴더)
```

출력은 파일마다 한 줄이고 끝에 요약 한 줄이 붙는다.

```text
[받음] 15159892 FILE_000000003656543-1 csv 15.2KB
[처리] 15159892 FILE_000000003656543-1 표 1개 123행
[대상 아님] 15159893 받을 파일이 없습니다(api_spec 없음)
총 1 · 받음 1 · 건너뜀 0 · 지원 안 함 0 · 너무 큼 0 · 실패 0
```

종료 코드는 대상 전부가 받기 실패·전처리 오류이면 1, 대상 지정이 잘못되면 2, 그 밖은 0이다. 일부만 실패하면
0으로 끝나고 실패 건은 결과 줄과 요약에 남는다.

## 대상 고르기

`fetch`·`process`·`run`은 아래 셋 중 하나만 받는다(둘 이상이면 거부한다).

- `--api-id`(여러 번): 7~8자리 숫자 또는 `fileData_csv:{api_id}`.
- `--start`·`--end`: 로컬 `api_storage/fileData_csv/`의 문서번호 범위(양끝 포함).
- `--all`: 로컬 fileData_csv 문서 전체.

ID로 직접 고른 문서가 없거나 받을 파일이 없으면 즉시 실패한다. 범위·전체에서 계약에 맞지 않는 문서는
사유와 함께 건너뛴다(enlister와 같다). 받을 파일은 문서의 `api_spec.operations[]` 중 `url`이
`https://www.data.go.kr/cmm/cmm/fileDownload.do`이면서 `atchFileId`(`FILE_숫자`)·`fileDetailSn`(숫자)이 있는
연산이고, 이름은 연산의 `summary`다. 이름이 문서번호가 아닌 파일은 문서로 읽지 않는다.

오픈API로도 주는 파일데이터는 CLI가 저장 문서에서 고르지 않는다. crawler가 그런 문서를 `fileData_api/`에 두므로
`select`는 `fileData_csv/`만 읽는다. 질의 서버 요청 시 수신(`prepare`)은 `fileData_api:{번호}`도 받는다.

## 원본 수신 (fetch)

수신 한도·robots·원본 보존은 [모듈 계약](#모듈-계약)을 따른다. robots.txt는 실행마다 한 번 읽는다.
수신은 재시도하지 않으며 실패는 `failed`로 남고 다시 돌리면 다시 시도한다.
- 임시 파일로 스트리밍하면서 sha256을 계산한다. 200MB를 넘으면 그 자리에서 끊고 `too-large`로 남긴다.
- 앞 바이트로 형식을 가린다. `PK\x03\x04`는 zip을 열어 `xl/workbook.xml`이 있으면 xlsx, 아니면 zip.
  `%PDF`는 pdf, OLE(`\xd0\xcf\x11\xe0`)는 ole. PNG·JPEG·GIF 서명이나 앞 4KB에 NUL이 있으면 binary,
  BOM·공백 뒤가 `<!doctype html`·`<html`이면 html이다(포털은 파일이 없을 때 HTTP 200으로 오류 화면을
  준다). 그 밖은 텍스트로 보고 첫 줄에 탭이 쉼표보다 많으면 tsv, 아니면 csv다. 빈 파일은 unknown이다.
  확장자와 Content-Type은 믿지 않는다.
- `unsupported`·`too-large`·`failed`는 원본을 남기지 않는다.
- 매니페스트에 그 파일키가 `fetch_status: ok`로 있으면 건너뛴다. `--refresh`면 다시 받는다. 다시 받기가
  실패하면 앞서 받은 원본·표와 매니페스트 기록을 그대로 둔다. 포털은 파일을 바꾸면 보통 `atchFileId`가
  바뀌어 새 키가 된다.

## 받아 둔 원본 CSV 가져오기 (import-legacy)

- 기본 폴더는 `api_storage/fileData_test_csv_files`(`--from`으로 바꾼다). 그 폴더 `_manifest.json`의
  `files[]` 중 `status`가 `ok`인 항목을 읽는다.
- 각 항목의 `url`로 파일키를 만들고, 로컬 fileData_csv 문서의 받을 파일과 URL이 같은 것만 가져온다.
  형식 판별과 크기 상한은 fetch와 같다. 파일 이름이 그 폴더를 벗어나면 읽지 않는다.
- 원본을 `raw/`로 복사하고 sha256을 계산한다. `fetched_at`은 원본 파일의 수정 시각, `origin`은
  `legacy-import`다. 이미 `ok`인 파일키는 건너뛴다.
- 맞는 문서가 없는 항목(`문서 없음`)과 파일이 없는 항목(`파일 없음`)은 사유와 함께 출력한다. 원본 폴더는
  건드리지 않는다(지우는 것은 사람이 한다).

## 전처리 (process)

`fetch_status: ok`인 파일 중 `processed_sha256`이 지금 `sha256`과 다르거나 `normalizer_version`이 지금 규칙
버전과 다른 것만 처리한다. 결과가 `error`여도 원본이나 규칙이 바뀌기 전에는 다시 처리하지 않는다(같은
원본은 같은 결과를 낸다). 파일 하나의 실패로 실행 전체가 멈추지 않는다. 디스크·메모리 부족이나 읽는 쪽이 쥔
파일처럼 원본 탓이 아닌 실패는 매니페스트를 바꾸지 않고 다음 실행이 다시 처리한다.

CSV·TSV:

1. **인코딩**: 파일 전체를 `utf-8-sig`, 그다음 `cp949`로 엄격하게 디코딩한다. 둘 다 실패하면 `error`
   ("인코딩을 판별하지 못했습니다")다. 너그러운 대체 디코딩을 하지 않는다.
2. **구분자**: 처음 50줄로 `, \t | ;` 중에서 판별한다. 판별하지 못하면 `,`. tsv는 탭이다.
3. **헤더**: 첫 행. 오른쪽 끝의 빈 칸(행 끝 구분자)은 뗀다. 앞뒤 공백과 BOM을 지우고, 빈 이름은
   `컬럼_{순번}`, 중복 이름은 뒤에 `_2`·`_3`을 붙인다. 중복은 대소문자를 가리지 않고 센다(DuckDB는
   `ID`·`id`를 같은 이름으로 본다).
4. **행 모양**: 헤더 폭보다 넘치는 칸이 모두 비어 있으면 무시한다. 칸 수가 다른 행은 빼고
   `dropped_rows`에 센다. 데이터 행의 5%를 넘으면 `error`. 완전히 빈 행은 세지 않고 버린다.

xlsx:

- `openpyxl`을 `read_only=True, data_only=True`로 연다. 수식은 저장된 결과값을 쓰고, 결과값이 없으면
  빈 칸이다. 숨긴 시트도 읽는다. 병합 셀은 왼쪽 위 칸에만 값이 있는 그대로 둔다. 시트의 `<dimension>`은
  틀리게 쓰는 내보내기 도구가 있어 믿지 않고 다시 잰다.
- 시트마다 표 하나. **헤더 행**은 처음 20행 중 비어 있지 않은 칸 수가 그 20행의 최대 칸 수의 절반
  이상(최소 2)인 첫 행이다. 그 위의 행(제목·작성 기관 등)은 버린다. 헤더를 찾지 못한 시트는 건너뛰고
  `process_notes`에 남긴다. 표가 하나도 없으면 `error`다.
- 숫자·날짜 셀은 원래 타입을 쓰고 문자열 셀만 아래 타입 규칙을 거친다. 짧은 행은 빈 칸으로 채운다.

타입 판별(표 전체 값 기준). 컬럼의 비결측 값이 **모두** 한 타입 규칙을 만족할 때만 그 타입이고, 하나라도
어긋나면 `text`다.

- **결측**: 빈 칸, 공백만 있는 칸, `-`.
- **text로 남는 것**: 소수점 없이 길이 2 이상이면서 `0`으로 시작하는 숫자열(법정동코드·우편번호),
  하이픈이 든 숫자열(전화번호), 앞에 `+`가 붙은 숫자.
- **integer**: `-?\d+` 또는 천 단위 쉼표 `-?\d{1,3}(,\d{3})+`. 쉼표를 지워 저장한다. 64비트 범위를 넘으면 text.
- **float**: integer 규칙에 소수부 `\.\d+`가 붙은 것.
- **date**: `YYYY-MM-DD`·`YYYY.MM.DD`·`YYYY/MM/DD`(한 자리 월·일 허용)로 유효한 날짜. 8자리 숫자
  (`YYYYMMDD`)는 컬럼 이름에 `일자`·`날짜`·`일시`·`date`가 들어 있고 모두 유효한 날짜일 때만 date다.
- **timestamp**: date 형식 뒤에 ` HH:MM` 또는 ` HH:MM:SS`. xlsx 날짜 셀은 시각이 모두 00:00이면 date,
  아니면 timestamp.

정규화한 행을 UTF-8 CSV 임시 파일로 쓰고, DuckDB가 판별한 타입으로 CAST해 Parquet(zstd)으로 쓴다. 컬럼
이름은 원래 이름(한글)을 그대로 쓴다. 위 규칙을 바꾸면 `config.NORMALIZER_VERSION`을 올린다. 올리면 다음
`process`가 모든 표를 다시 만든다.

## 질의 API

`component.py`가 만드는 FastAPI 앱이다. 파일 서버(:8011)는 `/data/files` 아래에 아래 네 경로만 낸다
(`apps/dataportal_search/server/app.py`의 `FILE_PATHS`, `create_files_app`). `prepare`만 파일 캐시를 만들고 나머지는 값을 조회한다.

### `GET /health`

`{"ok": true, "tables": 812, "fetch": {"ok": 790, "unsupported": 31}, "process": {"ok": 786, "error": 4}}`
(`fetch_status`별 파일 수, 받은 파일의 `process_status`별 파일 수)

### `GET /services/{service_id}/tables`

문서의 표 목록. `service_id`가 `fileData_csv:{api_id}` 꼴이 아니면 400, 로컬 사본이 없으면 404다. 표로
만들지 못한 파일은 `unavailable`에 사유와 함께 싣는다.

```json
{"service_id": "fileData_csv:15159892",
 "tables": [{"table": "FILE_000000003656543-1", "name": "경기도 안산시_…_20260615", "sheet": null,
             "fetched_at": "…", "origin": "fetch", "rows": 123,
             "columns": [{"name": "관리기관명", "type": "text"}]}],
 "unavailable": [{"file": "FILE_…-2", "name": "…", "reason": "인코딩을 판별하지 못했습니다(utf-8·cp949가 아님)."}]}
```

### `POST /services/{service_id}/tables/{table}/query`

JSON 본문이라 POST이지만 읽기 전용이다. 구조 인자 또는 `sql` 중 한 모드만 쓴다.

`{"sql": "…"}`이면 선택한 표 하나를 `t`로 조회한다. 열 이름은 원래 한국어 그대로이며 큰따옴표로
인용한다. 여러 단계 집계·비율·순위·기간 차이는 중간 결과를 받지 않고 SQL 한 문장에서 계산한다.

```json
{"sql": "WITH a AS (SELECT \"관리기관명\", sum(\"카메라대수\") AS n FROM t GROUP BY 1) SELECT *, n / sum(n) OVER () AS ratio FROM a ORDER BY n DESC"}
```

- `sql`과 구조 인자(`limit`·`offset`·빈 목록 포함) 또는 다른 항목을 함께 주면 400이다.
- DuckDB 파서로 문장 하나·SELECT 종류인지 확인하고 원문 첫 토큰도 SELECT·WITH로 제한한다.
  WITH의 마지막 문장도 SELECT여야 한다. 일부 PRAGMA는 파서에서 SELECT로 변환되므로 원문에서 별도로 거절한다.
  COPY·ATTACH·PRAGMA·SET·INSTALL·LOAD·CREATE 등은 문장 종류를 밝혀 400으로 거절한다.
- 새 메모리 연결에 선택한 Parquet의 절대 경로 하나만 `allowed_paths`로 허용한다(`allowed_directories`는 비움).
  `enable_external_access=false`로 다른 파일·주소·glob 접근을 막고 `lock_configuration=true`로 설정을 잠근다.
  확장 자동 설치·로드와 Python 변수의 표 대체도 끈다. `read_csv`·`read_parquet` 등으로 다른 파일을 읽을 수 없다.
- 스레드 2개·메모리 256MB·기존 5초 interrupt 상한을 적용하며 디스크 spill은 쓰지 않는다.
- SQL 결과는 최대 200행·문자열 셀 80자다(공백 유지). `total_rows`는 제한 전 결과 행 수이며 넘으면
  `truncated=true`, 긴 셀의 열은 `cut_columns`다. 날짜·시각은 ISO 문자열이다. SQL이 만든 배열·구조체·바이트·
  구간·정밀 소수와 비유한 수(inf·nan)는 표시 문자열로 낸다. 원래 SQL은 한 번 평가하며 같은 실행에서 결과 행 수를 센다.
  `basis`에는 로컬 사본의 이름·받은 시각·원본 행 수와 SQL 결과 행 수를 구분한다.
  문서번호 CSV의 수정 시각·받은 시각 미확인·제외 행 수도 보존한다. SQL 결과에는 구조 질의의
  `filtered_rows`·`aggregated`를 추정하지 않는다. 다음 구간은 SQL 안의 ORDER BY·LIMIT·OFFSET으로 고른다.
- 잘못된 SQL은 400, 시간 초과는 504다. DuckDB 원문 오류·경로·입력값을 내보내지 않고 짧은 원인과
  `diagnosis.columns`의 `열이름(타입)` 목록을 낸다. 거절한 문장 종류는 `diagnosis.statement_type`에도 싣는다.

```json
{"mode": "sql", "columns": ["관리기관명", "n", "ratio"],
 "rows": [["단원구청", 5, 0.7142857142857143], ["상록구청", 2, 0.2857142857142857]],
 "total_rows": 2, "matched_rows": 2, "truncated": false,
 "basis": "로컬 사본 기준: 현황(받은 시각 …), 전체 3행에서 SQL 결과 2행"}
```

구조 인자 모드는 다음과 같다.

```json
{"select": ["설치장소", "카메라대수"],
 "where": [{"column": "관리기관명", "op": "contains", "value": "단원"},
           {"column": "카메라대수", "op": ">=", "value": 2}],
 "group_by": [],
 "aggregates": [],
 "order_by": [{"column": "카메라대수", "desc": true}],
 "limit": 50,
 "offset": 0}
```

- `select`: 비우면 모든 컬럼(최대 30개). `group_by`를 쓰면 `select`는 비우고, `group_by` 컬럼과 집계가
  결과 컬럼이 된다.
- `where` 연산: `=` `!=` `>` `>=` `<` `<=` `contains` `starts_with` `ends_with` `in` `is_null` `not_null`.
  조건은 AND로만 묶는다. `contains`·`starts_with`·`ends_with`는 text 컬럼만, 크기 비교는 숫자·날짜 컬럼만
  받는다. `in`은 값 1~100개. 날짜는 `YYYY-MM-DD`, 시각은 ISO 형식이다.
- `aggregates`: `{"fn": "count"}` 또는 `{"fn": "sum|avg|min|max", "column": …}`. sum·avg는 숫자 컬럼만.
  결과 컬럼 이름은 `count`·`sum(카메라대수)` 꼴이다.
- `order_by`: 결과 컬럼 이름만 받는다.
- `limit` 1~200(기본 50), `offset` 0 이상.
- **안전**: 컬럼 이름은 그 표의 스키마(또는 집계 결과 컬럼)에 있는 것만 받아
  큰따옴표로 인용하고, 값은 컬럼 타입으로 바꿔 검증한 뒤 파라미터로 바인딩한다. 잘못된 요청은 400과
  고칠 수 있는 문장이다. 없는 표는 404다.
- **한도**: 질의마다 새 메모리 DuckDB 연결을 쓰고 5초가 지나면 중단하고 504. 셀은 200자에서 자른다.

```json
{"service_id": "fileData_csv:15159892", "table": "FILE_000000003656543-1",
 "source": {"name": "경기도 안산시_…_20260615", "fetched_at": "…", "origin": "fetch", "total_rows": 123},
 "aggregated": false,
 "filtered_rows": 7,
 "matched_rows": 7,
 "columns": ["설치장소", "카메라대수"],
 "rows": [["단원구 …", 4]],
 "truncated": false}
```

`matched_rows`는 `limit` 적용 전의 결과 행 수다(집계면 그룹 수). `filtered_rows`는 집계 전에 `where`에 맞은
원본 행 수이고, 집계가 아니면 `matched_rows`와 같다. `aggregated`는 `group_by`나 `aggregates`를 썼는지다.

MCP `dataportal_search`의 `query_file_data`가 이 API를 부르고(구조 인자 최대 50행·SQL 최대 200행, 셀 80자), `get_api_detail`은
fileData_csv 문서에 `local_tables`를 싣는다(`apps/dataportal_search/mcp/README.md`).

## 테스트

테스트는 네트워크를 쓰지 않고 실제 `api_storage`를 열지 않는다(`tmp_path`의 `Settings`를 넘긴다).

```powershell
cd modules\refinery
python -m pytest -q tests --basetemp C:\tmp\nara-pytest-refinery -p no:cacheprovider
```

## ZIP 표 묶음

- 항목 수 최대 **128개**(디렉터리 포함), 경로 깊이 최대 **8단계**, 각 항목 압축비 최대 **100:1**이다.
  작은 표 묶음을 읽기 위한 한도이며 대량 파일 묶음과 과도한 팽창을 막는다.
- 풀린 총 크기는 기존 `max_bytes`(기본 **200MiB**) 이하다. 요청 시에는 파일 한도·요청 파일 한도·남은
  일일 바이트 예산 중 가장 작은 값이다. 크기는 모든 항목의 선언값을 먼저 합산하고, 실제로 풀 때도
  스트림 바이트와 항목 크기를 확인한다. 일일 예산에도 위의 풀린 크기를 반영해 ZIP으로 우회하지 못한다.
- UTF-8 이름 표시가 없으면 원래 이름 바이트를 cp949로 풀어 보고, 실패하면 ZIP의 기본 이름을 둔다.
  절대 경로·드라이브 경로·`..`·깊이 초과·링크/특수 파일·암호 항목을 거절한다. 원래 경로로 디스크에
  쓰지 않고 시스템 임시 폴더의 번호 파일로 읽으며 종료하면 지운다.
- CSV·TSV·xlsx만 기존 전처리로 보낸다. ZIP 안의 일반 ZIP은 확장자와 실제 서명으로 거절한다.
  xlsx 자체의 OOXML ZIP 컨테이너는 기존 xlsx 경로로 읽는다. 외부 링크·매크로를 실행하지 않는다.
- 표 ID는 `{파일키}--z{항목순번}-{정리한 항목명}-{이름 해시 8자리}`이며 xlsx 시트에는 기존 `--s{순번}`이
  이어진다. 표시 이름에는 원본 이름과 ZIP 항목 이름을 함께 싣는다. 읽지 못한 항목은 `unavailable_members`에
  남기고 표 목록의 `unavailable`, MCP의 `unavailable_files`로 전달한다. 표가 없으면 구체적인 이유와 함께 실패한다.

제공형태가 「기관자체에서 다운로드」여도 포털 사본을 먼저 받는다. 포털이 0바이트를 준 경우에만
`agency_download`로 「포털에 파일이 없고 제공기관 사이트에서 내려받는 문서」임을 알리고 저장 문서의
`info.URL`을 다음 행동에 싣는다. 기관 사이트를 대신 가져오지는 않는다. 일반 포털 문서의 0바이트는
기존 `empty_file`이며 자료가 0건이라는 뜻은 아니다.

## 범위 밖

- 여러 파일을 합친 비교와 컬럼 의미 매핑.
- 옛 xls·hwp·pdf 안의 표와 ZIP 안의 일반 ZIP.
- 행의 벡터 임베딩·의미 검색.
- 로그 회차 나누기, 예약 실행, 포털에서 바뀐 파일 자동 감지.
- searcher 색인에 refinery의 전수 통계를 싣는 일(지금은 crawler `--deep` 프로파일이 맡는다).

## 모듈 계약

- 파일로만 받는 파일데이터(crawler `fileData_csv` 문서)의 원본(CSV·TSV·xlsx)을 받아 표마다 Parquet으로
  정규화하고 질의 API를 낸다. 원본 수신·전처리·저장(`api_storage/refinery/`의 `manifest.json`·`raw/`·`tables/`)·
  질의 해석을 모두 소유한다. 상세 규칙은 `modules/refinery/README.md`에 있다.
- crawler 문서는 데이터 계약(`api_spec.operations[].url`·`summary`)으로만 읽고 crawler를 import하지 않는다.
  `fileData_api`(포털이 오픈API로도 주는 파일데이터)는 CLI가 읽지 않고 요청 시 수신만 받는다. 대상은 ID 목록·번호 범위·전체 중 하나로만 고른다.
- 받는 주소는 `https://www.data.go.kr/cmm/cmm/fileDownload.do`이면서 `atchFileId`·`fileDetailSn`이 있는 것뿐이고,
  파일키는 그 두 값이다. 한 번에 한 건, 요청 사이 1초, 60초, 200MB. robots.txt를 읽지 못하면 받지 않는다
  (404는 허용). 형식은 앞 바이트로 가리고 표로 읽지 못하는 형식(pdf·ole, 포털 오류 화면 html, 이미지 등
  binary)과 너무 큰 파일은 원본을 남기지 않는다. 다시 받기가 실패하면 앞서 받은 원본·표를 그대로 둔다. 모든 쓰기는 임시 파일 → fsync → 교체다.
- 전처리는 엄격하다. 인코딩은 파일 전체를 `utf-8-sig`·`cp949`로만 디코딩해 보고 실패하면 오류로 남긴다
  (깨진 글자를 값으로 내지 않는다). 칸 수가 헤더와 다른 행이 5%를 넘으면 오류다. 타입은 컬럼의 비결측 값이
  모두 한 규칙을 만족할 때만 숫자·날짜이고, 앞자리 0 코드·전화번호는 text로 남는다. 같은 원본(sha256)과 같은
  규칙 버전(`NORMALIZER_VERSION`)은 다시 처리하지 않는다. 규칙을 바꾸면 버전을 올린다. 디스크·메모리 부족이나
  잠긴 파일처럼 원본 탓이 아닌 실패는 기록하지 않고 다음 실행이 다시 처리한다.
- 질의 컴포넌트(`component.py`)는 문서번호 CSV가 있으면 기존 전처리로 시스템 임시 폴더의 표를 만들어 조회하고,
  없으면 미리 준비한 표와 요청 캐시의 Parquet을 읽는다. `prepare`만 저장 문서의 주소로 파일을 받고 캐시에 쓴다.
  탐색·캐시·일일 한도·실패 만료·주소 검사 계약은 이 README의 요청 시 파일 받기 절에 있다.
  구조 인자는 컬럼 이름을 그 표의 스키마에서 골라 인용하고 값을 파라미터로 바인딩한다.
  SQL 모드는 선택한 표 `t`의 SELECT 한 문장만 격리해 실행한다. 안전·오류·결과 계약은 위 질의 API 절을 따른다.
  파일 서버(:8011)가 `/data/files`에 허용 목록으로 올리고, :8010과 :8020에는 올리지 않는다.
- 받아 둔 원본 CSV(`api_storage/fileData_test_csv_files`)는 `import-legacy`가 URL로 문서와 맞춰 한 번 가져오고
  원본 폴더는 건드리지 않는다.

## refinery 구현 진입점

`refinery_app/{targets,fetch,process,query}.py`, `component.py`
