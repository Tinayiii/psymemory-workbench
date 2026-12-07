"""Read-only review and memory-layer projections.

The storage models keep their own lifecycle and verification fields.  This
module derives the small cross-domain contract consumed by API and UI clients
without changing those fields or their write semantics.
"""

from __future__ import annotations

from typing import Any

from .enums import (
    AnswerMemoryStatus,
    DialogueInsightStatus,
    EdgeStatus,
    EventStatus,
    PatternStatus,
    PersonIdentityCandidateStatus,
    PersonStatus,
    ProfileClaimStatus,
    ResourceStatus,
    VerificationStatus,
)
from .models import (
    AnswerMemory,
    BasicFactMemory,
    DialogueInsight,
    Edge,
    EventMemory,
    PatternBeliefMemory,
    PersonIdentityCandidate,
    PersonMemory,
    PersonMention,
    ProfileClaim,
    ResourceMemory,
    UserDynamicsProfile,
)
from .source_archive import (
    SOURCE_ARCHIVE_MEMORY_LAYER,
    SOURCE_ARCHIVE_MEMORY_ROLE,
    is_source_archive,
)
from .schema_catalog import schema_catalog_metadata, schema_objective_stressor_checks


REVIEW_STATES = frozenset(("pending", "confirmed", "rejected", "retired"))


def review_projection(node: Any) -> dict[str, Any]:
    """Return additive review/layer fields for a serializable domain object.

    ``review_state`` is deliberately absent for source archives: their
    ``review_status`` (proofreading) and ``extraction_status`` are separate
    contracts.  Unsupported value objects, such as event-local mentions, are
    returned unchanged by callers.
    """

    if isinstance(node, BasicFactMemory):
        return _lifecycle_projection(
            node,
            memory_layer="L1",
            memory_role="basic_information",
            retired={"retired"},
            effective={"active"},
        )

    if isinstance(node, EventMemory):
        if is_source_archive(node):
            return {
                "memory_layer": SOURCE_ARCHIVE_MEMORY_LAYER,
                "memory_role": SOURCE_ARCHIVE_MEMORY_ROLE,
            }
        projection = _lifecycle_projection(
            node,
            memory_layer="L1",
            memory_role="event",
            retired={EventStatus.RETIRED.value, EventStatus.DISCARDED.value},
            pending={
                EventStatus.PENDING.value,
                EventStatus.NEEDS_REVIEW.value,
                EventStatus.DRAFT.value,
                EventStatus.ENRICHING.value,
            },
            effective={EventStatus.ACTIVE.value, EventStatus.REVISED.value},
            archived_anomaly=node.status == EventStatus.ARCHIVED,
        )
        projection["schema_evaluation_review"] = schema_evaluation_projection(node)
        return projection

    if isinstance(node, PersonMemory):
        return _lifecycle_projection(
            node,
            memory_layer="L2",
            memory_role="person",
            retired={
                PersonStatus.MERGED.value,
                PersonStatus.ARCHIVED.value,
                PersonStatus.IGNORED.value,
            },
            effective={PersonStatus.ACTIVE.value},
        )

    if isinstance(node, AnswerMemory):
        # ``answer_scope`` describes the semantic domain (career, values,
        # relationship, ...), not how many events produced the record.  The
        # provenance fields are the stable discriminator between an L1 event
        # answer and an L2 cross-event aggregation.
        is_cross_event = bool(node.source_answer_ids or node.aggregation_key)
        return _lifecycle_projection(
            node,
            memory_layer="L2" if is_cross_event else "L1",
            memory_role="answer" if is_cross_event else "answer_candidate",
            retired={AnswerMemoryStatus.RETIRED.value},
            pending={
                AnswerMemoryStatus.PENDING.value,
                AnswerMemoryStatus.NEEDS_REVIEW.value,
            },
            effective={
                AnswerMemoryStatus.ACTIVE.value,
                AnswerMemoryStatus.REVISED.value,
            },
            pending_takes_precedence=True,
        )

    if isinstance(node, DialogueInsight):
        return _insight_projection(node)

    if isinstance(node, PatternBeliefMemory):
        return _lifecycle_projection(
            node,
            memory_layer="L2",
            memory_role="pattern",
            retired={PatternStatus.RETIRED.value},
            effective={
                PatternStatus.STABLE.value,
                PatternStatus.STUCK.value,
                PatternStatus.LOOSENING.value,
                PatternStatus.DORMANT.value,
            },
        )

    if isinstance(node, ResourceMemory):
        return _lifecycle_projection(
            node,
            memory_layer="L2",
            memory_role="resource",
            retired={ResourceStatus.RETIRED.value},
            effective={ResourceStatus.ACTIVE.value},
        )

    if isinstance(node, UserDynamicsProfile):
        return _profile_projection(node)

    if isinstance(node, ProfileClaim):
        return _lifecycle_projection(
            node,
            memory_layer="L3",
            memory_role="profile_claim",
            retired={ProfileClaimStatus.RETIRED.value},
            effective={
                ProfileClaimStatus.ACTIVE.value,
                ProfileClaimStatus.REVISED.value,
            },
        )

    if isinstance(node, PersonIdentityCandidate):
        return _candidate_projection(node)

    if isinstance(node, Edge):
        state = _enum_value(node.status)
        state_map = {
            EdgeStatus.PROPOSED.value: "pending",
            EdgeStatus.CONFIRMED.value: "confirmed",
            EdgeStatus.REJECTED.value: "rejected",
            EdgeStatus.RETIRED.value: "retired",
        }
        historical_review_state = state_map.get(state, "pending")
        raw_contract_anomalies = (node.properties or {}).get(
            "edge_contract_anomalies", []
        )
        if isinstance(raw_contract_anomalies, (list, tuple, set, frozenset)):
            contract_anomalies = [
                str(item).strip()
                for item in raw_contract_anomalies
                if str(item).strip()
            ]
        elif raw_contract_anomalies:
            contract_anomalies = [str(raw_contract_anomalies).strip()]
        else:
            contract_anomalies = []
        contract_anomalies = list(dict.fromkeys(contract_anomalies))
        # A legacy row can retain ``status=confirmed`` while lacking the
        # current evidence/version contract.  Keep the physical status for
        # audit and repair tooling, but never expose that row as a newly
        # confirmed fact to review filters or clients.
        review_state = (
            "pending"
            if contract_anomalies and historical_review_state == "confirmed"
            else historical_review_state
        )
        review_anomaly = (
            ["legacy_edge_contract_anomaly", *contract_anomalies]
            if contract_anomalies
            else []
        )
        if state not in state_map:
            review_anomaly.append("unknown_edge_status")
        projection = {
            "review_state": review_state,
            "memory_layer": "edge",
            "memory_role": "relation",
            "review_anomaly": list(dict.fromkeys(review_anomaly)),
        }
        if contract_anomalies:
            projection["historical_review_state"] = historical_review_state
        return projection

    # Mentions are event-local resolution records, not reviewable memory
    # objects.  Do not invent a generic review state for them.
    if isinstance(node, PersonMention):
        return {"memory_layer": "L1", "memory_role": "event_mention"}

    return {}


