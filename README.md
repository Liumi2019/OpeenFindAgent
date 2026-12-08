# 介绍
该项目是一个 Agent 项目，实现在 GitHub 查找用户给定关键字的开源项目，并汇集每个项目的基本信息生成报告；V2 起可进一步访问项目主页生成含五维度汇总的调研报告，并把选中的项目下载到本地。

技术选型：**LangGraph**（状态图编排）+ **自建 Agent Harness**（运行时：步数限制、事件追踪、错误兜底、评估），模型经 `ChatOllama` 接入本地 ollama，后续可替换其他后端。

# 架构

```
main.py                  CLI 入口（交互 / --once）；组合根：装配工具与六节点图
config.py                唯一配置源（模型、阈值、白名单、预算、确认词）
env_setup.py             进程环境初始化（清空代理；快照原代理供 git 子进程使用）
AGENT.md                 可选用户规则（≤500 字），仅作 L3 可信提示词
agent/
  state.py               TaskState（messages + goal/intent/plan/progress/artifacts/evaluation/attempts）
  graph.py               六节点图：intent → plan → act ↔ tools → evaluate → recover → respond
  context.py             LLM 视图：L2 任务上下文、预算探测、裁剪（V7 只裁剪不摘要）
  memory.py              会话载入与产物复用（校验文件与关键字）
  prompts.py             L0 内核 + 红线编号 + 组装 + 指纹
  rules.py               可信规则加载（AGENT.md/config → TrustedText）
  render.py              四段式回答渲染（代码，非模型）
  model.py               ChatOllama 适配 + thinking 通道归一化
  nodes/                 intent/plan/act/evaluate/recover/respond
  harness/
    runtime.py           会话目录、前置探测、事件、归档、步数与异常兜底
    events.py            events.jsonl
    archive.py           append-only 全量历史 + 用户视图（按轮追加）
    trace.py             调用追踪：提示词/响应按 turn + call 落盘
    llm_view.py          LLM 视图：用户轮次 → 轮内 1.1 调用（默认关闭）
domains/github_finder/
  profile.py             领域事实：工具名、计划模板、评价项、恢复表、L1、五维度
  prompts.py             专用提示词：归纳 + 意图分类 + 计划生成（JSON）
  evaluators.py          六项纯断言
tools/
  contract.py            通用返回契约（10 字段/14 错误码/裁剪/校验）
  registry.py            层清单、单步绑定、路径/站点白名单、参数预算
  bootstrap.py           唯一装配点：四层工具交 registry
  perception/            通用感知（不注册为工具）：env/network/git/web/trust
  access/                检索访问：search_projects / fetch_repo_details
  output/                输出：generate_report（归纳 + Markdown）
  specialized/           专用：download_projects（计划/执行）
tests/                   静态门禁（pytest）
scripts/check.ps1        一键门禁：pytest + 离线行为（模型未启动 exit 2）
scripts/smoke.ps1        每周联网冒烟（6 条，≥5/6）
evals/                   离线/联网评估：cases.json + run_eval.py，结果在 evals/results/
output/                  一次对话一个目录：
  ├── <时间戳>/           temp（JSON/events）、report（Markdown）、downloads、
  │                       archive（messages.jsonl / user_view.md / llm_view.md，均只追加）
  └── checkpoints.sqlite  会话持久化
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

# 监督模式：先展示「识别结果 + 执行计划」，回复「确认」才执行（同一线程）
.venv/Scripts/python.exe main.py --once "查找播放器相关开源项目，前 5 个，生成报告"
.venv/Scripts/python.exe main.py --once "确认" --thread cli

# 单次任务：访问项目主页并生成含五维度汇总的调研报告
.venv/Scripts/python.exe main.py --once "查找播放器相关开源项目，前 3 个，详细调研应用场景和技术架构，生成报告"

# 交互模式：每轮先出计划，确认后执行；修改可说「只要前 2 个」，放弃说「取消」
# 下载：先「把第 1、3 个项目下载到 D:/repos」，确认后执行（不指定位置则落到本会话 downloads/）
.venv/Scripts/python.exe main.py

# 指定模型 / 会话线程
.venv/Scripts/python.exe main.py --model lfm2.5:8b --thread my-session

# 回归评估（离线需本地 ollama；模型不可达时记录 blocked）
.venv/Scripts/python.exe -m evals.run_eval --offline

# 每周联网冒烟（6 条，≥5/6）
powershell -ExecutionPolicy Bypass -File scripts/smoke.ps1
```

