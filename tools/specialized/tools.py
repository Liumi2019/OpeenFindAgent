"""专用层工具：download_projects（计划 / 执行两阶段）。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

import config as app_config
from tools import contract, registry
from tools.specialized.clone import clone_selected
from tools.specialized.selection import SelectionError


def _emit(result: dict) -> str:
    return contract.dumps(contract.compact(result, app_config.TOOL_RESULT_MAX_CHARS))


def _fail(tool: str, exc: BaseException) -> str:
    return contract.dumps(contract.fail_result(tool, exc))


@tool
def download_projects(
    json_path: str, selection: str, target_dir: str = "", confirmed: bool = False,
    config: RunnableConfig = None,
) -> str:
    """把选中的项目 git clone 到指定位置，分「计划」与「执行」两步。

    json_path 取自 search_projects 的 output_file；selection 为序号或项目名（如 "1,3"、"mpv"）；
    target_dir 留空则落到当次对话目录的 downloads/。
    confirmed 未传时只返回 status=plan 与 items/conflicts/requires_confirmation，不执行 clone；
    确认权由运行时代码校验，模型自填 confirmed=true 不构成授权。
    """
    try:
        registry.check_path_allowed(json_path)
        data = contract.read_json_source(json_path)
        repos = data.get("repositories")
        if not isinstance(repos, list):
            raise contract.ToolError(
                "SOURCE_NOT_SEARCH_JSON",
                "源 JSON 不是搜索结果格式",
                {"path": str(json_path), "expected_keys": ["keyword", "repositories"]},
            )
        run_dir = Path(config["configurable"]["run_dir"]) if config else Path(".")
        target = target_dir or str(run_dir / "downloads")
        registry.check_path_allowed(target)

        auto_allowed = app_config.DOWNLOAD_CONFIRM_MODE == "auto" and any(
            Path(target).resolve() == item.resolve() or item.resolve() in Path(target).resolve().parents
            for item in app_config.DOWNLOAD_AUTO_DIRS
        )
        if not confirmed and not auto_allowed:
            result = clone_selected(repos, selection, target, dry_run=True)
            error = result.get("error")
            if error:
                raise contract.ToolError(error["code"], error["message"], error.get("facts"))
            items = result.get("items", [])
            conflicts = [
                {"name": item.get("name", ""), "path": item.get("path", ""), "reason": item.get("detail", "")}
                for item in items
                if item.get("status") == "skipped"
            ]
            return _emit(
                contract.make_result(
                    "download_projects",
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

        result = clone_selected(repos, selection, target)
        error = result.get("error")
        if error:
            raise contract.ToolError(error["code"], error["message"], error.get("facts"))
        items = result.get("items", [])
        cloned = [item.get("name", "") for item in items if item.get("status") == "ok"]
        failed = [
            {"name": item.get("name", ""), "status": item.get("status", ""), "detail": item.get("detail", "")}
            for item in items
            if item.get("status") != "ok"
        ]
        return _emit(
            contract.make_result(
                "download_projects",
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
    except SelectionError as exc:
        return _fail("download_projects", exc)
    except Exception as exc:
        return _fail("download_projects", exc)
