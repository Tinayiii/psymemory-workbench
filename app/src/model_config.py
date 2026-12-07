"""Safe model configuration helpers.

This module reads model settings and persists validated local configuration.
It never returns raw tokens in public-facing metadata.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, replace
from typing import Any
from urllib.parse import urlsplit

from .env_loader import load_local_env, set_local_env_value, set_local_env_values


DEFAULT_PROVIDER = "siliconflow"
DEFAULT_BASE_URL = "https://api.siliconflow.cn/v1"
DEFAULT_MODEL = "deepseek-ai/DeepSeek-V3.2"
DEFAULT_EXTRACTION_MODEL = "deepseek-ai/DeepSeek-V4.1-Flash"
DEFAULT_PATTERN_SEMANTIC_MODEL = "zai-org/GLM-5.3-Flash"
DEFAULT_TOKEN_ENV = "PSY_SILICONFLOW_API_KEY"


@dataclass(frozen=True)
class ModelConfig:
    provider: str
    model: str
    base_url: str
    api_key_env: str
    api_key_present: bool
    enabled: bool
    network_enabled: bool
    enable_thinking: bool
    max_tokens: int | None
    temperature: float | None
    top_p: float | None
    last_probe_status: str = "unknown"
    last_probe_at: str | None = None

    @property
    def configured(self) -> bool:
        """Whether the provider settings are present, without implying consent."""

        return self.enabled and self.api_key_present

    @property
    def connected(self) -> bool:
        return self.enabled and self.network_enabled and self.api_key_present

    def public_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("api_key_env", None)
        data.pop("api_key_present", None)
        data["configured"] = self.configured
        data["connected"] = self.connected
        data["json_mode_supported"] = self.json_mode_supported
        return data

    @property
    def json_mode_supported(self) -> bool:
        provider = self.provider.strip().lower()
        model = self.model.strip().lower()
        if provider == "siliconflow":
            return not (
                "deepseek-r1" in model
                or "deepseek-v3" in model
            )
        return True

    def openai_compatible_kwargs(self) -> dict[str, Any]:
        api_key = _read_api_key(self.api_key_env)
        if not api_key:
            raise RuntimeError(
                f"未找到模型密钥，请先设置环境变量 {self.api_key_env}"
            )
        return {
            "api_key": api_key,
            "base_url": self.base_url,
        }

    def chat_completions_payload(
        self,
        messages: list[dict[str, str]],
        *,
        stream: bool = False,
        json_mode: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": stream,
        }
        if json_mode and self.json_mode_supported:
            payload["response_format"] = {"type": "json_object"}
        if self.max_tokens is not None:
            payload["max_tokens"] = self.max_tokens
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.top_p is not None:
            payload["top_p"] = self.top_p
        if self.provider.strip().lower() == "siliconflow":
            payload["enable_thinking"] = self.enable_thinking
        elif self.enable_thinking:
            payload["enable_thinking"] = True
        return payload


def load_model_config() -> ModelConfig:
    load_local_env()
    provider = os.getenv("PSY_LLM_PROVIDER", DEFAULT_PROVIDER).strip() or DEFAULT_PROVIDER
    stored_model = os.getenv("PSY_LLM_MODEL", DEFAULT_MODEL).strip()
    model = stored_model or _first_nonblank_env("PSY_EXTRACTION_LLM_MODEL") or DEFAULT_MODEL
    base_url = _normalize_base_url(
        os.getenv("PSY_LLM_BASE_URL", DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
    )
    api_key_env = os.getenv("PSY_LLM_API_KEY_ENV", DEFAULT_TOKEN_ENV).strip() or DEFAULT_TOKEN_ENV
    enabled = _parse_bool(os.getenv("PSY_MODEL_ENABLED"), default=False)
    network_enabled = _parse_bool(os.getenv("PSY_NETWORK_ENABLED"), default=False)
    enable_thinking = _parse_bool(os.getenv("PSY_LLM_ENABLE_THINKING"), default=True)
    return ModelConfig(
        provider=provider,
        model=model,
        base_url=base_url.rstrip("/"),
        api_key_env=api_key_env,
        api_key_present=bool(_read_api_key(api_key_env)),
        enabled=enabled,
        network_enabled=network_enabled,
        enable_thinking=enable_thinking,
        max_tokens=_parse_int(os.getenv("PSY_LLM_MAX_TOKENS")),
        temperature=_parse_float(os.getenv("PSY_LLM_TEMPERATURE")),
        top_p=_parse_float(os.getenv("PSY_LLM_TOP_P")),
    )


def load_extraction_model_config() -> ModelConfig:
    """Load the event-extraction model without changing other model stages.

    A stage-specific setting wins.  Existing deployments that only define the
    historical global setting keep that behavior, while a fresh environment
    receives the model configuration frozen by the extraction evaluation.
    """

    return _load_stage_model_config(
        model_env="PSY_EXTRACTION_LLM_MODEL",
        thinking_env="PSY_EXTRACTION_LLM_ENABLE_THINKING",
        default_model=DEFAULT_EXTRACTION_MODEL,
        default_enable_thinking=True,
    )


def load_pattern_semantic_model_config() -> ModelConfig:
    """Load the model used only for semantic same-pattern adjudication."""

    return _load_stage_model_config(
        model_env="PSY_PATTERN_SEMANTIC_LLM_MODEL",
        thinking_env="PSY_PATTERN_SEMANTIC_LLM_ENABLE_THINKING",
        default_model=DEFAULT_PATTERN_SEMANTIC_MODEL,
        default_enable_thinking=False,
    )


def pattern_semantic_enabled() -> bool:
    load_local_env()
    return _parse_bool(os.getenv("PSY_PATTERN_SEMANTIC_ENABLED"), default=False)


def _load_stage_model_config(
    *,
    model_env: str,
    thinking_env: str,
    default_model: str,
    default_enable_thinking: bool,
) -> ModelConfig:
    load_local_env()
    shared = load_model_config()
    model = _first_nonblank_env(
        model_env,
        "PSY_LLM_MODEL",
    ) or default_model
    thinking_value = _first_nonblank_env(
        thinking_env,
        "PSY_LLM_ENABLE_THINKING",
    )
    enable_thinking = (
        _parse_bool(thinking_value, default=default_enable_thinking)
        if thinking_value is not None
        else default_enable_thinking
    )
    return replace(
        shared,
        model=model,
        enable_thinking=enable_thinking,
    )


def _first_nonblank_env(*names: str) -> str | None:
    for name in names:
        value = os.getenv(name)
        if value is not None and value.strip():
            return value.strip()
    return None


def update_model_preferences(
    *,
    enable_thinking: bool | None = None,
) -> ModelConfig:
    load_local_env()
    if enable_thinking is not None:
        set_local_env_value(
            "PSY_LLM_ENABLE_THINKING",
            "true" if enable_thinking else "false",
        )
    return load_model_config()


def model_settings_snapshot() -> dict[str, Any]:
    from .embeddings import load_embedding_config

    shared = load_model_config()
    embedding = load_embedding_config()
    return {
        "model": shared.public_dict(),
        "model_override": _first_nonblank_env("PSY_LLM_MODEL"),
        "extraction_model": load_extraction_model_config().public_dict(),
        "pattern_semantic_model": load_pattern_semantic_model_config().public_dict(),
        "pattern_semantic_model_override": _first_nonblank_env("PSY_PATTERN_SEMANTIC_LLM_MODEL"),
        "pattern_semantic_enabled": pattern_semantic_enabled(),
        "embedding": {
            "enabled": embedding.enabled,
            "model": embedding.model,
            "dimensions": embedding.dimensions,
        },
        "has_api_key": shared.api_key_present,
    }


def model_settings_changes(payload: dict[str, Any]) -> dict[str, str]:
    """Validate draft settings without changing the environment or the settings file."""
    fields = {
        "provider": "PSY_LLM_PROVIDER", "base_url": "PSY_LLM_BASE_URL",
        "model": "PSY_LLM_MODEL", "extraction_model": "PSY_EXTRACTION_LLM_MODEL",
        "pattern_semantic_model": "PSY_PATTERN_SEMANTIC_LLM_MODEL",
        "embedding_model": "PSY_EMBEDDING_MODEL",
        "api_key": "PSY_SILICONFLOW_API_KEY",
    }
    changes: dict[str, str] = {}
    for field, key in fields.items():
        if field not in payload:
            continue
        value = payload[field]
        if not isinstance(value, str) or any(c in value for c in '\r\n\x00'):
            raise ValueError(f"{field} 格式无效")
        value = value.strip()
        if field == "api_key" and not value:
            continue  # A blank password input preserves the stored credential.
        if (not value and field not in {"model", "pattern_semantic_model"}
                or len(value) > (4096 if field == "api_key" else 1000)):
            raise ValueError(f"{field} 不能为空或过长")
        if field == "base_url":
            parsed = urlsplit(value)
            if (parsed.scheme not in {"https", "http"} or not parsed.hostname
                    or parsed.username or parsed.password or parsed.query or parsed.fragment):
                raise ValueError("模型接口须为不含凭据和查询参数的 HTTP(S) 地址")
            value = _normalize_base_url(value).rstrip("/")
        changes[key] = value
    toggles = {
        "enabled": "PSY_MODEL_ENABLED",
        "network_enabled": "PSY_NETWORK_ENABLED",
        "enable_thinking": "PSY_LLM_ENABLE_THINKING",
        "extraction_enable_thinking": "PSY_EXTRACTION_LLM_ENABLE_THINKING",
        "pattern_semantic_enable_thinking": "PSY_PATTERN_SEMANTIC_LLM_ENABLE_THINKING",
        "pattern_semantic_enabled": "PSY_PATTERN_SEMANTIC_ENABLED",
        "embedding_enabled": "PSY_EMBEDDING_ENABLED",
    }
    for field, key in toggles.items():
        if field in payload:
            if type(payload[field]) is not bool:
                raise ValueError(f"{field} 必须是开关值")
            changes[key] = "true" if payload[field] else "false"
    if "embedding_dimensions" in payload:
        dimensions = payload["embedding_dimensions"]
        if dimensions is not None and (type(dimensions) is not int or dimensions < 1):
            raise ValueError("向量维度须为正整数，留空则使用服务商默认值")
        changes["PSY_EMBEDDING_DIMENSIONS"] = "" if dimensions is None else str(dimensions)
    return changes


def save_model_settings(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate the whole form before saving; never return or echo a credential."""
    load_local_env()
    changes = model_settings_changes(payload)
    if not changes:
        raise ValueError("请填写模型配置")
    pattern_model = changes.get(
        "PSY_PATTERN_SEMANTIC_LLM_MODEL", os.getenv("PSY_PATTERN_SEMANTIC_LLM_MODEL", "")
    )
    if changes.get("PSY_PATTERN_SEMANTIC_ENABLED") == "true" and not pattern_model.strip():
        raise ValueError("开启模式语义比较前请填写模式提取模型")
    if changes.get("PSY_PATTERN_SEMANTIC_LLM_MODEL") == "":
        changes["PSY_PATTERN_SEMANTIC_ENABLED"] = "false"
    if "PSY_SILICONFLOW_API_KEY" in changes:
        changes["PSY_LLM_API_KEY_ENV"] = "PSY_SILICONFLOW_API_KEY"
    set_local_env_values(changes)
    return model_settings_snapshot()


def _read_api_key(env_name: str) -> str | None:
    return os.getenv(env_name) or (
        os.getenv("SILICONFLOW_API_KEY") if env_name == DEFAULT_TOKEN_ENV else None
    )


def _normalize_base_url(value: str) -> str:
    return value.replace("api.siliconflows.cn", "api.siliconflow.cn")


def _parse_bool(value: str | None, *, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None) -> int | None:
    if value is None or not value.strip():
        return None
    return int(value.strip())


def _parse_float(value: str | None) -> float | None:
    if value is None or not value.strip():
        return None
    return float(value.strip())
