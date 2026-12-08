"""三段式落盘：全量历史 kind、用户视图按轮追加、LLM 视图按用户轮次分组、开关与失败事件。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

import config
from agent.harness.archive import (
    HISTORY_KINDS,
    USER_VIEW_EXCLUDED,
    USER_VIEW_KINDS,
    MessageArchive,
)
from agent.harness.events import EventLog
from agent.harness.llm_view import LLMViewWriter
from agent.harness.runtime import AgentHarness
from agent.harness.trace import TraceSink
from agent.model import TracedModel, bind_trace, unbind_trace


class _Tool:
    name = "search_projects"
    description = "检索 GitHub 项目"
    args = {"keyword": {"type": "string"}, "limit": {"type": "integer"}}


def _events(path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# ---- kind 契约 ----


def test_kind_sets_are_complete_and_disjoint():
    assert len(HISTORY_KINDS) == 13
    assert set(USER_VIEW_KINDS) | set(USER_VIEW_EXCLUDED) == set(HISTORY_KINDS)
    assert not set(USER_VIEW_KINDS) & set(USER_VIEW_EXCLUDED)
    for kind in ("system", "rules", "tool_registry", "task", "reasoning", "tool_call", "error"):
        assert kind in USER_VIEW_EXCLUDED


def test_archive_writes_every_kind_with_role(run_dir):
    archive = MessageArchive(run_dir)
    for kind in HISTORY_KINDS:
        archive.append_text(kind, f"{kind} 内容", {}, turn=1)
    records = archive.replay()
    assert [record["kind"] for record in records] == list(HISTORY_KINDS)
    assert [record["seq"] for record in records] == list(range(1, len(HISTORY_KINDS) + 1))
    roles = {record["kind"]: record["role"] for record in records}
    assert roles["user"] == "user" and roles["confirm"] == "user"
    assert roles["model"] == "assistant" and roles["summary"] == "assistant"
    assert roles["tool_call"] == "tool" and roles["tool_result"] == "tool"
    assert roles["system"] == "system" and roles["reasoning"] == "system"


def test_user_view_filters_excluded_kinds(run_dir):
    archive = MessageArchive(run_dir)
    for kind in HISTORY_KINDS:
        archive.append_text(kind, kind, {}, turn=1)
    assert {record["kind"] for record in archive.user_view()} == set(USER_VIEW_KINDS)


def test_range_groups_by_turn(run_dir):
    archive = MessageArchive(run_dir)
    archive.append_text("user", "第一轮", {}, turn=1)
    archive.append_text("user", "第二轮", {}, turn=2)
    assert [record["content"] for record in archive.range(1)] == ["第一轮"]
    assert [record["content"] for record in archive.range(2)] == ["第二轮"]


def test_user_view_hides_internal_model_records(run_dir):
    archive = MessageArchive(run_dir)
    archive.append_text("user", "问题", {}, turn=1)
    archive.append_text("model", '{"type":"basic"}', {"internal": True, "purpose": "intent"}, turn=1)
    archive.append_text("model", "内部计划", {"internal": True, "purpose": "plan"}, turn=1)
    archive.append_text("summary", "面向用户的回答", {}, turn=1)

    assert [record["content"] for record in archive.user_view()] == ["问题", "面向用户的回答"]
    text = archive.append_user_view(1)
    assert "面向用户的回答" in text
    assert '{"type":"basic"}' not in text and "内部计划" not in text


# ---- 用户视图：只追加 ----


def test_user_view_appends_without_rewriting(run_dir):
    archive = MessageArchive(run_dir)
    archive.append_text("user", "第一轮问题", {}, turn=1)
    archive.append_text("model", "第一轮回答", {}, turn=1)
    archive.append_user_view(1)
    first = archive.user_view_path.read_text(encoding="utf-8")

    archive.append_text("user", "第二轮问题", {}, turn=2)
    archive.append_text("summary", "第二轮回答", {}, turn=2)
    archive.append_user_view(2)
    second = archive.user_view_path.read_text(encoding="utf-8")

    assert second.startswith(first)
    assert second[len(first):].count("第二轮问题") == 1

    archive.append_user_view(2)
    assert archive.user_view_path.read_text(encoding="utf-8") == second


def test_user_view_skips_out_of_order_turn(run_dir):
    archive = MessageArchive(run_dir)
    archive.append_text("user", "第一轮", {}, turn=1)
    archive.append_user_view(1)
    before = archive.user_view_path.read_text(encoding="utf-8")

    archive.append_text("user", "第三轮", {}, turn=3)
    assert archive.append_user_view(3) is None
    assert archive.user_view_path.read_text(encoding="utf-8") == before


def test_user_view_block_is_reading_oriented(run_dir):
    archive = MessageArchive(run_dir)
    archive.append_text("user", "查找播放器前 3 个", {}, turn=1)
    archive.append_text(
        "confirm", "confirm", {"decision": "confirm", "steps": ["search", "report"]}, turn=1
    )
    archive.append_text("step", "search", {"idx": 1, "status": "done"}, turn=1)
    archive.append_text(
        "tool_result",
        json.dumps(
            {"status": "success", "output_file": "temp/player.json", "facts": {"count": 3, "failed": []}},
            ensure_ascii=False,
        ),
        {"tool": "search_projects"},
        turn=1,
    )
    archive.append_text("summary", "【结论】完成", {}, turn=1)
    text = archive.append_user_view(1)

    assert text.startswith("── 第 1 轮 · ")
    assert "你：查找播放器前 3 个" in text
    assert "你（确认）：确认；步骤：search → report" in text
    assert "工具：search_projects 完成，3 项，产物 player.json" in text
    assert "助手：【结论】完成" in text
    assert "\n步骤：" not in text  # 确认行已含步骤，不再重复
    assert "|" not in text and "{" not in text


# ---- 写入失败 ----


def test_archive_write_failure_emits_event(run_dir):
    events = EventLog(run_dir)
    archive = MessageArchive(run_dir, events=events)
    archive.path = run_dir  # 目录：以 "a" 打开会抛 OSError

    with pytest.raises(OSError):
        archive.append_text("user", "写不进去", {}, turn=1)

    assert any(item["type"] == "archive_write_failed" for item in _events(events.path))


# ---- LLM 视图：用户轮次 + 轮内调用编号 ----


def test_llm_view_disabled_writes_nothing(run_dir):
    writer = LLMViewWriter(run_dir, enabled=False)
    assert writer.record(1, 1, "act", [HumanMessage(content="你好")], []) is None
    assert not writer.path.exists()


def test_llm_view_groups_by_user_turn(run_dir):
    writer = LLMViewWriter(run_dir, enabled=True)
    long_text = "长文本" * 500
    messages = [
        SystemMessage(content="系统提示词全文"),
        SystemMessage(content="【任务上下文】意图=basic", additional_kwargs={"kind": "task"}),
        HumanMessage(content="第一轮问题"),
        AIMessage(
            content=long_text,
            tool_calls=[{"name": "search_projects", "args": {"keyword": "播放器", "limit": 3}, "id": "call-1"}],
        ),
        ToolMessage(content=long_text, tool_call_id="call-1", name="search_projects"),
    ]
    writer.record(1, 1, "intent", [SystemMessage(content="意图提示词"), HumanMessage(content="第一轮问题")], [])
    writer.record(1, 2, "plan", [SystemMessage(content="计划提示词"), HumanMessage(content="第一轮问题")], [])
    writer.record(1, 3, "act", messages, [_Tool()])
    writer.record(2, 1, "intent", [SystemMessage(content="意图提示词"), HumanMessage(content="第二轮问题")], [])

    text = writer.path.read_text(encoding="utf-8")
    assert text.count("## 第 1 次对话") == 1  # 同一轮只写一次大标题
    assert text.count("## 第 2 次对话") == 1
    assert "### 1.1 · intent" in text
    assert "### 1.2 · plan" in text
    assert "### 1.3 · act" in text
    assert "### 2.1 · intent" in text
    for label in ("【系统提示词】", "【工具注册信息】", "【历史对话】", "【后缀信息】"):
        assert text.count(label) == 4
    assert long_text in text
    assert '工具调用：search_projects({"keyword": "播放器", "limit": 3})' in text
    assert "【任务上下文】意图=basic" in text
    assert "发送顺序：system → task → user → assistant → tool" in text


# ---- 模型包装 ----


class _Sink:
    def __init__(self):
        self.requests = []
        self.responses = []

    def record_request(self, purpose, messages, tools):
        self.requests.append((purpose, [str(m.content) for m in messages], [tool.name for tool in tools]))

    def record_response(self, purpose, reply):
        self.responses.append((purpose, str(reply.content)))


class _EchoModel:
    model = "echo-model"

    def __init__(self):
        self.seen = []

    def invoke(self, messages, *args, **kwargs):
        self.seen.append(messages)
        return AIMessage(content="ok")

    def bind_tools(self, tools):
        return self


def test_traced_model_records_request_and_response():
    sink = _Sink()
    model = TracedModel(_EchoModel(), "act")
    bind_trace(sink)
    try:
        reply = model.bind_tools([_Tool()]).invoke([HumanMessage(content="问题")])
    finally:
        unbind_trace()

    assert reply.content == "ok"
    assert model.model == "echo-model"
    assert sink.requests == [("act", ["问题"], ["search_projects"])]
    assert sink.responses == [("act", "ok")]
    assert model.invoke([HumanMessage(content="无 sink")]).content == "ok"


# ---- TraceSink：提示词与响应按调用落盘 ----


def test_trace_sink_writes_prompt_and_response(run_dir):
    events = EventLog(run_dir)
    archive = MessageArchive(run_dir, events=events)
    view = LLMViewWriter(run_dir, enabled=True, events=events)
    sink = TraceSink(archive, view, rules_text="用户规则原文", rules_meta={"sha8": "abc123"})
    sink.begin_turn(1)

    sink.record_request("intent", [SystemMessage(content="意图提示词"), HumanMessage(content="问题")], [])
    sink.record_response("intent", AIMessage(content='{"type":"basic"}'))
    assert sink.response_recorded() is True

    sink.record_request(
        "act",
        [
            SystemMessage(content="静态系统提示词"),
            SystemMessage(content="【任务上下文】步骤=1/1", additional_kwargs={"kind": "task"}),
            HumanMessage(content="问题"),
        ],
        [_Tool()],
    )
    sink.record_response("act", AIMessage(content=""))
    sink.record_request("intent", [SystemMessage(content="意图提示词"), HumanMessage(content="问题")], [])

    records = archive.replay()
    kinds = [record["kind"] for record in records]
    assert kinds.count("rules") == 1
    assert kinds.count("system") == 2  # 意图提示词 + 静态（同轮同用途同文不重复）
    assert kinds.count("task") == 1
    assert kinds.count("tool_registry") == 1
    assert kinds.count("model") == 2

    intent_system = next(r for r in records if r["kind"] == "system" and r["meta"]["purpose"] == "intent")
    assert intent_system["meta"]["turn"] == 1 and intent_system["meta"]["call"] == 1
    act_system = next(r for r in records if r["kind"] == "system" and r["meta"]["purpose"] == "act")
    assert act_system["meta"]["call"] == 2
    assert all(record["meta"]["turn"] == 1 for record in records)

    view_text = view.path.read_text(encoding="utf-8")
    assert view_text.count("## 第 1 次对话") == 1
    for title in ("### 1.1 · intent", "### 1.2 · act", "### 1.3 · intent"):
        assert title in view_text


# ---- harness 写入点 ----


def _harness_with_archive(run_dir) -> AgentHarness:
    events = EventLog(run_dir)
    harness = AgentHarness(graph=None)
    harness.run_dir = run_dir
    harness.events = events
    harness.archive = MessageArchive(run_dir, events=events)
    return harness


def test_log_message_falls_back_when_model_unwrapped(run_dir):
    harness = _harness_with_archive(run_dir)
    harness._log_message(
        "act",
        AIMessage(
            content="正文",
            additional_kwargs={"reasoning_content": "思考过程"},
            tool_calls=[{"name": "search_projects", "args": {"keyword": "播放器"}, "id": "call-1"}],
        ),
        1,
        "search",
    )
    harness._log_message(
        "tools",
        ToolMessage(content='{"status":"success"}', tool_call_id="call-1", name="search_projects"),
        1,
    )

    records = harness.archive.replay()
    assert [record["kind"] for record in records] == ["reasoning", "model", "tool_call", "tool_result"]
    model_record = next(record for record in records if record["kind"] == "model")
    assert model_record["content"] == "正文"
    assert "思考过程" not in model_record["content"]
    call = next(record for record in records if record["kind"] == "tool_call")
    assert "search_projects" in call["content"] and "播放器" in call["content"]
    assert call["meta"]["step"] == "search"
    assert all(record["meta"]["turn"] == 1 for record in records)


def test_log_message_does_not_duplicate_sink_model(run_dir):
    harness = _harness_with_archive(run_dir)
    harness.trace = TraceSink(harness.archive, None)
    harness.trace.begin_turn(1)
    harness.trace.record_request("act", [HumanMessage(content="问题")], [])
    message = AIMessage(
        content="模型正文",
        tool_calls=[{"name": "search_projects", "args": {}, "id": "call-1"}],
    )
    harness.trace.record_response("act", message)

    harness._log_message("act", message, 1, "search")

    records = harness.archive.replay()
    kinds = [record["kind"] for record in records]
    assert kinds.count("model") == 1
    assert kinds.count("tool_call") == 1
    tool_call = next(record for record in records if record["kind"] == "tool_call")
    assert tool_call["meta"]["call"] == 1


class _StubGraph:
    """两轮桩图：第一轮出提案，第二轮确认并作答。"""

    def __init__(self):
        self.rounds = 0

    def get_state(self, run_config):
        return SimpleNamespace(values={})

    def stream(self, seed, run_config, stream_mode="updates"):
        self.rounds += 1
        if self.rounds == 1:
            yield {"intent": {"intent": {"type": "basic", "decision": "new"}}}
            yield {
                "plan": {
                    "plan": [{"idx": 1, "step": "search", "tool": "search_projects", "status": "pending"}],
                    "progress": {"awaiting_confirm": True},
                }
            }
            yield {"respond": {"messages": [AIMessage(content="已准备执行计划")]}}
        else:
            yield {
                "intent": {
                    "intent": {"type": "basic", "decision": "confirm"},
                    "plan": [{"idx": 1, "step": "search", "tool": "search_projects", "status": "done"}],
                }
            }
            yield {"respond": {"messages": [AIMessage(content="【结论】完成")]}}
            yield {"act": {"messages": [AIMessage(content="")]}}


def test_harness_run_produces_three_views(run_dir, monkeypatch):
    monkeypatch.setattr(config, "create_session_dir", lambda once=False: run_dir)
    monkeypatch.setattr(
        "agent.harness.runtime.env_probe.preflight",
        lambda *args, **kwargs: {
            "ok": True,
            "checks": {key: {"ok": True} for key in ("ollama", "chrome", "git", "network", "output_dir")},
            "context_length": 8192,
            "blocked": "",
        },
    )
    harness = AgentHarness(_StubGraph())
    harness.start_session()
    assert harness.run("查找播放器", "t1") == "已准备执行计划"
    assert harness.run("确认", "t1") == "【结论】完成"

    records = harness.archive.replay()
    kinds = {record["kind"] for record in records}
    assert {"user", "confirm", "model", "step", "summary"} <= kinds
    assert "system" not in kinds  # 桩图未调用模型，不写提示词
    assert [record["meta"]["turn"] for record in records if record["kind"] == "user"] == [1, 2]
    assert not harness.llm_view.path.exists()  # 默认关闭

    view = harness.archive.user_view_path.read_text(encoding="utf-8")
    assert view.count("── 第 ") == 2
    assert "你：查找播放器" in view
    assert "你（确认）：确认；步骤：search" in view
    assert "助手：【结论】完成" in view
