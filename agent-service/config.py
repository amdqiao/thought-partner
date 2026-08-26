"""Every tunable, read once from the environment."""

import os


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


# ---------------------------------------------------------------- required
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()

# Empty means nobody, deliberately. Bot usernames are searchable, so an open bot lets
# a stranger spend the operator's API credits. Failing closed is the safe default even
# though it locks out the operator until they set this.
ALLOWED_CHAT_IDS: set[str] = {
    c.strip() for c in os.getenv("TELEGRAM_ALLOWED_CHAT_IDS", "").split(",") if c.strip()
}

# ---------------------------------------------------------------- optional
NOTION_TOKEN = os.getenv("NOTION_TOKEN", "").strip()
NOTION_DATABASE_ID = os.getenv("NOTION_DATABASE_ID", "").strip()
NOTION_ENABLED = bool(NOTION_TOKEN and NOTION_DATABASE_ID)

# ---------------------------------------------------------------- models
MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5").strip()
SYNTHESIS_MODEL = os.getenv("SYNTHESIS_MODEL", "claude-opus-5").strip()
MAX_TOKENS = _int("MAX_TOKENS", 1024)
ANTHROPIC_VERSION = "2023-06-01"

# ---------------------------------------------------------------- behaviour
DEBOUNCE_SECONDS = _float("DEBOUNCE_SECONDS", 4)
IDLE_MINUTES = {
    "normal": _int("IDLE_MINUTES_NORMAL", 25),
    "idea": _int("IDLE_MINUTES_IDEA", 9),
}
HARD_STOP_MIN = _int("HARD_STOP_MIN", 240)
SUMMARIES_INJECTED = _int("SUMMARIES_INJECTED", 5)
RETRIEVAL_TOP_K = _int("RETRIEVAL_TOP_K", 4)
TIMER_TICK_SECONDS = _float("TIMER_TICK_SECONDS", 60)

# ---------------------------------------------------------------- embeddings
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://host.docker.internal:11434").rstrip("/")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "nomic-embed-text").strip()

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()


def missing_required() -> list[str]:
    """Names of required settings that are absent, for a clear failure at startup."""
    missing = []
    if not ANTHROPIC_API_KEY:
        missing.append("ANTHROPIC_API_KEY")
    if not TELEGRAM_BOT_TOKEN:
        missing.append("TELEGRAM_BOT_TOKEN")
    if not DATABASE_URL:
        missing.append("DATABASE_URL")
    if not ALLOWED_CHAT_IDS:
        missing.append("TELEGRAM_ALLOWED_CHAT_IDS")
    return missing
