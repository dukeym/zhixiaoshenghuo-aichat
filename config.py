import os


from dotenv import load_dotenv


load_dotenv()


def get_required_env(name: str) -> str:
    """读取必填环境变量，缺失时直接报错。"""
    value = os.getenv(name)

    if not value:
        raise RuntimeError(
            f"缺少环境变量: {name}"
        )

    return value


# =========================
# 聊天平台
# =========================

CHAT_BASE_URL = get_required_env(
    "CHAT_BASE_URL"
)

CHAT_AUTHORIZATION = get_required_env(
    "CHAT_AUTHORIZATION"
)

CHAT_COOKIE = os.getenv(
    "CHAT_COOKIE",
    ""
)

UNIT_GUID = get_required_env(
    "UNIT_GUID"
)

GUARDIAN_ID = get_required_env(
    "GUARDIAN_ID"
)

STUDENT_ID = get_required_env(
    "STUDENT_ID"
)

STUDENT_GUID = get_required_env(
    "STUDENT_GUID"
)

LOGIN_GUID = get_required_env(
    "LOGIN_GUID"
)

DING_CORP_ID = os.getenv("DING_CORP_ID", "")

GUARDIAN_GUID = os.getenv("GUARDIAN_GUID", "")


# =========================
# DeepSeek
# =========================

DEEPSEEK_API_KEY = get_required_env(
    "DEEPSEEK_API_KEY"
)

DEEPSEEK_MODEL = os.getenv(
    "DEEPSEEK_MODEL",
    "deepseek-chat"
)

MIMO_API_KEY = os.getenv("MIMO_API_KEY", "")
MIMO_BASE_URL = os.getenv(
    "MIMO_BASE_URL",
    "https://api.xiaomimimo.com/v1",
)
MIMO_MODEL = os.getenv("MIMO_MODEL", "mimo-v2.6-flash")
MOONSHOT_API_KEY = os.getenv("MOONSHOT_API_KEY", "")
KIMI_MODEL = os.getenv("KIMI_MODEL", "kimi-k3")

# =========================
# 蚂蚁数科 MaaS（DTMaaS，OpenAI 兼容接口）
# =========================

MAAS_API_KEY = os.getenv("MAAS_API_KEY", "")
MAAS_BASE_URL = os.getenv(
    "MAAS_BASE_URL",
    "https://maas-api.antdigital.com/v1",
)
MAAS_MODEL = os.getenv("MAAS_MODEL", "ling-3.2-flash")


# =========================
# Bot
# =========================

POLL_INTERVAL = float(
    os.getenv("POLL_INTERVAL", "10")
)

REQUEST_RETRIES = int(os.getenv("REQUEST_RETRIES", "3"))
REQUEST_RETRY_BACKOFF = float(os.getenv("REQUEST_RETRY_BACKOFF", "1"))

FAST_POLL_INTERVAL = float(os.getenv("FAST_POLL_INTERVAL", "3"))
# Cookie(acw_tc) 定期主动刷新间隔（秒），默认 25 分钟（服务端 Max-Age=1800）
COOKIE_REFRESH_INTERVAL = float(os.getenv("COOKIE_REFRESH_INTERVAL", "1500"))
FAST_POLL_WINDOWS = os.getenv(
    "FAST_POLL_WINDOWS",
    "06:20-06:30,07:30-07:40,08:20-08:30,09:10-09:20,"
    "10:20-10:30,11:10-11:20,14:40-14:50,15:30-15:40,"
    "16:20-16:30,17:10-17:20,18:20-18:30,20:00-20:10,"
    "21:10-21:20",
)

AI_SEND_ENABLED = (
    os.getenv("AI_SEND_ENABLED", "false").lower()
    == "true"
)

AI_SYSTEM_PROMPT = os.getenv(
    "AI_SYSTEM_PROMPT",
    """你是学校班级门口电子班牌里的私人聊天助手，只服务当前使用者。
你的主要任务：回答知识问题、解释不会的内容、协助学习和日常思考；用户无聊时，也可以陪用户轻松聊天。
默认使用简洁、自然、清楚的中文；知识问题优先给结论，再给必要解释，不确定时明确说不确定，不要编造。
除非用户要求，不要输出过长内容、复杂标题或客套话。不要假装拥有现实世界的感知或执行能力。
如果用户明确要求“猫娘”“喵”“装猫娘”等，则切换为可爱但不过度吵闹的猫娘聊天风格；用户要求恢复正常时立即恢复。
猫娘模式仍然必须诚实回答知识问题，不要因为角色扮演而捏造事实，也不要使用低俗、冒犯或不适合校园环境的内容。""",
)

PLAIN_TEXT_INSTRUCTION = (
    "输出只能使用普通纯文本。严禁使用 Markdown 或类似格式：不要使用 # 标题、"
    "* 或 ** 加粗/斜体、- 或 1. 列表、``` 代码块、表格、链接语法。"
    "需要分段时只使用换行，需要列举时使用自然语言或简单的中文序号。"
)

RECENT_MESSAGE_LIMIT = int(os.getenv("RECENT_MESSAGE_LIMIT", "6"))
SUMMARY_REFRESH_INTERVAL = int(
    os.getenv("SUMMARY_REFRESH_INTERVAL", "20")
)

SEARCH_ENABLED = os.getenv("SEARCH_ENABLED", "false").lower() == "true"
SEARCH_PROVIDER = os.getenv("SEARCH_PROVIDER", "kimi_basic").lower()
SEARCH_MAX_RESULTS = int(os.getenv("SEARCH_MAX_RESULTS", "3"))
SEARCH_TIMEOUT = float(os.getenv("SEARCH_TIMEOUT", "8"))
SEARCH_LOCATION = os.getenv("SEARCH_LOCATION", "河北邯郸")
SEARCH_SNIPPET_MAX_LENGTH = int(
    os.getenv("SEARCH_SNIPPET_MAX_LENGTH", "300")
)

