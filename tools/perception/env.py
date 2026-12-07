"""环境探测：ollama / Chrome / git / 输出目录；结果只用于诊断与降级，不注册为工具。"""

from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import config


def check_ollama(model: str | None = None, timeout: int = 2) -> dict:
    """GET /api/tags 判服务存活；POST /api/show 判模型存在并取 context_length。"""
    host = config.OLLAMA_HOST.rstrip("/")
    model = model or config.AGENT_MODEL
    result = {"ok": False, "host": host, "model": model, "context_length": 0, "detail": ""}
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=timeout) as response:
            if response.status != 200:
                result["detail"] = f"/api/tags HTTP {response.status}"
                return result
        body = json.dumps({"model": model}).encode("utf-8")
        request = urllib.request.Request(
            f"{host}/api/show", data=body, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        info = payload.get("model_info") or {}
        for key, value in info.items():
            if key.endswith(".context_length") and isinstance(value, int):
                result["context_length"] = value
                break
        result["ok"] = True
        result["detail"] = "ollama 可用"
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as exc:
        result["detail"] = f"{type(exc).__name__}: {exc}"[:200]
    return result


def check_chrome(timeout_ms: int = 8000) -> dict:
    result = {"ok": False, "detail": ""}
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            try:
                browser.new_page()
            finally:
                browser.close()
        result["ok"] = True
        result["detail"] = "本机 Chrome 可用"
    except Exception as exc:
        result["detail"] = f"{type(exc).__name__}: {exc}"[:200]
    return result


def check_git() -> dict:
    from tools.perception.git import version

    return version()


def check_output_dir(path: Path | str) -> dict:
    target = Path(path)
    result = {"ok": False, "path": str(target), "detail": ""}
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        result["ok"] = True
        result["detail"] = "目录可写"
    except OSError as exc:
        result["detail"] = f"{type(exc).__name__}: {exc}"[:200]
    return result


def preflight(output_dir: Path | str, model: str | None = None) -> dict:
    """启动探测汇总：任一失败只影响对应能力，不抛异常。"""
    ollama = check_ollama(model)
    checks = {
        "ollama": ollama,
        "chrome": check_chrome(),
        "git": check_git(),
        "network": _network_check(),
        "output_dir": check_output_dir(output_dir),
    }
    return {
        "ok": bool(ollama.get("ok")),
        "checks": checks,
        "context_length": int(ollama.get("context_length") or 0),
        "blocked": "" if ollama.get("ok") else "ollama_unreachable",
    }


def _network_check() -> dict:
    from tools.perception.network import check_network

    return check_network()
