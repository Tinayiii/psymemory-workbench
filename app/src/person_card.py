"""Explicit person-card commands and the v1 compatibility adapter."""

from __future__ import annotations

from typing import TYPE_CHECKING, AbstractSet, Any

from .application_contracts import ApiValidationError, serialize_node
from .domain_commands import command_fingerprint, entity_revision
from .enums import PersonRoleLabel, RelationshipType
from .models import PersonMemory, PersonProfileEffect, PersonUnderstandingItem

if TYPE_CHECKING:
    from .local_database import SQLiteMemoryStore


CARD_FIELDS = (
    "canonical_name",
    "aliases",
    "relationship_type",
    "role_tags",
    "custom_tags",
    "closeness",
    "impact_notes",
)
CARD_UNDERSTANDING_FIELDS = ("emotional_tones", "influence_domains", "profile_effects")
_V1_LEGACY_FIELDS = {"emotional_tones", "influence_domains"}
_V1_REQUIRED_CARD_FIELDS = {
    "canonical_name",
    "aliases",
    "relationship_type",
    "closeness",
    "impact_notes",
}
_TRANSPORT_FIELDS = {
    "user_id",
    "store_id",
    "command_id",
    "idempotency_key",
    "expected_card_revision",
    "expected_person_revision",
    "expected_entity_revision",
    "expected_revision",
    "actor",
    "source",
    "evidence",
}
_LIFECYCLE_FIELDS = {
    "status",
    "surviving_person_id",
    "archive_reason",
    "archived_at",
    "ignored",
    "merged_into_person_id",
    "target_person_id",
    "merge_target_id",
}


def save_person_card(
    repository: SQLiteMemoryStore,
    person_id: str,
    payload: dict[str, Any],
    *,
    store_id: str | None = None,
) -> dict[str, Any]:
    """Execute the complete explicit card-save contract."""

    user_id = _required_text(payload, "user_id", 100)
    command_id = _command_id(payload, required=True)
    expected_revision = _expected_revision(payload, required=True)
    expected_person_revision = _optional_person_revision(payload)
    normalized = _normalize_card_payload(payload)
    return _execute_card_command(
        repository,
        person_id=person_id,
        user_id=user_id,
        store_id=store_id or str(payload.get("store_id") or repository.store_version_id),
        command_id=command_id,
        expected_card_revision=expected_revision,
        expected_person_revision=expected_person_revision,
        normalized=normalized,
        actor=_bounded_optional_text(payload.get("actor"), 120) or "user",
        source=_bounded_optional_text(payload.get("source"), 120) or "person_card",
        evidence=_text_list(payload.get("evidence"), maximum=100, item_maximum=160),
        command_type="person_card.save",
    )


def update_person_v1(
    repository: SQLiteMemoryStore,
    person_id: str,
    payload: dict[str, Any],
    *,
    store_id: str | None = None,
) -> dict[str, Any]:
    """Adapt the old partial update route to the same card command."""

    user_id = _required_text(payload, "user_id", 100)
    person = repository.get_memory(person_id)
    if not isinstance(person, PersonMemory) or person.user_id != user_id:
        from .domain_commands import DomainNotFoundError

        raise DomainNotFoundError("人物不存在")

    unexpected = sorted(
        set(payload) - set(CARD_FIELDS) - _V1_LEGACY_FIELDS - _TRANSPORT_FIELDS
    )
    if unexpected:
        field = unexpected[0]
        if field in _LIFECYCLE_FIELDS or any(item in _LIFECYCLE_FIELDS for item in unexpected):
            raise ApiValidationError(
                "人物生命周期必须通过合并、忽略或身份纠错命令处理",
                field=field,
                code="lifecycle_fields_not_editable",
            )
        raise ApiValidationError(
            f"人物卡普通编辑不支持字段：{field}",
            field=field,
            code="unsupported_field",
        )

    missing_v1_fields = sorted(_V1_REQUIRED_CARD_FIELDS - set(payload))
    if missing_v1_fields:
        raise ApiValidationError(
            "v1 人物更新需要提交完整的旧版资料卡字段",
            field=missing_v1_fields[0],
            code="required",
        )

    existing = person_card_snapshot(person)
    raw_card = {
        field: payload[field] if field in payload else existing[field]
        for field in CARD_FIELDS
    }
    normalized = _normalize_card_payload(
        raw_card,
        preserve_role_sources="role_tags" not in payload,
        existing=person,
    )
    requested_revision = _expected_revision(payload, required=False)
    expected_revision = requested_revision
    if expected_revision is None:
        expected_revision = person.card_revision
    requested_person_revision = _optional_person_revision(
        payload,
        allow_legacy_expected_revision=False,
    )
    expected_person_revision = requested_person_revision or entity_revision(person)
    command_id = _command_id(payload, required=False)
    if command_id is None:
        fingerprint = command_fingerprint(
            {
                "person_id": person_id,
                "card": normalized,
                "expected_card_revision": expected_revision,
            }
        )
        command_id = f"person-card-v1:{person_id}:{fingerprint[:24]}"
    return _execute_card_command(
        repository,
        person_id=person_id,
        user_id=user_id,
        store_id=store_id or str(payload.get("store_id") or repository.store_version_id),
        command_id=command_id,
        expected_card_revision=expected_revision,
        expected_person_revision=expected_person_revision,
        include_expected_person_revision=requested_person_revision is not None,
        include_expected_card_revision=(
            requested_revision is not None or command_id.startswith("person-card-v1:")
        ),
        normalized=normalized,
        actor=_bounded_optional_text(payload.get("actor"), 120) or "user",
        source=_bounded_optional_text(payload.get("source"), 120) or "v1_update_person",
        evidence=_text_list(payload.get("evidence"), maximum=100, item_maximum=160),
        command_type="person_card.save.v1",
    )


