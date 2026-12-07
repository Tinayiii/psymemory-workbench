"""Embedding-assisted event recall with local caching and a disabled no-op path."""

from __future__ import annotations

import hashlib
import json
import math
import os
import threading
from dataclasses import dataclass, field, replace
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any, Callable, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

from .enums import MemoryOrigin, MemoryType, SensitivityLevel
from .eligibility import EligibilityPurpose, evaluate
from .env_loader import load_local_env
from .event_features import (
    event_recall_embedding_text,
    external_embedding_text_is_usable,
    redact_person_mentions,
    sanitize_external_embedding_text,
)
from .local_database import SQLiteMemoryStore
from .models import EventMemory, PersonMemory
from .network_policy import (
    NetworkPolicyError,
    assert_network_target_allowed,
    assert_live_model_request_allowed,
    assert_real_adapter_allowed,
    live_model_timeout_seconds,
)
from .outbound_gateway import (
    MODEL_ELIGIBLE_VERIFICATION_STATUSES,
    OutboundGateway,
    OutboundPolicyError,
    OutboundPolicyProfile,
    PreparedOutbound,
)
from .schema_catalog import (
    emotion_family_lexicon,
    matched_reference_emotion_terms,
    schema_prototype_signatures,
)


EVENT_PATTERN_EMBEDDING = "event_pattern_signature"
SCHEMA_PROTOTYPE_EMBEDDING = "schema_prototype_signature"
EMOTION_FALLBACK_EMBEDDING = "emotion_fallback_signature"
MAX_SIGNATURE_CHARS = 2_400
SYSTEM_CATALOG_USER_ID = "__schema_catalog__"
MAX_EMBEDDING_OPERATION_SNAPSHOTS = 128
DEFAULT_EMBEDDING_OPERATION_LEASE_SECONDS = 300
OUTBOUND_GATEWAY_REQUIRED_REASON = "embedding 外部调用必须经过统一外发网关"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class EmbeddingConfig:
    enabled: bool = False
    network_enabled: bool = False
    provider: str = "siliconflow"
    model: str = "Qwen/Qwen3-Embedding-4B"
    base_url: str = "https://api.siliconflow.cn/v1"
    api_key_env: str = "PSY_SILICONFLOW_API_KEY"
    batch_size: int = 32
    dimensions: int | None = 1024
    semantic_high_threshold: float = 0.82
    semantic_threshold: float = 0.74
    semantic_only_threshold: float = 0.78
    semantic_recall_threshold: float = 0.48
    schema_prototype_threshold: float = 0.68
    schema_prototype_top_k: int = 4

    @property
    def configured(self) -> bool:
        """Whether embedding provider settings are present, without consent."""

        return self.enabled and bool(read_api_key(self.api_key_env))

    @property
    def connected(self) -> bool:
        return self.configured and self.network_enabled


@dataclass(frozen=True, slots=True)
class EventEmbeddingInput:
    memory_id: str
    user_id: str
    embedding_type: str
    model: str
    content_hash: str
    text: str
    sensitivity: SensitivityLevel = SensitivityLevel.NORMAL


@dataclass(frozen=True, slots=True)
class _EmbeddingOperationItem:
    memory_id: str
    user_id: str
    embedding_type: str
    model: str
    content_hash: str
    sensitivity: str = SensitivityLevel.NORMAL.value


@dataclass(frozen=True, slots=True)
class _EmbeddingOperationSnapshot:
    user_id: str
    purpose: str
    operation_id: str
    provider: str
    model: str
    base_url: str
    dimensions: int | None
    policy_key: str | None
    items: tuple[_EmbeddingOperationItem, ...]


class EmbeddingOperationConflict(ValueError):
    """A retry no longer matches the persisted embedding operation boundary."""

    def __init__(
        self,
        message: str,
        *,
        operation_id: str,
        code: str = "input_stale",
    ) -> None:
        super().__init__(message)
        self.operation_id = operation_id
        self.error_code = code

    def public_details(self) -> dict[str, str]:
        return {
            "operation_id": self.operation_id,
            "error_code": self.error_code,
        }


class _EmbeddingOperationConflict(EmbeddingOperationConflict):
    """Internal alias used to keep conflict construction local to the service."""


@dataclass(slots=True)
class EmbeddingIndex:
    vectors: dict[str, list[float]] = field(default_factory=dict)
    model: str | None = None
    embedding_type: str = EVENT_PATTERN_EMBEDDING
    enabled: bool = False
    error: str | None = None
    operation_id: str | None = None

    def similarity(self, left_id: str, right_id: str) -> float | None:
        left = self.vectors.get(left_id)
        right = self.vectors.get(right_id)
        if left is None or right is None:
            return None
        return cosine_similarity(left, right)


@dataclass(slots=True)
class SchemaPrototypeIndex:
    vectors: dict[str, list[float]] = field(default_factory=dict)
    metadata: dict[str, dict[str, str]] = field(default_factory=dict)
    model: str | None = None
    enabled: bool = False
    error: str | None = None
    operation_id: str | None = None

    def shortlist(
        self,
        event_vector: list[float] | None,
        *,
        threshold: float,
        top_k: int,
    ) -> list[dict[str, object]]:
        if event_vector is None:
            return []
        best_by_schema: dict[str, dict[str, object]] = {}
        for prototype_id, vector in self.vectors.items():
            score = cosine_similarity(event_vector, vector)
            metadata = self.metadata[prototype_id]
            schema_id = metadata["schema_id"]
            current = best_by_schema.get(schema_id)
            if score < threshold or (current is not None and score <= float(current["score"])):
                continue
            best_by_schema[schema_id] = {
                "schema_id": schema_id,
                "schema_domain": metadata["schema_domain"],
                "variant": metadata["variant"],
                "prototype_id": prototype_id,
                "score": round(score, 4),
            }
        return sorted(
            best_by_schema.values(),
            key=lambda item: float(item["score"]),
            reverse=True,
        )[:top_k]


def embedding_status(*indexes: Any) -> str:
    """Return a compact user-facing status for one embedding operation."""

    errors = [str(index.error) for index in indexes if getattr(index, "error", None)]
    vector_count = sum(
        len(getattr(index, "vectors", {}))
        for index in indexes
    )
    if errors:
        if vector_count:
            return "partial"
        if any(
            marker in error
            for error in errors
            for marker in ("策略", "确认", "开关", "创伤", "资格", "禁止")
        ):
            return "blocked"
        return "failed"
    return "completed" if vector_count else "not_needed"


