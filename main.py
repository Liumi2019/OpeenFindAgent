"""OpenFindAgent CLI 入口。"""

import argparse
import hashlib
import sys
import uuid

import config  # 须早于第三方库：config 导入时统一初始化代理环境

from langgraph.checkpoint.sqlite import SqliteSaver

from agent.graph import build_graph
from agent.harness.runtime import AgentHarness
from agent.model import get_model
from agent.prompts import AgentMdError, build_system_prompt, count_chars, load_agent_md
from tools.github_tools import ALL_TOOLS


def _prompt_from_agent_md(use_agent_md: bool) -> tuple[str, dict]:
    """返回 (system_prompt, 事件元信息)；AGENT.md 不合规时抛 AgentMdError。

    meta 含完整 system_prompt 的 sha8（prompt_sha8），随 run_start 事件入日志，
    用于 evals 归因与问题定位。
    """
    if not use_agent_md:
        prompt = build_system_prompt()
        meta = {
            "agent_md_loaded": False,
            "agent_md_chars": 0,
            "agent_md_sha8": "",
            "agent_md_path": "",
            "prompt_sha8": hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:8],
        }
        return prompt, meta
    info = load_agent_md()
    prompt = build_system_prompt(info.text if info.loaded else "")
    meta = {
        "agent_md_loaded": info.loaded,
        "agent_md_chars": info.chars,
        "agent_md_sha8": info.sha8,
        "agent_md_path": str(info.path) if info.loaded else "",
        "prompt_sha8": hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:8],
    }
    return prompt, meta


def _print_prompt_status(prompt: str, meta: dict) -> None:
    if meta.get("agent_md_loaded"):
        print(
            "系统提示词: 内置核心 + AGENT.md"
            f"（{meta['agent_md_chars']} 字，sha256:{meta['agent_md_sha8']}）"
        )
    else:
        print(f"系统提示词: 内置核心（共 {len(prompt)} 字符，未加载 AGENT.md）")


def _fallback_prompt(message: str, once: bool) -> tuple[str, dict]:
    """AGENT.md 不合规时降级为内置核心；--once 模式直接失败退出。"""
    print(f"AGENT.md 校验失败: {message}", file=sys.stderr)
    if once:
        sys.exit(1)
    print(
        "本次使用内置核心提示词继续；修正 AGENT.md 后执行 /new 开启新会话（或重启进程）重新加载。",
        file=sys.stderr,
    )
    return _prompt_from_agent_md(use_agent_md=False)


def _print_answer(answer: str, interactive: bool) -> None:
    """输出最终回答；超过配置上限时按 V5 策略处理（不截断）。

    交互模式：向用户确认是否输出全文；--once 非交互模式：直接输出并附提示行。
    全文无论是否输出都已记入事件日志（answer_over_limit / run_end 事件）。
    """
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
            print(f"{note}")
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
        "--no-agent-md",
        action="store_true",
        help="不加载项目根的 AGENT.md，仅使用内置核心提示词（便于复现与排查）",
    )
    args = parser.parse_args()

    use_agent_md = not args.no_agent_md
    try:
        system_prompt, prompt_meta = _prompt_from_agent_md(use_agent_md)
    except AgentMdError as exc:
        system_prompt, prompt_meta = _fallback_prompt(str(exc), once=bool(args.once))

    config.OUTPUT_DIR.mkdir(exist_ok=True)
    model = get_model(args.model)
    with SqliteSaver.from_conn_string(str(config.CHECKPOINT_DB)) as saver:
        graph = build_graph(model, ALL_TOOLS, saver, system_prompt)
        harness = AgentHarness(graph, prompt_meta=prompt_meta)
        thread_id = args.thread or "cli"

        if args.once:
            output_dir = harness.start_session(once=True)
            _print_answer(harness.run(args.once, thread_id), interactive=False)
            print(f"输出目录: {output_dir}")
            return

        output_dir = harness.start_session()
        print(f"OpenFindAgent | 模型: {model.model} | 线程: {thread_id}")
        print(f"输出目录: {output_dir}")
        _print_prompt_status(system_prompt, prompt_meta)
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
                # V5：新会话重新读取 AGENT.md（修改用户提示词须 /new 或重启进程生效）。
                try:
                    system_prompt, prompt_meta = _prompt_from_agent_md(use_agent_md)
                except AgentMdError as exc:
                    system_prompt, prompt_meta = _fallback_prompt(str(exc), once=False)
                harness.set_graph(
                    build_graph(model, ALL_TOOLS, saver, system_prompt), prompt_meta
                )
                thread_id = uuid.uuid4().hex[:8]
                output_dir = harness.new_session()
                print(f"新会话线程: {thread_id}")
                print(f"输出目录: {output_dir}")
                _print_prompt_status(system_prompt, prompt_meta)
                continue
            if user_input.startswith("/prompt"):
                action = user_input.split(maxsplit=1)[1].strip() if " " in user_input else ""
                if action == "show":
                    _print_prompt_status(system_prompt, prompt_meta)
                    print("-" * 40)
                    print(system_prompt)
                    print("-" * 40)
                else:
                    print("用法: /prompt show（AGENT.md 修改后经 /new 或重启进程生效，不再支持热加载）")
                continue
            print("助手: ", end="", flush=True)
            try:
                _print_answer(harness.run(user_input, thread_id), interactive=True)
            except Exception as exc:
                print(f"\n运行失败: {exc}", file=sys.stderr)


if __name__ == "__main__":
    main()
