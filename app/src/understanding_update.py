"""Fixed-plan orchestration for updating affected understanding."""

from __future__ import annotations

import json
import sqlite3
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Event, Thread
from time import sleep
from typing import Any, Callable, Iterable, Mapping
from uuid import uuid4

from .domain_commands import DomainStateConflict
from .update01_state import canonical_json, dependency_fingerprint


UPDATE_TASK_ORDER = (
    "pattern_discovery",
    "pattern_reconciliation",
    "answer_aggregation",
    "profile_synthesis",
)
L2_TASK_ORDER = UPDATE_TASK_ORDER[:3]
ACTIVE_OPERATION_STATUSES = ("queued", "running", "cancel_requested")
RECOVERABLE_OPERATION_STATUSES = ("interrupted", "partially_succeeded", "failed")
DEFAULT_CHECKPOINT_KEY = "step"
MAX_CHECKPOINT_ATTEMPTS = 3
RETRYABLE_ERROR_CODES = frozenset(
    {
        "connection_reset",
        "model_unavailable",
        "network_error",
        "provider_unavailable",
        "rate_limited",
        "service_unavailable",
        "temporarily_unavailable",
        "timeout",
    }
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _required_text(payload: Mapping[str, Any], key: str, maximum: int = 200) -> str:
    value = str(payload.get(key) or "").strip()
    if not value:
        raise ValueError(f"{key} 不能为空")
    if len(value) > maximum:
        raise ValueError(f"{key} 过长")
    return value


def _stable_strings(values: Iterable[Any]) -> tuple[str, ...]:
    return tuple(sorted({str(value).strip() for value in values if str(value).strip()}))


@dataclass(frozen=True, slots=True)
class PlannedUpdateSubtask:
    task_kind: str
    step_order: int
    requirement_ids: tuple[str, ...]
    target_keys: tuple[str, ...]
    seed_memory_ids: tuple[str, ...]
    input_fingerprint: str
    status: str

    def seed_summary(self) -> dict[str, Any]:
        return {
            "target_keys": list(self.target_keys),
            "seed_memory_ids": list(self.seed_memory_ids),
        }


@dataclass(frozen=True, slots=True)
class UpdateStepContext:
    repository: Any
    operation_id: str
    subtask_id: str
    user_id: str
    store_id: str
    task_kind: str
    requirement_ids: tuple[str, ...]
    target_keys: tuple[str, ...]
    seed_memory_ids: tuple[str, ...]
    input_fingerprint: str
    policy_summary: Mapping[str, Any]
    assert_current: Callable[[sqlite3.Connection | None], None]
    execute_checkpoint: Callable[
        [str, Callable[[Callable[[sqlite3.Connection | None], None]], dict[str, Any]]],
        dict[str, Any],
    ]


UpdateStepAdapter = Callable[[UpdateStepContext], dict[str, Any]]


class _StepCommitGuard:
    """Revalidate once before a write, or before accepting a no-write result."""

    def __init__(self, context: UpdateStepContext) -> None:
        self._context = context
        self.checked = False

    def __call__(self, connection: sqlite3.Connection | None = None) -> None:
        self._context.assert_current(connection)
        self.checked = True

    def ensure_checked(self) -> None:
        if not self.checked:
            self()


class StaleUnderstandingUpdate(RuntimeError):
    """The fixed step input changed before its result could be committed."""

    error_code = "stale_input"

    def __init__(self, message: str = "理解更新输入已变化，旧结果不会覆盖当前内容") -> None:
        super().__init__(message)


class UnderstandingUpdateError(ValueError):
    """Stable application-facing failure for UPDATE02 commands and ownership."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.error_code = error_code


class OperationBusy(UnderstandingUpdateError):
    def __init__(self, message: str = "当前记忆库已有理解更新正在运行") -> None:
        super().__init__(message, error_code="operation_busy")


class OperationNotRetryable(UnderstandingUpdateError):
    def __init__(self, message: str = "当前理解更新不能继续，请刷新待更新范围") -> None:
        super().__init__(message, error_code="operation_not_retryable")


class OperationLeaseLost(UnderstandingUpdateError):
    def __init__(self, message: str = "理解更新已由新的执行者接管") -> None:
        super().__init__(message, error_code="operation_lease_lost")


class OperationCancelled(UnderstandingUpdateError):
    def __init__(self, message: str = "理解更新已停止") -> None:
        super().__init__(message, error_code="operation_cancelled")


class _CheckpointRetriesExhausted(RuntimeError):
    """Keep a transient item failure retryable without retrying the whole step again."""

    automatic_retries_exhausted = True

    def __init__(self, error: Exception) -> None:
        super().__init__(str(error))
        self.original_error = error


@dataclass(frozen=True, slots=True)
class _OperationClaim:
    operation_id: str
    owner_token: str
    revision: int


class _UpdateCheckpointGuard:
    """Bind one durable checkpoint to the business transaction that applies it."""

    def __init__(
        self,
        workflow: "UnderstandingUpdateWorkflow",
        operation: Mapping[str, Any],
        subtask: Mapping[str, Any],
        claim: _OperationClaim,
        *,
        item_key: str,
        input_fingerprint: str,
    ) -> None:
        self._workflow = workflow
        self._operation = dict(operation)
        self._subtask = dict(subtask)
        self._claim = claim
        self.item_key = item_key
        self.input_fingerprint = input_fingerprint
        self.checked = False

    def __call__(self, connection: sqlite3.Connection | None = None) -> None:
        self._workflow._mark_checkpoint_applied(
            self._operation,
            self._subtask,
            self._claim,
            item_key=self.item_key,
            input_fingerprint=self.input_fingerprint,
            connection=connection,
        )
        self.checked = True

    def ensure_checked(self) -> None:
        if not self.checked:
            self()


def plan_update_requirements(
    requirements: Iterable[Mapping[str, Any]],
    *,
    policy_summary: Mapping[str, Any] | None = None,
    task_order: tuple[str, ...] = UPDATE_TASK_ORDER,
) -> list[PlannedUpdateSubtask]:
    """Merge pending requirements into the requested dependency-ordered steps."""

    grouped: dict[str, list[dict[str, Any]]] = {task: [] for task in task_order}
    for raw in requirements:
        task_kind = str(raw.get("task_kind") or "").strip()
        if task_kind not in grouped:
            continue
        grouped[task_kind].append(dict(raw))

    plan: list[PlannedUpdateSubtask] = []
    for step_order, task_kind in enumerate(task_order):
        rows = sorted(grouped[task_kind], key=lambda row: str(row.get("id") or ""))
        requirement_ids = _stable_strings(row.get("id") for row in rows)
        target_keys = _stable_strings(row.get("target_key") for row in rows)
        seed_memory_ids = _stable_strings(
            value
            for row in rows
            for value in (
                row.get("source_memory_id"),
                row.get("target_memory_id"),
            )
        )
        fingerprint_payload = [
            {
                key: row.get(key)
                for key in (
                    "id",
                    "memory_change_id",
                    "task_kind",
                    "target_key",
                    "target_memory_id",
                    "source_memory_id",
                    "source_revision",
                    "expected_content_fingerprint",
                    "expected_eligibility_fingerprint",
                    "expected_dependency_fingerprint",
                    "analysis_version",
                )
            }
            for row in rows
        ]
        plan.append(
            PlannedUpdateSubtask(
                task_kind=task_kind,
                step_order=step_order,
                requirement_ids=requirement_ids,
                target_keys=target_keys,
                seed_memory_ids=seed_memory_ids,
                input_fingerprint=dependency_fingerprint(
                    [
                        {"requirements": fingerprint_payload},
                        {
                            "policy": _task_policy_snapshot(
                                task_kind,
                                policy_summary or {},
                            )
                        },
                    ]
                ),
                status="pending" if requirement_ids else "skipped",
            )
        )
    return plan


def _task_policy_snapshot(
    task_kind: str,
    policy_summary: Mapping[str, Any],
) -> dict[str, Any]:
    analysis_versions = dict(policy_summary.get("analysis_versions") or {})
    if task_kind == "pattern_discovery":
        return {
            "embedding": dict(policy_summary.get("embedding") or {}),
            "analysis_version": analysis_versions.get("pattern"),
            **({"pattern_pair_match": dict(policy_summary["pattern_pair_match"])}
               if "pattern_pair_match" in policy_summary else {}),
        }
    if task_kind == "pattern_reconciliation":
        return {"analysis_version": analysis_versions.get("pattern")}
    if task_kind == "answer_aggregation":
        return {
            "chat": dict(policy_summary.get("chat") or {}),
            "analysis_version": analysis_versions.get("answer"),
        }
    return {
        "chat": dict(policy_summary.get("chat") or {}),
        "embedding": dict(policy_summary.get("embedding") or {}),
        "analysis_version": analysis_versions.get("profile"),
    }


class UnderstandingUpdateWorkflow:
    """Persist and execute one immutable update plan for a user/store scope."""

    def __init__(
        self,
        repository: Any,
        *,
        adapters: Mapping[str, UpdateStepAdapter] | None = None,
        policy_summary_loader: Callable[[str], dict[str, Any]] | None = None,
        lease_seconds: float = 120.0,
        retry_delay_seconds: float = 0.2,
    ) -> None:
        self.repository = repository
        self.adapters = dict(adapters or {})
        self._policy_summary_loader = policy_summary_loader
        self.lease_seconds = max(1.0, float(lease_seconds))
        self.retry_delay_seconds = max(0.0, float(retry_delay_seconds))

    def status(self, user_id: str, *, store_id: str,
               task_kinds: tuple[str, ...] = UPDATE_TASK_ORDER) -> dict[str, Any]:
        self._assert_store(store_id)
        self.reap_expired(user_id=user_id, store_id=store_id)
        with self.repository._connect() as connection:
            counts = {
                str(row["task_kind"]): int(row["count"])
                for row in connection.execute(
                    """
                    SELECT task_kind, COUNT(*) AS count
                    FROM understanding_update_requirements
                    WHERE user_id = ? AND store_id = ? AND status IN ('pending', 'planned')
                    GROUP BY task_kind
                    """,
                    (user_id, store_id),
                ).fetchall()
            }
            active = connection.execute(
                """
                SELECT * FROM understanding_update_operations
                WHERE user_id = ? AND store_id = ?
                  AND holds_scope = 1
                  AND status IN ('queued', 'running', 'cancel_requested')
                ORDER BY created_at DESC LIMIT 1
                """,
                (user_id, store_id),
            ).fetchone()
            recoverable = connection.execute(
                """
                SELECT * FROM understanding_update_operations
                WHERE user_id = ? AND store_id = ?
                  AND holds_scope = 1
                  AND status IN ('interrupted', 'partially_succeeded', 'failed')
                ORDER BY updated_at DESC LIMIT 1
                """,
                (user_id, store_id),
            ).fetchone()
        return {
            "user_id": user_id,
            "store_id": store_id,
            "up_to_date": sum(counts.get(task, 0) for task in task_kinds) == 0,
            "pending_requirement_count": sum(counts.get(task, 0) for task in task_kinds),
            "steps": [
                {
                    "task_kind": task,
                    "pending_count": counts.get(task, 0),
                    "status": "pending" if counts.get(task, 0) else "unaffected",
                }
                for task in task_kinds
            ],
            "active_operation": (
                self._operation_payload(dict(active)) if active is not None else None
            ),
            "recoverable_operation": (
                self._operation_payload(dict(recoverable))
                if recoverable is not None
                else None
            ),
        }

    def recover_interrupted_operations(self) -> list[str]:
        """Project only expired or unowned work as interrupted; never auto-run it."""

        return self.reap_expired(
            store_id=str(getattr(self.repository, "store_version_id", "default")),
        )

    def reap_expired(
        self,
        *,
        user_id: str | None = None,
        store_id: str | None = None,
    ) -> list[str]:
        if bool(getattr(self.repository, "_read_only", False)):
            return []
        target_store = store_id or str(
            getattr(self.repository, "store_version_id", "default")
        )
        self._assert_store(target_store)
        clauses = [
            "store_id = ?",
            "holds_scope = 1",
            "status IN ('queued', 'running', 'cancel_requested')",
        ]
        values: list[Any] = [target_store]
        if user_id is not None:
            clauses.append("user_id = ?")
            values.append(user_id)
        now = _now()
        recovered: list[str] = []
        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            operations = [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM understanding_update_operations WHERE "
                    + " AND ".join(clauses)
                    + " ORDER BY created_at ASC",
                    values,
                ).fetchall()
            ]
            for operation in operations:
                lease_expires_at = str(operation.get("lease_expires_at") or "")
                expired = (
                    not operation.get("owner_token")
                    or not lease_expires_at
                    or lease_expires_at <= now
                )
                if not expired:
                    continue
                if operation["status"] == "cancel_requested":
                    self._finalize_cancelled_with_connection(
                        connection,
                        operation,
                        now=now,
                    )
                    recovered.append(operation["id"])
                    continue
                connection.execute(
                    """
                    UPDATE understanding_update_checkpoints
                    SET status = 'pending', retryable = 1,
                        error_code = 'operation_interrupted',
                        error_message = '上次本地服务结束前未完成，可继续处理',
                        updated_at = ?
                    WHERE operation_id = ? AND status = 'running'
                    """,
                    (now, operation["id"]),
                )
                connection.execute(
                    """
                    UPDATE understanding_update_subtasks
                    SET status = 'interrupted',
                        error_code = 'operation_interrupted',
                        error_message = '上次本地服务结束前未完成，可继续处理',
                        completed_at = NULL, updated_at = ?
                    WHERE operation_id = ? AND status = 'running'
                    """,
                    (now, operation["id"]),
                )
                succeeded = int(
                    connection.execute(
                        """
                        SELECT COUNT(*) FROM understanding_update_subtasks
                        WHERE operation_id = ? AND status = 'succeeded'
                        """,
                        (operation["id"],),
                    ).fetchone()[0]
                )
                remaining = int(
                    connection.execute(
                        """
                        SELECT COUNT(*) FROM understanding_update_subtasks
                        WHERE operation_id = ?
                          AND status IN ('pending', 'interrupted', 'failed', 'skipped')
                          AND requirement_ids_json <> '[]'
                        """,
                        (operation["id"],),
                    ).fetchone()[0]
                )
                summary = {
                    "outcome": "interrupted",
                    "succeeded_step_count": succeeded,
                    "remaining_step_count": remaining,
                    "message": "上次更新中断，已完成内容已保留，可继续未完成部分",
                }
                connection.execute(
                    """
                    UPDATE understanding_update_operations
                    SET status = 'interrupted', result_summary_json = ?,
                        owner_token = NULL, lease_expires_at = NULL,
                        heartbeat_at = NULL, completed_at = ?, updated_at = ?,
                        revision = revision + 1, holds_scope = 1
                    WHERE id = ? AND revision = ?
                    """,
                    (
                        canonical_json(summary),
                        now,
                        now,
                        operation["id"],
                        operation["revision"],
                    ),
                )
                recovered.append(operation["id"])
        return recovered

    def get_operation(
        self,
        operation_id: str,
        user_id: str,
        *,
        store_id: str,
    ) -> dict[str, Any] | None:
        self._assert_store(store_id)
        self.reap_expired(user_id=user_id, store_id=store_id)
        with self.repository._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM understanding_update_operations
                WHERE id = ? AND user_id = ? AND store_id = ?
                """,
                (operation_id, user_id, store_id),
            ).fetchone()
            return self._operation_payload(dict(row), connection=connection) if row else None

    def run_stream(
        self,
        payload: dict[str, Any],
        emit: Callable[[str, dict[str, Any]], None],
        *,
        task_kinds: tuple[str, ...] = UPDATE_TASK_ORDER,
    ) -> dict[str, Any]:
        return self.run(payload, emit=emit, task_kinds=task_kinds)

    def run(
        self,
        payload: dict[str, Any],
        *,
        emit: Callable[[str, dict[str, Any]], None] | None = None,
        task_kinds: tuple[str, ...] = UPDATE_TASK_ORDER,
    ) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        store_id = _required_text(payload, "store_id", 160)
        command_id = _required_text(payload, "command_id", 200)
        self._assert_store(store_id)
        self.reap_expired(user_id=user_id, store_id=store_id)

        operation, created, replayed, reused_active = self._create_plan(
            user_id=user_id,
            store_id=store_id,
            command_id=command_id,
            task_kinds=task_kinds,
        )
        self._safe_emit(emit, "operation_planned", self._operation_payload(operation))
        if replayed or reused_active or operation["status"] == "noop":
            return {
                "operation": self._read_operation(operation["id"], user_id, store_id),
                "created": created,
                "replayed": replayed,
                "reused_active": reused_active,
            }
        claimed, claim = self._claim_operation(operation["id"])
        return self._execute_claimed_operation(
            claimed,
            claim,
            emit=emit,
            created=created,
            replayed=False,
            reused_active=False,
        )

    def retry_stream(
        self,
        operation_id: str,
        payload: dict[str, Any],
        emit: Callable[[str, dict[str, Any]], None],
    ) -> dict[str, Any]:
        return self.retry(operation_id, payload, emit=emit)

    def retry(
        self,
        operation_id: str,
        payload: dict[str, Any],
        *,
        emit: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        store_id = _required_text(payload, "store_id", 160)
        command_id = _required_text(payload, "command_id", 200)
        self._assert_store(store_id)
        request_fingerprint = dependency_fingerprint(
            [
                {
                    "operation_id": operation_id,
                    "user_id": user_id,
                    "store_id": store_id,
                    "command_type": "retry",
                }
            ]
        )
        replay = self._command_replay(
            user_id=user_id,
            store_id=store_id,
            command_id=command_id,
            command_type="retry",
            request_fingerprint=request_fingerprint,
        )
        if replay is not None:
            return replay

        self.reap_expired(user_id=user_id, store_id=store_id)
        operation = self._raw_operation(operation_id, user_id, store_id)
        linked_replacement = self._unrecorded_retry_replacement(
            operation,
            user_id=user_id,
            store_id=store_id,
            command_id=command_id,
        )
        if linked_replacement is not None:
            result = self._resume_unrecorded_retry_replacement(
                linked_replacement,
                emit=emit,
            )
            self._record_command(
                source_operation_id=operation_id,
                result_operation_id=result["operation"]["id"],
                user_id=user_id,
                store_id=store_id,
                command_id=command_id,
                command_type="retry",
                request_fingerprint=request_fingerprint,
                response=result,
            )
            return result
        if operation["status"] in ACTIVE_OPERATION_STATUSES:
            raise OperationBusy()
        actions = self._available_actions(operation)
        if not actions["continue"]:
            raise OperationNotRetryable()

        replaced = False
        if not self._operation_plan_is_current(operation):
            operation = self._replace_operation(
                operation,
                command_id=command_id,
            )
            replaced = True
            self._safe_emit(
                emit,
                "operation_planned",
                self._operation_payload(operation),
            )
            if operation["status"] == "noop":
                result = {
                    "operation": self._read_operation(
                        operation["id"], user_id, store_id
                    ),
                    "created": True,
                    "replayed": False,
                    "reused_active": False,
                    "replaced": True,
                }
                self._record_command(
                    source_operation_id=operation_id,
                    result_operation_id=operation["id"],
                    user_id=user_id,
                    store_id=store_id,
                    command_id=command_id,
                    command_type="retry",
                    request_fingerprint=request_fingerprint,
                    response=result,
                )
                return result
        else:
            self._prepare_operation_retry(operation["id"])
            operation = self._raw_operation(operation["id"], user_id, store_id)

        claimed, claim = self._claim_operation(operation["id"])
        result = self._execute_claimed_operation(
            claimed,
            claim,
            emit=emit,
            created=replaced,
            replayed=False,
            reused_active=False,
        )
        result["replaced"] = replaced
        self._record_command(
            source_operation_id=operation_id,
            result_operation_id=result["operation"]["id"],
            user_id=user_id,
            store_id=store_id,
            command_id=command_id,
            command_type="retry",
            request_fingerprint=request_fingerprint,
            response=result,
        )
        return result

    def cancel(
        self,
        operation_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100)
        store_id = _required_text(payload, "store_id", 160)
        command_id = _required_text(payload, "command_id", 200)
        self._assert_store(store_id)
        request_fingerprint = dependency_fingerprint(
            [
                {
                    "operation_id": operation_id,
                    "user_id": user_id,
                    "store_id": store_id,
                    "command_type": "cancel",
                }
            ]
        )
        replay = self._command_replay(
            user_id=user_id,
            store_id=store_id,
            command_id=command_id,
            command_type="cancel",
            request_fingerprint=request_fingerprint,
        )
        if replay is not None:
            return replay

        self.reap_expired(user_id=user_id, store_id=store_id)
        now = _now()
        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT * FROM understanding_update_operations
                WHERE id = ? AND user_id = ? AND store_id = ?
                """,
                (operation_id, user_id, store_id),
            ).fetchone()
            if row is None:
                raise KeyError("理解更新操作不存在")
            operation = dict(row)
            if operation["status"] == "cancelled":
                pass
            elif operation["status"] in {"succeeded", "noop", "superseded"}:
                raise UnderstandingUpdateError(
                    "当前理解更新已经结束，不能停止",
                    error_code="operation_cancelled",
                )
            elif not bool(operation.get("holds_scope")):
                raise OperationNotRetryable("当前理解更新没有可停止的未完成内容")
            elif (
                operation["status"] == "running"
                and operation.get("owner_token")
                and str(operation.get("lease_expires_at") or "") > now
            ):
                connection.execute(
                    """
                    UPDATE understanding_update_operations
                    SET status = 'cancel_requested', cancel_requested_at = ?,
                        updated_at = ?, revision = revision + 1
                    WHERE id = ? AND revision = ?
                    """,
                    (now, now, operation_id, operation["revision"]),
                )
            elif operation["status"] != "cancel_requested":
                self._finalize_cancelled_with_connection(
                    connection,
                    operation,
                    now=now,
                )
        result = {
            "operation": self._read_operation(operation_id, user_id, store_id),
            "replayed": False,
        }
        self._record_command(
            source_operation_id=operation_id,
            result_operation_id=operation_id,
            user_id=user_id,
            store_id=store_id,
            command_id=command_id,
            command_type="cancel",
            request_fingerprint=request_fingerprint,
            response=result,
        )
        return result

    @staticmethod
    def _safe_emit(
        emit: Callable[[str, dict[str, Any]], None] | None,
        event_name: str,
        payload: dict[str, Any],
    ) -> None:
        if emit is None:
            return
        try:
            emit(event_name, payload)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def _assert_store(self, store_id: str) -> None:
        current = str(getattr(self.repository, "store_version_id", "default") or "default")
        if store_id != current:
            raise ValueError("store_id 与请求入口固定的记忆库不一致")

    def _create_plan(
        self,
        *,
        user_id: str,
        store_id: str,
        command_id: str,
        task_kinds: tuple[str, ...] = UPDATE_TASK_ORDER,
        connection: sqlite3.Connection | None = None,
    ) -> tuple[dict[str, Any], bool, bool, bool]:
        if not task_kinds or any(task not in UPDATE_TASK_ORDER for task in task_kinds):
            raise ValueError('理解更新步骤无效')
        request_fingerprint = dependency_fingerprint(
            [{"user_id": user_id, "store_id": store_id, "command_id": command_id,
              **({"task_kinds": task_kinds} if task_kinds != UPDATE_TASK_ORDER else {})}]
        )
        connection_context = (
            self.repository._connect()
            if connection is None
            else nullcontext(connection)
        )
        with connection_context as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN IMMEDIATE")
            replay = connection.execute(
                """
                SELECT * FROM understanding_update_operations
                WHERE user_id = ? AND store_id = ? AND command_id = ?
                """,
                (user_id, store_id, command_id),
            ).fetchone()
            if replay is not None:
                row = dict(replay)
                if row["request_fingerprint"] != request_fingerprint:
                    raise ValueError("command_id 已被不同请求使用")
                return row, False, True, False

            active = connection.execute(
                """
                SELECT * FROM understanding_update_operations
                WHERE user_id = ? AND store_id = ? AND holds_scope = 1
                ORDER BY created_at ASC LIMIT 1
                """,
                (user_id, store_id),
            ).fetchone()
            if active is not None:
                if task_kinds != UPDATE_TASK_ORDER:
                    active_kinds = {row['task_kind'] for row in connection.execute(
                        'SELECT task_kind FROM understanding_update_subtasks WHERE operation_id=?',
                        (active['id'],)).fetchall()}
                    if not active_kinds.issubset(task_kinds):
                        raise DomainStateConflict('旧版整理任务包含画像步骤，请先停止该任务，再开始 L2 整理')
                return dict(active), False, False, True

            policy_summary = (
                dict(self._policy_summary_loader(user_id) or {})
                if self._policy_summary_loader is not None
                else {}
            )
            task_placeholders = ','.join('?' for _ in task_kinds)
            requirement_rows = [
                dict(row)
                for row in connection.execute(
                    f"""
                    SELECT * FROM understanding_update_requirements
                    WHERE user_id = ? AND store_id = ? AND status = 'pending'
                      AND task_kind IN ({task_placeholders})
                    ORDER BY created_at ASC, id ASC
                    """,
                    (user_id, store_id, *task_kinds),
                ).fetchall()
            ]
            hydrator = getattr(
                self.repository,
                "_hydrate_update_requirement_with_connection",
                None,
            )
            completed_signatures = {
                self._requirement_completion_signature(
                    dict(row),
                    policy_summary=dict(
                        json.loads(row["completed_policy_summary_json"] or "{}")
                    ),
                )
                for row in connection.execute(
                    """
                    SELECT requirements.*,
                           operations.policy_summary_json AS completed_policy_summary_json
                    FROM understanding_update_requirements AS requirements
                    LEFT JOIN understanding_update_operations AS operations
                      ON operations.id = requirements.planned_operation_id
                    WHERE requirements.user_id = ?
                      AND requirements.store_id = ?
                      AND requirements.status = 'completed'
                    """,
                    (user_id, store_id),
                ).fetchall()
            }
            hydrated_rows = [
                dict(hydrator(connection, row)) if callable(hydrator) else row
                for row in requirement_rows
            ]
            latest_by_input: dict[tuple[str, str, str], dict[str, Any]] = {}
            naturally_invalid_ids: list[str] = []
            for hydrated in hydrated_rows:
                task_kind = str(hydrated.get("task_kind") or "")
                target_key = str(hydrated.get("target_key") or "")
                if task_kind not in UPDATE_TASK_ORDER or not target_key:
                    naturally_invalid_ids.append(str(hydrated["id"]))
                    continue
                input_key = (
                    task_kind,
                    target_key,
                    str(hydrated.get("source_memory_id") or ""),
                )
                previous = latest_by_input.get(input_key)
                if previous is not None:
                    naturally_invalid_ids.append(str(previous["id"]))
                latest_by_input[input_key] = hydrated
            requirements: list[dict[str, Any]] = []
            naturally_satisfied_ids: list[str] = []
            for hydrated in sorted(
                latest_by_input.values(),
                key=lambda row: (str(row.get("created_at") or ""), str(row["id"])),
            ):
                if self._requirement_completion_signature(
                    hydrated,
                    policy_summary=policy_summary,
                ) in completed_signatures:
                    naturally_satisfied_ids.append(str(hydrated["id"]))
                    continue
                connection.execute(
                    """
                    UPDATE understanding_update_requirements
                    SET expected_content_fingerprint = ?,
                        expected_eligibility_fingerprint = ?,
                        expected_dependency_fingerprint = ?, analysis_version = ?
                    WHERE id = ? AND status = 'pending'
                    """,
                    (
                        hydrated["expected_content_fingerprint"],
                        hydrated["expected_eligibility_fingerprint"],
                        hydrated["expected_dependency_fingerprint"],
                        hydrated["analysis_version"],
                        hydrated["id"],
                    ),
                )
                requirements.append(hydrated)
            now = _now()
            naturally_completed_ids = [
                *naturally_invalid_ids,
                *naturally_satisfied_ids,
            ]
            if naturally_completed_ids:
                placeholders = ",".join("?" for _ in naturally_completed_ids)
                connection.execute(
                    f"""
                    UPDATE understanding_update_requirements
                    SET status = 'completed', completed_at = ?
                    WHERE id IN ({placeholders}) AND status = 'pending'
                    """,
                    (now, *naturally_completed_ids),
                )
            plan = plan_update_requirements(
                requirements,
                policy_summary=policy_summary,
                task_order=task_kinds,
            )
            operation_id = f"update-{uuid4()}"
            operation_status = "queued" if requirements else "noop"
            result_summary = (
                {
                    "outcome": "up_to_date",
                    "pending_requirement_count": 0,
                    "naturally_satisfied_requirement_count": len(
                        naturally_satisfied_ids
                    ),
                    "naturally_invalid_requirement_count": len(
                        naturally_invalid_ids
                    ),
                }
                if not requirements
                else {}
            )
            connection.execute(
                """
                INSERT INTO understanding_update_operations (
                    id, user_id, store_id, command_id, request_fingerprint,
                    requirement_ids_json, input_summary_json, status,
                    policy_summary_json, result_summary_json, revision,
                    attempt_count, holds_scope, created_at, started_at,
                    completed_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?, NULL, ?, ?)
                """,
                (
                    operation_id,
                    user_id,
                    store_id,
                    command_id,
                    request_fingerprint,
                    canonical_json([row["id"] for row in requirements]),
                    canonical_json(
                        {
                            "requirement_count": len(requirements),
                            "naturally_satisfied_requirement_count": len(
                                naturally_satisfied_ids
                            ),
                            "naturally_invalid_requirement_count": len(
                                naturally_invalid_ids
                            ),
                            "tasks": [item.task_kind for item in plan if item.requirement_ids],
                        }
                    ),
                    operation_status,
                    canonical_json(policy_summary),
                    canonical_json(result_summary),
                    1 if operation_status == "queued" else 0,
                    now,
                    now if operation_status == "noop" else None,
                    now,
                ),
            )
            for item in plan:
                subtask_id = f"update-step-{uuid4()}"
                completed_at = now if item.status == "skipped" else None
                connection.execute(
                    """
                    INSERT INTO understanding_update_subtasks (
                        id, operation_id, user_id, store_id, task_kind, step_order,
                        requirement_ids_json, seed_summary_json, input_fingerprint,
                        status, output_summary_json, outbound_summary_json,
                        error_code, error_message, created_at, started_at,
                        completed_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', '{}', NULL, NULL, ?, NULL, ?, ?)
                    """,
                    (
                        subtask_id,
                        operation_id,
                        user_id,
                        store_id,
                        item.task_kind,
                        item.step_order,
                        canonical_json(item.requirement_ids),
                        canonical_json(item.seed_summary()),
                        item.input_fingerprint,
                        item.status,
                        now,
                        completed_at,
                        now,
                    ),
                )
                if item.requirement_ids:
                    placeholders = ",".join("?" for _ in item.requirement_ids)
                    connection.execute(
                        f"""
                        UPDATE understanding_update_requirements
                        SET status = 'planned', planned_operation_id = ?, planned_subtask_id = ?
                        WHERE id IN ({placeholders}) AND status = 'pending'
                        """,
                        (operation_id, subtask_id, *item.requirement_ids),
                    )
            row = connection.execute(
                "SELECT * FROM understanding_update_operations WHERE id = ?",
                (operation_id,),
            ).fetchone()
            assert row is not None
            return dict(row), True, False, False

    @staticmethod
    def _requirement_completion_signature(
        requirement: Mapping[str, Any],
        *,
        policy_summary: Mapping[str, Any] | None = None,
    ) -> tuple[str, ...]:
        base = tuple(
            str(requirement.get(key) or "")
            for key in (
                "task_kind",
                "target_key",
                "expected_content_fingerprint",
                "expected_eligibility_fingerprint",
                "expected_dependency_fingerprint",
                "analysis_version",
            )
        )
        return (
            *base,
            canonical_json(
                _task_policy_snapshot(
                    str(requirement.get("task_kind") or ""),
                    policy_summary or {},
                )
            ),
        )

    def _claim_operation(
        self,
        operation_id: str,
    ) -> tuple[dict[str, Any], _OperationClaim]:
        now = datetime.now(timezone.utc)
        now_text = now.isoformat()
        lease_expires_at = (now + timedelta(seconds=self.lease_seconds)).isoformat()
        owner_token = f"update-owner-{uuid4()}"
        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM understanding_update_operations WHERE id = ?",
                (operation_id,),
            ).fetchone()
            if row is None:
                raise KeyError("理解更新操作不存在")
            operation = dict(row)
            if operation["status"] == "cancel_requested":
                raise OperationCancelled()
            if operation["status"] not in {
                "queued",
                "interrupted",
                "partially_succeeded",
                "failed",
            }:
                raise OperationNotRetryable()
            lease_active = bool(
                operation.get("owner_token")
                and str(operation.get("lease_expires_at") or "") > now_text
            )
            if lease_active:
                raise OperationBusy()
            next_revision = int(operation.get("revision") or 1) + 1
            cursor = connection.execute(
                """
                UPDATE understanding_update_operations
                SET status = 'running', owner_token = ?, lease_expires_at = ?,
                    heartbeat_at = ?, attempt_count = attempt_count + 1,
                    holds_scope = 1, revision = ?,
                    started_at = COALESCE(started_at, ?), completed_at = NULL,
                    updated_at = ?
                WHERE id = ? AND revision = ?
                """,
                (
                    owner_token,
                    lease_expires_at,
                    now_text,
                    next_revision,
                    now_text,
                    now_text,
                    operation_id,
                    operation["revision"],
                ),
            )
            if cursor.rowcount != 1:
                raise OperationBusy()
            claimed = connection.execute(
                "SELECT * FROM understanding_update_operations WHERE id = ?",
                (operation_id,),
            ).fetchone()
            assert claimed is not None
        return dict(claimed), _OperationClaim(
            operation_id=operation_id,
            owner_token=owner_token,
            revision=next_revision,
        )

    def _renew_operation_lease(self, claim: _OperationClaim) -> bool:
        now = datetime.now(timezone.utc)
        with self.repository._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE understanding_update_operations
                SET lease_expires_at = ?, heartbeat_at = ?, updated_at = ?
                WHERE id = ? AND owner_token = ? AND revision = ?
                  AND status = 'running'
                """,
                (
                    (now + timedelta(seconds=self.lease_seconds)).isoformat(),
                    now.isoformat(),
                    now.isoformat(),
                    claim.operation_id,
                    claim.owner_token,
                    claim.revision,
                ),
            )
        return cursor.rowcount == 1

    def _heartbeat_loop(self, claim: _OperationClaim, stopped: Event) -> None:
        interval = max(0.25, self.lease_seconds / 3.0)
        while not stopped.wait(interval):
            if not self._renew_operation_lease(claim):
                return

    def _execute_claimed_operation(
        self,
        operation: dict[str, Any],
        claim: _OperationClaim,
        *,
        emit: Callable[[str, dict[str, Any]], None] | None,
        created: bool,
        replayed: bool,
        reused_active: bool,
    ) -> dict[str, Any]:
        stopped = Event()
        heartbeat = Thread(
            target=self._heartbeat_loop,
            args=(claim, stopped),
            daemon=True,
        )
        heartbeat.start()
        failed = False
        failure_retryable = False
        cancelled = False
        lease_lost = False
        try:
            for subtask in self._subtasks(operation["id"]):
                if subtask["status"] in {"succeeded", "cancelled", "stale"}:
                    continue
                if subtask["status"] == "skipped" and not json.loads(
                    subtask["requirement_ids_json"] or "[]"
                ):
                    continue
                if failed:
                    self._finish_subtask_owned(
                        subtask,
                        claim,
                        status="skipped",
                        error_code="blocked_by_previous_step",
                        error_message="前序步骤未成功，当前步骤保留待更新",
                        reset_requirements=not failure_retryable,
                    )
                    current = self._subtask(subtask["id"])
                    self._safe_emit(
                        emit,
                        "step_completed",
                        self._subtask_payload(current),
                    )
                    continue
                try:
                    outcome = self._execute_subtask(operation, subtask, claim, emit)
                except OperationCancelled:
                    cancelled = True
                    break
                except OperationLeaseLost:
                    lease_lost = True
                    break
                if outcome != "succeeded":
                    failed = True
                    failure_retryable = outcome == "retryable_failed"
        finally:
            stopped.set()
            heartbeat.join(timeout=max(1.0, min(self.lease_seconds, 5.0)))

        if lease_lost:
            final = self._read_operation(operation["id"], None, None)
        elif cancelled:
            final = self._finalize_cancelled(
                operation["id"],
                owner_token=claim.owner_token,
            )
        else:
            final = self._finalize_operation_owned(
                operation["id"],
                claim,
                keep_scope=failure_retryable,
            )
        self._safe_emit(emit, "operation_completed", final)
        return {
            "operation": final,
            "created": created,
            "replayed": replayed,
            "reused_active": reused_active,
        }

    def _execute_subtask(
        self,
        operation: dict[str, Any],
        subtask: dict[str, Any],
        claim: _OperationClaim,
        emit: Callable[[str, dict[str, Any]], None] | None,
    ) -> str:
        default_guard = self._checkpoint_guard(
            operation,
            subtask,
            claim,
            item_key=DEFAULT_CHECKPOINT_KEY,
            input_fingerprint=subtask["input_fingerprint"],
        )
        checkpoint = self._checkpoint_state(
            subtask["id"],
            DEFAULT_CHECKPOINT_KEY,
        )
        if checkpoint is not None and checkpoint["status"] in {"applied", "succeeded"}:
            output = dict(json.loads(checkpoint["output_summary_json"] or "{}"))
            if checkpoint["status"] == "applied":
                self._complete_checkpoint(default_guard, output)
            self._finish_subtask_owned(
                subtask,
                claim,
                status="succeeded",
                output_summary=output,
                outbound_summary=self._persisted_outbound_summary(output),
                complete_requirements=True,
            )
            return "succeeded"

        adapter = self.adapters.get(str(subtask["task_kind"]))
        if adapter is None:
            error = RuntimeError(f"未配置{subtask['task_kind']}执行适配器")
            return self._fail_subtask(operation, subtask, claim, default_guard, error)

        last_error: Exception | None = None
        for attempt_index in range(MAX_CHECKPOINT_ATTEMPTS):
            guard = self._checkpoint_guard(
                operation,
                subtask,
                claim,
                item_key=DEFAULT_CHECKPOINT_KEY,
                input_fingerprint=subtask["input_fingerprint"],
            )
            try:
                self._begin_checkpoint_attempt(guard)
                self._set_subtask_running_owned(subtask["id"], claim)
            except (OperationCancelled, OperationLeaseLost):
                raise
            except StaleUnderstandingUpdate as exc:
                self._fail_checkpoint(guard, exc, retryable=False, status="stale")
                self._finish_subtask_owned(
                    subtask,
                    claim,
                    status="stale",
                    error_code=exc.error_code,
                    error_message=str(exc),
                    reset_requirements=True,
                )
                self._safe_emit(
                    emit,
                    "step_completed",
                    self._subtask_payload(self._subtask(subtask["id"])),
                )
                return "failed"
            context = self._context_for_claim(operation, subtask, claim, guard)
            self._safe_emit(
                emit,
                "step_started",
                self._subtask_payload(self._subtask(subtask["id"])),
            )
            try:
                self._validate_claim_and_plan(operation, subtask, claim)
                output = dict(adapter(context) or {})
                guard.ensure_checked()
                self._complete_checkpoint(guard, output)
            except (OperationCancelled, OperationLeaseLost):
                raise
            except StaleUnderstandingUpdate as exc:
                self._fail_checkpoint(guard, exc, retryable=False, status="stale")
                self._finish_subtask_owned(
                    subtask,
                    claim,
                    status="stale",
                    error_code=exc.error_code,
                    error_message=str(exc),
                    reset_requirements=True,
                )
                self._safe_emit(
                    emit,
                    "step_completed",
                    self._subtask_payload(self._subtask(subtask["id"])),
                )
                return "failed"
            except Exception as exc:
                checkpoint = self._checkpoint_state(
                    subtask["id"],
                    DEFAULT_CHECKPOINT_KEY,
                )
                if checkpoint is not None and checkpoint["status"] == "applied":
                    output = dict(json.loads(checkpoint["output_summary_json"] or "{}"))
                    self._complete_checkpoint(guard, output)
                    self._finish_subtask_owned(
                        subtask,
                        claim,
                        status="succeeded",
                        output_summary=output,
                        complete_requirements=True,
                    )
                    return "succeeded"
                last_error = exc
                retryable = self._is_retryable_error(exc)
                self._fail_checkpoint(guard, exc, retryable=retryable)
                if (
                    retryable
                    and not bool(
                        getattr(exc, "automatic_retries_exhausted", False)
                    )
                    and attempt_index + 1 < MAX_CHECKPOINT_ATTEMPTS
                ):
                    if self.retry_delay_seconds:
                        sleep(self.retry_delay_seconds)
                    continue
                return self._fail_subtask(
                    operation,
                    subtask,
                    claim,
                    guard,
                    exc,
                    retryable=retryable,
                    checkpoint_already_failed=True,
                )
            else:
                self._finish_subtask_owned(
                    subtask,
                    claim,
                    status="succeeded",
                    output_summary=output,
                    outbound_summary=self._persisted_outbound_summary(output),
                    complete_requirements=True,
                )
                self._safe_emit(
                    emit,
                    "step_completed",
                    self._subtask_payload(self._subtask(subtask["id"])),
                )
                return "succeeded"
        assert last_error is not None
        return self._fail_subtask(
            operation,
            subtask,
            claim,
            default_guard,
            last_error,
            retryable=True,
        )

    def _checkpoint_guard(
        self,
        operation: Mapping[str, Any],
        subtask: Mapping[str, Any],
        claim: _OperationClaim,
        *,
        item_key: str,
        input_fingerprint: str,
    ) -> _UpdateCheckpointGuard:
        normalized_key = str(item_key or "").strip()
        if not normalized_key:
            raise ValueError("检查点标识不能为空")
        now = _now()
        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._validate_operation_claim_with_connection(connection, claim)
            connection.execute(
                """
                INSERT INTO understanding_update_checkpoints (
                    id, operation_id, subtask_id, user_id, store_id,
                    item_key, input_fingerprint, status, attempt_count,
                    retryable, output_summary_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 0, 0, '{}', ?)
                ON CONFLICT(subtask_id, item_key) DO NOTHING
                """,
                (
                    f"update-checkpoint-{uuid4()}",
                    operation["id"],
                    subtask["id"],
                    operation["user_id"],
                    operation["store_id"],
                    normalized_key,
                    input_fingerprint,
                    now,
                ),
            )
            row = connection.execute(
                """
                SELECT input_fingerprint FROM understanding_update_checkpoints
                WHERE subtask_id = ? AND item_key = ?
                """,
                (subtask["id"], normalized_key),
            ).fetchone()
            if row is None or str(row["input_fingerprint"]) != input_fingerprint:
                raise StaleUnderstandingUpdate("检查点固定输入已变化")
        return _UpdateCheckpointGuard(
            self,
            operation,
            subtask,
            claim,
            item_key=normalized_key,
            input_fingerprint=input_fingerprint,
        )

    def _checkpoint_state(
        self,
        subtask_id: str,
        item_key: str,
    ) -> dict[str, Any] | None:
        with self.repository._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM understanding_update_checkpoints
                WHERE subtask_id = ? AND item_key = ?
                """,
                (subtask_id, item_key),
            ).fetchone()
        return dict(row) if row is not None else None

    def _begin_checkpoint_attempt(self, guard: _UpdateCheckpointGuard) -> None:
        now = _now()
        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._validate_operation_claim_with_connection(connection, guard._claim)
            self._assert_subtask_current(
                guard._operation,
                guard._subtask,
                connection=connection,
            )
            row = connection.execute(
                """
                SELECT status, retryable FROM understanding_update_checkpoints
                WHERE subtask_id = ? AND item_key = ?
                """,
                (guard._subtask["id"], guard.item_key),
            ).fetchone()
            if row is None:
                raise StaleUnderstandingUpdate("理解更新检查点不存在")
            if row["status"] in {"applied", "succeeded"}:
                return
            if row["status"] in {"stale", "cancelled"} or (
                row["status"] == "failed" and not bool(row["retryable"])
            ):
                raise OperationNotRetryable()
            connection.execute(
                """
                UPDATE understanding_update_checkpoints
                SET status = 'running', attempt_count = attempt_count + 1,
                    retryable = 0, error_code = NULL, error_message = NULL,
                    started_at = COALESCE(started_at, ?), completed_at = NULL,
                    updated_at = ?
                WHERE subtask_id = ? AND item_key = ?
                """,
                (now, now, guard._subtask["id"], guard.item_key),
            )

    def _mark_checkpoint_applied(
        self,
        operation: Mapping[str, Any],
        subtask: Mapping[str, Any],
        claim: _OperationClaim,
        *,
        item_key: str,
        input_fingerprint: str,
        connection: sqlite3.Connection | None,
    ) -> None:
        if connection is None:
            with self.repository._connect() as owned_connection:
                owned_connection.execute("BEGIN IMMEDIATE")
                self._mark_checkpoint_applied(
                    operation,
                    subtask,
                    claim,
                    item_key=item_key,
                    input_fingerprint=input_fingerprint,
                    connection=owned_connection,
                )
            return
        self._validate_operation_claim_with_connection(connection, claim)
        self._assert_subtask_current(
            operation,
            dict(subtask),
            connection=connection,
        )
        row = connection.execute(
            """
            SELECT status, input_fingerprint
            FROM understanding_update_checkpoints
            WHERE subtask_id = ? AND item_key = ?
            """,
            (subtask["id"], item_key),
        ).fetchone()
        if row is None or str(row["input_fingerprint"]) != input_fingerprint:
            raise StaleUnderstandingUpdate("理解更新检查点已变化")
        if row["status"] == "succeeded":
            return
        if row["status"] != "running":
            raise OperationLeaseLost("理解更新检查点已由其他执行者处理")
        now = _now()
        connection.execute(
            """
            UPDATE understanding_update_checkpoints
            SET status = 'applied', applied_at = COALESCE(applied_at, ?),
                error_code = NULL, error_message = NULL, updated_at = ?
            WHERE subtask_id = ? AND item_key = ? AND status = 'running'
            """,
            (now, now, subtask["id"], item_key),
        )

    def _complete_checkpoint(
        self,
        guard: _UpdateCheckpointGuard,
        output_summary: Mapping[str, Any],
    ) -> None:
        now = _now()
        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._validate_operation_claim_with_connection(
                connection,
                guard._claim,
                allow_cancel_requested=True,
            )
            row = connection.execute(
                """
                SELECT status FROM understanding_update_checkpoints
                WHERE subtask_id = ? AND item_key = ?
                """,
                (guard._subtask["id"], guard.item_key),
            ).fetchone()
            if row is None:
                raise StaleUnderstandingUpdate("理解更新检查点不存在")
            if row["status"] == "succeeded":
                return
            if row["status"] != "applied":
                raise OperationLeaseLost("理解更新结果尚未形成原子检查点")
            connection.execute(
                """
                UPDATE understanding_update_checkpoints
                SET status = 'succeeded', output_summary_json = ?,
                    retryable = 0, error_code = NULL, error_message = NULL,
                    completed_at = ?, updated_at = ?
                WHERE subtask_id = ? AND item_key = ? AND status = 'applied'
                """,
                (
                    canonical_json(dict(output_summary)),
                    now,
                    now,
                    guard._subtask["id"],
                    guard.item_key,
                ),
            )

    def _fail_checkpoint(
        self,
        guard: _UpdateCheckpointGuard,
        error: Exception,
        *,
        retryable: bool,
        status: str = "failed",
    ) -> None:
        code = self._error_code(error)
        now = _now()
        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._validate_operation_claim_with_connection(connection, guard._claim)
            connection.execute(
                """
                UPDATE understanding_update_checkpoints
                SET status = ?, retryable = ?, error_code = ?,
                    error_message = ?, completed_at = ?, updated_at = ?
                WHERE subtask_id = ? AND item_key = ?
                  AND status NOT IN ('applied', 'succeeded')
                """,
                (
                    status,
                    1 if retryable else 0,
                    code,
                    str(error),
                    now,
                    now,
                    guard._subtask["id"],
                    guard.item_key,
                ),
            )

    def _execute_named_checkpoint(
        self,
        operation: Mapping[str, Any],
        subtask: Mapping[str, Any],
        claim: _OperationClaim,
        item_key: str,
        callback: Callable[
            [Callable[[sqlite3.Connection | None], None]],
            dict[str, Any],
        ],
    ) -> dict[str, Any]:
        fingerprint = dependency_fingerprint(
            [
                {
                    "subtask_input": subtask["input_fingerprint"],
                    "item_key": item_key,
                }
            ]
        )
        guard = self._checkpoint_guard(
            operation,
            subtask,
            claim,
            item_key=item_key,
            input_fingerprint=fingerprint,
        )
        state = self._checkpoint_state(str(subtask["id"]), item_key)
        if state is not None and state["status"] in {"applied", "succeeded"}:
            output = dict(json.loads(state["output_summary_json"] or "{}"))
            if state["status"] == "applied":
                self._complete_checkpoint(guard, output)
            return output
        for attempt_index in range(MAX_CHECKPOINT_ATTEMPTS):
            self._begin_checkpoint_attempt(guard)
            try:
                output = dict(callback(guard) or {})
                guard.ensure_checked()
                self._complete_checkpoint(guard, output)
                return output
            except (OperationCancelled, OperationLeaseLost):
                raise
            except StaleUnderstandingUpdate as exc:
                self._fail_checkpoint(guard, exc, retryable=False, status="stale")
                raise
            except Exception as exc:
                current = self._checkpoint_state(str(subtask["id"]), item_key)
                if current is not None and current["status"] == "applied":
                    output = dict(json.loads(current["output_summary_json"] or "{}"))
                    self._complete_checkpoint(guard, output)
                    return output
                retryable = self._is_retryable_error(exc)
                self._fail_checkpoint(guard, exc, retryable=retryable)
                if retryable and attempt_index + 1 < MAX_CHECKPOINT_ATTEMPTS:
                    if self.retry_delay_seconds:
                        sleep(self.retry_delay_seconds)
                    continue
                if retryable:
                    raise _CheckpointRetriesExhausted(exc) from exc
                raise
        raise AssertionError("检查点重试循环未返回结果")

    def _context_for_claim(
        self,
        operation: dict[str, Any],
        subtask: dict[str, Any],
        claim: _OperationClaim,
        default_guard: _UpdateCheckpointGuard,
    ) -> UpdateStepContext:
        seeds = json.loads(subtask["seed_summary_json"] or "{}")
        return UpdateStepContext(
            repository=self.repository,
            operation_id=operation["id"],
            subtask_id=subtask["id"],
            user_id=operation["user_id"],
            store_id=operation["store_id"],
            task_kind=subtask["task_kind"],
            requirement_ids=tuple(json.loads(subtask["requirement_ids_json"] or "[]")),
            target_keys=tuple(seeds.get("target_keys") or ()),
            seed_memory_ids=tuple(seeds.get("seed_memory_ids") or ()),
            input_fingerprint=subtask["input_fingerprint"],
            policy_summary=dict(json.loads(operation["policy_summary_json"] or "{}")),
            assert_current=default_guard,
            execute_checkpoint=lambda item_key, callback: self._execute_named_checkpoint(
                operation,
                subtask,
                claim,
                item_key,
                callback,
            ),
        )

    def _validate_claim_and_plan(
        self,
        operation: Mapping[str, Any],
        subtask: Mapping[str, Any],
        claim: _OperationClaim,
    ) -> None:
        with self.repository._connect() as connection:
            self._validate_operation_claim_with_connection(connection, claim)
            self._assert_subtask_current(
                operation,
                dict(subtask),
                connection=connection,
            )

    @staticmethod
    def _validate_operation_claim_with_connection(
        connection: sqlite3.Connection,
        claim: _OperationClaim,
        *,
        allow_cancel_requested: bool = False,
    ) -> None:
        row = connection.execute(
            """
            SELECT status, owner_token, lease_expires_at, revision
            FROM understanding_update_operations WHERE id = ?
            """,
            (claim.operation_id,),
        ).fetchone()
        if row is None or str(row["owner_token"] or "") != claim.owner_token:
            raise OperationLeaseLost()
        if row["status"] == "cancel_requested":
            if allow_cancel_requested:
                return
            raise OperationCancelled()
        if (
            row["status"] != "running"
            or int(row["revision"] or 0) != claim.revision
            or str(row["lease_expires_at"] or "") <= _now()
        ):
            raise OperationLeaseLost()

    def _set_subtask_running_owned(
        self,
        subtask_id: str,
        claim: _OperationClaim,
    ) -> None:
        now = _now()
        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._validate_operation_claim_with_connection(connection, claim)
            cursor = connection.execute(
                """
                UPDATE understanding_update_subtasks
                SET status = 'running', attempt_count = attempt_count + 1,
                    error_code = NULL, error_message = NULL,
                    started_at = COALESCE(started_at, ?), completed_at = NULL,
                    updated_at = ?
                WHERE id = ? AND operation_id = ?
                  AND status NOT IN ('succeeded', 'cancelled', 'stale')
                """,
                (now, now, subtask_id, claim.operation_id),
            )
            if cursor.rowcount != 1:
                raise OperationLeaseLost("理解更新步骤已由其他执行者处理")

    def _finish_subtask_owned(
        self,
        subtask: Mapping[str, Any],
        claim: _OperationClaim,
        *,
        status: str,
        output_summary: Mapping[str, Any] | None = None,
        outbound_summary: Mapping[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        complete_requirements: bool = False,
        reset_requirements: bool = False,
    ) -> None:
        now = _now()
        requirement_ids = tuple(json.loads(subtask["requirement_ids_json"] or "[]"))
        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._validate_operation_claim_with_connection(
                connection,
                claim,
                allow_cancel_requested=status == "succeeded",
            )
            connection.execute(
                """
                UPDATE understanding_update_subtasks
                SET status = ?, output_summary_json = ?, outbound_summary_json = ?,
                    error_code = ?, error_message = ?, completed_at = ?, updated_at = ?
                WHERE id = ? AND operation_id = ?
                """,
                (
                    status,
                    canonical_json(dict(output_summary or {})),
                    canonical_json(dict(outbound_summary or {})),
                    error_code,
                    error_message,
                    now,
                    now,
                    subtask["id"],
                    claim.operation_id,
                ),
            )
            if requirement_ids:
                placeholders = ",".join("?" for _ in requirement_ids)
                if complete_requirements:
                    connection.execute(
                        f"""
                        UPDATE understanding_update_requirements
                        SET status = 'completed', completed_at = ?
                        WHERE id IN ({placeholders})
                          AND planned_operation_id = ? AND planned_subtask_id = ?
                        """,
                        (
                            now,
                            *requirement_ids,
                            claim.operation_id,
                            subtask["id"],
                        ),
                    )
                elif reset_requirements:
                    connection.execute(
                        f"""
                        UPDATE understanding_update_requirements
                        SET status = 'pending', planned_operation_id = NULL,
                            planned_subtask_id = NULL, completed_at = NULL
                        WHERE id IN ({placeholders})
                          AND planned_operation_id = ? AND planned_subtask_id = ?
                        """,
                        (*requirement_ids, claim.operation_id, subtask["id"]),
                    )

    def _fail_subtask(
        self,
        operation: Mapping[str, Any],
        subtask: Mapping[str, Any],
        claim: _OperationClaim,
        guard: _UpdateCheckpointGuard,
        error: Exception,
        *,
        retryable: bool | None = None,
        checkpoint_already_failed: bool = False,
    ) -> str:
        del operation
        can_retry = self._is_retryable_error(error) if retryable is None else retryable
        if not checkpoint_already_failed:
            self._fail_checkpoint(guard, error, retryable=can_retry)
        self._finish_subtask_owned(
            subtask,
            claim,
            status="failed",
            error_code=self._error_code(error),
            error_message=str(error),
            reset_requirements=not can_retry,
        )
        return "retryable_failed" if can_retry else "failed"

    def _finalize_operation_owned(
        self,
        operation_id: str,
        claim: _OperationClaim,
        *,
        keep_scope: bool,
    ) -> dict[str, Any]:
        subtasks = self._subtasks(operation_id)
        affected = [
            item
            for item in subtasks
            if json.loads(item["requirement_ids_json"] or "[]")
        ]
        succeeded = sum(item["status"] == "succeeded" for item in affected)
        failed = sum(item["status"] in {"failed", "stale"} for item in affected)
        remaining = sum(
            item["status"] in {"pending", "running", "skipped", "interrupted"}
            for item in affected
        )
        if failed or remaining:
            status = "partially_succeeded" if succeeded else "failed"
        else:
            status = "succeeded"
        summary = {
            "outcome": status,
            "succeeded_step_count": succeeded,
            "failed_step_count": failed,
            "remaining_step_count": remaining,
        }
        now = _now()
        cancelled = False
        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._validate_operation_claim_with_connection(connection, claim)
            except OperationCancelled:
                row = connection.execute(
                    "SELECT * FROM understanding_update_operations WHERE id = ?",
                    (operation_id,),
                ).fetchone()
                assert row is not None
                self._finalize_cancelled_with_connection(
                    connection,
                    dict(row),
                    now=now,
                )
                cancelled = True
            if not cancelled:
                cursor = connection.execute(
                    """
                    UPDATE understanding_update_operations
                    SET status = ?, result_summary_json = ?, owner_token = NULL,
                        lease_expires_at = NULL, heartbeat_at = NULL,
                        holds_scope = ?, completed_at = ?, updated_at = ?,
                        revision = revision + 1
                    WHERE id = ? AND owner_token = ? AND revision = ?
                    """,
                    (
                        status,
                        canonical_json(summary),
                        1
                        if keep_scope and status in RECOVERABLE_OPERATION_STATUSES
                        else 0,
                        now,
                        now,
                        operation_id,
                        claim.owner_token,
                        claim.revision,
                    ),
                )
                if cursor.rowcount != 1:
                    raise OperationLeaseLost()
        return self._read_operation(operation_id, None, None)

    def _finalize_cancelled(
        self,
        operation_id: str,
        *,
        owner_token: str | None = None,
    ) -> dict[str, Any]:
        now = _now()
        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM understanding_update_operations WHERE id = ?",
                (operation_id,),
            ).fetchone()
            if row is None:
                raise KeyError("理解更新操作不存在")
            operation = dict(row)
            if owner_token is not None and str(operation.get("owner_token") or "") != owner_token:
                raise OperationLeaseLost()
            self._finalize_cancelled_with_connection(
                connection,
                operation,
                now=now,
            )
        return self._read_operation(operation_id, None, None)

    def _finalize_cancelled_with_connection(
        self,
        connection: sqlite3.Connection,
        operation: Mapping[str, Any],
        *,
        now: str,
    ) -> None:
        operation_id = str(operation["id"])
        connection.execute(
            """
            UPDATE understanding_update_checkpoints
            SET status = 'cancelled', retryable = 0,
                error_code = 'operation_cancelled',
                error_message = '用户已停止理解更新', completed_at = ?, updated_at = ?
            WHERE operation_id = ?
              AND status NOT IN ('applied', 'succeeded', 'stale', 'cancelled')
            """,
            (now, now, operation_id),
        )
        unfinished_rows = connection.execute(
            """
            SELECT id, requirement_ids_json
            FROM understanding_update_subtasks
            WHERE operation_id = ? AND status <> 'succeeded'
            """,
            (operation_id,),
        ).fetchall()
        for row in unfinished_rows:
            requirement_ids = tuple(json.loads(row["requirement_ids_json"] or "[]"))
            if requirement_ids:
                placeholders = ",".join("?" for _ in requirement_ids)
                connection.execute(
                    f"""
                    UPDATE understanding_update_requirements
                    SET status = 'pending', planned_operation_id = NULL,
                        planned_subtask_id = NULL, completed_at = NULL
                    WHERE id IN ({placeholders}) AND planned_operation_id = ?
                    """,
                    (*requirement_ids, operation_id),
                )
        connection.execute(
            """
            UPDATE understanding_update_subtasks
            SET status = 'cancelled', error_code = 'operation_cancelled',
                error_message = '用户已停止理解更新', completed_at = ?, updated_at = ?
            WHERE operation_id = ? AND status <> 'succeeded'
            """,
            (now, now, operation_id),
        )
        succeeded = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM understanding_update_subtasks
                WHERE operation_id = ? AND status = 'succeeded'
                """,
                (operation_id,),
            ).fetchone()[0]
        )
        summary = {
            "outcome": "cancelled",
            "succeeded_step_count": succeeded,
            "message": "更新已停止，已完成内容已保留",
        }
        connection.execute(
            """
            UPDATE understanding_update_operations
            SET status = 'cancelled', result_summary_json = ?,
                owner_token = NULL, lease_expires_at = NULL, heartbeat_at = NULL,
                holds_scope = 0, completed_at = ?, updated_at = ?,
                revision = revision + 1
            WHERE id = ? AND status <> 'cancelled'
            """,
            (canonical_json(summary), now, now, operation_id),
        )

    @classmethod
    def _error_code(cls, error: Exception) -> str:
        if isinstance(error, _CheckpointRetriesExhausted):
            return cls._error_code(error.original_error)
        return str(
            getattr(error, "error_code", None)
            or getattr(error, "code", None)
            or "step_failed"
        )

    @classmethod
    def _is_retryable_error(cls, error: Exception) -> bool:
        if isinstance(error, _CheckpointRetriesExhausted):
            return True
        if cls._error_code(error) in RETRYABLE_ERROR_CODES:
            return True
        if isinstance(error, (TimeoutError, ConnectionError)):
            return True
        status = getattr(error, "status", None)
        if status is None:
            status = getattr(error, "status_code", None)
        try:
            numeric_status = int(status)
        except (TypeError, ValueError):
            return False
        return numeric_status == 429 or numeric_status >= 500

    def _assert_subtask_current(
        self,
        operation: Mapping[str, Any],
        subtask: dict[str, Any],
        *,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        requirement_ids = tuple(json.loads(subtask["requirement_ids_json"] or "[]"))
        if not requirement_ids:
            return
        placeholders = ",".join("?" for _ in requirement_ids)
        owns_connection = connection is None
        connection = connection or self.repository._connect()
        try:
            rows = [
                dict(row)
                for row in connection.execute(
                    f"""
                    SELECT * FROM understanding_update_requirements
                    WHERE id IN ({placeholders})
                    ORDER BY id ASC
                    """,
                    requirement_ids,
                ).fetchall()
            ]
            if len(rows) != len(requirement_ids):
                raise StaleUnderstandingUpdate("理解更新要求已被移除")
            if any(
                row.get("status") != "planned"
                or row.get("planned_operation_id") != operation["id"]
                or row.get("planned_subtask_id") != subtask["id"]
                for row in rows
            ):
                raise StaleUnderstandingUpdate("理解更新要求已不属于当前固定计划")
            hydrator = getattr(
                self.repository,
                "_hydrate_update_requirement_with_connection",
                None,
            )
            current = [
                dict(hydrator(connection, row)) if callable(hydrator) else row
                for row in rows
            ]
        finally:
            if owns_connection:
                connection.close()
        expected_policy = dict(json.loads(operation["policy_summary_json"] or "{}"))
        current_policy = (
            dict(self._policy_summary_loader(str(operation["user_id"])) or {})
            if self._policy_summary_loader is not None
            else {}
        )
        if canonical_json(current_policy) != canonical_json(expected_policy):
            raise StaleUnderstandingUpdate("理解更新使用的模型或外发策略已变化")
        plan = plan_update_requirements(current, policy_summary=current_policy)
        current_step = next(
            item for item in plan if item.task_kind == subtask["task_kind"]
        )
        if current_step.input_fingerprint != subtask["input_fingerprint"]:
            raise StaleUnderstandingUpdate()

    def _raw_operation(
        self,
        operation_id: str,
        user_id: str,
        store_id: str,
    ) -> dict[str, Any]:
        with self.repository._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM understanding_update_operations
                WHERE id = ? AND user_id = ? AND store_id = ?
                """,
                (operation_id, user_id, store_id),
            ).fetchone()
        if row is None:
            raise KeyError("理解更新操作不存在")
        return dict(row)

    def _command_replay(
        self,
        *,
        user_id: str,
        store_id: str,
        command_id: str,
        command_type: str,
        request_fingerprint: str,
    ) -> dict[str, Any] | None:
        with self.repository._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM understanding_update_commands
                WHERE user_id = ? AND store_id = ? AND command_id = ?
                """,
                (user_id, store_id, command_id),
            ).fetchone()
        if row is None:
            return None
        command = dict(row)
        if (
            command["command_type"] != command_type
            or command["request_fingerprint"] != request_fingerprint
        ):
            raise UnderstandingUpdateError(
                "相同命令标识对应了不同的理解更新操作",
                error_code="idempotency_conflict",
            )
        response = dict(json.loads(command["response_json"] or "{}"))
        response["operation"] = self._read_operation(
            command["result_operation_id"],
            user_id,
            store_id,
        )
        response["replayed"] = True
        return response

    def _record_command(
        self,
        *,
        source_operation_id: str,
        result_operation_id: str,
        user_id: str,
        store_id: str,
        command_id: str,
        command_type: str,
        request_fingerprint: str,
        response: Mapping[str, Any],
    ) -> None:
        persisted = {
            key: value
            for key, value in dict(response).items()
            if key != "operation"
        }
        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """
                SELECT * FROM understanding_update_commands
                WHERE user_id = ? AND store_id = ? AND command_id = ?
                """,
                (user_id, store_id, command_id),
            ).fetchone()
            if existing is not None:
                if (
                    existing["command_type"] != command_type
                    or existing["request_fingerprint"] != request_fingerprint
                ):
                    raise UnderstandingUpdateError(
                        "相同命令标识对应了不同的理解更新操作",
                        error_code="idempotency_conflict",
                    )
                return
            connection.execute(
                """
                INSERT INTO understanding_update_commands (
                    id, operation_id, result_operation_id, user_id, store_id,
                    command_id, command_type, request_fingerprint,
                    response_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"update-command-{uuid4()}",
                    source_operation_id,
                    result_operation_id,
                    user_id,
                    store_id,
                    command_id,
                    command_type,
                    request_fingerprint,
                    canonical_json(persisted),
                    _now(),
                ),
            )

    def _operation_plan_is_current(self, operation: Mapping[str, Any]) -> bool:
        for subtask in self._subtasks(str(operation["id"])):
            if subtask["status"] == "succeeded" or not json.loads(
                subtask["requirement_ids_json"] or "[]"
            ):
                continue
            try:
                self._assert_subtask_current(operation, subtask)
            except StaleUnderstandingUpdate:
                return False
        return True

    def _unrecorded_retry_replacement(
        self,
        operation: Mapping[str, Any],
        *,
        user_id: str,
        store_id: str,
        command_id: str,
    ) -> dict[str, Any] | None:
        replacement_id = str(operation.get("superseded_by_operation_id") or "")
        if operation.get("status") != "superseded" or not replacement_id:
            return None
        replacement = self._raw_operation(replacement_id, user_id, store_id)
        if (
            replacement.get("replaces_operation_id") != operation.get("id")
            or replacement.get("command_id") != command_id
        ):
            return None
        return replacement

    def _resume_unrecorded_retry_replacement(
        self,
        replacement: dict[str, Any],
        *,
        emit: Callable[[str, dict[str, Any]], None] | None,
    ) -> dict[str, Any]:
        status = str(replacement.get("status") or "")
        if status in ACTIVE_OPERATION_STATUSES:
            result = {
                "operation": self._read_operation(
                    str(replacement["id"]),
                    str(replacement["user_id"]),
                    str(replacement["store_id"]),
                ),
                "created": True,
                "replayed": True,
                "reused_active": True,
            }
        elif status in RECOVERABLE_OPERATION_STATUSES and bool(
            replacement.get("holds_scope")
        ):
            self._prepare_operation_retry(str(replacement["id"]))
            claimed, claim = self._claim_operation(str(replacement["id"]))
            result = self._execute_claimed_operation(
                claimed,
                claim,
                emit=emit,
                created=True,
                replayed=True,
                reused_active=False,
            )
        else:
            result = {
                "operation": self._read_operation(
                    str(replacement["id"]),
                    str(replacement["user_id"]),
                    str(replacement["store_id"]),
                ),
                "created": True,
                "replayed": True,
                "reused_active": False,
            }
        result["replaced"] = True
        return result

    def _prepare_operation_retry(self, operation_id: str) -> None:
        now = _now()
        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            operation = connection.execute(
                "SELECT * FROM understanding_update_operations WHERE id = ?",
                (operation_id,),
            ).fetchone()
            if operation is None:
                raise KeyError("理解更新操作不存在")
            if operation["status"] not in RECOVERABLE_OPERATION_STATUSES or not bool(
                operation["holds_scope"]
            ):
                raise OperationNotRetryable()
            connection.execute(
                """
                UPDATE understanding_update_checkpoints
                SET status = 'pending', error_code = NULL, error_message = NULL,
                    completed_at = NULL, updated_at = ?
                WHERE operation_id = ?
                  AND (status = 'running' OR (status = 'failed' AND retryable = 1))
                """,
                (now, operation_id),
            )
            connection.execute(
                """
                UPDATE understanding_update_subtasks
                SET status = 'pending', error_code = NULL, error_message = NULL,
                    completed_at = NULL, updated_at = ?
                WHERE operation_id = ?
                  AND status IN ('failed', 'interrupted', 'skipped')
                  AND requirement_ids_json <> '[]'
                """,
                (now, operation_id),
            )
            connection.execute(
                """
                UPDATE understanding_update_operations
                SET owner_token = NULL, lease_expires_at = NULL,
                    heartbeat_at = NULL, completed_at = NULL, updated_at = ?
                WHERE id = ?
                """,
                (now, operation_id),
            )

    def _replace_operation(
        self,
        operation: Mapping[str, Any],
        *,
        command_id: str,
    ) -> dict[str, Any]:
        now = _now()
        operation_id = str(operation["id"])
        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute(
                "SELECT * FROM understanding_update_operations WHERE id = ?",
                (operation_id,),
            ).fetchone()
            if current is None or current["status"] not in RECOVERABLE_OPERATION_STATUSES:
                raise OperationNotRetryable()
            connection.execute(
                """
                UPDATE understanding_update_requirements
                SET status = 'pending', planned_operation_id = NULL,
                    planned_subtask_id = NULL, completed_at = NULL
                WHERE planned_operation_id = ? AND status = 'planned'
                """,
                (operation_id,),
            )
            connection.execute(
                """
                UPDATE understanding_update_checkpoints
                SET status = 'stale', retryable = 0, error_code = 'plan_stale',
                    error_message = '固定输入已变化，旧检查点不再继续',
                    completed_at = ?, updated_at = ?
                WHERE operation_id = ?
                  AND status NOT IN ('applied', 'succeeded', 'stale', 'cancelled')
                """,
                (now, now, operation_id),
            )
            connection.execute(
                """
                UPDATE understanding_update_subtasks
                SET status = 'stale', error_code = 'plan_stale',
                    error_message = '固定输入已变化，已按当前内容重新计划',
                    completed_at = ?, updated_at = ?
                WHERE operation_id = ? AND status <> 'succeeded'
                """,
                (now, now, operation_id),
            )
            connection.execute(
                """
                UPDATE understanding_update_operations
                SET status = 'superseded', holds_scope = 0, owner_token = NULL,
                    lease_expires_at = NULL, heartbeat_at = NULL,
                    result_summary_json = ?, completed_at = ?, updated_at = ?,
                    revision = revision + 1
                WHERE id = ?
                """,
                (
                    canonical_json(
                        {
                            "outcome": "superseded",
                            "message": "内容已变化，已按最新内容继续更新",
                        }
                    ),
                    now,
                    now,
                    operation_id,
                ),
            )
            replacement, created, replayed, reused = self._create_plan(
                user_id=str(operation["user_id"]),
                store_id=str(operation["store_id"]),
                command_id=command_id,
                connection=connection,
            )
            if not created or replayed or reused:
                raise OperationBusy("当前范围已由另一个理解更新任务占用")
            connection.execute(
                """
                UPDATE understanding_update_operations
                SET replaces_operation_id = ? WHERE id = ?
                """,
                (operation_id, replacement["id"]),
            )
            connection.execute(
                """
                UPDATE understanding_update_operations
                SET superseded_by_operation_id = ? WHERE id = ?
                """,
                (replacement["id"], operation_id),
            )
            row = connection.execute(
                "SELECT * FROM understanding_update_operations WHERE id = ?",
                (replacement["id"],),
            ).fetchone()
            assert row is not None
        return dict(row)

    @staticmethod
    def _available_actions(operation: Mapping[str, Any]) -> dict[str, bool]:
        status = str(operation.get("status") or "")
        holds_scope = bool(operation.get("holds_scope"))
        return {
            "continue": holds_scope and status in RECOVERABLE_OPERATION_STATUSES,
            "cancel": holds_scope
            and status in {*ACTIVE_OPERATION_STATUSES, *RECOVERABLE_OPERATION_STATUSES},
            "start_current": False,
        }

    def _read_operation(
        self,
        operation_id: str,
        user_id: str | None,
        store_id: str | None,
    ) -> dict[str, Any]:
        clauses = ["id = ?"]
        values: list[Any] = [operation_id]
        if user_id is not None:
            clauses.append("user_id = ?")
            values.append(user_id)
        if store_id is not None:
            clauses.append("store_id = ?")
            values.append(store_id)
        with self.repository._connect() as connection:
            row = connection.execute(
                "SELECT * FROM understanding_update_operations WHERE " + " AND ".join(clauses),
                values,
            ).fetchone()
            if row is None:
                raise KeyError("理解更新操作不存在")
            return self._operation_payload(dict(row), connection=connection)

    def _subtasks(self, operation_id: str) -> list[dict[str, Any]]:
        with self.repository._connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT * FROM understanding_update_subtasks
                    WHERE operation_id = ? ORDER BY step_order ASC
                    """,
                    (operation_id,),
                ).fetchall()
            ]

    def _subtask(self, subtask_id: str) -> dict[str, Any]:
        with self.repository._connect() as connection:
            row = connection.execute(
                "SELECT * FROM understanding_update_subtasks WHERE id = ?",
                (subtask_id,),
            ).fetchone()
        if row is None:
            raise KeyError("理解更新步骤不存在")
        return dict(row)

    def _operation_payload(
        self,
        operation: dict[str, Any],
        *,
        connection: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        owns_connection = connection is None
        connection = connection or self.repository._connect()
        try:
            subtasks = [
                self._subtask_payload(dict(row))
                for row in connection.execute(
                    """
                    SELECT * FROM understanding_update_subtasks
                    WHERE operation_id = ? ORDER BY step_order ASC
                    """,
                    (operation["id"],),
                ).fetchall()
            ]
            checkpoints = [
                self._checkpoint_payload(dict(row))
                for row in connection.execute(
                    """
                    SELECT * FROM understanding_update_checkpoints
                    WHERE operation_id = ?
                    ORDER BY subtask_id, item_key
                    """,
                    (operation["id"],),
                ).fetchall()
            ]
        finally:
            if owns_connection:
                connection.close()
        lease_expires_at = str(operation.get("lease_expires_at") or "") or None
        lease_state = "none"
        if operation["status"] in ACTIVE_OPERATION_STATUSES:
            lease_state = (
                "active"
                if operation.get("owner_token")
                and lease_expires_at is not None
                and lease_expires_at > _now()
                else "expired"
            )
        return {
            "id": operation["id"],
            "operation_id": operation["id"],
            "user_id": operation["user_id"],
            "store_id": operation["store_id"],
            "command_id": operation["command_id"],
            "status": operation["status"],
            "revision": int(operation.get("revision") or 1),
            "attempt_count": int(operation.get("attempt_count") or 0),
            "lease_state": lease_state,
            "lease_expires_at": lease_expires_at,
            "cancel_requested_at": operation.get("cancel_requested_at"),
            "replaces_operation_id": operation.get("replaces_operation_id"),
            "superseded_by_operation_id": operation.get(
                "superseded_by_operation_id"
            ),
            "available_actions": self._available_actions(operation),
            "requirement_ids": json.loads(operation["requirement_ids_json"] or "[]"),
            "input_summary": json.loads(operation["input_summary_json"] or "{}"),
            "policy_summary": json.loads(operation["policy_summary_json"] or "{}"),
            "result_summary": json.loads(operation["result_summary_json"] or "{}"),
            "created_at": operation["created_at"],
            "started_at": operation["started_at"],
            "completed_at": operation["completed_at"],
            "updated_at": operation["updated_at"],
            "subtasks": subtasks,
            "checkpoints": checkpoints,
        }

    @staticmethod
    def _subtask_payload(subtask: dict[str, Any]) -> dict[str, Any]:
        seed_summary = json.loads(subtask.get("seed_summary_json") or "{}")
        return {
            "id": subtask["id"],
            "task_kind": subtask["task_kind"],
            "step_order": subtask["step_order"],
            "status": subtask["status"],
            "attempt_count": int(subtask.get("attempt_count") or 0),
            "requirement_ids": json.loads(subtask.get("requirement_ids_json") or "[]"),
            "target_keys": list(seed_summary.get("target_keys") or []),
            "seed_memory_ids": list(seed_summary.get("seed_memory_ids") or []),
            "input_fingerprint": subtask["input_fingerprint"],
            "output_summary": json.loads(subtask.get("output_summary_json") or "{}"),
            "outbound_summary": json.loads(subtask.get("outbound_summary_json") or "{}"),
            "error_code": subtask.get("error_code"),
            "error_message": subtask.get("error_message"),
            "created_at": subtask.get("created_at"),
            "started_at": subtask.get("started_at"),
            "completed_at": subtask.get("completed_at"),
            "updated_at": subtask.get("updated_at"),
        }

    @staticmethod
    def _checkpoint_payload(checkpoint: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": checkpoint["id"],
            "subtask_id": checkpoint["subtask_id"],
            "item_key": checkpoint["item_key"],
            "input_fingerprint": checkpoint["input_fingerprint"],
            "status": checkpoint["status"],
            "attempt_count": int(checkpoint.get("attempt_count") or 0),
            "retryable": bool(checkpoint.get("retryable")),
            "output_summary": json.loads(
                checkpoint.get("output_summary_json") or "{}"
            ),
            "error_code": checkpoint.get("error_code"),
            "error_message": checkpoint.get("error_message"),
            "started_at": checkpoint.get("started_at"),
            "applied_at": checkpoint.get("applied_at"),
            "completed_at": checkpoint.get("completed_at"),
            "updated_at": checkpoint.get("updated_at"),
        }

    @staticmethod
    def _persisted_outbound_summary(output: Mapping[str, Any]) -> dict[str, Any]:
        summary = output.get("outbound_summary")
        if isinstance(summary, Mapping):
            return dict(summary)
        summaries = output.get("outbound_summaries")
        if isinstance(summaries, list):
            items = [dict(item) for item in summaries if isinstance(item, Mapping)]
            if items:
                return {"items": items}
        return {}


class ProductUnderstandingUpdateAdapters:
    """Reuse the existing domain workflows behind the fixed UPDATE01 plan."""

    def __init__(self, service: Any) -> None:
        self.service = service

    def mapping(self) -> dict[str, UpdateStepAdapter]:
        return {
            "pattern_discovery": self.pattern_discovery,
            "pattern_reconciliation": self.pattern_reconciliation,
            "answer_aggregation": self.answer_aggregation,
            "profile_synthesis": self.profile_synthesis,
        }

    def pattern_discovery(self, context: UpdateStepContext) -> dict[str, Any]:
        event_ids = self._event_seed_ids(context)
        commit_guard = _StepCommitGuard(context)
        pair_policy = context.policy_summary.get("pattern_pair_match")
        result = self.service.pattern_workflow.propose_insight_links(
            {
                "user_id": context.user_id,
                "event_ids": event_ids,
                "embedding_operation_id": f"{context.operation_id}:pattern-discovery",
                "_expected_embedding_policy": context.policy_summary.get("embedding"),
                **({"pair_match_mode": "semantic", "_expected_pair_match_policy": pair_policy}
                   if isinstance(pair_policy, dict) else {}),
            },
            before_commit=commit_guard,
        )
        commit_guard.ensure_checked()
        summary = self._summary(result)
        embedding_policy = result.get("embedding_policy")
        if isinstance(embedding_policy, dict):
            summary["outbound_summary"] = {
                **embedding_policy,
                "purpose": "pattern_recall_embedding",
                "status": result.get("embedding_status"),
                "operation_id": result.get("embedding_operation_id"),
            }
        return summary

    def policy_summary(self, user_id: str) -> dict[str, Any]:
        from .answer_workflow import ANSWER_AGGREGATION_VERSION
        from .enums import SensitivityLevel
        from .model_config import pattern_semantic_enabled
        from .pattern_pair_semantics import SEMANTIC_PAIR_ANALYSIS_VERSION
        from .pattern_workflow import PATTERN_ANALYSIS_VERSION
        from .profile_workflow import PROFILE_ANALYSIS_VERSION

        model_config = self.service.profile_workflow._model_config_loader()
        refresh_embedding_config = getattr(
            self.service.embedding_service,
            "refresh_managed_config",
            None,
        )
        embedding_config = (
            refresh_embedding_config()
            if callable(refresh_embedding_config)
            else self.service.embedding_service.config
        )
        summary = {
            "chat": self.service.outbound_gateway.policy_profile(
                user_id,
                model_config=model_config,
            ).public_dict(),
            "embedding": self.service.outbound_gateway.policy_profile(
                user_id,
                model_config=embedding_config,
            ).public_dict(),
            "analysis_versions": {
                "pattern": PATTERN_ANALYSIS_VERSION,
                "answer": ANSWER_AGGREGATION_VERSION,
                "profile": PROFILE_ANALYSIS_VERSION,
            },
        }
        if pattern_semantic_enabled():
            pattern_config = self.service.pattern_workflow._semantic_model_config_loader()
            pair_policy = self.service.outbound_gateway.policy_profile(
                user_id, model_config=pattern_config,
            )
            if pattern_config.connected and not pair_policy.blocked_reasons(
                SensitivityLevel.NORMAL
            ):
                summary["analysis_versions"]["pattern"] = SEMANTIC_PAIR_ANALYSIS_VERSION
                summary["pattern_pair_match"] = pair_policy.public_dict()
        return summary

    def pattern_reconciliation(self, context: UpdateStepContext) -> dict[str, Any]:
        pattern_ids: list[str] = []
        for target_key in context.target_keys:
            prefix, _, raw_ids = target_key.partition(":")
            if prefix == "pattern":
                pattern_ids.extend(value for value in raw_ids.split(",") if value)
        commit_guard = _StepCommitGuard(context)
        result = self.service.pattern_workflow.reconcile_confirmed_patterns(
            {
                "user_id": context.user_id,
                "pattern_ids": list(dict.fromkeys(pattern_ids)),
                "seed_memory_ids": list(context.seed_memory_ids),
            },
            before_commit=commit_guard,
        )
        commit_guard.ensure_checked()
        return self._summary(result)

    def answer_aggregation(self, context: UpdateStepContext) -> dict[str, Any]:
        affected = self._affected_aggregate_answers(context)
        if affected:
            results = []
            for answer in affected:
                results.append(
                    context.execute_checkpoint(
                        f"aggregate-answer:{answer.id}",
                        lambda before_commit, answer=answer: self._summary(
                            self.service.application.answer_aggregation.reconcile_aggregate(
                                answer.id,
                                user_id=context.user_id,
                                expected_chat_policy=context.policy_summary.get("chat"),
                                before_commit=before_commit,
                            )
                        ),
                    )
                )
            return self._combined_summary(results)
        commit_guard = _StepCommitGuard(context)
        try:
            result = self.service.application.answer_aggregation.aggregate(
                {
                    "user_id": context.user_id,
                    "_expected_chat_policy": context.policy_summary.get("chat"),
                },
                before_commit=commit_guard,
            )
        except ValueError as exc:
            if "至少需要 3 条有效回答" not in str(exc):
                raise
            commit_guard.ensure_checked()
            return {
                "outcome": "no_change",
                "created_count": 0,
                "reason": "insufficient_input",
            }
        commit_guard.ensure_checked()
        return self._summary(result)

    def _affected_aggregate_answers(
        self,
        context: UpdateStepContext,
    ) -> list[Any]:
        from .enums import AnswerMemoryStatus, MemoryType, VerificationStatus
        from .models import AnswerMemory

        seed_ids = set(context.seed_memory_ids)
        for target_key in context.target_keys:
            _, _, raw_ids = target_key.partition(":")
            seed_ids.update(value for value in raw_ids.split(",") if value)
        affected = []
        for item in self.service.repository.list_memories(
            context.user_id,
            MemoryType.ANSWER,
        ):
            if (
                not isinstance(item, AnswerMemory)
                or not item.source_answer_ids
                or not item.aggregation_key
                or item.status == AnswerMemoryStatus.RETIRED
                or item.verification_status
                not in {
                    VerificationStatus.USER_CONFIRMED,
                    VerificationStatus.USER_CORRECTED,
                }
            ):
                continue
            dependencies = {
                item.id,
                *item.source_answer_ids,
                *item.evidence_event_ids,
                *item.source_event_ids,
                *item.related_pattern_ids,
            }
            if seed_ids & dependencies:
                affected.append(item)
        affected.sort(key=lambda item: item.id)
        return affected

    def profile_synthesis(self, context: UpdateStepContext) -> dict[str, Any]:
        event_ids = self._event_seed_ids(context)
        commit_guard = _StepCommitGuard(context)
        payload: dict[str, Any] = {
            "user_id": context.user_id,
            "_force_update": True,
            "_update_seed_event_ids": event_ids,
            "_expected_chat_policy": context.policy_summary.get("chat"),
            "_expected_embedding_policy": context.policy_summary.get("embedding"),
        }
        try:
            result = self.service.profile_workflow.profile_draft(
                payload,
                before_commit=commit_guard,
                claim_reconciler=lambda profile, candidates: self._reconcile_profile_claims(
                    context,
                    profile,
                    candidates,
                ),
            )
        except ValueError as exc:
            if "至少需要 3 条有效事件" not in str(exc):
                raise
            profile = self._profile_for_user(context.user_id)
            profile, reconciliation = self._reconcile_profile_claims(
                context,
                profile,
                [],
            )
            if profile is not None and reconciliation.get("updated_count"):
                self._save_reconciled_profile(context, commit_guard, profile)
            commit_guard.ensure_checked()
            return {
                "outcome": "no_change",
                "created_count": 0,
                "reason": "insufficient_input",
                **reconciliation,
            }
        commit_guard.ensure_checked()
        return self._summary(result)

    def _profile_for_user(self, user_id: str) -> Any | None:
        from .enums import MemoryType
        from .models import UserDynamicsProfile

        return next(
            (
                item
                for item in self.service.repository.list_memories(
                    user_id,
                    MemoryType.USER_DYNAMICS_PROFILE,
                )
                if isinstance(item, UserDynamicsProfile)
            ),
            None,
        )

    def _reconcile_profile_claims(
        self,
        context: UpdateStepContext,
        profile: Any | None,
        candidates: list[dict[str, Any]],
    ) -> tuple[Any | None, dict[str, Any]]:
        from .eligibility import EligibilityPurpose, evaluate
        from .enums import ProfileClaimStatus, ProfileSection, VerificationStatus
        from .models import EventMemory, ProfileClaimRevision, utc_now
        from .profile_sources import confirmed_profile_source

        summary = {
            "updated_count": 0,
            "evidence_refreshed_count": 0,
            "insufficient_evidence_count": 0,
            "material_change_count": 0,
        }
        if profile is None:
            return None, summary

        seed_ids = set(context.seed_memory_ids)
        broad_profile_refresh = False
        for target_key in context.target_keys:
            prefix, _, raw_ids = target_key.partition(":")
            broad_profile_refresh = broad_profile_refresh or prefix == "profile"
            seed_ids.update(value for value in raw_ids.split(",") if value)
        candidate_by_field = {
            (str(item.get("section") or ""), str(item.get("field") or "")): item
            for item in candidates
            if isinstance(item, dict)
        }
        section_updates: dict[str, list[Any]] = {}
        changed = False
        for section in ProfileSection:
            claims = []
            for claim in getattr(profile, section.value):
                dependencies = {
                    claim.id,
                    *claim.evidence_event_ids,
                    *claim.source_memory_ids,
                }
                candidate = candidate_by_field.get((section.value, claim.field))
                material_change = bool(
                    candidate
                    and self._normalized_text(candidate.get("claim"))
                    != self._normalized_text(claim.claim)
                )
                affected = broad_profile_refresh or bool(seed_ids & dependencies)
                if (
                    not affected
                    and not material_change
                    or claim.status == ProfileClaimStatus.RETIRED
                    or claim.verification_status
                    not in {
                        VerificationStatus.USER_CONFIRMED,
                        VerificationStatus.USER_CORRECTED,
                    }
                ):
                    claims.append(claim)
                    continue

                valid_events = []
                for event_id in claim.evidence_event_ids:
                    event = self.service.repository.get_memory(event_id)
                    if isinstance(event, EventMemory) and evaluate(
                        event,
                        EligibilityPurpose.PROMOTE,
                        user_id=context.user_id,
                        repository=self.service.repository,
                    ).eligible:
                        valid_events.append(event)
                valid_sources = []
                for source_id in claim.source_memory_ids:
                    source = self.service.repository.get_memory(source_id)
                    if confirmed_profile_source(
                        source,
                        context.user_id,
                        self.service.repository.get_memory,
                        self.service.repository,
                    ):
                        valid_sources.append(source)

                minimum_evidence = 3 if claim.source_insight_ids else (
                    1 if claim.evidence_event_ids else 0
                )
                insufficient = (
                    len(valid_events) < minimum_evidence
                    or bool(claim.source_memory_ids) and not valid_sources
                )
                next_status = (
                    "needs_review"
                    if material_change or insufficient
                    else "current"
                )
                evidence_ids = [item.id for item in valid_events]
                source_ids = [item.id for item in valid_sources]
                versions = {
                    item.id: item.updated_at.isoformat()
                    for item in [*valid_events, *valid_sources]
                }
                content_changed = (
                    evidence_ids != claim.evidence_event_ids
                    or source_ids != claim.source_memory_ids
                    or versions != claim.evidence_versions
                    or next_status != claim.evidence_review_status
                )
                if not content_changed:
                    claims.append(claim)
                    continue
                history = list(claim.revision_history)
                history.append(
                    ProfileClaimRevision(
                        claim=claim.claim,
                        snapshot={
                            "reason": (
                                "material_content_change"
                                if material_change
                                else "insufficient_evidence"
                                if insufficient
                                else "evidence_refreshed"
                            ),
                            "evidence_event_ids": list(claim.evidence_event_ids),
                            "source_memory_ids": list(claim.source_memory_ids),
                            "evidence_versions": dict(claim.evidence_versions),
                        },
                    )
                )
                updated = claim.model_copy(
                    update={
                        "evidence_event_ids": evidence_ids,
                        "source_memory_ids": source_ids,
                        "evidence_versions": versions,
                        "evidence_review_status": next_status,
                        "source_completeness": (
                            "complete"
                            if next_status == "current" and bool(evidence_ids or source_ids)
                            else "incomplete"
                        ),
                        "revision_history": history[-20:],
                        "updated_at": utc_now(),
                    }
                )
                claims.append(updated)
                changed = True
                summary["updated_count"] += 1
                if material_change:
                    summary["material_change_count"] += 1
                elif insufficient:
                    summary["insufficient_evidence_count"] += 1
                else:
                    summary["evidence_refreshed_count"] += 1
            section_updates[section.value] = claims
        if not changed:
            return profile, summary
        return profile.model_copy(
            update={**section_updates, "updated_at": utc_now()}
        ), summary

    def _save_reconciled_profile(
        self,
        context: UpdateStepContext,
        commit_guard: _StepCommitGuard,
        profile: Any,
    ) -> None:
        from .profile_sources import profile_source_edges

        self.service.repository.save_memory_edge_transaction(
            memories=[profile],
            edges=profile_source_edges(
                profile,
                self.service.repository.list_edges(
                    context.user_id,
                    include_rejected=True,
                ),
                self.service.repository.get_memory,
            ),
            preserve_profile_review_state=True,
            before_write=commit_guard,
        )

    @staticmethod
    def _normalized_text(value: Any) -> str:
        return "".join(str(value or "").split()).lower()

    def _event_seed_ids(self, context: UpdateStepContext) -> list[str]:
        from .models import EventMemory

        event_ids: list[str] = []
        for memory_id in context.seed_memory_ids:
            node = self.service.repository.get_memory(memory_id)
            if isinstance(node, EventMemory):
                event_ids.append(node.id)
                continue
            for field in ("evidence_event_ids", "source_event_ids"):
                event_ids.extend(str(value) for value in getattr(node, field, []) if value)
        return list(dict.fromkeys(event_ids))

    @staticmethod
    def _summary(result: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "created_count",
            "auto_confirmed_count",
            "review_count",
            "updated_count",
            "evidence_refreshed_count",
            "insufficient_evidence_count",
            "material_change_count",
            "processed_event_count",
            "remaining_event_count",
            "candidate_event_count",
            "mode",
            "retrieval_mode",
            "message",
            "embedding_status",
            "embedding_operation_id",
            "outbound_summary",
        }
        summary = {key: result[key] for key in allowed if key in result}
        summary.setdefault("outcome", "completed")
        return summary

    @classmethod
    def _combined_summary(cls, results: list[dict[str, Any]]) -> dict[str, Any]:
        summaries = [cls._summary(result) for result in results]
        numeric_keys = {
            "created_count",
            "updated_count",
            "evidence_refreshed_count",
            "insufficient_evidence_count",
            "review_count",
        }
        combined = {
            key: sum(int(item.get(key) or 0) for item in summaries)
            for key in numeric_keys
        }
        combined["outcome"] = "completed"
        combined["processed_target_count"] = len(results)
        combined["outbound_summaries"] = [
            item["outbound_summary"]
            for item in summaries
            if item.get("outbound_summary")
        ]
        return combined
