from __future__ import annotations

from agent.prompts import count_chars
from domains.github_finder import profile
from tools import registry


def test_profile_fields():
    assert profile.NAME and profile.GOAL and profile.TERMS
    assert isinstance(profile.TOOLS, tuple) and profile.TOOLS


def test_tools_belong_to_layers():
    names = {name for layer in registry.TOOL_LAYERS.values() for name in layer}
    assert set(profile.TOOLS) <= names
    assert len(profile.TOOLS) == len(set(profile.TOOLS))


def test_plan_templates():
    assert set(profile.PLAN_TEMPLATES) == {"search", "report", "download", "report+download"}
    for steps in profile.PLAN_TEMPLATES.values():
        assert 1 <= len(steps) <= 4
        assert all(step["tool"] in profile.TOOLS for step in steps)


def test_evaluators_registered():
    assert set(profile.EVALUATORS) == {
        "report_exists", "dimensions_complete", "names_consistent",
        "failures_disclosed", "answer_format", "plan_ready", "downloaded",
    }


def test_recovery_covers_error_codes():
    from tools import contract

    assert set(contract.ERROR_CODES) <= set(profile.RECOVERY)
    assert "EMPTY_RESULTS" in profile.RECOVERY
    assert set(profile.RECOVERY.values()) <= {
        "retry_once", "degrade", "backtrack", "clarify", "abort", "add_search",
    }


def test_prompt_section_budget_and_words():
    assert count_chars(profile.PROMPT_SECTION) <= 600
    assert not any(word in profile.PROMPT_SECTION for word in ("白名单", "权限", "阈值", "请", "必须", "不得", "禁止"))


def test_dimensions_single_source():
    assert profile.DIMENSIONS == ("应用场景", "核心亮点", "解决的难点", "项目架构", "框架与技术")
    assert all(name in profile.PROMPT_SECTION for name in profile.DIMENSIONS)
    assert profile.NOT_FOUND_TEXT == "未在页面中找到"
