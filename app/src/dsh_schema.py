"""Shared additive DSH schema; callers own the transaction and write fence."""
import json
import re
import sqlite3
from pathlib import Path
from .port_schema import PORT_STORE_TABLES, ensure_store_schema

DSH_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS user_basic_facts (
    memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL, store_id TEXT NOT NULL,
    source_archive_id TEXT NOT NULL, source_revision TEXT NOT NULL,
    subject TEXT NOT NULL, field TEXT NOT NULL, value TEXT NOT NULL,
    evidence_text TEXT NOT NULL, content_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_user_basic_facts_scope
    ON user_basic_facts(user_id, store_id, subject, field);

                CREATE TABLE IF NOT EXISTS dsh_organization_settings (
                    user_id TEXT NOT NULL,
                    store_id TEXT NOT NULL,
                    host_scope_id TEXT NOT NULL,
                    enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
                    generation INTEGER NOT NULL,
                    enabled_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, store_id, host_scope_id)
                );

                CREATE TABLE IF NOT EXISTS dsh_write_tasks (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    store_id TEXT NOT NULL,
                    host_scope_id TEXT NOT NULL,
                    trigger_kind TEXT NOT NULL CHECK(trigger_kind IN (
                        'explicit_save', 'auto_organize'
                    )),
                    idempotency_key TEXT NOT NULL,
                    payload_fingerprint TEXT NOT NULL,
                    settings_generation INTEGER,
                    conversation_id TEXT NOT NULL,
                    conversation_created_at TEXT NOT NULL,
                    user_message_id TEXT NOT NULL,
                    through_seq INTEGER,
                    source_text_sha256 TEXT NOT NULL,
                    source_archive_id TEXT NOT NULL,
                    source_revision TEXT NOT NULL,
                    extract_requested INTEGER NOT NULL CHECK(extract_requested IN (0, 1)),
                    extraction_operation_id TEXT,
                    status TEXT NOT NULL CHECK(status IN (
                        'source_saved', 'extracting', 'candidates_ready',
                        'partial_failure', 'failed', 'superseded'
                    )),
                    error_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, store_id, idempotency_key)
                );

                CREATE INDEX IF NOT EXISTS idx_dsh_write_tasks_user_updated
                ON dsh_write_tasks(user_id, store_id, updated_at DESC);

                CREATE TABLE IF NOT EXISTS dsh_memory_publications (
                    user_id TEXT NOT NULL, store_id TEXT NOT NULL, task_id TEXT NOT NULL,
                    memory_id TEXT NOT NULL, memory_version TEXT NOT NULL,
                    source_id TEXT NOT NULL, source_revision TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, store_id, task_id, memory_id)
                );
                CREATE TABLE IF NOT EXISTS dsh_task_retractions (
                    user_id TEXT NOT NULL, store_id TEXT NOT NULL, task_id TEXT NOT NULL,
                    command_id TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, store_id, task_id)
                );
                CREATE TABLE IF NOT EXISTS dsh_task_publications (
                    user_id TEXT NOT NULL, store_id TEXT NOT NULL, task_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, store_id, task_id)
                );
                CREATE INDEX IF NOT EXISTS idx_dsh_publications_memory
                    ON dsh_memory_publications(user_id, store_id, memory_id);
                CREATE INDEX IF NOT EXISTS idx_dsh_publications_source
                    ON dsh_memory_publications(user_id, store_id, source_id, source_revision);

                CREATE TABLE IF NOT EXISTS dsh_partial_review_versions (
                    user_id TEXT NOT NULL, store_id TEXT NOT NULL, memory_id TEXT NOT NULL,
                    source_id TEXT NOT NULL, source_revision TEXT NOT NULL,
                    before_version TEXT NOT NULL, after_version TEXT NOT NULL,
                    command_id TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, store_id, command_id)
                );
                CREATE INDEX IF NOT EXISTS idx_dsh_partial_review_memory
                    ON dsh_partial_review_versions(user_id, store_id, memory_id, source_id, source_revision);

                CREATE TABLE IF NOT EXISTS dsh_extraction_notice (
                    user_id TEXT NOT NULL,
                    store_id TEXT NOT NULL,
                    notice_id TEXT NOT NULL,
                    PRIMARY KEY(user_id, store_id, notice_id)
                );

                CREATE TABLE IF NOT EXISTS dsh_retry_requests (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    store_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, store_id, idempotency_key)
                );

                CREATE INDEX IF NOT EXISTS idx_dsh_retry_requests_task
                ON dsh_retry_requests(user_id, store_id, task_id, created_at DESC);


"""

# The schema itself is the inventory used by readiness and fence refresh.
# Keeping a second hand-maintained table list allowed a newly added DSH table
# to invalidate SAFE01 without triggering an upgrade.
DSH_WRITE_TABLES = frozenset(re.findall(
    r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+([A-Za-z_][A-Za-z0-9_]*)",
    DSH_SCHEMA_SQL,
    flags=re.IGNORECASE,
))

def ensure_dsh_schema(connection, *, store_id="default"):
    ensure_store_schema(connection)
    facts_missing = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='user_basic_facts'").fetchone() is None
    # executescript commits implicitly; execute each DDL inside caller's transaction.
    for statement in DSH_SCHEMA_SQL.split(";"):
        if statement.strip():
            connection.execute(statement)
    if connection.execute("SELECT 1 FROM user_basic_facts WHERE store_id<>? LIMIT 1", (store_id,)).fetchone():
        connection.execute("UPDATE user_basic_facts SET store_id=? WHERE store_id<>?", (store_id, store_id))
    if facts_missing and connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memories'").fetchone():
        for row in connection.execute("SELECT content_json FROM memories WHERE memory_type='basic_fact'").fetchall():
            sync_basic_fact(connection, json.loads(row[0]), store_id=store_id)

def sync_basic_fact(connection, payload, *, store_id):
    if payload.get("memory_type") != "basic_fact":
        return
    connection.execute("""
        INSERT INTO user_basic_facts(memory_id,user_id,store_id,source_archive_id,source_revision,subject,field,value,evidence_text,content_json)
        VALUES(?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(memory_id) DO UPDATE SET
            source_archive_id=excluded.source_archive_id, source_revision=excluded.source_revision,
            subject=excluded.subject, field=excluded.field, value=excluded.value,
            evidence_text=excluded.evidence_text, content_json=excluded.content_json
    """, (payload["id"], payload["user_id"], store_id,
          payload.get("source_archive_id", ""), payload.get("source_revision", ""),
          payload.get("subject", "user"), payload.get("field", ""), payload.get("value", ""),
          payload.get("evidence_text", ""), json.dumps(payload, ensure_ascii=False)))

def database_has_dsh_schema(database_path):
    with sqlite3.connect(f"{Path(database_path).resolve().as_uri()}?mode=ro", uri=True) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return DSH_WRITE_TABLES.union(PORT_STORE_TABLES) <= tables
