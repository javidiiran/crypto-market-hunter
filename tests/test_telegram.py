import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from notifications.telegram import send_message, send_latest_candidates


class TelegramNotificationTests(unittest.TestCase):
    def setUp(self):
        self.old_token = os.environ.get("TELEGRAM_BOT_TOKEN")
        self.old_chat = os.environ.get("TELEGRAM_CHAT_ID")
        os.environ["TELEGRAM_BOT_TOKEN"] = "test-token"
        os.environ["TELEGRAM_CHAT_ID"] = "123456"

    def tearDown(self):
        if self.old_token is None:
            os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        else:
            os.environ["TELEGRAM_BOT_TOKEN"] = self.old_token
        if self.old_chat is None:
            os.environ.pop("TELEGRAM_CHAT_ID", None)
        else:
            os.environ["TELEGRAM_CHAT_ID"] = self.old_chat

    @patch("notifications.telegram.requests.post")
    def test_send_message_uses_chat_and_html(self, post):
        class Response:
            ok = True
            status_code = 200
            def raise_for_status(self):
                pass
            def json(self):
                return {"ok": True, "result": {"message_id": 7}}
        post.return_value = Response()
        result = send_message("<b>test</b>")
        self.assertEqual(result["message_id"], 7)
        self.assertEqual(post.call_args.kwargs["json"]["chat_id"], "123456")

    @patch("notifications.telegram.send_message")
    def test_candidate_alert_is_sent_once_per_symbol_direction_and_candle(self, send):
        send.return_value = {"message_id": 9}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "market.sqlite3"
            import sqlite3
            db = sqlite3.connect(path)
            db.execute("""
                CREATE TABLE hunter_candidates(
                    id INTEGER PRIMARY KEY, captured_at TEXT, symbol TEXT,
                    direction TEXT, score REAL, reasons_json TEXT,
                    features_json TEXT, candle_time_ms INTEGER
                )
            """)
            db.execute(
                "INSERT INTO hunter_candidates VALUES(1,?,?,?,?,?,?,?)",
                ("2026-12-05T12:00:00Z", "PF_XBTUSD", "UP", 72.0,
                 '["volume_spike_2x"]', "{}", 1796472000000),
            )
            db.commit()
            db.close()
            self.assertEqual(send_latest_candidates(path), 1)
            self.assertEqual(send_latest_candidates(path), 0)
            send.assert_called_once()


if __name__ == "__main__":
    unittest.main()
