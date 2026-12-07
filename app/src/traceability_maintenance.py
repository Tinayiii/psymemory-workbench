"""Explicit, version-scoped reconciliation of legacy graph projections.

The normal application path never calls this module.  A caller must select a
single SQLite memory-store version and choose ``dry-run`` or ``apply``.  The
reconciler only proposes relations whose source fields contain enough
evidence to rebuild a contract-valid edge; malformed legacy rows are reported
through :class:`EdgeContract` and are deliberately left untouched.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .edge_contract import EDGE_CONTRACT_RULES, EdgeContract, edge_natural_key
from .enums import (
    AnswerMemoryStatus,
    DialogueInsightStatus,
    EdgeStatus,
    EdgeType,
    EventStatus,
    InsightPayloadKind,
    PatternStatus,
    ProfileSection,
    ProfileClaimStatus,
    ResourceStatus,
    VerificationStatus,
)
from .models import (
    AnswerMemory,
    DialogueInsight,
    Edge,
    EventMemory,
    PatternBeliefMemory,
    PersonMemory,
    ResourceMemory,
    UserDynamicsProfile,
    utc_now,
)
from .profile_sources import (
    confirmed_profile_source,
    profile_claims,
    profile_source_edges,
    refresh_profile_sources,
)
from .source_archive import is_source_archive


class _ReadOnlySQLiteMemoryStore:
    """Read-only repository seam used by ``--dry-run``.

    The regular :class:`SQLiteMemoryStore` initializes tables and enables WAL
    on construction, both of which are writes.  Dry-run must be safe for an
    existing database and must fail instead of creating a missing one, so the
    small read-only adapter implements only the connection setup while
    reusing the store's query methods.
    """

    _READ_METHODS = frozenset(
        {
            "get_memory",
            "list_memories",
            "list_edges",
            "query_edges",
            "list_person_mentions",
            "list_person_identity_candidates",
        }
    )

    def __init__(self, database_path: str | Path) -> None:
        from .local_database import SQLiteMemoryStore

        path = Path(database_path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"记忆库文件不存在，dry-run 不会创建新库: {path}")
        self.database_path = path
        self.store_version_id = "default"
        self._store_base = SQLiteMemoryStore

    def _connect(self):
        from .local_database import _ManagedSQLiteConnection

        connection = sqlite3.connect(
            f"{self.database_path.as_uri()}?mode=ro",
            uri=True,
            timeout=10,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA query_only = ON")
        return _ManagedSQLiteConnection(connection)

    def _session_snapshot(self, user_id: str):
        # Dry-run has no mutable read session. Query the read-only database.
        return None

    def __getattr__(self, name: str) -> Any:
        # Delegate only the read methods used by the reconciler and identity
        # projection.  A write-method blacklist is too easy to bypass when a
        # new SQLite helper is added (for example ``rebuild_*``), so the
        # dry-run seam is intentionally a whitelist.
        if name not in self._READ_METHODS:
            raise AttributeError(name)
        base = object.__getattribute__(self, "_store_base")
        method = getattr(base, name)
        if callable(method):
            return method.__get__(self, type(self))
        return method


_TERMINAL_EDGE_STATUSES = frozenset({EdgeStatus.REJECTED, EdgeStatus.RETIRED})
_ACTIVE_EVENT_STATUSES = frozenset({EventStatus.ACTIVE, EventStatus.REVISED})
_CONFIRMED_VERIFICATION = frozenset(
    {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}
)


@dataclass(slots=True)
class _RelationPlan:
    """One user-selectable natural relation and the edges it would write."""

    relation_id: str
    kind: str
    edges: list[Edge]
    evidence: dict[str, Any]
    reason: str
    existing_edge_ids: list[str]
    memory_updates: list[Any] = field(default_factory=list)


class TraceabilityMaintenance:
    """Audit and reconcile relations for exactly one repository context."""

    def __init__(self, repository: Any) -> None:
        self.repository = repository
        self.store_version_id = str(getattr(repository, "store_version_id", "") or "").strip()
        if not self.store_version_id:
            raise ValueError("记忆库版本不能为空")
        self.contract = EdgeContract(
            get_memory=repository.get_memory,
            store_version_id=self.store_version_id,
        )

    def run(
        self,
        user_id: str,
        *,
        mode: str = "dry-run",
        relation_ids: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        """Return a report, optionally applying selected safe relations.

        ``relation_ids=None`` means apply every safe relation in the current
        report.  Passing a collection applies only those exact report IDs;
        unknown IDs are returned in ``selection_not_found`` and never cause a
        best-effort or cross-relation write.
        """

        normalized_user_id = str(user_id or "").strip()
        if not normalized_user_id:
            raise ValueError("用户不能为空")
        normalized_mode = str(mode or "").strip().lower()
        if normalized_mode not in {"dry-run", "dry_run", "apply"}:
            raise ValueError("维护模式必须是 dry-run 或 apply")
        normalized_mode = "dry-run" if normalized_mode == "dry_run" else normalized_mode

        report, plans = self._inspect(normalized_user_id)
        report["mode"] = normalized_mode
        if normalized_mode == "dry-run":
            return report

        selected = None if relation_ids is None else {
            str(value).strip() for value in relation_ids if str(value).strip()
        }
        plan_by_id = {plan.relation_id: plan for plan in plans}
        chosen = [
            plan
            for plan in plans
            if selected is None or plan.relation_id in selected
        ]
        report["selection"] = sorted(selected) if selected is not None else None
        report["selection_not_found"] = (
            sorted(selected - set(plan_by_id)) if selected is not None else []
        )

        if chosen:
            edges = [edge for plan in chosen for edge in plan.edges]
            memory_updates = self._merge_memory_updates(
                [memory for plan in chosen for memory in plan.memory_updates]
            )
            # The concrete SQLite seam owns the transaction.  If one edge is
            # rejected, none of the selected relations becomes partially
            # visible.  Profile source recovery is carried in the same batch
            # so a restored source ID cannot disappear on the next profile
            # refresh.
            transaction = getattr(
                self.repository,
                "save_memory_edge_transaction",
                None,
            )
            if callable(transaction):
                preserve_profile = any(
                    isinstance(memory, UserDynamicsProfile)
                    for memory in memory_updates
                )
                if preserve_profile:
                    transaction(
                        memories=memory_updates,
                        edges=edges,
                        preserve_profile_review_state=True,
                    )
                else:
                    transaction(memories=memory_updates, edges=edges)
            else:
                # The maintenance command is primarily a SQLite seam, but a
                # small repository double can still exercise the planner.  A
                # repository without the atomic batch method is not allowed
                # to silently half-apply a profile recovery.
                if memory_updates:
                    raise TypeError("维护回填需要支持记忆与边的原子事务")
                add_edge = getattr(self.repository, "add_edge", None)
                if not callable(add_edge):
                    raise TypeError("维护回填仓库不支持边写入")
                for edge in edges:
                    add_edge(edge)

        after, _ = self._inspect(normalized_user_id)
        applied_ids = [plan.relation_id for plan in chosen]
        report["applied_relations"] = [
            self._plan_payload(plan) for plan in chosen
        ]
        report["post_apply"] = after
        report["remaining_backfillable_relations"] = after["backfillable_relations"]
        report["idempotent"] = not bool(after["backfillable_relations"])
        report["summary"] = self._summary(
            report,
            applied_count=len(applied_ids),
            remaining_count=len(after["backfillable_relations"]),
        )
        return report

    def _inspect(self, user_id: str) -> tuple[dict[str, Any], list[_RelationPlan]]:
        memories = [
            item
            for item in self.repository.list_memories(user_id)
            if getattr(item, "user_id", None) == user_id
        ]
        memory_by_id = {item.id: item for item in memories}
        edges = self.repository.list_edges(user_id, include_rejected=True)
        existing_by_key: dict[tuple[Any, ...], Edge] = {}
        same_pattern_unordered: dict[frozenset[str], Edge] = {}
        for edge in edges:
            key = self._edge_key(edge)
            if key not in existing_by_key:
                existing_by_key[key] = edge
            if self._edge_type_value(edge) == EdgeType.SAME_PATTERN.value:
                pair = frozenset((str(edge.source_id), str(edge.target_id)))
                if len(pair) == 2 and pair not in same_pattern_unordered:
                    same_pattern_unordered[pair] = edge

        illegal_edges = [
            self._illegal_edge_payload(edge, self.contract.audit(edge))
            for edge in edges
            if self.contract.audit(edge)
        ]
        incomplete: list[dict[str, Any]] = []
        incomplete_keys: set[tuple[str, str, str]] = set()
        plans: dict[str, _RelationPlan] = {}
        missing_by_relation: dict[str, dict[str, Any]] = {}

        def add_incomplete(
            object_type: str,
            object_id: str,
            reason: str,
            **details: Any,
        ) -> None:
            key = (object_type, object_id, reason)
            if key in incomplete_keys:
                return
            incomplete_keys.add(key)
            incomplete.append(
                {
                    "object_type": object_type,
                    "object_id": object_id,
                    "reason": reason,
                    **details,
                }
            )

        def add_plan(
            *,
            relation_id: str,
            kind: str,
            desired_edges: list[Edge],
            evidence: dict[str, Any],
            reason: str,
            clear_evidence: bool = True,
            memory_updates: list[Any] | None = None,
        ) -> None:
            pending_memory_updates = self._merge_memory_updates(memory_updates or [])
            if not desired_edges and not pending_memory_updates:
                return
            writable: list[Edge] = []
            existing_ids: list[str] = []
            for desired in desired_edges:
                existing = self._existing_for(
                    desired,
                    existing_by_key,
                    same_pattern_unordered,
                )
                if existing is not None:
                    existing_ids.append(existing.id)
                prepared = self._prepare(desired, add_incomplete, relation_id)
                if prepared is None:
                    continue
                if not self._needs_write(prepared, existing):
                    continue
                if existing is not None:
                    prepared = prepared.model_copy(
                        update={
                            "id": existing.id,
                            "created_at": existing.created_at,
                        }
                    )
                writable.append(prepared)
            if not writable and not pending_memory_updates:
                return
            payload = {
                "relation_id": relation_id,
                "kind": kind,
                "reason": reason,
                "clear_evidence": clear_evidence,
                "existing_edge_ids": list(dict.fromkeys(existing_ids)),
                "edges": [self._edge_payload(edge) for edge in writable],
                "memory_update_ids": [item.id for item in pending_memory_updates],
                "evidence": evidence,
            }
            previous_payload = missing_by_relation.get(relation_id)
            if previous_payload is None:
                missing_by_relation[relation_id] = payload
            else:
                previous_payload["edges"] = [
                    self._edge_payload(edge)
                    for edge in self._merge_planned_edges(
                        [Edge.model_validate(item) for item in previous_payload["edges"]],
                        writable,
                    )
                ]
                previous_payload["existing_edge_ids"] = list(
                    dict.fromkeys(
                        [
                            *previous_payload.get("existing_edge_ids", []),
                            *existing_ids,
                        ]
                    )
                )
                previous_payload["memory_update_ids"] = list(
                    dict.fromkeys(
                        [
                            *previous_payload.get("memory_update_ids", []),
                            *[item.id for item in pending_memory_updates],
                        ]
                    )
                )
                previous_payload["evidence"] = self._merge_evidence(
                    previous_payload.get("evidence", {}), evidence
                )
            if clear_evidence:
                incoming_plan = _RelationPlan(
                    relation_id=relation_id,
                    kind=kind,
                    edges=writable,
                    evidence=evidence,
                    reason=reason,
                    existing_edge_ids=list(dict.fromkeys(existing_ids)),
                    memory_updates=pending_memory_updates,
                )
                previous_plan = plans.get(relation_id)
                if previous_plan is None:
                    plans[relation_id] = incoming_plan
                else:
                    plans[relation_id] = _RelationPlan(
                        relation_id=relation_id,
                        kind=previous_plan.kind,
                        edges=self._merge_planned_edges(
                            previous_plan.edges, incoming_plan.edges
                        ),
                        evidence=self._merge_evidence(
                            previous_plan.evidence, incoming_plan.evidence
                        ),
                        reason=previous_plan.reason,
                        existing_edge_ids=list(
                            dict.fromkeys(
                                [
                                    *previous_plan.existing_edge_ids,
                                    *incoming_plan.existing_edge_ids,
                                ]
                            )
                        ),
                        memory_updates=self._merge_memory_updates(
                            [
                                *previous_plan.memory_updates,
                                *incoming_plan.memory_updates,
                            ]
                        ),
                    )

        # Event -> source archive provenance can be recovered from the stable
        # raw_ref convention without inspecting or re-sending source text.
        archive_by_ref = {
            str(event.raw_ref): event
            for event in memories
            if isinstance(event, EventMemory)
            and is_source_archive(event)
            and event.raw_ref
        }
        for event in memories:
            if not isinstance(event, EventMemory) or is_source_archive(event):
                continue
            raw_ref = str(event.raw_ref or "")
            match = re.match(r"^(.+#chunk-\d+)::event-\d+$", raw_ref)
            archive = archive_by_ref.get(match.group(1)) if match else None
            if archive is None:
                continue
            add_plan(
                relation_id=self._relation_id("archive-derived", event.id, archive.id),
                kind="event_archive_derived_from",
                desired_edges=[
                    Edge(
                        user_id=user_id,
                        source_id=event.id,
                        target_id=archive.id,
                        edge_type=EdgeType.DERIVED_FROM,
                        status=EdgeStatus.CONFIRMED,
                        properties={
                            "source": "traceability_reconcile",
                            "creation_reason": "legacy_raw_ref",
                            "raw_ref": archive.raw_ref,
                        },
                    )
                ],
                evidence={"event_id": event.id, "archive_id": archive.id, "raw_ref": raw_ref},
                reason="raw_ref explicitly identifies the source archive",
            )

        # DialogueInsight -> EventMemory provenance and candidate SAME_PATTERN
        # relations are explicit in the insight's source_event_ids field.
        for insight in memories:
            if not isinstance(insight, DialogueInsight):
                continue
            source_events = [
                memory_by_id.get(event_id)
                for event_id in dict.fromkeys(insight.source_event_ids)
            ]
            for event in source_events:
                if not isinstance(event, EventMemory):
                    add_incomplete(
                        "dialogue_insight",
                        insight.id,
                        "missing_source_event",
                        event_id=str(getattr(event, "id", "")),
                    )
                    continue
                add_plan(
                    relation_id=self._relation_id("insight-derived", insight.id, event.id),
                    kind="insight_derived_from_event",
                    desired_edges=[
                        Edge(
                            user_id=user_id,
                            source_id=insight.id,
                            target_id=event.id,
                            edge_type=EdgeType.DERIVED_FROM,
                            status=EdgeStatus.CONFIRMED,
                            properties={
                                "source": "traceability_reconcile",
                                "creation_reason": "insight_source_event_ids",
                            },
                        )
                    ],
                    evidence={"insight_id": insight.id, "event_id": event.id},
                    reason="insight source_event_ids explicitly identify the event",
                )
            if insight.payload_kind not in {InsightPayloadKind.PATTERN, InsightPayloadKind.EDGE}:
                continue
            if len(insight.source_event_ids) < 2:
                continue
            left_id, right_id = insight.source_event_ids[:2]
            left = memory_by_id.get(left_id)
            right = memory_by_id.get(right_id)
            if not isinstance(left, EventMemory) or not isinstance(right, EventMemory):
                add_incomplete(
                    "dialogue_insight",
                    insight.id,
                    "pattern_source_events_missing",
                    event_ids=[left_id, right_id],
                )
                continue
            left_id, right_id = sorted((left.id, right.id))
            add_plan(
                relation_id=self._relation_id("same-pattern", left_id, right_id),
                kind="same_pattern_candidate",
                desired_edges=[
                    Edge(
                        user_id=user_id,
                        source_id=left_id,
                        target_id=right_id,
                        edge_type=EdgeType.SAME_PATTERN,
                        status=EdgeStatus.PROPOSED,
                        properties={
                            "source": "traceability_reconcile",
                            "creation_reason": "pattern_insight_source_events",
                            "created_from": insight.id,
                            "insight_id": insight.id,
                            "evidence_event_ids": [left_id, right_id],
                            "evidence_items": [
                                {
                                    "evidence_id": self._hash_id(
                                        "same-pattern-evidence",
                                        insight.id,
                                        left_id,
                                        right_id,
                                    ),
                                    "source_id": left_id,
                                    "target_id": right_id,
                                    "insight_id": insight.id,
                                    "evidence_event_ids": [left_id, right_id],
                                    "status": "active",
                                }
                            ],
                            "label": "由候选模式洞察提出",
                        },
                    )
                ],
                evidence={
                    "insight_id": insight.id,
                    "event_ids": [left_id, right_id],
                },
                reason="pattern insight explicitly identifies both events",
            )

        # Answers already carry a quote/evidence_text and event IDs.  They are
        # safe to project even while unreviewed, but remain proposed until the
        # answer itself is confirmed.
        for answer in memories:
            if not isinstance(answer, AnswerMemory):
                continue
            event_ids = list(dict.fromkeys([*answer.evidence_event_ids, *answer.source_event_ids]))
            if not event_ids:
                continue
            if not str(answer.evidence_text or "").strip():
                add_incomplete(
                    "answer",
                    answer.id,
                    "missing_evidence_text",
                    event_ids=event_ids,
                )
                continue
            for event_id in event_ids:
                event = memory_by_id.get(event_id)
                if not isinstance(event, EventMemory):
                    add_incomplete(
                        "answer",
                        answer.id,
                        "missing_evidence_event",
                        event_id=event_id,
                    )
                    continue
                status = self._answer_edge_status(answer, event)
                event_version = event.updated_at.isoformat()
                answer_version = answer.updated_at.isoformat()
                evidence_id = self._hash_id(
                    "answer-evidence",
                    answer.id,
                    event.id,
                    EdgeType.ANSWER_EVIDENCE.value,
                )
                add_plan(
                    relation_id=self._relation_id("answer-evidence", answer.id, event.id),
                    kind="answer_evidence",
                    desired_edges=[
                        Edge(
                            user_id=user_id,
                            source_id=answer.id,
                            target_id=event.id,
                            edge_type=EdgeType.ANSWER_EVIDENCE,
                            status=status,
                            confidence=answer.confidence,
                            properties={
                                "source": "traceability_reconcile",
                                "creation_reason": "answer_evidence_event_ids",
                                "answer_version": answer_version,
                                "event_version": event_version,
                                "evidence_text": answer.evidence_text,
                                "source_answer_ids": list(answer.source_answer_ids) or [answer.id],
                                "evidence_items": [
                                    {
                                        "evidence_id": evidence_id,
                                        "source_id": answer.id,
                                        "target_id": event.id,
                                        "source_version": answer_version,
                                        "target_version": event_version,
                                        "status": status.value,
                                        "evidence_text": answer.evidence_text,
                                    }
                                ],
                            },
                        )
                    ],
                    evidence={
                        "answer_id": answer.id,
                        "event_id": event.id,
                        "evidence_text": answer.evidence_text,
                    },
                    reason="answer evidence_event_ids and evidence_text are explicit",
                )

        # PatternBeliefMemory is the source of truth for both physical
        # projections.  Missing evidence events are reported, while valid
        # event pairs can still be repaired in the same run.
        for pattern in memories:
            if not isinstance(pattern, PatternBeliefMemory):
                continue
            event_ids = list(dict.fromkeys(pattern.evidence_event_ids))
            if not event_ids:
                add_incomplete(
                    "pattern",
                    pattern.id,
                    "missing_evidence_event_ids",
                )
                continue
            events_for_pattern: list[EventMemory] = []
            for event_id in event_ids:
                event = memory_by_id.get(event_id)
                if not isinstance(event, EventMemory) or event.user_id != user_id:
                    add_incomplete(
                        "pattern",
                        pattern.id,
                        "missing_evidence_event",
                        event_id=event_id,
                    )
                    continue
                events_for_pattern.append(event)
            if not events_for_pattern:
                continue
            status = self._pattern_edge_status(pattern, events_for_pattern)
            from . import local_app as facade

            generated = facade._pattern_projection_edges(
                pattern,
                events_for_pattern,
                status=status,
                source_insight_id=pattern.source_insight_id,
                evidence_review_status=pattern.evidence_review_status,
                evidence_review_reason=pattern.evidence_review_reason or "",
                evidence_review_event_ids=pattern.evidence_review_event_ids,
                retired_reason="pattern_retired" if status == EdgeStatus.RETIRED else "",
            )
            for event in events_for_pattern:
                pair_edges = [
                    edge
                    for edge in generated
                    if event.id in {edge.source_id, edge.target_id}
                    and edge.edge_type in {EdgeType.PATTERN_INSTANCE, EdgeType.PATTERN_EVIDENCE}
                ]
                existing_pair = [
                    self._existing_for(edge, existing_by_key, same_pattern_unordered)
                    for edge in pair_edges
                ]
                pair_status = self._synchronized_pattern_status(
                    status,
                    [
                        existing.status
                        for existing in existing_pair
                        if existing is not None
                        and not existing.properties.get("edge_contract_anomalies")
                    ],
                )
                pair_edges = [
                    self._with_edge_status(edge, pair_status)
                    for edge in pair_edges
                ]
                add_plan(
                    relation_id=self._relation_id("pattern-projection", pattern.id, event.id),
                    kind="pattern_dual_projection",
                    desired_edges=pair_edges,
                    evidence={
                        "pattern_id": pattern.id,
                        "event_id": event.id,
                        "event_version": event.updated_at.isoformat(),
                        "pattern_version": pattern.updated_at.isoformat(),
                    },
                    reason="pattern evidence_event_ids explicitly require both projections",
                )

        # Resource evidence is intentionally stricter than a bare
        # evidence_event_ids list.  A promoted resource insight must carry an
        # event, a resource identity, and a non-empty usage quote.
        resource_insights = [
            item
            for item in memories
            if isinstance(item, DialogueInsight)
            and item.payload_kind == InsightPayloadKind.RESOURCE
            and item.status == DialogueInsightStatus.PROMOTED
            and item.verification_status in _CONFIRMED_VERIFICATION
        ]
        resource_by_key: dict[tuple[str, str], list[ResourceMemory]] = {}
        for resource in memories:
            if not isinstance(resource, ResourceMemory):
                continue
            resource_by_key.setdefault(
                (self._resource_key(resource.name), self._value(resource.resource_type)),
                [],
            ).append(resource)
        usage_insight_keys: set[tuple[str, str]] = set()
        for insight in resource_insights:
            metadata = insight.metadata if isinstance(insight.metadata, dict) else {}
            event_id = str(metadata.get("source_event_id") or "").strip()
            if not event_id and insight.source_event_ids:
                event_id = str(insight.source_event_ids[0]).strip()
            event = memory_by_id.get(event_id)
            evidence_text = str(metadata.get("evidence_text") or "").strip()
            resource_id = str(metadata.get("resource_id") or "").strip()
            resource: ResourceMemory | None = None
            if resource_id:
                selected = memory_by_id.get(resource_id)
                if isinstance(selected, ResourceMemory) and selected.user_id == user_id:
                    resource = selected
            if resource is None:
                name = str(metadata.get("name") or metadata.get("resource_name") or "").strip()
                raw_type = str(metadata.get("resource_type") or "").strip().lower()
                matches = resource_by_key.get((self._resource_key(name), raw_type), [])
                if len(matches) == 1:
                    resource = matches[0]
                elif len(matches) > 1:
                    add_incomplete(
                        "resource",
                        insight.id,
                        "ambiguous_resource_target",
                        event_id=event_id,
                        candidate_ids=[item.id for item in matches],
                    )
                    continue
            if not isinstance(event, EventMemory) or event.user_id != user_id:
                add_incomplete(
                    "resource",
                    insight.id,
                    "missing_usage_event",
                    event_id=event_id,
                )
                continue
            if event_id not in insight.source_event_ids:
                add_incomplete(
                    "resource",
                    insight.id,
                    "usage_event_not_in_insight_sources",
                    event_id=event_id,
                )
                continue
            if not evidence_text:
                add_incomplete(
                    "resource",
                    insight.id,
                    "missing_explicit_usage_evidence",
                    event_id=event_id,
                )
                continue
            if resource is None:
                add_incomplete(
                    "resource",
                    insight.id,
                    "missing_resource_target",
                    event_id=event_id,
                )
                continue
            usage_key = (event.id, resource.id)
            usage_insight_keys.add(usage_key)
            status = (
                EdgeStatus.RETIRED
                if event.status not in _ACTIVE_EVENT_STATUSES
                or resource.status == ResourceStatus.RETIRED
                else EdgeStatus.CONFIRMED
            )
            event_version = event.updated_at.isoformat()
            resource_version = resource.updated_at.isoformat()
            evidence_id = self._hash_id(
                "resource-evidence",
                event.id,
                resource.id,
                EdgeType.USED_RESOURCE.value,
                insight.id,
            )
            add_plan(
                relation_id=self._relation_id("used-resource", event.id, resource.id),
                kind="used_resource",
                desired_edges=[
                    Edge(
                        user_id=user_id,
                        source_id=event.id,
                        target_id=resource.id,
                        edge_type=EdgeType.USED_RESOURCE,
                        status=status,
                        confidence=self._optional_float(metadata.get("confidence")),
                        properties={
                            "source": "traceability_reconcile",
                            "creation_reason": "explicit_resource_usage_evidence",
                            "created_from": insight.id,
                            "resource_name": resource.name,
                            "resource_type": self._value(resource.resource_type),
                            "event_version": event_version,
                            "resource_version": resource_version,
                            "evidence_text": evidence_text,
                            "evidence_event_ids": [event.id],
                            "evidence_items": [
                                {
                                    "evidence_id": evidence_id,
                                    "source_id": event.id,
                                    "target_id": resource.id,
                                    "source_version": event_version,
                                    "target_version": resource_version,
                                    "evidence_text": evidence_text,
                                    "status": "retired" if status == EdgeStatus.RETIRED else "active",
                                    "review_record_id": insight.id,
                                }
                            ],
                        },
                    )
                ],
                evidence={
                    "insight_id": insight.id,
                    "event_id": event.id,
                    "resource_id": resource.id,
                    "evidence_text": evidence_text,
                },
                reason="promoted resource insight contains explicit usage evidence",
            )

        for resource in memories:
            if not isinstance(resource, ResourceMemory) or not resource.evidence_event_ids:
                continue
            usage_edges = [
                edge
                for edge in edges
                if edge.edge_type == EdgeType.USED_RESOURCE
                and edge.target_id == resource.id
            ]
            for usage_edge in usage_edges:
                if not self._has_explicit_usage_evidence(usage_edge):
                    add_incomplete(
                        "resource_edge",
                        usage_edge.id,
                        "missing_explicit_usage_evidence",
                        resource_id=resource.id,
                        event_id=usage_edge.source_id,
                    )
            has_usage = bool(usage_edges)
            explicit_match = any(
                (event_id, resource.id) in usage_insight_keys
                for event_id in resource.evidence_event_ids
            )
            if not has_usage and not explicit_match:
                add_incomplete(
                    "resource",
                    resource.id,
                    "evidence_event_ids_without_explicit_usage",
                    event_ids=list(resource.evidence_event_ids),
                )

        # Participant relations are delegated to the identity workflow's pure
        # projection builder.  New uncertain projections are not applied; a
        # missing edge is safe only when the identity and event gates already
        # produce a confirmed edge.
        # The repository intentionally does not know the application object;
        # the service attaches this callback before invoking us.
        if callable(getattr(self, "_participant_edges_for_event", None)):
            participant_builder = self._participant_edges_for_event
        else:
            participant_builder = None
        if participant_builder is not None:
            for event in memories:
                if not isinstance(event, EventMemory) or is_source_archive(event):
                    continue
                try:
                    participant_edges = participant_builder(event)
                except (ValueError, TypeError):
                    continue
                for edge in participant_edges:
                    existing = self._existing_for(edge, existing_by_key, same_pattern_unordered)
                    if existing is None and edge.status != EdgeStatus.CONFIRMED:
                        continue
                    add_plan(
                        relation_id=self._relation_id("participant", edge.source_id, edge.target_id),
                        kind="participant_aggregate",
                        desired_edges=[edge],
                        evidence={
                            "event_id": edge.source_id,
                            "person_id": edge.target_id,
                            "status": self._status_value(edge),
                        },
                        reason="identity workflow recomputed a contract-valid aggregate",
                    )

        # Profile relations are already aggregated by claim and preserve old
        # evidence items/revisions.  A source-less claim is reported unless a
        # legacy PersonMemory projection names the exact source explicitly.
        for profile in memories:
            if not isinstance(profile, UserDynamicsProfile):
                continue
            refreshed = refresh_profile_sources(profile, self.repository.get_memory)
            # Older profile writes copied an explicit person effect into the
            # PersonMemory compatibility projection before claim-level source
            # IDs existed.  Recover only those named person IDs (and their
            # named event IDs); never infer a source from co-occurrence.
            legacy_effects: dict[str, list[tuple[str, list[str]]]] = {}
            for person in memories:
                if not isinstance(person, PersonMemory):
                    continue
                for effect in person.profile_effects:
                    legacy_effects.setdefault(effect.claim_id, []).append(
                        (person.id, list(effect.evidence_event_ids))
                    )
            profile_claim_updates: dict[str, Any] = {}
            legacy_recovery_changed = False
            recovered_claim_ids: set[str] = set()
            for claim in profile_claims(refreshed):
                legacy = legacy_effects.get(claim.id, [])
                source_ids = list(claim.source_memory_ids)
                evidence_ids = list(claim.evidence_event_ids)
                changed = False
                for person_id, effect_event_ids in legacy:
                    person = memory_by_id.get(person_id)
                    if isinstance(person, PersonMemory):
                        if confirmed_profile_source(person, user_id):
                            if person_id not in source_ids:
                                source_ids.append(person_id)
                                changed = True
                        else:
                            add_incomplete(
                                "profile_claim",
                                claim.id,
                                "legacy_profile_effect_source_unconfirmed",
                                profile_id=profile.id,
                                person_id=person_id,
                            )
                    for event_id in effect_event_ids:
                        if event_id not in evidence_ids:
                            evidence_ids.append(event_id)
                            changed = True
                if changed:
                    legacy_recovery_changed = True
                    recovered_claim_ids.add(claim.id)
                    claim = claim.model_copy(
                        update={
                            "source_memory_ids": source_ids,
                            "evidence_event_ids": evidence_ids,
                            # The embedded projection is historical evidence,
                            # not a fresh user review of the claim.  Keep the
                            # restored aggregate proposed until the user can
                            # reaffirm the newly recovered source/version.
                            "evidence_review_status": "needs_review",
                            "source_completeness": "incomplete",
                        }
                    )
                profile_claim_updates[claim.id] = claim
                if claim.status == ProfileClaimStatus.RETIRED:
                    continue
                for source_id in claim.source_memory_ids:
                    source = self.repository.get_memory(source_id)
                    if not confirmed_profile_source(source, user_id):
                        add_incomplete(
                            "profile_claim",
                            claim.id,
                            "unconfirmed_or_missing_l2_source",
                            profile_id=profile.id,
                            source_id=source_id,
                        )
                for event_id in claim.evidence_event_ids:
                    event = self.repository.get_memory(event_id)
                    if not isinstance(event, EventMemory) or event.user_id != user_id:
                        add_incomplete(
                            "profile_claim",
                            claim.id,
                            "missing_evidence_event",
                            profile_id=profile.id,
                            event_id=event_id,
                        )
                    elif event.status not in _ACTIVE_EVENT_STATUSES:
                        add_incomplete(
                            "profile_claim",
                            claim.id,
                            "inactive_evidence_event",
                            profile_id=profile.id,
                            event_id=event_id,
                        )
                confirmed_sources = [
                    source_id
                    for source_id in claim.source_memory_ids
                    if confirmed_profile_source(
                        self.repository.get_memory(source_id),
                        user_id,
                    )
                ]
                if not confirmed_sources:
                    add_incomplete(
                        "profile_claim",
                        claim.id,
                        "no_confirmed_l2_source",
                        profile_id=profile.id,
                        evidence_event_ids=list(claim.evidence_event_ids),
                    )
            profile_edges_profile = refreshed
            if profile_claim_updates:
                profile_edges_profile = refreshed.model_copy(
                    update={
                        section.value: [
                            profile_claim_updates.get(claim.id, claim)
                            for claim in getattr(refreshed, section.value)
                        ]
                        for section in ProfileSection
                    }
                )
            profile_edges = profile_source_edges(
                profile_edges_profile,
                edges,
                self.repository.get_memory,
            )
            if legacy_recovery_changed:
                # Keep the recovered claim-level IDs durable.  Without this
                # memory write, a later profile refresh still sees an empty
                # source list and retires the newly reconstructed edges.
                add_plan(
                    relation_id=self._relation_id("profile-source-recovery", profile.id),
                    kind="profile_legacy_source_recovery",
                    desired_edges=profile_edges,
                    evidence={
                        "profile_id": profile.id,
                        "recovered_claim_ids": [
                            claim_id for claim_id in sorted(recovered_claim_ids)
                        ],
                    },
                    reason="legacy profile_effects explicitly name profile sources and events",
                    memory_updates=[
                        profile_edges_profile.model_copy(update={"updated_at": utc_now()})
                    ],
                )
                # The recovery plan owns all changed profile projections so a
                # user selecting relation IDs cannot apply only an edge while
                # dropping the corresponding source-memory update.
                continue
            grouped: dict[str, list[Edge]] = {}
            for edge in profile_edges:
                kind = (
                    "profile_l2_source"
                    if edge.edge_type == EdgeType.DERIVED_FROM
                    else "profile_event_evidence"
                )
                grouped.setdefault(
                    self._relation_id(kind, profile.id, edge.target_id),
                    [],
                ).append(edge)
            for relation_id, desired in grouped.items():
                edge = desired[0]
                add_plan(
                    relation_id=relation_id,
                    kind=(
                        "profile_l2_source"
                        if edge.edge_type == EdgeType.DERIVED_FROM
                        else "profile_event_evidence"
                    ),
                    desired_edges=desired,
                    evidence={
                        "profile_id": profile.id,
                        "target_id": edge.target_id,
                        "edge_type": self._edge_type_value(edge),
                    },
                    reason="profile claims explicitly retain source/event IDs and audit history",
                )

        serialized_plans = [self._plan_payload(plan) for plan in plans.values()]
        serialized_plans.sort(key=lambda item: item["relation_id"])
        report = {
            "user_id": user_id,
            "store_version_id": self.store_version_id,
            "memory_count": len(memories),
            "edge_count": len(edges),
            "illegal_edges": illegal_edges,
            "missing_projections": sorted(
                missing_by_relation.values(), key=lambda item: item["relation_id"]
            ),
            "backfillable_relations": serialized_plans,
            "source_incomplete_objects": sorted(
                incomplete,
                key=lambda item: (item["object_type"], item["object_id"], item["reason"]),
            ),
        }
        report["summary"] = self._summary(report)
        return report, list(plans.values())

    def _prepare(
        self,
        edge: Edge,
        add_incomplete: Any,
        relation_id: str,
    ) -> Edge | None:
        try:
            return self.contract.prepare(edge)
        except (ValueError, TypeError) as exc:
            add_incomplete(
                "relation",
                relation_id,
                "generated_edge_contract_rejected",
                edge_type=self._edge_type_value(edge),
                source_id=edge.source_id,
                target_id=edge.target_id,
                detail=str(exc),
            )
            return None

    def _needs_write(self, desired: Edge, existing: Edge | None) -> bool:
        if existing is None:
            return True
        # ``list_edges`` annotates legacy contract violations in-memory.  A
        # repair pass must not silently turn that audit finding into a rewrite
        # (including adding missing properties or changing its lifecycle).
        if existing.properties.get("edge_contract_anomalies"):
            return False
        # SAME_PATTERN is read as an undirected relation for legacy rows, but
        # SQLite still stores a directed natural key.  A reversed legacy row
        # must therefore remain untouched: attempting to reuse its id with a
        # canonicalized direction would violate the storage seam's id check.
        if edge_natural_key(existing) != edge_natural_key(desired):
            return False
        existing_status = self._status_value(existing)
        desired_status = self._status_value(desired)
        # A maintenance run must never resurrect an explicit terminal
        # decision.  A confirmed candidate also outranks a proposed legacy
        # reconstruction, so a candidate backfill cannot downgrade it.
        if existing_status in {item.value for item in _TERMINAL_EDGE_STATUSES}:
            return desired_status in {item.value for item in _TERMINAL_EDGE_STATUSES} and (
                existing_status != desired_status
                or self._required_properties_differ(existing, desired)
            )
        if desired_status == EdgeStatus.PROPOSED.value and existing_status == EdgeStatus.CONFIRMED.value:
            # Source projections are explicitly reopened when their source
            # review/evidence gate is no longer current.  Other proposed
            # reconstructions must never downgrade a user-confirmed edge.
            if self._is_explicitly_reopened_projection(desired):
                return True
            return False
        if existing_status != desired_status:
            return True
        return self._required_properties_differ(existing, desired)

    @staticmethod
    def _is_explicitly_reopened_projection(edge: Edge) -> bool:
        edge_type = EdgeType(edge.edge_type)
        if edge_type in {
            EdgeType.PATTERN_INSTANCE,
            EdgeType.PATTERN_EVIDENCE,
        }:
            return edge.properties.get("evidence_review_status") == "needs_review"
        if edge_type in {EdgeType.DERIVED_FROM, EdgeType.PROFILE_EVIDENCE}:
            return (
                edge.properties.get("source") == "profile_claim_review"
                and edge.properties.get("evidence_review_status") == "needs_review"
            )
        if edge_type == EdgeType.PARTICIPANT:
            return edge.properties.get("source") == "participant_identity_recompute"
        return False

    def _required_properties_differ(self, existing: Edge, desired: Edge) -> bool:
        try:
            edge_type = EdgeType(desired.edge_type)
        except (TypeError, ValueError):
            return True
        rule = EDGE_CONTRACT_RULES.get(edge_type)
        if rule is None:
            return True
        for name in rule.required_audit_properties:
            if name == "store_version_id":
                continue
            if name == "evidence_items":
                if not self._evidence_items_cover(
                    existing.properties.get(name), desired.properties.get(name)
                ):
                    return True
                continue
            if self._stable_value(existing.properties.get(name)) != self._stable_value(
                desired.properties.get(name)
            ):
                return True
        return False

    @classmethod
    def _evidence_items_cover(cls, existing: Any, desired: Any) -> bool:
        """Treat the durable evidence collection as an append-only superset."""

        if not isinstance(existing, list) or not isinstance(desired, list):
            return cls._stable_value(existing) == cls._stable_value(desired)
        existing_by_id = {
            cls._stable_value(item.get("evidence_id"))
            if isinstance(item, dict) and item.get("evidence_id")
            else cls._stable_value(item): item
            for item in existing
        }
        for item in desired:
            identity = (
                cls._stable_value(item.get("evidence_id"))
                if isinstance(item, dict) and item.get("evidence_id")
                else cls._stable_value(item)
            )
            previous = existing_by_id.get(identity)
            if previous is None:
                return False
            if isinstance(item, dict) and isinstance(previous, dict):
                if any(previous.get(key) != value for key, value in item.items()):
                    return False
            elif cls._stable_value(previous) != cls._stable_value(item):
                return False
        return True

    def _existing_for(
        self,
        desired: Edge,
        existing_by_key: dict[tuple[Any, ...], Edge],
        same_pattern_unordered: dict[frozenset[str], Edge],
    ) -> Edge | None:
        found = existing_by_key.get(self._edge_key(desired))
        if found is not None:
            return found
        if self._edge_type_value(desired) == EdgeType.SAME_PATTERN.value:
            return same_pattern_unordered.get(
                frozenset((str(desired.source_id), str(desired.target_id)))
            )
        return None

    @staticmethod
    def _edge_key(edge: Edge) -> tuple[str, str, str]:
        return (str(edge.source_id), str(edge.target_id), str(getattr(edge.edge_type, "value", edge.edge_type)))

    @staticmethod
    def _status_value(value: Any) -> str:
        return str(getattr(value, "status", value).value if hasattr(getattr(value, "status", value), "value") else getattr(value, "status", value))

    @staticmethod
    def _edge_type_value(edge: Edge) -> str:
        return str(getattr(edge.edge_type, "value", edge.edge_type))

    @staticmethod
    def _value(value: Any) -> str:
        return str(getattr(value, "value", value))

    @staticmethod
    def _resource_key(value: Any) -> str:
        return re.sub(r"[^\w\u4e00-\u9fff]+", "", str(value or "").strip().casefold())

    @staticmethod
    def _optional_float(value: Any) -> float | None:
        try:
            return float(value) if value is not None and str(value).strip() else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _has_explicit_usage_evidence(edge: Edge) -> bool:
        """Recognize a usage quote without treating a bare event ID as proof."""

        if str(edge.properties.get("evidence_text") or "").strip():
            return True
        evidence_items = edge.properties.get("evidence_items")
        if not isinstance(evidence_items, list):
            return False
        return any(
            isinstance(item, dict)
            and str(item.get("evidence_text") or "").strip()
            for item in evidence_items
        )

    @staticmethod
    def _stable_value(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))

    @staticmethod
    def _hash_id(prefix: str, *values: Any) -> str:
        payload = "\x1f".join(str(value) for value in values).encode("utf-8")
        return f"{prefix}:{hashlib.sha256(payload).hexdigest()[:24]}"

    @staticmethod
    def _relation_id(kind: str, *ids: Any) -> str:
        return ":".join(["trace", kind, *(str(value) for value in ids)])

    @staticmethod
    def _merge_planned_edges(base: list[Edge], incoming: list[Edge]) -> list[Edge]:
        """Merge duplicate relation plans without dropping evidence items."""

        merged: dict[tuple[Any, ...], Edge] = {}
        for edge in [*base, *incoming]:
            key = edge_natural_key(edge)
            previous = merged.get(key)
            if previous is None:
                merged[key] = edge
                continue
            merged[key] = EdgeContract.merge(previous, edge)
        return list(merged.values())

    @staticmethod
    def _merge_evidence(base: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
        """Merge report evidence deterministically while retaining all IDs."""

        merged = dict(base)
        for key, value in incoming.items():
            previous = merged.get(key)
            if isinstance(previous, list) and isinstance(value, list):
                values = [*previous, *value]
                unique: list[Any] = []
                seen: set[str] = set()
                for item in values:
                    identity = TraceabilityMaintenance._stable_value(item)
                    if identity in seen:
                        continue
                    seen.add(identity)
                    unique.append(item)
                merged[key] = unique
            elif isinstance(previous, dict) and isinstance(value, dict):
                merged[key] = {**previous, **value}
            else:
                merged[key] = value
        return merged

    @staticmethod
    def _merge_memory_updates(memories: Iterable[Any]) -> list[Any]:
        """Deduplicate memory updates by ID while keeping the latest snapshot."""

        merged: dict[str, Any] = {}
        for memory in memories:
            memory_id = str(getattr(memory, "id", "") or "").strip()
            if not memory_id:
                continue
            merged[memory_id] = memory
        return list(merged.values())

    @staticmethod
    def _edge_payload(edge: Edge) -> dict[str, Any]:
        return edge.model_dump(mode="json")

    def _plan_payload(self, plan: _RelationPlan) -> dict[str, Any]:
        return {
            "relation_id": plan.relation_id,
            "kind": plan.kind,
            "reason": plan.reason,
            "existing_edge_ids": list(plan.existing_edge_ids),
            "memory_update_ids": [item.id for item in plan.memory_updates],
            "edges": [self._edge_payload(edge) for edge in plan.edges],
            "evidence": plan.evidence,
        }

    @staticmethod
    def _illegal_edge_payload(edge: Edge, reasons: list[str]) -> dict[str, Any]:
        return {
            "id": edge.id,
            "user_id": edge.user_id,
            "source_id": edge.source_id,
            "target_id": edge.target_id,
            "edge_type": str(getattr(edge.edge_type, "value", edge.edge_type)),
            "status": str(getattr(edge.status, "value", edge.status)),
            "reasons": list(dict.fromkeys(reasons)),
            "properties": dict(edge.properties),
        }

    def _answer_edge_status(self, answer: AnswerMemory, event: EventMemory) -> EdgeStatus:
        if event.status not in _ACTIVE_EVENT_STATUSES:
            return EdgeStatus.RETIRED
        if answer.status == AnswerMemoryStatus.RETIRED or answer.answer_status.value == "retired":
            return EdgeStatus.RETIRED
        if answer.verification_status == VerificationStatus.REJECTED:
            return EdgeStatus.REJECTED
        if answer.verification_status in _CONFIRMED_VERIFICATION:
            return EdgeStatus.CONFIRMED
        return EdgeStatus.PROPOSED

    def _pattern_edge_status(
        self,
        pattern: PatternBeliefMemory,
        events: list[EventMemory],
    ) -> EdgeStatus:
        if pattern.status == PatternStatus.RETIRED or any(
            event.status not in _ACTIVE_EVENT_STATUSES for event in events
        ):
            return EdgeStatus.RETIRED
        if pattern.evidence_review_status == "needs_review":
            return EdgeStatus.PROPOSED
        if pattern.user_verified or pattern.verification_status in _CONFIRMED_VERIFICATION:
            return EdgeStatus.CONFIRMED
        return EdgeStatus.PROPOSED

    @staticmethod
    def _synchronized_pattern_status(
        desired: EdgeStatus,
        existing_statuses: list[EdgeStatus],
    ) -> EdgeStatus:
        """Keep the two physical projections at one lifecycle status.

        A rejected/retired legacy decision is never promoted by a later
        source scan.  When only one side exists, the source pattern status is
        authoritative; once both sides exist, the stricter terminal status
        wins so the pair cannot diverge.
        """

        normalized = {
            EdgeStatus(getattr(item, "value", item)) for item in existing_statuses
        }
        if desired == EdgeStatus.RETIRED or EdgeStatus.RETIRED in normalized:
            return EdgeStatus.RETIRED
        if EdgeStatus.REJECTED in normalized:
            return EdgeStatus.REJECTED
        return desired

    @staticmethod
    def _with_edge_status(edge: Edge, status: EdgeStatus) -> Edge:
        properties = dict(edge.properties)
        evidence_items = properties.get("evidence_items")
        if isinstance(evidence_items, list):
            properties["evidence_items"] = [
                {
                    **item,
                    "status": (
                        "retired" if status == EdgeStatus.RETIRED else status.value
                    ),
                }
                if isinstance(item, dict)
                else item
                for item in evidence_items
            ]
        return edge.model_copy(update={"status": status, "properties": properties})

    @staticmethod
    def _summary(
        report: dict[str, Any],
        *,
        applied_count: int = 0,
        remaining_count: int | None = None,
    ) -> dict[str, int]:
        return {
            "illegal_edges": len(report.get("illegal_edges", [])),
            "missing_projections": len(report.get("missing_projections", [])),
            "backfillable_relations": len(report.get("backfillable_relations", [])),
            "source_incomplete_objects": len(report.get("source_incomplete_objects", [])),
            "applied_relations": applied_count,
            "remaining_backfillable_relations": (
                remaining_count
                if remaining_count is not None
                else len(report.get("backfillable_relations", []))
            ),
        }


def reconcile_traceable_edges(
    repository: Any,
    user_id: str,
    *,
    mode: str = "dry-run",
    relation_ids: Iterable[str] | None = None,
    store_version_id: str | None = None,
    participant_edges_for_event: Any | None = None,
) -> dict[str, Any]:
    """Functional entry point used by the façade and the CLI."""

    selected_version = str(store_version_id or "").strip()
    if not selected_version:
        raise ValueError("维护命令必须明确指定记忆库版本")
    current_version = str(getattr(repository, "store_version_id", "") or "").strip()
    if selected_version != current_version:
        raise ValueError(
            f"维护命令只能处理当前选择的记忆库版本: {selected_version} != {current_version}"
        )
    reconciler = TraceabilityMaintenance(repository)
    if participant_edges_for_event is not None:
        reconciler._participant_edges_for_event = participant_edges_for_event
    return reconciler.run(user_id, mode=mode, relation_ids=relation_ids)


def _validate_cli_store_version(database_path: Path, version_id: str) -> None:
    """Verify that a physical database belongs to the requested catalog ID."""

    path = database_path.expanduser().resolve()
    selected = str(version_id or "").strip()
    if not selected:
        raise ValueError("维护命令必须明确指定记忆库版本")
    if not path.is_file():
        raise FileNotFoundError(
            f"记忆库文件不存在，dry-run/apply 维护命令不会创建新库: {path}"
        )

    exact_manifest = path.with_name(f"{path.stem}.versions.json")
    manifests = [exact_manifest] if exact_manifest.is_file() else []
    if not manifests:
        # A non-default version lives beside the catalog's base database, so
        # its manifest normally has the base stem rather than the selected
        # file's stem.  Reading neighboring manifests is still read-only and
        # lets the CLI validate that mapping without switching active state.
        manifests = sorted(path.parent.glob("*.versions.json"))

    matched = False
    catalog_entry_found = False
    mismatched_paths: list[Path] = []
    for manifest in manifests:
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            if manifest == exact_manifest:
                raise ValueError(f"记忆库版本目录无法读取: {manifest}")
            continue
        if not isinstance(payload, dict):
            continue
        versions = payload.get("versions")
        if not isinstance(versions, list):
            continue
        for raw in versions:
            if not isinstance(raw, dict) or str(raw.get("id") or "").strip() != selected:
                continue
            catalog_entry_found = True
            raw_path = raw.get("database_path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                raise ValueError(f"记忆库版本缺少物理文件映射: {selected}")
            mapped = Path(raw_path)
            if not mapped.is_absolute():
                mapped = manifest.parent / mapped
            if mapped.expanduser().resolve() != path:
                mismatched_paths.append(mapped.expanduser().resolve())
                continue
            matched = True
            break
        if matched:
            break

    if not matched and catalog_entry_found:
        raise ValueError(
            f"数据库文件与记忆库版本不匹配: {path} != {mismatched_paths[0]}"
        )
    if not matched and selected != "default":
        raise ValueError(
            "非 default 版本必须在版本目录中登记，且 --database 必须指向其物理文件"
        )
    if exact_manifest.is_file() and not matched:
        raise ValueError(f"记忆库版本不存在于目录: {selected}")


def main(argv: list[str] | None = None) -> int:
    """Run the explicit version-scoped maintenance command.

    The database path is the one physical SQLite store to inspect.  The
    caller must still provide a version label; this prevents an accidental
    invocation from becoming an implicit "current version" repair.
    """

    parser = argparse.ArgumentParser(
        description="审计并幂等回填一个记忆库版本中的旧图谱关系",
    )
    parser.add_argument("--database", type=Path, required=True, help="目标 SQLite 记忆库文件")
    parser.add_argument("--user-id", required=True, help="只处理一个用户的记忆空间")
    parser.add_argument(
        "--store-version-id",
        required=True,
        help="明确选择的记忆库版本标识（例如 default）",
    )
    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument("--dry-run", action="store_true", help="只审计，不写入图谱")
    mode_group.add_argument("--apply", action="store_true", help="应用可安全回填的关系")
    parser.add_argument(
        "--relation-id",
        dest="relation_ids",
        action="append",
        help="只应用指定的回填关系；可重复传入",
    )
    args = parser.parse_args(argv)

    from .identity_workflow import IdentityWorkflow
    from .local_database import SQLiteMemoryStore
    from .model_config import load_model_config

    _validate_cli_store_version(args.database, args.store_version_id)
    repository = (
        _ReadOnlySQLiteMemoryStore(args.database)
        if args.dry_run
        else SQLiteMemoryStore(args.database)
    )
    # A standalone command receives the exact physical store path, so stamp
    # the explicitly selected version on that repository context before the
    # contract validates or writes any edge.
    repository.store_version_id = str(args.store_version_id).strip()
    identity = IdentityWorkflow(
        repository,
        model_config_loader=load_model_config,
        model_call=lambda *unused_args, **unused_kwargs: {},
    )
    result = reconcile_traceable_edges(
        repository,
        args.user_id,
        mode="dry-run" if args.dry_run else "apply",
        relation_ids=args.relation_ids,
        store_version_id=args.store_version_id,
        participant_edges_for_event=identity._recompute_participant_edges_for_event,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised through the CLI
    raise SystemExit(main())


__all__ = ["TraceabilityMaintenance", "main", "reconcile_traceable_edges"]
