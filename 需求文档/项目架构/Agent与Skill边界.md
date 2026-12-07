# 专用 Agent 设计（与通用 Agent + Skill 的对比与边界）

> 归档日期：2026-12-05（第二轮修订）　适用代码基线：V6.4
> 配套：`项目架构.md`（现状事实）、`用户需求.md`（需求原文与状态）、`../总体计划/总体开发计划.md`（实施节奏）

## 0. 修订说明（本轮结论变更）

2026-12-05 第二轮补充需求（R-89~R-94）推翻了本文第一版给出的「Skill 机制」方案：

| 第一版方案 | 现状 |
| --- | --- |
| V8 建立 `skills/<name>/SKILL.md` 目录清单 + 按需加载 + `load_skill` 工具 | **作废**：项目不加载任何外部 Skill，工具只用内置 |
| 领域流程迁出 `CORE_PROMPT` 到 `SKILL.md` | 改为迁到**专用领域包（Domain Profile，代码常量）** |
| 「不可枚举意图」→ 提供 `AGENT.md` 让用户显式拼接 | 保留 `AGENT.md`（表达层），但意图识别改由**代码规则 + 模型结构化输出**承担 |

作废原因：本地 9B 模型无法承载「目录 + 按需加载 + 多 Skill 路由」这套通用 Agent 机制；且本项目只做一类事，不需要可扩展的 Skill 生态。

---

## 1. 项目做的是什么（定位定死）

> **OpenFindAgent 是一个专用 Agent（specialized agent）：单一领域、内置工具、本地小模型、自带规划与执行的闭环。**

三个「不是」：

| 不是 | 原因（本项目事实） |
| --- | --- |
| 不是 `workflow + LLM + 工具` | workflow 里「下一步做什么」由编排者写死；本项目由 Agent 依据用户目标、已有产物、工具返回事实决定继续/加步/返工/降级 |
| 不是一个 Skill | Skill 是「被宿主 Agent 调用的一段领域知识」，不持有状态、不决定终止、不负责交互；本项目持有状态、决定何时停、直接面对用户 |
| 不是「通用 Agent + Skill」 | 通用 Agent 需要强模型做路由与长上下文；9B 模型做不了领域发现与 Skill 选择 |

---

## 2. 专用 Agent 与「通用 Agent + Skill」的差异

| 维度 | 通用 Agent + Skill | 本项目（专用 Agent） |
| --- | --- | --- |
| 领域数量 | 任意，运行时发现 | **固定 1 个**（GitHub 开源项目检索/调研/下载） |
| 领域知识载体 | 外部 `SKILL.md`，目录常驻、正文按需读 | **代码内常量（Domain Profile）**，随包发布，静态注入 |
| 扩展方式 | 放一个目录，重启即多一项能力 | 改代码/发版（新增一个 Domain Profile 实现） |
| 路由 | 多 Skill 选择（模型按 description 匹配） | **无 Skill 路由**；只有 4 类用户意图判定 |
| 工具集 | 多来源、多数量、可插拔 | **内置、按预算管控（不限死数量）**；单步只见 1 个 |
| 上下文预算 | 目录 + 正文 + 多工具 schema，常 10k+ tokens | system ≤1300 字符 + 单步工具 1 个 schema |
| 对模型要求 | 强指令遵循、长上下文、稳定多工具选择 | 9B 可跑：单步单工具、模板化计划 |
| 失败模式 | 选错 Skill / 加载过量 / 上下文溢出 | 意图判错 / 计划外加步 / 评价漏项 |
| 谁兜底 | 模型自身能力 + 框架 | **代码**（状态机、断言、恢复策略表） |
| 可移植性 | 换领域零成本，换模型成本高 | 换领域改代码，换模型成本低（适配层单点） |

结论：**专用 Agent 把不确定性放进「领域包 + 代码状态机」，把确定性留给模型**；通用 Agent 把不确定性交给模型，用更强模型和更长上下文吸收。9B 模型只能选前者。

---

## 3. 四条核心约束及其强制后果

这是本项目的设计主轴，任何后续方案不得违反：

