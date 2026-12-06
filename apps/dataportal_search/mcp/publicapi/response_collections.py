"""병렬 목록의 구조 증거를 기록하고 확정 metadata만 행에서 뺀다."""

from __future__ import annotations

import re
from typing import Any

from .value_formats import _NUMBER


def separate_collections(value: Any, roles: dict[str, str], measures: frozenset[str] = frozenset(),
                         non_measures: frozenset[str] = frozenset()) -> tuple[frozenset[int], list[dict]]:
    excluded, notes = set(), []

    def path_key(path):
        return re.sub(r"\[\]", "", path)

    def walk(node, path=""):
        if isinstance(node, list):
            for child in node:
                walk(child, path)
            return
        if not isinstance(node, dict):
            return
        lists = {key: rows for key, rows in node.items()
                 if isinstance(rows, list) and all(isinstance(row, dict) for row in rows)}
        paths = {key: f"{path}.{key}".lstrip(".") for key in lists}
        declared = {key: next((role for source, role in roles.items()
                              if path_key(source) == paths[key]), "unknown") for key in lists}
        for key, rows in lists.items():
            role, evidence, linked = declared[key], "description", []
            if role == "unknown" and len(rows) == 1:
                labels = rows[0]
                named = {name: label for name, label in labels.items() if label != ""}
                # 빈 열은 대응 자료도 비어 있어야 한다. 수치 한 열은 명세 역할까지 확인한다.
                if (len(named) >= 3 and all(isinstance(v, str) and v.strip() and len(v) <= 200
                        and not _NUMBER.fullmatch(v.strip()) for v in named.values())
                        and len(set(named.values())) == len(named)):
                    for other, data in lists.items():
                        if other == key or declared[other] in {"column_labels", "control"} or len(data) < 2:
                            continue
                        if not all(set(row) == set(labels) for row in data):
                            continue
                        if any(row[name] not in ("", None) for name in set(labels) - set(named) for row in data):
                            continue
                        numeric = [name for name in labels if name not in non_measures and all(
                            _NUMBER.fullmatch(str(row[name]).strip()) for row in data)]
                        if len(numeric) >= 2 or (len(numeric) == 1 and numeric[0] in measures
                                and sum(name in non_measures and len({str(row[name]) for row in data}) > 1
                                        for name in named if name not in numeric) >= 2):
                            linked.append(paths[other])
                    if linked:
                        role, evidence = "column_labels", "structure"
            if role == "unknown":
                evidence = "unverified"
            if len(lists) > 1 or role != "unknown":
                note = {"path": paths[key], "role": role, "evidence": evidence, "row_count": len(rows)}
                if role in {"column_labels", "control"}:
                    excluded.update(id(row) for row in rows)
                    note["rows"] = rows
                if linked:
                    note["data_paths"] = linked
                notes.append(note)
            if role not in {"column_labels", "control"}:
                walk(rows, paths[key])
        for key, child in node.items():
            if key not in lists:
                walk(child, f"{path}.{key}".lstrip("."))

    walk(value)
    data_paths = {path for note in notes for path in note.get("data_paths", [])}
    for note in notes:
        if note["path"] in data_paths and note["role"] == "unknown":
            note.update(role="data", evidence="structure")
    return frozenset(excluded), notes
