"""Evidence-grounded semantic comparison for shortlisted event pairs."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from .event_features import event_recall_signature
from .models import EventMemory
from .pattern_recall import STRUCTURE_DIMENSIONS, shared_structure_level


# The outbound gateway caps one message at 12,000 characters. Three pairs keep
# both input evidence and the complete output contract inside that boundary.
MAX_SEMANTIC_PAIRS_PER_CALL = 3
SEMANTIC_PAIR_ANALYSIS_VERSION = "pattern-workflow-v7-multi-chain"


class PairDimensionJudgment(BaseModel):
    verdict: Literal["similar", "different", "insufficient_evidence"]
    left_evidence: str = ""
    right_evidence: str = ""
    rationale: str = ""


class PairSemanticJudgment(BaseModel):
    pair_id: str = Field(min_length=1)
    pair_verdict: Literal[
        "same_pattern",
        "related_but_distinct",
        "different",
        "insufficient_evidence",
    ] | None = None
    dimensions: dict[str, PairDimensionJudgment]
    shared_pattern_summary: str = ""
    counterevidence: list[str] = Field(default_factory=list)

    @property
    def matched_dimensions(self) -> list[str]:
        return [
            dimension
            for dimension in STRUCTURE_DIMENSIONS
            if self.dimensions[dimension].verdict == "similar"
        ]


@dataclass(frozen=True, slots=True)
class PairSemanticInput:
    pair_id: str
    left_event_id: str
    right_event_id: str
    left_document: str
    right_document: str

    @classmethod
    def from_events(
        cls,
        *,
        pair_id: str,
        left: EventMemory,
        right: EventMemory,
        left_source_excerpt: str = "",
        right_source_excerpt: str = "",
    ) -> "PairSemanticInput":
        return cls(
            pair_id=pair_id,
            left_event_id=left.id,
            right_event_id=right.id,
            left_document=_event_document(left, left_source_excerpt),
            right_document=_event_document(right, right_source_excerpt),
        )


class PatternPairSemanticJudge:
    """Own the bounded model contract and conservative response parsing."""

    @staticmethod
    def messages(inputs: list[PairSemanticInput]) -> list[dict[str, str]]:
        bounded = inputs[:MAX_SEMANTIC_PAIRS_PER_CALL]
        payload = [
            {
                "pair_id": _request_pair_id(index),
                "left": item.left_document,
                "right": item.right_document,
            }
            for index, item in enumerate(bounded, start=1)
        ]
        return [
            {
                "role": "system",
                "content": (
                    "你是保守的跨事件模式比较器。目标是识别用户在不同事件中反复出现的具体心理反应链，"
                    "不是寻找宽泛主题。共同机制必须在两条事件中都是主要内容，并且能分别找到直接证据。"
                    "不能只用支持、稳定、意义、连接、自主等普遍需要，把两件不同的事抽象成同一模式；"
                    "同样痛苦、都在反思、都发生于工作学习、都获得积极体验、使用同一种活动，或出现同一"
                    "人物，也不足以构成 same_pattern。不同阶段可以属于同一模式，但只有在两边直接呈现"
                    "相同的具体自我/关系理解或反应倾向时才成立，不能事后发明一条更抽象的共同轴线。"
                    "不得诊断、补全因果或推断时间演变。只返回中文 JSON 对象。"
                ),
            },
            {
                "role": "user",
                "content": (
                    "先逐对核验并比较五个维度："
                    "trigger_signature 是实际引起反应的情境或变化；梦境内容、环境背景或故事开场不能仅因"
                    "出现在前面就当作触发。self_relevant_appraisal 是用户如何理解自己、他人或关系，不是"
                    "事件主题。emotion_body_response 比较具体情绪、身体反应及其变化过程，不只比较正负"
                    "方向。coping_behavior 比较实际反应的功能；都写日记、反思或交谈不自动相近。"
                    "outcome_or_aftereffect 是反应之后发生的变化或影响；原事件、行为或情绪的重述不是结果。"
                    "字段不像该维度或一侧缺少可比较内容时用 insufficient_evidence。"
                    "多条内容必须逐条比较并取最重要的对应项，不要拼成笼统长文本；只有附带句子碰巧相似，"
                    "但不是两条事件的主要内容时，不能判 similar。部分重合只要心理功能相同且在两边都居于"
                    "核心，可以判 similar，并把差异写入 rationale。相反状态不能在单个维度内判为 similar，"
                    "但整对事件仍可能在其他核心维度支持下属于同一模式。"
                    "pair_verdict 只能是 same_pattern、related_but_distinct、different 或 "
                    "insufficient_evidence。same_pattern 必须同时满足：self_relevant_appraisal 为 similar；"
                    "五个维度中至少三个维度为 similar；能用输入证据写出具体、可被反驳的重复反应链。"
                    "若只有宽泛主题、普遍需要、单一情绪、共同活动或非核心细节相近，返回 "
                    "related_but_distinct。若直接内容指向不同机制，返回 different；关键字段无有效内容则"
                    "返回 insufficient_evidence。"
                    "left_evidence 和 right_evidence 各返回 1 到 3 条输入中的逐字短引文数组，不要改写、"
                    "调序后拼成一整段。输出 {pairs:[{pair_id,pair_verdict,shared_pattern_summary,"
                    "counterevidence,dimensions:{维度:{verdict,left_evidence,right_evidence,rationale}}}]}。"
                    "shared_pattern_summary 必须具体描述‘在什么情境下，把什么理解为什么，随后如何反应’，"
                    "无法用两边的直接证据填完整时不得返回 same_pattern。counterevidence 写最强的一条差异。"
                    "\npairs="
                    + json.dumps(payload, ensure_ascii=False)
                ),
            },
        ]

    @staticmethod
    def parse_response(
        value: Any,
        *,
        inputs: list[PairSemanticInput],
    ) -> dict[str, PairSemanticJudgment]:
        if not isinstance(value, dict) or not isinstance(value.get("pairs"), list):
            return {}
        input_by_request_id = {
            _request_pair_id(index): item
            for index, item in enumerate(inputs, start=1)
        }
        parsed: dict[str, PairSemanticJudgment] = {}
        for raw_pair in value["pairs"]:
            if not isinstance(raw_pair, dict):
                continue
            response_pair_id = str(raw_pair.get("pair_id") or "").strip()
            source = input_by_request_id.get(response_pair_id)
            if source is None or source.pair_id in parsed:
                continue
            raw_dimensions = raw_pair.get("dimensions")
            if not isinstance(raw_dimensions, dict):
                raw_dimensions = {}
            dimensions = {
                dimension: _dimension_judgment(
                    raw_dimensions.get(dimension),
                    left_document=source.left_document,
                    right_document=source.right_document,
                )
                for dimension in STRUCTURE_DIMENSIONS
            }
            parsed[source.pair_id] = PairSemanticJudgment(
                pair_id=source.pair_id,
                pair_verdict=_pair_verdict(raw_pair.get("pair_verdict")),
                dimensions=dimensions,
                shared_pattern_summary=_bounded_text(
                    raw_pair.get("shared_pattern_summary"), 500
                ),
                counterevidence=_bounded_texts(
                    raw_pair.get("counterevidence"), 8, 500
                ),
            )
        return parsed

    @staticmethod
    def inputs_from_messages(
        messages: list[dict[str, str]],
        *,
        originals: list[PairSemanticInput],
    ) -> list[PairSemanticInput]:
        """Bind redacted outbound evidence back to internal IDs by list position."""

        if len(messages) < 2:
            return []
        content = str(messages[1].get("content") or "")
        marker = "pairs="
        if marker not in content:
            return []
        try:
            payload = json.loads(content.split(marker, 1)[1])
        except json.JSONDecodeError:
            return []
        if not isinstance(payload, list):
            return []
        result: list[PairSemanticInput] = []
        for index, item in enumerate(payload, start=1):
            if not isinstance(item, dict):
                continue
            if index > len(originals):
                break
            if str(item.get("pair_id") or "").strip() != _request_pair_id(index):
                continue
            original = originals[index - 1]
            result.append(
                PairSemanticInput(
                    pair_id=original.pair_id,
                    left_event_id=original.left_event_id,
                    right_event_id=original.right_event_id,
                    left_document=str(item.get("left") or ""),
                    right_document=str(item.get("right") or ""),
                )
            )
        expected_count = min(len(originals), MAX_SEMANTIC_PAIRS_PER_CALL)
        if len(payload) != expected_count or len(result) != expected_count:
            return []
        return result


def apply_semantic_judgment(
    *,
    pattern_structure: dict[str, Any],
    judgment: PairSemanticJudgment,
) -> tuple[dict[str, Any], list[str], str]:
    """Use semantic verdicts as the gate while retaining lexical diagnostics."""

    updated = dict(pattern_structure)
    lexical = updated.get("dimension_matches")
    if not isinstance(lexical, dict):
        lexical = {}
    semantic_matches: dict[str, dict[str, Any]] = {}
    structure_evidence: dict[str, str] = {}
    for dimension in STRUCTURE_DIMENSIONS:
        item = judgment.dimensions[dimension]
        lexical_item = lexical.get(dimension)
        if not isinstance(lexical_item, dict):
            lexical_item = {}
        evidence = " / ".join(
            value for value in (item.left_evidence, item.right_evidence) if value
        )
        matched = item.verdict == "similar"
        semantic_matches[dimension] = {
            "matched": matched,
            "score": 1.0 if matched else 0.0,
            "basis": "model_semantic",
            "verdict": item.verdict,
            "left_evidence": item.left_evidence,
            "right_evidence": item.right_evidence,
            "rationale": item.rationale,
            "evidence": evidence if matched else "",
            "lexical_score": lexical_item.get("score"),
            "lexical_matched": bool(lexical_item.get("matched")),
        }
        if matched and (item.rationale or evidence):
            structure_evidence[dimension] = item.rationale or evidence

    if (
        judgment.pair_verdict == "same_pattern"
        and "self_relevant_appraisal" in judgment.matched_dimensions
        and len(judgment.matched_dimensions) >= 3
    ):
        level = "strong"
    else:
        level = "none"
    updated.update(
        {
            "lexical_dimension_matches": lexical,
            "dimension_matches": semantic_matches,
            "matched_structure_dimensions": judgment.matched_dimensions,
            "structure_evidence": structure_evidence,
            "shared_structure_level": level,
            "pair_match_method": "model_semantic",
            "semantic_pair_verdict": judgment.pair_verdict,
            "semantic_pair_summary": judgment.shared_pattern_summary,
            "semantic_counterevidence": list(judgment.counterevidence),
        }
    )
    field_map = {
        "trigger_signature": ("trigger_signature", "trigger_context"),
        "self_relevant_appraisal": ("self_relevant_appraisal", "internal_response"),
        "emotion_body_response": ("emotion_body_response",),
        "coping_behavior": ("coping_behavior", "external_behavior"),
        "outcome_or_aftereffect": ("outcome_or_aftereffect", "outcome"),
    }
    for dimension, keys in field_map.items():
        value = structure_evidence.get(dimension)
        if value:
            for key in keys:
                updated[key] = value

    reasons: list[str] = []
    if judgment.shared_pattern_summary:
        reasons.append(f"共同结构：{judgment.shared_pattern_summary}")
    first_difference = next(
        (
            item.rationale
            for item in judgment.dimensions.values()
            if item.verdict == "different" and item.rationale
        ),
        "",
    )
    counter = first_difference or next(iter(judgment.counterevidence), "")
    if counter:
        reasons.append(f"差异/反例：{counter}")
    return updated, reasons, level


def _event_document(event: EventMemory, source_excerpt: str) -> str:
    projection = event_recall_signature(event)
    fact = projection["fact"]
    experience = projection["experience"]
    dimensions = {
        "trigger_signature": "；".join(
            _bounded_text(value, 180)
            for value in (fact["what"], fact["context"], fact["trigger"])
            if str(value or "").strip()
        ),
        "self_relevant_appraisal": _bounded_text(experience["thoughts"], 240),
        "emotion_body_response": "；".join(
            [
                *[_bounded_text(value, 80) for value in experience["emotion_basic"]],
                *[_bounded_text(value, 80) for value in experience["emotion_actual"]],
                _bounded_text(experience["body_sense"], 180),
            ]
        ).strip("；"),
        "coping_behavior": _bounded_text(experience["behavior"], 240),
        "outcome_or_aftereffect": _bounded_text(fact["result"], 240),
    }
    emotion_chains = [
        {
            "trigger": _bounded_text(chain.trigger, 240),
            "thought": _bounded_text(chain.thought, 240),
            "emotion": _bounded_text(chain.emotion, 180),
            "behavior": _bounded_text(chain.behavior, 240),
            "outcome": _bounded_text(chain.outcome, 240),
        }
        for chain in event.emotion_chains
    ]
    payload = {
        "dimensions": dimensions,
        "emotion_chains": emotion_chains,
    }
    if source_excerpt.strip():
        payload["source_excerpt"] = _bounded_text(source_excerpt, 300)
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _request_pair_id(index: int) -> str:
    return f"pair-{index}"


def _dimension_judgment(
    value: Any,
    *,
    left_document: str,
    right_document: str,
) -> PairDimensionJudgment:
    raw = value if isinstance(value, dict) else {}
    verdict = str(raw.get("verdict") or "insufficient_evidence").strip()
    if verdict not in {"similar", "different", "insufficient_evidence"}:
        verdict = "insufficient_evidence"
    left = _grounded_evidence(raw.get("left_evidence"), left_document)
    right = _grounded_evidence(raw.get("right_evidence"), right_document)
    if verdict in {"similar", "different"} and not (left and right):
        verdict = "insufficient_evidence"
    return PairDimensionJudgment(
        verdict=verdict,
        left_evidence=left,
        right_evidence=right,
        rationale=_bounded_text(raw.get("rationale"), 1000),
    )


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", value).casefold()


def _grounded_evidence(value: Any, document: str) -> str:
    if isinstance(value, list):
        fragments = [
            _bounded_text(fragment, 500)
            for fragment in value[:3]
            if _bounded_text(fragment, 500)
        ]
    else:
        text = _bounded_text(value, 1000)
        if not text:
            return ""
        fragments = [
            fragment.strip()
            for fragment in re.split(r"[；;\r\n]+", text)
            if fragment.strip()
        ]
    compact_document = _compact(document)
    grounded = [
        fragment
        for fragment in fragments
        if _compact(fragment) in compact_document
    ]
    return "；".join(_unique(grounded))


def _pair_verdict(value: Any) -> str | None:
    verdict = str(value or "").strip()
    if verdict in {
        "same_pattern",
        "related_but_distinct",
        "different",
        "insufficient_evidence",
    }:
        return verdict
    return None


def _bounded_text(value: Any, maximum: int) -> str:
    return str(value or "").strip()[:maximum]


def _bounded_texts(value: Any, maximum_items: int, maximum_length: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return _unique([_bounded_text(item, maximum_length) for item in value[:maximum_items]])


def _unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result
