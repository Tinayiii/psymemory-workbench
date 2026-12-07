"""Structured memory models for the psychological growth graph."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

from .enums import (
    AnswerMemoryStatus,
    AnswerReviewAction,
    AnswerScope,
    AnswerStatus,
    AnswerType,
    ClusteringMethod,
    DialogueInsightStatus,
    EdgeStatus,
    EdgeType,
    EmotionalTone,
    EventStatus,
    FrameworkType,
    ImportanceLevel,
    IdentityPostprocessJobStatus,
    IdentityNameSource,
    IdentityNameTrust,
    InsightPayloadKind,
    InsightReviewAction,
    MemoryOrigin,
    MemoryType,
    PatternStatus,
    PatternCandidateReviewAction,
    PatternResourceReviewAction,
    PatternType,
    PersonAppearanceContext,
    PersonEntityKind,
    PersonIdentityCandidateKind,
    PersonIdentityCandidateReviewAction,
    PersonIdentityCandidateStatus,
    PersonCardState,
    PersonMentionResolutionStatus,
    PersonMentionType,
    PersonReferenceResolution,
    PersonRoleDomain,
    PersonRoleLabel,
    PersonArchiveReason,
    PersonStatus,
    PersonUnderstandingLifecycleState,
    PersonUnderstandingReviewState,
    ProfileClaimStatus,
    ProfileSection,
    RelationshipType,
    ResourceStatus,
    ResourceEffectReviewAction,
    ResourceType,
    RiskLevel,
    SensitivityLevel,
    SourceType,
    VerificationStatus,
)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class MemoryNode(BaseModel):
    """Fields shared by all long-lived and temporary memory nodes."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    user_id: str = Field(min_length=1)
    memory_type: MemoryType
    sensitivity: SensitivityLevel = SensitivityLevel.NORMAL
    origin: MemoryOrigin = MemoryOrigin.LEGACY
    verification_status: VerificationStatus = VerificationStatus.UNREVIEWED
    source_archive_versions: dict[str, str] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_verification(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        data = dict(value)
        raw_ref = str(data.get("raw_ref") or "")
        source = str(data.get("source") or "")
        if "origin" not in data:
            if "::event-" in raw_ref:
                data["origin"] = MemoryOrigin.SYSTEM_EXTRACTED.value
            elif source == SourceType.MANUAL.value or data.get("memory_type") == MemoryType.PERSON.value:
                data["origin"] = MemoryOrigin.EXPLICIT_USER.value
            else:
                data["origin"] = MemoryOrigin.LEGACY.value
        if "verification_status" not in data:
            if data["origin"] == MemoryOrigin.SYSTEM_EXTRACTED.value:
                data["verification_status"] = VerificationStatus.UNREVIEWED.value
            elif bool(data.get("user_verified")) or data["origin"] == MemoryOrigin.EXPLICIT_USER.value:
                data["verification_status"] = VerificationStatus.USER_CONFIRMED.value
            else:
                data["verification_status"] = VerificationStatus.UNREVIEWED.value
        return data


class BasicFactMemory(MemoryNode):
    """A grounded statement, independent of whether the source describes an event."""

    memory_type: Literal[MemoryType.BASIC_FACT] = MemoryType.BASIC_FACT
    subject: Literal["user", "assistant", "other"] = "user"
    field: str = Field(min_length=1, max_length=100)
    value: str = Field(min_length=1, max_length=1000)
    evidence_text: str = Field(min_length=1, max_length=2000)
    temporal_scope: Literal['current', 'past', 'unspecified'] = 'unspecified'
    source_archive_id: str = Field(min_length=1)
    source_revision: str = Field(min_length=1)
    status: Literal["active", "retired"] = "active"
    origin: MemoryOrigin = MemoryOrigin.SYSTEM_EXTRACTED
    verification_status: VerificationStatus = VerificationStatus.UNREVIEWED

    @model_validator(mode="before")
    @classmethod
    def extracted_fact_origin(cls, value: Any) -> Any:
        # The base legacy importer runs before field defaults. Supply this
        # new type's explicit provenance before that compatibility branch.
        if isinstance(value, dict):
            value = dict(value)
            value.setdefault('origin', MemoryOrigin.SYSTEM_EXTRACTED)
            value.setdefault('verification_status', VerificationStatus.UNREVIEWED)
        return value


class EventFact(BaseModel):
    who: list[str] = Field(default_factory=list)
    what: str = ""
    result: str | None = None
    context: str | None = None
    # A factual precipitating event is distinct from the model's inferred
    # emotion-chain trigger.  It is populated only when grounded in source
    # material or an explicit user correction.
    trigger: str | None = None


class EmotionChain(BaseModel):
    trigger: str | None = None
    thought: str | None = None
    emotion: str | None = None
    behavior: str | None = None
    outcome: str | None = None


_EMOTION_CHAIN_FIELDS = ("trigger", "thought", "emotion", "behavior", "outcome")


def emotion_chain_review_key(chain: EmotionChain) -> str:
    """Stable content key so a review follows its chain across array reordering."""
    return json.dumps([getattr(chain, key) for key in _EMOTION_CHAIN_FIELDS],
                      ensure_ascii=False, separators=(",", ":"))


def _migrate_legacy_emotion_chain(value: Any) -> Any:
    """Lift the legacy singular field without emitting it on new writes."""

    if not isinstance(value, dict):
        return value
    data = dict(value)
    if "emotion_chains" in data and "emotion_chain" in data:
        reasons = [
            str(reason).strip()
            for reason in data.get("review_reasons", [])
            if str(reason).strip()
        ]
        if "conflicting_emotion_chain_fields" not in reasons:
            reasons.append("conflicting_emotion_chain_fields")
        data["review_reasons"] = reasons
    if "emotion_chains" not in data and "emotion_chain" in data:
        legacy = data.get("emotion_chain")
        data["emotion_chains"] = [] if legacy is None else [legacy]
    data.pop("emotion_chain", None)
    return data


def _clean_emotion_chains(chains: list[EmotionChain]) -> list[EmotionChain]:
    """Remove empty/exact duplicate chains while preserving source order."""

    cleaned: list[EmotionChain] = []
    seen: set[tuple[str | None, ...]] = set()
    for chain in chains:
        values = {
            key: (text.strip() or None) if isinstance(text, str) else None
            for key in _EMOTION_CHAIN_FIELDS
            if (text := getattr(chain, key)) is not None
        }
        normalized = EmotionChain(**values)
        signature = tuple(getattr(normalized, key) for key in _EMOTION_CHAIN_FIELDS)
        if not any(signature) or signature in seen:
            continue
        seen.add(signature)
        cleaned.append(normalized)
    return cleaned


class QuotedMaterial(BaseModel):
    source_kind: Literal["person", "model_or_tool", "book_or_media", "unknown"]
    speaker: str | None = None
    content: str
    evidence_text: str


class EventRevision(BaseModel):
    snapshot_version: int = 1
    identity_input_included: bool = True
    title: str | None = None
    summary: str = ""
    fact: EventFact = Field(default_factory=EventFact)
    occurred_at: datetime | None = None
    occurred_at_raw: str | None = None
    occurred_at_status: Literal["valid", "missing", "invalid", "future_pending"] = "missing"
    occurred_at_reason: str | None = None
    emotion_basic: list[str] = Field(default_factory=list)
    emotion_actual: list[str] = Field(default_factory=list)
    emotion_intensity: int | None = Field(default=None, ge=1, le=5)
    experience_mode: Literal[
        "literal_event", "dream", "reflection", "quoted_account", "mixed"
    ] = "literal_event"
    event_evidence_texts: list[str] = Field(default_factory=list)
    quoted_material: list[QuotedMaterial] = Field(default_factory=list)
    body_sense: str | None = None
    thoughts: str | None = None
    behavior: str | None = None
    meaning: str | None = None
    meaning_review_status: Literal["confirmed"] | None = None
    emotion_chains: list[EmotionChain] = Field(default_factory=list)
    emotion_chain_reviews: dict[str, Literal["confirmed"]] = Field(default_factory=dict)
    schema_applicability: SchemaApplicability = Field(
        default_factory=lambda: SchemaApplicability()
    )
    schema_signals: list[dict[str, Any]] = Field(default_factory=list)
    schema_candidate_evaluations: list[dict[str, Any]] = Field(default_factory=list)
    schema_evaluation_anomalies: list[dict[str, Any]] = Field(default_factory=list)
    schema_mode_signals: list[dict[str, Any]] = Field(default_factory=list)
    pattern_tags: list[str] = Field(default_factory=list)
    importance: ImportanceLevel = ImportanceLevel.NORMAL
    sensitivity: SensitivityLevel = SensitivityLevel.NORMAL
    confidence: float | None = Field(default=None, ge=0, le=1)
    person_mentions_payload: list[dict[str, Any]] | None = None
    changed_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_emotion_chain(cls, value: Any) -> Any:
        return _migrate_legacy_emotion_chain(value)

    @field_validator("emotion_chains", mode="after")
    @classmethod
    def clean_emotion_chains(cls, value: list[EmotionChain]) -> list[EmotionChain]:
        return _clean_emotion_chains(value)

    @property
    def emotion_chain(self) -> EmotionChain | None:
        """Read-only compatibility view for legacy consumers."""

        return self.emotion_chains[0] if self.emotion_chains else None


class SchemaApplicability(BaseModel):
    """A conservative, event-level proposal rather than a stable user trait."""

    category: Literal[
        "candidate_schema",
        "no_schema_signal",
        "objective_stressor",
        "adaptive_response",
        "positive_or_resource_event",
        "insufficient_evidence",
        "isolated_reaction",
    ] = "insufficient_evidence"
    objective_stressor_strength: float = Field(default=0.0, ge=0, le=1)
    adaptive_response_strength: float = Field(default=0.0, ge=0, le=1)
    confidence: float = Field(default=0.0, ge=0, le=1)


class EventMemory(MemoryNode):
    memory_type: Literal[MemoryType.EVENT] = MemoryType.EVENT
    title: str | None = None
    summary: str = ""
    occurred_at: datetime | None = None
    occurred_at_raw: str | None = None
    occurred_at_status: Literal["valid", "missing", "invalid", "future_pending"] = "missing"
    occurred_at_reason: str | None = None
    source: SourceType = SourceType.MANUAL
    fact: EventFact = Field(default_factory=EventFact)
    emotion_basic: list[str] = Field(default_factory=list)
    emotion_actual: list[str] = Field(default_factory=list)
    emotion_intensity: int | None = Field(default=None, ge=1, le=5)
    experience_mode: Literal[
        "literal_event", "dream", "reflection", "quoted_account", "mixed"
    ] = "literal_event"
    event_evidence_texts: list[str] = Field(default_factory=list)
    quoted_material: list[QuotedMaterial] = Field(default_factory=list)
    body_sense: str | None = None
    thoughts: str | None = None
    behavior: str | None = None
    meaning: str | None = None
    meaning_review_status: Literal["confirmed"] | None = None
    emotion_chains: list[EmotionChain] = Field(default_factory=list)
    emotion_chain_reviews: dict[str, Literal["confirmed"]] = Field(default_factory=dict)
    schema_applicability: SchemaApplicability = Field(default_factory=SchemaApplicability)
    schema_signals: list[dict[str, Any]] = Field(default_factory=list)
    schema_candidate_evaluations: list[dict[str, Any]] = Field(default_factory=list)
    schema_evaluation_anomalies: list[dict[str, Any]] = Field(default_factory=list)
    schema_mode_signals: list[dict[str, Any]] = Field(default_factory=list)
    pattern_tags: list[str] = Field(default_factory=list)
    raw_ref: str | None = None
    status: EventStatus = EventStatus.ACTIVE
    importance: ImportanceLevel = ImportanceLevel.NORMAL
    confidence: float | None = Field(default=None, ge=0, le=1)
    review_reasons: list[str] = Field(default_factory=list)
    revision_history: list[EventRevision] = Field(default_factory=list)
    # The raw, event-scoped identity input is retained so a worker can replay
    # the exact extraction result instead of guessing again from ``fact.who``.
    person_mentions_payload: list[dict[str, Any]] | None = None
    identity_event_version: str | None = None
    user_verified: bool = False

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_emotion_chain(cls, value: Any) -> Any:
        return _migrate_legacy_emotion_chain(value)

    @field_validator("emotion_chains", mode="after")
    @classmethod
    def clean_emotion_chains(cls, value: list[EmotionChain]) -> list[EmotionChain]:
        return _clean_emotion_chains(value)

    @property
    def emotion_chain(self) -> EmotionChain | None:
        """Read-only compatibility view for code not yet migrated to arrays."""

        return self.emotion_chains[0] if self.emotion_chains else None

    @model_validator(mode="after")
    def sync_legacy_user_verified(self) -> "EventMemory":
        self.user_verified = self.verification_status in {
            VerificationStatus.USER_CONFIRMED,
            VerificationStatus.USER_CORRECTED,
        }
        return self

    @model_validator(mode="after")
    def normalize_occurred_at_status(self) -> "EventMemory":
        if self.occurred_at is not None and self.occurred_at_status == "missing":
            self.occurred_at_status = "valid"
        if self.occurred_at_raw is None and self.occurred_at is not None:
            self.occurred_at_raw = self.occurred_at.isoformat()
        return self


class PersonProfileEffect(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    claim_id: str = Field(min_length=1)
    section: ProfileSection
    effect: str = Field(min_length=1)
    note: str = Field(min_length=1)
    evidence_event_ids: list[str] = Field(default_factory=list)
    review_state: PersonUnderstandingReviewState = PersonUnderstandingReviewState.PENDING
    lifecycle_state: PersonUnderstandingLifecycleState = PersonUnderstandingLifecycleState.ACTIVE
    provenance: str = Field(default="system", min_length=1, max_length=120)
    revision: int = Field(default=1, ge=1)

    @property
    def ai_eligible(self) -> bool:
        return (
            self.review_state == PersonUnderstandingReviewState.CONFIRMED
            and self.lifecycle_state == PersonUnderstandingLifecycleState.ACTIVE
        )


_PERSON_CARD_HISTORY_FIELDS = {
    "canonical_name",
    "aliases",
    "relationship_type",
    "role_tags",
    "custom_tags",
    "closeness",
    "impact_notes",
    "emotional_tones",
    "influence_domains",
    "profile_effects",
}


class IdentityName(BaseModel):
    """One name associated with a stable person identity."""

    value: str = Field(min_length=1, max_length=120)
    source: IdentityNameSource = IdentityNameSource.CANONICAL
    trust: IdentityNameTrust = IdentityNameTrust.CONFIRMED
    mention_ids: list[str] = Field(default_factory=list)

    @property
    def deterministic_match_allowed(self) -> bool:
        return (
            self.trust == IdentityNameTrust.CONFIRMED
            and self.source
            in {
                IdentityNameSource.CANONICAL,
                IdentityNameSource.CONFIRMED_ALIAS,
            }
        )


class PersonUnderstandingItem(BaseModel):
    """A reviewable, independently eligible system understanding value."""

    id: str = Field(default_factory=lambda: str(uuid4()), min_length=1)
    value: str = Field(min_length=1, max_length=500)
    review_state: PersonUnderstandingReviewState = PersonUnderstandingReviewState.PENDING
    lifecycle_state: PersonUnderstandingLifecycleState = PersonUnderstandingLifecycleState.ACTIVE
    provenance: str = Field(default="system", min_length=1, max_length=120)
    revision: int = Field(default=1, ge=1)
    evidence_event_ids: list[str] = Field(default_factory=list)
    source_memory_ids: list[str] = Field(default_factory=list)

    @property
    def ai_eligible(self) -> bool:
        return (
            self.review_state == PersonUnderstandingReviewState.CONFIRMED
            and self.lifecycle_state == PersonUnderstandingLifecycleState.ACTIVE
        )


class PersonCardRevision(BaseModel):
    """A bounded history entry for user-saved card fields only."""

    revision: int = Field(ge=1)
    saved_at: datetime = Field(default_factory=utc_now)
    command_id: str | None = None
    actor: str = Field(default="user", min_length=1, max_length=120)
    source: str = Field(default="user", min_length=1, max_length=120)
    evidence: list[str] = Field(default_factory=list, max_length=100)
    before: dict[str, Any] = Field(default_factory=dict)
    after: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def restrict_history_to_card_fields(self) -> "PersonCardRevision":
        unexpected = (
            set(self.before) | set(self.after)
        ) - _PERSON_CARD_HISTORY_FIELDS
        if unexpected:
            raise ValueError(
                "人物资料卡历史不得包含身份名称、生命周期或系统理解字段: "
                + ", ".join(sorted(unexpected))
            )
        return self


class PersonMemory(MemoryNode):
    memory_type: Literal[MemoryType.PERSON] = MemoryType.PERSON
    entity_kind: PersonEntityKind = PersonEntityKind.REAL_PERSON
    card_state: PersonCardState = PersonCardState.ABSENT
    card_revision: int = Field(default=0, ge=0)
    card_saved_at: datetime | None = None
    card_revision_history: list[PersonCardRevision] = Field(default_factory=list)
    canonical_name: str | None = None
    aliases: list[str] = Field(default_factory=list)
    relationship_type: RelationshipType | None = None
    primary_role_label: PersonRoleLabel | None = None
    role_tags: list[PersonRoleAssignment] = Field(default_factory=list)
    role_assignments: list[PersonRoleAssignment] = Field(default_factory=list)
    custom_role_label: str | None = None
    custom_tags: list[str] = Field(default_factory=list)
    identity_names: list[IdentityName] = Field(default_factory=list)
    emotional_tones: list[EmotionalTone] = Field(default_factory=list)
    emotional_tone_items: list[PersonUnderstandingItem] = Field(default_factory=list)
    closeness: int | None = Field(default=None, ge=1, le=5)
    influence_domains: list[str] = Field(default_factory=list)
    influence_domain_items: list[PersonUnderstandingItem] = Field(default_factory=list)
    impact_notes: str | None = None
    profile_effects: list[PersonProfileEffect] = Field(default_factory=list)
    profile_effect_items: list[PersonProfileEffect] = Field(default_factory=list)
    status: PersonStatus = PersonStatus.ACTIVE
    surviving_person_id: str | None = None
    archive_reason: PersonArchiveReason | None = None
    archived_at: datetime | None = None
    user_verified: bool = False

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_entity_kind(cls, value: Any) -> Any:
        if not isinstance(value, dict) or value.get("entity_kind"):
            return value
        data = dict(value)
        relationship = str(data.get("relationship_type") or "")
        if relationship == RelationshipType.PET.value:
            data["entity_kind"] = PersonEntityKind.PET.value
        elif relationship == RelationshipType.FICTIONAL_CHARACTER.value:
            data["entity_kind"] = PersonEntityKind.FICTIONAL_CHARACTER.value
        else:
            data["entity_kind"] = PersonEntityKind.REAL_PERSON.value
        return data

    @model_validator(mode="after")
    def require_a_name(self) -> "PersonMemory":
        if not self.canonical_name and not self.aliases:
            raise ValueError("人物记忆至少需要 canonical_name 或一个 alias")
        return self

    @model_validator(mode="after")
    def sync_people01_projections(self) -> "PersonMemory":
        """Keep old v1 fields readable without treating them as new truth."""

        if self.role_tags and not self.role_assignments:
            self.role_assignments = list(self.role_tags)
        elif self.role_assignments and not self.role_tags:
            self.role_tags = list(self.role_assignments)

        explicit_roles = [
            item for item in self.role_tags if item.source == "explicit_user"
        ]
        self.primary_role_label = explicit_roles[0].role_label if explicit_roles else None
        if self.custom_role_label is None:
            self.custom_role_label = next(
                (
                    item.custom_label
                    for item in explicit_roles
                    if item.custom_label
                ),
                None,
            )

        if self.profile_effect_items and not self.profile_effects:
            self.profile_effects = list(self.profile_effect_items)
        elif self.profile_effects and not self.profile_effect_items:
            self.profile_effect_items = list(self.profile_effects)

        if self.emotional_tone_items:
            self.emotional_tones = [
                tone
                for item in self.emotional_tone_items
                for tone in self._legacy_tones([item.value])
            ]
        if self.influence_domain_items:
            self.influence_domains = list(
                dict.fromkeys(item.value for item in self.influence_domain_items)
            )
        if self.profile_effect_items:
            self.profile_effects = list(self.profile_effect_items)
        return self

    @staticmethod
    def _legacy_tones(values: list[str]) -> list[EmotionalTone]:
        tones: list[EmotionalTone] = []
        for value in values:
            try:
                tone = EmotionalTone(value)
            except ValueError:
                continue
            if tone not in tones:
                tones.append(tone)
        return tones

    @property
    def ai_eligible_understanding(self) -> dict[str, list[Any]]:
        """Return only independently confirmed and active system items."""

        return {
            "emotional_tones": [
                item
                for item in self.emotional_tone_items
                if item.ai_eligible
            ],
            "influence_domains": [
                item
                for item in self.influence_domain_items
                if item.ai_eligible
            ],
            "profile_effects": [
                item
                for item in self.profile_effect_items
                if item.ai_eligible
            ],
        }

    @model_validator(mode="after")
    def sync_legacy_user_verified(self) -> "PersonMemory":
        self.user_verified = self.verification_status in {
            VerificationStatus.USER_CONFIRMED,
            VerificationStatus.USER_CORRECTED,
        }
        return self


class DialogueInsight(MemoryNode):
    memory_type: Literal[MemoryType.DIALOGUE_INSIGHT] = MemoryType.DIALOGUE_INSIGHT
    payload_kind: InsightPayloadKind
    content: str = Field(min_length=1)
    source_event_ids: list[str] = Field(default_factory=list)
    status: DialogueInsightStatus = DialogueInsightStatus.PENDING
    risk_level: RiskLevel = RiskLevel.LOW
    user_feedback: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    origin: MemoryOrigin = MemoryOrigin.SYSTEM_INFERRED

    @property
    def can_promote(self) -> bool:
        return self.status == DialogueInsightStatus.PROMOTED


class PatternCandidateReview(BaseModel):
    """One immutable audit entry for a cross-event pattern candidate.

    Candidate graph edges are intentionally upserted by pair, so their
    properties cannot be the source of truth for review history.  This value
    object is stored independently and records the exact event versions and
    analysis policy that produced each proposal or user decision.
    """

    id: str = Field(default_factory=lambda: str(uuid4()))
    user_id: str = Field(min_length=1)
    insight_id: str = Field(min_length=1)
    action: PatternCandidateReviewAction
    event_versions: dict[str, str] = Field(default_factory=dict)
    analysis_version: str = Field(min_length=1)
    pair_fingerprint: str = Field(min_length=1)
    cluster_fingerprint: str | None = None
    reconsideration_reason: str | None = None
    created_at: datetime = Field(default_factory=utc_now)

    @property
    def reason(self) -> str | None:
        """Compatibility alias used by review clients."""

        return self.reconsideration_reason


class PatternPairAdjudicationReceipt(BaseModel):
    """Immutable receipt for one model-assisted event-pair adjudication.

    Unlike ``PatternCandidateReview``, this receipt also exists when the model
    rejects a pair before any candidate insight or graph edge is created.  The
    analysis version and content-derived pair fingerprint make that negative
    result safe to reuse until either source event or the analysis contract
    changes.
    """

    id: str = Field(default_factory=lambda: str(uuid4()))
    user_id: str = Field(min_length=1)
    operation_id: str = Field(min_length=1)
    analysis_version: str = Field(min_length=1)
    pair_fingerprint: str = Field(min_length=1)
    decision: Literal[
        "same_pattern",
        "related_but_distinct",
        "different",
        "insufficient_evidence",
    ]
    reason: str = Field(default="", max_length=2000)
    created_at: datetime = Field(default_factory=utc_now)


class InsightReviewRecord(BaseModel):
    """One immutable candidate review command and its replayable result."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    insight_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    action: InsightReviewAction
    idempotency_key: str = Field(min_length=1, max_length=200)
    payload_fingerprint: str = Field(min_length=1, max_length=128)
    feedback_text: str = ""
    insight_snapshot: dict[str, Any] = Field(default_factory=dict)
    result_snapshot: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)


class ResourceEffectReviewRecord(BaseModel):
    """Immutable audit row for one event/resource effect judgement.

    Effect judgements are made after a resource has been promoted, so they
    cannot reuse the candidate-bound ``InsightReviewRecord`` transaction.
    This record is the replay/conflict source of truth for the dedicated
    resource-effect command.
    """

    id: str = Field(default_factory=lambda: str(uuid4()))
    user_id: str = Field(min_length=1)
    resource_id: str = Field(min_length=1)
    event_id: str = Field(min_length=1)
    effect_context_key: str = Field(min_length=1, max_length=200)
    effect_decision: Literal["effective", "ineffective"]
    action: ResourceEffectReviewAction
    idempotency_key: str = Field(min_length=1, max_length=200)
    payload_fingerprint: str = Field(min_length=1, max_length=128)
    normalized_payload: dict[str, Any] = Field(default_factory=dict)
    result_snapshot: dict[str, Any] = Field(default_factory=dict)
    reviewed_by: str = Field(min_length=1)
    created_at: datetime = Field(default_factory=utc_now)


class PatternResourceReviewRecord(BaseModel):
    """Immutable audit row for one pattern/resource relation review.

    A pattern/resource edge is a user-confirmed projection, not a side
    effect of two memories merely occurring in the same event.  Keeping the
    review command in its own table gives the relation a replay/conflict
    source of truth and lets later corrections or reopening retain the full
    audit history while the graph keeps one natural-key edge.
    """

    id: str = Field(default_factory=lambda: str(uuid4()))
    user_id: str = Field(min_length=1)
    pattern_id: str = Field(min_length=1)
    resource_id: str = Field(min_length=1)
    action: PatternResourceReviewAction
    idempotency_key: str = Field(min_length=1, max_length=200)
    payload_fingerprint: str = Field(min_length=1, max_length=128)
    normalized_payload: dict[str, Any] = Field(default_factory=dict)
    relationship_evidence: Any
    applicability_conditions: Any
    evidence_event_ids: list[str] = Field(default_factory=list)
    event_versions: dict[str, str] = Field(default_factory=dict)
    pattern_version: str = Field(min_length=1)
    resource_version: str = Field(min_length=1)
    result_snapshot: dict[str, Any] = Field(default_factory=dict)
    reviewed_by: str = Field(min_length=1)
    created_at: datetime = Field(default_factory=utc_now)


class AnswerRevision(BaseModel):
    """One user-visible revision of an independently stored answer."""

    answer_contents: str = Field(min_length=1)
    evidence_text: str = Field(min_length=1)
    changed_at: datetime = Field(default_factory=utc_now)
    changed_by: str = "user"


class AnswerReviewRecord(BaseModel):
    """Immutable audit record for one answer review command.

    The answer node remains the current projection.  This record is the
    replay/conflict source of truth for repeated confirm, correct, reject and
    retire requests.
    """

    id: str = Field(default_factory=lambda: str(uuid4()))
    answer_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    action: AnswerReviewAction
    idempotency_key: str = Field(min_length=1, max_length=200)
    payload_fingerprint: str = Field(min_length=1, max_length=128)
    normalized_payload: dict[str, Any] = Field(default_factory=dict)
    answer_snapshot: dict[str, Any] = Field(default_factory=dict)
    result_snapshot: dict[str, Any] = Field(default_factory=dict)
    reviewed_by: str = Field(min_length=1)
    created_at: datetime = Field(default_factory=utc_now)


class AnswerMemory(MemoryNode):
    """A source-grounded answer extracted from one or more events.

    Answers are long-lived records in their own right.  They never use a
    pending ``DialogueInsight`` as their storage layer; a direct event
    extraction can create an active, still-unreviewed answer with a quote (or
    faithful compression) and an explicit evidence-event relation.
    """

    memory_type: Literal[MemoryType.ANSWER] = MemoryType.ANSWER
    answer_scope: AnswerScope = AnswerScope.SINGLE_EVENT
    answer_type: AnswerType
    answer_contents: str = Field(min_length=1, max_length=2_000)
    evidence_text: str = Field(min_length=1, max_length=2_000)
    source: SourceType = SourceType.MANUAL
    source_event_ids: list[str] = Field(default_factory=list)
    evidence_event_ids: list[str] = Field(default_factory=list)
    source_answer_ids: list[str] = Field(default_factory=list)
    related_pattern_ids: list[str] = Field(default_factory=list)
    applies_when: list[str] = Field(default_factory=list)
    not_applies_when: list[str] = Field(default_factory=list)
    framework_used: list[FrameworkType] = Field(default_factory=lambda: [FrameworkType.NONE])
    answer_status: AnswerStatus = AnswerStatus.HYPOTHESIS
    status: AnswerMemoryStatus = AnswerMemoryStatus.ACTIVE
    confidence: float | None = Field(default=None, ge=0, le=1)
    revision_history: list[AnswerRevision] = Field(default_factory=list)
    aggregation_key: str | None = None
    source_answer_versions: dict[str, str] = Field(default_factory=dict)
    origin: MemoryOrigin = MemoryOrigin.SYSTEM_EXTRACTED
    user_verified: bool = False

    @model_validator(mode="after")
    def normalize_evidence_and_framework(self) -> "AnswerMemory":
        self.source_event_ids = list(
            dict.fromkeys(str(value).strip() for value in self.source_event_ids if str(value).strip())
        )
        self.evidence_event_ids = list(
            dict.fromkeys(str(value).strip() for value in self.evidence_event_ids if str(value).strip())
        )
        self.source_answer_ids = list(
            dict.fromkeys(str(value).strip() for value in self.source_answer_ids if str(value).strip())
        )
        self.source_answer_versions = {
            str(answer_id).strip(): str(version).strip()
            for answer_id, version in self.source_answer_versions.items()
            if str(answer_id).strip() and str(version).strip()
        }
        if not self.source_event_ids and self.evidence_event_ids:
            self.source_event_ids = list(self.evidence_event_ids)
        if not self.evidence_event_ids and self.source_event_ids:
            self.evidence_event_ids = list(self.source_event_ids)
        if (
            not self.source_event_ids
            and self.origin in {
                MemoryOrigin.SYSTEM_EXTRACTED,
                MemoryOrigin.SYSTEM_INFERRED,
            }
            and not (
                self.origin == MemoryOrigin.SYSTEM_INFERRED
                and bool(self.source_answer_ids)
                and bool(self.aggregation_key)
            )
        ):
            raise ValueError("回答必须关联至少一个证据事件")
        if (
            self.origin == MemoryOrigin.SYSTEM_INFERRED
            and self.verification_status
            not in {
                VerificationStatus.USER_CONFIRMED,
                VerificationStatus.USER_CORRECTED,
            }
            and self.status in {
                AnswerMemoryStatus.ACTIVE,
                AnswerMemoryStatus.REVISED,
            }
        ):
            # Cross-event aggregation is a proposal until a user confirms it;
            # it must not enter active answer recall by default.
            self.status = AnswerMemoryStatus.PENDING
        if self.answer_scope == AnswerScope.REPEATED_PATTERN and not self.related_pattern_ids:
            raise ValueError("反复规律回答必须关联已确认的模式或信念记忆")
        if not self.framework_used:
            self.framework_used = [FrameworkType.NONE]
        elif FrameworkType.NONE in self.framework_used and len(self.framework_used) > 1:
            self.framework_used = [item for item in self.framework_used if item != FrameworkType.NONE]
        self.user_verified = self.verification_status in {
            VerificationStatus.USER_CONFIRMED,
            VerificationStatus.USER_CORRECTED,
        }
        return self


class PatternStructure(BaseModel):
    trigger_context: str | None = None
    internal_response: str | None = None
    external_behavior: str | None = None
    outcome: str | None = None
    emotion_behavior_chain: EmotionChain | None = None

    @classmethod
    def corrected_chain(cls, current: "PatternStructure", values: dict[str, str]) -> "PatternStructure":
        """Apply an explicit five-part edit and keep legacy readers in sync."""
        chain = EmotionChain(**{key: value or None for key, value in values.items()})
        return cls.model_validate({
            **current.model_dump(mode="python"),
            "trigger_context": chain.trigger,
            "internal_response": chain.thought,
            "external_behavior": chain.behavior,
            "outcome": chain.outcome,
            "emotion_behavior_chain": chain.model_dump(mode="python"),
        })

    @classmethod
    def from_aggregated_evidence(cls, data: dict[str, Any]) -> "PatternStructure":
        """Keep the five cross-event dimensions without guessing missing evidence."""

        def first(*names: str) -> str | None:
            return next(
                (value.strip() for name in names
                 if isinstance(value := data.get(name), str) and value.strip()),
                None,
            )

        trigger = first("trigger_signature", "trigger_context")
        thought = first("self_relevant_appraisal")
        emotion = first("emotion_body_response")
        behavior = first("coping_behavior", "external_behavior")
        outcome = first("outcome_or_aftereffect", "outcome")
        has_granular_evidence = any(first(key) for key in (
            "trigger_signature", "self_relevant_appraisal", "emotion_body_response",
            "coping_behavior", "outcome_or_aftereffect",
        ))
        chain = (EmotionChain(trigger=trigger, thought=thought, emotion=emotion,
                              behavior=behavior, outcome=outcome)
                 if has_granular_evidence and any((trigger, thought, emotion, behavior, outcome))
                 else None)
        return cls(
            trigger_context=trigger,
            internal_response=thought or first("internal_response"),
            external_behavior=behavior,
            outcome=outcome,
            emotion_behavior_chain=chain,
        )


class PairEvidence(BaseModel):
    """Explainable, event-local evidence for one evaluated event pair.

    This record is deliberately a value object rather than a graph node.  It
    can be embedded in a pending insight and in each proposed SAME_PATTERN
    edge without creating a second lifecycle to reconcile.  ``local_shared``
    contains only features computed inside the local process; it is never an
    outbound embedding payload.
    """

    pair_id: str = Field(min_length=1)
    pair_fingerprint: str = Field(min_length=1)
    left_event_id: str = Field(min_length=1)
    right_event_id: str = Field(min_length=1)
    structural_dimensions: dict[str, dict[str, Any]] = Field(default_factory=dict)
    matched_dimensions: list[str] = Field(default_factory=list)
    local_shared_features: dict[str, list[str]] = Field(default_factory=dict)
    embedding_similarity: float | None = Field(default=None, ge=-1, le=1)
    emotion_similarity: float | None = Field(default=None, ge=-1, le=1)
    display_reasons: list[str] = Field(default_factory=list)


class PatternBeliefMemory(MemoryNode):
    memory_type: Literal[MemoryType.PATTERN_BELIEF] = MemoryType.PATTERN_BELIEF
    pattern_name: str = Field(min_length=1)
    pattern_structure: PatternStructure = Field(default_factory=PatternStructure)
    pattern_type: PatternType = PatternType.NEUTRAL
    belief_hypotheses: list[str] = Field(default_factory=list)
    evidence_event_ids: list[str] = Field(default_factory=list)
    status: PatternStatus = PatternStatus.DORMANT
    clustering_method: ClusteringMethod = ClusteringMethod.MANUAL
    confidence: float | None = Field(default=None, ge=0, le=1)
    # Stable identity metadata lets a later confirmed candidate update the
    # same belief without overwriting its independent lifecycle state.
    pattern_key: str | None = None
    cluster_fingerprint: str | None = None
    source_insight_id: str | None = None
    evidence_review_status: Literal["current", "needs_review"] = "current"
    evidence_review_reason: str | None = None
    evidence_review_event_ids: list[str] = Field(default_factory=list)
    user_verified: bool = False


class ResourceMemory(MemoryNode):
    memory_type: Literal[MemoryType.RESOURCE] = MemoryType.RESOURCE
    name: str = Field(min_length=1)
    resource_type: ResourceType
    helps_with_emotion: list[str] = Field(default_factory=list)
    helps_with_condition: list[str] = Field(default_factory=list)
    usage_condition_details: str | None = None
    effective_when: list[str] = Field(default_factory=list)
    ineffective_when: list[str] = Field(default_factory=list)
    effect: str | None = None
    perceived_effectiveness: int | None = Field(default=None, ge=1, le=5)
    evidence_event_ids: list[str] = Field(default_factory=list)
    status: ResourceStatus = ResourceStatus.ACTIVE
    user_verified: bool = False


class ProfileClaimRevision(BaseModel):
    claim: str = Field(min_length=1)
    changed_at: datetime = Field(default_factory=utc_now)
    source_insight_id: str | None = None
    snapshot: dict[str, Any] | None = None


class ProfileClaim(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    section: ProfileSection
    field: str = Field(min_length=1)
    claim: str = Field(min_length=1)
    status: ProfileClaimStatus = ProfileClaimStatus.ACTIVE
    verification_status: VerificationStatus = VerificationStatus.USER_CONFIRMED
    confidence: float | None = Field(default=None, ge=0, le=1)
    evidence_event_ids: list[str] = Field(default_factory=list)
    source_memory_ids: list[str] = Field(default_factory=list)
    revision: int = Field(default=1, ge=1)
    review_history: list[dict[str, Any]] = Field(default_factory=list)
    review_request_key: str | None = None
    review_request_fingerprint: str | None = None
    evidence_versions: dict[str, str] = Field(default_factory=dict)
    evidence_review_status: Literal["current", "needs_review"] = "current"
    source_completeness: Literal["complete", "incomplete"] = "incomplete"
    counter_evidence_event_ids: list[str] = Field(default_factory=list)
    objective_stressor_event_ids: list[str] = Field(default_factory=list)
    adaptive_event_ids: list[str] = Field(default_factory=list)
    source_insight_ids: list[str] = Field(default_factory=list)
    scope_type: Literal["general", "conditional"] = "general"
    pattern_valence: Literal["maladaptive", "adaptive", "mixed"] = "mixed"
    support_weight: float = Field(default=0.0, ge=0)
    counter_weight: float = Field(default=0.0, ge=0)
    applicability_scope: list[str] = Field(default_factory=list)
    non_applicability_scope: list[str] = Field(default_factory=list)
    revision_history: list[ProfileClaimRevision] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class PersonRoleAssignment(BaseModel):
    """A role can change over time without multiplying the role enum."""

    role_label: PersonRoleLabel
    role_status: Literal["current", "former", "intermittent", "historical", "unknown"] = "unknown"
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    source: Literal["explicit_user", "confirmed_inference", "migrated"] = "confirmed_inference"
    custom_label: str | None = Field(default=None, max_length=120)


class PersonMention(BaseModel):
    """One event-local expression; it is not a long-term person node."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    user_id: str = Field(min_length=1)
    event_id: str = Field(min_length=1)
    mention_text: str = Field(min_length=1, max_length=160)
    normalized_text: str = ""
    mention_type: PersonMentionType = PersonMentionType.UNCERTAIN
    entity_kind: PersonEntityKind = PersonEntityKind.UNKNOWN
    appearance_context: PersonAppearanceContext = PersonAppearanceContext.UNKNOWN
    reference_resolution: PersonReferenceResolution = PersonReferenceResolution.UNRESOLVED
    local_entity_key: str | None = Field(default=None, max_length=120)
    raw_role_text: str | None = None
    role_domain: PersonRoleDomain | None = None
    role_label_candidates: list[PersonRoleLabel] = Field(default_factory=list)
    relationship_hint: RelationshipType | None = None
    identity_clues: list[str] = Field(default_factory=list)
    evidence_text: str | None = None
    context_signature: str | None = None
    confidence: float = Field(default=0.0, ge=0, le=1)
    resolution_status: PersonMentionResolutionStatus = PersonMentionResolutionStatus.UNRESOLVED
    resolved_person_id: str | None = None
    suppression_reason: str | None = None
    source: str = "event_extraction"
    is_dream_or_fictional: bool = False
    identity_event_version: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_entity_context(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        data = dict(value)
        mention_type = str(data.get("mention_type") or PersonMentionType.UNCERTAIN.value)
        if not data.get("entity_kind"):
            if str(data.get("relationship_hint") or "") == RelationshipType.PET.value:
                data["entity_kind"] = PersonEntityKind.PET.value
            elif mention_type == PersonMentionType.DREAM.value:
                data["entity_kind"] = PersonEntityKind.DREAM_CHARACTER.value
            elif mention_type == PersonMentionType.FICTIONAL.value:
                data["entity_kind"] = PersonEntityKind.FICTIONAL_CHARACTER.value
            elif mention_type == PersonMentionType.NON_PERSON.value:
                data["entity_kind"] = PersonEntityKind.UNKNOWN.value
            else:
                data["entity_kind"] = PersonEntityKind.REAL_PERSON.value
        if not data.get("appearance_context"):
            if mention_type == PersonMentionType.FICTIONAL.value:
                data["appearance_context"] = PersonAppearanceContext.FICTIONAL.value
            elif mention_type == PersonMentionType.DREAM.value or bool(data.get("is_dream_or_fictional")):
                data["appearance_context"] = PersonAppearanceContext.DREAM.value
            else:
                data["appearance_context"] = PersonAppearanceContext.REALITY.value
        return data


class PersonIdentityCandidate(BaseModel):
    """A persisted, deduplicated identity question shown to the user."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    user_id: str = Field(min_length=1)
    candidate_key: str = Field(min_length=1)
    entity_kind: PersonEntityKind = PersonEntityKind.UNKNOWN
    mention_ids: list[str] = Field(default_factory=list)
    candidate_kind: PersonIdentityCandidateKind = PersonIdentityCandidateKind.INSUFFICIENT_INFORMATION
    suggested_person_id: str | None = None
    possible_person_ids: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    score_components: dict[str, float] = Field(default_factory=dict)
    status: PersonIdentityCandidateStatus = PersonIdentityCandidateStatus.PENDING
    source_event_ids: list[str] = Field(default_factory=list)
    identity_event_version: str | None = None
    display_name: str = ""
    role_label_candidates: list[PersonRoleLabel] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    reviewed_at: datetime | None = None
    reviewed_by: str | None = None
    review_action: str | None = None
    review_note: str | None = None
    counter_evidence_event_ids: list[str] = Field(default_factory=list)
    objective_stressor_event_ids: list[str] = Field(default_factory=list)
    adaptive_event_ids: list[str] = Field(default_factory=list)
    source_insight_ids: list[str] = Field(default_factory=list)
    scope_type: Literal["general", "conditional"] = "general"
    pattern_valence: Literal["maladaptive", "adaptive", "mixed"] = "mixed"
    support_weight: float = Field(default=0.0, ge=0)
    counter_weight: float = Field(default=0.0, ge=0)
    applicability_scope: list[str] = Field(default_factory=list)
    non_applicability_scope: list[str] = Field(default_factory=list)
    revision_history: list[ProfileClaimRevision] = Field(default_factory=list)


class PersonIdentityCandidateReview(BaseModel):
    """Immutable audit record for an identity-candidate command.

    The candidate's single-value review fields remain a compatibility
    projection.  This record is the source of truth for repeated commands,
    identity corrections, and the mention/person/edge IDs affected by one
    transaction.
    """

    id: str = Field(default_factory=lambda: str(uuid4()))
    candidate_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    action: PersonIdentityCandidateReviewAction
    idempotency_key: str = Field(min_length=1, max_length=200)
    payload_fingerprint: str = Field(min_length=1, max_length=128)
    normalized_payload: dict[str, Any] = Field(default_factory=dict)
    candidate_snapshot: dict[str, Any] = Field(default_factory=dict)
    mention_ids: list[str] = Field(default_factory=list)
    person_ids: list[str] = Field(default_factory=list)
    edge_ids: list[str] = Field(default_factory=list)
    result_snapshot: dict[str, Any] = Field(default_factory=dict)
    reviewed_by: str = Field(min_length=1)
    created_at: datetime = Field(default_factory=utc_now)


class PersonIdentitySuppression(BaseModel):
    """A durable, scoped "do not prompt again" identity decision."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    store_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    source_candidate_id: str = Field(min_length=1)
    selected_mention_ids: list[str] = Field(default_factory=list)
    source_event_ids: list[str] = Field(default_factory=list)
    normalized_text: str = Field(min_length=1, max_length=120)
    context_signature: str | None = Field(default=None, max_length=500)
    identity_event_version: str | None = Field(default=None, max_length=128)
    matching_rule_version: str = Field(default="identity-suppression-v1", max_length=80)
    matched_rule: str = Field(default="user_selected", max_length=120)
    suggested_person_id: str | None = None
    active: bool = True
    created_by: str = Field(default="user", min_length=1, max_length=120)
    created_at: datetime = Field(default_factory=utc_now)
    reversed_by: str | None = None
    reversed_at: datetime | None = None
    restore_command_id: str | None = None
    history: list[dict[str, Any]] = Field(default_factory=list)


class IdentityPostprocessJob(BaseModel):
    """Auditable, idempotent person-identity post-processing attempt."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    user_id: str = Field(min_length=1)
    event_id: str = Field(min_length=1)
    identity_event_version: str = Field(min_length=1)
    extraction_policy_version: str = Field(min_length=1)
    source: str = Field(default="event_extraction", min_length=1, max_length=80)
    person_mentions_payload: list[dict[str, Any]] = Field(default_factory=list)
    identity_input_snapshot: dict[str, Any] = Field(default_factory=dict)
    status: IdentityPostprocessJobStatus = IdentityPostprocessJobStatus.PENDING
    attempt_count: int = Field(default=0, ge=0)
    last_error: str | None = None
    next_retry_at: datetime | None = None
    claimed_at: datetime | None = None
    claim_token: str | None = None
    finished_at: datetime | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @property
    def idempotency_key(self) -> str:
        return ":".join(
            (self.event_id, self.identity_event_version, self.extraction_policy_version)
        )

    @property
    def raw_person_mentions(self) -> list[dict[str, Any]]:
        """Compatibility name used by retry callers and audit tooling."""

        return self.person_mentions_payload


class UserDynamicsProfile(MemoryNode):
    """Second-layer profile; flexible sections allow gradual MVP enrichment."""

    memory_type: Literal[MemoryType.USER_DYNAMICS_PROFILE] = MemoryType.USER_DYNAMICS_PROFILE
    emotion_dynamics: list[ProfileClaim] = Field(default_factory=list)
    relationship_dynamics: list[ProfileClaim] = Field(default_factory=list)
    meaning_system: list[ProfileClaim] = Field(default_factory=list)
    regulation_system: list[ProfileClaim] = Field(default_factory=list)
    metacognition_system: list[ProfileClaim] = Field(default_factory=list)
    evidence_event_ids: list[str] = Field(default_factory=list)
    analysis_event_versions: dict[str, str] = Field(default_factory=dict)
    last_profile_analysis_at: datetime | None = None
    profile_analysis_version: str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    user_verified: bool = False

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_sections(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        data = dict(value)
        for section in ProfileSection:
            raw = data.get(section.value)
            if not isinstance(raw, dict):
                continue
            claims: list[dict[str, Any]] = []
            for field_name, field_value in raw.items():
                values = field_value if isinstance(field_value, list) else [field_value]
                for item in values:
                    if item in (None, "", [], {}):
                        continue
                    claim_text = item if isinstance(item, str) else str(item)
                    claims.append(
                        {
                            "section": section.value,
                            "field": str(field_name),
                            "claim": claim_text,
                            "verification_status": VerificationStatus.USER_CONFIRMED.value
                            if data.get("user_verified")
                            else VerificationStatus.UNREVIEWED.value,
                        }
                    )
            data[section.value] = claims
        return data

    @model_validator(mode="after")
    def sync_legacy_user_verified(self) -> "UserDynamicsProfile":
        active = [claim for section in ProfileSection for claim in getattr(self, section.value)]
        self.user_verified = bool(active) and all(
            claim.verification_status in {
                VerificationStatus.USER_CONFIRMED,
                VerificationStatus.USER_CORRECTED,
            }
            for claim in active
        )
        return self


class Edge(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    user_id: str = Field(min_length=1)
    memory_type: Literal[MemoryType.EDGE] = MemoryType.EDGE
    source_id: str = Field(min_length=1)
    target_id: str = Field(min_length=1)
    edge_type: EdgeType
    status: EdgeStatus = EdgeStatus.PROPOSED
    confidence: float | None = Field(default=None, ge=0, le=1)
    properties: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def reject_self_loop(self) -> "Edge":
        if self.source_id == self.target_id:
            raise ValueError("图谱边的起点和终点不能相同")
        return self


MemoryRecord = (
    EventMemory
    | BasicFactMemory
    | PersonMemory
    | DialogueInsight
    | AnswerMemory
    | PatternBeliefMemory
    | ResourceMemory
    | UserDynamicsProfile
)