def schema_evaluation_projection(node: EventMemory) -> dict[str, Any]:
    """Build the read-only per-schema review projection for API and UI clients.

    ``schema_candidate_evaluations`` is the persisted audit record.  This
    projection joins it back to the current catalog so clients never need to
    trust model-supplied question text, and makes missing checks explicit as
    ``unassessed`` without borrowing another schema's result.
    """

    selected_schema_ids: list[str] = []
    for signal in node.schema_signals:
        if not isinstance(signal, dict) or signal.get("review_status") == "withdrawn":
            continue
        schema_id = str(signal.get("schema") or "").strip()
        if schema_id and schema_id not in selected_schema_ids:
            selected_schema_ids.append(schema_id)

    evaluations_by_schema: dict[str, dict[str, Any]] = {}
    for raw_evaluation in node.schema_candidate_evaluations:
        if not isinstance(raw_evaluation, dict) or raw_evaluation.get("review_status") == "withdrawn":
            continue
        schema_id = str(raw_evaluation.get("schema_id") or "").strip()
        if not schema_id:
            continue
        incoming_checks = raw_evaluation.get("checks")
        if not isinstance(incoming_checks, list):
            incoming_checks = [raw_evaluation] if raw_evaluation.get("check_id") else []
        group = evaluations_by_schema.get(schema_id)
        if group is None:
            evaluations_by_schema[schema_id] = {
                **raw_evaluation,
                "checks": list(incoming_checks),
            }
            continue
        existing_checks = group.get("checks")
        if isinstance(existing_checks, list) and isinstance(incoming_checks, list):
            group["checks"] = [*existing_checks, *incoming_checks]

    catalog_metadata = schema_catalog_metadata()
    candidates: list[dict[str, Any]] = []
    for schema_id in selected_schema_ids:
        canonical_checks = schema_objective_stressor_checks(schema_id)
        raw_evaluation = evaluations_by_schema.get(schema_id) or {}
        raw_checks = raw_evaluation.get("checks")
        if not isinstance(raw_checks, list):
            raw_checks = [raw_evaluation] if raw_evaluation.get("check_id") else []
        evaluated_by_id = {
            str(check.get("check_id")): check
            for check in raw_checks
            if isinstance(check, dict) and check.get("check_id")
        }
        checks: list[dict[str, Any]] = []
        for canonical in canonical_checks:
            evaluated = evaluated_by_id.get(canonical["check_id"])
            if evaluated is None:
                checks.append(
                    {
                        **canonical,
                        "status": "unassessed",
                        "result": "unassessed",
                        "evidence_text": None,
                        "confidence": None,
                        "catalog_digest": catalog_metadata["digest"],
                        "prompt_version": None,
                        "policy_version": None,
                        "stale": False,
                    }
                )
                continue
            raw_result = str(evaluated.get("result") or "").strip().lower()
            stored_version = evaluated.get("catalog_version")
            stored_digest = evaluated.get("catalog_digest")
            version_matches = stored_version == canonical["catalog_version"]
            digest_matches = stored_digest == catalog_metadata["digest"]
            stale = not (version_matches and digest_matches)
            valid_result = raw_result in {"yes", "no", "uncertain"}
            result = raw_result if valid_result and not stale else "unassessed"
            evidence_text = evaluated.get("evidence_text") if result != "unassessed" else None
            checks.append(
                {
                    **canonical,
                    "stored_catalog_version": stored_version,
                    "stored_catalog_digest": stored_digest,
                    "status": result,
                    "result": result,
                    "evidence_text": evidence_text,
                    "confidence": evaluated.get("confidence") if result != "unassessed" else None,
                    "catalog_digest": catalog_metadata["digest"],
                    "prompt_version": evaluated.get("prompt_version"),
                    "policy_version": evaluated.get("policy_version"),
                    "stale": stale,
                    "stale_reason": (
                        "catalog_version_or_digest_mismatch"
                        if stale
                        else None
                    ),
                    "historical_result": raw_result or None,
                    "historical_evidence_text": evaluated.get("evidence_text")
                    if stale
                    else None,
                }
            )
        assessed_count = sum(check["status"] in {"yes", "no", "uncertain"} for check in checks)
        stale_count = sum(check.get("stale") is True for check in checks)
        if not checks or assessed_count == 0:
            status = "stale" if stale_count else "unassessed"
        elif assessed_count == len(checks):
            status = "assessed"
        else:
            status = "partially_assessed"
        candidates.append(
            {
                "schema_id": schema_id,
                "status": status,
                "checks": checks,
                "stale": stale_count > 0,
                "decision": raw_evaluation.get("decision") if stale_count == 0 else None,
                "historical_decision": raw_evaluation.get("decision") if stale_count else None,
                "reason": raw_evaluation.get("reason"),
                "positive_evidence": raw_evaluation.get("positive_evidence", []),
                "not_belongs_evidence": raw_evaluation.get("not_belongs_evidence", []),
                "reverse_or_adaptive_evidence": raw_evaluation.get(
                    "reverse_or_adaptive_evidence", []
                ),
            }
        )
    return {
        "candidates": candidates,
        "anomalies": [
            anomaly
            for anomaly in node.schema_evaluation_anomalies
            if isinstance(anomaly, dict)
        ][:20],
    }


