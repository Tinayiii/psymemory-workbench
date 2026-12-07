"""Explainable, rule-driven psychological state and strategy simulation.

The simulator is a research aid. Its numbers are inspectable hypotheses rather
than clinical measurements, diagnoses, or claims about a user's inner truth.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from pydantic import BaseModel, Field

from .enums import ProfileClaimStatus, Strategy, VerificationStatus
from .models import EventMemory, PatternBeliefMemory, ProfileClaim, UserDynamicsProfile


STATE_DIMENSIONS = (
    "cognition_dominance",
    "affect_intensity",
    "system_stability",
    "relational_safety",
    "meaning_coherence",
    "body_access",
    "defense_activation",
)

DIRECT_PROFILE_FIELDS = {
    "safety_cues",
    "threat_cues",
    "preferred_intervention_sequence",
    "slow_down_signals",
    "over_cognition_signals",
    "experiential_access",
    "helpful_question_styles",
    "unsuitable_interventions",
    "response_to_interpretation",
    "response_to_empathy",
    "response_to_advice",
}


class UserStateVector(BaseModel):
    cognition_dominance: float = Field(60, ge=0, le=100)
    affect_intensity: float = Field(50, ge=0, le=100)
    system_stability: float = Field(50, ge=0, le=100)
    relational_safety: float = Field(45, ge=0, le=100)
    meaning_coherence: float = Field(45, ge=0, le=100)
    body_access: float = Field(40, ge=0, le=100)
    defense_activation: float = Field(45, ge=0, le=100)


class StrategyActionVector(BaseModel):
    empathy: float = Field(0, ge=0, le=1)
    structure: float = Field(0, ge=0, le=1)
    interpretation: float = Field(0, ge=0, le=1)
    challenge: float = Field(0, ge=0, le=1)
    grounding: float = Field(0, ge=0, le=1)
    resource_activation: float = Field(0, ge=0, le=1)
    pacing: float = Field(0, ge=0, le=1)
    directiveness: float = Field(0, ge=0, le=1)
    uncertainty_softening: float = Field(0, ge=0, le=1)


class StateEvidence(BaseModel):
    dimension: str
    source_type: str
    source_id: str | None = None
    description: str
    effect: float = 0
    confidence: float = Field(0.5, ge=0, le=1)


class StateEstimate(BaseModel):
    state: UserStateVector
    evidence: list[StateEvidence] = Field(default_factory=list)
    matched_rules: list[str] = Field(default_factory=list)
    confidence: float = Field(0.5, ge=0, le=1)
    unknown_dimensions: list[str] = Field(default_factory=list)
    direct_profile_claim_ids: list[str] = Field(default_factory=list)
    background_profile_claim_ids: list[str] = Field(default_factory=list)
    ignored_profile_claim_ids: list[str] = Field(default_factory=list)
    manual_override_dimensions: list[str] = Field(default_factory=list)


class StrategySimulationResult(BaseModel):
    strategy: Strategy
    action: StrategyActionVector
    before: UserStateVector
    after: UserStateVector
    delta: dict[str, float]
    score: float
    phase_region: str
    risk_flags: list[str] = Field(default_factory=list)
    matched_rules: list[str] = Field(default_factory=list)
    reason: str
    eligible: bool = True


class SimulationDecision(BaseModel):
    state_estimate: StateEstimate
    candidates: list[StrategySimulationResult]
    selected_strategy: Strategy
    selected: StrategySimulationResult
    selection_reason: str
    rules_snapshot: dict[str, Any]


def default_rules() -> dict[str, Any]:
    return {
        "profile_confidence_threshold": 0.65,
        "score_weights": {
            "system_stability": 0.30,
            "relational_safety": 0.25,
            "meaning_coherence": 0.15,
            "body_access": 0.10,
            "affect_intensity": -0.08,
            "defense_activation": -0.12,
        },
        "thresholds": {
            "high_affect": 75,
            "low_stability": 40,
            "low_relational_safety": 40,
            "high_cognition": 75,
            "low_body_access": 35,
        },
        "action_multipliers": {
            "empathy": 1.0,
            "interpretation": 1.0,
            "challenge": 1.0,
            "grounding": 1.0,
        },
        "strategy_actions": {
            Strategy.HUMANISTIC_REFLECTION.value: {
                "empathy": 0.95, "structure": 0.25, "interpretation": 0.10,
                "challenge": 0.05, "grounding": 0.25, "resource_activation": 0.15,
                "pacing": 0.90, "directiveness": 0.10, "uncertainty_softening": 0.90,
            },
            Strategy.CBT_REFRAME.value: {
                "empathy": 0.50, "structure": 0.90, "interpretation": 0.45,
                "challenge": 0.35, "grounding": 0.20, "resource_activation": 0.35,
                "pacing": 0.50, "directiveness": 0.70, "uncertainty_softening": 0.45,
            },
            Strategy.ACT_VALUES.value: {
                "empathy": 0.65, "structure": 0.45, "interpretation": 0.35,
                "challenge": 0.20, "grounding": 0.35, "resource_activation": 0.35,
                "pacing": 0.70, "directiveness": 0.30, "uncertainty_softening": 0.75,
            },
            Strategy.DBT_GROUNDING.value: {
                "empathy": 0.65, "structure": 0.70, "interpretation": 0.05,
                "challenge": 0.05, "grounding": 1.00, "resource_activation": 0.70,
                "pacing": 0.85, "directiveness": 0.65, "uncertainty_softening": 0.65,
            },
            Strategy.PATTERN_REFLECTION.value: {
                "empathy": 0.60, "structure": 0.55, "interpretation": 0.85,
                "challenge": 0.30, "grounding": 0.10, "resource_activation": 0.20,
                "pacing": 0.55, "directiveness": 0.30, "uncertainty_softening": 0.85,
            },
            Strategy.RESOURCE_ACTIVATION.value: {
                "empathy": 0.55, "structure": 0.65, "interpretation": 0.10,
                "challenge": 0.05, "grounding": 0.75, "resource_activation": 1.00,
                "pacing": 0.75, "directiveness": 0.55, "uncertainty_softening": 0.60,
            },
            Strategy.INTEGRATIVE_SUPPORT.value: {
                "empathy": 0.80, "structure": 0.65, "interpretation": 0.45,
                "challenge": 0.15, "grounding": 0.45, "resource_activation": 0.50,
                "pacing": 0.80, "directiveness": 0.35, "uncertainty_softening": 0.85,
            },
        },
    }


def merge_rule_overrides(overrides: dict[str, Any] | None) -> dict[str, Any]:
    rules = default_rules()
    if not overrides:
        return rules
    for section in ("score_weights", "thresholds", "action_multipliers"):
        incoming = overrides.get(section)
        if isinstance(incoming, dict):
            for key, value in incoming.items():
                if key in rules[section] and isinstance(value, (int, float)):
                    rules[section][key] = float(value)
    incoming_actions = overrides.get("strategy_actions")
    if isinstance(incoming_actions, dict):
        for strategy, values in incoming_actions.items():
            if strategy not in rules["strategy_actions"] or not isinstance(values, dict):
                continue
            for key, value in values.items():
                if key in rules["strategy_actions"][strategy] and isinstance(value, (int, float)):
                    rules["strategy_actions"][strategy][key] = _clamp(float(value), 0, 1)
    threshold = overrides.get("profile_confidence_threshold")
    if isinstance(threshold, (int, float)):
        rules["profile_confidence_threshold"] = _clamp(float(threshold), 0, 1)
    return rules


def estimate_state_from_input(
    message: str,
    *,
    current_event: EventMemory | None = None,
    profile: UserDynamicsProfile | None = None,
    patterns: list[PatternBeliefMemory] | None = None,
    previous_state: UserStateVector | None = None,
    manual_override: dict[str, Any] | None = None,
    rules: dict[str, Any] | None = None,
) -> StateEstimate:
    rules = rules or default_rules()
    state = (previous_state or UserStateVector()).model_copy(deep=True)
    values = state.model_dump()
    evidence: list[StateEvidence] = []
    matched: list[str] = []
    text = message.strip()

    def adjust(dimension: str, amount: float, rule: str, description: str, source_type: str = "message", source_id: str | None = None, confidence: float = 0.65) -> None:
        values[dimension] = _clamp(values[dimension] + amount)
        evidence.append(StateEvidence(dimension=dimension, source_type=source_type, source_id=source_id, description=description, effect=amount, confidence=confidence))
        if rule not in matched:
            matched.append(rule)

    affect_terms = _matched_terms(text, ("崩溃", "受不了", "很难受", "焦虑", "恐慌", "挫败", "害怕", "委屈", "羞耻", "紧张", "难过"))
    if affect_terms:
        adjust("affect_intensity", min(24, 5 + 4 * len(affect_terms)), "message.affect_terms", f"出现高唤起情绪词：{'、'.join(affect_terms)}")
        adjust("system_stability", -min(15, 3 * len(affect_terms)), "message.affect_load", "当前表达显示情绪负荷正在占用调节空间")
    cognition_terms = _matched_terms(text, ("为什么", "分析", "模式", "机制", "意味着", "理解", "逻辑", "想清楚"))
    if cognition_terms:
        adjust("cognition_dominance", min(16, 3 * len(cognition_terms)), "message.cognitive_language", f"表达正在主动寻找解释：{'、'.join(cognition_terms)}")
    body_terms = _matched_terms(text, ("胸口", "心跳", "胃", "呼吸", "发抖", "身体", "头疼", "想哭", "僵住"))
    if body_terms:
        adjust("body_access", min(18, 4 * len(body_terms)), "message.body_access", f"用户能够描述身体信号：{'、'.join(body_terms)}")
    uncertainty_terms = _matched_terms(text, ("不知道", "说不清", "不明白", "混乱", "没办法"))
    if uncertainty_terms:
        adjust("meaning_coherence", -min(18, 4 * len(uncertainty_terms)), "message.low_coherence", "当前体验还没有形成清晰解释")
    self_attack_terms = _matched_terms(text, ("都是我的错", "我不够好", "我太差", "我没用", "证明自己", "让人失望", "不配"))
    if self_attack_terms:
        adjust("defense_activation", min(20, 5 * len(self_attack_terms)), "message.self_attack", f"出现自我攻击或证明压力：{'、'.join(self_attack_terms)}")
        adjust("relational_safety", -min(12, 3 * len(self_attack_terms)), "message.relational_threat", "自我价值压力可能降低关系中的可暴露感")

    if current_event is not None:
        if current_event.emotion_intensity is not None:
            adjust("affect_intensity", (current_event.emotion_intensity - 3) * 5, "event.emotion_intensity", f"当前事件情绪强度为 {current_event.emotion_intensity}/5", "event", current_event.id, 0.8)
        if current_event.body_sense:
            adjust("body_access", 8, "event.body_sense", "当前事件保存了身体感受", "event", current_event.id, 0.8)
        if current_event.meaning:
            adjust("meaning_coherence", 7, "event.meaning", "当前事件已有用户确认或保存的意义表述", "event", current_event.id, 0.75)

    direct_ids: list[str] = []
    background_ids: list[str] = []
    ignored_ids: list[str] = []
    if profile:
        for claim in _profile_claims(profile):
            verified = claim.verification_status in {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}
            active = claim.status in {ProfileClaimStatus.ACTIVE, ProfileClaimStatus.REVISED}
            confident = (claim.confidence if claim.confidence is not None else 0.5) >= rules["profile_confidence_threshold"]
            if not (verified and active):
                ignored_ids.append(claim.id)
                continue
            if claim.field not in DIRECT_PROFILE_FIELDS:
                background_ids.append(claim.id)
                continue
            if not confident:
                ignored_ids.append(claim.id)
                continue
            direct_ids.append(claim.id)
            claim_text = claim.claim
            if claim.field == "threat_cues" and _claim_matches_message(claim_text, text):
                adjust("relational_safety", -9, "profile.threat_cue", f"命中已确认的关系威胁线索：{claim_text}", "profile_claim", claim.id, claim.confidence or 0.65)
                adjust("defense_activation", 8, "profile.threat_cue_defense", "威胁线索可能提高防御", "profile_claim", claim.id, claim.confidence or 0.65)
            elif claim.field == "safety_cues" and _claim_matches_message(claim_text, text):
                adjust("relational_safety", 7, "profile.safety_cue", f"命中已确认的安全线索：{claim_text}", "profile_claim", claim.id, claim.confidence or 0.65)
            elif claim.field in {"over_cognition_signals", "slow_down_signals"} and _claim_matches_message(claim_text, text):
                adjust("cognition_dominance", 7, "profile.over_cognition", f"命中需要降速的已确认信号：{claim_text}", "profile_claim", claim.id, claim.confidence or 0.65)
                adjust("body_access", -5, "profile.over_cognition_body", "过度认知化可能暂时降低体验接触", "profile_claim", claim.id, claim.confidence or 0.65)
            elif claim.field == "experiential_access":
                if any(term in claim_text for term in ("低", "困难", "不容易", "较弱")):
                    adjust("body_access", -8, "profile.low_experiential_access", f"已确认画像：{claim_text}", "profile_claim", claim.id, claim.confidence or 0.65)

    if patterns:
        for pattern in patterns:
            if pattern.user_verified and _claim_matches_message(pattern.pattern_name, text):
                evidence.append(StateEvidence(dimension="meaning_coherence", source_type="pattern", source_id=pattern.id, description=f"找到可能相关的已确认模式：{pattern.pattern_name}", effect=0, confidence=pattern.confidence or 0.6))
                background_ids.append(pattern.id)

    override_dimensions: list[str] = []
    if isinstance(manual_override, dict):
        for dimension in STATE_DIMENSIONS:
            value = manual_override.get(dimension)
            if isinstance(value, (int, float)):
                values[dimension] = _clamp(float(value))
                override_dimensions.append(dimension)
                evidence.append(StateEvidence(dimension=dimension, source_type="manual_override", description=f"研究者手动覆盖为 {values[dimension]:.1f}", effect=0, confidence=1))

    unknown = [dimension for dimension in STATE_DIMENSIONS if not any(item.dimension == dimension for item in evidence)]
    confidence = min(0.92, 0.42 + min(0.35, len(evidence) * 0.035) + (0.08 if current_event else 0))
    return StateEstimate(
        state=UserStateVector(**{key: round(value, 2) for key, value in values.items()}),
        evidence=evidence,
        matched_rules=matched,
        confidence=round(confidence, 3),
        unknown_dimensions=unknown,
        direct_profile_claim_ids=direct_ids,
        background_profile_claim_ids=background_ids,
        ignored_profile_claim_ids=ignored_ids,
        manual_override_dimensions=override_dimensions,
    )


def simulate_all_strategies(estimate: StateEstimate, *, rules: dict[str, Any]) -> list[StrategySimulationResult]:
    return [simulate_strategy(strategy, estimate, rules=rules) for strategy in (
        Strategy.HUMANISTIC_REFLECTION,
        Strategy.CBT_REFRAME,
        Strategy.ACT_VALUES,
        Strategy.DBT_GROUNDING,
        Strategy.PATTERN_REFLECTION,
        Strategy.RESOURCE_ACTIVATION,
        Strategy.INTEGRATIVE_SUPPORT,
    )]


def simulate_strategy(strategy: Strategy, estimate: StateEstimate, *, rules: dict[str, Any]) -> StrategySimulationResult:
    action_payload = deepcopy(rules["strategy_actions"][strategy.value])
    for key, multiplier in rules["action_multipliers"].items():
        if key in action_payload:
            action_payload[key] = _clamp(action_payload[key] * multiplier, 0, 1)
    action = StrategyActionVector(**action_payload)
    before = estimate.state
    thresholds = rules["thresholds"]
    matched: list[str] = []
    risks: list[str] = []
    eligible = True

    delta = {
        "cognition_dominance": (action.structure * 8) + (action.interpretation * 5) - (action.grounding * 8),
        "affect_intensity": -(action.empathy * 7) - (action.grounding * 12) + (action.challenge * 8) + (action.interpretation * 3),
        "system_stability": (action.empathy * 7) + (action.structure * 7) + (action.grounding * 9) - (action.challenge * 7),
        "relational_safety": (action.empathy * 11) + (action.pacing * 6) + (action.uncertainty_softening * 5) - (action.challenge * 9) - (action.directiveness * 3),
        "meaning_coherence": (action.structure * 6) + (action.interpretation * 10) + (action.resource_activation * 3),
        "body_access": (action.grounding * 12) + (action.pacing * 3) - (action.interpretation * 4),
        "defense_activation": -(action.empathy * 8) - (action.uncertainty_softening * 7) - (action.grounding * 4) + (action.challenge * 11) + (action.directiveness * 3),
    }

    if before.affect_intensity >= thresholds["high_affect"] and before.system_stability <= thresholds["low_stability"]:
        matched.append("guard.high_affect_low_stability")
        if action.interpretation > 0.4 or action.challenge > 0.2:
            delta["system_stability"] -= 12
            delta["defense_activation"] += 12
            risks.append("deep_interpretation_during_overload")
            eligible = False
    if before.relational_safety <= thresholds["low_relational_safety"]:
        matched.append("guard.low_relational_safety")
        delta["relational_safety"] += action.empathy * 5
        if action.challenge > 0.2 or action.interpretation > 0.65:
            risks.append("relational_safety_too_low_for_challenge")
            eligible = False
    if before.cognition_dominance >= thresholds["high_cognition"] and before.body_access <= thresholds["low_body_access"]:
        matched.append("guard.cognitive_freeze")
        delta["system_stability"] += action.grounding * 5
        delta["body_access"] += action.grounding * 6
        if action.interpretation > action.grounding:
            risks.append("may_reinforce_over_cognition")
    if estimate.direct_profile_claim_ids and action.empathy >= 0.6 and action.pacing >= 0.6:
        matched.append("profile.confirmed_preferences_supported")
        delta["relational_safety"] += 3

    after_values = {dimension: _clamp(getattr(before, dimension) + amount) for dimension, amount in delta.items()}
    after = UserStateVector(**{key: round(value, 2) for key, value in after_values.items()})
    score = sum(getattr(after, key) * weight for key, weight in rules["score_weights"].items())
    if not eligible:
        score -= 18
    phase = classify_phase(after)
    reason = _strategy_reason(strategy, after, risks, matched)
    return StrategySimulationResult(
        strategy=strategy,
        action=action,
        before=before,
        after=after,
        delta={key: round(value, 2) for key, value in delta.items()},
        score=round(score, 3),
        phase_region=phase,
        risk_flags=risks,
        matched_rules=matched,
        reason=reason,
        eligible=eligible,
    )


def choose_strategy(estimate: StateEstimate, *, rules: dict[str, Any]) -> SimulationDecision:
    candidates = simulate_all_strategies(estimate, rules=rules)
    eligible = [candidate for candidate in candidates if candidate.eligible] or candidates
    selected = max(eligible, key=lambda item: item.score)
    return SimulationDecision(
        state_estimate=estimate,
        candidates=sorted(candidates, key=lambda item: item.score, reverse=True),
        selected_strategy=selected.strategy,
        selected=selected,
        selection_reason=f"在当前可用策略中，{selected.strategy.value} 的预测整合分最高（{selected.score:.2f}），且风险守卫允许执行。",
        rules_snapshot=rules,
    )


def classify_phase(state: UserStateVector) -> str:
    if state.affect_intensity >= 75 and state.system_stability <= 35:
        return "chaotic_overload"
    if state.affect_intensity >= 72 and state.cognition_dominance <= 45:
        return "emotional_flooding"
    if state.cognition_dominance >= 75 and state.body_access <= 35:
        return "cognitive_freeze"
    if state.system_stability >= 68 and state.relational_safety >= 60 and state.meaning_coherence >= 55:
        return "integrated_stable"
    if state.system_stability >= 48 and state.relational_safety >= 48 and state.affect_intensity <= 72:
        return "exploration_window"
    return "low_engagement"


def _strategy_reason(strategy: Strategy, after: UserStateVector, risks: list[str], matched: list[str]) -> str:
    if risks:
        return f"预测会触发风险：{'、'.join(risks)}。"
    strengths = sorted(
        (("稳定性", after.system_stability), ("关系安全", after.relational_safety), ("意义连贯", after.meaning_coherence), ("身体接触", after.body_access)),
        key=lambda item: item[1], reverse=True,
    )[:2]
    suffix = "；已通过状态守卫" if matched else ""
    return f"{strategy.value} 预计优先改善{strengths[0][0]}和{strengths[1][0]}{suffix}。"


def _profile_claims(profile: UserDynamicsProfile) -> list[ProfileClaim]:
    claims: list[ProfileClaim] = []
    for section in ("emotion_dynamics", "relationship_dynamics", "meaning_system", "regulation_system", "metacognition_system"):
        claims.extend(getattr(profile, section))
    return claims


def _matched_terms(text: str, terms: tuple[str, ...]) -> list[str]:
    return [term for term in terms if term in text]


def _claim_matches_message(claim: str, message: str) -> bool:
    meaningful = [token for token in _simple_tokens(claim) if len(token) >= 2]
    return any(token in message for token in meaningful) or any(term in claim and term in message for term in ("评价", "关心", "建议", "分析", "身体", "停顿", "忽略", "新环境"))


def _simple_tokens(text: str) -> list[str]:
    cleaned = text.replace("，", " ").replace("。", " ").replace("/", " ").replace("、", " ").replace("：", " ")
    return [item.strip() for item in cleaned.split() if item.strip()]


def _clamp(value: float, minimum: float = 0, maximum: float = 100) -> float:
    return max(minimum, min(maximum, value))
