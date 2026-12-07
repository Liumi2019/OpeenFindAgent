from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from agent.context import ContextManager, ContextOverflow
from agent.prompts import count_chars


def _state(**overrides):
    base = {
        "intent": {"type": "report", "deliverables": ["report"]},
        "plan": [{"step": "search"}, {"step": "fetch"}],
        "progress": {"current_idx": 2, "done": [1], "last_error": "TIMEOUT"},
        "artifacts": {"search_json": "a.json", "details_json": "", "analysis_path": "", "report_md": ""},
        "evaluation": {"passed": False},
    }
    base.update(overrides)
    return base


def test_task_context_budget():
    assert count_chars(ContextManager().task_context(_state())) <= 300


def test_task_context_fields():
    text = ContextManager().task_context(_state())
    assert "意图=report" in text and "步骤=2/2 fetch" in text and "TIMEOUT" in text


def test_assemble_single_task_message():
    task = ContextManager().task_context(_state())
    messages = ContextManager().assemble("static", task, [HumanMessage(content="hi")])
    assert isinstance(messages[0], SystemMessage) and isinstance(messages[1], SystemMessage)
    assert messages[1].additional_kwargs.get("kind") == "task"


def test_assemble_filters_old_task_messages():
    old = SystemMessage(content="old", additional_kwargs={"kind": "task"})
    messages = ContextManager().assemble("static", "new", [old, HumanMessage(content="hi")])
    assert sum(1 for m in messages if (m.additional_kwargs or {}).get("kind") == "task") == 1


def test_trim_compresses_old_tools():
    history = [HumanMessage(content="q")] + [ToolMessage(content="x" * 400, tool_call_id="1") for _ in range(4)]
    trimmed = ContextManager().trim(history, 1000)
    assert "truncated" in str(trimmed[1].content)


def test_trim_drops_oldest_turn():
    history = []
    for index in range(4):
        history.append(HumanMessage(content="q" * 200))
        history.append(AIMessage(content="a" * 200))
    trimmed = ContextManager().trim(history, 900)
    assert len(trimmed) < len(history)


def test_trim_overflow_raises():
    with pytest.raises(ContextOverflow):
        ContextManager().trim([HumanMessage(content="x" * 1000)], 10)


def test_budget_formula():
    manager = ContextManager()
    assert manager.budget(8000) == int(int(8000 * (1 - 0.25)) * 1.0)


def test_probe_fallback(monkeypatch):
    monkeypatch.setattr("tools.perception.env.check_ollama", lambda model: {"ok": False, "context_length": 0})
    assert ContextManager().probe(type("M", (), {"model": "m"})()) == 8192
