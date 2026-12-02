---
name: github-finder
description: 按用户给定关键字在 GitHub 搜索开源项目，汇集基本信息、访问项目主页生成五维度调研报告，并按用户选择把项目下载到本地。当用户想查找、对比 GitHub 开源项目、生成项目调研报告或下载项目时使用。
---

# GitHub 开源项目查找

## 可用工具

- `github_browser_search(keyword, limit)`：控制本机 Chrome 访问 GitHub 搜索页，按总 Stars 降序提取项目信息，结果保存为当次对话目录 `temp/<关键字>.json`，返回完整 JSON（含 `output_file` 路径）。
- `generate_markdown_report(json_path)`：把搜索结果或详情 JSON 生成 Markdown 报告，保存到 `report/` 下，返回报告路径。仅接受 `output/` 目录内的文件；传入带详情的 JSON 时报告会自动包含五维度汇总。
- `enrich_repository_details(json_path, limit)`：用本机 Chrome 逐项目访问主页，抓取 README、About、语言、目录、许可证等，再由本地模型归纳「应用场景、核心亮点、解决的难点、项目架构、使用的框架或技术」，写入 `temp/<名称>-details.json` 并返回新的 `output_file`。一次调用即处理全部项目，`limit` 通常留空。
- `download_repositories(json_path, selection, target_dir, proxy)`：用 `git clone --depth 1` 把选中的项目下载到指定位置。`selection` 支持序号或项目名（多个用逗号分隔）；`target_dir` 留空则下载到当次对话目录的 `downloads/`；`proxy` 可显式指定代理。

## 工作流程

1. 确认用户的关键字与数量（未指定时默认前 5 个，按总 Stars 排名）。一次检索 10 个以上项目且需逐个访问主页时，提醒用户耗时较长、可能触发 GitHub 访问限制。
2. 调用 `github_browser_search` 获取真实数据；禁止凭记忆编造项目信息。
3. 用户需要「详细报告 / 项目调研 / 应用场景 / 技术架构 / 核心技术点」等内容时，严格按两步执行，缺一不可：
   1. 用第 2 步的 `output_file` 调用一次 `enrich_repository_details`（一次即处理全部项目，`limit` 留空；不要重复调用，也不要把详情 JSON 再传回它）。
   2. 拿到返回结果后，按其中的 `next_step`，用新的 `output_file` 调用 `generate_markdown_report` 生成报告。
   用户只要基本信息时，跳过第 1 步，直接用第 2 步的 `output_file` 调用 `generate_markdown_report`。
4. 用户要下载项目时：先确认要下载哪些（序号或项目名）与目标位置；用户未指定位置时，说明将下载到当次对话目录的 `downloads/`。使用搜索结果或详情 JSON 的 `output_file` 调用 `download_repositories`。不要擅自全量下载，不要自行猜测目标路径。
5. 总结 TOP 项目（名称、Stars、语言、一句话简介）并给出生成的文件路径；有下载时一并给出下载位置与失败项。

## 异常处理

- 工具返回错误时，如实向用户说明原因（如页面超时、登录墙、验证码），不要重试超过 2 次。
- 错误中出现「异常访问 / 限流 / 登录墙 / GitHub 判定 / 代理·网关错误 / HTTP 504」等字样时，**立即停止一切重试**，把错误中的建议原文（等待数分钟、减少项目数量、检查代理、登录 GitHub）转达用户；不要换关键字或反复搜索，这会加剧 GitHub 限流。网关 5xx 属于本机代理或网络问题，要明确告知用户「不是 GitHub 限流」。
- 工具返回值中的 `next_step` 是必须执行的下一步指令；`already_enriched=true` 表示已丰富过，应直接生成报告，不要再次调用 `enrich_repository_details`。
- `enrich_repository_details` 返回的 `failed` 项目要如实说明：主页抓取失败、被限流或信息不足时，报告会标注「未在页面中找到」，不得补写推测内容。**即使 `failed` 非空、`ok` 为 0，也必须继续执行 `next_step` 生成报告**，不要因为部分失败就跳过报告。
- `download_repositories` 返回 `timeout`、网络错误、`slow` 或 `advice` 时，把代理配置建议原样转达用户，不要擅自修改全局 git 配置；目标目录已存在且非空被拒绝时，请用户换一个位置。
- 搜索结果与用户期望不符时（如关键字过宽），可建议更精确的关键字或 GitHub 搜索语法（如 `language:python`）。
