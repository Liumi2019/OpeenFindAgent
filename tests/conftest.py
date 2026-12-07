"""pytest 公共配置：sys.path、临时会话目录与离线模型替身。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402


class FakeModel:
    """可脚本化模型：bind_tools 记录当前工具，invoke 返回预设答复或按工具名造一个调用。"""

    def __init__(self, replies=None):
        self.model = "fake-model"
        self.tools = []
        self.replies = list(replies or [])
        self.calls = []

    def bind_tools(self, tools):
        self.tools = list(tools)
        return self

    def invoke(self, messages, *args, **kwargs):
        self.calls.append(messages)
        if self.replies:
            return self.replies.pop(0)
        name = self.tools[0].name if self.tools else ""
        args = {}
        if name == "search_projects":
            args = {"keyword": "播放器", "limit": 2}
        elif name == "download_projects":
            args = {"selection": "1"}
        return AIMessage(
            content="",
            tool_calls=[{"name": name, "args": args, "id": f"call-{len(self.calls)}"}],
        )


@pytest.fixture()
def run_dir(tmp_path, monkeypatch):
    for sub in ("temp", "report", "downloads", "archive"):
        (tmp_path / sub).mkdir()
    monkeypatch.setattr(config, "PATH_WHITELIST", [tmp_path])
    return tmp_path


@pytest.fixture()
def fake_model():
    return FakeModel()


def write_json(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture()
def search_json(run_dir):
    return write_json(
        run_dir / "temp" / "player.json",
        {
            "keyword": "播放器",
            "count": 2,
            "repositories": [
                {
                    "name": "mpv-player/mpv",
                    "url": "https://github.com/mpv-player/mpv",
                    "stars": 27000,
                    "language": "C",
                    "description": "视频播放器",
                },
                {
                    "name": "iina/iina",
                    "url": "https://github.com/iina/iina",
                    "stars": 38000,
                    "language": "Swift",
                    "description": "macOS 播放器",
                },
            ],
        },
    )


@pytest.fixture()
def details_json(run_dir, search_json):
    return write_json(
        run_dir / "temp" / "player-details.json",
        {
            "keyword": "播放器",
            "count": 2,
            "source_file": str(search_json),
            "projects": [
                {
                    "rank": 1,
                    "name": "mpv-player/mpv",
                    "url": "https://github.com/mpv-player/mpv",
                    "readme_excerpt": "mpv 是一款播放器",
                    "fetch_status": "ok",
                },
                {
                    "rank": 2,
                    "name": "iina/iina",
                    "url": "https://github.com/iina/iina",
                    "readme_excerpt": "iina 是 macOS 播放器",
                    "fetch_status": "ok",
                },
            ],
        },
    )
