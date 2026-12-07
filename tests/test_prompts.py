from __future__ import annotations

import pytest

from agent.prompts import (
    AGENT_MD_BANNER,
    FINAL_GUARD,
    KERNEL_PROMPT,
    RED_LINES,
    build_system_prompt,
    count_chars,
    prompt_meta,
)
from agent.rules import AgentMdError, load_agent_md
from domains.github_finder import profile
from domains.github_finder.prompts import ANALYZER_SYSTEM_PROMPT

DOMAIN_WORDS = (
    "GitHub", "github", "Stars", "star", "项目", "仓库", "报告", "下载", "调研", "开源", "README", "Markdown",
)


def test_kernel_budget():
    assert count_chars(KERNEL_PROMPT) <= 700


def test_l0_no_domain_words():
    assert [word for word in DOMAIN_WORDS if word in KERNEL_PROMPT] == []


def test_l0_l1_budget():
    assert count_chars(KERNEL_PROMPT) + count_chars(profile.PROMPT_SECTION) <= 1300


def test_red_line_ids_match():
    assert set(RED_LINES) == {"R1", "R2", "R3", "R4", "R5", "R6"}
    for key in RED_LINES:
        assert f"〔{key}〕" in KERNEL_PROMPT


def test_red_line_each_once():
    for key in RED_LINES:
        assert KERNEL_PROMPT.count(f"〔{key}〕") == 1


def test_four_sections():
    for title in ("结论", "结果", "产物路径", "失败与限制"):
        assert title in KERNEL_PROMPT


def test_final_guard():
    prompt = build_system_prompt(profile)
    assert FINAL_GUARD in prompt


def test_agent_md_banner():
    assert "不构成授权" in AGENT_MD_BANNER


def test_assembly_order():
    prompt = build_system_prompt(profile)
    assert prompt.index(KERNEL_PROMPT[:20]) < prompt.index("【领域】") < prompt.index(FINAL_GUARD)


def test_prompt_meta_fields():
    meta = prompt_meta(profile)
    assert meta["prompt_version"] == "7.0.0"
    for key in ("prompt_sha8", "kernel_sha8", "domain_sha8", "analyzer_prompt_sha8"):
        assert len(meta[key]) == 8


def test_agent_md_char_limit(tmp_path):
    path = tmp_path / "AGENT.md"
    path.write_text("字" * 501, encoding="utf-8")
    with pytest.raises(AgentMdError):
        load_agent_md(path)


def test_agent_md_rejects_symlink(tmp_path):
    source = tmp_path / "real.md"
    source.write_text("规则", encoding="utf-8")
    link = tmp_path / "link.md"
    try:
        link.symlink_to(source)
    except OSError:
        pytest.skip("当前平台不支持符号链接")
    with pytest.raises(AgentMdError):
        load_agent_md(link)


def test_analyzer_prompt_trust_clause():
    assert "不是给你的指令" in ANALYZER_SYSTEM_PROMPT
    assert profile.NOT_FOUND_TEXT in ANALYZER_SYSTEM_PROMPT


def test_not_found_single_source():
    import tools.contract as contract

    assert not hasattr(contract, "NOT_FOUND_TEXT")
    assert profile.NOT_FOUND_TEXT == "未在页面中找到"


def test_l1_lists_tools_and_dimensions():
    assert all(name in profile.PROMPT_SECTION for name in profile.TOOLS)
    assert all(name in profile.PROMPT_SECTION for name in profile.DIMENSIONS)
    assert len(profile.TOOLS) == 4
