"""Trusted workbench management facade for Personal Memory Port."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from threading import RLock
import time

from ..library_scope import LibraryScope
from .authorization import AuthorizationService, Grants, ManagementContext
from .evidence import create_review_snapshot
from .operations import OperationsLog
from .storage import PortDenied, database

PLATFORMS = {"chatgpt", "deepseek_harness", "codex", "custom"}


@dataclass(frozen=True)
class ConnectionDraft:
    name: str
    platform: str


class PortManagementService:
    """Keep HTTP handlers thin and avoid exposing authorization internals."""

    def __init__(self, root: Path, *, clock=time.time):
        self.authorization = AuthorizationService.initialize(Path(root))
        self.operations = OperationsLog(self.authorization, clock=clock)
        self.clock = clock
        self._drafts: dict[str, ConnectionDraft] = {}
        self._recall_services = {}
        self._lock = RLock()
        with database(self.authorization.path, write=True) as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS port_connection_metadata (
                    connection_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    FOREIGN KEY(connection_id) REFERENCES port_connections(id)
                )""")

    def context(self, session: str) -> ManagementContext:
        return self.authorization.management_context(session)

    @staticmethod
    def grants(value) -> Grants:
        if not isinstance(value, dict):
            raise PortDenied("invalid_grants")
        try:
            return Grants(
                events=value.get("events", False),
                people=value.get("people", False),
                answers=value.get("answers", False),
                resources=value.get("resources", False),
                insights=value.get("insights", False),
                basic_facts=value.get("basic_facts", False),
                patterns=value.get("patterns", "off"),
            )
        except (TypeError, ValueError):
            raise PortDenied("invalid_grants") from None

    @staticmethod
    def _identity(name, platform):
        normalized_name = str(name or "").strip()
        normalized_platform = str(platform or "").strip().lower()
        if not normalized_name or len(normalized_name) > 80:
            raise PortDenied("invalid_name")
        if normalized_platform not in PLATFORMS:
            raise PortDenied("invalid_platform")
        return ConnectionDraft(normalized_name, normalized_platform)

    @staticmethod
    def _generation(value):
        if type(value) is not int or value < 0:
            raise PortDenied("invalid_generation")
        return value

    def _connection(self, context, scope, connection_id):
        binding = self.authorization.ensure_binding(context, scope)
        return self.authorization.require_connection_binding(
            context, connection_id, binding
        )

    def snapshot(self, context: ManagementContext, scope: LibraryScope):
        binding = self.authorization.ensure_binding(context, scope)
        current = self.authorization.management_snapshot(context)
        with database(self.authorization.path) as connection:
            metadata = {
                row["connection_id"]: dict(row)
                for row in connection.execute("SELECT * FROM port_connection_metadata")
            }
        items = []
        for item in current["connections"]:
            if item["binding_id"] != binding:
                continue
            saved = metadata.get(item["id"], {})
            latest_test = self.operations.latest(item["id"], "connection_test")
            items.append(
                {
                    **item,
                    "name": saved.get("name") or "本地 AI 连接",
                    "platform": saved.get("platform") or "custom",
                    "connection_method": "local_secure_channel",
                    "technical_transport": item["transport"],
                    "last_diagnostic": (
                        {
                            "status": (
                                "passed"
                                if latest_test["status"] == "completed"
                                else "failed"
                            ),
                            "reason": (
                                None
                                if latest_test["status"] == "completed"
                                else latest_test["reason"]
                            ),
                            "duration_ms": latest_test["duration_ms"],
                            "tested_at": latest_test["time"],
                        }
                        if latest_test
                        else None
                    ),
                }
            )
        coverage = self.operations.coverage()
        return {
            "installation_id": current["installation_id"],
            "service_status": "running",
            "global_paused": current["global_paused"],
            "global_generation": current["global_generation"],
            "connection_count": len(items),
            "active_connection_count": sum(
                item["status"] == "active" for item in items
            ),
            "connections": items,
            "logs_incomplete": coverage["incomplete"],
            "log_gaps": coverage["gaps"],
        }

    def preview_grant(
        self,
        context,
        scope: LibraryScope,
        *,
        grants,
        sensitive=False,
        name=None,
        platform=None,
        connection_id=None,
        expected_generation=0,
    ):
        binding = self.authorization.ensure_binding(context, scope)
        preview = self.authorization.preview_grant(
            context,
            binding,
            self.grants(grants),
            sensitive=sensitive,
            connection_id=connection_id,
            expected_generation=self._generation(expected_generation),
        )
        if connection_id is None:
            draft = self._identity(name, platform)
            with self._lock:
                self._drafts[preview["token"]] = draft
        return preview

    def commit_grant(self, context, scope, token, command_id):
        binding = self.authorization.ensure_binding(context, scope)
        result = self.authorization.commit_grant(
            context, token, command_id, expected_binding=binding
        )
        with self._lock:
            draft = self._drafts.get(token)
        if draft is not None:
            with database(self.authorization.path, write=True) as connection:
                connection.execute(
                    "INSERT OR REPLACE INTO port_connection_metadata VALUES(?,?,?,?)",
                    (result["id"], draft.name, draft.platform, self.clock()),
                )
            with self._lock:
                self._drafts.pop(token, None)
        return result

    def restrict(self, context, scope, connection_id, grants, generation, command_id):
        self._connection(context, scope, connection_id)
        return self.authorization.restrict_grant(
            context,
            connection_id,
            self.grants(grants),
            self._generation(generation),
            command_id,
        )

    def set_state(self, context, scope, connection_id, status, generation, command_id):
        self._connection(context, scope, connection_id)
        return self.authorization.set_connection_state(
            context, connection_id, status, self._generation(generation), command_id
        )

    def set_global_pause(self, context, paused, generation, command_id):
        return self.authorization.set_global_pause(
            context, paused, self._generation(generation), command_id
        )

    def diagnose(self, context, scope, connection_id):
        self._connection(context, scope, connection_id)
        started = time.perf_counter()
        status = "completed"
        reason = "none"
        error = None
        generation = 0
        try:
            connection_context = self.authorization.connection_context(connection_id)
            authorized = self.authorization.authorize(connection_context)
            generation = int(authorized["generation"])
        except PortDenied as exc:
            status = "failed"
            reason = "unavailable"
            error = exc.code
        duration_ms = max(0, round((time.perf_counter() - started) * 1000))
        logged = self.operations.record(
            connection_id,
            "connection_test",
            status,
            duration_ms=duration_ms,
            reason=reason,
            generation=generation,
        )
        return {
            "status": "passed" if status == "completed" else "failed",
            "reason": error,
            "duration_ms": duration_ms,
            "tested_at": self.clock(),
            "logging_degraded": not logged,
            "scope": "synthetic_local_probe",
        }

    def logs(self, context, scope, *, connection_id, cursor=None, limit=30):
        self._connection(context, scope, connection_id)
        return self.operations.list(
            connection_id=connection_id, cursor=cursor, limit=limit
        )

    @staticmethod
    def review_snapshot(application, user_id, insight_id, *, store_handle=None):
        repository = getattr(application, "repository", None)
        if repository is None:
            raise PortDenied("unavailable")
        return create_review_snapshot(repository, user_id, insight_id, store_handle=store_handle)

    def recall(self, context, scope, connection_id, *, query="", focus="auto", evidence_ref=None,
               retrieval_mode="auto", max_hops=2, time_from=None, time_to=None, limit=5):
        """Keep evidence handles alive between native host tool invocations."""
        self._connection(context, scope, connection_id)
        from .recall import RecallService
        with self._lock:
            service = self._recall_services.get(connection_id)
            if service is None:
                service = RecallService(self.authorization, self.authorization.connection_context(connection_id))
                self._recall_services[connection_id] = service
        return service.get_evidence(evidence_ref) if evidence_ref else service.search(
            query, focus=focus, retrieval_mode=retrieval_mode, max_hops=max_hops,
            time_from=time_from, time_to=time_to, limit=limit,
        )

    def close(self):
        with self._lock:
            for service in self._recall_services.values():
                service.close()
            self._recall_services.clear()
        self.operations.close()
