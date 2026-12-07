"""Safety-aware retrieval for the simulation chat workbench."""

from __future__ import annotations

import re
from typing import Any

from .enums import (
    AnswerMemoryStatus,
    AnswerStatus,
    DialogueInsightStatus,
    EdgeStatus,
    EdgeType,
    EventStatus,
    MemoryOrigin,
    MemoryType,
    PatternStatus,
    ProfileClaimStatus,
    ResourceStatus,
    SensitivityLevel,
    VerificationStatus,
)
from .models import (
    AnswerMemory,
    DialogueInsight,
    EventMemory,
    PatternBeliefMemory,
    ResourceMemory,
    UserDynamicsProfile,
)
from .eligibility import EligibilityPurpose, evaluate
from .event_features import event_recall_text


STRUCTURAL_SIGNALS: dict[str, tuple[str, ...]] = {
    "new_environment": ("新环境", "入职", "毕业", "实习", "第一次", "陌生", "新团队"),
    "evaluation": ("评价", "汇报", "反馈", "修改意见", "考核", "批评", "表现"),
    "receiving_care": ("关心", "照顾", "耐心", "帮助", "被接住", "善意"),
    "self_doubt": ("怀疑自己", "不够好", "做不好", "没能力", "挫败", "羞耻"),
    "proving": ("证明自己", "过度准备", "不能失败", "让人失望", "更努力"),
    "withdrawal": ("躲开", "回避", "不说", "沉默", "退出"),
}


