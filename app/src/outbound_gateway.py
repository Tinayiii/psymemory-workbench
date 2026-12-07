"""SAFE02 outbound policy, payload preparation, and model gateway."""

from __future__ import annotations

import hashlib
import inspect
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from .enums import (
    EventStatus,
    PersonMentionType,
    PersonStatus,
    SensitivityLevel,
    VerificationStatus,
)
from .eligibility import EligibilityPurpose, evaluate
from .event_features import is_recallable_event
from .model_config import load_model_config
from .models import EventMemory, PersonMemory
from .person_identity import (
    AI_TOOL_REFERENCE_PATTERN,
    EXCLUDED_PERSON_REFERENCES,
    GENERIC_PERSON_REFERENCE_PATTERN,
    GROUP_TERMS,
    NON_PERSON_TERMS,
    PRONOUN_TERMS,
    ROLE_MODIFIERS,
    ROLE_TEXTS,
    SELF_TERMS,
)
from .privacy import (
    MANDATORY_REDACTION_RULES,
    OUTBOUND_POLICY_VERSION,
    PROHIBITED_OUTBOUND_CATEGORIES,
    preview_outbound,
)
from .source_archive import (
    is_source_archive,
    is_manual_extraction_source,
    is_reviewed_source_archive,
    is_source_chunk,
)


MODEL_ELIGIBLE_VERIFICATION_STATUSES = frozenset(
    {
        VerificationStatus.USER_CONFIRMED,
        VerificationStatus.USER_CORRECTED,
    }
)

_AUTOMATIC_PERSON_REFERENCE_TERMS = frozenset(
    str(value).strip().lower()
    for values in (
        SELF_TERMS,
        PRONOUN_TERMS,
        GROUP_TERMS,
        NON_PERSON_TERMS,
        EXCLUDED_PERSON_REFERENCES,
        ROLE_TEXTS,
    )
    for value in values
    if str(value).strip()
)
_NON_IDENTIFYING_MENTION_TYPES = frozenset(
    {
        PersonMentionType.SELF,
        PersonMentionType.PRONOUN,
        PersonMentionType.GROUP,
        PersonMentionType.ROLE,
        PersonMentionType.NON_PERSON,
    }
)


def _automatic_person_name(value: Any) -> str | None:
    """Keep identity-bearing auto-collected names without weakening explicit rules."""

    text = str(value or "").strip()
    normalized = re.sub(r"\s+", "", text.lower())
    if not normalized:
        return None
    if normalized in _AUTOMATIC_PERSON_REFERENCE_TERMS:
        return None
    role_candidate = text
    changed = True
    while role_candidate and changed:
        changed = False
        for modifier in sorted(ROLE_MODIFIERS, key=len, reverse=True):
            if role_candidate.startswith(modifier) and role_candidate != modifier:
                role_candidate = role_candidate[len(modifier) :].strip(" 、,，")
                changed = True
                break
    if role_candidate.strip().lower() in _AUTOMATIC_PERSON_REFERENCE_TERMS:
        return None
    if normalized.endswith(("们", "群体", "人群")):
        return None
    if GENERIC_PERSON_REFERENCE_PATTERN.fullmatch(text):
        return None
    if AI_TOOL_REFERENCE_PATTERN.fullmatch(normalized):
        return None
    return text


def _policy_key(
    *,
    provider: str,
    policy_version: str,
    allow_raw_source: bool,
) -> str:
    payload = {
        "provider": provider,
        "policy_version": policy_version,
        "allow_raw_source": bool(allow_raw_source),
        "mandatory_redactions": list(MANDATORY_REDACTION_RULES),
        "prohibited_categories": list(PROHIBITED_OUTBOUND_CATEGORIES),
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _coerce_sensitivity(value: SensitivityLevel | str) -> SensitivityLevel:
    if isinstance(value, SensitivityLevel):
        return value
    try:
        return SensitivityLevel(str(value))
    except ValueError as exc:
        raise ValueError(f"未知外发敏感度：{value}") from exc


def _stable_source_ids(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            str(value).strip()
            for value in values
            if str(value).strip()
        )
    )


