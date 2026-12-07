"""Cross-event answer aggregation and confirmation workflow.

The workflow deliberately consumes only persisted AnswerMemory records and the
short summaries of their linked EventMemory records.  Raw source archives never
cross this seam.  A generated answer remains a pending AnswerMemory until the
user explicitly confirms it.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable

from .application_contracts import (
    ApiValidationError,
    require_scoped_restore_command as _require_scoped_restore_command,
    required_text as _required_text,
    serialize_node as _serialize,
)
from .domain_commands import (
    DomainIdempotencyConflict,
    DomainNotFoundError,
    DomainRevisionConflict,
    DomainStateConflict,
)
from .eligibility import EligibilityPurpose, evaluate
from .enums import (
    AnswerMemoryStatus,
    AnswerReviewAction,
    AnswerScope,
    AnswerStatus,
    AnswerType,
    EdgeStatus,
    EdgeType,
    EventStatus,
    FrameworkType,
    InsightDecision,
    MemoryOrigin,
    MemoryType,
    PatternStatus,
    SensitivityLevel,
    SourceType,
    VerificationStatus,
)
from .models import (
    AnswerMemory,
    AnswerReviewRecord,
    AnswerRevision,
    Edge,
    EventMemory,
    PatternBeliefMemory,
    utc_now,
)
from .outbound_gateway import (
    OutboundGateway,
    OutboundPolicyError,
    assert_outbound_policy_snapshot,
)
from .source_archive import (
    is_source_archive as _is_source_archive,
)


MIN_ACTIVE_ANSWERS = 3
MAX_AGGREGATION_ANSWERS = 50
MAX_AGGREGATED_CONTENT = 2_000
MAX_AGGREGATED_EVIDENCE = 2_000
ANSWER_AGGREGATION_VERSION = "answer-aggregation-v2"


def _blocked_runtime_capabilities(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Fail closed when the workflow is used without a policy adapter."""

    return {
        "actions": {
            "model_chat_allowed": False,
            "model_chat_blocked_reasons": ["未提供外部模型隐私策略"],
        }
    }


