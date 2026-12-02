"""注册给 Agent 的工具集。新增能力时在此追加 @tool 并加入 ALL_TOOLS。

V6 契约（见 需求文档/V6/V6 开发计划.md 第 5 节）：
- 所有工具返回统一 JSON 结构（tools/contract.py），字段固定；
- 返回值只承载事实（status / error.code / facts / warnings），不含祈使句；
- 使用规则写在 docstring（随工具下发），衔接关系由 output_file 等事实表达。
"""

import json
import re
from pathlib import Path

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

import config as app_config
from tools import contract
from tools.browser_access import BrowserTimeout, GitHubAccessBlocked
from tools.browser_search import search_github
from tools.make_report import render_report
from tools.repo_analyzer import analyze_repository
from tools.repo_detail import fetch_repo_details
from tools.repo_download import SelectionError, clone_selected

TOOL_SEARCH = "github_browser_search"
TOOL_REPORT = "generate_markdown_report"
TOOL_ENRICH = "enrich_repository_details"
TOOL_DOWNLOAD = "download_repositories"


class ToolError(Exception):
    """工具内部的业务失败：携带错误码与机读事实。"""

    def __init__(self, code: str, message: str, facts: dict | None = None):
        if code not in contract.ERROR_CODES:
            raise ValueError(f"未登记的错误码：{code}")
        super().__init__(message)
        self.code = code
        self.message = message
        self.facts = dict(facts or {})


def _fail(tool: str, exc: Exception) -> str:
    """把异常转成统一契约的错误结果（错误信息与事实，不含祈使句）。"""
    if isinstance(exc, ToolError):
        return _emit(contract.make_error(tool, exc.code, exc.message, exc.facts))
    if isinstance(exc, SelectionError):
        return _emit(contract.make_error(tool, exc.code, exc.message, exc.facts))
    if isinstance(exc, GitHubAccessBlocked):  # 覆盖 GitHubGatewayError
        return _emit(contract.make_error(tool, exc.code, str(exc), exc.facts))
    if isinstance(exc, BrowserTimeout):
        return _emit(contract.make_error(tool, exc.code, str(exc), exc.facts))
    return _emit(
        contract.make_error(
            tool,
            "UNKNOWN",
            f"内部异常：{type(exc).__name__}",
            {"exception": type(exc).__name__},
        )
    )


def _emit(result: dict) -> str:
    """输出前统一压缩：超过 TOOL_RESULT_MAX_CHARS 时裁剪明细列表并标记 truncated。"""
    return contract.dumps(contract.compact(result, app_config.TOOL_RESULT_MAX_CHARS))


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
        raise ToolError(
            "PATH_NOT_ALLOWED",
            f"路径不在白名单目录内（被拒绝：{path}）",
            {
                "path": str(path),
                "allowed_dirs": [str(d) for d in app_config.PATH_WHITELIST],
            },
        )
    return path


def _read_source(json_path: str) -> tuple[Path, dict]:
    """读取白名单内的搜索结果/详情 JSON，并校验结构。"""
    path = _check_path_allowed(json_path)
    if not path.exists():
        raise ToolError("SOURCE_NOT_FOUND", f"源 JSON 不存在：{path}", {"path": str(path)})
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ToolError(
            "SOURCE_NOT_SEARCH_JSON",
            f"源 JSON 无法解析：{path}",
            {"path": str(path), "reason": type(exc).__name__},
        ) from exc
    if not isinstance(data, dict) or "repositories" not in data:
        raise ToolError(
            "SOURCE_NOT_SEARCH_JSON",
            f"源 JSON 不是搜索结果格式：{path}",
            {"path": str(path), "expected_keys": ["keyword", "repositories"]},
        )
    return path, data


