"""Reliable SQLite snapshot sync with Cloudflare R2 (S3-compatible API)."""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from config import DB_PATH

OBJECT_KEY = os.getenv("R2_OBJECT_KEY", "market_hunter.sqlite3")


def _validate_sqlite(path: Path) -> None:
    if not path.exists() or path.stat().st_size <= 0:
        raise RuntimeError("R2 SQLite database is missing or empty.")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60)
    try:
        result = conn.execute("PRAGMA quick_check").fetchone()
        if not result or result[0] != "ok":
            raise RuntimeError(f"R2 SQLite database failed quick_check: {result}")
    finally:
        conn.close()


def _client():
    account = os.getenv("R2_ACCOUNT_ID", "").strip()
    access = os.getenv("R2_ACCESS_KEY_ID", "").strip()
    secret = os.getenv("R2_SECRET_ACCESS_KEY", "").strip()
    if not all((account, access, secret)):
        raise RuntimeError("Cloudflare R2 credentials are incomplete.")
    return boto3.client(
        "s3",
        endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
        region_name="auto",
        aws_access_key_id=access,
        aws_secret_access_key=secret,
        config=Config(signature_version="s3v4"),
    )


def _bucket() -> str:
    value = os.getenv("R2_BUCKET", "").strip()
    if not value:
        raise RuntimeError("R2_BUCKET is not configured.")
    return value


def pull() -> bool:
    client = _client()
    bucket = _bucket()
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        client.head_object(Bucket=bucket, Key=OBJECT_KEY)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if code in {"404", "NoSuchKey", "NotFound"} or status == 404:
            print("No previous SQLite snapshot in R2; this appears to be the first run.")
            return False
        raise
    temporary = DB_PATH.with_name(DB_PATH.name + ".download")
    try:
        client.download_file(bucket, OBJECT_KEY, str(temporary))
        _validate_sqlite(temporary)
        os.replace(temporary, DB_PATH)
    finally:
        if temporary.exists():
            temporary.unlink()
    print(f"Restored SQLite snapshot from R2: {DB_PATH.stat().st_size} bytes")
    return True


def push() -> None:
    if not DB_PATH.exists():
        raise FileNotFoundError(f"SQLite database does not exist: {DB_PATH}")
    # All application connections should be closed before this step. Checkpoint
    # the WAL so the uploaded main database contains the latest committed rows.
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
    client = _client()
    bucket = _bucket()
    client.upload_file(
        str(DB_PATH),
        bucket,
        OBJECT_KEY,
        ExtraArgs={"ContentType": "application/vnd.sqlite3"},
    )
    print(f"Uploaded SQLite snapshot to R2: s3://{bucket}/{OBJECT_KEY} ({DB_PATH.stat().st_size} bytes)")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in {"pull", "push"}:
        raise SystemExit("Usage: python -m storage.r2_sync pull|push")
    if sys.argv[1] == "pull":
        pull()
    else:
        push()
