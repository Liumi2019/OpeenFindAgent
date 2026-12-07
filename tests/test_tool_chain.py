from __future__ import annotations

import json
from pathlib import Path

import config as app_config
from domains.github_finder.profile import DIMENSIONS
from tools import contract
from tools.access import tools as access_tools
from tools.output import tools as output_tools
from tools.specialized import tools as download_tools


def _cfg(run_dir):
    return {"configurable": {"run_dir": str(run_dir)}}


def _analysis(project=None, model=None):
    return {key: "摘要" for key in DIMENSIONS} | {"status": "ok"}


def _chain(run_dir, monkeypatch):
    monkeypatch.setattr(
        access_tools, "search_github",
        lambda keyword, limit: [
            {"rank": 1, "name": "mpv-player/mpv", "url": "https://github.com/mpv-player/mpv",
             "stars": 27000, "language": "C", "description": "播放器"}
        ],
    )
    monkeypatch.setattr(
        access_tools, "read_repositories",
        lambda repos: [{"fetch_status": "ok", "readme_excerpt": "基于 ffmpeg 的播放器", "about": "简介"}],
    )
    monkeypatch.setattr(output_tools, "analyze_project", _analysis)
    search = json.loads(access_tools.search_projects.func(keyword="播放器", limit=1, config=_cfg(run_dir)))
    fetch = json.loads(access_tools.fetch_repo_details.func(json_path=search["output_file"], config=_cfg(run_dir)))
    report = json.loads(output_tools.generate_report.func(json_path=fetch["output_file"], config=_cfg(run_dir)))
    plan = json.loads(
        download_tools.download_projects.func(
            json_path=search["output_file"], selection="1",
            target_dir=str(run_dir / "downloads"), config=_cfg(run_dir),
        )
    )
    return search, fetch, report, plan


def test_full_offline_chain(run_dir, monkeypatch):
    search, fetch, report, plan = _chain(run_dir, monkeypatch)
    assert search["ok"] and fetch["status"] == "success"
    assert report["status"] == "success" and plan["status"] == "plan"


def test_chain_paths_are_single_source(run_dir, monkeypatch):
    search, fetch, report, _ = _chain(run_dir, monkeypatch)
    assert fetch["facts"]["details_path"].startswith(str(run_dir))
    assert report["facts"]["report_path"].startswith(str(run_dir))
    assert fetch["output_file"] == fetch["facts"]["details_path"]


def test_chain_outputs_are_contract_clean(run_dir, monkeypatch):
    for payload in _chain(run_dir, monkeypatch):
        assert contract.validate_result(payload) == []
        assert contract.find_imperatives(payload) == []


def test_chain_artifacts_on_disk(run_dir, monkeypatch):
    _, fetch, report, _ = _chain(run_dir, monkeypatch)
    details = json.loads(Path(fetch["facts"]["details_path"]).read_text(encoding="utf-8"))
    analysis = json.loads(Path(report["facts"]["analysis_path"]).read_text(encoding="utf-8"))
    assert details["projects"][0]["name"] == "mpv-player/mpv"
    assert all(key in analysis["projects"][0]["analysis"] for key in DIMENSIONS)
    assert Path(report["facts"]["report_path"]).read_text(encoding="utf-8").startswith("# GitHub")


def test_report_names_match_details(run_dir, monkeypatch):
    _, fetch, report, _ = _chain(run_dir, monkeypatch)
    assert report["facts"]["project_names"] == fetch["facts"]["project_names"]
