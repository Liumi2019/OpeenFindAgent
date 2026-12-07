"""网络能力：代理恢复、轻量可达性探测、网关/限流页面识别。

真正的网络错误由工具调用时的异常映射（ACCESS_BLOCKED/GATEWAY_ERROR/TIMEOUT），
这里的探测只用于启动诊断，不替代真实请求判断。
"""

from __future__ import annotations

import urllib.error
import urllib.request
from urllib.parse import urlparse

import config
import env_setup

_PROXY_KEYS = (
    "http_proxy", "https_proxy", "all_proxy",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
)

GATEWAY_HINTS = (
    "504 gateway time-out",
    "502 bad gateway",
    "503 service unavailable",
    "gateway time-out",
)

BLOCK_HINTS = (
    "abuse detection",
    "unusual traffic",
    "rate limit exceeded",
    "异常访问",
    "请求过于频繁",
)


def _mask_proxy(url: str) -> str:
    if not url:
        return "无"
    try:
        parsed = urlparse(url if "://" in url else f"http://{url}")
        host = parsed.hostname or "代理"
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{host}{port}"
    except ValueError:
        return "已配置"


def proxy_label() -> str:
    for key in _PROXY_KEYS:
        value = env_setup.ORIGINAL_PROXIES.get(key, "")
        if value.strip():
            return _mask_proxy(value)
    return "无"


def check_network(url: str = "https://github.com/", timeout: int = 3) -> dict:
    result = {"ok": False, "url": url, "proxy": proxy_label(), "detail": ""}
    request = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result["ok"] = response.status < 500
            result["detail"] = f"HTTP {response.status}"
    except urllib.error.HTTPError as exc:
        # 403/429 说明能连通但被限流，仍算「网络可达」。
        result["ok"] = exc.code < 500
        result["detail"] = f"HTTP {exc.code}"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        result["detail"] = f"{type(exc).__name__}: {exc}"[:200]
    return result


def detect_gateway(text: str) -> str:
    lowered = (text or "").lower()
    if any(hint in lowered for hint in GATEWAY_HINTS):
        return "GATEWAY_ERROR"
    if any(hint in lowered for hint in BLOCK_HINTS):
        return "ACCESS_BLOCKED"
    return ""


def restore_proxy_env(env: dict | None = None) -> tuple[dict, str]:
    """为子进程恢复系统原代理；不修改全局 git 配置。"""
    target = dict(env) if env is not None else config.child_env()
    restored = False
    for key in _PROXY_KEYS:
        value = env_setup.ORIGINAL_PROXIES.get(key, "")
        if value.strip():
            target[key] = value
            restored = True
    return target, ("系统原代理" if restored else "无")
