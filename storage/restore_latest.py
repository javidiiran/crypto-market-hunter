"""Select the freshest valid cumulative SQLite snapshot before collection.

Candidates are isolated restore downloads. The live database is replaced only
after integrity/schema checks and a freshness comparison have completed.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from config import DB_PATH

ROOT = Path("data/restore")
REQUIRED = {
    "instruments", "ticker_snapshots", "candles", "orderbook_snapshots",
    "trades", "raw_events", "collection_errors", "collector_state",
}


def _to_epoch(value) -> float:
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        number = float(value)
        return number / 1000 if number > 10**12 else number
    raw = str(value).strip()
    if not raw:
        return 0.0
    try:
        number = float(raw)
        return number / 1000 if number > 10**12 else number
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except ValueError:
        return 0.0


def _inspect(path: Path) -> tuple[float, int] | None:
    if not path.is_file() or path.stat().st_size <= 0:
        return None
    try:
        db = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=60)
        try:
            check = db.execute("PRAGMA quick_check").fetchone()
            if not check or check[0] != "ok":
                return None
            tables = {r[0] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
            if not REQUIRED.issubset(tables):
                return None
            latest = 0.0
            queries = (
                ("collector_state", "updated_at"),
                ("ticker_snapshots", "captured_at"),
                ("candles", "received_at"),
                ("orderbook_snapshots", "captured_at"),
                ("trades", "trade_time"),
            )
            for table, column in queries:
                row = db.execute(f'SELECT MAX("{column}") FROM "{table}"').fetchone()
                latest = max(latest, _to_epoch(row[0] if row else None))
            return latest, path.stat().st_size
        finally:
            db.close()
    except (sqlite3.Error, OSError):
        return None


def main() -> None:
    # Prefer the full working checkpoint on an exact freshness tie so
    # derived research history survives; fresher raw archives still win by timestamp.
    # Prefer the post-research checkpoint on an exact freshness tie.
    candidates = [
        ROOT / "artifact_research" / "market_hunter.sqlite3",
        ROOT / "artifact" / "market_hunter.sqlite3",
        ROOT / "drive" / "market_hunter.sqlite3",
        ROOT / "r2" / "market_hunter.sqlite3",
    ]
    valid = []
    for priority, path in enumerate(candidates):
        result = _inspect(path)
        if result is not None:
            freshness, size = result
            valid.append((freshness, priority, size, path))
            print(
                f"Valid restore candidate: {path}; "
                f"latest-data-epoch={freshness:.3f}; bytes={size}"
            )
        else:
            print(f"Restore candidate unavailable or invalid: {path}")

    if not valid:
        raise SystemExit(
            "No valid cumulative database could be restored. "
            "Collection is stopped to protect historical data; no empty database will be created."
        )

    # Freshness wins. On a tie: post-research artifact, rolling artifact, Drive, then R2.
    valid.sort(key=lambda item: (item[0], -item[1]), reverse=True)
    freshness, priority, size, source = valid[0]
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=DB_PATH.name + ".", suffix=".restore", dir=str(DB_PATH.parent)
    )
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        shutil.copy2(source, temporary)
        checked = _inspect(temporary)
        if checked is None:
            raise RuntimeError("Selected restore candidate failed final validation.")
        os.replace(temporary, DB_PATH)
    finally:
        if temporary.exists():
            temporary.unlink()

    print(
        f"Selected newest cumulative database from {source}; "
        f"latest-data-epoch={freshness:.3f}; bytes={size}"
    )


if __name__ == "__main__":
    main()
