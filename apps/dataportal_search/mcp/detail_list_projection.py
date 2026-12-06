"""Search HTTP의 목록 카드만 좁혀 받는다. 원문·의미·허락을 다시 판정하지 않는다."""
from __future__ import annotations

import re
import math
from datetime import datetime

from .doc_types import DOC_TYPES, page_url

NOTE = "제목·분류·짧은 설명 낱말 검색이라 놓칠 수 있으며, 여기에 없다고 해당 문서에 없다고 판단하지 마세요. 같은 분류의 다른 항목은 sibling_call 또는 classification_paths의 id로 그 문서의 목록 연산을 확인하세요."
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_PARAM = re.compile(r"[^\W\d]\w*(?:\[[^\W\d]\w*::[A-Z]+\])?\Z")
_OPERATION = re.compile(r"[A-Za-z_][A-Za-z0-9_.:-]*\Z")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_ID = re.compile(r"[A-Za-z0-9_-]{1,40}\Z")
_FITS = ("covers", "partial", "coarser_cycle", "ends_before", "starts_after", "unknown")
_LIST_FIELDS = ("provider_agency_name", "page_url", "source_operation_id", "collected_at", "coverage", "freshness", "license")
COLLECTING_NOTE = "수집 중이라 일부만 있습니다. 여기에 없다고 자료가 없다고 판단하지 말고 그 문서의 목록 연산으로 직접 찾으세요."


def axes_note(axes):
    """axes 묶음을 한 번만 풀어 쓰는 안내. 카드마다 되풀이하지 않는다."""
    first, last, axis, code = axes["params"][0], axes["params"][-1], axes["axis_field"], axes["code_field"]
    return (f"data_access.axes.params({first}~{last})는 명세가 {first}만 필수로 적었어도 실제로는 표의 분류축 수 N개가 모두"
            f" 필수이고, N보다 적어도 많아도 기관이 거절합니다(N은 표마다 다릅니다). N은 detail_call 응답에서 {axis} 값의 종류 수"
            f"이며 값이 ITEM인 행은 항목(itmId)이라 뺍니다. {axis}가 처음 나온 순서가 {first}, 그다음 인자 순서이고 자료 응답의"
            f" C1, C2... 열과 같은 순서입니다. 인자마다 그 축 행의 {code} 코드나 전부를 뜻하는 ALL을 줍니다. detail_call은"
            f" fields로 {axis}·{code}와 이름 열만 받으면 됩니다."
            f" 자료 호출이 필수 누락으로 거절되면 diagnosis의 axis_param_missing 안내(add_params)를 따르세요.")


# 필요 입력이 남은 카드(data_access)에서 값 호출까지 가는 순서. 카드마다 되풀이하지 않고 상태에 한 번만 싣는다.
DATA_ACCESS_PLAN = [
    {"step": 1, "tool": "call_public_api", "use": "detail_call",
     "do": "메타 호출을 한다. 응답에서 call_frame의 빈 인자(missing_params)에 넣을 분류·항목 코드를 확인한다."
           " 축 인자는 data_access_axes_note가 있으면 그 규칙을 따른다."},
    {"step": 2, "do": "call_frame의 빈 인자를 채운다. 코드를 확신하지 못하면 전부를 뜻하는 값(ALL)으로 두고 받은 행의 코드·이름"
                      " 열로 고른다. period_params는 이미 채워져 있다. period_basis가 requested가 아니면 그 기간은 질의 시점이"
                      " 아니라 표가 수록한 가장 가까운 시점이니, 그 값을 받아 시점을 밝혀 답한다."},
    {"step": 3, "tool": "call_public_api", "use": "data_access",
     "do": "data_access의 service_id·operation_id로 call_frame을 인자로 값을 부른다. 값 없음(NODATA)이면 diagnosis의"
           " set_params 안내(코드를 직접 넣은 축을 ALL로)를 따른다."},
]


def _call_frame(access, supplied=None):
    """값 호출 인자 틀. 명세 필수 인자를 모두 담는다: 카드가 이미 아는 값(식별자·쪽 인자·형식), 채운 기간 인자, 남은 빈 값."""
    frame = dict(supplied or {})
    frame.update(access.get("period_params") or {})
    for name in access.get("missing_params") or []:
        frame.setdefault(name, "")
    return frame


