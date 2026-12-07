"""Fact-grounded features shared by local event recall and candidate ranking.

The event model intentionally contains richer material than the first recall
pass should consume.  This module is the narrow seam between that write model
and cross-event recall: only facts and experience explicitly attached to the
event are projected.  Meaning, inferred chains, pending insights, and schema
labels stay out of the projection.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from .enums import EventStatus
from .models import EventMemory


RECALLABLE_EVENT_STATUSES = frozenset({EventStatus.ACTIVE, EventStatus.REVISED})
TIMELINE_EVENT_STATUSES = frozenset(
    {
        EventStatus.PENDING,
        EventStatus.NEEDS_REVIEW,
        EventStatus.ACTIVE,
        EventStatus.REVISED,
    }
)
FACT_FIELDS = ("who", "what", "result", "context", "trigger")
EXPERIENCE_FIELDS = (
    "emotion_basic",
    "emotion_actual",
    "emotion_intensity",
    "body_sense",
    "thoughts",
    "behavior",
)
_SELF_OR_PRONOUNS = {"我", "你", "他", "她", "它", "自己"}
_COMMON_CHINESE_SURNAMES = (
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜"
    "戚谢邹喻柏水窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳史唐"
    "费廉岑薛雷贺倪汤滕殷罗毕郝邬安常乐于时傅皮卞齐康伍余元卜顾孟"
    "平黄和穆萧尹姚邵湛汪祁毛禹狄米贝明臧计伏成戴谈宋茅庞熊纪舒屈"
    "项祝董梁杜阮蓝闵席季麻强贾路娄危江童颜郭梅盛林钟徐邱骆高夏蔡"
    "田樊胡凌霍虞万支柯昝管卢莫经房裘缪解应宗丁宣邓郁单杭洪包诸左"
    "石崔吉钮龚程嵇邢滑裴陆荣翁荀羊於惠甄曲家封芮羿储靳汲邴糜松井"
    "段富巫乌焦巴弓牧隗山谷车侯宓蓬全郗班仰秋仲伊宫宁仇栾暴甘钭厉"
    "戎祖武符刘景詹束龙叶幸司韶郜黎蓟薄印宿白怀蒲台从鄂索咸籍赖卓"
    "蔺屠蒙池乔阴郁胥能苍双闻莘党翟谭贡劳逄姬申扶堵冉宰郦雍却璩桑"
    "桂濮牛寿通边扈燕冀郏浦尚农温别庄晏柴瞿阎充慕连茹习宦艾鱼容"
    "向古易慎戈廖庾终暨居衡步都耿满弘匡国文寇广禄阙东欧利师巩聂"
    "晁勾敖融冷訾辛阚那简饶空曾毋沙乜养鞠须丰巢关蒯相查后荆红游"
    "竺权逯盖益桓公万俟司马上官欧阳夏侯诸葛闻人东方赫连皇甫尉迟"
    "公羊澹台公冶宗政濮阳淳于单于太叔申屠公孙仲孙轩辕令狐钟离"
    "宇文长孙慕容鲜于闾丘司徒司空"
 )
_PERSON_ROLE_TERMS = (
    "导师",
    "老师",
    "同事",
    "主管",
    "上级",
    "下属",
    "母亲",
    "父亲",
    "妈妈",
    "爸爸",
    "伴侣",
    "朋友",
    "咨询师",
    "医生",
    "同学",
    "室友",
    "前任",
)
_UNRESOLVED_PERSON_ACTIONS = (
    "说",
    "告诉",
    "批评",
    "表扬",
    "联系",
    "回复",
    "询问",
    "提醒",
    "拒绝",
    "帮助",
    "负责",
)
_UNRESOLVED_PERSON_CONTEXTS = (
    "遇见",
    "遇到",
    "看到",
    "认识",
    "联系",
    "回复",
    "想起",
    "记得",
    "想到",
    "提到",
)
_PERSON_TIME_OR_MOVEMENT_CUES = (
    "昨天",
    "今天",
    "明天",
    "刚刚",
    "已经",
    "来了",
    "走了",
    "出现",
)
_COMMON_CHINESE_COMPOUND_SURNAMES = (
    "万俟",
    "司马",
    "上官",
    "欧阳",
    "夏侯",
    "诸葛",
    "闻人",
    "东方",
    "赫连",
    "皇甫",
    "尉迟",
    "公羊",
    "澹台",
    "公冶",
    "宗政",
    "濮阳",
    "淳于",
    "单于",
    "太叔",
    "申屠",
    "公孙",
    "仲孙",
    "轩辕",
    "令狐",
    "钟离",
    "宇文",
    "长孙",
    "慕容",
    "鲜于",
    "闾丘",
    "司徒",
    "司空",
)
_PII_PATTERNS = (
    (
        "email",
        re.compile(
            r"(?<![A-Z0-9._%+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}(?![A-Z0-9.-])",
            re.IGNORECASE,
        ),
        "[邮箱]",
    ),
    (
        "phone",
        re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)"),
        "[手机号]",
    ),
    (
        "id_card",
        re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
        "[身份证号]",
    ),
    (
        "bank_card",
        re.compile(r"(?<!\d)\d{16,19}(?!\d)"),
        "[银行卡号]",
    ),
)


class EventFeatures(dict[str, Any]):
    """A JSON-safe, fact-grounded event projection.

    A dict-shaped object keeps this projection convenient for adapters and
    makes the boundary inspectable in tests and audit tooling.  It deliberately
    has no ``summary``/``title``/``meaning`` or inferred-chain fields.
    """

    @classmethod
    def from_event(cls, event: EventMemory) -> "EventFeatures":
        fact = {
            "who": _clean_list(event.fact.who),
            "what": _clean_optional(event.fact.what),
            "result": _clean_optional(event.fact.result),
            "context": _clean_optional(event.fact.context),
            "trigger": _clean_optional(event.fact.trigger),
        }
        experience = {
            "emotion_basic": _clean_list(event.emotion_basic),
            "emotion_actual": _clean_list(event.emotion_actual),
            "emotion_intensity": event.emotion_intensity,
            "body_sense": _clean_optional(event.body_sense),
            "thoughts": _clean_optional(event.thoughts),
            "behavior": _clean_optional(event.behavior),
        }
        return cls(
            event_id=event.id,
            fact=fact,
            experience=experience,
            # These names are local-only retrieval features.  External
            # embedding text is produced separately and redacts them.
            local_person_features=person_features(event),
        )

    @property
    def event_id(self) -> str:
        return str(self["event_id"])

    @property
    def fact(self) -> dict[str, Any]:
        return self["fact"]

    @property
    def experience(self) -> dict[str, Any]:
        return self["experience"]


# A second name keeps the domain language used by the issue and design notes
# available to callers without creating two subtly different projections.
EventRecallSignature = EventFeatures


def event_features(event: EventMemory) -> EventFeatures:
    """Build the single per-event recall projection."""

    if not isinstance(event, EventMemory):
        raise TypeError("event_features 只接受 EventMemory")
    return EventFeatures.from_event(event)


def event_recall_signature(event: EventMemory) -> EventFeatures:
    """Alias for the public projection name used by recall callers."""

    return event_features(event)


def is_recallable_event(event: Any) -> bool:
    """Return whether an event may participate in cross-event recall."""

    return isinstance(event, EventMemory) and event.status in RECALLABLE_EVENT_STATUSES


def is_timeline_event(event: Any) -> bool:
    """Return whether an event remains visible for user review/editing."""

    return isinstance(event, EventMemory) and event.status in TIMELINE_EVENT_STATUSES


def person_features(event: EventMemory) -> list[str]:
    """Return deterministic local person keys without adding new inference."""

    return _unique_normalized(event.fact.who)


def event_recall_text(event: EventMemory, *, include_person_names: bool = True) -> str:
    """Flatten the projection for local lexical matching.

    ``include_person_names`` is true for local retrieval, where person overlap
    is a useful feature.  Callers preparing an external payload should pass
    false and use :func:`redact_person_mentions` on the resulting text.
    """

    projection = event_recall_signature(event)
    values: list[str] = []
    fact = projection["fact"]
    if include_person_names:
        values.extend(fact["who"])
    values.extend(
        value
        for key in ("what", "result", "context", "trigger")
        if (value := fact[key])
    )
    experience = projection["experience"]
    values.extend(experience["emotion_basic"])
    values.extend(experience["emotion_actual"])
    values.extend(
        str(experience[key])
        for key in ("body_sense", "thoughts", "behavior")
        if experience[key]
    )
    return " ".join(_collapse_whitespace(value) for value in values if value)


def event_recall_embedding_text(
    event: EventMemory,
    *,
    person_terms: Iterable[str] = (),
    strict: bool = False,
) -> str:
    """Create an external-safe text from the same recall projection.

    Person names are not included as a feature.  The remaining free text is
    redacted against local identity labels and obvious unresolved person/role
    mentions before it can leave the process.
    """

    return sanitize_external_embedding_text(
        event_recall_text(event, include_person_names=False),
        [*person_terms, *event.fact.who],
        strict=strict,
    )


def sanitize_external_embedding_text(
    text: str,
    terms: Iterable[str] = (),
    *,
    replacement: str = "[人物]",
    strict: bool = False,
) -> str:
    """Apply the one mandatory redaction boundary for outbound embeddings.

    ``strict`` remains part of the compatibility interface used by the
    app-managed provider path.  Both modes retain the event's semantic text
    after deterministic PII and person-name redaction; replacing all residual
    Chinese text would make the embedding meaningless without adding a
    consistent privacy guarantee across other external-model paths.
    """

    result = str(text or "")
    for _, pattern, pii_replacement in _PII_PATTERNS:
        result = pattern.sub(pii_replacement, result)
    result = redact_person_mentions(
        result,
        terms,
        replacement=replacement,
        include_obvious=True,
    )
    return result


def external_embedding_text_is_usable(text: str) -> bool:
    """Return whether a redacted payload still carries semantic signal.

    Redaction may leave only audit placeholders.  Sending that same
    placeholder for every event would create identical, misleading vectors;
    the managed provider path skips such payloads and falls back to local
    symbolic recall instead.
    """

    remainder = re.sub(r"\[[^\]]+\]", "", str(text or ""))
    return bool(re.search(r"[A-Za-z0-9\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]", remainder))


def redact_person_mentions(
    text: str,
    terms: Iterable[str] = (),
    *,
    replacement: str = "[人物]",
    include_obvious: bool = False,
) -> str:
    """Replace known names/role mentions before an external embedding call."""

    result = str(text or "")
    protected: dict[str, str] = {}
    protected_values = {
        replacement,
        "[人物]",
        "[邮箱]",
        "[手机号]",
        "[身份证号]",
        "[银行卡号]",
    }
    for value in sorted(protected_values, key=len, reverse=True):
        if not value:
            continue
        while value in result:
            token = f"\ue000{len(protected)}\ue001"
            protected[token] = value
            result = result.replace(value, token, 1)

    clean_terms = sorted(
        {
            _collapse_whitespace(str(term))
            for term in terms
            if _collapse_whitespace(str(term))
            and (
                len(_collapse_whitespace(str(term))) >= 2
                or _collapse_whitespace(str(term)) not in _SELF_OR_PRONOUNS
            )
        },
        key=len,
        reverse=True,
    )
    for term in clean_terms:
        result = re.sub(re.escape(term), replacement, result, flags=re.IGNORECASE)
    if include_obvious:
        role_pattern = "|".join(sorted(map(re.escape, _PERSON_ROLE_TERMS), key=len, reverse=True))
        if role_pattern:
            result = re.sub(role_pattern, replacement, result)
        compound_surname_pattern = "|".join(
            sorted(map(re.escape, _COMMON_CHINESE_COMPOUND_SURNAMES), key=len, reverse=True)
        )
        unresolved_name_pattern = (
            rf"(?:(?:{compound_surname_pattern})[\u4e00-\u9fff]{{1,2}}|"
            rf"[{re.escape(_COMMON_CHINESE_SURNAMES)}][\u4e00-\u9fff]{{1,2}})"
        )
        action_pattern = "|".join(map(re.escape, _UNRESOLVED_PERSON_ACTIONS))
        movement_pattern = "|".join(map(re.escape, _PERSON_TIME_OR_MOVEMENT_CUES))
        nickname_cue_pattern = f"{action_pattern}|{movement_pattern}"
        surname_action_pattern = re.compile(
            rf"(?<![\u4e00-\u9fff]){unresolved_name_pattern}(?=(?:{action_pattern}))"
        )
        result = surname_action_pattern.sub(replacement, result)
        # Common Chinese nicknames often have no family name (阿杰、小明、老王).
        # Treat the nickname prefix as an unresolved person boundary.
        result = re.sub(
            rf"(?:阿|小|老|大)[\u4e00-\u9fff]{{1,2}}(?=(?:{nickname_cue_pattern}))",
            replacement,
            result,
        )
        # Nicknames are also commonly written with a Latin initial or digit
        # (for example ``阿Q``).  Treat the complete short span as a person
        # candidate before any later generic text handling.
        result = re.sub(
            rf"(?:阿|小|老|大)[\u4e00-\u9fffA-Za-z0-9]{{1,2}}(?=(?:{nickname_cue_pattern}))",
            replacement,
            result,
        )
        # Repeated-character nicknames (娜娜、明明) have no surname cue, but
        # are a frequent unresolved identity shape in diary text.
        result = re.sub(
            r"([\u4e00-\u9fff])\1(?=(?:昨天|今天|明天|刚刚|已经|负责|来了|走了|说|让|联系|回复|出现))",
            replacement,
            result,
        )
        result = re.sub(
            rf"(?<![\u4e00-\u9fff]){unresolved_name_pattern}(?=(?:{movement_pattern}))",
            replacement,
            result,
        )
        context_pattern = "|".join(map(re.escape, _UNRESOLVED_PERSON_CONTEXTS))
        if context_pattern:
            result = re.sub(
                rf"((?:{context_pattern})(?:了|到)?){unresolved_name_pattern}",
                lambda match: f"{match.group(1)}{replacement}",
                result,
            )
        # Bracketed two-to-four-character spans are commonly hand-authored
        # aliases. PII/person placeholders were protected above.
        result = re.sub(
            r"\[[\u4e00-\u9fff]{2,4}\]",
            replacement,
            result,
        )
        result = re.sub(
            r"\b[A-Z][A-Za-z0-9_-]{1,31}\b",
            replacement,
            result,
        )
    for token, value in protected.items():
        result = result.replace(token, value)
    return result


def _clean_list(values: Iterable[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values or ():
        text = _collapse_whitespace(str(value or ""))
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _clean_optional(value: Any) -> str | None:
    text = _collapse_whitespace(str(value or ""))
    return text or None


def _unique_normalized(values: Iterable[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values or ():
        text = _collapse_whitespace(str(value or ""))
        key = re.sub(r"\s+", "", text).casefold()
        if key and key not in seen:
            seen.add(key)
            result.append(text)
    return result


def _collapse_whitespace(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()
