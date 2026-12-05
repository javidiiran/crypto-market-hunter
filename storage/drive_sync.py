"""Google Drive persistence for the Market Hunter SQLite database.

Uses a user OAuth refresh token and the narrow drive.file scope. The database is
created/updated in the user's My Drive root and is never committed to Git.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import uuid
from pathlib import Path
from urllib.parse import quote

import requests

from config import DB_PATH

API = "https://www.googleapis.com/drive/v3"
UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"
FILE_NAME = os.getenv("GOOGLE_DRIVE_DB_NAME", "market_hunter.sqlite3")
TIMEOUT = (15, 180)


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required Google Drive setting: {name}")
    return value


def _access_token() -> str:
    bridge_url = os.getenv("GOOGLE_DRIVE_BRIDGE_URL", "").strip()
    bridge_key = os.getenv("GOOGLE_DRIVE_BRIDGE_KEY", "").strip()

    if bridge_url or bridge_key:
        if not bridge_url or not bridge_key:
            raise RuntimeError(
                "Both GOOGLE_DRIVE_BRIDGE_URL and GOOGLE_DRIVE_BRIDGE_KEY are required."
            )
        response = requests.post(
            bridge_url,
            json={"action": "token", "key": bridge_key},
            timeout=TIMEOUT,
        )
        if not response.ok:
            raise RuntimeError(
                f"Google Drive Bridge request failed ({response.status_code}). "
                "Check the Apps Script deployment and bridge secret."
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError(
                "Google Drive Bridge returned a non-JSON response. "
                "Check that the latest Web App version is deployed."
            ) from exc
        token = payload.get("access_token") if payload.get("ok") is True else None
        if not token:
            error = payload.get("error", "Bridge did not provide an access token.")
            raise RuntimeError(f"Google Drive Bridge rejected the request: {error}")
        return str(token)

    client_id = _required("GOOGLE_DRIVE_CLIENT_ID")
    client_secret = _required("GOOGLE_DRIVE_CLIENT_SECRET")
    refresh_token = _required("GOOGLE_DRIVE_REFRESH_TOKEN")
    response = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=TIMEOUT,
    )
    if not response.ok:
        raise RuntimeError(
            f"Google OAuth refresh failed ({response.status_code}): "
            f"{response.text[:1000]}"
        )
    token = response.json().get("access_token")
    if not token:
        raise RuntimeError("Google OAuth response did not contain an access token.")
    return str(token)


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _find_database(token: str) -> dict | None:
    response = requests.get(
        f"{API}/files",
        headers=_headers(token),
        params={
            "q": f"name = '{FILE_NAME}' and trashed = false",
            "spaces": "drive",
            "pageSize": 20,
            "orderBy": "modifiedTime desc",
            "fields": "files(id,name,modifiedTime,size)",
        },
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    files = response.json().get("files", [])
    return files[0] if files else None


def _validate_sqlite(path: Path) -> None:
    if not path.exists() or path.stat().st_size == 0:
        raise RuntimeError("Downloaded SQLite database is missing or empty.")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    try:
        result = conn.execute("PRAGMA quick_check").fetchone()
        if not result or result[0] != "ok":
            raise RuntimeError(f"Downloaded SQLite database failed quick_check: {result}")
    finally:
        conn.close()


def pull() -> bool:
    token = _access_token()
    remote = _find_database(token)
    if not remote:
        print("No Market Hunter database exists in Google Drive yet; first run will create it.")
        return False

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = DB_PATH.with_name(DB_PATH.name + ".download")
    try:
        response = requests.get(
            f"{API}/files/{quote(remote['id'], safe='')}",
            headers=_headers(token),
            params={"alt": "media"},
            timeout=TIMEOUT,
            stream=True,
        )
        response.raise_for_status()
        with temporary.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    handle.write(chunk)
        _validate_sqlite(temporary)
        os.replace(temporary, DB_PATH)
    finally:
        if temporary.exists():
            temporary.unlink()

    print(
        f"Restored Google Drive database: {DB_PATH.stat().st_size} bytes "
        f"(modified {remote.get('modifiedTime', 'unknown')})"
    )
    return True


def _checkpoint() -> None:
    if not DB_PATH.exists():
        raise FileNotFoundError(f"SQLite database does not exist: {DB_PATH}")
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    try:
        result = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if result and int(result[0]) != 0:
            raise RuntimeError(f"SQLite WAL checkpoint was busy: {result}")
        check = conn.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok":
            raise RuntimeError(f"Local SQLite database failed quick_check: {check}")
    finally:
        conn.close()


def push() -> None:
    _checkpoint()
    token = _access_token()
    remote = _find_database(token)
    headers = _headers(token)
    headers["Content-Type"] = "application/vnd.sqlite3"

    if remote:
        response = requests.patch(
            f"{UPLOAD_API}/files/{quote(remote['id'], safe='')}",
            headers=headers,
            params={"uploadType": "media"},
            data=DB_PATH.read_bytes(),
            timeout=TIMEOUT,
        )
        action = "Updated"
    else:
        boundary = "market_hunter_" + uuid.uuid4().hex
        metadata = json.dumps(
            {"name": FILE_NAME, "mimeType": "application/vnd.sqlite3"}
        ).encode("utf-8")
        media = DB_PATH.read_bytes()
        body = (
            b"--" + boundary.encode() + b"\r\n"
            b"Content-Type: application/json; charset=UTF-8\r\n\r\n"
            + metadata + b"\r\n"
            b"--" + boundary.encode() + b"\r\n"
            b"Content-Type: application/vnd.sqlite3\r\n\r\n"
            + media + b"\r\n"
            b"--" + boundary.encode() + b"--"
        )
        headers["Content-Type"] = f"multipart/related; boundary={boundary}"
        response = requests.post(
            f"{UPLOAD_API}/files",
            headers=headers,
            params={"uploadType": "multipart", "fields": "id,name,size,modifiedTime"},
            data=body,
            timeout=TIMEOUT,
        )
        action = "Created"

    if not response.ok:
        raise RuntimeError(
            f"Google Drive upload failed ({response.status_code}): "
            f"{response.text[:1500]}"
        )
    result = response.json()
    file_id = result.get("id") or (remote.get("id") if remote else None)
    if not file_id:
        raise RuntimeError("Google Drive upload response did not contain a file ID.")

    verification = requests.get(
        f"{API}/files/{quote(file_id, safe='')}",
        headers=_headers(token),
        params={"fields": "id,name,size,modifiedTime"},
        timeout=TIMEOUT,
    )
    verification.raise_for_status()
    verified = verification.json()
    local_size = DB_PATH.stat().st_size
    remote_size = int(verified.get("size", -1))
    if remote_size != local_size:
        raise RuntimeError(
            f"Google Drive verification failed: local size {local_size}, "
            f"remote size {remote_size}."
        )

    print(
        f"{action} and verified Google Drive database "
        f"'{verified.get('name', FILE_NAME)}': {remote_size} bytes; "
        f"file id {file_id}"
    )


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in {"pull", "push"}:
        raise SystemExit("Usage: python -m storage.drive_sync pull|push")
    if sys.argv[1] == "pull":
        pull()
    else:
        push()
