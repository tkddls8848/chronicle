"""공공 API의 실패·빈 결과 진단과 한 번 재시도할 조건."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, TYPE_CHECKING

from .doc_types import doc_type_of, is_file_data

if TYPE_CHECKING:
    from .publicapi.spec import OperationInfo


REGISTRATION_ERROR = "SERVICE_KEY_IS_NOT_REGISTERED"
NO_DATA_HINT = (
    "기관이 보낸 조건·기간·조회 범위 안에서 0건이라고 했습니다. 그 범위의 결과로만 알리고 기관 전체의 자료 부재로"
    " 확대하지 마세요. 예시값도 자료 존재를 보장하지 않으므로 실제 표기·명세·조회 범위를 확인하세요."
)
# 실패·빈 결과의 원인. 오류 문구 안의 포털 오류 이름으로 가른다. 모델이 "왜 답하지 못했는지"를 사용자에게
# 기관·문서·요청과 함께 설명하게 하려는 것이다(제공기관 장애와 우리 요청 실수를 섞어 말하지 않게).
_CAUSES = (
    ("request", ("INVALID_REQUEST_PARAMETER_ERROR", "NO_MANDATORY_REQUEST_PARAMETERS_ERROR"),
     "기관이 보낸 인자를 받아들이지 않았습니다. 예 값의 형식·자릿수에 맞춰 한 번 더 부르세요. 예 값으로도 같으면"
     " 제공기관 문제로 알리세요."),
    ("no_data", ("NODATA_ERROR",), NO_DATA_HINT),
    # 게이트웨이가 요청에서 키를 찾지 못했다(키 자리 이름이 틀렸다). 사용자 키의 권한 문제로 안내하지 않는다.
    ("key_missing", ("SERVICE_KEY_IS_NULL",),
     "게이트웨이가 요청에서 서비스키를 찾지 못했습니다. 사용자 키의 권한 문제가 아니라 이 연산의 키 자리 이름이 맞지"
     " 않는 것입니다. 같은 주소를 가진 다른 문서(search_api_docs로 기관·API 이름 검색)의 연산으로 부르세요."),
    ("access", ("SERVICE_ACCESS_DENIED", "DEADLINE_HAS_EXPIRED", "UNREGISTERED_IP", "TEMPORARILY_DISABLE",
                "인증이 실패", "인증 실패", "인증실패"),
     "이 서비스키로는 이 API를 쓸 수 없습니다(권한·활용기간·IP). 포털 마이페이지에서 키 상태를 확인하라고 알리세요."),
    ("limit", ("LIMITED_NUMBER_OF_SERVICE_REQUESTS", "분당 호출 한도"),
     "호출 한도에 걸렸습니다. 잠시 뒤 다시 부르거나, 일일 한도라면 내일 다시 부를 수 있다고 알리세요."),
    ("file_format", ("CSV가 아니라", "잘린 채로 읽을 수 없습니다"),
     "이 파일데이터는 이 도구가 행으로 읽는 형식(CSV·JSON·XML, JSON·XML은 4MB 이하)이 아닙니다. 다시 부르지 말고"
     " 오류에 적힌 형식을 밝혀 문서 화면에서 내려받아 보라고 알리세요."),
    ("file_encoding", ("인코딩을 판별하지 못했습니다",),
     "파일을 utf-8·cp949로 읽지 못해 깨진 글자를 값으로 내지 않았습니다. 다시 부르지 말고 문서 화면에서 내려받아"
     " 보라고 알리세요."),
    ("too_large", ("바이트 제한을 넘어",),
     "응답이 1MB 제한을 넘었습니다. 쪽 크기 인자(numOfRows 등)를 줄여 쪽 인자로 나눠 부르세요(fields는 받은 뒤에 열을"
     " 줄이므로 받는 크기를 줄이지 못합니다). match를 주면 서버가 다음 쪽을 이어 거릅니다."),
    ("timeout", ("초 안에 응답하지 않았습니다",),
     "제공기관이 제한 시간(15초) 안에 응답하지 않았습니다. 잠시 뒤 한 번 다시 부르고, 같으면 제공기관 장애로"
     " 알리세요(기관·문서·연산·보낸 인자)."),
    # 기관이 조회 기간 상한을 문구로 밝혔다(기상청 지진통보문 "최대 조회 기간은 오늘 기준으로 3일 전까지"). 기관 장애가 아니다.
    ("period_limit", ("조회 기간", "조회기간", "검색 기간", "검색기간"),
     "기관이 조회할 수 있는 기간 범위를 밝혔습니다(message의 기관 문구). 그 범위 안으로 기간을 줄여 다시 부르고,"
     " 그 밖의 기간은 이 API로 답할 수 없다고 알리세요."),
    # 게이트웨이가 그 주소의 서비스가 없거나 폐기됐다고 했다. 다시 불러도 같다.
    ("retired", ("NO_OPENAPI_SERVICE_ERROR",),
     "게이트웨이가 이 API가 없거나 폐기됐다고 했습니다. 다시 부르지 말고, 같은 자료를 주는 다른 문서를 search_api_docs로"
     " 찾아 보세요. 찾지 못하면 이 API로는 답할 수 없다고 알리세요(기관·문서·연산)."),
    ("provider", ("APPLICATION_ERROR", "DB_ERROR", "HTTP_ERROR", "SERVICETIME_OUT",
                  "UNKNOWN_ERROR", "해석하지 못했습니다", "HTML 페이지", "연결하지 못했습니다", "HTTP 5"),
     "제공기관 쪽에서 자료를 주지 못했습니다. 명세의 예 값으로 한 번 다시 불러 같으면 제공기관 문제로 알리세요"
     "(기관·문서·연산·보낸 인자·받은 오류). 활용신청 직후라면 아직 반영 전일 수도 있습니다."),
)
DISTRICTS_NOTE = (
    "일반구가 있는 시입니다. 시군구 코드를 구 단위로 받는 API(국토교통부 실거래 등)는 시 코드로 0건을 주니"
    " districts의 구 코드로 구마다 부르세요."
)
# 시군구 대표 격자는 거의 육지다. 단기예보의 바다 항목(파고 WAV)은 육지 격자에서 0으로 온다(해운대·강릉 파고 0).
KMA_LAND_GRID_NOTE = (
    "시군구 대표점의 격자입니다. 바다 항목(파고 WAV)은 육지 격자에서 0으로 오니 파도가 없다는 뜻으로 읽지 마세요."
    " 해변·바다 날씨는 해수욕장 날씨·해양 관측 API를 쓰거나 바다 쪽 격자로 부르세요."
)
EMPTY_BODY_HINT = (
    "기관이 결과 코드·건수 없이 빈 본문({})만 돌려줬습니다. 자료가 0건이라는 뜻이 아닙니다. 쪽 크기·인자 조합(기간·품목)을"
    " 기관이 받지 못한 것일 수 있으니 예 값에 가까운 최소 인자로 한 번 불러 확인하세요."
)
EMPTY_HINT = (
    "정상 응답이지만 0건입니다. 인자 형식(예 값)과 자료가 있는 기간·범위를 확인해 한 번 더 부르고, 그래도 0건이면"
    " 그 조건의 자료가 없는지, 기관이 그 범위를 주지 않는지 구분해 알리세요."
)
# 표준데이터(공공데이터 제공표준) API의 문자 인자는 완전일치다(R26 실측).
STANDARD_EXACT_HINT = (
    "표준데이터 문자 인자는 값 전체가 정확히 같아야 하고 대소문자·앞뒤 공백도 구분합니다. 날짜는 YYYY-MM-DD입니다."
    " 인자 없이 한 번 불러 실제 표기를 확인한 뒤 같은 표기로 다시 부르거나 match로 거르세요."
)
AGENCY_KEY_REFUSED = (
    "기관 API가 키를 거절했습니다. 이 연산 명세에 키 인자가 없어 키 없이 보냈습니다. 그 기관이 발급한 키가 필요하고"
    " data.go.kr 활용신청으로는 풀리지 않습니다. 문서 화면에서 기관 키 발급 방법을 확인하라고 알리세요."
)
# 기관 문구가 쪽 크기 상한을 말하는가(「numOfRows는 최대 100」, "pageSize exceeds").
_PAGE_SIZE_TEXT = re.compile(
    r"(?:numOfRows|pageSize|perPage|pageUnit).{0,40}(?:최대|초과|이하|max|limit|exceed)"
    r"|(?:최대|초과|max|limit|exceed).{0,40}(?:numOfRows|pageSize|perPage|pageUnit)",
    re.IGNORECASE,
)
_REQUIRED_INPUT_TEXT = re.compile(
    r"(?:필수|mandatory|required).{0,80}(?:누락|없|빠|missing|not\s+(?:provided|set))"
    r"|(?:누락|missing).{0,80}(?:필수|mandatory|required)"
    r"|(?:parameter|argument|인자|입력|항목).{0,80}(?:required|필수)", re.IGNORECASE,
)


_NUMBERED_PARAM = re.compile(r"(.*\D)(\d+)")


def _axis_family(params: list[dict[str, Any]]) -> list[str]:
    """번호순 이름 목록. 1번만 필수이고 2번 이후는 선택인 번호 붙은 인자 묶음(3개 이상). 없으면 빈 목록."""
    groups: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for row in params:
        match = _NUMBERED_PARAM.fullmatch(str(row.get("name") or ""))
        if match:
            groups.setdefault(match[1], []).append((int(match[2]), row))
    for stem, found in groups.items():
        found.sort(key=lambda item: item[0])
        if (len(found) >= 3 and [number for number, _ in found] == list(range(1, len(found) + 1))
                and found[0][1].get("required") is True and all(row.get("required") is not True for _, row in found[1:])):
            return [f"{stem}{number}" for number, _ in found]
    return []


def _counted_axes(sent: dict[str, str] | None, family: list[str]) -> dict[str, list[str]] | None:
    """같은 표의 메타 호출 응답에서 이미 센 {params(번호순), order}. 이 연산의 묶음 안에 들 때만."""
    from .axis_memory import table_for

    counted = table_for(sent)
    return counted if counted and counted["params"] == family[:len(counted["params"])] else None


def _axis_gap(result: Any, sent: dict[str, str] | None, operation: OperationInfo,
              found: dict[str, Any] | None) -> dict[str, Any] | None:
    """명세가 1번만 필수라 적은 번호 인자 묶음(분류축)을 실제로는 축 수만큼 요구하는 거절을 알아본다.

    필수 누락이면 다음 번호 인자를 더한 틀을, 인자 거절이면 번호 인자를 둘 이상 보냈을 때 축 수보다 많을 수 있다는 안내를 낸다.
    축 수는 이 연산이 알 수 없고 표의 메타 호출 응답이 안다.
    """
    family = _axis_family(operation.params)
    given = [name for name in family if str((sent or {}).get(name, "")).strip()]
    if not family or not given or given[0] != family[0]:
        return found
    text = f"{result.error or ''} {json.dumps((result.summary or {}).get('provider_result') or {}, ensure_ascii=False)}"
    if "NO_MANDATORY" in text and given == family[:len(given)] and len(given) < len(family):
        step = family[len(given)]
        table = _counted_axes(sent, family)
        counted = table["params"] if table else None
        if counted and len(counted) > len(given) and counted[:len(given)] == given:
            rest = counted[len(given):]
            return {"cause": "axis_param_missing", "message": result.error,
                    "next": f"기관이 필수 입력 누락으로 거절했습니다. 이 표의 분류축은 {len(counted)}개라 {counted[0]}~{counted[-1]}을(를)"
                            f" 모두 보내야 합니다(앞서 메타 호출 응답에서 센 값). {', '.join(rest)}를(을) 더해(그 축의 코드 또는 전부를 뜻하는"
                            " ALL) 다시 부르세요.",
                    "add_params": {name: "ALL" for name in rest}}
        return {"cause": "axis_param_missing", "message": result.error,
                "next": f"기관이 필수 입력 누락으로 거절했습니다. 명세는 {family[1]}~{family[-1]}을(를) 선택이라 적었지만 표의 분류축 수"
                        f"만큼 {family[0]}부터 번호순으로 모두 필수입니다. 지금 {given[-1]}까지 보냈으니 {step}(그 축의 코드 또는 전부를"
                        f" 뜻하는 ALL)를 더해 다시 부르세요. 같은 오류면 다음 번호를 하나씩 더하세요. 축 수와 축별 코드는 검색 카드"
                        f" detail_call(메타 호출)의 응답에서 한 번에 알 수 있습니다.",
                "add_params": {step: "ALL"}}
    if found and found.get("cause") == "request" and "NO_MANDATORY" not in text:
        table = _counted_axes(sent, family)
        if table:
            # 이 표의 축을 이미 셌다. 축 번호와 분류 구분 값의 대응(순서)과 필요한 인자 틀을 준다.
            pairs = ", ".join(f"{name}={kind}" for name, kind in zip(table["params"], table["order"]))
            return {**found, "next": f"{found['next']} 이 표의 분류축은 {len(table['params'])}개이고 번호 인자와 분류 구분은 {pairs}"
                    " 순서로 대응합니다(앞서 메타 호출 응답에서 센 값). 축마다 그 축의 코드나 ALL을 정확히 이만큼 보내세요."
                    " 코드를 넣은 축이 이 순서의 분류와 맞는지 확인하고 모르면 ALL로 두세요.",
                    "axes": {"count": len(table["params"]), "order": table["order"],
                             "call_frame": {name: "ALL" for name in table["params"]}}}
        from .axis_memory import meta_call_for

        meta = meta_call_for(result.service_id, sent)
        over = (f" {given[-1]}까지 번호 인자를 보냈습니다. 표의 분류축 수보다 많이 보내도 기관이 거절하니, 축 수를 확인하고 넘치면"
                f" {given[-1]}부터 빼세요.") if len(given) >= 2 else ""
        tail = (over + " 축 수·순서를 모르면 같은 표의 메타 호출(검색 카드 detail_call)을 match·fields 없이 한 번 불러 분류 구분 값의"
                " 처음 나온 순서(= 번호 인자 순서)와 종류 수를 확인하세요(필터를 쓰면 센 범위가 줄 수 있습니다).")
        return {**found, "next": found["next"] + tail, **({"next_call": meta} if meta else {})}
    return found


def _axis_narrowed(sent: dict[str, str] | None, operation: OperationInfo,
                   found: dict[str, Any] | None) -> dict[str, Any] | None:
    """번호 인자 묶음(분류축)에 코드를 직접 지정한 호출이 값 없음(no_data)이면, 그 축을 전부 뜻하는 ALL로 다시 부르라는 틀을 낸다.

    값 없음이 자료 부재가 아니라 추측한 코드가 표의 실제 코드와 달라서일 수 있다. 판정은 응답 모양(값 없음)과 인자 구조
    (번호 묶음에서 ALL이 아닌 값을 보냄)뿐이다. 이미 모두 ALL이면 코드 추측이 원인이 아니므로 붙이지 않는다.
    """
    if not found or found.get("cause") != "no_data":
        return found
    family = _axis_family(operation.params)
    narrowed = [name for name in family if str((sent or {}).get(name, "")).strip().upper() not in ("", "ALL")]
    if not narrowed:
        return found
    return {**found,
            "next": f"{found['next']} 다만 {', '.join(narrowed)}에 코드를 직접 지정했습니다. 표마다 코드가 달라 추측한 코드면 자료가 있어도"
                    " 값 없음이 올 수 있으니, 지정한 축을 모두 ALL(전부)로 바꿔 한 번 더 부른 뒤 응답 행의 코드·이름 열로 원하는 행을"
                    " 고르세요. 항목처럼 메타 응답의 코드를 직접 넣은 다른 인자도 맞는 코드가 아니면 같으니 같은 방식으로 전부를 뜻하는"
                    " 값으로 바꿔 보세요. 그래도 값 없음이면 그 표의 그 기간에 자료가 없는 것입니다.",
            "set_params": {name: "ALL" for name in narrowed}}


def _page_size_advice(sent: dict[str, str] | None, text: str) -> str:
    """기관 문구가 쪽 크기 상한을 밝힌 경우만 줄이라고 안내한다."""
    if _PAGE_SIZE_TEXT.search(text):
        return " 기관 문구의 쪽 크기 상한과 명세의 대응 인자를 확인해 조정하세요."
    return ""


def _page_constraint(result: Any, operation: OperationInfo | None) -> tuple[str, int | None] | None:
    """명시 쪽 상한과 유일한 size 역할을 묶는다. 숫자가 모호하면 교정하지 않는다."""
    text = str(result.error or "")
    if re.search(r"일일|하루|daily|초당|분당|per[_\s]+(?:second|minute)", text, re.I):
        return None
    sizes = [row["name"] for row in operation.params
             if (row.get("semantic") or {}).get("kind") == "paging"
             and row["semantic"].get("role") == "size"] if operation else []
    names = sizes or ["numOfRows", "pageSize", "perPage", "pageUnit"]
    subject = r"(?:PAGE\s+MAX\s+COUNT|쪽당\s*(?:결과\s*)?(?:개수|건수)|페이지당\s*(?:결과\s*)?(?:개수|건수))"
    named = "|".join(re.escape(name) for name in names)
    pattern = re.compile(rf"(?:{subject}\s*[:=：]?\s*|(?:{named})(?![A-Za-z0-9_]).{{0,25}}?(?:최대|이하|max(?:imum)?|limit)\s*[:=：]?\s*)(\d+)", re.I)
    matches = list(pattern.finditer(text))
    if not matches:
        return None
    caps = {int(match[1]) for match in matches}
    ambiguous = any(re.match(r"(?:[.eE]\d|\s*(?:or|to|and|~|-|,|또는|및)\s*\d)", text[match.end():], re.I)
                    for match in matches)
    cap = next(iter(caps)) if len(caps) == 1 and not ambiguous else None
    if cap is not None and cap <= 0:
        cap = None
    return (sizes[0] if len(sizes) == 1 else "", cap)


def _format_note(summary: dict[str, Any]) -> str:
    """보낸 기간 값이 명세 형식과 다를 때의 안내. 기관 탓이 아니라 요청 탓이다."""
    items = [
        f"{row['param']}={row['sent']}(명세 형식 {row['expected']}" + (f", 예 {row['example']}" if row.get("example") else "") + ")"
        for row in summary.get("format_mismatch") or []
    ]
    if not items:
        return ""
    return (f"보낸 값의 형식이 명세와 다릅니다: {'; '.join(items)}. 이 결과는 제공기관 문제가 아니라 요청 형식 때문일 수"
            " 있으니 그 형식으로 고쳐 다시 부르세요.")


def _standard_filters(service_id: str, sent: dict[str, str] | None) -> bool:
    """표준데이터 문서에 값을 거르는 인자(쪽·형식 인자 말고)를 보냈는가."""
    from .publicapi.spec import is_control_param

    return doc_type_of(service_id) == "standard" and any(
        str(value).strip() and not is_control_param(name) for name, value in (sent or {}).items()
    )


def diagnose(result: Any, sent: dict[str, str] | None = None, *,
             operation: OperationInfo | None = None) -> dict[str, str] | None:
    """실패나 빈 결과의 원인과 다음 할 일. 성공해 행이 있으면 None이다. ``sent``는 보낸 인자다.

    0건인데 보낸 지역 이름이 개편 전 이름이면(광주광역시) 지금 이름으로 다시 부르라고 덧붙인다.
    """
    from .regions import by_code, districts, lookup_region, renamed, sido_by_name, sido_short_name

    from .publicapi.spec import is_control_param

    if result.ok and (result.summary or {}).get('sample_preview'):
        return {'cause': 'sample_preview', 'message': result.summary['note'],
                'next': '전체 건수·쪽 조회에는 이 기관이 발급한 키를 로컬 기관키 저장소에 등록해야 합니다.'}
    declared = (result.summary or {}).get('failure_cause')
    if declared in {'agency_key', 'request', 'retired', 'page_size', 'limit'}:
        hints = {'agency_key': '기관키가 무효입니다. 해당 기관에서 키 상태를 확인하세요.',
                 'request': '명세의 필수 인자와 보낸 값을 확인하세요.',
                 'retired': '기관이 서비스를 찾지 못했습니다. 명세·제공 상태를 확인하세요.',
                 'page_size': '명세의 쪽 크기 상한 이하로 줄여 다시 조회하세요.',
                 'limit': '기관 일일 호출 한도입니다. 오늘 추가 조회를 멈추고 다음 날 확인하세요.'}
        return {'cause': declared, 'message': result.error, 'next': hints[declared]}
    if (result.summary or {}).get("seoul_openapi") and not result.ok:
        from .publicapi.seoul import next_step
        cause = result.summary.get("failure_cause", "provider")
        return {"cause":cause, "message":result.error,
                "next":next_step(cause, missing_key=bool(result.summary.get("seoul_key_missing")))}
    found = _diagnose(result, sent, operation=operation)
    if not result.ok and (result.summary or {}).get("failure_cause") == "empty_file":
        info = operation.file_info if operation else {}
        if info.get("delivery") == "agency":
            from .publicapi.seoul import dataset_id, enabled
            if enabled() and dataset_id(result.service_id, {"file_info":info}):
                return {"cause":"agency_download", "message":"포털 사본이 없는 서울 기관 문서입니다.",
                        "next":"list_operations에서 서울 연산을 확인한 뒤 call_public_api로 조회하세요."}
            url = info.get("agency_url")
            return {"cause": "agency_download", "message": "포털에 파일이 없고 제공기관 사이트에서 내려받는 문서입니다.",
                    "next": f"제공기관 사이트에서 파일 제공 여부를 확인하고 내려받으세요: {url}" if url else
                            "문서 화면에서 제공기관 사이트 주소를 확인하고 내려받으세요."}
        return {"cause": "empty_file", "message": "포털이 빈 파일을 돌려줌(0바이트).",
                "next": "문서 화면에서 파일 제공 여부를 확인하세요. 자료가 0건이라는 뜻이 아닙니다."}
    if not result.ok and REGISTRATION_ERROR not in str(result.error or ""):
        constraint = _page_constraint(result, operation)
        if constraint:
            name, cap = constraint
            scope = (f"{name or '쪽 크기(대응 인자는 명세 확인)'}을(를) {cap} 이하로" if cap
                     else "명세의 쪽 크기 역할과 상한을 확인해")
            found = {"cause": "page_size", "next": f"기관이 쪽당 결과 개수 상한을 밝혔습니다. {scope} 조정하세요."
                     " 이어 받는 중이면 쪽 크기와 쪽 번호의 자료 위치를 함께 확인하세요."}
    if not result.ok and operation:
        message = str(result.error or "")
        missing_optional = [row["name"] for row in operation.params
                            if row.get("required") is False and not str((sent or {}).get(row["name"], "")).strip()
                            and not is_control_param(row["name"])]
        mentioned = [row["name"] for row in operation.params
                     if re.search(rf"(?<!\w){re.escape(row['name'])}(?!\w)", message)]
        if (missing_optional and _REQUIRED_INPUT_TEXT.search(message)
                and (not mentioned or set(mentioned) & set(missing_optional))):
            named = [name for name in missing_optional if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", message)]
            scope = "·".join(named or missing_optional)
            found = {"cause": "request", "next": f"기관은 필수 입력 누락으로 거절했지만 저장 명세에는 {scope}이(가) 선택입니다."
                     + (" 명세와 실제 요구의 불일치입니다." if named else " 명세와 실제 요구의 불일치 가능성이 있습니다.")
                     + " 기관 문구의 대상 인자·조건부 필수·짝 입력을 확인하세요. 선택 인자 제거는 시험일 뿐 성공을 보장하지 않습니다."}
    if not result.ok and operation:
        found = _axis_gap(result, sent, operation, found)
    # no_match는 기관이 그 지역 이름으로 행을 줬고 로컬 match만 0건인 경우다. 지역 표기를 의심할 근거가 없다.
    if found and found.get("cause") in ("empty", "no_data"):
        notes = []
        regions = {row["param"]: row for row in (result.summary or {}).get("region_params") or []}
        for name, value in (sent or {}).items():
            hits = renamed(str(value))
            if len(hits) > 1:
                names = "·".join(region.full_name for _former, region in hits)
                notes.append(f" 보낸 {name}={value}은(는) {hits[0][0].valid_until}까지 쓰던 이름이고 지금은 {names}로 나뉘었습니다."
                             " 한 이름만으로는 옛 지역 전체가 아니니 이름마다 따로 부르세요(기관이 옛 이름으로 저장했다면 옛 이름이 맞습니다).")
            elif hits:
                former, region = hits[0]
                notes.append(f" 보낸 {name}={value}은(는) {former.valid_until}까지 쓰던 이름입니다. 지금 이름 {region.full_name}로"
                             " 다시 부르세요(기관이 옛 이름으로 저장했다면 옛 이름이 맞습니다).")
            elif (sido := sido_by_name(str(value))) and sido_short_name(sido) != sido.full_name:
                # 함께 보낸 조건도 확인하되, 약칭 권유에는 명세 근거가 있어야 한다.
                others = [other for other, given in (sent or {}).items()
                          if other != name and str(given).strip() and not is_control_param(other)
                          and not lookup_region(str(given), limit=1)]
                # 명세가 선택 인자라고 밝힌 것만 빼서 대조한다. 필수·명세 미확인 인자는 값을 확인한다.
                params = {row["name"]: row for row in operation.params} if operation else {}
                optional = [other for other in others if params.get(other, {}).get("required") is False]
                required = [other for other in others if params.get(other, {}).get("required") is True]
                unknown = [other for other in others if other not in optional and other not in required]
                if optional:
                    notes.append(f" 지역 말고 함께 보낸 {'·'.join(optional)}은(는) 명세상 선택이므로 그 인자를 빼고 대조 시험을 해 볼 수 있습니다."
                                 " 실제로는 조건부 필수·짝 입력일 수 있어 성공을 보장하지 않으며, 필수 오류가 오면 명세와 실제 요구의 불일치로 알리세요.")
                if required:
                    notes.append(f" 함께 보낸 {'·'.join(required)}은(는) 필수 인자이므로 생략하지 말고 명세의 예시값·형식·허용 범위를 확인하세요.")
                if unknown:
                    notes.append(f" 함께 보낸 {'·'.join(unknown)}도 0건의 원인일 수 있으니 명세의 필수 여부·값 형식·범위를 확인하세요.")
                if regions.get(name, {}).get("form") == "short":
                    notes.append(f" 명세가 {name}을(를) 지역 약칭으로 받으므로 약칭({sido_short_name(sido)})을 확인하세요.")
            elif (regions.get(name, {}).get("code_system") == "sigungu5"
                  and (city := by_code(str(value))) and districts(city)):
                codes = "·".join(district.lawd_cd for district in districts(city))
                notes.append(f" 보낸 {name}={value}은(는) 일반구가 있는 {city.full_name} 코드이고 명세는 시군구 5자리"
                             f" 체계입니다. 구 코드({codes})가 조회 대상인지 명세·실제 행 표기로 확인하세요.")
        if notes:
            found = {**found, "next": found["next"] + "".join(notes)}
    if operation:
        found = _axis_narrowed(sent, operation, found)
    omitted = (result.summary or {}).get("send_without")
    refused = (not result.ok and ((result.summary or {}).get("provider_result") or (result.status or 0) >= 400)
               or any(not row.get("ok") and (row.get("diagnosis") or {}).get("provider_result")
                      for row in (result.summary or {}).get("periods") or []))
    if found and omitted and refused and (result.summary or {}).get("provider_requests"):
        found = {**found, "next": f"명세가 필수로 적은 인자 {', '.join(omitted)}을(를) send_without으로 비워 보냈고"
                 f" 기관이 거절했습니다. {found['next']}"}
    return found


# 기관 문구가 밝힌 조회 기간 상한(「최대 조회 기간은 오늘 기준으로 3일 전까지」). 일 단위만 그 자리에서 고친다.
_PERIOD_LIMIT_DAYS = re.compile(r"(\d+)\s*일")
_YMD_VALUE = re.compile(r"^\d{8}$")


def retry_plan(result: Any, sent: dict[str, str], *, operation: OperationInfo | None = None) -> tuple[dict[str, str], dict[str, str]] | None:
    """진단이 그 자리에서 고칠 수 있는 요청 문제를 말하면 고친 인자와 알림을 낸다. 아니면 None이다.

    고치는 것은 셋뿐이고 한 번만 다시 부른다. 기관 문구가 쪽 크기 상한을 밝혔을 때 그 값으로, 기관 문구가 일 단위
    조회 기간 상한을 밝혔을 때 시작일을 그 안으로, 0건인데 보낸 지역 이름이 개편 전 이름일 때 지금 이름으로.
    모델이 진단을 읽고 같은 호출을 한 번 더 하는 왕복을 줄인다. 무엇을 바꿨는지는 summary.retried로 알린다.
    """
    from .regions import renamed

    # 로컬 문서 파서는 GET 재시도로 고쳐지지 않는다. 완료 쪽·범위 안내를 따른다.
    if (result.summary or {}).get("document"):
        return None
    # 활용신청이 필요한 키는 쪽 크기를 줄여도 쓸 수 없다.
    if REGISTRATION_ERROR in (result.error or ""):
        return None
    found = diagnose(result, sent, operation=operation)
    if not found:
        return None
    cause = found.get("cause")
    constraint = _page_constraint(result, operation)
    if not result.ok and cause == "page_size" and constraint:
        name, cap = constraint
        value = str(sent.get(name, ""))
        summary = result.summary or {}
        page = str(sent.get(operation.paging.page, "1")) if operation else "1"
        if (name and cap and value.isdigit() and int(value) > cap and page == "1"
                and not summary.get("pages") and summary.get("attempted_pages", 1) <= 1
                and not summary.get("scanned_rows") and not (operation and operation.paging.range)):
            return ({**sent, name: str(cap)},
                    {"cause": "page_size", "param": name, "sent": value, "retried": str(cap)})
    if cause == "period_limit":
        text = f"{result.error or ''} {json.dumps((result.summary or {}).get('provider_result') or {}, ensure_ascii=False)}"
        span = _PERIOD_LIMIT_DAYS.search(text)
        dates = sorted(((name, str(value)) for name, value in sent.items() if _YMD_VALUE.match(str(value))),
                       key=lambda item: item[1])
        if span and len(dates) == 2:
            (start_name, start), (_end_name, end) = dates
            try:
                anchor = datetime.now(KST).date() if "오늘" in text else datetime.strptime(end, "%Y%m%d").date()
            except ValueError:
                return None
            floor = (anchor - timedelta(days=int(span.group(1)))).strftime("%Y%m%d")
            if start < floor <= end:
                return ({**sent, start_name: floor},
                        {"cause": "period_limit", "param": start_name, "sent": start, "retried": floor,
                         "note": f"기관이 조회 기간을 제한해 {start_name}를 {start}에서 {floor}로 줄였습니다. {floor}보다 앞 기간은"
                                 " 이 API로 답할 수 없습니다."})
    if cause in ("empty", "no_data"):
        for name, value in sent.items():
            hits = renamed(str(value))
            # 여럿으로 나뉜 옛 지역은 하나로 바꿔 부르면 범위가 줄어든다. 진단만 내고 다시 부르지 않는다.
            if len(hits) == 1:
                _former, region = hits[0]
                return ({**sent, name: region.full_name},
                        {"cause": "renamed_region", "param": name, "sent": str(value), "retried": region.full_name})
    if cause == "timeout":
        return dict(sent), {"cause": "timeout", "note": "읽기 전용 GET의 일시 시간초과를 같은 조건으로 한 번 재시도했습니다.",
                            "first_error": str(result.error or ""), "first_status": result.status}
    return None


def _close_fields(unknown: list[str], actual: list[str]) -> str:
    """대소문자·앞뒤 공백만 다른 유일한 실제 이름만 안내한다."""
    pairs = []
    for name in unknown:
        same = [field for field in actual if field.strip().casefold() == name.strip().casefold()]
        if len(same) == 1:
            pairs.append(f"{name} → {same[0]}")
    return f" 대소문자·앞뒤 공백만 다른 실제 이름: {', '.join(pairs)}." if pairs else ""


def _with_summary(result: Any, summary: dict[str, Any]) -> Any:
    """요약만 바꾼 결과 사본(조회 결과 dataclass와 테스트의 단순 객체 모두)."""
    try:
        return replace(result, summary=summary)
    except TypeError:
        clone = copy.copy(result)
        clone.summary = summary
        return clone


def _diagnose(result: Any, sent: dict[str, str] | None = None, *,
              operation: OperationInfo | None = None) -> dict[str, str] | None:
    summary = result.summary or {}
    mismatch = _format_note(summary)
    if not result.ok and (summary.get("document") or {}).get("status") == "size_limit":
        return {"cause": "too_large", "message": result.error,
                "next": "문서 화면(page_url)에서 파일을 내려받아 확인하세요."}
    if not result.ok and (status := (summary.get("document") or {}).get("status")):
        if (summary["document"].get("progress") is not None):
            return {"cause": summary.get("failure_cause") or "parse", "message": result.error,
                    "next": "PDF 범위 읽기의 완료·실패·미처리 쪽을 summary.document.progress에서 확인하세요. "
                            "전체 작업을 반복하지 말고 같은 범위로 진행을 확인하거나 summary.document.resume 인자로 "
                            "call_public_api를 이어 부르세요. 실패 쪽 재시도는 retry_failed=true로 명시합니다. "
                            "text_offset·match만으로 파싱 범위는 줄어들지 않습니다."}
        if status == "unsupported_zip":
            alternative = (" 같은 문서는 query_file_data로 표를 조회할 수 있습니다"
                           "(public에서는 이미 준비된 표만 조회하며 없으면 그 상태를 알립니다)."
                           if is_file_data(result.service_id) else "")
            return {"cause": "unsupported_zip", "message": result.error,
                    "next": "일반 ZIP의 본문 읽기는 지원하지 않습니다." + alternative
                            + " 문서 화면(page_url)에서 파일을 내려받아 확인할 수도 있습니다."}
        return {"cause": summary.get("failure_cause") or "parse", "message": result.error,
                "next": f"문서 본문을 읽지 못했습니다(상태: {status}). 문서 화면(page_url)에서 파일을 내려받아 확인하세요."}
    if result.ok:
        if summary.get("row_structure"):
            return {"cause": "provider", "next": summary.get("note") or
                    "기관이 전체 건수를 알렸지만 행 구조를 읽지 못했습니다. 응답 구조와 명세 경로를 확인하세요."}
        if summary.get("empty_page") or (summary.get("scan_diagnosis") or {}).get("cause") == "empty_page":
            return {"cause": "empty_page", "next": (summary.get("scan_diagnosis") or {}).get("next") or summary["note"]}
        if (summary.get("scan_diagnosis") or {}).get("cause") == "repeated_page":
            return {"cause": "partial_scan", "next": summary["scan_diagnosis"]["next"]}
        if (summary.get("period_counts") or {}).get("failed") or summary.get("scan_diagnosis"):
            scan = summary.get("scan_diagnosis") or {}
            resume = str(scan.get("next") or scan.get("message") or "")
            if not resume:
                resume = " ".join(f"{entry['period']}: {entry['diagnosis']['next']}" for entry in summary.get("periods") or []
                                  if (entry.get("diagnosis") or {}).get("next"))
            return {"cause": "partial_failure", "next": "일부 기간·쪽에서 자료를 받지 못했습니다. 기간별 diagnosis와"
                    " stopped를 확인하고 성공한 범위만 답하세요. " + resume}
        if summary.get("stopped") and summary.get("periods"):
            return {"cause": "partial_scan", "next": "일부 기간을 조회하지 못했습니다. stopped에 적힌 범위부터 확인하세요."}
        match_names = set((summary.get("selection") or {}).get("match") or {})
        unknown = list(summary.get("unknown_fields") or [])
        declared = [name for name in unknown if operation and name in operation.response_fields]
        spec_note = f" 명세에는 있지만 이번 응답에는 없는 필드: {', '.join(declared)}." if declared else ""
        # fields에만 없는 열은 그 열이 빈 칸으로 나올 뿐이다. match가 실제 열로 비교됐으면 0건 판정은 그대로 믿는다.
        if summary.get("unknown_fields") and not set(summary["unknown_fields"]) & match_names and summary.get("rows") == 0:
            missing = ", ".join(summary["unknown_fields"])
            found = _diagnose(_with_summary(result, {key: value for key, value in summary.items()
                                                     if key != "unknown_fields"}), sent, operation=operation)
            if found:
                actual = ", ".join(summary.get("response_fields") or [])
                actual_note = f" 응답의 필드: {actual}." if actual else ""
                found = {**found, "next": f"{found['next']} (fields의 {missing}은 응답에 없는 열이라 빈 칸입니다.)"
                         + spec_note + _close_fields(unknown, list(summary.get("response_fields") or [])) + actual_note}
            return found
        if summary.get("unknown_fields"):
            fields = ", ".join(summary["unknown_fields"])
            unknown_match = [name for name in unknown if name in match_names]
            projection_names = (summary.get("selection") or {}).get("fields") or []
            unknown_projection = [name for name in unknown if name in projection_names]
            tail = ""
            if unknown_match:
                tail += (f" match의 {', '.join(unknown_match)} 거르기 조건은 확인되지 않았습니다(응답에 열 없음)."
                         " 반환 행을 그 조건의 검증 결과로 해석하지 마세요.")
            if summary.get("rows") == 0:
                tail += " 이 상태의 0건은 자료가 없다는 뜻이 아닙니다."
            elif unknown_projection:
                if set(projection_names) <= set(unknown_projection):
                    tail += (f" 기관에서 {summary.get('scanned_rows')}행을 받았고 선택 결과는 {summary['rows']}행이지만"
                             " 요청한 표시 열이 모두 없어 표시할 열이 없습니다."
                             " fields를 빼거나 실제 열 이름으로 고쳐 같은 호출을 다시 읽으세요.")
                else:
                    tail += f" fields의 {', '.join(unknown_projection)} 열은 rows에서 뺐습니다."
            close = _close_fields(list(summary["unknown_fields"]), list(summary.get("response_fields") or []))
            actual = ", ".join(summary.get("response_fields") or [])
            actual = f" 응답의 필드: {actual}." if actual else ""
            nested = "; ".join(f"{name} → {', '.join(paths)}" for name, paths in (summary.get("nested_candidates") or {}).items())
            if nested:
                actual += (f" 행 안에 같은 이름의 중첩 필드가 있습니다({nested}). 그 값을 보려면 fields에 부모 이름(점·대괄호 앞)을"
                           " 주세요.")
            return {"cause": "request", "next": f"응답에 그 필드가 없습니다: {fields}.{spec_note}{close}{actual}"
                    f" 필드 뜻과 명세·이번 응답을 확인하세요.{tail}"}
        if (summary.get("document") or {}).get("progress") and summary["document"].get("partial"):
            return {"cause": "partial_document", "next": summary["document"].get("range_note", "")
                    + " 이번 범위에 없는 글이 미처리 쪽에 있을 수 있으므로 문서 전체에 없다고 답하지 마세요."}
        if summary.get("rows") == 0 and not any((row or {}).get("rows") for row in summary.get("periods") or []):
            scanned = summary.get("scanned_rows")
            if summary.get("past_last_page"):
                # 기관이 NODATA로 답해도 원인은 쪽 번호다. 자료가 없다고 답하면 틀린다.
                return {"cause": "past_last_page", "next": f"{summary.get('note', '')} 이 0건은 그 조건의 자료가 없다는"
                        " 뜻이 아닙니다.".strip()}
            if mismatch:
                return {"cause": "request", "next": mismatch}
            if summary.get("periods"):
                # 기간 나눠 부르기에서 실패·중단 없이 모든 기간이 0건이다(위에서 실패 기간을 먼저 걸렀다). 합친 미리보기가
                # 비었다고 기관이 빈 봉투를 준 것이 아니다.
                periods = summary["periods"]
                filtered = [entry for entry in periods if int(entry.get("scanned_rows") or 0) > 0]
                if not filtered:
                    return {"cause": "empty", "next": f"조회한 {len(periods)}개 기간 모두 기관이 정상 응답으로 0건을"
                            " 줬습니다. 그 기간·조건의 자료가 없다고 답하되, 지역 코드·조건 값이 명세 형식과 맞는지 함께 밝히세요."}
                received = sum(int(entry.get("scanned_rows") or 0) for entry in filtered)
                # 기관은 행을 줬고 match가 모두 걸렀다. 기관이 0건이라고 말하면 틀린다.
                return {"cause": "no_match", "next": f"{len(periods)}개 기간 중 {len(filtered)}개 기간에서 기관이 {received}행을"
                        f" 줬지만 match 조건에 맞는 행이 없었습니다(나머지 {len(periods) - len(filtered)}개 기간은 기관이 0건)."
                        " match 표기(* 일치·| 대안·날짜 형식)가 observed_values의 실제 값과 맞는지 확인하세요."}
            standard = _standard_filters(result.service_id, sent)
            if summary.get("provider_result"):
                # 정상 응답에 남은 기관 결과코드는 자료 없음(NODATA)뿐이다. 다른 비정상 코드는 실패로 끝난다.
                hint = STANDARD_EXACT_HINT if standard else NO_DATA_HINT
                if sent and "keyword" in sent and "searchType" in sent:
                    hint = ("이번 검색 조건의 자료가 없다는 응답입니다. 전체 주제의 자료 부재를 뜻하지 않습니다."
                            " 명세의 검색구분이 제목·내용을 지원하면 내용 검색으로 바꾸고, 핵심 주제어를 짧게 나누어"
                            " 다시 찾으세요. 목록의 실제 식별자로 본문을 확인하세요.")
                if sent and any(name.lower() in {"faqno", "servid", "serviceid", "hpid"} for name in sent):
                    hint += " 목록에서 받은 식별자·구분값을 그대로 썼는데 상세만 없으면 목록·상세 불일치로 기록하고 다른 목록 항목을 확인하세요. HTTP 성공을 본문 확보로 세지 마세요."
                return {"cause": "no_data", "next": hint}
            if summary.get("partial_file"):
                rest = (" query_file_data로 기존 표를 전량 기준으로 거를 수 있습니다. 표가 없으면"
                        " 저장 명세의 포털 주소에 있는 지원 형식(CSV·TSV·xlsx와 그 ZIP 묶음)의 허용된 준비를"
                        " 한도 안에서 시도합니다."
                        if is_file_data(result.service_id) else
                        " 이 유형은 로컬 표가 없어 이 서버로 뒤쪽 행을 읽을 길이 없습니다. 문서 화면에서 파일을"
                        " 받거나 같은 자료의 오픈API를 쓰라고 알리세요.")
                return {"cause": "partial_file", "next": f"파일 앞부분 {scanned}행만 읽었고 그 안에 맞는 행이 없습니다. "
                        + summary.get("file_count_note", "") + " "
                        " 나머지 부분에 있을 수 있으므로 없다고 답하지 말고, 파일 전체를 보지 못했다고 알리세요." + rest}
            if summary.get("unscanned_rows"):
                return {"cause": "partial_scan", "next": f"아직 보지 못한 {summary['unscanned_rows']}행이 있어 0건이라고"
                        " 말할 수 없습니다. note대로 쪽 인자를 이어 부르거나 거르는 조건을 좁히세요."}
            if summary.get("more_possible"):
                return {"cause": "partial_scan", "next": "받은 쪽이 가득 찼고 전체 건수를 알리지 않는 API라 뒤쪽에 행이 더"
                        " 있을 수 있습니다. 0건이라고 말하지 말고 note대로 다음 쪽을 부르거나 max_pages를 늘리세요."}
            if (summary.get("selection") or {}).get("match") and scanned:
                # 받은 행을 모두 보고 조건에 맞는 것이 없었다. 다시 부를 일이 아니라 그 자체가 답이다.
                seen = "; ".join(f"{name}: {', '.join(values)}" for name, values in
                                 (summary.get("observed_values") or {}).items())
                seen = f" match 열에서 본 값(최대 5개) {seen}." if seen else ""
                return {"cause": "no_match", "next": f"받은 {scanned}행을 모두 걸렀지만 조건에 맞는 행이 없습니다.{seen}"
                        " 조건 표기(* 일치·날짜 형식)가 본 값과 맞는지 확인하고, 맞으면 해당 자료가 없다고 답하세요."}
            if standard:
                return {"cause": "empty", "next": STANDARD_EXACT_HINT}
            # 건수(total_count)도 없는 빈 응답이면 쪽 크기 상한을 넘었을 수 있다(보낸 값이 100을 넘었을 때만).
            advice = "" if summary.get("total_count") not in (None, "") else _page_size_advice(sent, "")
            if str(getattr(result, "preview", "") or "").strip() in ("{}", "[]"):
                # 봉투(결과 코드·건수)조차 없는 빈 본문은 0건 응답이 아니라 요청을 받지 못한 것이다.
                return {"cause": "empty_body", "next": EMPTY_BODY_HINT + advice}
            return {"cause": "empty", "next": EMPTY_HINT + advice}
        return None
    if summary.get("agency_key_refused"):
        return {"cause": "agency_key", "next": AGENCY_KEY_REFUSED}
    text = f"{result.error or ''} {result.preview or ''}"
    found = next(((cause, hint) for cause, needles, hint in _CAUSES if any(needle in text for needle in needles)), None)
    if found is None and summary.get("provider_result"):
        found = ("provider", "기관이 비정상 결과코드를 돌려줬습니다. 원래 코드·문구와 요청 조건을 확인하고, 명세의 예 값으로도"
                 " 같으면 제공기관에 문의하세요.")
    cause, hint = found or ("unknown", "받은 오류 문구를 그대로 알리고, 예 값으로 한 번 다시 불러 원인을 가르세요.")
    if mismatch and cause in ("request", "provider", "unknown"):
        return {"cause": "request", "next": mismatch}
    if cause in ("request", "provider", "timeout", "unknown"):
        hint += _page_size_advice(sent, result.error or "")
    return {"cause": cause, "next": hint}


KST = timezone(timedelta(hours=9))