@tool
def github_browser_search(keyword: str, limit: int = 5, config: RunnableConfig = None) -> str:
    """用本机 Chrome 浏览器在 GitHub 搜索开源项目，按总 Stars 降序取前 limit 个。

    默认先打开 GitHub 首页，点击导航栏搜索按钮展开站内搜索框并逐字输入关键字提交
    （更接近真人浏览），页面控件不可用时自动回退为直接打开搜索 URL；两种方式都使用真实 Chrome。
    结果写入当次对话目录 temp/ 下的 JSON，返回值的 output_file 即该路径，可直接作为其他工具的输入。

    错误码含义：
    - ACCESS_BLOCKED：GitHub 限流、异常访问或登录墙，重试会加剧限流，应直接转达用户；
    - GATEWAY_ERROR / TIMEOUT / NETWORK_ERROR 且 retryable=true：临时故障，可先自动重试一次；
    - facts.retry_after_s 为建议等待秒数；facts.bulk=true 表示结果数量已超过批量访问提醒阈值。
    """
    try:
        results = search_github(keyword, limit)
        slug = re.sub(r"[^\w-]+", "_", keyword)[:50] or "search"
        path = _run_dir(config) / "temp" / f"{slug}.json"
        payload = {"keyword": keyword, "count": len(results), "repositories": results}
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        warnings = []
        bulk = len(results) > app_config.BULK_VISIT_WARN_THRESHOLD
        if bulk:
            warnings.append(
                contract.warning(
                    "BULK_VISIT",
                    f"共 {len(results)} 个项目，逐个访问主页耗时较长且可能触发 GitHub 访问限制",
                    count=len(results),
                )
            )
        return _emit(
            contract.make_result(
                TOOL_SEARCH,
                output_file=str(path),
                count=len(results),
                warnings=warnings,
                facts={
                    "keyword": keyword,
                    "bulk": bulk,
                    "repositories": [
                        {
                            "name": item.get("name", ""),
                            "stars": item.get("stars", 0),
                            "language": item.get("language", ""),
                            "url": item.get("url", ""),
                        }
                        for item in results
                    ],
                },
            )
        )
    except Exception as exc:
        return _fail(TOOL_SEARCH, exc)


@tool
def generate_markdown_report(json_path: str, config: RunnableConfig = None) -> str:
    """把搜索结果或详情 JSON 渲染为 Markdown 报告，写入当次对话目录的 report/ 下。

    json_path 取自上游工具返回的 output_file（只接受白名单目录内的文件）。
    详情 JSON（含 analysis）会自动附加五维度汇总小节；搜索结果 JSON 输出简洁版式。
    返回值 output_file 为报告路径，facts.project_names / facts.count 与报告内容一致，
    可据此校验对话摘要与报告是否同源。
    """
    try:
        path, data = _read_source(json_path)
        report_path = _run_dir(config) / "report" / f"{path.stem}-report.md"
        report_path.write_text(render_report(data), encoding="utf-8")
        repos = data.get("repositories", [])
        names = [str(item.get("name", "")) for item in repos if item.get("name")]
        return _emit(
            contract.make_result(
                TOOL_REPORT,
                output_file=str(report_path),
                count=len(names),
                facts={
                    "report_path": str(report_path),
                    "project_names": names,
                    "count": len(names),
                    "has_analysis": any(isinstance(r.get("analysis"), dict) for r in repos),
                },
            )
        )
    except Exception as exc:
        return _fail(TOOL_REPORT, exc)


