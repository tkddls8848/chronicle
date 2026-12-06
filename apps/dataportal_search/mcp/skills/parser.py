"""SKILL.md 한 장을 :class:`~dataportal_search.mcp.skills.model.Skill`로 읽는다.

형식은 파일 맨 위 frontmatter(``---`` 두 줄 사이)와 그 아래 본문이다. frontmatter는
``name``·``title``·``description``·``kind``·``triggers``·``service_ids``·``requires``를 읽는다.
본문은 그대로 ``instructions``가 된다. kind=playbook은 트리거·문서 결속 없이 이름으로 읽는다.
사용자 스킬은 kind 생략 시 기존 skill 형식이며 triggers가 필요하다. requires는 선택이다.

PyYAML이 있으면 그걸 쓰고 없으면 같은 모양을 읽는 최소 파서로 내려간다. 스킬 파일은
``key: 값``과 ``- 항목`` 두 문법만 쓰기로 정해 두었으므로 두 경로의 결과가 같다.
"""

from __future__ import annotations

import re
from pathlib import Path

from ..doc_types import DOC_TYPES
from .model import Skill

try:  # 설치돼 있으면 쓴다. 없다고 스킬을 못 읽지는 않는다.
    import yaml as _yaml
except ImportError:  # pragma: no cover - 설치 여부에 따른 분기
    _yaml = None

FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
NAME = re.compile(r"\A[a-z0-9][a-z0-9_-]*\Z")
SERVICE_ID = re.compile(r"\A(" + "|".join(DOC_TYPES) + r"):[0-9]+\Z")

LIST_FIELDS = ("triggers", "service_ids", "requires")
# 스킬이 기댈 수 있는 다른 MCP 서버.
KNOWN_REQUIRES = ("dataportal_action",)
TEXT_FIELDS = ("name", "title", "description")


class SkillFormatError(ValueError):
    """SKILL.md가 형식을 지키지 않았다. 레지스트리는 이 파일을 건너뛴다."""


def parse_skill(path: Path) -> Skill:
    """파일 하나를 읽어 스킬로 만든다. 형식이 틀리면 :class:`SkillFormatError`."""

    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise SkillFormatError(f"파일을 읽을 수 없다: {error}") from error
    return parse_skill_text(raw, source=str(path))


def parse_skill_text(raw: str, *, source: str) -> Skill:
    """SKILL.md 본문 문자열을 스킬로 만든다."""

    match = FRONTMATTER.match(raw.lstrip("﻿"))
    if match is None:
        raise SkillFormatError("맨 위 --- frontmatter 블록이 없다")
    fields = _load_frontmatter(match.group(1))
    instructions = raw[match.end():].strip()
    if not instructions:
        raise SkillFormatError("본문(instructions)이 비어 있다")

    values = {}
    for key in TEXT_FIELDS:
        value = fields.get(key)
        if not isinstance(value, str) or not value.strip():
            raise SkillFormatError(f"{key} 값이 없다")
        values[key] = value.strip()
    if not NAME.match(values["name"]):
        raise SkillFormatError(f"name은 소문자 슬러그여야 한다: {values['name']!r}")

    kind = fields.get("kind", "skill")
    if kind not in ("skill", "playbook"):
        raise SkillFormatError("kind는 skill 또는 playbook이어야 한다")
    lists = {key: _as_tuple(key, fields.get(key)) for key in LIST_FIELDS}
    if kind == "skill" and not lists["triggers"]:
        raise SkillFormatError("triggers가 비어 있다")
    if kind == "playbook" and any(lists[key] for key in ("triggers", "service_ids")):
        raise SkillFormatError("playbook은 triggers·service_ids로 선택하지 않는다")
    for service_id in lists["service_ids"]:
        if not SERVICE_ID.match(service_id):
            raise SkillFormatError(f"service_id 형식이 아니다: {service_id!r}")
    for server in lists["requires"]:
        if server not in KNOWN_REQUIRES:
            raise SkillFormatError(f"requires는 {', '.join(KNOWN_REQUIRES)} 중 하나여야 한다: {server!r}")

    return Skill(
        name=values["name"],
        title=values["title"],
        description=values["description"],
        triggers=lists["triggers"],
        service_ids=lists["service_ids"],
        requires=lists["requires"],
        instructions=instructions,
        source=source,
        kind=kind,
    )


def _as_tuple(key: str, value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise SkillFormatError(f"{key}는 '- 항목' 목록이어야 한다")
    items = []
    for item in value:
        if not isinstance(item, (str, int)):
            raise SkillFormatError(f"{key} 항목이 한 줄 값이 아니다")
        text = str(item).strip()
        if text and text not in items:
            items.append(text)
    return tuple(items)


def _load_frontmatter(block: str) -> dict[str, object]:
    if _yaml is not None:
        try:
            loaded = _yaml.safe_load(block)
        except _yaml.YAMLError as error:
            raise SkillFormatError(f"frontmatter를 읽을 수 없다: {error}") from error
        if loaded is None:
            return {}
        if not isinstance(loaded, dict):
            raise SkillFormatError("frontmatter가 key: value 묶음이 아니다")
        return {str(key): value for key, value in loaded.items()}
    return _load_frontmatter_minimal(block)


def _load_frontmatter_minimal(block: str) -> dict[str, object]:
    """PyYAML이 없을 때 쓰는 최소 파서.

    ``key: 값``과 그 아래 들여쓴 ``- 항목``만 읽는다. 스킬 파일이 쓰는 문법이
    그 둘뿐이라 이것으로 충분하다.
    """

    fields: dict[str, object] = {}
    current: str | None = None
    for line in block.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- "):
            if current is None:
                raise SkillFormatError("항목이 어느 key에 속하는지 알 수 없다")
            fields.setdefault(current, [])
            bucket = fields[current]
            if not isinstance(bucket, list):
                raise SkillFormatError(f"{current}에 값과 목록이 섞여 있다")
            bucket.append(_unquote(stripped[2:].strip()))
            continue
        key, separator, value = stripped.partition(":")
        if not separator:
            raise SkillFormatError(f"key: value 형식이 아니다: {stripped!r}")
        current = key.strip()
        text = _unquote(value.strip())
        fields[current] = text if text else []
    return fields


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


__all__ = ["SkillFormatError", "parse_skill", "parse_skill_text"]
