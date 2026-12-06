"""의미 판단 내부 부품: 요청인자와 지역 코드 체계."""
from __future__ import annotations

import re
from typing import Any

from .semantics_periods import (
    _BIRTH,
    _CODE_SUFFIX,
    _COND_FIELD,
    _DESC_DATE_HINT,
    _DESC_DAY_WORDS,
    _DESC_FORMAT,
    _DESC_HHMM,
    _DESC_ISSUED,
    _DESC_MONTH_ONLY,
    _DESC_RELATIVE,
    _DESC_RELATIVE_DAY,
    _DESC_TIME_OF_DAY,
    _DESC_YEAR_WORD,
    _ISSUE_NAMES,
    _MONTH_ONLY_EXAMPLE,
    _NAME_DATE_HINT,
    _PERIOD_NAMES,
    _code_table_value,
    _description_side,
    _description_example,
    _explicit_format,
    _name_side,
    _period_side,
    example_period,
)
from .semantics_values import (
    _PAGING_NAMES,
    _text,
    is_key_param,
    normalize,
    paging_role,
    short_paging_role,
    parse_enum,
)


# 이름만으로 응답 형식 자리라고 볼 수 있는 것. type·format은 설명이나 예시가 xml/json을 말할 때만 본다.
_FORMAT_NAMES = frozenset({"type", "resulttype", "returntype", "datatype", "resultformat", "format", "resptype", "returnformat"})
_FORMAT_STRONG = frozenset({"type", "resulttype", "returntype", "datatype", "resultformat", "returnformat"})
_FORMAT_VALUES = re.compile(r"\b(xml|json)\b", re.I)

# ── 지역 ────────────────────────────────────────────────────────────────────

