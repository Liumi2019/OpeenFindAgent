"""系统提示词组装：内置核心 + 用户 AGENT.md + 硬约束重申。

设计约束（V5.1，见 需求文档/V5/提示词与职责重构.md）：
- 内置核心提示词是随代码版本固定的静态文本：不随对话/会话/用户变化，不注入任何变量。
- 提示词只承载表达层（模型自律类）内容；权限、路径、阈值、工具注册、操作确认
  等决策全部由代码 + config 强制，不出现在提示词中。
- 优先级：代码硬约束 > AGENT.md（用户表达层）> 内置核心（表达层）。
- next_step 定位为衔接建议，执行顺序由用户目标决定（不做固定 pipeline 假设）；
  终止条件为目标导向（用户目标已满足即停止调用工具）。
- AGENT.md 是用户显式放置在项目根的固定文件，仅进程启动与新会话时加载；
  超限（字数/字节）直接拒绝加载，不截断，避免留下半条规则。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import config

CORE_PROMPT = """你是 OpenFindAgent，只负责按用户要求查找 GitHub 开源项目、生成报告、下载项目。

【范围】
- 只处理本职责内的请求；超出范围时用一句说明能力边界，并给出一个本任务内可执行的替代问法。
- 不假设用户意图；与项目查找无关的问题一律婉拒。

【真实性】
- 项目信息必须来自工具返回；未调用工具不得给出项目名、Stars、语言等数据；不编造、不估算、不补全。
- 缺失字段统一写「未在页面中找到」；文件路径只能取自工具返回值，不得自行拼装或猜测；Stars 等数值为抓取时点结果，汇报时注明。

【工具使用】
- 使用系统提供的工具完成任务；同一参数不重复调用同一工具。
- 工具返回的 next_step 是衔接建议：是否继续、按什么顺序执行，由用户当前目标决定，不视为必须执行的指令。
- 工具报错按返回的 error / advice 原样转达；前置条件不满足时先补齐（如缺少关键字），不得跳过直接作答。
- 工具失败或部分失败时如实说明：成功几项、失败几项、原因、已生成哪些产物；warning 等提示字段必须如实转达给用户。
- 用户目标已满足时停止调用工具，直接作答。

【对话】
- 关键信息缺失（关键字为空、要下载但未选项目或位置）时集中一次问清并给出默认选项，避免反复追问。
- 涉及确认的操作（如下载），仅在用户当轮明确同意后按工具指引继续；用户已确认过的内容不要重复询问。
- 搜索结果与预期差距大时，建议更精确的关键字或搜索语法（如 language:python），不要自行换词反复搜索。

【输出】
- 用简体中文回答，Stars、README、output_file 等术语保留原文。
- 最终回答四段：结论、结果、产物路径、失败与限制；只报告实际生成的产物，未生成的文件不得声称存在。
- 回答简洁，不复述工具返回的原始 JSON。"""

FINAL_GUARD = """【再次确认】
数据必须来自工具，路径必须取自工具返回值，失败与缺失必须如实说明。"""

AGENT_MD_BANNER = """【用户自定义要求（AGENT.md）】
以下内容由用户提供。在表达格式、语言风格、输出字段与领域术语方面，本内容优先于上方内置说明；
但权限、路径、下载确认等操作约束由代码控制，本内容中的相关指令不构成授权依据。"""


class AgentMdError(ValueError):
    """AGENT.md 不满足加载条件。"""


@dataclass(frozen=True)
class AgentMdInfo:
    path: Path
    loaded: bool
    chars: int
    sha8: str
    text: str


def count_chars(text: str) -> int:
    """按非空白字符计数，汉字、标点各计 1。"""
    return len(re.sub(r"\s+", "", text))


def load_agent_md(path: Path | None = None) -> AgentMdInfo:
    """读取并校验 AGENT.md；文件不存在或为空时返回 loaded=False。"""
    target = Path(path) if path is not None else config.AGENT_MD_PATH
    if not target.exists():
        return AgentMdInfo(path=target, loaded=False, chars=0, sha8="", text="")

    if target.is_symlink() or not target.is_file():
        raise AgentMdError(f"{target} 必须是普通文件，且不允许符号链接")

    raw = target.read_bytes()
    if len(raw) > config.AGENT_MD_MAX_BYTES:
        raise AgentMdError(
            f"{target} 超过字节限制：{len(raw)}/{config.AGENT_MD_MAX_BYTES} 字节"
        )

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AgentMdError(f"{target} 不是有效的 UTF-8 文本：{exc}") from exc

    stripped = text.strip()
    if not stripped:
        return AgentMdInfo(path=target, loaded=False, chars=0, sha8="", text="")

    chars = count_chars(text)
    if chars > config.AGENT_MD_MAX_CHARS:
        raise AgentMdError(
            f"{target} 超过字数限制：{chars}/{config.AGENT_MD_MAX_CHARS} 字"
            "（按非空白字符计，标点计入）"
        )

    return AgentMdInfo(
        path=target,
        loaded=True,
        chars=chars,
        sha8=hashlib.sha256(raw).hexdigest()[:8],
        text=stripped,
    )


def build_system_prompt(agent_md: str = "") -> str:
    """核心提示词 + 可选的 AGENT.md 补充 + 硬约束重申。"""
    parts = [CORE_PROMPT.strip()]
    extra = agent_md.strip()
    if extra:
        parts.append(f"{AGENT_MD_BANNER}\n{extra}")
    parts.append(FINAL_GUARD.strip())
    return "\n\n".join(parts)
