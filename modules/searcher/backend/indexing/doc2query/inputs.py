"""색인과 같은 인벤토리에서 짧고 비식별화한 입력을 만든다."""
import hashlib
import json
import random
import re
from collections import defaultdict

from ...catalog.file_profiles import file_profiles
from ...catalog.source_inventory import build_flat_file_index, source_of
from ...core.service_id import to_canonical


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


# 값의 모양과 보안·개인정보 역할만 본다. 문서/기관별 규칙은 없다.
_PRIVATE_LABEL = re.compile(
    r"인증|비밀번호|암호|토큰|서비스\s*키|성명|생년월일|주민등록|여권|계좌|연락처|전화|이메일|"
    r"password|secret|token|(?:api|service)[_ -]?key|authorization|e-?mail|phone|full[_ -]?name", re.I
)
_PRIVATE_ASSIGNMENT = re.compile(
    r'''["']?(?:''' + _PRIVATE_LABEL.pattern + r''')["']?\s*[:=]\s*(?:"[^"]*"|'[^']*'|[^\s,;}\]]+)''', re.I
)
_PRIVATE_VALUE = re.compile(
    r"https?://\S+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|"
    r"(?<!\d)\d{6}[- ]?[1-8]\d{6}(?!\d)|"
    r"(?<!\d)(?:\+82[- .]?)?0\d{1,2}[- .]?\d{3,4}[- .]?\d{4}(?!\d)|"
    r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)|"
    r"(?<![\w가-힣])(?:[A-Za-z0-9_+/=%-]{24,})(?![\w가-힣])|"
    r"(?:Bearer\s+\S+)|(?:[\w-]*(?:key|token|secret|password|인증키|비밀번호|토큰)[\w-]*\s*[:=]\s*\S+)", re.I
)


def safe_text(value, limit=200):
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    text = re.sub(r"<[^>]*>", " ", str(value))
    text = _PRIVATE_ASSIGNMENT.sub("[가림]", text)
    return " ".join(_PRIVATE_VALUE.sub("[가림]", text).split())[:limit]


def make_input(doc, source):
    info = doc.get("info") or {}
    info = info if isinstance(info, dict) else {}
    spec = doc.get("api_spec") or {}
    operations = spec.get("operations") or [] if isinstance(spec, dict) else []
    fields = []
    for op in operations:
        if not isinstance(op, dict):
            continue
        for field in op.get("response_fields") or []:
            if not isinstance(field, dict):
                continue
            name, description = safe_text(field.get("name")), safe_text(field.get("description"))
            if name and not _PRIVATE_LABEL.search(name + " " + description):
                row = {"name": name, "description": description}
                if row not in fields and len(fields) < 20:
                    fields.append(row)
    profiles = []
    # 입력 크기는 문서당 3개 표·합계 3행·20개 열로 제한한다.
    remaining_rows = 3
    names = {field["name"] for field in fields}
    for profile in file_profiles(doc, source):
        if profile["status"] != "ok" or len(profiles) == 3:
            continue
        allowed = []
        for column in profile["columns"]:
            name = column["name"]
            if _PRIVATE_LABEL.search(name) or safe_text(name) != name:
                continue
            if name not in names and len(names) < 20:
                names.add(name)
                fields.append({"name": name, "description": ""})
            if name in names:
                allowed.append(name)
        sample = profile["sample_rows"]
        positions = [(i, name) for i, name in enumerate(sample["columns"]) if name in allowed]
        rows = [{name: safe_text(row[i]) for i, name in positions if i < len(row)}
                for row in sample["rows"][:remaining_rows]]
        rows = [row for row in rows if any(row.values())]
        remaining_rows -= len(rows)
        constants = {}
        for column in profile["columns"]:
            name = column["name"]
            if name in allowed and name in profile["constant_columns"]:
                values = [safe_text(item["value"]) for item in column["top_values"]]
                if not values:
                    values = [row[name] for row in rows if row.get(name)]
                constants[name] = list(dict.fromkeys(values))[:5]
        profiles.append({"mode": profile["mode"], "observed_rows": profile["observed_rows"],
                         "sample_rows": rows, "constant_columns": constants})
    raw_rows = str(info.get("전체 행", info.get("전체행", ""))).replace(",", "").strip()
    payload = {
        "service_id": to_canonical(str(doc["api_id"]), source),
        "title": safe_text(info.get("목록명")), "provider": safe_text(info.get("제공기관")),
        "category": safe_text(info.get("분류체계")), "description": safe_text(info.get("설명"), 1200),
        "response_fields": fields, "declared_spatial": safe_text(info.get("공간범위")),
        "declared_temporal": safe_text(info.get("시간범위")),
        "total_rows": int(raw_rows) if raw_rows.isdigit() else None, "file_profiles": profiles,
    }
    return {**payload, "input_sha256": sha256(canonical(payload))}


def read_inputs(errors=None):
    """get_apidata_files와 같은 build_flat_file_index를 사용한다(무거운 빌더 import 없음)."""
    if errors is None:
        errors = []
    for path in sorted(build_flat_file_index().values()):
        try:
            yield make_input(json.loads(path.read_text(encoding="utf-8")), source_of(path))
        except (ValueError, TypeError, KeyError, OSError):
            errors.append(path.name)  # 원문/예외 문자열은 키를 포함할 수 있어 기록하지 않는다.


def stratified_sample(inputs, count, seed):
    if count is None or count >= len(inputs):
        return inputs
    groups = defaultdict(list)
    for row in sorted(inputs, key=lambda row: row["service_id"]):
        groups[row["service_id"].split(":", 1)[0]].append(row)
    rng = random.Random(seed)
    for rows in groups.values():
        rng.shuffle(rows)
    # 비례 배정 + 가장 큰 나머지. N이 유형 수 이상이면 각 유형을 하나 이상 뽑는다.
    quotas = {key: 1 if count >= len(groups) else 0 for key in groups}
    for _ in range(count - sum(quotas.values())):
        key = max((key for key in groups if quotas[key] < len(groups[key])),
                  key=lambda key: (count * len(groups[key]) / len(inputs) - quotas[key], key))
        quotas[key] += 1
    return sorted([row for key, rows in groups.items() for row in rows[:quotas[key]]],
                  key=lambda row: row["service_id"])
