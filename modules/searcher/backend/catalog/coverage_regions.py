"""범위 색인의 지역 이름/코드 조회. 외부 요청이나 MCP import를 하지 않는다.

coverage_regions.json은 MCP regions/regions.json의 시도·시군구 전체와 former를 좁힌 복제다.
출처·검증 여부는 각 행에 보존한다. 개편 이름 계보(옛 행 → 현행 행)는 region_lineage.json이 옛 행 전부를 덮는다. 2026-11-18 저장본(현행 16시도/269시군구,
개편 전 17시도 포함)을 복제했으며 여기서 행정구역 최신성을 다시 판단하지 않는다.
Search가 독립 설치돼야 하므로 서비스 경계를 넘어 자료를 읽거나 import하지 않는다.
"""
import json
import re
from functools import lru_cache
from pathlib import Path


def _compact(text):
    return re.sub(r"\s+", "", str(text or ""))


@lru_cache(maxsize=1)
def regions():
    return json.loads(Path(__file__).with_name("coverage_regions.json").read_text(encoding="utf-8"))


def _aliases(row):
    name = row["name"]
    full = row["full_name"]
    aliases = {name, full}
    if row["level"] == "sido":
        stem = re.sub(r"(?:특별자치도|특별자치시|통합특별시|특별시|광역시|도)$", "", name)
        short = stem.replace("충청", "충").replace("경상", "경").replace("전라", "전")
        aliases.update({stem, short, stem + "시"})
    elif len(name) > 2:
        aliases.update({name[:-1], full[:-1]})
    return {_compact(alias) for alias in aliases}


@lru_cache(maxsize=1)
def _lookup():
    lookup = {}
    for row in regions():
        for alias in _aliases(row):
            lookup.setdefault(alias, []).append(row)
    return lookup


def _candidates(text, provider):
    text = _compact(text)
    if provider:
        text = re.sub(r"(?:교육지원청|교육청|청)$", "", text)
    matches = _lookup().get(text, [])
    # 현행/옛 이름이 겹치면 이름을 그대로 명시한 행을 우선한다.
    exact = [row for row in matches if text == _compact(row["full_name"])]
    matches = exact or [row for row in matches if "valid_until" not in row] or matches
    return list({(row["code"], row["full_name"]): row for row in matches}.values())


def resolve_region(text, *, provider=False):
    """유일한 지역만 돌려준다. 제공기관은 지자체/교육청 형태와 정확히 맞아야 한다."""
    found = _candidates(text, provider)
    return found[0] if len(found) == 1 else None


def sido_region(row):
    """확정한 지역 행의 코드 앞 두 자리로 표 안의 유일한 시도를 찾는다."""
    if row["level"] == "sido":
        return row
    if row["level"] != "sigungu":
        return None
    # 이름으로 확정한 옛 행은 옛 코드의 시도에 그대로 속한다.
    parents = {(parent["code"], parent["full_name"]): parent for parent in regions()
               if parent["level"] == "sido" and parent["code"][:2] == row["code"][:2]}
    return next(iter(parents.values())) if len(parents) == 1 else None


def query_region(words):
    """Search가 이미 해석한 지역 낱말 중 가장 세밀하고 유일한 지역."""
    joined = resolve_region(" ".join(words))
    if joined:
        return joined
    found = [row for word in words if (row := resolve_region(word))]
    provinces = [row for row in found if row["level"] == "sido"]
    if len(provinces) == 1:
        prefix = provinces[0]["full_name"]
        # '강원 고성'처럼 시도와 함께 말한 동명 시군구는 상위 지역으로 좁힌다.
        districts = {row["code"]: row for word in words for row in _lookup().get(_compact(word), [])
                     if row["level"] == "sigungu" and row["full_name"].startswith(prefix + " ")}
        if len(districts) == 1:
            return next(iter(districts.values()))
    districts = [row for row in found if row["level"] == "sigungu"]
    choices = districts or found
    unique = {row["code"]: row for row in choices}
    return next(iter(unique.values())) if len(unique) == 1 else None


def query_scope_region(words):
    """질의 지역 낱말이 옛 이름과 갈리지 않을 때만 유일한 현행 지역.

    "광주"처럼 개편 전후나 동명 시군구에 걸친 이름은 현행 행 하나로 좁히지 않는다.
    """
    row = query_region(words)
    if not row or "valid_until" in row:
        return None
    # 시도를 함께 말했으면 그 시도 밖의 옛 이름은 상관없다("부산 중구"와 옛 "인천 중구").
    provinces = [found["full_name"] for word in words if (found := resolve_region(word)) and found["level"] == "sido"]
    for word in words:
        for other in _lookup().get(_compact(word), []):
            if "valid_until" in other and (not provinces or any(
                    other["full_name"] == name or other["full_name"].startswith(name + " ") for name in provinces)):
                return None
    return row


