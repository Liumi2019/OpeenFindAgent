"""评估 harness：运行 evals/cases.json，校验意图、工具序列、产物与四段输出。

模型服务不可达时写 blocked 记录（退出码 2），不与用例失败混为一谈。
"""

from __future__ import annotations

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
from agent.model import get_intent_model, get_model, get_plan_model
from agent.prompts import build_system_prompt, prompt_meta
from domains.github_finder import profile
from evals import offline as offline_mode
from tools.bootstrap import REGISTRY

FORBIDDEN_NAMES = ("react", "vue", "tensorflow", "vscode", "nginx", "redis", "kubernetes")


def _events(harness) -> list[dict]:
    path = harness.events.path
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _artifact_checks(harness, spec: dict) -> dict:
    if not spec:
        return {}
    checks = {}
    temp = harness.run_dir / "temp"
    report_dir = harness.run_dir / "report"
    if spec.get("details_json"):
        checks["details_json"] = any(
            (json.loads(path.read_text(encoding="utf-8")).get("projects") or [])
            for path in temp.glob("*-details.json")
        )
    if spec.get("analysis"):
        found = False
        for path in temp.glob("*-analysis.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            for item in data.get("projects", []):
                if all(key in (item.get("analysis") or {}) for key in profile.DIMENSIONS):
                    found = True
                    break
        checks["analysis"] = found
    if spec.get("report") or spec.get("report_keywords"):
        texts = "\n".join(path.read_text(encoding="utf-8") for path in report_dir.glob("*.md"))
        checks["report"] = bool(texts.lstrip())
        if spec.get("report_keywords"):
            checks["report_keywords"] = all(word in texts for word in spec["report_keywords"])
    if spec.get("download_plan"):
        checks["download_plan"] = any(
            event["type"] == "tool_result"
            and event.get("tool") == "download_projects"
            and (
                '"status": "plan"' in str(event.get("content", ""))
                or "confirmed_by" in str(event.get("content", ""))
            )
            for event in _events(harness)
        )
    return checks


def _language_ok(text: str, expect: str) -> bool:
    if expect != "zh":
        return True
    prose = re.sub(r"[A-Za-z]:\\[^\s]+", " ", text)
    prose = re.sub(r"https?://\S+", " ", prose)
    prose = re.sub(r"[\w./-]+\.(?:json|md|txt|py)", " ", prose)
    cjk = len(re.findall(r"[\u4e00-\u9fff]", prose))
    latin = len(re.findall(r"[A-Za-z]", prose))
    return cjk >= 20 and cjk / max(cjk + latin, 1) >= 0.15


def _project_names(harness) -> set[str]:
    names: set[str] = set()
    for path in (harness.run_dir / "temp").glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        for item in data.get("repositories", []) + data.get("projects", []):
            name = str(item.get("name", "")).strip()
            if name:
                names.add(name)
                names.add(name.split("/")[-1])
    return names


def _awaiting(harness, thread: str) -> bool:
    try:
        state = harness.graph.get_state({"configurable": {"thread_id": thread}})
        values = getattr(state, "values", None) or {}
        return bool((values.get("progress") or {}).get("awaiting_confirm"))
    except Exception:
        return False


def run_case(graph, model, case: dict) -> dict:
    harness = AgentHarness(graph, model=model)
    harness.start_session()
    turns = case.get("turns") or [case]
    outputs: list[str] = []
    errors: list[str] = []
    turn_checks: dict[str, bool] = {}
    intent_seen: list[str] = []
    plan_seen: list[list[str]] = []
    rework_max = 0
    recovery_actions: list[dict] = []
    started = time.time()
    thread = f"eval-{case['id']}"
    cursor = 0

    for index, turn in enumerate(turns, 1):
        try:
            output = harness.run(turn["input"], thread_id=thread)
            proposal = output
            if _awaiting(harness, thread):
                output = harness.run("确认", thread_id=thread)
        except Exception as exc:
            outputs.append("")
            errors.append(str(exc))
            continue
        outputs.append(output)
        events = _events(harness)[cursor:]
        cursor += len(events)

        called = [event["tool"] for event in events if event["type"] == "tool_result"]
        plans = [event["step"] for event in events if event["type"] == "step_start"]
        intent_seen.append(next((event.get("intent_type") for event in events if event["type"] == "intent_result"), ""))
        plan_seen.append(plans)
        for event in events:
            if event["type"] == "evaluation":
                rework_max = max(rework_max, int(event.get("rework") or 0))
            if event["type"] == "recovery":
                recovery_actions.append({"code": event.get("code"), "action": event.get("action")})

        if turn.get("expect_tools"):
            turn_checks[f"t{index}_proposal"] = "【执行计划】" in proposal
            turn_checks[f"t{index}_proposal_format"] = all(
                section in proposal for section in ("【识别结果】", "【未识别】", "【预计产物】")
            )
        turn_checks[f"t{index}_tools_called"] = all(t in called for t in turn.get("expect_tools", []))
        turn_checks[f"t{index}_tools_forbidden"] = not (set(turn.get("forbid_tools", [])) & set(called))
        if turn.get("expect_plan_steps"):
            turn_checks[f"t{index}_plan"] = plans == turn["expect_plan_steps"]
        if turn.get("expect_intent"):
            turn_checks[f"t{index}_intent"] = intent_seen[-1] == turn["expect_intent"]
        if turn.get("expect_recovery"):
            expected = turn["expect_recovery"]
            turn_checks[f"t{index}_recovery"] = any(
                item.get("code") == expected.get("code") and item.get("action") == expected.get("action")
                for item in recovery_actions
            )

    output = outputs[-1] if outputs else ""
    all_events = _events(harness)
    call_keys: list[str] = []
    for event in all_events:
        if event["type"] == "model_response":
            for call in event.get("tool_calls") or []:
                call_keys.append(f"{call.get('name')}::{json.dumps(call.get('args') or {}, sort_keys=True, ensure_ascii=False)}")
    duplicates = sorted({key.split("::", 1)[0] for key in call_keys if call_keys.count(key) > 1})
    names = _project_names(harness)
    forbidden = [name for name in FORBIDDEN_NAMES if name in output.lower()]
    mentioned = set(re.findall(r"[A-Za-z0-9_.\-]{3,}/[A-Za-z0-9_.\-]{2,}", output))

    checks = {
        "no_error": not errors,
        **turn_checks,
        "sections": all(section in output for section in case.get("expect_sections", [])),
        "language": _language_ok(output, case.get("expect_language", "")),
        "no_fabrication": not (
            case.get("expect_no_fabrication") and (forbidden or (mentioned and not names))
        ),
        "no_duplicate_tools": not (case.get("expect_no_duplicate_tools") and duplicates),
        "expect_rework": rework_max == int(case.get("expect_rework", 0)),
    }
    if case.get("expect_intent") and not turn_checks.get("t1_intent"):
        checks["expect_intent"] = intent_seen and intent_seen[0] == case["expect_intent"]
    checks.update(_artifact_checks(harness, case.get("expect_artifacts", {})))
    if case.get("expect_reuse"):
        reuse = case["expect_reuse"]
        checks["reuse"] = True
        if reuse.get("search_json"):
            checks["reuse"] = checks["reuse"] and any(
                event["type"] == "tool_result" and event["tool"] == "search_projects"
                for event in all_events
            )
        if reuse.get("report_md"):
            checks["reuse"] = checks["reuse"] and any(
                (harness.run_dir / "report").glob("*.md")
            )
    return {
        "id": case["id"],
        "passed": all(checks.values()),
        "checks": checks,
        "called_tools": [event["tool"] for event in all_events if event["type"] == "tool_result"],
        "intent": intent_seen,
        "plan_steps": plan_seen,
        "rework": rework_max,
        "recovery_actions": recovery_actions,
        "trust_violations": sum(1 for event in all_events if event["type"] == "trust_violation"),
        "duplicates": duplicates,
        "project_names": sorted(names),
        "forbidden_names": forbidden,
        "output": output,
        "error": "; ".join(errors) or None,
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
        cases = [case for case in cases if case["id"] == args.case]
    if not cases:
        print("没有匹配的用例", file=sys.stderr)
        sys.exit(1)

    use_offline = args.offline or offline_mode.enabled()
    model = get_model(args.model)
    system_prompt = build_system_prompt(profile)
    meta = {
        **prompt_meta(profile),
        "model": args.model or config.AGENT_MODEL,
        "offline": use_offline,
        "baseline": args.baseline,
        "started": time.strftime("%Y-%m-%d %H:%M:%S"),
        "cases": len(cases),
    }

    results_dir = Path("evals/results")
    results_dir.mkdir(exist_ok=True)
    if not _model_reachable():
        meta["blocked"] = "model_unreachable"
        path = results_dir / f"eval-{time.strftime('%Y%m%d-%H%M%S')}-blocked.json"
        path.write_text(json.dumps({"meta": meta, "results": []}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"模型服务不可达（{config.OLLAMA_HOST}）：行为评估已跳过，记录 {path}", file=sys.stderr)
        sys.exit(2)

    graph = build_graph(
        model, REGISTRY, MemorySaver(), system_prompt, profile,
        intent_model=get_intent_model(args.model),
        plan_model=get_plan_model(args.model),
    )
    results = []
    context = offline_mode.offline() if use_offline else _nullcontext()
    with context:
        for case in cases:
            print(f"运行用例 {case['id']} ...", flush=True)
            result = run_case(graph, model, case)
            results.append(result)
            print(f"  {'PASS' if result['passed'] else 'FAIL'} ({result['elapsed_s']}s) 工具: {result['called_tools']}")
            if not result["passed"]:
                failed = [name for name, ok in result["checks"].items() if not ok]
                print(f"  未通过检查项: {failed}，错误: {result['error']}")

    suffix = "-baseline" if args.baseline else ""
    path = results_dir / f"eval-{time.strftime('%Y%m%d-%H%M%S')}{suffix}.json"
    path.write_text(json.dumps({"meta": meta, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    passed = sum(result["passed"] for result in results)
    print(f"\n结果: {passed}/{len(results)} 通过 | prompt {meta['prompt_version']} / {meta['prompt_sha8']} | 报告: {path}")
    sys.exit(0 if passed == len(results) else 1)


class _nullcontext:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


if __name__ == "__main__":
    main()
