---
name: V1 输出目录与 ollama 代理优化
overview: 按 V1 需求文档新增的「## 4. 输出结果优化」与「## 1. ollama 代理问题」优化项目，并把本次 plan 文档落到 需求文档/V1/ 便于版本跟踪。
todos:
  - id: audit-refs
    content: 用 [subagent:code-explorer] 复核引用点
    status: completed
  - id: session-dir
    content: 实现会话级目录与事件日志
    status: completed
    dependencies:
      - audit-refs
  - id: tools-skill
    content: 工具与 Skill 产物路径改为 temp/report
    status: completed
    dependencies:
      - session-dir
  - id: proxy-unify
    content: 新建 env_setup 并统一代理初始化
    status: completed
    dependencies:
      - session-dir
  - id: docs-plan
    content: 同步文档并落地 V1 优化计划
    status: completed
    dependencies:
      - tools-skill
      - proxy-unify
  - id: verify
    content: 验证 _once 命名、多轮复用与回归评估
    status: completed
    dependencies:
      - docs-plan
---

## Product Overview

在 V1「GitHub 开源项目查找 Agent」基础上，按需求文档新增的「## 4. 输出结果优化」与「自测试问题 ## 1. 本地模型代理问题」修订运行产物组织方式与本地模型访问稳定性，并把本次计划文档归档到 `需求文档/V1/` 便于后续版本跟踪。

## Core Features

- 一次对话只生成一个结果目录，目录名按对话开始时间命名；交互多轮对话复用同一目录，开启新对话时新建目录。
- 一次性任务的结果目录名额外添加 `_once` 后缀，与普通交互对话区分。
- 结果目录内分为 `temp/` 与 `report/`：对话过程产生的临时文件（搜索结果、运行事件日志等）放入 `temp/`，最终交付的 Markdown 报告放入 `report/`，彻底替换原有过程/总结目录命名。
- 本机存在网络代理时，本地模型服务仍可正常访问；重复的代理处理合并为单一入口，消除多处不一致。
- 同步更新项目说明与架构基线文档，并在 `需求文档/V1/` 生成本次优化计划文档（含日期、需求来源、改动清单与验证方式）供版本跟踪；历史需求章节与既有运行产物保留不动。
- 保持现有命令行交互、领域工作流、会话记忆与回归评估能力不变。

## Tech Stack Selection

沿用现有项目栈，不引入新依赖：Python 3.14（项目内 `.venv`）、LangGraph 1.2.x 状态图编排、langchain-ollama 1.1.x（ChatOllama 接本地服务）、Playwright 1.49+ 控制本机 Chrome、langgraph-checkpoint-sqlite 会话持久化、标准库 `os` / `pathlib` / `time` / `json` 处理环境与产物。环境为 Windows + PowerShell，工作区 `m:/Learn/Projects/Agents/OpeenFindAgent`。

## Implementation Approach

策略是把「每次 `run()` 一个目录」提升为「会话级目录」，并把分散的代理设置收敛为单一模块：