def retrieve_for_simulation_chat(
    repository: Any,
    *,
    user_id: str,
    query: str,
    current_event_id: str | None = None,
    include_trauma: bool = False,
    limit: int = 5,
) -> dict[str, Any]:
    memories = repository.list_memories(user_id)
    edges = repository.list_edges(user_id)
    event_by_id = {
        item.id: item
        for item in memories
        if isinstance(item, EventMemory)
    }
    current_event = repository.get_memory(current_event_id) if current_event_id else None
    if (
        current_event is not None
        and (not isinstance(current_event, EventMemory) or current_event.user_id != user_id)
    ):
        current_event = None
    invalid_current_event = bool(current_event_id) and not _is_ai_recallable_event(
        current_event,
        repository=repository,
    )
    if invalid_current_event:
        current_event = None

    safety_notes: list[str] = []
    if invalid_current_event:
        safety_notes.append("当前事件尚未确认或已停用，未参与召回。")

    events = [
        item for item in memories
        if _is_ai_recallable_event(item, repository=repository)
        and item.id != current_event_id
        and not _looks_like_source_chunk(item)
    ]
    query_signals = _structural_signals(query)
    scored_events: list[tuple[float, EventMemory, list[str]]] = []
    for event in events:
        score, reasons = _event_match(query, query_signals, event)
        confirmed_edge = _confirmed_pattern_edge(
            current_event_id,
            event.id,
            edges,
            event_by_id,
            repository=repository,
        )
        if confirmed_edge:
            score += 0.35
            reasons.append("已有 confirmed same_pattern 边")
        if score > 0:
            scored_events.append((score, event, reasons))
    scored_events.sort(key=lambda item: (item[0], item[1].updated_at), reverse=True)

    recalled_events = []
    for score, event, reasons in scored_events[:limit]:
        recalled_events.append(_event_context(event, score, reasons, include_trauma, safety_notes))
    recalled_ids = {item["id"] for item in recalled_events if item}
    recent_events = [
        _event_context(event, 0.0, ["近期事件背景"], include_trauma, safety_notes)
        for event in sorted(events, key=lambda item: item.updated_at, reverse=True)
        if event.id not in recalled_ids
    ][:3]

    relevant_event_ids = {item[1].id for item in scored_events[:limit]}
    answer_candidates: list[tuple[float, AnswerMemory, list[str], SensitivityLevel]] = []
    excluded_pending_answer_ids: list[str] = []
    for answer in memories:
        if not isinstance(answer, AnswerMemory):
            continue
        if not _answer_is_recallable(answer, event_by_id, repository=repository):
            excluded_pending_answer_ids.append(answer.id)
            continue
        score, reasons = _answer_match(
            query,
            answer,
            current_event_id=current_event_id,
            current_event=current_event,
            relevant_event_ids=relevant_event_ids,
        )
        if score > 0:
            answer_candidates.append(
                (score, answer, reasons, _answer_effective_sensitivity(answer, event_by_id))
            )
    answer_candidates.sort(key=lambda item: (item[0], item[1].updated_at), reverse=True)
    recalled_answers = [
        _answer_context(answer, score, reasons, include_trauma, safety_notes, sensitivity)
        for score, answer, reasons, sensitivity in answer_candidates[:limit]
    ]

    profiles = [item for item in memories if isinstance(item, UserDynamicsProfile)]
    profile = profiles[0] if profiles else None
    profile_context = _profile_context(profile, repository=repository)
    eligible_profile = _eligible_profile_model(profile, repository=repository)

    excluded_stale_pattern_ids: list[str] = []
    excluded_stale_patterns: list[dict[str, Any]] = []
    patterns = []
    for item in memories:
        if not isinstance(item, PatternBeliefMemory):
            continue
        if not _pattern_is_recallable(item, event_by_id, repository=repository):
            if (
                item.status != PatternStatus.RETIRED
                and item.user_verified
                and item.verification_status
                in {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}
            ):
                excluded_stale_pattern_ids.append(item.id)
                excluded_stale_patterns.append(
                    {
                        "id": item.id,
                        "pattern_name": item.pattern_name,
                        "status": item.status.value,
                        "evidence_review_status": item.evidence_review_status,
                        "evidence_review_reason": item.evidence_review_reason,
                        "evidence_review_event_ids": item.evidence_review_event_ids,
                    }
                )
            continue
        patterns.append(item)
    recalled_patterns = [
        _pattern_context(pattern)
        for pattern in patterns
        if relevant_event_ids.intersection(pattern.evidence_event_ids)
        or _text_overlap(query, pattern.pattern_name) > 0
    ][:limit]

    resources = [
        item for item in memories
        if isinstance(item, ResourceMemory)
        and evaluate(
            item,
            EligibilityPurpose.RECALL,
            user_id=user_id,
            repository=repository,
        ).eligible
    ]
    recalled_resources = sorted(
        (_resource_context(resource, query) for resource in resources),
        key=lambda item: item["match_score"], reverse=True,
    )
    recalled_resources = [item for item in recalled_resources if item["match_score"] > 0][:limit]

    pending_ids = [
        item.id for item in memories
        if isinstance(item, DialogueInsight) and item.status != DialogueInsightStatus.PROMOTED
    ]
    if pending_ids:
        safety_notes.append(f"已排除 {len(pending_ids)} 条尚未晋升的对话洞察。")
    if excluded_pending_answer_ids:
        safety_notes.append(f"已排除 {len(excluded_pending_answer_ids)} 条待复核或已停用的回答记忆。")
    if excluded_stale_pattern_ids:
        safety_notes.append(f"已排除 {len(excluded_stale_pattern_ids)} 条证据已变更、待复核的模式记忆。")

    return {
        "current_event": _event_context(current_event, 1.0, ["用户指定的当前事件"], include_trauma, safety_notes) if current_event else None,
        "events": recalled_events,
        "recent_events": recent_events,
        "answers": recalled_answers,
        "patterns": recalled_patterns,
        "resources": recalled_resources,
        "profile": profile_context,
        "profile_model": eligible_profile,
        "pattern_models": patterns,
        "current_event_model": current_event,
        "confirmed_same_pattern_edges": [
            edge.model_dump(mode="json") for edge in edges
            if edge.edge_type == EdgeType.SAME_PATTERN and edge.status == EdgeStatus.CONFIRMED
            and _pattern_edge_is_recallable(edge, event_by_id, repository=repository)
            and (edge.source_id in relevant_event_ids or edge.target_id in relevant_event_ids or current_event_id in {edge.source_id, edge.target_id})
        ],
        "excluded_pending_insight_ids": pending_ids,
        "excluded_pending_answer_ids": excluded_pending_answer_ids,
        "excluded_stale_pattern_ids": excluded_stale_pattern_ids,
        "excluded_stale_patterns": excluded_stale_patterns,
        "safety_notes": list(dict.fromkeys(safety_notes)),
        "query_signals": query_signals,
    }


