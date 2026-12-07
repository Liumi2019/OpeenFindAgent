"""全量历史归档：append-only JSONL，唯一真相源；用户视图由筛选得到。"""

from __future__ import annotations

import json
import time
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage


class MessageArchive:
    def __init__(self, run_dir: Path):
        self.path = Path(run_dir) / "archive" / "messages.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, message, kind: str, meta: dict | None = None) -> None:
        record = {
            "seq": self._next_seq(),
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "role": _role(message),
            "kind": kind,
            "content": str(getattr(message, "content", message)),
            "meta": dict(meta or {}),
        }
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def append_event(self, kind: str, content: str, meta: dict | None = None) -> None:
        record = {
            "seq": self._next_seq(),
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "role": "system",
            "kind": kind,
            "content": content,
            "meta": dict(meta or {}),
        }
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def replay(self) -> list[dict]:
        if not self.path.exists():
            return []
        records = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                records.append(json.loads(line))
        return records

    def range(self, turn: int) -> list[dict]:
        return [record for record in self.replay() if record.get("meta", {}).get("turn") == turn]

    def user_view(self) -> list[dict]:
        return [
            record for record in self.replay()
            if record.get("kind") in ("user", "step", "summary")
        ]

    def _next_seq(self) -> int:
        if not self.path.exists():
            return 1
        try:
            return len(self.path.read_text(encoding="utf-8").splitlines()) + 1
        except OSError:
            return 1


def _role(message) -> str:
    if isinstance(message, HumanMessage):
        return "user"
    if isinstance(message, AIMessage):
        return "assistant"
    if isinstance(message, ToolMessage):
        return "tool"
    return "system"
