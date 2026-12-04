"""Feature extraction and forward-outcome labeling on 5-minute candles."""
from __future__ import annotations

import argparse
import json
import logging
import sqlite3
from pathlib import Path

from config import DB_PATH
from analysis.feature_engine import build_features

log = logging.getLogger("market_hunter.analyzer")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(str(DB_PATH), timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE IF NOT EXISTS analysis_features (
        symbol TEXT NOT NULL, candle_time_ms INTEGER NOT NULL,
        timeframe TEXT NOT NULL, features_json TEXT NOT NULL,
        PRIMARY KEY(symbol,candle_time_ms,timeframe)
    );
    CREATE INDEX IF NOT EXISTS idx_features_time ON analysis_features(timeframe,candle_time_ms);
    CREATE TABLE IF NOT EXISTS forward_labels (
        symbol TEXT NOT NULL, candle_time_ms INTEGER NOT NULL,
        horizon_hours INTEGER NOT NULL, outcome TEXT NOT NULL,
        max_up_pct REAL NOT NULL, max_down_pct REAL NOT NULL,
        bars_observed INTEGER NOT NULL,
        PRIMARY KEY(symbol,candle_time_ms,horizon_hours)
    );
    """)
    db.commit()
    return db


def label_future(close: float, future: list[sqlite3.Row], target_pct: float = 10.0) -> tuple[str,float,float]:
    up = close * (1.0 + target_pct/100.0)
    down = close * (1.0 - target_pct/100.0)
    max_high = max((float(x["high"]) for x in future), default=close)
    min_low = min((float(x["low"]) for x in future), default=close)
    outcome = "NO_TARGET"
    for bar in future:
        hit_up = float(bar["high"]) >= up
        hit_down = float(bar["low"]) <= down
        if hit_up and hit_down:
            outcome = "AMBIGUOUS_SAME_BAR"
            break
        if hit_up:
            outcome = "UP_FIRST"
            break
        if hit_down:
            outcome = "DOWN_FIRST"
            break
    return outcome, (max_high/close-1.0)*100.0, (min_low/close-1.0)*100.0


def run_analysis() -> dict:
    db = connect()
    try:
        symbols = [r[0] for r in db.execute(
            "SELECT DISTINCT symbol FROM candles WHERE timeframe='5m' ORDER BY symbol"
        )]
        feature_rows = label_rows = 0
        for symbol in symbols:
            bars = db.execute("""
                SELECT candle_time_ms,open,high,low,close,volume
                FROM candles WHERE symbol=? AND timeframe='5m'
                ORDER BY candle_time_ms
            """, (symbol,)).fetchall()
            clean = []
            for b in bars:
                if None not in (b["open"],b["high"],b["low"],b["close"],b["volume"]):
                    clean.append({k: float(b[k]) for k in ("open","high","low","close","volume")} |
                                 {"time": int(b["candle_time_ms"])})
            if len(clean) < 60:
                continue
            for i in range(34, len(clean)):
                feats = build_features(clean[:i+1])
                if feats is None:
                    continue
                stamp = clean[i]["time"]
                db.execute("""
                    INSERT INTO analysis_features(symbol,candle_time_ms,timeframe,features_json)
                    VALUES(?,?,'5m',?)
                    ON CONFLICT(symbol,candle_time_ms,timeframe)
                    DO UPDATE SET features_json=excluded.features_json
                """, (symbol, stamp, json.dumps(feats, separators=(",",":"))))
                feature_rows += 1
                for horizon_hours, bars_ahead in ((10,120),(20,240)):
                    future = bars[i+1:i+1+bars_ahead]
                    if len(future) < bars_ahead:
                        continue
                    outcome, up_pct, down_pct = label_future(clean[i]["close"], future)
                    db.execute("""
                        INSERT INTO forward_labels(
                            symbol,candle_time_ms,horizon_hours,outcome,
                            max_up_pct,max_down_pct,bars_observed
                        ) VALUES(?,?,?,?,?,?,?)
                        ON CONFLICT(symbol,candle_time_ms,horizon_hours) DO UPDATE SET
                            outcome=excluded.outcome,max_up_pct=excluded.max_up_pct,
                            max_down_pct=excluded.max_down_pct,bars_observed=excluded.bars_observed
                    """, (symbol, stamp, horizon_hours, outcome, up_pct, down_pct, len(future)))
                    label_rows += 1
            db.commit()
            log.info("%s: processed %s five-minute candles", symbol, len(clean))
        return {"symbols": len(symbols), "features_upserted": feature_rows,
                "forward_labels_upserted": label_rows}
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build market features and 10h/20h forward labels.")
    parser.parse_args()
    print(json.dumps(run_analysis(), indent=2))
