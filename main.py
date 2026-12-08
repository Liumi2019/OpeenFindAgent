"""OpenFindAgent CLI 入口。"""

import argparse
import sys
import uuid

import config  # 须早于第三方库：config 导入时统一初始化代理环境

from langgraph.checkpoint.sqlite import SqliteSaver

from agent.graph import build_graph
from agent.harness.runtime import AgentHarness
from agent.model import TracedModel, get_intent_model, get_model, get_plan_model
from agent.prompts import build_system_prompt, count_chars, prompt_meta
from agent.rules import AgentMdError, load_rules
from domains.github_finder import profile
from tools.bootstrap import REGISTRY


def _prompt_from_agent_md(use_agent_md: bool) -> tuple[str, dict, str]:
    try:
        rules, info = load_rules(use_agent_md)
    except AgentMdError:
        raise
    prompt = build_system_prompt(profile, rules)
    meta = {
        "agent_md_loaded": info.loaded,
        "agent_md_chars": info.chars,
        "agent_md_sha8": info.sha8,
        "agent_md_path": str(info.path) if info.loaded else "",
        **prompt_meta(profile, rules),
    }
    rules_text = "\n".join(str(rule) for rule in rules if str(rule).strip())
    return str(prompt), meta, rules_text


def _rules_meta(meta: dict) -> dict:
    return {
        "path": meta.get("agent_md_path", ""),
        "sha8": meta.get("agent_md_sha8", ""),
        "chars": meta.get("agent_md_chars", 0),
        "loaded": bool(meta.get("agent_md_loaded")),
    }


def _print_prompt_status(prompt: str, meta: dict) -> None:
    print(
        f"系统提示词: L0 内核 + L1 领域"
        f"（sha256:{meta.get('prompt_sha8', '')}，kernel:{meta.get('kernel_sha8', '')}，"
        f"domain:{meta.get('domain_sha8', '')}）"
    )
    if meta.get("agent_md_loaded"):
        print(f"AGENT.md: {meta['agent_md_chars']} 字（sha256:{meta['agent_md_sha8']}）")
    else:
        print("AGENT.md: 未加载")


def _fallback_prompt(message: str, once: bool) -> tuple[str, dict, str]:
    print(f"AGENT.md 校验失败: {message}", file=sys.stderr)
    if once:
        sys.exit(1)
    print(
        "本次使用内置提示词继续；修正 AGENT.md 后执行 /new 开启新会话（或重启进程）重新加载。",
        file=sys.stderr,
    )
    return _prompt_from_agent_md(use_agent_md=False)


def _pending_run_dir(graph, thread_id: str):
    """单次模式确认时沿用提案所在目录，避免预计产物与实际写入目录不一致。"""
    try:
        state = graph.get_state({"configurable": {"thread_id": thread_id}})
        values = getattr(state, "values", None) or {}
        proposal = (values.get("artifacts") or {}).get("proposal") or {}
        if proposal.get("active") and proposal.get("run_dir"):
            return proposal["run_dir"]
    except Exception:
        return None
    return None


