"""数据与规则的信任边界。

- `TrustedText`：来自用户规则/配置/代码常量，可进入 system。
- `UntrustedText`：来自网页/工具返回，只能进 data/tool 消息，禁止进 system。
- `assert_trusted`：system 组装前的运行期校验，违反即抛 `TrustViolation`。
"""

from __future__ import annotations

from dataclasses import dataclass


class TrustViolation(RuntimeError):
    """不可信文本试图进入 system。"""


class TrustedText(str):
    """可信文本（规则、配置、内核常量）。"""


class UntrustedText(str):
    """不可信文本（网页、工具返回）。"""


@dataclass(frozen=True)
class DataDoc:
    """一次取页的结果：正文永远是数据。"""

    url: str
    text: UntrustedText
    status: str = "ok"
    error: str = ""


def wrap_data(text: str, url: str = "") -> DataDoc:
    return DataDoc(url=url, text=UntrustedText(text or ""))


def assert_trusted(parts) -> None:
    """只接受 TrustedText；普通 str 与 UntrustedText 一律拒绝。"""
    for part in parts:
        if isinstance(part, UntrustedText) or not isinstance(part, TrustedText):
            raise TrustViolation(f"system 只接受 TrustedText，收到 {type(part).__name__}")
