"""Export analysis-ready, non-secret market history into public date partitions.

The full SQLite database remains in Google Drive. This export deliberately
publishes selected market detail (closed candles, hourly ticker metrics,
order-book pressure summaries, and 5-minute trade-flow summaries), not raw
trade IDs or full order-book payloads.
"""
from __future__ import annotations

import json
import os
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

from config import DB_PATH

ROOT = Path("research/market_data")
MAX_FILE_BYTES = 8 * 1024 * 1024


def utc_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        return datetime.fromisoformat(value).astimezone(timezone.utc).date().isoformat()
    except (TypeError, ValueError):
        return None


def iso_hour(value: str | None) -> str | None:
    if not value:
        return None
    try:
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        dt = datetime.fromisoformat(value).astimezone(timezone.utc)
        return dt.replace(minute=0, second=0, microsecond=0).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError):
        return None


def parse_levels(raw: str) -> list[tuple[float, float]]:
    try:
        values = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    result = []
    for item in values if isinstance(values, list) else []:
        try:
            if isinstance(item, dict):
                price = float(item.get("price"))
                qty = float(item.get("qty", item.get("size", item.get("quantity"))))
            else:
                price, qty = float(item[0]), float(item[1])
            if price > 0 and qty >= 0:
                result.append((price, qty))
        except (TypeError, ValueError, IndexError):
            continue
    return result


