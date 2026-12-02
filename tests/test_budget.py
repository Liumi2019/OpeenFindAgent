"""体积上限与上下文预算：contract.compact 与 harness context_pressure（阶段 3.4 / 3.10）。"""

import json
from types import SimpleNamespace

import config
from agent.harness.runtime import AgentHarness
from tools import contract


# ---------- 工具返回体积上限 ----------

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
    assert small["facts"]["dropped"]
    # 关键事实必须保留，便于模型继续链路
    assert small["output_file"] == "X:/temp/demo.json"
    assert small["count"] == 50
    assert contract.validate_result(small) == []
    assert contract.find_imperatives(small) == []


def test_compact_keeps_small_result_untouched():
    result = contract.make_result("demo", facts={"keyword": "播放器"})
    assert contract.compact(result, config.TOOL_RESULT_MAX_CHARS) == result


# ---------- 上下文预算事件 ----------

class _StubGraph:
    """最小桩图：stream 产出一轮 agent 更新，get_state 返回指定长度的历史。"""

    def __init__(self, history_chars: int):
        self.history_chars = history_chars

    def stream(self, payload, run_config, stream_mode="updates"):
        from langchain_core.messages import AIMessage

        yield {"agent": {"messages": [AIMessage(content="结论：已完成")]}}

    def get_state(self, run_config):
        from langchain_core.messages import HumanMessage

        messages = [HumanMessage(content="x" * self.history_chars)]
        return SimpleNamespace(values={"messages": messages})


def _harness(tmp_path, monkeypatch, history_chars: int) -> AgentHarness:
    session = tmp_path / "session"
    (session / "temp").mkdir(parents=True)
    monkeypatch.setattr(config, "create_session_dir", lambda once=False: session)
    harness = AgentHarness(_StubGraph(history_chars))
    harness.start_session()
    return harness


def _events(harness) -> list[dict]:
    return [
        json.loads(line)
        for line in harness.events.path.read_text(encoding="utf-8").splitlines()
    ]


def test_context_pressure_emitted_once(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENT_CONTEXT_WARN_CHARS", 100)
    harness = _harness(tmp_path, monkeypatch, history_chars=5000)
    harness.run("测试", thread_id="t1")

    pressure = [event for event in _events(harness) if event["type"] == "context_pressure"]
    assert len(pressure) == 1
    assert pressure[0]["messages_chars"] == 5000
    assert pressure[0]["limit"] == 100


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
