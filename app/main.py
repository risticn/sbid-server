from pathlib import Path
from datetime import datetime, timezone

import hashlib
import secrets
import sqlite3
from app.config import ADMIN_API_KEY

from fastapi import FastAPI, Depends, Header, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from typing import Optional


app = FastAPI(
    title="SBID API",
    version="1.0.0"
)

DB_PATH = "data/sbid.db"


class RegisterRequest(BaseModel):
    android_id: str = Field(min_length=1, max_length=255)
    device_name: str | None = Field(default=None, max_length=255)
    app_version: str | None = Field(default=None, max_length=50)


class ValidateRequest(BaseModel):
    token: str = Field(min_length=1)

class HeartbeatRequest(BaseModel):
    token: str
    nobet_restricted: bool | None = None
    nobet_rssi: Optional[int] = None

def hash_token(token: str) -> str:
    return hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()

def verify_admin_key(
    x_admin_key: str | None = Header(default=None)
):
    if (
        x_admin_key is None
        or not secrets.compare_digest(
            x_admin_key,
            ADMIN_API_KEY
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing admin API key"
        )

    return True

def get_device_status(enabled: int, last_seen: str | None) -> str:

    if not enabled:
        return "DISABLED"

    if not last_seen:
        return "OFFLINE"

    try:
        last_seen_time = datetime.fromisoformat(last_seen)

        if last_seen_time.tzinfo is None:
            last_seen_time = last_seen_time.replace(tzinfo=timezone.utc)

        now = datetime.now(timezone.utc)

        seconds_since_last_seen = (
            now - last_seen_time
        ).total_seconds()

        if seconds_since_last_seen <= 60:
            return "ONLINE"

        return "OFFLINE"

    except (ValueError, TypeError):
        return "OFFLINE"

def get_database_connection() -> sqlite3.Connection:
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row

    return connection

def ensure_nobet_columns():
    with get_database_connection() as connection:
        existing = {
            row[1] for row in connection.execute("PRAGMA table_info(devices)")
        }
        for name, sql_type in (
            ("nobet_restricted", "INTEGER"),
            ("nobet_rssi", "INTEGER"),
            ("nobet_updated_at", "TEXT"),
        ):
            if name not in existing:
                connection.execute(
                    f"ALTER TABLE devices ADD COLUMN {name} {sql_type}"
                )
        connection.commit()

def init_db() -> None:
    Path("data").mkdir(exist_ok=True)

    with get_database_connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS devices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                android_id TEXT NOT NULL UNIQUE,
                token_hash TEXT,
                device_name TEXT,
                app_version TEXT,
                created DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(devices)"
            ).fetchall()
        }

        if "token_hash" not in columns:
            connection.execute(
                """
                ALTER TABLE devices
                ADD COLUMN token_hash TEXT
                """
            )

        if "device_name" not in columns:
            connection.execute(
                """
                ALTER TABLE devices
                ADD COLUMN device_name TEXT
                """
            )

        if "app_version" not in columns:
                connection.execute(
                """
                ALTER TABLE devices
                ADD COLUMN app_version TEXT
                """
             )

        if "last_seen" not in columns:
            connection.execute(
                """
                ALTER TABLE devices
                ADD COLUMN last_seen DATETIME
                """
            )

        if "enabled" not in columns:
            connection.execute(
                """
                ALTER TABLE devices
                ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1
            """
            )
    
        if "token" in columns:
            old_tokens = connection.execute(
                """
                SELECT id, token
                FROM devices
                WHERE token IS NOT NULL
                  AND token != ''
                  AND (
                      token_hash IS NULL
                      OR token_hash = ''
                  )
                """
            ).fetchall()

            for row in old_tokens:
                connection.execute(
                    """
                    UPDATE devices
                    SET token_hash = ?
                    WHERE id = ?
                    """,
                    (
                        hash_token(row["token"]),
                        row["id"]
                    )
                )

        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS
            idx_devices_token_hash
            ON devices(token_hash)
            """
        )

        connection.commit()


init_db()
ensure_nobet_columns()


@app.get("/")
def root():
    return {
        "service": "SBID API",
        "database": DB_PATH
    }

@app.get("/admin")
def admin_dashboard():
    return FileResponse("app/static/admin.html")


@app.get("/health")
def health():
    try:
        with get_database_connection() as connection:
            connection.execute("SELECT 1").fetchone()

        return {
            "status": "ok",
            "database": "available"
        }

    except sqlite3.Error:
        return {
            "status": "degraded",
            "database": "unavailable"
        }


@app.post("/api/v1/register")
def register(request: RegisterRequest):
    android_id = request.android_id.strip()

    token = secrets.token_urlsafe(32)
    token_hash = hash_token(token)

    with get_database_connection() as connection:
        existing = connection.execute(
            """
            SELECT id
            FROM devices
            WHERE android_id = ?
            """,
            (android_id,)
        ).fetchone()

        if existing:
            connection.execute(
                """
                UPDATE devices
                SET
                    token_hash = ?,
                    device_name = ?,
                    app_version = ?
                WHERE android_id = ?
                """,
                (
                    token_hash,
                    request.device_name,
                    request.app_version,
                    android_id
                )
            )

            device_id = existing["id"]
            registered = False

        else:
            cursor = connection.execute(
                """
                INSERT INTO devices (
                    android_id,
                    token_hash,
                    device_name,
                    app_version
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    android_id,
                    token_hash,
                    request.device_name,
                    request.app_version
                )
            )

            device_id = cursor.lastrowid
            registered = True

        connection.commit()

    return {
        "device_id": device_id,
        "token": token,
        "token_type": "Bearer",
        "registered": registered
    }


