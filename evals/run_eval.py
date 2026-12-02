"""评估 harness：运行 evals/cases.json 中的回归用例，校验工具调用与输出。

用法：
    .venv/Scripts/python.exe -m evals.run_eval [--model MODEL] [--case CASE_ID]
    .venv/Scripts/python.exe -m evals.run_eval --offline     # 用 fixture 替代联网与子模型
    .venv/Scripts/python.exe -m evals.run_eval --baseline    # 结果文件标记为基准快照

V6 变更：
- 结果文件改为 {"meta": {...}, "results": [...]}，meta 携带提示词版本与 sha8，支持归因；
- 新增断言：四段结构（expect_sections）、语言（expect_language）、反编造（expect_no_fabrication）；
- 模型服务不可达时输出 blocked 记录（退出码 2），不与「用例失败」混为一谈。
"""

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import config  # noqa: F401  须早于第三方库：config 导入时统一初始化代理环境

from langgraph.checkpoint.memory import MemorySaver

from agent.graph import build_graph
from agent.harness.runtime import AgentHarness
from agent.model import get_model
from agent.prompts import build_system_prompt, prompt_meta
from evals import offline as offline_mode
from tools.github_tools import ALL_TOOLS

# 反编造静态黑名单：与 fixture 无关的常见项目名，一旦出现在回答中即视为幻觉。
FORBIDDEN_NAMES = ("react", "vue", "tensorflow", "vscode", "nginx", "redis", "kubernetes")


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


def _language_ok(text: str, expect: str) -> bool:
    """expect=zh：汉字数量 ≥20 且汉字占比 ≥15%。

    占比阈值取 15%：中文回答里 URL、文件路径与项目名会带来大量拉丁字母，
    实测合法中文回答该比例在 0.24–0.50 之间；纯英文回答汉字数为 0，必然失败。
    """
    if expect != "zh":
        return True
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return cjk >= 20 and cjk / max(cjk + latin, 1) >= 0.15


def _project_names(harness) -> set[str]:
    """本次运行中所有工具产物出现的项目名（用于一致性断言）。"""
    names = set()
    for path in (harness.run_dir / "temp").glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        for repo in data.get("repositories", []):
            name = str(repo.get("name", "")).strip()
            if name:
                names.add(name)
                names.add(name.split("/")[-1])
    return names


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
    call_keys = []
    for line in harness.events.path.read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        if event["type"] == "tool_result":
            called_tools.append(event["tool"])
        elif event["type"] == "model_response":
            for call in event.get("tool_calls") or []:
                args = json.dumps(call.get("args") or {}, sort_keys=True, ensure_ascii=False)
                call_keys.append(f"{call.get('name')}::{args}")
    duplicates = sorted({key.split("::", 1)[0] for key in call_keys if call_keys.count(key) > 1})

    names = _project_names(harness)
    forbidden = [name for name in FORBIDDEN_NAMES if name in output.lower()]
    mentioned = set(re.findall(r"[A-Za-z0-9_.\-]{3,}/[A-Za-z0-9_.\-]{2,}", output))

    checks = {
        "no_error": error is None,
        "tools_called": all(t in called_tools for t in case.get("expect_tools", [])),
        "output_keywords": all(k.lower() in output.lower() for k in case.get("expect_keywords", [])),
        "sections": all(section in output for section in case.get("expect_sections", [])),
        "language": _language_ok(output, case.get("expect_language", "")),
        "no_fabrication": not (
            case.get("expect_no_fabrication") and (forbidden or (mentioned and not names))
        ),
        "no_duplicate_tools": not (case.get("expect_no_duplicate_tools") and duplicates),
        "tools_forbidden": not (set(case.get("forbid_tools", [])) & set(called_tools)),
    }
    checks.update(_artifact_checks(harness, case.get("expect_artifacts", {})))
    return {
        "id": case["id"],
        "passed": all(checks.values()),
        "checks": checks,
        "called_tools": called_tools,
        "duplicates": duplicates,
        "mentioned_names": sorted(mentioned),
        "forbidden_names": forbidden,
        "project_names": sorted(names),
        "output": output,
        "error": error,
        "elapsed_s": round(time.time() - started, 1),
        "events": str(harness.events.path),
    }


def _model_reachable() -> bool:
    url = f"{config.OLLAMA_HOST.rstrip('/')}/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="运行 Agent 回归评估用例")
    parser.add_argument("--model", help="覆盖默认模型")
    parser.add_argument("--case", help="只运行指定 ID 的用例")
    parser.add_argument("--offline", action="store_true", help="用 fixture 替代 Chrome/子模型")
    parser.add_argument("--baseline", action="store_true", help="结果标记为基准快照")
    args = parser.parse_args()

    cases = json.loads(Path("evals/cases.json").read_text(encoding="utf-8"))
    if args.case:
        cases = [c for c in cases if c["id"] == args.case]
    if not cases:
        print("没有匹配的用例", file=sys.stderr)
        sys.exit(1)

    use_offline = args.offline or offline_mode.enabled()
    meta = {
        **prompt_meta(),
        "model": args.model or config.AGENT_MODEL,
        "offline": use_offline,
        "baseline": args.baseline,
        "started": time.strftime("%Y-%m-%d %H:%M:%S"),
        "cases": len(cases),
    }

    results_dir = Path("evals/results")
    results_dir.mkdir(exist_ok=True)

    if not _model_reachable():
        # 行为门禁依赖本地模型；不可达时明确标记 blocked，避免误判为用例失败。
        meta["blocked"] = "model_unreachable"
        payload = {"meta": meta, "results": []}
        path = results_dir / f"eval-{time.strftime('%Y%m%d-%H%M%S')}-blocked.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(
            f"模型服务不可达（{config.OLLAMA_HOST}）：行为评估已跳过，记录 {path}",
            file=sys.stderr,
        )
        sys.exit(2)

    graph = build_graph(get_model(args.model), ALL_TOOLS, MemorySaver())
    results = []
    context = offline_mode.offline() if use_offline else _nullcontext()
    with context:
        for case in cases:
            print(f"运行用例 {case['id']} ...", flush=True)
            result = run_case(graph, case)
            results.append(result)
            print(f"  {'PASS' if result['passed'] else 'FAIL'} ({result['elapsed_s']}s) 工具: {result['called_tools']}")
            if not result["passed"]:
                failed = [k for k, v in result["checks"].items() if not v]
                print(f"  未通过检查项: {failed}，错误: {result['error']}")

    suffix = "-baseline" if args.baseline else ""
    report_path = results_dir / f"eval-{time.strftime('%Y%m%d-%H%M%S')}{suffix}.json"
    report_path.write_text(
        json.dumps({"meta": meta, "results": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    passed = sum(r["passed"] for r in results)
    print(
        f"\n结果: {passed}/{len(results)} 通过 | prompt {meta['prompt_version']} / {meta['prompt_sha8']} | 报告: {report_path}"
    )
    sys.exit(0 if passed == len(results) else 1)


class _nullcontext:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


if __name__ == "__main__":
    main()
