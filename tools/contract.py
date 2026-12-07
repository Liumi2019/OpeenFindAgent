"""工具返回契约（V6 阶段 2）：单一形态、错误码枚举、去指令化校验。

设计约束（需求文档/V6/V6 开发计划.md 第 5 节）：
- 所有 @tool 返回同一 JSON 结构，字段固定；返回值是**数据通道**，不含祈使句。
- 面向用户的措辞与下一步动作由提示词 / docstring 承载，工具只报事实与状态。
- `facts` 承载机读事实（如 allowed_dirs、valid_range），供模型推理边界。
"""

from __future__ import annotations

import json
import re

SCHEMA_VERSION = 1

RETURN_KEYS = (
    "schema_version",
    "ok",
    "status",
    "tool",
    "output_file",
    "count",
    "error",
    "warnings",
    "retryable",
    "facts",
)

STATUSES = ("success", "partial", "failed", "plan")

ERROR_CODES = (
    "PATH_NOT_ALLOWED",
    "PATH_CONFLICT",
    "TARGET_NOT_DIR",
    "INVALID_SELECTION",
    "EMPTY_SELECTION",
    "SOURCE_NOT_FOUND",
    "SOURCE_NOT_SEARCH_JSON",
    "ACCESS_BLOCKED",
    "GATEWAY_ERROR",
    "TIMEOUT",
    "NETWORK_ERROR",
    "CLONE_FAILED",
    "ANALYZER_FAILED",
    "UNKNOWN",
)

# 事实性描述：只说明发生了什么，不写「请 / 你应该 / 必须」等动作要求。
ERROR_TEXT = {
    "PATH_NOT_ALLOWED": "路径不在允许的目录内",
    "PATH_CONFLICT": "目标目录已存在且非空",
    "TARGET_NOT_DIR": "目标路径已存在且不是目录",
    "INVALID_SELECTION": "选择无法识别",
    "EMPTY_SELECTION": "没有可用的项目",
    "SOURCE_NOT_FOUND": "源 JSON 文件不存在",
    "SOURCE_NOT_SEARCH_JSON": "源 JSON 不是搜索结果格式",
    "ACCESS_BLOCKED": "GitHub 返回限流、异常访问或登录墙页面",
    "GATEWAY_ERROR": "GitHub 访问经代理返回网关错误（5xx）",
    "TIMEOUT": "操作超时",
    "NETWORK_ERROR": "网络临时故障",
    "CLONE_FAILED": "git clone 失败",
    "ANALYZER_FAILED": "归纳模型调用失败",
    "UNKNOWN": "未预期错误",
}

RETRYABLE_CODES = frozenset({"GATEWAY_ERROR", "TIMEOUT", "NETWORK_ERROR", "ANALYZER_FAILED"})

# 祈使句黑名单（计划 5.4）：命中即判定「返回值携带指令」。
_IMPERATIVE = re.compile(
    r"请|你应该|你需要|建议你|建议先|必须|可直接|继续调用|下一步|不要|应当|务必|记得"
)

# 纯数据字段：其字符串内容是抓取到的第三方文本（可能天然含「必须」等词），不参与扫描。
DATA_KEYS = frozenset(
    {"repositories", "projects", "descriptions", "description", "readme_excerpt", "stderr_tail"}
)


class ToolError(Exception):
    """工具内部的业务失败：携带错误码与机读事实。"""

    def __init__(self, code: str, message: str, facts: dict | None = None):
        if code not in ERROR_CODES:
            raise ValueError(f"未登记的错误码：{code}")
        super().__init__(message)
        self.code = code
        self.message = message
        self.facts = dict(facts or {})


def fail_result(tool: str, exc: BaseException) -> dict:
    """把工具层异常转成统一契约结果（含感知/选择类异常的错误码）。"""
    code = getattr(exc, "code", "")
    facts = dict(getattr(exc, "facts", {}) or {})
    if code in ERROR_CODES:
        return make_error(tool, code, str(exc)[:300], facts)
    return make_error(
        tool, "UNKNOWN", f"内部异常：{type(exc).__name__}", {"exception": type(exc).__name__}
    )


def read_json_source(path) -> dict:
    """读取并解析上游产物 JSON；失败按契约错误码抛出。"""
    from pathlib import Path

    target = Path(path)
    if not target.exists():
        raise ToolError("SOURCE_NOT_FOUND", f"源 JSON 不存在：{target}", {"path": str(target)})
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ToolError(
            "SOURCE_NOT_SEARCH_JSON",
            f"源 JSON 无法解析：{target}",
            {"path": str(target), "reason": type(exc).__name__},
        ) from exc
    if not isinstance(data, dict):
        raise ToolError(
            "SOURCE_NOT_SEARCH_JSON",
            f"源 JSON 不是对象：{target}",
            {"path": str(target)},
        )
    return data


