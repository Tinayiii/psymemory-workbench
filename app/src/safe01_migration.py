"""SAFE01 migration, write-fence, backup, and service-gate primitives.

The migration is deliberately separate from extraction behavior.  It prepares
every SQLite store for the later Operation/claim work without inventing an
implicit transaction across multiple database files.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import Condition, RLock
from typing import Any, Callable, Iterator
from uuid import uuid4

from .library_scope import StoreHandle
from .dsh_schema import DSH_WRITE_TABLES, database_has_dsh_schema, ensure_dsh_schema
from .safe02_schema import database_has_safe02_schema, ensure_safe02_schema
from .update01_state import (
    database_has_update01_schema,
    ensure_update01_schema,
    record_update01_backfill,
    rebind_update01_store_id,
    update01_backfill_completed,
)
from .update02_state import database_has_update02_schema, ensure_update02_schema, rebind_update02_store_id


SAFE01_SCHEMA_VERSION = "safe01-v1"
SAFE01_MIGRATION_VERSION = 1
SAFE01_SQLITE_USER_VERSION = 1001
SAFE01_STATE_VERSION = 1
_UPDATE01_BACKUP_DIRECTORY = "update01-state-ledger-v1"

_CATALOG_VERSION = 1
_REQUIRED_LEGACY_TABLES = frozenset(
    {"memories", "graph_edges", "extraction_drafts"}
)
_SAFE01_METADATA_TABLES = frozenset(
    {"safe01_write_fence", "safe01_migration_history"}
)
_SAFE01_REQUIRED_TABLES = frozenset(
    {
        "extraction_operations",
        "source_archive_claims",
        "safe01_write_fence",
        "safe01_migration_history",
    }
)
_SAFE01_TRIGGER_PREFIXES = (
    "safe01_write_fence_",
    "safe01_business_write_",
)
_SAFE01_REQUIRED_COLUMNS = {
    "extraction_operations": frozenset(
        {
            "id",
            "user_id",
            "store_id",
            "status",
            "claim_token",
            "input_json",
            "progress_json",
            "created_at",
            "updated_at",
        }
    ),
    "source_archive_claims": frozenset(
        {
            "user_id",
            "source_archive_id",
            "operation_id",
            "source_revision",
            "claim_token",
            "lease_expires_at",
            "created_at",
            "updated_at",
        }
    ),
    "safe01_write_fence": frozenset(
        {
            "id",
            "store_id",
            "schema_version",
            "migration_version",
            "fence_installed",
            "fence_fingerprint",
            "business_write_count",
            "installed_at",
            "last_verified_at",
            "last_business_write_at",
        }
    ),
    "safe01_migration_history": frozenset(
        {
            "migration_version",
            "store_id",
            "schema_version",
            "fence_fingerprint",
            "applied_at",
        }
    ),
}
_SAFE01_REQUIRED_INDEXES = {
    "extraction_operations": frozenset(
        {
            "idx_extraction_operations_user_status",
            "idx_extraction_operations_store_updated",
        }
    ),
    "source_archive_claims": frozenset(
        {
            "idx_source_archive_claims_operation",
            "idx_source_archive_claims_lease",
        }
    ),
}
_SAFE01_REQUIRED_INDEX_COLUMNS = {
    "extraction_operations": {
        "idx_extraction_operations_user_status": (
            ("user_id", False),
            ("status", False),
            ("updated_at", True),
        ),
        "idx_extraction_operations_store_updated": (
            ("store_id", False),
            ("updated_at", True),
        ),
    },
    "source_archive_claims": {
        "idx_source_archive_claims_operation": (
            ("operation_id", False),
            ("updated_at", True),
        ),
        "idx_source_archive_claims_lease": (("lease_expires_at", False),),
    },
}
_LEGACY_REQUIRED_COLUMNS = {
    "memories": frozenset(
        {
            "id",
            "user_id",
            "memory_type",
            "sensitivity",
            "status",
            "content_json",
            "created_at",
            "updated_at",
        }
    ),
    "graph_edges": frozenset(
        {
            "id",
            "user_id",
            "source_id",
            "target_id",
            "edge_type",
            "status",
            "confidence",
            "properties_json",
            "created_at",
            "updated_at",
        }
    ),
    "extraction_drafts": frozenset(
        {
            "id",
            "user_id",
            "source_event_ids_json",
            "status",
            "content_json",
            "created_at",
            "updated_at",
        }
    ),
    "source_archive_identities": frozenset(
        {
            "user_id",
            "archive_identity",
            "normalized_text",
            "memory_id",
            "created_at",
            "updated_at",
        }
    ),
}


class Safe01MigrationError(RuntimeError):
    """The SAFE01 migration cannot safely continue."""


class Safe01MigrationPreconditionError(Safe01MigrationError):
    """A required write freeze or backup precondition was not met."""


class Safe01ServiceBlockedError(Safe01MigrationError):
    """The service must remain fail-closed while SAFE01 is incomplete."""


def _safe01_manifest_state(payload: dict[str, Any]) -> str:
    schema_version = payload.get("safe01_schema_version")
    migration_version = payload.get("safe01_migration_version")
    if schema_version is None and migration_version is None:
        return "not_installed"
    if (
        schema_version == SAFE01_SCHEMA_VERSION
        and migration_version == SAFE01_MIGRATION_VERSION
    ):
        return "installed"
    raise Safe01MigrationError("版本清单中的SAFE01状态不完整或不受支持")


class _Safe01WriteBarrier:
    """Drain in-process writes before a migration starts."""

    def __init__(self) -> None:
        self._condition = Condition(RLock())
        self._active_writes = 0
        self._freezing = False

    @contextmanager
    def admit(self) -> Iterator[None]:
        with self._condition:
            if self._freezing:
                raise Safe01ServiceBlockedError(
                    "SAFE01写入冻结正在进行，服务暂时关闭写入"
                )
            self._active_writes += 1
        try:
            yield
        finally:
            with self._condition:
                self._active_writes -= 1
                self._condition.notify_all()

    @contextmanager
    def freeze(self) -> Iterator[None]:
        with self._condition:
            self._freezing = True
            while self._active_writes:
                self._condition.wait()
        try:
            yield
        finally:
            with self._condition:
                self._freezing = False
                self._condition.notify_all()


_BARRIER_REGISTRY_LOCK = RLock()
_BARRIER_REGISTRY: dict[Path, _Safe01WriteBarrier] = {}


def _write_barrier_for(manifest_path: Path) -> _Safe01WriteBarrier:
    with _BARRIER_REGISTRY_LOCK:
        barrier = _BARRIER_REGISTRY.get(manifest_path)
        if barrier is None:
            barrier = _Safe01WriteBarrier()
            _BARRIER_REGISTRY[manifest_path] = barrier
        return barrier


@dataclass(frozen=True, slots=True)
class _ManifestVersion:
    version_id: str
    name: str
    database_path: Path
    created_at: str


@dataclass(frozen=True, slots=True)
class Safe01StoreReport:
    version_id: str
    name: str
    database_path: Path
    table_names: tuple[str, ...]
    memory_count: int
    edge_count: int
    draft_count: int
    source_archive_count: int
    integrity_check: str
    source_integrity: str
    sqlite_user_version: int
    fence_status: str
    business_write_count: int
    schema_errors: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "version_id": self.version_id,
            "name": self.name,
            "database_path": str(self.database_path),
            "table_names": list(self.table_names),
            "table_count": len(self.table_names),
            "memory_count": self.memory_count,
            "edge_count": self.edge_count,
            "draft_count": self.draft_count,
            "source_archive_count": self.source_archive_count,
            "integrity_check": self.integrity_check,
            "source_integrity": self.source_integrity,
            "sqlite_user_version": self.sqlite_user_version,
            "fence_status": self.fence_status,
            "business_write_count": self.business_write_count,
            "schema_errors": list(self.schema_errors),
        }


@dataclass(frozen=True, slots=True)
class Safe01DryRunReport:
    manifest_path: Path
    active_version_id: str
    stores: tuple[Safe01StoreReport, ...]
    errors: tuple[str, ...] = ()
    manifest_migration_version: int | None = None

    @property
    def ok(self) -> bool:
        return not self.errors and bool(self.stores)

    def require_valid(
        self,
        *,
        allow_repairable_fence: bool = False,
    ) -> "Safe01DryRunReport":
        errors = self.errors
        if allow_repairable_fence:
            errors = tuple(
                error
                for error in errors
                if "SAFE01写保护状态异常" not in error
                and "SAFE01表结构不完整" not in error
            )
        if errors or not self.stores:
            details = "；".join(errors) or "版本清单没有可迁移的记忆库"
            raise Safe01MigrationError(f"SAFE01 dry-run 未通过：{details}")
        return self

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "manifest_path": str(self.manifest_path),
            "active_version_id": self.active_version_id,
            "manifest_migration_version": self.manifest_migration_version,
            "stores": [store.to_dict() for store in self.stores],
            "errors": list(self.errors),
        }


@dataclass(frozen=True, slots=True)
class Safe01Backup:
    root: Path
    manifest_path: Path
    metadata_path: Path
    database_paths: tuple[Path, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": str(self.root),
            "manifest_path": str(self.manifest_path),
            "metadata_path": str(self.metadata_path),
            "database_paths": [str(path) for path in self.database_paths],
        }


@dataclass(frozen=True, slots=True)
class Safe01MigrationResult:
    status: str
    report: Safe01DryRunReport
    backup: Safe01Backup


@dataclass(frozen=True, slots=True)
class Safe01CopyResult:
    version_id: str
    name: str
    database_path: Path
    memory_count: int
    edge_count: int


class Safe01ServiceGate:
    """Read a small sidecar state file before each potentially mutating call."""

    def __init__(self, manifest_path: str | Path) -> None:
        self.manifest_path = Path(manifest_path).expanduser().resolve()
        self.state_path = self.manifest_path.with_name(
            f"{self.manifest_path.stem}.safe01.json"
        )
        self.freeze_path = self.manifest_path.with_name(
            f".{self.manifest_path.name}.safe01.freeze"
        )
        self._write_barrier = _write_barrier_for(self.manifest_path)

    @classmethod
    def from_database(cls, database_path: str | Path) -> "Safe01ServiceGate":
        database = Path(database_path).expanduser().resolve()
        manifest = database.with_name(f"{database.stem}.versions.json")
        return cls(manifest)

    def state(self) -> dict[str, Any] | None:
        if not self.state_path.exists():
            return None
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return {"status": "invalid", "error": "SAFE01状态文件无法读取"}
        return payload if isinstance(payload, dict) else {"status": "invalid"}

    def blocks_writes(self) -> bool:
        if self.freeze_path.exists():
            return True
        payload = self.state()
        if payload is None:
            return self._manifest_state() not in {"missing", "not_installed"}
        status = payload.get("status")
        if status != "ready":
            return True
        return not self._ready_state_matches(payload)

    def is_ready(self) -> bool:
        payload = self.state()
        return (
            payload is not None
            and payload.get("status") == "ready"
            and self._ready_state_matches(payload)
        )

    def _manifest_state(self) -> str:
        if not self.manifest_path.exists():
            return "missing"
        try:
            payload = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return "invalid"
            safe01_state = _safe01_manifest_state(payload)
            database_path = _manifest_default_database_path(
                payload,
                self.manifest_path.parent,
            )
            migrator = Safe01Migrator(
                database_path,
                manifest_path=self.manifest_path,
            )
            _, versions, _ = migrator._load_manifest()
        except (OSError, TypeError, ValueError, Safe01MigrationError):
            return "invalid"
        if not versions:
            return "invalid"
        store_states: list[str] = []
        for version in versions:
            try:
                fence_status, table_names, schema_errors = _inspect_store_readiness(
                    version
                )
            except (OSError, sqlite3.Error, ValueError):
                return "invalid"
            if schema_errors or not _REQUIRED_LEGACY_TABLES <= set(table_names):
                return "invalid"
            if safe01_state == "installed" and not _SAFE01_REQUIRED_TABLES <= set(
                table_names
            ):
                return "invalid"
            store_states.append(fence_status)
        states = set(store_states)
        if len(states) != 1:
            return "invalid"
        if safe01_state == "installed" and states == {"installed"}:
            return "installed"
        if safe01_state == "not_installed" and states == {"not_installed"}:
            return "not_installed"
        return "invalid"

    def _ready_state_matches(self, payload: dict[str, Any]) -> bool:
        if (
            type(payload.get("version")) is not int
            or payload.get("version") != SAFE01_STATE_VERSION
            or payload.get("migration_version") != SAFE01_MIGRATION_VERSION
            or payload.get("schema_version") != SAFE01_SCHEMA_VERSION
            or not isinstance(payload.get("active_version_id"), str)
            or not payload["active_version_id"].strip()
            or not isinstance(payload.get("backup_root"), str)
            or not payload["backup_root"].strip()
        ):
            return False
        return self._manifest_state() == "installed"

    def assert_writable(self) -> None:
        if not self.blocks_writes():
            return
        payload = self.state() or {}
        status = str(payload.get("status") or "upgrading")
        if status == "failed":
            raise Safe01ServiceBlockedError(
                "SAFE01升级未完成，服务已关闭写入和切换；请修复失败记忆库后重新执行升级"
            )
        raise Safe01ServiceBlockedError(
            "SAFE01升级或写入冻结正在进行，服务暂时关闭写入和切换"
        )

    @contextmanager
    def admit_write(self) -> Iterator[None]:
        with self._write_barrier.admit():
            yield

    @contextmanager
    def freeze_barrier(self) -> Iterator[None]:
        with self._write_barrier.freeze():
            yield


def register_store_handle_writer(
    connection: sqlite3.Connection,
    handle: StoreHandle,
) -> bool:
    """Register the only write-fence function accepted by a scoped store.

    A pre-SAFE01 database has no fence table, so the function is harmless
    there.  Once the fence exists, authorization is calculated for this fresh
    connection from the database metadata and the immutable StoreHandle.
    """

    authorized = _store_handle_matches_fence(connection, handle)
    expected_store_id = str(handle.store_id)

    def writer(expected_schema: Any, expected_store_id_from_trigger: Any) -> int:
        return int(
            authorized
            and str(expected_schema) == SAFE01_SCHEMA_VERSION
            and str(expected_store_id_from_trigger) == expected_store_id
        )

    connection.create_function("psy_safe01_writer", 2, writer)
    return authorized


def register_existing_store_writer(connection: sqlite3.Connection) -> bool:
    """Register a temporary writer for an already fenced database.

    Older compatibility callers can open a SAFE01 database without a
    ``StoreHandle`` in order to inspect it.  UPDATE01 adds tables during that
    open path, and SAFE01 triggers still need their function registered while
    initialization runs.  The callback is bound to the database's own fence
    row; normal no-handle connections still install the DML authorizer after
    initialization and therefore cannot write through this path.
    """

    try:
        row = connection.execute(
            """
            SELECT store_id, schema_version, migration_version, fence_installed
            FROM safe01_write_fence WHERE id = 1
            """
        ).fetchone()
    except sqlite3.Error:
        row = None

    expected_store_id = str(row[0]) if row is not None else ""
    authorized = bool(
        row is not None
        and str(row[1]) == SAFE01_SCHEMA_VERSION
        and int(row[2]) == SAFE01_MIGRATION_VERSION
        and int(row[3]) == 1
        and expected_store_id
    )

    def writer(expected_schema: Any, expected_store_id_from_trigger: Any) -> int:
        return int(
            authorized
            and str(expected_schema) == SAFE01_SCHEMA_VERSION
            and str(expected_store_id_from_trigger) == expected_store_id
        )

    connection.create_function("psy_safe01_writer", 2, writer)
    return authorized


class Safe01Migrator:
    """Migrate every database referenced by one local version manifest."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        manifest_path: str | Path | None = None,
    ) -> None:
        self.database_path = Path(database_path).expanduser().resolve()
        self.manifest_path = (
            Path(manifest_path).expanduser().resolve()
            if manifest_path is not None
            else self.database_path.with_name(
                f"{self.database_path.stem}.versions.json"
            )
        )
        self.service_gate = Safe01ServiceGate(self.manifest_path)
        self._lock = RLock()

    @contextmanager
    def freeze_writes(self) -> Iterator[None]:
        """Publish a process-visible freeze marker for the whole migration."""

        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        with self.service_gate.freeze_barrier():
            self._create_freeze_marker()
            try:
                self._wait_for_transactions()
                yield
            finally:
                try:
                    self.service_gate.freeze_path.unlink()
                except FileNotFoundError:
                    pass

    def dry_run(
        self,
        *,
        allow_pending_manifest: bool = False,
    ) -> Safe01DryRunReport:
        try:
            active_id, versions, payload = self._load_manifest()
        except (OSError, TypeError, ValueError) as exc:
            return Safe01DryRunReport(
                manifest_path=self.manifest_path,
                active_version_id="",
                stores=(),
                errors=(str(exc),),
            )

        stores: list[Safe01StoreReport] = []
        errors: list[str] = []
        for version in versions:
            try:
                store = _inspect_store(version)
            except (OSError, sqlite3.Error, ValueError) as exc:
                errors.append(f"版本库 {version.version_id} 校验失败：{exc}")
                continue
            stores.append(store)
            if store.integrity_check != "ok":
                errors.append(
                    f"版本库 {version.version_id} SQLite完整性校验失败："
                    f"{store.integrity_check}"
                )
            if store.source_integrity != "ok":
                errors.append(
                    f"版本库 {version.version_id} 来源完整性校验失败："
                    f"{store.source_integrity}"
                )
            if store.schema_errors:
                errors.extend(
                    (
                        f"版本库 {version.version_id} SAFE01表结构不完整：{error}"
                        if "索引" in error
                        else f"版本库 {version.version_id} 结构校验失败：{error}"
                    )
                    for error in store.schema_errors
                )
            if not _REQUIRED_LEGACY_TABLES <= set(store.table_names):
                missing = sorted(_REQUIRED_LEGACY_TABLES - set(store.table_names))
                errors.append(
                    f"版本库 {version.version_id} 缺少既有结构：{', '.join(missing)}"
                )
            if store.fence_status in {"mismatch", "incomplete"}:
                errors.append(
                    f"版本库 {version.version_id} SAFE01写保护状态异常："
                    f"{store.fence_status}"
                )
            if store.fence_status == "installed" and not _SAFE01_REQUIRED_TABLES <= set(
                store.table_names
            ):
                errors.append(f"版本库 {version.version_id} SAFE01表结构不完整")

        try:
            manifest_state = _safe01_manifest_state(payload)
        except Safe01MigrationError as exc:
            errors.append(str(exc))
            manifest_state = "invalid"
        migration_version = (
            SAFE01_MIGRATION_VERSION
            if manifest_state == "installed"
            else None
        )
        if manifest_state in {"installed", "not_installed"} and stores:
            store_states = {store.fence_status for store in stores}
            if len(store_states) > 1:
                errors.append("SAFE01写保护状态异常：版本库包含混合SAFE01状态")
            elif store_states != {manifest_state} and not (
                allow_pending_manifest
                and manifest_state == "not_installed"
                and store_states == {"installed"}
            ):
                errors.append(
                    "SAFE01写保护状态异常：manifest状态"
                    f"{manifest_state}与版本库状态{sorted(store_states)}不一致"
                )

        return Safe01DryRunReport(
            manifest_path=self.manifest_path,
            active_version_id=active_id,
            stores=tuple(stores),
            errors=tuple(errors),
            manifest_migration_version=migration_version,
        )

    def backup(
        self, destination_root: str | Path, *, allow_known_dsh_repair: bool = False
    ) -> Safe01Backup:
        """Create a complete isolated SQLite backup while writes are frozen."""

        self._require_frozen()
        report = self.dry_run().require_valid(allow_repairable_fence=allow_known_dsh_repair)
        _, _, manifest_payload = self._load_manifest()
        if allow_known_dsh_repair:
            if not self.can_repair_known_dsh_schema():
                raise Safe01MigrationError("仅支持已验证的 DSH 空发布表缺陷恢复")
        else:
            _assert_backup_source_state(report, manifest_payload)
        destination = Path(destination_root).expanduser().resolve()
        _assert_isolated_root(self.manifest_path.parent, destination)
        if destination.exists():
            raise FileExistsError(f"备份目标已存在: {destination}")
        staging = destination.with_name(f".{destination.name}.staging")
        if staging.exists():
            raise FileExistsError(f"备份 staging 目录已存在: {staging}")

        relative_manifest = self.manifest_path.relative_to(self.manifest_path.parent)
        metadata_path = staging / ".safe01-backup.json"
        try:
            staging.mkdir(parents=True)
            target_manifest = staging / relative_manifest
            shutil.copy2(self.manifest_path, target_manifest)
            manifest_sha256 = _sha256_file(self.manifest_path)
            target_database_paths: list[Path] = []
            database_hashes: dict[str, str] = {}
            artifacts: list[dict[str, Any]] = [
                {
                    "kind": "manifest",
                    "relative_path": relative_manifest.as_posix(),
                    "required": True,
                    "present": True,
                    "captured_by": "copy2",
                    "validation": {
                        "status": "ok",
                        "sha256": manifest_sha256,
                    },
                }
            ]
            for store in report.stores:
                relative_database = store.database_path.relative_to(
                    self.manifest_path.parent
                )
                target_database = staging / relative_database
                target_database.parent.mkdir(parents=True, exist_ok=True)
                _backup_sqlite_database(store.database_path, target_database)
                _assert_sqlite_integrity(target_database)
                target_database_paths.append(target_database)
                database_sha256 = _sha256_file(target_database)
                database_hashes[store.version_id] = database_sha256
                artifacts.append(
                    {
                        "kind": "database",
                        "relative_path": relative_database.as_posix(),
                        "required": True,
                        "present": True,
                        "captured_by": "sqlite_backup",
                        "validation": {
                            "status": "ok",
                            "integrity_check": "ok",
                            "sha256": database_sha256,
                        },
                    }
                )
                for sidecar_suffix in ("-wal", "-shm"):
                    sidecar = store.database_path.with_name(
                        f"{store.database_path.name}{sidecar_suffix}"
                    )
                    sidecar_present, sidecar_validation = _sidecar_validation(sidecar)
                    artifacts.append(
                        {
                            "kind": f"database{sidecar_suffix}",
                            "relative_path": _relative_path(
                                sidecar, self.manifest_path.parent
                            ),
                            "required": False,
                            "present": sidecar_present,
                            "captured_by": "sqlite_backup_committed_state",
                            "validation": sidecar_validation,
                        }
                    )

            metadata = {
                "version": 1,
                "created_at": _utc_now_text(),
                "known_dsh_schema_repair": allow_known_dsh_repair,
                "manifest_name": relative_manifest.as_posix(),
                "manifest_sha256": manifest_sha256,
                "active_version_id": report.active_version_id,
                "artifacts": artifacts,
                "versions": [
                    {
                        "id": store.version_id,
                        "database_path": store.database_path.relative_to(
                            self.manifest_path.parent
                        ).as_posix(),
                        "backup_database_path": store.database_path.relative_to(
                            self.manifest_path.parent
                        ).as_posix(),
                        "business_write_count": store.business_write_count,
                        "fence_status": store.fence_status,
                        "sqlite_user_version": store.sqlite_user_version,
                        "database_sha256": database_hashes[store.version_id],
                    }
                    for store in report.stores
                ],
            }
            metadata_path.write_text(
                json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            staging.rename(destination)
        except BaseException:
            if staging.exists():
                shutil.rmtree(staging)
            raise

        final_manifest = destination / relative_manifest
        final_metadata = destination / metadata_path.name
        return Safe01Backup(
            root=destination,
            manifest_path=final_manifest,
            metadata_path=final_metadata,
            database_paths=tuple(
                destination / path.relative_to(staging) for path in target_database_paths
            ),
        )

    def apply(
        self,
        *,
        backup_root: str | Path,
        failure_injector: Callable[[str], None] | None = None,
        repair_known_dsh_schema: bool = False,
    ) -> Safe01MigrationResult:
        """Migrate every manifest store and publish readiness only at the end."""

        self._require_frozen()
        report = self.dry_run().require_valid(allow_repairable_fence=True)
        previous_state = self.service_gate.state() or {}
        if repair_known_dsh_schema and not self.can_repair_known_dsh_schema():
            raise Safe01MigrationError("数据库不符合已验证的 DSH 空表缺陷，拒绝修复")
        if (
            report.manifest_migration_version == SAFE01_MIGRATION_VERSION
            and all(store.fence_status == "installed" for store in report.stores)
            and all(
                database_has_safe02_schema(store.database_path)
                for store in report.stores
            )
            and all(
                database_has_update01_schema(store.database_path)
                for store in report.stores
            )
            and all(
                database_has_update02_schema(store.database_path)
                and database_has_dsh_schema(store.database_path)
                for store in report.stores
            )
            and self.service_gate.is_ready()
        ):
            state = self.service_gate.state() or {}
            recorded_backup_root = state.get("backup_root")
            if not isinstance(recorded_backup_root, str) or not recorded_backup_root.strip():
                raise Safe01MigrationError("SAFE01就绪状态缺少原始备份路径")
            requested_backup_root = Path(backup_root).expanduser().resolve()
            existing_backup_root = Path(recorded_backup_root).expanduser().resolve()
            if not _backup_request_matches(
                requested_backup_root,
                existing_backup_root,
            ):
                raise Safe01MigrationError(
                    "SAFE01已完成升级，必须继续使用就绪状态登记的原始备份"
                )
            _, _, current_manifest = self._load_manifest()
            backup = _validate_backup_root(
                existing_backup_root,
                expected_catalog=_catalog_signature(current_manifest),
                require_pre_migration=(
                    previous_state.get("backup_kind")
                    not in {"update01", "detached_copy", "schema", "dsh_schema_repair"}
                ),
            )
            return Safe01MigrationResult(
                status="ready",
                report=report,
                backup=backup,
            )
        safe01_installed = bool(
            report.manifest_migration_version == SAFE01_MIGRATION_VERSION
            and all(store.fence_status == "installed" for store in report.stores)
        )
        update01_upgrade = bool(
            previous_state.get("backup_kind") == "update01"
            or (
                safe01_installed
                and not all(
                    database_has_update01_schema(store.database_path)
                    for store in report.stores
                )
            )
        )
        schema_upgrade = safe01_installed and any(
            not database_has_dsh_schema(store.database_path)
            or not database_has_update02_schema(store.database_path)
            for store in report.stores
        )
        backup_kind = "schema" if schema_upgrade else ("update01" if update01_upgrade else "safe01")
        if repair_known_dsh_schema:
            backup_kind = "dsh_schema_repair"
        with self._lock:
            # Backup validation is a precondition, not a migration. A bad path
            # must leave the last ready state and its recovery metadata intact.
            repairing = (
                any(store.fence_status != "not_installed" for store in report.stores)
                or report.manifest_migration_version is not None
            )
            if repair_known_dsh_schema:
                backup = self.backup(backup_root, allow_known_dsh_repair=True)
            elif schema_upgrade:
                requested = Path(backup_root).expanduser().resolve()
                destination = (
                    requested / ("dsh-schema-" + uuid4().hex)
                    if requested.exists() else requested
                )
                backup = self._prepare_backup(destination, report, require_pre_migration=False)
            elif update01_upgrade:
                backup = self._prepare_update01_backup(backup_root, report, previous_state=previous_state)
            elif repairing:
                backup = self._reuse_backup(backup_root, report)
            else:
                backup = self._prepare_initial_backup(backup_root, report)
            try:
                self._write_state(
                    {
                        "version": SAFE01_STATE_VERSION,
                        "status": "upgrading",
                        "started_at": _utc_now_text(),
                        "active_version_id": report.active_version_id,
                        "backup_root": str(backup.root),
                        "backup_kind": backup_kind,
                    }
                )
                before_counts = {
                    store.version_id: (
                        store.memory_count,
                        store.edge_count,
                        store.draft_count,
                        store.source_archive_count,
                    )
                    for store in report.stores
                }
                for version_id in (store.version_id for store in report.stores):
                    if failure_injector is not None:
                        failure_injector(version_id)
                    version = next(
                        item
                        for item in self._load_manifest()[1]
                        if item.version_id == version_id
                    )
                    self._migrate_store(version)

                final_report = self.dry_run(
                    allow_pending_manifest=True,
                ).require_valid()
                after_counts = {
                    store.version_id: (
                        store.memory_count,
                        store.edge_count,
                        store.draft_count,
                        store.source_archive_count,
                    )
                    for store in final_report.stores
                }
                if after_counts != before_counts:
                    raise Safe01MigrationError(
                        "迁移期间业务计数发生变化，未发布SAFE01就绪状态"
                    )
                self._publish_manifest_migration()
                final_report = self.dry_run().require_valid()
                self._write_state(
                    {
                        "version": SAFE01_STATE_VERSION,
                        "status": "ready",
                        "migration_version": SAFE01_MIGRATION_VERSION,
                        "schema_version": SAFE01_SCHEMA_VERSION,
                        "active_version_id": final_report.active_version_id,
                        "ready_at": _utc_now_text(),
                        "backup_root": str(backup.root),
                        "backup_kind": backup_kind,
                    }
                )
                return Safe01MigrationResult(
                    status="ready",
                    report=final_report,
                    backup=backup,
                )
            except BaseException as exc:
                failure_state = {
                    "version": SAFE01_STATE_VERSION,
                    "status": "failed",
                    "failed_at": _utc_now_text(),
                    "error": str(exc),
                }
                if backup is not None:
                    failure_state["backup_root"] = str(backup.root)
                    failure_state["backup_kind"] = backup_kind
                self._write_state(failure_state)
                if isinstance(exc, Safe01MigrationError):
                    raise
                raise Safe01MigrationError(f"SAFE01迁移失败：{exc}") from exc

    def can_repair_known_dsh_schema(self) -> bool:
        """Read-only exact preflight for the audited 0.3 empty-table defect."""
        report = self.dry_run()
        try:
            report.require_valid(allow_repairable_fence=True)
        except Safe01MigrationError:
            return False
        return (
            report.manifest_migration_version == SAFE01_MIGRATION_VERSION
            and any(store.fence_status == "mismatch" for store in report.stores)
            and all(
                store.fence_status == "installed" or _known_empty_dsh_additions(store)
                for store in report.stores
            )
        )

    def adopt_detached_copy(
        self,
        *,
        backup_root: str | Path,
    ) -> Safe01MigrationResult:
        """Adopt a validated fenced database copied without its sidecars.

        A SQLite-only export can retain complete SAFE01 fences while omitting
        the catalog readiness and backup metadata that authorized the source
        installation.  This explicit recovery path validates every retained
        fence, creates a new isolated backup of the detached copy, and only
        then publishes readiness for its newly created local catalog.
        """

        self._require_frozen()
        report = self.dry_run(allow_pending_manifest=True).require_valid()
        if not report.stores or any(
            store.fence_status != "installed" for store in report.stores
        ):
            raise Safe01MigrationError(
                "只有写保护完整的数据库副本才能采用 detached-copy 恢复"
            )
        with self._lock:
            self._write_state(
                {
                    "version": SAFE01_STATE_VERSION,
                    "status": "upgrading",
                    "started_at": _utc_now_text(),
                    "active_version_id": report.active_version_id,
                    "backup_kind": "detached_copy",
                }
            )
            backup: Safe01Backup | None = None
            try:
                if report.manifest_migration_version is None:
                    self._publish_manifest_migration()
                final_report = self.dry_run().require_valid()
                backup = self._prepare_backup(
                    Path(backup_root).expanduser().resolve(),
                    final_report,
                    require_pre_migration=False,
                )
                # Re-read both catalog and fences after the SQLite backup so
                # readiness never relies on the pre-backup inspection alone.
                final_report = self.dry_run().require_valid()
                self._write_state(
                    {
                        "version": SAFE01_STATE_VERSION,
                        "status": "ready",
                        "migration_version": SAFE01_MIGRATION_VERSION,
                        "schema_version": SAFE01_SCHEMA_VERSION,
                        "active_version_id": final_report.active_version_id,
                        "ready_at": _utc_now_text(),
                        "backup_root": str(backup.root),
                        "backup_kind": "detached_copy",
                    }
                )
                return Safe01MigrationResult(
                    status="ready",
                    report=final_report,
                    backup=backup,
                )
            except BaseException as exc:
                failure_state = {
                    "version": SAFE01_STATE_VERSION,
                    "status": "failed",
                    "failed_at": _utc_now_text(),
                    "error": str(exc),
                    "backup_kind": "detached_copy",
                }
                if backup is not None:
                    failure_state["backup_root"] = str(backup.root)
                self._write_state(failure_state)
                if isinstance(exc, Safe01MigrationError):
                    raise
                raise Safe01MigrationError(
                    f"SAFE01 detached-copy 恢复失败：{exc}"
                ) from exc

    def _create_freeze_marker(self) -> None:
        payload = {
            "version": SAFE01_STATE_VERSION,
            "pid": os.getpid(),
            "created_at": _utc_now_text(),
        }
        for attempt in range(2):
            try:
                with self.service_gate.freeze_path.open("x", encoding="utf-8") as marker:
                    marker.write(json.dumps(payload))
                    marker.flush()
                    os.fsync(marker.fileno())
                return
            except FileExistsError as exc:
                if attempt == 0 and _remove_stale_freeze_marker(
                    self.service_gate.freeze_path
                ):
                    continue
                raise Safe01MigrationPreconditionError("已有SAFE01写入冻结") from exc

    def copy_version(
        self,
        source_version_id: str,
        *,
        name: str | None = None,
        copy_database: Callable[[Path, Path], None] | None = None,
    ) -> Safe01CopyResult:
        """Copy one fenced store and bind the copy to its new StoreHandle."""

        self.service_gate.assert_writable()
        report = self.dry_run().require_valid()
        if report.manifest_migration_version != SAFE01_MIGRATION_VERSION:
            raise Safe01MigrationError("版本复制要求先完成SAFE01迁移")
        active_id, versions, payload = self._load_manifest()
        source = next(
            (item for item in versions if item.version_id == str(source_version_id)),
            None,
        )
        if source is None:
            raise ValueError("源记忆库版本不存在")
        source_report = next(
            item for item in report.stores if item.version_id == source.version_id
        )
        version_id = _new_version_id(versions)
        version_name = _version_name(name, fallback=version_id)
        target_path = self.database_path.with_name(
            f"{self.database_path.stem}.{version_id}"
            f"{self.database_path.suffix or '.db'}"
        )
        if target_path.exists():
            raise FileExistsError(f"复制目标已存在: {target_path}")
        staging_path = target_path.with_name(f".{target_path.name}.{uuid4().hex}.stage")
        copy_database = copy_database or _backup_sqlite_database
        try:
            copy_database(source.database_path, staging_path)
            staging_version = _ManifestVersion(
                version_id=version_id,
                name=version_name,
                database_path=staging_path,
                created_at=_utc_now_text(),
            )
            self._migrate_store(staging_version)
            copied_report = _inspect_store(staging_version)
            if (
                copied_report.integrity_check != "ok"
                or copied_report.source_integrity != "ok"
                or copied_report.schema_errors
                or copied_report.fence_status != "installed"
                or copied_report.sqlite_user_version != SAFE01_SQLITE_USER_VERSION
                or not _REQUIRED_LEGACY_TABLES <= set(copied_report.table_names)
                or not _SAFE01_REQUIRED_TABLES <= set(copied_report.table_names)
                or (
                    copied_report.memory_count,
                    copied_report.edge_count,
                    copied_report.draft_count,
                    copied_report.source_archive_count,
                )
                != (
                    source_report.memory_count,
                    source_report.edge_count,
                    source_report.draft_count,
                    source_report.source_archive_count,
                )
            ):
                raise Safe01MigrationError("复制版本校验未通过，未发布新版本")
            _assert_sqlite_integrity(staging_path)
            from .memory_port.storage import renew_copied_store

            renew_copied_store(staging_path, target_path)
            staging_path.replace(target_path)
            updated_versions = [
                *versions,
                _ManifestVersion(
                    version_id=version_id,
                    name=version_name,
                    database_path=target_path,
                    created_at=_utc_now_text(),
                ),
            ]
            payload = {
                **payload,
                "active_version_id": active_id,
                "versions": [
                    {
                        "id": item.version_id,
                        "name": item.name,
                        "database_path": _relative_path(
                            item.database_path, self.manifest_path.parent
                        ),
                        "created_at": item.created_at,
                    }
                    for item in updated_versions
                ],
            }
            _atomic_write_json(self.manifest_path, payload)
        except BaseException:
            if staging_path.exists():
                staging_path.unlink()
            if target_path.exists() and not any(
                item.database_path.resolve() == target_path.resolve() for item in versions
            ):
                target_path.unlink()
            raise

        return Safe01CopyResult(
            version_id=version_id,
            name=version_name,
            database_path=target_path,
            memory_count=copied_report.memory_count,
            edge_count=copied_report.edge_count,
        )

    def restore_backup(
        self,
        backup_root: str | Path,
        destination_root: str | Path,
    ) -> Path:
        return restore_safe01_backup(backup_root, destination_root)

    def _require_frozen(self) -> None:
        if not self.service_gate.freeze_path.exists():
            raise Safe01MigrationPreconditionError(
                "SAFE01升级前必须先进入写入冻结"
            )

    def _wait_for_transactions(self) -> None:
        report = self.dry_run()
        for store in report.stores:
            connection = sqlite3.connect(store.database_path, timeout=10)
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.rollback()
            except sqlite3.OperationalError as exc:
                raise Safe01MigrationPreconditionError(
                    f"版本库 {store.version_id} 仍有未结束写事务，无法进入SAFE01冻结"
                ) from exc
            finally:
                connection.close()

    def _load_manifest(
        self,
    ) -> tuple[str, list[_ManifestVersion], dict[str, Any]]:
        if not self.manifest_path.is_file():
            raise FileNotFoundError(f"版本清单不存在: {self.manifest_path}")
        try:
            payload = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError) as exc:
            raise ValueError(f"版本清单无法读取: {self.manifest_path}") from exc
        if not isinstance(payload, dict):
            raise ValueError("版本清单根节点必须是对象")
        if type(payload.get("version")) is not int or payload["version"] != _CATALOG_VERSION:
            raise ValueError("版本清单版本不受支持")
        active_id = payload.get("active_version_id")
        if not isinstance(active_id, str) or not active_id.strip():
            raise ValueError("版本清单缺少 active_version_id")
        raw_versions = payload.get("versions")
        if not isinstance(raw_versions, list) or not raw_versions:
            raise ValueError("版本清单缺少 versions 列表")

        root = self.manifest_path.parent
        versions: list[_ManifestVersion] = []
        seen_ids: set[str] = set()
        seen_paths: set[Path] = set()
        for raw in raw_versions:
            if not isinstance(raw, dict):
                raise ValueError("版本清单包含无效版本项")
            version_id = raw.get("id")
            if not isinstance(version_id, str) or not version_id.strip():
                raise ValueError("版本清单版本缺少 id")
            version_id = version_id.strip()
            if version_id in seen_ids:
                raise ValueError(f"版本清单重复引用版本 ID: {version_id}")
            raw_path = raw.get("database_path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                raise ValueError(f"版本库 {version_id} 缺少 database_path")
            database_path = _resolve_under_root(raw_path, root, "版本库")
            if database_path in seen_paths:
                raise ValueError(f"版本清单重复引用版本库: {database_path}")
            if not database_path.is_file():
                raise FileNotFoundError(f"版本库不存在: {database_path}")
            versions.append(
                _ManifestVersion(
                    version_id=version_id,
                    name=_version_name(raw.get("name"), fallback=version_id),
                    database_path=database_path,
                    created_at=str(raw.get("created_at") or _utc_now_text()),
                )
            )
            seen_ids.add(version_id)
            seen_paths.add(database_path)

        if "default" not in seen_ids:
            raise ValueError("版本清单缺少 default 版本")
        if active_id.strip() not in seen_ids:
            raise ValueError(f"活动版本不存在: {active_id}")
        default_path = next(
            item.database_path for item in versions if item.version_id == "default"
        )
        if default_path != self.database_path:
            raise ValueError("活动主库路径与 default 版本不一致")
        return active_id.strip(), versions, payload

    def _migrate_store(self, version: _ManifestVersion) -> None:
        connection = sqlite3.connect(version.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        _register_migration_writer(connection, version.version_id)
        try:
            connection.execute("BEGIN IMMEDIATE")
            # A copied or previously migrated file may already have A's
            # triggers.  The write lock is held before removing them, so no
            # second writer can observe the short rebind window.
            _drop_fence_triggers(connection)
            for statement in (
                """
                CREATE TABLE IF NOT EXISTS extraction_operations (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    store_id TEXT NOT NULL,
                    draft_id TEXT,
                    status TEXT NOT NULL,
                    claim_token TEXT NOT NULL,
                    input_json TEXT NOT NULL,
                    progress_json TEXT NOT NULL,
                    error_json TEXT,
                    lease_expires_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS source_archive_claims (
                    user_id TEXT NOT NULL,
                    source_archive_id TEXT NOT NULL,
                    operation_id TEXT NOT NULL,
                    source_revision TEXT NOT NULL,
                    claim_token TEXT NOT NULL,
                    lease_expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, source_archive_id)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS safe01_write_fence (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    store_id TEXT NOT NULL,
                    schema_version TEXT NOT NULL,
                    migration_version INTEGER NOT NULL,
                    fence_installed INTEGER NOT NULL CHECK (fence_installed IN (0, 1)),
                    fence_fingerprint TEXT NOT NULL,
                    business_write_count INTEGER NOT NULL DEFAULT 0,
                    installed_at TEXT NOT NULL,
                    last_verified_at TEXT NOT NULL,
                    last_business_write_at TEXT
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS safe01_migration_history (
                    migration_version INTEGER PRIMARY KEY,
                    store_id TEXT NOT NULL,
                    schema_version TEXT NOT NULL,
                    fence_fingerprint TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                )
                """,
            ):
                connection.execute(statement)
            ensure_safe02_schema(connection, allow_fenced_migration=True)
            ensure_update01_schema(
                connection,
                store_id=version.version_id,
            )
            rebind_update01_store_id(
                connection,
                store_id=version.version_id,
            )
            legacy_tables_present = _REQUIRED_LEGACY_TABLES <= set(
                _user_table_names(connection)
            )
            if legacy_tables_present and not update01_backfill_completed(
                connection,
                store_id=version.version_id,
            ):
                from .local_database import SQLiteMemoryStore

                SQLiteMemoryStore.backfill_update01_legacy_state(
                    connection,
                    store_id=version.version_id,
                )
                record_update01_backfill(
                    connection,
                    store_id=version.version_id,
                )
            ensure_update02_schema(
                connection,
                store_id=version.version_id,
            )
            rebind_update02_store_id(
                connection,
                store_id=version.version_id,
            )
            ensure_dsh_schema(connection, store_id=version.version_id)
            _ensure_safe01_indexes(connection)
            tables = _user_table_names(connection)
            business_tables = tuple(
                table for table in tables if table not in _SAFE01_METADATA_TABLES
            )
            fingerprint = _fence_fingerprint(business_tables)
            now = _utc_now_text()
            connection.execute(
                """
                INSERT INTO safe01_write_fence (
                    id, store_id, schema_version, migration_version,
                    fence_installed, fence_fingerprint, business_write_count,
                    installed_at, last_verified_at, last_business_write_at
                ) VALUES (1, ?, ?, ?, 1, ?, 0, ?, ?, NULL)
                ON CONFLICT(id) DO UPDATE SET
                    store_id = excluded.store_id,
                    schema_version = excluded.schema_version,
                    migration_version = excluded.migration_version,
                    fence_installed = excluded.fence_installed,
                    fence_fingerprint = excluded.fence_fingerprint,
                    last_verified_at = excluded.last_verified_at
                """,
                (
                    version.version_id,
                    SAFE01_SCHEMA_VERSION,
                    SAFE01_MIGRATION_VERSION,
                    fingerprint,
                    now,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO safe01_migration_history (
                    migration_version, store_id, schema_version,
                    fence_fingerprint, applied_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(migration_version) DO UPDATE SET
                    store_id = excluded.store_id,
                    schema_version = excluded.schema_version,
                    fence_fingerprint = excluded.fence_fingerprint,
                    applied_at = excluded.applied_at
                """,
                (
                    SAFE01_MIGRATION_VERSION,
                    version.version_id,
                    SAFE01_SCHEMA_VERSION,
                    fingerprint,
                    now,
                ),
            )
            connection.execute(f"PRAGMA user_version = {SAFE01_SQLITE_USER_VERSION}")
            _install_fence_triggers(connection, tables, version.version_id)
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

        _verify_fence(version)

    def _publish_manifest_migration(self) -> None:
        _, _, payload = self._load_manifest()
        _atomic_write_json(
            self.manifest_path,
            {
                **payload,
                "safe01_schema_version": SAFE01_SCHEMA_VERSION,
                "safe01_migration_version": SAFE01_MIGRATION_VERSION,
            },
        )

    def _write_state(self, payload: dict[str, Any]) -> None:
        _atomic_write_json(
            self.service_gate.state_path,
            {"version": SAFE01_STATE_VERSION, **payload},
        )

    def _prepare_initial_backup(
        self,
        backup_root: str | Path,
        report: Safe01DryRunReport,
    ) -> Safe01Backup:
        """Adopt an interrupted valid backup before creating another one."""

        destination = Path(backup_root).expanduser().resolve()
        _assert_isolated_root(self.manifest_path.parent, destination)
        if destination.exists():
            return self._reuse_backup(destination, report)

        staging = destination.with_name(f".{destination.name}.staging")
        if staging.exists():
            if staging.is_symlink() or not staging.is_dir():
                raise FileExistsError(f"备份 staging 目录已存在但类型不正确: {staging}")
            try:
                self._reuse_backup(staging, report)
            except (FileNotFoundError, Safe01MigrationError, sqlite3.Error, ValueError):
                if staging.parent != destination.parent or staging.name != (
                    f".{destination.name}.staging"
                ):
                    raise Safe01MigrationError(
                        f"备份 staging 路径不受信任: {staging}"
                    )
                shutil.rmtree(staging)
            else:
                staging.rename(destination)
                return self._reuse_backup(destination, report)
        return self.backup(destination)

    def _prepare_update01_backup(
        self,
        backup_root: str | Path,
        report: Safe01DryRunReport,
        *,
        previous_state: dict[str, Any],
    ) -> Safe01Backup:
        recorded_root = previous_state.get("backup_root")
        if (
            previous_state.get("backup_kind") == "update01"
            and isinstance(recorded_root, str)
            and recorded_root.strip()
        ):
            return self._reuse_backup(
                recorded_root,
                report,
                require_pre_migration=False,
            )

        requested = Path(backup_root).expanduser().resolve()
        destination = (
            requested / _UPDATE01_BACKUP_DIRECTORY
            if requested.exists()
            else requested
        )
        return self._prepare_backup(
            destination,
            report,
            require_pre_migration=False,
        )

    def _prepare_backup(
        self,
        destination: Path,
        report: Safe01DryRunReport,
        *,
        require_pre_migration: bool,
    ) -> Safe01Backup:
        _assert_isolated_root(self.manifest_path.parent, destination)
        if destination.exists():
            return self._reuse_backup(
                destination,
                report,
                require_pre_migration=require_pre_migration,
            )

        staging = destination.with_name(f".{destination.name}.staging")
        if staging.exists():
            if staging.is_symlink() or not staging.is_dir():
                raise FileExistsError(f"备份 staging 目录已存在但类型不正确: {staging}")
            try:
                self._reuse_backup(
                    staging,
                    report,
                    require_pre_migration=require_pre_migration,
                )
            except (FileNotFoundError, Safe01MigrationError, sqlite3.Error, ValueError):
                if staging.parent != destination.parent or staging.name != (
                    f".{destination.name}.staging"
                ):
                    raise Safe01MigrationError(
                        f"备份 staging 路径不受信任: {staging}"
                    )
                shutil.rmtree(staging)
            else:
                staging.rename(destination)
                return self._reuse_backup(
                    destination,
                    report,
                    require_pre_migration=require_pre_migration,
                )
        return self.backup(destination)

    def _reuse_backup(
        self,
        backup_root: str | Path,
        report: Safe01DryRunReport,
        *,
        require_pre_migration: bool = True,
    ) -> Safe01Backup:
        _, _, current_manifest = self._load_manifest()
        resolved_backup_root = Path(backup_root).expanduser().resolve()
        _assert_isolated_root(self.manifest_path.parent, resolved_backup_root)
        return _validate_backup_root(
            resolved_backup_root,
            expected_catalog=_catalog_signature(current_manifest),
            require_pre_migration=require_pre_migration,
            expected_counts={
                store.version_id: (
                    store.memory_count,
                    store.edge_count,
                    store.draft_count,
                    store.source_archive_count,
                )
                for store in report.stores
            },
        )


def restore_safe01_backup(
    backup_root: str | Path,
    destination_root: str | Path,
) -> Path:
    """Restore a complete backup only into a new isolated directory."""

    source = Path(backup_root).expanduser().resolve()
    destination = Path(destination_root).expanduser().resolve()
    _assert_isolated_root(source, destination)
    if destination.exists():
        raise FileExistsError(f"恢复目标已存在，拒绝混合降级: {destination}")
    backup = _validate_backup_root(source)

    staging = destination.with_name(f".{destination.name}.staging")
    if staging.exists():
        raise FileExistsError(f"恢复 staging 目录已存在: {staging}")
    try:
        staging.mkdir(parents=True)
        target_manifest = staging / backup.manifest_path.relative_to(source)
        target_manifest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(backup.manifest_path, target_manifest)
        for source_database in backup.database_paths:
            relative_path = source_database.relative_to(source)
            target_database = staging / relative_path
            target_database.parent.mkdir(parents=True, exist_ok=True)
            _backup_sqlite_database(source_database, target_database)
            _assert_sqlite_integrity(target_database)
            from .memory_port.storage import renew_copied_store

            renew_copied_store(target_database, destination / relative_path)
        staging.rename(destination)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging)
        raise
    return destination


def _assert_backup_source_state(
    report: Safe01DryRunReport,
    manifest_payload: dict[str, Any],
) -> None:
    states = {store.fence_status for store in report.stores}
    if len(states) != 1:
        raise Safe01MigrationError("备份源包含混合SAFE01状态，拒绝创建备份")
    expected_state = _safe01_manifest_state(manifest_payload)
    if states != {expected_state}:
        raise Safe01MigrationError(
            "备份源的manifest状态与版本库SAFE01状态不一致，拒绝创建备份"
        )


def _catalog_signature(
    payload: dict[str, Any],
) -> tuple[str, tuple[tuple[str, str], ...]]:
    versions = payload.get("versions")
    if not isinstance(payload.get("active_version_id"), str) or not isinstance(
        versions, list
    ):
        raise Safe01MigrationError("版本清单无法生成稳定签名")
    entries: list[tuple[str, str]] = []
    for item in versions:
        if not isinstance(item, dict):
            raise Safe01MigrationError("版本清单包含无效版本项")
        version_id = item.get("id")
        database_path = item.get("database_path")
        if not isinstance(version_id, str) or not isinstance(database_path, str):
            raise Safe01MigrationError("版本清单缺少版本身份或数据库路径")
        entries.append((version_id, database_path))
    return payload["active_version_id"], tuple(entries)


def _backup_request_matches(requested: Path, recorded: Path) -> bool:
    return requested == recorded or recorded == requested / _UPDATE01_BACKUP_DIRECTORY


def _manifest_default_database_path(payload: dict[str, Any], root: Path) -> Path:
    versions = payload.get("versions")
    if not isinstance(versions, list):
        raise ValueError("版本清单缺少 versions 列表")
    for item in versions:
        if not isinstance(item, dict) or item.get("id") != "default":
            continue
        database_path = item.get("database_path")
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("版本清单缺少 default 版本库路径")
        return _resolve_under_root(database_path, root, "default版本库")
    raise ValueError("版本清单缺少 default 版本")


def _validate_backup_root(
    source: Path,
    *,
    expected_catalog: tuple[str, tuple[tuple[str, str], ...]] | None = None,
    require_pre_migration: bool = False,
    expected_counts: dict[str, tuple[int, int, int, int]] | None = None,
) -> Safe01Backup:
    if not source.is_dir():
        raise FileNotFoundError(f"备份目录不存在: {source}")
    metadata_path = source / ".safe01-backup.json"
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError) as exc:
        raise Safe01MigrationError("SAFE01备份元数据无法读取") from exc
    if (
        not isinstance(metadata, dict)
        or type(metadata.get("version")) is not int
        or metadata.get("version") != 1
    ):
        raise Safe01MigrationError("SAFE01备份版本不受支持")
    manifest_name = metadata.get("manifest_name")
    manifest_sha256 = metadata.get("manifest_sha256")
    metadata_versions = metadata.get("versions")
    active_version_id = metadata.get("active_version_id")
    if (
        not isinstance(manifest_name, str)
        or not isinstance(manifest_sha256, str)
        or not isinstance(active_version_id, str)
        or not active_version_id.strip()
        or not isinstance(metadata_versions, list)
        or not metadata_versions
    ):
        raise Safe01MigrationError("SAFE01备份缺少完整版本清单")
    manifest = _resolve_under_root(manifest_name, source, "备份manifest")
    if not manifest.is_file():
        raise FileNotFoundError(f"备份manifest不存在: {manifest}")
    if _sha256_file(manifest) != manifest_sha256:
        raise Safe01MigrationError("SAFE01备份manifest校验失败")
    try:
        manifest_payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError) as exc:
        raise Safe01MigrationError("SAFE01备份manifest无法读取") from exc
    if (
        not isinstance(manifest_payload, dict)
        or type(manifest_payload.get("version")) is not int
        or manifest_payload.get("version") != _CATALOG_VERSION
    ):
        raise Safe01MigrationError("SAFE01备份manifest版本不受支持")
    if active_version_id != manifest_payload.get("active_version_id"):
        raise Safe01MigrationError("SAFE01备份活动版本与manifest不一致")
    if expected_catalog is not None and _catalog_signature(manifest_payload) != expected_catalog:
        raise Safe01MigrationError("SAFE01备份版本清单与当前manifest不一致")

    manifest_versions = manifest_payload.get("versions")
    if not isinstance(manifest_versions, list) or not manifest_versions:
        raise Safe01MigrationError("SAFE01备份manifest缺少版本清单")
    manifest_entries: dict[str, tuple[str, Path, str]] = {}
    manifest_paths: set[Path] = set()
    for item in manifest_versions:
        if not isinstance(item, dict):
            raise Safe01MigrationError("SAFE01备份manifest包含无效版本项")
        version_id = item.get("id")
        database_path = item.get("database_path")
        if (
            not isinstance(version_id, str)
            or not version_id.strip()
            or version_id in manifest_entries
            or not isinstance(database_path, str)
            or not database_path.strip()
        ):
            raise Safe01MigrationError("SAFE01备份manifest版本清单不完整")
        resolved_database = _resolve_under_root(
            database_path,
            source,
            "备份manifest版本库",
        )
        if resolved_database in manifest_paths:
            raise Safe01MigrationError("SAFE01备份manifest重复引用版本库")
        if not resolved_database.is_file():
            raise FileNotFoundError(f"备份版本库不存在: {resolved_database}")
        manifest_entries[version_id] = (
            database_path,
            resolved_database,
            _version_name(item.get("name"), fallback=version_id),
        )
        manifest_paths.add(resolved_database)
    if "default" not in manifest_entries or active_version_id not in manifest_entries:
        raise Safe01MigrationError("SAFE01备份manifest活动版本不完整")
    artifact_index = _validate_backup_artifacts(
        metadata,
        source=source,
        manifest_name=manifest_name,
        database_paths=[entry[0] for entry in manifest_entries.values()],
    )

    metadata_entries: dict[str, tuple[str, Path, dict[str, Any]]] = {}
    for item in metadata_versions:
        if not isinstance(item, dict):
            raise Safe01MigrationError("SAFE01备份包含无效版本项")
        version_id = item.get("id")
        original_path = item.get("database_path")
        backup_path = item.get("backup_database_path")
        if (
            not isinstance(version_id, str)
            or not version_id.strip()
            or version_id in metadata_entries
            or not isinstance(original_path, str)
            or not original_path.strip()
            or not isinstance(backup_path, str)
            or not backup_path.strip()
            or original_path != backup_path
            or manifest_entries.get(version_id, (None, None, None))[0]
            != original_path
        ):
            raise Safe01MigrationError("SAFE01备份版本路径与manifest不一致")
        if (
            type(item.get("business_write_count")) is not int
            or not isinstance(item.get("fence_status"), str)
            or type(item.get("sqlite_user_version")) is not int
            or not isinstance(item.get("database_sha256"), str)
            or not item["database_sha256"].strip()
        ):
            raise Safe01MigrationError("SAFE01备份缺少版本校验元数据")
        database_path = _resolve_under_root(backup_path, source, "备份版本库")
        if not database_path.is_file():
            raise FileNotFoundError(f"备份版本库不存在: {database_path}")
        if _sha256_file(database_path) != item["database_sha256"]:
            raise Safe01MigrationError(f"备份版本库 {version_id} 校验失败")
        database_artifact = artifact_index[("database", backup_path)]
        database_validation = database_artifact["validation"]
        if database_validation.get("sha256") != item["database_sha256"]:
            raise Safe01MigrationError(f"备份版本库 {version_id} 元数据校验不一致")
        metadata_entries[version_id] = (backup_path, database_path, item)
    if set(metadata_entries) != set(manifest_entries):
        raise Safe01MigrationError("SAFE01备份版本数量与manifest不一致")

    reports: list[Safe01StoreReport] = []
    database_paths: list[Path] = []
    for version_id, (backup_path, database_path, metadata_entry) in metadata_entries.items():
        manifest_path, _, name = manifest_entries[version_id]
        if backup_path != manifest_path:
            raise Safe01MigrationError("SAFE01备份版本路径不一致")
        version = _ManifestVersion(
            version_id=version_id,
            name=name,
            database_path=database_path,
            created_at="",
        )
        report = _inspect_store(version)
        if (
            report.integrity_check != "ok"
            or report.source_integrity != "ok"
            or report.schema_errors
            or not _REQUIRED_LEGACY_TABLES <= set(report.table_names)
            or (
                report.fence_status == "installed"
                and not _SAFE01_REQUIRED_TABLES <= set(report.table_names)
            )
        ):
            raise Safe01MigrationError(
                f"备份版本库 {version_id} 的结构或完整性校验失败"
            )
        if report.business_write_count != metadata_entry["business_write_count"]:
            raise Safe01MigrationError(f"备份版本库 {version_id} 写入计数不一致")
        if report.fence_status != metadata_entry["fence_status"]:
            raise Safe01MigrationError(f"备份版本库 {version_id} SAFE01状态不一致")
        if report.sqlite_user_version != metadata_entry["sqlite_user_version"]:
            raise Safe01MigrationError(f"备份版本库 {version_id} schema版本不一致")
        if expected_counts is not None:
            actual_counts = (
                report.memory_count,
                report.edge_count,
                report.draft_count,
                report.source_archive_count,
            )
            if actual_counts != expected_counts.get(version_id):
                raise Safe01MigrationError(f"备份版本库 {version_id} 业务计数已变化")
        reports.append(report)
        database_paths.append(database_path)

    states = {report.fence_status for report in reports}
    if len(states) != 1 and metadata.get("known_dsh_schema_repair") is not True:
        raise Safe01MigrationError("SAFE01备份包含混合版本库状态，拒绝恢复")
    expected_state = _safe01_manifest_state(manifest_payload)
    known_repair = (
        metadata.get("known_dsh_schema_repair") is True
        and expected_state == "installed"
        and all(report.fence_status == "installed" or _known_empty_dsh_additions(report) for report in reports)
    )
    if states != {expected_state} and not known_repair:
        raise Safe01MigrationError(
            "SAFE01备份manifest与版本库状态不一致，拒绝恢复"
        )
    if require_pre_migration and states != {"not_installed"}:
        raise Safe01MigrationError("修复必须复用首次升级前的完整备份")
    return Safe01Backup(
        root=source,
        manifest_path=manifest,
        metadata_path=metadata_path,
        database_paths=tuple(database_paths),
    )


def _known_empty_dsh_additions(store: Safe01StoreReport) -> bool:
    """Adopt only empty DSH tables added after an otherwise intact fence."""
    if store.fence_status != "mismatch" or store.schema_errors:
        return False
    connection = sqlite3.connect(f"{store.database_path.as_uri()}?mode=ro", uri=True)
    expected = sqlite3.connect(":memory:")
    try:
        ensure_dsh_schema(expected)
        fence_triggers = _trigger_definitions(connection, "safe01_write_fence_%")
        business_triggers = _trigger_definitions(connection, "safe01_business_write_%")
        additions = {
            table for table in DSH_WRITE_TABLES.intersection(store.table_names)
            if all(
                _trigger_name(prefix, table, action) not in triggers
                for prefix, triggers in (
                    ("safe01_write_fence", fence_triggers),
                    ("safe01_business_write", business_triggers),
                )
                for action in ("insert", "update", "delete")
            )
        }
        if not additions:
            return False
        for table in additions:
            actual_sql = connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
            expected_sql = expected.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
            if " ".join(actual_sql.split()).lower() != " ".join(expected_sql.split()).lower():
                return False
            if connection.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone():
                return False
            actual_indexes = {
                (name, " ".join(sql.split()).lower())
                for name, sql in connection.execute(
                    "SELECT name, sql FROM sqlite_master "
                    "WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
                    (table,),
                )
            }
            expected_indexes = {
                (name, " ".join(sql.split()).lower())
                for name, sql in expected.execute(
                    "SELECT name, sql FROM sqlite_master "
                    "WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
                    (table,),
                )
            }
            if actual_indexes != expected_indexes:
                return False
        retained = tuple(table for table in store.table_names if table not in additions)
        return _fence_status(connection, store.version_id, retained, store.sqlite_user_version)[0] == "installed"
    except sqlite3.Error:
        return False
    finally:
        connection.close()
        expected.close()


def _inspect_store(version: _ManifestVersion) -> Safe01StoreReport:
    connection = sqlite3.connect(
        f"{version.database_path.as_uri()}?mode=ro", uri=True, timeout=10
    )
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only = ON")
        integrity_check = str(
            connection.execute("PRAGMA integrity_check").fetchone()[0]
        )
        sqlite_user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        table_names = _user_table_names(connection)
        memory_count = _count_rows(connection, "memories")
        edge_count = _count_rows(connection, "graph_edges")
        draft_count = _count_rows(connection, "extraction_drafts")
        source_archive_count = _count_rows(connection, "source_archive_identities")
        source_integrity = _source_integrity(connection, table_names)
        schema_errors = _schema_errors(connection, table_names)
        fence_status, business_write_count = _fence_status(
            connection,
            version.version_id,
            table_names,
            sqlite_user_version,
        )
    finally:
        connection.close()
    return Safe01StoreReport(
        version_id=version.version_id,
        name=version.name,
        database_path=version.database_path,
        table_names=table_names,
        memory_count=memory_count,
        edge_count=edge_count,
        draft_count=draft_count,
        source_archive_count=source_archive_count,
        integrity_check=integrity_check,
        source_integrity=source_integrity,
        sqlite_user_version=sqlite_user_version,
        fence_status=fence_status,
        business_write_count=business_write_count,
        schema_errors=tuple(schema_errors),
    )


def _inspect_store_readiness(
    version: _ManifestVersion,
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    connection = sqlite3.connect(
        f"{version.database_path.as_uri()}?mode=ro", uri=True, timeout=10
    )
    try:
        connection.execute("PRAGMA query_only = ON")
        sqlite_user_version = int(
            connection.execute("PRAGMA user_version").fetchone()[0]
        )
        table_names = _user_table_names(connection)
        schema_errors = tuple(_schema_errors(connection, table_names))
        fence_status, _ = _fence_status(
            connection,
            version.version_id,
            table_names,
            sqlite_user_version,
        )
        return fence_status, table_names, schema_errors
    finally:
        connection.close()


def _store_handle_matches_fence(
    connection: sqlite3.Connection,
    handle: StoreHandle,
) -> bool:
    try:
        fence_table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'safe01_write_fence'"
        ).fetchone()
    except sqlite3.Error:
        return False
    if fence_table is None:
        return False
    try:
        row = connection.execute(
            """
            SELECT store_id, schema_version, migration_version,
                   fence_installed, fence_fingerprint, business_write_count
            FROM safe01_write_fence WHERE id = 1
            """
        ).fetchone()
        sqlite_user_version = int(
            connection.execute("PRAGMA user_version").fetchone()[0]
        )
    except sqlite3.Error:
        return False
    if row is None:
        return False
    table_names = _user_table_names(connection)
    if not (
        str(row[0]) == str(handle.store_id)
        and str(row[1]) == SAFE01_SCHEMA_VERSION
        and int(row[2]) == SAFE01_MIGRATION_VERSION
        and int(row[3]) == 1
        and str(row[4])
        == _fence_fingerprint(
            tuple(table for table in table_names if table not in _SAFE01_METADATA_TABLES)
        )
        and sqlite_user_version == SAFE01_SQLITE_USER_VERSION
    ):
        return False
    return _safe01_trigger_sets_are_valid(connection, table_names, str(row[0]))


def store_handle_matches_fence(
    connection: sqlite3.Connection,
    handle: StoreHandle,
) -> bool:
    """Expose the conservative SAFE01 identity check to additive migrations."""

    return _store_handle_matches_fence(connection, handle)


def _register_migration_writer(
    connection: sqlite3.Connection,
    store_id: str,
) -> None:
    def writer(expected_schema: Any, expected_store_id: Any) -> int:
        return int(
            str(expected_schema) == SAFE01_SCHEMA_VERSION
            and str(expected_store_id) == str(store_id)
        )

    connection.create_function("psy_safe01_writer", 2, writer)


def _verify_fence(version: _ManifestVersion) -> None:
    report = _inspect_store(version)
    if report.fence_status != "installed":
        raise Safe01MigrationError(
            f"版本库 {version.version_id} 写保护安装不完整：{report.fence_status}"
        )
    if report.sqlite_user_version != SAFE01_SQLITE_USER_VERSION:
        raise Safe01MigrationError(f"版本库 {version.version_id} schema版本未更新")
    connection = sqlite3.connect(
        f"{version.database_path.as_uri()}?mode=ro", uri=True, timeout=10
    )
    try:
        connection.execute("PRAGMA query_only = ON")
        valid = _safe01_trigger_sets_are_valid(
            connection,
            report.table_names,
            version.version_id,
        )
    finally:
        connection.close()
    if not valid:
        raise Safe01MigrationError(
            f"版本库 {version.version_id} 写保护触发器覆盖或定义不完整"
        )


def _fence_status(
    connection: sqlite3.Connection,
    version_id: str,
    table_names: tuple[str, ...],
    sqlite_user_version: int,
) -> tuple[str, int]:
    if "safe01_write_fence" not in table_names:
        return "not_installed", 0
    try:
        row = connection.execute(
            """
            SELECT store_id, schema_version, migration_version,
                   fence_installed, fence_fingerprint, business_write_count
            FROM safe01_write_fence WHERE id = 1
            """
        ).fetchone()
    except sqlite3.Error:
        return "incomplete", 0
    if row is None:
        return "incomplete", 0
    if (
        str(row[0]) != str(version_id)
        or str(row[1]) != SAFE01_SCHEMA_VERSION
        or int(row[2]) != SAFE01_MIGRATION_VERSION
        or int(row[3]) != 1
        or str(row[4])
        != _fence_fingerprint(
            tuple(
                table
                for table in table_names
                if table not in _SAFE01_METADATA_TABLES
            )
        )
        or sqlite_user_version != SAFE01_SQLITE_USER_VERSION
    ):
        return "mismatch", int(row[5] or 0)
    if not _safe01_trigger_sets_are_valid(connection, table_names, version_id):
        return "incomplete", int(row[5] or 0)
    return "installed", int(row[5] or 0)


def _safe01_trigger_sets_are_valid(
    connection: sqlite3.Connection,
    table_names: tuple[str, ...],
    version_id: str,
) -> bool:
    fence_triggers = _trigger_definitions(connection, "safe01_write_fence_%")
    business_triggers = _trigger_definitions(connection, "safe01_business_write_%")
    expected_fence_names = {
        _trigger_name("safe01_write_fence", table, action)
        for table in table_names
        for action in ("insert", "update", "delete")
    }
    expected_business_names = {
        _trigger_name("safe01_business_write", table, action)
        for table in table_names
        if table not in _SAFE01_METADATA_TABLES
        for action in ("insert", "update", "delete")
    }
    if (
        set(fence_triggers) != expected_fence_names
        or set(business_triggers) != expected_business_names
    ):
        return False
    for table in table_names:
        for action in ("insert", "update", "delete"):
            trigger = fence_triggers[_trigger_name("safe01_write_fence", table, action)]
            if not _is_fence_trigger(trigger, table, action, version_id):
                return False
        if table in _SAFE01_METADATA_TABLES:
            continue
        for action in ("insert", "update", "delete"):
            trigger = business_triggers[
                _trigger_name("safe01_business_write", table, action)
            ]
            if not _is_business_write_trigger(trigger, table, action):
                return False
    return True


def _trigger_definitions(
    connection: sqlite3.Connection,
    name_pattern: str,
) -> dict[str, tuple[str, str]]:
    return {
        str(row[0]): (str(row[1]), str(row[2] or ""))
        for row in connection.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master "
            "WHERE type = 'trigger' AND name LIKE ?",
            (name_pattern,),
        ).fetchall()
    }


def _is_fence_trigger(
    definition: tuple[str, str],
    table_name: str,
    action: str,
    version_id: str,
) -> bool:
    trigger_table, sql = definition
    normalized = " ".join(sql.upper().split())
    header = normalized.partition(" BEGIN ")[0]
    return (
        trigger_table == table_name
        and f"BEFORE {action.upper()}" in normalized
        and " WHEN " not in f" {header} "
        and "WHEN PSY_SAFE01_WRITER(" in normalized
        and "<> 1" in normalized
        and "THEN RAISE(ABORT" in normalized
        and _quote_literal(SAFE01_SCHEMA_VERSION).upper() in normalized
        and _quote_literal(version_id).upper() in normalized
    )


def _is_business_write_trigger(
    definition: tuple[str, str],
    table_name: str,
    action: str,
) -> bool:
    trigger_table, sql = definition
    normalized = " ".join(sql.upper().split())
    header = normalized.partition(" BEGIN ")[0]
    return (
        trigger_table == table_name
        and f"AFTER {action.upper()}" in normalized
        and " WHEN " not in f" {header} "
        and "UPDATE SAFE01_WRITE_FENCE" in normalized
        and "BUSINESS_WRITE_COUNT = BUSINESS_WRITE_COUNT + 1" in normalized
        and "WHERE ID = 1" in normalized
    )


def _source_integrity(
    connection: sqlite3.Connection,
    table_names: tuple[str, ...],
) -> str:
    if "source_archive_identities" not in table_names:
        return "missing"
    duplicate_count = int(
        connection.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT user_id, archive_identity
                FROM source_archive_identities
                GROUP BY user_id, archive_identity
                HAVING COUNT(*) > 1
            )
            """
        ).fetchone()[0]
    )
    return "ok" if duplicate_count == 0 else "duplicate_identity"


def _schema_errors(
    connection: sqlite3.Connection,
    table_names: tuple[str, ...],
) -> list[str]:
    errors: list[str] = []
    required_tables = {
        **_LEGACY_REQUIRED_COLUMNS,
        **_SAFE01_REQUIRED_COLUMNS,
    }
    for table_name, required_columns in required_tables.items():
        if table_name not in table_names:
            continue
        actual_columns = {
            str(row[1])
            for row in connection.execute(
                f"PRAGMA table_info({_quote_identifier(table_name)})"
            ).fetchall()
        }
        missing = sorted(required_columns - actual_columns)
        if missing:
            errors.append(f"{table_name}缺少字段: {', '.join(missing)}")
    for table_name, required_indexes in _SAFE01_REQUIRED_INDEXES.items():
        if table_name not in table_names:
            continue
        actual_indexes = {
            str(row[1])
            for row in connection.execute(
                f"PRAGMA index_list({_quote_identifier(table_name)})"
            ).fetchall()
        }
        missing_indexes = sorted(required_indexes - actual_indexes)
        if missing_indexes:
            errors.append(
                f"{table_name}缺少索引: {', '.join(missing_indexes)}"
            )
        for index_name, expected_signature in _SAFE01_REQUIRED_INDEX_COLUMNS[
            table_name
        ].items():
            if index_name not in actual_indexes:
                continue
            actual_signature = _index_signature(connection, index_name)
            if actual_signature != expected_signature:
                errors.append(
                    f"{table_name}索引{index_name}定义不符合要求"
                )
    return errors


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


def _ensure_safe01_indexes(connection: sqlite3.Connection) -> None:
    for table_name, indexes in _SAFE01_REQUIRED_INDEX_COLUMNS.items():
        for index_name, expected_signature in indexes.items():
            actual_indexes = {
                str(row[1])
                for row in connection.execute(
                    f"PRAGMA index_list({_quote_identifier(table_name)})"
                ).fetchall()
            }
            if index_name in actual_indexes:
                if _index_signature(connection, index_name) == expected_signature:
                    continue
                connection.execute(f"DROP INDEX {_quote_identifier(index_name)}")
            columns = ", ".join(
                f"{_quote_identifier(column)}{' DESC' if descending else ''}"
                for column, descending in expected_signature
            )
            connection.execute(
                f"CREATE INDEX {_quote_identifier(index_name)} ON "
                f"{_quote_identifier(table_name)} ({columns})"
            )


def _count_rows(connection: sqlite3.Connection, table_name: str) -> int:
    try:
        return int(
            connection.execute(
                f"SELECT COUNT(*) FROM {_quote_identifier(table_name)}"
            ).fetchone()[0]
        )
    except sqlite3.OperationalError:
        return 0


def _user_table_names(connection: sqlite3.Connection) -> tuple[str, ...]:
    return tuple(
        str(row[0])
        for row in connection.execute(
            """
            SELECT name FROM sqlite_master
            WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
            ORDER BY name
            """
        ).fetchall()
    )


def _drop_fence_triggers(connection: sqlite3.Connection) -> None:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'trigger'"
    ).fetchall()
    for row in rows:
        name = str(row[0])
        if name.startswith(_SAFE01_TRIGGER_PREFIXES) or name.startswith(
            ("safe01_write_fence", "safe01_business_write")
        ):
            connection.execute(f"DROP TRIGGER {_quote_identifier(name)}")


def _install_fence_triggers(
    connection: sqlite3.Connection,
    table_names: tuple[str, ...],
    store_id: str,
) -> None:
    for table in table_names:
        for action in ("insert", "update", "delete"):
            trigger_name = _trigger_name("safe01_write_fence", table, action)
            operation = action.upper()
            connection.execute(
                f"""
                CREATE TRIGGER {_quote_identifier(trigger_name)}
                BEFORE {operation} ON {_quote_identifier(table)}
                BEGIN
                    SELECT CASE
                        WHEN psy_safe01_writer(
                            {_quote_literal(SAFE01_SCHEMA_VERSION)},
                            {_quote_literal(store_id)}
                        ) <> 1
                        THEN RAISE(ABORT, {_quote_literal('SAFE01 write fence: store identity mismatch')})
                    END;
                END
                """
            )
        if table in _SAFE01_METADATA_TABLES:
            continue
        for action in ("insert", "update", "delete"):
            trigger_name = _trigger_name("safe01_business_write", table, action)
            operation = action.upper()
            connection.execute(
                f"""
                CREATE TRIGGER {_quote_identifier(trigger_name)}
                AFTER {operation} ON {_quote_identifier(table)}
                BEGIN
                    UPDATE safe01_write_fence
                    SET business_write_count = business_write_count + 1,
                        last_business_write_at = CURRENT_TIMESTAMP
                    WHERE id = 1;
                END
                """
            )


def refresh_store_handle_fence(
    connection: sqlite3.Connection,
    handle: StoreHandle,
) -> bool:
    """Rebind a fence; join an existing additive migration transaction if any."""

    try:
        row = connection.execute(
            """
            SELECT store_id, schema_version, migration_version,
                   fence_installed
            FROM safe01_write_fence WHERE id = 1
            """
        ).fetchone()
    except sqlite3.Error:
        return False
    if row is None or not (
        str(row[0]) == str(handle.store_id)
        and str(row[1]) == SAFE01_SCHEMA_VERSION
        and int(row[2]) == SAFE01_MIGRATION_VERSION
        and int(row[3]) == 1
    ):
        return False

    _register_migration_writer(connection, handle.store_id)
    owns_transaction = not connection.in_transaction
    if owns_transaction:
        connection.execute("BEGIN IMMEDIATE")
    try:
        _drop_fence_triggers(connection)
        table_names = _user_table_names(connection)
        business_tables = tuple(
            table for table in table_names if table not in _SAFE01_METADATA_TABLES
        )
        fingerprint = _fence_fingerprint(business_tables)
        now = _utc_now_text()
        connection.execute(
            """
            UPDATE safe01_write_fence
            SET fence_fingerprint = ?, last_verified_at = ?
            WHERE id = 1
            """,
            (fingerprint, now),
        )
        connection.execute(
            """
            UPDATE safe01_migration_history
            SET fence_fingerprint = ?, applied_at = ?
            WHERE migration_version = ?
            """,
            (fingerprint, now, SAFE01_MIGRATION_VERSION),
        )
        _install_fence_triggers(connection, table_names, handle.store_id)
        if owns_transaction:
            connection.commit()
    except BaseException:
        if owns_transaction:
            connection.rollback()
        raise
    return True


def _fence_fingerprint(business_tables: tuple[str, ...]) -> str:
    payload = "\n".join(business_tables).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _trigger_name(prefix: str, table_name: str, action: str) -> str:
    digest = hashlib.sha256(table_name.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}_{action}"


def _quote_identifier(value: str) -> str:
    return '"' + str(value).replace('"', '""') + '"'


def _quote_literal(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _resolve_under_root(value: str | Path, root: Path, label: str) -> Path:
    candidate = Path(value).expanduser()
    if candidate.is_absolute():
        raise ValueError(f"{label}必须使用相对路径: {value}")
    if ".." in candidate.parts:
        raise ValueError(f"{label}路径越界：不允许包含父级路径: {value}")
    resolved = (root / candidate).resolve()
    if resolved == root or root not in resolved.parents:
        raise ValueError(f"{label}路径越界: {resolved}")
    return resolved


def _assert_isolated_root(source: Path, destination: Path) -> None:
    if destination == source or source in destination.parents or destination in source.parents:
        raise ValueError(f"目标目录必须与源目录隔离: {destination}")


def _backup_sqlite_database(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    source_connection = sqlite3.connect(
        f"{source.as_uri()}?mode=ro", uri=True, timeout=10
    )
    target_connection = sqlite3.connect(target, timeout=10)
    try:
        source_connection.execute("PRAGMA query_only = ON")
        source_connection.backup(target_connection)
    finally:
        target_connection.close()
        source_connection.close()


def _sidecar_validation(path: Path) -> tuple[bool, dict[str, Any]]:
    """Record source WAL/SHM state without treating it as a second snapshot."""

    if path.exists() and not path.is_file():
        raise Safe01MigrationError(f"SQLite附属文件不是普通文件: {path}")
    if not path.is_file():
        return False, {"status": "not_present"}
    return True, {
        "status": "source_observed",
        "sha256": _sha256_file(path),
    }


def _validate_backup_artifacts(
    metadata: dict[str, Any],
    *,
    source: Path,
    manifest_name: str,
    database_paths: list[str],
) -> dict[tuple[str, str], dict[str, Any]]:
    raw_artifacts = metadata.get("artifacts")
    if not isinstance(raw_artifacts, list) or not raw_artifacts:
        raise Safe01MigrationError("SAFE01备份缺少对象校验清单")

    expected = {("manifest", manifest_name)}
    for database_path in database_paths:
        expected.add(("database", database_path))
        expected.add(("database-wal", f"{database_path}-wal"))
        expected.add(("database-shm", f"{database_path}-shm"))

    artifacts: dict[tuple[str, str], dict[str, Any]] = {}
    for item in raw_artifacts:
        if not isinstance(item, dict):
            raise Safe01MigrationError("SAFE01备份对象清单包含无效项")
        kind = item.get("kind")
        relative_path = item.get("relative_path")
        validation = item.get("validation")
        if (
            not isinstance(kind, str)
            or not isinstance(relative_path, str)
            or not relative_path.strip()
            or type(item.get("required")) is not bool
            or type(item.get("present")) is not bool
            or not isinstance(validation, dict)
            or not isinstance(validation.get("status"), str)
            or not validation["status"].strip()
        ):
            raise Safe01MigrationError("SAFE01备份对象缺少路径、存在性或校验结果")
        key = (kind, relative_path)
        if key in artifacts:
            raise Safe01MigrationError("SAFE01备份对象清单存在重复项")
        _resolve_under_root(relative_path, source, "SAFE01备份对象")
        if kind in {"manifest", "database"}:
            if (
                item["required"] is not True
                or item["present"] is not True
                or validation["status"] != "ok"
                or not isinstance(validation.get("sha256"), str)
                or not validation["sha256"].strip()
                or not (_resolve_under_root(relative_path, source, "SAFE01备份对象")).is_file()
            ):
                raise Safe01MigrationError("SAFE01备份必需对象校验失败")
        elif kind in {"database-wal", "database-shm"}:
            if (
                item["required"] is not False
                or item.get("captured_by") != "sqlite_backup_committed_state"
                or validation["status"]
                not in {"not_present", "source_observed"}
                or (
                    validation["status"] == "source_observed"
                    and not isinstance(validation.get("sha256"), str)
                )
            ):
                raise Safe01MigrationError("SAFE01备份WAL/SHM校验结果无效")
        else:
            raise Safe01MigrationError(f"SAFE01备份对象类型不受支持: {kind}")
        artifacts[key] = item

    if set(artifacts) != expected:
        raise Safe01MigrationError("SAFE01备份对象清单与manifest不一致")
    manifest_artifact = artifacts[("manifest", manifest_name)]
    if manifest_artifact["validation"].get("sha256") != metadata.get(
        "manifest_sha256"
    ):
        raise Safe01MigrationError("SAFE01备份manifest对象校验不一致")
    return artifacts


def _assert_sqlite_integrity(database_path: Path) -> None:
    connection = sqlite3.connect(
        f"{database_path.as_uri()}?mode=ro", uri=True, timeout=10
    )
    try:
        connection.execute("PRAGMA query_only = ON")
        result = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
    finally:
        connection.close()
    if result != "ok":
        raise Safe01MigrationError(
            f"SQLite完整性校验失败: {database_path}: {result}"
        )


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _remove_stale_freeze_marker(path: Path) -> bool:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return False
    pid = payload.get("pid") if isinstance(payload, dict) else None
    if type(pid) is not int or _process_is_alive(pid):
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        return True
    return True


def _process_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        process_query_limited_information = 0x1000
        still_active = 259
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(
            process_query_limited_information,
            False,
            pid,
        )
        if not handle:
            return ctypes.get_last_error() == 5
        exit_code = wintypes.DWORD()
        try:
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return True
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as exc:
        return exc.errno in {1, 13}
    return True


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relative_path(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _new_version_id(versions: list[_ManifestVersion]) -> str:
    existing = {item.version_id for item in versions}
    while True:
        candidate = f"v-{uuid4().hex[:12]}"
        if candidate not in existing:
            return candidate


def _version_name(value: Any, *, fallback: str = "") -> str:
    text = str(value or "").strip()[:80]
    if text:
        return text
    if fallback:
        return fallback[:80]
    return f"新记忆库 {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M')}"


def _utc_now_text() -> str:
    return datetime.now(timezone.utc).isoformat()
