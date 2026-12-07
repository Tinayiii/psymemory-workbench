"""UPDATE02 durable recovery schema and migration helpers."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


UPDATE02_SCHEMA_VERSION = "update02-recovery-v1"
UPDATE02_MIGRATION_VERSION = 1
UPDATE02_MIGRATION_TABLE = "update02_migration_history"

UPDATE02_TABLES = frozenset(
    {
        "understanding_update_checkpoints",
        "understanding_update_commands",
        UPDATE02_MIGRATION_TABLE,
    }
)

OPERATION_STATUSES = (
    "queued",
    "running",
    "succeeded",
    "partially_succeeded",
    "failed",
    "interrupted",
    "noop",
    "cancel_requested",
    "cancelled",
    "superseded",
)
SUBTASK_STATUSES = (
    "pending",
    "running",
    "succeeded",
    "failed",
    "skipped",
    "stale",
    "interrupted",
    "cancelled",
)
CHECKPOINT_STATUSES = (
    "pending",
    "running",
    "applied",
    "succeeded",
    "failed",
    "stale",
    "cancelled",
)

_OPERATION_COLUMNS = frozenset(
    {
        "id",
        "user_id",
        "store_id",
        "command_id",
        "request_fingerprint",
        "requirement_ids_json",
        "input_summary_json",
        "status",
        "policy_summary_json",
        "result_summary_json",
        "revision",
        "owner_token",
        "lease_expires_at",
        "heartbeat_at",
        "cancel_requested_at",
        "attempt_count",
        "holds_scope",
        "replaces_operation_id",
        "superseded_by_operation_id",
        "created_at",
        "started_at",
        "completed_at",
        "updated_at",
    }
)
_SUBTASK_COLUMNS = frozenset(
    {
        "id",
        "operation_id",
        "user_id",
        "store_id",
        "task_kind",
        "step_order",
        "requirement_ids_json",
        "seed_summary_json",
        "input_fingerprint",
        "status",
        "attempt_count",
        "output_summary_json",
        "outbound_summary_json",
        "error_code",
        "error_message",
        "created_at",
        "started_at",
        "completed_at",
        "updated_at",
    }
)
_CHECKPOINT_COLUMNS = frozenset(
    {
        "id",
        "operation_id",
        "subtask_id",
        "user_id",
        "store_id",
        "item_key",
        "input_fingerprint",
        "status",
        "attempt_count",
        "retryable",
        "output_summary_json",
        "error_code",
        "error_message",
        "started_at",
        "applied_at",
        "completed_at",
        "updated_at",
    }
)
_COMMAND_COLUMNS = frozenset(
    {
        "id",
        "operation_id",
        "result_operation_id",
        "user_id",
        "store_id",
        "command_id",
        "command_type",
        "request_fingerprint",
        "response_json",
        "created_at",
    }
)
_REQUIRED_PRIMARY_KEYS = {
    "understanding_update_operations": ("id",),
    "understanding_update_subtasks": ("id",),
    "understanding_update_checkpoints": ("id",),
    "understanding_update_commands": ("id",),
    UPDATE02_MIGRATION_TABLE: ("migration_version",),
}
_REQUIRED_UNIQUE_KEYS = {
    "understanding_update_operations": {("user_id", "store_id", "command_id")},
    "understanding_update_subtasks": {("operation_id", "task_kind")},
    "understanding_update_checkpoints": {("subtask_id", "item_key")},
    "understanding_update_commands": {("user_id", "store_id", "command_id")},
}
_REQUIRED_INDEXES = {
    "idx_update01_active_operation_scope": (
        "understanding_update_operations",
        (("user_id", False), ("store_id", False)),
    ),
    "idx_update01_operations_user_status": (
        "understanding_update_operations",
        (
            ("user_id", False),
            ("store_id", False),
            ("status", False),
            ("created_at", True),
        ),
    ),
    "idx_update01_subtasks_operation": (
        "understanding_update_subtasks",
        (("operation_id", False), ("step_order", False)),
    ),
    "idx_update02_scope_holder": (
        "understanding_update_operations",
        (("user_id", False), ("store_id", False)),
    ),
    "idx_update02_checkpoints_operation": (
        "understanding_update_checkpoints",
        (("operation_id", False), ("subtask_id", False), ("status", False)),
    ),
    "idx_update02_commands_operation": (
        "understanding_update_commands",
        (("operation_id", False), ("created_at", True)),
    ),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _table_exists(connection: sqlite3.Connection, table: str) -> bool:
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        is not None
    )


def _columns(connection: sqlite3.Connection, table: str) -> frozenset[str]:
    if not _table_exists(connection, table):
        return frozenset()
    return frozenset(
        str(row[1])
        for row in connection.execute(f'PRAGMA table_info("{table}")').fetchall()
    )


def _normalized_table_sql(connection: sqlite3.Connection, table: str) -> str:
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    return "".join(str(row[0] or "").lower().split()) if row else ""


def _quote_identifier(value: str) -> str:
    return '"' + str(value).replace('"', '""') + '"'


def _index_signature(
    connection: sqlite3.Connection,
    index_name: str,
) -> tuple[tuple[str, bool], ...]:
    rows = connection.execute(
        f"PRAGMA index_xinfo({_quote_identifier(index_name)})"
    ).fetchall()
    return tuple(
        (str(row[2]), bool(row[3]))
        for row in rows
        if len(row) >= 6 and int(row[5]) == 1 and row[2] is not None
    )


def _unique_signatures(
    connection: sqlite3.Connection,
    table: str,
) -> set[tuple[str, ...]]:
    signatures: set[tuple[str, ...]] = set()
    for row in connection.execute(
        f"PRAGMA index_list({_quote_identifier(table)})"
    ).fetchall():
        if bool(row[2]):
            signatures.add(
                tuple(
                    column
                    for column, _descending in _index_signature(
                        connection,
                        str(row[1]),
                    )
                )
            )
    return signatures


def _operation_table_is_current(connection: sqlite3.Connection) -> bool:
    sql = _normalized_table_sql(connection, "understanding_update_operations")
    return _OPERATION_COLUMNS <= _columns(
        connection, "understanding_update_operations"
    ) and all(f"'{status}'" in sql for status in OPERATION_STATUSES)


def _subtask_table_is_current(connection: sqlite3.Connection) -> bool:
    sql = _normalized_table_sql(connection, "understanding_update_subtasks")
    return _SUBTASK_COLUMNS <= _columns(
        connection, "understanding_update_subtasks"
    ) and all(f"'{status}'" in sql for status in SUBTASK_STATUSES)


def _row_value(row: sqlite3.Row, key: str, default: Any = None) -> Any:
    return row[key] if key in row.keys() else default


def _create_operation_table(connection: sqlite3.Connection, table: str) -> None:
    statuses = ", ".join(f"'{value}'" for value in OPERATION_STATUSES)
    connection.execute(
        f"""
        CREATE TABLE "{table}" (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            store_id TEXT NOT NULL,
            command_id TEXT NOT NULL,
            request_fingerprint TEXT NOT NULL,
            requirement_ids_json TEXT NOT NULL DEFAULT '[]',
            input_summary_json TEXT NOT NULL DEFAULT '{{}}',
            status TEXT NOT NULL CHECK(status IN ({statuses})),
            policy_summary_json TEXT NOT NULL DEFAULT '{{}}',
            result_summary_json TEXT NOT NULL DEFAULT '{{}}',
            revision INTEGER NOT NULL DEFAULT 1,
            owner_token TEXT,
            lease_expires_at TEXT,
            heartbeat_at TEXT,
            cancel_requested_at TEXT,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            holds_scope INTEGER NOT NULL DEFAULT 0
                CHECK(holds_scope IN (0, 1)),
            replaces_operation_id TEXT,
            superseded_by_operation_id TEXT,
            created_at TEXT NOT NULL,
            started_at TEXT,
            completed_at TEXT,
            updated_at TEXT NOT NULL,
            UNIQUE(user_id, store_id, command_id)
        )
        """
    )


def _create_subtask_table(
    connection: sqlite3.Connection,
    table: str,
    *,
    operation_table: str,
) -> None:
    statuses = ", ".join(f"'{value}'" for value in SUBTASK_STATUSES)
    connection.execute(
        f"""
        CREATE TABLE "{table}" (
            id TEXT PRIMARY KEY,
            operation_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            store_id TEXT NOT NULL,
            task_kind TEXT NOT NULL,
            step_order INTEGER NOT NULL,
            requirement_ids_json TEXT NOT NULL DEFAULT '[]',
            seed_summary_json TEXT NOT NULL DEFAULT '{{}}',
            input_fingerprint TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ({statuses})),
            attempt_count INTEGER NOT NULL DEFAULT 0,
            output_summary_json TEXT NOT NULL DEFAULT '{{}}',
            outbound_summary_json TEXT NOT NULL DEFAULT '{{}}',
            error_code TEXT,
            error_message TEXT,
            created_at TEXT NOT NULL,
            started_at TEXT,
            completed_at TEXT,
            updated_at TEXT NOT NULL,
            UNIQUE(operation_id, task_kind),
            FOREIGN KEY(operation_id) REFERENCES "{operation_table}"(id)
                ON DELETE CASCADE
        )
        """
    )


def _rebuild_update_tables(
    connection: sqlite3.Connection,
    *,
    recorded_at: str,
) -> None:
    operation_columns = _columns(connection, "understanding_update_operations")
    legacy_contract = "owner_token" not in operation_columns
    operation_rows = connection.execute(
        "SELECT * FROM understanding_update_operations ORDER BY created_at, id"
    ).fetchall()
    subtask_rows = connection.execute(
        "SELECT * FROM understanding_update_subtasks ORDER BY step_order, id"
    ).fetchall()
    legacy_active_ids = {
        str(row["id"])
        for row in operation_rows
        if legacy_contract and str(row["status"]) in {"queued", "running"}
    }

    connection.execute('DROP TABLE IF EXISTS "_update02_subtasks_new"')
    connection.execute('DROP TABLE IF EXISTS "_update02_operations_new"')
    _create_operation_table(connection, "_update02_operations_new")
    _create_subtask_table(
        connection,
        "_update02_subtasks_new",
        operation_table="_update02_operations_new",
    )

    for row in operation_rows:
        operation_id = str(row["id"])
        interrupted = operation_id in legacy_active_ids
        status = "interrupted" if interrupted else str(row["status"])
        result_summary = str(_row_value(row, "result_summary_json", "{}") or "{}")
        if interrupted:
            result_summary = _canonical_json(
                {
                    "outcome": "interrupted",
                    "legacy_contract": True,
                    "message": "旧版任务缺少恢复检查点，未完成内容已回到待更新",
                }
            )
        connection.execute(
            """
            INSERT INTO _update02_operations_new (
                id, user_id, store_id, command_id, request_fingerprint,
                requirement_ids_json, input_summary_json, status,
                policy_summary_json, result_summary_json, revision,
                owner_token, lease_expires_at, heartbeat_at,
                cancel_requested_at, attempt_count, holds_scope,
                replaces_operation_id, superseded_by_operation_id,
                created_at, started_at, completed_at, updated_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?
            )
            """,
            (
                operation_id,
                row["user_id"],
                row["store_id"],
                row["command_id"],
                row["request_fingerprint"],
                row["requirement_ids_json"],
                row["input_summary_json"],
                status,
                row["policy_summary_json"],
                result_summary,
                int(_row_value(row, "revision", 1) or 1),
                None if interrupted else _row_value(row, "owner_token"),
                None if interrupted else _row_value(row, "lease_expires_at"),
                None if interrupted else _row_value(row, "heartbeat_at"),
                _row_value(row, "cancel_requested_at"),
                int(_row_value(row, "attempt_count", 0) or 0),
                0 if interrupted or legacy_contract else int(
                    _row_value(row, "holds_scope", 0) or 0
                ),
                _row_value(row, "replaces_operation_id"),
                _row_value(row, "superseded_by_operation_id"),
                row["created_at"],
                row["started_at"],
                recorded_at if interrupted else row["completed_at"],
                recorded_at if interrupted else row["updated_at"],
            ),
        )

    for row in subtask_rows:
        interrupted = str(row["operation_id"]) in legacy_active_ids and str(
            row["status"]
        ) in {"pending", "running"}
        connection.execute(
            """
            INSERT INTO _update02_subtasks_new (
                id, operation_id, user_id, store_id, task_kind, step_order,
                requirement_ids_json, seed_summary_json, input_fingerprint,
                status, attempt_count, output_summary_json,
                outbound_summary_json, error_code, error_message, created_at,
                started_at, completed_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row["operation_id"],
                row["user_id"],
                row["store_id"],
                row["task_kind"],
                row["step_order"],
                row["requirement_ids_json"],
                row["seed_summary_json"],
                row["input_fingerprint"],
                "interrupted" if interrupted else row["status"],
                int(_row_value(row, "attempt_count", 0) or 0),
                row["output_summary_json"],
                row["outbound_summary_json"],
                "legacy_operation_interrupted" if interrupted else row["error_code"],
                (
                    "旧版任务缺少原子检查点，未完成内容已回到待更新"
                    if interrupted
                    else row["error_message"]
                ),
                row["created_at"],
                row["started_at"],
                recorded_at if interrupted else row["completed_at"],
                recorded_at if interrupted else row["updated_at"],
            ),
        )

    connection.execute("DROP TABLE understanding_update_subtasks")
    connection.execute("DROP TABLE understanding_update_operations")
    connection.execute(
        "ALTER TABLE _update02_operations_new RENAME TO understanding_update_operations"
    )
    connection.execute(
        "ALTER TABLE _update02_subtasks_new RENAME TO understanding_update_subtasks"
    )
    if legacy_active_ids:
        placeholders = ",".join("?" for _ in legacy_active_ids)
        connection.execute(
            f"""
            UPDATE understanding_update_requirements
            SET status = 'pending', planned_operation_id = NULL,
                planned_subtask_id = NULL, completed_at = NULL
            WHERE planned_operation_id IN ({placeholders}) AND status = 'planned'
            """,
            tuple(sorted(legacy_active_ids)),
        )


