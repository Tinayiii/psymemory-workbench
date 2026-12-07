"""Pattern candidate retrieval and explainable evidence orchestration.

The compatibility façade still owns a few presentation details, but this
module owns the reusable pattern seam: per-event neighbour retrieval, pair
evidence construction, and the public proposal command.  Keeping the seam
small lets the local HTTP adapter and future clients share the same gates.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from itertools import combinations
from typing import Any
from uuid import uuid4

from .application_contracts import ApiValidationError
from .embeddings import EmbeddingConfig, embedding_status
from .eligibility import EligibilityPurpose, evaluate
from .enums import (
    DialogueInsightStatus,
    InsightPayloadKind,
    MemoryType,
    PatternCandidateReviewAction,
    PatternStatus,
    PromotionTarget,
    SensitivityLevel,
    VerificationStatus,
)
from .event_features import event_recall_signature, person_features
from .models import (
    DialogueInsight,
    EventMemory,
    PairEvidence,
    PatternBeliefMemory,
    PatternCandidateReview,
    PatternPairAdjudicationReceipt,
    PatternStructure,
    utc_now,
)
from .model_config import load_model_config
from .outbound_gateway import OutboundPolicyError, assert_outbound_policy_snapshot
from .pattern_pair_semantics import (
    MAX_SEMANTIC_PAIRS_PER_CALL,
    SEMANTIC_PAIR_ANALYSIS_VERSION,
    PairSemanticInput,
    PatternPairSemanticJudge,
    apply_semantic_judgment,
)
from .pattern_recall import structure_dimension_matches
from .update01_state import content_fingerprint, result_fingerprint


DEFAULT_MAX_NEIGHBORS_PER_EVENT = 8
# Stored on every generated insight/edge so a rejected pair can be safely
# reconsidered after either source event or the analysis policy changes.
PATTERN_ANALYSIS_VERSION = "pattern-workflow-v2"


class PatternWorkflow:
    """Application seam for cross-event pattern proposals.

    ``proposal_handler`` is injected by the legacy façade during composition.
    The workflow remains the owner of the public action and retrieval/evidence
    policy while the handler can reuse the existing persistence transaction
    until the HTTP compatibility layer is fully migrated.
    """

    def __init__(
        self,
        repository: Any,
        proposal_handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        *,
        max_neighbors_per_event: int = DEFAULT_MAX_NEIGHBORS_PER_EVENT,
        semantic_model_config_loader: Callable[[], Any] = load_model_config,
    ) -> None:
        self.repository = repository
        self._proposal_handler = proposal_handler
        self._service: Any | None = None
        self.max_neighbors_per_event = max(1, int(max_neighbors_per_event))
        self._semantic_model_config_loader = semantic_model_config_loader

    def set_proposal_handler(
        self, handler: Callable[[dict[str, Any]], dict[str, Any]]
    ) -> None:
        self._proposal_handler = handler

    def bind_service(self, service: Any) -> None:
        """Bind the composed product service for persistence dependencies."""

        self._service = service

    def propose_insight_links(
        self,
        payload: dict[str, Any],
        *,
        before_commit: Callable[[Any | None], None] | None = None,
    ) -> dict[str, Any]:
        if self._service is not None:
            return self._propose_insight_links_impl(
                payload,
                before_commit=before_commit,
            )
        if self._proposal_handler is None:
            raise RuntimeError("PatternWorkflow 尚未配置 proposal persistence handler")
        return self._proposal_handler(payload)

    def _propose_insight_links_impl(
        self,
        payload: dict[str, Any],
        *,
        before_commit: Callable[[Any | None], None] | None = None,
    ) -> dict[str, Any]:
        service = self._service
        if service is None:
            raise RuntimeError("PatternWorkflow 尚未绑定 LocalProductService")
        # Import compatibility helpers lazily to avoid a composition cycle.
        from . import local_app as facade
        _required_text = facade._required_text
        _serialize = facade._serialize
        _is_source_chunk = facade._is_source_chunk
        _event_similarity_score = facade._event_similarity_score
        _has_meaningful_pattern_overlap = facade._has_meaningful_pattern_overlap
        _attach_pattern_display_metadata = facade._attach_pattern_display_metadata
        _merge_pattern_structures = facade._merge_pattern_structures
        _pattern_key = facade._pattern_key
        _pattern_cluster_group_key = facade._pattern_cluster_group_key
        _event_label = facade._event_label
        _datetime_sort_key = facade._datetime_sort_key
        _cluster_similarity_note = facade._cluster_similarity_note
        _pattern_display_payload = facade._pattern_display_payload
        _related_counterevidence_events = facade._related_counterevidence_events
        _max_sensitivity = facade._max_sensitivity
        MAX_PATTERN_LINK_PROPOSALS_PER_RUN = facade.MAX_PATTERN_LINK_PROPOSALS_PER_RUN
        MAX_PATTERN_CLUSTER_EVENTS = facade.MAX_PATTERN_CLUSTER_EVENTS
        MIN_PATTERN_LINK_SCORE = facade.MIN_PATTERN_LINK_SCORE
        EmbeddingIndex = facade.EmbeddingIndex
        SchemaPrototypeIndex = facade.SchemaPrototypeIndex
        apply_embedding_assisted_score = facade.apply_embedding_assisted_score
        event_schema_applicability = facade.event_schema_applicability
        event_projection_applicability = facade.event_projection_applicability
        should_skip_maladaptive_link = facade.should_skip_maladaptive_link
        has_semantic_pattern = facade.has_semantic_pattern
        pattern_stability_score = facade.pattern_stability_score
        cluster_confidence = facade.cluster_confidence
        event_similarity_metrics = facade.event_similarity_metrics
        _canonical_signal_values = facade._canonical_signal_values
        MemoryType = facade.MemoryType
        MemoryOrigin = facade.MemoryOrigin
        EdgeType = facade.EdgeType
        EdgeStatus = facade.EdgeStatus
        InsightPayloadKind = facade.InsightPayloadKind
        PromotionTarget = facade.PromotionTarget
        InsightDecision = facade.InsightDecision
        DialogueInsight = facade.DialogueInsight
        Edge = facade.Edge
        utc_now = facade.utc_now
        repository = service.repository
        user_id = _required_text(payload, "user_id", 100)
        pair_match_mode = str(payload.get("pair_match_mode") or "local").strip().lower()
        if pair_match_mode not in {"local", "semantic"}:
            raise ApiValidationError(
                "pair_match_mode 只能是 local 或 semantic",
                code="invalid_pair_match_mode",
            )
        analysis_version = (
            SEMANTIC_PAIR_ANALYSIS_VERSION
            if pair_match_mode == "semantic"
            else PATTERN_ANALYSIS_VERSION
        )
        pair_match_policy = None
        pair_match_model_config = None
        if pair_match_mode == "semantic":
            pair_match_model_config = self._semantic_model_config_loader()
            pair_match_policy = service.outbound_gateway.policy_profile(
                user_id,
                model_config=pair_match_model_config,
            )
            assert_outbound_policy_snapshot(
                payload.get("_expected_pair_match_policy"),
                pair_match_policy.public_dict(),
                label="同一模式语义比较",
            )
        raw_seed_ids = payload.get("event_ids")
        seed_event_ids = {
            str(value).strip()
            for value in (raw_seed_ids if isinstance(raw_seed_ids, list) else [])
            if str(value).strip()
        }
        refresh_embedding_config = getattr(
            service.embedding_service,
            "refresh_managed_config",
            None,
        )
        embedding_config = (
            refresh_embedding_config()
            if callable(refresh_embedding_config)
            else service.embedding_service.config
        )
        embedding_policy = _embedding_policy_payload(service, user_id)
        assert_outbound_policy_snapshot(
            payload.get("_expected_embedding_policy"),
            embedding_policy,
            label="规律发现",
        )
        events = [
            item
            for item in service.repository.list_memories(user_id, MemoryType.EVENT)
            if isinstance(item, EventMemory)
            and not _is_source_chunk(item)
            and evaluate(
                item,
                EligibilityPurpose.RECALL,
                user_id=user_id,
                repository=repository,
            ).eligible
        ]
        if len(events) < 2:
            return {
                "created_count": 0,
                "auto_confirmed_count": 0,
                "review_count": 0,
                "auto_confirmed_edges": [],
                "edges": [],
                "insights": [],
                "embedding_policy": embedding_policy,
                "embedding_status": "not_needed",
                "embedding_operation_id": None,
                "pair_match": {
                    "mode": pair_match_mode,
                    "shortlisted_pair_count": 0,
                    "eligible_pair_count": 0,
                    "adjudicated_pair_count": 0,
                    "embedding_recall_threshold": (
                        embedding_config.semantic_recall_threshold
                        if pair_match_mode == "semantic"
                        else None
                    ),
                },
                "message": "至少需要 2 个有效事件才能生成跨事件模式候选",
            }
        explicit_consent = bool(payload.get("explicit_consent", False))
        embedding_operation_id = str(payload.get("embedding_operation_id") or uuid4())
        embedding_allowed, embedding_block_reason = service._embedding_outbound_allowed(
            user_id,
            events,
            explicit_consent,
        )
        if embedding_allowed:
            embedding_index = service.embedding_service.ensure_event_pattern_embeddings(
                user_id=user_id,
                events=events,
                explicit_consent=explicit_consent,
                operation_id=embedding_operation_id,
            )
            prototype_index = service.embedding_service.ensure_schema_prototype_embeddings(
                user_id=user_id,
                operation_id=embedding_operation_id,
            )
            emotion_embedding_index = service.embedding_service.ensure_emotion_fallback_embeddings(
                user_id=user_id,
                events=events,
                explicit_consent=explicit_consent,
                operation_id=embedding_operation_id,
            )
            repository.merge_outbound_audit_operation(
                user_id,
                embedding_operation_id,
                purpose="pattern_recall_embedding",
                source_purposes=(
                    "event_pattern_embedding",
                    "schema_prototype_embedding",
                    "emotion_fallback_embedding",
                ),
                source_count_purpose="event_pattern_embedding",
            )
        else:
            blocked_snapshot_payload = {
                "blocked_reason": embedding_block_reason,
                "event_ids": sorted(event.id for event in events),
                "event_versions": {
                    event.id: pattern_event_version(event) for event in events
                },
                "model": str(getattr(embedding_config, "model", "") or ""),
                "operation_id": embedding_operation_id,
                "policy_version": (
                    embedding_policy.get("policy_version")
                    if isinstance(embedding_policy, dict)
                    else None
                ),
                "provider": str(getattr(embedding_config, "provider", "") or ""),
                "user_id": user_id,
            }
            blocked_snapshot_sha256 = hashlib.sha256(
                json.dumps(
                    blocked_snapshot_payload,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            blocked_at = utc_now().isoformat()
            repository.write_outbound_audit(
                user_id=user_id,
                purpose="pattern_recall_embedding",
                payload_sha256=blocked_snapshot_sha256,
                redactions=["no_raw_text_logged"],
                approved=False,
                blocked_reason=embedding_block_reason,
                provider=str(getattr(embedding_config, "provider", "") or ""),
                model=str(getattr(embedding_config, "model", "") or ""),
                source_count=len(events),
                policy_version=(
                    embedding_policy.get("policy_version")
                    if isinstance(embedding_policy, dict)
                    else None
                ),
                status="blocked",
                started_at=blocked_at,
                completed_at=blocked_at,
                operation_id=embedding_operation_id,
                operation_snapshot_sha256=blocked_snapshot_sha256,
            )
            # Keep local symbolic recall available, but never initialize a
            # provider call merely because this endpoint was invoked.
            embedding_index = EmbeddingIndex(
                model=embedding_config.model,
                enabled=False,
                error=embedding_block_reason,
                operation_id=embedding_operation_id,
            )
            prototype_index = SchemaPrototypeIndex(
                model=embedding_config.model,
                enabled=False,
                error=embedding_block_reason,
                operation_id=embedding_operation_id,
            )
            emotion_embedding_index = EmbeddingIndex(
                model=embedding_config.model,
                embedding_type="emotion_fallback_signature",
                enabled=False,
                error=embedding_block_reason,
                operation_id=embedding_operation_id,
            )
        embedding_status_value = embedding_status(
            embedding_index,
            prototype_index,
            emotion_embedding_index,
        )
        schema_shortlist_by_event = {
            event.id: prototype_index.shortlist(
                embedding_index.vectors.get(event.id),
                threshold=embedding_config.schema_prototype_threshold,
                top_k=embedding_config.schema_prototype_top_k,
            )
            for event in events
        }
        display_applicability_by_event = {
            event.id: event_schema_applicability(
                event,
                schema_candidates=schema_shortlist_by_event[event.id],
            )
            for event in events
        }
        # Candidate filtering and evidence promotion use only the canonical
        # fact/experience projection for new-store events.  Keep the richer
        # event-level classification only as explainability metadata.
        applicability_by_event = {
            event.id: (
                event_projection_applicability(event)
                if event.origin != MemoryOrigin.LEGACY
                else display_applicability_by_event[event.id]
            )
            for event in events
        }
        existing_edges = repository.list_edges(user_id, include_rejected=True)
        existing_by_pair: dict[tuple[str, str], list[Any]] = {}
        for edge in existing_edges:
            if (
                edge.edge_type == EdgeType.SAME_PATTERN
                and edge.status in {EdgeStatus.PROPOSED, EdgeStatus.CONFIRMED, EdgeStatus.REJECTED}
            ):
                existing_by_pair.setdefault(
                    tuple(sorted((edge.source_id, edge.target_id))),
                    [],
                ).append(edge)

        # The edge table is intentionally unique by event pair, so rejected
        # candidates may later be upserted in place.  Keep the independent
        # audit rows alongside edge-derived history to recover decisions even
        # after a candidate edge is retired or refreshed.
        review_reader = getattr(repository, "list_pattern_candidate_reviews", None)
        candidate_reviews = review_reader(user_id) if callable(review_reader) else []
        adjudication_reader = getattr(
            repository,
            "list_pattern_pair_adjudications",
            None,
        )
        prior_pair_adjudications = (
            adjudication_reader(user_id, analysis_version=analysis_version)
            if callable(adjudication_reader)
            else []
        )
        adjudicated_pair_fingerprints = {
            str(receipt.pair_fingerprint)
            for receipt in prior_pair_adjudications
            if str(receipt.analysis_version) == analysis_version
        }
        rejected_history = _pattern_candidate_history(
            existing_edges,
            candidate_reviews,
            action=PatternCandidateReviewAction.REJECTED.value,
        )
        confirmed_history = _pattern_candidate_history(
            existing_edges,
            candidate_reviews,
            action=PatternCandidateReviewAction.CONFIRMED.value,
        )

        def pair_is_blocked(left: EventMemory, right: EventMemory) -> bool:
            """Skip active links, but only skip rejected links if still current."""

            key = tuple(sorted((left.id, right.id)))
            current_fingerprint = _pair_fingerprint(left, right)
            if current_fingerprint in adjudicated_pair_fingerprints:
                return True
            for edge in existing_by_pair.get(key, []):
                if edge.status in {EdgeStatus.PROPOSED, EdgeStatus.CONFIRMED}:
                    return True
                if edge.status != EdgeStatus.REJECTED:
                    continue
                if edge.properties.get("analysis_version") != analysis_version:
                    continue
                if edge.properties.get("pair_fingerprint") == current_fingerprint:
                    return True
                pair_evidence = edge.properties.get("pair_evidence")
                if isinstance(pair_evidence, list) and any(
                    isinstance(item, dict)
                    and item.get("pair_fingerprint") == current_fingerprint
                    and {item.get("left_event_id"), item.get("right_event_id")} == set(key)
                    for item in pair_evidence
                ):
                    return True
            for review in candidate_reviews:
                if (
                    _review_action_value(getattr(review, "action", ""))
                    != PatternCandidateReviewAction.REJECTED.value
                    or str(getattr(review, "pair_fingerprint", "")) != current_fingerprint
                ):
                    continue
                if str(getattr(review, "analysis_version", "")) == analysis_version:
                    return True
            return False
        clusters: dict[str, dict[str, Any]] = {}
        evaluated_pair_evidence: dict[str, dict[str, Any]] = {}
        candidate_pairs = [
            (left, right)
            for left, right in service.pattern_workflow.retrieve_candidate_pairs(
                events,
                schema_shortlist_by_event=schema_shortlist_by_event,
                embedding_index=embedding_index,
                embedding_config=embedding_config,
                semantic_recall_threshold=(
                    embedding_config.semantic_recall_threshold
                    if pair_match_mode == "semantic"
                    else None
                ),
            )
            if (not seed_event_ids or {left.id, right.id} & seed_event_ids)
            and not pair_is_blocked(left, right)
        ]
        pair_match_metadata: dict[str, Any] = {
            "mode": pair_match_mode,
            "shortlisted_pair_count": len(candidate_pairs),
            "eligible_pair_count": len(candidate_pairs),
            "requested_pair_count": 0,
            "adjudicated_pair_count": 0,
            "pair_limit": MAX_SEMANTIC_PAIRS_PER_CALL,
            "source_scope": "event_projection",
            "analysis_version": analysis_version,
            "embedding_recall_threshold": (
                embedding_config.semantic_recall_threshold
                if pair_match_mode == "semantic"
                else None
            ),
            "embedding_recall_policy": (
                "floor_then_per_event_top_k"
                if pair_match_mode == "semantic"
                else None
            ),
            "outbound_summary": None,
        }
        semantic_judgments: dict[str, Any] = {}
        pair_adjudication_receipts: list[PatternPairAdjudicationReceipt] = []
        pair_match_operation_id: str | None = None
        if pair_match_mode == "semantic":
            model_eligible_statuses = {
                VerificationStatus.USER_CONFIRMED,
                VerificationStatus.USER_CORRECTED,
            }
            eligible_pairs = [
                (left, right)
                for left, right in candidate_pairs
                if left.verification_status in model_eligible_statuses
                and right.verification_status in model_eligible_statuses
                and left.sensitivity != SensitivityLevel.TRAUMA
                and right.sensitivity != SensitivityLevel.TRAUMA
            ]
            pair_match_metadata["eligible_pair_count"] = len(eligible_pairs)
            candidate_pairs = eligible_pairs[:MAX_SEMANTIC_PAIRS_PER_CALL]
            pair_match_metadata["requested_pair_count"] = len(candidate_pairs)
            if candidate_pairs:
                pair_match_operation_id = str(uuid4())
                semantic_inputs = [
                    PairSemanticInput.from_events(
                        pair_id=f"pair:{_pair_fingerprint(left, right)}",
                        left=left,
                        right=right,
                    )
                    for left, right in candidate_pairs
                ]
                source_ids = _unique_texts(
                    [
                        event.id
                        for left, right in candidate_pairs
                        for event in (left, right)
                    ]
                )
                known_names = [
                    str(value).strip()
                    for value in (
                        payload.get("known_names")
                        if isinstance(payload.get("known_names"), list)
                        else []
                    )[:20]
                    if str(value).strip()
                ]
                try:
                    raw_judgments, prepared = service.outbound_gateway.send_chat(
                        user_id,
                        PatternPairSemanticJudge.messages(semantic_inputs),
                        sensitivity=_max_sensitivity(
                            *[
                                event.sensitivity
                                for left, right in candidate_pairs
                                for event in (left, right)
                            ]
                        ),
                        purpose="pattern_pair_semantic",
                        source_ids=source_ids,
                        known_names=known_names,
                        model_config=pair_match_model_config,
                        policy_profile=pair_match_policy,
                    )
                except OutboundPolicyError as exc:
                    raise ApiValidationError(
                        "同一模式语义比较已阻断：" + str(exc),
                        code=exc.code,
                    ) from exc
                sent_inputs = PatternPairSemanticJudge.inputs_from_messages(
                    prepared.adapter_messages,
                    originals=semantic_inputs,
                )
                semantic_judgments = PatternPairSemanticJudge.parse_response(
                    raw_judgments,
                    inputs=sent_inputs,
                )
                pair_adjudication_receipts = [
                    PatternPairAdjudicationReceipt(
                        user_id=user_id,
                        operation_id=pair_match_operation_id,
                        analysis_version=analysis_version,
                        pair_fingerprint=_pair_fingerprint(left, right),
                        decision=judgment.pair_verdict,
                        reason=_semantic_adjudication_reason(judgment),
                    )
                    for left, right in candidate_pairs
                    if (
                        judgment := semantic_judgments.get(
                            f"pair:{_pair_fingerprint(left, right)}"
                        )
                    ) is not None
                    and judgment.pair_verdict is not None
                ]
                pair_match_metadata.update(
                    {
                        "adjudicated_pair_count": len(semantic_judgments),
                        "operation_id": pair_match_operation_id,
                        "outbound_summary": prepared.summary(status="completed"),
                    }
                )
        # A full all-pairs structural comparison is expensive: with 200 events it
        # runs the detailed text matcher more than 20,000 times on the request
        # thread.  Rank cheap, precomputed signals first, then apply the complete
        # matcher only to the most promising pairs.  This keeps the manual action
        # interactive without changing the confirmation gate for evaluated pairs.
        for left, right in candidate_pairs:
                score, reasons, pattern_structure = _event_similarity_score(
                    left,
                    right,
                    schema_shortlist_by_event=schema_shortlist_by_event,
                )
                semantic_score = embedding_index.similarity(left.id, right.id)
                emotion_semantic_score = emotion_embedding_index.similarity(left.id, right.id)
                score, reasons, pattern_structure, emotion_score, structure_level = apply_embedding_assisted_score(
                    base_score=score,
                    reasons=reasons,
                    pattern_structure=pattern_structure,
                    left=left,
                    right=right,
                    semantic_score=semantic_score,
                    emotion_semantic_score=emotion_semantic_score,
                    config=embedding_config,
                )
                semantic_result = _semantic_pair_result(
                    pair_match_mode=pair_match_mode,
                    semantic_judgments=semantic_judgments,
                    left=left,
                    right=right,
                    pattern_structure=pattern_structure,
                    reasons=reasons,
                    structure_level=structure_level,
                )
                if semantic_result is None:
                    continue
                (
                    pattern_structure,
                    reasons,
                    structure_level,
                    semantic_pair_candidate,
                ) = semantic_result
                pair_evidence = service.pattern_workflow.build_pair_evidence(
                    left,
                    right,
                    pattern_structure=pattern_structure,
                    display_reasons=reasons,
                    embedding_similarity=semantic_score,
                    emotion_similarity=emotion_score,
                    schema_shortlist_by_event=schema_shortlist_by_event,
                )
                pattern_structure["pair_evidence"] = [pair_evidence.model_dump(mode="json")]
                evaluated_pair_evidence[pair_evidence.pair_id] = pair_evidence.model_dump(mode="json")
                has_symbolic_overlap = _has_meaningful_pattern_overlap(pattern_structure)
                if should_skip_maladaptive_link(
                    applicability_by_event[left.id],
                    applicability_by_event[right.id],
                    has_symbolic_overlap=has_symbolic_overlap,
                ):
                    pair_evidence = pair_evidence.model_copy(
                        update={
                            "display_reasons": [
                                *pair_evidence.display_reasons,
                                "现实压力/适应性边界门槛排除",
                            ]
                        }
                    )
                    evaluated_pair_evidence[pair_evidence.pair_id] = pair_evidence.model_dump(mode="json")
                    continue
                semantic_candidate = semantic_pair_candidate or has_semantic_pattern(
                    pattern_structure=pattern_structure,
                    semantic_score=semantic_score,
                    config=embedding_config,
                )
                if structure_level not in {"candidate", "strong"}:
                    continue
                if score < MIN_PATTERN_LINK_SCORE and not semantic_candidate:
                    continue
                if not has_symbolic_overlap and not semantic_candidate:
                    continue
                pattern_structure["semantic_score"] = semantic_score
                pattern_structure["emotion_similarity"] = emotion_score
                metrics = event_similarity_metrics(
                    left,
                    right,
                    raw_score=score,
                    pattern_structure=pattern_structure,
                    canonical_signal_values=_canonical_signal_values,
                )
                # Keep schema/mode labels as explainability metadata only.
                # They are attached after the projection-based score and are
                # never consulted by candidate ranking or confidence scoring.
                pattern_structure = _attach_pattern_display_metadata(
                    pattern_structure,
                    left,
                    right,
                    schema_shortlist_by_event,
                )
                pattern_key = _pattern_key(pattern_structure, reasons)
                cluster_key = _pattern_cluster_group_key(pattern_key, pattern_structure)
                cluster = clusters.setdefault(
                    cluster_key,
                    {
                        "pattern_key": pattern_key,
                        "pattern_keys": [],
                        "pairs": [],
                        "events": {},
                        "reasons": [],
                        "structures": [],
                        "score_total": 0,
                        "score_max": 0,
                        "weighted_score_total": 0.0,
                        "weighted_score_max": 0.0,
                        "pair_evidence_records": {},
                    },
                )
                cluster["pattern_keys"].append(pattern_key)
                cluster["pairs"].append((score, metrics["weighted_score"], left.id, right.id))
                cluster["events"][left.id] = left
                cluster["events"][right.id] = right
                cluster["reasons"].extend(reasons)
                cluster["structures"].append(pattern_structure)
                cluster["pair_evidence_records"][pair_evidence.pair_id] = pair_evidence.model_dump(mode="json")
                cluster["score_total"] += score
                cluster["score_max"] = max(cluster["score_max"], score)
                cluster["weighted_score_total"] += metrics["weighted_score"]
                cluster["weighted_score_max"] = max(cluster["weighted_score_max"], metrics["weighted_score"])

        ranked_clusters = [
            cluster
            for cluster in clusters.values()
            if len(cluster["events"]) >= 2 and cluster["pairs"]
        ]
        ranked_clusters.sort(
            key=lambda cluster: (
                cluster["weighted_score_max"],
                cluster["score_max"],
                len(cluster["events"]),
                max(_datetime_sort_key(event.updated_at) for event in cluster["events"].values()),
            ),
            reverse=True,
        )

        auto_confirmed: list[Edge] = []
        proposed: list[Edge] = []
        proposed_insights: list[DialogueInsight] = []
        proposed_review_rows: list[PatternCandidateReview] = []
        batch_memories: list[DialogueInsight] = []
        batch_edges: list[Edge] = []
        batch_reviews: list[PatternCandidateReview] = []
        review_cluster_count = 0
        for cluster in ranked_clusters:
            if review_cluster_count >= MAX_PATTERN_LINK_PROPOSALS_PER_RUN:
                break

            events_by_id: dict[str, EventMemory] = cluster["events"]
            pair_counts: dict[str, int] = {event_id: 0 for event_id in events_by_id}
            for _, _, left_id, right_id in cluster["pairs"]:
                pair_counts[left_id] = pair_counts.get(left_id, 0) + 1
                pair_counts[right_id] = pair_counts.get(right_id, 0) + 1
            anchor = max(
                events_by_id.values(),
                key=lambda event: (pair_counts.get(event.id, 0), _datetime_sort_key(event.updated_at)),
            )
            members = [
                event
                for event in sorted(
                    events_by_id.values(),
                    key=lambda item: _datetime_sort_key(item.updated_at),
                    reverse=True,
                )
                if event.id != anchor.id
            ][: MAX_PATTERN_CLUSTER_EVENTS - 1]
            edge_specs: list[tuple[EventMemory, EventMemory, int, list[str], dict[str, Any], dict[str, float]]] = []
            for member in members:
                if pair_is_blocked(anchor, member):
                    continue
                score, reasons, pattern_structure = _event_similarity_score(
                    anchor,
                    member,
                    schema_shortlist_by_event=schema_shortlist_by_event,
                )
                semantic_score = embedding_index.similarity(anchor.id, member.id)
                emotion_semantic_score = emotion_embedding_index.similarity(anchor.id, member.id)
                score, reasons, pattern_structure, emotion_score, structure_level = apply_embedding_assisted_score(
                    base_score=score,
                    reasons=reasons,
                    pattern_structure=pattern_structure,
                    left=anchor,
                    right=member,
                    semantic_score=semantic_score,
                    emotion_semantic_score=emotion_semantic_score,
                    config=embedding_config,
                )
                semantic_result = _semantic_pair_result(
                    pair_match_mode=pair_match_mode,
                    semantic_judgments=semantic_judgments,
                    left=anchor,
                    right=member,
                    pattern_structure=pattern_structure,
                    reasons=reasons,
                    structure_level=structure_level,
                )
                if semantic_result is None:
                    continue
                (
                    pattern_structure,
                    reasons,
                    structure_level,
                    semantic_pair_candidate,
                ) = semantic_result
                pair_evidence = service.pattern_workflow.build_pair_evidence(
                    anchor,
                    member,
                    pattern_structure=pattern_structure,
                    display_reasons=reasons,
                    embedding_similarity=semantic_score,
                    emotion_similarity=emotion_score,
                    schema_shortlist_by_event=schema_shortlist_by_event,
                )
                pattern_structure["pair_evidence"] = [pair_evidence.model_dump(mode="json")]
                evaluated_pair_evidence[pair_evidence.pair_id] = pair_evidence.model_dump(mode="json")
                has_symbolic_overlap = _has_meaningful_pattern_overlap(pattern_structure)
                if should_skip_maladaptive_link(
                    applicability_by_event[anchor.id],
                    applicability_by_event[member.id],
                    has_symbolic_overlap=has_symbolic_overlap,
                ):
                    pair_evidence = pair_evidence.model_copy(
                        update={
                            "display_reasons": [
                                *pair_evidence.display_reasons,
                                "现实压力/适应性边界门槛排除",
                            ]
                        }
                    )
                    evaluated_pair_evidence[pair_evidence.pair_id] = pair_evidence.model_dump(mode="json")
                    continue
                semantic_candidate = semantic_pair_candidate or has_semantic_pattern(
                    pattern_structure=pattern_structure,
                    semantic_score=semantic_score,
                    config=embedding_config,
                )
                if structure_level not in {"candidate", "strong"}:
                    continue
                if score < MIN_PATTERN_LINK_SCORE and not semantic_candidate:
                    continue
                if not has_symbolic_overlap and not semantic_candidate:
                    continue
                pattern_structure["semantic_score"] = semantic_score
                pattern_structure["emotion_similarity"] = emotion_score
                metrics = event_similarity_metrics(
                    anchor,
                    member,
                    raw_score=score,
                    pattern_structure=pattern_structure,
                    canonical_signal_values=_canonical_signal_values,
                )
                pattern_structure = _attach_pattern_display_metadata(
                    pattern_structure,
                    anchor,
                    member,
                    schema_shortlist_by_event,
                )
                edge_specs.append((anchor, member, score, reasons, pattern_structure, metrics))
            if not edge_specs:
                continue

            involved_events = [anchor] + [spec[1] for spec in edge_specs]
            event_ids = [event.id for event in involved_events]
            event_labels = [_event_label(event) for event in involved_events]
            cluster_fingerprint_value = cluster_fingerprint(cluster["pattern_key"], event_ids)
            rejected_contexts = _matching_pattern_history(
                rejected_history,
                event_ids=event_ids,
                pattern_key=cluster["pattern_key"],
                cluster_fingerprint=cluster_fingerprint_value,
            )
            confirmed_contexts = _matching_pattern_history(
                confirmed_history,
                event_ids=event_ids,
                pattern_key=cluster["pattern_key"],
                cluster_fingerprint=cluster_fingerprint_value,
            )
            # A confirmed cluster is a user-owned conclusion, not a new
            # candidate.  This cluster-level guard also covers a later recall
            # run that finds one extra pair around the already-confirmed set.
            if confirmed_contexts and not _confirmed_cluster_extension_allowed(
                confirmed_contexts,
                current_event_ids=event_ids,
                pair_evidence_records=list(cluster.get("pair_evidence_records", {}).values()),
            ):
                continue
            reconsideration = _reconsideration_for_cluster(
                rejected_contexts,
                current_event_ids=event_ids,
                current_event_versions={
                    event.id: pattern_event_version(event) for event in involved_events
                },
                pair_evidence_records=list(cluster.get("pair_evidence_records", {}).values()),
                current_analysis_version=analysis_version,
            )
            if rejected_contexts and reconsideration is None:
                # This is either an unchanged rejection or a new event that
                # does not have two hard-gated links back to the old cluster.
                continue
            reasons = _unique_texts(
                [
                    reason
                    for spec in edge_specs
                    for reason in spec[3]
                ]
            )
            pattern_structure = _merge_pattern_structures([spec[4] for spec in edge_specs])
            cluster_score = round(sum(spec[2] for spec in edge_specs) / len(edge_specs))
            weighted_score = round(sum(spec[5]["weighted_score"] for spec in edge_specs) / len(edge_specs), 2)
            confidence = cluster_confidence(
                event_count=len(event_ids),
                edge_confidences=[spec[5]["confidence"] for spec in edge_specs],
                event_confidences=[event.confidence or 0.5 for event in involved_events],
            )
            similarity_note = _cluster_similarity_note(reasons, pattern_structure)
            display_payload = _pattern_display_payload(pattern_structure)
            semantic_scores = [
                float(spec[4]["semantic_score"])
                for spec in edge_specs
                if spec[4].get("semantic_score") is not None
            ]
            emotion_scores = [float(spec[4].get("emotion_similarity", 0.0)) for spec in edge_specs]
            nearby_counterevents = _related_counterevidence_events(
                evidence_events=involved_events,
                all_events=events,
                applicability_by_event=applicability_by_event,
                schema_shortlist_by_event=schema_shortlist_by_event,
                embedding_index=embedding_index,
                embedding_config=embedding_config,
            )
            stability_events = [*involved_events, *nearby_counterevents]
            stability = pattern_stability_score(
                events=stability_events,
                pattern_structure=pattern_structure,
                semantic_scores=semantic_scores,
                edge_confidences=[spec[5]["confidence"] for spec in edge_specs],
                applicability={
                    event.id: applicability_by_event[event.id]
                    for event in stability_events
                },
            )
            embedding_assisted = bool(semantic_scores)
            positive_evidence_ids = set(stability["positive_evidence_event_ids"])
            common_properties = {
                "source": "manual_insight_class_scan",
                "analysis_version": analysis_version,
                "cluster_fingerprint": cluster_fingerprint_value,
                "event_versions": {
                    event.id: pattern_event_version(event)
                    for event in involved_events
                },
                "similarity_note": similarity_note,
                "pattern_structure": pattern_structure,
                **display_payload,
                "candidate_cluster_event_ids": event_ids,
                "evidence_event_ids": stability["positive_evidence_event_ids"],
                "evidence_event_labels": [
                    _event_label(event)
                    for event in stability_events
                    if event.id in positive_evidence_ids
                ],
                "boundary_event_ids": stability["counterevidence_event_ids"],
                "reasons": reasons,
                "pattern_key": cluster["pattern_key"],
                "merged_pattern_keys": _unique_texts(cluster.get("pattern_keys", []))[:12],
                "score": cluster_score,
                "raw_score": cluster_score,
                "weighted_score": weighted_score,
                "confidence": confidence,
                "cluster_size": len(event_ids),
                "cluster_method": "embedding_assisted" if embedding_assisted else "pattern_class_first",
                "anchor_event_id": anchor.id,
                "semantic_score": round(sum(semantic_scores) / len(semantic_scores), 3) if semantic_scores else None,
                "emotion_similarity": round(sum(emotion_scores) / len(emotion_scores), 3) if emotion_scores else None,
                "embedding_type": embedding_index.embedding_type if embedding_assisted else None,
                "embedding_provider": (
                    embedding_policy.get("provider") if embedding_policy else None
                ),
                "embedding_model": embedding_index.model if embedding_assisted else None,
                "embedding_status": embedding_status_value,
                "embedding_error": embedding_index.error,
                "schema_prototype_error": prototype_index.error,
                "emotion_embedding_error": emotion_embedding_index.error,
                "schema_shortlists": {
                    event.id: schema_shortlist_by_event[event.id]
                    for event in stability_events
                },
                "auto_confirm_allowed": False,
                "schema_applicability": {
                    event.id: display_applicability_by_event[event.id]
                    for event in stability_events
                },
                "pattern_stability_score": stability["score"],
                "stable_pattern_gate": stability["gate"],
                "eligible_for_pattern_memory": stability["eligible_for_pattern_memory"],
                "evidence_event_count": stability["evidence_event_count"],
                "positive_evidence_count": stability["positive_evidence_count"],
                "counterevidence_count": stability["counterevidence_count"],
                "positive_evidence_weight": stability["positive_evidence_weight"],
                "counterevidence_weight": stability["counterevidence_weight"],
                "counterevidence_ratio": stability["counterevidence_ratio"],
                "positive_evidence_event_ids": stability["positive_evidence_event_ids"],
                "counterevidence_event_ids": stability["counterevidence_event_ids"],
                "stability_reasons": stability["reasons"],
                "pair_evidence": list(cluster.get("pair_evidence_records", {}).values()),
                "previously_rejected": bool(rejected_contexts),
                "reconsideration_reason": (
                    reconsideration["reason"] if reconsideration else None
                ),
                "reconsideration_event_ids": (
                    reconsideration["event_ids"] if reconsideration else []
                ),
                "previous_rejection_insight_ids": _unique_texts(
                    [str(item.get("insight_id") or "") for item in rejected_contexts]
                ),
                "previous_rejection_history": [
                    _history_for_display(item) for item in rejected_contexts[:8]
                ],
            }
            if review_cluster_count >= MAX_PATTERN_LINK_PROPOSALS_PER_RUN:
                continue
            insight = DialogueInsight(
                user_id=user_id,
                payload_kind=InsightPayloadKind.PATTERN,
                content=(
                    f"这些事件可能属于同一类模式：{similarity_note} "
                    f"涉及事件：{' / '.join(event_labels)}。"
                    "想请你确认：这组事件对你来说像同一种反复出现的结构吗？"
                ),
                source_event_ids=event_ids,
                sensitivity=_max_sensitivity(*(event.sensitivity for event in involved_events)),
                metadata={
                    "promotion_target": PromotionTarget.EDGE.value,
                    "edge_type": EdgeType.SAME_PATTERN.value,
                    **common_properties,
                },
            )
            pending_edges: list[Edge] = []
            for left, right, score, _, _, metrics in edge_specs:
                edge = Edge(
                    user_id=user_id,
                    source_id=left.id,
                    target_id=right.id,
                    edge_type=EdgeType.SAME_PATTERN,
                    status=EdgeStatus.PROPOSED,
                    confidence=metrics["confidence"],
                    properties={
                        **common_properties,
                        **metrics,
                        "pair_fingerprint": _pair_fingerprint(left, right),
                        "label": "候选模式类",
                        "created_from": insight.id,
                        "confirmation": "needs_review",
                    },
                )
                pending_edges.append(edge)
            if not pending_edges:
                continue
            # The insight and all of its SAME_PATTERN projections must become
            # visible together.  SQLiteMemoryStore implements this as one
            # transaction, so a failed edge write cannot leave an orphaned
            # pending insight or a partially persisted cluster.
            review_action = (
                PatternCandidateReviewAction.REPROPOSED
                if rejected_contexts
                else PatternCandidateReviewAction.PROPOSED
            )
            candidate_review_rows = [
                PatternCandidateReview(
                    user_id=user_id,
                    insight_id=insight.id,
                    action=review_action,
                    event_versions={
                        event.id: pattern_event_version(event) for event in involved_events
                    },
                    analysis_version=analysis_version,
                    pair_fingerprint=_pair_fingerprint(left, right),
                    cluster_fingerprint=cluster_fingerprint_value,
                    reconsideration_reason=(
                        reconsideration["reason"] if reconsideration else None
                    ),
                )
                for left, right, *_ in edge_specs
            ]
            batch_memories.append(insight)
            batch_edges.extend(pending_edges)
            batch_reviews.extend(candidate_review_rows)
            proposed_review_rows.extend(candidate_review_rows)
            proposed.extend(pending_edges)
            for edge in pending_edges:
                existing_by_pair.setdefault(
                    tuple(sorted((edge.source_id, edge.target_id))),
                    [],
                ).append(edge)
            proposed_insights.append(insight)
            review_cluster_count += 1
        if (
            batch_memories
            or batch_edges
            or batch_reviews
            or pair_adjudication_receipts
        ):
            repository.save_memory_edge_transaction(
                memories=batch_memories,
                edges=batch_edges,
                pattern_candidate_reviews=batch_reviews,
                pattern_pair_adjudications=pair_adjudication_receipts,
                before_write=before_commit,
            )
        return {
            "created_count": len(auto_confirmed) + len(proposed),
            "auto_confirmed_count": len(auto_confirmed),
            "review_count": len(proposed_insights),
            "auto_confirmed_edges": [_serialize(item) for item in auto_confirmed],
            "edges": [_serialize(item) for item in proposed],
            "insights": [_serialize(item) for item in proposed_insights],
            "pair_evidence": list(evaluated_pair_evidence.values()),
            "pair_match": {
                **pair_match_metadata,
                "outbound_policy": (
                    pair_match_policy.public_dict()
                    if pair_match_policy is not None
                    else None
                ),
            },
            "candidate_reviews": [
                item.model_dump(mode="json") for item in proposed_review_rows
            ],
            "pair_adjudication_receipts": [
                item.model_dump(mode="json") for item in pair_adjudication_receipts
            ],
            "embedding_policy": embedding_policy,
            "embedding_status": embedding_status_value,
            "embedding_operation_id": embedding_operation_id,
            "message": (
                f"已生成 {len(proposed_insights)} 个待确认模式候选；"
                + (
                    "语义判断只参与候选筛选，不会自动确认长期模式"
                    if pair_match_mode == "semantic"
                    else "embedding 只参与召回，不会自动确认长期模式"
                )
            ),
        }

    def reconcile_confirmed_patterns(
        self,
        payload: dict[str, Any],
        *,
        before_commit: Callable[[Any | None], None] | None = None,
    ) -> dict[str, Any]:
        """Refresh confirmed evidence and stage material changes for review."""

        service = self._service
        if service is None:
            raise RuntimeError("PatternWorkflow 尚未绑定 LocalProductService")
        from . import local_app as facade

        user_id = facade._required_text(payload, "user_id", 100)
        raw_pattern_ids = payload.get("pattern_ids")
        pattern_ids = {
            str(value).strip()
            for value in (raw_pattern_ids if isinstance(raw_pattern_ids, list) else [])
            if str(value).strip()
        }
        raw_seed_ids = payload.get("seed_memory_ids")
        seed_ids = {
            str(value).strip()
            for value in (raw_seed_ids if isinstance(raw_seed_ids, list) else [])
            if str(value).strip()
        }
        repository = service.repository
        pending_candidates = {
            (
                str(item.metadata.get("reconciles_pattern_id") or ""),
                str(item.metadata.get("result_fingerprint") or ""),
            )
            for item in repository.list_memories(
                user_id,
                MemoryType.DIALOGUE_INSIGHT,
            )
            if isinstance(item, DialogueInsight)
            and item.payload_kind == InsightPayloadKind.PATTERN
            and item.status
            in {DialogueInsightStatus.PENDING, DialogueInsightStatus.EDITING}
        }
        updates: list[PatternBeliefMemory] = []
        candidates: list[DialogueInsight] = []
        evidence_refreshed = 0
        insufficient = 0
        material_changes = 0
        existing_pending = 0
        for pattern in repository.list_memories(
            user_id,
            MemoryType.PATTERN_BELIEF,
        ):
            if (
                not isinstance(pattern, PatternBeliefMemory)
                or pattern.status == PatternStatus.RETIRED
                or pattern.verification_status
                not in {
                    VerificationStatus.USER_CONFIRMED,
                    VerificationStatus.USER_CORRECTED,
                }
            ):
                continue
            if pattern_ids and pattern.id not in pattern_ids:
                continue
            if not pattern_ids and seed_ids and pattern.id not in seed_ids and not (
                seed_ids & set(pattern.evidence_event_ids)
            ):
                continue

            prior_dependencies = {
                str(row["source_id"]): row
                for row in repository.list_understanding_dependencies(
                    user_id,
                    target_key=f"pattern:{pattern.id}",
                )
            }
            eligible_events = [
                event
                for event_id in pattern.evidence_event_ids
                if isinstance((event := repository.get_memory(event_id)), EventMemory)
                and evaluate(
                    event,
                    EligibilityPurpose.RECALL,
                    user_id=user_id,
                    repository=repository,
                ).eligible
            ]
            eligible_ids = [event.id for event in eligible_events]
            stale_ids = sorted(set(pattern.evidence_event_ids) - set(eligible_ids))
            changed_content_ids = {
                event.id
                for event in eligible_events
                if (
                    event.id in prior_dependencies
                    and str(prior_dependencies[event.id]["content_fingerprint"])
                    != content_fingerprint(event)
                )
                or self._event_business_content_changed(event)
            }

            candidate = None
            if len(eligible_events) >= 2 and changed_content_ids:
                candidate = self._material_reconciliation_candidate(
                    pattern,
                    eligible_events,
                    pending_candidates=pending_candidates,
                    event_similarity_score=facade._event_similarity_score,
                    merge_pattern_structures=facade._merge_pattern_structures,
                    pattern_display_payload=facade._pattern_display_payload,
                    max_sensitivity=facade._max_sensitivity,
                )

            if len(eligible_ids) < 2:
                review_status = "needs_review"
                review_reason = "insufficient_evidence"
                review_event_ids = stale_ids or list(pattern.evidence_event_ids)
                insufficient += 1
            elif candidate is not None:
                review_status = "needs_review"
                review_reason = "material_content_change"
                review_event_ids = sorted(changed_content_ids)
                material_changes += 1
                if candidate is False:
                    existing_pending += 1
                else:
                    candidates.append(candidate)
                    pending_candidates.add(
                        (
                            pattern.id,
                            str(candidate.metadata.get("result_fingerprint") or ""),
                        )
                    )
            else:
                review_status = "current"
                review_reason = None
                review_event_ids = []
                evidence_refreshed += 1

            updated = pattern.model_copy(
                update={
                    "evidence_event_ids": eligible_ids,
                    "evidence_review_status": review_status,
                    "evidence_review_reason": review_reason,
                    "evidence_review_event_ids": review_event_ids,
                    "updated_at": utc_now(),
                }
            )
            if updated != pattern:
                updates.append(updated)

        if updates or candidates:
            repository.save_memory_edge_transaction(
                memories=[*updates, *candidates],
                before_write=before_commit,
            )
        return {
            "outcome": "completed",
            "created_count": len(candidates),
            "review_count": len(candidates) + existing_pending,
            "updated_count": len(updates),
            "evidence_refreshed_count": evidence_refreshed,
            "insufficient_evidence_count": insufficient,
            "material_change_count": material_changes,
            "existing_pending_count": existing_pending,
        }

    @staticmethod
    def _event_business_content_changed(event: EventMemory) -> bool:
        if not event.revision_history:
            return False
        previous = event.revision_history[-1]
        prior_snapshot = EventMemory.model_validate(
            {
                **event.model_dump(mode="python"),
                **{
                    key: value
                    for key, value in previous.model_dump().items()
                    if key
                    not in {
                        "snapshot_version",
                        "identity_input_included",
                        "changed_at",
                    }
                },
            }
        )
        return content_fingerprint(prior_snapshot) != content_fingerprint(event)

    @staticmethod
    def _material_reconciliation_candidate(
        pattern: PatternBeliefMemory,
        events: list[EventMemory],
        *,
        pending_candidates: set[tuple[str, str]],
        event_similarity_score: Callable[..., tuple[int, list[str], dict[str, Any]]],
        merge_pattern_structures: Callable[[list[dict[str, Any]]], dict[str, Any]],
        pattern_display_payload: Callable[[dict[str, Any]], dict[str, Any]],
        max_sensitivity: Callable[..., Any],
    ) -> DialogueInsight | bool | None:
        structures: list[dict[str, Any]] = []
        for left, right in combinations(events, 2):
            _, _, structure = event_similarity_score(left, right)
            if any(
                str(structure.get(key) or "").strip()
                for key in (
                    "trigger_context",
                    "internal_response",
                    "external_behavior",
                    "outcome",
                )
            ):
                structures.append(structure)
        if not structures:
            return None
        merged = merge_pattern_structures(structures)
        display = pattern_display_payload(merged)
        display_title = str(display.get("display_title") or "").strip()
        pattern_name = (
            display_title
            if display_title and display_title != "候选模式类"
            else pattern.pattern_name
        )
        proposed_structure = PatternStructure.from_aggregated_evidence(merged)
        schema_keys = [str(value) for value in merged.get("schema_keys", [])][:5]
        hypotheses = schema_keys or list(pattern.belief_hypotheses)
        proposed_business = {
            "pattern_name": pattern_name,
            "pattern_structure": proposed_structure.model_dump(mode="json"),
            "belief_hypotheses": hypotheses,
        }
        current_business = {
            "pattern_name": pattern.pattern_name,
            "pattern_structure": pattern.pattern_structure.model_dump(mode="json"),
            "belief_hypotheses": list(pattern.belief_hypotheses),
        }
        if proposed_business == current_business:
            return None
        fingerprint = result_fingerprint(proposed_business)
        if (pattern.id, fingerprint) in pending_candidates:
            return False
        event_ids = [event.id for event in events]
        return DialogueInsight(
            user_id=pattern.user_id,
            payload_kind=InsightPayloadKind.PATTERN,
            content=(
                f"“{pattern.pattern_name}”所依据的事件内容发生了变化。"
                "这是重新整理后的规律版本，需要你判断是否采用。"
            ),
            source_event_ids=event_ids,
            sensitivity=max_sensitivity(
                pattern.sensitivity,
                *(event.sensitivity for event in events),
            ),
            metadata={
                "promotion_target": PromotionTarget.PATTERN_BELIEF.value,
                "analysis_version": PATTERN_ANALYSIS_VERSION,
                "reconciles_pattern_id": pattern.id,
                "result_fingerprint": fingerprint,
                "display_title": pattern_name,
                "display_summary": display.get("display_summary"),
                "pattern_structure": merged,
                "pattern_key": pattern.pattern_key,
                "cluster_fingerprint": pattern.cluster_fingerprint,
                "candidate_cluster_event_ids": event_ids,
                "evidence_event_ids": event_ids,
                "positive_evidence_event_ids": event_ids,
                "event_versions": {
                    event.id: pattern_event_version(event) for event in events
                },
                "eligible_for_pattern_memory": True,
                "pattern_stability_score": 1.0,
                "stable_pattern_gate": "strong_evidence",
                "positive_evidence_count": len(event_ids),
                "counterevidence_count": 0,
                "counterevidence_ratio": 0.0,
            },
        )

    def retrieve_candidate_pairs(
        self,
        events: list[EventMemory],
        *,
        schema_shortlist_by_event: dict[str, list[dict[str, object]]] | None = None,
        embedding_index: Any,
        embedding_config: EmbeddingConfig,
        semantic_recall_threshold: float | None = None,
    ) -> list[tuple[EventMemory, EventMemory]]:
        return prioritize_event_pairs(
            events,
            schema_shortlist_by_event=schema_shortlist_by_event or {},
            embedding_index=embedding_index,
            embedding_config=embedding_config,
            max_neighbors_per_event=self.max_neighbors_per_event,
            semantic_recall_threshold=semantic_recall_threshold,
        )

    @staticmethod
    def build_pair_evidence(
        left: EventMemory,
        right: EventMemory,
        *,
        pattern_structure: dict[str, Any],
        display_reasons: Iterable[str] = (),
        embedding_similarity: float | None = None,
        emotion_similarity: float | None = None,
        schema_shortlist_by_event: dict[str, list[dict[str, object]]] | None = None,
    ) -> PairEvidence:
        return build_pair_evidence(
            left,
            right,
            pattern_structure=pattern_structure,
            display_reasons=display_reasons,
            embedding_similarity=embedding_similarity,
            emotion_similarity=emotion_similarity,
            schema_shortlist_by_event=schema_shortlist_by_event,
        )


def prioritize_event_pairs(
    events: list[EventMemory],
    *,
    schema_shortlist_by_event: dict[str, list[dict[str, object]]],
    embedding_index: Any,
    embedding_config: EmbeddingConfig,
    max_neighbors_per_event: int = DEFAULT_MAX_NEIGHBORS_PER_EVENT,
    semantic_recall_threshold: float | None = None,
) -> list[tuple[EventMemory, EventMemory]]:
    """Return a deterministic union of each event's best neighbours.

    There is intentionally no global pair budget.  Each event receives its
    own neighbour allowance, so a dense cluster cannot starve unrelated
    events.  Schema/mode/coping labels affect this cheap shortlist only; the
    structural matcher remains the sole candidate gate.
    """

    if len(events) < 2:
        return []
    max_neighbors = max(1, int(max_neighbors_per_event))
    features = {event.id: _event_features(event, schema_shortlist_by_event) for event in events}
    by_id = {event.id: event for event in events}
    input_order = {event.id: index for index, event in enumerate(events)}
    selected: dict[tuple[str, str], tuple[float, float | None, str, str]] = {}

    for left in events:
        left_features = features[left.id]
        ranked: list[
            tuple[float, float, datetime, str, EventMemory, float, float]
        ] = []
        for right in events:
            if right.id == left.id:
                continue
            right_features = features[right.id]
            semantic_score = _safe_similarity(embedding_index, left.id, right.id)
            if (
                semantic_recall_threshold is not None
                and semantic_score is not None
                and semantic_score < semantic_recall_threshold
            ):
                continue
            priority = _pair_priority(
                left_features,
                right_features,
                semantic_score=semantic_score,
                embedding_config=embedding_config,
            )
            if semantic_recall_threshold is not None and semantic_score is not None:
                # Crossing the semantic recall floor is itself sufficient to
                # enter the candidate pool. The older local scorer only awards
                # embedding points at 0.74+, which would otherwise discard the
                # newly calibrated 0.48-0.74 recall band.
                priority = max(priority, 1.0)
            if priority <= 0:
                continue
            semantic_rank = semantic_score if semantic_score is not None else -1.0
            primary_rank = (
                semantic_rank
                if semantic_recall_threshold is not None
                else priority
            )
            secondary_rank = (
                priority
                if semantic_recall_threshold is not None
                else semantic_rank
            )
            ranked.append(
                (
                    primary_rank,
                    secondary_rank,
                    _datetime_sort_key(right.updated_at),
                    right.id,
                    right,
                    priority,
                    semantic_rank,
                )
            )
        ranked.sort(reverse=True)
        for _, _, _, right_id, right, priority, semantic_score in ranked[:max_neighbors]:
            pair = tuple(sorted((left.id, right_id)))
            previous = selected.get(pair)
            candidate = (priority, semantic_score, left.id, right_id)
            if previous is None or candidate[:2] > previous[:2]:
                selected[pair] = candidate

    pair_records = []
    for (left_id, right_id), ranking in selected.items():
        pair = (
            (by_id[left_id], by_id[right_id])
            if input_order[left_id] < input_order[right_id]
            else (by_id[right_id], by_id[left_id])
        )
        pair_records.append((pair, ranking))
    if semantic_recall_threshold is None:
        pair_records.sort(
            key=lambda record: (
                input_order[record[0][0].id],
                input_order[record[0][1].id],
            )
        )
    else:
        # In semantic mode the scarce GLM budget goes to the strongest
        # embedding-recalled pairs first. Pairs without a vector remain a
        # local fallback, ordered after scored pairs.
        pair_records.sort(
            key=lambda record: (
                -record[1][1],
                -record[1][0],
                input_order[record[0][0].id],
                input_order[record[0][1].id],
            )
        )
    return [pair for pair, _ranking in pair_records]


def _embedding_policy_payload(service: Any, user_id: str) -> dict[str, Any] | None:
    gateway = getattr(service.embedding_service, "outbound_gateway", None)
    if gateway is None:
        return None
    return gateway.policy_profile(
        user_id,
        model_config=service.embedding_service.config,
    ).public_dict()


def build_pair_evidence(
    left: EventMemory,
    right: EventMemory,
    *,
    pattern_structure: dict[str, Any],
    display_reasons: Iterable[str] = (),
    embedding_similarity: float | None = None,
    emotion_similarity: float | None = None,
    schema_shortlist_by_event: dict[str, list[dict[str, object]]] | None = None,
) -> PairEvidence:
    """Build one stable, local-only evidence value for an evaluated pair."""

    left_id, right_id = sorted((left.id, right.id))
    fingerprint = _pair_fingerprint(left, right)
    dimensions = pattern_structure.get("dimension_matches")
    if not isinstance(dimensions, dict):
        dimensions = structure_dimension_matches(left, right)
    matched = pattern_structure.get("matched_structure_dimensions")
    if not isinstance(matched, list):
        matched = [key for key, value in dimensions.items() if value.get("matched")]
    reasons = _unique_texts(
        [
            *[str(reason) for reason in display_reasons],
            *[
                str(value.get("evidence"))
                for value in dimensions.values()
                if isinstance(value, dict) and value.get("matched") and value.get("evidence")
            ],
        ]
    )
    local_shared = _local_shared_features(
        left,
        right,
        schema_shortlist_by_event=schema_shortlist_by_event,
    )
    if local_shared.get("trigger"):
        reasons = _unique_texts([*reasons, "明确触发有重叠"])
    return PairEvidence(
        pair_id=f"pair:{fingerprint}",
        pair_fingerprint=fingerprint,
        left_event_id=left_id,
        right_event_id=right_id,
        structural_dimensions={str(key): dict(value) for key, value in dimensions.items()},
        matched_dimensions=[str(item) for item in matched],
        local_shared_features=local_shared,
        embedding_similarity=_round_optional(embedding_similarity),
        emotion_similarity=_round_optional(emotion_similarity),
        display_reasons=reasons,
    )


def _event_features(
    event: EventMemory,
    schema_shortlist_by_event: dict[str, list[dict[str, object]]],
) -> dict[str, set[str]]:
    projection = event_recall_signature(event)
    fact = projection["fact"]
    experience = projection["experience"]
    schema = {
        str(item.get("schema_id") or "")
        for item in schema_shortlist_by_event.get(event.id, [])
        if str(item.get("schema_id") or "")
    }
    schema.update(_signal_values(event.schema_signals, "schema"))
    modes = _signal_values(event.schema_mode_signals, "mode")
    coping = _signal_values(event.schema_mode_signals, "coping_style")
    chain_triggers = set().union(
        *(_text_tokens(chain.trigger or "") for chain in event.emotion_chains),
        set(),
    )
    chain_thoughts = set().union(
        *(_text_tokens(chain.thought or "") for chain in event.emotion_chains),
        set(),
    )
    chain_behaviors = set().union(
        *(_text_tokens(chain.behavior or "") for chain in event.emotion_chains),
        set(),
    )
    chain_outcomes = set().union(
        *(_text_tokens(chain.outcome or "") for chain in event.emotion_chains),
        set(),
    )
    chain_emotions = {
        str(chain.emotion).strip()
        for chain in event.emotion_chains
        if str(chain.emotion or "").strip()
    }
    return {
        "emotions": {
            str(value)
            for value in [*experience["emotion_basic"], *experience["emotion_actual"]]
            if value
        }
        | chain_emotions,
        "people": set(person_features(event)),
        "what": _text_tokens(fact["what"] or ""),
        "context": _text_tokens(fact["context"] or ""),
        "trigger": _text_tokens(fact["trigger"] or "") | chain_triggers,
        "thoughts": _text_tokens(experience["thoughts"] or "") | chain_thoughts,
        "behavior": _text_tokens(experience["behavior"] or "") | chain_behaviors,
        "outcome": _text_tokens(fact["result"] or "") | chain_outcomes,
        "schema": schema,
        "mode": modes,
        "coping": coping,
    }


def _pair_priority(
    left: dict[str, set[str]],
    right: dict[str, set[str]],
    *,
    semantic_score: float | None,
    embedding_config: EmbeddingConfig,
) -> float:
    priority = 0.0
    priority += 3 if left["emotions"] & right["emotions"] else 0
    priority += 4 if left["people"] & right["people"] else 0
    priority += 2 if left["what"] & right["what"] else 0
    priority += 3 if left["context"] & right["context"] else 0
    priority += 3 if left["trigger"] & right["trigger"] else 0
    priority += 2 if left["thoughts"] & right["thoughts"] else 0
    priority += 2 if left["behavior"] & right["behavior"] else 0
    priority += 2 if left["outcome"] & right["outcome"] else 0
    # These are only auxiliary recall hints.  They are deliberately small
    # relative to facts/experience and never enter the structural score.
    priority += 1 if left["schema"] & right["schema"] else 0
    priority += 1 if left["mode"] & right["mode"] else 0
    priority += 1 if left["coping"] & right["coping"] else 0
    if semantic_score is not None:
        if semantic_score >= embedding_config.semantic_high_threshold:
            priority += 10
        elif semantic_score >= embedding_config.semantic_threshold:
            priority += 6
    return priority


def _local_shared_features(
    left: EventMemory,
    right: EventMemory,
    *,
    schema_shortlist_by_event: dict[str, list[dict[str, object]]] | None = None,
) -> dict[str, list[str]]:
    left_features = _event_features(left, schema_shortlist_by_event or {})
    right_features = _event_features(right, schema_shortlist_by_event or {})
    return {
        key: sorted(left_features[key] & right_features[key])
        for key in ("people", "emotions", "what", "context", "trigger", "thoughts", "behavior", "outcome", "schema", "mode", "coping")
        if left_features[key] & right_features[key]
    }


def _signal_values(signals: Iterable[dict[str, Any]], key: str) -> set[str]:
    return {
        str(signal.get(key) or "").strip()
        for signal in signals
        if isinstance(signal, dict) and str(signal.get(key) or "").strip()
    }


def _safe_similarity(index: Any, left_id: str, right_id: str) -> float | None:
    try:
        value = index.similarity(left_id, right_id)
    except (AttributeError, TypeError, ValueError):
        return None
    return float(value) if value is not None else None


def pattern_event_version(event: EventMemory) -> str:
    """Hash only fields that can affect pattern recall or PairEvidence.

    Display-only edits (for example, a title or summary that leaves the
    canonical fact/experience projection untouched) must not resurrect a
    rejected candidate.  The projection, local shortlist signals and the
    confidence inputs used by PairEvidence are serialized canonically so the
    same event receives a stable version across process restarts.
    """

    projection = event_recall_signature(event)
    payload = {
        "projection": dict(projection),
        "emotion_chains": [
            chain.model_dump(mode="json") for chain in event.emotion_chains
        ],
        "schema_signals": event.schema_signals,
        "schema_candidate_evaluations": event.schema_candidate_evaluations,
        "schema_mode_signals": event.schema_mode_signals,
        "schema_applicability": event.schema_applicability.model_dump(mode="json"),
        "origin": getattr(event.origin, "value", event.origin),
        "confidence": event.confidence,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:24]


def stale_insight_event_ids(
    insight: DialogueInsight,
    source_events: Iterable[Any],
) -> list[str]:
    """Return source events whose saved proposal version is no longer current."""

    raw_versions = insight.metadata.get("event_versions")
    if not isinstance(raw_versions, dict):
        return []
    current_by_id = {
        event.id: event
        for event in source_events
        if isinstance(event, EventMemory)
    }
    stale: list[str] = []
    for event_id in insight.source_event_ids:
        expected = raw_versions.get(event_id)
        event = current_by_id.get(event_id)
        if expected is None or event is None:
            continue
        # Legacy candidates stored updated_at; current candidates store the
        # content-derived event version shared with pattern evidence checks.
        if str(expected) == event.updated_at.isoformat():
            continue
        if str(expected) != pattern_event_version(event):
            stale.append(event_id)
    return stale


def _semantic_pair_result(
    *,
    pair_match_mode: str,
    semantic_judgments: dict[str, Any],
    left: EventMemory,
    right: EventMemory,
    pattern_structure: dict[str, Any],
    reasons: list[str],
    structure_level: str,
) -> tuple[dict[str, Any], list[str], str, bool] | None:
    """Apply the one semantic gate used by both pair and cluster expansion."""

    if pair_match_mode != "semantic":
        return pattern_structure, reasons, structure_level, False
    judgment = semantic_judgments.get(f"pair:{_pair_fingerprint(left, right)}")
    if judgment is None:
        return None
    updated_structure, updated_reasons, semantic_structure_level = apply_semantic_judgment(
        pattern_structure=pattern_structure,
        judgment=judgment,
    )
    return (
        updated_structure,
        updated_reasons,
        semantic_structure_level,
        semantic_structure_level in {"candidate", "strong"},
    )


def _semantic_adjudication_reason(judgment: Any) -> str:
    """Keep a compact local explanation for a reusable pair decision."""

    candidates = [
        str(getattr(judgment, "shared_pattern_summary", "") or "").strip(),
        *[
            str(value or "").strip()
            for value in getattr(judgment, "counterevidence", [])
        ],
        *[
            str(getattr(item, "rationale", "") or "").strip()
            for item in getattr(judgment, "dimensions", {}).values()
        ],
    ]
    reason = next((value for value in candidates if value), "模型已完成逐维判断")
    return reason[:2000]


def _pair_fingerprint(left: EventMemory, right: EventMemory) -> str:
    ordered = sorted((left, right), key=lambda event: event.id)
    versioned_ids = "|".join(
        f"{event.id}:{pattern_event_version(event)}" for event in ordered
    )
    return hashlib.sha256(versioned_ids.encode("utf-8")).hexdigest()[:24]


def cluster_fingerprint(pattern_key: str, event_ids: Iterable[str]) -> str:
    """Return a version-independent identity for one proposed event cluster."""

    normalized_ids = sorted({str(event_id).strip() for event_id in event_ids if str(event_id).strip()})
    payload = f"{str(pattern_key or '').strip()}|{'|'.join(normalized_ids)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _review_action_value(value: Any) -> str:
    raw = getattr(value, "value", value)
    return str(raw or "").strip()


def _pattern_candidate_history(
    edges: Iterable[Any],
    reviews: Iterable[Any],
    *,
    action: str,
) -> list[dict[str, Any]]:
    """Normalize durable review rows and legacy edge metadata for matching."""

    history: list[dict[str, Any]] = []
    for review in reviews:
        if _review_action_value(getattr(review, "action", None)) != action:
            continue
        raw_versions = getattr(review, "event_versions", {})
        event_versions = (
            {str(key): str(value) for key, value in raw_versions.items()}
            if isinstance(raw_versions, dict)
            else {}
        )
        history.append(
            {
                "action": action,
                "insight_id": str(getattr(review, "insight_id", "") or ""),
                "event_ids": set(event_versions),
                "event_versions": event_versions,
                "analysis_version": str(getattr(review, "analysis_version", "") or ""),
                "pair_fingerprint": str(getattr(review, "pair_fingerprint", "") or ""),
                "cluster_fingerprint": str(
                    getattr(review, "cluster_fingerprint", "") or ""
                ).strip()
                or None,
                "pattern_key": None,
                "reconsideration_reason": getattr(review, "reconsideration_reason", None),
                "created_at": getattr(review, "created_at", None),
            }
        )

    if action == PatternCandidateReviewAction.REJECTED.value:
        statuses = {"rejected", "retired"}
    elif action == PatternCandidateReviewAction.CONFIRMED.value:
        statuses = {"confirmed"}
    else:
        statuses = set()
    for edge in edges:
        edge_type = _review_action_value(getattr(edge, "edge_type", None))
        if edge_type != "same_pattern":
            continue
        edge_status = _review_action_value(getattr(edge, "status", None))
        if edge_status not in statuses:
            continue
        properties = getattr(edge, "properties", {})
        if not isinstance(properties, dict):
            properties = {}
        raw_versions = properties.get("event_versions")
        event_versions = (
            {str(key): str(value) for key, value in raw_versions.items()}
            if isinstance(raw_versions, dict)
            else {}
        )
        raw_event_ids = properties.get("candidate_cluster_event_ids")
        event_ids = {
            str(item).strip()
            for item in (raw_event_ids if isinstance(raw_event_ids, list) else event_versions)
            if str(item).strip()
        }
        if not event_ids:
            event_ids = {
                str(getattr(edge, "source_id", "") or "").strip(),
                str(getattr(edge, "target_id", "") or "").strip(),
            } - {""}
        pair_fingerprints: list[str] = []
        direct_pair = str(properties.get("pair_fingerprint") or "").strip()
        if direct_pair:
            pair_fingerprints.append(direct_pair)
        raw_pair_evidence = properties.get("pair_evidence")
        if isinstance(raw_pair_evidence, list):
            pair_fingerprints.extend(
                str(item.get("pair_fingerprint") or "").strip()
                for item in raw_pair_evidence
                if isinstance(item, dict)
                and str(item.get("pair_fingerprint") or "").strip()
            )
        if not pair_fingerprints:
            pair_fingerprints.append(
                ":".join(
                    sorted(
                        (
                            str(getattr(edge, "source_id", "")),
                            str(getattr(edge, "target_id", "")),
                        )
                    )
                )
            )
        for pair_fingerprint in dict.fromkeys(pair_fingerprints):
            history.append(
                {
                    "action": action,
                    "insight_id": str(properties.get("created_from") or ""),
                    "event_ids": event_ids,
                    "event_versions": event_versions,
                    "analysis_version": str(properties.get("analysis_version") or ""),
                    "pair_fingerprint": pair_fingerprint,
                    "cluster_fingerprint": str(
                        properties.get("cluster_fingerprint") or ""
                    ).strip()
                    or None,
                    "pattern_key": str(properties.get("pattern_key") or "").strip() or None,
                    "reconsideration_reason": properties.get("reconsideration_reason"),
                    "created_at": getattr(edge, "updated_at", None),
                }
            )
    return _dedupe_history(history)


def _dedupe_history(history: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for item in history:
        key = (
            item.get("action"),
            item.get("insight_id"),
            item.get("pair_fingerprint"),
            item.get("cluster_fingerprint"),
            tuple(sorted(item.get("event_ids") or [])),
            tuple(sorted((item.get("event_versions") or {}).items())),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _matching_pattern_history(
    history: Iterable[dict[str, Any]],
    *,
    event_ids: Iterable[str],
    pattern_key: str | None,
    cluster_fingerprint: str | None,
) -> list[dict[str, Any]]:
    current_ids = {str(item).strip() for item in event_ids if str(item).strip()}
    matches: list[dict[str, Any]] = []
    for item in history:
        old_ids = set(item.get("event_ids") or [])
        if cluster_fingerprint and item.get("cluster_fingerprint") == cluster_fingerprint:
            matches.append(item)
            continue
        overlap = len(current_ids & old_ids)
        old_pattern_key = item.get("pattern_key")
        if old_pattern_key and pattern_key and old_pattern_key != pattern_key:
            continue
        if overlap < 2 and not (
            overlap >= 1 and old_pattern_key and pattern_key == old_pattern_key
        ):
            continue
        matches.append(item)
    return matches


def _reconsideration_for_cluster(
    contexts: list[dict[str, Any]],
    *,
    current_event_ids: list[str],
    current_event_versions: dict[str, str],
    pair_evidence_records: list[dict[str, Any]],
    current_analysis_version: str,
) -> dict[str, Any] | None:
    """Return the first explicit reason a rejected cluster may be retried."""

    current_ids = set(current_event_ids)
    for context in contexts:
        old_ids = set(context.get("event_ids") or [])
        shared_ids = current_ids & old_ids
        raw_versions = context.get("event_versions") or {}
        changed_event_ids = sorted(
            event_id
            for event_id in shared_ids
            if event_id in raw_versions
            and current_event_versions.get(event_id) != str(raw_versions[event_id])
        )
        if changed_event_ids:
            return {
                "reason": "event_revision",
                "event_ids": changed_event_ids,
            }
        if str(context.get("analysis_version") or "") != current_analysis_version:
            return {
                "reason": "analysis_version_changed",
                "event_ids": [],
            }
        new_event_ids = sorted(current_ids - old_ids)
        if new_event_ids and _new_event_evidence_gate(
            new_event_ids,
            old_ids & current_ids,
            pair_evidence_records,
        ):
            return {
                "reason": "new_evidence_event",
                "event_ids": new_event_ids,
            }
    return None


def _new_event_evidence_gate(
    new_event_ids: Iterable[str],
    old_active_ids: set[str],
    pair_evidence_records: Iterable[dict[str, Any]],
) -> bool:
    """Require one new event to hard-match two active events from old cluster."""

    old_ids = {str(item).strip() for item in old_active_ids if str(item).strip()}
    links_by_new: dict[str, set[str]] = {
        str(item).strip(): set() for item in new_event_ids if str(item).strip()
    }
    for evidence in pair_evidence_records:
        if not isinstance(evidence, dict):
            continue
        matched = evidence.get("matched_dimensions")
        if not isinstance(matched, list) or len(matched) < 3:
            continue
        left_id = str(evidence.get("left_event_id") or "").strip()
        right_id = str(evidence.get("right_event_id") or "").strip()
        if left_id in links_by_new and right_id in old_ids:
            links_by_new[left_id].add(right_id)
        if right_id in links_by_new and left_id in old_ids:
            links_by_new[right_id].add(left_id)
    return any(len(old_matches) >= 2 for old_matches in links_by_new.values())


def _confirmed_cluster_extension_allowed(
    contexts: list[dict[str, Any]],
    *,
    current_event_ids: list[str],
    pair_evidence_records: list[dict[str, Any]],
) -> bool:
    """Allow only a genuinely new, well-supported event to refresh a pattern.

    An unchanged confirmed cluster remains blocked by its confirmed edges.  A
    later active event may extend the evidence set, however, when it forms two
    hard-gated PairEvidence links back to the prior confirmed events.  This is
    the same conservative threshold used for rejected-cluster reconsideration
    and keeps routine refreshes compatible with the independent PatternBelief
    lifecycle.
    """

    current_ids = set(current_event_ids)
    for context in contexts:
        old_ids = set(context.get("event_ids") or [])
        new_ids = current_ids - old_ids
        if new_ids and _new_event_evidence_gate(
            new_ids,
            old_ids & current_ids,
            pair_evidence_records,
        ):
            return True
    return False


def _history_for_display(item: dict[str, Any]) -> dict[str, Any]:
    created_at = item.get("created_at")
    if isinstance(created_at, datetime):
        created_at = created_at.isoformat()
    return {
        "action": item.get("action"),
        "insight_id": item.get("insight_id"),
        "pair_fingerprint": item.get("pair_fingerprint"),
        "cluster_fingerprint": item.get("cluster_fingerprint"),
        "event_ids": sorted(item.get("event_ids") or []),
        "event_versions": dict(item.get("event_versions") or {}),
        "analysis_version": item.get("analysis_version"),
        "reconsideration_reason": item.get("reconsideration_reason"),
        "created_at": created_at,
    }


def _datetime_sort_key(value: datetime | None) -> float:
    if value is None:
        return 0.0
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def _round_optional(value: float | None) -> float | None:
    return round(float(value), 4) if value is not None else None


def _text_tokens(value: str) -> set[str]:
    text = re.sub(r"\s+", "", str(value or "")).casefold()
    if not text:
        return set()
    cjk = set(re.findall(r"[\u3400-\u9fff]", text))
    words = set(re.findall(r"[a-z0-9_]+", text))
    return cjk | words


def _unique_texts(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


# Compatibility aliases for adapters and tests that prefer function-level
# seams instead of instantiating the workflow.
prioritized_pattern_pairs = prioritize_event_pairs
