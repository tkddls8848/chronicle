"""질문 모양별 내장 playbook과 사용자 절차를 SKILL.md로 읽는다.

내장 묶음은 ``builtin/<이름>/SKILL.md``에 있고, 사용자는
``api_storage/dataportal/skills/<이름>/SKILL.md``에 같은 형식으로 더한다.
prompt는 같은 ``name``이면 사용자 것이 이기며 재시작하면 반영된다.
read_playbook은 내장 문서만 이름으로 읽고, 요청 문장 매칭은 사용자 스킬에만 적용한다.

여기에는 실행 코드가 없다. 스킬은 MCP 클라이언트가 읽는 절차 문서이고, 실제 조회는
``dataportal_search.mcp.publicapi``, 실행 요청은 ``dataportal_action`` MCP 서버가 한다. 이 서버가 스킬마다
MCP prompt 하나를 등록한다. 스킬 본문이 ``dataportal_action`` 서버의 도구 이름을 적을 수는 있지만
코드로 그 서버를 import하지는 않는다.
"""

from __future__ import annotations

from .model import Skill
from .parser import SkillFormatError, parse_skill, parse_skill_text
from .registry import BUILTIN_DIR, USER_DIR, SkillRegistry, default_registry

__all__ = [
    "BUILTIN_DIR",
    "USER_DIR",
    "Skill",
    "SkillFormatError",
    "SkillRegistry",
    "default_registry",
    "parse_skill",
    "parse_skill_text",
]
