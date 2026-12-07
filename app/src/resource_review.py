"""Pure policy for reviewing one contextual resource effect candidate."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping

from .enums import InsightReviewAction


class CandidateEffectDisposition(str, Enum):
    NONE = "none"
    SAVE = "save"
    PRESERVE_DRAFT = "preserve_draft"
    DISCARD_INCOMPLETE = "discard_incomplete"
    CLEAR = "clear"


class ResourceEffectField(str, Enum):
    DECISION = "effect_decision"
    CONTEXT = "effect_context"
    EVIDENCE_TEXT = "effect_evidence_text"


@dataclass(frozen=True)
class CandidateEffectSubmission:
    action: InsightReviewAction
    decision: str | None
    context: Any
    evidence_text: str
    edited_fields: frozenset[ResourceEffectField]
    continuing_saved_draft: bool
    explicit_opt_out: bool


@dataclass(frozen=True)
class CandidateEffectResolution:
    disposition: CandidateEffectDisposition
    decision: str | None
    context: Any
    evidence_text: str
    missing_fields: tuple[ResourceEffectField, ...]


def resource_effect_intent(payload: Mapping[str, Any]) -> str:
    """Return the review command's stable effect-intent discriminator."""

    if payload.get("effect_review_requested") is False:
        return "clear"
    if payload.get("effect_review_requested") is True or any(
        field.value in payload for field in ResourceEffectField
    ):
        return "submitted"
    return "omitted"


def resource_effect_fingerprint_discriminator(
    payload: Mapping[str, Any],
) -> str | None:
    """Add a fingerprint marker only when the legacy payload cannot express intent."""

    intent = resource_effect_intent(payload)
    if intent == "clear":
        return intent
    if intent != "submitted":
        return None
    has_legacy_effect_value = (
        bool(str(payload.get("effect_decision") or "").strip())
        or effect_context_has_content(payload.get("effect_context"))
        or bool(str(payload.get("effect_evidence_text") or "").strip())
    )
    return None if has_legacy_effect_value else intent


def normalize_effect_decision(value: Any) -> str | None:
    normalized = str(value or "").strip().lower()
    normalized = {
        "有效": "effective",
        "无效": "ineffective",
        "副作用": "ineffective",
    }.get(normalized, normalized)
    return normalized if normalized in {"effective", "ineffective"} else None


def effect_context_has_content(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, Mapping):
        return any(effect_context_has_content(child) for child in value.values())
    if isinstance(value, (list, tuple)):
        return any(effect_context_has_content(child) for child in value)
    return value is not None


def resolve_candidate_effect_submission(
    submission: CandidateEffectSubmission,
) -> CandidateEffectResolution:
    """Resolve one candidate effect without touching persistence."""

    if submission.explicit_opt_out:
        return CandidateEffectResolution(
            disposition=CandidateEffectDisposition.CLEAR,
            decision=None,
            context="",
            evidence_text="",
            missing_fields=(),
        )

    decision = normalize_effect_decision(submission.decision)
    context = submission.context
    evidence_text = str(submission.evidence_text or "").strip()[:2_000]
    has_any_effect_value = (
        bool(str(submission.decision or "").strip())
        or effect_context_has_content(context)
        or bool(evidence_text)
    )
    if not has_any_effect_value and not submission.continuing_saved_draft:
        return CandidateEffectResolution(
            disposition=CandidateEffectDisposition.NONE,
            decision=None,
            context="",
            evidence_text="",
            missing_fields=(),
        )

    missing_fields: list[ResourceEffectField] = []
    if decision is None:
        missing_fields.append(ResourceEffectField.DECISION)
    if not effect_context_has_content(context):
        missing_fields.append(ResourceEffectField.CONTEXT)
    if not missing_fields:
        return CandidateEffectResolution(
            disposition=CandidateEffectDisposition.SAVE,
            decision=decision,
            context=context,
            evidence_text=evidence_text,
            missing_fields=(),
        )

    preserve_draft = (
        submission.action == InsightReviewAction.CORRECT
        and (bool(submission.edited_fields) or submission.continuing_saved_draft)
    )
    return CandidateEffectResolution(
        disposition=(
            CandidateEffectDisposition.PRESERVE_DRAFT
            if preserve_draft
            else CandidateEffectDisposition.DISCARD_INCOMPLETE
        ),
        decision=decision,
        context=context,
        evidence_text=evidence_text,
        missing_fields=tuple(missing_fields) if preserve_draft else (),
    )
