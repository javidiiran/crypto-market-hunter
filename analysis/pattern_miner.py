"""Daily, time-ordered discovery of candidate pre-pump/pre-dump conditions.

Rules are hypotheses, not probabilities or trading signals. Thresholds are learned
on the oldest split, selected on a later validation split, and reported on a
chronologically newest holdout split.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from itertools import combinations

from config import DB_PATH

FEATURES = (
    "return_5m_pct", "return_15m_pct", "return_30m_pct", "return_1h_pct",
    "volume_ratio_20", "volume_zscore_20", "rsi_14", "atr_pct",
    "macd_histogram", "bollinger_width_pct", "candle_range_pct", "body_pct",
)
HORIZONS = (10, 20)


def _condition_match(row: dict, condition: dict) -> bool:
    value = row.get(condition["feature"])
    if value is None:
        return False
    if condition["op"] == ">=":
        return value >= condition["threshold"]
    return value <= condition["threshold"]


def _metrics(rows: list[dict], conditions: list[dict]) -> dict:
    matched = [r for r in rows if all(_condition_match(r, c) for c in conditions)]
    support = len(matched)
    hits = sum(int(r["target"]) for r in matched)
    return {"support": support, "hits": hits,
            "precision": hits / support if support else None}


def _quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    if len(ordered) < 2:
        return ordered[0]
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * q)))
    return ordered[index]


def _deoverlap_by_symbol(rows: list[dict], horizon: int) -> list[dict]:
    """Keep at most one labelled sample per symbol per forward-label horizon."""
    gap_ms = horizon * 60 * 60 * 1000
    kept = []
    last_by_symbol = {}
    for row in sorted(rows, key=lambda x: (x["symbol"], x["stamp"])):
        previous = last_by_symbol.get(row["symbol"])
        if previous is None or row["stamp"] - previous >= gap_ms:
            kept.append(row)
            last_by_symbol[row["symbol"]] = row["stamp"]
    return sorted(kept, key=lambda x: x["stamp"])


def _discover_one(rows: list[dict], horizon: int, direction: str) -> list[dict]:
    # Split by timestamp, not row, so symbols from the same market moment cannot
    # leak across train/validation/test. Purge one full label horizon at each
    # boundary because a training label must not look into validation/test.
    rows = _deoverlap_by_symbol(rows, horizon)
    stamps = sorted({r["stamp"] for r in rows})
    if len(stamps) < 30:
        return []
    train_cut = stamps[int(len(stamps) * 0.60) - 1]
    validation_cut = stamps[int(len(stamps) * 0.80) - 1]
    embargo_ms = horizon * 60 * 60 * 1000
    train = [r for r in rows if r["stamp"] <= train_cut - embargo_ms]
    validation = [r for r in rows if train_cut < r["stamp"] <= validation_cut - embargo_ms]
    test = [r for r in rows if r["stamp"] > validation_cut]
    if min(len(train), len(validation), len(test)) < 30:
        return []

    base_train = sum(r["target"] for r in train) / len(train)
    base_val = sum(r["target"] for r in validation) / len(validation)
    min_train = max(20, int(len(train) * 0.005))
    singles = []
    for feature in FEATURES:
        values = [r[feature] for r in train if r.get(feature) is not None]
        if len(values) < 30:
            continue
        for q in (0.25, 0.50, 0.75):
            threshold = _quantile(values, q)
            for op in (">=", "<="):
                condition = {"feature": feature, "op": op, "threshold": round(threshold, 8)}
                m = _metrics(train, [condition])
                if m["support"] < min_train or m["precision"] is None:
                    continue
                lift = m["precision"] / base_train if base_train > 0 else 0.0
                singles.append((lift, m["support"], condition))
    singles.sort(key=lambda x: (x[0], x[1]), reverse=True)
    selected_singles = [x[2] for x in singles[:12]]

    candidates = [[c] for c in selected_singles]
    for first, second in combinations(selected_singles, 2):
        if first["feature"] != second["feature"]:
            candidates.append([first, second])

    validated = []
    min_val = max(8, int(len(validation) * 0.005))
    for conditions in candidates:
        tr = _metrics(train, conditions)
        va = _metrics(validation, conditions)
        if tr["support"] < min_train or va["support"] < min_val or va["precision"] is None:
            continue
        val_lift = va["precision"] / base_val if base_val > 0 else 0.0
        if val_lift < 1.05:
            continue
        validated.append((val_lift, va["support"], conditions, tr, va))
    validated.sort(key=lambda x: (x[0], x[1]), reverse=True)

    discovered = []
    min_test = max(8, int(len(test) * 0.005))
    for val_lift, _, conditions, tr, va in validated[:30]:
        te = _metrics(test, conditions)
        if te["support"] < min_test:
            continue
        test_lift = te["precision"] / (sum(r["target"] for r in test) / len(test)) if te["precision"] is not None and sum(r["target"] for r in test) else None
        discovered.append({
            "horizon_hours": horizon,
            "direction": direction,
            "conditions": conditions,
            "train_support": tr["support"],
            "validation_support": va["support"],
            "test_support": te["support"],
            "train_precision": tr["precision"],
            "validation_precision": va["precision"],
            "test_precision": te["precision"],
            "validation_lift": val_lift,
            "test_lift": test_lift,
            "baseline_train": base_train,
            "baseline_validation": base_val,
            "baseline_test": sum(r["target"] for r in test) / len(test),
        })
    return discovered


def run_pattern_mining() -> dict:
    db = sqlite3.connect(str(DB_PATH), timeout=60)
    db.row_factory = sqlite3.Row
    try:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS pattern_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            discovered_at TEXT NOT NULL,
            samples_10h INTEGER NOT NULL,
            samples_20h INTEGER NOT NULL,
            patterns_found INTEGER NOT NULL,
            report_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS pattern_discoveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL,
            horizon_hours INTEGER NOT NULL,
            direction TEXT NOT NULL,
            conditions_json TEXT NOT NULL,
            train_support INTEGER NOT NULL,
            validation_support INTEGER NOT NULL,
            test_support INTEGER NOT NULL,
            train_precision REAL,
            validation_precision REAL,
            test_precision REAL,
            validation_lift REAL,
            test_lift REAL,
            metrics_json TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_patterns_run ON pattern_discoveries(run_id,horizon_hours,direction);
        """)
        all_patterns = []
        sample_counts = {}
        for horizon in HORIZONS:
            source = db.execute("""
                SELECT f.symbol,f.candle_time_ms,f.features_json,l.outcome
                FROM analysis_features f
                JOIN forward_labels l
                  ON l.symbol=f.symbol AND l.candle_time_ms=f.candle_time_ms
                WHERE f.timeframe='5m' AND l.horizon_hours=?
                  AND l.outcome IN ('UP_FIRST','DOWN_FIRST','NO_TARGET')
                ORDER BY f.candle_time_ms
            """, (horizon,)).fetchall()
            sample_counts[str(horizon)] = len(source)
            parsed = []
            for item in source:
                try:
                    features = json.loads(item["features_json"])
                except (TypeError, json.JSONDecodeError):
                    continue
                row = {"stamp": int(item["candle_time_ms"]), "symbol": item["symbol"]}
                for feature in FEATURES:
                    value = features.get(feature)
                    try:
                        row[feature] = float(value) if value is not None else None
                    except (TypeError, ValueError):
                        row[feature] = None
                row["outcome"] = item["outcome"]
                parsed.append(row)
            for direction, target_outcome in (("UP", "UP_FIRST"), ("DOWN", "DOWN_FIRST")):
                directional = [dict(r, target=int(r["outcome"] == target_outcome)) for r in parsed]
                all_patterns.extend(_discover_one(directional, horizon, direction))

        now = datetime.now(timezone.utc).isoformat()
        report = {
            "discovered_at": now,
            "sample_counts": sample_counts,
            "patterns_found": len(all_patterns),
            "patterns": all_patterns,
            "method": "60/20/20 chronological train/validation/test; one sample per symbol per horizon; one-horizon embargo at split boundaries; thresholds learned on train; rules selected on validation; newest holdout metrics reported separately.",
            "warning": "Exploratory candidate patterns only. Test precision is historical, not a future probability or guarantee. Cross-symbol market dependence remains possible, but same-symbol overlapping forward windows are reduced by horizon-based sampling and split-boundary embargoes.",
        }
        cur = db.execute("""
            INSERT INTO pattern_runs(discovered_at,samples_10h,samples_20h,patterns_found,report_json)
            VALUES(?,?,?,?,?)
        """, (now, sample_counts.get("10", 0), sample_counts.get("20", 0),
              len(all_patterns), json.dumps(report, separators=(",", ":"))))
        run_id = cur.lastrowid
        for p in all_patterns:
            db.execute("""
                INSERT INTO pattern_discoveries(
                    run_id,horizon_hours,direction,conditions_json,
                    train_support,validation_support,test_support,
                    train_precision,validation_precision,test_precision,
                    validation_lift,test_lift,metrics_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (run_id, p["horizon_hours"], p["direction"],
                  json.dumps(p["conditions"], separators=(",", ":")),
                  p["train_support"], p["validation_support"], p["test_support"],
                  p["train_precision"], p["validation_precision"], p["test_precision"],
                  p["validation_lift"], p["test_lift"], json.dumps(p, separators=(",", ":"))))
        db.commit()
        return report
    finally:
        db.close()


if __name__ == "__main__":
    print(json.dumps(run_pattern_mining(), indent=2))
