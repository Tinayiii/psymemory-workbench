"""Event extraction application workflow.

The compatibility façade delegates the source-to-event lifecycle here.
"""

from __future__ import annotations

from .resource_candidates import resource_event_version
from .basic_facts import basic_facts_from_extraction

import hashlib
import json
import threading
import traceback
from typing import Any, Callable
from uuid import uuid4

from .application_contracts import (
    ApiValidationError,
    required_text as _required_text,
    serialize_node as _serialize,
)
from .conversation_archive import conversation_extraction_contexts
from .domain_commands import DomainCommandError
from .enums import (
    EdgeStatus,
    EdgeType,
    EventStatus,
    InsightPayloadKind,
    SensitivityLevel,
)
from .extraction_operations import (
    DEFAULT_OPERATION_LEASE_SECONDS,
    ExtractionOperationGuard,
    ExtractionOperationError,
    ExtractionOperationRunner,
    SourceRevisionSnapshot,
    SOURCE_REVISION_VERSION,
    StaleSourceError,
    operation_public_payload,
    source_revision,
    source_revision_snapshot,
)
from .models import (
    AnswerMemory,
    DialogueInsight,
    Edge,
    EventMemory,
    PersonIdentityCandidate,
    PersonMention,
    utc_now,
)
from .outbound_gateway import OutboundGateway, OutboundPolicyError
from .person_identity import prepare_identity_event
from .extraction_helpers import (
    _batch_raw_ref,
    _batch_title,
    _build_extraction_batches,
    _chunk_batch_event_extraction_messages,
    event_candidate_insights,
    _event_items_from_batch_extraction,
    _event_memory_from_extracted_item,
    answer_memories_from_extracted_item,
    _optional_text,
    _unique_texts,
    normalize_extraction_payload,
)
from .schema_catalog import schema_catalog_metadata
from .source_archive import (
    is_manual_extraction_source as _is_manual_extraction_source,
    is_reviewed_source_archive as _is_reviewed_source_chunk,
    is_source_archive as _is_source_archive,
    is_source_chunk as _is_source_chunk,
    source_archive_payload,
)
from .source_extraction_versions import (
    SOURCE_EXTRACTION_CONTRACT_VERSION,
    new_source_extraction_version_id,
    source_input_fingerprint,
    source_input_payload,
)
from .source_reconciliation import event_model_snapshot

MAX_CHUNKS_PER_EXTRACTION_REQUEST = 3
MAX_SELECTED_EXTRACTION_SOURCES = 500
EXTRACTION_MODES = {"initial", "reextract"}
RECONCILIATION_SUMMARY_KEYS = (
    "unchanged",
    "updated",
    "new",
    "pending_review",
    "superseded",
    "ambiguous",
    "empty",
    "failed",
    "unprocessed",
)


def _selected_event_ids(payload: dict[str, Any]) -> list[str]:
    raw_ids = payload.get("event_ids")
    if raw_ids is None:
        return [_required_text(payload, "event_id", 100)]
    if isinstance(raw_ids, str):
        raw_ids = [item.strip() for item in raw_ids.split(",")]
    elif not isinstance(raw_ids, list):
        raise ValueError("event_ids 必须是字符串数组")
    event_ids: list[str] = []
    seen: set[str] = set()
    for item in raw_ids[:MAX_SELECTED_EXTRACTION_SOURCES]:
        value = str(item).strip()
        if not value or len(value) > 100 or value in seen:
            continue
        seen.add(value)
        event_ids.append(value)
    if not event_ids:
        raise ValueError("至少需要选择一个片段")
    return event_ids


def _extraction_mode(payload: dict[str, Any]) -> str:
    mode = str(payload.get("mode") or "initial").strip().lower()
    if mode not in EXTRACTION_MODES:
        raise ApiValidationError(
            "提取模式必须是 initial 或 reextract",
            field="mode",
            code="invalid_mode",
        )
    return mode


def _empty_reconciliation_summary() -> dict[str, int]:
    return {key: 0 for key in RECONCILIATION_SUMMARY_KEYS}


def _add_reconciliation_summary(
    aggregate: dict[str, int],
    summary: dict[str, Any] | None,
) -> dict[str, int]:
    merged = {key: int(aggregate.get(key, 0)) for key in RECONCILIATION_SUMMARY_KEYS}
    for key in RECONCILIATION_SUMMARY_KEYS:
        merged[key] += int((summary or {}).get(key, 0) or 0)
    return merged


def _source_result_kind(summary: dict[str, Any], *, empty: bool = False) -> str:
    if empty:
        return "empty"
    if int(summary.get("ambiguous", 0) or 0) or int(
        summary.get("pending_review", 0) or 0
    ):
        return "needs_review"
    if int(summary.get("updated", 0) or 0):
        return "updated"
    if int(summary.get("new", 0) or 0):
        return "new"
    return "unchanged"


def _highest_sensitivity(values: Any) -> SensitivityLevel:
    ranking = {
        SensitivityLevel.NORMAL: 0,
        SensitivityLevel.SENSITIVE: 1,
        SensitivityLevel.TRAUMA: 2,
    }
    levels = [
        value if isinstance(value, SensitivityLevel) else SensitivityLevel(str(value))
        for value in values
    ]
    return max(levels or [SensitivityLevel.NORMAL], key=lambda item: ranking[item])


