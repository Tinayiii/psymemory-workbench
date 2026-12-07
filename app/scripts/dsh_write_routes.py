"""Small DSH-only HTTP adapter; the domain workflow owns all persistence."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from urllib.parse import parse_qs, unquote, urlsplit

from src.application_contracts import ApiValidationError
from src.domain_commands import DomainCommandError
from src.dsh_write_workflow import bind_dsh_write_workflow
from src.models import DialogueInsight, PersonMemory
from src.enums import EdgeType, MemoryType
from src.memory_port.storage import PortDenied, port_error_http_status, port_error_message
from src.privacy import redact_fields_text


SETTINGS_PATH = '/__dsh/organization-settings'
HISTORY_PATH = '/__dsh/write-history'
HOST_PATHS = ('/__dsh/organize-config', '/__dsh/conversation-captures', '/__dsh/recall', '/__dsh/authorization',
              '/__dsh/write-tasks/', '/__dsh/review-candidates/', '/__dsh/source-actions/',
              '/__dsh/pending-reviews', '/__dsh/batch-reviews', '/__dsh/item-review',
              '/__dsh/manual-memory', '/__dsh/person-card', '/__dsh/people-cards',
              '/__dsh/person-identity-review', '/__dsh/person-name-policy')


def _redact_host_result(value, names):
    if isinstance(value, str):
        return redact_fields_text(value, names)
    if isinstance(value, list):
        return [_redact_host_result(item, names) for item in value]
    if isinstance(value, dict):
        return {key: _redact_host_result(item, names) for key, item in value.items()}
    return value


def _hide_raw_source_result(result):
    """A raw archive may name someone who has no PersonMemory yet."""
    if not isinstance(result, dict):
        return result
    return {**result, 'content': '[原文已隐藏：严禁人物姓名外发]',
            'title': '[原文已隐藏：严禁人物姓名外发]'}


def _item_review_result(result, identity, action):
    receipt = result['receipt']
    return {
        'id': identity,
        'action': action,
        **{key: result[key] for key in ('outcome', 'verification_status', 'review_status') if key in result},
        'receipt': {key: receipt[key] for key in ('command_id', 'status', 'entity_revision', 'store_id')},
    }


def host_route(path: str) -> bool:
    return any(path.startswith(item) if item.endswith('/') else path == item
               for item in HOST_PATHS)


def timestamp(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat()
    parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('会话时间必须包含时区')
    return parsed.astimezone(timezone.utc).isoformat()


def capture_payload(data, user_id, store_id):
    mode = data.get('mode')
    if mode not in {'auto', 'manual', 'explicit_save', 'save_and_extract'}:
        raise ValueError('无效的整理方式')
    session = data.get('session')
    segments = data.get('source_segments')
    through = data.get('through_seq')
    if (not isinstance(session, dict) or not isinstance(session.get('id'), str)
            or not session['id'].strip() or not isinstance(segments, list)
            or not segments or len(segments) > 1000
            or not isinstance(through, int) or isinstance(through, bool) or through < 0):
        raise ValueError('缺少真实会话或用户消息')
    identities, texts = [], []
    for segment in segments:
        if not isinstance(segment, dict):
            raise ValueError('消息格式无效')
        seq, block, text = segment.get('event_seq'), segment.get('block_index'), segment.get('text')
        if (not isinstance(seq, int) or isinstance(seq, bool) or seq < 0 or seq > through
                or not isinstance(block, int) or isinstance(block, bool) or block < 0
                or not isinstance(text, str) or not text.strip()):
            raise ValueError('用户消息范围或正文无效')
        identity = (seq, block)
        if identities and identity <= identities[-1]:
            raise ValueError('用户消息必须按来源顺序排列且不可重复')
        identities.append(identity)
        texts.append(text)
    source_key = hashlib.sha256(json.dumps([session['id'], identities], ensure_ascii=False).encode()).hexdigest()
    occurred_at = data.get('occurred_at')
    if occurred_at is not None:
        if not isinstance(occurred_at, str) or not occurred_at.strip():
            raise ValueError('事件发生时间无效')
        if len(occurred_at) == 10:
            # A date-only user statement refers to a calendar day, not an instant.
            datetime.fromisoformat(occurred_at)
            occurred_at = occurred_at + 'T12:00:00+00:00'
        occurred_at = timestamp(occurred_at)
        if len({seq for seq, _ in identities}) != 1:
            raise ValueError('一个事件时间只能绑定一条用户消息')
    elif data.get('source_written_at') is not None:
        occurred_at = timestamp(data['source_written_at'])
    return {
        'user_id': user_id, 'store_id': store_id, 'host_scope_id': 'dsh-desktop',
        'trigger': 'auto_organize' if mode == 'auto' else 'explicit_save',
        'extract': mode != 'explicit_save',
        'idempotency_key': f'dsh:{mode}:{data.get("generation", 0)}:{source_key}',
        'settings_generation': data.get('generation', 0),
        'conversation_id': session['id'], 'conversation_created_at': timestamp(session.get('created_at')),
        'user_message_id': source_key, 'through_seq': through,
        'user_text': '\n\n'.join(texts),
        **({'occurred_at': occurred_at} if occurred_at else {}),
    }


def task_candidates(app, user_id, task):
    """Expose only this write's review targets, never an unrelated pending queue."""
    event_ids = {edge.source_id for edge in app.repository.list_edges(
        user_id, target_id=task['source_archive_id'], edge_type=EdgeType.DERIVED_FROM)}
    return [{'candidate_id': item.id, 'expected_updated_at': item.updated_at.isoformat(),
             'proposal': item.content, 'payload_kind': item.payload_kind}
            for item in app.repository.list_memories(user_id)
            if isinstance(item, DialogueInsight) and item.payload_kind == 'meaning'
            and item.status == 'pending' and set(item.source_event_ids) & event_ids]


