"""工具装配根：唯一 import 全部工具层的模块。

registry 保持纯逻辑；层清单由 `registry.TOOL_LAYERS` 声明，本文件只负责把实现交进去。
"""

from __future__ import annotations

from tools import registry
from tools.access.tools import fetch_repo_details, search_projects
from tools.output.tools import generate_report
from tools.specialized.tools import download_projects

_TOOLS_BY_LAYER = {
    "access": (search_projects, fetch_repo_details),
    "output": (generate_report,),
    "specialized": (download_projects,),
}

REGISTRY = registry.build(_TOOLS_BY_LAYER)
ALL_TOOLS = REGISTRY.tools
TOOL_BY_NAME = REGISTRY.by_name
