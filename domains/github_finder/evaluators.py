"""评价断言：纯函数，只吃已读出的数据，不做文件 IO、不 import tools。

evaluate 节点负责读文件与注入 DIMENSIONS；这里保证每条断言可机器判定。
"""

from __future__ import annotations

import re

from domains.github_finder.profile import DIMENSIONS

_SECTIONS = ("结论", "结果", "产物路径", "失败与限制")


def check_report_exists(report_text: str, project_names: list[str]) -> dict:
    ok = bool(report_text.strip()) and (
        not project_names or any(name and name in report_text for name in project_names)
    )
    return {"name": "report_exists", "ok": ok, "detail": f"报告字符数={len(report_text)}"}


def check_dimensions_complete(analysis: dict[str, dict]) -> dict:
    missing: list[dict] = []
    not_found: list[dict] = []
    for name, fields in analysis.items():
        if not isinstance(fields, dict):
            missing.append({"name": name, "missing": list(DIMENSIONS)})
            continue
        absent = [key for key in DIMENSIONS if not str(fields.get(key, "")).strip()]
        if absent:
            missing.append({"name": name, "missing": absent})
        disclosed = [
            key for key in DIMENSIONS
            if str(fields.get(key, "")).strip() == "未在页面中找到"
        ]
        if disclosed:
            not_found.append({"name": name, "not_found": disclosed})
    return {
        "name": "dimensions_complete",
        "ok": not missing,
        "detail": f"缺项={len(missing)} 已披露={len(not_found)}",
        "missing": missing,
        "not_found": not_found,
    }


def check_names_consistent(groups: list[list[str]]) -> dict:
    present = [sorted(name for name in group if name) for group in groups if group]
    ok = bool(present) and all(group == present[0] for group in present)
    detail = " | ".join(str(len(group)) for group in present)
    return {"name": "names_consistent", "ok": ok, "detail": f"各组数量={detail}"}


def check_failures_disclosed(text: str, failed_count: int, not_found_count: int) -> dict:
    section = _section_text(text, "失败与限制")
    if failed_count or not_found_count:
        ok = any(
            word in section for word in ("失败", "未找到", "未在页面中找到", "部分")
        )
    else:
        ok = "无" in section
    return {
        "name": "failures_disclosed",
        "ok": ok,
        "detail": f"失败={failed_count} 未找到={not_found_count} 段落={section[:80]}",
    }


def check_answer_format(text: str) -> dict:
    positions = [text.find(section) for section in _SECTIONS]
    ordered = all(pos >= 0 for pos in positions) and positions == sorted(positions)
    prose = _prose(text)
    cjk = len(re.findall(r"[\u4e00-\u9fff]", prose))
    latin = len(re.findall(r"[A-Za-z]", prose))
    language = cjk >= 20 and cjk / max(cjk + latin, 1) >= 0.15
    return {
        "name": "answer_format",
        "ok": ordered and language,
        "detail": f"四段={ordered} 汉字={cjk}",
    }


def _prose(text: str) -> str:
    """语言判定只看正文：路径、URL 与文件名不算语言样本。"""
    cleaned = re.sub(r"[A-Za-z]:\\[^\s]+", " ", text or "")
    cleaned = re.sub(r"https?://\S+", " ", cleaned)
    return re.sub(r"[\w./-]+\.(?:json|md|txt|py)", " ", cleaned)


def check_plan_ready(facts: dict) -> dict:
    items = facts.get("items") or []
    ok = bool(items) and facts.get("requires_confirmation") is True and isinstance(
        facts.get("conflicts"), list
    )
    return {
        "name": "plan_ready",
        "ok": ok,
        "detail": f"计划项={len(items)} 需确认={facts.get('requires_confirmation')}",
    }


def check_downloaded(facts: dict) -> dict:
    """执行阶段的下载结果：至少克隆成功一项，或全部因已存在而跳过。"""
    cloned = list(facts.get("cloned") or [])
    failed = list(facts.get("failed") or [])
    already = bool(failed) and all(str(item.get("status")) == "skipped" for item in failed)
    return {
        "name": "downloaded",
        "ok": bool(cloned) or already,
        "detail": f"已克隆={len(cloned)} 失败={len(failed)}",
    }


def _section_text(text: str, title: str) -> str:
    pattern = re.compile(rf"【{re.escape(title)}】\s*(.*?)(?=\n【|\Z)", re.DOTALL)
    match = pattern.search(text or "")
    return match.group(1).strip() if match else ""
