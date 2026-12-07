"""문서 corpus와 통계를 공유하지 않는 목록 전용 BM25."""
from __future__ import annotations

import copy
import json
import math
import sqlite3
import threading
from collections import Counter
from pathlib import Path

from ..catalog.detail_lists import exclusion, failure_reason, freshness, load_list, read_checked, roots, safe_path, check_file
from ..catalog.enrichment_results import _point, fit_facts
from ..catalog.period_access import fill as fill_period_access
from ..catalog.scope_eligibility import requested_scope
from ..core import config
from ..indexing.detail_list_builder import read_index
from .lexical_retriever import query_tokens
from .relevance import QueryRelevance, path_regions

NOTE = "수집 시각 기준 제목·분류·짧은 설명 낱말 검색이라 놓칠 수 있으며, 여기에 없다고 해당 문서에 없다고 판단하지 마세요. 같은 분류의 다른 항목은 sibling_call 또는 classification_paths의 id로 그 문서의 목록 연산을 확인하세요."
SAME_TITLE_ALTERNATIVE_LIMIT = 3
# 상한 전에 이 배수만큼 제목 묶음을 넓게 받아 재순위·분류 폴더 상한을 적용한다(상위가 수록 기간이 안 맞는 카드나 한 분류 폴더의 파생표로 채워질 수 있다).
PERIOD_POOL_FACTOR = 8
# 요청 기간 밖이거나 표 주기가 요청 단위보다 굵어 그 시점 값이 없는 카드.
OUT_OF_PERIOD = ("ends_before", "starts_after", "coarser_cycle")
# 이 카드는 관련도에 이 배수를 곱해 순서를 매긴다. 기간이 맞아도 주제가 이 띠보다 더 약한 카드는 앞서지 못한다.
OUT_OF_PERIOD_WEIGHT = 0.7
# 질의가 지목한 시도·시군구와 다른 지역이 분류 경로에 발행 지역으로 적힌 카드(다른 도시의 통계)에 곱한다. 같은 자리에서 기간 계수와 함께 쓴다.
REGION_CONFLICT_WEIGHT = 0.7
# 같은 분류 폴더(경로 마디 전체가 같은 표 묶음: 축 조합만 다른 파생표)에서 한 번에 내는 카드 수. 나머지는 대표 카드에 접어 싣는다.
FAMILY_LIMIT = 2
FOLDED_TITLES = 3


def _period_facts(row, list_key, requested, period_lists):
    """카드에 싣는 수록 기간 사실. period는 확인된 항목에만 있고(빈 목록은 자료 없음 확인) 칸이 없으면 미확인이다.
    period_fit은 질의에서 기간이 정해졌고 그 목록에 수록 기간 보강이 있을 때만 낸다."""
    facts = {name: row[name] for name in ("period", "period_as_of") if name in row}
    if requested and ("period" in row or list_key in period_lists):
        facts["period_fit"], extra = fit_facts(row.get("period"), requested)
        facts.update(extra)
    return facts


def _family(row):
    """분류 폴더 묶음 키: 같은 목록에서 분류 경로 마디가 모두 같은 표. 마디가 하나뿐이면 최상위 분류 이름일 뿐이라 묶지 않는다."""
    path = next((p for p in row.get("classification_paths") or [] if p), None)
    if not path or len(path) < 2:
        return None
    return (row["service_id"], row["list_id"], tuple(str(node.get("id")) for node in path))


def _folded_summary(folded, requested, period_lists):
    """대표 카드에 접어 싣는 같은 폴더 형제: 개수·앞선 제목·수록 기간 범위(·요청 기간을 덮는 수)."""
    found = {"count": len(folded), "titles": [" ".join(row["title"].split())[:60] for row, _ in folded[:FOLDED_TITLES]]}
    spans = [(low[0], high[1], span) for row, _ in folded for span in row.get("period") or []
             if (low := _point(span["start"])) and (high := _point(span["end"]))]
    if spans:
        found["period"] = {"start": min(spans, key=lambda v: v[0])[2]["start"], "end": max(spans, key=lambda v: v[1])[2]["end"]}
    if requested:
        found["covering"] = sum(_period_facts(row, list_key, requested, period_lists).get("period_fit") == "covers"
                                for row, list_key in folded)
    return found


