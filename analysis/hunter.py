"""Current watchlist ranking from recent market conditions; no trade execution."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from config import DB_PATH


def _score(features: dict) -> tuple[float,str,list[str]]:
    move = features.get("return_1h_pct")
    volume = features.get("volume_ratio_20")
    macd = features.get("macd_histogram")
    rsi = features.get("rsi_14")
    atr_pct = features.get("atr_pct")
    if move is None or volume is None or macd is None:
        return 0.0, "NEUTRAL", []
    direction = "UP" if move >= 0 else "DOWN"
    score = 0.0
    reasons = []
    if 0.5 <= abs(move) <= 3.0:
        score += 25
        reasons.append("early_1h_momentum")
    elif abs(move) > 3.0:
        score += 8
        reasons.append("already_extended_move")
    if volume >= 2.0:
        score += 30
        reasons.append("volume_spike_2x")
    elif volume >= 1.5:
        score += 20
        reasons.append("volume_above_average")
    if (direction == "UP" and macd > 0) or (direction == "DOWN" and macd < 0):
        score += 20
        reasons.append("macd_direction_alignment")
    if rsi is not None and ((direction == "UP" and 45 <= rsi <= 70) or
                            (direction == "DOWN" and 30 <= rsi <= 55)):
        score += 10
        reasons.append("rsi_not_extreme")
    if atr_pct is not None and atr_pct > 0:
        score += min(15.0, atr_pct * 3.0)
        reasons.append("measurable_volatility")
    return min(100.0, round(score,2)), direction, reasons


def run_hunter(limit: int = 25) -> dict:
    db = sqlite3.connect(str(DB_PATH), timeout=30)
    db.row_factory = sqlite3.Row
    try:
        latest = db.execute("""
            SELECT f.symbol,f.candle_time_ms,f.features_json
            FROM analysis_features f
            JOIN (SELECT symbol,MAX(candle_time_ms) AS stamp
                  FROM analysis_features WHERE timeframe='5m' GROUP BY symbol) x
              ON x.symbol=f.symbol AND x.stamp=f.candle_time_ms
            WHERE f.timeframe='5m'
        """).fetchall()
        captured = datetime.now(timezone.utc).isoformat()
        candidates = []
        for row in latest:
            features = json.loads(row["features_json"])
            score, direction, reasons = _score(features)
            if score < 35:
                continue
            item = {"symbol":row["symbol"],"direction":direction,"score":score,
                    "reasons":reasons,"features":features,"candle_time_ms":row["candle_time_ms"]}
            candidates.append(item)
        candidates.sort(key=lambda x:x["score"], reverse=True)
        candidates = candidates[:limit]
        db.execute("""
            CREATE TABLE IF NOT EXISTS hunter_candidates(
                id INTEGER PRIMARY KEY AUTOINCREMENT, captured_at TEXT NOT NULL,
                symbol TEXT NOT NULL, direction TEXT NOT NULL, score REAL NOT NULL,
                reasons_json TEXT NOT NULL, features_json TEXT NOT NULL,
                candle_time_ms INTEGER NOT NULL
            )
        """)
        db.executemany("""
            INSERT INTO hunter_candidates(
                captured_at,symbol,direction,score,reasons_json,features_json,candle_time_ms
            ) VALUES(?,?,?,?,?,?,?)
        """, [(captured,x["symbol"],x["direction"],x["score"],
               json.dumps(x["reasons"]),json.dumps(x["features"]),x["candle_time_ms"])
              for x in candidates])
        db.commit()
        return {"captured_at":captured,"candidates":candidates,
                "note":"Heuristic watchlist ranking only; not a probability, signal, or trading instruction."}
    finally:
        db.close()


if __name__ == "__main__":
    print(json.dumps(run_hunter(), indent=2))
