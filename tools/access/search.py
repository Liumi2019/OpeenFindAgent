"""GitHub 站内搜索：UI 交互优先，URL 兜底，按 Stars 降序取前 N。"""

from __future__ import annotations

import re
import sys
from urllib.parse import quote

import config
from tools.perception.web import (
    GITHUB_HOME,
    BrowserTimeout,
    GitHubAccessBlocked,
    GitHubGatewayError,
    chrome_page,
    ensure_not_blocked,
    goto_with_retry,
)

from playwright.sync_api import TimeoutError as PlaywrightTimeout

RESULT_SELECTOR = "div[data-testid='results-list'] > div"
SEARCH_INPUT_SELECTORS = (
    "[role='dialog'] input[type='text']",
    "input[placeholder*='Search or jump']",
    "input#query-builder-test",
    "input[name='query']",
    "[role='combobox']",
    "dialog input[type='text']",
    "input[placeholder*='Search']",
    "input[name='q']",
    "textarea[name='q']",
    "input[type='text']",
)
SEARCH_TRIGGER_SELECTORS = (
    "button[aria-label*='Search or jump']",
    "button[aria-haspopup='dialog'][aria-label*='Search']",
    "[data-testid='search-button']",
    "button[aria-label='Search']",
    "button:has-text('Search or jump to')",
    "summary[aria-label*='Search']",
)
SORT_TRIGGER_SELECTORS = (
    "button:has-text('Sort')",
    "[data-testid='sort-menu-button']",
    "button[aria-label*='Sort']",
    "summary:has-text('Sort')",
)
SORT_STARS_SELECTORS = (
    "a[href*='s=stars'][href*='o=desc']",
    "a:has-text('Most stars')",
    "[role='menuitem']:has-text('Most stars')",
    "button:has-text('Most stars')",
)


def parse_stars(aria_label: str) -> int:
    match = re.search(r"([\d,]+)", aria_label or "")
    return int(match.group(1).replace(",", "")) if match else 0


def first_visible(page, selectors: tuple[str, ...], timeout_ms: int = 3000):
    for selector in selectors:
        try:
            locator = page.locator(selector).first
            if locator.count() == 0:
                continue
            if locator.is_visible(timeout=timeout_ms):
                return locator
        except Exception:
            continue
    return None


def _wait_for_search_field(page, timeout_ms: int) -> None:
    try:
        page.wait_for_selector(
            ", ".join(SEARCH_INPUT_SELECTORS), state="visible", timeout=timeout_ms
        )
    except Exception:
        pass


def _apply_stars_sort(page) -> bool:
    trigger = first_visible(page, SORT_TRIGGER_SELECTORS)
    if trigger is None:
        return False
    try:
        trigger.click(timeout=5000)
        option = first_visible(page, SORT_STARS_SELECTORS)
        if option is None:
            return False
        option.click(timeout=5000)
        page.wait_for_load_state(
            "domcontentloaded", timeout=config.SEARCH_RESULT_TIMEOUT * 1000
        )
        return True
    except Exception:
        return False


def _search_via_ui(page, keyword: str, sort_url: str) -> bool:
    goto_with_retry(page, GITHUB_HOME)
    ensure_not_blocked(page)
    try:
        page.wait_for_timeout(max(0, int(config.UI_SETTLE_DELAY * 1000)))
    except Exception:
        pass
    try:
        page.wait_for_selector("header, [role='banner'], qbsearch-input", timeout=8000)
    except Exception:
        pass

    field = first_visible(page, SEARCH_INPUT_SELECTORS)
    if field is None:
        trigger = first_visible(page, SEARCH_TRIGGER_SELECTORS)
        if trigger is not None:
            try:
                trigger.click(timeout=5000)
                _wait_for_search_field(page, 10000)
                field = first_visible(page, SEARCH_INPUT_SELECTORS)
            except Exception:
                field = None
    if field is None:
        raise RuntimeError(f"未找到 GitHub 站内搜索框，UI 搜索不可用（当前页面 {page.url}）")

    field.click(timeout=5000)
    field.press_sequentially(keyword, delay=max(0, int(config.UI_TYPE_DELAY * 1000)))
    field.press("Enter")
    try:
        page.wait_for_url(
            re.compile(r"/search(?:\?|$)"), timeout=config.SEARCH_RESULT_TIMEOUT * 1000
        )
    except Exception:
        pass
    ensure_not_blocked(page)

    sorted_ok = _apply_stars_sort(page)
    current = (page.url or "").lower()
    need_fallback = (
        not sorted_ok or "type=repositories" not in current or "s=stars" not in current
    )
    if need_fallback:
        goto_with_retry(page, sort_url)
        ensure_not_blocked(page)
    return need_fallback


def search_url(keyword: str) -> str:
    return f"https://github.com/search?q={quote(keyword)}&type=repositories&s=stars&o=desc"


def search_github(
    keyword: str, limit: int = 5, headless: bool = False, mode: str | None = None
) -> list[dict]:
    url = search_url(keyword)
    selected = (mode or config.SEARCH_MODE).strip().lower()
    with chrome_page(headless) as page:
        if selected == "ui":
            try:
                used_fallback = _search_via_ui(page, keyword, url)
                if used_fallback:
                    print(
                        "站内搜索已提交；排序控件不可用，已在同一会话内打开 Stars 排序结果页。",
                        file=sys.stderr,
                    )
            except GitHubAccessBlocked:
                raise
            except Exception as exc:
                print(
                    f"站内搜索交互不可用（{type(exc).__name__}: {exc}），回退为直接打开搜索 URL。",
                    file=sys.stderr,
                )
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=5000)
                except Exception:
                    pass
                response = goto_with_retry(page, url)
                ensure_not_blocked(page, response)
        else:
            response = goto_with_retry(page, url)
            ensure_not_blocked(page, response)

        try:
            page.wait_for_selector(
                RESULT_SELECTOR, timeout=config.SEARCH_RESULT_TIMEOUT * 1000
            )
        except PlaywrightTimeout as exc:
            ensure_not_blocked(page)
            raise BrowserTimeout(
                f"GitHub 搜索结果未出现（等待 {config.SEARCH_RESULT_TIMEOUT}s 超时，页面无明确拦截提示）",
                facts={"stage": "results", "elapsed_s": config.SEARCH_RESULT_TIMEOUT},
            ) from exc
        items = page.locator(RESULT_SELECTOR)
        results = []
        for i in range(min(limit, items.count())):
            item = items.nth(i)
            link = item.locator("h3 a").first
            href = link.get_attribute("href")
            star_link = item.locator("a[href$='/stargazers']").first
            lang = item.locator("span[aria-label$='language']")
            updated = item.locator("li div[title]")
            results.append(
                {
                    "rank": i + 1,
                    "name": link.inner_text().strip(),
                    "url": f"https://github.com{href}",
                    "stars": parse_stars(star_link.get_attribute("aria-label")),
                    "stars_display": star_link.inner_text().strip(),
                    "description": item.locator("h3 + div").inner_text().strip(),
                    "language": lang.first.inner_text().strip() if lang.count() else "未知",
                    "topics": item.locator("a[href^='/topics/']").all_inner_texts(),
                    "updated": updated.first.get_attribute("title") if updated.count() else "",
                }
            )
        return results
