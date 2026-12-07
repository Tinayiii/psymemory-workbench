"""Lifecycle policy shared by insight evidence invalidation workflows."""

from __future__ import annotations

from .enums import InsightPayloadKind
from .models import DialogueInsight


def should_preserve_candidate_after_evidence_loss(insight: DialogueInsight) -> bool:
    """Keep profile candidates so their frozen evidence can show as stale."""

    return insight.payload_kind == InsightPayloadKind.USER_PROFILE_FIELD
