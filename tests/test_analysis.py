import unittest
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from database.db import Database

from analysis.feature_engine import build_features
from analysis.analyzer import label_future


class FeatureEngineTests(unittest.TestCase):
    def test_features_are_created_from_closed_ohlcv_bars(self):
        bars = []
        for i in range(80):
            close = 100.0 + i * 0.15
            bars.append({
                "time": i * 300000,
                "open": close - 0.05,
                "high": close + 0.20,
                "low": close - 0.20,
                "close": close,
                "volume": 10.0 + (i % 5),
            })
        result = build_features(bars)
        self.assertIsNotNone(result)
        self.assertGreater(result["return_1h_pct"], 0)
        self.assertGreater(result["rsi_14"], 50)
        self.assertIsNotNone(result["atr_pct"])
        self.assertIsNotNone(result["macd_histogram"])

    def test_forward_label_detects_first_up_barrier(self):
        future = [
            {"high": 104.0, "low": 99.0},
            {"high": 111.0, "low": 101.0},
            {"high": 108.0, "low": 100.0},
        ]
        outcome, max_up, max_down = label_future(100.0, future)
        self.assertEqual(outcome, "UP_FIRST")
        self.assertAlmostEqual(max_up, 11.0)
        self.assertAlmostEqual(max_down, -1.0)

    def test_same_bar_two_sided_touch_is_ambiguous(self):
        future = [{"high": 111.0, "low": 89.0}]
        outcome, _, _ = label_future(100.0, future)
        self.assertEqual(outcome, "AMBIGUOUS_SAME_BAR")

    def test_database_discards_forming_candle(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Database(Path(folder) / "test.sqlite3")
            now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
            candles = [
                {"time": now_ms - 600_000, "open": 100, "high": 102, "low": 99, "close": 101, "volume": 10},
                {"time": now_ms - 1_000, "open": 101, "high": 103, "low": 100, "close": 102, "volume": 12},
            ]
            saved = db.save_candles("PF_XBTUSD", "5m", candles)
            self.assertEqual(saved, 1)
            count = db.conn.execute("SELECT COUNT(*) FROM candles").fetchone()[0]
            self.assertEqual(count, 1)
            db.close()


if __name__ == "__main__":
    unittest.main()