def sibling_call(row, item):
    profile = item.manifest["profile"]
    mode = profile["traversal"]
    if mode not in ("tree", "chain"):
        return None
    paths = row.get("classification_paths", [])
    path = next((p for p in paths if p), [])
    paging = profile["paging"]
    params = dict(profile["scope"])
    if mode == "tree":
        if not path:
            return None
        params[profile["tree"]["parent_param"]] = path[-1]["id"]
    else:
        stages = profile.get("stages", [])
        if len(stages) < 2:
            return None
        params.update(stages[-1].get("scope", {}))
        parents = dict(row["identifiers"])
        fields = stages[-2].get("id_fields", [])
        if path and fields:
            try:
                values = [path[-1]["id"]] if len(fields) == 1 else json.loads(path[-1]["id"])
            except (ValueError, TypeError):
                return None
            if not isinstance(values, list) or len(values) != len(fields) or any(not isinstance(v, str) for v in values):
                return None
            for field, value in zip(fields, values):
                parents.setdefault(field, value)
        for name, mapping in stages[-2]["next_params"].items():
            value = parents.get(mapping["field"])
            if value is None:
                return None
            params[name] = value
    params.update({paging["page_param"]: "1", paging["size_param"]: str(paging["size"])})
    return {"service_id": row["service_id"], "operation_id": profile["list_operation_id"], "params": params, "status": "ready"}


