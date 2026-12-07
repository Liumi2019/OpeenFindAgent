"""检索访问层的浏览器会话入口（实现由 perception.web 提供）。"""

from tools.perception.web import (  # noqa: F401
    GITHUB_HOME,
    BrowserTimeout,
    GitHubAccessBlocked,
    GitHubGatewayError,
    chrome_page,
    ensure_not_blocked,
    goto_with_retry,
)
