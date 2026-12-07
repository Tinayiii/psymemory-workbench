"""Local-only HTTP application for event capture and insight confirmation."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import traceback
import unicodedata
from dataclasses import asdict, dataclass, replace
from math import isfinite
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .application_contracts import (
    ApiValidationError,
    promotion_outcome_for as _promotion_outcome_for,
    require_scoped_review_command as _require_scoped_review_command,
    required_text as _required_text,
    serialize_confirmation as _serialize_confirmation,
    serialize_review_record as _serialize_review_record,
    serialize_node as _serialize,
)
from .domain_commands import (
    CommandReceipt,
    CommandStatus,
    DomainCommandError,
    DomainIdempotencyConflict,
    DomainNotFoundError,
    DomainRevisionConflict,
    DomainStateConflict,
    command_fingerprint,
    entity_revision,
)
from .eligibility import EligibilityPurpose, evaluate
from .event_invalidations import collect_event_invalidations, retire_exclusive_event_extractions
from .event_editing import (
    apply_complete_event_snapshot,
    event_revision_snapshot,
    restore_event_revision,
)
from .enums import (
    AnswerMemoryStatus,
    AnswerScope,
    AnswerStatus,
    AnswerType,
    ClusteringMethod,
    CopingStyle,
    DialogueInsightStatus,
    EdgeStatus,
    EdgeType,
    EmotionalTone,
    EventStatus,
    FrameworkType,
    ImportanceLevel,
    IdentityNameSource,
    IdentityNameTrust,
    InsightDecision,
    InsightReviewAction,
    InsightPayloadKind,
    MemoryOrigin,
    MemoryType,
    PersonIdentityCandidateKind,
    PersonIdentityCandidateStatus,
    PersonMentionResolutionStatus,
    PersonMentionType,
    PersonArchiveReason,
    PersonCardState,
    PersonRoleDomain,
    PersonRoleLabel,
    PersonStatus,
    PatternStatus,
    PatternCandidateReviewAction,
    PatternResourceReviewAction,
    PatternType,
    ProfileClaimStatus,
    ProfileSection,
    PromotionTarget,
    RelationshipType,
    ResourceEffectReviewAction,
    ResourceStatus,
    ResourceType,
    SchemaMode,
    SensitivityLevel,
    SourceType,
    VerificationStatus,
)
from .embeddings import (
    EmbeddingConfig,
    EmbeddingIndex,
    EmbeddingService,
    OpenAICompatibleEmbeddingClient,
    SchemaPrototypeIndex,
)
from .event_features import (
    event_recall_signature,
    is_recallable_event,
    is_timeline_event,
    person_features,
)
from .paged_collections import normalize_query
from .graph_workflow import (
    CANONICAL_LOOKUP,
    CANONICAL_VALUE_ALIASES,
    canonical_emotion_values as _canonical_emotion_values,
    canonical_signal_values as _canonical_signal_values,
    canonicalize_value as _canonicalize_value,
    event_label as _event_label,
    event_similarity_score as _event_similarity_score,
    is_graph_visible as _is_graph_visible,
    is_person_edge_visible_to_user as _is_person_edge_visible_to_user,
    merge_pattern_structures as _merge_pattern_structures,
    pattern_cluster_group_key as _pattern_cluster_group_key,
    pattern_display_payload as _pattern_display_payload,
    pattern_key as _pattern_key,
)
from .edge_contract import resource_effect_context_key, resource_effect_edge_status
from .extraction_operations import (
    ExtractionOperationRunner,
    OperationNotFoundError,
    operation_public_payload,
)
from .local_application import LocalApplication, LocalApplicationPort
from .local_database import InsightConfirmation, SQLiteMemoryStore
from .memory_store_versions import MemoryStoreVersionCatalog
from .model_config import (
    load_extraction_model_config,
    load_model_config,
    load_pattern_semantic_model_config,
    model_settings_changes,
    save_model_settings,
    model_settings_snapshot,
)
from .outbound_gateway import OutboundGateway, OutboundPolicyProfile
from .network_policy import (
    assert_live_model_request_allowed,
    assert_network_target_allowed,
    assert_real_adapter_allowed,
    live_model_output_token_limit,
    live_model_timeout_seconds,
)
from .pattern_workflow import (
    PATTERN_ANALYSIS_VERSION,
    pattern_event_version,
    prioritized_pattern_pairs,
    stale_insight_event_ids,
)
from .profile_workflow import (
    ProfileEvidenceStaleError,
    project_profile_candidate,
    validate_profile_candidate_evidence_versions,
)
from .person_identity import current_identity_event_version, prepare_identity_event
from .review_contracts import review_projection
from .review_queue import ReviewQueueWorkflow, insight_review_stage
from .insight_lifecycle import should_preserve_candidate_after_evidence_loss
from .resource_candidates import managed_candidate, project_resource_queue
from .read_snapshot import MemoryStoreReadSnapshot
from .resource_review import (
    CandidateEffectDisposition,
    CandidateEffectSubmission,
    ResourceEffectField,
    effect_context_has_content as _effect_context_has_content,
    normalize_effect_decision,
    resource_effect_fingerprint_discriminator,
    resource_effect_intent,
    resolve_candidate_effect_submission,
)
from .source_archive import (
    event_source_archive_ids,
    SourceArchiveWrite,
    extracted_source_archive_ids,
    is_manual_extraction_source as _is_manual_extraction_source,
    is_reviewed_source_archive as _is_reviewed_source_chunk,
    is_source_archive,
    is_source_chunk as _is_source_chunk,
    normalize_source_archive_text,
    source_archive_payload,
    source_review_reasons as _source_review_reasons,
)
from .simulation_workflow import ChatCompletionPort
from .understanding_update import (
    L2_TASK_ORDER,
    ProductUnderstandingUpdateAdapters,
    UnderstandingUpdateWorkflow,
)
from .models import (
    AnswerMemory,
    AnswerRevision,
    DialogueInsight,
    InsightReviewRecord,
    Edge,
    EmotionChain,
    emotion_chain_review_key,
    EventFact,
    EventMemory,
    PatternBeliefMemory,
    PatternCandidateReview,
    PatternResourceReviewRecord,
    PatternStructure,
    PersonIdentityCandidate,
    IdentityName,
    PersonMention,
    PersonMemory,
    PersonProfileEffect,
    PersonRoleAssignment,
    ProfileClaim,
    ProfileClaimRevision,
    ResourceMemory,
    ResourceEffectReviewRecord,
    SchemaApplicability,
    UserDynamicsProfile,
    utc_now,
)
from .promotion import canonical_review_content
from .profile_sources import validate_profile_sources
from .pattern_recall import (
    apply_embedding_assisted_score,
    event_schema_applicability,
    has_semantic_pattern,
    pattern_stability_score,
    event_projection_applicability,
    should_skip_maladaptive_link,
    structure_dimension_matches,
)
from .privacy import preview_outbound
from .person_identity import (
    direct_person_matches,
    exact_person_matches,
    is_identity_candidate_eligible,
    map_role_labels,
    mention_from_raw,
    mentions_from_event_payload,
    normalize_person_name,
    remove_role_suffix,
    role_domain,
)
from .schema_catalog import schema_catalog_index, schema_catalog_metadata, validate_schema_signal
from .scoring import (
    cluster_confidence,
    effective_event_confidence,
    event_similarity_metrics,
)


@dataclass(frozen=True, slots=True)
class DashboardSideProjection:
    """Captured non-graph inputs used to assemble one dashboard response."""

    identity_jobs: tuple[Any, ...]
    person_review_counts: dict[str, int]
    confirmations: tuple[Any, ...]
    insight_reviews: tuple[Any, ...]
    pattern_candidate_reviews: tuple[Any, ...]
    resource_effect_reviews: tuple[Any, ...]
    pattern_resource_reviews: tuple[Any, ...]
    privacy: dict[str, Any]
    memory_store: dict[str, Any]
    model: dict[str, Any]
    runtime_capabilities: dict[str, Any]


DEFAULT_USER_ID = "local-user"
DEFAULT_DATABASE = Path(".data/psy_growth.db")
STATIC_ROOT = Path(__file__).parent / "web"
MAX_CHUNKS_PER_EXTRACTION_REQUEST = 3
MAX_CHARS_PER_EXTRACTION_REQUEST = 5_000
MAX_PATTERN_LINK_PROPOSALS_PER_RUN = 10
MAX_PATTERN_CLUSTER_EVENTS = 8
MIN_PATTERN_LINK_SCORE = 4
PROFILE_ANALYSIS_VERSION = "hybrid-v1"
MAX_PROFILE_NEW_EVENTS_PER_RUN = 8
MAX_PROFILE_CANDIDATE_EVENTS = 18
MAX_PROFILE_NEIGHBORS_PER_SEED = 5

RESTORABLE_INSIGHT_REVIEW_TYPES = {
    InsightPayloadKind.MEANING: "event_insight",
    InsightPayloadKind.EMOTION_CHAIN: "event_insight",
    InsightPayloadKind.RESOURCE: "resource_candidate",
    InsightPayloadKind.PATTERN: "pattern_candidate",
    InsightPayloadKind.EDGE: "pattern_candidate",
    InsightPayloadKind.USER_PROFILE_FIELD: "profile_candidate",
}


RESOURCE_EDITABLE_FIELDS = (
    "helps_with_emotion",
    "helps_with_condition",
    "usage_condition_details",
    "effective_when",
    "ineffective_when",
    "effect",
    "perceived_effectiveness",
)


def _resource_name_key(value: Any) -> str:
    """Normalize resource names for suggestions without making identity automatic."""

    text = unicodedata.normalize("NFKC", str(value or "")).strip().casefold()
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", text, flags=re.UNICODE)


def _resource_evidence_id(event_id: str, resource_id: str) -> str:
    payload = "\x1f".join((str(event_id), str(resource_id), EdgeType.USED_RESOURCE.value))
    return "resource-evidence:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _normalize_effect_context(value: Any) -> Any:
    """Normalize a user-provided effect context without including evidence text."""

    if isinstance(value, str):
        return value.strip()[:500]
    if isinstance(value, dict):
        normalized: dict[str, Any] = {}
        for key, child in value.items():
            name = str(key).strip()[:80]
            if not name:
                continue
            normalized[name] = _normalize_effect_context(child)
        return normalized
    if isinstance(value, (list, tuple)):
        return [_normalize_effect_context(item) for item in value[:20]]
    if value is None:
        return ""
    return str(value).strip()[:500]


def _effect_evidence_fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _effect_item_context_key(item: Any) -> str:
    if not isinstance(item, dict):
        return ""
    return str(
        item.get("effect_context_key")
        or item.get("context_id")
        or item.get("context_key")
        or ""
    ).strip()


def _effect_item_revisions(item: dict[str, Any]) -> list[dict[str, Any]]:
    raw = item.get("revisions")
    if not isinstance(raw, list):
        raw = item.get("evidence_history")
    if not isinstance(raw, list):
        raw = []
    return [dict(value) for value in raw if isinstance(value, dict)]


def _resource_effect_items(edge: Edge | None) -> list[dict[str, Any]]:
    if edge is None:
        return []
    raw = edge.properties.get("evidence_items")
    if not isinstance(raw, list):
        return []
    return [dict(item) for item in raw if isinstance(item, dict)]


def _pattern_resource_relation_id(pattern_id: str, resource_id: str) -> str:
    """Return the stable identity for one pattern/resource relationship.

    The relationship itself, rather than an individual review command, is
    the graph identity.  This is what lets corrections and re-confirmations
    update one natural-key edge while keeping their audit history append-only.
    """

    payload = "\x1f".join((str(pattern_id), str(resource_id), EdgeType.PATTERN_RESOURCE.value))
    return "pattern-resource:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _pattern_resource_items(edge: Edge | None) -> list[dict[str, Any]]:
    if edge is None:
        return []
    raw = edge.properties.get("evidence_items")
    if not isinstance(raw, list):
        return []
    return [dict(item) for item in raw if isinstance(item, dict)]


def _relation_value_has_content(value: Any) -> bool:
    """Reject blank relationship evidence/conditions at the app boundary."""

    return _effect_context_has_content(value)


def _pattern_resource_relation_payload(
    edge: Edge,
    *,
    pattern: PatternBeliefMemory,
    resource: ResourceMemory,
    reviews: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Project one physical PATTERN_RESOURCE edge for both reverse views."""

    properties = edge.properties if isinstance(edge.properties, dict) else {}
    items = _pattern_resource_items(edge)
    active_items = [item for item in items if str(item.get("status") or "active") == "active"]
    current = active_items[-1] if active_items else (items[-1] if items else {})
    status = edge.status.value if isinstance(edge.status, EdgeStatus) else str(edge.status)
    if pattern.status == PatternStatus.RETIRED or resource.status == ResourceStatus.RETIRED:
        # Endpoint retirement is terminal for the relationship even if a
        # legacy row was not rewritten by the lifecycle command.
        status = EdgeStatus.RETIRED.value
    edge_for_view = (
        edge.model_copy(update={"status": EdgeStatus.RETIRED})
        if status == EdgeStatus.RETIRED.value and edge.status != EdgeStatus.RETIRED
        else edge
    )
    edge_projection = _serialize(edge_for_view)
    physical_status = status
    review_state = str(edge_projection.get("review_state") or physical_status)
    relationship_evidence = current.get(
        "relationship_evidence", properties.get("relationship_evidence")
    )
    applicability = current.get(
        "applicability_conditions", properties.get("applicability_conditions")
    )
    evidence_event_ids = current.get(
        "evidence_event_ids", properties.get("evidence_event_ids", [])
    )
    event_versions = current.get("event_versions", properties.get("event_versions", {}))
    review_history = current.get("review_history", properties.get("review_history", []))
    revisions = current.get("revisions", properties.get("revisions", []))
    review_history_records = [
        dict(item)
        for item in (reviews or [])
        if isinstance(item, dict)
        and str(item.get("pattern_id") or "") == pattern.id
        and str(item.get("resource_id") or "") == resource.id
    ]
    return {
        "relation_id": str(
            current.get("relation_id")
            or properties.get("relation_id")
            or _pattern_resource_relation_id(pattern.id, resource.id)
        ),
        "pattern_id": pattern.id,
        "resource_id": resource.id,
        "pattern": _serialize(pattern),
        "resource": _serialize(resource),
        "edge": edge_projection,
        # Keep the relation's public status aligned with the graph read
        # model.  The physical lifecycle value remains available separately
        # for audit and repair tooling, so a legacy confirmed row missing
        # current contract fields is never presented as newly confirmed.
        "status": review_state,
        "review_state": review_state,
        "review_anomaly": edge_projection.get("review_anomaly", []),
        "historical_review_state": edge_projection.get("historical_review_state"),
        "physical_status": physical_status,
        "relationship_evidence": relationship_evidence,
        "applicability_conditions": applicability,
        "evidence_event_ids": list(evidence_event_ids) if isinstance(evidence_event_ids, list) else [],
        "event_versions": dict(event_versions) if isinstance(event_versions, dict) else {},
        "pattern_version": current.get("pattern_version", properties.get("pattern_version")),
        "resource_version": current.get("resource_version", properties.get("resource_version")),
        "review_record_id": current.get("review_record_id", properties.get("review_record_id")),
        "review_action": current.get("review_action", properties.get("review_action")),
        "review_history": [dict(item) for item in review_history if isinstance(item, dict)]
        if isinstance(review_history, list)
        else [],
        "revisions": [dict(item) for item in revisions if isinstance(item, dict)]
        if isinstance(revisions, list)
        else [],
        "evidence_items": items,
        "evidence_review_status": current.get(
            "evidence_review_status", properties.get("evidence_review_status", "current")
        ),
        "evidence_review_reason": current.get(
            "evidence_review_reason", properties.get("evidence_review_reason")
        ),
        "review_history_records": review_history_records,
    }


def _pattern_association_id(event_id: str, pattern_id: str) -> str:
    """Return the stable identity shared by both physical pattern projections."""

    payload = "\x1f".join(sorted((str(event_id), str(pattern_id))))
    return "assoc-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _pattern_projection_edges(
    pattern: PatternBeliefMemory,
    events: list[EventMemory],
    *,
    status: EdgeStatus,
    source_insight_id: str | None = None,
    evidence_review_status: str = "current",
    evidence_review_reason: str = "",
    evidence_review_event_ids: list[str] | None = None,
    retired_reason: str = "",
) -> list[Edge]:
    """Build the two synchronized physical projections of one pattern fact.

    ``pattern_instance`` (event -> pattern) and ``pattern_evidence``
    (pattern -> event) deliberately carry the same association and evidence
    versions.  Their endpoint-specific ``related_object_versions`` remain
    directional so the edge contract can still audit each physical row.
    """

    review_event_ids = list(
        dict.fromkeys(
            str(item).strip()
            for item in (evidence_review_event_ids or [])
            if str(item).strip()
        )
    )
    created_from = str(source_insight_id or pattern.source_insight_id or "").strip()
    edges: list[Edge] = []
    for event in events:
        association_id = _pattern_association_id(event.id, pattern.id)
        event_version = event.updated_at.isoformat()
        pattern_version = pattern.updated_at.isoformat()
        evidence_summary = {
            "event_id": event.id,
            "event_version": event_version,
            "pattern_id": pattern.id,
            "pattern_version": pattern_version,
            "pattern_name": pattern.pattern_name,
        }
        evidence_item = {
            "evidence_id": f"{association_id}:evidence",
            "association_id": association_id,
            "event_id": event.id,
            "pattern_id": pattern.id,
            "event_version": event_version,
            "pattern_version": pattern_version,
            "evidence_summary": evidence_summary,
            "evidence_review_status": evidence_review_status,
            "status": "retired" if status == EdgeStatus.RETIRED else status.value,
        }
        common_properties = {
            "created_from": created_from,
            "source": "pattern_promotion",
            "creation_reason": "pattern_confirmed",
            "association_id": association_id,
            "event_versions": {event.id: event_version},
            "pattern_version": pattern_version,
            "evidence_summary": evidence_summary,
            "evidence_event_ids": [event.id],
            "evidence_review_status": evidence_review_status,
            "evidence_review_reason": evidence_review_reason,
            "evidence_review_event_ids": review_event_ids,
            "retired_reason": retired_reason,
            "user_confirmed": status == EdgeStatus.CONFIRMED,
            "evidence_items": [evidence_item],
        }
        edges.extend(
            [
                Edge(
                    user_id=pattern.user_id,
                    source_id=event.id,
                    target_id=pattern.id,
                    edge_type=EdgeType.PATTERN_INSTANCE,
                    status=status,
                    confidence=pattern.confidence,
                    properties={
                        **common_properties,
                        "related_object_versions": {
                            "source": {"id": event.id, "version": event_version},
                            "target": {"id": pattern.id, "version": pattern_version},
                        },
                    },
                ),
                Edge(
                    user_id=pattern.user_id,
                    source_id=pattern.id,
                    target_id=event.id,
                    edge_type=EdgeType.PATTERN_EVIDENCE,
                    status=status,
                    confidence=pattern.confidence,
                    properties={
                        **common_properties,
                        "related_object_versions": {
                            "source": {"id": pattern.id, "version": pattern_version},
                            "target": {"id": event.id, "version": event_version},
                        },
                    },
                ),
            ]
        )
    return edges


def _is_physical_lifecycle_retired(node: Any) -> bool:
    value = str(
        getattr(getattr(node, "status", None), "value", "")
        or getattr(node, "status", "")
    )
    return value in {"retired", "archived", "merged", "ignored"}