| # | 约束 | 对架构的强制后果 |
| --- | --- | --- |
| C1 | **本地小模型**（`qwen3.5:9b`，thinking 通道，工具调用可靠性有限） | 单步只暴露 1 个工具；计划由模型在四类动作内生成并逐项校验；所有判定结果必须是结构化 JSON；上下文与提示词有硬预算 |
| C2 | **专用 Agent**（只做一类事） | 不建领域路由；不建 Skill 生态；领域知识集中在一个 Domain Profile；内核提示词不含领域名词 |
| C3 | **内置工具，不加载外部 Skill** | 工具集编译期注册、**数量按软预算管控（不限死）**、单工具模型决策参数 ≤3 且有默认值；禁止运行时读 `skills/`、禁止 `load_skill` 类工具、禁止 MCP/插件机制 |
| C4 | **自动规划与执行** | 必须有 `TaskState`（goal/intent/plan/progress/artifacts/evaluation/attempts）+ `intent→plan→act→evaluate→recover` 节点；执行由状态推进，不由提示词条款推动 |

---

## 4. 分层模型：通用内核 + 专用领域包 + 动态装配

### 4.1 三层职责

| 层 | 内容 | 载体 | 是否随领域变化 | 谁维护 |
| --- | --- | --- | --- | --- |
| **L0 通用内核** | 身份（专用 Agent）、目标导向、数据信任、真实性、语言、输出四段、终止条件、失败如实 | `agent/prompts.py: KERNEL_PROMPT`（代码常量，含空白预算 `≤700` 字符） | 不变 | 内核代码 |
| **L0 运行时** | 状态、事件、步数、预算、兜底、装配 | `agent/state.py`、`graph.py`、`harness/` | 不变 | 内核代码 |
| **L1 专用领域包** | 领域目标、对象与术语、**工具清单与使用时机**、**计划模板**、**评价项**、**恢复策略**、输出物定义 | `domains/<name>/profile.py`（Python 常量 + 函数，随包发布） | 换领域=换一个包 | 领域代码 |
| **L2 任务实例** | 本轮 `intent`、实例化 `plan`、`progress`、`artifacts` | 运行时写入 `TaskState`，以**短结构化上下文**回注模型 | 每轮变化 | 状态机 |
| **L3 用户表达层** | 格式、风格、字段、术语偏好 | 项目根 `AGENT.md`（≤500 非空白字，硬限制） | 用户自定 | 用户 |

**分层收益**：L0 可跨领域复用且能单独测（断言「L0 不含 GitHub/Stars/报告/下载等专有词」）；L1 可整体替换（换 PyPI 领域只写一个新 profile）；L2 保证多轮不丢状态；L3 保留用户可调空间但不碰硬约束。

### 4.2 三个装配点（「动态组合」的落地含义）

| 装配点 | 时机 | 组合内容 | 产物 |
| --- | --- | --- | --- |
| A 启动装配 | 进程启动 / `/new` | `L0 + L1 + L3` 拼 system prompt；`bootstrap` 把四层工具交 `registry`（`TOOL_LAYERS`）；`L1.evaluators`、`L1.recovery` 装入运行时 | 一个专用 Agent 实例 |
| B 每轮装配 | 每轮用户输入后 | `intent` 判定 → 取 `L1.plan_templates[intent]` → 实例化 `plan`（带入 keyword/limit/selection） | `TaskState.plan` |
| C 每步装配 | 每次 `act` 前 | 只绑定当前步允许的**单个工具**（`bind_tools([tool])`）+ 注入 ≤300 字符的进度上下文 | 模型看到的"世界"只有一个工具 |

关键：**装配全部来自代码常量，运行时不读任何外部 Skill 文件**；`config.SKILL_PATH` 与 `skills/` 目录在本设计下应删除（或改名为 `docs/` 归档）。

### 4.3 领域包（Domain Profile）的接口

