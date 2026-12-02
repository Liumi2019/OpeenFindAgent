"""模型适配层：统一提供 ChatOllama 实例；换后端只需改本文件。"""

import config  # 须早于 langchain_ollama：config 导入时完成代理环境初始化

from langchain_ollama import ChatOllama


def get_model(model: str | None = None) -> ChatOllama:
    return ChatOllama(model=model or config.AGENT_MODEL, base_url=config.OLLAMA_HOST, temperature=0)