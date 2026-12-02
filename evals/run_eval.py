"""评估 harness：运行 evals/cases.json 中的回归用例，校验工具调用与输出。

用法：.venv/Scripts/python.exe -m evals.run_eval [--model MODEL] [--case CASE_ID]
"""

import argparse
import json
import sys
import time
from pathlib import Path

import config  # noqa: F401  须早于第三方库：config 导入时统一初始化代理环境

from langgraph.checkpoint.memory import MemorySaver

from agent.graph import build_graph
from agent.harness.runtime import AgentHarness
from agent.model import get_model
from tools.github_tools import ALL_TOOLS


def _artifact_checks(harness, spec: dict) -> dict:
    """可选的 V2 结构化产物校验：基于 temp/ 详情 JSON 与 report/ Markdown。

    不依赖模型自然语言措辞；spec 为空时返回空 dict，既有断言行为完全不变。
    """
    if not spec:
        return {}
    checks = {}
    temp_dir = harness.run_dir / "temp"
    report_dir = harness.run_dir / "report"
    if spec.get("details_json"):
        found = False
        for path in temp_dir.glob("*-details.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            for repo in data.get("repositories", []):
                analysis = repo.get("analysis")
                if isinstance(analysis, dict) and all(
                    key in analysis
                    for key in ("应用场景", "核心亮点", "解决的难点", "项目架构", "框架与技术")
                ):
                    found = True
                    break
            if found:
                break
        checks["details_json"] = found
    if spec.get("report_keywords"):
        texts = "\n".join(path.read_text(encoding="utf-8") for path in report_dir.glob("*.md"))
        checks["report_keywords"] = all(keyword in texts for keyword in spec["report_keywords"])
    return checks


def run_case(graph, case: dict) -> dict:
    harness = AgentHarness(graph)
    harness.start_session()
    started = time.time()
    error = None
    try:
        output = harness.run(case["input"], thread_id=f"eval-{case['id']}")
    except Exception as exc:
        output, error = "", str(exc)

    called_tools = []
    for line in harness.events.path.read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        if event["type"] == "tool_result":
            called_tools.append(event["tool"])

    checks = {
        "no_error": error is None,
        "tools_called": all(t in called_tools for t in case.get("expect_tools", [])),
        "output_keywords": all(k.lower() in output.lower() for k in case.get("expect_keywords", [])),
    }
    checks.update(_artifact_checks(harness, case.get("expect_artifacts", {})))
    return {
        "id": case["id"],
        "passed": all(checks.values()),
        "checks": checks,
        "called_tools": called_tools,
        "output": output,
        "error": error,
        "elapsed_s": round(time.time() - started, 1),
        "events": str(harness.events.path),
    }


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="运行 Agent 回归评估用例")
    parser.add_argument("--model", help="覆盖默认模型")
    parser.add_argument("--case", help="只运行指定 ID 的用例")
    args = parser.parse_args()

    cases = json.loads(Path("evals/cases.json").read_text(encoding="utf-8"))
    if args.case:
        cases = [c for c in cases if c["id"] == args.case]
    if not cases:
        print("没有匹配的用例", file=sys.stderr)
        sys.exit(1)

    graph = build_graph(get_model(args.model), ALL_TOOLS, MemorySaver())
    results = []
    for case in cases:
        print(f"运行用例 {case['id']} ...", flush=True)
        result = run_case(graph, case)
        results.append(result)
        print(f"  {'PASS' if result['passed'] else 'FAIL'} ({result['elapsed_s']}s) 工具: {result['called_tools']}")
        if not result["passed"]:
            print(f"  检查项: {result['checks']}，错误: {result['error']}")

    results_dir = Path("evals/results")
    results_dir.mkdir(exist_ok=True)
    report_path = results_dir / f"eval-{time.strftime('%Y%m%d-%H%M%S')}.json"
    report_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    passed = sum(r["passed"] for r in results)
    print(f"\n结果: {passed}/{len(results)} 通过，详细报告: {report_path}")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()