"""Immutable, user-scoped memory and edge snapshot for read projections."""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from .enums import EdgeStatus, EdgeType, MemoryType
from .models import Edge, MemoryRecord


class MemoryStoreReadSnapshot:
    """Serve projection reads from one already captured repository revision."""

    def __init__(
        self,
        user_id: str,
        memories: Iterable[MemoryRecord],
        edges: Iterable[Edge],
        *,
        store_version_id: str = "default",
        lookup_memories: Iterable[MemoryRecord] | None = None,
        retired_entities: Iterable[tuple[str, str]] = (),
        source_archive_states: Mapping[str, Mapping[str, Any]] | None = None,
        source_archive_claims: Mapping[str, Mapping[str, str]] | None = None,
        event_source_projections: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        self._user_id = str(user_id)
        self._memories = tuple(memories)
        self._edges = tuple(edges)
        lookup = lookup_memories if lookup_memories is not None else self._memories
        self._memory_by_id = {item.id: item for item in lookup}
        self.store_version_id = str(store_version_id)
        self._retired_entities = frozenset(
            (str(kind), str(entity_id))
            for kind, entity_id in retired_entities
        )
        self._source_archive_states = {
            str(item_id): dict(value)
            for item_id, value in (source_archive_states or {}).items()
        }
        self._source_archive_claims = {
            str(item_id): dict(value)
            for item_id, value in (source_archive_claims or {}).items()
        }
        self._event_source_projections = {
            str(item_id): dict(value)
            for item_id, value in (event_source_projections or {}).items()
        }

    def get_memory(self, memory_id: str) -> MemoryRecord | None:
        return self._memory_by_id.get(str(memory_id))

    def is_lifecycle_retired(
        self,
        user_id: str,
        entity_kind: str,
        entity_id: str,
        *,
        store_id: str | None = None,
    ) -> bool:
        if str(user_id) != self._user_id:
            return False
        if store_id is not None and str(store_id) != self.store_version_id:
            return False
        return (str(entity_kind), str(entity_id)) in self._retired_entities

    def source_archive_extraction_states(
        self,
        user_id: str,
        archives: list[MemoryRecord],
        *,
        ensure_legacy: bool = False,
    ) -> dict[str, dict[str, Any]]:
        del ensure_legacy
        if str(user_id) != self._user_id:
            return {}
        return {
            item.id: dict(self._source_archive_states.get(item.id, {}))
            for item in archives
            if item.id in self._source_archive_states
        }

    def active_source_archive_claims(
        self,
        user_id: str,
        *,
        cleanup_expired: bool = False,
    ) -> dict[str, dict[str, str]]:
        del cleanup_expired
        if str(user_id) != self._user_id:
            return {}
        return {
            item_id: dict(value)
            for item_id, value in self._source_archive_claims.items()
        }

    def event_source_projection(self, user_id: str, event_id: str) -> dict[str, Any]:
        if str(user_id) != self._user_id:
            return {}
        return dict(
            self._event_source_projections.get(
                str(event_id),
                {
                    "source_currency": "current",
                    "source_extraction_version_id": None,
                    "source_archive_id": None,
                    "reconciliation": None,
                },
            )
        )

    def list_memories(
        self,
        user_id: str,
        memory_type: MemoryType | None = None,
        status: str | None = None,
    ) -> list[MemoryRecord]:
        if str(user_id) != self._user_id:
            return []
        def status_value(item: MemoryRecord) -> str:
            value = getattr(item, "status", "")
            return str(getattr(value, "value", value))

        return [
            item
            for item in self._memories
            if (memory_type is None or item.memory_type == memory_type)
            and (status is None or status_value(item) == status)
        ]

    def list_edges(
        self,
        user_id: str,
        include_rejected: bool | EdgeType | str = False,
        *,
        source_id: str | None = None,
        target_id: str | None = None,
        edge_type: EdgeType | str | None = None,
    ) -> list[Edge]:
        if str(user_id) != self._user_id:
            return []
        if isinstance(include_rejected, (EdgeType, str)):
            if edge_type is not None:
                raise TypeError("edge_type 不能重复指定")
            edge_type = include_rejected
            include_rejected = False
        normalized_type = edge_type.value if isinstance(edge_type, EdgeType) else edge_type
        return [
            edge
            for edge in self._edges
            if (
                include_rejected
                or edge.status not in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}
            )
            and (source_id is None or edge.source_id == source_id)
            and (target_id is None or edge.target_id == target_id)
            and (normalized_type is None or edge.edge_type.value == str(normalized_type))
        ]
