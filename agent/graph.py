"""LangGraph 状态图：intent → plan → act ↔ tools → evaluate → recover → respond。"""

from __future__ import annotations

import json

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

import config
from agent.context import ContextManager
from agent.model import normalize_reply
from agent.nodes.act import build_act_node
from agent.nodes.evaluate import build_evaluate_node
from agent.nodes.intent import build_intent_node
from agent.nodes.plan import build_plan_node
from agent.nodes.recover import build_recover_node
from agent.nodes.respond import build_respond_node
from agent.state import TaskState
from domains.github_finder import profile as default_profile
from tools import contract


def _normalize_reply(message: AIMessage) -> AIMessage:
    text = normalize_reply(
        message.content, message.additional_kwargs.get("reasoning_content")
    )
    if text == (message.content or ""):
        return message
    return AIMessage(
        content=text,
        tool_calls=message.tool_calls,
        additional_kwargs=dict(message.additional_kwargs),
        id=message.id,
    )


def _ensure_contract(raw, tool_name: str | None) -> str:
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict) and not contract.validate_result(data):
            return raw
    return contract.dumps(
        contract.make_error(
            tool_name or "unknown", "UNKNOWN", "工具返回了非契约格式的结果",
            {"raw_kind": type(raw).__name__},
        )
    )


def build_graph(model, registry, checkpointer, system_prompt, profile=None,
                context: ContextManager | None = None, intent_model=None, plan_model=None):
    profile = profile or default_profile
    context = context or ContextManager()
    tools = registry.tools
    tool_node = ToolNode(tools, handle_tool_errors=True)

    intent_node = build_intent_node(intent_model or model, profile, attempts=config.INTENT_MAX_ATTEMPTS)
    plan_node = build_plan_node(
        profile, _memory(), config.MAX_REWORK, config.MAX_SEARCH_ATTEMPTS,
        config.MAX_PLAN_STEPS, model=plan_model or model,
    )
    act_node = build_act_node(model, registry, context, system_prompt)
    evaluate_node = build_evaluate_node()
    recover_node = build_recover_node(profile)
    respond_node = build_respond_node()

    def tools_node(state, config: RunnableConfig):
        result = tool_node.invoke(state, config)
        normalized = []
        for message in result.get("messages", []):
            if isinstance(message, ToolMessage):
                content = _ensure_contract(message.content, message.name)
                if content != message.content:
                    message = ToolMessage(
                        content=content, tool_call_id=message.tool_call_id, name=message.name
                    )
            normalized.append(message)
        return {"messages": normalized}

    def after_intent(state):
        intent = state.get("intent") or {}
        decision = intent.get("decision") or "new"
        if decision == "confirm":
            return "act"
        if decision == "cancel":
            return "respond"
        if decision == "revise":
            return "plan"
        if intent.get("type") == "unknown" or not intent.get("deliverables"):
            return "respond"
        return "plan"

    def after_plan(state):
        if (state.get("progress") or {}).get("awaiting_confirm"):
            return "respond"
        plan = state.get("plan") or []
        if not plan:
            return "respond"
        if all(step.get("status") in ("done", "skipped") for step in plan):
            return "respond"
        return "act"

    def after_act(state):
        messages = state.get("messages") or []
        last = messages[-1] if messages else None
        if getattr(last, "tool_calls", None):
            return "tools"
        if (state.get("progress") or {}).get("last_error"):
            return "recover"
        if int((state.get("progress") or {}).get("current_idx") or 0) > len(state.get("plan") or []):
            return "evaluate"
        return "act"

    def after_tools(state):
        return "act"

    def after_evaluate(state):
        evaluation = state.get("evaluation") or {}
        progress = state.get("progress") or {}
        if evaluation.get("passed"):
            return "respond"
        if evaluation.get("reworkable") and progress.get("rework", 0) < config.MAX_REWORK:
            return "plan"
        return "recover"

    def after_recover(state):
        history = (state.get("attempts") or {}).get("recovery") or []
        action = history[-1].get("action") if history else "abort"
        if action == "retry_once":
            return "act"
        if action == "add_search":
            return "plan"
        return "respond"

    builder = StateGraph(TaskState)
    builder.add_node("intent", intent_node)
    builder.add_node("plan", plan_node)
    builder.add_node("act", act_node)
    builder.add_node("tools", tools_node)
    builder.add_node("evaluate", evaluate_node)
    builder.add_node("recover", recover_node)
    builder.add_node("respond", respond_node)
    builder.add_edge(START, "intent")
    builder.add_conditional_edges("intent", after_intent, {"respond": "respond", "plan": "plan", "act": "act"})
    builder.add_conditional_edges("plan", after_plan, {"respond": "respond", "act": "act"})
    builder.add_conditional_edges(
        "act", after_act, {"tools": "tools", "act": "act", "evaluate": "evaluate", "recover": "recover"}
    )
    builder.add_edge("tools", "act")
    builder.add_conditional_edges(
        "evaluate", after_evaluate, {"respond": "respond", "plan": "plan", "recover": "recover"}
    )
    builder.add_conditional_edges(
        "recover", after_recover, {"act": "act", "plan": "plan", "respond": "respond"}
    )
    builder.add_edge("respond", END)
    return builder.compile(checkpointer=checkpointer)


def _memory():
    from agent.memory import Memory

    return Memory()
