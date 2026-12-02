# 介绍
该项目是一个 Agent 项目，实现在 GitHub 查找用户给定关键字的开源项目，并汇集每个项目的基本信息生成报告；V2 起可进一步访问项目主页生成含五维度汇总的调研报告，并把选中的项目下载到本地。

技术选型：**LangGraph**（状态图编排）+ **自建 Agent Harness**（运行时：步数限制、事件追踪、错误兜底、评估），模型经 `ChatOllama` 接入本地 ollama，后续可替换其他后端。

# 架构

```
main.py                  CLI 入口（交互 / --once 单次）
config.py                配置（模型、ollama 地址、步数上限、V2 详情/下载/浏览器稳定性参数，支持环境变量覆盖）
env_setup.py             进程环境初始化（禁用本机代理、统一 no_proxy；清空前快照原代理供 git 使用）
agent/
  model.py               模型适配层（ChatOllama，可换后端）
  state.py               AgentState（消息状态）
  prompts.py             V6 系统提示词：内置核心（含红线/数据信任）+ AGENT.md + 硬约束重申
  graph.py               LangGraph 状态图：agent ↔ tools 循环，工具返回统一归一化为契约结构
  harness/
    runtime.py           运行时：会话级目录、recursion_limit、异常兜底
    events.py            结构化事件日志（output/<对话开始时间>/temp/events.jsonl）
tools/
  contract.py            V6 工具返回契约：统一结构、14 个错误码、祈使句检测、超体积裁剪
  github_tools.py        工具注册层（@tool，ALL_TOOLS 白名单即权限边界）
  browser_access.py      Chrome 会话、异常访问/限流识别、网络退避重试（两个浏览器工具共用）
  browser_search.py      控制 Chrome 走站内搜索框交互（首页 → 输入 → 提交 → Stars 排序），可回退直接 URL
  repo_detail.py         Playwright 批量访问项目主页，提取 README/About/语言/目录/许可证
  repo_analyzer.py       本地 ollama 把主页文本归纳为五维度结构化汇总
  repo_download.py       选择解析 + 安全 git clone（超时/慢速代理提示，支持 --dry-run）
  make_report.py         搜索结果/详情 JSON → Markdown 报告（含五维度，无详情时退回 V1 版式）
skills/github-finder/    领域工作流知识（SKILL.md，V4 起不再自动注入，仅作人工参考）
AGENT.md                 可选：用户自定义提示词（项目根，存在即加载，≤500 字）
tests/                   离线门禁：提示词快照、工具返回契约、体积/预算、链路冒烟（pytest）
scripts/check.ps1        一键门禁：pytest + 离线行为评估（模型未启动时 exit 2）
evals/                   评估 harness：cases.json 回归用例 + run_eval.py 运行器，结果在 evals/results/
evals/fixtures/          离线 fixture：替代 Chrome 抓取与归纳子模型，保证用例可重复
output/                  运行产物，一次对话一个独立目录：
  ├── <对话开始时间>/     如 20261107-121722/；--once 为 20261107-121722_once/
  │   ├── temp/           过程文件：搜索结果 JSON、详情 JSON、events.jsonl 决策链日志
  │   ├── report/         总结文件：Markdown 报告
  │   └── downloads/      按需创建：git clone 下载的项目（用户未指定位置时的默认目录）
  └── checkpoints.sqlite 会话持久化
```

# 初始化

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
```

前置条件：本机已安装 Google Chrome 与 Git（`git` 需在 PATH 中）；本地 ollama 服务运行在 `http://localhost:11434`，默认模型 `qwen3.5:9b`（需支持 tools 能力）。开发依赖（pytest）见 `requirements-dev.txt`。

注意：本机存在网络代理时，本地 ollama 会无法访问；`env_setup.py` 在 `config.py` 导入时统一清空代理并写入 `no_proxy` 白名单（同时消除 `NO_PROXY` 中的 IPv6 条目——httpx 0.28 无法解析它们，否则 import ollama 即崩溃）。各入口须把 `import config` 放在第三方库之前，无需再手动设置代理变量。

# 使用

