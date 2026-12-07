"""计划节点：模型产出步骤 JSON → 代码校验 → 固定格式提案，等待用户确认。"""

from __future__ import annotations

import json
import re

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig

import config as app_config
from agent.model import normalize_reply
from agent.nodes.base import emit, last_human_text
from domains.github_finder.prompts import PLAN_SYSTEM_PROMPT
from tools.perception.trust import TrustedText

_ACTIONS = ("search", "fetch", "report", "download")
_CHECK_TO_STEP = {
    "report_exists": "report",
    "dimensions_complete": "report",
    "plan_ready": "download",
}
_PROPOSAL_QUESTION = "请回复「确认」执行；如需调整，直接说明要改的内容；回复「取消」放弃。"


def plan_key(deliverables: list[str]) -> str:
    if "report" in deliverables and "download" in deliverables:
        return "report+download"
    if "report" in deliverables:
        return "report"
    if "download" in deliverables:
        return "download"
    return "search"


def _extract_json(content: str) -> dict | None:
    decoder = json.JSONDecoder()
    start = content.find("{")
    while start != -1:
        try:
            parsed, _ = decoder.raw_decode(content[start:])
        except json.JSONDecodeError:
            start = content.find("{", start + 1)
            continue
        if isinstance(parsed, dict):
            return parsed
        start = content.find("{", start + 1)
    return None


def _run_dir(config: RunnableConfig) -> str:
    try:
        return str(config["configurable"]["run_dir"])
    except Exception:
        return "."


def _slug(keyword: str) -> str:
    return re.sub(r"[^\w-]+", "_", keyword or "")[:50] or "search"


def _expected_paths(intent: dict, artifacts: dict, run_dir: str) -> dict[str, str]:
    slug = _slug(str(intent.get("keyword") or ""))
    return {
        "search": str(artifacts.get("search_json") or f"{run_dir}/temp/{slug}.json"),
        "fetch": str(artifacts.get("details_json") or f"{run_dir}/temp/{slug}-details.json"),
        "report": str(artifacts.get("report_md") or f"{run_dir}/report/{slug}-details-report.md"),
        "download": f"{run_dir}/downloads",
    }


def _valid_order(actions: list[str], artifacts: dict) -> bool:
    """校验动作顺序；计划省略的上游阶段可由已有产物满足。"""
    done: set[str] = set()
    if "search" not in actions and artifacts.get("search_json"):
        done.add("search")
    if "fetch" not in actions and artifacts.get("details_json"):
        done.add("fetch")
    for action in actions:
        if action == "search":
            if done:
                return False
            done.add("search")
        elif action == "fetch":
            if "search" not in done or "fetch" in done:
                return False
            done.add("fetch")
        elif action == "report":
            if "fetch" not in done or "report" in done:
                return False
            done.add("report")
        elif action == "download":
            if "search" not in done or "download" in done:
                return False
            done.add("download")
        else:
            return False
    return True


def _normalize_plan(candidate: dict, intent: dict, artifacts: dict, run_dir: str,
                    authoritative: bool = False) -> dict | None:
    raw_steps = candidate.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        return None
    actions: list[str] = []
    for item in raw_steps:
        if not isinstance(item, dict):
            return None
        action = str(item.get("action") or "")
        if action not in _ACTIONS or action in actions:
            return None
        actions.append(action)
    if len(actions) > app_config.MAX_PLAN_STEPS or not _valid_order(actions, artifacts):
        return None
    deliverables = set(intent.get("deliverables") or [])
    if not deliverables <= set(actions):
        return None

    keyword = str(intent.get("keyword") or "")
    if "search" in actions and not keyword:
        return None
    expected = _expected_paths(intent, artifacts, run_dir)
    limit = int(intent.get("limit") or 0)
    steps = []
    for index, (action, item) in enumerate(zip(actions, raw_steps), 1):
        if action == "search":
            args = dict(item.get("args") or {})
            planned_keyword = str(args.get("keyword") or "") if authoritative else ""
            planned_limit = int(args.get("limit") or 0) if authoritative else 0
            args = {
                "keyword": planned_keyword or keyword,
                "limit": planned_limit or limit,
            }
        elif action == "fetch":
            args = {"json_path": str(artifacts.get("search_json") or ""), "limit": limit}
        elif action == "report":
            args = {"json_path": str(artifacts.get("details_json") or ""), "title": keyword}
        else:
            planned = dict(item.get("args") or {})
            args = {
                "json_path": str(artifacts.get("search_json") or ""),
                "selection": str(planned.get("selection") or "") if authoritative
                else str(intent.get("selection") or ""),
                "target_dir": "",
                "confirmed": False,
            }
        source = {
            "search": "",
            "fetch": expected["search"],
            "report": expected["fetch"],
            "download": expected["search"],
        }[action]
        steps.append(
            {
                "idx": index,
                "step": action,
                "tool": _tool_for(action),
                "args": args,
                "status": "pending",
                "output_file": "",
                "expected": expected[action],
                "source": source,
            }
        )
    return {"steps": steps, "expected": expected, "actions": actions}