def _execute_card_command(
    repository: SQLiteMemoryStore,
    *,
    person_id: str,
    user_id: str,
    store_id: str,
    command_id: str,
    expected_card_revision: int,
    expected_person_revision: str | None,
    include_expected_card_revision: bool = True,
    include_expected_person_revision: bool = True,
    normalized: dict[str, Any],
    actor: str,
    source: str,
    evidence: list[str],
    command_type: str,
) -> dict[str, Any]:
    command_payload = {
        "person_id": person_id,
        "card": normalized,
        "expected_card_revision": (
            expected_card_revision if include_expected_card_revision else None
        ),
        "expected_person_revision": (
            expected_person_revision if include_expected_person_revision else None
        ),
        "actor": actor,
        "source": source,
        "evidence": evidence,
    }
    result, receipt, replayed = repository.apply_person_card_command_transaction(
        user_id=user_id,
        person_id=person_id,
        store_id=store_id,
        command_id=command_id,
        command_type=command_type,
        payload_fingerprint=command_fingerprint(command_payload),
        expected_card_revision=expected_card_revision,
        expected_person_revision=expected_person_revision,
        card_payload=normalized,
        actor=actor,
        source=source,
        evidence=evidence,
    )
    person = PersonMemory.model_validate(result["person"])
    return {
        **result,
        "person": serialize_node(person),
        "receipt": receipt.as_dict(),
        "replayed": replayed,
    }


def _normalize_card_payload(
    payload: dict[str, Any],
    *,
    preserve_role_sources: bool = False,
    existing: PersonMemory | None = None,
) -> dict[str, Any]:
    missing = [field for field in CARD_FIELDS if field not in payload]
    if missing:
        raise ApiValidationError(
            "人物资料卡必须一次提交完整字段",
            field=missing[0],
            code="required",
        )
    canonical_name = _required_text(payload, "canonical_name", 120)
    aliases = _text_list(payload.get("aliases"), maximum=40, item_maximum=120)
    aliases = [item for item in aliases if item != canonical_name]
    relationship = payload.get("relationship_type")
    if relationship in (None, ""):
        relationship_value = None
    else:
        try:
            relationship_value = RelationshipType(str(relationship).strip()).value
        except ValueError as exc:
            raise ApiValidationError(
                f"不支持的关系类型：{relationship}",
                field="relationship_type",
                code="invalid_value",
            ) from exc
    role_tags = _normalize_roles(
        payload.get("role_tags"),
        preserve_sources=preserve_role_sources,
        existing=existing,
    )
    custom_tags = _text_list(payload.get("custom_tags"), maximum=40, item_maximum=80)
    closeness = payload.get("closeness")
    if closeness in (None, ""):
        closeness_value = None
    elif isinstance(closeness, bool) or not isinstance(closeness, int) or not 1 <= closeness <= 5:
        raise ApiValidationError(
            "亲密度必须为空或 1 到 5",
            field="closeness",
            code="invalid_value",
        )
    else:
        closeness_value = closeness
    impact_notes = _bounded_optional_text(payload.get("impact_notes"), 1200)
    normalized = {
        "canonical_name": canonical_name,
        "aliases": aliases,
        "relationship_type": relationship_value,
        "role_tags": role_tags,
        "custom_tags": custom_tags,
        "closeness": closeness_value,
        "impact_notes": impact_notes,
    }
    if "emotional_tones" in payload:
        normalized["emotional_tones"] = _text_list(payload["emotional_tones"], maximum=30, item_maximum=500)
    if "influence_domains" in payload:
        normalized["influence_domains"] = _text_list(payload["influence_domains"], maximum=30, item_maximum=500)
    if "profile_effects" in payload:
        effects = payload["profile_effects"]
        if not isinstance(effects, list) or len(effects) > 30:
            raise ApiValidationError("自我理解影响须为最多 30 条的列表", field="profile_effects", code="invalid_value")
        normalized_effects = []
        for item in effects:
            if not isinstance(item, dict):
                raise ApiValidationError("自我理解影响格式不正确", field="profile_effects", code="invalid_value")
            from .enums import ProfileSection
            try:
                section = ProfileSection(str(item.get("section") or ""))
            except ValueError as exc:
                raise ApiValidationError("自我理解影响类别不正确", field="profile_effects", code="invalid_value") from exc
            normalized_effects.append({
                "section": section.value,
                "effect": _required_text(item, "effect", 500),
                "note": _required_text(item, "note", 1200),
            })
        normalized["profile_effects"] = normalized_effects
    return normalized


