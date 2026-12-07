"""Deep application workflow for the local simulation workbench.

The HTTP adapter should not need to know how runtime policy, retrieval, safety,
or model calls are combined.  This module keeps that policy behind a small
workflow interface and accepts the two effects that can vary in tests or in a
different local adapter.
"""

from __future__ import annotations

from typing import Any, Protocol

from .chat_strategy import run_simulation_turn
from .enums import SensitivityLevel
from .model_config import ModelConfig
from .outbound_gateway import OutboundGateway
from .simulation import default_rules


class RuntimeCapabilitiesPort(Protocol):
    """The local policy adapter used before a simulation turn is executed."""

    def __call__(
        self,
        user_id: str,
        *,
        sensitivity: SensitivityLevel | str = SensitivityLevel.NORMAL,
        explicit_consent: bool = False,
        enforce_per_request_consent: bool = True,
        event_ids: list[str] | None = None,
    ) -> dict[str, Any]: ...


class ChatCompletionPort(Protocol):
    """A model adapter; tests can provide a deterministic in-memory callable."""

    def __call__(
        self,
        model_config: ModelConfig,
        messages: list[dict[str, str]],
    ) -> dict[str, Any]: ...


class SimulationWorkflow:
    """Own simulation policy while keeping storage and effects at explicit seams.

    Its public interface is deliberately limited to the three operations the
    product exposes: inspect the rule snapshot, preview a turn, and run a chat
    turn.  Runtime policy and model completion are injected adapters rather
    than rediscovered by HTTP or by callers.
    """

    def __init__(
        self,
        repository: Any,
        *,
        runtime_capabilities: RuntimeCapabilitiesPort,
        chat_completion: ChatCompletionPort,
        outbound_gateway: OutboundGateway | None = None,
    ) -> None:
        self._repository = repository
        self._runtime_capabilities = runtime_capabilities
        self._chat_completion = chat_completion
        self._outbound_gateway = outbound_gateway

    def rules(self) -> dict[str, Any]:
        """Return a fresh rules snapshot; workbench edits never persist it."""

        return {"version": "0.1.0", "rules": default_rules()}

    def preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        payload = dict(payload)
        payload["_runtime_capabilities"] = self._runtime_capabilities(
            str(payload.get("user_id") or "local-user"),
            sensitivity=(
                SensitivityLevel.SENSITIVE
                if payload.get("include_trauma")
                else SensitivityLevel.NORMAL
            ),
            explicit_consent=False,
            enforce_per_request_consent=False,
            event_ids=(
                [str(payload.get("current_event_id"))]
                if payload.get("current_event_id")
                else []
            ),
        )
        return run_simulation_turn(
            self._repository,
            payload,
            call_model=False,
        )

    def chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        payload = dict(payload)
        event_ids = (
            [str(payload.get("current_event_id"))]
            if payload.get("current_event_id")
            else []
        )
        payload["_runtime_capabilities"] = self._runtime_capabilities(
            str(payload.get("user_id") or "local-user"),
            sensitivity=(
                SensitivityLevel.TRAUMA
                if payload.get("include_trauma")
                else SensitivityLevel.NORMAL
            ),
            explicit_consent=False,
            enforce_per_request_consent=False,
            event_ids=event_ids,
        )
        return run_simulation_turn(
            self._repository,
            payload,
            call_model=True,
            chat_completion=self._chat_completion,
            outbound_gateway=self._outbound_gateway,
            outbound_sensitivity=(
                SensitivityLevel.TRAUMA
                if payload.get("include_trauma")
                else SensitivityLevel.NORMAL
            ),
            outbound_source_ids=event_ids,
        )
