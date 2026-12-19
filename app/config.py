"""Configuration, read from environment variables.

Load a .env file before importing this module (run.py does, and the `flask`
command does it automatically when python-dotenv is installed).
"""

from __future__ import annotations

import os
from decimal import Decimal


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _origins(value: str) -> str | list[str]:
    value = value.strip()
    if value == "*":
        return "*"
    return [origin.strip() for origin in value.split(",") if origin.strip()]


class Config:
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "DATABASE_URL",
        "mysql+pymysql://crm:crm@127.0.0.1:3307/trading_crm?charset=utf8mb4",
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # pool_pre_ping survives MySQL closing idle connections; recycle stays under
    # MySQL's default wait_timeout.
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True, "pool_recycle": 280}

    MT5_MODE = os.environ.get("MT5_MODE", "mock").strip().lower()
    MT5_TERMINAL_PATH = os.environ.get("MT5_TERMINAL_PATH") or None
    MT5_TIMEOUT_MS = int(os.environ.get("MT5_TIMEOUT_MS", "10000"))
    MT5_SERVER_UTC_OFFSET_HOURS = int(os.environ.get("MT5_SERVER_UTC_OFFSET_HOURS", "0"))

    COMMISSION_PER_LOT = Decimal(os.environ.get("COMMISSION_PER_LOT", "5.00"))
    COMMISSION_BASIS = os.environ.get("COMMISSION_BASIS", "per_deal").strip().lower()

    SYNC_INTERVAL_SECONDS = int(os.environ.get("SYNC_INTERVAL_SECONDS", "60"))
    SYNC_OVERLAP_MINUTES = int(os.environ.get("SYNC_OVERLAP_MINUTES", "10"))
    SYNC_INITIAL_LOOKBACK_DAYS = int(os.environ.get("SYNC_INITIAL_LOOKBACK_DAYS", "30"))
    MARKET_DATA_INTERVAL_SECONDS = float(os.environ.get("MARKET_DATA_INTERVAL_SECONDS", "1"))
    MAX_SYMBOLS_PER_CLIENT = int(os.environ.get("MAX_SYMBOLS_PER_CLIENT", "20"))

    ENABLE_BACKGROUND_WORKERS = _bool("ENABLE_BACKGROUND_WORKERS", True)

    # Trade copier (master to slave accounts). With no copy links it does nothing.
    COPIER_ENABLED = _bool("COPIER_ENABLED", True)
    COPIER_INTERVAL_SECONDS = float(os.environ.get("COPIER_INTERVAL_SECONDS", "2"))
    # Marks the positions the copier opens, so it recognises (and never re-copies) them.
    COPIER_MAGIC = int(os.environ.get("COPIER_MAGIC", "7300001"))
    # A master position older than this is not copied: the price has moved on.
    COPIER_MAX_DELAY_SECONDS = int(os.environ.get("COPIER_MAX_DELAY_SECONDS", "300"))
    # Tries per master position before a refused copy order is given up.
    COPIER_MAX_ATTEMPTS = int(os.environ.get("COPIER_MAX_ATTEMPTS", "3"))
    FERNET_KEY = os.environ.get("FERNET_KEY") or None
    REDIS_URL = os.environ.get("REDIS_URL") or None
    CORS_ALLOWED_ORIGINS = _origins(os.environ.get("CORS_ALLOWED_ORIGINS", "*"))


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = os.environ.get("TEST_DATABASE_URL", "sqlite://")
    SQLALCHEMY_ENGINE_OPTIONS: dict = {}
    MT5_MODE = "mock"
    MT5_SERVER_UTC_OFFSET_HOURS = 0
    COMMISSION_PER_LOT = Decimal("5.00")
    COMMISSION_BASIS = "per_deal"
    SYNC_OVERLAP_MINUTES = 10
    SYNC_INITIAL_LOOKBACK_DAYS = 30
    ENABLE_BACKGROUND_WORKERS = False
    REDIS_URL = None
    COPIER_MAGIC = 7300001
    COPIER_MAX_DELAY_SECONDS = 300
    COPIER_MAX_ATTEMPTS = 3
