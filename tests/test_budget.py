from __future__ import annotations

import json
from types import SimpleNamespace

import config
from agent.harness.runtime import AgentHarness
from tools import contract


def _big_result(count: int = 50) -> dict:
    repos = [
        {"name": f"owner/repo-{index}", "stars": index, "language": "C", "description": "x" * 200}
        for index in range(count)
    ]
    return contract.make_result(
        "demo", output_file="X:/temp/demo.json", count=count,
        facts={"keyword": "播放器", "repositories": repos},
    )


def test_compact_truncates_heavy_facts():
    result = _big_result()
    assert len(contract.dumps(result)) > config.TOOL_RESULT_MAX_CHARS
    small = contract.compact(result, config.TOOL_RESULT_MAX_CHARS)
    assert len(contract.dumps(small)) <= config.TOOL_RESULT_MAX_CHARS
    assert small["facts"]["truncated"] is True
    assert small["output_file"] == "X:/temp/demo.json"
    assert small["count"] == 50
    assert contract.validate_result(small) == []
    assert contract.find_imperatives(small) == []


def test_compact_keeps_small_result_untouched():
    result = contract.make_result("demo", facts={"keyword": "播放器"})
    assert contract.compact(result, config.TOOL_RESULT_MAX_CHARS) == result


class _StubGraph:
    def __init__(self, history_chars: int):
        self.history_chars = history_chars

    def stream(self, payload, run_config, stream_mode="updates"):
        from langchain_core.messages import AIMessage

        yield {"respond": {"messages": [AIMessage(content="【结论】\\n已完成\\n【结果】\\n- 无\\n【产物路径】\\n- 无\\n【失败与限制】\\n- 无")]}}

    def get_state(self, run_config):
        from langchain_core.messages import HumanMessage

        return SimpleNamespace(values={"messages": [HumanMessage(content="x" * self.history_chars)]})


def _harness(tmp_path, monkeypatch, history_chars: int) -> AgentHarness:
    session = tmp_path / "session"
    for sub in ("temp", "report", "downloads", "archive"):
        (session / sub).mkdir(parents=True)
    monkeypatch.setattr(config, "create_session_dir", lambda once=False: session)
    monkeypatch.setattr(
        "agent.harness.runtime.env_probe.preflight",
        lambda *args, **kwargs: {
            "ok": True,
            "checks": {key: {"ok": True} for key in ("ollama", "chrome", "git", "network", "output_dir")},
            "context_length": 8192,
            "blocked": "",
        },
    )
    harness = AgentHarness(_StubGraph(history_chars))
    harness.start_session()
    return harness


def _events(harness) -> list[dict]:
    return [json.loads(line) for line in harness.events.path.read_text(encoding="utf-8").splitlines()]


def test_context_pressure_emitted_once(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENT_CONTEXT_WARN_CHARS", 100)
    harness = _harness(tmp_path, monkeypatch, history_chars=5000)
    harness.run("测试", thread_id="t1")
    pressure = [event for event in _events(harness) if event["type"] == "context_pressure"]
    assert len(pressure) == 1
    assert pressure[0]["messages_chars"] == 5000


def test_context_pressure_silent_below_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENT_CONTEXT_WARN_CHARS", 100000)
    harness = _harness(tmp_path, monkeypatch, history_chars=5000)
    harness.run("测试", thread_id="t2")
    assert not [e for e in _events(harness) if e["type"] == "context_pressure"]


def test_context_pressure_disabled_by_zero(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENT_CONTEXT_WARN_CHARS", 0)
    harness = _harness(tmp_path, monkeypatch, history_chars=5000)
    harness.run("测试", thread_id="t3")
    assert not [e for e in _events(harness) if e["type"] == "context_pressure"]
