"""Conversation orchestration for the simulation workbench."""

from __future__ import annotations

import json
import hashlib
from typing import Any, Callable

from .enums import SensitivityLevel, VerificationStatus
from .eligibility import EligibilityPurpose, evaluate
from .model_config import load_model_config
from .models import EventMemory
from .outbound_gateway import OutboundGateway, OutboundPolicyError
from .retrieval import public_retrieval_context, retrieve_for_simulation_chat
from .safety import assess_chat_safety
from .simulation import (
    SimulationDecision,
    UserStateVector,
    choose_strategy,
    estimate_state_from_input,
    merge_rule_overrides,
)


def run_simulation_turn(
    repository: Any,
    payload: dict[str, Any],
    *,
    call_model: bool,
    chat_completion: Callable[..., dict[str, Any]] | None = None,
    outbound_gateway: OutboundGateway | None = None,
    outbound_sensitivity: Any | None = None,
    outbound_source_ids: list[str] | None = None,
) -> dict[str, Any]:
    user_id = _required_text(payload, "user_id", 100)
    message = _required_text(payload, "message", 12_000)
    current_event_id = _optional_text(payload.get("current_event_id"), 120)
    include_trauma = bool(payload.get("include_trauma", False))
    safety = assess_chat_safety(message)
    rules = merge_rule_overrides(payload.get("manual_rule_overrides"))
    execution_mode = "chat" if call_model else "preview"
    input_digest = _input_digest(
        message=message,
        current_event_id=current_event_id,
        include_trauma=include_trauma,
        rules=rules,
        execution_mode=execution_mode,
    )

    retrieval = retrieve_for_simulation_chat(
        repository,
        user_id=user_id,
        query=message,
        current_event_id=current_event_id,
        include_trauma=include_trauma,
    )
    previous_state = None
    raw_previous = payload.get("previous_state")
    if isinstance(raw_previous, dict):
        previous_state = UserStateVector(**raw_previous)
    estimate = estimate_state_from_input(
        message,
        current_event=retrieval.get("current_event_model"),
        profile=retrieval.get("profile_model"),
        patterns=retrieval.get("pattern_models") or [],
        previous_state=previous_state,
        manual_override=payload.get("manual_state_override"),
        rules=rules,
    )

    if safety["crisis"]:
        estimate.state = estimate.state.model_copy(update={
            "affect_intensity": max(estimate.state.affect_intensity, 85),
            "system_stability": min(estimate.state.system_stability, 25),
        })
    decision = choose_strategy(estimate, rules=rules)
    if safety["crisis"]:
        grounding = next(item for item in decision.candidates if item.strategy.value == "DBT_grounding")
        decision = decision.model_copy(update={
            "selected_strategy": grounding.strategy,
            "selected": grounding,
            "selection_reason": "危机安全守卫已接管：停止模式分析，优先即时安全支持。",
        })

    public_context = public_retrieval_context(retrieval)
    external_context = _external_retrieval_context(repository, retrieval, user_id)
    public_model_context = _simulation_model_context(public_context)
    external_model_context = _simulation_model_context(external_context)
    if safety["crisis"]:
        external_model_context = _crisis_model_context(external_model_context)
    external_messages = build_strategy_messages(
        message,
        decision,
        external_model_context,
        safety,
    )
    messages = build_strategy_messages(message, decision, public_model_context, safety)
    effective_source_ids = _simulation_source_ids(external_model_context)
    model_config = load_model_config()
    effective_outbound_sensitivity = outbound_sensitivity or SensitivityLevel.NORMAL
    if include_trauma or safety.get("trauma"):
        effective_outbound_sensitivity = SensitivityLevel.TRAUMA
    outbound_summary = None
    if outbound_gateway is not None:
        outbound_summary = outbound_gateway.describe(
            user_id,
            sensitivity=effective_outbound_sensitivity,
            source_ids=effective_source_ids,
        )
    model_preview = {
        "provider": model_config.provider,
        "model": model_config.model,
        "connected": bool(call_model and model_config.connected),
        "model_call_attempted": False,
        "messages": messages,
        "execution_mode": "external" if call_model else "local",
    }
    runtime_capabilities = payload.get("_runtime_capabilities")
    provided_runtime_capabilities = isinstance(runtime_capabilities, dict)
    if not isinstance(runtime_capabilities, dict):
        runtime_capabilities = {
            "actions": {
                "model_chat_allowed": model_config.connected,
                "model_chat_blocked_reasons": [] if model_config.connected else ["模型尚未连接"],
            },
            "policy": {
                "network_enabled": model_config.network_enabled,
                "raw_source_allowed": False,
                "trauma_outbound_allowed": False,
            },
        }
    model_preview["runtime_capabilities"] = runtime_capabilities
    assistant_message = None
    pending_insights: list[dict[str, Any]] = []
    model_status = "preview_only"
    model_error = None
    error_code = None
    if call_model:
        actions = runtime_capabilities.get("actions") or {}
        if outbound_gateway is not None:
            try:
                result, prepared = outbound_gateway.send_chat(
                    user_id,
                    external_messages,
                    sensitivity=effective_outbound_sensitivity,
                    source_ids=effective_source_ids,
                )
                model_preview["model_call_attempted"] = True
                model_preview["connected"] = True
                model_preview["messages"] = prepared.adapter_messages
                model_preview["redactions"] = list(prepared.redactions)
                model_preview["payload_sha256"] = prepared.payload_sha256
                model_preview["execution_mode"] = "external"
                outbound_summary = prepared.summary(status="completed")
                assistant_message = _limit_assistant_questions(
                    result.get("assistant_message")
                )
                if not safety["crisis"]:
                    raw_insights = result.get("pending_insights")
                    pending_insights = _normalize_simulation_insights(
                        raw_insights,
                        model_context=external_model_context,
                    )
                model_status = "completed"
            except OutboundPolicyError as exc:
                error_code = exc.code
                model_status = "blocked"
                model_error = str(exc)
                model_preview["execution_mode"] = "local"
                model_preview["connected"] = False
                model_preview["messages"] = []
                outbound_summary = {
                    **exc.profile.public_dict(),
                    "purpose": "simulation_chat",
                    "source_count": len(effective_source_ids),
                    "status": "blocked",
                    "processing_mode": "local",
                    "blocked_reasons": list(exc.reasons),
                    "error_code": exc.code,
                    "details_available": True,
                }
            except Exception as exc:
                error_code = "model_call_failed"
                model_status = "error"
                model_error = "模型调用失败，请稍后重试。"
                model_preview["model_call_attempted"] = True
                model_preview["execution_mode"] = "external"
                model_preview["messages"] = []
                if outbound_summary is not None:
                    outbound_summary = {
                        **outbound_summary,
                        "status": "failed",
                        "processing_mode": "external",
                        "error_code": error_code,
                    }
        elif not actions.get("model_chat_allowed", model_config.connected):
            model_status = "blocked" if provided_runtime_capabilities else "offline"
            reasons = actions.get("model_chat_blocked_reasons") or ["当前策略不允许模型调用"]
            model_error = (
                "模型未连接；已完成检索和策略仿真，但没有伪造 AI 回复。"
                if not provided_runtime_capabilities
                else "；".join(str(item) for item in reasons)
            )
        else:
            error_code = "outbound_gateway_required"
            model_status = "blocked"
            model_error = "外发网关未配置，已阻断模型调用。"
            model_preview["execution_mode"] = "local"
            model_preview["connected"] = False
            model_preview["messages"] = []

    return {
        "assistant_message": assistant_message,
        "model_status": model_status,
        "model_error": model_error,
        "error_code": error_code,
        "retrieved_context": public_context,
        "simulation_decision": decision.model_dump(mode="json"),
        "llm_payload_preview": model_preview,
        "pending_insights": pending_insights,
        "safety": safety,
        "safety_notes": [safety["notice"], *public_context.get("safety_notes", [])],
        "input_digest": input_digest,
        "input_summary": {
            "execution_mode": execution_mode,
            "message_length": len(message),
            "current_event_id": current_event_id,
            "selected_event_count": 1 if current_event_id else 0,
            "include_trauma": include_trauma,
            "rule_override_keys": sorted((payload.get("manual_rule_overrides") or {}).keys()),
        },
        "runtime_capabilities": runtime_capabilities,
        "outbound_summary": outbound_summary,
    }


