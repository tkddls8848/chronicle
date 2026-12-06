---
name: rules_eligibility
kind: playbook
title: 규칙과 자격 및 기준 금액
description: 원문·위임·예외·시행일을 확인해 적용되는 규칙과 기준을 설명한다
---

1. 사업·지역·대상·행위·적용 시점·조건·예외를 구분하고 법령·행정규칙·자치법규·사업 지원조건의 실제 원문을 찾는다. 기준 금액·요율·한도·기간은 조회 가능한 값으로 정해 검색한다. 후보 상세를 읽는 절차는 read_playbook(name="procedure_contact"), 여러 규칙을 연결할 때는 read_playbook(name="multi_source")를 함께 읽는다.
2. search_laws의 title/body로 법령명·본문 후보를 찾고 현행·시행예정·연혁과 시행일을 확인한다. 목록의 법령일련번호로 read_law에서 조문·별표 원문을 읽는다. 법령이 「조례로 정한다」면 search_regulations의 corpus=ordinance·jurisdiction=해당 시·도로, 「고시로 정한다」면 corpus=administrative_rule로 검색하고 read_regulation으로 원문을 읽는다. 위임된 규칙을 읽기 전에는 상위 법령만으로 기준을 확정하지 않는다.
   인증값이 없으면 인증 필요로 남긴다. 직접 법령 조회 출처·수신 시각은 별도 보존하며 포털 이용허락 장부에 대리 기록하지 않는다.
3. 본문에 질문의 핵심 행위·조건이 없으면 주변 안내를 답으로 대신하지 않는다. 법령·공식 자격 기준·절차 안내로 자료 유형을 바꾸어 실제 본문에서 규정을 확인한다. 미확인 조건은 그 조건으로 후속 검색하고 다른 후보도 확인한다.
   응답의 summary.document_links가 있으면 같은 service_id·request_id의 read_agency_document에 link_id를 넣어 지침서·고시 원문을 읽는다. 쪽 범위 없는 match로 답 쪽(matched_pages)을 찾고 같은 match·next_offset으로 구간을 이어 읽는다. processing·search_complete=false이면 전체 확인으로 보지 않는다.
4. 같은 항목에 공식 자료 값이 다르면 법령·고시·약관·요금표 원문의 적용 시점을 읽고 그 시점의 적용값을 밝힌다. 원문을 못 읽었으면 두 값과 미확인을 그대로 남긴다. 같은 기관의 자료라도 사업·지역·대상·행위·적용 시점·조건·예외가 다르면 별개 규칙으로 둔다. 범위가 다른 규칙을 합치거나 모순이라고 단정하지 않는다.
