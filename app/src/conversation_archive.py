"""Full AI conversation archives, with user evidence and context kept distinct."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict
from typing import Any
from uuid import uuid4

from .conversation_import import NormalizedConversation
from .domain_commands import DomainNotFoundError, DomainStateConflict
from .enums import (
    EventStatus,
    MemoryOrigin,
    SensitivityLevel,
    SourceType,
    VerificationStatus,
)
from .extraction_operations import MAX_CHARS_PER_EXTRACTION_REQUEST, source_revision
from .models import EventFact, EventMemory, utc_now
from .source_archive import (
    SourceArchiveWorkflow,
    is_reviewed_source_archive,
    normalize_source_archive_text,
    source_archive_identity_from_text,
    source_archive_text,
    source_review_reasons,
)


AI_CONVERSATION_ARCHIVE_SCHEMA = "psy-memory-ai-conversation-archive/v1"
_SUPPORTED_PROVIDERS = frozenset({"chatgpt", "claude", "generic"})
_SUPPORTED_ROLES = frozenset({"user", "assistant", "system", "tool"})
_PROJECTION_REF = re.compile(r"ai-conversation:([0-9a-f]{64})#chunk-[0-9]+")
_MAX_ASSISTANT_CONTEXT_CHARS = 5_000


def _canonical_message_text(value: Any) -> str:
    return str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def _conversation_content_hash(conversation: NormalizedConversation) -> str:
    canonical = [
        {
            "role": message.role,
            "text": _canonical_message_text(message.text),
        }
        for message in conversation.messages
    ]
    encoded = json.dumps(
        canonical,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _scoped_conversation_id(user_id: str, store_id: str, content_hash: str) -> str:
    encoded = json.dumps(
        [user_id, store_id, content_hash],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return "ai-conversation:" + hashlib.sha256(encoded).hexdigest()


def _projection_chunks(messages: list[tuple[str, str]]) -> dict[str, list[tuple[int, str]]]:
    """Keep the original chunk boundaries and retain each user's turn position."""
    chunks: dict[str, list[tuple[int, str]]] = {}
    pending: list[tuple[int, str]] = []
    length = 0
    limit = MAX_CHARS_PER_EXTRACTION_REQUEST

    def append_chunk(parts: list[tuple[int, str]]) -> None:
        normalized = normalize_source_archive_text("\n\n".join(text for _, text in parts))
        if normalized:
            chunks.setdefault(normalized, parts)

    for index, (role, text) in enumerate(messages):
        if role != "user" or not (text := _canonical_message_text(text)):
            continue
        if pending and length + 2 + len(text) > limit:
            append_chunk(pending)
            pending, length = [], 0
        for start in range(0, len(text), limit):
            part = text[start:start + limit]
            if start + limit < len(text):
                append_chunk([(index, part)])
            else:
                length += len(part) + (2 if pending else 0)
                pending.append((index, part))
    append_chunk(pending)
    return chunks


