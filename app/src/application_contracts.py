"""Small contracts shared by local adapters and workflow modules."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from .review_contracts import review_projection
from .domain_commands import DomainStateConflict, entity_revision


class ApiValidationError(ValueError):
    """Validation failure with a stable field-level API contract."""

    def __init__(
        self,
        message: str,
        *,
        field: str | None = None,
        code: str = "invalid_input",
    ) -> None:
        super().__init__(message)
        self.field = field
        self.code = code


def required_text(
    payload: dict[str, Any],
    key: str,
    maximum: int,
    *,
    label: str | None = None,
) -> str:
    """Validate one bounded text field at the application boundary."""

    value = str(payload.get(key, "")).strip()
    if not value:
        raise ApiValidationError(f"{label or key}不能为空", field=key, code="required")
    if len(value) > maximum:
        raise ApiValidationError(
            f"{label or key}不能超过 {maximum} 个字符",
            field=key,
            code="max_length",
        )
    return value


def require_scoped_review_command(
    payload: dict[str, Any],
    *,
    store_id: str,
    action_label: str,
) -> None:
    """Require scope, idempotency, and concurrency for review commands."""

    requested_store_id = str(payload.get("store_id") or "").strip()
    if not requested_store_id:
        raise ApiValidationError(
            f"{action_label}请求必须明确记忆库",
            field="store_id",
            code="required",
        )
    if requested_store_id != store_id:
        raise DomainStateConflict("记忆库已切换，请刷新归档后重试")
    if not str(payload.get("idempotency_key") or "").strip():
        raise ApiValidationError(
            f"{action_label}请求必须包含稳定命令标识",
            field="idempotency_key",
            code="required",
        )
    if not str(payload.get("expected_updated_at") or "").strip():
        raise ApiValidationError(
            f"{action_label}请求必须包含当前记录版本",
            field="expected_updated_at",
            code="required",
        )


def require_scoped_restore_command(
    payload: dict[str, Any],
    *,
    store_id: str,
) -> None:
    """Backward-compatible restore-specific wrapper."""

    require_scoped_review_command(
        payload,
        store_id=store_id,
        action_label="恢复",
    )


def serialize_node(node: Any) -> dict[str, Any]:
    """Serialize a domain node using the product's JSON-mode contract."""

    payload = node.model_dump(mode="json")
    metadata = payload.get("metadata")
    if isinstance(metadata, dict) and "profile_evidence_versions" in metadata:
        payload["metadata"] = {
            key: value
            for key, value in metadata.items()
            if key != "profile_evidence_versions"
        }
    payload.update(review_projection(node))
    if getattr(getattr(node, "memory_type", None), "value", None) == "event":
        payload["revision"] = entity_revision(node)
    return payload


def promotion_outcome_for(promoted: dict[str, Any]) -> str:
    """Classify whether a confirmation produced an observable target write."""

    for key in ("event", "pattern", "profile", "claim", "resource"):
        value = promoted.get(key)
        if isinstance(value, dict) and value.get("id"):
            return "target_written"
    edges = promoted.get("edges")
    if isinstance(edges, list) and any(
        isinstance(edge, dict) and edge.get("id") for edge in edges
    ):
        return "target_written"
    return "target_unverified"


def serialize_confirmation(item: Any) -> dict[str, Any]:
    """Serialize the dataclass returned by the confirmation storage port."""

    value = asdict(item)
    value["decision"] = item.decision.value
    value["created_at"] = item.created_at.isoformat()
    return value


def serialize_review_record(item: Any) -> dict[str, Any]:
    """Serialize an immutable candidate review record for API responses."""

    value = item.model_dump(mode="json")
    value["action"] = item.action.value
    return value
