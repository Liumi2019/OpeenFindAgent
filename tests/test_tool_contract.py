from __future__ import annotations

import json

import pytest

import config as app_config
from domains.github_finder.profile import DIMENSIONS, NOT_FOUND_TEXT
from tools import contract
from tools.access import tools as access_tools
from tools.output import tools as output_tools
from tools.specialized import tools as download_tools

RETURN_KEYS = {
    "schema_version", "ok", "status", "tool", "output_file",
    "count", "error", "warnings", "retryable", "facts",
}


def _cfg(run_dir):
    return {"configurable": {"run_dir": str(run_dir)}}


def _load(raw):
    return json.loads(raw)


def _repo(name="demo/repo", stars=10):
    return {
        "rank": 1, "name": name, "url": f"https://github.com/{name}",
        "stars": stars, "stars_display": str(stars), "description": "演示项目",
        "language": "Python", "topics": [], "updated": "2026-01-01",
    }


def test_contract_return_keys():
    assert set(contract.RETURN_KEYS) == RETURN_KEYS
    assert contract.SCHEMA_VERSION == 1


def test_contract_error_codes_complete():
    assert len(contract.ERROR_CODES) == 14


def test_error_text_has_no_imperative():
    for code, text in contract.ERROR_TEXT.items():
        assert contract.find_imperatives(text) == [], code


def test_make_result_shape():
    result = contract.make_result("demo", facts={"a": 1})
    assert set(result) == RETURN_KEYS
    assert contract.find_imperatives(result) == []


def test_make_error_shape():
    result = contract.make_error("demo", "PATH_NOT_ALLOWED", facts={"path": "D:/x"})
    assert result["ok"] is False and result["status"] == "failed"
    assert result["error"]["code"] == "PATH_NOT_ALLOWED"


def test_search_contract(run_dir, monkeypatch):
    monkeypatch.setattr(access_tools, "search_github", lambda keyword, limit: [_repo()])
    result = _load(access_tools.search_projects.func(keyword="demo", limit=1, config=_cfg(run_dir)))
    assert result["ok"] is True and result["count"] == 1
    assert result["output_file"].endswith(".json")
    assert result["facts"]["repositories"][0]["name"] == "demo/repo"


def test_search_clamps_limit_and_empty(run_dir, monkeypatch):
    monkeypatch.setattr(access_tools, "search_github", lambda keyword, limit: [])
    result = _load(access_tools.search_projects.func(keyword="demo", limit=99, config=_cfg(run_dir)))
    assert result["count"] == 0
    assert any(item["code"] == "LIMIT_CLAMPED" for item in result["warnings"])


def _write_search(run_dir):
    path = run_dir / "temp" / "demo.json"
    path.write_text(
        json.dumps({"keyword": "demo", "count": 1, "repositories": [_repo()]}, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def test_fetch_contract(run_dir, monkeypatch):
    source = _write_search(run_dir)
    monkeypatch.setattr(
        access_tools, "read_repositories",
        lambda repos: [{"fetch_status": "ok", "readme_excerpt": "正文", "about": "简介"}],
    )
    result = _load(access_tools.fetch_repo_details.func(json_path=str(source), limit=0, config=_cfg(run_dir)))
    assert result["status"] == "success"
    assert result["facts"]["project_names"] == ["demo/repo"]
    assert result["facts"]["details_path"].endswith("-details.json")


def test_fetch_partial_on_failure(run_dir, monkeypatch):
    source = _write_search(run_dir)
    monkeypatch.setattr(
        access_tools, "read_repositories",
        lambda repos: [{"fetch_status": "failed", "fetch_error": "超时"}],
    )
    result = _load(access_tools.fetch_repo_details.func(json_path=str(source), config=_cfg(run_dir)))
    assert result["status"] == "partial"
    assert result["facts"]["failed"]


def test_fetch_rejects_bad_source(run_dir):
    source = run_dir / "temp" / "bad.json"
    source.write_text('{"keyword": "x"}', encoding="utf-8")
    result = _load(access_tools.fetch_repo_details.func(json_path=str(source), config=_cfg(run_dir)))
    assert result["error"]["code"] == "SOURCE_NOT_SEARCH_JSON"


def _write_details(run_dir, failed=False):
    path = run_dir / "temp" / "demo-details.json"
    path.write_text(
        json.dumps(
            {
                "keyword": "demo",
                "count": 1,
                "projects": [
                    {"rank": 1, "name": "demo/repo", "url": "https://github.com/demo/repo",
                     "readme_excerpt": "正文" if not failed else "", "fetch_status": "ok"}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def _analysis(ok=True):
    if ok:
        return {key: "摘要" for key in DIMENSIONS} | {"status": "ok"}
    return {key: NOT_FOUND_TEXT for key in DIMENSIONS} | {"status": "insufficient"}


def test_report_contract(run_dir, monkeypatch):
    source = _write_details(run_dir)
    monkeypatch.setattr(output_tools, "analyze_project", lambda project, model=None: _analysis())
    result = _load(output_tools.generate_report.func(json_path=str(source), config=_cfg(run_dir)))
    assert result["status"] == "success"
    assert result["facts"]["report_path"].endswith("-report.md")
    assert result["facts"]["analysis_path"].endswith("-analysis.json")
    assert result["facts"]["dimensions_complete"] == 1


def test_report_partial_discloses_missing(run_dir, monkeypatch):
    source = _write_details(run_dir)
    monkeypatch.setattr(output_tools, "analyze_project", lambda project, model=None: _analysis(False))
    result = _load(output_tools.generate_report.func(json_path=str(source), config=_cfg(run_dir)))
    assert result["status"] == "partial"
    assert result["facts"]["dimensions_not_found"]
    assert result["facts"]["dimensions_missing"] == []


def test_download_plan_contract(run_dir):
    source = _write_search(run_dir)
    result = _load(
        download_tools.download_projects.func(
            json_path=str(source), selection="1", target_dir=str(run_dir / "downloads"),
            config=_cfg(run_dir),
        )
    )
    assert result["status"] == "plan"
    assert result["facts"]["requires_confirmation"] is True
    assert contract.find_imperatives(result) == []


def test_download_invalid_selection(run_dir):
    source = _write_search(run_dir)
    result = _load(
        download_tools.download_projects.func(
            json_path=str(source), selection="99", target_dir=str(run_dir / "downloads"),
            config=_cfg(run_dir),
        )
    )
    assert result["error"]["code"] == "INVALID_SELECTION"
    assert result["error"]["facts"]["valid_range"] == [1, 1]


def test_download_confirmed_executes(run_dir, monkeypatch):
    source = _write_search(run_dir)

    def fake_clone(repos, selection, target, **kwargs):
        return {
            "target_dir": str(target), "proxy": "无", "selected": 1,
            "items": [{"name": "demo/repo", "status": "ok", "path": str(target) + "/repo"}],
            "warnings": [], "error": None,
        }

    monkeypatch.setattr(download_tools, "clone_selected", fake_clone)
    result = _load(
        download_tools.download_projects.func(
            json_path=str(source), selection="1", target_dir=str(run_dir / "downloads"),
            confirmed=True, config=_cfg(run_dir),
        )
    )
    assert result["status"] == "success"
    assert result["facts"]["confirmed_by"] == "user"
    assert result["facts"]["cloned"] == ["demo/repo"]