def _eligibility_purpose_for_outbound(purpose: str) -> EligibilityPurpose:
    """Map an outbound operation to the matching source-use contract."""

    if str(purpose or "").strip() in {
        "answer_aggregation",
        "answer_summarization",
    }:
        return EligibilityPurpose.AGGREGATE
    return EligibilityPurpose.RECALL


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _accepts_keyword(callback: Callable[..., Any], name: str) -> bool:
    try:
        signature = inspect.signature(callback)
    except (TypeError, ValueError):
        return False
    parameter = signature.parameters.get(name)
    return (
        parameter is not None
        and parameter.kind != inspect.Parameter.POSITIONAL_ONLY
    ) or any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in signature.parameters.values()
    )


def _restore_person_name_bindings(
    value: Any,
    bindings: tuple[tuple[str, str], ...],
) -> Any:
    """Restore only person placeholders injected into this chat request.

    Some models copy ``[人物N]`` without its brackets in prose fields.  The
    digit boundary keeps a shorter binding such as ``人物1`` from modifying
    ``人物10`` while still restoring placeholders attached to Chinese text.
    """

    if not bindings:
        return value
    if isinstance(value, str):
        restored = value
        for placeholder, person_name in bindings:
            restored = restored.replace(placeholder, person_name)
            bare_placeholder = placeholder.removeprefix("[").removesuffix("]")
            restored = re.sub(
                rf"{re.escape(bare_placeholder)}(?!\d)",
                lambda _match, replacement=person_name: replacement,
                restored,
            )
        return restored
    if isinstance(value, list):
        return [_restore_person_name_bindings(item, bindings) for item in value]
    if isinstance(value, tuple):
        return tuple(_restore_person_name_bindings(item, bindings) for item in value)
    if isinstance(value, dict):
        return {
            key: _restore_person_name_bindings(item, bindings)
            for key, item in value.items()
        }
    return value


@dataclass(frozen=True, slots=True)
class OutboundPolicyProfile:
    """The external processing boundary currently shown to the user."""

    user_id: str
    provider: str
    model: str
    model_configured: bool
    model_enabled: bool
    network_enabled: bool
    allow_raw_source: bool
    policy_version: str = OUTBOUND_POLICY_VERSION
    acknowledged_policy_version: str | None = None
    acknowledged_policy_key: str | None = None
    acknowledged_provider: str | None = None
    acknowledged_at: str | None = None

    @property
    def external_enabled(self) -> bool:
        return self.model_enabled and self.network_enabled

    @property
    def policy_key(self) -> str:
        return _policy_key(
            provider=self.provider,
            policy_version=self.policy_version,
            allow_raw_source=self.allow_raw_source,
        )

    @property
    def acknowledged(self) -> bool:
        return bool(
            self.acknowledged_policy_version == self.policy_version
            and self.acknowledged_policy_key == self.policy_key
        )

    @property
    def confirmation_required(self) -> bool:
        return self.external_enabled and not self.acknowledged

    @property
    def processing_mode(self) -> str:
        if self.external_enabled and self.model_configured and self.acknowledged:
            return "external"
        return "local"

    def blocked_reasons(
        self,
        sensitivity: SensitivityLevel = SensitivityLevel.NORMAL,
    ) -> list[str]:
        reasons: list[str] = []
        if not self.model_configured:
            reasons.append("模型尚未完成本地配置")
        if not self.model_enabled:
            reasons.append("模型使用开关未开启")
        if not self.network_enabled:
            reasons.append("网络策略未开启")
        if self.confirmation_required:
            reasons.append("外部模型策略尚未确认")
        if sensitivity == SensitivityLevel.TRAUMA:
            reasons.append("创伤内容禁止通过普通模型通道发送")
        return list(dict.fromkeys(reasons))

    def public_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "provider": self.provider,
            "model": self.model,
            "model_configured": self.model_configured,
            "external_enabled": self.external_enabled,
            "network_enabled": self.network_enabled,
            "raw_source_allowed": self.allow_raw_source,
            "allow_raw_source": self.allow_raw_source,
            "policy_version": self.policy_version,
            "mandatory_redactions": list(MANDATORY_REDACTION_RULES),
            "prohibited_categories": list(PROHIBITED_OUTBOUND_CATEGORIES),
            "acknowledged": self.acknowledged,
            "confirmation_required": self.confirmation_required,
            "acknowledged_provider": self.acknowledged_provider,
            "acknowledged_at": self.acknowledged_at,
            "processing_mode": self.processing_mode,
        }


