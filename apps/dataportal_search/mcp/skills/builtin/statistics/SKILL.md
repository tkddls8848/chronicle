---
name: statistics
kind: playbook
title: 통계와 추이 및 집계
description: 통계목록·표 메타·분류축을 확인하고 비교 가능한 범위만 집계한다
---

1. 항목·지역·기간·분류·단위를 먼저 정한다. 조회와 지역·쪽·sweep 구성은 read_playbook(name="value_lookup")를 함께 읽는다. 원자료만 검색되면 통계·지수 등 요청한 결과 형태를 나타내는 다른 표현으로 search_api_docs를 부른다(top_k 10). 파일의 연도·지역·항목·분류가 맞지 않으면 접근 가능한 통계목록에서 관련 표를 찾고, 표 메타의 항목·분류축·수록기간을 확인한 뒤 값을 조회한다. 후보의 지역·기간 차원은 coverage_summary와 상세 coverage로 먼저 보되, unknown은 미확인이다. detail_items 표의 period는 수집 시점의 수록기간이라 period_fit이 ends_before면 그 표에 요청 시점 값은 없으니 period.end를 최신 시점으로 밝히고 same_title_alternatives의 period로 해당 연도 표를 고른다. unknown·period 없음은 미확인이다.
2. 선택 인자도 특정 표의 분류축에는 필요할 수 있다. 메타에서 확인한 모든 축과 호출 인자의 대응 및 합계 코드를 확인한다. 코드·기본값을 추측하지 않는다. 필수 인자 오류는 보낸 값과 표 메타를 대조해 근거 있는 누락만 보완한다. 표가 다르면 기관 통계목록·원본 게시물·첨부 후보로 이어 간다. 기관 주소가 없으면 동일 기관·통계명의 다른 문서를 찾아 연결을 확인한다. 제목 일치만으로 동일 원본이라 판단하지 않는다.
3. 파일로만 받는 fileData_csv의 값은 get_api_detail의 local_tables를 확인해 query_file_data로 전량 기준 질의한다. 분할 파일·시트는 이름과 열을 확인해 table을 고른다. 정확한 값 표기는 group_by의 해당 열과 aggregates의 count로 분포를 확인한 뒤 거른다. offset으로 다음 결과 행을 읽고 0행이면 observed_values의 실제 표기를 대조한다. basis의 로컬 사본 기준·원본 이름·받은 시각·전체 및 일치 행 수를 답에 밝힌다. 일부 파일·제외 행이 있으면 한계를 함께 적는다.
   표가 없으면 query_file_data가 허용된 파일 준비를 시도한다. call_public_api 대안은 내려받기 연산과 지원 형식이 확인될 때만 쓴다. 앞 4MB만 받은 summary.partial_file은 일부 수신이며 그 안의 0건을 전체의 0건으로 답하지 않는다.
   여러 단계 집계·비율·조건별 최댓값 행·순위·기간 차이는 query_file_data의 sql 한 문장으로 계산한다. 표의 열 이름·타입을 확인한 뒤 표 이름 t와 큰따옴표 열 이름으로 SELECT 또는 WITH … SELECT를 쓰고 구조 인자는 함께 넣지 않는다. 결과는 200행·셀 80자이므로 total_rows·truncated·셀 잘림을 확인하고 필요한 구간은 SQL 안에서 고르며, 답에는 basis의 출처와 시각을 반영한다.
4. sweep의 fields로 필요한 열을 남기고 summary.periods의 기간별 건수·수치 통계와 summary.units의 단위를 확인한다. 기간별 값을 표로 쓰되 summary.period_counts·기간별 diagnosis로 정상 0건·실패·미조회 기간을 구분한다. 정상 0건인 기간만 그 조건에서 자료가 없다고 쓰고 summary.outcome은 scope_checked 범위로만 읽는다.
5. summary.numeric_fields는 받은 행의 통계이며 모집단 전체 통계라고 단정하지 않는다. excluded_rows의 소계·합계·상위 단위 행과 sentinel_values의 결측 제외를 확인한다. additive: false인 농도·비율·평균 등은 합으로 쓰지 않고 평균·최소·최대를 사용한다. 가산성 미확인·단위 충돌·집계 관계 미확인도 임의로 합하지 않는다. period_note가 있으면 sum을 여러 기간의 합계로 답하지 않는다. 최신 시점은 date_fields의 max를 보되 날짜의 역할을 확인해 등록일·수정일을 관측일로 바꾸지 않는다.
