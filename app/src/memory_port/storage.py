"""Explicit Port initialization and fail-closed SQLite access."""

from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
from uuid import uuid4


class PortDenied(RuntimeError):
    """Safe public failure; never includes paths, memory or credentials."""

    def __init__(self, code="no_longer_available"):
        self.code = code
        super().__init__(code)


class PortConflict(PortDenied):
    def __init__(self):
        super().__init__("generation_conflict")


def port_error_message(code: str) -> str:
    if code == "migration_required":
        return "记忆库升级或版本校验未完成，请重启 PsyMemory 工作台后重试。"
    if code == "control_unavailable":
        return "Memory Port 控制服务暂时不可用，请稍后重试。"
    if code == "busy":
        return "记忆服务正忙，请稍后重试。"
    if code == "invalid_store":
        return "当前连接绑定的记忆库已变化，请重新选择记忆库。"
    return "当前连接不能读取这项内容，请在设置中检查记忆读取权限。"


def port_error_http_status(code: str) -> int:
    if code in {"control_unavailable", "migration_required", "busy"}:
        return 503
    if code.startswith("invalid_"):
        return 400
    return 403


def canonical(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


@contextmanager
def database(path: Path, *, write=False, migration=False, store_handle=None):
    connection = None
    try:
        if store_handle is not None and store_handle.database_path.resolve() != path.resolve():
            raise PortDenied("invalid_store")
        connection = sqlite3.connect(
            path.resolve().as_uri() + "?mode=rw", uri=True, timeout=1
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if write and connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='safe01_write_fence'").fetchone():
            from ..library_scope import StoreHandle
            from ..safe01_migration import Safe01ServiceGate, register_store_handle_writer
            gate = (
                Safe01ServiceGate(store_handle.manifest_path)
                if store_handle is not None and store_handle.manifest_path is not None
                else Safe01ServiceGate.from_database(path)
            )
            if not migration and gate.blocks_writes():
                raise PortDenied("migration_required")
            row = connection.execute("SELECT store_id FROM safe01_write_fence WHERE id=1").fetchone()
            handle = store_handle or (StoreHandle(str(row[0]), path) if row is not None else None)
            if handle is None or not register_store_handle_writer(connection, handle):
                raise PortDenied("migration_required")
        yield connection
        connection.commit()
    except (sqlite3.Error, OSError):
        raise PortDenied("control_unavailable") from None
    finally:
        if connection is not None:
            connection.close()


def initialize_control(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    path = root / "port-control.sqlite3"
    # Explicit initialization only. Never recreate a missing control DB on read.
    if not path.exists():
        with closing(sqlite3.connect(path)) as connection:
            connection.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE port_state (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    schema_version INTEGER NOT NULL, installation_id TEXT NOT NULL,
                    global_paused INTEGER NOT NULL DEFAULT 0,
                    global_generation INTEGER NOT NULL DEFAULT 1,
                    policy_version TEXT NOT NULL);
                CREATE TABLE port_bindings (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, store_id TEXT NOT NULL,
                    path TEXT NOT NULL, catalog TEXT NOT NULL, incarnation TEXT NOT NULL);
                CREATE TABLE port_connections (
                    id TEXT PRIMARY KEY, binding_id TEXT NOT NULL REFERENCES port_bindings(id),
                    transport TEXT NOT NULL, grants TEXT NOT NULL, sensitive INTEGER NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('active','paused','revoked')),
                    generation INTEGER NOT NULL, salt TEXT NOT NULL);
                CREATE TABLE port_commands (
                    id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT NOT NULL);
                CREATE TABLE port_sessions (
                    id TEXT PRIMARY KEY, started REAL NOT NULL, closed REAL,
                    process_id INTEGER NOT NULL, process_stamp TEXT,
                    incomplete INTEGER NOT NULL DEFAULT 0, gap_started REAL, gap_ended REAL);
            """)
            connection.execute(
                "INSERT INTO port_state VALUES(1,1,?,0,1,'port-v1')", (str(uuid4()),)
            )
            connection.commit()
    with database(path) as connection:
        state(connection)


def state(connection):
    row = connection.execute("SELECT * FROM port_state WHERE singleton=1").fetchone()
    if row is None or row["schema_version"] != 1:
        raise PortDenied("migration_required")
    return dict(row)


from ..port_schema import PORT_STORE_TABLES, ensure_store_schema


def initialize_store(path: Path, *, store_handle=None):
    with database(path, write=True, store_handle=store_handle) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "safe01_write_fence" in tables and not PORT_STORE_TABLES <= tables:
            raise PortDenied("migration_required")
        ensure_store_schema(connection)
        connection.execute(
            "INSERT OR IGNORE INTO port_store_identity VALUES(1,?,?)",
            (str(uuid4()), str(path.resolve())),
        )
        row = connection.execute(
            "SELECT * FROM port_store_identity WHERE singleton=1"
        ).fetchone()
        if row["original_path"] != str(path.resolve()):
            # A copied file is a new library instance, never an old authorization.
            connection.execute(
                "UPDATE port_store_identity SET incarnation=?,original_path=? WHERE singleton=1",
                (str(uuid4()), str(path.resolve())),
            )
        return connection.execute(
            "SELECT incarnation FROM port_store_identity WHERE singleton=1"
        ).fetchone()[0]


def renew_copied_store(path: Path, final_path: Path):
    """Called on isolated copy/restore staging files, before publication."""
    with database(path, write=True, migration=True) as connection:
        if connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='port_store_identity'"
        ).fetchone():
            connection.execute(
                "UPDATE port_store_identity SET incarnation=?,original_path=? WHERE singleton=1",
                (str(uuid4()), str(final_path.resolve())),
            )
            connection.execute("DELETE FROM port_review_snapshots")
