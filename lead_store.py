"""Durable lead storage: Postgres when DATABASE_URL is set, otherwise SQLite."""
from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Optional

HERE = os.path.dirname(os.path.abspath(__file__))

_lock = threading.Lock()
_sqlite: Optional[sqlite3.Connection] = None
_backend = "sqlite"


def backend_name() -> str:
    return _backend


def db_path() -> str:
    return os.environ.get("DB_PATH", os.path.join(HERE, "data.db"))


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _use_postgres() -> bool:
    return bool(os.environ.get("DATABASE_URL", "").strip())


def init() -> None:
    """Open (or reopen) the configured store and ensure the schema exists."""
    global _sqlite, _backend
    close()
    if _use_postgres():
        _backend = "postgres"
        _pg_init()
        return

    _backend = "sqlite"
    path = db_path()
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            phone TEXT,
            email TEXT,
            address TEXT,
            condition TEXT,
            timeline TEXT,
            visitor_id TEXT,
            sms_consent INTEGER DEFAULT 0,
            podio_status TEXT,
            podio_attempts INTEGER DEFAULT 0,
            last_error TEXT,
            alert_status TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    _ensure_sqlite_columns(conn)
    conn.commit()
    _sqlite = conn


def close() -> None:
    global _sqlite
    if _sqlite is not None:
        try:
            _sqlite.close()
        except Exception:
            pass
        _sqlite = None


def _ensure_sqlite_columns(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(leads)").fetchall()}
    additions = {
        "sms_consent": "INTEGER DEFAULT 0",
        "podio_attempts": "INTEGER DEFAULT 0",
        "last_error": "TEXT",
        "alert_status": "TEXT",
        "updated_at": "TIMESTAMP",
    }
    for name, decl in additions.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE leads ADD COLUMN {name} {decl}")


def _pg_connect():
    import psycopg
    from psycopg.rows import dict_row

    return psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row)


def _pg_init() -> None:
    with _pg_connect() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS leads (
                id SERIAL PRIMARY KEY,
                name TEXT,
                phone TEXT,
                email TEXT,
                address TEXT,
                condition TEXT,
                timeline TEXT,
                visitor_id TEXT,
                sms_consent BOOLEAN DEFAULT FALSE,
                podio_status TEXT,
                podio_attempts INTEGER DEFAULT 0,
                last_error TEXT,
                alert_status TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.commit()


def _row_to_dict(row: Any) -> dict:
    if row is None:
        return {}
    data = dict(row)
    if "sms_consent" in data:
        data["sms_consent"] = bool(data["sms_consent"])
    return data


LEAD_COLUMNS = [
    "id",
    "name",
    "phone",
    "email",
    "address",
    "condition",
    "timeline",
    "visitor_id",
    "sms_consent",
    "podio_status",
    "podio_attempts",
    "last_error",
    "alert_status",
    "created_at",
    "updated_at",
]


def insert_lead(lead: dict) -> dict:
    payload = {
        "name": lead.get("name", ""),
        "phone": lead.get("phone", ""),
        "email": lead.get("email", ""),
        "address": lead.get("address", ""),
        "condition": lead.get("condition", ""),
        "timeline": lead.get("timeline", ""),
        "visitor_id": lead.get("visitor_id", ""),
        "sms_consent": bool(lead.get("sms_consent")),
        "podio_status": lead.get("podio_status", "pending"),
        "podio_attempts": int(lead.get("podio_attempts") or 0),
        "last_error": lead.get("last_error") or "",
        "alert_status": lead.get("alert_status") or "",
    }
    if _backend == "postgres":
        with _pg_connect() as conn:
            row = conn.execute(
                """INSERT INTO leads (
                    name, phone, email, address, condition, timeline, visitor_id,
                    sms_consent, podio_status, podio_attempts, last_error, alert_status
                ) VALUES (
                    %(name)s, %(phone)s, %(email)s, %(address)s, %(condition)s,
                    %(timeline)s, %(visitor_id)s, %(sms_consent)s, %(podio_status)s,
                    %(podio_attempts)s, %(last_error)s, %(alert_status)s
                ) RETURNING *""",
                payload,
            ).fetchone()
            conn.commit()
            return _row_to_dict(row)

    with _lock:
        assert _sqlite is not None
        cur = _sqlite.execute(
            """INSERT INTO leads (
                name, phone, email, address, condition, timeline, visitor_id,
                sms_consent, podio_status, podio_attempts, last_error, alert_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                payload["name"],
                payload["phone"],
                payload["email"],
                payload["address"],
                payload["condition"],
                payload["timeline"],
                payload["visitor_id"],
                1 if payload["sms_consent"] else 0,
                payload["podio_status"],
                payload["podio_attempts"],
                payload["last_error"],
                payload["alert_status"],
            ],
        )
        _sqlite.commit()
        lead_id = cur.lastrowid
    stored = get_lead(lead_id)
    if not stored:
        raise RuntimeError("lead insert succeeded but row could not be read back")
    return stored


def update_lead(lead_id: int, **fields: Any) -> Optional[dict]:
    if not fields:
        return get_lead(lead_id)
    fields = dict(fields)
    fields["updated_at"] = _now()
    if "sms_consent" in fields:
        fields["sms_consent"] = bool(fields["sms_consent"])

    if _backend == "postgres":
        assignments = ", ".join(f"{key} = %({key})s" for key in fields)
        params = dict(fields)
        params["id"] = lead_id
        with _pg_connect() as conn:
            conn.execute(f"UPDATE leads SET {assignments} WHERE id = %(id)s", params)
            conn.commit()
        return get_lead(lead_id)

    assignments = ", ".join(f"{key} = ?" for key in fields)
    values = []
    for key, value in fields.items():
        if key == "sms_consent":
            values.append(1 if value else 0)
        else:
            values.append(value)
    values.append(lead_id)
    with _lock:
        assert _sqlite is not None
        _sqlite.execute(f"UPDATE leads SET {assignments} WHERE id = ?", values)
        _sqlite.commit()
    return get_lead(lead_id)


def get_lead(lead_id: int) -> Optional[dict]:
    if _backend == "postgres":
        with _pg_connect() as conn:
            row = conn.execute("SELECT * FROM leads WHERE id = %s", (lead_id,)).fetchone()
            return _row_to_dict(row) if row else None

    with _lock:
        assert _sqlite is not None
        row = _sqlite.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    return _row_to_dict(row) if row else None


def list_leads(failed_only: bool = False) -> list[dict]:
    failed_clause = ""
    if failed_only:
        failed_clause = " WHERE podio_status LIKE 'error%' OR podio_status = 'pending'"
    sql = f"SELECT * FROM leads{failed_clause} ORDER BY id DESC"
    if _backend == "postgres":
        with _pg_connect() as conn:
            rows = conn.execute(sql).fetchall()
        return [_row_to_dict(r) for r in rows]

    with _lock:
        assert _sqlite is not None
        rows = _sqlite.execute(sql).fetchall()
    return [_row_to_dict(r) for r in rows]
