"""Browser-only, bounded upload previews; parsed roles never round-trip as authority."""
from __future__ import annotations

import base64
import binascii
import json
import secrets
import threading
import time
from dataclasses import asdict
from urllib.parse import parse_qs, urlsplit

PREFIX = '/__dsh/conversation-import'
MAX_BODY_BYTES = 45 * 1024 * 1024


class PreviewCache:
    def __init__(self, *, clock=time.monotonic, ttl=900, limit=64 * 1024 * 1024):
        self.clock, self.ttl, self.limit = clock, ttl, limit
        self.entries = {}
        self.lock = threading.Lock()

    def put(self, scope, conversations):
        size = len(json.dumps([asdict(c) for c in conversations], ensure_ascii=False).encode('utf-8'))
        with self.lock:
            self.entries = {k: v for k, v in self.entries.items() if v[0] > self.clock()}
            if sum(v[3] for v in self.entries.values()) + size > self.limit:
                raise ValueError('预览容量已满，请先导入当前文件，或稍后重新选择')
            token = secrets.token_urlsafe(24)
            self.entries[token] = (self.clock() + self.ttl, scope, conversations, size)
        return token

    def get(self, token, scope):
        with self.lock:
            value = self.entries.get(token)
            if not value or value[0] <= self.clock() or value[1] != scope:
                raise ValueError('预览已过期或不属于当前记忆库，请重新选择文件')
            return value[2]


def selected_indices(value, length):
    if not isinstance(value, list) or not value or len(value) > 1000:
        raise ValueError('请选择 1 至 1000 条对话')
    if any(type(i) is not int or i < 0 or i >= length for i in value) or len(set(value)) != len(value):
        raise ValueError('所选对话无效，请重新预览')
    return value


def dispatch(handler, user_id, cache, *, post):
    parsed = urlsplit(handler.path)
    if not parsed.path.startswith(PREFIX + '/'):
        return False
    from src.conversation_import import parse_conversation_file, MAX_INPUT_BYTES
    from src.conversation_archive import bind_conversation_archive_workflow
    from src.domain_commands import DomainCommandError
    try:
        if post:
            length = int(handler.headers.get('Content-Length', '0'))
            if length <= 0 or length > MAX_BODY_BYTES:
                raise ValueError('上传请求过大或为空')
            body = json.loads(handler.rfile.read(length).decode('utf-8'))
            if not isinstance(body, dict):
                raise ValueError('请求格式无效')
        else:
            body = {}
        query = parse_qs(parsed.query)
        store_id = body.get('store_id') or query.get('store_id', [None])[0]
        if not isinstance(store_id, str) or not store_id:
            raise ValueError('请选择记忆库')
        resolved = handler._resolve_request(user_id, store_id)
        if resolved is None:
            return True
        scope = (user_id, resolved.scope.store_id)
        workflow = bind_conversation_archive_workflow(resolved.application)
        action = parsed.path.removeprefix(PREFIX + '/')
        if action == 'preview' and post:
            filename, encoded = body.get('filename'), body.get('data_base64')
            if not isinstance(filename, str) or not 0 < len(filename) <= 255 or not isinstance(encoded, str):
                raise ValueError('文件名或内容无效')
            data = base64.b64decode(encoded, validate=True)
            if len(data) > MAX_INPUT_BYTES:
                raise ValueError('单个文件不能超过 32 MiB')
            batch = parse_conversation_file(filename, data)
            if len(batch.conversations) > 1000:
                raise ValueError('单次最多预览 1000 条对话，请拆分导出文件')
            token = cache.put(scope, batch.conversations) if batch.conversations else None
            result = {'token': token, 'issues': [asdict(i) for i in batch.issues],
                      'conversations': [{'index': i, 'title': c.title, 'provider': c.provider,
                          'created_at': c.created_at, 'message_count': len(c.messages),
                          'user_message_count': sum(m.role == 'user' for m in c.messages)}
                          for i, c in enumerate(batch.conversations)]}
        elif action == 'preview-detail' and post:
            items = cache.get(body.get('token'), scope)
            index = selected_indices([body.get('index')], len(items))[0]
            result = asdict(items[index])
        elif action == 'commit' and post:
            items = cache.get(body.get('token'), scope)
            indices = selected_indices(body.get('selected_indices'), len(items))
            result = {'results': workflow.commit(*scope, [items[i] for i in indices])}
        elif action == 'list' and not post:
            result = {'conversations': workflow.list(*scope)}
        elif action == 'detail' and not post:
            result = workflow.get(*scope, query.get('id', [''])[0])
            if result is None:
                handler._json(404, {'error': '对话不存在'}); return True
        elif action == 'extract' and post:
            ids = body.get('conversation_ids')
            if (not isinstance(ids, list) or not 1 <= len(ids) <= 20
                    or any(not isinstance(i, str) or not i for i in ids)):
                raise ValueError('请选择 1 至 20 条对话')
            source_ids = workflow.source_ids_for_extraction(*scope, ids)
            if not source_ids:
                raise ValueError('所选对话没有尚未提取的用户消息')
            # Existing operation limits must never silently truncate a selection.
            from src.extraction_workflow import MAX_SELECTED_EXTRACTION_SOURCES
            if len(source_ids) > MAX_SELECTED_EXTRACTION_SOURCES:
                raise ValueError('所选内容过长，请减少本次选择的对话数量')
            result = resolved.application.extraction_workflow.start_chunk_extraction(
                {'user_id': user_id, 'event_ids': source_ids, 'mode': 'initial',
                 'expected_source_revisions': workflow.expected_source_revisions(*scope, ids, source_ids)},
                conversation_ids=tuple(ids))
        else:
            handler._json(405, {'error': '不支持的操作'}); return True
        handler._json(200, result)
    except DomainCommandError as error:
        handler._json(handler._domain_command_error_status(error), {'error': str(error)})
    except (ValueError, TypeError, UnicodeError, binascii.Error) as error:
        handler._json(400, {'error': str(error)})
    except Exception:
        handler._json(503, {'error': '导入服务暂时不可用，请保留文件后重试'})
    return True
