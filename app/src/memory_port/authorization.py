"""Trusted local management commands and per-call connection authorization."""

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import secrets
from threading import RLock
import time

from ..library_scope import LibraryScope
from .storage import (
    PortConflict,
    PortDenied,
    canonical,
    database,
    initialize_control,
    initialize_store,
    state,
)


@dataclass(frozen=True)
class Grants:
    events: bool = False
    people: bool = False
    answers: bool = False
    resources: bool = False
    insights: bool = False
    basic_facts: bool = False
    patterns: str = "off"

    def __post_init__(self):
        if any(
            type(getattr(self, key)) is not bool
            for key in ("events", "people", "answers", "resources", "insights", "basic_facts")
        ) or self.patterns not in ("off", "summary", "with_related_events"):
            raise ValueError("Invalid memory grants")

    def as_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class ManagementContext:
    session: str
    authority: object


@dataclass(frozen=True)
class ConnectionContext:
    installation_id: str
    connection_id: str
    binding_id: str
    scope: LibraryScope


class AuthorizationService:
    def __init__(self, root: Path, *, clock=time.monotonic):
        self.path = Path(root) / "port-control.sqlite3"
        self.clock = clock
        self._authority = object()
        self._tokens = {}
        self._lock = RLock()
        with database(self.path) as connection:
            state(connection)

    @classmethod
    def initialize(cls, root: Path, **kwargs):
        initialize_control(Path(root))
        return cls(root, **kwargs)

    def management_context(self, session):
        """Only trusted local adapters call this after authenticating the UI."""
        if not session:
            raise PortDenied()
        return ManagementContext(session, self._authority)

    def _manager(self, context):
        if (
            not isinstance(context, ManagementContext)
            or context.authority is not self._authority
        ):
            raise PortDenied()

    def bind_store(self, context, scope):
        self._manager(context)
        if (
            not isinstance(scope, LibraryScope)
            or scope.store_id != scope.handle.store_id
            or not scope.user_id
        ):
            raise PortDenied()
        incarnation = initialize_store(scope.handle.database_path, store_handle=scope.handle)
        binding = secrets.token_urlsafe(24)
        with database(self.path, write=True) as connection:
            connection.execute(
                "INSERT INTO port_bindings VALUES(?,?,?,?,?,?)",
                (
                    binding,
                    scope.user_id,
                    scope.store_id,
                    str(scope.handle.database_path.resolve()),
                    (
                        str(scope.handle.manifest_path.resolve())
                        if scope.handle.manifest_path
                        else ""
                    ),
                    incarnation,
                ),
            )
        return binding

    def ensure_binding(self, context, scope):
        """Reuse the current store incarnation instead of accumulating bindings."""
        self._manager(context)
        if (
            not isinstance(scope, LibraryScope)
            or scope.store_id != scope.handle.store_id
            or not scope.user_id
        ):
            raise PortDenied()
        incarnation = initialize_store(scope.handle.database_path, store_handle=scope.handle)
        path = str(scope.handle.database_path.resolve())
        catalog = (
            str(scope.handle.manifest_path.resolve())
            if scope.handle.manifest_path
            else ""
        )
        with database(self.path, write=True) as connection:
            existing = connection.execute(
                "SELECT id FROM port_bindings WHERE user_id=? AND store_id=? AND path=? AND catalog=? AND incarnation=? ORDER BY rowid DESC LIMIT 1",
                (scope.user_id, scope.store_id, path, catalog, incarnation),
            ).fetchone()
            if existing:
                return existing["id"]
            binding = secrets.token_urlsafe(24)
            connection.execute(
                "INSERT INTO port_bindings VALUES(?,?,?,?,?,?)",
                (binding, scope.user_id, scope.store_id, path, catalog, incarnation),
            )
            return binding

    def preview_grant(
        self,
        context,
        binding,
        grants,
        *,
        sensitive=False,
        connection_id=None,
        expected_generation=0
    ):
        self._manager(context)
        if not isinstance(grants, Grants) or type(sensitive) is not bool:
            raise PortDenied()
        with database(self.path) as connection:
            current = state(connection)
            if not connection.execute(
                "SELECT 1 FROM port_bindings WHERE id=?", (binding,)
            ).fetchone():
                raise PortDenied()
        with self._lock:
            self._tokens = {
                key: value
                for key, value in self._tokens.items()
                if value["expires"] > self.clock()
            }
            if len(self._tokens) >= 1000:
                raise PortDenied("busy")
            token = secrets.token_urlsafe(32)
            self._tokens[token] = dict(
                session=context.session,
                binding=binding,
                grants=grants.as_dict(),
                sensitive=sensitive,
                connection_id=connection_id,
                expected_generation=expected_generation,
                policy=current["policy_version"],
                expires=self.clock() + 300,
            )
        return {
            "token": token,
            "grants": grants.as_dict(),
            "sensitive_allowed": sensitive,
            "expires_in": 300,
        }

    def _command(self, connection, command, payload, operation):
        if not command or len(command) > 200:
            raise PortDenied()
        fingerprint = hashlib.sha256(canonical(payload).encode()).hexdigest()
        saved = connection.execute(
            "SELECT * FROM port_commands WHERE id=?", (command,)
        ).fetchone()
        if saved:
            if saved["fingerprint"] != fingerprint:
                raise PortConflict()
            return json.loads(saved["result"])
        result = operation()
        connection.execute(
            "INSERT INTO port_commands VALUES(?,?,?)",
            (command, fingerprint, canonical(result)),
        )
        return result

    def commit_grant(self, context, token, command_id, *, expected_binding=None):
        self._manager(context)
        with self._lock, database(self.path, write=True) as connection:

            def commit():
                draft = self._tokens.get(token)
                if (
                    not draft
                    or draft["session"] != context.session
                    or draft["expires"] <= self.clock()
                    or draft["policy"] != state(connection)["policy_version"]
                    or (
                        expected_binding is not None
                        and draft["binding"] != expected_binding
                    )
                ):
                    raise PortDenied("confirmation_expired")
                identity = draft["connection_id"] or secrets.token_urlsafe(24)
                if draft["connection_id"]:
                    old = self._get(connection, identity)
                    if (
                        old["status"] == "revoked"
                        or old["binding_id"] != draft["binding"]
                    ):
                        raise PortDenied()
                    if old["generation"] != draft["expected_generation"]:
                        raise PortConflict()
                    connection.execute(
                        "UPDATE port_connections SET grants=?,sensitive=?,generation=generation+1 WHERE id=?",
                        (canonical(draft["grants"]), draft["sensitive"], identity),
                    )
                else:
                    if draft["expected_generation"] != 0:
                        raise PortConflict()
                    connection.execute(
                        "INSERT INTO port_connections VALUES(?,?,'stdio',?,?,'active',1,?)",
                        (
                            identity,
                            draft["binding"],
                            canonical(draft["grants"]),
                            draft["sensitive"],
                            secrets.token_hex(32),
                        ),
                    )
                return self._public(self._get(connection, identity))

            result = self._command(
                connection, command_id, ["consent", context.session, token], commit
            )
            self._tokens.pop(token, None)
            return result

    def require_connection_binding(self, context, connection_id, binding_id):
        self._manager(context)
        with database(self.path) as connection:
            current = self._get(connection, connection_id)
            if current["binding_id"] != binding_id:
                raise PortDenied()
            return self._public(current)

    @staticmethod
    def _get(connection, identity):
        row = connection.execute(
            "SELECT * FROM port_connections WHERE id=?", (identity,)
        ).fetchone()
        if row is None:
            raise PortDenied()
        return dict(row)

    @staticmethod
    def _public(row):
        grants = Grants(**json.loads(row["grants"])).as_dict()
        return {
            key: grants if key == "grants" else row[key]
            for key in (
                "id",
                "binding_id",
                "transport",
                "grants",
                "sensitive",
                "status",
                "generation",
            )
        }

    def set_connection_state(
        self, context, identity, status, expected_generation, command_id
    ):
        self._manager(context)
        if status not in ("active", "paused", "revoked"):
            raise PortDenied()
        with database(self.path, write=True) as connection:

            def change():
                old = self._get(connection, identity)
                if old["status"] == "revoked":
                    raise PortDenied()
                if old["generation"] != expected_generation:
                    raise PortConflict()
                if old["status"] != status:
                    connection.execute(
                        "UPDATE port_connections SET status=?,generation=generation+1 WHERE id=?",
                        (status, identity),
                    )
                return self._public(self._get(connection, identity))

            return self._command(
                connection,
                command_id,
                ["state", identity, status, expected_generation],
                change,
            )

    def connection_context(self, identity):
        from ..library_scope import StoreHandle

        with database(self.path) as connection:
            current = state(connection)
            row = self._get(connection, identity)
            binding = connection.execute(
                "SELECT * FROM port_bindings WHERE id=?", (row["binding_id"],)
            ).fetchone()
            handle = StoreHandle(
                binding["store_id"],
                Path(binding["path"]),
                Path(binding["catalog"]) if binding["catalog"] else None,
            )
            return ConnectionContext(
                current["installation_id"],
                identity,
                binding["id"],
                LibraryScope(binding["user_id"], binding["store_id"], handle),
            )

    def restrict_grant(
        self,
        context,
        identity,
        grants,
        expected_generation,
        command_id,
        *,
        sensitive=False
    ):
        self._manager(context)
        if not isinstance(grants, Grants) or type(sensitive) is not bool:
            raise PortDenied()
        with database(self.path, write=True) as connection:

            def change():
                old = self._get(connection, identity)
                previous = Grants(**json.loads(old["grants"]))
                modes = ("off", "summary", "with_related_events")
                expansion = any(
                    getattr(grants, name) and not getattr(previous, name)
                    for name in (
                        "events",
                        "people",
                        "answers",
                        "resources",
                        "insights",
                        "basic_facts",
                    )
                )
                expansion |= modes.index(grants.patterns) > modes.index(
                    previous.patterns
                )
                if (
                    expansion
                    or (sensitive and not old["sensitive"])
                    or old["status"] == "revoked"
                ):
                    raise PortDenied()
                if old["generation"] != expected_generation:
                    raise PortConflict()
                connection.execute(
                    "UPDATE port_connections SET grants=?,sensitive=?,generation=generation+1 WHERE id=?",
                    (canonical(grants.as_dict()), sensitive, identity),
                )
                return self._public(self._get(connection, identity))

            return self._command(
                connection,
                command_id,
                [
                    "restrict",
                    identity,
                    grants.as_dict(),
                    sensitive,
                    expected_generation,
                ],
                change,
            )

    def set_global_pause(self, context, paused, expected_generation, command_id):
        self._manager(context)
        if type(paused) is not bool:
            raise PortDenied()
        with database(self.path, write=True) as connection:

            def change():
                current = state(connection)
                if current["global_generation"] != expected_generation:
                    raise PortConflict()
                if bool(current["global_paused"]) != paused:
                    connection.execute(
                        "UPDATE port_state SET global_paused=?,global_generation=global_generation+1 WHERE singleton=1",
                        (paused,),
                    )
                updated = state(connection)
                return {
                    key: updated[key] for key in ("global_paused", "global_generation")
                }

            return self._command(
                connection,
                command_id,
                ["global_pause", paused, expected_generation],
                change,
            )

    def list_connections(self, context):
        self._manager(context)
        with database(self.path) as connection:
            return [
                self._public(dict(row))
                for row in connection.execute(
                    "SELECT * FROM port_connections ORDER BY rowid"
                )
            ]

    def management_snapshot(self, context):
        self._manager(context)
        with database(self.path) as connection:
            current = state(connection)
            rows = connection.execute(
                "SELECT c.*,b.user_id,b.store_id FROM port_connections c JOIN port_bindings b ON b.id=c.binding_id ORDER BY c.rowid"
            ).fetchall()
            return {
                "installation_id": current["installation_id"],
                "global_paused": bool(current["global_paused"]),
                "global_generation": current["global_generation"],
                "connections": [
                    {
                        **self._public(dict(row)),
                        "user_id": row["user_id"],
                        "store_id": row["store_id"],
                    }
                    for row in rows
                ],
            }

    def authorize(self, context, *, connection=None):
        if connection is None:
            with database(self.path) as owned:
                return self.authorize(context, connection=owned)
        current = state(connection)
        row = self._get(connection, context.connection_id)
        if (
            current["global_paused"]
            or row["status"] != "active"
            or current["installation_id"] != context.installation_id
            or row["binding_id"] != context.binding_id
        ):
            raise PortDenied()
        binding = connection.execute(
            "SELECT * FROM port_bindings WHERE id=?", (context.binding_id,)
        ).fetchone()
        if binding is None or (
            binding["user_id"],
            binding["store_id"],
            binding["path"],
        ) != (
            context.scope.user_id,
            context.scope.store_id,
            str(context.scope.handle.database_path.resolve()),
        ):
            raise PortDenied()
        if binding["catalog"]:
            try:
                catalog_path = Path(binding["catalog"])
                from ..safe01_migration import Safe01ServiceGate
                from ..people01_migration import People01ServiceGate
                from ..source02_migration import Source02ServiceGate

                if any(
                    gate(catalog_path).blocks_writes()
                    for gate in (
                        Safe01ServiceGate,
                        People01ServiceGate,
                        Source02ServiceGate,
                    )
                ):
                    raise PortDenied("migration_required")
                catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
                matching = [
                    item
                    for item in catalog["versions"]
                    if item.get("id") == binding["store_id"]
                ]
                if len(matching) != 1 or (
                    catalog_path.parent / matching[0]["database_path"]
                ).resolve() != Path(binding["path"]):
                    raise PortDenied()
            except (OSError, ValueError, KeyError, TypeError):
                raise PortDenied() from None
        with database(Path(binding["path"])) as business:
            actual = business.execute(
                "SELECT * FROM port_store_identity WHERE singleton=1"
            ).fetchone()
            if (
                actual is None
                or actual["incarnation"] != binding["incarnation"]
                or actual["original_path"] != binding["path"]
            ):
                raise PortDenied()
        return {
            **self._public(row),
            "salt": row["salt"],
            "global_generation": current["global_generation"],
            "policy_version": current["policy_version"],
        }

    def reset_installation(self, context):
        """Explicit recovery action before using a restored control backup."""
        self._manager(context)
        with database(self.path, write=True) as connection:
            connection.execute(
                "UPDATE port_state SET installation_id=?,global_paused=1,global_generation=global_generation+1 WHERE singleton=1",
                (secrets.token_hex(24),),
            )
            connection.execute(
                "UPDATE port_connections SET status='revoked',generation=generation+1"
            )
        with self._lock:
            self._tokens.clear()