def _normalize_roles(
    value: Any,
    *,
    preserve_sources: bool,
    existing: PersonMemory | None,
) -> list[dict[str, Any]]:
    if value is None:
        value = []
    if not isinstance(value, list):
        raise ApiValidationError("角色标签必须是数组", field="role_tags", code="invalid_value")
    if preserve_sources and existing is not None and not value:
        return [item.model_dump(mode="json") for item in existing.role_tags]
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str | None, str, str | None, str | None]] = set()
    for raw in value:
        if isinstance(raw, str):
            raw = {"role_label": raw}
        if not isinstance(raw, dict):
            raise ApiValidationError("角色标签格式不正确", field="role_tags", code="invalid_value")
        try:
            role_label = PersonRoleLabel(str(raw.get("role_label") or "").strip()).value
        except ValueError as exc:
            raise ApiValidationError(
                f"不支持的角色标签：{raw.get('role_label')}",
                field="role_tags",
                code="invalid_value",
            ) from exc
        role_status = str(raw.get("role_status") or "current").strip()
        if role_status not in {"current", "former", "intermittent", "historical", "unknown"}:
            raise ApiValidationError("角色状态不正确", field="role_tags", code="invalid_value")
        custom_label = _bounded_optional_text(raw.get("custom_label"), 120)
        key = (role_label, custom_label, role_status,
               str(raw.get("valid_from") or "") or None,
               str(raw.get("valid_to") or "") or None)
        if key in seen:
            continue
        seen.add(key)
        result.append(
            {
                "role_label": role_label,
                "role_status": role_status,
                "valid_from": raw.get("valid_from"),
                "valid_to": raw.get("valid_to"),
                "source": (
                    str(raw.get("source") or "confirmed_inference")
                    if preserve_sources
                    else "explicit_user"
                ),
                "custom_label": custom_label,
            }
        )
    return result


def person_card_snapshot(
    person: PersonMemory, *, extras: AbstractSet[str] = frozenset()
) -> dict[str, Any]:
    """Snapshot user-owned card fields while keeping model inferences separate."""
    card = {
        "canonical_name": person.canonical_name,
        "aliases": list(person.aliases),
        "relationship_type": (
            person.relationship_type.value if person.relationship_type else None
        ),
        "role_tags": [item.model_dump(mode="json") for item in person.role_tags],
        "custom_tags": list(person.custom_tags),
        "closeness": person.closeness,
        "impact_notes": person.impact_notes,
    }
    for field, items in (
        ("emotional_tones", person.emotional_tone_items),
        ("influence_domains", person.influence_domain_items),
    ):
        if field in extras:
            card[field] = [
                item.value for item in items
                if item.provenance == "explicit_user" and item.lifecycle_state == "active"
            ]
    if "profile_effects" in extras:
        card["profile_effects"] = [
            {"section": item.section.value, "effect": item.effect, "note": item.note}
            for item in person.profile_effect_items
            if item.provenance == "explicit_user" and item.lifecycle_state == "active"
        ]
    return card


