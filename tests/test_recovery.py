from __future__ import annotations

from agent.nodes.recover import build_recover_node
from domains.github_finder import profile

RECOVER = build_recover_node(profile)


def _state(code, plan=None, attempts=None, evaluation=None, facts=None):
    return {
        "plan": plan or [{"idx": 1, "step": "search", "tool": "search_projects", "args": {}, "status": "running", "output_file": ""}],
        "progress": {"current_idx": 1, "done": [], "last_error": code, "rework": 0, "degraded": False, "clarify": ""},
        "attempts": attempts or {"intent": 1, "search": 0, "rework": 0, "tool_retry": 0, "recovery": []},
        "evaluation": evaluation or {"passed": True, "reworkable": False, "checks": [], "rework": 0, "degraded": False},
        "artifacts": {"search_json": "", "details_json": "", "analysis_path": "", "report_md": "", "downloads": [], "failed": [], "last_facts": facts or {}},
    }


def test_access_blocked_degrades():
    update = RECOVER(_state("ACCESS_BLOCKED"), {})
    assert update["progress"]["degraded"] is True
    assert update["attempts"]["recovery"][-1]["action"] == "degrade"


def test_timeout_retries_once():
    update = RECOVER(_state("TIMEOUT"), {})
    assert update["attempts"]["tool_retry"] == 1
    assert update["plan"][0]["status"] == "pending"


def test_retry_exhausted_degrades():
    attempts = {"intent": 1, "search": 0, "rework": 0, "tool_retry": 1, "recovery": [{"code": "TIMEOUT", "action": "retry_once", "step": "search", "attempt": 1}]}
    update = RECOVER(_state("TIMEOUT", attempts=attempts), {})
    assert update["attempts"]["recovery"][-1]["action"] == "degrade"


def test_empty_results_adds_search():
    state = _state("EMPTY_RESULTS")
    state["intent"] = {"keyword": "播放器 列出 内容"}
    update = RECOVER(state, {})
    assert update["progress"]["last_error"] == "EMPTY_RESULTS"
    assert update["attempts"]["recovery"][-1]["action"] == "add_search"
    # 加步额度用尽后必须降级，不能反复回到 plan
    exhausted = {"intent": 1, "search": 1, "rework": 0, "tool_retry": 0, "recovery": []}
    update = RECOVER(_state("EMPTY_RESULTS", attempts=exhausted), {})
    assert update["attempts"]["recovery"][-1]["action"] == "degrade"
    assert update["progress"]["degraded"] is True
    # 单关键词无法再收窄时直接降级，不做无效重试
    single = _state("EMPTY_RESULTS")
    single["intent"] = {"keyword": "播放器"}
    update = RECOVER(single, {})
    assert update["attempts"]["recovery"][-1]["action"] == "degrade"


def test_invalid_selection_clarifies():
    facts = {"valid_names": ["a/b"]}
    update = RECOVER(_state("INVALID_SELECTION", facts=facts), {})
    assert "可选项目" in update["progress"]["clarify"]


def test_path_error_aborts():
    update = RECOVER(_state("PATH_NOT_ALLOWED"), {})
    assert update["progress"]["degraded"] is True
    assert update["attempts"]["recovery"][-1]["action"] == "abort"


def test_recovery_record_shape():
    update = RECOVER(_state("UNKNOWN"), {})
    record = update["attempts"]["recovery"][-1]
    assert set(record) == {"code", "action", "step", "attempt"}


def test_evaluation_failure_degrades():
    evaluation = {"passed": False, "reworkable": False, "checks": [{"name": "report_exists", "ok": False}], "rework": 1, "degraded": False}
    update = RECOVER(_state("UNKNOWN", evaluation=evaluation), {})
    assert update["progress"]["degraded"] is True
    assert update["attempts"]["recovery"][-1]["action"] == "degrade"
