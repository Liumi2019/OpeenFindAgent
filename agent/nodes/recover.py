"""恢复节点：错误码 → 策略表；只做有限重试、降级、澄清与回退。"""

from __future__ import annotations

import config
from agent.nodes.base import emit
from langchain_core.runnables import RunnableConfig


def _clarify_text(facts: dict) -> str:
    names = facts.get("valid_names") or []
    if names:
        return "可选项目：" + "、".join(str(name) for name in names[:10]) + "。请说明要下载第几个或哪个项目。"
    return "请说明要下载第几个项目，或补充检索关键字。"


def build_recover_node(profile):
    max_retry = config.MAX_TOOL_RETRY
    max_search = config.MAX_SEARCH_ATTEMPTS

    def recover_node(state, config: RunnableConfig):
        progress = dict(state.get("progress") or {})
        attempts = dict(state.get("attempts") or {})
        plan = [dict(step) for step in state.get("plan") or []]
        evaluation = dict(state.get("evaluation") or {})
        artifacts = dict(state.get("artifacts") or {})

        code = progress.get("last_error") or "UNKNOWN"
        if evaluation.get("checks") and not evaluation.get("passed") and not evaluation.get("reworkable"):
            code = "UNKNOWN"
            action = "degrade"
        else:
            action = profile.RECOVERY.get(code, "abort")
        index = int(progress.get("current_idx") or 1)
        step = plan[index - 1] if 0 < index <= len(plan) else {}
        history = attempts.get("recovery") or []

        if action == "retry_once":
            already = any(
                item.get("step") == step.get("step") and item.get("code") == code
                for item in history
            )
            if attempts.get("tool_retry", 0) >= max_retry or already:
                action = "degrade"

        if action == "add_search":
            keyword = str((state.get("intent") or {}).get("keyword") or "").strip()
            can_narrow = " " in keyword and len(keyword.split()[0]) >= 2
            if attempts.get("search", 0) >= max_search or not can_narrow:
                action = "degrade"

        if action == "retry_once":
            plan[index - 1] = {**step, "status": "pending"}
            update = {
                "plan": plan,
                "progress": {**progress, "current_idx": index, "last_error": ""},
                "attempts": {
                    **attempts,
                    "tool_retry": attempts.get("tool_retry", 0) + 1,
                    "recovery": history + [{"code": code, "action": action,
                                            "step": step.get("step", ""),
                                            "attempt": attempts.get("tool_retry", 0) + 1}],
                },
            }
        elif action == "add_search":
            update = {
                "progress": {**progress, "last_error": "EMPTY_RESULTS"},
                "attempts": {
                    **attempts,
                    "recovery": history + [{"code": code, "action": action,
                                            "step": step.get("step", ""),
                                            "attempt": attempts.get("search", 0) + 1}],
                },
            }
        elif action == "clarify":
            facts = artifacts.get("last_facts") or {}
            update = {
                "progress": {**progress, "clarify": _clarify_text(facts), "last_error": ""},
                "attempts": {
                    **attempts,
                    "recovery": history + [{"code": code, "action": action,
                                            "step": step.get("step", ""), "attempt": 1}],
                },
            }
        else:
            remaining = [
                {**item, "status": "skipped"} if item.get("status") in ("pending", "running") else item
                for item in plan
            ]
            update = {
                "plan": remaining,
                "progress": {
                    **progress,
                    "current_idx": len(plan) + 1,
                    "degraded": True,
                    "last_error": "",
                },
                "attempts": {
                    **attempts,
                    "recovery": history + [{"code": code, "action": action,
                                            "step": step.get("step", ""), "attempt": 1}],
                },
            }
        emit(config, "recovery", code=code, action=action, step=step.get("step", ""),
             attempt=len(update["attempts"]["recovery"]))
        return update

    return recover_node
