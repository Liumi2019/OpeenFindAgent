from __future__ import annotations

import json
import re

from agent.memory import Memory
from agent.nodes.plan import build_plan_node, plan_key
from domains.github_finder import profile

PLAN = build_plan_node(profile, Memory(), max_rework=1, max_search=1, max_plan=5)


def _state(**overrides):
    base = {
        "intent": {"type": "report", "keyword": "播放器", "limit": 2, "selection": "", "deliverables": ["report"], "reuse": False},
        "plan": [],
        "progress": {"current_idx": 0, "done": [], "last_error": "", "rework": 0, "degraded": False, "clarify": ""},
        "artifacts": {"search_json": "", "details_json": "", "analysis_path": "", "report_md": "", "downloads": [], "failed": [], "last_facts": {}},
        "evaluation": {"passed": False, "reworkable": False, "checks": [], "rework": 0, "degraded": False},
        "attempts": {"intent": 1, "search": 0, "rework": 0, "tool_retry": 0, "recovery": []},
    }
    base.update(overrides)
    return base


def test_plan_key():
    assert plan_key(["report"]) == "report"
    assert plan_key(["download"]) == "download"
    assert plan_key(["report", "download"]) == "report+download"
    assert plan_key(["search"]) == "search"


def test_report_plan_has_three_steps():
    update = PLAN(_state(), {})
    assert [step["step"] for step in update["plan"]] == ["search", "fetch", "report"]
    assert update["progress"]["current_idx"] == 1


def test_composite_plan_has_four_steps():
    state = _state(intent={"type": "download", "keyword": "播放器", "limit": 2, "selection": "1", "deliverables": ["report", "download"], "reuse": False})
    update = PLAN(state, {})
    assert [step["step"] for step in update["plan"]] == ["search", "fetch", "report", "download"]


def test_reuse_skips_search(run_dir):
    search = run_dir / "temp" / "s.json"
    search.write_text(json.dumps({"keyword": "播放器", "repositories": [{"name": "a/b"}]}), encoding="utf-8")
    state = _state(intent={"type": "report", "keyword": "播放器", "limit": 0, "selection": "", "deliverables": ["report"], "reuse": True}, artifacts={"search_json": str(search), "details_json": "", "analysis_path": "", "report_md": "", "downloads": [], "failed": [], "last_facts": {}})
    update = PLAN(state, {})
    assert update["plan"][0]["status"] == "skipped"
    assert update["plan"][1]["args"]["json_path"] == str(search)


def test_reuse_all_skips_everything(run_dir):
    search = run_dir / "temp" / "s.json"
    details = run_dir / "temp" / "d.json"
    report = run_dir / "report" / "r.md"
    search.write_text(json.dumps({"keyword": "播放器", "repositories": [{"name": "a/b"}]}), encoding="utf-8")
    details.write_text(json.dumps({"projects": [{"name": "a/b"}]}), encoding="utf-8")
    report.write_text("# 报告", encoding="utf-8")
    state = _state(intent={"type": "report", "keyword": "播放器", "limit": 1, "selection": "", "deliverables": ["report"], "reuse": True}, artifacts={"search_json": str(search), "details_json": str(details), "analysis_path": "", "report_md": str(report), "downloads": [], "failed": [], "last_facts": {}})
    update = PLAN(state, {})
    assert all(step["status"] == "skipped" for step in update["plan"])
    assert update["artifacts"]["proposal"]["reused"] is True
    assert update["progress"]["awaiting_confirm"] is True


def test_reuse_requires_matching_keyword(run_dir):
    search = run_dir / "temp" / "s.json"
    search.write_text(json.dumps({"keyword": "别的词", "repositories": [{"name": "a/b"}]}), encoding="utf-8")
    state = _state(intent={"type": "report", "keyword": "播放器", "limit": 0, "selection": "", "deliverables": ["report"], "reuse": True}, artifacts={"search_json": str(search), "details_json": "", "analysis_path": "", "report_md": "", "downloads": [], "failed": [], "last_facts": {}})
    update = PLAN(state, {})
    assert update["plan"][0]["status"] == "pending"


def test_add_search_appends_once():
    plan = [{"idx": 1, "step": "search", "tool": "search_projects", "args": {}, "status": "done", "output_file": ""}]
    progress = {"current_idx": 2, "done": [1], "last_error": "EMPTY_RESULTS", "rework": 0, "degraded": False, "clarify": ""}
    state = _state(plan=plan, progress=progress, intent={"type": "report", "keyword": "播放器 列出 内容", "limit": 0, "selection": "", "deliverables": ["report"], "reuse": False})
    update = PLAN(state, {})
    assert len(update["plan"]) == 2
    assert update["plan"][-1]["step"] == "search"
    assert update["plan"][-1]["args"]["keyword"] == "播放器"
    assert update["attempts"]["search"] == 1