def _install_indexes_and_tables(connection: sqlite3.Connection) -> None:
    checkpoint_statuses = ", ".join(
        f"'{value}'" for value in CHECKPOINT_STATUSES
    )
    statements = (
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_update01_active_operation_scope
        ON understanding_update_operations(user_id, store_id)
        WHERE status IN ('queued', 'running')
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_update01_operations_user_status
        ON understanding_update_operations(user_id, store_id, status, created_at DESC)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_update01_subtasks_operation
        ON understanding_update_subtasks(operation_id, step_order)
        """,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_update02_scope_holder
        ON understanding_update_operations(user_id, store_id)
        WHERE holds_scope = 1
        """,
        f"""
        CREATE TABLE IF NOT EXISTS understanding_update_checkpoints (
            id TEXT PRIMARY KEY,
            operation_id TEXT NOT NULL,
            subtask_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            store_id TEXT NOT NULL,
            item_key TEXT NOT NULL,
            input_fingerprint TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ({checkpoint_statuses})),
            attempt_count INTEGER NOT NULL DEFAULT 0,
            retryable INTEGER NOT NULL DEFAULT 0 CHECK(retryable IN (0, 1)),
            output_summary_json TEXT NOT NULL DEFAULT '{{}}',
            error_code TEXT,
            error_message TEXT,
            started_at TEXT,
            applied_at TEXT,
            completed_at TEXT,
            updated_at TEXT NOT NULL,
            UNIQUE(subtask_id, item_key)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_update02_checkpoints_operation
        ON understanding_update_checkpoints(operation_id, subtask_id, status)
        """,
        """
        CREATE TABLE IF NOT EXISTS understanding_update_commands (
            id TEXT PRIMARY KEY,
            operation_id TEXT NOT NULL,
            result_operation_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            store_id TEXT NOT NULL,
            command_id TEXT NOT NULL,
            command_type TEXT NOT NULL CHECK(command_type IN ('retry', 'cancel')),
            request_fingerprint TEXT NOT NULL,
            response_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            UNIQUE(user_id, store_id, command_id)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_update02_commands_operation
        ON understanding_update_commands(operation_id, created_at DESC)
        """,
        """
        CREATE TABLE IF NOT EXISTS update02_migration_history (
            migration_version INTEGER PRIMARY KEY,
            schema_version TEXT NOT NULL,
            store_id TEXT NOT NULL,
            schema_fingerprint TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """,
    )
    for statement in statements:
        connection.execute(statement)