```python
# domains/github_finder/profile.py（示意，V7 落地）
NAME = "github_finder"
GOAL = "按关键字在 GitHub 检索开源项目，汇集信息、生成调研报告、按确认下载"
TERMS = ["项目", "Stars", "语言", "简介", "报告", "下载"]
TOOLS = ["search_projects", "fetch_repo_details", "generate_report", "download_projects"]   # 预算参考 4，不写死

# 计划模板：仅作计划模型无效时的兜底，不承担主流程；异常由 recovery 表处理
PLAN_TEMPLATES = {
    "search":          [{"step": "search",   "tool": "search_projects"}],
    "report":          [{"step": "search",   "tool": "search_projects"},
                        {"step": "fetch",    "tool": "fetch_repo_details"},
                        {"step": "report",   "tool": "generate_report"}],
    "download":        [{"step": "search",   "tool": "search_projects"},
                        {"step": "download", "tool": "download_projects"}],
    "report+download": [{"step": "search",   "tool": "search_projects"},
                        {"step": "fetch",    "tool": "fetch_repo_details"},
                        {"step": "report",   "tool": "generate_report"},
                        {"step": "download", "tool": "download_projects"}],
}

# 评价项：必须是可机器判定的（字段/计数/文件存在）
EVALUATORS = ["report_exists", "dimensions_complete", "names_consistent",
              "failures_disclosed", "answer_format", "plan_ready"]

# 恢复策略：错误码 → 动作（详见总体计划 §7.2）
RECOVERY = {"ACCESS_BLOCKED": "degrade", "GATEWAY_ERROR": "retry_once", ...}

# 领域提示词片段：只描述本领域，不含通用契约（L0 已覆盖）
PROMPT_SECTION = """【领域】…（≤600 字符）"""
```

`plan` 模板的 `step` 名进入 `TaskState`，模型只能**选择参数、决定是否加步/返工/降级**，不能自由发明工具。

---

## 5. 工具重设计：四层归属，一工具对一层职责

### 5.1 为什么拆而不并

V6 的痛点是 `enrich_repository_details → generate_markdown_report` 两跳由模型串接：过度调用、越权调用、调了详情忘了报告都出现过，于是提示词里加了 3 条纪律条款。

V7 的解法不是「把两个工具合并成一个」，而是把串接从模型手里拿走：

- **计划由模型生成**（只能从 `search/fetch/report/download` 中选动作），代码校验顺序、依赖与交付覆盖，用户确认后才执行；模板仅作兜底；
- **每步只绑 1 个工具**，模型只填参数；`json_path` 等链参由代码按步填充；
- **工具按层归属**，新增能力只加一层内模块，通用层不动。

合并会把抓取、归纳、渲染塞进同一个工具，破坏「检索访问 / 输出」的分层，也让「只重跑报告」退化成「重抓页面」。因此 V7 保留拆分。

### 5.2 新工具集（4 个，按层；数量按预算而非硬限）

| 层 | 工具 | 吸收的旧工具 | 参数（模型决策，均有默认） | 产物 / `facts` |
| --- | --- | --- | --- | --- |
| `tools/access` | `search_projects` | `github_browser_search` | `keyword`、`limit=5` | `temp/<kw>.json`；`repositories[]`（名称/Stars/语言/简介/url） |
| `tools/access` | `fetch_repo_details` | `enrich_repository_details` | `limit=0`（`json_path` 为链参） | `temp/<stem>-details.json`；`details_path/project_names/failed[]` |
| `tools/output` | `generate_report` | `generate_markdown_report` + `repo_analyzer` | `title=""`（`json_path` 为链参） | 报告 + `temp/<stem>-analysis.json`；`report_path/analysis_path/dimensions_*` |
| `tools/specialized` | `download_projects` | `download_repositories` | `selection`、`target_dir=""`、`confirmed=False`（`json_path` 为链参） | `status=plan` 或 `cloned[]/failed[]` |

变化点：

- **取数与归纳分开**：`fetch` 只取主页写详情，`report` 才调模型归纳并渲染；报告失败可只重跑 `report`，不必重抓；部分失败仍出报告。
- **数量是预算不是上限**：V7 参考 4 个；新增工具须登记「新增理由 + 每步仍只可见 1 个 + 参数预算未超」，代码测试不校验总数。
- **参数预算是硬约束**：单工具模型决策参数 ≤3，链路参数 `json_path`/`target_dir` 不计入，全部有默认值。
- **模型每次仅见 1 个工具**：V6 的「禁止重复调用」「禁止越权调用」条款已从提示词移除，改为代码保证。
- **感知不注册**：ollama/git/网络/Chrome 由 `harness` 前置探测 + 工具调用错误码映射，不作为模型可选工具（见 `项目架构.md` §3.3）。