def _lifecycle_projection(
    node: Any,
    *,
    memory_layer: str,
    memory_role: str,
    retired: set[str],
    pending: set[str] | None = None,
    effective: set[str],
    archived_anomaly: bool = False,
    pending_takes_precedence: bool = False,
) -> dict[str, Any]:
    status = _enum_value(getattr(node, "status", None))
    verification = _enum_value(getattr(node, "verification_status", None))
    anomalies: list[str] = []

    # Explicit rejection wins over lifecycle state.  This preserves the
    # distinction between user rejection and an object retired for another
    # reason (merge, evidence expiry, or ordinary lifecycle cleanup).
    if verification == VerificationStatus.REJECTED.value:
        state = "rejected"
    elif status in retired:
        state = "retired"
    elif archived_anomaly:
        state = "pending"
        anomalies.append("archived_non_source_event")
    elif pending_takes_precedence and pending is not None and status in pending:
        state = "pending"
        if status == AnswerMemoryStatus.NEEDS_REVIEW.value:
            anomalies.append("evidence_needs_review")
    elif verification in {
        VerificationStatus.USER_CONFIRMED.value,
        VerificationStatus.USER_CORRECTED.value,
    }:
        state = "confirmed"
    elif pending is not None and status in pending:
        state = "pending"
    elif status in effective:
        state = "pending"
        anomalies.append("active_without_confirmation")
    else:
        state = "pending"
        anomalies.append("unknown_lifecycle_combination")

    return {
        "review_state": state,
        "memory_layer": memory_layer,
        "memory_role": memory_role,
        "review_anomaly": anomalies,
    }