def public_retrieval_context(context: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in context.items() if not key.endswith("_model") and key != "pattern_models"}


def _event_match(query: str, query_signals: list[str], event: EventMemory) -> tuple[float, list[str]]:
    # Cross-event recall is intentionally grounded in the narrow projection;
    # summary/title/meaning/chain/schema fields are display or inference data.
    event_text = event_recall_text(event)
    event_signals = _structural_signals(event_text)
    shared_signals = sorted(set(query_signals) & set(event_signals))
    lexical = _text_overlap(query, event_text)
    emotion_overlap = len(set(_emotion_terms(query)) & set(event.emotion_basic + event.emotion_actual))
    score = min(1.0, lexical * 0.45 + len(shared_signals) * 0.18 + emotion_overlap * 0.10)
    reasons = [f"共享结构：{signal}" for signal in shared_signals]
    if lexical > 0:
        reasons.append(f"文本线索重合 {lexical:.2f}")
    if emotion_overlap:
        reasons.append(f"共享 {emotion_overlap} 个情绪线索")
    return round(score, 3), reasons


def _answer_is_recallable(
    answer: AnswerMemory,
    evidence_events: dict[str, EventMemory] | None = None,
    *,
    repository: Any | None = None,
) -> bool:
    return evaluate(
        answer,
        EligibilityPurpose.RECALL,
        user_id=answer.user_id,
        get_memory=evidence_events.get if evidence_events is not None else None,
        repository=repository,
    ).eligible


def _answer_match(
    query: str,
    answer: AnswerMemory,
    *,
    current_event_id: str | None,
    current_event: EventMemory | None,
    relevant_event_ids: set[str],
) -> tuple[float, list[str]]:
    searchable = " ".join(
        filter(
            None,
            [
                answer.answer_contents,
                answer.evidence_text,
                *answer.applies_when,
            ],
        )
    )
    lexical = _text_overlap(query, searchable)
    current_event_text = ""
    if current_event is not None:
        current_event_text = " ".join(
            filter(None, [current_event.title, current_event.summary, current_event.fact.what, current_event.fact.context])
        )
    not_applicable = _text_overlap(
        " ".join(filter(None, [query, current_event_text])),
        " ".join(answer.not_applies_when),
    )
    if not_applicable > 0:
        return 0.0, []
    evidence_ids = set(answer.source_event_ids) | set(answer.evidence_event_ids)
    linked_to_context = bool(
        evidence_ids.intersection(relevant_event_ids | ({current_event_id} if current_event_id else set()))
    )
    score = min(1.0, lexical * 0.7 + (0.35 if linked_to_context else 0.0))
    if score <= 0:
        return 0.0, []
    reasons = []
    if lexical > 0:
        reasons.append(f"回答文本线索重合 {lexical:.2f}")
    if linked_to_context:
        reasons.append("回答关联当前或已召回事件")
    return round(score, 3), reasons


def _answer_context(
    answer: AnswerMemory,
    score: float,
    reasons: list[str],
    include_trauma: bool,
    safety_notes: list[str],
    sensitivity: SensitivityLevel | None = None,
) -> dict[str, Any]:
    effective_sensitivity = sensitivity or answer.sensitivity
    base = {
        "id": answer.id,
        "memory_type": MemoryType.ANSWER.value,
        "answer_scope": answer.answer_scope.value,
        "answer_type": answer.answer_type.value,
        "status": answer.status.value,
        "verification_status": answer.verification_status.value,
        "sensitivity": effective_sensitivity.value,
        "match_score": round(score, 3),
        "similarity_reasons": reasons,
        "source_event_ids": answer.source_event_ids,
        "evidence_event_ids": answer.evidence_event_ids,
    }
    if effective_sensitivity == SensitivityLevel.TRAUMA and not include_trauma:
        safety_notes.append(f"创伤相关回答记忆 {answer.id} 仅返回存在性元数据，正文已隐藏。")
        return {**base, "answer_contents": None, "evidence_text": None, "content_hidden": True}
    return {
        **base,
        "answer_contents": answer.answer_contents,
        "evidence_text": answer.evidence_text,
        "applies_when": answer.applies_when,
        "not_applies_when": answer.not_applies_when,
        "framework_used": [item.value for item in answer.framework_used],
        "content_hidden": False,
    }


