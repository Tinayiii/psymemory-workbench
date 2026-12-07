"""Transactional, rebuildable SQL fields derived from canonical memory JSON.

The caller owns schema authorization and transactions. Install the DDL, refresh
the store's write fence if needed, then backfill before exposing this projection.
SQLite's built-in JSON functions run at write time, including legacy SQL writes;
reading these fields never reconstructs or validates a complete memory object.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from typing import Any


PROJECTION_VERSION = 1
TABLES = frozenset({
    "memory_read_fields", "memory_field_values", "memory_read_projection_state",
})
ARRAY_FIELDS = {
    "who": "$.fact.who",
    "emotion_basic": "$.emotion_basic",
    "emotion_actual": "$.emotion_actual",
    "pattern_tags": "$.pattern_tags",
    "event_evidence_texts": "$.event_evidence_texts",
    "evidence_event_ids": "$.evidence_event_ids",
    "source_event_ids": "$.source_event_ids",
    "tags": "$.tags",
    "aliases": "$.aliases",
    "review_reasons": "$.review_reasons",
}
_EVENT_ARRAY_FIELDS = (
    "emotion_basic", "emotion_actual", "pattern_tags", "event_evidence_texts",
    "review_reasons",
)
_EVENT_SCALAR_COLUMNS = (
    "title", "summary", "occurred_at", "source", "raw_ref", "fact_what",
    "fact_context", "fact_trigger", "fact_result", "body_sense", "thoughts",
    "behavior", "meaning", "emotion_intensity", "experience_mode",
)
_JSON_COLUMNS = {
    "title": ("$.title", None),
    "summary": ("$.summary", ""),
    "occurred_at": ("$.occurred_at", None),
    "source": ("$.source", None),
    "raw_ref": ("$.raw_ref", None),
    "fact_what": ("$.fact.what", ""),
    "fact_context": ("$.fact.context", None),
    "fact_trigger": ("$.fact.trigger", None),
    "fact_result": ("$.fact.result", None),
    "body_sense": ("$.body_sense", None),
    "thoughts": ("$.thoughts", None),
    "behavior": ("$.behavior", None),
    "meaning": ("$.meaning", None),
    "emotion_intensity": ("$.emotion_intensity", None),
    "experience_mode": ("$.experience_mode", "literal_event"),
    "content": ("$.content", None),
    "payload_kind": ("$.payload_kind", None),
    "answer_contents": ("$.answer_contents", None),
    "canonical_name": ("$.canonical_name", None),
    "pattern_name": ("$.pattern_name", None),
    "name": ("$.name", None),
}
_COMMON_COLUMNS = (
    "id", "user_id", "memory_type", "sensitivity", "status", "created_at",
    "updated_at", "origin", "verification_status", "occurred_at_raw",
    "occurred_at_status",
)
_COLUMNS = (*_COMMON_COLUMNS, *_JSON_COLUMNS, "search_text")
_SEARCH_PATHS = (
    "$.title", "$.raw_ref", "$.source", "$.sensitivity", "$.status",
    "$.verification_status", "$.origin", "$.created_at", "$.occurred_at",
    "$.summary", "$.fact.what", "$.fact.context", "$.fact.result", "$.fact.who",
    "$.emotion_basic", "$.emotion_actual", "$.body_sense", "$.thoughts",
    "$.behavior", "$.meaning", "$.pattern_tags",
)
_SEARCH_ARRAY_PATHS = frozenset({
    "$.fact.who", "$.emotion_basic", "$.emotion_actual", "$.pattern_tags",
})
_STATE_DDL = """CREATE TABLE IF NOT EXISTS memory_read_projection_state (
    id INTEGER PRIMARY KEY CHECK(id=1), projection_version INTEGER NOT NULL
)"""


def _json(alias: str, path: str) -> str:
    return f"json_extract({alias}.content_json, '{path}')"


def _search_text(alias: str) -> str:
    # Preserve the existing search field order and raw (pre-default) content.
    # SQLite lower() is not Unicode casefold; normalize this plain TEXT only
    # when querying, rather than changing the established search semantics.
    expressions = []
    for path in _SEARCH_PATHS:
        if path in _SEARCH_ARRAY_PATHS:
            value = f"""(SELECT group_concat(value, ' ') FROM (
                SELECT item.value AS value FROM json_each({alias}.content_json, '{path}') AS item
                WHERE json_type({alias}.content_json, '{path}')='array' AND item.type='text'
                ORDER BY CAST(item.key AS INTEGER)
            ))"""
        else:
            value = _json(alias, path)
        expressions.append(f"COALESCE({value}, '')")
    return " || ' ' || ".join(expressions)


def normalize_search_text(value: Any) -> str:
    """Normalize an already flattened SQL TEXT value, never a JSON document."""
    return " ".join(str(value or "").split()).casefold()


def _origin(alias: str) -> str:
    # Match MemoryNode.migrate_legacy_verification, including its ordering:
    # extracted events do not become explicit-user memories just because the
    # legacy source is manual.
    return f"""CASE WHEN json_type({alias}.content_json, '$.origin') IS NOT NULL
        THEN {_json(alias, '$.origin')}
        WHEN instr(COALESCE({_json(alias, '$.raw_ref')}, ''), '::event-') > 0
            THEN 'system_extracted'
        WHEN {_json(alias, '$.source')} = 'manual' OR {alias}.memory_type = 'person'
            THEN 'explicit_user'
        ELSE 'legacy' END"""


def _legacy_verified(alias: str) -> str:
    # The legacy model uses bool(raw_value), not bool after Pydantic coercion.
    value = _json(alias, "$.user_verified")
    return f"""CASE json_type({alias}.content_json, '$.user_verified')
        WHEN 'true' THEN 1 WHEN 'false' THEN 0 WHEN 'null' THEN 0
        WHEN 'integer' THEN {value} != 0 WHEN 'real' THEN {value} != 0
        WHEN 'text' THEN length({value}) > 0
        WHEN 'array' THEN json_array_length({value}) > 0
        WHEN 'object' THEN EXISTS (SELECT 1 FROM json_each({value}))
        ELSE 0 END"""


def _expressions(alias: str) -> list[str]:
    # Identity remains bounded by the canonical table's keys. Content fields
    # prefer JSON, since compatibility migrations sometimes update only JSON.
    result = [
        f"{alias}.id", f"{alias}.user_id", f"{alias}.memory_type",
        f"COALESCE({_json(alias, '$.sensitivity')}, {alias}.sensitivity)",
        f"COALESCE({_json(alias, '$.status')}, {alias}.status, CASE WHEN {alias}.memory_type='event' THEN 'active' END)",
        f"COALESCE({_json(alias, '$.created_at')}, {alias}.created_at)",
        f"COALESCE({_json(alias, '$.updated_at')}, {alias}.updated_at)",
    ]
    origin = _origin(alias)
    result.extend([
        origin,
        f"""CASE WHEN json_type({alias}.content_json, '$.verification_status') IS NOT NULL
            THEN {_json(alias, '$.verification_status')}
            WHEN ({origin}) = 'system_extracted' THEN 'unreviewed'
            WHEN ({_legacy_verified(alias)}) OR ({origin}) = 'explicit_user'
                THEN 'user_confirmed'
            ELSE 'unreviewed' END""",
        f"COALESCE({_json(alias, '$.occurred_at_raw')}, {_json(alias, '$.occurred_at')})",
        f"""CASE WHEN {_json(alias, '$.occurred_at')} IS NOT NULL
            AND COALESCE({_json(alias, '$.occurred_at_status')}, 'missing') = 'missing'
            THEN 'valid' ELSE COALESCE({_json(alias, '$.occurred_at_status')}, 'missing') END""",
    ])
    for column, (path, default) in _JSON_COLUMNS.items():
        value = _json(alias, path)
        if column == "source":
            value = f"COALESCE({value}, CASE WHEN {alias}.memory_type='event' THEN 'manual' END)"
        result.append(value if default is None else f"COALESCE({value}, '{default}')")
    result.append(_search_text(alias))
    return result


def _upsert_fields(alias: str, source: str = "") -> str:
    columns = ", ".join(_COLUMNS)
    expressions = ", ".join(_expressions(alias))
    updates = ", ".join(f"{name}=excluded.{name}" for name in _COLUMNS if name != "id")
    # WHERE also disambiguates SQLite's INSERT SELECT ... ON CONFLICT parser.
    return (f"INSERT INTO memory_read_fields ({columns}) SELECT {expressions} "
            f"{source} WHERE 1 ON CONFLICT(id) DO UPDATE SET {updates};")


def _insert_values(alias: str, source: str = "") -> str:
    statements = []
    for field, path in ARRAY_FIELDS.items():
        each = f"json_each({alias}.content_json, '{path}') AS item"
        tables = f"{source}, {each}" if source else f"FROM {each}"
        statements.append(f"""INSERT INTO memory_field_values
            (memory_id, user_id, field, ordinal, value)
            SELECT {alias}.id, {alias}.user_id, '{field}', CAST(item.key AS INTEGER), item.value
            {tables}
            WHERE json_type({alias}.content_json, '{path}') = 'array' AND item.type = 'text';""")
    return "\n".join(statements)


def _trigger_definitions() -> dict[str, str]:
    synchronize = _upsert_fields("NEW") + "\n" + _insert_values("NEW")
    return {
        "memory_read_fields_insert": f"""CREATE TRIGGER memory_read_fields_insert
            AFTER INSERT ON memories BEGIN
            DELETE FROM memory_field_values WHERE memory_id = NEW.id;
            {synchronize}
            END""",
        "memory_read_fields_update": f"""CREATE TRIGGER memory_read_fields_update
            AFTER UPDATE OF id,user_id,memory_type,sensitivity,status,content_json,created_at,updated_at
            ON memories BEGIN
            DELETE FROM memory_field_values WHERE memory_id IN (OLD.id, NEW.id);
            DELETE FROM memory_read_fields WHERE id = OLD.id AND OLD.id != NEW.id;
            {synchronize}
            END""",
        "memory_read_fields_delete": """CREATE TRIGGER memory_read_fields_delete
            AFTER DELETE ON memories BEGIN
            DELETE FROM memory_field_values WHERE memory_id = OLD.id;
            DELETE FROM memory_read_fields WHERE id = OLD.id;
            END""",
    }


def _stored_version(connection: sqlite3.Connection) -> int | None:
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_read_projection_state'"
    ).fetchone()
    if not exists:
        return None
    row = connection.execute(
        "SELECT projection_version FROM memory_read_projection_state WHERE id=1"
    ).fetchone()
    return int(row[0]) if row else None


def _normalized(sql: str) -> str:
    return " ".join(sql.strip().rstrip(";").split())


def ensure_schema(connection: sqlite3.Connection) -> bool:
    """Install only DDL; return whether the caller must run ``backfill``.

    No DML is issued here, so a fenced caller can authorize the additive schema
    before starting the backfill. A repair drops and recreates the tiny marker
    table: if fence authorization commits the DDL before backfill, a crash must
    not leave the old "ready" marker above incomplete or stale projection data.
    """
    version = _stored_version(connection)
    if version is not None and version > PROJECTION_VERSION:
        raise ValueError("Structured memory projection uses a newer version")
    tables = {str(row[0]) for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}
    needs_backfill = version != PROJECTION_VERSION or not TABLES <= tables
    typed = ",\n".join(
        f"{name} {'INTEGER' if name == 'emotion_intensity' else 'TEXT'}"
        for name in _JSON_COLUMNS
    )
    connection.execute(f"""CREATE TABLE IF NOT EXISTS memory_read_fields (
        id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE ON UPDATE CASCADE,
        user_id TEXT NOT NULL, memory_type TEXT NOT NULL, sensitivity TEXT NOT NULL,
        status TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        origin TEXT NOT NULL, verification_status TEXT NOT NULL,
        occurred_at_raw TEXT, occurred_at_status TEXT NOT NULL,
        {typed}, search_text TEXT NOT NULL
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS memory_field_values (
        memory_id TEXT NOT NULL REFERENCES memory_read_fields(id) ON DELETE CASCADE ON UPDATE CASCADE,
        user_id TEXT NOT NULL, field TEXT NOT NULL, ordinal INTEGER NOT NULL,
        value TEXT NOT NULL, PRIMARY KEY(memory_id,field,ordinal)
    )""")
    connection.execute(_STATE_DDL)
    expected_columns = {
        "memory_read_fields": set(_COLUMNS),
        "memory_field_values": {"memory_id", "user_id", "field", "ordinal", "value"},
        "memory_read_projection_state": {"id", "projection_version"},
    }
    for table, expected in expected_columns.items():
        actual = {str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})")}
        if not expected <= actual:
            raise ValueError(f"Structured memory projection schema is incomplete: {table}")
    indexes = {
        "idx_memory_read_type_status": "memory_read_fields(user_id,memory_type,status,updated_at DESC,id)",
        "idx_memory_read_review": "memory_read_fields(user_id,verification_status,updated_at DESC,id)",
        "idx_memory_read_event_time": "memory_read_fields(user_id,memory_type,occurred_at DESC,id)",
        "idx_memory_field_lookup": "memory_field_values(user_id,field,value,memory_id)",
    }
    for name, target in indexes.items():
        connection.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
    for name, sql in _trigger_definitions().items():
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' AND name=?", (name,)
        ).fetchone()
        if row and _normalized(str(row[0])) == _normalized(sql):
            continue
        needs_backfill = True
        connection.execute(f"DROP TRIGGER IF EXISTS {name}")
        connection.execute(sql)
    if needs_backfill and version is not None:
        connection.execute("DROP TABLE memory_read_projection_state")
        connection.execute(_STATE_DDL)
    return needs_backfill


def backfill(connection: sqlite3.Connection) -> int:
    """Rebuild a version under the caller's transaction; leave canonical rows intact.

    Only call after ``ensure_schema`` requested a rebuild, or for an explicit
    repair. Neither this function nor DDL installation commits the transaction.
    """
    connection.execute("DELETE FROM memory_field_values")
    connection.execute("DELETE FROM memory_read_fields")
    connection.execute(_upsert_fields("m", "FROM memories AS m"))
    for statement in _insert_values("m", "FROM memories AS m").split(";"):
        if statement.strip():
            connection.execute(statement)
    connection.execute("""INSERT INTO memory_read_projection_state(id,projection_version)
        VALUES (1,?) ON CONFLICT(id) DO UPDATE SET projection_version=excluded.projection_version""",
        (PROJECTION_VERSION,))
    return int(connection.execute("SELECT count(*) FROM memory_read_fields").fetchone()[0])


def projection_ready(connection: sqlite3.Connection) -> bool:
    """Read the completion marker, without scanning or parsing canonical rows."""
    return _stored_version(connection) == PROJECTION_VERSION


def _require_ready(connection: sqlite3.Connection) -> None:
    if not projection_ready(connection):
        raise RuntimeError("Structured memory projection is not ready")


def _dict_rows(cursor: sqlite3.Cursor) -> list[dict[str, Any]]:
    names = [str(column[0]) for column in cursor.description or ()]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def read_event_fields(
    connection: sqlite3.Connection,
    user_id: str,
    ids: Iterable[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Read event columns and ordered string arrays without JSON deserialization."""
    _require_ready(connection)
    requested = None if ids is None else tuple(dict.fromkeys(str(item) for item in ids))
    if requested == ():
        return {}
    batches = [None] if requested is None else [requested[i:i + 400] for i in range(0, len(requested), 400)]
    result: dict[str, dict[str, Any]] = {}
    event_columns = [*_COMMON_COLUMNS, *_EVENT_SCALAR_COLUMNS]
    for batch in batches:
        args: list[Any] = [str(user_id)]
        clause = "user_id=? AND memory_type='event'"
        if batch is not None:
            clause += f" AND id IN ({','.join('?' for _ in batch)})"
            args.extend(batch)
        rows = _dict_rows(connection.execute(
            f"SELECT {','.join(event_columns)} FROM memory_read_fields WHERE {clause} ORDER BY updated_at DESC,id", args
        ))
        for row in rows:
            row["fact"] = {key: row.pop(f"fact_{key}") for key in ("what", "context", "trigger", "result")}
            row["fact"]["who"] = []
            for field in _EVENT_ARRAY_FIELDS:
                row[field] = []
            result[row["id"]] = row
    for start in range(0, len(result), 400):
        batch = tuple(result)[start:start + 400]
        placeholders = ",".join("?" for _ in batch)
        rows = connection.execute(
            f"SELECT memory_id,field,value FROM memory_field_values WHERE user_id=? AND memory_id IN ({placeholders}) ORDER BY memory_id,field,ordinal",
            (str(user_id), *batch),
        )
        for memory_id, field, value in rows:
            target = result[str(memory_id)]
            if field == "who":
                target["fact"]["who"].append(value)
            elif field in _EVENT_ARRAY_FIELDS:
                target[field].append(value)
    return result


def query_memory_ids(
    connection: sqlite3.Connection,
    user_id: str,
    *,
    memory_type: str | None = None,
    status: str | None = None,
    verification_status: str | None = None,
    field: str | None = None,
    value: str | None = None,
    limit: int | None = None,
) -> list[str]:
    """Filter stable fields in SQL; this does not replace domain eligibility checks."""
    _require_ready(connection)
    clauses, args = ["m.user_id=?"], [str(user_id)]
    for column, selected in (("memory_type", memory_type), ("status", status), ("verification_status", verification_status)):
        if selected is not None:
            clauses.append(f"m.{column}=?")
            args.append(str(selected))
    if field is not None:
        if field not in ARRAY_FIELDS or value is None:
            raise ValueError("An indexed array field and exact value are required")
        clauses.append("""m.id IN (SELECT v.memory_id FROM memory_field_values AS v
            WHERE v.user_id=? AND v.field=? AND v.value=?)""")
        args.extend([str(user_id), field, str(value)])
    elif value is not None:
        raise ValueError("A field is required with a value")
    sql = "SELECT m.id FROM memory_read_fields AS m WHERE " + " AND ".join(clauses) + " ORDER BY m.updated_at DESC,m.id"
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        sql += " LIMIT ?"
        args.append(limit)
    return [str(row[0]) for row in connection.execute(sql, args)]
