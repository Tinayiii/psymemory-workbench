"""Profile and self-understanding application workflow.

This module owns profile policy, evidence thresholds, candidate serialization,
and the promotion of confirmed profile claims.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import uuid4

from .application_contracts import (
    ApiValidationError,
    promotion_outcome_for as _promotion_outcome_for,
    required_text as _required_text,
    serialize_confirmation as _serialize_confirmation,
    serialize_review_record as _serialize_review_record,
    serialize_node as _serialize,
)
from .domain_commands import DomainCommandError, entity_revision
from .eligibility import EligibilityPurpose, evaluate
from .enums import (
    DialogueInsightStatus,
    EdgeStatus,
    EdgeType,
    EventStatus,
    InsightDecision,
    InsightReviewAction,
    InsightPayloadKind,
    MemoryOrigin,
    MemoryType,
    PersonStatus,
    ProfileClaimStatus,
    ProfileSection,
    PromotionTarget,
    SensitivityLevel,
    VerificationStatus,
)
from .graph_workflow import _event_similarity_score
from .embeddings import EmbeddingIndex, embedding_status
from .models import (
    AnswerMemory,
    DialogueInsight,
    Edge,
    EventMemory,
    PatternBeliefMemory,
    PersonMemory,
    PersonProfileEffect,
    ProfileClaim,
    ProfileClaimRevision,
    ResourceMemory,
    UserDynamicsProfile,
    utc_now,
)
from .local_database import InsightConfirmation
from .outbound_gateway import (
    OutboundGateway,
    OutboundPolicyError,
    assert_outbound_policy_snapshot,
)
from .person_context import project_person_context
from .promotion import canonical_review_content
from .profile_sources import (
    confirmed_profile_source,
    profile_source_edges,
    validate_profile_sources,
)
from .source_archive import is_source_chunk as _is_source_chunk

PROFILE_ANALYSIS_VERSION = "hybrid-v2"
PROFILE_REVIEW_MIN_NORMALIZED_CONFIDENCE = 0.50
MAX_PROFILE_NEW_REVIEW_CANDIDATES_PER_RUN = 2
# Local fallback evidence is normalized by the 0.75 unreviewed-event weight.
# This base value preserves its existing exact-three-event review behavior at
# the conservative normalized threshold without exempting fallback candidates.
PROFILE_FALLBACK_BASE_CONFIDENCE = 0.6667
MAX_PROFILE_NEW_EVENTS_PER_RUN = 8
MAX_PROFILE_CANDIDATE_EVENTS = 18
MAX_PROFILE_NEIGHBORS_PER_SEED = 5
MODEL_ELIGIBLE_VERIFICATION_STATUSES = {
    VerificationStatus.USER_CONFIRMED,
    VerificationStatus.USER_CORRECTED,
}


class ProfileEvidenceStaleError(DomainCommandError):
    """A profile candidate no longer matches the evidence used to create it."""

    def __init__(self, changed_event_ids: list[str]) -> None:
        super().__init__(
            "画像候选的来源已经变化，请重新生成后再判断",
            error_code="profile_evidence_stale",
            details={"changed_event_ids": changed_event_ids},
        )


@dataclass(frozen=True)
class ProfileCandidateEvidenceState:
    source_changed: bool
    changed_event_ids: tuple[str, ...]


class ProfileWorkflow:
    """Deep module for evolving, evidence-backed user understanding."""

    def __init__(
        self,
        repository: Any,
        embedding_service: Any,
        *,
        model_config_loader: Callable[[], Any],
        chat_completion: Callable[..., dict[str, Any]],
        outbound_gateway: OutboundGateway | None = None,
    ) -> None:
        self.repository = repository
        self.embedding_service = embedding_service
        self._model_config_loader = model_config_loader
        self._chat_completion = chat_completion
        self._outbound_gateway = outbound_gateway or OutboundGateway(
            repository,
            chat_completion=chat_completion,
            model_config_loader=model_config_loader,
        )

    def profile(self, user_id: str) -> dict[str, Any]:
        profile = self._profile_for_user(user_id)
        outbound_policy = self._outbound_gateway.policy_profile(
            user_id,
            model_config=self._model_config_loader(),
        )
        pending = [
            item
            for item in self.repository.list_memories(user_id, MemoryType.DIALOGUE_INSIGHT)
            if isinstance(item, DialogueInsight)
            and item.payload_kind == InsightPayloadKind.USER_PROFILE_FIELD
            and item.status in {DialogueInsightStatus.PENDING, DialogueInsightStatus.EDITING}
        ]
        events = [
            item
            for item in self.repository.list_memories(user_id, MemoryType.EVENT)
            if _profile_event_is_eligible(item, user_id, repository=self.repository)
        ]
        analysis_versions = profile.analysis_event_versions if profile else {}
        changed_events = [
            event
            for event in events
            if analysis_versions.get(event.id) != _profile_event_version(event)
        ]
        lifecycle_reader = getattr(self.repository, "is_lifecycle_retired", None)

        def user_stopped(claim: ProfileClaim) -> bool:
            return bool(
                callable(lifecycle_reader)
                and lifecycle_reader(user_id, "profile_claim", claim.id)
            )

        sections = {
            section.value: [
                _serialize(claim)
                for claim in (getattr(profile, section.value) if profile else [])
                if claim.status != ProfileClaimStatus.RETIRED and not user_stopped(claim)
            ]
            for section in ProfileSection
        }
        retired_sections = {
            section.value: [
                _serialize(claim)
                for claim in (getattr(profile, section.value) if profile else [])
                if claim.status == ProfileClaimStatus.RETIRED or user_stopped(claim)
            ]
            for section in ProfileSection
        }
        return {
            "profile": _serialize(profile) if profile else None,
            "sections": sections,
            "retired_sections": retired_sections,
            "pending_candidates": [
                project_profile_candidate(item, self.repository) for item in pending
            ],
            "eligible_event_count": len(events),
            "new_event_count": len(changed_events),
            "analyzed_event_count": len(events) - len(changed_events),
            "last_profile_analysis_at": (
                profile.last_profile_analysis_at.isoformat()
                if profile and profile.last_profile_analysis_at
                else None
            ),
            "can_generate": len(events) >= 3 and bool(changed_events),
            "outbound_policy": outbound_policy.public_dict(),
        }

    def profile_draft(
        self,
        payload: dict[str, Any],
        *,
        before_commit: Callable[[Any | None], None] | None = None,
        claim_reconciler: Callable[
            [UserDynamicsProfile | None, list[dict[str, Any]]],
            tuple[UserDynamicsProfile | None, dict[str, Any]],
        ]
        | None = None,
    ) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        selected_ids = _optional_event_ids(payload)
        update_seed_ids = _bounded_internal_ids(payload.get("_update_seed_event_ids"))
        force_update = bool(payload.get("_force_update"))
        requested_sections = _profile_sections(payload.get("sections"))
        model_config = self._model_config_loader()
        external_model = bool(getattr(model_config, "connected", False))
        refresh_embedding_config = getattr(
            self.embedding_service, "refresh_managed_config", None
        )
        embedding_config = (
            refresh_embedding_config()
            if callable(refresh_embedding_config)
            else getattr(self.embedding_service, "config", None)
        )
        embedding_config = embedding_config or model_config
        embedding_operation_id = str(payload.get("embedding_operation_id") or uuid4())
        embedding_policy = self._outbound_gateway.policy_profile(
            user_id,
            model_config=embedding_config,
        ).public_dict()
        assert_outbound_policy_snapshot(
            payload.get("_expected_embedding_policy"),
            embedding_policy,
            label="画像embedding",
        )
        events = [
            item
            for item in self.repository.list_memories(user_id, MemoryType.EVENT)
            if _profile_event_is_eligible(item, user_id, repository=self.repository)
            and (not selected_ids or item.id in selected_ids)
        ]
        if external_model:
            events = [
                event
                for event in events
                if _profile_event_is_model_eligible(
                    event,
                    repository=self.repository,
                )
            ]
        if len(events) < 3:
            raise ValueError("至少需要 3 条有效事件才能整理关于你的理解")

        current = self._profile_for_user(user_id)
        analysis_versions = current.analysis_event_versions if current else {}
        changed_events = [
            event
            for event in events
            if event.id in update_seed_ids
            or event.id in selected_ids
            or (not selected_ids and analysis_versions.get(event.id) != _profile_event_version(event))
        ]
        if force_update and not changed_events:
            changed_events = events[:MAX_PROFILE_NEW_EVENTS_PER_RUN]
        if not changed_events:
            return {
                "candidates": [],
                "created_count": 0,
                "mode": "incremental_noop",
                "message": "没有新增或实质修改的经历需要整理",
                "remaining_event_count": 0,
                "embedding_policy": embedding_policy,
                "embedding_status": "not_needed",
                "embedding_operation_id": embedding_operation_id,
            }
        seed_events = changed_events[:MAX_PROFILE_NEW_EVENTS_PER_RUN]
        if bool(getattr(embedding_config, "connected", False)):
            embedding_index = self.embedding_service.ensure_event_pattern_embeddings(
                user_id=user_id,
                events=events,
                explicit_consent=False,
                operation_id=embedding_operation_id,
            )
        else:
            embedding_index = EmbeddingIndex(
                model=getattr(embedding_config, "model", None),
                enabled=False,
                operation_id=embedding_operation_id,
            )
        embedding_status_value = embedding_status(embedding_index)
        candidate_events, retrieval_summary = profile_candidate_event_pool(
            events,
            seed_events,
            embedding_index,
        )
        candidate_event_ids = {event.id for event in candidate_events}
        pending = [
            item
            for item in self.repository.list_memories(user_id, MemoryType.DIALOGUE_INSIGHT)
            if isinstance(item, DialogueInsight)
            and item.payload_kind == InsightPayloadKind.USER_PROFILE_FIELD
            and item.status in {DialogueInsightStatus.PENDING, DialogueInsightStatus.EDITING}
            and _profile_insight_is_related(item, candidate_event_ids)
        ]
        people = _profile_related_people(self.repository, user_id, candidate_events)
        relevant_person_ids = {person.id for person in people}
        confirmed_insights = [
            item
            for item in self.repository.list_memories(user_id, MemoryType.DIALOGUE_INSIGHT)
            if isinstance(item, DialogueInsight)
            and item.status == DialogueInsightStatus.PROMOTED
            and item.payload_kind != InsightPayloadKind.USER_PROFILE_FIELD
            and _profile_insight_is_related(item, candidate_event_ids)
        ]
        model_profile = current
        model_people = people
        model_confirmed_insights = confirmed_insights
        model_pending = pending
        model_l2_nodes = [
            item
            for memory_type in (
                MemoryType.ANSWER,
                MemoryType.PERSON,
                MemoryType.PATTERN_BELIEF,
                MemoryType.RESOURCE,
            )
            for item in self.repository.list_memories(user_id, memory_type)
            if confirmed_profile_source(
                item,
                user_id,
                self.repository.get_memory,
                self.repository,
            )
            and _profile_source_is_related(
                item,
                candidate_event_ids,
                {person.id for person in people},
            )
        ]
        if external_model:
            model_profile = _profile_model_projection(
                current,
                user_id=user_id,
                candidate_event_ids=candidate_event_ids,
                repository=self.repository,
            )
            model_people = _profile_people_for_model(people, candidate_event_ids)
            model_confirmed_insights = [
                item
                for item in confirmed_insights
                if _profile_insight_is_model_eligible(item, candidate_event_ids)
            ]
            model_pending = []
            model_l2_nodes = [
                item
                for item in model_l2_nodes
                if _profile_source_is_model_eligible(
                    item,
                    candidate_event_ids,
                    repository=self.repository,
                )
            ]
        # Give the model a bounded catalogue of already-confirmed L2 records.
        # A profile source must be an explicit catalogue ID; event co-occurrence
        # alone is never promoted as provenance.
        confirmed_l2_sources = [
            item
            for item in (_profile_l2_source_prompt(node) for node in model_l2_nodes)
            if item
        ][:80]
        outbound_policy = self._outbound_gateway.policy_profile(
            user_id,
            model_config=model_config,
        )
        assert_outbound_policy_snapshot(
            payload.get("_expected_chat_policy"),
            outbound_policy.public_dict(),
            label="画像生成",
        )
        outbound_summary: dict[str, Any] | None = None
        profile_source_ids = []
        if model_profile is not None:
            profile_source_ids.extend(
                [
                    model_profile.id,
                    *[
                        source_id
                        for section in ProfileSection
                        for claim in getattr(model_profile, section.value)
                        for source_id in [
                            *claim.evidence_event_ids,
                            *claim.source_memory_ids,
                        ]
                    ],
                ]
            )
        l2_source_ids = [
            source_id
            for source in confirmed_l2_sources
            for source_id in [source["id"], *source.get("evidence_event_ids", [])]
        ]
        outbound_source_ids = _unique_texts(
            [
                *[event.id for event in candidate_events],
                *[person.id for person in model_people],
                *[insight.id for insight in model_confirmed_insights],
                *profile_source_ids,
                *l2_source_ids,
                *[
                    event_id
                    for insight in model_confirmed_insights
                    for event_id in _profile_related_event_ids(insight)
                ],
            ]
        )
        if bool(getattr(model_config, "connected", False)):
            try:
                result, prepared = self._outbound_gateway.send_chat(
                    user_id,
                    _profile_draft_messages(
                        candidate_events,
                        model_people,
                        model_confirmed_insights,
                        model_profile,
                        model_pending,
                        requested_sections,
                        seed_event_ids=[event.id for event in seed_events],
                        retrieval_summary=retrieval_summary,
                        confirmed_l2_sources=confirmed_l2_sources,
                    ),
                    sensitivity=_max_sensitivity(
                        *[
                            node.sensitivity
                            for node in [
                                *candidate_events,
                                *model_people,
                                *model_confirmed_insights,
                                *model_l2_nodes,
                                *([model_profile] if model_profile else []),
                            ]
                            if getattr(node, "sensitivity", None) is not None
                        ]
                    ),
                    purpose="profile_draft",
                    source_ids=outbound_source_ids,
                    model_config=model_config,
                    policy_profile=outbound_policy,
                )
            except OutboundPolicyError as exc:
                raise ApiValidationError(str(exc), code=exc.code) from exc
            candidates = profile_candidate_payloads(result, candidate_events, requested_sections)
            outbound_summary = prepared.summary(status="completed")
            mode = "model"
        else:
            candidates = _profile_candidate_fallback(candidate_events, requested_sections)
            mode = "local"

        reconciliation_summary: dict[str, Any] = {}
        if claim_reconciler is not None:
            current, reconciliation_summary = claim_reconciler(current, candidates)

        known_keys = {
            _profile_candidate_key(claim.section, claim.field, claim.claim)
            for section in ProfileSection
            for claim in (getattr(current, section.value) if current else [])
            if claim.status != ProfileClaimStatus.RETIRED
            or claim_reconciler is not None
        }
        if claim_reconciler is not None and current is not None:
            known_keys.update(
                _profile_candidate_key(section, claim.field, revision.claim)
                for section in ProfileSection
                for claim in getattr(current, section.value)
                for revision in claim.revision_history
            )
        known_keys.update(
            str(item.metadata.get("candidate_key") or "")
            for item in pending
            if not profile_candidate_evidence_is_stale(item, self.repository)
        )
        created: list[DialogueInsight] = []
        created_edges: list[Edge] = []
        deferred_candidate_keys: set[str] = set()
        review_candidates = sorted(
            candidates,
            key=lambda candidate: (
                float(candidate.get("confidence") or 0.0),
                float(candidate.get("support_weight") or 0.0),
            ),
            reverse=True,
        )
        for candidate in review_candidates:
            normalized_confidence = candidate.get("confidence")
            if (
                not isinstance(normalized_confidence, (int, float))
                or normalized_confidence < PROFILE_REVIEW_MIN_NORMALIZED_CONFIDENCE
            ):
                continue
            key = _profile_candidate_key(
                candidate["section"], candidate["field"], candidate["claim"]
            )
            if key in known_keys:
                continue
            if key in deferred_candidate_keys:
                continue
            if len(created) >= MAX_PROFILE_NEW_REVIEW_CANDIDATES_PER_RUN:
                # Keep the seed events unsealed so a later run can expose the
                # next review-sized page after pending candidates are deduped.
                deferred_candidate_keys.add(key)
                continue
            evidence_version_ids = _profile_candidate_evidence_event_ids(candidate)
            event_by_id = {event.id: event for event in events}
            evidence_versions = {
                event_id: profile_candidate_event_version(
                    event_by_id[event_id],
                    repository=self.repository,
                )
                for event_id in evidence_version_ids
                if event_id in event_by_id
            }
            insight = DialogueInsight(
                user_id=user_id,
                payload_kind=InsightPayloadKind.USER_PROFILE_FIELD,
                content=candidate["claim"],
                source_event_ids=candidate["evidence_event_ids"],
                sensitivity=_max_sensitivity(
                    *(event.sensitivity for event in events if event.id in candidate["evidence_event_ids"])
                ),
                metadata={
                    "promotion_target": PromotionTarget.USER_PROFILE_FIELD.value,
                    "candidate_key": key,
                    "profile_analysis_version": PROFILE_ANALYSIS_VERSION,
                    "analysis_seed_event_ids": [event.id for event in seed_events],
                    "retrieval_summary": retrieval_summary,
                    **candidate,
                    "profile_evidence_versions": evidence_versions,
                },
            )
            for event_id in candidate["evidence_event_ids"]:
                created_edges.append(
                    Edge(
                        user_id=user_id,
                        source_id=insight.id,
                        target_id=event_id,
                        edge_type=EdgeType.DERIVED_FROM,
                        status=EdgeStatus.CONFIRMED,
                        properties={"source": "profile_draft"},
                    )
                )
            created.append(insight)
            known_keys.add(key)
        remaining_review_candidate_count = len(deferred_candidate_keys)
        analysis_recorded = (
            embedding_status_value in {"completed", "not_needed"}
            and remaining_review_candidate_count == 0
        )
        analysis_profile_update: UserDynamicsProfile | None = None
        if analysis_recorded:
            analysis_profile = current or UserDynamicsProfile(
                user_id=user_id,
                origin=MemoryOrigin.SYSTEM_INFERRED,
                verification_status=VerificationStatus.USER_CONFIRMED,
            )
            updated_versions = dict(analysis_profile.analysis_event_versions)
            updated_versions.update({event.id: _profile_event_version(event) for event in seed_events})
            analysis_profile_update = analysis_profile.model_copy(
                update={
                    "analysis_event_versions": updated_versions,
                    "last_profile_analysis_at": utc_now(),
                    "profile_analysis_version": PROFILE_ANALYSIS_VERSION,
                    "updated_at": utc_now(),
                }
            )
        pending_memories: list[Any] = [*created]
        if analysis_profile_update is not None:
            pending_memories.append(analysis_profile_update)
        elif current is not None and reconciliation_summary.get("updated_count"):
            pending_memories.append(current)
        if claim_reconciler is not None and current is not None:
            profile_for_edges = analysis_profile_update or current
            created_edges.extend(
                profile_source_edges(
                    profile_for_edges,
                    self.repository.list_edges(user_id, include_rejected=True),
                    self.repository.get_memory,
                )
            )
        if pending_memories or created_edges:
            self.repository.save_memory_edge_transaction(
                memories=pending_memories,
                edges=created_edges,
                preserve_profile_review_state=claim_reconciler is not None,
                before_write=before_commit,
            )
        processed_event_count = len(seed_events) if analysis_recorded else 0
        remaining_event_count = max(0, len(changed_events) - processed_event_count)
        return {
            "candidates": [_serialize(item) for item in created],
            "created_count": len(created),
            "mode": mode,
            "retrieval_mode": "embedding_hybrid" if embedding_index.vectors else "symbolic_hybrid",
            "processed_event_count": processed_event_count,
            "candidate_event_count": len(candidate_events),
            "remaining_event_count": remaining_event_count,
            "remaining_review_candidate_count": remaining_review_candidate_count,
            "outbound_policy": outbound_policy.public_dict(),
            "outbound_summary": outbound_summary,
            "embedding_policy": embedding_policy,
            "embedding_status": embedding_status_value,
            "embedding_operation_id": embedding_index.operation_id,
            **reconciliation_summary,
            "message": (
                f"整理出 {len(created)} 条需要你判断的理解"
                + (f"，还有 {remaining_event_count} 条新增经历可继续整理" if remaining_event_count else "")
            ),
        }

    def profile_commit(self, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        items = payload.get("items")
        if not isinstance(items, list):
            raise ValueError("items 必须是数组")
        results: list[dict[str, Any]] = []
        for raw in items[:5]:
            if not isinstance(raw, dict):
                continue
            insight_id = _optional_text(raw.get("insight_id"), 120)
            if not insight_id:
                results.append({"ok": False, "error": "缺少 insight_id"})
                continue
            try:
                decision = InsightDecision(raw.get("decision"))
                edited_claim = _optional_text(raw.get("edited_claim"), 1200) or ""
                action = (
                    InsightReviewAction.CORRECT
                    if decision == InsightDecision.YES and edited_claim
                    else (
                        InsightReviewAction.CONFIRM
                        if decision == InsightDecision.YES
                        else InsightReviewAction.REJECT
                    )
                )
                normalized = {
                    "user_id": user_id,
                    "insight_id": insight_id,
                    "action": action.value,
                    "edited_claim": edited_claim,
                    "source_memory_ids": raw.get("source_memory_ids"),
                }
                fingerprint = hashlib.sha256(
                    canonical_review_content(normalized).encode("utf-8")
                ).hexdigest()
                idempotency_key = str(raw.get("idempotency_key") or "").strip()
                if not idempotency_key:
                    idempotency_key = f"profile-review:{fingerprint}"

                def operation(repository: Any, current: DialogueInsight) -> tuple[dict[str, Any], DialogueInsight]:
                    if current.status not in {
                        DialogueInsightStatus.PENDING,
                        DialogueInsightStatus.EDITING,
                    }:
                        raise ValueError("审核冲突：这条洞察已经处理，不能重复审核")
                    if "source_memory_ids" in raw:
                        sources = validate_profile_sources(
                            raw["source_memory_ids"],
                            user_id,
                            repository.get_memory,
                            repository,
                        )
                        current = current.model_copy(update={"metadata": {**current.metadata, "source_memory_ids": sources}})
                    promoted = (
                        self.promote_claim(current, edited_claim, repository=repository)
                        if decision == InsightDecision.YES
                        else {}
                    )
                    updated = current.model_copy(
                        update={
                            "status": (
                                DialogueInsightStatus.PROMOTED
                                if decision == InsightDecision.YES
                                else DialogueInsightStatus.DISCARDED
                            ),
                            "verification_status": (
                                VerificationStatus.USER_CORRECTED
                                if action == InsightReviewAction.CORRECT
                                else (
                                    VerificationStatus.USER_CONFIRMED
                                    if decision == InsightDecision.YES
                                    else VerificationStatus.REJECTED
                                )
                            ),
                            "user_feedback": edited_claim or None,
                            "metadata": {
                                **current.metadata,
                                **(
                                    {"corrected_content": edited_claim}
                                    if action == InsightReviewAction.CORRECT
                                    else {}
                                ),
                                **(
                                    {"promotion_outcome": _promotion_outcome_for(promoted)}
                                    if decision == InsightDecision.YES
                                    else {}
                                ),
                            },
                            "updated_at": utc_now(),
                        }
                    )
                    repository.save_memory(updated)
                    confirmation = repository.save_insight_confirmation(
                        InsightConfirmation(
                            id=str(hashlib.sha256(f"{insight_id}:{idempotency_key}".encode()).hexdigest()),
                            insight_id=current.id,
                            user_id=user_id,
                            decision=decision,
                            feedback_text=edited_claim,
                            insight_snapshot=current.model_dump(mode="json"),
                            created_at=utc_now(),
                        )
                    )
                    return {
                        "insight": _serialize(updated),
                        "confirmation": _serialize_confirmation(confirmation),
                        "promoted": promoted,
                    }, updated

                result, review, _ = self.repository.apply_insight_review_transaction(
                    insight_id=insight_id,
                    user_id=user_id,
                    action=action,
                    idempotency_key=idempotency_key,
                    payload_fingerprint=fingerprint,
                    feedback_text=edited_claim,
                    operation=operation,
                )
                results.append(
                    {
                        "ok": True,
                        "insight_id": insight_id,
                        **result,
                        "review": _serialize_review_record(review),
                    }
                )
            except ProfileEvidenceStaleError:
                raise
            except (KeyError, ValueError) as exc:
                results.append({"ok": False, "insight_id": insight_id, "error": str(exc)})
        return {
            "results": results,
            "succeeded_count": sum(1 for item in results if item.get("ok")),
        }

    def save_manual_profile_claim(self, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        section = ProfileSection(str(payload.get("section") or ""))
        if section != ProfileSection.METACOGNITION_SYSTEM:
            raise ValueError("v0 只支持主动设置元认知偏好")
        field_name = _required_profile_text(payload.get("field"), "画像字段")
        claim_text = _required_text(payload, "claim", 1200)
        profile = self._profile_for_user(user_id, create=True)
        assert profile is not None
        claims = list(getattr(profile, section.value))
        claim = ProfileClaim(
            section=section,
            field=field_name,
            claim=claim_text,
            verification_status=VerificationStatus.USER_CONFIRMED,
            applicability_scope=_unique_texts(_string_list(payload.get("applicability_scope")))[:12],
            source_memory_ids=validate_profile_sources(
                payload.get("source_memory_ids", []),
                user_id,
                self.repository.get_memory,
                self.repository,
            ),
            evidence_event_ids=_unique_texts(_string_list(payload.get("evidence_event_ids"))),
        )
        claims.append(claim)
        profile_to_save = profile.model_copy(
            update={
                section.value: claims,
                "origin": MemoryOrigin.EXPLICIT_USER,
                "verification_status": VerificationStatus.USER_CONFIRMED,
                "updated_at": utc_now(),
            }
        )
        self.repository.save_memory_edge_transaction(
            memories=[profile_to_save],
            memory_changes=[
                {
                    "user_id": user_id,
                    "command_id": str(
                        payload.get("command_id")
                        or payload.get("idempotency_key")
                        or f"profile-claim-create:{claim.id}"
                    ),
                    "source_memory_id": profile_to_save.id,
                    "source_revision": entity_revision(profile_to_save),
                    "change_kind": "profile_claim",
                    "reason": "explicit_user_create",
                    "affected": [
                        {
                            "kind": "profile_claim",
                            "claim_id": claim.id,
                            "action": "created",
                        }
                    ],
                    "created_at": profile_to_save.updated_at.isoformat(),
                }
            ],
        )
        saved = self.repository.get_memory(profile_to_save.id)
        return {"profile": _serialize(saved), "claim": _serialize(_find_profile_claim(saved, claim.id)[1])}

    def update_profile_claim(self, claim_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        profile = self._profile_for_user(user_id)
        if profile is None:
            raise ValueError("用户画像不存在")
        found = _find_profile_claim(profile, claim_id)
        if found is None:
            raise ValueError("画像条目不存在")
        section, claim = found
        if _profile_review_replay(claim, payload, "correct"):
            return {"profile": _serialize(profile), "claim": _serialize(claim)}
        new_text = _required_text(payload, "claim", 1200, label="理解内容")
        changes = {
            "claim": new_text,
            "source_memory_ids": validate_profile_sources(
                payload.get("source_memory_ids", claim.source_memory_ids),
                user_id,
                self.repository.get_memory,
                self.repository,
            ),
            "evidence_event_ids": _unique_texts(_string_list(payload.get("evidence_event_ids", claim.evidence_event_ids))),
            "applicability_scope": _unique_texts(_string_list(payload.get("applicability_scope", claim.applicability_scope)))[:12],
            "non_applicability_scope": _unique_texts(_string_list(payload.get("non_applicability_scope", claim.non_applicability_scope)))[:12],
        }
        revisions = list(claim.revision_history)
        if any(value != getattr(claim, name) for name, value in changes.items()):
            revisions.append(ProfileClaimRevision(claim=claim.claim,
                snapshot={name: getattr(claim, name) for name in changes}))
        updated_claim = claim.model_copy(
            update={
                **changes,
                **_profile_review_request(payload, "correct"),
                "status": ProfileClaimStatus.REVISED,
                "evidence_review_status": "current",
                "verification_status": VerificationStatus.USER_CORRECTED,
                "revision_history": revisions,
                "updated_at": utc_now(),
            }
        )
        claims = [updated_claim if item.id == claim_id else item for item in getattr(profile, section.value)]
        profile_to_save = profile.model_copy(update={section.value: claims, "updated_at": utc_now()})
        updated_people = self._sync_legacy_person_projection(
            user_id, updated_claim, repository=self.repository
        )
        self.repository.save_memory_edge_transaction(
            memories=[profile_to_save, *updated_people],
            memory_changes=[
                {
                    "user_id": user_id,
                    "command_id": str(
                        payload.get("command_id")
                        or payload.get("idempotency_key")
                        or f"profile-claim-update:{claim_id}:{updated_claim.updated_at.isoformat()}"
                    ),
                    "source_memory_id": profile_to_save.id,
                    "source_revision": entity_revision(profile_to_save),
                    "change_kind": "profile_claim",
                    "reason": "explicit_user_correction",
                    "affected": [
                        {
                            "kind": "profile_claim",
                            "claim_id": claim_id,
                            "action": "corrected",
                        }
                    ],
                    "created_at": profile_to_save.updated_at.isoformat(),
                }
            ],
        )
        saved = self.repository.get_memory(profile.id)
        return {"profile": _serialize(saved), "claim": _serialize(_find_profile_claim(saved, claim_id)[1])}

    def undo_profile_claim(self, claim_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100, label="用户")
        profile = self._profile_for_user(user_id)
        if profile is None:
            raise ValueError("用户画像不存在")
        found = _find_profile_claim(profile, claim_id)
        if found is None:
            raise ValueError("画像条目不存在")
        section, claim = found
        if _profile_review_replay(claim, payload, "undo"):
            return {"profile": _serialize(profile), "claim": _serialize(claim)}
        lifecycle_reader = getattr(self.repository, "is_lifecycle_retired", None)
        if claim.status == ProfileClaimStatus.RETIRED or (
            callable(lifecycle_reader)
            and lifecycle_reader(user_id, "profile_claim", claim_id)
        ):
            raise ValueError("这条理解已停用，请使用恢复使用")
        if not claim.revision_history:
            raise ValueError("这条理解没有可撤销的修改")
        previous = claim.revision_history[-1]
        restored = claim.model_copy(
            update={
                **(previous.snapshot or {}),
                "claim": previous.claim,
                **_profile_review_request(payload, "undo"),
                "status": ProfileClaimStatus.REVISED,
                "evidence_review_status": "current",
                "verification_status": VerificationStatus.USER_CORRECTED,
                "revision_history": claim.revision_history[:-1],
                "updated_at": utc_now(),
            }
        )
        claims = [restored if item.id == claim_id else item for item in getattr(profile, section.value)]
        profile_to_save = profile.model_copy(update={section.value: claims, "updated_at": utc_now()})
        updated_people = self._sync_legacy_person_projection(
            user_id, restored, repository=self.repository
        )
        self.repository.save_memory_edge_transaction(
            memories=[profile_to_save, *updated_people],
            memory_changes=[
                {
                    "user_id": user_id,
                    "command_id": str(
                        payload.get("command_id")
                        or payload.get("idempotency_key")
                        or f"profile-claim-undo:{claim_id}:{restored.updated_at.isoformat()}"
                    ),
                    "source_memory_id": profile_to_save.id,
                    "source_revision": entity_revision(profile_to_save),
                    "change_kind": "profile_claim",
                    "reason": "explicit_user_undo",
                    "affected": [
                        {
                            "kind": "profile_claim",
                            "claim_id": claim_id,
                            "action": "undo",
                        }
                    ],
                    "created_at": profile_to_save.updated_at.isoformat(),
                }
            ],
        )
        saved = self.repository.get_memory(profile.id)
        return {"profile": _serialize(saved), "claim": _serialize(_find_profile_claim(saved, claim_id)[1]), "message": "已撤销上一次画像修改"}

    def retire_profile_claim(self, claim_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        profile = self._profile_for_user(user_id)
        if profile is None:
            raise ValueError("用户画像不存在")
        found = _find_profile_claim(profile, claim_id)
        if found is None:
            raise ValueError("画像条目不存在")
        section, claim = found
        if _profile_review_replay(claim, payload, "retire"):
            return {"profile": _serialize(profile), "claim": _serialize(claim)}
        retired = claim.model_copy(
            update={"status": ProfileClaimStatus.RETIRED, "updated_at": utc_now(), **_profile_review_request(payload, "retire")}
        )
        claims = [retired if item.id == claim_id else item for item in getattr(profile, section.value)]
        profile_to_save = profile.model_copy(update={section.value: claims, "updated_at": utc_now()})
        updated_people = self._sync_legacy_person_projection(
            user_id, retired, repository=self.repository
        )
        self.repository.save_memory_edge_transaction(
            memories=[profile_to_save, *updated_people],
            lifecycle_changes=[
                {
                    "user_id": user_id,
                    "entity_kind": "profile_claim",
                    "entity_id": claim_id,
                    "state": "retired",
                    "revision": claim.revision,
                    "command_id": (
                        f"legacy-profile-retire:{payload['idempotency_key']}"
                        if str(payload.get("idempotency_key") or "").strip()
                        else f"legacy-profile-retire:{claim_id}:{uuid4()}"
                    ),
                    "previous_state": {
                        "profile": profile.model_dump(mode="json"),
                        "claim": claim.model_dump(mode="json"),
                    },
                    "reason": "legacy_user_retire",
                    "source_memory_id": profile_to_save.id,
                    "source_revision": entity_revision(profile_to_save),
                    "affected": [
                        {
                            "kind": "profile_claim",
                            "entity_ids": [claim_id],
                            "action": "lifecycle_retire",
                        }
                    ],
                    "created_at": utc_now().isoformat(),
                }
            ],
        )
        saved = self.repository.get_memory(profile.id)
        return {"profile": _serialize(saved), "claim": _serialize(_find_profile_claim(saved, claim_id)[1])}

    def _profile_for_user(
        self,
        user_id: str,
        *,
        create: bool = False,
        repository: Any | None = None,
    ) -> UserDynamicsProfile | None:
        repository = repository or self.repository
        profiles = [
            item
            for item in repository.list_memories(user_id, MemoryType.USER_DYNAMICS_PROFILE)
            if isinstance(item, UserDynamicsProfile)
        ]
        if profiles:
            return profiles[0]
        if not create:
            return None
        return repository.save_memory(
            UserDynamicsProfile(
                user_id=user_id,
                origin=MemoryOrigin.SYSTEM_INFERRED,
                verification_status=VerificationStatus.USER_CONFIRMED,
            )
        )

    def promote_claim(
        self,
        insight: DialogueInsight,
        feedback: str,
        *,
        repository: Any | None = None,
    ) -> dict[str, Any]:
        repository = repository or self.repository
        metadata = insight.metadata
        validate_profile_candidate_evidence_versions(insight, repository)
        source_ids = validate_profile_sources(
            metadata.get("source_memory_ids", []),
            insight.user_id,
            repository.get_memory,
            repository,
        )
        # Existing person_effects explicitly name a subject; preserve this
        # provenance when it already points at a confirmed person.
        for effect in metadata.get("person_effects", []):
            if isinstance(effect, dict) and confirmed_profile_source(
                repository.get_memory(str(effect.get("person_id") or "")),
                insight.user_id,
                repository.get_memory,
                repository,
            ):
                source_ids = _unique_texts([*source_ids, effect["person_id"]])
        section = ProfileSection(str(metadata.get("section") or ""))
        field_name = _required_profile_text(metadata.get("field"), "画像字段")
        claim_text = _truncate(feedback.strip() or str(metadata.get("claim") or insight.content), 1200)
        evidence_ids = [
            event_id
            for event_id in _unique_texts(_string_list(metadata.get("evidence_event_ids")))
            if _is_active_event_id(
                repository.get_memory(event_id),
                insight.user_id,
                repository=repository,
            )
        ]
        minimum_evidence = 3 if metadata.get("profile_analysis_version") == PROFILE_ANALYSIS_VERSION else 2
        if len(evidence_ids) < minimum_evidence:
            raise ValueError(f"画像条目至少需要 {minimum_evidence} 条有效证据事件")
        counter_evidence_ids = [
            event_id
            for event_id in _unique_texts(_string_list(metadata.get("counter_evidence_event_ids")))
            if _is_active_event_id(
                repository.get_memory(event_id),
                insight.user_id,
                repository=repository,
            )
        ]
        objective_stressor_event_ids = [
            event_id
            for event_id in _unique_texts(_string_list(metadata.get("objective_stressor_event_ids")))
            if _is_active_event_id(
                repository.get_memory(event_id),
                insight.user_id,
                repository=repository,
            )
        ]
        adaptive_event_ids = [
            event_id
            for event_id in _unique_texts(_string_list(metadata.get("adaptive_event_ids")))
            if _is_active_event_id(
                repository.get_memory(event_id),
                insight.user_id,
                repository=repository,
            )
        ]
        support_weight = _nonnegative_float(metadata.get("support_weight")) or float(len(evidence_ids))
        counter_weight = _nonnegative_float(metadata.get("counter_weight")) or 0.0
        if metadata.get("profile_analysis_version") == PROFILE_ANALYSIS_VERSION and counter_weight >= support_weight:
            raise ValueError("反向证据不弱于支持证据，不能写入长期理解")
        profile = self._profile_for_user(insight.user_id, repository=repository)
        if profile is None:
            profile = UserDynamicsProfile(
                user_id=insight.user_id,
                origin=MemoryOrigin.SYSTEM_INFERRED,
                verification_status=VerificationStatus.USER_CONFIRMED,
            )
        section_claims = list(getattr(profile, section.value))
        duplicate = next(
            (
                item
                for item in section_claims
                if item.status != ProfileClaimStatus.RETIRED
                and _profile_candidate_key(item.section, item.field, item.claim)
                == _profile_candidate_key(section, field_name, claim_text)
            ),
            None,
        )
        if duplicate:
            claim = duplicate.model_copy(
                update={
                    "evidence_event_ids": _unique_texts([*duplicate.evidence_event_ids, *evidence_ids]),
                    "counter_evidence_event_ids": _unique_texts([*duplicate.counter_evidence_event_ids, *counter_evidence_ids]),
                    "objective_stressor_event_ids": _unique_texts([*duplicate.objective_stressor_event_ids, *objective_stressor_event_ids]),
                    "adaptive_event_ids": _unique_texts([*duplicate.adaptive_event_ids, *adaptive_event_ids]),
                    "source_insight_ids": _unique_texts([*duplicate.source_insight_ids, insight.id]),
                    "source_memory_ids": _unique_texts([*duplicate.source_memory_ids, *source_ids]),
                    "evidence_review_status": "current",
                    "support_weight": max(duplicate.support_weight, support_weight),
                    "counter_weight": max(duplicate.counter_weight, counter_weight),
                    "updated_at": utc_now(),
                }
            )
            section_claims = [claim if item.id == claim.id else item for item in section_claims]
        else:
            claim = ProfileClaim(
                section=section,
                field=field_name,
                claim=claim_text,
                confidence=_optional_float(metadata.get("confidence")),
                evidence_event_ids=evidence_ids,
                counter_evidence_event_ids=counter_evidence_ids,
                objective_stressor_event_ids=objective_stressor_event_ids,
                adaptive_event_ids=adaptive_event_ids,
                source_insight_ids=[insight.id],
                source_memory_ids=source_ids,
                scope_type=(
                    str(metadata.get("scope_type"))
                    if str(metadata.get("scope_type")) in {"general", "conditional"}
                    else "general"
                ),
                pattern_valence=(
                    str(metadata.get("pattern_valence"))
                    if str(metadata.get("pattern_valence")) in {"maladaptive", "adaptive", "mixed"}
                    else "mixed"
                ),
                support_weight=support_weight,
                counter_weight=counter_weight,
                applicability_scope=_unique_texts(_string_list(metadata.get("applicability_scope")))[:12],
                non_applicability_scope=_unique_texts(
                    _string_list(metadata.get("non_applicability_scope"))
                )[:12],
            )
            section_claims.append(claim)
        saved_profile = profile.model_copy(
            update={
                section.value: section_claims,
                "verification_status": VerificationStatus.USER_CONFIRMED,
                "evidence_event_ids": _unique_texts([*profile.evidence_event_ids, *evidence_ids]),
                "updated_at": utc_now(),
            }
        )
        updated_people = self._apply_profile_person_effects(
            insight.user_id, claim, metadata, repository=repository
        )
        repository.save_memory_edge_transaction(
            memories=[*updated_people, saved_profile],
        )
        saved_profile = repository.get_memory(saved_profile.id)
        claim = _find_profile_claim(saved_profile, claim.id)[1]
        evidence_edges = [edge for edge in repository.list_edges(insight.user_id, include_rejected=True)
                          if edge.source_id == saved_profile.id and claim.id in edge.properties.get("profile_claim_ids", [])]
        return {
            "profile": _serialize(saved_profile),
            "claim": _serialize(claim),
            "edges": [_serialize(item) for item in evidence_edges],
            "people": [_serialize(item) for item in updated_people],
        }

    def _apply_profile_person_effects(
        self,
        user_id: str,
        claim: ProfileClaim,
        metadata: dict[str, Any],
        *,
        repository: Any | None = None,
    ) -> list[PersonMemory]:
        repository = repository or self.repository
        updated_by_id: dict[str, PersonMemory] = {}
        raw_effects = metadata.get("person_effects")
        if not isinstance(raw_effects, list):
            return []
        for raw in raw_effects[:8]:
            if not isinstance(raw, dict):
                continue
            person_id = _optional_text(raw.get("person_id"), 120)
            person = (
                updated_by_id.get(person_id)
                or repository.get_memory(person_id)
                if person_id
                else None
            )
            if not isinstance(person, PersonMemory) or person.user_id != user_id:
                continue
            effect = _optional_text(raw.get("effect"), 120)
            note = _optional_text(raw.get("note"), 600)
            if not effect or not note:
                continue
            profile_effect = PersonProfileEffect(
                claim_id=claim.id,
                section=claim.section,
                effect=effect,
                note=note,
                evidence_event_ids=claim.evidence_event_ids,
            )
            effects = [item for item in person.profile_effects if item.claim_id != claim.id]
            effects.append(profile_effect)
            updated_by_id[person.id] = person.model_copy(
                update={
                    "profile_effects": effects,
                    "profile_effect_items": effects,
                    "impact_notes": note,
                    "updated_at": utc_now(),
                }
            )
        return list(updated_by_id.values())

    def _sync_legacy_person_projection(
        self,
        user_id: str,
        claim: ProfileClaim,
        *,
        repository: Any | None = None,
    ) -> list[PersonMemory]:
        """Refresh the legacy embedded person projection from the claim.

        ``PersonMemory.profile_effects`` is a compatibility read projection,
        not the source of truth.  Keep matching rows' section and event index
        aligned after claim edits while retaining the row for historical
        display, including after retirement.  The person's node version is
        intentionally unchanged: changing a projection must not invalidate a
        profile source relation that still points at the same person record.
        """

        repository = repository or self.repository
        updated: list[PersonMemory] = []
        for person in repository.list_memories(user_id, MemoryType.PERSON):
            if not isinstance(person, PersonMemory):
                continue
            effects = list(person.profile_effect_items)
            changed = False
            refreshed: list[PersonProfileEffect] = []
            for effect in effects:
                if effect.claim_id != claim.id:
                    refreshed.append(effect)
                    continue
                next_effect = effect.model_copy(update={
                    "section": claim.section,
                    "evidence_event_ids": list(claim.evidence_event_ids),
                })
                refreshed.append(next_effect)
                changed = changed or next_effect != effect
            if changed:
                updated.append(
                    person.model_copy(
                        update={
                            "profile_effects": refreshed,
                            "profile_effect_items": refreshed,
                        }
                    )
                )
        return updated


def _profile_review_request(payload: dict[str, Any], action: str) -> dict[str, Any]:
    key = str(payload.get("idempotency_key") or "").strip() or None
    fingerprint = hashlib.sha256(canonical_review_content({"action": action,
        **{name: value for name, value in payload.items() if name != "idempotency_key"}}).encode("utf-8")).hexdigest()
    return {"review_request_key": key, "review_request_fingerprint": fingerprint}


def _profile_review_replay(claim: ProfileClaim, payload: dict[str, Any], action: str) -> bool:
    request = _profile_review_request(payload, action)
    if not request["review_request_key"]:
        return False
    for review in claim.review_history:
        if review.get("idempotency_key") == request["review_request_key"]:
            if review.get("payload_fingerprint") != request["review_request_fingerprint"]:
                raise ValueError("画像审核冲突：同一幂等键不能用于不同请求")
            return True
    return False


def _optional_event_ids(payload: dict[str, Any]) -> set[str]:
    raw_ids = payload.get("event_ids")
    if not isinstance(raw_ids, list):
        return set()
    return {
        value
        for value in (str(item).strip() for item in raw_ids[:100])
        if value and len(value) <= 100
    }


def _bounded_internal_ids(value: Any) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {
        text
        for text in (str(item).strip() for item in value[:100])
        if text and len(text) <= 160
    }


def _is_active_event_id(
    node: Any,
    user_id: str,
    *,
    repository: Any | None = None,
) -> bool:
    return isinstance(node, EventMemory) and evaluate(
        node,
        EligibilityPurpose.PROMOTE,
        user_id=user_id,
        repository=repository,
    ).eligible


def _profile_event_is_eligible(
    node: Any,
    user_id: str,
    *,
    repository: Any | None = None,
) -> bool:
    return (
        isinstance(node, EventMemory)
        and evaluate(
            node,
            EligibilityPurpose.RECALL,
            user_id=user_id,
            repository=repository,
        ).eligible
        and node.sensitivity != SensitivityLevel.TRAUMA
    )


def _profile_event_is_model_eligible(
    event: EventMemory,
    *,
    repository: Any | None = None,
) -> bool:
    """Only user-reviewed events may enter an external profile prompt."""

    return (
        evaluate(
            event,
            EligibilityPurpose.PROMOTE,
            user_id=event.user_id,
            repository=repository,
        ).eligible
        and event.verification_status in MODEL_ELIGIBLE_VERIFICATION_STATUSES
    )


def _profile_model_projection(
    profile: UserDynamicsProfile | None,
    *,
    user_id: str,
    candidate_event_ids: set[str],
    repository: Any,
) -> UserDynamicsProfile | None:
    if profile is None:
        return None
    return profile.model_copy(
        update={
            section.value: [
                claim
                for claim in getattr(profile, section.value)
                if _profile_claim_is_model_eligible(
                    claim,
                    user_id=user_id,
                    candidate_event_ids=candidate_event_ids,
                    repository=repository,
                )
            ]
            for section in ProfileSection
        }
    )


def _profile_claim_is_model_eligible(
    claim: ProfileClaim,
    *,
    user_id: str,
    candidate_event_ids: set[str],
    repository: Any,
) -> bool:
    if not evaluate(
        claim,
        EligibilityPurpose.PROFILE_SOURCE,
        user_id=user_id,
        repository=repository,
    ).eligible:
        return False
    evidence_ids = set(claim.evidence_event_ids)
    if evidence_ids and not evidence_ids.issubset(candidate_event_ids):
        return False
    for source_id in claim.source_memory_ids:
        source = repository.get_memory(source_id)
        if not confirmed_profile_source(
            source,
            user_id,
            repository.get_memory,
            repository,
        ):
            return False
        if getattr(source, "sensitivity", SensitivityLevel.NORMAL) == SensitivityLevel.TRAUMA:
            return False
        source_event_ids = _profile_related_event_ids(source)
        if source_event_ids and not source_event_ids.issubset(candidate_event_ids):
            return False
    return True


def _profile_people_for_model(
    people: list[PersonMemory],
    candidate_event_ids: set[str],
) -> list[PersonMemory]:
    result: list[PersonMemory] = []
    for person in people:
        if person.sensitivity == SensitivityLevel.TRAUMA:
            continue
        if project_person_context(person) is None:
            continue
        effects = [
            effect
            for effect in person.profile_effect_items
            if set(effect.evidence_event_ids).issubset(candidate_event_ids)
        ]
        result.append(
            person.model_copy(
                update={
                    "profile_effects": effects,
                    "profile_effect_items": effects,
                }
            )
        )
    return result


def _profile_insight_is_model_eligible(
    insight: DialogueInsight,
    candidate_event_ids: set[str],
) -> bool:
    related_ids = _profile_related_event_ids(insight)
    return (
        insight.status == DialogueInsightStatus.PROMOTED
        and insight.verification_status in MODEL_ELIGIBLE_VERIFICATION_STATUSES
        and insight.sensitivity != SensitivityLevel.TRAUMA
        and bool(related_ids)
        and related_ids.issubset(candidate_event_ids)
    )


def _profile_source_is_model_eligible(
    node: Any,
    candidate_event_ids: set[str],
    *,
    repository: Any | None = None,
) -> bool:
    if getattr(node, "sensitivity", SensitivityLevel.NORMAL) == SensitivityLevel.TRAUMA:
        return False
    if isinstance(node, (AnswerMemory, PersonMemory, PatternBeliefMemory, ResourceMemory)) and not evaluate(
        node,
        EligibilityPurpose.PROFILE_SOURCE,
        user_id=node.user_id,
        get_memory=getattr(repository, "get_memory", None),
        repository=repository,
    ).eligible:
        return False
    source_event_ids = _profile_related_event_ids(node)
    return not source_event_ids or source_event_ids.issubset(candidate_event_ids)


def _profile_name_key(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).lower()


def _profile_related_people(
    repository: Any,
    user_id: str,
    events: list[EventMemory],
) -> list[PersonMemory]:
    event_names = {
        _profile_name_key(name)
        for event in events
        for name in event.fact.who
        if _profile_name_key(name)
    }
    return [
        item
        for item in repository.list_memories(user_id, MemoryType.PERSON)
        if isinstance(item, PersonMemory)
        and item.status == PersonStatus.ACTIVE
        and confirmed_profile_source(
            item,
            user_id,
            repository.get_memory,
            repository,
        )
        and bool(
            event_names
            & {
                _profile_name_key(name)
                for name in [item.canonical_name, *item.aliases]
                if _profile_name_key(name)
            }
        )
    ]


def _profile_related_event_ids(node: Any) -> set[str]:
    result = {
        *[str(value).strip() for value in getattr(node, "source_event_ids", [])],
        *[str(value).strip() for value in getattr(node, "evidence_event_ids", [])],
    }
    metadata = getattr(node, "metadata", {})
    if isinstance(metadata, dict):
        result.update(str(value).strip() for value in _string_list(metadata.get("source_event_ids")))
        result.update(str(value).strip() for value in _string_list(metadata.get("evidence_event_ids")))
    return {value for value in result if value}


def _profile_insight_is_related(
    insight: DialogueInsight,
    candidate_event_ids: set[str],
) -> bool:
    return bool(_profile_related_event_ids(insight) & candidate_event_ids)


def _profile_source_is_related(
    node: Any,
    candidate_event_ids: set[str],
    relevant_person_ids: set[str],
) -> bool:
    if isinstance(node, PersonMemory):
        return node.id in relevant_person_ids
    return bool(_profile_related_event_ids(node) & candidate_event_ids)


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


def _optional_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(1.0, number))


def _nonnegative_float(value: Any) -> float | None:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return None


def _max_sensitivity(*values: SensitivityLevel) -> SensitivityLevel:
    order = {
        SensitivityLevel.NORMAL: 0,
        SensitivityLevel.SENSITIVE: 1,
        SensitivityLevel.TRAUMA: 2,
    }
    return max(values or (SensitivityLevel.NORMAL,), key=lambda item: order.get(item, 0))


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


def _text_overlap(left: str, right: str) -> int:
    return len(_text_tokens(left) & _text_tokens(right))


def _text_tokens(value: str) -> set[str]:
    text = value.lower()
    return set(re.findall(r"[a-z0-9_]{3,}|[\u4e00-\u9fff]{2,}", text))

def _profile_sections(value: Any) -> list[ProfileSection]:
    allowed = {
        ProfileSection.EMOTION_DYNAMICS,
        ProfileSection.RELATIONSHIP_DYNAMICS,
        ProfileSection.REGULATION_SYSTEM,
    }
    requested: list[ProfileSection] = []
    for raw in _string_list(value):
        try:
            section = ProfileSection(raw)
        except ValueError:
            continue
        if section in allowed and section not in requested:
            requested.append(section)
    return requested or [
        ProfileSection.EMOTION_DYNAMICS,
        ProfileSection.RELATIONSHIP_DYNAMICS,
        ProfileSection.REGULATION_SYSTEM,
    ]


def _profile_event_version(event: EventMemory) -> str:
    return event.updated_at.isoformat()


def profile_candidate_event_version(
    event: EventMemory,
    *,
    repository: Any | None = None,
) -> str:
    """Hash only evidence semantics and eligibility used by profile synthesis."""

    currency_reader = getattr(repository, "event_source_currency", None)
    source_currency = (
        str(currency_reader(event.user_id, event.id) or "current")
        if callable(currency_reader)
        else "current"
    )
    payload = {
        "title": event.title,
        "summary": event.summary,
        "fact": event.fact.model_dump(mode="json"),
        "thoughts": event.thoughts,
        "behavior": event.behavior,
        "meaning": event.meaning,
        "emotion_basic": event.emotion_basic,
        "emotion_actual": event.emotion_actual,
        "emotion_intensity": event.emotion_intensity,
        "emotion_chains": [
            chain.model_dump(mode="json") for chain in event.emotion_chains
        ],
        "schema_applicability": event.schema_applicability.model_dump(mode="json"),
        "body_sense": event.body_sense,
        "occurred_at": event.occurred_at.isoformat() if event.occurred_at else None,
        "occurred_at_raw": event.occurred_at_raw,
        "occurred_at_status": event.occurred_at_status,
        "occurred_at_reason": event.occurred_at_reason,
        "verification_status": event.verification_status.value,
        "status": event.status.value,
        "sensitivity": event.sensitivity.value,
        "source_currency": source_currency,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _profile_candidate_evidence_event_ids(value: Any) -> list[str]:
    metadata = value.metadata if isinstance(value, DialogueInsight) else value
    metadata = metadata if isinstance(metadata, dict) else {}
    return _unique_texts(
        [
            *_string_list(metadata.get("evidence_event_ids")),
            *_string_list(metadata.get("counter_evidence_event_ids")),
            *_string_list(metadata.get("objective_stressor_event_ids")),
            *_string_list(metadata.get("adaptive_event_ids")),
        ]
    )


def _profile_candidate_changed_event_ids(
    insight: DialogueInsight,
    repository: Any,
) -> list[str]:
    """Return changed dependencies without exposing stored fingerprints."""

    if insight.payload_kind != InsightPayloadKind.USER_PROFILE_FIELD:
        return []
    expected = insight.metadata.get("profile_evidence_versions")
    if not isinstance(expected, dict):
        return _profile_candidate_evidence_event_ids(insight)
    event_ids = _unique_texts(
        [
            *_profile_candidate_evidence_event_ids(insight),
            *_string_list(list(expected)),
        ]
    )
    changed: list[str] = []
    for event_id in event_ids:
        event = repository.get_memory(event_id)
        if not isinstance(event, EventMemory) or event.user_id != insight.user_id:
            changed.append(event_id)
            continue
        if expected.get(event_id) != profile_candidate_event_version(
            event,
            repository=repository,
        ):
            changed.append(event_id)
    return changed


def profile_candidate_evidence_state(
    insight: DialogueInsight,
    repository: Any,
) -> ProfileCandidateEvidenceState:
    if insight.payload_kind != InsightPayloadKind.USER_PROFILE_FIELD:
        return ProfileCandidateEvidenceState(False, ())
    changed_event_ids = tuple(_profile_candidate_changed_event_ids(insight, repository))
    return ProfileCandidateEvidenceState(
        source_changed=(
            not isinstance(insight.metadata.get("profile_evidence_versions"), dict)
            or bool(changed_event_ids)
        ),
        changed_event_ids=changed_event_ids,
    )


def profile_candidate_evidence_is_stale(
    insight: DialogueInsight,
    repository: Any,
) -> bool:
    return profile_candidate_evidence_state(insight, repository).source_changed


def validate_profile_candidate_evidence_versions(
    insight: DialogueInsight,
    repository: Any,
) -> None:
    state = profile_candidate_evidence_state(insight, repository)
    if state.source_changed:
        raise ProfileEvidenceStaleError(list(state.changed_event_ids))


def project_profile_candidate(
    insight: DialogueInsight,
    repository: Any,
) -> dict[str, Any]:
    payload = _serialize(insight)
    state = profile_candidate_evidence_state(insight, repository)
    payload["candidate_status"] = "source_changed" if state.source_changed else "current"
    payload["changed_event_ids"] = list(state.changed_event_ids)
    return payload


def _profile_l2_source_prompt(node: Any) -> dict[str, Any]:
    """Return the minimal, non-sensitive catalogue entry shown to the model."""

    if isinstance(node, AnswerMemory):
        label = node.answer_contents
        detail = node.evidence_text
        source_type = "answer"
        evidence_ids = list(dict.fromkeys(node.evidence_event_ids + node.source_event_ids))
    elif isinstance(node, PersonMemory):
        projection = project_person_context(node)
        if projection is None:
            return {}
        label = projection.names[0] if projection.names else "人物"
        detail = projection.impact_notes or ""
        source_type = "person"
        evidence_ids = []
    elif isinstance(node, PatternBeliefMemory):
        label = node.pattern_name
        detail = node.pattern_structure.model_dump(mode="json")
        source_type = "pattern"
        evidence_ids = list(node.evidence_event_ids)
    elif isinstance(node, ResourceMemory):
        label = node.name
        detail = node.effect or node.usage_condition_details or ""
        source_type = "resource"
        evidence_ids = list(node.evidence_event_ids)
    else:
        return {}
    return {
        "id": node.id,
        "type": source_type,
        "label": label,
        "detail": detail,
        "evidence_event_ids": list(dict.fromkeys(evidence_ids)),
        "sensitivity": node.sensitivity.value,
        "version": node.updated_at.isoformat(),
        "verification_status": node.verification_status.value,
    }


def profile_candidate_event_pool(
    events: list[EventMemory],
    seed_events: list[EventMemory],
    embedding_index: Any,
) -> tuple[list[EventMemory], list[dict[str, Any]]]:
    selected_ids = {event.id for event in seed_events}
    retrieval_summary: list[dict[str, Any]] = []
    for seed in seed_events:
        ranked: list[tuple[float, EventMemory, int, float | None, list[str]]] = []
        for candidate in events:
            if candidate.id == seed.id:
                continue
            symbolic_score, reasons, _ = _event_similarity_score(seed, candidate)
            semantic_score = embedding_index.similarity(seed.id, candidate.id)
            shared_people = bool(set(seed.fact.who) & set(candidate.fact.who))
            shared_context = bool(
                seed.fact.context
                and candidate.fact.context
                and _text_overlap(seed.fact.context, candidate.fact.context) >= 1
            )
            hybrid_score = (
                min(symbolic_score / 8.0, 1.0) * 0.5
                + max(semantic_score or 0.0, 0.0) * 0.4
                + (0.06 if shared_people else 0.0)
                + (0.04 if shared_context else 0.0)
            )
            if symbolic_score == 0 and (semantic_score is None or semantic_score < 0.55) and not shared_people:
                continue
            ranked.append((hybrid_score, candidate, symbolic_score, semantic_score, reasons))
        ranked.sort(key=lambda item: (item[0], item[1].updated_at), reverse=True)
        neighbors = ranked[:MAX_PROFILE_NEIGHBORS_PER_SEED]
        selected_ids.update(item[1].id for item in neighbors)
        retrieval_summary.append(
            {
                "seed_event_id": seed.id,
                "neighbors": [
                    {
                        "event_id": item[1].id,
                        "hybrid_score": round(item[0], 4),
                        "symbolic_score": item[2],
                        "semantic_score": round(item[3], 4) if item[3] is not None else None,
                        "reasons": item[4][:4],
                    }
                    for item in neighbors
                ],
            }
        )
    if len(selected_ids) < 3:
        selected_ids.update(event.id for event in events[:3])
    selected = [event for event in events if event.id in selected_ids]
    return selected[:MAX_PROFILE_CANDIDATE_EVENTS], retrieval_summary


def _profile_draft_messages(
    events: list[EventMemory],
    people: list[PersonMemory],
    confirmed_insights: list[DialogueInsight],
    profile: UserDynamicsProfile | None,
    pending: list[DialogueInsight],
    sections: list[ProfileSection],
    *,
    seed_event_ids: list[str],
    retrieval_summary: list[dict[str, Any]],
    confirmed_l2_sources: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    event_payload = [
        {
            "id": event.id,
            "title": event.title,
            "summary": event.summary,
            "who": event.fact.who,
            "context": event.fact.context,
            "emotion_basic": event.emotion_basic,
            "thoughts": event.thoughts,
            "behavior": event.behavior,
            "emotion_chains": [
                chain.model_dump(mode="json") for chain in event.emotion_chains
            ],
            "schema_applicability": event.schema_applicability.model_dump(mode="json"),
            "sensitivity": event.sensitivity.value,
            "verification_status": event.verification_status.value,
            "occurred_at": event.occurred_at.isoformat() if event.occurred_at else None,
        }
        for event in events[:MAX_PROFILE_CANDIDATE_EVENTS]
    ]
    current_claims = [
        claim.model_dump(mode="json")
        for section in ProfileSection
        for claim in (getattr(profile, section.value) if profile else [])
        if claim.status != ProfileClaimStatus.RETIRED
    ]
    pending_claims = [item.metadata.get("claim") or item.content for item in pending]
    people_payload = [
        projection.model_dump(mode="json")
        for person in people[:30]
        if (projection := project_person_context(person)) is not None
    ]
    confirmed_insight_payload = [
        {
            "id": insight.id,
            "kind": insight.payload_kind.value,
            "content": insight.content,
            "source_event_ids": insight.source_event_ids,
            "sensitivity": insight.sensitivity.value,
        }
        for insight in confirmed_insights[:30]
    ]
    return [
        {
            "role": "system",
            "content": (
                "你是一个反思型自我理解工具，只能基于给定事件提出可修订的长期规律假设。"
                "不得诊断、不得推断人格本质、不得使用单个事件形成长期画像。必须返回 JSON 对象。"
            ),
        },
        {
            "role": "user",
            "content": (
                "请从事件中整理最多 5 条画像候选。每条必须由至少 3 个不同事件支持。"
                "先判断它是跨场景的 general 规律，还是只在特定人物/场景触发的 conditional 规律；"
                "conditional 必须清楚填写 applicability_scope。主动寻找不符合该规律的反向事件，"
                "以及可由客观压力或适应性反应更好解释的事件。反向证据不弱于正向证据时不要输出候选。"
                "不得把合理愤怒、现实危险、健康边界或资源事件归为不健康模式。"
                "并避免重复 current_claims 和 pending_claims。输出 {candidates:[...]}，每项字段为："
                "section、field、claim、evidence_event_ids、counter_evidence_event_ids、"
                "objective_stressor_event_ids、adaptive_event_ids、scope_type、pattern_valence、"
                "confidence、applicability_scope、non_applicability_scope、person_effects、source_memory_ids。"
                "source_memory_ids 只能从 confirmed_l2_sources 中明确选择；无法确定时输出空数组，"
                "不要因为事件同时出现就臆造长期记忆来源。"
                "scope_type 只能是 general 或 conditional；pattern_valence 只能是 maladaptive、adaptive 或 mixed。"
                "section 只能来自 allowed_sections；"
                "person_effects 每项只能包含 person_id、effect、note。\n"
                f"allowed_sections={json.dumps([item.value for item in sections], ensure_ascii=False)}\n"
                f"new_or_changed_event_ids={json.dumps(seed_event_ids, ensure_ascii=False)}\n"
                f"retrieval_summary={json.dumps(retrieval_summary, ensure_ascii=False)}\n"
                f"events={json.dumps(event_payload, ensure_ascii=False)}\n"
                f"people={json.dumps(people_payload, ensure_ascii=False)}\n"
                f"confirmed_insights={json.dumps(confirmed_insight_payload, ensure_ascii=False)}\n"
                f"confirmed_l2_sources={json.dumps(confirmed_l2_sources or [], ensure_ascii=False)}\n"
                f"current_claims={json.dumps(current_claims, ensure_ascii=False)}\n"
                f"pending_claims={json.dumps(pending_claims, ensure_ascii=False)}"
            ),
        },
    ]


def profile_candidate_payloads(
    value: dict[str, Any],
    events: list[EventMemory],
    sections: list[ProfileSection],
) -> list[dict[str, Any]]:
    raw_candidates = value.get("candidates") if isinstance(value.get("candidates"), list) else []
    event_by_id = {event.id: event for event in events}
    allowed = set(sections)
    candidates: list[dict[str, Any]] = []
    for raw in raw_candidates[:10]:
        if not isinstance(raw, dict):
            continue
        try:
            section = ProfileSection(str(raw.get("section") or ""))
        except ValueError:
            continue
        if section not in allowed:
            continue
        field_name = _optional_text(raw.get("field"), 120)
        claim = _optional_text(raw.get("claim"), 1200)
        evidence_ids = [
            item
            for item in _unique_texts(_string_list(raw.get("evidence_event_ids")))
            if item in event_by_id
        ]
        if not field_name or not claim or len(evidence_ids) < 3:
            continue
        counter_evidence_ids = [
            item
            for item in _unique_texts(_string_list(raw.get("counter_evidence_event_ids")))
            if item in event_by_id and item not in evidence_ids
        ]
        objective_stressor_event_ids = [
            item
            for item in _unique_texts(_string_list(raw.get("objective_stressor_event_ids")))
            if item in event_by_id
        ]
        adaptive_event_ids = [
            item
            for item in _unique_texts(_string_list(raw.get("adaptive_event_ids")))
            if item in event_by_id
        ]
        pattern_valence = str(raw.get("pattern_valence") or "mixed")
        if pattern_valence not in {"maladaptive", "adaptive", "mixed"}:
            pattern_valence = "mixed"
        if pattern_valence == "maladaptive":
            for event_id in evidence_ids:
                category = event_by_id[event_id].schema_applicability.category
                if category == "objective_stressor" and event_id not in objective_stressor_event_ids:
                    objective_stressor_event_ids.append(event_id)
                if category in {"adaptive_response", "positive_or_resource_event"} and event_id not in adaptive_event_ids:
                    adaptive_event_ids.append(event_id)
        applicability_scope = _unique_texts(_string_list(raw.get("applicability_scope")))[:12]
        non_applicability_scope = _unique_texts(
            _string_list(raw.get("non_applicability_scope"))
        )[:12]
        scope_type = str(raw.get("scope_type") or "general")
        if scope_type not in {"general", "conditional"}:
            scope_type = "general"
        if scope_type == "conditional" and not applicability_scope:
            continue
        if scope_type == "general" and len(_profile_context_keys(event_by_id[event_id] for event_id in evidence_ids)) < 2:
            continue
        support_weight = sum(_profile_event_evidence_weight(event_by_id[event_id]) for event_id in evidence_ids)
        counter_ids_for_weight = set(counter_evidence_ids)
        if pattern_valence == "maladaptive":
            counter_ids_for_weight.update(objective_stressor_event_ids)
            counter_ids_for_weight.update(adaptive_event_ids)
        counter_weight = sum(
            _profile_event_evidence_weight(event_by_id[event_id])
            for event_id in counter_ids_for_weight
        )
        if counter_weight >= support_weight:
            continue
        confidence = _optional_float(raw.get("confidence"))
        if any(
            event_by_id[event_id].verification_status == VerificationStatus.UNREVIEWED
            for event_id in evidence_ids
        ):
            confidence = round((confidence if confidence is not None else 0.5) * 0.75, 4)
        if confidence is not None and support_weight:
            confidence = round(confidence * max(0.0, (support_weight - counter_weight) / support_weight), 4)
        source_memory_ids = _unique_texts(
            _string_list(raw.get("source_memory_ids"))
        )[:20]
        candidates.append(
            {
                "section": section.value,
                "field": field_name,
                "claim": claim,
                "evidence_event_ids": evidence_ids,
                "counter_evidence_event_ids": counter_evidence_ids,
                "objective_stressor_event_ids": objective_stressor_event_ids,
                "adaptive_event_ids": adaptive_event_ids,
                "scope_type": scope_type,
                "pattern_valence": pattern_valence,
                "support_weight": round(support_weight, 4),
                "counter_weight": round(counter_weight, 4),
                "confidence": confidence,
                "applicability_scope": applicability_scope,
                "non_applicability_scope": non_applicability_scope,
                "person_effects": raw.get("person_effects") if isinstance(raw.get("person_effects"), list) else [],
                "source_memory_ids": source_memory_ids,
            }
        )
    return candidates[:5]


def _profile_event_evidence_weight(event: EventMemory) -> float:
    return 0.75 if event.verification_status == VerificationStatus.UNREVIEWED else 1.0


def _profile_context_keys(events: Any) -> set[str]:
    keys: set[str] = set()
    for event in events:
        context = re.sub(r"\s+", "", event.fact.context or "").lower()
        if context:
            keys.add(f"context:{context}")
        for person in event.fact.who:
            normalized = re.sub(r"\s+", "", person).lower()
            if normalized:
                keys.add(f"person:{normalized}")
    return keys


def _profile_candidate_fallback(
    events: list[EventMemory],
    sections: list[ProfileSection],
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    if ProfileSection.EMOTION_DYNAMICS in sections:
        emotion_events: dict[str, list[str]] = {}
        for event in events:
            for emotion in _unique_texts(event.emotion_basic):
                emotion_events.setdefault(emotion, []).append(event.id)
        repeated = sorted(emotion_events.items(), key=lambda item: len(item[1]), reverse=True)
        if repeated and len(repeated[0][1]) >= 3:
            emotion, evidence_ids = repeated[0]
            evidence_events = [event for event in events if event.id in evidence_ids]
            context_keys = _profile_context_keys(evidence_events)
            candidates.append(
                {
                    "section": ProfileSection.EMOTION_DYNAMICS.value,
                    "field": "recurring_emotions",
                    "claim": f"在不同经历里，“{emotion}”似乎会反复出现。",
                    "evidence_event_ids": _unique_texts(evidence_ids),
                    "confidence": PROFILE_FALLBACK_BASE_CONFIDENCE,
                    "scope_type": "general" if len(context_keys) >= 2 else "conditional",
                    "pattern_valence": "mixed",
                    "counter_evidence_event_ids": [],
                    "objective_stressor_event_ids": [],
                    "adaptive_event_ids": [],
                    "applicability_scope": [] if len(context_keys) >= 2 else [emotion],
                    "non_applicability_scope": [],
                    "person_effects": [],
                }
            )
    if ProfileSection.RELATIONSHIP_DYNAMICS in sections:
        person_events: dict[str, list[str]] = {}
        for event in events:
            for person_name in _unique_texts(event.fact.who):
                person_events.setdefault(person_name, []).append(event.id)
        repeated_people = sorted(person_events.items(), key=lambda item: len(item[1]), reverse=True)
        if repeated_people and len(repeated_people[0][1]) >= 3:
            person_name, evidence_ids = repeated_people[0]
            candidates.append(
                {
                    "section": ProfileSection.RELATIONSHIP_DYNAMICS.value,
                    "field": "repeated_relationship_contexts",
                    "claim": f"和“{person_name}”有关的经历可能承载着一个值得继续观察的关系主题。",
                    "evidence_event_ids": _unique_texts(evidence_ids),
                    "confidence": PROFILE_FALLBACK_BASE_CONFIDENCE,
                    "scope_type": "conditional",
                    "pattern_valence": "mixed",
                    "counter_evidence_event_ids": [],
                    "objective_stressor_event_ids": [],
                    "adaptive_event_ids": [],
                    "applicability_scope": [person_name],
                    "non_applicability_scope": [],
                    "person_effects": [],
                }
            )
    if ProfileSection.REGULATION_SYSTEM in sections:
        behavior_events: dict[str, list[str]] = {}
        for event in events:
            behavior = _optional_text(event.behavior, 200)
            if behavior:
                behavior_events.setdefault(behavior, []).append(event.id)
        repeated_behaviors = sorted(behavior_events.items(), key=lambda item: len(item[1]), reverse=True)
        if repeated_behaviors and len(repeated_behaviors[0][1]) >= 3:
            behavior, evidence_ids = repeated_behaviors[0]
            evidence_events = [event for event in events if event.id in evidence_ids]
            context_keys = _profile_context_keys(evidence_events)
            candidates.append(
                {
                    "section": ProfileSection.REGULATION_SYSTEM.value,
                    "field": "repeated_regulation_actions",
                    "claim": f"当情绪被触发时，你可能会反复采用“{behavior}”来应对。",
                    "evidence_event_ids": _unique_texts(evidence_ids),
                    "confidence": PROFILE_FALLBACK_BASE_CONFIDENCE,
                    "scope_type": "general" if len(context_keys) >= 2 else "conditional",
                    "pattern_valence": "mixed",
                    "counter_evidence_event_ids": [],
                    "objective_stressor_event_ids": [],
                    "adaptive_event_ids": [],
                    "applicability_scope": [] if len(context_keys) >= 2 else [behavior],
                    "non_applicability_scope": [],
                    "person_effects": [],
                }
            )
    return profile_candidate_payloads({"candidates": candidates}, events, sections)


def _profile_candidate_key(section: ProfileSection | str, field_name: str, claim: str) -> str:
    section_value = section.value if isinstance(section, ProfileSection) else str(section)
    normalized = re.sub(r"\s+", "", claim).lower()
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return f"{section_value}:{field_name.strip().lower()}:{digest}"


def _required_profile_text(value: Any, label: str) -> str:
    result = _optional_text(value, 120)
    if not result:
        raise ValueError(f"{label}不能为空")
    return result


def _find_profile_claim(
    profile: UserDynamicsProfile,
    claim_id: str,
) -> tuple[ProfileSection, ProfileClaim] | None:
    for section in ProfileSection:
        for claim in getattr(profile, section.value):
            if claim.id == claim_id:
                return section, claim
    return None
