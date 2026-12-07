"""Identity candidate workflow for people, mentions, relationships, and person insights."""

from __future__ import annotations

import hashlib
import json
import re
import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from uuid import uuid4

from .application_contracts import (
    ApiValidationError,
    required_text as _required_text,
    serialize_node as _serialize,
)
from .domain_commands import (
    DomainIdempotencyConflict,
    DomainNotFoundError,
    DomainRevisionConflict,
    DomainStateConflict,
    command_fingerprint,
    entity_revision,
)
from .event_features import is_recallable_event
from .enums import (
    DialogueInsightStatus,
    EdgeStatus,
    EdgeType,
    EmotionalTone,
    EventStatus,
    IdentityNameSource,
    IdentityNameTrust,
    IdentityPostprocessJobStatus,
    ImportanceLevel,
    InsightPayloadKind,
    MemoryOrigin,
    MemoryType,
    PersonCardState,
    PersonEntityKind,
    PersonIdentityCandidateKind,
    PersonIdentityCandidateReviewAction,
    PersonIdentityCandidateStatus,
    PersonMentionResolutionStatus,
    PersonMentionType,
    PersonArchiveReason,
    PersonRoleLabel,
    PersonStatus,
    ProfileSection,
    PromotionTarget,
    RelationshipType,
    SensitivityLevel,
    VerificationStatus,
)
from .local_database import SQLiteMemoryStore
from .models import (
    DialogueInsight,
    Edge,
    EventMemory,
    PersonIdentityCandidate,
    PersonIdentityCandidateReview,
    PersonIdentitySuppression,
    IdentityName,
    IdentityPostprocessJob,
    PersonCardRevision,
    PersonMention,
    PersonMemory,
    PersonRoleAssignment,
    utc_now,
)
from .outbound_gateway import OutboundGateway, OutboundPolicyError
from .person_card import CARD_FIELDS, CARD_UNDERSTANDING_FIELDS, card_understanding_updates
from .person_card import normalize_person_card_payload, person_card_snapshot
from .person_card import save_person_card as save_person_card_command
from .person_card import update_person_v1
from .person_context import project_person_context
from .person_identity import (
    IDENTITY_EXTRACTION_POLICY_VERSION,
    current_identity_event_version,
    derived_mention_matches,
    derived_person_matches,
    direct_person_matches,
    exact_person_matches,
    identity_input_snapshot,
    identity_replay_payload,
    is_identity_candidate_eligible,
    is_reviewable_stable_role,
    mentions_from_event_payload,
    prepare_identity_event,
    safe_local_coreference_groups,
)
from .profile_workflow import (
    profile_candidate_event_version,
    profile_candidate_evidence_is_stale,
)


@dataclass(frozen=True)
class _PersonMergeProjectionContext:
    mentions: list[PersonMention]
    candidates: list[PersonIdentityCandidate]
    suppressions: list[PersonIdentitySuppression]
    participant_edges: list[Edge]
    moved_mentions: list[PersonMention]
    redirected_candidates: list[PersonIdentityCandidate]
    redirected_suppressions: list[PersonIdentitySuppression]


