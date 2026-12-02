"""LangGraph 状态图：agent（模型决策）↔ tools（工具执行）循环。"""

import json

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from agent.model import normalize_reply
from agent.prompts import build_system_prompt
from agent.state import AgentState
from tools import contract


def _normalize_reply(message: AIMessage) -> AIMessage:
    """回退 reasoning_content、剥离 <think> 标签，避免「有回答但内容为空」。"""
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
    """归一化工具返回：非契约格式（含 Python 异常原文）统一转 UNKNOWN 事实结果。"""
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict) and not contract.validate_result(data):
            return raw
    return contract.dumps(
        contract.make_error(
            tool_name or "unknown",
            "UNKNOWN",
            "工具返回了非契约格式的结果",
            {"raw_kind": type(raw).__name__},
        )
    )


def build_graph(model, tools, checkpointer, system_prompt: str | None = None):
    """system_prompt 为 None 时使用内置核心提示词（评估等场景不加载 AGENT.md）。"""
    prompt_text = system_prompt if system_prompt is not None else build_system_prompt()
    bound_model = model.bind_tools(tools)
    tool_node = ToolNode(tools, handle_tool_errors=True)

    def agent_node(state: AgentState) -> dict:
        messages = state["messages"]
        if not messages or messages[0].type != "system":
            messages = [SystemMessage(prompt_text), *messages]
        return {"messages": [_normalize_reply(bound_model.invoke(messages))]}

    def tools_node(state: AgentState) -> dict:
        """执行工具并归一化返回，保证进入上下文的内容始终是契约结构。"""
        result = tool_node.invoke(state)
        normalized = []
        for message in result.get("messages", []):
            if isinstance(message, ToolMessage):
                content = _ensure_contract(message.content, message.name)
                if content != message.content:
                    message = ToolMessage(
                        content=content,
                        tool_call_id=message.tool_call_id,
                        name=message.name,
                    )
            normalized.append(message)
        return {"messages": normalized}

    def route(state: AgentState) -> str:
        return "tools" if getattr(state["messages"][-1], "tool_calls", None) else "end"

    builder = StateGraph(AgentState)
    builder.add_node("agent", agent_node)
    builder.add_node("tools", tools_node)
    builder.add_edge(START, "agent")
    builder.add_conditional_edges("agent", route, {"tools": "tools", "end": END})
    builder.add_edge("tools", "agent")
    return builder.compile(checkpointer=checkpointer)
