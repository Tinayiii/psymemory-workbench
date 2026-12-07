"""PEOPLE01 data-contract normalization for person memories.

The module is intentionally independent from HTTP workflows.  It provides a
single compatibility boundary for old JSON rows and the structured person
contract used by later identity and card commands.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Iterable
from uuid import UUID, uuid5

from .enums import (
    EmotionalTone,
    IdentityNameSource,
    IdentityNameTrust,
    PersonCardState,
    PersonRoleLabel,
    PersonUnderstandingLifecycleState,
    PersonUnderstandingReviewState,
    RelationshipType,
)
from .models import PersonMemory


PEOPLE01_MIGRATION_VERSION = 1
PEOPLE01_SCHEMA_VERSION = "people01-v1"
_PEOPLE01_ID_NAMESPACE = UUID("8e1b9b9b-1070-4a48-8f0d-5f9c9fba01d0")


_RELATIONSHIP_ROLE_MAP = {
    RelationshipType.THERAPIST.value: PersonRoleLabel.THERAPIST.value,
    RelationshipType.FRIEND.value: PersonRoleLabel.FRIEND.value,
    RelationshipType.PARTNER.value: PersonRoleLabel.COMMITTED_PARTNER.value,
    RelationshipType.ONLINE_FRIEND.value: PersonRoleLabel.ONLINE_FRIEND.value,
    RelationshipType.PET.value: PersonRoleLabel.PET.value,
    RelationshipType.FICTIONAL_CHARACTER.value: PersonRoleLabel.FICTIONAL_CHARACTER.value,
    RelationshipType.MENTOR.value: PersonRoleLabel.MENTOR.value,
    RelationshipType.COLLEAGUE.value: PersonRoleLabel.COLLEAGUE.value,
    RelationshipType.IMPORTANT_UNDEFINED.value: PersonRoleLabel.IMPORTANT_PERSON_UNDEFINED.value,
}


def stable_people01_id(
    person_id: str,
    field_kind: str,
    normalized_value: str,
    *,
    discriminator: str = "",
) -> str:
    """Return a deterministic UUID for one migrated structured item."""

    seed = "|".join(
        (
            str(PEOPLE01_MIGRATION_VERSION),
            str(person_id).strip(),
            str(field_kind).strip(),
            _normalize_text(normalized_value),
            _normalize_text(discriminator),
        )
    )
    return str(uuid5(_PEOPLE01_ID_NAMESPACE, seed))


def normalize_person_memory_payload(
    payload: dict[str, Any],
    *,
    legacy: bool | None = None,
) -> tuple[dict[str, Any], bool]:
    """Normalize one persisted PersonMemory JSON object.

    ``legacy`` is inferred from a missing ``card_state``.  Callers that are
    reading an old row can therefore expose ``legacy_unknown`` immediately;
    migration callers persist the same normalized shape.  The function never
    changes business timestamps or any field outside the person aggregate.
    """

    if not isinstance(payload, dict):
        raise TypeError("人物记忆 JSON 必须是对象")
    data = deepcopy(payload)
    person_id = str(data.get("id") or "").strip()
    if not person_id:
        raise ValueError("人物记忆缺少稳定 id")
    legacy_mode = ("card_state" not in data) if legacy is None else bool(legacy)

    changed = False

    def put(key: str, value: Any) -> None:
        nonlocal changed
        if data.get(key) != value:
            data[key] = value
            changed = True

    raw_card_state = data.get("card_state")
    if raw_card_state is None:
        card_state = (
            PersonCardState.LEGACY_UNKNOWN
            if legacy_mode
            else PersonCardState.ABSENT
        ).value
    else:
        try:
            card_state = PersonCardState(str(raw_card_state)).value
        except ValueError as exc:
            raise ValueError(f"人物资料卡状态不受支持: {raw_card_state}") from exc
    put("card_state", card_state)

    card_revision = data.get("card_revision")
    if type(card_revision) is not int or card_revision < 0:
        card_revision = 1 if card_state == PersonCardState.PRESENT.value else 0
    put("card_revision", card_revision)
    if "card_saved_at" not in data:
        put("card_saved_at", None)
    if "card_revision_history" not in data:
        put("card_revision_history", [])

    put("relationship_type", _optional_enum_value(data.get("relationship_type")))
    put("custom_tags", _unique_texts(data.get("custom_tags")))

    identity_names = _normalize_identity_names(data, legacy_mode)
    put("identity_names", identity_names)

    role_tags = _normalize_role_tags(data, legacy_mode)
    put("role_tags", role_tags)
    put("role_assignments", role_tags)
    if legacy_mode and role_tags:
        # The old relationship-to-role mapping is retained as historical data,
        # but it cannot masquerade as a user-selected primary role.
        put("primary_role_label", None)

    tone_items = _normalize_understanding_items(
        data.get("emotional_tone_items"),
        fallback=data.get("emotional_tones"),
        person_id=person_id,
        field_kind="emotional_tone",
        legacy=legacy_mode,
    )
    domain_items = _normalize_understanding_items(
        data.get("influence_domain_items"),
        fallback=data.get("influence_domains"),
        person_id=person_id,
        field_kind="influence_domain",
        legacy=legacy_mode,
    )
    put("emotional_tone_items", tone_items)
    put("influence_domain_items", domain_items)
    put("emotional_tones", _legacy_tones(tone_items))
    put("influence_domains", _unique_texts(item.get("value") for item in domain_items))

    profile_effect_items = _normalize_profile_effects(
        data.get("profile_effect_items"),
        fallback=data.get("profile_effects"),
        person_id=person_id,
        legacy=legacy_mode,
    )
    put("profile_effect_items", profile_effect_items)
    put("profile_effects", profile_effect_items)

    return data, changed


def ai_eligible_person_understanding(person: PersonMemory) -> dict[str, list[Any]]:
    """Project only confirmed and active understanding items for later AI use."""

    return person.ai_eligible_understanding


def _normalize_identity_names(
    data: dict[str, Any],
    legacy: bool,
) -> list[dict[str, Any]]:
    raw_names = data.get("identity_names")
    names: list[dict[str, Any]] = []
    if isinstance(raw_names, list):
        for raw in raw_names:
            normalized = _identity_name_from_raw(raw, data, legacy)
            if normalized is not None:
                names.append(normalized)

    if raw_names is None or raw_names == []:
        canonical = _clean_text(data.get("canonical_name"))
        if canonical:
            names.append(
                {
                    "value": canonical,
                    "source": (
                        IdentityNameSource.LEGACY_CANONICAL.value
                        if legacy
                        else IdentityNameSource.CANONICAL.value
                    ),
                    "trust": (
                        IdentityNameTrust.LEGACY_UNKNOWN.value
                        if legacy
                        else IdentityNameTrust.CONFIRMED.value
                    ),
                    "mention_ids": [],
                }
            )
        aliases = data.get("aliases")
        if isinstance(aliases, list):
            for alias in aliases:
                value = _clean_text(alias)
                if not value:
                    continue
                names.append(
                    {
                        "value": value,
                        "source": (
                            IdentityNameSource.LEGACY_ALIAS.value
                            if legacy
                            else IdentityNameSource.CONFIRMED_ALIAS.value
                        ),
                        "trust": (
                            IdentityNameTrust.LEGACY_UNKNOWN.value
                            if legacy
                            else IdentityNameTrust.CONFIRMED.value
                        ),
                        "mention_ids": [],
                    }
                )

    deduped: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in names:
        key = (_normalize_text(item["value"]), str(item["source"]))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


def _identity_name_from_raw(
    raw: Any,
    data: dict[str, Any],
    legacy: bool,
) -> dict[str, Any] | None:
    if isinstance(raw, str):
        value = _clean_text(raw)
        if not value:
            return None
        source = (
            IdentityNameSource.LEGACY_ALIAS.value
            if legacy
            else IdentityNameSource.CONFIRMED_ALIAS.value
        )
        return {
            "value": value,
            "source": source,
            "trust": (
                IdentityNameTrust.LEGACY_UNKNOWN.value
                if legacy
                else IdentityNameTrust.CONFIRMED.value
            ),
            "mention_ids": [],
        }
    if not isinstance(raw, dict):
        return None
    value = _clean_text(raw.get("value"))
    if not value:
        return None
    raw_source = str(raw.get("source") or "").strip()
    try:
        source = IdentityNameSource(raw_source)
    except ValueError:
        source = (
            IdentityNameSource.LEGACY_CANONICAL
            if legacy and value == _clean_text(data.get("canonical_name"))
            else IdentityNameSource.LEGACY_ALIAS
            if legacy
            else IdentityNameSource.EVENT_MENTION
        )
    raw_trust = str(raw.get("trust") or "").strip()
    try:
        trust = IdentityNameTrust(raw_trust)
    except ValueError:
        trust = (
            IdentityNameTrust.LEGACY_UNKNOWN
            if legacy or source
            in {
                IdentityNameSource.LEGACY_ALIAS,
                IdentityNameSource.LEGACY_CANONICAL,
            }
            else IdentityNameTrust.DERIVED
        )
    if source in {
        IdentityNameSource.LEGACY_ALIAS,
        IdentityNameSource.LEGACY_CANONICAL,
    }:
        trust = IdentityNameTrust.LEGACY_UNKNOWN
    mention_ids = _unique_texts(raw.get("mention_ids"))
    return {
        "value": value,
        "source": source.value,
        "trust": trust.value,
        "mention_ids": mention_ids,
    }


def _normalize_role_tags(data: dict[str, Any], legacy: bool) -> list[dict[str, Any]]:
    raw_roles = data.get("role_tags")
    if not isinstance(raw_roles, list) or not raw_roles:
        raw_roles = data.get("role_assignments")
    roles: list[dict[str, Any]] = []
    if isinstance(raw_roles, list):
        for raw in raw_roles:
            if isinstance(raw, str):
                role_label = _clean_text(raw)
                if not role_label:
                    continue
                raw = {"role_label": role_label}
            if not isinstance(raw, dict):
                continue
            role_label = _clean_text(raw.get("role_label"))
            if not role_label:
                continue
            raw_source = str(raw.get("source") or "").strip()
            role_source = raw_source if raw_source in {
                "explicit_user",
                "confirmed_inference",
                "migrated",
            } else ("migrated" if legacy else "confirmed_inference")
            if legacy and role_source != "explicit_user":
                role_source = "migrated"
            role = {
                "role_label": role_label,
                "role_status": str(raw.get("role_status") or "unknown"),
                "valid_from": raw.get("valid_from"),
                "valid_to": raw.get("valid_to"),
                "source": role_source,
                "custom_label": _optional_text(raw.get("custom_label")),
            }
            roles.append(role)

    relationship = _optional_enum_value(data.get("relationship_type"))
    if legacy and not roles and relationship in _RELATIONSHIP_ROLE_MAP:
        roles.append(
            {
                "role_label": _RELATIONSHIP_ROLE_MAP[relationship],
                "role_status": "historical" if legacy else "unknown",
                "valid_from": None,
                "valid_to": None,
                "source": "migrated" if legacy else "confirmed_inference",
                "custom_label": _optional_text(data.get("custom_role_label")),
            }
        )
    elif legacy and not roles and _optional_text(data.get("custom_role_label")):
        roles.append(
            {
                "role_label": PersonRoleLabel.OTHER_CUSTOM.value,
                "role_status": "historical" if legacy else "unknown",
                "valid_from": None,
                "valid_to": None,
                "source": "migrated" if legacy else "confirmed_inference",
                "custom_label": _optional_text(data.get("custom_role_label")),
            }
        )
    return roles


def _normalize_understanding_items(
    raw_items: Any,
    *,
    fallback: Any,
    person_id: str,
    field_kind: str,
    legacy: bool,
) -> list[dict[str, Any]]:
    values = raw_items if isinstance(raw_items, list) and raw_items else fallback
    if not isinstance(values, list):
        values = []
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in values:
        if isinstance(raw, dict):
            value = _clean_text(raw.get("value"))
        else:
            value = _clean_text(raw)
        if not value:
            continue
        normalized_value = _normalize_text(value)
        if normalized_value in seen:
            continue
        seen.add(normalized_value)
        source_id = stable_people01_id(person_id, field_kind, normalized_value)
        review_state = str(raw.get("review_state") or "") if isinstance(raw, dict) else ""
        lifecycle_state = str(raw.get("lifecycle_state") or "") if isinstance(raw, dict) else ""
        try:
            review = PersonUnderstandingReviewState(review_state)
        except ValueError:
            review = (
                PersonUnderstandingReviewState.LEGACY_UNKNOWN
                if legacy
                else PersonUnderstandingReviewState.PENDING
            )
        try:
            lifecycle = PersonUnderstandingLifecycleState(lifecycle_state)
        except ValueError:
            lifecycle = PersonUnderstandingLifecycleState.ACTIVE
        if legacy and (not isinstance(raw, dict) or not review_state):
            review = PersonUnderstandingReviewState.LEGACY_UNKNOWN
        result.append(
            {
                "id": str(raw.get("id") or source_id) if isinstance(raw, dict) else source_id,
                "value": value,
                "review_state": review.value,
                "lifecycle_state": lifecycle.value,
                "provenance": (
                    str(raw.get("provenance") or "legacy_projection")
                    if isinstance(raw, dict)
                    else "legacy_projection"
                    if legacy
                    else "system"
                ),
                "revision": _positive_int(raw.get("revision"), 1) if isinstance(raw, dict) else 1,
                "evidence_event_ids": _unique_texts(raw.get("evidence_event_ids"))
                if isinstance(raw, dict)
                else [],
                "source_memory_ids": _unique_texts(raw.get("source_memory_ids"))
                if isinstance(raw, dict)
                else [],
            }
        )
    return result


def _normalize_profile_effects(
    raw_items: Any,
    *,
    fallback: Any,
    person_id: str,
    legacy: bool,
) -> list[dict[str, Any]]:
    values = raw_items if isinstance(raw_items, list) and raw_items else fallback
    if not isinstance(values, list):
        values = []
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in values:
        if not isinstance(raw, dict):
            continue
        claim_id = _clean_text(raw.get("claim_id"))
        effect = _clean_text(raw.get("effect"))
        note = _clean_text(raw.get("note"))
        section = _clean_text(raw.get("section"))
        if not effect or not note or not section:
            continue
        normalized_content = "|".join(
            _normalize_text(value) for value in (section, effect, note)
        )
        stable_value = claim_id or normalized_content
        fingerprint = (
            f"claim:{_normalize_text(claim_id)}"
            if claim_id
            else f"content:{normalized_content}"
        )
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        normalized_claim_id = claim_id or stable_people01_id(
            person_id,
            "profile_effect_claim",
            normalized_content,
        )
        raw_review = str(raw.get("review_state") or "")
        try:
            review = PersonUnderstandingReviewState(raw_review)
        except ValueError:
            review = (
                PersonUnderstandingReviewState.LEGACY_UNKNOWN
                if legacy
                else PersonUnderstandingReviewState.PENDING
            )
        if legacy and not raw_review:
            review = PersonUnderstandingReviewState.LEGACY_UNKNOWN
        raw_lifecycle = str(raw.get("lifecycle_state") or "")
        try:
            lifecycle = PersonUnderstandingLifecycleState(raw_lifecycle)
        except ValueError:
            lifecycle = PersonUnderstandingLifecycleState.ACTIVE
        raw_provenance = raw.get("provenance")
        provenance = (
            str(raw_provenance or "legacy_profile_effect")
            if legacy
            else str(raw_provenance or "system")
        )
        result.append(
            {
                "id": str(
                    raw.get("id")
                    or stable_people01_id(
                        person_id,
                        "profile_effect",
                        stable_value,
                    )
                ),
                "claim_id": normalized_claim_id,
                "section": section,
                "effect": effect,
                "note": note,
                "evidence_event_ids": _unique_texts(raw.get("evidence_event_ids")),
                "review_state": review.value,
                "lifecycle_state": lifecycle.value,
                "provenance": provenance,
                "revision": _positive_int(raw.get("revision"), 1),
            }
        )
    return result


def _legacy_tones(items: Iterable[dict[str, Any]]) -> list[str]:
    result: list[str] = []
    valid = {item.value for item in EmotionalTone}
    for item in items:
        value = _clean_text(item.get("value"))
        if value in valid and value not in result:
            result.append(value)
    return result


def _optional_enum_value(value: Any) -> str | None:
    if value is None or not str(value).strip():
        return None
    return str(getattr(value, "value", value)).strip()


def _clean_text(value: Any) -> str:
    return str(getattr(value, "value", value) or "").strip()


def _optional_text(value: Any) -> str | None:
    text = _clean_text(value)
    return text or None


def _normalize_text(value: Any) -> str:
    return " ".join(_clean_text(value).lower().split())


def _unique_texts(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple, set)):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = _clean_text(item)
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def _positive_int(value: Any, fallback: int) -> int:
    return value if type(value) is int and value >= 1 else fallback