class IdentityWorkflow:
    """Deep module for identity candidates and person-centric memory operations."""

    def __init__(
        self,
        repository: SQLiteMemoryStore,
        *,
        model_config_loader: Callable[[], Any],
        model_call: Callable[..., dict[str, Any]],
        outbound_gateway: OutboundGateway | None = None,
    ) -> None:
        self.repository = repository
        self.model_config_loader = model_config_loader
        self._outbound_gateway = outbound_gateway

    def _sync_event_identity_after_verification(
        self,
        event: EventMemory,
        *,
        accepted: bool,
        persist_event: bool = False,
        expected_event_status: EventStatus | None = None,
        expected_event_updated_at: datetime | None = None,
    ) -> list[Edge]:
        """Promote or retire identity links after the event review decision."""

        mentions = self.repository.list_person_mentions(event.user_id, event_id=event.id)
        updated_mentions: list[PersonMention] = []
        for mention in mentions:
            if accepted and mention.resolution_status == PersonMentionResolutionStatus.AUTO_LINKED:
                # Only a deterministic direct match can pass the identity
                # gate during event review.  Alias/role matches stay pending
                # until the corresponding identity candidate is confirmed.
                if mention.resolved_person_id:
                    target = self.repository.get_memory(mention.resolved_person_id)
                    if isinstance(target, PersonMemory) and direct_person_matches(mention, [target]):
                        updated_mentions.append(
                            mention.model_copy(
                                update={
                                    "resolution_status": PersonMentionResolutionStatus.CONFIRMED_LINK,
                                    "updated_at": utc_now(),
                                }
                            )
                        )
            elif not accepted and mention.resolution_status not in {
                PersonMentionResolutionStatus.CONFIRMED_LINK,
                PersonMentionResolutionStatus.CONFIRMED_NEW,
            }:
                updated_mentions.append(
                    mention.model_copy(
                        update={
                            "resolution_status": PersonMentionResolutionStatus.REJECTED,
                            "suppression_reason": "event_rejected",
                            "updated_at": utc_now(),
                        }
                    )
                )
        updated_edges = self._recompute_participant_edges_for_event(
            event,
            mention_overrides=updated_mentions,
            reason="event_review",
        )
        committed = self.repository.save_identity_transaction(
            memories=[event] if persist_event else None,
            mentions=updated_mentions,
            edges=updated_edges,
            identity_event_id=event.id if persist_event else None,
            identity_event_expected_status=expected_event_status if persist_event else None,
            identity_event_expected_updated_at=expected_event_updated_at if persist_event else None,
            identity_mention_cas=(
                [
                    (mention.id, mention.resolution_status, mention.updated_at)
                    for mention in mentions
                ]
                if persist_event
                else None
            ),
        )
        if not committed:
            raise ValueError("事件已被其他审核处理，请刷新后重试")
        return updated_edges

    def plan_event_verification(
        self,
        event: EventMemory,
        *,
        accepted: bool,
        repository: Any | None = None,
    ) -> tuple[list[PersonMention], list[PersonMention], list[Edge]]:
        """Prepare identity writes so the caller can commit them in its tx."""

        repository = repository or self.repository
        mentions = repository.list_person_mentions(event.user_id, event_id=event.id)
        updated_mentions: list[PersonMention] = []
        for mention in mentions:
            if accepted and mention.resolution_status == PersonMentionResolutionStatus.AUTO_LINKED:
                if mention.resolved_person_id:
                    target = repository.get_memory(mention.resolved_person_id)
                    if isinstance(target, PersonMemory) and direct_person_matches(mention, [target]):
                        updated_mentions.append(
                            mention.model_copy(
                                update={
                                    "resolution_status": PersonMentionResolutionStatus.CONFIRMED_LINK,
                                    "updated_at": utc_now(),
                                }
                            )
                        )
            elif not accepted and mention.resolution_status not in {
                PersonMentionResolutionStatus.CONFIRMED_LINK,
                PersonMentionResolutionStatus.CONFIRMED_NEW,
            }:
                updated_mentions.append(
                    mention.model_copy(
                        update={
                            "resolution_status": PersonMentionResolutionStatus.REJECTED,
                            "suppression_reason": "event_rejected",
                            "updated_at": utc_now(),
                        }
                    )
                )
        updated_edges = self._recompute_participant_edges_for_event(
            event,
            mention_overrides=updated_mentions,
            reason="event_review",
            repository=repository,
        )
        return mentions, updated_mentions, updated_edges

    def plan_event_lifecycle(
        self,
        event: EventMemory,
        *,
        repository: Any | None = None,
    ) -> list[Edge]:
        """Prepare participant projections for an event lifecycle change."""

        return self._recompute_participant_edges_for_event(
            event,
            reason="event_lifecycle",
            repository=repository,
        )

    def sync_event_identity_lifecycle(
        self,
        event: EventMemory,
        *,
        persist_event: bool = False,
        expected_event_status: EventStatus | None = None,
        expected_event_updated_at: datetime | None = None,
    ) -> list[Edge]:
        """Recompute participant relations after an event is retired."""

        updated_edges = self._recompute_participant_edges_for_event(
            event,
            reason="event_lifecycle",
        )
        committed = self.repository.save_identity_transaction(
            memories=[event] if persist_event else None,
            edges=updated_edges,
            identity_event_id=event.id if persist_event else None,
            identity_event_expected_status=expected_event_status if persist_event else None,
            identity_event_expected_updated_at=expected_event_updated_at if persist_event else None,
        )
        if not committed:
            raise ValueError("事件已被其他审核处理，请刷新后重试")
        return updated_edges

    def _recompute_participant_edges_for_event(
        self,
        event: EventMemory,
        *,
        mention_overrides: list[PersonMention] | None = None,
        candidate_overrides: list[PersonIdentityCandidate] | None = None,
        memory_overrides: list[PersonMemory] | None = None,
        match_methods: dict[str, str] | None = None,
        reason: str = "identity_recompute",
        repository: Any | None = None,
    ) -> list[Edge]:
        """Rebuild every event→person aggregate from itemized evidence.

        A participant edge is a projection, not the source of truth.  The
        current event mentions plus candidate decisions determine each
        evidence item; historical items not represented by the current input
        are retained with ``status=retired`` so revisions never erase audit
        history.  One final edge per target is emitted after all mentions are
        considered, avoiding a later retirement write from masking a valid
        replacement mention.
        """

        repository = repository or self.repository
        persisted_mentions = repository.list_person_mentions(
            event.user_id,
            event_id=event.id,
        )
        mention_by_id = {item.id: item for item in persisted_mentions}
        for item in mention_overrides or []:
            mention_by_id[item.id] = item
        mentions = list(mention_by_id.values())

        persisted_candidates = repository.list_person_identity_candidates(event.user_id)
        candidate_by_id = {item.id: item for item in persisted_candidates}
        for item in candidate_overrides or []:
            candidate_by_id[item.id] = item
        candidates = list(candidate_by_id.values())
        memory_by_id = {item.id: item for item in (memory_overrides or [])}
        candidate_ids_by_mention: dict[str, list[str]] = {}
        candidate_target_ids_by_mention: dict[str, list[str]] = {}
        for candidate in candidates:
            for mention_id in candidate.mention_ids:
                candidate_ids_by_mention.setdefault(mention_id, []).append(candidate.id)
                if candidate.status != PersonIdentityCandidateStatus.REJECTED:
                    candidate_target_ids_by_mention.setdefault(mention_id, []).extend(
                        _unique_texts(
                            [
                                *(candidate.possible_person_ids or []),
                                *([candidate.suggested_person_id] if candidate.suggested_person_id else []),
                            ]
                        )
                    )

        existing_edges = {
            edge.target_id: edge
            for edge in repository.list_edges(
                event.user_id,
                include_rejected=True,
                source_id=event.id,
                edge_type=EdgeType.PARTICIPANT,
            )
        }
        target_ids = set(existing_edges)
        target_ids.update(
            item.resolved_person_id
            for item in mentions
            if item.event_id == event.id and item.resolved_person_id
        )
        target_ids.update(
            target_id
            for mention in mentions
            if mention.event_id == event.id
            for target_id in candidate_target_ids_by_mention.get(mention.id, [])
        )
        event_version = current_identity_event_version(event)
        event_gate = _event_gate_open(event)
        event_rejected = event.verification_status == VerificationStatus.REJECTED
        event_retired = event.status in {EventStatus.RETIRED, EventStatus.DISCARDED}
        output: list[Edge] = []

        for target_id in sorted(target_ids):
            target = memory_by_id.get(target_id) or repository.get_memory(target_id)
            if not isinstance(target, PersonMemory) or target.user_id != event.user_id:
                continue
            existing = existing_edges.get(target_id)
            items: list[dict[str, Any]] = []
            current_evidence_ids: set[str] = set()
            active_items = 0
            rejected_items = 0
            identity_gate = False
            methods: set[str] = set()
            retirement_reasons: set[str] = set()
            if (
                existing
                and existing.properties.get("identity_event_version")
                and existing.properties.get("identity_event_version") != event_version
            ):
                retirement_reasons.add("identity_event_version_changed")

            for mention in mentions:
                if mention.event_id != event.id:
                    continue
                candidate_ids = _unique_texts(candidate_ids_by_mention.get(mention.id, []))
                resolution = mention.resolution_status.value
                candidate_target_ids = candidate_target_ids_by_mention.get(mention.id, [])
                candidate_target = (
                    mention.resolved_person_id is None
                    and target_id in candidate_target_ids
                )
                if mention.resolved_person_id != target_id and not candidate_target:
                    continue
                supplied_method = (match_methods or {}).get(mention.id)
                if supplied_method:
                    match_method = supplied_method
                elif resolution in {
                    PersonMentionResolutionStatus.CONFIRMED_LINK.value,
                    PersonMentionResolutionStatus.CONFIRMED_NEW.value,
                }:
                    match_method = "user_confirmed"
                elif resolution == PersonMentionResolutionStatus.AUTO_LINKED.value:
                    match_method = (
                        "direct_exact"
                        if direct_person_matches(mention, [target])
                        else "exact_alias"
                    )
                elif resolution == PersonMentionResolutionStatus.SUGGESTED_MERGE.value:
                    match_method = "identity_candidate"
                else:
                    match_method = "event_mention"
                if candidate_target and mention.resolved_person_id != target_id:
                    # ``reopen_identity`` clears the live target, but a
                    # candidate can still point to one or more possible
                    # people.  Keep those projections proposed until the
                    # user chooses a target again.
                    match_method = "identity_candidate"
                item_status = (
                    "rejected"
                    if resolution in {
                        PersonMentionResolutionStatus.REJECTED.value,
                    }
                    else "suppressed"
                    if resolution == PersonMentionResolutionStatus.SUPPRESSED.value
                    else "retired"
                    if resolution == PersonMentionResolutionStatus.RETIRED.value
                    else "active"
                )
                evidence_id = _participant_evidence_id(
                    mention.id,
                    candidate_ids,
                    mention.identity_event_version or event_version,
                    resolution_status=resolution,
                    match_method=match_method,
                )
                evidence = {
                    "evidence_id": evidence_id,
                    "mention_id": mention.id,
                    "candidate_id": candidate_ids[0] if candidate_ids else None,
                    "resolution_status": resolution,
                    "match_method": match_method,
                    "identity_event_version": mention.identity_event_version or event_version,
                    "event_revision": mention.identity_event_version or event_version,
                    "status": item_status,
                    "source": mention.source,
                }
                items.append(evidence)
                current_evidence_ids.add(evidence_id)
                methods.add(match_method)
                if item_status == "active":
                    active_items += 1
                    if match_method in {"direct_exact", "user_confirmed"}:
                        identity_gate = True
                elif item_status == "rejected":
                    rejected_items += 1

            # Preserve previous itemized evidence, marking items whose
            # mention/version disappeared from the current projection retired.
            if existing:
                for raw_item in existing.properties.get("evidence_items", []):
                    if not isinstance(raw_item, dict):
                        continue
                    item = dict(raw_item)
                    evidence_id = str(item.get("evidence_id") or "").strip()
                    if not evidence_id or evidence_id in current_evidence_ids:
                        continue
                    item["status"] = (
                        item.get("status")
                        if item.get("status") in {"rejected", "suppressed", "retired"}
                        else "retired"
                    )
                    retired_reason = (
                        "identity_event_version_changed"
                        if item.get("identity_event_version") not in {None, event_version}
                        else reason
                    )
                    item["retired_reason"] = retired_reason
                    retirement_reasons.add(retired_reason)
                    items.append(item)

            if not items:
                # A manually linked relation can predate PersonMention rows;
                # retain it as an explicit user relation while still applying
                # the event lifecycle gate.
                if not existing:
                    continue
                source = str(existing.properties.get("source") or "")
                if not source.startswith(("manual_person", "user_identity_review")):
                    continue
                items = [
                    {
                        **dict(existing.properties.get("evidence_items", [{}])[0]),
                        "status": "active",
                        "identity_event_version": event_version,
                    }
                ]
                active_items = 1
                identity_gate = True

            if event_rejected:
                status = EdgeStatus.REJECTED
            elif event_retired:
                status = EdgeStatus.RETIRED
            elif active_items:
                status = EdgeStatus.CONFIRMED if event_gate and identity_gate else EdgeStatus.PROPOSED
            else:
                status = EdgeStatus.REJECTED if rejected_items else EdgeStatus.RETIRED
            all_mention_ids = _unique_texts(
                [str(item.get("mention_id")) for item in items if item.get("mention_id")]
            )
            all_candidate_ids = _unique_texts(
                [str(item.get("candidate_id")) for item in items if item.get("candidate_id")]
            )
            summary = {
                "active": sum(1 for item in items if item.get("status") == "active"),
                "rejected": sum(1 for item in items if item.get("status") == "rejected"),
                "suppressed": sum(1 for item in items if item.get("status") == "suppressed"),
                "retired": sum(1 for item in items if item.get("status") == "retired"),
            }
            properties = {
                "source": "participant_identity_recompute",
                "reason": reason,
                "event_verification_status": event.verification_status.value,
                "identity_event_version": event_version,
                "event_revision": event_version,
                "mention_ids": all_mention_ids,
                "candidate_ids": all_candidate_ids,
                "evidence_items": items,
                "mention_resolution_summary": summary,
                "match_method": sorted(methods) or ["manual_relation"],
            }
            if status in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}:
                properties["retired_reason" if status == EdgeStatus.RETIRED else "rejected_reason"] = (
                    "identity_event_version_changed"
                    if status == EdgeStatus.RETIRED
                    and "identity_event_version_changed" in retirement_reasons
                    else reason
                )
            output.append(
                Edge(
                    id=existing.id if existing else str(uuid4()),
                    user_id=event.user_id,
                    source_id=event.id,
                    target_id=target.id,
                    edge_type=EdgeType.PARTICIPANT,
                    status=status,
                    confidence=existing.confidence if existing else 1.0 if status == EdgeStatus.CONFIRMED else 0.92,
                    properties=properties,
                    created_at=existing.created_at if existing else utc_now(),
                    updated_at=utc_now(),
                )
            )
        return output

    def people(self, user_id: str, *, include_ignored: bool = False) -> dict[str, Any]:
        memories = self.repository.list_memories(user_id)
        people = [
            item
            for item in memories
            if isinstance(item, PersonMemory)
            and item.status not in {PersonStatus.MERGED, PersonStatus.ARCHIVED}
            and (include_ignored or item.status != PersonStatus.IGNORED)
        ]
        events = [
            item
            for item in memories
            if isinstance(item, EventMemory)
            and not _is_source_chunk(item)
            and item.status in {EventStatus.ACTIVE, EventStatus.REVISED}
        ]
        edges = [
            edge
            for edge in self.repository.list_edges(user_id)
            if edge.edge_type in {EdgeType.PARTICIPANT, EdgeType.SAME_PERSON_AS}
            and _is_person_edge_visible_to_user(edge)
        ]
        return {
            "people": [_serialize(item) for item in people],
            "events": [_person_event_summary(item) for item in events],
            "edges": [_serialize(edge) for edge in edges],
        }

    def person_management(self, person_id: str, user_id: str) -> dict[str, Any]:
        """Return mention-level assignments and durable correction history."""

        person = self.repository.get_memory(person_id)
        if not isinstance(person, PersonMemory) or person.user_id != user_id:
            raise DomainNotFoundError("人物不存在")

        people = [
            item
            for item in self.repository.list_memories(user_id, MemoryType.PERSON)
            if isinstance(item, PersonMemory)
        ]
        people_by_id = {item.id: item for item in people}
        events_by_id = {
            item.id: item
            for item in self.repository.list_memories(user_id, MemoryType.EVENT)
            if isinstance(item, EventMemory) and not _is_source_chunk(item)
        }
        mentions = self.repository.list_person_mentions(user_id)
        active_statuses = {
            PersonMentionResolutionStatus.AUTO_LINKED,
            PersonMentionResolutionStatus.CONFIRMED_LINK,
            PersonMentionResolutionStatus.CONFIRMED_NEW,
        }
        current_mentions = [
            item
            for item in mentions
            if item.resolved_person_id == person_id
            and item.resolution_status in active_statuses
            and item.event_id in events_by_id
        ]
        mentions_by_event: dict[str, list[PersonMention]] = {}
        for mention in mentions:
            mentions_by_event.setdefault(mention.event_id, []).append(mention)

        assignments: list[dict[str, Any]] = []
        for mention in sorted(
            current_mentions,
            key=lambda item: (item.updated_at, item.id),
            reverse=True,
        ):
            event = events_by_id[mention.event_id]
            other_people = []
            seen_people: set[str] = set()
            for other_mention in mentions_by_event.get(event.id, []):
                other_person_id = other_mention.resolved_person_id
                if (
                    other_mention.id == mention.id
                    or other_mention.resolution_status not in active_statuses
                    or not other_person_id
                    or other_person_id in seen_people
                ):
                    continue
                other_person = people_by_id.get(other_person_id)
                if not isinstance(other_person, PersonMemory):
                    continue
                seen_people.add(other_person_id)
                other_people.append(
                    {
                        **_person_management_summary(other_person),
                        "mention_text": other_mention.mention_text,
                    }
                )
            assignments.append(
                {
                    "mention": _mention_management_payload(mention),
                    "event": _person_management_event(event),
                    "current_person": _person_management_summary(person),
                    "other_people": other_people,
                }
            )

        event_ids_by_person: dict[str, set[str]] = {}
        for mention in mentions:
            if mention.resolved_person_id and mention.resolution_status in active_statuses:
                event_ids_by_person.setdefault(mention.resolved_person_id, set()).add(
                    mention.event_id
                )
        available_people = [
            {
                **_person_management_summary(item),
                "event_count": len(event_ids_by_person.get(item.id, set())),
            }
            for item in people
            if item.id != person_id
            and item.status == PersonStatus.ACTIVE
        ]
        available_people.sort(
            key=lambda item: ((item.get("canonical_name") or "").casefold(), item["id"])
        )
        history: list[dict[str, Any]] = []
        merge_history: list[dict[str, Any]] = []
        for record in self.repository.list_domain_command_records(user_id):
            command_type = record.get("command_type")
            if command_type == "person.merge":
                merge = record.get("result_snapshot", {}).get("merge")
                if not isinstance(merge, dict):
                    continue
                if person_id not in {
                    str(merge.get("survivor_person_id") or ""),
                    str(merge.get("merged_person_id") or ""),
                }:
                    continue
                merge_history.append(merge)
                continue
            if command_type != "person_mention.reassign":
                continue
            correction = record.get("result_snapshot", {}).get("correction")
            if not isinstance(correction, dict):
                continue
            old_id = str((correction.get("old_person") or {}).get("id") or "")
            new_id = str((correction.get("new_person") or {}).get("id") or "")
            if person_id not in {old_id, new_id}:
                continue
            history.append(correction)

        return {
            "person": _person_management_payload(person),
            "assignments": assignments,
            "available_people": available_people,
            "history": history,
            "merge_history": merge_history,
        }

    def merge_people_preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Build a read-only two-person merge preview from current store state."""

        user_id = _required_text(payload, "user_id", 100)
        store_id = _required_text(payload, "store_id", 160)
        left_person_id = _required_text(payload, "left_person_id", 160)
        right_person_id = _required_text(payload, "right_person_id", 160)
        survivor_person_id = _required_text(payload, "survivor_person_id", 160)
        if store_id != self.repository.store_version_id:
            raise DomainStateConflict("请求记忆库与当前应用范围不一致")
        if left_person_id == right_person_id:
            raise DomainStateConflict("请选择两个不同的人物")
        if survivor_person_id not in {left_person_id, right_person_id}:
            raise DomainStateConflict("保留人物必须来自本次合并的两个人物")

        left = self.repository.get_memory(left_person_id)
        right = self.repository.get_memory(right_person_id)
        if not isinstance(left, PersonMemory) or left.user_id != user_id:
            raise DomainNotFoundError("左侧人物不存在")
        if not isinstance(right, PersonMemory) or right.user_id != user_id:
            raise DomainNotFoundError("右侧人物不存在")
        if left.status != PersonStatus.ACTIVE or right.status != PersonStatus.ACTIVE:
            raise DomainStateConflict("只能合并两个活跃人物")
        return self._build_person_merge_preview(
            left,
            right,
            survivor_person_id=survivor_person_id,
        )

    def _build_person_merge_preview(
        self,
        left: PersonMemory,
        right: PersonMemory,
        *,
        survivor_person_id: str,
        repository: Any | None = None,
    ) -> dict[str, Any]:
        repository = repository or self.repository
        survivor = left if left.id == survivor_person_id else right
        merged = right if survivor is left else left
        left_has_card = _person_has_card(left)
        right_has_card = _person_has_card(right)
        extras = set(CARD_UNDERSTANDING_FIELDS)
        left_card = person_card_snapshot(left, extras=extras) if left_has_card else None
        right_card = person_card_snapshot(right, extras=extras) if right_has_card else None
        default_card, default_source = _default_merge_card(
            left_card,
            right_card,
            survivor_side="left" if survivor.id == left.id else "right",
        )

        context = _person_merge_projection_context(
            repository,
            user_id=left.user_id,
            merged_person_id=merged.id,
        )
        mentions = context.mentions
        participant_edges = context.participant_edges
        left_event_ids = _merge_event_ids(left.id, mentions, participant_edges)
        right_event_ids = _merge_event_ids(right.id, mentions, participant_edges)
        shared_event_ids = left_event_ids.intersection(right_event_ids)
        event_ids = left_event_ids.union(right_event_ids)
        events_by_id = {
            item.id: item
            for item in repository.list_memories(left.user_id, MemoryType.EVENT)
            if isinstance(item, EventMemory) and not _is_source_chunk(item)
        }
        card_fields = []
        for field in (*CARD_FIELDS, *CARD_UNDERSTANDING_FIELDS):
            left_value = left_card.get(field) if left_card is not None else None
            right_value = right_card.get(field) if right_card is not None else None
            default_value = default_card.get(field) if default_card is not None else None
            card_fields.append(
                {
                    "field": field,
                    "same": left_has_card == right_has_card and left_value == right_value,
                    "left": left_value,
                    "right": right_value,
                    "default": default_value,
                    "default_source": _merge_card_field_source(
                        field,
                        left_has_card=left_has_card,
                        right_has_card=right_has_card,
                        survivor_side="left" if survivor.id == left.id else "right",
                    ),
                }
            )

        def event_payload(event_id: str) -> dict[str, Any]:
            event = events_by_id.get(event_id)
            return (
                _person_management_event(event)
                if isinstance(event, EventMemory)
                else {"id": event_id, "title": "历史关联事件"}
            )

        return {
            "store_id": repository.store_version_id,
            "survivor_person_id": survivor.id,
            "merged_person_id": merged.id,
            "people": {
                "left": _person_management_payload(left),
                "right": _person_management_payload(right),
            },
            "card": {
                "mode": "present" if default_card is not None else "absent",
                "default": default_card,
                "default_source": default_source,
                "fields": card_fields,
            },
            "events": {
                "left": [event_payload(item) for item in sorted(left_event_ids)],
                "right": [event_payload(item) for item in sorted(right_event_ids)],
                "shared": [event_payload(item) for item in sorted(shared_event_ids)],
            },
            "counts": {
                "left_event_count": len(left_event_ids),
                "right_event_count": len(right_event_ids),
                "shared_event_count": len(shared_event_ids),
                "affected_event_count": len(event_ids),
                "mentions_to_move": len(context.moved_mentions),
                "candidates_to_redirect": len(context.redirected_candidates),
                "suppressions_to_redirect": len(context.redirected_suppressions),
                "participant_edges_to_recompute": len(
                    [
                        item
                        for item in participant_edges
                        if item.source_id in event_ids
                    ]
                ),
                "derived_understanding_items": _person_understanding_count(left)
                + _person_understanding_count(right),
            },
        }

    def merge_people(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Merge two active people and their current identity projections once."""

        user_id = _required_text(payload, "user_id", 100)
        store_id = _required_text(payload, "store_id", 160)
        command_id = _required_text(payload, "command_id", 160)
        survivor_person_id = _required_text(payload, "survivor_person_id", 160)
        merged_person_id = _required_text(payload, "merged_person_id", 160)
        expected_survivor_revision = _required_text(
            payload,
            "expected_survivor_revision",
            128,
        )
        expected_merged_revision = _required_text(
            payload,
            "expected_merged_revision",
            128,
        )
        expected_survivor_card_revision = _required_nonnegative_int(
            payload,
            "expected_survivor_card_revision",
        )
        expected_merged_card_revision = _required_nonnegative_int(
            payload,
            "expected_merged_card_revision",
        )
        if survivor_person_id == merged_person_id:
            raise DomainStateConflict("请选择两个不同的人物")
        if store_id != self.repository.store_version_id:
            raise DomainStateConflict("请求记忆库与当前应用范围不一致")

        card_mode = str(payload.get("card_mode") or "").strip()
        if card_mode not in {"present", "absent"}:
            raise ApiValidationError(
                "card_mode 必须是 present 或 absent",
                field="card_mode",
                code="unsupported_value",
            )
        raw_card = payload.get("card")
        if card_mode == "present":
            if not isinstance(raw_card, dict):
                raise ApiValidationError(
                    "合并后保留资料卡时需要提交完整资料卡",
                    field="card",
                    code="required",
                )
            card = normalize_person_card_payload(raw_card)
        else:
            if raw_card is not None and raw_card != "":
                raise ApiValidationError(
                    "无资料卡模式不能提交资料卡内容",
                    field="card",
                    code="invalid_value",
                )
            card = None
        reason = _optional_text(payload.get("reason"), 500) or "用户确认两个记录属于同一人物"
        actor = _optional_text(payload.get("actor"), 120) or user_id
        normalized_payload = {
            "user_id": user_id,
            "store_id": store_id,
            "command_id": command_id,
            "survivor_person_id": survivor_person_id,
            "merged_person_id": merged_person_id,
            "expected_survivor_revision": expected_survivor_revision,
            "expected_merged_revision": expected_merged_revision,
            "expected_survivor_card_revision": expected_survivor_card_revision,
            "expected_merged_card_revision": expected_merged_card_revision,
            "card_mode": card_mode,
            "card": card,
            "reason": reason,
            "actor": actor,
        }
        fingerprint = command_fingerprint(normalized_payload)
        existing_command = self.repository.get_domain_command_record(user_id, command_id)
        if existing_command is not None:
            if (
                existing_command.get("command_type") != "person.merge"
                or existing_command.get("subject_id") != survivor_person_id
                or existing_command.get("payload_fingerprint") != fingerprint
            ):
                raise DomainIdempotencyConflict()
            return {
                **existing_command["result_snapshot"],
                "receipt": {**existing_command["receipt"], "status": "replayed"},
                "replayed": True,
            }

        draft = {
            "survivor_person_id": survivor_person_id,
            "merged_person_id": merged_person_id,
            "card_mode": card_mode,
            "card": card,
            "reason": reason,
        }

        def preview_builder(
            repository: Any,
            survivor: PersonMemory,
            merged: PersonMemory,
        ) -> dict[str, Any]:
            return self._build_person_merge_preview(
                survivor,
                merged,
                survivor_person_id=survivor.id,
                repository=repository,
            )

        def operation(
            repository: Any,
            survivor: PersonMemory,
            merged: PersonMemory,
        ) -> tuple[
            dict[str, Any],
            PersonMemory,
            PersonMemory,
            list[dict[str, Any]],
            dict[str, Any],
        ]:
            return self._apply_person_merge(
                repository,
                survivor=survivor,
                merged=merged,
                command_id=command_id,
                card_mode=card_mode,
                card=card,
                actor=actor,
                reason=reason,
            )

        result, receipt, replayed = self.repository.apply_person_merge_transaction(
            user_id=user_id,
            store_id=store_id,
            command_id=command_id,
            payload_fingerprint=fingerprint,
            survivor_person_id=survivor_person_id,
            merged_person_id=merged_person_id,
            expected_survivor_revision=expected_survivor_revision,
            expected_merged_revision=expected_merged_revision,
            expected_survivor_card_revision=expected_survivor_card_revision,
            expected_merged_card_revision=expected_merged_card_revision,
            draft=draft,
            preview_builder=preview_builder,
            operation=operation,
            reason=reason,
        )
        return {
            **result,
            "receipt": receipt.as_dict(),
            "replayed": replayed,
        }

    def _apply_person_merge(
        self,
        repository: Any,
        *,
        survivor: PersonMemory,
        merged: PersonMemory,
        command_id: str,
        card_mode: str,
        card: dict[str, Any] | None,
        actor: str,
        reason: str,
    ) -> tuple[
        dict[str, Any],
        PersonMemory,
        PersonMemory,
        list[dict[str, Any]],
        dict[str, Any],
    ]:
        has_any_card = _person_has_card(survivor) or _person_has_card(merged)
        if has_any_card and card_mode != "present":
            raise DomainStateConflict("已有资料卡不能在人物合并时被删除")
        if not has_any_card and card_mode != "absent":
            raise DomainStateConflict("两边都没有资料卡时不能借合并创建资料卡")
        if card_mode == "present" and card is None:
            raise DomainStateConflict("合并后资料卡内容缺失")

        now = utc_now()
        context = _person_merge_projection_context(
            repository,
            user_id=survivor.user_id,
            merged_person_id=merged.id,
        )
        moved_mentions = context.moved_mentions
        redirected_candidates = context.redirected_candidates
        redirected_suppressions = context.redirected_suppressions
        all_participant_edges = context.participant_edges
        affected_event_ids = {
            item.event_id for item in moved_mentions
        }
        affected_event_ids.update(
            item.source_id
            for item in all_participant_edges
            if item.target_id == merged.id
            and item.status not in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}
        )
        for candidate in redirected_candidates:
            affected_event_ids.update(candidate.source_event_ids)
        for suppression in redirected_suppressions:
            affected_event_ids.update(suppression.source_event_ids)
        relevant_edges_before = [
            item
            for item in all_participant_edges
            if item.source_id in affected_event_ids
        ]
        before_snapshot = {
            "survivor": survivor.model_dump(mode="json"),
            "merged": merged.model_dump(mode="json"),
            "mentions": [item.model_dump(mode="json") for item in moved_mentions],
            "candidates": [
                item.model_dump(mode="json") for item in redirected_candidates
            ],
            "suppressions": [
                item.model_dump(mode="json") for item in redirected_suppressions
            ],
            "participant_edges": [
                item.model_dump(mode="json") for item in relevant_edges_before
            ],
            "actor": actor,
            "reason": reason,
        }

        survivor_payload = survivor.model_dump(mode="json")
        card_changed = False
        if card_mode == "present":
            assert card is not None
            before_card = person_card_snapshot(survivor, extras=set(CARD_UNDERSTANDING_FIELDS))
            # Older callers submit only the seven identity/card fields. Carry their
            # separately saved user observations with the active identity as well.
            source_card = person_card_snapshot(merged, extras=set(CARD_UNDERSTANDING_FIELDS))
            card = dict(card)
            # An unchanged role in the selected preview keeps its recorded provenance.
            # New roles explicitly supplied by the user keep the normalized user source.
            previous_roles = [*before_card["role_tags"], *source_card["role_tags"]]
            role_keys = ("role_label", "role_status", "valid_from", "valid_to", "custom_label")
            known_sources = {
                tuple(role.get(key) for key in role_keys): role["source"]
                for role in sorted(previous_roles, key=lambda entry: entry.get("source") == "explicit_user")
            }
            card["role_tags"] = [
                {**role, "source": known_sources.get(tuple(role.get(key) for key in role_keys), role["source"])}
                for role in card["role_tags"]
            ]
            for field in CARD_UNDERSTANDING_FIELDS:
                if field not in card:
                    card[field] = _stable_merge_values(before_card[field], source_card[field])
            card_changed = (
                survivor.card_state != PersonCardState.PRESENT or before_card != card
            )
            next_card_revision = survivor.card_revision + (1 if card_changed else 0)
            history = list(survivor.card_revision_history)
            if card_changed:
                history.append(
                    PersonCardRevision(
                        revision=next_card_revision,
                        saved_at=now,
                        command_id=command_id,
                        actor=actor,
                        source="person_merge",
                        evidence=[merged.id],
                        before=before_card,
                        after=dict(card),
                    )
                )
            survivor_payload.update(
                {
                    **{field: card[field] for field in CARD_FIELDS},
                    **card_understanding_updates(survivor, card, merged_person=merged),
                    "relationship_type": card["relationship_type"],
                    "role_assignments": list(card["role_tags"]),
                    "custom_role_label": next(
                        (
                            item.get("custom_label")
                            for item in card["role_tags"]
                            if item.get("source") == "explicit_user"
                            and item.get("custom_label")
                        ),
                        None,
                    ),
                    "card_state": PersonCardState.PRESENT.value,
                    "card_revision": next_card_revision,
                    "card_saved_at": (
                        now.isoformat()
                        if card_changed
                        else survivor.card_saved_at.isoformat()
                        if survivor.card_saved_at
                        else now.isoformat()
                    ),
                    "card_revision_history": [
                        item.model_dump(mode="json") for item in history
                    ],
                }
            )
        survivor_payload.update(
            {
                "identity_names": [
                    item.model_dump(mode="json")
                    for item in _merged_person_identity_names(
                        survivor,
                        merged,
                        card=card if card_mode == "present" else None,
                    )
                ],
                "updated_at": now.isoformat(),
            }
        )
        saved_survivor = PersonMemory.model_validate(survivor_payload)
        saved_merged = merged.model_copy(
            update={
                "status": PersonStatus.MERGED,
                "surviving_person_id": saved_survivor.id,
                "updated_at": now,
            }
        )
        repository.save_memory(saved_survivor)
        repository.save_memory(saved_merged)

        saved_mentions = []
        for mention in moved_mentions:
            saved_mentions.append(
                repository.save_person_mention(
                    mention.model_copy(
                        update={
                            "resolved_person_id": saved_survivor.id,
                            "updated_at": now,
                        }
                    )
                )
            )

        saved_candidates = []
        for candidate in redirected_candidates:
            possible_person_ids = _unique_texts(
                [
                    saved_survivor.id if item == saved_merged.id else item
                    for item in candidate.possible_person_ids
                ]
            )
            saved_candidates.append(
                repository.save_person_identity_candidate(
                    candidate.model_copy(
                        update={
                            "suggested_person_id": (
                                saved_survivor.id
                                if candidate.suggested_person_id == saved_merged.id
                                else candidate.suggested_person_id
                            ),
                            "possible_person_ids": possible_person_ids,
                            "updated_at": now,
                        }
                    )
                )
            )

        saved_suppressions = []
        for suppression in redirected_suppressions:
            saved_suppressions.append(
                repository.save_person_identity_suppression(
                    suppression.model_copy(
                        update={
                            "suggested_person_id": saved_survivor.id,
                            "history": [
                                *suppression.history,
                                {
                                    "action": "merge_target_redirected",
                                    "command_id": command_id,
                                    "from_person_id": saved_merged.id,
                                    "to_person_id": saved_survivor.id,
                                    "actor": actor,
                                    "created_at": now.isoformat(),
                                },
                            ],
                        }
                    )
                )
            )

        saved_edges: list[Edge] = []
        for event_id in sorted(affected_event_ids):
            event = repository.get_memory(event_id)
            if not isinstance(event, EventMemory) or event.user_id != survivor.user_id:
                continue
            event_edges_before = [
                item for item in relevant_edges_before if item.source_id == event_id
            ]
            recomputed = self._recompute_participant_edges_for_event(
                event,
                reason="user_merged_people",
                repository=repository,
            )
            normalized_edges = []
            for edge in recomputed:
                if (
                    edge.target_id == saved_merged.id
                    and edge.status not in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}
                ):
                    edge = edge.model_copy(
                        update={
                            "status": EdgeStatus.RETIRED,
                            "properties": {
                                **edge.properties,
                                "retired_reason": "person_merged",
                            },
                            "updated_at": now,
                        }
                    )
                normalized_edges.append(edge)
            persisted = [repository.save_edge(item) for item in normalized_edges]
            saved_edges.extend(persisted)
            old_live_edges = [
                item
                for item in event_edges_before
                if item.target_id == saved_merged.id
                and item.status not in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}
            ]
            survivor_is_live = any(
                item.target_id == saved_survivor.id
                and item.status not in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}
                for item in persisted
            )
            if old_live_edges and not survivor_is_live:
                strongest = next(
                    (
                        item
                        for item in old_live_edges
                        if item.status == EdgeStatus.CONFIRMED
                    ),
                    old_live_edges[0],
                )
                properties = {
                    **strongest.properties,
                    "source": "user_confirmed_person_merge",
                    "creation_reason": "person_identity_merge",
                    "merged_from_edge_ids": [item.id for item in old_live_edges],
                    "related_object_versions": {
                        "source": {
                            "id": event.id,
                            "version": entity_revision(event),
                        },
                        "target": {
                            "id": saved_survivor.id,
                            "version": entity_revision(saved_survivor),
                        },
                    },
                }
                saved_edges.append(
                    repository.save_edge(
                        Edge(
                            user_id=survivor.user_id,
                            source_id=event.id,
                            target_id=saved_survivor.id,
                            edge_type=EdgeType.PARTICIPANT,
                            status=strongest.status,
                            confidence=strongest.confidence,
                            properties=properties,
                        )
                    )
                )

        same_person_edge = repository.save_edge(
            Edge(
                user_id=survivor.user_id,
                source_id=saved_merged.id,
                target_id=saved_survivor.id,
                edge_type=EdgeType.SAME_PERSON_AS,
                status=EdgeStatus.CONFIRMED,
                confidence=1.0,
                properties={
                    "source": "user_confirmed_person_merge",
                    "creation_reason": "person_identity_merge",
                    "merge_audit_id": command_id,
                    "merge_source": "user_confirmed_people_merge",
                    "merged_from_person_id": saved_merged.id,
                    "merged_into_person_id": saved_survivor.id,
                    "actor": actor,
                    "reason": reason,
                },
            )
        )
        saved_edges.append(same_person_edge)

        invalidations = [
            *[
                {"type": "participant_projection", "event_id": event_id}
                for event_id in sorted(affected_event_ids)
            ],
            {"type": "person_context", "person_id": saved_survivor.id},
            {"type": "person_context", "person_id": saved_merged.id},
            {
                "type": "derived_person_understanding",
                "person_ids": [saved_survivor.id, saved_merged.id],
                "action": "manual_refresh_required",
            },
        ]
        affected = {
            "event_ids": sorted(affected_event_ids),
            "mention_ids": [item.id for item in saved_mentions],
            "candidate_ids": [item.id for item in saved_candidates],
            "suppression_ids": [item.id for item in saved_suppressions],
            "edge_ids": list(dict.fromkeys(item.id for item in saved_edges)),
        }
        merge_record = {
            "command_id": command_id,
            "survivor_person_id": saved_survivor.id,
            "merged_person_id": saved_merged.id,
            "survivor": _person_management_summary(saved_survivor),
            "merged_person": _person_management_summary(saved_merged),
            "card_changed": card_changed,
            "affected": affected,
            "actor": actor,
            "reason": reason,
            "created_at": now.isoformat(),
        }
        result = {
            "survivor": _person_management_payload(saved_survivor),
            "merged_person": _person_management_payload(saved_merged),
            "mentions": [_mention_management_payload(item) for item in saved_mentions],
            "candidates": [item.model_dump(mode="json") for item in saved_candidates],
            "suppressions": [
                item.model_dump(mode="json") for item in saved_suppressions
            ],
            "edges": [_serialize(item) for item in _unique_edges(saved_edges)],
            "merge": merge_record,
            "affected": affected,
            "invalidations": invalidations,
            "message": "人物已合并；相关理解需要用户主动更新",
        }
        return result, saved_survivor, saved_merged, invalidations, before_snapshot

    def reassign_person_mention(
        self,
        mention_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Move one exact mention to a confirmed person without rewriting source text."""

        user_id = _required_text(payload, "user_id", 100)
        store_id = _required_text(payload, "store_id", 160)
        command_id = _required_text(payload, "command_id", 160)
        event_id = _required_text(payload, "event_id", 160)
        current_person_id = _required_text(payload, "current_person_id", 160)
        expected_mention_revision = _required_text(
            payload,
            "expected_mention_revision",
            128,
        )
        if "expected_identity_event_version" not in payload:
            raise ApiValidationError(
                "expected_identity_event_version不能为空",
                field="expected_identity_event_version",
                code="required",
            )
        raw_identity_event_version = payload.get("expected_identity_event_version")
        expected_identity_event_version = (
            None
            if raw_identity_event_version is None
            else str(raw_identity_event_version).strip()[:128]
        )
        expected_event_revision = _required_text(
            payload,
            "expected_event_revision",
            128,
        )
        expected_current_person_revision = _required_text(
            payload,
            "expected_current_person_revision",
            128,
        )
        target_mode = str(payload.get("target_mode") or "").strip()
        if target_mode not in {"existing_person", "new_person"}:
            raise ApiValidationError(
                "请选择已有人物或新建人物",
                field="target_mode",
                code="unsupported_value",
            )
        reason = _optional_text(payload.get("reason"), 500) or "用户纠正了这条经历中的人物"
        actor = _optional_text(payload.get("actor"), 120) or user_id

        if store_id != self.repository.store_version_id:
            raise DomainStateConflict("请求记忆库与当前应用范围不一致")

        expected_target_person_revision: str | None = None
        target_person_id: str | None = None
        canonical_name: str | None = None
        if target_mode == "existing_person":
            target_person_id = _required_text(payload, "target_person_id", 160)
            expected_target_person_revision = _required_text(
                payload,
                "expected_target_person_revision",
                128,
            )
        else:
            canonical_name = _clean_person_name(payload.get("canonical_name"))
            if not canonical_name:
                raise ApiValidationError(
                    "新人物需要名称",
                    field="canonical_name",
                    code="required",
                )

        normalized_payload = {
            "mention_id": mention_id,
            "user_id": user_id,
            "store_id": store_id,
            "command_id": command_id,
            "event_id": event_id,
            "current_person_id": current_person_id,
            "expected_mention_revision": expected_mention_revision,
            "expected_identity_event_version": expected_identity_event_version,
            "expected_event_revision": expected_event_revision,
            "expected_current_person_revision": expected_current_person_revision,
            "target_mode": target_mode,
            "target_person_id": target_person_id,
            "expected_target_person_revision": expected_target_person_revision,
            "canonical_name": canonical_name,
            "reason": reason,
            "actor": actor,
        }
        fingerprint = command_fingerprint(normalized_payload)
        existing_command = self.repository.get_domain_command_record(user_id, command_id)
        if existing_command is not None:
            if (
                existing_command.get("command_type") != "person_mention.reassign"
                or existing_command.get("subject_id") != mention_id
                or existing_command.get("payload_fingerprint") != fingerprint
            ):
                raise DomainIdempotencyConflict()
            replay_receipt = {
                **existing_command["receipt"],
                "status": "replayed",
            }
            return {
                **existing_command["result_snapshot"],
                "receipt": replay_receipt,
                "replayed": True,
            }

        mention = self.repository.get_person_mention(mention_id)
        event = self.repository.get_memory(event_id)
        old_person = self.repository.get_memory(current_person_id)
        if not isinstance(mention, PersonMention) or mention.user_id != user_id:
            raise DomainNotFoundError("人物提及不存在")
        if not isinstance(event, EventMemory) or event.user_id != user_id:
            raise DomainNotFoundError("事件不存在")
        if not isinstance(old_person, PersonMemory) or old_person.user_id != user_id:
            raise DomainNotFoundError("当前人物不存在")

        if target_mode == "existing_person":
            assert target_person_id is not None
            target = self.repository.get_memory(target_person_id)
            if not isinstance(target, PersonMemory) or target.user_id != user_id:
                raise DomainNotFoundError("目标人物不存在")
            if target.id == old_person.id:
                raise DomainStateConflict("目标人物不能与当前人物相同")
            if target.status != PersonStatus.ACTIVE or target.verification_status not in {
                VerificationStatus.USER_CONFIRMED,
                VerificationStatus.USER_CORRECTED,
            }:
                raise DomainStateConflict("只能更换为当前记忆库中已确认的活跃人物")
            updated_resolution = PersonMentionResolutionStatus.CONFIRMED_LINK
        else:
            assert canonical_name is not None
            target = PersonMemory(
                user_id=user_id,
                canonical_name=canonical_name,
                aliases=[],
                identity_names=[
                    IdentityName(
                        value=canonical_name,
                        source=IdentityNameSource.CANONICAL,
                        trust=IdentityNameTrust.CONFIRMED,
                    ),
                    IdentityName(
                        value=mention.mention_text,
                        source=IdentityNameSource.EVENT_MENTION,
                        trust=IdentityNameTrust.CONFIRMED,
                        mention_ids=[mention.id],
                    ),
                ],
                card_state=PersonCardState.ABSENT,
                origin=MemoryOrigin.EXPLICIT_USER,
                verification_status=VerificationStatus.USER_CONFIRMED,
            )
            updated_resolution = PersonMentionResolutionStatus.CONFIRMED_NEW
        now = utc_now()
        updated_mention = mention.model_copy(
            update={
                "resolved_person_id": target.id,
                "resolution_status": updated_resolution,
                "updated_at": now,
            }
        )
        archive_old_person = (
            old_person.card_state == PersonCardState.ABSENT
            and not self._person_has_other_identity_evidence(
                user_id,
                old_person.id,
                {mention.id},
            )
        )
        updated_old_person = (
            old_person.model_copy(
                update={
                    "status": PersonStatus.ARCHIVED,
                    "archive_reason": PersonArchiveReason.IDENTITY_REASSIGNED_WITHOUT_EVIDENCE,
                    "archived_at": now,
                    "updated_at": now,
                }
            )
            if archive_old_person
            else old_person
        )
        event_mentions = self.repository.list_person_mentions(user_id, event_id=event.id)
        relevant_mention_ids = {item.id for item in event_mentions}
        candidates = [
            item
            for item in self.repository.list_person_identity_candidates(user_id)
            if relevant_mention_ids.intersection(item.mention_ids)
        ]
        participant_edges = self.repository.list_edges(
            user_id,
            include_rejected=True,
            edge_type=EdgeType.PARTICIPANT,
        )
        evidence_mentions = [
            item
            for item in self.repository.list_person_mentions(user_id)
            if item.event_id == event.id or item.resolved_person_id == old_person.id
        ]
        evidence_edges = [
            item
            for item in participant_edges
            if item.source_id == event.id or item.target_id == old_person.id
        ]
        edges = self._recompute_participant_edges_for_event(
            event,
            mention_overrides=[updated_mention],
            memory_overrides=[target, updated_old_person],
            reason="user_reassigned_person_mention",
        )
        invalidations = [
            {"type": "participant_projection", "event_id": event.id},
            {"type": "person_context", "person_id": old_person.id},
            {"type": "person_context", "person_id": target.id},
            {
                "type": "derived_person_understanding",
                "person_ids": [old_person.id, target.id],
                "action": "manual_refresh_required",
            },
        ]
        correction = {
            "command_id": command_id,
            "mention_id": mention.id,
            "event": _person_management_event(event),
            "mention_text": mention.mention_text,
            "old_person": _person_management_summary(old_person),
            "new_person": _person_management_summary(target),
            "target_mode": target_mode,
            "actor": actor,
            "reason": reason,
            "created_at": now.isoformat(),
        }
        result = {
            "mention": _mention_management_payload(updated_mention),
            "old_person": _person_management_payload(updated_old_person),
            "new_person": _person_management_payload(target),
            "edges": [_serialize(item) for item in edges],
            "correction": correction,
            "invalidations": invalidations,
            "message": (
                "已更换人物；新人物资料卡尚未创建"
                if target_mode == "new_person"
                else "已更换这条经历对应的人物"
            ),
        }
        saved_result, receipt, replayed = (
            self.repository.apply_person_mention_reassignment_transaction(
                user_id=user_id,
                store_id=store_id,
                command_id=command_id,
                payload_fingerprint=fingerprint,
                mention_id=mention.id,
                event_id=event.id,
                current_person_id=old_person.id,
                expected_mention_revision=expected_mention_revision,
                expected_identity_event_version=expected_identity_event_version,
                expected_event_revision=expected_event_revision,
                expected_current_person_revision=expected_current_person_revision,
                target_mode=target_mode,
                target_person=target,
                expected_target_person_revision=expected_target_person_revision,
                updated_mention=updated_mention,
                updated_old_person=updated_old_person,
                edges=edges,
                guarded_mention_revisions={
                    item.id: entity_revision(item) for item in evidence_mentions
                },
                guarded_candidate_revisions={
                    item.id: entity_revision(item) for item in candidates
                },
                guarded_edge_revisions={
                    item.id: entity_revision(item) for item in evidence_edges
                },
                result=result,
                invalidations=invalidations,
                actor=actor,
                reason=reason,
            )
        )
        return {
            **saved_result,
            "receipt": receipt.as_dict(),
            "replayed": replayed,
        }

    def person_identity_review(
        self,
        user_id: str,
        *,
        bucket: str = "all",
        search: str = "",
        event_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
        cursor: str | None = None,
        generation: str | None = None,
    ) -> dict[str, Any]:
        """Return the small, persisted identity queue instead of raw ``fact.who``."""

        normalized_search = search.strip().lower()
        all_mentions = self.repository.list_person_mentions(user_id)
        mention_map_all = {item.id: item for item in all_mentions}
        candidates = self.repository.list_person_identity_candidates(user_id)
        if bucket == "deferred":
            candidates = [
                item for item in candidates
                if item.status == PersonIdentityCandidateStatus.DEFERRED
                and any(
                    is_identity_candidate_eligible(mention_map_all[mention_id])
                    for mention_id in item.mention_ids
                    if mention_id in mention_map_all
                )
            ]
        elif bucket == "suppressed":
            candidates = [
                item
                for item in candidates
                if item.status == PersonIdentityCandidateStatus.SUPPRESSED
            ]
        elif bucket != "history":
            candidates = [
                item for item in candidates
                if item.status in {
                    PersonIdentityCandidateStatus.PENDING,
                    PersonIdentityCandidateStatus.DEFERRED,
                }
                and any(
                    is_identity_candidate_eligible(mention_map_all[mention_id])
                    for mention_id in item.mention_ids
                    if mention_id in mention_map_all
                )
            ]
        else:
            candidates = [
                item for item in candidates
                if item.status not in {
                    PersonIdentityCandidateStatus.PENDING,
                    PersonIdentityCandidateStatus.DEFERRED,
                }
            ]
        if event_id:
            candidates = [item for item in candidates if event_id in item.source_event_ids]
        if bucket and bucket != "all":
            bucket_aliases = {
                "suggested_merge": {PersonIdentityCandidateKind.EXACT_ALIAS, PersonIdentityCandidateKind.LIKELY_SAME},
                "likely_new": {PersonIdentityCandidateKind.LIKELY_NEW},
                "insufficient_information": {PersonIdentityCandidateKind.INSUFFICIENT_INFORMATION, PersonIdentityCandidateKind.AMBIGUOUS},
            }
            allowed = bucket_aliases.get(bucket)
            if allowed is not None:
                candidates = [item for item in candidates if item.candidate_kind in allowed]
        if normalized_search:
            candidates = [
                item
                for item in candidates
                if normalized_search in item.display_name.lower()
                or any(normalized_search in evidence.lower() for evidence in item.evidence)
            ]
        event_by_id = {
            item.id: item
            for item in self.repository.list_memories(user_id, MemoryType.EVENT)
            if isinstance(item, EventMemory) and not _is_source_chunk(item)
        }
        candidate_metrics = {
            item.id: _identity_candidate_metrics(item, mention_map_all, event_by_id)
            for item in candidates
        }
        candidates.sort(
            key=lambda item: _identity_candidate_sort_key(
                item,
                candidate_metrics[item.id],
            )
        )
        current_generation = _identity_review_generation(candidates, candidate_metrics)
        total = len(candidates)
        cursor_reset = bool(generation and generation != current_generation)
        decoded_cursor = None if cursor_reset else _decode_identity_cursor(cursor)
        if cursor and decoded_cursor is None and not cursor_reset:
            cursor_reset = True
        if decoded_cursor and decoded_cursor.get("generation") != current_generation:
            cursor_reset = True
            decoded_cursor = None
        if decoded_cursor:
            cursor_key = _identity_cursor_sort_key(decoded_cursor)
            candidates = [
                item
                for item in candidates
                if _identity_candidate_sort_key(item, candidate_metrics[item.id]) > cursor_key
            ]
        remaining_total = len(candidates)
        safe_limit = max(1, min(limit, 100))
        safe_offset = 0 if cursor or cursor_reset else max(0, offset)
        candidates = candidates[safe_offset : safe_offset + safe_limit]
        mention_map = {
            item.id: item
            for candidate in candidates
            for item in all_mentions
            if item.id in candidate.mention_ids
        }
        people = [
            item
            for item in self.repository.list_memories(user_id, MemoryType.PERSON)
            if isinstance(item, PersonMemory)
            and item.status not in {PersonStatus.MERGED, PersonStatus.IGNORED, PersonStatus.ARCHIVED}
        ]
        jobs = self.repository.list_identity_postprocess_jobs(user_id, limit=100)
        reviews = self.repository.list_person_identity_candidate_reviews(user_id)
        candidate_payloads: list[dict[str, Any]] = []
        for candidate in candidates:
            metrics = candidate_metrics[candidate.id]
            candidate_payloads.append(
                {
                    **_serialize(candidate),
                    "distinct_event_count": metrics["distinct_event_count"],
                    "active_event_count": metrics["active_event_count"],
                    "inactive_event_count": metrics["inactive_event_count"],
                    "first_related_at": metrics["first_related_at"],
                    "source_events": [
                        _person_event_summary(event_by_id[event_key])
                        for event_key in metrics["event_ids"]
                        if event_key in event_by_id
                    ],
                    "evidence_highlights": [
                        {
                            "mention_id": mention.id,
                            "event_id": mention.event_id,
                            "mention_text": mention.mention_text,
                            "text": mention.evidence_text or "",
                            "context_signature": mention.context_signature,
                        }
                        for mention_id in candidate.mention_ids
                        if (mention := mention_map.get(mention_id)) is not None
                    ],
                    "mentions": [
                        _serialize(mention)
                        for mention_id in candidate.mention_ids
                        if (mention := mention_map.get(mention_id)) is not None
                    ],
                }
            )
        next_cursor = None
        if candidates and safe_offset + safe_limit < remaining_total:
            last = candidates[-1]
            next_cursor = _encode_identity_cursor(
                current_generation,
                _identity_candidate_sort_key(last, candidate_metrics[last.id]),
            )
        return {
            "candidates": candidate_payloads,
            "total": total,
            "offset": safe_offset,
            "limit": safe_limit,
            "next_offset": safe_offset + safe_limit if safe_offset + safe_limit < remaining_total else None,
            "next_cursor": next_cursor,
            "generation": current_generation,
            "cursor_reset": cursor_reset,
            "counts": self._person_identity_counts(user_id),
            "people": [_serialize(item) for item in people],
            "events": [
                _person_event_summary(event)
                for event_id in sorted({event_id for item in candidates for event_id in item.source_event_ids})
                if (event := event_by_id.get(event_id)) is not None
            ],
            "jobs": [_serialize_identity_job(item) for item in jobs],
            "identity_postprocess_jobs": [_serialize_identity_job(item) for item in jobs],
            "reviews": [_serialize(item) for item in reviews[:200]],
        }

    @staticmethod
    def _new_manual_mention_candidate(
        mention: PersonMention, *, withdrawn_person: PersonMemory | None = None,
    ) -> PersonIdentityCandidate:
        key = f"{mention.user_id}|manual-mention|{mention.id}|{mention.identity_event_version}"
        if withdrawn_person is not None:
            key += f"|withdrawal:{withdrawn_person.id}:{withdrawn_person.updated_at.isoformat()}"
        return PersonIdentityCandidate(
            user_id=mention.user_id,
            candidate_key=key,
            entity_kind=mention.entity_kind,
            mention_ids=[mention.id],
            candidate_kind=PersonIdentityCandidateKind.INSUFFICIENT_INFORMATION,
            evidence=_unique_texts([mention.evidence_text or ""]),
            source_event_ids=[mention.event_id],
            identity_event_version=mention.identity_event_version,
            display_name=mention.mention_text,
            role_label_candidates=mention.role_label_candidates,
        )

    def ensure_person_identity_candidate(
        self,
        mention_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Open one persisted review question only after the user acts on a mention."""

        user_id = _required_text(payload, "user_id", 100)
        mention = self.repository.get_person_mention(mention_id)
        if mention is None or mention.user_id != user_id:
            raise DomainNotFoundError("人物提及不存在")
        if not is_identity_candidate_eligible(mention):
            raise DomainStateConflict("这处人物提及不适合判断具体身份")
        if mention.resolved_person_id or mention.resolution_status not in {
            PersonMentionResolutionStatus.UNRESOLVED,
            PersonMentionResolutionStatus.SUGGESTED_MERGE,
        }:
            raise DomainStateConflict("这处人物提及的身份状态已经改变，请刷新后重试")

        event = self.repository.get_memory(mention.event_id)
        if (
            not isinstance(event, EventMemory)
            or event.user_id != user_id
            or event.status not in {
                EventStatus.PENDING,
                EventStatus.NEEDS_REVIEW,
                EventStatus.ACTIVE,
                EventStatus.REVISED,
            }
            or mention.identity_event_version != current_identity_event_version(event)
        ):
            raise DomainRevisionConflict("原事件已经变化，请刷新后重试")

        candidates = self.repository.list_person_identity_candidates(user_id)
        for candidate in candidates:
            if mention.id in candidate.mention_ids and candidate.status in {
                PersonIdentityCandidateStatus.PENDING,
                PersonIdentityCandidateStatus.DEFERRED,
            }:
                return {"candidate": _serialize(candidate), "created": False}

        candidate = self._new_manual_mention_candidate(mention)
        candidate_key = candidate.candidate_key
        if any(existing.candidate_key == candidate_key for existing in candidates):
            raise DomainStateConflict("这处人物提及已有历史判断，请刷新后重试")
        updated_mention = mention.model_copy(update={
            "resolution_status": PersonMentionResolutionStatus.SUGGESTED_MERGE,
            "updated_at": utc_now(),
        })
        committed = self.repository.save_identity_transaction(
            mentions=[updated_mention],
            candidates=[candidate],
            identity_event_cas=[(event.id, event.status, event.updated_at)],
            identity_mention_cas=[
                (mention.id, mention.resolution_status, mention.updated_at)
            ],
        )
        if not committed:
            raise DomainRevisionConflict("人物提及已被其他操作更新，请刷新后重试")
        saved = next(
            (
                item for item in self.repository.list_person_identity_candidates(user_id)
                if item.candidate_key == candidate.candidate_key
            ),
            None,
        )
        if saved is None:
            raise RuntimeError("身份候选保存后未找到")
        return {"candidate": _serialize(saved), "created": True}

    def _person_identity_counts(self, user_id: str) -> dict[str, int]:
        mention_map = {
            item.id: item
            for item in self.repository.list_person_mentions(user_id)
        }
        candidates = self.repository.list_person_identity_candidates(user_id)
        counts = {
            "all": 0,
            "pending": 0,
            "deferred": 0,
            "suppressed": 0,
            "accepted": 0,
            "rejected": 0,
            "suggested_merge": 0,
            "likely_new": 0,
            "insufficient_information": 0,
        }
        for candidate in candidates:
            if not any(
                is_identity_candidate_eligible(mention_map[mention_id])
                for mention_id in candidate.mention_ids
                if mention_id in mention_map
            ):
                continue
            status_key = candidate.status.value
            if status_key in counts:
                counts[status_key] += 1
            if candidate.status not in {
                PersonIdentityCandidateStatus.PENDING,
                PersonIdentityCandidateStatus.DEFERRED,
            }:
                continue
            counts["all"] += 1
            if candidate.candidate_kind in {PersonIdentityCandidateKind.EXACT_ALIAS, PersonIdentityCandidateKind.LIKELY_SAME}:
                counts["suggested_merge"] += 1
            elif candidate.candidate_kind == PersonIdentityCandidateKind.LIKELY_NEW:
                counts["likely_new"] += 1
            else:
                counts["insufficient_information"] += 1
        return counts

    def identity_postprocess_jobs(
        self,
        user_id: str,
        *,
        event_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        normalized_status = None
        if status:
            try:
                normalized_status = IdentityPostprocessJobStatus(status)
            except ValueError as exc:
                raise ValueError("人物后处理任务状态无效") from exc
        jobs = self.repository.list_identity_postprocess_jobs(
            user_id,
            event_id=event_id,
            status=normalized_status,
            limit=limit,
        )
        return {
            "jobs": [_serialize_identity_job(item) for item in jobs],
            "count": len(jobs),
        }

    def retry_identity_postprocess_job(
        self,
        job_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        job = self.repository.get_identity_postprocess_job(job_id)
        if job is None or job.user_id != user_id:
            raise ValueError("人物后处理任务不存在或无权访问")
        if job.status == IdentityPostprocessJobStatus.SUPERSEDED:
            return {
                "job": _serialize_identity_job(job),
                "retryable": False,
                "message": "这条人物后处理任务已过期，请从最新事件版本重试",
            }
        if job.status == IdentityPostprocessJobStatus.RUNNING:
            return {
                "job": _serialize_identity_job(job),
                "retryable": False,
                "message": "这条人物后处理任务正在运行",
            }
        event = self.repository.get_memory(job.event_id)
        if not isinstance(event, EventMemory) or event.user_id != user_id:
            updated = self.repository.update_identity_postprocess_job(
                job.id,
                status=IdentityPostprocessJobStatus.SUPERSEDED,
                last_error="关联事件不存在，任务无法重放",
            )
            return {
                "job": _serialize_identity_job(updated or job),
                "retryable": False,
                "message": "关联事件不存在，任务已过期",
            }
        result = self._execute_identity_postprocess_job(
            event,
            job,
            source="identity_retry",
            force_claim=True,
        )
        return {
            **result,
            "mentions": [_serialize(item) for item in result.get("mentions", [])],
            "candidates": [_serialize(item) for item in result.get("candidates", [])],
            "retryable": result.get("job", {}).get("status")
            in {
                IdentityPostprocessJobStatus.FAILED.value,
                IdentityPostprocessJobStatus.PENDING.value,
            },
            "message": (
                "人物后处理已完成"
                if result.get("job", {}).get("status") == IdentityPostprocessJobStatus.SUCCEEDED.value
                else "人物后处理任务状态已更新"
            ),
        }

    def backfill_person_mentions(self, user_id: str, *, limit: int = 500) -> dict[str, Any]:
        """Create event-local mentions from legacy ``fact.who`` without an LLM call."""

        memories = self.repository.list_memories(user_id, MemoryType.EVENT)
        existing_mentions_by_event: dict[str, list[PersonMention]] = {}
        for mention in self.repository.list_person_mentions(user_id):
            existing_mentions_by_event.setdefault(mention.event_id, []).append(mention)

        def needs_legacy_refresh(event: EventMemory, existing: list[PersonMention]) -> bool:
            live_existing = [
                item
                for item in existing
                if item.resolution_status != PersonMentionResolutionStatus.RETIRED
            ]

            if not live_existing:
                return True
            if any(
                item.source not in {"legacy_fact_who_backfill", "fact_who_fallback"}
                for item in live_existing
            ):
                return False
            if any(
                item.resolution_status
                in {
                    PersonMentionResolutionStatus.CONFIRMED_LINK,
                    PersonMentionResolutionStatus.CONFIRMED_NEW,
                    PersonMentionResolutionStatus.REJECTED,
                }
                for item in live_existing
            ):
                return False
            expected = mentions_from_event_payload(
                user_id=user_id,
                event=event,
                raw_mentions=(
                    event.person_mentions_payload
                    if event.person_mentions_payload is not None
                    else None
                ),
                source="legacy_fact_who_backfill",
            )
            expected_keys = {
                (item.mention_text, item.normalized_text, item.mention_type.value)
                for item in expected
            }
            existing_keys = {
                (item.mention_text, item.normalized_text, item.mention_type.value)
                for item in live_existing
            }
            return expected_keys != existing_keys

        events = [
            item
            for item in memories
            if isinstance(item, EventMemory)
            and not _is_source_chunk(item)
            and item.status in {EventStatus.ACTIVE, EventStatus.REVISED}
            and item.fact.who
            and needs_legacy_refresh(item, existing_mentions_by_event.get(item.id, []))
        ][: max(1, min(limit, 1000))]
        mention_count = 0
        candidate_count = 0
        for event in events:
            result = self.process_event_person_mentions(
                event,
                None,
                source="legacy_fact_who_backfill",
            )
            mention_count += len(result["mentions"])
            candidate_count += len(result["candidates"])
        return {
            "event_count": len(events),
            "mention_count": mention_count,
            "candidate_count": candidate_count,
            "pending_count": self._person_identity_counts(user_id)["all"],
        }

    def _identity_review_request(
        self,
        candidate_id: str,
        action: str,
        payload: dict[str, Any],
    ) -> tuple[str, str, dict[str, Any]]:
        normalized_payload = {
            str(key): value
            for key, value in payload.items()
            if str(key) not in {"idempotency_key", "user_id"}
        }
        normalized_payload["action"] = action
        fingerprint = hashlib.sha256(
            json.dumps(
                normalized_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
        ).hexdigest()
        supplied_key = _optional_text(payload.get("idempotency_key"), 200)
        idempotency_key = supplied_key or (
            f"identity-candidate:{candidate_id}:{action}:{fingerprint[:32]}"
        )
        return idempotency_key, fingerprint, normalized_payload

    def _identity_review_replay(
        self,
        user_id: str,
        idempotency_key: str,
        payload_fingerprint: str,
        candidate_id: str | None = None,
    ) -> dict[str, Any] | None:
        review = self.repository.get_person_identity_candidate_review(
            user_id,
            idempotency_key,
        )
        if review is None:
            return None
        if candidate_id is not None and review.candidate_id != candidate_id:
            raise ValueError("幂等键已用于其他身份候选")
        if review.payload_fingerprint != payload_fingerprint:
            raise ValueError("幂等键冲突：相同幂等键对应了不同的身份审核内容")
        return {
            **review.result_snapshot,
            "review": _serialize(review),
            "idempotent_replay": True,
        }

    def _identity_review_record(
        self,
        *,
        candidate_before: PersonIdentityCandidate,
        candidate_after: PersonIdentityCandidate,
        action: str,
        idempotency_key: str,
        payload_fingerprint: str,
        normalized_payload: dict[str, Any],
        mentions: list[PersonMention],
        people: list[PersonMemory],
        edges: list[Edge],
        result_snapshot: dict[str, Any],
        reviewed_by: str,
    ) -> PersonIdentityCandidateReview:
        return PersonIdentityCandidateReview(
            candidate_id=candidate_before.id,
            user_id=candidate_before.user_id,
            action=PersonIdentityCandidateReviewAction(action),
            idempotency_key=idempotency_key,
            payload_fingerprint=payload_fingerprint,
            normalized_payload=normalized_payload,
            candidate_snapshot={
                **candidate_before.model_dump(mode="json"),
                "after_snapshot": candidate_after.model_dump(mode="json"),
            },
            mention_ids=_unique_texts([item.id for item in mentions]),
            person_ids=_unique_texts([item.id for item in people]),
            edge_ids=_unique_texts([item.id for item in edges]),
            result_snapshot=result_snapshot,
            reviewed_by=reviewed_by,
        )

    def _commit_identity_review(
        self,
        *,
        review: PersonIdentityCandidateReview,
        result: dict[str, Any],
        **transaction_kwargs: Any,
    ) -> dict[str, Any]:
        expected_status = PersonIdentityCandidateStatus(
            str(review.candidate_snapshot.get("status") or "pending")
        )
        transaction_kwargs.setdefault("identity_candidate_id", review.candidate_id)
        transaction_kwargs.setdefault(
            "identity_candidate_expected_status",
            expected_status,
        )
        if "identity_event_cas" not in transaction_kwargs:
            event_ids: set[str] = set()
            transaction_mentions = transaction_kwargs.get("mentions") or []
            event_ids.update(
                mention.event_id
                for mention in transaction_mentions
                if isinstance(mention, PersonMention)
            )
            transaction_edges = transaction_kwargs.get("edges") or []
            event_ids.update(
                edge.source_id
                for edge in transaction_edges
                if isinstance(edge, Edge) and edge.edge_type == EdgeType.PARTICIPANT
            )
            transaction_candidates = transaction_kwargs.get("candidates") or []
            for candidate in transaction_candidates:
                if isinstance(candidate, PersonIdentityCandidate):
                    event_ids.update(candidate.source_event_ids)
            transaction_kwargs["identity_event_cas"] = self._identity_event_cas(
                review.user_id,
                event_ids,
            )
        committed = self.repository.save_identity_transaction(
            **transaction_kwargs,
            candidate_reviews=[review],
        )
        if not committed:
            replay = self._identity_review_replay(
                review.user_id,
                review.idempotency_key,
                review.payload_fingerprint,
                review.candidate_id,
            )
            if replay is not None:
                return replay
            current = self.repository.get_person_identity_candidate(review.candidate_id)
            if current is not None and current.status != expected_status:
                raise ValueError("这条身份候选已被其他审核处理，请刷新后重试")
            raise RuntimeError("身份审核事务未提交且找不到幂等结果")
        return {**result, "review": _serialize(review)}

    def _identity_event_cas(
        self,
        user_id: str,
        event_ids: set[str] | list[str],
    ) -> list[tuple[str, EventStatus, datetime]]:
        cas: list[tuple[str, EventStatus, datetime]] = []
        for event_id in sorted(set(event_ids)):
            event = self.repository.get_memory(event_id)
            if isinstance(event, EventMemory) and event.user_id == user_id:
                cas.append((event.id, event.status, event.updated_at))
        return cas

    def _person_has_other_identity_evidence(
        self,
        user_id: str,
        person_id: str,
        excluded_mention_ids: set[str],
        *,
        repository: Any | None = None,
    ) -> bool:
        repository = repository or self.repository
        for mention in repository.list_person_mentions(user_id):
            if (
                mention.id not in excluded_mention_ids
                and mention.resolved_person_id == person_id
                and mention.resolution_status
                in {
                    PersonMentionResolutionStatus.CONFIRMED_LINK,
                    PersonMentionResolutionStatus.CONFIRMED_NEW,
                }
            ):
                return True
        for edge in repository.list_edges(
            user_id,
            include_rejected=True,
            target_id=person_id,
            edge_type=EdgeType.PARTICIPANT,
        ):
            evidence_items = edge.properties.get("evidence_items")
            if not isinstance(evidence_items, list):
                # A legacy/manual edge is independent evidence and must keep
                # the person alive during an identity correction.
                if edge.status not in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}:
                    return True
                continue
            if any(
                isinstance(item, dict)
                and item.get("status") == "active"
                and str(item.get("mention_id") or "") not in excluded_mention_ids
                for item in evidence_items
            ):
                return True
        return False

    def resolve_person_identity_candidate(
        self,
        candidate_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        self._validate_identity_review_generation(user_id, payload)
        candidate = self.repository.get_person_identity_candidate(candidate_id)
        if not candidate or candidate.user_id != user_id:
            raise ValueError("身份候选不存在")
        action = str(payload.get("action") or "defer").strip()
        supported_actions = {
            "defer",
            "reopen",
            "suppress",
            "link_existing",
            "create_person",
            "reopen_identity",
        }
        if action not in supported_actions:
            raise ValueError("不支持的身份审核动作")
        idempotency_key, payload_fingerprint, normalized_payload = self._identity_review_request(
            candidate_id,
            action,
            payload,
        )
        replay = self._identity_review_replay(
            user_id,
            idempotency_key,
            payload_fingerprint,
            candidate_id,
        )
        if replay is not None:
            return replay
        review_audit = {
            "reviewed_at": utc_now(),
            "reviewed_by": user_id,
            "review_action": action,
            "review_note": _optional_text(
                payload.get("review_note") or payload.get("note"),
                500,
            ),
        }
        if action == "reopen":
            if candidate.status not in {
                PersonIdentityCandidateStatus.DEFERRED,
                PersonIdentityCandidateStatus.SUPPRESSED,
            }:
                return {"candidate": _serialize(candidate), "message": "这条身份候选当前无需重开"}
            mentions = [
                item
                for mention_id in candidate.mention_ids
                if (item := self.repository.get_person_mention(mention_id)) is not None
            ]
            updated = candidate.model_copy(
                update={
                    "status": PersonIdentityCandidateStatus.PENDING,
                    "updated_at": utc_now(),
                    **review_audit,
                }
            )
            restored_mentions = [
                mention.model_copy(
                    update={
                        "resolution_status": (
                            PersonMentionResolutionStatus.SUGGESTED_MERGE
                            if candidate.possible_person_ids or candidate.suggested_person_id
                            else PersonMentionResolutionStatus.UNRESOLVED
                        ),
                        "resolved_person_id": None,
                        "suppression_reason": None,
                        "updated_at": utc_now(),
                    }
                )
                for mention in mentions
                if candidate.status == PersonIdentityCandidateStatus.SUPPRESSED
                and mention.resolution_status == PersonMentionResolutionStatus.SUPPRESSED
            ]
            restored_suppressions = [
                item.model_copy(
                    update={
                        "active": False,
                        "reversed_by": user_id,
                        "reversed_at": utc_now(),
                        "restore_command_id": idempotency_key,
                        "history": [
                            *item.history,
                            {
                                "action": "restore",
                                "command_id": idempotency_key,
                                "restored_by": user_id,
                                "restored_at": utc_now().isoformat(),
                            },
                        ],
                    }
                )
                for item in self.repository.list_person_identity_suppressions(
                    user_id,
                    active=True,
                    candidate_id=candidate.id,
                )
            ]
            reopened_edges: list[Edge] = []
            if restored_mentions:
                reopened_edges = [
                    edge
                    for edges in self._recompute_edges_for_mentions(
                        mentions,
                        mention_overrides=restored_mentions,
                        candidate_overrides=[updated],
                        reason="identity_suppression_restored",
                    )
                    for edge in edges
                ]
            result = {
                "candidate": _serialize(updated),
                "mentions": [_serialize(item) for item in restored_mentions],
                "edges": [_serialize(item) for item in reopened_edges],
                "message": (
                    "已恢复为待判断，之后可以重新决定"
                    if candidate.status == PersonIdentityCandidateStatus.SUPPRESSED
                    else "身份候选已重新打开"
                ),
            }
            review = self._identity_review_record(
                candidate_before=candidate,
                candidate_after=updated,
                action=action,
                idempotency_key=idempotency_key,
                payload_fingerprint=payload_fingerprint,
                normalized_payload=normalized_payload,
                mentions=mentions,
                people=[],
                edges=reopened_edges,
                result_snapshot=result,
                reviewed_by=user_id,
            )
            return self._commit_identity_review(
                review=review,
                result=result,
                candidates=[updated],
                mentions=restored_mentions,
                suppressions=restored_suppressions,
                edges=reopened_edges,
            )
        if action == "reopen_identity" and candidate.status != PersonIdentityCandidateStatus.ACCEPTED:
            return {"candidate": _serialize(candidate), "message": "只有已确认的身份才能纠错重开"}
        if action != "reopen_identity" and candidate.status not in {
            PersonIdentityCandidateStatus.PENDING,
            PersonIdentityCandidateStatus.DEFERRED,
        }:
            return {"candidate": _serialize(candidate), "message": "这条身份候选已经处理过"}
        mentions = [
            item
            for mention_id in candidate.mention_ids
            if (item := self.repository.get_person_mention(mention_id)) is not None
        ]
        action_mentions = mentions
        remainder_candidate: PersonIdentityCandidate | None = None
        if mentions and action != "reopen_identity":
            selected_ids = _selected_identity_mention_ids(candidate, payload)
            selected_ids = _expand_atomic_local_coreference_selection(
                selected_ids,
                mentions,
            )
            action_mentions = [item for item in mentions if item.id in selected_ids]
            remaining_mentions = [item for item in mentions if item.id not in selected_ids]
            if not action_mentions:
                raise ValueError("至少选择一条人物提及")
            if remaining_mentions:
                remainder_candidate = _remaining_identity_candidate(
                    candidate,
                    remaining_mentions,
                )
        if not mentions:
            if action == "reopen_identity":
                created_person_review = candidate.review_action == "create_person"
                updated = candidate.model_copy(
                    update={
                        "status": PersonIdentityCandidateStatus.PENDING,
                        "suggested_person_id": (
                            None if created_person_review else candidate.suggested_person_id
                        ),
                        "updated_at": utc_now(),
                        **review_audit,
                    }
                )
                archived_people: list[PersonMemory] = []
                target_id = candidate.suggested_person_id
                if created_person_review and target_id:
                    target_node = self.repository.get_memory(target_id)
                    if (
                        isinstance(target_node, PersonMemory)
                        and target_node.user_id == user_id
                        and target_node.status == PersonStatus.ACTIVE
                        and not self._person_has_other_identity_evidence(
                            user_id,
                            target_node.id,
                            set(candidate.mention_ids),
                        )
                    ):
                        archived_people.append(
                            target_node.model_copy(
                                update={
                                    "status": PersonStatus.ARCHIVED,
                                    "archive_reason": PersonArchiveReason.IDENTITY_REOPENED_WITHOUT_EVIDENCE,
                                    "archived_at": utc_now(),
                                    "updated_at": utc_now(),
                                }
                            )
                        )
                reopened_edges: list[Edge] = []
                for event_id in _unique_texts(candidate.source_event_ids):
                    event = self.repository.get_memory(event_id)
                    if not isinstance(event, EventMemory) or event.user_id != user_id:
                        continue
                    reopened_edges.extend(
                        self._recompute_participant_edges_for_event(
                            event,
                            candidate_overrides=[updated],
                            memory_overrides=archived_people,
                            reason="identity_reopened_missing_mention",
                        )
                    )
                result = {
                    "candidate": _serialize(updated),
                    "archived_people": [_serialize(item) for item in archived_people],
                    "edges": [_serialize(item) for item in reopened_edges],
                    "message": "身份候选已重新打开，原提及已不存在",
                }
                review = self._identity_review_record(
                    candidate_before=candidate,
                    candidate_after=updated,
                    action=action,
                    idempotency_key=idempotency_key,
                    payload_fingerprint=payload_fingerprint,
                    normalized_payload=normalized_payload,
                    mentions=[],
                    people=archived_people,
                    edges=reopened_edges,
                    result_snapshot=result,
                    reviewed_by=user_id,
                )
                return self._commit_identity_review(
                    review=review,
                    result=result,
                    memories=archived_people,
                    candidates=[updated],
                    edges=reopened_edges,
                )
            updated = candidate.model_copy(
                update={
                    "status": PersonIdentityCandidateStatus.DEFERRED,
                    "updated_at": utc_now(),
                    **review_audit,
                }
            )
            result = {"candidate": _serialize(updated), "message": "身份证据已不存在，已延后"}
            review = self._identity_review_record(
                candidate_before=candidate,
                candidate_after=updated,
                action="defer",
                idempotency_key=idempotency_key,
                payload_fingerprint=payload_fingerprint,
                normalized_payload=normalized_payload,
                mentions=[],
                people=[],
                edges=[],
                result_snapshot=result,
                reviewed_by=user_id,
            )
            return self._commit_identity_review(
                review=review,
                result=result,
                candidates=[updated],
            )

        if action == "reopen_identity":
            mention_ids = {item.id for item in mentions}
            target_ids = _unique_texts(
                [
                    *(item.resolved_person_id for item in mentions if item.resolved_person_id),
                    *([candidate.suggested_person_id] if candidate.suggested_person_id else []),
                ]
            )
            created_person_review = candidate.review_action == "create_person"
            suggestion_ids = [] if created_person_review else _unique_texts(
                [
                    *(candidate.possible_person_ids or []),
                    *([candidate.suggested_person_id] if candidate.suggested_person_id else []),
                ]
            )
            updated_mentions = [
                mention.model_copy(
                    update={
                        "resolution_status": (
                            PersonMentionResolutionStatus.SUGGESTED_MERGE
                            if suggestion_ids
                            else PersonMentionResolutionStatus.UNRESOLVED
                        ),
                        "resolved_person_id": None,
                        "suppression_reason": None,
                        "updated_at": utc_now(),
                    }
                )
                for mention in mentions
                if mention.resolution_status
                in {
                    PersonMentionResolutionStatus.CONFIRMED_LINK,
                    PersonMentionResolutionStatus.CONFIRMED_NEW,
                }
            ]
            updated_candidate = candidate.model_copy(
                update={
                    "status": PersonIdentityCandidateStatus.PENDING,
                    "suggested_person_id": (
                        None if created_person_review else candidate.suggested_person_id
                    ),
                    "updated_at": utc_now(),
                    **review_audit,
                }
            )
            archived_people: list[PersonMemory] = []
            for target_id in target_ids:
                target_node = self.repository.get_memory(target_id)
                if not isinstance(target_node, PersonMemory) or target_node.user_id != user_id:
                    continue
                if (
                    created_person_review
                    and target_node.status == PersonStatus.ACTIVE
                    and not self._person_has_other_identity_evidence(
                        user_id,
                        target_node.id,
                        mention_ids,
                    )
                ):
                    archived_people.append(
                        target_node.model_copy(
                            update={
                                "status": PersonStatus.ARCHIVED,
                                "archive_reason": PersonArchiveReason.IDENTITY_REOPENED_WITHOUT_EVIDENCE,
                                "archived_at": utc_now(),
                                "updated_at": utc_now(),
                            }
                        )
                    )
            edges_by_event = self._recompute_edges_for_mentions(
                mentions,
                mention_overrides=updated_mentions,
                candidate_overrides=[updated_candidate],
                memory_overrides=archived_people,
                reason="identity_reopened",
            )
            reopened_edges = [edge for edges in edges_by_event for edge in edges]
            result = {
                "candidate": _serialize(updated_candidate),
                "mentions": [_serialize(item) for item in updated_mentions],
                "edges": [_serialize(item) for item in reopened_edges],
                "archived_people": [_serialize(item) for item in archived_people],
                "message": "身份已重新打开，原关联已进入待确认状态",
            }
            review = self._identity_review_record(
                candidate_before=candidate,
                candidate_after=updated_candidate,
                action=action,
                idempotency_key=idempotency_key,
                payload_fingerprint=payload_fingerprint,
                normalized_payload=normalized_payload,
                mentions=mentions,
                people=archived_people,
                edges=reopened_edges,
                result_snapshot=result,
                reviewed_by=user_id,
            )
            return self._commit_identity_review(
                review=review,
                result=result,
                memories=archived_people,
                mentions=updated_mentions,
                candidates=[updated_candidate],
                edges=reopened_edges,
            )

        if action == "defer":
            updated = candidate.model_copy(
                update={
                    "status": PersonIdentityCandidateStatus.DEFERRED,
                    "mention_ids": [item.id for item in action_mentions],
                    "source_event_ids": _unique_texts([item.event_id for item in action_mentions]),
                    "updated_at": utc_now(),
                    **review_audit,
                }
            )
            candidate_updates = [updated, *([remainder_candidate] if remainder_candidate else [])]
            affected_edges = [
                edge
                for edges in self._recompute_edges_for_mentions(
                    mentions,
                    mention_overrides=[],
                    candidate_overrides=candidate_updates,
                    reason="user_identity_defer",
                )
                for edge in edges
            ]
            result = {
                "candidate": _serialize(updated),
                "remaining_candidate": _serialize(remainder_candidate)
                if remainder_candidate
                else None,
                "edges": [_serialize(edge) for edge in affected_edges],
                "message": "已排到当前待处理列表末尾，仍可继续处理",
            }
            review = self._identity_review_record(
                candidate_before=candidate,
                candidate_after=updated,
                action=action,
                idempotency_key=idempotency_key,
                payload_fingerprint=payload_fingerprint,
                normalized_payload=normalized_payload,
                mentions=action_mentions,
                people=[],
                edges=affected_edges,
                result_snapshot=result,
                reviewed_by=user_id,
            )
            return self._commit_identity_review(
                review=review,
                result=result,
                candidates=candidate_updates,
                edges=affected_edges,
            )

        if action == "suppress":
            updated_mentions = [
                mention.model_copy(
                    update={
                        "resolution_status": PersonMentionResolutionStatus.SUPPRESSED,
                        "suppression_reason": "user_suppressed_identity_candidate",
                        "updated_at": utc_now(),
                    }
                )
                for mention in action_mentions
            ]
            updated = candidate.model_copy(
                update={
                    "status": PersonIdentityCandidateStatus.SUPPRESSED,
                    "mention_ids": [item.id for item in action_mentions],
                    "source_event_ids": _unique_texts([item.event_id for item in action_mentions]),
                    "updated_at": utc_now(),
                    **review_audit,
                }
            )
            candidate_updates = [updated, *([remainder_candidate] if remainder_candidate else [])]
            edges_by_event = self._recompute_edges_for_mentions(
                mentions,
                mention_overrides=updated_mentions,
                candidate_overrides=candidate_updates,
                reason="user_identity_suppress",
            )
            suppressed_at = utc_now()
            suppressions = [
                PersonIdentitySuppression(
                    store_id=self.repository.store_version_id,
                    user_id=user_id,
                    source_candidate_id=candidate.id,
                    selected_mention_ids=[mention.id],
                    source_event_ids=[mention.event_id],
                    normalized_text=mention.normalized_text or _normalize_person_name(mention.mention_text),
                    context_signature=mention.context_signature,
                    identity_event_version=mention.identity_event_version,
                    suggested_person_id=candidate.suggested_person_id,
                    created_by=user_id,
                    created_at=suppressed_at,
                    history=[
                        {
                            "action": "suppress",
                            "command_id": idempotency_key,
                            "suppressed_by": user_id,
                            "suppressed_at": suppressed_at.isoformat(),
                        }
                    ],
                )
                for mention in action_mentions
            ]
            flattened_edges = [edge for edges in edges_by_event for edge in edges]
            result = {
                "candidate": _serialize(updated),
                "remaining_candidate": _serialize(remainder_candidate)
                if remainder_candidate
                else None,
                "edges": [_serialize(edge) for edge in flattened_edges],
                "message": "已停止提示选中的人物身份候选；事件内容仍保留",
            }
            review = self._identity_review_record(
                candidate_before=candidate,
                candidate_after=updated,
                action=action,
                idempotency_key=idempotency_key,
                payload_fingerprint=payload_fingerprint,
                normalized_payload=normalized_payload,
                mentions=action_mentions,
                people=[],
                edges=flattened_edges,
                result_snapshot=result,
                reviewed_by=user_id,
            )
            return self._commit_identity_review(
                review=review,
                result=result,
                mentions=updated_mentions,
                candidates=candidate_updates,
                suppressions=suppressions,
                edges=flattened_edges,
            )

        target: PersonMemory | None = None
        if action == "link_existing":
            target_id = str(payload.get("person_id") or candidate.suggested_person_id or "").strip()
            target_node = self.repository.get_memory(target_id)
            if (
                not isinstance(target_node, PersonMemory)
                or target_node.user_id != user_id
                or target_node.status != PersonStatus.ACTIVE
                or target_node.verification_status
                not in {
                    VerificationStatus.USER_CONFIRMED,
                    VerificationStatus.USER_CORRECTED,
                }
            ):
                raise ValueError("请选择有效的已确认人物")
            if (
                candidate.entity_kind != PersonEntityKind.UNKNOWN
                and target_node.entity_kind != candidate.entity_kind
            ):
                raise ValueError("身份候选与目标人物的对象类型不一致")
            target = target_node
        elif action == "create_person":
            name = _clean_person_name(payload.get("canonical_name") or candidate.display_name)
            if not name:
                raise ValueError("新人物需要名称")
            relationship_type = _relationship_type(payload.get("relationship_type"))
            role_labels = [
                PersonRoleLabel(str(value))
                for value in _string_list(payload.get("role_label_candidates"))
                if str(value) in {item.value for item in PersonRoleLabel}
            ][:6]
            assignments = [
                PersonRoleAssignment(role_label=label, role_status="unknown", source="explicit_user")
                for label in role_labels
            ]
            target = PersonMemory(
                user_id=user_id,
                canonical_name=name,
                entity_kind=candidate.entity_kind,
                card_state=PersonCardState.ABSENT,
                aliases=_identity_alias_names(
                    action_mentions,
                    excluded_names=[name],
                )[:40],
                identity_names=_identity_names_after_confirmation(
                    [],
                    canonical_name=name,
                    mentions=action_mentions,
                ),
                relationship_type=relationship_type,
                primary_role_label=role_labels[0] if role_labels else None,
                role_assignments=assignments,
                custom_role_label=_optional_text(payload.get("custom_role_label"), 120),
                origin=MemoryOrigin.EXPLICIT_USER,
                verification_status=VerificationStatus.USER_CONFIRMED,
            )
        else:
            raise ValueError("不支持的身份审核动作")

        assert target is not None
        aliases = _unique_person_names(
            [
                *target.aliases,
                *_identity_alias_names(
                    action_mentions,
                    excluded_names=[target.canonical_name, *target.aliases],
                ),
            ]
        )[:40]
        target = target.model_copy(
            update={
                "aliases": aliases,
                "identity_names": _identity_names_after_confirmation(
                    target.identity_names,
                    canonical_name=target.canonical_name,
                    mentions=action_mentions,
                ),
                "updated_at": utc_now(),
            }
        )
        updated_mentions = [
            mention.model_copy(
                update={
                    "resolution_status": PersonMentionResolutionStatus.CONFIRMED_LINK
                    if action == "link_existing"
                    else PersonMentionResolutionStatus.CONFIRMED_NEW,
                    "resolved_person_id": target.id,
                    "updated_at": utc_now(),
                }
            )
            for mention in action_mentions
        ]
        updated = candidate.model_copy(
            update={
                "status": PersonIdentityCandidateStatus.ACCEPTED,
                "mention_ids": [item.id for item in action_mentions],
                "source_event_ids": _unique_texts([item.event_id for item in action_mentions]),
                "suggested_person_id": target.id,
                "possible_person_ids": [target.id] if action == "link_existing" else [],
                "updated_at": utc_now(),
                **review_audit,
            }
        )
        candidate_updates = [updated, *([remainder_candidate] if remainder_candidate else [])]
        edges_by_event = self._recompute_edges_for_mentions(
            mentions,
            mention_overrides=updated_mentions,
            candidate_overrides=candidate_updates,
            memory_overrides=[target],
            reason="user_identity_confirmed",
        )
        confirmed_edges = [edge for edges in edges_by_event for edge in edges]
        result = {
            "candidate": _serialize(updated),
            "person": _serialize(target),
            "edges": [_serialize(edge) for edge in confirmed_edges],
            "remaining_candidate": _serialize(remainder_candidate)
            if remainder_candidate
            else None,
            "message": "身份已确认并更新人物档案",
        }
        review = self._identity_review_record(
            candidate_before=candidate,
            candidate_after=updated,
            action=action,
            idempotency_key=idempotency_key,
            payload_fingerprint=payload_fingerprint,
            normalized_payload=normalized_payload,
            mentions=action_mentions,
            people=[target],
            edges=confirmed_edges,
            result_snapshot=result,
            reviewed_by=user_id,
        )
        return self._commit_identity_review(
            review=review,
            result=result,
            memories=[target],
            mentions=updated_mentions,
            candidates=candidate_updates,
            edges=confirmed_edges,
        )

    def unlink_withdrawn_person(self, repository, person: PersonMemory) -> list[dict[str, Any]]:
        user_id = person.user_id
        now = person.updated_at
        reopened: dict[str, PersonMention] = {}
        candidate_ids, edge_ids = [], []
        for mention in repository.list_person_mentions(user_id):
            if mention.resolved_person_id != person.id or mention.resolution_status in {
                PersonMentionResolutionStatus.RETIRED, PersonMentionResolutionStatus.SUPPRESSED,
                PersonMentionResolutionStatus.REJECTED,
            }:
                continue
            reopened[mention.id] = repository.save_person_mention(mention.model_copy(update={
                "resolved_person_id": None,
                "resolution_status": PersonMentionResolutionStatus.UNRESOLVED,
                "suppression_reason": None,
                "updated_at": now,
            }))

        pending_mentions: set[str] = set()
        for candidate in repository.list_person_identity_candidates(user_id):
            if candidate.status not in {
                PersonIdentityCandidateStatus.PENDING, PersonIdentityCandidateStatus.DEFERRED,
            }:
                continue
            possible = [identity for identity in candidate.possible_person_ids if identity != person.id]
            suggested = None if candidate.suggested_person_id == person.id else candidate.suggested_person_id
            linked = reopened.keys() & set(candidate.mention_ids)
            pending_mentions.update(linked)
            status = PersonIdentityCandidateStatus.PENDING if linked else candidate.status
            if (possible, suggested, status) == (
                candidate.possible_person_ids, candidate.suggested_person_id, candidate.status,
            ):
                continue
            repository.save_person_identity_candidate(candidate.model_copy(update={
                "possible_person_ids": possible, "suggested_person_id": suggested, "status": status,
                "updated_at": now,
            }))
            candidate_ids.append(candidate.id)

        for mention_id in reopened.keys() - pending_mentions:
            mention = reopened[mention_id]
            event = repository.get_memory(mention.event_id)
            if (isinstance(event, EventMemory) and event.user_id == user_id
                    and event.status in {EventStatus.PENDING, EventStatus.NEEDS_REVIEW, EventStatus.ACTIVE, EventStatus.REVISED}
                    and mention.identity_event_version == current_identity_event_version(event)
                    and is_identity_candidate_eligible(mention)):
                candidate = self._new_manual_mention_candidate(mention, withdrawn_person=person)
                repository.save_person_identity_candidate(candidate)
                candidate_ids.append(candidate.id)

        adjacent = {edge.id: edge for edge in (
            repository.list_edges(user_id, source_id=person.id)
            + repository.list_edges(user_id, target_id=person.id)
        )}
        for edge in adjacent.values():
            if edge.edge_type == EdgeType.SAME_PERSON_AS:
                continue
            repository.save_edge(edge.model_copy(update={
                "status": EdgeStatus.RETIRED, "updated_at": now,
                "properties": {**edge.properties, "retired_reason": "person_withdrawn"},
            }))
            edge_ids.append(edge.id)
        return [
            {"kind": kind, "entity_ids": ids}
            for kind, ids in (("person_mentions", list(reopened)), ("identity_candidates", candidate_ids), ("edges", edge_ids))
            if ids
        ]

    def _recompute_edges_for_mentions(
        self,
        mentions: list[PersonMention],
        *,
        mention_overrides: list[PersonMention],
        candidate_overrides: list[PersonIdentityCandidate],
        memory_overrides: list[PersonMemory] | None = None,
        reason: str,
    ) -> list[list[Edge]]:
        event_ids = _unique_texts([mention.event_id for mention in mentions])
        results: list[list[Edge]] = []
        for event_id in event_ids:
            event = self.repository.get_memory(event_id)
            if not isinstance(event, EventMemory) or event.user_id != mentions[0].user_id:
                continue
            results.append(
                self._recompute_participant_edges_for_event(
                    event,
                    mention_overrides=[item for item in mention_overrides if item.event_id == event.id],
                    candidate_overrides=candidate_overrides,
                    memory_overrides=memory_overrides,
                    reason=reason,
                )
            )
        return results
    def resolve_person_identity_candidates(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Apply safe, same-action queue operations as one SQLite transaction."""

        user_id = _required_text(payload, "user_id", 100)
        self._validate_identity_review_generation(user_id, payload)
        action = str(payload.get("action") or "").strip()
        candidate_ids = _unique_texts(_string_list(payload.get("candidate_ids")))[:100]
        if action not in {"defer", "suppress"}:
            raise ValueError("批量审核只支持稍后处理或拒绝建议")
        if not candidate_ids:
            return {"updated_count": 0, "candidates": []}

        candidates = [self.repository.get_person_identity_candidate(item) for item in candidate_ids]
        if any(item is None or item.user_id != user_id for item in candidates):
            raise ValueError("批量审核中包含无效或无权访问的候选")
        pending = [item for item in candidates if item is not None and item.status == PersonIdentityCandidateStatus.PENDING]
        if len(pending) != len(candidates):
            replay_reviews = []
            for candidate in candidates:
                assert candidate is not None
                batch_payload = dict(payload)
                if payload.get("idempotency_key"):
                    batch_payload["idempotency_key"] = f"{payload['idempotency_key']}:{candidate.id}"
                key, fingerprint, _ = self._identity_review_request(
                    candidate.id,
                    action,
                    batch_payload,
                )
                review = self.repository.get_person_identity_candidate_review(user_id, key)
                if (
                    review is None
                    or review.candidate_id != candidate.id
                    or review.payload_fingerprint != fingerprint
                ):
                    raise ValueError("批量审核中包含已经处理过的候选")
                replay_reviews.append(review)
            return {
                "updated_count": len(candidates),
                "candidates": [_serialize(item) for item in candidates if item is not None],
                "reviews": [_serialize(item) for item in replay_reviews],
                "idempotent_replay": True,
                "message": f"已批量处理 {len(candidates)} 条身份候选",
            }

        updated_candidates: list[PersonIdentityCandidate] = []
        updated_mentions: list[PersonMention] = []
        suppressions: list[PersonIdentitySuppression] = []
        updated_edges: list[Edge] = []
        candidate_mentions_by_id: dict[str, list[PersonMention]] = {}
        for candidate in pending:
            assert candidate is not None
            updated_candidates.append(
                candidate.model_copy(
                    update={
                        "status": (
                            PersonIdentityCandidateStatus.SUPPRESSED
                            if action == "suppress"
                            else PersonIdentityCandidateStatus.DEFERRED
                        ),
                        "updated_at": utc_now(),
                        "reviewed_at": utc_now(),
                        "reviewed_by": user_id,
                        "review_action": action,
                        "review_note": _optional_text(
                            payload.get("review_note") or payload.get("note"),
                            500,
                        ),
                    }
                )
            )
            mentions = [
                item
                for mention_id in candidate.mention_ids
                if (item := self.repository.get_person_mention(mention_id)) is not None
            ]
            candidate_mentions_by_id[candidate.id] = mentions
            if action != "suppress":
                continue
            for mention in mentions:
                updated_mentions.append(
                    mention.model_copy(
                        update={
                            "resolution_status": PersonMentionResolutionStatus.SUPPRESSED,
                            "suppression_reason": "user_suppressed_identity_candidate",
                            "updated_at": utc_now(),
                        }
                    )
                )
            suppressed_at = utc_now()
            suppressions.extend(
                PersonIdentitySuppression(
                    store_id=self.repository.store_version_id,
                    user_id=user_id,
                    source_candidate_id=candidate.id,
                    selected_mention_ids=[mention.id],
                    source_event_ids=[mention.event_id],
                    normalized_text=mention.normalized_text or _normalize_person_name(mention.mention_text),
                    context_signature=mention.context_signature,
                    identity_event_version=mention.identity_event_version,
                    suggested_person_id=candidate.suggested_person_id,
                    created_by=user_id,
                    created_at=suppressed_at,
                    history=[
                        {
                            "action": "suppress",
                            "command_id": payload.get("idempotency_key"),
                            "suppressed_by": user_id,
                            "suppressed_at": suppressed_at.isoformat(),
                        }
                    ],
                )
                for mention in mentions
            )
        if action == "suppress":
            for candidate in pending:
                candidate_mentions = [
                    item
                    for mention_id in candidate.mention_ids
                    if (item := self.repository.get_person_mention(mention_id)) is not None
                ]
                updated_edges.extend(
                    edge
                    for edges in self._recompute_edges_for_mentions(
                        candidate_mentions,
                        mention_overrides=[
                            item
                            for item in updated_mentions
                            if item.id in candidate.mention_ids
                        ],
                        candidate_overrides=updated_candidates,
                        reason="user_identity_suppress_batch",
                    )
                    for edge in edges
                )
        reviews: list[PersonIdentityCandidateReview] = []
        review_message = (
            f"已批量停止提示 {len(updated_candidates)} 条身份候选"
            if action == "suppress"
            else f"已批量延后 {len(updated_candidates)} 条身份候选"
        )
        for candidate, updated in zip(pending, updated_candidates):
            batch_payload = dict(payload)
            if payload.get("idempotency_key"):
                batch_payload["idempotency_key"] = f"{payload['idempotency_key']}:{candidate.id}"
            key, fingerprint, normalized_payload = self._identity_review_request(
                candidate.id,
                action,
                batch_payload,
            )
            candidate_edges = [
                edge
                for edge in updated_edges
                if edge.source_id in {mention.event_id for mention in candidate_mentions_by_id.get(candidate.id, [])}
            ]
            result_snapshot = {
                "candidate": _serialize(updated),
                "message": review_message,
            }
            reviews.append(
                self._identity_review_record(
                    candidate_before=candidate,
                    candidate_after=updated,
                    action=action,
                    idempotency_key=key,
                    payload_fingerprint=fingerprint,
                    normalized_payload=normalized_payload,
                    mentions=candidate_mentions_by_id.get(candidate.id, []),
                    people=[],
                    edges=candidate_edges,
                    result_snapshot=result_snapshot,
                    reviewed_by=user_id,
                )
            )
        batch_event_ids = {
            mention.event_id
            for mentions in candidate_mentions_by_id.values()
            for mention in mentions
        }
        batch_mention_cas = [
            (mention.id, mention.resolution_status, mention.updated_at)
            for mentions in candidate_mentions_by_id.values()
            for mention in mentions
        ] if action == "suppress" else []
        committed = self.repository.save_identity_transaction(
            candidates=updated_candidates,
            mentions=updated_mentions,
            candidate_reviews=reviews,
            suppressions=suppressions,
            edges=updated_edges,
            identity_candidate_cas=[
                (candidate.id, candidate.status)
                for candidate in pending
            ],
            identity_event_cas=(
                self._identity_event_cas(user_id, batch_event_ids)
                if action == "suppress"
                else []
            ),
            identity_mention_cas=batch_mention_cas,
        )
        if not committed:
            replay_reviews = [
                self.repository.get_person_identity_candidate_review(user_id, review.idempotency_key)
                for review in reviews
            ]
            if all(
                item is not None
                and item.candidate_id == review.candidate_id
                and item.payload_fingerprint == review.payload_fingerprint
                for item, review in zip(replay_reviews, reviews)
            ):
                return {
                    "updated_count": len(updated_candidates),
                    "candidates": [_serialize(item) for item in updated_candidates],
                    "reviews": [_serialize(item) for item in replay_reviews if item is not None],
                    "idempotent_replay": True,
                    "message": review_message,
                }
            raise ValueError("批量身份候选已被其他审核处理，请刷新后重试")
        return {
            "updated_count": len(updated_candidates),
            "candidates": [_serialize(item) for item in updated_candidates],
            "reviews": [_serialize(item) for item in reviews],
            "message": review_message,
        }

    def _validate_identity_review_generation(
        self,
        user_id: str,
        payload: dict[str, Any],
    ) -> None:
        expected = _optional_text(payload.get("review_generation"), 80)
        if not expected:
            return
        bucket = str(payload.get("review_bucket") or "all").strip()[:40] or "all"
        search = str(payload.get("review_search") or "").strip()[:120]
        event_id = _optional_text(payload.get("review_event_id"), 160)
        current = self.person_identity_review(
            user_id,
            bucket=bucket,
            search=search,
            event_id=event_id,
            limit=1,
        )
        actual = str(current.get("generation") or "")
        if actual == expected:
            return
        raise DomainRevisionConflict(
            "身份候选列表已经更新，请刷新后重新选择",
            details={
                "expected_generation": expected,
                "current_generation": actual,
            },
        )

    def _process_event_person_mentions_live(
        self,
        event: EventMemory,
        raw_mentions: Any = None,
        *,
        source: str = "event_extraction",
        identity_job_id: str | None = None,
        expected_identity_event_version: str | None = None,
        operation_guard: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Save mentions and derive local identity suggestions after event save."""

        mentions = mentions_from_event_payload(
            user_id=event.user_id,
            event=event,
            raw_mentions=raw_mentions,
            source=source,
        )
        identity_version = expected_identity_event_version or current_identity_event_version(event)
        mentions = [
            item.model_copy(update={"identity_event_version": identity_version})
            for item in mentions
        ]
        all_mentions_before = self.repository.list_person_mentions(event.user_id)
        # A one-character nickname is too weak across the whole library.  It
        # can support review only when both derived events came from the same
        # original source chunk (``::event-N`` is the extraction suffix).
        source_material_ref = (event.raw_ref or "").split("::event-", 1)[0]
        short_nickname_event_ids: set[str] = set()
        if source_material_ref:
            for event_id in {item.event_id for item in all_mentions_before}:
                historical_event = self.repository.get_memory(event_id)
                if (
                    isinstance(historical_event, EventMemory)
                    and (historical_event.raw_ref or "").split("::event-", 1)[0]
                    == source_material_ref
                ):
                    short_nickname_event_ids.add(event_id)
        existing_for_event = {
            (item.mention_text, item.normalized_text, item.mention_type.value): item
            for item in all_mentions_before
            if item.event_id == event.id
        }
        mentions = [
            item.model_copy(
                update={
                    "id": existing.id,
                    "created_at": existing.created_at,
                }
            )
            if (
                existing := existing_for_event.get(
                    (item.mention_text, item.normalized_text, item.mention_type.value)
                )
            )
            else item
            for item in mentions
        ]
        local_coreference_groups = safe_local_coreference_groups(mentions)
        existing_people = [
            item
            for item in self.repository.list_memories(event.user_id, MemoryType.PERSON)
            if (
                isinstance(item, PersonMemory)
                and item.status == PersonStatus.ACTIVE
                and item.verification_status
                in {
                    VerificationStatus.USER_CONFIRMED,
                    VerificationStatus.USER_CORRECTED,
                }
            )
        ]
        existing_candidates_before = {
            item.id: item
            for item in self.repository.list_person_identity_candidates(event.user_id)
        }
        incoming_keys: set[tuple[str, str, str]] = set()
        saved: list[PersonMention] = []
        candidates: list[PersonIdentityCandidate] = []
        pending_mentions: dict[str, PersonMention] = {}
        pending_candidates: dict[str, PersonIdentityCandidate] = {}
        pending_edges: list[Edge] = []
        match_methods: dict[str, str] = {}

        def retire_participant_edges(person_id: str, *, reason: str) -> None:
            for edge in self.repository.list_edges(
                event.user_id,
                include_rejected=True,
                source_id=event.id,
                edge_type=EdgeType.PARTICIPANT,
            ):
                if edge.target_id != person_id:
                    continue
                pending_edges.append(
                    edge.model_copy(
                        update={
                            "status": EdgeStatus.RETIRED,
                            "properties": {
                                **edge.properties,
                                "identity_event_version": identity_version,
                                "retired_reason": reason,
                            },
                            "updated_at": utc_now(),
                        }
                    )
                )

        for mention in mentions:
            mention_key = (
                mention.mention_text,
                mention.normalized_text,
                mention.mention_type.value,
            )
            incoming_keys.add(mention_key)
            existing = existing_for_event.get(mention_key)
            existing_confirmed_person_id: str | None = None
            if existing:
                if (
                    existing.resolution_status in {
                        PersonMentionResolutionStatus.CONFIRMED_LINK,
                        PersonMentionResolutionStatus.CONFIRMED_NEW,
                    }
                    and existing.identity_event_version == identity_version
                ):
                    saved.append(existing)
                    continue
                if existing.resolution_status in {
                    PersonMentionResolutionStatus.CONFIRMED_LINK,
                    PersonMentionResolutionStatus.CONFIRMED_NEW,
                }:
                    existing_confirmed_person_id = existing.resolved_person_id
                if existing.resolution_status == PersonMentionResolutionStatus.REJECTED:
                    saved.append(existing)
                    continue
                if (
                    existing.resolution_status == PersonMentionResolutionStatus.SUPPRESSED
                    and existing.identity_event_version == identity_version
                ):
                    saved.append(existing)
                    continue
                mention = mention.model_copy(
                    update={
                        "id": existing.id,
                        "created_at": existing.created_at,
                        "updated_at": utc_now(),
                    }
                )
            active_suppressions = self.repository.list_person_identity_suppressions(
                event.user_id,
                active=True,
                normalized_text=mention.normalized_text,
            )
            automatically_suppressed = _matches_identity_suppression(
                mention,
                active_suppressions,
            )
            direct_matches = direct_person_matches(mention, existing_people)
            matches = direct_matches or exact_person_matches(mention, existing_people)
            derived_matches = (
                [] if matches else derived_person_matches(mention, existing_people)
            )
            historical_alias_matches = (
                []
                if matches or derived_matches
                else derived_mention_matches(
                    mention,
                    [
                        item
                        for item in all_mentions_before
                        if item.resolved_person_id is None
                        and item.resolution_status
                        not in {
                            PersonMentionResolutionStatus.REJECTED,
                            PersonMentionResolutionStatus.SUPPRESSED,
                            PersonMentionResolutionStatus.RETIRED,
                        }
                    ],
                    short_nickname_event_ids=short_nickname_event_ids,
                )
            )
            historical_alias_names = {
                item.normalized_text for item, _ in historical_alias_matches
            }
            local_coreference_group = local_coreference_groups.get(mention.id)
            current = mention
            if automatically_suppressed:
                current = mention.model_copy(
                    update={
                        "resolution_status": PersonMentionResolutionStatus.SUPPRESSED,
                        "suppression_reason": "identity_suppression_continuity",
                        "updated_at": utc_now(),
                    }
                )
            elif is_reviewable_stable_role(mention):
                current = mention.model_copy(
                    update={
                        "resolution_status": PersonMentionResolutionStatus.SUGGESTED_MERGE,
                        "suppression_reason": None,
                        "updated_at": utc_now(),
                    }
                )
                match_methods[mention.id] = "identity_candidate"
                candidate = self._build_identity_candidate(
                    mention=current,
                    kind=PersonIdentityCandidateKind.INSUFFICIENT_INFORMATION,
                    evidence=["用户已确认该家庭角色可以进入身份审核"],
                )
                if candidate:
                    candidates.append(candidate)
                    pending_candidates[candidate.id] = candidate
            elif mention.mention_type in {
                PersonMentionType.SELF,
                PersonMentionType.GROUP,
                PersonMentionType.ROLE,
                PersonMentionType.PRONOUN,
                PersonMentionType.NON_PERSON,
                PersonMentionType.DREAM,
                PersonMentionType.FICTIONAL,
            }:
                current = mention.model_copy(
                    update={
                        "resolution_status": PersonMentionResolutionStatus.SUPPRESSED
                        if mention.mention_type != PersonMentionType.PRONOUN
                        else PersonMentionResolutionStatus.UNRESOLVED,
                        "suppression_reason": mention.suppression_reason
                        or (
                            "pronoun_without_antecedent"
                            if mention.mention_type == PersonMentionType.PRONOUN
                            else "dream_or_fictional_reference"
                            if mention.mention_type in {PersonMentionType.DREAM, PersonMentionType.FICTIONAL}
                            else "role_or_group_reference"
                        ),
                        "updated_at": utc_now(),
                    }
                )
            elif len(matches) == 1:
                target = matches[0]
                direct_match = target.id in {item.id for item in direct_matches}
                if direct_match:
                    match_methods[mention.id] = "direct_exact"
                    current = mention.model_copy(
                        update={
                            "resolution_status": PersonMentionResolutionStatus.AUTO_LINKED,
                            "resolved_person_id": target.id,
                            "updated_at": utc_now(),
                        }
                    )
                else:
                    match_methods[mention.id] = "identity_candidate"
                    current = mention.model_copy(
                        update={
                            "resolution_status": PersonMentionResolutionStatus.SUGGESTED_MERGE,
                            "updated_at": utc_now(),
                        }
                    )
                    candidate = self._build_identity_candidate(
                        mention=current,
                        kind=PersonIdentityCandidateKind.EXACT_ALIAS,
                        supporting_mentions=local_coreference_group,
                        suggested_person_id=target.id,
                        possible_person_ids=[target.id],
                        evidence=[f"与已确认人物“{target.canonical_name or target.aliases[0]}”的 canonical/alias 精确匹配"],
                    )
                    if candidate:
                        candidates.append(candidate)
                        pending_candidates[candidate.id] = candidate
            elif len(matches) > 1:
                current = mention.model_copy(update={"resolution_status": PersonMentionResolutionStatus.SUGGESTED_MERGE, "updated_at": utc_now()})
                match_methods[mention.id] = "identity_candidate"
                candidate = self._build_identity_candidate(
                    mention=current,
                    kind=PersonIdentityCandidateKind.AMBIGUOUS,
                    supporting_mentions=local_coreference_group,
                    possible_person_ids=[item.id for item in matches],
                    evidence=[f"同一称呼匹配到 {len(matches)} 个已确认人物"],
                    conflicts=["存在多个活跃人物候选"],
                )
                if candidate:
                    candidates.append(candidate)
                    pending_candidates[candidate.id] = candidate
            elif len(derived_matches) == 1:
                target, reasons = derived_matches[0]
                current = mention.model_copy(
                    update={
                        "resolution_status": PersonMentionResolutionStatus.SUGGESTED_MERGE,
                        "updated_at": utc_now(),
                    }
                )
                match_methods[mention.id] = "identity_candidate"
                candidate = self._build_identity_candidate(
                    mention=current,
                    kind=PersonIdentityCandidateKind.LIKELY_SAME,
                    supporting_mentions=local_coreference_group,
                    suggested_person_id=target.id,
                    possible_person_ids=[target.id],
                    evidence=[
                        f"“{mention.mention_text}”与已确认人物“{target.canonical_name or target.aliases[0]}”存在候选别名关系：{'、'.join(reasons)}"
                    ],
                )
                if candidate:
                    candidates.append(candidate)
                    pending_candidates[candidate.id] = candidate
            elif len(derived_matches) > 1:
                current = mention.model_copy(
                    update={
                        "resolution_status": PersonMentionResolutionStatus.SUGGESTED_MERGE,
                        "updated_at": utc_now(),
                    }
                )
                match_methods[mention.id] = "identity_candidate"
                candidate = self._build_identity_candidate(
                    mention=current,
                    kind=PersonIdentityCandidateKind.AMBIGUOUS,
                    supporting_mentions=local_coreference_group,
                    possible_person_ids=[item[0].id for item in derived_matches],
                    evidence=["派生别名形式同时匹配到多个已确认人物"],
                    conflicts=["存在多个派生别名候选，不能自动选择"],
                )
                if candidate:
                    candidates.append(candidate)
                    pending_candidates[candidate.id] = candidate
            elif len(historical_alias_names) == 1:
                supporting_mentions = [
                    *[item for item, _ in historical_alias_matches],
                    mention,
                ]
                supporting_mention_ids = {item.id for item in supporting_mentions}
                prior_candidates = [
                    item
                    for item in existing_candidates_before.values()
                    if item.status
                    in {
                        PersonIdentityCandidateStatus.PENDING,
                        PersonIdentityCandidateStatus.DEFERRED,
                    }
                    and item.candidate_kind
                    in {
                        PersonIdentityCandidateKind.LIKELY_NEW,
                        PersonIdentityCandidateKind.LIKELY_SAME,
                    }
                    and supporting_mention_ids.intersection(item.mention_ids)
                ]
                reasons = _unique_texts(
                    [
                        reason
                        for _, match_reasons in historical_alias_matches
                        for reason in match_reasons
                    ]
                )
                current = mention.model_copy(
                    update={
                        "resolution_status": PersonMentionResolutionStatus.SUGGESTED_MERGE,
                        "updated_at": utc_now(),
                    }
                )
                match_methods[mention.id] = "identity_candidate"
                if len(prior_candidates) == 1:
                    previous = prior_candidates[0]
                    # ``candidate_key`` is the persisted dedupe identity.  A
                    # pending machine suggestion may gain stronger evidence,
                    # so upgrade its payload in place instead of creating a
                    # second review item with a new key.
                    candidate = previous.model_copy(
                        update={
                            "candidate_kind": PersonIdentityCandidateKind.LIKELY_SAME,
                            "mention_ids": _unique_texts(
                                [
                                    *previous.mention_ids,
                                    *[item.id for item in supporting_mentions],
                                ]
                            ),
                            "source_event_ids": _unique_texts(
                                [
                                    *previous.source_event_ids,
                                    *[item.event_id for item in supporting_mentions],
                                ]
                            ),
                            "evidence": _unique_texts(
                                [
                                    *previous.evidence,
                                    f"“{mention.mention_text}”与“{historical_alias_matches[0][0].mention_text}”存在候选别名关系：{'、'.join(reasons)}",
                                    *[
                                        item.evidence_text or ""
                                        for item in supporting_mentions
                                    ],
                                ]
                            )[:8],
                            "score_components": {
                                **previous.score_components,
                                "derived_alias": 1.0,
                            },
                            "identity_event_version": mention.identity_event_version,
                            "updated_at": utc_now(),
                        }
                    )
                else:
                    candidate = self._build_identity_candidate(
                        mention=current,
                        kind=PersonIdentityCandidateKind.LIKELY_SAME,
                        supporting_mentions=supporting_mentions,
                        evidence=[
                            f"“{mention.mention_text}”与“{historical_alias_matches[0][0].mention_text}”存在候选别名关系：{'、'.join(reasons)}"
                        ],
                    )
                if candidate:
                    candidates.append(candidate)
                    pending_candidates[candidate.id] = candidate
            else:
                occurrence_count = sum(
                    1
                    for item in all_mentions_before
                    if item.normalized_text == mention.normalized_text
                    and item.entity_kind == mention.entity_kind
                ) + 1
                high_impact = event.importance in {ImportanceLevel.IMPACT, ImportanceLevel.MILESTONE, ImportanceLevel.DECISION}
                anonymous_dream_character = (
                    mention.entity_kind == PersonEntityKind.DREAM_CHARACTER
                    and mention.mention_type
                    in {PersonMentionType.SPECIFIC_PERSON, PersonMentionType.UNCERTAIN}
                )
                if mention.mention_type in {
                    PersonMentionType.SPECIFIC_PERSON,
                    PersonMentionType.UNCERTAIN,
                } and (
                    occurrence_count >= 2
                    or high_impact
                    or local_coreference_group
                    or anonymous_dream_character
                ):
                    current = mention.model_copy(update={"resolution_status": PersonMentionResolutionStatus.SUGGESTED_MERGE, "updated_at": utc_now()})
                    match_methods[mention.id] = "identity_candidate"
                    candidate = self._build_identity_candidate(
                        mention=current,
                        kind=(
                            PersonIdentityCandidateKind.INSUFFICIENT_INFORMATION
                            if anonymous_dream_character
                            else PersonIdentityCandidateKind.LIKELY_NEW
                        ),
                        supporting_mentions=local_coreference_group,
                        evidence=[
                            "同一材料中的角色、姓名和代词被安全归为同一对象"
                            if local_coreference_group
                            else "匿名梦境人物只在本次事件范围内进入审核"
                            if anonymous_dream_character
                            else "具体人物称呼在多个事件中出现"
                            if occurrence_count >= 2
                            else "出现在高影响事件中"
                        ],
                    )
                    if candidate:
                        candidates.append(candidate)
                        pending_candidates[candidate.id] = candidate
            if (
                existing_confirmed_person_id
                and current.resolved_person_id != existing_confirmed_person_id
            ):
                retire_participant_edges(
                    existing_confirmed_person_id,
                    reason="identity_event_version_changed",
                )
            pending_mentions[current.id] = current
            saved.append(current)

        # A confirmed exact name is a safe anchor for its already-validated
        # event-local role/pronoun group.  Preserve every raw mention as
        # evidence, but attach the auxiliaries to the same person without
        # turning role or pronoun text into aliases.
        saved_by_id = {item.id: item for item in saved}
        for target_id, group in local_coreference_groups.items():
            target = pending_mentions.get(target_id) or saved_by_id.get(target_id)
            if (
                target is None
                or not target.resolved_person_id
                or target.resolution_status
                not in {
                    PersonMentionResolutionStatus.AUTO_LINKED,
                    PersonMentionResolutionStatus.CONFIRMED_LINK,
                    PersonMentionResolutionStatus.CONFIRMED_NEW,
                }
            ):
                continue
            resolved_person_id = target.resolved_person_id
            if any(
                current.resolved_person_id
                and current.resolved_person_id != resolved_person_id
                and current.resolution_status
                in {
                    PersonMentionResolutionStatus.CONFIRMED_LINK,
                    PersonMentionResolutionStatus.CONFIRMED_NEW,
                }
                for item in group
                if (current := pending_mentions.get(item.id) or saved_by_id.get(item.id))
            ):
                continue
            for item in group:
                current = pending_mentions.get(item.id) or saved_by_id.get(item.id)
                if current is None or current.id == target.id:
                    continue
                if current.resolution_status in {
                    PersonMentionResolutionStatus.CONFIRMED_LINK,
                    PersonMentionResolutionStatus.CONFIRMED_NEW,
                    PersonMentionResolutionStatus.REJECTED,
                }:
                    continue
                if current.suppression_reason in {
                    "identity_suppression_continuity",
                    "user_suppressed_identity_candidate",
                }:
                    continue
                updated_auxiliary = current.model_copy(
                    update={
                        "resolution_status": PersonMentionResolutionStatus.AUTO_LINKED,
                        "resolved_person_id": resolved_person_id,
                        "suppression_reason": None,
                        "updated_at": utc_now(),
                    }
                )
                pending_mentions[updated_auxiliary.id] = updated_auxiliary
                saved_by_id[updated_auxiliary.id] = updated_auxiliary
                match_methods[updated_auxiliary.id] = "local_coreference"
        saved = [saved_by_id.get(item.id, item) for item in saved]

        for old_key, old_mention in existing_for_event.items():
            if old_key in incoming_keys:
                continue
            if old_mention.resolution_status in {
                PersonMentionResolutionStatus.CONFIRMED_LINK,
                PersonMentionResolutionStatus.CONFIRMED_NEW,
            } and old_mention.identity_event_version == identity_version:
                continue
            retired_mention = old_mention.model_copy(
                update={
                    "resolution_status": PersonMentionResolutionStatus.RETIRED,
                    "suppression_reason": (
                        "identity_event_version_changed"
                        if old_mention.identity_event_version != identity_version
                        else "event_mentions_recomputed"
                    ),
                    "identity_event_version": identity_version,
                    "updated_at": utc_now(),
                }
            )
            pending_mentions[retired_mention.id] = retired_mention
            if old_mention.resolved_person_id:
                retire_participant_edges(
                    old_mention.resolved_person_id,
                    reason=(
                        "identity_event_version_changed"
                        if old_mention.identity_event_version != identity_version
                        else "event_mentions_recomputed"
                    ),
                )
            for candidate in self.repository.list_person_identity_candidates(event.user_id):
                if (
                    old_mention.id in candidate.mention_ids
                    and candidate.status == PersonIdentityCandidateStatus.PENDING
                ):
                    retired_candidate = candidate.model_copy(
                        update={
                            "status": PersonIdentityCandidateStatus.REJECTED,
                            "conflicts": _unique_texts(
                                [*candidate.conflicts, "旧版角色解析已被重新归类"]
                            )[:8],
                            "updated_at": utc_now(),
                            "reviewed_at": utc_now(),
                            "reviewed_by": "system",
                            "review_action": "reclassify_legacy_mention",
                            "review_note": "历史人物称呼根据最新本地角色规则重新归类",
                        }
                    )
                    pending_candidates[retired_candidate.id] = retired_candidate
        pending_edges = self._recompute_participant_edges_for_event(
            event,
            mention_overrides=list(pending_mentions.values()),
            candidate_overrides=list(pending_candidates.values()),
            match_methods=match_methods,
            reason="identity_postprocess",
        )
        identity_mention_cas = [
            (mention.id, mention.resolution_status, mention.updated_at)
            for mention in existing_for_event.values()
            if mention.id in pending_mentions
        ]
        identity_candidate_cas = [
            (candidate_id, existing_candidates_before[candidate_id].status)
            for candidate_id in pending_candidates
            if candidate_id in existing_candidates_before
        ]
        committed = self.repository.save_identity_transaction(
            mentions=list(pending_mentions.values()),
            candidates=list(pending_candidates.values()),
            edges=pending_edges,
            identity_candidate_cas=identity_candidate_cas,
            identity_mention_cas=identity_mention_cas,
            identity_job_id=identity_job_id,
            identity_event_id=event.id if identity_job_id else None,
            identity_event_version=expected_identity_event_version,
            identity_job_status=(
                IdentityPostprocessJobStatus.SUCCEEDED if identity_job_id else None
            ),
            operation_guard=operation_guard,
        )
        return {
            "mentions": saved,
            "candidates": candidates,
            "pending_count": self._person_identity_counts(event.user_id)["all"],
            "transaction_committed": committed,
        }

    def process_event_person_mentions(
        self,
        event: EventMemory,
        raw_mentions: Any = None,
        *,
        source: str = "event_extraction",
        operation_guard: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Persist a replayable identity job before executing live writes."""

        prepared = prepare_identity_event(event, raw_mentions)
        persisted = self.repository.get_memory(prepared.id)
        if (
            isinstance(persisted, EventMemory)
            and persisted.updated_at > event.updated_at
            and current_identity_event_version(persisted) != prepared.identity_event_version
        ):
            return self._stale_identity_result(persisted, prepared.identity_event_version)
        if (
            event.person_mentions_payload != prepared.person_mentions_payload
            or event.identity_event_version != prepared.identity_event_version
        ):
            persisted_after_save, saved = self.repository.save_identity_event_input(
                prepared,
                expected_updated_at=event.updated_at,
                expected_identity_event_version=current_identity_event_version(event),
                operation_guard=operation_guard,
            )
            if not saved and current_identity_event_version(persisted_after_save) != prepared.identity_event_version:
                return self._stale_identity_result(
                    persisted_after_save,
                    prepared.identity_event_version,
                )
            prepared = persisted_after_save
        version = prepared.identity_event_version or current_identity_event_version(prepared)
        payload = (
            prepared.person_mentions_payload
            if prepared.person_mentions_payload is not None
            else identity_replay_payload(prepared, raw_mentions)
        )
        snapshot = identity_input_snapshot(prepared, payload)
        if operation_guard is not None:
            self.repository.validate_extraction_operation(
                operation_guard,
            )
        job = self.repository.create_identity_postprocess_job(
            IdentityPostprocessJob(
                user_id=prepared.user_id,
                event_id=prepared.id,
                identity_event_version=version,
                extraction_policy_version=IDENTITY_EXTRACTION_POLICY_VERSION,
                source=source,
                person_mentions_payload=payload,
                identity_input_snapshot=snapshot,
            ),
            operation_guard=operation_guard,
        )
        if job.status == IdentityPostprocessJobStatus.SUCCEEDED:
            return self._identity_result_for_event(prepared, job)
        if job.status == IdentityPostprocessJobStatus.SUPERSEDED:
            return self._identity_result_for_event(prepared, job)
        if job.status == IdentityPostprocessJobStatus.RUNNING:
            return self._identity_result_for_event(prepared, job)

        return self._execute_identity_postprocess_job(
            prepared,
            job,
            source=source,
            force_claim=False,
            operation_guard=operation_guard,
        )

    def _execute_identity_postprocess_job(
        self,
        event: EventMemory,
        job: IdentityPostprocessJob,
        *,
        source: str,
        force_claim: bool,
        operation_guard: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        claim_token = str(uuid4())
        if operation_guard is not None:
            self.repository.validate_extraction_operation(
                operation_guard,
            )
        claimed = self.repository.claim_identity_postprocess_job(
            job.id,
            expected_event_version=job.identity_event_version,
            force=force_claim,
            claim_token=claim_token,
            operation_guard=operation_guard,
        )
        if claimed is None:
            raise ValueError("人物后处理任务不存在")
        if (
            claimed.status != IdentityPostprocessJobStatus.RUNNING
            or claimed.claim_token != claim_token
        ):
            return self._identity_result_for_event(event, claimed)
        job = claimed
        if job.status != IdentityPostprocessJobStatus.RUNNING:
            return self._identity_result_for_event(event, job)
        try:
            result = self._process_event_person_mentions_live(
                event,
                job.person_mentions_payload,
                source=source,
                identity_job_id=job.id,
                expected_identity_event_version=job.identity_event_version,
                operation_guard=operation_guard,
            )
            if not result.get("transaction_committed", True):
                latest = self.repository.get_identity_postprocess_job(job.id) or job
                return self._identity_result_for_event(event, latest)
            latest = self.repository.get_identity_postprocess_job(job.id) or job
            return {**result, "job": _serialize_identity_job(latest)}
        except Exception as exc:
            attempt = max(1, job.attempt_count)
            delay_seconds = min(3600, 2 ** min(attempt, 10))
            failed = self.repository.update_identity_postprocess_job(
                job.id,
                status=IdentityPostprocessJobStatus.FAILED,
                last_error=f"{type(exc).__name__}: {exc}"[:2_000],
                next_retry_at=utc_now() + timedelta(seconds=delay_seconds),
                expected_claim_token=job.claim_token,
                expected_status=IdentityPostprocessJobStatus.RUNNING,
                operation_guard=operation_guard,
            )
            # Preserve the original exception for extraction/manual callers;
            # the durable job is the user-visible retry contract.
            if failed is not None:
                setattr(exc, "identity_postprocess_job_id", failed.id)
            raise

    def _identity_result_for_event(
        self,
        event: EventMemory,
        job: IdentityPostprocessJob,
    ) -> dict[str, Any]:
        mentions = self.repository.list_person_mentions(event.user_id, event_id=event.id)
        candidates = [
            item
            for item in self.repository.list_person_identity_candidates(event.user_id)
            if event.id in item.source_event_ids
        ]
        return {
            "mentions": mentions,
            "candidates": candidates,
            "pending_count": self._person_identity_counts(event.user_id)["all"],
            "job": _serialize_identity_job(job),
        }

    def _stale_identity_result(
        self,
        event: EventMemory,
        stale_version: str,
    ) -> dict[str, Any]:
        """Report a late snapshot without creating or reviving live work."""

        stale_job = next(
            (
                item
                for item in self.repository.list_identity_postprocess_jobs(
                    event.user_id,
                    event_id=event.id,
                    limit=500,
                )
                if item.identity_event_version == stale_version
            ),
            None,
        )
        if stale_job and stale_job.status in {
            IdentityPostprocessJobStatus.PENDING,
            IdentityPostprocessJobStatus.RUNNING,
            IdentityPostprocessJobStatus.FAILED,
        }:
            stale_job = self.repository.update_identity_postprocess_job(
                stale_job.id,
                status=IdentityPostprocessJobStatus.SUPERSEDED,
                last_error="late worker received a stale event snapshot",
                expected_claim_token=stale_job.claim_token,
                expected_status=stale_job.status,
            ) or stale_job
        if stale_job:
            return self._identity_result_for_event(event, stale_job)
        return {
            "mentions": self.repository.list_person_mentions(
                event.user_id,
                event_id=event.id,
            ),
            "candidates": [],
            "pending_count": self._person_identity_counts(event.user_id)["all"],
            "job": None,
            "stale": True,
        }

    def _build_identity_candidate(
        self,
        *,
        mention: PersonMention,
        kind: PersonIdentityCandidateKind,
        supporting_mentions: list[PersonMention] | None = None,
        suggested_person_id: str | None = None,
        possible_person_ids: list[str] | None = None,
        evidence: list[str] | None = None,
        conflicts: list[str] | None = None,
    ) -> PersonIdentityCandidate | None:
        base_candidate_key = "|".join(
            [
                mention.user_id,
                kind.value,
                mention.entity_kind.value,
                mention.normalized_text,
                ",".join(sorted(possible_person_ids or [])),
                (
                    f"event:{mention.event_id}"
                    if mention.entity_kind == PersonEntityKind.DREAM_CHARACTER
                    else ""
                ),
            ]
        )
        legacy_base_candidate_key = "|".join(
            [
                mention.user_id,
                kind.value,
                mention.normalized_text,
                ",".join(sorted(possible_person_ids or [])),
            ]
        )
        all_candidates = self.repository.list_person_identity_candidates(mention.user_id)
        persisted_mentions_by_id = {
            item.id: item
            for item in self.repository.list_person_mentions(mention.user_id)
        }

        def legacy_entity_kind_matches(item: PersonIdentityCandidate) -> bool:
            if item.entity_kind != PersonEntityKind.UNKNOWN:
                return item.entity_kind == mention.entity_kind
            evidence_kinds = {
                stored.entity_kind
                for mention_id in item.mention_ids
                if (stored := persisted_mentions_by_id.get(mention_id)) is not None
                and stored.entity_kind != PersonEntityKind.UNKNOWN
            }
            return evidence_kinds == {mention.entity_kind}

        existing = next(
            (
                item
                for item in all_candidates
                if item.candidate_key == base_candidate_key
            ),
            None,
        )
        if existing is None:
            existing = next(
                (
                    item
                    for item in all_candidates
                    if item.candidate_key == legacy_base_candidate_key
                    and legacy_entity_kind_matches(item)
                    and (
                        mention.entity_kind != PersonEntityKind.DREAM_CHARACTER
                        or set(item.source_event_ids).issubset({mention.event_id})
                    )
                ),
                None,
            )
        # SQLite keys candidates by both ``id`` and ``candidate_key``.  Keep a
        # matched v1 key stable while upgrading the payload in place; trying
        # to rewrite the key with the same id would violate the primary-key
        # constraint.  Future events still find it through the compatibility
        # lookup above, so no duplicate v2 pending item is created.
        candidate_key = existing.candidate_key if existing else base_candidate_key
        if existing and existing.status == PersonIdentityCandidateStatus.ACCEPTED:
            remainder_prefixes = {
                base_candidate_key,
                legacy_base_candidate_key,
                existing.candidate_key,
            }
            pending_remainder = next(
                (
                    item
                    for item in all_candidates
                    if any(
                        item.candidate_key.startswith(f"{prefix}|remaining:")
                        for prefix in remainder_prefixes
                    )
                    and item.status
                    in {
                        PersonIdentityCandidateStatus.PENDING,
                        PersonIdentityCandidateStatus.DEFERRED,
                    }
                ),
                None,
            )
            if pending_remainder is None:
                return None
            candidate_key = pending_remainder.candidate_key
            existing = pending_remainder
        if existing and existing.status in {
            PersonIdentityCandidateStatus.REJECTED,
            PersonIdentityCandidateStatus.SUPPRESSED,
        }:
            if (
                mention.id in existing.mention_ids
                and existing.identity_event_version == mention.identity_event_version
            ):
                return None
            prior_candidate_key = existing.candidate_key
            candidate_key = f"{base_candidate_key}|reopen"
            remainder_prefixes = {
                base_candidate_key,
                legacy_base_candidate_key,
                prior_candidate_key,
            }
            existing = next(
                (
                    item
                    for item in all_candidates
                    if (
                        item.candidate_key == candidate_key
                        or any(
                            item.candidate_key.startswith(f"{prefix}|remaining:")
                            for prefix in remainder_prefixes
                        )
                    )
                    and item.status in {
                        PersonIdentityCandidateStatus.PENDING,
                        PersonIdentityCandidateStatus.DEFERRED,
                    }
                ),
                None,
            )
            if existing is not None:
                candidate_key = existing.candidate_key
        local_mentions = supporting_mentions or [mention]
        mention_ids = _unique_texts([item.id for item in local_mentions])
        event_ids = _unique_texts([item.event_id for item in local_mentions])
        if existing:
            mention_ids = _unique_texts([*existing.mention_ids, *mention_ids])
            event_ids = _unique_texts([*existing.source_event_ids, *event_ids])
        else:
            active_candidate_mention_ids = {
                mention_id
                for item in all_candidates
                if item.status
                in {
                    PersonIdentityCandidateStatus.PENDING,
                    PersonIdentityCandidateStatus.DEFERRED,
                }
                for mention_id in item.mention_ids
            }
            historical_mentions = [
                item
                for item in self.repository.list_person_mentions(mention.user_id)
                if item.id not in set(mention_ids)
                and item.id not in active_candidate_mention_ids
                and item.normalized_text == mention.normalized_text
                and item.entity_kind == mention.entity_kind
                and item.mention_type in {
                    PersonMentionType.SPECIFIC_PERSON,
                    PersonMentionType.UNCERTAIN,
                }
                and item.resolution_status
                in {
                    PersonMentionResolutionStatus.UNRESOLVED,
                    PersonMentionResolutionStatus.SUGGESTED_MERGE,
                    PersonMentionResolutionStatus.AUTO_LINKED,
                }
            ]
            mention_ids = _unique_texts(
                [item.id for item in historical_mentions] + mention_ids
            )
            event_ids = _unique_texts(
                [item.event_id for item in historical_mentions] + event_ids
            )
        return PersonIdentityCandidate(
            id=existing.id if existing else str(uuid4()),
            user_id=mention.user_id,
            candidate_key=candidate_key,
            entity_kind=mention.entity_kind,
            mention_ids=mention_ids,
            candidate_kind=kind,
            suggested_person_id=suggested_person_id,
            possible_person_ids=_unique_texts(possible_person_ids or []),
            evidence=_unique_texts(
                [
                    *(existing.evidence if existing else []),
                    *(evidence or []),
                    *[item.evidence_text or "" for item in local_mentions],
                ]
            )[:8],
            conflicts=_unique_texts([*(existing.conflicts if existing else []), *(conflicts or [])])[:8],
            score_components={"exact_name": 1.0 if kind == PersonIdentityCandidateKind.EXACT_ALIAS else 0.0},
            status=existing.status if existing else PersonIdentityCandidateStatus.PENDING,
            source_event_ids=event_ids,
            identity_event_version=mention.identity_event_version,
            display_name=mention.mention_text,
            role_label_candidates=list(
                dict.fromkeys(
                    label
                    for item in local_mentions
                    for label in item.role_label_candidates
                )
            )[:6],
            created_at=existing.created_at if existing else utc_now(),
            updated_at=utc_now(),
        )

    def _save_participant_edge(
        self,
        event: EventMemory,
        person: PersonMemory,
        *,
        status: EdgeStatus,
        source: str,
        persist: bool = True,
        identity_event_version: str | None = None,
    ) -> Edge:
        edge = Edge(
            user_id=event.user_id,
            source_id=event.id,
            target_id=person.id,
            edge_type=EdgeType.PARTICIPANT,
            status=status,
            confidence=1.0 if status == EdgeStatus.CONFIRMED else 0.92,
            properties={
                "source": source,
                "event_verification_status": event.verification_status.value,
                "identity_event_version": identity_event_version
                or current_identity_event_version(event),
            },
        )
        return self.repository.save_edge(edge) if persist else edge

    def person_network_draft(self, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        selected_ids = _optional_event_ids(payload)
        memories = self.repository.list_memories(user_id)
        events = [
            item
            for item in memories
            if isinstance(item, EventMemory)
            and not _is_source_chunk(item)
            and item.status in {EventStatus.ACTIVE, EventStatus.REVISED}
            and (not selected_ids or item.id in selected_ids)
        ]
        existing_people = [
            item
            for item in memories
            if isinstance(item, PersonMemory)
        ]
        person_index = _person_index(existing_people)
        participant_edges = [
            edge
            for edge in self.repository.list_edges(user_id, include_rejected=True)
            if edge.edge_type == EdgeType.PARTICIPANT
        ]
        people_by_name: dict[str, dict[str, Any]] = {}
        for event in events:
            for name in _unique_texts(_string_list(event.fact.who)):
                canonical_name = _clean_person_name(name)
                normalized = _normalize_person_name(canonical_name)
                if not canonical_name or not normalized:
                    continue
                indexed = person_index.get(normalized, [])
                active_matches = [
                    item
                    for item in indexed
                    if item.status == PersonStatus.ACTIVE
                    and item.verification_status
                    in {
                        VerificationStatus.USER_CONFIRMED,
                        VerificationStatus.USER_CORRECTED,
                    }
                ]
                if not active_matches and any(item.status == PersonStatus.IGNORED for item in indexed):
                    continue
                handled_targets = {
                    edge.target_id
                    for edge in participant_edges
                    if edge.source_id == event.id
                    and edge.status
                    in {EdgeStatus.CONFIRMED, EdgeStatus.PROPOSED, EdgeStatus.REJECTED}
                }
                if active_matches and all(item.id in handled_targets for item in active_matches):
                    continue
                draft_kind = "ambiguous" if len(active_matches) > 1 else "incremental" if active_matches else "new"
                suggested = active_matches[0].id if len(active_matches) == 1 else None
                draft = people_by_name.setdefault(
                    normalized,
                    {
                        "draft_id": f"person-draft-{len(people_by_name) + 1}",
                        "canonical_name": canonical_name,
                        "aliases": [],
                        "relationship_type": RelationshipType.OTHER.value,
                        "merge_target_id": suggested,
                        "suggested_person_id": suggested,

                        "possible_person_ids": [item.id for item in active_matches],
                        "draft_kind": draft_kind,
                        "candidate_event_ids": [],
                        "event_ids": [],
                    },
                )
                if active_matches and all(not _person_has_name(item, canonical_name) for item in active_matches):
                    draft["aliases"] = _unique_person_names([*(draft["aliases"] or []), canonical_name])
                draft["candidate_event_ids"].append(event.id)
                draft["event_ids"].append(event.id)
        people = []
        for draft in people_by_name.values():
            draft["event_ids"] = _unique_texts(draft["event_ids"])
            draft["candidate_event_ids"] = _unique_texts(draft["candidate_event_ids"])
            people.append(draft)
        return {
            "people": people,
            "events": [_person_event_summary(item) for item in events],
            "existing_people": [
                _serialize(item)
                for item in self.repository.list_memories(user_id, MemoryType.PERSON)
                if isinstance(item, PersonMemory)
                and item.status
                not in {PersonStatus.IGNORED, PersonStatus.MERGED, PersonStatus.ARCHIVED}
            ],
        }

    def organize_person_network(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Attach unambiguous event mentions and return only relationships needing review."""

        user_id = _required_text(payload, "user_id", 100)
        draft = self.person_network_draft(payload)
        automatic = [
            item
            for item in draft["people"]
            if item.get("draft_kind") == "incremental" and item.get("suggested_person_id")
        ]
        linked_count = 0
        if automatic:
            result = self.commit_person_network(
                {
                    "user_id": user_id,
                    "people": [
                        {
                            **item,
                            "action": "link",
                            "target_person_id": item["suggested_person_id"],
                            "accepted_event_ids": item.get("event_ids", []),
                            "rejected_event_ids": [],
                        }
                        for item in automatic
                    ],
                }
            )
            linked_count = sum(
                1
                for edge in result["edges"]
                if edge.get("edge_type") == EdgeType.PARTICIPANT.value
                and edge.get("status") == EdgeStatus.CONFIRMED.value
            )
            draft = self.person_network_draft(payload)
        active_people = [
            item
            for item in self.repository.list_memories(user_id, MemoryType.PERSON)
            if isinstance(item, PersonMemory) and item.status == PersonStatus.ACTIVE
        ]
        suggested_merges = _suggested_person_merges(active_people)
        pending_count = len(draft["people"])
        return {
            **draft,
            "auto_linked_count": linked_count,
            "normalized_event_name_count": 0,
            "merged_people_count": 0,
            "suggested_merges": suggested_merges,
            "message": (
                f"未自动合并人物；自动挂载 {linked_count} 条事件；"
                f"另有 {pending_count} 个人物需要确认"
                if pending_count
                else f"未自动合并人物；自动挂载 {linked_count} 条事件，没有待确认人物"
            ),
        }

    def unlink_person_event(
        self,
        person_id: str,
        event_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        person = self.repository.get_memory(person_id)
        event = self.repository.get_memory(event_id)
        if not isinstance(person, PersonMemory) or person.user_id != user_id:
            raise ValueError("人物不存在")
        if not isinstance(event, EventMemory) or event.user_id != user_id:
            raise ValueError("事件不存在")
        edge = next(
            (
                item
                for item in self.repository.list_edges(user_id, include_rejected=True)
                if item.edge_type == EdgeType.PARTICIPANT
                and item.source_id == event_id
                and item.target_id == person_id
                and item.status == EdgeStatus.CONFIRMED
            ),
            None,
        )
        if edge is None:
            raise ValueError("这个事件当前没有挂载到该人物")
        saved = edge.model_copy(
            update={
                "status": EdgeStatus.REJECTED,
                "properties": {
                    **edge.properties,
                    "source": "manual_person_event_unlink",
                    "reason": "user_unlinked",
                },
                "updated_at": utc_now(),
            }
        )
        self.repository.save_identity_transaction(edges=[saved])
        return {"edge": _serialize(saved), "message": "已取消事件挂载"}

    def commit_person_network(self, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        raw_people = payload.get("people")
        if not isinstance(raw_people, list):
            raise ValueError("people 必须是数组")
        saved_people: list[PersonMemory] = []
        saved_edges: list[Edge] = []
        pending_memories: dict[str, PersonMemory] = {}
        pending_edges: list[Edge] = []
        existing_edges = self.repository.list_edges(user_id, include_rejected=True)

        for raw in raw_people[:50]:
            if not isinstance(raw, dict):
                continue
            canonical_name = _clean_person_name(_optional_text(raw.get("canonical_name"), 120))
            aliases = _unique_person_names(_string_list(raw.get("aliases")))[:20]
            if not canonical_name and not aliases:
                continue
            relationship_type = _relationship_type(raw.get("relationship_type"))
            action = str(raw.get("action") or "").strip()
            legacy_target_id = _optional_text(raw.get("merge_target_id"), 120)
            target_person_id = _optional_text(raw.get("target_person_id"), 120) or legacy_target_id
            if not action:
                action = "dismiss_person" if bool(raw.get("ignored")) else "link" if target_person_id else "create"
            accepted_event_ids = _valid_active_event_ids(
                self.repository,
                user_id,
                raw.get("accepted_event_ids", raw.get("event_ids")),
            )
            rejected_event_ids = _valid_active_event_ids(
                self.repository,
                user_id,
                raw.get("rejected_event_ids"),
            )

            if action == "dismiss_person":
                if target_person_id:
                    raise ValueError("已有或增量人物不能用新人物忽略动作")
                ignored = PersonMemory(
                    user_id=user_id,
                    canonical_name=canonical_name,
                    card_state=PersonCardState.ABSENT,
                    aliases=aliases,
                    relationship_type=relationship_type,
                    status=PersonStatus.IGNORED,
                    origin=MemoryOrigin.EXPLICIT_USER,
                    verification_status=VerificationStatus.USER_CONFIRMED,
                )
                pending_memories[ignored.id] = ignored
                saved_people.append(ignored)
                continue

            if action == "reject_links":
                if not target_person_id:
                    raise ValueError("拒绝人物增量关联时必须指定目标人物")
                target = pending_memories.get(target_person_id) or self.repository.get_memory(target_person_id)
                if not isinstance(target, PersonMemory) or target.user_id != user_id:
                    raise ValueError("人物关联目标不存在")
                for event_id in _unique_texts([*accepted_event_ids, *rejected_event_ids]):
                    rejected_edge = Edge(
                        user_id=user_id,
                        source_id=event_id,
                        target_id=target.id,
                        edge_type=EdgeType.PARTICIPANT,
                        status=EdgeStatus.REJECTED,
                        confidence=1.0,
                        properties={
                            "source": "manual_person_network_commit",
                            "reason": "user_rejected_incremental",
                            "candidate_name": canonical_name,
                        },
                    )
                    pending_edges.append(rejected_edge)
                    saved_edges.append(rejected_edge)
                continue

            if action not in {"create", "link"}:
                raise ValueError("不支持的人物草稿动作")

            if action == "link":
                if not target_person_id:
                    raise ValueError("关联人物时必须选择目标人物")
                target = pending_memories.get(target_person_id) or self.repository.get_memory(target_person_id)
                if not isinstance(target, PersonMemory) or target.user_id != user_id:
                    raise ValueError("合并目标人物不存在")
                incoming_names = _unique_texts(
                    [*aliases, *([canonical_name] if canonical_name else [])]
                )
                new_names = [name for name in incoming_names if not _person_has_name(target, name)]
                merged_aliases = _unique_texts([*(target.aliases or []), *new_names])[:40]
                saved_target = target.model_copy(
                    update={
                        "aliases": merged_aliases,
                        "relationship_type": relationship_type
                        if target.relationship_type == RelationshipType.OTHER
                        else target.relationship_type,
                        "updated_at": utc_now(),
                    }
                )
                pending_memories[saved_target.id] = saved_target
                saved_people.append(saved_target)
                if new_names:
                    alias_node = PersonMemory(
                        user_id=user_id,
                        canonical_name=canonical_name,
                        card_state=PersonCardState.ABSENT,
                        aliases=aliases,
                        relationship_type=relationship_type,
                        status=PersonStatus.MERGED,
                        surviving_person_id=saved_target.id,
                        origin=MemoryOrigin.EXPLICIT_USER,
                        verification_status=VerificationStatus.USER_CONFIRMED,
                    )
                    pending_memories[alias_node.id] = alias_node
                    saved_people.append(alias_node)
                    same_person_edge = Edge(
                        user_id=user_id,
                        source_id=alias_node.id,
                        target_id=saved_target.id,
                        edge_type=EdgeType.SAME_PERSON_AS,
                        status=EdgeStatus.CONFIRMED,
                        confidence=1.0,
                        properties={"source": "manual_person_network_merge"},
                    )
                    pending_edges.append(same_person_edge)
                    saved_edges.append(same_person_edge)
                person_for_events = saved_target
            else:
                person_for_events = PersonMemory(
                    user_id=user_id,
                    canonical_name=canonical_name,
                    card_state=PersonCardState.ABSENT,
                    aliases=aliases,
                    relationship_type=relationship_type,
                    origin=MemoryOrigin.EXPLICIT_USER,
                    verification_status=VerificationStatus.USER_CONFIRMED,
                )
                pending_memories[person_for_events.id] = person_for_events
                saved_people.append(person_for_events)

            for event_id in accepted_event_ids:
                if _participant_exists([*existing_edges, *pending_edges], event_id, person_for_events.id):
                    continue
                event_node = self.repository.get_memory(event_id)
                event_status = (
                    EdgeStatus.CONFIRMED
                    if isinstance(event_node, EventMemory) and _event_gate_open(event_node)
                    else EdgeStatus.PROPOSED
                )
                confirmed_edge = Edge(
                    user_id=user_id,
                    source_id=event_id,
                    target_id=person_for_events.id,
                    edge_type=EdgeType.PARTICIPANT,
                    status=event_status,
                    confidence=1.0 if event_status == EdgeStatus.CONFIRMED else 0.92,
                    properties={"source": "manual_person_network_commit"},
                )
                pending_edges.append(confirmed_edge)
                saved_edges.append(confirmed_edge)
            for event_id in rejected_event_ids:
                rejected_edge = Edge(
                    user_id=user_id,
                    source_id=event_id,
                    target_id=person_for_events.id,
                    edge_type=EdgeType.PARTICIPANT,
                    status=EdgeStatus.REJECTED,
                    confidence=1.0,
                    properties={
                        "source": "manual_person_network_commit",
                        "reason": "user_rejected_incremental",
                    },
                )
                pending_edges.append(rejected_edge)
                saved_edges.append(rejected_edge)

        self.repository.save_identity_transaction(
            memories=list(pending_memories.values()),
            edges=pending_edges,
        )
        return {
            "people": [_serialize(item) for item in saved_people],
            "edges": [_serialize(item) for item in saved_edges],
            "message": f"已保存 {len(saved_people)} 个人物节点，{len(saved_edges)} 条人物关系",
        }


    def save_person_card(self, person_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return save_person_card_command(self.repository, person_id, payload)

    def update_person(self, person_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return update_person_v1(
            self.repository,
            person_id,
            payload,
            store_id=str(payload.get("store_id") or self.repository.store_version_id),
        )

    def ignore_person(self, person_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        person = self.repository.get_memory(person_id)
        if not isinstance(person, PersonMemory) or person.user_id != user_id:
            raise DomainNotFoundError("人物不存在")
        saved = person.model_copy(
            update={
                "status": PersonStatus.IGNORED,
                "verification_status": VerificationStatus.USER_CORRECTED,
                "updated_at": utc_now(),
            }
        )
        self.repository.save_identity_transaction(memories=[saved])
        return {"person": _serialize(saved), "message": "已标记为不重要"}

    def person_insight_draft(self, person_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        person = self.repository.get_memory(person_id)
        if not isinstance(person, PersonMemory) or person.user_id != user_id:
            raise DomainNotFoundError("人物不存在")
        events = _events_for_person(self.repository, user_id, person.id)
        if not events:
            return {
                "draft": _person_insight_fallback(person, []),
                "events": [],
                "mode": "local",
                "message": "这个人物还没有关联事件，已生成空白草稿",
            }
        model_config = self.model_config_loader()
        outbound_policy = None
        outbound_summary = None
        evidence_events = events
        person_context = project_person_context(person)
        if bool(getattr(model_config, "connected", False)):
            if self._outbound_gateway is None:
                raise ApiValidationError(
                    "人物关系理解已阻断：未提供外部模型隐私策略",
                    code="outbound_gateway_required",
                )
            outbound_policy_profile = self._outbound_gateway.policy_profile(
                user_id,
                model_config=model_config,
            )
            outbound_policy = outbound_policy_profile.public_dict()
            model_events = [
                event
                for event in events
                if _person_insight_event_is_model_eligible(event)
            ]
            evidence_events = model_events
            if model_events and person_context is not None:
                try:
                    result, prepared = self._outbound_gateway.send_chat(
                        user_id,
                        _person_insight_messages(person, model_events),
                        sensitivity=_max_sensitivity(
                            person.sensitivity,
                            *(event.sensitivity for event in model_events),
                        ),
                        purpose="person_insight_draft",
                        source_ids=[event.id for event in model_events],
                        known_names=person_context.known_names,
                        model_config=model_config,
                        policy_profile=outbound_policy_profile,
                    )
                except OutboundPolicyError as exc:
                    raise ApiValidationError(str(exc), code=exc.code) from exc
                draft = _person_insight_payload(result)
                outbound_summary = prepared.summary(status="completed")
                mode = "model"
            else:
                draft = _person_insight_fallback(person, [])
                mode = "local"
                outbound_summary = {
                    **outbound_policy,
                    "purpose": "person_insight_draft",
                    "source_count": len(events),
                    "status": "blocked",
                    "processing_mode": "local",
                    "blocked_reasons": [
                        "人物身份或生命周期不具备 AI 资格"
                        if person_context is None
                        else "没有具备 AI 资格的事件可供外发"
                    ],
                    "error_code": "policy_blocked",
                    "details_available": True,
                }
        else:
            draft = _person_insight_fallback(person, events)
            mode = "local"
            if self._outbound_gateway is not None:
                outbound_policy_profile = self._outbound_gateway.policy_profile(
                    user_id,
                    model_config=model_config,
                )
                outbound_policy = outbound_policy_profile.public_dict()
                outbound_summary = {
                    **outbound_policy,
                    "purpose": "person_insight_draft",
                    "source_count": len(events),
                    "status": "local",
                    "processing_mode": "local",
                    "blocked_reasons": outbound_policy_profile.blocked_reasons(),
                    "details_available": True,
                }
        preview_only = payload.get("preview_only") is True
        candidate = None
        claim_text = _optional_text(draft.get("impact_notes"), 1200)
        if not preview_only and claim_text and len(evidence_events) >= 2:
            candidate_key = _profile_candidate_key(
                ProfileSection.RELATIONSHIP_DYNAMICS,
                "person_specific_effect",
                claim_text,
            )
            candidate = next(
                (
                    item
                    for item in self.repository.list_memories(user_id, MemoryType.DIALOGUE_INSIGHT)
                    if isinstance(item, DialogueInsight)
                    and item.payload_kind == InsightPayloadKind.USER_PROFILE_FIELD
                    and item.status in {DialogueInsightStatus.PENDING, DialogueInsightStatus.EDITING}
                    and item.metadata.get("candidate_key") == candidate_key
                    and not profile_candidate_evidence_is_stale(item, self.repository)
                ),
                None,
            )
            if candidate is None:
                evidence_ids = [event.id for event in evidence_events]
                confidence = 0.65
                if any(
                    event.verification_status == VerificationStatus.UNREVIEWED
                    for event in evidence_events
                ):
                    confidence *= 0.75
                candidate = DialogueInsight(
                    user_id=user_id,
                    payload_kind=InsightPayloadKind.USER_PROFILE_FIELD,
                    content=claim_text,
                    source_event_ids=evidence_ids,
                    sensitivity=_max_sensitivity(
                        *(event.sensitivity for event in evidence_events)
                    ),
                    metadata={
                        "promotion_target": PromotionTarget.USER_PROFILE_FIELD.value,
                        "profile_candidate_origin": "person_insight",
                        "person_id": person.id,
                        "candidate_key": candidate_key,
                        "section": ProfileSection.RELATIONSHIP_DYNAMICS.value,
                        "field": "person_specific_effect",
                        "claim": claim_text,
                        "evidence_event_ids": evidence_ids,
                        "profile_evidence_versions": {
                            event.id: profile_candidate_event_version(
                                event,
                                repository=self.repository,
                            )
                            for event in evidence_events
                        },
                        "confidence": round(confidence, 4),
                        "applicability_scope": [person.canonical_name],
                        "non_applicability_scope": [],
                        "person_effects": [
                            {
                                "person_id": person.id,
                                "effect": "person_specific_context",
                                "note": claim_text,
                            }
                        ],
                    },
                )
                evidence_edges: list[Edge] = []
                for event_id in evidence_ids:
                    evidence_edges.append(
                        Edge(
                            user_id=user_id,
                            source_id=candidate.id,
                            target_id=event_id,
                            edge_type=EdgeType.DERIVED_FROM,
                            status=EdgeStatus.CONFIRMED,
                            properties={"source": "person_insight_draft"},
                        )
                    )
                self.repository.save_identity_transaction(
                    memories=[candidate],
                    edges=evidence_edges,
                )
        return {
            "draft": draft,
            "events": [_person_event_summary(item) for item in events],
            "candidate": _serialize(candidate) if candidate else None,
            "mode": mode,
            "provider": getattr(model_config, "provider", "local"),
            "model": getattr(model_config, "model", ""),
            "outbound_policy": outbound_policy,
            "outbound_summary": outbound_summary,
            "message": (
                "关系理解草稿已生成，请检查后保存人物卡"
                if preview_only and claim_text
                else "当前没有足够的关系线索可生成影响说明"
                if preview_only
                else "已生成一条关系理解，请在需要你判断中确认"
                if candidate
                else "至少需要 2 条关联事件，才能形成关系动力候选"
            ),
        }

def _identity_candidate_metrics(
    candidate: PersonIdentityCandidate,
    mention_map: dict[str, PersonMention],
    event_by_id: dict[str, EventMemory],
) -> dict[str, Any]:
    event_ids = _unique_texts(
        [
            *candidate.source_event_ids,
            *[
                mention_map[mention_id].event_id
                for mention_id in candidate.mention_ids
                if mention_id in mention_map
            ],
        ]
    )
    active_event_ids = [
        event_id
        for event_id in event_ids
        if event_id in event_by_id and _is_active_event_id(event_by_id[event_id], candidate.user_id)
    ]
    inactive_event_ids = [event_id for event_id in event_ids if event_id not in active_event_ids]
    related_times = [
        mention_map[mention_id].created_at
        for mention_id in candidate.mention_ids
        if mention_id in mention_map
    ]
    first_related_at = min(related_times).isoformat() if related_times else ""
    return {
        "event_ids": event_ids,
        "active_event_ids": active_event_ids,
        "inactive_event_ids": inactive_event_ids,
        "distinct_event_count": len(active_event_ids),
        "active_event_count": len(active_event_ids),
        "inactive_event_count": len(inactive_event_ids),
        "first_related_at": first_related_at,
    }


def _identity_candidate_sort_key(
    candidate: PersonIdentityCandidate,
    metrics: dict[str, Any],
) -> tuple[int, str, str]:
    if candidate.status == PersonIdentityCandidateStatus.DEFERRED:
        return (1, candidate.updated_at.isoformat(), candidate.id)
    return (
        -int(metrics.get("distinct_event_count") or 0),
        str(metrics.get("first_related_at") or "9999-12-31T23:59:59+00:00"),
        candidate.id,
    )


def _identity_review_generation(
    candidates: list[PersonIdentityCandidate],
    metrics: dict[str, dict[str, Any]],
) -> str:
    payload = [
        {
            "id": candidate.id,
            "status": candidate.status.value,
            "updated_at": candidate.updated_at.isoformat(),
            "mention_ids": sorted(candidate.mention_ids),
            "source_event_ids": sorted(candidate.source_event_ids),
            "distinct_event_count": metrics[candidate.id]["distinct_event_count"],
            "inactive_event_count": metrics[candidate.id]["inactive_event_count"],
        }
        for candidate in candidates
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:32]


def _encode_identity_cursor(
    generation: str,
    sort_key: tuple[int, str, str],
) -> str:
    payload = json.dumps(
        {
            "generation": generation,
            "sort_key": list(sort_key),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_identity_cursor(value: str | None) -> dict[str, Any] | None:
    if not value:
        return None
    try:
        padded = value + "=" * (-len(value) % 4)
        decoded = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, TypeError, UnicodeDecodeError):
        return None
    return decoded if isinstance(decoded, dict) else None


def _identity_cursor_sort_key(value: dict[str, Any]) -> tuple[int, str, str]:
    raw = value.get("sort_key")
    if not isinstance(raw, list) or len(raw) != 3:
        return (0, "", "")
    try:
        return (int(raw[0]), str(raw[1]), str(raw[2]))
    except (TypeError, ValueError):
        return (0, "", "")


def _selected_identity_mention_ids(
    candidate: PersonIdentityCandidate,
    payload: dict[str, Any],
) -> set[str]:
    raw = payload.get("selected_mention_ids")
    if raw is None:
        return set(candidate.mention_ids)
    selected = set(_unique_texts(_string_list(raw)))
    unknown = selected - set(candidate.mention_ids)
    if unknown:
        raise ValueError("选中的人物提及不属于当前候选")
    return selected


def _expand_atomic_local_coreference_selection(
    selected_ids: set[str],
    mentions: list[PersonMention],
) -> set[str]:
    """Keep a safe event-local coreference group atomic during review.

    Role and pronoun rows are evidence for the named target, not independent
    identity candidates.  A reviewer selecting any member of a safe group is
    therefore selecting that entire event-local group.
    """

    expanded = set(selected_ids)
    event_mentions: dict[str, list[PersonMention]] = {}
    for mention in mentions:
        event_mentions.setdefault(mention.event_id, []).append(mention)
    for local_mentions in event_mentions.values():
        for group in safe_local_coreference_groups(local_mentions).values():
            group_ids = {item.id for item in group}
            if expanded.intersection(group_ids):
                expanded.update(group_ids)
    return expanded


def _remaining_identity_candidate(
    candidate: PersonIdentityCandidate,
    mentions: list[PersonMention],
) -> PersonIdentityCandidate:
    mention_ids = [item.id for item in mentions]
    event_ids = _unique_texts([item.event_id for item in mentions])
    suffix = hashlib.sha256(
        ",".join(sorted(mention_ids)).encode("utf-8")
    ).hexdigest()[:16]
    now = utc_now()
    return candidate.model_copy(
        update={
            "id": str(uuid4()),
            "candidate_key": f"{candidate.candidate_key}|remaining:{suffix}",
            "mention_ids": mention_ids,
            "source_event_ids": event_ids,
            "status": PersonIdentityCandidateStatus.PENDING,
            "created_at": now,
            "updated_at": now,
            "reviewed_at": None,
            "reviewed_by": None,
            "review_action": None,
            "review_note": None,
        }
    )


def _matches_identity_suppression(
    mention: PersonMention,
    suppressions: list[PersonIdentitySuppression],
) -> bool:
    if not mention.normalized_text or not mention.context_signature or not mention.identity_event_version:
        return False
    for suppression in suppressions:
        if not suppression.active:
            continue
        if suppression.normalized_text != mention.normalized_text:
            continue
        if mention.event_id not in suppression.source_event_ids:
            continue
        if suppression.context_signature != mention.context_signature:
            continue
        if suppression.identity_event_version != mention.identity_event_version:
            continue
        return True
    return False


def _string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [_truncate(str(item), 80) for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [_truncate(value, 80)]
    return []

def _optional_text(value: Any, maximum: int) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return _truncate(text, maximum) if text else None

def _optional_int_in_range(value: Any, *, minimum: int, maximum: int) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return max(minimum, min(maximum, number))

def _datetime_sort_key(value: datetime | None) -> datetime:
    if value is None:
        return datetime.min
    if value.tzinfo is not None and value.utcoffset() is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value

def _optional_event_ids(payload: dict[str, Any]) -> set[str]:
    raw_ids = payload.get("event_ids")
    if not isinstance(raw_ids, list):
        return set()
    return {
        value
        for value in (str(item).strip() for item in raw_ids[:100])
        if value and len(value) <= 100
    }

def _is_source_chunk(node: Any) -> bool:
    return (
        isinstance(node, EventMemory)
        and bool(node.raw_ref)
        and re.search(r"#chunk-\d+$", node.raw_ref or "") is not None
    )

def _is_active_event_id(node: Any, user_id: str) -> bool:
    return (
        isinstance(node, EventMemory)
        and node.user_id == user_id
        and not _is_source_chunk(node)
        and node.status in {EventStatus.ACTIVE, EventStatus.REVISED}
    )

def _clean_person_name(value: Any) -> str | None:
    """Remove role notes such as ``小王（咨询师）`` before person matching."""

    text = str(value or "").strip()
    # Parenthetical role notes are useful in source prose but should not create a
    # second person node. Repeat so adjacent annotations are also removed.
    previous = None
    while text != previous:
        previous = text
        text = re.sub(r"[（(][^（）()]*[）)]", "", text)
    text = re.sub(r"\s+", " ", text).strip(" 、,，;；")
    return _truncate(text, 120) if text else None

def _normalize_person_name(value: Any) -> str:
    return re.sub(r"\s+", "", (_clean_person_name(value) or "").lower())

def _relationship_type(value: Any) -> RelationshipType:
    try:
        return RelationshipType(str(value or "").strip())
    except ValueError:
        return RelationshipType.OTHER

def _emotional_tones(value: Any) -> list[EmotionalTone]:
    raw_values = value if isinstance(value, list) else [value]
    tones: list[EmotionalTone] = []
    for item in raw_values[:8]:
        try:
            tone = EmotionalTone(str(item or "").strip())
        except ValueError:
            continue
        if tone not in tones:
            tones.append(tone)
    return tones[:5]

def _person_names(person: PersonMemory) -> list[str]:
    return _unique_person_names([
        *([person.canonical_name] if person.canonical_name else []),
        *(person.aliases or []),
    ])

def _person_has_name(person: PersonMemory, name: str) -> bool:
    normalized = _normalize_person_name(name)
    return normalized in {
        _normalize_person_name(value)
        for value in _person_names(person)
    }

def _person_index(people: list[PersonMemory]) -> dict[str, list[PersonMemory]]:
    index: dict[str, list[PersonMemory]] = {}
    for person in people:
        for name in _person_names(person):
            normalized = _normalize_person_name(name)
            if normalized and person not in index.setdefault(normalized, []):
                index[normalized].append(person)
    return index

def _overlapping_person_groups(people: list[PersonMemory]) -> list[list[PersonMemory]]:
    """Group people when any canonical name or alias overlaps, including chains."""

    groups: list[dict[str, Any]] = []
    for person in people:
        names = {
            _normalize_person_name(name)
            for name in _person_names(person)
            if _normalize_person_name(name)
        }
        if not names:
            continue
        overlaps = [group for group in groups if group["names"] & names]
        if not overlaps:
            groups.append({"people": [person], "names": set(names)})
            continue
        primary = overlaps[0]
        primary["people"].append(person)
        primary["names"].update(names)
        for duplicate_group in overlaps[1:]:
            primary["people"].extend(duplicate_group["people"])
            primary["names"].update(duplicate_group["names"])
            groups.remove(duplicate_group)
    return [group["people"] for group in groups]


def _suggested_person_merges(people: list[PersonMemory]) -> list[dict[str, Any]]:
    suggestions: list[dict[str, Any]] = []
    for group in _overlapping_person_groups(people):
        if len(group) < 2:
            continue
        normalized_names: dict[str, list[PersonMemory]] = {}
        for person in group:
            for name in _person_names(person):
                normalized = _normalize_person_name(name)
                if normalized:
                    normalized_names.setdefault(normalized, []).append(person)
        overlapping_names = sorted(
            {
                normalized
                for normalized, matched_people in normalized_names.items()
                if len({item.id for item in matched_people}) > 1
            }
        )
        suggestions.append(
            {
                "suggestion_id": "suggested-merge:" + ":".join(sorted(item.id for item in group)),
                "candidate_kind": "suggested_merge",
                "person_ids": [item.id for item in group],
                "overlapping_names": overlapping_names,
                "people": [_serialize(item) for item in group],
                "history_preserved": True,
                "message": "这些人物存在名称重叠，请由用户确认是否合并",
            }
        )
    return suggestions


def _unique_person_names(values: list[Any]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        cleaned = _clean_person_name(value)
        normalized = _normalize_person_name(cleaned)
        if not cleaned or not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(cleaned)
    return result


def _identity_alias_names(
    mentions: list[PersonMention],
    *,
    excluded_names: list[str | None],
) -> list[str]:
    """Return only concrete, reviewable names suitable for long-term aliases."""

    excluded = {
        _normalize_person_name(value)
        for value in excluded_names
        if value
    }
    return _unique_person_names(
        [
            mention.mention_text
            for mention in mentions
            if is_identity_candidate_eligible(mention)
            and _normalize_person_name(mention.mention_text) not in excluded
        ]
    )


def _identity_names_after_confirmation(
    existing: list[IdentityName],
    *,
    canonical_name: str | None,
    mentions: list[PersonMention],
) -> list[IdentityName]:
    """Promote only user-confirmed concrete names to deterministic aliases."""

    by_name = {
        _normalize_person_name(item.value): item
        for item in existing
        if _normalize_person_name(item.value)
    }
    canonical_key = _normalize_person_name(canonical_name)
    if canonical_name and canonical_key not in by_name:
        by_name[canonical_key] = IdentityName(
            value=canonical_name,
            source=IdentityNameSource.CANONICAL,
            trust=IdentityNameTrust.CONFIRMED,
        )
    for mention in mentions:
        if not is_identity_candidate_eligible(mention):
            continue
        key = _normalize_person_name(mention.mention_text)
        if not key or key == canonical_key:
            continue
        previous = by_name.get(key)
        by_name[key] = IdentityName(
            value=mention.mention_text,
            source=IdentityNameSource.CONFIRMED_ALIAS,
            trust=IdentityNameTrust.CONFIRMED,
            mention_ids=_unique_texts(
                [*(previous.mention_ids if previous else []), mention.id]
            ),
        )
    return list(by_name.values())


def _normalize_and_merge_people(repository: SQLiteMemoryStore, user_id: str) -> dict[str, int]:
    """Plan non-destructive name normalization and person merges as one command."""

    normalized_event_name_count = 0
    pending_memories: dict[str, Any] = {}
    pending_edges: list[Edge] = []
    for item in repository.list_memories(user_id, MemoryType.EVENT):
        if not isinstance(item, EventMemory) or _is_source_chunk(item):
            continue
        cleaned_names = _unique_person_names(_string_list(item.fact.who))
        if cleaned_names == item.fact.who:
            continue
        normalized_event_name_count += sum(
            1 for before, after in zip(item.fact.who, cleaned_names) if before != after
        ) or 1
        pending_memories[item.id] = item.model_copy(
            update={
                "fact": item.fact.model_copy(update={"who": cleaned_names}),
                "updated_at": utc_now(),
            }
        )

    raw_active_people = [
        item
        for item in repository.list_memories(user_id, MemoryType.PERSON)
        if isinstance(item, PersonMemory) and item.status == PersonStatus.ACTIVE
    ]
    active_people: list[PersonMemory] = []
    for person in raw_active_people:
        canonical_name = _clean_person_name(person.canonical_name)
        aliases = _unique_person_names(person.aliases)
        if canonical_name:
            aliases = [
                name
                for name in aliases
                if _normalize_person_name(name) != _normalize_person_name(canonical_name)
            ]
        normalized_person = person
        if canonical_name != person.canonical_name or aliases != person.aliases:
            normalized_person = person.model_copy(
                update={
                    "canonical_name": canonical_name,
                    "aliases": aliases[:40],
                    "updated_at": utc_now(),
                }
            )
            pending_memories[person.id] = normalized_person
        active_people.append(normalized_person)

    groups = _overlapping_person_groups(active_people)
    merged_people_count = 0
    all_edges = repository.list_edges(user_id, include_rejected=True)
    for duplicates in groups:
        if len(duplicates) < 2:
            continue
        ordered = sorted(
            duplicates,
            key=lambda person: (_datetime_sort_key(person.created_at), person.id),
        )
        primary = ordered[0]
        primary_name = _clean_person_name(primary.canonical_name) or _person_names(primary)[0]
        names = _unique_person_names(
            [
                *(_person_names(primary)),
                *(name for duplicate in ordered[1:] for name in _person_names(duplicate)),
            ]
        )
        saved_primary = primary.model_copy(
            update={
                "canonical_name": primary_name,
                "aliases": [
                    name
                    for name in names
                    if _normalize_person_name(name) != _normalize_person_name(primary_name)
                ][:40],
                "updated_at": utc_now(),
            }
        )
        pending_memories[saved_primary.id] = saved_primary

        for duplicate in ordered[1:]:
            merged_people_count += 1
            pending_memories[duplicate.id] = duplicate.model_copy(
                update={
                    "canonical_name": _clean_person_name(duplicate.canonical_name),
                    "aliases": _unique_person_names(duplicate.aliases)[:40],
                    "status": PersonStatus.MERGED,
                    "surviving_person_id": saved_primary.id,
                    "updated_at": utc_now(),
                }
            )
            if not any(
                edge.edge_type == EdgeType.SAME_PERSON_AS
                and edge.source_id == duplicate.id
                and edge.target_id == saved_primary.id
                for edge in all_edges
            ):
                same_person_edge = Edge(
                    user_id=user_id,
                    source_id=duplicate.id,
                    target_id=saved_primary.id,
                    edge_type=EdgeType.SAME_PERSON_AS,
                    status=EdgeStatus.CONFIRMED,
                    confidence=1.0,
                    properties={
                        "source": "automatic_person_name_merge",
                        "merge_source": "automatic_person_name_merge",
                        "merged_from_person_id": duplicate.id,
                        "merged_into_person_id": saved_primary.id,
                    },
                )
                pending_edges.append(same_person_edge)
                all_edges.append(same_person_edge)

            for edge in list(all_edges):
                if edge.edge_type != EdgeType.PARTICIPANT or edge.target_id != duplicate.id:
                    continue
                primary_edge = next(
                    (
                        candidate
                        for candidate in all_edges
                        if candidate.id != edge.id
                        and candidate.edge_type == EdgeType.PARTICIPANT
                        and candidate.source_id == edge.source_id
                        and candidate.target_id == saved_primary.id
                    ),
                    None,
                )
                if primary_edge and primary_edge.status in {
                    EdgeStatus.REJECTED,
                    EdgeStatus.RETIRED,
                }:
                    # A prior rejection/retirement is an explicit terminal
                    # decision for this event→person relation.  Merging a
                    # duplicate identity must not resurrect it as proposed.
                    retired_edge = edge.model_copy(
                        update={
                            "status": EdgeStatus.REJECTED,
                            "properties": {
                                **edge.properties,
                                "source": "automatic_person_name_merge",
                                "merged_from_person_id": duplicate.id,
                                "merged_into_person_id": saved_primary.id,
                            },
                            "updated_at": utc_now(),
                        }
                    )
                    pending_edges.append(retired_edge)
                    all_edges = [
                        retired_edge if candidate.id == edge.id else candidate
                        for candidate in all_edges
                    ]
                    continue
                if (
                    primary_edge
                    and primary_edge.status in {EdgeStatus.PROPOSED, EdgeStatus.CONFIRMED}
                    and edge.status in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}
                ):
                    # Do not let a terminal duplicate overwrite a surviving
                    # active/proposed relation whose evidence remains live.
                    retired_edge = edge.model_copy(
                        update={
                            "status": EdgeStatus.REJECTED,
                            "properties": {
                                **edge.properties,
                                "source": "automatic_person_name_merge",
                                "merged_from_person_id": duplicate.id,
                                "merged_into_person_id": saved_primary.id,
                            },
                            "updated_at": utc_now(),
                        }
                    )
                    pending_edges.append(retired_edge)
                    all_edges = [
                        retired_edge if candidate.id == edge.id else candidate
                        for candidate in all_edges
                    ]
                    continue
                existing_primary_edge = (
                    primary_edge
                    if primary_edge and primary_edge.status == EdgeStatus.CONFIRMED
                    else None
                )
                if existing_primary_edge:
                    retired_edge = edge.model_copy(
                        update={
                            "status": EdgeStatus.REJECTED,
                            "properties": {
                                **edge.properties,
                                "source": "automatic_person_name_merge",
                                "merged_into_person_id": saved_primary.id,
                            },
                            "updated_at": utc_now(),
                        }
                    )
                    pending_edges.append(retired_edge)
                    all_edges = [
                        retired_edge if candidate.id == edge.id else candidate
                        for candidate in all_edges
                    ]
                    continue

                # Edge IDs are immutable primary keys. Retain the old edge as
                # an audit record and create a new edge for the surviving person.
                retired_edge = edge.model_copy(
                    update={
                        "status": EdgeStatus.REJECTED,
                        "properties": {
                            **edge.properties,
                            "source": "automatic_person_name_merge",
                            "merged_from_person_id": duplicate.id,
                            "merged_into_person_id": saved_primary.id,
                        },
                        "updated_at": utc_now(),
                    }
                )
                # A merge changes the endpoint, not the underlying event or
                # identity evidence.  Preserve proposed/terminal status so a
                # name collision can never promote an unreviewed relation.
                survivor_status = edge.status
                event_node = repository.get_memory(edge.source_id)
                if (
                    survivor_status == EdgeStatus.CONFIRMED
                    and isinstance(event_node, EventMemory)
                    and not _event_gate_open(event_node)
                ):
                    survivor_status = EdgeStatus.PROPOSED
                saved_edge = Edge(
                    user_id=user_id,
                    source_id=edge.source_id,
                    target_id=saved_primary.id,
                    edge_type=EdgeType.PARTICIPANT,
                    status=survivor_status,
                    confidence=edge.confidence,
                    properties={
                        **edge.properties,
                        "source": "automatic_person_name_merge",
                        "merged_from_person_id": duplicate.id,
                        "merged_into_person_id": saved_primary.id,
                    },
                )
                pending_edges.extend([retired_edge, saved_edge])
                all_edges = [
                    retired_edge if candidate.id == edge.id else candidate
                    for candidate in all_edges
                ]
                all_edges.append(saved_edge)

    repository.save_identity_transaction(
        memories=list(pending_memories.values()),
        edges=pending_edges,
    )
    return {
        "normalized_event_name_count": normalized_event_name_count,
        "merged_people_count": merged_people_count,
    }


def _valid_active_event_ids(
    repository: SQLiteMemoryStore,
    user_id: str,
    value: Any,
) -> list[str]:
    return [
        event_id
        for event_id in _unique_texts(_string_list(value))[:100]
        if _is_active_event_id(repository.get_memory(event_id), user_id)
    ]

def _participant_exists(edges: list[Edge], event_id: str, person_id: str) -> bool:
    return any(
        edge.edge_type == EdgeType.PARTICIPANT
        and edge.status in {EdgeStatus.CONFIRMED, EdgeStatus.PROPOSED}
        and edge.source_id == event_id
        and edge.target_id == person_id
        for edge in edges
    )


def _event_gate_open(event: EventMemory) -> bool:
    """Return whether an event is allowed to confirm a participant edge."""

    return event.status in {EventStatus.ACTIVE, EventStatus.REVISED} and (
        event.verification_status
        in {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}
        # Legacy active events predate the event-review queue.  They retain
        # the historical accepted semantics; modern extracted/unreviewed
        # events must still wait for event review.
        or event.origin == MemoryOrigin.LEGACY
    )


def _participant_evidence_id(
    mention_id: str,
    candidate_ids: list[str],
    identity_event_version: str,
    *,
    resolution_status: str = "",
    match_method: str = "",
) -> str:
    payload = json.dumps(
        {
            "mention_id": mention_id,
            "candidate_ids": sorted(candidate_ids),
            "identity_event_version": identity_event_version,
            "resolution_status": resolution_status,
            "match_method": match_method,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "participant-evidence:" + hashlib.sha256(payload).hexdigest()

def _events_for_person(repository: SQLiteMemoryStore, user_id: str, person_id: str) -> list[EventMemory]:
    events: list[EventMemory] = []
    seen: set[str] = set()
    for edge in repository.list_edges(user_id):
        if (
            edge.edge_type != EdgeType.PARTICIPANT
            or edge.status != EdgeStatus.CONFIRMED
            or edge.target_id != person_id
        ):
            continue
        event = repository.get_memory(edge.source_id)
        if not _is_active_event_id(event, user_id) or event.id in seen:
            continue
        if repository.event_source_currency(user_id, event.id) != "current":
            continue
        seen.add(event.id)
        events.append(event)
    return sorted(events, key=_event_timeline_sort_key, reverse=True)

def _person_insight_messages(person: PersonMemory, events: list[EventMemory]) -> list[dict[str, str]]:
    person_context = project_person_context(person)
    if person_context is None:
        raise ValueError("人物当前不具备 AI 使用资格")
    event_payload = [
        {
            "title": event.title,
            "summary": event.summary,
            "occurred_at": event.occurred_at.isoformat() if event.occurred_at else None,
            "who": event.fact.who,
            "context": event.fact.context,
            "emotion_basic": event.emotion_basic,
            "thoughts": event.thoughts,
            "behavior": event.behavior,
            "meaning": event.meaning,
        }
        for event in events[:12]
    ]
    person_payload = person_context.model_dump(mode="json")
    return [
        {
            "role": "system",
            "content": (
                "你是一个本地个人成长记忆整理助手。只基于给定事件整理人物关系洞察，"
                "不要诊断，不要推断人物本质，不要输出证据文本。必须返回 JSON 对象。"
            ),
        },
        {
            "role": "user",
            "content": (
                "请为这个人物生成可由用户确认的人物洞察草稿。"
                "输出字段：emotional_tones(list，值限定为 intimate, ambivalent, admiring, "
                "authority_fear, safe, tense, distant, other), influence_domains(list[string]), "
                "impact_notes(string)。\n"
                f"person={json.dumps(person_payload, ensure_ascii=False)}\n"
                f"events={json.dumps(event_payload, ensure_ascii=False)}"
            ),
        },
    ]

def _person_insight_payload(value: dict[str, Any]) -> dict[str, Any]:
    raw = value.get("draft") if isinstance(value.get("draft"), dict) else value
    return {
        "emotional_tones": [item.value for item in _emotional_tones(raw.get("emotional_tones"))],
        "influence_domains": _unique_texts(_string_list(raw.get("influence_domains")))[:12],
        "impact_notes": _optional_text(raw.get("impact_notes"), 1200) or "",
    }


def _person_insight_event_is_model_eligible(event: EventMemory) -> bool:
    return (
        event.sensitivity != SensitivityLevel.TRAUMA
        and event.verification_status
        in {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}
        and is_recallable_event(event)
    )

def _person_insight_fallback(person: PersonMemory, events: list[EventMemory]) -> dict[str, Any]:
    domains: list[str] = []
    joined = " ".join(
        " ".join(
            str(item or "")
            for item in [event.summary, event.fact.context, event.thoughts, event.behavior, event.meaning]
        )
        for event in events[:8]
    )
    domain_keywords = {
        "self_worth": ["价值", "羞耻", "不够好", "认可", "喜欢"],
        "attachment": ["关系", "亲密", "抛弃", "离开", "陪伴", "照顾"],
        "career": ["工作", "实习", "职业", "汇报", "领导"],
        "values": ["价值观", "意义", "选择", "边界", "自由"],
        "body": ["身体", "睡眠", "肠胃", "疼", "累"],
    }
    for domain, keywords in domain_keywords.items():
        if any(keyword in joined for keyword in keywords):
            domains.append(domain)
    event_count = len(events)
    impact = (
        f"这个人物关联了 {event_count} 条事件。可根据这些事件补充 Ta 对你的情绪、关系或自我理解产生了什么影响。"
        if event_count
        else "这个人物暂时没有关联事件，可先补充关联事件后再整理影响。"
    )
    return {
        "emotional_tones": [tone.value for tone in person.emotional_tones],
        "influence_domains": _unique_texts([*person.influence_domains, *domains])[:12],
        "impact_notes": person.impact_notes or impact,
    }

def _profile_candidate_key(section: ProfileSection | str, field_name: str, claim: str) -> str:
    section_value = section.value if isinstance(section, ProfileSection) else str(section)
    normalized = re.sub(r"\s+", "", claim).lower()
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return f"{section_value}:{field_name.strip().lower()}:{digest}"

def _person_event_summary(event: EventMemory) -> dict[str, Any]:
    return {
        "id": event.id,
        "title": event.title or "未命名事件",
        "summary": event.summary,
        "who": event.fact.who,
        "occurred_at": event.occurred_at.isoformat() if event.occurred_at else None,
    }


def _person_management_payload(person: PersonMemory) -> dict[str, Any]:
    return {**_serialize(person), "revision": entity_revision(person)}


def _person_management_summary(person: PersonMemory) -> dict[str, Any]:
    return {
        "id": person.id,
        "canonical_name": person.canonical_name,
        "aliases": list(person.aliases),
        "relationship_type": (
            person.relationship_type.value if person.relationship_type else None
        ),
        "card_state": person.card_state.value,
        "status": person.status.value,
        "revision": entity_revision(person),
    }


def _mention_management_payload(mention: PersonMention) -> dict[str, Any]:
    return {
        **mention.model_dump(mode="json"),
        "revision": entity_revision(mention),
    }


def _person_management_event(event: EventMemory) -> dict[str, Any]:
    return {
        **_person_event_summary(event),
        "revision": entity_revision(event),
        "identity_event_version": current_identity_event_version(event),
    }


def _person_merge_projection_context(
    repository: Any,
    *,
    user_id: str,
    merged_person_id: str,
) -> _PersonMergeProjectionContext:
    mentions = repository.list_person_mentions(user_id)
    candidates = repository.list_person_identity_candidates(user_id)
    suppressions = repository.list_person_identity_suppressions(user_id)
    participant_edges = repository.list_edges(
        user_id,
        include_rejected=True,
        edge_type=EdgeType.PARTICIPANT,
    )
    redirected_statuses = {
        PersonIdentityCandidateStatus.PENDING,
        PersonIdentityCandidateStatus.DEFERRED,
        PersonIdentityCandidateStatus.SUPPRESSED,
    }
    return _PersonMergeProjectionContext(
        mentions=mentions,
        candidates=candidates,
        suppressions=suppressions,
        participant_edges=participant_edges,
        moved_mentions=[
            item
            for item in mentions
            if item.resolved_person_id == merged_person_id
            and item.resolution_status
            not in {
                PersonMentionResolutionStatus.REJECTED,
                PersonMentionResolutionStatus.RETIRED,
            }
        ],
        redirected_candidates=[
            item
            for item in candidates
            if item.status in redirected_statuses
            and (
                item.suggested_person_id == merged_person_id
                or merged_person_id in item.possible_person_ids
            )
        ],
        redirected_suppressions=[
            item
            for item in suppressions
            if item.active and item.suggested_person_id == merged_person_id
        ],
    )


def _person_has_card(person: PersonMemory) -> bool:
    return person.card_state != PersonCardState.ABSENT


def _default_merge_card(
    left: dict[str, Any] | None,
    right: dict[str, Any] | None,
    *,
    survivor_side: str,
) -> tuple[dict[str, Any] | None, str]:
    if left is None and right is None:
        return None, "none"
    if left is None:
        return dict(right or {}), "right"
    if right is None:
        return dict(left), "left"

    survivor = left if survivor_side == "left" else right
    combined = dict(survivor)
    for field in ("aliases", "role_tags", "custom_tags", *CARD_UNDERSTANDING_FIELDS):
        combined[field] = _stable_merge_values(left.get(field), right.get(field))
    return combined, "combined"


def _merge_card_field_source(
    field: str,
    *,
    left_has_card: bool,
    right_has_card: bool,
    survivor_side: str,
) -> str:
    if not left_has_card and not right_has_card:
        return "none"
    if left_has_card and not right_has_card:
        return "left"
    if right_has_card and not left_has_card:
        return "right"
    if field in ("aliases", "role_tags", "custom_tags", *CARD_UNDERSTANDING_FIELDS):
        return "combined"
    return survivor_side


def _stable_merge_values(left: Any, right: Any) -> list[Any]:
    result: list[Any] = []
    seen: set[str] = set()
    for item in [*(left or []), *(right or [])]:
        key = json.dumps(item, ensure_ascii=False, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _merge_event_ids(
    person_id: str,
    mentions: list[PersonMention],
    participant_edges: list[Edge],
) -> set[str]:
    terminal = {
        PersonMentionResolutionStatus.REJECTED,
        PersonMentionResolutionStatus.RETIRED,
    }
    event_ids = {
        item.event_id
        for item in mentions
        if item.resolved_person_id == person_id and item.resolution_status not in terminal
    }
    event_ids.update(
        item.source_id
        for item in participant_edges
        if item.target_id == person_id
        and item.status not in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}
    )
    return event_ids


def _person_understanding_count(person: PersonMemory) -> int:
    return (
        len(person.emotional_tone_items)
        + len(person.influence_domain_items)
        + len(person.profile_effect_items)
    )


def _required_nonnegative_int(payload: dict[str, Any], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ApiValidationError(
            f"{key} 必须是非负整数",
            field=key,
            code="invalid_value",
        )
    return value


def _merged_person_identity_names(
    survivor: PersonMemory,
    merged: PersonMemory,
    *,
    card: dict[str, Any] | None,
) -> list[IdentityName]:
    result: list[IdentityName] = []
    positions: dict[str, int] = {}

    def add(item: IdentityName) -> None:
        key = item.value.strip().casefold()
        if not key:
            return
        existing_index = positions.get(key)
        if existing_index is not None:
            existing = result[existing_index]
            result[existing_index] = existing.model_copy(
                update={
                    "mention_ids": _unique_texts(
                        [*existing.mention_ids, *item.mention_ids]
                    )
                }
            )
            return
        positions[key] = len(result)
        result.append(item)

    desired_canonical = str(card.get("canonical_name") or "").strip() if card else None
    desired_aliases = set(card.get("aliases") or []) if card else set()
    for item in survivor.identity_names:
        updated = item
        if card is not None:
            if item.source == IdentityNameSource.CANONICAL and item.value != desired_canonical:
                updated = item.model_copy(
                    update={"source": IdentityNameSource.FORMER_CONFIRMED_CANONICAL}
                )
            elif (
                item.source == IdentityNameSource.CONFIRMED_ALIAS
                and item.value not in desired_aliases
            ):
                updated = item.model_copy(
                    update={"source": IdentityNameSource.FORMER_CONFIRMED_ALIAS}
                )
        add(updated)
    if card is not None and desired_canonical:
        add(
            IdentityName(
                value=desired_canonical,
                source=IdentityNameSource.CANONICAL,
                trust=IdentityNameTrust.CONFIRMED,
            )
        )
        for alias in card.get("aliases") or []:
            add(
                IdentityName(
                    value=alias,
                    source=IdentityNameSource.CONFIRMED_ALIAS,
                    trust=IdentityNameTrust.CONFIRMED,
                )
            )
    elif survivor.canonical_name and not result:
        add(
            IdentityName(
                value=survivor.canonical_name,
                source=IdentityNameSource.CANONICAL,
                trust=IdentityNameTrust.CONFIRMED,
            )
        )

    merged_names = [
        item for item in merged.identity_names if item.trust == IdentityNameTrust.CONFIRMED
    ]
    known_merged_values = {item.value.strip().casefold() for item in merged_names}
    if merged.canonical_name and merged.canonical_name.strip().casefold() not in known_merged_values:
        merged_names.append(
            IdentityName(
                value=merged.canonical_name,
                source=IdentityNameSource.CANONICAL,
                trust=IdentityNameTrust.CONFIRMED,
            )
        )
    known_merged_values = {item.value.strip().casefold() for item in merged_names}
    for alias in merged.aliases:
        if alias.strip().casefold() not in known_merged_values:
            merged_names.append(
                IdentityName(
                    value=alias,
                    source=IdentityNameSource.CONFIRMED_ALIAS,
                    trust=IdentityNameTrust.CONFIRMED,
                )
            )
            known_merged_values.add(alias.strip().casefold())
    for item in merged_names:
        source = item.source
        if source in {
            IdentityNameSource.CANONICAL,
            IdentityNameSource.LEGACY_CANONICAL,
        }:
            source = IdentityNameSource.FORMER_IDENTITY_CANONICAL
        elif source in {
            IdentityNameSource.CONFIRMED_ALIAS,
            IdentityNameSource.LEGACY_ALIAS,
        }:
            source = IdentityNameSource.FORMER_CONFIRMED_ALIAS
        add(item.model_copy(update={"source": source}))
    return result


def _unique_edges(edges: list[Edge]) -> list[Edge]:
    by_id: dict[str, Edge] = {}
    for edge in edges:
        by_id[edge.id] = edge
    return list(by_id.values())

def _is_person_edge_visible_to_user(edge: Edge) -> bool:
    """Hide new proposed identity links while keeping legacy confirmed data visible.

    Older databases contain participant edges created before edge provenance was
    recorded.  Those edges are preserved when they have no identity-pipeline
    source marker; all new proposed identity edges remain review-only.
    """

    if edge.status == EdgeStatus.CONFIRMED:
        return True
    if edge.edge_type == EdgeType.PARTICIPANT and not (edge.properties or {}).get("source"):
        return True
    return False

def _max_sensitivity(*values: SensitivityLevel) -> SensitivityLevel:
    order = {
        SensitivityLevel.NORMAL: 0,
        SensitivityLevel.SENSITIVE: 1,
        SensitivityLevel.TRAUMA: 2,
    }
    return max(values, key=lambda item: order.get(item, 0))

def _event_timeline_sort_key(event: EventMemory) -> datetime:
    if event.occurred_at is not None and event.occurred_at_status == "valid":
        return _datetime_sort_key(event.occurred_at)
    return _datetime_sort_key(event.created_at)

def _truncate(value: str, maximum: int) -> str:
    return value.strip()[:maximum]

def _unique_texts(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def _serialize_identity_job(job: IdentityPostprocessJob) -> dict[str, Any]:
    payload = job.model_dump(mode="json")
    payload["idempotency_key"] = job.idempotency_key
    payload["raw_person_mentions"] = payload.get("person_mentions_payload", [])
    return payload