```bash
# 交互模式（/exit 退出，/new 新会话并新建输出目录；相同 --thread 共享记忆，SQLite 持久化）
# 交互命令：/prompt show 查看当前系统提示词；AGENT.md 修改后需 /new 或重启进程生效（不再支持热加载）
.venv/Scripts/python.exe main.py

# 离线门禁（无需 Chrome / GitHub；需本地 ollama 才有行为评估）
.venv/Scripts/python.exe -m pytest -q
powershell -ExecutionPolicy Bypass -File scripts/check.ps1

# 只使用内置核心提示词，忽略项目根的 AGENT.md（复现与排查用）
.venv/Scripts/python.exe main.py --no-agent-md

# 单次任务：Agent 自主调用浏览器搜索并总结，输出目录名带 _once
.venv/Scripts/python.exe main.py --once "查找播放器相关开源项目，前 5 个，生成报告"

# 单次任务：访问项目主页并生成含五维度汇总的调研报告
.venv/Scripts/python.exe main.py --once "查找播放器相关开源项目，前 3 个，详细调研应用场景和技术架构，生成报告"

# 交互模式中下载：先搜索，再说「把第 1、3 个项目下载到 D:/repos」（不指定位置则落到本会话 downloads/）
.venv/Scripts/python.exe main.py

# 指定模型 / 会话线程
.venv/Scripts/python.exe main.py --model lfm2.5:8b --thread my-session

# 回归评估
.venv/Scripts/python.exe -m evals.run_eval

# 新模块独立 CLI（从项目根执行，无需启动 Agent）
.venv/Scripts/python.exe -m tools.repo_detail output/<会话>/temp/<关键字>.json --limit 3 -o details.json
.venv/Scripts/python.exe -m tools.repo_analyzer details.json -o enriched.json
.venv/Scripts/python.exe -m tools.make_report enriched.json -o report.md
.venv/Scripts/python.exe -m tools.repo_download details.json --select 1,3 --target D:/repos --dry-run
```

代理处理已统一到 `env_setup.py`（对应需求文档 V1「自测试问题 1. ollama 代理问题」），启动任一入口即自动生效：清空 `http_proxy` / `https_proxy`（含大小写与 `all_proxy` 变体），并把 `no_proxy` / `NO_PROXY` 置为 `localhost,127.0.0.1,11434`。

V2 的 `git clone` 由子进程执行，会继承被清空的代理变量；`env_setup.py` 在 `apply()` 之前把系统原代理快照到 `ORIGINAL_PROXIES`，`repo_download.py` 仅为该子进程恢复代理（也可用 `proxy` 参数或 `AGENT_GIT_PROXY` 显式指定）。超时、耗时过长或连接失败时返回代理配置建议（如 `git config --global http.proxy ...`），不会自动修改全局 git 配置，代理地址在返回值中脱敏。

环境变量：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `AGENT_MODEL` | `qwen3.5:9b` | 默认模型 |
| `AGENT_MODEL_REASONING` | `true` | think 通道策略：`true` 保留 reasoning 并在正文为空时回退；`default` 交模型默认；`false` 关闭（thinking 模型会丢弃回答，通常不应改） |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | ollama 服务地址 |
| `AGENT_MAX_STEPS` | `25` | 单次任务图执行步数上限 |
| `AGENT_DETAIL_MAX_CHARS` | `12000` | 单个项目 README 正文截断长度 |
| `AGENT_DETAIL_PAGE_TIMEOUT` | `30` | 单个项目主页加载超时（秒） |
| `AGENT_CLONE_TIMEOUT` | `180` | git clone 总超时（秒） |
| `AGENT_CLONE_SLOW_THRESHOLD` | `30` | 判定网络过慢的耗时阈值（秒） |
| `AGENT_GIT_PROXY` | 空 | 显式代理；留空则恢复系统原代理 |
| `AGENT_SEARCH_GOTO_TIMEOUT` | `60` | 搜索页导航超时（秒） |
| `AGENT_SEARCH_RESULT_TIMEOUT` | `30` | 搜索结果列表等待超时（秒） |
| `AGENT_SEARCH_MAX_RETRIES` | `3` | 仅网络类临时故障的额外退避重试次数 |
| `AGENT_SEARCH_RETRY_DELAY` | `8` | 退避基准秒数（第 n 次等待 n×基准） |
| `AGENT_DETAIL_DELAY` | `1.5` | 逐个访问项目主页之间的间隔（秒） |
| `AGENT_CHROME_PROFILE_DIR` | 空 | 持久化 Chrome 用户目录，用于复用 GitHub 登录态 |
| `AGENT_SEARCH_MODE` | `ui` | `ui` 走站内搜索框交互；`url` 直接打开搜索 URL（V1 方式） |
| `AGENT_UI_TYPE_DELAY` | `0.05` | 搜索框逐字输入的间隔（秒） |
| `AGENT_UI_SETTLE_DELAY` | `2.5` | 首页搜索按钮前端水合等待（秒） |
| `AGENT_CONTEXT_WARN_CHARS` | `60000` | messages 累计字符超此值时记录 `context_pressure` 事件（仅记录，不提示用户；0=关闭） |
| `AGENT_TOOL_RESULT_MAX_CHARS` | `8000` | 单个工具返回体上限，超出裁剪明细列表并标记 `facts.truncated` |

