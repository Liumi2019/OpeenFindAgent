"""可信规则加载：只读 AGENT.md 与配置声明的位置，返回 TrustedText。

与网页读取实现分离：本模块不 import 浏览器/网络库，也不 import tools.access；
网页/工具文本只能走 tools.perception.web 与 UntrustedText。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import config
from tools.perception.trust import TrustedText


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
    import re

    return len(re.sub(r"\s+", "", text))


def load_agent_md(path: Path | None = None) -> AgentMdInfo:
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


def load_rules(use_agent_md: bool = True) -> tuple[list[TrustedText], AgentMdInfo]:
    """返回可信规则列表；AGENT.md 不合规时抛 AgentMdError。"""
    info = load_agent_md() if use_agent_md else AgentMdInfo(
        path=config.AGENT_MD_PATH, loaded=False, chars=0, sha8="", text=""
    )
    rules = [TrustedText(info.text)] if info.loaded and info.text else []
    return rules, info
