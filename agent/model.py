"""模型适配层：统一提供 ChatOllama 实例；换后端只需改本文件。

V6 修复（2026-12-02 行为基准发现）：
qwen3.5:9b 等 thinking 模型会把整段回答写进 `message.thinking`，`content` 为空。
实测三种配置（见 需求文档/V6/V6 实施记录.md 第 8 节）：
- reasoning=None（ChatOllama 默认）：thinking 被丢弃 → 模型能调工具但最终回答为空；
- reasoning=False：think 通道关闭后模型不再调用工具，直接凭记忆作答（幻觉）；
- reasoning=True：工具调用正常，thinking 存入 reasoning_content → 可回退为正文。
因此默认 reasoning=True，并在 graph 层统一回退 reasoning_content / 剥离 <think> 标签。
"""

import re

import config  # 须早于 langchain_ollama：config 导入时完成代理环境初始化

from langchain_ollama import ChatOllama

_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_THINK_TAG = re.compile(r"</?think>", re.IGNORECASE)


def _reasoning_flag() -> bool | None:
    """None=模型默认；False=关闭 think 通道（默认）；True=开启并保留 reasoning_content。"""
    raw = (config.MODEL_REASONING or "").strip().lower()
    if raw in ("default", "none", ""):
        return None
    return raw in ("1", "true", "yes", "on")


_TRACE_SINK = None


def bind_trace(sink) -> None:
    """会话级绑定 LLM 视图写入器（None 表示不记录）。"""
    global _TRACE_SINK
    _TRACE_SINK = sink


def unbind_trace() -> None:
    global _TRACE_SINK
    _TRACE_SINK = None


class TracedModel:
    """模型包装：透传属性，在 invoke 前后把请求/响应交给调用追踪器。

    只做记录，不改变调用结果；`bind_tools` 返回同样带用途标签的包装，
    以便捕获本次绑定的工具 schema。写入器由 harness 按会话绑定。
    """

    def __init__(self, model, purpose: str = "act"):
        self._model = model
        self.purpose = purpose
        self.tools: list = []

    @property
    def model(self):
        return getattr(self._model, "model", "")

    def bind_tools(self, tools, **kwargs):
        bound = TracedModel(self._model, self.purpose)
        bound.tools = list(tools or [])
        return bound

    def invoke(self, messages, *args, **kwargs):
        sink = _TRACE_SINK
        if sink is not None:
            sink.record_request(self.purpose, messages, self.tools)
        reply = self._model.invoke(messages, *args, **kwargs)
        if sink is not None:
            sink.record_response(self.purpose, reply)
        return reply

    def __getattr__(self, name):
        if name == "_model":
            raise AttributeError(name)
        return getattr(self._model, name)


def get_model(model: str | None = None) -> ChatOllama:
    return ChatOllama(
        model=model or config.AGENT_MODEL,
        base_url=config.OLLAMA_HOST,
        temperature=0,
        reasoning=_reasoning_flag(),
    )


def get_intent_model(model: str | None = None) -> ChatOllama:
    """意图分类专用：关闭 thinking、强制 JSON、限制输出长度。

    thinking 模型会把输出预算耗在推理上，导致 JSON 被截断；分类任务不需要工具，
    关掉 think 通道后可稳定直出 JSON。
    """
    return ChatOllama(
        model=model or config.AGENT_MODEL,
        base_url=config.OLLAMA_HOST,
        temperature=0,
        reasoning=False,
        format="json",
        num_predict=256,
    )


def get_plan_model(model: str | None = None) -> ChatOllama:
    """计划生成专用：与意图同样的稳定性配置，输出预算留出多步计划。"""
    return ChatOllama(
        model=model or config.AGENT_MODEL,
        base_url=config.OLLAMA_HOST,
        temperature=0,
        reasoning=False,
        format="json",
        num_predict=512,
    )


def normalize_reply(content, reasoning: str | None = None) -> str:
    """把回复收敛为纯文本：回退 reasoning_content、剥离 <think> 标签。

    返回空串表示模型确实没有给出可用内容（由 harness 兜底）。
    """
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(block, str):
                parts.append(block)
        text = "".join(parts)
    else:
        text = content if isinstance(content, str) else str(content or "")
    if not text.strip() and reasoning:
        text = reasoning
    if "<think>" in text.lower():
        stripped = _THINK_BLOCK.sub("", text).strip()
        if stripped:
            text = stripped
        else:  # 全部内容都在 think 块内：取块内正文
            text = _THINK_TAG.sub("", text).strip()
    return text.strip()
