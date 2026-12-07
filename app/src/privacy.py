"""Local-first outbound privacy policy and deterministic redaction preview."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from .enums import SensitivityLevel


OUTBOUND_POLICY_VERSION = "safe02-policy-v1"
MANDATORY_REDACTION_RULES = (
    "email",
    "phone",
    "id_card",
    "bank_card",
    "person_name",
)
PROHIBITED_OUTBOUND_CATEGORIES = ("trauma",)


@dataclass(frozen=True, slots=True)
class PrivacyPreview:
    allowed: bool
    redacted_text: str
    redactions: list[str]
    blocked_reasons: list[str]
    payload_sha256: str


_REDACTION_PATTERNS = (
    (
        "email",
        re.compile(
            r"(?<![A-Z0-9._%+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}(?![A-Z0-9.-])",
            re.I,
        ),
        "[邮箱]",
    ),
    ("phone", re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)"), "[手机号]"),
    ("id_card", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"), "[身份证号]"),
    ("bank_card", re.compile(r"(?<!\d)\d{16,19}(?!\d)"), "[银行卡号]"),
)


def redact_fields_text(text: str, names: dict[str, str]) -> str:
    """Pure untruncated field redaction for Port; legacy preview is unchanged."""
    redacted = text
    for _, pattern, replacement in _REDACTION_PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    # Port accepts sentence-final punctuation without changing SAFE02 previews.
    redacted = re.sub(
        r"(?<![A-Z0-9._%+-])[A-Z0-9._%+-]+@(?:[A-Z0-9-]+\.)+[A-Z]{2,}(?![A-Z0-9-])",
        "[邮箱]",
        redacted,
        flags=re.I,
    )
    known = sorted((name for name in names if name), key=len, reverse=True)
    if known:
        redacted = re.sub(
            "|".join(re.escape(name) for name in known),
            lambda match: names[match[0]],
            redacted,
        )
    return redacted

def preview_outbound(
    text: str,
    sensitivity: SensitivityLevel,
    *,
    network_enabled: bool,
    explicit_consent: bool,
    allow_raw_source: bool = False,
    known_names: list[str] | None = None,
    require_explicit_consent: bool = True,
    _person_name_bindings: dict[str, str] | None = None,
    max_chars: int | None = 12_000,
) -> PrivacyPreview:
    # Extraction must redact the complete source before transport segmentation;
    # otherwise identifiers crossing a segment boundary evade these patterns.
    redacted = text.strip()[:max_chars]
    redactions: list[str] = []
    for label, pattern, replacement in _REDACTION_PATTERNS:
        redacted, count = pattern.subn(replacement, redacted)
        if count:
            redactions.append(label)

    stable_names = sorted(
        dict.fromkeys(name.strip() for name in known_names or [] if name.strip()),
        key=len,
        reverse=True,
    )
    for index, clean_name in enumerate(stable_names, start=1):
        if clean_name in redacted:
            placeholder = f"[人物{index}]"
            redacted = redacted.replace(clean_name, placeholder)
            redactions.append("person_name")
            if _person_name_bindings is not None:
                _person_name_bindings.setdefault(placeholder, clean_name)

    blocked_reasons: list[str] = []
    if not network_enabled:
        blocked_reasons.append("外部模型网络开关当前关闭")
    if require_explicit_consent and not explicit_consent:
        blocked_reasons.append("本次内容尚未获得明确发送授权")
    if sensitivity == SensitivityLevel.TRAUMA:
        blocked_reasons.append("创伤内容禁止通过普通模型通道发送")
    elif (
        sensitivity == SensitivityLevel.SENSITIVE
        and require_explicit_consent
        and not explicit_consent
    ):
        blocked_reasons.append("敏感内容需要逐次确认")
    if allow_raw_source:
        redactions.append("raw_source_requested")

    payload_sha256 = hashlib.sha256(redacted.encode("utf-8")).hexdigest()
    return PrivacyPreview(
        allowed=not blocked_reasons,
        redacted_text=redacted,
        redactions=sorted(set(redactions)),
        blocked_reasons=blocked_reasons,
        payload_sha256=payload_sha256,
    )
