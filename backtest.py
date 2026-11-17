#!/usr/bin/env python3
"""Scanner 9 BTC-only 15m candle-by-candle historical backtest.

Signal engine is ported from the user's Scanner 9 15m source:
LazyBear SQZMOM 15m + MisinkoMaster Pure Momentum 15m.
This file is independent: it does not import or modify scanner.py, Telegram,
state files, altcoin ranking, or live-scanner scheduling.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import time
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

# ---------------------------- Locked test setup ----------------------------
BASE_URL = "https://futures.kraken.com"
CHARTS_URL = f"{BASE_URL}/api/charts/v1"
TIMEFRAME = "15m"
INTERVAL_MS = 15 * 60 * 1000
DAYS = 30
INITIAL_BALANCE = 100.0
LEVERAGE = 20.0
MARGIN_FRACTION = 0.10                 # 10% of free balance per entry
STOP_LOOKBACK = 10                     # last 10 CLOSED candles incl. signal candle
REWARD_RISK = 4.0
TAKER_FEE_RATE = 0.0005                # 0.05% per side, estimated
SLIPPAGE_RATE = 0.0002                 # 0.02% adverse per side, estimated
BB_LENGTH, BB_MULT = 20, 2.0            # source defaults; LazyBear histogram below
KC_LENGTH, KC_MULT = 20, 1.5
USE_TRUE_RANGE = True
PMO_LENGTH = 45
PMO_LONG_THRESHOLD = 0.05
PMO_SHORT_THRESHOLD = -0.05
WARMUP_BARS = 300
BTC_SYMBOL_CANDIDATES = ("PF_XBTUSD", "PI_XBTUSD", "FI_XBTUSD", "FF_XBTUSD", "PF_BTCUSD", "PI_BTCUSD")
USER_AGENT = "Scanner9-BTC-Backtest/1.0"

@dataclass(frozen=True)
class Candle:
    time: int  # open timestamp, milliseconds
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

@dataclass
class Position:
    trade_id: int
    direction: str
    signal_time: int
    entry_time: int
    entry: float
    stop: float
    target: float
    qty: float
    margin: float
    entry_fee: float
    balance_before: float
    free_before: float


def utc(ms: int | None) -> str:
    if ms is None:
        return ""
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def request_json(session: requests.Session, url: str, params: dict[str, Any], attempts: int = 5) -> dict:
    last: Exception | None = None
    for n in range(attempts):
        try:
            r = session.get(url, params=params, timeout=35)
            if r.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(f"HTTP {r.status_code}")
            r.raise_for_status()
            data = r.json()
            if not isinstance(data, dict) or data.get("result") == "error":
                raise RuntimeError(f"Unexpected Kraken response: {data}")
            return data
        except Exception as exc:
            last = exc
            if n + 1 < attempts:
                time.sleep(min(8, 1.5 * (n + 1)))
    raise RuntimeError(f"Kraken request failed: {last}")


def timestamp_ms(v: Any) -> int:
    x = int(float(v))
    return x * 1000 if x < 100_000_000_000 else x


def get_btc_symbol(session: requests.Session) -> str:
    data = request_json(session, f"{BASE_URL}/derivatives/api/v3/instruments", {})
    rows = data.get("instruments", [])
    tradable = {str(x.get("symbol", "")).upper() for x in rows
                if str(x.get("type", "")).lower() in {"futures_inverse", "futures_vanilla", "flexible_futures"}
                and x.get("tradeable") is not False and x.get("suspended") is not True}
    for symbol in BTC_SYMBOL_CANDIDATES:
        if symbol in tradable:
            return symbol
    found = sorted(x for x in tradable if ("XBT" in x or "BTC" in x) and (x.startswith("PF_") or x.startswith("PI_")))
    if not found:
        raise RuntimeError("No tradable Kraken BTC futures contract found")
    return found[0]


def fetch_history(session: requests.Session, symbol: str, start_ms: int, end_ms: int) -> list[Candle]:
    """Fetch all 15m bars by advancing the chart API's `from` cursor.

    Kraken chart API `from`/`to` parameters are Unix seconds. Each page is
    deduplicated and the cursor advances past the last returned candle.
    """
    url = f"{CHARTS_URL}/trade/{symbol}/{TIMEFRAME}"
    cursor = start_ms // 1000
    end_sec = end_ms // 1000
    bars: dict[int, Candle] = {}
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
    page_guard = 0
    while cursor < end_sec and page_guard < 100:
        page_guard += 1
        payload = request_json(session, url, {"from": cursor, "to": end_sec})
        rows = payload.get("candles", [])
        if not rows:
            break
        page: list[Candle] = []
        for row in rows:
            try:
                c = Candle(timestamp_ms(row["time"]), float(row["open"]), float(row["high"]),
                           float(row["low"]), float(row["close"]), float(row.get("volume", 0) or 0))
                if not all(math.isfinite(x) for x in (c.open, c.high, c.low, c.close)):
                    continue
                if c.high < max(c.open, c.close, c.low) or c.low > min(c.open, c.close, c.high):
                    continue
                if start_ms <= c.time < end_ms:
                    bars[c.time] = c
                    page.append(c)
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
        if not page:
            # If API returned only out-of-range data, avoid an infinite loop.
            break
        newest = max(c.time for c in page)
        next_cursor = newest // 1000 + (INTERVAL_MS // 1000)
        if next_cursor <= cursor:
            break
        cursor = next_cursor
        # Kraken explicitly reports whether the requested time range has more
        # candles beyond this page. Do not infer pagination from page length.
        if not payload.get("more_candles", False):
            break
    if page_guard >= 100:
        raise RuntimeError("Historical pagination exceeded 100 pages; refusing incomplete backtest")
    return [bars[k] for k in sorted(bars)]

# ---------------------- Exact Scanner 9 indicator engine -------------------
def sma(values: list[float | None], length: int) -> list[float | None]:
    out = [None] * len(values)
    for i in range(length - 1, len(values)):
        w = values[i-length+1:i+1]
        if all(x is not None for x in w): out[i] = sum(float(x) for x in w) / length
    return out


def rolling_extreme(values: list[float], length: int, highest: bool) -> list[float | None]:
    out = [None] * len(values); fn = max if highest else min
    for i in range(length - 1, len(values)): out[i] = fn(values[i-length+1:i+1])
    return out


def linreg_endpoint(values: list[float | None], length: int) -> list[float | None]:
    out = [None] * len(values); xm = (length - 1) / 2
    den = sum((x-xm)**2 for x in range(length))
    for i in range(length - 1, len(values)):
        w = values[i-length+1:i+1]
        if any(x is None for x in w): continue
        ym = sum(float(x) for x in w) / length
        slope = sum((x-xm)*(float(w[x])-ym) for x in range(length)) / den
        out[i] = ym + slope * (length - 1 - xm)
    return out


def sqzmom_histogram(candles: list[Candle]) -> list[float | None]:
    highs = [c.high for c in candles]; lows = [c.low for c in candles]
    closes: list[float | None] = [c.close for c in candles]
    hh = rolling_extreme(highs, KC_LENGTH, True); ll = rolling_extreme(lows, KC_LENGTH, False)
    sc = sma(closes, KC_LENGTH); src: list[float | None] = [None] * len(candles)
    for i in range(len(candles)):
        if hh[i] is not None and ll[i] is not None and sc[i] is not None:
            src[i] = closes[i] - (((float(hh[i]) + float(ll[i])) / 2 + float(sc[i])) / 2)
    return linreg_endpoint(src, KC_LENGTH)


def sqz_colors(hist: list[float | None]) -> list[str | None]:
    out: list[str | None] = [None] * len(hist)
    for i, v in enumerate(hist):
        if v is None: continue
        prev = hist[i-1] if i else None
        p = 0.0 if prev is None else float(prev)
        out[i] = ("LIGHT_GREEN" if v > p else "DARK_GREEN") if v > 0 else ("LIGHT_RED" if v < p else "DARK_RED")
    return out


BUY_PATTERNS = {("LIGHT_RED", "DARK_RED", "DARK_RED"), ("DARK_GREEN", "LIGHT_GREEN", "LIGHT_GREEN")}
SELL_PATTERNS = {("LIGHT_GREEN", "DARK_GREEN", "DARK_GREEN"), ("DARK_RED", "LIGHT_RED", "LIGHT_RED")}


def ema(values: list[float], length: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if not values: return out
    alpha = 2 / (length + 1); prev = values[0]; out[0] = prev
    for i in range(1, len(values)):
        prev = alpha * values[i] + (1-alpha) * prev; out[i] = prev
    return out


def wma(values: list[float | None], length: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values); den = length*(length+1)/2
    for i in range(length-1, len(values)):
        w = values[i-length+1:i+1]
        if any(x is None for x in w): continue
        out[i] = sum((j+1)*float(w[j]) for j in range(length)) / den
    return out


def rma(values: list[float], length: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) < length: return out
    cur = sum(values[:length]) / length; out[length-1] = cur
    for i in range(length, len(values)):
        cur = (cur*(length-1)+values[i])/length; out[i] = cur
    return out


def pmo_colors(candles: list[Candle]) -> list[str | None]:
    n = len(candles)
    if not n: return []
    raw = {k: [getattr(c, k) for c in candles] for k in ("open", "high", "low", "close")}
    e = {k: ema(v, PMO_LENGTH) for k, v in raw.items()}
    doubled = {k: [v[i]*2-float(e[k][i]) if e[k][i] is not None else None for i in range(n)] for k,v in raw.items()}
    cda = wma(doubled["close"], PMO_LENGTH)
    tr = []
    for i,c in enumerate(candles):
        if i == 0: tr.append(c.high-c.low)
        else:
            pc = candles[i-1].close
            tr.append(max(c.high-c.low, abs(c.high-pc), abs(c.low-pc)))
    atr = rma(tr, PMO_LENGTH)
    trend = 0; colors: list[str | None] = [None] * n
    for i in range(n):
        change = None
        if i > 0 and cda[i] is not None and cda[i-1] is not None and atr[i] not in (None, 0):
            change = (float(cda[i])-float(cda[i-1])) / float(atr[i])
        if change is not None:
            if change > PMO_LONG_THRESHOLD: trend = 1
            elif change < PMO_SHORT_THRESHOLD: trend = -1
        colors[i] = "GREEN" if trend == 1 else "RED"
    return colors


def signal_at(candles: list[Candle], i: int) -> tuple[str | None, tuple[str, ...] | None]:
    """Signal at candle i close, using no candles after i."""
    if i < max(60, PMO_LENGTH + 2, STOP_LOOKBACK-1): return None, None
    hist = sqzmom_histogram(candles[:i+1])
    colors = sqz_colors(hist)
    pat_raw = colors[i-2:i+1]
    if len(pat_raw) != 3 or any(x is None for x in pat_raw): return None, None
    pattern = tuple(str(x) for x in pat_raw)
    sqz = "BUY" if pattern in BUY_PATTERNS else "SELL" if pattern in SELL_PATTERNS else None
    if not sqz: return None, pattern
    pmo = pmo_colors(candles[:i+1])[-1]
    pmo_dir = "BUY" if pmo == "GREEN" else "SELL" if pmo == "RED" else None
    return (sqz if sqz == pmo_dir else None), pattern

# ---------------------------- Replay / accounting --------------------------
def adverse_price(price: float, direction: str, is_entry: bool) -> float:
    # BUY entry pays higher / BUY exit receives lower; inverse for SELL.
    adverse_up = (direction == "BUY") == is_entry
    return price * (1 + SLIPPAGE_RATE if adverse_up else 1 - SLIPPAGE_RATE)


def run_backtest(candles: list[Candle], period_start_ms: int) -> tuple[list[dict], dict]:
    if len(candles) < WARMUP_BARS + 10:
        raise RuntimeError(f"Not enough history: {len(candles)} bars; need at least {WARMUP_BARS+10}")
    # Precompute indicator streams once; signal_at slices history only through i.
    hist = sqzmom_histogram(candles)
    sqz_col = sqz_colors(hist)
    pmo_col = pmo_colors(candles)
    balance = INITIAL_BALANCE
    reserved_margin = 0.0
    positions: list[Position] = []
    trades: list[dict] = []
    signal_raw = signal_confirmed = entries_skipped = 0
    next_id = 1
    peak_equity = INITIAL_BALANCE
    max_dd = 0.0
    equity_curve: list[dict] = []
    period_indices = [i for i,c in enumerate(candles) if c.time >= period_start_ms]
    if not period_indices: raise RuntimeError("No candles found in requested 30-day period")
    first_i, last_i = period_indices[0], period_indices[-1]
    # Replay each candle in timestamp order. A close signal is queued and entered
    # only at the next candle's open, never at the signal candle's close.
    pending: dict | None = None
    for i in range(first_i, last_i + 1):
        c = candles[i]
        # 1) Execute previous candle's confirmed signal at this candle open.
        if pending is not None:
            direction = pending["direction"]
            free = balance - reserved_margin
            margin = max(0.0, free * MARGIN_FRACTION)
            if margin > 0:
                raw_entry = c.open
                entry = adverse_price(raw_entry, direction, True)
                stop = pending["stop"]
                risk = entry - stop if direction == "BUY" else stop - entry
                if risk > 0 and math.isfinite(risk):
                    target = entry + REWARD_RISK*risk if direction == "BUY" else entry - REWARD_RISK*risk
                    notional = margin * LEVERAGE
                    qty = notional / entry
                    fee = notional * TAKER_FEE_RATE
                    if balance - fee >= reserved_margin + margin:
                        before = balance
                        free_before = free
                        balance -= fee
                        reserved_margin += margin
                        positions.append(Position(next_id, direction, pending["signal_time"], c.time,
                                                  entry, stop, target, qty, margin, fee, before, free_before))
                        next_id += 1
                    else:
                        entries_skipped += 1
                else:
                    entries_skipped += 1
            else:
                entries_skipped += 1
            pending = None

        # 2) Check every independent open position against this candle.
        survivors: list[Position] = []
        for p in positions:
            stop_hit = c.low <= p.stop if p.direction == "BUY" else c.high >= p.stop
            target_hit = c.high >= p.target if p.direction == "BUY" else c.low <= p.target
            exit_reason = None; raw_exit = None
            if stop_hit and target_hit:
                # Intrabar order unknown: conservative assumption, SL first.
                exit_reason, raw_exit = "STOP_BOTH_TOUCHED_SL_FIRST", p.stop
            elif stop_hit:
                exit_reason = "STOP"
                # Gap through stop executes at worse candle open.
                raw_exit = min(p.stop, c.open) if p.direction == "BUY" else max(p.stop, c.open)
            elif target_hit:
                exit_reason, raw_exit = "TARGET", p.target
            if exit_reason is None:
                survivors.append(p); continue
            exit_price = adverse_price(float(raw_exit), p.direction, False)
            gross = (exit_price-p.entry)*p.qty if p.direction == "BUY" else (p.entry-exit_price)*p.qty
            exit_notional = p.qty * exit_price
            exit_fee = exit_notional * TAKER_FEE_RATE
            net_trade = gross - p.entry_fee - exit_fee
            balance += gross - exit_fee  # entry fee was deducted on entry
            reserved_margin -= p.margin
            trades.append({
                "trade_id": p.trade_id, "direction": p.direction,
                "signal_time_utc": utc(p.signal_time), "entry_time_utc": utc(p.entry_time),
                "exit_time_utc": utc(c.time), "entry_price": p.entry, "stop_price": p.stop,
                "target_price": p.target, "exit_price": exit_price, "exit_reason": exit_reason,
                "quantity_btc": p.qty, "leverage": LEVERAGE, "margin_usd": p.margin,
                "notional_usd": p.margin*LEVERAGE, "balance_before_entry": p.balance_before,
                "free_balance_before_entry": p.free_before, "entry_fee_usd": p.entry_fee,
                "exit_fee_usd": exit_fee, "gross_pnl_usd": gross, "net_pnl_usd": net_trade,
                "balance_after_exit": balance, "free_balance_after_exit": balance-reserved_margin,
                "bars_held": max(1, (c.time-p.entry_time)//INTERVAL_MS + 1),
            })
        positions = survivors

        # 3) Mark-to-market equity for drawdown only; margin remains collateral.
        unrealized = 0.0
        for p in positions:
            px = c.close
            unrealized += ((px-p.entry)*p.qty if p.direction == "BUY" else (p.entry-px)*p.qty)
        equity = balance + unrealized
        peak_equity = max(peak_equity, equity)
        dd = (peak_equity-equity)/peak_equity if peak_equity else 0.0
        max_dd = max(max_dd, dd)
        equity_curve.append({"time_utc": utc(c.time+INTERVAL_MS), "wallet_balance_usd": balance,
                             "reserved_margin_usd": reserved_margin, "free_balance_usd": balance-reserved_margin,
                             "unrealized_pnl_usd": unrealized, "equity_usd": equity,
                             "drawdown_pct": dd*100, "open_positions": len(positions)})

        # 4) Only at candle close, count and evaluate the now-closed candle.
        if c.time >= period_start_ms and i >= 2:
            pattern = tuple(str(x) for x in sqz_col[i-2:i+1]) if all(x is not None for x in sqz_col[i-2:i+1]) else None
            raw_dir = "BUY" if pattern in BUY_PATTERNS else "SELL" if pattern in SELL_PATTERNS else None
            if raw_dir:
                signal_raw += 1
                pmo_dir = "BUY" if pmo_col[i] == "GREEN" else "SELL" if pmo_col[i] == "RED" else None
                if pmo_dir == raw_dir:
                    signal_confirmed += 1
                    prior = candles[i-STOP_LOOKBACK+1:i+1]
                    stop = min(x.low for x in prior) if raw_dir == "BUY" else max(x.high for x in prior)
                    pending = {"direction": raw_dir, "signal_time": c.time, "stop": stop}

    # Remaining positions are deliberately not force-closed at test end.
    final_close = candles[last_i].close
    unrealized_final = sum(((final_close-p.entry)*p.qty if p.direction == "BUY" else
                            (p.entry-final_close)*p.qty) for p in positions)
    equity_final = balance + unrealized_final
    wins = sum(1 for t in trades if t["net_pnl_usd"] > 0)
    losses = sum(1 for t in trades if t["net_pnl_usd"] < 0)
    net_closed = sum(t["net_pnl_usd"] for t in trades)
    gross_profit = sum(t["net_pnl_usd"] for t in trades if t["net_pnl_usd"] > 0)
    gross_loss = sum(t["net_pnl_usd"] for t in trades if t["net_pnl_usd"] < 0)
    fees = sum(t["entry_fee_usd"]+t["exit_fee_usd"] for t in trades) + sum(p.entry_fee for p in positions)
    summary = {
        "market": "Kraken Futures BTC", "symbol": "", "timeframe": "15m",
        "period_start_utc": utc(candles[first_i].time), "period_end_utc": utc(candles[last_i].time+INTERVAL_MS),
        "candles_in_period": last_i-first_i+1, "warmup_candles_before_period": first_i,
        "initial_balance_usd": INITIAL_BALANCE, "wallet_balance_final_usd": balance,
        "reserved_margin_open_usd": reserved_margin, "free_balance_final_usd": balance-reserved_margin,
        "unrealized_pnl_open_usd": unrealized_final, "equity_final_usd": equity_final,
        "leverage": LEVERAGE, "margin_fraction_of_free_balance": MARGIN_FRACTION,
        "stop_lookback_closed_candles": STOP_LOOKBACK, "reward_risk": f"1:{REWARD_RISK:g}",
        "fee_rate_each_side": TAKER_FEE_RATE, "slippage_each_side": SLIPPAGE_RATE,
        "raw_sqzmom_signals": signal_raw, "confirmed_signals": signal_confirmed,
        "entries_skipped": entries_skipped, "closed_trades": len(trades),
        "open_trades_at_end": len(positions), "wins": wins, "losses": losses,
        "win_rate_pct": (wins/len(trades)*100) if trades else 0.0,
        "net_profit_closed_usd": net_closed, "gross_winning_trades_net_usd": gross_profit,
        "gross_losing_trades_net_usd": gross_loss, "total_fees_usd": fees,
        "max_drawdown_pct": max_dd*100, "assumed_liquidation": "NOT SIMULATED; stop/target replay only",
        "intrabar_collision_rule": "If SL and TP both touched in one 15m candle, SL is assumed first",
        "entry_rule": "Next 15m candle open after confirmed signal candle closes",
        "indicator_rule": "Both indicators evaluated only on closed 15m candles; 300 prior bars warm up indicators; no pre-period trades",
    }
    for p in positions:
        trades.append({"trade_id": p.trade_id, "direction": p.direction,
                       "signal_time_utc": utc(p.signal_time), "entry_time_utc": utc(p.entry_time),
                       "exit_time_utc": "OPEN_AT_TEST_END", "entry_price": p.entry,
                       "stop_price": p.stop, "target_price": p.target, "exit_price": "",
                       "exit_reason": "OPEN", "quantity_btc": p.qty, "leverage": LEVERAGE,
                       "margin_usd": p.margin, "notional_usd": p.margin*LEVERAGE,
                       "balance_before_entry": p.balance_before, "free_balance_before_entry": p.free_before,
                       "entry_fee_usd": p.entry_fee, "exit_fee_usd": 0.0,
                       "gross_pnl_usd": "", "net_pnl_usd": "", "balance_after_exit": "",
                       "free_balance_after_exit": "", "bars_held": max(1,(candles[last_i].time-p.entry_time)//INTERVAL_MS+1),
                       "unrealized_pnl_at_end_usd": ((final_close-p.entry)*p.qty if p.direction == "BUY" else (p.entry-final_close)*p.qty)})
    summary["symbol"] = getattr(run_backtest, "symbol", "")
    return trades, {"summary": summary, "equity_curve": equity_curve}


def save_outputs(trades: list[dict], result: dict, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "backtest_trades.csv"
    fields = sorted({k for row in trades for k in row})
    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields); w.writeheader(); w.writerows(trades)
    xlsx_path = out_dir / "backtest_report.xlsx"
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill, Alignment
        from openpyxl.utils import get_column_letter
    except ImportError as exc:
        raise RuntimeError("openpyxl missing; install requirements.txt") from exc
    wb = Workbook(); ws = wb.active; ws.title = "Summary"
    ws.append(["Metric", "Value"])
    for k,v in result["summary"].items(): ws.append([k, v])
    wt = wb.create_sheet("Trades")
    trade_fields = sorted({k for row in trades for k in row})
    wt.append(trade_fields)
    for row in trades: wt.append([row.get(k, "") for k in trade_fields])
    we = wb.create_sheet("Equity Curve")
    eq_fields = list(result["equity_curve"][0].keys()) if result["equity_curve"] else ["time_utc"]
    we.append(eq_fields)
    for row in result["equity_curve"]: we.append([row.get(k, "") for k in eq_fields])
    for sheet in wb.worksheets:
        sheet.freeze_panes = "A2"; sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="243B53")
            cell.alignment = Alignment(wrap_text=True)
        for col in sheet.columns:
            letter = get_column_letter(col[0].column)
            width = min(42, max(12, max(len(str(x.value or "")) for x in col[:200]) + 2))
            sheet.column_dimensions[letter].width = width
    wb.save(xlsx_path)
    return xlsx_path, csv_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Scanner 9 BTC 15m candle-by-candle backtest")
    parser.add_argument("--days", type=int, default=DAYS, help="Historical test days (default 30)")
    parser.add_argument("--out", default=".", help="Output directory")
    parser.add_argument("--symbol", default="", help="Optional explicit Kraken BTC Futures symbol")
    args = parser.parse_args()
    if args.days != 30:
        raise SystemExit("This locked test is configured for exactly 30 days; --days must be 30")
    now_ms = int(time.time()*1000)
    # Align end to the last fully closed 15m candle; request 30d plus warm-up.
    end_ms = (now_ms // INTERVAL_MS) * INTERVAL_MS
    start_ms = end_ms - DAYS*24*60*60*1000
    fetch_start = start_ms - WARMUP_BARS*INTERVAL_MS
    session = requests.Session()
    symbol = args.symbol.upper() if args.symbol else get_btc_symbol(session)
    print(f"Fetching {symbol} 15m history from {utc(fetch_start)} through {utc(end_ms)} ...", flush=True)
    candles = fetch_history(session, symbol, fetch_start, end_ms)
    # Reject missing candles instead of silently running a partial 30-day replay.
    expected = (end_ms-fetch_start)//INTERVAL_MS
    if len(candles) < expected*0.995:
        raise RuntimeError(f"Incomplete Kraken history: got {len(candles)} bars; expected about {expected}. Backtest aborted.")
    gaps = [(candles[i-1].time, candles[i].time) for i in range(1, len(candles))
            if candles[i].time-candles[i-1].time != INTERVAL_MS]
    if gaps:
        raise RuntimeError(f"Historical data contains {len(gaps)} missing/non-contiguous 15m intervals; refusing to run an unreliable replay. First gap: {utc(gaps[0][0])} -> {utc(gaps[0][1])}")
    run_backtest.symbol = symbol
    trades, result = run_backtest(candles, start_ms)
    result["summary"]["symbol"] = symbol
    result["summary"]["requested_history_bars"] = expected
    result["summary"]["received_history_bars"] = len(candles)
    result["summary"]["missing_history_bars_estimate"] = max(0, expected-len(candles))
    xlsx, csvfile = save_outputs(trades, result, Path(args.out))
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    print(f"Excel report: {xlsx.resolve()}")
    print(f"Trade CSV:    {csvfile.resolve()}")

if __name__ == "__main__":
    main()