@dataclass(frozen=True, slots=True)
class PreparedOutbound:
    """Immutable-in-use model input prepared after policy checks."""

    user_id: str
    store_id: str
    purpose: str
    provider: str
    model: str
    policy_version: str
    policy_key: str
    sensitivity: str
    source_ids: tuple[str, ...]
    messages: tuple[dict[str, str], ...]
    embedding_texts: tuple[str, ...]
    redactions: tuple[str, ...]
    payload_sha256: str
    _person_name_bindings: tuple[tuple[str, str], ...] = field(
        default=(),
        repr=False,
        compare=False,
    )

    @property
    def adapter_messages(self) -> list[dict[str, str]]:
        """Return copies so an adapter cannot mutate the prepared object."""

        return [dict(message) for message in self.messages]

    @property
    def adapter_embedding_texts(self) -> list[str]:
        """Return copies so an adapter cannot mutate the prepared object."""

        return list(self.embedding_texts)

    def summary(self, *, status: str = "prepared") -> dict[str, Any]:
        return {
            "purpose": self.purpose,
            "processing_mode": "external",
            "provider": self.provider,
            "model": self.model,
            "policy_version": self.policy_version,
            "sensitivity": self.sensitivity,
            "source_count": len(self.source_ids),
            "message_count": len(self.messages),
            "embedding_count": len(self.embedding_texts),
            "message_characters": sum(
                len(message.get("content", "")) for message in self.messages
            ) + sum(len(text) for text in self.embedding_texts),
            "redactions": list(self.redactions),
            "payload_sha256": self.payload_sha256,
            "status": status,
            "send_mode": "redacted",
            "payload_kind": "embedding" if self.embedding_texts else "chat",
        }


