"""Runtime boundary for outbound network calls."""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlparse


class NetworkPolicyError(RuntimeError):
    """Raised when a test attempts to connect to an external target."""


_LIVE_MODEL_CALLS = 0
_LIVE_MODEL_TOKENS = 0
_TEST_MODE_ACTIVE = False
_LIVE_MODEL_TEST_ACTIVE = False
_LIVE_MODEL_TIMEOUT_SECONDS = 30


@dataclass(frozen=True, slots=True)
class _LiveModelBudget:
    max_calls: int
    max_tokens: int
    allowed_inputs: frozenset[str]


_LIVE_MODEL_BUDGET: _LiveModelBudget | None = None


def assert_real_adapter_allowed(*, purpose: str) -> None:
    """Reject real provider adapters during deterministic pytest runs."""

    if _test_mode_enabled() and not _live_model_run_enabled():
        raise NetworkPolicyError(f"测试模式禁止调用真实适配器: purpose={purpose}")


def assert_network_target_allowed(
    target: object,
    *,
    purpose: str = "network request",
) -> None:
    """Reject external targets while deterministic pytest mode is active."""

    if not _test_mode_enabled() or _live_model_run_enabled():
        return
    host = _target_host(target)
    if _is_loopback_host(host):
        return
    raise NetworkPolicyError(
        f"测试模式禁止访问外部网络: purpose={purpose}; host={host or '<unknown>'}"
    )


def _set_test_mode_active(active: bool) -> None:
    global _TEST_MODE_ACTIVE
    _TEST_MODE_ACTIVE = active


def _set_live_model_test_active(active: bool) -> None:
    """Set the in-process marker used by the pytest plugin, not user env."""

    global _LIVE_MODEL_TEST_ACTIVE
    _LIVE_MODEL_TEST_ACTIVE = active


def _set_live_model_budget(
    *,
    max_calls: int,
    max_tokens: int,
    allowed_inputs: Iterable[str],
) -> None:
    global _LIVE_MODEL_BUDGET
    _LIVE_MODEL_BUDGET = _LiveModelBudget(
        max_calls=max(0, max_calls),
        max_tokens=max(0, max_tokens),
        allowed_inputs=frozenset(value for value in allowed_inputs if value),
    )
    reset_live_model_budget()


def _clear_live_model_budget() -> None:
    global _LIVE_MODEL_BUDGET
    _LIVE_MODEL_BUDGET = None
    reset_live_model_budget()


def reset_live_model_budget() -> None:
    """Reset the per-test live-model budget counters."""

    global _LIVE_MODEL_CALLS, _LIVE_MODEL_TOKENS
    _LIVE_MODEL_CALLS = 0
    _LIVE_MODEL_TOKENS = 0


def live_model_output_token_limit(
    configured: int | None,
    *,
    input_tokens: int,
) -> int | None:
    """Return a hard output cap that fits the current marked-test budget."""

    if not _live_model_run_enabled():
        return configured
    budget = _require_live_model_budget()
    max_tokens = budget.max_tokens
    remaining = max_tokens - _LIVE_MODEL_TOKENS - max(0, input_tokens)
    if remaining <= 0:
        raise NetworkPolicyError("live_model没有剩余token预算")
    if configured is None:
        return remaining
    return min(max(0, configured), remaining)


def live_model_timeout_seconds(configured: float) -> float:
    """Cap marked live requests without changing production timeouts."""

    if not _live_model_run_enabled():
        return configured
    return min(max(1.0, configured), float(_LIVE_MODEL_TIMEOUT_SECONDS))


def assert_live_model_request_allowed(
    inputs: Iterable[str],
    *,
    estimated_tokens: int,
    requested_output_tokens: int = 0,
    purpose: str,
) -> None:
    """Enforce fixed synthetic inputs and a bounded marked-test request."""

    if not _live_model_run_enabled():
        return

    budget = _require_live_model_budget()
    allowed_inputs = budget.allowed_inputs
    normalized_inputs = [str(value) for value in inputs]
    if not normalized_inputs or any(value not in allowed_inputs for value in normalized_inputs):
        raise NetworkPolicyError(
            f"live_model只允许固定合成输入: purpose={purpose}"
        )

    max_calls = budget.max_calls
    max_tokens = budget.max_tokens
    if (
        estimated_tokens < 0
        or requested_output_tokens < 0
        or requested_output_tokens > max_tokens
    ):
        raise NetworkPolicyError(
            f"live_model超过token预算: purpose={purpose}; estimated={estimated_tokens}; "
            f"requested_output={requested_output_tokens}; max={max_tokens}"
        )

    global _LIVE_MODEL_CALLS, _LIVE_MODEL_TOKENS
    if _LIVE_MODEL_CALLS >= max_calls:
        raise NetworkPolicyError(
            f"live_model超过调用预算: purpose={purpose}; max_calls={max_calls}"
        )
    request_tokens = estimated_tokens + requested_output_tokens
    if _LIVE_MODEL_TOKENS + request_tokens > max_tokens:
        raise NetworkPolicyError(
            f"live_model超过累计token预算: purpose={purpose}; max_tokens={max_tokens}"
        )
    _LIVE_MODEL_CALLS += 1
    _LIVE_MODEL_TOKENS += request_tokens


def _test_mode_enabled() -> bool:
    return _TEST_MODE_ACTIVE


def _live_model_run_enabled() -> bool:
    return (
        _parse_bool(os.getenv("RUN_LIVE_MODEL_TESTS"), default=False)
        and _LIVE_MODEL_TEST_ACTIVE
    )


def _require_live_model_budget() -> _LiveModelBudget:
    if _LIVE_MODEL_BUDGET is None:
        raise NetworkPolicyError("live_model必须声明live_model_budget fixture")
    return _LIVE_MODEL_BUDGET


def _target_host(target: object) -> str:
    if isinstance(target, tuple) and target:
        target = target[0]
    full_url = getattr(target, "full_url", None)
    if isinstance(full_url, str):
        target = full_url
    if not isinstance(target, str):
        return ""
    value = target.strip()
    parsed = urlparse(value)
    return (parsed.hostname or value).strip().strip("[]").rstrip(".").lower()


def _is_loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _parse_bool(value: str | None, *, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}