def update02_schema_errors(connection: sqlite3.Connection) -> list[str]:
    errors: list[str] = []
    required = {
        "understanding_update_operations": _OPERATION_COLUMNS,
        "understanding_update_subtasks": _SUBTASK_COLUMNS,
        "understanding_update_checkpoints": _CHECKPOINT_COLUMNS,
        "understanding_update_commands": _COMMAND_COLUMNS,
        UPDATE02_MIGRATION_TABLE: frozenset(
            {
                "migration_version",
                "schema_version",
                "store_id",
                "schema_fingerprint",
                "applied_at",
            }
        ),
    }
    for table, columns in required.items():
        if not _table_exists(connection, table):
            errors.append(f"缺少UPDATE02表: {table}")
            continue
        missing = sorted(columns - _columns(connection, table))
        if missing:
            errors.append(f"UPDATE02表{table}缺少字段: {','.join(missing)}")
        primary_key = tuple(
            str(row[1])
            for row in sorted(
                connection.execute(
                    f"PRAGMA table_info({_quote_identifier(table)})"
                ).fetchall(),
                key=lambda item: int(item[5]) if int(item[5]) else 10_000,
            )
            if int(row[5])
        )
        if primary_key != _REQUIRED_PRIMARY_KEYS[table]:
            errors.append(f"UPDATE02表{table}主键定义不符合要求")
        actual_uniques = _unique_signatures(connection, table)
        for signature in sorted(
            _REQUIRED_UNIQUE_KEYS.get(table, set()) - actual_uniques
        ):
            errors.append(
                f"UPDATE02表{table}缺少唯一约束: {','.join(signature)}"
            )
    if _table_exists(connection, "understanding_update_operations"):
        sql = _normalized_table_sql(connection, "understanding_update_operations")
        if any(f"'{status}'" not in sql for status in OPERATION_STATUSES):
            errors.append("UPDATE02操作状态约束不完整")
        if "check(holds_scopein(0,1))" not in sql:
            errors.append("UPDATE02操作Scope约束不完整")
    if _table_exists(connection, "understanding_update_subtasks"):
        sql = _normalized_table_sql(connection, "understanding_update_subtasks")
        if any(f"'{status}'" not in sql for status in SUBTASK_STATUSES):
            errors.append("UPDATE02子任务状态约束不完整")
    if _table_exists(connection, "understanding_update_checkpoints"):
        sql = _normalized_table_sql(connection, "understanding_update_checkpoints")
        if any(f"'{status}'" not in sql for status in CHECKPOINT_STATUSES):
            errors.append("UPDATE02检查点状态约束不完整")
    for index, (expected_table, expected_signature) in _REQUIRED_INDEXES.items():
        index_row = connection.execute(
            "SELECT tbl_name FROM sqlite_master WHERE type = 'index' AND name = ?",
            (index,),
        ).fetchone()
        if index_row is None:
            errors.append(f"缺少UPDATE02索引: {index}")
            continue
        if str(index_row[0]) != expected_table or _index_signature(
            connection,
            index,
        ) != expected_signature:
            errors.append(f"UPDATE02索引{index}定义不符合要求")
    scope_index = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' "
        "AND name = 'idx_update02_scope_holder'"
    ).fetchone()
    normalized_scope_sql = (
        "".join(str(scope_index[0] or "").lower().split()) if scope_index else ""
    )
    if (
        "createuniqueindex" not in normalized_scope_sql
        or "whereholds_scope=1" not in normalized_scope_sql
    ):
        errors.append("UPDATE02 Scope唯一索引定义不符合要求")
    return errors


