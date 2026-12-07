from __future__ import annotations

from pathlib import Path

from agent import render
from agent.prompts import KERNEL_PROMPT, RED_LINES
from tools import registry

ROOT = Path(__file__).resolve().parents[1]
CODE_TARGETS = {
    "R1": [("agent.render", "render_answer")],
    "R2": [("tools.registry", "check_path_allowed"), ("tools.registry", "check_site_allowed")],
    "R3": [("agent.nodes.act", "is_user_confirmation")],
    "R4": [("agent.render", "render_answer")],
    "R5": [("tools.perception.trust", "assert_trusted")],
    "R6": [("tools.registry", "check_path_allowed")],
}


def test_red_ids_registered():
    assert set(RED_LINES) == set(CODE_TARGETS)


def test_ids_in_prompt_once():
    for key in RED_LINES:
        assert KERNEL_PROMPT.count(f"〔{key}〕") == 1


def test_code_targets_exist():
    import importlib

    for items in CODE_TARGETS.values():
        for module_name, attr in items:
            module = importlib.import_module(module_name)
            assert callable(getattr(module, attr))


def test_tests_for_each_red_line_exist():
    files = "\n".join(path.read_text(encoding="utf-8") for path in (ROOT / "tests").glob("test_*.py"))
    for keyword in ("test_trust", "test_registry", "test_tool_contract", "test_evaluator", "test_prompts"):
        assert keyword in files


def test_no_unregistered_red_marker():
    import re

    markers = {f"R{number}" for number in re.findall(r"〔R(\d)〕", KERNEL_PROMPT)}
    assert markers == set(RED_LINES)


def test_documented_matrix_mentions_all():
    doc = (ROOT / "需求文档" / "V7" / "V7 设计与契约.md").read_text(encoding="utf-8")
    for key in RED_LINES:
        assert f"| {key} " in doc