def _tool_for(action: str) -> str:
    from domains.github_finder import profile

    return profile.PLAN_ACTIONS[action]


def _call_plan_model(model, intent: dict, artifacts: dict, feedback: str, goal: str) -> dict | None:
    message = (
        (f"修改要求（优先于原目标）：{feedback}\n" if feedback else "")
        + f"用户目标：{goal}\n"
        + f"识别意图：{json.dumps(intent, ensure_ascii=False)}\n"
        + f"已有产物：search_json={artifacts.get('search_json') or '无'}；"
        + f"details_json={artifacts.get('details_json') or '无'}；"
        + f"report_md={artifacts.get('report_md') or '无'}"
    )
    try:
        answer = model.invoke(
            [
                SystemMessage(content=TrustedText(PLAN_SYSTEM_PROMPT)),
                HumanMessage(content=message),
            ]
        )
    except Exception:
        return None
    content = getattr(answer, "content", answer)
    if not isinstance(content, str):
        content = str(content)
    reasoning = getattr(answer, "additional_kwargs", {}).get("reasoning_content")
    content = normalize_reply(content, reasoning)
    return _extract_json(content)


def _instantiate(plan_key_name: str, intent: dict, artifacts: dict) -> list[dict]:
    from domains.github_finder import profile

    steps = []
    for index, template in enumerate(profile.PLAN_TEMPLATES[plan_key_name], 1):
        step = template["step"]
        if step == "search":
            args = {"keyword": intent.get("keyword", ""), "limit": int(intent.get("limit") or 0)}
        elif step == "fetch":
            args = {"json_path": artifacts.get("search_json", ""), "limit": int(intent.get("limit") or 0)}
        elif step == "report":
            args = {"json_path": artifacts.get("details_json", ""), "title": intent.get("keyword", "")}
        else:
            args = {
                "json_path": artifacts.get("search_json", ""),
                "selection": intent.get("selection", ""),
                "target_dir": "",
                "confirmed": False,
            }
        steps.append(
            {
                "idx": index,
                "step": step,
                "tool": template["tool"],
                "args": args,
                "status": "pending",
                "output_file": "",
            }
        )
    return steps


def _set_status(plan: list[dict], predicate, status: str) -> list[dict]:
    updated = []
    for step in plan:
        item = dict(step)
        if predicate(item):
            item["status"] = status
        updated.append(item)
    return updated


def _understood(intent: dict, actions: list[str]) -> str:
    if "report" in actions and "download" in actions:
        prefix = "生成报告并下载"
    elif "report" in actions:
        prefix = "生成报告"
    elif "download" in actions:
        prefix = "下载"
    else:
        prefix = "检索"
    text = f"{prefix}：{intent.get('keyword') or '未指定'}"
    limit = int(intent.get("limit") or 0)
    if limit > 0:
        text += f"（前 {limit} 个）"
    if "download" in actions and intent.get("selection"):
        text += f"；选择第 {intent['selection']} 个"
    return text


def _missing(actions: list[str]) -> list[str]:
    missing = []
    if "report" not in actions:
        missing.append("未识别到生成报告指令")
    if "download" not in actions:
        missing.append("未识别到下载指令")
    return missing


def _refresh_expected(normalized: dict, intent: dict, artifacts: dict, run_dir: str) -> dict:
    expected = _expected_paths(intent, artifacts, run_dir)
    for step in normalized["steps"]:
        step["expected"] = expected.get(step["step"], "")
        step["source"] = {
            "search": "",
            "fetch": expected["search"],
            "report": expected["fetch"],
            "download": expected["search"],
        }.get(step["step"], "")
    normalized["expected"] = expected
    return normalized


