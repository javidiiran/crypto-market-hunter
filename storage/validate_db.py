"""Read-only integrity gate for restored cumulative Market Hunter databases."""
from __future__ import annotations

import json
import sqlite3

from config import DB_PATH

REQUIRED_TABLES = {
    "instruments", "ticker_snapshots", "candles", "orderbook_snapshots",
    "trades", "raw_events", "collection_errors", "collector_state",
}


def validate() -> dict:
    if not DB_PATH.exists():
        return {"exists": False, "valid": True, "message": "Fresh database; no prior archive to validate."}
    if DB_PATH.stat().st_size <= 0:
        raise RuntimeError("Database file is empty; refusing to collect or overwrite backups.")
    db = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=60)
    try:
        check = db.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok":
            raise RuntimeError(f"SQLite quick_check failed: {check}")
        tables = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        missing = sorted(REQUIRED_TABLES - tables)
        if missing:
            raise RuntimeError(f"Database schema is incomplete; missing tables: {missing}")
        counts = {
            name: int(db.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])
            for name in sorted(REQUIRED_TABLES)
        }
        return {
            "exists": True, "valid": True, "bytes": DB_PATH.stat().st_size,
            "tables": len(tables), "required_table_rows": counts,
        }
    finally:
        db.close()


if __name__ == "__main__":
    print(json.dumps(validate(), ensure_ascii=False, indent=2))
