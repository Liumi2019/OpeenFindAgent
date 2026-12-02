"""读取搜索结果 JSON，汇总生成 Markdown 报告。

V2：项目带 detail（主页详情）或 analysis（五维度汇总）时追加小节；
两者均缺失时输出与 V1 完全一致。
"""

import argparse
import json
import re
import sys
from datetime import datetime, timezone

from agent.prompts import NOT_FOUND_TEXT

ANALYSIS_SECTIONS = (
    ("应用场景", "应用场景"),
    ("核心亮点", "核心亮点"),
    ("解决的难点", "解决的难点"),
    ("项目架构", "项目架构"),
    ("框架与技术", "使用的框架或技术"),
)
NOT_FOUND = NOT_FOUND_TEXT


def _inline(value) -> str:
    """折叠换行并转义表格竖线，保证 Markdown 语法合法。"""
    return str(value or "").replace("|", "\\|").replace("\n", " ").strip()


def format_date(value: str) -> str:
    if not value:
        return "未知"
    return value[:10] if re.match(r"\d{4}-\d{2}-\d{2}", value) else value


def render_report(data: dict) -> str:
    keyword = data["keyword"]
    repos = data["repositories"]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    lines = [
        f"# GitHub 开源项目搜索报告：{keyword}",
        "",
        f"- 生成时间：{now}",
        f"- 收录项目数：{len(repos)}",
        "",
        "## 项目概览",
        "",
        "| 项目 | Stars | Forks | 语言 | 许可证 | 简介 |",
        "| --- | ---: | ---: | --- | --- | --- |",
    ]
    for repo in repos:
        desc = repo.get("description", "").replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| [{repo['name']}]({repo['url']}) | {repo.get('stars', 0)} | {repo.get('forks', '—')} "
            f"| {repo.get('language', '未知')} | {repo.get('license', '—')} | {desc} |"
        )

    lines += ["", "## 项目详情", ""]
    for i, repo in enumerate(repos, 1):
        lines += [
            f"### {i}. [{repo['name']}]({repo['url']})",
            "",
            repo.get("description") or "（暂无简介）",
            "",
            f"- Stars：{repo.get('stars', 0)}，Forks：{repo.get('forks', '—')}，开放 Issue：{repo.get('open_issues', '—')}",
            f"- 语言：{repo.get('language', '未知')}，许可证：{repo.get('license', '—')}",
            f"- 创建时间：{format_date(repo.get('created_at', ''))}，最近更新：{format_date(repo.get('updated_at') or repo.get('updated', ''))}",
        ]
        if repo.get("topics"):
            lines.append(f"- 主题标签：{', '.join(repo['topics'])}")

        detail = repo.get("detail")
        if isinstance(detail, dict):
            if detail.get("about"):
                lines.append(f"- 项目主页介绍：{_inline(detail['about'])}")
            if detail.get("languages"):
                lines.append(f"- 主要语言：{_inline(', '.join(map(str, detail['languages'])))}")
            if detail.get("tree"):
                lines.append(f"- 根目录结构：{_inline(', '.join(map(str, detail['tree'][:15])))}")
            if detail.get("fetch_status") == "failed":
                lines.append(f"- 项目主页详情：抓取失败（{_inline(detail.get('fetch_error'))}）")

        analysis = repo.get("analysis")
        if isinstance(analysis, dict):
            lines += ["", "#### 汇总介绍", ""]
            if analysis.get("status") != "ok" and analysis.get("error"):
                lines += [f"> 说明：{_inline(analysis['error'])}", ""]
            for key, label in ANALYSIS_SECTIONS:
                lines.append(f"- **{label}**：{_inline(analysis.get(key) or NOT_FOUND)}")
        lines.append("")

    return "\n".join(lines)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="将 GitHub 搜索结果 JSON 生成 Markdown 报告")
    parser.add_argument("input", help="search_github.py 输出的 JSON 文件")
    parser.add_argument("-o", "--output", help="报告输出路径（默认打印到 stdout）")
    args = parser.parse_args()

    with open(args.input, encoding="utf-8") as f:
        data = json.load(f)

    report = render_report(data)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(report)
        print(f"报告已写入 {args.output}")
    else:
        print(report)


if __name__ == "__main__":
    main()