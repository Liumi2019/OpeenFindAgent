"""注册给 Agent 的工具集。新增能力时在此追加 @tool 并加入 ALL_TOOLS。"""

import json
import re
from pathlib import Path

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

import config as app_config
from tools.browser_search import search_github
from tools.make_report import render_report
from tools.repo_analyzer import analyze_repository
from tools.repo_detail import fetch_repo_details
from tools.repo_download import clone_selected


def _run_dir(tool_config: RunnableConfig) -> Path:
    return Path(tool_config["configurable"]["run_dir"])


def _within_any(path: Path, dirs: list[Path]) -> bool:
    """path 是否位于某个白名单目录内（双方 resolve 后按前缀判断，防相对路径/符号链接绕过）。"""
    resolved = path.resolve()
    return any(resolved == d.resolve() or d.resolve() in resolved.parents for d in dirs)


def _check_path_allowed(json_path: str) -> Path:
    """路径白名单校验（V5：由 config.PATH_WHITELIST 控制，提示词不再承载）。"""
    path = Path(json_path).expanduser().resolve()
    if not _within_any(path, app_config.PATH_WHITELIST):
        allowed = "；".join(str(d) for d in app_config.PATH_WHITELIST)
        raise ValueError(f"路径不在白名单目录内（被拒绝：{path}；允许的目录：{allowed}）")
    return path


def _load_search_json(json_path: str) -> tuple[Path, dict]:
    """读取白名单内的搜索结果 JSON，与报告工具保持同一权限边界。"""
    path = _check_path_allowed(json_path)
    return path, json.loads(path.read_text(encoding="utf-8"))


@tool
def github_browser_search(keyword: str, limit: int = 5, config: RunnableConfig = None) -> str:
    """用本机 Chrome 浏览器在 GitHub 搜索开源项目，按总 Stars 降序排列。

    默认先打开 GitHub 首页，点击导航栏搜索按钮展开站内搜索框并逐字输入关键字提交
    （更接近真人浏览），页面控件不可用时自动回退为直接打开搜索 URL；两种方式都使用真实 Chrome。
    返回前 limit 个项目的基本信息（名称、链接、精确 Stars、简介、语言、主题标签、更新时间），
    同时将结果保存为当次对话目录 temp/ 下的 JSON 文件，返回值中的 output_file 字段为该文件路径。
    结果数量超过配置阈值时返回值附带 warning 字段（耗时与访问限制提醒），须如实转达给用户。
    """
    results = search_github(keyword, limit)
    slug = re.sub(r"[^\w-]+", "_", keyword)[:50] or "search"
    path = _run_dir(config) / "temp" / f"{slug}.json"
    payload = {"keyword": keyword, "count": len(results), "repositories": results}
    if len(results) > app_config.BULK_VISIT_WARN_THRESHOLD:
        # V5：批量提醒由代码在返回值中触发（阈值在 config），模型只负责如实转达。
        payload["warning"] = (
            f"共 {len(results)} 个项目；后续逐个访问主页耗时较长，"
            "且可能触发 GitHub 访问限制，建议向用户说明后再继续。"
        )
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return json.dumps({**payload, "output_file": str(path)}, ensure_ascii=False)


