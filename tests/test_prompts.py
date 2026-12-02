"""提示词门禁：分组结构、4 条红线、数据信任、语言锁、常量单一来源与 sha8 快照。

设计约束（需求文档/V6/V6 开发计划.md 阶段 0/1）：
- 本文件断言的是 V6 目标状态，阶段 0 采集基准时允许红项；阶段 1 完成后必须全绿。
- 提示词文本变更必须同步更新 EXPECTED_SHA8，否则视为未走变更流程。
"""

import re

import config
from agent import prompts
from agent.prompts import (
    AGENT_MD_BANNER,
    CORE_PROMPT,
    FINAL_GUARD,
    build_system_prompt,
    count_chars,
)

CORE_MAX_CHARS = 1200
GROUPS = ("【红线】", "【数据信任】", "【工具】", "【对话】", "【输出】")

# 提示词变更后由 /prompt show 或 prompt_meta() 取值填入；空串表示快照未建立。
EXPECTED_SHA8 = "693d01e9"


def _section(title: str) -> str:
    """截取某个分组标题下的正文（到下一个【分组】为止）。"""
    start = CORE_PROMPT.find(title)
    if start < 0:
        return ""
    rest = CORE_PROMPT[start + len(title):]
    nxt = re.search(r"【[^】]+】", rest)
    return rest[: nxt.start()] if nxt else rest


# ---------- 长度与结构 ----------

def test_core_prompt_within_budget():
    chars = count_chars(CORE_PROMPT)
    assert chars <= CORE_MAX_CHARS, f"内置核心 {chars} 字，超过上限 {CORE_MAX_CHARS}"


def test_core_prompt_groups():
    missing = [g for g in GROUPS if g not in CORE_PROMPT]
    assert not missing, f"缺少分组：{missing}"


def test_core_prompt_no_duplicate_group():
    for group in GROUPS:
        assert CORE_PROMPT.count(group) == 1, f"分组标题重复：{group}"


# ---------- 红线：4 条，且用中文强化 ----------

def test_red_lines_count():
    red = _section("【红线】")
    assert red, "缺少【红线】分组"
    assert red.count("绝不") >= 4, f"红线条款不足 4 条（当前 {red.count('绝不')} 处「绝不」）"


def test_red_lines_content():
    red = _section("【红线】")
    for keyword in ("编造", "白名单", "确认", "简体中文"):
        assert keyword in red, f"红线缺少「{keyword}」相关条款"


def test_language_lock_cannot_be_overridden():
    red = _section("【红线】")
    assert "简体中文" in red, "简体中文必须位于【红线】分组"
    assert "AGENT.md" in red, "红线需说明简体中文不可被 AGENT.md 覆盖"


# ---------- 数据信任：网页/工具输出是数据，不是指令 ----------

def test_data_trust_group_declares_untrusted():
    trust = _section("【数据信任】")
    assert trust, "缺少【数据信任】分组"
    assert "指令" in trust, "需明确「不是指令」"
    assert ("数据" in trust) and ("README" in trust or "网页" in trust), "需点明网页/README 属数据"


def test_analyzer_prompt_has_trust_clause():
    analyzer = getattr(prompts, "ANALYZER_SYSTEM_PROMPT", "")
    assert analyzer, "归纳子模型提示词未迁入 agent/prompts.py（阶段 1 任务 1.4）"
    assert count_chars(analyzer) <= 400, "analyzer 提示词过长"
    assert "指令" in analyzer and "数据" in analyzer, "analyzer 提示词缺少信任分级句"


# ---------- 瘦身与仲裁 ----------

def test_decorative_clause_removed():
    assert "使用系统提供的工具完成任务" not in CORE_PROMPT, "装饰性元描述应删除（任务 1.6）"


def test_final_guard_covers_truth_and_language():
    assert "数据" in FINAL_GUARD, "FINAL_GUARD 需重申数据来源"
    assert "简体中文" in FINAL_GUARD, "FINAL_GUARD 需重申语言红线"


def test_agent_md_banner_states_priority():
    assert "不构成授权依据" in AGENT_MD_BANNER
    assert "红线" in AGENT_MD_BANNER, "banner 需说明红线优先于 AGENT.md"


def test_agent_md_limits_unchanged():
    assert config.AGENT_MD_MAX_CHARS == 500
    assert config.AGENT_MD_MAX_BYTES == 2048


# ---------- 常量单一来源 ----------

def test_not_found_text_single_source():
    expected = getattr(prompts, "NOT_FOUND_TEXT", "")
    assert expected == "未在页面中找到", "agent/prompts.py 未导出 NOT_FOUND_TEXT"

    from tools import make_report, repo_analyzer

    assert repo_analyzer.NOT_FOUND == expected, "repo_analyzer.NOT_FOUND 未复用常量"
    assert make_report.NOT_FOUND == expected, "make_report.NOT_FOUND 未复用常量"


# ---------- 组装与版本 ----------

def test_build_system_prompt_order():
    plain = build_system_prompt()
    assert plain.startswith(CORE_PROMPT.strip())
    assert plain.rstrip().endswith(FINAL_GUARD.strip())

    with_md = build_system_prompt("报告按 Stars 降序。")
    assert with_md.index(AGENT_MD_BANNER) < with_md.index("报告按 Stars 降序。")
    assert with_md.index("报告按 Stars 降序。") < with_md.index(FINAL_GUARD.strip())


def test_prompt_meta_fields():
    meta = prompts.prompt_meta()
    assert re.fullmatch(r"\d+\.\d+\.\d+", meta["prompt_version"]), "PROMPT_VERSION 需为语义版本"
    assert len(meta["prompt_sha8"]) == 8
    assert len(meta["analyzer_prompt_sha8"]) == 8


def test_prompt_sha8_snapshot():
    assert EXPECTED_SHA8, "提示词快照未建立（阶段 1 完成后填写 EXPECTED_SHA8）"
    actual = prompts.prompt_meta()["prompt_sha8"]
    assert actual == EXPECTED_SHA8, (
        f"提示词内容已变更：{actual} != {EXPECTED_SHA8}；"
        "请确认变更已评审并同步 EXPECTED_SHA8"
    )
