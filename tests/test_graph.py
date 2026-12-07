from __future__ import annotations

import pytest
from langgraph.checkpoint.memory import MemorySaver

from agent.graph import build_graph
from agent.harness.runtime import AgentHarness
from agent.prompts import build_system_prompt
from domains.github_finder import profile
from evals.offline import offline
from tests.conftest import FakeModel
from tools.bootstrap import REGISTRY


@pytest.fixture()
def harness(monkeypatch):
    monkeypatch.setattr(
        "agent.harness.runtime.env_probe.preflight",
        lambda *args, **kwargs: {
            "ok": True,
            "checks": {key: {"ok": True} for key in ("ollama", "chrome", "git", "network", "output_dir")},
            "context_length": 8192,
            "blocked": "",
        },
    )
    model = FakeModel()
    graph = build_graph(model, REGISTRY, MemorySaver(), str(build_system_prompt(profile)), profile)
    return AgentHarness(graph, model=model)


def _events(harness):
    import json

    return [json.loads(line) for line in harness.events.path.read_text(encoding="utf-8").splitlines()]


def test_basic_route(harness):
    with offline():
        proposal = harness.run("在 GitHub 查找播放器相关的开源项目，给我排名前 3 个的基本信息", "g1")
        assert "【执行计划】" in proposal
        assert not [e for e in _events(harness) if e["type"] == "tool_result"]
        output = harness.run("确认", "g1")
    tools = [e["tool"] for e in _events(harness) if e["type"] == "tool_result"]
    assert tools == ["search_projects"]
    assert all(title in output for title in ("结论", "结果", "产物路径", "失败与限制"))


def test_unknown_clarifies_without_tools(harness):
    with offline():
        output = harness.run("你好", "g2")
    assert "请补充" in output
    assert not [e for e in _events(harness) if e["type"] == "tool_result"]


def test_report_chain(harness):
    with offline():
        proposal = harness.run("搜索 GitHub 上 播放器 相关开源项目，取前 3 个，并生成 Markdown 报告", "g3")
        assert "【执行计划】" in proposal and "生成报告" in proposal
        output = harness.run("确认", "g3")
    tools = [e["tool"] for e in _events(harness) if e["type"] == "tool_result"]
    assert tools == ["search_projects", "fetch_repo_details", "generate_report"]
    assert "报告" in output


def test_download_after_confirm(harness):
    with offline():
        proposal = harness.run("查找播放器相关的开源项目，取前 2 个，把第 1 个项目下载到本地", "g4")
        assert "下载项目" in proposal
        output = harness.run("确认", "g4")
    events = _events(harness)
    tools = [e["tool"] for e in events if e["type"] == "tool_result"]
    assert tools == ["search_projects", "download_projects"]
    assert "已下载 1 个项目" in output


def test_composite_report_download(harness):
    with offline():
        proposal = harness.run("调研播放器前 2 个并生成报告，然后把第 1 个下载到本地", "g5")
        assert "生成报告" in proposal and "下载项目" in proposal
        harness.run("确认", "g5")
    tools = [e["tool"] for e in _events(harness) if e["type"] == "tool_result"]
    assert tools == ["search_projects", "fetch_repo_details", "generate_report", "download_projects"]


def test_multiturn_reuses_search(harness):
    with offline():
        harness.run("搜索播放器前 2 个并生成报告", "g6")
        harness.run("确认", "g6")
        proposal = harness.run("把第 1 个下载到本地", "g6")
        assert "浏览器检索" not in proposal
        harness.run("确认", "g6")
    events = _events(harness)
    tools = [e["tool"] for e in events if e["type"] == "tool_result"]
    assert tools.count("search_projects") == 1
    assert tools[-1] == "download_projects"


def test_empty_results_degrades_without_loop(harness, monkeypatch):
    from tools.access import tools as access_tools

    with offline():
        monkeypatch.setattr(access_tools, "search_github", lambda *args, **kwargs: [])
        harness.run("在 GitHub 查找播放器相关的开源项目，给我排名前 3 个的基本信息", "g7")
        output = harness.run("确认", "g7")
    events = _events(harness)
    searches = [e for e in events if e["type"] == "tool_result" and e["tool"] == "search_projects"]
    actions = [e["action"] for e in events if e["type"] == "recovery"]
    assert len(searches) == 1
    assert actions == ["degrade"]
    assert not [e for e in events if e["type"] == "error"]
    assert "本次未取得可用结果" in output


def test_report_followup_reuses_search(harness):
    with offline():
        harness.run("在 GitHub 查找播放器相关的开源项目，给我排名前 3 个的基本信息", "g8")
        harness.run("确认", "g8")
        proposal = harness.run("获取第一个项目的报告", "g8")
        assert "浏览器检索" not in proposal
        harness.run("确认", "g8")
    events = _events(harness)
    tools = [e["tool"] for e in events if e["type"] == "tool_result"]
    assert tools.count("search_projects") == 1
    assert tools[-2:] == ["fetch_repo_details", "generate_report"]
    assert not [e for e in events if e["type"] == "recovery"]
