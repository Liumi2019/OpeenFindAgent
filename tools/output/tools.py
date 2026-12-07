"""输出层工具：generate_report（五维度归纳 + Markdown 渲染）。

页面文本只作为数据入参；system 只用 TrustedText 的专用提示词。
"""

from __future__ import annotations

import json
from pathlib import Path

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

import config as app_config
from tools import contract, registry
from tools.output.analyzer import analyze_project
from tools.output.markdown import dimension_stats, render_report


def _emit(result: dict) -> str:
    return contract.dumps(contract.compact(result, app_config.TOOL_RESULT_MAX_CHARS))


def _fail(tool: str, exc: BaseException) -> str:
    return contract.dumps(contract.fail_result(tool, exc))


@tool
def generate_report(json_path: str, title: str = "", config: RunnableConfig = None) -> str:
    """读取详情 JSON，逐个归纳五维度（应用场景、核心亮点、解决的难点、项目架构、框架与技术），
    渲染 Markdown 报告。

    json_path 取自 fetch_repo_details 的 output_file；项目主页文本只从该文件读取。
    产出 report/<stem>-report.md 与 temp/<stem>-analysis.json，facts 给出两条路径、
    项目名、失败项与维度统计；部分项目失败时仍生成报告并标 partial。
    """
    try:
        registry.check_path_allowed(json_path)
        data = contract.read_json_source(json_path)
        projects = data.get("projects")
        if not isinstance(projects, list) or not projects:
            raise contract.ToolError(
                "SOURCE_NOT_SEARCH_JSON",
                "详情 JSON 缺少 projects",
                {"path": str(json_path), "expected_keys": ["projects"]},
            )

        model = None
        if config:
            model = (config.get("configurable") or {}).get("model")
        keyword = str(data.get("keyword") or title or "").strip() or "未命名"

        enriched = []
        failed = []
        for item in projects:
            analysis = analyze_project(item, model)
            enriched.append({**item, "analysis": analysis})
            if item.get("fetch_status") == "failed" or analysis.get("status") == "failed":
                failed.append(
                    {
                        "rank": item.get("rank", 0),
                        "name": item.get("name", ""),
                        "stage": "analyze" if item.get("fetch_status") != "failed" else "fetch",
                    }
                )

        analysis_payload = {
            "keyword": keyword,
            "count": len(enriched),
            "source_file": str(json_path),
            "projects": [
                {
                    "rank": item.get("rank", index),
                    "name": item.get("name", ""),
                    "url": item.get("url", ""),
                    "analysis": item.get("analysis", {}),
                }
                for index, item in enumerate(enriched, 1)
            ],
        }
        stats = dimension_stats(analysis_payload)
        ok_count = sum(1 for item in enriched if item.get("analysis", {}).get("status") == "ok")
        partial = bool(failed or stats["missing"] or stats["not_found"] or ok_count < len(enriched))

        source = Path(json_path)
        run_dir = Path(config["configurable"]["run_dir"]) if config else Path(".")
        analysis_path = run_dir / "temp" / f"{source.stem}-analysis.json"
        analysis_path.write_text(
            json.dumps(analysis_payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        report_path = run_dir / "report" / f"{source.stem}-report.md"
        report_path.write_text(render_report(keyword, enriched), encoding="utf-8")

        return _emit(
            contract.make_result(
                "generate_report",
                status="partial" if partial else "success",
                output_file=str(report_path),
                count=len(enriched),
                facts={
                    "report_path": str(report_path),
                    "analysis_path": str(analysis_path),
                    "project_names": [item.get("name", "") for item in enriched if item.get("name")],
                    "count": len(enriched),
                    "ok_count": ok_count,
                    "failed": failed,
                    "dimensions_missing": stats["missing"],
                    "dimensions_not_found": stats["not_found"],
                    "dimensions_complete": stats["complete"],
                    "has_analysis": True,
                },
            )
        )
    except Exception as exc:
        return _fail("generate_report", exc)