_REGION_CODE_NAMES = {
    "lawdcd": "sigungu5", "sigungucd": "sigungu5", "sigungucode": "sigungu5", "sggcd": "sigungu5",
    "signgucd": "sigungu5", "signgucode": "sigungu5", "siguncd": "sigungu5", "sggcode": "sigungu5",
    "bjdcd": "bjd10", "bjdcode": "bjd10", "stdgcd": "bjd10", "ldcode": "bjd10", "legaldongcode": "bjd10",
    "bjdongcd": "bjdong5", "lawdongcd": "bjd10",
    "sidocd": "sido", "sidocode": "sido", "ctprvncd": "sido", "ctpvcd": "sido", "areacode": "", "areano": "",
    # 행정기관 코드는 법정동 코드와 같은 자릿수여도 다른 체계다.
    "admmcd": "agency", "mvinadmmcd": "agency", "mvtadmmcd": "agency",
    # 국민연금·관광공사의 법정동 주소 코드. 시도는 2자리, 시군구는 문서마다 5자리 또는 뒤 3자리다.
    "ldongregncd": "sido", "ldongsigngucd": "sigungu5", "ldongaddrmgpldgcd": "sido", "ldongaddrmgplsggucd": "sigungu5",
}
# 코드도 이름도 받는 인자 이름(sido·gugun). 예 값이 숫자이거나 설명이 코드라고 할 때만 코드로 본다.
_CODE_OR_NAME = {"sido": "sido", "gugun": "sigungu5"}
_REGION_NAME_NAMES = {
    "sidonm": "sido", "sidoname": "sido", "ctprvnnm": "sido", "ctpvnm": "sido", "sido": "sido",
    "sigungunm": "sigungu", "sggnm": "sigungu", "signgunm": "sigungu", "sigunnm": "sigungu",
    "sigungu": "sigungu", "gugun": "sigungu", "gugunnm": "sigungu", "umdnm": "emd", "emdnm": "emd", "dongnm": "emd",
    # 파일데이터 컬럼 표의 한글 열 이름(행정 단위 이름 그 자체). 수량 도메인 메타데이터보다 앞선다.
    "시도": "sido", "시도명": "sido", "광역시도": "sido", "시군구": "sigungu", "시군구명": "sigungu",
    "읍면동": "emd", "읍면동명": "emd",
}
_GRID_NAMES = frozenset({"nx", "ny"})
_LATLON_NAMES = frozenset({
    "lat", "lon", "lng", "latitude", "longitude", "mapx", "mapy", "xpos", "ypos", "wgs84lat", "wgs84lon",
    "gpslati", "gpslong", "la", "lo",
})
_DESC_SIGUNGU5 = re.compile(r"(법정동\s*코드|행정\s*코드|지역\s*코드).{0,20}(앞|상위)\s*5\s*자리|시군구\s*코드\s*\(?\s*5\s*자리")
_DESC_BJD10 = re.compile(r"법정동\s*코드\s*\(?\s*10\s*자리|10\s*자리\s*법정동")
_DESC_REGION_CODE = re.compile(r"(법정동|시군구|시도|지역|행정\s*구역|행정\s*동|행정\s*기관|읍면동|(?<![가-힣])(?:동|리|읍|면))(의)?\s*(코드|정보\s*\d+\s*자리)")
_DESC_SYSTEM_WORDS = (("시군구", "sigungu5"), ("법정동", "bjd10"), ("행정기관", "agency"), ("행정동", "agency"), ("시도", "sido"))
_DESC_ADMIN_CODE = re.compile(r"행정\s*(?:기관|동)(?:의)?\s*코드")
_DESC_EMD_LEVEL = re.compile(r"읍\s*면\s*동|행정\s*동|(?<![가-힣])(?:동|리|읍|면)(?![가-힣])")
# 설명이 밝힌 자릿수(「시도 정보 2자리」)와 나열한 코드 값(「강남구 680 강동구 740」)은 예 값과 같은 근거다.
_DESC_DIGITS = re.compile(r"(?<!\d)(\d{1,2})\s*자리")
_DESC_LISTED_CODE = re.compile(r"[가-힣](?:시|도|구|군)\s*(\d{2,10})(?!\d|\s*자리)")
_DIGIT_SYSTEMS = {2: "sido", 5: "sigungu5", 8: "hjd8", 10: "bjd10"}
# 행정표준기관코드(7자리)는 지역 코드 체계가 아니라 기관 코드다. lookup_region이 만들 수 없다.
_DESC_ORG_CODE = re.compile(r"행정\s*표준\s*기관\s*코드")
_DESC_REGION_NAME = re.compile(
    r"(시도|시군구|구시군|구군|읍면동|법정동|행정동|지역)\s*(명|이름)|^\s*(시도|시군구|읍면동)\s*$"
    r"|(?:주소|지역)\s*\(\s*(시도|시군구|읍면동)\s*\)"
)
_DESC_GRID = re.compile(r"(예보\s*지점|격자)\s*[XY]?\s*(좌표)?", re.I)
# WGS84만 적힌 좌표계(srs)·범위 상자(bbox)는 한 점의 위경도가 아니다.
_DESC_LATLON = re.compile(r"(위도|경도)")
_DESC_NOT_POINT = re.compile(r"좌표\s*계|좌표\s*체계|bounding|bbox|바운더리", re.I)
# 표준데이터·기관이 저장한 기관 이름(제공기관·관리기관)과 기관 코드. 값이 저장된 표기와 같아야 걸린다.
_INSTITUTION_NAMES = frozenset({"insttnm", "institutionnm", "insttcode", "institutioncode"})
# 건축물대장 번·지는 앞을 0으로 채운 4자리다(1이 아니라 0001).
_LOT_NAMES = frozenset({"bun", "ji"})


def _region_code_system(example: str) -> str:
    """예 값의 자릿수로 정한 코드 체계. 숫자인데 어느 체계에도 맞지 않으면 기관 자체 코드(agency)다."""
    digits = example.strip()
    if not digits.isdigit():
        return ""
    return _DIGIT_SYSTEMS.get(len(digits), "agency")


def _listed_digits(description: str) -> int:
    """설명이 나열한 코드 값(강남구 680 강동구 740)이나 밝힌 자릿수(2자리)가 하나로 모일 때 그 자릿수."""
    listed = {len(code) for code in _DESC_LISTED_CODE.findall(description)}
    if len(listed) == 1:
        return listed.pop()
    stated = {int(size) for size in _DESC_DIGITS.findall(description)}
    return stated.pop() if len(stated) == 1 else 0


