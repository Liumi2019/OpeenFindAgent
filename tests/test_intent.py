from __future__ import annotations

import json

from langchain_core.messages import AIMessage

from agent.nodes.intent import build_intent_node
from domains.github_finder import profile


class StubModel:
    def __init__(self, replies):
        self.replies = list(replies)

    def invoke(self, messages, *args, **kwargs):
        reply = self.replies.pop(0) if self.replies else {}
        text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        return AIMessage(content=text)


def _state(text, intent=None, artifacts=None):
    return {
        "messages": [type("M", (), {"type": "human", "content": text})()],
        "intent": intent or {},
        "attempts": {"intent": 0},
        "progress": {},
        "artifacts": artifacts or {},
    }


def _run(reply, text, attempts=1, intent=None, artifacts=None):
    node = build_intent_node(StubModel([reply]), profile, attempts=attempts)
    return node(_state(text, intent, artifacts), {})


def test_model_basic():
    update = _run(
        {"type": "basic", "keyword": "播放器", "limit": 3, "deliverables": ["search"], "reuse": True},
        "查找播放器前 3 个的基本信息",
    )
    assert update["intent"]["type"] == "basic"
    assert update["intent"]["keyword"] == "播放器"
    assert update["intent"]["limit"] == 3


def test_model_report_deliverables_fallback():
    update = _run({"type": "report", "keyword": "播放器", "deliverables": []}, "搜索播放器并生成报告")
    assert update["intent"]["type"] == "report"
    assert update["intent"]["deliverables"] == ["report"]


def test_model_research_cleans_keyword():
    update = _run(
        {"type": "research", "keyword": "「 播放器 」", "limit": 2, "deliverables": ["report"]},
        "列出详细内容生成报告",
    )
    assert update["intent"]["keyword"] == "播放器"
    assert update["intent"]["deliverables"] == ["report"]


def test_model_download_selection():
    update = _run(
        {"type": "download", "keyword": "播放器", "selection": "1", "deliverables": ["download"]},
        "把第 1 个播放器项目下载到本地",
    )
    assert update["intent"]["type"] == "download"
    assert update["intent"]["selection"] == "1"


def test_model_composite_order():
    update = _run(
        {
            "type": "download", "keyword": "播放器", "limit": 2, "selection": "1",
            "deliverables": ["report", "download"],
        },
        "调研播放器前 2 个并生成报告，然后下载第 1 个",
    )
    assert update["intent"]["deliverables"] == ["report", "download"]
    assert update["intent"]["limit"] == 2


def test_model_limit_clamped():
    update = _run(
        {"type": "basic", "keyword": "播放器", "limit": 99, "deliverables": ["search"]},
        "查找播放器前 99 个",
    )
    assert update["intent"]["limit"] == 10


def test_model_reuse_false():
    update = _run(
        {"type": "report", "keyword": "播放器", "deliverables": ["report"], "reuse": False},
        "重新搜索播放器并生成报告",
    )
    assert update["intent"]["reuse"] is False


def test_invalid_json_unknown():
    node = build_intent_node(StubModel(["not json", "still not"]), profile, attempts=2)
    update = node(_state("你好"), {})
    assert update["intent"]["type"] == "unknown"
    assert update["progress"]["clarify"]


def test_low_confidence_unknown():
    update = _run(
        {"type": "basic", "keyword": "播放器", "confidence": 0.1},
        "帮我看看有什么好用的播放器",
        attempts=1,
    )
    assert update["intent"]["type"] == "unknown"


def test_followup_inherits_keyword():
    update = _run(
        {"type": "download", "keyword": "", "selection": "1", "deliverables": ["download"]},
        "把第 1 个下载到本地",
        intent={"keyword": "播放器", "limit": 2, "type": "report"},
    )
    assert update["intent"]["type"] == "download"
    assert update["intent"]["keyword"] == "播放器"


def _pending_artifacts():
    return {
        "proposal": {
            "active": True,
            "understood": "生成报告：播放器（前 2 个）",
            "actions": ["浏览器检索", "读取项目主页", "生成报告"],
            "intent": {
                "type": "report", "keyword": "播放器", "limit": 2, "selection": "",
                "deliverables": ["report"], "source": "model", "reuse": True, "decision": "new",
            },
        },
        "pending_plan": [
            {"idx": 1, "step": "search", "tool": "search_projects", "args": {"keyword": "播放器", "limit": 2}, "status": "pending", "output_file": ""},
            {"idx": 2, "step": "fetch", "tool": "fetch_repo_details", "args": {}, "status": "pending", "output_file": ""},
            {"idx": 3, "step": "report", "tool": "generate_report", "args": {}, "status": "pending", "output_file": ""},
        ],
    }


def test_confirm_restores_pending_plan():
    update = _run(
        {"decision": "confirm", "type": "unknown"},
        "确认",
        intent={"type": "report", "keyword": "播放器", "limit": 2, "deliverables": ["report"]},
        artifacts=_pending_artifacts(),
    )
    assert update["intent"]["decision"] == "confirm"
    assert update["intent"]["keyword"] == "播放器"
    assert [step["step"] for step in update["plan"]] == ["search", "fetch", "report"]
    assert update["progress"]["current_idx"] == 1
    assert update["artifacts"]["proposal"] == {}


def test_revise_keeps_proposal_slots():
    update = _run(
        {"decision": "revise", "type": "report", "limit": 1},
        "只要前 1 个",
        artifacts=_pending_artifacts(),
    )
    assert update["intent"]["decision"] == "revise"
    assert update["intent"]["keyword"] == "播放器"
    assert update["intent"]["limit"] == 1
    assert update["plan"] == []


def test_cancel_clears_proposal():
    update = _run(
        {"decision": "cancel", "type": "unknown"},
        "取消",
        artifacts=_pending_artifacts(),
    )
    assert update["intent"]["decision"] == "cancel"
    assert update["progress"]["clarify"]
    assert update["artifacts"]["proposal"] == {}
