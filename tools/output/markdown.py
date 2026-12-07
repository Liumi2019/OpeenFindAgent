"""Markdown 报告渲染：只做格式化，不补数据、不调用模型。"""

from __future__ import annotations

from datetime import datetime, timezone

from domains.github_finder.profile import DIMENSIONS, NOT_FOUND_TEXT

_SECTION_LABELS = (
    ("应用场景", "应用场景"),
    ("核心亮点", "核心亮点"),
    ("解决的难点", "解决的难点"),
    ("项目架构", "项目架构"),
    ("框架与技术", "使用的框架或技术"),
)


def _inline(value) -> str:
    return str(value or "").replace("|", "\\|").replace("\n", " ").strip()


def render_report(keyword: str, projects: list[dict]) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"# GitHub 开源项目调研报告：{keyword or '未命名'}",
        "",
        f"- 生成时间：{now}",
        f"- 收录项目数：{len(projects)}",
        "",
        "## 项目概览",
        "",
        "| 项目 | Stars | 语言 | 简介 |",
        "| --- | ---: | --- | --- |",
    ]
    for item in projects:
        lines.append(
            f"| [{item.get('name', '')}]({item.get('url', '')}) | {item.get('stars', 0)} "
            f"| {item.get('language') or '未知'} | {_inline(item.get('description'))} |"
        )

    lines += ["", "## 项目详情", ""]
    for index, item in enumerate(projects, 1):
        analysis = item.get("analysis") or {}
        lines += [
            f"### {index}. [{item.get('name', '')}]({item.get('url', '')})",
            "",
            _inline(item.get("description")) or "（暂无简介）",
            "",
            f"- Stars：{item.get('stars', 0)}",
            f"- 语言：{item.get('language') or '未知'}，许可证：{item.get('license') or '—'}",
        ]
        if item.get("about"):
            lines.append(f"- 项目主页介绍：{_inline(item['about'])}")
        if analysis.get("status") not in (None, "ok") and analysis.get("error"):
            lines += ["", f"> 说明：{_inline(analysis['error'])}"]
        lines += ["", "#### 汇总介绍", ""]
        for key, label in _SECTION_LABELS:
            lines.append(f"- **{label}**：{_inline(analysis.get(key) or NOT_FOUND_TEXT)}")
        lines.append("")
    return "\n".join(lines)


def analysis_map(analysis_payload: dict) -> dict[str, dict]:
    """把 analysis JSON 收敛为 {项目名: 五维度 dict}，供评价断言使用。"""
    result = {}
    for item in analysis_payload.get("projects", []):
        name = str(item.get("name", ""))
        if name:
            result[name] = dict(item.get("analysis") or {})
    return result


def dimension_stats(analysis_payload: dict) -> dict:
    missing = []
    not_found = []
    complete = 0
    for item in analysis_payload.get("projects", []):
        fields = item.get("analysis") or {}
        absent = [key for key in DIMENSIONS if not str(fields.get(key, "")).strip()]
        if absent:
            missing.append({"name": item.get("name", ""), "missing": absent})
        else:
            complete += 1
        disclosed = [key for key in DIMENSIONS if str(fields.get(key, "")).strip() == NOT_FOUND_TEXT]
        if disclosed:
            not_found.append({"name": item.get("name", ""), "not_found": disclosed})
    return {"missing": missing, "not_found": not_found, "complete": complete}
