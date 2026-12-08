import os
import time
from pathlib import Path

import env_setup

# 所有入口最先导入 config，确保在加载网络库之前完成代理环境初始化。
env_setup.apply()

ROOT = Path(__file__).resolve().parent
OUTPUT_DIR = ROOT / "output"
CHECKPOINT_DB = OUTPUT_DIR / "checkpoints.sqlite"

# V4：系统提示词由 agent/prompts.py 组装。
# AGENT.md 是用户可选的补充提示词，固定放在项目根；上限为硬性限制，不提供环境变量覆盖。
AGENT_MD_PATH = ROOT / "AGENT.md"
AGENT_MD_MAX_CHARS = 500
AGENT_MD_MAX_BYTES = 2048

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
AGENT_MODEL = os.environ.get("AGENT_MODEL", "qwen3.5:9b")
# think 通道策略：true=保留并存入 additional_kwargs（默认；实测 qwen3.5:9b 的回答会落进
# thinking 通道，默认 None 会被 langchain_ollama 丢弃导致空回答，false 则模型不再调用工具）；
# default=交给模型默认行为；false=关闭（仅适用于不依赖工具链的场景）。
MODEL_REASONING = os.environ.get("AGENT_MODEL_REASONING", "true").strip().lower()
MAX_STEPS = int(os.environ.get("AGENT_MAX_STEPS", "125"))

# V2：项目主页详情、五维度汇总与下载的可调参数（环境变量可覆盖）。
DETAIL_MAX_CHARS = int(os.environ.get("AGENT_DETAIL_MAX_CHARS", "12000"))      # README 正文截断长度
DETAIL_PAGE_TIMEOUT = int(os.environ.get("AGENT_DETAIL_PAGE_TIMEOUT", "30"))   # 单个主页加载超时（秒）
CLONE_TIMEOUT = int(os.environ.get("AGENT_CLONE_TIMEOUT", "180"))              # git clone 总超时（秒）
CLONE_SLOW_THRESHOLD = int(os.environ.get("AGENT_CLONE_SLOW_THRESHOLD", "30"))  # 判定网络过慢的耗时阈值（秒）
GIT_PROXY = os.environ.get("AGENT_GIT_PROXY", "")                              # 显式代理；留空则用系统原代理

# V2.1：浏览器访问稳定性（应对 GitHub 异常访问/限流与本机网络波动）。
SEARCH_GOTO_TIMEOUT = int(os.environ.get("AGENT_SEARCH_GOTO_TIMEOUT", "60"))      # 搜索页导航超时（秒）
SEARCH_RESULT_TIMEOUT = int(os.environ.get("AGENT_SEARCH_RESULT_TIMEOUT", "30"))  # 结果列表等待超时（秒）
SEARCH_MAX_RETRIES = int(os.environ.get("AGENT_SEARCH_MAX_RETRIES", "3"))         # 网络类错误的额外重试次数（V5 起默认 3）
SEARCH_RETRY_DELAY = int(os.environ.get("AGENT_SEARCH_RETRY_DELAY", "8"))         # 退避基准（秒）
DETAIL_DELAY = float(os.environ.get("AGENT_DETAIL_DELAY", "1.5"))                 # 项目主页之间的访问间隔（秒）
CHROME_PROFILE_DIR = os.environ.get("AGENT_CHROME_PROFILE_DIR", "")               # 可选：持久化 Chrome 目录，复用登录态
SEARCH_MODE = os.environ.get("AGENT_SEARCH_MODE", "ui").strip().lower()            # ui：站内搜索框交互；url：直接打开搜索 URL
UI_TYPE_DELAY = float(os.environ.get("AGENT_UI_TYPE_DELAY", "0.05"))              # 模拟逐字输入的间隔（秒）
UI_SETTLE_DELAY = float(os.environ.get("AGENT_UI_SETTLE_DELAY", "2.5"))            # 首页搜索按钮前端水合等待（秒）

# V5：决策层配置。以下约束全部由代码强制执行，提示词不承载（见 需求文档/V5/提示词与职责重构.md）。
# 优先级总序：代码硬约束 > AGENT.md（用户表达层）> 内置核心提示词（表达层）。

def _env_paths(name: str) -> list[Path]:
    """解析环境变量中的分号分隔路径列表（展开 ~，resolve 交给校验方）。"""
    raw = os.environ.get(name, "")
    return [Path(p).expanduser() for p in raw.split(";") if p.strip()]

# 路径白名单：工具只允许读写这些目录内的文件。AGENT_PATH_WHITELIST 可追加（分号分隔）。
PATH_WHITELIST: list[Path] = [OUTPUT_DIR, *_env_paths("AGENT_PATH_WHITELIST")]

