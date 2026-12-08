"""全量历史归档：append-only JSONL，唯一真相源；用户视图按轮追加。

- `messages.jsonl`：只追加，永不改写（唯一真相源）。
- `user_view.md`：由当轮记录筛选后渲染，**只追加当轮块**，历史块不再改。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

# 全量历史允许的全部 kind（顺序即登记顺序，测试按集合比较）。
HISTORY_KINDS = (
    "system", "rules", "tool_registry", "task", "user", "confirm",
    "model", "reasoning", "tool_call", "tool_result", "step", "summary", "error",
)
# 用户视图白名单：用户对话、用户确认、模型回答、工具执行结果、执行步骤、最终总结。
USER_VIEW_KINDS = ("user", "confirm", "model", "tool_result", "step", "summary")
USER_VIEW_EXCLUDED = tuple(kind for kind in HISTORY_KINDS if kind not in USER_VIEW_KINDS)

_ROLE_BY_KIND = {
    "user": "user",
    "confirm": "user",
    "model": "assistant",
    "summary": "assistant",
    "tool_call": "tool",
    "tool_result": "tool",
}

_DECISION_TEXT = {"confirm": "确认", "revise": "修改", "cancel": "取消"}
_STATUS_TEXT = {
    "success": "完成",
    "partial": "部分完成",
    "plan": "待确认",
    "failed": "失败",
}

_HEADER = re.compile(r"^──\s*第\s*(\d+)\s*轮")


class MessageArchive:
    def __init__(self, run_dir: Path, events=None):
        self.dir = Path(run_dir) / "archive"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "messages.jsonl"
        self.user_view_path = self.dir / "user_view.md"
        self.events = events
        self._seq = self._count_records()

    # ---- 写入（只追加） ----

    def append(self, message, kind: str, meta: dict | None = None, turn: int | None = None) -> dict:
        return self.append_text(kind, str(getattr(message, "content", message)), meta, turn)

    def append_text(self, kind: str, content, meta: dict | None = None,
                    turn: int | None = None) -> dict:
        record = self._record(kind, content, meta, turn)
        self._write(self.path, json.dumps(record, ensure_ascii=False) + "\n")
        return record

    def append_event(self, kind: str, content, meta: dict | None = None,
                     turn: int | None = None) -> dict:
        """兼容旧调用点（纯文本条目）。"""
        return self.append_text(kind, content, meta, turn)

    def append_user_view(self, turn: int, closing: str = "") -> str | None:
        """把当轮记录渲染成一块追加；已写轮次不重复，也不改写既有块。"""
        records = self.range(turn)
        if not records:
            return None
        written = self.user_view_turns()
        if int(turn) in written:
            return None
        if written and int(turn) != max(written) + 1:
            self._notify("user_view_gap", turn=int(turn), last=max(written))
            return None
        text = self.render_user_block(records, turn, closing)
        self._write(self.user_view_path, text)
        return text

    # ---- 读取 ----

    def replay(self) -> list[dict]:
        if not self.path.exists():
            return []
        records = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                records.append(json.loads(line))
        return records

    def range(self, turn: int) -> list[dict]:
        return [
            record for record in self.replay()
            if int((record.get("meta") or {}).get("turn") or 0) == int(turn)
        ]

    def user_view(self) -> list[dict]:
        return [
            record for record in self.replay()
            if record.get("kind") in USER_VIEW_KINDS and not _is_internal(record)
        ]

    def user_view_turns(self) -> list[int]:
        if not self.user_view_path.exists():
            return []
        turns = []
        for line in self.user_view_path.read_text(encoding="utf-8").splitlines():
            match = _HEADER.match(line.strip())
            if match:
                turns.append(int(match.group(1)))
        return turns

    # ---- 渲染 ----

    def render_user_block(self, records: list[dict], turn: int, closing: str = "") -> str:
        stamp = str(records[0].get("ts") or "").replace("T", " ")[:16]
        lines = [f"── 第 {int(turn)} 轮 · {stamp} ──", ""]
        steps = [str(record.get("content") or "") for record in records if record.get("kind") == "step"]
        confirmed_steps = ""
        previous = ""
        for record in records:
            kind = record.get("kind")
            content = str(record.get("content") or "").strip()
            if not content or _is_internal(record):
                continue
            if kind in ("model", "summary"):
                if content == previous:
                    continue
                previous = content
                lines.append(f"助手：{content}")
            elif kind == "user":
                lines.append(f"你：{content}")
            elif kind == "confirm":
                meta = record.get("meta") or {}
                decision = _DECISION_TEXT.get(str(meta.get("decision") or ""), str(meta.get("decision") or ""))
                names = [str(item) for item in (meta.get("steps") or []) if item]
                confirmed_steps = " → ".join(names)
                lines.append(f"你（确认）：{decision}" + (f"；步骤：{confirmed_steps}" if confirmed_steps else ""))
            elif kind == "tool_result":
                lines.append("工具：" + _tool_line(record))
        if steps and not confirmed_steps:
            ordered: list[str] = []
            for name in steps:
                if name not in ordered:
                    ordered.append(name)
            lines.append("步骤：" + " → ".join(ordered))
        if closing:
            lines.append(f"（本轮中止：{closing}）")
        return "\n".join(lines).rstrip() + "\n\n"

    # ---- 内部 ----

    def _record(self, kind: str, content, meta: dict | None, turn: int | None) -> dict:
        payload = dict(meta or {})
        if turn is not None:
            payload["turn"] = int(turn)
        return {
            "seq": self._next_seq(),
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "role": _ROLE_BY_KIND.get(kind, "system"),
            "kind": kind,
            "content": str(content),
            "meta": payload,
        }

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _count_records(self) -> int:
        if not self.path.exists():
            return 0
        try:
            return len(self.path.read_text(encoding="utf-8").splitlines())
        except OSError:
            return 0

    def _write(self, path: Path, text: str) -> None:
        try:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(text)
        except OSError as exc:
            self._notify("archive_write_failed", path=str(path), error=f"{type(exc).__name__}: {exc}")
            raise

    def _notify(self, event_type: str, **payload) -> None:
        if self.events is None:
            return
        try:
            self.events.emit(event_type, **payload)
        except Exception:
            pass


def _tool_line(record: dict) -> str:
    meta = record.get("meta") or {}
    tool = str(meta.get("tool") or "工具")
    data = _loads(record.get("content"))
    raw_status = str(data.get("status") or meta.get("status") or "unknown")
    status = _STATUS_TEXT.get(raw_status, raw_status)
    facts = data.get("facts") if isinstance(data.get("facts"), dict) else {}
    bits: list[str] = []
    count = facts.get("count")
    if isinstance(count, int):
        bits.append(f"{count} 项")
    failed = facts.get("failed")
    if isinstance(failed, list) and failed:
        bits.append(f"{len(failed)} 项失败")
    path = str(data.get("output_file") or "")
    if path:
        bits.append("产物 " + Path(path).name)
    return f"{tool} {status}" + (f"，{'，'.join(bits)}" if bits else "")


def _is_internal(record: dict) -> bool:
    """内部 LLM 调用（意图分类、计划 JSON、act 决策）不进用户视图。"""
    return bool((record.get("meta") or {}).get("internal"))


def _loads(raw) -> dict:
    try:
        data = json.loads(str(raw))
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
