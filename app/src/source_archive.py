"""Deep source archive workflow shared by the local API and archive view."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, TYPE_CHECKING

from .enums import (
    AnswerMemoryStatus,
    EdgeStatus,
    EdgeType,
    EventStatus,
    MemoryOrigin,
    MemoryType,
    SourceType,
    SensitivityLevel,
    VerificationStatus,
)
from .models import AnswerMemory, DialogueInsight, Edge, EventMemory, MemoryRecord, utc_now
from .insight_lifecycle import should_preserve_candidate_after_evidence_loss
from .extraction_operations import source_revision
from .domain_commands import entity_revision

if TYPE_CHECKING:
    from .local_database import SQLiteMemoryStore


SOURCE_ARCHIVE_KIND = "source_archive"
SOURCE_CHUNK_KIND = "source_chunk"
MANUAL_EVENT_KIND = "manual_event"
SOURCE_ARCHIVE_MEMORY_LAYER = "source_archive"
SOURCE_ARCHIVE_MEMORY_ROLE = "source_archive"


def event_source_archive_ids(events, archive_entries, edges) -> dict[str, str]:
    """Resolve provenance once for dashboard and compact graph readers."""
    archive_ids = {str(item.get("id") or "") for item in archive_entries if item.get("id")}
    references: dict[str, set[str]] = {}
    for item in archive_entries:
        if item.get("id") and item.get("raw_ref"):
            references.setdefault(str(item["raw_ref"]), set()).add(str(item["id"]))
    unique_refs = {key: next(iter(ids)) for key, ids in references.items() if len(ids) == 1}
    result: dict[str, str] = {}
    for edge in edges:
        if edge.edge_type == EdgeType.DERIVED_FROM and edge.target_id in archive_ids:
            result.setdefault(edge.source_id, edge.target_id)
    for event in events:
        if event.id in result or not event.raw_ref:
            continue
        for archive_id in sorted(archive_ids):
            if event.raw_ref.startswith(f"{archive_id}::event-"):
                result[event.id] = archive_id
                break
        if event.id in result:
            continue
        for reference, archive_id in unique_refs.items():
            if event.raw_ref.startswith(f"{reference}::event-"):
                result[event.id] = archive_id
                break
    return result


@dataclass(frozen=True, slots=True)
class SourceArchiveWrite:
    node: EventMemory
    created: bool
    duplicate_id: str | None = None


@dataclass(frozen=True, slots=True)
class SourceArchiveReconciliation:
    deleted_ids: tuple[str, ...] = ()


def normalize_source_archive_text(value: Any) -> str:
    """Normalize transport-only whitespace while preserving the original text."""

    return str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def source_archive_text(node: EventMemory) -> str:
    return source_archive_text_payload(node.model_dump(mode="json"))


def source_archive_text_payload(payload: dict[str, Any]) -> str:
    """Return archive text from a serialized event without constructing a model."""

    fact = payload.get("fact") if isinstance(payload.get("fact"), dict) else {}
    summary = str(payload.get("summary") or "")
    fallback = str(fact.get("what") or "")
    return normalize_source_archive_text(summary if summary.strip() else fallback)


def source_archive_identity_from_text(value: Any) -> str:
    normalized = normalize_source_archive_text(value)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def source_archive_identity(node: EventMemory) -> str:
    return source_archive_identity_from_text(source_archive_text(node))


def is_source_chunk(node: Any) -> bool:
    return (
        isinstance(node, EventMemory)
        and is_source_chunk_ref(node.raw_ref)
    )


def is_source_chunk_ref(raw_ref: Any) -> bool:
    return bool(raw_ref) and re.search(r"#chunk-\d+$", str(raw_ref or "")) is not None


def is_manual_extraction_source(node: Any) -> bool:
    """Return whether a manual event can still enter the extraction queue."""

    return (
        isinstance(node, EventMemory)
        and node.source == SourceType.MANUAL
        and node.origin == MemoryOrigin.EXPLICIT_USER
        and not node.raw_ref
        and node.status in {EventStatus.ACTIVE, EventStatus.REVISED}
    )


def is_manual_archive(node: Any) -> bool:
    """Return whether a manual event remains visible as an original archive."""

    return (
        isinstance(node, EventMemory)
        and node.source == SourceType.MANUAL
        and node.origin == MemoryOrigin.EXPLICIT_USER
        and not node.raw_ref
        and node.status
        in {
            EventStatus.ACTIVE,
            EventStatus.REVISED,
            EventStatus.ARCHIVED,
            EventStatus.RETIRED,
            EventStatus.DISCARDED,
        }
    )


def is_source_archive(node: Any) -> bool:
    return is_source_chunk(node) or is_manual_archive(node)


def source_archive_kind(node: EventMemory) -> str:
    return SOURCE_CHUNK_KIND if is_source_chunk(node) else MANUAL_EVENT_KIND


def is_reviewed_source_archive(node: EventMemory) -> bool:
    return not node.review_reasons or node.verification_status in {
        VerificationStatus.USER_CONFIRMED,
        VerificationStatus.USER_CORRECTED,
    }


def source_archive_review_status(node: EventMemory) -> str:
    if not is_reviewed_source_archive(node):
        return "needs_review"
    return "reviewed" if node.verification_status == VerificationStatus.USER_CORRECTED else "ready"


def source_review_reasons(text: str, sensitivity: SensitivityLevel) -> list[str]:
    reasons: list[str] = []
    stripped = text.strip()
    if not stripped:
        reasons.append("empty_content")
    if "\ufffd" in stripped or "�" in stripped:
        reasons.append("encoding_anomaly")
    if len(stripped) > 10_000:
        reasons.append("chunk_too_long")
    if stripped and len(re.findall(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", stripped)) > 2:
        reasons.append("control_characters")
    if sensitivity == SensitivityLevel.TRAUMA:
        reasons.append("sensitivity_review")
    return reasons


def source_archive_extraction_status(
    node: EventMemory,
    extracted_ids: set[str],
    processing_ids: set[str] | None = None,
    extraction_states: dict[str, dict[str, Any]] | None = None,
) -> str:
    if node.id in (processing_ids or set()):
        return "processing"
    projected = (extraction_states or {}).get(node.id)
    if projected and projected.get("status") in {
        "extracted",
        "pending_reextract",
    }:
        return str(projected["status"])
    if is_manual_archive(node) and node.status == EventStatus.ARCHIVED:
        return "extracted"
    if node.id in extracted_ids:
        return "extracted"
    if is_reviewed_source_archive(node) and (
        is_source_chunk(node) or is_manual_extraction_source(node)
    ):
        return "unextracted"
    return "unavailable"


def source_archive_payload(
    node: EventMemory,
    *,
    extracted_ids: set[str],
    processing_ids: set[str] | None = None,
    processing_claims: dict[str, dict[str, str]] | None = None,
    extraction_states: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    text = source_archive_text(node)
    extraction_status = source_archive_extraction_status(
        node,
        extracted_ids,
        processing_ids,
        extraction_states,
    )
    current_revision = entity_revision(node)
    projected = (extraction_states or {}).get(node.id) or {}
    current_fingerprint = projected.get("current_source_input_fingerprint")
    head = projected.get("head")
    public_head = None
    if isinstance(head, dict):
        public_head = {
            "version_id": head.get("version_id") or head.get("id"),
            "source_revision": head.get("source_revision"),
            "completed_at": head.get("completed_at"),
            "legacy_baseline": head.get("status") == "legacy_baseline",
        }
    payload = {
        **node.model_dump(mode="json"),
        "revision": current_revision,
        "source_revision": current_revision,
        "summary_preview": text[:180],
        "archive_kind": source_archive_kind(node),
        "archive_identity": source_archive_identity(node),
        "memory_layer": SOURCE_ARCHIVE_MEMORY_LAYER,
        "memory_role": SOURCE_ARCHIVE_MEMORY_ROLE,
        "review_status": source_archive_review_status(node),
        "eligible": is_reviewed_source_archive(node),
        "extraction_status": extraction_status,
        "source_input_fingerprint": current_fingerprint,
        "extraction_head": public_head,
        "capabilities": {
            "extract": extraction_status == "unextracted",
            "reextract": extraction_status == "pending_reextract",
            "edit": extraction_status != "processing",
            "delete": extraction_status in {"unextracted", "unavailable"},
        },
    }
    if projected:
        # Compatibility aliases for the existing workbench state adapter.
        payload["source_extraction_head"] = head
        payload["current_source_input_fingerprint"] = current_fingerprint
    processing_operation = (processing_claims or {}).get(node.id)
    if processing_operation:
        payload["processing_operation"] = dict(processing_operation)
        payload["active_extraction_mode"] = processing_operation.get("mode")
    return payload


def chunk_sort_key(raw_ref: str) -> tuple[str, int]:
    match = re.search(r"^(.*)#chunk-(\d+)$", raw_ref)
    if not match:
        return (raw_ref, 0)
    return (match.group(1), int(match.group(2)))


def extracted_source_archive_ids(
    edges: list[Edge],
    event_nodes: list[Any],
) -> set[str]:
    source_chunk_ids_by_ref = {
        item.raw_ref: item.id
        for item in event_nodes
        if is_source_chunk(item) and item.raw_ref
    }
    event_ids = {
        item.id
        for item in event_nodes
        if isinstance(item, EventMemory) and not is_source_archive(item)
    }
    extracted_ids = {
        edge.target_id
        for edge in edges
        if edge.edge_type == EdgeType.DERIVED_FROM
        and edge.properties.get("source") == "chunk_to_event_extraction"
        and edge.source_id in event_ids
    }
    for item in event_nodes:
        if not isinstance(item, EventMemory) or is_source_archive(item) or not item.raw_ref:
            continue
        match = re.match(r"^(.+#chunk-\d+)::event-\d+$", item.raw_ref)
        if match and match.group(1) in source_chunk_ids_by_ref:
            extracted_ids.add(source_chunk_ids_by_ref[match.group(1)])
    return extracted_ids


def _archive_order(node: EventMemory) -> tuple[datetime, str]:
    value = node.created_at
    if value.tzinfo is not None and value.utcoffset() is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value, node.id


class SourceArchiveWorkflow:
    """Own source archive identity, lifecycle, and the extraction queue seam."""

    def __init__(self, repository: "SQLiteMemoryStore") -> None:
        self.repository = repository

    def prepare(self, user_id: str) -> SourceArchiveReconciliation:
        if self.repository.source_archive_reconciliation_complete(user_id):
            self.repository.ensure_source_extraction_legacy_baselines(user_id)
            return SourceArchiveReconciliation()

        memories = self.repository.list_memories(user_id, MemoryType.EVENT)
        archive_nodes = [item for item in memories if is_source_archive(item)]
        groups: dict[tuple[str, str], list[EventMemory]] = {}
        for node in archive_nodes:
            groups.setdefault(
                (source_archive_identity(node), source_archive_text(node)),
                [],
            ).append(node)

        winners: list[EventMemory] = []
        duplicates: list[tuple[str, str]] = []
        for group in groups.values():
            ordered = sorted(group, key=_archive_order)
            winners.append(ordered[0])
            duplicates.extend((duplicate.id, ordered[0].id) for duplicate in ordered[1:])

        self.repository.rebuild_source_archive_index(
            user_id,
            [
                {
                    "memory_id": node.id,
                    "archive_identity": source_archive_identity(node),
                    "normalized_text": source_archive_text(node),
                    "created_at": node.created_at.isoformat(),
                }
                for node in winners
            ],
            duplicates,
        )
        self.repository.ensure_source_extraction_legacy_baselines(user_id)
        return SourceArchiveReconciliation(tuple(item[0] for item in duplicates))

    def save(
        self,
        node: EventMemory,
        *,
        edges: list[Edge] | None = None,
        memory_change: dict[str, Any] | None = None,
        expected_status: EventStatus | None = None,
        expected_updated_at: datetime | None = None,
        operation_guard: dict[str, Any] | None = None,
    ) -> SourceArchiveWrite:
        if not is_source_archive(node):
            if edges or memory_change:
                self.repository.save_memory_edge_transaction(
                    memories=[node],
                    edges=edges,
                    memory_changes=[memory_change] if memory_change else None,
                )
            else:
                self.repository.save_memory(node)
            return SourceArchiveWrite(node, created=True)
        if operation_guard is None:
            self.repository.assert_source_archive_writable(node.user_id, [node.id])
        else:
            self.repository.validate_extraction_operation(
                operation_guard,
                source_ids=[node.id],
            )
        self.prepare(node.user_id)
        saved, duplicate_id = self.repository.save_source_archive_memory(
            node,
            archive_identity=source_archive_identity(node),
            normalized_text=source_archive_text(node),
            edges=edges,
            memory_change=memory_change,
            expected_status=expected_status,
            expected_updated_at=expected_updated_at,
            operation_guard=operation_guard,
        )
        if operation_guard is not None and saved.id == node.id:
            self.repository.update_extraction_claim_revision(
                operation_guard,
                node.id,
                source_revision(saved),
            )
        if node.status in {EventStatus.ARCHIVED, EventStatus.RETIRED, EventStatus.DISCARDED}:
            self.invalidate_answer_evidence(
                node.user_id,
                node.id,
                operation_guard=operation_guard,
            )
            if saved.id != node.id:
                self.invalidate_answer_evidence(
                    node.user_id,
                    saved.id,
                    operation_guard=operation_guard,
                )
        return SourceArchiveWrite(
            node=saved,
            created=saved.id == node.id,
            duplicate_id=duplicate_id,
        )

    def invalidate_answer_evidence(
        self,
        user_id: str,
        event_id: str,
        *,
        repository: Any | None = None,
        operation_guard: dict[str, Any] | None = None,
    ) -> int:
        """Move active answers to review when an evidence event is retired."""

        repository = repository or self.repository
        atomic_invalidator = getattr(repository, "invalidate_answer_evidence_transaction", None)
        if callable(atomic_invalidator):
            return int(
                atomic_invalidator(
                    user_id,
                    event_id,
                    operation_guard=operation_guard,
                )
            )
        updated_answers: list[AnswerMemory] = []
        updated_edges: list[Edge] = []
        for node in repository.list_memories(user_id, MemoryType.ANSWER):
            if not isinstance(node, AnswerMemory):
                continue
            evidence_ids = set(node.source_event_ids) | set(node.evidence_event_ids)
            if event_id not in evidence_ids:
                continue
            if node.status in {
                AnswerMemoryStatus.NEEDS_REVIEW,
                AnswerMemoryStatus.RETIRED,
            }:
                continue
            updated_answers.append(
                node.model_copy(
                    update={
                        "status": AnswerMemoryStatus.NEEDS_REVIEW,
                        "updated_at": utc_now(),
                    }
                )
            )
            found_edge = False
            for edge in repository.list_edges(
                user_id,
                include_rejected=True,
                source_id=node.id,
                target_id=event_id,
                edge_type=EdgeType.ANSWER_EVIDENCE,
            ):
                found_edge = True
                if edge.status in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}:
                    continue
                updated_edges.append(
                    edge.model_copy(
                        update={
                            "status": EdgeStatus.PROPOSED,
                            "properties": {
                                **edge.properties,
                                "evidence_review_status": "needs_review",
                                "evidence_review_reason": "source_event_changed_or_retired",
                                "evidence_review_event_id": event_id,
                            },
                            "updated_at": utc_now(),
                        }
                    )
                )
            if not found_edge:
                updated_edges.append(
                    Edge(
                        user_id=user_id,
                        source_id=node.id,
                        target_id=event_id,
                        edge_type=EdgeType.ANSWER_EVIDENCE,
                        status=EdgeStatus.PROPOSED,
                        confidence=node.confidence,
                        properties={
                            "source": "answer_evidence_invalidation",
                            "evidence_text": node.evidence_text,
                            "evidence_review_status": "needs_review",
                            "evidence_review_reason": "source_event_changed_or_retired",
                            "evidence_review_event_id": event_id,
                        },
                    )
                )
        if updated_answers or updated_edges:
            repository.save_memory_edge_transaction(
                memories=updated_answers,
                edges=updated_edges,
                operation_guard=operation_guard,
            )
        return len(updated_answers)

    def save_batch(self, nodes: list[EventMemory]) -> list[SourceArchiveWrite]:
        if not nodes:
            return []
        self.prepare(nodes[0].user_id)
        return [self.save(node) for node in nodes]

    def extraction_chunks(
        self,
        user_id: str,
        *,
        reconcile: bool = True,
    ) -> list[dict[str, Any]]:
        if reconcile:
            self.prepare(user_id)
        memories = self.repository.list_memories(user_id, MemoryType.EVENT)
        archive_nodes = [
            item
            for item in memories
            if isinstance(item, EventMemory) and is_source_archive(item)
        ]
        extraction_states = self.repository.source_archive_extraction_states(
            user_id,
            archive_nodes,
            ensure_legacy=reconcile,
        )
        extracted_ids = {
            item_id
            for item_id, state in extraction_states.items()
            if state.get("status") in {"extracted", "pending_reextract"}
        }
        processing_claims = self.repository.active_source_archive_claims(user_id)
        processing_ids = set(processing_claims)
        chunks = [
            item
            for item in memories
            if isinstance(item, EventMemory)
            and (
                is_source_chunk(item)
                or is_manual_extraction_source(item)
                or (
                    is_manual_archive(item)
                    and extraction_states.get(item.id, {}).get("status")
                    == "pending_reextract"
                )
            )
            and is_reviewed_source_archive(item)
            and extraction_states.get(item.id, {}).get("status")
            in {"unextracted", "pending_reextract"}
        ]
        chunks.sort(key=lambda item: chunk_sort_key(item.raw_ref or ""))
        return [
            source_archive_payload(
                item,
                extracted_ids=extracted_ids,
                processing_ids=processing_ids,
                processing_claims=processing_claims,
                extraction_states=extraction_states,
            )
            for item in chunks
        ]

    def extracted_ids(self, user_id: str) -> set[str]:
        """Return source archive IDs that already have extracted event evidence."""

        self.prepare(user_id)
        memories = self.repository.list_memories(user_id, MemoryType.EVENT)
        archive_nodes = [
            item
            for item in memories
            if isinstance(item, EventMemory) and is_source_archive(item)
        ]
        states = self.repository.source_archive_extraction_states(user_id, archive_nodes)
        return {
            item_id
            for item_id, state in states.items()
            if state.get("status") in {"extracted", "pending_reextract"}
        }

    def archive_entries(
        self,
        user_id: str,
        *,
        reconcile: bool = True,
        memories: list[MemoryRecord] | None = None,
        read_source: Any | None = None,
    ) -> tuple[list[dict[str, Any]], set[str]]:
        if reconcile:
            self.prepare(user_id)
        source = read_source or self.repository
        if memories is None:
            memories = source.list_memories(user_id, MemoryType.EVENT)
        all_archive_nodes = [
            item
            for item in memories
            if isinstance(item, EventMemory) and is_source_archive(item)
        ]
        extraction_states = source.source_archive_extraction_states(
            user_id,
            all_archive_nodes,
            ensure_legacy=reconcile,
        )
        extracted_ids = {
            item_id
            for item_id, state in extraction_states.items()
            if state.get("status") in {"extracted", "pending_reextract"}
        }
        processing_claims = source.active_source_archive_claims(user_id)
        processing_ids = set(processing_claims)
        archive_nodes = [
            item
            for item in memories
            if isinstance(item, EventMemory) and is_source_archive(item)
        ]
        if not reconcile:
            grouped: dict[tuple[str, str], list[EventMemory]] = {}
            for node in archive_nodes:
                grouped.setdefault(
                    (source_archive_identity(node), source_archive_text(node)),
                    [],
                ).append(node)
            archive_nodes = [
                min(group, key=_archive_order)
                for group in grouped.values()
            ]
        entries = [
            source_archive_payload(
                item,
                extracted_ids=extracted_ids,
                processing_ids=processing_ids,
                processing_claims=processing_claims,
                extraction_states=extraction_states,
            )
            for item in archive_nodes
        ]
        entries.sort(key=lambda item: chunk_sort_key(item.get("raw_ref") or ""))
        return entries, extracted_ids

    def delete(
        self,
        archive_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        user_id = str(payload.get("user_id") or "").strip()
        if not user_id:
            raise ValueError("用户不能为空")
        if not bool(payload.get("confirm")):
            raise ValueError("删除原始档案前需要确认")
        self.repository.assert_source_archive_writable(user_id, [archive_id])
        self.prepare(user_id)
        node = self.repository.get_memory(archive_id)
        if not isinstance(node, EventMemory) or node.user_id != user_id or not is_source_archive(node):
            raise ValueError("原始档案不存在")

        derived_ids = self._derived_ids(user_id, archive_id)
        delete_derived = bool(payload.get("delete_derived"))
        if derived_ids and not delete_derived:
            raise ValueError("这条档案已经提取，确认后才能同时删除关联内容")
        memories = self.repository.list_memories(user_id)
        removed_event_ids = {
            archive_id,
            *{
                item.id
                for item in memories
                if isinstance(item, EventMemory) and item.id in derived_ids
            },
        }
        # A multi-event answer is not derived content that can be discarded
        # with one archive: keep it, trim the deleted evidence IDs, and let
        # the repository mark it needs_review.  Answers with no surviving
        # evidence remain in the deletion set and are removed as orphans.
        memory_by_id = {item.id: item for item in memories}
        deleted_derived_ids = set(derived_ids)
        for item_id in derived_ids:
            item = memory_by_id.get(item_id)
            if not isinstance(item, AnswerMemory):
                continue
            evidence_ids = set(item.source_event_ids) | set(item.evidence_event_ids)
            if evidence_ids - removed_event_ids:
                deleted_derived_ids.discard(item_id)
        deleted_ids = [archive_id, *sorted(deleted_derived_ids)]
        self.repository.assert_source_archive_writable(user_id, deleted_ids)
        self.repository.delete_source_archive_records(user_id, deleted_ids)
        return {
            "deleted_id": archive_id,
            "deleted_ids": deleted_ids,
            "deleted_derived_count": len(deleted_derived_ids),
            "message": "原始档案及关联内容已删除" if deleted_derived_ids else "原始档案已删除",
        }

    def _derived_ids(self, user_id: str, archive_id: str) -> set[str]:
        edges = self.repository.list_edges(user_id, include_rejected=True)
        event_ids = {
            edge.source_id
            for edge in edges
            if edge.edge_type == EdgeType.DERIVED_FROM
            and edge.target_id == archive_id
            and edge.properties.get("source") == "chunk_to_event_extraction"
        }
        memories = self.repository.list_memories(user_id)
        insight_ids = {
            item.id
            for item in memories
            if isinstance(item, DialogueInsight)
            and not should_preserve_candidate_after_evidence_loss(item)
            and bool(set(getattr(item, "source_event_ids", [])) & event_ids)
        }
        answer_ids = {
            item.id
            for item in memories
            if isinstance(item, AnswerMemory)
            and bool(
                (set(item.source_event_ids) | set(item.evidence_event_ids))
                & (event_ids | {archive_id})
            )
        }
        return event_ids | insight_ids | answer_ids
