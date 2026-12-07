"""One review contract for published DSH extraction results and their adapters."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from typing import Any

from .domain_commands import (
    CommandReceipt, CommandStatus, DomainCommandError, DomainIdempotencyConflict,
    DomainNotFoundError, DomainRevisionConflict, DomainStateConflict,
    command_fingerprint, entity_revision,
)
from .dsh_publication import (
    current_memory_state, owner_review_publication_for, publication_for,
    withdrawal_publication_for,
)
from .edge_contract import retrieval_edge_current
from .enums import (CopingStyle, DialogueInsightStatus, EdgeStatus, EdgeType,
                    InsightPayloadKind, PatternStatus, PersonArchiveReason, PersonStatus,
                    ResourceStatus, SchemaMode, VerificationStatus)
from .models import (
    AnswerMemory, BasicFactMemory, DialogueInsight, EmotionChain, EventMemory,
    PatternBeliefMemory, PatternStructure, PersonMemory, PersonMention, ResourceMemory,
    emotion_chain_review_key, utc_now,
)
from .promotion import PromotionRepository
from .resource_candidates import managed_candidate, project_resource_queue
from .schema_catalog import schema_catalog_index
from .schema_modes import MODE_PREFIX, MODE_REFERENCE, RECOGNIZE_MODE, recognized_modes, summarize_modes
from .memory_port.disclosure import GRANT_KEYS, Candidate, DisclosurePolicy, memory_kind
from .memory_port.storage import PortDenied


MAX_PAGE = 30
PATTERN_CHAIN_FIELDS = ('trigger', 'thought', 'emotion', 'behavior', 'outcome')
PATTERN_EVIDENCE_EDGES = {EdgeType.PATTERN_INSTANCE, EdgeType.PATTERN_EVIDENCE}
EVENT_FIELD_ID = re.compile(
    r'(event-meaning|emotion-chain|schema-clue|schema-mode|schema-evaluation):([^:]+)(?::(\d+))?'
)


def _pattern_correction(value: Any) -> tuple[str, dict[str, str]]:
    if not isinstance(value, dict):
        raise ValueError('请填写模式名称和五段反应链')
    name = value.get('pattern_name')
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
        raise ValueError('模式名称须为 1 至 120 字')
    raw_chain = value.get('emotion_behavior_chain')
    if not isinstance(raw_chain, dict) or set(raw_chain) != set(PATTERN_CHAIN_FIELDS):
        raise ValueError('请填写触发、想法、情绪、行为和结果五个字段')
    chain: dict[str, str] = {}
    for key in PATTERN_CHAIN_FIELDS:
        entry = raw_chain[key]
        if not isinstance(entry, str) or len(entry.strip()) > 500:
            raise ValueError('每段反应链最多 500 字')
        chain[key] = entry.strip()
    if not any(chain.values()):
        raise ValueError('五段反应链至少填写一项')
    return name.strip(), chain


def _cursor(data: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data, sort_keys=True).encode()).decode().rstrip('=')


def _decode_cursor(value: str) -> dict[str, Any]:
    try:
        parsed = json.loads(base64.urlsafe_b64decode(value + '=' * (-len(value) % 4)))
        if isinstance(parsed, dict) and isinstance(parsed.get('offset'), int) and parsed['offset'] >= 0:
            return parsed
    except (ValueError, TypeError, UnicodeDecodeError):
        pass
    raise ValueError('分页位置无效，请从第一页重新查询')


class DshReviewService:
    def __init__(self, application: Any, user_id: str, store_id: str) -> None:
        self.application = application
        self.repository = application.repository
        self.user_id = user_id
        self.store_id = store_id
        if self.repository.store_version_id != store_id:
            raise DomainStateConflict('记忆库已切换，请刷新后重试')

    def _require_authorized(self, node, authorization, *, schema_field=False):
        grants = authorization['grants']
        kind = GRANT_KEYS.get(memory_kind(node))
        if not kind or grants.get(kind, False) in (False, 'off'):
            raise PortDenied('category_not_granted')
        if schema_field and grants.get('patterns', 'off') in (False, 'off'):
            raise PortDenied('category_not_granted')

        related = set(node.source_archive_versions)
        if isinstance(node, BasicFactMemory):
            related.add(node.source_archive_id)
        for field in ('source_event_ids', 'evidence_event_ids'):
            related.update(getattr(node, field, ()))
        candidates = [node]
        for identity in related:
            evidence = self.repository.get_memory(identity)
            if evidence is None or evidence.user_id != self.user_id:
                raise PortDenied()
            candidates.append(evidence)
        for candidate in candidates:
            if candidate.sensitivity == 'trauma' or (
                    candidate.sensitivity == 'sensitive' and not authorization['sensitive']):
                raise PortDenied()

    def _published(self, authorization: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        state = current_memory_state(self.repository, self.user_id, self.store_id)
        items = state['active_model_memories'] + state['reviewable_model_memories']
        if authorization is None:
            return items
        visible = []
        with self.repository._connect() as connection:
            view = PromotionRepository(self.repository, connection)
            for item in items:
                try:
                    if item['state'] == 'source_changed':
                        self._require_authorized(view.get_memory(item['id']), authorization)
                        visible.append(item)
                        continue
                    projected = DisclosurePolicy(view, authorization, self.user_id,
                                                 record_versions=False).project(
                        Candidate(item['id']), review_slots=True,
                        review_only=(item['type'] == 'pattern_belief'
                                     and (item.get('details') or {}).get('evidence_review_status') == 'needs_review'),
                        owner_review=item.get('state') == 'evidence_changed',
                    )
                except PortDenied:
                    continue
                content = projected['content']
                title = next((str(content[key]).strip() for key in ('title', 'name', 'field')
                              if isinstance(content.get(key), str) and content[key].strip()), '提取内容')
                preview = next((str(content[key]).strip() for key in
                                ('summary', 'insight', 'value', 'answer', 'helps_with', 'title', 'name')
                                if isinstance(content.get(key), str) and content[key].strip()), title)
                visible.append({**item, 'title': title, 'content': preview,
                                'review_schema_signals': content.get('schema_signals', []),
                                'review_schema_mode_signals': content.get('schema_mode_signals', []),
                                'review_schema_candidate_evaluations': content.get('schema_candidate_evaluations', []),
                                'review_emotion_chains': content.get('emotion_chains', []),
                                'review_meaning': content.get('meaning')})
        return visible

    def _pending_people(self, authorization: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Use the same eligible identity queue shown by the Workbench."""
        if authorization is not None and not authorization['grants'].get('people'):
            return []
        people: list[dict[str, Any]] = []
        cursor = None
        while True:
            page = self.application.person_identity_review(self.user_id, limit=100, cursor=cursor)
            for candidate in page['candidates']:
                source_id = None
                title = candidate['display_name'] or '待确认人物'
                content = (candidate.get('evidence') or ['来自事件原文'])[0]
                if candidate.get('source_event_ids'):
                    event = self.repository.get_memory(candidate['source_event_ids'][0])
                    source_id = next(iter(getattr(event, 'source_archive_versions', {})), None)
                if authorization is not None:
                    event_ids = candidate.get('source_event_ids') or []
                    if not event_ids:
                        continue
                    try:
                        with self.repository._connect() as connection:
                            view = PromotionRepository(self.repository, connection)
                            projections = [DisclosurePolicy(view, authorization, self.user_id,
                                record_versions=False).project(Candidate(event_id, projection='person_mentions'))
                                for event_id in event_ids]
                    except PortDenied:
                        continue
                    title = projections[0]['content'].get('name') or '待确认人物'
                    content = '来自已授权的事件原文'
                people.append({
                    'id': candidate['id'], 'type': 'person_identity',
                    'title': title,
                    'content': content,
                    'revision': command_fingerprint({
                        'candidate': candidate['id'], 'generation': page['generation']}),
                    'source_archive_id': source_id, 'actions': ['review_individually'],
                })
            cursor = page.get('next_cursor')
            if not cursor:
                break
        return people

    def review_identity(self, candidate_id: str, *, action: str,
                        expected_revision: str, command_id: str,
                        person_id: str | None = None,
                        authorization: dict[str, Any]) -> dict[str, Any]:
        """Use the existing identity workflow for one explicitly selected candidate."""
        if action not in {'create_person', 'link_existing', 'defer', 'suppress'}:
            raise ValueError('不支持的人物身份审核动作')
        if not candidate_id or not expected_revision or not command_id or len(command_id) > 200:
            raise ValueError('请先读取身份候选及版本')
        if not authorization['grants'].get('people'):
            raise PortDenied('category_not_granted')
        prior = self.repository.get_person_identity_candidate_review(self.user_id, command_id)
        if prior is not None:
            if (prior.candidate_id != candidate_id or prior.action != action
                    or prior.normalized_payload.get('person_id') != person_id):
                raise DomainIdempotencyConflict()
            return {'id': candidate_id, 'action': action,
                    'status': 'replayed', 'person_id': prior.result_snapshot.get('person_id')}
        candidate = next((item for item in self._pending_people(authorization)
                          if item['id'] == candidate_id), None)
        if candidate is None:
            raise DomainNotFoundError('身份候选不存在或当前连接不可读取')
        if candidate['revision'] != expected_revision:
            raise DomainRevisionConflict(details={'latest_revision': candidate['revision']})
        if action == 'link_existing':
            target = self.repository.get_memory(str(person_id or ''))
            if (not isinstance(target, PersonMemory) or target.user_id != self.user_id
                    or target.status != 'active'
                    or target.verification_status not in {'user_confirmed', 'user_corrected'}):
                raise DomainNotFoundError('目标人物不存在或尚未确认')
        generation = self.application.person_identity_review(self.user_id, limit=1)['generation']
        payload = {'user_id': self.user_id, 'action': action,
                   'review_generation': generation, 'idempotency_key': command_id}
        if action == 'link_existing':
            payload['person_id'] = person_id
        outcome = self.application.resolve_person_identity_candidate(candidate_id, payload)
        return {'id': candidate_id, 'action': action, 'status': 'applied',
                'person_id': outcome.get('person_id') or (outcome.get('person') or {}).get('id')
                or (outcome.get('new_person') or {}).get('id')}

    def _listed_mentions(self, events, authorization):
        if authorization is not None and not authorization['grants'].get('people'):
            return []
        result = []
        for mention in self.repository.list_person_mentions(self.user_id):
            event = events.get(mention.event_id)
            if event is None or mention.resolution_status in {'rejected', 'retired', 'suppressed'}:
                continue
            result.append({
                'id': f'person-mention:{mention.id}', 'type': 'person_mention',
                'title': mention.mention_text if authorization is None else '事件中的人物提及',
                'content': mention.mention_text if authorization is None else '请在工作台核对这处提及',
                'revision': entity_revision(mention), 'state': event['state'],
                'source_archive_id': event['source_archive_id'],
            })
        return result

    def _withdraw_mention(self, mention_id, expected_revision, command_id, authorization):
        mention = self.repository.get_person_mention(mention_id)
        if mention is None or mention.user_id != self.user_id:
            raise DomainNotFoundError('人物提及不存在')
        event = self.repository.get_memory(mention.event_id)
        if not isinstance(event, EventMemory) or event.user_id != self.user_id:
            raise DomainNotFoundError('人物提及不存在')
        if authorization is not None:
            if not authorization['grants'].get('people'):
                raise PortDenied('category_not_granted')
            self._require_authorized(event, authorization)
        prior = self._record(command_id)
        if prior is not None:
            if prior['command_type'] != 'person_mention.retire' or prior['subject_id'] != mention.id:
                raise DomainIdempotencyConflict()
            before = PersonMention.model_validate(prior['before_snapshot']['mention'])
            if entity_revision(before) != expected_revision:
                raise DomainIdempotencyConflict()
            saved = prior['result_snapshot']['mention']
            receipt = {**prior['receipt'], 'status': CommandStatus.REPLAYED.value}
        else:
            person = self.repository.get_memory(mention.resolved_person_id) if mention.resolved_person_id else None
            result = self.application.retire_person_mention(mention.id, {
                'user_id': self.user_id, 'store_id': self.store_id, 'event_id': event.id,
                'command_id': command_id, 'expected_revision': entity_revision(event),
                'expected_mention_revision': expected_revision,
                'expected_identity_event_version': mention.identity_event_version,
                'current_person_id': mention.resolved_person_id,
                'expected_current_person_revision': entity_revision(person) if person else None,
            }, require_publication=True)
            saved, receipt = result['mention'], result['receipt']
        return {'id': f'person-mention:{mention.id}', 'action': 'withdraw',
                'review_status': 'withdrawn',
                'receipt': {**receipt, 'entity_revision': saved['revision']}}

    def pending(self, *, limit: int = MAX_PAGE, cursor: str | None = None,
                scope: str = 'pending', authorization: dict[str, Any] | None = None) -> dict[str, Any]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_PAGE:
            raise ValueError('每页返回数量须为 1 至 30 条')
        if scope not in {'pending', 'current'}:
            raise ValueError('查询范围须为 pending 或 current')
        published = self._published(authorization)
        clues = []
        schema_catalog = schema_catalog_index()
        for item in published:
            source_changed = item['state'] == 'source_changed'
            if item['type'] != 'event' or source_changed and scope == 'pending':
                continue
            projected = authorization is not None and not source_changed
            meaning = (item.get('review_meaning') if projected
                       else (item.get('details') or {}).get('meaning'))
            meaning_status = (item.get('details') or {}).get('meaning_review_status')
            if isinstance(meaning, str) and meaning.strip() and (scope == 'current' or meaning_status != 'confirmed'):
                clues.append({'id': f"event-meaning:{item['id']}",
                              'type': 'meaning', 'title': '事件意义',
                              'content': meaning.strip(), 'revision': item['revision'],
                              'source_archive_id': item['source_archive_id'],
                              'confirmed': meaning_status == 'confirmed', 'state': item['state']})
            allow_schema = authorization is None or authorization['grants'].get('patterns', 'off') not in (False, 'off')
            signals = (item.get('review_schema_signals') if projected
                       else (item.get('details') or {}).get('schema_signals', [])) if allow_schema else []
            for index, signal in enumerate(signals if isinstance(signals, list) else []):
                if not isinstance(signal, dict) or not str(signal.get('schema') or '').strip():
                    continue
                schema_id = str(signal['schema']).strip()
                reference_title = str(schema_catalog.get(schema_id, {}).get('source_detail', {}).get('title') or schema_id)
                chinese_start = re.search(r'[\u3400-\u9fff]', reference_title)
                schema_label = reference_title[chinese_start.start():] if chinese_start else reference_title
                state = str(signal.get('review_status') or '')
                if state == 'withdrawn' or scope == 'pending' and state == 'confirmed':
                    continue
                clues.append({'id': f"schema-clue:{item['id']}:{index}",
                              'type': 'schema_clue', 'title': '图式线索',
                              'schema': schema_id, 'schema_label': schema_label,
                              'content': str(signal.get('evidence_text') or signal.get('schema') or ''),
                              'revision': item['revision'],
                              'source_archive_id': item['source_archive_id'],
                              'confirmed': state == 'confirmed', 'state': item['state']})
            for field, identity_prefix, title in (
                ('schema_mode_signals', 'schema-mode', '图式模式'),
                ('schema_candidate_evaluations', 'schema-evaluation', '图式候选评估'),
            ):
                entries = (item.get('review_' + field) if projected
                           else (item.get('details') or {}).get(field, [])) if allow_schema else []
                for index, signal in enumerate(entries if isinstance(entries, list) else []):
                    if not isinstance(signal, dict):
                        continue
                    state = str(signal.get('review_status') or '')
                    if state == 'withdrawn' or scope == 'pending' and state == 'confirmed':
                        continue
                    reference = {}
                    if field == 'schema_mode_signals':
                        mode = str(signal.get('mode') or '')
                        label, definition = MODE_REFERENCE.get(mode, ('图式模式', '具体模式待核对。'))
                        if projected:
                            label = signal.get('mode_label') or '图式模式'
                            definition = signal.get('mode_description') or '具体模式待核对。'
                        reference = {'mode': mode, 'coping_style': signal.get('coping_style'),
                                     'mode_description': definition}
                        description = label + '。' + definition
                    else:
                        description = str(signal.get('reason') or signal.get('schema_id') or '查看图式评估')
                    clues.append({'id': f"{identity_prefix}:{item['id']}:{index}",
                                  'type': 'schema', 'title': title, 'content': description,
                                  'revision': item['revision'],
                                  'source_archive_id': item['source_archive_id'],
                                  'confirmed': state == 'confirmed',
                                  'schema_field': field, 'state': item['state'], **reference})
            chains = (item.get('review_emotion_chains') if projected
                      else (item.get('details') or {}).get('emotion_chains') or [])
            original_chains = (item.get('details') or {}).get('emotion_chains') or []
            for index, raw_chain in enumerate(chains):
                if not isinstance(raw_chain, dict):
                    continue
                source_chain = original_chains[index] if index < len(original_chains) else raw_chain
                chain = EmotionChain.model_validate(source_chain)
                state = ((item.get('details') or {}).get('emotion_chain_reviews') or {}).get(
                    emotion_chain_review_key(chain))
                if scope == 'pending' and state == 'confirmed':
                    continue
                content = '；'.join(f'{label}：{raw_chain[key]}' for key, label in (
                    ('trigger', '触发'), ('thought', '想法'), ('emotion', '情绪'),
                    ('behavior', '行为'), ('outcome', '结果')) if raw_chain.get(key))
                clues.append({'id': f"emotion-chain:{item['id']}:{index}",
                              'type': 'emotion_chain', 'title': '单次反应链',
                              'content': content, 'revision': item['revision'],
                              'source_archive_id': item['source_archive_id'],
                              'confirmed': state == 'confirmed', 'state': item['state']})
        mentions = (self._listed_mentions({item['id']: item for item in published if item['type'] == 'event'},
                                         authorization) if scope == 'current' else [])
        items = sorted([*(item for item in published if scope == 'current' or (
                            item['state'] != 'source_changed' and (not item['confirmed']
                            or item['type'] == 'pattern_belief'
                            and (item.get('details') or {}).get('evidence_review_status') == 'needs_review'))),
                        *clues, *mentions, *self._pending_people(authorization)], key=lambda item: item['id'])
        marker = hashlib.sha256(json.dumps([scope, [(item['id'], item['revision']) for item in items]],
                                          sort_keys=True).encode()).hexdigest()
        offset = 0
        if cursor:
            position = _decode_cursor(cursor)
            if position.get('snapshot') != marker:
                raise DomainStateConflict('待确认内容已变化，请从第一页重新查询')
            offset = position['offset']
        page = items[offset:offset + limit]
        result = []
        for item in page:
            kind = item['type']
            source_changed = item.get('state') == 'source_changed'
            if source_changed or kind == 'person_mention':
                actions = ['withdraw']
            elif kind == 'person_identity':
                actions = ['review_individually']
            elif kind == 'pattern_belief' and (item.get('details') or {}).get('evidence_review_status') == 'needs_review':
                actions = ['withdraw']
            elif kind in {'schema_clue', 'schema', 'emotion_chain', 'meaning'}:
                actions = ['correct', 'withdraw'] if item['confirmed'] else ['confirm', 'correct', 'withdraw']
            elif kind in {'event', 'basic_fact', 'answer', 'resource', 'pattern_belief'}:
                actions = ['correct', 'withdraw'] if item['confirmed'] else ['confirm', 'correct', 'withdraw']
            elif kind == 'dialogue_insight':
                actions = (['correct', 'withdraw'] if item['confirmed'] else ['confirm', 'correct', 'withdraw'])
                if item['confirmed'] and (item.get('details') or {}).get('payload_kind') not in {
                        InsightPayloadKind.MEANING, InsightPayloadKind.EMOTION_CHAIN,
                        InsightPayloadKind.SCHEMA_MODE_SIGNAL}:
                    actions = ['withdraw']
            else:
                actions = ['review_individually']
            limited = source_changed and authorization is not None
            result.append({
                'id': item['id'], 'type': kind,
                'title': '原文已修改的提取结果' if limited else item['title'],
                'preview': '请在工作台核对旧内容后删除' if limited else str(item['content'])[:360],
                'revision': item['revision'],
                'source_archive_id': item['source_archive_id'],
                'actions': actions,
                **({'evidence_review_status': (item.get('details') or {}).get('evidence_review_status', 'current')}
                   if kind == 'pattern_belief' else {}),
                **({'schema': item['schema'], 'schema_label': item['schema_label']}
                   if kind == 'schema_clue' and not limited else {}),
                **({'state': 'source_changed'} if source_changed else {}),
                **({'schema_field': item['schema_field']} if kind == 'schema' else {}),
                **({key: item[key] for key in ('mode', 'coping_style', 'mode_description')}
                   if kind == 'schema' and 'mode_description' in item and not limited else {}),
            })
        next_offset = offset + len(page)
        return {'items': result, 'next_cursor': _cursor({'snapshot': marker, 'offset': next_offset})
                if next_offset < len(items) else None, 'has_more': next_offset < len(items),
                'total': len(items), 'limit': limit, 'scope': scope, 'store_id': self.store_id}

    def _record(self, command_id: str) -> dict[str, Any] | None:
        return self.repository.get_domain_command_record(self.user_id, command_id)

    def _review_fact_or_withdraw(self, identity: str, *, action: str, expected_revision: str,
                                 command_id: str, value: str | dict[str, Any] | None = None) -> dict[str, Any]:
        semantic = {'id': identity, 'action': action, 'value': value}
        signature = command_fingerprint(semantic)
        with self.repository._connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            prior = connection.execute('''SELECT subject_id, command_type, payload_fingerprint,
                result_snapshot_json, receipt_json FROM domain_command_records
                WHERE user_id=? AND command_id=?''', (self.user_id, command_id)).fetchone()
            if prior:
                if (prior['subject_id'] != identity or prior['command_type'] != f'dsh.review.{action}'
                        or prior['payload_fingerprint'] != signature):
                    raise DomainIdempotencyConflict()
                result = json.loads(prior['result_snapshot_json'])
                receipt = json.loads(prior['receipt_json'])
                receipt['status'] = CommandStatus.REPLAYED.value
                return {**result, 'receipt': receipt}
            view = PromotionRepository(self.repository, connection)
            node = view.get_memory(identity)
            if node is None or node.user_id != self.user_id:
                raise DomainNotFoundError('提取结果不存在')
            if action in {'confirm', 'correct'} and not isinstance(
                    node, (BasicFactMemory, ResourceMemory, PatternBeliefMemory)) and not (
                        isinstance(node, DialogueInsight) and node.payload_kind == InsightPayloadKind.SCHEMA_MODE_SIGNAL):
                raise DomainStateConflict('该类型需要逐条判断')
            if action == 'withdraw' and isinstance(node, EventMemory):
                raise DomainStateConflict('事件应使用事件停用命令')
            if isinstance(node, PersonMemory):
                if node.status != PersonStatus.ACTIVE or node.verification_status not in {
                    VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED,
                }:
                    raise DomainStateConflict('只能删除当前已确认的人物')
            else:
                publication = (withdrawal_publication_for(view, node) if action == 'withdraw'
                               else owner_review_publication_for(view, node))
                if publication is None:
                    raise DomainStateConflict('这条提取结果已失效，请刷新')
            revision = entity_revision(node)
            if revision != expected_revision:
                raise DomainRevisionConflict(details={'latest_revision': revision})
            if node.verification_status == VerificationStatus.REJECTED or getattr(node, 'status', None) == 'retired':
                raise DomainStateConflict('这条提取结果已撤回')
            if isinstance(node, PatternBeliefMemory) and node.evidence_review_status != 'current' and action != 'withdraw':
                raise DomainStateConflict('模式的证据已变化，请先重新核对证据')
            changes: dict[str, Any] = {'updated_at': utc_now()}
            if action == 'confirm':
                if node.verification_status != VerificationStatus.UNREVIEWED:
                    raise DomainStateConflict('这条内容已经确认')
                changes['verification_status'] = VerificationStatus.USER_CONFIRMED
                if isinstance(node, (ResourceMemory, PatternBeliefMemory)):
                    changes['user_verified'] = True
                if isinstance(node, DialogueInsight):
                    changes['status'] = DialogueInsightStatus.ACCEPTED
            elif action == 'correct':
                if isinstance(node, PatternBeliefMemory) and isinstance(value, dict):
                    pattern_name, chain = _pattern_correction(value)
                    changes.update(pattern_name=pattern_name,
                        pattern_structure=PatternStructure.corrected_chain(node.pattern_structure, chain),
                        verification_status=VerificationStatus.USER_CORRECTED)
                elif isinstance(node, DialogueInsight):
                    if isinstance(value, dict):
                        content = str(value.get('content') or node.content).strip()
                        try:
                            mode = SchemaMode(str(value.get('mode') or node.metadata.get('mode')))
                            coping = CopingStyle(str(value.get('coping_style') or node.metadata.get('coping_style')))
                        except ValueError as error:
                            raise ValueError('请选择图式模式和应对方式') from error
                        if not 1 <= len(content) <= 2000:
                            raise ValueError('图式内容须为 1 至 2000 字')
                        changes.update(content=content, metadata={**node.metadata,
                            'proposal': content, 'mode': mode.value, 'coping_style': coping.value},
                            status=DialogueInsightStatus.ACCEPTED,
                            verification_status=VerificationStatus.USER_CORRECTED)
                    elif isinstance(value, str) and 1 <= len(value.strip()) <= 2000:
                        changes.update(content=value.strip(), metadata={**node.metadata, 'proposal': value.strip()},
                            status=DialogueInsightStatus.ACCEPTED,
                            verification_status=VerificationStatus.USER_CORRECTED)
                    else:
                        raise ValueError('请填写图式内容')
                else:
                    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 1000:
                        raise ValueError('修正内容须为 1 至 1000 字')
                    content_field = ('value' if isinstance(node, BasicFactMemory)
                        else 'name' if isinstance(node, ResourceMemory) else 'pattern_name')
                    changes.update({content_field: value.strip(),
                        'verification_status': VerificationStatus.USER_CORRECTED})
                if isinstance(node, (ResourceMemory, PatternBeliefMemory)):
                    changes['user_verified'] = True
            elif action == 'withdraw':
                changes['verification_status'] = VerificationStatus.REJECTED
                if isinstance(node, PersonMemory):
                    changes.update(status=PersonStatus.ARCHIVED, archive_reason=PersonArchiveReason.USER_RETIRED,
                                   archived_at=changes['updated_at'], verification_status=node.verification_status)
                elif isinstance(node, BasicFactMemory):
                    changes['status'] = 'retired'
                elif isinstance(node, ResourceMemory):
                    changes.update(status=ResourceStatus.RETIRED, user_verified=False)
                elif isinstance(node, PatternBeliefMemory):
                    changes.update(status=PatternStatus.RETIRED, user_verified=False)
                elif isinstance(node, DialogueInsight):
                    changes['status'] = DialogueInsightStatus.RETIRED
            else:
                raise ValueError('不支持的审核操作')
            pattern_edges = ([edge for edge in view.list_edges(self.user_id, include_rejected=True)
                if edge.edge_type in PATTERN_EVIDENCE_EDGES
                and node.id in {edge.source_id, edge.target_id}
                and (action == 'withdraw' and edge.status != EdgeStatus.RETIRED
                     or action != 'withdraw' and retrieval_edge_current(
                         edge, view.get_memory, view.store_version_id))]
                if isinstance(node, PatternBeliefMemory) else [])
            saved = view.save_memory(node.model_copy(update=changes))
            affected = (self.application.identity_workflow.unlink_withdrawn_person(view, saved)
                        if isinstance(saved, PersonMemory) else [])
            if isinstance(saved, PatternBeliefMemory):
                for edge in pattern_edges:
                    properties = dict(edge.properties)
                    if action == 'withdraw':
                        properties['retired_reason'] = 'pattern_withdrawn'
                        properties['evidence_items'] = [
                            {**item, 'status': 'retired'} if isinstance(item, dict) else item
                            for item in properties.get('evidence_items', [])]
                        status = EdgeStatus.RETIRED
                    else:
                        pattern_version = saved.updated_at.isoformat()
                        properties['pattern_version'] = pattern_version
                        properties['related_object_versions'] = {
                            **properties.get('related_object_versions', {}),
                            'source' if edge.source_id == saved.id else 'target': {
                                'id': saved.id, 'version': pattern_version},
                        }
                        summary = properties.get('evidence_summary')
                        if isinstance(summary, dict):
                            properties['evidence_summary'] = {
                                **summary, 'pattern_version': pattern_version,
                                'pattern_name': saved.pattern_name,
                            }
                        properties['evidence_items'] = [
                            {**item, 'pattern_version': pattern_version,
                             'evidence_summary': properties.get('evidence_summary')}
                            if isinstance(item, dict) else item
                            for item in properties.get('evidence_items', [])]
                        status = edge.status
                    view.save_edge(edge.model_copy(update={
                        'status': status, 'properties': properties, 'updated_at': utc_now(),
                    }))
            receipt = CommandReceipt(command_id=command_id, status=CommandStatus.APPLIED,
                                     entity_revision=entity_revision(saved), store_id=self.store_id)
            result = {'id': saved.id, 'type': str(saved.memory_type), 'action': action,
                      'verification_status': str(saved.verification_status)}
            now = utc_now().isoformat()
            self.repository._save_memory_change_with_connection(connection, user_id=self.user_id,
                command_id=command_id, source_memory_id=saved.id, source_revision=entity_revision(saved),
                change_kind='dsh_review', reason=action, affected=affected, created_at=now)
            self.repository._save_domain_command_with_connection(connection, user_id=self.user_id,
                store_id=self.store_id, command_id=command_id, command_type=f'dsh.review.{action}',
                subject_id=identity, payload_fingerprint=signature,
                before_snapshot=node.model_dump(mode='json'), result_snapshot=result,
                receipt=receipt.as_dict(), created_at=now)
            return {**result, 'receipt': receipt.as_dict()}

    def _recognize_schema_mode(self, identity, expected_revision, command_id):
        signature = command_fingerprint({'id': identity, 'action': 'recognize'})
        with self.repository._connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            prior = connection.execute('''SELECT * FROM domain_command_records WHERE user_id=? AND command_id=?''',
                                       (self.user_id, command_id)).fetchone()
            if prior:
                if (prior['store_id'] != self.store_id or prior['command_type'] != RECOGNIZE_MODE
                        or prior['subject_id'] != identity or prior['payload_fingerprint'] != signature):
                    raise DomainIdempotencyConflict()
                receipt = json.loads(prior['receipt_json'])
                return {**json.loads(prior['result_snapshot_json']),
                        'receipt': {**receipt, 'status': CommandStatus.REPLAYED.value}}
            state = current_memory_state(self.repository, self.user_id, self.store_id, connection=connection)
            recognized = recognized_modes(connection, self.user_id, self.store_id)
            mode = next((m for m in summarize_modes(state['active_model_memories'], recognized)
                         if m['id'] == identity and m['featured']), None)
            if not mode:
                raise DomainStateConflict('这个模式已不在当前可认可的图式中，请刷新')
            if mode['revision'] != expected_revision:
                raise DomainRevisionConflict(details={'latest_revision': mode['revision']})
            receipt = CommandReceipt(command_id=command_id, status=CommandStatus.APPLIED,
                                     entity_revision=mode['revision'], store_id=self.store_id)
            result = {'id': identity, 'type': 'schema_mode', 'confirmed': True}
            self.repository._save_domain_command_with_connection(connection, user_id=self.user_id,
                store_id=self.store_id, command_id=command_id, command_type=RECOGNIZE_MODE,
                subject_id=identity, payload_fingerprint=signature, before_snapshot={'confirmed': mode['confirmed']},
                result_snapshot=result, receipt=receipt.as_dict(), created_at=utc_now().isoformat())
            return {**result, 'receipt': receipt.as_dict()}

    def act(self, identity: str, *, action: str, expected_revision: str, command_id: str,
            value: str | dict[str, Any] | None = None,
            authorization: dict[str, Any] | None = None) -> dict[str, Any]:
        if action not in {'confirm', 'correct', 'withdraw'}:
            raise ValueError('不支持的审核操作')
        if not identity or not expected_revision or not command_id:
            raise ValueError('请提供条目、版本和操作标识')
        if identity.startswith(MODE_PREFIX):
            if authorization is not None:
                raise PortDenied('local_workbench_required')
            if action != 'confirm' or value is not None:
                raise ValueError('模式认可只支持确认')
            return self._recognize_schema_mode(identity, expected_revision, command_id)
        if identity.startswith('person-mention:'):
            if action != 'withdraw':
                raise DomainStateConflict('人物提及只支持删除，身份审核请使用对应工具')
            return self._withdraw_mention(identity.removeprefix('person-mention:'), expected_revision,
                                          command_id, authorization)
        if authorization is not None:
            event_field = EVENT_FIELD_ID.fullmatch(identity)
            target = self.repository.get_memory(event_field[2] if event_field else identity)
            if target is None or target.user_id != self.user_id:
                raise DomainNotFoundError('提取结果不存在')
            self._require_authorized(target, authorization,
                                     schema_field=bool(event_field and event_field[1].startswith('schema-')))
        meaning_field = re.fullmatch(r'event-meaning:([^:]+)', identity)
        if meaning_field:
            event_id = meaning_field.group(1)
            event = self.repository.get_memory(event_id)
            if not isinstance(event, EventMemory) or event.user_id != self.user_id:
                raise DomainNotFoundError('事件意义不存在')
            return self.application.review_event_meaning(event_id, {
                'user_id': self.user_id, 'store_id': self.store_id,
                'command_id': command_id, 'expected_revision': expected_revision,
                'action': action, 'value': value,
            })
        schema_clue = re.fullmatch(r'schema-clue:([^:]+):(\d+)', identity)
        if schema_clue:
            event_id, raw_index = schema_clue.groups()
            event = self.repository.get_memory(event_id)
            if not isinstance(event, EventMemory) or event.user_id != self.user_id:
                raise DomainNotFoundError('图式线索不存在')
            return self.application.review_event_schema_signal(event_id, {
                'user_id': self.user_id, 'store_id': self.store_id,
                'command_id': command_id, 'expected_revision': expected_revision,
                'signal_index': int(raw_index), 'action': action, 'value': value,
            })
        schema_l2 = re.fullmatch(r'(schema-mode|schema-evaluation):([^:]+):(\d+)', identity)
        if schema_l2:
            prefix, event_id, raw_index = schema_l2.groups()
            event = self.repository.get_memory(event_id)
            if not isinstance(event, EventMemory) or event.user_id != self.user_id:
                raise DomainNotFoundError('图式内容不存在')
            return self.application.review_event_schema_l2(event_id, {
                'user_id': self.user_id, 'store_id': self.store_id,
                'command_id': command_id, 'expected_revision': expected_revision,
                'field': ('schema_mode_signals' if prefix == 'schema-mode'
                          else 'schema_candidate_evaluations'),
                'signal_index': int(raw_index), 'action': action, 'value': value,
            })
        chain_clue = re.fullmatch(r'emotion-chain:([^:]+):(\d+)', identity)
        if chain_clue:
            event_id, raw_index = chain_clue.groups()
            event = self.repository.get_memory(event_id)
            if not isinstance(event, EventMemory) or event.user_id != self.user_id:
                raise DomainNotFoundError('单次反应链不存在')
            return self.application.review_event_emotion_chain(event_id, {
                'user_id': self.user_id, 'store_id': self.store_id,
                'command_id': command_id, 'expected_revision': expected_revision,
                'chain_index': int(raw_index), 'action': action, 'value': value,
            })
        node = self.repository.get_memory(identity)
        if node is None or node.user_id != self.user_id:
            raise DomainNotFoundError('提取结果不存在')
        if isinstance(node, PersonMemory) and authorization is not None:
            raise DomainStateConflict('删除已确认人物需在本机工作台进行')
        if isinstance(node, EventMemory):
            if action == 'correct':
                if not isinstance(value, str) or not value.strip():
                    raise ValueError('请填写修正后的事件内容')
                payload = {'summary': value.strip()}
                method = self.application.update_event
            elif action == 'confirm':
                payload = {'decision': 'yes'}
                method = self.application.confirm_event
            else:
                payload = {}
                method = self.application.withdraw_extracted_event
            if action != 'withdraw' and self._record(command_id) is None:
                with self.repository._connect() as connection:
                    if publication_for(PromotionRepository(self.repository, connection), node) is None:
                        raise DomainStateConflict('这条提取结果已失效，请刷新')
            return method(identity, {**payload, 'user_id': self.user_id, 'store_id': self.store_id,
                                     'expected_revision': expected_revision, 'command_id': command_id})
        if isinstance(node, AnswerMemory):
            prior = self.repository.get_answer_review(self.user_id, command_id)
            if prior is None:
                with self.repository._connect() as connection:
                    view = PromotionRepository(self.repository, connection)
                    publication = (withdrawal_publication_for(view, node) if action == 'withdraw'
                                   else owner_review_publication_for(view, node))
                    if publication is None:
                        raise DomainStateConflict('这条提取结果已失效，请刷新')
                if entity_revision(node) != expected_revision:
                    raise DomainRevisionConflict(details={'latest_revision': entity_revision(node)})
            if action == 'correct' and (not isinstance(value, str) or not value.strip()):
                raise ValueError('请填写修正后的回答内容')
            review_action = 'retire' if action == 'withdraw' and node.verification_status in {
                VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED,
            } else 'reject' if action == 'withdraw' else action
            result = self.application.confirm_answer(identity, {
                'user_id': self.user_id, 'action': review_action,
                'expected_updated_at': (prior.normalized_payload.get('expected_updated_at')
                    if prior else node.updated_at.isoformat()),
                'idempotency_key': command_id,
                **({'answer_contents': value.strip()} if action == 'correct' else {}),
            })
            saved = self.repository.get_memory(identity)
            receipt = CommandReceipt(command_id=command_id,
                status=CommandStatus.REPLAYED if result.get('idempotent_replay') else CommandStatus.APPLIED,
                entity_revision=entity_revision(saved), store_id=self.store_id)
            return {'id': identity, 'type': 'answer', 'action': action,
                'verification_status': str(saved.verification_status), 'receipt': receipt.as_dict()}
        if isinstance(node, DialogueInsight):
            if node.payload_kind == InsightPayloadKind.SCHEMA_MODE_SIGNAL:
                return self._review_fact_or_withdraw(identity, action=action,
                    expected_revision=expected_revision, command_id=command_id, value=value)
            prior = self.repository.get_insight_review(self.user_id, command_id)
            if action == 'withdraw' and prior is None:
                return self._review_fact_or_withdraw(identity, action=action,
                    expected_revision=expected_revision, command_id=command_id, value=value)
            if prior is None:
                with self.repository._connect() as connection:
                    view = PromotionRepository(self.repository, connection)
                    publication = (withdrawal_publication_for(view, node) if action == 'withdraw'
                                   else owner_review_publication_for(view, node))
                    if publication is None:
                        raise DomainStateConflict('这条提取结果已失效，请刷新')
                if entity_revision(node) != expected_revision:
                    raise DomainRevisionConflict(details={'latest_revision': entity_revision(node)})
            if (action in {'confirm', 'correct'} and str(node.status) not in {'pending', 'editing'}
                    and not (action == 'correct' and str(node.status) == 'accepted'
                             and node.payload_kind in {InsightPayloadKind.MEANING, InsightPayloadKind.EMOTION_CHAIN})
                    and prior is None):
                raise DomainStateConflict('这条内容已经确认；可撤回后重新整理')
            if action == 'correct' and (not isinstance(value, (str, dict)) or not value):
                raise ValueError('请填写修正后的内容')
            if (action == 'correct' and node.payload_kind in {
                    InsightPayloadKind.MEANING, InsightPayloadKind.EMOTION_CHAIN}
                    and (not isinstance(value, str) or not value.strip())):
                raise ValueError('请填写修正后的洞察内容')
            pattern_edit = None
            if action == 'correct' and node.payload_kind == InsightPayloadKind.PATTERN and isinstance(value, dict):
                pattern_name, chain = _pattern_correction(value)
                pattern_edit = {'pattern_name': pattern_name, 'emotion_behavior_chain': chain}
            if node.payload_kind == InsightPayloadKind.RESOURCE and action in {'confirm', 'correct'}:
                if not isinstance(value, dict) or value.get('resource_action') not in {'create_new', 'link_existing'}:
                    raise ValueError('请先选择新建资源或关联已有资源')
            expected_time = prior.insight_snapshot.get('updated_at') if prior else node.model_dump(mode='json')['updated_at']
            review_action = ('retire' if str(node.status) in {'promoted', 'accepted'}
                else 'reject') if action == 'withdraw' else action
            review_payload = {
                'user_id': self.user_id, 'action': review_action,
                'expected_updated_at': expected_time, 'idempotency_key': command_id,
            }
            if action == 'correct' and isinstance(value, str):
                review_payload['edited_claim'] = value.strip()
            elif pattern_edit is not None:
                review_payload['edited_claim'] = pattern_edit['pattern_name']
                review_payload['pattern_edit'] = pattern_edit
            elif action in {'confirm', 'correct'} and isinstance(value, dict):
                fields = {'edited_claim', 'resource_action', 'resource_id', 'resource_name',
                    'resource_type', 'source_event_id', 'evidence_text'}
                review_payload.update({key: content for key, content in value.items() if key in fields})
            if managed_candidate(node) and action in {'confirm', 'correct'}:
                candidate = next((item for item in project_resource_queue(self.repository, self.user_id)
                    if item.id == identity), None)
                if candidate is None:
                    raise DomainStateConflict('资源证据已变化，请重新整理候选')
                review_payload['resource_group_token'] = candidate.metadata['resource_group_token']
            result = self.application.confirm_insight(identity, review_payload)
            saved = result['insight']
            receipt = CommandReceipt(command_id=command_id,
                                     status=CommandStatus.REPLAYED if result.get('replayed') or prior else CommandStatus.APPLIED,
                                     entity_revision=entity_revision(self.repository.get_memory(identity)),
                                     store_id=self.store_id)
            return {'id': identity, 'type': 'dialogue_insight', 'action': action,
                    'verification_status': saved['verification_status'],
                    'outcome': result.get('outcome'), 'receipt': receipt.as_dict()}
        return self._review_fact_or_withdraw(identity, action=action, expected_revision=expected_revision,
                                             command_id=command_id, value=value)

    def batch(self, *, action: str, entries: list[dict[str, str]], command_id: str,
              authorization: dict[str, Any] | None = None) -> dict[str, Any]:
        if action not in {'confirm', 'withdraw'}:
            raise ValueError('批量操作只支持确认或撤回')
        if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_PAGE:
            raise ValueError('每次请选择 1 至 30 条内容')
        if not isinstance(command_id, str) or not command_id.strip():
            raise ValueError('请提供批量操作标识')
        if any(not isinstance(entry, dict) or not isinstance(entry.get('id'), str)
               or not entry['id'].strip() for entry in entries):
            raise ValueError('每条批量操作都需要条目 ID')
        ids = [entry['id'] for entry in entries]
        if len(set(ids)) != len(ids):
            raise ValueError('批量条目必须有不重复的 ID')
        signature = command_fingerprint({'action': action, 'entries': entries})
        with self.repository._connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            prior = connection.execute('''SELECT command_type, subject_id, payload_fingerprint
                FROM domain_command_records WHERE user_id=? AND command_id=?''',
                (self.user_id, command_id)).fetchone()
            if prior:
                if (prior['command_type'] != 'dsh.review.batch' or prior['subject_id'] != self.store_id
                        or prior['payload_fingerprint'] != signature):
                    raise DomainIdempotencyConflict()
            else:
                now = utc_now().isoformat()
                self.repository._save_domain_command_with_connection(connection, user_id=self.user_id,
                    store_id=self.store_id, command_id=command_id, command_type='dsh.review.batch',
                    subject_id=self.store_id, payload_fingerprint=signature, before_snapshot={},
                    result_snapshot={}, receipt={'status': 'started'}, created_at=now)
        targets = {identity: self.repository.get_memory(identity) for identity in ids}
        fields = {identity: EVENT_FIELD_ID.fullmatch(identity) for identity in ids}
        event_ids = {identity for identity, node in targets.items() if isinstance(node, EventMemory)}

        def withdraw_order(entry):
            identity = entry['id']
            field = fields[identity]
            if field:
                # Chain slot indices shift when an earlier chain is removed.
                return (0, -int(field[3] or 0))
            return (2 if identity in event_ids else 1, 0)

        ordered = sorted(entries, key=withdraw_order) if action == 'withdraw' else entries
        receipts = {}
        event_revisions = {}
        for entry in ordered:
            identity = entry['id']
            node = targets[identity]
            if action == 'confirm' and not isinstance(node, (EventMemory, BasicFactMemory)):
                receipts[identity] = {'id': identity, 'status': 'failed', 'error_code': 'individual_review_required',
                                      'message': '人物与其他类型需要逐条判断'}
                continue
            field = fields[identity]
            event_id = field[2] if field else identity if identity in event_ids else None
            revision = entry.get('revision') or ''
            expected = revision
            if event_id in event_revisions:
                originally_read, last_saved = event_revisions[event_id]
                if originally_read == revision:
                    expected = last_saved
            try:
                result = self.act(identity, action=action, expected_revision=expected,
                                  command_id=f'{command_id}:{identity}', authorization=authorization)
                receipt = result['receipt']
                receipts[identity] = {'id': identity, 'status': receipt['status'],
                                      'revision': receipt['entity_revision']}
                if event_id is not None:
                    event_revisions[event_id] = (revision, receipt['entity_revision'])
            except PortDenied as error:
                receipts[identity] = {'id': identity, 'status': 'failed', 'error_code': error.code,
                                      'message': '当前连接无权操作该条目'}
            except (DomainCommandError, ValueError) as error:
                receipts[identity] = {'id': identity, 'status': 'failed',
                                      'error_code': getattr(error, 'error_code', 'invalid_request'),
                                      'message': str(error)}
        items = [receipts[identity] for identity in ids]
        failed = sum(item['status'] == 'failed' for item in items)
        return {'items': items, 'succeeded': len(items) - failed, 'failed': failed,
                'store_id': self.store_id}