def card_understanding_updates(
    person: PersonMemory, card: dict[str, Any], *, merged_person: PersonMemory | None = None
) -> dict[str, Any]:
    """Replace submitted user values and retain separately reviewed system items."""
    updates: dict[str, Any] = {}
    for field, item_field in (
        ("emotional_tones", "emotional_tone_items"),
        ("influence_domains", "influence_domain_items"),
        ("profile_effects", "profile_effect_items"),
    ):
        if field not in card:
            continue
        current = getattr(person, item_field)
        previous = [*getattr(merged_person, item_field, []), *current]
        retained = [item.model_dump(mode="json") for item in current if item.provenance != "explicit_user"]
        explicit = [item for item in previous if item.provenance == "explicit_user" and item.lifecycle_state == "active"]
        if field == "profile_effects":
            by_effect = {(item.section.value, item.effect, item.note): item for item in explicit}
            for value in card[field]:
                effect = by_effect.get((value["section"], value["effect"], value["note"]))
                if effect is None:
                    effect = PersonProfileEffect(claim_id=f"person-card:{person.id}", **value,
                                                review_state="confirmed", provenance="explicit_user")
                retained.append(effect.model_dump(mode="json"))
        else:
            by_value = {item.value: item for item in explicit}
            for value in card[field]:
                item = by_value.get(value)
                if item is None:
                    item = PersonUnderstandingItem(value=value, review_state="confirmed", provenance="explicit_user")
                retained.append(item.model_dump(mode="json"))
        updates[item_field] = retained
        # sync_people01_projections rebuilds the legacy columns from structured values.
        if current or retained:
            updates[field] = []
    return updates


def normalize_person_card_payload(
    payload: dict[str, Any],
    *,
    preserve_role_sources: bool = False,
    existing: PersonMemory | None = None,
) -> dict[str, Any]:
    """Validate a complete card payload for commands that also update identity state."""

    return _normalize_card_payload(
        payload,
        preserve_role_sources=preserve_role_sources,
        existing=existing,
    )


def _command_id(payload: dict[str, Any], *, required: bool) -> str | None:
    value = _bounded_optional_text(payload.get("command_id"), 160)
    if value:
        return value
    if not required:
        value = _bounded_optional_text(payload.get("idempotency_key"), 160)
        if value:
            return value
    if required:
        raise ApiValidationError("保存资料卡需要 command_id", field="command_id", code="required")
    return None


def _expected_revision(payload: dict[str, Any], *, required: bool) -> int | None:
    value = payload.get("expected_card_revision")
    if value is None and not required:
        value = payload.get("expected_revision")
    if value is None:
        if required:
            raise ApiValidationError(
                "保存资料卡需要 expected_card_revision",
                field="expected_card_revision",
                code="required",
            )
        return None
    if isinstance(value, bool):
        raise ApiValidationError(
            "expected_card_revision 必须是非负整数",
            field="expected_card_revision",
            code="invalid_value",
        )
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ApiValidationError(
            "expected_card_revision 必须是非负整数",
            field="expected_card_revision",
            code="invalid_value",
        ) from exc
    if parsed < 0:
        raise ApiValidationError(
            "expected_card_revision 必须是非负整数",
            field="expected_card_revision",
            code="invalid_value",
        )
    return parsed


def _optional_person_revision(
    payload: dict[str, Any],
    *,
    allow_legacy_expected_revision: bool = True,
) -> str | None:
    value = payload.get("expected_person_revision")
    if value is None:
        value = payload.get("expected_entity_revision")
    if value is None and allow_legacy_expected_revision:
        value = payload.get("expected_revision")
    text = str(value or "").strip()
    return text or None


def _required_text(payload: dict[str, Any], key: str, maximum: int) -> str:
    value = str(payload.get(key) or "").strip()
    if not value:
        raise ApiValidationError(f"{key}不能为空", field=key, code="required")
    if len(value) > maximum:
        raise ApiValidationError(f"{key}不能超过 {maximum} 个字符", field=key, code="max_length")
    return value


def _bounded_optional_text(value: Any, maximum: int) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) > maximum:
        raise ApiValidationError("文本长度超过限制", code="max_length")
    return text


def _text_list(value: Any, *, maximum: int, item_maximum: int) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ApiValidationError("字段必须是数组", code="invalid_value")
    result: list[str] = []
    seen: set[str] = set()
    for raw in value[:maximum]:
        text = str(raw).strip()
        if not text or len(text) > item_maximum or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result
