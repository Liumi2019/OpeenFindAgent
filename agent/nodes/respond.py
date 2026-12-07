"""回答节点：监督提案卡片、澄清一问，或四段式渲染（代码，非模型）。"""

from __future__ import annotations

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig

from agent.nodes.base import emit
from agent.render import render_answer, render_proposal


def build_respond_node():
    def respond_node(state, config: RunnableConfig):
        progress = state.get("progress") or {}
        artifacts = state.get("artifacts") or {}
        clarify = str(progress.get("clarify") or "").strip()
        if progress.get("awaiting_confirm") and (artifacts.get("proposal") or {}).get("active"):
            text = render_proposal(state)
        elif clarify:
            text = clarify
        else:
            text = render_answer(state)
            steps: list[str] = []
            for step in state.get("plan") or []:
                name = str(step.get("step"))
                if step.get("status") == "done" and name not in steps:
                    steps.append(name)
            if steps:
                text = text.replace(
                    "【产物路径】", f"- 执行步骤：{' → '.join(steps)}\n\n【产物路径】", 1
                )
        emit(config, "model_response", node="respond", content=text, tool_calls=[])
        return {"messages": [AIMessage(content=text)]}

    return respond_node
