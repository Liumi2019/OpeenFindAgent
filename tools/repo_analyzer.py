"""用本地 ollama 把项目主页文本归纳为五维度结构化汇总。

能力实现层：仅惰性依赖 agent.model.get_model()，避免工具启动阶段加载模型；
输出严格 JSON 落盘，任何异常都逐字段降级而非中断整批任务。

独立 CLI（需从项目根执行）：
    python -m tools.repo_analyzer <含 detail 的搜索结果.json> -o enriched.json
"""

import argparse
import json
import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import config  # noqa: E402  须早于第三方库：config 导入时完成代理环境初始化

from langchain_core.messages import HumanMessage, SystemMessage  # noqa: E402

FIELDS = ("应用场景", "核心亮点", "解决的难点", "项目架构", "框架与技术")
NOT_FOUND = "未在页面中找到"
MAX_FIELD_CHARS = 600

SYSTEM_PROMPT = (
    "你是开源项目技术调研助手。只能依据用户提供的项目主页文本作答，严禁凭记忆或推测补充任何信息。\n"
    "请用简体中文输出一个严格的 JSON 对象，包含且仅包含以下 5 个键：\n"
    "应用场景、核心亮点、解决的难点、项目架构、框架与技术。\n"
    "每个键的值为一段简短中文文字（不超过 200 字）。\n"
    "若某项在给定文本中没有明确依据，该键的值必须写「未在页面中找到」，不得编造。\n"
    "不要输出 JSON 之外的任何文字，不要使用 Markdown 代码围栏。"
)


def _build_context(readme_excerpt: str, meta: dict) -> str:
    languages = meta.get("languages") or []
    tree = meta.get("tree") or []
    topics = meta.get("topics") or []
    return "\n".join(
        [
            f"项目名称：{meta.get('name') or '未知'}",
            f"搜索页简介：{meta.get('description') or '（无）'}",
            f"主页 About：{meta.get('about') or '（无）'}",
            f"主题标签：{', '.join(map(str, topics)) or '（无）'}",
            f"语言信息：{', '.join(map(str, languages[:8])) or '（无）'}",
            f"根目录条目：{', '.join(map(str, tree[:30])) or '（无）'}",
            f"许可证：{meta.get('license') or '（无）'}",
            "",
            "以下为项目主页 README 正文（可能已截断）：",
            (readme_excerpt or "")[: config.DETAIL_MAX_CHARS] or "（无 README 正文）",
        ]
    )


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
    """模型 JSON 略有瑕疵时，逐字段提取可用内容，避免整批归纳失败。"""
    fields = {}
    for field in FIELDS:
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


def analyze_repository(readme_excerpt: str, meta: dict | None = None) -> dict:
    """返回五维度汇总 dict（含 status）；信息不足或模型异常时全部字段标注未找到。"""
    meta = meta or {}
    result = {field: NOT_FOUND for field in FIELDS}
    result["status"] = "insufficient"

    if meta.get("fetch_status") == "failed":
        result["error"] = f"主页抓取失败：{meta.get('fetch_error') or '未知原因'}"
        return result
    if not (readme_excerpt or "").strip() and not (meta.get("about") or "").strip():
        result["error"] = "主页未提供可用文本"
        return result

    try:
        from agent.model import get_model  # 惰性导入：仅在需要归纳时加载模型

        model = get_model()
        answer = model.invoke(
            [
                SystemMessage(content=SYSTEM_PROMPT),
                HumanMessage(content=_build_context(readme_excerpt, meta)),
            ]
        )
        parsed = _parse_analysis(_response_text(answer))
        for field in FIELDS:
            value = parsed.get(field)
            if isinstance(value, (list, dict)):
                value = json.dumps(value, ensure_ascii=False)
            if isinstance(value, str) and value.strip():
                result[field] = _clean_field(value)
        result["status"] = "ok" if any(result[field] != NOT_FOUND for field in FIELDS) else "insufficient"
        if result["status"] == "insufficient":
            result["error"] = "模型未从给定文本中提取出有效信息"
    except Exception as exc:
        result["status"] = "failed"
        result["error"] = f"{type(exc).__name__}: {exc}"[:300]
    return result


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="把项目主页详情归纳为五维度汇总（需本地 ollama）")
    parser.add_argument("input", help="含 repositories[].detail 的搜索结果 JSON")
    parser.add_argument("-o", "--output", help="写回带 analysis 的合并 JSON")
    args = parser.parse_args()

    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    for repo in data.get("repositories", []):
        detail = dict(repo.get("detail") or {})
        detail.update({key: repo.get(key) for key in ("name", "description", "topics")})
        analysis = analyze_repository(detail.get("readme_excerpt", ""), detail)
        repo["analysis"] = analysis
        print(f"{repo.get('name', '?')}: {analysis['status']}")
        for field in FIELDS:
            print(f"  {field}：{analysis[field]}")
    if args.output:
        Path(args.output).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写入 {args.output}")


if __name__ == "__main__":
    main()
