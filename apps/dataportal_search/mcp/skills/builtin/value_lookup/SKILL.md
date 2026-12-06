---
name: value_lookup
kind: playbook
title: 특정 대상의 값과 목록 조회
description: 장소·시점·대상의 값·현황·목록을 명세에 맞춰 조회한다
---

1. `search_api_docs`로 이번 질문의 문서를 찾는다. 상위 후보의 calls에 주소·요청인자·주요 출력·키 요건이 있으면 바로 조회할 수 있다. calls가 없거나 출력이 잘렸으면 `get_api_detail`·`list_operations`로 보완한다. 다른 질문에서 고른 API를 정답으로 미리 지정하지 않는다. 후보를 고를 때 coverage_summary로 지역·기간 차원을 확인하고 필요하면 상세 coverage의 근거를 읽는다. provider_region은 제공기관의 지역이지 데이터의 전수 범위가 아니며, 선언·표본만으로 특정 지역·기간 값의 존재를 확정하지 않고 unknown을 미제공으로 단정하지 않는다.
   detail_items는 제목 낱말 검색이라 누락될 수 있다. detail_call로 상세를 읽고 detail_items_status.lists에서 수집 시각·낡음·갱신 실패·허락·범위를 본다. collecting_lists·partial 카드에 없다고 부재로 판단하지 않고 원 문서의 목록 연산을 직접 조회한다. 같은 분류의 다른 항목은 sibling_call 또는 classification_paths의 id로 조회한다. 설명 구간의 offset은 get_api_detail의 text_offset으로 이어 읽는다.
2. 지역이 있으면 `lookup_region`으로 코드·좌표를 얻되 calls·plan의 code_system을 따른다. 받은 code가 요구 수준을 해결했는지 확인하고 시군구 대표점을 더 좁은 장소나 범위 좌표로 대신하지 않는다. 지역 문서를 못 찾으면 전국 범위의 같은 주제를 검색해 지역 코드로 거른다. 기관키만 요구하거나 호출 정보가 없는 후보뿐이면 공통 키로 조회할 수 있는 더 넓은 범위의 후보도 찾는다. 지역이 없으면 사용자에게 묻거나 전국 범위를 선택했다고 밝힌다.
3. 실제 값·현황·목록은 `call_public_api`로 받는다. 인자는 calls·list_operations의 예 값과 의미(지역·기간·코드)에 맞춘다. plan의 선행 연산·다른 문서에서 식별자를 먼저 얻고, 연결이 없으면 필요한 인자의 뜻으로 검색해 값을 주는 문서를 조회한다. 찾지 못해 예 값을 썼다면 그 사실과 질문 대상 미확인을 밝힌다. 지역 조회 실패는 받은 오류를 그대로 알린다.
4. 요청이 API 입력보다 좁으면 읍면동 필드·대상 이름 등 실제 응답 열에 match를 걸어 서버가 표시 전 응답 전체를 거르게 한다. 미리보기에서 직접 찾지 않는다. match는 `|` 대안·어디서나 0자 이상인 `*`·수치 및 날짜 비교를 지원한다. 많은 행을 확인할 때는 명세와 기관 상한 안에서 쪽 크기를 크게 정한다.
   max_pages는 시작 쪽 포함 최대 10, match가 있으면 기본 3·없으면 1이다. 2 이상이면 match 없이도 이어 받는다. 생략하면 일치 행 50개에서 멈추며 명시하면 그 쪽수까지 받아 통계를 낸다. 명시한 쪽 번호부터 시작한다. summary.provider_requests는 이번 기관 GET 수다. more_possible·unscanned_rows가 있으면 명세 범위에서 다음 쪽을 확인한다. truncated만으로 다음 쪽이 있다고 판단하지 않는다. 셀 표시가 잘린 것일 수 있다.
5. 기간 비교는 sweep으로 기간 인자를 월·연 범위(최대 36개)로 준다. plan에 기간 나눠 부르기·기간 범위가 있으면 param은 생략할 수 있다. 시작·끝 인자는 기간마다 함께 바뀌므로 한쪽을 params에 고정하지 않는다. 집계 해석은 read_playbook(name="statistics")를 읽는다.
6. HTTP 성공과 본문 확보는 다르다. data_status·rows·summary.returned_rows·diagnosis를 함께 확인해 건수·핵심 값을 먼저 답한다. summary.now_kst로 오늘·내일과 발표 시각을 정한다. cache.fetched_at의 수신 시각·보관 시간을 밝혀 새 조회와 구분하고 document_notes의 합성·샘플·제공 중단 안내를 답에 반영한다.
   0건·실패는 diagnosis와 명세·메타를 대조해 조건·인자 형식을 한 번 더 확인한다. 예 값도 실패했다고 기관 장애를 단정하지 않는다. 정상 0건은 이번 조건의 결과로 한정하며 summary.outcome의 absent·terminal도 scope_checked 범위로만 읽는다. 기관 검색어가 0건이거나 첫 쪽이 맞지 않으면 주제어를 짧게 바꾸거나 명세의 내용 검색을 쓴다. API보다 넓은 질문은 받을 수 있는 범위로 줄였다고 밝힌다. 식별값이 가려졌으면 대상을 특정하지 말고 가려진 원값의 후보로 알린다.
7. registration이 실제로 반환되면 해당 문서 이름·화면 링크와 활용신청 필요를 즉시 알리고 다른 후보로 한 번 더 시도한다. 답 끝에도 필요한 신청을 모아 적는다. 그 밖에는 권한 오류 없이 활용신청을 권하지 않는다. 키가 없으면 같은 키가 필요한 문서를 반복 호출하지 않는다. needs_agency_key는 공통 키로 대체하지 않는다. 기관키 저장은 사람이 자기 터미널에서 반환된 안내에 따라 한다. 키를 대화로 받지 않는다.
   파일 후보의 delivery=agency_api는 list_operations → call_public_api로 조회한다. delivery=agency는 기관 주소 안내만 나올 수 있으므로 같은 내용의 포털 제공·API 후보부터 확인한다. 제공형태만으로 포털 사본 유무를 단정하지 않는다. 파일 표는 read_playbook(name="statistics")의 전량 질의를 따른다.
