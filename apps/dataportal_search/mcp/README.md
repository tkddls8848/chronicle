# dataportal MCP

설치는 [서비스 안내](../README.md)를 따른다. 아래 명령은 `apps` 폴더 기준이다.

## 핵심 지침과 질문별 playbook

연결 instructions는 답의 계약·정직 규칙·공통 중단 보고·13개 도구 지도만 전달한다.
질문 모양을 먼저 고르고 `read_playbook(name)`으로 필요한 절차를 읽는다. 이름을 비우면
이름·한 줄 설명 목록, 모르는 이름이면 거절과 같은 목록을 반환한다.
`dataportal_search(request)` 기본 prompt도 이 짧은 핵심과 playbook 안내를 쓴다.

| 이름 | 질문 모양 |
| --- | --- |
| `value_lookup` | 특정 장소·시점·대상의 값·현황·목록 |
| `statistics` | 통계·추이·집계·표 메타·파일 전량 질의 |
| `rules_eligibility` | 규칙·자격·기준 금액·원문·적용 시점 |
| `procedure_contact` | 절차·담당 기관·위치·운영 시간·연락처 |
| `multi_source` | 여러 기관·문서의 항목별 근거 연결 |

내장 문서는 `skills/builtin/<이름>/SKILL.md`이며 `kind: playbook`으로 읽는다.
분야별 스킬 14개를 없앴으며 내장에는 service_ids·분야 트리거가 없다.
playbook은 요청 문장 매칭에서 제외한다.

사용자 폴더 `api_storage/dataportal/skills/`는 기존대로 기동 시 읽으며 파일을 수정하지 않는다.
사용자 스킬은 kind를 생략하면 기존 형식(triggers 필수, service_ids·requires 선택)이다.
MCP prompt 등록은 같은 이름의 사용자 것이 내장보다 우선한다. `requires`에 `dataportal_action`(별도 개발판의 실행 서버)이 든 스킬(내장·사용자)은
`NARA_DATAPORTAL_ACTION_ENABLED=1`일 때만 prompt로 등록한다(기본 꺼짐, 이 저장소만 쓰면 켜지 않는다). **read_playbook 도구는 내장 문서만** 읽으므로 사용자
prompt의 같은 이름 덮어쓰기와 무관하다. registry.match는 사용자 스킬의 기존 키워드 점수를
유지하지만 서버는 이 함수를 호출해 요청 문장에 맞는 스킬을 자동 선택하지 않는다.
스킬은 절차 자료이며 셸 명령·URL 직접 호출을 지시하지 않는다.

## 국가법령정보센터 검색

`search_laws(query, scope="title", status="current", page=1, page_size=20)`는 법제처의 시행일 법령
목록 API를 직접 조회한다. `scope=body`는 본문 검색, `status=future/history`는 시행예정/연혁이다.
법률·시행령·시행규칙 후보의 법령일련번호·법령ID·공포일·시행일·소관부처·원문 링크를 반환한다.
`next_page`가 있으면 이어 조회한다. 본문 검색도 결과는 목록이며 `body_fetched=false`다.
목록의 법령일련번호로 `read_law`에서 조문·별표 본문을 읽는다. 행정규칙·자치법규는 아래 별도 도구를 쓰며 판례와 과거 사건의 적용 법령 판정은 지원하지 않는다.

`read_law(law_serial, effective_date='', article='', annex='', annex_kind='별표', match='', text_offset=0)`는
목록의 법령일련번호(숫자만)와 시행일자(선택, YYYYMMDD)를 그대로 받아 시행일 법령 본문 API를 조회한다.
`article`·`annex`·`match`는 하나만 지정한다. 비우면 법령명·법종·소관부처·공포일·시행일과 조문·별표·서식 차례를 낸다.
`article='42'` 또는 `'2의2'`는 조문내용·항·호·목을 순서대로, `annex='1의2'`는 별표 글을 읽는다.
`annex_kind`는 차례에 나온 원문 구분(별표·서식·별도 등)을 그대로 쓴다. 번호 없는 별표는 `annex='0'`으로 고른다.
`조문` 단위가 하나도 없는 법령만 글이 있는 `전문` 단위를 본문으로 읽으며, 번호 0은 `article='0'`으로 고른다.
조문이 있는 법령의 장·절 머리말은 계속 제외한다. `match='철회'` 또는 `'전혈'`은 모든 조문·별표·서식 글에서
낱말의 모든 일치 위치를 세고, 최대 40곳의 번호·제목·시행일·앞뒤 글·`match_offset`·`text_offset`·`sha256`을 낸다.
`total_matches`·`omitted_matches`·`truncated`로 생략 범위를 알리며, 일치 행의 번호·구분과 `text_offset`으로 본문을 읽는다.
match는 대소문자를 구분하는 문자 그대로 찾기이며 정규식·와일드카드를 해석하지 않는다.
긴 글과 차례는 4,000자 창(`content`·`text_offset`·`total_chars`·`next_offset`·`sha256`)으로 이어 읽으며,
이어 받을 인자는 `continuation`에 있다. offset은 정리·가림이 끝난 글의 문자 위치이며 같은 sha256의 조각만 합친다.
차례의 `articles`·`annexes`는 현재 창과 겹치는 항목이며 `total_articles`·`total_annexes`는 전체 건수다.
본문 응답은 `body_fetched=true`와 원문 링크·실제 수신 시각·법령 시행일을 보존하고 조문·별표의 별도 시행일도 표시한다.
`body_fetched`·`metadata_fetched`는 수신 사실이며 글 가용성은 `text_status=available/partial/unavailable`로 구별한다.
`total_units`는 발견 단위 수, `text_units`는 글이 있는 단위 수이며 `unavailable_units`와 각 항목의 `text_available`로 미확보 단위를 알린다.
글 전체 미확보는 메타·차례를 보존하면서 `ok=false`, `diagnosis.cause=no_text`를 내고, 일부 미확보는 정상 본문을 유지하며 `partial_text`로 표시한다.
단위 번호를 읽지 못해도 해당 단위만 `unavailable_units`로 남긴다. 루트·기본정보·법령명이 잘못된 응답은 전체 `provider` 오류다.
match의 `search_scope=available_text`는 확보한 글만 검색했다는 뜻이다. 미확보가 있으면 `search_complete=false`이며,
전체 미확보의 `total_matches`·`omitted_matches`는 `null`이다. 이를 정상적인 전체 본문 검색 0건으로 해석하지 말고 공식 원문을 확인한다.
시행일을 생략하면 기관이 반환한 판본을 읽으며, 현행 여부나 과거 사건 적용 여부는 자동 판정하지 않는다.

본문 수신 상한은 8MiB다. 실측 1.07MB 법령을 수용하고 더 큰 법령에 여유를 두되 수신을 제한한다.
상한을 넘으면 `article`이 있는 호출만 `JO`(조 4자리+가지 2자리)로 조문 하나를 받으며,
나머지는 `too_large`로 조문 번호를 요구한다. JO 응답은 `body_scope=article`로 전체 본문과 구분한다.
가린 XML은 법령일련번호·시행일·JO별 또는 행정규칙·자치법규의 corpus·일련번호별로 같은 메모리에 300초, 최근 8건, 합계 32MiB까지 보관한다.
큰 법령의 상한 초과 표시도 같은 건수·만료 한도를 적용해 전체 수신 반복을 피한다.
주민등록법 시행령의 약 1MB 표본과 큰 본문의 재독을 고려한 상한이며, 디스크에는 쓰지 않는다.

정확히 `www.law.go.kr`의 `OC`로 저장한 인증값만 사용한다.
`python -m dataportal_search.mcp.key set --host www.law.go.kr --parameter OC`로 사람이 터미널에서 저장한다.
data.go.kr 키·예제 인증값은 대체 사용하지 않는다. 키 없음은 `agency_key`, 비정상 XML·점검 응답은
`provider`로 반환하며 정상 0건과 구분한다.
네 법제처 도구는 고정 HTTPS GET, 리다이렉트 금지, 검색 2MiB·본문 8MiB 응답 상한, 20초 HTTP 제한,
모든 corpus의 검색·본문·JO가 공유하는 분당 30회 상한을 적용한다. 입력 형식 검증 뒤에만 키를 읽고 전송하며 응답 속 OC 링크도 가린다.
직접 조회 출처와 수신 시각을 반환하며 포털 문서의 이용허락 장부에 다른 문서로 대리 기록하지 않는다.

