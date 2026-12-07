"""四段式回答渲染（代码，非模型）：只读 facts/产物/评价，不补数据。"""

from __future__ import annotations

from pathlib import Path

from domains.github_finder.profile import NOT_FOUND_TEXT


def render_proposal(state: dict) -> str:
    """监督确认卡片：固定四段 + 确认问句，字段来自提案与计划步骤。"""
    intent = state.get("intent") or {}
    artifacts = state.get("artifacts") or {}
    plan = state.get("plan") or []
    proposal = artifacts.get("proposal") or {}

    lines = ["【识别结果】", f"- 识别到：{proposal.get('understood') or '未识别'}"]
    if intent.get("keyword"):
        lines.append(f"- 关键字：{intent['keyword']}")
    if int(intent.get("limit") or 0) > 0:
        lines.append(f"- 数量：前 {intent['limit']} 个")
    if intent.get("selection"):
        lines.append(f"- 选择：第 {intent['selection']} 个")

    lines += ["", "【执行计划】"]
    for step in plan:
        lines.append(f"{step.get('idx')}. {_describe_step(step)}")

    skipped = [step for step in plan if step.get("status") == "skipped"]
    if skipped:
        lines += ["", "【复用】"]
        lines.append(f"- 已复用 {len(skipped)} 个已有产物，对应步骤不再执行")

    lines += ["", "【未识别】"]
    missing = proposal.get("missing") or []
    lines += [f"- {item}" for item in missing] or ["- 无"]

    lines += ["", "【预计产物】"]
    expected = _unique(proposal.get("expected") or [])
    lines += [f"- {item}" for item in expected] or ["- 无"]

    lines += ["", str(proposal.get("question") or "请回复「确认」执行。")]
    return "\n".join(lines)


def _describe_step(step: dict) -> str:
    name = str(step.get("step"))
    args = step.get("args") or {}
    suffix = "（复用已有产物）" if step.get("status") == "skipped" else ""
    expected = step.get("expected") or ""
    source = step.get("source") or args.get("json_path") or "待生成"
    if name == "search":
        limit = int(args.get("limit") or 0)
        count = f"数量 {limit}" if limit > 0 else "数量 5（默认）"
        return f"浏览器检索：关键字「{args.get('keyword') or ''}」，{count}；生成结果 {expected}{suffix}"
    if name == "fetch":
        return f"读取项目主页：来源 {source}；生成结果 {expected}{suffix}"
    if name == "report":
        return f"生成报告：来源 {source}；生成结果 {expected}{suffix}"
    if name == "download":
        selection = args.get("selection") or "未指定"
        target = args.get("target_dir") or expected or "下载目录"
        return f"下载项目：选择「第 {selection} 个」，来源 {source}；目标 {target}{suffix}"
    return name


def _unique(items: list[str]) -> list[str]:
    result = []
    for item in items:
        if item and item not in result:
            result.append(item)
    return result


def render_answer(state: dict) -> str:
    intent = state.get("intent") or {}
    artifacts = state.get("artifacts") or {}
    facts = artifacts.get("last_facts") or {}
    evaluation = state.get("evaluation") or {}
    progress = state.get("progress") or {}

    conclusion = _conclusion(intent, facts, artifacts)
    results = _results(facts, artifacts)
    paths = _paths(artifacts)
    failures = _failures(artifacts, evaluation, progress)
    return "\n".join(
        [
            "【结论】",
            conclusion,
            "",
            "【结果】",
            results,
            "",
            "【产物路径】",
            paths,
            "",
            "【失败与限制】",
            failures,
        ]
    )


def _conclusion(intent: dict, facts: dict, artifacts: dict) -> str:
    count = int(facts.get("count") or 0) or len(_project_names(artifacts))
    if intent.get("type") == "unknown":
        return "未能识别任务类型，本次未执行检索。"
    if artifacts.get("report_md"):
        if facts.get("requires_confirmation"):
            return (
                f"已完成检索与调研，共处理 {count} 个项目并生成报告；"
                f"下载计划列出 {len(facts.get('items') or [])} 项，等待确认后执行。"
            )
        return f"已完成检索与调研，共处理 {count} 个项目并生成报告。"
    if facts.get("requires_confirmation"):
        return f"已生成下载计划，共 {len(facts.get('items') or [])} 个项目，等待确认后执行。"
    if facts.get("cloned"):
        return f"已下载 {len(facts.get('cloned') or [])} 个项目。"
    if count:
        return f"已检索到 {count} 个相关项目。"
    return "本次未取得可用结果。"


def _results(facts: dict, artifacts: dict) -> str:
    repos = facts.get("repositories") or []
    if repos:
        lines = []
        for item in repos:
            name = item.get("name") or ""
            stars = item.get("stars", 0)
            language = item.get("language") or "未知"
            lines.append(f"- {name}：Stars {stars}，语言 {language}")
        return "\n".join(lines)
    names = _project_names(artifacts)
    if names:
        return "\n".join(f"- {name}" for name in names)
    if artifacts.get("report_md"):
        return "- 报告已生成，明细见产物路径。"
    return "- 无"


def _paths(artifacts: dict) -> str:
    keys = (
        ("report_md", "报告"),
        ("analysis_path", "分析 JSON"),
        ("details_json", "详情 JSON"),
        ("search_json", "搜索结果"),
    )
    lines = []
    for key, label in keys:
        value = str(artifacts.get(key) or "")
        if value and Path(value).exists():
            lines.append(f"- {label}：{value}")
    for path in artifacts.get("downloads") or []:
        lines.append(f"- 下载：{path}")
    return "\n".join(lines) or "- 无"


def _failures(artifacts: dict, evaluation: dict, progress: dict) -> str:
    failed = artifacts.get("failed") or []
    not_found = sum(
        1 for item in (artifacts.get("last_facts") or {}).get("dimensions_not_found") or []
    )
    lines = []
    if failed:
        names = "、".join(str(item.get("name", "")) for item in failed[:5])
        lines.append(f"- 失败 {len(failed)} 项：{names}")
    if not_found:
        lines.append(f"- 有 {not_found} 个项目存在未在页面中找到的维度")
    if progress.get("degraded") or evaluation.get("degraded"):
        bad = [item.get("name") for item in evaluation.get("checks", []) if not item.get("ok")]
        if bad:
            lines.append(f"- 已降级交付；未通过检查：{'、'.join(str(name) for name in bad)}")
        else:
            lines.append("- 已降级交付；结果为空或所需能力不可用")
    if not lines:
        lines.append("- 无")
    return "\n".join(lines)


def _project_names(artifacts: dict) -> list[str]:
    """从已有产物读取项目名（不做补全）；用于结论计数与结果列表。"""
    import json

    for key, field in (("analysis_path", "projects"), ("details_json", "projects"), ("search_json", "repositories")):
        path = Path(str(artifacts.get(key) or ""))
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            continue
        names = [
            str(item.get("name", ""))
            for item in data.get(field, [])
            if isinstance(item, dict) and item.get("name")
        ]
        if names:
            return names
    return []
