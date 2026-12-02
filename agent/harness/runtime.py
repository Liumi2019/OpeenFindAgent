"""Agent Harness 运行时：驱动状态图执行，提供步数限制、事件追踪与错误兜底。

V5：异常流程由代码兜底——无回答、模型服务不可达、递归超限均返回带建议的
错误信息（提示词不承载）；超长回答记 answer_over_limit 事件，由调用方
（交互层）向用户确认是否输出。
"""

from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError

import config
from agent.harness.events import EventLog
from agent.prompts import count_chars

# 判定"模型服务不可达"的异常特征（沿异常链检查类型名与文本）。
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
    """沿异常链（含 __cause__）检查是否为网络/连接类错误。"""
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
    def __init__(self, graph, max_steps: int = config.MAX_STEPS, prompt_meta: dict | None = None):
        self.graph = graph
        self.max_steps = max_steps
        self.prompt_meta = dict(prompt_meta or {})
        self.run_dir = None
        self.events = None

    def set_graph(self, graph, prompt_meta: dict | None = None) -> None:
        """热替换状态图（/prompt reload 重建 graph 后调用），保留会话目录与事件日志。"""
        self.graph = graph
        if prompt_meta is not None:
            self.prompt_meta = dict(prompt_meta)

    def start_session(self, once: bool = False) -> Path:
        """开启一次对话：创建会话级产物目录并初始化事件日志。"""
        self.run_dir = config.create_session_dir(once)
        self.events = EventLog(self.run_dir)
        return self.run_dir

    def new_session(self, once: bool = False) -> Path:
        """结束当前对话并开启新目录（交互模式 /new 使用）。"""
        return self.start_session(once)

    def run(self, user_input: str, thread_id: str = "default") -> str:
        if self.run_dir is None or self.events is None:
            self.start_session()
        run_config = {
            "configurable": {"thread_id": thread_id, "run_dir": str(self.run_dir)},
            "recursion_limit": self.max_steps,
        }
        self.events.emit(
            "run_start", thread_id=thread_id, input=user_input, **self.prompt_meta
        )
        final = ""
        turn = 0
        pressure_logged = False
        try:
            for update in self.graph.stream(
                {"messages": [HumanMessage(user_input)]}, run_config, stream_mode="updates"
            ):
                turn += 1
                for node, payload in update.items():
                    for msg in (payload or {}).get("messages", []):
                        self._log_message(node, msg)
                        if node == "agent" and isinstance(msg, AIMessage) and not msg.tool_calls:
                            final = msg.content if isinstance(msg.content, str) else str(msg.content)
                if not pressure_logged:
                    # V6：上下文预算只做记录（决策点 7），不改动用户可见行为。
                    chars = self._context_chars(run_config)
                    limit = config.AGENT_CONTEXT_WARN_CHARS
                    if limit > 0 and chars > limit:
                        self.events.emit(
                            "context_pressure", messages_chars=chars, limit=limit, turn=turn
                        )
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
            # V5：无回答兜底——返回固定文案与建议，而不是空字符串。
            final = EMPTY_ANSWER_ADVICE
            self.events.emit("error", error="empty_answer")

        limit = config.ANSWER_MAX_CHARS
        if limit > 0 and count_chars(final) > limit:
            # V5：超长回答不截断；记事件，由交互层向用户确认是否输出全文。
            self.events.emit(
                "answer_over_limit", chars=count_chars(final), limit=limit
            )

        self.events.emit("run_end", output=final)
        return final

    def _context_chars(self, run_config: dict) -> int:
        """当前会话 messages 的累计字符数（用于上下文预算诊断）。"""
        try:
            state = self.graph.get_state(run_config)
            messages = (getattr(state, "values", None) or {}).get("messages", [])
        except Exception:
            return 0
        return sum(len(str(getattr(message, "content", ""))) for message in messages)

    def _log_message(self, node: str, msg) -> None:
        if isinstance(msg, AIMessage):
            self.events.emit("model_response", node=node, content=str(msg.content), tool_calls=msg.tool_calls)
        elif isinstance(msg, ToolMessage):
            self.events.emit(
                "tool_result",
                node=node,
                tool=msg.name,
                status=getattr(msg, "status", "success"),
                content=str(msg.content)[:2000],
            )