# 下载确认模式：confirm=需要用户确认（工具收 confirmed=true 才执行）；auto=目标在
# DOWNLOAD_AUTO_DIRS 白名单内直接执行，否则仍需确认。AGENT.md 等提示词内容不可解除。
DOWNLOAD_CONFIRM_MODE = os.environ.get("AGENT_DOWNLOAD_CONFIRM_MODE", "confirm").strip().lower()
DOWNLOAD_AUTO_DIRS: list[Path] = _env_paths("AGENT_DOWNLOAD_AUTO_DIRS")

# 输出阈值（用户可用环境变量调整，代码测量/触发，提示词不写数值）。
ANSWER_MAX_CHARS = int(os.environ.get("AGENT_ANSWER_MAX_CHARS", "300"))            # 最终回答字数上限（超限交用户确认是否输出）
BULK_VISIT_WARN_THRESHOLD = int(os.environ.get("AGENT_BULK_VISIT_WARN_THRESHOLD", "10"))  # 搜索结果数超过该值时附耗时/限流 warning

# V6 阶段 3：上下文预算与工具返回体积（仅代码测量，提示词不承载）。
AGENT_CONTEXT_WARN_CHARS = int(os.environ.get("AGENT_CONTEXT_WARN_CHARS", "60000"))  # messages 累计字符超此值记 context_pressure 事件（0=关闭）
TOOL_RESULT_MAX_CHARS = int(os.environ.get("AGENT_TOOL_RESULT_MAX_CHARS", "8000"))   # 单个工具返回体上限，超出裁剪明细列表并标记 truncated

# V7：工具、计划与代理运行时预算。工具数量本身不设硬上限（软预算见 domains/profile），
# 这里只固化「排队顺序、重试次数、单步参数」等可靠性参数。
SEARCH_DEFAULT_LIMIT = int(os.environ.get("AGENT_SEARCH_DEFAULT_LIMIT", "5"))
SEARCH_MAX_LIMIT = int(os.environ.get("AGENT_SEARCH_MAX_LIMIT", "10"))
DETAIL_README_MAX_CHARS = int(os.environ.get("AGENT_DETAIL_README_MAX_CHARS", "4000"))
MAX_PLAN_STEPS = int(os.environ.get("AGENT_MAX_PLAN_STEPS", "5"))
MAX_REWORK = int(os.environ.get("AGENT_MAX_REWORK", "1"))
MAX_TOOL_RETRY = int(os.environ.get("AGENT_MAX_TOOL_RETRY", "1"))
MAX_SEARCH_ATTEMPTS = int(os.environ.get("AGENT_MAX_SEARCH_ATTEMPTS", "1"))
INTENT_MAX_ATTEMPTS = int(os.environ.get("AGENT_INTENT_MAX_ATTEMPTS", "2"))
INTENT_MIN_CONFIDENCE = float(os.environ.get("AGENT_INTENT_MIN_CONFIDENCE", "0.5"))
PLAN_MAX_ATTEMPTS = int(os.environ.get("AGENT_PLAN_MAX_ATTEMPTS", "2"))
SITE_WHITELIST = ("github.com", "www.github.com", "api.github.com")

# 上下文探测：context_length 取不到时的保守回退（tokens）。
CONTEXT_FALLBACK_TOKENS = int(os.environ.get("AGENT_CONTEXT_FALLBACK_TOKENS", "8192"))
CONTEXT_RESERVE_RATIO = float(os.environ.get("AGENT_CONTEXT_RESERVE_RATIO", "0.25"))
CONTEXT_CHARS_PER_TOKEN = float(os.environ.get("AGENT_CONTEXT_CHARS_PER_TOKEN", "1.0"))

# V8：消息三段式落盘。LLM 视图每次调用都含完整历史、重复内容多，默认关闭；
# 全量历史与用户视图始终落盘，不受本开关影响。
LLM_VIEW_PERSIST = os.environ.get("AGENT_LLM_VIEW_PERSIST", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
LLM_VIEW_PERSIST = True

# 下载确认词：只检查最后一条用户消息，否定词优先。
DOWNLOAD_CONFIRM_WORDS = ("确认", "同意", "下载吧", "执行吧", "好的", "是的", "yes", "ok")
DOWNLOAD_DENY_WORDS = ("不", "别", "取消", "先不", "不要", "暂不", "no")


def child_env() -> dict:
    """子进程环境副本（唯一读取 os.environ 的地方，其他模块经此获取）。"""
    import os

    return os.environ.copy()


def create_session_dir(once: bool = False) -> Path:
    """一次对话创建独立目录：output/<对话开始时间>[_once]/{temp,report,downloads,archive}。"""
    OUTPUT_DIR.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    suffix = 1
    while True:
        # 同秒冲突把序号加在时间戳之后，保证 _once 始终位于目录名末尾。
        name = f"{stamp}-{suffix}" if suffix > 1 else stamp
        if once:
            name += "_once"
        session_dir = OUTPUT_DIR / name
        if not session_dir.exists():
            break
        suffix += 1
    for sub in ("temp", "report", "downloads", "archive"):
        (session_dir / sub).mkdir(parents=True)
    return session_dir