def declared_region(text):
    """문서의 공간범위 선언 전체가 전국이거나 이름 하나로 정해질 때만 해석한다.

    일부 이름·여러 지역·옛 이름·자유 문장은 None이다(선언 없음도 None).
    """
    rest = re.sub(r"^대한민국\s*", "", str(text or "").strip())
    if not str(text or "").strip():
        return None
    if rest in ("", "전국"):
        return {"kind": "nation"}
    rows = {(row["code"], row["full_name"]): row for row in _lookup().get(_compact(rest), [])}
    if len(rows) != 1:
        return None
    row = next(iter(rows.values()))
    return None if "valid_until" in row else {"kind": "region", "row": row}


def _inside(inner, outer):
    # 하위 지역의 정식 이름은 상위 정식 이름으로 시작한다("경기도 수원시 장안구").
    return inner["full_name"] == outer["full_name"] or inner["full_name"].startswith(outer["full_name"] + " ")


def region_relation(requested, declared):
    """요청 지역과 선언 지역의 관계: covers/overlaps/disjoint/unknown. 근거가 모자라면 unknown."""
    if not requested or not declared or "valid_until" in requested:
        return "unknown"
    if declared["kind"] == "nation":
        return "covers"
    have = declared["row"]
    if _inside(requested, have):
        return "covers"
    return "overlaps" if _inside(have, requested) else "disjoint"


def provider_region(provider):
    row = resolve_region(provider, provider=True)
    return {"code": row["code"], "name": row["full_name"]} if row else None


# ── 범위 지도용 해석. 위의 질의 해석은 그대로 두고, 지도는 아래 함수만 쓴다 ─────────────────
# 지도는 옛 이름을 버리지 않고 계보로 현행 행에 잇고, 시도와 시군구가 동명인 세종을 한 지역으로 묶는다.

def _same_area(rows):
    """세종처럼 시도와 시군구가 같은 이름 한 쌍이면 시도 행 하나로, 그 밖은 유일할 때만 그 행."""
    rows = list(rows)
    if len(rows) == 1:
        return rows[0]
    if len(rows) == 2 and rows[0]["full_name"] == rows[1]["full_name"] and {row["level"] for row in rows} == {"sido", "sigungu"}:
        return next(row for row in rows if row["level"] == "sido")
    return None


def _reformed_area(rows):
    """개편 전후 행이 계보로 같은 현행 행 하나로 이어지면(전라남도 곡성군 → 전남광주통합특별시 곡성군) 그 현행 행."""
    rows = list(rows)
    units = {(unit["code"], unit["full_name"]): unit for row in rows for unit in current_units(row)}
    return next(iter(units.values())) if len(units) == 1 and all(current_units(row) for row in rows) else None


def strict_region(text):
    """이름 하나가 지역 하나로만 읽힐 때(옛 이름 포함). 현행 행 우선 같은 선택을 하지 않는다.

    개편 전후 이름이 계보로 같은 지역이면 그 현행 행 하나다. 「곡성」은 개편 전후 두 행이지만 한 곳이다.
    """
    rows = {(row["code"], row["full_name"]): row for row in _lookup().get(_compact(text), [])}.values()
    return _same_area(rows) or _reformed_area(rows)


@lru_cache(maxsize=1)
def _prefix_names():
    """제공기관 앞부분에 쓰이는 지자체 이름(시·군·구·시도 이름 그대로)과 그 이름을 가진 행들. 긴 이름이 먼저다."""
    names = {}
    for row in regions():
        if row["level"] == "sigungu" and row["name"] == row["full_name"]:
            continue    # 세종특별자치시 시군구 행은 시도 행과 같은 이름이다
        for name in {_compact(row["full_name"]), _compact(row["name"]) if row["level"] == "sigungu" else ""}:
            if name and (row["level"] == "sido" or name[-1] in "시군구"):
                names.setdefault(name, {})[(row["code"], row["full_name"])] = row
    return sorted(names.items(), key=lambda item: len(item[0]), reverse=True)


def _affiliated_region(provider):
    """제공기관 표기가 지자체 이름으로 시작하면(시설관리공단·교육지원청·개발공사처럼 그 지자체 산하·소속) 그 지자체 행.

    짧은 약칭이 아니라 시·군·구·시도 이름 그대로여야 하고, 동명이라 한 곳으로 정해지지 않으면 보지 않는다.
    """
    text = _compact(provider)
    for name, rows in _prefix_names():
        if len(text) > len(name) and text.startswith(name) and (row := _same_area(rows.values())):
            return row
    return None


def provider_scope_region(provider):
    """제공기관이 지자체·교육청으로 유일하게 풀리는 행(옛 이름 포함). provider_region과 같은 규칙에 세종만 더한다.

    지자체 이름으로 시작하는 산하·소속 기관은 그 지자체다(소관의 상한이며 덮음 증명이 아니다).
    """
    return _same_area(_candidates(provider, True)) or _affiliated_region(provider)