def _print_answer(answer: str, interactive: bool) -> None:
    limit = config.ANSWER_MAX_CHARS
    if limit > 0 and count_chars(answer) > limit:
        note = f"[本次回答约 {count_chars(answer)} 字，超过配置上限 {limit} 字]"
        if interactive:
            print(f"{note} 是否输出全文？(y=输出 / 其他=放弃，全文已记录在事件日志) ", end="", flush=True)
            choice = input().strip().lower()
            if choice in ("y", "yes", "是"):
                print(answer)
            else:
                print("已跳过输出；事件日志中保留全文。")
        else:
            print(note)
            print(answer)
        return
    print(answer)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="OpenFindAgent：GitHub 开源项目查找 Agent")
    parser.add_argument("--once", metavar="PROMPT", help="单次执行后退出（非交互模式）")
    parser.add_argument("--model", help=f"模型名（默认 {config.AGENT_MODEL}，可用 AGENT_MODEL 环境变量设置）")
    parser.add_argument("--thread", help="会话线程 ID（默认 cli；相同 ID 共享对话记忆）")
    parser.add_argument(
        "--no-agent-md", action="store_true",
        help="不加载项目根的 AGENT.md，仅使用内置提示词（便于复现与排查）",
    )
    args = parser.parse_args()

    use_agent_md = not args.no_agent_md
    try:
        system_prompt, prompt_meta_info, rules_text = _prompt_from_agent_md(use_agent_md)
    except AgentMdError as exc:
        system_prompt, prompt_meta_info, rules_text = _fallback_prompt(str(exc), once=bool(args.once))

    config.OUTPUT_DIR.mkdir(exist_ok=True)
    # 用途标签用于 LLM 视图分节标题；工具链的归纳调用单独标记为 analyze。
    model = TracedModel(get_model(args.model), "act")
    intent_model = TracedModel(get_intent_model(args.model), "intent")
    plan_model = TracedModel(get_plan_model(args.model), "plan")
    tool_model = TracedModel(get_model(args.model), "analyze")
    with SqliteSaver.from_conn_string(str(config.CHECKPOINT_DB)) as saver:
        graph = build_graph(model, REGISTRY, saver, system_prompt, profile, intent_model=intent_model, plan_model=plan_model)
        harness = AgentHarness(
            graph, model=model, prompt_meta=prompt_meta_info, tool_model=tool_model,
            rules_text=rules_text, rules_meta=_rules_meta(prompt_meta_info),
        )
        thread_id = args.thread or "cli"

        if args.once:
            output_dir = harness.start_session(once=True, resume_dir=_pending_run_dir(graph, thread_id))
            print(harness.run(args.once, thread_id))
            print(f"输出目录: {output_dir}")
            return

        output_dir = harness.start_session()
        print(f"OpenFindAgent | 模型: {model.model} | 线程: {thread_id}")
        print(f"输出目录: {output_dir}")
        _print_prompt_status(system_prompt, prompt_meta_info)
        print(
            "输入 /exit 退出，/new 开启新会话（并重新加载 AGENT.md），/prompt show 查看提示词。"
            "修改 AGENT.md 后需 /new 或重启进程才生效。"
        )

        while True:
            try:
                user_input = input("\n你: ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not user_input:
                continue
            if user_input == "/exit":
                break
            if user_input == "/new":
                try:
                    system_prompt, prompt_meta_info, rules_text = _prompt_from_agent_md(use_agent_md)
                except AgentMdError as exc:
                    system_prompt, prompt_meta_info, rules_text = _fallback_prompt(str(exc), once=False)
                harness.set_graph(
                    build_graph(model, REGISTRY, saver, system_prompt, profile, intent_model=intent_model, plan_model=plan_model),
                    prompt_meta_info,
                )
                harness.set_rules(rules_text, _rules_meta(prompt_meta_info))
                thread_id = uuid.uuid4().hex[:8]
                output_dir = harness.new_session()
                print(f"新会话线程: {thread_id}")
                print(f"输出目录: {output_dir}")
                _print_prompt_status(system_prompt, prompt_meta_info)
                continue
            if user_input.startswith("/prompt"):
                action = user_input.split(maxsplit=1)[1].strip() if " " in user_input else ""
                if action == "show":
                    _print_prompt_status(system_prompt, prompt_meta_info)
                    print("-" * 40)
                    print(system_prompt)
                    print("-" * 40)
                else:
                    print("用法: /prompt show（AGENT.md 修改后经 /new 或重启进程生效）")
                continue
            print("助手: ", end="", flush=True)
            try:
                _print_answer(harness.run(user_input, thread_id), interactive=True)
            except Exception as exc:
                print(f"\n运行失败: {exc}", file=sys.stderr)


if __name__ == "__main__":
    main()
