from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from learning import signal_evaluator


class HistoricalSignalEvaluatorTests(unittest.TestCase):
    def test_all_matured_candidates_are_classified_and_report_archived(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "market.sqlite3"
            db = sqlite3.connect(db_path)
            db.executescript("""
                CREATE TABLE hunter_candidates(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    captured_at TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    score REAL NOT NULL,
                    reasons_json TEXT NOT NULL,
                    features_json TEXT NOT NULL,
                    candle_time_ms INTEGER NOT NULL
                );
                CREATE TABLE forward_labels(
                    symbol TEXT NOT NULL,
                    candle_time_ms INTEGER NOT NULL,
                    horizon_hours INTEGER NOT NULL,
                    outcome TEXT NOT NULL,
                    max_up_pct REAL NOT NULL,
                    max_down_pct REAL NOT NULL,
                    bars_observed INTEGER NOT NULL,
                    PRIMARY KEY(symbol,candle_time_ms,horizon_hours)
                );
            """)
            candidates = [
                ("2026-01-01T00:00:00Z", "PF_A", "UP", 65, "[]", "{}", 1000),
                ("2026-01-01T00:00:00Z", "PF_B", "DOWN", 55, "[]", "{}", 2000),
                ("2026-01-01T00:00:00Z", "PF_C", "UP", 45, "[]", "{}", 3000),
                ("2026-01-01T00:00:00Z", "PF_D", "UP", 40, "[]", "{}", 4000),
                ("2026-01-01T00:00:00Z", "PF_E", "DOWN", 35, "[]", "{}", 5000),
            ]
            db.executemany("""
                INSERT INTO hunter_candidates(
                    captured_at,symbol,direction,score,reasons_json,features_json,candle_time_ms
                ) VALUES(?,?,?,?,?,?,?)
            """, candidates)
            labels = [
                ("PF_A", 1000, 10, "UP_FIRST", 12.0, -2.0, 120),
                ("PF_B", 2000, 10, "DOWN_FIRST", 2.0, -11.0, 120),
                ("PF_C", 3000, 10, "DOWN_FIRST", 3.0, -12.0, 120),
                ("PF_D", 4000, 10, "AMBIGUOUS_SAME_BAR", 11.0, -11.0, 120),
                ("PF_E", 5000, 10, "NO_TARGET", 4.0, -3.0, 120),
            ]
            db.executemany("""
                INSERT INTO forward_labels(
                    symbol,candle_time_ms,horizon_hours,outcome,max_up_pct,max_down_pct,bars_observed
                ) VALUES(?,?,?,?,?,?,?)
            """, labels)
            db.commit()
            db.close()

            with patch.object(signal_evaluator, "DB_PATH", db_path), \
                 patch.object(signal_evaluator, "REPORT", root / "learning_report.md"), \
                 patch.object(signal_evaluator, "ARCHIVE", root / "archive"):
                result = signal_evaluator.evaluate_all()
                self.assertEqual(result["candidate_rows_in_archive"], 5)
                self.assertEqual(result["candidate_horizon_evaluations"], 5)
                self.assertEqual(result["new_or_refreshed_evaluations"], 5)
                up = next(x for x in result["summaries"]
                          if x["horizon_hours"] == 10 and x["direction"] == "UP")
                self.assertEqual(up["correct"], 1)
                self.assertEqual(up["wrong"], 1)
                self.assertEqual(up["ambiguous"], 1)
                self.assertAlmostEqual(up["hit_rate_resolved"], 0.5)
                self.assertTrue((root / "learning_report.md").exists())
                self.assertEqual(len(list((root / "archive").glob("learning_*.json"))), 1)
                self.assertEqual(len(list((root / "archive").glob("learning_*.md"))), 1)


if __name__ == "__main__":
    unittest.main()