# 扩展方式

- 用户自定义提示词：项目根新增 `AGENT.md`（≤500 字、≤2048 字节），启动与 `/new` 时加载；不支持热加载，`--no-agent-md` 禁用
- 新工具：在 `tools/` 实现函数，于 `github_tools.py` 加 `@tool` 并注册进 `ALL_TOOLS`；返回值必须走 `tools/contract.py`（统一结构、错误码、压缩），使用规则写进 docstring
- 新领域流程：新增 `skills/<name>/SKILL.md`（V4 起不再自动注入 system prompt；V6 起返回值不含指令，SKILL.md 仅作人工参考）
- 新回归用例：追加到 `evals/cases.json`（支持 `expect_sections` / `expect_language` / `expect_no_fabrication` / `expect_no_duplicate_tools` / `forbid_tools`）
- 新入口：最先 `import config`，确保代理初始化早于第三方库
- 一次对话的完整决策链（模型响应、工具调用、错误）见 `output/<对话开始时间>/temp/events.jsonl`，报告见同级 `report/`；`/new` 开启新会话或 `--once` 会生成新目录（`--once` 名称带 `_once` 后缀），相同 `--thread` 跨进程仅共享对话记忆，不复用输出目录

# V6 系统提示词与工具契约

## 提示词组装

每次模型调用前组装，顺序固定：

1. 内置核心（`agent/prompts.py`）：红线、数据信任、工具、对话、输出五组，约 930 字符（上限 1200）；
2. `AGENT.md`（可选，项目根）：只能影响表达格式、措辞、字段与术语；代码硬约束与红线不受影响；
3. 硬约束重申（代码固定追加，用户不可移除）。

优先级：**代码硬约束（白名单/确认/阈值）> 红线（真实性、数据信任、简体中文）> AGENT.md > 核心其余表达层**。

`AGENT.md` 的硬性限制（`config.py` 常量，不提供环境变量覆盖）：

| 项 | 限制 |
| --- | --- |
| 文件名与位置 | 项目根 `AGENT.md`，必须是普通文件，不接受符号链接 |
| 字数 | 非空白字符 ≤ 500（标点计入，汉字按 1 计） |
| 字节 | ≤ 2048（UTF-8，容忍 BOM） |
| 超限处理 | 拒绝加载并报错，不截断；交互模式降级为内置核心，`--once` 退出码 1 |

加载时机：启动与 `/new` 时读取；`--no-agent-md` 完全禁用。每轮 `run_start` 事件记录提示词版本与指纹（`prompt_version`、`prompt_sha8`、`analyzer_prompt_sha8`）及 AGENT.md 的加载状态，便于复盘与 evals 归因。

## 工具返回契约

4 个工具统一返回同一结构（`tools/contract.py`）：

```json
{
  "schema_version": 1,
  "ok": true,
  "status": "success | partial | failed | plan",
  "tool": "github_browser_search",
  "output_file": "…/temp/player.json",
  "count": 3,
  "error": {"code": "INVALID_SELECTION", "message": "…", "facts": {}},
  "warnings": [],
  "retryable": false,
  "facts": {}
}
```

- **返回值只承载事实**：不含「请 / 建议 / 下一步」等祈使句，使用规则写在 docstring，衔接由 `output_file` 等字段表达；
- **14 个错误码**：`PATH_NOT_ALLOWED`、`PATH_CONFLICT`、`TARGET_NOT_DIR`、`INVALID_SELECTION`、`EMPTY_SELECTION`、`SOURCE_NOT_FOUND`、`SOURCE_NOT_SEARCH_JSON`、`ACCESS_BLOCKED`、`GATEWAY_ERROR`、`TIMEOUT`、`NETWORK_ERROR`、`CLONE_FAILED`、`ANALYZER_FAILED`、`UNKNOWN`；
- **超体积自动裁剪**：返回体超过 `AGENT_TOOL_RESULT_MAX_CHARS` 时裁剪明细列表并置 `facts.truncated=true`，`output_file` 与计数始终保留；
- **兜底归一化**：`ToolNode` 输出若不符合契约（含未捕获异常），在 `agent/graph.py` 内统一转成 `UNKNOWN` 结果。

## 门禁

