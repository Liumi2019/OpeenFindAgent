"""进程环境初始化：本机存在网络代理时仍可访问本地 ollama。

由 config.py 顶部调用；各入口只需把 `import config` 前置到第三方库之前，
即可保证本模块在 langgraph / langchain_ollama / httpx 导入前生效。
仅依赖标准库，apply() 幂等。
"""

import os

# 需求文档 V1「自测试问题 1. ollama 代理问题」要求的本地服务白名单。
_NO_PROXY = "localhost,127.0.0.1,11434"
# 大小写变体一并清空，避免 httpx / requests 仍从大写变量读到代理。
_PROXY_VARS = (
    "http_proxy", "https_proxy", "all_proxy",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
)
_NO_PROXY_VARS = ("no_proxy", "NO_PROXY")

# 模块导入时（早于 config.py 中的 apply() 调用）只读快照系统原代理。
# git clone 等需要联网的子进程会继承被 apply() 清空的变量，可用此快照单独恢复；
# 快照不含敏感回显，apply() 的行为与幂等性完全不变。
ORIGINAL_PROXIES = {key: os.environ.get(key, "") for key in (*_PROXY_VARS, *_NO_PROXY_VARS)}


def apply() -> None:
    """禁用本机代理并统一 no_proxy 白名单；重复调用结果不变。"""
    for key in _PROXY_VARS:
        os.environ[key] = ""
    # 覆盖而非追加：用户原始 NO_PROXY 中的 ::1 / [::1] 会让 httpx 0.28 在
    # import ollama 时崩溃；写入不含 IPv6 的白名单即完成剔除，且大小写一致。
    for key in _NO_PROXY_VARS:
        os.environ[key] = _NO_PROXY
