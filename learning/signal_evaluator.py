"""Evaluate every historical Hunter candidate against matured 10h/20h labels.

This module is deliberately research-only: it records outcomes and evidence but
never changes live Hunter ranking logic or thresholds.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from config import DB_PATH

REPORT = Path("research/learning_report.md")
ARCHIVE = Path("research/archive")
HORIZONS = (10, 20)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def evaluate_all() -> dict:
    db = sqlite3.connect(str(DB_PATH), timeout=60)
    db.row_factory = sqlite3.Row
    try:
        required = {"hunter_candidates", "forward_labels"}
        existing = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        if not required.issubset(existing):
            return {"evaluated": 0, "reason": "Hunter candidates or forward labels table is not available."}

        db.execute("""
            CREATE TABLE IF NOT EXISTS hunter_signal_evaluations (
                candidate_id INTEGER NOT NULL,
                horizon_hours INTEGER NOT NULL,
                evaluated_at TEXT NOT NULL,
                symbol TEXT NOT NULL,
                direction TEXT NOT NULL,
                score REAL NOT NULL,
                outcome TEXT NOT NULL,
                directional_result TEXT NOT NULL,
                max_up_pct REAL NOT NULL,
                max_down_pct REAL NOT NULL,
                PRIMARY KEY(candidate_id, horizon_hours)
            )
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_hunter_eval_horizon
            ON hunter_signal_evaluations(horizon_hours, direction, score)
        """)

        now = _utc_now()
        rows = db.execute("""
            SELECT c.id AS candidate_id, c.symbol, c.direction, c.score,
                   l.horizon_hours, l.outcome, l.max_up_pct, l.max_down_pct
            FROM hunter_candidates c
            JOIN forward_labels l
              ON l.symbol = c.symbol AND l.candle_time_ms = c.candle_time_ms
            WHERE l.horizon_hours IN (10, 20)
        """).fetchall()

        upserts = []
        for row in rows:
            outcome = row["outcome"]
            if outcome == "AMBIGUOUS_SAME_BAR":
                result = "AMBIGUOUS"
            elif outcome == "NO_TARGET":
                result = "NO_TARGET"
            elif (row["direction"] == "UP" and outcome == "UP_FIRST") or (
                row["direction"] == "DOWN" and outcome == "DOWN_FIRST"
            ):
                result = "CORRECT"
            else:
                result = "WRONG"
            upserts.append((
                row["candidate_id"], row["horizon_hours"], now, row["symbol"],
                row["direction"], row["score"], outcome, result,
                row["max_up_pct"], row["max_down_pct"]
            ))

        db.executemany("""
            INSERT INTO hunter_signal_evaluations(
                candidate_id,horizon_hours,evaluated_at,symbol,direction,score,
                outcome,directional_result,max_up_pct,max_down_pct
            ) VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(candidate_id,horizon_hours) DO UPDATE SET
                evaluated_at=excluded.evaluated_at,
                outcome=excluded.outcome,
                directional_result=excluded.directional_result,
                max_up_pct=excluded.max_up_pct,
                max_down_pct=excluded.max_down_pct
        """, upserts)
        db.commit()

        summaries = []
        for horizon in HORIZONS:
            for direction in ("UP", "DOWN"):
                groups = db.execute("""
                    SELECT CASE
                             WHEN score < 40 THEN '35-39'
                             WHEN score < 50 THEN '40-49'
                             WHEN score < 60 THEN '50-59'
                             WHEN score < 70 THEN '60-69'
                             ELSE '70+'
                           END AS score_band,
                           COUNT(*) AS total,
                           SUM(CASE WHEN directional_result='CORRECT' THEN 1 ELSE 0 END) AS correct,
                           SUM(CASE WHEN directional_result='WRONG' THEN 1 ELSE 0 END) AS wrong,
                           SUM(CASE WHEN directional_result='NO_TARGET' THEN 1 ELSE 0 END) AS no_target,
                           SUM(CASE WHEN directional_result='AMBIGUOUS' THEN 1 ELSE 0 END) AS ambiguous
                    FROM hunter_signal_evaluations
                    WHERE horizon_hours=? AND direction=?
                    GROUP BY score_band
                    ORDER BY MIN(score)
                """, (horizon, direction)).fetchall()

                total = db.execute("""
                    SELECT COUNT(*) AS total,
                           SUM(CASE WHEN directional_result='CORRECT' THEN 1 ELSE 0 END) AS correct,
                           SUM(CASE WHEN directional_result='WRONG' THEN 1 ELSE 0 END) AS wrong,
                           SUM(CASE WHEN directional_result='NO_TARGET' THEN 1 ELSE 0 END) AS no_target,
                           SUM(CASE WHEN directional_result='AMBIGUOUS' THEN 1 ELSE 0 END) AS ambiguous
                    FROM hunter_signal_evaluations
                    WHERE horizon_hours=? AND direction=?
                """, (horizon, direction)).fetchone()

                resolved = int(total["correct"] or 0) + int(total["wrong"] or 0)
                summaries.append({
                    "horizon_hours": horizon,
                    "direction": direction,
                    "total": int(total["total"] or 0),
                    "resolved": resolved,
                    "correct": int(total["correct"] or 0),
                    "wrong": int(total["wrong"] or 0),
                    "no_target": int(total["no_target"] or 0),
                    "ambiguous": int(total["ambiguous"] or 0),
                    "hit_rate_resolved": (int(total["correct"] or 0) / resolved) if resolved else None,
                    "score_bands": [dict(g) for g in groups],
                })

        candidate_count = db.execute("SELECT COUNT(*) FROM hunter_candidates").fetchone()[0]
        evaluation_count = db.execute("SELECT COUNT(*) FROM hunter_signal_evaluations").fetchone()[0]
        report = {
            "generated_at_utc": now,
            "candidate_rows_in_archive": int(candidate_count),
            "candidate_horizon_evaluations": int(evaluation_count),
            "new_or_refreshed_evaluations": len(upserts),
            "summaries": summaries,
            "policy": (
                "Research-only evaluation. All historical candidate rows are rechecked when their "
                "10h/20h labels mature. Overlapping signals may be correlated. NO_TARGET and "
                "AMBIGUOUS are not counted as wins or losses. No live Hunter rules are changed."
            ),
        }

        REPORT.parent.mkdir(parents=True, exist_ok=True)
        ARCHIVE.mkdir(parents=True, exist_ok=True)
        archive_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        run_id = __import__("os").getenv("GITHUB_RUN_ID", "manual")
        archive_md = ARCHIVE / f"learning_{archive_stamp}_run_{run_id}.md"
        archive_json = ARCHIVE / f"learning_{archive_stamp}_run_{run_id}.json"
        lines = [
            "# Market Hunter — Historical signal learning report",
            "",
            f"- Generated UTC: {now}",
            f"- Archived Hunter candidate rows: {candidate_count:,}",
            f"- Matured candidate/horizon evaluations: {evaluation_count:,}",
            f"- Evaluations inserted/refreshed this run: {len(upserts):,}",
            "",
            "## Directional results",
            "",
            "| Horizon | Direction | Total | Resolved | Correct | Wrong | No target | Ambiguous | Hit rate on resolved |",
            "|---:|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for s in summaries:
            rate = "n/a" if s["hit_rate_resolved"] is None else f'{s["hit_rate_resolved"]:.1%}'
            lines.append(
                f'| {s["horizon_hours"]}h | {s["direction"]} | {s["total"]} | '
                f'{s["resolved"]} | {s["correct"]} | {s["wrong"]} | '
                f'{s["no_target"]} | {s["ambiguous"]} | {rate} |'
            )
        lines += ["", "## Score-band detail", ""]
        for s in summaries:
            lines += [f'### {s["horizon_hours"]}h {s["direction"]}', "",
                      "| Score band | Total | Correct | Wrong | No target | Ambiguous |",
                      "|---|---:|---:|---:|---:|---:|"]
            for band in s["score_bands"]:
                lines.append(
                    f'| {band["score_band"]} | {band["total"]} | {band["correct"] or 0} | '
                    f'{band["wrong"] or 0} | {band["no_target"] or 0} | {band["ambiguous"] or 0} |'
                )
            if not s["score_bands"]:
                lines.append("| No matured samples | 0 | 0 | 0 | 0 | 0 |")
            lines.append("")
        lines += [
            "## Interpretation and engine policy",
            "",
            "- Hit rate is calculated only on resolved UP_FIRST/DOWN_FIRST outcomes.",
            "- NO_TARGET and AMBIGUOUS_SAME_BAR are reported separately, not silently counted as losses or wins.",
            "- Repeated and overlapping candidates can be correlated; sample counts are not independent trades.",
            "- This report does not automatically alter the live Hunter engine. Any proposed rule change must be a separate version, tested chronologically out-of-sample, and reviewed before activation.",
            "",
        ]
        rendered = "\n".join(lines)
        REPORT.write_text(rendered, encoding="utf-8")
        archive_md.write_text(rendered, encoding="utf-8")
        archive_json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Archived immutable learning report: {archive_md} and {archive_json}")
        return report
    finally:
        db.close()


if __name__ == "__main__":
    print(json.dumps(evaluate_all(), ensure_ascii=False, indent=2))
