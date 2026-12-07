from __future__ import annotations

from typing import Literal, TypedDict

from langgraph.graph import MessagesState

IntentType = Literal["basic", "report", "research", "download", "unknown"]
Deliverable = Literal["search", "report", "download"]
StepStatus = Literal["pending", "running", "done", "failed", "skipped"]
IntentSource = Literal["model", "clarify"]
Decision = Literal["new", "confirm", "revise", "cancel"]

STATE_VERSION = 7


class Intent(TypedDict):
    type: IntentType
    keyword: str
    limit: int
    selection: str
    deliverables: list[Deliverable]
    source: IntentSource
    reuse: bool
    decision: Decision


class Step(TypedDict):
    idx: int
    step: str
    tool: str
    args: dict
    status: StepStatus
    output_file: str


class Progress(TypedDict):
    current_idx: int
    done: list[int]
    last_error: str
    rework: int
    degraded: bool
    clarify: str
    awaiting_confirm: bool


class Artifacts(TypedDict):
    search_json: str
    details_json: str
    analysis_path: str
    report_md: str
    downloads: list[str]
    failed: list[dict]
    last_facts: dict
    proposal: dict
    pending_plan: list[dict]


class Evaluation(TypedDict):
    passed: bool
    reworkable: bool
    checks: list[dict]
    rework: int
    degraded: bool


class Attempts(TypedDict):
    intent: int
    search: int
    rework: int
    tool_retry: int
    recovery: list[dict]


class TaskState(MessagesState):
    goal: str
    intent: Intent
    plan: list[Step]
    progress: Progress
    artifacts: Artifacts
    evaluation: Evaluation
    attempts: Attempts


DEFAULT_TASK_STATE = {
    "goal": "",
    "intent": {
        "type": "unknown",
        "keyword": "",
        "limit": 0,
        "selection": "",
        "deliverables": [],
        "source": "clarify",
        "reuse": True,
        "decision": "new",
    },
    "plan": [],
    "progress": {
        "current_idx": 0,
        "done": [],
        "last_error": "",
        "rework": 0,
        "degraded": False,
        "clarify": "",
        "awaiting_confirm": False,
    },
    "artifacts": {
        "search_json": "",
        "details_json": "",
        "analysis_path": "",
        "report_md": "",
        "downloads": [],
        "failed": [],
        "last_facts": {},
        "proposal": {},
        "pending_plan": [],
    },
    "evaluation": {
        "passed": False,
        "reworkable": False,
        "checks": [],
        "rework": 0,
        "degraded": False,
    },
    "attempts": {"intent": 0, "search": 0, "rework": 0, "tool_retry": 0, "recovery": []},
}


def initial_state(user_input: str) -> dict:
    """新一局的默认状态（消息由调用方加入）。"""
    state = {key: (value.copy() if isinstance(value, (dict, list)) else value) for key, value in DEFAULT_TASK_STATE.items()}
    state["goal"] = user_input
    return state