代理处理已统一到 `env_setup.py`（对应需求文档 V1「自测试问题 1. ollama 代理问题」），启动任一入口即自动生效：清空 `http_proxy` / `https_proxy`（含大小写与 `all_proxy` 变体），并把 `no_proxy` / `NO_PROXY` 置为 `localhost,127.0.0.1,11434`。

V2 的 `git clone` 由子进程执行，会继承被清空的代理变量；`env_setup.py` 在 `apply()` 之前把系统原代理快照到 `ORIGINAL_PROXIES`，`tools/perception/network.py` 仅为该子进程恢复代理（也可用 `AGENT_GIT_PROXY` 显式指定）。超时、耗时过长或连接失败时返回代理相关事实，不会自动修改全局 git 配置，代理地址在返回值中脱敏。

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
| `AGENT_SEARCH_DEFAULT_LIMIT` | `5` | 未指定数量时的默认检索个数 |
| `AGENT_SEARCH_MAX_LIMIT` | `10` | 检索个数上限（超出截断并附 `LIMIT_CLAMPED`） |
| `AGENT_DETAIL_README_MAX_CHARS` | `4000` | 详情 JSON 中单个 README 正文截断长度 |
| `AGENT_MAX_PLAN_STEPS` | `5` | 计划总步数上限（含加步） |
| `AGENT_MAX_REWORK` | `1` | 评价返工上限 |
| `AGENT_MAX_TOOL_RETRY` | `1` | 单步工具重试上限 |
| `AGENT_MAX_SEARCH_ATTEMPTS` | `1` | 检索加步上限 |
| `AGENT_INTENT_MAX_ATTEMPTS` | `2` | 意图分类尝试次数（首次 + 重试） |
| `AGENT_INTENT_MIN_CONFIDENCE` | `0.5` | 意图模型置信度下限 |
| `AGENT_PLAN_MAX_ATTEMPTS` | `2` | 计划模型尝试次数（首次 + 1 次重试） |
| `AGENT_CONTEXT_FALLBACK_TOKENS` | `8192` | 取不到 `context_length` 时的回退值 |
| `AGENT_LLM_VIEW_PERSIST` | `0` | 是否落盘 LLM 视图（`archive/llm_view.md`，每次模型调用一节、含完整请求，重复多、体积增长快）；`1/true/yes/on` 开启。全量历史与用户视图始终落盘 |

# 扩展方式

- 用户规则：项目根新增 `AGENT.md`（≤500 字、≤2048 字节），启动与 `/new` 时经 `agent/rules.py` 加载为 L3；`--no-agent-md` 禁用。
- 新工具：在所属层（`tools/access|output|specialized`）实现并 `@tool`，在 `registry.TOOL_LAYERS` 登记一行，在 `profile.TOOLS` 加名字；返回必须走 `tools/contract.py`。数量按预算（V7 参考 4 个），测试不校验总数，新增需登记理由与参数预算。
- 新计划步骤：改 `profile.PLAN_TEMPLATES`（必要时调 `config.MAX_PLAN_STEPS`），节点与工具实现不动。
- 新领域知识：改 `domains/github_finder/profile.py`（L1）与 `prompts.py`（专用提示词），不碰 L0。
- 新增红线/权限：同时改 `RED_LINES`、L0 编号、设计与契约 §1.5 代码落点、`test_security_matrix`，缺一不合并。
- 数据读取：网页/工具文本只能走 `tools/perception/web.py`（`UntrustedText`，禁止进 system）；用户规则/配置只能走 `agent/rules.py`（`TrustedText`）。
- 新回归用例：追加到 `evals/cases.json`（支持 `turns[]`、`expect_intent`、`expect_plan_steps`、`expect_rework`、`expect_recovery`、`expect_reuse`）。
- 决策链：`output/<时间戳>/temp/events.jsonl`；全量历史：`output/<时间戳>/archive/messages.jsonl`；用户视图：`archive/user_view.md`（按轮追加）；LLM 视图：`archive/llm_view.md`（开启后每调用一节）。

