# Agent 开发框架探究

## 1. LangChain 与 LangGraph

| 框架 | 定位 | 优势 | 劣势 |
| --- | --- | --- | --- |
| LangChain | 通用 LLM 应用开发框架 | 生态最大，模型、向量库、工具集成最全；`ChatOllama` 可直接连本地模型 | 抽象层厚、版本变动快，学习时容易"在用框架"而不是"懂 Agent" |
| LangGraph | LangChain 系的 Agent 编排核心 | 将 Agent 建模为**状态图**（节点 + 边 + 共享状态），精确控制循环、分支、人工介入、断点恢复；工业级项目主流选择 | 概念门槛较高 |

结论：两者都适合开发 Agent。LangChain 适合快速集成，LangGraph 适合需要精确控制执行流程的正式项目。

## 2. 其他主流框架对比

| 框架 | 特点 | 适合场景 |
| --- | --- | --- |
| PydanticAI | 类型安全、轻量、模型无关，ollama 支持好 | 想要少量抽象 + 结构化输出 |
| OpenAI Agents SDK | 极简，handoff/guardrail 设计清晰 | 轻量单/多 Agent，可接 OpenAI 兼容端点 |
| smolagents（HuggingFace） | 代码极少，Agent 直接写代码调工具 | 学习 Agent 原理非常直观 |
| CrewAI | 角色扮演式多 Agent 协作 | 多角色分工任务 |
| AutoGen / Microsoft Agent Framework | 对话驱动多 Agent | 研究、企业级多 Agent 系统 |
| LlamaIndex | RAG 见长，也有 Agent | 知识库问答型 Agent |

以上框架均可对接本地 ollama。

## 3. 本项目最终选型

**LangGraph（编排核心）+ 自建 Agent Harness（运行时层）**

选型理由：
- 项目目标是可持续演进、能落地的 Agent 工具，需要工业级的状态编排能力 → LangGraph
- 模型只是可替换的后端（开发期用本地 ollama），不应被框架锁定 → 独立模型适配层
- 落地所需运行时能力（步数限制、事件追踪、错误兜底、会话持久化、回归评估）由自建 Harness 提供，代码可控、无额外依赖

各层职责：

| 层 | 实现 | 职责 |
| --- | --- | --- |
| 编排核心 | LangGraph 状态图 | agent ↔ tools 循环，条件路由 |
| Harness | 自建 `agent/harness/` | 步数上限、JSONL 事件日志、异常兜底、评估运行器 |
| 模型适配层 | `ChatOllama` | 统一模型接口，后续可换 OpenAI/DeepSeek 等 |
| 工具层 | LangChain `@tool` + 白名单注册 | 浏览器搜索、报告生成，注册即权限边界 |
| 持久化 | LangGraph SQLite checkpointer | 跨进程会话记忆 |
| Skill 层 | `SKILL.md` | 领域工作流知识，注入 system prompt |

## 4. 验证结论（2026-11-07）

- 端到端闭环实测通过：用户给关键字 → 模型自主调用浏览器工具 → Chrome 搜索提取 → 生成报告
- 回归评估 2/2 通过（搜索用例、搜索+报告用例）
- 模型注意事项：`qwen2.5-coder:14b` 经 ollama 只输出文本形式工具调用，不可用；默认模型选用 `lfm2.5:8b`（结构化 tool_calls 正常）