def _insight_projection(node: DialogueInsight) -> dict[str, Any]:
    status = _enum_value(node.status)
    verification = _enum_value(node.verification_status)
    anomalies: list[str] = []
    if (
        verification == VerificationStatus.REJECTED.value
        or status == DialogueInsightStatus.DISCARDED.value
    ):
        state = "rejected"
    elif status == DialogueInsightStatus.RETIRED.value:
        state = "retired"
    elif status == DialogueInsightStatus.ACCEPTED.value:
        if verification in {
            VerificationStatus.USER_CONFIRMED.value,
            VerificationStatus.USER_CORRECTED.value,
        }:
            state = "confirmed"
        else:
            state = "pending"
            anomalies.append("accepted_without_confirmation")
    elif status == DialogueInsightStatus.PROMOTED.value:
        if verification in {
            VerificationStatus.USER_CONFIRMED.value,
            VerificationStatus.USER_CORRECTED.value,
        } and node.metadata.get("promotion_outcome") == "target_written":
            state = "confirmed"
        elif verification in {
            VerificationStatus.USER_CONFIRMED.value,
            VerificationStatus.USER_CORRECTED.value,
        }:
            state = "pending"
            anomalies.append("promoted_target_unverified")
        else:
            state = "pending"
            anomalies.append("promoted_without_confirmation")
    elif status in {DialogueInsightStatus.PENDING.value, DialogueInsightStatus.EDITING.value}:
        if verification in {
            VerificationStatus.USER_CONFIRMED.value,
            VerificationStatus.USER_CORRECTED.value,
        }:
            state = "confirmed"
            anomalies.append("pending_status_with_confirmation")
        else:
            state = "pending"
    else:
        state = "pending"
        anomalies.append("unknown_insight_status")
    return {
        "review_state": state,
        "memory_layer": "L1",
        "memory_role": "candidate",
        "review_anomaly": anomalies,
    }


def _candidate_projection(node: PersonIdentityCandidate) -> dict[str, Any]:
    status = _enum_value(node.status)
    state = {
        PersonIdentityCandidateStatus.PENDING.value: "pending",
        PersonIdentityCandidateStatus.ACCEPTED.value: "confirmed",
        PersonIdentityCandidateStatus.REJECTED.value: "rejected",
        PersonIdentityCandidateStatus.DEFERRED.value: "pending",
    }.get(status, "pending")
    payload: dict[str, Any] = {
        "review_state": state,
        "memory_layer": "L1",
        "memory_role": "identity_candidate",
        "review_anomaly": (
            []
            if status in {item.value for item in PersonIdentityCandidateStatus}
            else ["unknown_candidate_status"]
        ),
    }
    if status in {
        PersonIdentityCandidateStatus.PENDING.value,
        PersonIdentityCandidateStatus.DEFERRED.value,
    }:
        payload["queue_state"] = (
            "deferred"
            if status == PersonIdentityCandidateStatus.DEFERRED.value
            else "visible"
        )
    return payload


def _profile_projection(node: UserDynamicsProfile) -> dict[str, Any]:
    claims: list[Any] = []
    # Keep the section list explicit so this remains stable if unrelated model
    # fields are added later.
    for section in (
        "emotion_dynamics",
        "relationship_dynamics",
        "meaning_system",
        "regulation_system",
        "metacognition_system",
    ):
        claims.extend(getattr(node, section, []))
    verification = _enum_value(node.verification_status)
    anomalies: list[str] = []
    active_claims = [
        claim
        for claim in claims
        if _enum_value(claim.status) != ProfileClaimStatus.RETIRED.value
    ]
    if verification == VerificationStatus.REJECTED.value:
        state = "rejected"
    elif claims and not active_claims:
        state = "retired"
    elif active_claims and all(
        _enum_value(claim.verification_status)
        in {
            VerificationStatus.USER_CONFIRMED.value,
            VerificationStatus.USER_CORRECTED.value,
        }
        for claim in active_claims
    ):
        state = "confirmed"
    else:
        state = "pending"
        if active_claims:
            anomalies.append("profile_contains_unreviewed_claim")
    return {
        "review_state": state,
        "memory_layer": "L3",
        "memory_role": "profile",
        "review_anomaly": anomalies,
    }


def _enum_value(value: Any) -> str | None:
    if value is None:
        return None
    return str(getattr(value, "value", value))
