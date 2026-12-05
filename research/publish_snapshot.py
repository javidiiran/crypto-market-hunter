"""Publish a compact, read-only research snapshot for ChatGPT continuity.

Only aggregate counts, latest timestamps, current Hunter candidates and recent
collection errors are published. Raw market rows and credentials stay in SQLite
and GitHub Secrets respectively.
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from config import DB_PATH

OUT = Path("research")
ARCHIVE = OUT / "archive"
JSON_PATH = OUT / "latest_snapshot.json"
MD_PATH = OUT / "latest_report.md"


def table_exists(db: sqlite3.Connection, name: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def columns(db: sqlite3.Connection, name: str) -> set[str]:
    return {row[1] for row in db.execute(f"PRAGMA table_info({name})")}


def main() -> None:
    if not DB_PATH.exists():
        raise SystemExit(f"Database not found: {DB_PATH}")

    db = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        names = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        counts = {}
        for name in sorted(names):
            if name.startswith("sqlite_"):
                continue
            counts[name] = int(db.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])

        latest_candles = []
        if "candles" in names:
            latest_candles = [dict(r) for r in db.execute("""
                SELECT timeframe, COUNT(*) AS rows,
                       MAX(candle_time_ms) AS latest_candle_time_ms,
                       COUNT(DISTINCT symbol) AS symbols
                FROM candles GROUP BY timeframe ORDER BY timeframe
            """)]

        latest_ticker = None
        if "ticker_snapshots" in names:
            cols = columns(db, "ticker_snapshots")
            if "captured_at" in cols:
                latest_ticker = db.execute(
                    "SELECT MAX(captured_at) FROM ticker_snapshots"
                ).fetchone()[0]

        candidates = []
        if "hunter_candidates" in names:
            cols = columns(db, "hunter_candidates")
            wanted = [c for c in (
                "captured_at", "symbol", "direction", "score",
                "reasons_json", "candle_time_ms"
            ) if c in cols]
            if wanted and "captured_at" in cols:
                sql = "SELECT " + ",".join('"' + c + '"' for c in wanted)
                sql += ' FROM hunter_candidates ORDER BY captured_at DESC LIMIT 20'
                for row in db.execute(sql):
                    item = dict(row)
                    if item.get("reasons_json"):
                        try:
                            item["reasons"] = json.loads(item.pop("reasons_json"))
                        except (TypeError, ValueError):
                            item.pop("reasons_json", None)
                    candidates.append(item)

        errors = []
        if "collection_errors" in names:
            cols = columns(db, "collection_errors")
            if {"endpoint", "symbol", "occurred_at", "error"}.issubset(cols):
                errors = [dict(r) for r in db.execute("""
                    SELECT endpoint, symbol, occurred_at, error
                    FROM collection_errors ORDER BY id DESC LIMIT 10
                """)]

        learning_summary = []
        if "hunter_signal_evaluations" in names:
            learning_summary = [dict(r) for r in db.execute("""
                SELECT horizon_hours, direction,
                       COUNT(*) AS total,
                       SUM(CASE WHEN directional_result='CORRECT' THEN 1 ELSE 0 END) AS correct,
                       SUM(CASE WHEN directional_result='WRONG' THEN 1 ELSE 0 END) AS wrong,
                       SUM(CASE WHEN directional_result='NO_TARGET' THEN 1 ELSE 0 END) AS no_target,
                       SUM(CASE WHEN directional_result='AMBIGUOUS' THEN 1 ELSE 0 END) AS ambiguous
                FROM hunter_signal_evaluations
                GROUP BY horizon_hours, direction
                ORDER BY horizon_hours, direction
            """)]
            for item in learning_summary:
                resolved = int(item.get("correct") or 0) + int(item.get("wrong") or 0)
                item["resolved"] = resolved
                item["hit_rate_resolved"] = (
                    int(item.get("correct") or 0) / resolved if resolved else None
                )

        historical_candidates = []
        if "hunter_candidates" in names:
            for row in db.execute("""
                SELECT id, captured_at, symbol, direction, score,
                       reasons_json, features_json, candle_time_ms
                FROM hunter_candidates ORDER BY id
            """):
                item = dict(row)
                for source, target in (("reasons_json", "reasons"), ("features_json", "features")):
                    try:
                        item[target] = json.loads(item.pop(source))
                    except (TypeError, ValueError):
                        item.pop(source, None)
                historical_candidates.append(item)

        pattern_runs = []
        if "pattern_runs" in names:
            for row in db.execute("""
                SELECT id, discovered_at, samples_10h, samples_20h,
                       patterns_found, report_json
                FROM pattern_runs ORDER BY id
            """):
                item = dict(row)
                try:
                    item["report"] = json.loads(item.pop("report_json"))
                except (TypeError, ValueError):
                    item.pop("report_json", None)
                pattern_runs.append(item)

        pattern_discoveries = []
        if "pattern_discoveries" in names:
            for row in db.execute("""
                SELECT id, run_id, horizon_hours, direction, conditions_json,
                       train_support, validation_support, test_support,
                       train_precision, validation_precision, test_precision,
                       validation_lift, test_lift, metrics_json
                FROM pattern_discoveries ORDER BY id
            """):
                item = dict(row)
                for source, target in (("conditions_json", "conditions"), ("metrics_json", "metrics")):
                    try:
                        item[target] = json.loads(item.pop(source))
                    except (TypeError, ValueError):
                        item.pop(source, None)
                pattern_discoveries.append(item)

        backtest_runs = []
        if "backtest_runs" in names:
            for row in db.execute("""
                SELECT id, created_at, horizon_hours, result_json
                FROM backtest_runs ORDER BY id
            """):
                item = dict(row)
                try:
                    item["result"] = json.loads(item.pop("result_json"))
                except (TypeError, ValueError):
                    item.pop("result_json", None)
                backtest_runs.append(item)

        signal_evaluations = []
        if "hunter_signal_evaluations" in names:
            signal_evaluations = [dict(row) for row in db.execute("""
                SELECT candidate_id, horizon_hours, evaluated_at, symbol, direction,
                       score, outcome, directional_result, max_up_pct, max_down_pct
                FROM hunter_signal_evaluations ORDER BY candidate_id, horizon_hours
            """)]

        snapshot = {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "github_run_id": os.getenv("GITHUB_RUN_ID"),
            "github_run_number": os.getenv("GITHUB_RUN_NUMBER"),
            "github_sha": os.getenv("GITHUB_SHA"),
            "database_path": str(DB_PATH),
            "database_bytes": DB_PATH.stat().st_size,
            "table_counts": counts,
            "latest_ticker_capture_utc": latest_ticker,
            "candles_by_timeframe": latest_candles,
            "latest_hunter_candidates": candidates,
            "all_historical_hunter_candidates": historical_candidates,
            "all_pattern_runs": pattern_runs,
            "all_pattern_discoveries": pattern_discoveries,
            "all_backtest_runs": backtest_runs,
            "all_hunter_signal_evaluations": signal_evaluations,
            "historical_hunter_learning": learning_summary,
            "recent_collection_errors": errors,
            "data_policy": "Complete historical research outputs and Hunter evaluations; raw market microdata and secrets remain outside this public snapshot.",
        }

        OUT.mkdir(parents=True, exist_ok=True)
        ARCHIVE.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        run_id = os.getenv("GITHUB_RUN_ID", "manual")
        archive_json = ARCHIVE / f"snapshot_{stamp}_run_{run_id}.json"
        archive_md = ARCHIVE / f"snapshot_{stamp}_run_{run_id}.md"
        JSON_PATH.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        lines = [
            "# Crypto Market Hunter — latest research snapshot",
            "",
            f"- Generated (UTC): {snapshot['generated_at_utc']}",
            f"- GitHub run: {snapshot['github_run_number']} (ID {snapshot['github_run_id']})",
            f"- Code revision: {snapshot['github_sha']}",
            f"- SQLite size: {snapshot['database_bytes']:,} bytes",
            f"- Latest ticker capture: {latest_ticker or 'not available'}",
            "",
            "## Database table counts",
            "",
            "| Table | Rows |",
            "|---|---:|",
        ]
        lines.extend(f"| {name} | {count:,} |" for name, count in sorted(counts.items()))
        lines += ["", "## Candle coverage", "", "| Timeframe | Symbols | Rows | Latest candle (ms) |",
                  "|---|---:|---:|---:|"]
        lines.extend(
            f"| {r['timeframe']} | {r['symbols']} | {r['rows']:,} | {r['latest_candle_time_ms']} |"
            for r in latest_candles
        )
        lines += ["", "## Latest Hunter candidates", ""]
        if candidates:
            lines += ["| Captured at | Symbol | Direction | Score | Reasons |",
                      "|---|---|---|---:|---|"]
            for c in candidates:
                reasons = ", ".join(c.get("reasons", []))
                lines.append(
                    f"| {c.get('captured_at','')} | {c.get('symbol','')} | "
                    f"{c.get('direction','')} | {c.get('score','')} | {reasons} |"
                )
        else:
            lines.append("No Hunter candidates are recorded yet.")
        lines += ["", "## Historical Hunter signal evaluation", ""]
        if learning_summary:
            lines += [
                "| Horizon | Direction | Total | Correct | Wrong | No target | Ambiguous | Resolved hit rate |",
                "|---:|---|---:|---:|---:|---:|---:|---:|",
            ]
            for item in learning_summary:
                rate = item["hit_rate_resolved"]
                rate_text = "n/a" if rate is None else f"{rate:.1%}"
                lines.append(
                    f"| {item['horizon_hours']}h | {item['direction']} | {item['total']} | "
                    f"{item['correct'] or 0} | {item['wrong'] or 0} | "
                    f"{item['no_target'] or 0} | {item['ambiguous'] or 0} | {rate_text} |"
                )
            lines += ["", "Detailed report: [research/learning_report.md](learning_report.md)"]
        else:
            lines.append("No historical Hunter evaluation results are available yet.")

        lines += ["", "## Recent collection errors", ""]
        if errors:
            for e in errors:
                lines.append(
                    f"- {e.get('occurred_at')}: {e.get('endpoint')} / "
                    f"{e.get('symbol') or 'all'} — {e.get('error')}"
                )
        else:
            lines.append("No collection errors are recorded.")
        lines += ["", "> This file is a compact continuity snapshot, not the source database. "
                  "The cumulative SQLite database remains in Google Drive.", ""]
        rendered = "\n".join(lines)
        MD_PATH.write_text(rendered, encoding="utf-8")
        archive_json.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        archive_md.write_text(rendered, encoding="utf-8")
        print(f"Published current snapshot: {JSON_PATH} and {MD_PATH}")
        print(f"Created immutable research archive: {archive_json} and {archive_md}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