def _sync_intent(intent: dict, steps: list[dict]) -> dict:
    """修改计划后，用计划步骤的参数回写意图，保证提案展示与执行一致。"""
    updated = dict(intent)
    actions = [step["step"] for step in steps]
    for step in steps:
        args = step.get("args") or {}
        if step["step"] == "search":
            updated["keyword"] = str(args.get("keyword") or updated.get("keyword") or "")
            updated["limit"] = int(args.get("limit") or 0)
        elif step["step"] == "download" and args.get("selection"):
            updated["selection"] = str(args["selection"])
    deliverables = []
    if "search" in actions and "report" not in actions and "download" not in actions:
        deliverables.append("search")
    if "report" in actions:
        deliverables.append("report")
    if "download" in actions:
        deliverables.append("download")
    updated["deliverables"] = deliverables
    if "download" in actions:
        updated["type"] = "download"
    elif "report" in actions:
        updated["type"] = updated.get("type") if updated.get("type") in ("report", "research") else "report"
    else:
        updated["type"] = "basic"
    return updated


def _build_proposal(intent: dict, normalized: dict, run_dir: str) -> dict:
    actions = normalized["actions"]
    from domains.github_finder import profile

    labels = [profile.STEP_LABELS[action] for action in actions]
    return {
        "active": True,
        "understood": _understood(intent, actions),
        "actions": labels,
        "labels": actions,
        "missing": _missing(actions),
        "expected": [normalized["expected"][action] for action in actions],
        "intent": dict(intent),
        "run_dir": run_dir,
        "question": _PROPOSAL_QUESTION,
    }


def _apply_reuse(steps: list[dict], intent: dict, artifacts: dict, memory) -> list[dict]:
    candidates = memory.reuse_candidates({"intent": intent, "artifacts": artifacts})
    if not intent.get("reuse", True):
        return steps
    search = candidates.get("search_json")
    if search:
        for step in steps:
            if step["step"] == "search":
                step["status"] = "skipped"
            elif step["step"] == "fetch":
                step["args"]["json_path"] = search
    if candidates.get("report_md"):
        for step in steps:
            if step["step"] in ("fetch", "report"):
                step["status"] = "skipped"
    return steps