def _answer_effective_sensitivity(
    answer: AnswerMemory,
    events: dict[str, EventMemory],
) -> SensitivityLevel:
    values = [
        answer.sensitivity,
        *(
            events[event_id].sensitivity
            for event_id in set(answer.source_event_ids) | set(answer.evidence_event_ids)
            if event_id in events
        ),
    ]
    ranking = {
        SensitivityLevel.NORMAL: 0,
        SensitivityLevel.SENSITIVE: 1,
        SensitivityLevel.TRAUMA: 2,
    }
    return max(values, key=lambda value: ranking[value])


def _event_context(event: EventMemory | None, score: float, reasons: list[str], include_trauma: bool, safety_notes: list[str]) -> dict[str, Any] | None:
    if event is None:
        return None
    if event.sensitivity == SensitivityLevel.TRAUMA and not include_trauma:
        safety_notes.append(f"创伤相关记忆 {event.id} 仅返回存在性元数据，正文已隐藏。")
        return {
            "id": event.id, "memory_type": "event", "title": event.title or "一段创伤相关经历",
            "summary": None, "sensitivity": event.sensitivity.value, "content_hidden": True,
            "match_score": round(score, 3), "similarity_reasons": reasons,
        }
    return {
        "id": event.id, "memory_type": "event", "title": event.title,
        "summary": event.summary, "context": event.fact.context,
        "emotions": event.emotion_basic, "thoughts": event.thoughts,
        "behavior": event.behavior, "meaning": event.meaning,
        "pattern_tags": event.pattern_tags, "sensitivity": event.sensitivity.value,
        "content_hidden": False, "match_score": round(score, 3),
        "similarity_reasons": reasons,
    }


def _profile_context(
    profile: UserDynamicsProfile | None,
    *,
    repository: Any | None = None,
) -> dict[str, Any]:
    if profile is None:
        return {"id": None, "confirmed_claims": [], "ignored_claims": []}
    confirmed = []
    ignored = []
    for section in ("emotion_dynamics", "relationship_dynamics", "meaning_system", "regulation_system", "metacognition_system"):
        for claim in getattr(profile, section):
            payload = {
                "id": claim.id, "section": claim.section.value, "field": claim.field,
                "claim": claim.claim, "confidence": claim.confidence,
                "verification_status": claim.verification_status.value,
                "evidence_event_ids": claim.evidence_event_ids,
                "evidence_review_status": claim.evidence_review_status,
            }
            if evaluate(
                claim,
                EligibilityPurpose.RECALL,
                user_id=profile.user_id,
                repository=repository,
            ).eligible:
                confirmed.append(payload)
            else:
                ignored.append(payload)
    return {"id": profile.id, "confirmed_claims": confirmed, "ignored_claims": ignored}


def _eligible_profile_model(
    profile: UserDynamicsProfile | None,
    *,
    repository: Any | None = None,
) -> UserDynamicsProfile | None:
    if profile is None:
        return None
    sections: dict[str, list[Any]] = {}
    for section in (
        "emotion_dynamics",
        "relationship_dynamics",
        "meaning_system",
        "regulation_system",
        "metacognition_system",
    ):
        sections[section] = [
            claim
            for claim in getattr(profile, section)
            if evaluate(
                claim,
                EligibilityPurpose.RECALL,
                user_id=profile.user_id,
                repository=repository,
            ).eligible
        ]
    return profile.model_copy(update=sections)


def _pattern_context(pattern: PatternBeliefMemory) -> dict[str, Any]:
    return {
        "id": pattern.id, "pattern_name": pattern.pattern_name,
        "pattern_structure": pattern.pattern_structure.model_dump(mode="json"),
        "status": pattern.status.value, "confidence": pattern.confidence,
        "evidence_event_ids": pattern.evidence_event_ids,
        "evidence_review_status": pattern.evidence_review_status,
        "evidence_review_reason": pattern.evidence_review_reason,
        "evidence_review_event_ids": pattern.evidence_review_event_ids,
        "hypothesis_notice": "这是用户确认过的阶段性模式，引用时仍应邀请用户核对当前是否适用。",
    }


