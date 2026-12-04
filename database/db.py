"""SQLite persistence. All event timestamps are normalized to UTC ISO-8601."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import DB_PATH


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, default=str)


def _float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


class Database:
    def __init__(self, path: Path | str = DB_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.initialize()

    def initialize(self) -> None:
        self.conn.executescript("""
        CREATE TABLE IF NOT EXISTS instruments (
            symbol TEXT PRIMARY KEY, is_active INTEGER NOT NULL,
            metadata_json TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ticker_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL,
            captured_at TEXT NOT NULL, last_price REAL, mark_price REAL,
            bid REAL, ask REAL, volume_24h REAL, volume_quote_24h REAL,
            open_interest REAL, funding_rate REAL, funding_prediction REAL,
            change_24h REAL, payload_json TEXT NOT NULL,
            UNIQUE(symbol, captured_at)
        );
        CREATE INDEX IF NOT EXISTS idx_ticker_symbol_time ON ticker_snapshots(symbol, captured_at);
        CREATE TABLE IF NOT EXISTS candles (
            symbol TEXT NOT NULL, timeframe TEXT NOT NULL, candle_time_ms INTEGER NOT NULL,
            open REAL, high REAL, low REAL, close REAL, volume REAL,
            received_at TEXT NOT NULL, payload_json TEXT NOT NULL,
            PRIMARY KEY(symbol, timeframe, candle_time_ms)
        );
        CREATE INDEX IF NOT EXISTS idx_candles_time ON candles(timeframe, candle_time_ms);
        CREATE TABLE IF NOT EXISTS orderbook_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL,
            captured_at TEXT NOT NULL, bids_json TEXT NOT NULL, asks_json TEXT NOT NULL,
            payload_json TEXT NOT NULL, UNIQUE(symbol, captured_at)
        );
        CREATE INDEX IF NOT EXISTS idx_orderbook_symbol_time ON orderbook_snapshots(symbol, captured_at);
        CREATE TABLE IF NOT EXISTS trades (
            symbol TEXT NOT NULL, trade_id TEXT NOT NULL, trade_time TEXT NOT NULL,
            price REAL, size REAL, side TEXT, payload_json TEXT NOT NULL,
            PRIMARY KEY(symbol, trade_id)
        );
        CREATE INDEX IF NOT EXISTS idx_trades_time ON trades(symbol, trade_time);
        CREATE TABLE IF NOT EXISTS raw_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, endpoint TEXT NOT NULL,
            symbol TEXT, captured_at TEXT NOT NULL, payload_json TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_raw_endpoint_time ON raw_events(endpoint, captured_at);
        CREATE TABLE IF NOT EXISTS collection_errors (
            id INTEGER PRIMARY KEY AUTOINCREMENT, endpoint TEXT NOT NULL,
            symbol TEXT, occurred_at TEXT NOT NULL, error TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS collector_state (
            key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """)
        self.conn.commit()

    def save_instruments(self, instruments: list[dict], active_symbols: set[str]) -> None:
        now = utc_now()
        rows = []
        for item in instruments:
            symbol = str(item.get("symbol") or item.get("tradeable") or "").upper()
            if symbol:
                rows.append((symbol, int(symbol in active_symbols), _json(item), now))
        self.conn.executemany("""
            INSERT INTO instruments(symbol,is_active,metadata_json,updated_at) VALUES(?,?,?,?)
            ON CONFLICT(symbol) DO UPDATE SET is_active=excluded.is_active,
            metadata_json=excluded.metadata_json,updated_at=excluded.updated_at
        """, rows)
        self.conn.commit()

    def save_tickers(self, tickers: list[dict]) -> None:
        now = utc_now()
        rows = []
        for t in tickers:
            symbol = str(t.get("symbol") or "").upper()
            if symbol:
                rows.append((symbol, now, _float(t.get("last")), _float(t.get("markPrice")),
                    _float(t.get("bid")), _float(t.get("ask")), _float(t.get("vol24h")),
                    _float(t.get("volumeQuote")), _float(t.get("openInterest")),
                    _float(t.get("fundingRate")), _float(t.get("fundingRatePrediction")),
                    _float(t.get("change24h")), _json(t)))
        self.conn.executemany("""
            INSERT OR IGNORE INTO ticker_snapshots(
            symbol,captured_at,last_price,mark_price,bid,ask,volume_24h,volume_quote_24h,
            open_interest,funding_rate,funding_prediction,change_24h,payload_json)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, rows)
        self.conn.commit()

    def save_candles(self, symbol: str, timeframe: str, candles: list[dict]) -> int:
        now = utc_now()
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        interval_ms = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000}.get(timeframe)
        if interval_ms is None:
            raise ValueError(f"Unsupported candle timeframe: {timeframe}")
        rows = []
        for c in candles:
            try:
                stamp = int(c.get("time"))
                if stamp < 1_000_000_000_000:
                    stamp *= 1000
            except (TypeError, ValueError):
                continue
            # Exclude the currently forming candle; downstream analysis uses closed bars only.
            if stamp + interval_ms > now_ms:
                continue
            rows.append((symbol, timeframe, stamp, _float(c.get("open")),
                _float(c.get("high")), _float(c.get("low")), _float(c.get("close")),
                _float(c.get("volume")), now, _json(c)))
        self.conn.executemany("""
            INSERT INTO candles(symbol,timeframe,candle_time_ms,open,high,low,close,
            volume,received_at,payload_json) VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(symbol,timeframe,candle_time_ms) DO UPDATE SET
            open=excluded.open,high=excluded.high,low=excluded.low,close=excluded.close,
            volume=excluded.volume,received_at=excluded.received_at,payload_json=excluded.payload_json
        """, rows)
        self.conn.commit()
        return len(rows)

    def save_orderbook(self, symbol: str, payload: dict) -> None:
        book = payload.get("orderBook") or payload.get("orderbook") or {}
        self.conn.execute("""
            INSERT OR IGNORE INTO orderbook_snapshots(
            symbol,captured_at,bids_json,asks_json,payload_json) VALUES(?,?,?,?,?)
        """, (symbol, utc_now(), _json(book.get("bids", [])),
              _json(book.get("asks", [])), _json(payload)))
        self.conn.commit()

    def save_trades(self, symbol: str, payload: dict) -> int:
        history = payload.get("history") or payload.get("trades") or []
        rows = []
        for trade in history:
            trade_id = trade.get("trade_id") or trade.get("uid") or trade.get("id")
            trade_time = trade.get("time") or trade.get("timestamp")
            if trade_id is not None and trade_time is not None:
                rows.append((symbol, str(trade_id), str(trade_time),
                    _float(trade.get("price")), _float(trade.get("size")),
                    trade.get("side"), _json(trade)))
        self.conn.executemany("""
            INSERT OR IGNORE INTO trades(symbol,trade_id,trade_time,price,size,side,payload_json)
            VALUES(?,?,?,?,?,?,?)
        """, rows)
        self.conn.commit()
        return len(rows)

    def save_raw(self, endpoint: str, symbol: str | None, payload: Any) -> None:
        self.conn.execute("INSERT INTO raw_events(endpoint,symbol,captured_at,payload_json) VALUES(?,?,?,?)",
                          (endpoint, symbol, utc_now(), _json(payload)))
        self.conn.commit()

    def save_error(self, endpoint: str, symbol: str | None, error: str) -> None:
        self.conn.execute("INSERT INTO collection_errors(endpoint,symbol,occurred_at,error) VALUES(?,?,?,?)",
                          (endpoint, symbol, utc_now(), error[:2000]))
        self.conn.commit()

    def get_state(self, key: str, default: str = "0") -> str:
        row = self.conn.execute("SELECT value FROM collector_state WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_state(self, key: str, value: str) -> None:
        self.conn.execute("""
            INSERT INTO collector_state(key,value,updated_at) VALUES(?,?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at
        """, (key, value, utc_now()))
        self.conn.commit()

    def stats(self) -> dict[str, int]:
        names = ("instruments", "ticker_snapshots", "candles", "orderbook_snapshots",
                 "trades", "raw_events", "collection_errors")
        return {name: int(self.conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
                for name in names}

    def close(self) -> None:
        self.conn.close()
