"""Current watchlist ranking using fresh features and validated mined patterns."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from config import DB_PATH


def _matches(features: dict, conditions: list[dict]) -> bool:
    for condition in conditions:
        value = features.get(condition["feature"])
        if value is None:
            return False
        if condition["op"] == ">=" and float(value) < float(condition["threshold"]):
            return False
        if condition["op"] == "<=" and float(value) > float(condition["threshold"]):
            return False
    return True


def _score(features: dict, patterns: list[dict] | None = None) -> tuple[float, str, list[str], list[dict]]:
    move = features.get("return_1h_pct")
    volume = features.get("volume_ratio_20")
    macd = features.get("macd_histogram")
    rsi = features.get("rsi_14")
    atr_pct = features.get("atr_pct")
    if move is None or volume is None or macd is None:
        return 0.0, "NEUTRAL", [], []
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

    matched = []
    for pattern in patterns or []:
        if pattern["direction"] != direction:
            continue
        if pattern.get("test_lift") is None or pattern["test_lift"] < 1.0:
            continue
        if pattern.get("test_support", 0) < 8:
            continue
        if _matches(features, pattern["conditions"]):
            matched.append({
                "horizon_hours": pattern["horizon_hours"],
                "direction": direction,
                "test_support": pattern["test_support"],
                "test_precision": pattern.get("test_precision"),
                "test_lift": pattern.get("test_lift"),
            })
    if matched:
        score += min(25.0, 12.5 * len(matched))
        reasons.extend(f"validated_pre_{'pump' if direction == 'UP' else 'dump'}_pattern_{p['horizon_hours']}h"
                       for p in matched)
    return min(100.0, round(score, 2)), direction, reasons, matched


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

        patterns = []
        try:
            latest_run = db.execute("SELECT MAX(id) FROM pattern_runs").fetchone()[0]
            if latest_run is not None:
                rows = db.execute("""
                    SELECT horizon_hours,direction,conditions_json,test_support,
                           test_precision,test_lift
                    FROM pattern_discoveries WHERE run_id=?
                """, (latest_run,)).fetchall()
                patterns = [{
                    "horizon_hours": int(p["horizon_hours"]),
                    "direction": p["direction"],
                    "conditions": json.loads(p["conditions_json"]),
                    "test_support": int(p["test_support"]),
                    "test_precision": p["test_precision"],
                    "test_lift": p["test_lift"],
                } for p in rows]
        except sqlite3.OperationalError:
            # First-ever run may not have completed pattern mining yet.
            patterns = []

        captured = datetime.now(timezone.utc).isoformat()
        candidates = []
        for row in latest:
            features = json.loads(row["features_json"])
            score, direction, reasons, matched = _score(features, patterns)
            if score < 35:
                continue
            item = {"symbol": row["symbol"], "direction": direction, "score": score,
                    "reasons": reasons, "matched_patterns": matched,
                    "features": features, "candle_time_ms": row["candle_time_ms"]}
            candidates.append(item)
        candidates.sort(key=lambda x: x["score"], reverse=True)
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
        """, [(captured, x["symbol"], x["direction"], x["score"],
               json.dumps(x["reasons"]), json.dumps(x["features"]), x["candle_time_ms"])
              for x in candidates])
        db.commit()
        return {
            "captured_at": captured,
            "patterns_available": len(patterns),
            "candidates": candidates,
            "note": "Heuristic watchlist ranking enhanced by chronologically validated pattern matches; scores are not probabilities or trading instructions.",
        }
    finally:
        db.close()


if __name__ == "__main__":
    print(json.dumps(run_hunter(), indent=2))
