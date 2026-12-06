"""절차 문서를 읽고 사용자 스킬만 요청 문장으로 고른다.

디렉터리 여러 개를 순서대로 읽고 같은 ``name``이면 뒤에 온 것이 이긴다. 그래서
``default_registry()``는 내장 묶음을 먼저, 사용자 폴더를 나중에 준다. 깨진 SKILL.md는
경고만 남기고 건너뛴다 — 한 장이 잘못됐다고 나머지 스킬까지 없어지면 안 된다.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from ...config import STORAGE_DIR
from .model import Skill
from .parser import SkillFormatError, parse_skill

logger = logging.getLogger(__name__)

BUILTIN_DIR = Path(__file__).resolve().parent / "builtin"
USER_DIR = STORAGE_DIR / "skills"

TRIGGER_WEIGHT = 3.0
PARTIAL_WEIGHT = 1.5
TITLE_WEIGHT = 2.0
DESCRIPTION_WEIGHT = 1.0
DESCRIPTION_HITS = 3
# 두 글자 조각은 우연히 겹친다("자리"가 "일자리"에 든다). 세 글자부터만 본다.
PARTIAL_MIN_LEN = 3

_TOKEN = re.compile(r"[0-9a-z가-힣]{2,}")
# 어느 스킬에나 붙는 말이라 점수로 쓰면 변별력이 없다.
_STOPWORDS = frozenset(
    {
        "공공", "정보", "자료", "조회", "확인", "안내", "서비스", "데이터", "목록",
        "현황", "기관", "전국", "실시간", "알려", "초안", "작성", "요청",
    }
)


class SkillRegistry:
    """읽어 둔 스킬들. 만들어진 뒤에는 바뀌지 않는다."""

    def __init__(self, skills: list[Skill]) -> None:
        self._skills = list(skills)
        self._by_name = {skill.name: skill for skill in self._skills}

    @classmethod
    def load(cls, *dirs: Path) -> "SkillRegistry":
        """``<디렉터리>/<이름>/SKILL.md``를 순서대로 읽는다. 뒤 디렉터리가 이긴다."""

        found: dict[str, Skill] = {}
        for directory in dirs:
            for path in _skill_files(directory):
                try:
                    skill = parse_skill(path)
                except SkillFormatError as error:
                    logger.warning("스킬 파일을 건너뛴다 %s: %s", path, error)
                    continue
                found[skill.name] = skill
        return cls([found[name] for name in sorted(found)])

    def all(self) -> list[Skill]:
        return list(self._skills)

    def get(self, name: str) -> Skill | None:
        return self._by_name.get(name)

    def match(self, text: str, limit: int = 3) -> list[Skill]:
        """playbook을 제외하고 요청 문장과 겹치는 스킬을 최대 ``limit``개."""

        if limit <= 0:
            return []
        haystacks = _haystacks(text)
        if not haystacks[0]:
            return []
        scored = []
        for skill in self._skills:
            if skill.kind == "playbook":
                continue
            score = _score(skill, haystacks)
            if score > 0:
                scored.append((-score, skill.name, skill))
        scored.sort()
        return [skill for _, _, skill in scored[:limit]]


def default_registry() -> SkillRegistry:
    """내장 묶음 + ``api_storage/dataportal/skills`` 사용자 폴더."""

    return SkillRegistry.load(BUILTIN_DIR, USER_DIR)


def _skill_files(directory: Path) -> list[Path]:
    try:
        entries = sorted(directory.iterdir())
    except (OSError, ValueError):
        return []
    return [entry / "SKILL.md" for entry in entries if (entry / "SKILL.md").is_file()]


def _haystacks(text: str) -> tuple[str, str, frozenset[str]]:
    lowered = (text or "").lower()
    return lowered, re.sub(r"\s+", "", lowered), frozenset(_TOKEN.findall(lowered))


def _score(skill: Skill, haystacks: tuple[str, str, frozenset[str]]) -> float:
    lowered, packed, words = haystacks
    score = 0.0
    for trigger in skill.triggers:
        needle = trigger.lower()
        if needle in lowered or needle.replace(" ", "") in packed:
            score += TRIGGER_WEIGHT
        elif any(word in needle for word in words if len(word) >= PARTIAL_MIN_LEN):
            # '미세먼지'로 물었을 때 '초미세먼지' 트리거도 같은 스킬을 가리킨다.
            score += PARTIAL_WEIGHT
    score += TITLE_WEIGHT * len(_hits(skill.title, lowered, packed))
    score += DESCRIPTION_WEIGHT * min(
        DESCRIPTION_HITS, len(_hits(skill.description, lowered, packed))
    )
    return score


def _hits(source: str, lowered: str, packed: str) -> set[str]:
    return {
        token
        for token in _TOKEN.findall(source.lower())
        if token not in _STOPWORDS and (token in lowered or token in packed)
    }


__all__ = ["BUILTIN_DIR", "USER_DIR", "SkillRegistry", "default_registry"]