### 5.3 不变的部分

返回仍走 `tools/contract.py` 契约（10 字段、14 错误码、无祈使句、体积裁剪）；路径白名单、下载确认、体积/预算全在代码。

---

## 6. 提示词重设计：四层、从「禁止」到「能力」

### 6.1 组成与预算

| 层 | 内容 | 预算 | 位置 |
| --- | --- | --- | --- |
| L0 内核 | 身份/目标导向/数据信任/真实性/语言/输出/终止/失败如实 | ≤700 字符 | system（静态） |
| L1 领域段 | 领域目标、术语、4 工具与时机、计划模板说明、评价项、降级形态 | ≤600 字符 | system（静态） |
| L2 任务上下文 | `intent`、当前步、已完成步、已有产物路径、上次错误码 | ≤300 字符/轮 | 独立上下文消息（动态，不入 system） |
| L3 `AGENT.md` | 用户格式/风格/术语偏好 | ≤500 字 | system（静态，用户文件） |

L0+L1+L3 静态拼接（可吃 ollama 前缀缓存）；L2 每轮变化但独立成消息，避免系统消息抖动导致缓存失效与 checkpoint 不一致。

### 6.2 从「严格限制」改为「能力 + 目标」（关键）

现状 `CORE_PROMPT` 有大量否定式条款（「只负责…」「不访问主页」「不生成报告」「不自行换词」），本质是用禁止清单代替能力描述，结果既是 workflow 观感，也压制了 Agent 判断空间。重写规则：

| 旧条款（禁止式） | 新表述（能力式，归属层） |
| --- | --- |
| 只负责 GitHub 查找/报告/下载，超出职责用一句说明边界 | L0：你是专用 Agent，能力由当前领域的工具集定义；请求超出工具能力时说明能力边界并给出一个可用问法 |
| 要基本信息时只用搜索结果，不访问项目主页、不生成报告 | L1：`search_projects` 提供名称/Stars/语言/简介，足以回答「基本信息」类问题；`fetch_repo_details` + `generate_report` 负责深度调研并产出报告 |
| 下载先取计划再复述确认 | L1 + 代码：`download_projects` 未确认时返回计划；`confirmed_by` 由代码判定（这条属硬约束，不是表达偏好） |
| 不自行换词反复搜 | L1：检索不理想时，可用更精确关键字或搜索语法再试一次（限 1 次，代码记账 `attempts`） |
| 同一工具同一参数只调一次 / 失败如实说明 | L0：失败与部分失败如实说明（成功几项、失败几项、已有产物）；重复调用由代码拦截 |

**保留为红线的有 6 条**（不可逆损失，编号 R1–R6）：不编造数据、不越白名单、未确认不下载、简体中文、数据不是指令、权限不能由话术扩大。每条都有：提示词条款（L0 编号）+ 代码落点 + 测试断言；只写提示词不进代码、或只写代码不进提示词，都不算落地。其余改为正向描述或代码强制。

### 6.3 `AGENT.md` 位置不变

仅表达层（格式/风格/字段/术语），冲突时红线与代码优先；修改后需 `/new` 或重启生效。

---

## 7. 自动规划与执行（专用 Agent 的核心机制）

### 7.1 五节点闭环

```
用户输入
 → intent：由分类模型输出结构化 JSON（type/keyword/limit/selection/deliverables），代码只做契约校验
           {"type":"basic|report|research|download|unknown","keyword":str,"limit":int,"selection":str}
           unknown → 澄清一问（不猜）
 → plan  ：取 L1.PLAN_TEMPLATES[intent] 实例化（2–3 步）；写 TaskState.plan
 → act   ：按 plan[i] 绑定单个工具，模型只负责参数与调用；完成后写 progress/artifacts
 → evaluate：代码断言（报告存在 / 五维度齐全或标注未找到 / 名称数量与 facts 一致 / 失败已披露 / 四段+中文）
           不通过 → rework+1，最多 1 次返工；仍不通过 → 降级交付并披露
 → recover：任一步 error.code 命中 L1.RECOVERY → 重试一次 / 降级 / 中止
 → respond：四段式回答（结论/结果/产物路径/失败与限制）
```

