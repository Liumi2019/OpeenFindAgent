"""读取项目主页：About/语言/许可证/README/根目录（只取数，不调用模型）。"""

from __future__ import annotations

import re
import time

import config
from tools.perception.web import (
    GITHUB_HOME,
    GitHubAccessBlocked,
    chrome_page,
    ensure_not_blocked,
    goto_with_retry,
)

README_SELECTORS = (
    "article.markdown-body",
    "[data-testid='readme'] article",
    "div#readme article",
    "div.markdown-body",
)
ABOUT_SELECTORS = (
    ".Layout-sidebar p.f4",
    "[data-testid='about'] p",
    ".BorderGrid-row p.f4",
    "div[data-testid='repository-about'] p",
)
LANG_SELECTORS = (
    ".Layout-sidebar a[href*='language%3A'], .Layout-sidebar a[href*='language:']",
    "a[href*='language%3A']",
    "a[href*='language:']",
    "a[href*='?l=']",
)
TREE_SELECTORS = (
    "table[aria-labelledby='folders-and-files'] a[href*='/blob/'], table[aria-labelledby='folders-and-files'] a[href*='/tree/']",
    "table[data-testid='file-tree'] a[href*='/blob/'], table[data-testid='file-tree'] a[href*='/tree/']",
    "[data-testid='file-tree'] a[href*='/blob/'], [data-testid='file-tree'] a[href*='/tree/']",
    "a[href*='/blob/'], a[href*='/tree/']",
)
LICENSE_SELECTORS = (
    "a[href*='/blob/'][href*='LICENSE']",
    "a[href$='/LICENSE']",
    "[data-testid='license']",
)
FORK_SELECTORS = (
    "#repo-network-counter",
    "a[href$='/forks'] .Counter",
    "a[href$='/forks'] span.Counter",
)
ISSUE_SELECTORS = (
    "#issues-repo-tab-count",
    "a[href$='/issues'] .Counter",
    "a[href$='/issues'] span.Counter",
)


def _empty_detail() -> dict:
    return {
        "about": "",
        "readme_excerpt": "",
        "languages": [],
        "tree": [],
        "license": "",
        "forks": None,
        "open_issues": None,
        "fetch_status": "failed",
        "fetch_error": "",
    }


def _clean_text(value: str, max_chars: int = 0) -> str:
    text = re.sub(r"[ \t]+\n", "\n", value or "").strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    if max_chars and len(text) > max_chars:
        text = text[:max_chars] + "\n（README 内容已截断）"
    return text


def _first_text(page, selectors: tuple[str, ...], max_chars: int = 0, max_len: int = 0) -> str:
    for selector in selectors:
        try:
            locator = page.locator(selector)
            if not locator.count():
                continue
            text = _clean_text(locator.first.inner_text(timeout=3000), max_chars)
            if text and (not max_len or len(text) <= max_len):
                return text
        except Exception:
            continue
    return ""


def _all_texts(page, selectors: tuple[str, ...], limit: int, max_len: int = 80) -> list[str]:
    for selector in selectors:
        try:
            locator = page.locator(selector)
            count = min(locator.count(), limit * 3)
            if not count:
                continue
            values = []
            for i in range(count):
                try:
                    text = _clean_text(locator.nth(i).inner_text(timeout=2000))
                except Exception:
                    continue
                if not text or len(text) > max_len or text in values:
                    continue
                values.append(text)
                if len(values) >= limit:
                    break
            if values:
                return values
        except Exception:
            continue
    return []


def _parse_count(raw: str) -> int | None:
    match = re.search(r"([\d.]+)\s*([kKmM]?)", (raw or "").replace(",", ""))
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2).lower()
    if unit == "k":
        number *= 1_000
    elif unit == "m":
        number *= 1_000_000
    return int(number)