def declared_scope(text):
    """공간범위 선언 전체가 전국이거나 이름 하나로 정해질 때만. declared_region과 달리 옛 이름도 행으로 낸다."""
    rest = re.sub(r"^대한민국\s*", "", str(text or "").strip())
    if not str(text or "").strip():
        return None
    if rest in ("", "전국"):
        return {"kind": "nation"}
    row = strict_region(rest)
    return {"kind": "region", "row": row} if row else None


@lru_cache(maxsize=1)
def _lineage():
    return json.loads(Path(__file__).with_name("region_lineage.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _successors():
    """옛 행 코드 → 현행 행 목록. region_lineage.json의 옛 행 전부를 덮는다."""
    rows = regions()
    current = {row["full_name"]: row for row in rows if "valid_until" not in row and row["level"] == "sigungu"}
    current.update({row["full_name"]: row for row in rows if "valid_until" not in row and row["level"] == "sido"})
    by_code = {row["code"]: row for row in rows if "valid_until" not in row}
    found = {}
    for entry in _lineage()["rows"]:
        old = next(row for row in rows if row["code"] == entry["former"])
        if entry["kind"] == "split_pool":
            found[old["code"]] = [by_code[code] for code in entry["into"]]
            continue
        new = by_code[entry["into"]]
        merged = []
        for child in rows:
            if child["level"] == "sigungu" and "valid_until" in child and child["full_name"].startswith(old["full_name"] + " "):
                # 옛 시도 이름 자리에 새 시도 이름을 넣은 현행 행. 없으면 합쳐진 시도 전체로 넓힌다.
                target = current.get(new["full_name"] + child["full_name"][len(old["full_name"]):], new)
                found[child["code"]] = [target]
                merged.append(target)
        found[old["code"]] = list({row["code"]: row for row in merged}.values())
    return found


def current_units(row):
    """옛 행은 계보의 현행 행들로, 현행 행은 자기 자신으로. 계보에 없는 옛 행은 빈 목록."""
    return _successors().get(row["code"], []) if "valid_until" in row else [row]


def _current(row):
    return "valid_until" not in row


def region_descendants(row):
    """현행 행 자신과 그 하위 지역(정식 이름이 접두로 이어진다)."""
    return [other for other in regions() if _current(other) and _inside(other, row)]


def region_ancestors(row):
    """현행 행의 상위 지역. 이름이 같은 시도(세종)는 상위로 세지 않는다."""
    return [other for other in regions() if _current(other) and other["full_name"] != row["full_name"]
            and row["full_name"].startswith(other["full_name"] + " ")]


def region_by_code(code, level):
    """코드와 단위로 찾은 행(현행 우선). 세종 시군구 행은 같은 이름의 시도 행으로 묶는다. 없으면 None."""
    found = [row for row in regions() if row["code"] == code and row["level"] == level]
    row = next((row for row in found if _current(row)), found[0] if found else None)
    if row and row["level"] == "sigungu":
        row = next((other for other in regions() if other["level"] == "sido" and _current(other)
                    and other["full_name"] == row["full_name"]), row)
    return row


# ── 지역 목록(region_inventory)용 질의 지역 해석. 위의 질의 해석은 그대로 두고 아래 함수만 쓴다 ─────────────
# 목록은 가장 구체적인 지역(시도와 시군구를 함께 말하면 시군구)으로 정하고, 개편 전 이름은 계보로 현행에 잇는다.

def _provinces_agree(row, words):
    """질의에 시도 이름이 있으면 그중 하나가 시군구의 시도(옛 이름이면 계보로 이은 현행 시도 포함)와 같아야 한다."""
    named = [found for word in words if (found := resolve_region(word)) and found["level"] == "sido"]
    if not named:
        return True
    homes = {home["full_name"] for unit in [row, *current_units(row)] if (home := sido_region(unit))}
    return any(found["full_name"] in homes for found in named)


def inventory_region(words):
    """목록을 낼 질의 지역 행 하나, 아니면 None. words는 검색이 이미 해석한 지역 낱말이다.

    시도와 시군구를 함께 말하면 시군구다. 시군구가 유일하게 정해지면 시도 표기가 옛 이름이어도 막지 않고,
    시도와 시군구의 조합이 이름으로도 계보로도 맞지 않을 때만 정하지 않는다. 개편 전 이름만 유일하면 그 행(조회가 계보로 현행에 잇는다)이다.
    """
    words = list(dict.fromkeys(words or []))
    if not words:
        return None
    row = query_scope_region(words)
    if row is None:
        row = query_region(words)
        if not (row and "valid_until" in row and current_units(row)):
            return None
    return None if row["level"] == "sigungu" and not _provinces_agree(row, words) else row
