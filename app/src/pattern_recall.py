"""Conservative local gates for embedding-assisted pattern candidates."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from .embeddings import EmbeddingConfig, emotion_signature_similarity
from .enums import EventStatus, ImportanceLevel, MemoryOrigin, VerificationStatus
from .event_features import event_recall_signature, event_recall_text
from .models import EventMemory, SchemaApplicability, emotion_chain_review_key


STRUCTURE_DIMENSIONS = (
    "trigger_signature",
    "self_relevant_appraisal",
    "emotion_body_response",
    "coping_behavior",
    "outcome_or_aftereffect",
)
OBJECTIVE_STRESSOR_TERMS = {
    "裁员", "失业", "生病", "去世", "死亡", "事故", "欺骗", "虐待", "威胁", "骚扰",
    "越界", "侵犯", "歧视", "霸凌", "不公", "欠薪", "分手", "失联", "被拒绝", "损失",
}
ADAPTIVE_TERMS = {
    "设立边界", "表达边界", "拒绝", "求助", "沟通", "协商", "修复", "休息", "暂停",
    "现实评估", "解决问题", "照顾自己", "接受支持", "逐步", "计划", "离开危险",
}
RESOURCE_TERMS = {"安心", "平静", "恢复", "成长", "支持", "有效", "做到", "完成", "有帮助"}


def event_schema_applicability(
    event: EventMemory,
    *,
    related_pattern_event_count: int | None = None,
    schema_candidates: list[dict[str, object]] | None = None,
    projection_only: bool = False,
) -> dict[str, Any]:
    # ``projection_only`` is the strict new-store gate used by cross-event
    # recall.  The default remains a compatibility view for callers that need
    # to inspect the historical event-level schema proposal.
    use_schema_metadata = not projection_only
    proposal = event.schema_applicability if use_schema_metadata else SchemaApplicability()
    text = _event_text(event)
    reasons: list[str] = []
    objective_strength = max(
        proposal.objective_stressor_strength,
        0.8 if any(term in text for term in OBJECTIVE_STRESSOR_TERMS) else 0.0,
    )
    adaptive_strength = max(
        proposal.adaptive_response_strength,
        0.75 if any(term in text for term in ADAPTIVE_TERMS) else 0.0,
    )
    valid_signals = [signal for signal in event.schema_signals if use_schema_metadata and _complete_schema_signal(signal)]
    coping = [
        str(signal.get("coping_style") or "")
        for signal in event.schema_mode_signals
        if use_schema_metadata
    ]
    has_mode_or_coping = use_schema_metadata and (bool(event.schema_mode_signals) or any(coping))
    projection = event_recall_signature(event)
    experience = projection["experience"]
    fact = projection["fact"]
    has_schema_neutral_chain = bool(
        schema_candidates
        and experience["thoughts"]
        and (
            experience["emotion_basic"]
            or experience["emotion_actual"]
            or experience["behavior"]
            or fact["context"]
            or fact["trigger"]
        )
    )

    if proposal.category == "objective_stressor":
        objective_strength = max(objective_strength, proposal.confidence)
    if proposal.category in {"adaptive_response", "positive_or_resource_event"}:
        adaptive_strength = max(adaptive_strength, proposal.confidence)

    if objective_strength >= 0.75 and not valid_signals and not has_mode_or_coping:
        category = "objective_stressor"
        reasons.append("现实压力或边界问题证据较强，缺少完整图式链条")
    elif adaptive_strength >= 0.7 and not valid_signals:
        category = "positive_or_resource_event" if any(term in text for term in RESOURCE_TERMS) else "adaptive_response"
        reasons.append("事件主要体现现实行动、健康边界或资源使用")
    elif valid_signals:
        category = "candidate_schema"
        reasons.append("存在完整的事件级自我评价与另一结构维度")
    elif has_schema_neutral_chain:
        category = "candidate_schema"
        reasons.append("embedding shortlist 命中，且事件具有主观评价与另一心理链条维度")
    elif has_mode_or_coping:
        category = "insufficient_evidence"
        reasons.append("存在模式或应对线索，但缺少完整图式证据")
    else:
        category = "no_schema_signal"
        reasons.append("未发现足够 schema/mode/coping 结构")

    if related_pattern_event_count == 1 and category == "candidate_schema":
        category = "isolated_reaction"
        reasons.append("目前只有一个事件，不能说明稳定模式")

    if use_schema_metadata and proposal.category != category and proposal.category != "insufficient_evidence":
        reasons.append(f"模型 proposal={proposal.category}，本地采用更保守分类={category}")
    return {
        "category": category,
        "score": round(max(proposal.confidence, objective_strength, adaptive_strength), 3),
        "objective_stressor_strength": round(objective_strength, 3),
        "adaptive_response_strength": round(adaptive_strength, 3),
        "reasons": reasons,
        "source": "embedding_shortlist+local_validation" if schema_candidates else "model_proposal+local_validation",
    }


def event_projection_applicability(
    event: EventMemory,
    *,
    related_pattern_event_count: int | None = None,
) -> dict[str, Any]:
    """Classify a new-store event using only its fact/experience projection."""

    return event_schema_applicability(
        event,
        related_pattern_event_count=related_pattern_event_count,
        schema_candidates=None,
        projection_only=True,
    )


def should_skip_maladaptive_link(
    left: dict[str, Any], right: dict[str, Any], *, has_symbolic_overlap: bool
) -> bool:
    adaptive = {"adaptive_response", "positive_or_resource_event"}
    if left["category"] in adaptive and right["category"] in adaptive:
        return True
    if not has_symbolic_overlap and (
        left.get("objective_stressor_strength", 0) >= 0.75
        or right.get("objective_stressor_strength", 0) >= 0.75
    ):
        return True
    return False


def structure_dimension_matches(left: EventMemory, right: EventMemory) -> dict[str, dict[str, Any]]:
    left_values = _structure_values(left)
    right_values = _structure_values(right)
    matches: dict[str, dict[str, Any]] = {}
    for dimension in STRUCTURE_DIMENSIONS:
        left_text = left_values[dimension]
        right_text = right_values[dimension]
        score = _text_similarity(left_text, right_text)
        basis = "token"
        matched = score >= 0.3
        matches[dimension] = {
            "matched": matched,
            "score": round(score, 3),
            "basis": basis if left_text and right_text else "empty",
            "evidence": _shared_evidence(left_text, right_text) if matched else "",
        }
    return matches


def shared_structure_level(
    matches: dict[str, dict[str, Any]], *, explicit_pattern_overlap: bool = False
) -> str:
    matched = {key for key, value in matches.items() if value.get("matched")}
    has_appraisal = "self_relevant_appraisal" in matched
    has_coping = "coping_behavior" in matched
    if len(matched) >= 3 and has_appraisal and (has_coping or explicit_pattern_overlap):
        return "strong"
    # A pattern candidate must have at least three independently matched
    # structural dimensions, including the user's self/relationship appraisal.
    # Schema/mode/coping labels are only shortlist or auxiliary evidence and
    # cannot lower this gate.
    if len(matched) >= 3 and has_appraisal:
        return "candidate"
    if len(matched) >= 2 and (has_appraisal or has_coping):
        return "weak"
    return "none"


def apply_embedding_assisted_score(
    *,
    base_score: int,
    reasons: list[str],
    pattern_structure: dict[str, Any],
    left: EventMemory,
    right: EventMemory,
    semantic_score: float | None,
    config: EmbeddingConfig,
    emotion_semantic_score: float | None = None,
) -> tuple[int, list[str], dict[str, Any], float, str]:
    score = base_score
    updated_reasons = list(reasons)
    emotion_score = emotion_signature_similarity(
        left,
        right,
        semantic_fallback_score=emotion_semantic_score,
    )
    dimension_matches = structure_dimension_matches(left, right)
    explicit_overlap = any(value.get("matched") for value in dimension_matches.values())
    level = shared_structure_level(dimension_matches, explicit_pattern_overlap=explicit_overlap)

    if semantic_score is not None:
        if semantic_score >= config.semantic_high_threshold:
            score += 2
            updated_reasons.append("事件心理结构语义高度相似")
        elif semantic_score >= config.semantic_threshold:
            score += 1
            updated_reasons.append("事件心理结构语义相似")
    if emotion_score >= 0.75:
        score += 1
        updated_reasons.append("情绪动力相似")
    elif emotion_score < 0.35 and (semantic_score or 0) < 0.86:
        score -= 1
        updated_reasons.append("情绪动力差异较大")

    pattern_structure = dict(pattern_structure)
    for key, legacy_key in {
        "trigger_signature": "trigger_context",
        "self_relevant_appraisal": "internal_response",
        "coping_behavior": "external_behavior",
        "outcome_or_aftereffect": "outcome",
    }.items():
        evidence = dimension_matches[key].get("evidence")
        pattern_structure[key] = evidence or pattern_structure.get(legacy_key)
    pattern_structure["emotion_body_response"] = (
        dimension_matches["emotion_body_response"].get("evidence")
        or pattern_structure.get("emotion_body_response")
    )
    pattern_structure["matched_structure_dimensions"] = [
        key for key, value in dimension_matches.items() if value.get("matched")
    ]
    pattern_structure["structure_evidence"] = {
        key: value["evidence"] for key, value in dimension_matches.items() if value.get("matched")
    }
    pattern_structure["dimension_matches"] = dimension_matches
    pattern_structure["emotion_semantic_fallback_score"] = emotion_semantic_score
    pattern_structure["shared_structure_level"] = level
    return score, updated_reasons, pattern_structure, emotion_score, level


def has_semantic_pattern(
    *, pattern_structure: dict[str, Any], semantic_score: float | None, config: EmbeddingConfig
) -> bool:
    matched = pattern_structure.get("matched_structure_dimensions") or []
    return bool(
        semantic_score is not None
        and semantic_score >= config.semantic_only_threshold
        and len(matched) >= 3
        and "self_relevant_appraisal" in matched
        and pattern_structure.get("shared_structure_level") in {"candidate", "strong"}
    )


def pattern_stability_score(
    *,
    events: list[EventMemory],
    pattern_structure: dict[str, Any],
    semantic_scores: list[float],
    edge_confidences: list[float],
    applicability: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    active = [event for event in events if event.status in {EventStatus.ACTIVE, EventStatus.REVISED}]
    positive_event_ids = [
        event.id
        for event in active
        if applicability[event.id]["category"] in {"candidate_schema", "isolated_reaction"}
    ]
    positive_weights = {
        event.id: _positive_evidence_strength(event, applicability[event.id])
        for event in active
        if event.id in positive_event_ids
    }
    counter_weights = {
        event.id: strength
        for event in active
        if (strength := _counterevidence_strength(event, applicability[event.id])) > 0
    }
    positive = len(positive_event_ids)
    counter = len(counter_weights)
    positive_weight = sum(positive_weights.values())
    counter_weight = sum(counter_weights.values())
    counterevidence_ratio = counter_weight / max(positive_weight, 0.001)
    evidence_count_score = min(positive / 3, 1.0)
    triggers = {_normalized_trigger(event) for event in active if _normalized_trigger(event)}
    trigger_specificity_score = 1.0 if len(triggers) == 1 and len(active) >= 2 else min(len(triggers) / 2, 1.0)
    time_span_score = _time_span_score(active)
    dimension_count = len(pattern_structure.get("matched_structure_dimensions") or [])
    # Recall confidence is based on the projection's matched dimensions, not
    # on pre-classified schema/mode labels that may have been inferred later.
    explicit_groups = min(dimension_count, 3)
    symbolic_overlap_score = min(dimension_count / 3, 1.0)
    semantic_consistency_score = sum(semantic_scores) / len(semantic_scores) if semantic_scores else 0.0
    counterevidence_score = max(0.0, 1 - counterevidence_ratio)
    score = (
        evidence_count_score * 0.22
        + trigger_specificity_score * 0.12
        + time_span_score * 0.14
        + symbolic_overlap_score * 0.20
        + semantic_consistency_score * 0.10
        + counterevidence_score * 0.22
    )
    majority_objective = sum(
        applicability[event.id].get("objective_stressor_strength", 0) >= 0.75 for event in active
    ) > len(active) / 2
    if majority_objective and explicit_groups == 0:
        score -= 0.20
    elif any(applicability[event.id].get("objective_stressor_strength", 0) >= 0.75 for event in active) and explicit_groups == 0:
        score -= 0.10
    score = min(max(score, 0.0), 1.0)

    strong_events = [
        event
        for event in active
        if event.id in positive_event_ids
        and event.importance in {ImportanceLevel.IMPACT, ImportanceLevel.MILESTONE, ImportanceLevel.TRAUMA_RELATED}
        and (
            event.origin == MemoryOrigin.LEGACY
            and max([float(signal.get("confidence") or 0) for signal in event.schema_signals] or [0]) >= 0.7
        )
    ]
    positive_events = [event for event in active if event.id in positive_event_ids]
    standard = positive >= 3 and _has_two_boundaries(positive_events) and score >= 0.70
    strong = len(strong_events) >= 2 and pattern_structure.get("shared_structure_level") == "strong"
    blocked_by_counterevidence = counter >= positive or counterevidence_ratio >= 0.8
    eligible = (standard or strong) and not blocked_by_counterevidence
    reasons: list[str] = []
    if positive < 3 and not strong:
        reasons.append("稳定模式默认至少需要 3 个有效事件")
    if blocked_by_counterevidence:
        reasons.append("反向证据条数或加权强度已接近、等于或超过正向证据")
    elif counterevidence_ratio >= 0.6:
        reasons.append("反向证据强度接近正向证据，只能保留低置信候选")
    if majority_objective:
        reasons.append("多数事件具有较强客观压力解释")
    if not eligible:
        reasons.append("可保留候选边，但不能晋升长期 PatternBeliefMemory")
    return {
        "score": round(score, 3),
        "gate": "strong_evidence" if eligible and strong else "standard" if eligible else "blocked",
        "eligible_for_pattern_memory": eligible,
        "eligible_for_auto_confirm": False,
        "positive_evidence_count": positive,
        "counterevidence_count": counter,
        "positive_evidence_weight": round(positive_weight, 3),
        "counterevidence_weight": round(counter_weight, 3),
        "counterevidence_ratio": round(counterevidence_ratio, 3),
        "positive_evidence_event_ids": positive_event_ids,
        "counterevidence_event_ids": list(counter_weights),
        "evidence_event_count": positive,
        "mean_edge_confidence": round(sum(edge_confidences) / len(edge_confidences), 3) if edge_confidences else 0.0,
        "reasons": reasons,
    }


def _positive_evidence_strength(event: EventMemory, applicability: dict[str, Any]) -> float:
    signal_strength = (
        max([float(signal.get("confidence") or 0.0) for signal in event.schema_signals] or [0.0])
        if event.origin == MemoryOrigin.LEGACY
        else 0.0
    )
    return min(max(signal_strength, float(applicability.get("score") or 0.5)), 1.0)


def _counterevidence_strength(event: EventMemory, applicability: dict[str, Any]) -> float:
    category = str(applicability.get("category") or "")
    category_strength = 0.0
    if category == "objective_stressor":
        category_strength = max(
            float(applicability.get("objective_stressor_strength") or 0.0), 0.75
        )
    elif category in {"adaptive_response", "positive_or_resource_event"}:
        category_strength = max(
            float(applicability.get("adaptive_response_strength") or 0.0), 0.70
        )
    elif category == "no_schema_signal":
        category_strength = 0.5

    signal_strength = 0.0
    if event.origin == MemoryOrigin.LEGACY:
        for signal in event.schema_signals:
            if not signal.get("counterevidence"):
                continue
            try:
                strength = float(signal.get("counterevidence_strength", 0.5))
            except (TypeError, ValueError):
                strength = 0.5
            signal_strength = max(signal_strength, min(max(strength, 0.0), 1.0))
    return max(category_strength, signal_strength)


def _structure_values(event: EventMemory) -> dict[str, str]:
    projection = event_recall_signature(event)
    fact = projection["fact"]
    experience = projection["experience"]
    structured: dict[str, list[str]] = {key: [] for key in STRUCTURE_DIMENSIONS}
    structured["trigger_signature"].extend(
        filter(None, [fact["what"], fact["context"], fact["trigger"]])
    )
    structured["self_relevant_appraisal"].extend(filter(None, [experience["thoughts"]]))
    structured["emotion_body_response"].extend(
        [*experience["emotion_basic"], *experience["emotion_actual"]]
    )
    structured["emotion_body_response"].extend(filter(None, [experience["body_sense"]]))
    structured["coping_behavior"].extend(filter(None, [experience["behavior"]]))
    structured["outcome_or_aftereffect"].extend(filter(None, [fact["result"]]))
    for chain in event.emotion_chains:
        if (event.verification_status in {
            VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED,
        } or event.emotion_chain_reviews.get(emotion_chain_review_key(chain)) == "confirmed"):
            structured["trigger_signature"].extend(filter(None, [chain.trigger]))
            structured["self_relevant_appraisal"].extend(filter(None, [chain.thought]))
            structured["emotion_body_response"].extend(filter(None, [chain.emotion]))
            structured["coping_behavior"].extend(filter(None, [chain.behavior]))
            structured["outcome_or_aftereffect"].extend(filter(None, [chain.outcome]))
    return {key: "；".join(values) for key, values in structured.items()}


def _complete_schema_signal(signal: dict[str, Any]) -> bool:
    evidence = signal.get("evidence")
    return bool(
        isinstance(evidence, dict)
        and evidence.get("self_relevant_appraisal")
        and len([value for value in evidence.values() if str(value or "").strip()]) >= 2
    )


def _shared_schema(left: EventMemory, right: EventMemory) -> bool:
    a = {str(signal.get("schema") or "") for signal in left.schema_signals}
    b = {str(signal.get("schema") or "") for signal in right.schema_signals}
    return bool((a & b) - {""})


def _shared_coping(left: EventMemory, right: EventMemory) -> bool:
    a = {str(signal.get("coping_style") or "") for signal in left.schema_mode_signals}
    b = {str(signal.get("coping_style") or "") for signal in right.schema_mode_signals}
    return bool((a & b) - {""})


def _tokens(value: str) -> set[str]:
    text = value.lower()
    ascii_tokens = set(re.findall(r"[a-z0-9_]{2,}", text))
    chinese_chunks = re.findall(r"[\u4e00-\u9fff]+", text)
    chinese_tokens = {chunk for chunk in chinese_chunks if len(chunk) >= 2}
    for chunk in chinese_chunks:
        chinese_tokens.update(chunk[index : index + 2] for index in range(max(0, len(chunk) - 1)))
    return ascii_tokens | chinese_tokens


def _text_similarity(left: str, right: str) -> float:
    a, b = _tokens(left), _tokens(right)
    return len(a & b) / len(a | b) if a and b else 0.0


def _shared_evidence(left: str, right: str) -> str:
    overlap = sorted(_tokens(left) & _tokens(right), key=lambda item: (-len(item), item))
    return " / ".join(overlap[:4])


def _event_text(event: EventMemory) -> str:
    # Applicability classification may retain a summary fallback only for an
    # old record that has no projected facts/experience.  Structured events
    # never let their display summary affect cross-event decisions.
    projection_text = event_recall_text(event)
    if projection_text:
        return projection_text
    if event.origin == MemoryOrigin.LEGACY:
        return event.summary
    return ""


def _normalized_trigger(event: EventMemory) -> str:
    return "|".join(
        sorted(
            _tokens(
                " ".join(
                    filter(None, [event.fact.what, event.fact.context, event.fact.trigger])
                )
            )
        )
    )


def _time_span_score(events: list[EventMemory]) -> float:
    dates: list[datetime] = [_comparable_datetime(event.occurred_at or event.created_at) for event in events]
    if len(dates) < 2:
        return 0.0
    days = abs((max(dates) - min(dates)).total_seconds()) / 86_400
    if days >= 30:
        return 1.0
    if days >= 7:
        return 0.75
    if days >= 1:
        return 0.5
    return 0.1


def _has_two_boundaries(events: list[EventMemory]) -> bool:
    timestamps = {_comparable_datetime(event.occurred_at or event.created_at).date() for event in events}
    triggers = {_normalized_trigger(event) for event in events if _normalized_trigger(event)}
    return len(timestamps) >= 2 or len(triggers) >= 2


def _comparable_datetime(value: datetime) -> datetime:
    """Use a naive UTC value so legacy local records and current UTC records sort together."""

    if value.tzinfo is not None and value.utcoffset() is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value