def test_rework_resets_report_step():
    plan = [
        {"idx": 1, "step": "search", "tool": "search_projects", "args": {}, "status": "done", "output_file": ""},
        {"idx": 2, "step": "fetch", "tool": "fetch_repo_details", "args": {}, "status": "done", "output_file": ""},
        {"idx": 3, "step": "report", "tool": "generate_report", "args": {}, "status": "done", "output_file": ""},
    ]
    evaluation = {"passed": False, "reworkable": True, "checks": [{"name": "report_exists", "ok": False}], "rework": 0, "degraded": False}
    update = PLAN(_state(plan=plan, evaluation=evaluation), {})
    assert update["plan"][2]["status"] == "pending"
    assert update["progress"]["current_idx"] == 3
    assert update["progress"]["rework"] == 1


def test_max_plan_steps_blocks_add_search():
    plan = [
        {"idx": i, "step": "search", "tool": "search_projects", "args": {}, "status": "done", "output_file": ""}
        for i in range(1, 6)
    ]
    progress = {"current_idx": 6, "done": [], "last_error": "EMPTY_RESULTS", "rework": 0, "degraded": False, "clarify": ""}
    update = PLAN(_state(plan=plan, progress=progress), {})
    assert update["progress"]["degraded"] is True
    assert update["progress"]["last_error"] == ""
    assert update["progress"]["current_idx"] == 6
    assert all(step["status"] in ("done", "skipped") for step in update["plan"])


class PlanStub:
    def __init__(self, payload):
        self.payload = payload

    def invoke(self, messages, *args, **kwargs):
        from langchain_core.messages import AIMessage

        if isinstance(self.payload, str):
            return AIMessage(content=self.payload)
        return AIMessage(content=json.dumps(self.payload, ensure_ascii=False))


def _model_plan(payload, intent=None):
    state = _state(intent=intent) if intent else _state()
    node = build_plan_node(profile, Memory(), max_rework=1, max_search=1, max_plan=5, model=PlanStub(payload))
    return node(state, {})


def test_model_plan_report_steps():
    payload = {
        "understood": "调研播放器前 2 个并生成报告",
        "steps": [
            {"action": "search", "args": {"keyword": "播放器", "limit": 2}},
            {"action": "fetch", "args": {}},
            {"action": "report", "args": {}},
        ],
        "missing": [],
    }
    update = _model_plan(payload)
    assert [step["step"] for step in update["plan"]] == ["search", "fetch", "report"]
    assert update["progress"]["awaiting_confirm"] is True
    assert update["artifacts"]["proposal"]["active"] is True


def test_model_plan_invalid_order_falls_back():
    payload = {"steps": [{"action": "report", "args": {}}, {"action": "search", "args": {}}]}
    update = _model_plan(payload)
    assert [step["step"] for step in update["plan"]] == ["search", "fetch", "report"]


def test_proposal_format_is_fixed():
    from agent.render import render_proposal

    payload = {
        "steps": [
            {"action": "search", "args": {"keyword": "播放器", "limit": 3}},
            {"action": "fetch", "args": {}},
            {"action": "report", "args": {}},
        ]
    }
    update = _model_plan(payload)
    text = render_proposal({"intent": update.get("intent") or _state()["intent"], **update})
    assert re.search(r"【识别结果】\n- 识别到：生成报告：播放器（前 2 个）", text)
    assert re.search(r"\n1\. 浏览器检索：关键字「播放器」，数量 2；生成结果 .+播放器\.json", text)
    assert re.search(r"\n2\. 读取项目主页：来源 .+播放器\.json；生成结果 .+播放器-details\.json", text)
    assert "【未识别】\n- 未识别到下载指令" in text
    assert "【预计产物】" in text
    assert "请回复「确认」执行" in text


def test_revision_applies_plan_limit_and_intent():
    intent = {"type": "report", "keyword": "播放器", "limit": 2, "selection": "",
              "deliverables": ["report"], "reuse": True, "decision": "revise"}
    payload = {
        "steps": [
            {"action": "search", "args": {"keyword": "播放器", "limit": 1}},
            {"action": "fetch", "args": {}},
            {"action": "report", "args": {}},
        ]
    }
    update = _model_plan(payload, intent=intent)
    assert update["intent"]["limit"] == 1
    assert "前 1 个" in update["artifacts"]["proposal"]["understood"]
    assert update["progress"]["awaiting_confirm"] is True


def test_revision_can_switch_to_download_only():
    intent = {"type": "download", "keyword": "播放器", "limit": 2, "selection": "1",
              "deliverables": ["download"], "reuse": True, "decision": "revise"}
    payload = {
        "steps": [
            {"action": "search", "args": {"keyword": "播放器", "limit": 2}},
            {"action": "download", "args": {"selection": "1"}},
        ]
    }
    update = _model_plan(payload, intent=intent)
    assert [step["step"] for step in update["plan"]] == ["search", "download"]
    assert update["intent"]["deliverables"] == ["download"]
    assert update["intent"]["selection"] == "1"
