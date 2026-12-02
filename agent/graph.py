"""LangGraph 状态图：agent（模型决策）↔ tools（工具执行）循环。"""

from langchain_core.messages import SystemMessage
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from agent.prompts import build_system_prompt
from agent.state import AgentState


def build_graph(model, tools, checkpointer, system_prompt: str | None = None):
    """system_prompt 为 None 时使用内置核心提示词（评估等场景不加载 AGENT.md）。"""
    prompt_text = system_prompt if system_prompt is not None else build_system_prompt()
    bound_model = model.bind_tools(tools)
    tool_node = ToolNode(tools, handle_tool_errors=True)

    def agent_node(state: AgentState) -> dict:
        messages = state["messages"]
        if not messages or messages[0].type != "system":
            messages = [SystemMessage(prompt_text), *messages]
        return {"messages": [bound_model.invoke(messages)]}

    def route(state: AgentState) -> str:
        return "tools" if getattr(state["messages"][-1], "tool_calls", None) else "end"

    builder = StateGraph(AgentState)
    builder.add_node("agent", agent_node)
    builder.add_node("tools", tool_node)
    builder.add_edge(START, "agent")
    builder.add_conditional_edges("agent", route, {"tools": "tools", "end": END})
    builder.add_edge("tools", "agent")
    return builder.compile(checkpointer=checkpointer)
