"""评价节点：六项机器断言；不调用模型，只读产物与 facts。"""

from __future__ import annotations

import json
from pathlib import Path

import config
from agent.nodes.base import emit
from agent.render import render_answer
from domains.github_finder import evaluators
from langchain_core.runnables import RunnableConfig

_REWORKABLE = {"report_exists", "dimensions_complete", "names_consistent", "plan_ready", "downloaded"}


def _read_json(path: str) -> dict:
    target = Path(path or "")
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _search_names(path: str) -> list[str]:
    data = _read_json(path)
    return [str(item.get("name", "")) for item in data.get("repositories", []) if item.get("name")]


def _analysis_map(path: str) -> dict[str, dict]:
    data = _read_json(path)
    return {
        str(item.get("name", "")): dict(item.get("analysis") or {})
        for item in data.get("projects", [])
        if item.get("name")
    }


def build_evaluate_node():
    max_rework = config.MAX_REWORK

    def evaluate_node(state, config: RunnableConfig):
        intent = state.get("intent") or {}
        artifacts = state.get("artifacts") or {}
        progress = state.get("progress") or {}
        evaluation = dict(state.get("evaluation") or {})
        deliverables = intent.get("deliverables") or []

        checks: list[dict] = []
        analysis = _analysis_map(artifacts.get("analysis_path", ""))
        analysis_names = list(analysis)
        search_names = _search_names(artifacts.get("search_json", ""))
        limit = int(intent.get("limit") or 0)
        if limit > 0:
            search_names = search_names[:limit]
        report_text = ""
        report_path = Path(str(artifacts.get("report_md") or ""))
        if report_path.is_file():
            report_text = report_path.read_text(encoding="utf-8")
        names = analysis_names or search_names

        if "report" in deliverables:
            checks.append(evaluators.check_report_exists(report_text, names))
            checks.append(evaluators.check_dimensions_complete(analysis))
        if deliverables:
            groups = [group for group in (search_names, analysis_names) if group]
            checks.append(evaluators.check_names_consistent(groups))
        if "download" in deliverables:
            facts = artifacts.get("last_facts") or {}
            if facts.get("requires_confirmation"):
                checks.append(evaluators.check_plan_ready(facts))
            elif facts.get("confirmed_by"):
                checks.append(evaluators.check_downloaded(facts))
            else:
                checks.append(evaluators.check_plan_ready(facts))

        failed_count = len(artifacts.get("failed") or [])
        not_found_count = sum(
            len(item.get("not_found") or []) for item in (artifacts.get("last_facts") or {}).get("dimensions_not_found") or []
        )
        preview = render_answer(state)
        checks.append(evaluators.check_failures_disclosed(preview, failed_count, not_found_count))
        checks.append(evaluators.check_answer_format(preview))

        passed = all(item["ok"] for item in checks)
        failed = [item["name"] for item in checks if not item["ok"]]
        reworkable = any(name in _REWORKABLE for name in failed) and progress.get("rework", 0) < max_rework
        evaluation.update(
            {
                "passed": passed,
                "reworkable": reworkable,
                "checks": checks,
                "rework": progress.get("rework", 0),
                "degraded": False,
            }
        )
        emit(config, "evaluation", passed=passed, checks=checks, rework=evaluation["rework"],
             degraded=False)
        return {"evaluation": evaluation}

    return evaluate_node
