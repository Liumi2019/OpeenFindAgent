"""LLM 视图：按用户对话轮次分组，每次模型调用一节，完整记录实际发送的消息。

- 文件名：`output/<会话>/archive/llm_view.md`，只追加。
- 结构：`## 第 N 次对话`（N = 用户轮次）→ `### N.M · 用途`（M = 轮内第 M 次模型调用）。
- 每节四段：系统提示词 / 工具注册信息 / 历史对话 / 后缀信息；全文不截断。
- 默认关闭（`config.LLM_VIEW_PERSIST`）；关闭时不建文件、不拼接文本。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

LABEL_SYSTEM = "【系统提示词】"
LABEL_TOOLS = "【工具注册信息】"
LABEL_HISTORY = "【历史对话】"
LABEL_SUFFIX = "【后缀信息】"

_HEADING = re.compile(r"^##\s*第\s*(\d+)\s*次对话")


class LLMViewWriter:
    def __init__(self, run_dir: Path, enabled: bool = True, events=None):
        self.path = Path(run_dir) / "archive" / "llm_view.md"
        self.enabled = bool(enabled)
        self.events = events
        self._last_turn = self._existing_turn()

    def record(self, turn: int, call: int, purpose: str, messages, tools=None) -> str | None:
        """写入一次调用的完整请求；关闭时直接返回，不做任何拼接。"""
        if not self.enabled:
            return None
        heading = int(turn) != self._last_turn
        text = self.render(int(turn), int(call), purpose, messages, tools, heading)
        try:
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(text)
        except OSError as exc:
            self._notify("archive_write_failed", path=str(self.path), error=f"{type(exc).__name__}: {exc}")
            raise
        self._last_turn = int(turn)
        return text

    def render(self, turn: int, call: int, purpose: str, messages, tools=None,
               heading: bool = True) -> str:
        messages = list(messages or [])
        tools = list(tools or [])
        lines: list[str] = []
        if heading:
            lines += [f"## 第 {turn} 次对话", ""]
        lines += [
            f"### {turn}.{call} · {purpose}",
            "",
            f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}；"
            f"消息：{len(messages)} 条；字符：{_chars(messages)}；工具：{len(tools)} 个",
            "",
            "发送顺序：" + (" → ".join(_label(message) for message in messages) or "无"),
            "",
        ]

        system_items: list[tuple[int, object]] = []
        suffix_items: list[tuple[int, object]] = []
        history_items: list[tuple[int, object]] = []
        for position, message in enumerate(messages):
            if kind_of(message) == "task":
                suffix_items.append((position, message))
            elif getattr(message, "type", "") == "system":
                system_items.append((position, message))
            else:
                history_items.append((position, message))

        lines += [LABEL_SYSTEM]
        if system_items:
            for position, message in system_items:
                lines += [f"[{position}] 来源：{source_of(message)}", content_of(message), ""]
        else:
            lines += ["无", ""]

        lines += [LABEL_TOOLS]
        if tools:
            for tool in tools:
                lines += [_tool_entry(tool), ""]
        else:
            lines += ["无", ""]

        lines += [LABEL_HISTORY]
        if history_items:
            for position, message in history_items:
                lines += _history_entry(position, message)
        else:
            lines += ["无", ""]

        lines += [LABEL_SUFFIX]
        if suffix_items:
            for position, message in suffix_items:
                lines += [f"[{position}] 任务上下文：", content_of(message), ""]
        else:
            lines += ["无", ""]

        return "\n".join(lines).rstrip() + "\n\n"

    # ---- 内部 ----

    def _existing_turn(self) -> int:
        if not self.path.exists():
            return 0
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError:
            return 0
        turns = []
        for line in text.splitlines():
            match = _HEADING.match(line)
            if match:
                turns.append(int(match.group(1)))
        return max(turns, default=0)

    def _notify(self, event_type: str, **payload) -> None:
        if self.events is None:
            return
        try:
            self.events.emit(event_type, **payload)
        except Exception:
            pass


def kind_of(message) -> str:
    return str((getattr(message, "additional_kwargs", {}) or {}).get("kind") or "")


def source_of(message) -> str:
    kwargs = getattr(message, "additional_kwargs", {}) or {}
    return str(kwargs.get("source") or "static")


def content_of(message) -> str:
    content = getattr(message, "content", message)
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts)
    return str(content)


def _label(message) -> str:
    if kind_of(message) == "task":
        return "task"
    return {"system": "system", "human": "user", "ai": "assistant", "tool": "tool"}.get(
        str(getattr(message, "type", "")), "other"
    )


def _chars(messages) -> int:
    return sum(len(content_of(message)) for message in messages)


def _history_entry(position: int, message) -> list[str]:
    lines = [f"[{position}] {_label(message)}：", content_of(message)]
    for call in getattr(message, "tool_calls", None) or []:
        args = json.dumps(call.get("args") or {}, ensure_ascii=False)
        lines.append(f"工具调用：{call.get('name')}({args})")
    lines.append("")
    return lines


def _tool_entry(tool) -> str:
    name = str(getattr(tool, "name", "") or "")
    args = list((getattr(tool, "args", {}) or {}))
    description = " ".join(str(getattr(tool, "description", "") or "").split())
    return f"- {name}：{description or '（无描述）'}\n  参数：{'、'.join(args) or '无'}"