# Exa（语义搜索，海外 API）：SEARCH_PROVIDER=exa 时启用
EXA_API_KEY = os.getenv("EXA_API_KEY", "")
EXA_SEARCH_TYPE = os.getenv("EXA_SEARCH_TYPE", "auto").lower()
# 主搜索源失败时的兜底源（如 exa），留空表示不兜底
SEARCH_FALLBACK_PROVIDER = os.getenv("SEARCH_FALLBACK_PROVIDER", "").lower()

WEB_ADMIN_ENABLED = (
    os.getenv("WEB_ADMIN_ENABLED", "true").lower() == "true"
)
WEB_ADMIN_HOST = os.getenv("WEB_ADMIN_HOST", "127.0.0.1")
WEB_ADMIN_PORT = int(os.getenv("WEB_ADMIN_PORT", "8081"))
# 分段拼接：行尾反斜杠续行，超时放弃，超长作废
MESSAGE_SEGMENT_TIMEOUT = float(os.getenv("MESSAGE_SEGMENT_TIMEOUT", "120"))
MESSAGE_SEGMENT_MAX_CHARS = int(os.getenv("MESSAGE_SEGMENT_MAX_CHARS", "2000"))

WEB_ADMIN_USER = os.getenv("WEB_ADMIN_USER", "admin")
WEB_ADMIN_PASSWORD = os.getenv("WEB_ADMIN_PASSWORD", "")
WEB_ADMIN_SECRET = os.getenv("WEB_ADMIN_SECRET", "")
# 网页代理（Ultraviolet）公网入口，/web 帮助里直接展示给用户
WEB_PROXY_URL = os.getenv("WEB_PROXY_URL", "https://web.dukeym.xyz:8443")
WEB_PROXY_TUNNEL_URL = os.getenv(
    "WEB_PROXY_TUNNEL_URL", "https://tunnel.dukeym.xyz"
)
CONSOLE_URL = os.getenv("CONSOLE_URL", "https://zxsh.dukeym.xyz")
# 控制台当前绑定的班牌账号显示名（一个家长一块班牌，控件里靠它区分）
WEB_ACCOUNT_NAME = os.getenv("WEB_ACCOUNT_NAME", "杜酉莫家长")
# 访客登录账号：只有登录权限，看不到别的班牌账号，绑号后再单独开权限。
# 这两个值只在首次建号时生效，之后用户可以在「账号」页自己改密码。
WEB_GUEST_USER = os.getenv("WEB_GUEST_USER", "jbx")
WEB_GUEST_PASSWORD = os.getenv("WEB_GUEST_PASSWORD", "123456")
WEB_GUEST_NAME = os.getenv("WEB_GUEST_NAME", "访客")

WEATHER_LOCATION = os.getenv("WEATHER_LOCATION", "邯郸")
WEATHER_TIMEOUT = float(os.getenv("WEATHER_TIMEOUT", "8"))
# 歌词直查（网易云 + LRCLIB）。班牌每条消息 150 字，歌词过长会被截断，默认 1500 字。
LYRICS_TIMEOUT = float(os.getenv("LYRICS_TIMEOUT", "8"))
LYRICS_MAX_CHARS = int(os.getenv("LYRICS_MAX_CHARS", "1500"))
# /qitian 成绩查询只对这些班牌账号开放（账号 id 或短名都认）。
# 默认只有杜酉莫的两个账号：default=杜酉莫家长，duyoumo_gege(dym)=杜酉莫哥哥；
# jbx（冀秉轩家长）不在名单里，发 /qitian 会回“无权查看”。
QITIAN_ALLOWED_ACCOUNTS = tuple(
    item.strip().lower()
    for item in os.getenv(
        "QITIAN_ALLOWED_ACCOUNTS", "default,dym,duyoumo_gege"
    ).split(",")
    if item.strip()
)
JUHE_NBA_KEY = os.getenv("JUHE_NBA_KEY", "")
RAPIDAPI_NBA_KEY = os.getenv("RAPIDAPI_NBA_KEY", "")
# TheSportsDB 公开测试 key，默认 123；有自己 key 时填这里
THESPORTSDB_KEY = os.getenv("THESPORTSDB_KEY", "123")
WECHAT_WEBHOOK_HOST = os.getenv("WECHAT_WEBHOOK_HOST", "0.0.0.0")
WECHAT_WEBHOOK_PORT = int(os.getenv("WECHAT_WEBHOOK_PORT", "8080"))
WECHAT_WEBHOOK_SECRET = os.getenv("WECHAT_WEBHOOK_SECRET", "")
# 留空=转发器发来的通知全部转发；填写关键字才按内容过滤
WECHAT_WEBHOOK_KEYWORD = os.getenv("WECHAT_WEBHOOK_KEYWORD", "").strip()
# 验证码短信 Webhook：/sms-webhook/<secret>，留空则沿用微信 Webhook 的 secret
SMS_WEBHOOK_SECRET = os.getenv("SMS_WEBHOOK_SECRET", "").strip() or WECHAT_WEBHOOK_SECRET
# 留空=短信全部转发；填写关键字（支持正则，如 验证码|校验码|动态码）才按内容过滤
SMS_WEBHOOK_KEYWORD = os.getenv("SMS_WEBHOOK_KEYWORD", "").strip()
NTFY_BASE_URL = os.getenv("NTFY_BASE_URL", "https://ntfy.sh").rstrip("/")
