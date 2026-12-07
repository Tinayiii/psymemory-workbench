"""SAFE02 schema additions shared by initialization and SAFE01 migration."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .privacy import OUTBOUND_POLICY_VERSION


SAFE02_POLICY_COLUMNS = {
    "provider": "TEXT NOT NULL DEFAULT ''",
    "model": "TEXT NOT NULL DEFAULT ''",
    "policy_version": f"TEXT NOT NULL DEFAULT '{OUTBOUND_POLICY_VERSION}'",
    "acknowledged_policy_version": "TEXT",
    "acknowledged_policy_key": "TEXT",
    "acknowledged_provider": "TEXT",
    "acknowledged_at": "TEXT",
}

SAFE02_AUDIT_COLUMNS = {
    "provider": "TEXT",
    "model": "TEXT",
    "source_count": "INTEGER",
    "policy_version": "TEXT",
    "status": "TEXT",
    "started_at": "TEXT",
    "completed_at": "TEXT",
    "operation_id": "TEXT",
    "operation_snapshot_sha256": "TEXT",
}

_SAFE02_TABLE_DEFINITIONS = {
    "privacy_settings": f"""
        CREATE TABLE IF NOT EXISTS privacy_settings (
            user_id TEXT PRIMARY KEY,
            model_enabled INTEGER NOT NULL DEFAULT 0,
            network_enabled INTEGER NOT NULL DEFAULT 0,
            allow_raw_source INTEGER NOT NULL DEFAULT 0,
            provider TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT '',
            policy_version TEXT NOT NULL DEFAULT '{OUTBOUND_POLICY_VERSION}',
            acknowledged_policy_version TEXT,
            acknowledged_policy_key TEXT,
            acknowledged_provider TEXT,
            acknowledged_at TEXT,
            updated_at TEXT NOT NULL
        )
    """,
    "outbound_audit": """
        CREATE TABLE IF NOT EXISTS outbound_audit (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            purpose TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL,
            redactions_json TEXT NOT NULL,
            approved INTEGER NOT NULL,
            blocked_reason TEXT,
            created_at TEXT NOT NULL,
            provider TEXT,
            model TEXT,
            source_count INTEGER,
            policy_version TEXT,
            status TEXT,
            started_at TEXT,
            completed_at TEXT,
            operation_id TEXT,
            operation_snapshot_sha256 TEXT
        )
    """,
}


def _table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {
        str(row[1])
        for row in connection.execute(f'PRAGMA table_info("{table}")').fetchall()
    }


def safe02_schema_ready(connection: sqlite3.Connection) -> bool:
    """Return whether all SAFE02 policy and audit fields are present."""

    return (
        set(SAFE02_POLICY_COLUMNS) <= _table_columns(connection, "privacy_settings")
        and set(SAFE02_AUDIT_COLUMNS) <= _table_columns(connection, "outbound_audit")
    )


def database_has_safe02_schema(database_path: str | Path) -> bool:
    """Inspect a database without creating or changing any files."""

    path = Path(database_path).expanduser().resolve()
    if not path.is_file():
        return False
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=10)
    try:
        connection.execute("PRAGMA query_only = ON")
        return safe02_schema_ready(connection)
    except sqlite3.Error:
        return False
    finally:
        connection.close()


def ensure_safe02_schema(
    connection: sqlite3.Connection,
    *,
    allow_fenced_migration: bool,
) -> bool:
    """Install SAFE02 fields, refusing to mutate an already fenced store casually."""

    if safe02_schema_ready(connection):
        return False
    has_safe01_fence = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'safe01_write_fence'"
    ).fetchone() is not None
    if has_safe01_fence and not allow_fenced_migration:
        return False

    for definition in _SAFE02_TABLE_DEFINITIONS.values():
        connection.execute(definition)

    for table, columns in (
        ("privacy_settings", SAFE02_POLICY_COLUMNS),
        ("outbound_audit", SAFE02_AUDIT_COLUMNS),
    ):
        existing = _table_columns(connection, table)
        for name, definition in columns.items():
            if name not in existing:
                connection.execute(
                    f'ALTER TABLE "{table}" ADD COLUMN "{name}" {definition}'
                )
    return True
