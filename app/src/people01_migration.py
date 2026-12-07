"""PEOPLE01 person-contract migration for every registered SQLite store.

The migration is separate from SAFE01. It keeps the existing SAFE01 fence and
business history intact while adding the person JSON contract in one
transaction per store. There is no cross-file atomicity claim: a failed store
is recorded in the sidecar and normal writes remain fail-closed until the
migration is resumed or the backup is restored.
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
from threading import RLock
from typing import Any, Callable, Iterator
from uuid import uuid4

from .enums import MemoryType
from .people01_contract import (
    PEOPLE01_MIGRATION_VERSION,
    PEOPLE01_SCHEMA_VERSION,
    normalize_person_memory_payload,
)
from .safe01_migration import Safe01ServiceGate, _remove_stale_freeze_marker


PEOPLE01_STATE_VERSION = 1
_CATALOG_VERSION = 1


class People01MigrationError(RuntimeError):
    """The PEOPLE01 migration cannot safely continue."""


class People01MigrationPreconditionError(People01MigrationError):
    """A required manifest, freeze, backup, or database precondition failed."""


class People01ServiceBlockedError(People01MigrationError):
    """Normal writes must remain blocked while PEOPLE01 is incomplete."""


@dataclass(frozen=True, slots=True)
class _People01Store:
    version_id: str
    name: str
    database_path: Path
    created_at: str


@dataclass(frozen=True, slots=True)
class People01StoreReport:
    version_id: str
    database_path: Path
    memory_count: int
    edge_count: int
    person_count: int
    legacy_person_count: int
    change_count: int
    integrity_check: str
    errors: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.integrity_check == "ok" and not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "version_id": self.version_id,
            "database_path": str(self.database_path),
            "memory_count": self.memory_count,
            "edge_count": self.edge_count,
            "person_count": self.person_count,
            "legacy_person_count": self.legacy_person_count,
            "change_count": self.change_count,
            "integrity_check": self.integrity_check,
            "errors": list(self.errors),
        }


@dataclass(frozen=True, slots=True)
class People01DryRunReport:
    manifest_path: Path
    active_version_id: str
    stores: tuple[People01StoreReport, ...]
    errors: tuple[str, ...] = ()
    manifest_migration_version: int | None = None

    @property
    def ok(self) -> bool:
        return not self.errors and all(store.ok for store in self.stores)

    def require_valid(self) -> "People01DryRunReport":
        if self.ok:
            return self
        details = [*self.errors]
        details.extend(
            f"版本库 {store.version_id}: {error}"
            for store in self.stores
            for error in store.errors
        )
        raise People01MigrationPreconditionError(
            "PEOPLE01 dry-run 未通过：" + "；".join(details or ["未知错误"])
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "manifest_path": str(self.manifest_path),
            "active_version_id": self.active_version_id,
            "manifest_migration_version": self.manifest_migration_version,
            "ok": self.ok,
            "stores": [store.to_dict() for store in self.stores],
            "errors": list(self.errors),
        }


@dataclass(frozen=True, slots=True)
class People01Backup:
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
class People01MigrationResult:
    status: str
    report: People01DryRunReport
    backup: People01Backup

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "report": self.report.to_dict(),
            "backup": self.backup.to_dict(),
        }


class People01ServiceGate:
    """Read the PEOPLE01 sidecar before allowing normal catalog writes."""

    def __init__(self, manifest_path: str | Path) -> None:
        self.manifest_path = Path(manifest_path).expanduser().resolve()
        self.state_path = self.manifest_path.with_name(
            f"{self.manifest_path.stem}.people01.json"
        )
        self.freeze_path = self.manifest_path.with_name(
            f".{self.manifest_path.name}.people01.freeze"
        )

    @classmethod
    def from_database(cls, database_path: str | Path) -> "People01ServiceGate":
        database = Path(database_path).expanduser().resolve()
        return cls(database.with_name(f"{database.stem}.versions.json"))

    def state(self) -> dict[str, Any] | None:
        if not self.state_path.exists():
            return None
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return {"status": "invalid", "error": "PEOPLE01状态文件无法读取"}
        return payload if isinstance(payload, dict) else {"status": "invalid"}

    def blocks_writes(self) -> bool:
        if self.freeze_path.exists():
            return True
        payload = self.state()
        if payload is None:
            return self._manifest_state() not in {"missing", "not_installed"}
        if payload.get("status") != "ready":
            return True
        return not self._ready_state_matches(payload)

    def is_ready(self) -> bool:
        payload = self.state()
        return bool(
            payload
            and payload.get("status") == "ready"
            and self._ready_state_matches(payload)
        )

    def assert_writable(self) -> None:
        if not self.blocks_writes():
            return
        payload = self.state() or {}
        if payload.get("status") == "failed":
            raise People01ServiceBlockedError(
                "PEOPLE01迁移未完成，普通写入已关闭；请从原备份恢复或继续迁移"
            )
        raise People01ServiceBlockedError(
            "PEOPLE01迁移或写入冻结正在进行，普通写入暂时关闭"
        )

    @contextmanager
    def freeze_barrier(self) -> Iterator[None]:
        # SAFE01 and PEOPLE01 share the process-local barrier so a write cannot
        # enter either migration window after the other one has started.
        with Safe01ServiceGate(self.manifest_path).freeze_barrier():
            yield

    def _manifest_state(self) -> str:
        if not self.manifest_path.exists():
            return "missing"
        try:
            payload = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return "invalid"
        if not isinstance(payload, dict):
            return "invalid"
        schema = payload.get("people01_schema_version")
        version = payload.get("people01_migration_version")
        if schema is None and version is None:
            return "not_installed"
        if schema == PEOPLE01_SCHEMA_VERSION and version == PEOPLE01_MIGRATION_VERSION:
            return "installed"
        return "invalid"

    def _ready_state_matches(self, payload: dict[str, Any]) -> bool:
        return bool(
            payload.get("version") == PEOPLE01_STATE_VERSION
            and payload.get("migration_version") == PEOPLE01_MIGRATION_VERSION
            and payload.get("schema_version") == PEOPLE01_SCHEMA_VERSION
            and isinstance(payload.get("active_version_id"), str)
            and bool(payload.get("active_version_id", "").strip())
            and isinstance(payload.get("backup_root"), str)
            and bool(payload.get("backup_root", "").strip())
            and self._manifest_state() == "installed"
        )


class People01Migrator:
    """Migrate every SQLite file named by one version manifest."""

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
        self.service_gate = People01ServiceGate(self.manifest_path)
        self._lock = RLock()

    @contextmanager
    def freeze_writes(self) -> Iterator[None]:
        """Freeze all in-process writes and expose a process-visible marker."""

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

    def dry_run(self) -> People01DryRunReport:
        try:
            active_id, stores, manifest = self._load_manifest()
        except (OSError, TypeError, ValueError, People01MigrationError) as exc:
            return People01DryRunReport(
                manifest_path=self.manifest_path,
                active_version_id="",
                stores=(),
                errors=(str(exc),),
            )

        reports: list[People01StoreReport] = []
        errors: list[str] = []
        for store in stores:
            try:
                report = self._inspect_store(store)
            except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
                report = People01StoreReport(
                    version_id=store.version_id,
                    database_path=store.database_path,
                    memory_count=0,
                    edge_count=0,
                    person_count=0,
                    legacy_person_count=0,
                    change_count=0,
                    integrity_check="error",
                    errors=(str(exc),),
                )
            reports.append(report)
            if not report.ok:
                errors.extend(
                    f"版本库 {store.version_id}: {error}" for error in report.errors
                )
        raw_version = manifest.get("people01_migration_version")
        migration_version = raw_version if type(raw_version) is int else None
        return People01DryRunReport(
            manifest_path=self.manifest_path,
            active_version_id=active_id,
            stores=tuple(reports),
            errors=tuple(errors),
            manifest_migration_version=migration_version,
        )

    def backup(self, destination_root: str | Path) -> People01Backup:
        """Create an isolated consistent backup while writes are frozen."""

        self._require_frozen()
        report = self.dry_run().require_valid()
        destination = Path(destination_root).expanduser().resolve()
        _assert_isolated_root(self.manifest_path.parent, destination)
        if destination.exists():
            raise FileExistsError(f"备份目标已存在: {destination}")
        staging = destination.with_name(f".{destination.name}.people01-staging")
        if staging.exists():
            raise FileExistsError(f"备份 staging 目录已存在: {staging}")

        relative_manifest = self.manifest_path.relative_to(self.manifest_path.parent)
        metadata_path = staging / ".people01-backup.json"
        try:
            staging.mkdir(parents=True)
            target_manifest = staging / relative_manifest
            shutil.copy2(self.manifest_path, target_manifest)
            artifacts: list[dict[str, Any]] = []
            manifest_sha256 = _sha256_file(self.manifest_path)
            artifacts.append(
                {
                    "kind": "manifest",
                    "relative_path": relative_manifest.as_posix(),
                    "sha256": manifest_sha256,
                }
            )
            database_paths: list[Path] = []
            version_metadata: list[dict[str, Any]] = []
            for store in report.stores:
                relative_database = store.database_path.relative_to(
                    self.manifest_path.parent
                )
                target_database = staging / relative_database
                _backup_sqlite_database(store.database_path, target_database)
                _assert_sqlite_integrity(target_database)
                database_paths.append(target_database)
                database_sha256 = _sha256_file(target_database)
                artifacts.append(
                    {
                        "kind": "database",
                        "relative_path": relative_database.as_posix(),
                        "sha256": database_sha256,
                    }
                )
                version_metadata.append(
                    {
                        "id": store.version_id,
                        "database_path": relative_database.as_posix(),
                        "sha256": database_sha256,
                    }
                )
            metadata = {
                "version": 1,
                "kind": "people01",
                "created_at": _utc_now_text(),
                "manifest_name": relative_manifest.as_posix(),
                "manifest_sha256": manifest_sha256,
                "active_version_id": report.active_version_id,
                "artifacts": artifacts,
                "versions": version_metadata,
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

        return People01Backup(
            root=destination,
            manifest_path=destination / relative_manifest,
            metadata_path=destination / metadata_path.name,
            database_paths=tuple(
                destination / path.relative_to(staging) for path in database_paths
            ),
        )

    def apply(
        self,
        *,
        backup_root: str | Path,
        failure_injector: Callable[[str], None] | None = None,
    ) -> People01MigrationResult:
        """Apply the contract one store at a time and publish readiness last."""

        self._require_frozen()
        report = self.dry_run().require_valid()
        requested_backup_root = Path(backup_root).expanduser().resolve()
        state = self.service_gate.state() or {}
        if self.service_gate.is_ready():
            recorded = Path(str(state.get("backup_root"))).expanduser().resolve()
            if recorded != requested_backup_root:
                raise People01MigrationError(
                    "PEOPLE01已完成升级，必须继续使用就绪状态登记的原始备份"
                )
            backup = _validate_backup_root(requested_backup_root)
            return People01MigrationResult(status="ready", report=report, backup=backup)

        with self._lock:
            completed_stores = [
                str(value)
                for value in state.get("completed_stores", [])
                if isinstance(value, str)
            ]
            self._write_state(
                {
                    "version": PEOPLE01_STATE_VERSION,
                    "status": "upgrading",
                    "started_at": _utc_now_text(),
                    "active_version_id": report.active_version_id,
                    "completed_stores": completed_stores,
                }
            )
            backup: People01Backup | None = None
            try:
                recorded_backup = state.get("backup_root")
                if recorded_backup:
                    if Path(str(recorded_backup)).expanduser().resolve() != requested_backup_root:
                        raise People01MigrationError(
                            "失败迁移登记的备份路径与本次请求不一致"
                        )
                    backup = self._reuse_backup(requested_backup_root)
                else:
                    backup = self._prepare_initial_backup(requested_backup_root)
                started_at = state.get("started_at") or _utc_now_text()
                self._write_state(
                    {
                        "version": PEOPLE01_STATE_VERSION,
                        "status": "upgrading",
                        "started_at": started_at,
                        "active_version_id": report.active_version_id,
                        "backup_root": str(backup.root),
                        "completed_stores": completed_stores,
                    }
                )
                invariants = {
                    store.version_id: _store_invariants(store.database_path)
                    for store in self._load_manifest()[1]
                }
                for store in self._load_manifest()[1]:
                    if store.version_id in completed_stores:
                        continue
                    if failure_injector is not None:
                        failure_injector(store.version_id)
                    self._migrate_store(
                        store,
                        expected_invariants=invariants[store.version_id],
                    )
                    completed_stores.append(store.version_id)
                    self._write_state(
                        {
                            "version": PEOPLE01_STATE_VERSION,
                            "status": "upgrading",
                            "started_at": started_at,
                            "active_version_id": report.active_version_id,
                            "backup_root": str(backup.root),
                            "completed_stores": completed_stores,
                        }
                    )

                final_report = self.dry_run().require_valid()
                if any(store.legacy_person_count for store in final_report.stores):
                    raise People01MigrationError("迁移后仍存在未规范化人物记录")
                current_manifest = self._load_manifest()[2]
                _atomic_write_json(
                    self.manifest_path,
                    {
                        **current_manifest,
                        "people01_schema_version": PEOPLE01_SCHEMA_VERSION,
                        "people01_migration_version": PEOPLE01_MIGRATION_VERSION,
                    },
                )
                final_report = self.dry_run().require_valid()
                self._write_state(
                    {
                        "version": PEOPLE01_STATE_VERSION,
                        "status": "ready",
                        "migration_version": PEOPLE01_MIGRATION_VERSION,
                        "schema_version": PEOPLE01_SCHEMA_VERSION,
                        "active_version_id": final_report.active_version_id,
                        "ready_at": _utc_now_text(),
                        "backup_root": str(backup.root),
                        "completed_stores": completed_stores,
                    }
                )
                return People01MigrationResult(
                    status="ready",
                    report=final_report,
                    backup=backup,
                )
            except BaseException as exc:
                failure_state = {
                    "version": PEOPLE01_STATE_VERSION,
                    "status": "failed",
                    "failed_at": _utc_now_text(),
                    "error": str(exc),
                    "completed_stores": completed_stores,
                }
                if backup is not None:
                    failure_state["backup_root"] = str(backup.root)
                self._write_state(failure_state)
                if isinstance(exc, People01MigrationError):
                    raise
                raise People01MigrationError(f"PEOPLE01迁移失败：{exc}") from exc

    def restore_backup(
        self,
        backup_root: str | Path,
        destination_root: str | Path,
    ) -> People01Backup:
        """Restore a validated backup into a new isolated root."""

        return restore_people01_backup(backup_root, destination_root)

    def _migrate_store(
        self,
        store: _People01Store,
        *,
        expected_invariants: tuple[Any, ...],
    ) -> int:
        connection = sqlite3.connect(store.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        safe01_fenced = _has_safe01_fence(connection)
        if safe01_fenced:
            from .safe01_migration import _register_migration_writer

            _register_migration_writer(connection, store.version_id)
        changed_count = 0
        try:
            connection.execute("BEGIN IMMEDIATE")
            before = _store_invariants(connection)
            if before != expected_invariants:
                raise People01MigrationError(
                    f"版本库 {store.version_id} 在冻结期间发生业务变化，拒绝继续"
                )
            trigger_tables: tuple[str, ...] = ()
            if safe01_fenced:
                from .safe01_migration import _drop_fence_triggers, _user_table_names

                _drop_fence_triggers(connection)
                trigger_tables = _user_table_names(connection)
            rows = connection.execute(
                """
                SELECT id, content_json
                FROM memories
                WHERE memory_type = ?
                ORDER BY id
                """,
                (MemoryType.PERSON.value,),
            ).fetchall()
            for row in rows:
                try:
                    raw = json.loads(row["content_json"])
                except (TypeError, ValueError) as exc:
                    raise People01MigrationError(
                        f"版本库 {store.version_id} 人物 {row['id']} JSON 无法读取"
                    ) from exc
                normalized, changed = normalize_person_memory_payload(
                    raw,
                    legacy="card_state" not in raw,
                )
                if not changed:
                    continue
                connection.execute(
                    "UPDATE memories SET content_json = ? WHERE id = ?",
                    (
                        json.dumps(
                            normalized,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                        row["id"],
                    ),
                )
                changed_count += 1
            if safe01_fenced:
                from .safe01_migration import _install_fence_triggers

                _install_fence_triggers(connection, trigger_tables, store.version_id)
            after = _store_invariants(connection)
            if after[0] != before[0] or after[1] != before[1]:
                raise People01MigrationError(
                    f"版本库 {store.version_id} 迁移改变了业务时间戳或业务历史"
                )
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()
        _assert_sqlite_integrity(store.database_path)
        return changed_count

    def _inspect_store(self, store: _People01Store) -> People01StoreReport:
        connection = sqlite3.connect(
            f"{store.database_path.as_uri()}?mode=ro", uri=True, timeout=10
        )
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA query_only = ON")
            integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
            memory_count = int(
                connection.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            )
            edge_count = int(
                connection.execute("SELECT COUNT(*) FROM graph_edges").fetchone()[0]
            )
            rows = connection.execute(
                """
                SELECT id, content_json
                FROM memories
                WHERE memory_type = ?
                ORDER BY id
                """,
                (MemoryType.PERSON.value,),
            ).fetchall()
            legacy_count = 0
            change_count = 0
            errors: list[str] = []
            if integrity != "ok":
                errors.append(f"SQLite完整性校验失败: {integrity}")
            for row in rows:
                try:
                    raw = json.loads(row["content_json"])
                    _, changed = normalize_person_memory_payload(
                        raw,
                        legacy="card_state" not in raw,
                    )
                except (TypeError, ValueError) as exc:
                    errors.append(f"人物 {row['id']}: {exc}")
                    continue
                if "card_state" not in raw:
                    legacy_count += 1
                if changed:
                    change_count += 1
            return People01StoreReport(
                version_id=store.version_id,
                database_path=store.database_path,
                memory_count=memory_count,
                edge_count=edge_count,
                person_count=len(rows),
                legacy_person_count=legacy_count,
                change_count=change_count,
                integrity_check=integrity,
                errors=tuple(errors),
            )
        finally:
            connection.close()

    def _load_manifest(self) -> tuple[str, list[_People01Store], dict[str, Any]]:
        if not self.manifest_path.is_file():
            raise FileNotFoundError(f"版本清单不存在: {self.manifest_path}")
        try:
            payload = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError) as exc:
            raise ValueError(f"版本清单无法读取: {self.manifest_path}") from exc
        if not isinstance(payload, dict) or payload.get("version") != _CATALOG_VERSION:
            raise ValueError("版本清单版本不受支持")
        active_id = payload.get("active_version_id")
        raw_versions = payload.get("versions")
        if not isinstance(active_id, str) or not active_id.strip():
            raise ValueError("版本清单缺少 active_version_id")
        if not isinstance(raw_versions, list) or not raw_versions:
            raise ValueError("版本清单缺少 versions 列表")
        root = self.manifest_path.parent
        stores: list[_People01Store] = []
        seen_ids: set[str] = set()
        seen_paths: set[Path] = set()
        for raw in raw_versions:
            if not isinstance(raw, dict):
                raise ValueError("版本清单包含无效版本项")
            version_id = str(raw.get("id") or "").strip()
            raw_path = raw.get("database_path")
            if not version_id or not isinstance(raw_path, str) or not raw_path.strip():
                raise ValueError("版本清单版本缺少 id 或 database_path")
            if version_id in seen_ids:
                raise ValueError(f"版本清单重复引用版本 ID: {version_id}")
            database_path = _resolve_under_root(raw_path, root, "版本库")
            if database_path in seen_paths:
                raise ValueError(f"版本清单重复引用版本库: {database_path}")
            if not database_path.is_file():
                raise FileNotFoundError(f"版本库不存在: {database_path}")
            stores.append(
                _People01Store(
                    version_id=version_id,
                    name=str(raw.get("name") or version_id).strip()[:80],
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
            store.database_path for store in stores if store.version_id == "default"
        )
        if default_path != self.database_path:
            raise ValueError("活动主库路径与 default 版本不一致")
        return active_id.strip(), stores, payload

    def _create_freeze_marker(self) -> None:
        payload = {
            "version": PEOPLE01_STATE_VERSION,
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
                raise People01MigrationPreconditionError(
                    "已有PEOPLE01写入冻结"
                ) from exc

    def _prepare_initial_backup(self, backup_root: str | Path) -> People01Backup:
        """Adopt a valid interrupted backup before creating a new one."""

        destination = Path(backup_root).expanduser().resolve()
        _assert_isolated_root(self.manifest_path.parent, destination)
        if destination.exists():
            return self._reuse_backup(destination)

        staging = destination.with_name(f".{destination.name}.people01-staging")
        if staging.exists():
            if staging.is_symlink() or not staging.is_dir():
                raise FileExistsError(
                    f"PEOPLE01备份 staging 目录已存在但类型不正确: {staging}"
                )
            try:
                self._reuse_backup(staging)
            except (FileNotFoundError, People01MigrationError, sqlite3.Error, ValueError):
                if staging.parent != destination.parent or staging.name != (
                    f".{destination.name}.people01-staging"
                ):
                    raise People01MigrationError(
                        f"PEOPLE01备份 staging 路径不受信任: {staging}"
                    )
                shutil.rmtree(staging)
            else:
                staging.rename(destination)
                return self._reuse_backup(destination)
        return self.backup(destination)

    def _reuse_backup(self, backup_root: str | Path) -> People01Backup:
        """Validate that a backup belongs to this catalog and predates PEOPLE01."""

        _, _, current_manifest = self._load_manifest()
        resolved_backup_root = Path(backup_root).expanduser().resolve()
        _assert_isolated_root(self.manifest_path.parent, resolved_backup_root)
        backup = _validate_backup_root(resolved_backup_root)
        try:
            backup_manifest = json.loads(
                backup.manifest_path.read_text(encoding="utf-8")
            )
        except (OSError, TypeError, ValueError) as exc:
            raise People01MigrationError("PEOPLE01备份manifest无法读取") from exc
        if not isinstance(backup_manifest, dict):
            raise People01MigrationError("PEOPLE01备份manifest格式无效")
        if (
            backup_manifest.get("people01_schema_version") is not None
            or backup_manifest.get("people01_migration_version") is not None
        ):
            raise People01MigrationError("PEOPLE01备份不是迁移前原始备份")
        if _catalog_signature(backup_manifest) != _catalog_signature(current_manifest):
            raise People01MigrationError("PEOPLE01备份版本清单与当前manifest不一致")
        return backup

    def _wait_for_transactions(self) -> None:
        for store in self._load_manifest()[1]:
            connection = sqlite3.connect(store.database_path, timeout=10)
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.rollback()
            except sqlite3.OperationalError as exc:
                raise People01MigrationPreconditionError(
                    f"版本库 {store.version_id} 仍有未结束写事务，无法进入PEOPLE01冻结"
                ) from exc
            finally:
                connection.close()

    def _require_frozen(self) -> None:
        if not self.service_gate.freeze_path.exists():
            raise People01MigrationPreconditionError(
                "PEOPLE01迁移必须在 freeze_writes() 内执行"
            )

    def _write_state(self, payload: dict[str, Any]) -> None:
        _atomic_write_json(
            self.service_gate.state_path,
            {"version": PEOPLE01_STATE_VERSION, **payload},
        )


def restore_people01_backup(
    backup_root: str | Path,
    destination_root: str | Path,
) -> People01Backup:
    """Restore a validated PEOPLE01 backup without publishing it as active."""

    source = Path(backup_root).expanduser().resolve()
    destination = Path(destination_root).expanduser().resolve()
    backup = _validate_backup_root(source)
    _assert_isolated_root(source, destination)
    if destination.exists():
        raise FileExistsError(f"恢复目标已存在: {destination}")
    staging = destination.with_name(f".{destination.name}.people01-restore")
    if staging.exists():
        raise FileExistsError(f"恢复 staging 目录已存在: {staging}")
    try:
        shutil.copytree(source, staging)
        for path in backup.database_paths:
            _assert_sqlite_integrity(staging / path.relative_to(source))
        _validate_backup_root(staging)
        staging.rename(destination)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging)
        raise
    return _validate_backup_root(destination)


def _validate_backup_root(root: Path) -> People01Backup:
    if not root.is_dir():
        raise People01MigrationError(f"PEOPLE01备份目录不存在: {root}")
    metadata_path = root / ".people01-backup.json"
    if not metadata_path.is_file():
        raise People01MigrationError("PEOPLE01备份缺少元数据清单")
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError) as exc:
        raise People01MigrationError("PEOPLE01备份元数据无法读取") from exc
    if not isinstance(metadata, dict) or metadata.get("kind") != "people01":
        raise People01MigrationError("PEOPLE01备份类型不受支持")
    manifest_name = metadata.get("manifest_name")
    manifest_sha256 = metadata.get("manifest_sha256")
    if not isinstance(manifest_name, str) or not isinstance(manifest_sha256, str):
        raise People01MigrationError("PEOPLE01备份manifest信息不完整")
    manifest_path = _resolve_under_root(manifest_name, root, "备份manifest")
    if not manifest_path.is_file() or _sha256_file(manifest_path) != manifest_sha256:
        raise People01MigrationError("PEOPLE01备份manifest校验失败")
    raw_versions = metadata.get("versions")
    if not isinstance(raw_versions, list) or not raw_versions:
        raise People01MigrationError("PEOPLE01备份缺少版本清单")
    database_paths: list[Path] = []
    seen_ids: set[str] = set()
    for raw in raw_versions:
        if not isinstance(raw, dict):
            raise People01MigrationError("PEOPLE01备份版本项无效")
        version_id = str(raw.get("id") or "").strip()
        database_name = raw.get("database_path")
        expected_hash = raw.get("sha256")
        if (
            not version_id
            or version_id in seen_ids
            or not isinstance(database_name, str)
            or not isinstance(expected_hash, str)
        ):
            raise People01MigrationError("PEOPLE01备份版本项不完整")
        database_path = _resolve_under_root(database_name, root, "备份版本库")
        if (
            not database_path.is_file()
            or _sha256_file(database_path) != expected_hash
        ):
            raise People01MigrationError(f"PEOPLE01备份版本库校验失败: {version_id}")
        database_paths.append(database_path)
        seen_ids.add(version_id)
    return People01Backup(
        root=root,
        manifest_path=manifest_path,
        metadata_path=metadata_path,
        database_paths=tuple(database_paths),
    )


def _store_invariants(source: Path | sqlite3.Connection) -> tuple[Any, ...]:
    connection = (
        source
        if isinstance(source, sqlite3.Connection)
        else _open_read_connection(source)
    )
    close_connection = connection is not source
    try:
        memory_rows = tuple(
            tuple(row)
            for row in connection.execute(
                """
                SELECT id, user_id, memory_type, sensitivity, status,
                       created_at, updated_at
                FROM memories
                ORDER BY id
                """
            ).fetchall()
        )
        table_names = [
            str(row[0])
            for row in connection.execute(
                """
                SELECT name FROM sqlite_master
                WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                ORDER BY name
                """
            ).fetchall()
        ]
        other_tables: list[tuple[str, tuple[Any, ...]]] = []
        for table_name in table_names:
            if table_name == "memories":
                continue
            escaped = '"' + table_name.replace('"', '""') + '"'
            rows = tuple(
                tuple(_stable_sql_value(value) for value in row)
                for row in connection.execute(f"SELECT * FROM {escaped}").fetchall()
            )
            other_tables.append((table_name, rows))
        return memory_rows, tuple(other_tables)
    finally:
        if close_connection:
            connection.close()


def _stable_sql_value(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"__bytes__": value.hex()}
    return value


def _open_read_connection(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def _has_safe01_fence(connection: sqlite3.Connection) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
        "AND name = 'safe01_write_fence'"
    ).fetchone()
    return row is not None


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


def _assert_sqlite_integrity(database_path: Path) -> None:
    connection = _open_read_connection(database_path)
    try:
        result = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
    finally:
        connection.close()
    if result != "ok":
        raise People01MigrationError(
            f"SQLite完整性校验失败: {database_path}: {result}"
        )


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
    if (
        destination == source
        or source in destination.parents
        or destination in source.parents
    ):
        raise ValueError(f"目标目录必须与源目录隔离: {destination}")


def _catalog_signature(payload: dict[str, Any]) -> tuple[str, tuple[tuple[str, str], ...]]:
    versions = payload.get("versions")
    entries = tuple(
        sorted(
            (
                str(item.get("id") or ""),
                str(item.get("database_path") or ""),
            )
            for item in versions
            if isinstance(item, dict)
        )
    ) if isinstance(versions, list) else ()
    return str(payload.get("active_version_id") or ""), entries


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


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _utc_now_text() -> str:
    return datetime.now(timezone.utc).isoformat()