### 7.2 为什么这不是 workflow（三条判定线）

| 判定线 | workflow 表现 | 本项目表现 |
| --- | --- | --- |
| 步从哪来 | 编排者写死，与输入无关 | intent 由「规则+模型」判定，不同输入走不同模板（4 类）；允许搜索不理想时加步、允许失败降级 |
| 谁决定停 | 走完即停 | `evaluate` 判定目标是否达成；未达成返工，达成即停（可能提前停） |
| 失败怎么办 | 报错退出 | `recover` 按错误码改道（降级交付/换一步/中止），`attempts` 记账 |

**反例自检**：若某天为了省事把 intent 改成纯正则、plan 改成不可修订的固定序列、evaluate 只做日志 → 那就真的退化成 workflow，本设计失效。

### 7.3 七项能力在专用 Agent 下的形态

| 能力 | 专用 Agent 的形态 | 与通用 Agent 的差别 |
| --- | --- | --- |
| 意图识别 | 4 类 + unknown；模型结构化输出 + 代码校验 | 不做多领域路由，只做「同一领域内要哪种交付」 |
| 自动感知 | `TaskState.artifacts/progress` + 前置探测（ollama/Chrome）+ 错误码 | 感知范围限于本领域状态，不做环境搜索 |
| 主动搜索 | 允许 1 次策略调整（收窄/加 `language:`），记账 | 不开放自由探索，避免限流与发散 |
| 自动规划 | 模型生成动作序列 + 代码校验 + 确认后执行 + 动态修订 | 限定动作集合，兼顾灵活性与可验证性 |
| 自动执行 | 按步绑单工具，代码推进入口 | 不把多步串联交给模型 |
| 自动评价 | 代码断言 4 项，不达标返工 1 次 | 评价项来自领域包，可机器判定 |
| 异常自动改出 | 错误码 → 策略表（重试 1 次/降级/中止） | 策略由领域包声明，内核执行 |

---

## 8. 反面清单

| 不做 | 原因 |
| --- | --- |
| 运行时加载外部 Skill（`skills/` 目录、`load_skill`、Skill 目录清单） | C3：小模型承载不了；且本项目无多领域需求 |
| MCP / 插件 / 动态工具注册 | 同上；工具集必须编译期固定 |
| 多领域路由、通用 Agent 化 | C2：专用 Agent 才有稳定性 |
| 继续用禁止式条款堆提示词 | 已验证会膨胀并压制判断；改为能力式 + 代码强制 |
| 让模型自由生成 plan 步骤序列 | 9B 会漏步/加步；限定四类动作、代码校验，模板兜底 |
| 一次性把 4 个工具都给模型 | 工具选择错误率随数量上升；按步只绑 1 个 |
| 把评价写成提示词条款 | 评价项必须可机器判定，否则等于没有 |
| Guardian 式安全分类器、多 Agent 编排 | 动作空间小；单领域单用户，收益为负 |

---

## 9. 与开发计划的对应

| 设计项 | 版本 | 门禁 |
| --- | --- | --- |
| 工具按四层归属（`access`/`output`/`specialized`，感知不注册），数量按预算管控 | **V7.1** | `test_tool_contract` 重写；`fetch`/`report` 部分失败仍出报告；`test_registry` 不校验总数 |
| Domain Profile 抽取 + L0/L1 提示词分层 | **V7.2** | `test_prompts` 断言「L0 无领域词」、总预算 ≤1300；`test_domain` 断言 profile 结构 |
| `TaskState` + `intent/plan/act/evaluate/recover` | **V7.3** | `test_state/test_intent/test_planner/test_evaluator/test_recovery`；evals 增 `expect_intent`/`expect_plan_steps` |
| 度量收敛（误返工、自愈率、工具错误率） | **V7.4** | 见总体计划 §11 指标表 |

详细任务、验收阈值与停手条件见 `../总体计划/总体开发计划.md`。
