"""GitHub 浏览器访问公共能力：Chrome 会话、异常访问/限流识别、网络退避重试。

V2.1：测试中出现「Chrome 超时、GitHub 提示异常访问」时，页面导航成功但结果列表
不出现，V1 只抛裸超时并让模型反复重试，反而加剧限流。这里把两个浏览器工具共用的
稳定性逻辑收敛到一处：识别拦截页、仅在临时网络故障时退避重试、可选复用登录态。
"""

import sys
import time
from contextlib import contextmanager
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import config  # noqa: E402  须早于第三方库：config 导入时完成代理环境初始化

from playwright.sync_api import sync_playwright  # noqa: E402

GITHUB_HOME = "https://github.com/"

# 只保留强特征，避免项目 README 中的普通文字造成误判。
BLOCK_HINTS = (
    "abuse detection mechanism",
    "unusual traffic",
    "whoa there",
    "please wait a few minutes",
    "rate limit exceeded",
    "temporarily blocked",
    "verify your account",
    "access to this site has been restricted",
    "abnormal traffic",
    "异常访问",
    "访问异常",
    "请求过于频繁",
)
# 仅网络类临时故障允许退避重试；页面被拦时重试只会加剧限流。
RETRYABLE_HINTS = (
    "net::err_timed_out",
    "net::err_connection_timed_out",
    "net::err_connection_reset",
    "net::err_proxy_connection_failed",
    "net::err_connection_refused",
    "page.goto: timeout",
    "interrupted by another navigation",
)
# 代理/网关返回的 5xx 错误页不是 GitHub 限流，但同样要立即停止并转达，
# 否则会被当成普通超时，白等 30s 后给出误导性的「可能限流」提示。
GATEWAY_HINTS = (
    "504 gateway time-out",
    "502 bad gateway",
    "503 service unavailable",
    "gateway time-out",
    "the server didn't respond in time",
)


class GitHubAccessBlocked(RuntimeError):
    """GitHub 返回限流、异常访问或登录墙页面；错误码与事实随异常传递（V6 去指令化）。"""

    code = "ACCESS_BLOCKED"
    retryable = False

    def __init__(self, message: str, *, facts: dict | None = None):
        super().__init__(message)
        self.facts = dict(facts or {})


class GitHubGatewayError(GitHubAccessBlocked):
    """代理/网关返回 5xx 错误页；可重试一次，但事实中标注为网关问题而非限流。"""

    code = "GATEWAY_ERROR"
    retryable = True


class BrowserTimeout(RuntimeError):
    """页面导航或结果等待超时（网络/代理类，可重试）。"""

    code = "TIMEOUT"
    retryable = True

    def __init__(self, message: str, *, facts: dict | None = None):
        super().__init__(message)
        self.facts = dict(facts or {})


@contextmanager
def chrome_page(headless: bool = False):
    """启动本机 Chrome 并返回页面；设置 AGENT_CHROME_PROFILE_DIR 时复用持久化登录态。"""
    profile = (config.CHROME_PROFILE_DIR or "").strip()
    with sync_playwright() as p:
        if profile:
            user_dir = Path(profile).expanduser().resolve()
            user_dir.mkdir(parents=True, exist_ok=True)
            context = p.chromium.launch_persistent_context(
                str(user_dir), channel="chrome", headless=headless
            )
            try:
                yield context.pages[0] if context.pages else context.new_page()
            finally:
                context.close()
        else:
            browser = p.chromium.launch(channel="chrome", headless=headless)
            try:
                yield browser.new_page()
            finally:
                browser.close()


def _is_retryable(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(hint in text for hint in RETRYABLE_HINTS)


def goto_with_retry(page, url: str, timeout_ms: int | None = None,
                    retries: int | None = None, delay: int | None = None):
    """导航到 URL；只对网络类临时故障做有限退避重试，返回 Response。"""
    timeout_ms = config.SEARCH_GOTO_TIMEOUT * 1000 if timeout_ms is None else timeout_ms
    retries = config.SEARCH_MAX_RETRIES if retries is None else retries
    delay = config.SEARCH_RETRY_DELAY if delay is None else delay
    last = None
    for attempt in range(retries + 1):
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            status = getattr(response, "status", 0) or 0
            # 502/503/504 多由代理或 GitHub 临时故障引起，按网络故障退避重试。
            if status >= 500 and attempt < retries:
                time.sleep(delay * (attempt + 1))
                continue
            return response
        except Exception as exc:
            last = exc
            if not _is_retryable(exc) or attempt >= retries:
                if "page.goto:" in str(exc).lower():
                    raise BrowserTimeout(
                        f"打开 GitHub 页面超时（{str(exc)[:160]}）",
                        facts={"stage": "goto", "url": url},
                    ) from exc
                raise
            time.sleep(delay * (attempt + 1))
    raise last


def ensure_not_blocked(page, response=None) -> None:
    """检测网关 5xx / GitHub 限流 / 异常访问 / 登录墙；命中时抛出带错误码与事实的异常。"""
    reason = ""
    status = getattr(response, "status", 0) or 0
    current_url = (getattr(page, "url", "") or "").lower()
    if status >= 500:
        raise GitHubGatewayError(
            f"访问 GitHub 返回 HTTP {status}（网关或代理超时，非 GitHub 限流）",
            facts={"status_code": status},
        )
    if status in (403, 429):
        reason = f"HTTP {status}"
    elif "/login" in current_url or "/sessions/" in current_url:
        reason = "跳转至 GitHub 登录页"
    else:
        try:
            title = (page.title() or "").lower()
        except Exception:
            title = ""
        for hint in ("abuse", "rate limit", "sign in to github", "access denied"):
            if hint in title:
                reason = "页面标题显示限流或登录墙"
                break
        if not reason:
            try:
                text = page.locator("body").inner_text(timeout=2000)[:3000].lower()
            except Exception:
                text = ""
            for hint in GATEWAY_HINTS:
                if hint in text:
                    raise GitHubGatewayError(
                        f"页面为网关错误页（{hint}），非 GitHub 限流",
                        facts={"status_code": status, "hint": hint},
                    )
            for hint in BLOCK_HINTS:
                if hint in text:
                    reason = f"页面提示 {hint}"
                    break
    if reason:
        raise GitHubAccessBlocked(
            f"GitHub 判定为异常访问或要求登录（{reason}）",
            facts={"reason": reason, "status_code": status},
        )
