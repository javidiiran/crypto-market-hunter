"""Transparent baseline evaluation; this is research, not a predictive guarantee."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from config import DB_PATH


def run_backtest(horizon_hours: int = 20) -> dict:
    db = sqlite3.connect(str(DB_PATH), timeout=30)
    db.row_factory = sqlite3.Row
    try:
        rows = db.execute("""
            SELECT f.symbol,f.features_json,l.outcome,l.max_up_pct,l.max_down_pct
            FROM analysis_features f
            JOIN forward_labels l
              ON l.symbol=f.symbol AND l.candle_time_ms=f.candle_time_ms
            WHERE f.timeframe='5m' AND l.horizon_hours=?
        """, (horizon_hours,)).fetchall()
        evaluated = []
        for row in rows:
            x = json.loads(row["features_json"])
            move = x.get("return_1h_pct")
            volume_ratio = x.get("volume_ratio_20")
            macd_hist = x.get("macd_histogram")
            if move is None or volume_ratio is None or abs(move) < 1.0 or abs(move) > 3.0:
                continue
            if volume_ratio < 1.5 or macd_hist is None:
                continue
            direction = "UP" if move > 0 else "DOWN"
            aligned = (macd_hist > 0) if direction == "UP" else (macd_hist < 0)
            if not aligned:
                continue
            outcome = row["outcome"]
            success = (outcome == "UP_FIRST" and direction == "UP") or (
                outcome == "DOWN_FIRST" and direction == "DOWN")
            evaluated.append({
                "symbol": row["symbol"], "direction": direction,
                "outcome": outcome, "success": success,
                "max_up_pct": row["max_up_pct"], "max_down_pct": row["max_down_pct"]
            })
        total = len(evaluated)
        decided = [x for x in evaluated if x["outcome"] in ("UP_FIRST","DOWN_FIRST")]
        wins = sum(1 for x in decided if x["success"])
        result = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "horizon_hours": horizon_hours,
            "rule": "1h absolute return 1%-3%, 20-bar volume ratio >=1.5, MACD histogram aligned",
            "samples": total,
            "resolved_samples": len(decided),
            "wins": wins,
            "hit_rate_on_resolved": (wins/len(decided)) if decided else None,
            "outcomes": {k: sum(1 for x in evaluated if x["outcome"] == k)
                         for k in ("UP_FIRST","DOWN_FIRST","NO_TARGET","AMBIGUOUS_SAME_BAR")},
            "note": "Historical exploratory baseline only. No out-of-sample guarantee; overlapping samples are not independent."
        }
        db.execute("""
            CREATE TABLE IF NOT EXISTS backtest_runs(
                id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL,
                horizon_hours INTEGER NOT NULL, result_json TEXT NOT NULL
            )
        """)
        db.execute("INSERT INTO backtest_runs(created_at,horizon_hours,result_json) VALUES(?,?,?)",
                   (result["created_at"], horizon_hours, json.dumps(result)))
        db.commit()
        return result
    finally:
        db.close()


if __name__ == "__main__":
    results = [run_backtest(horizon) for horizon in (10, 20)]
    print(json.dumps({"backtests": results}, indent=2))
