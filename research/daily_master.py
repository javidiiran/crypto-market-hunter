"""Consolidate the full historical Hunter candidate into one daily GitHub summary."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path("research")
VERSIONS = ROOT / "versions"
ARCHIVE = ROOT / "archive"
SOURCE = VERSIONS / "latest_hunter_candidate.json"
LATEST = ROOT / "daily_master.md"
TEHRAN = ZoneInfo("Asia/Tehran")


def _rate(value):
    return "n/a" if value is None else f"{float(value):.1%}"


def build() -> Path:
    if not SOURCE.is_file():
        raise SystemExit("Latest full-history Hunter candidate is missing; daily summary not created.")

    package = json.loads(SOURCE.read_text(encoding="utf-8"))
    scope = package.get("historical_scope", {})
    counts = package.get("database_table_counts", {})
    performance = package.get("all_history_signal_performance", [])
    patterns = package.get("validated_patterns_from_latest_full_history_mining", [])
    history = package.get("historical_pattern_run_index", [])
    candidates = package.get("all_historical_hunter_candidates", [])
    evaluations = package.get("all_historical_signal_evaluations", [])
    backtests = package.get("all_historical_backtest_runs", [])
    errors = package.get("all_historical_collection_errors", [])

    generated = datetime.now(TEHRAN)
    lines = [
        "# Crypto Market Hunter — Daily master summary",
        "",
        f"- Tehran date/time: {generated.isoformat()}",
        f"- Hunter candidate version: {package.get('version_id', 'unknown')}",
        f"- Candidate status: {package.get('status', 'unknown')}",
        f"- Source code commit: {package.get('source_code_commit') or 'unknown'}",
        f"- Package SHA-256: {package.get('package_sha256') or 'not supplied'}",
        "",
        "## Full-history coverage (from the first stored record)",
        "",
        f"- Raw/derived database table counts included in source package: {len(counts)}",
        f"- Historical Hunter candidate records: {scope.get('candidate_records_from_database_start', len(candidates)):,}",
        f"- Historical candidate/horizon evaluations: {scope.get('all_historical_evaluation_rows_included', len(evaluations)):,}",
        f"- Pattern-mining runs: {scope.get('all_pattern_runs_included_as_evidence', len(history)):,}",
        f"- Pattern discoveries in latest full-history run: {len(patterns):,}",
        f"- Historical backtest runs: {len(backtests):,}",
        f"- Historical collection-error records: {len(errors):,}",
        f"- Latest candidate capture (UTC): {scope.get('latest_candidate_capture_utc') or 'none'}",
        "",
        "## Historical signal outcomes",
        "",
        "| Horizon | Direction | Total | Resolved | Correct | Wrong | No target | Ambiguous | Resolved hit rate |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|",
    ]

    for row in performance:
        lines.append(
            f"| {row.get('horizon_hours', '?')}h | {row.get('direction', '?')} | "
            f"{int(row.get('total') or 0):,} | {int(row.get('resolved') or 0):,} | "
            f"{int(row.get('correct') or 0):,} | {int(row.get('wrong') or 0):,} | "
            f"{int(row.get('no_target') or 0):,} | {int(row.get('ambiguous') or 0):,} | "
            f"{_rate(row.get('resolved_hit_rate'))} |"
        )

    lines += [
        "",
        "## Latest validated patterns",
        "",
        "| Horizon | Direction | Test support | Test precision | Test lift | Conditions |",
        "|---:|---|---:|---:|---:|---|",
    ]
    for row in patterns[:20]:
        conditions = json.dumps(row.get("conditions", []), ensure_ascii=False, separators=(",", ":"))
        if len(conditions) > 180:
            conditions = conditions[:177] + "..."
        lines.append(
            f"| {row.get('horizon_hours', '?')}h | {row.get('direction', '?')} | "
            f"{int(row.get('test_support') or 0)} | {_rate(row.get('test_precision'))} | "
            f"{row.get('test_lift') if row.get('test_lift') is not None else 'n/a'} | "
            f"`{conditions.replace('|', '&#124;')}` |"
        )
    if not patterns:
        lines.append("| No validated patterns in the latest run | — | 0 | n/a | n/a | — |")

    lines += [
        "",
        "## Interpretation and safeguards",
        "",
        "- This master summary consolidates the full historical evidence package, not only the previous day.",
        "- Hunter scores are heuristic ranks, not calibrated probabilities or guaranteed forecasts.",
        "- Historical hit rates use resolved outcomes only; NO_TARGET and AMBIGUOUS remain separate.",
        "- This candidate is not automatically promoted and does not change the live Hunter engine.",
        "- Raw candles, trades, order-book snapshots and ticker payloads remain in Google Drive; this GitHub file is derived research only.",
        "",
    ]

    rendered = "\n".join(lines)
    ROOT.mkdir(parents=True, exist_ok=True)
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    run_id = os.getenv("GITHUB_RUN_ID", "manual")
    archived = ARCHIVE / f"daily_master_{stamp}_run_{run_id}.md"
    archived.write_text(rendered, encoding="utf-8")
    LATEST.write_text(rendered, encoding="utf-8")
    print(f"Created full-history daily master summary: {archived}")
    print(f"Updated latest summary pointer: {LATEST}")
    return archived


if __name__ == "__main__":
    build()
