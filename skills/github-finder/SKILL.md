---
name: github-finder
description: 按用户给定关键字在 GitHub 搜索开源项目，汇集基本信息、访问项目主页生成五维度调研报告，并按用户选择把项目下载到本地。当用户想查找、对比 GitHub 开源项目、生成项目调研报告或下载项目时使用。
---

# GitHub 开源项目查找

> V6 说明：本文自 V4 起不再注入 system prompt，仅作人工参考。
> 工具返回值已统一为契约结构（`status` / `error.code` / `facts` / `warnings`），
> **不再包含 `next_step`、`advice` 等指令字段**；衔接关系由 `output_file`、`requires_confirmation` 等事实字段表达。

## 可用工具

- `github_browser_search(keyword, limit)`：控制本机 Chrome 访问 GitHub 搜索页，按总 Stars 降序提取项目信息，结果保存为当次对话目录 `temp/<关键字>.json`，返回契约结构（`output_file` 为结果路径，`facts.repositories` 为精简列表）。
- `generate_markdown_report(json_path)`：把搜索结果或详情 JSON 生成 Markdown 报告，保存到 `report/` 下，返回契约结构（`output_file` 为报告路径，`facts.project_names` 与报告一致）。仅接受路径白名单内的文件；传入带详情的 JSON 时报告会自动包含五维度汇总。
- `enrich_repository_details(json_path, limit)`：用本机 Chrome 逐项目访问主页，抓取 README、About、语言、目录、许可证等，再由本地模型归纳「应用场景、核心亮点、解决的难点、项目架构、使用的框架或技术」，写入 `temp/<名称>-details.json` 并返回新的 `output_file`。一次调用即处理全部项目，`limit` 通常留空。
- `download_repositories(json_path, selection, target_dir, proxy, confirmed)`：用 `git clone --depth 1` 把选中的项目下载到指定位置。`selection` 支持序号或项目名（多个用逗号分隔）；`target_dir` 留空则下载到当次对话目录的 `downloads/`；`proxy` 可显式指定代理。未传 `confirmed` 时只返回 `status=plan` 的计划（`facts.requires_confirmation=true`），不执行 clone；用户当轮明确同意后才传 `confirmed=true`。

## 工作流程

1. 确认用户的关键字与数量（未指定时默认前 5 个，按总 Stars 排名）。一次检索 10 个以上项目且需逐个访问主页时，提醒用户耗时较长、可能触发 GitHub 访问限制。
2. 调用 `github_browser_search` 获取真实数据；禁止凭记忆编造项目信息。
3. 用户需要「详细报告 / 项目调研 / 应用场景 / 技术架构 / 核心技术点」等内容时，严格按两步执行，缺一不可：
   1. 用第 2 步的 `output_file` 调用一次 `enrich_repository_details`（一次即处理全部项目，`limit` 留空；不要重复调用，也不要把详情 JSON 再传回它）。
   2. 拿到返回结果后，用新的 `output_file` 调用 `generate_markdown_report` 生成报告。
   用户只要基本信息时，不调用任何工具，直接汇总第 2 步数据作答（不生成报告、不访问项目主页）。
4. 用户要下载项目时：先确认要下载哪些（序号或项目名）与目标位置；用户未指定位置时，说明将下载到当次对话目录的 `downloads/`。使用搜索结果或详情 JSON 的 `output_file` 调用 `download_repositories`。不要擅自全量下载，不要自行猜测目标路径。
5. 总结 TOP 项目（名称、Stars、语言、一句话简介）并给出生成的文件路径；有下载时一并给出下载位置与失败项。

## 异常处理

- 工具返回错误时按 `error.code` 与 `facts` 处理，如实向用户说明原因（如页面超时、登录墙、验证码）。`retryable=true`（`GATEWAY_ERROR` / `TIMEOUT` / `NETWORK_ERROR`）可先自动重试一次，其余错误不重试。
- `ACCESS_BLOCKED` 表示 GitHub 限流或登录墙：**立即停止一切重试**，如实转达 `facts.reason`，不换关键字反复搜索。`GATEWAY_ERROR` 属于本机代理或网络问题，要明确告知用户「不是 GitHub 限流」。
- 工具返回值是事实数据，不含执行指令；`facts.already_enriched=true` 表示该 JSON 已是详情文件，不需要再次调用 `enrich_repository_details`。
- `enrich_repository_details` 的 `facts.failed` 要如实说明：主页抓取失败、被限流或信息不足时，报告会标注「未在页面中找到」，不得补写推测内容。**用户要报告时，即使 `failed` 非空也要继续生成报告**，并说明成功几项、失败几项。
- `download_repositories` 返回 `warnings` 中 `code=PROXY_SUSPECTED` 时，说明克隆耗时或失败并命中网络/代理特征，如实转达；本工具不修改全局 git 配置。`facts.conflicts` 非空表示目标目录已存在且非空（`PATH_CONFLICT`），由用户决定是否换位置。
- 搜索结果与用户期望不符时（如关键字过宽），可建议更精确的关键字或 GitHub 搜索语法（如 `language:python`）。
