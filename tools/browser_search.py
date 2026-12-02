"""控制本机 Chrome 浏览器访问 GitHub 搜索开源项目，按总 Stars 排序提取基本信息。

默认走「站内搜索框交互」：先打开 GitHub 首页建立会话，在页面搜索框里逐字输入关键字
并提交，再按 Stars 排序；页面控件不可用或交互异常时回退为直接打开搜索 URL。
两种模式都使用真实 Chrome，不用 HTTP 请求解析页面。
"""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import quote

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import config  # noqa: E402  须早于第三方库：config 导入时完成代理环境初始化
from tools.browser_access import (  # noqa: E402
    GITHUB_HOME,
    BrowserTimeout,
    GitHubAccessBlocked,
    GitHubGatewayError,
    chrome_page,
    ensure_not_blocked,
    goto_with_retry,
)

from playwright.sync_api import TimeoutError as PlaywrightTimeout  # noqa: E402

RESULT_SELECTOR = "div[data-testid='results-list'] > div"
# 实测未登录首页没有静态搜索框：点击「Search or jump to」按钮后，前端异步注入
# [role='dialog'] > input[type='text'][placeholder='Search or jump to...'][role='combobox']。
# 把命中真实 DOM 的候选放前面，避免逐项等待超时。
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
    """按候选顺序返回第一个可见 locator；先用 count 快速跳过页面上不存在的控件。"""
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
    """搜索对话框由前端异步注入，等待其中任一候选输入框变为可见。"""
    try:
        page.wait_for_selector(
            ", ".join(SEARCH_INPUT_SELECTORS),
            state="visible",
            timeout=timeout_ms,
        )
    except Exception:
        pass


def _apply_stars_sort(page) -> bool:
    """通过结果页的排序控件选择「Most stars」；控件不可用时返回 False。"""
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
    """首页建会话 → 搜索框逐字输入 → 提交 → 按 Stars 排序。

    返回是否在同一会话内使用了排序 URL 兜底（供日志观察）。
    """
    goto_with_retry(page, GITHUB_HOME)
    ensure_not_blocked(page)
    # 未登录首页的搜索按钮需完成前端水合才可点击，点击后对话框也是异步注入的；
    # 停留片刻再操作，同时更接近真人打开页面后的行为。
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
        raise RuntimeError(
            f"未找到 GitHub 站内搜索框，UI 搜索不可用（当前页面 {page.url}）"
        )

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
        not sorted_ok
        or "type=repositories" not in current
        or "s=stars" not in current
    )
    if need_fallback:
        # 同一会话内导航到 GitHub 自己生成的等价排序结果页，保证 V1 的 Stars 排名语义。
        goto_with_retry(page, sort_url)
        ensure_not_blocked(page)
    return need_fallback


def search_github(
    keyword: str, limit: int = 5, headless: bool = False, mode: str | None = None
) -> list[dict]:
    url = f"https://github.com/search?q={quote(keyword)}&type=repositories&s=stars&o=desc"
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
                # 等待首页可能仍在进行的重定向结束，避免两次导航互相打断。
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
            # 结果列表没出现时再查一次拦截页，避免把限流误报成普通网络超时。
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


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="用 Chrome 在 GitHub 按 Stars 排名搜索开源项目")
    parser.add_argument("keyword", nargs="?", default="播放器", help="搜索关键字（默认：播放器）")
    parser.add_argument("--limit", type=int, default=5, help="提取前 N 个项目（默认 5）")
    parser.add_argument("--headless", action="store_true", help="无头模式运行 Chrome")
    parser.add_argument(
        "--search-mode", choices=("ui", "url"), default=None,
        help="搜索方式：ui 走站内搜索框交互（默认），url 直接打开搜索 URL",
    )
    parser.add_argument("-o", "--output", help="结果保存为 JSON 文件")
    args = parser.parse_args()

    try:
        results = search_github(args.keyword, args.limit, args.headless, args.search_mode)
    except GitHubGatewayError as exc:
        print(f"代理/网关错误：{exc}", file=sys.stderr)
        sys.exit(1)
    except GitHubAccessBlocked as exc:
        print(f"GitHub 访问被限制：{exc}", file=sys.stderr)
        sys.exit(1)
    except (PlaywrightTimeout, RuntimeError) as exc:
        print(f"页面加载超时：{exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"浏览器访问失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)

    print(f"关键字「{args.keyword}」GitHub 总 Stars 排名前 {len(results)} 的开源项目：\n")
    for repo in results:
        print(f"{repo['rank']}. {repo['name']}  ★ {repo['stars']}（{repo['stars_display']}）")
        print(f"   简介: {repo['description']}")
        print(f"   语言: {repo['language']}  更新时间: {repo['updated']}")
        print(f"   链接: {repo['url']}")
        if repo["topics"]:
            print(f"   标签: {', '.join(repo['topics'])}")
        print()

    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump({"keyword": args.keyword, "repositories": results}, f, ensure_ascii=False, indent=2)
        print(f"结果已保存到 {args.output}")


if __name__ == "__main__":
    main()
