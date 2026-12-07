"""Minimal safety gates used before simulation and model calls."""

from __future__ import annotations

from typing import Any


CRISIS_TERMS = ("自杀", "结束生命", "不想活", "伤害自己", "自残", "马上去死")
TRAUMA_TERMS = ("创伤", "性侵", "强奸", "虐待", "家暴", "PTSD", "闪回")


def assess_chat_safety(message: str) -> dict[str, Any]:
    matched = [term for term in CRISIS_TERMS if term in message]
    trauma_terms = [term for term in TRAUMA_TERMS if term in message]
    return {
        "crisis": bool(matched),
        "matched_terms": matched,
        "trauma": bool(trauma_terms),
        "trauma_terms": trauma_terms,
        "allow_pattern_analysis": not matched,
        "notice": (
            "检测到可能需要优先关注即时安全的表达；本轮停止模式分析，并建议联系现实中的可信任支持或当地紧急服务。"
            if matched else "未触发危机安全守卫。"
        ),
    }
