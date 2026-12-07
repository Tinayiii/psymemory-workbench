"""Memory Port DDL shared with the protected store migrator."""

PORT_STORE_TABLES = frozenset({"port_review_snapshots", "port_pattern_confirmations", "port_store_identity"})
PORT_STORE_SCHEMA = (
    'CREATE TABLE IF NOT EXISTS port_review_snapshots (token TEXT PRIMARY KEY, user_id TEXT NOT NULL, insight_id TEXT NOT NULL, insight_version TEXT NOT NULL, events TEXT NOT NULL, expires REAL NOT NULL)',
    'CREATE TABLE IF NOT EXISTS port_pattern_confirmations (user_id TEXT NOT NULL, pattern_id TEXT NOT NULL, pattern_version TEXT NOT NULL, event_id TEXT NOT NULL, event_version TEXT NOT NULL, insight_id TEXT NOT NULL, command_id TEXT NOT NULL, display_contract TEXT NOT NULL, confirmed_at REAL NOT NULL, PRIMARY KEY(user_id,pattern_id,event_id))',
    'CREATE TABLE IF NOT EXISTS port_store_identity (singleton INTEGER PRIMARY KEY CHECK(singleton=1), incarnation TEXT NOT NULL, original_path TEXT NOT NULL)',
)


def ensure_store_schema(connection):
    """DDL only; protected stores call this inside their backed-up migration."""
    for statement in PORT_STORE_SCHEMA:
        connection.execute(statement)
