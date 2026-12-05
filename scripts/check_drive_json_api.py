"""Verify Apps Script health, manifest access, and a real Drive JSON partition."""
from __future__ import annotations

import json
import os
import sys
from urllib.parse import urlsplit, urlunsplit

import requests


def endpoint_url() -> str:
    value = os.environ.get("GOOGLE_DRIVE_BRIDGE_URL", "").strip()
    if not value:
        raise RuntimeError("GOOGLE_DRIVE_BRIDGE_URL is not configured.")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or parsed.netloc != "script.google.com":
        raise RuntimeError("GOOGLE_DRIVE_BRIDGE_URL must be an HTTPS Google Apps Script URL.")
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


def get_json(session: requests.Session, base: str, params: dict) -> dict:
    response = session.get(
        base, params=params, timeout=(15, 90), allow_redirects=True,
        headers={"Accept": "application/json", "Cache-Control": "no-cache"},
    )
    response.raise_for_status()
    try:
        payload = response.json()
    except json.JSONDecodeError as exc:
        preview = response.text[:300].replace("\\n", " ")
        tail = response.text[-300:].replace("\\n", " ")
        raise RuntimeError(
            f"Apps Script params={params!r} JSON parse failed: {exc.msg} "
            f"at line={exc.lineno}, column={exc.colno}; chars={len(response.text)} "
            f"(final_url={response.url!r}, content_type={response.headers.get('Content-Type')!r}, "
            f"body_prefix={preview!r}, body_tail={tail!r})."
        ) from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"Apps Script params={params!r} did not return a JSON object.")
    if payload.get("ok") is False:
        raise RuntimeError(f"Apps Script params={params!r} returned error: {payload.get('error')}")
    return payload


def main() -> int:
    base = endpoint_url()
    with requests.Session() as session:
        health = get_json(session, base, {"action": "health"})
        if health.get("ok") is not True:
            raise RuntimeError(f"Health check did not report ok=true: {health}")
        print(f"HEALTH_OK service={health.get('service')} version={health.get('version')}")

        manifest = get_json(session, base, {"action": "manifest"})
        datasets = manifest.get("datasets")
        if not isinstance(datasets, dict) or not datasets:
            raise RuntimeError("Manifest is valid JSON but has no non-empty datasets object.")

        total_parts = total_rows = 0
        candidates = []
        preferred = ("candles", "raw_candles", "raw_trades", "raw_ticker_snapshots")
        for dataset, parts in datasets.items():
            if not isinstance(parts, list):
                raise RuntimeError(f"Manifest dataset {dataset!r} is not a partition list.")
            total_parts += len(parts)
            total_rows += sum(int(p.get("rows", 0)) for p in parts if isinstance(p, dict))
            for part in parts:
                if isinstance(part, dict) and part.get("drive_file_name"):
                    candidates.append((dataset, part))
        if total_parts == 0 or not candidates:
            raise RuntimeError("Manifest has no downloadable Drive data partitions.")

        order = {name: i for i, name in enumerate(preferred)}
        candidates.sort(key=lambda item: (order.get(item[0], len(order)), item[1].get("drive_file_name", "")))
        dataset, part = candidates[0]
        filename = part["drive_file_name"]
        payload = get_json(session, base, {"action": "dataset", "name": filename})

        rows = payload.get("rows")
        if not isinstance(rows, list):
            raise RuntimeError(f"Dataset {filename!r} did not return a rows array.")
        expected_rows = int(part.get("rows", payload.get("row_count", -1)))
        if expected_rows >= 0 and len(rows) != expected_rows:
            raise RuntimeError(
                f"Downloaded partition row mismatch for {filename}: expected={expected_rows}, actual={len(rows)}"
            )
        if rows and not isinstance(rows[0], dict):
            raise RuntimeError(f"Dataset {filename!r} rows are not JSON objects.")
        columns = sorted(rows[0].keys()) if rows else []
        print(
            "DATASET_DOWNLOAD_OK "
            f"dataset={dataset} file={filename} rows={len(rows)} "
            f"columns={','.join(columns[:20])} bytes={len(json.dumps(payload, ensure_ascii=False).encode('utf-8'))}"
        )
        print(
            "MANIFEST_OK "
            f"datasets={len(datasets)} partitions={total_parts} rows={total_rows} "
            f"generated_at_utc={manifest.get('generated_at_utc')}"
        )
        print("DRIVE_JSON_CONTENT_VERIFIED")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"DRIVE_JSON_READ_API_FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1)
