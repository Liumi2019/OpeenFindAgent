"""GitHub 开源项目领域画像：领域事实与领域提示词的唯一来源。

这里只放常量与纯数据；不 import `tools` 或 `agent`（依赖方向由 test_architecture 守护）。
"""

NAME = "github_finder"

GOAL = "按关键字在 GitHub 检索开源项目，汇集信息、生成调研报告、按确认下载"

TERMS = ("项目", "Stars", "语言", "简介", "报告", "下载", "调研", "Markdown")

# 工具名与 registry.TOOL_LAYERS 对应；数量是软预算参考值，不写死上限。
TOOLS = ("search_projects", "fetch_repo_details", "generate_report", "download_projects")
TOOL_BUDGET = 4

PLAN_TEMPLATES = {
    "search": [{"step": "search", "tool": "search_projects"}],
    "report": [
        {"step": "search", "tool": "search_projects"},
        {"step": "fetch", "tool": "fetch_repo_details"},
        {"step": "report", "tool": "generate_report"},
    ],
    "download": [
        {"step": "search", "tool": "search_projects"},
        {"step": "download", "tool": "download_projects"},
    ],
    "report+download": [
        {"step": "search", "tool": "search_projects"},
        {"step": "fetch", "tool": "fetch_repo_details"},
        {"step": "report", "tool": "generate_report"},
        {"step": "download", "tool": "download_projects"},
    ],
}

# 计划器只允许这四类动作；动作到工具的映射是领域事实，模型只选择动作组合。
PLAN_ACTIONS = {
    "search": "search_projects",
    "fetch": "fetch_repo_details",
    "report": "generate_report",
    "download": "download_projects",
}

STEP_LABELS = {
    "search": "浏览器检索",
    "fetch": "读取项目主页",
    "report": "生成报告",
    "download": "下载项目",
}

EVALUATORS = (
    "report_exists",
    "dimensions_complete",
    "names_consistent",
    "failures_disclosed",
    "answer_format",
    "plan_ready",
    "downloaded",
)

RECOVERY = {
    "ACCESS_BLOCKED": "degrade",
    "GATEWAY_ERROR": "retry_once",
    "NETWORK_ERROR": "retry_once",
    "TIMEOUT": "retry_once",
    "ANALYZER_FAILED": "degrade",
    "SOURCE_NOT_FOUND": "backtrack",
    "SOURCE_NOT_SEARCH_JSON": "backtrack",
    "PATH_NOT_ALLOWED": "abort",
    "PATH_CONFLICT": "abort",
    "TARGET_NOT_DIR": "abort",
    "INVALID_SELECTION": "clarify",
    "EMPTY_SELECTION": "clarify",
    "CLONE_FAILED": "degrade",
    "UNKNOWN": "abort",
    "EMPTY_RESULTS": "add_search",
}

DIMENSIONS = ("应用场景", "核心亮点", "解决的难点", "项目架构", "框架与技术")

NOT_FOUND_TEXT = "未在页面中找到"

PROMPT_SECTION = """【领域】GitHub 开源项目检索、调研与下载。
- search_projects：按关键字检索，返回名称、Stars、语言、简介与结果 JSON；用户只要基本信息时用它作答。
- fetch_repo_details：读取结果 JSON，逐个访问项目主页，取得简介、语言、许可证与 README，写入详情 JSON；需要项目细节时用它。
- generate_report：读取详情 JSON，逐个归纳五维度（应用场景、核心亮点、解决的难点、项目架构、框架与技术），渲染 Markdown 报告；用户要报告或调研时用它。
- download_projects：分「计划」与「执行」两步；项目、链接与路径取自工具返回值。
- 检索不理想时，可换更精确的关键字或搜索语法再试；重复次数由运行时代码限制。
- 单个项目取不到信息时标注「未在页面中找到」，并在回答中披露成功与失败数量。
- 按任务上下文推进，不重复已完成步骤；已有产物可直接复用。"""
