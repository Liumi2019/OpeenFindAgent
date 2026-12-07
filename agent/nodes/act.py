"""执行节点：每步只绑定一个工具，模型只填参数；链参与确认由代码保证。"""

from __future__ import annotations

import json
import uuid

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables import RunnableConfig

import config
from agent.model import normalize_reply
from agent.nodes.base import emit, last_human_text

_CHAIN_SOURCE = {
    "fetch": "search_json",
    "report": "details_json",
    "download": "search_json",
}


def is_user_confirmation(text: str) -> bool:
    lowered = (text or "").strip().lower()
    if not lowered:
        return False
    if any(word in lowered for word in config.DOWNLOAD_DENY_WORDS):
        return False
    return any(word in lowered for word in config.DOWNLOAD_CONFIRM_WORDS)


def _default_args(step: dict, intent: dict, artifacts: dict, confirmed: bool) -> dict:
    name = step.get("step")
    if name == "search":
        return {
            "keyword": intent.get("keyword") or "",
            "limit": int(intent.get("limit") or 0) or config.SEARCH_DEFAULT_LIMIT,
        }
    if name == "fetch":
        return {
            "json_path": artifacts.get("search_json", ""),
            "limit": int(intent.get("limit") or 0),
        }
    if name == "report":
        return {
            "json_path": artifacts.get("details_json", ""),
            "title": intent.get("keyword", ""),
        }
    return {
        "json_path": artifacts.get("search_json", ""),
        "selection": intent.get("selection", ""),
        "target_dir": "",
        "confirmed": confirmed,
    }


def _merge_args(step: dict, provided: dict, intent: dict, artifacts: dict, confirmed: bool) -> dict:
    args = _default_args(step, intent, artifacts, confirmed)
    for key, value in (provided or {}).items():
        if key in args:
            args[key] = value
    # 检索口径由意图决定：模型的 keyword/limit 只作缺省补充，避免产物关键字与意图不一致导致复用失效。
    if step.get("step") == "search":
        if intent.get("keyword"):
            args["keyword"] = intent["keyword"]
        if int(intent.get("limit") or 0) > 0:
            args["limit"] = int(intent["limit"])
    if step.get("step") == "fetch":
        args["limit"] = int(intent.get("limit") or 0)
    source = _CHAIN_SOURCE.get(step.get("step"))
    if source:
        args["json_path"] = artifacts.get(source, "")
    if step.get("step") == "download":
        args["confirmed"] = confirmed
        if not str(args.get("selection") or "").strip():
            args["selection"] = intent.get("selection", "")
    try:
        if "limit" in args:
            args["limit"] = int(args["limit"] or 0)
    except (TypeError, ValueError):
        args["limit"] = 0
    return args


def _consume(state, config) -> dict:
    plan = [dict(step) for step in state.get("plan") or []]
    progress = dict(state.get("progress") or {})
    artifacts = dict(state.get("artifacts") or {})
    attempts = dict(state.get("attempts") or {})
    index = int(progress.get("current_idx") or 1)
    if not 1 <= index <= len(plan):
        return {}
    step = plan[index - 1]
    message = state.get("messages")[-1]
    try:
        data = json.loads(message.content) if isinstance(message.content, str) else {}
    except json.JSONDecodeError:
        data = {}
    status = data.get("status", "failed")
    facts = data.get("facts") or {}
    error = data.get("error") or {}
    code = error.get("code", "")

    step["output_file"] = data.get("output_file", "") or step.get("output_file", "")
    if step.get("step") == "search":
        artifacts["search_json"] = data.get("output_file", "")
        artifacts["last_facts"] = facts
        if int(facts.get("count") or 0) == 0:
            code = "EMPTY_RESULTS"
    elif step.get("step") == "fetch":
        artifacts["details_json"] = facts.get("details_path", "")
        artifacts["last_facts"] = facts
        artifacts["failed"] = (artifacts.get("failed") or []) + list(facts.get("failed") or [])
    elif step.get("step") == "report":
        artifacts["report_md"] = facts.get("report_path", "")
        artifacts["analysis_path"] = facts.get("analysis_path", "")
        artifacts["last_facts"] = facts
        artifacts["failed"] = (artifacts.get("failed") or []) + list(facts.get("failed") or [])
    else:
        if facts.get("cloned"):
            artifacts["downloads"] = (artifacts.get("downloads") or []) + list(facts.get("cloned") or [])
        artifacts["failed"] = (artifacts.get("failed") or []) + list(facts.get("failed") or [])
        artifacts["last_facts"] = facts

    done = status in ("success", "partial", "plan")
    step["status"] = "done" if done else "failed"
    progress["done"] = sorted(set((progress.get("done") or []) + [index]))
    progress["current_idx"] = index + 1
    progress["last_error"] = "" if done and not code else (code or "UNKNOWN")
    if done and not code:
        attempts["tool_retry"] = 0
    emit(
        config,
        "step_end",
        idx=index,
        step=step.get("step"),
        status=step["status"],
        output_file=step.get("output_file", ""),
        error_code=code,
        elapsed_s=0,
    )
    return {"plan": plan, "progress": progress, "artifacts": artifacts, "attempts": attempts}


