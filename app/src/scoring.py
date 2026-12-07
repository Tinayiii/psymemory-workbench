"""Confidence and weighted similarity helpers."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from math import sqrt

from .enums import MemoryOrigin, VerificationStatus
from typing import Any, Callable

from .env_loader import load_local_env


DEFAULT_CONFIDENCE_HALF_LIFE_DAYS = 1095.0
DEFAULT_CONFIDENCE_MIN_TIME_WEIGHT = 0.25
DEFAULT_CONFIDENCE = 0.5


@dataclass(frozen=True, slots=True)
class ConfidenceSettings:
    half_life_days: float = DEFAULT_CONFIDENCE_HALF_LIFE_DAYS
    min_time_weight: float = DEFAULT_CONFIDENCE_MIN_TIME_WEIGHT
    default_confidence: float = DEFAULT_CONFIDENCE


def load_confidence_settings() -> ConfidenceSettings:
    load_local_env()
    return ConfidenceSettings(
        half_life_days=max(1.0, _float_env("PSY_CONFIDENCE_HALF_LIFE_DAYS", DEFAULT_CONFIDENCE_HALF_LIFE_DAYS)),
        min_time_weight=_clamp(_float_env("PSY_CONFIDENCE_MIN_TIME_WEIGHT", DEFAULT_CONFIDENCE_MIN_TIME_WEIGHT)),
        default_confidence=_clamp(_float_env("PSY_CONFIDENCE_DEFAULT", DEFAULT_CONFIDENCE)),
    )


def effective_event_confidence(
    raw_confidence: Any,
    *,
    occurred_at: datetime | None,
    created_at: datetime | None = None,
    now: datetime | None = None,
    settings: ConfidenceSettings | None = None,
) -> float:
    settings = settings or load_confidence_settings()
    base = _optional_confidence(raw_confidence, settings.default_confidence)
    weight = time_weight(
        occurred_at,
        created_at=created_at,
        now=now,
        settings=settings,
    )
    return round(_clamp(base * weight), 4)


def time_weight(
    occurred_at: datetime | None,
    *,
    created_at: datetime | None = None,
    now: datetime | None = None,
    settings: ConfidenceSettings | None = None,
) -> float:
    settings = settings or load_confidence_settings()
    if occurred_at is None:
        return 1.0
    now = _aware(now or datetime.now(timezone.utc))
    occurred_at = _aware(occurred_at)
    age_days = max(0.0, (now - occurred_at).total_seconds() / 86400)
    weight = 0.5 ** (age_days / settings.half_life_days)
    return round(max(settings.min_time_weight, weight), 4)


def retrieval_confidence(memory: Any) -> float:
    return _optional_confidence(getattr(memory, "confidence", None), DEFAULT_CONFIDENCE)


def verification_weight(memory: Any) -> float:
    status = getattr(memory, "verification_status", VerificationStatus.UNREVIEWED)
    origin = getattr(memory, "origin", MemoryOrigin.LEGACY)
    if status == VerificationStatus.REJECTED:
        return 0.0
    if status in {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}:
        return 1.0
    if origin == MemoryOrigin.SYSTEM_EXTRACTED:
        return 0.75
    return 0.6


def event_similarity_metrics(
    left: Any,
    right: Any,
    *,
    raw_score: float,
    pattern_structure: dict[str, Any],
    canonical_signal_values: Callable[[list[dict[str, Any]], str], set[str]],
) -> dict[str, float]:
    event_confidence = _mean([retrieval_confidence(left), retrieval_confidence(right)])
    signal_confidences: list[float] = []
    for left_signals, right_signals, key, structure_key in (
        (getattr(left, "schema_signals", []), getattr(right, "schema_signals", []), "schema", "schema_keys"),
        (getattr(left, "schema_mode_signals", []), getattr(right, "schema_mode_signals", []), "mode", "mode_keys"),
        (getattr(left, "schema_mode_signals", []), getattr(right, "schema_mode_signals", []), "coping_style", "coping_styles"),
    ):
        shared = pattern_structure.get(structure_key)
        if not isinstance(shared, list) or not shared:
            continue
        signal_confidences.append(
            _shared_signal_confidence(left_signals, right_signals, key, shared, canonical_signal_values)
        )
    signal_confidence = _mean(signal_confidences) if signal_confidences else event_confidence
    combined_confidence = _clamp(sqrt(event_confidence * signal_confidence))
    weighted_score = round(raw_score * combined_confidence, 2)
    return {
        "raw_score": round(float(raw_score), 2),
        "weighted_score": weighted_score,
        "event_confidence": round(event_confidence, 4),
        "signal_confidence": round(signal_confidence, 4),
        "confidence": round(combined_confidence, 4),
    }


def cluster_confidence(
    *,
    event_count: int,
    edge_confidences: list[float],
    event_confidences: list[float],
) -> float:
    if event_count < 2:
        return 0.0
    support = min(1.0, event_count / 5)
    edge_confidence = _mean(edge_confidences) if edge_confidences else DEFAULT_CONFIDENCE
    event_confidence = _mean(event_confidences) if event_confidences else DEFAULT_CONFIDENCE
    return round(_clamp((support * 0.35) + (edge_confidence * 0.45) + (event_confidence * 0.20)), 4)


def _shared_signal_confidence(
    left_signals: list[dict[str, Any]],
    right_signals: list[dict[str, Any]],
    key: str,
    shared_values: list[str],
    canonical_signal_values: Callable[[list[dict[str, Any]], str], set[str]],
) -> float:
    shared = set(shared_values)
    values = []
    for value in shared:
        left_conf = _max_confidence_for_signal(left_signals, key, value, canonical_signal_values)
        right_conf = _max_confidence_for_signal(right_signals, key, value, canonical_signal_values)
        values.append(_mean([left_conf, right_conf]))
    return _mean(values) if values else DEFAULT_CONFIDENCE


def _max_confidence_for_signal(
    signals: list[dict[str, Any]],
    key: str,
    canonical_value: str,
    canonical_signal_values: Callable[[list[dict[str, Any]], str], set[str]],
) -> float:
    confidences = []
    for signal in signals:
        if not isinstance(signal, dict):
            continue
        if canonical_value not in canonical_signal_values([signal], key):
            continue
        confidences.append(_optional_confidence(signal.get("confidence"), DEFAULT_CONFIDENCE))
    return max(confidences) if confidences else DEFAULT_CONFIDENCE


def _float_env(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    try:
        return float(value.strip())
    except ValueError:
        return default


def _optional_confidence(value: Any, default: float) -> float:
    try:
        return _clamp(float(value))
    except (TypeError, ValueError):
        return _clamp(default)


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def _mean(values: list[float]) -> float:
    if not values:
        return DEFAULT_CONFIDENCE
    return sum(values) / len(values)


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
