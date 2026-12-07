"""Local, conservative person-mention normalization and role mapping.

This module deliberately does not use an LLM or embedding model.  The event
extractor supplies raw evidence; identity resolution remains explainable and
reviewable on the local side.
"""

from __future__ import annotations

import re
import hashlib
import json
from typing import Any, Iterable

from pypinyin import Style, lazy_pinyin

from .enums import (
    PersonAppearanceContext,
    PersonEntityKind,
    PersonMentionResolutionStatus,
    PersonMentionType,
    PersonReferenceResolution,
    PersonRoleDomain,
    PersonRoleLabel,
    RelationshipType,
)
from .models import EventMemory, PersonMemory, PersonMention


IDENTITY_EXTRACTION_POLICY_VERSION = "identity-v2"
_IDENTITY_MENTION_KEYS = (
    "mention_text",
    "mention_type",
    "entity_kind",
    "appearance_context",
    "reference_resolution",
    "local_entity_key",
    "raw_role_text",
    "role_domain",
    "relationship_hint",
    "identity_clues",
    "evidence_text",
    "confidence",
    "is_dream_or_fictional",
    "is_user_self",
)


def _stable_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _stable_text_list(value: Any) -> list[str]:
    values = value if isinstance(value, (list, tuple, set)) else ([] if value is None else [value])
    return sorted({text for item in values if (text := _stable_text(item))})