def _safe_params(value):
    if not isinstance(value, dict) or len(value) > 20:
        raise ValueError()
    result = {}
    for name, item in value.items():
        # 조건식 안의 필드도 검사해 인증값·주소를 감싼 인자는 통과시키지 않는다.
        parts = [part.lower().replace("_", "") for part in re.findall(r"\w+", name)] if isinstance(name, str) else []
        if (not isinstance(name, str) or len(name) > 256 or not _PARAM.fullmatch(name)
                or any(part.endswith(("key", "token", "password", "secret"))
                       or part in ("url", "endpoint", "authorization", "headers") for part in parts)
                or not isinstance(item, str) or len(item) > 256 or "://" in item):
            raise ValueError()
        result[name] = item
    return result


def _detail_call(call):
    operation = call["operation_id"]
    if not isinstance(operation, str) or not _OPERATION.fullmatch(operation):
        raise ValueError()
    params = _safe_params(call["params"])
    missing = call.get("missing_params", [])
    if not isinstance(missing, list) or len(missing) > 20 or any(not isinstance(n, str) or len(n) > 256 or not _PARAM.fullmatch(n) for n in missing):
        raise ValueError()
    status = "needs_input" if missing or any(not v for v in params.values()) else call.get("status")
    if status not in ("ready", "needs_input") or not params:
        raise ValueError()
    cross = {}
    if call.get("binding") == "cross_document":
        target = str(call.get("service_id") or "")
        target_source, _, target_id = target.partition(":")
        if target_source not in DOC_TYPES or not target_id.isdigit():
            raise ValueError()
        cross = {"service_id": target, "binding": "cross_document"}
    return {"operation_id": operation, "params": params, "status": status,
            "missing_params": list(dict.fromkeys(missing + [n for n, v in params.items() if not v])), **cross}


def _period(row):
    """수록 기간 사실만 좁혀 싣는다. period 칸이 없으면 미확인이고 빈 목록은 Search가 자료 없음으로 확인한 것이다."""
    found = {}
    period = row.get("period")
    if isinstance(period, list):
        rows = []
        for item in period[:6]:
            if isinstance(item, dict) and all(isinstance(item.get(k), str) and 0 < len(item[k]) <= 24 for k in ("start", "end")):
                cycle = item.get("cycle")
                rows.append({**({"cycle": cycle[:20]} if isinstance(cycle, str) and cycle else {}),
                             "start": item["start"], "end": item["end"]})
        if rows or not period:
            found["period"] = rows
            if isinstance(row.get("period_as_of"), str) and _DATE.fullmatch(row["period_as_of"]):
                found["period_as_of"] = row["period_as_of"]
    if row.get("period_fit") in _FITS:
        found["period_fit"] = row["period_fit"]
        # partial이면 표가 덮는 끝·시작 시점(요청 일부만 덮을 때).
        for name in ("covered_until", "covered_from"):
            if row["period_fit"] == "partial" and isinstance(row.get(name), str) and 0 < len(row[name]) <= 24:
                found[name] = row[name]
    return found


def _family_folded(row):
    """같은 분류 폴더에서 접힌 형제의 개수·앞선 제목·수록 기간 범위."""
    value = row.get("family_folded")
    if not isinstance(value, dict) or type(value.get("count")) is not int or value["count"] < 1:
        return None
    found = {"count": value["count"]}
    titles = value.get("titles")
    if isinstance(titles, list):
        found["titles"] = [t[:60] for t in titles[:3] if isinstance(t, str) and t]
    period = value.get("period")
    if isinstance(period, dict) and all(isinstance(period.get(k), str) and 0 < len(period[k]) <= 24 for k in ("start", "end")):
        found["period"] = {"start": period["start"], "end": period["end"]}
    if type(value.get("covering")) is int and 0 <= value["covering"] <= value["count"]:
        found["covering"] = value["covering"]
    return found


def _enrichment_scope(item):
    """목록의 보강 결과가 일부만 있을 때 보강별 {ok, total}(자료 없음 확인 no_data 포함 건수가 전체보다 적을 때)."""
    result = {}
    for name, found in (item.get("enrichments") if isinstance(item, dict) and isinstance(item.get("enrichments"), dict) else {}).items():
        counts = [found.get(n) if isinstance(found, dict) else None for n in ("ok", "no_data", "items")]
        if (isinstance(name, str) and _ID.fullmatch(name) and all(type(n) is int and n >= 0 for n in counts)
                and counts[0] + counts[1] < counts[2]):
            result[name] = {"ok": counts[0], **({"no_data": counts[1]} if counts[1] else {}), "total": counts[2]}
    return result


