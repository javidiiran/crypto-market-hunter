"""Print a resilient, read-only database and per-symbol freshness summary."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from config import DB_PATH


def _parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def main() -> None:
    if not DB_PATH.is_file():
        print("Database summary unavailable: database file does not exist.")
        return

    db = sqlite3.connect(f"file:{DB_PATH.resolve()}?mode=ro", uri=True, timeout=30)
    try:
        tables = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        names = (
            "instruments", "ticker_snapshots", "candles", "analysis_features",
            "forward_labels", "pattern_runs", "pattern_discoveries",
            "orderbook_snapshots", "trades", "collection_errors",
            "hunter_candidates", "hunter_signal_evaluations",
        )
        print("Database table counts:")
        for table in names:
            if table in tables:
                count = db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                print(f"  {table}: {count:,}")

        now = datetime.now(timezone.utc)
        if "instruments" in tables:
            active = db.execute(
                "SELECT COUNT(*) FROM instruments WHERE is_active=1"
            ).fetchone()[0]
            print(f"Active instruments: {active:,}")

        if "ticker_snapshots" in tables:
            rows = db.execute("""
                SELECT symbol, MAX(captured_at) AS latest
                FROM ticker_snapshots GROUP BY symbol
            """).fetchall()
            ages = []
            for symbol, latest in rows:
                stamp = _parse_utc(latest)
                if stamp:
                    ages.append((symbol, max(0.0, (now - stamp).total_seconds()), latest))
            print(f"Ticker freshness coverage: {len(ages)} symbols with data")
            for minutes in (5, 15, 60):
                fresh = sum(age <= minutes * 60 for _, age, _ in ages)
                print(f"  fresh <= {minutes}m: {fresh}/{len(ages)}")
            if ages:
                oldest = max(ages, key=lambda item: item[1])
                newest = min(ages, key=lambda item: item[1])
                print(f"  newest ticker: {newest[0]} at {newest[2]}")
                print(f"  stalest ticker: {oldest[0]} at {oldest[2]} ({oldest[1]/60:.1f}m old)")

        if "collection_errors" in tables:
            row = db.execute(
                "SELECT MAX(occurred_at), COUNT(*) FROM collection_errors"
            ).fetchone()
            print(f"Collection errors: {row[1]:,}; latest: {row[0] or 'none'}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