def _input_digest(
    *,
    message: str,
    current_event_id: str | None,
    include_trauma: bool,
    rules: dict[str, Any],
    execution_mode: str,
) -> str:
    payload = {
        "user_input": message,
        "selected_event_ids": [current_event_id] if current_event_id else [],
        "include_trauma": include_trauma,
        "temporary_rule_overrides": rules,
        "execution_mode": execution_mode,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _simulation_source_ids(
    retrieval: dict[str, Any],
) -> list[str]:
    """Return the fixed, eligible memory IDs represented in the payload."""

    source_ids: list[str] = []

    def add(value: Any) -> None:
        text = str(value or "").strip()
        if text and text not in source_ids:
            source_ids.append(text)

    def add_many(values: Any) -> None:
        if isinstance(values, (list, tuple, set)):
            for value in values:
                add(value)

    for key in (
        "current_event",
        "events",
        "answers",
        "patterns",
        "resources",
    ):
        items = retrieval.get(key)
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            add(item.get("id"))
            if key == "answers":
                add_many(item.get("source_event_ids"))
                add_many(item.get("evidence_event_ids"))
            elif key == "patterns":
                add_many(item.get("evidence_event_ids"))

    profile = retrieval.get("profile")
    if isinstance(profile, dict):
        add(profile.get("id"))
        for claim in profile.get("confirmed_claims") or []:
            if isinstance(claim, dict):
                add(claim.get("id"))
                add_many(claim.get("evidence_event_ids"))
                add_many(claim.get("source_memory_ids"))
    return source_ids


def _simulation_model_context(retrieval: dict[str, Any]) -> dict[str, Any]:
    """Project diagnostic retrieval into evidence safe enough for the model."""

    confirmed_edge_event_ids = {
        str(edge.get(key) or "").strip()
        for edge in retrieval.get("confirmed_same_pattern_edges") or []
        if isinstance(edge, dict)
        for key in ("source_id", "target_id")
        if str(edge.get(key) or "").strip()
    }
    qualified_events = [
        item
        for item in retrieval.get("events") or []
        if isinstance(item, dict)
        and (
            float(item.get("match_score") or 0.0) >= 0.30
            or str(item.get("id") or "") in confirmed_edge_event_ids
        )
    ]
    return {
        **retrieval,
        "events": qualified_events,
        # Recent events remain available in the diagnostic response, but recency
        # alone is not evidence that may be sent to the model.
        "recent_events": [],
    }


def _crisis_model_context(context: dict[str, Any]) -> dict[str, Any]:
    """Remove interpretive evidence while the safety response owns the turn."""

    profile = context.get("profile")
    safe_profile = (
        {**profile, "id": None, "confirmed_claims": []}
        if isinstance(profile, dict)
        else {"id": None, "confirmed_claims": []}
    )
    return {
        **context,
        "patterns": [],
        "profile": safe_profile,
    }


def _normalize_simulation_insights(
    value: Any,
    *,
    model_context: dict[str, Any],
) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    allowed_source_ids, pattern_source_ids = _simulation_candidate_source_ids(
        model_context
    )
    for item in value:
        if not isinstance(item, dict):
            continue
        payload_kind = str(item.get("payload_kind") or "").strip()
        content = str(item.get("content") or "").strip()
        if payload_kind not in {"pattern", "meaning"} or not content:
            continue
        raw_source_ids = item.get("source_memory_ids")
        if not isinstance(raw_source_ids, list):
            continue
        source_memory_ids = list(
            dict.fromkeys(
                str(source_id).strip()
                for source_id in raw_source_ids
                if str(source_id).strip()
            )
        )
        if any(source_id not in allowed_source_ids for source_id in source_memory_ids):
            continue
        if payload_kind == "pattern" and (
            not source_memory_ids
            or any(source_id not in pattern_source_ids for source_id in source_memory_ids)
        ):
            continue
        return [
            {
                **item,
                "payload_kind": payload_kind,
                "content": content,
                "source_memory_ids": source_memory_ids,
            }
        ]
    return []


def _simulation_candidate_source_ids(
    model_context: dict[str, Any],
) -> tuple[set[str], set[str]]:
    """Return the exact IDs a model candidate may cite this turn."""

    allowed: set[str] = set()
    pattern_allowed: set[str] = set()

    def add_record(record: Any, *, pattern_evidence: bool) -> None:
        if not isinstance(record, dict):
            return
        record_ids = [
            record.get("id"),
            *(record.get("source_event_ids") or []),
            *(record.get("evidence_event_ids") or []),
            *(record.get("source_memory_ids") or []),
        ]
        normalized = {
            str(source_id).strip()
            for source_id in record_ids
            if str(source_id or "").strip()
        }
        allowed.update(normalized)
        if pattern_evidence:
            pattern_allowed.update(normalized)

    for key in ("events", "answers", "patterns", "resources"):
        for record in model_context.get(key) or []:
            add_record(
                record,
                pattern_evidence=key in {"events", "patterns"},
            )
    profile = model_context.get("profile")
    if isinstance(profile, dict):
        for claim in profile.get("confirmed_claims") or []:
            add_record(claim, pattern_evidence=True)
    return allowed, pattern_allowed


def _limit_assistant_questions(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    question_ends = [index for index, char in enumerate(text) if char in {"?", "？"}]
    if len(question_ends) <= 1:
        return text
    return text[: question_ends[0] + 1].strip() or None


def _external_retrieval_context(
    repository: Any,
    retrieval: dict[str, Any],
    user_id: str,
) -> dict[str, Any]:
    """Keep only current, non-hidden material eligible for external use."""

    try:
        memories = repository.list_memories(user_id)
    except (AttributeError, TypeError):
        memories = []
    eligible_event_ids = {
        item.id
        for item in memories
        if isinstance(item, EventMemory)
        and evaluate(
            item,
            EligibilityPurpose.RECALL,
            user_id=user_id,
            repository=repository,
        ).eligible
        and item.sensitivity != SensitivityLevel.TRAUMA
        and item.verification_status != VerificationStatus.REJECTED
    }
    memory_by_id = {
        str(item.id): item
        for item in memories
        if getattr(item, "id", None)
    }
    profile_model = retrieval.get("profile_model")
    profile_claim_by_id = {}
    for section in (
        "emotion_dynamics",
        "relationship_dynamics",
        "meaning_system",
        "regulation_system",
        "metacognition_system",
    ):
        for claim in getattr(profile_model, section, []) if profile_model else []:
            if getattr(claim, "id", None):
                profile_claim_by_id[str(claim.id)] = claim

    def records(value: Any) -> list[dict[str, Any]]:
        if isinstance(value, dict):
            return [value]
        return [item for item in value or [] if isinstance(item, dict)]

    def has_ineligible_evidence(item: dict[str, Any]) -> bool:
        node = memory_by_id.get(str(item.get("id") or "")) or profile_claim_by_id.get(
            str(item.get("id") or "")
        )
        if node is not None:
            return not evaluate(
                node,
                EligibilityPurpose.RECALL,
                user_id=user_id,
                repository=repository,
            ).eligible
        evidence_ids = [
            *records_to_ids(item.get("source_event_ids")),
            *records_to_ids(item.get("evidence_event_ids")),
            *records_to_ids(item.get("source_memory_ids")),
        ]
        return any(event_id not in eligible_event_ids for event_id in evidence_ids)

    def records_to_ids(value: Any) -> list[str]:
        if not isinstance(value, (list, tuple, set)):
            return []
        return [str(item).strip() for item in value if str(item).strip()]

    context = dict(public_retrieval_context(retrieval))
    for key in ("events", "recent_events"):
        context[key] = [
            item
            for item in records(context.get(key))
            if item.get("id") in eligible_event_ids
            if not item.get("content_hidden")
            and item.get("sensitivity") != SensitivityLevel.TRAUMA.value
            and item.get("verification_status") != VerificationStatus.REJECTED.value
        ]
    current_event = context.get("current_event")
    if (
        not isinstance(current_event, dict)
        or current_event.get("id") not in eligible_event_ids
        or current_event.get("content_hidden")
        or current_event.get("sensitivity") == SensitivityLevel.TRAUMA.value
        or current_event.get("verification_status") == VerificationStatus.REJECTED.value
    ):
        context["current_event"] = None
    context["answers"] = [
        item
        for item in records(context.get("answers"))
        if not item.get("content_hidden")
        and item.get("sensitivity") != SensitivityLevel.TRAUMA.value
        and item.get("verification_status") != VerificationStatus.REJECTED.value
        and not has_ineligible_evidence(item)
    ]
    context["patterns"] = [
        item
        for item in records(context.get("patterns"))
        if not has_ineligible_evidence(item)
    ]
    profile = context.get("profile")
    if isinstance(profile, dict):
        context["profile"] = {
            **profile,
            "confirmed_claims": [
                claim
                for claim in records(profile.get("confirmed_claims"))
                if not has_ineligible_evidence(claim)
            ],
        }
    context["resources"] = [
        item
        for item in records(context.get("resources"))
        if not has_ineligible_evidence(item)
    ]
    return context


def build_strategy_messages(
    user_message: str,
    decision: SimulationDecision,
    retrieval_context: dict[str, Any],
    safety: dict[str, Any],
) -> list[dict[str, str]]:
    selected = decision.selected
    system_payload = {
        "role_boundary": {
            "purpose": "反思性记录与长期自我理解支持",
            "not_allowed": ["诊断", "替代心理咨询", "把推断说成用户的内在真相", "制造对 AI 的排他依赖"],
            "pattern_language": "模式只能作为阶段性假设，并邀请用户确认当前是否适用",
        },
        "safety": safety,
        "strategy": {
            "name": selected.strategy.value,
            "action_vector": selected.action.model_dump(),
            "predicted_state_delta": selected.delta,
            "risk_flags": selected.risk_flags,
            "expression_contract": [
                "先回应当前具体体验，再连接历史材料",
                "只引用 retrieval_context 中提供的记忆",
                "指出结构相似点，不宣称两件事必然属于同一模式",
                "整轮最多提出一个探索问题",
                "整轮最多输出一个候选洞察",
                "资源候选只由事件提取 v2 处理，本环节不得输出 resource 洞察",
                "pattern 洞察必须有上下文中的相似事件、已确认模式或已确认画像主张支撑",
                "pattern 或 meaning 候选必须输出 source_memory_ids，且只能引用 retrieval_context 中出现的 ID；pattern 至少引用一条证据",
                "避免诊断式和命令式语言",
            ],
        },
    }
    context_payload = {
        "events": retrieval_context.get("events", []),
        "recent_events": retrieval_context.get("recent_events", [])[:2],
        "answers": retrieval_context.get("answers", []),
        "patterns": retrieval_context.get("patterns", []),
        "resources": retrieval_context.get("resources", []),
        "confirmed_profile_claims": retrieval_context.get("profile", {}).get("confirmed_claims", []),
    }
    response_schema = {
        "assistant_message": "给用户的中文回应",
        "pending_insights": [
            {
                "payload_kind": "pattern|meaning",
                "content": "至多一条待确认候选，不写入长期记忆",
                "source_memory_ids": ["只能填写本轮 retrieval_context 中出现的 ID"],
            }
        ],
    }
    return [
        {
            "role": "system",
            "content": (
                "你是个人心理成长记忆系统中的反思对话助手。严格遵守以下结构化策略与边界：\n"
                + json.dumps(system_payload, ensure_ascii=False, indent=2)
                + "\n\n只返回 JSON 对象，结构为：\n"
                + json.dumps(response_schema, ensure_ascii=False, indent=2)
            ),
        },
        {"role": "system", "content": "以下是经过确认和安全过滤的可用记忆上下文；缺失内容不得自行补全：\n" + json.dumps(context_payload, ensure_ascii=False, indent=2)},
        {"role": "user", "content": user_message},
    ]


def _required_text(payload: dict[str, Any], key: str, maximum: int) -> str:
    value = str(payload.get(key) or "").strip()
    if not value:
        raise ValueError(f"{key} 不能为空")
    return value[:maximum]


def _optional_text(value: Any, maximum: int) -> str | None:
    text = str(value or "").strip()
    return text[:maximum] or None
