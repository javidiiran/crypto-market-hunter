"""Smoke-test the public Apps Script read endpoint for the private Drive JSON mirror."""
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


def get_json(session: requests.Session, base: str, action: str) -> dict:
    response = session.get(
        base,
        params={"action": action},
        timeout=(15, 60),
        allow_redirects=True,
        headers={"Accept": "application/json", "Cache-Control": "no-cache"},
    )
    response.raise_for_status()
    try:
        payload = response.json()
    except json.JSONDecodeError as exc:
        preview = response.text[:300].replace("\\n", " ")
        raise RuntimeError(
            f"Apps Script action={action} returned non-JSON content "
            f"(final_url={response.url!r}, content_type={response.headers.get('Content-Type')!r}, "
            f"body_prefix={preview!r})."
        ) from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"Apps Script action={action} did not return a JSON object.")
    if payload.get("ok") is False:
        raise RuntimeError(f"Apps Script action={action} returned error: {payload.get('error')}")
    return payload


def main() -> int:
    base = endpoint_url()
    with requests.Session() as session:
        health = get_json(session, base, "health")
        if health.get("ok") is not True:
            raise RuntimeError(f"Health check did not report ok=true: {health}")
        print(f"HEALTH_OK service={health.get('service')} version={health.get('version')}")

        manifest = get_json(session, base, "manifest")
        datasets = manifest.get("datasets")
        if not isinstance(datasets, dict) or not datasets:
            raise RuntimeError("Manifest is valid JSON but has no non-empty datasets object.")

        total_parts = 0
        total_rows = 0
        for dataset, parts in datasets.items():
            if not isinstance(parts, list):
                raise RuntimeError(f"Manifest dataset {dataset!r} is not a partition list.")
            total_parts += len(parts)
            total_rows += sum(int(part.get("rows", 0)) for part in parts if isinstance(part, dict))

        if total_parts == 0:
            raise RuntimeError("Manifest contains no data partitions.")

        print(
            "MANIFEST_OK "
            f"datasets={len(datasets)} partitions={total_parts} rows={total_rows} "
            f"generated_at_utc={manifest.get('generated_at_utc')}"
        )
        print("DRIVE_JSON_READ_API_VERIFIED")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"DRIVE_JSON_READ_API_FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1)
