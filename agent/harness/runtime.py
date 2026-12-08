"""Agent Harness：驱动六节点图，负责步数、事件、归档、前置探测与兜底。"""

from __future__ import annotations

import json
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError

import config
from agent import model as model_layer
from agent.harness.archive import MessageArchive
from agent.harness.events import EventLog
from agent.harness.llm_view import LLMViewWriter
from agent.harness.trace import TraceSink
from agent.prompts import count_chars
from agent.state import DEFAULT_TASK_STATE, STATE_VERSION, initial_state
from tools.perception import env as env_probe

_CONNECT_ERROR_HINTS = (
    "connect", "connection", "refused", "unreachable",
    "timeout", "timed out", "econnrefused", "max retries exceeded",
)

_CONFIRM_DECISIONS = ("confirm", "revise", "cancel")
_TERMINAL_STEP_STATUS = ("done", "failed", "skipped")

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
                 prompt_meta: dict | None = None, tool_model=None,
                 rules_text: str = "", rules_meta: dict | None = None):
        self.graph = graph
        self.model = model
        self.max_steps = max_steps
        self.prompt_meta = dict(prompt_meta or {})
        self.tool_model = tool_model or model
        self.rules_text = rules_text
        self.rules_meta = dict(rules_meta or {})
        self.run_dir = None
        self.events = None
        self.archive = None
        self.llm_view = None
        self.trace = None
        self.capabilities: dict = {}
        self._turn = 0

    def set_graph(self, graph, prompt_meta: dict | None = None) -> None:
        self.graph = graph
        if prompt_meta is not None:
            self.prompt_meta = dict(prompt_meta)

    def set_rules(self, rules_text: str, rules_meta: dict | None = None) -> None:
        """切换会话（/new）时更新 AGENT.md 规则；新会话目录会重新落盘。"""
        self.rules_text = rules_text or ""
        self.rules_meta = dict(rules_meta or {})

    def start_session(self, once: bool = False, resume_dir: Path | str | None = None) -> Path:
        if resume_dir:
            self.run_dir = Path(resume_dir)
            for sub in ("temp", "report", "downloads", "archive"):
                (self.run_dir / sub).mkdir(parents=True, exist_ok=True)
        else:
            self.run_dir = config.create_session_dir(once)
        self.events = EventLog(self.run_dir)
        self.archive = MessageArchive(self.run_dir, events=self.events)
        self.llm_view = LLMViewWriter(
            self.run_dir, enabled=config.LLM_VIEW_PERSIST, events=self.events
        )
        self.trace = TraceSink(self.archive, self.llm_view, self.rules_text, self.rules_meta)
        self._turn = self._existing_turns()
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
        self._turn += 1
        turn = self._turn
        self.trace.begin_turn(turn)
        run_config = {
            "configurable": {
                "thread_id": thread_id,
                "run_dir": str(self.run_dir),
                "events": self.events,
                "model": self.tool_model,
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
        self.archive.append(HumanMessage(content=user_input), "user", {"thread_id": thread_id}, turn=turn)
        final = ""
        abort_note = ""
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
        model_layer.bind_trace(self.trace)
        try:
            try:
                for update in self.graph.stream(
                    seed,
                    run_config,
                    stream_mode="updates",
                ):
                    for node, payload in update.items():
                        payload = payload or {}
                        plan_now = payload.get("plan") or []
                        step_name = next(
                            (str(step.get("step")) for step in plan_now if step.get("status") == "running"), ""
                        )
                        for message in payload.get("messages", []) or []:
                            self._log_message(node, message, turn, step_name)
                            if node == "respond" and isinstance(message, AIMessage):
                                final = str(message.content)
                        self._record_confirm(node, payload, turn)
                        self._record_steps(plan_now, done_seen, turn)
                    if not pressure_logged:
                        chars = self._context_chars(run_config)
                        limit = config.AGENT_CONTEXT_WARN_CHARS
                        if limit > 0 and chars > limit:
                            self.events.emit("context_pressure", messages_chars=chars, limit=limit, turn=turn)
                            pressure_logged = True
            except GraphRecursionError:
                final = f"已达到最大步数限制（{self.max_steps}），任务中止。请缩小任务范围后重试。"
                abort_note = "已达最大步数限制"
                self.events.emit("error", error="recursion_limit", max_steps=self.max_steps)
                self._record_error("recursion_limit", turn)
            except Exception as exc:
                self.events.emit("error", error=str(exc))
                if _looks_like_connect_error(exc):
                    final = MODEL_UNREACHABLE_ADVICE.format(host=config.OLLAMA_HOST)
                    abort_note = "模型服务不可达"
                    self.events.emit("error", error="model_unreachable", detail=str(exc)[:300])
                    self._record_error("model_unreachable", turn)
                else:
                    abort_note = "运行异常"
                    self._record_error(type(exc).__name__, turn)
                    raise

            if not final.strip():
                final = EMPTY_ANSWER_ADVICE
                abort_note = abort_note or "未产生回答"
                self.events.emit("error", error="empty_answer")
                self._record_error("empty_answer", turn)

            limit = config.ANSWER_MAX_CHARS
            if limit > 0 and count_chars(final) > limit:
                self.events.emit("answer_over_limit", chars=count_chars(final), limit=limit)

            self._record_summary(final, turn)
            self.events.emit("run_end", output=final, status="ok")
            return final
        finally:
            try:
                self.archive.append_user_view(turn, closing=abort_note)
            finally:
                model_layer.unbind_trace()

    # ---- 归档写入点 ----

    def _log_message(self, node: str, msg, turn: int, step: str = "") -> None:
        if isinstance(msg, AIMessage):
            if node == "respond":
                # respond 是终止节点（代码渲染，非模型），其回复即本轮最终回答。
                self.archive.append(msg, "summary", {"node": node}, turn=turn)
                return
            if self.trace is None or not self.trace.response_recorded():
                # 未包装模型（评测/测试）时退化为从状态消息记录模型回复。
                self._record_model_fallback(node, msg, turn)
            call = self._current_call()
            for item in getattr(msg, "tool_calls", None) or []:
                name = str(item.get("name") or "")
                args = json.dumps(item.get("args") or {}, ensure_ascii=False)
                self.archive.append_text(
                    "tool_call", f"{name}({args})",
                    {
                        "node": node, "purpose": node, "call": call,
                        "tool": name, "id": item.get("id", ""), "step": step,
                    },
                    turn=turn,
                )
        elif isinstance(msg, ToolMessage):
            self.events.emit(
                "tool_result", node=node, tool=msg.name,
                status=getattr(msg, "status", "success"), content=str(msg.content)[:2000],
            )
            self.archive.append(
                msg, "tool_result",
                {"node": node, "call": self._current_call(), "tool": msg.name, "step": step},
                turn=turn,
            )

    def _record_model_fallback(self, node: str, msg, turn: int) -> None:
        reasoning = (getattr(msg, "additional_kwargs", {}) or {}).get("reasoning_content")
        if reasoning:
            self.archive.append_text("reasoning", str(reasoning), {"node": node}, turn=turn)
        self.archive.append(
            msg, "model",
            {"node": node, "purpose": node, "internal": True, "tool_calls": bool(msg.tool_calls)},
            turn=turn,
        )

    def _record_confirm(self, node: str, payload: dict, turn: int) -> None:
        if node != "intent":
            return
        intent = payload.get("intent") or {}
        decision = str(intent.get("decision") or "")
        if decision not in _CONFIRM_DECISIONS:
            return
        steps = [str(step.get("step")) for step in payload.get("plan") or [] if step.get("step")]
        self.archive.append_text(
            "confirm", decision,
            {"node": node, "call": self._current_call(), "decision": decision, "steps": steps},
            turn=turn,
        )

    def _record_steps(self, plan: list, seen: set, turn: int) -> None:
        for step in plan:
            status = step.get("status")
            index = step.get("idx")
            if status not in _TERMINAL_STEP_STATUS or index in seen:
                continue
            seen.add(index)
            self.archive.append_text(
                "step", str(step.get("step")),
                {"idx": index, "tool": step.get("tool"), "status": status}, turn=turn,
            )

    def _record_summary(self, final: str, turn: int) -> None:
        """同一轮最终回答只落一条：已有同文记录（respond 的 summary）时不再追加。"""
        for record in self.archive.range(turn):
            if record.get("kind") not in ("model", "summary"):
                continue
            if str(record.get("content") or "") == str(final):
                return
        self.archive.append(AIMessage(content=final), "summary", {"node": "run_end"}, turn=turn)

    def _record_error(self, code: str, turn: int) -> None:
        """错误记录不得掩盖原始异常，因此此处吞掉二次失败。"""
        try:
            self.archive.append_text("error", str(code), {"source": "harness"}, turn=turn)
        except Exception:
            pass

    def _current_call(self) -> int:
        return self.trace.call if self.trace is not None else 0

    def _existing_turns(self) -> int:
        try:
            records = self.archive.replay()
        except OSError:
            return 0
        return max((int((record.get("meta") or {}).get("turn") or 0) for record in records), default=0)

    def _context_chars(self, run_config: dict) -> int:
        try:
            state = self.graph.get_state(run_config)
            messages = (getattr(state, "values", None) or {}).get("messages", [])
        except Exception:
            return 0
        return sum(len(str(getattr(message, "content", ""))) for message in messages)
