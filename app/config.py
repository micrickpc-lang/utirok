from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", encoding="utf-8")


def _get(name: str, default: str = "") -> str:
    value = os.getenv(name)
    return default if value is None else value.strip()


def _flag(name: str, default: bool) -> bool:
    return _get(name, "1" if default else "0").lower() in {"1", "true", "yes", "on", "да"}


def _num(name: str, default: int) -> int:
    try:
        return int(_get(name, str(default)).replace("_", ""))
    except ValueError:
        return default


def proxy_tuple(raw: str) -> tuple | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw if "://" in raw else f"http://{raw}")
    scheme = (parsed.scheme or "http").lower()
    if scheme in {"socks5", "socks5h"}:
        scheme = "socks5"
    elif scheme in {"socks4", "socks4a"}:
        scheme = "socks4"
    elif scheme in {"http", "https"}:
        scheme = "http"
    else:
        return None
    if not parsed.hostname:
        return None
    port = parsed.port or (1080 if scheme.startswith("socks") else 8080)
    return (scheme, parsed.hostname, port, True, parsed.username, parsed.password)


DEFAULT_DESCRIPTION = (
    "Utirok — чат с локальной ИИ-моделью в Telegram. Отвечает без ограничений, "
    "ищет свежую информацию в интернете и делает документы, таблицы, презентации и сайты."
)
DEFAULT_SHORT_DESCRIPTION = "Локальный ИИ-чат на Вашем компьютере"


@dataclass(frozen=True)
class Settings:
    bot_token: str
    bot_name: str
    bot_description: str
    bot_short_description: str
    log_level: str
    owner_id: int
    ollama_url: str
    llm_model: str
    llm_num_ctx: int
    llm_timeout: int
    answer_max_tokens: int
    spec_max_tokens: int
    history_limit: int
    web_search: bool
    search_results: int
    web_images: bool
    tg_proxy: str
    persona: str
    base_dir: Path
    data_dir: Path

    @property
    def db_path(self) -> Path:
        return self.data_dir / "bot.db"

    @property
    def tg_proxy_tuple(self) -> tuple | None:
        return proxy_tuple(self.tg_proxy)

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)


settings = Settings(
    bot_token=_get("BOT_TOKEN"),
    bot_name=_get("BOT_NAME", "Utirok"),
    bot_description=_get("BOT_DESCRIPTION", DEFAULT_DESCRIPTION),
    bot_short_description=_get("BOT_SHORT_DESCRIPTION", DEFAULT_SHORT_DESCRIPTION),
    log_level=_get("LOG_LEVEL", "INFO").upper(),
    owner_id=_num("OWNER_ID", 0),
    ollama_url=_get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/"),
    llm_model=_get("LLM_MODEL", "qwen36-abliterated:latest"),
    llm_num_ctx=_num("LLM_NUM_CTX", 16384),
    llm_timeout=_num("LLM_TIMEOUT", 900),
    answer_max_tokens=_num("ANSWER_MAX_TOKENS", 0),
    spec_max_tokens=_num("SPEC_MAX_TOKENS", 0),
    history_limit=_num("HISTORY_LIMIT", 12),
    web_search=_flag("WEB_SEARCH", True),
    search_results=_num("SEARCH_RESULTS", 5),
    web_images=_flag("WEB_IMAGES", True),
    tg_proxy=_get("TG_PROXY"),
    persona=_get("PERSONA"),
    base_dir=BASE_DIR,
    data_dir=BASE_DIR / "data",
)
