"""Version catalog for isolated local SQLite memory stores."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any
from uuid import uuid4

from .library_scope import StoreHandle
from .local_database import SQLiteMemoryStore


_CATALOG_VERSION = 1
_DEFAULT_VERSION_ID = "default"


@dataclass(frozen=True, slots=True)
class MemoryStoreVersion:
    id: str
    name: str
    database_path: Path
    created_at: str


class MemoryStoreVersionCatalog:
    """Keep version metadata beside the database and preserve SAFE01 state."""

    def __init__(self, repository: SQLiteMemoryStore) -> None:
        self.repository = repository
        self.base_path = Path(repository.database_path).expanduser().resolve()
        self.base_path.parent.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.base_path.with_name(
            f"{self.base_path.stem}.versions.json"
        )
        self._lock = RLock()
        self._active_version_id = _DEFAULT_VERSION_ID
        self._safe01_migration_version: int | None = None
        self._safe01_schema_version: str | None = None
        self._people01_migration_version: int | None = None
        self._people01_schema_version: str | None = None
        self._source02_migration_version: int | None = None
        self._source02_schema_version: str | None = None
        self._ensure_catalog()

    def snapshot(self, user_id: str) -> dict[str, Any]:
        with self._lock:
            active_id, versions = self._load_catalog()
            return {
                "active_version_id": active_id,
                "versions": [
                    self._public_version(
                        version,
                        active=version.id == active_id,
                        user_id=user_id,
                    )
                    for version in versions
                ],
            }

    def create_version(self, name: str | None = None, *, user_id: str = "") -> dict[str, Any]:
        with self._lock:
            from .safe01_migration import Safe01Migrator, Safe01ServiceGate
            from .people01_migration import People01ServiceGate
            from .source02_migration import Source02ServiceGate

            Safe01ServiceGate(self.manifest_path).assert_writable()
            People01ServiceGate(self.manifest_path).assert_writable()
            Source02ServiceGate(self.manifest_path).assert_writable()
            active_id, versions = self._load_catalog()
            if Safe01ServiceGate(self.manifest_path).is_ready():
                copied = Safe01Migrator(
                    self.base_path,
                    manifest_path=self.manifest_path,
                ).copy_version(active_id, name=name)
                active_id, versions = self._load_catalog()
                version = next(
                    item for item in versions if item.id == copied.version_id
                )
                return {
                    "active_version_id": active_id,
                    "version": self._public_version(
                        version,
                        active=False,
                        user_id=user_id,
                    ),
                }
            version_id = self._new_version_id(versions)
            database_path = self.base_path.with_name(
                f"{self.base_path.stem}.{version_id}{self.base_path.suffix or '.db'}"
            )
            # Initializing the schema is the only write to the new file.  No
            # memories, edges, embeddings, privacy rows, or user data are
            # copied from the currently selected version.
            SQLiteMemoryStore(database_path, manifest_path=self.manifest_path)
            version = MemoryStoreVersion(
                id=version_id,
                name=self._version_name(name),
                database_path=database_path,
                created_at=_utc_now_text(),
            )
            self._write_catalog(active_id, [*versions, version])
            return {
                "active_version_id": active_id,
                "version": self._public_version(
                    version,
                    active=False,
                    user_id=user_id,
                ),
            }

    def switch_version(self, version_id: str, *, user_id: str = "") -> dict[str, Any]:
        """Compatibility alias for selecting the default of future requests."""

        return self.select_active(version_id, user_id=user_id)

    def select_active(self, version_id: str, *, user_id: str = "") -> dict[str, Any]:
        with self._lock:
            from .safe01_migration import Safe01ServiceGate
            from .people01_migration import People01ServiceGate
            from .source02_migration import Source02ServiceGate

            Safe01ServiceGate(self.manifest_path).assert_writable()
            People01ServiceGate(self.manifest_path).assert_writable()
            Source02ServiceGate(self.manifest_path).assert_writable()
            _, versions = self._load_catalog()
            target = next((item for item in versions if item.id == version_id), None)
            if target is None:
                raise ValueError("记忆库版本不存在")
            self._write_catalog(target.id, versions)
            self._active_version_id = target.id
            return self.snapshot(user_id)

    def resolve(self, version_id: str) -> StoreHandle:
        with self._lock:
            _, versions = self._load_catalog()
            target = next((item for item in versions if item.id == version_id), None)
            if target is None or not target.database_path.is_file():
                raise ValueError("记忆库版本不存在或数据库文件缺失")
            return StoreHandle(
                store_id=target.id,
                database_path=target.database_path.resolve(),
                manifest_path=self.manifest_path,
            )

    def resolve_active(self) -> StoreHandle:
        with self._lock:
            active_id, _ = self._load_catalog()
            return self.resolve(active_id)

    def _ensure_catalog(self) -> None:
        with self._lock:
            manifest_exists = self.manifest_path.exists()
            active_id, versions = self._load_catalog()
            from .safe01_migration import Safe01ServiceGate
            from .people01_migration import People01ServiceGate
            from .source02_migration import Source02ServiceGate

            legacy_database = (
                not manifest_exists
                and self.repository._preexisting_user_tables
                and not self.repository._preexisting_source02_schema
            )
            should_initialize_base = (
                not manifest_exists and not legacy_database
            ) or (
                self.base_path.is_file()
                and not Safe01ServiceGate(self.manifest_path).blocks_writes()
                and not People01ServiceGate(self.manifest_path).blocks_writes()
                and Source02ServiceGate(self.manifest_path).is_ready()
            )
            if should_initialize_base:
                SQLiteMemoryStore(self.base_path, manifest_path=self.manifest_path)
            if not manifest_exists:
                self._write_catalog(active_id, versions)
                if legacy_database:
                    Source02ServiceGate(self.manifest_path).mark_migration_required(
                        active_id
                    )

    def _load_catalog(self) -> tuple[str, list[MemoryStoreVersion]]:
        payload: dict[str, Any] = {}
        try:
            parsed = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                payload = parsed
        except (OSError, TypeError, ValueError):
            payload = {}

        raw_migration_version = payload.get("safe01_migration_version")
        self._safe01_migration_version = (
            raw_migration_version
            if type(raw_migration_version) is int
            else None
        )
        raw_schema_version = payload.get("safe01_schema_version")
        self._safe01_schema_version = (
            str(raw_schema_version).strip()
            if isinstance(raw_schema_version, str) and raw_schema_version.strip()
            else None
        )
        raw_people01_migration_version = payload.get("people01_migration_version")
        self._people01_migration_version = (
            raw_people01_migration_version
            if type(raw_people01_migration_version) is int
            else None
        )
        raw_people01_schema_version = payload.get("people01_schema_version")
        self._people01_schema_version = (
            str(raw_people01_schema_version).strip()
            if isinstance(raw_people01_schema_version, str)
            and raw_people01_schema_version.strip()
            else None
        )
        raw_source02_migration_version = payload.get("source02_migration_version")
        self._source02_migration_version = (
            raw_source02_migration_version
            if type(raw_source02_migration_version) is int
            else None
        )
        raw_source02_schema_version = payload.get("source02_schema_version")
        self._source02_schema_version = (
            str(raw_source02_schema_version).strip()
            if isinstance(raw_source02_schema_version, str)
            and raw_source02_schema_version.strip()
            else None
        )

        versions: list[MemoryStoreVersion] = []
        seen_ids: set[str] = set()
        raw_versions = payload.get("versions")
        if isinstance(raw_versions, list):
            for raw in raw_versions:
                if not isinstance(raw, dict):
                    continue
                version_id = str(raw.get("id") or "").strip()
                if not version_id or version_id in seen_ids:
                    continue
                if version_id == _DEFAULT_VERSION_ID:
                    database_path = self.base_path
                else:
                    database_path = self._safe_database_path(raw.get("database_path"))
                    if database_path is None:
                        continue
                versions.append(
                    MemoryStoreVersion(
                        id=version_id,
                        name=self._version_name(raw.get("name"), fallback=version_id),
                        database_path=database_path,
                        created_at=str(raw.get("created_at") or _utc_now_text()),
                    )
                )
                seen_ids.add(version_id)

        if _DEFAULT_VERSION_ID not in seen_ids:
            versions.insert(
                0,
                MemoryStoreVersion(
                    id=_DEFAULT_VERSION_ID,
                    name="默认记忆库",
                    database_path=self.base_path,
                    created_at=_utc_now_text(),
                ),
            )
        active_id = str(payload.get("active_version_id") or _DEFAULT_VERSION_ID).strip()
        if active_id not in {item.id for item in versions}:
            active_id = _DEFAULT_VERSION_ID
        self._active_version_id = active_id
        return active_id, versions

    def _write_catalog(self, active_id: str, versions: list[MemoryStoreVersion]) -> None:
        payload = {
            "version": _CATALOG_VERSION,
            "active_version_id": active_id,
            "versions": [
                {
                    "id": item.id,
                    "name": item.name,
                    "database_path": self._relative_database_path(item.database_path),
                    "created_at": item.created_at,
                }
                for item in versions
            ],
        }
        if self._safe01_schema_version is not None:
            payload["safe01_schema_version"] = self._safe01_schema_version
        if self._safe01_migration_version is not None:
            payload["safe01_migration_version"] = self._safe01_migration_version
        if self._people01_schema_version is not None:
            payload["people01_schema_version"] = self._people01_schema_version
        if self._people01_migration_version is not None:
            payload["people01_migration_version"] = self._people01_migration_version
        if self._source02_schema_version is not None:
            payload["source02_schema_version"] = self._source02_schema_version
        if self._source02_migration_version is not None:
            payload["source02_migration_version"] = self._source02_migration_version
        temporary = self.manifest_path.with_name(
            f".{self.manifest_path.name}.{uuid4().hex}.tmp"
        )
        try:
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary, self.manifest_path)
        finally:
            if temporary.exists():
                temporary.unlink()

    def _public_version(
        self,
        version: MemoryStoreVersion,
        *,
        active: bool,
        user_id: str,
    ) -> dict[str, Any]:
        memory_count, edge_count = self._counts(version.database_path, user_id)
        return {
            "id": version.id,
            "name": version.name,
            "created_at": version.created_at,
            "active": active,
            "memory_count": memory_count,
            "edge_count": edge_count,
        }

    def _counts(self, database_path: Path, user_id: str) -> tuple[int, int]:
        if not database_path.is_file():
            return 0, 0
        # Counts are reads. Opening an initialized repository here used to run
        # schema setup and scan every user's historical events on each GET.
        store = SQLiteMemoryStore(
            database_path,
            manifest_path=self.manifest_path,
            initialize=False,
        )
        return store.memory_counts(user_id or None)

    def _safe_database_path(self, value: Any) -> Path | None:
        if not isinstance(value, str) or not value.strip():
            return None
        candidate = Path(value)
        if candidate.is_absolute():
            resolved = candidate.expanduser().resolve()
        else:
            resolved = (self.base_path.parent / candidate).resolve()
        return resolved if resolved.parent == self.base_path.parent else None

    def _relative_database_path(self, database_path: Path) -> str:
        return database_path.resolve().relative_to(self.base_path.parent).as_posix()

    @staticmethod
    def _new_version_id(versions: list[MemoryStoreVersion]) -> str:
        existing = {item.id for item in versions}
        while True:
            candidate = f"v-{uuid4().hex[:12]}"
            if candidate not in existing:
                return candidate

    @staticmethod
    def _version_name(value: Any, *, fallback: str = "") -> str:
        text = str(value or "").strip()[:80]
        if text:
            return text
        if fallback:
            return fallback[:80]
        local_time = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
        return f"新记忆库 {local_time}"


def _utc_now_text() -> str:
    return datetime.now(timezone.utc).isoformat()
