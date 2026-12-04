"""Crypto Market Hunter — Phase 1 data collector."""
from __future__ import annotations

import argparse
import logging
import signal
import time
from datetime import datetime, timezone

from config import CYCLE_SECONDS, SESSION_SECONDS, SYMBOLS_PER_CYCLE, TIMEFRAMES
from collector.derivatives import collect_derivatives_snapshot
from collector.market_data import KrakenFuturesClient
from collector.orderbook import collect_orderbook
from collector.trades import collect_trades
from database.db import Database

logging.basicConfig(level=logging.INFO, format="%(asctime)sZ %(levelname)s %(message)s")
log = logging.getLogger("market_hunter")
_STOP = False


def _stop(_signum, _frame):
    global _STOP
    _STOP = True


def _extract_list(payload: dict, *keys: str) -> list[dict]:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def _active_universe(instruments: list[dict], tickers: list[dict]) -> list[str]:
    ticker_by_symbol = {str(t.get("symbol", "")).upper(): t for t in tickers if t.get("symbol")}
    active_from_instruments: set[str] = set()
    for item in instruments:
        symbol = str(item.get("symbol") or item.get("tradeable") or "").upper()
        if not symbol:
            continue
        tradeable = item.get("tradeable")
        suspended = item.get("suspended", False)
        status = str(item.get("status", "")).lower()
        if tradeable is True or (tradeable is None and not suspended and status not in {"delisted", "expired"}):
            active_from_instruments.add(symbol)
    if active_from_instruments:
        symbols = active_from_instruments.intersection(ticker_by_symbol)
    else:
        symbols = {s for s, t in ticker_by_symbol.items()
                   if s.startswith(("PF_", "PI_", "FF_", "FI_")) and not t.get("suspended", False)}
    return sorted(s for s in symbols if not ticker_by_symbol[s].get("suspended", False))


class Collector:
    def __init__(self) -> None:
        self.db = Database()
        self.client = KrakenFuturesClient()

    def close(self) -> None:
        self.client.close()
        self.db.close()

    def run_cycle(self) -> dict:
        started = time.monotonic()
        instruments_payload = self.client.get_instruments()
        tickers_payload = self.client.get_tickers()
        instruments = _extract_list(instruments_payload, "instruments", "contracts")
        tickers = _extract_list(tickers_payload, "tickers")
        if not tickers:
            raise RuntimeError("Kraken returned no ticker rows; refusing to treat this as a valid cycle")
        active = _active_universe(instruments, tickers)
        if not active:
            raise RuntimeError("No active contract symbols resolved; inspect the current API response schema")

        self.db.save_instruments(instruments, set(active))
        self.db.save_tickers(tickers)
        collect_derivatives_snapshot(self.db, tickers)
        self.db.save_raw("instruments", None, instruments_payload)
        self.db.save_raw("tickers", None, tickers_payload)

        cursor = int(self.db.get_state("symbol_cursor", "0")) % len(active)
        count = min(SYMBOLS_PER_CYCLE, len(active))
        selected = [active[(cursor + i) % len(active)] for i in range(count)]
        self.db.set_state("symbol_cursor", str((cursor + count) % len(active)))

        candles_saved = books_ok = history_ok = 0
        for symbol in selected:
            if _STOP:
                break
            for timeframe in TIMEFRAMES:
                try:
                    payload = self.client.get_candles(symbol, timeframe)
                    candles = _extract_list(payload, "candles", "data")
                    candles_saved += self.db.save_candles(symbol, timeframe, candles)
                    self.db.save_raw(f"candles_{timeframe}", symbol, payload)
                except Exception as exc:
                    self.db.save_error(f"candles_{timeframe}", symbol, str(exc))
                    log.warning("Candles failed %s %s: %s", symbol, timeframe, exc)
            if _STOP:
                break
            books_ok += int(collect_orderbook(self.client, self.db, symbol))
            history_ok += int(collect_trades(self.client, self.db, symbol))

        result = {
            "utc": datetime.now(timezone.utc).isoformat(),
            "active_contracts": len(active),
            "selected_symbols": selected,
            "candles_saved": candles_saved,
            "orderbooks_ok": books_ok,
            "trade_history_ok": history_ok,
            "elapsed_seconds": round(time.monotonic() - started, 2),
            "database": self.db.stats(),
        }
        log.info("Cycle complete: %s", result)
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect public Kraken Futures market data.")
    parser.add_argument("--once", action="store_true", help="Run one collection cycle and exit.")
    parser.add_argument("--session-seconds", type=int, default=SESSION_SECONDS,
                        help="Stop after this many seconds; 0 means continuous.")
    args = parser.parse_args()
    signal.signal(signal.SIGINT, _stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _stop)

    collector = Collector()
    try:
        session_started = time.monotonic()
        while not _STOP:
            if args.session_seconds and time.monotonic() - session_started >= args.session_seconds:
                break
            cycle_started = time.monotonic()
            try:
                collector.run_cycle()
            except Exception:
                log.exception("Collection cycle failed; the next cycle will retry.")
            if args.once or _STOP:
                break
            if args.session_seconds and time.monotonic() - session_started >= args.session_seconds:
                break
            remaining = max(0.0, CYCLE_SECONDS - (time.monotonic() - cycle_started))
            if args.session_seconds:
                session_remaining = max(0.0, args.session_seconds - (time.monotonic() - session_started))
                remaining = min(remaining, session_remaining)
            deadline = time.monotonic() + remaining
            while not _STOP and time.monotonic() < deadline:
                time.sleep(min(1.0, deadline - time.monotonic()))
        return 0
    finally:
        collector.close()


if __name__ == "__main__":
    raise SystemExit(main())
