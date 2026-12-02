"""离线评估替身：用 fixture 替代 Chrome 抓取与归纳子模型，主模型仍走真实 ollama。

目的（V6 阶段 0，任务 0.6）：把「联网 + 真实 Chrome + 子模型」带来的不确定性移出回归门禁，
使工具选择、返回契约、输出结构可重复判定。

被替换的符号（均在 tools.github_tools 命名空间）：
- search_github      → fixture 中的项目列表
- fetch_repo_details → fixture 中的 README 文本
- analyze_repository → 固定的五维度摘要（不调用子模型，避免二次不确定性）

不替换：download_repositories 的 dry-run 路径（不触发 git 子进程）。
"""

import copy
import json
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "player.json"
FIELDS = ("应用场景", "核心亮点", "解决的难点", "项目架构", "框架与技术")


def _fixture() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def fake_search(keyword, limit=5, *args, **kwargs) -> list[dict]:
    repos = copy.deepcopy(_fixture()["repositories"])[: max(limit, 0) or None]
    for index, repo in enumerate(repos, 1):
        repo["rank"] = index
    return repos


def fake_details(repos, *args, **kwargs) -> list[dict]:
    readmes = _fixture()["readmes"]
    details = []
    for repo in repos:
        name = str(repo.get("name", ""))
        details.append(
            {
                "fetch_status": "ok",
                "fetch_error": "",
                "readme_excerpt": readmes.get(name, ""),
                "about": repo.get("description", ""),
                "languages": [repo.get("language", "")],
                "tree": [],
                "license": repo.get("license", ""),
                "forks": 0,
                "open_issues": 0,
            }
        )
    return details


def fake_analysis(readme_excerpt="", meta=None) -> dict:
    meta = meta or {}
    name = meta.get("name") or "项目"
    result = {field: f"{name}：离线 fixture 摘要" for field in FIELDS}
    result["status"] = "ok"
    return result


def enabled() -> bool:
    """环境变量 AGENT_EVAL_OFFLINE 非空即启用。"""
    import os

    return bool(os.environ.get("AGENT_EVAL_OFFLINE", "").strip())


@contextmanager
def offline():
    """在 with 块内把三个联网/子模型依赖替换为 fixture。"""
    with patch("tools.github_tools.search_github", fake_search), patch(
        "tools.github_tools.fetch_repo_details", fake_details
    ), patch("tools.github_tools.analyze_repository", fake_analysis):
        yield
