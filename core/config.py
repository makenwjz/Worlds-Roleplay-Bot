"""全局配置 — 从 NoneBot2 加载的 .env 中读取。"""
from nonebot import get_driver

_driver = get_driver()
_cfg = _driver.config


def _get(name: str, default=None):
    return getattr(_cfg, name, default)


# Web 管理后台（未设置时后台 API 全部拒绝访问，必须显式配置！）
WEB_ADMIN_TOKEN: str = _get("web_admin_token", "").strip()

# 数据库
BOT_DB_PATH: str = _get("bot_db_path", "data/bot.db")

# LLM API 默认值（网页后台可覆盖）
LLM_API_BASE: str = _get("llm_api_base", "https://api.openai.com/v1")
LLM_API_KEY: str = _get("llm_api_key", "")
LLM_MODEL: str = _get("llm_model", "gpt-4o-mini")
LLM_TEMPERATURE: float = float(_get("llm_temperature", 0.8))
LLM_MAX_HISTORY: int = int(_get("llm_max_history", 20))