def _sido_pair(description: str, candidates: list[str]) -> tuple[str, bool]:
    """설명이 가리킨 시도 인자를 우선한다. 후보가 여럿이면 짐작하지 않는다."""
    referenced = [name for name in candidates if re.search(
        rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", description, re.I)]
    if referenced:
        return (referenced[0], True) if len(referenced) == 1 else ("", False)
    return (candidates[0], False) if len(candidates) == 1 else ("", False)


# 시도 약칭. 정식 이름(서울특별시) 대신 약칭만 받는 API가 있다. 예 값이 이 중 하나면 약칭 형식이다.
_SIDO_SHORT_NAMES = frozenset({
    "서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종", "경기", "강원",
    "충북", "충남", "전북", "전남", "경북", "경남", "제주", "전남광주",
})


def param_semantic(row: dict[str, Any]) -> dict[str, Any] | None:
    """요청인자 하나의 의미. 근거가 없으면 None."""
    name = _text(row, "name")
    condition_field = _COND_FIELD.search(name)
    normalized = normalize(condition_field.group(1) if condition_field else name)
    description = _text(row, "description")
    example = _text(row, "example") or _text(row, "default")
    if not normalized:
        return None

    if is_key_param(name):
        return {"kind": "key", "evidence": "name"}
    described_paging = short_paging_role(description)
    if normalized in _PAGING_NAMES or described_paging:
        found = paging_role(normalized, description) if normalized in _PAGING_NAMES else (described_paging, "description")
        semantic = {"kind": "paging", "evidence": "name" if normalized in _PAGING_NAMES else "description"}
        if found:
            semantic.update(role=found[0], role_evidence=found[1])
        return semantic
    if normalized in _FORMAT_NAMES:
        if _FORMAT_VALUES.search(example) or _FORMAT_VALUES.search(description):
            return {"kind": "format", "evidence": "example" if _FORMAT_VALUES.search(example) else "description"}
        if normalized in _FORMAT_STRONG and normalized != "type":
            return {"kind": "format", "evidence": "name"}

    # 기관 이름·기관 코드: 저장된 표기 그대로 거른다. 지역 체계(lookup_region)로 만들 수 없다.
    if normalized in _INSTITUTION_NAMES or _DESC_ORG_CODE.search(description):
        code = normalized.endswith(("code", "cd")) or bool(_DESC_ORG_CODE.search(description))
        semantic = {"kind": "institution", "form": "code" if code else "name",
                    "evidence": "name" if normalized in _INSTITUTION_NAMES else "description"}
        if _DESC_ORG_CODE.search(description):
            semantic["format"] = "7자리"
        return semantic

    # 지역 코드: 예시 값(없으면 설명이 나열한 값)의 자릿수가 코드 체계를 정한다. 이름·설명은 이것이 지역 코드라는 근거다.
    region_word = _DESC_REGION_CODE.search(description)
    named_system = _REGION_CODE_NAMES.get(normalized)
    if named_system is None and (example.isdigit() or region_word):
        named_system = _CODE_OR_NAME.get(normalized)
    if named_system == "bjdong5" and _DESC_BJD10.search(description):
        named_system = "bjd10"
    described = (
        "sigungu5" if _DESC_SIGUNGU5.search(description)
        else "bjd10" if _DESC_BJD10.search(description)
        else "" if not region_word
        # 「시도 행정구역 코드」처럼 체계 말이 코드 말 앞에 떨어져 있을 수 있다. 코드 말에 가장 가까운 것을 쓴다.
        else max(((at, system) for word, system in _DESC_SYSTEM_WORDS
                  if (at := description.rfind(word, 0, region_word.end())) >= 0), default=(-1, "unknown"))[1]
    )
    if named_system is not None or described:
        # 예 값이 가장 강한 근거다. 시군구라고 적혀 있어도 예 값이 320(시도 안 3자리)이면 5자리 코드가 아니다.
        from_example = _region_code_system(example)
        listed = 0 if from_example else _listed_digits(description)
        from_listed = _DIGIT_SYSTEMS.get(listed, "agency") if listed else ""
        confirmed = from_example or from_listed
        if named_system == "bjdong5" and confirmed == "sigungu5":
            # 시군구와 따로 받는 법정동 부분 코드다. 같은 5자리라도 시군구 코드가 아니다.
            confirmed = "bjdong5"
        guessed = named_system or (described if described != "unknown" else "")
        digits = len(example.strip()) if from_example else listed
        if confirmed == "agency" and digits == 3 and guessed == "sigungu5":
            # 시도 코드와 함께 받는 시군구 3자리(320 = 11320의 뒤 3자리)다.
            confirmed = "sigungu3"
        # CTPV_CD는 2자리 법정동 시도 코드와 7자리 기관 코드에 모두 쓰인다.
        # 자릿수 근거가 없으면 lookup_region의 2자리 코드를 약속하지 않는다.
        administrative = named_system == "agency" or bool(_DESC_ADMIN_CODE.search(description))
        system = "agency" if administrative else confirmed or ("agency" if normalized == "ctpvcd" else guessed)
        if system:
            evidence = ("name" if named_system == "agency" else "description") if administrative else (
                "example" if from_example else "listed" if from_listed else ("name" if named_system else "description"))
            semantic = {"kind": "region", "code_system": system, "evidence": evidence}
            if system not in ("sido", "sigungu5", "sigungu3") and (named_system == "bjdong5" or _DESC_EMD_LEVEL.search(description)):
                semantic["level"] = "emd"
            if system == "agency" and digits:
                semantic["format"] = f"{digits}자리"
            if system == "sigungu3":
                semantic.update({"source_code_system": "sigungu5", "code_slice": "last3"})
            return semantic
    level = _REGION_NAME_NAMES.get(normalized)
    if level or _DESC_REGION_NAME.search(description):
        if not example or not example.isdigit():
            found = level or next(
                (lvl for word, lvl in (("시도", "sido"), ("시군구", "sigungu"), ("구시군", "sigungu"), ("구군", "sigungu"), ("읍면동", "emd"),
                                       ("법정동", "emd"), ("행정동", "emd")) if word in description),
                "",
            )
            semantic = {"kind": "region", "code_system": "name", "evidence": "name" if level else "description"}
            if example.strip() in _SIDO_SHORT_NAMES:
                # 예 값이 약칭(서울)이면 정식 이름(서울특별시)으로 부르면 0건이 된다.
                semantic.update({"level": "sido", "form": "short", "evidence": "example"})
                return semantic
            return {**semantic, "level": found} if found else semantic
    if normalized in _GRID_NAMES and (_DESC_GRID.search(description) or example.isdigit()):
        return {"kind": "region", "code_system": "kma_grid", "axis": normalized[-1], "evidence": "name"}
    by_description = bool(_DESC_LATLON.search(description)) and not _DESC_DATE_HINT.search(description)
    if (normalized in _LATLON_NAMES or by_description) and not _DESC_NOT_POINT.search(description):
        lat = normalized in ("lat", "latitude", "mapy", "ypos", "wgs84lat", "gpslati", "la") or "위도" in description
        semantic = {"kind": "region", "code_system": "latlon", "axis": "lat" if lat else "lon",
                    "evidence": "name" if normalized in _LATLON_NAMES else "description"}
        side = _name_side(name)[0] or _description_side(description)
        if side in ("start", "end"):
            # 시작·끝(범위 상자, 구간의 시점·종점) 좌표는 대표점 하나로 채울 수 없다.
            semantic["bound"] = side
        return semantic
    if normalized in _LOT_NAMES and (description.strip() in ("번", "지") or re.fullmatch(r"\d{4}", example)):
        return {"kind": "lot", "format": "4자리", "evidence": "example" if example else "description"}

    # 오늘='0'·내일='1'처럼 날짜 대신 상대 일자 번호를 받는 인자(인천공항 승객예고 selectdate)는 기간이 아니다.
    relative = _DESC_RELATIVE_DAY.findall(description)
    if len(relative) >= 2:
        return {"kind": "enum", "values": [{"value": value, "label": label} for label, value in relative],
                "evidence": "description"}
    if _code_table_value(description):
        values = parse_enum(description)
        return {"kind": "enum", "values": values, "evidence": "description"} if values else None
    # 기간: 예시 모양이 단위를 정한다. 날짜처럼 생긴 코드를 기간으로 읽지 않도록 이름·설명 힌트를 함께 본다.
    if (_BIRTH.search(normalized) or "생년월일" in description) and _period_side(name, normalized, description) == "single":
        return None  # 생년월일 한 값은 조회 기간이 아니다(출생일 범위 검색 foalg_dt_fr·_to는 기간이다).
    named_granularity = _PERIOD_NAMES.get(normalized)
    issued = normalized in _ISSUE_NAMES or bool(_DESC_ISSUED.search(description))
    hinted = issued or bool(named_granularity) or bool(_NAME_DATE_HINT.search(normalized)) or bool(_DESC_DATE_HINT.search(description))
    shape = None
    if hinted:
        period_example = example or _description_example(description)
        shape = example_period(period_example) if period_example else None
        bare = re.sub(r"\([^()]*\)", "", description).strip()
        if not shape and _MONTH_ONLY_EXAMPLE.fullmatch(period_example.strip()) and _DESC_MONTH_ONLY.search(bare):
            # '조회 시작월' 예 01: 연도 없이 달만 받는 인자다(수자원공사 수질검사 stMt).
            shape = ("M", "MM")
        if shape and shape[0] == "Y" and _DESC_TIME_OF_DAY.search(description) and not _DESC_YEAR_WORD.search(description):
            # "시간"이라는 인자의 예 2100은 21시 00분이지 2100년이 아니다.
            shape, hinted = None, issued
        elif example and not shape and not named_granularity and not _NAME_DATE_HINT.search(normalized) and not issued:
            # 설명에만 날짜 말이 섞이고(성명 또는 생년월일) 예 값이 날짜가 아니면(홍길동) 기간이 아니다.
            hinted = False
    if hinted:
        explicit = _explicit_format(description)
        strong = next((g for rx, g in _DESC_FORMAT if rx.search(_DESC_RELATIVE.sub("", description))), "")
        # 발표 시각(base_time 0500)은 하루 안의 시각이다.
        clock = issued and not shape and not explicit and not re.search(r"date|ymd|dt", normalized) and "일시" not in description and bool(
            re.fullmatch(r"(?:[01]\d|2[0-3])[0-5]\d", example) or normalized.endswith("time") or _DESC_HHMM.search(description)
        )
        if not (shape or explicit or clock) and ((_CODE_SUFFIX.search(normalized) and not strong) or parse_enum(description)):
            # 날짜 분류 코드(dateCd 'DAY')·기간 구분(1: 연도별, 2: 월별)·정렬 순서는 기간 값이 아니다.
            hinted = False
    if hinted:
        if clock:
            granularity, form = "HM", "HHMM"
        else:
            # 예 값 > 설명의 형식 > 설명의 단위 말(년월·연도) > 이름 사전 > 설명의 일자·날짜.
            weak = "YMD" if _DESC_DAY_WORDS.search(description) else ""
            granularity = shape[0] if shape else (explicit[0] if explicit else strong or named_granularity or weak)
            form = shape[1] if shape else (explicit[1] if explicit and explicit[0] == granularity else "")
        if granularity:
            semantic = {
                "kind": "period",
                "granularity": granularity,
                "side": _period_side(name, normalized, description),
                "evidence": (
                    "example" if shape or (clock and example) else "description" if explicit or (strong and not clock)
                    else "name" if named_granularity or clock else "description"
                ),
            }
            if form:
                semantic["format"] = form
            if issued:
                semantic["role"] = "issued"
            return semantic

    values = parse_enum(description)
    if values:
        return {"kind": "enum", "values": values, "evidence": "description"}
    return None