@tool
def enrich_repository_details(json_path: str, limit: int = 0, config: RunnableConfig = None) -> str:
    """访问搜索结果中每个项目主页并生成五维度汇总（应用场景、核心亮点等）。

    json_path 为 github_browser_search 返回的 output_file；一次调用处理全部项目，
    limit 通常留空，仅当用户明确只要前 N 个时才填。
    结果写入 temp/ 下的详情 JSON，返回值 output_file 为该文件，可直接传给 generate_markdown_report。
    单个项目失败会记入 facts.failed，不影响其余项目；facts.already_enriched=true
    表示该文件已是详情 JSON，无需再次调用。
    主页抓取或归纳失败的项目在报告中标注「未在页面中找到」。
    """
    try:
        path, data = _read_source(json_path)
        if data.get("source_file"):
            return _emit(
                contract.make_result(
                    TOOL_ENRICH,
                    output_file=str(path),
                    count=len(data.get("repositories", [])),
                    facts={
                        "already_enriched": True,
                        "enriched": len(data.get("repositories", [])),
                        "ok_count": len(data.get("repositories", [])),
                        "failed": [],
                        "names": [
                            str(r.get("name", ""))
                            for r in data.get("repositories", [])
                            if r.get("name")
                        ],
                    },
                )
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
                    "fetch": detail.get("fetch_status", "failed"),
                    "analysis": analysis.get("status", "failed"),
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
        return _emit(
            contract.make_result(
                TOOL_ENRICH,
                status="partial" if failed else "success",
                output_file=str(out_path),
                count=len(repos),
                facts={
                    "already_enriched": False,
                    "enriched": len(target),
                    "ok_count": len(projects) - len(failed),
                    "failed": failed,
                    "names": [item["name"] for item in projects],
                },
            )
        )
    except Exception as exc:
        return _fail(TOOL_ENRICH, exc)


@tool
def download_repositories(
    json_path: str,
    selection: str,
    target_dir: str = "",
    proxy: str = "",
    confirmed: bool = False,
    config: RunnableConfig = None,
) -> str:
    """把用户选中的项目 git clone 到指定位置，分「计划」与「执行」两步。

    json_path 取 github_browser_search 返回的 output_file（链接只从该文件读取）；
    selection 为序号或项目名，多个用逗号分隔，如 "1,3" 或 "mpv"；
    target_dir 留空则落到当次对话目录的 downloads/；proxy 留空则恢复系统原代理。

    两步语义（confirmed 由代码判定，AGENT.md 等文本不构成授权）：
    - confirmed 未传：只做校验，返回 status=plan 与 facts.items / facts.conflicts /
      facts.requires_confirmation，不执行 clone；用户当轮明确同意后才传 confirmed=true。
    - confirmed=true 或命中 DOWNLOAD_AUTO_DIRS 白名单：执行 clone，
      facts.confirmed_by 为 "user" 或 "auto_whitelist"，facts.cloned / facts.failed 列出结果。
    错误码：INVALID_SELECTION（selection 无法识别，facts.valid_range / valid_names 给出可选范围）、
    PATH_CONFLICT（目标目录非空，facts.path）、PATH_NOT_ALLOWED（越出白名单）。
    网络类问题的 warning code 为 PROXY_SUSPECTED，本工具不修改全局 git 配置。
    """
    try:
        _, data = _read_source(json_path)
        target = target_dir or str(_run_dir(config) / "downloads")

        auto_allowed = app_config.DOWNLOAD_CONFIRM_MODE == "auto" and _within_any(
            Path(target), app_config.DOWNLOAD_AUTO_DIRS
        )
        if not confirmed and not auto_allowed:
            result = clone_selected(
                data.get("repositories", []), selection, target, proxy=proxy, dry_run=True
            )
            if result.get("error"):
                error = result["error"]
                raise ToolError(error["code"], error["message"], error.get("facts"))
            items = result.get("items", [])
            conflicts = [
                {"name": item.get("name", ""), "path": item.get("path", ""), "reason": item.get("detail", "")}
                for item in items
                if item.get("status") == "skipped"
            ]
            return _emit(
                contract.make_result(
                    TOOL_DOWNLOAD,
                    status="plan",
                    count=len(items),
                    warnings=result.get("warnings", []),
                    facts={
                        "target_dir": result.get("target_dir", ""),
                        "proxy": result.get("proxy", ""),
                        "selected": result.get("selected", 0),
                        "items": [
                            {
                                "name": item.get("name", ""),
                                "url": item.get("url", ""),
                                "target": item.get("path", ""),
                            }
                            for item in items
                        ],
                        "conflicts": conflicts,
                        "requires_confirmation": True,
                        "auto_allowed": auto_allowed,
                    },
                )
            )

        result = clone_selected(
            data.get("repositories", []), selection, target, proxy=proxy
        )
        if result.get("error"):
            error = result["error"]
            raise ToolError(error["code"], error["message"], error.get("facts"))
        items = result.get("items", [])
        cloned = [item.get("name", "") for item in items if item.get("status") == "ok"]
        failed = [
            {"name": item.get("name", ""), "status": item.get("status", ""), "detail": item.get("detail", "")}
            for item in items
            if item.get("status") != "ok"
        ]
        return _emit(
            contract.make_result(
                TOOL_DOWNLOAD,
                status="partial" if failed else "success",
                count=len(items),
                warnings=result.get("warnings", []),
                facts={
                    "target_dir": result.get("target_dir", ""),
                    "proxy": result.get("proxy", ""),
                    "selected": result.get("selected", 0),
                    "requires_confirmation": False,
                    "confirmed_by": "user" if confirmed else "auto_whitelist",
                    "cloned": cloned,
                    "failed": failed,
                },
            )
        )
    except Exception as exc:
        return _fail(TOOL_DOWNLOAD, exc)


ALL_TOOLS = [
    github_browser_search,
    generate_markdown_report,
    enrich_repository_details,
    download_repositories,
]
