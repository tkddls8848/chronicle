"""스킬 한 장(SKILL.md)이 코드에서 갖는 모양.

스킬은 데이터다. 여기에는 실행 코드가 없고, ``instructions``는 모델이 읽는
한국어 절차 문서일 뿐이다. 어떤 도구를 부를지는 MCP 클라이언트의 모델이 정하고,
그 도구 목록은 ``dataportal_search.mcp``가 소유한다.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Skill:
    """SKILL.md 한 장. ``source``는 그 파일의 경로 문자열이다.

    ``requires``는 이 서버 밖에서 함께 연결돼 있어야 하는 MCP 서버 이름이다(지금은 ``dataportal_action``
    하나). 그 서버 없이는 절차가 성립하지 않는 스킬만 적는다.
    """

    name: str
    title: str
    description: str
    triggers: tuple[str, ...]
    service_ids: tuple[str, ...]
    requires: tuple[str, ...]
    instructions: str
    source: str
    kind: str = "skill"


__all__ = ["Skill"]
