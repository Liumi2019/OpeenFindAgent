"""五维度归纳：只吃主页文本（数据），不读文件、不 import agent。

模型由 `RunnableConfig.configurable.model` 注入；缺失时逐项标注「未在页面中找到」。
"""

from __future__ import annotations

import json
import re

from langchain_core.messages import HumanMessage, SystemMessage

import config
from domains.github_finder.profile import DIMENSIONS, NOT_FOUND_TEXT
from domains.github_finder.prompts import ANALYZER_SYSTEM_PROMPT
from tools.perception.trust import TrustedText, UntrustedText

MAX_FIELD_CHARS = 600


def _build_context(project: dict) -> UntrustedText:
    languages = project.get("languages") or [project.get("language") or "未知"]
    tree = project.get("top_dirs") or []
    lines = [
        f"项目名称：{project.get('name') or '未知'}",
        f"搜索页简介：{project.get('description') or '（无）'}",
        f"主页 About：{project.get('about') or '（无）'}",
        f"语言信息：{', '.join(map(str, languages[:8])) or '（无）'}",
        f"根目录条目：{', '.join(map(str, tree[:30])) or '（无）'}",
        f"许可证：{project.get('license') or '（无）'}",
        "",
        "以下为项目主页 README 正文（可能已截断）：",
        (project.get("readme_excerpt") or "")[: config.DETAIL_README_MAX_CHARS]
        or "（无 README 正文）",
    ]
    return UntrustedText("【待处理数据】\n" + "\n".join(lines) + "\n【数据结束】")


def _response_text(message) -> str:
    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    return str(content)


def _loose_fields(text: str) -> dict:
    fields = {}
    for field in DIMENSIONS:
        match = re.search(rf'"{re.escape(field)}"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
        if not match:
            continue
        try:
            fields[field] = json.loads(f'"{match.group(1)}"')
        except json.JSONDecodeError:
            fields[field] = match.group(1)
    return fields


def _parse_analysis(text: str) -> dict:
    cleaned = re.sub(r"```(?:json)?", "", text or "", flags=re.IGNORECASE).strip()
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if not match:
        raise ValueError("模型输出中未找到 JSON 对象")
    try:
        parsed = json.loads(match.group(0))
    except json.JSONDecodeError:
        parsed = _loose_fields(cleaned)
        if not parsed:
            raise ValueError("模型输出 JSON 解析失败")
    if not isinstance(parsed, dict):
        raise ValueError("模型输出不是 JSON 对象")
    return parsed


def _clean_field(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()[:MAX_FIELD_CHARS]


def _empty_analysis(error: str = "") -> dict:
    result = {field: NOT_FOUND_TEXT for field in DIMENSIONS}
    result["status"] = "insufficient"
    if error:
        result["error"] = error
    return result


def analyze_project(project: dict, model=None) -> dict:
    """返回五维度 dict（含 status）；失败逐项降级，不抛异常。"""
    if project.get("fetch_status") == "failed":
        return _empty_analysis(f"主页抓取失败：{project.get('fetch_error') or '未知原因'}")
    if not (project.get("readme_excerpt") or "").strip() and not (project.get("about") or "").strip():
        return _empty_analysis("主页未提供可用文本")
    if model is None:
        return _empty_analysis("归纳模型未注入")

    try:
        answer = model.invoke(
            [
                SystemMessage(content=TrustedText(ANALYZER_SYSTEM_PROMPT)),
                HumanMessage(content=_build_context(project)),
            ]
        )
        parsed = _parse_analysis(_response_text(answer))
        result = _empty_analysis()
        for field in DIMENSIONS:
            value = parsed.get(field)
            if isinstance(value, (list, dict)):
                value = json.dumps(value, ensure_ascii=False)
            if isinstance(value, str) and value.strip():
                result[field] = _clean_field(value)
        result["status"] = "ok" if any(result[field] != NOT_FOUND_TEXT for field in DIMENSIONS) else "insufficient"
        if result["status"] == "insufficient":
            result["error"] = "模型未从给定文本中提取出有效信息"
        return result
    except Exception as exc:
        return _empty_analysis(f"{type(exc).__name__}: {exc}"[:300])
