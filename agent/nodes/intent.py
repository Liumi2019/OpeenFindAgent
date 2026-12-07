"""意图节点：模型结构化输出 → 代码校验 → 监督确认。

不做正则规则匹配；关键字由模型提取，代码只负责类型/范围/一致性校验与兜底。
有待确认计划时，模型额外判断 confirm / revise / cancel。
"""

from __future__ import annotations

import json
import re

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig

import config
from agent.model import normalize_reply
from agent.nodes.base import emit, last_human_text
from domains.github_finder.prompts import INTENT_SYSTEM_PROMPT
from tools.perception.trust import TrustedText

_ALLOWED = {"basic", "report", "research", "download", "unknown"}
_DELIVERABLES = {"search", "report", "download"}
_DECISIONS = {"new", "confirm", "revise", "cancel"}

CLARIFY_TEXT = (
    "请补充要检索的对象或要执行的动作，例如："
    "「查找播放器前 3 个的基本信息」「调研播放器前 2 个并生成报告」「下载第 1 个」。"
)


def _extract_json(content: str) -> dict | None:
    """从可能夹带思考文本的回复里取出第一个完整 JSON 对象。"""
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


def _pending_text(proposal: dict) -> str:
    steps = "、".join(str(item) for item in proposal.get("actions") or []) or "无"
    return (
        f"待确认计划：{proposal.get('understood') or ''}；"
        f"步骤：{steps}；关键字：{(proposal.get('intent') or {}).get('keyword') or '无'}"
    )


def classify_with_model(model, text: str, pending: dict | None = None) -> dict | None:
    """短提示 + JSON；解析失败或置信度不足返回 None。"""
    user_text = text
    if pending:
        user_text = f"{_pending_text(pending)}\n用户回复：{text}"
    try:
        answer = model.invoke(
            [
                SystemMessage(content=TrustedText(INTENT_SYSTEM_PROMPT)),
                HumanMessage(content=user_text),
            ]
        )
    except Exception:
        return None
    content = getattr(answer, "content", answer)
    if not isinstance(content, str):
        content = str(content)
    reasoning = getattr(answer, "additional_kwargs", {}).get("reasoning_content")
    content = normalize_reply(content, reasoning)
    parsed = _extract_json(content)
    if not isinstance(parsed, dict) or parsed.get("type") not in _ALLOWED:
        return None
    try:
        confidence = float(parsed.get("confidence", 1.0))
    except (TypeError, ValueError):
        confidence = 0.0
    if confidence < config.INTENT_MIN_CONFIDENCE:
        return None
    return parsed