def build_act_node(model, registry, context, system_prompt: str):
    def act_node(state, config: RunnableConfig):
        messages = state.get("messages") or []
        plan_now = state.get("plan") or []
        index_now = int((state.get("progress") or {}).get("current_idx") or 1)
        expected = plan_now[index_now - 1] if 0 < index_now <= len(plan_now) else {}
        if (
            messages
            and isinstance(messages[-1], ToolMessage)
            and expected.get("status") == "running"
            and getattr(messages[-1], "name", "") == expected.get("tool")
        ):
            return _consume(state, config)

        plan = [dict(step) for step in state.get("plan") or []]
        progress = dict(state.get("progress") or {})
        index = int(progress.get("current_idx") or 1)
        pending = next(
            (step for step in plan if step["idx"] >= index and step["status"] == "pending"),
            None,
        )
        if pending is None:
            return {"progress": {**progress, "current_idx": len(plan) + 1}}
        index = pending["idx"]
        step = pending
        intent = state.get("intent") or {}
        artifacts = state.get("artifacts") or {}
        confirmed = is_user_confirmation(last_human_text(messages))
        tool = registry.bind_step_tool(step["tool"])

        emit(config, "step_start", idx=index, step=step.get("step"), tool=step["tool"],
             layer=registry.layer(step["tool"]))
        task = context.task_context({**state, "progress": {**progress, "current_idx": index}})
        assembled = context.assemble(system_prompt, task, messages)
        bound = model.bind_tools([tool])
        reply = bound.invoke(assembled)
        text = normalize_reply(
            getattr(reply, "content", ""), getattr(reply, "additional_kwargs", {}).get("reasoning_content")
        )
        calls = list(getattr(reply, "tool_calls", []) or [])
        emit(config, "model_response", node="act", content=text, tool_calls=calls)

        valid = len(calls) == 1 and calls[0].get("name") == step["tool"]
        if calls and not valid:
            emit(config, "tool_choice_mismatch", expected=step["tool"], actual=[c.get("name") for c in calls])
        if valid:
            args = _merge_args(step, calls[0].get("args") or {}, intent, artifacts, confirmed)
            overrides = {
                key: {"from": (calls[0].get("args") or {}).get(key), "to": value}
                for key, value in args.items()
                if key in ("json_path", "confirmed")
                and (calls[0].get("args") or {}).get(key) != value
            }
            for key, change in overrides.items():
                emit(config, "act_args_overridden", step=step.get("step"), field=key,
                     from_=change["from"], to=change["to"])
            call = {"name": step["tool"], "args": args, "id": calls[0].get("id") or f"call_{uuid.uuid4().hex[:8]}", "type": "tool_call"}
        else:
            args = _merge_args(step, {}, intent, artifacts, confirmed)
            emit(config, "act_fallback", step=step.get("step"), tool=step["tool"], reason="no_tool_call")
            call = {"name": step["tool"], "args": args, "id": f"call_{uuid.uuid4().hex[:8]}", "type": "tool_call"}

        plan[index - 1] = {**step, "status": "running", "args": args}
        return {
            "messages": [AIMessage(content=text if valid else "", tool_calls=[call])],
            "plan": plan,
            "progress": {**progress, "current_idx": index},
        }

    return act_node