class ExtractionWorkflow:
    """Deep module for the source-to-event extraction workflow."""

    def __init__(
        self,
        repository: Any,
        source_archive: Any,
        *,
        runtime_capabilities: Callable[..., dict[str, Any]],
        model_config_loader: Callable[[], Any],
        chat_completion: Callable[..., dict[str, Any]],
        process_event_person_mentions: Callable[..., dict[str, Any]],
        operation_runner: ExtractionOperationRunner | None = None,
        store_id: str | None = None,
        outbound_gateway: OutboundGateway | None = None,
    ) -> None:
        self.repository = repository
        self.source_archive_workflow = source_archive
        self._runtime_capabilities = runtime_capabilities
        self._model_config_loader = model_config_loader
        self._process_event_person_mentions = process_event_person_mentions
        self.operation_runner = operation_runner or ExtractionOperationRunner()
        self._store_id = store_id or getattr(repository, "store_version_id", "default")
        self._outbound_gateway = outbound_gateway or OutboundGateway(
            repository,
            chat_completion=chat_completion,
            model_config_loader=model_config_loader,
        )

    def run_chunk_extraction(self, payload: dict[str, Any]) -> dict[str, Any]:
        _, future, _ = self._launch_operation(payload, require_draft=False)
        return future.result()

    def start_chunk_extraction(
        self, payload: dict[str, Any], *, conversation_ids: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Start the existing durable extraction operation without waiting.

        DSH conversation ingestion uses this seam so it can keep only a
        reference to the normal extraction operation instead of creating a
        second worker, lease, or recovery protocol.
        """

        operation, _future, _subscription = self._launch_operation(
            dict(payload),
            require_draft=False,
            conversation_ids=conversation_ids,
        )
        return {
            "operation": operation_public_payload(operation, include_sources=True)
        }

    def _source_chunks_for_mode(
        self,
        user_id: str,
        event_ids: list[str],
        mode: str,
        *,
        stale_error: bool = False,
    ) -> tuple[list[EventMemory], dict[str, dict[str, Any]]]:
        chunks: list[EventMemory] = []
        for event_id in event_ids:
            node = self.repository.get_memory(event_id)
            if not isinstance(node, EventMemory) or node.user_id != user_id:
                message = "没有找到可提取的原始档案"
                if stale_error:
                    raise StaleSourceError(message)
                raise ValueError(message)
            is_supported_source = (
                _is_source_archive(node)
                if mode == "reextract"
                else _is_source_chunk(node) or _is_manual_extraction_source(node)
            )
            if not is_supported_source or not _is_reviewed_source_chunk(node):
                message = "原始片段尚未确认，不能进入事件提取"
                if stale_error:
                    raise StaleSourceError(message)
                raise ValueError(message)
            chunks.append(node)

        states = self.repository.source_archive_extraction_states(user_id, chunks)
        for chunk in chunks:
            status = str(states.get(chunk.id, {}).get("status") or "unavailable")
            valid = status == "unextracted" if mode == "initial" else status in {
                "pending_reextract",
                "extracted",
            }
            if valid:
                continue
            if mode == "initial":
                message = (
                    "原始档案已经提取；初次提取只接受尚未提取的原始档案；"
                    "待重新提取内容请单独使用 reextract 模式"
                )
            else:
                message = (
                    "重新提取只接受待重新提取的原始档案；"
                    "尚未提取内容请单独使用 initial 模式"
                )
            if stale_error:
                raise StaleSourceError(message)
            raise ValueError(message)
        return chunks, states

    def _reconciliation_contexts(
        self,
        user_id: str,
        chunks: list[EventMemory],
        states: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        contexts: list[dict[str, Any]] = []
        for chunk in chunks:
            context = self.repository.source_reconciliation_snapshot(
                user_id,
                chunk.id,
            )
            state = states.get(chunk.id) or {}
            contexts.append(
                {
                    **context,
                    "no_op": state.get("status") == "extracted",
                }
            )
        return contexts

    def create_extraction_draft(self, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100, label="用户")
        event_ids = _selected_event_ids(payload)
        mode = _extraction_mode(payload)
        chunks, states = self._source_chunks_for_mode(user_id, event_ids, mode)
        source_contexts = (
            self._reconciliation_contexts(user_id, chunks, states)
            if mode == "reextract"
            else []
        )
        extraction_sensitivity = _highest_sensitivity(item.sensitivity for item in chunks)
        source_snapshots = [source_revision_snapshot(chunk) for chunk in chunks]
        runtime = self._runtime_capabilities(
            user_id,
            sensitivity=extraction_sensitivity,
            explicit_consent=True,
            event_ids=event_ids,
        )
        requires_model = mode == "initial" or any(
            not bool(item.get("no_op")) for item in source_contexts
        )
        raw_source_allowed = self.repository.privacy_settings(user_id).allow_raw_source
        if not raw_source_allowed:
            runtime["actions"]["model_chat_blocked_reasons"].append("原始记录外发策略未开启")
        runtime["actions"]["extraction_allowed"] = bool(
            not requires_model
            or (runtime["actions"].get("model_chat_allowed") and raw_source_allowed)
        )
        draft = self.repository.save_extraction_draft(
            {
                "user_id": user_id,
                "store_id": self._store_id,
                "mode": mode,
                "contract_version": SOURCE_EXTRACTION_CONTRACT_VERSION,
                "source_event_ids": event_ids,
                "source_revision_version": SOURCE_REVISION_VERSION,
                "source_revisions": [snapshot.as_dict() for snapshot in source_snapshots],
                "source_contexts": source_contexts,
                "status": "pending",
                "input_digest": hashlib.sha256(
                    json.dumps(
                        {
                            "event_ids": event_ids,
                            "mode": mode,
                            "source_contexts": source_contexts,
                            "execution_mode": "extraction_draft",
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    ).encode("utf-8")
                ).hexdigest(),
                "input_summary": {
                    "count": len(chunks),
                    "sensitivity": extraction_sensitivity.value,
                    "raw_source_allowed": raw_source_allowed,
                    "runtime_capabilities": runtime,
                    "items": [
                        {
                            "id": chunk.id,
                            "title": chunk.title or "未命名片段",
                            "raw_ref": chunk.raw_ref or chunk.id,
                            "sensitivity": chunk.sensitivity.value,
                            "content_length": len(chunk.summary or chunk.fact.what or ""),
                            "source_revision": source_revision(chunk),
                            "source_input_fingerprint": source_input_fingerprint(chunk),
                            "extraction_status": states.get(chunk.id, {}).get("status"),
                        }
                        for chunk in chunks
                    ],
                },
                "created_at": utc_now().isoformat(),
            }
        )
        return {
            "draft": draft,
            "message": (
                "已生成重新提取草稿，尚未更新任何事件或人物"
                if mode == "reextract"
                else "已生成提取草稿，尚未写入事件、洞察、人物或 embedding"
            ),
            "store_id": self._store_id,
        }

    def commit_extraction_draft(self, payload: dict[str, Any]) -> dict[str, Any]:
        _, future, _ = self._launch_operation(payload, require_draft=True)
        return future.result()

    def run_chunk_extraction_stream(
        self,
        payload: dict[str, Any],
        emit: Any,
    ) -> dict[str, Any]:
        require_draft = bool(payload.pop("_require_draft", False))
        operation, future, subscription = self._launch_operation(
            payload,
            require_draft=require_draft,
            subscribe=True,
        )
        disconnected = False
        try:
            for event_name, event_payload in subscription:
                if disconnected:
                    continue
                try:
                    emit(event_name, event_payload)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    disconnected = True
                    subscription.close()
                    break
        finally:
            subscription.close()
        try:
            return future.result()
        except (ApiValidationError, ExtractionOperationError) as exc:
            current = self.repository.get_extraction_operation(
                operation["operation_id"],
                operation["user_id"],
                store_id=self._store_id,
            )
            return {
                "store_id": self._store_id,
                "operation_id": operation["operation_id"],
                "operation_status": (current or {}).get("status", "failed"),
                "progress": (current or {}).get("progress") or {},
                "error_code": getattr(exc, "code", getattr(exc, "error_code", "extraction_failed")),
                "error": str(exc),
            }

    def _source_snapshots_for_payload(
        self,
        payload: dict[str, Any],
    ) -> tuple[dict[str, Any], list[EventMemory], list[SourceRevisionSnapshot]]:
        resolved = self._resolve_extraction_draft_payload(payload)
        user_id = _required_text(resolved, "user_id", 100, label="用户")
        event_ids = _selected_event_ids(resolved)
        mode = _extraction_mode(resolved)
        force_reextract = resolved.get("force_reextract", False)
        if not isinstance(force_reextract, bool) or (
            force_reextract and (mode != "reextract" or resolved.get("draft_id"))
        ):
            raise ApiValidationError(
                "force_reextract仅支持直接重新提取，且必须是布尔值",
                field="force_reextract", code="invalid_input",
            )
        draft = None
        draft_id = _optional_text(resolved.get("draft_id"), 120)
        if draft_id:
            draft = self.repository.get_extraction_draft(draft_id, user_id)
            if not draft or draft.get("status") != "pending":
                raise StaleSourceError("提取草稿不存在、已处理或已失效")
            draft_store_id = str(draft.get("store_id") or self._store_id)
            if draft_store_id != self._store_id:
                raise StaleSourceError("提取草稿属于另一个记忆库")

        source_chunks, states = self._source_chunks_for_mode(
            user_id,
            event_ids,
            mode,
            stale_error=True,
        )

        current = [source_revision_snapshot(item) for item in source_chunks]
        expected: dict[str, str] = {}
        raw_expected_revisions = resolved.get("expected_source_revisions")
        if "expected_source_revisions" in resolved:
            if not isinstance(raw_expected_revisions, dict):
                raise ApiValidationError(
                    "expected_source_revisions必须是来源ID到版本的对象",
                    field="expected_source_revisions",
                    code="invalid_input",
                )
            if any(
                not isinstance(source_id, str)
                or not source_id
                or len(source_id) > 100
                or not isinstance(revision, str)
                or not revision
                or revision != revision.strip()
                or len(revision) > 128
                for source_id, revision in raw_expected_revisions.items()
            ):
                raise ApiValidationError(
                    "expected_source_revisions的来源ID和版本必须是非空字符串",
                    field="expected_source_revisions",
                    code="invalid_input",
                )
            expected_ids = {item.source_id for item in current}
            if set(raw_expected_revisions) != expected_ids:
                raise ApiValidationError(
                    "expected_source_revisions必须完整覆盖本次提取来源",
                    field="expected_source_revisions",
                    code="invalid_input",
                )
            expected = dict(raw_expected_revisions)
        expected_source_revision = _optional_text(
            resolved.get("expected_source_revision"),
            128,
        )
        if expected_source_revision:
            if len(current) != 1:
                raise ApiValidationError(
                    "expected_source_revision只支持单个原始档案",
                    field="expected_source_revision",
                    code="invalid_input",
                )
            single_expected = {current[0].source_id: expected_source_revision}
            if expected and expected != single_expected:
                raise ApiValidationError(
                    "expected_source_revision与expected_source_revisions冲突",
                    field="expected_source_revisions",
                    code="invalid_input",
                )
            expected = expected or single_expected
        if draft:
            raw_revisions = draft.get("source_revisions") or []
            if isinstance(raw_revisions, dict):
                draft_expected = {
                    str(key): str(value) for key, value in raw_revisions.items()
                }
            elif isinstance(raw_revisions, list):
                draft_expected = {
                    str(item.get("source_id")): str(item.get("revision"))
                    for item in raw_revisions
                    if isinstance(item, dict) and item.get("source_id") and item.get("revision")
                }
            else:
                draft_expected = {}
            if expected and draft_expected and expected != draft_expected:
                raise StaleSourceError()
            expected = draft_expected or expected
        if expected and any(expected.get(item.source_id) != item.revision for item in current):
            raise StaleSourceError()
        source_contexts: list[dict[str, Any]] = []
        if mode == "reextract":
            if draft:
                source_contexts = [
                    dict(item)
                    for item in (draft.get("source_contexts") or [])
                    if isinstance(item, dict)
                ]
                if {str(item.get("source_archive_id") or "") for item in source_contexts} != {
                    item.id for item in source_chunks
                }:
                    raise StaleSourceError("重新提取草稿的来源范围已经失效")
            else:
                source_contexts = self._reconciliation_contexts(
                    user_id,
                    source_chunks,
                    states,
                )
                if force_reextract:
                    for context in source_contexts:
                        context["no_op"] = False
        snapshots = [
            SourceRevisionSnapshot(item.source_id, expected.get(item.source_id, item.revision))
            for item in current
        ]
        resolved["event_ids"] = [item.id for item in source_chunks]
        resolved["store_id"] = self._store_id
        resolved["mode"] = mode
        resolved["source_contexts"] = source_contexts
        return resolved, source_chunks, snapshots

    def _resume_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Turn a terminal operation into a new operation for unfinished batches.

        Extraction checkpoints are written after every committed batch.  A
        retry must therefore use the persisted operation as its source of
        truth and submit only batches that were not completed.  The old
        operation is never mutated or re-opened; this keeps its audit trail
        intact and lets a browser or sidecar restart safely create a fresh
        lease.
        """

        resume_id = _optional_text(payload.get("resume_operation_id"), 200)
        if not resume_id:
            return dict(payload)
        user_id = _required_text(payload, "user_id", 100, label="用户")
        operation = self.repository.get_extraction_operation(
            resume_id,
            user_id,
            store_id=self._store_id,
            include_input=True,
        )
        if operation is None:
            raise ApiValidationError(
                "找不到可继续的提取操作",
                field="resume_operation_id",
                code="not_found",
            )
        status = str(operation.get("status") or "")
        if status not in {"failed", "interrupted", "partially_succeeded"}:
            raise ApiValidationError(
                "只有失败、中断或部分完成的提取可以继续",
                field="resume_operation_id",
                code="invalid_state",
            )
        input_payload = operation.get("input") or {}
        original_ids = [
            str(item).strip()
            for item in (input_payload.get("event_ids") or [])
            if str(item).strip()
        ]
        if not original_ids:
            raise ApiValidationError(
                "原提取操作没有可恢复的原文批次",
                field="resume_operation_id",
                code="nothing_to_resume",
            )
        progress = operation.get("progress") or {}
        completed_ids = {
            source_id.strip()
            for batch_key in (progress.get("completed_batches") or [])
            for source_id in str(batch_key).split(",")
            if source_id.strip()
        }
        outcomes = progress.get("source_outcomes") or {}
        applied_ids = {
            str(source_id).strip()
            for source_id, outcome in outcomes.items()
            if isinstance(outcome, dict)
            and str(outcome.get("status") or "") in {"succeeded", "partial"}
        }
        remaining_ids = [
            source_id
            for source_id in original_ids
            if source_id not in completed_ids and source_id not in applied_ids
        ]
        if not remaining_ids:
            raise ApiValidationError(
                "没有未完成的提取批次",
                field="resume_operation_id",
                code="nothing_to_resume",
            )
        revisions = {
            str(source_id): str(revision)
            for source_id, revision in (progress.get("source_revisions") or {}).items()
            if str(source_id).strip() and str(revision).strip()
        }
        resolved = dict(payload)
        resolved.pop("resume_operation_id", None)
        resolved["event_ids"] = remaining_ids
        resolved["mode"] = str(
            input_payload.get("mode") or payload.get("mode") or "initial"
        )
        if revisions and all(source_id in revisions for source_id in remaining_ids):
            resolved["expected_source_revisions"] = {
                source_id: revisions[source_id]
                for source_id in remaining_ids
            }
        if "force_reextract" in input_payload:
            resolved["force_reextract"] = bool(input_payload["force_reextract"])
        if input_payload.get("conversation_ids"):
            resolved["conversation_ids"] = input_payload["conversation_ids"]
        resolved["resumed_from_operation_id"] = resume_id
        return resolved

    @staticmethod
    def _operation_guard(operation: dict[str, Any]) -> ExtractionOperationGuard:
        progress = operation.get("progress") or {}
        return {
            "operation_id": operation["operation_id"],
            "claim_token": operation["claim_token"],
            "user_id": operation["user_id"],
            "store_id": operation["store_id"],
            "source_revisions": dict(progress.get("source_revisions") or {}),
        }

    def _launch_operation(
        self,
        payload: dict[str, Any],
        *,
        require_draft: bool,
        subscribe: bool = False,
        conversation_ids: tuple[str, ...] = (),
    ) -> tuple[dict[str, Any], Any, Any | None]:
        request_payload = dict(payload)
        request_payload.pop("conversation_ids", None)
        if conversation_ids:
            request_payload["conversation_ids"] = conversation_ids
        request_payload = self._resume_payload(request_payload)
        if require_draft and not _optional_text(request_payload.get("draft_id"), 120):
            raise ValueError("同步提交提取必须提供 draft_id")
        resolved, source_chunks, snapshots = self._source_snapshots_for_payload(request_payload)
        user_id = _required_text(resolved, "user_id", 100, label="用户")
        draft_id = _optional_text(resolved.get("draft_id"), 120)
        self.operation_runner.reserve()
        try:
            operation = self.repository.claim_extraction_sources(
                user_id=user_id,
                store_id=self._store_id,
                source_snapshots=snapshots,
                draft_id=draft_id,
                input_payload={
                    "user_id": user_id,
                    "event_ids": [item.id for item in source_chunks],
                    "mode": resolved["mode"],
                    "force_reextract": resolved.get("force_reextract", False),
                    **({"conversation_ids": resolved["conversation_ids"]} if resolved.get("conversation_ids") else {}),
                },
                lease_seconds=DEFAULT_OPERATION_LEASE_SECONDS,
            )
        except Exception:
            self.operation_runner.release()
            raise

        subscription = self.operation_runner.subscribe(operation["operation_id"]) if subscribe else None
        run_id = str(uuid4())
        guard = self._operation_guard(operation)
        progress_state: dict[str, Any] = {
            "mode": resolved["mode"],
            "completed_batches": [],
            "failed_batches": [],
            "unprocessed_batches": [],
            "source_outcomes": {},
            "reconciliation_summary": _empty_reconciliation_summary(),
        }
        resumed_from = _optional_text(resolved.get("resumed_from_operation_id"), 200)
        if resumed_from:
            progress_state["resumed_from_operation_id"] = resumed_from

        def publish(event_name: str, data: dict[str, Any]) -> None:
            self.operation_runner.publish(
                operation["operation_id"],
                event_name,
                {
                    **data,
                    "store_id": self._store_id,
                    "operation_id": operation["operation_id"],
                    "run_id": run_id,
                },
            )

        publish("run_started", {"run_id": run_id, "mode": resolved["mode"]})

        def heartbeat(stop: threading.Event) -> None:
            while not stop.wait(max(1.0, DEFAULT_OPERATION_LEASE_SECONDS / 3)):
                if self.operation_runner.is_shutting_down():
                    return
                try:
                    self.repository.renew_extraction_operation(guard)
                except ExtractionOperationError:
                    return

        def mark_progress(update: dict[str, Any]) -> None:
            progress_state.update(update)
            self.repository.update_extraction_operation_progress(guard, update)

        def worker() -> dict[str, Any]:
            stop = threading.Event()
            heartbeat_thread = threading.Thread(
                target=heartbeat,
                args=(stop,),
                name=f"psy-extraction-heartbeat-{operation['operation_id']}",
                daemon=True,
            )
            heartbeat_thread.start()
            try:
                result = self._run_chunk_extraction(
                    resolved,
                    emit=publish,
                    run_id=run_id,
                    operation_guard=guard,
                    on_progress=mark_progress,
                )
                final_status = (
                    "partially_succeeded"
                    if progress_state.get("failed_batches")
                    or progress_state.get("unprocessed_batches")
                    or any(
                        item.get("status") != "succeeded"
                        for item in (progress_state.get("source_outcomes") or {}).values()
                        if isinstance(item, dict)
                    )
                    else "succeeded"
                )
                final_operation = self.repository.finish_extraction_operation(
                    guard,
                    status=final_status,
                    progress=progress_state,
                )
                final_result = {
                    **result,
                    "store_id": self._store_id,
                    "operation_id": operation["operation_id"],
                }
                publish(
                    "run_completed",
                    {
                        **final_result,
                        "operation_status": final_status,
                        "progress": final_operation.get("progress") or progress_state,
                    },
                )
                return final_result
            except Exception as exc:
                completed = list(progress_state.get("completed_batches") or [])
                current_key = progress_state.get("current_batch_key")
                if current_key and current_key not in completed:
                    failed_batches = list(progress_state.get("failed_batches") or [])
                    if current_key not in failed_batches:
                        failed_batches.append(current_key)
                    progress_state["failed_batches"] = failed_batches
                    progress_state["unprocessed_batches"] = [
                        key
                        for key in progress_state.get("unprocessed_batches", [])
                        if key != current_key
                    ]
                final_status = "partially_succeeded" if completed else "failed"
                error = {
                    "error_code": getattr(exc, "error_code", "extraction_failed"),
                    "message": str(exc),
                }
                try:
                    final_operation = self.repository.finish_extraction_operation(
                        guard,
                        status=final_status,
                        progress=progress_state,
                        error=error,
                    )
                    progress_state.update(final_operation.get("progress") or {})
                except ExtractionOperationError as finish_error:
                    error = {
                        "error_code": finish_error.error_code,
                        "message": str(finish_error),
                    }
                    current = self.repository.get_extraction_operation(
                        operation["operation_id"],
                        operation["user_id"],
                        store_id=self._store_id,
                    )
                    if current:
                        final_status = str(current.get("status") or final_status)
                        current_progress = current.get("progress") or {}
                        progress_state.clear()
                        progress_state.update(current_progress)
                    elif finish_error.error_code == "stale_operation":
                        final_status = "interrupted"
                publish(
                    "run_error",
                    {
                        **error,
                        "operation_status": final_status,
                        "progress": progress_state,
                    },
                )
                raise
            finally:
                stop.set()
                heartbeat_thread.join(timeout=2)

        try:
            future = self.operation_runner.submit(operation["operation_id"], worker)
        except Exception as exc:
            try:
                self.repository.finish_extraction_operation(
                    guard,
                    status="failed",
                    error={"error_code": "dispatch_failed", "message": str(exc)},
                )
            finally:
                self.operation_runner.broker.finish(operation["operation_id"])
            raise
        return operation, future, subscription

    def _archive_payload_after_extraction(
        self,
        user_id: str,
        source_id: str,
    ) -> dict[str, Any]:
        source = self.repository.get_memory(source_id)
        if not isinstance(source, EventMemory):
            raise StaleSourceError("原始档案已经不存在")
        states = self.repository.source_archive_extraction_states(
            user_id,
            [source],
        )
        state = states.get(source.id) or {}
        return source_archive_payload(
            source,
            extracted_ids={source.id} if state.get("head") is not None else set(),
            extraction_states=states,
        )

    def _mark_draft_committed(
        self,
        payload: dict[str, Any],
        user_id: str,
        operation_guard: dict[str, Any] | None,
    ) -> None:
        draft_id = payload.get("draft_id")
        if not draft_id:
            return
        draft = self.repository.get_extraction_draft(str(draft_id), user_id)
        if draft and draft.get("status") == "pending":
            self.repository.save_extraction_draft(
                {**draft, "status": "committed"},
                operation_guard=operation_guard,
            )

    def _run_source_reextraction(
        self,
        payload: dict[str, Any],
        *,
        source_chunks: list[EventMemory],
        emit: Any | None,
        run_id: str | None,
        operation_guard: dict[str, Any] | None,
        on_progress: Callable[[dict[str, Any]], None] | None,
    ) -> dict[str, Any]:
        if operation_guard is None:
            raise StaleSourceError("重新提取缺少有效操作租约")
        user_id = _required_text(payload, "user_id", 100, label="用户")
        raw_contexts = [
            dict(item)
            for item in (payload.get("source_contexts") or [])
            if isinstance(item, dict)
        ]
        contexts = {
            str(item.get("source_archive_id") or ""): item
            for item in raw_contexts
        }
        if set(contexts) != {item.id for item in source_chunks}:
            raise StaleSourceError("重新提取快照已经失效，请重新生成草稿")

        source_outcomes: dict[str, dict[str, Any]] = {}
        aggregate = _empty_reconciliation_summary()
        results: list[dict[str, Any]] = []
        current_events: list[dict[str, Any]] = []
        associated_results = []
        created_person_mentions: list[PersonMention] = []
        created_identity_candidates: list[PersonIdentityCandidate] = []
        active_chunks: list[EventMemory] = []
        for source in source_chunks:
            context = contexts[source.id]
            if not bool(context.get("no_op")):
                active_chunks.append(source)
                continue
            head = self.repository.get_source_extraction_head(user_id, source.id) or {}
            event_ids = [str(item) for item in head.get("result_event_ids") or []]
            events = [
                item.model_dump(mode="json")
                for event_id in event_ids
                if isinstance((item := self.repository.get_memory(event_id)), EventMemory)
            ]
            summary = _empty_reconciliation_summary()
            if event_ids:
                summary["unchanged"] = len(event_ids)
            else:
                summary["empty"] = 1
            aggregate = _add_reconciliation_summary(aggregate, summary)
            outcome = {
                "source_id": source.id,
                "status": "succeeded",
                "result": "unchanged" if event_ids else "empty",
                "summary": summary,
                "event_ids": event_ids,
                "navigation": {"archive_id": source.id, "event_ids": event_ids},
                "message": "原文与当前提取版本一致，无需调用模型",
            }
            source_outcomes[source.id] = outcome
            current_events.extend(events)
            results.append(
                {
                    "chunk": self._archive_payload_after_extraction(user_id, source.id),
                    "events": events,
                    "insights": [],
                    "answers": [],
                    "source_outcome": outcome,
                }
            )

        conversation_contexts = conversation_extraction_contexts(
            self.repository, user_id, self._store_id, active_chunks,
        )
        batches = _build_extraction_batches(active_chunks)
        batch_keys = [",".join(item.id for item in batch) for batch in batches]
        batch_input_event_counts = {
            key: len(batch) for key, batch in zip(batch_keys, batches)
        }
        if on_progress:
            on_progress(
                {
                    "mode": "reextract",
                    "total_batches": len(batches),
                    "batch_input_event_counts": batch_input_event_counts,
                    "unprocessed_batches": list(batch_keys),
                    "completed_batches": [],
                    "failed_batches": [],
                    "source_outcomes": dict(source_outcomes),
                    "reconciliation_summary": dict(aggregate),
                    "outbound_summaries": [],
                }
            )

        if not active_chunks:
            self._mark_draft_committed(payload, user_id, operation_guard)
            return {
                "mode": "reextract",
                "processing_mode": "local_noop",
                "provider": None,
                "model": None,
                "schema_catalog": schema_catalog_metadata(),
                "created_count": 0,
                "created_event_count": 0,
                "updated_event_count": 0,
                "created_insight_count": 0,
                "created_answer_count": 0,
                "created_identity_mention_count": 0,
                "created_identity_candidate_count": 0,
                "source_outcomes": source_outcomes,
                "reconciliation_summary": aggregate,
                "results": results,
                "events": current_events,
                "insights": [],
                "answers": [],
                "outbound_summary": None,
            }

        model_config = self._model_config_loader()
        if not model_config.configured:
            raise ApiValidationError("模型尚未完成本地配置", code="model_blocked")
        outbound_gateway = self._outbound_gateway
        if outbound_gateway is None:
            raise ApiValidationError(
                "模型提取已阻断：未提供外部模型隐私策略",
                code="outbound_gateway_required",
            )
        extraction_sensitivity = _highest_sensitivity(
            item.sensitivity for item in active_chunks
        )
        runtime = self._runtime_capabilities(
            user_id,
            sensitivity=extraction_sensitivity,
            explicit_consent=True,
            event_ids=[item.id for item in active_chunks],
        )
        blocked_reasons = list(
            runtime["actions"].get("model_chat_blocked_reasons") or []
        )
        if not self.repository.privacy_settings(user_id).allow_raw_source:
            blocked_reasons.append("原始记录外发策略未开启")
        if blocked_reasons:
            raise ApiValidationError(
                "模型提取已阻断：" + "；".join(_unique_texts(blocked_reasons)),
                code="model_blocked",
            )

        outbound_policy = outbound_gateway.policy_profile(
            user_id,
            model_config=model_config,
        )
        outbound_summaries: list[dict[str, Any]] = []
        completed_batch_keys: list[str] = []
        for batch_index, batch in enumerate(batches, start=1):
            batch_key = ",".join(item.id for item in batch)
            self.repository.validate_extraction_operation(
                operation_guard,
                source_ids=[item.id for item in batch],
            )
            if on_progress:
                on_progress(
                    {
                        "current_batch": batch_index,
                        "current_batch_key": batch_key,
                    }
                )
            batch_title = _batch_title(batch)
            batch_raw_ref = _batch_raw_ref(batch)
            if emit:
                emit(
                    "chunk_started",
                    {
                        "mode": "reextract",
                        "run_id": run_id,
                        "chunk_index": batch_index,
                        "total_chunks": len(batches),
                        "total_source_chunks": len(source_chunks),
                        "chunk_id": batch_key,
                        "chunk_title": batch_title,
                        "chunk_raw_ref": batch_raw_ref,
                        "batch_chunk_count": len(batch),
                    },
                )
            progress_callback = (
                None
                if emit is None
                else lambda progress: emit(
                    "model_progress",
                    {
                        "mode": "reextract",
                        "run_id": run_id,
                        "chunk_index": batch_index,
                        "total_chunks": len(batches),
                        "total_source_chunks": len(source_chunks),
                        "chunk_id": batch_key,
                        "chunk_title": batch_title,
                        "chunk_raw_ref": batch_raw_ref,
                        **progress,
                    },
                )
            )
            try:
                raw_extraction, prepared = outbound_gateway.send_chat(
                    user_id,
                    _chunk_batch_event_extraction_messages(batch, conversation_contexts),
                    sensitivity=extraction_sensitivity,
                    purpose="source_extraction",
                    source_ids=[item.id for item in batch],
                    model_config=model_config,
                    operation_guard=operation_guard,
                    progress_callback=progress_callback,
                    policy_profile=outbound_policy,
                )
                batch_outbound_summary = prepared.summary(status="completed")
            except Exception as exc:
                error_code = getattr(exc, "code", getattr(exc, "error_code", "model_call_failed"))
                failed_summary = _empty_reconciliation_summary()
                failed_summary["failed"] = len(batch)
                remaining_ids = {
                    item.id
                    for later_batch in batches[batch_index:]
                    for item in later_batch
                }
                failed_summary["unprocessed"] = len(remaining_ids)
                for source in batch:
                    source_outcomes[source.id] = {
                        "source_id": source.id,
                        "status": "failed",
                        "result": "failed",
                        "summary": {**_empty_reconciliation_summary(), "failed": 1},
                        "event_ids": [],
                        "error_code": error_code,
                        "error": str(exc),
                        "navigation": {"archive_id": source.id, "event_ids": []},
                    }
                aggregate = _add_reconciliation_summary(aggregate, failed_summary)
                if on_progress:
                    on_progress(
                        {
                            "source_outcomes": dict(source_outcomes),
                            "reconciliation_summary": dict(aggregate),
                        }
                    )
                if isinstance(exc, OutboundPolicyError):
                    raise ApiValidationError(
                        "模型提取已阻断：" + str(exc),
                        code=exc.code,
                    ) from exc
                raise

            extraction = normalize_extraction_payload(raw_extraction)
            outbound_summaries.append(batch_outbound_summary)
            incoming_by_source: dict[str, list[dict[str, Any]]] = {
                item.id: [] for item in batch
            }
            event_indexes: dict[str, int] = {item.id: 0 for item in batch}
            payloads_by_source = {item.id: [] for item in batch}
            for source, extracted in _event_items_from_batch_extraction(
                extraction,
                batch,
                conversation_source_ids=frozenset(conversation_contexts),
            ):
                event_indexes[source.id] += 1
                event = _event_memory_from_extracted_item(
                    user_id=user_id,
                    source_chunk=source,
                    item=extracted,
                    index=event_indexes[source.id],
                )
                event = prepare_identity_event(
                    event,
                    extracted.get("person_mentions"),
                )
                payloads_by_source[source.id].append(extracted)
                incoming_by_source[source.id].append(
                    {
                        "event": event,
                        "model_snapshot": event_model_snapshot(event),
                    }
                )

            batch_events: list[dict[str, Any]] = []
            batch_outcomes: dict[str, dict[str, Any]] = {}
            for source in batch:
                context = contexts[source.id]
                incoming = incoming_by_source[source.id]
                from .extraction_outputs import associated_outputs
                try:
                    reconciled = self.repository.apply_source_reconciliation_transaction(
                        user_id=user_id,
                        source_archive_id=source.id,
                        version_id=new_source_extraction_version_id(),
                        incoming_results=incoming,
                        expected_source_revision=str(context["source_revision"]),
                        expected_source_input_fingerprint=str(
                            context["source_input_fingerprint"]
                        ),
                        expected_head_version_id=str(context["head_version_id"]),
                        expected_event_revisions=dict(context.get("event_revisions") or {}),
                        expected_mention_revisions=dict(
                            context.get("mention_revisions") or {}
                        ),
                        expected_participant_edge_revisions=dict(
                            context.get("participant_edge_revisions") or {}
                        ),
                        expected_person_revisions=dict(
                            context.get("person_revisions") or {}
                        ),
                        operation_guard=operation_guard,
                        operation_id=operation_guard["operation_id"],
                        provider=model_config.provider,
                        model=model_config.model,
                        associated_results_factory=lambda events: associated_outputs(
                            source, events, payloads_by_source[source.id], extraction),
                    )
                except DomainCommandError as exc:
                    failed_summary = {**_empty_reconciliation_summary(), "failed": 1}
                    aggregate = _add_reconciliation_summary(aggregate, failed_summary)
                    outcome = {
                        "source_id": source.id,
                        "status": "failed",
                        "result": "failed",
                        "summary": failed_summary,
                        "event_ids": [],
                        "error_code": exc.error_code,
                        "error": str(exc),
                        "navigation": {"archive_id": source.id, "event_ids": []},
                    }
                    source_outcomes[source.id] = outcome
                    batch_outcomes[source.id] = outcome
                    results.append(
                        {
                            "chunk": self._archive_payload_after_extraction(
                                user_id,
                                source.id,
                            ),
                            "events": [],
                            "insights": [],
                            "answers": [],
                            "source_outcome": outcome,
                        }
                    )
                    continue

                summary = {
                    **_empty_reconciliation_summary(),
                    **dict(reconciled.get("summary") or {}),
                }
                source_associated = reconciled.get('associated_memories', [])
                associated_results.extend(source_associated)
                if not incoming and not source_associated:
                    summary["empty"] = 1
                event_payloads = list(reconciled.get("events") or [])
                identity_errors: list[dict[str, Any]] = []
                for event_payload in event_payloads:
                    event = EventMemory.model_validate(event_payload)
                    try:
                        identity_result = self._process_event_person_mentions(
                            event,
                            event.person_mentions_payload,
                            source="source_reextract",
                            operation_guard=operation_guard,
                        )
                    except ExtractionOperationError:
                        raise
                    except Exception as exc:
                        traceback.print_exc()
                        job_id = str(
                            getattr(exc, "identity_postprocess_job_id", "") or ""
                        )
                        identity_errors.append(
                            {
                                "event_id": event.id,
                                "job_id": job_id or None,
                                "error_code": "identity_postprocess_failed",
                                "error": str(exc),
                            }
                        )
                        continue
                    created_person_mentions.extend(identity_result.get("mentions", []))
                    created_identity_candidates.extend(
                        identity_result.get("candidates", [])
                    )
                if identity_errors:
                    summary["failed"] += len(identity_errors)
                aggregate = _add_reconciliation_summary(aggregate, summary)
                event_ids = [str(item.get("id")) for item in event_payloads if item.get("id")]
                refreshed_events = [
                    item.model_dump(mode="json")
                    for event_id in event_ids
                    if isinstance((item := self.repository.get_memory(event_id)), EventMemory)
                ]
                outcome = {
                    "source_id": source.id,
                    "status": "partial" if identity_errors else "succeeded",
                    "result": (
                        "identity_pending"
                        if identity_errors
                        else 'new' if not incoming and source_associated
                        else _source_result_kind(summary, empty=not incoming)
                    ),
                    "summary": summary,
                    "event_ids": event_ids,
                    "superseded_event_ids": list(
                        reconciled.get("superseded_event_ids") or []
                    ),
                    "ambiguous_history_event_ids": list(
                        reconciled.get("ambiguous_history_event_ids") or []
                    ),
                    "identity_errors": identity_errors,
                    "invalidations": list(reconciled.get("invalidations") or []),
                    "navigation": {"archive_id": source.id, "event_ids": event_ids},
                }
                if identity_errors:
                    outcome.update(
                        {
                            "error_code": "identity_postprocess_failed",
                            "error": (
                                "事件更新已保留，但人物身份处理未完成；"
                                "请在人物后处理任务中重试"
                            ),
                            "retry": {
                                "kind": "identity_postprocess",
                                "job_ids": [
                                    item["job_id"]
                                    for item in identity_errors
                                    if item.get("job_id")
                                ],
                            },
                        }
                    )
                source_outcomes[source.id] = outcome
                batch_outcomes[source.id] = outcome
                batch_events.extend(refreshed_events)
                current_events.extend(refreshed_events)
                results.append(
                    {
                        "chunk": self._archive_payload_after_extraction(
                            user_id,
                            source.id,
                        ),
                        "events": refreshed_events,
                        "insights": [item for item in source_associated if item['memory_type'] == 'dialogue_insight'],
                        "answers": [item for item in source_associated if item['memory_type'] == 'answer'],
                        "user_facts": [item for item in source_associated if item['memory_type'] == 'basic_fact'],
                        "source_outcome": outcome,
                    }
                )

            completed_batch_keys.append(batch_key)
            unprocessed = [key for key in batch_keys if key not in completed_batch_keys]
            if on_progress:
                on_progress(
                    {
                        "completed_batches": list(completed_batch_keys),
                        "unprocessed_batches": unprocessed,
                        "source_outcomes": dict(source_outcomes),
                        "reconciliation_summary": dict(aggregate),
                        "outbound_summaries": list(outbound_summaries),
                        "current_batch": None,
                        "current_batch_key": None,
                    }
                )
            if emit:
                emit(
                    "chunk_completed",
                    {
                        "mode": "reextract",
                        "run_id": run_id,
                        "chunk_index": batch_index,
                        "total_chunks": len(batches),
                        "total_source_chunks": len(source_chunks),
                        "chunk_id": batch_key,
                        "chunk_title": batch_title,
                        "chunk_raw_ref": batch_raw_ref,
                        "batch_chunk_count": len(batch),
                        "created_event_count": sum(
                            int(item.get("summary", {}).get("new", 0) or 0)
                            for item in batch_outcomes.values()
                        ),
                        "updated_event_count": sum(
                            int(item.get("summary", {}).get("updated", 0) or 0)
                            for item in batch_outcomes.values()
                        ),
                        "created_insight_count": 0,
                        "created_answer_count": 0,
                        "created_identity_mention_count": len(created_person_mentions),
                        "created_identity_candidate_count": len(
                            created_identity_candidates
                        ),
                        "events": batch_events,
                        "insights": [],
                        "answers": [],
                        "source_outcomes": batch_outcomes,
                        "reconciliation_summary": dict(aggregate),
                        "outbound_summary": batch_outbound_summary,
                    },
                )

        outbound_summary = None
        if outbound_summaries:
            outbound_summary = {
                **outbound_summaries[0],
                "source_count": len(active_chunks),
                "batch_count": len(batches),
                "completed_batch_count": len(outbound_summaries),
                "redactions": sorted(
                    {
                        redaction
                        for summary in outbound_summaries
                        for redaction in summary.get("redactions", [])
                    }
                ),
                "status": "completed",
            }
        self._mark_draft_committed(payload, user_id, operation_guard)
        return {
            "mode": "reextract",
            "processing_mode": "model",
            "provider": model_config.provider,
            "model": model_config.model,
            "schema_catalog": schema_catalog_metadata(),
            "created_count": aggregate["new"],
            "created_event_count": aggregate["new"],
            "updated_event_count": aggregate["updated"],
            "created_insight_count": sum(item['memory_type'] == 'dialogue_insight' for item in associated_results),
            "created_answer_count": sum(item['memory_type'] == 'answer' for item in associated_results),
            "created_identity_mention_count": len(created_person_mentions),
            "created_identity_candidate_count": len(created_identity_candidates),
            "source_outcomes": source_outcomes,
            "reconciliation_summary": aggregate,
            "results": results,
            "events": current_events,
            "insights": [item for item in associated_results if item['memory_type'] == 'dialogue_insight'],
            "answers": [item for item in associated_results if item['memory_type'] == 'answer'],
            "user_facts": [item for item in associated_results if item['memory_type'] == 'basic_fact'],
            "created_basic_fact_count": sum(item['memory_type'] == 'basic_fact' for item in associated_results),
            "outbound_summary": outbound_summary,
        }

    def _run_chunk_extraction(
        self,
        payload: dict[str, Any],
        *,
        emit: Any | None = None,
        run_id: str | None = None,
        operation_guard: dict[str, Any] | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        payload = self._resolve_extraction_draft_payload(payload)
        user_id = _required_text(payload, "user_id", 100, label="用户")
        event_ids = _selected_event_ids(payload)
        mode = _extraction_mode(payload)
        source_chunks, _states = self._source_chunks_for_mode(
            user_id,
            event_ids,
            mode,
            stale_error=bool(payload.get("draft_id")),
        )
        for source_chunk in source_chunks:
            if source_chunk.sensitivity == SensitivityLevel.TRAUMA:
                raise ValueError("创伤相关内容暂不允许直接发送给外部模型")

        if operation_guard is not None:
            self.repository.validate_extraction_operation(
                operation_guard,
                source_ids=[item.id for item in source_chunks],
            )

        if mode == "reextract":
            return self._run_source_reextraction(
                payload,
                source_chunks=source_chunks,
                emit=emit,
                run_id=run_id,
                operation_guard=operation_guard,
                on_progress=on_progress,
            )

        model_config = self._model_config_loader()
        if not model_config.configured:
            raise ApiValidationError("模型尚未完成本地配置", code="model_blocked")
        outbound_gateway = self._outbound_gateway
        if outbound_gateway is None:
            raise ApiValidationError(
                "模型提取已阻断：未提供外部模型隐私策略",
                code="outbound_gateway_required",
            )

        results: list[dict[str, Any]] = []
        created_events: list[EventMemory] = []
        created_insights: list[DialogueInsight] = []
        created_answers: list[AnswerMemory] = []
        created_basic_facts = []
        created_person_mentions: list[PersonMention] = []
        created_identity_candidates: list[PersonIdentityCandidate] = []

        extraction_sensitivity = _highest_sensitivity(item.sensitivity for item in source_chunks)
        runtime = self._runtime_capabilities(
            user_id,
            sensitivity=extraction_sensitivity,
            explicit_consent=True,
            event_ids=event_ids,
        )
        raw_source_allowed = self.repository.privacy_settings(user_id).allow_raw_source
        blocked_reasons = list(runtime["actions"].get("model_chat_blocked_reasons") or [])
        if not raw_source_allowed:
            blocked_reasons.append("原始记录外发策略未开启")
        if blocked_reasons:
            raise ApiValidationError(
                "模型提取已阻断：" + "；".join(_unique_texts(blocked_reasons)),
                code="model_blocked",
            )

        conversation_contexts = conversation_extraction_contexts(
            self.repository, user_id, self._store_id, source_chunks,
            tuple(payload.get("conversation_ids") or ()),
        )
        batches = _build_extraction_batches(source_chunks)
        total_batches = len(batches)
        batch_keys = [",".join(item.id for item in batch) for batch in batches]
        batch_input_event_counts = {
            key: len(batch) for key, batch in zip(batch_keys, batches)
        }
        initial_source_outcomes: dict[str, dict[str, Any]] = {}
        initial_summary = _empty_reconciliation_summary()
        if on_progress:
            on_progress(
                {
                    "mode": "initial",
                    "total_batches": total_batches,
                    "batch_input_event_counts": batch_input_event_counts,
                    "unprocessed_batches": list(batch_keys),
                    "completed_batches": [],
                    "failed_batches": [],
                    "source_outcomes": {},
                    "reconciliation_summary": dict(initial_summary),
                    "outbound_summaries": [],
                }
            )
        outbound_summaries: list[dict[str, Any]] = []
        outbound_policy = (
            outbound_gateway.policy_profile(
                user_id,
                model_config=model_config,
            )
        )
        for batch_index, batch in enumerate(batches, start=1):
            if operation_guard is not None:
                self.repository.validate_extraction_operation(
                    operation_guard,
                    source_ids=[item.id for item in batch],
                )
            if on_progress:
                on_progress(
                    {
                        "current_batch": batch_index,
                        "current_batch_key": ",".join(item.id for item in batch),
                    }
                )
            batch_title = _batch_title(batch)
            batch_raw_ref = _batch_raw_ref(batch)
            if emit:
                emit(
                    "chunk_started",
                    {
                        "mode": "initial",
                        "run_id": run_id,
                        "chunk_index": batch_index,
                        "total_chunks": total_batches,
                        "total_source_chunks": len(source_chunks),
                        "chunk_id": ",".join(item.id for item in batch),
                        "chunk_title": batch_title,
                        "chunk_raw_ref": batch_raw_ref,
                        "batch_chunk_count": len(batch),
                    },
                )

            progress_callback = (
                None
                if emit is None
                else lambda progress: emit(
                    "model_progress",
                    {
                        "mode": "initial",
                        "run_id": run_id,
                        "chunk_index": batch_index,
                        "total_chunks": total_batches,
                        "total_source_chunks": len(source_chunks),
                        "chunk_id": ",".join(item.id for item in batch),
                        "chunk_title": batch_title,
                        "chunk_raw_ref": batch_raw_ref,
                        **progress,
                    },
                )
            )
            try:
                raw_extraction, prepared = outbound_gateway.send_chat(
                    user_id,
                    _chunk_batch_event_extraction_messages(batch, conversation_contexts),
                    sensitivity=extraction_sensitivity,
                    purpose="source_extraction",
                    source_ids=[item.id for item in batch],
                    model_config=model_config,
                    operation_guard=operation_guard,
                    progress_callback=progress_callback,
                    policy_profile=outbound_policy,
                )
                batch_outbound_summary = prepared.summary(status="completed")
            except Exception as exc:
                error_code = getattr(
                    exc,
                    "code",
                    getattr(exc, "error_code", "model_call_failed"),
                )
                for source_chunk in batch:
                    initial_source_outcomes[source_chunk.id] = {
                        "source_id": source_chunk.id,
                        "status": "failed",
                        "result": "failed",
                        "summary": {
                            **_empty_reconciliation_summary(),
                            "failed": 1,
                        },
                        "event_ids": [],
                        "error_code": error_code,
                        "error": str(exc),
                        "navigation": {
                            "archive_id": source_chunk.id,
                            "event_ids": [],
                        },
                    }
                initial_summary["failed"] += len(batch)
                initial_summary["unprocessed"] = sum(
                    len(item) for item in batches[batch_index:]
                )
                if on_progress:
                    on_progress(
                        {
                            "source_outcomes": dict(initial_source_outcomes),
                            "reconciliation_summary": dict(initial_summary),
                        }
                    )
                if isinstance(exc, OutboundPolicyError):
                    raise ApiValidationError(
                        "模型提取已阻断：" + str(exc),
                        code=exc.code,
                    ) from exc
                raise
            extraction = normalize_extraction_payload(raw_extraction)
            if batch_outbound_summary is not None:
                outbound_summaries.append(batch_outbound_summary)
            extracted_by_chunk: dict[str, list[EventMemory]] = {item.id: [] for item in batch}
            insights_by_chunk: dict[str, list[DialogueInsight]] = {item.id: [] for item in batch}
            answers_by_chunk: dict[str, list[AnswerMemory]] = {item.id: [] for item in batch}
            identity_by_chunk: dict[str, dict[str, Any]] = {
                item.id: {"mention_count": 0, "candidate_count": 0, "pending_count": 0}
                for item in batch
            }
            batch_events: list[EventMemory] = []
            batch_insights: list[DialogueInsight] = []
            batch_answers: list[AnswerMemory] = []
            batch_basic_facts = basic_facts_from_extraction(extraction, batch)
            batch_edges: list[Edge] = []
            batch_event_payloads: list[tuple[EventMemory, dict[str, Any], str]] = []
            event_indexes_by_chunk: dict[str, int] = {item.id: 0 for item in batch}
            extraction_version_ids = {
                item.id: new_source_extraction_version_id() for item in batch
            }
            for source_chunk, extracted in _event_items_from_batch_extraction(
                extraction, batch, conversation_source_ids=frozenset(conversation_contexts),
            ):
                event_indexes_by_chunk[source_chunk.id] += 1
                event = _event_memory_from_extracted_item(
                    user_id=user_id,
                    source_chunk=source_chunk,
                    item=extracted,
                    index=event_indexes_by_chunk[source_chunk.id],
                )
                event = prepare_identity_event(event, extracted.get("person_mentions"))
                batch_edges.append(
                    Edge(
                        user_id=user_id,
                        source_id=event.id,
                        target_id=source_chunk.id,
                        edge_type=EdgeType.DERIVED_FROM,
                        status=EdgeStatus.CONFIRMED,
                        properties={
                            "source": "chunk_to_event_extraction",
                            "provider": model_config.provider,
                            "model": model_config.model,
                            "raw_ref": source_chunk.raw_ref,
                            "source_extraction_version_id": extraction_version_ids[
                                source_chunk.id
                            ],
                        },
                    )
                )
                extracted_by_chunk[source_chunk.id].append(event)
                batch_events.append(event)
                batch_event_payloads.append((event, extracted, source_chunk.id))

                answers = answer_memories_from_extracted_item(
                    user_id=user_id,
                    event=event,
                    item=extracted,
                    source_text=" ".join(
                        value
                        for value in (source_chunk.summary, source_chunk.fact.what)
                        if value
                    ),
                )
                for answer in answers:
                    batch_edges.append(
                        Edge(
                            user_id=user_id,
                            source_id=answer.id,
                            target_id=event.id,
                            edge_type=EdgeType.ANSWER_EVIDENCE,
                            status=EdgeStatus.CONFIRMED,
                            confidence=answer.confidence,
                            properties={
                                "source": "event_answer_extraction",
                                "evidence_text": answer.evidence_text,
                            },
                        )
                    )
                answers_by_chunk[source_chunk.id].extend(answers)
                batch_answers.extend(answers)

                for insight_payload in event_candidate_insights(
                    extracted,
                    source_text=" ".join(
                        value
                        for value in (source_chunk.summary, source_chunk.fact.what)
                        if value
                    ),
                ):
                    insight_metadata = {
                        "original_payload_kind": insight_payload["original_payload_kind"],
                        **insight_payload.get("metadata", {}),
                    }
                    if insight_payload["payload_kind"] == InsightPayloadKind.RESOURCE and (
                        insight_metadata.get("candidate_source") == "event_resource_candidates"
                    ):
                        # The model is not allowed to invent database IDs.  Bind
                        # the stable event ID only after EventMemory exists.
                        insight_metadata["source_event_id"] = event.id
                        insight_metadata["resource_event_version"] = resource_event_version(event)
                    insight = DialogueInsight(
                        user_id=user_id,
                        payload_kind=insight_payload["payload_kind"],
                        content=insight_payload["content"],
                        source_event_ids=[event.id],
                        sensitivity=event.sensitivity,
                        metadata=insight_metadata,
                    )
                    batch_edges.append(
                        Edge(
                            user_id=user_id,
                            source_id=insight.id,
                            target_id=event.id,
                            edge_type=EdgeType.DERIVED_FROM,
                            status=EdgeStatus.CONFIRMED,
                            properties={
                                "source": "event_pending_insight",
                                "original_payload_kind": insight_payload["original_payload_kind"],
                                "schema_signals": extracted.get("schema_signals", []),
                                "schema_mode_signals": extracted.get("schema_mode_signals", []),
                            },
                        )
                    )
                    insights_by_chunk[source_chunk.id].append(insight)
                    batch_insights.append(insight)

            extraction_results_by_source: dict[str, list[dict[str, Any]]] = {
                item.id: [] for item in batch
            }
            for event, extracted, source_chunk_id in batch_event_payloads:
                extraction_results_by_source[source_chunk_id].append(
                    {
                        "event": event,
                        "model_snapshot": event_model_snapshot(event),
                        "resolution": "created",
                    }
                )
            source_extraction_records = [
                {
                    "version_id": extraction_version_ids[source_chunk.id],
                    "source": source_chunk,
                    "operation_id": (
                        operation_guard.get("operation_id")
                        if operation_guard is not None
                        else run_id
                    ),
                    "provider": model_config.provider,
                    "model": model_config.model,
                    "source_snapshot": source_input_payload(source_chunk),
                    "summary": {
                        "batch_index": batch_index,
                        "batch_source_count": len(batch),
                    },
                    "results": extraction_results_by_source[source_chunk.id],
                }
                for source_chunk in batch
            ]
            source_by_event = {event.id: source_id for event, _, source_id in batch_event_payloads}
            source_versions = {source.id: source_input_fingerprint(source) for source in batch}
            for node in [*batch_events, *batch_insights, *batch_answers, *batch_basic_facts]:
                source_id = (source_by_event.get(node.id)
                    or getattr(node, 'source_archive_id', None)
                    or next((source_by_event.get(event_id) for event_id in getattr(node, 'source_event_ids', [])
                             if event_id in source_by_event), None))
                if source_id:
                    node.source_archive_versions = {source_id: source_versions[source_id]}
            self.repository.save_memory_edge_transaction(
                memories=[*batch_events, *batch_insights, *batch_answers, *batch_basic_facts],
                edges=batch_edges,
                source_extraction_records=source_extraction_records,
                operation_guard=operation_guard,
            )
            created_events.extend(batch_events)
            created_insights.extend(batch_insights)
            created_answers.extend(batch_answers)
            created_basic_facts.extend(batch_basic_facts)

            # All events in this extraction batch now have stable IDs.  Run the
            # identity branch only after that point so equal concrete names can
            # be compared within the batch as well as against history.
            for event, extracted, source_chunk_id in batch_event_payloads:
                if operation_guard is not None:
                    self.repository.validate_extraction_operation(
                        operation_guard,
                        source_ids=[source_chunk_id],
                    )
                try:
                    identity_result = self._process_event_person_mentions(
                        event,
                        extracted.get("person_mentions"),
                        source="event_extraction",
                        operation_guard=operation_guard,
                    )
                except ExtractionOperationError:
                    raise
                except Exception as exc:
                    traceback.print_exc()
                    identity_result = {
                        "mentions": [],
                        "candidates": [],
                        "pending_count": 0,
                        "error": f"identity_postprocess_failed: {exc}",
                    }
                    failed_jobs = self.repository.list_identity_postprocess_jobs(
                        user_id,
                        event_id=event.id,
                        limit=1,
                    )
                    if failed_jobs:
                        identity_result["job"] = failed_jobs[0].model_dump(mode="json")
                        identity_result["job"]["idempotency_key"] = failed_jobs[0].idempotency_key
                created_person_mentions.extend(identity_result.get("mentions", []))
                created_identity_candidates.extend(identity_result.get("candidates", []))
                identity_by_chunk[source_chunk_id]["mention_count"] += len(identity_result.get("mentions", []))
                identity_by_chunk[source_chunk_id]["candidate_count"] += len(identity_result.get("candidates", []))
                identity_by_chunk[source_chunk_id]["pending_count"] = identity_result.get("pending_count", 0)
                if identity_result.get("job") is not None:
                    identity_by_chunk[source_chunk_id]["job"] = identity_result["job"]
                if identity_result.get("error"):
                    identity_by_chunk[source_chunk_id]["error"] = identity_result["error"]

            archive_nodes: dict[str, EventMemory] = {}
            for source_chunk in batch:
                archive_node = source_chunk
                if _is_manual_extraction_source(source_chunk):
                    archive_write = self.source_archive_workflow.save(
                        source_chunk.model_copy(
                            update={
                                "status": EventStatus.ARCHIVED,
                                "updated_at": utc_now(),
                            }
                        ),
                        operation_guard=operation_guard,
                    )
                    archive_node = archive_write.node
                archive_nodes[source_chunk.id] = archive_node
            extracted_ids = self.source_archive_workflow.extracted_ids(user_id)
            batch_outcomes: dict[str, dict[str, Any]] = {}
            for source_chunk in batch:
                event_ids_for_source = [
                    item.id for item in extracted_by_chunk[source_chunk.id]
                ]
                source_fact_count = sum(item.source_archive_id == source_chunk.id for item in batch_basic_facts)
                source_summary = {
                    **_empty_reconciliation_summary(),
                    "new": len(event_ids_for_source),
                    "empty": 0 if event_ids_for_source or source_fact_count else 1,
                }
                initial_summary = _add_reconciliation_summary(
                    initial_summary,
                    source_summary,
                )
                outcome = {
                    "source_id": source_chunk.id,
                    "status": "succeeded",
                    "result": "new" if event_ids_for_source or source_fact_count else "empty",
                    "basic_fact_count": source_fact_count,
                    "summary": source_summary,
                    "event_ids": event_ids_for_source,
                    "navigation": {
                        "archive_id": source_chunk.id,
                        "event_ids": event_ids_for_source,
                    },
                }
                initial_source_outcomes[source_chunk.id] = outcome
                batch_outcomes[source_chunk.id] = outcome
                results.append(
                    {
                        "chunk": source_archive_payload(
                            archive_nodes[source_chunk.id],
                            extracted_ids=extracted_ids,
                        ),
                        "extraction": extraction,
                        "events": [_serialize(item) for item in extracted_by_chunk[source_chunk.id]],
                        "insights": [_serialize(item) for item in insights_by_chunk[source_chunk.id]],
                        "answers": [_serialize(item) for item in answers_by_chunk[source_chunk.id]],
                        "user_facts": [_serialize(item) for item in batch_basic_facts if item.source_archive_id == source_chunk.id],
                        "outbound_summary": batch_outbound_summary,
                        "identity": identity_by_chunk[source_chunk.id],
                        "source_outcome": outcome,
                    }
                )
            if emit:
                emit(
                    "chunk_completed",
                    {
                        "mode": "initial",
                        "run_id": run_id,
                        "chunk_index": batch_index,
                        "total_chunks": total_batches,
                        "total_source_chunks": len(source_chunks),
                        "chunk_id": ",".join(item.id for item in batch),
                        "chunk_title": batch_title,
                        "chunk_raw_ref": batch_raw_ref,
                        "batch_chunk_count": len(batch),
                        "created_event_count": len(batch_events),
                        "created_insight_count": len(batch_insights),
                        "created_answer_count": len(batch_answers),
                        "created_identity_mention_count": sum(
                            identity_by_chunk[item.id]["mention_count"] for item in batch
                        ),
                        "created_identity_candidate_count": sum(
                            identity_by_chunk[item.id]["candidate_count"] for item in batch
                        ),
                        "events": [_serialize(item) for item in batch_events],
                        "insights": [_serialize(item) for item in batch_insights],
                        "answers": [_serialize(item) for item in batch_answers],
                        "user_facts": [_serialize(item) for item in batch_basic_facts],
                        "created_basic_fact_count": len(batch_basic_facts),
                        "source_outcomes": batch_outcomes,
                        "reconciliation_summary": dict(initial_summary),
                        "outbound_summary": batch_outbound_summary,
                    },
                )
            if on_progress:
                completed = list(
                    (self.repository.get_extraction_operation(
                        operation_guard["operation_id"],
                        operation_guard["user_id"],
                        store_id=operation_guard["store_id"],
                    ) or {}).get("progress", {}).get("completed_batches", [])
                ) if operation_guard is not None else []
                batch_key = ",".join(item.id for item in batch)
                if batch_key not in completed:
                    completed.append(batch_key)
                on_progress(
                    {
                        "completed_batches": completed,
                        "unprocessed_batches": [
                            key for key in batch_keys if key not in completed
                        ],
                        "source_outcomes": dict(initial_source_outcomes),
                        "reconciliation_summary": dict(initial_summary),
                        "outbound_summaries": list(outbound_summaries),
                        "current_batch": None,
                        "current_batch_key": None,
                    }
                )

        outbound_summary = None
        if outbound_summaries:
            outbound_summary = {
                **outbound_summaries[0],
                "source_count": len(source_chunks),
                "batch_count": total_batches,
                "completed_batch_count": len(outbound_summaries),
                "redactions": sorted(
                    {
                        redaction
                        for summary in outbound_summaries
                        for redaction in summary.get("redactions", [])
                    }
                ),
                "status": "completed",
            }
        final_result = {
            "mode": "initial",
            "processing_mode": "model",
            "provider": model_config.provider,
            "model": model_config.model,
            "schema_catalog": schema_catalog_metadata(),
            "created_count": len(created_events),
            "created_event_count": len(created_events),
            "created_insight_count": len(created_insights),
            "created_answer_count": len(created_answers),
            "created_basic_fact_count": len(created_basic_facts),
            "created_identity_mention_count": len(created_person_mentions),
            "created_identity_candidate_count": len(created_identity_candidates),
            "source_outcomes": initial_source_outcomes,
            "reconciliation_summary": initial_summary,
            "results": results,
            "events": [_serialize(item) for item in created_events],
            "insights": [_serialize(item) for item in created_insights],
            "answers": [_serialize(item) for item in created_answers],
            "user_facts": [_serialize(item) for item in created_basic_facts],
            "outbound_summary": outbound_summary,
        }
        self._mark_draft_committed(payload, user_id, operation_guard)
        return final_result

    def _resolve_extraction_draft_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        draft_id = _optional_text(payload.get("draft_id"), 120)
        if not draft_id:
            return dict(payload)
        user_id = _required_text(payload, "user_id", 100, label="用户")
        draft = self.repository.get_extraction_draft(draft_id, user_id)
        if not draft:
            raise ValueError("提取草稿不存在或不属于当前用户")
        if draft.get("status") != "pending":
            raise ValueError("这份提取草稿已经处理过")
        draft_mode = str(draft.get("mode") or "initial")
        requested_mode = str(payload.get("mode") or draft_mode)
        if requested_mode != draft_mode:
            raise StaleSourceError("提交模式与提取草稿不一致，请重新生成草稿")
        resolved = dict(payload)
        resolved["event_ids"] = draft.get("source_event_ids") or []
        resolved["mode"] = draft_mode
        resolved["source_contexts"] = draft.get("source_contexts") or []
        return resolved