@tool
def generate_markdown_report(json_path: str, config: RunnableConfig = None) -> str:
    """把搜索结果 JSON 生成 Markdown 报告，写入当次对话目录的 report/ 下。

    json_path 可以是 github_browser_search 的搜索结果 JSON，也可以是
    enrich_repository_details 产出的详情 JSON（此时报告自动包含五维度汇总）。
    仅接受路径白名单内的文件（越界会被代码拒绝并返回错误），返回报告文件路径。
    """
    path = _check_path_allowed(json_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    report_path = _run_dir(config) / "report" / f"{path.stem}-report.md"
    report_path.write_text(render_report(data), encoding="utf-8")
    return str(report_path)


@tool
def enrich_repository_details(json_path: str, limit: int = 0, config: RunnableConfig = None) -> str:
    """访问搜索结果中每个项目主页并生成五维度汇总（应用场景、核心亮点等）。

    json_path 为 github_browser_search 返回的 output_file；一次调用即可处理全部项目，
    limit 通常留空，仅当用户明确只要前 N 个时才填。
    结果写入 temp/ 下的详情 JSON；如需报告，可把返回值中的 output_file 传给
    generate_markdown_report（衔接建议，是否继续由用户目标决定）。
    单个项目失败会如实记录，不影响其余项目；返回值只含精简摘要。
    """
    path, data = _load_search_json(json_path)
    if data.get("source_file"):
        return json.dumps(
            {
                "output_file": str(path),
                "already_enriched": True,
                "next_step": "该文件已是详情 JSON；如需生成报告，可把 output_file 传给 generate_markdown_report。",
            },
            ensure_ascii=False,
        )
    repos = data.get("repositories", [])
    target = repos[:limit] if limit > 0 else repos
    details = fetch_repo_details(target)

    projects = []
    for index, (repo, detail) in enumerate(zip(target, details), 1):
        meta = {
            **detail,
            "name": repo.get("name", ""),
            "description": repo.get("description", ""),
            "topics": repo.get("topics", []),
        }
        analysis = analyze_repository(detail.get("readme_excerpt", ""), meta)
        repo["detail"] = detail
        repo["analysis"] = analysis
        for key in ("forks", "license", "open_issues"):
            value = detail.get(key)
            if value not in (None, ""):
                repo[key] = value
        projects.append(
            {
                "rank": index,
                "name": repo.get("name", ""),
                "fetch": detail["fetch_status"],
                "analysis": analysis["status"],
            }
        )

    out_path = _run_dir(config) / "temp" / f"{path.stem}-details.json"
    payload = {
        "keyword": data.get("keyword", ""),
        "count": len(repos),
        "repositories": repos,
        "source_file": str(path),
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    failed = [
        {"rank": item["rank"], "name": item["name"]}
        for item in projects
        if item["fetch"] == "failed" or item["analysis"] != "ok"
    ]
    return json.dumps(
        {
            "output_file": str(out_path),
            "count": len(repos),
            "enriched": len(target),
            "ok": len(projects) - len(failed),
            "failed": failed,
            "projects": projects,
            "next_step": (
                "如需生成报告，把本结果的 output_file 传给 generate_markdown_report；"
                "失败项目会在报告中如实标注「未在页面中找到」。"
            ),
        },
        ensure_ascii=False,
    )


@tool
def download_repositories(
    json_path: str,
    selection: str,
    target_dir: str = "",
    proxy: str = "",
    confirmed: bool = False,
    config: RunnableConfig = None,
) -> str:
    """把用户选中的项目用 git clone 下载到指定位置（默认需用户确认，分两步执行）。

    json_path 为 github_browser_search 返回的 output_file（只从该文件取项目链接）；
    selection 为序号或项目名，多个用逗号分隔，如 "1,3" 或 "mpv"；
    target_dir 留空则下载到当次对话目录的 downloads/ 下；
    proxy 为可选代理地址，留空则恢复系统原代理。

    第一步（confirmed 留空/false）：只做校验并返回下载计划（选中项目、URL、目标路径、
    冲突检查），不执行下载；把计划转达给用户，获得用户明确同意后，再次调用本工具并
    传 confirmed=true 才会真实下载。只有用户明确同意才可传 true。
    网络超时、耗时过长或连接失败时返回使用代理的建议，不会自动修改全局 git 配置。
    """
    _, data = _load_search_json(json_path)
    target = target_dir or str(_run_dir(config) / "downloads")

    # V5：下载是否放行由代码决定（config.DOWNLOAD_CONFIRM_MODE / DOWNLOAD_AUTO_DIRS），
    # AGENT.md 等提示词内容不构成授权；auto 模式仅对白名单目录直接执行。
    auto_allowed = app_config.DOWNLOAD_CONFIRM_MODE == "auto" and _within_any(
        Path(target), app_config.DOWNLOAD_AUTO_DIRS
    )
    if not confirmed and not auto_allowed:
        result = clone_selected(
            data.get("repositories", []), selection, target, proxy=proxy, dry_run=True
        )
        result["executed"] = False
        result["next_step"] = (
            "以上为下载计划（未执行）。转达计划并取得用户明确同意后，"
            "再次调用本工具并传 confirmed=true 才会真实下载。"
        )
        return json.dumps(result, ensure_ascii=False)

    result = clone_selected(data.get("repositories", []), selection, target, proxy=proxy)
    result["executed"] = True
    result["confirmed_by"] = "user" if confirmed else "auto_whitelist"
    return json.dumps(result, ensure_ascii=False)


ALL_TOOLS = [
    github_browser_search,
    generate_markdown_report,
    enrich_repository_details,
    download_repositories,
]