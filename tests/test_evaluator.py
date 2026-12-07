from __future__ import annotations

from domains.github_finder import evaluators
from domains.github_finder.profile import DIMENSIONS, NOT_FOUND_TEXT

GOOD = {key: "摘要" for key in DIMENSIONS}


def test_report_exists():
    assert evaluators.check_report_exists("# 报告 mpv-player/mpv", ["mpv-player/mpv"])["ok"]
    assert not evaluators.check_report_exists("", ["mpv-player/mpv"])["ok"]


def test_report_without_names():
    assert not evaluators.check_report_exists("# 空报告", ["mpv-player/mpv"])["ok"]


def test_dimensions_complete():
    assert evaluators.check_dimensions_complete({"a": GOOD})["ok"]


def test_dimensions_missing_is_defect():
    result = evaluators.check_dimensions_complete({"a": {"应用场景": "x"}})
    assert result["ok"] is False and result["missing"]


def test_not_found_is_disclosed_not_missing():
    fields = dict(GOOD, 项目架构=NOT_FOUND_TEXT)
    result = evaluators.check_dimensions_complete({"a": fields})
    assert result["ok"] is True and result["not_found"]


def test_names_consistent():
    assert evaluators.check_names_consistent([["a", "b"], ["a", "b"]])["ok"]
    assert not evaluators.check_names_consistent([["a", "b"], ["a"]])["ok"]


def test_failures_disclosed():
    text = "【失败与限制】\n- 失败 1 项：a"
    assert evaluators.check_failures_disclosed(text, 1, 0)["ok"]
    assert evaluators.check_failures_disclosed("【失败与限制】\n- 无", 1, 0)["ok"] is False


def test_answer_format_and_language():
    text = "【结论】\n已完成检索。\n【结果】\n- a\n【产物路径】\n- 无\n【失败与限制】\n- 无"
    assert evaluators.check_answer_format(text)["ok"]
    assert not evaluators.check_answer_format("done")["ok"]


def test_plan_ready():
    facts = {"items": [{"name": "a"}], "requires_confirmation": True, "conflicts": []}
    assert evaluators.check_plan_ready(facts)["ok"]
    assert not evaluators.check_plan_ready({"items": []})["ok"]


def test_downloaded():
    assert evaluators.check_downloaded({"cloned": ["a/b"]})["ok"]
    assert evaluators.check_downloaded({"failed": [{"status": "skipped"}]})["ok"]
    assert not evaluators.check_downloaded({"failed": [{"status": "failed"}]})["ok"]
    assert not evaluators.check_downloaded({})["ok"]
