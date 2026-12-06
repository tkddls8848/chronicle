"""범위 지도: 「이 지역을 덮는 문서는 이 집합이 전부」를 말하기 위한 문서별 지역 근거와 조회.

문서마다 지역 근거를 세 칸으로 구별해 저장한다. 칸마다 말할 수 있는 것이 다르다.
- declared: 문서가 적은 닫힌 공간범위 선언(전국 또는 이름 하나). 덮음 확인이자 상한이다.
- observed: 파일 프로파일의 지역 열 값이 지역으로 풀린 것. 표본이라 있음의 증거(하한)일 뿐 상한이 아니다.
- jurisdiction: 제공기관이 지자체·교육청으로 유일하게 풀리는 행정 단위. 「그 지역 자료일 가능성」(상한)이며
  그 지역을 덮는다는 증명이 아니다.
옛 이름은 region_lineage.json의 계보로 현행 행에 잇고(`former`에 옛 코드를 남긴다), 세종은 한 지역으로 묶는다.
관측 기간은 날짜 열의 역할이 관측 기간(`observation_period/time`)으로 확인되고 값이 둘 이상 갈릴 때만 쓴다.
한 값뿐인 열은 스냅샷 기준일일 수 있고 나머지는 모두 `unknown`이다.

저장은 metadata.sqlite3 안 세 표다. 색인 쓰기와 같은 트랜잭션에서 다시 쓰며 문서 목록에서 계산한 세대 id를
함께 적어 조회 때 현재 문서와 맞는지 확인한다. 이 모듈은 색인에 쓰고 조회할 뿐 검색 순위·응답에는 닿지 않는다
(응답에 싣는 것은 `region_inventory.py`다).
"""
import hashlib
import re
from pathlib import Path

from ..core.metadata_store import MetadataStore
from .coverage_regions import (
    current_units, declared_scope, provider_scope_region, region_ancestors, region_by_code,
    region_descendants, regions, strict_region,
)
from .document_coverage import _date, _span
from .semantics_fields import field_semantic

MAP_VERSION = 1
NATION = "KR"
UNITS = ("sido", "sigungu")
OBSERVATION_ROLES = ("observation_period", "observation_time")


# 문서 행에는 칸 하나를 「기본문자+코드[<옛 코드]」 문자열 하나로 적는다(D선언·O관측·J소관). 문서 payload가 부풀지 않게 한다.
_LETTER = {"declared": "D", "observed": "O", "jurisdiction": "J"}


def _units(row, basis):
    former = "<" + row["code"] if "valid_until" in row else ""
    return [_LETTER[basis] + unit["code"] + former for unit in current_units(row)]


def entries(scope):
    """문서 행의 region_scope에서 칸 목록: {basis, code, level, former}."""
    levels = {row["code"]: row["level"] for row in regions() if "valid_until" not in row}
    basis_of = {letter: basis for basis, letter in _LETTER.items()}
    for text in scope.get("regions") or []:
        code, _, former = text[1:].partition("<")
        yield {"basis": basis_of[text[0]], "code": code, "level": levels.get(code, "nation"), "former": former}


_ROMANIZED_TAIL = re.compile(r"(?<=[가-힣])\s*\(?[A-Za-z][A-Za-z .\-]*\)?$")
_POSTAL_HEAD = re.compile(r"^[\[(]?\d{5,6}[\])]?\s*(?=[가-힣])")


def value_region(value):
    """지역 열의 값 하나. 앞 두 낱말(시도 시군구), 아니면 첫 낱말이 지역 하나로만 읽힐 때.

    주소 앞의 우편번호 머리표기(`(06119)`·`[08507]`)와 한글 뒤 로마자 병기(`서울Seoul`)는 뗀다.
    """
    tokens = _ROMANIZED_TAIL.sub("", _POSTAL_HEAD.sub("", str(value).strip())).split()
    for size in (2, 1):
        if len(tokens) >= size and (row := strict_region(" ".join(tokens[:size]))):
            return row
    return None


