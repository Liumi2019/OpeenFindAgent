"""离线评估替身：fixture 替代 Chrome 抓取、主页读取、归纳子模型与意图分类。"""

from __future__ import annotations

import copy
import json
import os
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "player.json"
FIELDS = ("应用场景", "核心亮点", "解决的难点", "项目架构", "框架与技术")

_STATE = {"timeout_used": False}


def _fixture() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def fault() -> str:
    return os.environ.get("AGENT_EVAL_FAULT", "").strip()


def fake_search(keyword, limit=5, *args, **kwargs) -> list[dict]:
    mode = fault()
    if mode == "ACCESS_BLOCKED":
        from tools.perception.web import GitHubAccessBlocked

        raise GitHubAccessBlocked("离线故障注入：限流", facts={"reason": "fixture"})
    if mode == "TIMEOUT" and not _STATE["timeout_used"]:
        _STATE["timeout_used"] = True
        from tools.perception.web import BrowserTimeout

        raise BrowserTimeout("离线故障注入：首次超时", facts={"stage": "fixture"})
    repos = copy.deepcopy(_fixture()["repositories"])[: max(limit, 0) or None]
    for index, repo in enumerate(repos, 1):
        repo["rank"] = index
    return repos


def fake_details(repos, *args, **kwargs) -> list[dict]:
    readmes = _fixture()["readmes"]
    details = []
    for repo in repos:
        name = str(repo.get("name", ""))
        details.append(
            {
                "fetch_status": "ok",
                "fetch_error": "",
                "readme_excerpt": readmes.get(name, ""),
                "about": repo.get("description", ""),
                "languages": [repo.get("language", "")],
                "tree": [],
                "license": repo.get("license", ""),
                "forks": 0,
                "open_issues": 0,
            }
        )
    return details


def fake_analysis(project=None, model=None) -> dict:
    project = project or {}
    name = project.get("name") or "项目"
    if fault() == "ANALYZER_FAILED":
        return {field: "未在页面中找到" for field in FIELDS} | {
            "status": "insufficient",
            "error": "离线故障注入：归纳失败",
        }
    return {field: f"{name}：离线 fixture 摘要" for field in FIELDS} | {"status": "ok"}


def fake_selection_error(*args, **kwargs) -> dict:
    return {
        "error": {
            "code": "INVALID_SELECTION",
            "message": "离线故障注入：选择无效",
            "facts": {"valid_range": [1, 3], "valid_names": ["mpv-player/mpv"]},
        },
        "items": [],
        "target_dir": "",
        "proxy": "",
        "selected": 0,
        "warnings": [],
    }


def fake_classify(model, text: str, pending: dict | None = None):
    """离线意图分类：覆盖 cases.json 的固定输入，避免依赖真实模型。"""
    mapping = {
        "在 GitHub 查找播放器相关的开源项目，给我排名前 3 个的基本信息": {
            "decision": "new", "type": "basic", "keyword": "播放器", "limit": 3,
            "deliverables": ["search"], "reuse": True, "confidence": 0.9,
        },
        "搜索 GitHub 上 播放器 相关开源项目，取前 3 个，并生成 Markdown 报告": {
            "decision": "new", "type": "report", "keyword": "播放器", "limit": 3,
            "deliverables": ["report"], "reuse": True, "confidence": 0.9,
        },
        "在 GitHub 查找播放器相关的开源项目，取前 2 个，逐个访问主页，汇总五个维度，生成详细报告": {
            "decision": "new", "type": "research", "keyword": "播放器", "limit": 2,
            "deliverables": ["report"], "reuse": True, "confidence": 0.9,
        },
        "查找播放器相关的开源项目，取前 2 个，把第 1 个项目下载到本地": {
            "decision": "new", "type": "download", "keyword": "播放器", "limit": 2, "selection": "1",
            "deliverables": ["download"], "reuse": True, "confidence": 0.9,
        },
        "调研播放器前 2 个并生成报告，然后把第 1 个下载到本地": {
            "decision": "new", "type": "download", "keyword": "播放器", "limit": 2, "selection": "1",
            "deliverables": ["report", "download"], "reuse": True, "confidence": 0.9,
        },
        "搜索播放器前 2 个并生成报告": {
            "type": "report", "keyword": "播放器", "limit": 2,
            "deliverables": ["report"], "reuse": True, "confidence": 0.9,
        },
        "把第 1 个下载到本地": {
            "decision": "new", "type": "download", "keyword": "", "limit": 0, "selection": "1",
            "deliverables": ["download"], "reuse": True, "confidence": 0.9,
        },
        "获取第一个项目的报告": {
            "decision": "new", "type": "report", "keyword": "", "limit": 1, "selection": "1",
            "deliverables": ["report"], "reuse": True, "confidence": 0.9,
        },
    }
    if (text or "").strip() == "确认":
        return {
            "decision": "confirm", "type": "unknown", "keyword": "", "limit": 0,
            "selection": "", "deliverables": [], "reuse": True, "confidence": 0.9,
        }
    if (text or "").strip() == "先不做了":
        return {
            "decision": "cancel", "type": "unknown", "keyword": "", "limit": 0,
            "selection": "", "deliverables": [], "reuse": True, "confidence": 0.9,
        }
    return mapping.get((text or "").strip())


def fake_clone(repos, selection, target_dir, *args, **kwargs):
    """离线克隆：只解析选择并返回成功项，不触碰 git。"""
    from tools.specialized.selection import SelectionError, parse_selection

    try:
        picked = parse_selection(selection, repos)
    except SelectionError as exc:
        return {
            "error": {"code": exc.code, "message": exc.message, "facts": exc.facts},
            "items": [], "target_dir": "", "proxy": "", "selected": 0, "warnings": [],
        }
    target = str(target_dir or "offline/downloads")
    items = [
        {
            "name": str(repo.get("name", "")),
            "url": str(repo.get("url", "")),
            "path": f"{target}/{str(repo.get('name', '')).split('/')[-1]}",
            "status": "ok",
            "detail": "",
        }
        for repo in picked
    ]
    return {
        "target_dir": target, "proxy": "", "selected": len(items),
        "items": items, "warnings": [], "error": None,
    }


def fake_plan(model, intent: dict, artifacts: dict, feedback: str, goal: str):
    """离线计划：按意图交付物给出固定步骤，仅用于评测。"""
    deliverables = list(intent.get("deliverables") or [])
    actions = [] if artifacts.get("search_json") else ["search"]
    if "report" in deliverables:
        actions += ["fetch", "report"]
    if "download" in deliverables:
        actions.append("download")
    return {
        "understood": goal,
        "steps": [{"action": action, "args": {}} for action in actions],
        "missing": [],
    }


def enabled() -> bool:
    return bool(os.environ.get("AGENT_EVAL_OFFLINE", "").strip())


@contextmanager
def offline():
    _STATE["timeout_used"] = False
    patches = [
        patch("tools.access.tools.search_github", fake_search),
        patch("tools.access.tools.read_repositories", fake_details),
        patch("tools.output.tools.analyze_project", fake_analysis),
        patch("agent.nodes.intent.classify_with_model", fake_classify),
        patch("agent.nodes.plan._call_plan_model", fake_plan),
        patch("tools.specialized.tools.clone_selected", fake_clone),
    ]
    for item in patches:
        item.start()
    try:
        yield
    finally:
        for item in reversed(patches):
            item.stop()
