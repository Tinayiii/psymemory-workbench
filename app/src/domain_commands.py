"""Stable contracts for idempotent domain commands."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class CommandStatus(StrEnum):
    APPLIED = "applied"
    REPLAYED = "replayed"
    CONFLICT = "conflict"
    NEEDS_INPUT = "needs_input"
    ACCEPTED = "accepted"


class DomainCommandError(ValueError):
    """A domain failure with a stable adapter-facing code."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.details = details
        self.receipt: CommandReceipt | None = None


class DomainNotFoundError(DomainCommandError):
    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="not_found")


class DomainStateConflict(DomainCommandError):
    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="invalid_state")


class DomainRevisionConflict(DomainCommandError):
    def __init__(
        self,
        message: str = "内容已被其他页面修改，请刷新后重试",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, error_code="revision_conflict", details=details)


class DomainIdempotencyConflict(DomainCommandError):
    def __init__(self, message: str = "相同命令标识对应了不同的操作内容") -> None:
        super().__init__(message, error_code="idempotency_conflict")


class DomainCursorStaleConflict(DomainCommandError):
    def __init__(self, message: str = "审核队列已经变化，请从第一页重新读取") -> None:
        super().__init__(message, error_code="cursor_stale")


@dataclass(frozen=True, slots=True)
class CommandReceipt:
    command_id: str
    status: CommandStatus
    entity_revision: str
    store_id: str
    invalidations: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    operation_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "command_id": self.command_id,
            "status": self.status.value,
            "entity_revision": self.entity_revision,
            "store_id": self.store_id,
            "invalidations": [dict(item) for item in self.invalidations],
            "operation_id": self.operation_id,
        }


def canonical_command_content(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def command_fingerprint(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_command_content(payload).encode("utf-8")).hexdigest()


def entity_revision(node: Any) -> str:
    """Hash business state while ignoring storage maintenance timestamps."""

    payload = node.model_dump(mode="json")
    payload.pop("created_at", None)
    payload.pop("updated_at", None)
    return hashlib.sha256(canonical_command_content(payload).encode("utf-8")).hexdigest()
