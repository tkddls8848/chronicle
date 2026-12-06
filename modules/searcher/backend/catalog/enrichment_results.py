"""목록 항목 보강 결과(`<목록 폴더>/enrichments/<id>/results.jsonl`)를 읽고 항목에 결속하는 자리.

형식은 수집 도구(crawler)가 소유한다. 여기서는 필요한 칸만 자기 타입으로 좁혀 읽고
나머지는 버린다. 파일이 없으면 비활성(빈 결과)이다. 보강 id·필드 이름으로 분기하지 않는다. 값 모양이 기간(시작·끝 시점 둘과 선택 주기)이면
공통 칸 `period`로도 투영한다. 없음(no_data)과 미확인(결과 없음·failed)은 `period: []`와 칸 없음으로 구별한다.
"""
import calendar
import hashlib
import json
import re
from datetime import date, timedelta
from pathlib import Path

STATUSES = ("ok", "no_data", "failed")
MAX_FIELDS = 8      # 크롤러가 한 항목에 붙이는 필드 상한과 같다
PERIOD_FITS = ("covers", "partial", "coarser_cycle", "ends_before", "starts_after", "unknown")

# 시점 값의 모양: 연, 연월, 연월일, 연 n/m(분기·반기 등 m이 12의 약수). 모양만 보며 필드 이름은 보지 않는다.
_YEAR = r"(1[89]\d{2}|2[01]\d{2})"
_POINT = re.compile(rf"{_YEAR}(?:[.\-/]?(\d{{2}})(?:[.\-/]?(\d{{2}}))?| (\d{{1,2}})/(\d{{1,2}}))?")


def results_path(list_dir, enrichment_id):
    return Path(list_dir) / "enrichments" / str(enrichment_id) / "results.jsonl"


def _scalar(value):
    return value if isinstance(value, (str, int, float)) and not isinstance(value, bool) else None


def _narrow(line):
    """한 줄을 {item_id, status, values, collected_at}로. 모양이 맞지 않으면 None."""
    if not isinstance(line, dict) or not isinstance(line.get("item_id"), (str, int)) or line.get("status") not in STATUSES:
        return None
    rows = []
    for row in line.get("values") if isinstance(line.get("values"), list) else []:
        if isinstance(row, dict):
            rows.append({str(key): kept for key, value in list(row.items())[:MAX_FIELDS] if (kept := _scalar(value)) is not None})
    collected = line.get("collected_at")
    return {"item_id": str(line["item_id"]), "status": line["status"], "values": rows,
            "collected_at": collected[:32] if isinstance(collected, str) else ""}


def _parse(data):
    found = {}
    for text in data.splitlines():
        try:
            item = _narrow(json.loads(text))
        except ValueError:
            continue
        if item:
            found[item["item_id"]] = {"status": item["status"], "values": item["values"],
                                      **({"collected_at": item["collected_at"]} if item["collected_at"] else {})}
    return found


def read_results(list_dir, enrichment_id):
    """항목 ID → {status, values, collected_at}. 같은 항목의 뒤쪽 줄이 앞선 줄을 대신한다. 쓰다 끊긴 줄·모르는 모양은 건너뛴다."""
    try:
        return _parse(results_path(list_dir, enrichment_id).read_bytes())
    except OSError:
        return {}


def read_all(list_dir):
    """목록 폴더의 보강 선언 전부. {id: {"results": 항목별 결과, "digest": 읽은 바이트의 해시}}. 읽을 수 없는 선언은 건너뛴다."""
    found = {}
    for path in sorted((Path(list_dir) / "enrichments").glob("*/results.jsonl")):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        found[path.parent.name] = {"results": _parse(data), "digest": "sha256:" + hashlib.sha256(data).hexdigest()}
    return found


