"""Publish the full-history JSON mirror into a dedicated Google Drive folder.

The SQLite database remains the source of truth. JSON partitions are a
rebuildable, read-only mirror for selective historical retrieval. Existing
partition files are updated in place; files are never deleted by this module.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import quote

import requests

from config import DB_PATH
from storage.drive_sync import API, UPLOAD_API, TIMEOUT, _access_token, _headers

EXPORT_ROOT = Path(os.getenv("MARKET_DATA_EXPORT_ROOT", "data/drive_json_export"))
FOLDER_NAME = os.getenv("GOOGLE_DRIVE_JSON_FOLDER", "Market Hunter JSON Archive")


def _list_files(token: str, query: str) -> list[dict]:
    files: list[dict] = []
    page_token = None
    while True:
        params = {
            "q": query,
            "spaces": "drive",
            "pageSize": 1000,
            "orderBy": "modifiedTime desc",
            "fields": "nextPageToken,files(id,name,mimeType,size,modifiedTime)",
        }
        if page_token:
            params["pageToken"] = page_token
        response = requests.get(
            f"{API}/files", headers=_headers(token), params=params, timeout=TIMEOUT
        )
        response.raise_for_status()
        payload = response.json()
        files.extend(payload.get("files", []))
        page_token = payload.get("nextPageToken")
        if not page_token:
            return files


def _ensure_folder(token: str) -> str:
    escaped = FOLDER_NAME.replace("'", "\\'")
    query = (
        f"name = '{escaped}' and mimeType = 'application/vnd.google-apps.folder' "
        "and trashed = false"
    )
    matches = _list_files(token, query)
    if matches:
        return matches[0]["id"]
    response = requests.post(
        f"{API}/files",
        headers={**_headers(token), "Content-Type": "application/json"},
        json={"name": FOLDER_NAME, "mimeType": "application/vnd.google-apps.folder"},
        params={"fields": "id,name"},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    folder_id = response.json().get("id")
    if not folder_id:
        raise RuntimeError("Google Drive did not return an ID for the JSON archive folder.")
    print(f"Created Google Drive JSON archive folder: {FOLDER_NAME}")
    return folder_id


def _upload_json(token: str, folder_id: str, name: str, content: bytes,
                 existing: dict[str, dict]) -> dict:
    headers = _headers(token)
    current = existing.get(name)
    if current:
        response = requests.patch(
            f"{UPLOAD_API}/files/{quote(current['id'], safe='')}",
            headers={**headers, "Content-Type": "application/json"},
            params={"uploadType": "media"},
            data=content,
            timeout=TIMEOUT,
        )
        action = "updated"
    else:
        boundary = "market_hunter_json_" + str(abs(hash(name)))
        crlf = bytes((13, 10))
        metadata = json.dumps({
            "name": name,
            "mimeType": "application/json",
            "parents": [folder_id],
        }).encode("utf-8")
        body = (
            b"--" + boundary.encode() + crlf
            + b"Content-Type: application/json; charset=UTF-8" + crlf + crlf
            + metadata + crlf
            + b"--" + boundary.encode() + crlf
            + b"Content-Type: application/json; charset=UTF-8" + crlf + crlf
            + content + crlf
            + b"--" + boundary.encode() + b"--"
        )
        response = requests.post(
            f"{UPLOAD_API}/files",
            headers={**headers, "Content-Type": f"multipart/related; boundary={boundary}"},
            params={"uploadType": "multipart", "fields": "id,name,size,modifiedTime"},
            data=body,
            timeout=TIMEOUT,
        )
        action = "created"
    response.raise_for_status()
    file_id = response.json().get("id") or (current.get("id") if current else None)
    if not file_id:
        raise RuntimeError(f"Drive upload did not return a file ID for {name}.")
    verify = requests.get(
        f"{API}/files/{quote(file_id, safe='')}",
        headers=headers,
        params={"fields": "id,name,size,modifiedTime"},
        timeout=TIMEOUT,
    )
    verify.raise_for_status()
    remote = verify.json()
    expected = len(content)
    actual = int(remote.get("size", -1))
    if actual != expected:
        raise RuntimeError(
            f"Drive JSON verification failed for {name}: local={expected}, remote={actual}"
        )
    print(f"{action.title()} and verified Drive JSON: {name} ({actual} bytes)")
    return {"name": name, "file_id": file_id, "bytes": actual}


def push() -> None:
    manifest_path = EXPORT_ROOT / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"JSON export manifest not found: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    token = _access_token()
    folder_id = _ensure_folder(token)
    existing_files = _list_files(token, f"'{folder_id}' in parents and trashed = false")
    existing = {}
    for item in existing_files:
        # Keep the newest file if an earlier interrupted attempt created duplicates.
        existing.setdefault(item["name"], item)

    uploaded = []
    for dataset, parts in manifest.get("datasets", {}).items():
        for part in parts:
            source = Path(part["path"])
            if not source.is_file():
                raise FileNotFoundError(f"Export partition is missing: {source}")
            relative = source.relative_to(EXPORT_ROOT).as_posix()
            name = relative.replace("/", "__")
            result = _upload_json(token, folder_id, name, source.read_bytes(), existing)
            existing[name] = {"id": result["file_id"]}
            part["drive_file_name"] = name
            part["drive_file_id"] = result["file_id"]
            part["drive_bytes"] = result["bytes"]
            uploaded.append(result)

    manifest["archive"] = {
        "provider": "Google Drive",
        "folder_name": FOLDER_NAME,
        "folder_id": folder_id,
        "file_count": len(uploaded),
        "total_bytes": sum(item["bytes"] for item in uploaded),
        "policy": "SQLite in Drive is authoritative. JSON partitions are a rebuildable read-only mirror. No Drive files are deleted by this publisher.",
    }
    encoded = (json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    manifest_result = _upload_json(token, folder_id, "manifest.json", encoded, existing)
    print(
        f"Google Drive JSON archive complete: {len(uploaded)} data files, "
        f"{sum(item['bytes'] for item in uploaded)} bytes; "
        f"manifest={manifest_result['file_id']}; source DB bytes={DB_PATH.stat().st_size if DB_PATH.exists() else 'unknown'}"
    )


if __name__ == "__main__":
    import sys
    if len(sys.argv) != 2 or sys.argv[1] != "push":
        raise SystemExit("Usage: python -m storage.drive_json_archive push")
    push()
