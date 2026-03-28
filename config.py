"""Central configuration loaded from environment variables."""

import os
from dotenv import load_dotenv

load_dotenv()


def _bool(val: str) -> bool:
    return val.strip().lower() in ("true", "1", "yes")


# --- Polymarket ---
POLY_PRIVATE_KEY: str = os.getenv("POLY_PRIVATE_KEY", "")
POLY_FUNDER_ADDRESS: str = os.getenv("POLY_FUNDER_ADDRESS", "")
POLY_SIGNATURE_TYPE: int = int(os.getenv("POLY_SIGNATURE_TYPE", "1"))
POLY_CLOB_HOST: str = "https://clob.polymarket.com"
POLY_GAMMA_HOST: str = "https://gamma-api.polymarket.com"
POLY_CHAIN_ID: int = 137

# --- Kalshi ---
KALSHI_API_KEY_ID: str = os.getenv("KALSHI_API_KEY_ID", "")
KALSHI_PRIVATE_KEY_PATH: str = os.getenv("KALSHI_PRIVATE_KEY_PATH", "")
# Default to demo.  Production: https://api.elections.kalshi.com/trade-api/v2
KALSHI_HOST: str = os.getenv("KALSHI_HOST", "https://demo-api.kalshi.co/trade-api/v2")

# --- Anthropic ---
ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "")

# --- Telegram ---
TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")

# --- Redis ---
REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379")

# --- Bot behaviour ---
DRY_RUN: bool = _bool(os.getenv("DRY_RUN", "true"))
MAX_BET_SIZE: float = float(os.getenv("MAX_BET_SIZE", "10"))
MAX_TOTAL_EXPOSURE: float = float(os.getenv("MAX_TOTAL_EXPOSURE", "100"))
MIN_EDGE: float = float(os.getenv("MIN_EDGE", "0.08"))
SCAN_LIMIT: int = int(os.getenv("SCAN_LIMIT", "50"))
SCAN_INTERVAL: int = int(os.getenv("SCAN_INTERVAL", "120"))
STOP_LOSS: float = float(os.getenv("STOP_LOSS", "0.15"))

# Comma-separated: "polymarket", "kalshi", or "polymarket,kalshi"
ENABLED_EXCHANGES: list[str] = [
    x.strip().lower()
    for x in os.getenv("ENABLED_EXCHANGES", "polymarket").split(",")
    if x.strip()
]