def _point(text):
    """시점 문자열의 (시작일, 끝일). 시점 모양이 아니면 None."""
    match = _POINT.fullmatch(text.strip())
    if not match:
        return None
    year, month, day, nth, of = match.groups()
    try:
        year = int(year)
        if nth:
            nth, of = int(nth), int(of)
            if of < 1 or 12 % of or not 1 <= nth <= of:
                return None
            step = 12 // of
            first, last = (nth - 1) * step + 1, nth * step
            return date(year, first, 1), date(year, last, calendar.monthrange(year, last)[1])
        if month is None:
            return date(year, 1, 1), date(year, 12, 31)
        if day is None:
            return date(year, int(month), 1), date(year, int(month), calendar.monthrange(year, int(month))[1])
        return date(year, int(month), int(day)), date(year, int(month), int(day))
    except ValueError:
        return None


def _period_row(row):
    """값 한 행이 기간 모양이면 {cycle?, start, end}. 시점 둘과 시점이 아닌 문자열 하나 이하일 때만."""
    points, labels = [], []
    for value in row.values():
        text = str(value)
        found = _point(text)
        if found:
            points.append((found, text.strip()))
        elif isinstance(value, str) and 0 < len(text.strip()) <= 20:
            labels.append(text.strip())
        else:
            return None
    if len(points) != 2 or len(labels) > 1:
        return None
    first, second = sorted(points, key=lambda p: p[0])
    result = {"start": first[1], "end": second[1]}
    if labels:
        result["cycle"] = labels[0]
    return result


def period_rows(values):
    """보강 값 행 전체가 기간 모양이면 [{cycle?, start, end}…](행 순서 유지). 하나라도 아니면 None."""
    rows = [_period_row(row) for row in values]
    return rows if rows and all(rows) else None


def bind(rows, enrichments):
    """목록 항목(rows: key→행 dict)에 보강 결과를 붙이고 보강별 범위를 돌려준다.

    행에 `enrichments`{id: {status, values, collected_at}}를 좁혀 담고, 기간 모양으로 확인된 보강이면 `period`·`period_as_of`도 둔다.
    기간 보강은 확인된 항목(ok 전부 기간 모양)이 하나 이상 있고 아닌 항목이 없는 보강이다. 그 보강의 no_data는 `period: []`(자료 없음 확인)이고
    결과가 없거나 failed인 항목은 칸이 없다(미확인). 반환: {id: {ok, no_data, failed, items, period}}.
    """
    for row in rows.values():
        for name in ("enrichments", "period", "period_as_of"):
            row.pop(name, None)
    coverage = {}
    for enrichment_id, loaded in enrichments.items():
        results = loaded["results"]
        counts = {"ok": 0, "no_data": 0, "failed": 0}
        shaped, plain = 0, 0
        for row in rows.values():
            found = results.get(row["item_id"])
            if not found:
                continue
            counts[found["status"]] += 1
            row.setdefault("enrichments", {})[enrichment_id] = found
            if found["status"] == "ok":
                if period_rows(found["values"]):
                    shaped += 1
                else:
                    plain += 1
        is_period = bool(shaped) and not plain
        if is_period:
            for row in rows.values():
                found = (row.get("enrichments") or {}).get(enrichment_id)
                if not found or "period" in row:
                    continue
                if found["status"] == "no_data":
                    row["period"] = []
                elif found["status"] == "ok":
                    row["period"] = period_rows(found["values"])
                    if found.get("collected_at"):
                        row["period_as_of"] = found["collected_at"][:10]
        if counts["ok"] or counts["no_data"] or counts["failed"]:
            coverage[enrichment_id] = {**counts, "items": len(rows), "period": is_period}
    return coverage


# 요청 단위와 표 주기 단위의 굵기(작을수록 잘다). 표 주기가 요청 단위보다 굵으면 그 시점 값은 그 표에 없다.
UNIT_RANK = {"day": 0, "month": 1, "quarter": 2, "half": 3, "year": 4}
_CYCLE_UNIT = {"일": "day", "월": "month", "분기": "quarter", "반기": "half", "년": "year"}
_MULTI_YEAR = re.compile(r"[2-9]\d?\s*년")


