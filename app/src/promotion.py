"""Atomic candidate-promotion seams.

The product has several existing promotion workflows. This module keeps their
policy reusable while giving a review command a repository facade bound to one
SQLite connection. A promotion may therefore prepare and validate all target
memories, edges, and audit rows before the connection commits.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from typing import Any

from .edge_contract import EdgeContract, RETRIEVAL_EDGE_TYPES, retrieval_edge_current
from .enums import EdgeStatus, EdgeType, MemoryType
from .local_database import InsightConfirmation
from .models import (
    Edge,
    EventMemory,
    InsightReviewRecord,
    MemoryRecord,
    PatternCandidateReview,
    PersonIdentityCandidate,
    PersonIdentitySuppression,
    PersonMention,
    ResourceEffectReviewRecord,
)
from .source_extraction_versions import source_extraction_state


class PromotionRepository:
    """Repository facade whose writes participate in one open SQLite tx."""

    def __init__(self, store: Any, connection: sqlite3.Connection) -> None:
        self.store = store
        self.connection = connection
        self.store_version_id = store.store_version_id

    def get_memory(self, memory_id: str) -> MemoryRecord | None:
        row = self.connection.execute(
            "SELECT memory_type, content_json FROM memories WHERE id = ?",
            (memory_id,),
        ).fetchone()
        if row is None:
            return None
        from .local_database import _row_to_memory

        return _row_to_memory(row)

    def is_lifecycle_retired(
        self,
        user_id: str,
        entity_kind: str,
        entity_id: str,
        *,
        store_id: str | None = None,
    ) -> bool:
        row = self.connection.execute(
            """
            SELECT state FROM entity_lifecycle_overrides
            WHERE user_id = ? AND store_id = ? AND entity_kind = ? AND entity_id = ?
            """,
            (
                user_id,
                store_id or self.store_version_id,
                entity_kind,
                entity_id,
            ),
        ).fetchone()
        return bool(row is not None and str(row["state"]) == "retired")

    def list_lifecycle_retired(
        self,
        user_id: str,
        *,
        store_id: str | None = None,
    ) -> set[tuple[str, str]]:
        rows = self.connection.execute(
            """
            SELECT entity_kind, entity_id FROM entity_lifecycle_overrides
            WHERE user_id = ? AND store_id = ? AND state = 'retired'
            """,
            (user_id, store_id or self.store_version_id),
        ).fetchall()
        return {(str(row["entity_kind"]), str(row["entity_id"])) for row in rows}

    def list_source_extraction_event_ids(self, user_id: str) -> set[str]:
        table = self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='source_extraction_results'"
        ).fetchone()
        if table is None:
            return set()
        rows = self.connection.execute(
            """
            SELECT DISTINCT event_id FROM source_extraction_results
            WHERE user_id = ? AND store_id = ? AND event_id IS NOT NULL
            """,
            (user_id, self.store_version_id),
        ).fetchall()
        return {str(row["event_id"]) for row in rows}

    def list_memories(
        self,
        user_id: str,
        memory_type: MemoryType | None = None,
        status: str | None = None,
    ) -> list[MemoryRecord]:
        clauses = ["user_id = ?"]
        values: list[Any] = [user_id]
        if memory_type is not None:
            clauses.append("memory_type = ?")
            values.append(memory_type.value)
        if status is not None:
            clauses.append("status = ?")
            values.append(status)
        query = (
            "SELECT memory_type, content_json FROM memories WHERE "
            + " AND ".join(clauses)
            + " ORDER BY updated_at DESC"
        )
        rows = self.connection.execute(query, values).fetchall()
        from .local_database import _row_to_memory

        return [_row_to_memory(row) for row in rows]

    def save_memory(self, node: MemoryRecord) -> MemoryRecord:
        return self.store._save_memory_with_connection(self.connection, node)

    def save_insight_review(self, record: InsightReviewRecord) -> InsightReviewRecord:
        """Persist a contributing candidate's review in the parent transaction."""
        self.store._save_insight_review_with_connection(self.connection, record)
        return record

    def save_source_archive_memory(
        self,
        node: EventMemory,
    ) -> tuple[EventMemory, str | None]:
        from .source_archive import source_archive_identity, source_archive_text

        return self.store._save_source_archive_memory_with_connection(
            self.connection,
            node,
            archive_identity=source_archive_identity(node),
            normalized_text=source_archive_text(node),
        )

    def source_archive_extraction_state(self, node: EventMemory) -> dict[str, Any]:
        head = self.store._source_extraction_head_with_connection(
            self.connection,
            node.user_id,
            node.id,
        )
        return source_extraction_state(node, head)

    def event_source_currency(self, user_id: str, event_id: str) -> str:
        return self.store._event_source_currency_with_connection(
            self.connection,
            user_id,
            event_id,
        )

    def event_source_projection(self, user_id: str, event_id: str) -> dict[str, Any]:
        return self.store._event_source_projection_with_connection(
            self.connection,
            user_id,
            event_id,
        )

    def get_person_mention(self, mention_id: str) -> PersonMention | None:
        row = self.connection.execute(
            "SELECT content_json FROM person_mentions WHERE id = ?",
            (mention_id,),
        ).fetchone()
        if row is None:
            return None
        return PersonMention.model_validate_json(row["content_json"])

    def list_person_mentions(
        self,
        user_id: str,
        *,
        event_id: str | None = None,
    ) -> list[PersonMention]:
        query = "SELECT content_json FROM person_mentions WHERE user_id = ?"
        values: list[Any] = [user_id]
        if event_id is not None:
            query += " AND event_id = ?"
            values.append(event_id)
        query += " ORDER BY updated_at DESC"
        rows = self.connection.execute(query, values).fetchall()
        return [PersonMention.model_validate_json(row["content_json"]) for row in rows]

    def list_person_identity_candidates(
        self,
        user_id: str,
    ) -> list[PersonIdentityCandidate]:
        rows = self.connection.execute(
            """
            SELECT content_json FROM person_identity_candidates
            WHERE user_id = ? ORDER BY updated_at DESC
            """,
            (user_id,),
        ).fetchall()
        return [PersonIdentityCandidate.model_validate_json(row["content_json"]) for row in rows]

    def save_person_mention(self, mention: PersonMention) -> PersonMention:
        return self.store._save_person_mention_with_connection(self.connection, mention)

    def save_person_identity_candidate(
        self,
        candidate: PersonIdentityCandidate,
    ) -> PersonIdentityCandidate:
        return self.store._save_person_identity_candidate_with_connection(
            self.connection,
            candidate,
        )

    def list_person_identity_suppressions(
        self,
        user_id: str,
        *,
        active: bool | None = None,
    ) -> list[PersonIdentitySuppression]:
        query = "SELECT content_json FROM person_identity_suppressions WHERE user_id = ?"
        values: list[Any] = [user_id]
        if active is not None:
            query += " AND active = ?"
            values.append(1 if active else 0)
        query += " ORDER BY created_at DESC"
        rows = self.connection.execute(query, values).fetchall()
        return [
            PersonIdentitySuppression.model_validate_json(row["content_json"])
            for row in rows
        ]

    def save_person_identity_suppression(
        self,
        suppression: PersonIdentitySuppression,
    ) -> PersonIdentitySuppression:
        return self.store._save_person_identity_suppression_with_connection(
            self.connection,
            suppression,
        )

    def list_edges(
        self,
        user_id: str,
        include_rejected: bool | EdgeType | str = False,
        *,
        source_id: str | None = None,
        target_id: str | None = None,
        edge_type: EdgeType | str | None = None,
    ) -> list[Edge]:
        if isinstance(include_rejected, (EdgeType, str)):
            if edge_type is not None:
                raise TypeError("edge_type 不能重复指定")
            edge_type = include_rejected
            include_rejected = False
        query = "SELECT * FROM graph_edges WHERE user_id = ?"
        values: list[Any] = [user_id]
        if source_id is not None:
            query += " AND source_id = ?"
            values.append(source_id)
        if target_id is not None:
            query += " AND target_id = ?"
            values.append(target_id)
        if edge_type is not None:
            query += " AND edge_type = ?"
            values.append(edge_type.value if isinstance(edge_type, EdgeType) else str(edge_type))
        if not include_rejected:
            query += " AND status NOT IN (?, ?)"
            values.extend([EdgeStatus.REJECTED.value, EdgeStatus.RETIRED.value])
        query += " ORDER BY updated_at DESC"
        rows = self.connection.execute(query, values).fetchall()
        from .local_database import _row_to_edge

        contract = EdgeContract(
            get_memory=self.get_memory,
            store_version_id=self.store_version_id,
        )
        return [contract.annotate(_row_to_edge(row)) for row in rows]

    def adjacent_confirmed_edges(self, user_id: str, node_id: str, *, limit: int = 12,
                                 lower: date | None = None, upper: date | None = None,
                                 scan_budget: int = 120) -> tuple[list[Edge], bool, int]:
        """Read bounded current neighbors, advancing past stale edges before applying the result limit."""
        if not 1 <= limit <= 50:
            raise ValueError("invalid edge page limit")
        if not 1 <= scan_budget <= 500:
            raise ValueError("invalid edge scan budget")
        from .local_database import _row_to_edge

        contract = EdgeContract(get_memory=self.get_memory, store_version_id=self.store_version_id)
        scanned = 0
        budget_exhausted = False
        kinds = sorted(edge_type.value for edge_type in RETRIEVAL_EDGE_TYPES)
        placeholders = ','.join('?' for _ in kinds)
        recent_quota = limit if lower or upper else (limit + 1) // 2
        early_quota = 0 if lower or upper else limit // 2
        lanes: list[list[Edge]] = []
        for direction, quota, lane_budget in (("DESC", recent_quota, scan_budget - scan_budget // 2 if early_quota else scan_budget),
                                               ("ASC", early_quota, scan_budget // 2)):
            if not quota:
                continue
            lane: dict[str, tuple[Edge, str]] = {}
            lane_scanned = 0
            for endpoint_index, endpoint in enumerate(("source_id", "target_id")):
                endpoint_limit = (lane_budget + 1) // 2 if endpoint_index == 0 else lane_budget
                neighbor = "target_id" if endpoint == "source_id" else "source_id"
                sort_key = "graph_edges.updated_at"
                join_neighbor = ""
                if not (lower or upper):
                    join_neighbor = (f" LEFT JOIN memories neighbor ON neighbor.id = graph_edges.{neighbor} "
                                     "AND neighbor.user_id = graph_edges.user_id")
                    sort_key = ("COALESCE(CASE WHEN neighbor.memory_type = 'event' "
                                "AND COALESCE(json_extract(neighbor.content_json, '$.occurred_at_status'), 'valid') = 'valid' "
                                "THEN substr(json_extract(neighbor.content_json, '$.occurred_at'), 1, 10) "
                                "END, graph_edges.updated_at)")
                date_filter = ""
                values: list[Any] = [user_id, node_id, EdgeStatus.CONFIRMED.value, *kinds]
                if lower or upper:
                    date_filter = (f" AND EXISTS (SELECT 1 FROM memories neighbor WHERE neighbor.id = graph_edges.{neighbor} "
                                   "AND (neighbor.memory_type <> 'event' OR ("
                                   "json_extract(neighbor.content_json, '$.occurred_at') IS NOT NULL")
                    if lower:
                        date_filter += " AND substr(json_extract(neighbor.content_json, '$.occurred_at'), 1, 10) >= ?"
                        values.append(lower.isoformat())
                    if upper:
                        date_filter += " AND substr(json_extract(neighbor.content_json, '$.occurred_at'), 1, 10) <= ?"
                        values.append(upper.isoformat())
                    date_filter += ")))"
                last = None
                endpoint_valid = 0
                while endpoint_valid <= quota and lane_scanned < endpoint_limit:
                    window = min(32, endpoint_limit - lane_scanned)
                    cursor_sql = ""
                    cursor_values: list[Any] = []
                    if last:
                        comparator = '<' if direction == 'DESC' else '>'
                        cursor_sql = (f" AND ({sort_key} {comparator} ? OR "
                                      f"({sort_key} = ? AND graph_edges.id {comparator} ?))")
                        cursor_values = [last['neighbor_sort'], last['neighbor_sort'], last['id']]
                    rows = self.connection.execute(
                        f"SELECT graph_edges.*, {sort_key} AS neighbor_sort FROM graph_edges{join_neighbor} "
                        f"WHERE graph_edges.user_id = ? AND graph_edges.{endpoint} = ? AND graph_edges.status = ? "
                        f"AND graph_edges.edge_type IN ({placeholders}) {date_filter}{cursor_sql} "
                        f"ORDER BY neighbor_sort {direction}, graph_edges.id {direction} LIMIT ?",
                        [*values, *cursor_values, window],
                    ).fetchall()
                    scanned += len(rows)
                    lane_scanned += len(rows)
                    for row in rows:
                        edge = contract.annotate(_row_to_edge(row))
                        if retrieval_edge_current(edge, self.get_memory, self.store_version_id):
                            lane[edge.id] = edge, row['neighbor_sort']
                            endpoint_valid += 1
                    if len(rows) < window:
                        break
                    last = rows[-1]
                if lane_scanned >= endpoint_limit:
                    budget_exhausted = True
            lanes.append([edge for edge, _ in sorted(lane.values(), key=lambda item: (item[1], item[0].id),
                                                     reverse=direction == 'DESC')])
        chosen: dict[str, Edge] = {}
        for lane, quota in zip(lanes, (recent_quota, early_quota)):
            for edge in lane[:quota]:
                chosen[edge.id] = edge
        for lane in lanes:
            for edge in lane:
                if len(chosen) >= limit:
                    break
                chosen[edge.id] = edge
        seen_ids = {edge.id for lane in lanes for edge in lane}
        return list(chosen.values())[:limit], len(seen_ids) > limit or budget_exhausted, scanned

    def confirmed_edge(self, user_id: str, edge_id: str) -> Edge | None:
        from .local_database import _row_to_edge

        row = self.connection.execute(
            "SELECT * FROM graph_edges WHERE user_id = ? AND id = ? AND status = ?",
            (user_id, edge_id, EdgeStatus.CONFIRMED.value),
        ).fetchone()
        if row is None:
            return None
        contract = EdgeContract(get_memory=self.get_memory, store_version_id=self.store_version_id)
        return contract.annotate(_row_to_edge(row))

    def save_edge(self, edge: Edge) -> Edge:
        return self.store._save_edge_with_connection(self.connection, edge)

    def save_resource_effect_edge(self, edge: Edge) -> Edge:
        """Write an effect edge only inside the resource-effect review seam."""

        return self.store._save_edge_with_connection(
            self.connection,
            edge,
            allow_resource_effect_writes=True,
        )

    def save_pattern_resource_edge(self, edge: Edge) -> Edge:
        """Write a pattern/resource edge only inside its review seam."""

        return self.store._save_edge_with_connection(
            self.connection,
            edge,
            allow_pattern_resource_writes=True,
        )

    def save_memory_edge_transaction(
        self,
        *,
        memories: list[MemoryRecord] | None = None,
        edges: list[Edge] | None = None,
        pattern_candidate_reviews: list[PatternCandidateReview] | None = None,
        pattern_pair_adjudications: list[Any] | None = None,
        preserve_profile_review_state: bool = False,
        operation_guard: dict[str, Any] | None = None,
        memory_changes: list[dict[str, Any]] | None = None,
    ) -> None:
        # The outer SQLite transaction already owns the operation guard.  Keep
        # accepting the store-level arguments so existing invalidation helpers
        # can run unchanged through this transaction-bound facade.
        del preserve_profile_review_state, operation_guard
        for memory in memories or []:
            self.save_memory(memory)
        for edge in edges or []:
            self.save_edge(edge)
        for review in pattern_candidate_reviews or []:
            self.save_pattern_candidate_review(review)
        for receipt in pattern_pair_adjudications or []:
            self.store._save_pattern_pair_adjudication_with_connection(
                self.connection,
                receipt,
            )
        for change in memory_changes or []:
            self.store._save_memory_change_with_connection(
                self.connection,
                user_id=str(change["user_id"]),
                command_id=str(change["command_id"]),
                source_memory_id=str(change["source_memory_id"]),
                source_revision=str(change["source_revision"]),
                change_kind=str(change["change_kind"]),
                reason=str(change["reason"]),
                affected=list(change.get("affected") or []),
                created_at=str(change["created_at"]),
            )

    def save_pattern_candidate_review(self, review: PatternCandidateReview) -> PatternCandidateReview:
        return self.store._save_pattern_candidate_review_with_connection(self.connection, review)

    def invalidate_pattern_resource_evidence_transaction(
        self,
        user_id: str,
        event_id: str,
        *,
        reason: str = "event_revision",
    ) -> int:
        return self.store._invalidate_pattern_resource_evidence_with_connection(
            self.connection,
            user_id,
            event_id,
            reason=reason,
        )

    def save_insight_confirmation(self, confirmation: InsightConfirmation) -> InsightConfirmation:
        return self.store._save_insight_confirmation_with_connection(self.connection, confirmation)

    def save_resource_effect_review(
        self,
        review: ResourceEffectReviewRecord,
    ) -> ResourceEffectReviewRecord:
        """Persist a candidate-bound effect review in the outer transaction."""

        return self.store._save_resource_effect_review_with_connection(self.connection, review)


def canonical_review_content(payload: dict[str, Any]) -> str:
    """Return deterministic JSON for idempotency hashing."""

    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
