"""Immutable memory-library scope values used at adapter boundaries."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Any, Callable, Protocol


@dataclass(frozen=True, slots=True)
class StoreHandle:
    store_id: str
    database_path: Path
    manifest_path: Path | None = None


@dataclass(frozen=True, slots=True)
class LibraryScope:
    user_id: str
    store_id: str
    handle: StoreHandle


@dataclass(frozen=True, slots=True)
class ResolvedApplication:
    scope: LibraryScope
    application: Any


class InvalidStoreError(ValueError):
    """The caller named a store that is not present in the local catalog."""


class StoreSwitchConflict(RuntimeError):
    """A legacy unscoped write is still using the current default store."""


class StoreCatalog(Protocol):
    def resolve(self, version_id: str) -> StoreHandle: ...

    def resolve_active(self) -> StoreHandle: ...


class ApplicationResolver(Protocol):
    catalog: StoreCatalog

    def resolve(self, scope: LibraryScope) -> Any: ...


class ScopedApplicationResolver:
    """Resolve one immutable store-backed application for each HTTP request."""

    def __init__(
        self,
        catalog: StoreCatalog,
        application_factory: Callable[[StoreHandle], Any],
        *,
        refresh_if: Callable[[Any], bool] | None = None,
    ) -> None:
        self.catalog = catalog
        self._application_factory = application_factory
        self._refresh_if = refresh_if
        self._applications: dict[StoreHandle, Any] = {}
        self._lock = RLock()

    def resolve(self, scope: LibraryScope) -> Any:
        with self._lock:
            application = self._applications.get(scope.handle)
            if application is None or (
                self._refresh_if is not None and self._refresh_if(application)
            ):
                application = self._application_factory(scope.handle)
                self._applications[scope.handle] = application
        return application


class StaticStoreCatalog:
    def __init__(self) -> None:
        self._handle = StoreHandle(store_id="default", database_path=Path("."))

    def resolve(self, version_id: str) -> StoreHandle:
        if str(version_id).strip() != "default":
            raise InvalidStoreError("记忆库版本不存在")
        return self._handle

    def resolve_active(self) -> StoreHandle:
        return self._handle


class StaticApplicationResolver:
    """Keep the historical injected-application test seam."""

    def __init__(self, application: Any) -> None:
        self.application = application
        self.catalog = StaticStoreCatalog()

    def resolve(self, scope: LibraryScope) -> Any:
        return self.application


class LegacyWriteGuard:
    """Serialize default switching against legacy writes without explicit scope."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._active_writes = 0

    @contextmanager
    def write(self):
        with self._lock:
            self._active_writes += 1
        try:
            yield
        finally:
            with self._lock:
                self._active_writes -= 1

    @contextmanager
    def switching(self):
        with self._lock:
            if self._active_writes:
                raise StoreSwitchConflict(
                    "仍有未指定记忆库的写入正在进行，请稍后再切换"
                )
            yield
