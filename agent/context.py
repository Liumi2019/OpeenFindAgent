"""上下文管理：静态前缀 + L2 任务上下文 + 历史裁剪。V7 只裁剪，不摘要。"""

from __future__ import annotations

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, ToolMessage

import config
from agent.prompts import count_chars
from tools.perception.trust import TrustedText


class ContextOverflow(RuntimeError):
    """历史无法裁剪到预算内。"""


class ContextManager:
    def __init__(self):
        self._cache: dict[str, int] = {}

    def probe(self, model) -> int:
        name = getattr(model, "model", "") or str(model)
        if name in self._cache:
            return self._cache[name]
        try:
            from tools.perception.env import check_ollama

            info = check_ollama(name)
            value = int(info.get("context_length") or 0) if info.get("ok") else 0
        except Exception:
            value = 0
        if value <= 0:
            value = config.CONTEXT_FALLBACK_TOKENS
        self._cache[name] = value
        return value

    def budget(self, context_length: int) -> int:
        tokens = int(context_length * (1 - config.CONTEXT_RESERVE_RATIO))
        return int(tokens * config.CONTEXT_CHARS_PER_TOKEN)

    def task_context(self, state: dict) -> str:
        intent = state.get("intent") or {}
        progress = state.get("progress") or {}
        artifacts = state.get("artifacts") or {}
        evaluation = state.get("evaluation") or {}
        plan = state.get("plan") or []
        idx = progress.get("current_idx", 0)
        current = plan[idx - 1]["step"] if 0 < idx <= len(plan) else "无"
        fields = [
            f"意图={intent.get('type', 'unknown')}",
            f"交付={','.join(intent.get('deliverables') or []) or '无'}",
            f"步骤={idx}/{len(plan)} {current}",
            f"已完成={progress.get('done') or []}",
            f"产物={_paths(artifacts)}",
            f"上次错误={progress.get('last_error') or '无'}",
            f"评价={'通过' if evaluation.get('passed') else '未评'}",
        ]
        text = "【任务上下文】" + "；".join(fields)
        while count_chars(text) > 300:
            for prefix in ("评价=", "已完成=", "产物=", "上次错误="):
                parts = text.split("；")
                kept = [part for part in parts if not part.startswith(prefix)]
                if len(kept) != len(parts):
                    text = "；".join(kept)
                    break
            else:
                text = text[:300] + "…"
                break
        return text

    def assemble(self, static_prompt: TrustedText, task_message: str, history: list[BaseMessage]) -> list[BaseMessage]:
        filtered = [
            message for message in history
            if not (getattr(message, "additional_kwargs", {}) or {}).get("kind") == "task"
        ]
        messages = [
            SystemMessage(content=TrustedText(static_prompt)),
            SystemMessage(content=task_message, additional_kwargs={"kind": "task"}),
            *filtered,
        ]
        return messages

    def trim(self, messages: list[BaseMessage], budget_chars: int) -> list[BaseMessage]:
        if budget_chars <= 0:
            raise ContextOverflow("history_chars <= 0")
        trimmed = list(messages)
        if _total_chars(trimmed) <= budget_chars:
            return trimmed

        tool_indices = [i for i, message in enumerate(trimmed) if isinstance(message, ToolMessage)]
        for index in tool_indices[:-2]:
            trimmed[index] = ToolMessage(
                content='{"truncated": true}',
                tool_call_id=trimmed[index].tool_call_id,
                name=trimmed[index].name,
            )
        if _total_chars(trimmed) <= budget_chars:
            return trimmed

        while _total_chars(trimmed) > budget_chars and len(trimmed) > 4:
            human_positions = [i for i, m in enumerate(trimmed) if isinstance(m, HumanMessage)]
            if len(human_positions) <= 1:
                break
            del trimmed[human_positions[0]:human_positions[1]]
        if _total_chars(trimmed) > budget_chars:
            raise ContextOverflow(f"{_total_chars(trimmed)} > {budget_chars}")
        return trimmed


def _paths(artifacts: dict) -> str:
    names = []
    for key in ("search_json", "details_json", "analysis_path", "report_md"):
        value = str(artifacts.get(key) or "")
        if value:
            names.append(value.replace("\\", "/").split("/")[-1][:40])
    return ",".join(names) or "无"


def _total_chars(messages: list[BaseMessage]) -> int:
    return sum(len(str(getattr(message, "content", ""))) for message in messages)
