"""crawler 공개 목록을 Search 타입으로 좁히고 상위 문서·공급 관계에 결속한다.

파일 계약을 소비하며 crawler를 import하지 않는다. 원자 파일·해시는 이 경계 안에서 검증한다.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..core import config
from ..core.service_id import to_canonical
from .axis_access import axes as axis_axes
from .semantics import document_facets
from .semantics_providers import _sibling_provider
from .semantics_values import normalize, callable_kind
from .semantics_values import is_key_param

VERSION = 1


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def digest(value):
    return byte_digest(encode(value))


def byte_digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def safe_path(root, relative):
    root = Path(root).resolve()
    path = (root / relative).resolve()
    if Path(relative).is_absolute() or path == root or root not in path.parents:
        raise ValueError("unsafe_path")
    return path


def read_checked(root, ref):
    data = safe_path(root, ref["path"]).read_bytes()
    if byte_digest(data) != ref["sha256"] or "bytes" in ref and len(data) != ref["bytes"]:
        raise ValueError("checksum_mismatch")
    return data


def check_file(root, ref):
    path = safe_path(root, ref["path"])
    hasher, size = hashlib.sha256(), 0
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(block)
            size += len(block)
    if "sha256:" + hasher.hexdigest() != ref["sha256"] or "bytes" in ref and size != ref["bytes"]:
        raise ValueError("checksum_mismatch")
    return path


def list_key(source, api_id, list_id):
    return f"{source}:{api_id}/{list_id}"


def operation_id(op):
    return op.get("operation_id") or str(op.get("path", "")).rstrip("/").rsplit("/", 1)[-1]


def _operation(operations, name):
    found = [o for o in operations if operation_id(o) == name]
    if len(found) != 1:
        raise ValueError("target_binding_changed")
    return found[0]


@dataclass
class DetailList:
    key: str
    root: Path
    input_hash: str
    manifest: dict
    facets: dict
    rows: list[dict]
    last_attempt: dict


def _validate_binding(manifest, parent_bytes, document_root):
    raw = json.loads(parent_bytes)
    parent = manifest["parent"]
    source, api_id = manifest["source"], manifest["api_id"]
    if source not in config.API_SOURCES or not re.fullmatch(r"[0-9]+", api_id):
        raise ValueError("parent_identity_changed")
    if raw.get("api_id") != api_id or raw.get("api_type") != source:
        raise ValueError("parent_identity_changed")
    spec = raw.get("api_spec") or {}
    license_value = raw.get("info", {}).get("license") or {}
    if (byte_digest(parent_bytes) != parent["checksum"] or digest(spec) != parent["api_spec_hash"]
            or digest(license_value) != parent["license_hash"]):
        raise ValueError("parent_changed")
    profile = manifest["profile"]
    if (digest(profile) != manifest["profile_hash"] or profile["api_spec_hash"] != parent["api_spec_hash"]
            or any(profile[k] != manifest[k] for k in ("source", "api_id", "list_id", "scope"))):
        raise ValueError("profile_binding_changed")
    mode = profile.get("traversal")
    if mode not in ("flat", "tree", "chain"):
        raise ValueError("unsupported_traversal")
    ops = spec.get("operations", [])
    by_id = {operation_id(o): o for o in ops}
    targets = {}
    for name in ("detail_target", "data_target"):
        target = profile.get(name)
        if not target:
            continue
        snapshot = manifest["targets"][name]
        target_path = f'{target["source"]}/{target["api_id"]}.json'
        if snapshot["path"] != target_path or target["source"] not in config.API_SOURCES:
            raise ValueError("target_binding_changed")
        target_bytes = safe_path(document_root, target_path).read_bytes()
        target_raw = json.loads(target_bytes)
        if (target_raw.get("api_id") != target["api_id"] or target_raw.get("api_type") != target["source"]
                or byte_digest(target_bytes) != snapshot["checksum"]
                or digest(target_raw.get("api_spec")) != target["api_spec_hash"]
                or target["api_spec_hash"] != snapshot["api_spec_hash"]):
            raise ValueError("target_binding_changed")
        targets[name] = target_raw
    listing = by_id[profile["list_operation_id"]]
    target_ops = targets.get("detail_target", raw)["api_spec"]["operations"]
    detail = _operation(target_ops, profile["detail_operation_id"])
    if listing is detail:
        raise ValueError("provider_cycle")
    for op in (listing, detail):
        if not callable_kind(op.get("url", ""), op.get("method", ""), op.get("request_params", [])):
            raise ValueError("not_callable")
    # 상세에서 선택이라고 쓴 식별자도 검토된 매핑에 있으면 같은 의미 판정으로 확인한다.
    for param, mapping in profile["detail_params"].items():
        if "field" not in mapping:
            continue
        if mode == "flat" and not targets:
            # 조건식 쿼리도 명세의 같은 출력 식별자에 결속한다. 연산·기관별 분기는 없다.
            condition = re.fullmatch(r"cond\[([^\[\]:]+)::EQ\]", param)
            supplied_name = condition[1] if condition else param
            found = _sibling_provider(detail, ops, normalize(supplied_name))
            if not found or found[0] is not listing or normalize(found[1]["field"]) != normalize(mapping["field"].rsplit(".", 1)[-1]):
                raise ValueError("provider_mismatch")
        else:
            supplied_fields = {normalize(f.get("name", "")) for f in listing.get("response_fields", [])}
            if normalize(mapping["field"].rsplit(".", 1)[-1]) not in supplied_fields or mapping["field"] not in profile["fields"]["identifiers"]:
                raise ValueError("provider_mismatch")
    fixed = profile["scope"]
    supplied = set(fixed) | {profile["paging"]["page_param"], profile["paging"]["size_param"]}
    if mode == "tree":
        supplied.add(profile["tree"]["parent_param"])
    elif mode == "chain":
        supplied.update(profile["stages"][-2]["next_params"])
        for index, stage in enumerate(profile["stages"][:-1]):
            current, after = by_id[stage["operation_id"]], by_id[profile["stages"][index + 1]["operation_id"]]
            fields = {f.get("name") for f in current.get("response_fields", [])}
            inputs = {p["name"] for p in after.get("request_params", [])}
            if any(m["field"] not in fields or n not in inputs for n, m in stage["next_params"].items()):
                raise ValueError("provider_mismatch")
    for p in listing.get("request_params", []):
        if p.get("required") and not is_key_param(p["name"]) and p["name"] not in supplied:
            raise ValueError("unresolved_list_input")
    mapped = profile["detail_params"]
    detail_names = {p["name"] for p in detail.get("request_params", [])}
    if set(mapped) - detail_names or any(is_key_param(n) for n in mapped):
        raise ValueError("unsafe_detail_params")
    for value in mapped.values():
        if (set(value) not in ({"field"}, {"value"}) or "value" in value
                and (not isinstance(value["value"], str) or not value["value"]
                     or len(value["value"]) > 256 or "://" in value["value"])):
            raise ValueError("unsafe_detail_params")
    for p in detail.get("request_params", []):
        if p.get("required") and not is_key_param(p["name"]) and p["name"] not in mapped:
            raise ValueError("unresolved_detail_input")
    if "data_target" in targets:
        data_target = profile["data_target"]
        data_op = _operation(targets["data_target"]["api_spec"]["operations"], data_target["operation_id"])
        if set(data_target["params"]) - {p["name"] for p in data_op.get("request_params", [])}:
            raise ValueError("target_binding_changed")
        for name, value in data_target["params"].items():
            if (is_key_param(name) or set(value) not in ({"field"}, {"value"})
                    or "field" in value and value["field"] not in profile["fields"]["identifiers"]
                    or "value" in value and (not isinstance(value["value"], str) or not value["value"]
                                             or len(value["value"]) > 256 or "://" in value["value"])):
                raise ValueError("unsafe_detail_params")
    return raw, profile, listing, detail, targets


def _narrow_row(row, manifest, raw, profile, listing, detail, targets):
    if (row.get("schema_version") != VERSION or any(row.get(k) != manifest[k] for k in ("source", "api_id", "list_id"))
            or row.get("origin", {}).get("operation_id") != profile["list_operation_id"]
            or row.get("detail", {}).get("operation_id") != profile["detail_operation_id"]):
        raise ValueError("row_binding_changed")
    stable = {k: v for k, v in row.items() if k not in ("row_hash", "collected_at", "origin")}
    stable["origin"] = {k: v for k, v in row["origin"].items() if k != "params"}
    if digest(stable) != row["row_hash"]:
        raise ValueError("row_hash_mismatch")
    identifiers = row["identifiers"]
    if set(identifiers) != set(profile["fields"]["identifiers"]):
        raise ValueError("identifier_missing")
    for value in identifiers.values():
        if not isinstance(value, str) or not value or len(value) > 256:
            raise ValueError("invalid_identifier")
    item_id = (next(iter(identifiers.values())) if len(identifiers) == 1 else
               json.dumps([identifiers[k] for k in profile["fields"]["identifiers"]], ensure_ascii=False, separators=(",", ":")))
    if row["item_id"] != item_id:
        raise ValueError("identifier_changed")
    params = {n: identifiers[m["field"]] if "field" in m else str(m["value"]) for n, m in profile["detail_params"].items()}
    if row["detail"]["params"] != params or len(params) > 20:
        raise ValueError("detail_mapping_changed")
    request_names = {p["name"] for p in detail.get("request_params", [])}
    if set(params) - request_names or any(normalize(n) in {"servicekey", "apikey", "authkey", "key", "url"} for n in params):
        raise ValueError("unsafe_detail_params")
    title, agency = row["title"], row.get("agency", "")
    if not isinstance(title, str) or not title or len(title) > 512 or not isinstance(agency, str) or len(agency) > 200:
        raise ValueError("invalid_metadata")
    inherited = raw.get("info", {}).get("license") or {}
    ref = row.get("license_ref", {})
    if ref.get("license_hash") != manifest["parent"]["license_hash"] or ref.get("parent_checksum") != manifest["parent"]["checksum"]:
        raise ValueError("row_license_changed")
    sid = to_canonical(manifest["api_id"], manifest["source"])
    paths = row.get("classification_paths", [])
    if (not isinstance(paths, list) or len(paths) > 3 or any(not isinstance(p, list) or len(p) > 17 for p in paths)
            or any(not isinstance(n.get("id"), str) or not n["id"] or len(n["id"]) > 256
                   or not isinstance(n.get("name"), str) or len(n["name"]) > 512 for p in paths for n in p)):
        raise ValueError("invalid_classification_paths")
    description = row.get("description", "")
    if not isinstance(description, str) or len(description) > 720:
        raise ValueError("invalid_metadata")
    call = {"operation_id": profile["detail_operation_id"], "params": params, "status": "ready", "missing_params": []}
    if "detail_target" in targets:
        target = profile["detail_target"]
        if any(row["detail"].get(k) != target[k] for k in ("source", "api_id")):
            raise ValueError("target_binding_changed")
        call.update(binding="cross_document", service_id=to_canonical(target["api_id"], target["source"]))
    result = {"key": list_key(manifest["source"], manifest["api_id"], manifest["list_id"]) + "/" + item_id,
            "row_hash": row["row_hash"], "identifiers": identifiers,
            "service_id": sid, "list_id": manifest["list_id"], "item_id": item_id, "title": title,
            "provider_agency_name": agency, "page_url": f'https://www.data.go.kr/data/{manifest["api_id"]}/openapi.do',
            "source_operation_id": profile["list_operation_id"],
            "detail_call": call,
            "dates": {k: {"value": str(v["value"]), "field": str(v["field"])} for k, v in row.get("dates", {}).items()},
            "classification_paths": paths, "collected_at": row["collected_at"],
            "coverage": {**manifest["coverage"], "consistency": manifest["consistency"]},
            "license": {"mode": "parent", "redistributable": inherited.get("redistributable") is True,
                        "license_hash": manifest["parent"]["license_hash"]}}
    if description:
        result["description"] = description
    if "data_target" in targets:
        target = profile["data_target"]
        op = _operation(targets["data_target"]["api_spec"]["operations"], target["operation_id"])
        supplied = {n: identifiers[m["field"]] if "field" in m else str(m["value"]) for n, m in target["params"].items()}
        missing = [p["name"] for p in op["request_params"] if p.get("required") and not is_key_param(p["name"]) and p["name"] not in supplied]
        result["data_access"] = {"service_id": to_canonical(target["api_id"], target["source"]),
                                 "operation_id": target["operation_id"], "status": "needs_input", "missing_params": missing,
                                 "supplied_params": supplied,
                                 "note": "분류·항목 값은 메타 상세에서, 기간·주기는 메타 연산에서 확인한 뒤 자료를 조회하세요. 계층·소계·가산 관계는 미확인입니다."}
        found = axis_axes(op["request_params"], detail.get("response_fields"))
        if found:
            result["data_access"]["axes"] = found
    return result


SEARCH_MANIFEST_FIELDS = (
    "schema_version", "state", "source", "api_id", "list_id", "generation", "run_id", "scope",
    "profile", "profile_hash", "parent", "targets", "coverage", "rows", "changes", "published_rows",
    "consistency", "max_age_seconds", "quarantined", "quarantine_reasons",
)


def _checked_metadata(root, ref, cache, kind, fields):
    # 캐시가 있으면 한 번 바이트·해시를 확인한 장부는 파일의 크기·수정 시각·파일 번호가 그대로인 동안 다시 읽지 않는다.
    # 큰 장부를 검색마다 다시 해시하면 질의당 수백 ms가 든다. 수집 도구가 다시 쓰면 수정 시각이 바뀌어 다시 확인한다.
    # 크기·수정 시각까지 되돌린 변조는 놓친다(api_storage 쓰기 권한이 있어야 하는 일이라 받아들인 한계다).
    key = (str(root), kind)
    cached = cache.get(key) if cache is not None else None
    signature = None
    if cache is not None:
        stat = safe_path(root, ref["path"]).stat()
        signature = (stat.st_size, stat.st_mtime_ns, stat.st_ino)
        if cached is not None and cached[0] == ref["sha256"] and cached[2] == signature:
            return cached[1]
    data = read_checked(root, ref)
    if cached is not None and cached[0] == ref["sha256"]:
        cache[key] = ref["sha256"], cached[1], signature
        return cached[1]
    parsed = json.loads(data)
    if cache is None or not isinstance(parsed, dict):
        return parsed
    value = {name: parsed[name] for name in fields if name in parsed}
    cache[key] = ref["sha256"], value, signature
    return value


def load_list(root, document_root, *, include_rows=True, metadata_cache=None):
    root, document_root = Path(root), Path(document_root)
    partial = not (root / "current.json").exists()
    pointer = json.loads((root / ("partial.json" if partial else "current.json")).read_bytes())
    manifest = _checked_metadata(root, pointer, metadata_cache if not include_rows else None,
                                 "manifest", SEARCH_MANIFEST_FIELDS)
    coverage = manifest.get("coverage", {})
    if (manifest.get("schema_version") != VERSION
            or not partial and (manifest.get("state") != "complete" or coverage.get("scan_complete") is not True)
            or partial and (manifest.get("state") != "partial" or coverage.get("scan_complete") is not False
                            or coverage.get("partial") is not True or manifest.get("profile", {}).get("partial_publish") is not True
                            or manifest["profile"].get("traversal") not in ("tree", "chain")
                            or any(type(coverage.get(k)) is not int or coverage[k] < 0
                                   for k in ("visited_nodes", "queued_nodes", "max_visited_depth")))):
        raise ValueError("not_complete")
    if (root.name, root.parent.name, root.parent.parent.name) != (manifest["list_id"], manifest["api_id"], manifest["source"]):
        raise ValueError("list_path_changed")
    expected = f'{manifest["source"]}/{manifest["api_id"]}.json'
    if manifest["parent"]["path"] != expected:
        raise ValueError("parent_path_changed")
    parent_bytes = safe_path(document_root, expected).read_bytes()
    raw, profile, listing, detail, targets = _validate_binding(manifest, parent_bytes, document_root)
    rows = []
    if include_rows:
        stored = [json.loads(line) for line in read_checked(root, manifest["rows"]).splitlines()]
        read_checked(root, manifest["changes"])
        if len(stored) != manifest["published_rows"]:
            raise ValueError("row_count_mismatch")
        rows = [_narrow_row(r, manifest, raw, profile, listing, detail, targets) for r in stored]
        if len({r["key"] for r in rows}) != len(rows):
            raise ValueError("duplicate_key")
    last = {}
    if (root / "last_attempt.json").is_file():
        last = json.loads((root / "last_attempt.json").read_bytes())
        if last.get("manifest"):
            attempt = _checked_metadata(root, last["manifest"], metadata_cache,
                                        "attempt", ("run_id", "state", "stop_kind"))
            if (attempt["run_id"] != last["run_id"] or attempt["state"] != last["state"]
                    or attempt.get("stop_kind") != last.get("stop_kind")):
                raise ValueError("last_attempt_changed")
        last = {k: last.get(k) for k in ("state", "finished_at", "reason", "stop_kind")}
    facets = {**document_facets(raw["api_spec"]["operations"]), "source": manifest["source"],
              "title": raw.get("info", {}).get("목록명", ""), "provider": raw.get("info", {}).get("제공기관", "")}
    return DetailList(list_key(manifest["source"], manifest["api_id"], manifest["list_id"]), root,
                      pointer["sha256"], manifest, facets, rows, last)


def roots(source_root):
    source_root = Path(source_root)
    return sorted({p.parent for pattern in ("*/*/*/current.json", "*/*/*/partial.json", "*/*/*/last_attempt.json")
                   for p in source_root.glob(pattern)})


def exclusion(root, reason):
    return {"service_id": f"{root.parent.parent.name}:{root.parent.name}", "list_id": root.name, "reason": reason}


def failure_reason(exc):
    known = {"unsafe_path", "checksum_mismatch", "parent_identity_changed", "parent_changed", "profile_binding_changed",
             "unsupported_traversal", "provider_cycle", "provider_mismatch", "not_callable", "unresolved_list_input",
             "unresolved_detail_input", "row_binding_changed", "row_hash_mismatch", "identifier_missing", "invalid_identifier",
             "identifier_changed", "detail_mapping_changed", "unsafe_detail_params", "invalid_metadata", "row_license_changed",
             "not_complete", "list_path_changed", "parent_path_changed", "row_count_mismatch", "duplicate_key", "last_attempt_changed"}
    known.update({"target_binding_changed", "invalid_classification_paths"})
    return str(exc) if isinstance(exc, ValueError) and str(exc) in known else "input_invalid_or_incomplete"


def freshness(item, collected_at):
    maximum = item.manifest.get("max_age_seconds")
    status = "unknown"
    if maximum is not None:
        elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(collected_at)).total_seconds()
        status = "within_window" if elapsed <= maximum else "stale"
    failed = item.last_attempt.get("state") in ("failed", "partial")
    if (item.manifest["coverage"].get("partial") is True and item.last_attempt.get("state") == "partial"
            and item.last_attempt.get("stop_kind") == "limit"):
        failed = False
    return {"status": status, "max_age_seconds": maximum, "last_refresh_failed": failed,
            **({"last_attempt_at": item.last_attempt.get("finished_at"), "last_attempt_reason": item.last_attempt.get("reason")} if failed else {})}