def identity_replay_payload(event: EventMemory, raw_mentions: Any = None) -> list[dict[str, Any]]:
    """Return the bounded, deterministic raw input used by identity parsing.

    A missing/empty model payload follows the existing local fallback and is
    represented explicitly, so retries have an auditable input even for legacy
    events that only contain ``fact.who``.
    """

    if raw_mentions is None and event.person_mentions_payload is not None:
        values = event.person_mentions_payload
    elif isinstance(raw_mentions, list):
        # An explicit empty model result is meaningful: it says that this
        # extraction found no person evidence.  Do not silently replace it
        # with the broader ``fact.who`` display field.
        values = raw_mentions
    else:
        values = [{"mention_text": value} for value in event.fact.who]
    payload: list[dict[str, Any]] = []
    seen: set[str] = set()
    for value in values[:20]:
        raw = {"mention_text": value} if isinstance(value, str) else value
        if not isinstance(raw, dict):
            continue
        item: dict[str, Any] = {}
        for key in _IDENTITY_MENTION_KEYS:
            if key not in raw:
                continue
            current = raw.get(key)
            if key in {"identity_clues"}:
                item[key] = _stable_text_list(current)[:8]
            elif key in {"is_dream_or_fictional", "is_user_self"}:
                item[key] = bool(current)
            elif key == "confidence":
                try:
                    item[key] = max(0.0, min(1.0, float(current)))
                except (TypeError, ValueError):
                    item[key] = None
            else:
                item[key] = _stable_text(current)
        if "mention_text" not in item:
            item["mention_text"] = ""
        encoded = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if encoded in seen:
            continue
        seen.add(encoded)
        payload.append(item)
    payload.sort(key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return payload


def identity_input_snapshot(event: EventMemory, raw_mentions: Any = None) -> dict[str, Any]:
    """Build the identity-only version projection; display fields are excluded."""

    fact = event.fact
    return {
        "fact": {
            "who": _stable_text_list(fact.who),
            "context": _stable_text(fact.context),
            "what": _stable_text(fact.what),
            "trigger": _stable_text(fact.trigger),
            "result": _stable_text(fact.result),
        },
        "event_evidence_texts": _stable_text_list(event.event_evidence_texts),
        "person_mentions": identity_replay_payload(event, raw_mentions),
    }


def identity_event_version(event: EventMemory, raw_mentions: Any = None) -> str:
    """Hash only event evidence and raw person data identity processing consumes."""

    encoded = json.dumps(
        identity_input_snapshot(event, raw_mentions),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def prepare_identity_event(event: EventMemory, raw_mentions: Any = None) -> EventMemory:
    """Attach the replay input/version before the event is exposed to workers."""

    payload = identity_replay_payload(event, raw_mentions)
    return event.model_copy(
        update={
            "person_mentions_payload": payload,
            "identity_event_version": identity_event_version(event, payload),
        }
    )


def current_identity_event_version(event: EventMemory) -> str:
    """Recompute the current version so direct event edits cannot bypass CAS."""

    return identity_event_version(event, event.person_mentions_payload)


ROLE_DOMAIN_LABELS: dict[PersonRoleDomain, tuple[PersonRoleLabel, ...]] = {
    PersonRoleDomain.FAMILY: (
        PersonRoleLabel.MOTHER, PersonRoleLabel.FATHER, PersonRoleLabel.PARENT_UNSPECIFIED,
        PersonRoleLabel.STEPMOTHER, PersonRoleLabel.STEPFATHER, PersonRoleLabel.STEPPARENT_UNSPECIFIED,
        PersonRoleLabel.ADOPTIVE_MOTHER, PersonRoleLabel.ADOPTIVE_FATHER,
        PersonRoleLabel.ADOPTIVE_PARENT_UNSPECIFIED, PersonRoleLabel.GUARDIAN,
        PersonRoleLabel.OLDER_SISTER, PersonRoleLabel.YOUNGER_SISTER, PersonRoleLabel.SISTER_UNSPECIFIED,
        PersonRoleLabel.OLDER_BROTHER, PersonRoleLabel.YOUNGER_BROTHER,
        PersonRoleLabel.BROTHER_UNSPECIFIED, PersonRoleLabel.SIBLING_UNSPECIFIED,
        PersonRoleLabel.DAUGHTER, PersonRoleLabel.SON, PersonRoleLabel.CHILD_UNSPECIFIED,
        PersonRoleLabel.GRANDMOTHER, PersonRoleLabel.GRANDFATHER,
        PersonRoleLabel.GRANDPARENT_UNSPECIFIED, PersonRoleLabel.GRANDDAUGHTER,
        PersonRoleLabel.GRANDSON, PersonRoleLabel.GRANDCHILD_UNSPECIFIED,
        PersonRoleLabel.AUNT, PersonRoleLabel.UNCLE, PersonRoleLabel.COUSIN,
        PersonRoleLabel.NIECE, PersonRoleLabel.NEPHEW, PersonRoleLabel.PARENT_IN_LAW,
        PersonRoleLabel.SIBLING_IN_LAW, PersonRoleLabel.CHILD_IN_LAW,
        PersonRoleLabel.EXTENDED_FAMILY_OTHER,
    ),
    PersonRoleDomain.INTIMATE: (
        PersonRoleLabel.SPOUSE, PersonRoleLabel.COMMITTED_PARTNER,
        PersonRoleLabel.DATING_PARTNER, PersonRoleLabel.ROMANTIC_INTEREST,
        PersonRoleLabel.AMBIGUOUS_INTIMATE_CONNECTION,
    ),
    PersonRoleDomain.SOCIAL: (
        PersonRoleLabel.CLOSE_FRIEND, PersonRoleLabel.FRIEND, PersonRoleLabel.ONLINE_FRIEND,
        PersonRoleLabel.ACQUAINTANCE, PersonRoleLabel.ROOMMATE, PersonRoleLabel.NEIGHBOR,
        PersonRoleLabel.COMMUNITY_PEER,
    ),
    PersonRoleDomain.EDUCATION: (
        PersonRoleLabel.TEACHER, PersonRoleLabel.ACADEMIC_ADVISOR, PersonRoleLabel.MENTOR,
        PersonRoleLabel.TUTOR, PersonRoleLabel.CLASSMATE, PersonRoleLabel.SCHOOLMATE,
        PersonRoleLabel.STUDENT, PersonRoleLabel.MENTEE,
    ),
    PersonRoleDomain.WORK: (
        PersonRoleLabel.DIRECT_MANAGER, PersonRoleLabel.SKIP_LEVEL_MANAGER,
        PersonRoleLabel.COLLEAGUE, PersonRoleLabel.DIRECT_REPORT, PersonRoleLabel.COLLABORATOR,
        PersonRoleLabel.BUSINESS_PARTNER, PersonRoleLabel.CLIENT, PersonRoleLabel.CUSTOMER,
        PersonRoleLabel.RECRUITER, PersonRoleLabel.INTERVIEWER, PersonRoleLabel.INVESTOR,
        PersonRoleLabel.VENDOR_OR_CONTRACTOR,
    ),
    PersonRoleDomain.CARE_SUPPORT: (
        PersonRoleLabel.THERAPIST, PersonRoleLabel.COUNSELOR, PersonRoleLabel.PSYCHIATRIST,
        PersonRoleLabel.MEDICAL_DOCTOR, PersonRoleLabel.NURSE, PersonRoleLabel.COACH,
        PersonRoleLabel.SOCIAL_WORKER, PersonRoleLabel.CAREGIVER,
        PersonRoleLabel.PEER_SUPPORT_MEMBER, PersonRoleLabel.SUPPORT_GROUP_FACILITATOR,
    ),
    PersonRoleDomain.SERVICE_INSTITUTION: (
        PersonRoleLabel.LANDLORD, PersonRoleLabel.TENANT, PersonRoleLabel.LEGAL_PROFESSIONAL,
        PersonRoleLabel.GOVERNMENT_STAFF, PersonRoleLabel.POLICE_OFFICER, PersonRoleLabel.DRIVER,
        PersonRoleLabel.DELIVERY_WORKER, PersonRoleLabel.DOMESTIC_WORKER,
        PersonRoleLabel.SERVICE_PROVIDER,
    ),
    PersonRoleDomain.PUBLIC_SYMBOLIC: (
        PersonRoleLabel.PUBLIC_FIGURE, PersonRoleLabel.AUTHOR_OR_CREATOR,
        PersonRoleLabel.INFLUENCER, PersonRoleLabel.RELIGIOUS_OR_SPIRITUAL_FIGURE,
        PersonRoleLabel.FICTIONAL_CHARACTER, PersonRoleLabel.DREAM_CHARACTER,
    ),
    PersonRoleDomain.OTHER: (PersonRoleLabel.PET, PersonRoleLabel.IMPORTANT_PERSON_UNDEFINED, PersonRoleLabel.OTHER_CUSTOM),
}


ROLE_ALIASES: dict[PersonRoleLabel, tuple[str, ...]] = {
    PersonRoleLabel.MOTHER: ("母亲", "妈妈", "母妈", "妈"),
    PersonRoleLabel.FATHER: ("父亲", "爸爸", "父亲大人", "爸"),
    PersonRoleLabel.PARENT_UNSPECIFIED: ("家长", "父母一方", "父母"),
    PersonRoleLabel.STEPMOTHER: ("继母", "后妈"),
    PersonRoleLabel.STEPFATHER: ("继父", "后爸"),
    PersonRoleLabel.GUARDIAN: ("监护人",),
    PersonRoleLabel.OLDER_SISTER: ("姐姐", "大姐"),
    PersonRoleLabel.YOUNGER_SISTER: ("妹妹",),
    PersonRoleLabel.SISTER_UNSPECIFIED: ("姐妹", "姐/妹"),
    PersonRoleLabel.OLDER_BROTHER: ("哥哥", "大哥"),
    PersonRoleLabel.YOUNGER_BROTHER: ("弟弟",),
    PersonRoleLabel.BROTHER_UNSPECIFIED: ("兄弟",),
    PersonRoleLabel.SIBLING_UNSPECIFIED: ("兄弟姐妹", "手足"),
    PersonRoleLabel.GRANDMOTHER: ("奶奶", "外婆", "姥姥", "祖母"),
    PersonRoleLabel.GRANDFATHER: ("爷爷", "外公", "姥爷", "祖父"),
    PersonRoleLabel.AUNT: ("阿姨", "姑姑", "姨妈", "舅妈"),
    PersonRoleLabel.UNCLE: ("叔叔", "伯父", "舅舅", "姑父"),
    PersonRoleLabel.COUSIN: ("表兄弟", "表姐妹", "堂兄弟", "堂姐妹", "表哥", "表姐", "表弟", "表妹"),
    PersonRoleLabel.SPOUSE: ("配偶", "妻子", "丈夫"),
    PersonRoleLabel.COMMITTED_PARTNER: ("伴侣", "对象", "爱人"),
    PersonRoleLabel.DATING_PARTNER: ("男朋友", "女朋友", "恋人"),
    PersonRoleLabel.ROMANTIC_INTEREST: ("喜欢的人", "暗恋对象", "心上人"),
    PersonRoleLabel.CLOSE_FRIEND: ("挚友", "好友", "最好的朋友"),
    PersonRoleLabel.FRIEND: ("朋友", "好友"),
    PersonRoleLabel.ONLINE_FRIEND: ("网友", "线上朋友"),
    PersonRoleLabel.ACQUAINTANCE: ("熟人", "认识的人"),
    PersonRoleLabel.ROOMMATE: ("室友", "舍友"),
    PersonRoleLabel.NEIGHBOR: ("邻居"),
    PersonRoleLabel.COMMUNITY_PEER: ("同门", "社群成员", "队友", "同好"),
    PersonRoleLabel.TEACHER: ("老师", "教师", "教授"),
    PersonRoleLabel.ACADEMIC_ADVISOR: ("导师", "指导老师", "论文导师"),
    PersonRoleLabel.MENTOR: ("引路人", "mentor"),
    PersonRoleLabel.TUTOR: ("家教", "辅导老师"),
    PersonRoleLabel.CLASSMATE: ("同学", "同班同学"),
    PersonRoleLabel.SCHOOLMATE: ("校友", "同校同学"),
    PersonRoleLabel.STUDENT: ("学生"),
    PersonRoleLabel.MENTEE: ("被指导者",),
    PersonRoleLabel.DIRECT_MANAGER: ("直属领导", "直线经理", "上司", "主管"),
    PersonRoleLabel.SKIP_LEVEL_MANAGER: ("大老板", "隔级领导"),
    PersonRoleLabel.COLLEAGUE: ("同事", "同僚"),
    PersonRoleLabel.DIRECT_REPORT: ("下属", "直接下属"),
    PersonRoleLabel.COLLABORATOR: ("合作伙伴", "合作同事"),
    PersonRoleLabel.BUSINESS_PARTNER: ("业务伙伴",),
    PersonRoleLabel.CLIENT: ("客户", "甲方"),
    PersonRoleLabel.CUSTOMER: ("顾客",),
    PersonRoleLabel.RECRUITER: ("招聘者", "HR", "人事"),
    PersonRoleLabel.INTERVIEWER: ("面试官",),
    PersonRoleLabel.INVESTOR: ("投资人",),
    PersonRoleLabel.VENDOR_OR_CONTRACTOR: ("供应商", "外包", "承包商"),
    PersonRoleLabel.THERAPIST: ("咨询师", "心理咨询师"),
    PersonRoleLabel.COUNSELOR: ("辅导员", "顾问"),
    PersonRoleLabel.PSYCHIATRIST: ("精神科医生",),
    PersonRoleLabel.MEDICAL_DOCTOR: ("医生", "大夫"),
    PersonRoleLabel.NURSE: ("护士",),
    PersonRoleLabel.COACH: ("教练"),
    PersonRoleLabel.SOCIAL_WORKER: ("社工"),
    PersonRoleLabel.CAREGIVER: ("照护者", "护工"),
    PersonRoleLabel.PEER_SUPPORT_MEMBER: ("互助成员",),
    PersonRoleLabel.SUPPORT_GROUP_FACILITATOR: ("支持小组带领者",),
    PersonRoleLabel.LANDLORD: ("房东",),
    PersonRoleLabel.TENANT: ("租客",),
    PersonRoleLabel.LEGAL_PROFESSIONAL: ("律师", "法律顾问"),
    PersonRoleLabel.GOVERNMENT_STAFF: ("工作人员", "公务员"),
    PersonRoleLabel.POLICE_OFFICER: ("警察", "民警"),
    PersonRoleLabel.DRIVER: ("司机", "出租车司机"),
    PersonRoleLabel.DELIVERY_WORKER: ("外卖员", "快递员"),
    PersonRoleLabel.DOMESTIC_WORKER: ("家政",),
    PersonRoleLabel.SERVICE_PROVIDER: ("服务人员",),
    PersonRoleLabel.PUBLIC_FIGURE: ("名人", "公众人物"),
    PersonRoleLabel.AUTHOR_OR_CREATOR: ("作者", "创作者"),
    PersonRoleLabel.INFLUENCER: ("博主", "网红", "意见领袖"),
    PersonRoleLabel.RELIGIOUS_OR_SPIRITUAL_FIGURE: ("宗教人物", "精神导师"),
    PersonRoleLabel.FICTIONAL_CHARACTER: ("虚构人物", "小说人物", "角色"),
    PersonRoleLabel.DREAM_CHARACTER: ("梦中人物", "梦里的人"),
    PersonRoleLabel.PET: ("宠物", "猫", "狗"),
    PersonRoleLabel.IMPORTANT_PERSON_UNDEFINED: ("重要他人",),
}


SELF_TERMS = {"我", "自己", "本人", "用户", "用户本人", "作者"}
PRONOUN_TERMS = {
    "她",
    "他",
    "它",
    "他们",
    "她们",
    "对方",
    "某人",
    "这个人",
    "那个人",
}
GROUP_TERMS = {"父母", "家人", "同事们", "同学们", "朋友们", "大家", "人群", "众人", "团队", "参与者"}
NON_PERSON_TERMS = {"下", "上", "杯子", "地点", "上海", "北京", "云南-天安-丹东"}
EXCLUDED_PERSON_REFERENCES = {
    "你",
    "您",
    "别人",
    "有人",
    "大家",
    "我们",
    "权威",
    "gpt",
    "chatgpt",
    "claude",
    "deepseek",
    "glm",
    "ai",
    "人工智能",
    "模型",
    "大模型",
    "语言模型",
    "gemini",
    "kimi",
    "copilot",
    "豆包",
    "通义千问",
    "文心一言",
    "讯飞星火",
    "智谱清言",
}
AI_TOOL_REFERENCE_PATTERN = re.compile(
    r"^(?:(?:gpt|chatgpt|claude|deepseek|glm|gemini|kimi|copilot|qwen|llama)"
    r"(?:[-_./]?[a-z0-9]+)*(?:模型|助手|机器人|工具)?|"
    r"ai(?:模型|助手|机器人|工具)?)$",
    re.IGNORECASE,
)
ROLE_TEXTS = {alias for aliases in ROLE_ALIASES.values() for alias in aliases if alias.strip()}
ROLE_MODIFIERS = (
    "前任",
    "前",
    "原来",
    "原",
    "现任",
    "我的",
    "那个",
    "这位",
    "那位",
    "一位",
    "某位",
    "某个",
    "一个",
    "新来的",
    "新",
)
GENERIC_PERSON_REFERENCE_PATTERN = re.compile(
    r"^(?:别人|人家|陌生人|男人|女人|男孩|女孩|男生|女生|孩子|"
    r"(?:高中|大学|小学|初中|研究生)?同学|"
    r"(?:一个|某个|某位|一位|那个|这位|那位)?"
    r"(?:我(?:也)?(?:很)?喜欢的)?"
    r"(?:男人|女人|男孩|女孩|男生|女生|孩子))$",
    re.IGNORECASE,
)
ANONYMOUS_ANIMAL_REFERENCE_PATTERN = re.compile(
    r"^(?:(?:路|街)边的)?(?:(?:一|这|那|某)(?:只|条|匹|头))?"
    r"(?:流浪|小|大)?(?:猫|狗|犬|兔子|鸟|仓鼠|马|羊|牛|猪|鸭|鹅|鸡|乌龟|鱼|宠物)$",
    re.IGNORECASE,
)
ROSTER_EVIDENCE_PATTERN = re.compile(r"名单|名录|列表|花名册|人员表|报名(?:人|者)?")
PURE_NAME_ENUMERATION_PATTERN = re.compile(
    r"^(?:我)?(?:还)?(?:见了|见到|见到了|碰见|碰到了|遇见|遇到|遇到了)$"
)


def clean_person_name(value: Any) -> str:
    text = str(value or "").strip()
    previous = None
    while text != previous:
        previous = text
        text = re.sub(r"[（(][^（）()]*[）)]", "", text)
    text = re.sub(r"\s+", " ", text).strip(" 、,，;；")
    return text[:120]


def normalize_person_name(value: Any) -> str:
    return re.sub(r"\s+", "", clean_person_name(value).lower())


def _is_excluded_person_reference(value: Any) -> bool:
    normalized = normalize_person_name(value)
    return (
        normalized in EXCLUDED_PERSON_REFERENCES
        or AI_TOOL_REFERENCE_PATTERN.fullmatch(normalized) is not None
    )


def role_domain(value: Any) -> PersonRoleDomain | None:
    try:
        return PersonRoleDomain(str(value or "").strip())
    except ValueError:
        return None


def map_role_labels(raw_role_text: Any, domain: Any = None) -> list[PersonRoleLabel]:
    text = str(raw_role_text or "").strip()
    if not text:
        return []
    domains: Iterable[PersonRoleDomain]
    parsed_domain = role_domain(domain)
    domains = (parsed_domain,) if parsed_domain else ROLE_DOMAIN_LABELS.keys()
    labels: list[PersonRoleLabel] = []
    for current_domain in domains:
        for label in ROLE_DOMAIN_LABELS.get(current_domain, ()):
            aliases = ROLE_ALIASES.get(label, ())
            if any(alias.strip().lower() in text.lower() for alias in aliases):
                if label not in labels:
                    labels.append(label)
    return labels[:6]


def infer_mention_type(raw: dict[str, Any], mention_text: str) -> tuple[PersonMentionType, str | None]:
    lowered = mention_text.strip().lower()
    if bool(raw.get("is_user_self")) or lowered in SELF_TERMS:
        return PersonMentionType.SELF, "self_reference"
    if bool(raw.get("is_dream_or_fictional")) and not raw.get("entity_kind"):
        return (PersonMentionType.FICTIONAL if "虚构" in mention_text else PersonMentionType.DREAM), "dream_or_fictional"
    if (
        lowered in PRONOUN_TERMS
        or raw.get("mention_type") == PersonMentionType.PRONOUN.value
    ):
        return PersonMentionType.PRONOUN, "pronoun_without_stable_identity"
    if ANONYMOUS_ANIMAL_REFERENCE_PATTERN.fullmatch(mention_text.strip()):
        return PersonMentionType.ROLE, "anonymous_animal_without_stable_identity"
    if GENERIC_PERSON_REFERENCE_PATTERN.fullmatch(mention_text.strip()):
        return PersonMentionType.ROLE, "generic_person_reference"
    if lowered in GROUP_TERMS or lowered.endswith(("们", "群体", "人群")):
        return PersonMentionType.GROUP, "group_reference"
    if raw.get("mention_type") == PersonMentionType.GROUP.value:
        return PersonMentionType.GROUP, "group_reference"
    if lowered in NON_PERSON_TERMS:
        return PersonMentionType.NON_PERSON, "known_non_person"
    if lowered in ROLE_TEXTS or raw.get("mention_type") == PersonMentionType.ROLE.value:
        return PersonMentionType.ROLE, "role_only_without_identity"
    if raw.get("mention_type") in {
        PersonMentionType.SPECIFIC_PERSON.value,
        PersonMentionType.UNCERTAIN.value,
    }:
        return PersonMentionType(str(raw["mention_type"])), None
    if not clean_person_name(remove_role_suffix(mention_text)):
        return PersonMentionType.ROLE, "role_only_without_identity"
    return PersonMentionType.SPECIFIC_PERSON, None


def is_identity_candidate_eligible(mention: PersonMention) -> bool:
    """Return whether a mention is specific enough for the identity queue.

    Older databases may contain a generic mention saved before the local
    classifier learned its role-only form. Re-evaluate its text here so a
    stale candidate does not appear as a new person before history backfill.
    """

    if mention.mention_type not in {
        PersonMentionType.SPECIFIC_PERSON,
        PersonMentionType.UNCERTAIN,
    }:
        return False
    inferred_type, _ = infer_mention_type(
        {"mention_type": mention.mention_type.value},
        mention.mention_text,
    )
    return inferred_type in {
        PersonMentionType.SPECIFIC_PERSON,
        PersonMentionType.UNCERTAIN,
    }


def is_reviewable_stable_role(mention: PersonMention) -> bool:
    """Keep only the explicitly approved stable-role review seam."""

    return (
        mention.mention_type == PersonMentionType.ROLE
        and mention.entity_kind == PersonEntityKind.REAL_PERSON
        and PersonRoleLabel.MOTHER in mention.role_label_candidates
        and mention.mention_text in ROLE_ALIASES[PersonRoleLabel.MOTHER]
    )


def remove_role_suffix(value: Any) -> str:
    """Remove role words and common role-only qualifiers from a mention.

    The same helper is used for matching names such as ``老师F`` and for
    recognizing role-only mentions such as ``前咨询师``.  It must therefore
    keep the actual name while removing a role descriptor on either side.
    """

    text = clean_person_name(value)
    if not text:
        return ""
    suffixes = sorted(ROLE_TEXTS, key=len, reverse=True)
    changed = True
    while text and changed:
        changed = False
        for modifier in ROLE_MODIFIERS:
            if text.startswith(modifier) and text != modifier:
                text = text[len(modifier) :].strip(" 、,，")
                changed = True
                break
        if changed:
            continue
        if text in ROLE_TEXTS:
            return ""
        for role_text in suffixes:
            if text.endswith(role_text) and text != role_text:
                text = text[: -len(role_text)].strip(" 、,，")
                changed = True
                break
            if text.startswith(role_text) and text != role_text:
                text = text[len(role_text) :].strip(" 、,，")
                changed = True
                break
    return text


def mention_from_raw(
    *,
    user_id: str,
    event: EventMemory,
    raw: Any,
    source: str = "event_extraction",
) -> PersonMention | None:
    if isinstance(raw, str):
        raw = {"mention_text": raw}
    if not isinstance(raw, dict):
        return None
    mention_text = clean_person_name(raw.get("mention_text") or raw.get("name") or raw.get("text"))
    if not mention_text:
        return None
    if _is_excluded_person_reference(mention_text):
        return None
    mention_type, suppression_reason = infer_mention_type(raw, mention_text)
    raw_role_text = str(raw.get("raw_role_text") or "").strip()
    labels = (
        map_role_labels(raw_role_text or mention_text, raw.get("role_domain"))
        if raw_role_text or mention_type != PersonMentionType.SPECIFIC_PERSON
        else []
    )
    relationship_hint = None
    try:
        relationship_hint = RelationshipType(str(raw.get("relationship_hint") or "").strip())
    except ValueError:
        relationship_hint = None
    evidence = str(raw.get("evidence_text") or "").strip()[:500] or event.summary[:500]
    is_dream = bool(raw.get("is_dream_or_fictional")) or mention_type in {PersonMentionType.DREAM, PersonMentionType.FICTIONAL}
    try:
        entity_kind = PersonEntityKind(str(raw.get("entity_kind") or "").strip())
    except ValueError:
        entity_kind = (
            PersonEntityKind.DREAM_CHARACTER
            if mention_type == PersonMentionType.DREAM
            else PersonEntityKind.FICTIONAL_CHARACTER
            if mention_type == PersonMentionType.FICTIONAL
            else PersonEntityKind.PET
            if relationship_hint == RelationshipType.PET
            else PersonEntityKind.REAL_PERSON
        )
    try:
        appearance_context = PersonAppearanceContext(
            str(raw.get("appearance_context") or "").strip()
        )
    except ValueError:
        appearance_context = (
            PersonAppearanceContext.FICTIONAL
            if mention_type == PersonMentionType.FICTIONAL
            else PersonAppearanceContext.DREAM
            if is_dream
            else PersonAppearanceContext.REALITY
        )
    try:
        reference_resolution = PersonReferenceResolution(
            str(raw.get("reference_resolution") or "").strip()
        )
    except ValueError:
        reference_resolution = PersonReferenceResolution.UNRESOLVED
    normalized_source = (
        remove_role_suffix(mention_text)
        if raw_role_text or raw.get("mention_type") != PersonMentionType.SPECIFIC_PERSON.value
        else mention_text
    )
    normalized = normalize_person_name(normalized_source)
    if (
        mention_type == PersonMentionType.ROLE
        and PersonRoleLabel.MOTHER in labels
        and mention_text in ROLE_ALIASES[PersonRoleLabel.MOTHER]
    ):
        normalized = normalize_person_name(mention_text)
    try:
        confidence = float(raw.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    return PersonMention(
        user_id=user_id,
        event_id=event.id,
        mention_text=mention_text,
        normalized_text=normalized,
        mention_type=mention_type,
        entity_kind=entity_kind,
        appearance_context=appearance_context,
        reference_resolution=reference_resolution,
        local_entity_key=(local_key[:120] if (local_key := _stable_text(raw.get("local_entity_key"))) else None),
        raw_role_text=raw_role_text[:120] or None,
        role_domain=role_domain(raw.get("role_domain")),
        role_label_candidates=labels,
        relationship_hint=relationship_hint,
        identity_clues=[str(item).strip()[:80] for item in raw.get("identity_clues", []) if str(item).strip()][:8]
        if isinstance(raw.get("identity_clues"), list)
        else [],
        evidence_text=evidence,
        context_signature="；".join(item for item in [event.fact.context, event.fact.what] if item)[:500],
        confidence=max(0.0, min(1.0, confidence)),
        resolution_status=(
            PersonMentionResolutionStatus.SUPPRESSED
            if suppression_reason
            else PersonMentionResolutionStatus.UNRESOLVED
        ),
        suppression_reason=suppression_reason,
        source=source,
        is_dream_or_fictional=is_dream,
    )


def mentions_from_event_payload(
    *,
    user_id: str,
    event: EventMemory,
    raw_mentions: Any,
    source: str = "event_extraction",
) -> list[PersonMention]:
    values = raw_mentions if isinstance(raw_mentions, list) else []
    values = _collapse_misclassified_roster(
        values,
        event_evidence_texts=event.event_evidence_texts,
    )
    mentions: list[PersonMention] = []
    seen: set[tuple[str, str]] = set()
    for raw in values:
        mention = mention_from_raw(user_id=user_id, event=event, raw=raw, source=source)
        if not mention:
            continue
        key = (mention.mention_text, mention.mention_type.value)
        if key in seen:
            continue
        seen.add(key)
        mentions.append(mention)
    # ``fact.who`` is only a compatibility fallback for legacy callers that
    # have no persisted/raw person-mention payload at all.  An explicit empty
    # list must remain empty so retries replay exactly the model input.
    has_explicit_payload = isinstance(raw_mentions, list) or event.person_mentions_payload is not None
    if not mentions and not has_explicit_payload:
        fallback_source = (
            "fact_who_fallback"
            if source == "event_extraction"
            else source
        )
        for value in event.fact.who:
            mention = mention_from_raw(
                user_id=user_id,
                event=event,
                raw={"mention_text": value},
                source=fallback_source,
            )
            if mention:
                mentions.append(mention)
    return mentions[:20]


def _collapse_misclassified_roster(
    values: list[Any],
    *,
    event_evidence_texts: list[str] | None = None,
) -> list[Any]:
    """Collapse a model-split pure name roster into one event-local group.

    This deliberately recognizes only the high-confidence failure shape: at
    least four specific-person rows share the same list evidence, and every
    emitted name occurs in that delimited evidence.  Members independently
    narrated elsewhere in the event remain individual identity evidence.
    """

    if len(values) < 4:
        return values
    evidence_groups: dict[str, list[int]] = {}
    payload_names = [
        clean_person_name(
            item.get("mention_text") or item.get("name") or item.get("text")
        )
        for item in values
        if isinstance(item, dict)
        and item.get("mention_type") == PersonMentionType.SPECIFIC_PERSON.value
    ]
    for index, item in enumerate(values):
        if (
            not isinstance(item, dict)
            or item.get("mention_type") != PersonMentionType.SPECIFIC_PERSON.value
        ):
            continue
        evidence = str(item.get("evidence_text") or "").strip()
        if evidence:
            evidence_groups.setdefault(evidence, []).append(index)

    replacements: dict[int, dict[str, Any]] = {}
    collapsed_indexes: set[int] = set()
    for evidence, indexes in evidence_groups.items():
        evidence_names = {
            name for name in payload_names if name and name in evidence
        }
        residual = evidence
        for name in sorted(evidence_names, key=len, reverse=True):
            residual = residual.replace(name, "")
        residual = re.sub(r"[\s、,，;；/:：。！？!?（）()]", "", residual)
        if len(indexes) < 4 or (
            ROSTER_EVIDENCE_PATTERN.search(evidence) is None
            and PURE_NAME_ENUMERATION_PATTERN.fullmatch(residual) is None
        ):
            continue
        names = [
            clean_person_name(
                values[index].get("mention_text")
                or values[index].get("name")
                or values[index].get("text")
            )
            for index in indexes
        ]
        if (
            any(not name for name in names)
            or len(set(names)) != len(names)
            or not re.search(r"[、,，;；/]", evidence)
            or not all(name in evidence for name in names)
        ):
            continue
        raw_independently_narrated_names = {
            name
            for index, item in enumerate(values)
            if index not in indexes
            and isinstance(item, dict)
            and item.get("mention_type") == PersonMentionType.SPECIFIC_PERSON.value
            and (name := clean_person_name(
                item.get("mention_text") or item.get("name") or item.get("text")
            ))
            in evidence_names
            and (
                independent_evidence := str(item.get("evidence_text") or "").strip()
            )
            != evidence
            and {
                candidate_name
                for candidate_name in evidence_names
                if candidate_name in independent_evidence
            }
            == {name}
        }
        event_independent_evidence = _independent_event_evidence_by_name(
            evidence,
            evidence_names,
            event_evidence_texts or [],
        )
        independently_narrated_names = (
            raw_independently_narrated_names | set(event_independent_evidence)
        )
        if independently_narrated_names:
            for index, name in zip(indexes, names):
                if (
                    name in event_independent_evidence
                    and name not in raw_independently_narrated_names
                ):
                    replacements[index] = {
                        **values[index],
                        "evidence_text": event_independent_evidence[name],
                    }
            collapsed_indexes.update(indexes)
            continue
        first_index = indexes[0]
        appearance_contexts = {
            str(values[index].get("appearance_context") or "").strip()
            for index in indexes
            if str(values[index].get("appearance_context") or "").strip()
            in {item.value for item in PersonAppearanceContext}
        }
        replacements[first_index] = {
            "mention_text": "、".join(names),
            "mention_type": PersonMentionType.GROUP.value,
            "entity_kind": PersonEntityKind.UNKNOWN.value,
            "appearance_context": (
                next(iter(appearance_contexts))
                if len(appearance_contexts) == 1
                else PersonAppearanceContext.UNKNOWN.value
            ),
            "reference_resolution": PersonReferenceResolution.EXPLICIT.value,
            "evidence_text": evidence,
            "confidence": min(
                [
                    float(values[index].get("confidence") or 0.0)
                    for index in indexes
                    if isinstance(values[index].get("confidence"), (int, float))
                ]
                or [0.0]
            ),
        }
        collapsed_indexes.update(indexes)

    if not collapsed_indexes:
        return values
    return [
        replacements[index]
        if index in replacements
        else item
        for index, item in enumerate(values)
        if index not in collapsed_indexes or index in replacements
    ]


def _independent_event_evidence_by_name(
    roster_evidence: str,
    roster_names: set[str],
    event_evidence_texts: list[str],
) -> dict[str, str]:
    """Find roster members narrated elsewhere in this event's source evidence."""

    independent: dict[str, str] = {}
    for event_evidence in event_evidence_texts:
        remaining = str(event_evidence or "").replace(roster_evidence, " ")
        for clause in re.split(r"[。！？!?\n]+", remaining):
            normalized_clause = clause.strip(" ，,；;：:")
            if not normalized_clause:
                continue
            names_in_clause = {
                name for name in roster_names if name in normalized_clause
            }
            if len(names_in_clause) == 1:
                name = next(iter(names_in_clause))
                independent.setdefault(name, normalized_clause[:500])
    return independent


def safe_local_coreference_groups(
    mentions: list[PersonMention],
) -> dict[str, list[PersonMention]]:
    """Return locally safe same-entity groups keyed by their named target ID.

    ``local_entity_key`` is model evidence, not an identity decision.  A group
    is usable only when it has one concrete target.  Pronouns are accepted
    only in the deliberately narrow single-target/single-pronoun case agreed
    for this first contract slice.
    """

    named_targets = [item for item in mentions if is_identity_candidate_eligible(item)]
    pronouns = [item for item in mentions if item.mention_type == PersonMentionType.PRONOUN]
    grouped: dict[str, list[PersonMention]] = {}
    for mention in mentions:
        if not mention.local_entity_key:
            continue
        grouped.setdefault(mention.local_entity_key, []).append(mention)

    safe: dict[str, list[PersonMention]] = {}
    for group in grouped.values():
        targets = [item for item in group if is_identity_candidate_eligible(item)]
        if len(group) < 2 or len(targets) != 1 or len(named_targets) != 1:
            continue
        if any(
            item.mention_type
            not in {
                PersonMentionType.SPECIFIC_PERSON,
                PersonMentionType.UNCERTAIN,
                PersonMentionType.ROLE,
                PersonMentionType.PRONOUN,
            }
            for item in group
        ):
            continue
        group_pronouns = [
            item for item in group if item.mention_type == PersonMentionType.PRONOUN
        ]
        if group_pronouns and (
            len(group_pronouns) != 1
            or len(pronouns) != 1
            or len(named_targets) != 1
            or group_pronouns[0].reference_resolution
            != PersonReferenceResolution.INFERRED
        ):
            continue
        target = targets[0]
        conflicting_kinds = {
            item.entity_kind
            for item in group
            if item.entity_kind != PersonEntityKind.UNKNOWN
        }
        if len(conflicting_kinds) > 1:
            continue
        safe[target.id] = group
    return safe


def exact_person_matches(mention: PersonMention, people: list[PersonMemory]) -> list[PersonMemory]:
    if mention.mention_type != PersonMentionType.SPECIFIC_PERSON or not mention.normalized_text:
        return []
    matches: list[PersonMemory] = []
    for person in people:
        if person.entity_kind != mention.entity_kind:
            continue
        names = [
            person.canonical_name,
            *[
                item.value
                for item in person.identity_names
                if item.deterministic_match_allowed
            ],
        ]
        normalized_names = {normalize_person_name(remove_role_suffix(name)) for name in names if name}
        if mention.normalized_text in normalized_names:
            matches.append(person)
    return matches


def direct_person_matches(mention: PersonMention, people: list[PersonMemory]) -> list[PersonMemory]:
    """Match the raw canonical/alias text without stripping role words."""

    if mention.mention_type != PersonMentionType.SPECIFIC_PERSON or not mention.mention_text:
        return []
    raw_name = normalize_person_name(mention.mention_text)
    matches: list[PersonMemory] = []
    for person in people:
        if person.entity_kind != mention.entity_kind:
            continue
        names = [
            person.canonical_name,
            *[
                item.value
                for item in person.identity_names
                if item.deterministic_match_allowed
            ],
        ]
        normalized_names = {normalize_person_name(name) for name in names if name}
        if raw_name in normalized_names:
            matches.append(person)
    return matches


def derived_person_matches(
    mention: PersonMention,
    people: list[PersonMemory],
) -> list[tuple[PersonMemory, list[str]]]:
    """Suggest explainable name variants without auto-linking identities."""

    if not is_identity_candidate_eligible(mention) or not mention.normalized_text:
        return []
    matched: list[tuple[PersonMemory, list[str]]] = []
    for person in people:
        if (
            mention.entity_kind != PersonEntityKind.UNKNOWN
            and person.entity_kind != mention.entity_kind
        ):
            continue
        names = [
            person.canonical_name,
            *[
                item.value
                for item in person.identity_names
                if item.deterministic_match_allowed
            ],
        ]
        reasons: list[str] = []
        for name in names:
            for candidate, reason in _derived_alias_forms(name).items():
                if mention.normalized_text == candidate and reason not in reasons:
                    reasons.append(reason)
        if reasons:
            matched.append((person, reasons))
    return matched


def derived_mention_matches(
    mention: PersonMention,
    mentions: list[PersonMention],
    *,
    short_nickname_event_ids: set[str] | None = None,
) -> list[tuple[PersonMention, list[str]]]:
    """Find review-only alias evidence before either mention has a person card."""

    if not is_identity_candidate_eligible(mention) or not mention.normalized_text:
        return []
    short_nickname_event_ids = short_nickname_event_ids or set()
    matched: list[tuple[PersonMention, list[str]]] = []
    for other in mentions:
        if (
            other.id == mention.id
            or not is_identity_candidate_eligible(other)
            or not other.normalized_text
            or other.normalized_text == mention.normalized_text
        ):
            continue
        if (
            mention.entity_kind != PersonEntityKind.UNKNOWN
            and other.entity_kind != PersonEntityKind.UNKNOWN
            and mention.entity_kind != other.entity_kind
        ):
            continue
        reasons: list[str] = []
        for candidate, reason in _derived_alias_forms(other.mention_text).items():
            if mention.normalized_text == candidate and reason not in reasons:
                reasons.append(reason)
        for candidate, reason in _derived_alias_forms(mention.mention_text).items():
            if other.normalized_text == candidate and reason not in reasons:
                reasons.append(reason)
        if other.event_id in short_nickname_event_ids:
            pair = sorted(
                [
                    re.sub(r"\s+", "", clean_person_name(mention.mention_text)),
                    re.sub(r"\s+", "", clean_person_name(other.mention_text)),
                ],
                key=len,
            )
            if (
                len(pair[0]) == 1
                and len(pair[1]) == 2
                and re.fullmatch(r"[\u4e00-\u9fff]{2}", pair[1])
                and pair[1][-1] == pair[0]
                and "同一来源内的双字姓名末字昵称" not in reasons
            ):
                reasons.append("同一来源内的双字姓名末字昵称")
        if reasons:
            matched.append((other, reasons))
    return matched


def _derived_alias_forms(value: Any) -> dict[str, str]:
    name = re.sub(r"\s+", "", clean_person_name(value))
    if not re.fullmatch(r"[\u4e00-\u9fff]{2,6}", name):
        return {}
    forms: dict[str, str] = {}
    initials = "".join(lazy_pinyin(name, style=Style.FIRST_LETTER)).lower()
    if len(initials) >= 2:
        forms[normalize_person_name(initials)] = "拼音首字母"

    cores = {name}
    if len(name) >= 3:
        last_two = name[-2:]
        cores.add(last_two)
        forms[normalize_person_name(last_two)] = "姓名后两个字"
    reduplicated = name[-1] * 2
    cores.add(reduplicated)
    forms[normalize_person_name(reduplicated)] = "末字叠称"

    for core in cores:
        for suffix in ("姐", "姐姐", "哥"):
            forms[normalize_person_name(f"{core}{suffix}")] = f"称呼后缀“{suffix}”"
    role_only_forms = {normalize_person_name(value) for value in ROLE_TEXTS}
    return {
        candidate: reason
        for candidate, reason in forms.items()
        if candidate
        and candidate not in role_only_forms
        and candidate not in EXCLUDED_PERSON_REFERENCES
    }


def role_label_values() -> dict[str, list[str]]:
    return {domain.value: [label.value for label in labels] for domain, labels in ROLE_DOMAIN_LABELS.items()}
