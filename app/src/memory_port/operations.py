"""Best-effort body-free operation records, separate from permission storage."""

from contextlib import closing
import os
from pathlib import Path
import secrets
import sqlite3
import time

from .storage import PortDenied, database, state

ACTIONS = {"memory_search", "memory_get_evidence", "connection_test"}
STATUSES = {"started", "completed", "failed", "cancelled"}
REASONS = {"none", "unavailable", "timeout", "cancelled", "logging_degraded"}


def _process_stamp(pid):
    """Creation identity avoids confusing a reused PID with the old session."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [
            ctypes.POINTER(wintypes.FILETIME)
        ] * 4
        kernel.GetProcessTimes.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            if kernel.GetProcessTimes(
                handle, *(ctypes.byref(value) for value in times)
            ):
                return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
        finally:
            kernel.CloseHandle(handle)
    else:
        try:
            # Linux proc starttime is relative to boot; include boot identity.
            stat = Path(f"/proc/{pid}/stat").read_text()
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            return boot + ":" + stat.rsplit(")", 1)[1].split()[19]
        except (OSError, IndexError):
            return None
    return None


class OperationsLog:
    def __init__(self, authorization, *, clock=time.time):
        self.control = authorization.path
        self.path = self.control.with_name("port-operations.sqlite3")
        self.clock = clock
        self.session = secrets.token_urlsafe(24)
        with database(self.control, write=True) as connection:
            state(connection)
            connection.execute(
                "INSERT INTO port_sessions(id,started,process_id,process_stamp) VALUES(?,?,?,?)",
                (self.session, self.clock(), os.getpid(), _process_stamp(os.getpid())),
            )
        try:
            with closing(sqlite3.connect(self.path, timeout=0.05)) as connection:
                if connection.execute("PRAGMA user_version").fetchone()[0] not in (
                    0,
                    1,
                ):
                    raise sqlite3.DatabaseError("unsupported schema")
                connection.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS port_operations (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL NOT NULL,
                        session_id TEXT NOT NULL, connection_id TEXT NOT NULL,
                        action TEXT NOT NULL, status TEXT NOT NULL, request_id TEXT NOT NULL,
                        duration_ms INTEGER NOT NULL, returned_count INTEGER NOT NULL,
                        reason TEXT NOT NULL, generation INTEGER NOT NULL,
                        policy_version TEXT NOT NULL);
                    CREATE INDEX IF NOT EXISTS port_operations_time ON port_operations(time,id);
                    PRAGMA user_version=1;
                    COMMIT;
                """)
        except (sqlite3.Error, OSError):
            self._gap()

    def _gap(self):
        with database(self.control, write=True) as connection:
            state(connection)
            connection.execute(
                "UPDATE port_sessions SET incomplete=1,gap_started=coalesce(gap_started,?),gap_ended=NULL WHERE id=?",
                (self.clock(), self.session),
            )

    def record(
        self,
        connection_id,
        action,
        status,
        *,
        request_id=None,
        duration_ms=0,
        returned_count=0,
        reason="none",
        generation=0,
    ):
        if action not in ACTIONS or status not in STATUSES or reason not in REASONS:
            raise ValueError("Unsupported operation metadata")
        if not isinstance(connection_id, str) or len(connection_id) > 128:
            raise ValueError("Invalid connection identifier")
        with database(self.control) as connection:
            current = state(connection)
        try:
            with closing(
                sqlite3.connect(
                    self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=0.05
                )
            ) as connection:
                if connection.execute("PRAGMA user_version").fetchone()[0] != 1:
                    raise sqlite3.DatabaseError("unsupported schema")
                connection.execute(
                    "INSERT INTO port_operations(time,session_id,connection_id,action,status,request_id,duration_ms,returned_count,reason,generation,policy_version) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        self.clock(),
                        self.session,
                        connection_id,
                        action,
                        status,
                        request_id or secrets.token_urlsafe(16),
                        max(0, int(duration_ms)),
                        max(0, min(5, int(returned_count))),
                        reason,
                        generation,
                        current["policy_version"],
                    ),
                )
                connection.execute(
                    "DELETE FROM port_operations WHERE time<? OR id NOT IN (SELECT id FROM port_operations ORDER BY time DESC,id DESC LIMIT 10000)",
                    (self.clock() - 30 * 86400,),
                )
                connection.commit()
        except (sqlite3.Error, OSError):
            self._gap()
            return False
        with database(self.control, write=True) as connection:
            connection.execute(
                "UPDATE port_sessions SET gap_ended=coalesce(gap_ended,?) WHERE id=? AND incomplete=1",
                (self.clock(), self.session),
            )
        return True

    def list(self, *, connection_id=None, cursor=None, limit=30):
        limit = max(1, min(100, int(limit)))
        clauses = []
        parameters = []
        if connection_id is not None:
            clauses.append("connection_id=?")
            parameters.append(connection_id)
        if cursor is not None:
            if not isinstance(cursor, (list, tuple)) or len(cursor) != 2:
                raise ValueError("Invalid operation cursor")
            clauses.append("(time,id)<(?,?)")
            parameters.extend((float(cursor[0]), int(cursor[1])))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        try:
            with closing(
                sqlite3.connect(
                    self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.05
                )
            ) as connection:
                connection.row_factory = sqlite3.Row
                rows = connection.execute(
                    "SELECT * FROM port_operations"
                    + where
                    + " ORDER BY time DESC,id DESC LIMIT ?",
                    [*parameters, limit + 1],
                ).fetchall()
                items = [dict(row) for row in rows[:limit]]
        except (sqlite3.Error, OSError):
            self._gap()
            return {"items": [], "next_cursor": None, "incomplete": True}
        cursor = [items[-1]["time"], items[-1]["id"]] if len(rows) > limit else None
        return {"items": items, "next_cursor": cursor, **self.coverage()}

    def latest(self, connection_id, action):
        if action not in ACTIONS:
            raise ValueError("Unsupported operation action")
        try:
            with closing(
                sqlite3.connect(
                    self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.05
                )
            ) as connection:
                connection.row_factory = sqlite3.Row
                row = connection.execute(
                    "SELECT * FROM port_operations WHERE connection_id=? AND action=? ORDER BY time DESC,id DESC LIMIT 1",
                    (connection_id, action),
                ).fetchone()
                return dict(row) if row is not None else None
        except (sqlite3.Error, OSError):
            self._gap()
            return None

    def coverage(self):
        with database(self.control) as connection:
            state(connection)
            rows = [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM port_sessions WHERE incomplete=1 OR (closed IS NULL AND id<>?)",
                    (self.session,),
                )
            ]
        gaps = [
            row
            for row in rows
            if row["incomplete"]
            or not row["process_stamp"]
            or _process_stamp(row["process_id"]) != row["process_stamp"]
        ]
        safe_gaps = [
            {
                key: row[key]
                for key in ("id", "started", "closed", "gap_started", "gap_ended")
            }
            for row in gaps
        ]
        return {"incomplete": bool(gaps), "gaps": safe_gaps}

    def clear(self):
        try:
            with closing(
                sqlite3.connect(
                    self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=0.05
                )
            ) as connection:
                connection.execute("DELETE FROM port_operations")
                connection.commit()
        except (sqlite3.Error, OSError):
            self._gap()

    def close(self):
        with database(self.control, write=True) as connection:
            connection.execute(
                "UPDATE port_sessions SET closed=? WHERE id=?",
                (self.clock(), self.session),
            )
