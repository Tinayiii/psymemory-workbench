"""Durable DSH conversation writes over the existing extraction workflow.

This module owns only the DSH opt-in/write ledger and strict chat-review
adapter.  Extraction execution, leases, recovery, candidate promotion, and
review transactions remain owned by their existing domain workflows.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any, Callable, Collection
from uuid import UUID, uuid4

from .application_contracts import (
    ApiValidationError,
    require_scoped_review_command,
    required_text,
)
from .domain_commands import (
    DomainIdempotencyConflict,
    DomainNotFoundError,
    DomainRevisionConflict,
    DomainStateConflict,
    command_fingerprint,
    entity_revision,
)
from .enums import (
    EventStatus,
    InsightPayloadKind,
    MemoryOrigin,
    SensitivityLevel,
    SourceType,
    VerificationStatus,
)
from .extraction_operations import (
    OperationCapacityError,
    SourceBusyError,
    operation_public_payload,
    source_revision,
)
from .models import DialogueInsight, EventFact, EventMemory, utc_now
from .source_archive import (
    normalize_source_archive_text,
    source_archive_identity_from_text,
    source_review_reasons,
    source_archive_text,
    is_source_archive,
)


DSH_SETTINGS_SCHEMA = "psy-memory-dsh-settings/v1"
DSH_WRITE_TASK_SCHEMA = "psy-memory-dsh-write-task/v1"
DSH_TRIGGER_KINDS = frozenset({"explicit_save", "auto_organize"})
DSH_REVIEW_ACTIONS = frozenset({"confirm", "correct", "reject"})


def _parse_timestamp(value: Any, *, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ApiValidationError(
            f"{field}必须是有效时间",
            field=field,
            code="invalid_input",
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _timestamp_text(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


class DshWriteWorkflow:
    """Persist exact DSH user text and optionally start normal extraction."""

    def __init__(
        self,
        repository: Any,
        source_archive_workflow: Any,
        *,
        start_extraction: Callable[[dict[str, Any]], dict[str, Any]],
        review_insight: Callable[[str, dict[str, Any]], dict[str, Any]],
        allowed_review_kinds: Collection[str] = (InsightPayloadKind.MEANING.value,),
        host_scope_id: str = "dsh-desktop",
        clock: Callable[[], datetime] = utc_now,
        correct_archive: Callable | None = None,
    ) -> None:
        self.repository = repository
        self.source_archive_workflow = source_archive_workflow
        self.start_extraction = start_extraction
        self.review_insight = review_insight
        self.allowed_review_kinds = frozenset(str(item) for item in allowed_review_kinds)
        self.host_scope_id = str(host_scope_id).strip()
        self.clock = clock
        self.correct_archive = correct_archive
        if not self.host_scope_id:
            raise ValueError("host_scope_id不能为空")

    def _scope(self, user_id: Any, store_id: Any) -> tuple[str, str]:
        user = required_text({"user_id": user_id}, "user_id", 100, label="用户")
        store = required_text(
            {"store_id": store_id}, "store_id", 120, label="记忆库"
        )
        if store != str(self.repository.store_version_id):
            raise DomainStateConflict("记忆库已切换，请刷新后重试")
        return user, store

    @staticmethod
    def _operation_has_resume_work(operation: dict[str, Any] | None, source_id: str) -> bool:
        """Return whether the named source still has a persisted checkpoint to run."""

        if not operation:
            return True
        progress = operation.get("progress") or {}
        completed = {
            candidate.strip()
            for batch in (progress.get("completed_batches") or [])
            for candidate in str(batch).split(",")
            if candidate.strip()
        }
        if source_id in completed:
            return False
        outcome = (progress.get("source_outcomes") or {}).get(source_id)
        if isinstance(outcome, dict) and str(outcome.get("status") or "") in {
            "succeeded",
            "partial",
        }:
            return False
        return True

    def get_settings(self, *, user_id: str, store_id: str) -> dict[str, Any]:
        user, store = self._scope(user_id, store_id)
        result = self.repository.get_dsh_organization_settings(
            user_id=user,
            store_id=store,
            host_scope_id=self.host_scope_id,
        )
        if result.get("schema") != DSH_SETTINGS_SCHEMA:
            raise DomainStateConflict("DSH自动整理设置格式不受支持")
        return result

    def set_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        user, store = self._scope(payload.get("user_id"), payload.get("store_id"))
        if "enabled" not in payload or not isinstance(payload.get("enabled"), bool):
            raise ApiValidationError(
                "enabled必须是布尔值", field="enabled", code="invalid_input"
            )
        command_id = required_text(payload, "command_id", 200, label="命令标识")
        expected_revision = required_text(
            payload, "expected_revision", 200, label="设置版本"
        )
        result, receipt, replayed = self.repository.set_dsh_organization_settings(
            user_id=user,
            store_id=store,
            host_scope_id=self.host_scope_id,
            enabled=bool(payload["enabled"]),
            command_id=command_id,
            expected_revision=expected_revision,
            now=_timestamp_text(self.clock()),
        )
        response = dict(result)
        response["receipt"] = receipt.as_dict()
        if replayed:
            response["idempotent_replay"] = True
        return response

    def capture_cursor(
        self,
        *,
        user_id: str,
        store_id: str,
        conversation_id: str,
        generation: int,
    ) -> int | None:
        user, store = self._scope(user_id, store_id)
        conversation = required_text(
            {"conversation_id": conversation_id},
            "conversation_id",
            240,
            label="对话标识",
        )
        try:
            resolved_generation = int(generation)
        except (TypeError, ValueError) as exc:
            raise ApiValidationError(
                "generation必须是整数",
                field="generation",
                code="invalid_input",
            ) from exc
        if resolved_generation < 0:
            raise ApiValidationError(
                "generation不能小于0",
                field="generation",
                code="invalid_input",
            )
        return self.repository.get_dsh_capture_cursor(
            user_id=user,
            store_id=store,
            host_scope_id=self.host_scope_id,
            conversation_id=conversation,
            generation=resolved_generation,
        )

    def submit(self, payload: dict[str, Any]) -> dict[str, Any]:
        user, store = self._scope(payload.get("user_id"), payload.get("store_id"))
        trigger = str(payload.get("trigger") or "").strip()
        if trigger not in DSH_TRIGGER_KINDS:
            raise ApiValidationError(
                "trigger必须是 explicit_save 或 auto_organize",
                field="trigger",
                code="invalid_input",
            )
        idempotency_key = required_text(
            payload, "idempotency_key", 240, label="幂等键"
        )
        conversation_id = required_text(
            payload, "conversation_id", 240, label="对话标识"
        )
        conversation_created_at = _timestamp_text(
            _parse_timestamp(
                payload.get("conversation_created_at"),
                field="conversation_created_at",
            )
        )
        occurred_at = _timestamp_text(_parse_timestamp(
            payload.get('occurred_at') or conversation_created_at, field='occurred_at'))
        user_message_id = required_text(
            payload, "user_message_id", 1000, label="用户消息标识"
        )
        raw_text = required_text(payload, "user_text", 200_000, label="用户原文")
        user_text = normalize_source_archive_text(raw_text)
        if not user_text:
            raise ApiValidationError(
                "用户原文不能为空", field="user_text", code="required"
            )
        try:
            sensitivity = SensitivityLevel(str(payload.get("sensitivity") or "normal"))
        except ValueError as exc:
            raise ApiValidationError(
                "sensitivity取值无效",
                field="sensitivity",
                code="invalid_input",
            ) from exc
        through_seq = payload.get("through_seq")
        if through_seq is not None:
            try:
                through_seq = int(through_seq)
            except (TypeError, ValueError) as exc:
                raise ApiValidationError(
                    "through_seq必须是整数",
                    field="through_seq",
                    code="invalid_input",
                ) from exc
            if through_seq < 0:
                raise ApiValidationError(
                    "through_seq不能小于0",
                    field="through_seq",
                    code="invalid_input",
                )
        extract_requested = bool(
            payload.get("extract", trigger == "auto_organize")
        )
        settings_generation = payload.get("settings_generation")
        if trigger == "auto_organize":
            if settings_generation is None:
                raise ApiValidationError(
                    "自动整理必须包含设置代次",
                    field="settings_generation",
                    code="required",
                )
            try:
                settings_generation = int(settings_generation)
            except (TypeError, ValueError) as exc:
                raise ApiValidationError(
                    "settings_generation必须是整数",
                    field="settings_generation",
                    code="invalid_input",
                ) from exc
            if not extract_requested:
                raise ApiValidationError(
                    "自动整理任务必须启动提取",
                    field="extract",
                    code="invalid_input",
                )
        else:
            settings_generation = None

        if trigger == "auto_organize":
            # Reject excluded work before archive reconciliation can perform
            # any lazy maintenance write. The repository repeats these checks
            # atomically with task/source creation to close the race.
            settings = self.get_settings(user_id=user, store_id=store)[
                "auto_organize"
            ]
            if not settings["enabled"]:
                raise DomainStateConflict("自动整理尚未开启")
            if int(settings["generation"]) != int(settings_generation):
                raise DomainRevisionConflict("自动整理设置已变化，请刷新后重试")
            enabled_at = _parse_timestamp(
                settings["enabled_at"], field="enabled_at"
            )
            if _parse_timestamp(
                conversation_created_at, field="conversation_created_at"
            ) < enabled_at:
                raise DomainStateConflict("只会整理开启后新建的DSH对话")

        title = str(payload.get("title") or "DSH 对话原文").strip()[:120]
        now = self.clock()
        task_id = str(uuid4())
        text_sha256 = hashlib.sha256(user_text.encode("utf-8")).hexdigest()
        semantic_payload = {
            "user_id": user,
            "store_id": store,
            "host_scope_id": self.host_scope_id,
            "trigger": trigger,
            "settings_generation": settings_generation,
            "conversation_id": conversation_id,
            "conversation_created_at": conversation_created_at,
            "occurred_at": occurred_at,
            "user_message_id": user_message_id,
            "through_seq": through_seq,
            "source_text_sha256": text_sha256,
            "title": title,
            "sensitivity": sensitivity.value,
            "extract": extract_requested,
        }
        raw_ref = (
            f"dsh:{self.host_scope_id}:{conversation_id}:{task_id}#chunk-1"
        )
        # A model-selected, authenticated conversation is already an explicit
        # source. Length is a request/model budget, not an extra human-review gate.
        review_reasons = [reason for reason in source_review_reasons(user_text, sensitivity)
                          if reason != "chunk_too_long"]
        source = EventMemory(
            id=task_id,
            user_id=user,
            title=title,
            summary=user_text,
            fact=EventFact(what=user_text),
            occurred_at=_parse_timestamp(occurred_at, field='occurred_at'),
            source=SourceType.MANUAL,
            sensitivity=sensitivity,
            raw_ref=raw_ref,
            status=EventStatus.DRAFT,
            origin=MemoryOrigin.EXPLICIT_USER,
            verification_status=(
                VerificationStatus.UNREVIEWED
                if review_reasons
                else VerificationStatus.USER_CONFIRMED
            ),
            review_reasons=review_reasons,
            created_at=now,
            updated_at=now,
        )
        self.source_archive_workflow.prepare(user)
        task, _saved_source, replayed = (
            self.repository.create_dsh_write_task_with_source(
                task={
                    "id": task_id,
                    **semantic_payload,
                    "idempotency_key": idempotency_key,
                    "payload_fingerprint": command_fingerprint(semantic_payload),
                    "extract_requested": extract_requested,
                    "source_text_sha256": text_sha256,
                    "created_at": _timestamp_text(now),
                },
                source=source,
                archive_identity=source_archive_identity_from_text(user_text),
                normalized_text=user_text,
            )
        )
        if replayed:
            response = self.status(task["id"], user_id=user, store_id=store)
        elif extract_requested:
            response = self._start_or_recover(task)
        else:
            response = self.status(task["id"], user_id=user, store_id=store)
        if replayed:
            response["idempotent_replay"] = True
        return response

    def source_snapshot(self, source_id: str, *, user_id: str, store_id: str) -> dict:
        user, store = self._scope(user_id, store_id)
        source = self.repository.get_memory(source_id)
        if not isinstance(source, EventMemory) or source.user_id != user or not is_source_archive(source):
            raise DomainNotFoundError("原始档案不存在")
        return {"source_archive_id": source.id, "content": source_archive_text(source),
                "title": source.title, "source_revision": source_revision(source),
                "entity_revision": entity_revision(source), "store_id": store}

    def _source_action_with_connection(self, connection, source_id, user, store, expected_revision):
        from .dsh_publication import memory_action
        from .promotion import PromotionRepository
        repository = PromotionRepository(self.repository, connection)
        source = repository.get_memory(source_id)
        if not isinstance(source, EventMemory) or source.user_id != user or not is_source_archive(source):
            raise DomainNotFoundError("原始档案不存在")
        revision = source_revision(source)
        if expected_revision is not None and expected_revision != revision:
            raise DomainRevisionConflict("记忆来源已变化，请重新检索后操作")
        rows = connection.execute('''SELECT DISTINCT p.memory_id FROM dsh_memory_publications p
            LEFT JOIN dsh_task_retractions r ON r.user_id=p.user_id AND r.store_id=p.store_id AND r.task_id=p.task_id
            WHERE p.user_id=? AND p.store_id=? AND p.source_id=? AND p.source_revision=? AND r.task_id IS NULL''',
            (user, store, source_id, revision)).fetchall()
        for row in rows:
            node = repository.get_memory(row['memory_id'])
            if node is None or node.user_id != user:
                continue
            action = memory_action(repository, node)
            if action is not None and action['source_archive_id'] == source_id:
                return {'source_archive_id': source_id, 'store_id': store,
                        'source_revision': revision, 'entity_revision': entity_revision(source),
                        'content': source_archive_text(source), 'title': source.title,
                        'memory_action': action}
        raise DomainStateConflict("这份原文的记忆结果已撤回或失效，请重新检索")

    def source_action(self, source_id: str, *, user_id: str, store_id: str,
                      source_revision: str | None = None) -> dict:
        """Resolve a recall handle while its published source revision is current."""
        user, store = self._scope(user_id, store_id)
        with self.repository._connect() as connection:
            return self._source_action_with_connection(connection, source_id, user, store, source_revision)

    def retract_source(self, source_id: str, *, user_id: str, store_id: str,
                       idempotency_key: str, source_revision: str) -> dict:
        """Withdraw only publications derived from the addressed source revision."""
        user, store = self._scope(user_id, store_id)
        key = required_text({'idempotency_key': idempotency_key}, 'idempotency_key', 240)
        revision = required_text({'source_revision': source_revision}, 'source_revision', 240)
        with self.repository._connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            prior = connection.execute('''SELECT p.source_id, p.source_revision, p.task_id, p.memory_id
                FROM dsh_task_retractions r JOIN dsh_memory_publications p
                ON p.user_id=r.user_id AND p.store_id=r.store_id AND p.task_id=r.task_id
                WHERE r.user_id=? AND r.store_id=? AND r.command_id=?''', (user, store, key)).fetchall()
            if prior:
                if any(row['source_id'] != source_id or row['source_revision'] != revision for row in prior):
                    raise DomainIdempotencyConflict()
                rows = prior
            else:
                self._source_action_with_connection(connection, source_id, user, store, revision)
                rows = connection.execute('''SELECT p.task_id, p.memory_id FROM dsh_memory_publications p
                    LEFT JOIN dsh_task_retractions r ON r.user_id=p.user_id AND r.store_id=p.store_id AND r.task_id=p.task_id
                    WHERE p.user_id=? AND p.store_id=? AND p.source_id=? AND p.source_revision=? AND r.task_id IS NULL''',
                    (user, store, source_id, revision)).fetchall()
                for task_id in {row['task_id'] for row in rows}:
                    unrelated = connection.execute('''SELECT 1 FROM dsh_memory_publications
                        WHERE user_id=? AND store_id=? AND task_id=? AND (source_id<>? OR source_revision<>?) LIMIT 1''',
                        (user, store, task_id, source_id, revision)).fetchone()
                    if unrelated is not None:
                        raise DomainStateConflict("该任务包含其他原文，不能按单一来源扩大撤回范围")
                    connection.execute('INSERT OR IGNORE INTO dsh_task_retractions VALUES(?,?,?,?,?)',
                        (user, store, task_id, key, _timestamp_text(self.clock())))
            return {'source_archive_id': source_id, 'store_id': store, 'source_revision': revision,
                    'retracted': True, 'idempotent_replay': bool(prior),
                    'memory_count': len({row['memory_id'] for row in rows}),
                    'scope': 'source_revision'}

    @staticmethod
    def _batch_id(value: Any) -> str:
        try:
            result = str(UUID(str(value)))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ApiValidationError("批次标识无效", field="batch_id", code="invalid_input") from exc
        if result != str(value):
            raise ApiValidationError("批次标识格式无效", field="batch_id", code="invalid_input")
        return result

    def batch_plan(self, *, user_id: str, store_id: str) -> dict[str, Any]:
        user, store = self._scope(user_id, store_id)
        existing = {
            (task["source_archive_id"], task["source_revision"])
            for task in self.repository.list_dsh_extraction_tasks(user_id=user, store_id=store)
            if task["status"] != "superseded"
        }
        entries, _ = self.source_archive_workflow.archive_entries(user, reconcile=False)
        months: dict[str, list[dict[str, str]]] = {}
        for entry in entries:
            source_id = str(entry.get("id") or "")
            if (not entry.get("eligible") or not source_id
                    or entry.get("extraction_status") not in {"unextracted", "pending_reextract"}):
                continue
            # The archive API's source_revision is its entity edit revision.
            # Extraction validates the prompt-input revision instead.
            revision = source_revision(EventMemory.model_validate(entry))
            if (source_id, revision) in existing:
                continue
            date = (str(entry.get("occurred_at") or entry.get("occurred_at_raw") or "")
                    if entry.get("occurred_at_status") == "valid" else "")
            match = re.match(r"^(\d{4})[-./](\d{2})", date)
            month = (f"{match.group(1)}-{match.group(2)}"
                     if match and 1 <= int(match.group(2)) <= 12 else "undated")
            months.setdefault(month, []).append({"id": source_id, "revision": revision})
        return {
            "store_id": store,
            "months": [
                {"key": key, "count": len(items), "sources": items}
                for key, items in sorted(months.items(), reverse=True)
            ],
            "total": sum(map(len, months.values())),
        }

    def start_batch(self, payload: dict[str, Any]) -> dict[str, Any]:
        user, store = self._scope(payload.get("user_id"), payload.get("store_id"))
        batch_id = self._batch_id(payload.get("batch_id"))
        requested = payload.get("sources")
        if not isinstance(requested, list) or not requested or len(requested) > 5000:
            raise ApiValidationError("请勾选 1 至 5000 篇待提取原文", field="sources", code="invalid_input")
        items: list[tuple[str, str]] = []
        for item in requested:
            if not isinstance(item, dict):
                raise ApiValidationError("原文选择格式无效", field="sources", code="invalid_input")
            source_id = str(item.get("id") or "").strip()
            revision = str(item.get("revision") or "").strip()
            if not source_id or len(source_id) > 100 or not revision or len(revision) > 240:
                raise ApiValidationError("原文标识或版本无效", field="sources", code="invalid_input")
            items.append((source_id, revision))
        if len(set(items)) != len(items) or len({item[0] for item in items}) != len(items):
            raise ApiValidationError("同一篇原文不能重复选择", field="sources", code="invalid_input")
        existing = self.repository.list_dsh_extraction_tasks(
            user_id=user, store_id=store, batch_id=batch_id,
        )
        if existing:
            if {(task["source_archive_id"], task["source_revision"]) for task in existing} != set(items):
                raise DomainIdempotencyConflict()
            return self.batch_status(batch_id, user_id=user, store_id=store)
        planned = {
            (source["id"], source["revision"])
            for month in self.batch_plan(user_id=user, store_id=store)["months"]
            for source in month["sources"]
        }
        if not set(items) <= planned:
            raise DomainRevisionConflict("待提取原文已变化，请刷新月份数量后重试")
        prior = self.extraction_overview(user_id=user, store_id=store) if payload.get("retry_previous") is True else None
        retries = ([(item["task_id"], item["revision"]) for item in prior["documents"] if item["auto_retryable"]]
                   if prior and not prior["acknowledged"] else [])
        self.repository.create_dsh_extraction_batch(
            user_id=user, store_id=store, batch_id=batch_id, items=items,
            host_scope_id=self.host_scope_id, created_at=_timestamp_text(self.clock()),
            retries=retries, retry_notice=prior["notice"] if retries else None,
        )
        return self.batch_status(batch_id, user_id=user, store_id=store)

    @staticmethod
    def _failure_hint(error: dict[str, Any] | None) -> dict[str, str] | None:
        if not error:
            return None
        code = str(error.get("error_code") or "extraction_failed")
        message = str(error.get("message") or "")
        if code == "model_call_failed":
            if "HTTP 402" in message or re.search(r"insufficient[_ -]?(balance|quota|credit)", message, re.I):
                code = "model_balance"
            elif "HTTP 429" in message:
                code = "model_rate_limited"
            elif "HTTP 401" in message or "HTTP 403" in message:
                code = "model_auth"
            elif "无法连接模型接口" in message or "模型请求超时" in message:
                code = "model_network"
        hints = {
            "model_balance": "模型账户余额或额度不足；处理账户问题后可重新提取。",
            "model_auth": "模型授权失败；检查密钥后可重新提取。",
            "model_rate_limited": "模型服务限流；稍后可重新提取。",
            "model_network": "连接模型失败；网络恢复后可重新提取。",
            "model_blocked": "模型或原文外发设置阻止提取；检查设置后可重新提取。",
            "source_changed": "原文已变化；请基于最新原文重新选择。",
        }
        return {"error_code": code, "message": hints.get(code, "提取未完成；检查模型服务后可重新提取。")}

    @staticmethod
    def _progress_state(task: dict[str, Any]) -> str:
        if task["status"] == "candidates_ready":
            return "completed"
        if task["status"] == "extracting":
            return "extracting"
        if (task["status"] == "source_saved" and task["trigger"] == "explicit_save"
                and str(task["conversation_id"]).startswith(("batch:", "queued-archive:"))):
            return "waiting"
        return "failed"

    def _refresh_extraction_task(self, task, *, user_id, store_id):
        try:
            current = self.status(task["id"], user_id=user_id, store_id=store_id)["task"]
        except DomainStateConflict:
            return {**task, "status": "superseded", "error": {"error_code": "source_changed"}}
        return {**task, **current}

    def _extraction_summary(self, tasks: list[dict[str, Any]], *, user_id: str, store_id: str,
                            refresh: bool = True) -> dict[str, Any]:
        counts = {"total": len(tasks), "completed": 0, "extracting": 0, "waiting": 0, "failed": 0}
        failures: list[dict[str, str]] = []
        for task in tasks:
            if refresh and task["status"] == "extracting":
                task = self._refresh_extraction_task(task, user_id=user_id, store_id=store_id)
            state = self._progress_state(task)
            counts[state] += 1
            if state != "failed":
                continue
            hint = self._failure_hint(task.get("error"))
            if not hint:
                hint = ({"error_code": "not_queued", "message": "这篇原文尚未开始提取，可在原文中重新发起。"}
                        if task["status"] == "source_saved" else
                        {"error_code": "extraction_failed", "message": "提取未完成，可在原文核对后重试。"})
            failures.append({"source_id": task["source_archive_id"], **hint})
        counts["failures"] = failures[:20]
        counts["more_failures"] = max(0, len(failures) - 20)
        return counts

    def batch_status(self, batch_id: str, *, user_id: str, store_id: str) -> dict[str, Any]:
        user, store = self._scope(user_id, store_id)
        batch = self._batch_id(batch_id)
        tasks = self.repository.list_dsh_extraction_tasks(
            user_id=user, store_id=store, batch_id=batch,
        )
        if not tasks:
            raise DomainNotFoundError("提取批次不存在")
        return {"batch_id": batch, "store_id": store,
                **self._extraction_summary(tasks, user_id=user, store_id=store)}

    def _latest_extraction_tasks(self, user: str, store: str) -> list[dict[str, Any]]:
        by_source: dict[str, dict[str, Any]] = {}
        for task in self.repository.list_dsh_extraction_tasks(
            user_id=user, store_id=store, include_attempts=True,
        ):
            by_source[task["source_archive_id"]] = task
        return list(by_source.values())

    def extraction_overview(self, *, user_id: str, store_id: str) -> dict[str, Any]:
        user, store = self._scope(user_id, store_id)
        tasks = [
            self._refresh_extraction_task(task, user_id=user, store_id=store)
            if task["status"] == "extracting" else task
            for task in self._latest_extraction_tasks(user, store)
        ]

        def start(task):
            return _parse_timestamp(task["retry_started_at"] or task["created_at"], field="created_at")

        # Overlapping runs share the board. Once they settle, a new run starts
        # a fresh board. Auto-retried tasks start with the newly selected batch.
        current: list[dict[str, Any]] = []
        end = None
        for task in sorted(tasks, key=start):
            started = start(task)
            active = self._progress_state(task) in {"waiting", "extracting"}
            finished = None if active else max(started, _parse_timestamp(task["updated_at"], field="updated_at"))
            if not current or (end is not None and started > end):
                current = [task]
                end = finished
            else:
                current.append(task)
                end = max(end, finished) if end is not None and finished is not None else None

        documents, resolved = [], []
        retryable_batches: dict[str, int] = {}
        for task in current:
            if task["status"] in {"failed", "partial_failure"} and self._managed_archive_task(task):
                task = self._refresh_extraction_task(task, user_id=user, store_id=store)
            retryable = (task["status"] in {"failed", "partial_failure"}
                         and self._managed_archive_task(task) and bool(task.get("retryable")))
            if retryable and task["conversation_id"].startswith("batch:"):
                batch = task["conversation_id"].removeprefix("batch:")
                retryable_batches[batch] = retryable_batches.get(batch, 0) + 1
            resolved.append(task)
            documents.append({
                "source_id": task["source_archive_id"], "status": self._progress_state(task),
                "task_id": task["id"], "revision": task["updated_at"],
                "retryable": retryable, "auto_retryable": retryable and not task["retry_started_at"],
            })
        notice = command_fingerprint(sorted(
            (task["id"], task["retry_started_at"] or task["created_at"]) for task in current
        ))
        acknowledged = bool(current) and self.repository.dsh_extraction_notice_dismissed(
            user_id=user, store_id=store, notice_id=notice,
        )
        return {"store_id": store, "notice": notice, "acknowledged": acknowledged, "documents": documents,
                "retryable_batches": [{"batch_id": batch, "count": count}
                                      for batch, count in retryable_batches.items()],
                **self._extraction_summary(resolved, user_id=user, store_id=store, refresh=False)}

    @staticmethod
    def _managed_archive_task(task: dict[str, Any]) -> bool:
        return (task["trigger"] == "explicit_save"
                and task["conversation_id"].startswith(("batch:", "queued-archive:")))

    def acknowledge_progress(self, payload: dict[str, Any]) -> dict[str, Any]:
        user, store = self._scope(payload.get("user_id"), payload.get("store_id"))
        notice = required_text(payload, "notice", 128)
        current = self.extraction_overview(user_id=user, store_id=store)
        if current["notice"] != notice or not current["total"] or current["extracting"] or current["waiting"]:
            raise DomainRevisionConflict("提取进度已变化，请查看最新进度")
        self.repository.dismiss_dsh_extraction_notice(user_id=user, store_id=store, notice_id=notice)
        return {"notice": notice, "acknowledged": True}

    def _progress_retry_targets(self, requested, *, user: str, store: str) -> list[tuple[str, str]]:
        if requested is None or requested == []:
            return []
        if (not isinstance(requested, list) or len(requested) > 5000 or any(
            not isinstance(entry, dict) or not isinstance(entry.get("task_id"), str)
            or not isinstance(entry.get("revision"), str) for entry in requested
        )):
            raise ApiValidationError("失败任务选择无效", field="retry_tasks", code="invalid_input")
        versions = {entry["task_id"]: entry["revision"] for entry in requested}
        targets = []
        for task in self._latest_extraction_tasks(user, store):
            expected = versions.get(task["id"])
            if (not expected or expected != task["updated_at"] or not self._managed_archive_task(task)
                    or task["status"] not in {"failed", "partial_failure"}):
                continue
            current = self._refresh_extraction_task(task, user_id=user, store_id=store)
            if current.get("retryable") and current["updated_at"] == expected:
                targets.append((task["id"], expected))
        return targets

    def retry_progress(self, payload: dict[str, Any]) -> dict[str, Any]:
        user, store = self._scope(payload.get("user_id"), payload.get("store_id"))
        command = required_text(payload, "command_id", 100)
        targets = self._progress_retry_targets(payload.get("retry_tasks"), user=user, store=store)
        now = _timestamp_text(self.clock())
        requeued = sum(self.repository.reserve_dsh_retry_request(
            user_id=user, store_id=store, task_id=task_id, created_at=now,
            idempotency_key=f"dsh-archive-retry:{command}:{task_id}", expected_queue_revision=revision,
        ) for task_id, revision in targets)
        return {"requeued": requeued}

    def retry_batch(self, batch_id: str, *, user_id: str, store_id: str, command_id: str) -> dict[str, Any]:
        user, store = self._scope(user_id, store_id)
        batch = self._batch_id(batch_id)
        command = required_text({"command_id": command_id}, "command_id", 100)
        tasks = self.repository.list_dsh_extraction_tasks(
            user_id=user, store_id=store, batch_id=batch,
        )
        if not tasks:
            raise DomainNotFoundError("提取批次不存在")
        requeued = 0
        for task in tasks:
            current = self.status(task["id"], user_id=user, store_id=store)
            if not current["task"]["retryable"] or current["task"]["status"] not in {"failed", "partial_failure"}:
                continue
            retried = self.retry(
                task["id"], user_id=user, store_id=store,
                idempotency_key=f"dsh-batch-retry:{command}:{task['id']}",
                defer_start=True,
            )
            requeued += int(bool(retried["task"].get("queued")))
        return {**self.batch_status(batch, user_id=user, store_id=store), "requeued": requeued}

    def start_queued_task(self, task_id: str, *, user_id: str, store_id: str) -> dict[str, Any]:
        user, store = self._scope(user_id, store_id)
        task = self.repository.get_dsh_write_task(task_id, user_id=user, store_id=store)
        if not task or task["status"] != "source_saved" or not task["extract_requested"] or task["trigger"] != "explicit_save":
            raise DomainStateConflict("这篇原文不在提取队列中")
        return self._start_or_recover(task)

    def extract_source(self, source_id: str, payload: dict, *, defer_start: bool = False) -> dict:
        """Use an existing imported/corrected source in the same extraction workflow."""
        user, store = self._scope(payload.get("user_id"), payload.get("store_id"))
        key = required_text(payload, "idempotency_key", 240)
        requested_revision = required_text(payload, "source_revision", 240)
        batch_id = self._batch_id(payload.get("batch_id")) if payload.get("batch_id") else None
        semantic = {"user_id": user, "store_id": store, "source_id": source_id,
                    "source_revision": requested_revision, "extract": True}
        if batch_id:
            semantic["batch_id"] = batch_id
        existing = self.repository.get_dsh_write_task_by_key(user_id=user, store_id=store, idempotency_key=key)
        if existing is not None:
            if existing["payload_fingerprint"] != command_fingerprint(semantic):
                raise DomainIdempotencyConflict()
            result = self.status(existing["id"], user_id=user, store_id=store)
            result["idempotent_replay"] = True
            return result
        snapshot = self.source_snapshot(source_id, user_id=user, store_id=store)
        if requested_revision != snapshot["source_revision"]:
            raise DomainRevisionConflict("原文已变化，请重新读取后提取")
        source = self.repository.get_memory(source_id)
        now = _timestamp_text(self.clock())
        task, _, replayed = self.repository.create_dsh_write_task_with_source(
            task={"id": str(uuid4()), "user_id": user, "store_id": store,
                  "host_scope_id": self.host_scope_id, "trigger": "explicit_save",
                  "idempotency_key": key, "payload_fingerprint": command_fingerprint(semantic),
                  "conversation_id": (f"batch:{batch_id}" if batch_id else
                                      f"queued-archive:{source_id}" if defer_start else
                                      f"archive:{source_id}"),
                  "conversation_created_at": now,
                  "user_message_id": source_id, "source_text_sha256": hashlib.sha256(snapshot["content"].encode()).hexdigest(),
                  "extract_requested": True, "created_at": now},
            source=source, archive_identity=source_archive_identity_from_text(snapshot["content"]),
            normalized_text=normalize_source_archive_text(snapshot["content"]),
            expected_source_revision=snapshot["source_revision"],
        )
        if replayed or defer_start:
            return self.status(task["id"], user_id=user, store_id=store)
        return self._start_or_recover(task)

    def correct_source(self, source_id: str, payload: dict, *, require_publication: bool = False,
                       defer_start: bool = False) -> dict:
        user, store = self._scope(payload.get("user_id"), payload.get("store_id"))
        key = required_text(payload, "idempotency_key", 200)
        requested_revision = required_text(payload, "source_revision", 240)
        prior = self.repository.get_domain_command_record(user, key)
        if prior is not None:
            if prior["store_id"] != store or prior["command_type"] != "source.correct" or prior["subject_id"] != source_id:
                raise DomainIdempotencyConflict()
            before = EventMemory.model_validate(prior["before_snapshot"])
            if source_revision(before) != requested_revision:
                raise DomainIdempotencyConflict()
            expected_revision = entity_revision(before)
        else:
            if require_publication:
                self.source_action(source_id, user_id=user, store_id=store, source_revision=requested_revision)
            snapshot = self.source_snapshot(source_id, user_id=user, store_id=store)
            if snapshot["source_revision"] != requested_revision:
                raise DomainRevisionConflict("原文已变化，请重新读取后修改")
            # This CAS comes from the same read as the source revision check.
            expected_revision = snapshot["entity_revision"]
        if self.correct_archive is None:
            raise DomainStateConflict("原文修改服务未绑定")
        corrected = self.correct_archive(source_id, {"user_id": user, "store_id": store,
            "command_id": key, "expected_revision": expected_revision, "content": payload.get("content")})
        corrected_source = EventMemory.model_validate(corrected["archive"])
        corrected_id = corrected.get("duplicate_id") or corrected_source.id
        # Use the committed command result, never a later concurrent revision.
        result = self.extract_source(corrected_id, {**payload, "idempotency_key": f"extract:{key}",
                                                   "source_revision": source_revision(corrected_source)},
                                     defer_start=defer_start)
        result["source_corrected"] = True
        return result

    def retry(
        self,
        task_id: str,
        *,
        user_id: str,
        store_id: str,
        idempotency_key: str,
        defer_start: bool = False,
    ) -> dict[str, Any]:
        """Retry extraction for the same persisted task and source revision.

        The command reservation is intentionally fail-closed: a replay of the
        same key never dispatches. If the process stops after reservation but
        before launch, the user must issue a new explicit retry command, whose
        authoritative user event produces a new key.
        """

        user, store = self._scope(user_id, store_id)
        retry_key = required_text(
            {"idempotency_key": idempotency_key},
            "idempotency_key",
            240,
            label="重试幂等键",
        )
        task = self.repository.get_dsh_write_task(
            str(task_id),
            user_id=user,
            store_id=store,
        )
        if task is None:
            raise DomainNotFoundError("DSH写入任务不存在")
        if not task["extract_requested"]:
            raise DomainStateConflict("这个任务只保存原文，没有请求提取")
        current = self.status(task["id"], user_id=user, store_id=store)
        if current["task"].get("retracted"):
            raise DomainStateConflict("已撤回的整理任务不能重试，请重新选择需要整理的原文")
        if current["task"].get("queued"):
            return current
        reserved_task_id = self.repository.get_dsh_retry_request_task_id(
            user_id=user,
            store_id=store,
            idempotency_key=retry_key,
        )
        if reserved_task_id is not None:
            if reserved_task_id != task["id"]:
                raise DomainIdempotencyConflict()
            current["idempotent_replay"] = True
            return current
        if current["task"]["status"] in {
            "extracting",
            "candidates_ready",
            "superseded",
        }:
            return current
        if current["task"]["status"] == "partial_failure":
            operation = current.get("operation")
            if not self._operation_has_resume_work(
                operation,
                str(current["task"].get("source_archive_id") or ""),
            ):
                return current
        if task["trigger"] == "auto_organize":
            settings = self.get_settings(user_id=user, store_id=store)[
                "auto_organize"
            ]
            if not settings["enabled"]:
                raise DomainStateConflict("自动整理尚未开启")
            if int(settings["generation"]) != int(task["settings_generation"]):
                raise DomainRevisionConflict("自动整理设置已变化，请重新发起整理")
            enabled_at = _parse_timestamp(
                settings["enabled_at"],
                field="enabled_at",
            )
            if _parse_timestamp(
                task["conversation_created_at"],
                field="conversation_created_at",
            ) < enabled_at:
                raise DomainStateConflict("只会整理开启后新建的DSH对话")
        first_attempt = self.repository.reserve_dsh_retry_request(
            user_id=user,
            store_id=store,
            idempotency_key=retry_key,
            task_id=task["id"],
            created_at=_timestamp_text(self.clock()),
            expected_queue_revision=current["task"]["updated_at"] if defer_start else None,
        )
        if not first_attempt:
            replay = self.status(task["id"], user_id=user, store_id=store)
            replay["idempotent_replay"] = True
            return replay
        if defer_start:
            return self.status(task["id"], user_id=user, store_id=store)
        return self._start_or_recover(task)

    def _start_or_recover(self, task: dict[str, Any]) -> dict[str, Any]:
        current = self.status(
            task["id"], user_id=task["user_id"], store_id=task["store_id"]
        )
        current_task = current["task"]
        if current_task["status"] in {
            "extracting",
            "candidates_ready",
            "superseded",
        }:
            return current
        source_id = current_task["source_archive_id"]
        active = self.repository.active_source_archive_claims(
            task["user_id"],
            include_source_revision=True,
        ).get(source_id)
        if active is not None:
            if (
                active.get("source_revision") != current_task["source_revision"]
                or active.get("store_id") != current_task["store_id"]
            ):
                self.repository.update_dsh_write_task(
                    task["id"],
                    user_id=task["user_id"],
                    store_id=task["store_id"],
                    status="failed",
                    error={
                        "error_code": "source_claim_mismatch",
                        "message": "当前提取占用不属于这次保存的原文版本，请稍后重试",
                    },
                    updated_at=_timestamp_text(self.clock()),
                )
                return self.status(
                    task["id"], user_id=task["user_id"], store_id=task["store_id"]
                )
            self.repository.update_dsh_write_task(
                task["id"],
                user_id=task["user_id"],
                store_id=task["store_id"],
                status="extracting",
                extraction_operation_id=active["operation_id"],
                updated_at=_timestamp_text(self.clock()),
            )
            return self.status(
                task["id"], user_id=task["user_id"], store_id=task["store_id"]
            )
        try:
            source_node = self.repository.get_memory(source_id)
            source_state = self.repository.source_archive_extraction_states(task["user_id"], [source_node]).get(source_id, {})
            started = self.start_extraction(
                {
                    "user_id": task["user_id"],
                    "event_id": source_id,
                    "mode": "reextract" if source_state.get("status") in {"pending_reextract", "extracted"} else "initial",
                    "force_reextract": source_state.get("status") == "extracted",
                    "expected_source_revision": current_task["source_revision"],
                    **(
                        {
                            "resume_operation_id": str(
                                (current.get("operation") or {}).get("operation_id")
                            )
                        }
                        if str((current.get("operation") or {}).get("status") or "")
                        in {"failed", "interrupted", "partially_succeeded"}
                        and self._operation_has_resume_work(
                            current.get("operation"), source_id
                        )
                        else {}
                    ),
                }
            )
            operation = started.get("operation") if isinstance(started, dict) else None
            operation_id = str(
                (operation or {}).get("operation_id")
                or (operation or {}).get("id")
                or ""
            ).strip()
            if not operation_id:
                raise DomainStateConflict("提取工作流没有返回持久化操作标识")
            self.repository.update_dsh_write_task(
                task["id"],
                user_id=task["user_id"],
                store_id=task["store_id"],
                status="extracting",
                extraction_operation_id=operation_id,
                updated_at=_timestamp_text(self.clock()),
            )
        except OperationCapacityError:
            # The durable source_saved row is the queue. The DSH dispatcher
            # retries it when one of the two extraction slots becomes free.
            pass
        except SourceBusyError as exc:
            if not exc.operation_id:
                raise
            busy = self.repository.get_extraction_operation(
                exc.operation_id,
                task["user_id"],
                store_id=task["store_id"],
            )
            busy_revision = str(
                ((busy or {}).get("progress") or {})
                .get("source_revisions", {})
                .get(source_id, "")
            )
            if busy_revision != current_task["source_revision"]:
                self.repository.update_dsh_write_task(
                    task["id"],
                    user_id=task["user_id"],
                    store_id=task["store_id"],
                    status="failed",
                    error={
                        "error_code": "source_claim_mismatch",
                        "message": "当前提取占用不属于这次保存的原文版本，请稍后重试",
                    },
                    updated_at=_timestamp_text(self.clock()),
                )
            else:
                self.repository.update_dsh_write_task(
                    task["id"],
                    user_id=task["user_id"],
                    store_id=task["store_id"],
                    status="extracting",
                    extraction_operation_id=exc.operation_id,
                    updated_at=_timestamp_text(self.clock()),
                )
        except Exception as exc:
            self.repository.update_dsh_write_task(
                task["id"],
                user_id=task["user_id"],
                store_id=task["store_id"],
                status="failed",
                error={
                    "error_code": getattr(exc, "error_code", "extraction_failed"),
                    "message": str(exc),
                },
                updated_at=_timestamp_text(self.clock()),
            )
        return self.status(
            task["id"], user_id=task["user_id"], store_id=task["store_id"]
        )

    def status(
        self,
        task_id: str,
        *,
        user_id: str,
        store_id: str,
    ) -> dict[str, Any]:
        user, store = self._scope(user_id, store_id)
        task = self.repository.get_dsh_write_task(
            str(task_id), user_id=user, store_id=store
        )
        if task is None:
            raise DomainNotFoundError("DSH写入任务不存在")
        source = self.repository.get_memory(task["source_archive_id"])
        if not isinstance(source, EventMemory) or source.user_id != user:
            raise DomainStateConflict("DSH写入任务的原始档案不存在")
        current_revision = source_revision(source)
        operation = None
        extraction_state = self.repository.source_archive_extraction_states(
            user, [source]
        ).get(source.id, {})
        extraction_status = str(extraction_state.get("status") or "unavailable")
        next_status = task["status"]
        error = task.get("error")
        if task.get("extraction_operation_id"):
            operation = self.repository.get_extraction_operation(
                str(task["extraction_operation_id"]),
                user,
                store_id=store,
                include_input=True,
            )
        input_revisions = (operation or {}).get("input", {}).get(
            "source_revisions", []
        )
        if isinstance(input_revisions, dict):
            operation_started_revision = str(input_revisions.get(source.id) or "")
        else:
            operation_started_revision = next(
                (
                    str(item.get("revision") or "")
                    for item in input_revisions
                    if isinstance(item, dict) and item.get("source_id") == source.id
                ),
                "",
            )
        operation_current_revision = str(
            ((operation or {}).get("progress") or {})
            .get("source_revisions", {})
            .get(source.id, "")
        )
        operation_owns_current_revision = bool(
            operation_started_revision == task["source_revision"]
            and operation_current_revision == current_revision
        )
        if (
            current_revision != task["source_revision"]
            and not operation_owns_current_revision
        ):
            next_status = "superseded"
            error = {
                "error_code": "source_changed",
                "message": "原始档案已被用户修改，不会自动覆盖或继续提取",
            }
        elif task["status"] == "source_saved" and task["extract_requested"] and task["trigger"] == "explicit_save" and str(task["conversation_id"]).startswith(("batch:", "queued-archive:")):
            # A queued retry retains its previous operation for checkpoint
            # resume; that old terminal status must not hide the queue state.
            next_status, error = "source_saved", None
        elif task.get("extraction_operation_id"):
            operation_status = str((operation or {}).get("status") or "")
            if operation_status == "running":
                next_status, error = "extracting", None
            elif operation_status == "succeeded":
                next_status, error = "candidates_ready", None
            elif operation_status == "partially_succeeded":
                next_status = "partial_failure"
                error = (operation or {}).get("error")
            elif operation_status in {"failed", "interrupted"}:
                # A worker can stop after committing the last batch but before
                # it writes the terminal operation row.  The checkpoint is the
                # authority in that race: expose the committed result instead
                # of asking the user to run a duplicate extraction.
                if not self._operation_has_resume_work(operation, source.id):
                    outcome = ((operation or {}).get("progress") or {}).get(
                        "source_outcomes", {}
                    ).get(source.id)
                    if isinstance(outcome, dict) and str(
                        outcome.get("status") or ""
                    ) == "partial":
                        next_status = "partial_failure"
                    else:
                        next_status = "candidates_ready"
                    error = None
                else:
                    next_status = "failed"
                    error = (operation or {}).get("error")
        elif not task["extract_requested"]:
            next_status, error = "source_saved", None
        elif next_status in {"candidates_ready", "extracting"}:
            # Older clients inferred completion from the shared source state.
            # Without this task's operation there is no completed extraction to report.
            next_status, error = "source_saved", None

        if next_status != task["status"] or error != task.get("error"):
            task = self.repository.update_dsh_write_task(
                task["id"],
                user_id=user,
                store_id=store,
                status=next_status,
                error=error,
                updated_at=_timestamp_text(self.clock()),
            )
        from .dsh_publication import publish_task_results, task_results
        if task["status"] == "candidates_ready" and task["extract_requested"]:
            publish_task_results(self.repository, task, source, _timestamp_text(self.clock()))
        retryable = bool(
            task["extract_requested"]
            and task["status"] in {"source_saved", "failed", "partial_failure"}
            and (
                current_revision == task["source_revision"]
                or operation_owns_current_revision
            )
            and extraction_status in {"unextracted", "pending_reextract", "extracted"}
            and self._operation_has_resume_work(operation, source.id)
        )
        public_task = {
            key: value
            for key, value in task.items()
            if key
            not in {
                "payload_fingerprint",
                "source_text_sha256",
                "idempotency_key",
                "extract_requested",
            }
        }
        public_task["retryable"] = retryable
        public_task["queued"] = bool(task["extract_requested"] and task["status"] == "source_saved"
                                     and task["trigger"] == "explicit_save"
                                     and str(task["conversation_id"]).startswith(("batch:", "queued-archive:")))
        if public_task["queued"]:
            public_task["retryable"] = False
        with self.repository._connect() as connection:
            retracted = connection.execute(
                "SELECT 1 FROM dsh_task_retractions WHERE user_id=? AND store_id=? AND task_id=?",
                (user, store, task["id"]),
            ).fetchone() is not None
        public_task["retracted"] = retracted
        if retracted:
            public_task["retryable"] = False
        public_task["extract"] = bool(task["extract_requested"])
        public_operation = (
            operation_public_payload(operation, include_sources=True)
            if operation is not None
            else None
        )
        return {
            "schema": DSH_WRITE_TASK_SCHEMA,
            "task": public_task,
            "source": {
                "id": source.id,
                "revision": current_revision,
                "extraction_status": extraction_status,
            },
            "operation": public_operation,
            "idempotent_replay": False,
            "results": task_results(self.repository, task),
        }

    def retract(self, task_id, *, user_id, store_id, idempotency_key):
        user, store = self._scope(user_id, store_id)
        command = required_text({"key": idempotency_key}, "key", 240)
        task = self.repository.get_dsh_write_task(task_id, user_id=user, store_id=store)
        if task is None:
            raise DomainNotFoundError("DSH写入任务不存在")
        with self.repository._connect() as connection:
            connection.execute("INSERT OR IGNORE INTO dsh_task_retractions VALUES(?,?,?,?,?)",
                               (user, store, task_id, command, _timestamp_text(self.clock())))
        result = self.status(task_id, user_id=user, store_id=store)
        result["retracted"] = True
        result["message"] = "这次整理的结果已停止用于记忆检索；原文仍保留在档案中。"
        return result

    def review(self, candidate_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        user, store = self._scope(payload.get("user_id"), payload.get("store_id"))
        action = str(payload.get("action") or "").strip().lower()
        if action not in DSH_REVIEW_ACTIONS:
            raise ApiValidationError(
                "action必须是 confirm、correct 或 reject",
                field="action",
                code="invalid_input",
            )
        require_scoped_review_command(
            payload,
            store_id=store,
            action_label="审核",
        )
        if action == "correct" and not str(payload.get("edited_claim") or "").strip():
            raise ApiValidationError(
                "修正审核必须提供修正后的内容",
                field="edited_claim",
                code="required",
            )
        candidate = self.repository.get_memory(str(candidate_id))
        if not isinstance(candidate, DialogueInsight) or candidate.user_id != user:
            raise DomainNotFoundError("待确认洞察不存在")
        kind = (
            candidate.payload_kind.value
            if isinstance(candidate.payload_kind, InsightPayloadKind)
            else str(candidate.payload_kind)
        )
        if kind not in self.allowed_review_kinds:
            raise DomainStateConflict("这类候选尚未开放DSH聊天审核")
        return self.review_insight(
            candidate.id,
            {
                **payload,
                "user_id": user,
                "store_id": store,
                "action": action,
            },
        )


def bind_dsh_write_workflow(
    application: Any,
    *,
    allowed_review_kinds: Collection[str] = (InsightPayloadKind.MEANING.value,),
    host_scope_id: str = "dsh-desktop",
) -> DshWriteWorkflow:
    """Bind the thin DSH adapter to an existing LocalProductService."""

    return DshWriteWorkflow(
        application.repository,
        application.source_archive_workflow,
        start_extraction=application.extraction_workflow.start_chunk_extraction,
        review_insight=application.confirm_insight,
        correct_archive=application.correct_source_archive,
        allowed_review_kinds=allowed_review_kinds,
        host_scope_id=host_scope_id,
    )
