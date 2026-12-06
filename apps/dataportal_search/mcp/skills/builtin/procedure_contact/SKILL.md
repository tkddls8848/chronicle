---
name: procedure_contact
kind: playbook
title: 절차와 담당 창구 확인
description: 위치·운영 시간·연락처 등 값을 조회하고 안내·첨부 본문에서 절차를 확인한다
---

1. 절차·자격·담당 기관 질문을 위치·운영 시간·연락처·기준값·금액·기간·현재 현황처럼 조회할 수 있는 값으로 바꾼다. 그 값을 주는 문서를 search_api_docs로 찾고 실제 조회는 read_playbook(name="value_lookup")를 따른다. 여러 확인 항목의 연결은 read_playbook(name="multi_source")를 따른다.
2. 질의응답·안내 목록을 찾으면 상세 본문을 읽는다. 목록 제목만으로 절차를 설명하지 않는다. 목록에 있으나 상세를 못 받으면 그 실패를 남긴다. calls가 없거나 출력이 잘렸으면 get_api_detail로 보완한다. description_snippets가 있거나 설명이 잘린 후보가 대상·기관과 맞으면 제외하기 전에 상세를 연다. offset을 text_offset으로 전달하고 긴 글은 next_offset이 없어질 때까지 같은 sha256으로 이어 읽는다. 여러 행의 긴 필드는 match로 한 행을 고르고 fields로 한 필드를 지정해 읽는다.
3. HTTP 성공과 본문 확보를 구분해 data_status·rows·diagnosis를 본다. summary.content_notes가 attachment_reference_only이면 첨부자료 참조뿐인 본문이다. 다른 안내도 찾고 실제 첨부를 읽지 못한 한계를 밝힌다. 등록일을 사업 기준일로 쓰거나 지난 신청기간을 현재 모집중이라고 답하지 않는다.
4. 기관 제공 파일과 agency_source가 있는 LINK 문서는 read_agency_document(service_id)로 기관 페이지를 읽고 반환된 link_id로 첨부를 고른다. HWP partial은 미리보기이며 스캔 PDF OCR·표 정렬은 보장하지 않는다. 쪽 범위·partial·완료 상태를 확인해 일부만 읽은 것을 완독으로 부르지 않는다. 포털 본문 파일은 call_public_api의 fields·text_offset으로 읽는다.
   API 응답에 summary.document_links가 있으면 같은 service_id·request_id의 read_agency_document에 link_id를 넣어 안내서·첨부를 읽는다. 쪽 범위 없는 match로 전체 문서에서 답 쪽을 찾고 matched_pages·search_complete를 확인한다. processing은 같은 인자로 확인하며 같은 match·next_offset으로 주변 구간을 이어 읽는다.
5. 본문에서 핵심 행위·조건을 못 찾으면 법령·공식 자격 기준·절차 안내로 자료 유형을 전환한다. 미확인 조건으로 후속 검색하고 다른 후보도 읽는다. 검색에서 사업명이 없다고 사업 자체가 없다고 단정하지 않는다.
6. 조회한 값을 먼저 쓰고 질문을 어떤 값으로 바꿨는지 밝힌다. 절차는 읽은 안내 본문 범위에서만 설명한다. 확인하지 못한 절차는 처리 기관·문서 화면 링크 같은 공식 창구로 안내한다. 통계 제공기관을 담당 기관으로 바꾸거나 두 사업의 개별 안내만으로 함께 받을 수 있다고 말하지 않는다.