1. **会话级产物目录**：`config.py` 的 `create_run_dir()` 改为 `create_session_dir(once)`，按对话开始时间命名（一次性任务加 `_once`），内部创建 `temp/`、`report/` 两个子目录，同秒冲突沿用现有 `-N` 序号规则。`AgentHarness` 持有 `run_dir` 与 `EventLog` 直到显式开启新会话；`run()` 不再每轮新建目录，多轮事件追加写入同一 `temp/events.jsonl`。复杂度：目录创建由 O(每轮) 降为 O(每会话)，事件写入仍为单条 append O(1)，无新增遍历或重复 I/O；工具写文件规模由 `limit`（默认 5）固定，无 N+1 风险。
2. **入口负责会话边界**：`main.py` 在启动时创建会话目录，`--once` 以 `once=True` 创建，`/new` 时换 `thread_id` 并新建目录；`evals/run_eval.py` 每个用例创建一个独立会话目录。跨进程相同 `--thread` 按用户确认不复用目录（仅复用模型记忆），换取无状态、无需把目录映射写进 checkpoint 的简洁设计；代价是恢复会话的过程文件落在新目录，需在文档中说明。
3. **工具层最小改动**：`tools/github_tools.py` 仅把两个子目录常量由 `process`/`summary` 改为 `temp`/`report`，docstring 同步；`run_dir` 仍经 `RunnableConfig.configurable` 注入且对模型隐藏，`generate_markdown_report` 的「仅允许读取 `output/` 内文件」校验保持不变。`tools/make_report.py`、`tools/browser_search.py` 为纯函数，无需改动。
4. **代理统一收敛**：新建根目录 `env_setup.py`（无第三方依赖），集中做两件事：清空 `http_proxy` / `https_proxy`、设置 `no_proxy` 为 `localhost,127.0.0.1,11434`；剔除 `NO_PROXY` / `no_proxy` 中的 IPv6 条目（httpx 0.28 解析崩溃）。由 `config.py` 顶部导入并调用，使所有 `import config` 的入口自动生效；`agent/model.py` 删除内联 IPv6 处理，并把 `import config` 前置于 `from langchain_ollama import ChatOllama`；`main.py`、`evals/run_eval.py` 删除各自 3 行重复硬编码，并把 `import config` 提到第三方库导入之前。Playwright 启动参数不变，Chrome 仍走系统代理访问 GitHub。

关键取舍：会话目录不持久化映射（用户已确认），避免 checkpoint 与产物目录耦合；不改写 `output/` 下历史目录与 `evals/results/*.json`，保证向后兼容；不调整 `ALL_TOOLS` 白名单、Skill 注入与模型适配层，控制改动半径。

## Implementation Notes

- 复用 `config.create_run_dir()` 已有的时间戳与同秒冲突加序号逻辑，仅替换目录名后缀与子目录名；不要删除或迁移历史 `output/` 目录。
- `AgentHarness.run()` 增加懒初始化兜底（未 `start_session` 时按非一次性任务创建），确保 `evals/run_eval.py` 及未来调用方不会因缺少目录而崩溃。
- 多轮共用 `events.jsonl` 时，`run_start` 事件已带 `thread_id` 与 `input`，`run_id` 用目录名即可；不要为每轮重建 `EventLog`，避免重复打开文件与日志分散。
- 环境变量处理必须在 `from langchain_ollama import ChatOllama` 之前执行；`env_setup.apply()` 需幂等，不打印代理变量值，不写入事件日志。
- 目录名形如「时间戳」或「时间戳_once」，冲突追加 `-2`、`-3`；一次性任务与交互任务的后缀判断只由入口传入，不由工具推断。
- 控制台「输出目录」提示在同一会话内保持指向同一目录，可在会话开始时打印一次，避免每轮重复输出。
- 权限边界保持不变：报告工具只读 `output/` 内文件；工具白名单、thread 隔离、SQLite checkpoint 位置与回归用例均不改动。

## Architecture Design

分层结构不变（入口层 / Harness / 编排核心 / 模型适配层 / 工具层 / 知识层 / 评估层）。变化集中在「产物生命周期」与「环境初始化」两条链：

- 产物链：`main.py`（会话开始）→ `AgentHarness.start_session()` → `config.create_session_dir()` 建目录与 `temp/`、`report/` → 每次 `run()` 复用 `run_dir` 并经 `RunnableConfig.configurable` 注入 → `github_browser_search` 写 `temp/<关键字>.json`、`generate_markdown_report` 写 `report/<stem>-report.md`、`EventLog` 追加 `temp/events.jsonl` → `/new` 或进程结束关闭会话。
- 环境链：任一入口加载 `config.py` → `config` 顶部触发 `env_setup.apply()`（清代理 + 剔 IPv6 条目）→ 之后才导入 `langgraph` / `langchain_ollama` 等第三方库并实例化 `ChatOllama`。

保持关注点分离：`env_setup.py` 只处理进程环境，`config.py` 只管路径与配置，`Harness` 不感知具体工具，工具层不感知会话边界。

## Directory Structure