class AnswerAggregationWorkflow:
    """Create reviewable cross-event answer candidates on explicit request."""

    def __init__(
        self,
        repository: Any,
        *,
        runtime_capabilities: Callable[..., dict[str, Any]] | None = None,
        model_config_loader: Callable[[], Any],
        chat_completion: Callable[..., dict[str, Any]],
        outbound_gateway: OutboundGateway | None = None,
    ) -> None:
        self.repository = repository
        self._runtime_capabilities = runtime_capabilities or _blocked_runtime_capabilities
        self._model_config_loader = model_config_loader
        self._chat_completion = chat_completion
        self._outbound_gateway = outbound_gateway

    def aggregate(
        self,
        payload: dict[str, Any],
        *,
        before_commit: Callable[[Any | None], None] | None = None,
    ) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100, label="用户")
        all_answers, event_by_id = self._eligible_answers(user_id)
        evidence_event_by_id = self._active_evidence_index(user_id)
        if not all_answers:
            raise ValueError("至少需要 3 条有效回答才能进行整体归纳")

        requested_ids = _answer_ids_from_payload(payload)
        if requested_ids is None:
            selected = _default_aggregation_group(
                all_answers,
                event_by_id,
            )[:MAX_AGGREGATION_ANSWERS]
        else:
            if len(requested_ids) > MAX_AGGREGATION_ANSWERS:
                raise ValueError(f"一次最多选择 {MAX_AGGREGATION_ANSWERS} 条回答")
            by_id = {answer.id: answer for answer in all_answers}
            # Keep an explicitly selected answer visible long enough for the
            # outbound gateway to explain why one of its rejected sources
            # blocks model use.  Automatic selection still uses the strict
            # central aggregate gate above.
            for item in self.repository.list_memories(user_id, MemoryType.ANSWER):
                if (
                    isinstance(item, AnswerMemory)
                    and item.id in requested_ids
                    and _aggregate_candidate_shape_is_valid(item)
                ):
                    by_id[item.id] = item
            missing = [answer_id for answer_id in requested_ids if answer_id not in by_id]
            if missing:
                raise ValueError("只能选择本用户当前有效的回答记忆")
            selected = [by_id[answer_id] for answer_id in requested_ids]

        if len(selected) < MIN_ACTIVE_ANSWERS:
            raise ValueError("至少需要 3 条有效回答才能进行整体归纳")

        selected = selected[:MAX_AGGREGATION_ANSWERS]
        source_answer_ids = [answer.id for answer in selected]
        evidence_event_ids = _answer_evidence_ids(selected, evidence_event_by_id)
        aggregation_key = _aggregation_key(selected)
        reconcile_target = self._reconcile_target(
            user_id,
            payload.get("_reconcile_answer_id"),
        )
        existing = self._pending_candidate(user_id, aggregation_key)
        if existing is not None:
            return {
                "candidate": _serialize(existing),
                "created_count": 0,
                "source_answer_ids": source_answer_ids,
                "evidence_event_ids": evidence_event_ids,
                "input_count": len(selected),
                "mode": "existing_pending",
                "message": "这组回答已经有一条待确认的整体归纳",
            }

        patterns = self._aggregation_patterns(
            user_id,
            evidence_event_by_id,
            selected_evidence_ids=set(evidence_event_ids),
            related_pattern_ids={
                pattern_id
                for answer in selected
                for pattern_id in answer.related_pattern_ids
            },
        )
        pattern_context_event_ids = _unique(
            event_id
            for pattern in patterns
            for event_id in pattern.evidence_event_ids
            if event_id in evidence_event_by_id
        )
        aggregation_sensitivity = _highest_sensitivity(
            [
                *(answer.sensitivity for answer in selected),
                *(evidence_event_by_id[event_id].sensitivity for event_id in evidence_event_ids),
                *(pattern.sensitivity for pattern in patterns),
                *(
                    evidence_event_by_id[event_id].sensitivity
                    for event_id in pattern_context_event_ids
                ),
            ]
        )
        known_names = _bounded_list(payload.get("known_names"), 20, 120)
        runtime = self._runtime_capabilities(
            user_id,
            sensitivity=aggregation_sensitivity,
            explicit_consent=False,
            enforce_per_request_consent=False,
            event_ids=evidence_event_ids,
        )
        model_config = self._model_config_loader()
        model_candidate: dict[str, Any] | None = None
        mode = "local"
        blocked_reasons = list(
            ((runtime.get("actions") or {}).get("model_chat_blocked_reasons") or [])
        )
        outbound_source_ids = _unique(
            [
                *source_answer_ids,
                *evidence_event_ids,
                *(pattern.id for pattern in patterns),
                *pattern_context_event_ids,
            ]
        )
        outbound_summary: dict[str, Any] | None = None
        if self._outbound_gateway is None and getattr(model_config, "connected", False):
            raise ApiValidationError(
                "回答归纳已阻断：未提供外部模型隐私策略",
                code="outbound_gateway_required",
            )
        elif self._outbound_gateway is not None:
            outbound_policy = self._outbound_gateway.policy_profile(
                user_id,
                model_config=model_config,
            )
            assert_outbound_policy_snapshot(
                payload.get("_expected_chat_policy"),
                outbound_policy.public_dict(),
                label="回答归纳",
            )
            if getattr(model_config, "connected", False):
                messages = _answer_aggregation_messages(
                    selected,
                    event_by_id,
                    patterns,
                )
                try:
                    result, prepared = self._outbound_gateway.send_chat(
                        user_id,
                        messages,
                        sensitivity=aggregation_sensitivity,
                        purpose="answer_aggregation",
                        source_ids=outbound_source_ids,
                        known_names=known_names,
                        model_config=model_config,
                        policy_profile=outbound_policy,
                    )
                except OutboundPolicyError as exc:
                    raise ApiValidationError(
                        "回答归纳已阻断：" + str(exc),
                        code=exc.code,
                    ) from exc
                else:
                    model_candidate = _candidate_from_model(result)
                    mode = "model"
                    outbound_summary = prepared.summary(status="completed")
                    if model_candidate is None:
                        return {
                            "candidate": None,
                            "created_count": 0,
                            "updated_count": 0,
                            "evidence_refreshed_count": 0,
                            "source_answer_ids": source_answer_ids,
                            "evidence_event_ids": evidence_event_ids,
                            "input_count": len(selected),
                            "mode": "model_no_candidate",
                            "runtime_capabilities": runtime,
                            "outbound_summary": outbound_summary,
                            "message": "所选回答没有足够一致的共同核心，本次未生成跨事件回答",
                        }
            else:
                outbound_summary = {
                    **outbound_policy.public_dict(),
                    "purpose": "answer_aggregation",
                    "source_count": len(outbound_source_ids),
                    "status": "blocked" if blocked_reasons else "ready",
                    "blocked_reasons": _unique(blocked_reasons),
                    "error_code": "policy_blocked" if blocked_reasons else None,
                    "details_available": True,
                }
        if outbound_summary is None and blocked_reasons:
            outbound_summary = {
                "purpose": "answer_aggregation",
                "processing_mode": "local",
                "provider": str(getattr(model_config, "provider", "local") or "local"),
                "model": str(getattr(model_config, "model", "") or ""),
                "source_count": len(outbound_source_ids),
                "status": "blocked",
                "blocked_reasons": _unique(blocked_reasons),
                "error_code": "policy_blocked",
                "details_available": True,
            }

        candidate = self._build_candidate(
            user_id=user_id,
            selected=selected,
            evidence_event_by_id=evidence_event_by_id,
            patterns=patterns,
            model_candidate=model_candidate,
            aggregation_key=aggregation_key,
        )
        candidate_edges = [
            Edge(
                user_id=user_id,
                source_id=candidate.id,
                target_id=event_id,
                edge_type=EdgeType.ANSWER_EVIDENCE,
                status=EdgeStatus.PROPOSED,
                confidence=candidate.confidence,
                properties={
                    "source": "answer_aggregation",
                    "source_answer_ids": source_answer_ids,
                    "evidence_text": candidate.evidence_text,
                },
            )
            for event_id in candidate.evidence_event_ids
        ]
        memories: list[AnswerMemory] = [candidate]
        edges = list(candidate_edges)
        created_count = 1
        updated_count = 0
        evidence_refreshed_count = 0
        if reconcile_target is not None:
            if _answer_business_content(candidate) == _answer_business_content(
                reconcile_target
            ):
                refreshed = reconcile_target.model_copy(
                    update={
                        "source_event_ids": candidate.source_event_ids,
                        "evidence_event_ids": candidate.evidence_event_ids,
                        "source_answer_ids": candidate.source_answer_ids,
                        "source_answer_versions": candidate.source_answer_versions,
                        "related_pattern_ids": candidate.related_pattern_ids,
                        "aggregation_key": candidate.aggregation_key,
                        "confidence": candidate.confidence,
                        "sensitivity": candidate.sensitivity,
                        "status": AnswerMemoryStatus.ACTIVE,
                        "updated_at": utc_now(),
                    }
                )
                memories = [refreshed]
                edges = _aggregate_evidence_edges(
                    self.repository,
                    refreshed,
                    status=EdgeStatus.CONFIRMED,
                    reason="evidence_refreshed",
                )
                candidate = refreshed
                created_count = 0
                updated_count = 1
                evidence_refreshed_count = 1
                mode = "confirmed_refreshed"
            else:
                needs_review = reconcile_target.model_copy(
                    update={
                        "status": AnswerMemoryStatus.NEEDS_REVIEW,
                        "updated_at": utc_now(),
                    }
                )
                memories.insert(0, needs_review)
                edges = [
                    *_aggregate_evidence_edges(
                        self.repository,
                        needs_review,
                        status=EdgeStatus.PROPOSED,
                        reason="material_content_change",
                    ),
                    *candidate_edges,
                ]
                updated_count = 1
        self.repository.save_memory_edge_transaction(
            memories=memories,
            edges=edges,
            before_write=before_commit,
        )
        return {
            "candidate": _serialize(candidate),
            "created_count": created_count,
            "updated_count": updated_count,
            "evidence_refreshed_count": evidence_refreshed_count,
            "source_answer_ids": source_answer_ids,
            "evidence_event_ids": evidence_event_ids,
            "input_count": len(selected),
            "mode": mode,
            "runtime_capabilities": runtime,
            "outbound_summary": outbound_summary,
            "message": (
                "已生成一条待确认的跨事件回答"
                if mode == "model"
                else (
                    "已生成一条待确认的跨事件回答（本次未调用外部模型："
                    + "；".join(blocked_reasons)
                    + "）"
                    if blocked_reasons
                    else "已生成一条待确认的跨事件回答"
                )
            ),
        }

    def reconcile_aggregate(
        self,
        answer_id: str,
        *,
        user_id: str,
        expected_chat_policy: dict[str, Any] | None = None,
        before_commit: Callable[[Any | None], None] | None = None,
    ) -> dict[str, Any]:
        target = self._reconcile_target(user_id, answer_id)
        assert target is not None
        eligible, _ = self._eligible_answers(user_id)
        eligible_by_id = {answer.id: answer for answer in eligible}
        eligible_source_ids = [
            source_id
            for source_id in target.source_answer_ids
            if source_id in eligible_by_id
        ]
        if len(eligible_source_ids) < MIN_ACTIVE_ANSWERS:
            updated = target.model_copy(
                update={
                    "status": AnswerMemoryStatus.NEEDS_REVIEW,
                    "updated_at": utc_now(),
                }
            )
            self.repository.save_memory_edge_transaction(
                memories=[updated],
                edges=_aggregate_evidence_edges(
                    self.repository,
                    updated,
                    status=EdgeStatus.PROPOSED,
                    reason="insufficient_evidence",
                ),
                before_write=before_commit,
            )
            return {
                "candidate": _serialize(updated),
                "created_count": 0,
                "updated_count": 1,
                "evidence_refreshed_count": 0,
                "insufficient_evidence_count": 1,
                "input_count": sum(
                    source_id in eligible_by_id
                    for source_id in target.source_answer_ids
                ),
                "mode": "insufficient_evidence",
                "message": "原整体归纳的有效来源已不足，历史保留但退出 AI 使用",
            }
        return self.aggregate(
            {
                "user_id": user_id,
                "answer_ids": eligible_source_ids,
                "_reconcile_answer_id": target.id,
                "_expected_chat_policy": expected_chat_policy,
            },
            before_commit=before_commit,
        )

    def _reconcile_target(
        self,
        user_id: str,
        answer_id: Any,
    ) -> AnswerMemory | None:
        target_id = str(answer_id or "").strip()
        if not target_id:
            return None
        target = self.repository.get_memory(target_id)
        if (
            not isinstance(target, AnswerMemory)
            or target.user_id != user_id
            or not target.source_answer_ids
            or not target.aggregation_key
        ):
            raise ValueError("需要整理的整体归纳不存在")
        if target.status == AnswerMemoryStatus.RETIRED or target.verification_status not in {
            VerificationStatus.USER_CONFIRMED,
            VerificationStatus.USER_CORRECTED,
        }:
            raise ValueError("只有已确认且未停用的整体归纳可以自动整理证据")
        return target

    def confirm(self, answer_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        user_id = _required_text(payload, "user_id", 100, label="用户")
        node = self.repository.get_memory(answer_id)
        if not isinstance(node, AnswerMemory) or node.user_id != user_id:
            raise DomainNotFoundError("回答记忆不存在")
        action = _answer_review_action(payload)
        if action == AnswerReviewAction.RESTORE_TO_PENDING:
            _require_scoped_restore_command(
                payload,
                store_id=str(getattr(self.repository, "store_version_id", "default")),
            )
            if not any(
                review.action == AnswerReviewAction.REJECT
                for review in self.repository.list_answer_reviews(
                    user_id,
                    answer_id=answer_id,
                )
            ):
                raise DomainStateConflict(
                    "只有存在明确拒绝记录的回答可以恢复到待判断"
                )
        if action == AnswerReviewAction.CONFIRM and (
            "answer_contents" in payload or "evidence_text" in payload
        ):
            action = AnswerReviewAction.CORRECT
        if _is_single_event_answer(node):
            return self._review_single_answer(node, payload, action)
        return self._review_aggregate_answer(node, payload, action)

    def _review_single_answer(
        self,
        node: AnswerMemory,
        payload: dict[str, Any],
        action: AnswerReviewAction,
    ) -> dict[str, Any]:
        replay = self._answer_review_replay(node, payload, action)
        if replay is not None:
            return replay
        _check_expected_answer_version(node, payload)
        if action == AnswerReviewAction.RESTORE_TO_PENDING:
            if not _is_rejected_answer(node):
                raise DomainStateConflict("只有被用户明确拒绝的回答可以恢复到待判断")
            updated = node.model_copy(
                update={
                    "status": AnswerMemoryStatus.PENDING,
                    "answer_status": AnswerStatus.HYPOTHESIS,
                    "verification_status": VerificationStatus.UNREVIEWED,
                    "user_verified": False,
                    "updated_at": utc_now(),
                }
            )
            return self._commit_answer_review(
                node,
                updated,
                payload,
                action,
                edge_status=EdgeStatus.PROPOSED,
                message="回答已恢复到待判断，重新确认前不会参与 AI 使用",
                dependency_ids=[],
            )
        if node.status == AnswerMemoryStatus.RETIRED:
            raise DomainStateConflict("这条回答已经处理，不能重复审核")
        if node.verification_status in {
            VerificationStatus.USER_CONFIRMED,
            VerificationStatus.USER_CORRECTED,
        } and node.status != AnswerMemoryStatus.NEEDS_REVIEW and action in {
            AnswerReviewAction.CONFIRM,
            AnswerReviewAction.CORRECT,
            AnswerReviewAction.REJECT,
        }:
            raise DomainStateConflict("这条回答已经确认，不能重复审核")
        if node.status not in {
            AnswerMemoryStatus.ACTIVE,
            AnswerMemoryStatus.REVISED,
            AnswerMemoryStatus.NEEDS_REVIEW,
            AnswerMemoryStatus.PENDING,
        }:
            raise DomainStateConflict("这条回答当前不可审核")
        if "answer_contents" in payload and not str(payload.get("answer_contents") or "").strip():
            raise ValueError("回答内容不能为空")
        if "evidence_text" in payload and not str(payload.get("evidence_text") or "").strip():
            raise ValueError("证据说明不能为空")

        new_contents = _bounded_text(payload.get("answer_contents"), 2_000) or node.answer_contents
        new_evidence = _bounded_text(payload.get("evidence_text"), 2_000) or node.evidence_text
        corrected = (
            action == AnswerReviewAction.CORRECT
            or new_contents != node.answer_contents
            or new_evidence != node.evidence_text
        )
        if action == AnswerReviewAction.CONFIRM and corrected:
            action = AnswerReviewAction.CORRECT

        linked_ids = _unique(node.source_event_ids + node.evidence_event_ids)
        evidence_events = self._review_evidence_index(node.user_id)
        if action in {AnswerReviewAction.CONFIRM, AnswerReviewAction.CORRECT}:
            has_explicit_evidence = "evidence_event_ids" in payload or "source_event_ids" in payload
            additional_ids = _bounded_ids(
                payload.get(
                    "evidence_event_ids",
                    payload.get("source_event_ids"),
                )
            )
            if node.status == AnswerMemoryStatus.NEEDS_REVIEW and has_explicit_evidence:
                # Evidence invalidation turns the prior links into historical
                # context.  A re-review may replace them with the events the
                # user selected in the review form instead of being forced to
                # keep a retired event ID forever.
                linked_ids = additional_ids
            else:
                linked_ids = _unique(linked_ids + additional_ids)
            if any(event_id not in evidence_events for event_id in linked_ids):
                raise ValueError("回答的证据事件已失效，请先修订证据")

        source_event_ids = list(node.source_event_ids)
        evidence_event_ids = list(node.evidence_event_ids)
        if "evidence_event_ids" in payload or "source_event_ids" in payload:
            additional_ids = _bounded_ids(
                payload.get(
                    "evidence_event_ids",
                    payload.get("source_event_ids"),
                )
            )
            if node.status == AnswerMemoryStatus.NEEDS_REVIEW:
                source_event_ids = list(additional_ids)
                evidence_event_ids = list(additional_ids)
            else:
                source_event_ids = _unique(source_event_ids + additional_ids)
                evidence_event_ids = _unique(evidence_event_ids + additional_ids)

        revisions = list(node.revision_history)
        if corrected and (new_contents != node.answer_contents or new_evidence != node.evidence_text):
            revisions.append(
                AnswerRevision(
                    answer_contents=node.answer_contents,
                    evidence_text=node.evidence_text,
                    changed_by=str(payload.get("changed_by") or payload.get("reviewed_by") or node.user_id).strip()[:100]
                    or "user",
                )
            )
        if action in {AnswerReviewAction.CONFIRM, AnswerReviewAction.CORRECT}:
            updated = node.model_copy(
                update={
                    "answer_contents": new_contents,
                    "evidence_text": new_evidence,
                    "source_event_ids": source_event_ids,
                    "evidence_event_ids": evidence_event_ids,
                    "status": AnswerMemoryStatus.REVISED if corrected else AnswerMemoryStatus.ACTIVE,
                    "answer_status": AnswerStatus.REVISED if corrected else AnswerStatus.VALIDATED,
                    "verification_status": (
                        VerificationStatus.USER_CORRECTED
                        if corrected
                        else VerificationStatus.USER_CONFIRMED
                    ),
                    "user_verified": True,
                    "revision_history": revisions[-20:],
                    "updated_at": utc_now(),
                }
            )
            edge_status = EdgeStatus.CONFIRMED
            message = "回答已修正并确认，可参与跨事件归纳" if corrected else "回答已确认，可参与跨事件归纳"
        elif action == AnswerReviewAction.REJECT:
            updated = node.model_copy(
                update={
                    "status": AnswerMemoryStatus.RETIRED,
                    "answer_status": AnswerStatus.RETIRED,
                    "verification_status": VerificationStatus.REJECTED,
                    "user_verified": False,
                    "updated_at": utc_now(),
                }
            )
            edge_status = EdgeStatus.REJECTED
            message = "回答已拒绝，历史来源仍保留"
        else:
            updated = node.model_copy(
                update={
                    "status": AnswerMemoryStatus.RETIRED,
                    "answer_status": AnswerStatus.RETIRED,
                    "updated_at": utc_now(),
                }
            )
            edge_status = EdgeStatus.RETIRED
            message = "回答已停用，历史来源仍保留"
        commit_dependencies = (
            linked_ids
            if action in {AnswerReviewAction.CONFIRM, AnswerReviewAction.CORRECT}
            else []
        )
        return self._commit_answer_review(
            node,
            updated,
            payload,
            action,
            edge_status=edge_status,
            message=message,
            dependency_ids=commit_dependencies,
        )

    def _review_aggregate_answer(
        self,
        node: AnswerMemory,
        payload: dict[str, Any],
        action: AnswerReviewAction,
    ) -> dict[str, Any]:
        replay = self._answer_review_replay(node, payload, action)
        if replay is not None:
            return replay
        _check_expected_answer_version(node, payload)
        if action == AnswerReviewAction.RESTORE_TO_PENDING:
            if not _is_rejected_answer(node):
                raise DomainStateConflict("只有被用户明确拒绝的整体归纳可以恢复到待判断")
            updated = node.model_copy(
                update={
                    "status": AnswerMemoryStatus.PENDING,
                    "answer_status": AnswerStatus.HYPOTHESIS,
                    "verification_status": VerificationStatus.UNREVIEWED,
                    "user_verified": False,
                    "updated_at": utc_now(),
                }
            )
            return self._commit_answer_review(
                node,
                updated,
                payload,
                action,
                edge_status=EdgeStatus.PROPOSED,
                message="整体归纳已恢复到待判断，重新确认前不会参与 AI 使用",
                dependency_ids=[],
            )
        if node.status == AnswerMemoryStatus.RETIRED:
            raise DomainStateConflict("这条整体归纳已经处理，不能重复审核")
        if action != AnswerReviewAction.RETIRE and node.status not in {
            AnswerMemoryStatus.PENDING,
            AnswerMemoryStatus.NEEDS_REVIEW,
        }:
            raise DomainStateConflict("这条整体归纳已经处理，不能重复审核")
        if not node.aggregation_key or not node.source_answer_ids:
            raise ValueError("只有整体归纳候选可以确认")
        if "answer_contents" in payload and not str(payload.get("answer_contents") or "").strip():
            raise ValueError("回答内容不能为空")
        if "evidence_text" in payload and not str(payload.get("evidence_text") or "").strip():
            raise ValueError("证据说明不能为空")
        if action in {AnswerReviewAction.CONFIRM, AnswerReviewAction.CORRECT}:
            current_answers, _ = self._eligible_answers(node.user_id)
            current_answers_by_id = {answer.id: answer for answer in current_answers}
            if any(answer_id not in current_answers_by_id for answer_id in node.source_answer_ids):
                raise ValueError("整体归纳的来源回答已失效，请重新归纳")
            if any(
                node.source_answer_versions.get(answer_id)
                and node.source_answer_versions[answer_id]
                != current_answers_by_id[answer_id].updated_at.isoformat()
                for answer_id in node.source_answer_ids
            ):
                raise ValueError("整体归纳的来源回答已变化，请重新归纳")
            current_patterns = self._confirmed_patterns(node.user_id)
            if any(
                pattern_id not in {pattern.id for pattern in current_patterns}
                for pattern_id in node.related_pattern_ids
            ):
                raise ValueError("整体归纳引用的模式已失效，请重新归纳")
            event_by_id = self._active_evidence_index(node.user_id)
            linked_ids = _unique(node.evidence_event_ids + node.source_event_ids)
            if any(event_id not in event_by_id for event_id in linked_ids):
                raise ValueError("整体归纳的证据事件已失效，请重新归纳")
            new_contents = _bounded_text(payload.get("answer_contents"), MAX_AGGREGATED_CONTENT) or node.answer_contents
            new_evidence = _bounded_text(payload.get("evidence_text"), MAX_AGGREGATED_EVIDENCE) or node.evidence_text
            corrected = action == AnswerReviewAction.CORRECT or new_contents != node.answer_contents or new_evidence != node.evidence_text
            revisions = list(node.revision_history)
            if corrected and (new_contents != node.answer_contents or new_evidence != node.evidence_text):
                revisions.append(
                    AnswerRevision(
                        answer_contents=node.answer_contents,
                        evidence_text=node.evidence_text,
                        changed_by=str(payload.get("changed_by") or node.user_id).strip()[:100] or "user",
                    )
                )
            updated = node.model_copy(
                update={
                    "answer_contents": new_contents,
                    "evidence_text": new_evidence,
                    "status": AnswerMemoryStatus.ACTIVE,
                    "answer_status": AnswerStatus.VALIDATED if not corrected else AnswerStatus.REVISED,
                    "verification_status": VerificationStatus.USER_CORRECTED if corrected else VerificationStatus.USER_CONFIRMED,
                    "user_verified": True,
                    "revision_history": revisions[-20:],
                    "updated_at": utc_now(),
                }
            )
            edge_status = EdgeStatus.CONFIRMED
            message = "整体归纳已修正并确认，可参与回答召回" if corrected else "整体归纳已确认，可参与回答召回"
            dependency_ids = _unique(
                node.source_answer_ids + linked_ids + node.related_pattern_ids
            )
        elif action == AnswerReviewAction.REJECT:
            updated = node.model_copy(
                update={
                    "status": AnswerMemoryStatus.RETIRED,
                    "answer_status": AnswerStatus.RETIRED,
                    "verification_status": VerificationStatus.REJECTED,
                    "user_verified": False,
                    "updated_at": utc_now(),
                }
            )
            edge_status = EdgeStatus.REJECTED
            message = "整体归纳已拒绝，历史证据仍保留"
            dependency_ids = []
        else:
            updated = node.model_copy(
                update={
                    "status": AnswerMemoryStatus.RETIRED,
                    "answer_status": AnswerStatus.RETIRED,
                    "updated_at": utc_now(),
                }
            )
            edge_status = EdgeStatus.RETIRED
            message = "整体归纳已停用，历史证据仍保留"
            dependency_ids = []
        return self._commit_answer_review(
            node,
            updated,
            payload,
            action,
            edge_status=edge_status,
            message=message,
            dependency_ids=dependency_ids,
        )

    def _answer_review_replay(
        self,
        node: AnswerMemory,
        payload: dict[str, Any],
        action: AnswerReviewAction,
    ) -> dict[str, Any] | None:
        _, idempotency_key, fingerprint = _answer_review_request(
            node.id,
            payload,
            action,
        )
        existing = self.repository.get_answer_review(node.user_id, idempotency_key)
        if existing is None:
            return None
        if (
            existing.answer_id != node.id
            or existing.action != action
            or existing.payload_fingerprint != fingerprint
        ):
            raise DomainIdempotencyConflict(
                "幂等键冲突：相同幂等键对应了不同的回答审核内容"
            )
        response = dict(existing.result_snapshot)
        response["review"] = _serialize_answer_review(existing)
        response["idempotent_replay"] = True
        return response

    def _commit_answer_review(
        self,
        before: AnswerMemory,
        updated: AnswerMemory,
        payload: dict[str, Any],
        action: AnswerReviewAction,
        *,
        edge_status: EdgeStatus,
        message: str,
        dependency_ids: list[str],
    ) -> dict[str, Any]:
        updated = AnswerMemory.model_validate(updated.model_dump(mode="python"))
        normalized_payload, idempotency_key, fingerprint = _answer_review_request(
            before.id,
            payload,
            action,
        )
        result_snapshot = {
            "answer": _serialize(updated),
            "decision": "yes" if action in {AnswerReviewAction.CONFIRM, AnswerReviewAction.CORRECT} else "no",
            "confirmed": action in {AnswerReviewAction.CONFIRM, AnswerReviewAction.CORRECT},
            "action": action.value,
            "message": message,
        }
        review = AnswerReviewRecord(
            answer_id=before.id,
            user_id=before.user_id,
            action=action,
            idempotency_key=idempotency_key,
            payload_fingerprint=fingerprint,
            normalized_payload=normalized_payload,
            answer_snapshot=before.model_dump(mode="json"),
            result_snapshot=result_snapshot,
            reviewed_by=str(payload.get("reviewed_by") or payload.get("changed_by") or before.user_id).strip()[:100] or before.user_id,
        )
        edges = []
        edge_cas: list[tuple[str, Any, EdgeStatus]] = []
        selected_targets = set(updated.evidence_event_ids)
        for edge in self.repository.list_edges(before.user_id, include_rejected=True):
            if edge.source_id != before.id or edge.edge_type != EdgeType.ANSWER_EVIDENCE:
                continue
            target = self.repository.get_memory(edge.target_id)
            if (
                action == AnswerReviewAction.RESTORE_TO_PENDING
                and edge.status != EdgeStatus.REJECTED
            ):
                continue
            edge_cas.append((edge.id, edge.updated_at, edge.status))
            if edge.target_id not in selected_targets:
                if action in {AnswerReviewAction.CONFIRM, AnswerReviewAction.CORRECT} and edge.status not in {
                    EdgeStatus.REJECTED,
                    EdgeStatus.RETIRED,
                }:
                    edges.append(
                        edge.model_copy(
                            update={
                                "status": EdgeStatus.RETIRED,
                                "properties": {
                                    **edge.properties,
                                    "answer_review_action": action.value,
                                    "retired_reason": "answer_evidence_replaced",
                                },
                                "updated_at": utc_now(),
                            }
                        )
                    )
                continue
            edges.append(
                edge.model_copy(
                    update={
                        "status": edge_status,
                        "properties": _answer_evidence_edge_properties(
                            updated,
                            target,
                            edge_status=edge_status,
                            action=action,
                            existing=edge.properties,
                        ),
                        "updated_at": utc_now(),
                    }
                )
            )
        existing_targets = {edge.target_id for edge in edges}
        for event_id in (
            []
            if action == AnswerReviewAction.RESTORE_TO_PENDING
            else updated.evidence_event_ids
        ):
            target = self.repository.get_memory(event_id)
            if event_id in existing_targets or target is None:
                continue
            edges.append(
                Edge(
                    user_id=updated.user_id,
                    source_id=updated.id,
                    target_id=event_id,
                    edge_type=EdgeType.ANSWER_EVIDENCE,
                    status=edge_status,
                    confidence=updated.confidence,
                    properties=_answer_evidence_edge_properties(
                        updated,
                        target,
                        edge_status=edge_status,
                        action=action,
                        existing=None,
                    ),
                )
            )
        dependency_cas = []
        for dependency_id in sorted(set(dependency_ids)):
            dependency = self.repository.get_memory(dependency_id)
            if dependency is not None and dependency.id != before.id:
                dependency_cas.append((dependency.id, dependency.updated_at))
        result, persisted_review, replay = self.repository.save_answer_review_transaction(
            answer=updated,
            edges=edges,
            review=review,
            expected_status=before.status,
            expected_updated_at=before.updated_at,
            dependency_cas=dependency_cas,
            edge_cas=edge_cas,
        )
        if not replay and not result:
            raise DomainRevisionConflict("审核冲突：回答版本或证据版本已改变，请刷新后重试")
        response = dict(result)
        response["review"] = _serialize_answer_review(persisted_review)
        if replay:
            response["idempotent_replay"] = True
        return response

    def _eligible_answers(self, user_id: str) -> tuple[list[AnswerMemory], dict[str, EventMemory]]:
        event_by_id = self._active_event_index(user_id)
        evidence_event_by_id = self._active_evidence_index(user_id)
        answers: list[AnswerMemory] = []
        for item in self.repository.list_memories(user_id, MemoryType.ANSWER):
            if not isinstance(item, AnswerMemory):
                continue
            if not _is_single_event_answer(item):
                continue
            if not evaluate(
                item,
                EligibilityPurpose.AGGREGATE,
                user_id=user_id,
                repository=self.repository,
            ).eligible:
                continue
            answers.append(item)
        answers.sort(key=lambda item: (item.updated_at, item.created_at, item.id), reverse=True)
        return answers, event_by_id

    def _active_event_index(self, user_id: str) -> dict[str, EventMemory]:
        return {
            item.id: item
            for item in self.repository.list_memories(user_id, MemoryType.EVENT)
            if isinstance(item, EventMemory)
            and evaluate(
                item,
                EligibilityPurpose.AGGREGATE,
                user_id=user_id,
                repository=self.repository,
            ).eligible
            and not _is_source_archive(item)
        }

    def _active_evidence_index(self, user_id: str) -> dict[str, EventMemory]:
        return {
            item.id: item
            for item in self.repository.list_memories(user_id, MemoryType.EVENT)
            if isinstance(item, EventMemory)
            and evaluate(
                item,
                EligibilityPurpose.AGGREGATE,
                user_id=user_id,
                repository=self.repository,
            ).eligible
        }

    def _review_evidence_index(self, user_id: str) -> dict[str, EventMemory]:
        """Allow review of a published event's content before event approval.

        The answer remains ineligible for recall and aggregation until its
        evidence event becomes active. Retired and stale-source events stay
        excluded.
        """
        active = self._active_evidence_index(user_id)
        for item in self.repository.list_memories(user_id, MemoryType.EVENT):
            if not isinstance(item, EventMemory) or _is_source_archive(item):
                continue
            if item.status not in {EventStatus.PENDING, EventStatus.NEEDS_REVIEW}:
                continue
            if evaluate(
                item,
                EligibilityPurpose.REVIEW_EVIDENCE,
                user_id=user_id,
                repository=self.repository,
            ).eligible:
                active[item.id] = item
        return active

    def _confirmed_patterns(self, user_id: str) -> list[PatternBeliefMemory]:
        return [
            item
            for item in self.repository.list_memories(user_id, MemoryType.PATTERN_BELIEF)
            if isinstance(item, PatternBeliefMemory)
            and evaluate(
                item,
                EligibilityPurpose.AGGREGATE,
                user_id=user_id,
                repository=self.repository,
            ).eligible
        ]

    def _aggregation_patterns(
        self,
        user_id: str,
        evidence_event_by_id: dict[str, EventMemory],
        *,
        selected_evidence_ids: set[str],
        related_pattern_ids: set[str],
    ) -> list[PatternBeliefMemory]:
        """Keep only relevant confirmed patterns with current evidence."""

        return [
            pattern
            for pattern in self._confirmed_patterns(user_id)
            if evaluate(
                pattern,
                EligibilityPurpose.AGGREGATE,
                user_id=user_id,
                repository=self.repository,
            ).eligible
            and (
                pattern.id in related_pattern_ids
                or bool(set(pattern.evidence_event_ids) & selected_evidence_ids)
            )
        ]

    def _pending_candidate(self, user_id: str, aggregation_key: str) -> AnswerMemory | None:
        for item in self.repository.list_memories(user_id, MemoryType.ANSWER):
            if not isinstance(item, AnswerMemory) or item.status != AnswerMemoryStatus.PENDING:
                continue
            if item.aggregation_key == aggregation_key:
                return item
        return None

    def _build_candidate(
        self,
        *,
        user_id: str,
        selected: list[AnswerMemory],
        evidence_event_by_id: dict[str, EventMemory],
        patterns: list[PatternBeliefMemory],
        model_candidate: dict[str, Any] | None,
        aggregation_key: str,
    ) -> AnswerMemory:
        model_candidate = model_candidate or {}
        answer_scope = _safe_scope(model_candidate.get("answer_scope"), selected, patterns)
        answer_type = _safe_enum(model_candidate.get("answer_type"), AnswerType, selected, "answer_type")
        answer_contents = _bounded_text(model_candidate.get("answer_contents"), MAX_AGGREGATED_CONTENT)
        if not answer_contents:
            answer_contents = _fallback_contents(selected)
        evidence_text = _bounded_text(model_candidate.get("evidence_text"), MAX_AGGREGATED_EVIDENCE)
        if not evidence_text:
            evidence_text = _fallback_evidence(selected)
        related_pattern_ids = _valid_pattern_ids(
            model_candidate.get("related_pattern_ids"), patterns
        )
        if answer_scope == AnswerScope.REPEATED_PATTERN and not related_pattern_ids:
            answer_scope = _safe_scope(None, selected, patterns)
            if answer_scope == AnswerScope.REPEATED_PATTERN:
                answer_scope = AnswerScope.SINGLE_EVENT
        framework_used = _frameworks_from_model(model_candidate.get("framework_used"), selected)
        applies_when = _bounded_list(model_candidate.get("applies_when"), 12, 160)
        not_applies_when = _bounded_list(model_candidate.get("not_applies_when"), 12, 160)
        evidence_event_ids = _answer_evidence_ids(selected, evidence_event_by_id)
        sensitivity = _highest_sensitivity(
            [
                *(answer.sensitivity for answer in selected),
                *(evidence_event_by_id[event_id].sensitivity for event_id in evidence_event_ids),
            ]
        )
        confidence_values = [answer.confidence for answer in selected if answer.confidence is not None]
        confidence = (
            min(1.0, max(0.0, sum(confidence_values) / len(confidence_values)))
            if confidence_values
            else None
        )
        return AnswerMemory(
            user_id=user_id,
            answer_scope=answer_scope,
            answer_type=answer_type,
            answer_contents=answer_contents,
            evidence_text=evidence_text,
            source=SourceType.MANUAL,
            source_event_ids=evidence_event_ids,
            evidence_event_ids=evidence_event_ids,
            source_answer_ids=[answer.id for answer in selected],
            source_answer_versions={
                answer.id: answer.updated_at.isoformat() for answer in selected
            },
            related_pattern_ids=related_pattern_ids,
            applies_when=applies_when,
            not_applies_when=not_applies_when,
            framework_used=framework_used,
            answer_status=AnswerStatus.HYPOTHESIS,
            status=AnswerMemoryStatus.PENDING,
            confidence=confidence,
            sensitivity=sensitivity,
            origin=MemoryOrigin.SYSTEM_INFERRED,
            verification_status=VerificationStatus.UNREVIEWED,
            aggregation_key=aggregation_key,
        )

def _is_single_event_answer(answer: AnswerMemory) -> bool:
    """Return whether an answer is an L1 single-event input candidate."""

    return (
        not answer.source_answer_ids
        and not answer.aggregation_key
    )


def _answer_business_content(answer: AnswerMemory) -> dict[str, Any]:
    return {
        "answer_scope": answer.answer_scope.value,
        "answer_type": answer.answer_type.value,
        "answer_contents": answer.answer_contents.strip(),
        "evidence_text": answer.evidence_text.strip(),
        "related_pattern_ids": sorted(answer.related_pattern_ids),
        "applies_when": list(answer.applies_when),
        "not_applies_when": list(answer.not_applies_when),
        "framework_used": [item.value for item in answer.framework_used],
    }


def _aggregate_evidence_edges(
    repository: Any,
    answer: AnswerMemory,
    *,
    status: EdgeStatus,
    reason: str,
) -> list[Edge]:
    target_ids = set(answer.evidence_event_ids)
    existing = [
        edge
        for edge in repository.list_edges(answer.user_id, include_rejected=True)
        if edge.source_id == answer.id and edge.edge_type == EdgeType.ANSWER_EVIDENCE
    ]
    by_target = {edge.target_id: edge for edge in existing}
    result: list[Edge] = []
    for edge in existing:
        if edge.target_id in target_ids:
            continue
        if edge.status in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}:
            continue
        result.append(
            edge.model_copy(
                update={
                    "status": EdgeStatus.RETIRED,
                    "properties": {
                        **edge.properties,
                        "evidence_review_status": "needs_review",
                        "evidence_review_reason": "evidence_removed",
                    },
                    "updated_at": utc_now(),
                }
            )
        )
    for event_id in answer.evidence_event_ids:
        target = repository.get_memory(event_id)
        edge = by_target.get(event_id)
        properties = _answer_evidence_edge_properties(
            answer,
            target,
            edge_status=status,
            action=AnswerReviewAction.CONFIRM,
            existing=edge.properties if edge is not None else None,
        )
        properties.update(
            {
                "source": "understanding_update",
                "evidence_review_status": (
                    "current" if status == EdgeStatus.CONFIRMED else "needs_review"
                ),
                "evidence_review_reason": reason,
            }
        )
        if edge is None:
            result.append(
                Edge(
                    user_id=answer.user_id,
                    source_id=answer.id,
                    target_id=event_id,
                    edge_type=EdgeType.ANSWER_EVIDENCE,
                    status=status,
                    confidence=answer.confidence,
                    properties=properties,
                )
            )
        elif edge.status not in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}:
            result.append(
                edge.model_copy(
                    update={
                        "status": status,
                        "confidence": answer.confidence,
                        "properties": properties,
                        "updated_at": utc_now(),
                    }
                )
            )
    return result