def _observed_period(observed):
    """역할이 관측 기간으로 확인된 날짜 열들의 (시작일, 끝일, 단위). 둘 이상 갈리지 않거나 근거가 없으면 None."""
    spans = []
    for row in observed:
        field = {key: row[key] for key in ("name", "description", "type") if row.get(key)}
        if row.get("unit"):
            field["description"] = str(field.get("description") or "") + " (" + str(row["unit"]) + ")"
        semantic = field_semantic(field) or {}
        if semantic.get("kind") != "date" or semantic.get("role") not in OBSERVATION_ROLES:
            continue
        # 프로파일 최소·최대는 숫자 열이면 2010.0처럼 실수로 온다.
        values = [str(int(value)) if isinstance(value, float) and value.is_integer() else value
                  for value in row.get("values", [])]
        dates = [found for value in values if (found := _date(value))]
        if not dates:
            continue
        unit = max((found[0] for found in dates), key=("year", "month", "day").index)
        digits = sorted({found[1] for found in dates if found[0] == unit})
        if len(digits) < 2:
            continue
        first, last = (_span(int(text[:4]), int(text[4:6]) if len(text) > 4 else None,
                             int(text[6:8]) if len(text) > 6 else None) for text in (digits[0], digits[-1]))
        if first and last:
            spans.append((first[0], last[1], unit))
    if not spans:
        return None
    unit = max((span[2] for span in spans), key=("year", "month", "day").index)
    return {"start": min(span[0] for span in spans).isoformat(), "end": max(span[1] for span in spans).isoformat(),
            "unit": unit}


def region_scope(parts):
    """coverage_parts가 넘긴 값에서 문서 하나의 지도 칸. 색인 문서 행의 `region_scope`로 저장한다."""
    info = parts["info"]
    texts = []
    declared = declared_scope(str(info.get("공간범위") or ""))
    if declared and declared["kind"] == "nation":
        texts.append(_LETTER["declared"] + NATION)
    elif declared:
        texts.extend(_units(declared["row"], "declared"))
    for level, _name, values in parts["region_columns"]:
        if level != "coordinate":
            for value in values:
                if row := value_region(value):
                    texts.extend(_units(row, "observed"))
    if row := provider_scope_region(str(info.get("제공기관") or "")):
        texts.extend(_units(row, "jurisdiction"))
    unique = {}
    for text in texts:
        unique.setdefault(text.partition("<")[0], text)    # 같은 칸·같은 지역은 옛 코드가 달라도 하나
    return {"regions": list(unique.values()), "period": _observed_period(parts["observed"])}


# ── 저장 ─────────────────────────────────────────────────────────────────────

def _table_digest():
    folder = Path(__file__).parent
    digest = hashlib.sha256()
    for name in ("coverage_regions.json", "region_lineage.json"):
        digest.update(hashlib.sha256((folder / name).read_bytes()).digest())
    return digest.hexdigest()


def generation_id(documents):
    """(api_id, source_checksum) 목록에서 계산한 색인 세대. 문서 하나라도 바뀌면 달라진다."""
    digest = hashlib.sha256(f"coverage_map:{MAP_VERSION}".encode("utf-8"))
    for line in sorted(f"{api_id}\t{checksum}" for api_id, checksum in documents):
        digest.update(line.encode("utf-8"))
    return digest.hexdigest()


