"""Fail-closed all-store migration for the SOURCE02 source ledger."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Any, Callable, Iterator

from .enums import EdgeType, MemoryType
from .local_database import SQLiteMemoryStore, _row_to_memory
from .models import EventMemory
from .people01_migration import (
    _assert_isolated_root,
    _assert_sqlite_integrity,
    _atomic_write_json,
    _backup_sqlite_database,
    _resolve_under_root,
    _sha256_file,
    _utc_now_text,
)
from .safe01_migration import (
    SAFE01_MIGRATION_VERSION,
    _SAFE01_METADATA_TABLES,
    _drop_fence_triggers,
    _fence_fingerprint,
    _install_fence_triggers,
    _register_migration_writer,
    _remove_stale_freeze_marker,
    _user_table_names,
    Safe01ServiceGate,
)
from .source02_schema import (
    SOURCE02_MIGRATION_VERSION,
    SOURCE02_SCHEMA_VERSION,
    SOURCE02_TABLES,
    ensure_source02_schema,
)
from .source_archive import is_source_archive


SOURCE02_STATE_VERSION = 1
_CATALOG_VERSION = 1


class Source02MigrationError(RuntimeError):
    """The SOURCE02 migration cannot safely continue."""


class Source02MigrationPreconditionError(Source02MigrationError):
    """A manifest, backup, freeze, or database precondition failed."""


class Source02ServiceBlockedError(Source02MigrationError):
    """Normal writes are blocked while SOURCE02 is incomplete."""


@dataclass(frozen=True, slots=True)
class _Source02Store:
    version_id: str
    database_path: Path


@dataclass(frozen=True, slots=True)
class Source02StoreReport:
    version_id: str
    database_path: Path
    integrity_check: str
    schema_installed: bool
    source_count: int
    derived_source_count: int
    head_count: int
    baseline_missing_count: int
    legacy_correction_unknown_count: int
    errors: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.integrity_check == "ok" and not self.errors

    @property
    def ready(self) -> bool:
        return self.ok and self.schema_installed and self.baseline_missing_count == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "version_id": self.version_id,
            "database_path": str(self.database_path),
            "integrity_check": self.integrity_check,
            "schema_installed": self.schema_installed,
            "source_count": self.source_count,
            "derived_source_count": self.derived_source_count,
            "head_count": self.head_count,
            "baseline_missing_count": self.baseline_missing_count,
            "legacy_correction_unknown_count": self.legacy_correction_unknown_count,
            "ready": self.ready,
            "errors": list(self.errors),
        }


@dataclass(frozen=True, slots=True)
class Source02DryRunReport:
    manifest_path: Path
    active_version_id: str
    stores: tuple[Source02StoreReport, ...]
    errors: tuple[str, ...] = ()
    manifest_migration_version: int | None = None

    @property
    def ok(self) -> bool:
        return not self.errors and all(store.ok for store in self.stores)

    @property
    def ready(self) -> bool:
        return self.ok and all(store.ready for store in self.stores)

    def require_valid(self) -> "Source02DryRunReport":
        if self.ok:
            return self
        details = [*self.errors]
        details.extend(
            f"版本库 {store.version_id}: {error}"
            for store in self.stores
            for error in store.errors
        )
        raise Source02MigrationPreconditionError(
            "SOURCE02 dry-run 未通过：" + "；".join(details or ["未知错误"])
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "manifest_path": str(self.manifest_path),
            "active_version_id": self.active_version_id,
            "manifest_migration_version": self.manifest_migration_version,
            "ok": self.ok,
            "ready": self.ready,
            "stores": [store.to_dict() for store in self.stores],
            "errors": list(self.errors),
        }


@dataclass(frozen=True, slots=True)
class Source02Backup:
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
class Source02MigrationResult:
    status: str
    report: Source02DryRunReport
    backup: Source02Backup

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "report": self.report.to_dict(),
            "backup": self.backup.to_dict(),
        }


class Source02ServiceGate:
    """Expose SOURCE02 migration state to every normal writer."""

    def __init__(self, manifest_path: str | Path) -> None:
        self.manifest_path = Path(manifest_path).expanduser().resolve()
        self.state_path = self.manifest_path.with_name(
            f"{self.manifest_path.stem}.source02.json"
        )
        self.freeze_path = self.manifest_path.with_name(
            f".{self.manifest_path.name}.source02.freeze"
        )

    @classmethod
    def from_database(cls, database_path: str | Path) -> "Source02ServiceGate":
        database = Path(database_path).expanduser().resolve()
        return cls(database.with_name(f"{database.stem}.versions.json"))

    def state(self) -> dict[str, Any] | None:
        if not self.state_path.exists():
            return None
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return {"status": "invalid", "error": "SOURCE02状态文件无法读取"}
        return payload if isinstance(payload, dict) else {"status": "invalid"}

    def blocks_writes(self) -> bool:
        if self.freeze_path.exists():
            return True
        state = self.state()
        if state is None:
            return self._manifest_state() not in {"missing", "not_installed"}
        if state.get("status") != "ready":
            return True
        return not self._ready_state_matches(state)

    def is_ready(self) -> bool:
        state = self.state()
        return bool(
            state
            and state.get("status") == "ready"
            and self._ready_state_matches(state)
        )

    def assert_writable(self) -> None:
        if not self.blocks_writes():
            return
        state = self.state() or {}
        if state.get("status") == "failed":
            raise Source02ServiceBlockedError(
                "SOURCE02迁移未完成，普通写入已关闭；请继续迁移或从备份恢复"
            )
        raise Source02ServiceBlockedError(
            "SOURCE02迁移或写入冻结正在进行，普通写入暂时关闭"
        )

    def mark_migration_required(self, active_version_id: str) -> None:
        """Fail closed when a legacy catalog is discovered before migration."""

        if self.state() is not None:
            return
        _atomic_write_json(
            self.state_path,
            {
                "version": SOURCE02_STATE_VERSION,
                "status": "pending",
                "active_version_id": active_version_id,
                "detected_at": _utc_now_text(),
            },
        )

    @contextmanager
    def freeze_barrier(self) -> Iterator[None]:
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
        schema = payload.get("source02_schema_version")
        version = payload.get("source02_migration_version")
        if schema is None and version is None:
            return "not_installed"
        if schema == SOURCE02_SCHEMA_VERSION and version == SOURCE02_MIGRATION_VERSION:
            return "installed"
        return "invalid"

    def _ready_state_matches(self, state: dict[str, Any]) -> bool:
        return bool(
            state.get("version") == SOURCE02_STATE_VERSION
            and state.get("migration_version") == SOURCE02_MIGRATION_VERSION
            and state.get("schema_version") == SOURCE02_SCHEMA_VERSION
            and isinstance(state.get("active_version_id"), str)
            and bool(state.get("active_version_id", "").strip())
            and isinstance(state.get("backup_root"), str)
            and bool(state.get("backup_root", "").strip())
            and self._manifest_state() == "installed"
        )


class Source02Migrator:
    """Install the source ledger in every manifest store, publishing last."""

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
        self.service_gate = Source02ServiceGate(self.manifest_path)
        self._lock = RLock()

    @contextmanager
    def freeze_writes(self) -> Iterator[None]:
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

    def dry_run(self) -> Source02DryRunReport:
        try:
            active_id, stores, manifest = self._load_manifest()
        except (OSError, sqlite3.Error, TypeError, ValueError, Source02MigrationError) as exc:
            return Source02DryRunReport(
                manifest_path=self.manifest_path,
                active_version_id="",
                stores=(),
                errors=(str(exc),),
            )
        reports: list[Source02StoreReport] = []
        errors: list[str] = []
        for store in stores:
            try:
                report = self._inspect_store(store)
            except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
                report = Source02StoreReport(
                    version_id=store.version_id,
                    database_path=store.database_path,
                    integrity_check="error",
                    schema_installed=False,
                    source_count=0,
                    derived_source_count=0,
                    head_count=0,
                    baseline_missing_count=0,
                    legacy_correction_unknown_count=0,
                    errors=(str(exc),),
                )
            reports.append(report)
            errors.extend(
                f"版本库 {store.version_id}: {error}" for error in report.errors
            )
        raw_version = manifest.get("source02_migration_version")
        return Source02DryRunReport(
            manifest_path=self.manifest_path,
            active_version_id=active_id,
            stores=tuple(reports),
            errors=tuple(errors),
            manifest_migration_version=(
                raw_version if type(raw_version) is int else None
            ),
        )

    def backup(self, destination_root: str | Path) -> Source02Backup:
        self._require_frozen()
        report = self.dry_run().require_valid()
        destination = Path(destination_root).expanduser().resolve()
        _assert_isolated_root(self.manifest_path.parent, destination)
        if destination.exists():
            raise FileExistsError(f"备份目标已存在: {destination}")
        staging = destination.with_name(f".{destination.name}.source02-staging")
        if staging.exists():
            raise FileExistsError(f"备份 staging 目录已存在: {staging}")
        relative_manifest = self.manifest_path.relative_to(self.manifest_path.parent)
        metadata_path = staging / ".source02-backup.json"
        try:
            staging.mkdir(parents=True)
            target_manifest = staging / relative_manifest
            shutil.copy2(self.manifest_path, target_manifest)
            artifacts: list[dict[str, Any]] = [
                {
                    "kind": "manifest",
                    "relative_path": relative_manifest.as_posix(),
                    "sha256": _sha256_file(self.manifest_path),
                }
            ]
            database_paths: list[Path] = []
            versions: list[dict[str, str]] = []
            stores_by_id = {item.version_id: item for item in self._load_manifest()[1]}
            for store_report in report.stores:
                store = stores_by_id[store_report.version_id]
                relative_database = store.database_path.relative_to(
                    self.manifest_path.parent
                )
                target_database = staging / relative_database
                _backup_sqlite_database(store.database_path, target_database)
                _assert_sqlite_integrity(target_database)
                database_paths.append(target_database)
                digest = _sha256_file(target_database)
                artifacts.append(
                    {
                        "kind": "database",
                        "relative_path": relative_database.as_posix(),
                        "sha256": digest,
                    }
                )
                versions.append(
                    {
                        "id": store.version_id,
                        "database_path": relative_database.as_posix(),
                        "sha256": digest,
                        "source_sha256": _sha256_file(store.database_path),
                    }
                )
            metadata_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "kind": "source02",
                        "created_at": _utc_now_text(),
                        "manifest_name": relative_manifest.as_posix(),
                        "manifest_sha256": _sha256_file(self.manifest_path),
                        "active_version_id": report.active_version_id,
                        "artifacts": artifacts,
                        "versions": versions,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            staging.rename(destination)
        except BaseException:
            if staging.exists():
                shutil.rmtree(staging)
            raise
        return _validate_backup_root(destination)

    def apply(
        self,
        *,
        backup_root: str | Path,
        failure_injector: Callable[[str], None] | None = None,
    ) -> Source02MigrationResult:
        self._require_frozen()
        report = self.dry_run().require_valid()
        requested_backup = Path(backup_root).expanduser().resolve()
        state = self.service_gate.state() or {}
        if self.service_gate.is_ready():
            recorded = Path(str(state.get("backup_root"))).expanduser().resolve()
            if recorded != requested_backup:
                raise Source02MigrationError(
                    "SOURCE02已完成升级，必须继续使用就绪状态登记的原始备份"
                )
            return Source02MigrationResult(
                status="ready",
                report=report,
                backup=_validate_backup_root(requested_backup),
            )

        with self._lock:
            completed = [
                str(value)
                for value in state.get("completed_stores", [])
                if isinstance(value, str)
            ]
            started_at = str(state.get("started_at") or _utc_now_text())
            self._write_state(
                {
                    "status": "upgrading",
                    "started_at": started_at,
                    "active_version_id": report.active_version_id,
                    "completed_stores": completed,
                }
            )
            backup: Source02Backup | None = None
            try:
                recorded_backup = state.get("backup_root")
                if recorded_backup:
                    recorded = Path(str(recorded_backup)).expanduser().resolve()
                    if recorded != requested_backup:
                        raise Source02MigrationError(
                            "失败迁移登记的备份路径与本次请求不一致"
                        )
                    backup = _validate_backup_root(recorded)
                elif requested_backup.exists():
                    backup = _validate_backup_root(requested_backup)
                else:
                    backup = self.backup(requested_backup)
                self._require_backup_matches_catalog(backup, completed_stores=completed)
                self._write_state(
                    {
                        "status": "upgrading",
                        "started_at": started_at,
                        "active_version_id": report.active_version_id,
                        "backup_root": str(backup.root),
                        "completed_stores": completed,
                    }
                )
                for store in self._load_manifest()[1]:
                    if store.version_id in completed:
                        continue
                    if failure_injector is not None:
                        failure_injector(store.version_id)
                    self._migrate_store(store)
                    completed.append(store.version_id)
                    self._write_state(
                        {
                            "status": "upgrading",
                            "started_at": started_at,
                            "active_version_id": report.active_version_id,
                            "backup_root": str(backup.root),
                            "completed_stores": completed,
                        }
                    )
                final_report = self.dry_run().require_valid()
                if not final_report.ready:
                    raise Source02MigrationError(
                        "SOURCE02迁移后仍有版本库缺少来源版本结构或保守基线"
                    )
                manifest = self._load_manifest()[2]
                _atomic_write_json(
                    self.manifest_path,
                    {
                        **manifest,
                        "source02_schema_version": SOURCE02_SCHEMA_VERSION,
                        "source02_migration_version": SOURCE02_MIGRATION_VERSION,
                    },
                )
                final_report = self.dry_run().require_valid()
                self._write_state(
                    {
                        "status": "ready",
                        "migration_version": SOURCE02_MIGRATION_VERSION,
                        "schema_version": SOURCE02_SCHEMA_VERSION,
                        "active_version_id": final_report.active_version_id,
                        "ready_at": _utc_now_text(),
                        "backup_root": str(backup.root),
                        "completed_stores": completed,
                    }
                )
                return Source02MigrationResult("ready", final_report, backup)
            except BaseException as exc:
                failure_state: dict[str, Any] = {
                    "status": "failed",
                    "failed_at": _utc_now_text(),
                    "error": str(exc),
                    "active_version_id": report.active_version_id,
                    "completed_stores": completed,
                }
                if backup is not None:
                    failure_state["backup_root"] = str(backup.root)
                self._write_state(failure_state)
                if isinstance(exc, Source02MigrationError):
                    raise
                raise Source02MigrationError(f"SOURCE02迁移失败：{exc}") from exc

    def restore_backup(
        self,
        backup_root: str | Path,
        destination_root: str | Path,
    ) -> Source02Backup:
        return restore_source02_backup(backup_root, destination_root)

    def _require_backup_matches_catalog(
        self,
        backup: Source02Backup,
        *,
        completed_stores: list[str],
    ) -> None:
        try:
            metadata = json.loads(backup.metadata_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError) as exc:
            raise Source02MigrationError("SOURCE02备份元数据无法读取") from exc
        active_id, stores, _ = self._load_manifest()
        if metadata.get("active_version_id") != active_id:
            raise Source02MigrationError("SOURCE02备份不属于当前版本库目录")
        if metadata.get("manifest_sha256") != _sha256_file(self.manifest_path):
            raise Source02MigrationError("SOURCE02备份不属于当前版本库目录")
        raw_versions = metadata.get("versions")
        backup_versions = {
            str(item.get("id")): item
            for item in raw_versions
            if isinstance(item, dict) and item.get("id")
        }
        if set(backup_versions) != {store.version_id for store in stores}:
            raise Source02MigrationError("SOURCE02备份版本清单与当前目录不一致")
        completed = set(completed_stores)
        for store in stores:
            item = backup_versions[store.version_id]
            expected_path = store.database_path.relative_to(
                self.manifest_path.parent
            ).as_posix()
            if item.get("database_path") != expected_path:
                raise Source02MigrationError(
                    f"SOURCE02备份版本路径不匹配: {store.version_id}"
                )
            if (
                store.version_id not in completed
                and item.get("source_sha256") != _sha256_file(store.database_path)
            ):
                raise Source02MigrationError(
                    f"SOURCE02备份版本库不匹配: {store.version_id}"
                )

    def _migrate_store(self, store: _Source02Store) -> None:
        connection = sqlite3.connect(store.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        fenced = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'safe01_write_fence'"
        ).fetchone() is not None
        if fenced:
            _register_migration_writer(connection, store.version_id)
        try:
            connection.execute("BEGIN IMMEDIATE")
            before = _business_digest(connection)
            if fenced:
                _drop_fence_triggers(connection)
            ensure_source02_schema(connection)
            repository = SQLiteMemoryStore(
                store.database_path,
                initialize=False,
                manifest_path=self.manifest_path,
            )
            repository.store_version_id = store.version_id
            repository._ensure_source_extraction_legacy_baselines_with_connection(
                connection
            )
            if before != _business_digest(connection):
                raise Source02MigrationError(
                    f"版本库 {store.version_id} 迁移改变了既有业务记录"
                )
            if fenced:
                tables = _user_table_names(connection)
                business_tables = tuple(
                    table for table in tables if table not in _SAFE01_METADATA_TABLES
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
                _install_fence_triggers(connection, tables, store.version_id)
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()
        _assert_sqlite_integrity(store.database_path)

    def _inspect_store(self, store: _Source02Store) -> Source02StoreReport:
        connection = sqlite3.connect(
            f"{store.database_path.as_uri()}?mode=ro", uri=True, timeout=10
        )
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA query_only = ON")
            integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
            tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            present = SOURCE02_TABLES & tables
            errors: list[str] = []
            if integrity != "ok":
                errors.append(f"SQLite完整性校验失败: {integrity}")
            if present and present != SOURCE02_TABLES:
                errors.append("SOURCE02来源版本表只安装了一部分")
            source_ids, derived_source_ids = _source_and_derived_ids(connection)
            head_ids: set[str] = set()
            legacy_unknown_count = 0
            if SOURCE02_TABLES <= tables:
                head_ids = {
                    str(row[0])
                    for row in connection.execute(
                        "SELECT source_archive_id FROM source_extraction_heads"
                    ).fetchall()
                }
                legacy_unknown_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM source_extraction_results "
                        "WHERE resolution = 'legacy_correction_unknown'"
                    ).fetchone()[0]
                )
                if connection.execute("PRAGMA foreign_key_check").fetchall():
                    errors.append("SOURCE02外键校验失败")
            return Source02StoreReport(
                version_id=store.version_id,
                database_path=store.database_path,
                integrity_check=integrity,
                schema_installed=SOURCE02_TABLES <= tables,
                source_count=len(source_ids),
                derived_source_count=len(derived_source_ids),
                head_count=len(head_ids),
                baseline_missing_count=len(derived_source_ids - head_ids),
                legacy_correction_unknown_count=legacy_unknown_count,
                errors=tuple(errors),
            )
        finally:
            connection.close()

    def _load_manifest(
        self,
    ) -> tuple[str, list[_Source02Store], dict[str, Any]]:
        if not self.manifest_path.is_file():
            raise FileNotFoundError(f"版本清单不存在: {self.manifest_path}")
        try:
            payload = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError) as exc:
            raise ValueError(f"版本清单无法读取: {self.manifest_path}") from exc
        if not isinstance(payload, dict) or payload.get("version") != _CATALOG_VERSION:
            raise ValueError("版本清单版本不受支持")
        active_id = str(payload.get("active_version_id") or "").strip()
        versions = payload.get("versions")
        if not active_id or not isinstance(versions, list) or not versions:
            raise ValueError("版本清单缺少活动版本或版本列表")
        stores: list[_Source02Store] = []
        seen_ids: set[str] = set()
        seen_paths: set[Path] = set()
        for raw in versions:
            if not isinstance(raw, dict):
                raise ValueError("版本清单包含无效版本项")
            version_id = str(raw.get("id") or "").strip()
            raw_path = raw.get("database_path")
            if not version_id or not isinstance(raw_path, str) or not raw_path.strip():
                raise ValueError("版本清单版本缺少 id 或 database_path")
            if version_id in seen_ids:
                raise ValueError(f"版本清单重复引用版本 ID: {version_id}")
            database_path = _resolve_under_root(
                raw_path,
                self.manifest_path.parent,
                "版本库",
            )
            if database_path in seen_paths or not database_path.is_file():
                raise ValueError(f"版本库不存在或重复引用: {database_path}")
            stores.append(_Source02Store(version_id, database_path))
            seen_ids.add(version_id)
            seen_paths.add(database_path)
        if "default" not in seen_ids or active_id not in seen_ids:
            raise ValueError("版本清单缺少 default 或活动版本不存在")
        default_path = next(
            item.database_path for item in stores if item.version_id == "default"
        )
        if default_path != self.database_path:
            raise ValueError("活动主库路径与 default 版本不一致")
        return active_id, stores, payload

    def _create_freeze_marker(self) -> None:
        payload = {
            "version": SOURCE02_STATE_VERSION,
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
                raise Source02MigrationPreconditionError(
                    "已有SOURCE02写入冻结"
                ) from exc

    def _wait_for_transactions(self) -> None:
        for store in self._load_manifest()[1]:
            connection = sqlite3.connect(store.database_path, timeout=10)
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.rollback()
            except sqlite3.OperationalError as exc:
                raise Source02MigrationPreconditionError(
                    f"版本库 {store.version_id} 仍有未结束写事务"
                ) from exc
            finally:
                connection.close()

    def _require_frozen(self) -> None:
        if not self.service_gate.freeze_path.exists():
            raise Source02MigrationPreconditionError(
                "SOURCE02迁移必须在 freeze_writes() 内执行"
            )

    def _write_state(self, payload: dict[str, Any]) -> None:
        _atomic_write_json(
            self.service_gate.state_path,
            {"version": SOURCE02_STATE_VERSION, **payload},
        )


def restore_source02_backup(
    backup_root: str | Path,
    destination_root: str | Path,
) -> Source02Backup:
    source = Path(backup_root).expanduser().resolve()
    destination = Path(destination_root).expanduser().resolve()
    _validate_backup_root(source)
    _assert_isolated_root(source, destination)
    if destination.exists():
        raise FileExistsError(f"恢复目标已存在: {destination}")
    staging = destination.with_name(f".{destination.name}.source02-restore")
    if staging.exists():
        raise FileExistsError(f"恢复 staging 目录已存在: {staging}")
    try:
        shutil.copytree(source, staging)
        restored = _validate_backup_root(staging)
        for path in restored.database_paths:
            _assert_sqlite_integrity(path)
        staging.rename(destination)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging)
        raise
    return _validate_backup_root(destination)


def _validate_backup_root(root: Path) -> Source02Backup:
    if not root.is_dir():
        raise Source02MigrationError(f"SOURCE02备份目录不存在: {root}")
    metadata_path = root / ".source02-backup.json"
    if not metadata_path.is_file():
        raise Source02MigrationError("SOURCE02备份缺少元数据清单")
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError) as exc:
        raise Source02MigrationError("SOURCE02备份元数据无法读取") from exc
    if not isinstance(metadata, dict) or metadata.get("kind") != "source02":
        raise Source02MigrationError("SOURCE02备份类型不受支持")
    manifest_name = metadata.get("manifest_name")
    manifest_sha256 = metadata.get("manifest_sha256")
    if not isinstance(manifest_name, str) or not isinstance(manifest_sha256, str):
        raise Source02MigrationError("SOURCE02备份manifest信息不完整")
    manifest_path = _resolve_under_root(manifest_name, root, "备份manifest")
    if not manifest_path.is_file() or _sha256_file(manifest_path) != manifest_sha256:
        raise Source02MigrationError("SOURCE02备份manifest校验失败")
    versions = metadata.get("versions")
    if not isinstance(versions, list) or not versions:
        raise Source02MigrationError("SOURCE02备份缺少版本清单")
    database_paths: list[Path] = []
    seen_ids: set[str] = set()
    for raw in versions:
        if not isinstance(raw, dict):
            raise Source02MigrationError("SOURCE02备份版本项无效")
        version_id = str(raw.get("id") or "").strip()
        database_name = raw.get("database_path")
        expected_hash = raw.get("sha256")
        source_hash = raw.get("source_sha256")
        if (
            not version_id
            or version_id in seen_ids
            or not isinstance(database_name, str)
            or not isinstance(expected_hash, str)
            or not isinstance(source_hash, str)
        ):
            raise Source02MigrationError("SOURCE02备份版本项不完整")
        database_path = _resolve_under_root(database_name, root, "备份版本库")
        if not database_path.is_file() or _sha256_file(database_path) != expected_hash:
            raise Source02MigrationError(
                f"SOURCE02备份版本库校验失败: {version_id}"
            )
        database_paths.append(database_path)
        seen_ids.add(version_id)
    return Source02Backup(
        root=root,
        manifest_path=manifest_path,
        metadata_path=metadata_path,
        database_paths=tuple(database_paths),
    )


def _source_and_derived_ids(
    connection: sqlite3.Connection,
) -> tuple[set[str], set[str]]:
    rows = connection.execute(
        "SELECT id, user_id, memory_type, content_json FROM memories "
        "WHERE memory_type = ?",
        (MemoryType.EVENT.value,),
    ).fetchall()
    events = [_row_to_memory(row) for row in rows]
    sources = {
        item.id: item
        for item in events
        if isinstance(item, EventMemory) and is_source_archive(item)
    }
    event_ids = {
        item.id
        for item in events
        if isinstance(item, EventMemory) and item.id not in sources
    }
    derived_sources: set[str] = set()
    edge_rows = connection.execute(
        "SELECT source_id, target_id, properties_json FROM graph_edges "
        "WHERE edge_type = ?",
        (EdgeType.DERIVED_FROM.value,),
    ).fetchall()
    for row in edge_rows:
        if str(row["target_id"]) not in sources or str(row["source_id"]) not in event_ids:
            continue
        properties = json.loads(row["properties_json"] or "{}")
        if properties.get("source") == "chunk_to_event_extraction":
            derived_sources.add(str(row["target_id"]))
    return set(sources), derived_sources


def _business_digest(connection: sqlite3.Connection) -> tuple[Any, ...]:
    snapshots: list[tuple[str, tuple[tuple[Any, ...], ...]]] = []
    for table in ("memories", "graph_edges", "person_mentions"):
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        if exists is None:
            continue
        escaped = '"' + table.replace('"', '""') + '"'
        rows = tuple(tuple(row) for row in connection.execute(f"SELECT * FROM {escaped}"))
        snapshots.append((table, rows))
    return tuple(snapshots)
