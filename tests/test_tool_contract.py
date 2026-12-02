"""工具返回契约门禁：统一结构、错误码覆盖、去指令化（返回值不含祈使句）。

断言的是 V6 目标状态（阶段 2）。阶段 0 采集基准时允许红项。
"""

import json

import pytest

import config as app_config
from tools import github_tools

try:
    from tools import contract
except ImportError:  # 阶段 2 前不存在
    contract = None

EXPECTED_CODES = {
    "PATH_NOT_ALLOWED",
    "PATH_CONFLICT",
    "TARGET_NOT_DIR",
    "INVALID_SELECTION",
    "EMPTY_SELECTION",
    "SOURCE_NOT_FOUND",
    "SOURCE_NOT_SEARCH_JSON",
    "ACCESS_BLOCKED",
    "GATEWAY_ERROR",
    "TIMEOUT",
    "NETWORK_ERROR",
    "CLONE_FAILED",
    "ANALYZER_FAILED",
    "UNKNOWN",
}

RETURN_KEYS = {
    "schema_version",
    "ok",
    "status",
    "tool",
    "output_file",
    "count",
    "error",
    "warnings",
    "retryable",
    "facts",
}


def _need_contract():
    assert contract is not None, "tools/contract.py 未实现（阶段 2 任务 2.1）"


def _strings(value):
    """递归收集所有字符串值（含字典键名以外的部分）。"""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


@pytest.fixture()
def run_dir(tmp_path, monkeypatch):
    """临时会话目录，并把路径白名单收敛到测试目录。"""
    monkeypatch.setattr(app_config, "PATH_WHITELIST", [tmp_path])
    (tmp_path / "temp").mkdir()
    return tmp_path


def _cfg(run_dir):
    return {"configurable": {"run_dir": str(run_dir)}}


def _load(raw):
    return json.loads(raw)


# ---------- 契约模块本体 ----------

def test_contract_return_keys():
    _need_contract()
    assert set(contract.RETURN_KEYS) == RETURN_KEYS
    assert contract.SCHEMA_VERSION == 1


def test_contract_error_codes_complete():
    _need_contract()
    assert EXPECTED_CODES <= set(contract.ERROR_CODES), (
        f"缺少错误码：{EXPECTED_CODES - set(contract.ERROR_CODES)}"
    )


def test_error_text_covers_all_codes_and_has_no_imperative():
    _need_contract()
    assert set(contract.ERROR_TEXT) == set(contract.ERROR_CODES)
    for code, text in contract.ERROR_TEXT.items():
        assert contract.find_imperatives(text) == [], f"{code} 文案含祈使句：{text}"


def test_make_result_shape():
    _need_contract()
    result = contract.make_result("demo", ok=True, status="success", facts={"a": 1})
    assert set(result) == RETURN_KEYS
    assert contract.find_imperatives(result) == []


def test_make_error_shape():
    _need_contract()
    result = contract.make_error("demo", "PATH_NOT_ALLOWED", facts={"path": "D:/x"})
    assert result["ok"] is False
    assert result["status"] == "failed"
    assert result["error"]["code"] == "PATH_NOT_ALLOWED"
    assert result["error"]["message"]


# ---------- 各工具返回结构 ----------

def test_report_tool_rejects_path_outside_whitelist(run_dir):
    _need_contract()
    outside = run_dir.parent / "outside.json"
    raw = github_tools.generate_markdown_report.func(
        json_path=str(outside), config=_cfg(run_dir)
    )
    result = _load(raw)
    assert set(result) == RETURN_KEYS
    assert result["ok"] is False
    assert result["error"]["code"] == "PATH_NOT_ALLOWED"
    assert result["error"]["facts"]["allowed_dirs"]


