"""批量访问 GitHub 项目主页，提取详细介绍与可见元数据（Playwright + 本机 Chrome）。

能力实现层：不依赖 LangGraph，可独立 CLI 运行（需从项目根执行）：
    python -m tools.repo_detail <搜索结果.json> --limit 3 -o details.json

按 V1 基本要求，访问 GitHub 一律通过 Playwright 控制本机 Chrome，
不使用 HTTP 请求直接解析页面。单个项目失败不影响其余项目。
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import config  # noqa: E402  须早于第三方库：config 导入时完成代理环境初始化
from tools.browser_access import (  # noqa: E402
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
    """按候选顺序取第一个非空文本；GitHub 页面结构变动时逐项降级。"""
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
    """按候选顺序收集去重后的短文本（语言分布、根目录条目）。"""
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
    """GitHub 计数器：title 给精确值，可见文本可能是 12.3k 这样的缩写。"""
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


def fetch_repo_detail(page, url: str, max_chars: int = 0, timeout_ms: int = 0) -> dict:
    """在已打开的页面上访问单个项目主页，返回结构化详情；失败时如实记录原因。"""
    max_chars = max_chars or config.DETAIL_MAX_CHARS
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


def fetch_repo_details(
    repos: list[dict], headless: bool = False, max_chars: int = 0,
    timeout: int = 0, delay: float | None = None,
) -> list[dict]:
    """复用单个 Chrome 实例顺序访问主页；项目间节流，被限流后不再访问后续项目。

    返回与 repos 等长的详情列表，未访问的项目标记为 failed 并带上限流原因。
    """
    if not repos:
        return []
    timeout_ms = (timeout or config.DETAIL_PAGE_TIMEOUT) * 1000
    delay = config.DETAIL_DELAY if delay is None else delay
    details = []
    seen = set()
    blocked_reason = ""
    with chrome_page(headless) as page:
        # 先打开首页建立会话 cookie，再访问项目主页，Referer 链更接近真人浏览。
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
            pass  # 首页只用于建立会话，失败不阻断项目页访问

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
                details.append(fetch_repo_detail(page, url, max_chars, timeout_ms))
            except GitHubAccessBlocked as exc:
                blocked = _empty_detail()
                blocked["fetch_error"] = str(exc)[:300]
                blocked_reason = blocked["fetch_error"]
                details.append(blocked)
    return details


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="批量访问 GitHub 项目主页提取详情")
    parser.add_argument("input", help="github_browser_search 产出的搜索结果 JSON")
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 个项目（默认全部）")
    parser.add_argument("--headless", action="store_true", help="无头模式运行 Chrome")
    parser.add_argument("-o", "--output", help="详情列表保存为 JSON 文件")
    args = parser.parse_args()

    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    repos = data.get("repositories", [])
    if args.limit > 0:
        repos = repos[: args.limit]
    details = fetch_repo_details(repos, headless=args.headless)
    for repo, detail in zip(repos, details):
        print(
            f"{repo.get('name', '?')}: {detail['fetch_status']} | README {len(detail['readme_excerpt'])} 字"
            f" | 语言 {len(detail['languages'])} 项 | 目录 {len(detail['tree'])} 项"
            f" | {detail['fetch_error']}"
        )
    if args.output:
        merged = {
            "keyword": data.get("keyword", ""),
            "count": len(repos),
            "repositories": [{**repo, "detail": detail} for repo, detail in zip(repos, details)],
        }
        Path(args.output).write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"合并详情已保存到 {args.output}（可直接传给 repo_analyzer / make_report / repo_download）")


if __name__ == "__main__":
    main()