def read_search_source(path) -> tuple[dict, list[dict]]:
    """读取搜索结果并校验 repositories 字段。"""
    data = read_json_source(path)
    repos = data.get("repositories")
    if not isinstance(repos, list):
        raise ToolError(
            "SOURCE_NOT_SEARCH_JSON",
            "源 JSON 不是搜索结果格式",
            {"path": str(path), "expected_keys": ["keyword", "repositories"]},
        )
    return data, repos


def make_result(
    tool: str,
    *,
    ok: bool = True,
    status: str = "success",
    output_file: str = "",
    count: int = 0,
    error: dict | None = None,
    warnings: list | None = None,
    retryable: bool = False,
    facts: dict | None = None,
) -> dict:
    if status not in STATUSES:
        raise ValueError(f"未知状态：{status}")
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": ok,
        "status": status,
        "tool": tool,
        "output_file": output_file,
        "count": count,
        "error": error,
        "warnings": list(warnings or []),
        "retryable": retryable,
        "facts": facts or {},
    }


def make_error(
    tool: str,
    code: str,
    message: str | None = None,
    facts: dict | None = None,
    retryable: bool | None = None,
) -> dict:
    if code not in ERROR_CODES:
        raise ValueError(f"未登记的错误码：{code}")
    return make_result(
        tool,
        ok=False,
        status="failed",
        error={
            "code": code,
            "message": message or ERROR_TEXT[code],
            "facts": facts or {},
        },
        retryable=RETRYABLE_CODES.__contains__(code) if retryable is None else retryable,
    )


def warning(code: str, message: str, **facts) -> dict:
    return {"code": code, "message": message, "facts": facts}


def dumps(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False)


# 明细列表字段：超体积上限时优先裁剪（保留计数、产物路径与 truncated 标记）。
HEAVY_FACT_KEYS = (
    "repositories",
    "items",
    "projects",
    "cloned",
    "failed",
    "conflicts",
    "valid_names",
    "names",
)
KEEP_ITEMS = 3


def compact(result: dict, limit: int) -> dict:
    """把返回值压到 limit 字符内：先截断明细列表，仍超限则整体丢弃明细。

    output_file 与计数类字段始终保留，模型可据此继续链路或提示用户查看产物。
    """
    if limit <= 0 or len(dumps(result)) <= limit:
        return result

    shrunk = json.loads(json.dumps(result, ensure_ascii=False))
    facts = shrunk.get("facts") or {}
    dropped: list[str] = []

    for key in HEAVY_FACT_KEYS:
        value = facts.get(key)
        if isinstance(value, list) and len(value) > KEEP_ITEMS:
            facts[key] = value[:KEEP_ITEMS]
            dropped.append(key)
            if len(dumps(shrunk)) <= limit:
                break

    if len(dumps(shrunk)) > limit:
        for key in HEAVY_FACT_KEYS:
            if key in facts:
                facts.pop(key, None)
                if key not in dropped:
                    dropped.append(key)

    facts["truncated"] = True
    facts["dropped"] = sorted(set(dropped))
    shrunk["facts"] = facts
    return shrunk


def validate_result(result) -> list[str]:
    """返回结构问题列表；空列表表示合规。"""
    if not isinstance(result, dict):
        return ["结果不是 JSON 对象"]
    problems = [f"缺少字段 {key}" for key in RETURN_KEYS if key not in result]
    if result.get("status") not in STATUSES:
        problems.append(f"非法 status：{result.get('status')}")
    error = result.get("error")
    if error is not None:
        if not isinstance(error, dict) or not {"code", "message"} <= set(error):
            problems.append("error 结构不完整")
        elif error.get("code") not in ERROR_CODES:
            problems.append(f"未登记的错误码：{error.get('code')}")
    return problems


def find_imperatives(value, key: str = "") -> list[str]:
    """递归找出含祈使句的字符串（纯数据字段跳过）。"""
    if key in DATA_KEYS:
        return []
    found: list[str] = []
    if isinstance(value, str):
        if _IMPERATIVE.search(value):
            found.append(value[:120])
    elif isinstance(value, dict):
        for sub_key, sub_value in value.items():
            found.extend(find_imperatives(sub_value, str(sub_key)))
    elif isinstance(value, (list, tuple)):
        for item in value:
            found.extend(find_imperatives(item, key))
    return found
