"""LLM 调用追踪：把每次请求/响应同时写进全量历史与 LLM 视图。

全量历史侧的记录都带 `meta.turn`（用户轮次）与 `meta.call`（轮内第 M 次模型调用），
并紧贴在对应调用前后落盘，因此「哪一轮、哪个节点、用了哪份提示词」可直接追踪。
"""

from __future__ import annotations

import hashlib

from agent.harness.llm_view import content_of, kind_of, source_of


class TraceSink:
    def __init__(self, archive=None, view=None, rules_text: str = "", rules_meta: dict | None = None):
        self.archive = archive
        self.view = view
        self.rules_text = rules_text or ""
        self.rules_meta = dict(rules_meta or {})
        self.turn = 0
        self.call = 0
        self._rules_written = False
        self._prompts_written: set[tuple] = set()
        self._response_keys: set[tuple] = set()

    def begin_turn(self, turn: int) -> None:
        self.turn = int(turn)
        self.call = 0

    def record_request(self, purpose: str, messages, tools=None) -> None:
        if self.archive is None:
            return
        self.call += 1
        self._write_rules(purpose)
        for message in messages or []:
            if kind_of(message) == "task":
                self._append("task", content_of(message), purpose)
            elif getattr(message, "type", "") == "system":
                self._write_system(purpose, message)
        self._write_tools(purpose, tools)
        if self.view is not None:
            self.view.record(self.turn, self.call, purpose, messages, tools)

    def record_response(self, purpose: str, reply) -> None:
        if self.archive is None or reply is None:
            return
        self._response_keys.add((self.turn, self.call))
        reasoning = (getattr(reply, "additional_kwargs", {}) or {}).get("reasoning_content")
        if reasoning:
            self._append("reasoning", str(reasoning), purpose)
        self.archive.append(
            reply, "model",
            {
                "node": purpose,
                "purpose": purpose,
                "call": self.call,
                "internal": True,
                "tool_calls": bool(getattr(reply, "tool_calls", None)),
            },
            turn=self.turn,
        )

    def response_recorded(self) -> bool:
        """当前调用的响应是否已由本 sink 落盘（否则由 harness 从状态消息兜底记录）。"""
        return (self.turn, self.call) in self._response_keys

    # ---- 内部 ----

    def _append(self, kind: str, content, purpose: str) -> None:
        self.archive.append_text(
            kind, content,
            {"node": purpose, "purpose": purpose, "call": self.call},
            turn=self.turn,
        )

    def _write_rules(self, purpose: str) -> None:
        if self._rules_written or not self.rules_text:
            return
        self._rules_written = True
        meta = {"source": "AGENT.md", **self.rules_meta}
        self.archive.append_text(
            "rules", self.rules_text,
            {"node": purpose, "purpose": purpose, "call": self.call, **meta},
            turn=self.turn,
        )

    def _write_system(self, purpose: str, message) -> None:
        text = content_of(message)
        if not text.strip():
            return
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        key = (self.turn, purpose, digest)
        if key in self._prompts_written:
            return
        self._prompts_written.add(key)
        self.archive.append_text(
            "system", text,
            {"node": purpose, "purpose": purpose, "call": self.call, "source": source_of(message)},
            turn=self.turn,
        )

    def _write_tools(self, purpose: str, tools) -> None:
        tools = list(tools or [])
        if not tools:
            return
        lines = []
        for tool in tools:
            name = str(getattr(tool, "name", "") or "")
            args = list((getattr(tool, "args", {}) or {}))
            description = " ".join(str(getattr(tool, "description", "") or "").split())
            lines.append(f"- {name}：{description or '（无描述）'}；参数：{'、'.join(args) or '无'}")
        self._append("tool_registry", "\n".join(lines), purpose)
