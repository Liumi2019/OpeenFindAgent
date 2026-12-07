"""git 感知：版本探测；克隆执行仍由 specialized.clone 完成。"""

from __future__ import annotations

import subprocess


def version(timeout: int = 2) -> dict:
    result = {"ok": False, "version": "", "detail": ""}
    try:
        completed = subprocess.run(
            ["git", "--version"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
        result["ok"] = completed.returncode == 0
        result["version"] = (completed.stdout or "").strip()[:80]
        result["detail"] = result["version"] or f"退出码 {completed.returncode}"
    except FileNotFoundError:
        result["detail"] = "PATH 中未找到 git"
    except subprocess.TimeoutExpired:
        result["detail"] = "git --version 超时"
    except OSError as exc:
        result["detail"] = f"{type(exc).__name__}: {exc}"[:200]
    return result