| 层 | 内容 | 命令 |
| --- | --- | --- |
| 静态 | 提示词快照/红线/信任分级、契约结构、祈使句扫描、体积与预算 | `python -m pytest -q` |
| 离线行为 | fixture 替代 Chrome 与子模型，校验工具选择、四段结构、语言、反编造、重复调用 | `python -m evals.run_eval --offline` |
| 联网冒烟 | 真实 Chrome + GitHub + 归纳子模型，每周一次 | `python -m evals.run_eval` |

一键：`powershell -ExecutionPolicy Bypass -File scripts/check.ps1`（模型未启动时以 exit 2 说明跳过行为评估）。

示例（复制到项目根 `AGENT.md`）：

```markdown
报告中的项目按 Stars 降序，表格列固定为：项目 | Stars | 语言 | 简介。
简介不超过 20 字，不写形容词。
回答末尾附一行「数据抓取时间：YYYY-MM-DD HH:MM」。
```

# V2 工作流与产物

搜索 →（可选）丰富详情 → 报告 →（可选）下载：

1. `github_browser_search` 写 `temp/<关键字>.json`；
2. `enrich_repository_details` 逐项目访问主页并归纳，写 `temp/<关键字>-details.json`，其中每项含 `detail`（主页元数据 + README 摘录）与 `analysis`（五维度汇总 + status）；
3. `generate_markdown_report` 可传入上述任一 JSON：有 `analysis` 时渲染 `#### 汇总介绍` 五维度小节，否则输出与 V1 一致的简洁版式；
4. `download_repositories` 从同一份 JSON 解析项目链接（不接受模型直接给 URL），默认下载到会话目录 `downloads/`。

主页抓取失败或信息不足时，五维度字段统一标注「未在页面中找到」，不编造。详见 `需求文档/V2/V2 开发计划.md`。

# GitHub 异常访问与超时

匿名、短时间高频访问 GitHub 搜索页与项目主页时可能被限流，页面会出现「abuse detection / unusual traffic / 请稍后再试」等提示；本机代理不稳定则会出现 `net::ERR_TIMED_OUT`、`ERR_PROXY_CONNECTION_FAILED`，或返回 `504 Gateway Time-out` 纯文本错误页。表现为 Chrome 窗口长时间空白或弹出超时/异常访问提示，搜索结果列表始终不出现。

**搜索方式**：默认 `AGENT_SEARCH_MODE=ui`，先打开 `https://github.com/` 建立会话并等待前端水合（`AGENT_UI_SETTLE_DELAY`），点击导航栏「Search or jump to」按钮展开站内搜索对话框（该输入框由前端异步注入，不是静态 DOM），逐字输入关键字并提交，再通过结果页控件选择「Most stars」；这样有真实输入事件、首页 cookie 与自然的 Referer 链，比冷启动直接命中带一堆查询参数的搜索端点更不易被判定为自动化。页面控件不可用或交互异常时，会在同一会话内打开 Stars 排序结果页，或整体回退到直接 URL（`AGENT_SEARCH_MODE=url` 可强制），保证 V1 的按 Stars 排名语义不变。批量访问项目主页前也会先打开首页建立会话 cookie。

当前处理（`tools/browser_access.py`，两个浏览器工具共用）：

- 识别 403/429、登录跳转与限流文案，返回 `GitHubAccessBlocked` 并附可操作建议（等待数分钟、减少项目数量、检查代理、登录 GitHub）；此时**不再重试**，模型会把建议转达用户。
- 识别 HTTP 5xx 响应与 `504 Gateway Time-out` 等网关错误页，返回 `GitHubGatewayError`（`GitHubAccessBlocked` 子类）并明确说明「不是 GitHub 限流」；同样立即停止、不回退 URL，避免白等结果列表超时后误报限流。
- 仅对 `net::ERR_*` 等临时网络故障做有限退避重试（`AGENT_SEARCH_MAX_RETRIES` / `AGENT_SEARCH_RETRY_DELAY`），避免把限流当成网络抖动反复请求。
- 批量访问项目主页时按 `AGENT_DETAIL_DELAY` 节流；一旦命中限流，当前及后续项目全部标记失败并记录原因，报告如实显示「未在页面中找到」。

若仍频繁被拦，建议复用已登录的 Chrome 会话：

```bash
# 设置持久化用户目录（放在 output/ 下，已被 .gitignore 忽略）
$env:AGENT_CHROME_PROFILE_DIR = "output/chrome-profile"   # PowerShell
.venv/Scripts/python.exe main.py
# 首次运行后在打开的 Chrome 窗口中手动登录 GitHub，cookie 会保存在该目录并被后续复用
```

未设置时保持 V1 行为（每次启动全新匿名 Chrome 会话）。大批量调研（如 TOP 10 逐个访问主页）建议分批进行。
