"""工具注册与安全校验：层清单、单步绑定、路径/站点白名单、参数预算。

纯逻辑：不 import 任何具体工具层；装配由 `tools/bootstrap.py` 完成。
数量是软预算（见 domains/github_finder/profile.TOOL_BUDGET），本模块不校验总数。
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from pathlib import Path

import config

TOOL_LAYERS = {
    "access": ("search_projects", "fetch_repo_details"),
    "output": ("generate_report",),
    "specialized": ("download_projects",),
}
PERCEPTION_LAYER = "perception"

# 链路参数与运行时注入参数不计入「模型决策参数」预算。
CHAIN_PARAMS = frozenset({"config", "json_path", "target_dir"})
MODEL_PARAM_BUDGET = 3
TOTAL_PARAM_BUDGET = 5


class ToolBindingError(ValueError):
    """未知工具、重复登记或参数超预算。"""


class PathNotAllowed(RuntimeError):
    code = "PATH_NOT_ALLOWED"

    def __init__(self, path: Path):
        super().__init__(f"路径不在白名单目录内（被拒绝：{path}）")
        self.facts = {
            "path": str(path),
            "allowed_dirs": [str(item) for item in config.PATH_WHITELIST],
        }


@dataclass(frozen=True)
class Registry:
    tools: tuple
    by_name: dict
    layer_of: dict

    def bind_step_tool(self, name: str):
        if name not in self.by_name:
            raise ToolBindingError(f"未注册的工具：{name}")
        return self.by_name[name]

    def layer(self, name: str) -> str:
        return self.layer_of.get(name, "")

    def names(self) -> tuple[str, ...]:
        return tuple(self.by_name)


def build(tools_by_layer: dict) -> Registry:
    """由 bootstrap 传入 {层: (工具,)}；校验归属唯一、名字不重复、参数预算。"""
    by_name: dict = {}
    layer_of: dict = {}
    ordered: list = []
    for layer, names in TOOL_LAYERS.items():
        provided = tools_by_layer.get(layer, ())
        provided_names = {getattr(tool, "name", "") for tool in provided}
        missing = set(names) - provided_names
        if missing:
            raise ToolBindingError(f"层 {layer} 缺少工具：{sorted(missing)}")
        extra = provided_names - set(names)
        if extra:
            raise ToolBindingError(f"层 {layer} 出现未登记工具：{sorted(extra)}")
        for tool in provided:
            name = tool.name
            if name in by_name:
                raise ToolBindingError(f"工具重复登记：{name}")
            check_param_budget(tool)
            by_name[name] = tool
            layer_of[name] = layer
            ordered.append(tool)
    return Registry(tools=tuple(ordered), by_name=by_name, layer_of=layer_of)


def model_param_names(tool) -> list[str]:
    func = getattr(tool, "func", None) or tool
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return []
    return [name for name in params if name not in CHAIN_PARAMS]


def check_param_budget(tool) -> None:
    params = list(getattr(tool, "args", {}) or {})
    model_params = model_param_names(tool)
    if len(model_params) > MODEL_PARAM_BUDGET:
        raise ToolBindingError(
            f"{tool.name} 的模型决策参数超过 {MODEL_PARAM_BUDGET}：{model_params}"
        )
    if len(params) > TOTAL_PARAM_BUDGET:
        raise ToolBindingError(f"{tool.name} 的参数总数超过 {TOTAL_PARAM_BUDGET}：{params}")


def _within_any(path: Path, dirs: list[Path]) -> bool:
    resolved = path.resolve()
    return any(resolved == item.resolve() or item.resolve() in resolved.parents for item in dirs)


def check_path_allowed(path: str | Path) -> Path:
    target = Path(path).expanduser().resolve()
    if not _within_any(target, config.PATH_WHITELIST):
        raise PathNotAllowed(target)
    return target


def site_allowed(url: str) -> bool:
    try:
        from urllib.parse import urlparse

        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host in config.SITE_WHITELIST


def check_site_allowed(url: str) -> None:
    if not site_allowed(url):
        raise PermissionError(f"站点不在白名单：{url}")
