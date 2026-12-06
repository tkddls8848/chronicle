"""내장 질문 절차는 이름으로 읽는다. 사용자 prompt 덮어쓰기와 분리한다."""

from typing import Any

from .. import outcome
from .registry import BUILTIN_DIR, SkillRegistry


def register_playbook_tool(mcp):
    playbooks = SkillRegistry.load(BUILTIN_DIR)

    @mcp.tool()
    def read_playbook(name: str = "") -> dict[str, Any]:
        """질문 모양에 맞는 내장 작업 지침을 읽는다. 빈 이름은 목록, 모르는 이름은 목록과 거절을 반환한다.

        value_lookup·statistics·rules_eligibility·procedure_contact·multi_source 중 고른다.
        """
        skill = playbooks.get(name)
        if skill is not None:
            result = {"ok": True, "name": skill.name, "content": skill.instructions}
            return outcome.attach("read_playbook", result, outcome.for_playbook(result))
        result = {"ok": not name, "playbooks": [
            {"name": skill.name, "description": skill.description} for skill in playbooks.all()
        ]}
        if name:
            result["error"] = "모르는 playbook 이름입니다. 목록의 이름으로 읽으세요."
        return outcome.attach("read_playbook", result, outcome.for_playbook(result))
