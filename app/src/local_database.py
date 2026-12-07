"""SQLite persistence for local-first memories and insight confirmations."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from pydantic import ValidationError

from .enums import (
    AnswerMemoryStatus,
    AnswerReviewAction,
    DialogueInsightStatus,
    EdgeStatus,
    EdgeType,
    EventStatus,
    IdentityNameSource,
    IdentityNameTrust,
    InsightDecision,
    InsightReviewAction,
    IdentityPostprocessJobStatus,
    MemoryType,
    PatternCandidateReviewAction,
    PatternResourceReviewAction,
    PatternStatus,
    ProfileSection,
    PersonCardState,
    PersonIdentityCandidateReviewAction,
    PersonIdentityCandidateStatus,
    PersonMentionResolutionStatus,
    PersonStatus,
    ResourceEffectReviewAction,
    ResourceStatus,
    SensitivityLevel,
    VerificationStatus,
)
from .edge_contract import EdgeContract, edge_natural_key
from .extraction_operations import (
    DEFAULT_OPERATION_LEASE_SECONDS,
    ExtractionOperationGuard,
    OPERATION_INPUT_VERSION,
    SourceBusyError,
    SourceRevisionSnapshot,
    StaleOperationError,
    StaleSourceError,
    lease_expiry,
    new_claim_token,
    new_operation_id,
    source_revision,
    utc_now_text,
)
from .library_scope import StoreHandle
from .privacy import OUTBOUND_POLICY_VERSION
from .source_extraction_versions import (
    SOURCE_EXTRACTION_CONTRACT_VERSION,
    new_source_extraction_version_id,
    source_extraction_state,
    source_input_fingerprint,
    source_input_fingerprint_payload,
    source_input_payload,
)
from .source_archive import (
    chunk_sort_key,
    is_source_chunk_ref,
    source_archive_text_payload,
)
from .source_reconciliation import (
    IncomingExtractionCandidate,
    PreviousExtractionResult,
    SourceReconciliationPlan,
    event_business_changed_fields,
    reconcile_source_events,
)
from .source02_schema import SOURCE02_TABLES, ensure_source02_schema
from .update01_state import (
    UPDATE01_ANALYSIS_VERSION,
    UPDATE01_TABLES,
    ChangeImpactRegistry,
    content_fingerprint,
    dependency_fingerprint,
    eligibility_fingerprint,
    ensure_update01_schema,
    record_update01_backfill,
    update01_backfill_completed,
)
from .update02_state import (
    ensure_update02_schema,
    update02_schema_errors,
)
from .domain_commands import (
    CommandReceipt,
    CommandStatus,
    DomainIdempotencyConflict,
    DomainCursorStaleConflict,
    DomainNotFoundError,
    DomainRevisionConflict,
    DomainStateConflict,
    command_fingerprint,
    entity_revision,
)
from .paged_collections import (
    collection_generation,
    decode_cursor,
    encode_cursor,
    normalize_query,
    query_identity_digest,
    timestamp_micros,
)
from .models import (
    BasicFactMemory,
    DialogueInsight,
    Edge,
    AnswerMemory,
    AnswerReviewRecord,
    EventMemory,
    MemoryRecord,
    PatternBeliefMemory,
    PatternCandidateReview,
    PatternPairAdjudicationReceipt,
    PatternResourceReviewRecord,
    ProfileClaim,
    PersonCardRevision,
    IdentityName,
    PersonIdentityCandidateReview,
    PersonIdentitySuppression,
    InsightReviewRecord,
    PersonMemory,
    PersonIdentityCandidate,
    PersonMention,
    IdentityPostprocessJob,
    ResourceMemory,
    ResourceEffectReviewRecord,
    UserDynamicsProfile,
    utc_now,
)
from .read_snapshot import MemoryStoreReadSnapshot
from .person_card import card_understanding_updates, person_card_snapshot
from .person_identity import current_identity_event_version


_MODEL_BY_TYPE = {
    MemoryType.BASIC_FACT: BasicFactMemory,
    MemoryType.EVENT: EventMemory,
    MemoryType.PERSON: PersonMemory,
    MemoryType.DIALOGUE_INSIGHT: DialogueInsight,
    MemoryType.ANSWER: AnswerMemory,
    MemoryType.PATTERN_BELIEF: PatternBeliefMemory,
    MemoryType.RESOURCE: ResourceMemory,
    MemoryType.USER_DYNAMICS_PROFILE: UserDynamicsProfile,
}

from .dsh_schema import DSH_WRITE_TABLES, ensure_dsh_schema, sync_basic_fact
from .port_schema import PORT_STORE_TABLES

AI_CONVERSATION_ARCHIVE_TABLES = frozenset(
    {"ai_conversation_archives", "ai_conversation_source_links"}
)


@dataclass(frozen=True, slots=True)
class InsightConfirmation:
    id: str
    insight_id: str
    user_id: str
    decision: InsightDecision
    feedback_text: str
    insight_snapshot: dict[str, Any]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class PrivacySettings:
    user_id: str
    model_enabled: bool = False
    network_enabled: bool = False
    allow_raw_source: bool = False
    forbid_person_name_outbound: bool = False
    provider: str = ""
    model: str = ""
    policy_version: str = OUTBOUND_POLICY_VERSION
    acknowledged_policy_version: str | None = None
    acknowledged_policy_key: str | None = None
    acknowledged_provider: str | None = None
    acknowledged_at: str | None = None


@dataclass(frozen=True, slots=True)
class MemoryEmbedding:
    id: str
    user_id: str
    memory_id: str
    embedding_type: str
    model: str
    dimensions: int
    content_hash: str
    vector: list[float]
    created_at: datetime
    updated_at: datetime


class _ManagedSQLiteConnection:
    """Close each short-lived SQLite connection when its context exits."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def __enter__(self) -> sqlite3.Connection:
        self._connection.__enter__()
        return self._connection

    def __exit__(self, exc_type, exc_value, traceback) -> bool | None:
        try:
            return self._connection.__exit__(exc_type, exc_value, traceback)
        finally:
            self._connection.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


class _BorrowedReadConnection:
    """Nested readers never commit or close their request's transaction."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def __enter__(self) -> sqlite3.Connection:
        return self._connection

    def __exit__(self, *_args: Any) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


@dataclass
class _ReadSession:
    user_id: str
    connection: sqlite3.Connection
    snapshot: MemoryStoreReadSnapshot | None = None


def _deny_unfenced_dml(action: int, *_args: Any) -> int:
    if action in {
        sqlite3.SQLITE_INSERT,
        sqlite3.SQLITE_UPDATE,
        sqlite3.SQLITE_DELETE,
    }:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _paged_json(value: Any) -> dict[str, Any]:
    try:
        payload = json.loads(str(value or "{}"))
    except (TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _paged_search_text(value: Any) -> str:
    """Flatten one event JSON document for local server-side list search."""

    payload = _paged_json(value)
    fact = payload.get("fact") if isinstance(payload.get("fact"), dict) else {}
    values = (
        payload.get("title"), payload.get("raw_ref"), payload.get("source"),
        payload.get("sensitivity"), payload.get("status"),
        payload.get("verification_status"), payload.get("origin"),
        payload.get("created_at"), payload.get("occurred_at"),
        payload.get("summary"), fact.get("what"), fact.get("context"),
        fact.get("result"), fact.get("who"), payload.get("emotion_basic"),
        payload.get("emotion_actual"), payload.get("body_sense"),
        payload.get("thoughts"), payload.get("behavior"), payload.get("meaning"),
        payload.get("pattern_tags"),
    )
    flattened: list[str] = []
    for item in values:
        if isinstance(item, list):
            flattened.extend(str(child or "") for child in item)
        elif item is not None:
            flattened.append(str(item))
    return " ".join(" ".join(flattened).split()).casefold()


def _paged_event_time(value: Any, created_at: Any) -> int:
    payload = _paged_json(value)
    occurred_at = payload.get("occurred_at")
    occurred_status = payload.get("occurred_at_status")
    if occurred_at and occurred_status in {None, "valid"}:
        return timestamp_micros(occurred_at)
    return timestamp_micros(created_at)


def _paged_field_event_time(occurred_at: Any, status: Any, created_at: Any) -> int:
    return timestamp_micros(occurred_at if occurred_at and status in {None, "valid"} else created_at)


def _paged_field_search_text(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def _paged_is_source_chunk(raw_ref: Any) -> int:
    return int(is_source_chunk_ref(raw_ref))


def _paged_archive_text(value: Any) -> str:
    return source_archive_text_payload(_paged_json(value))


def _paged_archive_fingerprint(value: Any) -> str:
    return source_input_fingerprint_payload(_paged_json(value))


def _paged_archive_sort_prefix(raw_ref: Any) -> str:
    return chunk_sort_key(str(raw_ref or ""))[0]


def _paged_archive_sort_index(raw_ref: Any) -> int:
    return chunk_sort_key(str(raw_ref or ""))[1]


def _register_paged_query_functions(connection: sqlite3.Connection) -> None:
    connection.create_function("paged_search_text", 1, _paged_search_text, deterministic=True)
    connection.create_function("paged_event_time", 2, _paged_event_time, deterministic=True)
    connection.create_function("paged_field_event_time", 3, _paged_field_event_time, deterministic=True)
    connection.create_function("paged_field_search_text", 1, _paged_field_search_text, deterministic=True)
    connection.create_function("paged_timestamp", 1, timestamp_micros, deterministic=True)
    connection.create_function("paged_is_source_chunk", 1, _paged_is_source_chunk, deterministic=True)
    connection.create_function("paged_archive_text", 1, _paged_archive_text, deterministic=True)
    connection.create_function(
        "paged_archive_fingerprint", 1, _paged_archive_fingerprint, deterministic=True
    )
    connection.create_function(
        "paged_archive_sort_prefix", 1, _paged_archive_sort_prefix, deterministic=True
    )
    connection.create_function(
        "paged_archive_sort_index", 1, _paged_archive_sort_index, deterministic=True
    )


def _database_has_user_tables(database_path: Path) -> bool:
    if not database_path.is_file():
        return False
    try:
        connection = sqlite3.connect(
            f"{database_path.expanduser().resolve().as_uri()}?mode=ro",
            uri=True,
            timeout=10,
        )
        try:
            row = connection.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' LIMIT 1"
            ).fetchone()
            return row is not None
        finally:
            connection.close()
    except sqlite3.Error:
        # An unreadable pre-existing database must be treated conservatively.
        return True


def _database_has_tables(database_path: Path, required_tables: set[str]) -> bool:
    if not database_path.is_file():
        return False
    try:
        connection = sqlite3.connect(
            f"{database_path.expanduser().resolve().as_uri()}?mode=ro",
            uri=True,
            timeout=10,
        )
        try:
            tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            return required_tables <= tables
        finally:
            connection.close()
    except sqlite3.Error:
        return False


def _connection_has_tables(
    connection: sqlite3.Connection,
    required_tables: set[str],
) -> bool:
    tables = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    return required_tables <= tables


def _ensure_review01_review_actions(connection: sqlite3.Connection) -> bool:
    """Expand legacy review-action CHECK constraints without losing audit data."""

    specs = (
        {
            "table": "insight_review_records",
            "required_actions": ("restore_to_pending", "defer"),
            "columns": (
                "id",
                "insight_id",
                "user_id",
                "action",
                "idempotency_key",
                "payload_fingerprint",
                "feedback_text",
                "insight_snapshot_json",
                "result_snapshot_json",
                "created_at",
            ),
            "create_sql": """
                CREATE TABLE insight_review_records (
                    id TEXT PRIMARY KEY,
                    insight_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    action TEXT NOT NULL CHECK(action IN (
                        'confirm', 'correct', 'reject', 'retire', 'reopen',
                        'restore_to_pending', 'defer'
                    )),
                    idempotency_key TEXT NOT NULL,
                    payload_fingerprint TEXT NOT NULL,
                    feedback_text TEXT NOT NULL DEFAULT '',
                    insight_snapshot_json TEXT NOT NULL,
                    result_snapshot_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, idempotency_key),
                    FOREIGN KEY(insight_id) REFERENCES memories(id)
                )
            """,
        },
        {
            "table": "answer_review_records",
            "required_actions": ("restore_to_pending",),
            "columns": (
                "id",
                "answer_id",
                "user_id",
                "action",
                "idempotency_key",
                "payload_fingerprint",
                "normalized_payload_json",
                "answer_snapshot_json",
                "result_snapshot_json",
                "reviewed_by",
                "created_at",
            ),
            "create_sql": """
                CREATE TABLE answer_review_records (
                    id TEXT PRIMARY KEY,
                    answer_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    action TEXT NOT NULL CHECK(action IN (
                        'confirm', 'correct', 'reject', 'retire',
                        'restore_to_pending'
                    )),
                    idempotency_key TEXT NOT NULL,
                    payload_fingerprint TEXT NOT NULL,
                    normalized_payload_json TEXT NOT NULL,
                    answer_snapshot_json TEXT NOT NULL,
                    result_snapshot_json TEXT NOT NULL,
                    reviewed_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, idempotency_key)
                )
            """,
        },
    )
    pending = []
    for spec in specs:
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
            (spec["table"],),
        ).fetchone()
        schema = str(row[0] or "") if row is not None else ""
        if row is not None and any(
            action not in schema for action in spec["required_actions"]
        ):
            pending.append(spec)
    if not pending:
        return False

    connection.execute("SAVEPOINT review01_review_actions")
    try:
        for spec in pending:
            table = str(spec["table"])
            legacy_table = f"{table}__review01_legacy"
            schema_objects = [
                str(row[0])
                for row in connection.execute(
                    """
                    SELECT sql FROM sqlite_master
                    WHERE tbl_name = ?
                      AND type IN ('index', 'trigger')
                      AND sql IS NOT NULL
                    ORDER BY type, name
                    """,
                    (table,),
                ).fetchall()
            ]
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name = ?",
                (legacy_table,),
            ).fetchone() is not None:
                raise RuntimeError(f"REVIEW01迁移检测到未完成的旧表: {legacy_table}")
            connection.execute(f'ALTER TABLE "{table}" RENAME TO "{legacy_table}"')
            connection.execute(str(spec["create_sql"]))
            columns = ", ".join(f'"{column}"' for column in spec["columns"])
            connection.execute(
                f'INSERT INTO "{table}" ({columns}) '
                f'SELECT {columns} FROM "{legacy_table}"'
            )
            connection.execute(f'DROP TABLE "{legacy_table}"')
            for create_sql in schema_objects:
                connection.execute(create_sql)
        connection.execute("RELEASE SAVEPOINT review01_review_actions")
    except BaseException:
        connection.execute("ROLLBACK TO SAVEPOINT review01_review_actions")
        connection.execute("RELEASE SAVEPOINT review01_review_actions")
        raise
    return True


class SQLiteMemoryStore:
    """Small repository that keeps all sensitive product state on the local disk."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        store_handle: StoreHandle | None = None,
        manifest_path: str | Path | None = None,
        initialize: bool = True,
    ) -> None:
        self.database_path = Path(database_path)
        # A repository is shared by HTTP threads. Request state must not live
        # in an ordinary instance cache or survive a write/new request.
        self._read_context: ContextVar[_ReadSession | None] = ContextVar(
            f"memory_read_session_{id(self)}", default=None,
        )
        self._preexisting_user_tables = _database_has_user_tables(
            self.database_path
        )
        self._preexisting_source02_schema = _database_has_tables(
            self.database_path,
            SOURCE02_TABLES,
        )
        if store_handle is not None and (
            Path(store_handle.database_path).expanduser().resolve()
            != self.database_path.expanduser().resolve()
        ):
            raise ValueError("StoreHandle与SQLite数据库路径不匹配")
        self._store_handle = store_handle
        self._manifest_path_explicit = (
            manifest_path is not None
            or (store_handle is not None and store_handle.manifest_path is not None)
        )
        self._manifest_path = (
            Path(manifest_path).expanduser().resolve()
            if manifest_path is not None
            else Path(store_handle.manifest_path).expanduser().resolve()
            if store_handle is not None and store_handle.manifest_path is not None
            else self.database_path.expanduser().resolve().with_name(
                f"{self.database_path.expanduser().resolve().stem}.versions.json"
            )
        )
        self.store_version_id = (
            store_handle.store_id if store_handle is not None else "default"
        )
        self._read_only = not initialize
        if initialize:
            self.database_path.parent.mkdir(parents=True, exist_ok=True)
        if not initialize:
            self._initializing = False
            return
        self._initializing = True
        try:
            self._initialize()
        finally:
            self._initializing = False

    @property
    def read_only(self) -> bool:
        return self._read_only

    def switch_database_path(self, database_path: str | Path) -> None:
        """Rebind a legacy shared repository to another initialized SQLite file.

        Production HTTP requests use ``ScopedApplicationResolver`` and create a
        store-bound repository for each immutable ``StoreHandle``; that path
        must not call this compatibility seam. Keep it only for supported
        historical callers until a dedicated deprecation cycle removes them.
        """

        self.database_path = Path(database_path).expanduser().resolve()
        self._preexisting_user_tables = _database_has_user_tables(
            self.database_path
        )
        self._preexisting_source02_schema = _database_has_tables(
            self.database_path,
            SOURCE02_TABLES,
        )
        self._store_handle = None
        if not self._manifest_path_explicit:
            self._manifest_path = self.database_path.with_name(
                f"{self.database_path.stem}.versions.json"
            )
        self.store_version_id = "default"
        self._read_only = False
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initializing = True
        try:
            self._initialize()
        finally:
            self._initializing = False

    def memory_counts(self, user_id: str | None = None) -> tuple[int, int]:
        """Return memory and graph-edge counts for a user or the whole store."""

        with self._connect() as connection:
            if user_id:
                memory_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM memories WHERE user_id = ?",
                        (user_id,),
                    ).fetchone()[0]
                )
                edge_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM graph_edges WHERE user_id = ?",
                        (user_id,),
                    ).fetchone()[0]
                )
            else:
                memory_count = int(
                    connection.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
                )
                edge_count = int(
                    connection.execute("SELECT COUNT(*) FROM graph_edges").fetchone()[0]
                )
        return memory_count, edge_count

    @contextmanager
    def read_session(self, user_id: str):
        """Share one fenced, read-only SQLite revision across view builders."""
        existing = self._read_context.get()
        if existing is not None:
            if existing.user_id != str(user_id):
                raise ValueError("A read session cannot change user scope")
            yield existing.snapshot
            return
        with self._connect() as connection:
            connection.execute("PRAGMA query_only = ON")
            connection.execute("BEGIN")
            session = _ReadSession(str(user_id), connection)
            token = self._read_context.set(session)
            try:
                session.snapshot = self.read_snapshot(
                    user_id, include_dashboard_context=True,
                )
                yield session.snapshot
            finally:
                self._read_context.reset(token)

    def _session_snapshot(self, user_id: str) -> MemoryStoreReadSnapshot | None:
        context = getattr(self, "_read_context", None)
        session = context.get() if context is not None else None
        if session is not None and session.user_id == str(user_id):
            return session.snapshot
        return None

    def _connect(self) -> _ManagedSQLiteConnection | _BorrowedReadConnection:
        context = getattr(self, "_read_context", None)
        session = context.get() if context is not None else None
        if session is not None:
            return _BorrowedReadConnection(session.connection)
        if self._read_only:
            if not self.database_path.is_file():
                raise FileNotFoundError(f"SQLite数据库不存在: {self.database_path}")
            connection = sqlite3.connect(
                f"{self.database_path.expanduser().resolve().as_uri()}?mode=ro",
                uri=True,
                timeout=10,
            )
            connection.execute("PRAGMA query_only = ON")
        else:
            connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        fence_table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'safe01_write_fence'"
        ).fetchone()
        if self._store_handle is not None:
            from .safe01_migration import register_store_handle_writer

            authorized = register_store_handle_writer(connection, self._store_handle)
            if not self._initializing and not authorized:
                connection.set_authorizer(_deny_unfenced_dml)
        elif not self._initializing and fence_table is not None:
            from .safe01_migration import register_existing_store_writer

            register_existing_store_writer(connection)
            # A damaged fence may leave one business table without its
            # trigger. Unregistered connections remain deny-by-default during
            # that repair window.
            connection.set_authorizer(_deny_unfenced_dml)
        elif self._initializing and fence_table is not None:
            from .safe01_migration import register_existing_store_writer

            register_existing_store_writer(connection)
        if not self._initializing and not self._read_only:
            from .people01_migration import People01ServiceGate
            from .source02_migration import Source02ServiceGate

            if (
                People01ServiceGate(self._manifest_path).blocks_writes()
                or Source02ServiceGate(self._manifest_path).blocks_writes()
            ):
                connection.set_authorizer(_deny_unfenced_dml)
        return _ManagedSQLiteConnection(connection)

    def _initialize(self) -> None:
        with self._connect() as connection:
            existing_tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            # Root catalog opens are read-only with respect to fenced schema.
            # Only the backed-up migrator or a scoped authorized store may upgrade.
            if self._store_handle is None and "safe01_write_fence" in existing_tables:
                return
            core01_tables_missing = not {
                "domain_command_records",
                "memory_change_records",
            } <= existing_tables
            source02_tables_missing = not SOURCE02_TABLES <= existing_tables
            update01_tables_missing = not UPDATE01_TABLES <= existing_tables
            update02_schema_invalid = bool(update02_schema_errors(connection))
            pattern_pair_receipts_missing = (
                "pattern_pair_adjudication_receipts" not in existing_tables
            )
            dsh_write_tables_missing = not DSH_WRITE_TABLES.union(PORT_STORE_TABLES) <= existing_tables
            person_name_rules_missing = "privacy_person_name_rules" not in existing_tables
            ai_conversation_tables_missing = not (
                AI_CONVERSATION_ARCHIVE_TABLES <= existing_tables
            )
            connection.executescript(
                """
                PRAGMA journal_mode = WAL;

                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    memory_type TEXT NOT NULL,
                    sensitivity TEXT NOT NULL,
                    status TEXT,
                    content_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS domain_command_records (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    store_id TEXT NOT NULL,
                    command_id TEXT NOT NULL,
                    command_type TEXT NOT NULL,
                    subject_id TEXT NOT NULL,
                    payload_fingerprint TEXT NOT NULL,
                    before_snapshot_json TEXT NOT NULL,
                    result_snapshot_json TEXT NOT NULL,
                    receipt_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, command_id)
                );

                CREATE INDEX IF NOT EXISTS idx_domain_commands_user_created
                ON domain_command_records(user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS memory_change_records (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    command_id TEXT NOT NULL,
                    source_memory_id TEXT NOT NULL,
                    source_revision TEXT NOT NULL,
                    change_kind TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    affected_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending', 'processing', 'completed')),
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, command_id)
                );

                CREATE INDEX IF NOT EXISTS idx_memory_changes_user_status
                ON memory_change_records(user_id, status, created_at DESC);

                CREATE INDEX IF NOT EXISTS idx_memories_user_type_status
                ON memories(user_id, memory_type, status);

                CREATE TABLE IF NOT EXISTS source_archive_identities (
                    user_id TEXT NOT NULL,
                    archive_identity TEXT NOT NULL,
                    normalized_text TEXT NOT NULL,
                    memory_id TEXT NOT NULL PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, archive_identity)
                );

                CREATE INDEX IF NOT EXISTS idx_source_archive_identity_lookup
                ON source_archive_identities(user_id, archive_identity);

                CREATE TABLE IF NOT EXISTS source_archive_reconciliation (
                    user_id TEXT PRIMARY KEY,
                    completed_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS insight_confirmations (
                    id TEXT PRIMARY KEY,
                    insight_id TEXT NOT NULL UNIQUE,
                    user_id TEXT NOT NULL,
                    decision TEXT NOT NULL CHECK(decision IN ('yes', 'no')),
                    feedback_text TEXT NOT NULL DEFAULT '',
                    insight_snapshot_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(insight_id) REFERENCES memories(id)
                );

                CREATE INDEX IF NOT EXISTS idx_confirmations_user_created
                ON insight_confirmations(user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS insight_review_records (
                    id TEXT PRIMARY KEY,
                    insight_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    action TEXT NOT NULL CHECK(action IN (
                        'confirm', 'correct', 'reject', 'retire', 'reopen',
                        'restore_to_pending', 'defer'
                    )),
                    idempotency_key TEXT NOT NULL,
                    payload_fingerprint TEXT NOT NULL,
                    feedback_text TEXT NOT NULL DEFAULT '',
                    insight_snapshot_json TEXT NOT NULL,
                    result_snapshot_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, idempotency_key),
                    FOREIGN KEY(insight_id) REFERENCES memories(id)
                );

                CREATE INDEX IF NOT EXISTS idx_insight_reviews_user_created
                ON insight_review_records(user_id, created_at DESC);

                CREATE INDEX IF NOT EXISTS idx_insight_reviews_insight_created
                ON insight_review_records(insight_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS resource_effect_review_records (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    resource_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    effect_context_key TEXT NOT NULL,
                    effect_decision TEXT NOT NULL CHECK(effect_decision IN ('effective', 'ineffective')),
                    action TEXT NOT NULL CHECK(action IN ('confirm', 'correct', 'rejudge')),
                    idempotency_key TEXT NOT NULL,
                    payload_fingerprint TEXT NOT NULL,
                    normalized_payload_json TEXT NOT NULL,
                    result_snapshot_json TEXT NOT NULL,
                    reviewed_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, idempotency_key)
                );

                CREATE INDEX IF NOT EXISTS idx_resource_effect_reviews_resource_created
                ON resource_effect_review_records(user_id, resource_id, created_at DESC);

                CREATE INDEX IF NOT EXISTS idx_resource_effect_reviews_event_context
                ON resource_effect_review_records(user_id, event_id, effect_context_key, created_at DESC);

                CREATE TABLE IF NOT EXISTS pattern_resource_review_records (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    pattern_id TEXT NOT NULL,
                    resource_id TEXT NOT NULL,
                    action TEXT NOT NULL CHECK(action IN ('confirm', 'correct', 'reject', 'retire', 'reopen')),
                    idempotency_key TEXT NOT NULL,
                    payload_fingerprint TEXT NOT NULL,
                    normalized_payload_json TEXT NOT NULL,
                    relationship_evidence_json TEXT NOT NULL,
                    applicability_conditions_json TEXT NOT NULL,
                    evidence_event_ids_json TEXT NOT NULL,
                    event_versions_json TEXT NOT NULL,
                    pattern_version TEXT NOT NULL,
                    resource_version TEXT NOT NULL,
                    result_snapshot_json TEXT NOT NULL,
                    reviewed_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, idempotency_key)
                );

                CREATE INDEX IF NOT EXISTS idx_pattern_resource_reviews_pattern_created
                ON pattern_resource_review_records(user_id, pattern_id, created_at DESC);

                CREATE INDEX IF NOT EXISTS idx_pattern_resource_reviews_resource_created
                ON pattern_resource_review_records(user_id, resource_id, created_at DESC);

                CREATE INDEX IF NOT EXISTS idx_pattern_resource_reviews_user_created
                ON pattern_resource_review_records(user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS answer_review_records (
                    id TEXT PRIMARY KEY,
                    answer_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    action TEXT NOT NULL CHECK(action IN (
                        'confirm', 'correct', 'reject', 'retire',
                        'restore_to_pending'
                    )),
                    idempotency_key TEXT NOT NULL,
                    payload_fingerprint TEXT NOT NULL,
                    normalized_payload_json TEXT NOT NULL,
                    answer_snapshot_json TEXT NOT NULL,
                    result_snapshot_json TEXT NOT NULL,
                    reviewed_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, idempotency_key)
                );

                CREATE INDEX IF NOT EXISTS idx_answer_reviews_answer_created
                ON answer_review_records(answer_id, created_at DESC);

                CREATE INDEX IF NOT EXISTS idx_answer_reviews_user_created
                ON answer_review_records(user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS pattern_candidate_reviews (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    insight_id TEXT NOT NULL,
                    action TEXT NOT NULL CHECK(action IN ('proposed', 'reproposed', 'rejected', 'confirmed')),
                    event_versions_json TEXT NOT NULL DEFAULT '{}',
                    analysis_version TEXT NOT NULL,
                    pair_fingerprint TEXT NOT NULL,
                    cluster_fingerprint TEXT,
                    reconsideration_reason TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_pattern_candidate_reviews_user_created
                ON pattern_candidate_reviews(user_id, created_at DESC);

                CREATE INDEX IF NOT EXISTS idx_pattern_candidate_reviews_cluster
                ON pattern_candidate_reviews(user_id, cluster_fingerprint, created_at DESC);

                CREATE INDEX IF NOT EXISTS idx_pattern_candidate_reviews_pair
                ON pattern_candidate_reviews(user_id, pair_fingerprint, created_at DESC);

                CREATE TABLE IF NOT EXISTS pattern_pair_adjudication_receipts (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    operation_id TEXT NOT NULL,
                    analysis_version TEXT NOT NULL,
                    pair_fingerprint TEXT NOT NULL,
                    decision TEXT NOT NULL CHECK(decision IN (
                        'same_pattern', 'related_but_distinct', 'different',
                        'insufficient_evidence'
                    )),
                    reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, analysis_version, pair_fingerprint)
                );

                CREATE INDEX IF NOT EXISTS idx_pattern_pair_receipts_user_created
                ON pattern_pair_adjudication_receipts(user_id, created_at DESC);

                CREATE INDEX IF NOT EXISTS idx_pattern_pair_receipts_lookup
                ON pattern_pair_adjudication_receipts(
                    user_id, analysis_version, pair_fingerprint
                );

                CREATE TABLE IF NOT EXISTS privacy_settings (
                    user_id TEXT PRIMARY KEY,
                    model_enabled INTEGER NOT NULL DEFAULT 0,
                    network_enabled INTEGER NOT NULL DEFAULT 0,
                    allow_raw_source INTEGER NOT NULL DEFAULT 0,
                    provider TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    policy_version TEXT NOT NULL DEFAULT 'safe02-policy-v1',
                    acknowledged_policy_version TEXT,
                    acknowledged_policy_key TEXT,
                    acknowledged_provider TEXT,
                    acknowledged_at TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS privacy_person_name_rules (
                    user_id TEXT PRIMARY KEY,
                    forbid_person_name_outbound INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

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
                );

                CREATE TABLE IF NOT EXISTS extraction_drafts (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    source_event_ids_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    content_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_extraction_drafts_user_status
                ON extraction_drafts(user_id, status, updated_at);

                CREATE TABLE IF NOT EXISTS extraction_operations (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    store_id TEXT NOT NULL,
                    draft_id TEXT,
                    status TEXT NOT NULL CHECK(status IN (
                        'running', 'succeeded', 'partially_succeeded',
                        'failed', 'interrupted'
                    )),
                    claim_token TEXT NOT NULL,
                    input_json TEXT NOT NULL,
                    progress_json TEXT NOT NULL DEFAULT '{}',
                    error_json TEXT,
                    lease_expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_extraction_operations_user_status
                ON extraction_operations(user_id, status, updated_at DESC);

                CREATE INDEX IF NOT EXISTS idx_extraction_operations_store_updated
                ON extraction_operations(store_id, updated_at DESC);

                CREATE TABLE IF NOT EXISTS source_archive_claims (
                    user_id TEXT NOT NULL,
                    source_archive_id TEXT NOT NULL,
                    operation_id TEXT NOT NULL,
                    source_revision TEXT NOT NULL,
                    claim_token TEXT NOT NULL,
                    lease_expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, source_archive_id),
                    FOREIGN KEY(operation_id) REFERENCES extraction_operations(id)
                );

                CREATE INDEX IF NOT EXISTS idx_source_archive_claims_operation
                ON source_archive_claims(operation_id, updated_at DESC);

                CREATE INDEX IF NOT EXISTS idx_source_archive_claims_lease
                ON source_archive_claims(lease_expires_at);

                CREATE TABLE IF NOT EXISTS ai_conversation_archives (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    store_id TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    provider TEXT NOT NULL CHECK(provider IN (
                        'chatgpt', 'claude', 'generic'
                    )),
                    provider_source_id TEXT NOT NULL,
                    title TEXT,
                    source_created_at TEXT,
                    source_updated_at TEXT,
                    messages_json TEXT NOT NULL,
                    message_count INTEGER NOT NULL CHECK(message_count >= 0),
                    user_message_count INTEGER NOT NULL CHECK(user_message_count >= 0),
                    imported_at TEXT NOT NULL,
                    UNIQUE(user_id, store_id, content_hash)
                );

                CREATE INDEX IF NOT EXISTS idx_ai_conversation_archives_user_imported
                ON ai_conversation_archives(user_id, store_id, imported_at DESC, id);

                CREATE TABLE IF NOT EXISTS ai_conversation_source_links (
                    conversation_id TEXT NOT NULL,
                    ordinal INTEGER NOT NULL CHECK(ordinal >= 1),
                    source_archive_id TEXT NOT NULL,
                    source_revision TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(conversation_id, ordinal),
                    FOREIGN KEY(conversation_id)
                        REFERENCES ai_conversation_archives(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_ai_conversation_source_links_source
                ON ai_conversation_source_links(source_archive_id, conversation_id);

                CREATE TABLE IF NOT EXISTS graph_edges (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    edge_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    confidence REAL,
                    properties_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, source_id, target_id, edge_type)
                );

                CREATE INDEX IF NOT EXISTS idx_graph_edges_user_status
                ON graph_edges(user_id, status);

                CREATE INDEX IF NOT EXISTS idx_graph_edges_source_neighbor
                ON graph_edges(user_id, source_id, status, updated_at DESC);

                CREATE INDEX IF NOT EXISTS idx_graph_edges_target_neighbor
                ON graph_edges(user_id, target_id, status, updated_at DESC);

                CREATE TABLE IF NOT EXISTS memory_embeddings (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    memory_id TEXT NOT NULL,
                    embedding_type TEXT NOT NULL,
                    model TEXT NOT NULL,
                    dimensions INTEGER NOT NULL,
                    content_hash TEXT NOT NULL,
                    vector_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, memory_id, embedding_type, model, content_hash)
                );

                CREATE INDEX IF NOT EXISTS idx_memory_embeddings_lookup
                ON memory_embeddings(user_id, memory_id, embedding_type, model, content_hash);

                CREATE TABLE IF NOT EXISTS person_mentions (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    mention_type TEXT NOT NULL,
                    resolution_status TEXT NOT NULL,
                    resolved_person_id TEXT,
                    content_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_person_mentions_user_event
                ON person_mentions(user_id, event_id, resolution_status);

                CREATE TABLE IF NOT EXISTS person_identity_candidates (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    candidate_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    content_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, candidate_key)
                );

                CREATE INDEX IF NOT EXISTS idx_person_identity_candidates_queue
                ON person_identity_candidates(user_id, status, updated_at);

                CREATE TABLE IF NOT EXISTS person_identity_candidate_reviews (
                    id TEXT PRIMARY KEY,
                    candidate_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    action TEXT NOT NULL CHECK(action IN (
                        'defer', 'reopen', 'suppress', 'link_existing',
                        'create_person', 'reopen_identity'
                    )),
                    idempotency_key TEXT NOT NULL,
                    payload_fingerprint TEXT NOT NULL,
                    normalized_payload_json TEXT NOT NULL,
                    candidate_snapshot_json TEXT NOT NULL,
                    mention_ids_json TEXT NOT NULL,
                    person_ids_json TEXT NOT NULL,
                    edge_ids_json TEXT NOT NULL,
                    result_snapshot_json TEXT NOT NULL,
                    reviewed_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, idempotency_key)
                );

                CREATE INDEX IF NOT EXISTS idx_person_identity_reviews_candidate
                ON person_identity_candidate_reviews(user_id, candidate_id, created_at DESC);

                CREATE INDEX IF NOT EXISTS idx_person_identity_reviews_user_created
                ON person_identity_candidate_reviews(user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS person_identity_suppressions (
                    id TEXT PRIMARY KEY,
                    store_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    source_candidate_id TEXT NOT NULL,
                    normalized_text TEXT NOT NULL,
                    active INTEGER NOT NULL,
                    content_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_person_identity_suppressions_user_active
                ON person_identity_suppressions(user_id, active, created_at DESC);

                CREATE INDEX IF NOT EXISTS idx_person_identity_suppressions_match
                ON person_identity_suppressions(user_id, normalized_text, active);

                CREATE TABLE IF NOT EXISTS identity_postprocess_jobs (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    identity_event_version TEXT NOT NULL,
                    extraction_policy_version TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    next_retry_at TEXT,
                    content_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, event_id, identity_event_version, extraction_policy_version)
                );

                CREATE INDEX IF NOT EXISTS idx_identity_jobs_user_status
                ON identity_postprocess_jobs(user_id, status, updated_at);

                CREATE INDEX IF NOT EXISTS idx_identity_jobs_event_version
                ON identity_postprocess_jobs(user_id, event_id, identity_event_version);
                """
            )
            ensure_dsh_schema(connection, store_id=self.store_version_id)
            _ensure_review01_review_actions(connection)
            from .source02_migration import Source02ServiceGate

            source02_schema_allowed = (
                not self._preexisting_user_tables
                or self._preexisting_source02_schema
                or Source02ServiceGate(self._manifest_path).is_ready()
            )
            if source02_schema_allowed:
                ensure_source02_schema(connection)
                self._ensure_source_extraction_legacy_baselines_with_connection(
                    connection
                )
            update01_migration_allowed = True
            if self._store_handle is not None:
                from .safe01_migration import (
                    refresh_store_handle_fence,
                    store_handle_matches_fence,
                )

                # CORE01/SOURCE02 additions can make an otherwise valid
                # SAFE01 fence temporarily stale. Rebind it before UPDATE01
                # writes its migration row, whose new tables may already have
                # old fence triggers from an earlier partial open.
                if (
                    core01_tables_missing
                    or source02_tables_missing
                    or pattern_pair_receipts_missing
                    or dsh_write_tables_missing
                    or person_name_rules_missing
                    or ai_conversation_tables_missing
                ):
                    refresh_store_handle_fence(connection, self._store_handle)
                fence_table = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'safe01_write_fence'"
                ).fetchone()
                if fence_table is not None:
                    update01_migration_allowed = store_handle_matches_fence(
                        connection,
                        self._store_handle,
                    )
            elif "safe01_write_fence" in existing_tables:
                # Production fenced stores migrate all manifest databases via
                # Safe01Migrator. An unscoped compatibility open may inspect a
                # store, but it must never install UPDATE01 or rewrite a copied
                # store's backfill marker under the implicit "default" scope.
                update01_migration_allowed = False
            update01_migration_started = not connection.in_transaction
            if update01_migration_started:
                connection.execute("BEGIN IMMEDIATE")
            try:
                if update01_migration_allowed:
                    ensure_update01_schema(
                        connection,
                        store_id=self.store_version_id,
                    )
                    if not update01_backfill_completed(
                        connection,
                        store_id=self.store_version_id,
                    ):
                        self._ensure_update01_legacy_state_with_connection(connection)
                        record_update01_backfill(
                            connection,
                            store_id=self.store_version_id,
                        )
                    ensure_update02_schema(
                        connection,
                        store_id=self.store_version_id,
                    )
                if update01_migration_started:
                    connection.commit()
            except Exception:
                if update01_migration_started:
                    connection.rollback()
                raise
            if self._store_handle is not None and (
                core01_tables_missing
                or source02_tables_missing
                or update01_tables_missing
                or update02_schema_invalid
                or pattern_pair_receipts_missing
                or dsh_write_tables_missing
                or person_name_rules_missing
                or ai_conversation_tables_missing
            ):
                from .safe01_migration import refresh_store_handle_fence

                refresh_store_handle_fence(connection, self._store_handle)

            if update01_migration_allowed:
                from . import memory_read_fields

                # A projection is disposable, canonical JSON is not. Publish
                # its completion marker only after all historical rows have
                # been filled under the refreshed store fence.
                projection_owns_transaction = not connection.in_transaction
                if projection_owns_transaction:
                    connection.execute("BEGIN IMMEDIATE")
                try:
                    rebuild_fields = memory_read_fields.ensure_schema(connection)
                    if rebuild_fields and self._store_handle is not None:
                        refresh_store_handle_fence(connection, self._store_handle)
                    if rebuild_fields:
                        memory_read_fields.backfill(connection)
                    if projection_owns_transaction:
                        connection.commit()
                except BaseException:
                    if projection_owns_transaction:
                        connection.rollback()
                    raise

    def _ensure_update01_legacy_state_with_connection(
        self,
        connection: sqlite3.Connection,
    ) -> None:
        """Backfill only dependencies and pending changes proven by old data."""

        from .update01_state import (
            ChangeImpactRegistry,
            UPDATE01_ANALYSIS_VERSION,
            content_fingerprint,
            eligibility_fingerprint,
        )

        def save_dependency(
            *,
            user_id: str,
            target_kind: str,
            target_key: str,
            source_kind: str,
            source_id: str,
            source: Any,
            recorded_at: str,
        ) -> None:
            self._save_understanding_dependency_with_connection(
                connection,
                user_id=user_id,
                target_kind=target_kind,
                target_key=target_key,
                source_kind=source_kind,
                source_id=source_id,
                content_fingerprint=content_fingerprint(source),
                eligibility_fingerprint=eligibility_fingerprint(source),
                analysis_version=UPDATE01_ANALYSIS_VERSION,
                operation_id=None,
                recorded_at=recorded_at,
            )

        rows = connection.execute(
            "SELECT memory_type, content_json FROM memories"
        ).fetchall()
        memories = [_row_to_memory(row) for row in rows]
        by_id = {
            str(item.id): item
            for item in memories
            if getattr(item, "id", None)
        }
        recorded_at = utc_now().isoformat()
        for node in memories:
            if isinstance(node, (PatternBeliefMemory, ResourceMemory)):
                target_kind = (
                    "pattern" if isinstance(node, PatternBeliefMemory) else "resource"
                )
                source_ids = list(getattr(node, "evidence_event_ids", []))
                for source_id in dict.fromkeys(str(value) for value in source_ids if str(value)):
                    source = by_id.get(source_id)
                    if source is not None:
                        save_dependency(
                            user_id=node.user_id,
                            target_kind=target_kind,
                            target_key=f"{target_kind}:{node.id}",
                            source_kind="event",
                            source_id=source_id,
                            source=source,
                            recorded_at=recorded_at,
                        )
            elif isinstance(node, AnswerMemory):
                source_ids = [
                    *getattr(node, "source_event_ids", []),
                    *getattr(node, "evidence_event_ids", []),
                    *getattr(node, "source_answer_ids", []),
                ]
                for source_id in dict.fromkeys(str(value) for value in source_ids if str(value)):
                    source = by_id.get(source_id)
                    if source is not None:
                        save_dependency(
                            user_id=node.user_id,
                            target_kind="answer",
                            target_key=f"answer:{node.id}",
                            source_kind=(
                                "answer"
                                if isinstance(source, AnswerMemory)
                                else "event"
                            ),
                            source_id=source_id,
                            source=source,
                            recorded_at=recorded_at,
                        )
            elif isinstance(node, UserDynamicsProfile):
                for section in ProfileSection:
                    for claim in getattr(node, section.value, []):
                        source_ids = [
                            *claim.evidence_event_ids,
                            *claim.source_memory_ids,
                        ]
                        for source_id in dict.fromkeys(
                            str(value) for value in source_ids if str(value)
                        ):
                            source = by_id.get(source_id)
                            if source is not None:
                                save_dependency(
                                    user_id=node.user_id,
                                    target_kind="profile_claim",
                                    target_key=f"profile_claim:{claim.id}",
                                    source_kind=(
                                        "event"
                                        if isinstance(source, EventMemory)
                                        else "memory"
                                    ),
                                    source_id=source_id,
                                    source=source,
                                    recorded_at=recorded_at,
                                )

        registry = ChangeImpactRegistry()
        change_rows = connection.execute(
            """
            SELECT id, user_id, source_memory_id, source_revision,
                   change_kind, reason, affected_json
            FROM memory_change_records
            WHERE status = 'pending'
            ORDER BY created_at ASC, id ASC
            """
        ).fetchall()
        for row in change_rows:
            affected = json.loads(row["affected_json"] or "[]")
            requirements = registry.requirements_for_change(
                user_id=str(row["user_id"]),
                memory_change_id=str(row["id"]),
                source_memory_id=str(row["source_memory_id"]),
                source_revision=str(row["source_revision"]),
                change_kind=str(row["change_kind"]),
                reason=str(row["reason"]),
                affected=affected if isinstance(affected, list) else [],
            )
            for requirement in requirements:
                self._save_update_requirement_with_connection(
                    connection,
                    requirement,
                    created_at=recorded_at,
                )

    @classmethod
    def backfill_update01_legacy_state(
        cls,
        connection: sqlite3.Connection,
        *,
        store_id: str,
    ) -> None:
        """Run the UPDATE01 legacy backfill inside an existing migration transaction."""

        migration_store = cls.__new__(cls)
        migration_store.store_version_id = str(store_id)
        migration_store._ensure_update01_legacy_state_with_connection(connection)

    def _save_memory_with_connection(
        self,
        connection: sqlite3.Connection,
        node: MemoryRecord,
        *,
        prepare_profile_review: bool = True,
        sync_profile_sources: bool = True,
    ) -> MemoryRecord:
        previous_row = connection.execute(
            "SELECT memory_type, content_json FROM memories WHERE id = ?",
            (node.id,),
        ).fetchone()
        previous = _row_to_memory(previous_row) if previous_row else None
        if isinstance(node, UserDynamicsProfile) and prepare_profile_review:
            from .profile_sources import prepare_profile_review as prepare_profile_review_node
            node = prepare_profile_review_node(node, previous,
                lambda memory_id: self._get_memory_with_connection(connection, memory_id))
        if isinstance(node, PersonMemory):
            from .people01_contract import normalize_person_memory_payload

            person_payload = node.model_dump(mode="json")
            if isinstance(previous, PersonMemory):
                if (
                    (
                        node.canonical_name != previous.canonical_name
                        or node.aliases != previous.aliases
                    )
                    and node.identity_names == previous.identity_names
                ):
                    person_payload["identity_names"] = []
                if (
                    node.emotional_tones != previous.emotional_tones
                    and node.emotional_tone_items == previous.emotional_tone_items
                ):
                    person_payload["emotional_tone_items"] = []
                if (
                    node.influence_domains != previous.influence_domains
                    and node.influence_domain_items == previous.influence_domain_items
                ):
                    person_payload["influence_domain_items"] = []
                if (
                    node.profile_effects != previous.profile_effects
                    and node.profile_effect_items == previous.profile_effect_items
                ):
                    person_payload["profile_effect_items"] = []
            normalized, _ = normalize_person_memory_payload(
                person_payload,
                legacy=node.card_state == PersonCardState.LEGACY_UNKNOWN,
            )
            # Normalize compatibility writes before they reach SQLite so the
            # structured fields remain the persisted source of truth.
            node = PersonMemory.model_validate(normalized)
        status = getattr(node, "status", None)
        status_value = getattr(status, "value", status) if status is not None else None
        connection.execute(
            """
            INSERT INTO memories (
                id, user_id, memory_type, sensitivity, status,
                content_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                sensitivity = excluded.sensitivity,
                status = excluded.status,
                content_json = excluded.content_json,
                updated_at = excluded.updated_at
            """,
            (
                node.id,
                node.user_id,
                node.memory_type.value,
                node.sensitivity.value,
                status_value,
                node.model_dump_json(),
                node.created_at.isoformat(),
                node.updated_at.isoformat(),
            ),
        )
        if isinstance(node, BasicFactMemory):
            sync_basic_fact(connection, node.model_dump(mode="json"), store_id=self.store_version_id)
        # Event revisions and endpoint retirement are evidence lifecycle
        # changes.  Keep their dependent pattern/resource relations in the
        # same SQLite transaction as the node write so a failed relation
        # update cannot leave a confirmed edge pointing at a retired source.
        if isinstance(node, EventMemory) and isinstance(previous, EventMemory):
            if node.updated_at != previous.updated_at or node.status != previous.status:
                reason = (
                    "event_retired"
                    if node.status in {
                        EventStatus.RETIRED,
                        EventStatus.ARCHIVED,
                        EventStatus.DISCARDED,
                    }
                    else "event_revision"
                )
                self._invalidate_pattern_resource_evidence_with_connection(
                    connection,
                    node.user_id,
                    node.id,
                    reason=reason,
                )
        if isinstance(node, PatternBeliefMemory):
            if node.status == PatternStatus.RETIRED:
                self._retire_pattern_resource_edges_with_connection(
                    connection,
                    node.user_id,
                    node.id,
                    reason="pattern_retired",
                )
            elif isinstance(previous, PatternBeliefMemory) and node.updated_at != previous.updated_at:
                self._invalidate_pattern_resource_endpoint_with_connection(
                    connection,
                    node.user_id,
                    node.id,
                    reason="pattern_version_changed",
                )
        elif isinstance(node, ResourceMemory):
            if node.status == ResourceStatus.RETIRED:
                self._retire_pattern_resource_edges_with_connection(
                    connection,
                    node.user_id,
                    node.id,
                    reason="resource_retired",
                )
            elif isinstance(previous, ResourceMemory) and node.updated_at != previous.updated_at:
                self._invalidate_pattern_resource_endpoint_with_connection(
                    connection,
                    node.user_id,
                    node.id,
                    reason="resource_version_changed",
                )
        if sync_profile_sources:
            if isinstance(node, UserDynamicsProfile):
                self._sync_profile_sources_with_connection(connection, node.user_id, profile_id=node.id)
            elif isinstance(node, (EventMemory, AnswerMemory, PersonMemory, PatternBeliefMemory, ResourceMemory)) and previous is not None:
                self._sync_profile_sources_with_connection(connection, node.user_id)
        persisted = self._get_memory_with_connection(connection, node.id) or node
        self._refresh_understanding_dependencies_for_memory_with_connection(
            connection,
            persisted,
        )
        return persisted

    def _profile_claim_by_id_with_connection(
        self,
        connection: sqlite3.Connection,
        user_id: str,
        claim_id: str,
    ) -> ProfileClaim | None:
        rows = connection.execute(
            """
            SELECT memory_type, content_json FROM memories
            WHERE user_id = ? AND memory_type = ?
            ORDER BY updated_at DESC
            """,
            (user_id, MemoryType.USER_DYNAMICS_PROFILE.value),
        ).fetchall()
        for row in rows:
            profile = _row_to_memory(row)
            if not isinstance(profile, UserDynamicsProfile):
                continue
            for section in ProfileSection:
                for claim in getattr(profile, section.value, []):
                    if claim.id == claim_id:
                        return claim
        return None

    def _dependency_source_with_connection(
        self,
        connection: sqlite3.Connection,
        user_id: str,
        source_id: str,
    ) -> tuple[str, Any] | None:
        source = self._get_memory_with_connection(connection, source_id)
        if source is not None and getattr(source, "user_id", None) == user_id:
            return source.memory_type.value, source
        claim = self._profile_claim_by_id_with_connection(
            connection,
            user_id,
            source_id,
        )
        if claim is not None:
            return "profile_claim", claim
        return None

    def _replace_understanding_dependencies_with_connection(
        self,
        connection: sqlite3.Connection,
        *,
        user_id: str,
        target_kind: str,
        target_key: str,
        source_ids: list[str],
        operation_id: str | None = None,
    ) -> None:
        connection.execute(
            """
            DELETE FROM understanding_dependencies
            WHERE user_id = ? AND store_id = ?
              AND target_kind = ? AND target_key = ?
            """,
            (user_id, self.store_version_id, target_kind, target_key),
        )
        recorded_at = utc_now().isoformat()
        for source_id in dict.fromkeys(
            str(value).strip() for value in source_ids if str(value).strip()
        ):
            resolved = self._dependency_source_with_connection(
                connection,
                user_id,
                source_id,
            )
            if resolved is None:
                continue
            source_kind, source = resolved
            self._save_understanding_dependency_with_connection(
                connection,
                user_id=user_id,
                target_kind=target_kind,
                target_key=target_key,
                source_kind=source_kind,
                source_id=source_id,
                content_fingerprint=content_fingerprint(source),
                eligibility_fingerprint=eligibility_fingerprint(source),
                analysis_version=UPDATE01_ANALYSIS_VERSION,
                operation_id=operation_id,
                recorded_at=recorded_at,
            )

    def _refresh_understanding_dependencies_for_memory_with_connection(
        self,
        connection: sqlite3.Connection,
        node: MemoryRecord,
    ) -> None:
        if isinstance(node, PatternBeliefMemory):
            self._replace_understanding_dependencies_with_connection(
                connection,
                user_id=node.user_id,
                target_kind="pattern",
                target_key=f"pattern:{node.id}",
                source_ids=list(node.evidence_event_ids),
            )
        elif isinstance(node, ResourceMemory):
            self._replace_understanding_dependencies_with_connection(
                connection,
                user_id=node.user_id,
                target_kind="resource",
                target_key=f"resource:{node.id}",
                source_ids=list(node.evidence_event_ids),
            )
        elif isinstance(node, AnswerMemory):
            self._replace_understanding_dependencies_with_connection(
                connection,
                user_id=node.user_id,
                target_kind="answer",
                target_key=f"answer:{node.id}",
                source_ids=[
                    *node.source_event_ids,
                    *node.evidence_event_ids,
                    *node.source_answer_ids,
                    *node.related_pattern_ids,
                ],
            )
        elif isinstance(node, DialogueInsight):
            self._replace_understanding_dependencies_with_connection(
                connection,
                user_id=node.user_id,
                target_kind="insight",
                target_key=f"insight:{node.id}",
                source_ids=list(node.source_event_ids),
            )
        elif isinstance(node, UserDynamicsProfile):
            current_keys: set[str] = set()
            for section in ProfileSection:
                for claim in getattr(node, section.value, []):
                    target_key = f"profile_claim:{claim.id}"
                    current_keys.add(target_key)
                    self._replace_understanding_dependencies_with_connection(
                        connection,
                        user_id=node.user_id,
                        target_kind="profile_claim",
                        target_key=target_key,
                        source_ids=[
                            *claim.evidence_event_ids,
                            *claim.source_memory_ids,
                        ],
                    )
            rows = connection.execute(
                """
                SELECT DISTINCT target_key FROM understanding_dependencies
                WHERE user_id = ? AND store_id = ? AND target_kind = 'profile_claim'
                """,
                (node.user_id, self.store_version_id),
            ).fetchall()
            for row in rows:
                target_key = str(row["target_key"])
                if target_key in current_keys:
                    continue
                connection.execute(
                    """
                    DELETE FROM understanding_dependencies
                    WHERE user_id = ? AND store_id = ?
                      AND target_kind = 'profile_claim' AND target_key = ?
                    """,
                    (node.user_id, self.store_version_id, target_key),
                )

    def _refresh_understanding_dependencies_for_edge_with_connection(
        self,
        connection: sqlite3.Connection,
        edge: Edge,
    ) -> None:
        if edge.edge_type == EdgeType.PATTERN_RESOURCE:
            raw_event_ids = edge.properties.get("evidence_event_ids", [])
            event_ids = raw_event_ids if isinstance(raw_event_ids, list) else []
            relation_ids = sorted((edge.source_id, edge.target_id))
            self._replace_understanding_dependencies_with_connection(
                connection,
                user_id=edge.user_id,
                target_kind="pattern_resource",
                target_key=f"pattern_resource:{','.join(relation_ids)}",
                source_ids=[edge.source_id, edge.target_id, *event_ids],
            )
        elif edge.edge_type in {
            EdgeType.RESOURCE_EFFECTIVE_IN,
            EdgeType.RESOURCE_INEFFECTIVE_IN,
        }:
            relation_ids = sorted((edge.source_id, edge.target_id))
            self._replace_understanding_dependencies_with_connection(
                connection,
                user_id=edge.user_id,
                target_kind="resource_effect",
                target_key=f"resource_effect:{','.join(relation_ids)}",
                source_ids=[edge.source_id, edge.target_id],
            )

    def _sync_profile_sources_with_connection(self, connection: sqlite3.Connection, user_id: str,
                                              *, profile_id: str | None = None) -> None:
        from .profile_sources import profile_source_edges, refresh_profile_sources
        from .promotion import PromotionRepository
        repository = PromotionRepository(self, connection)
        for profile in repository.list_memories(user_id, MemoryType.USER_DYNAMICS_PROFILE):
            if profile_id is not None and profile.id != profile_id:
                continue
            refreshed = refresh_profile_sources(profile, repository.get_memory)
            if refreshed != profile:
                connection.execute("UPDATE memories SET content_json = ? WHERE id = ?",
                                   (refreshed.model_dump_json(), profile.id))
            for edge in profile_source_edges(refreshed, repository.list_edges(user_id, include_rejected=True), repository.get_memory):
                self._save_edge_with_connection(connection, edge)

    def _save_edge_with_connection(
        self,
        connection: sqlite3.Connection,
        edge: Edge,
        *,
        allow_resource_effect_writes: bool = False,
        allow_pattern_resource_writes: bool = False,
    ) -> Edge:
        contract = EdgeContract(
            get_memory=lambda memory_id: self._get_memory_with_connection(
                connection, memory_id
            ),
            store_version_id=self.store_version_id,
            allow_resource_effect_writes=allow_resource_effect_writes,
            allow_pattern_resource_writes=allow_pattern_resource_writes,
        )
        prepared = contract.prepare(edge)
        natural_key = edge_natural_key(prepared)
        existing_row = connection.execute(
            """
            SELECT * FROM graph_edges
            WHERE user_id = ? AND source_id = ? AND target_id = ? AND edge_type = ?
            """,
            natural_key,
        ).fetchone()
        id_row = connection.execute(
            "SELECT * FROM graph_edges WHERE id = ?", (prepared.id,)
        ).fetchone()
        if id_row is not None and (
            id_row["user_id"],
            id_row["source_id"],
            id_row["target_id"],
            id_row["edge_type"],
        ) != (
            natural_key[0],
            natural_key[1],
            natural_key[2],
            str(natural_key[3]),
        ):
            raise ValueError(f"边 ID 已存在且自然键不同: {prepared.id}")

        if existing_row is not None:
            existing = _row_to_edge(existing_row)
            merged = EdgeContract.merge(existing, prepared)
            connection.execute(
                """
                UPDATE graph_edges
                SET status = ?, confidence = ?, properties_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    merged.status.value if isinstance(merged.status, EdgeStatus) else str(merged.status),
                    merged.confidence,
                    json.dumps(merged.properties, ensure_ascii=False),
                    merged.updated_at.isoformat(),
                    existing.id,
                ),
            )
            self._refresh_understanding_dependencies_for_edge_with_connection(
                connection,
                merged,
            )
            return merged

        connection.execute(
            """
            INSERT INTO graph_edges (
                id, user_id, source_id, target_id, edge_type, status,
                confidence, properties_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                prepared.id,
                prepared.user_id,
                prepared.source_id,
                prepared.target_id,
                prepared.edge_type.value,
                prepared.status.value,
                prepared.confidence,
                json.dumps(prepared.properties, ensure_ascii=False),
                prepared.created_at.isoformat(),
                prepared.updated_at.isoformat(),
            ),
        )
        self._refresh_understanding_dependencies_for_edge_with_connection(
            connection,
            prepared,
        )
        return prepared

    @staticmethod
    def _get_memory_with_connection(
        connection: sqlite3.Connection,
        memory_id: str,
    ) -> MemoryRecord | None:
        row = connection.execute(
            "SELECT memory_type, content_json FROM memories WHERE id = ?",
            (memory_id,),
        ).fetchone()
        return _row_to_memory(row) if row else None

    @staticmethod
    def _save_pattern_candidate_review_with_connection(
        connection: sqlite3.Connection,
        review: PatternCandidateReview,
    ) -> PatternCandidateReview:
        connection.execute(
            """
            INSERT INTO pattern_candidate_reviews (
                id, user_id, insight_id, action, event_versions_json,
                analysis_version, pair_fingerprint, cluster_fingerprint,
                reconsideration_reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                review.id,
                review.user_id,
                review.insight_id,
                review.action.value,
                json.dumps(review.event_versions, ensure_ascii=False, sort_keys=True),
                review.analysis_version,
                review.pair_fingerprint,
                review.cluster_fingerprint,
                review.reconsideration_reason,
                review.created_at.isoformat(),
            ),
        )
        return review

    @staticmethod
    def _save_pattern_pair_adjudication_with_connection(
        connection: sqlite3.Connection,
        receipt: PatternPairAdjudicationReceipt,
    ) -> PatternPairAdjudicationReceipt:
        connection.execute(
            """
            INSERT INTO pattern_pair_adjudication_receipts (
                id, user_id, operation_id, analysis_version,
                pair_fingerprint, decision, reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, analysis_version, pair_fingerprint) DO NOTHING
            """,
            (
                receipt.id,
                receipt.user_id,
                receipt.operation_id,
                receipt.analysis_version,
                receipt.pair_fingerprint,
                receipt.decision,
                receipt.reason,
                receipt.created_at.isoformat(),
            ),
        )
        return receipt

    @staticmethod
    def _save_person_mention_with_connection(
        connection: sqlite3.Connection,
        mention: PersonMention,
    ) -> PersonMention:
        connection.execute(
            """
            INSERT INTO person_mentions (
                id, user_id, event_id, mention_type, resolution_status,
                resolved_person_id, content_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                mention_type = excluded.mention_type,
                resolution_status = excluded.resolution_status,
                resolved_person_id = excluded.resolved_person_id,
                content_json = excluded.content_json,
                updated_at = excluded.updated_at
            """,
            (
                mention.id,
                mention.user_id,
                mention.event_id,
                mention.mention_type.value,
                mention.resolution_status.value,
                mention.resolved_person_id,
                mention.model_dump_json(),
                mention.created_at.isoformat(),
                mention.updated_at.isoformat(),
            ),
        )
        return mention

    @staticmethod
    def _save_person_identity_candidate_with_connection(
        connection: sqlite3.Connection,
        candidate: PersonIdentityCandidate,
    ) -> PersonIdentityCandidate:
        existing = connection.execute(
            "SELECT id FROM person_identity_candidates WHERE user_id = ? AND candidate_key = ?",
            (candidate.user_id, candidate.candidate_key),
        ).fetchone()
        if existing:
            candidate = candidate.model_copy(update={"id": existing["id"]})
        connection.execute(
            """
            INSERT INTO person_identity_candidates (
                id, user_id, candidate_key, status, content_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, candidate_key) DO UPDATE SET
                status = excluded.status,
                content_json = excluded.content_json,
                updated_at = excluded.updated_at
            """,
            (
                candidate.id,
                candidate.user_id,
                candidate.candidate_key,
                candidate.status.value,
                candidate.model_dump_json(),
                candidate.created_at.isoformat(),
                candidate.updated_at.isoformat(),
            ),
        )
        return candidate

    @staticmethod
    def _save_person_identity_candidate_review_with_connection(
        connection: sqlite3.Connection,
        review: PersonIdentityCandidateReview,
    ) -> PersonIdentityCandidateReview:
        connection.execute(
            """
            INSERT INTO person_identity_candidate_reviews (
                id, candidate_id, user_id, action, idempotency_key,
                payload_fingerprint, normalized_payload_json,
                candidate_snapshot_json, mention_ids_json, person_ids_json,
                edge_ids_json, result_snapshot_json, reviewed_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                review.id,
                review.candidate_id,
                review.user_id,
                review.action.value,
                review.idempotency_key,
                review.payload_fingerprint,
                json.dumps(review.normalized_payload, ensure_ascii=False, sort_keys=True),
                json.dumps(review.candidate_snapshot, ensure_ascii=False, sort_keys=True),
                json.dumps(review.mention_ids, ensure_ascii=False),
                json.dumps(review.person_ids, ensure_ascii=False),
                json.dumps(review.edge_ids, ensure_ascii=False),
                json.dumps(review.result_snapshot, ensure_ascii=False, sort_keys=True),
                review.reviewed_by,
                review.created_at.isoformat(),
            ),
        )
        return review

    @staticmethod
    def _save_person_identity_suppression_with_connection(
        connection: sqlite3.Connection,
        suppression: PersonIdentitySuppression,
    ) -> PersonIdentitySuppression:
        connection.execute(
            """
            INSERT INTO person_identity_suppressions (
                id, store_id, user_id, source_candidate_id, normalized_text,
                active, content_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                active = excluded.active,
                content_json = excluded.content_json,
                updated_at = excluded.updated_at
            """,
            (
                suppression.id,
                suppression.store_id,
                suppression.user_id,
                suppression.source_candidate_id,
                suppression.normalized_text,
                1 if suppression.active else 0,
                suppression.model_dump_json(),
                suppression.created_at.isoformat(),
                suppression.reversed_at.isoformat()
                if suppression.reversed_at
                else suppression.created_at.isoformat(),
            ),
        )
        return suppression

    @staticmethod
    def _save_identity_postprocess_job_with_connection(
        connection: sqlite3.Connection,
        job: IdentityPostprocessJob,
    ) -> IdentityPostprocessJob:
        connection.execute(
            """
            INSERT INTO identity_postprocess_jobs (
                id, user_id, event_id, identity_event_version,
                extraction_policy_version, status, attempt_count,
                next_retry_at, content_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                status = excluded.status,
                attempt_count = excluded.attempt_count,
                next_retry_at = excluded.next_retry_at,
                content_json = excluded.content_json,
                updated_at = excluded.updated_at
            """,
            (
                job.id,
                job.user_id,
                job.event_id,
                job.identity_event_version,
                job.extraction_policy_version,
                job.status.value,
                job.attempt_count,
                job.next_retry_at.isoformat() if job.next_retry_at else None,
                job.model_dump_json(),
                job.created_at.isoformat(),
                job.updated_at.isoformat(),
            ),
        )
        return job

    @staticmethod
    def _job_from_row(row: sqlite3.Row) -> IdentityPostprocessJob:
        return IdentityPostprocessJob.model_validate(json.loads(row["content_json"]))

    def create_identity_postprocess_job(
        self,
        job: IdentityPostprocessJob,
        *,
        operation_guard: dict[str, Any] | None = None,
    ) -> IdentityPostprocessJob:
        """Create one versioned job and supersede unfinished older versions."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if operation_guard is not None:
                self._validate_extraction_operation_with_connection(
                    connection,
                    operation_guard,
                )
            existing_row = connection.execute(
                """
                SELECT content_json FROM identity_postprocess_jobs
                WHERE user_id = ? AND event_id = ?
                  AND identity_event_version = ?
                  AND extraction_policy_version = ?
                """,
                (
                    job.user_id,
                    job.event_id,
                    job.identity_event_version,
                    job.extraction_policy_version,
                ),
            ).fetchone()
            if existing_row is not None:
                return self._job_from_row(existing_row)

            now = utc_now()
            old_rows = connection.execute(
                """
                SELECT content_json FROM identity_postprocess_jobs
                WHERE user_id = ? AND event_id = ?
                  AND identity_event_version != ?
                  AND status IN (?, ?, ?)
                """,
                (
                    job.user_id,
                    job.event_id,
                    job.identity_event_version,
                    IdentityPostprocessJobStatus.PENDING.value,
                    IdentityPostprocessJobStatus.RUNNING.value,
                    IdentityPostprocessJobStatus.FAILED.value,
                ),
            ).fetchall()
            for old_row in old_rows:
                old_job = self._job_from_row(old_row)
                superseded = old_job.model_copy(
                    update={
                        "status": IdentityPostprocessJobStatus.SUPERSEDED,
                        "last_error": "identity_event_version superseded by a newer event input",
                        "next_retry_at": None,
                        "finished_at": now,
                        "updated_at": now,
                    }
                )
                self._save_identity_postprocess_job_with_connection(connection, superseded)
            self._save_identity_postprocess_job_with_connection(connection, job)
            return job

    def get_identity_postprocess_job(self, job_id: str) -> IdentityPostprocessJob | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT content_json FROM identity_postprocess_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return self._job_from_row(row) if row else None

    def list_identity_postprocess_jobs(
        self,
        user_id: str,
        *,
        event_id: str | None = None,
        status: IdentityPostprocessJobStatus | None = None,
        limit: int = 100,
    ) -> list[IdentityPostprocessJob]:
        clauses = ["user_id = ?"]
        values: list[Any] = [user_id]
        if event_id:
            clauses.append("event_id = ?")
            values.append(event_id)
        if status:
            clauses.append("status = ?")
            values.append(status.value)
        values.append(max(1, min(int(limit), 500)))
        query = (
            "SELECT content_json FROM identity_postprocess_jobs WHERE "
            + " AND ".join(clauses)
            + " ORDER BY updated_at DESC LIMIT ?"
        )
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [self._job_from_row(row) for row in rows]

    def claim_identity_postprocess_job(
        self,
        job_id: str,
        *,
        expected_event_version: str | None = None,
        force: bool = False,
        claim_token: str | None = None,
        operation_guard: dict[str, Any] | None = None,
    ) -> IdentityPostprocessJob | None:
        """Claim a pending/retryable job after a version compare-and-set."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if operation_guard is not None:
                self._validate_extraction_operation_with_connection(
                    connection,
                    operation_guard,
                )
            row = connection.execute(
                "SELECT * FROM identity_postprocess_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                return None
            job = self._job_from_row(row)
            # A completed attempt remains immutable audit history even after a
            # later event version is created.  Only unfinished work can be
            # converted to SUPERSEDED by the version CAS below.
            if job.status == IdentityPostprocessJobStatus.SUCCEEDED:
                return job
            if job.status == IdentityPostprocessJobStatus.SUPERSEDED:
                return job
            event_row = connection.execute(
                "SELECT * FROM memories WHERE id = ? AND user_id = ?",
                (job.event_id, job.user_id),
            ).fetchone()
            event = _row_to_memory(event_row) if event_row else None
            current_version = (
                current_identity_event_version(event)
                if isinstance(event, EventMemory)
                else None
            )
            expected = expected_event_version or job.identity_event_version
            if current_version != expected or job.identity_event_version != expected:
                superseded = job.model_copy(
                    update={
                        "status": IdentityPostprocessJobStatus.SUPERSEDED,
                        "last_error": "identity_event_version no longer matches the saved event",
                        "next_retry_at": None,
                        "finished_at": utc_now(),
                        "updated_at": utc_now(),
                    }
                )
                self._save_identity_postprocess_job_with_connection(connection, superseded)
                return superseded
            if job.status == IdentityPostprocessJobStatus.RUNNING:
                if claim_token and claim_token == job.claim_token:
                    return job
                return job
            if job.status not in {
                IdentityPostprocessJobStatus.PENDING,
                IdentityPostprocessJobStatus.FAILED,
            }:
                return job
            if (
                not force
                and job.next_retry_at is not None
                and job.next_retry_at > utc_now()
            ):
                return job
            now = utc_now()
            claimed = job.model_copy(
                update={
                    "status": IdentityPostprocessJobStatus.RUNNING,
                    "attempt_count": job.attempt_count + 1,
                    "last_error": None,
                    "next_retry_at": None,
                    "claimed_at": now,
                    "claim_token": claim_token or str(uuid4()),
                    "finished_at": None,
                    "updated_at": now,
                }
            )
            self._save_identity_postprocess_job_with_connection(connection, claimed)
            return claimed

    def update_identity_postprocess_job(
        self,
        job_id: str,
        *,
        status: IdentityPostprocessJobStatus,
        last_error: str | None = None,
        next_retry_at: datetime | None = None,
        expected_claim_token: str | None = None,
        expected_status: IdentityPostprocessJobStatus | None = None,
        operation_guard: dict[str, Any] | None = None,
    ) -> IdentityPostprocessJob | None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if operation_guard is not None:
                self._validate_extraction_operation_with_connection(
                    connection,
                    operation_guard,
                )
            row = connection.execute(
                "SELECT content_json FROM identity_postprocess_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                return None
            job = self._job_from_row(row)
            if (
                expected_claim_token is not None
                and job.claim_token != expected_claim_token
            ) or (
                expected_status is not None
                and job.status != expected_status
            ):
                return job
            now = utc_now()
            updated = job.model_copy(
                update={
                    "status": status,
                    "last_error": last_error,
                    "next_retry_at": next_retry_at,
                    "finished_at": now
                    if status
                    in {
                        IdentityPostprocessJobStatus.SUCCEEDED,
                        IdentityPostprocessJobStatus.FAILED,
                        IdentityPostprocessJobStatus.SUPERSEDED,
                    }
                    else None,
                    "updated_at": now,
                }
            )
            self._save_identity_postprocess_job_with_connection(connection, updated)
            return updated

    def save_identity_transaction(
        self,
        *,
        memories: list[MemoryRecord] | None = None,
        mentions: list[PersonMention] | None = None,
        candidates: list[PersonIdentityCandidate] | None = None,
        candidate_reviews: list[PersonIdentityCandidateReview] | None = None,
        suppressions: list[PersonIdentitySuppression] | None = None,
        edges: list[Edge] | None = None,
        identity_candidate_id: str | None = None,
        identity_candidate_expected_status: PersonIdentityCandidateStatus | None = None,
        identity_candidate_cas: list[tuple[str, PersonIdentityCandidateStatus]] | None = None,
        identity_event_expected_status: EventStatus | None = None,
        identity_event_expected_updated_at: datetime | None = None,
        identity_event_cas: list[tuple[str, EventStatus, datetime]] | None = None,
        identity_mention_cas: list[
            tuple[str, PersonMentionResolutionStatus, datetime]
        ] | None = None,
        identity_job_id: str | None = None,
        identity_event_id: str | None = None,
        identity_event_version: str | None = None,
        identity_job_status: IdentityPostprocessJobStatus | None = None,
        identity_job_error: str | None = None,
        identity_job_next_retry_at: datetime | None = None,
        operation_guard: dict[str, Any] | None = None,
    ) -> bool:
        """Persist one identity command across all affected local tables."""

        pending_memories = memories or []
        pending_mentions = mentions or []
        pending_candidates = candidates or []
        pending_candidate_reviews = candidate_reviews or []
        pending_suppressions = suppressions or []
        pending_edges = edges or []
        if not any(
            (
                pending_memories,
                pending_mentions,
                pending_candidates,
                pending_candidate_reviews,
                pending_suppressions,
                pending_edges,
                identity_job_id,
            )
        ):
            return True
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if operation_guard is not None:
                self._validate_extraction_operation_with_connection(
                    connection,
                    operation_guard,
                )
            for review in pending_candidate_reviews:
                existing_review = connection.execute(
                    """
                    SELECT candidate_id, payload_fingerprint FROM person_identity_candidate_reviews
                    WHERE user_id = ? AND idempotency_key = ?
                    """,
                    (review.user_id, review.idempotency_key),
                ).fetchone()
                if existing_review is not None:
                    if existing_review["candidate_id"] != review.candidate_id:
                        raise ValueError("幂等键已用于其他身份候选")
                    if existing_review["payload_fingerprint"] != review.payload_fingerprint:
                        raise ValueError("幂等键冲突：相同幂等键对应了不同的身份审核内容")
                    # Another worker committed this exact command while the
                    # caller was assembling its snapshot.  Do not replay its
                    # stale memory/edge writes; the workflow will return the
                    # immutable result snapshot instead.
                    connection.rollback()
                    return False
            candidate_cas = list(identity_candidate_cas or [])
            if identity_candidate_id and identity_candidate_expected_status is not None:
                candidate_cas.append(
                    (identity_candidate_id, identity_candidate_expected_status)
                )
            for candidate_id, expected_status in candidate_cas:
                candidate_row = connection.execute(
                    "SELECT status FROM person_identity_candidates WHERE id = ?",
                    (candidate_id,),
                ).fetchone()
                if candidate_row is None:
                    raise ValueError("身份候选不存在")
                if candidate_row["status"] != expected_status.value:
                    connection.rollback()
                    return False
            event_cas = list(identity_event_cas or [])
            if identity_event_expected_status is not None or identity_event_expected_updated_at is not None:
                if not identity_event_id:
                    raise ValueError("事件 CAS 缺少事件 ID")
                if identity_event_expected_status is None or identity_event_expected_updated_at is None:
                    raise ValueError("事件 CAS 必须同时提供状态和更新时间")
                event_cas.append(
                    (
                        identity_event_id,
                        identity_event_expected_status,
                        identity_event_expected_updated_at,
                    )
                )
            for event_id, expected_status, expected_updated_at in event_cas:
                event_row = connection.execute(
                    "SELECT memory_type, content_json FROM memories WHERE id = ?",
                    (event_id,),
                ).fetchone()
                current_event = _row_to_memory(event_row) if event_row else None
                if not isinstance(current_event, EventMemory):
                    raise ValueError("事件不存在")
                if (
                    current_event.status != expected_status
                ) or (
                    current_event.updated_at != expected_updated_at
                ):
                    connection.rollback()
                    return False
            for mention_id, expected_status, expected_updated_at in identity_mention_cas or []:
                mention_row = connection.execute(
                    "SELECT content_json FROM person_mentions WHERE id = ?",
                    (mention_id,),
                ).fetchone()
                current_mention = (
                    PersonMention.model_validate(json.loads(mention_row["content_json"]))
                    if mention_row
                    else None
                )
                if not isinstance(current_mention, PersonMention):
                    raise ValueError("人物提及不存在")
                if (
                    current_mention.resolution_status != expected_status
                    or current_mention.updated_at != expected_updated_at
                ):
                    connection.rollback()
                    return False
            if identity_job_id:
                job_row = connection.execute(
                    "SELECT content_json FROM identity_postprocess_jobs WHERE id = ?",
                    (identity_job_id,),
                ).fetchone()
                if job_row is None:
                    raise ValueError("人物后处理任务不存在")
                job = self._job_from_row(job_row)
                event_id = identity_event_id or job.event_id
                event_row = connection.execute(
                    "SELECT * FROM memories WHERE id = ? AND user_id = ?",
                    (event_id, job.user_id),
                ).fetchone()
                event = _row_to_memory(event_row) if event_row else None
                current_version = (
                    current_identity_event_version(event)
                    if isinstance(event, EventMemory)
                    else None
                )
                expected_version = identity_event_version or job.identity_event_version
                if (
                    job.identity_event_version != expected_version
                    or current_version != expected_version
                    or job.status != IdentityPostprocessJobStatus.RUNNING
                ):
                    superseded = job.model_copy(
                        update={
                            "status": IdentityPostprocessJobStatus.SUPERSEDED,
                            "last_error": "identity_event_version changed before identity commit",
                            "next_retry_at": None,
                            "finished_at": utc_now(),
                            "updated_at": utc_now(),
                        }
                    )
                    self._save_identity_postprocess_job_with_connection(connection, superseded)
                    return False
            for memory in pending_memories:
                self._save_memory_with_connection(connection, memory)
            for mention in pending_mentions:
                self._save_person_mention_with_connection(connection, mention)
            for candidate in pending_candidates:
                self._save_person_identity_candidate_with_connection(connection, candidate)
            for review in pending_candidate_reviews:
                self._save_person_identity_candidate_review_with_connection(connection, review)
            for suppression in pending_suppressions:
                self._save_person_identity_suppression_with_connection(
                    connection,
                    suppression,
                )
            for edge in pending_edges:
                self._save_edge_with_connection(connection, edge)
            if identity_job_id and identity_job_status:
                job_row = connection.execute(
                    "SELECT content_json FROM identity_postprocess_jobs WHERE id = ?",
                    (identity_job_id,),
                ).fetchone()
                if job_row is not None:
                    job = self._job_from_row(job_row)
                    now = utc_now()
                    updated_job = job.model_copy(
                        update={
                            "status": identity_job_status,
                            "last_error": identity_job_error,
                            "next_retry_at": identity_job_next_retry_at,
                            "finished_at": now
                            if identity_job_status
                            in {
                                IdentityPostprocessJobStatus.SUCCEEDED,
                                IdentityPostprocessJobStatus.FAILED,
                                IdentityPostprocessJobStatus.SUPERSEDED,
                            }
                            else None,
                            "updated_at": now,
                        }
                    )
                    self._save_identity_postprocess_job_with_connection(connection, updated_job)
        return True

    def save_identity_event_input(
        self,
        event: EventMemory,
        *,
        expected_updated_at: datetime,
        expected_identity_event_version: str,
        operation_guard: dict[str, Any] | None = None,
    ) -> tuple[EventMemory, bool]:
        """Save replay metadata only if the caller's event snapshot is current."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if operation_guard is not None:
                self._validate_extraction_operation_with_connection(
                    connection,
                    operation_guard,
                )
            row = connection.execute(
                "SELECT * FROM memories WHERE id = ? AND user_id = ?",
                (event.id, event.user_id),
            ).fetchone()
            current = _row_to_memory(row) if row else None
            if not isinstance(current, EventMemory):
                raise ValueError("人物后处理关联事件不存在")
            if (
                current.updated_at != expected_updated_at
                or current_identity_event_version(current) != expected_identity_event_version
            ):
                return current, False
            self._save_memory_with_connection(connection, event)
            return event, True

    def _extraction_operation_from_row(
        self,
        row: sqlite3.Row,
        *,
        include_input: bool = True,
    ) -> dict[str, Any]:
        progress = json.loads(row["progress_json"] or "{}")
        revisions = dict(progress.get("source_revisions") or {})
        operation: dict[str, Any] = {
            "id": row["id"],
            "operation_id": row["id"],
            "user_id": row["user_id"],
            "store_id": row["store_id"],
            "draft_id": row["draft_id"],
            "status": row["status"],
            "claim_token": row["claim_token"],
            "progress": progress,
            "error": json.loads(row["error_json"]) if row["error_json"] else None,
            "lease_expires_at": row["lease_expires_at"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "completed_at": row["completed_at"],
            "sources": [
                {"source_id": str(source_id), "revision": str(revision)}
                for source_id, revision in sorted(revisions.items())
            ],
        }
        if include_input:
            operation["input"] = json.loads(row["input_json"] or "{}")
        return operation

    @staticmethod
    def _operation_lease_expired(value: str, *, now: str | None = None) -> bool:
        try:
            current = datetime.fromisoformat(now or utc_now_text())
            expires = datetime.fromisoformat(value)
        except (TypeError, ValueError):
            return True
        return expires <= current

    @staticmethod
    def _outbound_operation_lease_expired(
        value: str | None,
        *,
        now: str,
        lease_seconds: int,
    ) -> bool:
        try:
            current = datetime.fromisoformat(str(now).replace("Z", "+00:00"))
            started = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if current.tzinfo is None:
                current = current.replace(tzinfo=timezone.utc)
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return True
        return (current - started).total_seconds() >= max(1, int(lease_seconds))

    def _reap_expired_extraction_operations_with_connection(
        self,
        connection: sqlite3.Connection,
        *,
        now: str | None = None,
    ) -> list[str]:
        now = now or utc_now_text()
        rows = connection.execute(
            "SELECT * FROM extraction_operations "
            "WHERE status = 'running' AND lease_expires_at <= ?",
            (now,),
        ).fetchall()
        interrupted: list[str] = []
        for row in rows:
            operation_id = str(row["id"])
            progress = json.loads(row["progress_json"] or "{}")
            error = {
                "error_code": "lease_expired",
                "message": "提取租约已过期，操作已中断",
            }
            connection.execute(
                """
                UPDATE extraction_operations
                SET status = 'interrupted', error_json = ?,
                    updated_at = ?, completed_at = ?
                WHERE id = ? AND status = 'running' AND claim_token = ?
                """,
                (
                    json.dumps(error, ensure_ascii=False, sort_keys=True),
                    now,
                    now,
                    operation_id,
                    row["claim_token"],
                ),
            )
            connection.execute(
                """
                DELETE FROM source_archive_claims
                WHERE operation_id = ? AND claim_token = ?
                """,
                (operation_id, row["claim_token"]),
            )
            progress["interrupted"] = True
            connection.execute(
                "UPDATE extraction_operations SET progress_json = ? WHERE id = ?",
                (json.dumps(progress, ensure_ascii=False, sort_keys=True), operation_id),
            )
            interrupted.append(operation_id)
        return interrupted

    def reap_expired_extraction_operations(self) -> list[str]:
        try:
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                return self._reap_expired_extraction_operations_with_connection(connection)
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return []
            raise

    def _validate_source_snapshots_with_connection(
        self,
        connection: sqlite3.Connection,
        *,
        user_id: str,
        snapshots: list[SourceRevisionSnapshot],
    ) -> None:
        for snapshot in snapshots:
            row = connection.execute(
                "SELECT memory_type, content_json FROM memories "
                "WHERE id = ? AND user_id = ?",
                (snapshot.source_id, user_id),
            ).fetchone()
            current = _row_to_memory(row) if row else None
            if not isinstance(current, EventMemory):
                raise StaleSourceError("原始档案不存在或已不属于当前用户")
            if source_revision(current) != snapshot.revision:
                raise StaleSourceError()

    def claim_extraction_sources(
        self,
        *,
        user_id: str,
        store_id: str,
        source_snapshots: list[SourceRevisionSnapshot],
        draft_id: str | None = None,
        input_payload: dict[str, Any] | None = None,
        lease_seconds: int = DEFAULT_OPERATION_LEASE_SECONDS,
    ) -> dict[str, Any]:
        """Create one operation and all source claims in one SQLite transaction."""

        if not source_snapshots:
            raise ValueError("至少需要一个原始档案")
        unique: dict[str, SourceRevisionSnapshot] = {
            snapshot.source_id: snapshot for snapshot in source_snapshots
        }
        snapshots = list(unique.values())
        operation_id = new_operation_id()
        claim_token = new_claim_token()
        now = utc_now_text()
        expires = lease_expiry(lease_seconds)
        input_value = {
            "version": OPERATION_INPUT_VERSION,
            "draft_id": draft_id,
            "source_revisions": [snapshot.as_dict() for snapshot in snapshots],
            **(input_payload or {}),
        }
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._reap_expired_extraction_operations_with_connection(connection, now=now)
            self._validate_source_snapshots_with_connection(
                connection,
                user_id=user_id,
                snapshots=snapshots,
            )
            for snapshot in snapshots:
                busy = connection.execute(
                    """
                    SELECT c.operation_id, o.store_id, c.lease_expires_at
                    FROM source_archive_claims AS c
                    JOIN extraction_operations AS o ON o.id = c.operation_id
                    WHERE c.user_id = ? AND c.source_archive_id = ?
                      AND c.lease_expires_at > ? AND o.status = 'running'
                    """,
                    (user_id, snapshot.source_id, now),
                ).fetchone()
                if busy is not None:
                    raise SourceBusyError(
                        operation_id=str(busy["operation_id"]),
                        store_id=str(busy["store_id"]),
                        lease_expires_at=str(busy["lease_expires_at"]),
                    )
            progress = {
                "mode": str((input_payload or {}).get("mode") or "initial"),
                "source_ids": [snapshot.source_id for snapshot in snapshots],
                "source_revisions": {
                    snapshot.source_id: snapshot.revision for snapshot in snapshots
                },
                "completed_batches": [],
                "failed_batches": [],
                "unprocessed_batches": [],
            }
            connection.execute(
                """
                INSERT INTO extraction_operations (
                    id, user_id, store_id, draft_id, status, claim_token,
                    input_json, progress_json, error_json, lease_expires_at,
                    created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, 'running', ?, ?, ?, NULL, ?, ?, ?, NULL)
                """,
                (
                    operation_id,
                    user_id,
                    store_id,
                    draft_id,
                    claim_token,
                    json.dumps(input_value, ensure_ascii=False, sort_keys=True),
                    json.dumps(progress, ensure_ascii=False, sort_keys=True),
                    expires,
                    now,
                    now,
                ),
            )
            for snapshot in snapshots:
                connection.execute(
                    """
                    INSERT INTO source_archive_claims (
                        user_id, source_archive_id, operation_id, source_revision,
                        claim_token, lease_expires_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id,
                        snapshot.source_id,
                        operation_id,
                        snapshot.revision,
                        claim_token,
                        expires,
                        now,
                        now,
                    ),
                )
            row = connection.execute(
                "SELECT * FROM extraction_operations WHERE id = ?",
                (operation_id,),
            ).fetchone()
            assert row is not None
            return self._extraction_operation_from_row(row)

    def get_extraction_operation(
        self,
        operation_id: str,
        user_id: str,
        *,
        store_id: str | None = None,
        include_input: bool = False,
    ) -> dict[str, Any] | None:
        try:
            with self._connect() as connection:
                if not self._read_only:
                    connection.execute("BEGIN IMMEDIATE")
                    self._reap_expired_extraction_operations_with_connection(connection)
                row = connection.execute(
                    """
                    SELECT * FROM extraction_operations
                    WHERE id = ? AND user_id = ?
                      AND (? IS NULL OR store_id = ?)
                    """,
                    (operation_id, user_id, store_id, store_id),
                ).fetchone()
                if row is None:
                    return None
                operation = self._extraction_operation_from_row(
                    row,
                    include_input=include_input,
                )
                claims = connection.execute(
                    """
                    SELECT source_archive_id, source_revision
                    FROM source_archive_claims
                    WHERE operation_id = ? AND claim_token = ?
                    ORDER BY source_archive_id
                    """,
                    (operation_id, row["claim_token"]),
                ).fetchall()
                if claims:
                    operation["sources"] = [
                        {"source_id": item["source_archive_id"], "revision": item["source_revision"]}
                        for item in claims
                    ]
                return operation
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return None
            raise

    def list_extraction_operations(
        self,
        user_id: str,
        *,
        store_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses = ["user_id = ?"]
        values: list[Any] = [user_id]
        if store_id:
            clauses.append("store_id = ?")
            values.append(store_id)
        if status:
            clauses.append("status = ?")
            values.append(status)
        values.append(max(1, min(int(limit), 200)))
        try:
            with self._connect() as connection:
                if not self._read_only:
                    connection.execute("BEGIN IMMEDIATE")
                    self._reap_expired_extraction_operations_with_connection(connection)
                rows = connection.execute(
                    "SELECT * FROM extraction_operations WHERE "
                    + " AND ".join(clauses)
                    + " ORDER BY created_at DESC LIMIT ?",
                    (*values,),
                ).fetchall()
                return [
                    self._extraction_operation_from_row(row, include_input=False)
                    for row in rows
                ]
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return []
            raise

    def active_source_archive_claims(
        self,
        user_id: str,
        *,
        cleanup_expired: bool = True,
        include_source_revision: bool = False,
    ) -> dict[str, dict[str, str]]:
        try:
            with self._connect() as connection:
                now = utc_now_text()
                if cleanup_expired and not self._read_only:
                    connection.execute("BEGIN IMMEDIATE")
                    self._reap_expired_extraction_operations_with_connection(
                        connection,
                        now=now,
                    )
                rows = connection.execute(
                    """
                    SELECT c.source_archive_id, c.operation_id, c.source_revision,
                           o.store_id, c.lease_expires_at, o.progress_json
                    FROM source_archive_claims AS c
                    JOIN extraction_operations AS o ON o.id = c.operation_id
                    WHERE c.user_id = ? AND c.lease_expires_at > ? AND o.status = 'running'
                    """,
                    (user_id, now),
                ).fetchall()
                claims: dict[str, dict[str, str]] = {}
                for row in rows:
                    progress = json.loads(row["progress_json"] or "{}")
                    claim = {
                        "operation_id": str(row["operation_id"]),
                        "store_id": str(row["store_id"]),
                        "lease_expires_at": str(row["lease_expires_at"]),
                    }
                    if include_source_revision:
                        claim["source_revision"] = str(row["source_revision"])
                    mode = str(progress.get("mode") or "").strip()
                    if mode:
                        claim["mode"] = mode
                    claims[str(row["source_archive_id"])] = claim
                return claims
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return {}
            raise

    def active_source_archive_claim_ids(self, user_id: str) -> set[str]:
        return set(self.active_source_archive_claims(user_id))

    @staticmethod
    def _dsh_settings_projection(
        *,
        user_id: str,
        store_id: str,
        host_scope_id: str,
        enabled: bool = False,
        generation: int = 0,
        enabled_at: str | None = None,
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        semantic = {
            "enabled": bool(enabled),
            "generation": int(generation),
            "enabled_at": enabled_at,
        }
        revision = hashlib.sha256(
            json.dumps(
                semantic,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return {
            "schema": "psy-memory-dsh-settings/v1",
            "user_id": user_id,
            "store_id": store_id,
            "host_scope_id": host_scope_id,
            "auto_organize": {
                **semantic,
                "revision": revision,
                "updated_at": updated_at,
            },
        }

    def get_dsh_organization_settings(
        self,
        *,
        user_id: str,
        store_id: str,
        host_scope_id: str,
    ) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM dsh_organization_settings
                WHERE user_id = ? AND store_id = ? AND host_scope_id = ?
                """,
                (user_id, store_id, host_scope_id),
            ).fetchone()
        if row is None:
            return self._dsh_settings_projection(
                user_id=user_id,
                store_id=store_id,
                host_scope_id=host_scope_id,
            )
        return self._dsh_settings_projection(
            user_id=user_id,
            store_id=store_id,
            host_scope_id=host_scope_id,
            enabled=bool(row["enabled"]),
            generation=int(row["generation"]),
            enabled_at=row["enabled_at"],
            updated_at=row["updated_at"],
        )

    def set_dsh_organization_settings(
        self,
        *,
        user_id: str,
        store_id: str,
        host_scope_id: str,
        enabled: bool,
        command_id: str,
        expected_revision: str,
        now: str,
    ) -> tuple[dict[str, Any], CommandReceipt, bool]:
        semantic_payload = {
            "command_type": "dsh.organization_settings",
            "store_id": store_id,
            "host_scope_id": host_scope_id,
            "enabled": bool(enabled),
        }
        payload_fingerprint = command_fingerprint(semantic_payload)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """
                SELECT payload_fingerprint, result_snapshot_json, receipt_json
                FROM domain_command_records
                WHERE user_id = ? AND command_id = ?
                """,
                (user_id, command_id),
            ).fetchone()
            if existing is not None:
                if existing["payload_fingerprint"] != payload_fingerprint:
                    raise DomainIdempotencyConflict()
                stored_receipt = json.loads(existing["receipt_json"])
                receipt = CommandReceipt(
                    command_id=command_id,
                    status=CommandStatus.REPLAYED,
                    entity_revision=str(stored_receipt["entity_revision"]),
                    store_id=str(stored_receipt["store_id"]),
                    invalidations=tuple(stored_receipt.get("invalidations") or ()),
                    operation_id=stored_receipt.get("operation_id"),
                )
                return json.loads(existing["result_snapshot_json"]), receipt, True

            row = connection.execute(
                """
                SELECT * FROM dsh_organization_settings
                WHERE user_id = ? AND store_id = ? AND host_scope_id = ?
                """,
                (user_id, store_id, host_scope_id),
            ).fetchone()
            current = self._dsh_settings_projection(
                user_id=user_id,
                store_id=store_id,
                host_scope_id=host_scope_id,
                enabled=bool(row["enabled"]) if row is not None else False,
                generation=int(row["generation"]) if row is not None else 0,
                enabled_at=row["enabled_at"] if row is not None else None,
                updated_at=row["updated_at"] if row is not None else None,
            )
            if expected_revision != current["auto_organize"]["revision"]:
                raise DomainRevisionConflict(
                    details={
                        "latest": current,
                        "draft": {"expected_revision": expected_revision},
                    }
                )

            current_enabled = bool(current["auto_organize"]["enabled"])
            generation = int(current["auto_organize"]["generation"])
            enabled_at = current["auto_organize"]["enabled_at"]
            if current_enabled != bool(enabled):
                generation += 1
                enabled_at = now if enabled else None
            created_at = row["created_at"] if row is not None else now
            connection.execute(
                """
                INSERT INTO dsh_organization_settings (
                    user_id, store_id, host_scope_id, enabled, generation,
                    enabled_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, store_id, host_scope_id) DO UPDATE SET
                    enabled = excluded.enabled,
                    generation = excluded.generation,
                    enabled_at = excluded.enabled_at,
                    updated_at = excluded.updated_at
                """,
                (
                    user_id,
                    store_id,
                    host_scope_id,
                    int(bool(enabled)),
                    generation,
                    enabled_at,
                    created_at,
                    now,
                ),
            )
            result = self._dsh_settings_projection(
                user_id=user_id,
                store_id=store_id,
                host_scope_id=host_scope_id,
                enabled=bool(enabled),
                generation=generation,
                enabled_at=enabled_at,
                updated_at=now,
            )
            receipt = CommandReceipt(
                command_id=command_id,
                status=CommandStatus.APPLIED,
                entity_revision=result["auto_organize"]["revision"],
                store_id=store_id,
            )
            connection.execute(
                """
                INSERT INTO domain_command_records (
                    id, user_id, store_id, command_id, command_type, subject_id,
                    payload_fingerprint, before_snapshot_json,
                    result_snapshot_json, receipt_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid4()),
                    user_id,
                    store_id,
                    command_id,
                    "dsh.organization_settings",
                    host_scope_id,
                    payload_fingerprint,
                    json.dumps(current, ensure_ascii=False, sort_keys=True),
                    json.dumps(result, ensure_ascii=False, sort_keys=True),
                    json.dumps(receipt.as_dict(), ensure_ascii=False, sort_keys=True),
                    now,
                ),
            )
            return result, receipt, False

    @staticmethod
    def _dsh_write_task_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "user_id": str(row["user_id"]),
            "store_id": str(row["store_id"]),
            "host_scope_id": str(row["host_scope_id"]),
            "trigger": str(row["trigger_kind"]),
            "idempotency_key": str(row["idempotency_key"]),
            "payload_fingerprint": str(row["payload_fingerprint"]),
            "settings_generation": row["settings_generation"],
            "conversation_id": str(row["conversation_id"]),
            "conversation_created_at": str(row["conversation_created_at"]),
            "user_message_id": str(row["user_message_id"]),
            "through_seq": row["through_seq"],
            "source_text_sha256": str(row["source_text_sha256"]),
            "source_archive_id": str(row["source_archive_id"]),
            "source_revision": str(row["source_revision"]),
            "extract_requested": bool(row["extract_requested"]),
            "extraction_operation_id": row["extraction_operation_id"],
            "status": str(row["status"]),
            "error": json.loads(row["error_json"]) if row["error_json"] else None,
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def create_dsh_write_task_with_source(
        self,
        *,
        task: dict[str, Any],
        source: EventMemory,
        archive_identity: str,
        normalized_text: str,
        expected_source_revision: str | None = None,
    ) -> tuple[dict[str, Any], EventMemory, bool]:
        """Atomically deduplicate one DSH request and persist its exact source."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """
                SELECT * FROM dsh_write_tasks
                WHERE user_id = ? AND store_id = ? AND idempotency_key = ?
                """,
                (task["user_id"], task["store_id"], task["idempotency_key"]),
            ).fetchone()
            if existing is not None:
                if existing["payload_fingerprint"] != task["payload_fingerprint"]:
                    raise DomainIdempotencyConflict()
                persisted = self._get_memory_with_connection(
                    connection,
                    str(existing["source_archive_id"]),
                )
                if not isinstance(persisted, EventMemory):
                    raise DomainStateConflict("DSH写入任务的原始档案不存在")
                return self._dsh_write_task_from_row(existing), persisted, True

            if task["trigger"] == "auto_organize":
                settings = connection.execute(
                    """
                    SELECT * FROM dsh_organization_settings
                    WHERE user_id = ? AND store_id = ? AND host_scope_id = ?
                    """,
                    (task["user_id"], task["store_id"], task["host_scope_id"]),
                ).fetchone()
                if settings is None or not bool(settings["enabled"]):
                    raise DomainStateConflict("自动整理尚未开启")
                if int(settings["generation"]) != int(task["settings_generation"]):
                    raise DomainRevisionConflict("自动整理设置已变化，请刷新后重试")
                enabled_at = datetime.fromisoformat(
                    str(settings["enabled_at"]).replace("Z", "+00:00")
                )
                conversation_created_at = datetime.fromisoformat(
                    str(task["conversation_created_at"]).replace("Z", "+00:00")
                )
                if enabled_at.tzinfo is None:
                    enabled_at = enabled_at.replace(tzinfo=timezone.utc)
                if conversation_created_at.tzinfo is None:
                    conversation_created_at = conversation_created_at.replace(
                        tzinfo=timezone.utc
                    )
                if conversation_created_at < enabled_at:
                    raise DomainStateConflict("只会整理开启后新建的DSH对话")

            if expected_source_revision is not None:
                saved = self._get_memory_with_connection(connection, source.id)
                if (
                    not isinstance(saved, EventMemory)
                    or saved.user_id != task["user_id"]
                    or source_revision(saved) != expected_source_revision
                ):
                    raise DomainRevisionConflict("原始档案已经变化，请刷新后重试")
            else:
                saved, _duplicate_id = self._save_source_archive_memory_with_connection(
                    connection,
                    source,
                    archive_identity=archive_identity,
                    normalized_text=normalized_text,
                )
            now = str(task["created_at"])
            saved_revision = source_revision(saved)
            connection.execute(
                """
                INSERT INTO dsh_write_tasks (
                    id, user_id, store_id, host_scope_id, trigger_kind,
                    idempotency_key, payload_fingerprint, settings_generation,
                    conversation_id, conversation_created_at, user_message_id,
                    through_seq, source_text_sha256, source_archive_id,
                    source_revision, extract_requested, extraction_operation_id,
                    status, error_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          NULL, 'source_saved', NULL, ?, ?)
                """,
                (
                    task["id"],
                    task["user_id"],
                    task["store_id"],
                    task["host_scope_id"],
                    task["trigger"],
                    task["idempotency_key"],
                    task["payload_fingerprint"],
                    task.get("settings_generation"),
                    task["conversation_id"],
                    task["conversation_created_at"],
                    task["user_message_id"],
                    task.get("through_seq"),
                    task["source_text_sha256"],
                    saved.id,
                    saved_revision,
                    int(bool(task["extract_requested"])),
                    now,
                    now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM dsh_write_tasks WHERE id = ?",
                (task["id"],),
            ).fetchone()
            assert row is not None
            return self._dsh_write_task_from_row(row), saved, False

    def create_dsh_extraction_batch(
        self, *, user_id: str, store_id: str, batch_id: str,
        items: list[tuple[str, str]], host_scope_id: str, created_at: str,
        retries: list[tuple[str, str]] | None = None, retry_notice: str | None = None,
    ) -> bool:
        """Register an entire requested batch, or none of it, in one transaction."""
        from .source_archive import is_source_archive, source_archive_text

        conversation_id = f"batch:{batch_id}"
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            prior = connection.execute(
                "SELECT * FROM dsh_write_tasks WHERE user_id=? AND store_id=? AND conversation_id=?",
                (user_id, store_id, conversation_id),
            ).fetchall()
            if prior:
                if {(row["source_archive_id"], row["source_revision"]) for row in prior} != set(items):
                    raise DomainIdempotencyConflict()
                for row in prior:
                    semantic = {"user_id": user_id, "store_id": store_id,
                                "source_id": row["source_archive_id"],
                                "source_revision": row["source_revision"],
                                "extract": True, "batch_id": batch_id}
                    if row["payload_fingerprint"] != command_fingerprint(semantic):
                        raise DomainIdempotencyConflict()
                return False

            for source_id, revision in items:
                source = self._get_memory_with_connection(connection, source_id)
                if (not isinstance(source, EventMemory) or source.user_id != user_id
                        or not is_source_archive(source) or source_revision(source) != revision):
                    raise DomainRevisionConflict("待提取原文已变化，请刷新月份数量后重试")
                prior_source = connection.execute(
                    """SELECT 1 FROM dsh_write_tasks WHERE user_id=? AND store_id=?
                       AND source_archive_id=? AND source_revision=? AND extract_requested=1
                       AND status!='superseded' LIMIT 1""",
                    (user_id, store_id, source_id, revision),
                ).fetchone()
                if prior_source is not None:
                    raise DomainRevisionConflict("待提取原文已进入其他提取任务，请刷新后重试")
                semantic = {"user_id": user_id, "store_id": store_id,
                            "source_id": source_id, "source_revision": revision,
                            "extract": True, "batch_id": batch_id}
                connection.execute(
                    """INSERT INTO dsh_write_tasks (
                        id, user_id, store_id, host_scope_id, trigger_kind,
                        idempotency_key, payload_fingerprint, settings_generation,
                        conversation_id, conversation_created_at, user_message_id,
                        through_seq, source_text_sha256, source_archive_id,
                        source_revision, extract_requested, extraction_operation_id,
                        status, error_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 'explicit_save', ?, ?, NULL, ?, ?, ?, NULL, ?, ?, ?, 1,
                              NULL, 'source_saved', NULL, ?, ?)""",
                    (str(uuid4()), user_id, store_id, host_scope_id,
                     f"dsh-batch:{batch_id}:{source_id}", command_fingerprint(semantic),
                     conversation_id, created_at, source_id,
                     hashlib.sha256(source_archive_text(source).encode()).hexdigest(),
                     source_id, revision, created_at, created_at),
                )
            dismissed = retry_notice and connection.execute(
                """SELECT 1 FROM dsh_extraction_notice
                   WHERE user_id=? AND store_id=? AND notice_id=?""",
                (user_id, store_id, retry_notice),
            ).fetchone()
            for task_id, expected_revision in ([] if dismissed else retries or []):
                self._reserve_dsh_retry_with_connection(
                    connection, user_id=user_id, store_id=store_id, task_id=task_id,
                    idempotency_key=f"dsh-archive-auto:{batch_id}:{task_id}", created_at=created_at,
                    expected_queue_revision=expected_revision,
                )
        return True

    def dsh_extraction_notice_dismissed(self, *, user_id: str, store_id: str, notice_id: str) -> bool:
        with self._connect() as connection:
            return connection.execute(
                "SELECT 1 FROM dsh_extraction_notice WHERE user_id=? AND store_id=? AND notice_id=?",
                (user_id, store_id, notice_id),
            ).fetchone() is not None

    def dismiss_dsh_extraction_notice(self, *, user_id: str, store_id: str, notice_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO dsh_extraction_notice (user_id, store_id, notice_id) VALUES (?, ?, ?)",
                (user_id, store_id, notice_id),
            )

    def get_dsh_write_task(
        self,
        task_id: str,
        *,
        user_id: str,
        store_id: str,
    ) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM dsh_write_tasks
                WHERE id = ? AND user_id = ? AND store_id = ?
                """,
                (task_id, user_id, store_id),
            ).fetchone()
        return self._dsh_write_task_from_row(row) if row is not None else None

    def list_dsh_write_tasks(self, *, user_id: str, store_id: str, limit: int = 30, source_archive_id: str | None = None):
        with self._connect() as connection:
            source_filter = " AND source_archive_id=?" if source_archive_id is not None else ""
            parameters = [user_id, store_id]
            if source_archive_id is not None:
                parameters.append(source_archive_id)
            parameters.append(min(max(int(limit), 1), 100))
            rows = connection.execute(
                "SELECT * FROM dsh_write_tasks WHERE user_id=? AND store_id=?" + source_filter + " ORDER BY updated_at DESC,id DESC LIMIT ?",
                parameters,
            ).fetchall()
        return [self._dsh_write_task_from_row(row) for row in rows]

    def list_dsh_extraction_tasks(
        self, *, user_id: str, store_id: str,
        batch_id: str | None = None, queued_only: bool = False,
        include_attempts: bool = False,
    ) -> list[dict[str, Any]]:
        """Read the durable DSH extraction queue without the history page limit."""
        conditions = ["user_id=?", "store_id=?", "extract_requested=1"]
        parameters: list[Any] = [user_id, store_id]
        if batch_id is not None:
            conditions.append("conversation_id=?")
            parameters.append(f"batch:{batch_id}")
        if queued_only:
            conditions.extend([
                "trigger_kind='explicit_save'", "status='source_saved'",
                "(conversation_id LIKE 'batch:%' OR conversation_id LIKE 'queued-archive:%')",
            ])
        columns = "task.*"
        if include_attempts:
            columns += """, (SELECT MAX(retry.created_at) FROM dsh_retry_requests retry
                WHERE retry.user_id=task.user_id AND retry.store_id=task.store_id
                AND retry.task_id=task.id) AS retry_started_at"""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT " + columns + " FROM dsh_write_tasks task WHERE " + " AND ".join(conditions)
                + " ORDER BY task.created_at, task.rowid",
                parameters,
            ).fetchall()
        return [
            {**self._dsh_write_task_from_row(row),
             **({"retry_started_at": row["retry_started_at"]} if include_attempts else {})}
            for row in rows
        ]

    def get_dsh_write_task_by_key(self, *, user_id: str, store_id: str, idempotency_key: str):
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM dsh_write_tasks WHERE user_id=? AND store_id=? AND idempotency_key=?",
                (user_id, store_id, idempotency_key),
            ).fetchone()
        return self._dsh_write_task_from_row(row) if row else None

    def get_dsh_capture_cursor(
        self,
        *,
        user_id: str,
        store_id: str,
        host_scope_id: str,
        conversation_id: str,
        generation: int,
    ) -> int | None:
        """Return the durable auto-capture cursor for one opt-in generation.

        A DSH task row is inserted in the same transaction as its source
        archive, so failed or interrupted extraction still counts as handled.
        Explicit/manual saves are deliberately excluded from the automatic
        cursor because they may select non-contiguous historical messages.
        """

        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT MAX(through_seq) AS handled_through
                FROM dsh_write_tasks
                WHERE user_id = ? AND store_id = ? AND host_scope_id = ?
                  AND conversation_id = ? AND trigger_kind = 'auto_organize'
                  AND settings_generation = ? AND through_seq IS NOT NULL
                """,
                (
                    user_id,
                    store_id,
                    host_scope_id,
                    conversation_id,
                    int(generation),
                ),
            ).fetchone()
        if row is None or row["handled_through"] is None:
            return None
        return int(row["handled_through"])

    def reserve_dsh_retry_request(
        self,
        *,
        user_id: str,
        store_id: str,
        idempotency_key: str,
        task_id: str,
        created_at: str,
        expected_queue_revision: str | None = None,
    ) -> bool:
        """Reserve the attempt and atomically requeue it when requested."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            return self._reserve_dsh_retry_with_connection(
                connection, user_id=user_id, store_id=store_id, task_id=task_id,
                idempotency_key=idempotency_key, created_at=created_at,
                expected_queue_revision=expected_queue_revision,
            )

    def _reserve_dsh_retry_with_connection(
        self, connection: sqlite3.Connection, *, user_id: str, store_id: str,
        task_id: str, idempotency_key: str, created_at: str,
        expected_queue_revision: str | None,
    ) -> bool:
        existing = connection.execute(
            """SELECT task_id FROM dsh_retry_requests
               WHERE user_id=? AND store_id=? AND idempotency_key=?""",
            (user_id, store_id, idempotency_key),
        ).fetchone()
        if existing is not None:
            if str(existing["task_id"]) != str(task_id):
                raise DomainIdempotencyConflict()
            return False
        task = connection.execute(
            """SELECT status, updated_at FROM dsh_write_tasks
               WHERE id=? AND user_id=? AND store_id=?""",
            (task_id, user_id, store_id),
        ).fetchone()
        if task is None:
            raise DomainNotFoundError("DSH写入任务不存在")
        if expected_queue_revision is not None:
            if (task["updated_at"] != expected_queue_revision
                    or task["status"] not in {"failed", "partial_failure"}):
                return False
            connection.execute(
                """UPDATE dsh_write_tasks SET status='source_saved', error_json=NULL, updated_at=?
                   WHERE id=? AND user_id=? AND store_id=?""",
                (created_at, task_id, user_id, store_id),
            )
        connection.execute(
            """INSERT INTO dsh_retry_requests
               (id, user_id, store_id, idempotency_key, task_id, created_at) VALUES (?, ?, ?, ?, ?, ?)""",
            (str(uuid4()), user_id, store_id, idempotency_key, task_id, created_at),
        )
        return True

    def get_dsh_retry_request_task_id(
        self,
        *,
        user_id: str,
        store_id: str,
        idempotency_key: str,
    ) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT task_id FROM dsh_retry_requests
                WHERE user_id = ? AND store_id = ? AND idempotency_key = ?
                """,
                (user_id, store_id, idempotency_key),
            ).fetchone()
        return str(row["task_id"]) if row is not None else None

    def update_dsh_write_task(
        self,
        task_id: str,
        *,
        user_id: str,
        store_id: str,
        status: str,
        extraction_operation_id: str | None = None,
        error: dict[str, Any] | None = None,
        updated_at: str,
    ) -> dict[str, Any]:
        allowed = {
            "source_saved",
            "extracting",
            "candidates_ready",
            "partial_failure",
            "failed",
            "superseded",
        }
        if status not in allowed:
            raise ValueError("非法的DSH写入任务状态")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT * FROM dsh_write_tasks
                WHERE id = ? AND user_id = ? AND store_id = ?
                """,
                (task_id, user_id, store_id),
            ).fetchone()
            if row is None:
                raise DomainNotFoundError("DSH写入任务不存在")
            operation_id = extraction_operation_id or row["extraction_operation_id"]
            connection.execute(
                """
                UPDATE dsh_write_tasks
                SET status = ?, extraction_operation_id = ?, error_json = ?,
                    updated_at = ?
                WHERE id = ? AND user_id = ? AND store_id = ?
                """,
                (
                    status,
                    operation_id,
                    json.dumps(error, ensure_ascii=False, sort_keys=True)
                    if error
                    else None,
                    updated_at,
                    task_id,
                    user_id,
                    store_id,
                ),
            )
            updated = connection.execute(
                "SELECT * FROM dsh_write_tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            assert updated is not None
            return self._dsh_write_task_from_row(updated)

    @staticmethod
    def _ai_conversation_archive_from_row(
        row: sqlite3.Row,
        *,
        include_messages: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": str(row["id"]),
            "user_id": str(row["user_id"]),
            "store_id": str(row["store_id"]),
            "content_hash": str(row["content_hash"]),
            "provider": str(row["provider"]),
            "source_id": str(row["provider_source_id"]),
            "title": row["title"],
            "created_at": row["source_created_at"],
            "updated_at": row["source_updated_at"],
            "message_count": int(row["message_count"]),
            "user_message_count": int(row["user_message_count"]),
            "imported_at": str(row["imported_at"]),
        }
        if include_messages:
            payload["messages"] = json.loads(str(row["messages_json"]))
        return payload

    @staticmethod
    def _ai_conversation_links_with_connection(
        connection: sqlite3.Connection,
        conversation_id: str,
    ) -> list[dict[str, Any]]:
        rows = connection.execute(
            """
            SELECT ordinal, source_archive_id, source_revision, created_at
            FROM ai_conversation_source_links
            WHERE conversation_id = ?
            ORDER BY ordinal
            """,
            (conversation_id,),
        ).fetchall()
        return [
            {
                "ordinal": int(row["ordinal"]),
                "source_archive_id": str(row["source_archive_id"]),
                "source_revision": str(row["source_revision"]),
                "created_at": str(row["created_at"]),
            }
            for row in rows
        ]

    def save_ai_conversation_archive_with_sources(
        self,
        *,
        archive: dict[str, Any],
        sources: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
        """Atomically save one complete conversation and user-only sources."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """
                SELECT * FROM ai_conversation_archives
                WHERE user_id = ? AND store_id = ? AND content_hash = ?
                """,
                (
                    archive["user_id"],
                    archive["store_id"],
                    archive["content_hash"],
                ),
            ).fetchone()
            if existing is not None:
                links = self._ai_conversation_links_with_connection(
                    connection,
                    str(existing["id"]),
                )
                return (
                    self._ai_conversation_archive_from_row(
                        existing,
                        include_messages=False,
                    ),
                    links,
                    True,
                )

            connection.execute(
                """
                INSERT INTO ai_conversation_archives (
                    id, user_id, store_id, content_hash, provider,
                    provider_source_id, title, source_created_at,
                    source_updated_at, messages_json, message_count,
                    user_message_count, imported_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    archive["id"],
                    archive["user_id"],
                    archive["store_id"],
                    archive["content_hash"],
                    archive["provider"],
                    archive["source_id"],
                    archive.get("title"),
                    archive.get("created_at"),
                    archive.get("updated_at"),
                    json.dumps(
                        archive["messages"],
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    int(archive["message_count"]),
                    int(archive["user_message_count"]),
                    archive["imported_at"],
                ),
            )
            links: list[dict[str, Any]] = []
            for ordinal, source in enumerate(sources, start=1):
                node = source["node"]
                saved, _duplicate_id = self._save_source_archive_memory_with_connection(
                    connection,
                    node,
                    archive_identity=source["archive_identity"],
                    normalized_text=source["normalized_text"],
                )
                revision = source_revision(saved)
                connection.execute(
                    """
                    INSERT INTO ai_conversation_source_links (
                        conversation_id, ordinal, source_archive_id,
                        source_revision, created_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        archive["id"],
                        ordinal,
                        saved.id,
                        revision,
                        archive["imported_at"],
                    ),
                )
                links.append(
                    {
                        "ordinal": ordinal,
                        "source_archive_id": saved.id,
                        "source_revision": revision,
                        "created_at": archive["imported_at"],
                    }
                )
            row = connection.execute(
                "SELECT * FROM ai_conversation_archives WHERE id = ?",
                (archive["id"],),
            ).fetchone()
            assert row is not None
            return (
                self._ai_conversation_archive_from_row(
                    row,
                    include_messages=False,
                ),
                links,
                False,
            )

    def list_ai_conversation_archives(
        self,
        *,
        user_id: str,
        store_id: str,
    ) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id, user_id, store_id, content_hash, provider,
                       provider_source_id, title, source_created_at,
                       source_updated_at, message_count, user_message_count,
                       imported_at
                FROM ai_conversation_archives
                WHERE user_id = ? AND store_id = ?
                ORDER BY imported_at DESC, id
                """,
                (user_id, store_id),
            ).fetchall()
            link_rows = connection.execute(
                """
                SELECT link.conversation_id, link.ordinal,
                       link.source_archive_id, link.source_revision,
                       link.created_at
                FROM ai_conversation_source_links AS link
                JOIN ai_conversation_archives AS archive
                  ON archive.id = link.conversation_id
                WHERE archive.user_id = ? AND archive.store_id = ?
                ORDER BY archive.imported_at DESC, archive.id, link.ordinal
                """,
                (user_id, store_id),
            ).fetchall()
            links_by_conversation: dict[str, list[dict[str, Any]]] = {}
            for link in link_rows:
                links_by_conversation.setdefault(
                    str(link["conversation_id"]),
                    [],
                ).append(
                    {
                        "ordinal": int(link["ordinal"]),
                        "source_archive_id": str(link["source_archive_id"]),
                        "source_revision": str(link["source_revision"]),
                        "created_at": str(link["created_at"]),
                    }
                )
            results: list[dict[str, Any]] = []
            for row in rows:
                item = self._ai_conversation_archive_from_row(
                    row,
                    include_messages=False,
                )
                links = links_by_conversation.get(str(row["id"]), [])
                source_ids = list(
                    dict.fromkeys(
                        str(link["source_archive_id"])
                        for link in links
                    )
                )
                item["source_ids"] = source_ids
                item["source_count"] = len(source_ids)
                item["source_links"] = links
                results.append(item)
            return results

    def get_ai_conversation_archive(
        self,
        conversation_id: str,
        *,
        user_id: str,
        store_id: str,
    ) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM ai_conversation_archives
                WHERE id = ? AND user_id = ? AND store_id = ?
                """,
                (conversation_id, user_id, store_id),
            ).fetchone()
            if row is None:
                return None
            result = self._ai_conversation_archive_from_row(
                row,
                include_messages=True,
            )
            result["source_links"] = self._ai_conversation_links_with_connection(
                connection,
                conversation_id,
            )
            return result

    def _assert_source_archive_writable_with_connection(
        self,
        connection: sqlite3.Connection,
        *,
        user_id: str,
        source_ids: list[str],
        operation_guard: ExtractionOperationGuard | None = None,
    ) -> None:
        if operation_guard is not None:
            self._validate_extraction_operation_with_connection(
                connection,
                operation_guard,
                source_ids=source_ids,
            )
            return
        now = utc_now_text()
        self._reap_expired_extraction_operations_with_connection(connection, now=now)
        for source_id in source_ids:
            row = connection.execute(
                """
                SELECT c.operation_id, o.store_id, c.lease_expires_at
                FROM source_archive_claims AS c
                JOIN extraction_operations AS o ON o.id = c.operation_id
                WHERE c.user_id = ? AND c.source_archive_id = ?
                  AND c.lease_expires_at > ? AND o.status = 'running'
                """,
                (user_id, source_id, now),
            ).fetchone()
            if row is not None:
                raise SourceBusyError(
                    operation_id=str(row["operation_id"]),
                    store_id=str(row["store_id"]),
                    lease_expires_at=str(row["lease_expires_at"]),
                )

    def assert_source_archive_writable(self, user_id: str, source_ids: list[str]) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._assert_source_archive_writable_with_connection(
                connection,
                user_id=user_id,
                source_ids=source_ids,
            )

    def _validate_extraction_operation_with_connection(
        self,
        connection: sqlite3.Connection,
        operation_guard: ExtractionOperationGuard,
        *,
        source_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        operation_id = str(operation_guard.get("operation_id") or "")
        claim_token = str(operation_guard.get("claim_token") or "")
        user_id = str(operation_guard.get("user_id") or "")
        store_id = str(operation_guard.get("store_id") or "")
        now = utc_now_text()
        row = connection.execute(
            "SELECT * FROM extraction_operations WHERE id = ? AND user_id = ?",
            (operation_id, user_id),
        ).fetchone()
        if (
            row is None
            or row["store_id"] != store_id
            or row["status"] != "running"
            or row["claim_token"] != claim_token
            or self._operation_lease_expired(row["lease_expires_at"], now=now)
        ):
            raise StaleOperationError()
        expected_revisions = dict(operation_guard.get("source_revisions") or {})
        ids = source_ids or list(expected_revisions)
        snapshots: list[SourceRevisionSnapshot] = []
        for source_id in ids:
            expected = expected_revisions.get(source_id)
            if not expected:
                raise StaleOperationError()
            claim = connection.execute(
                """
                SELECT source_revision FROM source_archive_claims
                WHERE user_id = ? AND source_archive_id = ?
                  AND operation_id = ? AND claim_token = ?
                """,
                (user_id, source_id, operation_id, claim_token),
            ).fetchone()
            if claim is None or claim["source_revision"] != expected:
                raise StaleOperationError()
            snapshots.append(SourceRevisionSnapshot(source_id, str(expected)))
        self._validate_source_snapshots_with_connection(
            connection,
            user_id=user_id,
            snapshots=snapshots,
        )
        return self._extraction_operation_from_row(row)

    def validate_extraction_operation(
        self,
        operation_guard: ExtractionOperationGuard,
        *,
        source_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            return self._validate_extraction_operation_with_connection(
                connection,
                operation_guard,
                source_ids=source_ids,
            )

    def renew_extraction_operation(
        self,
        operation_guard: ExtractionOperationGuard,
        *,
        lease_seconds: int = DEFAULT_OPERATION_LEASE_SECONDS,
    ) -> bool:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            operation = self._validate_extraction_operation_with_connection(
                connection,
                operation_guard,
            )
            now = utc_now_text()
            connection.execute(
                """
                UPDATE extraction_operations
                SET lease_expires_at = ?, updated_at = ?
                WHERE id = ? AND claim_token = ? AND status = 'running'
                """,
                (
                    lease_expiry(lease_seconds),
                    now,
                    operation["operation_id"],
                    operation_guard["claim_token"],
                ),
            )
            connection.execute(
                """
                UPDATE source_archive_claims
                SET lease_expires_at = ?, updated_at = ?
                WHERE operation_id = ? AND claim_token = ?
                """,
                (
                    lease_expiry(lease_seconds),
                    now,
                    operation["operation_id"],
                    operation_guard["claim_token"],
                ),
            )
            return True

    def update_extraction_operation_progress(
        self,
        operation_guard: ExtractionOperationGuard,
        progress: dict[str, Any],
    ) -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            operation = self._validate_extraction_operation_with_connection(
                connection,
                operation_guard,
            )
            current = dict(operation.get("progress") or {})
            current.update(progress)
            now = utc_now_text()
            connection.execute(
                """
                UPDATE extraction_operations
                SET progress_json = ?, updated_at = ?
                WHERE id = ? AND claim_token = ? AND status = 'running'
                """,
                (
                    json.dumps(current, ensure_ascii=False, sort_keys=True),
                    now,
                    operation["operation_id"],
                    operation_guard["claim_token"],
                ),
            )
            operation["progress"] = current
            operation["updated_at"] = now
            return operation

    def update_extraction_claim_revision(
        self,
        operation_guard: ExtractionOperationGuard,
        source_id: str,
        revision: str,
    ) -> None:
        """Advance a claim after the owning operation changed archive status."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            now = utc_now_text()
            row = connection.execute(
                """
                SELECT * FROM extraction_operations
                WHERE id = ? AND user_id = ? AND store_id = ?
                  AND claim_token = ? AND status = 'running'
                """,
                (
                    operation_guard.get("operation_id"),
                    operation_guard.get("user_id"),
                    operation_guard.get("store_id"),
                    operation_guard.get("claim_token"),
                ),
            ).fetchone()
            if row is None or self._operation_lease_expired(row["lease_expires_at"], now=now):
                raise StaleOperationError()
            claim = connection.execute(
                """
                SELECT 1 FROM source_archive_claims
                WHERE user_id = ? AND source_archive_id = ?
                  AND operation_id = ? AND claim_token = ?
                """,
                (
                    operation_guard.get("user_id"),
                    source_id,
                    operation_guard.get("operation_id"),
                    operation_guard.get("claim_token"),
                ),
            ).fetchone()
            if claim is None:
                raise StaleOperationError()
            connection.execute(
                """
                UPDATE source_archive_claims
                SET source_revision = ?, updated_at = ?
                WHERE user_id = ? AND source_archive_id = ?
                  AND operation_id = ? AND claim_token = ?
                """,
                (
                    revision,
                    now,
                    operation_guard.get("user_id"),
                    source_id,
                    operation_guard.get("operation_id"),
                    operation_guard.get("claim_token"),
                ),
            )
            progress = json.loads(row["progress_json"] or "{}")
            revisions = dict(progress.get("source_revisions") or {})
            revisions[source_id] = revision
            progress["source_revisions"] = revisions
            connection.execute(
                """
                UPDATE extraction_operations
                SET progress_json = ?, updated_at = ?
                WHERE id = ? AND claim_token = ?
                """,
                (
                    json.dumps(progress, ensure_ascii=False, sort_keys=True),
                    now,
                    operation_guard.get("operation_id"),
                    operation_guard.get("claim_token"),
                ),
            )
            operation_guard.setdefault("source_revisions", {})[source_id] = revision

    def finish_extraction_operation(
        self,
        operation_guard: ExtractionOperationGuard,
        *,
        status: str,
        progress: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if status not in {"succeeded", "partially_succeeded", "failed", "interrupted"}:
            raise ValueError("非法的提取操作终态")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            operation = self._validate_extraction_operation_with_connection(
                connection,
                operation_guard,
            )
            merged_progress = dict(operation.get("progress") or {})
            merged_progress.update(progress or {})
            now = utc_now_text()
            connection.execute(
                """
                UPDATE extraction_operations
                SET status = ?, progress_json = ?, error_json = ?,
                    updated_at = ?, completed_at = ?, lease_expires_at = ?
                WHERE id = ? AND claim_token = ? AND status = 'running'
                """,
                (
                    status,
                    json.dumps(merged_progress, ensure_ascii=False, sort_keys=True),
                    json.dumps(error, ensure_ascii=False, sort_keys=True) if error else None,
                    now,
                    now,
                    now,
                    operation["operation_id"],
                    operation_guard["claim_token"],
                ),
            )
            connection.execute(
                """
                DELETE FROM source_archive_claims
                WHERE operation_id = ? AND claim_token = ?
                """,
                (operation["operation_id"], operation_guard["claim_token"]),
            )
            operation.update(
                {
                    "status": status,
                    "progress": merged_progress,
                    "error": error,
                    "updated_at": now,
                    "completed_at": now,
                    "lease_expires_at": now,
                }
            )
            from .dsh_publication import publish_completed_operation
            publish_completed_operation(self, connection, operation, now)
            return operation

    def save_memory_edge_transaction(
        self,
        *,
        memories: list[MemoryRecord] | None = None,
        edges: list[Edge] | None = None,
        pattern_candidate_reviews: list[PatternCandidateReview] | None = None,
        pattern_pair_adjudications: list[PatternPairAdjudicationReceipt] | None = None,
        source_extraction_records: list[dict[str, Any]] | None = None,
        preserve_profile_review_state: bool = False,
        operation_guard: dict[str, Any] | None = None,
        before_write: Callable[[sqlite3.Connection], None] | None = None,
        lifecycle_changes: list[dict[str, Any]] | None = None,
        memory_changes: list[dict[str, Any]] | None = None,
    ) -> None:
        """Persist one workflow batch of memories and graph edges atomically.

        This is deliberately a concrete SQLite seam, alongside the identity
        transaction above. It keeps workflow policy out of the adapter while
        avoiding a premature generic repository abstraction.

        ``preserve_profile_review_state`` is reserved for explicit legacy
        reconciliation: it persists a recovered profile snapshot without
        interpreting that migration as a fresh user review or immediately
        regenerating its aggregate edges.
        """

        pending_memories = memories or []
        pending_edges = edges or []
        pending_reviews = pattern_candidate_reviews or []
        pending_pair_adjudications = pattern_pair_adjudications or []
        pending_source_extractions = source_extraction_records or []
        pending_changes = memory_changes or []
        if not any(
            (
                pending_memories,
                pending_edges,
                pending_reviews,
                pending_pair_adjudications,
                pending_source_extractions,
                lifecycle_changes,
                pending_changes,
            )
        ):
            return
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if operation_guard is not None:
                self._validate_extraction_operation_with_connection(
                    connection,
                    operation_guard,
                )
            if before_write is not None:
                before_write(connection)
            for memory in pending_memories:
                preserve_profile = preserve_profile_review_state and isinstance(
                    memory, UserDynamicsProfile
                )
                self._save_memory_with_connection(
                    connection,
                    memory,
                    prepare_profile_review=not preserve_profile,
                    sync_profile_sources=not preserve_profile,
                )
            for edge in pending_edges:
                self._save_edge_with_connection(connection, edge)
            for review in pending_reviews:
                self._save_pattern_candidate_review_with_connection(connection, review)
            for receipt in pending_pair_adjudications:
                self._save_pattern_pair_adjudication_with_connection(connection, receipt)
            self._save_source_extraction_records_with_connection(
                connection,
                pending_source_extractions,
            )
            for lifecycle in lifecycle_changes or []:
                self._save_lifecycle_override_with_connection(
                    connection,
                    user_id=str(lifecycle["user_id"]),
                    entity_kind=str(lifecycle["entity_kind"]),
                    entity_id=str(lifecycle["entity_id"]),
                    state=str(lifecycle["state"]),
                    revision=int(lifecycle.get("revision") or 1),
                    command_id=str(lifecycle["command_id"]),
                    previous_state=dict(lifecycle.get("previous_state") or {}),
                    reason=str(lifecycle.get("reason") or "legacy_user_retire"),
                    created_at=str(lifecycle["created_at"]),
                )
                self._save_memory_change_with_connection(
                    connection,
                    user_id=str(lifecycle["user_id"]),
                    command_id=str(lifecycle["command_id"]),
                    source_memory_id=str(lifecycle["source_memory_id"]),
                    source_revision=str(lifecycle["source_revision"]),
                    change_kind="understanding_lifecycle",
                    reason=str(lifecycle.get("reason") or "legacy_user_retire"),
                    affected=list(lifecycle.get("affected") or []),
                    created_at=str(lifecycle["created_at"]),
                )
            for change in pending_changes:
                self._save_memory_change_with_connection(
                    connection,
                    user_id=str(change["user_id"]),
                    command_id=str(change["command_id"]),
                    source_memory_id=str(change["source_memory_id"]),
                    source_revision=str(change["source_revision"]),
                    change_kind=str(change["change_kind"]),
                    reason=str(change["reason"]),
                    affected=list(change.get("affected") or []),
                    created_at=str(change["created_at"]),
                )

    def apply_event_command_transaction(
        self,
        *,
        user_id: str,
        event_id: str,
        store_id: str,
        command_id: str,
        command_type: str,
        payload_fingerprint: str,
        expected_revision: str | None,
        expected_updated_at: str | None = None,
        subject_id: str | None = None,
        operation: Callable[
            [Any, EventMemory],
            tuple[Any, ...],
        ],
    ) -> tuple[dict[str, Any], CommandReceipt, bool]:
        """Run one event command with idempotency, CAS and change registration.

        The callback receives a transaction-bound repository and the current
        event. It must persist the event and all synchronous invalidations
        through that repository before returning the response snapshot,
        updated event, invalidation summary, and change metadata.
        """

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing_row = connection.execute(
                """
                SELECT command_id, payload_fingerprint, result_snapshot_json,
                       receipt_json
                FROM domain_command_records
                WHERE user_id = ? AND command_id = ?
                """,
                (user_id, command_id),
            ).fetchone()
            if existing_row is not None:
                if existing_row["payload_fingerprint"] != payload_fingerprint:
                    raise DomainIdempotencyConflict()
                result = json.loads(existing_row["result_snapshot_json"])
                stored_receipt = json.loads(existing_row["receipt_json"])
                receipt = CommandReceipt(
                    command_id=command_id,
                    status=CommandStatus.REPLAYED,
                    entity_revision=str(stored_receipt["entity_revision"]),
                    store_id=str(stored_receipt["store_id"]),
                    invalidations=tuple(stored_receipt.get("invalidations") or ()),
                    operation_id=stored_receipt.get("operation_id"),
                )
                return result, receipt, True

            row = connection.execute(
                "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                (event_id, user_id),
            ).fetchone()
            current = _row_to_memory(row) if row else None
            if not isinstance(current, EventMemory):
                raise DomainNotFoundError("事件不存在")
            current_revision = entity_revision(current)
            if expected_updated_at and expected_updated_at.replace("Z", "+00:00") != current.updated_at.isoformat():
                raise DomainRevisionConflict(
                    details={
                        "latest": {
                            "event": current.model_dump(mode="json"),
                            "revision": current_revision,
                        },
                        "draft": {
                            "expected_revision": expected_revision,
                            "expected_updated_at": expected_updated_at,
                        },
                    }
                )
            if expected_revision and current_revision != expected_revision:
                raise DomainRevisionConflict(
                    details={
                        "latest": {
                            "event": current.model_dump(mode="json"),
                            "revision": current_revision,
                        },
                        "draft": {
                            "expected_revision": expected_revision,
                            "expected_updated_at": expected_updated_at or None,
                        },
                    }
                )

            from .promotion import PromotionRepository

            repository = PromotionRepository(self, connection)
            operation_output = operation(repository, current)
            if len(operation_output) == 5:
                result, saved, invalidations, change_kind, reason = operation_output
                command_before_snapshot = None
            elif len(operation_output) == 6:
                (
                    result,
                    saved,
                    invalidations,
                    change_kind,
                    reason,
                    command_before_snapshot,
                ) = operation_output
            else:
                raise ValueError("事件命令返回了不支持的事务结果")
            if not isinstance(result, dict) or not isinstance(saved, EventMemory):
                raise ValueError("事件命令没有返回有效结果")
            if command_before_snapshot is not None and not isinstance(
                command_before_snapshot,
                dict,
            ):
                raise ValueError("事件命令审计快照必须是对象")
            final_revision = entity_revision(saved)
            receipt = CommandReceipt(
                command_id=command_id,
                status=CommandStatus.APPLIED,
                entity_revision=final_revision,
                store_id=store_id,
                invalidations=tuple(invalidations),
            )
            now = utc_now().isoformat()
            self._save_memory_change_with_connection(
                connection,
                user_id=user_id,
                command_id=command_id,
                source_memory_id=saved.id,
                source_revision=final_revision,
                change_kind=change_kind,
                reason=reason,
                affected=invalidations,
                created_at=now,
            )
            self._save_domain_command_with_connection(
                connection,
                user_id=user_id,
                store_id=store_id,
                command_id=command_id,
                command_type=command_type,
                subject_id=subject_id or event_id,
                payload_fingerprint=payload_fingerprint,
                before_snapshot=(
                    command_before_snapshot
                    if command_before_snapshot is not None
                    else current.model_dump(mode="json")
                ),
                result_snapshot=result,
                receipt=receipt.as_dict(),
                created_at=now,
            )
        return result, receipt, False

    def apply_person_card_command_transaction(
        self,
        *,
        user_id: str,
        person_id: str,
        store_id: str,
        command_id: str,
        command_type: str,
        payload_fingerprint: str,
        expected_card_revision: int,
        expected_person_revision: str | None,
        card_payload: dict[str, Any],
        actor: str,
        source: str,
        evidence: list[str],
    ) -> tuple[dict[str, Any], CommandReceipt, bool]:
        """Save only card fields while preserving the latest person aggregate."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing_row = connection.execute(
                """
                SELECT payload_fingerprint, result_snapshot_json, receipt_json
                FROM domain_command_records
                WHERE user_id = ? AND command_id = ?
                """,
                (user_id, command_id),
            ).fetchone()
            if existing_row is not None:
                if existing_row["payload_fingerprint"] != payload_fingerprint:
                    raise DomainIdempotencyConflict()
                result = json.loads(existing_row["result_snapshot_json"])
                stored_receipt = json.loads(existing_row["receipt_json"])
                receipt = CommandReceipt(
                    command_id=command_id,
                    status=CommandStatus.REPLAYED,
                    entity_revision=str(stored_receipt["entity_revision"]),
                    store_id=str(stored_receipt["store_id"]),
                    invalidations=tuple(stored_receipt.get("invalidations") or ()),
                    operation_id=stored_receipt.get("operation_id"),
                )
                return result, receipt, True

            row = connection.execute(
                "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                (person_id, user_id),
            ).fetchone()
            current = _row_to_memory(row) if row else None
            if not isinstance(current, PersonMemory):
                raise DomainNotFoundError("人物不存在")
            if current.status != PersonStatus.ACTIVE:
                raise DomainStateConflict("只有 active 人物可以保存资料卡")
            if current.card_revision != expected_card_revision:
                raise DomainRevisionConflict(
                    details={
                        "latest": {
                            "person": current.model_dump(mode="json"),
                            "card_revision": current.card_revision,
                        },
                        "draft": dict(card_payload),
                    }
                )
            if (
                expected_person_revision is not None
                and entity_revision(current) != expected_person_revision
            ):
                raise DomainRevisionConflict(
                    details={
                        "latest": {
                            "person": current.model_dump(mode="json"),
                            "card_revision": current.card_revision,
                        },
                        "draft": dict(card_payload),
                    }
                )

            effective_card_payload = {
                **card_payload,
                "role_tags": _merge_person_roles(
                    current,
                    submitted_roles=list(card_payload["role_tags"]),
                ),
            }
            before_card = person_card_snapshot(current, extras=set(card_payload))
            changed = (
                current.card_state.value != "present"
                or before_card != effective_card_payload
            )
            saved = current
            if changed:
                next_revision = current.card_revision + 1
                now = utc_now()
                history = PersonCardRevision(
                    revision=next_revision,
                    saved_at=now,
                    command_id=command_id,
                    actor=actor,
                    source=source,
                    evidence=list(evidence),
                    before=before_card,
                    after=dict(effective_card_payload),
                )
                payload = current.model_dump(mode="json")
                payload.update(card_understanding_updates(current, effective_card_payload))
                payload.update(
                    {
                        **{key: effective_card_payload[key] for key in (
                            "canonical_name", "aliases", "relationship_type", "role_tags",
                            "custom_tags", "closeness", "impact_notes")},
                        "relationship_type": effective_card_payload["relationship_type"],
                        "role_assignments": list(effective_card_payload["role_tags"]),
                        "custom_role_label": next(
                            (
                                item.get("custom_label")
                                for item in effective_card_payload["role_tags"]
                                if item.get("source") == "explicit_user"
                                and item.get("custom_label")
                            ),
                            None,
                        ),
                        "identity_names": _person_identity_names_after_card_save(
                            current,
                            canonical_name=effective_card_payload["canonical_name"],
                            aliases=list(effective_card_payload["aliases"]),
                        ),
                        "card_state": "present",
                        "card_revision": next_revision,
                        "card_saved_at": now.isoformat(),
                        "card_revision_history": [
                            *current.card_revision_history,
                            history.model_dump(mode="json"),
                        ],
                        # Card revision is the card's source version.  Keep
                        # the person node timestamp stable so confirmed
                        # profile evidence is not invalidated by a card-only
                        # edit.
                        "updated_at": current.updated_at.isoformat(),
                    }
                )
                saved = PersonMemory.model_validate(payload)
                self._save_memory_with_connection(
                    connection,
                    saved,
                    sync_profile_sources=False,
                )

            final_revision = entity_revision(saved)
            result = {
                "person": saved.model_dump(mode="json"),
                "changed": changed,
                "card_revision": saved.card_revision,
                "message": (
                    "人物卡已保存，现有系统理解未改变"
                    if changed
                    else "人物卡没有变化，现有系统理解未改变"
                ),
            }
            receipt = CommandReceipt(
                command_id=command_id,
                status=CommandStatus.APPLIED,
                entity_revision=final_revision,
                store_id=store_id,
            )
            now_text = utc_now().isoformat()
            if changed:
                self._save_memory_change_with_connection(
                    connection,
                    user_id=user_id,
                    command_id=command_id,
                    source_memory_id=saved.id,
                    source_revision=final_revision,
                    change_kind="person_card_updated",
                    reason="explicit_user_save",
                    affected=[{"type": "person_card", "person_id": saved.id}],
                    created_at=now_text,
                )
            self._save_domain_command_with_connection(
                connection,
                user_id=user_id,
                store_id=store_id,
                command_id=command_id,
                command_type=command_type,
                subject_id=person_id,
                payload_fingerprint=payload_fingerprint,
                before_snapshot=current.model_dump(mode="json"),
                result_snapshot=result,
                receipt=receipt.as_dict(),
                created_at=now_text,
            )
        return result, receipt, False

    def apply_person_mention_reassignment_transaction(
        self,
        *,
        user_id: str,
        store_id: str,
        command_id: str,
        payload_fingerprint: str,
        mention_id: str,
        event_id: str,
        current_person_id: str,
        expected_mention_revision: str,
        expected_identity_event_version: str | None,
        expected_event_revision: str,
        expected_current_person_revision: str,
        target_mode: str,
        target_person: PersonMemory,
        expected_target_person_revision: str | None,
        updated_mention: PersonMention,
        updated_old_person: PersonMemory,
        edges: list[Edge],
        guarded_mention_revisions: dict[str, str],
        guarded_candidate_revisions: dict[str, str],
        guarded_edge_revisions: dict[str, str],
        result: dict[str, Any],
        invalidations: list[dict[str, Any]],
        actor: str,
        reason: str,
    ) -> tuple[dict[str, Any], CommandReceipt, bool]:
        """Atomically move one mention and persist its durable audit record."""

        if store_id != self.store_version_id:
            raise DomainStateConflict("请求记忆库与当前应用范围不一致")

        def revision_payload(node: Any) -> dict[str, Any]:
            return {
                **node.model_dump(mode="json"),
                "revision": entity_revision(node),
            }

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing_row = connection.execute(
                """
                SELECT payload_fingerprint, result_snapshot_json, receipt_json
                FROM domain_command_records
                WHERE user_id = ? AND command_id = ?
                """,
                (user_id, command_id),
            ).fetchone()
            if existing_row is not None:
                if existing_row["payload_fingerprint"] != payload_fingerprint:
                    raise DomainIdempotencyConflict()
                replay_result = json.loads(existing_row["result_snapshot_json"])
                stored_receipt = json.loads(existing_row["receipt_json"])
                replay_receipt = CommandReceipt(
                    command_id=command_id,
                    status=CommandStatus.REPLAYED,
                    entity_revision=str(stored_receipt["entity_revision"]),
                    store_id=str(stored_receipt["store_id"]),
                    invalidations=tuple(stored_receipt.get("invalidations") or ()),
                    operation_id=stored_receipt.get("operation_id"),
                )
                return replay_result, replay_receipt, True

            mention_row = connection.execute(
                "SELECT content_json FROM person_mentions WHERE id = ? AND user_id = ?",
                (mention_id, user_id),
            ).fetchone()
            current_mention = (
                PersonMention.model_validate(json.loads(mention_row["content_json"]))
                if mention_row
                else None
            )
            if not isinstance(current_mention, PersonMention):
                raise DomainNotFoundError("人物提及不存在")

            event_row = connection.execute(
                "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                (event_id, user_id),
            ).fetchone()
            current_event = _row_to_memory(event_row) if event_row else None
            if not isinstance(current_event, EventMemory):
                raise DomainNotFoundError("事件不存在")

            old_row = connection.execute(
                "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                (current_person_id, user_id),
            ).fetchone()
            current_old_person = _row_to_memory(old_row) if old_row else None
            if not isinstance(current_old_person, PersonMemory):
                raise DomainNotFoundError("当前人物不存在")

            current_target: PersonMemory | None = None
            if target_mode == "existing_person":
                target_row = connection.execute(
                    "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                    (target_person.id, user_id),
                ).fetchone()
                target_node = _row_to_memory(target_row) if target_row else None
                if not isinstance(target_node, PersonMemory):
                    raise DomainNotFoundError("目标人物不存在")
                current_target = target_node
            elif target_mode == "new_person":
                duplicate_target = connection.execute(
                    "SELECT id FROM memories WHERE id = ?",
                    (target_person.id,),
                ).fetchone()
                if duplicate_target is not None:
                    raise DomainStateConflict("新人物标识已存在，请重新提交")
            else:
                raise DomainStateConflict("不支持的人物更换目标")

            latest = {
                "mention": revision_payload(current_mention),
                "event": revision_payload(current_event),
                "current_person": revision_payload(current_old_person),
                "target_person": (
                    revision_payload(current_target) if current_target is not None else None
                ),
            }
            draft = {
                "mention_id": mention_id,
                "event_id": event_id,
                "current_person_id": current_person_id,
                "target_mode": target_mode,
                "target_person_id": target_person.id,
                "reason": reason,
            }

            if (
                current_mention.event_id != event_id
                or current_mention.resolved_person_id != current_person_id
                or current_mention.resolution_status
                not in {
                    PersonMentionResolutionStatus.AUTO_LINKED,
                    PersonMentionResolutionStatus.CONFIRMED_LINK,
                    PersonMentionResolutionStatus.CONFIRMED_NEW,
                }
            ):
                raise DomainStateConflict("这条人物提及的当前归属已经改变")
            if current_old_person.status != PersonStatus.ACTIVE:
                raise DomainStateConflict("当前人物已不处于可纠错状态")
            if current_mention.identity_event_version != expected_identity_event_version:
                raise DomainRevisionConflict(details={"latest": latest, "draft": draft})
            if entity_revision(current_mention) != expected_mention_revision:
                raise DomainRevisionConflict(details={"latest": latest, "draft": draft})
            if entity_revision(current_event) != expected_event_revision:
                raise DomainRevisionConflict(details={"latest": latest, "draft": draft})
            if entity_revision(current_old_person) != expected_current_person_revision:
                raise DomainRevisionConflict(details={"latest": latest, "draft": draft})
            if current_target is not None:
                if current_target.id == current_old_person.id:
                    raise DomainStateConflict("目标人物不能与当前人物相同")
                if current_target.status != PersonStatus.ACTIVE or current_target.verification_status not in {
                    VerificationStatus.USER_CONFIRMED,
                    VerificationStatus.USER_CORRECTED,
                }:
                    raise DomainStateConflict("只能更换为已确认的活跃人物")
                if (
                    expected_target_person_revision is None
                    or entity_revision(current_target) != expected_target_person_revision
                ):
                    raise DomainRevisionConflict(details={"latest": latest, "draft": draft})

            mention_rows = connection.execute(
                "SELECT content_json FROM person_mentions WHERE user_id = ?",
                (user_id,),
            ).fetchall()
            all_mentions = [
                PersonMention.model_validate(json.loads(row["content_json"]))
                for row in mention_rows
            ]
            current_guarded_mentions = {
                item.id: entity_revision(item)
                for item in all_mentions
                if item.event_id == event_id or item.resolved_person_id == current_person_id
            }
            event_mention_ids = {
                item.id for item in all_mentions if item.event_id == event_id
            }
            candidate_rows = connection.execute(
                "SELECT content_json FROM person_identity_candidates WHERE user_id = ?",
                (user_id,),
            ).fetchall()
            current_guarded_candidates = {
                item.id: entity_revision(item)
                for row in candidate_rows
                if (
                    item := PersonIdentityCandidate.model_validate(
                        json.loads(row["content_json"])
                    )
                )
                and event_mention_ids.intersection(item.mention_ids)
            }
            edge_rows = connection.execute(
                """
                SELECT * FROM graph_edges
                WHERE user_id = ? AND edge_type = ?
                """,
                (user_id, EdgeType.PARTICIPANT.value),
            ).fetchall()
            current_guarded_edges = {
                item.id: entity_revision(item)
                for row in edge_rows
                if (
                    item := _row_to_edge(row)
                )
                and (item.source_id == event_id or item.target_id == current_person_id)
            }
            if (
                current_guarded_mentions != guarded_mention_revisions
                or current_guarded_candidates != guarded_candidate_revisions
                or current_guarded_edges != guarded_edge_revisions
            ):
                raise DomainRevisionConflict(details={"latest": latest, "draft": draft})

            if target_mode == "new_person":
                self._save_memory_with_connection(connection, target_person)
            if entity_revision(updated_old_person) != entity_revision(current_old_person):
                self._save_memory_with_connection(connection, updated_old_person)
            self._save_person_mention_with_connection(connection, updated_mention)
            saved_edges = [
                self._save_edge_with_connection(connection, edge) for edge in edges
            ]

            saved_result = {
                **result,
                "edges": [item.model_dump(mode="json") for item in saved_edges],
            }
            final_revision = entity_revision(updated_mention)
            receipt = CommandReceipt(
                command_id=command_id,
                status=CommandStatus.APPLIED,
                entity_revision=final_revision,
                store_id=store_id,
                invalidations=tuple(invalidations),
            )
            now_text = utc_now().isoformat()
            self._save_memory_change_with_connection(
                connection,
                user_id=user_id,
                command_id=command_id,
                source_memory_id=event_id,
                source_revision=entity_revision(current_event),
                change_kind="person_mention_reassigned",
                reason=reason,
                affected=invalidations,
                created_at=now_text,
            )
            self._save_domain_command_with_connection(
                connection,
                user_id=user_id,
                store_id=store_id,
                command_id=command_id,
                command_type="person_mention.reassign",
                subject_id=mention_id,
                payload_fingerprint=payload_fingerprint,
                before_snapshot={
                    "mention": current_mention.model_dump(mode="json"),
                    "event": current_event.model_dump(mode="json"),
                    "old_person": current_old_person.model_dump(mode="json"),
                    "target_person": (
                        current_target.model_dump(mode="json")
                        if current_target is not None
                        else None
                    ),
                    "edges": [
                        _row_to_edge(row).model_dump(mode="json") for row in edge_rows
                        if row["source_id"] == event_id
                    ],
                    "actor": actor,
                    "reason": reason,
                },
                result_snapshot=saved_result,
                receipt=receipt.as_dict(),
                created_at=now_text,
            )
        return saved_result, receipt, False

    def apply_person_merge_transaction(
        self,
        *,
        user_id: str,
        store_id: str,
        command_id: str,
        payload_fingerprint: str,
        survivor_person_id: str,
        merged_person_id: str,
        expected_survivor_revision: str,
        expected_merged_revision: str,
        expected_survivor_card_revision: int,
        expected_merged_card_revision: int,
        draft: dict[str, Any],
        preview_builder: Callable[[Any, PersonMemory, PersonMemory], dict[str, Any]],
        operation: Callable[
            [Any, PersonMemory, PersonMemory],
            tuple[
                dict[str, Any],
                PersonMemory,
                PersonMemory,
                list[dict[str, Any]],
                dict[str, Any],
            ],
        ],
        reason: str,
    ) -> tuple[dict[str, Any], CommandReceipt, bool]:
        """Atomically merge two people after checking both preview revisions."""

        if store_id != self.store_version_id:
            raise DomainStateConflict("请求记忆库与当前应用范围不一致")
        if survivor_person_id == merged_person_id:
            raise DomainStateConflict("请选择两个不同的人物")

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing_row = connection.execute(
                """
                SELECT command_type, subject_id, payload_fingerprint,
                       result_snapshot_json, receipt_json
                FROM domain_command_records
                WHERE user_id = ? AND command_id = ?
                """,
                (user_id, command_id),
            ).fetchone()
            if existing_row is not None:
                if (
                    existing_row["command_type"] != "person.merge"
                    or existing_row["subject_id"] != survivor_person_id
                    or existing_row["payload_fingerprint"] != payload_fingerprint
                ):
                    raise DomainIdempotencyConflict()
                result = json.loads(existing_row["result_snapshot_json"])
                stored_receipt = json.loads(existing_row["receipt_json"])
                receipt = CommandReceipt(
                    command_id=command_id,
                    status=CommandStatus.REPLAYED,
                    entity_revision=str(stored_receipt["entity_revision"]),
                    store_id=str(stored_receipt["store_id"]),
                    invalidations=tuple(stored_receipt.get("invalidations") or ()),
                    operation_id=stored_receipt.get("operation_id"),
                )
                return result, receipt, True

            survivor_row = connection.execute(
                "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                (survivor_person_id, user_id),
            ).fetchone()
            merged_row = connection.execute(
                "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                (merged_person_id, user_id),
            ).fetchone()
            current_survivor = _row_to_memory(survivor_row) if survivor_row else None
            current_merged = _row_to_memory(merged_row) if merged_row else None
            if not isinstance(current_survivor, PersonMemory):
                raise DomainNotFoundError("保留人物不存在")
            if not isinstance(current_merged, PersonMemory):
                raise DomainNotFoundError("被合并人物不存在")

            from .promotion import PromotionRepository

            repository = PromotionRepository(self, connection)
            latest = preview_builder(repository, current_survivor, current_merged)
            if (
                entity_revision(current_survivor) != expected_survivor_revision
                or entity_revision(current_merged) != expected_merged_revision
                or current_survivor.card_revision != expected_survivor_card_revision
                or current_merged.card_revision != expected_merged_card_revision
            ):
                raise DomainRevisionConflict(
                    details={"latest": latest, "draft": draft}
                )
            if (
                current_survivor.status != PersonStatus.ACTIVE
                or current_merged.status != PersonStatus.ACTIVE
            ):
                raise DomainStateConflict("只能合并两个活跃人物")

            result, saved_survivor, saved_merged, invalidations, before_snapshot = operation(
                repository,
                current_survivor,
                current_merged,
            )
            if (
                not isinstance(result, dict)
                or not isinstance(saved_survivor, PersonMemory)
                or not isinstance(saved_merged, PersonMemory)
            ):
                raise ValueError("人物合并命令没有返回有效结果")

            final_revision = entity_revision(saved_survivor)
            receipt = CommandReceipt(
                command_id=command_id,
                status=CommandStatus.APPLIED,
                entity_revision=final_revision,
                store_id=store_id,
                invalidations=tuple(invalidations),
            )
            now_text = utc_now().isoformat()
            self._save_memory_change_with_connection(
                connection,
                user_id=user_id,
                command_id=command_id,
                source_memory_id=saved_survivor.id,
                source_revision=final_revision,
                change_kind="people_merged",
                reason=reason,
                affected=invalidations,
                created_at=now_text,
            )
            self._save_domain_command_with_connection(
                connection,
                user_id=user_id,
                store_id=store_id,
                command_id=command_id,
                command_type="person.merge",
                subject_id=survivor_person_id,
                payload_fingerprint=payload_fingerprint,
                before_snapshot=before_snapshot,
                result_snapshot=result,
                receipt=receipt.as_dict(),
                created_at=now_text,
            )
        return result, receipt, False

    def _save_domain_command_with_connection(
        self,
        connection: sqlite3.Connection,
        *,
        user_id: str,
        store_id: str,
        command_id: str,
        command_type: str,
        subject_id: str,
        payload_fingerprint: str,
        before_snapshot: dict[str, Any],
        result_snapshot: dict[str, Any],
        receipt: dict[str, Any],
        created_at: str,
    ) -> None:
        connection.execute(
            """
            INSERT INTO domain_command_records (
                id, user_id, store_id, command_id, command_type, subject_id,
                payload_fingerprint, before_snapshot_json, result_snapshot_json,
                receipt_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid4()),
                user_id,
                store_id,
                command_id,
                command_type,
                subject_id,
                payload_fingerprint,
                json.dumps(before_snapshot, ensure_ascii=False, sort_keys=True),
                json.dumps(result_snapshot, ensure_ascii=False, sort_keys=True),
                json.dumps(receipt, ensure_ascii=False, sort_keys=True),
                created_at,
            ),
        )

    def _save_memory_change_with_connection(
        self,
        connection: sqlite3.Connection,
        *,
        user_id: str,
        command_id: str,
        source_memory_id: str,
        source_revision: str,
        change_kind: str,
        reason: str,
        affected: list[dict[str, Any]],
        created_at: str,
    ) -> str:
        memory_change_id = str(uuid4())
        connection.execute(
            """
            INSERT INTO memory_change_records (
                id, user_id, command_id, source_memory_id, source_revision,
                change_kind, reason, affected_json, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (
                memory_change_id,
                user_id,
                command_id,
                source_memory_id,
                source_revision,
                change_kind,
                reason,
                json.dumps(affected, ensure_ascii=False, sort_keys=True),
                created_at,
            ),
        )
        registry = ChangeImpactRegistry()
        requirements = registry.requirements_for_change(
            user_id=user_id,
            memory_change_id=memory_change_id,
            source_memory_id=source_memory_id,
            source_revision=source_revision,
            change_kind=change_kind,
            reason=reason,
            affected=affected,
        )
        for requirement in requirements:
            requirement = self._hydrate_update_requirement_with_connection(
                connection,
                requirement,
            )
            self._save_update_requirement_with_connection(
                connection,
                requirement,
                created_at=created_at,
            )
        return memory_change_id

    def _hydrate_update_requirement_with_connection(
        self,
        connection: sqlite3.Connection,
        requirement: dict[str, Any],
    ) -> dict[str, Any]:
        user_id = str(requirement["user_id"])
        target_key = str(requirement["target_key"])
        target_id = str(requirement.get("target_memory_id") or "").strip()
        target: Any | None = None
        if target_id:
            target = self._get_memory_with_connection(connection, target_id)
            if target is None:
                target = self._profile_claim_by_id_with_connection(
                    connection,
                    user_id,
                    target_id,
                )
        if target is None and ":" in target_key:
            prefix, raw_ids = target_key.split(":", 1)
            ids = [item for item in raw_ids.split(",") if item]
            if prefix in {"pattern_resource", "resource_relation"} and len(ids) >= 2:
                row = connection.execute(
                    """
                    SELECT * FROM graph_edges
                    WHERE user_id = ?
                      AND (
                        (source_id = ? AND target_id = ?)
                        OR (source_id = ? AND target_id = ?)
                      )
                      AND edge_type = ?
                    """,
                    (
                        user_id,
                        ids[0],
                        ids[1],
                        ids[1],
                        ids[0],
                        EdgeType.PATTERN_RESOURCE.value,
                    ),
                ).fetchone()
                target = _row_to_edge(row) if row is not None else None
            elif prefix == "resource_effect" and len(ids) >= 2:
                row = connection.execute(
                    """
                    SELECT * FROM graph_edges
                    WHERE user_id = ?
                      AND (
                        (source_id = ? AND target_id = ?)
                        OR (source_id = ? AND target_id = ?)
                      )
                      AND edge_type IN (?, ?)
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    (
                        user_id,
                        ids[0],
                        ids[1],
                        ids[1],
                        ids[0],
                        EdgeType.RESOURCE_EFFECTIVE_IN.value,
                        EdgeType.RESOURCE_INEFFECTIVE_IN.value,
                    ),
                ).fetchone()
                target = _row_to_edge(row) if row is not None else None

        target_payload = (
            target.model_dump(mode="json")
            if hasattr(target, "model_dump")
            else {"target_key": target_key, "target_memory_id": target_id or None}
        )
        lifecycle_kind = target_key.partition(":")[0]
        lifecycle = None
        if lifecycle_kind in {"resource", "pattern", "answer", "profile_claim"} and target_id:
            row = connection.execute(
                """
                SELECT * FROM entity_lifecycle_overrides
                WHERE user_id = ? AND store_id = ?
                  AND entity_kind = ? AND entity_id = ?
                """,
                (user_id, self.store_version_id, lifecycle_kind, target_id),
            ).fetchone()
            if row is not None:
                lifecycle = self._lifecycle_override_payload(row)
        eligibility_payload = {
            **target_payload,
            **(
                {
                    "lifecycle_state": lifecycle["state"],
                    "reason": lifecycle["reason"],
                }
                if lifecycle is not None
                else {}
            ),
        }
        dependency_rows = connection.execute(
            """
            SELECT target_kind, target_key, source_kind, source_id,
                   content_fingerprint, eligibility_fingerprint,
                   analysis_version
            FROM understanding_dependencies
            WHERE user_id = ? AND store_id = ? AND target_key = ?
            ORDER BY target_kind, source_kind, source_id
            """,
            (user_id, self.store_version_id, target_key),
        ).fetchall()
        hydrated = dict(requirement)
        hydrated.update(
            {
                "expected_content_fingerprint": content_fingerprint(target_payload),
                "expected_eligibility_fingerprint": eligibility_fingerprint(
                    eligibility_payload
                ),
                "expected_dependency_fingerprint": dependency_fingerprint(
                    [dict(row) for row in dependency_rows]
                ),
            }
        )
        return hydrated

    def _save_update_requirement_with_connection(
        self,
        connection: sqlite3.Connection,
        requirement: dict[str, Any],
        *,
        created_at: str,
    ) -> None:
        connection.execute(
            """
            INSERT INTO understanding_update_requirements (
                id, user_id, store_id, memory_change_id, task_kind, target_key,
                target_memory_id, source_memory_id, source_revision,
                expected_content_fingerprint, expected_eligibility_fingerprint,
                expected_dependency_fingerprint, analysis_version, status,
                planned_operation_id, planned_subtask_id, created_at, completed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, NULL, ?, NULL)
            ON CONFLICT(
                user_id, store_id, memory_change_id, task_kind, target_key
            ) DO NOTHING
            """,
            (
                str(uuid4()),
                requirement["user_id"],
                self.store_version_id,
                requirement["memory_change_id"],
                requirement["task_kind"],
                requirement["target_key"],
                requirement["target_memory_id"],
                requirement["source_memory_id"],
                requirement["source_revision"],
                requirement["expected_content_fingerprint"],
                requirement["expected_eligibility_fingerprint"],
                requirement["expected_dependency_fingerprint"],
                requirement["analysis_version"],
                created_at,
            ),
        )

    def _save_lifecycle_override_with_connection(
        self,
        connection: sqlite3.Connection,
        *,
        user_id: str,
        entity_kind: str,
        entity_id: str,
        state: str,
        revision: int,
        command_id: str,
        previous_state: dict[str, Any],
        reason: str,
        created_at: str,
    ) -> dict[str, Any]:
        connection.execute(
            """
            INSERT INTO entity_lifecycle_overrides (
                id, user_id, store_id, entity_kind, entity_id, state, revision,
                command_id, previous_state_json, reason, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, store_id, entity_kind, entity_id) DO UPDATE SET
                state = excluded.state,
                revision = excluded.revision,
                command_id = excluded.command_id,
                previous_state_json = excluded.previous_state_json,
                reason = excluded.reason,
                updated_at = excluded.updated_at
            """,
            (
                str(uuid4()),
                user_id,
                self.store_version_id,
                entity_kind,
                entity_id,
                state,
                revision,
                command_id,
                json.dumps(previous_state, ensure_ascii=False, sort_keys=True),
                reason,
                created_at,
                created_at,
            ),
        )
        row = connection.execute(
            """
            SELECT * FROM entity_lifecycle_overrides
            WHERE user_id = ? AND store_id = ? AND entity_kind = ? AND entity_id = ?
            """,
            (user_id, self.store_version_id, entity_kind, entity_id),
        ).fetchone()
        if row is None:
            raise RuntimeError("生命周期覆盖写入后无法读取")
        return self._lifecycle_override_payload(row)

    @staticmethod
    def _lifecycle_override_payload(row: sqlite3.Row) -> dict[str, Any]:
        payload = dict(row)
        payload["previous_state"] = json.loads(payload.pop("previous_state_json") or "{}")
        return payload

    def get_lifecycle_override(
        self,
        user_id: str,
        entity_kind: str,
        entity_id: str,
        *,
        store_id: str | None = None,
    ) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM entity_lifecycle_overrides
                WHERE user_id = ? AND store_id = ? AND entity_kind = ? AND entity_id = ?
                """,
                (
                    user_id,
                    store_id or self.store_version_id,
                    entity_kind,
                    entity_id,
                ),
            ).fetchone()
        return self._lifecycle_override_payload(row) if row is not None else None

    def is_lifecycle_retired(
        self,
        user_id: str,
        entity_kind: str,
        entity_id: str,
        *,
        store_id: str | None = None,
    ) -> bool:
        override = self.get_lifecycle_override(
            user_id,
            entity_kind,
            entity_id,
            store_id=store_id,
        )
        return bool(override and override.get("state") == "retired")

    def list_lifecycle_overrides(
        self,
        user_id: str,
        *,
        entity_kind: str | None = None,
        state: str | None = None,
        store_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["user_id = ?", "store_id = ?"]
        values: list[Any] = [user_id, store_id or self.store_version_id]
        if entity_kind:
            clauses.append("entity_kind = ?")
            values.append(entity_kind)
        if state:
            clauses.append("state = ?")
            values.append(state)
        query = (
            "SELECT * FROM entity_lifecycle_overrides WHERE "
            + " AND ".join(clauses)
            + " ORDER BY updated_at DESC"
        )
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [self._lifecycle_override_payload(row) for row in rows]

    def list_update_requirements(
        self,
        user_id: str,
        *,
        store_id: str | None = None,
        status: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses = ["user_id = ?", "store_id = ?"]
        values: list[Any] = [user_id, store_id or self.store_version_id]
        if status:
            clauses.append("status = ?")
            values.append(status)
        safe_limit = max(1, min(int(limit), 5000))
        query = (
            "SELECT * FROM understanding_update_requirements WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at ASC, id ASC LIMIT ?"
        )
        values.append(safe_limit)
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [dict(row) for row in rows]

    def ensure_current_extraction_update_requirements(self, user_id: str) -> int:
        """Recover L2 work for applied source versions written without a change record."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            versions = connection.execute(
                """
                SELECT version.id, version.source_archive_id,
                       version.source_revision, version.source_input_fingerprint,
                       version.completed_at
                FROM source_extraction_heads AS head
                JOIN source_extraction_versions AS version
                  ON version.id = head.version_id
                WHERE head.user_id = ? AND head.store_id = ?
                  AND version.user_id = head.user_id
                  AND version.store_id = head.store_id
                  AND version.status = 'applied'
                  AND NOT EXISTS (
                      SELECT 1 FROM memory_change_records AS change
                      WHERE change.user_id = head.user_id
                        AND change.command_id = 'source-reconcile:' || version.id
                  )
                ORDER BY version.completed_at, version.id
                """,
                (user_id, self.store_version_id),
            ).fetchall()
            recovered = 0
            for version in versions:
                source = self._get_memory_with_connection(
                    connection, version["source_archive_id"],
                )
                if (
                    not isinstance(source, EventMemory)
                    or source.user_id != user_id
                    or source_input_fingerprint(source)
                    != version["source_input_fingerprint"]
                ):
                    continue
                affected = []
                result_rows = connection.execute(
                    """
                    SELECT event_id FROM source_extraction_results
                    WHERE version_id = ? AND user_id = ? AND store_id = ?
                    ORDER BY result_order
                    """,
                    (version["id"], user_id, self.store_version_id),
                ).fetchall()
                for result in result_rows:
                    event = self._get_memory_with_connection(
                        connection, result["event_id"],
                    )
                    if (
                        not isinstance(event, EventMemory)
                        or event.user_id != user_id
                        or event.source_archive_versions.get(source.id)
                        != version["source_input_fingerprint"]
                        or event.status in {EventStatus.RETIRED, EventStatus.DISCARDED}
                        or event.verification_status == VerificationStatus.REJECTED
                    ):
                        continue
                    affected.append({
                        "kind": "event", "entity_ids": [event.id],
                        "action": "extracted",
                    })
                if not affected:
                    continue
                self._save_memory_change_with_connection(
                    connection,
                    user_id=user_id,
                    command_id=f"source-reconcile:{version['id']}",
                    source_memory_id=source.id,
                    source_revision=version["source_revision"],
                    change_kind="source_reextracted",
                    reason="source_extraction_change_backfill",
                    affected=affected,
                    created_at=version["completed_at"],
                )
                recovered += len(affected)
            return recovered

    def list_understanding_dependencies(
        self,
        user_id: str,
        *,
        store_id: str | None = None,
        target_key: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["user_id = ?", "store_id = ?"]
        values: list[Any] = [user_id, store_id or self.store_version_id]
        if target_key:
            clauses.append("target_key = ?")
            values.append(target_key)
        query = (
            "SELECT * FROM understanding_dependencies WHERE "
            + " AND ".join(clauses)
            + " ORDER BY recorded_at DESC, id DESC"
        )
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [dict(row) for row in rows]

    def _save_understanding_dependency_with_connection(
        self,
        connection: sqlite3.Connection,
        *,
        user_id: str,
        target_kind: str,
        target_key: str,
        source_kind: str,
        source_id: str,
        content_fingerprint: str,
        eligibility_fingerprint: str,
        analysis_version: str,
        operation_id: str | None,
        recorded_at: str,
    ) -> None:
        connection.execute(
            """
            INSERT INTO understanding_dependencies (
                id, user_id, store_id, target_kind, target_key, source_kind,
                source_id, content_fingerprint, eligibility_fingerprint,
                analysis_version, operation_id, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(
                user_id, store_id, target_kind, target_key, source_kind, source_id
            ) DO UPDATE SET
                content_fingerprint = excluded.content_fingerprint,
                eligibility_fingerprint = excluded.eligibility_fingerprint,
                analysis_version = excluded.analysis_version,
                operation_id = excluded.operation_id,
                recorded_at = excluded.recorded_at
            """,
            (
                str(uuid4()),
                user_id,
                self.store_version_id,
                target_kind,
                target_key,
                source_kind,
                source_id,
                content_fingerprint,
                eligibility_fingerprint,
                analysis_version,
                operation_id,
                recorded_at,
            ),
        )

    def get_domain_command_record(
        self,
        user_id: str,
        command_id: str,
    ) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM domain_command_records
                WHERE user_id = ? AND command_id = ?
                """,
                (user_id, command_id),
            ).fetchone()
        if row is None:
            return None
        return {
            **dict(row),
            "before_snapshot": json.loads(row["before_snapshot_json"]),
            "result_snapshot": json.loads(row["result_snapshot_json"]),
            "receipt": json.loads(row["receipt_json"]),
        }

    def list_domain_command_records(self, user_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM domain_command_records
                WHERE user_id = ? ORDER BY created_at DESC
                """,
                (user_id,),
            ).fetchall()
        return [
            {
                **dict(row),
                "before_snapshot": json.loads(row["before_snapshot_json"]),
                "result_snapshot": json.loads(row["result_snapshot_json"]),
                "receipt": json.loads(row["receipt_json"]),
            }
            for row in rows
        ]

    def list_memory_change_records(self, user_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM memory_change_records
                WHERE user_id = ? ORDER BY created_at DESC
                """,
                (user_id,),
            ).fetchall()
        return [
            {**dict(row), "affected": json.loads(row["affected_json"])}
            for row in rows
        ]

    def invalidate_answer_evidence_transaction(
        self,
        user_id: str,
        event_id: str,
        *,
        operation_guard: dict[str, Any] | None = None,
    ) -> int:
        """Invalidate answer evidence under the same SQLite lock as the read.

        Source-event revision and answer review are competing writes.  Reading
        answers first and saving them later would allow an older answer
        snapshot to overwrite a review that just committed, so this seam
        performs the complete invalidation while holding ``BEGIN IMMEDIATE``.
        """

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if operation_guard is not None:
                self._validate_extraction_operation_with_connection(
                    connection,
                    operation_guard,
                )
            event_row = connection.execute(
                "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                (event_id, user_id),
            ).fetchone()
            event = _row_to_memory(event_row) if event_row else None
            answer_rows = connection.execute(
                """
                SELECT memory_type, content_json
                FROM memories
                WHERE user_id = ? AND memory_type = ?
                """,
                (user_id, MemoryType.ANSWER.value),
            ).fetchall()
            invalidated = 0
            for row in answer_rows:
                answer = _row_to_memory(row)
                if not isinstance(answer, AnswerMemory):
                    continue
                if event_id not in set(answer.source_event_ids) | set(answer.evidence_event_ids):
                    continue
                if answer.status == AnswerMemoryStatus.RETIRED:
                    continue
                if answer.status != AnswerMemoryStatus.NEEDS_REVIEW:
                    answer = answer.model_copy(
                        update={
                            "status": AnswerMemoryStatus.NEEDS_REVIEW,
                            "updated_at": utc_now(),
                        }
                    )
                    self._save_memory_with_connection(connection, answer)
                    invalidated += 1

                edge_rows = connection.execute(
                    """
                    SELECT * FROM graph_edges
                    WHERE user_id = ? AND source_id = ? AND target_id = ?
                      AND edge_type = ?
                    """,
                    (user_id, answer.id, event_id, EdgeType.ANSWER_EVIDENCE.value),
                ).fetchall()
                if edge_rows:
                    for edge_row in edge_rows:
                        edge = _row_to_edge(edge_row)
                        if edge.status in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}:
                            continue
                        properties = _answer_evidence_invalidation_properties(
                            answer,
                            event,
                            edge.properties,
                            event_id,
                        )
                        self._save_edge_with_connection(
                            connection,
                            edge.model_copy(
                                update={
                                    "status": EdgeStatus.PROPOSED,
                                    "properties": properties,
                                    "updated_at": utc_now(),
                                }
                            ),
                        )
                elif isinstance(event, EventMemory):
                    edge = Edge(
                        user_id=user_id,
                        source_id=answer.id,
                        target_id=event_id,
                        edge_type=EdgeType.ANSWER_EVIDENCE,
                        status=EdgeStatus.PROPOSED,
                        confidence=answer.confidence,
                        properties=_answer_evidence_invalidation_properties(
                            answer,
                            event,
                            None,
                            event_id,
                        ),
                    )
                    self._save_edge_with_connection(connection, edge)
            return invalidated

    def save_memory(self, node: MemoryRecord) -> MemoryRecord:
        with self._connect() as connection:
            node = self._save_memory_with_connection(connection, node)
        return node

    def source_archive_reconciliation_complete(self, user_id: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM source_archive_reconciliation WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        return row is not None

    def _ensure_source_extraction_legacy_baselines_with_connection(
        self,
        connection: sqlite3.Connection,
        user_id: str | None = None,
    ) -> int:
        """Backfill one conservative applied head for pre-SOURCE02 results."""

        if not _connection_has_tables(connection, SOURCE02_TABLES):
            return 0

        from .source_archive import is_manual_archive, is_source_archive

        clauses = ["memory_type = ?"]
        values: list[Any] = [MemoryType.EVENT.value]
        if user_id:
            clauses.append("user_id = ?")
            values.append(user_id)
        rows = connection.execute(
            "SELECT id, user_id, memory_type, content_json FROM memories WHERE "
            + " AND ".join(clauses),
            values,
        ).fetchall()
        events = [_row_to_memory(row) for row in rows]
        archives = {
            item.id: item
            for item in events
            if isinstance(item, EventMemory) and is_source_archive(item)
        }
        derived_by_source: dict[str, list[EventMemory]] = {key: [] for key in archives}
        edge_rows = connection.execute(
            """
            SELECT user_id, source_id, target_id, properties_json
            FROM graph_edges
            WHERE edge_type = ?
            """,
            (EdgeType.DERIVED_FROM.value,),
        ).fetchall()
        event_by_id = {
            item.id: item
            for item in events
            if isinstance(item, EventMemory) and item.id not in archives
        }
        for row in edge_rows:
            archive = archives.get(str(row["target_id"]))
            event = event_by_id.get(str(row["source_id"]))
            if archive is None or event is None or archive.user_id != event.user_id:
                continue
            properties = json.loads(row["properties_json"] or "{}")
            if properties.get("source") != "chunk_to_event_extraction":
                continue
            derived_by_source[archive.id].append(event)

        for archive in archives.values():
            if derived_by_source[archive.id]:
                continue
            references = {archive.id, str(archive.raw_ref or "")}
            derived_by_source[archive.id].extend(
                event
                for event in event_by_id.values()
                if event.user_id == archive.user_id
                and event.raw_ref
                and any(
                    reference and event.raw_ref.startswith(f"{reference}::event-")
                    for reference in references
                )
            )

        inserted = 0
        now = utc_now().isoformat()
        for archive in archives.values():
            existing = connection.execute(
                """
                SELECT 1 FROM source_extraction_heads
                WHERE user_id = ? AND store_id = ? AND source_archive_id = ?
                """,
                (archive.user_id, self.store_version_id, archive.id),
            ).fetchone()
            results = sorted(derived_by_source[archive.id], key=lambda item: item.id)
            if existing is not None or (
                not results
                and not (
                    is_manual_archive(archive)
                    and archive.status == EventStatus.ARCHIVED
                )
            ):
                continue
            version_id = new_source_extraction_version_id()
            fingerprint = source_input_fingerprint(archive)
            connection.execute(
                """
                INSERT INTO source_extraction_versions (
                    id, user_id, store_id, source_archive_id, operation_id,
                    source_revision, source_input_fingerprint, contract_version,
                    status, provider, model, source_snapshot_json, summary_json,
                    created_at, completed_at
                ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, 'legacy_baseline', NULL, NULL, ?, ?, ?, ?)
                """,
                (
                    version_id,
                    archive.user_id,
                    self.store_version_id,
                    archive.id,
                    source_revision(archive),
                    fingerprint,
                    SOURCE_EXTRACTION_CONTRACT_VERSION,
                    json.dumps(source_input_payload(archive), ensure_ascii=False, sort_keys=True),
                    json.dumps(
                        {"legacy": True, "result_count": len(results)},
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    now,
                    now,
                ),
            )
            for order, event in enumerate(results):
                legacy_correction_unknown = (
                    event.verification_status == VerificationStatus.USER_CORRECTED
                )
                legacy_model_snapshot = None
                legacy_correction_source = None
                if legacy_correction_unknown:
                    (
                        legacy_model_snapshot,
                        legacy_correction_source,
                    ) = self._legacy_user_correction_snapshot_with_connection(
                        connection,
                        event,
                    )
                    legacy_correction_unknown = legacy_model_snapshot is None
                connection.execute(
                    """
                    INSERT INTO source_extraction_results (
                        id, version_id, user_id, store_id, source_archive_id,
                        result_order, event_id, model_snapshot_json, resolution,
                        predecessor_event_ids_json, match_evidence_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, ?)
                    """,
                    (
                        f"{version_id}:result:{order}",
                        version_id,
                        archive.user_id,
                        self.store_version_id,
                        archive.id,
                        order,
                        event.id,
                        json.dumps(
                            {}
                            if legacy_correction_unknown
                            else legacy_model_snapshot
                            if legacy_model_snapshot is not None
                            else event.model_dump(mode="json"),
                            ensure_ascii=False,
                            sort_keys=True,
                        ),
                        (
                            "legacy_correction_unknown"
                            if legacy_correction_unknown
                            else "created"
                        ),
                        json.dumps(
                            {
                                "legacy_baseline": True,
                                "model_snapshot_known": not legacy_correction_unknown,
                                "preserve_user_value": (
                                    event.verification_status
                                    == VerificationStatus.USER_CORRECTED
                                ),
                                "explicit_user_correction": (
                                    event.verification_status
                                    == VerificationStatus.USER_CORRECTED
                                ),
                                "correction_source": legacy_correction_source,
                            },
                            sort_keys=True,
                        ),
                        now,
                    ),
                )
            connection.execute(
                """
                INSERT INTO source_extraction_heads (
                    user_id, store_id, source_archive_id, version_id, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (archive.user_id, self.store_version_id, archive.id, version_id, now),
            )
            inserted += 1
        return inserted

    @staticmethod
    def _legacy_user_correction_snapshot_with_connection(
        connection: sqlite3.Connection,
        event: EventMemory,
    ) -> tuple[dict[str, Any] | None, str | None]:
        command_table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'domain_command_records'"
        ).fetchone()
        if command_table is not None:
            row = connection.execute(
                """
                SELECT before_snapshot_json
                FROM domain_command_records
                WHERE user_id = ? AND subject_id = ? AND command_type = 'event.update'
                ORDER BY created_at ASC, id ASC
                LIMIT 1
                """,
                (event.user_id, event.id),
            ).fetchone()
            if row is not None:
                try:
                    snapshot = json.loads(row["before_snapshot_json"] or "{}")
                except (TypeError, ValueError):
                    snapshot = None
                if isinstance(snapshot, dict):
                    return snapshot, "domain_command"
        if 0 < len(event.revision_history) < 20:
            return event.revision_history[0].model_dump(mode="json"), "revision_history"
        return None, None

    def ensure_source_extraction_legacy_baselines(self, user_id: str | None = None) -> int:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            return self._ensure_source_extraction_legacy_baselines_with_connection(
                connection,
                user_id,
            )

    def _source_extraction_head_with_connection(
        self,
        connection: sqlite3.Connection,
        user_id: str,
        source_archive_id: str,
    ) -> dict[str, Any] | None:
        return self._source_extraction_heads_with_connection(
            connection,
            user_id,
            [source_archive_id],
        ).get(source_archive_id)

    def _source_extraction_heads_with_connection(
        self,
        connection: sqlite3.Connection,
        user_id: str,
        source_archive_ids: list[str],
    ) -> dict[str, dict[str, Any]]:
        unique_ids = list(dict.fromkeys(source_archive_ids))
        if not unique_ids or not _connection_has_tables(connection, SOURCE02_TABLES):
            return {}
        rows: list[sqlite3.Row] = []
        for start in range(0, len(unique_ids), 400):
            batch = unique_ids[start:start + 400]
            placeholders = ", ".join("?" for _ in batch)
            rows.extend(
                connection.execute(
                    """
                    SELECT version.*, head.updated_at AS head_updated_at
                    FROM source_extraction_heads AS head
                    JOIN source_extraction_versions AS version
                      ON version.id = head.version_id
                    WHERE head.user_id = ? AND head.store_id = ?
                      AND head.source_archive_id IN ("""
                    + placeholders
                    + ")",
                    [user_id, self.store_version_id, *batch],
                ).fetchall()
            )
        result_ids: dict[str, list[str]] = {}
        version_ids = [str(row["id"]) for row in rows]
        for start in range(0, len(version_ids), 400):
            batch = version_ids[start:start + 400]
            placeholders = ", ".join("?" for _ in batch)
            for result in connection.execute(
                """
                SELECT version_id, event_id FROM source_extraction_results
                WHERE version_id IN ("""
                + placeholders
                + ") AND event_id IS NOT NULL ORDER BY version_id, result_order",
                batch,
            ).fetchall():
                result_ids.setdefault(str(result["version_id"]), []).append(
                    str(result["event_id"])
                )
        return {
            str(row["source_archive_id"]): {
                "id": str(row["id"]),
                "version_id": str(row["id"]),
                "user_id": str(row["user_id"]),
                "store_id": str(row["store_id"]),
                "source_archive_id": str(row["source_archive_id"]),
                "operation_id": row["operation_id"],
                "source_revision": str(row["source_revision"]),
                "source_input_fingerprint": str(row["source_input_fingerprint"]),
                "contract_version": str(row["contract_version"]),
                "status": str(row["status"]),
                "provider": row["provider"],
                "model": row["model"],
                "source_snapshot": json.loads(row["source_snapshot_json"] or "{}"),
                "summary": json.loads(row["summary_json"] or "{}"),
                "created_at": str(row["created_at"]),
                "completed_at": str(row["completed_at"]),
                "head_updated_at": str(row["head_updated_at"]),
                "result_event_ids": result_ids.get(str(row["id"]), []),
            }
            for row in rows
        }

    def get_source_extraction_head(
        self,
        user_id: str,
        source_archive_id: str,
    ) -> dict[str, Any] | None:
        self.ensure_source_extraction_legacy_baselines(user_id)
        with self._connect() as connection:
            return self._source_extraction_head_with_connection(
                connection,
                user_id,
                source_archive_id,
            )

    @staticmethod
    def _source_extraction_results_with_connection(
        connection: sqlite3.Connection,
        version_id: str,
    ) -> list[dict[str, Any]]:
        rows = connection.execute(
            """
            SELECT * FROM source_extraction_results
            WHERE version_id = ?
            ORDER BY result_order
            """,
            (version_id,),
        ).fetchall()
        return [
            {
                "id": str(row["id"]),
                "version_id": str(row["version_id"]),
                "source_archive_id": str(row["source_archive_id"]),
                "result_order": int(row["result_order"]),
                "event_id": str(row["event_id"]) if row["event_id"] else None,
                "model_snapshot": json.loads(row["model_snapshot_json"] or "{}"),
                "resolution": str(row["resolution"]),
                "predecessor_event_ids": json.loads(
                    row["predecessor_event_ids_json"] or "[]"
                ),
                "match_evidence": json.loads(row["match_evidence_json"] or "{}"),
                "created_at": str(row["created_at"]),
            }
            for row in rows
        ]

    def source_reconciliation_snapshot(
        self,
        user_id: str,
        source_archive_id: str,
    ) -> dict[str, Any]:
        """Freeze every local revision a later model result must still match."""

        self.ensure_source_extraction_legacy_baselines(user_id)
        with self._connect() as connection:
            source_row = connection.execute(
                "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                (source_archive_id, user_id),
            ).fetchone()
            source = _row_to_memory(source_row) if source_row else None
            if not isinstance(source, EventMemory):
                raise DomainNotFoundError("原始档案不存在")
            head = self._source_extraction_head_with_connection(
                connection,
                user_id,
                source_archive_id,
            )
            if head is None:
                raise DomainStateConflict("原始档案尚无可供重提取的历史版本")
            results = self._source_extraction_results_with_connection(
                connection,
                head["version_id"],
            )
            event_ids = [
                str(item["event_id"])
                for item in results
                if item.get("event_id")
            ]
            event_revisions: dict[str, str] = {}
            mention_revisions: dict[str, str] = {}
            participant_edge_revisions: dict[str, str] = {}
            person_ids: set[str] = set()
            for event_id in event_ids:
                event_row = connection.execute(
                    "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                    (event_id, user_id),
                ).fetchone()
                event = _row_to_memory(event_row) if event_row else None
                if not isinstance(event, EventMemory):
                    raise DomainRevisionConflict("历史提取事件已经不存在，请刷新后重试")
                event_revisions[event.id] = entity_revision(event)
                mention_rows = connection.execute(
                    "SELECT content_json FROM person_mentions WHERE user_id = ? AND event_id = ?",
                    (user_id, event.id),
                ).fetchall()
                for mention_row in mention_rows:
                    mention = PersonMention.model_validate_json(
                        mention_row["content_json"]
                    )
                    mention_revisions[mention.id] = entity_revision(mention)
                    if mention.resolved_person_id:
                        person_ids.add(mention.resolved_person_id)
                edge_rows = connection.execute(
                    """
                    SELECT * FROM graph_edges
                    WHERE user_id = ? AND source_id = ? AND edge_type = ?
                    """,
                    (user_id, event.id, EdgeType.PARTICIPANT.value),
                ).fetchall()
                for edge_row in edge_rows:
                    edge = _row_to_edge(edge_row)
                    participant_edge_revisions[edge.id] = entity_revision(edge)
                    person_ids.add(edge.target_id)
            person_revisions: dict[str, str] = {}
            for person_id in sorted(person_ids):
                person_row = connection.execute(
                    "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                    (person_id, user_id),
                ).fetchone()
                person = _row_to_memory(person_row) if person_row else None
                if not isinstance(person, PersonMemory):
                    raise DomainRevisionConflict(
                        "人物资料已经不存在，请刷新后重试"
                    )
                person_revisions[person.id] = entity_revision(person)
            return {
                "source_archive_id": source.id,
                "source_revision": source_revision(source),
                "source_input_fingerprint": source_input_fingerprint(source),
                "head_version_id": head["version_id"],
                "event_revisions": event_revisions,
                "mention_revisions": mention_revisions,
                "participant_edge_revisions": participant_edge_revisions,
                "person_revisions": person_revisions,
            }

    def apply_source_reconciliation_transaction(
        self,
        *,
        user_id: str,
        source_archive_id: str,
        version_id: str,
        incoming_results: list[dict[str, Any]],
        expected_source_revision: str,
        expected_source_input_fingerprint: str,
        expected_head_version_id: str,
        expected_event_revisions: dict[str, str],
        expected_mention_revisions: dict[str, str],
        expected_participant_edge_revisions: dict[str, str],
        expected_person_revisions: dict[str, str],
        operation_guard: ExtractionOperationGuard,
        operation_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        associated_results_factory: Callable | None = None,
    ) -> dict[str, Any]:
        """Apply one source's model candidates under a single SQLite lock."""

        candidates: list[IncomingExtractionCandidate] = []
        for item in incoming_results:
            event = item.get("event") if isinstance(item, dict) else None
            if not isinstance(event, EventMemory) or event.user_id != user_id:
                raise ValueError("重提取结果缺少有效事件")
            candidates.append(
                IncomingExtractionCandidate(
                    event=event,
                    model_snapshot=(
                        dict(item.get("model_snapshot") or {})
                        if isinstance(item, dict)
                        else {}
                    ),
                )
            )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if (
                not isinstance(operation_guard, dict)
                or str(operation_guard.get("user_id") or "") != user_id
                or str(operation_guard.get("store_id") or "")
                != self.store_version_id
            ):
                raise StaleOperationError()
            self._validate_extraction_operation_with_connection(
                connection,
                operation_guard,
                source_ids=[source_archive_id],
            )
            guard_operation_id = str(operation_guard.get("operation_id") or "")
            if operation_id and operation_id != guard_operation_id:
                raise StaleOperationError()
            operation_id = guard_operation_id
            source_row = connection.execute(
                "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                (source_archive_id, user_id),
            ).fetchone()
            source = _row_to_memory(source_row) if source_row else None
            if not isinstance(source, EventMemory):
                raise DomainNotFoundError("原始档案不存在")
            actual_source_revision = source_revision(source)
            if actual_source_revision != expected_source_revision:
                raise DomainRevisionConflict(
                    "原始档案已被修改，请重新发起提取",
                    details={
                        "expected_source_revision": expected_source_revision,
                        "actual_source_revision": actual_source_revision,
                    },
                )
            actual_source_input_fingerprint = source_input_fingerprint(source)
            if actual_source_input_fingerprint != expected_source_input_fingerprint:
                raise DomainRevisionConflict(
                    "原始档案输入已经变化，请重新发起提取",
                    details={
                        "expected_source_input_fingerprint": expected_source_input_fingerprint,
                        "actual_source_input_fingerprint": actual_source_input_fingerprint,
                    },
                )
            head = self._source_extraction_head_with_connection(
                connection,
                user_id,
                source_archive_id,
            )
            actual_head_version_id = head["version_id"] if head else None
            if actual_head_version_id != expected_head_version_id:
                raise DomainRevisionConflict(
                    "来源提取版本已经变化，请重新发起提取",
                    details={
                        "expected_head_version_id": expected_head_version_id,
                        "actual_head_version_id": actual_head_version_id,
                    },
                )
            if head is None:
                raise DomainStateConflict("原始档案尚无可供重提取的历史版本")
            previous_rows = self._source_extraction_results_with_connection(
                connection,
                head["version_id"],
            )
            previous_results: list[PreviousExtractionResult] = []
            actual_event_revisions: dict[str, str] = {}
            actual_mention_revisions: dict[str, str] = {}
            previous_mentions_by_event: dict[str, list[PersonMention]] = {}
            previous_event_ids: list[str] = []
            for result_row in previous_rows:
                event_id = result_row.get("event_id")
                if not event_id:
                    continue
                event_row = connection.execute(
                    "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                    (event_id, user_id),
                ).fetchone()
                event = _row_to_memory(event_row) if event_row else None
                if not isinstance(event, EventMemory):
                    raise DomainRevisionConflict(
                        "历史提取事件已经不存在，请重新发起提取"
                    )
                previous_event_ids.append(event.id)
                actual_event_revisions[event.id] = entity_revision(event)
                mention_rows = connection.execute(
                    "SELECT content_json FROM person_mentions WHERE user_id = ? AND event_id = ?",
                    (user_id, event.id),
                ).fetchall()
                mentions = [
                    PersonMention.model_validate_json(row["content_json"])
                    for row in mention_rows
                ]
                previous_mentions_by_event[event.id] = mentions
                for mention in mentions:
                    actual_mention_revisions[mention.id] = entity_revision(mention)
                correction_rows = connection.execute(
                    """
                    SELECT before_snapshot_json, result_snapshot_json, created_at
                    FROM domain_command_records
                    WHERE user_id = ? AND subject_id = ?
                      AND command_type IN ('event.update', 'event.undo')
                    ORDER BY created_at ASC, id ASC
                    """,
                    (user_id, event.id),
                ).fetchall()
                corrected_at_by_field: dict[str, datetime] = {}
                for correction_row in correction_rows:
                    try:
                        before_snapshot = json.loads(
                            correction_row["before_snapshot_json"] or "{}"
                        )
                        result_snapshot = json.loads(
                            correction_row["result_snapshot_json"] or "{}"
                        )
                    except (TypeError, ValueError):
                        continue
                    corrected_at = _parse_datetime(correction_row["created_at"])
                    for field_name in event_business_changed_fields(
                        before_snapshot,
                        result_snapshot,
                        event,
                    ):
                        corrected_at_by_field[field_name] = corrected_at
                corrected_at = (
                    max(corrected_at_by_field.values())
                    if corrected_at_by_field
                    else event.updated_at
                    if event.verification_status == VerificationStatus.USER_CORRECTED
                    else None
                )
                previous_results.append(
                    PreviousExtractionResult(
                        event=event,
                        model_snapshot=dict(result_row["model_snapshot"]),
                        resolution=str(result_row["resolution"]),
                        match_evidence=dict(result_row["match_evidence"]),
                        mentions=tuple(mentions),
                        corrected_at=corrected_at,
                        corrected_at_by_field=corrected_at_by_field,
                    )
                )
            if actual_event_revisions != dict(expected_event_revisions):
                raise DomainRevisionConflict("事件内容已变化，请重新发起提取")
            if actual_mention_revisions != dict(expected_mention_revisions):
                raise DomainRevisionConflict("人物提及已变化，请重新发起提取")
            participant_rows = connection.execute(
                """
                SELECT * FROM graph_edges
                WHERE user_id = ? AND edge_type = ?
                """,
                (user_id, EdgeType.PARTICIPANT.value),
            ).fetchall()
            participant_edges = [
                _row_to_edge(row)
                for row in participant_rows
                if str(row["source_id"]) in set(previous_event_ids)
            ]
            actual_participant_revisions = {
                edge.id: entity_revision(edge) for edge in participant_edges
            }
            if actual_participant_revisions != dict(
                expected_participant_edge_revisions
            ):
                raise DomainRevisionConflict("人物关系已变化，请重新发起提取")
            person_ids = {
                mention.resolved_person_id
                for mentions in previous_mentions_by_event.values()
                for mention in mentions
                if mention.resolved_person_id
            }
            person_ids.update(edge.target_id for edge in participant_edges)
            actual_person_revisions: dict[str, str] = {}
            for person_id in sorted(person_ids):
                person_row = connection.execute(
                    "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                    (person_id, user_id),
                ).fetchone()
                person = _row_to_memory(person_row) if person_row else None
                if not isinstance(person, PersonMemory):
                    raise DomainRevisionConflict(
                        "人物资料已经不存在，请重新发起提取"
                    )
                actual_person_revisions[person.id] = entity_revision(person)
            if actual_person_revisions != dict(expected_person_revisions):
                raise DomainRevisionConflict("人物资料已变化，请重新发起提取")

            plan = reconcile_source_events(
                previous_results,
                candidates,
                source_changed_at=source.updated_at,
            )
            result = self._persist_source_reconciliation_with_connection(
                connection,
                source=source,
                version_id=version_id,
                operation_id=operation_id,
                provider=provider,
                model=model,
                plan=plan,
                previous_event_ids=previous_event_ids,
                previous_mentions_by_event=previous_mentions_by_event,
            )
            if associated_results_factory is not None:
                memories, edges = associated_results_factory([item.event for item in plan.results])
                for node in memories:
                    if node.user_id != user_id:
                        raise ValueError('提取结果不属于当前用户')
                    self._save_memory_with_connection(connection, node)
                for edge in edges:
                    self._save_edge_with_connection(connection, edge)
                result['associated_memories'] = [node.model_dump(mode='json') for node in memories]
            return result

    def _persist_source_reconciliation_with_connection(
        self,
        connection: sqlite3.Connection,
        *,
        source: EventMemory,
        version_id: str,
        operation_id: str | None,
        provider: str | None,
        model: str | None,
        plan: SourceReconciliationPlan,
        previous_event_ids: list[str],
        previous_mentions_by_event: dict[str, list[PersonMention]],
    ) -> dict[str, Any]:
        now = utc_now()
        previous_event_id_set = set(previous_event_ids)
        current_event_ids = {item.event.id for item in plan.results}
        matched_event_ids = {
            item.event.id
            for item in plan.results
            if item.resolution == "matched_1_to_1"
        }
        result_mentions_by_event = {
            item.event.id: list(item.mentions) for item in plan.results
        }

        for item in plan.results:
            existing = self._get_memory_with_connection(connection, item.event.id)
            if existing is not None and (
                item.resolution != "matched_1_to_1"
                or item.event.id not in previous_event_id_set
            ):
                raise DomainRevisionConflict("新提取事件标识已经被占用，请重新发起提取")
            item.event.source_archive_versions = {source.id: source_input_fingerprint(source)}
            self._save_memory_with_connection(
                connection,
                item.event,
                sync_profile_sources=False,
            )

        for event_id in matched_event_ids:
            current_mentions = {
                mention.id: mention
                for mention in result_mentions_by_event.get(event_id, [])
            }
            for previous in previous_mentions_by_event.get(event_id, []):
                if previous.id in current_mentions:
                    continue
                retired = previous.model_copy(
                    update={
                        "resolution_status": PersonMentionResolutionStatus.RETIRED,
                        "source": "source_reextract_retired",
                        "updated_at": now,
                    }
                )
                self._save_person_mention_with_connection(connection, retired)
        for mentions in result_mentions_by_event.values():
            for mention in mentions:
                existing_row = connection.execute(
                    "SELECT content_json FROM person_mentions WHERE id = ?",
                    (mention.id,),
                ).fetchone()
                if existing_row is not None:
                    existing = PersonMention.model_validate_json(
                        existing_row["content_json"]
                    )
                    if existing.event_id != mention.event_id:
                        raise DomainRevisionConflict(
                            "新提取人物提及标识已经被占用，请重新发起提取"
                        )
                self._save_person_mention_with_connection(connection, mention)

        from .identity_workflow import IdentityWorkflow
        from .promotion import PromotionRepository

        repository = PromotionRepository(self, connection)
        identity_workflow = IdentityWorkflow(
            repository,
            model_config_loader=lambda: {},
            model_call=lambda *args, **kwargs: {},
        )
        for event_id in matched_event_ids:
            event = next(item.event for item in plan.results if item.event.id == event_id)
            mentions = result_mentions_by_event.get(event_id, [])
            updated_edges = identity_workflow._recompute_participant_edges_for_event(
                event,
                mention_overrides=mentions,
                reason="source_reextract",
                repository=repository,
            )
            for edge in updated_edges:
                repository.save_edge(edge)

        existing_derived_rows = connection.execute(
            """
            SELECT * FROM graph_edges
            WHERE user_id = ? AND target_id = ? AND edge_type = ?
            """,
            (source.user_id, source.id, EdgeType.DERIVED_FROM.value),
        ).fetchall()
        existing_derived = {
            str(row["source_id"]): _row_to_edge(row) for row in existing_derived_rows
        }
        ambiguous_ids = set(plan.ambiguous_history_event_ids)
        for old_event_id in previous_event_ids:
            if old_event_id in current_event_ids:
                continue
            edge = existing_derived.get(old_event_id)
            if edge is None:
                continue
            reason = (
                "source_reextract_ambiguous"
                if old_event_id in ambiguous_ids
                else "source_reextract_superseded"
            )
            self._save_edge_with_connection(
                connection,
                edge.model_copy(
                    update={
                        "status": EdgeStatus.RETIRED,
                        "properties": {
                            **edge.properties,
                            "retired_reason": reason,
                            "replaced_by_source_extraction_version_id": version_id,
                        },
                        "updated_at": now,
                    }
                ),
            )
        for item in plan.results:
            existing = existing_derived.get(item.event.id)
            edge = Edge(
                id=existing.id if existing else str(uuid4()),
                user_id=source.user_id,
                source_id=item.event.id,
                target_id=source.id,
                edge_type=EdgeType.DERIVED_FROM,
                status=EdgeStatus.CONFIRMED,
                confidence=existing.confidence if existing else item.event.confidence,
                properties={
                    **(existing.properties if existing else {}),
                    "source": "source_reextract",
                    **({"provider": provider} if provider else {}),
                    "model": model or provider or "local-workflow",
                    "raw_ref": source.raw_ref or source.id,
                    "source_revision": source_revision(source),
                    "source_input_fingerprint": source_input_fingerprint(source),
                    "source_extraction_version_id": version_id,
                    "resolution": item.resolution,
                },
                created_at=existing.created_at if existing else now,
                updated_at=now,
            )
            self._save_edge_with_connection(connection, edge)

        extraction_results = [
            {
                "event": item.event,
                "model_snapshot": item.model_snapshot,
                "resolution": item.resolution,
                "predecessor_event_ids": list(item.predecessor_event_ids),
                "match_evidence": item.match_evidence,
            }
            for item in plan.results
        ]
        self._save_source_extraction_records_with_connection(
            connection,
            [
                {
                    "version_id": version_id,
                    "source": source,
                    "operation_id": operation_id,
                    "provider": provider,
                    "model": model,
                    "summary": dict(plan.summary),
                    "results": extraction_results,
                }
            ],
        )
        from .event_invalidations import collect_event_invalidations

        affected_items: list[dict[str, Any]] = []
        impacted_event_ids = list(
            dict.fromkeys(
                [
                    *(item.event.id for item in plan.results),
                    *plan.superseded_event_ids,
                    *plan.ambiguous_history_event_ids,
                ]
            )
        )
        for event_id in impacted_event_ids:
            event = repository.get_memory(event_id)
            if not isinstance(event, EventMemory):
                continue
            for invalidation in collect_event_invalidations(
                repository,
                event,
                reason="source_reextract",
            ):
                entry = dict(invalidation)
                if entry.get("kind") != "event":
                    entry["action"] = "manual_refresh_required"
                affected_items.append(entry)
        historical_ids = list(
            dict.fromkeys(
                [
                    *plan.superseded_event_ids,
                    *plan.ambiguous_history_event_ids,
                ]
            )
        )
        if historical_ids:
            affected_items.append(
                {
                    "kind": "source_history",
                    "entity_ids": historical_ids,
                    "reason": "source_reextract",
                }
            )
        affected = _merge_invalidation_entries(affected_items)
        self._save_memory_change_with_connection(
            connection,
            user_id=source.user_id,
            command_id=f"source-reconcile:{version_id}",
            source_memory_id=source.id,
            source_revision=source_revision(source),
            change_kind="source_reextracted",
            reason="source_reextract",
            affected=affected,
            created_at=now.isoformat(),
        )
        return {
            "version_id": version_id,
            "source_archive_id": source.id,
            "summary": dict(plan.summary),
            "events": [item.event.model_dump(mode="json") for item in plan.results],
            "superseded_event_ids": list(plan.superseded_event_ids),
            "ambiguous_history_event_ids": list(
                plan.ambiguous_history_event_ids
            ),
            "invalidations": affected,
        }

    def source_archive_extraction_states(
        self,
        user_id: str,
        archives: list[EventMemory],
        *,
        ensure_legacy: bool = True,
    ) -> dict[str, dict[str, Any]]:
        if ensure_legacy:
            self.ensure_source_extraction_legacy_baselines(user_id)
        with self._connect() as connection:
            source02_schema_installed = _connection_has_tables(
                connection,
                SOURCE02_TABLES,
            )
        if not source02_schema_installed:
            from .source_archive import extracted_source_archive_ids

            event_nodes = self.list_memories(user_id, MemoryType.EVENT)
            legacy_extracted_ids = extracted_source_archive_ids(
                self.list_edges(user_id, include_rejected=True),
                event_nodes,
            )
            states: dict[str, dict[str, Any]] = {}
            for archive in archives:
                state = source_extraction_state(archive, None)
                if archive.id in legacy_extracted_ids:
                    state = {
                        **state,
                        "status": "extracted",
                        "legacy_projection": True,
                    }
                states[archive.id] = state
            return states
        states: dict[str, dict[str, Any]] = {}
        with self._connect() as connection:
            heads = self._source_extraction_heads_with_connection(
                connection,
                user_id,
                [archive.id for archive in archives],
            )
            for archive in archives:
                states[archive.id] = source_extraction_state(
                    archive,
                    heads.get(archive.id),
                )
        return states

    def _event_source_projection_with_connection(
        self,
        connection: sqlite3.Connection,
        user_id: str,
        event_id: str,
    ) -> dict[str, Any]:
        if not _connection_has_tables(connection, SOURCE02_TABLES):
            return {
                "source_currency": "current",
                "source_extraction_version_id": None,
                "source_archive_id": None,
                "reconciliation": None,
            }
        rows = connection.execute(
            """
            SELECT result.version_id, result.source_archive_id,
                   head.version_id AS head_version_id,
                   version.source_input_fingerprint,
                   version.completed_at,
                   result.resolution,
                   result.predecessor_event_ids_json,
                   result.match_evidence_json
            FROM source_extraction_results AS result
            JOIN source_extraction_heads AS head
              ON head.user_id = result.user_id
             AND head.store_id = result.store_id
             AND head.source_archive_id = result.source_archive_id
            JOIN source_extraction_versions AS version
              ON version.id = head.version_id
            WHERE result.user_id = ? AND result.store_id = ?
              AND result.event_id = ?
            ORDER BY version.completed_at DESC, result.result_order ASC
            """,
            (user_id, self.store_version_id, event_id),
        ).fetchall()
        if not rows:
            return {
                "source_currency": "current",
                "source_extraction_version_id": None,
                "source_archive_id": None,
                "reconciliation": None,
            }
        current_rows = [
            row for row in rows if row["version_id"] == row["head_version_id"]
        ]
        selected = current_rows[0] if current_rows else rows[0]
        currency = "current"
        if not current_rows:
            currency = "superseded"
            source_ids = list(
                dict.fromkeys(str(row["source_archive_id"]) for row in rows)
            )
            for source_id in source_ids:
                ambiguous_rows = connection.execute(
                    """
                    SELECT result.version_id, result.source_archive_id,
                           head.version_id AS head_version_id,
                           version.source_input_fingerprint,
                           version.completed_at,
                           result.resolution,
                           result.predecessor_event_ids_json,
                           result.match_evidence_json
                    FROM source_extraction_heads AS head
                    JOIN source_extraction_versions AS version
                      ON version.id = head.version_id
                    JOIN source_extraction_results AS result
                      ON result.version_id = head.version_id
                    WHERE head.user_id = ? AND head.store_id = ?
                      AND head.source_archive_id = ?
                    ORDER BY result.result_order ASC
                    """,
                    (user_id, self.store_version_id, source_id),
                ).fetchall()
                ambiguous = next(
                    (
                        row
                        for row in ambiguous_rows
                        if event_id
                        in json.loads(row["predecessor_event_ids_json"] or "[]")
                    ),
                    None,
                )
                if ambiguous is not None:
                    selected = ambiguous
                    currency = "ambiguous_history"
                    break
        for row in current_rows:
            source_row = connection.execute(
                "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                (row["source_archive_id"], user_id),
            ).fetchone()
            source = _row_to_memory(source_row) if source_row else None
            if not isinstance(source, EventMemory):
                currency = "stale_source"
                break
            if source_input_fingerprint(source) != row["source_input_fingerprint"]:
                currency = "stale_source"
                break
        match_evidence = json.loads(selected["match_evidence_json"] or "{}")
        predecessor_ids = json.loads(
            selected["predecessor_event_ids_json"] or "[]"
        )
        return {
            "source_currency": currency,
            "source_extraction_version_id": str(selected["version_id"]),
            "source_archive_id": str(selected["source_archive_id"]),
            "reconciliation": {
                "resolution": str(selected["resolution"]),
                "conflict_fields": list(match_evidence.get("conflict_fields") or []),
                "predecessor_event_ids": list(predecessor_ids),
            },
        }

    def _event_source_currency_with_connection(
        self,
        connection: sqlite3.Connection,
        user_id: str,
        event_id: str,
    ) -> str:
        return str(
            self._event_source_projection_with_connection(
                connection,
                user_id,
                event_id,
            )["source_currency"]
        )

    def event_source_currency(self, user_id: str, event_id: str) -> str:
        """Return whether a derived event still matches its applied source head."""

        with self._connect() as connection:
            return self._event_source_currency_with_connection(
                connection,
                user_id,
                event_id,
            )

    def event_source_projection(self, user_id: str, event_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            return self._event_source_projection_with_connection(
                connection,
                user_id,
                event_id,
            )

    def _save_source_extraction_records_with_connection(
        self,
        connection: sqlite3.Connection,
        records: list[dict[str, Any]],
    ) -> None:
        now = utc_now().isoformat()
        for record in records:
            source = record.get("source")
            if not isinstance(source, EventMemory):
                raise ValueError("来源版本缺少有效原始档案")
            version_id = str(record.get("version_id") or new_source_extraction_version_id())
            results = [item for item in (record.get("results") or []) if isinstance(item, dict)]
            status = "applied" if results else "empty"
            operation_id = str(record.get("operation_id") or "").strip() or None
            source_snapshot = record.get("source_snapshot") or source_input_payload(source)
            summary = {
                "result_count": len(results),
                **(record.get("summary") or {}),
            }
            connection.execute(
                """
                INSERT INTO source_extraction_versions (
                    id, user_id, store_id, source_archive_id, operation_id,
                    source_revision, source_input_fingerprint, contract_version,
                    status, provider, model, source_snapshot_json, summary_json,
                    created_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    version_id,
                    source.user_id,
                    self.store_version_id,
                    source.id,
                    operation_id,
                    source_revision(source),
                    source_input_fingerprint(source),
                    SOURCE_EXTRACTION_CONTRACT_VERSION,
                    status,
                    str(record.get("provider") or "").strip() or None,
                    str(record.get("model") or "").strip() or None,
                    json.dumps(source_snapshot, ensure_ascii=False, sort_keys=True),
                    json.dumps(summary, ensure_ascii=False, sort_keys=True),
                    now,
                    now,
                ),
            )
            for order, item in enumerate(results):
                event = item.get("event")
                event_id = event.id if isinstance(event, EventMemory) else str(item.get("event_id") or "") or None
                connection.execute(
                    """
                    INSERT INTO source_extraction_results (
                        id, version_id, user_id, store_id, source_archive_id,
                        result_order, event_id, model_snapshot_json, resolution,
                        predecessor_event_ids_json, match_evidence_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"{version_id}:result:{order}",
                        version_id,
                        source.user_id,
                        self.store_version_id,
                        source.id,
                        order,
                        event_id,
                        json.dumps(item.get("model_snapshot") or {}, ensure_ascii=False, sort_keys=True),
                        str(item.get("resolution") or "created"),
                        json.dumps(item.get("predecessor_event_ids") or [], ensure_ascii=False, sort_keys=True),
                        json.dumps(item.get("match_evidence") or {}, ensure_ascii=False, sort_keys=True),
                        now,
                    ),
                )
            connection.execute(
                """
                INSERT INTO source_extraction_heads (
                    user_id, store_id, source_archive_id, version_id, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id, store_id, source_archive_id) DO UPDATE SET
                    version_id = excluded.version_id,
                    updated_at = excluded.updated_at
                """,
                (source.user_id, self.store_version_id, source.id, version_id, now),
            )

    def _save_source_archive_memory_with_connection(
        self,
        connection: sqlite3.Connection,
        node: EventMemory,
        *,
        archive_identity: str,
        normalized_text: str,
        edges: list[Edge] | None = None,
        expected_status: EventStatus | None = None,
        expected_updated_at: datetime | None = None,
        operation_guard: dict[str, Any] | None = None,
    ) -> tuple[EventMemory, str | None]:
        self._assert_source_archive_writable_with_connection(
            connection,
            user_id=node.user_id,
            source_ids=[node.id],
            operation_guard=operation_guard,
        )
        if expected_status is not None or expected_updated_at is not None:
            current_row = connection.execute(
                "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                (node.id, node.user_id),
            ).fetchone()
            current_node = _row_to_memory(current_row) if current_row else None
            if not isinstance(current_node, EventMemory):
                raise ValueError("事件不存在")
            if (
                expected_status is not None
                and current_node.status != expected_status
            ) or (
                expected_updated_at is not None
                and current_node.updated_at != expected_updated_at
            ):
                raise ValueError("事件已被其他审核处理，请刷新后重试")
        connection.execute(
            "DELETE FROM source_archive_identities WHERE memory_id = ?",
            (node.id,),
        )
        row = connection.execute(
            """
            SELECT memory_id, normalized_text
            FROM source_archive_identities
            WHERE user_id = ? AND archive_identity = ?
            """,
            (node.user_id, archive_identity),
        ).fetchone()
        existing = None
        if row is not None:
            if row["normalized_text"] != normalized_text:
                raise ValueError("原始档案身份哈希冲突")
            memory_row = connection.execute(
                "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                (row["memory_id"], node.user_id),
            ).fetchone()
            if memory_row is None:
                connection.execute(
                    "DELETE FROM source_archive_identities WHERE memory_id = ?",
                    (row["memory_id"],),
                )
            else:
                existing = _row_to_memory(memory_row)

        if existing is not None and existing.id != node.id:
            if _archive_order(node) < _archive_order(existing):
                self._repoint_memory_references_with_connection(
                    connection,
                    node.user_id,
                    existing.id,
                    node.id,
                )
                self._delete_memory_records_with_connection(
                    connection,
                    node.user_id,
                    [existing.id],
                )
                self._save_memory_with_connection(connection, node)
                winner = node
                duplicate_id = existing.id
            else:
                self._repoint_memory_references_with_connection(
                    connection,
                    node.user_id,
                    node.id,
                    existing.id,
                )
                self._delete_memory_records_with_connection(
                    connection,
                    node.user_id,
                    [node.id],
                )
                winner = existing
                duplicate_id = node.id
        else:
            self._save_memory_with_connection(connection, node)
            winner = node
            duplicate_id = None

        connection.execute(
            """
            INSERT INTO source_archive_identities (
                user_id, archive_identity, normalized_text, memory_id,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, archive_identity) DO UPDATE SET
                normalized_text = excluded.normalized_text,
                memory_id = excluded.memory_id,
                created_at = excluded.created_at,
                updated_at = excluded.updated_at
            """,
            (
                winner.user_id,
                archive_identity,
                normalized_text,
                winner.id,
                winner.created_at.isoformat(),
                winner.updated_at.isoformat(),
            ),
        )
        for edge in edges or []:
            persisted_edge = edge
            if edge.source_id == node.id and winner.id != node.id:
                persisted_edge = edge.model_copy(update={"source_id": winner.id})
            self._save_edge_with_connection(connection, persisted_edge)
        return winner, duplicate_id

    def save_source_archive_memory(
        self,
        node: EventMemory,
        *,
        archive_identity: str,
        normalized_text: str,
        edges: list[Edge] | None = None,
        memory_change: dict[str, Any] | None = None,
        expected_status: EventStatus | None = None,
        expected_updated_at: datetime | None = None,
        operation_guard: dict[str, Any] | None = None,
    ) -> tuple[EventMemory, str | None]:
        """Save one archive while atomically keeping the earliest identity owner."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            saved, duplicate_id = self._save_source_archive_memory_with_connection(
                connection,
                node,
                archive_identity=archive_identity,
                normalized_text=normalized_text,
                edges=edges,
                expected_status=expected_status,
                expected_updated_at=expected_updated_at,
                operation_guard=operation_guard,
            )
            if memory_change is not None and saved.id == node.id:
                change = dict(memory_change)
                self._save_memory_change_with_connection(
                    connection,
                    user_id=str(change["user_id"]),
                    command_id=str(change["command_id"]),
                    source_memory_id=saved.id,
                    source_revision=entity_revision(saved),
                    change_kind=str(change["change_kind"]),
                    reason=str(change["reason"]),
                    affected=list(change.get("affected") or []),
                    created_at=str(change["created_at"]),
                )
            return saved, duplicate_id

    def rebuild_source_archive_index(
        self,
        user_id: str,
        entries: list[dict[str, str]],
        duplicates: list[tuple[str, str]],
    ) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            for duplicate_id, winner_id in duplicates:
                self._repoint_memory_references_with_connection(
                    connection,
                    user_id,
                    duplicate_id,
                    winner_id,
                )
                self._delete_memory_records_with_connection(
                    connection,
                    user_id,
                    [duplicate_id],
                )
            connection.execute(
                "DELETE FROM source_archive_identities WHERE user_id = ?",
                (user_id,),
            )
            for entry in entries:
                connection.execute(
                    """
                    INSERT INTO source_archive_identities (
                        user_id, archive_identity, normalized_text, memory_id,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id,
                        entry["archive_identity"],
                        entry["normalized_text"],
                        entry["memory_id"],
                        entry["created_at"],
                        entry["created_at"],
                    ),
                )
            connection.execute(
                """
                INSERT INTO source_archive_reconciliation (user_id, completed_at)
                VALUES (?, ?)
                ON CONFLICT(user_id) DO UPDATE SET completed_at = excluded.completed_at
                """,
                (user_id, utc_now().isoformat()),
            )

    def delete_source_archive_records(
        self,
        user_id: str,
        memory_ids: list[str],
        *,
        operation_guard: dict[str, Any] | None = None,
    ) -> None:
        if not memory_ids:
            return
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._assert_source_archive_writable_with_connection(
                connection,
                user_id=user_id,
                source_ids=memory_ids,
                operation_guard=operation_guard,
            )
            self._delete_memory_records_with_connection(connection, user_id, memory_ids)

    def _repoint_memory_references_with_connection(
        self,
        connection: sqlite3.Connection,
        user_id: str,
        old_id: str,
        new_id: str,
    ) -> None:
        if old_id == new_id:
            return

        old_head = connection.execute(
            """
            SELECT version_id FROM source_extraction_heads
            WHERE user_id = ? AND store_id = ? AND source_archive_id = ?
            """,
            (user_id, self.store_version_id, old_id),
        ).fetchone()
        new_head = connection.execute(
            """
            SELECT version_id FROM source_extraction_heads
            WHERE user_id = ? AND store_id = ? AND source_archive_id = ?
            """,
            (user_id, self.store_version_id, new_id),
        ).fetchone()
        if old_head is not None:
            if new_head is not None:
                connection.execute(
                    """
                    DELETE FROM source_extraction_heads
                    WHERE user_id = ? AND store_id = ? AND source_archive_id = ?
                    """,
                    (user_id, self.store_version_id, old_id),
                )
            else:
                connection.execute(
                    """
                    UPDATE source_extraction_heads SET source_archive_id = ?, updated_at = ?
                    WHERE user_id = ? AND store_id = ? AND source_archive_id = ?
                    """,
                    (new_id, utc_now().isoformat(), user_id, self.store_version_id, old_id),
                )
        connection.execute(
            """
            UPDATE source_extraction_versions SET source_archive_id = ?
            WHERE user_id = ? AND store_id = ? AND source_archive_id = ?
            """,
            (new_id, user_id, self.store_version_id, old_id),
        )
        connection.execute(
            """
            UPDATE source_extraction_results SET source_archive_id = ?
            WHERE user_id = ? AND store_id = ? AND source_archive_id = ?
            """,
            (new_id, user_id, self.store_version_id, old_id),
        )

        edge_rows = connection.execute(
            """
            SELECT * FROM graph_edges
            WHERE user_id = ? AND (source_id = ? OR target_id = ?)
            """,
            (user_id, old_id, old_id),
        ).fetchall()
        for row in edge_rows:
            source_id = new_id if row["source_id"] == old_id else row["source_id"]
            target_id = new_id if row["target_id"] == old_id else row["target_id"]
            if source_id == target_id:
                connection.execute("DELETE FROM graph_edges WHERE id = ?", (row["id"],))
                continue
            try:
                connection.execute(
                    """
                    UPDATE graph_edges
                    SET source_id = ?, target_id = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (source_id, target_id, utc_now().isoformat(), row["id"]),
                )
            except sqlite3.IntegrityError:
                connection.execute("DELETE FROM graph_edges WHERE id = ?", (row["id"],))

        mention_rows = connection.execute(
            "SELECT id, content_json FROM person_mentions WHERE user_id = ? AND event_id = ?",
            (user_id, old_id),
        ).fetchall()
        for row in mention_rows:
            content = json.loads(row["content_json"])
            content["event_id"] = new_id
            connection.execute(
                """
                UPDATE person_mentions
                SET event_id = ?, content_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_id,
                    json.dumps(content, ensure_ascii=False),
                    utc_now().isoformat(),
                    row["id"],
                ),
            )

        memory_rows = connection.execute(
            "SELECT id, content_json FROM memories WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        for row in memory_rows:
            content = json.loads(row["content_json"])
            content, changed = _rewrite_memory_references(
                content,
                old_id=old_id,
                new_id=new_id,
            )
            if changed:
                connection.execute(
                    "UPDATE memories SET content_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(content, ensure_ascii=False), utc_now().isoformat(), row["id"]),
                )

        candidate_rows = connection.execute(
            "SELECT id, content_json FROM person_identity_candidates WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        for row in candidate_rows:
            content = json.loads(row["content_json"])
            content, changed = _rewrite_memory_references(
                content,
                old_id=old_id,
                new_id=new_id,
            )
            if not changed:
                continue
            connection.execute(
                "UPDATE person_identity_candidates SET content_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(content, ensure_ascii=False), utc_now().isoformat(), row["id"]),
            )

        draft_rows = connection.execute(
            "SELECT id, source_event_ids_json, content_json FROM extraction_drafts WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        for row in draft_rows:
            source_ids = json.loads(row["source_event_ids_json"])
            if not isinstance(source_ids, list) or old_id not in source_ids:
                continue
            updated_ids = list(dict.fromkeys(new_id if value == old_id else value for value in source_ids))
            payload = json.loads(row["content_json"])
            payload["source_event_ids"] = updated_ids
            connection.execute(
                """
                UPDATE extraction_drafts
                SET source_event_ids_json = ?, content_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    json.dumps(updated_ids, ensure_ascii=False),
                    json.dumps(payload, ensure_ascii=False),
                    utc_now().isoformat(),
                    row["id"],
                ),
            )

        connection.execute("DELETE FROM memory_embeddings WHERE memory_id = ?", (old_id,))

    def _delete_memory_records_with_connection(
        self,
        connection: sqlite3.Connection,
        user_id: str,
        memory_ids: list[str],
    ) -> None:
        ids = list(dict.fromkeys(str(item) for item in memory_ids if str(item).strip()))
        if not ids:
            return
        removed_ids = set(ids)
        # Remove deleted evidence IDs from dependent answers.  A multi-event
        # answer remains traceable through its surviving events, but it must
        # be re-confirmed before recall; only an answer with no evidence left
        # is removed as an untraceable orphan.
        answer_rows = connection.execute(
            "SELECT id, memory_type, content_json FROM memories WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        for row in answer_rows:
            if row["id"] in removed_ids or row["memory_type"] != MemoryType.ANSWER.value:
                continue
            content = json.loads(row["content_json"])
            changed = False
            remaining_references: set[str] = set()
            for key in ("source_event_ids", "evidence_event_ids"):
                raw_references = content.get(key)
                if not isinstance(raw_references, list):
                    continue
                rewritten = [
                    str(value)
                    for value in raw_references
                    if str(value).strip() and str(value) not in removed_ids
                ]
                remaining_references.update(rewritten)
                if rewritten != raw_references:
                    content[key] = rewritten
                    changed = True
            if not changed:
                continue
            if remaining_references:
                if content.get("status") not in {
                    AnswerMemoryStatus.RETIRED.value,
                    AnswerMemoryStatus.NEEDS_REVIEW.value,
                }:
                    content["status"] = AnswerMemoryStatus.NEEDS_REVIEW.value
                now = utc_now().isoformat()
                content["updated_at"] = now
                connection.execute(
                    "UPDATE memories SET content_json = ?, updated_at = ? WHERE user_id = ? AND id = ?",
                    (json.dumps(content, ensure_ascii=False), now, user_id, row["id"]),
                )
            else:
                ids.append(row["id"])
                removed_ids.add(row["id"])
        placeholders = ", ".join("?" for _ in ids)
        values = [user_id, *ids]

        candidate_rows = connection.execute(
            "SELECT id, content_json FROM person_identity_candidates WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        for row in candidate_rows:
            content = json.loads(row["content_json"])
            content, changed = _rewrite_memory_references(
                content,
                removed_ids=removed_ids,
            )
            if not changed:
                continue
            if not content.get("source_event_ids"):
                connection.execute("DELETE FROM person_identity_candidates WHERE id = ?", (row["id"],))
            else:
                connection.execute(
                    "UPDATE person_identity_candidates SET content_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(content, ensure_ascii=False), utc_now().isoformat(), row["id"]),
                )

        memory_rows = connection.execute(
            "SELECT id, memory_type, content_json FROM memories WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        for row in memory_rows:
            if row["id"] in ids:
                continue
            if row["memory_type"] == MemoryType.USER_DYNAMICS_PROFILE.value:
                # Claim evidence IDs and review snapshots are durable audit,
                # including when the referenced source is physically removed.
                continue
            content = json.loads(row["content_json"])
            prior_pattern_evidence = (
                list(content.get("evidence_event_ids") or [])
                if row["memory_type"] == MemoryType.PATTERN_BELIEF.value
                else []
            )
            content, changed = _rewrite_memory_references(
                content,
                removed_ids=removed_ids,
            )
            if row["memory_type"] == MemoryType.PATTERN_BELIEF.value:
                remaining_pattern_evidence = list(content.get("evidence_event_ids") or [])
                removed_pattern_evidence = [
                    event_id
                    for event_id in prior_pattern_evidence
                    if event_id not in remaining_pattern_evidence
                ]
                if removed_pattern_evidence:
                    review_event_ids = list(
                        dict.fromkeys(
                            [
                                *(content.get("evidence_review_event_ids") or []),
                                *removed_pattern_evidence,
                            ]
                        )
                    )
                    content["evidence_review_status"] = "needs_review"
                    content["evidence_review_reason"] = "source_event_deleted"
                    content["evidence_review_event_ids"] = review_event_ids
                    changed = True
            if changed:
                connection.execute(
                    "UPDATE memories SET content_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(content, ensure_ascii=False), utc_now().isoformat(), row["id"]),
                )

        connection.execute(
            f"DELETE FROM insight_confirmations WHERE user_id = ? AND insight_id IN ({placeholders})",
            values,
        )
        connection.execute(
            f"DELETE FROM person_mentions WHERE user_id = ? AND event_id IN ({placeholders})",
            values,
        )
        connection.execute(
            f"DELETE FROM memory_embeddings WHERE user_id = ? AND memory_id IN ({placeholders})",
            values,
        )
        # Pattern/resource relations do not point at events as graph
        # endpoints, so the generic edge delete below would otherwise leave
        # their event evidence silently confirmed.  Mark each removed event
        # while it is still readable and before the source row is deleted.
        for removed_id in ids:
            self._invalidate_pattern_resource_evidence_with_connection(
                connection,
                user_id,
                removed_id,
                reason="source_event_deleted",
            )
        connection.execute(
            f"DELETE FROM graph_edges WHERE user_id = ? AND (source_id IN ({placeholders}) OR target_id IN ({placeholders}))",
            [user_id, *ids, *ids],
        )
        connection.execute(
            f"DELETE FROM source_archive_identities WHERE user_id = ? AND memory_id IN ({placeholders})",
            values,
        )
        connection.execute(
            f"UPDATE source_extraction_results SET event_id = NULL "
            f"WHERE user_id = ? AND event_id IN ({placeholders})",
            values,
        )
        source_version_rows = connection.execute(
            f"SELECT id FROM source_extraction_versions "
            f"WHERE user_id = ? AND source_archive_id IN ({placeholders})",
            values,
        ).fetchall()
        source_version_ids = [str(row["id"]) for row in source_version_rows]
        if source_version_ids:
            version_placeholders = ", ".join("?" for _ in source_version_ids)
            connection.execute(
                f"DELETE FROM source_extraction_heads WHERE version_id IN ({version_placeholders})",
                source_version_ids,
            )
            connection.execute(
                f"DELETE FROM source_extraction_versions WHERE id IN ({version_placeholders})",
                source_version_ids,
            )
        draft_rows = connection.execute(
            "SELECT id, source_event_ids_json FROM extraction_drafts WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        for row in draft_rows:
            source_ids = json.loads(row["source_event_ids_json"])
            if isinstance(source_ids, list) and set(source_ids).intersection(ids):
                connection.execute("DELETE FROM extraction_drafts WHERE id = ?", (row["id"],))
        connection.execute(
            f"DELETE FROM memories WHERE user_id = ? AND id IN ({placeholders})",
            values,
        )
        self._sync_profile_sources_with_connection(connection, user_id)

    def get_memories_by_ids(
        self,
        user_id: str,
        memory_ids: list[str],
    ) -> dict[str, MemoryRecord]:
        unique_ids = list(dict.fromkeys(memory_ids))
        rows: list[sqlite3.Row] = []
        with self._connect() as connection:
            for start in range(0, len(unique_ids), 400):
                batch = unique_ids[start:start + 400]
                placeholders = ", ".join("?" for _ in batch)
                rows.extend(
                    connection.execute(
                        "SELECT memory_type, content_json FROM memories "
                        f"WHERE user_id = ? AND id IN ({placeholders})",
                        [user_id, *batch],
                    ).fetchall()
                )
        memories = [_row_to_memory(row) for row in rows]
        return {memory.id: memory for memory in memories}

    def get_memory(self, memory_id: str) -> MemoryRecord | None:
        session = self._read_context.get()
        if session is not None and session.snapshot is not None:
            memory = session.snapshot.get_memory(memory_id)
            if memory is not None:
                return memory
        with self._connect() as connection:
            row = connection.execute(
                "SELECT memory_type, content_json FROM memories WHERE id = ?",
                (memory_id,),
            ).fetchone()
        return _row_to_memory(row) if row else None

    def get_answer_review(
        self,
        user_id: str,
        idempotency_key: str,
    ) -> AnswerReviewRecord | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM answer_review_records
                WHERE user_id = ? AND idempotency_key = ?
                """,
                (user_id, idempotency_key),
            ).fetchone()
        return _row_to_answer_review(row) if row else None

    def list_answer_reviews(
        self,
        user_id: str,
        *,
        answer_id: str | None = None,
    ) -> list[AnswerReviewRecord]:
        clauses = ["user_id = ?"]
        values: list[Any] = [user_id]
        if answer_id:
            clauses.append("answer_id = ?")
            values.append(answer_id)
        query = (
            "SELECT * FROM answer_review_records WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC"
        )
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [_row_to_answer_review(row) for row in rows]

    def list_memories(
        self,
        user_id: str,
        memory_type: MemoryType | None = None,
        status: str | None = None,
    ) -> list[MemoryRecord]:
        snapshot = self._session_snapshot(user_id)
        if snapshot is not None:
            return snapshot.list_memories(user_id, memory_type, status)
        clauses = ["user_id = ?"]
        values: list[Any] = [user_id]
        if memory_type is not None:
            clauses.append("memory_type = ?")
            values.append(memory_type.value)
        if status is not None:
            clauses.append("status = ?")
            values.append(status)
        query = (
            "SELECT memory_type, content_json FROM memories WHERE "
            + " AND ".join(clauses)
            + " ORDER BY updated_at DESC"
        )
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [_row_to_memory(row) for row in rows]

    def list_memory_versions(
        self,
        user_id: str,
        memory_type: MemoryType | None = None,
    ) -> list[tuple[str, str]]:
        """Read collection generation inputs without deserializing memory JSON."""

        clauses = ["user_id = ?"]
        values: list[Any] = [user_id]
        if memory_type is not None:
            clauses.append("memory_type = ?")
            values.append(memory_type.value)
        query = (
            "SELECT id, updated_at, COALESCE(status, '') AS status FROM memories WHERE "
            + " AND ".join(clauses)
            + " ORDER BY id"
        )
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [
            (str(row["id"]), f"{row['updated_at']}:{row['status']}")
            for row in rows
        ]

    def read_event_fields(self, user_id: str) -> dict[str, dict[str, Any]] | None:
        """Stable graph fields, read directly from columns; None on older stores."""
        from . import memory_read_fields

        with self._connect() as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN")
            if not memory_read_fields.projection_ready(connection):
                return None
            return memory_read_fields.read_event_fields(connection, user_id)

    def query_memory_fields(
        self, user_id: str, **filters: Any,
    ) -> list[MemoryRecord]:
        """Indexed field candidates; callers still enforce domain eligibility."""
        from .memory_read_fields import query_memory_ids

        with self._connect() as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN")
            ids = query_memory_ids(connection, user_id, **filters)
            result = {}
            for start in range(0, len(ids), 400):
                batch = ids[start:start + 400]
                rows = connection.execute(
                    "SELECT id,memory_type,content_json FROM memories WHERE user_id=? "
                    f"AND id IN ({','.join('?' for _ in batch)})",
                    [user_id, *batch],
                ).fetchall()
                result.update((str(row['id']), _row_to_memory(row)) for row in rows)
            return [result[item_id] for item_id in ids if item_id in result]

    def list_source_archive_versions(self, user_id: str) -> list[tuple[str, str]]:
        """Read archive and extraction-head revisions for cursor invalidation."""

        versions = self.list_memory_versions(user_id, MemoryType.EVENT)
        with self._connect() as connection:
            if _connection_has_tables(connection, SOURCE02_TABLES):
                versions.extend(
                    (
                        f"head:{row['source_archive_id']}",
                        f"{row['version_id']}:{row['updated_at']}",
                    )
                    for row in connection.execute(
                        """
                        SELECT source_archive_id, version_id, updated_at
                        FROM source_extraction_heads
                        WHERE user_id = ? AND store_id = ?
                        ORDER BY source_archive_id
                        """,
                        (user_id, self.store_version_id),
                    ).fetchall()
                )
            versions.extend(
                (
                    f"claim:{row['source_archive_id']}",
                    f"{row['operation_id']}:{row['updated_at']}:{row['lease_expires_at']}",
                )
                for row in connection.execute(
                    """
                    SELECT source_archive_id, operation_id, updated_at, lease_expires_at
                    FROM source_archive_claims
                    WHERE user_id = ?
                    ORDER BY source_archive_id
                    """,
                    (user_id,),
                ).fetchall()
            )
        return versions

    def _paged_generation_versions_with_connection(
        self,
        connection: sqlite3.Connection,
        user_id: str,
        *,
        collection: str,
    ) -> list[tuple[str, str]]:
        from .memory_read_fields import projection_ready

        structured = projection_ready(connection)
        source_table = "memory_read_fields" if structured else "memories"
        raw_ref = "raw_ref" if structured else "json_extract(content_json, '$.raw_ref')"
        source = "source" if structured else "json_extract(content_json, '$.source')"
        origin = "origin" if structured else "json_extract(content_json, '$.origin')"
        if collection == "timeline":
            collection_filter = f"""
              AND status IN ('pending', 'needs_review', 'active', 'revised')
              AND NOT (
                paged_is_source_chunk({raw_ref}) = 1
                OR (
                  {source} = 'manual'
                  AND {origin} = 'explicit_user'
                  AND COALESCE({raw_ref}, '') = ''
                )
              )
            """
        elif collection == "source_archive":
            collection_filter = f"""
              AND (
                paged_is_source_chunk({raw_ref}) = 1
                OR (
                  {source} = 'manual'
                  AND {origin} = 'explicit_user'
                  AND COALESCE({raw_ref}, '') = ''
                  AND status IN ('active', 'revised', 'archived', 'retired', 'discarded')
                )
              )
            """
        else:
            raise ValueError(f"不支持的分页集合: {collection}")
        versions = [
            (str(row["id"]), f"{row['updated_at']}:{row['status']}")
            for row in connection.execute(
                f"""
                SELECT id, updated_at, COALESCE(status, '') AS status
                FROM {source_table}
                WHERE user_id = ? AND memory_type = 'event'
                """ + collection_filter + """
                ORDER BY id
                """,
                (user_id,),
            ).fetchall()
        ]
        if collection != "source_archive":
            return versions
        versions.extend(
            (
                f"head:{row['source_archive_id']}",
                f"{row['version_id']}:{row['updated_at']}",
            )
            for row in connection.execute(
                """
                SELECT source_archive_id, version_id, updated_at
                FROM source_extraction_heads
                WHERE user_id = ? AND store_id = ?
                ORDER BY source_archive_id
                """,
                (user_id, self.store_version_id),
            ).fetchall()
        )
        versions.extend(
            (
                f"claim:{row['source_archive_id']}",
                f"{row['operation_id']}:{row['updated_at']}:{row['lease_expires_at']}",
            )
            for row in connection.execute(
                """
                SELECT source_archive_id, operation_id, updated_at, lease_expires_at
                FROM source_archive_claims
                WHERE user_id = ?
                ORDER BY source_archive_id
                """,
                (user_id,),
            ).fetchall()
        )
        return versions

    def _paged_cursor_key(
        self,
        *,
        cursor: str | None,
        generation: str | None,
        current_generation: str,
        collection: str,
        query_identity: dict[str, Any],
        key_length: int,
    ) -> tuple[Any, ...] | None:
        if generation and generation != current_generation:
            raise DomainCursorStaleConflict()
        if not cursor:
            return None
        decoded = decode_cursor(cursor)
        raw_key = decoded.get("sort_key") if decoded else None
        if (
            not decoded
            or decoded.get("store_id") != self.store_version_id
            or decoded.get("collection") != collection
            or decoded.get("query") != query_identity_digest(query_identity)
            or decoded.get("generation") != current_generation
            or not isinstance(raw_key, list)
            or len(raw_key) != key_length
        ):
            raise DomainCursorStaleConflict()
        return tuple(raw_key)

    def timeline_page_slice(
        self,
        user_id: str,
        *,
        limit: int,
        cursor: str | None,
        generation: str | None,
        query: str,
    ) -> dict[str, Any]:
        """Read one timeline keyset page and its generation in one transaction."""

        safe_limit = max(1, min(int(limit), 100))
        normalized_query = normalize_query(query)
        query_identity = {"query": normalized_query}
        with self._connect() as connection:
            connection.execute("BEGIN")
            _register_paged_query_functions(connection)
            current_generation = collection_generation(
                self.store_version_id,
                "timeline",
                self._paged_generation_versions_with_connection(
                    connection, user_id, collection="timeline"
                ),
            )
            after_key = self._paged_cursor_key(
                cursor=cursor,
                generation=generation,
                current_generation=current_generation,
                collection="timeline",
                query_identity=query_identity,
                key_length=4,
            )
            from .memory_read_fields import projection_ready

            structured = projection_ready(connection)
            prefix = "p" if structured else "m"
            fields_from = ("memories m JOIN memory_read_fields p ON p.id=m.id"
                           if structured else "memories m")
            raw_ref = f"{prefix}.raw_ref" if structured else "json_extract(m.content_json, '$.raw_ref')"
            source = f"{prefix}.source" if structured else "json_extract(m.content_json, '$.source')"
            origin = f"{prefix}.origin" if structured else "json_extract(m.content_json, '$.origin')"
            search = "paged_field_search_text(p.search_text)" if structured else "paged_search_text(m.content_json)"
            event_time = ("paged_field_event_time(p.occurred_at,p.occurred_at_status,p.created_at)"
                          if structured else "paged_event_time(m.content_json,m.created_at)")
            base_sql = f"""
                FROM {fields_from}
                WHERE {prefix}.user_id = ? AND {prefix}.memory_type = 'event'
                  AND {prefix}.status IN ('pending', 'needs_review', 'active', 'revised')
                  AND NOT (
                    paged_is_source_chunk({raw_ref}) = 1
                    OR (
                      {source} = 'manual'
                      AND {origin} = 'explicit_user'
                      AND COALESCE({raw_ref}, '') = ''
                    )
                  )
                  AND (? = '' OR instr({search}, ?) > 0)
            """
            base_values: list[Any] = [user_id, normalized_query, normalized_query]
            total = int(
                connection.execute("SELECT COUNT(*) " + base_sql, base_values).fetchone()[0]
            )
            page_sql = f"""
                WITH candidates AS (
                  SELECT m.memory_type, m.content_json,
                         {event_time} AS sort_primary,
                         paged_timestamp({prefix}.created_at) AS sort_created,
                         paged_timestamp({prefix}.updated_at) AS sort_updated,
                         m.id
            """ + base_sql + """
                )
                SELECT * FROM candidates
            """
            page_values = list(base_values)
            if after_key is not None:
                page_sql += (
                    " WHERE (sort_primary, sort_created, sort_updated, id) > (?, ?, ?, ?)"
                )
                page_values.extend(after_key)
            page_sql += " ORDER BY sort_primary, sort_created, sort_updated, id LIMIT ?"
            page_values.append(safe_limit + 1)
            rows = connection.execute(page_sql, page_values).fetchall()
            has_more = len(rows) > safe_limit
            page_rows = rows[:safe_limit]
            items = [_row_to_memory(row) for row in page_rows]

            source_ids: dict[str, str] = {}
            if items:
                item_ids = [item.id for item in items]
                placeholders = ", ".join("?" for _ in item_ids)
                edge_rows = connection.execute(
                    "SELECT source_id, target_id FROM graph_edges "
                    f"WHERE user_id = ? AND edge_type = 'derived_from' AND source_id IN ({placeholders})",
                    [user_id, *item_ids],
                ).fetchall()
                source_ids.update(
                    (str(row["source_id"]), str(row["target_id"])) for row in edge_rows
                )
                unresolved = [item for item in items if item.id not in source_ids and item.raw_ref]
                if unresolved:
                    archive_table = "memory_read_fields" if structured else "memories"
                    archive_ref = "raw_ref" if structured else "json_extract(content_json, '$.raw_ref')"
                    archive_source = "source" if structured else "json_extract(content_json, '$.source')"
                    archive_origin = "origin" if structured else "json_extract(content_json, '$.origin')"
                    archive_rows = connection.execute(
                        f"""
                        SELECT id, {archive_ref} AS raw_ref
                        FROM {archive_table}
                        WHERE user_id = ? AND memory_type = 'event'
                          AND (
                            paged_is_source_chunk({archive_ref}) = 1
                            OR (
                              {archive_source} = 'manual'
                              AND {archive_origin} = 'explicit_user'
                              AND COALESCE({archive_ref}, '') = ''
                            )
                          )
                        """,
                        (user_id,),
                    ).fetchall()
                    archive_by_ref: dict[str, list[str]] = {}
                    archive_ids = {str(row["id"]) for row in archive_rows}
                    for row in archive_rows:
                        if row["raw_ref"]:
                            archive_by_ref.setdefault(str(row["raw_ref"]), []).append(str(row["id"]))
                    for item in unresolved:
                        for archive_id in archive_ids:
                            if str(item.raw_ref).startswith(f"{archive_id}::event-"):
                                source_ids[item.id] = archive_id
                                break
                        if item.id in source_ids:
                            continue
                        for reference, ids in archive_by_ref.items():
                            if len(ids) == 1 and str(item.raw_ref).startswith(f"{reference}::event-"):
                                source_ids[item.id] = ids[0]
                                break

            next_cursor = None
            if has_more and page_rows:
                last = page_rows[-1]
                next_cursor = encode_cursor({
                    "store_id": self.store_version_id,
                    "collection": "timeline",
                    "query": query_identity_digest(query_identity),
                    "generation": current_generation,
                    "sort_key": [
                        int(last["sort_primary"]), int(last["sort_created"]),
                        int(last["sort_updated"]), str(last["id"]),
                    ],
                })
            return {
                "items": items,
                "source_archive_ids": source_ids,
                "total": total,
                "next_cursor": next_cursor,
                "generation": current_generation,
                "store_id": self.store_version_id,
                "limit": safe_limit,
            }

    def source_archive_page_slice(
        self,
        user_id: str,
        *,
        limit: int,
        cursor: str | None,
        generation: str | None,
        query: str,
        review_filter: str,
        extraction_filter: str,
    ) -> dict[str, Any]:
        """Read one deduplicated archive keyset page from a single SQLite snapshot."""

        safe_limit = max(1, min(int(limit), 100))
        normalized_query = normalize_query(query)
        normalized_review = review_filter if review_filter in {"all", "unmodified", "modified"} else "all"
        normalized_extraction = extraction_filter if extraction_filter in {
            "all", "unextracted", "extracted", "pending_reextract"
        } else "all"
        query_identity = {
            "query": normalized_query,
            "review_filter": normalized_review,
            "extraction_filter": normalized_extraction,
        }
        now = utc_now_text()
        with self._connect() as connection:
            connection.execute("BEGIN")
            _register_paged_query_functions(connection)
            current_generation = collection_generation(
                self.store_version_id,
                "source_archive",
                self._paged_generation_versions_with_connection(
                    connection, user_id, collection="source_archive"
                ),
            )
            after_key = self._paged_cursor_key(
                cursor=cursor,
                generation=generation,
                current_generation=current_generation,
                collection="source_archive",
                query_identity=query_identity,
                key_length=3,
            )
            cte_sql = """
                WITH archive_rows AS (
                  SELECT m.memory_type, m.content_json, m.id, m.status, m.created_at, m.updated_at,
                         json_extract(m.content_json, '$.raw_ref') AS raw_ref,
                         json_extract(m.content_json, '$.verification_status') AS verification_status,
                         json_extract(m.content_json, '$.review_reasons') AS review_reasons,
                         json_extract(m.content_json, '$.source') AS source,
                         json_extract(m.content_json, '$.origin') AS origin,
                         head.version_id AS head_version_id,
                         head.updated_at AS head_updated_at,
                         version.source_revision AS head_source_revision,
                         version.source_input_fingerprint AS head_fingerprint,
                         version.completed_at AS head_completed_at,
                         version.status AS head_status,
                         claim.operation_id AS claim_operation_id,
                         claim.lease_expires_at AS claim_lease_expires_at,
                         operation.progress_json AS claim_progress_json,
                         operation.store_id AS claim_store_id,
                         operation.status AS claim_operation_status,
                         ROW_NUMBER() OVER (
                           PARTITION BY paged_archive_text(m.content_json)
                           ORDER BY m.created_at, m.id
                         ) AS duplicate_rank
                  FROM memories AS m
                  LEFT JOIN source_extraction_heads AS head
                    ON head.user_id = m.user_id AND head.store_id = ?
                   AND head.source_archive_id = m.id
                  LEFT JOIN source_extraction_versions AS version
                    ON version.id = head.version_id
                  LEFT JOIN source_archive_claims AS claim
                    ON claim.user_id = m.user_id AND claim.source_archive_id = m.id
                   AND claim.lease_expires_at > ?
                  LEFT JOIN extraction_operations AS operation
                    ON operation.id = claim.operation_id AND operation.status = 'running'
                  WHERE m.user_id = ? AND m.memory_type = 'event'
                    AND (
                      paged_is_source_chunk(json_extract(m.content_json, '$.raw_ref')) = 1
                      OR (
                        json_extract(m.content_json, '$.source') = 'manual'
                        AND json_extract(m.content_json, '$.origin') = 'explicit_user'
                        AND COALESCE(json_extract(m.content_json, '$.raw_ref'), '') = ''
                        AND m.status IN ('active', 'revised', 'archived', 'retired', 'discarded')
                      )
                    )
                ), projected AS (
                  SELECT *,
                    CASE
                      WHEN claim_operation_id IS NOT NULL AND claim_operation_status = 'running' THEN 'processing'
                      WHEN head_version_id IS NOT NULL
                           AND head_fingerprint = paged_archive_fingerprint(content_json) THEN 'extracted'
                      WHEN head_version_id IS NOT NULL THEN 'pending_reextract'
                      WHEN source = 'manual' AND status = 'archived' THEN 'extracted'
                      WHEN (
                        COALESCE(json_array_length(review_reasons), 0) = 0
                        OR verification_status IN ('user_confirmed', 'user_corrected')
                      ) AND (
                        paged_is_source_chunk(raw_ref) = 1
                        OR (source = 'manual' AND status IN ('active', 'revised'))
                      ) THEN 'unextracted'
                      ELSE 'unavailable'
                    END AS extraction_status,
                    CASE WHEN (
                      COALESCE(json_array_length(review_reasons), 0) = 0
                      OR verification_status IN ('user_confirmed', 'user_corrected')
                    ) THEN 1 ELSE 0 END AS eligible,
                    paged_archive_sort_prefix(raw_ref) AS sort_prefix,
                    paged_archive_sort_index(raw_ref) AS sort_index
                  FROM archive_rows WHERE duplicate_rank = 1
                ), filtered AS (
                  SELECT * FROM projected
                  WHERE (? = 'all' OR (? = 'unmodified' AND verification_status != 'user_corrected')
                                      OR (? = 'modified' AND verification_status = 'user_corrected'))
                    AND (? = 'all' OR extraction_status = ?)
                    AND (? = '' OR instr(paged_search_text(content_json), ?) > 0)
                )
            """
            values: list[Any] = [
                self.store_version_id, now, user_id,
                normalized_review, normalized_review, normalized_review,
                normalized_extraction, normalized_extraction,
                normalized_query, normalized_query,
            ]
            summary = connection.execute(
                cte_sql + " SELECT COUNT(*) AS total, "
                "COALESCE(SUM(CASE WHEN eligible = 1 AND extraction_status IN "
                "('unextracted', 'pending_reextract') THEN 1 ELSE 0 END), 0) AS selectable_total "
                "FROM filtered",
                values,
            ).fetchone()
            page_sql = cte_sql + " SELECT * FROM filtered"
            page_values = list(values)
            if after_key is not None:
                page_sql += " WHERE (sort_prefix, sort_index, id) > (?, ?, ?)"
                page_values.extend(after_key)
            page_sql += " ORDER BY sort_prefix, sort_index, id LIMIT ?"
            page_values.append(safe_limit + 1)
            rows = connection.execute(page_sql, page_values).fetchall()
            has_more = len(rows) > safe_limit
            page_rows = rows[:safe_limit]
            entries: list[dict[str, Any]] = []
            for row in page_rows:
                memory = _row_to_memory(row)
                head = None
                if row["head_version_id"]:
                    head = {
                        "id": str(row["head_version_id"]),
                        "version_id": str(row["head_version_id"]),
                        "source_revision": row["head_source_revision"],
                        "source_input_fingerprint": row["head_fingerprint"],
                        "completed_at": row["head_completed_at"],
                        "status": row["head_status"],
                    }
                claim = None
                if row["claim_operation_id"] and row["claim_operation_status"] == "running":
                    progress = _paged_json(row["claim_progress_json"])
                    claim = {
                        "operation_id": str(row["claim_operation_id"]),
                        "store_id": str(row["claim_store_id"]),
                        "lease_expires_at": str(row["claim_lease_expires_at"]),
                    }
                    if progress.get("mode"):
                        claim["mode"] = str(progress["mode"])
                entries.append({
                    "memory": memory,
                    "extraction_status": str(row["extraction_status"]),
                    "eligible": bool(row["eligible"]),
                    "current_source_input_fingerprint": _paged_archive_fingerprint(row["content_json"]),
                    "head": head,
                    "claim": claim,
                })
            next_cursor = None
            if has_more and page_rows:
                last = page_rows[-1]
                next_cursor = encode_cursor({
                    "store_id": self.store_version_id,
                    "collection": "source_archive",
                    "query": query_identity_digest(query_identity),
                    "generation": current_generation,
                    "sort_key": [str(last["sort_prefix"]), int(last["sort_index"]), str(last["id"])],
                })
            return {
                "entries": entries,
                "total": int(summary["total"]),
                "selectable_total": int(summary["selectable_total"]),
                "next_cursor": next_cursor,
                "generation": current_generation,
                "store_id": self.store_version_id,
                "limit": safe_limit,
            }

    def read_snapshot(
        self,
        user_id: str,
        *,
        include_dashboard_context: bool = False,
    ) -> MemoryStoreReadSnapshot:
        """Capture memories and annotated edges in one SQLite read transaction."""

        cached = self._session_snapshot(user_id)
        if cached is not None:
            return cached
        with self._connect() as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN")
            memory_rows = connection.execute(
                """
                SELECT memory_type, content_json FROM memories
                WHERE user_id = ? ORDER BY updated_at DESC
                """,
                (user_id,),
            ).fetchall()
            edge_rows = connection.execute(
                """
                SELECT * FROM graph_edges
                WHERE user_id = ? ORDER BY updated_at DESC
                """,
                (user_id,),
            ).fetchall()
            memories = [_row_to_memory(row) for row in memory_rows]
            edges = [_row_to_edge(row) for row in edge_rows]
            memory_by_id = {item.id: item for item in memories}
            missing_endpoint_ids = sorted({
                endpoint_id
                for edge in edges
                for endpoint_id in (edge.source_id, edge.target_id)
                if endpoint_id not in memory_by_id
            })
            for start in range(0, len(missing_endpoint_ids), 400):
                batch = missing_endpoint_ids[start:start + 400]
                placeholders = ", ".join("?" for _ in batch)
                rows = connection.execute(
                    "SELECT memory_type, content_json FROM memories "
                    f"WHERE id IN ({placeholders})",
                    batch,
                ).fetchall()
                for row in rows:
                    item = _row_to_memory(row)
                    memory_by_id[item.id] = item
            retired_entities: set[tuple[str, str]] = set()
            if _connection_has_tables(connection, {"entity_lifecycle_overrides"}):
                retired_entities = {
                    (str(row["entity_kind"]), str(row["entity_id"]))
                    for row in connection.execute(
                        """
                        SELECT entity_kind, entity_id
                        FROM entity_lifecycle_overrides
                        WHERE user_id = ? AND store_id = ? AND state = 'retired'
                        """,
                        (user_id, self.store_version_id),
                    ).fetchall()
                }

            source_archive_states: dict[str, dict[str, Any]] = {}
            source_archive_claims: dict[str, dict[str, str]] = {}
            event_source_projections: dict[str, dict[str, Any]] = {}
            if include_dashboard_context:
                from .source_archive import (
                    extracted_source_archive_ids,
                    is_source_archive,
                )

                event_nodes = [
                    item for item in memories if isinstance(item, EventMemory)
                ]
                archive_nodes = [
                    item for item in event_nodes if is_source_archive(item)
                ]
                if _connection_has_tables(connection, SOURCE02_TABLES):
                    for archive in archive_nodes:
                        head = self._source_extraction_head_with_connection(
                            connection,
                            user_id,
                            archive.id,
                        )
                        source_archive_states[archive.id] = source_extraction_state(
                            archive,
                            head,
                        )
                else:
                    extracted_ids = extracted_source_archive_ids(edges, event_nodes)
                    for archive in archive_nodes:
                        state = source_extraction_state(archive, None)
                        if archive.id in extracted_ids:
                            state = {
                                **state,
                                "status": "extracted",
                                "legacy_projection": True,
                            }
                        source_archive_states[archive.id] = state

                try:
                    now = utc_now_text()
                    claim_rows = connection.execute(
                        """
                        SELECT c.source_archive_id, c.operation_id,
                               o.store_id, c.lease_expires_at, o.progress_json
                        FROM source_archive_claims AS c
                        JOIN extraction_operations AS o ON o.id = c.operation_id
                        WHERE c.user_id = ? AND c.lease_expires_at > ?
                          AND o.status = 'running'
                        """,
                        (user_id, now),
                    ).fetchall()
                    for row in claim_rows:
                        progress = json.loads(row["progress_json"] or "{}")
                        claim = {
                            "operation_id": str(row["operation_id"]),
                            "store_id": str(row["store_id"]),
                            "lease_expires_at": str(row["lease_expires_at"]),
                        }
                        mode = str(progress.get("mode") or "").strip()
                        if mode:
                            claim["mode"] = mode
                        source_archive_claims[str(row["source_archive_id"])] = claim
                except sqlite3.OperationalError as exc:
                    if "no such table" not in str(exc).lower():
                        raise

                resource_event_ids = {
                    edge.source_id
                    for edge in edges
                    if edge.edge_type
                    in {
                        EdgeType.USED_RESOURCE,
                        EdgeType.RESOURCE_EFFECTIVE_IN,
                        EdgeType.RESOURCE_INEFFECTIVE_IN,
                    }
                }
                event_source_projections = {
                    event_id: self._event_source_projection_with_connection(
                        connection,
                        user_id,
                        event_id,
                    )
                    for event_id in resource_event_ids
                }
        contract = EdgeContract(
            get_memory=memory_by_id.get,
            store_version_id=self.store_version_id,
        )
        annotated_edges = [contract.annotate(edge) for edge in edges]
        return MemoryStoreReadSnapshot(
            user_id,
            memories,
            annotated_edges,
            store_version_id=self.store_version_id,
            lookup_memories=memory_by_id.values(),
            retired_entities=retired_entities,
            source_archive_states=source_archive_states,
            source_archive_claims=source_archive_claims,
            event_source_projections=event_source_projections,
        )

    def save_edge(self, edge: Edge) -> Edge:
        with self._connect() as connection:
            # The transaction helper returns the existing natural-key row on
            # idempotent writes, so callers observe the canonical edge ID and
            # merged evidence immediately.
            saved = self._save_edge_with_connection(connection, edge)
        return saved

    def list_edges(
        self,
        user_id: str,
        include_rejected: bool | EdgeType | str = False,
        *,
        source_id: str | None = None,
        target_id: str | None = None,
        edge_type: EdgeType | str | None = None,
    ) -> list[Edge]:
        snapshot = self._session_snapshot(user_id)
        if snapshot is not None:
            return snapshot.list_edges(
                user_id, include_rejected, source_id=source_id,
                target_id=target_id, edge_type=edge_type,
            )
        # Keep the historical SQLite ``include_rejected`` positional argument
        # while accepting the common adapter form ``list_edges(user, type)``.
        if isinstance(include_rejected, (EdgeType, str)):
            if edge_type is not None:
                raise TypeError("edge_type 不能重复指定")
            edge_type = include_rejected
            include_rejected = False
        query = "SELECT * FROM graph_edges WHERE user_id = ?"
        values: list[Any] = [user_id]
        if source_id is not None:
            query += " AND source_id = ?"
            values.append(source_id)
        if target_id is not None:
            query += " AND target_id = ?"
            values.append(target_id)
        if edge_type is not None:
            query += " AND edge_type = ?"
            values.append(edge_type.value if isinstance(edge_type, EdgeType) else str(edge_type))
        if not include_rejected:
            query += " AND status NOT IN (?, ?)"
            values.extend([EdgeStatus.REJECTED.value, EdgeStatus.RETIRED.value])
        query += " ORDER BY updated_at DESC"
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
            edges = [_row_to_edge(row) for row in rows]
            endpoint_ids = sorted({
                endpoint_id
                for edge in edges
                for endpoint_id in (edge.source_id, edge.target_id)
            })
            memory_rows: list[sqlite3.Row] = []
            for start in range(0, len(endpoint_ids), 400):
                batch = endpoint_ids[start:start + 400]
                placeholders = ", ".join("?" for _ in batch)
                memory_rows.extend(connection.execute(
                    "SELECT memory_type, content_json FROM memories "
                    f"WHERE id IN ({placeholders})",
                    batch,
                ).fetchall())
        memories = [_row_to_memory(row) for row in memory_rows]
        memory_by_id = {memory.id: memory for memory in memories}
        contract = EdgeContract(
            get_memory=memory_by_id.get,
            store_version_id=self.store_version_id,
        )
        return [contract.annotate(edge) for edge in edges]

    def query_edges(
        self,
        user_id: str,
        *,
        source_id: str | None = None,
        target_id: str | None = None,
        edge_type: EdgeType | str | None = None,
        include_rejected: bool = False,
    ) -> list[Edge]:
        """Query physical edges; target filtering is the reverse lookup seam."""

        return self.list_edges(
            user_id,
            include_rejected=include_rejected,
            source_id=source_id,
            target_id=target_id,
            edge_type=edge_type,
        )

    def save_person_mention(self, mention: PersonMention) -> PersonMention:
        with self._connect() as connection:
            self._save_person_mention_with_connection(connection, mention)
        return mention

    def get_person_mention(self, mention_id: str) -> PersonMention | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT content_json FROM person_mentions WHERE id = ?",
                (mention_id,),
            ).fetchone()
        return PersonMention.model_validate(json.loads(row["content_json"])) if row else None

    def list_person_mentions(
        self,
        user_id: str,
        *,
        event_id: str | None = None,
        status: PersonMentionResolutionStatus | None = None,
    ) -> list[PersonMention]:
        clauses = ["user_id = ?"]
        values: list[Any] = [user_id]
        if event_id:
            clauses.append("event_id = ?")
            values.append(event_id)
        if status:
            clauses.append("resolution_status = ?")
            values.append(status.value)
        query = "SELECT content_json FROM person_mentions WHERE " + " AND ".join(clauses) + " ORDER BY updated_at DESC"
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [PersonMention.model_validate(json.loads(row["content_json"])) for row in rows]

    def save_person_identity_candidate(self, candidate: PersonIdentityCandidate) -> PersonIdentityCandidate:
        with self._connect() as connection:
            candidate = self._save_person_identity_candidate_with_connection(connection, candidate)
        return candidate

    def get_person_identity_candidate(self, candidate_id: str) -> PersonIdentityCandidate | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT content_json FROM person_identity_candidates WHERE id = ?",
                (candidate_id,),
            ).fetchone()
        return PersonIdentityCandidate.model_validate(json.loads(row["content_json"])) if row else None

    def list_person_identity_candidates(
        self,
        user_id: str,
        *,
        status: PersonIdentityCandidateStatus | None = None,
        candidate_kind: str | None = None,
    ) -> list[PersonIdentityCandidate]:
        clauses = ["user_id = ?"]
        values: list[Any] = [user_id]
        if status:
            clauses.append("status = ?")
            values.append(status.value)
        query = "SELECT content_json FROM person_identity_candidates WHERE " + " AND ".join(clauses) + " ORDER BY updated_at DESC"
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        candidates = [PersonIdentityCandidate.model_validate(json.loads(row["content_json"])) for row in rows]
        if candidate_kind:
            candidates = [item for item in candidates if item.candidate_kind.value == candidate_kind]
        return candidates

    def get_person_identity_suppression(
        self,
        suppression_id: str,
    ) -> PersonIdentitySuppression | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT content_json FROM person_identity_suppressions WHERE id = ?",
                (suppression_id,),
            ).fetchone()
        return (
            PersonIdentitySuppression.model_validate(json.loads(row["content_json"]))
            if row
            else None
        )

    def save_person_identity_suppression(
        self,
        suppression: PersonIdentitySuppression,
    ) -> PersonIdentitySuppression:
        with self._connect() as connection:
            return self._save_person_identity_suppression_with_connection(
                connection,
                suppression,
            )

    def list_person_identity_suppressions(
        self,
        user_id: str,
        *,
        active: bool | None = None,
        normalized_text: str | None = None,
        candidate_id: str | None = None,
    ) -> list[PersonIdentitySuppression]:
        clauses = ["user_id = ?"]
        values: list[Any] = [user_id]
        if active is not None:
            clauses.append("active = ?")
            values.append(1 if active else 0)
        if normalized_text:
            clauses.append("normalized_text = ?")
            values.append(normalized_text)
        if candidate_id:
            clauses.append("source_candidate_id = ?")
            values.append(candidate_id)
        query = (
            "SELECT content_json FROM person_identity_suppressions WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC"
        )
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [
            PersonIdentitySuppression.model_validate(json.loads(row["content_json"]))
            for row in rows
        ]

    def get_person_identity_candidate_review(
        self,
        user_id: str,
        idempotency_key: str,
    ) -> PersonIdentityCandidateReview | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM person_identity_candidate_reviews
                WHERE user_id = ? AND idempotency_key = ?
                """,
                (user_id, idempotency_key),
            ).fetchone()
        return _row_to_person_identity_candidate_review(row) if row else None

    def list_person_identity_candidate_reviews(
        self,
        user_id: str,
        *,
        candidate_id: str | None = None,
        action: PersonIdentityCandidateReviewAction | str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[PersonIdentityCandidateReview]:
        clauses = ["user_id = ?"]
        values: list[Any] = [user_id]
        if candidate_id:
            clauses.append("candidate_id = ?")
            values.append(candidate_id)
        if action:
            clauses.append("action = ?")
            values.append(action.value if isinstance(action, PersonIdentityCandidateReviewAction) else str(action))
        safe_limit = max(1, min(int(limit), 500))
        safe_offset = max(0, int(offset))
        values.extend([safe_limit, safe_offset])
        query = (
            "SELECT * FROM person_identity_candidate_reviews WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC LIMIT ? OFFSET ?"
        )
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [_row_to_person_identity_candidate_review(row) for row in rows]

    def save_person_identity_batch(
        self,
        candidates: list[PersonIdentityCandidate],
        mentions: list[PersonMention],
        edges: list[Edge],
    ) -> None:
        """Persist an identity review batch in one SQLite transaction."""
        self.save_identity_transaction(
            mentions=mentions,
            candidates=candidates,
            edges=edges,
        )

    def get_embedding(
        self,
        *,
        user_id: str,
        memory_id: str,
        embedding_type: str,
        model: str,
        content_hash: str,
    ) -> list[float] | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT vector_json FROM memory_embeddings
                WHERE user_id = ? AND memory_id = ? AND embedding_type = ?
                  AND model = ? AND content_hash = ?
                """,
                (user_id, memory_id, embedding_type, model, content_hash),
            ).fetchone()
        if row is None:
            return None
        vector = json.loads(row["vector_json"])
        if not isinstance(vector, list):
            raise ValueError("缓存的 embedding 不是向量")
        return [float(value) for value in vector]

    def save_embedding(
        self,
        *,
        user_id: str,
        memory_id: str,
        embedding_type: str,
        model: str,
        dimensions: int | None,
        content_hash: str,
        vector: list[float],
    ) -> MemoryEmbedding:
        clean_vector = [float(value) for value in vector]
        actual_dimensions = len(clean_vector)
        if not clean_vector:
            raise ValueError("embedding vector 不能为空")
        if dimensions is not None and dimensions != actual_dimensions:
            raise ValueError("embedding dimensions 与向量长度不一致")
        now = utc_now()
        record = MemoryEmbedding(
            id=str(uuid4()),
            user_id=user_id,
            memory_id=memory_id,
            embedding_type=embedding_type,
            model=model,
            dimensions=actual_dimensions,
            content_hash=content_hash,
            vector=clean_vector,
            created_at=now,
            updated_at=now,
        )
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO memory_embeddings (
                    id, user_id, memory_id, embedding_type, model, dimensions,
                    content_hash, vector_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, memory_id, embedding_type, model, content_hash)
                DO UPDATE SET
                    dimensions = excluded.dimensions,
                    vector_json = excluded.vector_json,
                    updated_at = excluded.updated_at
                """,
                (
                    record.id,
                    user_id,
                    memory_id,
                    embedding_type,
                    model,
                    actual_dimensions,
                    content_hash,
                    json.dumps(clean_vector),
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
        return record

    @staticmethod
    def _save_insight_confirmation_with_connection(
        connection: sqlite3.Connection,
        confirmation: InsightConfirmation,
    ) -> InsightConfirmation:
        connection.execute(
            """
            INSERT OR IGNORE INTO insight_confirmations (
                id, insight_id, user_id, decision, feedback_text,
                insight_snapshot_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                confirmation.id,
                confirmation.insight_id,
                confirmation.user_id,
                confirmation.decision.value,
                confirmation.feedback_text,
                json.dumps(confirmation.insight_snapshot, ensure_ascii=False),
                confirmation.created_at.isoformat(),
            ),
        )
        return confirmation

    @staticmethod
    def _save_insight_review_with_connection(
        connection: sqlite3.Connection,
        record: InsightReviewRecord,
    ) -> InsightReviewRecord:
        connection.execute(
            """
            INSERT INTO insight_review_records (
                id, insight_id, user_id, action, idempotency_key,
                payload_fingerprint, feedback_text, insight_snapshot_json,
                result_snapshot_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.id,
                record.insight_id,
                record.user_id,
                record.action.value,
                record.idempotency_key,
                record.payload_fingerprint,
                record.feedback_text,
                json.dumps(record.insight_snapshot, ensure_ascii=False),
                json.dumps(record.result_snapshot, ensure_ascii=False),
                record.created_at.isoformat(),
            ),
        )
        return record

    @staticmethod
    def _save_resource_effect_review_with_connection(
        connection: sqlite3.Connection,
        record: ResourceEffectReviewRecord,
    ) -> ResourceEffectReviewRecord:
        connection.execute(
            """
            INSERT INTO resource_effect_review_records (
                id, user_id, resource_id, event_id, effect_context_key,
                effect_decision, action, idempotency_key, payload_fingerprint,
                normalized_payload_json, result_snapshot_json, reviewed_by,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.id,
                record.user_id,
                record.resource_id,
                record.event_id,
                record.effect_context_key,
                record.effect_decision,
                record.action.value,
                record.idempotency_key,
                record.payload_fingerprint,
                json.dumps(record.normalized_payload, ensure_ascii=False, sort_keys=True),
                json.dumps(record.result_snapshot, ensure_ascii=False, sort_keys=True),
                record.reviewed_by,
                record.created_at.isoformat(),
            ),
        )
        return record

    @staticmethod
    def _save_pattern_resource_review_with_connection(
        connection: sqlite3.Connection,
        record: PatternResourceReviewRecord,
    ) -> PatternResourceReviewRecord:
        connection.execute(
            """
            INSERT INTO pattern_resource_review_records (
                id, user_id, pattern_id, resource_id, action, idempotency_key,
                payload_fingerprint, normalized_payload_json,
                relationship_evidence_json, applicability_conditions_json,
                evidence_event_ids_json, event_versions_json, pattern_version,
                resource_version, result_snapshot_json, reviewed_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.id,
                record.user_id,
                record.pattern_id,
                record.resource_id,
                record.action.value,
                record.idempotency_key,
                record.payload_fingerprint,
                json.dumps(record.normalized_payload, ensure_ascii=False, sort_keys=True),
                json.dumps(record.relationship_evidence, ensure_ascii=False, sort_keys=True),
                json.dumps(record.applicability_conditions, ensure_ascii=False, sort_keys=True),
                json.dumps(record.evidence_event_ids, ensure_ascii=False, sort_keys=True),
                json.dumps(record.event_versions, ensure_ascii=False, sort_keys=True),
                record.pattern_version,
                record.resource_version,
                json.dumps(record.result_snapshot, ensure_ascii=False, sort_keys=True),
                record.reviewed_by,
                record.created_at.isoformat(),
            ),
        )
        return record

    @staticmethod
    def _save_answer_review_with_connection(
        connection: sqlite3.Connection,
        record: AnswerReviewRecord,
    ) -> AnswerReviewRecord:
        connection.execute(
            """
            INSERT INTO answer_review_records (
                id, answer_id, user_id, action, idempotency_key,
                payload_fingerprint, normalized_payload_json,
                answer_snapshot_json, result_snapshot_json, reviewed_by,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.id,
                record.answer_id,
                record.user_id,
                record.action.value,
                record.idempotency_key,
                record.payload_fingerprint,
                json.dumps(record.normalized_payload, ensure_ascii=False, sort_keys=True),
                json.dumps(record.answer_snapshot, ensure_ascii=False, sort_keys=True),
                json.dumps(record.result_snapshot, ensure_ascii=False, sort_keys=True),
                record.reviewed_by,
                record.created_at.isoformat(),
            ),
        )
        return record

    def apply_insight_review_transaction(
        self,
        *,
        insight_id: str,
        user_id: str,
        action: InsightReviewAction | str,
        idempotency_key: str,
        payload_fingerprint: str,
        feedback_text: str,
        operation: Callable[[Any, DialogueInsight], tuple[dict[str, Any], DialogueInsight]],
    ) -> tuple[dict[str, Any], InsightReviewRecord, bool]:
        """Run one review command and all of its promotion writes atomically.

        ``operation`` receives a repository facade bound to this transaction.
        It may freely read and write memories/edges; an exception rolls back
        the candidate, target projections, and audit record together.
        """

        action_value = (
            action if isinstance(action, InsightReviewAction) else InsightReviewAction(str(action))
        )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing_row = connection.execute(
                """
                SELECT * FROM insight_review_records
                WHERE user_id = ? AND idempotency_key = ?
                """,
                (user_id, idempotency_key),
            ).fetchone()
            if existing_row is not None:
                existing = _row_to_insight_review(existing_row)
                if (
                    existing.insight_id != insight_id
                    or existing.action != action_value
                    or existing.payload_fingerprint != payload_fingerprint
                ):
                    raise DomainIdempotencyConflict(
                        "幂等键冲突：相同幂等键对应了不同的审核内容"
                    )
                return existing.result_snapshot, existing, True

            from .promotion import PromotionRepository

            transaction_repository = PromotionRepository(self, connection)
            insight = transaction_repository.get_memory(insight_id)
            if not isinstance(insight, DialogueInsight) or insight.user_id != user_id:
                raise DomainNotFoundError("待确认洞察不存在")
            result, final_insight = operation(transaction_repository, insight)
            if not isinstance(final_insight, DialogueInsight):
                raise ValueError("审核操作没有返回候选洞察")
            transaction_repository.save_memory(final_insight)
            if action_value != InsightReviewAction.DEFER:
                rejected = action_value == InsightReviewAction.REJECT
                change_kind = (
                    "rejected_insight"
                    if rejected
                    else (
                        "promoted_insight"
                        if final_insight.status
                        in {
                            DialogueInsightStatus.PROMOTED,
                            DialogueInsightStatus.ACCEPTED,
                        }
                        else "pending_insight"
                    )
                )
                affected: list[dict[str, Any]] = [
                    {
                        "kind": change_kind,
                        "entity_ids": [final_insight.id],
                        "action": action_value.value,
                    }
                ]
                promoted = result.get("promoted")
                if isinstance(promoted, dict):
                    for key, kind in (
                        ("pattern", "pattern"),
                        ("resource", "resource"),
                        ("profile", "profile_source"),
                    ):
                        target = promoted.get(key)
                        if isinstance(target, dict) and str(target.get("id") or "").strip():
                            affected.append(
                                {
                                    "kind": kind,
                                    "entity_ids": [str(target["id"])],
                                    "action": action_value.value,
                                }
                            )
                now = utc_now().isoformat()
                self._save_memory_change_with_connection(
                    connection,
                    user_id=user_id,
                    command_id=f"insight-review:{idempotency_key}",
                    source_memory_id=final_insight.id,
                    source_revision=entity_revision(final_insight),
                    change_kind=change_kind,
                    reason=f"insight_review_{action_value.value}",
                    affected=affected,
                    created_at=now,
                )
            record = InsightReviewRecord(
                insight_id=insight_id,
                user_id=user_id,
                action=action_value,
                idempotency_key=idempotency_key,
                payload_fingerprint=payload_fingerprint,
                feedback_text=feedback_text,
                insight_snapshot=insight.model_dump(mode="json"),
                result_snapshot=result,
            )
            self._save_insight_review_with_connection(connection, record)
        return result, record, False

    def apply_resource_effect_review_transaction(
        self,
        *,
        review: ResourceEffectReviewRecord,
        operation: Callable[[Any, ResourceEffectReviewRecord], dict[str, Any]],
    ) -> tuple[dict[str, Any], ResourceEffectReviewRecord, bool]:
        """Atomically apply one resource-effect judgement and audit it.

        ``operation`` receives a transaction-bound ``PromotionRepository`` and
        the provisional review row (whose ID is safe to put on evidence
        items).  The idempotency row is checked while holding ``BEGIN
        IMMEDIATE`` so a replay cannot duplicate an evidence item or a
        cross-edge retag.
        """

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing_row = connection.execute(
                """
                SELECT * FROM resource_effect_review_records
                WHERE user_id = ? AND idempotency_key = ?
                """,
                (review.user_id, review.idempotency_key),
            ).fetchone()
            if existing_row is not None:
                existing = _row_to_resource_effect_review(existing_row)
                if (
                    existing.resource_id != review.resource_id
                    or existing.event_id != review.event_id
                    or existing.effect_context_key != review.effect_context_key
                    or existing.effect_decision != review.effect_decision
                    or existing.payload_fingerprint != review.payload_fingerprint
                ):
                    raise DomainIdempotencyConflict(
                        "幂等键冲突：相同幂等键对应了不同的资源效果审核内容"
                    )
                return existing.result_snapshot, existing, True

            from .promotion import PromotionRepository

            transaction_repository = PromotionRepository(self, connection)
            result = operation(transaction_repository, review)
            if not isinstance(result, dict):
                raise ValueError("资源效果审核没有返回结果")
            result_action = result.get("__review_action")
            clean_result = {
                key: value for key, value in result.items() if key != "__review_action"
            }
            update: dict[str, Any] = {"result_snapshot": clean_result}
            if result_action:
                update["action"] = ResourceEffectReviewAction(str(result_action))
            persisted = review.model_copy(update=update)
            resource = transaction_repository.get_memory(review.resource_id)
            if not isinstance(resource, ResourceMemory):
                raise DomainNotFoundError("资源不存在")
            now = utc_now().isoformat()
            self._save_memory_change_with_connection(
                connection,
                user_id=review.user_id,
                command_id=f"resource-effect-review:{review.idempotency_key}",
                source_memory_id=resource.id,
                source_revision=entity_revision(resource),
                change_kind="resource_evidence",
                reason=f"resource_effect_{persisted.action.value}",
                affected=[
                    {
                        "kind": "resource_evidence",
                        "resource_id": review.resource_id,
                        "event_id": review.event_id,
                        "entity_ids": [review.resource_id],
                        "action": persisted.action.value,
                    }
                ],
                created_at=now,
            )
            self._save_resource_effect_review_with_connection(connection, persisted)
        return clean_result, persisted, False

    def apply_pattern_resource_review_transaction(
        self,
        *,
        review: PatternResourceReviewRecord,
        operation: Callable[[Any, PatternResourceReviewRecord], dict[str, Any]],
    ) -> tuple[dict[str, Any], PatternResourceReviewRecord, bool]:
        """Atomically apply one pattern/resource relation review.

        The graph edge and its immutable review record are committed under
        the same write lock.  The transaction-bound promotion repository is
        the only seam that can write a ``PATTERN_RESOURCE`` edge, so a
        command cannot leave an edge behind without an audit row.  Replays
        return the original result snapshot and conflicting reuse of an
        idempotency key fails before the callback runs.
        """

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing_row = connection.execute(
                """
                SELECT * FROM pattern_resource_review_records
                WHERE user_id = ? AND idempotency_key = ?
                """,
                (review.user_id, review.idempotency_key),
            ).fetchone()
            if existing_row is not None:
                existing = _row_to_pattern_resource_review(existing_row)
                if (
                    existing.pattern_id != review.pattern_id
                    or existing.resource_id != review.resource_id
                    or existing.payload_fingerprint != review.payload_fingerprint
                ):
                    raise ValueError("幂等键冲突：相同幂等键对应了不同的模式资源审核内容")
                return existing.result_snapshot, existing, True

            from .promotion import PromotionRepository

            transaction_repository = PromotionRepository(self, connection)
            result = operation(transaction_repository, review)
            if not isinstance(result, dict):
                raise ValueError("模式资源审核没有返回结果")
            result_action = result.get("__review_action")
            result_review_update = result.get("__review_update")
            clean_result = {
                key: value
                for key, value in result.items()
                if key not in {"__review_action", "__review_update"}
            }
            update: dict[str, Any] = {"result_snapshot": clean_result}
            if result_action:
                update["action"] = PatternResourceReviewAction(str(result_action))
            if isinstance(result_review_update, dict):
                allowed = {
                    "relationship_evidence",
                    "applicability_conditions",
                    "evidence_event_ids",
                    "event_versions",
                    "pattern_version",
                    "resource_version",
                    "normalized_payload",
                }
                update.update(
                    {
                        key: value
                        for key, value in result_review_update.items()
                        if key in allowed
                    }
                )
            persisted = review.model_copy(update=update)
            pattern = transaction_repository.get_memory(review.pattern_id)
            if not isinstance(pattern, PatternBeliefMemory):
                raise DomainNotFoundError("模式不存在")
            now = utc_now().isoformat()
            self._save_memory_change_with_connection(
                connection,
                user_id=review.user_id,
                command_id=f"pattern-resource-review:{review.idempotency_key}",
                source_memory_id=pattern.id,
                source_revision=entity_revision(pattern),
                change_kind="pattern_resource",
                reason=f"pattern_resource_{persisted.action.value}",
                affected=[
                    {
                        "kind": "pattern_resource",
                        "pattern_id": review.pattern_id,
                        "resource_id": review.resource_id,
                        "entity_ids": [review.pattern_id, review.resource_id],
                        "action": persisted.action.value,
                    }
                ],
                created_at=now,
            )
            self._save_pattern_resource_review_with_connection(connection, persisted)
        return clean_result, persisted, False

    def _invalidate_pattern_resource_evidence_with_connection(
        self,
        connection: sqlite3.Connection,
        user_id: str,
        event_id: str,
        *,
        reason: str = "event_revision",
    ) -> int:
        """Invalidate relation evidence while the caller's write lock is held."""

        rows = connection.execute(
            """
            SELECT * FROM graph_edges
            WHERE user_id = ? AND edge_type = ?
            """,
            (user_id, EdgeType.PATTERN_RESOURCE.value),
        ).fetchall()
        changed = 0
        for row in rows:
            edge = _row_to_edge(row)
            properties = dict(edge.properties)
            raw_ids = properties.get("evidence_event_ids")
            event_ids = raw_ids if isinstance(raw_ids, list) else []
            items = properties.get("evidence_items")
            item_matches = False
            updated_items: list[Any] = []
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        updated_items.append(item)
                        continue
                    item_copy = dict(item)
                    item_event_ids = item_copy.get("evidence_event_ids")
                    if event_id in event_ids or (
                        isinstance(item_event_ids, list) and event_id in item_event_ids
                    ):
                        item_matches = True
                        item_copy.update(
                            {
                                "status": "proposed",
                                "evidence_review_status": "needs_review",
                                "evidence_review_reason": reason,
                            }
                        )
                    updated_items.append(item_copy)
            if not item_matches and event_id not in event_ids:
                continue
            # A user rejection or an explicit retirement is terminal for this
            # natural-key relation.  A later event revision must not resurrect
            # it as a merely proposed edge; only a fresh user review command
            # may reopen the relationship.
            if edge.status in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}:
                continue
            review_ids = properties.get("evidence_review_event_ids")
            review_ids = review_ids if isinstance(review_ids, list) else []
            properties.update(
                {
                    "evidence_review_status": "needs_review",
                    "evidence_review_reason": reason,
                    "evidence_review_event_ids": list(
                        dict.fromkeys([*review_ids, event_id])
                    ),
                    "user_confirmed": False,
                }
            )
            valid_other_evidence = any(
                other_id != event_id
                and _event_reference_is_active(connection, user_id, str(other_id))
                for other_id in event_ids
            )
            relation_status = EdgeStatus.PROPOSED
            if reason in {"event_retired", "source_event_deleted"} and not valid_other_evidence:
                relation_status = EdgeStatus.RETIRED
            if isinstance(items, list):
                properties["evidence_items"] = [
                    {
                        **item,
                        "status": (
                            "retired" if relation_status == EdgeStatus.RETIRED else item.get("status", "proposed")
                        ),
                    }
                    if isinstance(item, dict) and event_id in (
                        item.get("evidence_event_ids")
                        if isinstance(item.get("evidence_event_ids"), list)
                        else event_ids
                    )
                    else item
                    for item in updated_items
                ]
            updated = edge.model_copy(
                update={
                    "status": relation_status,
                    "properties": properties,
                    "updated_at": utc_now(),
                }
            )
            self._save_edge_with_connection(
                connection,
                updated,
                allow_pattern_resource_writes=True,
            )
            changed += 1
        return changed

    def _retire_pattern_resource_edges_with_connection(
        self,
        connection: sqlite3.Connection,
        user_id: str,
        endpoint_id: str,
        *,
        reason: str,
    ) -> int:
        """Retire relation edges when either endpoint is retired."""

        rows = connection.execute(
            """
            SELECT * FROM graph_edges
            WHERE user_id = ? AND edge_type = ?
              AND (source_id = ? OR target_id = ?)
            """,
            (user_id, EdgeType.PATTERN_RESOURCE.value, endpoint_id, endpoint_id),
        ).fetchall()
        changed = 0
        for row in rows:
            edge = _row_to_edge(row)
            if edge.status == EdgeStatus.RETIRED:
                continue
            properties = dict(edge.properties)
            items = properties.get("evidence_items")
            if isinstance(items, list):
                properties["evidence_items"] = [
                    {
                        **item,
                        "status": "retired",
                        "retired_reason": reason,
                    }
                    if isinstance(item, dict)
                    else item
                    for item in items
                ]
            properties.update(
                {
                    "retired_reason": reason,
                    "user_confirmed": False,
                    "evidence_review_status": "current",
                }
            )
            connection.execute(
                """
                UPDATE graph_edges
                SET status = ?, properties_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    EdgeStatus.RETIRED.value,
                    json.dumps(properties, ensure_ascii=False),
                    utc_now().isoformat(),
                    edge.id,
                ),
            )
            changed += 1
        return changed

    def _invalidate_pattern_resource_endpoint_with_connection(
        self,
        connection: sqlite3.Connection,
        user_id: str,
        endpoint_id: str,
        *,
        reason: str,
    ) -> int:
        """Require relation review after a non-terminal endpoint revision."""

        rows = connection.execute(
            """
            SELECT * FROM graph_edges
            WHERE user_id = ? AND edge_type = ?
              AND (source_id = ? OR target_id = ?)
            """,
            (user_id, EdgeType.PATTERN_RESOURCE.value, endpoint_id, endpoint_id),
        ).fetchall()
        changed = 0
        for row in rows:
            edge = _row_to_edge(row)
            if edge.status in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}:
                continue
            properties = dict(edge.properties)
            properties.update(
                {
                    "evidence_review_status": "needs_review",
                    "evidence_review_reason": reason,
                    "user_confirmed": False,
                }
            )
            raw_items = properties.get("evidence_items")
            if isinstance(raw_items, list):
                properties["evidence_items"] = [
                    {
                        **item,
                        "status": "proposed",
                        "evidence_review_status": "needs_review",
                        "evidence_review_reason": reason,
                    }
                    if isinstance(item, dict)
                    else item
                    for item in raw_items
                ]
            connection.execute(
                """
                UPDATE graph_edges
                SET status = ?, properties_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    EdgeStatus.PROPOSED.value,
                    json.dumps(properties, ensure_ascii=False),
                    utc_now().isoformat(),
                    edge.id,
                ),
            )
            changed += 1
        return changed

    def invalidate_pattern_resource_evidence_transaction(
        self,
        user_id: str,
        event_id: str,
        *,
        reason: str = "event_revision",
    ) -> int:
        """Move relations grounded in a changed event to ``proposed``/``retired``.

        Evidence invalidation is a system lifecycle transition, not a user
        rejection.  It keeps the relation and audit history while requiring a
        later explicit confirmation before the edge is active again.  Event
        retirement/deletion retires a relation when no other valid evidence
        remains; ordinary revisions and user rejection leave it proposed.
        """

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            return self._invalidate_pattern_resource_evidence_with_connection(
                connection,
                user_id,
                event_id,
                reason=reason,
            )

    def save_answer_review_transaction(
        self,
        *,
        answer: AnswerMemory,
        edges: list[Edge],
        review: AnswerReviewRecord,
        expected_status: AnswerMemoryStatus,
        expected_updated_at: datetime,
        dependency_cas: list[tuple[str, datetime]] | None = None,
        edge_cas: list[tuple[str, datetime, EdgeStatus]] | None = None,
    ) -> tuple[dict[str, Any], AnswerReviewRecord, bool]:
        """Commit an answer review, its evidence edges and audit row atomically.

        The command is first checked by its user-scoped idempotency key.  A
        different command using the same key is a conflict; a concurrent
        command using another key is rejected by the answer/dependency CAS.
        """

        if answer.user_id != review.user_id or answer.id != review.answer_id:
            raise ValueError("回答审核记录与回答不匹配")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing_row = connection.execute(
                """
                SELECT * FROM answer_review_records
                WHERE user_id = ? AND idempotency_key = ?
                """,
                (review.user_id, review.idempotency_key),
            ).fetchone()
            if existing_row is not None:
                existing = _row_to_answer_review(existing_row)
                if (
                    existing.answer_id != review.answer_id
                    or existing.action != review.action
                    or existing.payload_fingerprint != review.payload_fingerprint
                ):
                    raise DomainIdempotencyConflict(
                        "幂等键冲突：相同幂等键对应了不同的回答审核内容"
                    )
                return existing.result_snapshot, existing, True

            current_row = connection.execute(
                "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                (answer.id, answer.user_id),
            ).fetchone()
            current = _row_to_memory(current_row) if current_row else None
            if not isinstance(current, AnswerMemory):
                raise DomainNotFoundError("回答记忆不存在")
            if (
                current.status != expected_status
                or current.updated_at != expected_updated_at
            ):
                connection.rollback()
                return {}, review, False

            for dependency_id, dependency_updated_at in dependency_cas or []:
                dependency_row = connection.execute(
                    "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
                    (dependency_id, answer.user_id),
                ).fetchone()
                dependency = _row_to_memory(dependency_row) if dependency_row else None
                if (
                    dependency is None
                    or dependency.updated_at != dependency_updated_at
                ):
                    connection.rollback()
                    return {}, review, False

            for edge_id, edge_updated_at, edge_status in edge_cas or []:
                edge_row = connection.execute(
                    "SELECT * FROM graph_edges WHERE id = ? AND user_id = ?",
                    (edge_id, answer.user_id),
                ).fetchone()
                current_edge = _row_to_edge(edge_row) if edge_row else None
                if (
                    current_edge is None
                    or current_edge.updated_at != edge_updated_at
                    or current_edge.status != edge_status
                ):
                    connection.rollback()
                    return {}, review, False

            self._save_memory_with_connection(connection, answer)
            for edge in edges:
                self._save_edge_with_connection(connection, edge)
            if review.action == AnswerReviewAction.RETIRE:
                lifecycle_command_id = f"legacy-answer-retire:{review.idempotency_key}"
                now = utc_now().isoformat()
                self._save_lifecycle_override_with_connection(
                    connection,
                    user_id=answer.user_id,
                    entity_kind="answer",
                    entity_id=answer.id,
                    state="retired",
                    revision=1,
                    command_id=lifecycle_command_id,
                    previous_state={"entity": current.model_dump(mode="json")},
                    reason="legacy_user_retire",
                    created_at=now,
                )
                self._save_memory_change_with_connection(
                    connection,
                    user_id=answer.user_id,
                    command_id=lifecycle_command_id,
                    source_memory_id=answer.id,
                    source_revision=entity_revision(answer),
                    change_kind="understanding_lifecycle",
                    reason="legacy_user_retire",
                    affected=[
                        {
                            "kind": "answer",
                            "entity_ids": [answer.id],
                            "action": "lifecycle_retire",
                        }
                    ],
                    created_at=now,
                )
            else:
                now = utc_now().isoformat()
                change_kind = (
                    "answer_evidence"
                    if review.action
                    in {AnswerReviewAction.CONFIRM, AnswerReviewAction.CORRECT}
                    else "answer"
                )
                self._save_memory_change_with_connection(
                    connection,
                    user_id=answer.user_id,
                    command_id=f"answer-review:{review.idempotency_key}",
                    source_memory_id=answer.id,
                    source_revision=entity_revision(answer),
                    change_kind=change_kind,
                    reason=f"answer_review_{review.action.value}",
                    affected=[
                        {
                            "kind": change_kind,
                            "answer_id": answer.id,
                            "entity_ids": [answer.id],
                            "action": review.action.value,
                        }
                    ],
                    created_at=now,
                )
            self._save_answer_review_with_connection(connection, review)
        return review.result_snapshot, review, False

    def confirm_insight(
        self,
        insight_id: str,
        user_id: str,
        decision: InsightDecision,
        feedback_text: str = "",
        *,
        synchronize_pattern_edges: bool = False,
        pattern_candidate_review_action: PatternCandidateReviewAction | str | None = None,
        pattern_candidate_review_reason: str | None = None,
    ) -> tuple[DialogueInsight, InsightConfirmation]:
        feedback_text = feedback_text.strip()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT memory_type, content_json FROM memories
                WHERE id = ? AND user_id = ?
                """,
                (insight_id, user_id),
            ).fetchone()
            if row is None:
                raise KeyError("待确认洞察不存在")
            insight = _row_to_memory(row)
            if not isinstance(insight, DialogueInsight):
                raise ValueError("只有对话洞察可以执行确认")
            if insight.status not in {
                DialogueInsightStatus.PENDING,
                DialogueInsightStatus.EDITING,
            }:
                raise ValueError("这条洞察已经处理，不能重复确认")

            new_status = (
                DialogueInsightStatus.PROMOTED
                if decision == InsightDecision.YES
                else DialogueInsightStatus.DISCARDED
            )
            updated = insight.model_copy(
                update={
                    "status": new_status,
                    "verification_status": (
                        VerificationStatus.USER_CONFIRMED
                        if decision == InsightDecision.YES
                        else VerificationStatus.REJECTED
                    ),
                    "user_verified": decision == InsightDecision.YES,
                    "user_feedback": feedback_text or None,
                    "updated_at": utc_now(),
                }
            )
            confirmation = InsightConfirmation(
                id=str(uuid4()),
                insight_id=insight.id,
                user_id=user_id,
                decision=decision,
                feedback_text=feedback_text,
                insight_snapshot=insight.model_dump(mode="json"),
                created_at=utc_now(),
            )
            connection.execute(
                """
                INSERT INTO insight_confirmations (
                    id, insight_id, user_id, decision, feedback_text,
                    insight_snapshot_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    confirmation.id,
                    confirmation.insight_id,
                    confirmation.user_id,
                    confirmation.decision.value,
                    confirmation.feedback_text,
                    json.dumps(confirmation.insight_snapshot, ensure_ascii=False),
                    confirmation.created_at.isoformat(),
                ),
            )
            connection.execute(
                """
                UPDATE memories SET status = ?, content_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    updated.status.value,
                    updated.model_dump_json(),
                    updated.updated_at.isoformat(),
                    updated.id,
                ),
            )
            if synchronize_pattern_edges:
                target_status = (
                    EdgeStatus.CONFIRMED
                    if decision == InsightDecision.YES
                    else EdgeStatus.REJECTED
                )
                review_specs: dict[str, dict[str, Any]] = {}
                edge_rows = connection.execute(
                    """
                    SELECT id, properties_json FROM graph_edges
                    WHERE user_id = ? AND edge_type = ?
                    """,
                    (user_id, EdgeType.SAME_PATTERN.value),
                ).fetchall()
                for edge_row in edge_rows:
                    try:
                        properties = json.loads(edge_row["properties_json"])
                    except (TypeError, json.JSONDecodeError):
                        properties = {}
                    if not isinstance(properties, dict) or properties.get("created_from") != insight.id:
                        continue
                    pair_evidence = properties.get("pair_evidence")
                    pair_fingerprints: list[str] = []
                    if isinstance(pair_evidence, list):
                        pair_fingerprints.extend(
                            str(item.get("pair_fingerprint") or "").strip()
                            for item in pair_evidence
                            if isinstance(item, dict)
                            and str(item.get("pair_fingerprint") or "").strip()
                        )
                    direct_pair_fingerprint = str(
                        properties.get("pair_fingerprint") or ""
                    ).strip()
                    if direct_pair_fingerprint:
                        pair_fingerprints.append(direct_pair_fingerprint)
                    if not pair_fingerprints:
                        # Legacy pattern edges predate PairEvidence.  Keep a
                        # deterministic audit key so their decisions remain
                        # queryable without rewriting historical edges.
                        pair_fingerprints.append(
                            ":".join(sorted((
                                str(edge_row["id"]),
                                str(insight.id),
                            )))
                        )
                    raw_event_versions = properties.get("event_versions")
                    event_versions = (
                        {str(key): str(value) for key, value in raw_event_versions.items()}
                        if isinstance(raw_event_versions, dict)
                        else {}
                    )
                    raw_cluster = properties.get("cluster_fingerprint")
                    cluster_fingerprint = str(raw_cluster).strip() if raw_cluster else None
                    raw_analysis = properties.get("analysis_version")
                    analysis_version = str(raw_analysis or "legacy").strip() or "legacy"
                    if pattern_candidate_review_action is not None:
                        for pair_fingerprint in pair_fingerprints:
                            review_specs[pair_fingerprint] = {
                                "event_versions": event_versions,
                                "analysis_version": analysis_version,
                                "cluster_fingerprint": cluster_fingerprint,
                            }
                    connection.execute(
                        """
                        UPDATE graph_edges
                        SET status = ?, properties_json = ?, updated_at = ?
                        WHERE id = ? AND user_id = ?
                        """,
                        (
                            target_status.value,
                            json.dumps(properties, ensure_ascii=False),
                            updated.updated_at.isoformat(),
                            edge_row["id"],
                            user_id,
                        ),
                    )
                if pattern_candidate_review_action is not None:
                    action = (
                        pattern_candidate_review_action
                        if isinstance(pattern_candidate_review_action, PatternCandidateReviewAction)
                        else PatternCandidateReviewAction(str(pattern_candidate_review_action))
                    )
                    # A generated insight normally has one PairEvidence value
                    # per edge.  Use insight metadata as a fallback for older
                    # rows or unusual edge layouts so every decision remains
                    # auditable even when no edge could be synchronized.
                    if not review_specs:
                        raw_metadata_versions = insight.metadata.get("event_versions")
                        metadata_versions = (
                            {str(key): str(value) for key, value in raw_metadata_versions.items()}
                            if isinstance(raw_metadata_versions, dict)
                            else {}
                        )
                        metadata_cluster = insight.metadata.get("cluster_fingerprint")
                        metadata_cluster = (
                            str(metadata_cluster).strip() if metadata_cluster else None
                        )
                        metadata_analysis = str(
                            insight.metadata.get("analysis_version") or "legacy"
                        ).strip() or "legacy"
                        raw_pair_evidence = insight.metadata.get("pair_evidence")
                        if isinstance(raw_pair_evidence, list):
                            for item in raw_pair_evidence:
                                if not isinstance(item, dict):
                                    continue
                                pair_fingerprint = str(item.get("pair_fingerprint") or "").strip()
                                if pair_fingerprint:
                                    review_specs[pair_fingerprint] = {
                                        "event_versions": metadata_versions,
                                        "analysis_version": metadata_analysis,
                                        "cluster_fingerprint": metadata_cluster,
                                    }
                    for pair_fingerprint, spec in review_specs.items():
                        self._save_pattern_candidate_review_with_connection(
                            connection,
                            PatternCandidateReview(
                                user_id=user_id,
                                insight_id=insight.id,
                                action=action,
                                event_versions=spec["event_versions"],
                                analysis_version=spec["analysis_version"],
                                pair_fingerprint=pair_fingerprint,
                                cluster_fingerprint=spec["cluster_fingerprint"],
                                reconsideration_reason=(
                                    str(pattern_candidate_review_reason).strip()
                                    if pattern_candidate_review_reason
                                    else feedback_text or None
                                ),
                            ),
                        )
        return updated, confirmation

    def list_confirmations(self, user_id: str) -> list[InsightConfirmation]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM insight_confirmations
                WHERE user_id = ? ORDER BY created_at DESC
                """,
                (user_id,),
            ).fetchall()
        return [
            InsightConfirmation(
                id=row["id"],
                insight_id=row["insight_id"],
                user_id=row["user_id"],
                decision=InsightDecision(row["decision"]),
                feedback_text=row["feedback_text"],
                insight_snapshot=json.loads(row["insight_snapshot_json"]),
                created_at=datetime.fromisoformat(row["created_at"]),
            )
            for row in rows
        ]

    def list_insight_reviews(
        self,
        user_id: str,
        *,
        insight_id: str | None = None,
    ) -> list[InsightReviewRecord]:
        clauses = ["user_id = ?"]
        values: list[Any] = [user_id]
        if insight_id:
            clauses.append("insight_id = ?")
            values.append(insight_id)
        query = (
            "SELECT * FROM insight_review_records WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC"
        )
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [_row_to_insight_review(row) for row in rows]

    def get_insight_review(
        self,
        user_id: str,
        idempotency_key: str,
    ) -> InsightReviewRecord | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM insight_review_records
                WHERE user_id = ? AND idempotency_key = ?
                """,
                (user_id, idempotency_key),
            ).fetchone()
        return _row_to_insight_review(row) if row else None

    def list_resource_effect_reviews(
        self,
        user_id: str,
        *,
        resource_id: str | None = None,
        event_id: str | None = None,
        effect_context_key: str | None = None,
    ) -> list[ResourceEffectReviewRecord]:
        clauses = ["user_id = ?"]
        values: list[Any] = [user_id]
        if resource_id:
            clauses.append("resource_id = ?")
            values.append(resource_id)
        if event_id:
            clauses.append("event_id = ?")
            values.append(event_id)
        if effect_context_key:
            clauses.append("effect_context_key = ?")
            values.append(effect_context_key)
        query = (
            "SELECT * FROM resource_effect_review_records WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC"
        )
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [_row_to_resource_effect_review(row) for row in rows]

    def get_resource_effect_review(
        self,
        user_id: str,
        idempotency_key: str,
    ) -> ResourceEffectReviewRecord | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM resource_effect_review_records
                WHERE user_id = ? AND idempotency_key = ?
                """,
                (user_id, idempotency_key),
            ).fetchone()
        return _row_to_resource_effect_review(row) if row else None

    def list_pattern_resource_reviews(
        self,
        user_id: str,
        *,
        pattern_id: str | None = None,
        resource_id: str | None = None,
        action: PatternResourceReviewAction | str | None = None,
    ) -> list[PatternResourceReviewRecord]:
        """List immutable pattern/resource review rows newest first."""

        clauses = ["user_id = ?"]
        values: list[Any] = [user_id]
        if pattern_id:
            clauses.append("pattern_id = ?")
            values.append(pattern_id)
        if resource_id:
            clauses.append("resource_id = ?")
            values.append(resource_id)
        if action:
            clauses.append("action = ?")
            values.append(
                action.value if isinstance(action, PatternResourceReviewAction) else str(action)
            )
        query = (
            "SELECT * FROM pattern_resource_review_records WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC"
        )
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [_row_to_pattern_resource_review(row) for row in rows]

    def get_pattern_resource_review(
        self,
        user_id: str,
        idempotency_key: str,
    ) -> PatternResourceReviewRecord | None:
        """Return one relation review by its user-scoped idempotency key."""

        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM pattern_resource_review_records
                WHERE user_id = ? AND idempotency_key = ?
                """,
                (user_id, idempotency_key),
            ).fetchone()
        return _row_to_pattern_resource_review(row) if row else None

    def save_pattern_resource_review(
        self,
        review: PatternResourceReviewRecord,
    ) -> PatternResourceReviewRecord:
        """Persist a recovery row only when its relation edge is already bound.

        Normal product writes must use
        :meth:`apply_pattern_resource_review_transaction`.  Keeping this
        narrow recovery seam prevents callers from inserting an orphan audit
        row or reserving an idempotency key without a matching edge.
        """

        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM graph_edges
                WHERE user_id = ? AND source_id = ? AND target_id = ?
                  AND edge_type = ?
                """,
                (
                    review.user_id,
                    review.pattern_id,
                    review.resource_id,
                    EdgeType.PATTERN_RESOURCE.value,
                ),
            ).fetchone()
            if row is None:
                raise ValueError("模式资源审核记录必须绑定已存在的关系边")
            edge = _row_to_edge(row)
            if str(edge.properties.get("review_record_id") or "") != review.id:
                raise ValueError("模式资源审核记录与关系边的审核 ID 不匹配")
            self._save_pattern_resource_review_with_connection(connection, review)
        return review

    def save_pattern_candidate_review(
        self, review: PatternCandidateReview
    ) -> PatternCandidateReview:
        """Persist one immutable pattern-candidate audit entry."""

        with self._connect() as connection:
            self._save_pattern_candidate_review_with_connection(connection, review)
        return review

    def list_pattern_candidate_reviews(
        self,
        user_id: str,
        *,
        insight_id: str | None = None,
        cluster_fingerprint: str | None = None,
        pair_fingerprint: str | None = None,
        action: PatternCandidateReviewAction | str | None = None,
    ) -> list[PatternCandidateReview]:
        clauses = ["user_id = ?"]
        values: list[Any] = [user_id]
        if insight_id:
            clauses.append("insight_id = ?")
            values.append(insight_id)
        if cluster_fingerprint:
            clauses.append("cluster_fingerprint = ?")
            values.append(cluster_fingerprint)
        if pair_fingerprint:
            clauses.append("pair_fingerprint = ?")
            values.append(pair_fingerprint)
        if action:
            values.append(
                action.value if isinstance(action, PatternCandidateReviewAction) else str(action)
            )
            clauses.append("action = ?")
        query = (
            "SELECT * FROM pattern_candidate_reviews WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC"
        )
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [
            PatternCandidateReview(
                id=row["id"],
                user_id=row["user_id"],
                insight_id=row["insight_id"],
                action=PatternCandidateReviewAction(row["action"]),
                event_versions=json.loads(row["event_versions_json"]),
                analysis_version=row["analysis_version"],
                pair_fingerprint=row["pair_fingerprint"],
                cluster_fingerprint=row["cluster_fingerprint"],
                reconsideration_reason=row["reconsideration_reason"],
                created_at=datetime.fromisoformat(row["created_at"]),
            )
            for row in rows
        ]

    def save_pattern_pair_adjudication(
        self,
        receipt: PatternPairAdjudicationReceipt,
    ) -> PatternPairAdjudicationReceipt:
        """Persist one immutable model adjudication receipt."""

        with self._connect() as connection:
            return self._save_pattern_pair_adjudication_with_connection(
                connection,
                receipt,
            )

    def list_pattern_pair_adjudications(
        self,
        user_id: str,
        *,
        analysis_version: str | None = None,
        pair_fingerprint: str | None = None,
    ) -> list[PatternPairAdjudicationReceipt]:
        clauses = ["user_id = ?"]
        values: list[Any] = [user_id]
        if analysis_version:
            clauses.append("analysis_version = ?")
            values.append(analysis_version)
        if pair_fingerprint:
            clauses.append("pair_fingerprint = ?")
            values.append(pair_fingerprint)
        query = (
            "SELECT * FROM pattern_pair_adjudication_receipts WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC, id DESC"
        )
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [
            PatternPairAdjudicationReceipt(
                id=row["id"],
                user_id=row["user_id"],
                operation_id=row["operation_id"],
                analysis_version=row["analysis_version"],
                pair_fingerprint=row["pair_fingerprint"],
                decision=row["decision"],
                reason=row["reason"],
                created_at=datetime.fromisoformat(row["created_at"]),
            )
            for row in rows
        ]

    def privacy_settings(
        self,
        user_id: str,
        *,
        create_if_missing: bool = False,
    ) -> PrivacySettings:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM privacy_settings WHERE user_id = ?", (user_id,)
            ).fetchone()
            if row is None:
                if not create_if_missing:
                    return PrivacySettings(user_id=user_id)
                connection.execute(
                    """
                    INSERT INTO privacy_settings (
                        user_id, model_enabled, network_enabled,
                        allow_raw_source, provider, model, policy_version,
                        updated_at
                    ) VALUES (?, 0, 0, 0, '', '', ?, ?)
                    """,
                    (user_id, OUTBOUND_POLICY_VERSION, utc_now().isoformat()),
                )
                return PrivacySettings(user_id=user_id)
            columns = set(row.keys())
            try:
                name_rule = connection.execute(
                    "SELECT forbid_person_name_outbound FROM privacy_person_name_rules WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
            except sqlite3.OperationalError:
                name_rule = None

            def value(name: str, default: Any = None) -> Any:
                return row[name] if name in columns else default

        return PrivacySettings(
            user_id=user_id,
            model_enabled=bool(value("model_enabled", 0)),
            network_enabled=bool(value("network_enabled", 0)),
            allow_raw_source=bool(value("allow_raw_source", 0)),
            forbid_person_name_outbound=bool(name_rule[0]) if name_rule is not None else False,
            provider=str(value("provider", "") or ""),
            model=str(value("model", "") or ""),
            policy_version=str(value("policy_version", OUTBOUND_POLICY_VERSION) or OUTBOUND_POLICY_VERSION),
            acknowledged_policy_version=value("acknowledged_policy_version"),
            acknowledged_policy_key=value("acknowledged_policy_key"),
            acknowledged_provider=value("acknowledged_provider"),
            acknowledged_at=value("acknowledged_at"),
        )

    def update_privacy_settings(
        self,
        user_id: str,
        *,
        model_enabled: bool | None = None,
        network_enabled: bool | None = None,
        allow_raw_source: bool | None = None,
        forbid_person_name_outbound: bool | None = None,
        provider: str | None = None,
        model: str | None = None,
        policy_version: str | None = None,
        acknowledge_policy: bool = False,
        acknowledged_policy_key: str | None = None,
        acknowledged_at: str | None = None,
    ) -> PrivacySettings:
        current = self.privacy_settings(user_id, create_if_missing=True)
        now = utc_now().isoformat()
        values = {
            "model_enabled": current.model_enabled if model_enabled is None else bool(model_enabled),
            "network_enabled": current.network_enabled if network_enabled is None else bool(network_enabled),
            "allow_raw_source": current.allow_raw_source if allow_raw_source is None else bool(allow_raw_source),
            "forbid_person_name_outbound": (current.forbid_person_name_outbound
                if forbid_person_name_outbound is None else bool(forbid_person_name_outbound)),
            "provider": current.provider if provider is None else str(provider),
            "model": current.model if model is None else str(model),
            "policy_version": current.policy_version if policy_version is None else str(policy_version),
            "acknowledged_policy_version": current.acknowledged_policy_version,
            "acknowledged_policy_key": current.acknowledged_policy_key,
            "acknowledged_provider": current.acknowledged_provider,
            "acknowledged_at": current.acknowledged_at,
        }
        if acknowledge_policy:
            values.update(
                {
                    "acknowledged_policy_version": values["policy_version"],
                    "acknowledged_policy_key": acknowledged_policy_key,
                    "acknowledged_provider": values["provider"],
                    "acknowledged_at": acknowledged_at or now,
                }
            )
        with self._connect() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS privacy_person_name_rules (
                user_id TEXT PRIMARY KEY,
                forbid_person_name_outbound INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )""")
            connection.execute(
                """
                UPDATE privacy_settings
                SET model_enabled = ?, network_enabled = ?, allow_raw_source = ?,
                    provider = ?, model = ?, policy_version = ?,
                    acknowledged_policy_version = ?, acknowledged_policy_key = ?,
                    acknowledged_provider = ?, acknowledged_at = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (
                    int(values["model_enabled"]),
                    int(values["network_enabled"]),
                    int(values["allow_raw_source"]),
                    values["provider"],
                    values["model"],
                    values["policy_version"],
                    values["acknowledged_policy_version"],
                    values["acknowledged_policy_key"],
                    values["acknowledged_provider"],
                    values["acknowledged_at"],
                    now,
                    user_id,
                ),
            )
            connection.execute("""INSERT INTO privacy_person_name_rules
                (user_id, forbid_person_name_outbound, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    forbid_person_name_outbound=excluded.forbid_person_name_outbound,
                    updated_at=excluded.updated_at""",
                (user_id, int(values["forbid_person_name_outbound"]), now))
        return PrivacySettings(user_id=user_id, **values)

    def get_outbound_operation_snapshot(
        self,
        user_id: str,
        purpose: str,
        operation_id: str,
    ) -> dict[str, Any] | None:
        """Return the persisted non-plaintext snapshot for one operation."""

        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT operation_id, operation_snapshot_sha256, provider, model,
                       policy_version, status, source_count
                FROM outbound_audit
                WHERE user_id = ? AND purpose = ? AND operation_id = ?
                ORDER BY rowid DESC
                LIMIT 1
                """,
                (user_id, purpose, operation_id),
            ).fetchone()
        return dict(row) if row is not None else None

    def ensure_outbound_operation_snapshot(
        self,
        *,
        user_id: str,
        purpose: str,
        operation_id: str,
        operation_snapshot_sha256: str,
        provider: str,
        model: str,
        source_count: int,
        policy_version: str,
        started_at: str,
        status: str = "running",
        completed_at: str | None = None,
        lease_seconds: int = 300,
    ) -> dict[str, Any] | None:
        """Persist an operation boundary before the first provider call.

        The snapshot contains identifiers and hashes only.  A returned row
        means another process already registered this operation.  A stale
        running row can be reclaimed atomically after the lease expires.
        """

        now = utc_now()
        created_at = now.isoformat()
        resolved_status = str(status or "running")
        resolved_approved = int(resolved_status in {"succeeded", "not_needed"})
        resolved_completed_at = (
            completed_at
            if completed_at is not None
            else created_at
            if resolved_status != "running"
            else None
        )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT operation_id, operation_snapshot_sha256, provider, model,
                       policy_version, status, source_count, started_at
                FROM outbound_audit
                WHERE user_id = ? AND purpose = ? AND operation_id = ?
                ORDER BY rowid DESC
                LIMIT 1
                """,
                (user_id, purpose, operation_id),
            ).fetchone()
            if row is not None:
                existing = dict(row)
                same_snapshot = (
                    existing.get("operation_snapshot_sha256") == operation_snapshot_sha256
                )
                if same_snapshot and existing.get("status") == "running":
                    if self._outbound_operation_lease_expired(
                        existing.get("started_at"),
                        now=created_at,
                        lease_seconds=lease_seconds,
                    ):
                        connection.execute(
                            """
                            UPDATE outbound_audit
                            SET approved = 0, blocked_reason = NULL, status = 'running',
                                started_at = ?, completed_at = NULL
                            WHERE user_id = ? AND purpose = ? AND operation_id = ?
                              AND operation_snapshot_sha256 = ? AND status = 'running'
                            """,
                            (
                                started_at,
                                user_id,
                                purpose,
                                operation_id,
                                operation_snapshot_sha256,
                            ),
                        )
                        return None
                elif same_snapshot and resolved_status == "running":
                    # A retry reclaims the same boundary while retaining
                    # vectors already saved by earlier batches.
                    connection.execute(
                        """
                        UPDATE outbound_audit
                        SET approved = 0, blocked_reason = NULL, status = 'running',
                            started_at = ?, completed_at = NULL
                        WHERE user_id = ? AND purpose = ? AND operation_id = ?
                          AND operation_snapshot_sha256 = ? AND status != 'running'
                        """,
                        (
                            started_at,
                            user_id,
                            purpose,
                            operation_id,
                            operation_snapshot_sha256,
                        ),
                    )
                    return None
                return existing
            connection.execute(
                """
                INSERT INTO outbound_audit (
                    id, user_id, purpose, payload_sha256, redactions_json,
                    approved, blocked_reason, created_at, provider, model,
                    source_count, policy_version, status, started_at, completed_at,
                    operation_id, operation_snapshot_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid4()),
                    user_id,
                    purpose,
                    operation_snapshot_sha256,
                    json.dumps(["operation_snapshot_only"], ensure_ascii=False),
                    resolved_approved,
                    None,
                    created_at,
                    provider,
                    model,
                    source_count,
                    policy_version,
                    resolved_status,
                    started_at,
                    resolved_completed_at,
                    operation_id,
                    operation_snapshot_sha256,
                ),
            )
        return None

    def renew_outbound_operation_snapshot(
        self,
        *,
        user_id: str,
        purpose: str,
        operation_id: str,
        operation_snapshot_sha256: str,
    ) -> bool:
        """Refresh a running outbound operation lease without changing its boundary."""

        now = utc_now().isoformat()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            updated = connection.execute(
                """
                UPDATE outbound_audit
                SET started_at = ?, completed_at = NULL
                WHERE user_id = ? AND purpose = ? AND operation_id = ?
                  AND operation_snapshot_sha256 = ? AND status = 'running'
                """,
                (
                    now,
                    user_id,
                    purpose,
                    operation_id,
                    operation_snapshot_sha256,
                ),
            ).rowcount
        return bool(updated)

    def write_outbound_audit(
        self,
        user_id: str,
        purpose: str,
        payload_sha256: str,
        redactions: list[str],
        approved: bool,
        blocked_reason: str | None,
        *,
        operation_guard: dict[str, Any] | None = None,
        provider: str | None = None,
        model: str | None = None,
        source_count: int | None = None,
        policy_version: str | None = None,
        status: str | None = None,
        started_at: str | None = None,
        completed_at: str | None = None,
        operation_id: str | None = None,
        operation_snapshot_sha256: str | None = None,
    ) -> None:
        created_at = utc_now().isoformat()
        resolved_status = status or ("succeeded" if approved else "blocked")
        resolved_started_at = started_at or created_at
        resolved_completed_at = completed_at or created_at
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if operation_guard is not None:
                self._validate_extraction_operation_with_connection(
                    connection,
                    operation_guard,
                )
            if operation_id and operation_snapshot_sha256:
                updated = connection.execute(
                    """
                    UPDATE outbound_audit
                    SET payload_sha256 = ?, redactions_json = ?, approved = ?,
                        blocked_reason = ?, provider = ?, model = ?,
                        source_count = ?, policy_version = ?, status = ?,
                        started_at = ?, completed_at = ?
                    WHERE user_id = ? AND purpose = ? AND operation_id = ?
                      AND operation_snapshot_sha256 = ?
                    """,
                    (
                        payload_sha256,
                        json.dumps(redactions, ensure_ascii=False),
                        int(approved),
                        blocked_reason,
                        provider,
                        model,
                        source_count if source_count is not None else 0,
                        policy_version,
                        resolved_status,
                        resolved_started_at,
                        resolved_completed_at,
                        user_id,
                        purpose,
                        operation_id,
                        operation_snapshot_sha256,
                    ),
                ).rowcount
                if updated:
                    return
            connection.execute(
                """
                INSERT INTO outbound_audit (
                    id, user_id, purpose, payload_sha256, redactions_json,
                    approved, blocked_reason, created_at, provider, model,
                    source_count, policy_version, status, started_at, completed_at,
                    operation_id, operation_snapshot_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid4()),
                    user_id,
                    purpose,
                    payload_sha256,
                    json.dumps(redactions, ensure_ascii=False),
                    int(approved),
                    blocked_reason,
                    created_at,
                    provider,
                    model,
                    source_count if source_count is not None else 0,
                    policy_version,
                    resolved_status,
                    resolved_started_at,
                    resolved_completed_at,
                    operation_id,
                    operation_snapshot_sha256,
                ),
            )

    def merge_outbound_audit_operation(
        self,
        user_id: str,
        operation_id: str,
        *,
        purpose: str,
        source_purposes: tuple[str, ...],
        source_count_purpose: str | None = None,
    ) -> dict[str, Any] | None:
        """Upsert one user-facing summary while retaining recovery details."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            placeholders = ", ".join("?" for _ in source_purposes)
            rows = connection.execute(
                f"""
                SELECT * FROM outbound_audit
                WHERE user_id = ? AND operation_id = ?
                  AND purpose IN ({placeholders})
                ORDER BY created_at, rowid
                """,
                (user_id, operation_id, *source_purposes),
            ).fetchall()
            if not rows:
                return None

            statuses = [str(row["status"] or "") for row in rows]
            has_success = any(status in {"succeeded", "success"} for status in statuses)
            has_failure = any(status in {"failed", "blocked", "partial"} for status in statuses)
            if all(status == "not_needed" for status in statuses):
                resolved_status = "not_needed"
            elif has_failure and has_success:
                resolved_status = "partial"
            elif any(status == "partial" for status in statuses):
                resolved_status = "partial"
            elif any(status == "failed" for status in statuses):
                resolved_status = "failed"
            elif any(status == "blocked" for status in statuses):
                resolved_status = "blocked"
            else:
                resolved_status = "succeeded"

            redactions: set[str] = set()
            blocked_reasons: list[str] = []
            payload_hashes: list[str] = []
            snapshot_hashes: list[str] = []
            for row in rows:
                try:
                    redactions.update(json.loads(row["redactions_json"] or "[]"))
                except (TypeError, json.JSONDecodeError):
                    pass
                if row["blocked_reason"]:
                    blocked_reasons.append(str(row["blocked_reason"]))
                if row["payload_sha256"]:
                    payload_hashes.append(str(row["payload_sha256"]))
                if row["operation_snapshot_sha256"]:
                    snapshot_hashes.append(str(row["operation_snapshot_sha256"]))

            blocked_reason = "；".join(dict.fromkeys(blocked_reasons))[:300] or None
            payload_sha256 = hashlib.sha256(
                "\n".join(sorted(payload_hashes)).encode("ascii")
            ).hexdigest()
            operation_snapshot_sha256 = hashlib.sha256(
                "\n".join(sorted(snapshot_hashes)).encode("ascii")
            ).hexdigest() if snapshot_hashes else None
            completed_values = [
                str(row["completed_at"])
                for row in rows
                if row["completed_at"]
            ]
            completed_at = max(completed_values, default=None)
            provider = next(
                (str(row["provider"]) for row in rows if row["provider"]),
                None,
            )
            model = next(
                (str(row["model"]) for row in rows if row["model"]),
                None,
            )
            policy_version = next(
                (str(row["policy_version"]) for row in rows if row["policy_version"]),
                None,
            )
            started_at = min(
                str(row["started_at"] or row["created_at"])
                for row in rows
            )
            source_count_rows = (
                [row for row in rows if row["purpose"] == source_count_purpose]
                if source_count_purpose
                else []
            )
            if not source_count_rows:
                source_count_rows = rows
            source_count = max(
                int(row["source_count"] or 0) for row in source_count_rows
            )
            existing = connection.execute(
                """
                SELECT id FROM outbound_audit
                WHERE user_id = ? AND purpose = ? AND operation_id = ?
                ORDER BY rowid DESC
                LIMIT 1
                """,
                (user_id, purpose, operation_id),
            ).fetchone()
            values = (
                payload_sha256,
                json.dumps(sorted(redactions), ensure_ascii=False),
                int(resolved_status in {"succeeded", "not_needed"}),
                blocked_reason,
                provider,
                model,
                source_count,
                policy_version,
                resolved_status,
                started_at,
                completed_at,
                operation_snapshot_sha256,
            )
            if existing is not None:
                connection.execute(
                    """
                    UPDATE outbound_audit
                    SET payload_sha256 = ?, redactions_json = ?, approved = ?,
                        blocked_reason = ?, provider = ?, model = ?,
                        source_count = ?, policy_version = ?, status = ?,
                        started_at = ?, completed_at = ?,
                        operation_snapshot_sha256 = ?
                    WHERE id = ?
                    """,
                    (*values, existing["id"]),
                )
            else:
                connection.execute(
                    """
                    INSERT INTO outbound_audit (
                        id, user_id, purpose, payload_sha256, redactions_json,
                        approved, blocked_reason, created_at, provider, model,
                        source_count, policy_version, status, started_at, completed_at,
                        operation_id, operation_snapshot_sha256
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid4()),
                        user_id,
                        purpose,
                        payload_sha256,
                        json.dumps(sorted(redactions), ensure_ascii=False),
                        int(resolved_status in {"succeeded", "not_needed"}),
                        blocked_reason,
                        utc_now().isoformat(),
                        provider,
                        model,
                        source_count,
                        policy_version,
                        resolved_status,
                        started_at,
                        completed_at,
                        operation_id,
                        operation_snapshot_sha256,
                    ),
                )
            merged = connection.execute(
                """
                SELECT * FROM outbound_audit
                WHERE user_id = ? AND purpose = ? AND operation_id = ?
                ORDER BY rowid DESC
                LIMIT 1
                """,
                (user_id, purpose, operation_id),
            ).fetchone()
            return dict(merged) if merged is not None else None

    def save_extraction_draft(
        self,
        draft: dict[str, Any],
        *,
        operation_guard: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = utc_now().isoformat()
        draft_id = str(draft.get("id") or uuid4())
        payload = {**draft, "id": draft_id, "updated_at": now}
        created_at = str(payload.get("created_at") or now)
        source_ids = payload.get("source_event_ids") or []
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if operation_guard is not None:
                self._validate_extraction_operation_with_connection(
                    connection,
                    operation_guard,
                )
            connection.execute(
                """
                INSERT INTO extraction_drafts (
                    id, user_id, source_event_ids_json, status, content_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    source_event_ids_json = excluded.source_event_ids_json,
                    status = excluded.status,
                    content_json = excluded.content_json,
                    updated_at = excluded.updated_at
                """,
                (
                    draft_id,
                    str(payload.get("user_id") or ""),
                    json.dumps(source_ids, ensure_ascii=False),
                    str(payload.get("status") or "pending"),
                    json.dumps(payload, ensure_ascii=False),
                    created_at,
                    now,
                ),
            )
        return payload

    def get_extraction_draft(self, draft_id: str, user_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT content_json FROM extraction_drafts WHERE id = ? AND user_id = ?",
                (draft_id, user_id),
            ).fetchone()
        return json.loads(row["content_json"]) if row else None


def _archive_order(node: EventMemory) -> tuple[datetime, str]:
    value = node.created_at
    if value.tzinfo is not None and value.utcoffset() is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value, node.id


def _event_reference_is_active(
    connection: sqlite3.Connection,
    user_id: str,
    event_id: str,
) -> bool:
    """Check whether an evidence event can still support a relation."""

    row = connection.execute(
        "SELECT memory_type, content_json FROM memories WHERE id = ? AND user_id = ?",
        (event_id, user_id),
    ).fetchone()
    event = _row_to_memory(row) if row else None
    return isinstance(event, EventMemory) and event.status in {
        EventStatus.ACTIVE,
        EventStatus.REVISED,
    }


_REFERENCE_LIST_SUFFIX = "_event_ids"
_REFERENCE_LIST_KEYS = {"event_ids", "source_insight_ids"}


def _rewrite_memory_references(
    value: Any,
    *,
    old_id: str | None = None,
    new_id: str | None = None,
    removed_ids: set[str] | None = None,
) -> tuple[Any, bool]:
    """Rewrite persisted event/insight ID lists without touching user text."""

    if isinstance(value, dict):
        changed = False
        result: dict[str, Any] = {}
        for key, child in value.items():
            if key == "analysis_event_versions" and isinstance(child, dict):
                rewritten: dict[str, Any] = {}
                for child_key, child_value in child.items():
                    if removed_ids and child_key in removed_ids:
                        changed = True
                        continue
                    replacement_key = new_id if old_id and child_key == old_id else child_key
                    changed = changed or replacement_key != child_key
                    rewritten[replacement_key] = child_value
                result[key] = rewritten
                continue
            if isinstance(child, list) and (
                key in _REFERENCE_LIST_KEYS or key.endswith(_REFERENCE_LIST_SUFFIX)
            ):
                rewritten_list = []
                for child_value in child:
                    if removed_ids and child_value in removed_ids:
                        changed = True
                        continue
                    replacement = new_id if old_id and child_value == old_id else child_value
                    changed = changed or replacement != child_value
                    if replacement not in rewritten_list:
                        rewritten_list.append(replacement)
                result[key] = rewritten_list
                continue
            if key in {"source_event_id", "source_insight_id"}:
                if removed_ids and child in removed_ids:
                    result[key] = None
                    changed = True
                else:
                    replacement = new_id if old_id and child == old_id else child
                    result[key] = replacement
                    changed = changed or replacement != child
                continue
            rewritten_child, child_changed = _rewrite_memory_references(
                child,
                old_id=old_id,
                new_id=new_id,
                removed_ids=removed_ids,
            )
            result[key] = rewritten_child
            changed = changed or child_changed
        return result, changed

    if isinstance(value, list):
        rewritten_items = []
        changed = False
        for item in value:
            rewritten_item, item_changed = _rewrite_memory_references(
                item,
                old_id=old_id,
                new_id=new_id,
                removed_ids=removed_ids,
            )
            rewritten_items.append(rewritten_item)
            changed = changed or item_changed
        return rewritten_items, changed

    return value, False


def _row_to_memory(row: sqlite3.Row) -> MemoryRecord:
    memory_type = MemoryType(row["memory_type"])
    model = _MODEL_BY_TYPE.get(memory_type)
    if model is None:
        raise ValueError(f"不支持的本地记忆类型: {memory_type}")
    payload = json.loads(row["content_json"])
    if memory_type == MemoryType.PERSON:
        from .people01_contract import normalize_person_memory_payload

        payload, _ = normalize_person_memory_payload(
            payload,
            legacy="card_state" not in payload,
        )
    return model.model_validate(payload)


def _merge_person_roles(
    person: PersonMemory,
    *,
    submitted_roles: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep system roles while replacing only the user-owned role selection."""

    candidates = [
        item.model_dump(mode="json")
        for item in person.role_tags
        if item.source != "explicit_user"
    ] + list(submitted_roles)
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for role in candidates:
        key = json.dumps(role, ensure_ascii=False, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        merged.append(role)
    return merged


def _person_identity_names_after_card_save(
    person: PersonMemory,
    *,
    canonical_name: str,
    aliases: list[str],
) -> list[dict[str, Any]]:
    """Keep prior names as former names while promoting saved names explicitly."""

    desired = {canonical_name, *aliases}
    result: list[IdentityName] = []
    seen: set[tuple[str, str]] = set()
    for item in person.identity_names:
        if item.value in desired and item.source in {
            IdentityNameSource.LEGACY_CANONICAL,
            IdentityNameSource.LEGACY_ALIAS,
        }:
            continue
        updated = item
        if item.source == IdentityNameSource.CANONICAL and item.value != canonical_name:
            updated = item.model_copy(
                update={"source": IdentityNameSource.FORMER_CONFIRMED_CANONICAL}
            )
        elif item.source == IdentityNameSource.CONFIRMED_ALIAS and item.value not in aliases:
            updated = item.model_copy(
                update={"source": IdentityNameSource.FORMER_CONFIRMED_ALIAS}
            )
        key = (updated.value, updated.source.value)
        if key not in seen:
            seen.add(key)
            result.append(updated)

    old_by_value = {item.value: item for item in person.identity_names}
    canonical_source = old_by_value.get(canonical_name)
    current_canonical = IdentityName(
        value=canonical_name,
        source=IdentityNameSource.CANONICAL,
        trust=IdentityNameTrust.CONFIRMED,
        mention_ids=(canonical_source.mention_ids if canonical_source else []),
    )
    for item in [current_canonical, *[
        IdentityName(
            value=alias,
            source=IdentityNameSource.CONFIRMED_ALIAS,
            trust=IdentityNameTrust.CONFIRMED,
            mention_ids=(old_by_value.get(alias).mention_ids if old_by_value.get(alias) else []),
        )
        for alias in aliases
    ]]:
        key = (item.value, item.source.value)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return [item.model_dump(mode="json") for item in result]


def _row_to_insight_review(row: sqlite3.Row) -> InsightReviewRecord:
    return InsightReviewRecord(
        id=row["id"],
        insight_id=row["insight_id"],
        user_id=row["user_id"],
        action=InsightReviewAction(row["action"]),
        idempotency_key=row["idempotency_key"],
        payload_fingerprint=row["payload_fingerprint"],
        feedback_text=row["feedback_text"],
        insight_snapshot=json.loads(row["insight_snapshot_json"]),
        result_snapshot=json.loads(row["result_snapshot_json"]),
        created_at=_parse_datetime(row["created_at"]),
    )


def _row_to_resource_effect_review(row: sqlite3.Row) -> ResourceEffectReviewRecord:
    return ResourceEffectReviewRecord(
        id=row["id"],
        user_id=row["user_id"],
        resource_id=row["resource_id"],
        event_id=row["event_id"],
        effect_context_key=row["effect_context_key"],
        effect_decision=row["effect_decision"],
        action=ResourceEffectReviewAction(row["action"]),
        idempotency_key=row["idempotency_key"],
        payload_fingerprint=row["payload_fingerprint"],
        normalized_payload=json.loads(row["normalized_payload_json"]),
        result_snapshot=json.loads(row["result_snapshot_json"]),
        reviewed_by=row["reviewed_by"],
        created_at=_parse_datetime(row["created_at"]),
    )


def _row_to_pattern_resource_review(row: sqlite3.Row) -> PatternResourceReviewRecord:
    return PatternResourceReviewRecord(
        id=row["id"],
        user_id=row["user_id"],
        pattern_id=row["pattern_id"],
        resource_id=row["resource_id"],
        action=PatternResourceReviewAction(row["action"]),
        idempotency_key=row["idempotency_key"],
        payload_fingerprint=row["payload_fingerprint"],
        normalized_payload=json.loads(row["normalized_payload_json"]),
        relationship_evidence=json.loads(row["relationship_evidence_json"]),
        applicability_conditions=json.loads(row["applicability_conditions_json"]),
        evidence_event_ids=json.loads(row["evidence_event_ids_json"]),
        event_versions=json.loads(row["event_versions_json"]),
        pattern_version=row["pattern_version"],
        resource_version=row["resource_version"],
        result_snapshot=json.loads(row["result_snapshot_json"]),
        reviewed_by=row["reviewed_by"],
        created_at=_parse_datetime(row["created_at"]),
    )


def _row_to_answer_review(row: sqlite3.Row) -> AnswerReviewRecord:
    return AnswerReviewRecord(
        id=row["id"],
        answer_id=row["answer_id"],
        user_id=row["user_id"],
        action=AnswerReviewAction(row["action"]),
        idempotency_key=row["idempotency_key"],
        payload_fingerprint=row["payload_fingerprint"],
        normalized_payload=json.loads(row["normalized_payload_json"]),
        answer_snapshot=json.loads(row["answer_snapshot_json"]),
        result_snapshot=json.loads(row["result_snapshot_json"]),
        reviewed_by=row["reviewed_by"],
        created_at=_parse_datetime(row["created_at"]),
    )


def _row_to_person_identity_candidate_review(
    row: sqlite3.Row,
) -> PersonIdentityCandidateReview:
    return PersonIdentityCandidateReview(
        id=row["id"],
        candidate_id=row["candidate_id"],
        user_id=row["user_id"],
        action=PersonIdentityCandidateReviewAction(row["action"]),
        idempotency_key=row["idempotency_key"],
        payload_fingerprint=row["payload_fingerprint"],
        normalized_payload=json.loads(row["normalized_payload_json"]),
        candidate_snapshot=json.loads(row["candidate_snapshot_json"]),
        mention_ids=json.loads(row["mention_ids_json"]),
        person_ids=json.loads(row["person_ids_json"]),
        edge_ids=json.loads(row["edge_ids_json"]),
        result_snapshot=json.loads(row["result_snapshot_json"]),
        reviewed_by=row["reviewed_by"],
        created_at=_parse_datetime(row["created_at"]),
    )


def _row_to_edge(row: sqlite3.Row) -> Edge:
    """Load both current and pre-contract rows without hiding bad legacy data."""

    try:
        properties = json.loads(row["properties_json"] or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        properties = {"legacy_properties_error": True}
    if not isinstance(properties, dict):
        properties = {"legacy_properties": properties}
    values = {
        "id": row["id"],
        "user_id": row["user_id"],
        "source_id": row["source_id"],
        "target_id": row["target_id"],
        "edge_type": row["edge_type"],
        "status": row["status"],
        "confidence": row["confidence"],
        "properties": properties,
        "created_at": _parse_datetime(row["created_at"]),
        "updated_at": _parse_datetime(row["updated_at"]),
    }
    try:
        return Edge(**values)
    except (ValidationError, ValueError, TypeError):
        # ``model_construct`` intentionally bypasses the self-loop and enum
        # validators so an old illegal row can still be displayed and audited.
        return Edge.model_construct(
            memory_type=MemoryType.EDGE,
            **values,
        )


def _answer_evidence_invalidation_properties(
    answer: AnswerMemory,
    event: MemoryRecord | None,
    existing: dict[str, Any] | None,
    event_id: str,
) -> dict[str, Any]:
    """Refresh edge versions while marking one source event stale."""

    properties = dict(existing or {})
    answer_version = answer.updated_at.isoformat()
    event_version = event.updated_at.isoformat() if isinstance(event, EventMemory) else ""
    properties.update(
        {
            "source": "answer_evidence_invalidation",
            "answer_version": answer_version,
            "event_version": event_version,
            "evidence_text": answer.evidence_text,
            "source_answer_ids": list(answer.source_answer_ids) or [answer.id],
            "evidence_review_status": "needs_review",
            "evidence_review_reason": "source_event_changed_or_retired",
            "evidence_review_event_id": event_id,
            "related_object_versions": {
                "source": {"id": answer.id, "version": answer_version},
                "target": {"id": event_id, "version": event_version},
            },
        }
    )
    raw_items = properties.get("evidence_items")
    if not isinstance(raw_items, list) or not raw_items:
        raw_items = [{}]
    properties["evidence_items"] = [
        {
            **(item if isinstance(item, dict) else {}),
            "source_id": answer.id,
            "target_id": event_id,
            "source_version": answer_version,
            "target_version": event_version,
            "status": "proposed",
            "evidence_text": answer.evidence_text,
        }
        for item in raw_items
    ]
    return properties


def _merge_invalidation_entries(
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged: dict[tuple[str, str, str], dict[str, Any]] = {}
    for entry in entries:
        kind = str(entry.get("kind") or "")
        reason = str(entry.get("reason") or "")
        action = str(entry.get("action") or "")
        key = (kind, reason, action)
        current = merged.setdefault(
            key,
            {
                "kind": kind,
                "entity_ids": [],
                **({"reason": reason} if reason else {}),
                **({"action": action} if action else {}),
            },
        )
        current["entity_ids"] = list(
            dict.fromkeys(
                [
                    *current["entity_ids"],
                    *(str(value) for value in entry.get("entity_ids") or []),
                ]
            )
        )
    return [entry for entry in merged.values() if entry["entity_ids"]]


def _parse_datetime(value: Any) -> datetime:
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return utc_now()
