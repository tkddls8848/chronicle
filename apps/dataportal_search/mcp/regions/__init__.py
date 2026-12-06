"""Deterministic lookup for Korean administrative regions and KMA grids."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
from typing import Iterable, Literal


RegionLevel = Literal["sido", "sigungu"]


@dataclass(frozen=True)
class Former:
    """개편·통합 전 이름과 코드. 코드가 없는 옛 이름(마산시)은 이름으로만 찾게 한다."""

    full_name: str
    valid_until: str
    lawd_cd: str = ""


@dataclass(frozen=True)
class Region:
    name: str
    full_name: str
    level: RegionLevel
    lawd_cd: str
    sido_code: str
    lat: float
    lon: float
    nx: int
    ny: int
    verified: bool
    former: tuple[Former, ...] = ()


def kma_grid(lat: float, lon: float) -> tuple[int, int]:
    """Convert WGS84 latitude/longitude to the KMA DFS LCC grid."""

    re_km = 6371.00877
    grid_km = 5.0
    slat1 = math.radians(30.0)
    slat2 = math.radians(60.0)
    olon = math.radians(126.0)
    olat = math.radians(38.0)
    xo = 43.0
    yo = 136.0

    re_grid = re_km / grid_km
    sn = math.log(math.cos(slat1) / math.cos(slat2)) / math.log(
        math.tan(math.pi * 0.25 + slat2 * 0.5)
        / math.tan(math.pi * 0.25 + slat1 * 0.5)
    )
    sf = (
        math.tan(math.pi * 0.25 + slat1 * 0.5) ** sn
        * math.cos(slat1)
        / sn
    )
    ro = re_grid * sf / math.tan(math.pi * 0.25 + olat * 0.5) ** sn
    ra = re_grid * sf / math.tan(math.pi * 0.25 + math.radians(lat) * 0.5) ** sn
    theta = math.radians(lon) - olon
    if theta > math.pi:
        theta -= 2.0 * math.pi
    if theta < -math.pi:
        theta += 2.0 * math.pi
    theta *= sn
    return (
        math.floor(ra * math.sin(theta) + xo + 0.5),
        math.floor(ro - ra * math.cos(theta) + yo + 0.5),
    )


def _load_regions() -> tuple[Region, ...]:
    path = Path(__file__).with_name("regions.json")
    with path.open(encoding="utf-8") as stream:
        rows = json.load(stream)
    return tuple(Region(**{**row, "former": tuple(Former(**item) for item in row.get("former", ()))})
                 for row in rows)


_REGIONS = _load_regions()
_SIGUNGU = tuple(region for region in _REGIONS if region.level == "sigungu")
# 시도의 통용 약칭. "충남 보령"처럼 약칭으로 묻는 일이 많고, 약칭만 받는 API도 있다(ctpvNm=서울, sidoName=전남광주).
_SIDO_SHORT = {
    "서울특별시": "서울",
    "전남광주통합특별시": "전남광주",
    "부산광역시": "부산",
    "대구광역시": "대구",
    "인천광역시": "인천",
    "대전광역시": "대전",
    "울산광역시": "울산",
    "세종특별자치시": "세종",
    "경기도": "경기",
    "충청북도": "충북",
    "충청남도": "충남",
    "경상북도": "경북",
    "경상남도": "경남",
    "제주특별자치도": "제주",
    "강원특별자치도": "강원",
    "전북특별자치도": "전북",
}
# 옛 이름과 통용 표기. 광주광역시·전라남도는 2026-07-01 전남광주통합특별시가 되었다.
_SIDO_EXTRA_ALIASES = {
    "광주광역시": "전남광주",
    "전라남도": "전남광주",
    "광주": "전남광주",
    "광주시": "전남광주",
    "전남": "전남광주",
    "전남도": "전남광주",
    "전라북도": "전북",
    "강원도": "강원",
    "제주도": "제주",
    "서울시": "서울",
    "부산시": "부산",
    "대구시": "대구",
    "인천시": "인천",
    "대전시": "대전",
    "울산시": "울산",
    "세종시": "세종",
    "전북도": "전북",
    "충북도": "충북",
    "충남도": "충남",
    "경북도": "경북",
    "경남도": "경남",
}
# 경기도 광주시와 겹치는 표기. 시도로만 읽지 않고 다른 시도의 시군구로도 찾는다.
_SHARED_SIDO_ALIASES = frozenset({"광주", "광주시"})
_SIDO_ALIASES = tuple(sorted(
    {**_SIDO_SHORT, **{short: short for short in _SIDO_SHORT.values()}, **_SIDO_EXTRA_ALIASES}.items(),
    key=lambda item: -len(item[0]),
))
_SIDO_BY_SHORT = {_SIDO_SHORT.get(region.name, region.name): region for region in _REGIONS if region.level == "sido"}
# 한 글자 약칭(남구의 "남")은 다른 지명에도 붙는다. 앞부분 비교에 쓰지 않는다.
_MIN_CONTAINED_FORM = 2
# "목포 쪽"처럼 지역 뒤에 붙는 말은 지역 이름이 아니다.
_TRAILING_WORDS = re.compile(r"(?:쪽|지역|일대|부근|근처)$")
# 영통동의 '영통'처럼 동 이름 앞부분이 시군구 약칭과 같을 때 그 시군구로 읽지 않는다.
_DONG_TAIL = re.compile(r"[동읍면리](?:\d|$)")


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text.strip())


def _sido_of(region: Region) -> Region:
    return next((r for r in _REGIONS if r.level == "sido" and r.sido_code == region.sido_code), region)


def sido_short_name(region: Region) -> str:
    """그 지역이 속한 시도의 약칭(서울특별시 중구 -> 서울)."""
    sido = _sido_of(region).name
    return _SIDO_SHORT.get(sido, sido)


# 인구 100만 이상 특례시. 행정 이름은 '수원시'지만 일부 기관 자료는 '수원특례시'로 저장한다(관광지 방문객 gungu).
_SPECIAL_CITIES = frozenset({"수원시", "고양시", "용인시", "창원시", "화성시"})


def special_city_name(name: str) -> str:
    """특례시면 '수원특례시' 표기, 아니면 빈 값. 일반구('수원시 장안구')는 시 부분으로 본다."""
    city = name.split()[0] if name else ""
    return city[:-1] + "특례시" if city in _SPECIAL_CITIES else ""


def region_names(region: Region) -> dict[str, str]:
    """API 인자에 넣을 시도·시군구 이름을 따로 낸다. 일반구는 그 시 이름(city)도, 특례시는 그 표기(special_city)도 낸다."""
    names = {"sido": _sido_of(region).name, "sido_short": sido_short_name(region)}
    if region.level == "sigungu":
        names["sigungu"] = region.name
        parts = region.name.split()
        if len(parts) > 1:
            names["city"] = parts[0]
        if special_city_name(region.name):
            names["special_city"] = special_city_name(region.name)
    return names


def _without_local_suffix(text: str) -> str:
    if len(text) > 1 and text[-1] in "시군구":
        return text[:-1]
    return text


def _local_forms(local: str) -> set[str]:
    """시도를 뗀 시군구 이름의 표기(수원시 권선구 -> 수원시권선구·수원권선구·수원권선·권선구·권선 …)."""
    parts = local.split()
    values = {_compact(local), "".join(_without_local_suffix(part) for part in parts)}
    if len(parts) > 1:
        # 일반구는 '{시 약칭} {구}'(수원 권선구)와 구 이름만으로도 묻는다.
        values.add("".join(_without_local_suffix(part) for part in parts[:-1]) + parts[-1])
        values.add(parts[-1])
    values.update(_without_local_suffix(value) for value in tuple(values))
    return {value for value in values if len(value) >= _MIN_CONTAINED_FORM}


def _forms(region: Region) -> tuple[tuple[str, Former | None], ...]:
    """지금 이름의 표기와 옛 이름(former)의 표기. 옛 이름은 같은 길이면 지금 이름에 진다."""
    forms: list[tuple[str, Former | None]] = [(form, None) for form in _local_forms(region.name)]
    for former in region.former:
        parts = former.full_name.split(maxsplit=1)
        if len(parts) == 2:
            forms.extend((form, former) for form in _local_forms(parts[1]))
    return tuple(forms)


@dataclass(frozen=True)
class _Option:
    consumed: int
    current: bool
    region: Region
    former: Former | None


def _local_matches(query: str, regions: Iterable[Region], offset: int) -> list[_Option]:
    options = []
    for region in regions:
        best: _Option | None = None
        for form, former in _forms(region):
            if not query.startswith(form) or _DONG_TAIL.match(query[len(form):]):
                continue
            option = _Option(offset + len(form), former is None, region, former)
            if best is None or (option.consumed, option.current) > (best.consumed, best.current):
                best = option
        if best:
            options.append(best)
    return options


@dataclass(frozen=True)
class _Match:
    regions: tuple[Region, ...]
    sido: Region | None
    rest: str
    unresolved: str
    formers: tuple[Former, ...]


def _match(text: str) -> _Match:
    compact = _compact(text)
    query = _TRAILING_WORDS.sub("", compact) or compact
    alias, short = next(((a, s) for a, s in _SIDO_ALIASES if query.startswith(a)), ("", ""))
    sido = _SIDO_BY_SHORT.get(short)
    rest = query[len(alias):]
    options: list[_Option] = []
    if sido is None:
        options += _local_matches(query, _SIGUNGU, 0)
    else:
        # 앞에 적힌 시도 안에서만 찾는다. 동 이름 일부로 다른 시도의 시군구를 고르지 않는다.
        inside = [region for region in _SIGUNGU if region.sido_code == sido.sido_code]
        options += _local_matches(rest, inside, len(alias))
        # 제주시의 '제주'는 시도 약칭이 아니라 시 이름의 일부다.
        options += [option for option in _local_matches(query, inside, 0) if option.consumed > len(alias)]
        if not re.search(r"[가-힣]+[시군구]", rest):
            solo = inside[0] if len(inside) == 1 else sido  # 세종은 시도 하나가 곧 시군구 하나(36110)다.
            options.append(_Option(len(alias), True, solo, None))
        if alias in _SHARED_SIDO_ALIASES:
            options += _local_matches(query, [r for r in _SIGUNGU if r.sido_code != sido.sido_code], 0)
    if not options:
        return _Match((), sido, rest, rest if sido else query, ())
    best = max((option.consumed, option.current) for option in options)
    chosen = [option for option in options if (option.consumed, option.current) == best]
    regions = tuple(dict.fromkeys(option.region for option in chosen))
    formers = tuple(dict.fromkeys(option.former for option in chosen if option.former))
    return _Match(regions, sido, rest, query[best[0]:], formers)


def lookup_region(text: str, limit: int = 5) -> list[Region]:
    """Return regions matching a tolerant Korean place-name query."""

    if limit <= 0 or not _compact(text):
        return []
    return list(_match(text).regions[:limit])


_POINT_NOTE = "시도·시군구 대표 좌표와 코드이며 특정 시설·주소의 위치가 아닙니다."


def sido_by_name(text: str) -> Region | None:
    """시도 정식 이름("강원특별자치도")이면 그 시도."""
    compact = _compact(text)
    return next((region for region in _REGIONS if region.level == "sido" and _compact(region.full_name) == compact), None)


def renamed(text: str) -> list[tuple[Former, Region]]:
    """옛 이름 그대로("광주광역시")면 [(옛 이름, 지금 지역)]. 2026-07-01 개편으로 바뀐 이름을 인자로 보낸 0건을 알린다.

    옛 지역 하나가 여럿으로 나뉘었으면(인천 서구 → 서해구·검단구) 후신을 모두 낸다."""
    compact = _compact(text)
    if not compact:
        return []
    return [(former, region) for region in _REGIONS for former in region.former
            if _compact(former.full_name) == compact]


def by_code(code: str) -> Region | None:
    """시군구 5자리·법정동 10자리(뒤 0) 코드의 지금 지역."""
    text = str(code or "").strip()
    if not text.isdigit() or len(text) not in (5, 10) or (len(text) == 10 and not text.endswith("00000")):
        return None
    return next((region for region in _SIGUNGU if region.lawd_cd == text[:5]), None)


def districts(region: Region) -> list[Region]:
    """일반구가 있는 시(전주시·수원시)의 구. 구 단위로 받는 API(실거래)는 시 코드로 0건을 준다."""
    if region.level != "sigungu" or " " in region.name:
        return []
    prefix = region.name + " "
    return [other for other in _SIGUNGU if other.sido_code == region.sido_code and other.name.startswith(prefix)]


def region_resolution(text: str, regions: list[Region]) -> dict[str, object]:
    """요청 단위·해결 단위와 남은 이름을 낸다. 동 요청이나 여러 후보를 하나로 해결했다고 하지 않는다."""
    match = _match(text) if _compact(text) else _Match((), None, "", "", ())
    resolved = regions[0].level if regions else None
    unresolved = match.unresolved
    if re.search(r"[가-힣0-9]+(?:읍|면|동|리)$", unresolved):
        requested = "dong"
    elif re.search(r"[가-힣]+[시군구]$", unresolved):
        requested = "sigungu"
    else:
        requested = resolved
    total = len(match.regions)
    notes = []
    if not regions:
        if match.sido:
            notes.append(f"{match.sido.name} 안에서 '{match.rest}'와 일치하는 시군구를 찾지 못했습니다. "
                         "시군구 이름을 확인해 다시 찾으세요.")
        else:
            notes.append("일치하는 시도·시군구를 찾지 못했습니다. 시도는 정식 이름이나 약칭(경기·충남)으로 "
                         "앞에 붙이거나 시군구 이름만 넣어 다시 찾으세요.")
    elif requested == "dong":
        notes.append("읍면동은 이 표에서 해결하지 못했습니다.")
    elif unresolved:
        notes.append(f"하위 지역 '{unresolved}'은 해결하지 못했습니다.")
    if total > 1:
        notes.append((f"옛 지역이 지금 {total}곳으로 나뉘었습니다. 주소나 동 이름으로 하나를 고르세요."
                      if match.formers else f"이름이 맞는 지역이 {total}곳입니다. 시도 이름을 붙여 하나로 좁히세요.")
                     + (f" 앞의 {len(regions)}곳만 냈습니다." if total > len(regions) else ""))
    for former in match.formers:
        notes.append(f"옛 이름({former.full_name}, {former.valid_until}까지 사용)에 해당하는 지금 지역입니다.")
    if any(former.lawd_cd for region in regions for former in region.former):
        notes.append("2026-07-01 개편으로 코드가 바뀐 지역입니다. 개편 전 달만 옛 코드로 주는 기관(행정안전부 주민등록 등)에는"
                     " former의 옛 코드를, 과거 자료까지 새 코드로 옮긴 기관(국토교통부 실거래 등)에는 code를 씁니다."
                     " 이름 인자는 기관 자료에 옛 이름과 지금 이름이 섞여 있기도 합니다(약국 찾기 광주광역시 146건·"
                     "전남광주통합특별시 12건). 두 이름으로 모두 불러 건수를 비교하세요.")
    if regions:
        notes.append(_POINT_NOTE)
    return {"requested_level": requested, "resolved_level": resolved,
            "complete": total == 1 and bool(regions) and not unresolved and requested == resolved,
            "ambiguous": total > 1, "more": total > len(regions), "match_count": total,
            "unresolved": unresolved, "note": " ".join(notes)}


__all__ = ["Former", "Region", "kma_grid", "lookup_region", "sido_short_name", "region_names", "region_resolution"]