def _conversation_context(messages, parts, previous_user, next_user) -> list[dict[str, str]]:
    user_turns = dict(parts)
    start = previous_user[parts[0][0]] + 1
    end = next_user[parts[-1][0]]
    assistant_turns = {
        index: _canonical_message_text(text) for index, (role, text) in enumerate(messages[start:end], start)
        if role == "assistant" and text.strip()
    }
    if not assistant_turns:
        return []
    limit = max(1, _MAX_ASSISTANT_CONTEXT_CHARS // len(assistant_turns))
    return [
        {"role": "user", "text": user_turns[index]} if index in user_turns
        else {"role": "assistant", "text": assistant_turns[index][:limit]}
        for index in sorted(user_turns.keys() | assistant_turns.keys())
    ]


def conversation_extraction_contexts(
    repository, user_id: str, store_id: str, sources: list[EventMemory],
    selected_ids: tuple[str, ...] = (),
) -> dict[str, list[dict[str, str]]]:
    origin_ids = {}
    for source in sources:
        match = _PROJECTION_REF.fullmatch(source.raw_ref or "")
        if match:
            origin_ids[source.id] = _scoped_conversation_id(user_id, store_id, match[1])
    archive_ids = dict.fromkeys(selected_ids or tuple(origin_ids.values()))
    if not archive_ids:
        return {}
    source_texts = {source.id: source_archive_text(source) for source in sources}
    contexts = {}
    for archive_id in archive_ids:
        archive = repository.get_ai_conversation_archive(archive_id, user_id=user_id, store_id=store_id)
        if not archive:
            continue
        messages = [(item["role"], item["text"]) for item in archive["messages"]]
        chunks = list(_projection_chunks(messages).items())
        users = [index for index, (role, _) in enumerate(messages) if role == "user"]
        previous_user = dict(zip(users, [-1, *users]))
        next_user = dict(zip(users, [*users[1:], len(messages)]))
        for link in archive["source_links"]:
            source_id, ordinal = link["source_archive_id"], link["ordinal"]
            if source_id not in source_texts or source_id in contexts or not 1 <= ordinal <= len(chunks):
                continue
            if not selected_ids and origin_ids.get(source_id) != archive_id:
                continue
            text, parts = chunks[ordinal - 1]
            if text == source_texts[source_id]:
                context = _conversation_context(messages, parts, previous_user, next_user)
                if context:
                    contexts[source_id] = context
    return contexts


def _validate_conversation(conversation: NormalizedConversation) -> None:
    if conversation.provider not in _SUPPORTED_PROVIDERS:
        raise ValueError("对话来源不受支持")
    if not str(conversation.source_id or "").strip():
        raise ValueError("对话来源标识不能为空")
    if not conversation.messages:
        raise ValueError("对话中没有可保存的消息")
    for message in conversation.messages:
        if message.role not in _SUPPORTED_ROLES:
            raise ValueError("对话包含不受支持的消息角色")
        if not isinstance(message.text, str) or not message.text:
            raise ValueError("对话消息正文不能为空")


class ConversationArchiveWorkflow:
    """Persist complete conversations and map them to trusted user sources."""

    def __init__(
        self,
        repository: Any,
        source_archive_workflow: SourceArchiveWorkflow,
    ) -> None:
        self.repository = repository
        self.source_archive_workflow = source_archive_workflow

    def _scope(self, user_id: str, store_id: str) -> tuple[str, str]:
        user = str(user_id or "").strip()
        store = str(store_id or "").strip()
        if not user:
            raise ValueError("用户不能为空")
        if store != str(self.repository.store_version_id):
            raise DomainStateConflict("记忆库已切换，请刷新后重试")
        return user, store

    def commit(
        self,
        user_id: str,
        store_id: str,
        conversations: list[NormalizedConversation],
    ) -> list[dict[str, Any]]:
        user, store = self._scope(user_id, store_id)
        if not isinstance(conversations, list):
            raise ValueError("conversations必须是数组")
        self.source_archive_workflow.prepare(user)
        results: list[dict[str, Any]] = []
        for conversation in conversations:
            title = (
                str(getattr(conversation, "title", None) or "未命名 AI 对话").strip()
                or "未命名 AI 对话"
            )[:120]
            try:
                _validate_conversation(conversation)
                content_hash = _conversation_content_hash(conversation)
                conversation_id = _scoped_conversation_id(user, store, content_hash)
                now = utc_now()
                projection_chunks = _projection_chunks([(m.role, m.text) for m in conversation.messages])
                source_writes: list[dict[str, Any]] = []
                for index, text in enumerate(projection_chunks, start=1):
                    review_reasons = source_review_reasons(
                        text,
                        SensitivityLevel.NORMAL,
                    )
                    node = EventMemory(
                        user_id=user,
                        title=f"{title} · 用户表达 {index}",
                        summary=text,
                        fact=EventFact(what=text),
                        source=SourceType.MANUAL,
                        sensitivity=SensitivityLevel.NORMAL,
                        raw_ref=f"ai-conversation:{content_hash}#chunk-{index}",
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
                    source_writes.append(
                        {
                            "node": node,
                            "archive_identity": source_archive_identity_from_text(text),
                            "normalized_text": text,
                        }
                    )
                archive, links, duplicate = (
                    self.repository.save_ai_conversation_archive_with_sources(
                        archive={
                            "id": conversation_id,
                            "user_id": user,
                            "store_id": store,
                            "content_hash": content_hash,
                            "provider": conversation.provider,
                            "source_id": conversation.source_id,
                            "title": title,
                            "created_at": conversation.created_at,
                            "updated_at": conversation.updated_at,
                            "messages": [asdict(message) for message in conversation.messages],
                            "message_count": len(conversation.messages),
                            "user_message_count": sum(
                                message.role == "user"
                                for message in conversation.messages
                            ),
                            "imported_at": now.isoformat(),
                        },
                        sources=source_writes,
                    )
                )
                results.append(
                    {
                        "conversation_id": archive["id"],
                        "title": archive["title"],
                        "status": "duplicate" if duplicate else "imported",
                        "source_ids": [
                            str(link["source_archive_id"])
                            for link in links
                        ],
                    }
                )
            except Exception as exc:
                results.append(
                    {
                        "conversation_id": str(
                            getattr(conversation, "source_id", "") or ""
                        ),
                        "title": title,
                        "status": "failed",
                        "source_ids": [],
                        "error": {
                            "code": str(
                                getattr(exc, "error_code", "conversation_commit_failed")
                            ),
                            "message": str(exc),
                        },
                    }
                )
        return results

    def list(self, user_id: str, store_id: str) -> list[dict[str, Any]]:
        user, store = self._scope(user_id, store_id)
        self.source_archive_workflow.prepare(user)
        items = self.repository.list_ai_conversation_archives(
            user_id=user,
            store_id=store,
        )
        source_ids = list(
            dict.fromkeys(
                str(source_id)
                for item in items
                for source_id in item["source_ids"]
            )
        )
        source_records = self.repository.get_memories_by_ids(user, source_ids)
        event_sources = {
            source_id: source
            for source_id, source in source_records.items()
            if isinstance(source, EventMemory)
        }
        states = self.repository.source_archive_extraction_states(
            user,
            list(event_sources.values()),
            ensure_legacy=False,
        )
        results: list[dict[str, Any]] = []
        for raw_item in items:
            item = dict(raw_item)
            links = item.pop("source_links")
            item["projection_source_ids"] = [
                source_id
                for source_id in item["source_ids"]
                if (
                    isinstance(source := event_sources.get(source_id), EventMemory)
                    and str(source.raw_ref or "").startswith("ai-conversation:")
                )
            ]
            extractable, blocked_reason = self._extractable_sources(
                user,
                links,
                strict_manual_change=False,
                preloaded_sources=event_sources,
                preloaded_states=states,
            )
            results.append(
                {
                    "schema": AI_CONVERSATION_ARCHIVE_SCHEMA,
                    **item,
                    "extractable_source_count": len(extractable),
                    "blocked_reason": blocked_reason,
                }
            )
        return results

    def get(
        self,
        user_id: str,
        store_id: str,
        conversation_id: str,
    ) -> dict[str, Any] | None:
        user, store = self._scope(user_id, store_id)
        item = self.repository.get_ai_conversation_archive(
            str(conversation_id),
            user_id=user,
            store_id=store,
        )
        return None if item is None else {
            "schema": AI_CONVERSATION_ARCHIVE_SCHEMA,
            **item,
        }

    def source_ids_for_extraction(
        self,
        user_id: str,
        store_id: str,
        conversation_ids: list[str],
    ) -> list[str]:
        user, store = self._scope(user_id, store_id)
        self.source_archive_workflow.prepare(user)
        resolved: list[str] = []
        seen: set[str] = set()
        for conversation_id in conversation_ids:
            archive = self.repository.get_ai_conversation_archive(
                str(conversation_id),
                user_id=user,
                store_id=store,
            )
            if archive is None:
                raise DomainNotFoundError("AI 对话档案不存在")
            source_ids, _blocked_reason = self._extractable_sources(
                user,
                archive["source_links"],
                strict_manual_change=True,
            )
            for source_id in source_ids:
                if source_id not in seen:
                    seen.add(source_id)
                    resolved.append(source_id)
        return resolved

    def expected_source_revisions(
        self,
        user_id: str,
        store_id: str,
        conversation_ids: list[str],
        source_ids: list[str],
    ) -> dict[str, str]:
        """Return immutable import-link revisions for one checked selection."""

        user, store = self._scope(user_id, store_id)
        requested = [str(source_id) for source_id in source_ids]
        if any(not source_id for source_id in requested) or len(set(requested)) != len(
            requested
        ):
            raise ValueError("source_ids必须是互不重复的非空来源ID")
        linked: dict[str, str] = {}
        for conversation_id in conversation_ids:
            archive = self.repository.get_ai_conversation_archive(
                str(conversation_id),
                user_id=user,
                store_id=store,
            )
            if archive is None:
                raise DomainNotFoundError("AI 对话档案不存在")
            for link in archive["source_links"]:
                source_id = str(link["source_archive_id"])
                revision = str(link["source_revision"])
                previous = linked.get(source_id)
                if previous is not None and previous != revision:
                    raise DomainStateConflict("AI 对话的用户投影版本彼此冲突")
                linked[source_id] = revision
        if set(requested) - set(linked):
            raise DomainStateConflict("提取来源不属于所选 AI 对话")
        return {source_id: linked[source_id] for source_id in requested}

    def _extractable_sources(
        self,
        user_id: str,
        links: list[dict[str, Any]],
        *,
        strict_manual_change: bool,
        preloaded_sources: dict[str, EventMemory] | None = None,
        preloaded_states: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[list[str], str | None]:
        if not links:
            return [], "no_user_messages"
        sources: list[EventMemory] = []
        link_by_source: dict[str, dict[str, Any]] = {}
        blockers: list[str] = []
        for link in links:
            source_id = str(link["source_archive_id"])
            if source_id in link_by_source:
                continue
            source = (
                preloaded_sources.get(source_id)
                if preloaded_sources is not None
                else self.repository.get_memory(source_id)
            )
            if not isinstance(source, EventMemory) or source.user_id != user_id:
                blockers.append("source_missing")
                continue
            link_by_source[source_id] = link
            sources.append(source)
        states = (
            preloaded_states
            if preloaded_states is not None
            else self.repository.source_archive_extraction_states(
                user_id,
                sources,
                ensure_legacy=False,
            )
        )
        extractable: list[str] = []
        for source in sources:
            state = str(states.get(source.id, {}).get("status") or "unavailable")
            # A completed head is authoritative even if ordinary extraction
            # bookkeeping changed after the import link was recorded.
            if state == "extracted":
                blockers.append("already_extracted")
                continue
            if state == "pending_reextract":
                blockers.append("pending_reextract")
                continue
            if state != "unextracted":
                blockers.append("unavailable")
                continue
            link = link_by_source[source.id]
            if source_revision(source) != str(link["source_revision"]):
                if strict_manual_change:
                    raise DomainStateConflict(
                        "AI 对话的用户投影已被人工修改，请在原始档案中单独处理"
                    )
                blockers.append("source_modified")
                continue
            if not is_reviewed_source_archive(source):
                if strict_manual_change:
                    raise DomainStateConflict("AI 对话的用户投影需要先校对")
                blockers.append("needs_review")
                continue
            extractable.append(source.id)
        if extractable:
            return extractable, None
        priority = (
            "source_missing",
            "source_modified",
            "needs_review",
            "pending_reextract",
            "already_extracted",
            "no_user_messages",
        )
        return [], next((item for item in priority if item in blockers), "unavailable")


def bind_conversation_archive_workflow(application: Any) -> ConversationArchiveWorkflow:
    return ConversationArchiveWorkflow(
        application.repository,
        application.source_archive_workflow,
    )