def _is_rejected_answer(answer: AnswerMemory) -> bool:
    return (
        answer.status == AnswerMemoryStatus.RETIRED
        and answer.answer_status == AnswerStatus.RETIRED
        and answer.verification_status == VerificationStatus.REJECTED
    )


def _answer_review_action(payload: dict[str, Any]) -> AnswerReviewAction:
    raw_action = str(payload.get("action") or "").strip().lower()
    if raw_action:
        try:
            return AnswerReviewAction(raw_action)
        except ValueError as exc:
            raise ApiValidationError(
                "不支持的回答审核动作", field="action", code="invalid_action"
            ) from exc
    raw_decision = str(payload.get("decision") or "").strip().lower()
    if raw_decision == InsightDecision.YES.value:
        return AnswerReviewAction.CONFIRM
    if raw_decision == InsightDecision.NO.value:
        return AnswerReviewAction.REJECT
    raise ApiValidationError(
        "回答审核需要 decision=yes/no 或 action=confirm/correct/reject/retire/restore_to_pending",
        field="decision",
        code="required",
    )


def _check_expected_answer_version(
    answer: AnswerMemory,
    payload: dict[str, Any],
) -> None:
    expected = str(payload.get("expected_updated_at") or "").strip()
    if not expected:
        return
    try:
        parsed = _parse_timestamp(expected)
    except ValueError as exc:
        raise DomainRevisionConflict("审核冲突：回答版本已改变，请刷新后重试") from exc
    current = answer.updated_at
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if parsed != current.astimezone(timezone.utc):
        raise DomainRevisionConflict("审核冲突：回答版本已改变，请刷新后重试")