@app.post("/api/v1/validate")
def validate(request: ValidateRequest):
    submitted_token_hash = hash_token(request.token)

    with get_database_connection() as connection:
        device = connection.execute(
            """
            SELECT
                id,
                android_id,
                enabled
            FROM devices
            WHERE token_hash = ?
            """,
            (submitted_token_hash,)
        ).fetchone()

    if device:

        if device["enabled"] != 1:
            return {
                "valid": False,
                "reason": "disabled"
            }

        return {
            "valid": True,
            "device_id": device["id"],
            "android_id": device["android_id"]
        }

    return {
        "valid": False
    }

@app.post("/api/v1/heartbeat")
def heartbeat(request: HeartbeatRequest):

    print("Heartbeat received")

    submitted_token_hash = hash_token(
        request.token
    )

    with get_database_connection() as connection:

        device = connection.execute(
            """
            SELECT id, enabled
            FROM devices
            WHERE token_hash = ?
            """,
            (submitted_token_hash,)
        ).fetchone()

        if not device:
            return {
                "success": False,
                "message": "Invalid token"
            }

        if request.nobet_restricted is None:
            # Phone did not send Bluetooth data (current app version)
            connection.execute(
                """
                UPDATE devices
                SET last_seen = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (device["id"],)
            )
        else:
            # Phone sent Bluetooth data: save it together with last_seen
            connection.execute(
                """
                UPDATE devices
                SET last_seen = CURRENT_TIMESTAMP,
                    nobet_restricted = ?,
                    nobet_rssi = ?,
                    nobet_updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    1 if request.nobet_restricted else 0,
                    request.nobet_rssi,
                    device["id"],
                )
            )

        connection.commit()

    return {
        "success": True,
        "device_id": device["id"],
        "enabled": bool(device["enabled"])
    }

NOBET_STALE_SECONDS = 90


def get_nobet_status(nobet_restricted, nobet_updated_at):
    from datetime import datetime as dt, timezone

    if nobet_restricted is None or nobet_updated_at is None:
        return "UNKNOWN"

    updated = dt.strptime(
        nobet_updated_at, "%Y-%m-%d %H:%M:%S"
    ).replace(tzinfo=timezone.utc)

    age_seconds = (dt.now(timezone.utc) - updated).total_seconds()

    if age_seconds > NOBET_STALE_SECONDS:
        return "STALE"

    return "RESTRICTED" if nobet_restricted else "UNRESTRICTED"