def _pattern_is_recallable(
    pattern: PatternBeliefMemory,
    event_by_id: dict[str, EventMemory],
    *,
    repository: Any | None = None,
) -> bool:
    """Return whether a confirmed pattern's evidence is still current."""
    return evaluate(
        pattern,
        EligibilityPurpose.RECALL,
        user_id=pattern.user_id,
        get_memory=event_by_id.get,
        repository=repository,
    ).eligible


def _resource_context(resource: ResourceMemory, query: str) -> dict[str, Any]:
    searchable = " ".join([resource.name, *resource.helps_with_emotion, *resource.helps_with_condition, *(resource.effective_when or [])])
    score = _text_overlap(query, searchable)
    return {
        "id": resource.id, "name": resource.name, "resource_type": resource.resource_type.value,
        "helps_with_emotion": resource.helps_with_emotion,
        "helps_with_condition": resource.helps_with_condition,
        "effect": resource.effect, "perceived_effectiveness": resource.perceived_effectiveness,
        "match_score": round(score, 3),
    }


def _confirmed_pattern_edge(
    current_id: str | None,
    candidate_id: str,
    edges: list[Any],
    event_by_id: dict[str, EventMemory],
    *,
    repository: Any | None = None,
) -> Any | None:
    if not current_id:
        return None
    return next(
        (
            edge
            for edge in edges
            if edge.edge_type == EdgeType.SAME_PATTERN
            and edge.status == EdgeStatus.CONFIRMED
            and _pattern_edge_is_recallable(
                edge,
                event_by_id,
                repository=repository,
            )
            and {edge.source_id, edge.target_id} == {current_id, candidate_id}
        ),
        None,
    )


def _pattern_edge_is_recallable(
    edge: Any,
    event_by_id: dict[str, EventMemory],
    *,
    repository: Any | None = None,
) -> bool:
    """Exclude stale or contract-anomalous links from confirmed recall."""

    if _edge_review_state(edge) != "confirmed":
        return False
    properties = edge.properties if isinstance(edge.properties, dict) else {}
    if properties.get("evidence_review_status") == "needs_review":
        return False
    left = event_by_id.get(edge.source_id)
    right = event_by_id.get(edge.target_id)
    return _is_ai_recallable_event(left, repository=repository) and _is_ai_recallable_event(
        right,
        repository=repository,
    )


def _is_ai_recallable_event(
    event: Any,
    get_memory: Any | None = None,
    *,
    repository: Any | None = None,
) -> bool:
    """Keep rejected event records out of all simulation understanding paths."""

    if not isinstance(event, EventMemory):
        return False
    return evaluate(
        event,
        EligibilityPurpose.RECALL,
        user_id=getattr(event, "user_id", None),
        get_memory=get_memory,
        repository=repository,
    ).eligible


def _edge_review_state(edge: Any) -> str:
    """Return the effective review state without trusting legacy status alone."""

    status = str(getattr(edge.status, "value", edge.status) or "")
    properties = edge.properties if isinstance(edge.properties, dict) else {}
    if properties.get("edge_contract_anomalies") and status == EdgeStatus.CONFIRMED.value:
        return "pending"
    return {
        EdgeStatus.PROPOSED.value: "pending",
        EdgeStatus.CONFIRMED.value: "confirmed",
        EdgeStatus.REJECTED.value: "rejected",
        EdgeStatus.RETIRED.value: "retired",
    }.get(status, "pending")


def _structural_signals(text: str) -> list[str]:
    return [name for name, terms in STRUCTURAL_SIGNALS.items() if any(term in text for term in terms)]


def _emotion_terms(text: str) -> list[str]:
    return [term for term in ("焦虑", "羞耻", "委屈", "愤怒", "害怕", "紧张", "挫败", "难过", "安心") if term in text]


def _text_overlap(left: str, right: str) -> float:
    left_tokens = set(re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]{2,6}", left.lower()))
    right_tokens = set(re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]{2,6}", right.lower()))
    if not left_tokens or not right_tokens:
        return 0
    return len(left_tokens & right_tokens) / max(1, len(left_tokens))


def _looks_like_source_chunk(event: EventMemory) -> bool:
    return bool(event.raw_ref and "::source-chunk" in event.raw_ref)
