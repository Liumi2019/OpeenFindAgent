"""会话载入与产物复用：只信文件与内容，不信 checkpoint 里的路径。"""

from __future__ import annotations

import json
from pathlib import Path


class Memory:
    def load(self, state: dict | None) -> dict:
        return dict(state or {})

    def reuse_candidates(self, state: dict) -> dict:
        """返回可复用的 search_json / report_md；校验存在、非空、关键字与项目数一致。"""
        intent = state.get("intent") or {}
        artifacts = state.get("artifacts") or {}
        keyword = str(intent.get("keyword") or "")
        result: dict = {}

        search = Path(str(artifacts.get("search_json") or ""))
        search_data = _read_json(search)
        if search_data and str(search_data.get("keyword", "")) == keyword and search_data.get("repositories"):
            result["search_json"] = str(search)

        details = Path(str(artifacts.get("details_json") or ""))
        report = Path(str(artifacts.get("report_md") or ""))
        details_data = _read_json(details)
        if (
            result.get("search_json")
            and details_data
            and report.exists()
            and report.stat().st_size > 0
        ):
            names = [str(item.get("name", "")) for item in details_data.get("projects", []) if item.get("name")]
            search_names = [
                str(item.get("name", "")) for item in search_data.get("repositories", []) if item.get("name")
            ]
            limit = int(intent.get("limit") or 0)
            if names and names == search_names and (limit <= 0 or len(names) == limit):
                result["report_md"] = str(report)
                result["details_json"] = str(details)
        return result


def _read_json(path: Path) -> dict:
    if not path.is_file() or path.stat().st_size == 0:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}
