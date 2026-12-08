"""Central, read-only purpose eligibility for memory records.

Domain models keep their own lifecycle and review fields.  This module does
not introduce a second lifecycle or write any state; it translates those
fields into a small purpose-specific decision that read projections and
command pre-submit checks can share.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable

from .enums import (
    AnswerMemoryStatus,
    AnswerStatus,
    DialogueInsightStatus,
    EventStatus,
    MemoryOrigin,
    PatternStatus,
    PersonStatus,
    ProfileClaimStatus,
    ResourceStatus,
    SensitivityLevel,
    StrEnum,
    VerificationStatus,
)
from .models import (
    AnswerMemory,
    DialogueInsight,
    EventMemory,
    PatternBeliefMemory,
    PersonMemory,
    ProfileClaim,
    ResourceMemory,
    UserDynamicsProfile,
)
from .source_archive import is_source_archive


class EligibilityPurpose(StrEnum):
    """The operation that is asking whether a record may be used."""

    RECALL = "recall"
    AGGREGATE = "aggregate"
    PROFILE_SOURCE = "profile_source"
    PROMOTE = "promote"
    REVIEW_EVIDENCE = "review_evidence"


REVIEWED_VERIFICATION_STATUSES = frozenset(
    {
        VerificationStatus.USER_CONFIRMED,
        VerificationStatus.USER_CORRECTED,
    }
)


@dataclass(frozen=True, slots=True)
class EligibilityResult:
    """Stable, serializable result of one purpose-specific check."""

    purpose: str
    eligible: bool
    reasons: tuple[str, ...] = ()
    node_id: str | None = None
    evidence_ids: tuple[str, ...] = ()
    stale_evidence_ids: tuple[str, ...] = ()

    @property
    def sendable(self) -> bool:
        """Whether the record may be represented in an AI-facing projection."""

        return self.eligible and "source_archive_provenance_only" not in self.reasons

    def as_dict(self) -> dict[str, Any]:
        return {
            "purpose": self.purpose,
            "eligible": self.eligible,
            "sendable": self.sendable,
            "reasons": list(self.reasons),
            "node_id": self.node_id,
            "evidence_ids": list(self.evidence_ids),
            "stale_evidence_ids": list(self.stale_evidence_ids),
        }


def evaluate(
    node: Any,
    purpose: EligibilityPurpose | str,
    *,
    user_id: str | None = None,
    repository: Any | None = None,
    get_memory: Callable[[str], Any] | None = None,
    allow_source_archive_provenance: bool | None = None,
) -> EligibilityResult:
    """Evaluate one record without changing it or reconciling storage.

    ``aggregate`` may use a manually authored source archive as provenance
    for an already saved answer.  That narrow compatibility rule never makes
    the raw archive body sendable; callers should use ``sendable`` before an
    external model call.
    """

    normalized_purpose = _purpose_value(purpose)
    if get_memory is None and repository is not None:
        get_memory = getattr(repository, "get_memory", None)
    allow_archive = (
        normalized_purpose == EligibilityPurpose.AGGREGATE.value
        if allow_source_archive_provenance is None
        else bool(allow_source_archive_provenance)
    )
    node_id = str(getattr(node, "id", "")).strip() or None
    if node is None:
        return _result(normalized_purpose, False, "memory_missing")

    actual_user_id = str(getattr(node, "user_id", "") or "").strip()
    if user_id and actual_user_id and actual_user_id != user_id:
        return _result(normalized_purpose, False, "foreign_user", node_id=node_id)

    lifecycle_kind = _lifecycle_entity_kind(node)
    lifecycle_user_id = user_id or actual_user_id
    lifecycle_reader = getattr(repository, "is_lifecycle_retired", None)
    if (
        lifecycle_kind
        and lifecycle_user_id
        and callable(lifecycle_reader)
        and lifecycle_reader(lifecycle_user_id, lifecycle_kind, node_id or "")
    ):
        return _result(normalized_purpose, False, "user_retired")

    if isinstance(node, EventMemory):
        result = _evaluate_event(
            node,
            normalized_purpose,
            allow_source_archive_provenance=allow_archive,
            repository=repository,
        )
    elif isinstance(node, AnswerMemory):
        result = _evaluate_answer(
            node,
            normalized_purpose,
            get_memory=get_memory,
            allow_source_archive_provenance=allow_archive,
            repository=repository,
        )
    elif isinstance(node, PatternBeliefMemory):
        result = _evaluate_pattern(
            node,
            normalized_purpose,
            get_memory=get_memory,
            allow_source_archive_provenance=allow_archive,
            repository=repository,
        )
    elif isinstance(node, ResourceMemory):
        result = _evaluate_resource(
            node,
            normalized_purpose,
            get_memory=get_memory,
            allow_source_archive_provenance=allow_archive,
            repository=repository,
        )
    elif isinstance(node, PersonMemory):
        result = _evaluate_person(node, normalized_purpose)
    elif isinstance(node, DialogueInsight):
        result = _evaluate_insight(
            node,
            normalized_purpose,
            get_memory=get_memory,
            repository=repository,
        )
    elif isinstance(node, ProfileClaim):
        result = _evaluate_profile_claim(
            node,
            normalized_purpose,
            user_id=user_id,
            get_memory=get_memory,
            allow_source_archive_provenance=allow_archive,
            repository=repository,
        )
    elif isinstance(node, UserDynamicsProfile):
        result = _evaluate_profile(
            node,
            normalized_purpose,
            get_memory=get_memory,
        )
    else:
        result = _result(normalized_purpose, False, "unsupported_memory_type")
    return EligibilityResult(
        purpose=result.purpose,
        eligible=result.eligible,
        reasons=result.reasons,
        node_id=node_id,
        evidence_ids=result.evidence_ids,
        stale_evidence_ids=result.stale_evidence_ids,
    )


def is_eligible(
    node: Any,
    purpose: EligibilityPurpose | str,
    **kwargs: Any,
) -> bool:
    """Boolean convenience wrapper for read projections and commands."""

    return evaluate(node, purpose, **kwargs).eligible


def validate_sources(
    user_id: str,
    source_ids: Iterable[str],
    *,
    purpose: EligibilityPurpose | str = EligibilityPurpose.RECALL,
    repository: Any | None = None,
    get_memory: Callable[[str], Any] | None = None,
) -> list[EligibilityResult]:
    """Evaluate a list of source IDs, including missing IDs, in one call."""

    if get_memory is None and repository is not None:
        get_memory = getattr(repository, "get_memory", None)
    results: list[EligibilityResult] = []
    for raw_id in dict.fromkeys(str(value).strip() for value in source_ids if str(value).strip()):
        node = get_memory(raw_id) if callable(get_memory) else None
        results.append(
            evaluate(
                node,
                purpose,
                user_id=user_id,
                get_memory=get_memory,
                repository=repository,
            )
        )
    return results


def _purpose_value(value: EligibilityPurpose | str) -> str:
    raw = str(getattr(value, "value", value) or "").strip()
    if raw not in {item.value for item in EligibilityPurpose}:
        raise ValueError(f"未知资格用途：{value}")
    return raw


def _result(
    purpose: str,
    eligible: bool,
    *reasons: str,
    node_id: str | None = None,
    evidence_ids: Iterable[str] = (),
    stale_evidence_ids: Iterable[str] = (),
) -> EligibilityResult:
    stable_reasons = tuple(dict.fromkeys(str(reason) for reason in reasons if str(reason)))
    return EligibilityResult(
        purpose=purpose,
        eligible=eligible,
        reasons=stable_reasons,
        node_id=node_id,
        evidence_ids=tuple(dict.fromkeys(str(value) for value in evidence_ids if str(value))),
        stale_evidence_ids=tuple(
            dict.fromkeys(str(value) for value in stale_evidence_ids if str(value))
        ),
    )


def _enum_value(value: Any) -> str:
    return str(getattr(value, "value", value) or "")


def _lifecycle_entity_kind(node: Any) -> str | None:
    if isinstance(node, ResourceMemory):
        return "resource"
    if isinstance(node, PatternBeliefMemory):
        return "pattern"
    if isinstance(node, AnswerMemory):
        return "answer"
    if isinstance(node, ProfileClaim):
        return "profile_claim"
    return None


def _evaluate_event(
    node: EventMemory,
    purpose: str,
    *,
    allow_source_archive_provenance: bool,
    repository: Any | None = None,
) -> EligibilityResult:
    if purpose == EligibilityPurpose.PROFILE_SOURCE.value:
        return _result(purpose, False, "event_not_profile_source")
    if _enum_value(node.verification_status) == VerificationStatus.REJECTED.value:
        return _result(purpose, False, "user_rejected")
    if is_source_archive(node):
        if allow_source_archive_provenance and node.status in {
            EventStatus.ACTIVE,
            EventStatus.REVISED,
        }:
            return _result(purpose, True, "source_archive_provenance_only")
        return _result(purpose, False, "source_archived")
    if node.status in {EventStatus.RETIRED, EventStatus.DISCARDED}:
        return _result(purpose, False, "lifecycle_retired")
    allowed_statuses = {EventStatus.ACTIVE, EventStatus.REVISED}
    if purpose == EligibilityPurpose.REVIEW_EVIDENCE.value:
        allowed_statuses.update({EventStatus.PENDING, EventStatus.NEEDS_REVIEW})
    if node.status not in allowed_statuses:
        return _result(purpose, False, "lifecycle_not_current")
    currency_reader = getattr(repository, "event_source_currency", None)
    if callable(currency_reader):
        currency = str(currency_reader(node.user_id, node.id) or "current")
        if currency != "current":
            return _result(
                purpose,
                False,
                "stale_source" if currency == "stale_source" else currency,
            )
    if (
        purpose == EligibilityPurpose.REVIEW_EVIDENCE.value
        and node.status in {EventStatus.PENDING, EventStatus.NEEDS_REVIEW}
        and node.sensitivity == SensitivityLevel.TRAUMA
    ):
        return _result(purpose, False, "sensitivity_requires_event_review")
    return _result(purpose, True)


def _evaluate_answer(
    node: AnswerMemory,
    purpose: str,
    *,
    get_memory: Callable[[str], Any] | None,
    allow_source_archive_provenance: bool,
    repository: Any | None,
) -> EligibilityResult:
    if _enum_value(node.verification_status) == VerificationStatus.REJECTED.value:
        return _result(purpose, False, "user_rejected")
    if node.status == AnswerMemoryStatus.RETIRED or node.answer_status == AnswerStatus.RETIRED:
        return _result(purpose, False, "lifecycle_retired")
    if node.status not in {AnswerMemoryStatus.ACTIVE, AnswerMemoryStatus.REVISED}:
        return _result(purpose, False, "lifecycle_not_current")
    if purpose == EligibilityPurpose.AGGREGATE.value and (
        node.source_answer_ids or node.aggregation_key
    ):
        return _result(purpose, False, "not_single_event_answer")
    if purpose in {
        EligibilityPurpose.AGGREGATE.value,
        EligibilityPurpose.PROFILE_SOURCE.value,
        EligibilityPurpose.PROMOTE.value,
    } and node.verification_status not in REVIEWED_VERIFICATION_STATUSES:
        return _result(purpose, False, "unconfirmed")
    if (
        purpose == EligibilityPurpose.RECALL.value
        and node.origin == MemoryOrigin.SYSTEM_INFERRED
        and node.verification_status not in REVIEWED_VERIFICATION_STATUSES
    ):
        return _result(purpose, False, "unconfirmed")
    evidence_ids = _node_evidence_ids(node)
    result = _evaluate_evidence(
        node.user_id,
        evidence_ids,
        purpose=purpose,
        get_memory=get_memory,
        expected_versions=getattr(node, "evidence_versions", None),
        allow_source_archive_provenance=allow_source_archive_provenance,
        repository=repository,
    )
    if not result.eligible:
        return result
    if node.source_answer_ids and callable(get_memory):
        for source_id in node.source_answer_ids:
            source = get_memory(source_id)
            source_result = evaluate(
                source,
                EligibilityPurpose.AGGREGATE,
                user_id=node.user_id,
                get_memory=get_memory,
                allow_source_archive_provenance=allow_source_archive_provenance,
                repository=repository,
            )
            if not source_result.eligible:
                return _result(purpose, False, "source_not_eligible")
            expected = node.source_answer_versions.get(source_id)
            if expected and getattr(source, "updated_at", None) is not None:
                if expected != source.updated_at.isoformat():
                    return _result(
                        purpose,
                        False,
                        "evidence_stale",
                        stale_evidence_ids=[source_id],
                    )
    return _result(purpose, True, evidence_ids=evidence_ids)


def _evaluate_pattern(
    node: PatternBeliefMemory,
    purpose: str,
    *,
    get_memory: Callable[[str], Any] | None,
    allow_source_archive_provenance: bool,
    repository: Any | None,
) -> EligibilityResult:
    if _enum_value(node.verification_status) == VerificationStatus.REJECTED.value:
        return _result(purpose, False, "user_rejected")
    if node.status == PatternStatus.RETIRED:
        return _result(purpose, False, "lifecycle_retired")
    if not node.user_verified or node.verification_status not in REVIEWED_VERIFICATION_STATUSES:
        return _result(purpose, False, "unconfirmed")
    if node.evidence_review_status != "current":
        return _result(purpose, False, "evidence_stale")
    evidence_ids = _node_evidence_ids(node)
    return _evaluate_evidence(
        node.user_id,
        evidence_ids,
        purpose=purpose,
        get_memory=get_memory,
        allow_source_archive_provenance=allow_source_archive_provenance,
        repository=repository,
    )


def _evaluate_resource(
    node: ResourceMemory,
    purpose: str,
    *,
    get_memory: Callable[[str], Any] | None,
    allow_source_archive_provenance: bool,
    repository: Any | None,
) -> EligibilityResult:
    if _enum_value(node.verification_status) == VerificationStatus.REJECTED.value:
        return _result(purpose, False, "user_rejected")
    if node.status == ResourceStatus.RETIRED:
        return _result(purpose, False, "lifecycle_retired")
    if node.status != ResourceStatus.ACTIVE:
        return _result(purpose, False, "lifecycle_not_current")
    if node.verification_status not in REVIEWED_VERIFICATION_STATUSES:
        return _result(purpose, False, "unconfirmed")
    if independent_resource_source_ids(node, get_memory):
        return _result(purpose, True)
    return _evaluate_evidence(
        node.user_id,
        _node_evidence_ids(node),
        purpose=purpose,
        get_memory=get_memory,
        allow_source_archive_provenance=allow_source_archive_provenance,
        repository=repository,
    )


def _evaluate_person(node: PersonMemory, purpose: str) -> EligibilityResult:
    if node.status in {
        PersonStatus.IGNORED,
        PersonStatus.MERGED,
        PersonStatus.ARCHIVED,
    }:
        return _result(purpose, False, "person_not_active")
    if node.status != PersonStatus.ACTIVE:
        return _result(purpose, False, "lifecycle_not_current")
    if purpose in {
        EligibilityPurpose.PROFILE_SOURCE.value,
        EligibilityPurpose.PROMOTE.value,
    } and node.verification_status not in REVIEWED_VERIFICATION_STATUSES:
        return _result(purpose, False, "unconfirmed")
    return _result(purpose, True)


def _evaluate_insight(
    node: DialogueInsight,
    purpose: str,
    *,
    get_memory: Callable[[str], Any] | None,
    repository: Any | None,
) -> EligibilityResult:
    if _enum_value(node.verification_status) == VerificationStatus.REJECTED.value:
        return _result(purpose, False, "user_rejected")
    if node.status in {DialogueInsightStatus.RETIRED, DialogueInsightStatus.DISCARDED}:
        return _result(purpose, False, "lifecycle_retired")
    if purpose == EligibilityPurpose.PROMOTE.value:
        if node.status not in {
            DialogueInsightStatus.PENDING,
            DialogueInsightStatus.EDITING,
            DialogueInsightStatus.ACCEPTED,
        }:
            return _result(purpose, False, "lifecycle_not_current")
        return _evaluate_evidence(
            node.user_id,
            node.source_event_ids,
            purpose=purpose,
            get_memory=get_memory,
            allow_source_archive_provenance=False,
            repository=repository,
        )
    if purpose == EligibilityPurpose.RECALL.value and node.status == DialogueInsightStatus.PROMOTED:
        return _evaluate_evidence(
            node.user_id,
            node.source_event_ids,
            purpose=purpose,
            get_memory=get_memory,
            allow_source_archive_provenance=False,
            repository=repository,
        )
    return _result(purpose, False, "insight_not_promoted")


def _evaluate_profile_claim(
    node: ProfileClaim,
    purpose: str,
    *,
    user_id: str | None,
    get_memory: Callable[[str], Any] | None,
    allow_source_archive_provenance: bool,
    repository: Any | None,
) -> EligibilityResult:
    if node.status == ProfileClaimStatus.RETIRED:
        return _result(purpose, False, "lifecycle_retired")
    if node.verification_status not in REVIEWED_VERIFICATION_STATUSES:
        return _result(purpose, False, "unconfirmed")
    if node.evidence_review_status != "current":
        return _result(purpose, False, "evidence_stale")
    evidence = _evaluate_evidence(
        user_id or "",
        node.evidence_event_ids,
        purpose=purpose,
        get_memory=get_memory,
        expected_versions=node.evidence_versions,
        allow_source_archive_provenance=allow_source_archive_provenance,
        repository=repository,
    )
    if not evidence.eligible:
        return evidence
    for source_id in node.source_memory_ids:
        source = get_memory(source_id) if callable(get_memory) else None
        source_result = evaluate(
            source,
            EligibilityPurpose.PROFILE_SOURCE,
            user_id=user_id,
            get_memory=get_memory,
            allow_source_archive_provenance=allow_source_archive_provenance,
            repository=repository,
        )
        if not source_result.eligible:
            return _result(purpose, False, "source_not_eligible")
        expected = node.evidence_versions.get(source_id)
        if expected and getattr(source, "updated_at", None) is not None:
            if expected != source.updated_at.isoformat():
                return _result(
                    purpose,
                    False,
                    "evidence_stale",
                    stale_evidence_ids=[source_id],
                )
    return _result(
        purpose,
        True,
        evidence_ids=[*node.evidence_event_ids, *node.source_memory_ids],
    )


def _evaluate_profile(
    node: UserDynamicsProfile,
    purpose: str,
    *,
    get_memory: Callable[[str], Any] | None,
) -> EligibilityResult:
    # The profile node is a container.  Its claims are filtered individually
    # before display or external use, so one stale claim must not make the
    # otherwise harmless container look like an invalid source ID.
    del get_memory
    return _result(purpose, True)


def independent_resource_source_ids(node: Any, get_memory: Callable[[str], Any] | None) -> tuple[str, ...]:
    """A bare user statement has its own source; related usage is not its basis.

    Effect and usage-condition claims still depend on event evidence. Origin
    alone cannot turn those claims, or a model-inferred resource, independent.
    """
    if (not isinstance(node, ResourceMemory) or node.origin != MemoryOrigin.EXPLICIT_USER
            or node.verification_status not in REVIEWED_VERIFICATION_STATUSES
            or not node.source_archive_versions or not callable(get_memory)):
        return ()
    if any((node.helps_with_emotion, node.helps_with_condition, node.usage_condition_details,
            node.effective_when, node.ineffective_when, node.effect,
            node.perceived_effectiveness is not None)):
        return ()
    from .source_archive import source_archive_text
    from .source_extraction_versions import source_input_fingerprint

    for identity, version in node.source_archive_versions.items():
        source = get_memory(identity)
        if (not is_source_archive(source) or source.user_id != node.user_id
                or source_input_fingerprint(source) != version
                or node.name not in source_archive_text(source)):
            return ()
    return tuple(node.source_archive_versions)


def required_memory_dependencies(node: Any, get_memory: Callable[[str], Any]) -> set[str]:
    sources = independent_resource_source_ids(node, get_memory)
    if sources:
        return set(sources)
    return {identity for field in ('source_event_ids', 'evidence_event_ids', 'source_answer_ids')
            for identity in getattr(node, field, ())}


def _node_evidence_ids(node: Any) -> list[str]:
    values: list[str] = []
    for field in ("source_event_ids", "evidence_event_ids"):
        raw = getattr(node, field, None)
        if isinstance(raw, (list, tuple, set, frozenset)):
            values.extend(str(value).strip() for value in raw if str(value).strip())
    return list(dict.fromkeys(values))


def _evaluate_evidence(
    user_id: str,
    evidence_ids: Iterable[str],
    *,
    purpose: str,
    get_memory: Callable[[str], Any] | None,
    expected_versions: dict[str, str] | None = None,
    allow_source_archive_provenance: bool = False,
    repository: Any | None = None,
) -> EligibilityResult:
    stable_ids = list(dict.fromkeys(str(value).strip() for value in evidence_ids if str(value).strip()))
    if not stable_ids:
        return _result(purpose, True, evidence_ids=stable_ids)
    if not callable(get_memory):
        return _result(purpose, False, "evidence_missing", evidence_ids=stable_ids)
    stale_ids: list[str] = []
    reasons: list[str] = []
    for evidence_id in stable_ids:
        evidence = get_memory(evidence_id)
        if evidence is None:
            reasons.append("evidence_missing")
            continue
        if isinstance(evidence, EventMemory):
            event_result = _evaluate_event(
                evidence,
                EligibilityPurpose.RECALL.value,
                allow_source_archive_provenance=allow_source_archive_provenance,
                repository=repository,
            )
            if not event_result.eligible:
                if "source_archived" in event_result.reasons:
                    reasons.append("source_archived")
                elif "user_rejected" in event_result.reasons:
                    reasons.append("evidence_ineligible")
                else:
                    reasons.append("evidence_not_current")
        else:
            status = _enum_value(getattr(evidence, "status", ""))
            verification = _enum_value(getattr(evidence, "verification_status", ""))
            if verification == VerificationStatus.REJECTED.value:
                reasons.append("evidence_ineligible")
            elif status in {"retired", "discarded", "archived", "ignored", "merged"}:
                reasons.append("evidence_ineligible")
        expected = (expected_versions or {}).get(evidence_id)
        actual = getattr(evidence, "updated_at", None)
        if expected and actual is not None and expected != actual.isoformat():
            stale_ids.append(evidence_id)
    if stale_ids:
        reasons.append("evidence_stale")
    if reasons:
        return _result(
            purpose,
            False,
            *reasons,
            evidence_ids=stable_ids,
            stale_evidence_ids=stale_ids,
        )
    return _result(purpose, True, evidence_ids=stable_ids)