def build_plan_node(profile, memory, max_rework: int, max_search: int, max_plan: int, model=None):
    def plan_node(state, config: RunnableConfig):
        intent = dict(state.get("intent") or {})
        artifacts = dict(state.get("artifacts") or {})
        progress = dict(state.get("progress") or {})
        attempts = dict(state.get("attempts") or {})
        evaluation = dict(state.get("evaluation") or {})
        plan = [dict(step) for step in state.get("plan") or []]
        deliverables = list(intent.get("deliverables") or [])

        failed_checks = [item for item in evaluation.get("checks", []) if not item.get("ok")]
        if failed_checks and not progress.get("last_error") and not evaluation.get("passed"):
            if evaluation.get("reworkable") and progress.get("rework", 0) < max_rework and plan:
                targets = set()
                for item in failed_checks:
                    target = _CHECK_TO_STEP.get(item.get("name"))
                    if target is None and item.get("name") == "names_consistent":
                        target = "fetch" if any(s.get("step") == "fetch" for s in plan) else "download"
                    if target:
                        targets.add(target)
                reset = []
                for step in plan:
                    item = dict(step)
                    if item.get("step") in targets:
                        item["status"] = "pending"
                        item["output_file"] = ""
                        if item["step"] == "fetch":
                            item["args"] = {
                                **item.get("args", {}),
                                "json_path": artifacts.get("search_json", ""),
                            }
                        elif item["step"] == "report":
                            item["args"] = {
                                **item.get("args", {}),
                                "json_path": artifacts.get("details_json", ""),
                            }
                    reset.append(item)
                index = min([item["idx"] for item in reset if item.get("step") in targets] or [1])
                emit(config, "plan_built", intent=intent.get("type"), plan_key="rework",
                     steps=[_brief(item) for item in reset], skipped=[])
                return {
                    "plan": reset,
                    "progress": {**progress, "current_idx": index, "rework": progress.get("rework", 0) + 1,
                                 "awaiting_confirm": False},
                    "attempts": {**attempts, "rework": attempts.get("rework", 0) + 1},
                }

        if progress.get("last_error") == "EMPTY_RESULTS":
            if attempts.get("search", 0) < max_search and len(plan) < max_plan:
                index = len(plan) + 1
                keyword = str(intent.get("keyword") or "")
                retry_keyword = keyword.split()[0] if " " in keyword else keyword
                plan.append(
                    {
                        "idx": index,
                        "step": "search",
                        "tool": "search_projects",
                        "args": {"keyword": retry_keyword, "limit": int(intent.get("limit") or 0)},
                        "status": "pending",
                        "output_file": "",
                    }
                )
                emit(config, "plan_built", intent=intent.get("type"), plan_key="add_search",
                     steps=[_brief(item) for item in plan], skipped=[])
                return {
                    "plan": plan,
                    "progress": {**progress, "current_idx": index, "last_error": "",
                                 "awaiting_confirm": False},
                    "attempts": {**attempts, "search": attempts.get("search", 0) + 1},
                }
            exhausted = [
                {**item, "status": "skipped"} if item.get("status") in ("pending", "running") else item
                for item in plan
            ]
            emit(config, "plan_built", intent=intent.get("type"), plan_key="degraded",
                 steps=[_brief(item) for item in exhausted],
                 skipped=[item["idx"] for item in exhausted if item["status"] == "skipped"])
            return {
                "plan": exhausted,
                "progress": {
                    **progress,
                    "current_idx": len(exhausted) + 1,
                    "degraded": True,
                    "last_error": "",
                    "awaiting_confirm": False,
                },
            }

        revision = intent.get("decision") == "revise"
        feedback = last_human_text(state.get("messages")) if revision else ""
        normalized = None
        if model is not None:
            for _ in range(max(1, app_config.PLAN_MAX_ATTEMPTS)):
                candidate = _call_plan_model(model, intent, artifacts, feedback, state.get("goal") or "")
                if candidate:
                    normalized = _normalize_plan(
                        candidate, intent, artifacts, _run_dir(config), authoritative=revision
                    )
                if normalized:
                    break
        if normalized is None:
            fallback = _instance_templates(intent, artifacts, _run_dir(config))
            if fallback is None:
                emit(config, "plan_invalid", reason="no_valid_plan")
                return {
                    "plan": [],
                    "progress": {**progress, "clarify": "未能生成可执行计划，请补充要检索的对象与交付。",
                                 "awaiting_confirm": False},
                }
            emit(config, "plan_fallback", steps=[item["step"] for item in fallback["steps"]])
            normalized = fallback

        if revision:
            intent = _sync_intent(intent, normalized["steps"])
            normalized = _refresh_expected(normalized, intent, artifacts, _run_dir(config))
        steps = normalized["steps"]
        steps = _apply_reuse(steps, intent, artifacts, memory)
        current = next((item["idx"] for item in steps if item["status"] == "pending"), len(steps) + 1)
        proposal = _build_proposal(intent, normalized, _run_dir(config))
        proposal["reused"] = all(item["status"] == "skipped" for item in steps)
        emit(config, "plan_built", intent=intent.get("type"), plan_key=plan_key(deliverables),
             steps=[_brief(item) for item in steps], skipped=[item["idx"] for item in steps if item["status"] == "skipped"])
        emit(config, "proposal_built", understood=proposal["understood"], missing=proposal["missing"],
             actions=proposal["labels"])
        return {
            "intent": intent,
            "plan": steps,
            "artifacts": {**artifacts, "proposal": proposal, "pending_plan": steps},
            "progress": {**progress, "current_idx": current, "last_error": "",
                         "clarify": "", "awaiting_confirm": True},
        }

    return plan_node


def _instance_templates(intent: dict, artifacts: dict, run_dir: str) -> dict | None:
    deliverables = list(intent.get("deliverables") or [])
    if not deliverables:
        return None
    key = plan_key(deliverables)
    steps = _instantiate(key, intent, artifacts)
    expected = _expected_paths(intent, artifacts, run_dir)
    for step in steps:
        step["expected"] = expected.get(step["step"], "")
        step["source"] = {
            "search": "",
            "fetch": expected["search"],
            "report": expected["fetch"],
            "download": expected["search"],
        }.get(step["step"], "")
    return {"steps": steps, "expected": expected, "actions": [step["step"] for step in steps]}


def _brief(step: dict) -> dict:
    return {"idx": step.get("idx"), "step": step.get("step"), "tool": step.get("tool")}
