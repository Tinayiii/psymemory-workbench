"""Pure parsers for exported AI conversations.

The module deliberately has no persistence, UI, or model dependencies.  It
normalizes only source facts that are explicit in the export and reports
anything ambiguous instead of assigning it to the user.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Literal


MAX_INPUT_BYTES = 32 * 1024 * 1024
MAX_JSON_BYTES = 40 * 1024 * 1024
MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
MAX_ZIP_ENTRIES = 2_000
MAX_ZIP_COMPRESSION_RATIO = 200

Provider = Literal["chatgpt", "claude", "generic"]
MessageRole = Literal["user", "assistant", "system", "tool"]


@dataclass(frozen=True, slots=True)
class NormalizedMessage:
    role: MessageRole
    text: str
    created_at: str | None = None
    updated_at: str | None = None


@dataclass(frozen=True, slots=True)
class NormalizedConversation:
    title: str | None
    provider: Provider
    source_id: str
    created_at: str | None
    updated_at: str | None
    messages: tuple[NormalizedMessage, ...]


@dataclass(frozen=True, slots=True)
class ParseIssue:
    source: str
    code: str
    message: str
    conversation_source_id: str | None = None
    conversation_index: int | None = None


@dataclass(frozen=True, slots=True)
class ParseBatch:
    conversations: tuple[NormalizedConversation, ...] = ()
    issues: tuple[ParseIssue, ...] = ()


class _ConversationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


_ROLE_MARKER = re.compile(
    r"^(?:#{1,6}[ \t]+(User|Assistant|用户|助手):?[ \t]*|(User|Assistant|用户|助手):[ \t]*)$",
    re.IGNORECASE,
)
_UNSUPPORTED_ROLE_NAME = (
    r"(?:System|Tool|Human|Developer|AI|Model|Bot|Agent|ChatGPT|Claude|Gemini|"
    r"DeepSeek|系统|工具|人类|开发者|模型|机器人)"
)
_UNSUPPORTED_ROLE_MARKER = re.compile(
    rf"^(?:#{{1,6}}[ \t]+{_UNSUPPORTED_ROLE_NAME}:?[ \t]*|"
    rf"{_UNSUPPORTED_ROLE_NAME}:[ \t]*)$",
    re.IGNORECASE,
)
_FENCE_START = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$")
_CHATGPT_ROLES: dict[str, MessageRole] = {
    "user": "user",
    "assistant": "assistant",
    "system": "system",
    "tool": "tool",
}
_CLAUDE_ROLES: dict[str, MessageRole] = {
    "human": "user",
    "assistant": "assistant",
}


def parse_conversation_file(filename: str, data: bytes) -> ParseBatch:
    """Parse one supported export without reading any external resource."""

    source = str(filename or "")
    if not isinstance(data, bytes):
        return _batch_issue(source, "invalid_input", "输入内容必须是 bytes。")
    if len(data) > MAX_INPUT_BYTES:
        return _batch_issue(source, "input_too_large", "输入文件超过 32 MiB 限制。")

    suffix = Path(source).suffix.lower()
    if suffix == ".zip" or data.startswith(b"PK\x03\x04"):
        return _parse_zip(source, data)
    if suffix == ".json":
        return _parse_json_bytes(source, data)
    if suffix in {".md", ".txt"}:
        return _parse_marked_text(source, data)
    return _batch_issue(source, "unsupported_file_type", "仅支持 .json、.md、.txt 或 .zip。")


def _parse_zip(source: str, data: bytes) -> ParseBatch:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (OSError, zipfile.BadZipFile):
        return _batch_issue(source, "invalid_zip", "ZIP 文件无效或已损坏。")

    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            return _batch_issue(source, "zip_too_many_entries", "ZIP 条目数超过 2000。")

        total_size = sum(max(0, info.file_size) for info in infos)
        if total_size > MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES:
            return _batch_issue(source, "zip_total_size_exceeded", "ZIP 声明的总解压大小超过 256 MiB。")

        candidates: list[zipfile.ZipInfo] = []
        for info in infos:
            unsafe_code = _unsafe_zip_entry_code(info)
            if unsafe_code is not None:
                messages = {
                    "unsafe_zip_path": "ZIP 包含不安全路径。",
                    "encrypted_zip_entry": "ZIP 包含加密条目。",
                    "zip_symlink_entry": "ZIP 包含符号链接条目。",
                    "nested_zip_not_allowed": "ZIP 包含不允许的嵌套 ZIP。",
                    "zip_compression_ratio_exceeded": "ZIP 条目压缩比超过 200:1。",
                }
                return _batch_issue(source, unsafe_code, messages[unsafe_code])
            if not info.is_dir() and PurePosixPath(info.filename.replace("\\", "/")).name.lower() == "conversations.json":
                candidates.append(info)

        if not candidates:
            return _batch_issue(source, "missing_conversations_json", "ZIP 中未找到 conversations.json。")
        if len(candidates) > 1:
            return _batch_issue(source, "ambiguous_conversations_json", "ZIP 中存在多个 conversations.json，无法确定来源。")

        selected = candidates[0]
        if selected.file_size > MAX_JSON_BYTES:
            return _batch_issue(source, "json_too_large", "conversations.json 解压后超过 40 MiB。")
        member_source = f"{source}!/{selected.filename}"
        try:
            with archive.open(selected, "r") as stream:
                payload = _read_limited(stream, MAX_JSON_BYTES)
        except (OSError, RuntimeError, zipfile.BadZipFile):
            return _batch_issue(member_source, "invalid_zip", "无法读取 ZIP 中的 conversations.json。")
        if payload is None:
            return _batch_issue(member_source, "json_too_large", "conversations.json 解压后超过 40 MiB。")
        return _parse_json_bytes(member_source, payload)


def _unsafe_zip_entry_code(info: zipfile.ZipInfo) -> str | None:
    raw_name = info.filename
    normalized = raw_name.replace("\\", "/")
    path = PurePosixPath(normalized)
    if (
        not normalized
        or normalized.startswith("/")
        or re.match(r"^[A-Za-z]:", normalized)
        or path.is_absolute()
        or ".." in path.parts
    ):
        return "unsafe_zip_path"
    if info.flag_bits & 0x1:
        return "encrypted_zip_entry"
    mode = (info.external_attr >> 16) & 0o170000
    if mode == stat.S_IFLNK:
        return "zip_symlink_entry"
    if not info.is_dir() and path.suffix.lower() == ".zip":
        return "nested_zip_not_allowed"
    if not info.is_dir() and info.file_size:
        if info.compress_size <= 0 or info.file_size / info.compress_size > MAX_ZIP_COMPRESSION_RATIO:
            return "zip_compression_ratio_exceeded"
    return None


def _read_limited(stream: Any, limit: int) -> bytes | None:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = stream.read(min(1024 * 1024, limit + 1 - total))
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)


def _parse_json_bytes(source: str, data: bytes) -> ParseBatch:
    text = _decode_utf8(source, data)
    if isinstance(text, ParseBatch):
        return text
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return _batch_issue(source, "invalid_json", "JSON 无法解析。")
    if not isinstance(payload, list):
        return _batch_issue(source, "invalid_json_root", "官方对话 JSON 顶层必须是数组。")
    if not payload:
        return _batch_issue(source, "empty_export", "对话 JSON 中没有会话。")

    conversations: list[NormalizedConversation] = []
    issues: list[ParseIssue] = []
    for index, raw_conversation in enumerate(payload):
        source_id = _conversation_source_id(raw_conversation)
        try:
            if not isinstance(raw_conversation, dict):
                raise _ConversationError("unknown_conversation_format", "会话不是 JSON 对象。")
            is_chatgpt = "mapping" in raw_conversation or "current_node" in raw_conversation
            is_claude = "chat_messages" in raw_conversation
            if is_chatgpt and is_claude:
                raise _ConversationError("ambiguous_conversation_format", "会话同时匹配 ChatGPT 与 Claude 结构。")
            if is_chatgpt:
                conversation, item_issues = _parse_chatgpt_conversation(raw_conversation, source, index, source_id)
            elif is_claude:
                conversation, item_issues = _parse_claude_conversation(raw_conversation, source, index, source_id)
            else:
                raise _ConversationError("unknown_conversation_format", "无法识别会话格式。")
            conversations.append(conversation)
            issues.extend(item_issues)
        except _ConversationError as exc:
            issues.append(
                ParseIssue(
                    source=source,
                    code=exc.code,
                    message=exc.message,
                    conversation_source_id=source_id,
                    conversation_index=index,
                )
            )
    return ParseBatch(tuple(conversations), tuple(issues))


def _parse_chatgpt_conversation(
    raw: dict[str, Any],
    source: str,
    index: int,
    source_id: str,
) -> tuple[NormalizedConversation, list[ParseIssue]]:
    mapping = raw.get("mapping")
    current_node = raw.get("current_node")
    if not isinstance(mapping, dict) or not isinstance(current_node, str) or current_node not in mapping:
        raise _ConversationError("invalid_chatgpt_branch", "ChatGPT 会话缺少可验证的 current_node active branch。")

    branch: list[dict[str, Any]] = []
    visited: set[str] = set()
    node_id: str | None = current_node
    while node_id is not None:
        if node_id in visited:
            raise _ConversationError("invalid_chatgpt_branch", "ChatGPT active branch 存在循环。")
        visited.add(node_id)
        node = mapping.get(node_id)
        if not isinstance(node, dict):
            raise _ConversationError("invalid_chatgpt_branch", "ChatGPT active branch 引用了缺失节点。")
        branch.append(node)
        parent = node.get("parent")
        if parent is not None and not isinstance(parent, str):
            raise _ConversationError("invalid_chatgpt_branch", "ChatGPT active branch 的 parent 无效。")
        node_id = parent
    branch.reverse()

    issues: list[ParseIssue] = []
    messages: list[NormalizedMessage] = []
    for node in branch:
        message = node.get("message")
        if message is None:
            continue
        if not isinstance(message, dict):
            issues.append(_item_issue(source, index, source_id, "invalid_message", "ChatGPT 消息不是对象，已跳过。"))
            continue
        author = message.get("author")
        raw_role = author.get("role") if isinstance(author, dict) else None
        role = _CHATGPT_ROLES.get(raw_role) if isinstance(raw_role, str) else None
        if role is None:
            issues.append(_item_issue(source, index, source_id, "unsupported_role", "ChatGPT 消息角色不受支持，已跳过。"))
            continue
        content = message.get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list):
            issues.append(_item_issue(source, index, source_id, "missing_text_content", "ChatGPT 消息没有可验证的文本 parts，已跳过。"))
            continue
        text_parts = [part for part in parts if isinstance(part, str)]
        if len(text_parts) != len(parts):
            issues.append(_item_issue(source, index, source_id, "unsupported_content_part", "ChatGPT 消息含非文本 part，未纳入正文。"))
        text = "".join(text_parts)
        if not text:
            continue
        messages.append(
            NormalizedMessage(
                role=role,
                text=text,
                created_at=_timestamp_or_issue(message.get("create_time"), source, index, source_id, issues),
                updated_at=_timestamp_or_issue(message.get("update_time"), source, index, source_id, issues),
            )
        )
    if not messages:
        raise _ConversationError("empty_conversation", "ChatGPT active branch 中没有可导入的文本消息。")

    return (
        NormalizedConversation(
            title=raw.get("title") if isinstance(raw.get("title"), str) else None,
            provider="chatgpt",
            source_id=source_id,
            created_at=_timestamp_or_issue(raw.get("create_time"), source, index, source_id, issues),
            updated_at=_timestamp_or_issue(raw.get("update_time"), source, index, source_id, issues),
            messages=tuple(messages),
        ),
        issues,
    )


def _parse_claude_conversation(
    raw: dict[str, Any],
    source: str,
    index: int,
    source_id: str,
) -> tuple[NormalizedConversation, list[ParseIssue]]:
    chat_messages = raw.get("chat_messages")
    if not isinstance(chat_messages, list):
        raise _ConversationError("invalid_claude_messages", "Claude 会话缺少 chat_messages 数组。")

    issues: list[ParseIssue] = []
    messages: list[NormalizedMessage] = []
    for message in chat_messages:
        if not isinstance(message, dict):
            issues.append(_item_issue(source, index, source_id, "invalid_message", "Claude 消息不是对象，已跳过。"))
            continue
        sender = message.get("sender")
        role = _CLAUDE_ROLES.get(sender) if isinstance(sender, str) else None
        if role is None:
            issues.append(_item_issue(source, index, source_id, "unsupported_role", "Claude 消息角色不受支持，已跳过。"))
            continue
        content = message.get("content")
        if not isinstance(content, list):
            issues.append(_item_issue(source, index, source_id, "missing_visible_content", "Claude 消息没有 visible content 数组，已跳过。"))
            continue
        visible_parts = [
            block.get("text")
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        ]
        text = "".join(visible_parts)
        if not text:
            continue
        messages.append(
            NormalizedMessage(
                role=role,
                text=text,
                created_at=_timestamp_or_issue(message.get("created_at"), source, index, source_id, issues),
                updated_at=_timestamp_or_issue(message.get("updated_at"), source, index, source_id, issues),
            )
        )
    if not messages:
        raise _ConversationError("empty_conversation", "Claude 会话中没有 visible text 消息。")

    title = raw.get("name") if isinstance(raw.get("name"), str) else raw.get("title")
    return (
        NormalizedConversation(
            title=title if isinstance(title, str) else None,
            provider="claude",
            source_id=source_id,
            created_at=_timestamp_or_issue(raw.get("created_at"), source, index, source_id, issues),
            updated_at=_timestamp_or_issue(raw.get("updated_at"), source, index, source_id, issues),
            messages=tuple(messages),
        ),
        issues,
    )


def _parse_marked_text(source: str, data: bytes) -> ParseBatch:
    decoded = _decode_utf8(source, data)
    if isinstance(decoded, ParseBatch):
        return decoded

    messages: list[NormalizedMessage] = []
    current_role: MessageRole | None = None
    body: list[str] = []
    preamble: list[str] = []
    fence_char: str | None = None
    fence_length = 0

    def finish_message() -> ParseIssue | None:
        nonlocal body
        if current_role is None:
            return None
        text = "".join(body)
        body = []
        if not text.strip():
            return ParseIssue(source, "empty_message", "角色标记后没有消息正文。")
        messages.append(NormalizedMessage(role=current_role, text=text))
        return None

    for raw_line in decoded.splitlines(keepends=True):
        line = raw_line.rstrip("\r\n")
        if fence_char is not None:
            body_target = body if current_role is not None else preamble
            body_target.append(raw_line)
            stripped = line.strip()
            closing_fence = rf"{re.escape(fence_char)}{{{fence_length},}}[ \t]*"
            if re.fullmatch(closing_fence, stripped):
                fence_char = None
                fence_length = 0
            continue

        fence_match = _FENCE_START.match(line)
        if fence_match:
            marker = fence_match.group(1)
            fence_char = marker[0]
            fence_length = len(marker)
            (body if current_role is not None else preamble).append(raw_line)
            continue

        marker = _ROLE_MARKER.fullmatch(line)
        if marker:
            if current_role is None and "".join(preamble).strip():
                return _batch_issue(source, "unmarked_text", "首个角色标记前存在未归属正文。")
            issue = finish_message()
            if issue is not None:
                return ParseBatch(issues=(issue,))
            token = (marker.group(1) or marker.group(2)).lower()
            current_role = "user" if token in {"user", "用户"} else "assistant"
            continue

        unsupported_marker = _UNSUPPORTED_ROLE_MARKER.fullmatch(line)
        if unsupported_marker:
            return _batch_issue(source, "unknown_role_marker", "发现不受支持的角色标记，未猜测其角色。")
        (body if current_role is not None else preamble).append(raw_line)

    if fence_char is not None:
        return _batch_issue(source, "unclosed_code_fence", "Markdown 代码块未闭合，无法可靠识别角色。")
    if current_role is None:
        return _batch_issue(source, "missing_role_markers", "文本中没有严格角色标记。")
    issue = finish_message()
    if issue is not None:
        return ParseBatch(issues=(issue,))
    if not messages:
        return _batch_issue(source, "empty_export", "文本中没有可导入消息。")

    source_id = "sha256:" + hashlib.sha256(data).hexdigest()
    title = Path(source).stem or None
    return ParseBatch(
        conversations=(
            NormalizedConversation(
                title=title,
                provider="generic",
                source_id=source_id,
                created_at=None,
                updated_at=None,
                messages=tuple(messages),
            ),
        )
    )


def _decode_utf8(source: str, data: bytes) -> str | ParseBatch:
    try:
        return data.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError:
        return _batch_issue(source, "invalid_utf8", "文件不是有效 UTF-8。")


def _timestamp_or_issue(
    value: Any,
    source: str,
    index: int,
    source_id: str,
    issues: list[ParseIssue],
) -> str | None:
    if value is None:
        return None
    try:
        if isinstance(value, bool):
            raise ValueError
        if isinstance(value, (int, float)):
            parsed = datetime.fromtimestamp(value, tz=timezone.utc)
        elif isinstance(value, str):
            candidate = value.strip()
            if candidate.endswith("Z"):
                candidate = candidate[:-1] + "+00:00"
            parsed = datetime.fromisoformat(candidate)
            if parsed.tzinfo is None:
                raise ValueError
            parsed = parsed.astimezone(timezone.utc)
        else:
            raise ValueError
    except (OverflowError, OSError, ValueError):
        issues.append(_item_issue(source, index, source_id, "invalid_timestamp", "时间戳无效，已保留为空。"))
        return None
    return parsed.isoformat().replace("+00:00", "Z")


def _conversation_source_id(raw: Any) -> str:
    if isinstance(raw, dict):
        for key in ("conversation_id", "uuid", "id"):
            value = raw.get(key)
            if isinstance(value, str) and value:
                return value
    canonical = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _item_issue(source: str, index: int, source_id: str, code: str, message: str) -> ParseIssue:
    return ParseIssue(
        source=source,
        code=code,
        message=message,
        conversation_source_id=source_id,
        conversation_index=index,
    )


def _batch_issue(source: str, code: str, message: str) -> ParseBatch:
    return ParseBatch(issues=(ParseIssue(source=source, code=code, message=message),))
