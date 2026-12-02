"""工具链路冒烟（离线）：搜索 → 详情 → 报告 → 下载计划，全程不联网。

用途：在模型服务不可用时，仍能验证「契约 → 产物 → 报告渲染」这条代码链路；
主模型行为（工具选择、措辞、语言）由 evals 覆盖，二者互补。
"""

import json

import pytest

import config as app_config
from tools import contract, github_tools


@pytest.fixture()
def run_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(app_config, "PATH_WHITELIST", [tmp_path])
    (tmp_path / "temp").mkdir()
    (tmp_path / "report").mkdir()
    return tmp_path


def _cfg(run_dir):
    return {"configurable": {"run_dir": str(run_dir)}}


def _analysis(meta):
    return {
        "应用场景": "命令行播放与自动化集成",
        "核心亮点": "硬件解码与脚本扩展",
        "解决的难点": "跨平台音视频同步",
        "项目架构": "前端界面 + mpv 播放核心",
        "框架与技术": "C、ffmpeg",
        "status": "ok",
    }


def test_full_offline_chain(run_dir, monkeypatch):
    monkeypatch.setattr(
        github_tools,
        "search_github",
        lambda keyword, limit: [
            {
                "rank": 1,
                "name": "mpv-player/mpv",
                "url": "https://github.com/mpv-player/mpv",
                "stars": 27000,
                "stars_display": "27k",
                "description": "Command line video player",
                "language": "C",
                "topics": ["video-player"],
                "updated": "2026-11-20",
            }
        ],
    )
    monkeypatch.setattr(
        github_tools,
        "fetch_repo_details",
        lambda repos: [
            {"fetch_status": "ok", "readme_excerpt": "mpv 基于 ffmpeg 的命令行播放器。"}
        ],
    )
    monkeypatch.setattr(github_tools, "analyze_repository", lambda text, meta: _analysis(meta))

    search = json.loads(
        github_tools.github_browser_search.func(keyword="播放器", limit=1, config=_cfg(run_dir))
    )
    assert search["ok"] is True and search["count"] == 1

    enriched = json.loads(
        github_tools.enrich_repository_details.func(
            json_path=search["output_file"], config=_cfg(run_dir)
        )
    )
    assert enriched["status"] == "success"
    assert enriched["facts"]["ok_count"] == 1

    report = json.loads(
        github_tools.generate_markdown_report.func(
            json_path=enriched["output_file"], config=_cfg(run_dir)
        )
    )
    assert report["ok"] is True
    assert report["facts"]["has_analysis"] is True
    assert report["facts"]["project_names"] == ["mpv-player/mpv"]

    from pathlib import Path

    text = Path(report["output_file"]).read_text(encoding="utf-8")
    assert "#### 汇总介绍" in text and "**应用场景**" in text

    plan = json.loads(
        github_tools.download_repositories.func(
            json_path=search["output_file"],
            selection="1",
            target_dir=str(run_dir / "downloads"),
            config=_cfg(run_dir),
        )
    )
    assert plan["status"] == "plan"
    assert plan["facts"]["requires_confirmation"] is True

    for payload in (search, enriched, report, plan):
        assert contract.validate_result(payload) == []
        assert contract.find_imperatives(payload) == []