def _parse_timestamp(value: str) -> datetime:
    """Parse API timestamps regardless of whether JSON uses ``Z`` or ``+00:00``."""

    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _answer_review_request(
    answer_id: str,
    payload: dict[str, Any],
    action: AnswerReviewAction,
) -> tuple[dict[str, Any], str, str]:
    normalized = {
        str(key): value
        for key, value in payload.items()
        if str(key) not in {"idempotency_key", "user_id"}
    }
    # ``decision=yes/no`` is the legacy spelling of the four explicit
    # actions.  Do not let the compatibility alias create a second command
    # identity for the same review.
    normalized.pop("decision", None)
    normalized["answer_id"] = answer_id
    normalized["action"] = action.value
    fingerprint = hashlib.sha256(
        json.dumps(
            normalized,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
    ).hexdigest()
    supplied_key = str(payload.get("idempotency_key") or "").strip()
    if supplied_key and len(supplied_key) > 200:
        raise ApiValidationError(
            "幂等键不能超过 200 个字符", field="idempotency_key", code="max_length"
        )
    idempotency_key = supplied_key or f"answer-review:{answer_id}:{action.value}:{fingerprint[:32]}"
    return normalized, idempotency_key, fingerprint


def _serialize_answer_review(record: AnswerReviewRecord) -> dict[str, Any]:
    payload = record.model_dump(mode="json")
    payload["action"] = record.action.value
    return payload


def _answer_evidence_edge_properties(
    answer: AnswerMemory,
    target: Any,
    *,
    edge_status: EdgeStatus,
    action: AnswerReviewAction,
    existing: dict[str, Any] | None,
) -> dict[str, Any]:
    """Refresh the complete ANSWER_EVIDENCE audit projection on every review."""

    properties = dict(existing or {})
    answer_version = answer.updated_at.isoformat()
    event_version = (
        target.updated_at.isoformat()
        if isinstance(target, EventMemory)
        else str(properties.get("event_version") or "")
    )
    source_answer_ids = list(answer.source_answer_ids) or [answer.id]
    evidence_status = edge_status.value
    if edge_status == EdgeStatus.CONFIRMED:
        evidence_review_status = "confirmed"
    else:
        evidence_review_status = evidence_status
    properties.update(
        {
            "source": "answer_review",
            "review_action": action.value,
            "answer_review_action": action.value,
            "evidence_review_status": evidence_review_status,
            "evidence_review_reason": "user_reviewed",
            "evidence_review_event_id": "",
            "answer_version": answer_version,
            "event_version": event_version,
            "evidence_text": answer.evidence_text,
            "source_answer_ids": source_answer_ids,
            "related_object_versions": {
                "source": {"id": answer.id, "version": answer_version},
                "target": {
                    "id": target.id if isinstance(target, EventMemory) else "",
                    "version": event_version,
                },
            },
        }
    )
    raw_items = properties.get("evidence_items")
    if not isinstance(raw_items, list) or not raw_items:
        evidence_id = "edge-evidence:" + hashlib.sha256(
            "\x1f".join(sorted((answer.id, str(getattr(target, "id", "")), EdgeType.ANSWER_EVIDENCE.value))).encode(
                "utf-8"
            )
        ).hexdigest()
        raw_items = [{"evidence_id": evidence_id}]
    properties["evidence_items"] = [
        {
            **(item if isinstance(item, dict) else {}),
            "source_id": answer.id,
            "target_id": getattr(target, "id", ""),
            "source_version": answer_version,
            "target_version": event_version,
            "status": evidence_status,
            "evidence_text": answer.evidence_text,
        }
        for item in raw_items
    ]
    return properties


def _bounded_ids(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return _unique(str(item).strip() for item in value if str(item).strip())[:20]


def _answer_evidence_ids(
    answers: list[AnswerMemory],
    active_events: dict[str, EventMemory],
) -> list[str]:
    """Keep the full active evidence index without dereferencing archives."""

    return _unique(
        event_id
        for answer in answers
        for event_id in (answer.evidence_event_ids + answer.source_event_ids)
        if event_id in active_events
    )


def _aggregate_candidate_shape_is_valid(answer: AnswerMemory) -> bool:
    """Keep explicit invalid-source selections diagnosable by SAFE02."""

    return (
        _is_single_event_answer(answer)
        and answer.status in {AnswerMemoryStatus.ACTIVE, AnswerMemoryStatus.REVISED}
        and answer.answer_status != AnswerStatus.RETIRED
        and answer.verification_status
        in {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}
    )


def _answer_ids_from_payload(payload: dict[str, Any]) -> list[str] | None:
    raw = payload.get("answer_ids")
    if raw is None:
        raw = payload.get("source_answer_ids")
    if raw is None:
        raw = payload.get("answer_memory_ids")
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ValueError("answer_ids 必须是数组")
    return _unique(str(item).strip() for item in raw if str(item).strip())


def _default_aggregation_group(
    answers: list[AnswerMemory],
    event_by_id: dict[str, EventMemory],
) -> list[AnswerMemory]:
    """Choose one deterministic, conservative group for automatic aggregation.

    Automatic runs must not ask the model to discover structure in a grab bag
    of unrelated answers.  Scope, type and the half-year of the source event
    are stable, explainable boundaries.  Explicit ``answer_ids`` bypass this
    selection because they represent the user's deliberate choice.
    """

    groups: dict[tuple[str, str, int, int], list[AnswerMemory]] = {}
    source_times: dict[str, datetime] = {}
    for answer in answers:
        source_time = _answer_source_time(answer, event_by_id)
        source_times[answer.id] = source_time
        half = 1 if source_time.month <= 6 else 2
        key = (
            answer.answer_scope.value,
            answer.answer_type.value,
            source_time.year,
            half,
        )
        groups.setdefault(key, []).append(answer)

    eligible = [group for group in groups.values() if len(group) >= MIN_ACTIVE_ANSWERS]
    if not eligible:
        return []
    for group in eligible:
        group.sort(
            key=lambda answer: (
                source_times[answer.id],
                answer.updated_at,
                answer.created_at,
                answer.id,
            ),
            reverse=True,
        )
    return max(
        eligible,
        key=lambda group: (
            source_times[group[0].id],
            len(group),
            group[0].answer_scope.value,
            group[0].answer_type.value,
        ),
    )


def _answer_source_time(
    answer: AnswerMemory,
    event_by_id: dict[str, EventMemory],
) -> datetime:
    source_events = [
        event_by_id[event_id]
        for event_id in _unique([*answer.evidence_event_ids, *answer.source_event_ids])
        if event_id in event_by_id
    ]
    source_dates = [
        event.occurred_at or event.created_at
        for event in source_events
    ]
    return max(source_dates) if source_dates else answer.created_at


def _aggregation_key(answers: list[AnswerMemory]) -> str:
    payload = [
        {
            "id": answer.id,
            "updated_at": answer.updated_at.isoformat(),
            "answer_contents": answer.answer_contents,
            "evidence_text": answer.evidence_text,
        }
        for answer in answers
    ]
    return hashlib.sha256(
        json.dumps(
            {"version": ANSWER_AGGREGATION_VERSION, "answers": payload},
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


def _answer_aggregation_messages(
    answers: list[AnswerMemory],
    event_by_id: dict[str, EventMemory],
    patterns: list[PatternBeliefMemory],
) -> list[dict[str, str]]:
    answer_payload = [
        {
            "id": answer.id,
            "answer_scope": answer.answer_scope.value,
            "answer_type": answer.answer_type.value,
            "answer_contents": answer.answer_contents,
            "evidence_text": answer.evidence_text,
            "applies_when": answer.applies_when,
            "not_applies_when": answer.not_applies_when,
            "framework_used": [item.value for item in answer.framework_used],
            "verification_status": answer.verification_status.value,
            "status": answer.status.value,
            "evidence_event_ids": answer.evidence_event_ids,
        }
        for answer in answers
    ]
    event_ids = _unique(
        event_id
        for answer in answers
        for event_id in (answer.evidence_event_ids + answer.source_event_ids)
        if event_id in event_by_id
    )
    event_payload = [
        {
            "id": event.id,
            "title": event.title,
            "summary": event.summary,
            "occurred_at": event.occurred_at.isoformat() if event.occurred_at else None,
        }
        for event_id in event_ids
        if (event := event_by_id[event_id]) is not None
    ]
    pattern_payload = [
        {
            "id": pattern.id,
            "pattern_name": pattern.pattern_name,
            "pattern_structure": pattern.pattern_structure.model_dump(mode="json"),
            "evidence_event_ids": pattern.evidence_event_ids,
            "status": pattern.status.value,
        }
        for pattern in patterns
    ]
    return [
        {
            "role": "system",
            "content": (
                "你是一个保守的自我理解工具。只能基于给定的 AnswerMemory、事件摘要和已确认模式，"
                "提出一条跨事件回答候选；不得读取或要求原始档案，不得诊断，不得把推测写成事实。"
                "必须返回 JSON 对象。"
            ),
        },
        {
            "role": "user",
            "content": (
                "请把这些有效回答归纳为最多一条待确认回答。回答必须保留与输入一致的语义，"
                "可以压缩重复表达，但不能新增动机、因果、人格判断或建议。"
                "只有当所有所选回答都表达同一个、可用一句话忠实概括的共同核心时，才返回 candidate。"
                "仅仅主题相近、情绪相似、共享泛化词语，或分别表达了不同立场，都不构成共同核心；"
                "不得把不同回答拼接成一个新立场。若不存在共同核心，必须返回空 candidate。"
                "answer_scope 只能使用既有枚举；若使用 repeated_pattern，related_pattern_ids 必须来自给出的已确认模式。"
                "若证据不足，请返回空 candidate，而不是编造。输出格式："
                "{candidate:{answer_scope,answer_type,answer_contents,evidence_text,applies_when,"
                "not_applies_when,framework_used,related_pattern_ids}}。\n"
                f"answers={json.dumps(answer_payload, ensure_ascii=False)}\n"
                f"event_summaries={json.dumps(event_payload, ensure_ascii=False)}\n"
                f"confirmed_patterns={json.dumps(pattern_payload, ensure_ascii=False)}"
            ),
        },
    ]


def _candidate_from_model(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    candidate = value.get("candidate")
    if not isinstance(candidate, dict):
        return None
    if not isinstance(candidate.get("answer_contents"), str):
        return None
    if not isinstance(candidate.get("evidence_text"), str):
        return None
    if (
        not candidate["answer_contents"].strip()
        or not candidate["evidence_text"].strip()
    ):
        return None
    return candidate


def _safe_scope(
    raw: Any,
    answers: list[AnswerMemory],
    patterns: list[PatternBeliefMemory],
) -> AnswerScope:
    try:
        if raw:
            return AnswerScope(str(raw))
    except ValueError:
        pass
    counts = Counter(answer.answer_scope for answer in answers if answer.answer_scope != AnswerScope.REPEATED_PATTERN)
    if counts:
        return counts.most_common(1)[0][0]
    if patterns:
        return AnswerScope.REPEATED_PATTERN
    return AnswerScope.SINGLE_EVENT


def _safe_enum(raw: Any, enum_type: Any, answers: list[AnswerMemory], field: str) -> Any:
    try:
        if raw:
            return enum_type(str(raw))
    except ValueError:
        pass
    values = [getattr(answer, field) for answer in answers]
    return Counter(values).most_common(1)[0][0]


def _valid_pattern_ids(raw: Any, patterns: list[PatternBeliefMemory]) -> list[str]:
    if not isinstance(raw, list):
        return []
    allowed = {pattern.id for pattern in patterns}
    return _unique(str(item).strip() for item in raw if str(item).strip() in allowed)[:20]


def _frameworks_from_model(raw: Any, answers: list[AnswerMemory]) -> list[FrameworkType]:
    allowed = {item for answer in answers for item in answer.framework_used}
    values = raw if isinstance(raw, list) else []
    frameworks = []
    for value in values:
        try:
            item = FrameworkType(str(value))
        except ValueError:
            continue
        if item in allowed:
            frameworks.append(item)
    if not frameworks:
        frameworks = list(allowed)
    if not frameworks:
        frameworks = [FrameworkType.NONE]
    if FrameworkType.NONE in frameworks and len(frameworks) > 1:
        frameworks = [item for item in frameworks if item != FrameworkType.NONE]
    return _unique(frameworks)


def _fallback_contents(answers: list[AnswerMemory]) -> str:
    values = _unique(answer.answer_contents.strip() for answer in answers if answer.answer_contents.strip())
    return _truncate("；".join(values), MAX_AGGREGATED_CONTENT) or "待确认的跨事件回答"


def _fallback_evidence(answers: list[AnswerMemory]) -> str:
    values = _unique(answer.evidence_text.strip() for answer in answers if answer.evidence_text.strip())
    return _truncate("；".join(values), MAX_AGGREGATED_EVIDENCE) or "来自所选有效回答记忆"


def _bounded_text(value: Any, maximum: int) -> str:
    return _truncate(str(value).strip(), maximum) if value is not None else ""


def _bounded_list(value: Any, maximum_items: int, maximum_chars: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return _unique(_bounded_text(item, maximum_chars) for item in value if str(item).strip())[:maximum_items]


def _highest_sensitivity(values: list[SensitivityLevel]) -> SensitivityLevel:
    rank = {
        SensitivityLevel.NORMAL: 0,
        SensitivityLevel.SENSITIVE: 1,
        SensitivityLevel.TRAUMA: 2,
    }
    return max(values or [SensitivityLevel.NORMAL], key=lambda item: rank[item])


def _unique(values: Any) -> list[Any]:
    result: list[Any] = []
    seen: set[str] = set()
    for value in values:
        text = str(value).strip()
        if text and text not in seen:
            seen.add(text)
            result.append(value)
    return result


def _truncate(value: str, maximum: int) -> str:
    return value[:maximum]