def _same_title_alternatives(row):
    values = row.get("same_title_alternatives")
    if not isinstance(values, list):
        return []
    result, seen = [], {row["item_id"]}
    for value in values[:3]:  # Search의 대안 상한과 별개로 HTTP 소비 크기를 제한한다.
        try:
            if value["service_id"] != row["service_id"] or value["list_id"] != row["list_id"]:
                continue
            item_id = value["item_id"]
            if not isinstance(item_id, str) or not item_id or len(item_id) > 5200 or item_id in seen:
                continue
            license_value = value["license"]
            result.append({"service_id": value["service_id"], "list_id": value["list_id"], "item_id": item_id,
                           "detail_call": _detail_call(value["detail_call"]),
                           "license": {"mode": "parent", "redistributable": license_value.get("redistributable") is True,
                                       "license_hash": str(license_value.get("license_hash") or "")[:80]},
                           **_period(value)})
            seen.add(item_id)
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
    return result


_PERIOD_BASIS = ("requested", "latest_covered", "nearest_covered_not_requested", "partial_covered")


def _card(row):
    if not isinstance(row, dict):
        raise ValueError()
    sid = row["service_id"]
    source, sep, api_id = sid.partition(":")
    if not sep or source not in DOC_TYPES or not api_id.isdigit():
        raise ValueError()
    call = _detail_call(row["detail_call"])
    collected_at = row["collected_at"]
    if not isinstance(collected_at, str) or datetime.fromisoformat(collected_at).tzinfo is None:
        raise ValueError()
    title, item_id, list_id = row["title"], row["item_id"], row["list_id"]
    if (not isinstance(title, str) or not title or not isinstance(item_id, str) or not item_id or len(item_id) > 5200
            or not isinstance(list_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", list_id)):
        raise ValueError()
    freshness = row.get("freshness") or {}
    license_value = row.get("license") or {}
    coverage = row.get("coverage") or {}
    source_operation = row["source_operation_id"]
    if not isinstance(source_operation, str) or not _OPERATION.fullmatch(source_operation):
        raise ValueError()
    paths = row.get("classification_paths", [])
    if not isinstance(paths, list) or len(paths) > 3 or any(not isinstance(p, list) or len(p) > 17 for p in paths):
        raise ValueError()
    projected_paths = [[{"id": str(n["id"]), "name": str(n["name"])[:200]} for n in p] for p in paths]
    score = row.get("match", {}).get("score")
    result = {"service_id": sid, "list_id": list_id, "item_id": item_id, "title": title[:200], "note": NOTE,
            **({"title_truncated": True} if len(title) > 200 or row.get("title_truncated") else {}),
            "provider_agency_name": str(row.get("provider_agency_name") or "")[:200], "page_url": page_url(sid),
            "source_operation_id": source_operation, "detail_call": call,
            "dates": {str(k)[:64]: {"value": str(v["value"])[:64], "field": str(v["field"])[:256]}
                      for k, v in row.get("dates", {}).items()},
            "classification_paths": projected_paths, "collected_at": collected_at,
            "coverage": {"scope": _safe_params(coverage.get("scope", {})), "scan_complete": coverage.get("scan_complete") is True,
                         "consistency": str(coverage.get("consistency") or "unverified")[:40]},
            "freshness": {"status": freshness.get("status") if freshness.get("status") in ("within_window", "stale", "unknown") else "unknown",
                          "max_age_seconds": freshness.get("max_age_seconds") if isinstance(freshness.get("max_age_seconds"), (int, float)) else None,
                          "last_refresh_failed": freshness.get("last_refresh_failed") is True,
                          **({"last_attempt_at": str(freshness["last_attempt_at"])[:64]} if freshness.get("last_attempt_at") else {})},
            "license": {"mode": "parent", "redistributable": license_value.get("redistributable") is True,
                        "license_hash": str(license_value.get("license_hash") or "")[:80]},
            "match": {"method": "bm25", "fields": [str(f)[:40] for f in row.get("match", {}).get("fields", [])[:10]],
                      **({"score": score} if isinstance(score, (int, float)) and math.isfinite(score) else {})}}
    result.update(_period(row))
    description = row.get("description")
    if isinstance(description, str) and description:
        result["description"] = description[:160]
        if len(description) > 160:
            result["description_truncated"] = True
    access = row.get("data_access")
    siblings = row.get("sibling_call")
    if siblings is not None:
        if (not isinstance(siblings, dict) or siblings.get("service_id") != sid
                or not _OPERATION.fullmatch(str(siblings.get("operation_id") or ""))):
            raise ValueError()
        result["sibling_call"] = {"service_id": sid, "operation_id": siblings["operation_id"],
                                  "params": _safe_params(siblings["params"]), "status": "ready"}
    if type(row.get("same_title_count")) is int and row["same_title_count"] > 1:
        result["same_title_count"] = row["same_title_count"]
    alternatives = _same_title_alternatives(row)
    if alternatives:
        result["same_title_alternatives"] = alternatives
    folded = _family_folded(row)
    if folded:
        result["family_folded"] = folded
    if isinstance(access, dict):
        target = str(access.get("service_id") or "")
        target_source, _, target_id = target.partition(":")
        if target_source not in DOC_TYPES or not target_id.isdigit() or not _OPERATION.fullmatch(str(access.get("operation_id") or "")):
            raise ValueError()
        result["data_access"] = {"service_id": target, "operation_id": access["operation_id"], "status": "needs_input",
                                 "missing_params": [str(n) for n in access.get("missing_params", []) if _NAME.fullmatch(str(n))][:20],
                                 "note": "분류·항목·기간은 메타 연산에서 확인 후 자료를 조회하세요. 계층·소계·가산 관계는 미확인입니다."}
        # 인증값·주소를 감싼 값은 틀에 싣지 않는다(카드 전체를 거절하지 않고 그 칸만 뺀다).
        supplied = {}
        for name, value in (access.get("supplied_params") or {}).items() if isinstance(access.get("supplied_params"), dict) else ():
            try:
                supplied.update(_safe_params({name: value}))
            except ValueError:
                continue
        supplied = dict(list(supplied.items())[:12])
        found = access.get("period_params")
        if isinstance(found, dict) and found and access.get("period_basis") in _PERIOD_BASIS:
            # 수록기간 보강에서 채운 기간·주기 인자. nearest_covered_not_requested는 질의 시점이 아니라 수록 끝(시작) 시점이다.
            result["data_access"]["period_params"] = {str(n): str(v)[:16] for n, v in list(found.items())[:4]
                                                      if _NAME.fullmatch(str(n))}
            result["data_access"]["period_basis"] = access["period_basis"]
        axes = access.get("axes")
        names = axes.get("params") if isinstance(axes, dict) else None
        if (isinstance(names, list) and 3 <= len(names) <= 16 and all(_NAME.fullmatch(str(n)) for n in names)
                and all(_NAME.fullmatch(str(axes.get(k))) for k in ("axis_field", "code_field"))):
            result["data_access"]["axes"] = {"params": [str(n) for n in names], "axis_field": str(axes["axis_field"]),
                                             "code_field": str(axes["code_field"])}
        frame = _call_frame(result["data_access"], supplied)
        if frame:
            result["data_access"]["call_frame"] = frame
    coverage = result["coverage"]
    if row.get("coverage", {}).get("partial") is True and not coverage["scan_complete"]:
        coverage["partial"] = True
        coverage["extent"] = "partial_traversal"
        for name in ("visited_nodes", "queued_nodes", "max_visited_depth"):
            value = row["coverage"].get(name)
            if type(value) is int and value >= 0:
                coverage[name] = value
    if isinstance(row.get("coverage", {}).get("selected_roots"), list):
        coverage["selected_roots"] = [str(v)[:256] for v in row["coverage"]["selected_roots"]]
        if not coverage.get("partial"):
            coverage["extent"] = "selected_traversal"
    return result


def project_detail_items(payload):
    if "detail_items" not in payload and "detail_items_status" not in payload:
        return {}
    rows, invalid = [], 0
    for raw in (payload.get("detail_items") or [])[:20]:  # HTTP 소비 경계의 크기 상한. 실제 개수는 Search가 정한다.
        try:
            rows.append(_card(raw))
        except (KeyError, ValueError, TypeError, AttributeError):
            invalid += 1
    lists = {}
    scopes = {(str(item.get("service_id")), str(item.get("list_id"))): _enrichment_scope(item)
              for item in (payload.get("detail_items_status") or {}).get("enrichment_lists") or [] if isinstance(item, dict)}
    for row in rows:
        if row["coverage"].get("partial") is True:
            row["partial"] = True
        freshness = row["freshness"]
        if freshness["status"] == "stale" or freshness["last_refresh_failed"]:
            row["stale"] = True
        key = row["service_id"], row["list_id"]
        shared = lists.setdefault(key, {"service_id": key[0], "list_id": key[1], **{name: row[name] for name in _LIST_FIELDS}})
        if scopes.get(key):
            shared["enrichment"] = scopes[key]
        for name in _LIST_FIELDS:
            if row[name] == shared[name]:
                row.pop(name)
        for name in ("note", "match"):
            row.pop(name, None)
        for name in ("dates", "classification_paths"):
            if not row.get(name):
                row.pop(name, None)
        for name in ("detail_call", "sibling_call", "data_access"):
            if name in row and not row[name].get("missing_params"):
                row[name].pop("missing_params", None)
    notes = [row["data_access"]["note"] for row in rows if "data_access" in row]
    access_note = {}
    if notes and all(note == notes[0] for note in notes):
        access_note["data_access_note"] = notes[0]
        for row in rows:
            if "data_access" in row:
                row["data_access"].pop("note")
    axes_notes = {axes_note(row["data_access"]["axes"]) for row in rows if "axes" in row.get("data_access", {})}
    if axes_notes:
        access_note["data_access_axes_note"] = " / ".join(sorted(axes_notes))
    if any("data_access" in row for row in rows):
        access_note["data_access_plan"] = DATA_ACCESS_PLAN
    original = payload.get("detail_items_status") or {}
    collecting = []
    for item in (original.get("collecting_lists") or [])[:100]:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("service_id") or "")
        source, _, api_id = sid.partition(":")
        list_id = item.get("list_id")
        progress = ("visited_nodes", "queued_nodes", "max_visited_depth")
        if (source not in DOC_TYPES or not api_id.isdigit() or not isinstance(list_id, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]+", list_id)
                or any(type(item.get(n)) is not int or item[n] < 0 for n in progress)):
            continue
        collecting.append({"service_id": sid, "list_id": list_id, **{n: item[n] for n in progress}, "note": COLLECTING_NOTE})
    excluded = original.get("excluded_lists", [])
    excluded_count = len(excluded) if isinstance(excluded, list) else excluded if isinstance(excluded, int) else 0
    state = original.get("state")
    quarantined = []
    for item in original.get("quarantined_lists", [])[:100]:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("service_id", ""))
        source, _, api_id = sid.partition(":")
        count = item.get("quarantined")
        list_id = item.get("list_id")
        if (source not in DOC_TYPES or not api_id.isdigit() or not isinstance(list_id, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]+", list_id) or type(count) is not int or count < 1):
            continue
        reasons = item.get("quarantine_reasons") or {}
        quarantined.append({"service_id": sid, "list_id": list_id, "quarantined": count,
                            "quarantine_reasons": {n: reasons[n] for n in ("privacy_review", "invalid_metadata_field")
                                                   if type(reasons.get(n)) is int and reasons[n] > 0}})
    return {"detail_items": rows, "detail_items_status": {
        "state": state if state in ("ready", "unavailable", "out_of_date") else "unavailable", "method": "bm25",
        "scope": "collected_eligible_lists", "searched_lists": original.get("searched_lists", 0) if isinstance(original.get("searched_lists", 0), int) else 0,
        "returned": len(rows), "truncated": original.get("truncated") is True,
        "excluded_lists": excluded_count,
        "incomplete_lists": original.get("incomplete_lists", 0) if isinstance(original.get("incomplete_lists", 0), int) else 0,
        "quarantined_lists": quarantined, "invalid_items": invalid, "note": NOTE,
        "lists": list(lists.values()), "collecting_lists": collecting, **access_note}}
