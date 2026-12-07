"""The only model-facing projection for person context."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from .enums import (
    PersonCardState,
    PersonStatus,
    VerificationStatus,
)
from .models import PersonMemory


_MODEL_ELIGIBLE_VERIFICATION = {
    VerificationStatus.USER_CONFIRMED,
    VerificationStatus.USER_CORRECTED,
}


class PersonContextProjection(BaseModel):
    """Minimal, review-qualified person data allowed into model prompts."""

    id: str
    canonical_name: str | None = None
    aliases: list[str] = Field(default_factory=list)
    names: list[str] = Field(default_factory=list)
    relationship_type: str | None = None
    role_tags: list[dict[str, str | None]] = Field(default_factory=list)
    custom_tags: list[str] = Field(default_factory=list)
    closeness: int | None = None
    impact_notes: str | None = None
    emotional_tones: list[str] = Field(default_factory=list)
    influence_domains: list[str] = Field(default_factory=list)
    profile_effects: list[dict[str, str]] = Field(default_factory=list)

    @classmethod
    def from_person(cls, person: PersonMemory) -> "PersonContextProjection | None":
        if person.status != PersonStatus.ACTIVE:
            return None
        if person.verification_status not in _MODEL_ELIGIBLE_VERIFICATION:
            return None

        names = [
            item.value
            for item in person.identity_names
            if item.deterministic_match_allowed
        ]
        if not names and not person.identity_names and person.card_state != PersonCardState.LEGACY_UNKNOWN:
            names = [
                value
                for value in [person.canonical_name, *person.aliases]
                if value
            ]
        names = list(dict.fromkeys(names))
        if not names:
            return None
        canonical_name = (
            person.canonical_name
            if person.canonical_name in names
            else None
        )
        aliases = [
            alias
            for alias in person.aliases
            if alias in names and alias != canonical_name
        ]

        card_values: dict[str, Any] = {}
        if person.card_state == PersonCardState.PRESENT:
            card_values = {
                "relationship_type": (
                    person.relationship_type.value
                    if person.relationship_type is not None
                    else None
                ),
                "role_tags": [
                    {
                        "role_label": item.role_label.value,
                        "role_status": item.role_status,
                        "custom_label": item.custom_label,
                    }
                    for item in person.role_tags
                    if item.source == "explicit_user"
                ],
                "custom_tags": list(person.custom_tags),
                "closeness": person.closeness,
                "impact_notes": person.impact_notes,
            }

        understanding = person.ai_eligible_understanding
        return cls(
            id=person.id,
            canonical_name=canonical_name,
            aliases=aliases,
            names=names,
            **card_values,
            emotional_tones=[item.value for item in understanding["emotional_tones"]],
            influence_domains=[item.value for item in understanding["influence_domains"]],
            profile_effects=[
                {
                    "section": item.section.value,
                    "effect": item.effect,
                    "note": item.note,
                }
                for item in understanding["profile_effects"]
            ],
        )

    @property
    def known_names(self) -> list[str]:
        return list(self.names)


def project_person_context(person: PersonMemory) -> PersonContextProjection | None:
    """Return the approved projection or ``None`` when the person is ineligible."""

    return PersonContextProjection.from_person(person)
