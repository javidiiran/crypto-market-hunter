"""Telegram notifications for Market Hunter watchlist candidates.

This module is deliberately separate from the collector and ranking engine.
Telegram scores are heuristic ranks, not calibrated probabilities.
"""
from __future__ import annotations

import argparse
import html
import os
import sqlite3
from datetime import datetime, timezone

import requests

from config import DB_PATH

API_BASE = "https://api.telegram.org"
TIMEOUT = 20
MAX_MESSAGE_LENGTH = 3800


def _credentials() -> tuple[str, str]:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise RuntimeError(
            "Telegram is not configured; set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID."
        )
    return token, chat_id


def send_message(message: str) -> dict:
    token, chat_id = _credentials()
    try:
        response = requests.post(
            f"{API_BASE}/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": message,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=TIMEOUT,
        )
    except requests.RequestException:
        # Request exceptions may include the URL, which contains the bot token.
        raise RuntimeError("Telegram request failed; check network access and bot settings.") from None
    if not response.ok:
        raise RuntimeError(f"Telegram HTTP request failed with status {response.status_code}.")
    try:
        payload = response.json()
    except ValueError:
        raise RuntimeError("Telegram returned a non-JSON response.") from None
    if payload.get("ok") is not True:
        # Never include the request URL or credentials in an exception/log.
        raise RuntimeError("Telegram API rejected the message.")
    return payload.get("result") or {}


def send_test_message() -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    result = send_message(
        "<b>Crypto Market Hunter</b>\n"
        "<b>Telegram connection test: SUCCESS</b>\n"
        f"Time: {stamp}\n"
        "This is a connection test, not a trading signal."
    )
    print(f"Telegram test message sent successfully (message_id={result.get('message_id', 'unknown')}).")


def send_latest_candidates(db_path=DB_PATH) -> int:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("Telegram secrets are not configured; candidate notifications skipped.")
        return 0

    db = sqlite3.connect(str(db_path), timeout=30)
    db.row_factory = sqlite3.Row
    try:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hunter_candidates'"
        ).fetchone()
        if not exists:
            print("Hunter candidate table does not exist; no Telegram alerts.")
            return 0

        db.execute("""
            CREATE TABLE IF NOT EXISTS telegram_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                direction TEXT NOT NULL,
                candle_time_ms INTEGER NOT NULL,
                sent_at TEXT NOT NULL,
                telegram_message_id TEXT,
                score REAL NOT NULL,
                UNIQUE(symbol, direction, candle_time_ms)
            )
        """)
        latest = db.execute("SELECT MAX(captured_at) FROM hunter_candidates").fetchone()[0]
        if not latest:
            print("No Hunter candidates are available for Telegram.")
            return 0

        rows = db.execute("""
            SELECT symbol,direction,score,reasons_json,candle_time_ms
            FROM hunter_candidates WHERE captured_at=?
            ORDER BY score DESC
        """, (latest,)).fetchall()

        pending = []
        for row in rows:
            sent = db.execute("""
                SELECT 1 FROM telegram_alerts
                WHERE symbol=? AND direction=? AND candle_time_ms=?
            """, (row["symbol"], row["direction"], row["candle_time_ms"])).fetchone()
            if not sent:
                pending.append(row)

        if not pending:
            print("No new Hunter candidates; duplicate alerts suppressed.")
            return 0

        lines = [
            "<b>CRYPTO MARKET HUNTER</b>",
            "<b>Early-watch candidates (research alert)</b>",
            f"Research time: {html.escape(str(latest))}",
            "Scores are heuristic ranks, NOT probabilities or guaranteed predictions.",
            "",
        ]
        included = []
        for row in pending:
            reasons = []
            try:
                reasons = __import__("json").loads(row["reasons_json"])
            except (TypeError, ValueError):
                pass
            direction = "BUY WATCH / possible pre-pump" if row["direction"] == "UP" else "SELL WATCH / possible pre-dump"
            stamp = datetime.fromtimestamp(
                int(row["candle_time_ms"]) / 1000, tz=timezone.utc
            ).strftime("%Y-%m-%d %H:%M UTC")
            reason_text = ", ".join(str(x) for x in reasons[:5]) or "No reason details"
            block = (
                f"<b>{html.escape(row['symbol'])}</b> — {direction}\n"
                f"Rank score: {float(row['score']):.1f}/100 | Candle: {stamp}\n"
                f"Reasons: {html.escape(reason_text)}\n\n"
            )
            if len("\n".join(lines)) + len(block) > MAX_MESSAGE_LENGTH:
                break
            lines.append(block)
            included.append(row)

        if not included:
            print("Candidate alert message exceeded Telegram's safe message size.")
            return 0

        result = send_message("\n".join(lines).rstrip())
        sent_at = datetime.now(timezone.utc).isoformat()
        message_id = str(result.get("message_id", ""))
        db.executemany("""
            INSERT OR IGNORE INTO telegram_alerts(
                symbol,direction,candle_time_ms,sent_at,telegram_message_id,score
            ) VALUES(?,?,?,?,?,?)
        """, [
            (r["symbol"], r["direction"], int(r["candle_time_ms"]),
             sent_at, message_id, float(r["score"]))
            for r in included
        ])
        db.commit()
        print(f"Telegram candidate alert sent: {len(included)} new symbol(s).")
        return len(included)
    finally:
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Send Crypto Market Hunter Telegram notifications.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--test", action="store_true", help="Send a connection test message.")
    group.add_argument("--send-candidates", action="store_true", help="Send the latest unsent Hunter candidates.")
    args = parser.parse_args()
    if args.test:
        send_test_message()
    else:
        send_latest_candidates()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