```
OpeenFindAgent/
├── env_setup.py                              # [NEW] 统一进程环境初始化：禁用本地代理、设置 no_proxy 白名单、剔除 NO_PROXY/no_proxy 的 IPv6 条目；提供幂等 apply()，不依赖第三方库，供 config.py 顶部导入调用。
├── config.py                                 # [MODIFY] 顶部导入并调用 env_setup.apply()；create_run_dir() 改为 create_session_dir(once)，按对话开始时间命名、一次性任务加 _once、同秒冲突加 -N，创建 temp/ 与 report/ 子目录；其余路径与环境变量配置保持不变。
├── main.py                                   # [MODIFY] 将 import config 前置到第三方库之前；删除 3 行禁用代理硬编码；启动时创建会话目录，--once 用 once=True，/new 同时换 thread_id 并新建会话目录；输出目录提示指向当前会话目录。
├── agent/
│   ├── model.py                              # [MODIFY] 删除文件顶部内联的 NO_PROXY IPv6 剔除循环；把 import config 前置到 from langchain_ollama import ChatOllama 之前；get_model() 签名与行为不变。
│   └── harness/
│       ├── runtime.py                        # [MODIFY] AgentHarness 增加 start_session(once)/new_session 与会话级 run_dir、EventLog 持有；run() 复用目录并保留懒初始化兜底；run_config 注入、recursion_limit、异常兜底与事件类型不变。
│       └── events.py                         # [MODIFY] 日志路径由 process/events.jsonl 改为 temp/events.jsonl；append 写入、run_id 取目录名等行为不变。
├── tools/
│   └── github_tools.py                       # [MODIFY] 搜索结果 JSON 写入 temp/，报告写入 report/；同步两个 @tool 的 docstring；保留 _run_dir、RunnableConfig 注入、output/ 内文件校验与 ALL_TOOLS 注册。
├── skills/github-finder/SKILL.md             # [MODIFY] 可用工具说明中的 process/、summary/ 改为 temp/、report/；工作流程与异常处理描述保持不变。
├── evals/
│   └── run_eval.py                           # [MODIFY] 将 import config 前置并删除 3 行禁用代理硬编码；run_case() 为每个用例创建独立会话目录；事件日志路径读取随 EventLog 改为 temp/ 后仍可解析 tool_result。
├── README.md                                 # [MODIFY] 更新架构树、运行产物结构、代理说明、扩展方式与查阅路径（process/summary → temp/report，一次对话一个目录、_once 规则）。
└── 需求文档/V1/
    ├── 项目架构.md                            # [MODIFY] 更新目录树、一次请求的生命周期、关键设计决策、V1 验证状态；补充会话级目录与统一环境初始化的基线说明。
    └── V1 优化计划.md                         # [NEW] 归档本次计划：版本与日期（2026-11-07）、需求来源（第 4 节与自测试第 1 节）、目标与澄清结论、改动文件清单、验证方式与已知限制，便于后续版本对比跟踪。
```

`需求文档/V1/Github 开源项目查找Agent.md`（含历史第 3 节与新增第 4 节、自测试第 1 节）、`tools/make_report.py`、`tools/browser_search.py`、`agent/graph.py`、`agent/state.py`、`evals/cases.json`、`evals/results/*.json` 及 `output/` 历史目录均保持不动。

## Key Code Structures

以下为本方案新增/调整的接口契约（仅签名，不含实现）：

```python
# config.py
def create_session_dir(once: bool = False) -> Path: ...

# agent/harness/runtime.py
class AgentHarness:
    def start_session(self, once: bool = False) -> Path: ...
    def new_session(self, once: bool = False) -> Path: ...
    def run(self, user_input: str, thread_id: str = "default") -> str: ...

# env_setup.py
def apply() -> None: ...
```

## Agent Extensions

### SubAgent

- **code-explorer**
- Purpose：在动手修改前，对 `process`、`summary`、`create_run_dir`、`run_dir` 及代理环境变量设置做一次 medium 级跨文件引用复核，确认所有受影响文件与 import 顺序约束。
- Expected outcome：输出完整的受影响文件清单与可能的遗漏点（含文档中的目录名引用），确保重命名与入口调整后无残留引用、无遗漏入口。