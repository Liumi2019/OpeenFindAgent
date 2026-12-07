"""下载选择解析：序号/名称 → 搜索结果项目（链接不来自模型）。"""

from __future__ import annotations

import re


class SelectionError(ValueError):
    def __init__(self, code: str, message: str, facts: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.facts = dict(facts or {})


def parse_selection(selection: str, repos: list[dict]) -> list[dict]:
    text = (selection or "").strip()
    if not text:
        raise SelectionError("INVALID_SELECTION", "未提供选择", {"selection": ""})
    if not repos:
        raise SelectionError("EMPTY_SELECTION", "搜索结果中没有项目", {"available_count": 0})
    if text.lower() in ("all", "全部", "所有"):
        return list(repos)

    if re.fullmatch(r"[\d\s,，、;；]+", text):
        tokens = re.findall(r"\d+", text)
    else:
        tokens = [item.strip() for item in re.split(r"[,，、;；]+", text) if item.strip()]

    picked = []
    seen = set()
    for token in tokens:
        match = None
        if token.isdigit():
            index = int(token) - 1
            if 0 <= index < len(repos):
                match = repos[index]
        else:
            normalized = token.replace(" ", "").lower()
            for repo in repos:
                name = str(repo.get("name", "")).replace(" ", "").lower()
                url = str(repo.get("url", "")).lower()
                if normalized == name or normalized in name or normalized in url:
                    match = repo
                    break
        if match is None:
            raise SelectionError(
                "INVALID_SELECTION",
                f"无法识别的选择：{token}",
                {
                    "selection": token,
                    "valid_range": [1, len(repos)],
                    "valid_names": [str(r.get("name", "")) for r in repos][:20],
                },
            )
        key = match.get("url")
        if key not in seen:
            seen.add(key)
            picked.append(match)
    if not picked:
        raise SelectionError("EMPTY_SELECTION", "没有选中任何项目", {"available_count": len(repos)})
    return picked
