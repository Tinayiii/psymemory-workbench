"""SQLite schema contract for SOURCE02 source extraction ledgers."""

from __future__ import annotations

import sqlite3


SOURCE02_SCHEMA_VERSION = "source02-source-ledger-v1"
SOURCE02_MIGRATION_VERSION = 1
SOURCE02_TABLES = frozenset(
    {
        "source_extraction_versions",
        "source_extraction_results",
        "source_extraction_heads",
    }
)


_SOURCE02_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS source_extraction_versions (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        store_id TEXT NOT NULL,
        source_archive_id TEXT NOT NULL,
        operation_id TEXT,
        source_revision TEXT NOT NULL,
        source_input_fingerprint TEXT NOT NULL,
        contract_version TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN (
            'applied', 'empty', 'legacy_baseline'
        )),
        provider TEXT,
        model TEXT,
        source_snapshot_json TEXT NOT NULL,
        summary_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        completed_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_source_extraction_versions_source
    ON source_extraction_versions(
        user_id, store_id, source_archive_id, completed_at DESC
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_source_extraction_versions_operation
    ON source_extraction_versions(operation_id, completed_at DESC)
    """,
    """
    CREATE TABLE IF NOT EXISTS source_extraction_results (
        id TEXT PRIMARY KEY,
        version_id TEXT NOT NULL,
        user_id TEXT NOT NULL,
        store_id TEXT NOT NULL,
        source_archive_id TEXT NOT NULL,
        result_order INTEGER NOT NULL,
        event_id TEXT,
        model_snapshot_json TEXT NOT NULL,
        resolution TEXT NOT NULL CHECK(resolution IN (
            'created', 'matched_1_to_1', 'ambiguous_new',
            'legacy_correction_unknown'
        )),
        predecessor_event_ids_json TEXT NOT NULL DEFAULT '[]',
        match_evidence_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        UNIQUE(version_id, result_order),
        FOREIGN KEY(version_id) REFERENCES source_extraction_versions(id)
            ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_source_extraction_results_event
    ON source_extraction_results(user_id, store_id, event_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_source_extraction_results_source
    ON source_extraction_results(
        user_id, store_id, source_archive_id, version_id
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS source_extraction_heads (
        user_id TEXT NOT NULL,
        store_id TEXT NOT NULL,
        source_archive_id TEXT NOT NULL,
        version_id TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY(user_id, store_id, source_archive_id),
        FOREIGN KEY(version_id) REFERENCES source_extraction_versions(id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_source_extraction_heads_version
    ON source_extraction_heads(version_id)
    """,
)


def ensure_source02_schema(connection: sqlite3.Connection) -> None:
    for statement in _SOURCE02_SCHEMA_STATEMENTS:
        connection.execute(statement)


def source02_schema_installed(connection: sqlite3.Connection) -> bool:
    tables = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    return SOURCE02_TABLES <= tables
