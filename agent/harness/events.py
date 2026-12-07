"""结构化事件日志：追加写入当次对话目录的 temp/events.jsonl。"""

import json
import time
from pathlib import Path


class EventLog:
    def __init__(self, run_dir: Path):
        self.run_id = run_dir.name
        self.path = run_dir / "temp" / "events.jsonl"

    def emit(self, event_type: str, **payload) -> None:
        # type/ts/run_id 是保留键，payload 不得覆盖（例如意图事件也带 type 字段）。
        event = {"ts": time.time(), "run_id": self.run_id, **payload, "type": event_type}
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")