class EmbeddingClient(Protocol):
    def embed(self, texts: list[str], config: EmbeddingConfig) -> list[list[float]]:
        ...


ExternalEmbeddingAuthorizer = Callable[
    [str, SensitivityLevel, bool], tuple[bool, str | None]
]


class OpenAICompatibleEmbeddingClient:
    def embed(
        self, texts: list[str], config: EmbeddingConfig, *, api_key: str | None = None,
    ) -> list[list[float]]:
        assert_real_adapter_allowed(purpose="Embedding adapter")
        api_key = api_key or read_api_key(config.api_key_env)
        if not api_key:
            raise RuntimeError(f"缺少 embedding API key: {config.api_key_env}")
        payload: dict[str, object] = {
            "model": config.model,
            "input": texts,
            "encoding_format": "float",
        }
        if config.dimensions is not None:
            payload["dimensions"] = config.dimensions
        request = Request(
            f"{config.base_url.rstrip('/')}/embeddings",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        assert_live_model_request_allowed(
            texts,
            estimated_tokens=max(1, sum(len(text) for text in texts) // 4),
            purpose="embedding provider",
        )
        assert_network_target_allowed(
            request.full_url,
            purpose="embedding provider",
        )
        try:
            with urlopen(request, timeout=live_model_timeout_seconds(45)) as response:
                body = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise RuntimeError(f"embedding API HTTP {exc.code}") from exc
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError("embedding API 请求失败") from exc
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list) or len(data) != len(texts):
            raise RuntimeError("embedding API 返回数量不匹配")
        if not all(isinstance(item, dict) for item in data):
            raise RuntimeError("embedding API 返回格式无效")
        try:
            ordered = sorted(data, key=lambda item: int(item.get("index", 0)))
        except (TypeError, ValueError) as exc:
            raise RuntimeError("embedding API 返回 index 无效") from exc
        vectors = [item.get("embedding") for item in ordered]
        if not all(isinstance(vector, list) and vector for vector in vectors):
            raise RuntimeError("embedding API 未返回有效向量")
        return [[float(value) for value in vector] for vector in vectors]


def load_embedding_config() -> EmbeddingConfig:
    load_local_env()
    return EmbeddingConfig(
        enabled=_parse_bool(os.getenv("PSY_EMBEDDING_ENABLED")),
        network_enabled=_parse_bool(os.getenv("PSY_NETWORK_ENABLED")),
        provider=(os.getenv("PSY_EMBEDDING_PROVIDER") or "siliconflow").strip(),
        model=(os.getenv("PSY_EMBEDDING_MODEL") or "Qwen/Qwen3-Embedding-4B").strip(),
        base_url=(os.getenv("PSY_EMBEDDING_BASE_URL") or "https://api.siliconflow.cn/v1").strip().replace("api.siliconflows.cn", "api.siliconflow.cn").rstrip("/"),
        api_key_env=(os.getenv("PSY_EMBEDDING_API_KEY_ENV") or "PSY_SILICONFLOW_API_KEY").strip(),
        batch_size=max(1, min(_parse_int(os.getenv("PSY_EMBEDDING_BATCH_SIZE"), 32), 128)),
        dimensions=_parse_optional_int(os.getenv("PSY_EMBEDDING_DIMENSIONS"), 1024),
        semantic_high_threshold=_parse_float(os.getenv("PSY_EMBEDDING_SEMANTIC_HIGH_THRESHOLD"), 0.82),
        semantic_threshold=_parse_float(os.getenv("PSY_EMBEDDING_SEMANTIC_THRESHOLD"), 0.74),
        semantic_only_threshold=_parse_float(os.getenv("PSY_EMBEDDING_SEMANTIC_ONLY_THRESHOLD"), 0.78),
        semantic_recall_threshold=_parse_float(
            os.getenv("PSY_EMBEDDING_SEMANTIC_RECALL_THRESHOLD"),
            0.48,
        ),
        schema_prototype_threshold=_parse_float(os.getenv("PSY_SCHEMA_PROTOTYPE_THRESHOLD"), 0.68),
        schema_prototype_top_k=max(1, min(_parse_int(os.getenv("PSY_SCHEMA_PROTOTYPE_TOP_K"), 4), 8)),
    )


def read_api_key(env_name: str) -> str | None:
    return os.getenv(env_name) or (os.getenv("SILICONFLOW_API_KEY") if env_name == "PSY_SILICONFLOW_API_KEY" else None)


def event_pattern_signature(
    event: EventMemory,
    *,
    person_terms: Iterable[str] | None = None,
) -> str:
    """Create a schema-neutral signature without raw source or model labels.

    The pattern signature predates the narrower local recall projection and
    still carries the explicit experience fields used by schema candidate
    scoring.  Person names/role mentions are replaced before any external
    provider sees the text; the local event object remains unchanged.
    """

    fields = [
        ("事件", event.summary or event.fact.what),
        ("场景", event.fact.context),
        ("想法", event.thoughts),
        ("情绪", "、".join([*event.emotion_basic, *event.emotion_actual])),
        ("身体", event.body_sense),
        ("行为", event.behavior),
        ("结果", event.fact.result),
    ]
    for index, chain in enumerate(event.emotion_chains, start=1):
        fields.extend(
            [
                (f"心理链 {index} 触发", chain.trigger),
                (f"心理链 {index} 想法", chain.thought),
                (f"心理链 {index} 情绪", chain.emotion),
                (f"心理链 {index} 行为", chain.behavior),
                (f"心理链 {index} 结果", chain.outcome),
            ]
        )
    signature = "\n".join(f"{label}：{' '.join(str(value).split())}" for label, value in fields if value)
    terms = person_terms if person_terms is not None else event.fact.who
    return redact_person_mentions(signature, terms)[:MAX_SIGNATURE_CHARS]


def signature_hash(signature: str) -> str:
    return hashlib.sha256(signature.encode("utf-8")).hexdigest()


def embedding_cache_hash(
    text: str,
    *,
    dimensions: int | None,
    provider: str = "",
    model: str = "",
    base_url: str = "",
) -> str:
    """Bind cached vectors to the complete provider configuration and text."""

    payload = {
        "base_url": str(base_url or "").rstrip("/"),
        "dimensions": "provider_default" if dimensions is None else str(dimensions),
        "model": str(model or "").strip(),
        "provider": str(provider or "").strip(),
        "text": text,
    }
    return signature_hash(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )


class EmbeddingService:
    def __init__(
        self,
        repository: SQLiteMemoryStore,
        *,
        config: EmbeddingConfig | None = None,
        client: EmbeddingClient | None = None,
        privacy_authorizer: ExternalEmbeddingAuthorizer | None = None,
        outbound_gateway: OutboundGateway | None = None,
        require_outbound_gateway: bool = True,
    ) -> None:
        self.repository = repository
        self._load_local_settings = config is None
        self.config = config or load_embedding_config()
        self.client = client or OpenAICompatibleEmbeddingClient()
        self.privacy_authorizer = privacy_authorizer
        self.require_outbound_gateway = bool(require_outbound_gateway)
        self.outbound_gateway: OutboundGateway | None = None
        self._operation_snapshots: dict[
            tuple[str, str, str], _EmbeddingOperationSnapshot
        ] = {}
        if outbound_gateway is not None:
            self.bind_outbound_gateway(outbound_gateway)

    def bind_outbound_gateway(self, outbound_gateway: OutboundGateway) -> None:
        """Bind the application-owned outbound policy boundary."""

        self.outbound_gateway = outbound_gateway
        self.refresh_managed_config()

    def refresh_managed_config(self) -> EmbeddingConfig:
        """Read current managed settings, preserving explicitly injected options."""

        if self.outbound_gateway is None:
            return self.config
        config = load_embedding_config() if self._load_local_settings else self.config
        shared_config = self.outbound_gateway.model_config_loader()
        shared_provider = str(
            getattr(shared_config, "provider", "") or config.provider
        ).strip()
        shared_base_url = str(
            getattr(shared_config, "base_url", "") or config.base_url
        ).strip()
        shared_api_key_env = str(
            getattr(shared_config, "api_key_env", "") or config.api_key_env
        ).strip()
        self.config = replace(
            config,
            provider=shared_provider,
            network_enabled=bool(
                getattr(shared_config, "network_enabled", config.network_enabled)
            ),
            base_url=shared_base_url.rstrip("/"),
            api_key_env=shared_api_key_env,
        )
        return self.config

    def ensure_event_pattern_embeddings(
        self,
        *,
        user_id: str,
        events: list[EventMemory],
        explicit_consent: bool = False,
        operation_id: str | None = None,
    ) -> EmbeddingIndex:
        self.refresh_managed_config()
        resolved_operation_id = str(operation_id or uuid4())
        index = EmbeddingIndex(
            model=self.config.model,
            enabled=self.config.connected,
            operation_id=resolved_operation_id,
        )
        if not self.config.connected:
            return index
        if self.require_outbound_gateway and self.outbound_gateway is None:
            index.enabled = False
            index.error = OUTBOUND_GATEWAY_REQUIRED_REASON
            return index
        policy_profile = self._policy_profile(user_id)
        if self.outbound_gateway is not None and (
            blocked_reason := self._managed_policy_block_reason(policy_profile)
        ):
            index.enabled = False
            index.error = blocked_reason
            return index
        if self.outbound_gateway is None and (
            blocked_reason := self._privacy_block_reason(user_id, events, explicit_consent)
        ):
            index.enabled = False
            index.error = blocked_reason
            return index

        pending: list[EventEmbeddingInput] = []
        operation_inputs: list[EventEmbeddingInput] = []
        for event in events:
            if (
                event.user_id != user_id
                or event.sensitivity == SensitivityLevel.TRAUMA
                or not evaluate(
                    event,
                    EligibilityPurpose.RECALL,
                    user_id=user_id,
                    repository=self.repository,
                ).eligible
                or (
                    self.outbound_gateway is not None
                    and event.verification_status not in MODEL_ELIGIBLE_VERIFICATION_STATUSES
                )
            ):
                continue
            person_terms = self._person_terms_for_embedding(event)
            # New event recall is deliberately based on the same narrow
            # fact/experience projection used by local retrieval.  Keep the
            # old signature only for legacy records that have no projected
            # content at all; this lets an existing cache migrate without
            # making summary-only records part of the new recall contract.
            text = event_recall_embedding_text(
                event,
                person_terms=person_terms,
                strict=self._uses_managed_redaction,
            )
            if self._uses_managed_redaction and not external_embedding_text_is_usable(text):
                text = ""
            if not text and event.origin == MemoryOrigin.LEGACY:
                # Compatibility-only path for pre-projection records.  It is
                # still sent through the same PII/person redaction boundary;
                # new structured events never use this fallback.
                text = sanitize_external_embedding_text(
                    event_pattern_signature(event, person_terms=person_terms),
                    person_terms,
                    strict=self._uses_managed_redaction,
                )
                if self._uses_managed_redaction and not external_embedding_text_is_usable(text):
                    text = ""
            if not text:
                continue
            content_hash = embedding_cache_hash(
                text,
                dimensions=self.config.dimensions,
                provider=self.config.provider,
                model=self.config.model,
                base_url=self.config.base_url,
            )
            embedding_input = EventEmbeddingInput(
                memory_id=event.id,
                user_id=user_id,
                embedding_type=EVENT_PATTERN_EMBEDDING,
                model=self.config.model,
                content_hash=content_hash,
                text=text,
                sensitivity=event.sensitivity,
            )
            operation_inputs.append(embedding_input)
            cached = self.repository.get_embedding(
                user_id=user_id,
                memory_id=event.id,
                embedding_type=EVENT_PATTERN_EMBEDDING,
                model=self.config.model,
                content_hash=content_hash,
            )
            if cached is not None:
                index.vectors[event.id] = cached
                continue
            pending.append(embedding_input)

        self._embed_pending(
            pending,
            target=index.vectors,
            audit_user_id=user_id,
            purpose="event_pattern_embedding",
            policy_profile=policy_profile,
            operation_id=resolved_operation_id,
            operation_inputs=operation_inputs,
            on_error=lambda message: setattr(index, "error", message),
        )
        return index

    def _person_terms_for_embedding(self, event: EventMemory) -> set[str]:
        """Collect local identity labels solely to redact outbound text."""

        terms = {str(value).strip() for value in event.fact.who if str(value).strip()}
        try:
            people = self.repository.list_memories(event.user_id, MemoryType.PERSON)
        except (AttributeError, TypeError):
            people = []
        for person in people:
            if not isinstance(person, PersonMemory):
                continue
            terms.update(
                value.strip()
                for value in [person.canonical_name, *person.aliases]
                if isinstance(value, str) and value.strip()
            )
        try:
            mentions = self.repository.list_person_mentions(
                event.user_id,
                event_id=event.id,
            )
        except (AttributeError, TypeError):
            mentions = []
        for mention in mentions:
            for value in (mention.mention_text, mention.raw_role_text):
                if isinstance(value, str) and value.strip():
                    terms.add(value.strip())
        return terms

    def ensure_schema_prototype_embeddings(
        self,
        *,
        user_id: str | None = None,
        operation_id: str | None = None,
    ) -> SchemaPrototypeIndex:
        self.refresh_managed_config()
        resolved_operation_id = str(operation_id or uuid4())
        index = SchemaPrototypeIndex(
            model=self.config.model,
            enabled=self.config.connected,
            operation_id=resolved_operation_id,
        )
        prototypes = schema_prototype_signatures()
        index.metadata = {
            item["prototype_id"]: {
                "schema_id": item["schema_id"],
                "schema_domain": item["schema_domain"],
                "variant": item["variant"],
            }
            for item in prototypes
        }
        if not self.config.connected:
            return index
        if self.require_outbound_gateway and self.outbound_gateway is None:
            index.enabled = False
            index.error = OUTBOUND_GATEWAY_REQUIRED_REASON
            return index
        if self.outbound_gateway is not None and not user_id:
            index.enabled = False
            index.error = "embedding 缺少用户外发策略"
            return index
        policy_profile = self._policy_profile(user_id)
        if self.outbound_gateway is not None and (
            blocked_reason := self._managed_policy_block_reason(policy_profile)
        ):
            index.enabled = False
            index.error = blocked_reason
            return index

        pending: list[EventEmbeddingInput] = []
        operation_inputs: list[EventEmbeddingInput] = []
        for item in prototypes:
            prototype_id = item["prototype_id"]
            content_hash = embedding_cache_hash(
                item["text"],
                dimensions=self.config.dimensions,
                provider=self.config.provider,
                model=self.config.model,
                base_url=self.config.base_url,
            )
            embedding_input = EventEmbeddingInput(
                memory_id=prototype_id,
                user_id=SYSTEM_CATALOG_USER_ID,
                embedding_type=SCHEMA_PROTOTYPE_EMBEDDING,
                model=self.config.model,
                content_hash=content_hash,
                text=item["text"],
                sensitivity=SensitivityLevel.NORMAL,
            )
            operation_inputs.append(embedding_input)
            cached = self.repository.get_embedding(
                user_id=SYSTEM_CATALOG_USER_ID,
                memory_id=prototype_id,
                embedding_type=SCHEMA_PROTOTYPE_EMBEDDING,
                model=self.config.model,
                content_hash=content_hash,
            )
            if cached is not None:
                index.vectors[prototype_id] = cached
                continue
            pending.append(embedding_input)
        self._embed_pending(
            pending,
            target=index.vectors,
            audit_user_id=user_id or SYSTEM_CATALOG_USER_ID,
            purpose="schema_prototype_embedding",
            policy_profile=policy_profile,
            operation_id=resolved_operation_id,
            operation_inputs=operation_inputs,
            on_error=lambda message: setattr(index, "error", message),
        )
        return index

    def ensure_emotion_fallback_embeddings(
        self,
        *,
        user_id: str,
        events: list[EventMemory],
        explicit_consent: bool = False,
        operation_id: str | None = None,
    ) -> EmbeddingIndex:
        self.refresh_managed_config()
        resolved_operation_id = str(operation_id or uuid4())
        index = EmbeddingIndex(
            model=self.config.model,
            embedding_type=EMOTION_FALLBACK_EMBEDDING,
            enabled=self.config.connected,
            operation_id=resolved_operation_id,
        )
        if not self.config.connected:
            return index
        if self.require_outbound_gateway and self.outbound_gateway is None:
            index.enabled = False
            index.error = OUTBOUND_GATEWAY_REQUIRED_REASON
            return index
        policy_profile = self._policy_profile(user_id)
        if self.outbound_gateway is not None and (
            blocked_reason := self._managed_policy_block_reason(policy_profile)
        ):
            index.enabled = False
            index.error = blocked_reason
            return index
        if self.outbound_gateway is None and (
            blocked_reason := self._privacy_block_reason(user_id, events, explicit_consent)
        ):
            index.enabled = False
            index.error = blocked_reason
            return index
        eligible_events = [
            event
            for event in events
            if (
                event.user_id == user_id
                and event.sensitivity != SensitivityLevel.TRAUMA
                and evaluate(
                    event,
                    EligibilityPurpose.RECALL,
                    user_id=user_id,
                    repository=self.repository,
                ).eligible
                and (
                    self.outbound_gateway is None
                    or event.verification_status in MODEL_ELIGIBLE_VERIFICATION_STATUSES
                )
            )
        ]
        signatures = {
            event.id: sanitize_external_embedding_text(
                emotion_fallback_signature(event),
                self._person_terms_for_embedding(event),
                strict=self._uses_managed_redaction,
            )
            for event in eligible_events
        }
        if self._uses_managed_redaction:
            signatures = {
                event_id: text if external_embedding_text_is_usable(text) else ""
                for event_id, text in signatures.items()
            }
        needs_fallback = any(
            signatures[event.id] and emotion_signature(event)["unmatched_terms"]
            for event in eligible_events
        )
        fallback_events = eligible_events if needs_fallback else []
        pending: list[EventEmbeddingInput] = []
        operation_inputs: list[EventEmbeddingInput] = []
        for event in fallback_events:
            text = signatures[event.id]
            if not text:
                continue
            content_hash = embedding_cache_hash(
                text,
                dimensions=self.config.dimensions,
                provider=self.config.provider,
                model=self.config.model,
                base_url=self.config.base_url,
            )
            embedding_input = EventEmbeddingInput(
                memory_id=event.id,
                user_id=user_id,
                embedding_type=EMOTION_FALLBACK_EMBEDDING,
                model=self.config.model,
                content_hash=content_hash,
                text=text,
                sensitivity=event.sensitivity,
            )
            operation_inputs.append(embedding_input)
            cached = self.repository.get_embedding(
                user_id=user_id,
                memory_id=event.id,
                embedding_type=EMOTION_FALLBACK_EMBEDDING,
                model=self.config.model,
                content_hash=content_hash,
            )
            if cached is not None:
                index.vectors[event.id] = cached
                continue
            pending.append(embedding_input)
        self._embed_pending(
            pending,
            target=index.vectors,
            audit_user_id=user_id,
            purpose="emotion_fallback_embedding",
            policy_profile=policy_profile,
            operation_id=resolved_operation_id,
            operation_inputs=operation_inputs,
            on_error=lambda message: setattr(index, "error", message),
        )
        return index

    @property
    def _uses_managed_redaction(self) -> bool:
        return self.outbound_gateway is not None or self.privacy_authorizer is not None

    def _policy_profile(self, user_id: str | None) -> OutboundPolicyProfile | None:
        if self.outbound_gateway is None or not user_id:
            return None
        return self.outbound_gateway.policy_profile(
            user_id,
            model_config=self.config,
        )

    def _managed_policy_block_reason(
        self,
        profile: OutboundPolicyProfile | None,
    ) -> str | None:
        if profile is None:
            return "embedding 缺少用户外发策略"
        reasons = profile.blocked_reasons()
        if not self.config.enabled:
            reasons.append("embedding 功能开关未开启")
        if not self.config.network_enabled:
            reasons.append("embedding 网络策略未开启")
        return "；".join(dict.fromkeys(reasons)) or None

    @staticmethod
    def _embedding_item_key(item: EventEmbeddingInput) -> tuple[str, str, str]:
        return (item.user_id, item.memory_id, item.embedding_type)

    @staticmethod
    def _max_embedding_sensitivity(
        items: Iterable[EventEmbeddingInput],
    ) -> SensitivityLevel:
        rank = {
            SensitivityLevel.NORMAL: 0,
            SensitivityLevel.SENSITIVE: 1,
            SensitivityLevel.TRAUMA: 2,
        }
        return max(
            (item.sensitivity for item in items),
            key=lambda value: rank[value],
            default=SensitivityLevel.NORMAL,
        )

    def _renew_embedding_operation_lease(
        self,
        *,
        audit_user_id: str,
        purpose: str,
        operation_id: str,
        operation_snapshot_sha256: str,
        stop_event: threading.Event,
        lease_lost: threading.Event,
    ) -> None:
        interval = max(0.1, DEFAULT_EMBEDDING_OPERATION_LEASE_SECONDS / 3)
        while not stop_event.wait(interval):
            try:
                renewed = self.repository.renew_outbound_operation_snapshot(
                    user_id=audit_user_id,
                    purpose=purpose,
                    operation_id=operation_id,
                    operation_snapshot_sha256=operation_snapshot_sha256,
                )
            except Exception:
                renewed = False
            if not renewed:
                lease_lost.set()
                return

    @staticmethod
    def _operation_snapshot_item(item: EventEmbeddingInput) -> _EmbeddingOperationItem:
        """Keep operation snapshots free of outbound or source text."""

        return _EmbeddingOperationItem(
            memory_id=item.memory_id,
            user_id=item.user_id,
            embedding_type=item.embedding_type,
            model=item.model,
            content_hash=item.content_hash,
            sensitivity=item.sensitivity.value,
        )

    def _operation_snapshot_sha256(
        self,
        *,
        audit_user_id: str,
        purpose: str,
        operation_id: str,
        operation_inputs: Iterable[EventEmbeddingInput],
        policy_profile: OutboundPolicyProfile | None,
    ) -> str:
        items = sorted(
            operation_inputs,
            key=self._embedding_item_key,
        )
        digest_payload = {
            "audit_user_id": audit_user_id,
            "base_url": str(self.config.base_url or "").rstrip("/"),
            "dimensions": self.config.dimensions,
            "items": [
                {
                    "content_hash": item.content_hash,
                    "embedding_type": item.embedding_type,
                    "memory_id": item.memory_id,
                    "model": item.model,
                    "sensitivity": item.sensitivity.value,
                    "user_id": item.user_id,
                }
                for item in items
            ],
            "model": str(self.config.model or ""),
            "operation_id": operation_id,
            "policy_key": policy_profile.policy_key if policy_profile else None,
            "provider": str(self.config.provider or ""),
            "purpose": purpose,
        }
        return signature_hash(
            json.dumps(
                digest_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )

    def _freeze_operation_inputs(
        self,
        *,
        operation_id: str,
        audit_user_id: str,
        purpose: str,
        operation_inputs: list[EventEmbeddingInput],
        pending: list[EventEmbeddingInput],
        policy_profile: OutboundPolicyProfile | None,
    ) -> tuple[EventEmbeddingInput, ...]:
        """Keep retries on the original eligible set and provider policy."""

        key = (audit_user_id, purpose, operation_id)
        current_items = tuple(operation_inputs)
        current_by_key = {
            self._embedding_item_key(item): item for item in current_items
        }
        if len(current_by_key) != len(current_items):
            raise _EmbeddingOperationConflict(
                "embedding 操作包含重复输入",
                operation_id=operation_id,
                code="operation_conflict",
            )
        snapshot = self._operation_snapshots.get(key)
        if (
            not current_items
            and self.outbound_gateway is None
            and snapshot is None
        ):
            return ()
        config_values: dict[str, Any] = {
            "provider": str(self.config.provider or ""),
            "model": str(self.config.model or ""),
            "base_url": str(self.config.base_url or "").rstrip("/"),
            "dimensions": self.config.dimensions,
            "policy_key": policy_profile.policy_key if policy_profile else None,
        }
        snapshot_sha256 = self._operation_snapshot_sha256(
            audit_user_id=audit_user_id,
            purpose=purpose,
            operation_id=operation_id,
            operation_inputs=current_items,
            policy_profile=policy_profile,
        )
        persisted = None
        if self.outbound_gateway is not None:
            persisted = self.repository.ensure_outbound_operation_snapshot(
                user_id=audit_user_id,
                purpose=purpose,
                operation_id=operation_id,
                operation_snapshot_sha256=snapshot_sha256,
                provider=config_values["provider"],
                model=config_values["model"],
                source_count=len({item.memory_id for item in current_items}),
                policy_version=policy_profile.policy_version if policy_profile else "",
                started_at=_utc_now_iso(),
                status="running" if pending else "not_needed",
                completed_at=None if pending else _utc_now_iso(),
                lease_seconds=DEFAULT_EMBEDDING_OPERATION_LEASE_SECONDS,
            )
            if persisted is not None:
                if str(persisted.get("status") or "") == "running":
                    raise _EmbeddingOperationConflict(
                        "embedding 操作正在其他任务中执行，请稍后重试",
                        operation_id=operation_id,
                        code="operation_conflict",
                    )
                if persisted.get("operation_snapshot_sha256") != snapshot_sha256:
                    raise _EmbeddingOperationConflict(
                        "embedding 操作输入或外发策略已变化，请重新开始",
                        operation_id=operation_id,
                        code="input_stale",
                    )
        if snapshot is None:
            snapshot = _EmbeddingOperationSnapshot(
                user_id=audit_user_id,
                purpose=purpose,
                operation_id=operation_id,
                **config_values,
                items=tuple(
                    self._operation_snapshot_item(item) for item in current_items
                ),
            )
            if len(self._operation_snapshots) >= MAX_EMBEDDING_OPERATION_SNAPSHOTS:
                self._operation_snapshots.pop(next(iter(self._operation_snapshots)))
            self._operation_snapshots[key] = snapshot
        else:
            expected_by_key = {
                self._embedding_item_key(item): item for item in snapshot.items
            }
            if (
                snapshot.user_id != audit_user_id
                or snapshot.purpose != purpose
                or snapshot.provider != config_values["provider"]
                or snapshot.model != config_values["model"]
                or snapshot.base_url != config_values["base_url"]
                or snapshot.dimensions != config_values["dimensions"]
                or snapshot.policy_key != config_values["policy_key"]
                or set(expected_by_key) != set(current_by_key)
            ):
                raise _EmbeddingOperationConflict(
                    "embedding 操作输入或外发策略已变化，请重新开始",
                    operation_id=operation_id,
                    code="input_stale",
                )
            for item_key, current in current_by_key.items():
                original = expected_by_key[item_key]
                if (
                    original.content_hash != current.content_hash
                    or original.model != current.model
                    or original.sensitivity != current.sensitivity.value
                ):
                    raise _EmbeddingOperationConflict(
                        "embedding 操作输入或模型配置已变化，请重新开始",
                        operation_id=operation_id,
                        code="input_stale",
                    )

        if not pending:
            return ()
        snapshot_by_key = {
            self._embedding_item_key(item): item for item in snapshot.items
        }
        pending_keys = [self._embedding_item_key(item) for item in pending]
        if any(item_key not in snapshot_by_key for item_key in pending_keys):
            raise _EmbeddingOperationConflict(
                "embedding 重试不能增加新的输入",
                operation_id=operation_id,
                code="operation_conflict",
            )
        return tuple(current_by_key[item_key] for item_key in pending_keys)

    def _write_managed_embedding_audit(
        self,
        *,
        audit_user_id: str,
        purpose: str,
        operation_id: str,
        operation_inputs: tuple[EventEmbeddingInput, ...],
        prepared_batches: list[PreparedOutbound],
        policy_profile: OutboundPolicyProfile | None,
        started_at: str,
        status: str,
        blocked_reason: str | None,
    ) -> None:
        provider = (
            prepared_batches[0].provider
            if prepared_batches
            else policy_profile.provider
            if policy_profile
            else self.config.provider
        )
        model = (
            prepared_batches[0].model
            if prepared_batches
            else policy_profile.model
            if policy_profile
            else self.config.model
        )
        policy_version = policy_profile.policy_version if policy_profile else None
        redactions = sorted(
            {
                redaction
                for prepared in prepared_batches
                for redaction in prepared.redactions
            }
            or {"structured_embedding_projection"}
        )
        digest_payload = {
            "base_url": str(self.config.base_url or "").rstrip("/"),
            "dimensions": self.config.dimensions,
            "items": [
                {
                    "content_hash": item.content_hash,
                    "embedding_type": item.embedding_type,
                    "memory_id": item.memory_id,
                    "model": item.model,
                    "sensitivity": item.sensitivity.value,
                    "user_id": item.user_id,
                }
                for item in sorted(operation_inputs, key=self._embedding_item_key)
            ],
            "model": model,
            "operation_id": operation_id,
            "policy_version": policy_version,
            "provider": provider,
            "purpose": purpose,
        }
        operation_snapshot_sha256 = self._operation_snapshot_sha256(
            audit_user_id=audit_user_id,
            purpose=purpose,
            operation_id=operation_id,
            operation_inputs=operation_inputs,
            policy_profile=policy_profile,
        )
        self.repository.write_outbound_audit(
            user_id=audit_user_id,
            purpose=purpose,
            payload_sha256=signature_hash(
                json.dumps(
                    digest_payload,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            ),
            redactions=redactions,
            approved=status == "succeeded",
            blocked_reason=blocked_reason[:300] if blocked_reason else None,
            provider=provider,
            model=model,
            source_count=len({item.memory_id for item in operation_inputs}),
            policy_version=policy_version,
            status=status,
            started_at=started_at,
            completed_at=_utc_now_iso(),
            operation_id=operation_id,
            operation_snapshot_sha256=operation_snapshot_sha256,
        )

    def _privacy_block_reason(
        self,
        user_id: str,
        events: list[EventMemory],
        explicit_consent: bool,
    ) -> str | None:
        """Apply the app-owned per-user outbound policy before networking."""

        if self.privacy_authorizer is None:
            # Direct callers may provide their own explicit privacy boundary;
            # this preserves the low-level service's backwards compatibility.
            return None
        sensitivity = SensitivityLevel.NORMAL
        if any(event.sensitivity == SensitivityLevel.TRAUMA for event in events):
            sensitivity = SensitivityLevel.TRAUMA
        elif any(event.sensitivity == SensitivityLevel.SENSITIVE for event in events):
            sensitivity = SensitivityLevel.SENSITIVE
        allowed, reason = self.privacy_authorizer(user_id, sensitivity, explicit_consent)
        if allowed:
            return None
        blocked_reason = reason or "外部 embedding 未通过本地隐私策略"
        self.repository.write_outbound_audit(
            user_id=user_id,
            purpose="embedding_privacy_gate",
            payload_sha256=signature_hash(
                f"blocked\n{user_id}\n{sensitivity.value}\n{explicit_consent}"
            ),
            redactions=["no_raw_text_logged"],
            approved=False,
            blocked_reason=blocked_reason[:300],
        )
        return blocked_reason

    def _embed_pending(
        self,
        pending: list[EventEmbeddingInput],
        *,
        target: dict[str, list[float]],
        audit_user_id: str,
        purpose: str,
        policy_profile: OutboundPolicyProfile | None,
        operation_id: str,
        operation_inputs: list[EventEmbeddingInput],
        on_error,
    ) -> None:
        managed = self.outbound_gateway is not None
        if self.config.connected and self.require_outbound_gateway and not managed:
            on_error(OUTBOUND_GATEWAY_REQUIRED_REASON)
            return
        try:
            frozen_pending = self._freeze_operation_inputs(
                operation_id=operation_id,
                audit_user_id=audit_user_id,
                purpose=purpose,
                operation_inputs=operation_inputs,
                pending=pending,
                policy_profile=policy_profile,
            )
        except _EmbeddingOperationConflict as exc:
            raise exc
        pending = list(frozen_pending)
        if not pending:
            return
        last_payload_hash = hashlib.sha256(f"no_{purpose}_payload".encode("ascii")).hexdigest()
        started_at = _utc_now_iso()
        operation_snapshot_sha256 = (
            self._operation_snapshot_sha256(
                audit_user_id=audit_user_id,
                purpose=purpose,
                operation_id=operation_id,
                operation_inputs=operation_inputs,
                policy_profile=policy_profile,
            )
            if managed
            else None
        )
        lease_stop = threading.Event()
        lease_lost = threading.Event()
        lease_thread: threading.Thread | None = None
        if managed:
            assert operation_snapshot_sha256 is not None
            lease_thread = threading.Thread(
                target=self._renew_embedding_operation_lease,
                kwargs={
                    "audit_user_id": audit_user_id,
                    "purpose": purpose,
                    "operation_id": operation_id,
                    "operation_snapshot_sha256": operation_snapshot_sha256,
                    "stop_event": lease_stop,
                    "lease_lost": lease_lost,
                },
                name=f"embedding-lease-{operation_id[:12]}",
                daemon=True,
            )
            lease_thread.start()
        completed_batches = 0
        prepared_batches: list[PreparedOutbound] = []
        try:
            for start in range(0, len(pending), self.config.batch_size):
                batch = pending[start : start + self.config.batch_size]
                payload_hash = hashlib.sha256("\n".join(item.content_hash for item in batch).encode("ascii")).hexdigest()
                last_payload_hash = payload_hash
                if managed and lease_lost.is_set():
                    raise _EmbeddingOperationConflict(
                        "embedding 操作租约已失效，请重新开始",
                        operation_id=operation_id,
                        code="operation_conflict",
                    )
                if managed:
                    prepared = self.outbound_gateway.prepare_embedding(
                        audit_user_id,
                        [item.text for item in batch],
                        sensitivity=self._max_embedding_sensitivity(batch),
                        purpose=purpose,
                        source_ids=[item.memory_id for item in batch],
                        model_config=self.config,
                        policy_profile=policy_profile,
                    )
                    prepared_batches.append(prepared)
                    vectors = self.outbound_gateway._send_prepared_embedding(
                        prepared,
                        embedding_client=self.client,
                        model_config=self.config,
                        audit=False,
                    )
                else:
                    vectors = self.client.embed([item.text for item in batch], self.config)
                if managed and lease_lost.is_set():
                    raise _EmbeddingOperationConflict(
                        "embedding 操作租约已失效，请重新开始",
                        operation_id=operation_id,
                        code="operation_conflict",
                    )
                if len(vectors) != len(batch):
                    raise RuntimeError("embedding provider 返回数量不匹配")
                for item, vector in zip(batch, vectors, strict=True):
                    self.repository.save_embedding(
                        user_id=item.user_id,
                        memory_id=item.memory_id,
                        embedding_type=item.embedding_type,
                        model=item.model,
                        dimensions=len(vector),
                        content_hash=item.content_hash,
                        vector=vector,
                    )
                    target[item.memory_id] = vector
                completed_batches += 1
                if not managed:
                    self.repository.write_outbound_audit(
                        user_id=audit_user_id,
                        purpose=purpose,
                        payload_sha256=payload_hash,
                        redactions=["structured_signature_only"],
                        approved=True,
                        blocked_reason=None,
                    )
            if managed:
                assert operation_snapshot_sha256 is not None
                if not self.repository.renew_outbound_operation_snapshot(
                    user_id=audit_user_id,
                    purpose=purpose,
                    operation_id=operation_id,
                    operation_snapshot_sha256=operation_snapshot_sha256,
                ):
                    raise _EmbeddingOperationConflict(
                        "embedding 操作租约已失效，请重新开始",
                        operation_id=operation_id,
                        code="operation_conflict",
                    )
                self._write_managed_embedding_audit(
                    audit_user_id=audit_user_id,
                    purpose=purpose,
                    operation_id=operation_id,
                    operation_inputs=tuple(operation_inputs),
                    prepared_batches=prepared_batches,
                    policy_profile=policy_profile,
                    started_at=started_at,
                    status="succeeded",
                    blocked_reason=None,
                )
        except _EmbeddingOperationConflict:
            raise
        except NetworkPolicyError:
            if managed:
                self._write_managed_embedding_audit(
                    audit_user_id=audit_user_id,
                    purpose=purpose,
                    operation_id=operation_id,
                    operation_inputs=tuple(operation_inputs),
                    prepared_batches=prepared_batches,
                    policy_profile=policy_profile,
                    started_at=started_at,
                    status="partial" if completed_batches else "failed",
                    blocked_reason="network_policy_blocked",
                )
            raise
        except OutboundPolicyError as exc:
            on_error(str(exc))
            if managed:
                self._write_managed_embedding_audit(
                    audit_user_id=audit_user_id,
                    purpose=purpose,
                    operation_id=operation_id,
                    operation_inputs=tuple(operation_inputs),
                    prepared_batches=prepared_batches,
                    policy_profile=policy_profile,
                    started_at=started_at,
                    status="partial" if completed_batches else "blocked",
                    blocked_reason=str(exc),
                )
        except RuntimeError as exc:
            on_error(str(exc))
            if managed:
                self._write_managed_embedding_audit(
                    audit_user_id=audit_user_id,
                    purpose=purpose,
                    operation_id=operation_id,
                    operation_inputs=tuple(operation_inputs),
                    prepared_batches=prepared_batches,
                    policy_profile=policy_profile,
                    started_at=started_at,
                    status="partial" if completed_batches else "failed",
                    blocked_reason="model_call_failed",
                )
            else:
                self.repository.write_outbound_audit(
                    user_id=audit_user_id,
                    purpose=purpose,
                    payload_sha256=last_payload_hash,
                    redactions=["no_raw_text_logged"],
                    approved=False,
                    blocked_reason=str(exc)[:300],
                )
        except Exception as exc:
            on_error(str(exc))
            if managed:
                self._write_managed_embedding_audit(
                    audit_user_id=audit_user_id,
                    purpose=purpose,
                    operation_id=operation_id,
                    operation_inputs=tuple(operation_inputs),
                    prepared_batches=prepared_batches,
                    policy_profile=policy_profile,
                    started_at=started_at,
                    status="partial" if completed_batches else "failed",
                    blocked_reason="model_call_failed",
                )
        finally:
            if lease_thread is not None:
                lease_stop.set()
                lease_thread.join(timeout=max(1.0, DEFAULT_EMBEDDING_OPERATION_LEASE_SECONDS / 2))


def emotion_signature(event: EventMemory) -> dict[str, object]:
    raw_terms = [str(term).strip() for term in [*event.emotion_basic, *event.emotion_actual] if str(term).strip()]
    text = " ".join([*raw_terms, event.body_sense or "", event.thoughts or ""])
    lexicon = emotion_family_lexicon()
    families = sorted(
        family
        for family, words in lexicon.items()
        if any(word in text for word in words)
    )
    reference_terms = list(matched_reference_emotion_terms(text))
    known_terms = {term for words in lexicon.values() for term in words} | set(reference_terms)
    unmatched_terms = [
        term for term in raw_terms if not any(known and known in term for known in known_terms)
    ]
    negative = len(set(families) - {"calm", "joy"})
    positive = len(set(families) & {"calm", "joy"})
    valence = _clamp((positive - negative) / max(positive + negative, 1))
    arousal = 0.7 if set(families) & {"anxiety", "anger"} else 0.3
    if "calm" in families:
        arousal = 0.15
    dominance = 0.25 if set(families) & {"shame", "sadness", "helplessness", "anxiety"} else 0.55
    if "calm" in families or "joy" in families:
        dominance = max(dominance, 0.7)
    return {
        "families": families,
        "reference_terms": reference_terms,
        "raw_terms": raw_terms,
        "unmatched_terms": unmatched_terms,
        "valence": round(valence, 3),
        "arousal": arousal,
        "dominance": dominance,
        "intensity": event.emotion_intensity or 3,
    }


def emotion_fallback_signature(event: EventMemory) -> str:
    signature = emotion_signature(event)
    raw_terms = signature["raw_terms"]
    if not raw_terms:
        return ""
    return "\n".join(
        part
        for part in (
            f"原始情绪：{'、'.join(raw_terms)}",
            f"身体感受：{event.body_sense}" if event.body_sense else "",
        )
        if part
    )


def emotion_signature_similarity(
    left: EventMemory,
    right: EventMemory,
    *,
    semantic_fallback_score: float | None = None,
) -> float:
    a = emotion_signature(left)
    b = emotion_signature(right)
    left_families = set(a["families"])
    right_families = set(b["families"])
    left_terms = set(a["reference_terms"])
    right_terms = set(b["reference_terms"])
    family_score = (
        len(left_families & right_families) / len(left_families | right_families)
        if left_families and right_families
        else 0.5 if not left_families and not right_families else 0.0
    )
    reference_score = (
        len(left_terms & right_terms) / len(left_terms | right_terms)
        if left_terms and right_terms
        else 0.5 if not left_terms and not right_terms else 0.0
    )
    numeric = [
        1 - abs(float(a[key]) - float(b[key])) / (4 if key == "intensity" else 2)
        for key in ("valence", "arousal", "dominance", "intensity")
    ]
    rule_score = _clamp(
        family_score * 0.45
        + reference_score * 0.20
        + sum(numeric) / len(numeric) * 0.35,
        0.0,
        1.0,
    )
    has_unmatched = bool(a["unmatched_terms"] or b["unmatched_terms"])
    if has_unmatched and semantic_fallback_score is not None:
        return _clamp(rule_score * 0.55 + semantic_fallback_score * 0.45, 0.0, 1.0)
    return rule_score


def cosine_similarity(left: list[float], right: list[float]) -> float:
    if not left or len(left) != len(right):
        raise ValueError("cosine similarity 需要等长非空向量")
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if not left_norm or not right_norm:
        return 0.0
    return _clamp(dot / (left_norm * right_norm), -1.0, 1.0)


def _parse_bool(value: str | None) -> bool:
    return bool(value and value.strip().lower() in {"1", "true", "yes", "on"})


def _parse_int(value: str | None, default: int) -> int:
    try:
        return int(value) if value else default
    except ValueError:
        return default


def _parse_optional_int(value: str | None, default: int | None) -> int | None:
    if value is not None and not value.strip():
        return None
    return _parse_int(value, default or 0) or None


def _parse_float(value: str | None, default: float) -> float:
    try:
        return float(value) if value else default
    except ValueError:
        return default


def _clamp(value: float, minimum: float = -1.0, maximum: float = 1.0) -> float:
    return min(max(value, minimum), maximum)