class OutboundPolicyError(ValueError):
    """A user-visible policy decision that prevented a model call."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        reasons: list[str],
        profile: OutboundPolicyProfile,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.reasons = list(reasons)
        self.profile = profile

    def public_details(self) -> dict[str, Any]:
        return {
            "error_code": self.code,
            "blocked_reasons": list(self.reasons),
            "policy": self.profile.public_dict(),
        }


class OutboundPolicySnapshotMismatch(RuntimeError):
    """The model or privacy policy changed after an operation was planned."""

    error_code = "stale_policy"


def assert_outbound_policy_snapshot(
    expected: Any,
    actual: Any,
    *,
    label: str,
) -> None:
    if not isinstance(expected, dict):
        return
    actual_payload = dict(actual) if isinstance(actual, dict) else {}
    if json.dumps(expected, ensure_ascii=False, sort_keys=True) != json.dumps(
        actual_payload,
        ensure_ascii=False,
        sort_keys=True,
    ):
        raise OutboundPolicySnapshotMismatch(
            f"{label}模型或外发策略已变化，请重新发起理解更新"
        )


class OutboundGateway:
    """Single policy boundary for a production outbound chat call."""

    def __init__(
        self,
        repository: Any,
        *,
        chat_completion: Callable[..., dict[str, Any]],
        model_config_loader: Callable[[], Any] = load_model_config,
    ) -> None:
        self.repository = repository
        self.chat_completion = chat_completion
        self.model_config_loader = model_config_loader

    def policy_profile(
        self,
        user_id: str,
        *,
        model_config: Any | None = None,
    ) -> OutboundPolicyProfile:
        config = model_config or self.model_config_loader()
        settings = self.repository.privacy_settings(user_id)
        return OutboundPolicyProfile(
            user_id=user_id,
            provider=str(getattr(config, "provider", "local") or "local"),
            model=str(getattr(config, "model", "") or ""),
            model_configured=bool(getattr(config, "configured", False)),
            model_enabled=bool(getattr(settings, "model_enabled", False)),
            network_enabled=bool(getattr(settings, "network_enabled", False)),
            allow_raw_source=bool(getattr(settings, "allow_raw_source", False)),
            acknowledged_policy_version=getattr(
                settings, "acknowledged_policy_version", None
            ),
            acknowledged_policy_key=getattr(settings, "acknowledged_policy_key", None),
            acknowledged_provider=getattr(settings, "acknowledged_provider", None),
            acknowledged_at=getattr(settings, "acknowledged_at", None),
        )

    def describe(
        self,
        user_id: str,
        *,
        sensitivity: SensitivityLevel = SensitivityLevel.NORMAL,
        source_ids: Iterable[str] = (),
        purpose: str = "simulation_chat",
    ) -> dict[str, Any]:
        sensitivity = _coerce_sensitivity(sensitivity)
        profile = self.policy_profile(user_id)
        reasons = profile.blocked_reasons(sensitivity)
        return {
            **profile.public_dict(),
            "purpose": purpose,
            "source_count": len(tuple(source_ids)),
            "status": "ready" if not reasons else "blocked",
            "blocked_reasons": reasons,
            "details_available": True,
        }

    def prepare_chat(
        self,
        user_id: str,
        messages: Iterable[dict[str, Any]],
        *,
        sensitivity: SensitivityLevel = SensitivityLevel.NORMAL,
        purpose: str = "simulation_chat",
        source_ids: Iterable[str] = (),
        known_names: Iterable[str] = (),
        model_config: Any | None = None,
        policy_profile: OutboundPolicyProfile | None = None,
    ) -> PreparedOutbound:
        sensitivity = _coerce_sensitivity(sensitivity)
        config = model_config or self.model_config_loader()
        profile = policy_profile or self.policy_profile(user_id, model_config=config)
        reasons = profile.blocked_reasons(sensitivity)
        message_list = list(messages)
        stable_source_ids = _stable_source_ids(source_ids)
        reasons.extend(self._message_policy_reasons(message_list))
        reasons.extend(
            self._source_policy_reasons(
                user_id,
                stable_source_ids,
                purpose=purpose,
            )
        )
        reasons = list(dict.fromkeys(reasons))
        if reasons:
            code = (
                "policy_confirmation_required"
                if profile.confirmation_required
                and reasons == ["外部模型策略尚未确认"]
                else "policy_blocked"
            )
            raise OutboundPolicyError(
                "；".join(reasons),
                code=code,
                reasons=reasons,
                profile=profile,
            )

        names = tuple(dict.fromkeys(self._known_names(user_id, known_names)))
        safe_messages: list[dict[str, str]] = []
        redactions: list[str] = []
        person_name_bindings: dict[str, str] = {}
        for message in message_list:
            role = str(message.get("role") or "user").strip()[:40] or "user"
            content = str(message.get("content") or "")
            preserve_complete_source = purpose == "source_extraction"
            if not preserve_complete_source:
                content = content[:12_000]
            preview = preview_outbound(
                content,
                sensitivity,
                network_enabled=True,
                explicit_consent=True,
                allow_raw_source=profile.allow_raw_source,
                known_names=list(names),
                require_explicit_consent=False,
                _person_name_bindings=person_name_bindings,
                max_chars=None if preserve_complete_source else 12_000,
            )
            if not preview.allowed:
                raise OutboundPolicyError(
                    "；".join(preview.blocked_reasons),
                    code="policy_blocked",
                    reasons=preview.blocked_reasons,
                    profile=profile,
                )
            # Keep one source and one model request. Split only AFTER complete
            # redaction, retaining every character and the original source refs.
            safe_text = preview.redacted_text
            if preserve_complete_source:
                safe_messages.extend(
                    {"role": role, "content": safe_text[start:start + 12_000]}
                    for start in range(0, max(1, len(safe_text)), 12_000)
                )
            else:
                safe_messages.append({"role": role, "content": safe_text})
            redactions.extend(preview.redactions)

        stable_redactions = tuple(sorted(set(redactions)))
        hash_payload = {
            "purpose": purpose,
            "provider": profile.provider,
            "model": profile.model,
            "policy_version": profile.policy_version,
            "source_ids": list(stable_source_ids),
            "messages": safe_messages,
        }
        payload_sha256 = hashlib.sha256(
            json.dumps(
                hash_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return PreparedOutbound(
            user_id=user_id,
            store_id=str(getattr(self.repository, "store_version_id", "default")),
            purpose=purpose,
            provider=profile.provider,
            model=profile.model,
            policy_version=profile.policy_version,
            policy_key=profile.policy_key,
            sensitivity=sensitivity.value,
            source_ids=stable_source_ids,
            messages=tuple(safe_messages),
            embedding_texts=(),
            redactions=stable_redactions,
            payload_sha256=payload_sha256,
            _person_name_bindings=tuple(person_name_bindings.items()),
        )

    def prepare_embedding(
        self,
        user_id: str,
        texts: Iterable[str],
        *,
        sensitivity: SensitivityLevel = SensitivityLevel.NORMAL,
        purpose: str = "event_pattern_embedding",
        source_ids: Iterable[str] = (),
        known_names: Iterable[str] = (),
        model_config: Any | None = None,
        policy_profile: OutboundPolicyProfile | None = None,
    ) -> PreparedOutbound:
        """Prepare embedding inputs under the same policy as chat calls."""

        sensitivity = _coerce_sensitivity(sensitivity)
        config = model_config or self.model_config_loader()
        profile = policy_profile or self.policy_profile(user_id, model_config=config)
        actual_provider = str(
            getattr(config, "provider", profile.provider) or profile.provider
        )
        actual_model = str(getattr(config, "model", profile.model) or profile.model)
        stable_source_ids = _stable_source_ids(source_ids)
        input_texts = [str(text or "").strip()[:12_000] for text in texts]
        if not input_texts or not any(input_texts):
            raise ValueError("embedding 输入不能为空")

        reasons = profile.blocked_reasons(sensitivity)
        if actual_provider != profile.provider:
            reasons.append("embedding Provider与统一外发策略不一致")
        if not bool(getattr(config, "enabled", True)):
            reasons.append("embedding 功能开关未开启")
        if not bool(getattr(config, "network_enabled", True)):
            reasons.append("embedding 网络策略未开启")
        reasons.extend(
            self._source_policy_reasons(
                user_id,
                stable_source_ids,
                purpose=purpose,
            )
        )
        reasons = list(dict.fromkeys(reasons))
        if reasons:
            code = (
                "policy_confirmation_required"
                if profile.confirmation_required
                and reasons == ["外部模型策略尚未确认"]
                else "policy_blocked"
            )
            raise OutboundPolicyError(
                "；".join(reasons),
                code=code,
                reasons=reasons,
                profile=profile,
            )

        names = tuple(dict.fromkeys(self._known_names(user_id, known_names)))
        safe_texts: list[str] = []
        redactions: list[str] = ["structured_embedding_projection"]
        for text in input_texts:
            preview = preview_outbound(
                text,
                sensitivity,
                network_enabled=True,
                explicit_consent=True,
                allow_raw_source=profile.allow_raw_source,
                known_names=list(names),
                require_explicit_consent=False,
            )
            if not preview.allowed:
                raise OutboundPolicyError(
                    "；".join(preview.blocked_reasons),
                    code="policy_blocked",
                    reasons=preview.blocked_reasons,
                    profile=profile,
                )
            if preview.redacted_text.strip():
                safe_texts.append(preview.redacted_text)
            redactions.extend(preview.redactions)
        if len(safe_texts) != len(input_texts):
            raise ValueError("embedding 输入不能为空")

        stable_redactions = tuple(sorted(set(redactions)))
        hash_payload = {
            "purpose": purpose,
            "provider": actual_provider,
            "model": actual_model,
            "sensitivity": sensitivity.value,
            "policy_version": profile.policy_version,
            "source_ids": list(stable_source_ids),
            "embedding_texts": safe_texts,
        }
        payload_sha256 = hashlib.sha256(
            json.dumps(
                hash_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return PreparedOutbound(
            user_id=user_id,
            store_id=str(getattr(self.repository, "store_version_id", "default")),
            purpose=purpose,
            provider=actual_provider,
            model=actual_model,
            policy_version=profile.policy_version,
            policy_key=profile.policy_key,
            sensitivity=sensitivity.value,
            source_ids=stable_source_ids,
            messages=(),
            embedding_texts=tuple(safe_texts),
            redactions=stable_redactions,
            payload_sha256=payload_sha256,
        )

    def send_embedding(
        self,
        user_id: str,
        texts: Iterable[str],
        *,
        embedding_client: Any,
        sensitivity: SensitivityLevel = SensitivityLevel.NORMAL,
        purpose: str = "event_pattern_embedding",
        source_ids: Iterable[str] = (),
        known_names: Iterable[str] = (),
        model_config: Any | None = None,
        operation_guard: dict[str, Any] | None = None,
        policy_profile: OutboundPolicyProfile | None = None,
        audit: bool = True,
    ) -> tuple[list[list[float]], PreparedOutbound]:
        """Send an embedding request after policy preparation."""

        config = model_config or self.model_config_loader()
        stable_source_ids = _stable_source_ids(source_ids)
        try:
            prepared = self.prepare_embedding(
                user_id,
                texts,
                sensitivity=sensitivity,
                purpose=purpose,
                source_ids=stable_source_ids,
                known_names=known_names,
                model_config=config,
                policy_profile=policy_profile,
            )
        except OutboundPolicyError as exc:
            if audit:
                self._write_policy_audit(
                    user_id,
                    purpose=purpose,
                    profile=exc.profile,
                    approved=False,
                    blocked_reason=str(exc),
                    source_ids=stable_source_ids,
                    operation_guard=operation_guard,
                )
            raise

        vectors = self._send_prepared_embedding(
            prepared,
            embedding_client=embedding_client,
            model_config=config,
            operation_guard=operation_guard,
            audit=audit,
        )
        return vectors, prepared

    def _send_prepared_embedding(
        self,
        prepared: PreparedOutbound,
        *,
        embedding_client: Any,
        model_config: Any,
        operation_guard: dict[str, Any] | None = None,
        audit: bool = True,
    ) -> list[list[float]]:
        """Send an already prepared embedding payload without rebuilding it."""

        started_at = _utc_now_iso()
        try:
            vectors = embedding_client.embed(
                prepared.adapter_embedding_texts,
                model_config,
            )
            if len(vectors) != len(prepared.embedding_texts):
                raise RuntimeError("embedding provider 返回数量不匹配")
        except Exception:
            if audit:
                self.repository.write_outbound_audit(
                    user_id=prepared.user_id,
                    purpose=prepared.purpose,
                    payload_sha256=prepared.payload_sha256,
                    redactions=list(prepared.redactions),
                    approved=False,
                    blocked_reason="model_call_failed",
                    provider=prepared.provider,
                    model=prepared.model,
                    source_count=len(prepared.source_ids),
                    policy_version=prepared.policy_version,
                    status="failed",
                    started_at=started_at,
                    completed_at=_utc_now_iso(),
                    operation_guard=operation_guard,
                )
            raise

        if audit:
            self.repository.write_outbound_audit(
                user_id=prepared.user_id,
                purpose=prepared.purpose,
                payload_sha256=prepared.payload_sha256,
                redactions=list(prepared.redactions),
                approved=True,
                blocked_reason=None,
                provider=prepared.provider,
                model=prepared.model,
                source_count=len(prepared.source_ids),
                policy_version=prepared.policy_version,
                status="succeeded",
                started_at=started_at,
                completed_at=_utc_now_iso(),
                operation_guard=operation_guard,
            )
        return vectors

    def send_chat(
        self,
        user_id: str,
        messages: Iterable[dict[str, Any]],
        *,
        sensitivity: SensitivityLevel = SensitivityLevel.NORMAL,
        purpose: str = "simulation_chat",
        source_ids: Iterable[str] = (),
        known_names: Iterable[str] = (),
        model_config: Any | None = None,
        operation_guard: dict[str, Any] | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        policy_profile: OutboundPolicyProfile | None = None,
    ) -> tuple[dict[str, Any], PreparedOutbound]:
        config = model_config or self.model_config_loader()
        stable_source_ids = _stable_source_ids(source_ids)
        try:
            prepared = self.prepare_chat(
                user_id,
                messages,
                sensitivity=sensitivity,
                purpose=purpose,
                source_ids=stable_source_ids,
                known_names=known_names,
                model_config=config,
                policy_profile=policy_profile,
            )
        except OutboundPolicyError as exc:
            self._write_policy_audit(
                user_id,
                purpose=purpose,
                profile=exc.profile,
                approved=False,
                blocked_reason=str(exc),
                source_ids=stable_source_ids,
                operation_guard=operation_guard,
            )
            raise

        started_at = _utc_now_iso()
        actual_payload_sha256 = prepared.payload_sha256

        def record_adapter_audit(
            _stage: str,
            payload_sha256: str,
            _detail: str,
        ) -> None:
            nonlocal actual_payload_sha256
            if payload_sha256:
                actual_payload_sha256 = str(payload_sha256)

        try:
            adapter_messages = prepared.adapter_messages
            adapter_kwargs: dict[str, Any] = {}
            if _accepts_keyword(self.chat_completion, "audit_callback"):
                adapter_kwargs["audit_callback"] = record_adapter_audit
            if progress_callback is not None and _accepts_keyword(
                self.chat_completion,
                "progress_callback",
            ):
                adapter_kwargs["progress_callback"] = progress_callback
            result = self.chat_completion(config, adapter_messages, **adapter_kwargs)
            if isinstance(result, dict):
                result = _restore_person_name_bindings(
                    result,
                    prepared._person_name_bindings,
                )
        except Exception:
            self.repository.write_outbound_audit(
                user_id=user_id,
                purpose=purpose,
                payload_sha256=actual_payload_sha256,
                redactions=list(prepared.redactions),
                approved=False,
                blocked_reason="model_call_failed",
                provider=prepared.provider,
                model=prepared.model,
                source_count=len(prepared.source_ids),
                policy_version=prepared.policy_version,
                status="failed",
                started_at=started_at,
                completed_at=_utc_now_iso(),
                operation_guard=operation_guard,
            )
            raise

        self.repository.write_outbound_audit(
            user_id=user_id,
            purpose=purpose,
            payload_sha256=actual_payload_sha256,
            redactions=list(prepared.redactions),
            approved=True,
            blocked_reason=None,
            provider=prepared.provider,
            model=prepared.model,
            source_count=len(prepared.source_ids),
            policy_version=prepared.policy_version,
            status="succeeded",
            started_at=started_at,
            completed_at=_utc_now_iso(),
            operation_guard=operation_guard,
        )
        return result, prepared

    def _write_policy_audit(
        self,
        user_id: str,
        *,
        purpose: str,
        profile: OutboundPolicyProfile,
        approved: bool,
        blocked_reason: str,
        source_ids: Iterable[str],
        operation_guard: dict[str, Any] | None = None,
    ) -> None:
        digest_payload = {
            "purpose": purpose,
            "policy_key": profile.policy_key,
            "source_ids": [str(value) for value in source_ids],
        }
        payload_sha256 = hashlib.sha256(
            json.dumps(digest_payload, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
        ).hexdigest()
        self.repository.write_outbound_audit(
            user_id=user_id,
            purpose=purpose,
            payload_sha256=payload_sha256,
            redactions=[],
            approved=approved,
            blocked_reason=blocked_reason[:300],
            provider=profile.provider,
            model=profile.model,
            source_count=len(_stable_source_ids(source_ids)),
            policy_version=profile.policy_version,
            status="blocked",
            started_at=_utc_now_iso(),
            completed_at=_utc_now_iso(),
            operation_guard=operation_guard,
        )

    def _known_names(
        self,
        user_id: str,
        requested_names: Iterable[str],
    ) -> list[str]:
        names = [str(value).strip() for value in requested_names if str(value).strip()]
        try:
            memories = self.repository.list_memories(user_id)
        except (AttributeError, TypeError):
            memories = []
        for item in memories:
            if isinstance(item, PersonMemory):
                if item.status != PersonStatus.MERGED:
                    names.extend([item.canonical_name, *item.aliases])
            elif isinstance(item, EventMemory):
                names.extend(
                    name
                    for value in item.fact.who
                    if (name := _automatic_person_name(value)) is not None
                )
        try:
            mentions = self.repository.list_person_mentions(user_id)
        except (AttributeError, TypeError):
            mentions = []
        for mention in mentions:
            if mention.mention_type in _NON_IDENTIFYING_MENTION_TYPES:
                continue
            names.extend(
                name
                for value in (mention.mention_text, mention.raw_role_text)
                if (name := _automatic_person_name(value)) is not None
            )
        return [value for value in dict.fromkeys(names) if value]

    @staticmethod
    def _message_policy_reasons(
        messages: Iterable[dict[str, Any]],
    ) -> list[str]:
        text = "\n".join(str(message.get("content") or "") for message in messages)
        reasons: list[str] = []
        if re.search(r'"sensitivity"\s*:\s*"trauma"', text):
            reasons.append("上下文包含创伤敏感材料，普通外发通道已阻断")
        if re.search(r'"content_hidden"\s*:\s*true', text):
            reasons.append("上下文包含未获AI使用资格的隐藏材料")
        if re.search(
            r'"verification_status"\s*:\s*"rejected"|"status"\s*:\s*"(?:retired|rejected|needs_review)"',
            text,
        ):
            reasons.append("上下文包含已拒绝、停用或待复核材料")
        return reasons

    def _source_policy_reasons(
        self,
        user_id: str,
        source_ids: Iterable[str],
        *,
        purpose: str = "",
    ) -> list[str]:
        try:
            memories = self.repository.list_memories(user_id)
        except (AttributeError, TypeError):
            return []
        by_id = {
            str(item.id): item
            for item in memories
            if getattr(item, "id", None)
        }
        reasons: list[str] = []
        eligibility_purpose = _eligibility_purpose_for_outbound(purpose)
        for source_id in source_ids:
            item = by_id.get(str(source_id))
            if item is None:
                if purpose == "schema_prototype_embedding":
                    continue
                reasons.append("来源记录不存在，已阻断外发")
                continue
            eligibility = None
            if not (
                purpose == "source_extraction"
                and isinstance(item, EventMemory)
                and is_source_archive(item)
            ):
                eligibility = evaluate(
                    item,
                    eligibility_purpose,
                    user_id=user_id,
                    repository=self.repository,
                )
            if eligibility is not None and not eligibility.eligible:
                if "user_rejected" in eligibility.reasons:
                    reasons.append("来源包含已拒绝材料")
                elif "source_archived" in eligibility.reasons:
                    reasons.append("来源包含原始档案，不能直接外发")
                elif "evidence_ineligible" in eligibility.reasons:
                    referenced_ids: list[str] = []
                    for field in (
                        "source_event_ids",
                        "evidence_event_ids",
                        "source_memory_ids",
                    ):
                        raw_ids = getattr(item, field, None)
                        if isinstance(raw_ids, (list, tuple, set, frozenset)):
                            referenced_ids.extend(
                                str(value).strip()
                                for value in raw_ids
                                if str(value).strip()
                            )
                    rejected_evidence = any(
                        isinstance(by_id.get(reference_id), EventMemory)
                        and by_id[reference_id].verification_status
                        == VerificationStatus.REJECTED
                        for reference_id in set(referenced_ids)
                    )
                    reasons.append(
                        "来源包含已拒绝材料"
                        if rejected_evidence
                        else "来源包含已过期、缺失或无资格证据"
                    )
                elif any(
                    reason in eligibility.reasons
                    for reason in (
                        "evidence_missing",
                        "evidence_stale",
                        "evidence_not_current",
                        "source_not_eligible",
                    )
                ):
                    reasons.append("来源包含已过期、缺失或无资格证据")
                elif any(
                    reason in eligibility.reasons
                    for reason in ("lifecycle_retired", "lifecycle_not_current")
                ):
                    reasons.append("来源包含已停用或当前不可用材料")
            if isinstance(item, EventMemory):
                if item.verification_status == VerificationStatus.REJECTED:
                    reasons.append("来源包含已拒绝材料")
                elif item.verification_status not in MODEL_ELIGIBLE_VERIFICATION_STATUSES:
                    reasons.append("来源包含尚未确认或不具备AI资格的材料")
                elif item.sensitivity == SensitivityLevel.TRAUMA:
                    reasons.append("来源包含创伤敏感材料，普通外发通道已阻断")
                elif purpose == "source_extraction" and is_source_archive(item):
                    # ARCHIVED means extraction has processed this original; a
                    # fresh authorized extraction may still read it again.
                    if item.status in {EventStatus.RETIRED, EventStatus.DISCARDED}:
                        reasons.append("来源包含已停用原始档案")
                    elif not is_reviewed_source_archive(item):
                        reasons.append("来源包含尚未确认的原始档案")
                elif is_source_chunk(item) or is_manual_extraction_source(item):
                    if item.status in {
                        EventStatus.ARCHIVED,
                        EventStatus.RETIRED,
                        EventStatus.DISCARDED,
                    }:
                        reasons.append("来源包含已停用或已处理原始档案")
                    elif not is_reviewed_source_archive(item):
                        reasons.append("来源包含尚未确认的原始档案")
                elif not is_recallable_event(item):
                    reasons.append("来源包含未确认或已停用事件")
                continue
            status = str(
                getattr(
                    getattr(item, "status", None),
                    "value",
                    getattr(item, "status", ""),
                )
                or ""
            )
            if status in {"pending", "needs_review", "retired", "rejected", "discarded"}:
                reasons.append("来源包含已拒绝、停用或待复核材料")
            verification = str(
                getattr(
                    getattr(item, "verification_status", None),
                    "value",
                    getattr(item, "verification_status", ""),
                )
                or ""
            )
            if verification == "rejected":
                reasons.append("来源包含已拒绝材料")
        return list(dict.fromkeys(reasons))
