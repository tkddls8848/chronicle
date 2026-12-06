"""내장 스킬 묶음(`skills/builtin/*/SKILL.md`)의 내용 계약."""

from __future__ import annotations


import pytest
import asyncio
import re

from dataportal_search.mcp import server
from dataportal_search.mcp.doc_types import DOC_TYPES
from dataportal_search.mcp.skills import BUILTIN_DIR, SkillRegistry, SkillFormatError, parse_skill_text
from dataportal_search.mcp.skills import registry

# 스킬은 데이터다. 셸 명령이나 URL 직접 호출을 지시하면 안 된다.
FORBIDDEN = ("http://", "https://", "curl ", "powershell", "python -m", "requests.get")


@pytest.fixture(scope="module")
def builtin() -> SkillRegistry:
    return SkillRegistry.load(BUILTIN_DIR)


def test_skill_bodies_do_not_direct_shell_or_urls(builtin):
    for skill in builtin.all():
        lowered = skill.instructions.lower()
        for token in FORBIDDEN:
            assert token not in lowered, f"{skill.name}: {token}"


PLAYBOOKS = {"value_lookup", "statistics", "rules_eligibility", "procedure_contact", "multi_source"}


def test_builtin_is_question_shapes_without_document_pins_or_automatic_matching(builtin):
    assert {skill.name for skill in builtin.all()} == PLAYBOOKS
    for skill in builtin.all():
        raw = (BUILTIN_DIR / skill.name / "SKILL.md").read_text(encoding="utf-8")
        assert "service_ids" not in raw and "triggers" not in raw
        assert skill.service_ids == ()
        assert builtin.match(skill.title + " " + skill.description) == []


@pytest.mark.parametrize("binding", ["triggers:\n  - 임의 분야", "service_ids:\n  - openapi_new:1"])
def test_playbook_format_refuses_trigger_and_document_bindings(binding):
    raw = "---\nname: value_lookup\nkind: playbook\ntitle: 조회\ndescription: 값 조회\n" + binding + "\n---\n절차"
    with pytest.raises(SkillFormatError, match="결속|선택하지"):
        parse_skill_text(raw, source="memory")


@pytest.mark.parametrize("name", ["", *sorted(PLAYBOOKS), "missing", "../statistics"])
def test_read_playbook_lists_reads_and_refuses_unknown_names(name):
    _, result = asyncio.run(server.create_server().call_tool("read_playbook", {"name": name}))
    if name in PLAYBOOKS:
        assert result["ok"] and result["name"] == name
        assert result["content"] == SkillRegistry.load(BUILTIN_DIR).get(name).instructions
    else:
        assert {item["name"] for item in result["playbooks"]} == PLAYBOOKS
        assert all(item["description"] for item in result["playbooks"])
        assert result["ok"] is (not name)
        assert "content" not in result


def test_connection_is_short_and_prompts_match_playbooks():
    mcp = server.create_server()
    assert len(mcp.instructions) <= 3480
    assert "read_playbook" in mcp.instructions
    for name in PLAYBOOKS:
        _, result = asyncio.run(mcp.call_tool("read_playbook", {"name": name}))
        prompt = asyncio.run(mcp.get_prompt(name))
        assert prompt.messages[0].content.text == result["content"]


def test_core_prompt_and_playbooks_have_no_document_ids(builtin):
    mcp = server.create_server()
    prompt = asyncio.run(mcp.get_prompt("dataportal_search", {"request": "현재 값"}))
    texts = [mcp.instructions, prompt.messages[0].content.text]
    texts.extend((BUILTIN_DIR / skill.name / "SKILL.md").read_text(encoding="utf-8") for skill in builtin.all())
    for text in texts:
        assert not re.search(r"(?:" + "|".join(map(re.escape, DOC_TYPES)) + r"):\d+", text)


@pytest.mark.parametrize("enabled, visible", [("0", False), ("1", True)])
def test_action_required_skill_follows_action_setting(monkeypatch, tmp_path, enabled, visible):
    user = tmp_path / "skills" / "needs_action"
    user.mkdir(parents=True)
    user.joinpath("SKILL.md").write_text(
        "---\nname: needs_action\ntitle: 실행 필요\ndescription: 실행 서버 필요\n"
        "triggers:\n  - 실행\nrequires:\n  - dataportal_action\n---\n본문",
        encoding="utf-8",
    )
    monkeypatch.setattr(registry, "USER_DIR", user.parent)
    monkeypatch.setenv("NARA_DATAPORTAL_ACTION_ENABLED", enabled)
    names = {p.name for p in asyncio.run(server.create_server().list_prompts())}
    assert ("needs_action" in names) is visible
    assert "statistics" in names


def test_user_skills_keep_override_and_matching(monkeypatch, tmp_path):
    monkeypatch.setenv("NARA_DATAPORTAL_ACTION_ENABLED", "1")
    user = tmp_path / "skills" / "statistics"
    user.mkdir(parents=True)
    user.joinpath("SKILL.md").write_text(
        "---\nname: statistics\ntitle: 사용자 통계\ndescription: 사용자 절차\n"
        "triggers:\n  - 사용자 요청\nrequires:\n  - dataportal_action\n---\n사용자 본문",
        encoding="utf-8",
    )
    monkeypatch.setattr(registry, "USER_DIR", user.parent)
    assert registry.default_registry().match("사용자 요청")[0].instructions == "사용자 본문"
    mcp = server.create_server()
    assert asyncio.run(mcp.get_prompt("statistics")).messages[0].content.text == "사용자 본문"
    # 도구는 내장 절차만 읽으므로 사용자 prompt 덮어쓰기와 무관하다.
    _, result = asyncio.run(mcp.call_tool("read_playbook", {"name": "statistics"}))
    assert result["content"] != "사용자 본문"
