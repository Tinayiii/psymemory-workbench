"""UPDATE01 state, migration, and deterministic fingerprint primitives."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date, datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Iterable


UPDATE01_SCHEMA_VERSION = "update01-planner-v2"
UPDATE01_MIGRATION_VERSION = 2
# Keep data-backfill markers out of the positive schema migration sequence.
UPDATE01_BACKFILL_VERSION = -1
UPDATE01_BACKFILL_SCHEMA_VERSION = "update01-legacy-backfill-v1"
UPDATE01_ANALYSIS_VERSION = "update01-impact-v1"
UPDATE01_MIGRATION_TABLE = "update01_migration_history"

UPDATE01_TABLES = frozenset(
    {
        "entity_lifecycle_overrides",
        "understanding_dependencies",
        "understanding_update_requirements",
        "understanding_update_operations",
        "understanding_update_subtasks",
        UPDATE01_MIGRATION_TABLE,
    }
)


_UPDATE01_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS entity_lifecycle_overrides (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        store_id TEXT NOT NULL,
        entity_kind TEXT NOT NULL CHECK(entity_kind IN (
            'resource', 'pattern', 'answer', 'profile_claim'
        )),
        entity_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('active', 'retired')),
        revision INTEGER NOT NULL DEFAULT 1,
        command_id TEXT NOT NULL,
        previous_state_json TEXT NOT NULL DEFAULT '{}',
        reason TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(user_id, store_id, entity_kind, entity_id),
        UNIQUE(user_id, store_id, command_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_update01_lifecycle_user_state
    ON entity_lifecycle_overrides(user_id, store_id, state, updated_at DESC)
    """,
    """
    CREATE TABLE IF NOT EXISTS understanding_dependencies (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        store_id TEXT NOT NULL,
        target_kind TEXT NOT NULL,
        target_key TEXT NOT NULL,
        source_kind TEXT NOT NULL,
        source_id TEXT NOT NULL,
        content_fingerprint TEXT NOT NULL,
        eligibility_fingerprint TEXT NOT NULL,
        analysis_version TEXT NOT NULL,
        operation_id TEXT,
        recorded_at TEXT NOT NULL,
        UNIQUE(
            user_id, store_id, target_kind, target_key, source_kind, source_id
        )
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_update01_dependencies_target
    ON understanding_dependencies(user_id, store_id, target_kind, target_key)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_update01_dependencies_source
    ON understanding_dependencies(user_id, store_id, source_kind, source_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS understanding_update_requirements (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        store_id TEXT NOT NULL,
        memory_change_id TEXT NOT NULL,
        task_kind TEXT NOT NULL,
        target_key TEXT NOT NULL,
        target_memory_id TEXT,
        source_memory_id TEXT NOT NULL,
        source_revision TEXT NOT NULL,
        expected_content_fingerprint TEXT NOT NULL,
        expected_eligibility_fingerprint TEXT NOT NULL,
        expected_dependency_fingerprint TEXT NOT NULL,
        analysis_version TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending', 'planned', 'completed')),
        planned_operation_id TEXT,
        planned_subtask_id TEXT,
        created_at TEXT NOT NULL,
        completed_at TEXT,
        UNIQUE(user_id, store_id, memory_change_id, task_kind, target_key)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_update01_requirements_user_status
    ON understanding_update_requirements(user_id, store_id, status, created_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_update01_requirements_target
    ON understanding_update_requirements(user_id, store_id, task_kind, target_key)
    """,
    """
    CREATE TABLE IF NOT EXISTS understanding_update_operations (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        store_id TEXT NOT NULL,
        command_id TEXT NOT NULL,
        request_fingerprint TEXT NOT NULL,
        requirement_ids_json TEXT NOT NULL DEFAULT '[]',
        input_summary_json TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL CHECK(status IN (
            'queued', 'running', 'succeeded', 'partially_succeeded',
            'failed', 'interrupted', 'noop'
        )),
        policy_summary_json TEXT NOT NULL DEFAULT '{}',
        result_summary_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        started_at TEXT,
        completed_at TEXT,
        updated_at TEXT NOT NULL,
        UNIQUE(user_id, store_id, command_id)
    )
    """,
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
    CREATE TABLE IF NOT EXISTS understanding_update_subtasks (
        id TEXT PRIMARY KEY,
        operation_id TEXT NOT NULL,
        user_id TEXT NOT NULL,
        store_id TEXT NOT NULL,
        task_kind TEXT NOT NULL,
        step_order INTEGER NOT NULL,
        requirement_ids_json TEXT NOT NULL DEFAULT '[]',
        seed_summary_json TEXT NOT NULL DEFAULT '{}',
        input_fingerprint TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN (
            'pending', 'running', 'succeeded', 'failed', 'skipped', 'stale'
        )),
        output_summary_json TEXT NOT NULL DEFAULT '{}',
        outbound_summary_json TEXT NOT NULL DEFAULT '{}',
        error_code TEXT,
        error_message TEXT,
        created_at TEXT NOT NULL,
        started_at TEXT,
        completed_at TEXT,
        updated_at TEXT NOT NULL,
        UNIQUE(operation_id, task_kind),
        FOREIGN KEY(operation_id) REFERENCES understanding_update_operations(id)
            ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_update01_subtasks_operation
    ON understanding_update_subtasks(operation_id, step_order)
    """,
    """
    CREATE TABLE IF NOT EXISTS update01_migration_history (
        migration_version INTEGER PRIMARY KEY,
        schema_version TEXT NOT NULL,
        store_id TEXT NOT NULL,
        schema_fingerprint TEXT NOT NULL,
        applied_at TEXT NOT NULL
    )
    """,
)


_UPDATE01_REQUIRED_COLUMNS = {
    "entity_lifecycle_overrides": frozenset(
        {
            "id",
            "user_id",
            "store_id",
            "entity_kind",
            "entity_id",
            "state",
            "revision",
            "command_id",
            "previous_state_json",
            "reason",
            "created_at",
            "updated_at",
        }
    ),
    "understanding_dependencies": frozenset(
        {
            "id",
            "user_id",
            "store_id",
            "target_kind",
            "target_key",
            "source_kind",
            "source_id",
            "content_fingerprint",
            "eligibility_fingerprint",
            "analysis_version",
            "operation_id",
            "recorded_at",
        }
    ),
    "understanding_update_requirements": frozenset(
        {
            "id",
            "user_id",
            "store_id",
            "memory_change_id",
            "task_kind",
            "target_key",
            "target_memory_id",
            "source_memory_id",
            "source_revision",
            "expected_content_fingerprint",
            "expected_eligibility_fingerprint",
            "expected_dependency_fingerprint",
            "analysis_version",
            "status",
            "planned_operation_id",
            "planned_subtask_id",
            "created_at",
            "completed_at",
        }
    ),
    "understanding_update_operations": frozenset(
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
            "created_at",
            "started_at",
            "completed_at",
            "updated_at",
        }
    ),
    "understanding_update_subtasks": frozenset(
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
            "output_summary_json",
            "outbound_summary_json",
            "error_code",
            "error_message",
            "created_at",
            "started_at",
            "completed_at",
            "updated_at",
        }
    ),
    UPDATE01_MIGRATION_TABLE: frozenset(
        {
            "migration_version",
            "schema_version",
            "store_id",
            "schema_fingerprint",
            "applied_at",
        }
    ),
}

_UPDATE01_REQUIRED_PRIMARY_KEYS = {
    "entity_lifecycle_overrides": ("id",),
    "understanding_dependencies": ("id",),
    "understanding_update_requirements": ("id",),
    "understanding_update_operations": ("id",),
    "understanding_update_subtasks": ("id",),
    UPDATE01_MIGRATION_TABLE: ("migration_version",),
}

_UPDATE01_REQUIRED_UNIQUE_KEYS = {
    "entity_lifecycle_overrides": {
        ("user_id", "store_id", "entity_kind", "entity_id"),
        ("user_id", "store_id", "command_id"),
    },
    "understanding_dependencies": {
        (
            "user_id",
            "store_id",
            "target_kind",
            "target_key",
            "source_kind",
            "source_id",
        ),
    },
    "understanding_update_requirements": {
        ("user_id", "store_id", "memory_change_id", "task_kind", "target_key"),
    },
    "understanding_update_operations": {
        ("user_id", "store_id", "command_id"),
    },
    "understanding_update_subtasks": {
        ("operation_id", "task_kind"),
    },
}

_UPDATE01_REQUIRED_INDEX_COLUMNS = {
    "idx_update01_lifecycle_user_state": (
        ("user_id", False),
        ("store_id", False),
        ("state", False),
        ("updated_at", True),
    ),
    "idx_update01_dependencies_target": (
        ("user_id", False),
        ("store_id", False),
        ("target_kind", False),
        ("target_key", False),
    ),
    "idx_update01_dependencies_source": (
        ("user_id", False),
        ("store_id", False),
        ("source_kind", False),
        ("source_id", False),
    ),
    "idx_update01_requirements_user_status": (
        ("user_id", False),
        ("store_id", False),
        ("status", False),
        ("created_at", True),
    ),
    "idx_update01_requirements_target": (
        ("user_id", False),
        ("store_id", False),
        ("task_kind", False),
        ("target_key", False),
    ),
    "idx_update01_active_operation_scope": (
        ("user_id", False),
        ("store_id", False),
    ),
    "idx_update01_operations_user_status": (
        ("user_id", False),
        ("store_id", False),
        ("status", False),
        ("created_at", True),
    ),
    "idx_update01_subtasks_operation": (
        ("operation_id", False),
        ("step_order", False),
    ),
}

_UPDATE01_INDEX_TABLES = {
    "idx_update01_lifecycle_user_state": "entity_lifecycle_overrides",
    "idx_update01_dependencies_target": "understanding_dependencies",
    "idx_update01_dependencies_source": "understanding_dependencies",
    "idx_update01_requirements_user_status": "understanding_update_requirements",
    "idx_update01_requirements_target": "understanding_update_requirements",
    "idx_update01_active_operation_scope": "understanding_update_operations",
    "idx_update01_operations_user_status": "understanding_update_operations",
    "idx_update01_subtasks_operation": "understanding_update_subtasks",
}

_UPDATE01_REQUIRED_INDEX_SQL = {
    "idx_update01_active_operation_scope": (
        "createuniqueindex",
        "wherestatusin('queued','running')",
    ),
}

_UPDATE01_REQUIRED_CHECKS = {
    "entity_lifecycle_overrides": (
        "check(entity_kindin('resource','pattern','answer','profile_claim'))",
        "check(statein('active','retired'))",
    ),
    "understanding_update_requirements": (
        "check(statusin('pending','planned','completed'))",
    ),
    "understanding_update_operations": (
        "check(statusin('queued','running','succeeded','partially_succeeded','failed','interrupted','noop'",
    ),
    "understanding_update_subtasks": (
        "check(statusin('pending','running','succeeded','failed','skipped','stale'",
    ),
}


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
        if not bool(row[2]):
            continue
        signatures.add(
            tuple(column for column, _descending in _index_signature(connection, str(row[1])))
        )
    return signatures


def update01_schema_errors(connection: sqlite3.Connection) -> list[str]:
    """Return structural errors instead of silently accepting a partial schema."""

    tables = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    errors: list[str] = []
    for table, required_columns in _UPDATE01_REQUIRED_COLUMNS.items():
        if table not in tables:
            errors.append(f"缺少UPDATE01表: {table}")
            continue
        columns = {
            str(row[1])
            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        missing = sorted(required_columns - columns)
        if missing:
            errors.append(f"UPDATE01表{table}缺少字段: {','.join(missing)}")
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
        expected_primary_key = _UPDATE01_REQUIRED_PRIMARY_KEYS.get(table, ())
        if primary_key != expected_primary_key:
            errors.append(f"UPDATE01表{table}主键定义不符合要求")
        actual_uniques = _unique_signatures(connection, table)
        for signature in sorted(
            _UPDATE01_REQUIRED_UNIQUE_KEYS.get(table, set()) - actual_uniques
        ):
            errors.append(
                f"UPDATE01表{table}缺少唯一约束: {','.join(signature)}"
            )
        schema_row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        normalized_sql = "".join(str(schema_row[0] or "").lower().split()) if schema_row else ""
        for required_check in _UPDATE01_REQUIRED_CHECKS.get(table, ()):
            if required_check not in normalized_sql:
                errors.append(f"UPDATE01表{table}缺少约束: {required_check}")
    for index, expected_signature in _UPDATE01_REQUIRED_INDEX_COLUMNS.items():
        index_row = connection.execute(
            "SELECT tbl_name, sql FROM sqlite_master WHERE type = 'index' AND name = ?",
            (index,),
        ).fetchone()
        if index_row is None:
            errors.append(f"缺少UPDATE01索引: {index}")
            continue
        if str(index_row[0]) != _UPDATE01_INDEX_TABLES[index]:
            errors.append(f"UPDATE01索引{index}所属表不符合要求")
            continue
        if _index_signature(connection, index) != expected_signature:
            errors.append(f"UPDATE01索引{index}定义不符合要求")
            continue
        normalized_index_sql = "".join(str(index_row[1] or "").lower().split())
        if any(
            fragment not in normalized_index_sql
            for fragment in _UPDATE01_REQUIRED_INDEX_SQL.get(index, ())
        ):
            errors.append(f"UPDATE01索引{index}定义不符合要求")
    return errors


def update01_schema_fingerprint(connection: sqlite3.Connection) -> str:
    """Fingerprint the installed UPDATE01 tables, columns, indexes and SQL."""

    rows = connection.execute(
        """
        SELECT type, name, COALESCE(sql, '') AS sql
        FROM sqlite_master
        WHERE name IN (
            'entity_lifecycle_overrides',
            'understanding_dependencies',
            'understanding_update_requirements',
            'understanding_update_operations',
            'understanding_update_subtasks',
            'update01_migration_history',
            'idx_update01_lifecycle_user_state',
            'idx_update01_dependencies_target',
            'idx_update01_dependencies_source',
            'idx_update01_requirements_user_status',
            'idx_update01_requirements_target',
            'idx_update01_active_operation_scope',
            'idx_update01_operations_user_status',
            'idx_update01_subtasks_operation'
        )
        ORDER BY type, name
        """
    ).fetchall()
    return _sha256([dict(row) for row in rows])


def ensure_update01_schema(
    connection: sqlite3.Connection,
    *,
    store_id: str = "default",
    recorded_at: str | None = None,
) -> None:
    """Install and record the additive UPDATE01 migration atomically."""

    started_transaction = not connection.in_transaction
    if started_transaction:
        connection.execute("BEGIN IMMEDIATE")
    try:
        for statement in _UPDATE01_SCHEMA_STATEMENTS:
            connection.execute(statement)
        errors = update01_schema_errors(connection)
        if errors:
            raise RuntimeError("UPDATE01 schema校验失败：" + "；".join(errors))
        schema_fingerprint = update01_schema_fingerprint(connection)
        existing = connection.execute(
            """
            SELECT schema_version, store_id, schema_fingerprint
            FROM update01_migration_history
            WHERE migration_version = ?
            """,
            (UPDATE01_MIGRATION_VERSION,),
        ).fetchone()
        expected = (
            UPDATE01_SCHEMA_VERSION,
            str(store_id),
            schema_fingerprint,
        )
        if existing is None or tuple(existing) != expected:
            applied_at = recorded_at or datetime.now(timezone.utc).isoformat()
            connection.execute(
                """
                INSERT INTO update01_migration_history (
                    migration_version, schema_version, store_id,
                    schema_fingerprint, applied_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(migration_version) DO UPDATE SET
                    schema_version = excluded.schema_version,
                    store_id = excluded.store_id,
                    schema_fingerprint = excluded.schema_fingerprint,
                    applied_at = excluded.applied_at
                """,
                (
                    UPDATE01_MIGRATION_VERSION,
                    *expected,
                    applied_at,
                ),
            )
        if started_transaction:
            connection.commit()
    except Exception:
        if started_transaction:
            connection.rollback()
        raise


def rebind_update01_store_id(
    connection: sqlite3.Connection,
    *,
    store_id: str,
) -> None:
    """Bind copied UPDATE01 rows to the destination store in one transaction."""

    target_store_id = str(store_id or "").strip()
    if not target_store_id:
        raise ValueError("UPDATE01 store_id不能为空")
    errors = update01_schema_errors(connection)
    if errors:
        raise RuntimeError("UPDATE01 schema校验失败：" + "；".join(errors))
    for table in (
        "entity_lifecycle_overrides",
        "understanding_dependencies",
        "understanding_update_requirements",
        "understanding_update_operations",
        "understanding_update_subtasks",
        UPDATE01_MIGRATION_TABLE,
    ):
        connection.execute(
            f'UPDATE "{table}" SET store_id = ? WHERE store_id <> ?',
            (target_store_id, target_store_id),
        )


def update01_schema_installed(connection: sqlite3.Connection) -> bool:
    return not update01_schema_errors(connection)


def update01_backfill_completed(
    connection: sqlite3.Connection,
    *,
    store_id: str,
) -> bool:
    try:
        row = connection.execute(
            """
            SELECT schema_version, store_id
            FROM update01_migration_history
            WHERE migration_version = ?
            """,
            (UPDATE01_BACKFILL_VERSION,),
        ).fetchone()
    except sqlite3.Error:
        return False
    return bool(
        row is not None
        and str(row[0]) == UPDATE01_BACKFILL_SCHEMA_VERSION
        and str(row[1]) == str(store_id)
    )


def record_update01_backfill(
    connection: sqlite3.Connection,
    *,
    store_id: str,
    recorded_at: str | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO update01_migration_history (
            migration_version, schema_version, store_id,
            schema_fingerprint, applied_at
        ) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(migration_version) DO UPDATE SET
            schema_version = excluded.schema_version,
            store_id = excluded.store_id,
            schema_fingerprint = excluded.schema_fingerprint,
            applied_at = excluded.applied_at
        """,
        (
            UPDATE01_BACKFILL_VERSION,
            UPDATE01_BACKFILL_SCHEMA_VERSION,
            str(store_id),
            update01_schema_fingerprint(connection),
            recorded_at or datetime.now(timezone.utc).isoformat(),
        ),
    )