def test_search_tool_contract(run_dir, monkeypatch):
    _need_contract()
    monkeypatch.setattr(
        github_tools,
        "search_github",
        lambda keyword, limit: [
            {
                "rank": 1,
                "name": "demo/repo",
                "url": "https://github.com/demo/repo",
                "stars": 10,
                "stars_display": "10",
                "description": "演示项目",
                "language": "Python",
                "topics": [],
                "updated": "2026-01-01",
            }
        ],
    )
    result = _load(
        github_tools.github_browser_search.func(
            keyword="demo", limit=1, config=_cfg(run_dir)
        )
    )
    assert set(result) == RETURN_KEYS
    assert result["ok"] is True
    assert result["count"] == 1
    assert result["output_file"].endswith(".json")
    assert contract.find_imperatives(result) == []


def test_enrich_tool_contract(run_dir, monkeypatch):
    _need_contract()
    search = {
        "keyword": "demo",
        "count": 1,
        "repositories": [
            {"rank": 1, "name": "demo/repo", "url": "https://github.com/demo/repo"}
        ],
    }
    source = run_dir / "temp" / "demo.json"
    source.write_text(json.dumps(search, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setattr(
        github_tools,
        "fetch_repo_details",
        lambda target: [{"fetch_status": "ok", "readme_excerpt": "示例正文"}] * len(target),
    )
    monkeypatch.setattr(
        github_tools,
        "analyze_repository",
        lambda readme, meta: {
            "应用场景": "离线摘要",
            "核心亮点": "离线摘要",
            "解决的难点": "离线摘要",
            "项目架构": "离线摘要",
            "框架与技术": "离线摘要",
            "status": "ok",
        },
    )
    result = _load(
        github_tools.enrich_repository_details.func(
            json_path=str(source), limit=0, config=_cfg(run_dir)
        )
    )
    assert set(result) == RETURN_KEYS
    assert result["ok"] is True
    assert result["facts"]["enriched"] == 1
    assert result["facts"]["ok_count"] == 1
    assert "next_step" not in result
    assert contract.find_imperatives(result) == []


def test_download_tool_dry_run_contract(run_dir):
    _need_contract()
    search = {
        "keyword": "demo",
        "count": 1,
        "repositories": [
            {
                "rank": 1,
                "name": "demo/repo",
                "url": "https://github.com/demo/repo",
            }
        ],
    }
    source = run_dir / "temp" / "demo.json"
    source.write_text(json.dumps(search, ensure_ascii=False), encoding="utf-8")

    result = _load(
        github_tools.download_repositories.func(
            json_path=str(source),
            selection="1",
            target_dir=str(run_dir / "downloads"),
            config=_cfg(run_dir),
        )
    )
    assert set(result) == RETURN_KEYS
    assert result["status"] == "plan"
    assert result["ok"] is True
    assert result["facts"]["requires_confirmation"] is True
    assert result["facts"]["items"][0]["name"] == "demo/repo"
    assert "next_step" not in result
    assert "advice" not in result
    assert contract.find_imperatives(result) == []


def test_download_tool_invalid_selection(run_dir):
    _need_contract()
    search = {
        "keyword": "demo",
        "count": 1,
        "repositories": [
            {"rank": 1, "name": "demo/repo", "url": "https://github.com/demo/repo"}
        ],
    }
    source = run_dir / "temp" / "demo.json"
    source.write_text(json.dumps(search, ensure_ascii=False), encoding="utf-8")

    result = _load(
        github_tools.download_repositories.func(
            json_path=str(source),
            selection="99",
            target_dir=str(run_dir / "downloads"),
            config=_cfg(run_dir),
        )
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_SELECTION"
    assert result["error"]["facts"]["valid_range"] == [1, 1]


def test_all_tool_outputs_free_of_imperatives(run_dir):
    """兜底扫描：任一工具返回体的字符串值都不得出现祈使句。"""
    _need_contract()
    samples = []
    outside = run_dir.parent / "outside.json"
    samples.append(
        github_tools.generate_markdown_report.func(
            json_path=str(outside), config=_cfg(run_dir)
        )
    )
    for raw in samples:
        assert contract.find_imperatives(_load(raw)) == []
