"""Create an immutable nightly Hunter candidate version from the full historical database.

This produces a reproducible version package and evidence report. It does not
silently promote or modify live Hunter scoring rules.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from config import DB_PATH

OUT = Path("research")
VERSIONS = OUT / "versions"
TEHRAN = ZoneInfo("Asia/Tehran")


def _table_exists(db: sqlite3.Connection, name: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _columns(db: sqlite3.Connection, name: str) -> set[str]:
    return {row[1] for row in db.execute(f'PRAGMA table_info("{name}")')}


def build_candidate_version() -> dict:
    if not DB_PATH.exists():
        raise SystemExit(f"Database not found: {DB_PATH}")

    VERSIONS.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(DB_PATH), timeout=90)
    db.row_factory = sqlite3.Row
    try:
        integrity = db.execute("PRAGMA quick_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"SQLite quick_check failed: {integrity}")

        tables = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        counts = {}
        for table in sorted(tables):
            if table.startswith("sqlite_"):
                continue
            counts[table] = int(db.execute(
                f'SELECT COUNT(*) FROM "{table}"'
            ).fetchone()[0])

        latest_run = None
        patterns = []
        pattern_history = []
        if {"pattern_runs", "pattern_discoveries"}.issubset(tables):
            latest_run = db.execute(
                "SELECT MAX(id) FROM pattern_runs"
            ).fetchone()[0]
            pattern_history = [dict(r) for r in db.execute("""
                SELECT id, discovered_at, samples_10h, samples_20h, patterns_found
                FROM pattern_runs ORDER BY id
            """)]
            if latest_run is not None:
                rows = db.execute("""
                    SELECT horizon_hours, direction, conditions_json,
                           train_support, validation_support, test_support,
                           train_precision, validation_precision, test_precision,
                           validation_lift, test_lift, metrics_json
                    FROM pattern_discoveries
                    WHERE run_id=?
                    ORDER BY horizon_hours, direction, test_lift DESC
                """, (latest_run,)).fetchall()
                for row in rows:
                    item = dict(row)
                    item["conditions"] = json.loads(item.pop("conditions_json"))
                    item["metrics"] = json.loads(item.pop("metrics_json"))
                    patterns.append(item)

        evaluation_summary = []
        if "hunter_signal_evaluations" in tables:
            evaluation_summary = [dict(r) for r in db.execute("""
                SELECT horizon_hours, direction,
                       COUNT(*) AS total,
                       SUM(CASE WHEN directional_result='CORRECT' THEN 1 ELSE 0 END) AS correct,
                       SUM(CASE WHEN directional_result='WRONG' THEN 1 ELSE 0 END) AS wrong,
                       SUM(CASE WHEN directional_result='NO_TARGET' THEN 1 ELSE 0 END) AS no_target,
                       SUM(CASE WHEN directional_result='AMBIGUOUS' THEN 1 ELSE 0 END) AS ambiguous,
                       AVG(CASE WHEN directional_result IN ('CORRECT','WRONG')
                                THEN score END) AS mean_resolved_score
                FROM hunter_signal_evaluations
                GROUP BY horizon_hours, direction
                ORDER BY horizon_hours, direction
            """)]
            for row in evaluation_summary:
                resolved = int(row["correct"] or 0) + int(row["wrong"] or 0)
                row["resolved"] = resolved
                row["resolved_hit_rate"] = (
                    int(row["correct"] or 0) / resolved if resolved else None
                )

        historical_candidates = []
        if "hunter_candidates" in tables:
            historical_candidates = [dict(r) for r in db.execute("""
                SELECT id, captured_at, symbol, direction, score,
                       reasons_json, features_json, candle_time_ms
                FROM hunter_candidates ORDER BY captured_at, id
            """)]

        historical_evaluations = []
        if "hunter_signal_evaluations" in tables:
            historical_evaluations = [dict(r) for r in db.execute("""
                SELECT candidate_id, horizon_hours, evaluated_at, symbol,
                       direction, score, outcome, directional_result,
                       max_up_pct, max_down_pct
                FROM hunter_signal_evaluations
                ORDER BY candidate_id, horizon_hours
            """)]

        all_pattern_discoveries = []
        if "pattern_discoveries" in tables:
            all_pattern_discoveries = [dict(r) for r in db.execute("""
                SELECT run_id, horizon_hours, direction, conditions_json,
                       train_support, validation_support, test_support,
                       train_precision, validation_precision, test_precision,
                       validation_lift, test_lift, metrics_json
                FROM pattern_discoveries ORDER BY run_id, horizon_hours, direction, id
            """)]

        all_backtests = []
        if "backtest_runs" in tables:
            all_backtests = [dict(r) for r in db.execute("""
                SELECT id, created_at, horizon_hours, result_json
                FROM backtest_runs ORDER BY id
            """)]

        all_collection_errors = []
        if "collection_errors" in tables:
            all_collection_errors = [dict(r) for r in db.execute("""
                SELECT id, endpoint, symbol, occurred_at, error
                FROM collection_errors ORDER BY id
            """)]

        candidate_count = counts.get("hunter_candidates", 0)
        latest_candidate = None
        if "hunter_candidates" in tables:
            cols = _columns(db, "hunter_candidates")
            if "captured_at" in cols:
                latest_candidate = db.execute(
                    "SELECT MAX(captured_at) FROM hunter_candidates"
                ).fetchone()[0]

        code_sha = os.getenv("GITHUB_SHA")
        generated_utc = datetime.now(timezone.utc).isoformat()
        generated_tehran = datetime.now(TEHRAN).isoformat()
        version_number = len(list(VERSIONS.glob("hunter_candidate_v*.json"))) + 1
        version_id = f"HUNTER-CANDIDATE-{version_number:04d}"

        package = {
            "version_id": version_id,
            "status": "CANDIDATE_NOT_PROMOTED",
            "generated_at_utc": generated_utc,
            "generated_at_tehran": generated_tehran,
            "source_code_commit": code_sha,
            "database_integrity": integrity,
            "database_table_counts": counts,
            "historical_scope": {
                "candidate_records_from_database_start": candidate_count,
                "latest_candidate_capture_utc": latest_candidate,
                "all_pattern_runs_included_as_evidence": len(pattern_history),
                "latest_pattern_run_id": latest_run,
                "all_historical_evaluation_rows_included": counts.get(
                    "hunter_signal_evaluations", 0
                ),
            },
            "validated_patterns_from_latest_full_history_mining": patterns,
            "historical_pattern_run_index": pattern_history,
            "all_history_signal_performance": evaluation_summary,
            "all_historical_hunter_candidates": historical_candidates,
            "all_historical_signal_evaluations": historical_evaluations,
            "all_historical_pattern_discoveries": all_pattern_discoveries,
            "all_historical_backtest_runs": all_backtests,
            "all_historical_collection_errors": all_collection_errors,
            "engine_baseline": {
                "direction_source": "sign of 1h return",
                "score_rules": [
                    {"rule": "abs(1h return) 0.5%-3.0%", "points": 25},
                    {"rule": "abs(1h return) above 3.0%", "points": 8},
                    {"rule": "volume ratio >= 2.0", "points": 30},
                    {"rule": "volume ratio >= 1.5 and below 2.0", "points": 20},
                    {"rule": "MACD histogram aligned with direction", "points": 20},
                    {"rule": "directional RSI non-extreme zone", "points": 10},
                    {"rule": "positive measurable ATR percentage", "points": "up to 15"},
                    {"rule": "each matching validated pattern", "points": "12.5 up to 25"},
                    {"rule": "minimum candidate score", "points": 35},
                ],
                "live_engine_changed": False,
            },
            "promotion_policy": (
                "Candidate only. Do not replace live Hunter automatically. Require "
                "chronological walk-forward/out-of-sample comparison against the active "
                "version, adequate resolved sample sizes, stability by symbol and regime, "
                "and explicit human approval."
            ),
            "limitations": [
                "Historical outcomes do not guarantee future performance.",
                "Overlapping candidates and cross-symbol market dependence can inflate apparent sample size.",
                "This package includes research evidence and aggregate database coverage, not raw private market rows.",
            ],
        }
        canonical = json.dumps(package, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        package["package_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        filename = f"hunter_candidate_v{version_number:04d}_{stamp}"
        json_path = VERSIONS / f"{filename}.json"
        md_path = VERSIONS / f"{filename}.md"
        json_path.write_text(
            json.dumps(package, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

        lines = [
            f"# {version_id}",
            "",
            "- Status: CANDIDATE — NOT PROMOTED",
            f"- Generated (Tehran): {generated_tehran}",
            f"- Generated (UTC): {generated_utc}",
            f"- Source commit: {code_sha}",
            f"- Package SHA-256: {package['package_sha256']}",
            "",
            "## Full-history coverage",
            "",
            f"- Historical Hunter candidate records: {candidate_count:,}",
            f"- Historical pattern-mining runs: {len(pattern_history):,}",
            f"- Historical signal evaluations: {counts.get('hunter_signal_evaluations', 0):,}",
            f"- Latest full-history pattern run: {latest_run}",
            "",
            "## Historical performance",
            "",
            "| Horizon | Direction | Total | Resolved | Correct | Wrong | No target | Ambiguous | Hit rate |",
            "|---:|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for row in evaluation_summary:
            rate = row["resolved_hit_rate"]
            rate_text = "n/a" if rate is None else f"{rate:.1%}"
            lines.append(
                f"| {row['horizon_hours']}h | {row['direction']} | {row['total']} | "
                f"{row['resolved']} | {row['correct'] or 0} | {row['wrong'] or 0} | "
                f"{row['no_target'] or 0} | {row['ambiguous'] or 0} | {rate_text} |"
            )
        lines += [
            "",
            "## Validated patterns in this candidate",
            "",
            f"Patterns included: {len(patterns)}",
            "",
            "## Safety and promotion",
            "",
            "This is a research candidate generated from the cumulative database. "
            "It does not alter live Hunter rules. Promotion requires chronological "
            "out-of-sample validation, stability checks, and explicit approval.",
            "",
        ]
        md_path.write_text("\n".join(lines), encoding="utf-8")
        (VERSIONS / "latest_hunter_candidate.json").write_text(
            json.dumps(package, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(json.dumps({
            "version_id": version_id,
            "json": str(json_path),
            "markdown": str(md_path),
            "patterns": len(patterns),
            "historical_candidates": candidate_count,
            "historical_evaluations": counts.get("hunter_signal_evaluations", 0),
            "package_sha256": package["package_sha256"],
            "live_engine_changed": False,
        }, ensure_ascii=False, indent=2))
        return package
    finally:
        db.close()


if __name__ == "__main__":
    build_candidate_version()