class LocalProductService:
    def __init__(
        self,
        repository: SQLiteMemoryStore,
        *,
        embedding_service: EmbeddingService | None = None,
        memory_store_version_catalog: MemoryStoreVersionCatalog | None = None,
        chat_completion: ChatCompletionPort | None = None,
        operation_runner: ExtractionOperationRunner | None = None,
        store_id: str | None = None,
    ) -> None:
        chat_completion_adapter = chat_completion or _call_chat_completions
        self.outbound_gateway = OutboundGateway(
            repository,
            chat_completion=chat_completion_adapter,
        )
        if embedding_service is None:
            embedding_service = EmbeddingService(
                repository,
                outbound_gateway=self.outbound_gateway,
            )
        self.application = LocalApplication.build(
            repository,
            embedding_service=embedding_service,
            runtime_capabilities=self.runtime_capabilities,
            chat_completion=chat_completion_adapter,
            outbound_gateway=self.outbound_gateway,
            model_config_loader=load_model_config,
            extraction_model_config_loader=load_extraction_model_config,
            pattern_semantic_model_config_loader=(
                load_pattern_semantic_model_config
            ),
            operation_runner=operation_runner,
            store_id=store_id or repository.store_version_id,
        )
        self.repository = self.application.repository
        self.embedding_service = self.application.embedding_service
        self.identity_workflow = self.application.identity
        self.source_archive_workflow = self.application.source_archive
        self.graph_workflow = self.application.graph
        self.pattern_workflow = self.application.pattern
        self.pattern_workflow.bind_service(self)
        self.profile_workflow = self.application.profile
        self.extraction_workflow = self.application.extraction
        self.operation_runner = self.extraction_workflow.operation_runner
        self.simulation_workflow = self.application.simulation
        self.review_queue_workflow = ReviewQueueWorkflow(
            self.repository,
            item_serializer=self._review_queue_item,
        )
        understanding_update_adapters = ProductUnderstandingUpdateAdapters(self)
        self.understanding_update_workflow = UnderstandingUpdateWorkflow(
            self.repository,
            adapters=understanding_update_adapters.mapping(),
            policy_summary_loader=understanding_update_adapters.policy_summary,
        )
        self.understanding_update_workflow.recover_interrupted_operations()
        self.memory_store_version_catalog = (
            memory_store_version_catalog or MemoryStoreVersionCatalog(self.repository)
        )

    def _profile_claim_with_connection(
        self,
        connection: Any,
        user_id: str,
        claim_id: str,
    ) -> tuple[UserDynamicsProfile, ProfileSection, ProfileClaim] | None:
        rows = connection.execute(
            """
            SELECT id FROM memories
            WHERE user_id = ? AND memory_type = ?
            ORDER BY updated_at DESC
            """,
            (user_id, MemoryType.USER_DYNAMICS_PROFILE.value),
        ).fetchall()
        for row in rows:
            profile = self.repository._get_memory_with_connection(
                connection,
                str(row["id"]),
            )
            if not isinstance(profile, UserDynamicsProfile):
                continue
            for section in ProfileSection:
                for claim in getattr(profile, section.value, []):
                    if claim.id == claim_id:
                        return profile, section, claim
        return None

    def _lifecycle_command(
        self,
        entity_kind: str,
        entity_id: str,
        payload: dict[str, Any],
        expected_type: type[Any],
    ) -> dict[str, Any]:
        """Apply one explicit user stop/restore command in one SQLite tx."""

        if entity_kind not in {"resource", "pattern", "answer", "profile_claim"}:
            raise ValueError("不支持的理解类型")
        user_id = _required_text(payload, "user_id", 100, label="用户")
        requested_store_id = _required_text(payload, "store_id", 120, label="记忆库")
        if requested_store_id != self.repository.store_version_id:
            raise DomainStateConflict("记忆库已切换，请刷新后重试")
        action = str(payload.get("action") or "").strip().lower()
        if action not in {"retire", "restore"}:
            raise ApiValidationError(
                "action只能是 retire 或 restore",
                field="action",
                code="invalid_input",
            )
        expected_revision = str(payload.get("expected_revision") or "").strip()
        expected_updated_at = str(payload.get("expected_updated_at") or "").strip()
        if not expected_revision and not expected_updated_at:
            raise ApiValidationError(
                "生命周期命令必须包含当前记录版本",
                field="expected_revision",
                code="required",
            )
        command_id = str(
            payload.get("command_id") or payload.get("idempotency_key") or ""
        ).strip()
        if not command_id:
            raise ApiValidationError(
                "生命周期命令必须包含稳定命令标识",
                field="command_id",
                code="required",
            )
        entity_id = str(entity_id or "").strip()
        if not entity_id:
            raise ApiValidationError("对象标识不能为空", field="entity_id", code="required")

        semantic_payload = {
            key: value
            for key, value in payload.items()
            if key
            not in {
                "command_id",
                "idempotency_key",
                "expected_revision",
                "expected_updated_at",
            }
        }
        semantic_payload.update(
            {
                "entity_kind": entity_kind,
                "entity_id": entity_id,
                "command_type": "understanding.lifecycle",
            }
        )
        payload_fingerprint = command_fingerprint(semantic_payload)
        command_type = f"{entity_kind}.lifecycle"

        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing_row = connection.execute(
                """
                SELECT payload_fingerprint, result_snapshot_json, receipt_json
                FROM domain_command_records
                WHERE user_id = ? AND command_id = ?
                """,
                (user_id, command_id),
            ).fetchone()
            if existing_row is not None:
                if existing_row["payload_fingerprint"] != payload_fingerprint:
                    raise DomainIdempotencyConflict()
                stored_receipt = json.loads(existing_row["receipt_json"])
                receipt = CommandReceipt(
                    command_id=command_id,
                    status=CommandStatus.REPLAYED,
                    entity_revision=str(stored_receipt["entity_revision"]),
                    store_id=str(stored_receipt["store_id"]),
                    invalidations=tuple(stored_receipt.get("invalidations") or ()),
                    operation_id=stored_receipt.get("operation_id"),
                )
                result = json.loads(existing_row["result_snapshot_json"])
                response = dict(result)
                response["receipt"] = receipt.as_dict()
                response["idempotent_replay"] = True
                return response

            current: Any | None = None
            profile: UserDynamicsProfile | None = None
            profile_section: ProfileSection | None = None
            if entity_kind == "profile_claim":
                claim_context = self._profile_claim_with_connection(
                    connection,
                    user_id,
                    entity_id,
                )
                if claim_context is None:
                    raise DomainNotFoundError("画像条目不存在")
                profile, profile_section, current = claim_context
            else:
                current = self.repository._get_memory_with_connection(
                    connection,
                    entity_id,
                )
                if not isinstance(current, expected_type) or current.user_id != user_id:
                    raise DomainNotFoundError("理解对象不存在")

            current_revision = entity_revision(current)
            accepted_revisions = {current_revision}
            revision_number = getattr(current, "revision", None)
            if revision_number is not None:
                accepted_revisions.add(str(revision_number))
            if expected_revision and expected_revision not in accepted_revisions:
                raise DomainRevisionConflict(
                    details={
                        "latest": {
                            "entity": current.model_dump(mode="json"),
                            "revision": current_revision,
                        },
                        "draft": {"expected_revision": expected_revision},
                    }
                )
            if expected_updated_at:
                updated_at = getattr(current, "updated_at", None)
                actual_updated_at = updated_at.isoformat() if updated_at else ""
                if expected_updated_at.replace("Z", "+00:00") != actual_updated_at:
                    raise DomainRevisionConflict(
                        details={
                            "latest": {
                                "entity": current.model_dump(mode="json"),
                                "revision": current_revision,
                            },
                            "draft": {"expected_updated_at": expected_updated_at},
                        }
                    )

            verification = str(
                getattr(getattr(current, "verification_status", None), "value", "")
                or getattr(current, "verification_status", "")
            )
            if verification == VerificationStatus.REJECTED.value:
                raise DomainStateConflict(
                    "被拒绝的内容不能恢复使用，请从拒绝记录恢复到待判断"
                )
            override_row = connection.execute(
                """
                SELECT * FROM entity_lifecycle_overrides
                WHERE user_id = ? AND store_id = ? AND entity_kind = ? AND entity_id = ?
                """,
                (user_id, self.repository.store_version_id, entity_kind, entity_id),
            ).fetchone()
            previous_override = (
                self.repository._lifecycle_override_payload(override_row)
                if override_row is not None
                else None
            )
            physically_retired = _is_physical_lifecycle_retired(current)
            legacy_user_retired = bool(
                previous_override
                and previous_override.get("state") == "retired"
                and previous_override.get("reason") == "legacy_user_retire"
            )
            if physically_retired and not (
                action == "restore" and legacy_user_retired
            ):
                raise DomainStateConflict(
                    "这条内容已经由系统或旧审核流程停用，不能当作用户停用恢复"
                )
            current_state = str(
                previous_override.get("state") if previous_override else "active"
            )
            if action == "restore" and current_state != "retired":
                raise DomainStateConflict("只有用户主动停用的内容可以恢复使用")
            if action == "retire" and current_state == "retired":
                next_state = "retired"
                changed = False
                next_revision = int(previous_override.get("revision") or 1)
            else:
                next_state = "retired" if action == "retire" else "active"
                changed = current_state != next_state
                next_revision = int(
                    (previous_override or {}).get("revision") or 0
                ) + 1

            before_current = current
            restored_to_pending = False
            if action == "restore" and physically_retired and legacy_user_retired:
                restored_at = utc_now()
                if isinstance(current, AnswerMemory):
                    current = AnswerMemory.model_validate(
                        current.model_copy(
                            update={
                                "status": AnswerMemoryStatus.NEEDS_REVIEW,
                                "answer_status": AnswerStatus.HYPOTHESIS,
                                "verification_status": VerificationStatus.UNREVIEWED,
                                "user_verified": False,
                                "updated_at": restored_at,
                            }
                        ).model_dump(mode="python")
                    )
                    current = self.repository._save_memory_with_connection(
                        connection,
                        current,
                    )
                elif (
                    isinstance(current, ProfileClaim)
                    and profile is not None
                    and profile_section is not None
                ):
                    current = current.model_copy(
                        update={
                            "status": ProfileClaimStatus.REVISED,
                            "verification_status": VerificationStatus.UNREVIEWED,
                            "evidence_review_status": "current",
                            "updated_at": restored_at,
                        }
                    )
                    claims = [
                        current if claim.id == entity_id else claim
                        for claim in getattr(profile, profile_section.value)
                    ]
                    profile = self.repository._save_memory_with_connection(
                        connection,
                        profile.model_copy(
                            update={
                                profile_section.value: claims,
                                "updated_at": restored_at,
                            }
                        ),
                        sync_profile_sources=False,
                    )
                restored_to_pending = True

            now = utc_now().isoformat()
            if not changed and action == "retire":
                override = previous_override
            else:
                override = self.repository._save_lifecycle_override_with_connection(
                    connection,
                    user_id=user_id,
                    entity_kind=entity_kind,
                    entity_id=entity_id,
                    state=next_state,
                    revision=next_revision,
                    command_id=command_id,
                    previous_state={
                        "entity": before_current.model_dump(mode="json"),
                        "override": previous_override,
                    },
                    reason=f"user_{action}",
                    created_at=now,
                )

            invalidations = [
                {
                    "kind": entity_kind,
                    "entity_ids": [entity_id],
                    "action": f"lifecycle_{action}",
                }
            ]
            if changed:
                change_source = profile if profile is not None else current
                self.repository._save_memory_change_with_connection(
                    connection,
                    user_id=user_id,
                    command_id=command_id,
                    source_memory_id=change_source.id,
                    source_revision=entity_revision(change_source),
                    change_kind="understanding_lifecycle",
                    reason=f"user_{action}",
                    affected=invalidations,
                    created_at=now,
                )

            lifecycle_revision = command_fingerprint(
                {
                    "entity_revision": entity_revision(current),
                    "state": next_state,
                    "revision": int(override.get("revision") or next_revision),
                }
            )
            result = {
                "entity_kind": entity_kind,
                "entity_id": entity_id,
                "action": action,
                "changed": changed,
                "lifecycle": {
                    "state": next_state,
                    "revision": int(override.get("revision") or next_revision),
                    "lifecycle_revision": lifecycle_revision,
                    "reason": f"user_{action}",
                    "can_restore_use": next_state == "retired",
                },
                "entity": _serialize(current),
                "message": (
                    "已停用，仍可在归档中查看；不会再用于AI理解"
                    if action == "retire"
                    else (
                        "已恢复到待判断状态；不会直接恢复为已确认"
                        if restored_to_pending
                        else "已恢复使用资格，相关理解仍需按待更新状态处理"
                    )
                ),
            }
            receipt = CommandReceipt(
                command_id=command_id,
                status=CommandStatus.APPLIED,
                entity_revision=entity_revision(current),
                store_id=self.repository.store_version_id,
                invalidations=tuple(invalidations if changed else ()),
            )
            self.repository._save_domain_command_with_connection(
                connection,
                user_id=user_id,
                store_id=self.repository.store_version_id,
                command_id=command_id,
                command_type=command_type,
                subject_id=entity_id,
                payload_fingerprint=payload_fingerprint,
                before_snapshot={
                    "entity": before_current.model_dump(mode="json"),
                    "lifecycle": previous_override,
                },
                result_snapshot=result,
                receipt=receipt.as_dict(),
                created_at=now,
            )
        response = dict(result)
        response["receipt"] = receipt.as_dict()
        return response

    def resource_lifecycle(self, resource_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._lifecycle_command(
            "resource",
            resource_id,
            payload,
            ResourceMemory,
        )

    def pattern_lifecycle(self, pattern_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._lifecycle_command(
            "pattern",
            pattern_id,
            payload,
            PatternBeliefMemory,
        )

    def answer_lifecycle(self, answer_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._lifecycle_command(
            "answer",
            answer_id,
            payload,
            AnswerMemory,
        )

    def profile_claim_lifecycle(self, claim_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._lifecycle_command(
            "profile_claim",
            claim_id,
            payload,
            ProfileClaim,
        )

    def _embedding_outbound_allowed(
        self,
        user_id: str,
        events: list[EventMemory],
        explicit_consent: bool,
    ) -> tuple[bool, str | None]:
        """Gate app-triggered embedding calls through the persistent policy."""
        sensitivity = SensitivityLevel.NORMAL
        if any(event.sensitivity == SensitivityLevel.TRAUMA for event in events):
            sensitivity = SensitivityLevel.TRAUMA
        elif any(event.sensitivity == SensitivityLevel.SENSITIVE for event in events):
            sensitivity = SensitivityLevel.SENSITIVE
        del explicit_consent
        profile = self.outbound_gateway.policy_profile(
            user_id,
            model_config=self.embedding_service.config,
        )
        reasons = profile.blocked_reasons(sensitivity)
        if not self.embedding_service.config.enabled:
            reasons.append("embedding 功能开关未开启")
        if not self.embedding_service.config.network_enabled:
            reasons.append("embedding 网络策略未开启")
        reasons = list(dict.fromkeys(reasons))
        return not reasons, "；".join(reasons) if reasons else None

    def dashboard(self, user_id: str) -> dict[str, Any]:
        return self._dashboard(user_id, read_only=False, include_long_lists=True)

    def dashboard_read_only(self, user_id: str) -> dict[str, Any]:
        """Build the dashboard without lazy archive reconciliation writes."""

        return self._dashboard(user_id, read_only=True, include_long_lists=True)

    def dashboard_summary(self, user_id: str) -> dict[str, Any]:
        """Build the workbench projection without the paged timeline/archive lists."""

        return self._dashboard(user_id, read_only=False, include_long_lists=False)

    def dashboard_summary_read_only(self, user_id: str) -> dict[str, Any]:
        """Build the compact projection while upgrade gates keep writes frozen."""

        return self._dashboard(user_id, read_only=True, include_long_lists=False)

    def review_queue(
        self,
        user_id: str,
        *,
        stage: str,
        limit: int = 20,
        cursor: str | None = None,
        generation: str | None = None,
    ) -> dict[str, Any]:
        return self.review_queue_workflow.read(
            user_id,
            stage=stage,
            limit=limit,
            cursor=cursor,
            generation=generation,
        )

    def timeline_page(
        self,
        user_id: str,
        *,
        limit: int = 30,
        cursor: str | None = None,
        generation: str | None = None,
        query: str = "",
    ) -> dict[str, Any]:
        result = self.repository.timeline_page_slice(
            user_id,
            limit=limit,
            cursor=cursor,
            generation=generation,
            query=query,
        )
        event_source_ids = result.pop("source_archive_ids")
        payloads: list[dict[str, Any]] = []
        for item in result["items"]:
            payload = _serialize(item)
            payload["source_archive_id"] = event_source_ids.get(item.id)
            payloads.append(payload)
        result["items"] = payloads
        result["query"] = normalize_query(query)
        return result

    def source_archive_page(
        self,
        user_id: str,
        *,
        limit: int = 24,
        cursor: str | None = None,
        generation: str | None = None,
        query: str = "",
        review_filter: str = "all",
        extraction_filter: str = "all",
    ) -> dict[str, Any]:
        normalized_review = review_filter if review_filter in {"all", "unmodified", "modified"} else "all"
        normalized_extraction = (
            extraction_filter
            if extraction_filter in {"all", "unextracted", "extracted", "pending_reextract"}
            else "all"
        )
        result = self.repository.source_archive_page_slice(
            user_id,
            limit=limit,
            cursor=cursor,
            generation=generation,
            query=query,
            review_filter=normalized_review,
            extraction_filter=normalized_extraction,
        )
        entries = result.pop("entries")
        payloads: list[dict[str, Any]] = []
        for entry in entries:
            item = entry["memory"]
            state = {
                "status": entry["extraction_status"],
                "head": entry["head"],
                "current_source_input_fingerprint": entry[
                    "current_source_input_fingerprint"
                ],
            }
            claim = entry["claim"]
            payloads.append(source_archive_payload(
                item,
                extracted_ids={item.id} if entry["extraction_status"] in {"extracted", "pending_reextract"} else set(),
                processing_ids={item.id} if claim else set(),
                processing_claims={item.id: claim} if claim else {},
                extraction_states={item.id: state},
            ))
        result["items"] = payloads
        result["query"] = normalize_query(query)
        result["review_filter"] = normalized_review
        result["extraction_filter"] = normalized_extraction
        return result

    def _review_queue_item(self, insight: DialogueInsight) -> dict[str, Any]:
        payload = (
            project_profile_candidate(insight, self.repository)
            if insight.payload_kind == InsightPayloadKind.USER_PROFILE_FIELD
            else _serialize(insight)
        )
        if (
            insight.payload_kind == InsightPayloadKind.RESOURCE
            and insight.metadata.get("candidate_source") == "event_resource_candidates"
        ):
            payload["metadata"] = {
                **(payload.get("metadata") or {}),
                "resource_matches": self._resource_matches(
                    insight.user_id,
                    name=(insight.metadata or {}).get("name"),
                    resource_type=(insight.metadata or {}).get("resource_type"),
                ),
            }
        return payload

    def _dashboard(
        self,
        user_id: str,
        *,
        read_only: bool,
        include_long_lists: bool,
    ) -> dict[str, Any]:
        if not read_only:
            self.source_archive_workflow.prepare(user_id)
        snapshot = self.repository.read_snapshot(
            user_id,
            include_dashboard_context=True,
        )
        side_projection = DashboardSideProjection(
            identity_jobs=tuple(
                self.identity_workflow.identity_postprocess_jobs(user_id)["jobs"]
            ),
            person_review_counts=dict(self._person_identity_counts(user_id)),
            confirmations=tuple(self.repository.list_confirmations(user_id)),
            insight_reviews=tuple(self.repository.list_insight_reviews(user_id)),
            pattern_candidate_reviews=tuple(
                self.repository.list_pattern_candidate_reviews(user_id)
            ),
            resource_effect_reviews=tuple(
                self.repository.list_resource_effect_reviews(user_id)
            ),
            pattern_resource_reviews=tuple(
                self.repository.list_pattern_resource_reviews(user_id)
            ),
            privacy=asdict(self.repository.privacy_settings(user_id)),
            memory_store=self.memory_store_versions(user_id),
            model=load_model_config().public_dict(),
            runtime_capabilities=self.runtime_capabilities(
                user_id,
                enforce_per_request_consent=False,
            ),
        )
        return self._dashboard_from_snapshot(
            user_id,
            snapshot,
            side_projection,
            include_long_lists=include_long_lists,
        )

    def _dashboard_from_snapshot(
        self,
        user_id: str,
        snapshot: MemoryStoreReadSnapshot,
        side_projection: DashboardSideProjection,
        *,
        include_long_lists: bool = True,
    ) -> dict[str, Any]:
        memories = snapshot.list_memories(user_id)
        archive_entries = []
        if include_long_lists:
            archive_entries, _ = self.source_archive_workflow.archive_entries(
                user_id,
                reconcile=False,
                memories=memories,
                read_source=snapshot,
            )
        pending = project_resource_queue(snapshot, user_id, nodes=memories)
        accepted = [
            item
            for item in memories
            if isinstance(item, DialogueInsight)
            and item.status == DialogueInsightStatus.ACCEPTED
        ]
        identity_jobs = list(side_projection.identity_jobs)
        resource_candidates = [
            item
            for item in pending
            if item.payload_kind == InsightPayloadKind.RESOURCE
            and item.metadata.get("candidate_source") == "event_resource_candidates"
        ]
        resource_candidate_ids = {item.id for item in resource_candidates}
        event_nodes = [
            item for item in memories if isinstance(item, EventMemory)
        ]
        source_chunks = [
            item for item in archive_entries if item.get("archive_kind") == "source_chunk"
        ]
        events = [
            item
            for item in event_nodes
            if not is_source_archive(item)
            and is_timeline_event(item)
        ]
        event_source_ids = event_source_archive_ids(
            events, archive_entries, snapshot.list_edges(user_id),
        )
        event_payloads = []
        projected_events = events if include_long_lists else events[:12]
        for event in projected_events:
            payload = _serialize(event)
            payload["source_archive_id"] = event_source_ids.get(event.id)
            event_payloads.append(payload)
        pending_payloads = []
        resource_payloads = []
        for item in pending:
            payload = (
                project_profile_candidate(item, self.repository)
                if item.payload_kind == InsightPayloadKind.USER_PROFILE_FIELD
                else _serialize(item)
            )
            if item.id in resource_candidate_ids:
                payload["metadata"] = {
                    **(payload.get("metadata") or {}),
                    "resource_matches": self._resource_matches(
                        user_id,
                        name=(item.metadata or {}).get("name"),
                        resource_type=(item.metadata or {}).get("resource_type"),
                        memory_source=snapshot,
                    ),
                }
                resource_payloads.append(payload)
            pending_payloads.append(payload)
        return {
            "user_id": user_id,
            "events": event_payloads,
            "source_chunks": source_chunks,
            "source_archive_entries": archive_entries,
            "people": [
                _serialize(item)
                for item in memories
                if isinstance(item, PersonMemory)
                and item.status not in {PersonStatus.IGNORED, PersonStatus.MERGED}
            ],
            "person_edges": [
                _serialize(edge)
                for edge in snapshot.list_edges(user_id)
                if edge.edge_type in {EdgeType.PARTICIPANT, EdgeType.SAME_PERSON_AS}
                and _is_person_edge_visible_to_user(edge)
            ],
            "pending_insights": pending_payloads,
            # Keep the event-grounded resource queue explicit.  The generic
            # pending queue remains additive for old clients, while callers
            # that need the resource filter do not have to infer it from
            # arbitrary model/chat insight payloads.
            "resource_candidates": resource_payloads,
            "resources": self.resources(
                user_id,
                memory_source=snapshot,
                resource_effect_reviews=side_projection.resource_effect_reviews,
                pattern_resource_reviews=side_projection.pattern_resource_reviews,
            )["resources"],
            "patterns": self.patterns(
                user_id,
                memory_source=snapshot,
                pattern_resource_reviews=side_projection.pattern_resource_reviews,
            )["patterns"],
            "accepted_insights": [_serialize(item) for item in accepted],
            "person_review": {
                "counts": dict(side_projection.person_review_counts),
                "jobs": identity_jobs,
            },
            "identity_postprocess_jobs": identity_jobs,
            "confirmations": [
                _serialize_confirmation(item)
                for item in side_projection.confirmations
            ],
            "insight_reviews": [
                _serialize_review_record(item)
                for item in side_projection.insight_reviews
            ],
            "pattern_candidate_reviews": [
                _serialize(item)
                for item in side_projection.pattern_candidate_reviews
            ],
            "privacy": dict(side_projection.privacy),
            "memory_store": dict(side_projection.memory_store),
            "model": dict(side_projection.model),
            "runtime_capabilities": dict(side_projection.runtime_capabilities),
        }

    def archive_records(self, user_id: str) -> dict[str, Any]:
        """Return the read-only archive management projection.

        Rejected and retired domain records remain discoverable here, while
        raw source archives stay in their own lane.  This method deliberately
        avoids reconciliation, writes, restoration, and model calls.
        """

        user_id = str(user_id or "").strip()[:100]
        if not user_id:
            raise ValueError("用户不能为空")

        snapshot = self.repository.read_snapshot(user_id, include_dashboard_context=True)
        memories = snapshot.list_memories(user_id)
        memory_by_id = {
            str(item.id): item
            for item in memories
            if getattr(item, "id", None)
        }
        lifecycle_overrides = self.repository.list_lifecycle_overrides(
            user_id,
            state="retired",
        )
        review_index = self._archive_review_index(user_id)
        rejected_reviews: list[dict[str, Any]] = []

        records: list[dict[str, Any]] = []
        for node in memories:
            if isinstance(node, EventMemory) and is_source_archive(node):
                continue
            projection = review_projection(node)
            review_state = str(projection.get("review_state") or "")
            if review_state in {"rejected", "retired"}:
                payload = _serialize(node)
                payload.update(
                    {
                        "record_kind": "memory",
                        "review_state": review_state,
                        "archive_reason": (
                            "user_rejected"
                            if review_state == "rejected"
                            else "system_retired"
                        ),
                        "can_restore_use": False,
                        "can_restore_to_pending": review_state == "rejected",
                        "expected_revision": entity_revision(node),
                        "expected_updated_at": node.updated_at.isoformat(),
                        "history": self._archive_history(node, review_index),
                    }
                )
                records.append(payload)

            rejected_payload = self._rejected_review_archive_item(node, review_index)
            if rejected_payload is not None:
                rejected_payload["archive_reason"] = "user_rejected"
                rejected_payload["can_restore_use"] = False
                rejected_payload["can_restore_to_pending"] = True
                rejected_reviews.append(rejected_payload)

            if not isinstance(node, UserDynamicsProfile):
                continue
            for section in ProfileSection:
                for claim in getattr(node, section.value, []):
                    claim_projection = review_projection(claim)
                    claim_state = str(claim_projection.get("review_state") or "")
                    if claim_state not in {"rejected", "retired"}:
                        continue
                    claim_payload = _serialize(claim)
                    claim_payload.update(
                        {
                            "record_kind": "profile_claim",
                            "review_state": claim_state,
                            "archive_reason": (
                                "user_rejected"
                                if claim_state == "rejected"
                                else "system_retired"
                            ),
                            "can_restore_use": False,
                            "can_restore_to_pending": claim_state == "rejected",
                            "expected_revision": entity_revision(claim),
                            "expected_updated_at": claim.updated_at.isoformat(),
                            "parent_id": node.id,
                            "history": self._archive_history(claim, review_index),
                        }
                    )
                    records.append(claim_payload)

        record_index = {
            (str(item.get("record_kind") or ""), str(item.get("id") or "")): item
            for item in records
        }
        for override in lifecycle_overrides:
            entity_kind = str(override.get("entity_kind") or "")
            entity_id = str(override.get("entity_id") or "")
            record_kind = "profile_claim" if entity_kind == "profile_claim" else "memory"
            record_key = (record_kind, entity_id)
            target = record_index.get(record_key)
            node: Any | None = None
            parent_id: str | None = None
            if target is None and entity_kind == "profile_claim":
                for profile in memories:
                    if not isinstance(profile, UserDynamicsProfile):
                        continue
                    for section in ProfileSection:
                        candidate = next(
                            (
                                claim
                                for claim in getattr(profile, section.value, [])
                                if claim.id == entity_id
                            ),
                            None,
                        )
                        if candidate is not None:
                            node = candidate
                            parent_id = profile.id
                            break
                    if node is not None:
                        break
            elif target is None:
                node = memory_by_id.get(entity_id)

            if target is None and node is None:
                continue
            lifecycle_payload = {
                "state": "retired",
                "revision": int(override.get("revision") or 1),
                "reason": override.get("reason") or "user_retired",
                "updated_at": override.get("updated_at"),
            }
            legacy_user_retired = (
                str(override.get("reason") or "") == "legacy_user_retire"
            )
            if target is None and node is not None:
                target = {
                    **_serialize(node),
                    "record_kind": record_kind,
                    "review_state": str(
                        review_projection(node).get("review_state") or "current"
                    ),
                    "archive_reason": "user_retired",
                    "can_restore_use": legacy_user_retired
                    or not _is_physical_lifecycle_retired(node),
                    "can_restore_to_pending": False,
                    "expected_revision": entity_revision(node),
                    "expected_updated_at": node.updated_at.isoformat(),
                    "lifecycle": lifecycle_payload,
                    "history": self._archive_history(node, review_index),
                }
                if parent_id is not None:
                    target["parent_id"] = parent_id
                records.append(target)
                record_index[record_key] = target
            else:
                can_restore_use = legacy_user_retired or str(
                    target.get("status") or ""
                ) not in {"retired", "archived", "merged", "ignored"}
                target.update(
                    {
                        "archive_reason": "user_retired",
                        "can_restore_use": can_restore_use,
                        "can_restore_to_pending": False,
                        "expected_revision": target.get("expected_revision")
                        or (entity_revision(node) if node is not None else None),
                        "expected_updated_at": target.get("expected_updated_at")
                        or (node.updated_at.isoformat() if node is not None else None),
                        "lifecycle": lifecycle_payload,
                    }
                )

        source_entries, _ = self.source_archive_workflow.archive_entries(
            user_id,
            reconcile=False,
            memories=memories,
            read_source=snapshot,
        )
        source_archives: list[dict[str, Any]] = []
        for entry in source_entries:
            enriched = dict(entry)
            source_node = memory_by_id.get(str(entry.get("id") or ""))
            if source_node is not None:
                enriched["history"] = self._archive_history(source_node, review_index)
            source_archives.append(enriched)

        records.sort(
            key=lambda item: str(item.get("updated_at") or item.get("created_at") or ""),
            reverse=True,
        )
        rejected_reviews.sort(
            key=lambda item: (
                str(item.get("rejected_at") or item.get("updated_at") or ""),
                str(item.get("id") or ""),
            ),
            reverse=True,
        )
        counts = {
            "total": len(records),
            "rejected": sum(item.get("review_state") == "rejected" for item in records),
            "retired": sum(item.get("review_state") == "retired" for item in records),
            "user_retired": sum(
                item.get("archive_reason") == "user_retired" for item in records
            ),
            "source_archives": len(source_archives),
            "rejected_reviews": len(rejected_reviews),
        }
        return {
            "user_id": user_id,
            "read_only": True,
            "records": records,
            "source_archives": source_archives,
            "rejected_reviews": rejected_reviews,
            "person_archive": self._person_archive_projection(
                user_id,
                memories=memories,
                memory_by_id=memory_by_id,
            ),
            "counts": counts,
        }

    def _rejected_review_archive_item(
        self,
        node: Any,
        review_index: dict[str, list[dict[str, Any]]],
    ) -> dict[str, Any] | None:
        if isinstance(node, DialogueInsight):
            if not (
                node.status == DialogueInsightStatus.DISCARDED
                and node.verification_status == VerificationStatus.REJECTED
            ):
                return None
            review_type = RESTORABLE_INSIGHT_REVIEW_TYPES.get(node.payload_kind)
            if review_type is None:
                return None
            content = node.content
            record_kind = "insight"
            source_event_ids = list(node.source_event_ids)
        elif isinstance(node, AnswerMemory):
            if not (
                node.status == AnswerMemoryStatus.RETIRED
                and node.answer_status == AnswerStatus.RETIRED
                and node.verification_status == VerificationStatus.REJECTED
            ):
                return None
            review_type = (
                "aggregate_answer"
                if node.source_answer_ids or node.aggregation_key
                else "single_event_answer"
            )
            content = node.answer_contents
            record_kind = "answer"
            source_event_ids = _unique_texts(
                [*node.source_event_ids, *node.evidence_event_ids]
            )
        else:
            return None

        history = self._archive_history(node, review_index)
        rejection_records = [
            review
            for review in history["review_records"]
            if str(review.get("action") or "") == "reject"
        ]
        if not rejection_records:
            return None
        rejected_at = max(
            str(review.get("created_at") or "") for review in rejection_records
        )
        return {
            "id": node.id,
            "record_kind": record_kind,
            "review_type": review_type,
            "title": _archive_review_title(content),
            "content": content,
            "review_state": "rejected",
            "source_event_ids": source_event_ids,
            "source_count": len(source_event_ids),
            "rejected_at": rejected_at,
            "updated_at": node.updated_at.isoformat(),
            "can_restore": True,
            "available_actions": [InsightReviewAction.RESTORE_TO_PENDING.value],
            "history": history,
        }

    def _person_archive_projection(
        self,
        user_id: str,
        *,
        memories: list[Any],
        memory_by_id: dict[str, Any],
    ) -> dict[str, Any]:
        """Build the PEOPLE02 archive lanes without changing domain state."""

        store_id = str(getattr(self.repository, "store_version_id", "") or "")
        candidates = {
            item.id: item
            for item in self.repository.list_person_identity_candidates(user_id)
        }
        suppression_groups: dict[str, dict[str, Any]] = {}
        for suppression in self.repository.list_person_identity_suppressions(
            user_id,
            active=True,
        ):
            if store_id and suppression.store_id != store_id:
                continue
            group = suppression_groups.setdefault(
                suppression.source_candidate_id,
                {
                    "candidate_id": suppression.source_candidate_id,
                    "suppression_ids": [],
                    "mention_ids": [],
                    "event_ids": [],
                    "normalized_texts": [],
                    "suggested_person_ids": [],
                    "history": [],
                    "created_at": suppression.created_at.isoformat(),
                },
            )
            group["suppression_ids"].append(suppression.id)
            group["mention_ids"].extend(suppression.selected_mention_ids)
            group["event_ids"].extend(suppression.source_event_ids)
            group["normalized_texts"].append(suppression.normalized_text)
            if suppression.suggested_person_id:
                group["suggested_person_ids"].append(suppression.suggested_person_id)
            group["history"].extend(
                {"suppression_id": suppression.id, **dict(entry)}
                for entry in suppression.history
                if isinstance(entry, dict)
            )
            group["created_at"] = max(
                str(group["created_at"]),
                suppression.created_at.isoformat(),
            )

        active_suppressions: list[dict[str, Any]] = []
        for candidate_id, group in suppression_groups.items():
            candidate = candidates.get(candidate_id)
            event_ids = _unique_texts(
                [
                    *group["event_ids"],
                    *(candidate.source_event_ids if candidate is not None else []),
                ]
            )
            normalized_texts = _unique_texts(group["normalized_texts"])
            candidate_status = candidate.status.value if candidate is not None else "missing"
            active_suppressions.append(
                {
                    **group,
                    "suppression_ids": _unique_texts(group["suppression_ids"]),
                    "mention_ids": _unique_texts(group["mention_ids"]),
                    "event_ids": event_ids,
                    "event_count": len(event_ids),
                    "events": [
                        {
                            "id": event_id,
                            "title": (
                                memory_by_id[event_id].title
                                if isinstance(memory_by_id.get(event_id), EventMemory)
                                else "历史事件"
                            ),
                        }
                        for event_id in event_ids
                    ],
                    "normalized_texts": normalized_texts,
                    "suggested_person_ids": _unique_texts(group["suggested_person_ids"]),
                    "display_name": (
                        candidate.display_name
                        if candidate is not None and candidate.display_name
                        else normalized_texts[0] if normalized_texts else "未命名称呼"
                    ),
                    "candidate_status": candidate_status,
                    "status": "suppressed",
                    "status_label": "不再提示",
                    "can_restore": candidate_status
                    == PersonIdentityCandidateStatus.SUPPRESSED.value,
                }
            )
        active_suppressions.sort(
            key=lambda item: (str(item.get("created_at") or ""), item["candidate_id"]),
            reverse=True,
        )

        merge_history: list[dict[str, Any]] = []
        merged_person_ids: set[str] = set()
        for command in self.repository.list_domain_command_records(user_id):
            if command.get("command_type") != "person.merge":
                continue
            if store_id and str(command.get("store_id") or "") != store_id:
                continue
            result_snapshot = command.get("result_snapshot")
            if not isinstance(result_snapshot, dict):
                continue
            merge = result_snapshot.get("merge")
            if not isinstance(merge, dict):
                continue
            merged_person_id = str(merge.get("merged_person_id") or "")
            if merged_person_id:
                merged_person_ids.add(merged_person_id)
            merge_history.append(
                {
                    **merge,
                    "command_id": str(
                        merge.get("command_id") or command.get("command_id") or ""
                    ),
                    "created_at": str(
                        merge.get("created_at") or command.get("created_at") or ""
                    ),
                    "receipt": dict(command.get("receipt") or {}),
                    "history_source": "domain_command",
                    "status": "merged",
                    "status_label": "已合并",
                    "can_restore": False,
                }
            )

        people = [item for item in memories if isinstance(item, PersonMemory)]
        for person in people:
            if person.status != PersonStatus.MERGED or person.id in merged_person_ids:
                continue
            survivor = memory_by_id.get(str(person.surviving_person_id or ""))
            merge_history.append(
                {
                    "command_id": None,
                    "survivor_person_id": person.surviving_person_id,
                    "merged_person_id": person.id,
                    "survivor": (
                        _person_archive_summary(survivor)
                        if isinstance(survivor, PersonMemory)
                        else None
                    ),
                    "merged_person": _person_archive_summary(person),
                    "created_at": (
                        person.archived_at or person.updated_at or person.created_at
                    ).isoformat(),
                    "reason": "旧版人物合并记录",
                    "history_source": "person_record",
                    "status": "merged",
                    "status_label": "已合并",
                    "can_restore": False,
                }
            )
        merge_history.sort(
            key=lambda item: (
                str(item.get("created_at") or ""),
                str(item.get("merged_person_id") or ""),
            ),
            reverse=True,
        )

        archived_people = [
            {
                **_person_archive_summary(person),
                "status": "archived",
                "status_label": "已归档",
                "can_restore": False,
            }
            for person in people
            if person.status == PersonStatus.ARCHIVED
        ]
        legacy_ignored_people = [
            {
                **_person_archive_summary(person),
                "status": "legacy_ignored",
                "status_label": "旧版不重要",
                "can_restore": False,
            }
            for person in people
            if person.status == PersonStatus.IGNORED
        ]
        for items in (archived_people, legacy_ignored_people):
            items.sort(
                key=lambda item: (
                    str(item.get("archived_at") or item.get("updated_at") or ""),
                    item["id"],
                ),
                reverse=True,
            )

        return {
            "active_suppressions": active_suppressions,
            "merge_history": merge_history,
            "archived_people": archived_people,
            "legacy_ignored_people": legacy_ignored_people,
            "counts": {
                "active_suppressions": len(active_suppressions),
                "merge_history": len(merge_history),
                "archived_people": len(archived_people),
                "legacy_ignored_people": len(legacy_ignored_people),
            },
        }

    def _archive_review_index(self, user_id: str) -> dict[str, list[dict[str, Any]]]:
        index: dict[str, list[dict[str, Any]]] = {}
        review_sources = (
            ("list_insight_reviews", "insight_id"),
            ("list_answer_reviews", "answer_id"),
            ("list_resource_effect_reviews", "resource_id"),
            ("list_pattern_resource_reviews", "pattern_id"),
            ("list_pattern_resource_reviews", "resource_id"),
            ("list_pattern_candidate_reviews", "insight_id"),
        )
        for method_name, owner_field in review_sources:
            method = getattr(self.repository, method_name, None)
            if not callable(method):
                continue
            try:
                review_rows = method(user_id)
            except (AttributeError, TypeError):
                continue
            for row in review_rows:
                owner_id = str(getattr(row, owner_field, "") or "").strip()
                if not owner_id:
                    continue
                index.setdefault(owner_id, []).append(_serialize_review_record(row))
        return index

    @staticmethod
    def _archive_history(
        node: Any,
        review_index: dict[str, list[dict[str, Any]]],
    ) -> dict[str, Any]:
        revisions = getattr(node, "revision_history", None)
        review_history = getattr(node, "review_history", None)
        return {
            "revision_history": [
                item.model_dump(mode="json") if hasattr(item, "model_dump") else item
                for item in revisions
            ]
            if isinstance(revisions, list)
            else [],
            "review_history": [dict(item) for item in review_history if isinstance(item, dict)]
            if isinstance(review_history, list)
            else [],
            "review_records": list(review_index.get(str(getattr(node, "id", "")), [])),
        }

    def resources(
        self,
        user_id: str,
        *,
        memory_source: MemoryStoreReadSnapshot | None = None,
        resource_effect_reviews: tuple[Any, ...] | None = None,
        pattern_resource_reviews: tuple[Any, ...] | None = None,
    ) -> dict[str, Any]:
        """List confirmed resources with reverse usage and effect evidence."""

        source = memory_source or self.repository
        resources = [
            item
            for item in source.list_memories(user_id, MemoryType.RESOURCE)
            if isinstance(item, ResourceMemory)
            and item.user_id == user_id
            and item.status == ResourceStatus.ACTIVE
            and item.user_verified
            and item.verification_status
            in {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}
            and not source.is_lifecycle_retired(
                user_id,
                "resource",
                item.id,
            )
        ]
        usage_edges = [
            edge
            for edge in source.list_edges(user_id, include_rejected=True)
            if edge.edge_type == EdgeType.USED_RESOURCE
            and edge.status in {EdgeStatus.CONFIRMED, EdgeStatus.PROPOSED}
        ]
        effect_edges = [
            edge
            for edge in source.list_edges(user_id, include_rejected=True)
            if edge.edge_type
            in {EdgeType.RESOURCE_EFFECTIVE_IN, EdgeType.RESOURCE_INEFFECTIVE_IN}
        ]
        payloads: list[dict[str, Any]] = []
        for resource in resources:
            payload = _serialize(resource)
            usages: list[dict[str, Any]] = []
            for edge in usage_edges:
                if edge.target_id != resource.id:
                    continue
                event = source.get_memory(edge.source_id)
                if not isinstance(event, EventMemory) or event.user_id != user_id:
                    continue
                event_payload = _serialize(event)
                event_payload.update(
                    source.event_source_projection(user_id, event.id)
                )
                usages.append(
                    {
                        "event": event_payload,
                        "edge": _serialize(edge),
                    }
                )
            payload["usage_events"] = usages
            effects: list[dict[str, Any]] = []
            for edge in effect_edges:
                if edge.target_id != resource.id:
                    continue
                event = source.get_memory(edge.source_id)
                if not isinstance(event, EventMemory) or event.user_id != user_id:
                    continue
                event_payload = _serialize(event)
                event_payload.update(
                    source.event_source_projection(user_id, event.id)
                )
                items = edge.properties.get("evidence_items")
                if not isinstance(items, list):
                    items = []
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    context_key = _effect_item_context_key(item)
                    if not context_key:
                        continue
                    decision = str(
                        item.get("effect_decision")
                        or edge.properties.get("effect_decision")
                        or (
                            "effective"
                            if edge.edge_type == EdgeType.RESOURCE_EFFECTIVE_IN
                            else "ineffective"
                        )
                    ).strip().lower()
                    effects.append(
                        {
                            "event": event_payload,
                            "edge": _serialize(edge),
                            "context_id": context_key,
                            "effect_context_key": context_key,
                            "effect_context": item.get(
                                "effect_context", edge.properties.get("effect_context")
                            ),
                            "effect_decision": decision,
                            "status": str(item.get("status") or "active"),
                            "evidence_text": str(
                                item.get("evidence_text")
                                or edge.properties.get("evidence_text")
                                or ""
                            ),
                            "revisions": _effect_item_revisions(item),
                            "review_record_id": item.get("review_record_id"),
                            "review_action": item.get("review_action"),
                        }
                    )
            effects.sort(
                key=lambda item: (
                    str(item.get("event", {}).get("occurred_at") or ""),
                    str(item.get("effect_context_key") or ""),
                ),
                reverse=True,
            )
            payload["effects"] = effects
            # Keep a descriptive alias for API clients that treat these as
            # evidence records rather than a UI-specific effect collection.
            payload["effect_evidence"] = effects
            payload["effect_history"] = effects
            payload["effect_review_history"] = [
                _serialize_review_record(review)
                for review in (
                    resource_effect_reviews
                    if resource_effect_reviews is not None
                    else self.repository.list_resource_effect_reviews(
                        user_id,
                        resource_id=resource.id,
                    )
                )
                if getattr(review, "resource_id", None) == resource.id
            ]
            pattern_relations = self.resource_patterns(
                resource.id,
                user_id,
                memory_source=memory_source,
                pattern_resource_reviews=pattern_resource_reviews,
            )["relations"]
            payload["pattern_relations"] = pattern_relations
            payload["pattern_resources"] = pattern_relations
            payload["relation_review_history"] = [
                _serialize_review_record(review)
                for review in (
                    pattern_resource_reviews
                    if pattern_resource_reviews is not None
                    else self.repository.list_pattern_resource_reviews(
                        user_id,
                        resource_id=resource.id,
                    )
                )
                if getattr(review, "resource_id", None) == resource.id
            ]
            payloads.append(payload)
        payloads.sort(key=lambda item: str(item.get("name") or "").casefold())
        return {"user_id": user_id, "resources": payloads}

    def resource_detail(self, resource_id: str, user_id: str) -> dict[str, Any]:
        """Return one resource from the same read model as ``/api/resources``."""

        for resource in self.resources(user_id)["resources"]:
            if resource.get("id") == resource_id:
                return resource
        # Keep retired resources addressable for audit/review pages.  The
        # collection intentionally remains an active-resource view, but a
        # direct detail request must not hide the relationship lifecycle.
        node = self.repository.get_memory(resource_id)
        if isinstance(node, ResourceMemory) and node.user_id == user_id:
            payload = _serialize(node)
            relations = self.resource_patterns(resource_id, user_id)["relations"]
            payload["pattern_relations"] = relations
            payload["pattern_resources"] = relations
            payload["relation_review_history"] = [
                _serialize_review_record(review)
                for review in self.repository.list_pattern_resource_reviews(
                    user_id,
                    resource_id=resource_id,
                )
            ]
            return payload
        raise KeyError("资源不存在")

    def patterns(
        self,
        user_id: str,
        *,
        memory_source: MemoryStoreReadSnapshot | None = None,
        pattern_resource_reviews: tuple[Any, ...] | None = None,
    ) -> dict[str, Any]:
        """List confirmed long-term patterns with reverse resource relations."""

        source = memory_source or self.repository
        patterns = [
            item
            for item in source.list_memories(user_id, MemoryType.PATTERN_BELIEF)
            if isinstance(item, PatternBeliefMemory)
            and item.user_id == user_id
            and item.status != PatternStatus.RETIRED
            and item.user_verified
            and item.verification_status
            in {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}
            and not source.is_lifecycle_retired(
                user_id,
                "pattern",
                item.id,
            )
        ]
        payloads = [
            self._pattern_payload(
                pattern,
                user_id,
                memory_source=memory_source,
                pattern_resource_reviews=pattern_resource_reviews,
            )
            for pattern in patterns
        ]
        payloads.sort(key=lambda item: str(item.get("pattern_name") or "").casefold())
        return {"user_id": user_id, "patterns": payloads}

    def pattern_detail(self, pattern_id: str, user_id: str) -> dict[str, Any]:
        """Return one pattern and its relationship history."""

        node = self.repository.get_memory(pattern_id)
        if (
            not isinstance(node, PatternBeliefMemory)
            or node.user_id != user_id
            or not node.user_verified
            or node.verification_status
            not in {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}
        ):
            raise KeyError("模式不存在")
        return self._pattern_payload(node, user_id)

    def _pattern_payload(
        self,
        pattern: PatternBeliefMemory,
        user_id: str,
        *,
        memory_source: MemoryStoreReadSnapshot | None = None,
        pattern_resource_reviews: tuple[Any, ...] | None = None,
    ) -> dict[str, Any]:
        payload = _serialize(pattern)
        relations = self.pattern_resources(
            pattern.id,
            user_id,
            memory_source=memory_source,
            pattern_resource_reviews=pattern_resource_reviews,
        )["relations"]
        payload["resource_relations"] = relations
        payload["pattern_resources"] = relations
        payload["relation_review_history"] = [
            _serialize_review_record(review)
            for review in (
                pattern_resource_reviews
                if pattern_resource_reviews is not None
                else self.repository.list_pattern_resource_reviews(
                    user_id,
                    pattern_id=pattern.id,
                )
            )
            if getattr(review, "pattern_id", None) == pattern.id
        ]
        return payload

    def _pattern_resource_edge_for_view(
        self,
        edge: Edge,
        user_id: str,
        *,
        memory_source: MemoryStoreReadSnapshot | None = None,
    ) -> Edge:
        """Derive a stale evidence state for legacy/directly edited rows."""

        source = memory_source or self.repository
        if edge.status in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}:
            return edge
        properties = edge.properties if isinstance(edge.properties, dict) else {}
        raw_ids = properties.get("evidence_event_ids")
        event_ids = raw_ids if isinstance(raw_ids, list) else []
        versions = properties.get("event_versions")
        versions = versions if isinstance(versions, dict) else {}
        items = _pattern_resource_items(edge)
        pattern_node = source.get_memory(edge.source_id)
        resource_node = source.get_memory(edge.target_id)
        stale_id = ""
        stale_reason = "event_evidence_changed"
        for event_id in event_ids:
            event = source.get_memory(str(event_id))
            if not _is_active_event_id(
                event,
                user_id,
                repository=source,
            ):
                stale_id = str(event_id)
                break
            expected = str(versions.get(str(event_id)) or "").strip()
            if expected and expected != event.updated_at.isoformat():
                stale_id = str(event_id)
                break
        expected_pattern_version = str(
            properties.get("pattern_version")
            or (items[-1].get("pattern_version") if items else "")
            or ""
        ).strip()
        expected_resource_version = str(
            properties.get("resource_version")
            or (items[-1].get("resource_version") if items else "")
            or ""
        ).strip()
        current_pattern_version = (
            pattern_node.updated_at.isoformat()
            if isinstance(pattern_node, PatternBeliefMemory)
            else ""
        )
        current_resource_version = (
            resource_node.updated_at.isoformat()
            if isinstance(resource_node, ResourceMemory)
            else ""
        )
        if not stale_id and expected_pattern_version and expected_pattern_version != current_pattern_version:
            stale_id = edge.source_id
            stale_reason = "pattern_version_changed"
        if not stale_id and expected_resource_version and expected_resource_version != current_resource_version:
            stale_id = edge.target_id
            stale_reason = "resource_version_changed"
        if not stale_id:
            return edge
        review_event_ids = (
            [
                *(
                    properties.get("evidence_review_event_ids")
                    if isinstance(properties.get("evidence_review_event_ids"), list)
                    else []
                ),
                stale_id,
            ]
            if stale_reason == "event_evidence_changed"
            else (
                properties.get("evidence_review_event_ids")
                if isinstance(properties.get("evidence_review_event_ids"), list)
                else []
            )
        )
        updated_properties = {
            **properties,
            "evidence_review_status": "needs_review",
            "evidence_review_reason": stale_reason,
            "user_confirmed": False,
            "evidence_review_event_ids": list(dict.fromkeys(review_event_ids)),
        }
        raw_items = updated_properties.get("evidence_items")
        if isinstance(raw_items, list):
            updated_properties["evidence_items"] = [
                {
                    **item,
                    "status": "proposed",
                    "evidence_review_status": "needs_review",
                    "evidence_review_reason": stale_reason,
                }
                if isinstance(item, dict)
                else item
                for item in raw_items
            ]
        return edge.model_copy(
            update={
                "status": EdgeStatus.PROPOSED,
                "properties": updated_properties,
            }
        )

    def pattern_resources(
        self,
        pattern_id: str,
        user_id: str,
        *,
        memory_source: MemoryStoreReadSnapshot | None = None,
        pattern_resource_reviews: tuple[Any, ...] | None = None,
    ) -> dict[str, Any]:
        """Return all relationship states where ``pattern_id`` is the source."""

        source = memory_source or self.repository
        pattern = source.get_memory(pattern_id)
        if not isinstance(pattern, PatternBeliefMemory) or pattern.user_id != user_id:
            raise KeyError("模式不存在")
        resources_by_id = {
            item.id: item
            for item in source.list_memories(user_id, MemoryType.RESOURCE)
            if isinstance(item, ResourceMemory) and item.user_id == user_id
        }
        review_records = (
            pattern_resource_reviews
            if pattern_resource_reviews is not None
            else tuple(
                self.repository.list_pattern_resource_reviews(
                    user_id,
                    pattern_id=pattern_id,
                )
            )
        )
        reviews = [
            _serialize_review_record(review)
            for review in review_records
            if getattr(review, "pattern_id", None) == pattern_id
        ]
        relations: list[dict[str, Any]] = []
        for edge in source.list_edges(user_id, include_rejected=True):
            if (
                edge.edge_type != EdgeType.PATTERN_RESOURCE
                or edge.source_id != pattern_id
            ):
                continue
            resource = resources_by_id.get(edge.target_id)
            if resource is None:
                continue
            relations.append(
                _pattern_resource_relation_payload(
                    self._pattern_resource_edge_for_view(
                        edge,
                        user_id,
                        memory_source=memory_source,
                    ),
                    pattern=pattern,
                    resource=resource,
                    reviews=reviews,
                )
            )
        relations.sort(
            key=lambda item: (
                str(item.get("status") or ""),
                str(item.get("resource", {}).get("name") or "").casefold(),
            )
        )
        return {
            "user_id": user_id,
            "pattern_id": pattern_id,
            "relations": relations,
            "resource_relations": relations,
        }

    def resource_patterns(
        self,
        resource_id: str,
        user_id: str,
        *,
        memory_source: MemoryStoreReadSnapshot | None = None,
        pattern_resource_reviews: tuple[Any, ...] | None = None,
    ) -> dict[str, Any]:
        """Return all relationship states where ``resource_id`` is the target."""

        source = memory_source or self.repository
        resource = source.get_memory(resource_id)
        if not isinstance(resource, ResourceMemory) or resource.user_id != user_id:
            raise KeyError("资源不存在")
        patterns_by_id = {
            item.id: item
            for item in source.list_memories(user_id, MemoryType.PATTERN_BELIEF)
            if isinstance(item, PatternBeliefMemory) and item.user_id == user_id
        }
        review_records = (
            pattern_resource_reviews
            if pattern_resource_reviews is not None
            else tuple(
                self.repository.list_pattern_resource_reviews(
                    user_id,
                    resource_id=resource_id,
                )
            )
        )
        reviews = [
            _serialize_review_record(review)
            for review in review_records
            if getattr(review, "resource_id", None) == resource_id
        ]
        relations: list[dict[str, Any]] = []
        for edge in source.list_edges(user_id, include_rejected=True):
            if (
                edge.edge_type != EdgeType.PATTERN_RESOURCE
                or edge.target_id != resource_id
            ):
                continue
            pattern = patterns_by_id.get(edge.source_id)
            if pattern is None:
                continue
            relations.append(
                _pattern_resource_relation_payload(
                    self._pattern_resource_edge_for_view(
                        edge,
                        user_id,
                        memory_source=memory_source,
                    ),
                    pattern=pattern,
                    resource=resource,
                    reviews=reviews,
                )
            )
        relations.sort(
            key=lambda item: (
                str(item.get("status") or ""),
                str(item.get("pattern", {}).get("pattern_name") or "").casefold(),
            )
        )
        return {
            "user_id": user_id,
            "resource_id": resource_id,
            "relations": relations,
            "pattern_relations": relations,
        }

    def review_pattern_resource(
        self,
        pattern_id: str,
        resource_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Confirm, correct, reject, retire, or reopen one relation.

        This is the only application write path for ``PATTERN_RESOURCE``.
        Co-occurrence in an event never calls this method automatically.
        """

        user_id = _required_text(payload, "user_id", 100)
        for key, expected in (("pattern_id", pattern_id), ("resource_id", resource_id)):
            supplied = str(payload.get(key) or "").strip()
            if supplied and supplied != expected:
                raise ValueError(f"{key} 与路径参数不一致")

        raw_action = str(
            payload.get("action")
            or payload.get("review_action")
            or payload.get("decision")
            or ""
        ).strip().lower()
        action_aliases = {
            "yes": "confirm",
            "no": "reject",
            "true": "confirm",
            "false": "reject",
            "confirmed": "confirm",
            "corrected": "correct",
            "rejected": "reject",
            "retired": "retire",
            "reconfirmed": "reopen",
            "重新确认": "reopen",
            "确认": "confirm",
            "修正": "correct",
            "拒绝": "reject",
            "停用": "retire",
        }
        raw_action = action_aliases.get(raw_action, raw_action)
        try:
            requested_action = (
                PatternResourceReviewAction(raw_action)
                if raw_action
                else PatternResourceReviewAction.CONFIRM
            )
        except ValueError as exc:
            raise ApiValidationError(
                "action 必须是 confirm、correct、reject、retire 或 reopen",
                field="action",
            ) from exc

        relationship_evidence = _normalize_effect_context(
            payload.get("relationship_evidence", payload.get("evidence"))
        )
        applicability_conditions = _normalize_effect_context(
            payload.get(
                "applicability_conditions",
                payload.get("applicability", payload.get("conditions")),
            )
        )
        raw_event_ids = payload.get("evidence_event_ids", payload.get("event_ids", []))
        if isinstance(raw_event_ids, str):
            raw_event_ids = [item.strip() for item in raw_event_ids.split(",")]
        if not isinstance(raw_event_ids, list):
            raise ApiValidationError("evidence_event_ids 必须是字符串数组", field="evidence_event_ids")
        evidence_field_supplied = "evidence_event_ids" in payload or "event_ids" in payload
        evidence_event_ids = list(
            dict.fromkeys(
                str(item).strip()[:100]
                for item in raw_event_ids[:100]
                if str(item).strip()
            )
        )
        supplied_event_versions = payload.get("event_versions")
        event_versions = (
            {
                str(key).strip(): str(value).strip()
                for key, value in supplied_event_versions.items()
                if str(key).strip() and str(value).strip()
            }
            if isinstance(supplied_event_versions, dict)
            else {}
        )
        reviewed_by = str(
            payload.get("reviewed_by") or payload.get("changed_by") or user_id
        ).strip()[:100] or user_id
        expected_pattern_version = str(
            payload.get("expected_pattern_version") or ""
        ).strip()
        expected_resource_version = str(
            payload.get("expected_resource_version") or ""
        ).strip()
        clear_evidence = bool(
            payload.get("clear_evidence")
            or payload.get("use_user_assertion")
            or (evidence_field_supplied and not evidence_event_ids)
        )
        normalized_payload = {
            "user_id": user_id,
            "pattern_id": pattern_id,
            "resource_id": resource_id,
            "action": requested_action.value,
            "relationship_evidence": relationship_evidence,
            "applicability_conditions": applicability_conditions,
            "evidence_event_ids": evidence_event_ids,
            "event_versions": event_versions,
            "clear_evidence": clear_evidence,
            "reviewed_by": reviewed_by,
            "expected_pattern_version": expected_pattern_version,
            "expected_resource_version": expected_resource_version,
        }
        payload_fingerprint = hashlib.sha256(
            canonical_review_content(normalized_payload).encode("utf-8")
        ).hexdigest()
        idempotency_key = str(payload.get("idempotency_key") or "").strip()
        if idempotency_key:
            if len(idempotency_key) > 200:
                raise ApiValidationError("幂等键不能超过 200 个字符", field="idempotency_key")
        else:
            idempotency_key = f"pattern-resource-review:{payload_fingerprint}"

        # Terminal actions may rely on the existing relation's evidence.  The
        # operation fills these placeholders before constructing the review
        # row, while confirm/correct/reopen validate non-empty values there.
        review = PatternResourceReviewRecord(
            user_id=user_id,
            pattern_id=pattern_id,
            resource_id=resource_id,
            action=requested_action,
            idempotency_key=idempotency_key,
            payload_fingerprint=payload_fingerprint,
            normalized_payload=normalized_payload,
            relationship_evidence=relationship_evidence or "user_assertion_pending",
            applicability_conditions=applicability_conditions or "pending",
            evidence_event_ids=evidence_event_ids,
            event_versions=event_versions,
            pattern_version=expected_pattern_version or "pending",
            resource_version=expected_resource_version or "pending",
            reviewed_by=reviewed_by,
        )

        def operation(repository: Any, current_review: PatternResourceReviewRecord) -> dict[str, Any]:
            pattern = repository.get_memory(pattern_id)
            resource = repository.get_memory(resource_id)
            if not isinstance(pattern, PatternBeliefMemory) or pattern.user_id != user_id:
                raise ValueError("模式不存在或不属于当前用户")
            if not isinstance(resource, ResourceMemory) or resource.user_id != user_id:
                raise ValueError("资源不存在或不属于当前用户")
            if (
                pattern.status == PatternStatus.RETIRED
                or not pattern.user_verified
                or pattern.verification_status
                not in {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}
            ):
                raise ValueError("只能为已确认且仍有效的长期模式建立关系")
            if (
                resource.status != ResourceStatus.ACTIVE
                or not resource.user_verified
                or resource.verification_status
                not in {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}
            ):
                raise ValueError("只能为已确认且仍有效的资源建立关系")
            if expected_pattern_version and expected_pattern_version != pattern.updated_at.isoformat():
                raise ValueError("长期模式已被其他操作修改，请刷新后重试")
            if expected_resource_version and expected_resource_version != resource.updated_at.isoformat():
                raise ValueError("资源已被其他操作修改，请刷新后重试")

            existing_edges = [
                edge
                for edge in repository.list_edges(
                    user_id,
                    include_rejected=True,
                    source_id=pattern_id,
                    target_id=resource_id,
                    edge_type=EdgeType.PATTERN_RESOURCE,
                )
            ]
            existing_edge = existing_edges[0] if existing_edges else None
            if (
                requested_action == PatternResourceReviewAction.REOPEN
                and existing_edge is None
            ):
                raise ValueError("只有已有模式资源关系才能重新确认")
            existing_items = _pattern_resource_items(existing_edge)
            previous = next(
                (item for item in existing_items if str(item.get("status") or "") == "active"),
                None,
            ) or (existing_items[-1] if existing_items else {})

            resolved_evidence = (
                relationship_evidence
                if _relation_value_has_content(relationship_evidence)
                else previous.get("relationship_evidence")
            )
            resolved_conditions = (
                applicability_conditions
                if _relation_value_has_content(applicability_conditions)
                else previous.get("applicability_conditions")
            )
            if requested_action in {
                PatternResourceReviewAction.CONFIRM,
                PatternResourceReviewAction.CORRECT,
                PatternResourceReviewAction.REOPEN,
            }:
                if not _relation_value_has_content(resolved_evidence):
                    raise ApiValidationError("关系证据不能为空", field="relationship_evidence", code="required")
                if not _relation_value_has_content(resolved_conditions):
                    raise ApiValidationError("适用条件不能为空", field="applicability_conditions", code="required")
            # Re-confirming a stale relation may omit the evidence fields in
            # the request, but the previously recorded event anchors still
            # need to be checked.  Resolve the final evidence set first and
            # compare every event version while the review transaction holds
            # its write lock.
            prior_event_ids = previous.get("evidence_event_ids", [])
            if not isinstance(prior_event_ids, list):
                prior_event_ids = []
            prior_event_versions = previous.get("event_versions", {})
            if not isinstance(prior_event_versions, dict):
                prior_event_versions = {}
            resolved_evidence_event_ids = (
                []
                if clear_evidence
                else list(evidence_event_ids or prior_event_ids)
            )
            resolved_event_versions = (
                {}
                if clear_evidence
                else dict(event_versions or prior_event_versions)
            )
            # Terminal judgements are allowed to close a stale relation even
            # when one of its historical event anchors was revised, retired,
            # or deleted.  Those anchors stay in the audit snapshot; only a
            # new active confirmation needs to prove that every supplied
            # event still exists and matches its expected version.
            if requested_action in {
                PatternResourceReviewAction.CONFIRM,
                PatternResourceReviewAction.CORRECT,
                PatternResourceReviewAction.REOPEN,
            }:
                for event_id in resolved_evidence_event_ids:
                    event = repository.get_memory(event_id)
                    if not _is_active_event_id(event, user_id, repository=repository):
                        raise ValueError("关系证据必须来自当前有效的事件")
                    actual_version = event.updated_at.isoformat()
                    expected_version = resolved_event_versions.get(event_id)
                    if expected_version and expected_version != actual_version:
                        raise ValueError("关系证据事件已被修改，请刷新后重试")
                    resolved_event_versions[event_id] = actual_version
                if pattern.evidence_review_status != "current" and not clear_evidence:
                    raise ValueError("长期模式证据正在复核，暂不能确认资源关系")

            relation_id = _pattern_resource_relation_id(pattern_id, resource_id)
            old_evidence = previous.get("relationship_evidence")
            old_conditions = previous.get("applicability_conditions")
            values_changed = old_evidence != resolved_evidence or old_conditions != resolved_conditions
            if requested_action == PatternResourceReviewAction.REJECT:
                actual_status = EdgeStatus.REJECTED
                actual_action = PatternResourceReviewAction.REJECT.value
                item_status = "rejected"
            elif requested_action == PatternResourceReviewAction.RETIRE:
                actual_status = EdgeStatus.RETIRED
                actual_action = PatternResourceReviewAction.RETIRE.value
                item_status = "retired"
            else:
                actual_status = EdgeStatus.CONFIRMED
                if existing_edge is not None and existing_edge.status in {
                    EdgeStatus.REJECTED,
                    EdgeStatus.RETIRED,
                }:
                    actual_action = PatternResourceReviewAction.REOPEN.value
                elif existing_edge is not None and values_changed:
                    actual_action = PatternResourceReviewAction.CORRECT.value
                elif requested_action == PatternResourceReviewAction.CORRECT:
                    actual_action = PatternResourceReviewAction.CORRECT.value
                else:
                    actual_action = requested_action.value
                item_status = "active"

            now = utc_now()
            revisions = [
                dict(item)
                for item in (previous.get("revisions") or [])
                if isinstance(item, dict)
            ]
            if values_changed and old_evidence is not None and old_conditions is not None:
                revisions.append(
                    {
                        "revision_id": f"{previous.get('review_record_id') or 'legacy'}:0",
                        "relationship_evidence": old_evidence,
                        "applicability_conditions": old_conditions,
                        "action": previous.get("review_action") or "confirm",
                        "status": "historical",
                        "changed_at": previous.get("updated_at") or now.isoformat(),
                        "review_record_id": previous.get("review_record_id"),
                    }
                )
                revisions.append(
                    {
                        "revision_id": f"{current_review.id}:{len(revisions) + 1}",
                        "relationship_evidence": resolved_evidence,
                        "applicability_conditions": resolved_conditions,
                        "action": actual_action,
                        "status": item_status,
                        "changed_at": now.isoformat(),
                        "review_record_id": current_review.id,
                    }
                )
            review_history = [
                dict(item)
                for item in (previous.get("review_history") or [])
                if isinstance(item, dict)
            ]
            review_history.append(
                {
                    "review_record_id": current_review.id,
                    "action": actual_action,
                    "status": actual_status.value,
                    "changed_at": now.isoformat(),
                }
            )
            relation_item = {
                **previous,
                "evidence_id": relation_id,
                "relation_id": relation_id,
                "pattern_id": pattern_id,
                "resource_id": resource_id,
                "relationship_evidence": resolved_evidence,
                "applicability_conditions": resolved_conditions,
                "evidence_event_ids": resolved_evidence_event_ids,
                "event_versions": resolved_event_versions,
                "pattern_version": pattern.updated_at.isoformat(),
                "resource_version": resource.updated_at.isoformat(),
                "review_record_id": current_review.id,
                "review_action": actual_action,
                "review_history": review_history[-50:],
                "revisions": revisions[-50:],
                "evidence_history": revisions[-50:],
                "evidence_review_status": "current",
                "evidence_review_reason": None,
                "evidence_source": "event_evidence" if resolved_evidence_event_ids else "user_assertion",
                "status": item_status,
                "updated_at": now.isoformat(),
            }
            properties = dict(existing_edge.properties) if existing_edge is not None else {}
            properties.update(
                {
                    "source": "pattern_resource_review",
                    "creation_reason": "user_confirmed_pattern_resource",
                    "relation_id": relation_id,
                    "pattern_version": pattern.updated_at.isoformat(),
                    "resource_version": resource.updated_at.isoformat(),
                    "relationship_evidence": resolved_evidence,
                    "applicability_conditions": resolved_conditions,
                    "evidence_event_ids": relation_item["evidence_event_ids"],
                    "event_versions": relation_item["event_versions"],
                    "evidence_source": relation_item["evidence_source"],
                    "review_record_id": current_review.id,
                    "review_action": actual_action,
                    "review_history": review_history[-50:],
                    "revisions": revisions[-50:],
                    "user_confirmed": actual_status == EdgeStatus.CONFIRMED,
                    "evidence_review_status": "current",
                    "evidence_review_reason": None,
                    "related_object_versions": {
                        "source": {"id": pattern.id, "version": pattern.updated_at.isoformat()},
                        "target": {"id": resource.id, "version": resource.updated_at.isoformat()},
                    },
                    "evidence_items": [relation_item],
                }
            )
            updated_edge = (
                existing_edge.model_copy(
                    update={
                        "status": actual_status,
                        "properties": properties,
                        "updated_at": now,
                    }
                )
                if existing_edge is not None
                else Edge(
                    user_id=user_id,
                    source_id=pattern_id,
                    target_id=resource_id,
                    edge_type=EdgeType.PATTERN_RESOURCE,
                    status=actual_status,
                    properties=properties,
                )
            )
            saved_edge = repository.save_pattern_resource_edge(updated_edge)
            result = {
                "pattern": _serialize(pattern),
                "resource": _serialize(resource),
                "relation": _pattern_resource_relation_payload(
                    saved_edge,
                    pattern=pattern,
                    resource=resource,
                ),
                "edge": _serialize(saved_edge),
                "__review_action": actual_action,
                "__review_update": {
                    "relationship_evidence": resolved_evidence,
                    "applicability_conditions": resolved_conditions,
                    "evidence_event_ids": relation_item["evidence_event_ids"],
                    "event_versions": relation_item["event_versions"],
                    "pattern_version": pattern.updated_at.isoformat(),
                    "resource_version": resource.updated_at.isoformat(),
                    "normalized_payload": {
                        **current_review.normalized_payload,
                        "event_versions": relation_item["event_versions"],
                    },
                },
            }
            return result

        result, persisted_review, _ = self.repository.apply_pattern_resource_review_transaction(
            review=review,
            operation=operation,
        )
        result = dict(result)
        result["review"] = _serialize_review_record(persisted_review)
        if isinstance(result.get("relation"), dict):
            result["relation"]["review"] = result["review"]
        return result

    def confirm_pattern_resource(
        self,
        pattern_id: str,
        resource_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Command-vocabulary alias for :meth:`review_pattern_resource`."""

        return self.review_pattern_resource(pattern_id, resource_id, payload)

    def _resource_matches(
        self,
        user_id: str,
        *,
        name: Any,
        resource_type: Any,
        memory_source: MemoryStoreReadSnapshot | None = None,
    ) -> list[dict[str, Any]]:
        name_key = _resource_name_key(name)
        type_value = str(resource_type or "").strip().lower()
        if not name_key or not type_value:
            return []
        matches: list[dict[str, Any]] = []
        source = memory_source or self.repository
        for resource in source.list_memories(user_id, MemoryType.RESOURCE):
            if not isinstance(resource, ResourceMemory):
                continue
            if (
                resource.status != ResourceStatus.ACTIVE
                or not resource.user_verified
                or resource.verification_status
                not in {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}
            ):
                continue
            if resource.resource_type.value != type_value:
                continue
            resource_key = _resource_name_key(resource.name)
            if not resource_key:
                continue
            if resource_key == name_key:
                match_kind = "exact"
                score = 1.0
            elif name_key in resource_key or resource_key in name_key:
                match_kind = "similar"
                score = 0.75
            else:
                continue
            matches.append(
                {
                    "id": resource.id,
                    "name": resource.name,
                    "resource_type": resource.resource_type.value,
                    "status": resource.status.value,
                    "match_kind": match_kind,
                    "match_score": score,
                }
            )
        return sorted(matches, key=lambda item: (-item["match_score"], item["name"]))[:8]

    def review_resource_effect(
        self,
        resource_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Record or rejudge one resource effect in a concrete event context."""

        user_id = _required_text(payload, "user_id", 100)
        event_id = str(
            payload.get("event_id") or payload.get("source_event_id") or ""
        ).strip()
        if not event_id:
            raise ApiValidationError("来源事件不能为空", field="event_id", code="required")

        raw_decision = str(
            payload.get("effect_decision") or payload.get("decision") or ""
        ).strip().lower()
        decision_aliases = {
            "effective": "effective",
            "有效": "effective",
            "ineffective": "ineffective",
            "无效": "ineffective",
            "副作用": "ineffective",
        }
        effect_decision = decision_aliases.get(raw_decision)
        if effect_decision is None:
            raise ApiValidationError(
                "effect_decision 必须是 effective 或 ineffective",
                field="effect_decision",
            )

        raw_context = payload.get("effect_context", payload.get("context"))
        effect_context = _normalize_effect_context(raw_context)
        if not _effect_context_has_content(effect_context):
            raise ApiValidationError(
                "效果情境不能为空",
                field="effect_context",
                code="required",
            )
        context_key = resource_effect_context_key(effect_context)
        supplied_context_key = str(
            payload.get("effect_context_key") or payload.get("context_id") or ""
        ).strip()
        if supplied_context_key and supplied_context_key != context_key:
            raise ValueError("effect_context_key 必须由 effect_context 稳定派生")

        evidence_text = str(payload.get("evidence_text") or "").strip()[:2_000]

        raw_action = str(payload.get("action") or payload.get("review_action") or "").strip().lower()
        try:
            requested_action = ResourceEffectReviewAction(raw_action) if raw_action else ResourceEffectReviewAction.CONFIRM
        except ValueError as exc:
            raise ApiValidationError(
                "action 必须是 confirm、correct 或 rejudge",
                field="action",
            ) from exc
        reviewed_by = str(
            payload.get("reviewed_by") or payload.get("changed_by") or user_id
        ).strip()[:100] or user_id
        normalized_payload = {
            "user_id": user_id,
            "resource_id": resource_id,
            "event_id": event_id,
            "effect_decision": effect_decision,
            "effect_context": effect_context,
            "effect_context_key": context_key,
            "evidence_text": evidence_text,
            "action": requested_action.value,
            "reviewed_by": reviewed_by,
            "expected_effect_version": str(
                payload.get("expected_effect_version") or ""
            ).strip(),
        }
        payload_fingerprint = hashlib.sha256(
            canonical_review_content(normalized_payload).encode("utf-8")
        ).hexdigest()
        idempotency_key = str(payload.get("idempotency_key") or "").strip()
        if idempotency_key:
            if len(idempotency_key) > 200:
                raise ApiValidationError("幂等键不能超过 200 个字符", field="idempotency_key")
        else:
            idempotency_key = f"resource-effect-review:{payload_fingerprint}"

        review = ResourceEffectReviewRecord(
            user_id=user_id,
            resource_id=resource_id,
            event_id=event_id,
            effect_context_key=context_key,
            effect_decision=effect_decision,
            action=requested_action,
            idempotency_key=idempotency_key,
            payload_fingerprint=payload_fingerprint,
            normalized_payload=normalized_payload,
            reviewed_by=reviewed_by,
        )

        def operation(repository: Any, current_review: ResourceEffectReviewRecord) -> dict[str, Any]:
            resource = repository.get_memory(resource_id)
            if (
                not isinstance(resource, ResourceMemory)
                or resource.user_id != user_id
                or resource.status != ResourceStatus.ACTIVE
                or not resource.user_verified
                or resource.verification_status
                not in {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}
            ):
                raise ValueError("只能为已确认且仍有效的资源记录效果")
            event = repository.get_memory(event_id)
            if not _is_active_event_id(event, user_id, repository=repository):
                raise ValueError("效果证据必须来自当前有效的事件")
            usage_edges = repository.list_edges(
                user_id,
                include_rejected=True,
                source_id=event_id,
                target_id=resource_id,
                edge_type=EdgeType.USED_RESOURCE,
            )
            if not any(edge.status == EdgeStatus.CONFIRMED for edge in usage_edges):
                raise ValueError("只有已确认资源使用关系的事件才能记录效果")

            edge_types = {
                "effective": EdgeType.RESOURCE_EFFECTIVE_IN,
                "ineffective": EdgeType.RESOURCE_INEFFECTIVE_IN,
            }
            target_edge_type = edge_types[effect_decision]
            opposite_edge_type = edge_types[
                "ineffective" if effect_decision == "effective" else "effective"
            ]
            existing_edges = {
                edge.edge_type: edge
                for edge in repository.list_edges(
                    user_id,
                    include_rejected=True,
                    source_id=event_id,
                    target_id=resource_id,
                )
                if edge.edge_type in set(edge_types.values())
            }
            expected_version = str(
                payload.get("expected_effect_version") or ""
            ).strip()
            if expected_version:
                current_versions = [
                    edge.updated_at.isoformat() for edge in existing_edges.values()
                ]
                actual_version = max(current_versions, default="")
                if actual_version != expected_version:
                    raise ValueError("效果记录已被其他审核修改，请刷新后重试")

            now = utc_now()
            target_edge = existing_edges.get(target_edge_type)
            opposite_edge = existing_edges.get(opposite_edge_type)
            target_items = _resource_effect_items(target_edge)
            opposite_items = _resource_effect_items(opposite_edge)
            prior_item: dict[str, Any] | None = None
            prior_decision: str | None = None
            for edge_decision, items in (
                ("effective", target_items),
                ("ineffective", opposite_items),
            ):
                for item in items:
                    if _effect_item_context_key(item) != context_key:
                        continue
                    if prior_item is None or item.get("status") == "active":
                        prior_item = item
                        prior_decision = str(
                            item.get("effect_decision") or edge_decision
                        ).strip().lower()

            actual_action = requested_action.value
            if prior_decision and prior_decision != effect_decision:
                actual_action = ResourceEffectReviewAction.REJUDGE.value
            elif prior_item and str(prior_item.get("evidence_text") or "") != evidence_text:
                actual_action = ResourceEffectReviewAction.CORRECT.value

            def update_item(
                item: dict[str, Any] | None,
                *,
                status: str,
                item_decision: str,
                retired_reason: str | None = None,
            ) -> dict[str, Any]:
                existing = dict(item or {})
                revisions = _effect_item_revisions(existing)
                old_evidence = str(existing.get("evidence_text") or "")
                old_decision = str(existing.get("effect_decision") or "").strip().lower()
                if old_evidence and not revisions:
                    revisions.append(
                        {
                            "revision_id": f"{existing.get('review_record_id') or 'legacy'}:0",
                            "evidence_text": old_evidence,
                            "evidence_fingerprint": _effect_evidence_fingerprint(old_evidence),
                            "effect_decision": old_decision or item_decision,
                            "action": existing.get("review_action") or "confirm",
                            "user_confirmed": True,
                            "reviewed_by": existing.get("reviewed_by") or reviewed_by,
                            "changed_at": existing.get("updated_at") or existing.get("created_at") or now.isoformat(),
                            "review_record_id": existing.get("review_record_id"),
                            "status": "historical",
                        }
                    )
                if status == "active" and (
                    old_evidence != evidence_text or old_decision != item_decision
                ):
                    revisions.append(
                        {
                            "revision_id": f"{current_review.id}:{len(revisions) + 1}",
                            "evidence_text": evidence_text,
                            "evidence_fingerprint": _effect_evidence_fingerprint(evidence_text),
                            "effect_decision": item_decision,
                            "action": actual_action,
                            "user_confirmed": True,
                            "reviewed_by": reviewed_by,
                            "changed_at": now.isoformat(),
                            "review_record_id": current_review.id,
                            "status": "active",
                        }
                    )
                review_history = existing.get("review_history")
                if not isinstance(review_history, list):
                    review_history = []
                review_history.append(
                    {
                        "review_record_id": current_review.id,
                        "action": actual_action,
                        "effect_decision": item_decision,
                        "changed_at": now.isoformat(),
                        "status": status,
                    }
                )
                result = {
                    **existing,
                    "context_id": context_key,
                    "effect_context_key": context_key,
                    "effect_context": effect_context,
                    "effect_decision": item_decision,
                    "evidence_text": evidence_text if status == "active" else old_evidence,
                    "evidence_fingerprint": _effect_evidence_fingerprint(
                        evidence_text if status == "active" else old_evidence
                    ) if (evidence_text if status == "active" else old_evidence) else "",
                    "status": status,
                    "source_id": event_id,
                    "target_id": resource_id,
                    "source_version": event.updated_at.isoformat(),
                    "target_version": resource.updated_at.isoformat(),
                    "review_record_id": current_review.id,
                    "review_action": actual_action,
                    "user_confirmed": True,
                    "reviewed_by": reviewed_by,
                    "review_history": review_history[-50:],
                    "revisions": revisions[-50:],
                    "evidence_history": revisions[-50:],
                    "updated_at": now.isoformat(),
                }
                if status == "active":
                    result.pop("retired_at", None)
                    result.pop("retired_reason", None)
                    result.pop("retired_by", None)
                elif retired_reason:
                    result.update(
                        {
                            "retired_at": now.isoformat(),
                            "retired_reason": retired_reason,
                            "retired_by": reviewed_by,
                        }
                    )
                return result

            target_existing_item = next(
                (
                    item
                    for item in target_items
                    if _effect_item_context_key(item) == context_key
                ),
                None,
            )
            # A rejudge moves the same immutable context item across the two
            # physical edge types.  Seed the new side from the old item so
            # its evidence revisions and review history remain intact.
            target_seed = (
                target_existing_item
                if target_existing_item is not None
                and target_existing_item.get("status") == "active"
                else (prior_item or target_existing_item)
            )
            target_item = update_item(
                target_seed,
                status="active",
                item_decision=effect_decision,
            )
            target_items = [
                item
                for item in target_items
                if _effect_item_context_key(item) != context_key
            ] + [target_item]

            if opposite_edge is not None:
                updated_opposite: list[dict[str, Any]] = []
                for item in opposite_items:
                    if _effect_item_context_key(item) == context_key:
                        updated_opposite.append(
                            update_item(
                                item,
                                status="retired",
                                item_decision=opposite_edge_type.value.removeprefix("resource_").removesuffix("_in"),
                                retired_reason=f"rejudged_to_{effect_decision}",
                            )
                        )
                    else:
                        updated_opposite.append(item)
                opposite_items = updated_opposite

            def save_effect_edge(
                edge: Edge | None,
                edge_type: EdgeType,
                items: list[dict[str, Any]],
            ) -> Edge | None:
                if edge is None and not items:
                    return None
                active_items = [item for item in items if item.get("status") == "active"]
                latest = active_items[-1] if active_items else (items[-1] if items else {})
                edge_status = resource_effect_edge_status(items)
                decision_value = (
                    "effective"
                    if edge_type == EdgeType.RESOURCE_EFFECTIVE_IN
                    else "ineffective"
                )
                properties = dict(edge.properties) if edge is not None else {}
                properties.update(
                    {
                        "source": "resource_effect_review",
                        "creation_reason": "user_confirmed_resource_effect",
                        "effect_decision": decision_value,
                        "effect_context": latest.get("effect_context") or effect_context,
                        "effect_context_key": latest.get("effect_context_key") or context_key,
                        "user_confirmed": True,
                        "reviewed_by": reviewed_by,
                        "effect_contexts": [
                            {
                                "effect_context_key": _effect_item_context_key(item),
                                "effect_context": item.get("effect_context"),
                                "status": item.get("status"),
                            }
                            for item in items
                            if _effect_item_context_key(item)
                        ],
                        "event_version": event.updated_at.isoformat(),
                        "resource_version": resource.updated_at.isoformat(),
                        "related_object_versions": {
                            "source": {
                                "id": event.id,
                                "version": event.updated_at.isoformat(),
                            },
                            "target": {
                                "id": resource.id,
                                "version": resource.updated_at.isoformat(),
                            },
                        },
                        "evidence_text": latest.get("evidence_text") or "",
                        "review_record_id": current_review.id,
                        "evidence_items": items,
                    }
                )
                updated_edge = (
                    edge.model_copy(
                        update={
                            "status": edge_status,
                            "properties": properties,
                            "updated_at": now,
                        }
                    )
                    if edge is not None
                    else Edge(
                        user_id=user_id,
                        source_id=event_id,
                        target_id=resource_id,
                        edge_type=edge_type,
                        status=edge_status,
                        properties=properties,
                    )
                )
                return repository.save_resource_effect_edge(updated_edge)

            saved_target = save_effect_edge(target_edge, target_edge_type, target_items)
            saved_opposite = save_effect_edge(
                opposite_edge, opposite_edge_type, opposite_items
            )
            saved_edges = [edge for edge in (saved_target, saved_opposite) if edge is not None]
            result_effects = []
            for edge in saved_edges:
                for item in edge.properties.get("evidence_items", []):
                    if _effect_item_context_key(item) == context_key:
                        result_effects.append(
                            {
                                "edge": _serialize(edge),
                                "item": item,
                            }
                        )
            return {
                "resource": _serialize(resource),
                "event": _serialize(event),
                "effect_context_key": context_key,
                "effect_decision": effect_decision,
                "effect": target_item,
                "effects": result_effects,
                "edges": [_serialize(edge) for edge in saved_edges],
                "__review_action": actual_action,
            }

        result, persisted_review, _ = self.repository.apply_resource_effect_review_transaction(
            review=review,
            operation=operation,
        )
        result = dict(result)
        result["review"] = _serialize_review_record(persisted_review)
        return result

    # A descriptive alias keeps callers that use the command vocabulary
    # ``confirm_resource_effect`` compatible with the review endpoint.
    def confirm_resource_effect(
        self,
        resource_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return self.review_resource_effect(resource_id, payload)

    def runtime_capabilities(
        self,
        user_id: str,
        *,
        sensitivity: str | SensitivityLevel = SensitivityLevel.NORMAL,
        explicit_consent: bool = False,
        enforce_per_request_consent: bool = True,
        event_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        config = load_model_config()
        settings = self.repository.privacy_settings(user_id)
        profile = self.outbound_gateway.policy_profile(
            user_id,
            model_config=config,
        )
        try:
            level = sensitivity if isinstance(sensitivity, SensitivityLevel) else SensitivityLevel(str(sensitivity))
        except ValueError:
            level = SensitivityLevel.NORMAL
        blocked: list[str] = []
        if not config.configured:
            blocked.append("模型尚未完成本地配置")
        if not settings.model_enabled:
            blocked.append("模型使用开关未开启")
        if not settings.network_enabled:
            blocked.append("网络策略未开启")
        if not enforce_per_request_consent and profile.confirmation_required:
            blocked.append("外部模型策略尚未确认")
        if enforce_per_request_consent and not explicit_consent:
            blocked.append("本轮尚未获得明确发送授权")
        if level == SensitivityLevel.TRAUMA:
            blocked.append("创伤内容禁止通过普通模型通道发送")
        return {
            "model": {
                "configured": config.configured,
                "provider": config.provider,
                "model": config.model,
                "last_probe_status": config.last_probe_status,
                "last_probe_at": config.last_probe_at,
            },
            "policy": {
                **profile.public_dict(),
                "network_enabled": settings.network_enabled,
                "raw_source_allowed": settings.allow_raw_source,
                "trauma_outbound_allowed": False,
            },
            "actions": {
                "local_simulation_allowed": True,
                "model_chat_allowed": not blocked,
                "model_chat_blocked_reasons": blocked,
                "policy_confirmation_required": profile.confirmation_required,
            },
            "sensitivity": level.value,
            "explicit_consent": bool(explicit_consent),
            "enforce_per_request_consent": enforce_per_request_consent,
            "event_count": len(event_ids or []),
        }

    def update_privacy_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100, label="用户")
        if ("forbid_person_name_outbound" in payload
                and not isinstance(payload["forbid_person_name_outbound"], bool)):
            raise ApiValidationError("人物姓名外发开关必须为布尔值", field="forbid_person_name_outbound")
        current = self.repository.privacy_settings(user_id, create_if_missing=True)
        config = load_model_config()
        target_model_enabled = (
            current.model_enabled
            if payload.get("model_enabled") is None
            else bool(payload.get("model_enabled"))
        )
        target_network_enabled = (
            current.network_enabled
            if payload.get("network_enabled") is None
            else bool(payload.get("network_enabled"))
        )
        target_raw_source = (
            current.allow_raw_source
            if payload.get("allow_raw_source") is None
            else bool(payload.get("allow_raw_source"))
        )
        target_profile = OutboundPolicyProfile(
            user_id=user_id,
            provider=config.provider,
            model=config.model,
            model_configured=config.configured,
            model_enabled=target_model_enabled,
            network_enabled=target_network_enabled,
            allow_raw_source=target_raw_source,
            acknowledged_policy_version=current.acknowledged_policy_version,
            acknowledged_policy_key=current.acknowledged_policy_key,
            acknowledged_provider=current.acknowledged_provider,
            acknowledged_at=current.acknowledged_at,
        )
        acknowledge_policy = any(
            bool(payload.get(key))
            for key in (
                "acknowledge_policy",
                "confirm_policy",
                "policy_acknowledged",
            )
        )
        settings = self.repository.update_privacy_settings(
            user_id,
            model_enabled=payload.get("model_enabled"),
            network_enabled=payload.get("network_enabled"),
            allow_raw_source=payload.get("allow_raw_source"),
            forbid_person_name_outbound=payload.get("forbid_person_name_outbound"),
            provider=config.provider,
            model=config.model,
            policy_version=target_profile.policy_version,
            acknowledge_policy=acknowledge_policy and target_profile.external_enabled,
            acknowledged_policy_key=target_profile.policy_key,
        )
        runtime = self.runtime_capabilities(
            user_id,
            enforce_per_request_consent=False,
        )
        return {
            "privacy": asdict(settings),
            "policy": runtime["policy"],
            "runtime_capabilities": runtime,
        }

    def get_privacy_settings(self, user_id: str) -> dict[str, Any]:
        """Read and initialize the current store's external-model policy."""

        user_id = _required_text({"user_id": user_id}, "user_id", 100, label="用户")
        settings = self.repository.privacy_settings(user_id, create_if_missing=True)
        runtime = self.runtime_capabilities(
            user_id,
            enforce_per_request_consent=False,
        )
        return {
            "privacy": asdict(settings),
            "policy": runtime["policy"],
            "runtime_capabilities": runtime,
        }

    def answers(self, user_id: str) -> dict[str, Any]:
        """List source-grounded answers with their event evidence index."""

        events = {
            event.id: event
            for event in self.repository.list_memories(user_id, MemoryType.EVENT)
            if isinstance(event, EventMemory)
        }
        answer_nodes = self.repository.list_memories(user_id, MemoryType.ANSWER)
        payloads: list[dict[str, Any]] = []
        for answer in answer_nodes:
            if not isinstance(answer, AnswerMemory):
                continue
            if self.repository.is_lifecycle_retired(
                user_id,
                "answer",
                answer.id,
            ):
                continue
            payload = _serialize(answer)
            evidence_ids = list(
                dict.fromkeys(answer.evidence_event_ids + answer.source_event_ids)
            )
            payload["evidence_events"] = [
                _serialize(events[event_id])
                for event_id in evidence_ids
                if event_id in events
            ]
            payloads.append(payload)
        return {"answers": payloads}

    def create_answer(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create a user-authored answer without requiring an evidence event."""

        user_id = _required_text(payload, "user_id", 100, label="用户")
        answer_contents = _required_text(payload, "answer_contents", 2_000, label="回答内容")
        evidence_text = _optional_text(payload.get("evidence_text"), 2_000) or answer_contents
        answer_type = AnswerType(_required_text(payload, "answer_type", 40, label="回答类型"))
        answer_scope = AnswerScope(
            str(payload.get("answer_scope") or AnswerScope.SINGLE_EVENT.value)
        )
        evidence_ids = self._answer_event_ids_from_payload(payload)
        evidence_events = self._answer_evidence_events(user_id, evidence_ids)
        requested_sensitivity = SensitivityLevel(
            payload.get("sensitivity", SensitivityLevel.NORMAL.value)
        )
        answer_sensitivity = _highest_sensitivity(
            [requested_sensitivity, *(event.sensitivity for event in evidence_events.values())]
        )
        answer = AnswerMemory(
            user_id=user_id,
            answer_scope=answer_scope,
            answer_type=answer_type,
            answer_contents=answer_contents,
            evidence_text=evidence_text,
            source=SourceType.MANUAL,
            source_event_ids=evidence_ids,
            evidence_event_ids=evidence_ids,
            related_pattern_ids=_unique_texts(_string_list(payload.get("related_pattern_ids")))[:20],
            applies_when=_unique_texts(_string_list(payload.get("applies_when")))[:20],
            not_applies_when=_unique_texts(_string_list(payload.get("not_applies_when")))[:20],
            framework_used=self._answer_frameworks(payload.get("framework_used")),
            answer_status=AnswerStatus(payload.get("answer_status", AnswerStatus.HYPOTHESIS.value)),
            status=AnswerMemoryStatus.ACTIVE,
            confidence=_optional_float(payload.get("confidence")),
            sensitivity=answer_sensitivity,
            origin=MemoryOrigin.EXPLICIT_USER,
            verification_status=VerificationStatus.USER_CONFIRMED,
        )
        self.repository.save_memory_edge_transaction(
            memories=[answer],
            edges=self._answer_evidence_edges(answer),
            memory_changes=[
                {
                    "user_id": user_id,
                    "command_id": str(
                        payload.get("command_id")
                        or payload.get("idempotency_key")
                        or f"answer-create:{answer.id}"
                    ),
                    "source_memory_id": answer.id,
                    "source_revision": entity_revision(answer),
                    "change_kind": "answer",
                    "reason": "explicit_user_create",
                    "affected": [
                        {
                            "kind": "answer",
                            "answer_id": answer.id,
                            "action": "created",
                        }
                    ],
                    "created_at": answer.updated_at.isoformat(),
                }
            ],
        )
        return {"answer": _serialize(answer), "message": "回答记忆已保存"}

    def save_manual_answer(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Compatibility name for adapters that use the profile workflow vocabulary."""

        return self.create_answer(payload)

    def update_answer(self, answer_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Apply a user correction while retaining provenance and revisions."""

        user_id = _required_text(payload, "user_id", 100, label="用户")
        answer = self._answer_for_user(answer_id, user_id)
        if answer.status == AnswerMemoryStatus.RETIRED:
            raise ValueError("已停用的回答不能直接编辑")
        answer_contents = (
            _required_text(payload, "answer_contents", 2_000, label="回答内容")
            if "answer_contents" in payload
            else answer.answer_contents
        )
        evidence_text = (
            _required_text(payload, "evidence_text", 2_000, label="证据说明")
            if "evidence_text" in payload
            else answer.evidence_text
        )
        revisions = list(answer.revision_history)
        if answer_contents != answer.answer_contents or evidence_text != answer.evidence_text:
            revisions.append(
                AnswerRevision(
                    answer_contents=answer.answer_contents,
                    evidence_text=answer.evidence_text,
                    changed_by=_optional_text(payload.get("changed_by"), 100) or user_id,
                )
            )
        source_event_ids = list(answer.source_event_ids)
        evidence_event_ids = list(answer.evidence_event_ids)
        if "evidence_event_ids" in payload or "source_event_ids" in payload:
            additional_ids = self._answer_event_ids_from_payload(payload)
            existing_ids = set(answer.source_event_ids) | set(answer.evidence_event_ids)
            self._answer_evidence_events(
                user_id,
                [event_id for event_id in additional_ids if event_id not in existing_ids],
            )
            source_event_ids = list(dict.fromkeys(source_event_ids + additional_ids))
            evidence_event_ids = list(dict.fromkeys(evidence_event_ids + additional_ids))
        linked_events = self._answer_events_for_sensitivity(
            user_id,
            list(dict.fromkeys(source_event_ids + evidence_event_ids)),
        )
        answer_sensitivity = _highest_sensitivity(
            [answer.sensitivity, *(event.sensitivity for event in linked_events.values())]
        )
        updated = answer.model_copy(
            update={
                "answer_contents": answer_contents,
                "evidence_text": evidence_text,
                "answer_scope": (
                    AnswerScope(str(payload["answer_scope"]))
                    if "answer_scope" in payload
                    else answer.answer_scope
                ),
                "answer_type": (
                    AnswerType(str(payload["answer_type"]))
                    if "answer_type" in payload
                    else answer.answer_type
                ),
                "related_pattern_ids": (
                    _unique_texts(_string_list(payload.get("related_pattern_ids")))[:20]
                    if "related_pattern_ids" in payload
                    else answer.related_pattern_ids
                ),
                "applies_when": (
                    _unique_texts(_string_list(payload.get("applies_when")))[:20]
                    if "applies_when" in payload
                    else answer.applies_when
                ),
                "not_applies_when": (
                    _unique_texts(_string_list(payload.get("not_applies_when")))[:20]
                    if "not_applies_when" in payload
                    else answer.not_applies_when
                ),
                "framework_used": (
                    self._answer_frameworks(payload.get("framework_used"))
                    if "framework_used" in payload
                    else answer.framework_used
                ),
                "source_event_ids": source_event_ids,
                "evidence_event_ids": evidence_event_ids,
                "sensitivity": answer_sensitivity,
                "answer_status": AnswerStatus.REVISED,
                "status": AnswerMemoryStatus.REVISED,
                "verification_status": VerificationStatus.USER_CORRECTED,
                "user_verified": True,
                "revision_history": revisions[-20:],
                "updated_at": utc_now(),
            }
        )
        updated = AnswerMemory.model_validate(updated.model_dump(mode="python"))
        self.repository.save_memory_edge_transaction(
            memories=[updated],
            edges=self._answer_evidence_edges(updated),
            memory_changes=[
                {
                    "user_id": user_id,
                    "command_id": str(
                        payload.get("command_id")
                        or payload.get("idempotency_key")
                        or f"answer-update:{updated.id}:{updated.updated_at.isoformat()}"
                    ),
                    "source_memory_id": updated.id,
                    "source_revision": entity_revision(updated),
                    "change_kind": "answer",
                    "reason": "explicit_user_correction",
                    "affected": [
                        {
                            "kind": "answer",
                            "answer_id": updated.id,
                            "action": "corrected",
                        }
                    ],
                    "created_at": updated.updated_at.isoformat(),
                }
            ],
        )
        return {"answer": _serialize(updated), "message": "回答记忆已修订"}

    def link_answer_evidence(self, answer_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Add one or more user-owned event evidence links without deleting provenance."""

        user_id = _required_text(payload, "user_id", 100, label="用户")
        answer = self._answer_for_user(answer_id, user_id)
        if answer.status == AnswerMemoryStatus.RETIRED:
            raise ValueError("已停用的回答不能继续关联证据")
        raw_ids = payload.get("event_ids")
        if raw_ids is None:
            raw_ids = payload.get("evidence_event_ids", payload.get("source_event_ids"))
        event_ids = _unique_texts(_string_list(raw_ids))[:20]
        if not event_ids:
            raise ApiValidationError("至少需要一条证据事件", field="event_ids", code="required")
        source_event_ids = list(dict.fromkeys(answer.source_event_ids + event_ids))
        evidence_event_ids = list(dict.fromkeys(answer.evidence_event_ids + event_ids))
        linked_events = self._answer_evidence_events(user_id, event_ids)
        answer_sensitivity = _highest_sensitivity(
            [answer.sensitivity, *(event.sensitivity for event in linked_events.values())]
        )
        updated = answer.model_copy(update={
            "source_event_ids": source_event_ids,
            "evidence_event_ids": evidence_event_ids,
            "sensitivity": answer_sensitivity,
            "updated_at": utc_now(),
        })
        updated = AnswerMemory.model_validate(updated.model_dump(mode="python"))
        self.repository.save_memory_edge_transaction(
            memories=[updated],
            edges=self._answer_evidence_edges(updated),
            memory_changes=[
                {
                    "user_id": user_id,
                    "command_id": str(
                        payload.get("command_id")
                        or payload.get("idempotency_key")
                        or f"answer-evidence:{updated.id}:{updated.updated_at.isoformat()}"
                    ),
                    "source_memory_id": updated.id,
                    "source_revision": entity_revision(updated),
                    "change_kind": "answer_evidence",
                    "reason": "explicit_user_evidence_link",
                    "affected": [
                        {
                            "kind": "answer_evidence",
                            "answer_id": updated.id,
                            "entity_ids": [updated.id],
                            "action": "evidence_linked",
                        }
                    ],
                    "created_at": updated.updated_at.isoformat(),
                }
            ],
        )
        return {"answer": _serialize(updated), "message": "证据事件已关联"}

    def retire_answer(self, answer_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Retire an answer in place; its provenance and revision history remain stored."""

        review_payload = dict(payload)
        review_payload["action"] = "retire"
        return self.confirm_answer(answer_id, review_payload)

    def delete_answer(self, answer_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """User-facing delete semantics are retirement, never physical deletion."""

        return self.retire_answer(answer_id, payload)

    def aggregate_answers(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Generate one pending cross-event answer from valid answer memories."""

        return self.application.answer_aggregation.aggregate(payload)

    def summarize_answers(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Compatibility alias for clients that call the action a summary."""

        return self.aggregate_answers(payload)

    def confirm_answer(self, answer_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Confirm or reject a pending cross-event answer candidate."""

        return self.application.answer_aggregation.confirm(answer_id, payload)

    def _answer_for_user(self, answer_id: str, user_id: str) -> AnswerMemory:
        node = self.repository.get_memory(answer_id)
        if not isinstance(node, AnswerMemory) or node.user_id != user_id:
            raise ValueError("回答记忆不存在")
        return node

    @staticmethod
    def _answer_event_ids_from_payload(payload: dict[str, Any]) -> list[str]:
        raw_ids = payload.get("evidence_event_ids")
        if raw_ids is None:
            raw_ids = payload.get("source_event_ids")
        return _unique_texts(_string_list(raw_ids))[:20]

    def _answer_evidence_events(self, user_id: str, event_ids: list[str]) -> dict[str, EventMemory]:
        events: dict[str, EventMemory] = {}
        for event_id in event_ids:
            node = self.repository.get_memory(event_id)
            if not isinstance(node, EventMemory) or node.user_id != user_id:
                raise ValueError("证据事件不存在或不属于当前用户")
            if node.status not in {EventStatus.ACTIVE, EventStatus.REVISED}:
                raise ValueError("只有 active 或 revised 事件可以作为新证据")
            events[event_id] = node
        return events

    def _answer_events_for_sensitivity(
        self,
        user_id: str,
        event_ids: list[str],
    ) -> dict[str, EventMemory]:
        """Read existing evidence without rejecting stale links during review."""

        events: dict[str, EventMemory] = {}
        for event_id in event_ids:
            node = self.repository.get_memory(event_id)
            if isinstance(node, EventMemory) and node.user_id == user_id:
                events[event_id] = node
        return events

    @staticmethod
    def _answer_frameworks(value: Any) -> list[FrameworkType]:
        raw_values = value if isinstance(value, list) else ([value] if value else [])
        if not raw_values:
            return [FrameworkType.NONE]
        return list(dict.fromkeys(FrameworkType(str(item)) for item in raw_values))

    @staticmethod
    def _answer_evidence_edges(answer: AnswerMemory) -> list[Edge]:
        return [
            Edge(
                user_id=answer.user_id,
                source_id=answer.id,
                target_id=event_id,
                edge_type=EdgeType.ANSWER_EVIDENCE,
                status=EdgeStatus.CONFIRMED,
                confidence=answer.confidence,
                properties={
                    "source": "user_answer_evidence",
                    "evidence_text": answer.evidence_text,
                },
            )
            for event_id in answer.evidence_event_ids
        ]

    def _mark_answer_evidence_needs_review(
        self,
        user_id: str,
        event_id: str,
        *,
        repository: Any | None = None,
    ) -> None:
        """Invalidate answer recall when its evidence event changes."""
        self.source_archive_workflow.invalidate_answer_evidence(
            user_id, event_id, repository=repository
        )

    def _freeze_pending_insights_for_event(
        self,
        user_id: str,
        event_id: str,
        *,
        reason: str = "source_event_retired",
        pattern_only: bool = False,
        repository: Any | None = None,
    ) -> None:
        """Discard unresolved insights that can no longer be grounded.

        Pattern candidates are projections of multiple events and must be
        regenerated after one source changes.  Profile candidates retain
        their original pending record so their evidence-version projection
        can mark them as source_changed and offer explicit regeneration.
        ``pattern_only`` is used by revision/undo so unrelated meaning claims
        remain independently reviewable.
        """

        repository = repository or self.repository
        insights = [
            item
            for item in repository.list_memories(user_id, MemoryType.DIALOGUE_INSIGHT)
            if isinstance(item, DialogueInsight)
            and event_id in item.source_event_ids
            and not should_preserve_candidate_after_evidence_loss(item)
            and (
                not pattern_only
                or item.payload_kind in {InsightPayloadKind.PATTERN, InsightPayloadKind.EDGE}
            )
            and item.status in {DialogueInsightStatus.PENDING, DialogueInsightStatus.EDITING}
        ]
        for insight in insights:
            try:
                feedback = (
                    "依赖事件已修订，模式候选冻结并保留审计记录。"
                    if reason in {"event_revision", "event_undo"}
                    else "依赖事件已停用，模式候选冻结并保留审计记录。"
                )
                confirm = getattr(repository, "confirm_insight", None)
                if callable(confirm):
                    confirm(
                        insight.id,
                        user_id,
                        InsightDecision.NO,
                        feedback,
                        synchronize_pattern_edges=insight.payload_kind
                        in {InsightPayloadKind.PATTERN, InsightPayloadKind.EDGE},
                        pattern_candidate_review_action=(
                            PatternCandidateReviewAction.REJECTED
                            if insight.payload_kind in {InsightPayloadKind.PATTERN, InsightPayloadKind.EDGE}
                            else None
                        ),
                        pattern_candidate_review_reason=reason
                        if insight.payload_kind in {InsightPayloadKind.PATTERN, InsightPayloadKind.EDGE}
                        else None,
                    )
                else:
                    frozen = insight.model_copy(
                        update={
                            "status": DialogueInsightStatus.DISCARDED,
                            "verification_status": VerificationStatus.REJECTED,
                            "user_verified": False,
                            "user_feedback": feedback,
                            "updated_at": utc_now(),
                        }
                    )
                    repository.save_memory(frozen)
                    repository.save_insight_confirmation(
                        InsightConfirmation(
                            id=str(uuid4()),
                            insight_id=insight.id,
                            user_id=user_id,
                            decision=InsightDecision.NO,
                            feedback_text=feedback,
                            insight_snapshot=insight.model_dump(mode="json"),
                            created_at=utc_now(),
                        )
                    )
            except (KeyError, ValueError):
                if hasattr(repository, "connection"):
                    raise
                continue
            for edge in repository.list_edges(user_id, include_rejected=True):
                if edge.properties.get("created_from") != insight.id:
                    continue
                if edge.status not in {
                    EdgeStatus.PROPOSED,
                    EdgeStatus.CONFIRMED,
                    EdgeStatus.REJECTED,
                }:
                    continue
                repository.save_edge(
                    edge.model_copy(
                        update={
                            "status": EdgeStatus.RETIRED,
                            "properties": {
                                **edge.properties,
                                "retired_reason": reason,
                            },
                            "updated_at": utc_now(),
                        }
                    )
                )

    def _mark_pattern_evidence_needs_review(
        self,
        user_id: str,
        event_id: str,
        reason: str,
        *,
        repository: Any | None = None,
    ) -> None:
        """Keep pattern state while invalidating both projections of stale evidence."""

        if repository is None:
            from .promotion import PromotionRepository

            with self.repository._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                self._mark_pattern_evidence_needs_review(
                    user_id, event_id, reason,
                    repository=PromotionRepository(self.repository, connection),
                )
            return
        from .dsh_publication import fingerprint as publication_fingerprint, publication_for

        event = repository.get_memory(event_id)
        if not isinstance(event, EventMemory) or event.user_id != user_id:
            event = None
        terminal_reason = reason in {
            "event_rejected",
            "event_retired",
            "source_event_deleted",
        }
        target_status = EdgeStatus.RETIRED if terminal_reason else EdgeStatus.PROPOSED
        for node in repository.list_memories(user_id, MemoryType.PATTERN_BELIEF):
            if not isinstance(node, PatternBeliefMemory) or event_id not in node.evidence_event_ids:
                continue
            if node.status == PatternStatus.RETIRED:
                continue
            review_ids = list(dict.fromkeys([*node.evidence_review_event_ids, event_id]))
            updated = node.model_copy(
                update={
                    "evidence_review_status": "needs_review",
                    "evidence_review_reason": reason,
                    "evidence_review_event_ids": review_ids,
                    "updated_at": utc_now(),
                }
            )
            publication = publication_for(repository, node)
            existing_edges = [
                edge for edge in repository.list_edges(user_id, include_rejected=True)
                if edge.edge_type in {EdgeType.PATTERN_INSTANCE, EdgeType.PATTERN_EVIDENCE}
                and node.id in {edge.source_id, edge.target_id}
            ]
            review_edges: list[Edge] = []
            for evidence_id in node.evidence_event_ids:
                existing_pair = [
                    edge for edge in existing_edges
                    if evidence_id in {edge.source_id, edge.target_id}
                ]
                pair_status = target_status if evidence_id == event_id else EdgeStatus.PROPOSED
                if any(edge.status == EdgeStatus.RETIRED for edge in existing_pair):
                    pair_status = EdgeStatus.RETIRED
                elif any(edge.status == EdgeStatus.REJECTED for edge in existing_pair):
                    pair_status = EdgeStatus.REJECTED
                evidence_event = event if evidence_id == event_id else repository.get_memory(evidence_id)
                if isinstance(evidence_event, EventMemory) and evidence_event.user_id == user_id:
                    review_edges.extend(_pattern_projection_edges(
                        updated, [evidence_event], status=pair_status,
                        source_insight_id=updated.source_insight_id,
                        evidence_review_status="needs_review",
                        evidence_review_reason=reason,
                        evidence_review_event_ids=review_ids,
                    ))
                    continue
                for edge in existing_pair:
                    properties = dict(edge.properties)
                    properties.update(
                        evidence_review_status="needs_review",
                        evidence_review_reason=reason,
                        evidence_review_event_ids=review_ids,
                        retired_reason="source_event_deleted",
                    )
                    properties["evidence_items"] = [
                        {**item, "status": "retired", "evidence_review_status": "needs_review"}
                        if isinstance(item, dict) else item
                        for item in properties.get("evidence_items", [])
                    ]
                    review_edges.append(edge.model_copy(update={
                        "status": EdgeStatus.RETIRED,
                        "properties": properties,
                        "updated_at": utc_now(),
                    }))
            # A pattern version change affects every evidence projection.
            # Rebuild all of them with the node in one SQLite transaction.
            repository.save_memory_edge_transaction(memories=[updated], edges=review_edges)
            if publication is not None:
                repository.connection.execute('''INSERT INTO dsh_partial_review_versions
                    (user_id, store_id, memory_id, source_id, source_revision,
                     before_version, after_version, command_id, created_at)
                    VALUES(?,?,?,?,?,?,?,?,?)''',
                    (node.user_id, repository.store_version_id, node.id,
                     publication['source_id'], publication['source_revision'],
                     publication_fingerprint(node), publication_fingerprint(updated),
                     f"pattern-evidence:{uuid4()}", utc_now().isoformat()))
        # A resource/pattern relation can cite the same event as supporting
        # evidence.  Its own review history remains intact, but the active
        # relation must be reconsidered after the event changes.  The SQLite
        # seam performs this under one write lock and deliberately uses
        # ``proposed`` rather than ``rejected``.
        if hasattr(repository, "invalidate_pattern_resource_evidence_transaction"):
            repository.invalidate_pattern_resource_evidence_transaction(
                user_id,
                event_id,
                reason=reason,
            )

        # SAME_PATTERN edges are also evidence-bearing projections.  Keep the
        # edge for audit/review, but stop it from boosting retrieval until the
        # changed event and its linked pattern have been reconsidered.
        for edge in repository.list_edges(user_id, include_rejected=True):
            if (
                edge.edge_type == EdgeType.SAME_PATTERN
                and event_id in {edge.source_id, edge.target_id}
                and edge.status in {EdgeStatus.PROPOSED, EdgeStatus.CONFIRMED}
            ):
                repository.save_edge(
                    edge.model_copy(
                        update={
                            "properties": {
                                **edge.properties,
                                "evidence_review_status": "needs_review",
                                "evidence_review_reason": reason,
                                "evidence_review_event_ids": _append_review_event_id(
                                    edge.properties,
                                    event_id,
                                ),
                            },
                            "updated_at": utc_now(),
                        }
                    )
                )

    def memory_store_versions(self, user_id: str) -> dict[str, Any]:
        return self.memory_store_version_catalog.snapshot(user_id)

    def reconcile_traceable_edges(
        self,
        user_id: str,
        *,
        mode: str = "dry-run",
        relation_ids: list[str] | None = None,
        store_version_id: str | None = None,
    ) -> dict[str, Any]:
        """Audit or explicitly apply legacy graph projections for one store.

        Maintenance is deliberately outside normal startup and request
        handling.  Callers must name the selected memory-store version so a
        repair can never silently run against a different isolated database.
        """

        selected_version = str(store_version_id or "").strip()
        if not selected_version:
            raise ValueError("维护命令必须明确指定记忆库版本")
        current_version = str(getattr(self.repository, "store_version_id", "") or "").strip()
        if selected_version != current_version:
            raise ValueError(
                f"维护命令只能处理当前选择的记忆库版本: {selected_version} != {current_version}"
            )
        from .traceability_maintenance import reconcile_traceable_edges

        return reconcile_traceable_edges(
            self.repository,
            user_id,
            mode=mode,
            relation_ids=relation_ids,
            store_version_id=selected_version,
            participant_edges_for_event=self.identity_workflow._recompute_participant_edges_for_event,
        )

    def backfill_traceable_edges(
        self,
        user_id: str,
        *,
        store_version_id: str | None = None,
    ) -> dict[str, Any]:
        """Compatibility alias for the explicit reconciliation command."""

        return self.reconcile_traceable_edges(
            user_id,
            mode="apply",
            store_version_id=store_version_id,
        )

    def create_memory_store_version(self, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100, label="用户")
        created = self.memory_store_version_catalog.create_version(
            payload.get("name"),
            user_id=user_id,
        )
        return self.memory_store_versions(user_id) | {
            "version": created["version"],
            "message": "新的记忆库版本已创建，当前版本未切换",
        }

    def switch_memory_store_version(self, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100, label="用户")
        version_id = _required_text(payload, "version_id", 80, label="记忆库版本")
        return self.memory_store_version_catalog.switch_version(
            version_id,
            user_id=user_id,
        ) | {"message": "记忆库版本已切换"}

    def simulation_rules(self) -> dict[str, Any]:
        return self.simulation_workflow.rules()

    def simulation_preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.simulation_workflow.preview(payload)

    def simulation_chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.simulation_workflow.chat(payload)

    def graph(
        self,
        user_id: str,
        *,
        include_source_archives: bool = False,
        layers: list[str] | tuple[str, ...] | set[str] | None = None,
        review_states: list[str] | tuple[str, ...] | set[str] | None = None,
    ) -> dict[str, Any]:
        return self.graph_workflow.graph(
            user_id,
            include_source_archives=include_source_archives,
            layers=layers,
            review_states=review_states,
        )

    def graph_expand(
        self,
        node_id: str,
        user_id: str,
        *,
        include_source_archives: bool = True,
        include_history: bool = True,
    ) -> dict[str, Any]:
        return self.graph_workflow.expand(
            user_id,
            node_id,
            include_source_archives=include_source_archives,
            include_history=include_history,
        )

    def _mark_identity_postprocess_failed(self, event: EventMemory) -> EventMemory:
        reasons = list(dict.fromkeys([*event.review_reasons, "identity_postprocess_failed"]))
        # Failure handling runs after a worker attempt.  Re-read and compare
        # the event snapshot so a concurrent revision cannot be overwritten by
        # this stale error marker.  SQLite performs the final compare-and-save
        # atomically in the same transaction.
        current = self.repository.get_memory(event.id)
        if not isinstance(current, EventMemory) or current.user_id != event.user_id:
            return event
        marked = current.model_copy(update={"review_reasons": reasons, "updated_at": utc_now()})
        saved, _ = self.repository.save_identity_event_input(
            marked,
            expected_updated_at=event.updated_at,
            expected_identity_event_version=current_identity_event_version(event),
        )
        return saved

    def save_event(self, payload: dict[str, Any]) -> EventMemory:
        user_id = _required_text(payload, "user_id", 100, label="用户")
        content = _required_text(payload, "content", 12000, label="事件内容")
        title = str(payload.get("title", "")).strip()[:120] or None
        sensitivity = SensitivityLevel(payload.get("sensitivity", "normal"))
        draft = EventMemory(
            user_id=user_id,
            title=title,
            summary=content,
            fact=EventFact(
                who=_string_list(payload.get("who"))[:20],
                what=content,
            ),
            source=SourceType.MANUAL,
            sensitivity=sensitivity,
            origin=MemoryOrigin.EXPLICIT_USER,
            verification_status=VerificationStatus.USER_CONFIRMED,
        )
        write = self.source_archive_workflow.save(
            prepare_identity_event(draft, payload.get("person_mentions")),
            memory_change={
                "user_id": user_id,
                "command_id": str(
                    payload.get("command_id")
                    or payload.get("idempotency_key")
                    or f"manual-event-create:{draft.id}"
                ),
                "source_memory_id": draft.id,
                "source_revision": entity_revision(draft),
                "change_kind": "event",
                "reason": "manual_event_created",
                "affected": [
                    {
                        "kind": "event",
                        "entity_ids": [draft.id],
                        "action": "created",
                    }
                ],
                "created_at": draft.updated_at.isoformat(),
            },
        )
        event = write.node
        if not write.created:
            return event
        try:
            self.process_event_person_mentions(
                event,
                payload.get("person_mentions"),
                source="manual_event",
            )
            refreshed = self.repository.get_memory(event.id)
            if isinstance(refreshed, EventMemory):
                event = refreshed
        except Exception:
            # A malformed identity payload must never make a manually saved
            # event disappear.  The event remains available for a retry.
            traceback.print_exc()
            event = self._mark_identity_postprocess_failed(event)
        return event

    def import_source(self, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        filename = _required_text(payload, "filename", 255, label="文件名")
        format_name = _required_text(payload, "format", 20, label="文件格式").lower()
        # Local diary imports are split into Markdown sections below. The
        # request limit belongs to the HTTP layer; this limit only prevents an
        # accidentally unbounded import while allowing multi-year diaries.
        content = _required_text(payload, "content", 10_000_000, label="导入内容")
        sensitivity = SensitivityLevel(payload.get("sensitivity", "normal"))
        if format_name not in {"md", "txt", "json"}:
            raise ValueError("仅支持 md、txt、json")

        uploaded_file = payload.get("uploaded_file") is True
        if format_name == "md" or (uploaded_file and format_name == "txt"):
            writes = self._import_markdown_events(
                user_id=user_id,
                filename=filename,
                content=content,
                sensitivity=sensitivity,
                uploaded_file=uploaded_file,
            )
        elif format_name == "txt":
            writes = [
                self._save_imported_event(
                    user_id=user_id,
                    title=_file_stem(filename),
                    content=content,
                    sensitivity=sensitivity,
                    raw_ref=f"{filename}#chunk-1",
                )
            ]
        else:
            writes = self._import_json_events(
                user_id=user_id,
                filename=filename,
                content=content,
                sensitivity=sensitivity,
            )

        imported = [write.node for write in writes if write.created]
        duplicate_count = sum(not write.created for write in writes)
        review_required_count = sum(not _is_reviewed_source_chunk(item) for item in imported)
        extracted_ids = self.source_archive_workflow.extracted_ids(user_id)
        # The browser only needs a preview and the first archive id to refresh
        # the page. Returning thousands of full archive objects makes a large
        # diary look like a network failure while the database write is still
        # valid. Keep the response bounded and report the full import count.
        event_preview_limit = 100
        event_payloads = [
            source_archive_payload(item, extracted_ids=extracted_ids)
            for item in imported[:event_preview_limit]
        ]
        return {
            "imported_count": len(imported),
            "duplicate_count": duplicate_count,
            "ready_count": len(imported) - review_required_count,
            "review_required_count": review_required_count,
            "events": event_payloads,
            "source_ids": [item.id for item in imported],
            "events_truncated": len(imported) > event_preview_limit,
            "message": (
                f"已导入 {len(imported)} 条记录；发现 {duplicate_count} 条重复档案，已保留最早记录；"
                f"{review_required_count} 条需要校对"
                if review_required_count
                else f"已导入 {len(imported)} 条记录；发现 {duplicate_count} 条重复档案，已保留最早记录；可直接提取"
            ),
        }

    def confirm_insight(self, insight_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        raw_action = str(payload.get("action") or "").strip().lower()
        if raw_action:
            action = InsightReviewAction(raw_action)
            decision = InsightDecision.YES if action in {
                InsightReviewAction.CONFIRM,
                InsightReviewAction.CORRECT,
            } else InsightDecision.NO
        else:
            decision = InsightDecision(payload.get("decision"))
            action = (
                InsightReviewAction.CONFIRM
                if decision == InsightDecision.YES
                else InsightReviewAction.REJECT
            )
        if action in {
            InsightReviewAction.RESTORE_TO_PENDING,
            InsightReviewAction.DEFER,
        }:
            _require_scoped_review_command(
                payload,
                store_id=str(self.repository.store_version_id),
                action_label=(
                    "恢复"
                    if action == InsightReviewAction.RESTORE_TO_PENDING
                    else "稍后处理"
                ),
            )
        has_explicit_rejection = action != InsightReviewAction.RESTORE_TO_PENDING or any(
            review.action == InsightReviewAction.REJECT
            for review in self.repository.list_insight_reviews(
                user_id,
                insight_id=insight_id,
            )
        )
        feedback = str(payload.get("feedback_text", payload.get("feedback", ""))).strip()[:4000]
        edited_claim = str(payload.get("edited_claim") or "").strip()[:4000]
        chain_edit = None
        if "emotion_chain" in payload:
            if action != InsightReviewAction.CORRECT or not isinstance(payload["emotion_chain"], dict):
                raise ApiValidationError("情绪行为链修正内容无效", field="emotion_chain")
            chain_edit = {
                key: str(payload["emotion_chain"].get(key) or "").strip() or None
                for key in ("trigger", "emotion", "thought", "behavior", "outcome")
            }
            if not any(chain_edit.values()) or any(len(value or "") > 500 for value in chain_edit.values()):
                raise ApiValidationError("情绪行为链每项最多 500 字，至少填写一项", field="emotion_chain")
        pattern_edit = None
        if "pattern_edit" in payload:
            raw_pattern_edit = payload["pattern_edit"]
            if action != InsightReviewAction.CORRECT or not isinstance(raw_pattern_edit, dict):
                raise ApiValidationError("长期模式修正内容无效", field="pattern_edit")
            name = raw_pattern_edit.get("pattern_name")
            raw_chain = raw_pattern_edit.get("emotion_behavior_chain")
            keys = ("trigger", "thought", "emotion", "behavior", "outcome")
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120 or not isinstance(raw_chain, dict) or set(raw_chain) != set(keys):
                raise ApiValidationError("请填写模式名称和五段反应链", field="pattern_edit")
            chain_values = {key: str(raw_chain[key]).strip() for key in keys if isinstance(raw_chain[key], str)}
            if len(chain_values) != len(keys) or not any(chain_values.values()) or any(len(value) > 500 for value in chain_values.values()):
                raise ApiValidationError("五段反应链每项最多 500 字，至少填写一项", field="pattern_edit")
            pattern_edit = {"pattern_name": name.strip(), "emotion_behavior_chain": chain_values}
        normalized_content = {
            "user_id": user_id,
            "insight_id": insight_id,
            "action": action.value,
            "feedback_text": feedback,
            "edited_claim": edited_claim,
            "user_explicit_repeated_pattern": bool(
                payload.get("user_explicit_repeated_pattern")
            ),
            "resource_action": str(payload.get("resource_action") or "").strip().lower(),
            "resource_id": str(payload.get("resource_id") or "").strip(),
            "resource_name": str(
                payload.get("resource_name") or payload.get("name") or ""
            ).strip(),
            "resource_type": str(
                payload.get("resource_type") or payload.get("type") or ""
            ).strip().lower(),
            "source_event_id": str(payload.get("source_event_id") or "").strip(),
            "evidence_text": str(payload.get("evidence_text") or "").strip(),
            "effect_decision": str(payload.get("effect_decision") or "").strip().lower(),
            "effect_context": payload.get("effect_context"),
            "effect_evidence_text": str(payload.get("effect_evidence_text") or "").strip(),
            "source_memory_ids": payload.get("source_memory_ids"),
            "evidence_event_ids": payload.get("evidence_event_ids"),
            "resource_fields": {
                field: payload.get(field)
                for field in RESOURCE_EDITABLE_FIELDS
                if field in payload
            },
            "expected_updated_at": str(payload.get("expected_updated_at") or "").strip(),
        }
        if chain_edit is not None:
            normalized_content["emotion_chain"] = chain_edit
        if pattern_edit is not None:
            normalized_content["pattern_edit"] = pattern_edit
        port_evidence_token = str(payload.get("port_evidence_token") or "").strip()
        if payload.get("resource_group_token"):
            normalized_content["resource_group_token"] = str(payload["resource_group_token"])
        if port_evidence_token:
            normalized_content["port_evidence_token"] = port_evidence_token
        effect_fingerprint_discriminator = resource_effect_fingerprint_discriminator(
            payload
        )
        if effect_fingerprint_discriminator is not None:
            normalized_content["effect_review_intent"] = effect_fingerprint_discriminator
        canonical_content = canonical_review_content(normalized_content)
        payload_fingerprint = hashlib.sha256(canonical_content.encode("utf-8")).hexdigest()
        idempotency_key = str(payload.get("idempotency_key") or "").strip()
        if idempotency_key:
            if len(idempotency_key) > 200:
                raise ApiValidationError("幂等键不能超过 200 个字符", field="idempotency_key")
        else:
            idempotency_key = f"insight-review:{payload_fingerprint}"

        def operation(repository: Any, current: DialogueInsight) -> tuple[dict[str, Any], DialogueInsight]:
            if current.user_id != user_id:
                raise DomainNotFoundError("洞察不存在")
            resource_group = None
            if managed_candidate(current) and action == InsightReviewAction.RESTORE_TO_PENDING:
                leader_id = current.metadata.get("resource_review_group_id", current.id)
                leader = repository.get_memory(leader_id)
                if not isinstance(leader, DialogueInsight) or leader.user_id != user_id:
                    raise DomainStateConflict("资源审核组不存在，请刷新后重试")
                members = [repository.get_memory(mid) for mid in leader.metadata.get("resource_group_members", [leader.id])]
                members = [member for member in members if isinstance(member, DialogueInsight)
                           and member.user_id == user_id and managed_candidate(member)
                           and member.status == DialogueInsightStatus.DISCARDED
                           and member.verification_status == VerificationStatus.REJECTED
                           and member.metadata.get("resource_review_group_id", member.id) == leader_id]
                resource_group = current.model_copy(update={"metadata": {
                    **current.metadata, "resource_group_members": [member.id for member in members],
                }})
            if managed_candidate(current) and action in {
                InsightReviewAction.CONFIRM, InsightReviewAction.CORRECT,
                InsightReviewAction.REJECT, InsightReviewAction.DEFER,
            }:
                resource_group = next((item for item in project_resource_queue(repository, user_id) if item.id == current.id), None)
                if resource_group is None or payload.get("resource_group_token") != resource_group.metadata.get("resource_group_token"):
                    raise DomainRevisionConflict("资源候选证据已变化，请刷新后重新核对")
            if payload.get("expected_updated_at") and not _timestamps_represent_same_instant(
                payload["expected_updated_at"],
                current.updated_at,
            ):
                raise DomainRevisionConflict("审核冲突：候选版本已改变，请刷新后重试")
            if action in {
                InsightReviewAction.CONFIRM,
                InsightReviewAction.CORRECT,
                InsightReviewAction.REJECT,
                InsightReviewAction.DEFER,
            } and current.status not in {
                DialogueInsightStatus.PENDING,
                DialogueInsightStatus.EDITING,
            } and not (
                action == InsightReviewAction.CORRECT
                and current.status == DialogueInsightStatus.ACCEPTED
                and current.payload_kind in {
                    InsightPayloadKind.MEANING,
                    InsightPayloadKind.EMOTION_CHAIN,
                }
            ):
                raise DomainStateConflict("审核冲突：这条洞察已经处理，不能重复审核")
            if action == InsightReviewAction.RETIRE and current.status == DialogueInsightStatus.RETIRED:
                raise DomainStateConflict("这条洞察已经停用，不能重复审核")
            if action == InsightReviewAction.REOPEN and current.status in {
                DialogueInsightStatus.PENDING,
                DialogueInsightStatus.EDITING,
            }:
                raise DomainStateConflict("这条洞察尚未处理，不能重新打开")
            if action == InsightReviewAction.RESTORE_TO_PENDING and not (
                current.status == DialogueInsightStatus.DISCARDED
                and current.verification_status == VerificationStatus.REJECTED
            ):
                raise DomainStateConflict("只有被用户明确拒绝的洞察可以恢复到待判断")
            if action == InsightReviewAction.RESTORE_TO_PENDING and (
                not has_explicit_rejection
                or current.payload_kind not in RESTORABLE_INSIGHT_REVIEW_TYPES
            ):
                raise DomainStateConflict(
                    "只有支持的候选类型且存在明确拒绝记录时才能恢复到待判断"
                )
            if action == InsightReviewAction.DEFER:
                return {
                    "insight": _serialize(current),
                    "confirmation": None,
                    "promoted": {},
                    "outcome": "deferred",
                }, current

            is_pattern_candidate = current.payload_kind in {
                InsightPayloadKind.PATTERN,
                InsightPayloadKind.EDGE,
            }
            if action in {InsightReviewAction.CONFIRM, InsightReviewAction.CORRECT}:
                if current.payload_kind == InsightPayloadKind.USER_PROFILE_FIELD:
                    validate_profile_candidate_evidence_versions(current, repository)
                source_events = [
                    repository.get_memory(event_id) for event_id in (resource_group or current).source_event_ids
                ]
                supports_unreviewed_event = current.payload_kind in {
                    InsightPayloadKind.MEANING,
                    InsightPayloadKind.EMOTION_CHAIN,
                }
                source_event_is_eligible = (
                    _is_reviewable_insight_event
                    if supports_unreviewed_event
                    else _is_active_event_id
                )
                if any(
                    not source_event_is_eligible(
                        event,
                        user_id,
                        repository=repository,
                    )
                    for event in source_events
                ):
                    message = (
                        "洞察所依赖的事件已停用、失效或不可用于本次审核"
                        if supports_unreviewed_event
                        else "洞察所依赖的事件尚未确认或已停用，不能确认"
                    )
                    raise DomainStateConflict(message)
                if current.payload_kind not in {
                    InsightPayloadKind.MEANING,
                    InsightPayloadKind.EMOTION_CHAIN,
                    InsightPayloadKind.RESOURCE,
                    InsightPayloadKind.ANSWER,
                } and stale_insight_event_ids(current, source_events):
                    raise DomainStateConflict("洞察所依赖的事件已修订，请重新生成候选")

            working = resource_group or current
            if pattern_edit is not None:
                if current.payload_kind != InsightPayloadKind.PATTERN:
                    raise DomainStateConflict("这条内容不是长期模式候选")
                chain = pattern_edit["emotion_behavior_chain"]
                structure = dict(current.metadata.get("pattern_structure") or {})
                for target, source in (
                    ("trigger_signature", "trigger"),
                    ("self_relevant_appraisal", "thought"),
                    ("emotion_body_response", "emotion"),
                    ("coping_behavior", "behavior"),
                    ("outcome_or_aftereffect", "outcome"),
                ):
                    structure[target] = chain[source] or None
                working = current.model_copy(update={"metadata": {
                    **current.metadata,
                    "display_title": pattern_edit["pattern_name"],
                    "pattern_structure": structure,
                }})
            if chain_edit is not None:
                if current.payload_kind != InsightPayloadKind.EMOTION_CHAIN:
                    raise DomainStateConflict("这条内容不是情绪行为链")
                chain_metadata = {
                    **current.metadata,
                    "emotion_chain": chain_edit,
                }
                working = current.model_copy(update={"metadata": chain_metadata})
            if (
                current.payload_kind == InsightPayloadKind.USER_PROFILE_FIELD
                and "source_memory_ids" in payload
            ):
                source_ids = validate_profile_sources(
                    payload.get("source_memory_ids"),
                    user_id,
                    repository.get_memory,
                    repository,
                )
                profile_metadata = {
                    **current.metadata,
                    "source_memory_ids": source_ids,
                }
                if "evidence_event_ids" in payload:
                    profile_metadata["evidence_event_ids"] = payload.get(
                        "evidence_event_ids"
                    )
                working = current.model_copy(
                    update={"metadata": profile_metadata}
                )
            if (
                action in {InsightReviewAction.CONFIRM, InsightReviewAction.CORRECT}
                and bool(payload.get("user_explicit_repeated_pattern"))
            ):
                working = self._apply_user_explicit_pattern_gate(
                    working, repository=repository
                )
            promoted: dict[str, Any] = {}
            if action in {
                InsightReviewAction.CONFIRM,
                InsightReviewAction.CORRECT,
                InsightReviewAction.REJECT,
                InsightReviewAction.RETIRE,
            }:
                promoted = self._promote_confirmed_insight(
                    working,
                    decision,
                    edited_claim or feedback,
                    payload=payload,
                    repository=repository,
                    review_action=action,
                )
                if action == InsightReviewAction.RETIRE:
                    promoted["retired_targets"] = self._retire_promoted_targets(
                        working, repository=repository
                    )
            elif action in {
                InsightReviewAction.REOPEN,
                InsightReviewAction.RESTORE_TO_PENDING,
            } and is_pattern_candidate:
                reopened_edges = self._promote_pattern_edges(
                    working,
                    InsightDecision.NO,
                    repository=repository,
                    review_action=action,
                )
                promoted = {"edges": [_serialize(edge) for edge in reopened_edges]}

            status_by_action = {
                InsightReviewAction.CONFIRM: DialogueInsightStatus.PROMOTED,
                InsightReviewAction.CORRECT: DialogueInsightStatus.PROMOTED,
                InsightReviewAction.REJECT: DialogueInsightStatus.DISCARDED,
                InsightReviewAction.RETIRE: DialogueInsightStatus.RETIRED,
                InsightReviewAction.REOPEN: DialogueInsightStatus.PENDING,
                InsightReviewAction.RESTORE_TO_PENDING: DialogueInsightStatus.PENDING,
            }
            verification_by_action = {
                InsightReviewAction.CONFIRM: VerificationStatus.USER_CONFIRMED,
                InsightReviewAction.CORRECT: VerificationStatus.USER_CORRECTED,
                InsightReviewAction.REJECT: VerificationStatus.REJECTED,
                InsightReviewAction.RETIRE: VerificationStatus.UNREVIEWED,
                InsightReviewAction.REOPEN: VerificationStatus.UNREVIEWED,
                InsightReviewAction.RESTORE_TO_PENDING: VerificationStatus.UNREVIEWED,
            }
            outcome = "applied"
            metadata = dict(working.metadata)
            if action == InsightReviewAction.CORRECT and (edited_claim or feedback):
                metadata["corrected_content"] = edited_claim or feedback
            if action in {InsightReviewAction.CONFIRM, InsightReviewAction.CORRECT}:
                if (
                    working.payload_kind == InsightPayloadKind.RESOURCE
                    and promoted.get("resource_incomplete")
                ):
                    metadata.update(promoted.get("resource_draft_metadata") or {})
                    metadata["promotion_outcome"] = "draft_incomplete"
                    metadata["missing_fields"] = promoted.get("missing_fields") or []
                    status_by_action[action] = DialogueInsightStatus.EDITING
                    verification_by_action[action] = VerificationStatus.UNREVIEWED
                    outcome = "needs_input"
                elif working.payload_kind == InsightPayloadKind.RESOURCE:
                    if "effect_review_requested" in promoted:
                        metadata["effect_review_requested"] = bool(
                            promoted["effect_review_requested"]
                        )
                    target_written = bool(promoted.get("resource"))
                    metadata["promotion_outcome"] = (
                        "target_written" if target_written else "waiting_for_evidence"
                    )
                    if not target_written:
                        status_by_action[action] = DialogueInsightStatus.ACCEPTED
                        outcome = "accepted"
                else:
                    # A confirmed pattern candidate may still only have its
                    # relationship edges written.  Those edges are evidence for
                    # a future target, not the target itself; report
                    # ``target_written`` only after a PatternBeliefMemory exists.
                    if working.payload_kind in {
                        InsightPayloadKind.PATTERN,
                        InsightPayloadKind.EDGE,
                    }:
                        pattern_target = promoted.get("pattern")
                        target_written = isinstance(pattern_target, dict) and bool(
                            pattern_target.get("id")
                        )
                    else:
                        target_written = (
                            _promotion_outcome_for(promoted) == "target_written"
                        )
                    metadata["promotion_outcome"] = (
                        "target_written"
                        if target_written
                        else "waiting_for_evidence"
                    )
                    if not target_written:
                        status_by_action[action] = DialogueInsightStatus.ACCEPTED
                        outcome = "accepted"
            updated = working.model_copy(
                update={
                    "status": status_by_action[action],
                    "verification_status": verification_by_action[action],
                    "user_feedback": (
                        working.user_feedback
                        if action == InsightReviewAction.RESTORE_TO_PENDING
                        else feedback or None
                    ),
                    "content": (
                        edited_claim or feedback
                        if action == InsightReviewAction.CORRECT
                        and (edited_claim or feedback)
                        else working.content
                    ),
                    "metadata": metadata,
                    "updated_at": utc_now(),
                }
            )
            repository.save_memory(updated)

            # The outer review transaction atomically applies the decision to
            # every contributing candidate. A failed/partial form stays open.
            if resource_group and outcome == "applied":
                metadata["resource_review_group_id"] = current.id
                updated = updated.model_copy(update={"metadata": metadata})
                repository.save_memory(updated)
                for member_id in resource_group.metadata["resource_group_members"]:
                    if member_id == current.id:
                        continue
                    member = repository.get_memory(member_id)
                    member_updated = member.model_copy(update={
                        "status": updated.status,
                        "verification_status": updated.verification_status,
                        "updated_at": updated.updated_at,
                        "metadata": {**member.metadata, "resource_review_group_id": current.id},
                    })
                    repository.save_memory(member_updated)
                    repository.save_insight_review(InsightReviewRecord(
                        insight_id=member.id, user_id=user_id, action=action,
                        idempotency_key="resource-member:" + hashlib.sha256(
                            f"{idempotency_key}:{member.id}".encode()
                        ).hexdigest(),
                        payload_fingerprint=payload_fingerprint, feedback_text=feedback,
                        insight_snapshot=member.model_dump(mode="json"),
                        result_snapshot={"insight": _serialize(member_updated), "outcome": outcome,
                                         "resource_review_group_id": current.id},
                    ))

            confirmation = None
            if action in {
                InsightReviewAction.CONFIRM,
                InsightReviewAction.CORRECT,
                InsightReviewAction.REJECT,
            }:
                confirmation = repository.save_insight_confirmation(
                    InsightConfirmation(
                        id=str(uuid4()),
                        insight_id=current.id,
                        user_id=user_id,
                        decision=decision,
                        feedback_text=feedback,
                        insight_snapshot=current.model_dump(mode="json"),
                        created_at=utc_now(),
                    )
                )
            if is_pattern_candidate and action in {
                InsightReviewAction.CONFIRM,
                InsightReviewAction.CORRECT,
                InsightReviewAction.REJECT,
            }:
                for review in self._pattern_candidate_review_rows(
                    working,
                    repository=repository,
                    action=(
                        PatternCandidateReviewAction.CONFIRMED
                        if action in {InsightReviewAction.CONFIRM, InsightReviewAction.CORRECT}
                        else PatternCandidateReviewAction.REJECTED
                    ),
                    reason=feedback
                    or (
                        "user_confirmed"
                        if action in {InsightReviewAction.CONFIRM, InsightReviewAction.CORRECT}
                        else "user_rejected"
                    ),
                ):
                    repository.save_pattern_candidate_review(review)
            result = {
                "insight": _serialize(updated),
                "confirmation": _serialize_confirmation(confirmation) if confirmation else None,
                "promoted": promoted,
                "outcome": outcome,
            }
            if normalized_content.get("port_evidence_token"):
                from .memory_port.evidence import accept_review_snapshot

                accept_review_snapshot(
                    repository, current, result,
                    normalized_content["port_evidence_token"], idempotency_key,
                )
            return result, updated

        result, review_record, replayed = self.repository.apply_insight_review_transaction(
            insight_id=insight_id,
            user_id=user_id,
            action=action,
            idempotency_key=idempotency_key,
            payload_fingerprint=payload_fingerprint,
            feedback_text=feedback,
            operation=operation,
        )
        result = dict(result)
        is_resource_review = (
            isinstance(result.get("insight"), dict)
            and result["insight"].get("payload_kind") == InsightPayloadKind.RESOURCE.value
        )
        if replayed and is_resource_review:
            result["outcome"] = "replayed"
            result["replayed"] = True
        elif not replayed:
            result.setdefault("outcome", "applied")
        if action == InsightReviewAction.DEFER:
            current = self.repository.get_memory(insight_id)
            if not isinstance(current, DialogueInsight):
                raise DomainNotFoundError("洞察不存在")
            stage = insight_review_stage(current)
            queue = self.review_queue(user_id, stage=stage, limit=1)
            result["queue_receipt"] = {
                "store_id": queue["store_id"],
                "stage": stage,
                "generation": queue["generation"],
                "total": queue["total"],
            }
            result["message"] = "已移到当前审核队列末尾"
        result["review"] = _serialize_review_record(review_record)
        return result

    def _pattern_candidate_review_rows(
        self,
        insight: DialogueInsight,
        *,
        repository: Any,
        action: PatternCandidateReviewAction,
        reason: str,
    ) -> list[PatternCandidateReview]:
        """Build immutable pair-level audit rows from the candidate projection."""

        specs: dict[str, dict[str, Any]] = {}
        for edge in repository.list_edges(insight.user_id, include_rejected=True):
            if edge.edge_type != EdgeType.SAME_PATTERN or edge.properties.get("created_from") != insight.id:
                continue
            properties = edge.properties
            pair_fingerprints: list[str] = []
            raw_pair_evidence = properties.get("pair_evidence")
            if isinstance(raw_pair_evidence, list):
                pair_fingerprints.extend(
                    str(item.get("pair_fingerprint") or "").strip()
                    for item in raw_pair_evidence
                    if isinstance(item, dict) and str(item.get("pair_fingerprint") or "").strip()
                )
            direct_pair = str(properties.get("pair_fingerprint") or "").strip()
            if direct_pair:
                pair_fingerprints.append(direct_pair)
            if not pair_fingerprints:
                pair_fingerprints.append(":".join(sorted((edge.id, insight.id))))
            raw_versions = properties.get("event_versions")
            event_versions = (
                {str(key): str(value) for key, value in raw_versions.items()}
                if isinstance(raw_versions, dict)
                else {}
            )
            cluster = str(properties.get("cluster_fingerprint") or "").strip() or None
            analysis = str(properties.get("analysis_version") or PATTERN_ANALYSIS_VERSION).strip()
            for pair_fingerprint in pair_fingerprints:
                specs[pair_fingerprint] = {
                    "event_versions": event_versions,
                    "analysis_version": analysis or PATTERN_ANALYSIS_VERSION,
                    "cluster_fingerprint": cluster,
                }

        if not specs:
            raw_versions = insight.metadata.get("event_versions")
            event_versions = (
                {str(key): str(value) for key, value in raw_versions.items()}
                if isinstance(raw_versions, dict)
                else {}
            )
            cluster = str(insight.metadata.get("cluster_fingerprint") or "").strip() or None
            analysis = str(insight.metadata.get("analysis_version") or PATTERN_ANALYSIS_VERSION).strip()
            raw_pair_evidence = insight.metadata.get("pair_evidence")
            if isinstance(raw_pair_evidence, list):
                for item in raw_pair_evidence:
                    if not isinstance(item, dict):
                        continue
                    pair = str(item.get("pair_fingerprint") or "").strip()
                    if pair:
                        specs[pair] = {
                            "event_versions": event_versions,
                            "analysis_version": analysis or PATTERN_ANALYSIS_VERSION,
                            "cluster_fingerprint": cluster,
                        }
        return [
            PatternCandidateReview(
                user_id=insight.user_id,
                insight_id=insight.id,
                action=action,
                event_versions=spec["event_versions"],
                analysis_version=spec["analysis_version"],
                pair_fingerprint=pair_fingerprint,
                cluster_fingerprint=spec["cluster_fingerprint"],
                reconsideration_reason=reason or None,
            )
            for pair_fingerprint, spec in specs.items()
        ]

    def _retire_promoted_targets(
        self,
        insight: DialogueInsight,
        *,
        repository: Any,
    ) -> dict[str, list[dict[str, Any]]]:
        """Retire target projections that were created by a candidate."""

        # A confirmed event insight is independent of event meaning and chains.
        retired_patterns: list[PatternBeliefMemory] = []
        if insight.payload_kind in {InsightPayloadKind.PATTERN, InsightPayloadKind.EDGE}:
            for node in repository.list_memories(insight.user_id, MemoryType.PATTERN_BELIEF):
                if not isinstance(node, PatternBeliefMemory) or node.source_insight_id != insight.id:
                    continue
                retired = node.model_copy(
                    update={"status": PatternStatus.RETIRED, "updated_at": utc_now()}
                )
                event_ids = list(dict.fromkeys(node.evidence_event_ids))
                events = [
                    repository.get_memory(event_id)
                    for event_id in event_ids
                ]
                valid_events = [
                    event
                    for event in events
                    if isinstance(event, EventMemory) and event.user_id == insight.user_id
                ]
                retired_edges = _pattern_projection_edges(
                    retired,
                    valid_events,
                    status=EdgeStatus.RETIRED,
                    source_insight_id=insight.id,
                    evidence_review_status=retired.evidence_review_status,
                    evidence_review_reason=retired.evidence_review_reason or "",
                    evidence_review_event_ids=retired.evidence_review_event_ids,
                    retired_reason="insight_retired",
                )
                existing_edges = repository.list_edges(insight.user_id, include_rejected=True)
                retired_natural_keys = {
                    (edge.source_id, edge.target_id, edge.edge_type)
                    for edge in retired_edges
                }
                for edge in existing_edges:
                    if edge.edge_type not in {
                        EdgeType.PATTERN_INSTANCE,
                        EdgeType.PATTERN_EVIDENCE,
                    }:
                        continue
                    if node.id not in {edge.source_id, edge.target_id}:
                        continue
                    if (edge.source_id, edge.target_id, edge.edge_type) in retired_natural_keys:
                        continue
                    retired_edges.append(
                        edge.model_copy(
                            update={
                                "status": EdgeStatus.RETIRED,
                                "properties": {
                                    **edge.properties,
                                    "retired_reason": "insight_retired",
                                },
                                "updated_at": utc_now(),
                            }
                        )
                    )
                # Retiring a promoted pattern is another node-plus-dual-edge
                # invariant.  Keep the lifecycle transition and all physical
                # projections in one transaction.
                repository.save_memory_edge_transaction(
                    memories=[retired],
                    edges=retired_edges,
                )
                self._retire_pattern_resource_relations(
                    insight.user_id,
                    retired.id,
                    repository=repository,
                    reason="pattern_retired",
                )
                retired_patterns.append(retired)

        retired_profiles: list[UserDynamicsProfile] = []
        if insight.payload_kind == InsightPayloadKind.USER_PROFILE_FIELD:
            for profile in repository.list_memories(
                insight.user_id, MemoryType.USER_DYNAMICS_PROFILE
            ):
                if not isinstance(profile, UserDynamicsProfile):
                    continue
                changed = False
                section_updates: dict[str, list[ProfileClaim]] = {}
                for section in ProfileSection:
                    claims = list(getattr(profile, section.value))
                    updated_claims: list[ProfileClaim] = []
                    for claim in claims:
                        if insight.id not in claim.source_insight_ids:
                            updated_claims.append(claim)
                            continue
                        changed = True
                        remaining_sources = [
                            source_id
                            for source_id in claim.source_insight_ids
                            if source_id != insight.id
                        ]
                        updated_claims.append(
                            claim.model_copy(
                                update=(
                                    {
                                        "source_insight_ids": remaining_sources,
                                        "updated_at": utc_now(),
                                    }
                                    if remaining_sources
                                    else {
                                        "status": ProfileClaimStatus.RETIRED,
                                        "verification_status": VerificationStatus.UNREVIEWED,
                                        "updated_at": utc_now(),
                                    }
                                )
                            )
                        )
                    section_updates[section.value] = updated_claims
                if not changed:
                    continue
                retired_profile = profile.model_copy(
                    update={**section_updates, "updated_at": utc_now()}
                )
                # SQLite's profile-source hook updates both PROFILE_EVIDENCE
                # and DERIVED_FROM aggregates from the saved claim snapshot.
                # Keep this lifecycle transition in one seam so a second,
                # hand-written edge projection cannot resurrect stale status
                # or discard the append-only relation history.
                saved_retired_profile = repository.save_memory(retired_profile)
                retired_profiles.append(saved_retired_profile)
        return {
            "events": [],
            "patterns": [_serialize(item) for item in retired_patterns],
            "profiles": [_serialize(item) for item in retired_profiles],
        }

    def _retire_pattern_resource_relations(
        self,
        user_id: str,
        endpoint_id: str,
        *,
        repository: Any | None = None,
        reason: str = "endpoint_retired",
    ) -> list[Edge]:
        """Retire relation edges when a pattern endpoint is retired.

        The transaction-bound ``PromotionRepository`` exposes the authorized
        relation seam.  If a caller is operating on the plain SQLite store,
        read-time projection still reports endpoint retirement; no new public
        edge-write path is opened here.
        """

        repository = repository or self.repository
        save_relation = getattr(repository, "save_pattern_resource_edge", None)
        if not callable(save_relation):
            return []
        retired_edges: list[Edge] = []
        for edge in repository.list_edges(user_id, include_rejected=True):
            if edge.edge_type != EdgeType.PATTERN_RESOURCE or endpoint_id not in {
                edge.source_id,
                edge.target_id,
            }:
                continue
            properties = dict(edge.properties)
            raw_items = properties.get("evidence_items")
            items = []
            if isinstance(raw_items, list):
                for item in raw_items:
                    if not isinstance(item, dict):
                        items.append(item)
                        continue
                    items.append(
                        {
                            **item,
                            "status": "retired",
                            "retired_reason": reason,
                        }
                    )
            properties.update(
                {
                    "retired_reason": reason,
                    "user_confirmed": False,
                    "evidence_review_status": "current",
                }
            )
            if isinstance(raw_items, list):
                properties["evidence_items"] = items
            retired = edge.model_copy(
                update={
                    "status": EdgeStatus.RETIRED,
                    "properties": properties,
                    "updated_at": utc_now(),
                }
            )
            retired_edges.append(save_relation(retired))
        return retired_edges

    def _apply_user_explicit_pattern_gate(
        self,
        insight: DialogueInsight,
        *,
        repository: Any | None = None,
    ) -> DialogueInsight:
        repository = repository or self.repository
        if insight.payload_kind not in {InsightPayloadKind.EDGE, InsightPayloadKind.PATTERN}:
            return insight
        positive_count = int(insight.metadata.get("positive_evidence_count") or 0)
        counter_count = int(insight.metadata.get("counterevidence_count") or 0)
        counter_ratio = _optional_float(insight.metadata.get("counterevidence_ratio")) or 0.0
        if positive_count < 2 or counter_count >= positive_count or counter_ratio >= 0.8:
            return insight
        metadata = {
            **insight.metadata,
            "stable_pattern_gate": "user_explicit",
            "eligible_for_pattern_memory": True,
            "user_explicit_repeated_pattern": True,
        }
        return repository.save_memory(
            insight.model_copy(update={"metadata": metadata, "updated_at": utc_now()})
        )

    def _promote_confirmed_insight(
        self,
        insight: DialogueInsight,
        decision: InsightDecision,
        feedback: str,
        *,
        payload: dict[str, Any] | None = None,
        repository: Any | None = None,
        review_action: InsightReviewAction | None = None,
    ) -> dict[str, Any]:
        repository = repository or self.repository
        review_action = review_action or (
            InsightReviewAction.CONFIRM
            if decision == InsightDecision.YES
            else InsightReviewAction.REJECT
        )
        if insight.payload_kind == InsightPayloadKind.RESOURCE:
            if decision != InsightDecision.YES:
                return {}
            return self._promote_resource_memory(
                insight,
                feedback=feedback,
                payload=payload or {},
                repository=repository,
                review_action=review_action,
            )
        if insight.payload_kind in {InsightPayloadKind.EDGE, InsightPayloadKind.PATTERN}:
            updated_edges = self._promote_pattern_edges(
                insight,
                decision,
                repository=repository,
                review_action=review_action,
            )
            pattern = (
                self._promote_pattern_memory(insight, repository=repository)
                if decision == InsightDecision.YES
                else None
            )
            return {
                "edges": [_serialize(edge) for edge in updated_edges],
                **({"pattern": _serialize(pattern)} if pattern else {}),
            }
        if decision != InsightDecision.YES:
            return {}
        if insight.payload_kind in {InsightPayloadKind.MEANING, InsightPayloadKind.EMOTION_CHAIN}:
            return {}
        if insight.payload_kind == InsightPayloadKind.USER_PROFILE_FIELD:
            return self.profile_workflow.promote_claim(insight, feedback, repository=repository)
        return {}

    def _promote_resource_memory(
        self,
        insight: DialogueInsight,
        *,
        feedback: str,
        payload: dict[str, Any],
        repository: Any,
        review_action: InsightReviewAction,
    ) -> dict[str, Any]:
        """Confirm one event-grounded resource into a ResourceMemory + usage edge.

        The method intentionally returns an editing result when a required
        field or the user's link/create choice is missing.  The surrounding
        insight transaction then keeps the candidate auditable without
        creating a partially grounded long-term resource.
        """

        metadata = dict(insight.metadata or {})

        def payload_or_metadata(keys: tuple[str, ...], metadata_key: str) -> Any:
            for key in keys:
                if key in payload:
                    return payload[key]
            return metadata.get(metadata_key)

        name = str(
            payload_or_metadata(("resource_name", "name"), "name") or ""
        ).strip()[:200]
        raw_type = payload_or_metadata(
            ("resource_type", "type"), "resource_type"
        )
        source_event_id = str(
            payload_or_metadata(("source_event_id",), "source_event_id") or ""
        ).strip()
        evidence_text = str(
            payload_or_metadata(("evidence_text",), "evidence_text") or ""
        ).strip()[:800]
        resource_action = str(
            payload_or_metadata(("resource_action",), "resource_action") or ""
        ).strip().lower()
        selected_resource_id = str(
            payload_or_metadata(("resource_id",), "resource_id") or ""
        ).strip()
        effect_intent = resource_effect_intent(payload)
        continuing_saved_draft = metadata.get("effect_review_requested") is True
        initial_effect_decision = normalize_effect_decision(
            metadata.get("effect_decision")
        )
        initial_effect_context = _normalize_effect_context(
            metadata.get("effect_context")
        )
        initial_effect_evidence = str(
            metadata.get("effect_evidence_text") or ""
        ).strip()[:2_000]
        effect_metadata = metadata if continuing_saved_draft else {}
        submitted_effect_decision = (
            payload.get("effect_decision")
            if "effect_decision" in payload
            else effect_metadata.get("effect_decision")
        )
        submitted_effect_context = (
            payload.get("effect_context")
            if "effect_context" in payload
            else effect_metadata.get("effect_context")
        )
        submitted_effect_evidence = (
            payload.get("effect_evidence_text")
            if "effect_evidence_text" in payload
            else effect_metadata.get("effect_evidence_text")
        )
        normalized_effect_decision = normalize_effect_decision(
            submitted_effect_decision
        )
        normalized_effect_context = _normalize_effect_context(
            submitted_effect_context
        )
        normalized_effect_evidence = str(
            submitted_effect_evidence or ""
        ).strip()[:2_000]
        edited_effect_fields: set[ResourceEffectField] = set()
        if (
            "effect_decision" in payload
            and normalized_effect_decision != initial_effect_decision
        ):
            edited_effect_fields.add(ResourceEffectField.DECISION)
        if (
            "effect_context" in payload
            and normalized_effect_context != initial_effect_context
        ):
            edited_effect_fields.add(ResourceEffectField.CONTEXT)
        if (
            "effect_evidence_text" in payload
            and normalized_effect_evidence != initial_effect_evidence
        ):
            edited_effect_fields.add(ResourceEffectField.EVIDENCE_TEXT)
        effect_resolution = resolve_candidate_effect_submission(
            CandidateEffectSubmission(
                action=review_action,
                decision=normalized_effect_decision,
                context=normalized_effect_context,
                evidence_text=normalized_effect_evidence,
                edited_fields=frozenset(edited_effect_fields),
                continuing_saved_draft=continuing_saved_draft,
                explicit_opt_out=effect_intent == "clear",
            )
        )
        effect_decision = effect_resolution.decision
        effect_context = effect_resolution.context
        effect_evidence_text = effect_resolution.evidence_text
        effect_review_requested = effect_resolution.disposition in {
            CandidateEffectDisposition.SAVE,
            CandidateEffectDisposition.PRESERVE_DRAFT,
        }
        effect_requested = (
            effect_resolution.disposition == CandidateEffectDisposition.SAVE
        )
        try:
            resource_type = ResourceType(str(raw_type or "").strip().lower())
        except ValueError:
            resource_type = None

        missing_fields: list[str] = []
        if not name:
            missing_fields.append("name")
        if resource_type is None:
            missing_fields.append("resource_type")
        if not source_event_id:
            missing_fields.append("source_event_id")
        if not evidence_text:
            missing_fields.append("evidence_text")
        event = repository.get_memory(source_event_id) if source_event_id else None
        if not isinstance(event, EventMemory) or event.user_id != insight.user_id:
            if "source_event_id" not in missing_fields:
                missing_fields.append("source_event_id")
        elif source_event_id not in insight.source_event_ids:
            missing_fields.append("source_event_id")
        elif event.status not in {EventStatus.ACTIVE, EventStatus.REVISED}:
            missing_fields.append("source_event_id_active")
        if effect_resolution.disposition == CandidateEffectDisposition.PRESERVE_DRAFT:
            missing_fields.extend(field.value for field in effect_resolution.missing_fields)

        matches = self._resource_matches(
            insight.user_id,
            name=name,
            resource_type=resource_type.value if resource_type else raw_type,
        )
        draft_metadata = {
            **metadata,
            "name": name,
            "resource_type": resource_type.value if resource_type else raw_type,
            "source_event_id": source_event_id,
            "evidence_text": evidence_text,
            "resource_action": resource_action,
            "resource_id": selected_resource_id,
            "resource_matches": matches,
            "effect_review_requested": effect_review_requested,
            "effect_decision": (
                effect_decision if effect_review_requested else metadata.get("effect_decision")
            ),
            "effect_context": (
                effect_context if effect_review_requested else metadata.get("effect_context")
            ),
            "effect_evidence_text": (
                effect_evidence_text
                if effect_review_requested
                else metadata.get("effect_evidence_text")
            ),
            "missing_fields": list(dict.fromkeys(missing_fields)),
        }
        if resource_action not in {"link_existing", "create_new"} or (
            resource_action == "link_existing" and not selected_resource_id
        ):
            draft_metadata["resource_selection_required"] = True
            return {
                "resource_incomplete": True,
                "resource_selection_required": True,
                "outcome": "needs_input",
                "resource_matches": matches,
                "missing_fields": list(dict.fromkeys(missing_fields)),
                "resource_draft_metadata": draft_metadata,
            }
        if missing_fields:
            return {
                "resource_incomplete": True,
                "resource_selection_required": False,
                "outcome": "needs_input",
                "resource_matches": matches,
                "missing_fields": list(dict.fromkeys(missing_fields)),
                "resource_draft_metadata": draft_metadata,
            }

        selected: ResourceMemory | None = None
        if resource_action == "link_existing":
            selected_node = repository.get_memory(selected_resource_id)
            if selected_node is None or selected_node.user_id != insight.user_id:
                raise DomainNotFoundError("所选资源不存在")
            if not isinstance(selected_node, ResourceMemory):
                raise DomainStateConflict("所选内容不是资源，请重新选择")
            if (
                selected_node.status != ResourceStatus.ACTIVE
                or not selected_node.user_verified
                or selected_node.verification_status
                not in {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}
                or selected_node.resource_type != resource_type
            ):
                raise DomainStateConflict("所选资源不存在、已停用或类型不匹配，请重新选择")
            selected = selected_node

        def editable_value(field: str) -> Any:
            if field in payload:
                return payload[field]
            if selected is None:
                return metadata.get(field)
            return None

        update_fields: dict[str, Any] = {
            "evidence_event_ids": list(
                dict.fromkeys([*(selected.evidence_event_ids if selected else []), source_event_id])
            ),
            "updated_at": utc_now(),
        }
        for field in RESOURCE_EDITABLE_FIELDS:
            raw_value = editable_value(field)
            if raw_value is None:
                if field == "effect" and selected is None:
                    raw_value = metadata.get("observed_effect")
                else:
                    continue
            if raw_value is None:
                continue
            if field in {
                "helps_with_emotion",
                "helps_with_condition",
                "effective_when",
                "ineffective_when",
            }:
                update_fields[field] = _string_list(raw_value)[:12]
            elif field == "perceived_effectiveness":
                try:
                    update_fields[field] = max(1, min(5, int(raw_value)))
                except (TypeError, ValueError):
                    continue
            else:
                update_fields[field] = str(raw_value).strip()[:800] or None

        if selected is None:
            resource = ResourceMemory(
                user_id=insight.user_id,
                name=name,
                resource_type=resource_type,
                origin=MemoryOrigin.SYSTEM_INFERRED,
                verification_status=(
                    VerificationStatus.USER_CORRECTED
                    if review_action == InsightReviewAction.CORRECT
                    else VerificationStatus.USER_CONFIRMED
                ),
                user_verified=True,
                evidence_event_ids=[source_event_id],
                **{
                    field: value
                    for field, value in update_fields.items()
                    if field in RESOURCE_EDITABLE_FIELDS and value is not None
                },
            )
        else:
            resource = selected.model_copy(
                update={
                    **update_fields,
                    "verification_status": (
                        VerificationStatus.USER_CORRECTED
                        if review_action == InsightReviewAction.CORRECT
                        else selected.verification_status
                    ),
                    "user_verified": True,
                }
            )

        event_version = event.updated_at.isoformat()
        resource_version = resource.updated_at.isoformat()
        evidence_id = _resource_evidence_id(event.id, resource.id)
        edge = Edge(
            user_id=insight.user_id,
            source_id=event.id,
            target_id=resource.id,
            edge_type=EdgeType.USED_RESOURCE,
            status=EdgeStatus.CONFIRMED,
            confidence=(
                _optional_float(metadata.get("confidence"))
                if metadata.get("confidence") is not None
                else None
            ),
            properties={
                "created_from": insight.id,
                "source": "resource_review",
                "creation_reason": "resource_confirmed",
                "resource_review_action": review_action.value,
                "resource_name": resource.name,
                "resource_type": resource.resource_type.value,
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
                        "status": "active",
                        "review_record_id": insight.id,
                    }
                ],
            },
        )
        repository.save_memory_edge_transaction(memories=[resource], edges=[edge])
        saved_edges = repository.list_edges(
            insight.user_id,
            include_rejected=True,
            source_id=event.id,
            target_id=resource.id,
            edge_type=EdgeType.USED_RESOURCE,
        )
        saved_edge = saved_edges[0] if saved_edges else edge
        result = {
            "resource": _serialize(resource),
            "used_resource": _serialize(saved_edge),
            "resource_action": resource_action,
            "resource_matches": matches,
            "resource_incomplete": False,
            "effect_review_requested": effect_review_requested,
            "outcome": "applied",
        }
        if effect_requested:
            assert effect_decision is not None
            effect = self._save_resource_candidate_effect(
                insight=insight,
                event=event,
                resource=resource,
                repository=repository,
                effect_decision=effect_decision,
                effect_context=effect_context,
                effect_evidence_text=effect_evidence_text,
            )
            result.update(effect)
        # Collect all distinct usage events, without confirming their effects.
        for row in metadata.get("resource_evidence", []):
            if row["event_id"] == event.id:
                continue
            member = repository.get_memory(row["insight_id"])
            member_metadata = dict(member.metadata)
            member_metadata.pop("resource_evidence", None)
            member_result = self._promote_resource_memory(
                member.model_copy(update={"metadata": member_metadata}),
                feedback="", repository=repository, review_action=review_action,
                payload={"resource_action": "link_existing", "resource_id": resource.id,
                         "resource_type": resource.resource_type.value,
                         "effect_review_requested": False},
            )
            if member_result.get("resource_incomplete"):
                raise DomainStateConflict("资源证据已变化，请重新核对")
            result["resource"] = member_result["resource"]
        return result

    def _save_resource_candidate_effect(
        self,
        *,
        insight: DialogueInsight,
        event: EventMemory,
        resource: ResourceMemory,
        repository: Any,
        effect_decision: str,
        effect_context: Any,
        effect_evidence_text: str,
    ) -> dict[str, Any]:
        """Save one explicit candidate effect inside the candidate transaction."""

        context_key = resource_effect_context_key(effect_context)
        effect_types = {
            "effective": EdgeType.RESOURCE_EFFECTIVE_IN,
            "ineffective": EdgeType.RESOURCE_INEFFECTIVE_IN,
        }
        target_edge_type = effect_types[effect_decision]
        opposite_edge_type = effect_types[
            "ineffective" if effect_decision == "effective" else "effective"
        ]
        existing_edges = {
            edge.edge_type: edge
            for edge in repository.list_edges(
                insight.user_id,
                include_rejected=True,
                source_id=event.id,
                target_id=resource.id,
            )
            if edge.edge_type in set(effect_types.values())
        }
        opposite_edge = existing_edges.get(opposite_edge_type)
        if opposite_edge is not None:
            opposite_active = [
                item
                for item in _resource_effect_items(opposite_edge)
                if _effect_item_context_key(item) == context_key
                and str(item.get("status") or "active") == "active"
            ]
            if opposite_active:
                raise DomainStateConflict("这个情境已有相反效果，请到资源详情中改判")

        target_edge = existing_edges.get(target_edge_type)
        target_items = _resource_effect_items(target_edge)
        existing_item = next(
            (
                item
                for item in target_items
                if _effect_item_context_key(item) == context_key
                and str(item.get("status") or "active") == "active"
            ),
            None,
        )
        if existing_item is not None:
            if str(existing_item.get("evidence_text") or "") != effect_evidence_text:
                raise DomainStateConflict("这个情境已经有效果记录，请到资源详情中改判")
            return {
                "effect": existing_item,
                "effect_edge": _serialize(target_edge) if target_edge else None,
            }

        review_id = f"resource-candidate-effect:{insight.id}:{context_key}"
        review_key = f"resource-candidate-effect:{insight.id}:{resource.id}:{context_key}"
        now = utc_now()
        effect_item = {
            "context_id": context_key,
            "effect_context_key": context_key,
            "effect_context": effect_context,
            "effect_decision": effect_decision,
            "evidence_text": effect_evidence_text,
            "evidence_fingerprint": _effect_evidence_fingerprint(effect_evidence_text),
            "status": "active",
            "source_id": event.id,
            "target_id": resource.id,
            "source_version": event.updated_at.isoformat(),
            "target_version": resource.updated_at.isoformat(),
            "review_record_id": review_id,
            "review_action": ResourceEffectReviewAction.CONFIRM.value,
            "user_confirmed": True,
            "reviewed_by": insight.user_id,
            "updated_at": now.isoformat(),
            "review_history": [
                {
                    "review_record_id": review_id,
                    "action": ResourceEffectReviewAction.CONFIRM.value,
                    "effect_decision": effect_decision,
                    "changed_at": now.isoformat(),
                    "status": "active",
                }
            ],
        }
        target_items.append(effect_item)
        target_edge_properties = dict(target_edge.properties) if target_edge else {}
        target_edge_properties.update(
            {
                "source": "resource_effect_review",
                "creation_reason": "user_confirmed_resource_effect",
                "effect_decision": effect_decision,
                "effect_context": effect_context,
                "effect_context_key": context_key,
                "user_confirmed": True,
                "reviewed_by": insight.user_id,
                "effect_contexts": [
                    {
                        "effect_context_key": _effect_item_context_key(item),
                        "effect_context": item.get("effect_context"),
                        "status": item.get("status"),
                    }
                    for item in target_items
                    if _effect_item_context_key(item)
                ],
                "event_version": event.updated_at.isoformat(),
                "resource_version": resource.updated_at.isoformat(),
                "related_object_versions": {
                    "source": {"id": event.id, "version": event.updated_at.isoformat()},
                    "target": {"id": resource.id, "version": resource.updated_at.isoformat()},
                },
                "evidence_text": effect_evidence_text,
                "review_record_id": review_id,
                "evidence_items": target_items,
            }
        )
        effect_edge = (
            target_edge.model_copy(
                update={
                    "status": resource_effect_edge_status(target_items),
                    "properties": target_edge_properties,
                    "updated_at": now,
                }
            )
            if target_edge is not None
            else Edge(
                user_id=insight.user_id,
                source_id=event.id,
                target_id=resource.id,
                edge_type=target_edge_type,
                status=resource_effect_edge_status(target_items),
                properties=target_edge_properties,
                updated_at=now,
            )
        )
        saved_edge = repository.save_resource_effect_edge(effect_edge)
        result_snapshot = {
            "effect": effect_item,
            "effect_edge": _serialize(saved_edge),
        }
        effect_review = ResourceEffectReviewRecord(
            id=review_id,
            user_id=insight.user_id,
            resource_id=resource.id,
            event_id=event.id,
            effect_context_key=context_key,
            effect_decision=effect_decision,
            action=ResourceEffectReviewAction.CONFIRM,
            idempotency_key=review_key,
            payload_fingerprint=hashlib.sha256(
                canonical_review_content(
                    {
                        "resource_id": resource.id,
                        "event_id": event.id,
                        "effect_decision": effect_decision,
                        "effect_context": effect_context,
                        "effect_context_key": context_key,
                        "effect_evidence_text": effect_evidence_text,
                    }
                ).encode("utf-8")
            ).hexdigest(),
            normalized_payload={
                "resource_id": resource.id,
                "event_id": event.id,
                "effect_decision": effect_decision,
                "effect_context": effect_context,
                "effect_context_key": context_key,
                "effect_evidence_text": effect_evidence_text,
            },
            result_snapshot=result_snapshot,
            reviewed_by=insight.user_id,
            created_at=now,
        )
        repository.save_resource_effect_review(effect_review)
        return {
            **result_snapshot,
            "effect_review": _serialize_review_record(effect_review),
        }

    def _promote_pattern_edges(
        self,
        insight: DialogueInsight,
        decision: InsightDecision,
        *,
        repository: Any | None = None,
        review_action: InsightReviewAction | None = None,
    ) -> list[Edge]:
        repository = repository or self.repository
        target_status = {
            InsightReviewAction.CONFIRM: EdgeStatus.CONFIRMED,
            InsightReviewAction.CORRECT: EdgeStatus.CONFIRMED,
            InsightReviewAction.REJECT: EdgeStatus.REJECTED,
            InsightReviewAction.RETIRE: EdgeStatus.RETIRED,
            InsightReviewAction.REOPEN: EdgeStatus.PROPOSED,
            InsightReviewAction.RESTORE_TO_PENDING: EdgeStatus.PROPOSED,
        }.get(
            review_action
            or (InsightReviewAction.CONFIRM if decision == InsightDecision.YES else InsightReviewAction.REJECT),
            EdgeStatus.CONFIRMED if decision == InsightDecision.YES else EdgeStatus.REJECTED,
        )
        updated: list[Edge] = []
        for edge in repository.list_edges(insight.user_id, include_rejected=True):
            if edge.properties.get("created_from") != insight.id:
                continue
            if (
                review_action == InsightReviewAction.RESTORE_TO_PENDING
                and edge.status != EdgeStatus.REJECTED
            ):
                continue
            if edge.status == target_status:
                updated.append(edge)
                continue
            saved = repository.save_edge(
                edge.model_copy(
                    update={
                        "status": target_status,
                        "updated_at": utc_now(),
                    }
                )
            )
            updated.append(saved)
        return updated

    def _promote_pattern_memory(
        self,
        insight: DialogueInsight,
        *,
        repository: Any | None = None,
    ) -> PatternBeliefMemory | None:
        repository = repository or self.repository
        if not bool(insight.metadata.get("eligible_for_pattern_memory")):
            return None
        source_event_ids = list(
            dict.fromkeys(
                str(item).strip()
                for item in insight.source_event_ids
                if str(item).strip()
            )
        )
        raw_positive_ids = insight.metadata.get("positive_evidence_event_ids")
        has_explicit_positive_ids = isinstance(raw_positive_ids, list)
        positive_ids = (
            raw_positive_ids
            if has_explicit_positive_ids
            else source_event_ids
        )
        event_ids = [
            str(item)
            for item in positive_ids
            if str(item).strip() and str(item) in source_event_ids
        ]
        event_ids = list(dict.fromkeys(event_ids))
        if not event_ids:
            return None
        # The pattern workflow writes canonical projection applicability for
        # every candidate event.  Never promote objective/adaptive/bare-noise
        # events merely because they were attached to the same candidate;
        # legacy/manual candidates without this map retain their explicit
        # evidence list for backwards compatibility.
        raw_applicability = insight.metadata.get("schema_applicability")
        if isinstance(raw_applicability, dict):
            event_ids = [
                event_id
                for event_id in event_ids
                if str(
                    (raw_applicability.get(event_id) or {}).get("category")
                    if isinstance(raw_applicability.get(event_id), dict)
                    else ""
                )
                in {"candidate_schema", "isolated_reaction"}
            ]
        raw_counter_ids = insight.metadata.get("counterevidence_event_ids")
        counter_ids = {
            str(item).strip()
            for item in raw_counter_ids
            if str(item).strip() in source_event_ids
        } if isinstance(raw_counter_ids, list) else set()
        event_ids = [event_id for event_id in event_ids if event_id not in counter_ids]
        if not event_ids:
            return None
        events = [repository.get_memory(event_id) for event_id in event_ids]
        valid_events = [
            event
            for event in events
            if isinstance(event, EventMemory)
            and event.user_id == insight.user_id
            and event.status in {EventStatus.ACTIVE, EventStatus.REVISED}
        ]
        if len(valid_events) < 2:
            return None

        # A confirmed pattern is only allowed to aggregate events that share
        # at least one schema identity.  Pair-level structural similarity is
        # intentionally broader than promotion eligibility; without this
        # guard, a failure-shaped event and an abandonment-shaped event could
        # become one long-term belief merely because their language overlaps.
        # Legacy/manual candidates may not carry schema ids, so an empty set
        # remains permissive for backwards compatibility; whenever every
        # positive event is schema-labelled, the common intersection is
        # mandatory.
        def event_schema_ids(event: EventMemory) -> set[str]:
            identifiers: set[str] = set()

            def add_identifier(value: Any) -> None:
                if isinstance(value, str) and value.strip():
                    identifiers.add(value.strip().lower())

            for signal in event.schema_signals:
                if isinstance(signal, dict):
                    add_identifier(signal.get("schema") or signal.get("schema_id"))
            for evaluation in event.schema_candidate_evaluations:
                if not isinstance(evaluation, dict):
                    continue
                add_identifier(evaluation.get("schema_id") or evaluation.get("schema"))
                checks = evaluation.get("checks")
                if isinstance(checks, list):
                    for check in checks:
                        if isinstance(check, dict):
                            add_identifier(check.get("schema_id") or check.get("schema"))

            shortlist_map = insight.metadata.get("schema_shortlists")
            if isinstance(shortlist_map, dict):
                shortlist = shortlist_map.get(event.id)
                if isinstance(shortlist, list):
                    for candidate in shortlist:
                        if isinstance(candidate, dict):
                            add_identifier(candidate.get("schema_id") or candidate.get("schema"))
            return identifiers

        schema_sets = [event_schema_ids(event) for event in valid_events]
        if schema_sets and all(schema_sets) and not set.intersection(*schema_sets):
            return None
        stability_score = _optional_float(insight.metadata.get("pattern_stability_score")) or 0.0
        gate = str(insight.metadata.get("stable_pattern_gate") or "blocked")
        positive_count = len(valid_events)
        metadata_counter_count = int(insight.metadata.get("counterevidence_count") or 0)
        counter_count = max(metadata_counter_count, len(counter_ids))
        if counter_count >= positive_count:
            return None
        if gate == "standard" and (len(valid_events) < 3 or stability_score < 0.70):
            return None
        if gate == "strong_evidence" and len(valid_events) < 2:
            return None
        if gate == "user_explicit" and len(valid_events) < 2:
            return None
        if gate not in {"standard", "strong_evidence", "user_explicit"}:
            return None
        pattern_data = insight.metadata.get("pattern_structure")
        pattern_data = pattern_data if isinstance(pattern_data, dict) else {}
        pattern_name = str(
            insight.metadata.get("display_title") or "用户确认的重复模式"
        )[:120]
        pattern_key = _optional_text(insight.metadata.get("pattern_key"), 120)
        cluster_key = _optional_text(insight.metadata.get("cluster_fingerprint"), 80)
        event_ids = list(dict.fromkeys(event.id for event in valid_events))
        structure = PatternStructure.from_aggregated_evidence(pattern_data)
        hypotheses = [str(item) for item in pattern_data.get("schema_keys", [])][:5]
        reconciles_pattern_id = _optional_text(
            insight.metadata.get("reconciles_pattern_id"),
            160,
        )
        if reconciles_pattern_id:
            explicit_target = repository.get_memory(reconciles_pattern_id)
            if (
                not isinstance(explicit_target, PatternBeliefMemory)
                or explicit_target.user_id != insight.user_id
                or explicit_target.status == PatternStatus.RETIRED
            ):
                return None
            existing = explicit_target
        else:
            existing = self._find_matching_pattern_memory(
                insight.user_id,
                pattern_key=pattern_key,
                cluster_fingerprint=cluster_key,
                event_ids=event_ids,
                pattern_name=pattern_name,
                repository=repository,
            )
        if existing is None:
            pattern = PatternBeliefMemory(
                user_id=insight.user_id,
                pattern_name=pattern_name,
                pattern_structure=structure,
                pattern_type=PatternType.NEGATIVE,
                belief_hypotheses=hypotheses,
                evidence_event_ids=event_ids,
                status=PatternStatus.STABLE,
                clustering_method=ClusteringMethod.SCHEMA_THERAPY_BASED,
                confidence=stability_score,
                sensitivity=_max_sensitivity(*(event.sensitivity for event in valid_events)),
                origin=MemoryOrigin.SYSTEM_INFERRED,
                verification_status=VerificationStatus.USER_CONFIRMED,
                user_verified=True,
                pattern_key=pattern_key,
                cluster_fingerprint=cluster_key,
                source_insight_id=insight.id,
            )
        else:
            # Evidence can be refreshed without resetting the user's own
            # lifecycle state (stable/stuck/loosening/dormant/retired).
            pattern = existing.model_copy(
                update={
                    "pattern_name": pattern_name or existing.pattern_name,
                    "pattern_structure": structure,
                    "belief_hypotheses": hypotheses,
                    "evidence_event_ids": event_ids,
                    "confidence": stability_score,
                    "sensitivity": _max_sensitivity(
                        existing.sensitivity,
                        *(event.sensitivity for event in valid_events),
                    ),
                    "verification_status": VerificationStatus.USER_CONFIRMED,
                    "user_verified": True,
                    "pattern_key": pattern_key or existing.pattern_key,
                    "cluster_fingerprint": cluster_key or existing.cluster_fingerprint,
                    "source_insight_id": insight.id,
                    "evidence_review_status": "current",
                    "evidence_review_reason": None,
                    "evidence_review_event_ids": [],
                    "updated_at": utc_now(),
                }
            )
        projection_edges = _pattern_projection_edges(
            pattern,
            valid_events,
            status=EdgeStatus.CONFIRMED,
            source_insight_id=insight.id,
            evidence_review_status="current",
        )
        retired_projection_edges: list[Edge] = []
        if existing is not None:
            current_event_ids = set(event_ids)
            for edge in repository.list_edges(insight.user_id, include_rejected=True):
                if (
                    edge.edge_type in {
                        EdgeType.PATTERN_INSTANCE,
                        EdgeType.PATTERN_EVIDENCE,
                    }
                    and existing.id in {edge.source_id, edge.target_id}
                    and edge.target_id not in current_event_ids
                    and edge.source_id not in current_event_ids
                    and edge.status != EdgeStatus.RETIRED
                ):
                    retired_projection_edges.append(
                        edge.model_copy(
                            update={
                                "status": EdgeStatus.RETIRED,
                                "properties": {
                                    **edge.properties,
                                    "retired_reason": "pattern_evidence_refresh",
                                },
                                "updated_at": utc_now(),
                            }
                        )
                    )
        repository.save_memory_edge_transaction(
            memories=[pattern],
            edges=[*projection_edges, *retired_projection_edges],
        )
        return pattern

    def _find_matching_pattern_memory(
        self,
        user_id: str,
        *,
        pattern_key: str | None,
        cluster_fingerprint: str | None,
        event_ids: list[str],
        pattern_name: str,
        repository: Any | None = None,
    ) -> PatternBeliefMemory | None:
        repository = repository or self.repository
        candidates = [
            item
            for item in repository.list_memories(user_id, MemoryType.PATTERN_BELIEF)
            if isinstance(item, PatternBeliefMemory)
            and item.status != PatternStatus.RETIRED
        ]
        if cluster_fingerprint:
            for item in candidates:
                if item.cluster_fingerprint == cluster_fingerprint:
                    return item
        if pattern_key:
            for item in candidates:
                if (
                    item.pattern_key == pattern_key
                    and len(set(item.evidence_event_ids) & set(event_ids)) >= 2
                ):
                    return item
        event_set = set(event_ids)
        for item in candidates:
            if (
                item.pattern_name == pattern_name
                and event_set
                and set(item.evidence_event_ids) == event_set
            ):
                return item
        return None

    def _legacy_confirm_event(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        decision = InsightDecision(payload.get("decision"))
        feedback = str(payload.get("feedback_text", ""))[:4000].strip()
        node = self.repository.get_memory(event_id)
        if not isinstance(node, EventMemory) or node.user_id != user_id:
            raise ValueError("待审批事件不存在")
        if _is_source_chunk(node):
            raise ValueError("原始片段不能审批为事件")
        if node.status not in {
            EventStatus.PENDING,
            EventStatus.NEEDS_REVIEW,
            EventStatus.ENRICHING,
        }:
            raise ValueError("这条事件已经处理过，不能重复审批")

        if decision == InsightDecision.YES:
            updated = node.model_copy(
                update={
                    "status": EventStatus.ACTIVE,
                    "verification_status": VerificationStatus.USER_CONFIRMED,
                    "updated_at": utc_now(),
                }
            )
        else:
            updated = node.model_copy(
                update={
                    "status": EventStatus.RETIRED,
                    "verification_status": VerificationStatus.REJECTED,
                    "updated_at": utc_now(),
                }
            )
        self._sync_event_identity_after_verification(
            updated,
            accepted=decision == InsightDecision.YES,
            persist_event=True,
            expected_event_status=node.status,
            expected_event_updated_at=node.updated_at,
        )
        saved = updated
        if decision != InsightDecision.YES:
            self._mark_answer_evidence_needs_review(user_id, saved.id)
            self._mark_pattern_evidence_needs_review(user_id, saved.id, "event_rejected")
            self._freeze_pending_insights_for_event(
                user_id,
                saved.id,
                reason="event_rejected",
            )
        return {"event": _serialize(saved), "decision": decision.value}

    def _legacy_retire_event(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Retire an event without deleting its auditable record."""

        user_id = _required_text(payload, "user_id", 100)
        event = self.repository.get_memory(event_id)
        if not isinstance(event, EventMemory) or event.user_id != user_id:
            raise ValueError("事件不存在")
        if _is_source_chunk(event):
            raise ValueError("原始片段请使用档案删除流程")
        if event.status in {EventStatus.RETIRED, EventStatus.DISCARDED}:
            return {"event": _serialize(event), "message": "事件已经停用，历史记录仍保留"}
        if event.status == EventStatus.ARCHIVED:
            raise ValueError("已归档的原始片段不能作为事件停用")
        retired = event.model_copy(
            update={
                "status": EventStatus.RETIRED,
                "updated_at": utc_now(),
            }
        )
        if is_source_archive(event):
            participant_edges = self.identity_workflow._recompute_participant_edges_for_event(
                retired,
                reason="event_lifecycle",
            )
            write = self.source_archive_workflow.save(
                retired,
                edges=participant_edges,
                expected_status=event.status,
                expected_updated_at=event.updated_at,
            )
            saved = write.node
        else:
            self.identity_workflow.sync_event_identity_lifecycle(
                retired,
                persist_event=True,
                expected_event_status=event.status,
                expected_event_updated_at=event.updated_at,
            )
            saved = retired
        self._mark_answer_evidence_needs_review(user_id, saved.id)
        self._mark_pattern_evidence_needs_review(user_id, saved.id, "event_retired")
        self._freeze_pending_insights_for_event(user_id, saved.id)
        return {"event": _serialize(saved), "message": "事件已停用，历史记录仍保留"}

    def _legacy_update_event(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        event = self.repository.get_memory(event_id)
        if not (
            isinstance(event, EventMemory)
            and event.user_id == user_id
            and (
                is_source_archive(event)
                or event.status
                in {
                    EventStatus.PENDING,
                    EventStatus.NEEDS_REVIEW,
                    EventStatus.ACTIVE,
                    EventStatus.REVISED,
                }
            )
        ):
            raise ValueError("事件不存在或当前不可修改")
        assert isinstance(event, EventMemory)
        title = _optional_text(payload.get("title"), 120)
        summary = _required_text(payload, "summary", 4000)
        date_update_requested = "occurred_at" in payload or payload.get("occurred_at_action") == "unknown"
        if payload.get("occurred_at_action") == "unknown":
            occurred_at = None
            occurred_at_raw = event.occurred_at_raw
            occurred_at_status = "missing"
            occurred_at_reason = "用户将发生时间标记为未知"
        elif date_update_requested:
            occurred_at, occurred_at_raw, occurred_at_status, occurred_at_reason = _parse_date_quality(
                payload.get("occurred_at")
            )
            if occurred_at_status == "invalid":
                raise ApiValidationError(
                    occurred_at_reason or "日期格式无法确认",
                    field="occurred_at",
                    code="invalid_date",
                )
            # An explicit user confirmation may override the automatic future-date review state.
            if occurred_at_status == "future_pending":
                occurred_at_status = "valid"
                occurred_at_reason = None
        else:
            occurred_at = event.occurred_at
            occurred_at_raw = event.occurred_at_raw
            occurred_at_status = event.occurred_at_status
            occurred_at_reason = event.occurred_at_reason
        fact_updates: dict[str, Any] = {"what": summary}
        if "who" in payload:
            fact_updates["who"] = _string_list(payload.get("who"))[:20]
        for key in ("result", "context", "trigger"):
            if key in payload:
                fact_updates[key] = _optional_text(payload.get(key), 1_000)
        updated_fact = event.fact.model_copy(update=fact_updates)
        revisions = [
            *event.revision_history,
            event_revision_snapshot(event, identity_input_included=True),
        ][-20:]
        edited_status = (
            EventStatus.ACTIVE
            if event.status in {EventStatus.PENDING, EventStatus.NEEDS_REVIEW}
            else EventStatus.REVISED
        )
        updated = event.model_copy(
            update={
                "title": title,
                "summary": summary,
                "fact": updated_fact,
                "occurred_at": occurred_at,
                "occurred_at_raw": occurred_at_raw,
                "occurred_at_status": occurred_at_status,
                "occurred_at_reason": occurred_at_reason,
                "status": edited_status,
                "verification_status": VerificationStatus.USER_CORRECTED,
                "user_verified": True,
                "revision_history": revisions,
                "updated_at": utc_now(),
            }
        )
        updated = prepare_identity_event(
            updated,
            payload.get("person_mentions")
            if "person_mentions" in payload
            else ([{"mention_text": value} for value in updated_fact.who] if "who" in payload else None),
        )
        write = self.source_archive_workflow.save(updated) if is_source_archive(event) else SourceArchiveWrite(
            node=self.repository.save_memory(updated),
            created=True,
        )
        saved = write.node
        if write.duplicate_id:
            # Even when archive reconciliation keeps an earlier duplicate,
            # this edit changed the evidence record the answer was linked to.
            self._mark_answer_evidence_needs_review(user_id, event.id)
            self._mark_answer_evidence_needs_review(user_id, saved.id)
            self._mark_answer_evidence_needs_review(user_id, write.duplicate_id)
            self._mark_pattern_evidence_needs_review(user_id, event.id, "event_revision")
            self._mark_pattern_evidence_needs_review(user_id, saved.id, "event_revision")
            self._mark_pattern_evidence_needs_review(user_id, write.duplicate_id, "event_revision")
            for stale_event_id in (event.id, saved.id, write.duplicate_id):
                self._freeze_pending_insights_for_event(
                    user_id,
                    stale_event_id,
                    reason="event_revision",
                    pattern_only=True,
                )
            return {
                "event": _serialize(saved),
                "message": "修改后的原文与更早档案重复，已保留最早档案",
                "duplicate_id": write.duplicate_id,
            }
        self._mark_answer_evidence_needs_review(user_id, saved.id)
        self._mark_pattern_evidence_needs_review(user_id, saved.id, "event_revision")
        self._freeze_pending_insights_for_event(
            user_id,
            saved.id,
            reason="event_revision",
            pattern_only=True,
        )
        try:
            self.process_event_person_mentions(
                saved,
                payload.get("person_mentions") if "person_mentions" in payload else None,
                source="event_revision",
            )
            refreshed = self.repository.get_memory(saved.id)
            if isinstance(refreshed, EventMemory):
                saved = refreshed
        except Exception:
            traceback.print_exc()
            saved = self._mark_identity_postprocess_failed(saved)
        return {"event": _serialize(saved), "message": "事件已修正"}

    def _sync_event_identity_after_verification(
        self,
        event: EventMemory,
        *,
        accepted: bool,
        persist_event: bool = False,
        expected_event_status: EventStatus | None = None,
        expected_event_updated_at: datetime | None = None,
    ) -> list[Edge]:
        return self.identity_workflow._sync_event_identity_after_verification(
            event,
            accepted=accepted,
            persist_event=persist_event,
            expected_event_status=expected_event_status,
            expected_event_updated_at=expected_event_updated_at,
        )

    def _legacy_undo_event_update(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        event = self.repository.get_memory(event_id)
        if not (
            isinstance(event, EventMemory)
            and event.user_id == user_id
            and (
                is_source_archive(event)
                or event.status
                in {
                    EventStatus.PENDING,
                    EventStatus.NEEDS_REVIEW,
                    EventStatus.ACTIVE,
                    EventStatus.REVISED,
                }
            )
        ):
            raise ValueError("事件不存在或当前不可修改")
        assert isinstance(event, EventMemory)
        if not event.revision_history:
            raise ValueError("这条事件没有可撤销的修改")
        previous = event.revision_history[-1]
        updated = restore_event_revision(event, previous)
        updated = prepare_identity_event(updated, previous.person_mentions_payload)
        write = self.source_archive_workflow.save(updated) if is_source_archive(event) else SourceArchiveWrite(
            node=self.repository.save_memory(updated),
            created=True,
        )
        saved = write.node
        if write.duplicate_id:
            self._mark_answer_evidence_needs_review(user_id, event.id)
            self._mark_answer_evidence_needs_review(user_id, saved.id)
            self._mark_answer_evidence_needs_review(user_id, write.duplicate_id)
            self._mark_pattern_evidence_needs_review(user_id, event.id, "event_undo")
            self._mark_pattern_evidence_needs_review(user_id, saved.id, "event_undo")
            self._mark_pattern_evidence_needs_review(user_id, write.duplicate_id, "event_undo")
            for stale_event_id in (event.id, saved.id, write.duplicate_id):
                self._freeze_pending_insights_for_event(
                    user_id,
                    stale_event_id,
                    reason="event_undo",
                    pattern_only=True,
                )
            return {
                "event": _serialize(saved),
                "message": "撤销后与更早档案重复，已保留最早档案",
                "duplicate_id": write.duplicate_id,
            }
        self._mark_answer_evidence_needs_review(user_id, saved.id)
        self._mark_pattern_evidence_needs_review(user_id, saved.id, "event_undo")
        self._freeze_pending_insights_for_event(
            user_id,
            saved.id,
            reason="event_undo",
            pattern_only=True,
        )
        try:
            self.process_event_person_mentions(
                saved,
                None,
                source="event_undo",
            )
            refreshed = self.repository.get_memory(saved.id)
            if isinstance(refreshed, EventMemory):
                saved = refreshed
        except Exception:
            traceback.print_exc()
            saved = self._mark_identity_postprocess_failed(saved)
        return {"event": _serialize(saved), "message": "已撤销上一次事件修改"}

    def _event_command_context(
        self,
        event_id: str,
        payload: dict[str, Any],
        command_type: str,
        *,
        subject_id: str | None = None,
    ) -> tuple[str, EventMemory, str, str, str, str]:
        user_id = _required_text(payload, "user_id", 100)
        current = self.repository.get_memory(event_id)
        if not isinstance(current, EventMemory) or current.user_id != user_id:
            raise DomainNotFoundError("事件不存在")
        current_revision = entity_revision(current)
        expected_revision = str(payload.get("expected_revision") or "").strip()
        expected_updated_at = str(payload.get("expected_updated_at") or "").strip()
        if not expected_revision and (
            payload.get("command_id") or payload.get("idempotency_key")
        ):
            raise ApiValidationError(
                "expected_revision不能为空",
                field="expected_revision",
                code="revision_required",
            )
        expected_revision = expected_revision or current_revision
        semantic_payload = {
            key: value
            for key, value in payload.items()
            if key not in {"command_id", "idempotency_key", "expected_revision", "expected_updated_at"}
        }
        semantic_payload.update({"event_id": event_id, "command_type": command_type})
        if subject_id is not None:
            semantic_payload["subject_id"] = subject_id
        fingerprint = command_fingerprint(semantic_payload)
        command_id = str(
            payload.get("command_id")
            or payload.get("idempotency_key")
            or f"{command_type}:{event_id}:{expected_revision}:{fingerprint[:24]}"
        ).strip()
        if not command_id:
            raise ApiValidationError("command_id不能为空", field="command_id", code="required")
        return user_id, current, expected_revision, command_id, fingerprint, expected_updated_at

    def _run_event_command(
        self,
        event_id: str,
        payload: dict[str, Any],
        command_type: str,
        operation: Any,
        *,
        subject_id: str | None = None,
    ) -> dict[str, Any]:
        (
            user_id,
            current,
            expected_revision,
            command_id,
            fingerprint,
            expected_updated_at,
        ) = self._event_command_context(
            event_id,
            payload,
            command_type,
            subject_id=subject_id,
        )
        try:
            result, receipt, replay = self.repository.apply_event_command_transaction(
                user_id=user_id,
                event_id=current.id,
                store_id=self.repository.store_version_id,
                command_id=command_id,
                command_type=command_type,
                payload_fingerprint=fingerprint,
                expected_revision=expected_revision,
                expected_updated_at=expected_updated_at,
                subject_id=subject_id,
                operation=operation,
            )
        except DomainCommandError as exc:
            if exc.error_code in {
                "invalid_state",
                "revision_conflict",
                "idempotency_conflict",
            }:
                fresh = self.repository.get_memory(event_id)
                receipt_revision = (
                    entity_revision(fresh)
                    if isinstance(fresh, EventMemory)
                    else entity_revision(current)
                )
                exc.receipt = CommandReceipt(
                    command_id=command_id,
                    status=CommandStatus.CONFLICT,
                    entity_revision=receipt_revision,
                    store_id=self.repository.store_version_id,
                )
            raise
        response = dict(result)
        response["receipt"] = receipt.as_dict()
        if replay:
            response["idempotent_replay"] = True
        return response

    def _event_invalidations(
        self,
        repository: Any,
        event: EventMemory,
        *,
        reason: str,
        pattern_only: bool = False,
        apply_state_changes: bool = True,
        freeze_insights: bool = True,
    ) -> list[dict[str, Any]]:
        invalidations = collect_event_invalidations(
            repository,
            event,
            reason=reason,
        )
        if apply_state_changes:
            self._mark_answer_evidence_needs_review(
                event.user_id,
                event.id,
                repository=repository,
            )
            self._mark_pattern_evidence_needs_review(
                event.user_id,
                event.id,
                reason,
                repository=repository,
            )
            if freeze_insights:
                self._freeze_pending_insights_for_event(
                    event.user_id,
                    event.id,
                    reason=reason,
                    pattern_only=pattern_only,
                    repository=repository,
                )
        return invalidations

    def _event_field_invalidations(
        self, repository: Any, before: EventMemory, saved: EventMemory, action: str,
    ) -> list[dict[str, Any]]:
        if action == "correct":
            return self._event_invalidations(repository, saved, reason="event_revision", pattern_only=True)
        if action == "withdraw" and pattern_event_version(before) != pattern_event_version(saved):
            reason = "event_field_withdrawn"
            self._mark_pattern_evidence_needs_review(saved.user_id, saved.id, reason, repository=repository)
            return collect_event_invalidations(repository, saved, reason=reason)
        return []

    @staticmethod
    def _save_identity_plan(
        repository: Any,
        mentions: list[PersonMention],
        updated_mentions: list[PersonMention],
        edges: list[Edge],
    ) -> None:
        for mention in mentions:
            current = repository.get_person_mention(mention.id)
            if current is None or current.updated_at != mention.updated_at:
                raise DomainRevisionConflict("人物提及已被其他操作修改，请刷新后重试")
        for mention in updated_mentions:
            repository.save_person_mention(mention)
        for edge in edges:
            repository.save_edge(edge)

    def _build_event_update(self, event: EventMemory, payload: dict[str, Any]) -> EventMemory:
        if "event" in payload:
            return apply_complete_event_snapshot(
                event,
                payload,
                store_id=self.repository.store_version_id,
            )
        title = _optional_text(payload["title"], 120) if "title" in payload else event.title
        summary = _required_text(payload, "summary", 4000)
        date_update_requested = "occurred_at" in payload or payload.get("occurred_at_action") == "unknown"
        if payload.get("occurred_at_action") == "unknown":
            occurred_at = None
            occurred_at_raw = event.occurred_at_raw
            occurred_at_status = "missing"
            occurred_at_reason = "用户将发生时间标记为未知"
        elif date_update_requested:
            occurred_at, occurred_at_raw, occurred_at_status, occurred_at_reason = _parse_date_quality(
                payload.get("occurred_at")
            )
            if occurred_at_status == "invalid":
                raise ApiValidationError(
                    occurred_at_reason or "日期格式无法确认",
                    field="occurred_at",
                    code="invalid_date",
                )
            if occurred_at_status == "future_pending":
                occurred_at_status = "valid"
                occurred_at_reason = None
        else:
            occurred_at = event.occurred_at
            occurred_at_raw = event.occurred_at_raw
            occurred_at_status = event.occurred_at_status
            occurred_at_reason = event.occurred_at_reason
        fact_updates: dict[str, Any] = {"what": summary}
        if "who" in payload:
            fact_updates["who"] = _string_list(payload.get("who"))[:20]
        for key in ("result", "context", "trigger"):
            if key in payload:
                fact_updates[key] = _optional_text(payload.get(key), 1_000)
        updated_fact = event.fact.model_copy(update=fact_updates)
        revisions = [
            *event.revision_history,
            event_revision_snapshot(event, identity_input_included=True),
        ][-20:]
        edited_status = (
            EventStatus.ACTIVE
            if event.status in {EventStatus.PENDING, EventStatus.NEEDS_REVIEW}
            else EventStatus.REVISED
        )
        updated = event.model_copy(
            update={
                "title": title,
                "summary": summary,
                "fact": updated_fact,
                "occurred_at": occurred_at,
                "occurred_at_raw": occurred_at_raw,
                "occurred_at_status": occurred_at_status,
                "occurred_at_reason": occurred_at_reason,
                "status": edited_status,
                "verification_status": VerificationStatus.USER_CORRECTED,
                "user_verified": True,
                "revision_history": revisions,
                "updated_at": utc_now(),
            }
        )
        return prepare_identity_event(
            updated,
            payload.get("person_mentions")
            if "person_mentions" in payload
            else ([{"mention_text": value} for value in updated_fact.who] if "who" in payload else None),
        )

    def update_event(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        current = self.repository.get_memory(event_id)
        if isinstance(current, EventMemory) and is_source_archive(current):
            result = self._correct_source_archive(event_id, payload)
            return {
                **result,
                "event": result["archive"],
            }

        def operation(repository: Any, event: EventMemory) -> tuple[dict[str, Any], EventMemory, list[dict[str, Any]], str, str]:
            updated = self._build_event_update(event, payload)
            saved = repository.save_memory(updated)
            invalidations = self._event_invalidations(
                repository,
                saved,
                reason="event_revision",
                pattern_only=True,
            )
            return (
                {"event": _serialize(saved), "message": "事件已修正"},
                saved,
                invalidations,
                "event_revision",
                "event_revision",
            )

        response = self._run_event_command(event_id, payload, "event.update", operation)
        saved = self.repository.get_memory(event_id)
        if isinstance(saved, EventMemory) and "event" not in payload:
            try:
                self.process_event_person_mentions(
                    saved,
                    payload.get("person_mentions") if "person_mentions" in payload else None,
                    source="event_revision",
                )
            except Exception:
                traceback.print_exc()
        return response

    def review_event_meaning(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Review EventMemory.meaning without changing the event review decision."""
        action = str(payload.get("action") or "").strip()
        if action not in {"confirm", "correct", "withdraw"}:
            raise ApiValidationError("意义操作无效", field="action")
        value = payload.get("value")
        if action == "correct" and (
            not isinstance(value, str) or not 1 <= len(value.strip()) <= 2_000
        ):
            raise ApiValidationError("意义须为 1 至 2000 字", field="value")

        def operation(repository: Any, event: EventMemory) -> tuple[dict[str, Any], EventMemory, list[dict[str, Any]], str, str]:
            from .dsh_publication import event_field_publication_for, record_event_field_review

            publication = event_field_publication_for(repository, event, action)
            if publication is None:
                raise DomainStateConflict("来源事件已失效，请刷新")
            if event.status in {EventStatus.RETIRED, EventStatus.DISCARDED}:
                raise DomainStateConflict("来源事件已停用，不能审核意义")
            if action == "confirm":
                if not event.meaning:
                    raise DomainStateConflict("这条事件没有待确认的意义")
                if event.meaning_review_status == "confirmed":
                    raise DomainStateConflict("这条意义已经确认")
                meaning = event.meaning
                status = "confirmed"
            elif action == "correct":
                meaning = value.strip()
                status = "confirmed"
            else:
                if not event.meaning:
                    raise DomainStateConflict("这条事件没有可撤回的意义")
                meaning = None
                status = None
            updated = EventMemory.model_validate(event.model_copy(update={
                "meaning": meaning,
                "meaning_review_status": status,
                "revision_history": [*event.revision_history, event_revision_snapshot(event)][-20:],
                "updated_at": event.updated_at if action == "confirm" else utc_now(),
            }).model_dump(mode="python"))
            saved = repository.save_memory(updated)
            record_event_field_review(repository, event, saved, publication, str(payload["command_id"]))
            invalidations = self._event_field_invalidations(repository, event, saved, action)
            return ({"event_id": event.id, "action": action,
                     "review_status": status or "withdrawn", "meaning": meaning},
                    saved, invalidations, "event_meaning_review", "event_revision")

        return self._run_event_command(event_id, payload, "event.meaning_review", operation,
            subject_id=f"event-meaning:{event_id}")

    def review_event_schema_signal(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Review one event-level schema clue without confirming the whole event."""
        index = payload.get("signal_index")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ApiValidationError("图式线索位置无效", field="signal_index")
        action = str(payload.get("action") or "")
        if action not in {"confirm", "correct", "withdraw"}:
            raise ApiValidationError("图式线索操作无效", field="action")
        value = payload.get("value")
        if action == "correct" and not isinstance(value, dict):
            raise ApiValidationError("请填写要修正的图式类别或原文依据", field="value")

        def operation(repository: Any, event: EventMemory) -> tuple[dict[str, Any], EventMemory, list[dict[str, Any]], str, str]:
            from .dsh_publication import event_field_publication_for, record_event_field_review

            publication = event_field_publication_for(repository, event, action)
            if publication is None:
                raise DomainStateConflict("来源事件已失效，请刷新")
            if event.status in {EventStatus.RETIRED, EventStatus.DISCARDED}:
                raise DomainStateConflict("来源事件已停用，不能审核图式线索")
            if index >= len(event.schema_signals):
                raise DomainRevisionConflict("图式线索已变化，请刷新后重试")
            signals = [dict(signal) for signal in event.schema_signals]
            signal = signals[index]
            if signal.get("review_status") == "withdrawn":
                raise DomainStateConflict("这条图式线索已撤回")
            if action == "confirm":
                if signal.get("review_status") == "confirmed":
                    raise DomainStateConflict("这条图式线索已经确认")
                signal["review_status"] = "confirmed"
            elif action == "correct":
                schema = str(value.get("schema") or signal.get("schema") or "").strip()
                if schema not in schema_catalog_index():
                    raise ApiValidationError("请选择已有的图式类别", field="schema")
                evidence = str(value.get("evidence_text") or "").strip()
                if not evidence or len(evidence) > 2000:
                    raise ApiValidationError("原文依据须为 1 至 2000 字", field="evidence_text")
                signal.update(schema=schema, evidence_text=evidence, review_status="confirmed")
            else:
                signal["review_status"] = "withdrawn"
            updated = EventMemory.model_validate(event.model_copy(update={
                "schema_signals": signals,
                "revision_history": [*event.revision_history, event_revision_snapshot(event)][-20:],
                "updated_at": event.updated_at if action == "confirm" else utc_now(),
            }).model_dump(mode="python"))
            saved = repository.save_memory(updated)
            record_event_field_review(repository, event, saved, publication, str(payload["command_id"]))
            invalidations = self._event_field_invalidations(repository, event, saved, action)
            return ({"event_id": event.id, "signal_index": index, "action": action,
                     "review_status": signal["review_status"]}, saved, invalidations,
                    "event_schema_signal_review", "event_revision")

        return self._run_event_command(event_id, payload, "event.schema_signal_review", operation,
            subject_id=f"schema-clue:{event_id}:{index}")

    def review_event_schema_l2(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Review a mode or candidate evaluation without changing L1 schema clues."""
        field = str(payload.get("field") or "")
        if field not in {"schema_mode_signals", "schema_candidate_evaluations"}:
            raise ApiValidationError("图式字段无效", field="field")
        index = payload.get("signal_index")
        if type(index) is not int or index < 0:
            raise ApiValidationError("图式位置无效", field="signal_index")
        action = str(payload.get("action") or "")
        if action not in {"confirm", "correct", "withdraw"}:
            raise ApiValidationError("图式操作无效", field="action")
        value = payload.get("value")
        if action == "correct" and not isinstance(value, dict):
            raise ApiValidationError("请填写要修改的图式字段", field="value")

        def operation(repository: Any, event: EventMemory) -> tuple[dict[str, Any], EventMemory, list[dict[str, Any]], str, str]:
            from .dsh_publication import event_field_publication_for, record_event_field_review

            publication = event_field_publication_for(repository, event, action)
            if publication is None or event.status in {EventStatus.RETIRED, EventStatus.DISCARDED}:
                raise DomainStateConflict("来源事件已失效，请刷新")
            signals = [dict(signal) for signal in getattr(event, field)]
            if index >= len(signals):
                raise DomainRevisionConflict("图式内容已变化，请刷新后重试")
            signal = signals[index]
            if signal.get("review_status") == "withdrawn":
                raise DomainStateConflict("这条图式内容已撤回")
            if action == "confirm" and value is not None:
                from .schema_modes import EVIDENCE_FIELDS

                if (field != "schema_candidate_evaluations" or not isinstance(value, dict)
                        or set(value) != {"evidence_field", "evidence_index"}
                        or value["evidence_field"] not in EVIDENCE_FIELDS):
                    raise ApiValidationError("请选择一条图式证据", field="value")
                key, position = value["evidence_field"], value["evidence_index"]
                entries = signal.get(key)
                if (not isinstance(entries, list) or type(position) is not int or not 0 <= position < len(entries)
                        or not isinstance(entries[position], str) or not entries[position].strip()):
                    raise DomainRevisionConflict("证据内容已变化，请刷新后重试")
                accepted = dict(signal.get("confirmed_evidence") or {})
                # Bind the review to the displayed text as well as its position.
                accepted[key] = {**accepted.get(key, {}), str(position): entries[position]}
                signal["confirmed_evidence"] = accepted
            elif action == "confirm":
                if signal.get("review_status") == "confirmed":
                    raise DomainStateConflict("这条图式内容已经确认")
                signal["review_status"] = "confirmed"
            elif action == "correct":
                assert isinstance(value, dict)
                if field == "schema_mode_signals":
                    try:
                        mode = SchemaMode(str(value.get("mode") or signal.get("mode") or ""))
                        coping = CopingStyle(str(value.get("coping_style") or signal.get("coping_style") or ""))
                    except ValueError as error:
                        raise ApiValidationError("请选择已有图式模式和应对方式", field="value") from error
                    signal.update(mode=mode.value, coping_style=coping.value)
                else:
                    decision = str(value.get("decision") or signal.get("decision") or "keep")
                    reason = str(value.get("reason") or "").strip()
                    if decision not in {"keep", "downweight", "block_promotion"} or len(reason) > 500:
                        raise ApiValidationError("候选评估的决策或理由无效", field="value")
                    signal.update(decision=decision, reason=reason)
                signal["review_status"] = "confirmed"
            else:
                signal["review_status"] = "withdrawn"
            updated = EventMemory.model_validate(event.model_copy(update={
                field: signals,
                "revision_history": [*event.revision_history, event_revision_snapshot(event)][-20:],
                "updated_at": event.updated_at if action == "confirm" else utc_now(),
            }).model_dump(mode="python"))
            saved = repository.save_memory(updated)
            record_event_field_review(repository, event, saved, publication, str(payload["command_id"]))
            invalidations = self._event_field_invalidations(repository, event, saved, action)
            return ({"event_id": event.id, "field": field, "signal_index": index,
                     "action": action, "review_status": signal.get("review_status", "pending"),
                     **({"confirmed_evidence": signal["confirmed_evidence"]} if action == "confirm" and value else {})},
                    saved, invalidations, "event_schema_l2_review", "event_revision")

        label = "schema-mode" if field == "schema_mode_signals" else "schema-evaluation"
        return self._run_event_command(event_id, payload, "event.schema_l2_review", operation,
            subject_id=f"{label}:{event_id}:{index}")

    def review_event_emotion_chain(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Review one source-level response chain independently of its event."""
        index = payload.get("chain_index")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ApiValidationError("单次反应链位置无效", field="chain_index")
        action = str(payload.get("action") or "")
        if action not in {"confirm", "correct", "withdraw"}:
            raise ApiValidationError("单次反应链操作无效", field="action")
        value = payload.get("value")
        keys = ("trigger", "thought", "emotion", "behavior", "outcome")
        if action == "correct":
            if not isinstance(value, dict) or set(value) != set(keys):
                raise ApiValidationError("请填写五段反应链", field="value")
            if any(not isinstance(value[key], str) or len(value[key].strip()) > 500 for key in keys):
                raise ApiValidationError("每段反应链最多 500 字", field="value")
            if not any(value[key].strip() for key in keys):
                raise ApiValidationError("至少填写一段反应链", field="value")

        def operation(repository: Any, event: EventMemory) -> tuple[dict[str, Any], EventMemory, list[dict[str, Any]], str, str]:
            from .dsh_publication import event_field_publication_for, record_event_field_review

            publication = event_field_publication_for(repository, event, action)
            if publication is None:
                raise DomainStateConflict("来源事件已失效，请刷新")
            if event.status in {EventStatus.RETIRED, EventStatus.DISCARDED}:
                raise DomainStateConflict("来源事件已停用，不能审核单次反应链")
            if index >= len(event.emotion_chains):
                raise DomainRevisionConflict("单次反应链已变化，请刷新后重试")
            chains = [chain.model_copy() for chain in event.emotion_chains]
            reviews = dict(event.emotion_chain_reviews)
            old_key = emotion_chain_review_key(chains[index])
            if action == "confirm":
                if reviews.get(old_key) == "confirmed":
                    raise DomainStateConflict("这条单次反应链已经确认")
                reviews[old_key] = "confirmed"
            elif action == "correct":
                reviews.pop(old_key, None)
                chains[index] = EmotionChain(**{key: value[key].strip() or None for key in keys})
                reviews[emotion_chain_review_key(chains[index])] = "confirmed"
            else:
                reviews.pop(old_key, None)
                chains.pop(index)
            updated = EventMemory.model_validate(event.model_copy(update={
                "emotion_chains": chains,
                "emotion_chain_reviews": reviews,
                "revision_history": [*event.revision_history, event_revision_snapshot(event)][-20:],
                "updated_at": event.updated_at if action == "confirm" else utc_now(),
            }).model_dump(mode="python"))
            saved = repository.save_memory(updated)
            record_event_field_review(repository, event, saved, publication, str(payload["command_id"]))
            invalidations = self._event_field_invalidations(repository, event, saved, action)
            return ({"event_id": event.id, "chain_index": index, "action": action,
                     "review_status": "withdrawn" if action == "withdraw" else "confirmed"},
                    saved, invalidations, "event_emotion_chain_review", "event_revision")

        return self._run_event_command(event_id, payload, "event.emotion_chain_review", operation,
            subject_id=f"emotion-chain:{event_id}:{index}")

    def confirm_event(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        decision = InsightDecision(payload.get("decision"))
        current = self.repository.get_memory(event_id)
        if isinstance(current, EventMemory) and is_source_archive(current):
            return self._legacy_confirm_event(event_id, payload)

        def operation(repository: Any, event: EventMemory) -> tuple[dict[str, Any], EventMemory, list[dict[str, Any]], str, str]:
            if event.status not in {EventStatus.PENDING, EventStatus.NEEDS_REVIEW, EventStatus.ENRICHING}:
                raise DomainStateConflict("这条事件已经处理过，不能重复审批")
            feedback = str(payload.get("feedback_text", ""))[:4000].strip()
            accepted = decision == InsightDecision.YES
            updated = event.model_copy(
                update={
                    "status": EventStatus.ACTIVE if accepted else EventStatus.RETIRED,
                    "verification_status": (
                        VerificationStatus.USER_CONFIRMED if accepted else VerificationStatus.REJECTED
                    ),
                    "updated_at": utc_now(),
                }
            )
            mentions, updated_mentions, edges = self.identity_workflow.plan_event_verification(
                updated,
                accepted=accepted,
                repository=repository,
            )
            saved = repository.save_memory(updated)
            self._save_identity_plan(repository, mentions, updated_mentions, edges)
            invalidations = (
                self._event_invalidations(
                    repository,
                    saved,
                    reason="event_rejected",
                )
                if not accepted
                else []
            )
            return (
                {"event": _serialize(saved), "decision": decision.value},
                saved,
                invalidations,
                "event_review",
                "event_rejected" if not accepted else "event_confirmed",
            )

        return self._run_event_command(event_id, payload, "event.confirm", operation)

    def retire_event(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        current = self.repository.get_memory(event_id)
        if isinstance(current, EventMemory) and is_source_archive(current):
            return self._legacy_retire_event(event_id, payload)
        return self._retire_event(event_id, payload, withdraw_extraction=False)

    def withdraw_extracted_event(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._retire_event(event_id, payload, withdraw_extraction=True)

    def _retire_event(
        self, event_id: str, payload: dict[str, Any], *, withdraw_extraction: bool
    ) -> dict[str, Any]:
        def operation(repository: Any, event: EventMemory) -> tuple[Any, ...]:
            if event.status in {EventStatus.RETIRED, EventStatus.DISCARDED}:
                raise DomainStateConflict("事件已经停用，历史记录仍保留")
            if is_source_archive(event) or event.status == EventStatus.ARCHIVED:
                raise DomainStateConflict("原始档案不能通过事件删除")
            changes: dict[str, Any] = {"status": EventStatus.RETIRED, "updated_at": utc_now()}
            if withdraw_extraction:
                from .dsh_publication import withdrawal_publication_for

                if withdrawal_publication_for(repository, event) is None:
                    raise DomainStateConflict("没有可删除的事件提取结果，请刷新")
                changes.update(verification_status=VerificationStatus.REJECTED, user_verified=False)
            retired = event.model_copy(update=changes)
            edges = self.identity_workflow.plan_event_lifecycle(retired, repository=repository)
            saved = repository.save_memory(retired)
            self._save_identity_plan(repository, [], [], edges)
            invalidations = self._event_invalidations(
                repository, saved, reason="event_retired", freeze_insights=not withdraw_extraction
            )
            if withdraw_extraction:
                retired_ids = retire_exclusive_event_extractions(repository, saved)
                invalidations.append({"kind": "event_l1", "entity_ids": retired_ids})
            message = "已删除事件及其专属 L1 内容" if withdraw_extraction else "事件已停用，历史记录仍保留"
            return (
                {"event": _serialize(saved), "message": message},
                saved,
                invalidations,
                "event_lifecycle",
                "event_retired",
            )

        command_type = "event.withdraw_extraction" if withdraw_extraction else "event.retire"
        return self._run_event_command(event_id, payload, command_type, operation)

    def restore_event(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        def operation(repository: Any, event: EventMemory) -> tuple[dict[str, Any], EventMemory, list[dict[str, Any]], str, str]:
            if event.status != EventStatus.RETIRED or event.verification_status == VerificationStatus.REJECTED:
                raise DomainStateConflict("只有主动停用且未被拒绝的事件可以恢复使用")
            restored = event.model_copy(
                update={
                    "status": EventStatus.REVISED if event.revision_history else EventStatus.ACTIVE,
                    "updated_at": utc_now(),
                }
            )
            edges = self.identity_workflow.plan_event_lifecycle(restored, repository=repository)
            saved = repository.save_memory(restored)
            self._save_identity_plan(repository, [], [], edges)
            invalidations = self._event_invalidations(
                repository,
                saved,
                reason="event_restored",
                pattern_only=True,
            )
            return (
                {"event": _serialize(saved), "message": "事件已恢复使用，相关理解待更新"},
                saved,
                invalidations,
                "event_lifecycle",
                "event_restored",
            )

        return self._run_event_command(event_id, payload, "event.restore", operation)

    def undo_event_update(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        current = self.repository.get_memory(event_id)
        if isinstance(current, EventMemory) and is_source_archive(current):
            return self._legacy_undo_event_update(event_id, payload)
        legacy_identity_undo = bool(
            isinstance(current, EventMemory)
            and current.revision_history
            and current.revision_history[-1].identity_input_included
        )

        def operation(repository: Any, event: EventMemory) -> tuple[dict[str, Any], EventMemory, list[dict[str, Any]], str, str]:
            if event.status not in {EventStatus.PENDING, EventStatus.NEEDS_REVIEW, EventStatus.ACTIVE, EventStatus.REVISED}:
                raise DomainStateConflict("事件不存在或当前不可修改")
            if not event.revision_history:
                raise DomainStateConflict("这条事件没有可撤销的修改")
            previous = event.revision_history[-1]
            restored = restore_event_revision(event, previous)
            if previous.identity_input_included:
                restored = prepare_identity_event(
                    restored,
                    previous.person_mentions_payload,
                )
            saved = repository.save_memory(restored)
            invalidations = self._event_invalidations(
                repository,
                saved,
                reason="event_undo",
                pattern_only=True,
            )
            return (
                {"event": _serialize(saved), "message": "已撤销上一次事件修改"},
                saved,
                invalidations,
                "event_revision",
                "event_undo",
            )

        response = self._run_event_command(event_id, payload, "event.undo", operation)
        saved = self.repository.get_memory(event_id)
        if isinstance(saved, EventMemory) and legacy_identity_undo:
            try:
                self.process_event_person_mentions(saved, None, source="event_undo")
            except Exception:
                traceback.print_exc()
        return response

    def propose_insight_links(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Generate explainable pending pattern candidates through PatternWorkflow."""

        return self.pattern_workflow.propose_insight_links(payload)

    def _propose_insight_links_impl(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Compatibility alias; PatternWorkflow owns the implementation."""

        return self.pattern_workflow._propose_insight_links_impl(payload)
    def discard_pattern_insight_candidates(self, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        discarded = 0
        reset_edges = 0
        for item in self.repository.list_memories(user_id, MemoryType.DIALOGUE_INSIGHT):
            if not isinstance(item, DialogueInsight):
                continue
            if item.payload_kind not in {InsightPayloadKind.PATTERN, InsightPayloadKind.EDGE}:
                continue
            if item.status not in {DialogueInsightStatus.PENDING, DialogueInsightStatus.EDITING}:
                continue
            self.repository.confirm_insight(
                item.id,
                user_id,
                InsightDecision.NO,
                "批量清理自动生成的模式候选，稍后用更高质量的候选重新生成。",
                synchronize_pattern_edges=True,
            )
            for edge in self._promote_pattern_edges(item, InsightDecision.NO):
                self.repository.save_edge(
                    edge.model_copy(
                        update={
                            "status": EdgeStatus.RETIRED,
                            "properties": {
                                **edge.properties,
                                "reset_reason": "cleared_for_pattern_generation_retry",
                            },
                            "updated_at": utc_now(),
                        }
                    )
                )
                reset_edges += 1
            discarded += 1
        return {
            "discarded_count": discarded,
            "reset_edge_count": reset_edges,
            "message": f"已清理 {discarded} 条模式候选，已重置 {reset_edges} 条事件关联，可重新生成",
        }

    def privacy_preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        if not str(payload.get("content") or "").strip():
            raise ApiValidationError("请输入要预览的内容", field="content", code="required")
        text = _required_text(payload, "content", 12000, label="要预览的内容")
        sensitivity = SensitivityLevel(payload.get("sensitivity", "normal"))
        settings = self.repository.privacy_settings(user_id)
        preview = preview_outbound(
            text,
            sensitivity,
            network_enabled=settings.network_enabled,
            explicit_consent=bool(payload.get("explicit_consent", False)),
            allow_raw_source=settings.allow_raw_source,
            known_names=[str(item) for item in payload.get("known_names", [])][:20],
        )
        blocked_reasons = list(preview.blocked_reasons)
        config = load_model_config()
        if not config.configured:
            blocked_reasons.append("模型尚未完成本地配置")
        if not settings.model_enabled:
            blocked_reasons.append("模型使用开关未开启")
        blocked_reasons = _unique_texts(blocked_reasons)
        self.repository.write_outbound_audit(
            user_id=user_id,
            purpose="model_payload_preview",
            payload_sha256=preview.payload_sha256,
            redactions=preview.redactions,
            approved=preview.allowed,
            blocked_reason="；".join(preview.blocked_reasons) or None,
        )
        return {
            **asdict(preview),
            "allowed": not blocked_reasons,
            "blocked_reasons": blocked_reasons,
            "runtime_capabilities": self.runtime_capabilities(
                user_id,
                sensitivity=sensitivity,
                explicit_consent=bool(payload.get("explicit_consent", False)),
            ),
        }

    def update_model_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        return save_model_settings(payload)

    def get_model_settings(self) -> dict[str, Any]:
        return model_settings_snapshot()

    def test_model_connection(self, payload: dict[str, Any]) -> dict[str, Any]:
        kind = payload.get("kind")
        if kind not in ("extraction", "embedding"):
            raise ValueError("请选择要测试的模型连接")
        changes = model_settings_changes(payload)
        shared = load_model_config()
        base_url = changes.get("PSY_LLM_BASE_URL", shared.base_url)
        provider = changes.get("PSY_LLM_PROVIDER", shared.provider)
        api_key = changes.get("PSY_SILICONFLOW_API_KEY")
        if not api_key:
            if base_url != shared.base_url:
                raise ValueError("API 地址已更换，请输入对应的密钥再测试")
            if not shared.api_key_present:
                raise ValueError("请先填写 API 密钥")
            api_key = shared.openai_compatible_kwargs()["api_key"]

        if kind == "embedding":
            config = self.embedding_service.refresh_managed_config()
            dimensions = (payload["embedding_dimensions"]
                          if "embedding_dimensions" in payload else config.dimensions)
            config = replace(
                config, provider=provider, base_url=base_url, dimensions=dimensions,
                model=changes.get("PSY_EMBEDDING_MODEL", config.model),
            )
            try:
                [vector] = OpenAICompatibleEmbeddingClient().embed(
                    ["这是用于检查向量连接的示例句子。"], config, api_key=api_key,
                )
                if not vector or not all(isfinite(value) for value in vector):
                    raise ValueError("无效向量")
            except (ValueError, RuntimeError, OSError):
                raise ValueError("向量连接测试失败，请核对 API 地址、模型 ID、维度和密钥权限") from None
            if dimensions is not None and len(vector) != dimensions:
                raise ValueError(f"向量返回了 {len(vector)} 维，请调整维度后重试")
            return {"kind": kind, "model": config.model, "dimensions": len(vector)}

        extraction = load_extraction_model_config()
        config = replace(
            extraction, provider=provider, base_url=base_url, enable_thinking=False,
            max_tokens=128, model=changes.get("PSY_EXTRACTION_LLM_MODEL", extraction.model),
        )
        try:
            _call_chat_completions(
                config, [{"role": "user", "content": '连接测试。请返回 JSON {"ok":true}。'}],
                api_key=api_key, timeout_seconds=30,
            )
        except (ValueError, RuntimeError, OSError):
            raise ValueError("提取连接测试失败，请核对 API 地址、模型 ID 和密钥权限") from None
        return {"kind": kind, "model": config.model}

    def review_source_chunk(self, chunk_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        node = self.repository.get_memory(chunk_id)
        user_id = _required_text(payload, "user_id", 100)
        if not isinstance(node, EventMemory) or node.user_id != user_id or not _is_source_chunk(node):
            raise ValueError("原始片段不存在")
        result = self._correct_source_archive(chunk_id, payload)
        return {
            **result,
            "chunk": result["archive"],
        }

    def correct_source_archive(
        self,
        archive_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Correct source material without running extraction or any model call."""

        _required_text(payload, "store_id", 100)
        _required_text(payload, "command_id", 200)
        _required_text(payload, "expected_revision", 200)
        return self._correct_source_archive(archive_id, payload)

    def _correct_source_archive(
        self,
        archive_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Shared source-correction transaction for strict and legacy routes."""

        requested_store = str(payload.get("store_id") or "").strip()
        if requested_store and requested_store != self.repository.store_version_id:
            raise DomainStateConflict("请求记忆库与当前应用范围不一致")

        def operation(
            repository: Any,
            source: EventMemory,
        ) -> tuple[dict[str, Any], EventMemory, list[dict[str, Any]], str, str]:
            if not is_source_archive(source):
                raise DomainStateConflict("这条内容不是原始档案")
            raw_content = payload.get("content", payload.get("summary"))
            content = _required_text(
                {"content": raw_content},
                "content",
                200000,
                label="原始档案内容",
            )
            title = _optional_text(payload.get("title"), 120) or source.title or "未命名片段"
            sensitivity = SensitivityLevel(
                payload.get("sensitivity", source.sensitivity.value)
            )
            date_update_requested = (
                "occurred_at" in payload
                or payload.get("occurred_at_action") == "unknown"
            )
            if payload.get("occurred_at_action") == "unknown":
                occurred_at = None
                occurred_at_raw = source.occurred_at_raw
                occurred_at_status = "missing"
                occurred_at_reason = "用户将发生时间标记为未知"
            elif date_update_requested:
                (
                    occurred_at,
                    occurred_at_raw,
                    occurred_at_status,
                    occurred_at_reason,
                ) = _parse_date_quality(payload.get("occurred_at"))
                if occurred_at_status == "invalid":
                    raise ApiValidationError(
                        occurred_at_reason or "日期格式无法确认",
                        field="occurred_at",
                        code="invalid_date",
                    )
                if occurred_at_status == "future_pending":
                    occurred_at_status = "valid"
                    occurred_at_reason = None
            else:
                occurred_at = source.occurred_at
                occurred_at_raw = source.occurred_at_raw
                occurred_at_status = source.occurred_at_status
                occurred_at_reason = source.occurred_at_reason

            fact_updates: dict[str, Any] = {"what": content}
            if "who" in payload:
                fact_updates["who"] = _string_list(payload.get("who"))[:20]
            for key in ("result", "context", "trigger"):
                if key in payload:
                    fact_updates[key] = _optional_text(payload.get(key), 1_000)
            updated_fact = source.fact.model_copy(update=fact_updates)
            revisions = [
                *source.revision_history,
                event_revision_snapshot(source, identity_input_included=True),
            ][-20:]
            updated = source.model_copy(
                update={
                    "title": title,
                    "summary": content,
                    "fact": updated_fact,
                    "occurred_at": occurred_at,
                    "occurred_at_raw": occurred_at_raw,
                    "occurred_at_status": occurred_at_status,
                    "occurred_at_reason": occurred_at_reason,
                    "sensitivity": sensitivity,
                    "status": (
                        EventStatus.ENRICHING
                        if _is_source_chunk(source)
                        else EventStatus.REVISED
                    ),
                    "origin": MemoryOrigin.EXPLICIT_USER,
                    "verification_status": VerificationStatus.USER_CORRECTED,
                    "user_verified": True,
                    "review_reasons": [],
                    "revision_history": revisions,
                    "updated_at": utc_now(),
                }
            )
            updated = prepare_identity_event(
                updated,
                payload.get("person_mentions")
                if "person_mentions" in payload
                else (
                    [{"mention_text": value} for value in updated_fact.who]
                    if "who" in payload
                    else None
                ),
            )
            saved, duplicate_id = repository.save_source_archive_memory(updated)
            state = repository.source_archive_extraction_state(saved)
            linked_event_ids = sorted(
                {
                    edge.source_id
                    for edge in repository.list_edges(
                        saved.user_id,
                        include_rejected=True,
                        target_id=saved.id,
                        edge_type=EdgeType.DERIVED_FROM,
                    )
                    if edge.properties.get("source") == "chunk_to_event_extraction"
                }
            )
            invalidations = self._event_invalidations(
                repository,
                saved,
                reason="source_revision",
                pattern_only=True,
                apply_state_changes=False,
            )
            if state["status"] in {"pending_reextract", "extracted"}:
                linked_reason = (
                    "source_revision"
                    if state["status"] == "pending_reextract"
                    else "source_revision_restored"
                )
                for linked_event_id in linked_event_ids:
                    linked_event = repository.get_memory(linked_event_id)
                    if isinstance(linked_event, EventMemory):
                        invalidations.extend(
                            self._event_invalidations(
                                repository,
                                linked_event,
                                reason=linked_reason,
                                pattern_only=True,
                                apply_state_changes=False,
                            )
                        )
                        if hasattr(
                            repository,
                            "invalidate_pattern_resource_evidence_transaction",
                        ):
                            repository.invalidate_pattern_resource_evidence_transaction(
                                saved.user_id,
                                linked_event.id,
                                reason=linked_reason,
                            )
            invalidations.append(
                {
                    "kind": "source_extraction",
                    "entity_ids": [saved.id],
                    "reason": "source_revision_changed",
                    "status": state["status"],
                }
            )
            if linked_event_ids and state["status"] in {"pending_reextract", "extracted"}:
                invalidations.append(
                    {
                        "kind": "derived_event",
                        "entity_ids": linked_event_ids,
                        "reason": (
                            "source_revision_changed"
                            if state["status"] == "pending_reextract"
                            else "source_revision_restored"
                        ),
                    }
                )
            archive_payload = source_archive_payload(
                saved,
                extracted_ids={saved.id} if state.get("head") is not None else set(),
                extraction_states={saved.id: state},
            )
            result = {
                "archive": archive_payload,
                "affected_event_ids": linked_event_ids,
                "invalidations": invalidations,
                "message": (
                    "原文已恢复为当前提取版本，无需重新提取"
                    if state["status"] == "extracted"
                    else "原文已保存，现有事件保留为历史并退出 AI 使用"
                    if state["status"] == "pending_reextract"
                    else "原始档案已保存"
                ),
            }
            if duplicate_id:
                result["duplicate_id"] = duplicate_id
                result["message"] = "修改后的原文与更早档案重复，已保留最早档案"
            return (
                result,
                saved,
                invalidations,
                "source_revision",
                "source_revision_changed",
            )

        return self._run_event_command(
            archive_id,
            payload,
            "source.correct",
            operation,
        )

    def extraction_chunks(self, user_id: str) -> dict[str, Any]:
        return {"chunks": self.source_archive_workflow.extraction_chunks(user_id)}

    def extraction_chunks_read_only(self, user_id: str) -> dict[str, Any]:
        """List extraction candidates without lazy archive reconciliation writes."""

        return {
            "chunks": self.source_archive_workflow.extraction_chunks(
                user_id,
                reconcile=False,
            )
        }

    def source_archive_management(
        self,
        archive_id: str,
        user_id: str,
        *,
        store_id: str | None = None,
    ) -> dict[str, Any]:
        user_id = str(user_id or "").strip()[:100]
        if not user_id:
            raise ApiValidationError("用户不能为空", field="user_id", code="required")
        if store_id and store_id != self.repository.store_version_id:
            raise DomainStateConflict("请求记忆库与当前应用范围不一致")
        archive = self.repository.get_memory(archive_id)
        if (
            not isinstance(archive, EventMemory)
            or archive.user_id != user_id
            or not is_source_archive(archive)
        ):
            raise DomainNotFoundError("原始档案不存在")

        event_nodes = self.repository.list_memories(user_id, MemoryType.EVENT)
        all_edges = self.repository.list_edges(
            user_id,
            include_rejected=True,
        )
        extracted_ids = extracted_source_archive_ids(all_edges, event_nodes)
        extraction_states = self.repository.source_archive_extraction_states(
            user_id,
            [archive],
        )
        source_targets: dict[str, set[str]] = {}
        for edge in all_edges:
            if edge.edge_type != EdgeType.DERIVED_FROM:
                continue
            source_targets.setdefault(edge.source_id, set()).add(edge.target_id)

        archive_refs = {archive.id}
        if archive.raw_ref:
            matching_archive_ids = {
                node.id
                for node in event_nodes
                if is_source_archive(node) and node.raw_ref == archive.raw_ref
            }
            if matching_archive_ids == {archive.id}:
                archive_refs.add(archive.raw_ref)

        def legacy_match(event: EventMemory) -> bool:
            return bool(
                event.raw_ref
                and any(
                    event.raw_ref.startswith(f"{reference}::event-")
                    for reference in archive_refs
                )
            )

        event_items: list[dict[str, Any]] = []
        for node in event_nodes:
            if not isinstance(node, EventMemory) or is_source_archive(node):
                continue
            targets = source_targets.get(node.id, set())
            belongs = archive.id in targets or (not targets and legacy_match(node))
            if not belongs or node.verification_status == VerificationStatus.REJECTED:
                continue
            if node.status not in {
                EventStatus.PENDING,
                EventStatus.NEEDS_REVIEW,
                EventStatus.ACTIVE,
                EventStatus.REVISED,
                EventStatus.RETIRED,
            }:
                continue
            mentions = self.repository.list_person_mentions(user_id, event_id=node.id)
            current_mentions = [
                mention
                for mention in mentions
                if mention.resolution_status
                not in {
                    PersonMentionResolutionStatus.SUPPRESSED,
                    PersonMentionResolutionStatus.REJECTED,
                    PersonMentionResolutionStatus.RETIRED,
                }
            ]
            event_items.append(
                {
                    "event": _serialize(node),
                    "person_mentions": [
                        {
                            **mention.model_dump(mode="json"),
                            "revision": entity_revision(mention),
                        }
                        for mention in current_mentions
                    ],
                    "capabilities": _source_event_capabilities(node),
                    **self.repository.event_source_projection(user_id, node.id),
                }
            )
        event_items.sort(
            key=lambda item: (
                str(item["event"].get("occurred_at") or ""),
                str(item["event"].get("created_at") or ""),
                str(item["event"].get("id") or ""),
            ),
            reverse=True,
        )
        processing_claims = self.repository.active_source_archive_claims(
            user_id,
            cleanup_expired=False,
        )
        return {
            "store_id": self.repository.store_version_id,
            "archive": source_archive_payload(
                archive,
                extracted_ids=extracted_ids,
                processing_ids=set(processing_claims),
                processing_claims=processing_claims,
                extraction_states=extraction_states,
            ),
            "events": event_items,
        }

    def delete_source_archive(
        self,
        archive_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return self.source_archive_workflow.delete(archive_id, payload)

    def people(self, user_id: str, *, include_ignored: bool = False) -> dict[str, Any]:
        return self.identity_workflow.people(
            user_id,
            include_ignored=include_ignored,
        )

    def person_management(self, person_id: str, user_id: str) -> dict[str, Any]:
        return self.identity_workflow.person_management(person_id, user_id)

    def merge_people_preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.identity_workflow.merge_people_preview(payload)

    def merge_people(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.identity_workflow.merge_people(payload)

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
        return self.identity_workflow.person_identity_review(
            user_id,
            bucket=bucket,
            search=search,
            event_id=event_id,
            limit=limit,
            offset=offset,
            cursor=cursor,
            generation=generation,
        )

    def identity_postprocess_jobs(
        self,
        user_id: str,
        *,
        event_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        return self.identity_workflow.identity_postprocess_jobs(
            user_id,
            event_id=event_id,
            status=status,
            limit=limit,
        )

    def retry_identity_postprocess_job(
        self,
        job_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return self.identity_workflow.retry_identity_postprocess_job(job_id, payload)

    def _person_identity_counts(self, user_id: str) -> dict[str, int]:
        return self.identity_workflow._person_identity_counts(user_id)

    def backfill_person_mentions(self, user_id: str, *, limit: int = 500) -> dict[str, Any]:
        return self.identity_workflow.backfill_person_mentions(user_id, limit=limit)

    def resolve_person_identity_candidate(
        self,
        candidate_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return self.identity_workflow.resolve_person_identity_candidate(candidate_id, payload)

    def ensure_person_identity_candidate(
        self,
        mention_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return self.identity_workflow.ensure_person_identity_candidate(mention_id, payload)

    def reassign_person_mention(
        self,
        mention_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return self.identity_workflow.reassign_person_mention(mention_id, payload)

    def add_person_mention(
        self,
        event_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        store_id = _required_text(payload, "store_id", 160)
        mention_text = _required_text(payload, "mention_text", 160)
        target_mode = str(payload.get("target_mode") or "").strip()
        if target_mode not in {"existing_person", "new_person"}:
            raise ApiValidationError(
                "请选择已有人物或新建人物",
                field="target_mode",
                code="unsupported_value",
            )
        if store_id != self.repository.store_version_id:
            raise DomainStateConflict("请求记忆库与当前应用范围不一致")
        target_person_id: str | None = None
        expected_target_revision: str | None = None
        canonical_name: str | None = None
        if target_mode == "existing_person":
            target_person_id = _required_text(payload, "target_person_id", 160)
            expected_target_revision = _required_text(
                payload,
                "expected_target_person_revision",
                128,
            )
        else:
            canonical_name = _required_text(payload, "canonical_name", 120)
        reason = _optional_text(payload.get("reason"), 500) or "用户补充了事件中的人物"

        def operation(
            repository: Any,
            event: EventMemory,
        ) -> tuple[Any, ...]:
            if is_source_archive(event) or event.status not in {
                EventStatus.PENDING,
                EventStatus.NEEDS_REVIEW,
                EventStatus.ACTIVE,
                EventStatus.REVISED,
            }:
                raise DomainStateConflict("事件当前不可新增人物")
            if target_mode == "existing_person":
                assert target_person_id is not None
                target = repository.get_memory(target_person_id)
                if not isinstance(target, PersonMemory) or target.user_id != user_id:
                    raise DomainNotFoundError("目标人物不存在")
                if target.status != PersonStatus.ACTIVE or target.verification_status not in {
                    VerificationStatus.USER_CONFIRMED,
                    VerificationStatus.USER_CORRECTED,
                }:
                    raise DomainStateConflict("只能选择已确认的活跃人物")
                if entity_revision(target) != expected_target_revision:
                    raise DomainRevisionConflict(
                        details={
                            "latest": {"person": _person_with_revision(target)},
                            "draft": {"target_person_id": target.id},
                        }
                    )
                resolution_status = PersonMentionResolutionStatus.CONFIRMED_LINK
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
                        )
                    ],
                    card_state=PersonCardState.ABSENT,
                    origin=MemoryOrigin.EXPLICIT_USER,
                    verification_status=VerificationStatus.USER_CONFIRMED,
                )
                resolution_status = PersonMentionResolutionStatus.CONFIRMED_NEW

            mention = mention_from_raw(
                user_id=user_id,
                event=event,
                raw={"mention_text": mention_text},
                source="user_event_edit",
            )
            if mention is None:
                raise ApiValidationError(
                    "事件内称呼不能为空",
                    field="mention_text",
                    code="required",
                )
            mention = mention.model_copy(
                update={
                    "confidence": 1.0,
                    "resolution_status": resolution_status,
                    "resolved_person_id": target.id,
                    "suppression_reason": None,
                    "identity_event_version": current_identity_event_version(event),
                    "updated_at": utc_now(),
                }
            )
            existing_mentions = repository.list_person_mentions(
                user_id,
                event_id=event.id,
            )
            existing_edges = repository.list_edges(
                user_id,
                include_rejected=True,
                source_id=event.id,
                edge_type=EdgeType.PARTICIPANT,
            )
            target_before = (
                target.model_dump(mode="json")
                if target_mode == "existing_person"
                else None
            )
            for current in existing_mentions:
                if (
                    current.normalized_text == mention.normalized_text
                    and current.resolved_person_id == target.id
                    and current.resolution_status
                    not in {
                        PersonMentionResolutionStatus.REJECTED,
                        PersonMentionResolutionStatus.RETIRED,
                        PersonMentionResolutionStatus.SUPPRESSED,
                    }
                ):
                    raise DomainStateConflict("事件中已经存在相同人物和称呼")

            if target_mode == "new_person":
                target = target.model_copy(
                    update={
                        "identity_names": [
                            *target.identity_names,
                            IdentityName(
                                value=mention.mention_text,
                                source=IdentityNameSource.EVENT_MENTION,
                                trust=IdentityNameTrust.CONFIRMED,
                                mention_ids=[mention.id],
                            ),
                        ]
                    }
                )
                repository.save_memory(target)
            saved_mention = repository.save_person_mention(mention)
            edges = self.identity_workflow._recompute_participant_edges_for_event(
                event,
                mention_overrides=[saved_mention],
                memory_overrides=[target],
                reason="user_added_person_mention",
                repository=repository,
            )
            saved_edges = [repository.save_edge(edge) for edge in edges]
            invalidations = _person_mention_invalidations(event.id, [target.id])
            result = {
                "mention": _mention_with_revision(saved_mention),
                "person": _person_with_revision(target),
                "edges": [_serialize(edge) for edge in saved_edges],
                "invalidations": invalidations,
                "message": (
                    "已补充人物；人物资料卡尚未创建"
                    if target_mode == "new_person"
                    else "已补充这条事件中的人物"
                ),
            }
            return (
                result,
                event,
                invalidations,
                "person_mention_added",
                reason,
                {
                    "event": event.model_dump(mode="json"),
                    "target_person": target_before,
                    "mentions": [
                        item.model_dump(mode="json") for item in existing_mentions
                    ],
                    "edges": [item.model_dump(mode="json") for item in existing_edges],
                },
            )

        return self._run_event_command(
            event_id,
            payload,
            "person_mention.add",
            operation,
        )

    def retire_person_mention(
        self,
        mention_id: str,
        payload: dict[str, Any],
        *,
        require_publication: bool = False,
    ) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        store_id = _required_text(payload, "store_id", 160)
        event_id = _required_text(payload, "event_id", 160)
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
        expected_identity_event_version = payload.get("expected_identity_event_version")
        if expected_identity_event_version is not None:
            expected_identity_event_version = str(expected_identity_event_version).strip()[:128]
        current_person_id = str(payload.get("current_person_id") or "").strip() or None
        expected_current_person_revision = (
            _required_text(payload, "expected_current_person_revision", 128)
            if current_person_id
            else None
        )
        if store_id != self.repository.store_version_id:
            raise DomainStateConflict("请求记忆库与当前应用范围不一致")
        reason = _optional_text(payload.get("reason"), 500) or "用户移除了事件中的人物关联"

        def operation(
            repository: Any,
            event: EventMemory,
        ) -> tuple[Any, ...]:
            if is_source_archive(event) or event.status not in {
                EventStatus.PENDING,
                EventStatus.NEEDS_REVIEW,
                EventStatus.ACTIVE,
                EventStatus.REVISED,
            }:
                raise DomainStateConflict("事件当前不可移除人物")
            if require_publication:
                from .dsh_publication import withdrawal_publication_for

                if withdrawal_publication_for(repository, event) is None:
                    raise DomainStateConflict("这条人物提及的事件不可删除，请刷新")
            mention = repository.get_person_mention(mention_id)
            if (
                not isinstance(mention, PersonMention)
                or mention.user_id != user_id
                or mention.event_id != event.id
            ):
                raise DomainNotFoundError("人物提及不存在")
            if mention.resolution_status in {
                PersonMentionResolutionStatus.REJECTED,
                PersonMentionResolutionStatus.RETIRED,
            }:
                raise DomainStateConflict("这条人物提及已经退出当前事件")
            if (
                entity_revision(mention) != expected_mention_revision
                or mention.identity_event_version != expected_identity_event_version
            ):
                raise DomainRevisionConflict(
                    details={
                        "latest": {"mention": _mention_with_revision(mention)},
                        "draft": {"mention_id": mention_id, "event_id": event.id},
                    }
                )
            if mention.resolved_person_id != current_person_id:
                raise DomainStateConflict("这条人物提及的当前归属已经改变")

            current_person: PersonMemory | None = None
            if current_person_id:
                node = repository.get_memory(current_person_id)
                if not isinstance(node, PersonMemory) or node.user_id != user_id:
                    raise DomainNotFoundError("当前人物不存在")
                current_person = node
                if entity_revision(node) != expected_current_person_revision:
                    raise DomainRevisionConflict(
                        details={
                            "latest": {"person": _person_with_revision(node)},
                            "draft": {"current_person_id": current_person_id},
                        }
                    )

            now = utc_now()
            updated_mention = mention.model_copy(
                update={
                    "resolution_status": PersonMentionResolutionStatus.RETIRED,
                    "resolved_person_id": None,
                    "suppression_reason": "user_retired_event_mention",
                    "updated_at": now,
                }
            )
            all_mentions = repository.list_person_mentions(user_id)
            mention_by_id = {item.id: item for item in all_mentions}
            mention_by_id[updated_mention.id] = updated_mention
            current_candidates = repository.list_person_identity_candidates(user_id)
            relevant_candidates = [
                candidate
                for candidate in current_candidates
                if mention.id in candidate.mention_ids
            ]
            existing_edges = repository.list_edges(
                user_id,
                include_rejected=True,
                source_id=event.id,
                edge_type=EdgeType.PARTICIPANT,
            )
            candidate_updates: list[PersonIdentityCandidate] = []
            for candidate in current_candidates:
                if mention.id not in candidate.mention_ids or candidate.status not in {
                    PersonIdentityCandidateStatus.PENDING,
                    PersonIdentityCandidateStatus.DEFERRED,
                    PersonIdentityCandidateStatus.SUPPRESSED,
                }:
                    continue
                remaining_ids = [
                    item_id
                    for item_id in candidate.mention_ids
                    if item_id != mention.id
                    and item_id in mention_by_id
                    and mention_by_id[item_id].resolution_status
                    not in {
                        PersonMentionResolutionStatus.REJECTED,
                        PersonMentionResolutionStatus.RETIRED,
                        PersonMentionResolutionStatus.SUPPRESSED,
                    }
                ]
                candidate_updates.append(
                    candidate.model_copy(
                        update={
                            "mention_ids": remaining_ids or list(candidate.mention_ids),
                            "source_event_ids": (
                                sorted(
                                    {
                                        mention_by_id[item_id].event_id
                                        for item_id in remaining_ids
                                    }
                                )
                                if remaining_ids
                                else list(candidate.source_event_ids)
                            ),
                            "status": (
                                candidate.status
                                if remaining_ids
                                else PersonIdentityCandidateStatus.SUPPRESSED
                            ),
                            "updated_at": now,
                        }
                    )
                )

            updated_person = current_person
            if current_person is not None and (
                current_person.card_state == PersonCardState.ABSENT
                and not self.identity_workflow._person_has_other_identity_evidence(
                    user_id,
                    current_person.id,
                    {mention.id},
                    repository=repository,
                )
            ):
                updated_person = current_person.model_copy(
                    update={
                        "status": PersonStatus.ARCHIVED,
                        "archive_reason": PersonArchiveReason.IDENTITY_REOPENED_WITHOUT_EVIDENCE,
                        "archived_at": now,
                        "updated_at": now,
                    }
                )

            saved_mention = repository.save_person_mention(updated_mention)
            saved_candidates = [
                repository.save_person_identity_candidate(candidate)
                for candidate in candidate_updates
            ]
            if updated_person is not None and updated_person != current_person:
                repository.save_memory(updated_person)
            edges = self.identity_workflow._recompute_participant_edges_for_event(
                event,
                mention_overrides=[saved_mention],
                candidate_overrides=saved_candidates,
                memory_overrides=[updated_person] if updated_person is not None else None,
                reason="user_retired_person_mention",
                repository=repository,
            )
            saved_edges = [repository.save_edge(edge) for edge in edges]
            person_ids = [current_person.id] if current_person is not None else []
            invalidations = _person_mention_invalidations(event.id, person_ids)
            result = {
                "mention": _mention_with_revision(saved_mention),
                "old_person": (
                    _person_with_revision(updated_person)
                    if updated_person is not None
                    else None
                ),
                "candidates": [
                    candidate.model_dump(mode="json") for candidate in saved_candidates
                ],
                "edges": [_serialize(edge) for edge in saved_edges],
                "invalidations": invalidations,
                "message": "已移除这条事件中的人物关联；原文和历史仍保留",
            }
            return (
                result,
                event,
                invalidations,
                "person_mention_retired",
                reason,
                {
                    "event": event.model_dump(mode="json"),
                    "mention": mention.model_dump(mode="json"),
                    "current_person": (
                        current_person.model_dump(mode="json")
                        if current_person is not None
                        else None
                    ),
                    "candidates": [
                        candidate.model_dump(mode="json")
                        for candidate in relevant_candidates
                    ],
                    "edges": [item.model_dump(mode="json") for item in existing_edges],
                },
            )

        return self._run_event_command(
            event_id,
            payload,
            "person_mention.retire",
            operation,
            subject_id=mention_id,
        )

    def resolve_person_identity_candidates(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.identity_workflow.resolve_person_identity_candidates(payload)

    def process_event_person_mentions(
        self,
        event: EventMemory,
        raw_mentions: Any = None,
        *,
        source: str = "event_extraction",
    ) -> dict[str, Any]:
        return self.identity_workflow.process_event_person_mentions(
            event,
            raw_mentions,
            source=source,
        )

    def _build_identity_candidate(
        self,
        *,
        mention: PersonMention,
        kind: PersonIdentityCandidateKind,
        suggested_person_id: str | None = None,
        possible_person_ids: list[str] | None = None,
        evidence: list[str] | None = None,
        conflicts: list[str] | None = None,
    ) -> PersonIdentityCandidate | None:
        return self.identity_workflow._build_identity_candidate(
            mention=mention,
            kind=kind,
            suggested_person_id=suggested_person_id,
            possible_person_ids=possible_person_ids,
            evidence=evidence,
            conflicts=conflicts,
        )

    def _save_participant_edge(
        self,
        event: EventMemory,
        person: PersonMemory,
        *,
        status: EdgeStatus,
        source: str,
    ) -> Edge:
        return self.identity_workflow._save_participant_edge(
            event,
            person,
            status=status,
            source=source,
        )

    def person_network_draft(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.identity_workflow.person_network_draft(payload)

    def organize_person_network(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.identity_workflow.organize_person_network(payload)

    def unlink_person_event(
        self,
        person_id: str,
        event_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return self.identity_workflow.unlink_person_event(person_id, event_id, payload)

    def commit_person_network(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.identity_workflow.commit_person_network(payload)

    def update_person(self, person_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.identity_workflow.update_person(person_id, payload)

    def save_person_card(self, person_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.identity_workflow.save_person_card(person_id, payload)

    def ignore_person(self, person_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.identity_workflow.ignore_person(person_id, payload)

    def person_insight_draft(self, person_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.identity_workflow.person_insight_draft(person_id, payload)

    def profile(self, user_id: str) -> dict[str, Any]:
        return self.profile_workflow.profile(user_id)

    def understanding_update_status(
        self,
        user_id: str,
        *,
        store_id: str,
    ) -> dict[str, Any]:
        self.repository.ensure_current_extraction_update_requirements(user_id)
        config = self.embedding_service.refresh_managed_config()
        profile = self.outbound_gateway.policy_profile(user_id, model_config=config)
        return {**self.understanding_update_workflow.status(user_id, store_id=store_id,
                                                             task_kinds=L2_TASK_ORDER),
                "confirmed_event_count": self._l2_confirmed_event_count(user_id),
                "embedding": {
                    "enabled": config.enabled,
                    "configured": config.configured,
                    "available": config.connected and profile.allow_raw_source and not profile.blocked_reasons(
                        SensitivityLevel.NORMAL
                    ),
                }}

    def _l2_confirmed_event_count(self, user_id: str) -> int:
        return sum(1 for item in self.repository.list_memories(user_id, MemoryType.EVENT)
                   if isinstance(item, EventMemory) and evaluate(item, EligibilityPurpose.AGGREGATE,
                       user_id=user_id, repository=self.repository).sendable)

    def run_understanding_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._l2_confirmed_event_count(str(payload.get("user_id") or "")) == 0:
            raise DomainStateConflict("请先在「记忆」页确认事件，再整理 L2 长期记忆")
        self.repository.ensure_current_extraction_update_requirements(
            str(payload.get("user_id") or ""),
        )
        return self.understanding_update_workflow.run(payload, task_kinds=L2_TASK_ORDER)

    def run_understanding_update_stream(
        self,
        payload: dict[str, Any],
        emit: Any,
    ) -> dict[str, Any]:
        if self._l2_confirmed_event_count(str(payload.get("user_id") or "")) == 0:
            raise DomainStateConflict("请先在「记忆」页确认事件，再整理 L2 长期记忆")
        self.repository.ensure_current_extraction_update_requirements(
            str(payload.get("user_id") or ""),
        )
        return self.understanding_update_workflow.run_stream(payload, emit,
                                                              task_kinds=L2_TASK_ORDER)

    def get_understanding_update_operation(
        self,
        operation_id: str,
        user_id: str,
        *,
        store_id: str,
    ) -> dict[str, Any]:
        operation = self.understanding_update_workflow.get_operation(
            operation_id,
            user_id,
            store_id=store_id,
        )
        if operation is None:
            raise KeyError("理解更新操作不存在")
        return {"operation": operation}

    def _assert_l2_update_scope(self, operation_id: str, payload: dict[str, Any]) -> None:
        if payload.get('task_scope') == 'l2':
            operation = self.understanding_update_workflow.get_operation(
                operation_id, str(payload.get('user_id') or ''),
                store_id=str(payload.get('store_id') or ''),
            )
            if operation and any(item['task_kind'] not in L2_TASK_ORDER
                                 for item in operation['subtasks']):
                raise DomainStateConflict('旧版整理任务包含画像步骤，请先停止该任务，再开始 L2 整理')

    def retry_understanding_update(
        self,
        operation_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        self._assert_l2_update_scope(operation_id, payload)
        return self.understanding_update_workflow.retry(operation_id, payload)

    def retry_understanding_update_stream(
        self,
        operation_id: str,
        payload: dict[str, Any],
        emit: Any,
    ) -> dict[str, Any]:
        self._assert_l2_update_scope(operation_id, payload)
        return self.understanding_update_workflow.retry_stream(
            operation_id,
            payload,
            emit,
        )

    def cancel_understanding_update(
        self,
        operation_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return self.understanding_update_workflow.cancel(operation_id, payload)

    def profile_draft(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.profile_workflow.profile_draft(payload)

    def profile_commit(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Commit profile candidates through the shared atomic review seam."""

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
                review_payload = {
                    "user_id": user_id,
                    "action": action.value,
                    "feedback_text": edited_claim,
                    "edited_claim": edited_claim,
                }
                if raw.get("idempotency_key"):
                    review_payload["idempotency_key"] = raw["idempotency_key"]
                if "source_memory_ids" in raw:
                    review_payload["source_memory_ids"] = raw["source_memory_ids"]
                if "evidence_event_ids" in raw:
                    review_payload["evidence_event_ids"] = raw["evidence_event_ids"]
                committed = self.confirm_insight(insight_id, review_payload)
                results.append({"ok": True, "insight_id": insight_id, **committed})
            except ProfileEvidenceStaleError:
                raise
            except (KeyError, ValueError) as exc:
                results.append({"ok": False, "insight_id": insight_id, "error": str(exc)})
        return {
            "results": results,
            "succeeded_count": sum(1 for item in results if item.get("ok")),
        }

    def save_manual_profile_claim(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.profile_workflow.save_manual_profile_claim(payload)

    def update_profile_claim(self, claim_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.profile_workflow.update_profile_claim(claim_id, payload)

    def undo_profile_claim(self, claim_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.profile_workflow.undo_profile_claim(claim_id, payload)

    def retire_profile_claim(self, claim_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.profile_workflow.retire_profile_claim(claim_id, payload)



    def run_chunk_extraction(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.extraction_workflow.run_chunk_extraction(payload)

    def create_extraction_draft(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.extraction_workflow.create_extraction_draft(payload)

    def commit_extraction_draft(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.extraction_workflow.commit_extraction_draft(payload)

    def run_chunk_extraction_stream(
        self,
        payload: dict[str, Any],
        emit: Any,
    ) -> dict[str, Any]:
        return self.extraction_workflow.run_chunk_extraction_stream(payload, emit)

    def list_extraction_operations(
        self,
        user_id: str,
        *,
        store_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        operations = self.repository.list_extraction_operations(
            user_id,
            store_id=store_id or self.repository.store_version_id,
            status=status,
            limit=limit,
        )
        return {
            "operations": [operation_public_payload(item, include_sources=True) for item in operations]
        }

    def get_extraction_operation(
        self,
        operation_id: str,
        user_id: str,
        *,
        store_id: str | None = None,
    ) -> dict[str, Any]:
        operation = self.repository.get_extraction_operation(
            operation_id,
            user_id,
            store_id=store_id or self.repository.store_version_id,
        )
        if operation is None:
            raise OperationNotFoundError()
        return {"operation": operation_public_payload(operation, include_sources=True)}


    def seed_demo(self, user_id: str = DEFAULT_USER_ID) -> None:
        existing = self.repository.list_memories(user_id)
        if existing:
            self._backfill_traceable_edges(user_id, existing)
            return

        older = self.repository.save_memory(
            EventMemory(
                user_id=user_id,
                title="第一次进入实习团队",
                summary="刚进入实习团队时很怕被评价，在得到耐心回应后逐渐安心。",
                fact=EventFact(what="第一次进入陌生的实习团队", context="新环境、被评价"),
                emotion_basic=["害怕", "羞耻"],
                user_verified=True,
            )
        )
        current = self.repository.save_memory(
            EventMemory(
                user_id=user_id,
                title="入职后的第一次汇报",
                summary="第一次工作汇报收到修改意见，感到紧张和挫败，很想证明自己。",
                fact=EventFact(what="第一次工作汇报收到修改意见", context="新工作、被评价"),
                emotion_basic=["紧张", "挫败"],
                user_verified=True,
            )
        )
        insight = self.repository.save_memory(
            DialogueInsight(
                user_id=user_id,
                payload_kind=InsightPayloadKind.PATTERN,
                content=(
                    "进入新环境并受到评价时，你可能会先怀疑自己，"
                    "再通过过度准备来证明价值。这条理解贴近你吗？"
                ),
                source_event_ids=[older.id, current.id],
            )
        )
        self.repository.save_edge(
            Edge(
                user_id=user_id,
                source_id=older.id,
                target_id=current.id,
                edge_type=EdgeType.SAME_PATTERN,
                status=EdgeStatus.PROPOSED,
                confidence=0.78,
                properties={"label": "相似情境：新环境与被评价"},
            )
        )
        for event in (older, current):
            self.repository.save_edge(
                Edge(
                    user_id=user_id,
                    source_id=insight.id,
                    target_id=event.id,
                    edge_type=EdgeType.DERIVED_FROM,
                    status=EdgeStatus.CONFIRMED,
                )
            )

    def _save_imported_event(
        self,
        *,
        user_id: str,
        title: str,
        content: str,
        sensitivity: SensitivityLevel,
        raw_ref: str,
        occurred_at: datetime | None = None,
        occurred_at_raw: str | None = None,
        occurred_at_status: str = "missing",
        occurred_at_reason: str | None = None,
    ) -> SourceArchiveWrite:
        text = normalize_source_archive_text(content)
        review_reasons = _source_review_reasons(text, sensitivity)
        return self.source_archive_workflow.save(
            EventMemory(
                user_id=user_id,
                title=_truncate(title, 120),
                summary=text,
                fact=EventFact(what=text),
                source=SourceType.MANUAL,
                occurred_at=occurred_at,
                occurred_at_raw=occurred_at_raw,
                occurred_at_status=occurred_at_status,
                occurred_at_reason=occurred_at_reason,
                sensitivity=sensitivity,
                raw_ref=raw_ref,
                status=EventStatus.DRAFT,
                origin=MemoryOrigin.EXPLICIT_USER,
                verification_status=VerificationStatus.UNREVIEWED
                if review_reasons
                else VerificationStatus.USER_CONFIRMED,
                review_reasons=review_reasons,
            )
        )

    def _import_markdown_events(
        self,
        user_id: str,
        filename: str,
        content: str,
        sensitivity: SensitivityLevel,
        *,
        uploaded_file: bool = False,
    ) -> list[SourceArchiveWrite]:
        imported: list[SourceArchiveWrite] = []
        upload_title = _file_stem(filename) if uploaded_file else None
        for index, chunk in enumerate(_markdown_chunks(content, upload_title=upload_title), start=1):
            title = chunk["title"]
            date_prefix = re.fullmatch(r"(\d{4}(?:-\d{2}){0,2})[ \t]+-[ \t]+(.+)", title) if uploaded_file else None
            date_value = date_prefix[1] if date_prefix else _date_text_from_title(title)
            occurred_at, occurred_at_raw, occurred_at_status, occurred_at_reason = _parse_date_quality(date_value)
            if date_prefix:
                title = date_prefix[2]
                if len(date_prefix[1]) < 10:
                    occurred_at_status = "missing"
                    occurred_at_reason = "只提供了年份或年月"
            imported.append(
                self._save_imported_event(
                    user_id=user_id,
                    title=title,
                    content=chunk["content"],
                    sensitivity=sensitivity,
                    raw_ref=f"{filename}#chunk-{index}",
                    occurred_at=occurred_at,
                    occurred_at_raw=occurred_at_raw,
                    occurred_at_status=occurred_at_status,
                    occurred_at_reason=occurred_at_reason,
                )
            )
        return imported

    def _import_json_events(
        self,
        user_id: str,
        filename: str,
        content: str,
        sensitivity: SensitivityLevel,
    ) -> list[SourceArchiveWrite]:
        try:
            payload = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON 解析失败：{exc.msg}") from exc

        if isinstance(payload, list):
            items = [item for item in payload if isinstance(item, dict)]
        elif isinstance(payload, dict) and isinstance(payload.get("events"), list):
            items = [item for item in payload["events"] if isinstance(item, dict)]
        elif isinstance(payload, dict):
            items = [payload]
        else:
            raise ValueError("JSON 必须是对象、对象数组，或包含 events 数组")

        if not items:
            raise ValueError("JSON 中没有可导入的事件对象")
        if len(items) > 50:
            raise ValueError("单次最多导入 50 条 JSON 记录")

        imported: list[SourceArchiveWrite] = []
        for index, item in enumerate(items, start=1):
            text = self._json_event_content(item)
            title = str(
                item.get("title")
                or item.get("summary")
                or f"{_file_stem(filename)} #{index}"
            )
            occurred_at, occurred_at_raw, occurred_at_status, occurred_at_reason = _parse_date_quality(
                item.get("occurred_at") or item.get("date") or item.get("time")
            )
            imported.append(
                self._save_imported_event(
                    user_id=user_id,
                    title=title,
                    content=text,
                    sensitivity=sensitivity,
                    raw_ref=f"{filename}#chunk-{index}",
                    occurred_at=occurred_at,
                    occurred_at_raw=occurred_at_raw,
                    occurred_at_status=occurred_at_status,
                    occurred_at_reason=occurred_at_reason,
                )
            )
        return imported

    def _backfill_traceable_edges(self, user_id: str, memories: list[Any]) -> None:
        # seed_demo is an explicit fixture path. Keep its repair behavior
        # on the same version-scoped reconciler used by the maintenance CLI;
        # ordinary application startup never calls this method.
        self.reconcile_traceable_edges(
            user_id,
            mode="apply",
            store_version_id=self.repository.store_version_id,
        )

    @staticmethod
    def _json_event_content(item: dict[str, Any]) -> str:
        preferred_keys = [
            "content",
            "summary",
            "what",
            "description",
            "text",
            "body",
            "note",
        ]
        for key in preferred_keys:
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return _truncate(json.dumps(item, ensure_ascii=False), 12000)




def _call_chat_completions(
    model_config: Any,
    messages: list[dict[str, str]],
    audit_callback: Any | None = None,
    progress_callback: Any | None = None,
    *,
    api_key: str | None = None,
    timeout_seconds: int = 180,
) -> dict[str, Any]:
    assert_real_adapter_allowed(purpose="Chat adapter")
    kwargs = (
        model_config.openai_compatible_kwargs()
        if api_key is None else {"api_key": api_key, "base_url": model_config.base_url}
    )
    payload = model_config.chat_completions_payload(messages, stream=True, json_mode=True)
    endpoint = f"{kwargs['base_url'].rstrip('/')}/chat/completions"
    message_chars = sum(len(message.get("content", "")) for message in messages)
    input_tokens = max(1, message_chars // 4)
    live_output_limit = live_model_output_token_limit(
        payload.get("max_tokens"),
        input_tokens=input_tokens,
    )
    if live_output_limit is not None:
        payload["max_tokens"] = live_output_limit
    request_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    payload_sha256 = hashlib.sha256(
        request_body
    ).hexdigest()
    print(
        f"[SiliconFlow] request start endpoint={endpoint} model={model_config.model} "
        f"max_tokens={payload.get('max_tokens')} enable_thinking={payload.get('enable_thinking')} "
        f"temperature={payload.get('temperature')} top_p={payload.get('top_p')} "
        f"message_chars={message_chars} payload_sha256={payload_sha256}",
        flush=True,
    )
    if audit_callback:
        audit_callback("start", payload_sha256, f"endpoint={endpoint}; model={model_config.model}")

    request = Request(
        endpoint,
        data=request_body,
        headers={
            "Authorization": f"Bearer {kwargs['api_key']}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    assert_live_model_request_allowed(
        [message.get("content", "") for message in messages],
        estimated_tokens=input_tokens,
        requested_output_tokens=int(payload.get("max_tokens") or 0),
        purpose="chat completion",
    )
    assert_network_target_allowed(endpoint, purpose="chat completion")
    try:
        with urlopen(request, timeout=live_model_timeout_seconds(timeout_seconds)) as response:
            content = _read_chat_completion_stream(response, progress_callback=progress_callback)
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        print(f"[SiliconFlow] request fail http={exc.code} payload_sha256={payload_sha256}", flush=True)
        if audit_callback:
            audit_callback("fail", payload_sha256, f"HTTP {exc.code}: {detail}")
        raise ValueError(f"模型接口返回错误：HTTP {exc.code} {detail}") from exc
    except URLError as exc:
        print(f"[SiliconFlow] request fail url_error={exc.reason} payload_sha256={payload_sha256}", flush=True)
        if audit_callback:
            audit_callback("fail", payload_sha256, f"URL error: {exc.reason}")
        raise ValueError(f"无法连接模型接口：{exc.reason}") from exc
    except TimeoutError as exc:
        print(f"[SiliconFlow] request fail timeout payload_sha256={payload_sha256}", flush=True)
        if audit_callback:
            audit_callback("fail", payload_sha256, "timeout")
        raise ValueError("模型请求超时：请稍后重试，或减少一次选择的片段数量") from exc
    except ValueError as exc:
        print(
            f"[SiliconFlow] stream fail payload_sha256={payload_sha256} detail={exc}",
            flush=True,
        )
        if audit_callback:
            audit_callback("fail", payload_sha256, f"stream failed: {exc}")
        raise
    except OSError as exc:
        print(
            f"[SiliconFlow] stream I/O fail payload_sha256={payload_sha256} detail={exc}",
            flush=True,
        )
        if audit_callback:
            audit_callback("fail", payload_sha256, f"stream I/O failed: {exc}")
        raise ValueError(f"模型流式读取失败：{exc}") from exc

    parsed, parse_succeeded = _parse_provider_json_object_with_status(content)
    if not parse_succeeded:
        print(
            f"[SiliconFlow] response parse fail payload_sha256={payload_sha256}",
            flush=True,
        )
        if audit_callback:
            audit_callback("fail", payload_sha256, "response parse failed")
        raise ValueError("模型响应无法解析为合法JSON对象")

    print(f"[SiliconFlow] request success payload_sha256={payload_sha256}", flush=True)
    if audit_callback:
        audit_callback("success", payload_sha256, "response parsed")
    return parsed


def _read_chat_completion_stream(
    response: Any,
    *,
    progress_callback: Any | None = None,
) -> str:
    chunks: list[str] = []
    event_count = 0
    for raw_line in response:
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line or not line.startswith("data:"):
            continue
        data = line.removeprefix("data:").strip()
        if data == "[DONE]":
            break
        try:
            event = json.loads(data)
        except json.JSONDecodeError as exc:
            raise ValueError("模型流式返回包含无效JSON") from exc
        event_count += 1
        try:
            delta = event["choices"][0].get("delta") or {}
            piece = delta.get("content") or ""
        except (KeyError, IndexError, TypeError):
            piece = ""
        if piece:
            chunks.append(piece)
        if event_count in {1, 10, 50, 100} or event_count % 200 == 0:
            char_count = sum(len(item) for item in chunks)
            print(
                f"[SiliconFlow] stream progress events={event_count} chars={char_count}",
                flush=True,
            )
            if progress_callback:
                progress_callback({"event_count": event_count, "char_count": char_count})
    content = "".join(chunks).strip()
    if not content:
        raise ValueError("模型流式返回为空")
    return content


def parse_provider_json_object(content: str) -> dict[str, Any]:
    """Parse one provider response without imposing a workflow schema."""

    return _parse_provider_json_object_with_status(content)[0]


def _parse_provider_json_object_with_status(
    content: str,
) -> tuple[dict[str, Any], bool]:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return {}, False
    if not isinstance(parsed, dict):
        return {}, False
    return parsed, True


def parse_model_json(content: str) -> dict[str, Any]:
    """Parse a provider response into the top-level extraction contract.

    Providers that do not support ``response_format=json_object`` can still
    return prose or Markdown.  Treat that as an empty extraction rather than
    leaking a free-form ``candidate_insight`` into the event pipeline.
    """

    return _parse_model_json_with_status(content)[0]


def _parse_model_json_with_status(content: str) -> tuple[dict[str, Any], bool]:
    empty = {
        "source_overview": {
            "source_type": "unknown",
            "event_count": 0,
            "boundary_notes": "",
        },
        "chunk_assessments": [],
        "events": [],
    }
    parsed, parse_succeeded = _parse_provider_json_object_with_status(content)
    if not parse_succeeded:
        return empty, False

    raw_events = parsed.get("events")
    if isinstance(raw_events, dict):
        raw_events = [raw_events]
    elif not isinstance(raw_events, list):
        event_keys = {
            "chunk_raw_ref",
            "title",
            "summary",
            "fact",
            "answers",
            "person_mentions",
        }
        raw_events = [parsed] if event_keys.intersection(parsed) else []
    events = [item for item in raw_events if isinstance(item, dict)]
    overview = parsed.get("source_overview")
    overview = overview if isinstance(overview, dict) else {}
    source_type = str(overview.get("source_type") or "unknown").strip()
    if source_type not in {"diary", "voice", "chat", "therapy_review", "manual", "unknown"}:
        source_type = "unknown"
    boundary_notes = str(overview.get("boundary_notes") or "").strip()[:500]
    raw_assessments = parsed.get("chunk_assessments")
    chunk_assessments = (
        [item for item in raw_assessments if isinstance(item, dict)]
        if isinstance(raw_assessments, list)
        else []
    )
    return {
        "source_overview": {
            "source_type": source_type,
            "event_count": len(events),
            "boundary_notes": boundary_notes,
        },
        "chunk_assessments": chunk_assessments,
        "events": events,
        "user_facts": parsed.get("user_facts", []),
    }, True


def _parse_model_json(content: str) -> dict[str, Any]:
    """Backward-compatible private alias for callers outside the adapter."""

    return parse_model_json(content)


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


def _source_event_capabilities(event: EventMemory) -> dict[str, bool]:
    pending = event.status in {EventStatus.PENDING, EventStatus.NEEDS_REVIEW}
    active = event.status in {EventStatus.ACTIVE, EventStatus.REVISED}
    retired = (
        event.status == EventStatus.RETIRED
        and event.verification_status != VerificationStatus.REJECTED
    )
    return {
        "confirm": pending,
        "edit": pending or active,
        "add_person": pending or active,
        "reject": pending,
        "retire": active,
        "restore": retired,
        "undo": bool(event.revision_history) and (pending or active),
    }


def _mention_with_revision(mention: PersonMention) -> dict[str, Any]:
    return {
        **mention.model_dump(mode="json"),
        "revision": entity_revision(mention),
    }


def _person_with_revision(person: PersonMemory) -> dict[str, Any]:
    return {
        **_serialize(person),
        "revision": entity_revision(person),
    }


def _person_mention_invalidations(
    event_id: str,
    person_ids: list[str],
) -> list[dict[str, Any]]:
    unique_person_ids = list(dict.fromkeys(person_ids))
    invalidations: list[dict[str, Any]] = [
        {"type": "participant_projection", "event_id": event_id},
    ]
    invalidations.extend(
        {"type": "person_context", "person_id": person_id}
        for person_id in unique_person_ids
    )
    if unique_person_ids:
        invalidations.append(
            {
                "type": "derived_person_understanding",
                "person_ids": unique_person_ids,
                "action": "manual_refresh_required",
            }
        )
    return invalidations


def _highest_sensitivity(values: Any) -> SensitivityLevel:
    ranking = {
        SensitivityLevel.NORMAL: 0,
        SensitivityLevel.SENSITIVE: 1,
        SensitivityLevel.TRAUMA: 2,
    }
    levels = [
        value if isinstance(value, SensitivityLevel) else SensitivityLevel(str(value))
        for value in values
    ]
    return max(levels or [SensitivityLevel.NORMAL], key=lambda item: ranking[item])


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


def _optional_int_in_range(value: Any, *, minimum: int, maximum: int) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return max(minimum, min(maximum, number))


def _parse_optional_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _timestamps_represent_same_instant(value: Any, current: datetime) -> bool:
    """Compare API timestamps after normalizing JSON ``Z`` and UTC offsets."""

    text = str(value or "").strip()
    if not text:
        return False
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    if parsed.tzinfo is None:
        return False
    normalized_current = current
    if normalized_current.tzinfo is None:
        normalized_current = normalized_current.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc) == normalized_current.astimezone(timezone.utc)


def _parse_date_quality(value: Any) -> tuple[datetime | None, str | None, str, str | None]:
    """Parse dates conservatively and preserve the exact user/model text."""

    if value is None or not str(value).strip():
        return None, None, "missing", "没有提供可识别的发生时间"
    raw = str(value).strip()[:120]
    normalized = raw.replace("年", "-").replace("月", "-").replace("日", "")
    if not re.fullmatch(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?:[T ]\d{1,2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?", normalized):
        return None, raw, "invalid", "日期格式无法确认，已保留原文"
    try:
        parsed = datetime.fromisoformat(normalized.replace("/", "-").replace(".", "-").replace("Z", "+00:00"))
    except ValueError:
        return None, raw, "invalid", "日期数值无效，已保留原文"
    local_today = datetime.now().astimezone().date()
    parsed_date = parsed.date()
    if parsed_date > local_today:
        return parsed, raw, "future_pending", "日期晚于当前本地日期，待用户确认"
    return parsed, raw, "valid", None


def _date_text_from_title(value: str) -> str | None:
    match = re.search(r"(?P<year>20\d{2})[.\-/年](?P<month>\d{1,2})[.\-/月](?P<day>\d{1,2})", str(value or ""))
    return match.group(0) if match else None


def _datetime_sort_key(value: datetime | None) -> datetime:
    if value is None:
        return datetime.min
    if value.tzinfo is not None and value.utcoffset() is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _parse_date_from_title(value: str) -> datetime | None:
    parsed, _, status, _ = _parse_date_quality(_date_text_from_title(value))
    return parsed if status in {"valid", "future_pending"} else None


def _emotion_chain_from_item(value: Any) -> EmotionChain | None:
    if not isinstance(value, dict):
        return None
    data = {
        key: _optional_text(value.get(key), 500)
        for key in ("trigger", "thought", "emotion", "behavior", "outcome")
    }
    return EmotionChain(**data) if any(data.values()) else None


def _signal_dicts(value: Any, *, allowed_keys: tuple[str, ...]) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for signal in value:
        if not isinstance(signal, dict):
            continue
        item: dict[str, Any] = {}
        for key in allowed_keys:
            if key == "confidence":
                confidence = _optional_float(signal.get(key))
                if confidence is not None:
                    item[key] = confidence
                continue
            text = _optional_text(signal.get(key), 300)
            if text:
                item[key] = text
        if item:
            cleaned.append(item)
    return cleaned[:2]


def create_server(
    database_path: str | Path = DEFAULT_DATABASE,
    host: str = "127.0.0.1",
    port: int = 8765,
    seed_demo: bool = False,
    *,
    application: LocalApplicationPort | None = None,
    application_resolver: Any | None = None,
    service_factory: Any | None = None,
    chat_completion: ChatCompletionPort | None = None,
    port_control_root: str | Path | None = None,
) -> ThreadingHTTPServer:
    from .local_http import create_server as _create_server

    return _create_server(
        database_path,
        host,
        port,
        seed_demo,
        application=application,
        application_resolver=application_resolver,
        service_factory=service_factory,
        chat_completion=chat_completion,
        port_control_root=port_control_root,
    )


def build_local_application_service(
    repository: SQLiteMemoryStore,
    *,
    embedding_service: EmbeddingService | None = None,
    memory_store_version_catalog: MemoryStoreVersionCatalog | None = None,
    chat_completion: ChatCompletionPort | None = None,
    operation_runner: ExtractionOperationRunner | None = None,
) -> LocalApplicationPort:
    """Build the compatibility application port used by the local adapter."""

    return LocalProductService(
        repository,
        embedding_service=embedding_service,
        memory_store_version_catalog=memory_store_version_catalog,
        chat_completion=chat_completion,
        operation_runner=operation_runner,
        store_id=repository.store_version_id,
    )


def _selected_event_ids(payload: dict[str, Any]) -> list[str]:
    raw_ids = payload.get("event_ids")
    if raw_ids is None:
        return [_required_text(payload, "event_id", 100)]
    if isinstance(raw_ids, str):
        raw_ids = [item.strip() for item in raw_ids.split(",")]
    elif not isinstance(raw_ids, list):
        raise ValueError("event_ids 必须是字符串数组")

    event_ids: list[str] = []
    seen: set[str] = set()
    for item in raw_ids[:100]:
        value = str(item).strip()
        if not value or len(value) > 100 or value in seen:
            continue
        seen.add(value)
        event_ids.append(value)
    if not event_ids:
        raise ValueError("至少需要选择一个片段")
    return event_ids


def _optional_event_ids(payload: dict[str, Any]) -> set[str]:
    raw_ids = payload.get("event_ids")
    if not isinstance(raw_ids, list):
        return set()
    return {
        value
        for value in (str(item).strip() for item in raw_ids[:100])
        if value and len(value) <= 100
    }


def _is_active_event_id(
    node: Any,
    user_id: str,
    *,
    repository: Any | None = None,
) -> bool:
    return (
        isinstance(node, EventMemory)
        and node.user_id == user_id
        and not _is_source_chunk(node)
        and evaluate(
            node,
            EligibilityPurpose.PROMOTE,
            user_id=user_id,
            repository=repository,
        ).eligible
    )


def _is_reviewable_insight_event(
    node: Any,
    user_id: str,
    *,
    repository: Any | None = None,
) -> bool:
    return (
        isinstance(node, EventMemory)
        and node.user_id == user_id
        and not _is_source_chunk(node)
        and evaluate(
            node,
            EligibilityPurpose.REVIEW_EVIDENCE,
            user_id=user_id,
            repository=repository,
        ).eligible
    )


def _append_review_event_id(properties: dict[str, Any], event_id: str) -> list[str]:
    raw_ids = properties.get("evidence_review_event_ids")
    existing = raw_ids if isinstance(raw_ids, list) else []
    return list(dict.fromkeys([*(str(item) for item in existing), event_id]))






































def _prioritized_pattern_pairs(
    events: list[EventMemory],
    *,
    schema_shortlist_by_event: dict[str, list[dict[str, object]]],
    embedding_index: Any,
    embedding_config: EmbeddingConfig,
) -> list[tuple[EventMemory, EventMemory]]:
    """Compatibility wrapper for the PatternWorkflow neighbour retriever."""

    return prioritized_pattern_pairs(
        events,
        schema_shortlist_by_event=schema_shortlist_by_event,
        embedding_index=embedding_index,
        embedding_config=embedding_config,
    )


def _attach_pattern_display_metadata(
    pattern_structure: dict[str, Any],
    left: EventMemory,
    right: EventMemory,
    schema_shortlist_by_event: dict[str, list[dict[str, object]]],
) -> dict[str, Any]:
    """Attach legacy labels after projection scoring for the review UI.

    The labels are useful to explain an already selected candidate and to keep
    old clients rendering their familiar fields.  This helper is deliberately
    called after ``event_similarity_metrics``; it cannot change recall or
    confidence decisions.
    """

    result = dict(pattern_structure)
    shared_schemas = _canonical_signal_values(left.schema_signals, "schema") & _canonical_signal_values(
        right.schema_signals, "schema"
    )
    left_candidates = {
        str(item["schema_id"]): float(item["score"])
        for item in schema_shortlist_by_event.get(left.id, [])
        if item.get("schema_id")
    }
    right_candidates = {
        str(item["schema_id"]): float(item["score"])
        for item in schema_shortlist_by_event.get(right.id, [])
        if item.get("schema_id")
    }
    prototype_scores = {
        schema_id: min(left_candidates[schema_id], right_candidates[schema_id])
        for schema_id in left_candidates.keys() & right_candidates.keys()
    }
    shared_schemas |= prototype_scores.keys()
    shared_modes = _canonical_signal_values(left.schema_mode_signals, "mode") & _canonical_signal_values(
        right.schema_mode_signals, "mode"
    )
    shared_coping = _canonical_signal_values(
        left.schema_mode_signals, "coping_style"
    ) & _canonical_signal_values(right.schema_mode_signals, "coping_style")
    result["schema_keys"] = sorted(shared_schemas)[:5]
    result["schema_prototype_scores"] = {
        key: round(value, 4) for key, value in sorted(prototype_scores.items())
    }
    result["mode_keys"] = sorted(shared_modes)[:5]
    result["coping_styles"] = sorted(shared_coping)[:5]
    return result


def _related_counterevidence_events(
    *,
    evidence_events: list[EventMemory],
    all_events: list[EventMemory],
    applicability_by_event: dict[str, dict[str, Any]],
    schema_shortlist_by_event: dict[str, list[dict[str, object]]],
    embedding_index: Any,
    embedding_config: EmbeddingConfig,
) -> list[EventMemory]:
    """Find nearby non-schema/adaptive events that bound a candidate pattern."""

    evidence_ids = {event.id for event in evidence_events}
    # Counterevidence is still selected from the same fact/experience
    # structure and semantic event vectors.  Schema shortlist labels are
    # explanatory metadata, not a cross-event matching key.
    _ = schema_shortlist_by_event
    result: list[EventMemory] = []
    counter_categories = {
        "objective_stressor",
        "adaptive_response",
        "positive_or_resource_event",
        "no_schema_signal",
    }
    for candidate in all_events:
        if candidate.id in evidence_ids:
            continue
        applicability = applicability_by_event[candidate.id]
        if applicability.get("category") not in counter_categories:
            continue
        for evidence in evidence_events:
            matches = structure_dimension_matches(evidence, candidate)
            if not matches["trigger_signature"]["matched"]:
                continue
            semantic_score = embedding_index.similarity(evidence.id, candidate.id)
            matched_dimensions = sum(
                bool(value.get("matched")) for value in matches.values()
            )
            if not (
                matched_dimensions >= 2
                or (
                    semantic_score is not None
                    and semantic_score >= embedding_config.semantic_threshold
                )
            ):
                continue
            result.append(candidate)
            break
        if len(result) >= MAX_PATTERN_CLUSTER_EVENTS:
            break
    return result





def _similarity_note(
    left: EventMemory,
    right: EventMemory,
    reasons: list[str],
    pattern_structure: dict[str, Any],
) -> str:
    if reasons:
        return "；".join(reasons[:3])
    labels = [
        str(pattern_structure.get(key) or "").strip()
        for key in ("trigger_context", "internal_response", "external_behavior", "outcome")
        if str(pattern_structure.get(key) or "").strip()
    ]
    if labels:
        return "；".join(labels[:3])
    return f"{left.title or '事件一'} 与 {right.title or '事件二'} 存在结构相似线索"


def _cluster_similarity_note(reasons: list[str], pattern_structure: dict[str, Any]) -> str:
    if reasons:
        return "；".join(reasons[:4])
    labels = [
        str(pattern_structure.get(key) or "").strip()
        for key in (
            "trigger_signature",
            "self_relevant_appraisal",
            "coping_behavior",
            "outcome_or_aftereffect",
            "trigger_context",
            "internal_response",
            "external_behavior",
            "outcome",
        )
        if str(pattern_structure.get(key) or "").strip()
    ]
    if labels:
        return "；".join(labels[:3])
    return "它们存在可归为同一模式类的结构相似线索"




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


def _archive_review_title(content: str) -> str:
    compact = " ".join(str(content or "").split())
    if len(compact) <= 80:
        return compact
    return compact[:77].rstrip() + "..."


def _person_archive_summary(person: PersonMemory) -> dict[str, Any]:
    return {
        "id": person.id,
        "canonical_name": person.canonical_name,
        "aliases": list(person.aliases),
        "card_state": person.card_state.value,
        "relationship_type": (
            person.relationship_type.value if person.relationship_type else None
        ),
        "surviving_person_id": person.surviving_person_id,
        "archive_reason": (
            person.archive_reason.value if person.archive_reason else None
        ),
        "archived_at": person.archived_at.isoformat() if person.archived_at else None,
        "created_at": person.created_at.isoformat(),
        "updated_at": person.updated_at.isoformat(),
    }


def _has_meaningful_pattern_overlap(pattern_structure: dict[str, Any]) -> bool:
    matched = pattern_structure.get("matched_structure_dimensions")
    if isinstance(matched, list) and matched:
        return True
    return any(
        str(pattern_structure.get(key) or "").strip()
        for key in ("trigger_context", "internal_response", "external_behavior", "outcome")
    )


def _has_strong_pattern_overlap(pattern_structure: dict[str, Any]) -> bool:
    matched = pattern_structure.get("matched_structure_dimensions")
    return isinstance(matched, list) and len(matched) >= 3




































def _max_sensitivity(*values: SensitivityLevel) -> SensitivityLevel:
    order = {
        SensitivityLevel.NORMAL: 0,
        SensitivityLevel.SENSITIVE: 1,
        SensitivityLevel.TRAUMA: 2,
    }
    return max(values, key=lambda item: order.get(item, 0))










def _normalize_key(value: Any) -> str:
    return str(value or "").strip().lower().replace(" ", "_")




def _text_overlap(left: str, right: str) -> int:
    left_tokens = _text_tokens(left)
    right_tokens = _text_tokens(right)
    return len(left_tokens & right_tokens)


def _text_tokens(value: str) -> set[str]:
    text = value.lower()
    ascii_tokens = set(re.findall(r"[a-z0-9_]{3,}", text))
    chinese_tokens = set(re.findall(r"[\u4e00-\u9fff]{2,}", text))
    tokens = ascii_tokens | chinese_tokens
    expanded = set(tokens)
    for token in tokens:
        expanded.update(_canonicalize_value(token))
    for canonical, aliases in CANONICAL_VALUE_ALIASES.items():
        if any(alias in text for alias in aliases if re.search(r"[\u4e00-\u9fff]", alias)):
            expanded.add(canonical)
    return expanded


def _markdown_chunks(content: str, *, upload_title: str | None = None) -> list[dict[str, str]]:
    text = content.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise ValueError("Markdown 内容不能为空")

    lines = text.split("\n")
    headings: list[tuple[int, int, str]] = []
    fence: str | None = None
    for index, line in enumerate(lines):
        marker = re.match(r"^ {0,3}(\x60{3,}|~{3,})(.*)$", line)
        if fence is not None:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = None
            continue
        if marker:
            fence = marker[1]
            continue
        match = re.match(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$", line)
        if match:
            title = re.sub(r"[ \t]+#+$", "", match[2]).strip()
            if title:
                headings.append((index, len(match[1]), title))
    if upload_title is not None:
        split_level = 2
    elif headings:
        levels = {level for _, level, _ in headings}
        top_heading_count = sum(level == 1 for _, level, _ in headings)
        split_level = 2 if top_heading_count < 2 and 2 in levels else min(levels)
    else:
        return [{"title": "Markdown 导入", "content": text}]
    starts = [(index, title) for index, level, title in headings if level == split_level]
    if not starts:
        title = next((title for _, level, title in headings if level == 1), upload_title)
        chunks = []
        limit = 10_000
        while len(text) > limit:
            boundary = text.rfind("\n\n", limit // 2, limit)
            end = boundary + 2 if boundary >= 0 else limit
            chunks.append({"title": f"{title} · 第 {len(chunks) + 1} 部分", "content": text[:end]})
            text = text[end:]
        chunks.append({"title": f"{title} · 第 {len(chunks) + 1} 部分" if chunks else title, "content": text})
        return chunks
    chunks = []
    preface_end = starts[0][0]
    title_indices = {index for index, _, _ in headings}
    preserve_preface = any(lines[i].strip() for i in range(preface_end) if i not in title_indices)
    for position, (start, title) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
        if position == 0 and preserve_preface:
            start = 0
        chunks.append({"title": title, "content": "\n".join(lines[start:end]).strip()})
    return chunks




























def _truncate(value: str, maximum: int) -> str:
    return value.strip()[:maximum]


def _file_stem(filename: str) -> str:
    stem = Path(filename).stem.strip()
    return stem[:120] or "导入记录"


def main() -> None:
    parser = argparse.ArgumentParser(description="本地心理成长记忆产品原型")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--database", default=str(DEFAULT_DATABASE))
    parser.add_argument("--seed-demo", action="store_true", help="仅在明确指定时写入演示数据")
    parser.add_argument("--no-seed", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    server = create_server(args.database, args.host, args.port, args.seed_demo and not args.no_seed)
    print(f"本地服务已启动：http://{args.host}:{args.port}")
    print("模型连接：按 .env 配置；所有写入保存在本地 SQLite。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