def database_has_update01_schema(database_path: str | Path) -> bool:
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
        return update01_schema_installed(connection)
    finally:
        connection.close()


def _json_ready(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return _json_ready(value.model_dump(mode="json"))
    if isinstance(value, Enum):
        return _json_ready(value.value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {
            str(key): _json_ready(child)
            for key, child in sorted(value.items(), key=lambda item: str(item[0]))
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        values = [_json_ready(item) for item in value]
        if isinstance(value, (set, frozenset)):
            return sorted(values, key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True))
        return values
    return value


def canonical_json(value: Any) -> str:
    return json.dumps(
        _json_ready(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _without_keys(value: Any, ignored: set[str]) -> Any:
    normalized = _json_ready(value)
    if isinstance(normalized, dict):
        return {
            key: _without_keys(child, ignored)
            for key, child in normalized.items()
            if key not in ignored
        }
    if isinstance(normalized, list):
        return [_without_keys(child, ignored) for child in normalized]
    return normalized


def _sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


_CONTENT_METADATA_KEYS = {
    "id",
    "created_at",
    "updated_at",
    "confidence",
    "user_verified",
    "verification_status",
    "status",
    "answer_status",
    "review_state",
    "revision",
    "revision_history",
    "review_history",
    "review_records",
    "review_request_key",
    "review_request_fingerprint",
    "evidence_review_status",
    "evidence_review_reason",
    "evidence_review_event_ids",
    "action",
    "evidence_event_ids",
    "source_event_ids",
    "source_answer_ids",
    "source_memory_ids",
    "evidence_versions",
    "source_answer_versions",
    "event_versions",
    "source_versions",
    "dependency_ids",
    "person_ids",
    "source_memory_id",
    "source_revision",
    "change_kind",
    "reason",
}


def content_fingerprint(value: Any) -> str:
    """Hash user-visible business content, excluding lifecycle/audit metadata."""

    return _sha256(_without_keys(value, _CONTENT_METADATA_KEYS))


def eligibility_fingerprint(value: Any) -> str:
    """Hash the state that decides whether a record may be used."""

    normalized = _json_ready(value)
    if isinstance(normalized, dict):
        selected = {
            key: normalized[key]
            for key in (
                "id",
                "sensitivity",
                "status",
                "answer_status",
                "verification_status",
                "user_verified",
                "review_state",
                "lifecycle_state",
                "source_completeness",
                "evidence_review_status",
                "evidence_review_reason",
                "evidence_review_event_ids",
                "evidence_event_ids",
                "source_event_ids",
                "source_memory_ids",
                "source_answer_ids",
                "related_pattern_ids",
                "evidence_versions",
                "source_answer_versions",
                "analysis_event_versions",
                "blocked_reasons",
                "eligibility_reasons",
                "state",
                "action",
                "reason",
            )
            if key in normalized
        }
        normalized = selected
    return _sha256(normalized)


def dependency_fingerprint(sources: Iterable[Any]) -> str:
    normalized = [_json_ready(item) for item in sources]
    normalized.sort(key=canonical_json)
    return _sha256(normalized)


def result_fingerprint(value: Any) -> str:
    """Hash a generated result after removing runtime and audit metadata."""

    return _sha256(_without_keys(value, _CONTENT_METADATA_KEYS | {"operation_id"}))


class ChangeImpactRegistry:
    """Translate domain invalidations into stable future update requirements."""

    _TASKS_BY_KIND: dict[str, tuple[str, ...]] = {
        "event": (
            "pattern_discovery",
            "pattern_reconciliation",
            "answer_aggregation",
            "profile_synthesis",
        ),
        "event_invalidated": (
            "pattern_discovery",
            "pattern_reconciliation",
            "answer_aggregation",
            "profile_synthesis",
        ),
        "answer_evidence": ("answer_aggregation", "profile_synthesis"),
        "answer": ("answer_aggregation", "profile_synthesis"),
        "pattern_evidence": (
            "pattern_reconciliation",
            "answer_aggregation",
            "profile_synthesis",
        ),
        "pattern": ("pattern_reconciliation", "answer_aggregation", "profile_synthesis"),
        "pending_insight": ("pattern_discovery", "profile_synthesis"),
        "promoted_insight": ("pattern_discovery", "profile_synthesis"),
        "profile_source": ("profile_synthesis",),
        "profile_claim": ("profile_synthesis",),
        "resource_evidence": ("profile_synthesis",),
        "resource": ("profile_synthesis",),
        "resource_relation": ("profile_synthesis",),
        "pattern_resource": ("profile_synthesis",),
        "person_projection": ("pattern_reconciliation", "profile_synthesis"),
        "person_card": ("profile_synthesis",),
        "participant_projection": ("pattern_reconciliation", "profile_synthesis"),
        "person_context": ("pattern_reconciliation", "profile_synthesis"),
        "derived_person_understanding": ("pattern_reconciliation", "profile_synthesis"),
    }

    _TARGET_PREFIXES = {
        "event": "event",
        "answer_evidence": "answer",
        "answer": "answer",
        "pattern_evidence": "pattern",
        "pattern": "pattern",
        "profile_source": "profile",
        "profile_claim": "profile_claim",
        "resource_evidence": "resource",
        "resource": "resource",
        "resource_relation": "resource_relation",
        "pattern_resource": "pattern_resource",
        "person_projection": "person",
        "person_card": "person",
        "participant_projection": "event_participant",
        "person_context": "person",
        "derived_person_understanding": "person",
        "pending_insight": "insight",
        "promoted_insight": "insight",
    }

    @staticmethod
    def _entity_ids(item: dict[str, Any]) -> list[str]:
        raw_ids = item.get("entity_ids")
        if raw_ids is None:
            raw_ids = item.get("ids")
        if isinstance(raw_ids, str):
            raw_ids = [raw_ids]
        if not isinstance(raw_ids, (list, tuple, set, frozenset)):
            raw_ids = []
        values = [str(value).strip() for value in raw_ids if str(value).strip()]
        if values:
            return sorted(dict.fromkeys(values))
        for key in (
            "id",
            "event_id",
            "answer_id",
            "pattern_id",
            "resource_id",
            "person_id",
            "claim_id",
            "person_ids",
        ):
            value = item.get(key)
            if isinstance(value, (list, tuple, set, frozenset)):
                values.extend(
                    str(child).strip()
                    for child in value
                    if str(child).strip()
                )
            else:
                text = str(value or "").strip()
                if text:
                    values.append(text)
        return sorted(dict.fromkeys(values))

    def requirements_for_change(
        self,
        *,
        user_id: str,
        memory_change_id: str,
        source_memory_id: str,
        source_revision: str,
        change_kind: str,
        reason: str,
        affected: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        requirements: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for item in affected:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or item.get("type") or change_kind).strip()
            tasks = self._TASKS_BY_KIND.get(kind)
            if not tasks:
                tasks = self._TASKS_BY_KIND.get(change_kind, ())
            ids = self._entity_ids(item)
            if not ids:
                ids = [source_memory_id]
            target_prefix = self._TARGET_PREFIXES.get(kind, kind or "change")
            target_payload = {
                "kind": kind,
                "entity_ids": ids,
                "source_memory_id": source_memory_id,
                "source_revision": source_revision,
                "change_kind": change_kind,
                "action": str(item.get("action") or reason or "").strip(),
            }
            for task_kind in tasks:
                target_key = f"{target_prefix}:{','.join(ids)}"
                identity = (task_kind, target_key)
                if identity in seen:
                    continue
                seen.add(identity)
                requirements.append(
                    {
                        "user_id": user_id,
                        "memory_change_id": memory_change_id,
                        "task_kind": task_kind,
                        "target_key": target_key,
                        "target_memory_id": ids[0] if len(ids) == 1 else None,
                        "source_memory_id": source_memory_id,
                        "source_revision": source_revision,
                        "expected_content_fingerprint": content_fingerprint(target_payload),
                        "expected_eligibility_fingerprint": eligibility_fingerprint(target_payload),
                        "expected_dependency_fingerprint": dependency_fingerprint(
                            [
                                {
                                    "source_id": source_memory_id,
                                    "source_revision": source_revision,
                                    "affected": target_payload,
                                }
                            ]
                        ),
                        "analysis_version": UPDATE01_ANALYSIS_VERSION,
                    }
                )
        return requirements
