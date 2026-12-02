"""按用户选择把 GitHub 项目 git clone 到指定位置，网络过慢时提示代理配置。

能力实现层：不依赖 LangGraph，可独立 CLI 运行（需从项目根执行）：
    python -m tools.repo_download <搜索结果.json> --select 1,3 --target D:/repos --dry-run

代理策略：env_setup.apply() 为保证本地 ollama 可用清空了进程代理变量，
git 子进程会继承这份空环境。这里用 ORIGINAL_PROXIES（apply 之前的只读快照）
为子进程单独恢复代理，并支持 proxy 参数 / AGENT_GIT_PROXY 显式覆盖；
不自动修改全局 git 配置，也不在返回值与日志中回显代理账号密码。
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import config  # noqa: E402  须早于第三方库：config 导入时完成代理环境初始化
import env_setup  # noqa: E402

_PROXY_KEYS = (
    "http_proxy", "https_proxy", "all_proxy",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
)
NETWORK_ERROR_HINTS = (
    "timed out", "timeout", "could not resolve", "connection", "failed to connect",
    "unable to access", "ssl", "proxy", "network", "early eof", "rpc failed",
)
PROXY_ADVICE = (
    "网络较慢或连接失败，建议配置代理后重试，例如："
    "git config --global http.proxy http://127.0.0.1:7890；"
    "git config --global https.proxy http://127.0.0.1:7890；"
    "或给下载工具传入 proxy 参数 / 设置环境变量 AGENT_GIT_PROXY。"
    "本工具不会自动修改全局 git 配置。"
)


def parse_selection(selection: str, repos: list[dict]) -> list[dict]:
    """把「1,3」「mpv」「全部」解析为搜索结果中的项目（URL 不来自模型）。"""
    text = (selection or "").strip()
    if not text:
        raise ValueError("请指定要下载的项目（序号、项目名，或逗号分隔的多个）")
    if not repos:
        raise ValueError("搜索结果为空，请先运行 github_browser_search")
    if text.lower() in ("all", "全部", "所有"):
        return list(repos)

    if re.fullmatch(r"[\d\s,，、;；]+", text):
        tokens = re.findall(r"\d+", text)
    else:
        tokens = [item.strip() for item in re.split(r"[,，、;；]+", text) if item.strip()]

    picked = []
    seen = set()
    for token in tokens:
        match = None
        if token.isdigit():
            index = int(token) - 1
            if 0 <= index < len(repos):
                match = repos[index]
        else:
            normalized = token.replace(" ", "").lower()
            for repo in repos:
                name = str(repo.get("name", "")).replace(" ", "").lower()
                url = str(repo.get("url", "")).lower()
                if normalized == name or normalized in name or normalized in url:
                    match = repo
                    break
        if match is None:
            raise ValueError(f"无法识别的选择：{token}（可用序号 1-{len(repos)} 或项目名）")
        key = match.get("url")
        if key not in seen:
            seen.add(key)
            picked.append(match)
    if not picked:
        raise ValueError("没有选中任何项目")
    return picked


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


def _validate_target(target_dir: str) -> Path:
    """规范化下载位置：拒绝项目根及其祖先，避免把仓库铺进源码树。"""
    if not (target_dir or "").strip():
        raise ValueError("请指定下载位置")
    target = Path(target_dir).expanduser().resolve()
    if target == _ROOT or target in _ROOT.parents:
        raise ValueError("下载位置不能是项目根目录或其上级目录")
    if target.exists() and not target.is_dir():
        raise ValueError("下载位置已存在且不是目录")
    target.mkdir(parents=True, exist_ok=True)
    return target


def _mask_proxy(url: str) -> str:
    """脱敏：只回显 scheme + host:port，不回显账号密码与路径。"""
    if not url:
        return "无"
    try:
        parsed = urlparse(url if "://" in url else f"http://{url}")
        host = parsed.hostname or "代理"
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{host}{port}"
    except ValueError:
        return "已配置"


def _build_env(proxy: str) -> tuple[dict, str]:
    """为 git 子进程构造独立环境：显式代理 > 系统原代理 > 保持清空。"""
    env = os.environ.copy()
    chosen = (proxy or config.GIT_PROXY or "").strip()
    if chosen:
        for key in _PROXY_KEYS:
            env[key] = chosen
        return env, _mask_proxy(chosen)

    restored = False
    for key in _PROXY_KEYS:
        value = env_setup.ORIGINAL_PROXIES.get(key, "")
        if value.strip():
            env[key] = value
            restored = True
    label = "系统原代理" if restored else "无"
    return env, label


def _cleanup(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def clone_selected(
    repos: list[dict],
    selection: str,
    target_dir: str,
    proxy: str = "",
    timeout: int = 0,
    slow_threshold: int = 0,
    dry_run: bool = False,
) -> dict:
    """执行 git clone --depth 1，返回结构化结果；超时/低速/网络错误附代理建议。"""
    timeout = timeout or config.CLONE_TIMEOUT
    slow_threshold = slow_threshold or config.CLONE_SLOW_THRESHOLD
    result = {
        "target_dir": "",
        "proxy": "",
        "selected": 0,
        "results": [],
        "advice": "",
        "error": "",
    }
    try:
        picked = parse_selection(selection, repos)
        target = _validate_target(target_dir)
    except ValueError as exc:
        result["error"] = str(exc)
        return result

    env, proxy_label = _build_env(proxy)
    result["target_dir"] = str(target)
    result["proxy"] = proxy_label
    result["selected"] = len(picked)
    used = set()
    advice_needed = False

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
            result["results"].append(item)
            continue
        if clone_to.exists() and any(clone_to.iterdir()):
            item["status"] = "skipped"
            item["detail"] = "目标目录已存在且非空，拒绝覆盖"
            result["results"].append(item)
            continue
        if dry_run:
            item["status"] = "dry-run"
            item["detail"] = "仅校验：选择、URL、目标路径与代理环境有效，未执行 git clone"
            result["results"].append(item)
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
            advice_needed = True
            result["results"].append(item)
            continue
        except FileNotFoundError:
            item["status"] = "failed"
            item["detail"] = "未找到 git 命令，请先安装 Git 并确保其在 PATH 中"
            result["results"].append(item)
            break
        except OSError as exc:
            item["status"] = "failed"
            item["detail"] = f"无法启动 git：{exc}"[:300]
            result["results"].append(item)
            continue

        elapsed = round(time.monotonic() - started, 1)
        item["elapsed_s"] = elapsed
        if completed.returncode == 0:
            item["status"] = "ok"
            item["detail"] = f"已下载到 {clone_to}"
            if elapsed > slow_threshold:
                item["slow"] = True
                item["detail"] += f"（耗时 {elapsed}s，超过 {slow_threshold}s 阈值）"
                advice_needed = True
        else:
            _cleanup(clone_to)
            stderr = (completed.stderr or completed.stdout or "").strip()
            key_lines = [line.strip() for line in stderr.splitlines() if line.strip()][-3:]
            item["status"] = "failed"
            item["detail"] = "；".join(key_lines)[:300] or f"git 退出码 {completed.returncode}"
            if any(hint in stderr.lower() for hint in NETWORK_ERROR_HINTS):
                advice_needed = True
        result["results"].append(item)

    if advice_needed:
        result["advice"] = PROXY_ADVICE
    return result


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="按选择把 GitHub 项目 git clone 到指定位置")
    parser.add_argument("input", help="github_browser_search 产出的搜索结果 JSON")
    parser.add_argument("--select", required=True, help="序号或项目名，多个用逗号分隔")
    parser.add_argument("--target", required=True, help="下载位置")
    parser.add_argument("--proxy", default="", help="显式代理地址（留空则恢复系统原代理）")
    parser.add_argument("--dry-run", action="store_true", help="只校验不执行 clone")
    args = parser.parse_args()

    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    result = clone_selected(
        data.get("repositories", []),
        args.select,
        args.target,
        proxy=args.proxy,
        dry_run=args.dry_run,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