def write_map(conn, documents):
    """색인 쓰기와 같은 트랜잭션 안에서 지도를 다시 쓴다. region_scope가 없는 문서는 지도에 넣지 않고 센다."""
    conn.execute("CREATE TABLE IF NOT EXISTS coverage_map_documents (api_id TEXT PRIMARY KEY, source TEXT NOT NULL, "
                 "has_bound INTEGER NOT NULL, period_start TEXT, period_end TEXT, period_unit TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS coverage_map_regions (api_id TEXT NOT NULL, basis TEXT NOT NULL, "
                 "code TEXT NOT NULL, level TEXT NOT NULL, former TEXT NOT NULL, PRIMARY KEY (api_id, basis, code))")
    conn.execute("CREATE INDEX IF NOT EXISTS coverage_map_regions_code ON coverage_map_regions(code)")
    conn.execute("CREATE TABLE IF NOT EXISTS coverage_map_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    for table in ("coverage_map_documents", "coverage_map_regions", "coverage_map_meta"):
        conn.execute(f"DELETE FROM {table}")
    mapped = 0
    for row in documents:
        scope = row.get("region_scope")
        if not isinstance(scope, dict):
            continue
        mapped += 1
        api_id, period = str(row["api_id"]), scope.get("period") or {}
        conn.execute("INSERT INTO coverage_map_documents VALUES (?,?,?,?,?,?)", (
            api_id, row.get("source", ""), int(any(text[0] in "DJ" for text in scope.get("regions") or [])),
            period.get("start"), period.get("end"), period.get("unit")))
        conn.executemany("INSERT INTO coverage_map_regions VALUES (?,?,?,?,?)", (
            (api_id, item["basis"], item["code"], item["level"], item["former"]) for item in entries(scope)))
    meta = {"version": str(MAP_VERSION), "generation": generation_id(
        (str(row["api_id"]), row.get("source_checksum", "")) for row in documents),
        "regions_table": _table_digest(), "documents": str(len(documents)), "mapped": str(mapped)}
    conn.executemany("INSERT INTO coverage_map_meta VALUES (?,?)", meta.items())


# ── 조회 ─────────────────────────────────────────────────────────────────────

# 검색 경로는 매번 문서 10만 건의 세대를 다시 해시하지 않는다. 색인 파일이 바뀌지 않았으면(SQLite 변경 횟수·크기·수정 시각) 같은 값을 쓴다.
_GENERATIONS = {}


def _file_key(path):
    stat = Path(path).stat()
    with open(path, "rb") as handle:
        counter = handle.read(28)[24:28]
    return str(Path(path).resolve()), counter, stat.st_size, stat.st_mtime_ns


def _current_generation(store, path, cache):
    if not cache:
        return generation_id(store.rows("SELECT api_id,source_checksum FROM documents"))
    key = _file_key(path)
    if _GENERATIONS.get("key") != key:
        _GENERATIONS.update(key=key, value=generation_id(store.rows("SELECT api_id,source_checksum FROM documents")))
    return _GENERATIONS["value"]


def _map_state(store, meta, path, cache=False):
    """지도가 지금 색인 문서와 맞는지. 이유가 하나라도 있으면 complete가 아니다."""
    current = _current_generation(store, path, cache)
    reasons = []
    if meta.get("version") != str(MAP_VERSION):
        reasons.append("map_version_changed")
    if meta.get("generation") != current:
        reasons.append("generation_mismatch")
    if meta.get("regions_table") != _table_digest():
        reasons.append("region_table_changed")
    if meta.get("mapped") != meta.get("documents"):
        reasons.append("unmapped_documents")
    return {"generation": meta.get("generation"), "complete": not reasons, "reasons": reasons,
            "documents": int(meta.get("documents") or 0), "mapped": int(meta.get("mapped") or 0)}


def _former_provinces():
    return {row["code"] for row in regions() if "valid_until" in row and row["level"] == "sido"}


def _children(row, units):
    """시도 질의의 바로 아래 시군구들(하위 구는 그 시군구에 든다). 옛 시도는 계보로 이은 현행 시군구들이다."""
    if "valid_until" in row:
        return [unit for unit in units if unit["level"] == "sigungu"]
    depth = len(row["full_name"].split()) + 1
    return [other for other in region_descendants(row)
            if other["level"] == "sigungu" and len(other["full_name"].split()) == depth]


def lookup(path, code, unit, *, sources=None, cache=False):
    """(지역 코드, 단위)의 지도 조회. 문서는 한 번만, 아래 순서의 첫 칸에 들어간다.

    confirmed 선언·관측이 그 지역이거나 그 하위 지역인 문서, jurisdiction 소관이 그 지역·하위 지역인 문서(나머지),
    ancestor 선언·관측·소관이 상위 지역이거나 전국 선언인 문서의 수, other_regions 선언·소관(상한)이 있는데 모두 다른 가지인
    문서 수, unknown 상한(선언·소관)이 없어 배제할 수 없는 문서 수(범위 미상). 다섯 칸의 합이 population이다.
    관측은 하한이라 다른 지역 관측만 있는 문서는 unknown이다. 목록 행에는 관측 기간(period)이 확인된 문서만 기간을 싣는다.
    cache=True면 색인 파일이 바뀌지 않는 동안 세대 해시를 다시 계산하지 않는다(검색 경로용).
    시도 질의는 `children`(바로 아래 시군구 목록)을 내고 목록 행마다 `children`(그 문서가 가리키는 시군구 코드)을 단다.
    """
    if unit not in UNITS:
        raise ValueError("unit_invalid")
    row = region_by_code(str(code), unit)
    if row is None:
        raise ValueError("region_not_found")
    store = MetadataStore(path)
    try:
        try:
            meta = dict(store.rows("SELECT key,value FROM coverage_map_meta"))
        except Exception:
            meta = {}
        if not meta:
            return {"region": None, "confirmed": [], "jurisdiction": [], "children": [], "ancestor": {}, "other_regions": 0,
                    "unknown": 0, "population": 0, "map": {"generation": None, "complete": False,
                                                           "reasons": ["map_missing"], "documents": 0, "mapped": 0}}
        state = _map_state(store, meta, path, cache)
        units = current_units(row)
        exact = {unit["code"] for unit in units}
        inside = {other["code"] for unit in units for other in region_descendants(unit)}
        above = {other["code"] for unit in units for other in region_ancestors(unit)} - inside
        children = _children(row, units) if row["level"] == "sido" else []
        owner = {other["code"]: child["code"] for child in children for other in region_descendants(child)}
        keys = sorted(inside | above | {NATION})
        marks = ",".join("?" for _ in keys)
        source_filter, params = "", []
        if sources:
            source_filter = f" AND d.source IN ({','.join('?' for _ in sources)})"
            params = list(sources)
        # 문서 전체를 읽지 않는다. 칸에 든 문서만 읽고, 나머지 수는 전체 수에서 뺀다.
        totals = dict(store.rows(f"SELECT d.has_bound,count(*) FROM coverage_map_documents d WHERE 1=1{source_filter} "
                                 "GROUP BY d.has_bound", params))
        confirmed, bounded, higher, docs, reach = {}, {}, {}, {}, {}
        provinces = _former_provinces()
        for api_id, basis, region_code, former, source, bound, start, end, unit_name in store.rows(
                f"SELECT r.api_id,r.basis,r.code,r.former,d.source,d.has_bound,d.period_start,d.period_end,d.period_unit "
                f"FROM coverage_map_regions r JOIN coverage_map_documents d USING(api_id) WHERE r.code IN ({marks}){source_filter}",
                [*keys, *params]):
            docs[api_id] = (source, bound, {"start": start, "end": end, "unit": unit_name} if start else None)
            # 개편 전 시도 이름에서 하위 시군구들로 퍼진 칸은 시도 단위 근거다. 시군구 질의에는 상위 지역의 문서이지 덮음 확인이 아니다.
            fanned = bool(former) and former in provinces and row["level"] == "sigungu"
            if region_code in inside and not fanned:
                if region_code in owner:
                    reach.setdefault(api_id, set()).add(owner[region_code])
                relation = "exact" if region_code in exact else "inside"
                target = bounded if basis == "jurisdiction" else confirmed
                found = target.setdefault(api_id, {"relation": relation, "via": set()})
                found["via"].add(basis)
                if relation == "exact":
                    found["relation"] = "exact"
            else:
                kind = "nation" if region_code == NATION else "jurisdiction" if basis == "jurisdiction" else "declared_or_observed"
                higher.setdefault(api_id, set()).add(kind)

        def listed_row(api_id, found, **extra):
            period = docs[api_id][2]
            return {"api_id": api_id, "source": docs[api_id][0], "relation": found["relation"], **extra,
                    **({"period": period} if period else {}), **({"children": sorted(reach.get(api_id, ()))} if children else {})}

        listed = [listed_row(api_id, found, via=sorted(found["via"])) for api_id, found in sorted(confirmed.items())]
        by_jurisdiction = [listed_row(api_id, found) for api_id, found in sorted(bounded.items()) if api_id not in confirmed]
        taken = set(confirmed) | set(bounded)
        ancestor = {"nation": 0, "declared_or_observed": 0, "jurisdiction": 0}
        for api_id, kinds in higher.items():
            if api_id not in taken:
                ancestor[next(kind for kind in ("nation", "declared_or_observed", "jurisdiction") if kind in kinds)] += 1
        placed = taken | set(higher)
        other = totals.get(1, 0) - sum(1 for api_id in placed if docs[api_id][1])
        unknown = totals.get(0, 0) - sum(1 for api_id in placed if not docs[api_id][1])
        return {"region": {"code": row["code"], "name": row["full_name"], "unit": row["level"],
                           "former": row["code"] if "valid_until" in row else "",
                           "units": sorted(exact), "unit_names": sorted(unit["full_name"] for unit in units)},
                "children": [{"code": child["code"], "name": child["full_name"]} for child in sorted(children, key=lambda c: c["code"])],
                "confirmed": listed, "jurisdiction": by_jurisdiction, "ancestor": ancestor,
                "other_regions": other, "unknown": unknown, "population": sum(totals.values()), "map": state}
    finally:
        store.close()
