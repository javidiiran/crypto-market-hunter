from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research import export_selected_market_data as exporter


class JsonPartitionExportTests(unittest.TestCase):
    def test_partition_is_valid_json_without_literal_backslash_n_suffix(self):
        rows = [{
            "symbol": "PF_XBTUSD",
            "timeframe": "1h",
            "time_ms": 1796490000000,
            "close": 91000.0,
        }]

        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(exporter, "ROOT", Path(temporary)):
                outputs = exporter.write_partition("candles", "2026-12-05", rows)
                self.assertEqual(len(outputs), 1)
                path = Path(outputs[0]["path"])
                raw = path.read_text(encoding="utf-8")

        self.assertTrue(raw.endswith("\n"))
        self.assertFalse(raw.endswith("\\n"))
        payload = json.loads(raw)
        self.assertEqual(payload["dataset"], "candles")
        self.assertEqual(payload["row_count"], 1)
        self.assertEqual(payload["rows"], rows)


if __name__ == "__main__":
    unittest.main()