class DetailListRetriever:
    def __init__(self):
        self._lock = threading.RLock()
        self._pointer = None
        self._snapshot = None
        self._validated_artifacts = {}
        self._list_metadata = {}

    def _verify_source_artifacts(self, item):
        refs = [item.manifest["rows"], item.manifest["changes"]]
        signature = tuple((ref["sha256"], safe_path(item.root, ref["path"]).stat().st_mtime_ns,
                           safe_path(item.root, ref["path"]).stat().st_size) for ref in refs)
        with self._lock:
            if self._validated_artifacts.get(str(item.root)) != signature:
                for ref in refs:
                    check_file(item.root, ref)
                self._validated_artifacts[str(item.root)] = signature

    def _load(self, output):
        pointer = (output / "current.json").read_bytes()
        with self._lock:
            if self._pointer != (str(output), pointer):
                manifest, records = read_index(output)
                self._snapshot = (manifest, records)
                self._pointer = (str(output), pointer)
                self._list_metadata.clear()
            return self._snapshot

    def search(self, query, *, matches=None, redistributable_only=False, period=None):
        status = {"state": "unavailable", "method": "bm25", "returned": 0, "truncated": False,
                  "excluded_lists": [], "incomplete_lists": 0, "quarantined_lists": [], "collecting_lists": [],
                  "scope": "collected_eligible_lists", "searched_lists": 0, "note": NOTE}
        try:
            source, documents, output = config.DETAIL_LIST_SOURCE_DIR, config.APIDATA_ROOT, config.DETAIL_LIST_STORAGE_DIR
            manifest, records = self._load(Path(output))
            avg = records.average()
            eligible = {}
            relevance = QueryRelevance(query, [])
            requested = (requested_scope(query, [], period)["period"] or {})
            requested = requested if requested.get("resolved") else None
            enriched = manifest.get("enrichment_coverage", {})
            period_lists = {key for key, found in enriched.items() if any(value.get("period") for value in found.values())}
            for root in roots(source):
                try:
                    with self._lock:
                        item = load_list(root, documents, include_rows=False, metadata_cache=self._list_metadata)
                    self._verify_source_artifacts(item)
                    expected = manifest["inputs"].get(item.key)
                    if not expected or expected["input_hash"] != item.input_hash:
                        status["state"] = "out_of_date"
                        status["excluded_lists"].append(exclusion(root, "out_of_date"))
                        continue
                    if item.last_attempt.get("state") in ("running", "failed", "partial"):
                        status["incomplete_lists"] += 1
                    if matches and not matches({"source": item.manifest["source"], **item.facets}):
                        continue
                    if not relevance.in_scope(item.facets):
                        continue
                    if redistributable_only and item.manifest["parent"]["license"].get("redistributable") is not True:
                        # 상한 전에 거른다. 자리를 내지 않고 목록만 알린다(바깥 응답 거름, public_view).
                        status.setdefault("restricted_lists", []).append(
                            {"service_id": f'{item.manifest["source"]}:{item.manifest["api_id"]}', "list_id": item.manifest["list_id"]})
                        continue
                    if item.manifest["coverage"].get("partial") is True:
                        coverage = item.manifest["coverage"]
                        status["collecting_lists"].append({
                            "service_id": f'{item.manifest["source"]}:{item.manifest["api_id"]}', "list_id": item.manifest["list_id"],
                            **{n: coverage[n] for n in ("visited_nodes", "queued_nodes", "max_visited_depth")}})
                    eligible[item.key] = item
                    if item.key in enriched:
                        status.setdefault("enrichment_lists", []).append({
                            "service_id": f'{item.manifest["source"]}:{item.manifest["api_id"]}', "list_id": item.manifest["list_id"],
                            "enrichments": {name: {k: v for k, v in found.items() if k != "period"} for name, found in enriched[item.key].items()}})
                    if item.manifest.get("quarantined", 0):
                        status["quarantined_lists"].append({
                            "service_id": f'{item.manifest["source"]}:{item.manifest["api_id"]}',
                            "list_id": item.manifest["list_id"], "quarantined": item.manifest["quarantined"],
                            "quarantine_reasons": item.manifest.get("quarantine_reasons", {})})
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    status["excluded_lists"].append(exclusion(root, failure_reason(exc)))
                    status["incomplete_lists"] += 1
            if status["state"] != "out_of_date" and eligible:
                status["state"] = "ready"
            status["searched_lists"] = len(eligible)
            tokens = set(query_tokens(query))
            scored = []
            matched_records = {}
            df = records.frequencies(tokens)
            for index, record, length, counter in records.candidates(
                    tokens, query.strip(), eligible=eligible,
                    limit=config.DETAIL_LIST_RESULT_LIMIT * PERIOD_POOL_FACTOR):
                item = eligible.get(record["list_key"])
                if item is None:
                    continue
                row = record["row"]
                score = 0.0
                for token in tokens & counter.keys():
                    frequency = counter[token]
                    idf = math.log(1 + (len(records) - df[token] + 0.5) / (df[token] + 0.5))
                    score += idf * frequency * 2.2 / (frequency + 1.2 * (0.25 + 0.75 * length / (avg or 1)))
                exact = query.strip() in row["identifiers"].values() or query.strip() == row["item_id"]
                if not score and not exact:
                    continue
                matched_records[index] = record
                fields = [name for name, values in record["terms"].items() if tokens.intersection(values)]
                if exact:
                    fields.append("identifier_exact")
                scored.append((not exact, -score, row["key"], index, fields))
            scored.sort(key=lambda v: v[:3])
            grouped, title_counts, alternatives, seen = [], Counter(), {}, set()
            for candidate in scored:
                row = matched_records[candidate[3]]["row"]
                key = (row["service_id"], row["list_id"], " ".join(row["title"].split()))
                identity = (*key, row["item_id"])
                if identity in seen:
                    continue
                seen.add(identity)
                if not title_counts[key]:
                    grouped.append((candidate, key))
                elif title_counts[key] <= SAME_TITLE_ALTERNATIVE_LIMIT:
                    alternatives.setdefault(key, []).append(copy.deepcopy({
                        **{name: row[name] for name in ("service_id", "list_id", "item_id", "detail_call", "license")},
                        **_period_facts(row, matched_records[candidate[3]]["list_key"], requested, period_lists)}))
                title_counts[key] += 1
            if requested or relevance.has_region:
                # 수록 기간이 질의 기간 밖이거나 발행 지역이 질의 지역과 다른 카드는 관련도를 배수만큼 낮춰 순서를 매긴다(주제가 훨씬 강하면 뒤로 밀리지 않는다).
                def rank(entry):
                    record = matched_records[entry[0][3]]
                    weight = 1.0
                    if requested and _period_facts(record["row"], record["list_key"], requested, period_lists).get("period_fit") in OUT_OF_PERIOD:
                        weight *= OUT_OF_PERIOD_WEIGHT
                    if relevance.has_region and relevance.conflicts_with(*path_regions(
                            [n.get("name", "") for p in record["row"].get("classification_paths") or [] for n in p])):
                        weight *= REGION_CONFLICT_WEIGHT
                    return (entry[0][0], entry[0][1] * weight)
                grouped.sort(key=rank)
            # 같은 분류 폴더의 카드는 FAMILY_LIMIT장까지(순위 순, 정확 일치는 제외). 남는 칸은 다른 폴더의 최고점 카드가 채우고 모자라면 접힌 것으로 채운다.
            limit = config.DETAIL_LIST_RESULT_LIMIT
            families = [_family(matched_records[candidate[3]]["row"]) if candidate[0] else None for candidate, _ in grouped]
            taken, chosen = Counter(), []
            for position, family in enumerate(families):
                if len(chosen) < limit and (family is None or taken[family] < FAMILY_LIMIT):
                    chosen.append(position)
                    taken[family] += 1
            chosen += [p for p in range(len(grouped)) if p not in chosen][:limit - len(chosen)]
            chosen.sort()
            status["truncated"] = len(grouped) > len(chosen)
            folded = {}
            for position, family in enumerate(families):
                if family is not None and position not in chosen:
                    record = matched_records[grouped[position][0][3]]
                    folded.setdefault(family, []).append((record["row"], record["list_key"]))
            summarized = set()
            result = []
            for position in chosen:
                (_, score, _, index, fields), title_key = grouped[position]
                record = matched_records[index]
                row = copy.deepcopy(record["row"])
                siblings = sibling_call(row, eligible[record["list_key"]])
                if siblings:
                    row["sibling_call"] = siblings
                row.update(_period_facts(row, record["list_key"], requested, period_lists))
                if isinstance(row.get("data_access"), dict) and row.get("period"):
                    row["data_access"] = fill_period_access(row["data_access"], row["period"], row.get("period_fit"), requested)
                row.pop("enrichments", None)
                row.pop("key", None)
                row.pop("row_hash", None)
                row.pop("identifiers", None)
                if len(row["title"]) > 200:
                    row["title"] = row["title"][:200]
                    row["title_truncated"] = True
                row["freshness"] = freshness(eligible[record["list_key"]], row["collected_at"])
                row["match"] = {"method": "bm25", "score": round(-score, 6), "fields": fields}
                if title_counts[title_key] > 1:
                    row["same_title_count"] = title_counts[title_key]
                    row["same_title_alternatives"] = alternatives[title_key]
                family = families[position]
                if family in folded and family not in summarized:
                    summarized.add(family)
                    row["family_folded"] = _folded_summary(folded[family], requested, period_lists)
                result.append(row)
            status["returned"] = len(result)
            return result, status
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            if not status["excluded_lists"]:
                status["excluded_lists"] = [exclusion(root, "index_unavailable") for root in roots(config.DETAIL_LIST_SOURCE_DIR)]
                status["incomplete_lists"] = sum(not (root / "current.json").is_file() for root in roots(config.DETAIL_LIST_SOURCE_DIR))
            status["note"] = NOTE + " 목록 파생본이 없거나 검증되지 않았습니다."
            return [], status