def update02_schema_fingerprint(connection: sqlite3.Connection) -> str:
    names = (
        "understanding_update_operations",
        "understanding_update_subtasks",
        "understanding_update_checkpoints",
        "understanding_update_commands",
        UPDATE02_MIGRATION_TABLE,
        "idx_update01_active_operation_scope",
        "idx_update01_operations_user_status",
        "idx_update01_subtasks_operation",
        "idx_update02_scope_holder",
        "idx_update02_checkpoints_operation",
        "idx_update02_commands_operation",
    )
    placeholders = ",".join("?" for _ in names)
    rows = connection.execute(
        f"""
        SELECT type, name, COALESCE(sql, '') AS sql
        FROM sqlite_master
        WHERE name IN ({placeholders})
        ORDER BY type, name
        """,
        names,
    ).fetchall()
    encoded = _canonical_json([dict(row) for row in rows]).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def ensure_update02_schema(
    connection: sqlite3.Connection,
    *,
    store_id: str = "default",
    recorded_at: str | None = None,
) -> None:
    """Install or upgrade UPDATE02 state in one SQLite transaction."""

    from .update01_state import ensure_update01_schema

    started_transaction = not connection.in_transaction
    if started_transaction:
        connection.execute("BEGIN IMMEDIATE")
    try:
        ensure_update01_schema(connection, store_id=store_id)
        now = recorded_at or _now()
        if not _operation_table_is_current(connection) or not _subtask_table_is_current(
            connection
        ):
            _rebuild_update_tables(connection, recorded_at=now)
        _install_indexes_and_tables(connection)
        # The UPDATE02 rebuild changes the SQL fingerprint of the two UPDATE01
        # tables. Refresh the older migration row after the expanded contract
        # is installed so both schema ledgers describe the same database.
        ensure_update01_schema(connection, store_id=store_id)
        errors = update02_schema_errors(connection)
        if errors:
            raise RuntimeError("UPDATE02 schema校验失败：" + "；".join(errors))
        fingerprint = update02_schema_fingerprint(connection)
        existing = connection.execute(
            """
            SELECT schema_version, store_id, schema_fingerprint
            FROM update02_migration_history
            WHERE migration_version = ?
            """,
            (UPDATE02_MIGRATION_VERSION,),
        ).fetchone()
        expected = (UPDATE02_SCHEMA_VERSION, str(store_id), fingerprint)
        if existing is None or tuple(existing) != expected:
            connection.execute(
                """
                INSERT INTO update02_migration_history (
                    migration_version, schema_version, store_id,
                    schema_fingerprint, applied_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(migration_version) DO UPDATE SET
                    schema_version = excluded.schema_version,
                    store_id = excluded.store_id,
                    schema_fingerprint = excluded.schema_fingerprint,
                    applied_at = excluded.applied_at
                """,
                (UPDATE02_MIGRATION_VERSION, *expected, now),
            )
        if started_transaction:
            connection.commit()
    except Exception:
        if started_transaction:
            connection.rollback()
        raise