명세 근거: [법제처 현행법령(시행일) 목록 API](https://open.law.go.kr/LSO/openApi/guideResult.do?htmlName=lsEfYdListGuide).
이 도구는 저장된 crawler 문서·Search 색인·검색 순위·실행 서비스를 바꾸지 않는다.

`search_regulations(query, corpus, jurisdiction='', scope='title', status='current', page=1, page_size=20, request_id='')`는
`corpus=administrative_rule`(행정규칙) 또는 `ordinance`(자치법규)를 필수로 받는다. 현행만 지원하며 연혁은 전송 전에 거절한다.
`scope=title/body`, page 1~1000·page_size 1~100이다. 목록에 corpus·원 일련번호·명칭·종류·기관·발령/공포일·번호·시행일·현행 구분(없으면 확인 필요),
`regulation_ref`·OC 없는 공식 화면 주소·수신 시각·`body_fetched=false`를 낸다. 공급자 오류는 0건과 구별한다.
자치법규의 `jurisdiction`은 17개 시·도 정식 이름/줄임을 행정표준 기관코드로 바꾼다(`lookup_region` 코드를 쓰지 않는다).
받은 `지자체기관명`의 접두사를 확인해 어긋난 항목은 빼고 `jurisdiction_check=mismatch`를 낸다. 지역 표는 코드마다 실조회 확인 여부를 기록하고 응답에 싣는다.
교육청(교육·학예 조례·교육규칙)은 시·도 코드로 거르면 나오지 않으므로 확인된 교육청 자체 코드를 쓴다. 코드가 미확인인 강원·전북 교육청은 org 없이
전국 목록을 받아 **받은 쪽 안에서만** 기관명으로 거른다. 시·군·구(`경기도 가평군`)는 상위 시·도 코드로 받은 뒤 받은 쪽 안에서 거른다(sborg 미지원).
`(구)` 접두사는 비교에서 빼되 원래 표기를 보존하고 통합·명칭 변경 전 기관일 수 있다고 안내한다(광주·전남은 시·도와 교육청 모두 `(구)` 이름으로 나온다).
`total`은 필터 전 공급자 건수로 보존하고 `more`·`next_page`는 남은 쪽을 나타낸다. 미지원 이름·행정규칙의 jurisdiction은 전송 전에 거절한다. 연혁 동작·실제 오류 응답 형태는 확인 필요다.

`read_regulation(regulation_ref, article='', match='', text_offset=0, request_id='')`은 목록의 `corpus:일련번호` 참조로만 원문을 받는다.
행정규칙은 ID, 자치법규는 MST로 조회하며 URL·자유 target·키 인자를 받지 않는다. 기본정보·실제 조문 번호/제목·부칙·별표 목록과 글을 읽고 담당자명은 투영하지 않는다.
행정규칙의 조문형식여부가 Y일 때만 실제 제N조 머리말을 나눈다. N인 통짜 글은 가짜 조문 번호를 만들지 않고 article 대신 match를 안내한다.
`article='제3조'`(또는 `3`)·`match`는 하나만 지정한다. 기본은 전체 글이고 4,000자 창·`next_offset`·같은 `sha256`으로 이어 읽는다.
match는 전체 글의 최대 40곳·총 일치수·offset을 내며 article·match를 비운 뒤 그 text_offset으로 읽는다. 별표 글도 전체 글 안에서 이어 읽는다.
`articles`·`annexes`·`supplements`는 현재 글 창에 겹치는 항목의 번호·제목·글 범위(`text_offset`·`text_end`)이며 `total_articles`·`total_annexes`는 선택 범위의 전체 건수다.
글 가용성과 검색 범위는 위 `read_law`와 같은 상태로 표시한다. 제목뿐인 별표는 발견 수에만 포함하며 본문 검색 일치로 세지 않는다.
자치법규의 조문 번호 파싱 실패도 그 단위만 미확보로 표시하며, 빈 본문은 메타데이터와 F2 상태를 보존한다.
기존 글의 offset/hash를 보존하기 위해 전체 글에 남는 제목 자리도 `text_available=false`로 구별한다.
네 도구는 직접 조회 출처와 수신 시각을 보존하고 포털 장부에 기록하지 않는다. request_id는 도구 간 인자 일관성을 위해 받되 저장하지 않는다.
법령이 「조례로 정한다」면 ordinance·해당 시·도로, 「…가 고시로 정한다」면 administrative_rule로 찾아 원문을 읽는다. 위임 관계·적용 여부는 서버가 판정하지 않는다.
가이드는 [행정규칙 목록](https://open.law.go.kr/LSO/openApi/guideResult.do?htmlName=admrulListGuide)·[본문](https://open.law.go.kr/LSO/openApi/guideResult.do?htmlName=admrulInfoGuide),
[자치법규 목록](https://open.law.go.kr/LSO/openApi/guideResult.do?htmlName=ordinListGuide)·[본문](https://open.law.go.kr/LSO/openApi/guideResult.do?htmlName=ordinInfoGuide)이며 테스트는 2026-11-18에 받은 가린 probe의 축약본을 쓴다.

허브 목록 표시는 `NARA_DATAPORTAL_DETAIL_ITEMS` 기본값 1로 켜며 0이면 끈다. 켰을 때만 Search에 목록 후보를 요청하고 `results`·`total`·`guidance_candidate`와 별개의 `detail_items`를 최대 5개 표시한다. 세부 목록 후보는 수집 시각 기준이며 관련 내용·현재 조건은 상세 확인이 필요하고, `detail_call.operation_id`·`params`는 기존 `call_public_api`에 전달할 수 있다. 제목 낱말 검색이라 놓칠 수 있으며 수집 중 목록은 `detail_items_status.collecting_lists`·카드의 `partial:true`로 알리고 여기에 없다고 자료가 없다고 판단하지 말고 그 문서의 목록 연산으로 직접 찾는다. 같은 분류의 다른 항목은 트리·연쇄 카드의 `sibling_call` 또는 `classification_paths`의 id로 해당 문서의 목록 연산을 불러 본다. 목록별 자동 상세 조회는 하지 않으며 키·임의 URL은 카드에 전달하지 않는다. 수집 시각·낡음·갱신 실패·허락·범위는 `detail_items_status.lists`의 해당 목록 행에서 보며 카드의 `stale:true`는 주의를 알리고 0건을 원기관 자료 부재로 해석하지 않는다. 카드의 `period`(수록 기간 `[{cycle?,start,end}]`·`period_as_of`)는 Search가 목록 항목에 결속한 보강 결과의 사실이며 칸이 없으면 미확인, 빈 목록은 자료 없음 확인이다. 질의에 연도가 정해지면 카드와 `same_title_alternatives`에 `period_fit`(`covers`·`ends_before`·`starts_after`·`unknown`)이 붙고 MCP는 모양만 좁혀 싣는다(순위·의미는 다시 판정하지 않음). `ends_before`면 그 표에 요청 시점 값이 없으니 `period.end`의 최신 시점을 밝히고 대안의 period를 확인하라고 연결 지침·`search_api_docs` 설명·statistics 절차가 안내한다. 보강 결과가 일부만 있는 목록은 `detail_items_status.lists[].enrichment`에 `{보강 id: {ok, [no_data], total}}`로 범위를 싣는다. public에서는 Search가 상한 전에 상속 재배포 허락을 거르고 MCP도 허용 문서 집합과 허락을 다시 확인한다. 검색의 문서 후보·목록 후보·안내 문서 후보는 장부에 기록하지 않으며 항목의 상세·메타를 실제 조회할 때 기존 호출 규칙으로 기록한다. `search_api_docs`의 선택 `request_id=""`를 다른 조회·보고와 같이 쓰면 질문별 장부가 분리되고 비우면 기존 세션 장부를 쓴다. 검색은 도구 간 일관을 위해 request_id를 받지만 장부에는 쓰지 않는다. 다른 문서 메타 결속은 `detail_call.service_id`와 `binding=cross_document`로 구별하고 실제 호출한 대상 문서를 장부에 기록한다. 자료 조회의 추가 입력 안내와 목록별 격리 건수도 보존한다. Search 구조 힌트가 있으면 실제 번호 코드/이름/축 이름 짝을 `response_structure` 근거로 표시하며 계층·소계·가산 관계나 미확인 DT의 통계를 추론하지 않는다. 같은 목록의 같은 제목을 접은 서로 다른 식별자 수 `same_title_count`와 대표 외 최대 3개의 `same_title_alternatives`(식별자·검증된 상세 호출·상속 허락)도 보존한다. 대안의 순서·식별자를 재해석하지 않고 대표 카드와 같은 호출 검증을 적용하며, public에서는 같은 문서·목록 결속과 각 대안의 재배포 허락을 확인한다. 목록 켜기·개수용 도구 인자는 없다.

`search_api_docs`의 fileData_csv 카드에는 Search가 낸 화면 확장자를 `extension`으로, 기관 자체 제공일 때만 `delivery: "agency"`를 짧게 싣는다. 다른 유형과 포털 제공에는 delivery를 싣지 않으며 기관 주소는 상세에서 확인하며, 서울 연결이 켜진 대상은 `delivery: "agency_api"`로 표시하고 `list_operations` → `call_public_api`로 읽는다. `delivery=agency` 문서는 포털 파일이 없어 기관 주소 안내만 나올 수 있으므로 같은 내용의 포털 제공·API 후보를 먼저 본다(제공형태만으로 포털 사본 유무를 단정하지 않음). 검색 순위·재배포 필터·기존 호출 힌트 요청 수는 바꾸지 않는다.

카드의 앞 80자 `description`은 유지하고, Search가 고른 `description_snippets`만
`[{"offset": 160, "text": "…"}]`로 보존한다(최대 2개·각 160자, 추가 HTTP 없음).
text는 Search 상세 설명의 연속된 원문이며 offset은 HTML·공백을 정리한 그 설명의 0부터 시작하는 문자 위치다.
`get_api_detail(service_id, text_offset=offset)`으로 그 위치부터 이어 읽는다. 질의 토큰과 구간 선택은 Search 소유이며 MCP가 재판정하지 않는다.

검색 카드의 `coverage_summary`는 Search가 저장 명세·선언 범위·파일 프로파일로 만든 160자 이내 범위 요약이다(MCP가 160자에서 자른다).
상세 `coverage`에는 지역/기간 차원·근거 필드·선언 범위·제공 지자체·주요 측정값·수집 당시 전체 행 수·갱신 정보가 있다.
`basis=metadata`는 메타데이터 근거이고 `basis=profile`의 관측 지역/날짜 최소·최대는 표본 범위다.
`unknown`은 미확인이며 해당 지역·기간에 실제 값이 없다는 뜻이 아니다. 판정 규칙·설정값은 [searcher README](../../../modules/searcher/README.md)가 소유한다.
구간이 있거나 설명이 잘린 후보가 항목의 대상·기관과 맞으면 제외 전에 상세를 열도록 안내한다.
같은 항목의 공식 자료 값이 다르면 법령·고시·약관·요금표 원문의 적용 시점을 읽어 적용값을 밝히고,
원문을 못 읽었으면 두 값과 미확인을 남기도록 기존 확인 지침을 고쳤다.

## 호출 경험과 검증기

### 기관 첨부 읽기

`read_agency_document(service_id, link_id='', text_offset=0, match='', request_id='')`로 읽는다.
`call_public_api`의 `summary.document_links`가 있으면 같은 `service_id`·`request_id`에 그 `link_id`를 넣어
지침서·고시 원문을 읽는다(`start_origin=response`, Search 출발 주소 불필요). 경로·쿼리 값의 문서 확장자
PDF·HWP·HWPX·DOCX·ODT·PPTX·XLSX 또는 같은 객체의 유일한 파일 이름 확장자로만 후보를 정한다.
필드 이름·기관·호스트로 판단하지 않는다. 이름·확장자·서버 발급 link_id를 최대 20개 반환하며,
조회기·요청 장부·실제 수신 응답 지문에 결속해 수신 후 300초 만료·전체 2000개로 제한한다. 캐시 재조회도
수신 시각과 결속을 보존한다. 일반 URL만 있으면 만들지 않는다.
클라이언트 URL 입력을 받지 않고 키·쿠키를 붙이지 않는다. 파일 서명으로 형식을 판정하며 JSON·HTML 등
비문서 응답은 `diagnosis.cause=provider`와 짧은 `response_head`로 알린다. 리다이렉트는 같은 호스트에만 허용하되, 응답 문서 링크의 첫 이동만 경로·쿼리가 같은 HTTPS 기본 포트의 www 붙이기/떼기를 허용한다. 두 번째 이동의 www 전환은 거절한다.
Search 상세 `file_info.delivery=agency`의 `agency_url`을 우선하고, 없으면 LINK의 `agency_source.url`에서 시작한다(`start_origin=file_info|agency_source`). 두 근거가 모두 없을 때만 `no_agency_url`이다. 같은 호스트의 발견된 링크만
`link_id`로 선택한다. 클라이언트 URL·쿠키·서비스키를 받지 않고 GET만 사용한다. download 함수 안의
첫 리터럴 경로도 읽지만 JavaScript 자체·폼 제출·로그인·교차 호스트 다운로드는 실행하지 않는다.
Search 출발 첫 GET만 경로·쿼리가 같은 HTTPS 기본 포트의 www 쌍 이동을 허용하고 기관 페이지에서 고른 link_id에는 이 예외를 적용하지 않고 이후 링크는 이동한 호스트에 묶는다(`source.original_url`·`source.url`로 출발·실제 주소 표시). 상세의 `agency_source.url`은 기관 읽기 안내와 함께 보인다.
매 이동마다 공개 IP와 기본 포트를 검사하며 세션 ID는 URL에서 제거한다. 분당 30회, 링크 깊이 4,
문서 40MiB·압축 해제 128MiB·본문 200만 자·파서 30초 상한이다. 한 번에 본문 6000자와 최대 200개
링크를 내고 `next_offset`으로 이어 읽는다. 일반 본문 메모리 캐시는 최근 8건이며 디스크에 쓰지 않는다.
PDF는 `page_start`(1부터 물리 페이지)·`page_count`(기본 5, 최대 10)로 선택한다. 원본 바이트를 별도
메모리 캐시(총 80MiB·최대 8건)에 보관해 페이지를 바꿔도 다시 다운로드하지 않는다. 추출 작업은
동시에 최대 2개이고 `status=processing`·`job_id`를 반환한다. 같은 service_id·link_id·페이지 범위로
다시 부르면 진행 상황을 읽는다. `progress`에 전체 쪽수·완료·실패·미처리·다음 쪽을 구분한다.
페이지마다 별도 파서를 30초로 제한하며 완료한 페이지는 보존한다. 실패 페이지는 자동 반복하지 않고
`retry_failed=true`일 때만 재시도한다. 페이지 범위가 모두 끝나도 `document_complete=false`이면 전체
문서를 읽은 것이 아니다. 명시한 쪽 범위가 있으면 match도 그 범위의 완료 페이지에서만 찾는다.
쪽 범위 없이 `match='낱말'`을 주면 전체 문서(최대 1000쪽)를 쪽별 작업으로 파싱하고 `matched_pages`에
일치 쪽 목록·`page_range`에 이번 주변 구간의 쪽 범위를 반환한다. 주변 구간은 C1과 같이 최대 8곳이며
같은 match·`next_offset`으로 4000자 창의 구간을 이어 읽는다. `search_complete=false`이면 전체 문서의
부재가 아니며 `processing`은 같은 인자로 진행을 확인한다. 원본·완료 쪽을 재사용한다. 진행 중 본문은 추가될 수 있어
`text_sha256`이 달라지면 text_offset을 처음부터 다시 읽는다. 빈 페이지는 글 층 부재일 수 있고 OCR은 하지 않는다.
캐시는 현재 프로세스 수명 동안만 유지되며 상한에 도달하면 완료 작업의 오래된 원본·페이지부터 비운다.
실행 중인 작업의 원본은 제거하지 않는다. 서버 재시작 후 디스크에서 복원하는 기능은 없다.
XLSX/XLS는 시트별 저장값, HWPX는 문단·표 경계, PPTX는 슬라이드 글층·표·노트를 숫자 순서와 쪽 번호로, PDF는 글 층·쪽 번호, HWP는 미리보기 일부를 읽는다. 이미지 안 글자는 읽지 않는다.
HWP 전체 본문·스캔 PDF OCR·ZIP 문서 묶음은 이 도구에서 지원하지 않는다. 수식 내부 명령·매크로는
실행하지 않고, 표의 병합·복잡한 열 정렬을 완전히 복원했다는 뜻은 아니다. 원본 URL·수신 시각·해시와
실패 원인을 반환한다. 포털 이용허락이 기관의 모든 첨부에 적용된다고 추론하지 않는다.

단일 쪽 조회도 명세가 페이지 번호로 확인한 인자를 생략하면 첫 쪽 `1`을 보낸다. 명시한 페이지 값과
offset·시작/끝 행 범위는 바꾸지 않는다. 통계 질문의 파일이 시점·분류와 맞지 않으면 목록→표 메타→값 경로를
확인하며, 표의 모든 분류축에 필요한 입력은 메타 근거로 구성한다. 선택 인자를 전역 필수로 바꾸거나 코드를 추측하지 않는다.
조회 오류·탐색 중단을 기관 장애나 자료 부재로 단정하지 않는다.

실제 전송 결과는 `config.STORAGE_DIR/experience/`(기본 `api_storage/dataportal/experience/`, 환경 `NARA_DATAPORTAL_EXPERIENCE_DIR`로 변경)에 연산별로 남는다. `operations/<service_id+operation_id의 SHA-256>.json`은 원자 교체하며 프로세스 간 잠금으로 횟수를 갱신한다. 손상된 경험 파일은 무시하고 다음 관측으로 새로 쓴다. 성공·실패 횟수, 마지막 결과 부류/시각과 마지막 성공 시각, 받은 행 수, 실제 필드 이름·성공한 인자 이름·필수 인자 누락 성공 관측(이름 목록은 최대 64개), 검증된 명세 예시만 보존한다. 사용자 인자 **값**, 응답 **값**·본문·오류 전문, URL·헤더·키 값은 저장하지 않는다. 예시 값은 검증기가 명세 example/default와 Search의 쪽·형식 역할로 구성한 호출이 성공한 경우에만 남으며 일반 사용자 호출로는 만들지 않는다.

`get_api_detail`·`list_operations`·검색 `calls`의 `experience`는 최근 30일 관측의 verified/failing, 그보다 오래된 unknown, 마지막 성공 시각·검증 예시·명세에 없는 관측 필드 수를 알린다. 최근 모든 GET 연산이 활용신청 미등록으로 실패한 문서는 `call_status=registration_required`로 표시하며 순서는 바꾸지 않는다. 실제 성공에서 비워도 됐던 필수 인자는 이후 누락만으로 사전 차단하지 않고, 요청·출력 명세가 모두 빈 연산은 추가 인자를 허용하면서 조건 적용 확인을 경고한다(키·URL·인증 인자는 계속 차단). 캐시 적중·사전 거절도 경험에 넣지 않는다.

`apps` 폴더에서 모델 없이 검증한다(서비스 venv가 없으면 `.\venv\Scripts\python.exe` 사용):

```powershell
.\dataportal_search\venv\Scripts\python.exe -m dataportal_search.mcp.probe --doc-type openapi_new openapi_old standard --sample 300 --max-requests 300 --daily-budget 500
.\dataportal_search\venv\Scripts\python.exe -m dataportal_search.mcp.probe report
```

대상 문서는 Search `/catalog`·`/services/{id}` HTTP로 찾는다. `--doc-type`은 유형을 고르고 `--limit`은 문서 수를 제한하며, API의 `--sample N`은 고정 시드로 문서 유형→기관을 번갈아 뽑는 표본이다. `--service-ids-file`은 한 줄에 정식 service_id 하나(공백으로도 구분)인 UTF-8 파일이다. API는 기본 첫 GET 연산 하나, `--all-operations`면 모든 GET 연산이다. 필수 example/default가 없으면 쪽·크기·형식만 보내는 권한 확인으로 구분하며 인자 부족 거절은 accepted, 미등록은 registration_required로 기록한다(자료 조회 검증 성공과는 별개).

`--max-requests`는 필수이고 API·파일 본문은 리다이렉트·재시도도 실제 전송 직전에 세며, 분당 `--requests-per-minute`(기본/상한 30), 일일 `--daily-budget`(기본 500, 같은 폴더의 UTC `probe-daily.json`), 연속 전송 실패 10회 차단기를 적용한다. 기존 조회기의 GET·SSRF·서비스키 호스트·응답 크기·시간 제한을 그대로 쓰며 새로운 전송 경로는 없다. 자체 일일 장부는 다른 도구·프로그램의 키 사용량을 모른다. 장부 손상은 비용 초기화 대신 전송 중단으로 처리한다. 최근 `--max-age-days`(기본 30) 이내 관측은 건너뛰므로 중단 후 같은 명령으로 남은 대상을 잇고, 표본 제한 없이 `--max-requests`만 쓰면 다음 미검증 문서로 진행한다. `report`는 요청·키 읽기 없이 마지막 결과 부류별·유형별·권한 확인 결과 수를 JSON으로 낸다. 상한 소진은 요약의 stop으로 알리고, 일일 한도·차단기·실행 오류는 종료 코드 1이다.

파일 도달률은 `fileData_csv` 문서를 성공 여부와 무관하게 먼저 뽑고, 문서당 결과 하나를 기록한다. 파일 조사에는 키 로더를 쓰지 않는다. 화면 확장자 CSV·TSV·XLSX·ZIP은 `query_file_data`와 같은 `/data/files/services/{id}/tables` → 없으면 `/prepare`(상세의 내려받기 주소를 실은 본문) HTTP 경로를 사용하고, 각 표에 `count` 질의를 보내 표 수·전체 행 수를 확인한다. 이미 준비된 표도 질의를 확인하며 새 내려받기는 하지 않는다. PDF·HWPX·DOCX·ODT·PPTX·HWP는 기존 `call_public_api` 조회기의 첫 포털 내려받기 연산을 `fields=["content"]`로 읽는다. TXT·JSON·XML은 같은 조회기에 열 선택 없이 보내며 행이 있으면 `table`로 센다(`row_count`는 받은 행 수, 로컬 표를 만들지 않으므로 `table_count=0`). XLSX는 표 준비가 `read_failed`일 때 본문 경로도 시도한다. HWP 미리보기·일부 표만 읽힘·손실 행·파일 앞부분만 받은 행 읽기는 `partial=true`이며, 긴 글의 응답 표시창이 잘린 것만으로 부분 성공으로 세지는 않는다. SHP·MP4·JPG·XLS 등 나머지 확장자는 내려받지 않는다. 기관 자체 제공 문서도 먼저 포털 사본을 시도하며 기관 사이트를 대신 가져오지 않는다.

본문 수신 도중의 httpx 전송 오류는 조회기에서 `provider`, 시간 초과는 `timeout`, 압축 해석 오류는 `parse` 실패 결과로 반환한다. 파일 조사에서 그 밖의 예기치 않은 문서별 예외도 `provider`로 기록하고 다음 문서로 간다. 이때 `cause=exception:<예외 클래스 이름>`만 보존하고 오류 문장·인자는 남기지 않는다. 예산 중단·취소는 문서 실패로 세지 않으며, 정리 중 오류가 생겨도 원래 중단을 유지한다. 기존 최근 관측은 같은 명령의 재실행에서 그대로 건너뛴다(이전 TXT 미지원 관측도 자동 재평가하지 않으며, 재측정은 `--max-age-days 0`).

```powershell
.\dataportal_search\venv\Scripts\python.exe -m dataportal_search.mcp.probe --doc-type fileData_csv --sample 200 --seed 42 --stratify --max-requests 200 --daily-budget 500 --requests-per-minute 30
.\dataportal_search\venv\Scripts\python.exe -m dataportal_search.mcp.probe report
```

파일만 고르면 기본은 `--seed`(기본 42)로 정렬한 단순 무작위 표본이다. 같은 모집단·시드는 입력 순서와 관계없이 같은 문서를 고른다. `--stratify`는 제공형태(portal/agency/unknown)×화면 확장자별 모집단 비율에 맞춰 최대 나머지 방식으로 배분한다(작은 층은 0개일 수 있음). 이를 위해 **모집단 전체의 Search 상세**를 먼저 읽으므로 로컬 HTTP 요청이 많이 든다. 포털 요청은 아니며, 전체 층 크기는 실행 요약 `population_strata`에 남는다. `--stratify`는 fileData_csv만 고를 때 쓴다. API 표본 방식은 그대로다.

표 준비 HTTP 내부의 개별 포털 전송은 검증기에서 볼 수 없다. 따라서 준비 전 명세의 고유 내려받기 주소 수만큼 예산을 보수적으로 예약하고 같은 일일 장부에 센다(실패 캐시·경합 캐시 적중도 예약량 소비). 다음 예약까지 이 수에 비례해 대기하지만, 한 준비 요청 안의 전송 간격·robots.txt·리다이렉트 수를 제어하거나 계수하지는 못한다. `requests`·파일 기록 `request_units`는 이 예약량과 본문 실제 전송 횟수의 합이며, 실측 포털 HTTP 횟수와 다르다. 상세·표 목록·로컬 count 질의·미지원 형식은 0이다. 파일이 하나씩인 미캐시 문서 200건이면 최대 200단위지만 XLSX 본문 재시도·여러 파일 문서는 더 들므로 예산에서 먼저 멈출 수 있다.

refinery의 별도 한도도 유지한다. 기본은 UTC 하루 파일 수신 20회·1GiB, 파일당 200MiB이며 본문 조회기는 문서당 20MiB다(각 소유 설정의 실제 값을 따른다). 200건 표본은 기본 수신 한도에서 도중에 멈출 가능성이 높다. `daily_requests`·`daily_bytes`를 해당 문서에 기록하고 즉시 멈추며, 같은 명령을 다음 날 실행하면 최근 성공/실패는 건너뛰고 한도에 막힌 문서는 재시도한다. 아직 시도하지 못한 문서는 실패로 채우지 않는다. 전체 표본을 재측정하려면 `--max-age-days 0`을 쓴다.

파일 경험 `files/<service_id의 SHA-256>.json`(version 1)은 같은 잠금·원자 교체를 쓴다. `service_id`, `last_at`, `last_outcome`, 기존 진단 `cause`, 제한된 파서 `document_status`, `delivery`, `extension`, `table_count`·`row_count`·`char_count`·`request_units`, `partial`·`newly_fetched`, 누적 성공/실패 횟수만 보존한다. 본문·파일 이름·주소·오류 문장·키는 저장하지 않으며 파일 경험을 상세 응답에 붙이지 않는다. 부류는 아래와 같다. ZIP 표 없음은 현재 준비 경로의 `read_failed`와 ZIP 표 없음 진단 문장으로 구별하며 원래 cause도 남긴다.

| `last_outcome` | 뜻 |
| --- | --- |
| `table` / `text` | count 질의 가능한 표 또는 TXT·JSON·XML에서 읽은 행 / 비어 있지 않은 본문(부분 성공 별도 표시) |
| `agency_api` / `needs_input` | 기관 API에서 행을 읽음 / 필수 입력값이 없어 호출하지 않음 |
| `agency_key` / `limit` / `no_data` / `spec_parse` | 기관키 없음·거절 / 기관 한도 / 빈 API 응답 / 명세 해석 실패(원인 보존) |
| `agency_download` / `empty_file` | 포털 사본 없는 기관 사이트 문서 / 포털 빈 파일 |
| `read_failed` / `zip_no_tables` | 형식 불일치·표/본문 해석 실패 / ZIP 안에 읽을 표 없음 |
| `too_large` / `unsupported` / `no_download` | 크기 초과 / 미지원 화면 확장자 / 내려받기 주소 없음 |
| `provider` / `timeout` | 기관·포털·로컬 HTTP 오류 / 시간 초과 |
| `daily_requests` / `daily_bytes` | refinery의 일일 파일 수·바이트 한도로 조사 중단 |

조사기는 조회기의 기관 API 연산을 확장자·포털 다운로드보다 먼저 기본 인자로 한 쪽 읽으며, 행이 있으면 `agency_api`, 필수 값이 없으면 `needs_input`으로 남긴다. 명세 없음은 원인을 보존하고 포털 경로로 이어가며, 명세·자료 요청 모두 조사 예산과 기관 장부를 거친다.

`report.files`는 문서별 **마지막 유효 관측**을 모아 `strata`에 제공형태×확장자×부류(`outcomes`)와 원래 `causes`·파서 상태를 낸다. `documents`는 기록된 표본 수, `blocked`는 일일 한도 중단 수, `assessed=documents-blocked`이며 `readable_ratio=(table+text+agency_api)/assessed`, `full_readable_ratio=(table+text+agency_api-부분 성공)/assessed`다. 미지원·주소 없음도 분모에 포함하고, 분모 0은 null이다. 실행 요약의 `selected_documents`·`file_checked`·`skipped_recent`·`stop`을 함께 확인해야 미시도 대상을 포함한 200건 전체 도달률로 오해하지 않는다. 여러 조사 실행의 마지막 관측이 합쳐지며 개별 실행의 독립 보고서는 아니다.

기관키는 `apps` 폴더의 대화형 터미널에서 저장한다.
예: `.\dataportal_search\venv\Scripts\python.exe -m dataportal_search.mcp.key set --host www.law.go.kr --parameter OC`.
`status --host ...`·`delete --host ...`로 저장 여부 확인·삭제가 가능하다. 호스트 별칭은 자동 공유하지 않는다.
다른 호스트에는 해당 기관키를 별도로 등록해야 하며 data.go.kr 서비스키를 자동 전송하지 않는다.
키 값은 대화·MCP 인자로 넣지 않는다. 보호 저장소 키가 없을 때 config의 기관키 허용 표에 있는
이름만 프로세스 환경변수, 루트 `.env` 순으로 읽는다(`GG_OPENAPI_KEY` → `openapi.gg.go.kr`, `KEY`).
`key status`는 이 경로도 값 없이 `설정됨(.env)`로 알린다.

기관 GET의 성공 원응답은 조회기별로 5분, 최대 4MiB·64개까지 보관한다.
같은 요청의 동시 호출은 한 번만 전송하고 필드·행 선택은 원응답에 다시 적용한다.
캐시 적중은 `summary.cache`의 수신 시각·보관 시간과 `provider_requests=0`으로 구분한다.
캐시는 실제 기관 요청을 줄이며 클라이언트의 MCP 호출 예산을 늘리지는 않는다.

수치 요약은 Search가 `role_evidence=description`으로 확인한 `measure_role`만 집계한다. `quantity`이면서
`additive=true`일 때만 합을 내고, 확인된 `quantity`·`measure`만 분포를 낸다. 그 밖은 수치 건수와 이유를
알리며 원행·단위·기존 상수 표시는 보존한다. 뜻을 확인한 열은 `call_public_api`의
`aggregates={"열이름":["sum","mean"]}`로 최대 5열의 sum·mean·median·min·max를 요청할 수 있다.
`summary.requested_statistics`는 이미 수신해 match로 거른 행 전체를 계산하며 row_offset과 무관하고 추가 수신하지 않는다.
`basis=client_specified`·`semantic_validation=unverified`이며 열 역할로 거절하지 않고 수치 파싱·선언된 결측 제외만 적용한다(단위 충돌·혼합은 거절).
`group_by=["지역","구분"]`처럼 1~2열을 주면 묶음별 요청 통계를 앞 50묶음까지 낸다. `groups_total`·`truncated`·`omitted_groups`로 생략을 알리고,
묶음 열의 누락·null·빈 문자열은 null 묶음에 보존하며 `missing_group_rows`로 센다. `complete`는 전체 건수 근거가 있으면 true/false, 없으면 null이며
`partial`·`partial_reasons`는 앞쪽 생략·일부 수신·기간 실패를 알린다. 계산에 필요한 열은 fields와 별도로 유지하고 표시 창과 관계없이 계산한다.
`match`·`fields`·`aggregates`·`group_by`는 앞뒤·연속 공백이 다른 열도 유일할 때 찾으며, 같은 별칭의 원 열이 둘 이상이면 정확한 원 이름을 요구한다.
자동 비교는 한 행짜리 묶음을 생략하고 같은 `response_axes`는 상위 한 번만 표시한다. `unfiltered_params`는 출력 열에 여러 값이 섞였을 때만 경고한다.

`fields`로 고르지 않은 날짜는 공개 `date_fields`·`date_roles`에서도 생략한다. 내부 기간·관계 검증에는 남긴다.
Search가 HHMM(`granularity=HM`)으로 밝힌 시각은 날짜 범위로 요약하지 않고 원행의 시각을 보존한다.

`dataportal_search` 서비스의 MCP다. 같은 서비스의 검색 서버(`apps/dataportal_search/server`)에 HTTP로만 닿고 그 코드를
import하지 않는다. 실행 서비스(별도 개발판)와는 아무것도 나누지 않는다. 저장소 루트·검색 서버 주소·
사용자 서비스키 파일 위치는 서비스 설정 `apps/dataportal_search/config.py`가 정한다.

터미널(Claude Code 등 MCP 클라이언트)에서 자연어로 공공데이터포털 API 문서를 찾고 실제로 조회하는
읽기 전용 MCP 서버다. `/dataportal_search 서울 따릉이 대여소 실시간`처럼 입력하면 요청에 맞는 문서를 찾고
값을 묻는 요청이면 API를 조회한 결과까지 받는다. 답에는 물은 값·기준 시각·출처 기관·답하지 못한 부분과
이용허락범위를 쓴다. 호출 주소·인자 이름·연산 ID는 사용자가 묻거나 실패 원인을 설명할 때만 쓴다.

- 도구(13개): `read_playbook(name="")`, `read_agency_document(service_id)`,
  `search_laws(query)`, `read_law(law_serial)`, `search_regulations(query, corpus)`, `read_regulation(regulation_ref)`,
  `search_api_docs(query, top_k=5, doc_type="")`, `get_api_detail(service_id)`,
  `list_operations(service_id)`, `call_public_api(service_id, operation_id, params, match, fields, sweep, max_pages=3, text_offset=None, page_start=None, page_count=5, retry_failed=False)`,
  `lookup_region(name, code_system="")`,
  `query_file_data(service_id, table, select, where, group_by, aggregates, order_by, limit, offset, sql)`, `get_license_report()`
- **로컬 표 질의**: `query_file_data`는 파일데이터(`fileData_csv`)의 로컬 CSV 또는 refinery 전처리 표를
  이 PC의 파일 서버(:8011 `/data/files`)로 전량 기준으로 거르고 집계한다. 표가 없으면 Search 상세가 밝힌 포털
  내려받기 주소를 준비 요청에 실어 CSV·TSV·xlsx와 그 ZIP 묶음을 한 번 받아 전처리한 뒤 질의한다
  (refinery는 저장 문서 폴더를 읽지 않는다. 상세에 내려받기 주소가 없으면 요청하지 않고 `no_local_table`로 답한다).
  수신 한도·실패 만료·LRU와 문서번호 CSV의 탐색·보관 규칙은
  [refinery README](../../../modules/refinery/README.md#문서번호-csv-직접-조회)에 있다. `get_api_detail`이 그 문서에
  `local_tables`(표ID·시트·행 수·컬럼 이름과 타입)를 싣고, `table`을 비우면 표가 하나일 때 그것을 쓴다.
  `sql`에는 여러 단계 집계·비율·조건별 최댓값 행·순위·기간 차이를 읽기 전용 SQL 한 문장으로 넣는다. 선택한 표 이름은 `t`,
  원래 열 이름은 큰따옴표로 인용하고 SELECT 또는 WITH … SELECT만 허용하며 구조 인자와 함께 쓰지 않는다. 결과는 최대 200행·셀 80자,
  `total_rows`는 SQL 결과 전체 행 수, `source.total_rows`는 원본 표 행 수다. 다음 구간은 SQL 안의 ORDER BY/LIMIT/OFFSET으로 고른다.
  안전 장치(외부 파일 차단·설정 잠금·자원 상한)와 오류 계약은 [refinery README](../../../modules/refinery/README.md)가 소유한다.
  결과는 최대 50행·셀 80자(공백은 그대로 두고 길이만 자른다)이고 `basis`에 「로컬 사본 기준: 원본 이름(받은 시각),
  전체 N행 중 M행 일치」(집계면 「조건에 맞는 F행을 집계해 결과 G행」)가 있다.
  `acquisition.newly_fetched`는 이번 호출에서 새로 받았는지, `source`는 원본 `fetched_at`·`bytes`·`total_rows`를
  낸다. xlsx의 여러 시트/여러 파일은 표 목록에서 `table`을 골라 다시 부른다. 수신 실패는 `diagnosis.cause`로
  주소 없음·robots 거절·크기/일일 한도·지원하지 않는 형식·읽기 실패 등을 구분하고 만료 전에는 반복 수신하지 않는다.
  직접 읽은 CSV는 `local_tables`에 파일명·`origin=local_csv`·수정 시각을 함께 주고 `basis`에도
  파일 수정 시각과 받은 시각 미확인을 구분한다. 제외한 행 수와 `unavailable_files`가 있으면 답에도 한계를 밝힌다.
  ZIP은 refinery의 항목·팽창·경로 한도 안에서 표가 된 항목만 낸다. 일부 항목의 실패 사유도 `unavailable_files`에
  보이며, 표 목록에서 ZIP 항목과 xlsx 시트를 골라 질의한다. ZIP 안전 상한과 일일 바이트 계산은 refinery README가 소유한다.
  값의 정확한 표기는 먼저 `group_by` + `count`로 분포를 본다. `limit`은 1~50이고 밖이면 고쳐 쓰고 `limit_note`로
  알린다. `offset`은 건너뛸 결과 행 수이고 결과가 잘리면(`truncated`) `next_offset`을 낸다. 0행이면 where 문자열
  열마다 표 전체에서 많이 나온 값(최대 3열·5개, 건수 포함)을 `observed_values`로 낸다. =·!=·in은 값 전체 일치,
  contains·starts_with·ends_with도 대소문자를 구분하고, 빈 칸(NULL)은 is_null·not_null로만 고른다(!=로 걸러도
  빈 칸 행은 빠진다). 틀린 질의는 `error`와 함께 `diagnosis`에 그 표의 열(이름·타입)과 op 목록을 싣는다.
  받아 오지 못해 로컬 표가 없으면 `diagnosis`(`no_local_table`)로 알린다. 내려받기 연산이 있으면 `call_public_api`가 앞 4MB까지
  CSV·JSON·XML로 읽는다는 대안을, 없으면 문서 화면에서 파일 제공 여부를 확인하라는 말만 한다. `fileData_api` 문서도 `fileData_csv`와 같은
  경로로 상세의 포털 내려받기 주소를 받아 전량 질의한다(문서 유형은 `source`로만 판정, 같은 파일을 오픈API로도 줄 뿐이다).
  파일데이터가 아닌 문서만 `not_file_csv`로 거절하고 `list_operations`·`call_public_api`를 안내한다.
  1행 이상 일치한 질의는 이용허락범위 장부에 올라간다.
  상세에 로컬 표가 없다는 안내를 붙일 때는 호출 가능한 내려받기 연산과 지원 확장자 계약을 함께 확인해
  `call_public_api` 대안을 제시한다. PDF·HWPX 등 본문 문서도 그 조회기로 읽고, 내려받기 명세도 없으면 `diagnosis.cause=no_file_download`로 알린다.
- **이용허락범위 보고**: 장부·인용·비우기는 [검색·조회 계약](#검색조회-계약)을 따른다.
  구현은 `license_ledger.py`다. 없는 문서는 `not_found`다. 화면 표기가 비고 카탈로그 표기만 있으면
  「카탈로그 표기: …」로 출처를 붙인다. 둘 다 비었을 때는 확인된 빈값(`catalog_status=absent`)만 「포털에 이용허락범위 표기 없음」으로 쓴다.
  `not_checked`·상태 없음은 미확인, 조회 실패는 읽기 실패로 구별하고 상태를 보존한다. 원문이 있으면 그대로 쓴다.
  `request_id`는 영문·숫자·`_.:-` 64자 이하이며 다르면 해시로 바꾼다.
- `call_public_api`가 「등록되지 않은 서비스키」로 실패하면 결과에 `registration`(문서 화면 링크·안내)을 싣는다. 키가 틀린
  것이 아니라 그 API를 아직 활용신청하지 않은 것이므로 모델이 사용자에게 바로 알린다. 그 밖의 실패나 0건이면
  `diagnosis`(원인 `provider`·`timeout`·`request`·`access`·`agency_key`·`suspended`·`limit`·`no_data`·`empty`·`no_match`·
  `partial_scan`·`past_last_page`·`partial_failure`, 다음 할 일, 문서 화면 링크)를 싣는다.
  명세상 선택 인자를 빼는 안내는 대조 시험이며 성공을 보장하지 않는다. 기관이 생략한 선택 인자를 필수라고 거절하면
  명세와 실제 요구의 불일치를 알린다. 대상 인자를 밝히지 않으면 불일치 가능성으로 남기며 자동 재시도하지 않는다.
  `send_without=["인자이름"]`은 다른 입력이 대신한다고 판단한 빈 필수 인자만 명시해 보내는 경로다(서비스키·기관키 제외); 성공은 기존 생략 경험에 남긴다.
  기관이 명시한 쪽당 결과 개수 상한은 포괄적인 호출 한도 문구보다 먼저 `page_size`로 진단한다.
  sweep이 아닌 호출은 진단이 고칠 수 있는 셋을 그 자리에서 한 번만 다시 부른다(`server.retry_plan`). Search가 size 역할을
  하나로 밝히고 보낸 값이 원문 상한을 넘었으면 그 상한으로 줄인다. 인자명이 생략된 `PAGE MAX COUNT`도 같은 계약이다.
  여러 상한·여러 size·등록 오류·단순 호출 한도·두 번째 쪽 이후에는 자동 변경하지 않는다. 기관 문구가 일 단위 조회 기간 상한(「오늘 기준으로 3일 전까지」)을 밝히면 YYYYMMDD 두 인자 중
  시작일을 그 안으로(「오늘」이 없으면 끝일 기준), 0건인데 보낸 지역 이름이 개편 전 이름이면 지금 이름으로 바꾼다.
  `summary.retried`에 원인(`page_size`·`period_limit`·`renamed_region`)·인자·보낸 값·고친 값·첫 호출의 진단이 있고
  `provider_requests`는 두 호출을 더한 수다. 다시 부른 결과도 실패·0건이면 그 결과의 진단을 그대로 낸다.
  시간 초과는 `timeout`(제공기관이 15초 안에 응답하지 않음)이다. 보낸 기간 값이 명세 형식(Search 의미의 `format`, 의미가
  없으면 예 값의 모양)과 다르고 결과가 실패·0건이면 `summary.format_mismatch`(인자·보낸 값·형식·예 값)를 싣고 원인을
  요청(`request`)으로 알린다(getMidFcst `tmFc` 20261016 ↔ YYYYMMDDHHMM). 표준데이터 문서에 거르는 인자(쪽·형식 인자
  말고)를 보내 0건이면 완전일치·대소문자·앞뒤 공백·날짜 YYYY-MM-DD와 「인자 없이 불러 실제 표기를 확인」하라고 알린다.
  기관 호스트가 키를 거절하는 문구(accessKey·apiKey·인증키 등)를 돌려주면 명세에 키 인자가 빠진 것이므로
  `registration`이 아니라 `diagnosis.cause=agency_key`다(KIPRIS). 문서 설명에 제공 중단 공지(「서비스 제공을 일시
  중단합니다」)가 있으면 실패·0건을 `suspended`로 알리고 활용신청을 권하지 않는다. 상세·`list_operations`·검색
  `calls`에도 `document_notes`(`suspended` 공지 원문, 제목의 `synthetic` 합성데이터, 설명의 데이터안심구역 `sample_only`)를
  싣고 조회 결과는 `summary.document_notes`로 낸다. 조회 결과의 `summary.now_kst`는 지금 한국 시각이다.
  기관 결과코드는 루트에서 둘째 단계까지와 head·header·cmmMsgHeader·resHeader·결과 코드를 담은 result 아래에서 읽는다.
  키 이름은 대소문자·밑줄을 무시하고(resultCode·RESULT_CODE·result_Code·ERR_CD·ReturnCode·returnReasonCode, 헤더 자리
  안의 code), 문구는 resultMsg·resultMessage·returnAuthMsg·errMsg(헤더 자리 안의 message)다. 자료 행 안의 같은 이름
  열은 보지 않는다. 같은 코드가 기관마다 뜻이 달라 문구가 코드보다 앞선다. NODATA·NO DATA·No more Data·「데이터…없」
  문구나 `03`·`3`·`K3`·`ERR_03`·`SC001`·`INFO-200`·`301`·`50`·`153` 코드는 자료 없음이다. 정상 0건으로 다루고
  `diagnosis.cause=no_data`, `diagnosis.provider_result`에 원래 코드·문구를 보존한다. 정상·성공·NORMAL·SUCCESS 문구
  (「비정상」 제외)나 0으로만 된 코드(영문 접두 `K0`·`SC000`·`INFO-0` 포함)·`OK`·`200`은 정상이고 나머지는 실패다.
  포털 코드표(`30` 등록되지 않은 서비스키 등)는 게이트웨이 응답에만 쓰고, 표에 없는 코드는 「제공기관이 결과 코드 …」와
  기관 문구를 그대로 오류에 남긴다. 「인증이 실패」 문구는 키 거절(`access`)이다.
  기관 키 필요(`agency_key`)·없는 연산(`invalid_operation`)·필수 인자 누락(`request`) 등 전송 전 거절에는
  `diagnosis.sent=false`와 다음 확인을 싣는다. 필수 인자 누락은 Search가 밝힌 값 출처(선행 연산·다른 문서)와 상세
  조회(한 건) 연산이라는 사실을 함께 적는다. 설명이 「공백시 전체」인 필수 인자는 비워도 빈 값으로 보낸다. `summary.provider_requests=0`으로 기관에 보내지 않았음을 알린다.
  서비스키 미설정도 `diagnosis.cause=configuration`으로 구분하고 키 저장 명령을 `next`에 싣는다. 키 값은 대화로 받지 않는다.
  프롬프트는 답 끝의 「답하지 못한 부분」에 어느 기관 문서에 무엇을 요청했고 무엇이 돌아왔는지를 적게 한다.
- 절차·자격·담당 기관을 묻는 질문은 그 안에 든 값(처리 창구·시설 위치, 운영 시간, 연락처, 기준값, 금액, 기간,
  현황)으로 바꿔 조회하게 한다(procedure_contact playbook). 절차는 읽은 안내 본문 범위에서만 쓰고, 확인하지 못한
  절차는 처리 기관·문서 화면 링크로 안내한다. 특정 문서·기관 이름을 검색어로 지시하지 않는다. 검색 실패를 자료
  자체의 부재로 단정하지 않는다.
- 긴 안내문·링크는 `fields: ["slctCritCn"]`, `text_offset: 0`처럼 한 필드를 지정해 읽는다.
  여러 행이면 먼저 `match`로 한 행을 고른다. `summary.text.next_offset`이 있으면 그 값으로 이어 부르고,
  기관을 다시 조회하므로 `summary.text.sha256`이 같은 조각만 합친다.
- `call_public_api`는 고른 행을 구조화된 `rows`로 낸다(최대 50행·셀 80자, 공백 보존). 받은 행이 없을 때만
  문자열 `preview`를 남긴다. `summary.rows`는 받은 응답에서 조건에 맞는 전체 행 수,
  `summary.returned_rows`는 실제 반환 행 수다. 응답 전체는 1MB 이내로 유지하며 크기를 넘으면 반환 행 수를 줄인다.
  `truncated`는 보여 주려고 행·셀·미리보기를 줄였다는 뜻이고(80자에서 자른 셀 수와 열은 `summary.cut_cells`·
  `cut_fields`, 목록·JSON 값은 뒤쪽 항목이 빠진다), 파일을 앞부분만 받은 것은 `summary.partial_file`이다. `summary.provider_requests`는 이번 도구 호출에서 시도한 기관
  GET 수이며 리다이렉트·이어 거르기·sweep을 포함한다. 시간초과도 보낸 요청으로 센다.
  `match`는 응답 행을 전체 응답에서 먼저 거른다(`|` 대안, `*`는 어디서나 0자 이상의 아무 글자(`*광주*남구*`),
  `>0`·`<=40`·`1..60` 수 비교, 한쪽이 날짜(`2026-10-16`·`2026-10`·`20261016`)면 덜 자세한 자릿수까지 날짜 비교).
  Search가 날짜로 확정한 열의 exact·각 `|` 대안은 구분자 유무를 정규화하고 달력 검증을 한다. 날짜만 주면 그날의 시각도 맞고, 식별자·일반 숫자의 exact는 원래 문자열 일치를 유지한다.
  0건이면 match 열에서 본 값(열마다 최대 5개)을 `summary.observed_values`와 no_match `diagnosis`에 싣고, 응답에 없는
  필드 이름이면 `unknown_fields`와 실제 이름 `response_fields`, 가장 비슷한 실제 이름(대소문자 무시, `pm10Grade1h → pm10Grade`)으로
  「필드 없음」을 알린다(sweep은 행을 받은 모든 기간에
  없을 때). 그 `fields` 열은 `rows`에서 빼고, 남는 열이 없으면 빈 행을 내지 않는다. 행을 받았는데 요청한 표시 열이 하나도 없으면
  `no_data`가 아니라 `available`과 `summary.selection_status=no_display_fields`를 내고 실제 열과 재독 방법을 알린다.
  응답에 없는 `match` 열은 출력 생략이 아니라 「그 거르기 조건은 확인되지 않음」으로 따로 알린다. 기관 응답 값의 HTML 엔티티
  (`&lt;1`·`&apos;`)는 풀어 읽고, 이름이 날짜·시각인 열의 값이 모두 epoch 밀리초(13자리)면 통계에서 빼고
  `summary.epoch_ms_fields`에 첫 값의 한국 시각을 적는다. params 값은 앞뒤 공백을 떼고 수는 글자로 바꿔 보낸다. 명세의 인자와 이름이 같은 출력 열에 보낸 값과 다른
  값이 오면(기관이 거르기 인자를 무시) `summary.unfiltered_params`로 알린다(숫자 코드·날짜·기간·쪽·형식 인자 제외).
  분당 한도로 기다렸으면 `summary.waited_seconds`에 초를 적는다. 한 쪽으로 다 못 받았으면 다음 쪽을 이어 거르며,
  `max_pages`는 시작 쪽을 포함한 상한이다(최대 10, 기본은 match가 있으면 3·없으면 1. 2 이상을 주면 match 없이도
  이어 받아 합친다). 쪽 번호·쪽 크기·행 범위 인자는 Search 상세가 요청인자에 준 쪽 역할(`semantic.role`: page·size·row_start·row_end·offset)로
  고른다. Search는 이름이 쪽 번호·크기를 밝히면 이름대로, 시작 행 같은 위치 이름만 설명을 따르므로 「페이지 번호」인 권익위 firstIndex는 쪽 번호다. 의미가 없는
  인자만 이름(pageNo·pageIndex·page·currentPage·startPage·pIndex와 numOfRows·pageUnit·perPage·recordCountPerPage 등,
  `spec.paging_of`)으로 정하고 명세에 없는 인자를 넣지 않는다. 이어 받을 때(`max_pages` 2 이상, sweep)는 첫 쪽도 쪽 번호
  (비었으면 1)를 보낸다. 쪽 번호가 없으면 오류를 내는 기관이 있다. 한 쪽만 받을 때는 보낸 그대로 둔다.
  게이트웨이 연산이 쪽 인자를 밝히지 않았을 때만 공통 인자 pageNo·numOfRows로 본다. startIndex·endIndex 같은 행 범위
  인자만 있거나 쪽 번호 인자가 없으면 이어 받지 않고 note로 알린다. 받은 쪽의 첫 행이 앞 쪽과 같으면(쪽 인자를
  무시하는 API) 그 쪽을 세지 않고 멈추고 `stopped`와 `scan_diagnosis.cause=repeated_page`에 적는다. 진단은 받은 쪽·행과
  미확인 범위를 밝히며 같은 쪽 이어 조회를 권하지 않는다. 정상 부분 스캔의 이어 조회 안내는 유지한다. 명시한 쪽 번호부터 시작하고
  match 일치 행 50개를 채우면 멈춘다. 분당 한도는 기다린다. summary의 수치 통계(건수·최소·최대·합계·중앙값)도 거른 행으로 센다.
  양이 아닌 열(sweep 기간 열, Search가 날짜·식별자·지역·좌표·등급(`category`)·방향(`direction`)·코드별 값(`coded_value`)이라고
  한 출력값, 앞자리 0이 있는 시각·코드)은 통계에 넣지 않는다. 계·상위 행과 하위 행이 섞였으나 집계 관계가 미확인이면
  원행을 보존하고 합·평균·중앙값·최소·최대와 라벨을 함께 보류한다(`unverified_groups`, 수치 열의 `note`). 부분 수신도 같은 기준이다.
  숨긴 비교 차원·단위도 요약용 행에 보존하되, 같은 원 열을 선택한 별칭은 첫 표시 이름으로 한 번만 센다.
  날짜·수치·단위 요약에 이 이름을 쓰며, 원행에 실제로 따로 있는 열은 정확한 이름으로 구별한다.
  행정 계층은 Search가 지역으로 확인한 열에서만 판단한다. 지역 접미사·코드 길이만으로 부모행을 만들지 않는다.
  원행에 집계 후보가 있어 관계를 확인하지 못하면 그 불명을 알린다. 시설·동급 지역의 비교는 유지한다.
  Search의 분류축(`classification_axis`, 설명 또는 기존 범주 이름 규칙의 근거)이 다르면 통합 비교를 보류하고, 분류·검증된 관측기간(`observation_period`)·지표·단위별
  `comparison_groups`로 나눈다(최대 50집단, 전체 집단 수와 생략 안내 포함). 숨긴 축도 요약에는 남기며,
  집단 사이 관계는 `unverified`로 둔다. 원격 통계 메타데이터를 수집하거나 계층을 추정하지 않는다.
  자료 이력(`history`)·행 식별자·업무 사건 날짜·개별 관측 시각(`observation_time`)·역할 미확인 날짜는 집단 경계로 결합하지 않는다.
  축의 고유값 개수로 의미 있는 분류·기간·지표·단위를 버리지 않는다.
  측정 열의 지수 표기는 `numeric_notation_values`에 원표기·건수를 남겨 원자료 변환에 따른 정밀도 손실 여부를
  확인하게 한다. 지수 표기를 손상으로 단정하거나 붙어 있는 정수를 임의로 쪼개지 않는다.
  모든 값이 YYYYMMDD[HH[MM[SS]]] 꼴(월·일 범위 검사)이거나
  HHMM·1900~2100년인 열, 이름이 Cd/Code/Id/Pk/Sn/Seq로 끝나는 열, 이름 끝말이 순번·식별자·층·차수·순위·좌표·위경도·격자·
  지번·등급·구분·방향인 열(rnum·nodeno·lv·floor·연번·X좌표·jibun)도 뺀다(`numeric_fields`는 단위가 밝혀진 열부터 30개,
  넘으면 `omitted_numeric_fields`). 한 행 결과도 값을 낸다. 「합계·소계·계·총계·전체」 행과 위 단위 행은 같은 기간·단위·분류의
  하위 행이 함께 있고 집계 관계가 확인될 때만 통계에서 빼고 `excluded_rows`에 적는다. Search가 밝힌 식별자와 행마다 다른 순번·행 번호는 비교 차원에서 빼며, 날짜·단위·분류와 역할이 불명인 열은 보존한다. 고정 총계 차원은 보존한다. 더해서 뜻이
  없는 양(Search `additive: false`)은 합 없이 평균·중앙값·최소·최대와 `additive: false`를 낸다.
  Search의 true·false·null·키 누락을 구분하며, 수치 의미가 있으면 이름 토큰으로 덮지 않는다. null과 키 누락은 합을 내지 않고
  불명 사유와 `additivity_source: explicit|missing`을 낸다. 같은 지표·단위의 시계열은 가산성과 별개로 극값을 보존하고,
  날짜·시각을 `min_at`·`max_at`에 붙이고 `min_rows`·`max_rows`에는 대상·지표·단위 열·날짜의 원행 위치를 남긴다(동률 앞 3행).
  날짜 역할은 `date_roles`에 별도로 남긴다. 역할 미확인 날짜도 위치로 보존하며 수정일을 관측일로 바꾸지 않는다.
  지표나 단위가 섞이면 가산 값도 통합 극값을 보류한다. 시점 값(`temporal_kind: stock`)은
  이력·업무 사건을 제외한 날짜(역할 미확인 포함)나 조회 기간이 여럿이면 기간 합을 내지 않는다. 같은 시점의 가산 대상합과
  기간 발생량의 검증된 합은 유지한다. 제도 기준값·단가(`reference`)는 Search의 비가산 판정을 따른다.
  Search가 문서 정의에 결속한 분류·지표 축과 배수 단위도 같은 보호를 받는다. 단위 충돌은 `unit_conflicts`로
  알리고 통계를 보류한다. MCP는 문서 설명으로 단위나 분류를 다시 판단하지 않는다.
  Search의 `ratio` 관계로 선택 전체 행의 분모·분자를 검증한다. 분모 0 또는 부분집합 모순은
  원값을 보존하고 비율·모집단의 분포 통계를 보류하며, `observation_validity`에 선택 행 수·의심 행 수·
  검증 불가 행 수·근거를 남긴다. 관계 열을 숨기거나 표시창·캐시 선택을 바꿔도 검증 범위는 유지한다.
  명시 결측값은 통계에서 빼고 `missing_values`에 센다. 관계 근거가 부족한 비율은 0을 지우지 않고
  `validity_unverified`를 소비해 미확인 사유·0인 행 수를 알린다. 정상 0%와 원행 값은 보존하며 전역 비율을 새로 계산하지 않는다.
  기존 이름 추측은 Search 수치 의미가 없는 열에만 쓴다. 결측 표시(-99·-999·9999…)가 다른 값보다 10배 넘게 크면
  값에서 빼고 `sentinel_values`에, 여러 시점의 극값 비교가 아닌 5행 이상 모두 같은 값인 열은 `constant_fields`에 적는다. 날짜·연월·시각 열은 더하지
  않고 처음·마지막 값과 개수(`date_fields`)를 낸다. Search의 관측 역할(`observation_period`·`observation_time`)이나
  sweep이 결속한 조회 기간(`request_period`)의 연·연월 열이 여럿이고 합이 있으면 `period_note`로 기간 합을 경고한다.
  역할 미확인·이력·사건 날짜는 범위를 보존하되 기간 경고의 근거로 쓰지 않는다. 같은 행의 단위 열(Search `unit_field`)이 한 값이면 그 값을 `summary.units`에
  싣는다. 시군구 단위
  API에서 동·지번·단지를 고를 때 잘린 미리보기 밖의 행을 놓치지 않는다. 남은 행은 `unscanned_rows`로
  알린다. `scanned_rows`·`unscanned_rows`는 받은 모든 쪽을 합쳐 계산하며, 시작 쪽 앞의 행은 `skipped_rows`로 구분한다.
  전체 건수를 알리지 않는 API가 준 쪽 크기만큼 채워 주면 `more_possible`과 「더 있을 수 있다」 note를 내고(이어 받을 때는
  쪽 크기보다 적게 온 쪽을 마지막으로 본다), 전체 건수가 있는데 요청한 쪽이 마지막 쪽을 지나 0건이면
  `past_last_page`와 `diagnosis.cause=past_last_page`로 자료 없음과 구분한다. note는 그 연산의 쪽 인자 이름으로 쓴다.
  행 후보에서 head/header/cmmMsgHeader/resHeader와 결과 코드를 담은 result를 빼고(행을 담은 result는 자료다)
  item/items/row/rows/list/data/dsList를 먼저 고른다. 고른 목록과 같은 부모에 나란한 행 목록이 더 있으면(코드 종류별
  목록) 모두 행으로 내고 행마다 온 목록 이름을 `_list`에 적는다. 나란한 한 건짜리 dict는 행으로 치지 않는다.
  Search가 경로에 밝힌 `collection` 역할을 소비하고, 원응답의 같은 열키·유일한 문자열 라벨 매핑·여러 자료행의 둘 이상
  수치 열 대응이 함께 있으면 열 설명으로 분리한다. 한 수치 열이면 Search의 측정 역할과 두 비측정 열의 서로 다른 값까지 확인한다.
  빈 라벨 열은 대응 자료도 비어 있어야 한다. `summary.response_collections`에 경로·역할·근거와 라벨 원행을 남기며
  쪽·기간을 합쳐도 출처를 보존한다. 불분명한 병렬 목록은 `unknown`으로 알리고 원행을 유지한다. fields로 열을 숨기기 전에 판정한다.
  업무행 건수와 기관의 `total_count`는 구별하며, 라벨을 뺐다는 이유로 기관 보고 총수를 바꾸지 않는다.
  기관 건수의 라벨 포함 여부는 `total_count_note`로 미확인임을 알린다.
  응답 필드 이름의 앞뒤 공백은 뗀다. 행 목록 없이 한 건만 오는 기관 봉투(`body_Pulp > result_Pulp`,
  `body > dtaCo`)도 한 행으로 읽는다. 명세가 자료 목록과 그 밖의 집계 필드 경로를 구분하면 건수 봉투는 업무행으로 세지 않는다.
  총건수 0인 빈 봉투는 단건·기간별 조회 모두 0행 성공이며 총건수를 보존한다. 실제 업무행의 0 값과 부속 목록은 보존한다.
  전체 건수(`total_count`)는 자료 행 밖의 matchCount, Search가 출력값 의미를 전체 건수
  (`total_count`)라고 판단한 필드(권익위 `resultCount` 「전체건수」처럼 이름이 제각각인 것, 「총직원수」는 아님), totalCount·
  list_total_count·totalCnt 순으로 읽고, 받은 행보다 적으면 쓰지 않는다(`total_count_ignored`). Search가 밝힌 전체건수는
  행 안에서도 통계에서 제외한다. 선택 전 같은 목록의 모든 행에서 유효한 정수로 일치하고 봉투와도 맞을 때만
  쪽 제어에 쓴다(`row_total_count`, 쪽별 `row_total_counts`). 충돌·결측·병렬 범위 미확인은 원값과 출처를 남긴다.
  명시 자료 목록 경로를 읽은 빈 쪽은 `row_collection`과 `empty_page`로 알린다. 양수 총수와 중간 빈 쪽이
  맞지 않으면 총수의 최신성·쪽 인자 수용 여부를 미확인으로 두고 자동 재시도를 멈춘다. 경로 미발견은 구조 진단을 유지한다.
  JSON으로 읽지 못한
  응답은 XML로 한 번 더 읽는다. `fields`는 남길 열이다. `sweep`(`{"param": "DEAL_YMD", "from": "202401", "to": "202609"}`)은 한
  인자를 월·연 범위(최대 36개)로 나눠 차례로 부르고 행마다 그 기간 열을 붙여 합친다. 대소문자·밑줄·공백 등을 무시해 같은 이름인 원 열이 있으면 원값을 보존하고(`fields`·`match`도 원 열 기준), 조회 기간은 `summary.periods`에 남긴다. 분당 한도에 닿으면
  최대 150초 기다리며 잇고, 못 부른 기간은 `stopped`로 알린다. Search가 연산의 단일 기간 인자(없으면 하나뿐인 기간 범위 짝)를
  밝혔으면 `param`을 생략할 수 있다. 기간 범위가 여럿이면(`period_range` 목록) 고른 인자가 든 짝만 바꾼다. 이름과 관계없이 인자의 단위·형식(Search 의미, 없으면 예 값의 모양)에 맞춰 보내고
  (`YYYY-MM` 등), 단위가 맞지 않으면(일 단위 단일 인자에 월 범위, 연월 인자에 연 범위) 부르기 전에 거절한다. 기간 범위의
  시작·끝 인자면 Search가 밝힌 짝을 기간마다 그 기간의 처음·끝(월말 날짜 포함)으로 함께 바꾸고(`summary.swept_params`),
  시작이 끝보다 늦은 범위와 짝·형식을 확정하지 못한 범위 인자는 호출 전에 거절한다. 합친 행이 50행을 넘으면 기간마다 고르게, 남는 몫은 최근 기간부터
  골라 `rows` 앞에 두고 `summary.rows_note`에 일부만 담은 기간을 적는다. `max_pages`(기본 3)는 각 기간에도 적용한다.
  여러 기간의 극값에도 조회 기간 라벨을 남긴다. 원 날짜와 조회 기간이 다르면 요약에만 충돌하지 않는 별도 기간 열을
  두며 `sweep_period_field`와 `date_roles: request_period`로 구별한다. 원행의 날짜를 덮어쓰거나 분류 집단을 새로 나누지 않는다.
  `summary.period_counts`는 성공(`success`)·0건(`empty`, 기관 NODATA 포함)·실패(`failed`) 기간 수이고,
  `summary.periods`는 기간별 diagnosis·기관 결과코드·GET 수를 낸다. `pages`는 정상 수신한 쪽수, `attempted_pages`는 실패·반복을 포함해 시도한 쪽수이며 실제 GET 수는 `provider_requests`다.
  쪽의 1MiB 초과 실패는 `scan_diagnosis.cause=too_large`와 실패 쪽·기존 크기를 보존한다. 크기를 줄일 때는 같은 자료 위치가 되도록 쪽 번호도 직접 환산해 재개하도록 안내한다(자동 변경 없음). 일부 기간 실패는 전체 `ok=true`여도
  `diagnosis.cause=partial_failure`로 알린다. 일부 기간·쪽 실패에 선택한 행이 없으면 `data_status=failed`, 있으면 `available`이며 표시 창 끝 초과와 구별한다. 전 쪽 성공의 0건은 `no_data`다. 수치 통계에는 `summary.units`가 붙는다.
- 호출 요약(`calls`)과 `list_operations`는 인자마다 예시값과 의미(지역 코드 체계·기간 단위·코드표), 연산마다
  `plan`(기간 나눠 부르기 인자, 기간 범위 짝마다 한 줄, 지역 인자의 `lookup_region` 체계와 부분 코드(시군구 5자리의
  뒤 3자리)·읍면동 이름(lookup_region이 풀지 못한다)·범위 좌표(대표점으로 채우지 않는다), 「먼저 X를 불러 응답의 Y에서
  얻는다」)을 낸다. 공급 연결의 `optional: true`는 선택 인자 없이 먼저 조회할 수 있고 값을 좁힐 때 그 응답에서 확인할 수 있다고 안내한다.
  지역 코드의 `level: emd`는 읍면동 코드이며 lookup_region이 그 수준을 공급하지 못한다고 밝힌다. `agency`는 lookup_region으로 만들지 않는다.
  인자 의미에는 발표 시각(`role: issued`)과 발표 회차, 표준데이터의 정확히 같은 값 거르기(`match: exact`),
  기관 이름·코드, 번지 4자리도 적는다.
  의미는 Search 상세의 `semantic`·`semantics`를 `publicapi/spec.py`가 좁혀 받은 것이다.
  Search가 `search_scope`로 연결한 검색어·검색 대상 조합은 `plan`으로 알리고, 검색어만 보낸 호출에는
  `summary.parameter_warnings`로 적용 미확인을 알린다. 자동으로 인자를 채우거나 응답을 불일치로 단정하지 않는다.
  필수 코드 인자의 공급 경로가 연결되지 않았으면 연결 미확인으로만 알리고, 같은 문서의 연산·목록부터 확인하게 한다. 코드 목록·연산의 부재로 단정하지 않는다.
  상세의 `endpoints[].operation_id`는 `call_public_api`에 넣을 정확한 ID다(파일도 URL 끝을 추측하지 않는다).
  상세도 요청인자의 `meaning`·예시값과 연산의 `plan`을 남긴다(기존 인자·연산 개수 상한 유지,
  인자 의미 200자·예시값 80자·plan 12줄/줄 240자). 출력값에도 `meaning` 한 구절(지역 체계·날짜 단위·수치 단위·
  식별자·범주·「같은 행의 X 열이 뜻을 정한다」)을 싣는다. 부를 수 있는 연산은 `list_operations`와 같은 판단으로
  `method`(게이트웨이 UNVERIFIED는 GET과 `method_note`)·`needs_service_key`·`needs_agency_key`·`gateway_common_params`(다른
  이름으로 쪽을 넘기는 연산에는 pageNo·numOfRows를 빼고, 조회기도 그 연산에는 받지 않는다)를
  내고 키 자리는 요청인자에서 뺀다. 부를 수 없는 연산은 `callable: false`이고 호출 순서·값 출처 안내(`plan`)를 내지 않는다. 상세는 Search의 원문 최신성
  `freshness`(`status`·`index_status`·`source_status`·`index_built_at`, 최신이 아니면 `message`)와 이용허락범위의 `raw_catalog`(화면 표기와 다를 때)·
  `catalog_status`(ok가 아닐 때)·`source_conflict`(상충할 때)도 낸다. 코드 분할 인자는 연산 목록에 `source_code_system`·`code_slice`·`paired_param`도 남긴다.
  이용허락의 `attribution_required`는 근거 표기가 있고 소유자가 미확인(`known:false`)으로 밝히지 않은 명시 boolean만 보존한다.
  근거·판단이 없거나 미확인이면 `null`이다. 미확인 문서의 보수적인 차단 기본값을 출처표시 의무로 만들지 않는다.
  문서 설명은 기본 200자, 출력 설명은 300자이며 잘린 설명에는 `description_text`(field·offset·total_chars·next_offset·remaining_chars·sha256)를 낸다.
  `get_api_detail(service_id, text_field="description", text_offset=0)`으로 4000자씩 읽는다. 출력 설명은 `text_field="response_fields.<이름>"`와
  `operation_id`를 함께 주고, 응답 `text.next_offset`으로 이어 읽는다. 같은 sha256의 조각만 합친다. 필드 목록은 기존 `field_offset`으로 넘긴다.
  검색 호출 요약의 출력 설명·목록이 잘리면 `outputs_note`가 상세 조회를 가리킨다.
  `list_operations`가 비어 있으면 `diagnosis`로 명세 없음(`no_spec`), 파일 내려받기 없음(`no_file_download`),
  외부 호스트 method 미검증(`unverified_external_method`), GET 아님(`non_get`), 이름이 변경 요청이라 읽기 전용 정책상
  제외(`write_operation`) 등을 구분한다. 명세에 연산이 하나도 없으면 `excluded`를 내지 않는다(0개로 적지 않는다).
  여러 사유면 `no_read_operations`와 `excluded`의 사유별 개수를 낸다. 설명의 결과 단위 코드에 「X 단위」와 「단일 X
  단위」가 함께 있으면(행정안전부 주민등록 `lv` 2와 6) 둘의 차이를 `plan` 한 줄로 적는다. 문서 화면과 다음 확인 방법도 포함한다.
  게이트웨이 `UNVERIFIED`를 GET으로 보는 정책은 유지하며, `method_source=gateway_policy`와
  `method_note=명세 method 미검증, 게이트웨이 정책상 GET`을 붙인다. 명시된 GET은 `method_source=spec`이다.
  `lookup_region(name, code_system)`은 입력의 시도·시군구 맥락 안에서 가장 구체적인 지역을 고른다.
  `resolution`은 요청·해결 단위(`requested_level`·`resolved_level`), 완료 여부(`complete`), 미해결 이름(`unresolved`),
  후보 수(`match_count`)·여러 후보(`ambiguous`)·잘림(`more`, 한 번에 10곳)을 낸다. 후보가 둘 이상이면 `complete`가 아니다
  (중구, 경기 광주시와 옛 광주광역시가 겹치는 「광주시」, 둘로 나뉜 옛 인천 서구). 「수원 권선구」처럼 시 약칭과 일반구를
  함께 쓴 이름과 「목포 쪽」처럼 뒤에 붙은 말(쪽·지역·일대·부근·근처)도 읽는다.
  `names.sido`·`sido_short`·`sigungu`(일반구는 그 시 `city`도)는 API 이름 인자에 쓸 단계별 이름이다.
  `code_system=name`의 `code`는 기관이 시군구 이름 인자에 받는 시도 없는 이름(마포구)이고 시도 행이면 시도 정식 이름이다.
  `code_full`은 전체 이름, `code_short`는 시도 약칭(서울·전남광주)이다. 시도 행에는 sigungu5·bjd10 `code`를 내지 않는다
  (세종은 시도와 시군구가 하나라 36110을 낸다). 좌표·기상청 격자는 대표점이며
  특정 시설·읍면동의 위치가 아니라는 `coordinate_note`를 붙인다. bjd10은 시도·시군구 대표 코드이고
  동 코드가 아니다. `bjdong5`(bjd10 뒤 5자리)는 이 표에 없으므로 `code`를 내지 않고 동 미해결을 알린다.
  `plan`은 앞·뒤 5자리와 짝 인자를 설명하되 시군구 대표 코드를 동 코드로 나눠 쓰도록 안내하지 않고, 읍면동 법정동 코드는
  법정동코드 문서를 찾아 얻으라고 적는다.
- 지역표 `regions/regions.json`은 행정안전부 주민등록 시군구 목록(2026-09, 시도 16·자치 시군구 230·일반구 39)으로
  만들었다. 2026-07-01 개편(광주광역시·전라남도 → 전남광주통합특별시 12xxx, 인천 제물포구·영종구·서해구·검단구,
  화성시 일반구 41591~41597)은 지금 코드를 `code`로 내고, 없어진 코드·이름은 그 지역 행의 `former`
  (`lawd_cd`·`full_name`·`valid_until`)로 남겨 옛 이름(광주 북구, 인천 서구, 마산·진해, 청원군, 여주군)으로도 찾는다.
  sigungu5·bjd10·sido 응답에는 `former_codes`를 함께 낸다. 개편 전 달만 옛 코드로 주는 기관(행정안전부 주민등록)과
  과거까지 새 코드로 옮긴 기관(국토교통부 실거래)이 섞여 있기 때문이다. 코드가 없는 옛 이름(마산시 등)은 이름으로만 잇는다.
  옛 청원군은 청주시 네 구에 나뉘어 청주시로 잇는다. 대표점은 근사다. 전남광주 행은 옛 행의 좌표를 그대로 쓰고
  (시도 행은 옛 광주광역시 대표점), 인천 새 구는 옛 구(제물포구·영종구는 옛 중구, 서해구·검단구는 옛 서구),
  화성 일반구는 화성시, 세종 36110은 세종 시도 대표점을 빌렸다(`verified=false`). 영종구처럼 옛 대표점이 그 구 밖에
  있는 경우가 있어 격자·반경 조회에는 맞지 않을 수 있다. 경기 광주시(41610)는 광주광역시 좌표가 들어가 있던 것을
  시청 부근 좌표로 바꿨다.
- 검색은 기본 5건·설명 80자로 짧게 내고, 상위 3건에는 `calls`(호출 주소, 요청인자 전부(필수·선택·기본값·설명
  전문), 주요 출력값 12개, 키 필요 여부, 게이트웨이 공통 인자)를 싣는다. 연산은 질의와 요약(또는 연산 ID)의 글자쌍
  겹침이 큰 것부터 2개를 고르고, 같으면 명세 순서다. 검색 결과는 로컬 표 여부를 모르므로(추가 요청 없이)
  파일 전량이 필요하면 `local_tables`가 비어 있어도 `query_file_data`를 쓴다. 모델이 상세·연산 조회 없이 답하거나
  바로 조회할 수 있게 해서 호출 수를 줄인다. 상세는 게이트웨이 공통 출력값(resultCode 등)을 빼고 낸다.
  프롬프트는 완전한 답을 우선하고 같은 정보를 두 번 받는 호출만 줄인다.
- 프롬프트: `dataportal_search(request)` (클라이언트에서는 `/mcp__dataportal_search__dataportal_search`)
- 상세는 화면의 등록일·업데이트 주기·차기 등록 예정일(`registered_at`·`update_cycle`·`next_registration_date`)과
  파일 확장자·전체 행(`file_info`, 행으로 읽지 못하는 형식이면 `note`)을 낸다. `file_info.delivery=portal|agency`와
  기관 제공의 `agency_url`은 Search가 제공형태와 주소를 좁힌 안내다. 기관 제공도 포털 사본을 먼저 시도하고
  포털이 0바이트를 주었을 때 두 조회 도구가 `agency_download`로 기관 주소를 안내한다. 기관 사이트를 대신
  자동으로 가져오지 않으며 `read_agency_document`로 명시적으로 읽는다. 일반 포털의 빈 파일은 `empty_file`로 자료 0건과 구별한다. 파일데이터가 「실시간」 주기라도 받는 것은
  등록일의 파일이라 `update_note`로 알린다. 출력값 `meaning`은 방향(더하지 않는다)·평면 좌표·더하지 않는 값·같은 행의
  단위 열도 말한다.
- 상세의 `file_profiles`가 있으면 파일 크기와 샘플 기준 컬럼 통계·상수 컬럼·최대 5행을 낸다(파일 3개·20열·상위값 3개 제한, 원래 개수 포함).
  통계는 모집단 추정이 아니다. 큰 파일데이터는 표 수신 4MB 제한에 걸리므로 구조 확인에는 저장된 프로파일을 참고한다.
  파일데이터는 `fileData_api`(포털이 같은 파일을 오픈API로도 준다, 활용신청 필요)와 `fileData_csv`(파일로만 받는다)
  두 유형이고 이 MCP에서는 똑같이 다룬다(내려받기 주소만 부르고 화면은 `fileData.do`). `fileData_api` 상세에는
  그 사실을 알리는 `file_api_note` 한 줄이 붙는다. 포털 오픈API는 부르지 않는다.
- 검색·상세는 검색 전용 서버의 HTTP 계약만 쓴다. 주소는 서비스 설정 `apps/dataportal_search/config.py`의
  `NARA_DATAPORTAL_SEARCH_URL`(기본 `http://127.0.0.1:8010/data/search`)이다. 검색 서버가 떠 있어야
  한다. 다른 서버는 필요 없다.

  ```powershell
  cd apps
  .\dataportal_search\venv\Scripts\python.exe -m dataportal_search.server     # 색인을 올리는 데 1~2분 걸린다
  ```
- 조회는 `publicapi` 조회기를 쓴다. 호출 주소는 Search 상세에서만 고르고 GET만,
  서비스키는 사용자가 저장한 키를 서버가 넣고 결과에서 가린다(아래 「서비스키」). API 응답 1MB·파일 표 4MB·15초·분당 30회 제한.
  분당 한도에 닿은 호출은 최대 60초 기다렸다가 부른다. 이름이 변경 요청인 연산(`reqStoreModify` 등)은 게이트웨이
  GET이어도 내지 않는다.
  User-Agent는 `dataportal-publicapi/1`이다.
- data.go.kr 서비스키는 포털 운영 호스트(`apis.data.go.kr`·`api.data.go.kr`·`api.odcloud.kr`)의 HTTPS 기본 포트에만 붙인다. 다른
  호스트의 키 자리 인자는 기관 키로 보고 `list_operations`에 `needs_agency_key: true`로 표시하며
  호출 전에 거절한다. 기관 호스트에서는 법제처(law.go.kr) `OC`(사용자 이메일 ID)도 키 자리다(게이트웨이의 같은
  이름 인자는 평범한 인자다). 로그에서는 키 자리 이름 전체(serviceKey·crtfcKey·apiKey·authKey 등)의 값을 가린다.
  파일데이터(`fileData_api`·`fileData_csv`)는 키 없이 파일을 받아 행으로 준다. 활용신청 같은 외부 상태 변경은 하지 않는다.
  Content-Type·파일 이름 대신 서명·구조로 JSON(`{`·`[`)·XML(`<`)·CSV와 본문 문서를 가린다. PDF는 글 층,
  HWPX·DOCX·ODT는 본문 XML(표는 행 단위), PPTX는 슬라이드 본문 XML의 글층·표와 연결된 발표자 노트를 슬라이드 숫자 순서로 읽고 `[쪽 N]`을 붙인다. 이미지 안 글자는 읽지 않는다. xlsx는 시트 이름 아래 저장된 셀 값을 탭·행 단위로, HWP 5는 읽을 수 있는 `PrvText` 미리보기 일부만 읽는다.
  xlsx는 병합 값을 복제하지 않고 줄 안쪽 빈 칸 탭은 보존하되 줄 끝 빈 칸 탭은 지운다. 수식은 저장된 결과만
  읽고 날짜·시각 서식의 숫자는 1900/1904 기준일을 반영해 ISO 날짜·시각으로 바꾼다(수식 재계산·그 밖의 화면 서식 재현 없음).
  본문은 한 행의 `content`이며 `fields=["content"], text_offset=0`부터 기존 `next_offset`·`sha256`으로 이어 읽는다.
  PDF의 표시 조각에는 `summary.document.page_range`가 붙고, `match={"content":"*낱말*"}`는 최대 8곳의 주변만 낸다(`|` 대안 가능).
  포털 PDF는 같은 `call_public_api`에 `page_start`(1부터 물리 쪽)·`page_count`(기본 5, 최대 10)를 주면
  그 범위만 파싱한다. `summary.document.progress`에 완료·실패·미처리 쪽, 전체 쪽수(미확인 시 null),
  전체 미완료 범위(`remaining_ranges`), 캐시의 전체 완료 여부를 싣고 `resume`으로 다음 범위를 안내한다.
  명시한 쪽 범위는 같은 문서의 전체 `match` 작업이 돌고 있어도 그 쪽부터 따로 파싱해(문서당 우선 작업 2개까지) 완료 쪽을 바로
  돌려주고(최대 3초 대기), 이미 읽은 쪽은 재추출하지 않는다. 두 작업은 같은 쪽을 겹쳐 읽지 않는다.
  `processing`이면 `progress.retry_after_seconds` 뒤에 같은 인자로 진행을 확인하고 `ready_ranges`·`unread_ranges`는 쪽 구간 표기다.
  쪽 범위를 생략한 `match={"content":"*낱말*"}`는
  전체 문서(최대 1000쪽)를 쪽별로 파싱해 `summary.document.matched_pages`와 주변 구간을 낸다.
  완료 쪽은 조회기 메모리에서 재사용하며 `search_complete=false`이면 전체 부재로 해석하지 않는다.
  명시한 쪽 범위가 있으면 `text_offset`·match는 파싱 후 그 범위 안에만 적용되며,
  `partial=true`인 본문을 전체로 해석하지 않는다. 캐시가 전체 완료여도 이번 본문은 선택 범위뿐일 수 있다.
  전체 파싱 실패는 자동 GET 재시도하지 않고 범위 인자를 안내한다. 원본과 완료 쪽은 호출자별 조회기에만
  보존하며, 실패 쪽은 `retry_failed=true`로 명시해야 다시 파싱한다. 원본 캐시 전체도 기존 포털 문서
  크기 한도(20MiB) 안이며 최대 8건, 범위 작업 최대 2개·작업 전체 파서 시간도 기존 10초 안이다.
  작업이 시간 한도에서 멈추면 미처리 쪽부터 이어 읽는다. 캐시 퇴출·조회기 종료 뒤에는 다시 수신해야 한다.
  저장 명세의 포털 다운로드 연산에만 결속하며 기관 문서의 주소 발견·신뢰 경로와 섞지 않는다.
  문서는 통째로 최대 20MiB, ZIP 팽창 합계/PDF 스트림·쪽 본문 팽창 32MiB·ZIP 2,048항목·경로/XML 깊이 64·글 200만 자·PDF 1,000쪽이며
  격리 파서는 10초(호출 남은 기한이 짧으면 그 기한)에 종료한다. 파일 링크·매크로·임베드는 따라가거나 실행하지 않는다.
  암호 문서는 `summary.document.status=encrypted`, 글을 뽑지 못한 문서는 형식과 함께 `no_text`로 구분한다. 설명은 형식 중립이고 PDF에만 OCR 미지원 안내가 붙는다.
  HWP 미리보기에는 `partial: true`가 붙고 본문 레코드·복잡한 CFB의 추가 DIFAT·옛 DOC는 지원하지 않는다.
  XLS는 xlrd로 시트별 저장값과 날짜를 읽으며 수식·매크로를 실행하지 않는다.
  이미지·동영상·본문 구조 없는 ZIP은 읽지 않는다. xlsx 전량 질의·집계는 `query_file_data`를 먼저 쓰고, 표로 만들지 못하면(`read_failed`) `call_public_api`로 글을 읽는다.
  문서 크기 상한 초과는 `diagnosis.cause=too_large`로 상한·실제 크기(헤더가 없으면 관측 하한)와 문서 화면 주소를 알린다.
  포털 HTML 오류 화면도 실패다. 표 파일 인코딩은 refinery처럼 파일 전체를 `utf-8-sig`·`cp949`로
  엄격하게 읽는다(euc-kr은 cp949에 들어 있다). 둘 다 실패하면 바꾼 글자가 적은 쪽으로 읽되 그 수가 글자의 0.1% 이하일
  때만 쓰고 `summary.decode_errors`로 알린다. 넘으면 깨진 글자를 값으로 내지 않고 실패한다(`file_encoding`).
  셀의 OOXML 제어 문자 표기(`_x000D_` → 줄바꿈 문자)를 풀고, U+00AD(보이지 않는 줄표)와 엑셀 문자열 표시인 맨 앞
  `'`(`'20240101`, 따옴표로 감싼 값은 그대로)를 뗀다. 텍스트 셀의 표준 문자 엔티티는 표준 라이브러리로 한 단계만 푼다
  (XML은 파서에서 한 단계). 열 이름과 앞자리 0을 보존하고 태그는 해석하지 않는다. 해석 후 URL 키를 다시 가린 같은 값을
  표시·match·단일 셀 읽기·요약에 쓰며, 캐시도 원응답에서 다시 한 단계만 해석한다.
  파일 표 수신은 `CallLimits.max_file_bytes=4*1024*1024`(4MiB, 안내 표기는 4MB)다.
  일반 API의 `max_response_bytes=1MiB`와 분리해 API 쪽·메모리 사용량을 늘리지 않는다.
  기존 문서 서명으로 판별한 PDF·XLSX 등은 `max_document_bytes=20MiB`를 유지한다.
  기관 링크 첨부의 `read_agency_document`는 이미 별도 40MiB 한도이며 refinery 전량 준비 한도도 그대로다.
  즉 1MiB였던 포털 내려받기 CSV·JSON·XML 표만 4MiB로 확대하며 새 기관 URL 경로는 열지 않는다.
  성공 원응답 캐시는 `RESPONSE_CACHE_MAX_BYTES=4MiB`를 유지한다. UTF-8 크기+512바이트 부가정보가
  예산을 넘으면 완전 수신 성공이라도 캐시하지 않으며, 부분 수신은 계속 캐시하지 않는다.
  파일이 4MB를 넘으면 CSV는 마지막 온전한 줄까지 읽고 `summary.partial_file: true`, 읽은 행 수(`scanned_rows`)와
  「앞 4MB만 읽었습니다」 note를 낸다. `total_count`는 내지 않고, 내려받기 연산이 하나뿐인 문서는 Search 상세의
  화면 전체 행(`file_info.total_rows`, 수집 당시)이 수신 행수 이상일 때만 `summary.file_total_rows`와 「전체 N행 중 앞 M행」으로 알린다.
  화면값이 수신보다 작으면 원값·관측 하한·불일치와 현재 전체 미확인을 남긴다. 그 상태로
  거른 결과가 0건이면 `diagnosis.cause=partial_file`로 없다고 답하지 말라고 알린다. 후속 동작 안내는
  진단이 소유한다. 파일데이터 두 유형 모두 기존 표 질의와
  허용된 준비를 조건부로 안내한다. 같은 문서의 화면 확장자
  (`file_info.extension`)가 CSV·TSV·TXT·JSON·XML·PDF·HWPX·DOCX·ODT·PPTX·HWP·XLSX가 아닌 한 낱말(XLS·JPG·SHP…)이면 내려받지 않고
  `diagnosis.cause=file_format`(`sent=false`)으로 거절하며, `query_file_data`의 `no_local_table`도 그 형식으로 읽지 못할
  대안을 권하지 않는다.
  연산 열람 장부는 이 전송 전 거절과 같은 적격 판정을 쓴다. 상세 설명을 성공적으로 읽으면 파일 지원 여부와 별개로
  「포털 상세 설명」 출처를 등재한다. 파일 데이터·본문 수신이나 기관 원본 열람을 뜻하지 않는다.
  XLSX도 본문을 읽을 수 있어 등재하며, 복수 파일에는 단일 화면 확장자를 일괄 적용하지 않는다. 미확인 형식·일시 장애와
  허락 미확인 상태의 기존 정책은 유지한다.
  잘린 JSON·XML 파일은 읽지 않고 실패한다(`file_format`).
- 내장 playbook과 사용자 스킬을 프롬프트로 등록한다. 클라이언트에서는
  `/mcp__dataportal_search__<이름>`이다. 이름 조회·덮어쓰기·매칭은 위 「핵심 지침과 질문별 playbook」을 따른다.
- 이 서버는 읽기 전용이다. 실행 요청(활용신청·민원 초안 등)은 이 저장소에 없다(별도 비공개 개발판의 몫).

## 검색 주소와 파일 서버

모드 구분은 없다. MCP는 항상 내 컴퓨터에서 사용자가 저장한 자기 서비스키·기관키로 조회하고(「서비스키」), 모든 문서를 낸다.
문서 검색·상세는 `NARA_DATAPORTAL_SEARCH_URL`이 가리키는 Search HTTP에서 읽는다. 비우면 로컬 검색 서버(:8010)다.

**파일 받기·전처리·표 질의(refinery)는 설정이 없고 언제나 이 PC다.** 주소는 `config.py`의 상수
(`FILES_HOST`·`FILES_PORT`, `http://127.0.0.1:8011/data/files`)이고 검색 주소를 중앙으로 돌려도 같다. 검색 서버(:8010)는 이 경로를 내지 않는다.
MCP가 첫 파일 요청(`query_file_data`, 파일 문서의 `get_api_detail`)에 그 주소를 확인해서 우리 파일 서버가 떠 있으면 쓰고, 없으면
따로 떨어진 프로세스(`python -m dataportal_search.server.files`)로 띄운다. MCP는 서버 코드를 import하지 않고 HTTP만 쓴다.
서버는 한 PC에 하나이고 여러 MCP(예: 창 두 개)가 함께 쓴다. MCP는 서버를 내리지 않는다(자기가 띄운 것도). 대신 10초마다 생존 신호
(`POST /clients/{id}`)를 보내고 정상 종료하면 떠남(`DELETE`)을 알린다. 서버는 **붙은 MCP가 없고 진행 중인 요청(prepare 등)도 없을 때**
스스로 내려간다. 신호가 35초(주기의 3.5배) 끊긴 MCP는 떠난 것으로 본다. 띄운 MCP가 먼저 끝나도 다른 MCP가 신호를 보내는 동안 서버는 산다.
동시에 둘이 띄우면 포트를 먼저 잡은 쪽을 나머지가 재사용한다. 한 번도 신호를 받지 못한 서버(터미널에서 직접 띄운 것)는 Ctrl+C까지 돈다. MCP가 띄운(`--spawned`) 서버는 35초 안에 첫 신호가 없으면 내려간다.
확인한 환경: Windows 11(다른 OS는 미확인).
그 주소를 다른 프로그램이 쓰고 있으면 표 질의가 오류로 답한다. 파일 서버가 안 뜨면 같은 명령을 직접 실행해
오류를 본다(`duckdb`·`openpyxl`이 이 파이썬에 있어야 한다). refinery 캐시·한도는 `REFINERY_*`(refinery README) 그대로다.

**공개용 서버를 열지 않는다.** MCP에는 이용허락범위(재배포) 거름이 없다. 검색 서버(:8010)는 loopback 전용이며,
Search 쪽 재배포 거름이 생기기 전에는 바깥에 열지 않는다.

## 서비스키

저장소를 받은 사람마다 **자기** data.go.kr 서비스키를 넣는다. 저장소 `.env`나 환경변수는 보지 않는다.
`apps/`에서 사람이 직접 터미널에 친다(입력은 화면에 보이지 않는다).

```powershell
.\dataportal_search\venv\Scripts\python.exe -m dataportal_search.mcp.key set      # 저장(이미 있으면 바꿀지 묻는다)
.\dataportal_search\venv\Scripts\python.exe -m dataportal_search.mcp.key status   # 저장 여부와 위치
.\dataportal_search\venv\Scripts\python.exe -m dataportal_search.mcp.key delete   # 삭제
```

- 위치는 사용자 설정 폴더다. Windows `%APPDATA%\nara\dataportal\service_key`, 그 밖은
  `$XDG_CONFIG_HOME`(없으면 `~/.config`)`/nara/dataportal/service_key`. 저장소 밖이라 커밋되지 않는다.
  POSIX에서는 파일 0600·폴더 0700이고, 임시 파일 → fsync → 교체로 쓴다.
- `set`은 stdin·stdout이 모두 대화형 터미널일 때만 받는다. 키를 대화에 붙여 넣지 않는다.
  셸을 쓸 수 있는 MCP 클라이언트의 모델은 같은 사용자 권한으로 파일을 읽을 수 있으므로, 필요하면
  클라이언트 권한 규칙으로 이 경로 읽기를 막는다.
- MCP는 조회할 때마다 파일을 다시 읽는다. 키를 저장·교체한 뒤 MCP를 다시 띄울 필요가 없다.
- 키가 없으면 `call_public_api`가 저장 명령을 알려 준다. 검색·상세·연산 목록·지역 조회와 파일데이터 내려받기는
  키 없이 된다.

## Claude Code에 등록

```powershell
claude mcp add --scope user dataportal -e PYTHONPATH=C:\chronicle\apps -e PYTHONIOENCODING=utf-8 -- C:\chronicle\apps\dataportal_search\venv\Scripts\python.exe -m dataportal_search.mcp
Copy-Item dataportal_search\mcp\claude_command.md $HOME\.claude\commands\dataportal_search.md
```

두 번째 줄이 `/dataportal_search` 명령을 만든다. 명령 본문은 `claude_command.md`가 원본이다.

## LobeHub에 연결

LobeHub가 대화 화면과 모델 호출을 맡고, 이 MCP가 검색·조회 도구를 제공한다.
dataportal 검색 서버(`python -m dataportal_search.server`, :8010)가 떠 있어야 한다. 다른 서버는
필요 없다. 아래 명령은 `apps/`에서 실행한다.

```powershell
.\dataportal_search\venv\Scripts\python.exe -m dataportal_search.mcp.lobehub
```

현재 Python과 저장소의 절대 경로로 `api_storage/dataportal/lobehub/mcp.json`과
`agent-prompt.txt`를 생성한다. API 키는 내보내지 않는다. 기본 JSON은 같은 PC의
**LobeHub Desktop 전용 stdio** 설정이며 MCP 프로세스는 Desktop이 관리한다.

1. LobeHub의 **Settings → Skills → Skill Store → Custom → Add custom skill**에서
   **Import JSON config**를 열고 `mcp.json` 내용을 붙여 넣는다.
2. **Test connection**에서 13개 도구가 보이는지 확인하고 **Install**한다.
3. 에이전트를 만든다(지침의 이름은 「공공데이터포털(data.go.kr) 도우미」). 도구 호출을 지원하는
   모델을 선택하고, 에이전트 지침에 `agent-prompt.txt` 내용을 넣는다.
4. 해당 에이전트의 **Skills**에서 `dataportal_search`을 켠다. 등록만 하고 켜지 않으면 호출되지 않는다.
5. 「마포구 법정동코드 알려줘」, 「의료기관 관련 공공데이터를 찾아 비교해줘」로 확인한다.

웹·Docker·클라우드 LobeHub는 아래 transport 절차로 HTTP 서버를 띄운 뒤,
**LobeHub 서버에서 접근할 수 있는 MCP 주소**를 지정해 등록 JSON을 만든다.

```powershell
.\dataportal_search\venv\Scripts\python.exe -m dataportal_search.mcp.lobehub --http-url https://YOUR-MCP-HOST/mcp
```

이 명령은 설정 파일만 생성하며 HTTP 서버·프록시를 기동하거나 설치하지 않는다.
인증 프록시의 토큰은 LobeHub 설정의 인증 항목에서 별도로 입력한다.
클라우드나 별도 컨테이너의 `127.0.0.1`은 이 PC가 아니다.
기존 Claude Code의 `/dataportal_search` 명령은 옮겨지지 않으므로 에이전트 지침을 사용한다.
계획 저장·행정 제출·승인·Worker 실행은 현재 MCP 도구에 포함되지 않는다.

등록 형식과 메뉴는 [LobeHub 공식 Custom MCP 문서](https://github.com/lobehub/lobehub/blob/main/docs/usage/community/custom-mcp.mdx)를 따른다.

## transport

기본은 `stdio`다. MCP 클라이언트가 이 서버를 자식 프로세스로 띄우고 표준입출력으로 말한다.
그 경로에는 네트워크가 없으므로 인증도 없다.

주소로 붙는 클라이언트는 `streamable-http`가 필요하다.

```powershell
$env:NARA_MCP_TRANSPORT = "streamable-http"   # 기본 stdio
$env:NARA_MCP_HOST = "127.0.0.1"              # 기본 127.0.0.1
$env:NARA_MCP_PORT = "8030"                   # 기본 8030
C:\chronicle\apps\dataportal_search\venv\Scripts\python.exe -m dataportal_search.mcp
```

엔드포인트는 `POST /mcp`다. 세 값 모두 서비스 설정 `apps/dataportal_search/config.py`의 `SETTINGS`가 기본을
정하고 같은 파일의 `mcp_transport_settings()`가 판독한다. 모르는 transport나 범위를 벗어난 포트는
기동 시 거부한다. 빈 값은 `stdio`로 떨어진다. 이 값들은 프로세스 환경변수(MCP 클라이언트 등록의
`env`)로만 준다. `.env`에서는 허용 표에 있는 기관키만 읽고 운영 설정은 읽지 않는다.

**MCP에는 인증이 없다.** 저장된 내 키로 조회하므로 stdio·streamable-http 모두 loopback이 아닌
`NARA_MCP_HOST`면 기동을 거부한다. 검색 서버(:8010)도 loopback에만 열리고(`NARA_DATAPORTAL_SERVER_HOST`가
비루프백이면 기동 거부), 읽기 경로(`/health`·`/search`·`/services/{id}`·`/relations`·`/catalog`)만 낸다. 파일 서버(:8011)는 주소가 loopback 고정이다.

## 검색·조회 계약

- **답의 이용허락범위는 서버가 모으고 원문 그대로 낸다.** `dataportal_search` MCP는 작업 동안
  `get_api_detail`로 성공적으로 읽은 포털 상세 설명, `get_api_detail`·`list_operations`(부를 연산이나 로컬 표가 있는 문서),
  `call_public_api`·`query_file_data`(1행 이상 받은 조회·질의)로 다룬 문서를 세션마다 장부에 모은다.
  「포털 상세 설명」·「파일 데이터·본문」·「로컬 표 질의 결과」와 기관 원본의 출처 범위를 구별하고 함께 읽었으면 모두 보존한다.
  검색 후보·상세 실패·설명도 읽지 못하고 호출 경로도 없는 문서·0건 조회는 넣지 않는다. 번호만 받은 ID는
  Search가 붙인 정식 `{유형}:{번호}`로 한 번 바꿔 쓰고, 유형이 틀린 ID는 그 번호의 실제 유형을 알린다(`wrong_doc_type`).
  모델은 답을 쓰기 직전에 `get_license_report`를 불러 받은 markdown을 답 끝에
  붙인다. 문장은 Search 상세의 `license.raw`(크롤러 문서의 `info["이용허락범위"]`)와, 다르면
  `license.raw_catalog`를 그대로 인용하고 해석하지 않는다. 부르면 장부를 비우고, 30분 동안 다시 다루지 않은 문서는
  따로 뺀다. 장부는 요청마다 독립이다. 클라이언트가 한 요청의 상세·연산·조회·표 질의와 보고에 같은 `request_id`를 넣으면
  그 요청만 따로 모으고 보고도 그 요청만 비운다(세션 구분은 그대로 앞에 둔다). 주지 않으면 세션(stdio는 프로세스) 장부다.
  서버는 답변을 보지 못하므로 이 경계는 모델이 지시(서버 `instructions`·기본 프롬프트·도구 설명)를 지킬 때만
  성립한다.


- 문서 검색·상세는 검색 서버의 HTTP(`NARA_DATAPORTAL_SEARCH_URL`, 기본 :8010)만 읽는다.
  크롤 원문을 직접 열지 않는다. 앱(:8020)에는 붙지 않는다.
  검색의 선택 필드 `guidance_candidate`는 결과 순위 밖의 「일반 안내 문서 후보, 관련 여부는 본문 확인 필요」로
  전달한다. `results`·`total`은 그대로이고, 후보의 호출 요약을 위해 상세를 자동 조회하지 않는다.

- **`dataportal_search` MCP는 내 컴퓨터에서 혼자 쓴다.** 모든 문서를 내고 사용자가 자기 설정 폴더에 저장한
  서비스키로 조회한다(`python -m dataportal_search.mcp.key set`, 대화형 터미널 전용, 소유자 전용 파일).
  서비스키는 저장소 `.env`와 환경변수에서 읽지 않는다. 기관키는 위 허용 표의 별도 규칙을 따른다.
  저장소를 받은 사람마다 자기 키를 넣는다. 분당 호출 한도는 프로세스 하나에 30회다.
  - MCP는 `streamable-http`여도 loopback 주소에만 연다. 검색 서버(:8010)도 loopback에만 열고 읽기 경로
    허용 목록(`/data/search` 아래 `/health`·`/search`·`/services/*`·`/relations`·`/catalog`)만 낸다. 파일 서버(:8011)는
    `/data/files` 아래 `/health`·`/services/{service_id}/tables`·`/services/{service_id}/tables/{table}/query`·`/services/{service_id}/prepare`만 낸다.
  - 이 MCP에는 이용허락범위(재배포) 거름이 없다. 공개용 서버를 열려면 Search 쪽 응답 거름이 먼저 있어야 한다.

- 범용 조회기 `publicapi/`는 Search 상세의 `endpoints[].url`에서만 호출 주소를 고른다.
  행 거르기(`match`·`fields`, 같은 값·빈 칸·`*` 아무 글자 일치·수·날짜 비교)는 자르기 전 전체 응답에서 하고, 이어 받기는 `max_pages`(시작 쪽 포함
  최대 10, 기본은 match가 있으면 3·없으면 1)까지이며 기본 쪽수일 때만 일치 행 50개를 채우면 멈춘다(준 쪽수는 통계를 위해 다 받는다). 쪽 인자는 Search가 정한 쪽 역할로 고르고(의미가 없는
  인자만 이름으로, 게이트웨이 연산이 밝히지 않았을 때만 pageNo·numOfRows), 이어 받을 때는 첫 쪽도 쪽 번호를 보내며, 같은 쪽이 다시 오면 멈춘다. 기간 나눠 부르기(`sweep`, 최대 36개)는 분당
  한도를 실패 대신 기다림으로 처리하고(최대 150초, 기다린 초를 알린다) 기간별 성공·0건·실패와 diagnosis를 낸다. 기간 인자는
  이름과 관계없이 그 단위·형식으로 보내고, 범위 짝의 한쪽이면 짝을 기간마다 함께 바꾼다(짝을 모르면 거절한다).
  정확값 `match`도 비교할 때 셀과 조건의 앞뒤 공백을 제거한다. 표시하는 원행 값은 보존한다.
  둘 다 같은 GET·한도 안에서 동작하고,
  응답 `summary.provider_requests`가 그 호출에서 기관에 보낸 GET 수다. 고른 행은 구조화된 `rows`(최대 50행·셀 80자)로 내고
  행·요약·그룹·진단을 합친 UTF-8 JSON 표시 예산은 24KiB이며 원자료 수신 상한과 별개다.
  50행 또는 표시 예산을 넘으면 실제 반환 행에 맞춘 `row_offset` 창으로 같은 응답의 뒤쪽을 받는다
  (`selected_rows`·`next_row_offset`·`result_sha256`, 캐시에서 다시 고른다). 해시가 달라지면 처음부터 읽는다.
  이 한도를 넘는 선택에 `summary.export`로 축약 없는 UTF-8 BOM CSV의 절대 경로·행수·열·선택 해시·생성 시각을 준다.
  사용자가 전체 목록을 요청했고 `summary.export`가 있으면 파일 경로·행 수·유효시간·partial 여부를 답에 적고 표시 창을 모두 넘겨 읽지 않는다. 이미 받은 행만 쓰며 추가 GET은 없다.
  `partial_source=true`이면 **전체 원천이 아닌 받은 범위 전체**이고 `unscanned_rows`가 미수신 행 수다(미확인은 null).
  `source_scope`는 이번 호출의 누적 수신 행 수·건너뛴 행 수·미수신 행 수·쪽수·기간을 표시한다(미확인은 null). 여러 쪽을 한 호출로 받으면 한 CSV이며 표시 창 이동은 재사용한다. 별도 호출은 병합하지 않으며 각 파일의 범위를 확인한다.
  같은 PC의 로컬 파일 전달용이다. 원격·다른 컨테이너에서의 사용자 파일 수령은 보장하지 않는다.
  저장 위치는 `config.LOCAL_DATA_DIR/exports/`(기본 `api_storage/dataportal/data/exports/`)이며 수집 원문 폴더를 쓰지 않는다.
  조회기 세대·세션/요청·조건/수신 지문별로 분리하고 같은 결속은 결과 SHA-256 파일을 재사용한다. 인접 `.json` manifest에
  가린 수신 텍스트 UTF-8 지문·수신 시각·실제 전송 조건 지문·선택 조건 지문·선택/CSV 바이트 지문·수신 범위·열 순서를 기록한다.
  선택 해시는 포털 원본 바이트 해시가 아니다. 표의 스칼라는 문자열로, null은 빈칸으로 쓰며 중첩 값·불규칙 열은 명시 실패한다.
  헤더/셀의 수식 시작 문자 `= + - @`(앞 공백·제어문자 포함)와 시작 탭/개행은 작은따옴표를 접두하며 manifest의 행/열 좌표에 기록한다.
  URL·인증값 가림은 응답과 같고 CSV 인용으로 쉼표·따옴표·줄바꿈을 보존한다. 임의 출력 경로·기존 파일 덮어쓰기·링크 경로는 받지 않는다.
  유효기간은 `config.RESULT_EXPORT_TTL_SECONDS`(기본 3600초, 수신시각 기준)이며 도구 설명·지침·export의 `ttl_seconds`는 설정에서 읽는다. `expires_at`은 실제 만료 시각이다. 보관 상한은 64개 산출물, CSV+manifest 합계 32MiB다. 생성/재사용 때 만료·오래된 파일을 청소하고 조회기 종료/키 교체·정상 종료 때 삭제한다.
  디렉터리는 소유자 전용으로 만들며 권한·용량·지문 검증 실패는 `export_error`로 알린다. 파일 생성을 위해 다시 수신하지 않는다.
  직접 파일 읽기에 매번 인증하지 않으므로 같은 OS 사용자 사이 요청별 기밀성·강제 접근 만료·복사본 회수는 보장하지 않는다.
  유휴 상태·비정상 종료 뒤에는 다음 생성/재사용의 청소까지 파일이 남을 수 있다.
  행을 줄여도 요약 또는 한 행을 담을 수 없으면 `display_budget` 실패로 알린다. 넘는 요약 항목은 `display_omitted`와
  해시로 생략 사실을 남기며 빈 목록 성공으로 처리하지 않는다. `fields`·`match`로 줄이거나 한 본문을 `text_offset`으로 이어 읽는다.
  창이 고른 행의 끝을 지나면 행은 비지만 `data_status`는 `available`로 두고 `window_past_end`를 낸다(자료 없음과 구별).
  상세 본문에 부속 목록이 있어도 본문을 한 행으로 보존한다. 긴 필드는 한 행·한 필드를 골라 `text_offset`으로
  4000자씩 이어 읽는다(`summary.text`의 offset·total_chars·next_offset·remaining_chars·sha256, 같은 hash일 때만 합친다).
  문서 본문 match는 text_offset을 생략해도 이 창을 쓰며 일반 셀 80자로 자르지 않는다. 선택 구간이 창을 넘으면
  같은 match·fields에 `summary.text.next_offset`을 주어 구간 단위로 이어 읽는다. 본문 SHA와 선택 구간 SHA는 각각 document/text에 둔다.
  JSON 정수 리터럴의 절댓값이 2^53−1을 넘으면 원래 자릿수 문자열로 표시하고 수량 통계에서 제외하며, 안전 범위 정수·실수의 표기는 유지한다.
  편집기 HTML(태그·주석·한글 편집기 data-hwpjson) 값은 읽을 글로 바꿔 내고(줄·표 칸·링크 주소 보존, `markup_fields`·`source_format: html`)
  길이·hash도 그 글 기준이다. `truncated`는 이 조각 뒤에 읽지 않은 글이나 행이 있다는 뜻이다.
  JSON·XML 응답의 한 문자열 안에 다시 들어 있는 XML 본문은 부모 구조를 보존하며 글로 펼친다.
  같은 부모의 잎 값은 HTML을 읽을 글로 바꾼 뒤 완전히 같을 때만 한 번 내고 빈 값은 건너뛴다.
  다른 부모의 같은 문장과 HTML 문단·표의 반복 값은 유지한다. 식별자·순번·서식 값은 이름으로 지우지 않는다.
  `match`·긴 글의 `text_offset`·`sha256`과 캐시 재해석은 이 글을 똑같이 사용한다.
  FAQ `resultList`와 상태 코드가 있는 `result` 아래 자료 목록도 읽는다. 행 안의 `item` 이름값 배열은 이름·값 열이 하나씩이고 이름이 유일할 때만 펼치며, 모호하면 원형과 `row_structure` 진단을 보존한다. 상세의 서식·법령 목록은 본문에 보존한다. `data_status`는
  `available`·`no_data`·`failed`로 HTTP 성공과 본문 확보를 구분한다.
  짧은 본문이 첨부 참조만 안내하면 `summary.content_notes`의 `attachment_reference_only`로 기준 미확보를 알린다.
  검색구분·검색어를 준 목록의 0건은 그 검색 범위로 한정하고 내용 검색·주제어 변경을 안내한다.
  MCP 초기 연결 지시는 확인 항목별 본문·후속 검색·중단 이유 기록을 요구한다. 절차·자격·담당 기관 질문은 그 안에 든 값
  (위치·운영 시간·연락처·기준값·금액·기간·현황)으로 바꿔 조회하게 하고, 읽은 본문으로 확인하지 못한 절차는 공식 창구로
  안내하게 한다. 지시문에 특정 문서·기관 이름이나 평가 문항에서 뽑은 질문 분류를 넣지 않는다. 일반 클라이언트의 답변을
  서버가 차단하는 것은 아니다. 클라이언트 평가기의 완독·예산·종료 검사 계약은 `apps/tools/README.md`에 있다.
  행이 없을 때만 미리보기를 남긴다. 날짜·식별자·지역·`category`·`direction`·`coded_value` 열과 날짜·시각·연도 꼴·코드/ID·
  순번·층·차수·좌표·지번 이름 열은 수치 통계에서 뺀다. 소계·합계·전국·위 단위 행은 같은 기간·단위·분류의 하위 행과 집계 관계가 확인될 때만 세지 않고(모든 행이 같은 총계 차원이면 보존한다. 글 목록은 빼지 않는다)
  (`excluded_rows`), 결측 표시(-999·9999)는 값에서 빼며(`sentinel_values`), 더해서 뜻이 없는 양(`additive: false`·농도·율·
  평균 이름)은 합 대신 평균을 낸다. 날짜 열은 처음·마지막 값(`date_fields`), 관측 역할이나 조회 기간 결속이 확인된 여러 기간의 합은 `period_note`로 알린다.
  수치 열마다 가장 큰·작은 값의 행 이름(`max_at`·`min_at`, 한 열로 행이 갈리지 않으면 동+단지처럼 두 글자 열)을 싣고(한 행 결과는 통계 없이 단위만), 검출한계 표기('<1', `detection_limit_values`)와 값 자리의
  상태 문구(`status_values`)는 열을 버리지 않고 따로 세며, 행마다 다른 명시 단위는 `mixed_units`로 알리고 `numeric_fields`의 `by_unit`으로 나눈다. 대응 열이 모호하거나 단위가 빠지면 통합 합·평균·중앙값·극값을 내지 않고 이유를 적는다. `fields`로 단위를 숨겨도 이 보호를 유지한다. 이어 받는 사이
  전체 건수가 바뀌면 쪽 경계의 겹친 행을 빼고 `list_changed`로 알린다. 중첩 값은 「상위.하위」 열로, 「이름 : 값」 목록 셀은
  객체로 펼쳐 80자에서 잘리지 않게 한다.
  전체 건수는 Search가 `total_count`라고 판단한 필드(행 안은 선택 전 일치·유효성·범위 검증 후)와
  자료 행 밖의 흔한 이름(matchCount·totalCount·list_total_count·totalCnt)에서 읽는다. MCP는 설명을 다시 해석하지 않는다.
  기관 결과코드는 코드와 문구로 판정하고 문구가 앞선다(NODATA 철자는 원문 코드를 둔 0건, 다른 비정상 코드는 실패,
  포털 코드표는 게이트웨이 응답에만 쓴다).
  Search가 연산의 단일 기간 인자를 밝혔으면 `sweep.param`을 생략할 수 있고, 범위의 단위가 맞지 않으면
  부르기 전에 거절한다. 호출 요약·연산 목록·상세는 인자마다 예시값과 의미, 연산마다 `plan`(기간 나눠 부르기·
  지역 인자 체계·선행 연산·값 목록도 공급 연산도 없는 필수 코드 인자)을 낸다. Search가 `needs_verification: true`로 표시한 다른 문서 출처는 같은 식별자 체계인지 확인할 후보로만 안내하며, 확정 연결의 선행 조회 문구는 유지한다. `lookup_region(name, code_system)`은 그 체계의 값을 `code`로 준다. 일반구가 있는 시(전주·창원)는 구 코드를 `districts`로 함께 주고 구 단위 API(실거래)에는 구 코드를 쓰라고 알린다. 기상청 격자에는 육지 격자의 파고가 0이라는 `grid_note`를 붙인다.
  2026-07-01 개편으로 바뀐 지역은 옛 코드·이름을 `former`로, 특례시는 기관 표기(`names.special_city`, 수원특례시)를
  함께 내고(0건 응답에 보낸 지역 이름이 옛 이름·특례시 행정 이름·시도 정식 이름이면 다른 표기를, 일반구가 있는 시
  코드면 구 코드를 권한다. 로컬 match만 0건이면 지역 표기를 의심하지 않고, 다른 거르기 인자를 함께 보냈으면 그것을 먼저 짚는다. 삭제 대조는 명세의 선택 인자에만 권하고 필수·명세 미확인 인자는 값 형식·허용 범위를 확인하게 한다.
  옛 지역이 여럿으로 나뉘었으면 후신을 모두 알리고 자동으로 다시 부르지 않는다), 후보가 여럿이면 `complete`가 아니라
  `ambiguous`다. 지역 조회의 해결 단위·대표점·단계별 이름, 지역표의 출처와 근사 대표점, `bjdong5` 부분 코드와
  짝 인자는 `apps/dataportal_search/mcp/README.md`에 있다.
  시군구 대표 코드를 읍면동 코드로 읽지 않는다.
  GET만 허용하고, OLD 문서처럼 방식이 unverified인 연산은 data.go.kr 게이트웨이에서만 GET으로 보며 그 정책
  출처를 표시한다. 이름이 변경 요청인 연산은 내지 않는다. 사설·루프백 IP 거부, 응답 1MB·15초·분당 30회 제한(넘으면 최대 60초
  기다린다). 실패·0건·빈 연산 목록·서비스키 설정 누락·전송 전 거절(기관 키·없는 연산·필수 인자, `sent=false`)에는
  원인(`diagnosis`)과 다음 확인 방법을 붙여 모델이 기관·문서·요청과 함께 답하지 못한 이유를 알리게 한다.
  요청 실패도 같은 연산의 저장 명세를 확인해 선택 인자와 기관의 필수 요구가 다르면 불일치를 알린다.
  인자를 지목하지 않은 필수 오류는 불일치 가능성으로 한정하며, 이 확인에 기관 GET을 추가하지 않는다. 원인은
  실제로 보낸 요청과 문서 상태로 가른다. 쪽 크기 축소는 기관이 원문에서 밝힌 상한을 근거로 권하고,
  명세 형식과 다른 기간 값은 요청 탓(`format_mismatch`), 기관 호스트의 키 거절은 기관 키(`agency_key`), 게이트웨이가 키를 못 찾은 것은 `key_missing`, 기관 문구가 밝힌
  조회 기간 상한은 `period_limit`, 게이트웨이가 없거나 폐기됐다고 한 API는 `retired`, 설명의 제공 중단
  공지는 `suspended`(활용신청을 권하지 않는다)로 알린다. 진단이 그 자리에서 고칠 수 있는 셋(Search의 유일한 size 역할로 명시 상한을 넘게 보낸 첫 쪽 실패,
  기관이 밝힌 일 단위 조회 기간 상한, 개편 전 지역 이름의 0건)은 그 인자만 고쳐 한 번 다시 부르고 `summary.retried`로
  알린다(sweep은 다시 부르지 않는다). 시간초과도 같은 조건으로 한 번만 다시 읽고 최초 오류·요청 수를 보존한다.
  기관이 결과코드 22와 일일 한도를 명시하면 같은 키의 조회기에서 해당 문서를 다음 한국 자정까지 추가 GET 없이 거절하고
  `blocked_by=provider_daily_limit`·`retry_at_kst`를 낸다. 이는 다음 확인시각이며 기관 한도 초기화 보장은 아니다.
  체계 근거가 없는 `CTPV_CD`는 2자리 시도코드로 가정하지 않고 기관 코드로 알린다.
  없는 필드는 응답에서 가장 비슷한 실제 이름을 함께 짚는다. 합성데이터·데이터안심구역 샘플 문서는 `document_notes`로 표시하고,
  조회 결과에 지금 한국 시각(`summary.now_kst`)을 싣는다. 상세
  `endpoints[].operation_id`는 조회기에 넣을 정확한 ID다. 기본 지시는 답에 물은 값·기준 시각·출처 기관·답하지 못한 부분·
  이용허락범위를 쓰고, 호출 주소·인자 이름·연산 ID는 사용자가 묻거나 실패 원인을 설명할 때만 쓰게 한다.

- 파일데이터 두 유형(`fileData_api`·`fileData_csv`)은 같게 다룬다. 부르는 연산은 내려받기 주소뿐이고 화면은
  `fileData.do`다. `fileData_api` 상세에는 포털이 같은 파일을 오픈API(활용신청 필요)로도 준다는 `file_api_note`
  한 줄이 붙지만 그 오픈API는 부르지 않는다. 유형 판별은 `mcp/doc_types.py` 한 곳이다. 내려받은 파일은 서명·구조로 표와 본문 문서를 구분한다(지원 형식·한도는 위 조회기 항목).
  xlsx·큰 CSV의 전량 질의는 `query_file_data`를 먼저 쓰며 xlsx의 `read_failed`는 `call_public_api` 본문으로 읽고 이미지·동영상은 거절한다. 표 인코딩은 refinery처럼 utf-8-sig·cp949로 엄격하게 읽고, 둘 다 실패하면
  깨진 글자가 0.1% 이하일 때만 읽어 `decode_errors`로 알리며 넘으면 거절한다(`file_encoding`). 4MB에서 잘린 파일은
  `summary.partial_file`과 읽은 행 수만 내고 전체 건수(`total_count`)를 내지 않으며(내려받기 연산이 하나면 화면의 전체 행을
  `file_total_rows`로), 거른 0건을 없다고 답하게 하지 않는다. 화면 원값은 `file_screen_total_rows`에 따로 남긴다.
  화면 총수보다 더 많은 행을 받았으면 `file_total_rows`로 쓰지 않고 `file_total_mismatch`에 관측 하한과 불일치를 남긴다.
  summary와 diagnosis는 같은 `file_count_note`를 쓰고 현재 전체 행 수는 미확인으로 알린다.
  화면 확장자가 행으로 읽지 못하는 형식이면 내려받지 않는다.

- `fileData_csv` 문서는 `query_file_data`가 이 PC의 파일 서버(:8011 `/data/files`)로 파일 전량을
  기준으로 거르고 집계한다(최대 50행, 셀 80자, 결과 `basis`에 원본 이름·받은 시각·전체·일치 행 수. 집계면 조건에
  맞는 행 수와 결과 행 수를 따로 적는다. 셀은 공백을 줄이지 않고 길이만 자른다. `offset`으로 다음 행을 받고, 0행이면
  where 문자열 열의 실제 값을 `observed_values`로 보인다).
  `get_api_detail`은 그 문서에 `local_tables`를 싣는다. 로컬 표가 없을 때 `call_public_api`(앞 4MB) 대안은 내려받기
  연산이 있고 확장자 지원 계약에 어긋나지 않을 때만 안내한다. `query_file_data`는 표가 없으면
  refinery의 `/services/{service_id}/prepare`로 수신·전처리하고, 실패 사유를 진단으로 낸다. 준비 요청 본문에는 Search 상세가
  밝힌 `endpoints[].url`·`summary`와 `file_info.delivery`·`agency_url`만 싣고(`file_projection.prepare_body`), 모델이 고른 주소는
  싣지 않는다. refinery가 그 주소를 포털 파일 내려받기 주소 규칙(https·`www.data.go.kr`·443·`fileDownload.do`·`atchFileId`·`fileDetailSn`,
  리다이렉트마다 같은 규칙)으로 검사하고 어긋나면 400으로 거절한다(진단 `no_local_table`). 파일데이터가 아닌 문서만 `not_file_csv`로 거절한다.
  파일 서버 주소는 설정이 아니라 `config.files_url()`의 고정 상수다.

- 서비스키는 공공데이터포털 운영 호스트(`apis.data.go.kr`·`api.data.go.kr`·`api.odcloud.kr`)의 HTTPS·기본 포트(443)·사용자정보 없는 주소에만 붙인다.
  키가 있는 요청의 이동도 같은 호스트·HTTPS·443·사용자정보 없음으로 제한한다.
  `api.odcloud.kr`은 명세에 키 자리가 있을 때만 공통 키를 넣는다. 게이트웨이의 미확인 방식 GET 간주,
  `pageNo`/`numOfRows`·형식 인자 폴백, 오류 해석·코드 23 재시도·sweep 중단 정책은 기존 두 호스트에만 적용한다.
  게이트웨이에서만 키 행이 없으면 `serviceKey`를 기본 주입하고, 키 자리 이름이 영문 식별자가 아니면(표준데이터 화면의 「서비스키」) `serviceKey`로 보낸다. 다른
  호스트의 키 자리(법제처 `OC` 포함)는 그 기관이 발급한 키로 보고 `list_operations`에 `needs_agency_key`로
  표시한다. 정확한 호스트·인자에 결속한 보호 저장소 키, config 허용 표의 환경변수·루트 `.env` 순으로 기관키를 읽는다.
  미등록 기관키는 호출 전에 거절하며 data.go.kr 키로 대체하지 않는다.
  일반 기관키는 기본 HTTPS 포트에만 보내고 다른 호스트 리다이렉트를 거절한다. 아래 서울 전용 예외는 이 일반 경로를 느슨하게 하지 않는다. 법제처의 옛 HTTP 명세는 같은 호스트의
  HTTPS로 바꿔 호출한다. 로그에서는 키 자리 이름 전체(serviceKey·crtfcKey·apiKey·OC 등)의 값을 가린다.
  기관 응답의 절대·상대·프로토콜 상대·인코딩 URL과 중첩 문자열도 같은 이름 판정으로 키 쿼리값을 가린다.
  응답 링크의 인증값 가림은 전송 키 선택과 분리한다. 수신 호스트·상대 목적지 문맥과 무관하게 기존 서비스키·기관키 이름을 가리며,
  링크를 요청하거나 절대화하지 않는다. 문자열화된 JSON 안 링크에도 같은 규칙을 적용한다.
  행·본문·미리보기·캐시 재해석·긴 셀 이어읽기에 적용하며, 호스트·경로·비인증 쿼리·일반 업무 key/value는 보존한다.
  `summary.redacted_url_values`에는 개수만 알린다.
  성공 원응답은 조회기별 메모리 캐시에 보관한다(설정은 `dataportal_search/config.py`). 필드·행 선택은 캐시 원문에
  다시 적용하며 캐시 적중은 `provider_requests=0`과 수신 시각·보관 시간을 표시한다. 키·호스트·인자가 다르면
  재사용하지 않고, 실패·크기 제한으로 잘린 응답은 보관하지 않는다. 일일한도 차단은 기존의 유효한 성공 캐시를 버리지 않는다.

- 절차의 로딩·이름 조회·사용자 prompt 우선순위 규칙은 위 「핵심 지침과 질문별 playbook」을 따른다.

## 서울 열린데이터광장 예외

승인된 [위협 모델](../../docs/dataportal-mcp/SEOUL-OPENAPI-THREAT-MODEL.md)에 따라 `publicapi/seoul.py`만 `http://openapi.seoul.go.kr:8088`의 경로 첫 칸에 서울 기관키를 보낸다. **암호화되지 않은 HTTP이며 응답 무결성도 검증할 수 없다.** 일반 기관키의 HTTPS·기본 포트·쿼리 인자 규칙과 data.go.kr 서비스키 호스트 검사는 그대로다.

| 설정 | 기본값 | 뜻 |
| --- | --- | --- |
| `NARA_DATAPORTAL_SEOUL_OPENAPI` | `0` | `1`일 때만 서울 명세·자료 조회 |
| `NARA_DATAPORTAL_SEOUL_DAILY_REQUESTS` | `1000` | UTC 날짜별 서울 명세+자료의 실제 전송 시도 상한(0이면 전송 없음) |

사람이 `apps`의 대화형 터미널에서 `python -m dataportal_search.mcp.key set --host openapi.seoul.go.kr --parameter KEY`로 **일반 인증키**를 저장한다. CLI가 「이 키는 암호화되지 않은 HTTP로 전송됩니다.」를 알리고 y/N 동의를 받는다. 실시간 지하철용 키는 넣지 않는다. 키를 바꾸려면 같은 명령을 쓰고, 노출이 의심되면 서울 통합회원의 인증키 관리에서 기존 키를 폐기·재발급한 뒤 다시 저장한다. 키를 대화·MCP 인자·환경변수에 넣지 않는다.

대상은 Search 상세의 `fileData_csv`·`file_info.delivery=agency`·`agency_url`에서 정확히 `data.seoul.go.kr`의 `/dataList/OA-숫자/[A-Z]/[0-9]/datasetView.do` 또는 infId 쿼리 화면 주소로 확인되는 `OA-숫자`뿐이다. 주소를 가져오지 않고 번호만 읽는다. 스위치가 켜진 이 문서는 `get_api_detail`이 `list_operations` → `call_public_api`를 가리키며, 연산 목록은 **서울 연산으로 대체**한다. 포털의 내려받기 연산과 함께 내면 모델이 대개 빈 포털 사본을 먼저 받으므로 섞지 않는다. 서울 연결 대상에는 색인의 기존 호출 불가 표시를 생략한다. 이미 준비된 로컬 표는 삭제하지 않으며 검색 카드는 주소를 싣지 않고 `delivery=agency_api`로 표시한다(명세·키의 성공을 보장하지 않음). 꺼져 있으면 기존 연산·진단을 그대로 낸다.

키가 없으면 서울 연산 자리 하나와 `needs_agency_key=true`만 내고 호출 전에 저장 명령으로 안내한다. 키가 있으면 `SearchOpenAPIIOValueService`를 1~1000행 한 번 읽어 전량인지 확인한 뒤 서비스 이름·선택 인자·영문 출력 열/한글 설명을 캐시한다(조회기당 최대 64개 명세). 서비스 이름은 ASCII 영문·숫자·밑줄 1~64자만 허용한다. 명세가 부분이면 추측하지 않는다. INFO-200으로 명세가 없다고 확인한 데이터셋은 조회기 안에서 기억하고 키 교체 때 비운다. 키 없음은 저장 명령, INFO-100은 저장한 키 확인·재발급 후 재저장, 일일 상한은 UTC 날짜 변경·상한 설정, 시간 초과·기관 오류는 잠시 뒤 재시도를 목록·호출에서 같은 말로 안내한다. `PTYPE_NM=요청인자` 이외는 출력 열이라는 가정이며, 실제 키로 출력 행을 아직 확인하지 못했다. 선택 인자는 `V_ORDER` 오름차순이며 앞 칸을 생략하고 뒤 칸을 보낼 수 없다. 빈 값·경로/제어 문자·퍼센트 인코딩 우회·전각 호환 문자는 전송 전에 거절한다. 리다이렉트는 같은 호스트도 모두 거절한다.

`START_INDEX`·`END_INDEX`는 양 끝 포함, 요청당 1~1000행이다. 기본 1~100행은 39열·5행 4,823바이트 표본의 약 96KB로, 기존 1MiB 상한에 약 10배 여유를 둔 선택이다. 큰 셀은 상한을 넘을 수 있어 범위를 줄여야 하며 fields는 수신 크기를 줄이지 않는다. 기존 `max_pages`(최대 10, match 기본 3)·match·fields·요약을 사용하고 `total_count`는 서울 `list_total_count`, `skipped_rows`·`unscanned_rows`는 실제 읽은 범위다. 쪽의 원본 행을 모아 기존 선택·해석기에 한 번 넘기므로 일치 0건과 빈 쪽을 구분하고 관측값·선택 설명을 보존한다. 같은 행 반복·빈 후속 범위·오류는 이어 읽기를 멈추고 `scan_diagnosis`로 남긴다. 정상 자료는 기존 크기/TTL(5분·4MiB·64개)으로 메모리에만 보관하며 키 교체 때 서울 명세·자료 캐시를 비운다. 자료 응답 `provider_requests`는 해당 자료 요청 수이며, 최초 명세 요청은 별도로 일일 장부에 포함한다.

일일 장부는 `config.seoul_budget_dir()/daily.json`(기본 루트 `api_storage/dataportal/seoul_openapi/daily.json`)이다. 인증값 폴더와 분리하며 키 파일 위치는 유지한다. 이전 장부는 모든 MCP·probe를 멈춘 뒤 새 위치로 이동해 당일 한도를 보존한다. 기존 검증기와 같은 UTC 날짜 기준·프로세스 간 잠금·원자 교체를 쓰며 day/used만 저장한다. DNS·분당 대기 뒤 실제 send 직전에 예약해 실패·시간 초과도 세고, 손상된 장부는 초기화하지 않으며 잠금·쓰기 실패도 전송 전에 `limit`로 멈춘다. 명세·자료 모두 기존 공인 주소 검사·분당 30회·시간·수신 크기 상한을 따른다.

서울 키를 처음 읽으면 httpx·httpcore 및 하위 로거에 기록을 버리지 않는 가림 필터를 멱등 설치하고 프로세스 종료까지 유지한다. URL 객체인 로그 인자도 문장으로 만든 뒤 원문/퍼센트 인코딩 변형을 가리고, 예외·스택도 가린다. 로그 문장 조립 실패는 고정 문구로 바꿔 요청을 깨뜨리지 않는다. 겹친 요청·닫힌 요청의 늦은 기록을 위해 이전 키도 메모리 가림 목록에 남긴다. 도구·진단·경험·캐시 식별자에는 키 없는 주소만 사용하며 주소의 키 자리는 `(인증키)`다. 응답에 되돌아온 키도 가린 뒤 보관한다. 서울 자료를 읽은 request_id의 장부 markdown에는 해당 문서 줄 끝에 `· 출처 표시: 서울특별시 공공데이터`를 붙이고 이용허락범위 원문은 그대로 둔다. `summary.transport=http`는 평문 수신 표시다.

표본의 INFO-000/100/200 및 ERROR-335/500을 고정한 테스트는 `tests/dataportal_search/mcp/publicapi/test_seoul.py`에 있다. 테스트 자산은 이미 받은 agency-sample fixtures를 복사한 것이며 외부 호출은 없다. 실제 키로는 전량 명세의 출력 부류·선택 인자 위치/필수 조건·큰 표/쪽 끝·실제 일일 제공 한도·응답 무결성을 확인하지 못했다.

## 키 경로

키 파일 위치는 서비스 설정의 `config.key_path()`가 소유한다.

## 답 가능성 신호(summary.outcome·value_scope·progress)

모든 도구 응답의 `summary.outcome = {version, verdict, terminal, scope_checked, reason, next}`는 그 호출이
확인한 범위(`scope_checked`)에만 적용된다. verdict는 available·partial·absent·out_of_scope·inaccessible·unknown이다.
absent·out_of_scope·terminal을 질문 전체나 수집 전체의 부재로 넓히지 않는다. Search `scope_check`는 돌려준 후보에 대한
요청 지역·기간 관계일 뿐이며 후보가 전부 범위 밖이어도 `out_of_scope`는 `terminal=false`다(전역 부정 없음).
소유는 `outcome.py`이며 Search `scope_check` 계산은 searcher가 한다. 도구 본체의 기존 필드(diagnosis·data_status 등)는 그대로다.

- `search_api_docs`의 `region_inventory`: 질의에 시도·시군구 하나가 정해질 때 Search가 낸 그 지역의 닫힌 문서 목록(검색 순위와 무관)을 투영한다
  (`region_inventory_projection.py`). 항목은 `service_id`·이름·`basis`(관련도 순이면 `band`)만, 응답 예산은 8KiB이며 넘으면 항목을 줄이고 `next_offset`을 낸다.
  목록은 질의 관련도 순이다(`order:"relevance"`, 목록 전체의 `bands{high,low,none}`). 쪽의 순서는 Search가 준 `position` 한 줄이라 종류(확인·소관)와 무관하게
  그 줄의 앞쪽부터 싣고 `next_offset`이 그 뒤를 가리킨다. 선택 인자
  `region_inventory_offset`(기본 0)에 그 값을 넣어 같은 `query`·`doc_type`으로 이어 받는다. `summary.outcome.scope_checked.units`에
  `region_inventory_documents`(확인+소관 건수)·`region_inventory_shown`·`region_unknown_scope`, `limitations`에 `region_inventory_complete|incomplete`·
  `region_unknown_scope_remains`·`region_inventory_paged`, 관련도 순이면 `units.region_inventory_high|low|none`(구간별 건수)을 싣는다. 목록이 있으면 verdict는 `absent`가 되지 않는다(후보 0건이어도 목록 문서가 있으면
  `available`, 목록이 비었거나 `complete=false`면 `unknown`). 대상이 같은지는 모델이 목록을 보고 판단한다(지침: high·low를 `next_offset`까지 보고 맞는 것이 없고 나머지가 none이면 「이 지역 목록의 제목·설명에서는 찾지 못함」과 구간별 건수를 쓰고 없음으로 단정하지 않는다. none은 표 행 값을 못 본 것이라 특정 이름·장소를 찾으면 observed인 none 표는 `query_file_data`로 확인한다). 「수집 자료 전체에 없음」은
  `unknown_scope`가 남거나 `complete=false`이면 단정하지 않는다.
  시도 단위는 문서 없이 `children`(하위 시군구별 건수)만 주며(`documents_listed:false`) 이때 verdict는 `partial`(reason `region_inventory_children_only`)이다.
  시군구를 정해 다시 검색하거나 `region_inventory_offset=0`을 명시해 문서를 받는다(인자를 비우면 시군구는 첫 쪽, 시도는 요약).
  목록 항목은 후보처럼 이용허락 장부에 기록하지 않는다.
- `summary.value_scope`: 값을 주는 응답(call_public_api·query_file_data·read_law·read_regulation·get_api_detail)에 붙는다.
  서버가 확인하지 않은 지역·모집단은 null과 한계 코드(`region_not_identified`·`population_not_identified`)로 남는다. null은 미확인이다.
- `summary.export`의 파일 속성: 서버가 만든 CSV의 사실이다. format=csv, encoding=`utf-8-sig`, bom, delimiter, line_ending, bytes,
  csv_sha256(파일 바이트), column_count, formula_escaped_cells. 원기관 원파일의 속성이 아니며 저장된 codec이 없으면 값을 채우지 않는다.
- `summary.progress = {enabled, request_id, sequence, delta{new_candidates,new_sources_read,new_rows,new_text_chars,new_checks},
  work_advanced, no_progress_streak, signal, tracking_complete}`: 질문(request_id) 단위 진행 장부(MCP 메모리, 원문 비저장).
  `signal`은 `repeated_route`(같은 경로 연속 무진전 2회)·`plateau`(질문 전체 연속 무진전 3회)·`unknown`(request_id 없음·장부 유실, `reset`)이다.
  신호는 호출을 막지 않으며 질문이 답됐거나 불가능하다는 뜻도 아니다. `NARA_DATAPORTAL_PROGRESS=0`이면 `enabled=false`다.
  `region_scope`: 검색(`region_inventory`)·`lookup_region`이 질의 지역을 시군구 하나로 정한 질문에서, 같은 연산의 응답 행 값을 다음 호출
  인자로 되넘기며 내려가는 목록 사슬이 질의 지역보다 큰 단위(시도·전국) 이름이 든 행에서 시작해 질의 지역 이름·코드가 든 행 없이 3단계
  내려가면 `signal=region_scope`와 `progress.region_scope = {status: unit_absent, query_region, checked{depth,levels_below_nearest_unit,nodes},
  nearest_unit, next}`를 싣는다. 지역 마디가 응답에 있거나 그 아래로 내려간 가지, 상위 단위 행을 거치지 않은 계열(주제 폴더 등)에는 붙지 않는다.
  판정은 호출 순서·응답 칸·지역 해석 결과뿐이고 연산·인자 이름은 보지 않는다(같은 요청에 매번 보낸 값은 하강으로 세지 않는다).
- 예외로 끝난 호출은 오류 문구 첫 줄 뒤에 `{"summary":{"outcome":…,"progress":…}}` JSON 한 줄이 붙는다(마지막 줄을 읽는다).

## 오류 판독과 재전송 차단

LINK에도 crawler가 변환한 `api_spec` 연산이 있으면 기존 `list_operations`·`call_public_api`를 쓴다.
명세의 `call_policy`가 키 없는 미리보기를 선언한 경우만 기관키 없이 호출하며,
`list_operations`는 `needs_agency_key`, `agency_key_parameter`, `keyless_preview`, `page_size_max`를 알린다.
기관키는 기존 HTTPS·443·같은 호스트 경계로 보낸다. 명세의 형식·쪽 기본값을 적용하고 쪽 크기 상한은 전송 전에 검증한다.
키 없는 응답은 `summary.sample_preview=true`, `pagination_supported=false`, `total_count_available=false`이며
전체 건수·다음 쪽 안내를 내지 않는다. 표본은 기간 나눠 조회하지 않고 통계의 complete도 false다.
head 배열의 RESULT와 row 배열을 구분하여 업무행의 CODE를 오류로 오인하지 않는다.
오류 원인 분류는 동일 모양의 봉투와 명세에 선언된 코드표가 모두 맞을 때만 적용한다.
Content-Type이 text/html이어도 본문이 JSON이면 기존 파서로 읽는다.

- 검색 MCP의 `call_public_api`는 사전 요청 거절과 기관 응답 실패를 `ok: false`·`diagnosis`로 구분한다.
  빈 결과도 미조회 페이지·인자 불일치·기관의 자료 없음 여부를 알린다. 다른 도구의 `ValueError`는
  MCP 도구 오류가 될 수 있으므로 HTTP 성공이나 도구 호출 완료만으로 답변 성공을 판단하지 않는다.
  `retry_plan`이 쪽 크기·조회 기간·지역 표기 등을 명확한 근거로 교정할 수 있을 때는 한 번 다시
  부르고 `summary.retried`와 요청 횟수를 남긴다. 활용신청이 필요한 키의 등록 오류는 쪽 크기를
  바꿔 재시도하지 않는다. 다른 문서를 찾는 판단은 클라이언트 모델이 맡는다.
  기관이 일일한도 초과를 명시하면 조회기 안에 해당 문서의 재전송 차단을 남긴다. 유효한 성공 캐시는
  읽을 수 있지만 새 요청은 차단 시각까지 보내지 않는다. 프로세스 재시작으로 기관 한도가 늘어나지는 않는다.