def cycle_unit(label, end=""):
    """수록주기 표기의 단위. 모르는 표기(부정기 등)는 None. 표기가 비었으면 끝 시점 모양이 년보다 잘 때만 그 단위(잘다는 증거)."""
    label = str(label or "").strip()
    if label:
        return "year" if _MULTI_YEAR.fullmatch(label) else _CYCLE_UNIT.get(label)
    match = _POINT.fullmatch(str(end).strip())
    if not match:
        return None
    nth, of = match.group(4), match.group(5)
    shape = ({2: "half", 4: "quarter", 12: "month"}.get(int(of)) if nth else
             "day" if match.group(3) else "month" if match.group(2) else "year")
    return shape if shape != "year" else None


def _gate(row, rank):
    """요청 단위(rank)에 이 행의 주기가 쓸 만한가: ok / coarser(표가 더 굵다) / unsure(주기를 모른다). rank가 없으면 보지 않는다."""
    if rank is None:
        return "ok"
    unit = cycle_unit(row.get("cycle"), row.get("end", ""))
    if unit is None:
        return "ok" if rank >= UNIT_RANK["year"] else "unsure"
    return "ok" if UNIT_RANK[unit] <= rank else "coarser"


def fit_facts(periods, requested):
    """요청 기간(`{"start": ISO일, "end": ISO일, "precision"?}`)과 표의 수록 기간 관계와 덧붙일 사실.

    period_fit: covers(요청 전체가 주기가 맞는 한 행 안) · partial(일부만 덮음, 덮는 끝 covered_until·덮는 시작 covered_from을 함께) ·
    coarser_cycle(기간은 맞지만 표 주기가 요청 단위보다 굵다: 연 주기 표에 분기 요청 등) · ends_before·starts_after(모든 행이 요청 밖) ·
    unknown(행이 갈리거나 주기를 몰라 판정 불가, 수록 기간이 없거나 비었을 때). precision이 없는 요청은 주기를 보지 않는다.
    """
    want = date.fromisoformat(requested["start"]), date.fromisoformat(requested["end"])
    rank = UNIT_RANK.get(requested.get("precision"))
    usable, coarse, unsure, relations = [], [], [], set()
    for row in periods or []:
        first, last = _point(row["start"]), _point(row["end"])
        if not first or not last:
            relations.add("unknown")
        elif want[1] < first[0]:
            relations.add("starts_after")
        elif want[0] > last[1]:
            relations.add("ends_before")
        else:
            gate = _gate(row, rank)
            {"ok": usable, "coarser": coarse, "unsure": unsure}[gate].append((row, first[0], last[1]))
    contains = lambda found: [f for f in found if f[1] <= want[0] and want[1] <= f[2]]
    if contains(usable):
        return "covers", {}
    if contains(unsure):
        return "unknown", {}
    if usable:
        merged = []
        for _, low, high in sorted(usable, key=lambda f: f[1]):
            if merged and low <= merged[-1][1] + timedelta(days=1):
                merged[-1][1] = max(merged[-1][1], high)
            else:
                merged.append([low, high])
        if any(low <= want[0] and want[1] <= high for low, high in merged):
            return "unknown", {}      # 한 행은 못 덮고 이어 붙인 행들이 덮는다: 값 호출로 확인
        facts = {}
        latest = max(usable, key=lambda f: f[2])
        earliest = min(usable, key=lambda f: f[1])
        if latest[2] < want[1]:
            facts["covered_until"] = latest[0]["end"]
        if earliest[1] > want[0]:
            facts["covered_from"] = earliest[0]["start"]
        return "partial", facts
    if unsure:
        return "unknown", {}
    if coarse:
        return "coarser_cycle", {}
    return (relations.pop() if len(relations) == 1 else "unknown"), {}


def fit(periods, requested):
    return fit_facts(periods, requested)[0]
