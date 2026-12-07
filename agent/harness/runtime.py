"""Agent Harness：驱动六节点图，负责步数、事件、归档、前置探测与兜底。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError

import config
from agent.harness.archive import MessageArchive
from agent.harness.events import EventLog
from agent.prompts import count_chars
from agent.state import DEFAULT_TASK_STATE, STATE_VERSION, initial_state
from tools.perception import env as env_probe

_CONNECT_ERROR_HINTS = (
    "connect", "connection", "refused", "unreachable",
    "timeout", "timed out", "econnrefused", "max retries exceeded",
)

MODEL_UNREACHABLE_ADVICE = (
    "无法连接模型服务（OLLAMA_HOST={host}）：请确认 Ollama 已启动、地址正确、"
    "网络代理可用（可用环境变量 OLLAMA_HOST / AGENT_MODEL 调整）。"
)
EMPTY_ANSWER_ADVICE = (
    "本次运行未产生回答：任务可能在工具调用阶段中断。"
    "建议重试，或缩小任务范围（如减少项目数量、拆分步骤）后重试。"
)


def _looks_like_connect_error(exc: BaseException) -> bool:
    seen = 0
    current = exc
    while current is not None and seen < 5:
        text = f"{type(current).__name__} {current}".lower()
        if any(hint in text for hint in _CONNECT_ERROR_HINTS):
            return True
        current = current.__cause__
        seen += 1
    return False


class AgentHarness:
    def __init__(self, graph, model=None, max_steps: int = config.MAX_STEPS,
                 prompt_meta: dict | None = None):
        self.graph = graph
        self.model = model
        self.max_steps = max_steps
        self.prompt_meta = dict(prompt_meta or {})
        self.run_dir = None
        self.events = None
        self.archive = None
        self.capabilities: dict = {}

    def set_graph(self, graph, prompt_meta: dict | None = None) -> None:
        self.graph = graph
        if prompt_meta is not None:
            self.prompt_meta = dict(prompt_meta)

    def start_session(self, once: bool = False, resume_dir: Path | str | None = None) -> Path:
        if resume_dir:
            self.run_dir = Path(resume_dir)
            for sub in ("temp", "report", "downloads", "archive"):
                (self.run_dir / sub).mkdir(parents=True, exist_ok=True)
        else:
            self.run_dir = config.create_session_dir(once)
        self.events = EventLog(self.run_dir)
        self.archive = MessageArchive(self.run_dir)
        probe = env_probe.preflight(self.run_dir, getattr(self.model, "model", None))
        self.capabilities = probe
        self.events.emit(
            "env_check",
            ollama=probe["checks"]["ollama"],
            chrome=probe["checks"]["chrome"],
            git=probe["checks"]["git"],
            network=probe["checks"]["network"],
            output_dir=probe["checks"]["output_dir"],
            context_length=probe.get("context_length", 0),
            ok=probe.get("ok", False),
            detail=probe.get("blocked", ""),
        )
        return self.run_dir

    def new_session(self, once: bool = False) -> Path:
        return self.start_session(once)

    def run(self, user_input: str, thread_id: str = "default") -> str:
        if self.run_dir is None or self.events is None:
            self.start_session()
        run_config = {
            "configurable": {
                "thread_id": thread_id,
                "run_dir": str(self.run_dir),
                "events": self.events,
                "model": self.model,
            },
            "recursion_limit": self.max_steps,
        }
        self.events.emit(
            "run_start",
            thread_id=thread_id,
            input=user_input,
            state_version=STATE_VERSION,
            capabilities={key: bool(value.get("ok")) for key, value in (self.capabilities.get("checks") or {}).items()},
            **self.prompt_meta,
        )
        self.archive.append(HumanMessage(content=user_input), "user")
        final = ""
        turn = 0
        pressure_logged = False
        done_seen: set[int] = set()
        existing = {}
        try:
            existing = (getattr(self.graph.get_state(run_config), "values", None) or {})
        except Exception:
            existing = {}
        seed = {"messages": [HumanMessage(content=user_input)]}
        if not existing.get("messages"):
            seed = {**initial_state(user_input), **seed}
        else:
            # 新一轮任务：保留产物以便复用，但预算与评价必须从零开始，避免跨轮累计。
            seed["progress"] = dict(DEFAULT_TASK_STATE["progress"])
            seed["evaluation"] = dict(DEFAULT_TASK_STATE["evaluation"])
            seed["attempts"] = dict(DEFAULT_TASK_STATE["attempts"])
            seed["plan"] = []
        try:
            for update in self.graph.stream(
                seed,
                run_config,
                stream_mode="updates",
            ):
                turn += 1
                for node, payload in update.items():
                    for message in (payload or {}).get("messages", []):
                        self._log_message(node, message)
                        if node == "respond" and isinstance(message, AIMessage):
                            final = str(message.content)
                    for step in (payload or {}).get("plan", []) or []:
                        if step.get("status") == "done" and step.get("idx") not in done_seen:
                            done_seen.add(step.get("idx"))
                            self.archive.append_event(
                                "step", str(step.get("step")),
                                {"idx": step.get("idx"), "tool": step.get("tool")},
                            )
                if not pressure_logged:
                    chars = self._context_chars(run_config)
                    limit = config.AGENT_CONTEXT_WARN_CHARS
                    if limit > 0 and chars > limit:
                        self.events.emit("context_pressure", messages_chars=chars, limit=limit, turn=turn)
                        pressure_logged = True
        except GraphRecursionError:
            final = f"已达到最大步数限制（{self.max_steps}），任务中止。请缩小任务范围后重试。"
            self.events.emit("error", error="recursion_limit", max_steps=self.max_steps)
        except Exception as exc:
            self.events.emit("error", error=str(exc))
            if _looks_like_connect_error(exc):
                final = MODEL_UNREACHABLE_ADVICE.format(host=config.OLLAMA_HOST)
                self.events.emit("error", error="model_unreachable", detail=str(exc)[:300])
            else:
                raise

        if not final.strip():
            final = EMPTY_ANSWER_ADVICE
            self.events.emit("error", error="empty_answer")

        limit = config.ANSWER_MAX_CHARS
        if limit > 0 and count_chars(final) > limit:
            self.events.emit("answer_over_limit", chars=count_chars(final), limit=limit)

        self.archive.append(AIMessage(content=final), "summary")
        self.events.emit("run_end", output=final, status="ok")
        return final

    def _context_chars(self, run_config: dict) -> int:
        try:
            state = self.graph.get_state(run_config)
            messages = (getattr(state, "values", None) or {}).get("messages", [])
        except Exception:
            return 0
        return sum(len(str(getattr(message, "content", ""))) for message in messages)

    def _log_message(self, node: str, msg) -> None:
        if isinstance(msg, AIMessage):
            self.archive.append(msg, "model", {"node": node, "tool_calls": bool(msg.tool_calls)})
        elif isinstance(msg, ToolMessage):
            self.events.emit(
                "tool_result", node=node, tool=msg.name,
                status=getattr(msg, "status", "success"), content=str(msg.content)[:2000],
            )
            self.archive.append(msg, "tool_result", {"node": node, "tool": msg.name})