def rebind_update02_store_id(
    connection: sqlite3.Connection,
    *,
    store_id: str,
) -> None:
    target = str(store_id or "").strip()
    if not target:
        raise ValueError("UPDATE02 store_id不能为空")
    errors = update02_schema_errors(connection)
    if errors:
        raise RuntimeError("UPDATE02 schema校验失败：" + "；".join(errors))
    for table in (
        "understanding_update_operations",
        "understanding_update_subtasks",
        "understanding_update_checkpoints",
        "understanding_update_commands",
        UPDATE02_MIGRATION_TABLE,
    ):
        connection.execute(
            f'UPDATE "{table}" SET store_id = ? WHERE store_id <> ?',
            (target, target),
        )
    connection.execute(
        "UPDATE update02_migration_history SET schema_fingerprint = ? "
        "WHERE migration_version = ?",
        (update02_schema_fingerprint(connection), UPDATE02_MIGRATION_VERSION),
    )


def database_has_update02_schema(database_path: str | Path) -> bool:
    path = Path(database_path).expanduser().resolve()
    if not path.is_file():
        return False
    connection = sqlite3.connect(
        f"{path.as_uri()}?mode=ro",
        uri=True,
        timeout=10,
    )
    connection.row_factory = sqlite3.Row
    try:
        return not update02_schema_errors(connection)
    finally:
        connection.close()