def read_connection(manager, scope, requested_id=None):
    """Resolve one active DSH connection and its current disclosure policy."""
    context = manager.context('dsh-native-recall')
    snapshot = manager.snapshot(context, scope)
    connections = [item for item in snapshot['connections'] if item['status'] == 'active']
    selected = (next((item for item in connections if item['id'] == requested_id), None)
                if requested_id else (connections[0] if len(connections) == 1 else None))
    if selected is None:
        return context, None, None, {
            'status': 'connection_required',
            'message': '请在 PsyMemory 设置中建立读取连接。多个连接时，请明确选择一个连接。',
            'connections': [{'id': item['id'], 'name': item['name'], 'grants': item['grants']}
                            for item in connections],
        }
    if not any(value is True or value in {'summary', 'with_related_events'}
               for value in selected['grants'].values()):
        return context, selected, None, {
            'status': 'authorization_required',
            'message': '当前连接尚未授权读取记忆。请在 PsyMemory 工作台的设置 → 记忆读取权限中勾选类型并保存。',
            'connection_id': selected['id'], 'grants': selected['grants'],
        }
    authorized = manager.authorization.authorize(manager.authorization.connection_context(selected['id']))
    return context, selected, authorized, None


def dispatch(handler, user_id: str, *, post: bool) -> bool:
    parsed = urlsplit(handler.path)
    history_route = parsed.path == HISTORY_PATH or parsed.path.startswith(HISTORY_PATH + '/')
    browser_extraction_route = ((parsed.path == '/__dsh/extraction-overview' or parsed.path.startswith('/__dsh/extraction-overview/'))
                                or parsed.path == '/__dsh/extraction-batches'
                                or parsed.path.startswith('/__dsh/extraction-batches/'))
    if (parsed.path != SETTINGS_PATH and not host_route(parsed.path) and not history_route
            and not parsed.path.startswith('/__dsh/sources/') and not browser_extraction_route):
        return False
    try:
        data = handler._read_json() if post else {}
        store_id = data.get('store_id') or parse_qs(parsed.query).get('store_id', [None])[0]
        if (parsed.path in {SETTINGS_PATH, '/__dsh/pending-reviews', '/__dsh/batch-reviews', '/__dsh/item-review', '/__dsh/manual-memory', '/__dsh/person-card', '/__dsh/people-cards', '/__dsh/person-identity-review'}
                or parsed.path.startswith('/__dsh/extraction-batches')
                or (parsed.path == '/__dsh/extraction-overview' or parsed.path.startswith('/__dsh/extraction-overview/'))
                or history_route or parsed.path.startswith("/__dsh/sources/")
                or (post and parsed.path.startswith("/__dsh/write-tasks/"))) and not store_id:
            raise ValueError('请指定当前记忆库')
        resolved = handler._resolve_request(user_id, store_id)
        if resolved is None:
            return True
        store_id = resolved.scope.store_id
        workflow = bind_dsh_write_workflow(resolved.application)
        scope = {'user_id': user_id, 'store_id': store_id}
        if parsed.path == '/__dsh/pending-reviews' and not post:
            from src.dsh_review import DshReviewService
            query = parse_qs(parsed.query)
            manager = handler.server.port_management
            _, selected, authorization, issue = read_connection(
                manager, resolved.scope, query.get('connection_id', [None])[0])
            result = issue if issue else {
                **DshReviewService(resolved.application, user_id, store_id).pending(
                    limit=int(query.get('limit', [30])[0]), cursor=query.get('cursor', [None])[0],
                    scope=query.get('scope', ['pending'])[0], authorization=authorization),
                'connection_id': selected['id'],
            }
        elif parsed.path == '/__dsh/people-cards' and not post:
            from src.person_card import person_card_snapshot
            query = parse_qs(parsed.query)
            _, selected, authorization, issue = read_connection(
                handler.server.port_management, resolved.scope,
                query.get('connection_id', [None])[0])
            if issue:
                result = issue
            elif not authorization['grants'].get('people'):
                result = {'status': 'authorization_required',
                          'message': '当前连接尚未授权读取人物。'}
            else:
                limit = int(query.get('limit', [30])[0])
                offset = int(query.get('offset', [0])[0])
                if not 1 <= limit <= 30 or offset < 0:
                    raise ValueError('分页范围无效')
                strict = resolved.application.repository.privacy_settings(user_id).forbid_person_name_outbound
                people = [person for person in resolved.application.repository.list_memories(user_id, MemoryType.PERSON)
                          if isinstance(person, PersonMemory) and person.status == 'active'
                          and person.verification_status in {'user_confirmed', 'user_corrected'}
                          and person.sensitivity != 'trauma'
                          and (person.sensitivity != 'sensitive' or authorization['sensitive'])]
                people.sort(key=lambda person: (person.canonical_name or '', person.id))
                items = []
                for person in people[offset:offset + limit]:
                    card = person_card_snapshot(person)
                    card['role_tags'] = [role for role in card['role_tags'] if role.get('source') == 'explicit_user']
                    if strict:
                        card = {'canonical_name': '[人物]', 'aliases': []}
                    else:
                        card['emotional_tones'] = [item.value for item in person.emotional_tone_items if item.ai_eligible]
                        card['influence_domains'] = [item.value for item in person.influence_domain_items if item.ai_eligible]
                        card['profile_effects'] = [item.model_dump(mode='json') for item in person.profile_effect_items if item.ai_eligible]
                    items.append({'id': person.id, 'card_revision': person.card_revision,
                                  'card_saved_at': person.card_saved_at.isoformat() if person.card_saved_at else None,
                                  'card': card})
                result = {'status': 'ok', 'items': items,
                          'next_offset': offset + len(items) if offset + len(items) < len(people) else None,
                          'connection_id': selected['id']}
        elif parsed.path in {'/__dsh/batch-reviews', '/__dsh/item-review'} and post:
            from src.dsh_review import DshReviewService

            _, selected, authorization, issue = read_connection(
                handler.server.port_management, resolved.scope, data.get('connection_id'))
            if issue:
                result = issue
            else:
                review = DshReviewService(resolved.application, user_id, store_id)
                action = str(data.get('action') or '')
                command_id = str(data.get('command_id') or '')
                if parsed.path == '/__dsh/batch-reviews':
                    result = review.batch(action=action, entries=data.get('items'),
                                          command_id=command_id, authorization=authorization)
                else:
                    identity = str(data.get('id') or '')
                    result = review.act(identity, action=action,
                                        expected_revision=str(data.get('revision') or ''),
                                        command_id=command_id, value=data.get('value'),
                                        authorization=authorization)
                    result = _item_review_result(result, identity, action)
                result['connection_id'] = selected['id']
        elif parsed.path == '/__dsh/manual-memory' and post:
            from src.dsh_manual_memory import DshManualMemoryService
            result = DshManualMemoryService(resolved.application, user_id, store_id).create(data)
        elif parsed.path == '/__dsh/person-card' and post:
            from src.dsh_manual_memory import DshManualMemoryService
            result = DshManualMemoryService(resolved.application, user_id, store_id).edit_person_card(data)
        elif parsed.path == '/__dsh/person-identity-review' and post:
            from src.dsh_review import DshReviewService
            _, selected, authorization, issue = read_connection(
                handler.server.port_management, resolved.scope, data.get('connection_id'))
            if issue:
                result = issue
            elif not authorization['grants'].get('people'):
                result = {'status': 'authorization_required', 'message': '当前连接尚未授权读取人物。'}
            else:
                result = DshReviewService(resolved.application, user_id, store_id).review_identity(
                    str(data.get('id') or ''), action=str(data.get('action') or ''),
                    expected_revision=str(data.get('revision') or ''),
                    command_id=str(data.get('command_id') or ''),
                    person_id=data.get('person_id'), authorization=authorization)
                result['connection_id'] = selected['id']
        elif parsed.path == '/__dsh/recall' and post:
            manager = handler.server.port_management
            context, selected, _, issue = read_connection(manager, resolved.scope, data.get('connection_id'))
            if issue:
                result = issue
            else:
                result = manager.recall(context, resolved.scope, selected['id'],
                    query=data.get('query', ''), focus=data.get('focus', 'auto'), evidence_ref=data.get('evidence_ref'),
                    retrieval_mode=data.get('retrieval_mode', 'auto'), max_hops=data.get('max_hops', 2),
                    time_from=data.get('time_from'), time_to=data.get('time_to'), limit=data.get('limit', 5))
                result = {**result, 'connection_id': selected['id']}
        elif parsed.path == '/__dsh/authorization' and post:
            manager = handler.server.port_management
            context = manager.context('dsh-native-authorization')
            snapshot = manager.snapshot(context, resolved.scope)
            connections = [item for item in snapshot['connections'] if item['status'] == 'active']
            identity = data.get('connection_id')
            selected = next((item for item in connections if item['id'] == identity), None) if identity else (connections[0] if len(connections) == 1 else None)
            if selected is None:
                result = {
                    'status': 'connection_required',
                    'message': '请明确选择一个有效的读取连接。',
                    'connections': [{'id': item['id'], 'name': item['name'], 'grants': item['grants']} for item in connections],
                }
            else:
                changes = data.get('grants', {})
                if (not isinstance(changes, dict) or
                        set(changes) - set(selected['grants']) or
                        (not changes and 'sensitive' not in data)):
                    raise ValueError('请指定需要调整的授权类别')
                merged = {**selected['grants'], **changes}
                sensitive = data['sensitive'] if 'sensitive' in data else bool(selected['sensitive'])
                if type(sensitive) is not bool:
                    raise ValueError('敏感内容开关须为布尔值')
                preview = manager.preview_grant(
                    context, resolved.scope, grants=merged, sensitive=sensitive,
                    connection_id=selected['id'], expected_generation=selected['generation'],
                )
                if data.get('apply', True):
                    command_id = str(data.get('command_id') or hashlib.sha256(json.dumps({
                        'connection_id': selected['id'], 'grants': merged,
                        'sensitive': sensitive, 'instruction': data.get('instruction', ''),
                    }, ensure_ascii=False, sort_keys=True).encode()).hexdigest())
                    committed = manager.commit_grant(context, resolved.scope, preview['token'], command_id)
                    result = {
                        **committed,
                        'sensitive': bool(committed['sensitive']),
                        'sensitive_allowed': bool(committed['sensitive']),
                        'connection_id': committed['id'],
                        'changed_grants': changes,
                        'status': 'applied',
                        'instruction': data.get('instruction', ''),
                    }
                else:
                    result = {
                        'status': 'preview', 'connection_id': selected['id'],
                        'changed_grants': changes, 'grants': preview['grants'],
                        'sensitive_allowed': preview['sensitive_allowed'],
                        'expires_in': preview['expires_in'],
                    }
        elif parsed.path == '/__dsh/extraction-overview' and not post:
            result = workflow.extraction_overview(**scope)
        elif parsed.path == '/__dsh/extraction-overview/acknowledge' and post:
            result = workflow.acknowledge_progress({**data, **scope})
        elif parsed.path == '/__dsh/extraction-overview/retry' and post:
            result = workflow.retry_progress({**data, **scope})
            queue = getattr(handler.server, 'dsh_queue', None)
            if result['requeued'] and queue is not None:
                queue.wake()
        elif parsed.path == '/__dsh/extraction-batches/plan' and not post:
            result = workflow.batch_plan(**scope)
        elif parsed.path == '/__dsh/extraction-batches' and post:
            result = workflow.start_batch({**data, **scope})
            queue = getattr(handler.server, 'dsh_queue', None)
            if queue is not None:
                queue.wake()
        elif parsed.path.startswith('/__dsh/extraction-batches/'):
            suffix = parsed.path.removeprefix('/__dsh/extraction-batches/')
            batch_id, separator, action = suffix.rpartition('/')
            if post and separator and action == 'retry':
                result = workflow.retry_batch(unquote(batch_id), **scope,
                                              command_id=data.get('command_id'))
                queue = getattr(handler.server, 'dsh_queue', None)
                if queue is not None:
                    queue.wake()
            elif not post and '/' not in suffix:
                result = workflow.batch_status(unquote(suffix), **scope)
            else:
                raise ValueError('无效的批次操作')
        elif parsed.path == HISTORY_PATH and not post:
            source_filter = parse_qs(parsed.query).get('source_archive_id', [None])[0]
            tasks = resolved.application.repository.list_dsh_write_tasks(**scope, limit=30, source_archive_id=source_filter)
            result = {'items': [workflow.status(task['id'], **scope) for task in tasks]}
        elif parsed.path.startswith('/__dsh/source-actions/'):
            suffix = parsed.path.removeprefix('/__dsh/source-actions/')
            if not data.get('store_id') and not parse_qs(parsed.query).get('store_id'):
                raise ValueError('请指定当前记忆库')
            if post:
                source_id, _, action = suffix.rpartition('/')
                if action == 'retract':
                    result = workflow.retract_source(unquote(source_id), **scope,
                        source_revision=data.get('source_revision'), idempotency_key=data.get('idempotency_key'))
                elif action == 'correct':
                    result = workflow.correct_source(unquote(source_id), {**data, **scope}, require_publication=True)
                else:
                    raise ValueError('无效的原文操作')
            else:
                result = workflow.source_action(unquote(suffix), **scope,
                    source_revision=parse_qs(parsed.query).get('source_revision', [None])[0])
        elif parsed.path.startswith('/__dsh/sources/'):
            suffix = parsed.path.removeprefix('/__dsh/sources/')
            if post:
                source_id, _, action = suffix.rpartition('/')
                if action not in {'extract', 'correct'}:
                    raise ValueError('无效的原文操作')
                method = workflow.extract_source if action == 'extract' else workflow.correct_source
                result = method(unquote(source_id), {**data, **scope}, defer_start=True)
                queue = getattr(handler.server, 'dsh_queue', None)
                if queue is not None:
                    queue.wake()
            else:
                result = workflow.source_snapshot(unquote(suffix), **scope)
        elif history_route or (parsed.path.startswith('/__dsh/write-tasks/') and parsed.path.endswith(('/source', '/correct'))):
            prefix = HISTORY_PATH + '/' if history_route else '/__dsh/write-tasks/'
            suffix = parsed.path.removeprefix(prefix)
            task_id, separator, action = suffix.rpartition('/')
            if not separator:
                raise ValueError('无效的任务操作')
            task = workflow.status(unquote(task_id), **scope)['task']
            if action == 'source' and not post:
                result = workflow.source_snapshot(task['source_archive_id'], **scope)
            elif action == 'correct' and post:
                result = workflow.correct_source(task['source_archive_id'], {**data, **scope}, defer_start=True)
                queue = getattr(handler.server, 'dsh_queue', None)
                if queue is not None:
                    queue.wake()
            elif action in {'retry', 'retract'} and post:
                deferred = (action == 'retry' and str(task.get('conversation_id') or '').startswith(
                    ('batch:', 'queued-archive:')))
                result = (workflow.retry(unquote(task_id), **scope, idempotency_key=data.get('idempotency_key'),
                                         defer_start=True) if deferred else
                          getattr(workflow, action)(unquote(task_id), **scope,
                                                    idempotency_key=data.get('idempotency_key')))
                if deferred:
                    queue = getattr(handler.server, 'dsh_queue', None)
                    if queue is not None:
                        queue.wake()
            else:
                raise ValueError('无效的任务操作')
        elif parsed.path == SETTINGS_PATH:
            result = workflow.set_settings({**data, **scope}) if post else workflow.get_settings(**scope)
        elif parsed.path == '/__dsh/organize-config' and not post:
            setting = workflow.get_settings(**scope)['auto_organize']
            result = {**scope, 'enabled': setting['enabled'], 'generation': setting['generation'],
                      'enabled_at_ms': datetime.fromisoformat(setting['enabled_at']).timestamp() * 1000
                      if setting['enabled_at'] else None}
            conversation_id = parse_qs(parsed.query).get('conversation_id', [None])[0]
            result['handled_through'] = workflow.capture_cursor(
                **scope, conversation_id=conversation_id, generation=setting['generation']) if conversation_id else None
        elif parsed.path == '/__dsh/person-name-policy' and not post:
            result = {'forbid_person_name_outbound':
                resolved.application.repository.privacy_settings(user_id).forbid_person_name_outbound}
        elif parsed.path == '/__dsh/conversation-captures' and post:
            result = workflow.submit(capture_payload(data, user_id, store_id))
        elif parsed.path.startswith('/__dsh/write-tasks/') and not post:
            task_id = unquote(parsed.path.removeprefix('/__dsh/write-tasks/'))
            result = workflow.status(task_id, **scope)
        elif parsed.path.startswith('/__dsh/write-tasks/') and parsed.path.endswith(('/retry', '/retract')) and post:
            if not data.get('store_id'):
                raise ValueError('重试必须绑定记忆库')
            task_id, action = parsed.path.removeprefix('/__dsh/write-tasks/').rsplit('/', 1)
            result = getattr(workflow, action)(unquote(task_id), **scope, idempotency_key=data.get('idempotency_key'))
        elif parsed.path.startswith('/__dsh/review-candidates/'):
            candidate_id = unquote(parsed.path.removeprefix('/__dsh/review-candidates/'))
            if post:
                if not data.get('store_id'):
                    raise ValueError('复核必须绑定记忆库')
                result = workflow.review(candidate_id, {**data, **scope})
            else:
                item = resolved.application.repository.get_memory(candidate_id)
                if (not isinstance(item, DialogueInsight) or item.user_id != user_id
                        or item.payload_kind not in {'meaning'} or item.status not in {'pending', 'needs_review'}):
                    raise KeyError('候选不存在或不可复核')
                result = {'candidate_id': item.id, 'expected_updated_at': item.updated_at.isoformat(),
                          'proposal': item.content, 'payload_kind': item.payload_kind}
        else:
            handler._json(405, {'error': 'Method not allowed'})
            return True
        if 'task' in result:
            result['candidates'] = task_candidates(resolved.application, user_id, result['task'])
        if (host_route(parsed.path) and parsed.path != '/__dsh/person-name-policy'
                and resolved.application.repository.privacy_settings(user_id).forbid_person_name_outbound):
            known = resolved.application.outbound_gateway._known_names(user_id, ())
            names = {name: '[人物]' for name in known}
            result = _redact_host_result(result, names)
            if (parsed.path.startswith('/__dsh/source-actions/') and not post
                    or parsed.path.startswith('/__dsh/write-tasks/') and parsed.path.endswith('/source') and not post):
                result = _hide_raw_source_result(result)
        handler._json(200, {**result, 'store_id': store_id})
    except PortDenied as error:
        status = port_error_http_status(error.code)
        handler._json(status, {'error_code': error.code, 'message': port_error_message(error.code)})
    except DomainCommandError as error:
        handler._json(handler._domain_command_error_status(error),
                      {'error_code': error.error_code, 'message': str(error)})
    except ApiValidationError as error:
        handler._json(400, {'error_code': error.code, 'message': str(error)})
    except KeyError:
        handler._json(404, {'error': '指定内容不存在'})
    except (ValueError, TypeError, OverflowError):
        handler._json(400, {'error': '请求内容无效，请重新读取后重试'})
    except Exception:
        handler._json(503, {'error': '记忆服务暂时不可用，请查询任务状态后重试'})
    return True