def _counter(page, selectors: tuple[str, ...]) -> int | None:
    for selector in selectors:
        try:
            locator = page.locator(selector)
            if not locator.count():
                continue
            element = locator.first
            raw = element.get_attribute("title") or ""
            if not raw.strip():
                raw = element.inner_text(timeout=3000)
            value = _parse_count(raw)
            if value is not None:
                return value
        except Exception:
            continue
    return None


def read_repo(page, url: str, max_chars: int = 0, timeout_ms: int = 0) -> dict:
    max_chars = max_chars or config.DETAIL_README_MAX_CHARS
    timeout_ms = timeout_ms or config.DETAIL_PAGE_TIMEOUT * 1000
    detail = _empty_detail()
    try:
        response = goto_with_retry(page, url, timeout_ms=timeout_ms, retries=1)
        ensure_not_blocked(page, response)
        if response is not None and getattr(response, "status", 0) >= 400:
            raise RuntimeError(f"页面返回 HTTP {response.status}")
        page.wait_for_selector("h1, article.markdown-body", timeout=min(timeout_ms, 15000))
        detail["about"] = _first_text(page, ABOUT_SELECTORS)
        detail["readme_excerpt"] = _first_text(page, README_SELECTORS, max_chars)
        detail["languages"] = _all_texts(page, LANG_SELECTORS, 8)
        detail["tree"] = _all_texts(page, TREE_SELECTORS, 30)
        license_text = _first_text(page, LICENSE_SELECTORS, max_len=60)
        if re.fullmatch(
            r"(?:licen[cs]e)(?:\.\w+)?|view licen[cs]e|licen[cs]e file",
            license_text.strip(),
            flags=re.IGNORECASE,
        ):
            license_text = ""
        detail["license"] = license_text
        detail["forks"] = _counter(page, FORK_SELECTORS)
        detail["open_issues"] = _counter(page, ISSUE_SELECTORS)
        detail["fetch_status"] = "ok"
        if not detail["readme_excerpt"] and not detail["about"]:
            detail["fetch_error"] = "主页未找到 README 或 About 文本"
    except GitHubAccessBlocked:
        raise
    except Exception as exc:
        detail["fetch_status"] = "failed"
        detail["fetch_error"] = f"{type(exc).__name__}: {exc}"[:300]
    return detail


def read_repositories(
    repos: list[dict], headless: bool = False, max_chars: int = 0,
    timeout: int = 0, delay: float | None = None,
) -> list[dict]:
    """复用单个 Chrome 实例顺序访问主页；被限流后不再访问后续项目。"""
    if not repos:
        return []
    timeout_ms = (timeout or config.DETAIL_PAGE_TIMEOUT) * 1000
    delay = config.DETAIL_DELAY if delay is None else delay
    details = []
    seen = set()
    blocked_reason = ""
    with chrome_page(headless) as page:
        try:
            goto_with_retry(page, GITHUB_HOME, retries=1)
            ensure_not_blocked(page)
        except GitHubAccessBlocked as exc:
            reason = str(exc)[:300]
            all_failed = []
            for _ in repos:
                item = _empty_detail()
                item["fetch_error"] = reason
                all_failed.append(item)
            return all_failed
        except Exception:
            pass

        for index, repo in enumerate(repos):
            if blocked_reason:
                stopped = _empty_detail()
                stopped["fetch_error"] = blocked_reason
                details.append(stopped)
                continue
            if index and delay:
                time.sleep(delay)
            url = (repo.get("url") or "").strip()
            if not url or url in seen:
                skipped = _empty_detail()
                skipped["fetch_error"] = "缺少项目链接或链接重复"
                details.append(skipped)
                continue
            seen.add(url)
            try:
                details.append(read_repo(page, url, max_chars, timeout_ms))
            except GitHubAccessBlocked as exc:
                blocked = _empty_detail()
                blocked["fetch_error"] = str(exc)[:300]
                blocked_reason = blocked["fetch_error"]
                details.append(blocked)
    return details