def write_partition(kind: str, day: str, rows: list[dict]) -> list[dict]:
    folder = ROOT / kind
    folder.mkdir(parents=True, exist_ok=True)
    chunks: list[list[dict]] = []
    current: list[dict] = []
    current_bytes = 256 + len(kind.encode("utf-8")) + len(day.encode("utf-8"))
    for row in rows:
        row_bytes = len(json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"))
        added = row_bytes + (1 if current else 0)
        if current and current_bytes + added > MAX_FILE_BYTES:
            chunks.append(current)
            current = [row]
            current_bytes = 256 + len(kind.encode("utf-8")) + len(day.encode("utf-8")) + row_bytes
        elif current_bytes + added > MAX_FILE_BYTES:
            raise RuntimeError(f"Single export row exceeds {MAX_FILE_BYTES} bytes in {kind}/{day}")
        else:
            current.append(row)
            current_bytes += added
    if current or not chunks:
        chunks.append(current)
    outputs = []
    for index, chunk in enumerate(chunks):
        suffix = f"_part_{index:03d}"
        path = folder / f"{day}{suffix}.json"
        payload = {
            "schema_version": 1, "dataset": kind, "date_utc": day,
            "part": index, "parts_for_day": len(chunks),
            "row_count": len(chunk), "rows": chunk,
        }
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\\n"
        size = len(encoded.encode("utf-8"))
        path.write_text(encoded, encoding="utf-8")
        outputs.append({"path": path.as_posix(), "rows": len(chunk), "bytes": size})
    return outputs


def table_exists(db: sqlite3.Connection, name: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def export_candles(db: sqlite3.Connection) -> list[dict]:
    partitions: dict[str, list[dict]] = defaultdict(list)
    if not table_exists(db, "candles"):
        return []
    for r in db.execute("""
        SELECT symbol,timeframe,candle_time_ms,open,high,low,close,volume
        FROM candles ORDER BY candle_time_ms,symbol,timeframe
    """):
        stamp = datetime.fromtimestamp(int(r["candle_time_ms"]) / 1000, tz=timezone.utc)
        partitions[stamp.date().isoformat()].append({
            "symbol": r["symbol"], "timeframe": r["timeframe"],
            "time_utc": stamp.isoformat().replace("+00:00", "Z"),
            "time_ms": int(r["candle_time_ms"]),
            "open": r["open"], "high": r["high"], "low": r["low"],
            "close": r["close"], "volume": r["volume"],
        })
    return [part for day, rows in sorted(partitions.items()) for part in write_partition("candles", day, rows)]


def export_candle_gaps(db: sqlite3.Connection) -> list[dict]:
    intervals = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000}
    if not table_exists(db, "candles"):
        return []
    partitions: dict[str, list[dict]] = defaultdict(list)
    current_key = None
    previous_ms = None
    for r in db.execute("SELECT symbol,timeframe,candle_time_ms FROM candles ORDER BY symbol,timeframe,candle_time_ms"):
        key = (r["symbol"], r["timeframe"])
        stamp = int(r["candle_time_ms"])
        interval = intervals.get(r["timeframe"])
        if key == current_key and previous_ms is not None and interval and stamp - previous_ms > interval:
            missing = max(0, (stamp - previous_ms) // interval - 1)
            day = datetime.fromtimestamp(stamp / 1000, tz=timezone.utc).date().isoformat()
            partitions[day].append({
                "symbol": key[0], "timeframe": key[1],
                "previous_candle_time_ms": previous_ms, "next_candle_time_ms": stamp,
                "gap_intervals": int(missing),
            })
        current_key, previous_ms = key, stamp
    return [part for day, rows in sorted(partitions.items()) for part in write_partition("candle_gaps", day, rows)]

def export_tickers(db: sqlite3.Connection) -> list[dict]:
    groups: dict[tuple[str, str], list[sqlite3.Row]] = defaultdict(list)
    if not table_exists(db, "ticker_snapshots"):
        return []
    for r in db.execute("""
        SELECT symbol,captured_at,last_price,mark_price,bid,ask,volume_24h,
               volume_quote_24h,open_interest,funding_rate,funding_prediction,change_24h
        FROM ticker_snapshots ORDER BY captured_at,symbol
    """):
        hour = iso_hour(r["captured_at"])
        day = utc_date(r["captured_at"])
        if hour and day:
            groups[(day, hour + "|" + r["symbol"])].append(r)

    partitions: dict[str, list[dict]] = defaultdict(list)
    for (day, key), rows in groups.items():
        hour, symbol = key.split("|", 1)
        def vals(name: str) -> list[float]:
            return [float(r[name]) for r in rows if r[name] is not None]
        prices, oi, rates, spreads = vals("last_price"), vals("open_interest"), vals("funding_rate"), []
        for r in rows:
            if r["bid"] is not None and r["ask"] is not None and r["ask"] >= r["bid"]:
                spreads.append(float(r["ask"]) - float(r["bid"]))
        partitions[day].append({
            "symbol": symbol, "hour_utc": hour, "samples": len(rows),
            "price_first": prices[0] if prices else None,
            "price_last": prices[-1] if prices else None,
            "price_min": min(prices) if prices else None,
            "price_max": max(prices) if prices else None,
            "open_interest_first": oi[0] if oi else None,
            "open_interest_last": oi[-1] if oi else None,
            "open_interest_min": min(oi) if oi else None,
            "open_interest_max": max(oi) if oi else None,
            "funding_rate_last": rates[-1] if rates else None,
            "funding_prediction_last": rows[-1]["funding_prediction"],
            "volume_24h_last": rows[-1]["volume_24h"],
            "volume_quote_24h_last": rows[-1]["volume_quote_24h"],
            "change_24h_last": rows[-1]["change_24h"],
            "spread_mean": mean(spreads) if spreads else None,
        })
    return [part for day, rows in sorted(partitions.items()) for part in write_partition("ticker_hourly", day, rows)]


def export_orderbooks(db: sqlite3.Connection) -> list[dict]:
    groups: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    if not table_exists(db, "orderbook_snapshots"):
        return []
    for r in db.execute("""
        SELECT symbol,captured_at,bids_json,asks_json
        FROM orderbook_snapshots ORDER BY captured_at,symbol
    """):
        day, hour = utc_date(r["captured_at"]), iso_hour(r["captured_at"])
        if not day or not hour:
            continue
        bids, asks = parse_levels(r["bids_json"]), parse_levels(r["asks_json"])
        bid_depth = sum(q for _, q in bids[:10])
        ask_depth = sum(q for _, q in asks[:10])
        total = bid_depth + ask_depth
        best_bid = max((p for p, q in bids if q > 0), default=None)
        best_ask = min((p for p, q in asks if q > 0), default=None)
        mid = ((best_bid + best_ask) / 2) if best_bid and best_ask else None
        spread_bps = ((best_ask - best_bid) / mid * 10000) if mid and best_ask >= best_bid else None
        groups[(day, hour, r["symbol"])].append({
            "bid_depth_top10": bid_depth, "ask_depth_top10": ask_depth,
            "depth_imbalance": ((bid_depth - ask_depth) / total) if total else None,
            "best_bid": best_bid, "best_ask": best_ask, "spread_bps": spread_bps,
        })
    partitions: dict[str, list[dict]] = defaultdict(list)
    for (day, hour, symbol), items in groups.items():
        imbalances = [x["depth_imbalance"] for x in items if x["depth_imbalance"] is not None]
        spreads = [x["spread_bps"] for x in items if x["spread_bps"] is not None]
        partitions[day].append({
            "symbol": symbol, "hour_utc": hour, "samples": len(items),
            "bid_depth_top10_mean": mean(x["bid_depth_top10"] for x in items),
            "ask_depth_top10_mean": mean(x["ask_depth_top10"] for x in items),
            "depth_imbalance_mean": mean(imbalances) if imbalances else None,
            "depth_imbalance_min": min(imbalances) if imbalances else None,
            "depth_imbalance_max": max(imbalances) if imbalances else None,
            "spread_bps_mean": mean(spreads) if spreads else None,
        })
    return [part for day, rows in sorted(partitions.items()) for part in write_partition("orderbook_hourly", day, rows)]


def export_trade_flow(db: sqlite3.Connection) -> list[dict]:
    groups: dict[tuple[str, str, str], list[sqlite3.Row]] = defaultdict(list)
    if not table_exists(db, "trades"):
        return []
    for r in db.execute("""
        SELECT symbol,trade_time,price,size,side FROM trades ORDER BY trade_time,symbol
    """):
        try:
            raw = str(r["trade_time"])
            if raw.endswith("Z"):
                raw = raw[:-1] + "+00:00"
            dt = datetime.fromisoformat(raw).astimezone(timezone.utc)
        except (TypeError, ValueError):
            try:
                stamp = float(r["trade_time"])
                if stamp > 1_000_000_000_000:
                    stamp /= 1000
                dt = datetime.fromtimestamp(stamp, tz=timezone.utc)
            except (TypeError, ValueError, OSError):
                continue
        bucket = dt.replace(minute=(dt.minute // 5) * 5, second=0, microsecond=0)
        groups[(dt.date().isoformat(), bucket.isoformat().replace("+00:00", "Z"), r["symbol"])].append(r)

    partitions: dict[str, list[dict]] = defaultdict(list)
    for (day, bucket, symbol), rows in groups.items():
        buy = sell = total_value = total_size = 0.0
        buy_count = sell_count = 0
        for r in rows:
            size = float(r["size"] or 0)
            price = float(r["price"] or 0)
            side = str(r["side"] or "").lower()
            total_size += size
            total_value += size * price
            if side in {"buy", "b"}:
                buy += size
                buy_count += 1
            elif side in {"sell", "s"}:
                sell += size
                sell_count += 1
        partitions[day].append({
            "symbol": symbol, "bucket_utc": bucket, "trade_count": len(rows),
            "buy_count": buy_count, "sell_count": sell_count,
            "buy_size": buy, "sell_size": sell,
            "signed_volume_delta": buy - sell,
            "buy_sell_size_ratio": (buy / sell) if sell else None,
            "vwap": (total_value / total_size) if total_size else None,
        })
    return [part for day, rows in sorted(partitions.items()) for part in write_partition("trade_flow_5m", day, rows)]



def parse_utc_day(value: object, milliseconds: bool = False) -> str | None:
    try:
        if milliseconds:
            dt = datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc)
        else:
            raw = str(value)
            if raw.endswith("Z"):
                raw = raw[:-1] + "+00:00"
            try:
                dt = datetime.fromisoformat(raw).astimezone(timezone.utc)
            except ValueError:
                stamp = float(raw)
                if stamp > 1_000_000_000_000:
                    stamp /= 1000
                dt = datetime.fromtimestamp(stamp, tz=timezone.utc)
        return dt.date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def export_raw_table(db: sqlite3.Connection, table: str, time_column: str,
                     dataset: str, milliseconds: bool = False) -> list[dict]:
    if not table_exists(db, table):
        return []
    partitions: dict[str, list[dict]] = defaultdict(list)
    # Table/column names are fixed by this module, never user supplied.
    query = f'SELECT * FROM "{table}" ORDER BY "{time_column}"'
    for row in db.execute(query):
        day = parse_utc_day(row[time_column], milliseconds=milliseconds)
        if day:
            partitions[day].append({key: row[key] for key in row.keys()})
    return [
        part
        for day, rows in sorted(partitions.items())
        for part in write_partition(dataset, day, rows)
    ]


def export_collection_errors(db: sqlite3.Connection) -> list[dict]:
    partitions: dict[str, list[dict]] = defaultdict(list)
    if not table_exists(db, "collection_errors"):
        return []
    for r in db.execute("SELECT endpoint, symbol, occurred_at, error FROM collection_errors ORDER BY occurred_at"):
        day = utc_date(r["occurred_at"])
        if not day:
            continue
        error_text = str(r["error"] or "").strip()
        error_type = error_text.split(":", 1)[0][:120] if error_text else "UnknownError"
        partitions[day].append({
            "endpoint": r["endpoint"],
            "symbol": r["symbol"],
            "occurred_at_utc": r["occurred_at"],
            "error_type": error_type,
        })
    return [part for day, rows in sorted(partitions.items()) for part in write_partition("collection_errors", day, rows)]

def main() -> None:
    if not DB_PATH.exists() or DB_PATH.stat().st_size == 0:
        raise SystemExit(f"Market Hunter database is missing or empty: {DB_PATH}")
    db = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=60)
    db.row_factory = sqlite3.Row
    try:
        check = db.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok":
            raise RuntimeError(f"Database quick_check failed: {check}")
        outputs = {
            "candles": export_candles(db),
            "candle_gaps": export_candle_gaps(db),
            "ticker_hourly": export_tickers(db),
            "orderbook_hourly": export_orderbooks(db),
            "trade_flow_5m": export_trade_flow(db),
            "collection_errors": export_collection_errors(db),
            # Full raw publication is opt-in because the repository is public.
            **({
                "raw_candles": export_raw_table(db, "candles", "candle_time_ms", "raw_candles", milliseconds=True),
                "raw_ticker_snapshots": export_raw_table(db, "ticker_snapshots", "captured_at", "raw_ticker_snapshots"),
                "raw_orderbook_snapshots": export_raw_table(db, "orderbook_snapshots", "captured_at", "raw_orderbook_snapshots"),
                "raw_trades": export_raw_table(db, "trades", "trade_time", "raw_trades"),
                "raw_events": export_raw_table(db, "raw_events", "captured_at", "raw_events"),
                "raw_instruments": export_raw_table(db, "instruments", "updated_at", "raw_instruments"),
            } if os.getenv("PUBLISH_FULL_RAW_MARKET_DATA", "").strip().lower() == "true" else {}),
        }
        manifest = {
            "schema_version": 1,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "source": "Google Drive cumulative SQLite, restored into the validated GitHub Actions workspace",
            "access_policy": "Public selected analytical market data. The full SQLite database remains private in Drive. Full raw publication is opt-in via PUBLISH_FULL_RAW_MARKET_DATA=true because this GitHub repository is public; credentials and private account data are excluded.",
            "datasets": outputs,
        }
        ROOT.mkdir(parents=True, exist_ok=True)
        (ROOT / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        for name, parts in outputs.items():
            print(f"{name}: {len(parts)} date partitions, {sum(x['rows'] for x in parts)} rows")
        print(f"Published selected market-data manifest: {ROOT / 'manifest.json'}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