@app.get("/api/v1/devices", dependencies=[Depends(verify_admin_key)])
def devices():
    with get_database_connection() as connection:
        rows = connection.execute(
            """
            SELECT
                id,
                android_id,
                device_name,
                app_version,
                enabled,
                created,
                last_seen,
                nobet_restricted,
                nobet_rssi,
                nobet_updated_at
            FROM devices
            ORDER BY id
            """
        ).fetchall()

    return [
        {
            "id": row["id"],
            "android_id": row["android_id"],
            "device_name": row["device_name"],
            "app_version": row["app_version"],
            "enabled": row["enabled"],
            "created": row["created"],
            "last_seen": row["last_seen"],
            "status": get_device_status(
                row["enabled"],
                row["last_seen"]
            ),
            "nobet_restricted": (
                None if row["nobet_restricted"] is None
                else bool(row["nobet_restricted"])
            ),
            "nobet_rssi": row["nobet_rssi"],
            "nobet_updated_at": row["nobet_updated_at"],
            "nobet_status": get_nobet_status(
                row["nobet_restricted"],
                row["nobet_updated_at"]
            )
        }
        for row in rows
    ]


@app.post("/api/v1/device/{device_id}/disable", dependencies=[Depends(verify_admin_key)])
def disable_device(device_id: int):

    with get_database_connection() as connection:
        cursor = connection.execute(
            """
            UPDATE devices
            SET enabled = 0
            WHERE id = ?
            """,
            (device_id,)
        )

        connection.commit()

    if cursor.rowcount == 0:
        return {
            "success": False,
            "message": "Device not found"
        }

    return {
        "success": True,
        "device_id": device_id,
        "enabled": False
    }

@app.post("/api/v1/device/{device_id}/enable", dependencies=[Depends(verify_admin_key)])
def enable_device(device_id: int):
    with get_database_connection() as connection:
        cursor = connection.execute(
            """
            UPDATE devices
            SET enabled = 1
            WHERE id = ?
            """,
            (device_id,)
        )
        connection.commit()

    if cursor.rowcount == 0:
        return {
            "success": False,
            "message": "Device not found"
        }

    return {
        "success": True,
        "device_id": device_id,
        "enabled": True
    }

@app.get("/api/v1/device/{device_id}", dependencies=[Depends(verify_admin_key)])
def get_device(device_id: int):
    with get_database_connection() as connection:
        row = connection.execute(
            """
            SELECT id, device_name, enabled, last_seen
            FROM devices
            WHERE id = ?
            """,
            (device_id,)
        ).fetchone()

    if row is None:
        return {"success": False}

    return dict(row)

@app.delete("/api/v1/device/{device_id}", dependencies=[Depends(verify_admin_key)])
def delete_device(device_id: int):
    with get_database_connection() as connection:
        cursor = connection.execute(
            """
            DELETE FROM devices
            WHERE id = ?
            """,
            (device_id,)
        )
        connection.commit()

    if cursor.rowcount == 0:
        return {
            "success": False,
            "message": "Device not found"
        }

    return {
        "success": True,
        "device_id": device_id
    }

@app.get("/api/v1/stats", dependencies=[Depends(verify_admin_key)])
def stats():
    with get_database_connection() as connection:

        total = connection.execute(
            "SELECT COUNT(*) FROM devices"
        ).fetchone()[0]

        enabled = connection.execute(
            "SELECT COUNT(*) FROM devices WHERE enabled = 1"
        ).fetchone()[0]

        active = connection.execute(
            """
            SELECT COUNT(*)
            FROM devices
            WHERE last_seen >= datetime('now', '-1 day')
            """
        ).fetchone()[0]

    return {
        "total_devices": total,
        "enabled_devices": enabled,
        "active_last_24h": active
    }