"""节点公用：事件发射与消息小工具。"""

from __future__ import annotations


def emit(config, event_type: str, **payload) -> None:
    events = (config or {}).get("configurable", {}).get("events")
    if events is not None:
        try:
            events.emit(event_type, **payload)
        except Exception:
            pass


def last_human_text(messages) -> str:
    for message in reversed(messages or []):
        if getattr(message, "type", "") == "human":
            return str(getattr(message, "content", ""))
    return ""
