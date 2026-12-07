"""检索访问层工具：search_projects / fetch_repo_details。

只做「取数」：不调用模型、不生成报告；页面正文只落 details 文件，facts 只带路径与计数。
"""

from __future__ import annotations

import json
import re

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

import config as app_config
from tools import contract, registry
from tools.access.search import search_github
from tools.access.reader import read_repositories


def _emit(result: dict) -> str:
    return contract.dumps(contract.compact(result, app_config.TOOL_RESULT_MAX_CHARS))


def _fail(tool: str, exc: BaseException) -> str:
    return contract.dumps(contract.fail_result(tool, exc))


def _run_dir(tool_config: RunnableConfig) -> str:
    return str(tool_config["configurable"]["run_dir"])


def _source(path: str) -> tuple[dict, list[dict]]:
    registry.check_path_allowed(path)
    return contract.read_search_source(path)


@tool
def search_projects(keyword: str, limit: int = 5, config: RunnableConfig = None) -> str:
    """按关键字在 GitHub 检索开源项目，按总 Stars 降序取前 limit 个。

    结果写入当次对话目录 temp/ 下的 JSON，返回值的 output_file 即该路径，
    可直接作为 fetch_repo_details 的 json_path。facts.repositories 只含名称、Stars、
    语言、简介与链接；不访问项目主页。
    """
    try:
        limit = app_config.SEARCH_DEFAULT_LIMIT if limit <= 0 else limit
        warnings = []
        if limit > app_config.SEARCH_MAX_LIMIT:
            limit = app_config.SEARCH_MAX_LIMIT
            warnings.append(
                contract.warning("LIMIT_CLAMPED", f"数量已截断到上限 {limit}", limit=limit)
            )
        registry.check_site_allowed("https://github.com/")
        results = search_github(keyword, limit)
        slug = re.sub(r"[^\w-]+", "_", keyword)[:50] or "search"
        path = f"{_run_dir(config)}/temp/{slug}.json"
        payload = {"keyword": keyword, "count": len(results), "repositories": results}
        from pathlib import Path

        Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        bulk = len(results) > app_config.BULK_VISIT_WARN_THRESHOLD
        if bulk:
            warnings.append(
                contract.warning(
                    "BULK_VISIT",
                    f"共 {len(results)} 个项目，逐个访问主页耗时较长且可能触发访问限制",
                    count=len(results),
                )
            )
        return _emit(
            contract.make_result(
                "search_projects",
                output_file=path,
                count=len(results),
                warnings=warnings,
                facts={
                    "keyword": keyword,
                    "count": len(results),
                    "bulk": bulk,
                    "repositories": [
                        {
                            "name": item.get("name", ""),
                            "stars": item.get("stars", 0),
                            "language": item.get("language", ""),
                            "description": item.get("description", "")[:120],
                            "url": item.get("url", ""),
                        }
                        for item in results
                    ],
                },
            )
        )
    except Exception as exc:
        return _fail("search_projects", exc)


@tool
def fetch_repo_details(json_path: str, limit: int = 0, config: RunnableConfig = None) -> str:
    """读取搜索结果 JSON，逐个访问项目主页，取得简介、语言、许可证与 README。

    json_path 取自 search_projects 的 output_file；limit=0 表示全部，>0 只取前 N 个。
    详情写入 temp/ 下的 JSON（页面正文只落文件）；facts 给出 details_path、项目名与失败项。
    本工具不调用模型，也不生成报告。
    """
    try:
        data, repos = _source(json_path)
        target = repos[:limit] if limit > 0 else repos
        details = read_repositories(target)

        projects = []
        failed = []
        for rank, (repo, detail) in enumerate(zip(target, details), 1):
            name = str(repo.get("name", ""))
            status = detail.get("fetch_status", "failed")
            if status != "ok":
                failed.append({"rank": rank, "name": name, "stage": "fetch"})
            projects.append(
                {
                    "rank": rank,
                    "name": name,
                    "url": repo.get("url", ""),
                    "stars": repo.get("stars", 0),
                    "description": repo.get("description", ""),
                    "language": repo.get("language") or (detail.get("languages") or ["未知"])[0],
                    "license": detail.get("license", ""),
                    "about": detail.get("about", ""),
                    "readme_excerpt": detail.get("readme_excerpt", ""),
                    "top_dirs": detail.get("tree", []),
                    "fetch_status": status,
                    "fetch_error": detail.get("fetch_error", ""),
                }
            )

        from pathlib import Path

        source = Path(json_path)
        out_path = Path(_run_dir(config)) / "temp" / f"{source.stem}-details.json"
        payload = {
            "keyword": data.get("keyword", ""),
            "count": len(projects),
            "source_file": str(source),
            "projects": projects,
        }
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        return _emit(
            contract.make_result(
                "fetch_repo_details",
                status="partial" if failed else "success",
                output_file=str(out_path),
                count=len(projects),
                facts={
                    "details_path": str(out_path),
                    "project_names": [item["name"] for item in projects if item["name"]],
                    "count": len(projects),
                    "fetched": len(projects) - len(failed),
                    "failed": failed,
                    "truncated": False,
                },
            )
        )
    except Exception as exc:
        return _fail("fetch_repo_details", exc)