# V7 系统提示词、分层与工具契约

## 提示词分层

| 层 | 位置 | 预算 | 来源 |
| --- | --- | --- | --- |
| L0 内核 | `agent/prompts.py:KERNEL_PROMPT` | ≤700（当前 529） | 代码常量 |
| L1 领域 | `domains/github_finder/profile.py:PROMPT_SECTION` | ≤600（当前 401） | 领域配置 |
| L2 任务 | `agent/context.py:task_context` | ≤300/轮 | 状态字段 |
| L3 用户规则 | `agent/rules.py` ← `AGENT.md` | ≤500 字 / ≤2048 字节 | 用户文件 |
| 归纳提示 | `domains/github_finder/prompts.py` | — | 专用提示词 |
| 数据 | `tools/perception/trust.py:UntrustedText` | 不进预算 | **禁止进 system** |

优先级：**代码硬约束（白名单/确认/阈值）> 红线 R1–R6 > AGENT.md > 其余表达层**。

`AGENT.md` 的硬性限制（`config.py` 常量，不提供环境变量覆盖）：

| 项 | 限制 |
| --- | --- |
| 文件名与位置 | 项目根 `AGENT.md`，必须是普通文件，不接受符号链接 |
| 字数 | 非空白字符 ≤ 500（标点计入，汉字按 1 计） |
| 字节 | ≤ 2048（UTF-8，容忍 BOM） |
| 超限处理 | 拒绝加载并报错，不截断；交互模式降级为内置核心，`--once` 退出码 1 |

加载时机：启动与 `/new`；`--no-agent-md` 完全禁用。`run_start` 记录 `prompt_version`、`prompt_sha8`、`kernel_sha8`、`domain_sha8`、`analyzer_prompt_sha8` 与 AGENT.md 状态。

## 工具返回契约

4 个工具统一返回同一结构（`tools/contract.py`）：

```json
{
  "schema_version": 1,
  "ok": true,
  "status": "success | partial | failed | plan",
  "tool": "search_projects",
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

# V7 工作流与产物

意图与计划都由模型给出，代码校验后先展示确认卡片，用户回复「确认」才执行：

1. `search_projects` 写 `temp/<关键字>.json`；
2. `fetch_repo_details` 逐项目访问主页，写 `temp/<关键字>-details.json`（页面正文只落文件，`facts` 不含长文）；
3. `generate_report` 读详情 JSON，逐个归纳五维度并渲染 `report/<关键字>-details-report.md`，同时写 `temp/<关键字>-details-analysis.json`；
4. `download_projects` 从搜索结果 JSON 解析项目链接（不接受模型直接给 URL），先出计划、确认后 clone 到会话目录 `downloads/`。

主页抓取失败或信息不足时，五维度字段统一标注「未在页面中找到」，不编造；部分失败仍出报告并披露。详见 `需求文档/V7/V7 设计与契约.md`。

# GitHub 异常访问与超时

匿名、短时间高频访问 GitHub 搜索页与项目主页时可能被限流，页面会出现「abuse detection / unusual traffic / 请稍后再试」等提示；本机代理不稳定则会出现 `net::ERR_TIMED_OUT`、`ERR_PROXY_CONNECTION_FAILED`，或返回 `504 Gateway Time-out` 纯文本错误页。表现为 Chrome 窗口长时间空白或弹出超时/异常访问提示，搜索结果列表始终不出现。

**搜索方式**：默认 `AGENT_SEARCH_MODE=ui`，先打开 `https://github.com/` 建立会话并等待前端水合（`AGENT_UI_SETTLE_DELAY`），点击导航栏「Search or jump to」按钮展开站内搜索对话框（该输入框由前端异步注入，不是静态 DOM），逐字输入关键字并提交，再通过结果页控件选择「Most stars」；这样有真实输入事件、首页 cookie 与自然的 Referer 链，比冷启动直接命中带一堆查询参数的搜索端点更不易被判定为自动化。页面控件不可用或交互异常时，会在同一会话内打开 Stars 排序结果页，或整体回退到直接 URL（`AGENT_SEARCH_MODE=url` 可强制），保证 V1 的按 Stars 排名语义不变。批量访问项目主页前也会先打开首页建立会话 cookie。

当前处理（`tools/perception/web.py`，检索访问层共用）：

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