def clean_keyword(value: str) -> str:
    """只做形态清理（引号/标点/空白），不维护指令词黑名单。"""
    text = str(value or "")
    text = re.sub(r"[\r\n\t]+", " ", text)
    text = re.sub(r"[「」『』“”‘’\"'`]+", " ", text)
    text = re.sub(r"^[\s,，。！？、；;：:]+|[\s,，。！？、；;：:]+$", "", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text[:60]


def _normalize(candidate: dict) -> dict:
    decision = str(candidate.get("decision") or "new")
    if decision not in _DECISIONS:
        decision = "new"
    intent_type = str(candidate.get("type") or "unknown")
    if intent_type not in _ALLOWED:
        intent_type = "unknown"
    try:
        limit = int(candidate.get("limit") or 0)
    except (TypeError, ValueError):
        limit = 0
    clamped = limit > config.SEARCH_MAX_LIMIT
    limit = max(0, min(limit, config.SEARCH_MAX_LIMIT))
    deliverables = [
        item for item in (candidate.get("deliverables") or []) if item in _DELIVERABLES
    ]
    if "report" in deliverables:
        # 报告链的 search 由计划模板自带，避免模型重复声明。
        deliverables = [item for item in deliverables if item != "search"]
    if not deliverables and intent_type != "unknown":
        deliverables = {
            "download": ["download"],
            "report": ["report"],
            "research": ["report"],
            "basic": ["search"],
        }.get(intent_type, ["search"])
    if intent_type == "unknown":
        deliverables = []
    return {
        "decision": decision,
        "type": intent_type,
        "keyword": clean_keyword(candidate.get("keyword", "")),
        "limit": limit,
        "limit_clamped": clamped,
        "selection": clean_keyword(candidate.get("selection", "")),
        "deliverables": deliverables,
        "reuse": bool(candidate.get("reuse", True)),
    }


def _overlay(parsed: dict, base: dict) -> dict:
    """修改计划时，以原提案为底，只覆盖用户新说的字段。

    交付类型改变才替换 deliverables；未提及的字段沿用提案，避免模型把
    「只要前 1 个」误读成新增下载。
    """
    base_type = str(base.get("type") or "unknown")
    changed_type = parsed["type"] != "unknown" and parsed["type"] != base_type
    deliverables = (
        parsed["deliverables"]
        if changed_type and parsed["deliverables"]
        else list(base.get("deliverables") or [])
    )
    return {
        "type": parsed["type"] if changed_type else base_type,
        "keyword": parsed["keyword"] or str(base.get("keyword") or ""),
        "limit": parsed["limit"] or int(base.get("limit") or 0),
        "limit_clamped": parsed["limit_clamped"],
        "selection": parsed["selection"] or str(base.get("selection") or ""),
        "deliverables": deliverables,
        "reuse": bool(base.get("reuse", True)),
    }


def _restore_plan(pending_plan: list) -> tuple[list[dict], int]:
    plan = []
    for step in pending_plan or []:
        item = dict(step)
        if item.get("status") == "running":
            item["status"] = "pending"
        plan.append(item)
    current = next(
        (item["idx"] for item in plan if item.get("status") == "pending"),
        len(plan) + 1,
    )
    return plan, current


def build_intent_node(model, profile, attempts: int = 2):
    def intent_node(state, config: RunnableConfig):
        text = last_human_text(state.get("messages"))
        artifacts = dict(state.get("artifacts") or {})
        proposal = dict(artifacts.get("proposal") or {})
        active = bool(proposal.get("active"))
        parsed = None
        used = 0
        for used in range(1, attempts + 1):
            candidate = classify_with_model(model, text, proposal if active else None)
            if candidate:
                parsed = _normalize(candidate)
                break
        if parsed is None:
            parsed = {
                "decision": "new",
                "type": "unknown",
                "keyword": "",
                "limit": 0,
                "limit_clamped": False,
                "selection": "",
                "deliverables": [],
                "reuse": True,
            }
        previous = state.get("intent") or {}
        proposal_intent = proposal.get("intent") or {}
        decision = parsed["decision"] if active else "new"
        if decision not in _DECISIONS:
            decision = "new"

        if decision == "confirm" and active and artifacts.get("pending_plan"):
            plan, current = _restore_plan(artifacts.get("pending_plan") or [])
            base = {**proposal_intent} if proposal_intent else {**previous}
            intent = {
                "type": base.get("type") or "unknown",
                "keyword": str(base.get("keyword") or ""),
                "limit": int(base.get("limit") or 0),
                "selection": str(base.get("selection") or ""),
                "deliverables": list(base.get("deliverables") or []),
                "source": "model",
                "reuse": bool(base.get("reuse", True)),
                "decision": "confirm",
            }
            update = {
                "goal": state.get("goal") or text,
                "intent": intent,
                "plan": plan,
                "progress": {
                    **state.get("progress", {}),
                    "current_idx": current,
                    "done": [],
                    "last_error": "",
                    "degraded": False,
                    "clarify": "",
                    "awaiting_confirm": False,
                },
                "artifacts": {**artifacts, "proposal": {}, "pending_plan": []},
                "attempts": {**state.get("attempts", {}), "intent": int(state.get("attempts", {}).get("intent") or 0) + max(used, 1)},
            }
            emit(
                config,
                "intent_result",
                intent_type=intent["type"],
                deliverables=intent["deliverables"],
                keyword=intent["keyword"],
                limit=intent["limit"],
                limit_clamped=False,
                selection=intent["selection"],
                source="model",
                decision="confirm",
                attempts=update["attempts"]["intent"],
            )
            emit(config, "confirm_result", decision="confirm", steps=[item.get("step") for item in plan])
            return update

        if decision == "cancel" and active:
            base = {**proposal_intent} if proposal_intent else {**previous}
            intent = {
                "type": base.get("type") or "unknown",
                "keyword": str(base.get("keyword") or ""),
                "limit": int(base.get("limit") or 0),
                "selection": str(base.get("selection") or ""),
                "deliverables": list(base.get("deliverables") or []),
                "source": "model",
                "reuse": bool(base.get("reuse", True)),
                "decision": "cancel",
            }
            update = {
                "goal": state.get("goal") or text,
                "intent": intent,
                "progress": {
                    **state.get("progress", {}),
                    "current_idx": 0,
                    "last_error": "",
                    "degraded": False,
                    "clarify": "已取消本次执行，未做任何操作。",
                    "awaiting_confirm": False,
                },
                "artifacts": {**artifacts, "proposal": {}, "pending_plan": []},
                "attempts": {**state.get("attempts", {}), "intent": int(state.get("attempts", {}).get("intent") or 0) + max(used, 1)},
            }
            emit(config, "confirm_result", decision="cancel", steps=[])
            return update

        clear_plan = False
        if decision == "revise" and active and proposal_intent:
            parsed = {**parsed, **_overlay(parsed, proposal_intent)}
            previous = proposal_intent
            artifacts = {**artifacts, "proposal": {}, "pending_plan": []}
            base_progress = state.get("progress", {})
            progress = {**base_progress, "current_idx": 0, "clarify": "", "awaiting_confirm": False}
            clear_plan = True
        else:
            decision = "new"
            base_progress = state.get("progress", {})
            progress = {**base_progress, "clarify": "", "awaiting_confirm": False}
            artifacts = {**artifacts, "proposal": {}, "pending_plan": []}

        intent_type = parsed["type"]
        keyword = parsed["keyword"]
        if not keyword and intent_type != "unknown" and previous.get("keyword"):
            keyword = str(previous["keyword"])
        if not parsed["limit"] and previous.get("limit") and intent_type == previous.get("type"):
            parsed["limit"] = previous["limit"]
        has_search_artifact = bool(artifacts.get("search_json"))
        if intent_type != "unknown" and not keyword and not parsed["selection"] and not has_search_artifact:
            intent_type = "unknown"
            parsed["deliverables"] = []
            parsed["keyword"] = ""
        if intent_type == "unknown":
            parsed["deliverables"] = []
            progress["clarify"] = CLARIFY_TEXT

        intent = {
            "type": intent_type,
            "keyword": keyword,
            "limit": int(parsed["limit"] or 0),
            "selection": parsed["selection"],
            "deliverables": list(parsed["deliverables"]),
            "source": "model" if intent_type != "unknown" else "clarify",
            "reuse": bool(parsed["reuse"]),
            "decision": decision,
        }
        attempts_used = int(state.get("attempts", {}).get("intent") or 0) + max(used, 1)
        goal = text if decision == "new" else (state.get("goal") or text)
        update = {
            "goal": goal,
            "intent": intent,
            "progress": progress,
            "artifacts": artifacts,
            "attempts": {**state.get("attempts", {}), "intent": attempts_used},
        }
        if clear_plan:
            update["plan"] = []
        emit(
            config,
            "intent_result",
            intent_type=intent_type,
            deliverables=intent["deliverables"],
            keyword=keyword,
            limit=intent["limit"],
            limit_clamped=parsed["limit_clamped"],
            selection=intent["selection"],
            source=intent["source"],
            decision=decision,
            attempts=attempts_used,
        )
        return update

    return intent_node
