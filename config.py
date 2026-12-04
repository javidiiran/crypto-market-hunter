"""Runtime configuration for the independent Market Hunter collector."""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("DB_PATH", str(BASE_DIR / "data" / "market_hunter.sqlite3")))
API_BASE = "https://futures.kraken.com"
DERIVATIVES_BASE = f"{API_BASE}/derivatives/api/v3"
CHARTS_BASE = f"{API_BASE}/api/charts/v1"

CYCLE_SECONDS = max(30, int(os.getenv("CYCLE_SECONDS", "120")))
SESSION_SECONDS = max(0, int(os.getenv("SESSION_SECONDS", "0")))
SYMBOLS_PER_CYCLE = max(1, int(os.getenv("SYMBOLS_PER_CYCLE", "8")))
REQUEST_TIMEOUT = max(5, int(os.getenv("REQUEST_TIMEOUT", "15")))
REQUEST_PAUSE_SECONDS = max(0.0, float(os.getenv("REQUEST_PAUSE_SECONDS", "0.25")))
MAX_RETRIES = max(0, int(os.getenv("MAX_RETRIES", "3")))

TIMEFRAMES = {"1m": "1m", "5m": "5m", "15m": "15m", "1h": "1h"}
USER_AGENT = "CryptoMarketHunter/1.0 (+public-data-collector)"
