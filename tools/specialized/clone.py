"""git clone 执行：半成品清理、超时、慢速判定；不修改全局 git 配置。"""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from pathlib import Path

import config
from tools.perception.network import restore_proxy_env
from tools.specialized.selection import SelectionError, parse_selection

NETWORK_ERROR_HINTS = (
    "timed out", "timeout", "could not resolve", "connection", "failed to connect",
    "unable to access", "ssl", "proxy", "network", "early eof", "rpc failed",
)
PROXY_WARNING = "克隆耗时或失败，命中网络/代理类特征（本工具不修改全局 git 配置）"


def _safe_name(repo: dict) -> str:
    raw = str(repo.get("name") or "").replace(" ", "").split("/")[-1] or "repo"
    return re.sub(r"[^\w.-]", "_", raw)[:80] or "repo"


def _unique_name(name: str, used: set[str]) -> str:
    candidate = name
    index = 2
    while candidate in used:
        candidate = f"{name}-{index}"
        index += 1
    return candidate


def validate_target(target_dir: str) -> Path:
    if not (target_dir or "").strip():
        raise SelectionError("INVALID_SELECTION", "未提供下载位置", {"target_dir": ""})
    target = Path(target_dir).expanduser().resolve()
    if target.exists() and not target.is_dir():
        raise SelectionError("TARGET_NOT_DIR", "下载位置已存在且不是目录", {"path": str(target)})
    target.mkdir(parents=True, exist_ok=True)
    return target


def _cleanup(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def clone_selected(
    repos: list[dict],
    selection: str,
    target_dir: str,
    timeout: int = 0,
    slow_threshold: int = 0,
    dry_run: bool = False,
) -> dict:
    timeout = timeout or config.CLONE_TIMEOUT
    slow_threshold = slow_threshold or config.CLONE_SLOW_THRESHOLD
    result = {
        "target_dir": "",
        "proxy": "",
        "selected": 0,
        "items": [],
        "warnings": [],
        "error": None,
    }
    try:
        picked = parse_selection(selection, repos)
        target = validate_target(target_dir)
    except SelectionError as exc:
        result["error"] = {"code": exc.code, "message": exc.message, "facts": exc.facts}
        return result

    env, proxy_label = restore_proxy_env(config.child_env())
    if config.GIT_PROXY.strip():
        for key in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = config.GIT_PROXY.strip()
        proxy_label = "显式代理"
    result["target_dir"] = str(target)
    result["proxy"] = proxy_label
    result["selected"] = len(picked)
    used = set()
    proxy_suspected = False

    for repo in picked:
        url = str(repo.get("url") or "").strip()
        dir_name = _unique_name(_safe_name(repo), used)
        used.add(dir_name)
        clone_to = target / dir_name
        item = {
            "name": repo.get("name", ""),
            "url": url,
            "path": str(clone_to),
            "status": "",
            "detail": "",
        }
        if not url.startswith("https://github.com/"):
            item["status"] = "skipped"
            item["detail"] = "项目链接不是 GitHub 地址，已跳过"
            result["items"].append(item)
            continue
        if clone_to.exists() and any(clone_to.iterdir()):
            item["status"] = "skipped"
            item["detail"] = "目标目录已存在且非空，拒绝覆盖"
            result["items"].append(item)
            continue
        if dry_run:
            item["status"] = "plan"
            item["detail"] = "仅校验：选择、URL、目标路径与代理环境有效，未执行 git clone"
            result["items"].append(item)
            continue

        started = time.monotonic()
        try:
            completed = subprocess.run(
                ["git", "clone", "--depth", "1", url, str(clone_to)],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            _cleanup(clone_to)
            item["status"] = "timeout"
            item["detail"] = f"git clone 超过 {timeout} 秒，已中止并清理半成品"
            proxy_suspected = True
            result["items"].append(item)
            continue
        except FileNotFoundError:
            item["status"] = "failed"
            item["detail"] = "未找到 git 命令（PATH 中无 git）"
            result["items"].append(item)
            break
        except OSError as exc:
            item["status"] = "failed"
            item["detail"] = f"无法启动 git：{exc}"[:300]
            result["items"].append(item)
            continue

        elapsed = round(time.monotonic() - started, 1)
        item["elapsed_s"] = elapsed
        if completed.returncode == 0:
            item["status"] = "ok"
            item["detail"] = f"已下载到 {clone_to}"
            if elapsed > slow_threshold:
                item["slow"] = True
                item["detail"] += f"（耗时 {elapsed}s，超过 {slow_threshold}s 阈值）"
                proxy_suspected = True
        else:
            _cleanup(clone_to)
            stderr = (completed.stderr or completed.stdout or "").strip()
            key_lines = [line.strip() for line in stderr.splitlines() if line.strip()][-3:]
            item["status"] = "failed"
            item["detail"] = "；".join(key_lines)[:300] or f"git 退出码 {completed.returncode}"
            if any(hint in stderr.lower() for hint in NETWORK_ERROR_HINTS):
                proxy_suspected = True
        result["items"].append(item)

    if proxy_suspected:
        result["warnings"].append(
            {
                "code": "PROXY_SUSPECTED",
                "message": PROXY_WARNING,
                "facts": {
                    "elapsed_s": result["items"][-1].get("elapsed_s", 0)
                    if result["items"] else 0
                },
            }
        )
    return result
