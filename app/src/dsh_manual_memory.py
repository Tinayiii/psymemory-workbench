"""DSH manual additions keep authoritative user text and derived memory separate."""

from __future__ import annotations

import json
import hashlib
from uuid import NAMESPACE_URL, uuid5
from typing import Any

from .domain_commands import (CommandReceipt, CommandStatus, DomainIdempotencyConflict,
                              DomainStateConflict, command_fingerprint, entity_revision)
from .dsh_publication import fingerprint
from .dsh_write_workflow import bind_dsh_write_workflow
from .enums import (AnswerScope, AnswerType, ClusteringMethod, DialogueInsightStatus,
                    InsightPayloadKind, MemoryOrigin, PatternStatus, ResourceType,
                    VerificationStatus)
from .models import (AnswerMemory, DialogueInsight, PatternBeliefMemory, PatternStructure,
                     PersonMemory, ResourceMemory, utc_now)
from .source_extraction_versions import source_input_fingerprint
from .extraction_operations import source_revision


MANUAL_KINDS = frozenset({'person', 'resource', 'answer', 'pattern', 'schema'})
FIELD_KEYS = {
    'person': frozenset(),
    'resource': frozenset({'resource_type'}),
    'answer': frozenset({'answer_type', 'answer_scope'}),
    'pattern': frozenset({'pattern_structure'}),
    'schema': frozenset({'mode', 'coping_style'}),
}
SPOKEN_FIELD_TERMS = {
    'resource_type': {'person': '人', 'activity': '活动', 'place': '地方',
        'phrase': '话语', 'object': '物品', 'routine': '习惯', 'body_action': '身体动作',
        'value': '价值', 'memory': '回忆', 'music': '音乐', 'sound': '声音', 'video': '视频'},
    'answer_type': {'reframe': '重新理解', 'action_plan': '行动计划',
        'acceptance': '接纳', 'boundary': '边界', 'value_anchor': '价值锚点',
        'soothing': '安抚'},
    'answer_scope': {'single_event': '单次事件', 'repeated_pattern': '长期模式',
        'relationship': '关系', 'career': '工作', 'self_worth': '自我价值',
        'body_regulation': '身体调节'},
    'mode': {'vulnerable_child': '脆弱儿童', 'angry_child': '愤怒儿童',
        'impulsive_child': '冲动儿童', 'compliant_surrenderer': '顺从投降者',
        'detached_protector': '疏离保护者', 'overcontroller': '过度控制者',
        'overcompensator': '过度补偿者', 'demanding_critic': '苛求批评者',
        'punitive_critic': '惩罚批评者', 'healthy_adult': '健康成人',
        'happy_child': '快乐儿童'},
    'coping_style': {'surrender': '顺从', 'avoidance': '回避',
        'overcompensation': '过度补偿'},
}


def _text(value: Any, label: str, limit: int) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
        raise ValueError(f'{label}须为 1 至 {limit} 字')
    return value.strip()


def _check_spoken_fields(kind: str, fields: dict[str, Any], quote: str) -> None:
    if set(fields) - FIELD_KEYS[kind]:
        raise ValueError('当前类型包含不支持的补充字段')
    if kind == 'pattern':
        structure = fields.get('pattern_structure') or {}
        if not isinstance(structure, dict):
            raise ValueError('长期模式结构格式无效')
        def strings(value: Any):
            if isinstance(value, dict):
                for child in value.values():
                    yield from strings(child)
            elif isinstance(value, list):
                for child in value:
                    yield from strings(child)
            elif isinstance(value, str) and value.strip():
                yield value.strip()
        if any(value not in quote for value in strings(structure)):
            raise ValueError('长期模式的口述字段须逐字出现在用户原话中')
        return
    for field, value in fields.items():
        raw = str(value).strip()
        if raw == 'unknown':
            continue
        term = SPOKEN_FIELD_TERMS.get(field, {}).get(raw)
        if not term or (term not in quote and raw not in quote):
            raise ValueError(f'{field} 尚无用户原话依据，请去掉该字段或标为模型推断')


class DshManualMemoryService:
    def __init__(self, application: Any, user_id: str, store_id: str) -> None:
        self.application = application
        self.repository = application.repository
        self.user_id = user_id
        self.store_id = store_id
        if self.repository.store_version_id != store_id:
            raise DomainStateConflict('记忆库已切换，请重新查询')

    def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        kind = str(payload.get('kind') or '')
        if kind not in MANUAL_KINDS:
            raise ValueError('不支持的记忆类型')
        command_id = _text(payload.get('command_id'), '命令标识', 200)
        content = _text(payload.get('content'), '内容', 2000)
        user_text = _text(payload.get('user_text'), '用户原话', 200_000)
        quote = _text(payload.get('user_quote'), '原话片段', 2000)
        if quote not in user_text:
            raise ValueError('原话片段不在当前用户消息中')
        provenance = str(payload.get('provenance') or '')
        if provenance not in {'user_statement', 'model_inference'}:
            raise ValueError('请明确用户陈述或模型推断')
        explicit = provenance == 'user_statement'
        if explicit and content not in quote:
            raise ValueError('自动确认只适用于用户逐字说出的内容；整理推断须待确认')
        if kind == 'person' and not explicit:
            raise ValueError('模型推断的人物身份须通过事件中的人物候选逐条判断')
        fields = payload.get('fields') or {}
        if not isinstance(fields, dict):
            raise ValueError('内容字段格式无效')
        if explicit:
            _check_spoken_fields(kind, fields, quote)
        elif set(fields) - FIELD_KEYS[kind]:
            raise ValueError('当前类型包含不支持的补充字段')
        event_ids = payload.get('evidence_event_ids') or []
        if not isinstance(event_ids, list) or len(event_ids) > 20 or any(not isinstance(item, str) for item in event_ids):
            raise ValueError('证据事件格式无效')
        event_ids = list(dict.fromkeys(event_ids))
        from .models import EventMemory
        for event_id in event_ids:
            event = self.repository.get_memory(event_id)
            if (not isinstance(event, EventMemory) or event.user_id != self.user_id
                    or event.verification_status not in {
                        VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}):
                raise ValueError('L2 证据须为当前库中已确认的事件')
        if not explicit and not event_ids:
            raise ValueError('模型推断内容须关联已确认事件')
        conversation_id = _text(payload.get('conversation_id'), '会话标识', 240)
        event_seq = payload.get('event_seq')
        if type(event_seq) is not int or event_seq < 0:
            raise ValueError('用户消息序号无效')
        identity = str(uuid5(NAMESPACE_URL, f'psy-memory:dsh-manual:{self.store_id}:{command_id}'))
        common = dict(id=identity, user_id=self.user_id,
                      source_archive_versions={},
                      origin=MemoryOrigin.EXPLICIT_USER if explicit else MemoryOrigin.SYSTEM_INFERRED,
                      verification_status=(VerificationStatus.USER_CONFIRMED if explicit
                                           else VerificationStatus.UNREVIEWED))
        if kind == 'person':
            node = PersonMemory(**common, canonical_name=content)
        elif kind == 'resource':
            node = ResourceMemory(**common, name=content,
                resource_type=ResourceType(str(fields.get('resource_type') or 'activity')),
                evidence_event_ids=event_ids, user_verified=explicit)
        elif kind == 'answer':
            node = AnswerMemory(**common, answer_contents=content, evidence_text=quote,
                answer_type=AnswerType(str(fields.get('answer_type') or 'value_anchor')),
                answer_scope=AnswerScope(str(fields.get('answer_scope') or 'single_event')),
                source_event_ids=event_ids, evidence_event_ids=event_ids)
        elif kind == 'pattern':
            structure = fields.get('pattern_structure') or {}
            if not isinstance(structure, dict):
                raise ValueError('长期模式结构格式无效')
            node = PatternBeliefMemory(**common, pattern_name=content,
                pattern_structure=PatternStructure.from_aggregated_evidence(structure),
                evidence_event_ids=event_ids, status=PatternStatus.DORMANT,
                clustering_method=ClusteringMethod.MANUAL, user_verified=explicit,
                evidence_review_reason='missing_event_evidence' if not event_ids else None)
        else:
            mode = _text(fields.get('mode', 'unknown'), '图式模式', 120)
            coping = _text(fields.get('coping_style', 'unknown'), '应对方式', 120)
            from .enums import SchemaMode, CopingStyle
            node = DialogueInsight(**common, payload_kind=InsightPayloadKind.SCHEMA_MODE_SIGNAL,
                content=content, source_event_ids=event_ids,
                status=(DialogueInsightStatus.ACCEPTED if explicit else DialogueInsightStatus.PENDING),
                metadata={'proposal': content, 'mode': SchemaMode(mode).value,
                          'coping_style': CopingStyle(coping).value,
                          'evidence_status': 'missing_event_evidence' if not event_ids else 'current',
                          'source': 'manual'})
        prior_command = self.repository.get_domain_command_record(self.user_id, command_id)
        if prior_command is not None:
            if (prior_command['command_type'] != 'dsh.manual_create'
                    or prior_command['subject_id'] != identity):
                raise DomainIdempotencyConflict()
            prior_source_id = prior_command['result_snapshot'].get('source_archive_id')
            prior_source = self.repository.get_memory(prior_source_id) if prior_source_id else None
            from .source_archive import source_archive_text
            if (prior_source is None or prior_source.user_id != self.user_id
                    or source_archive_text(prior_source) != user_text):
                raise DomainIdempotencyConflict()
            prior_semantic = {'kind': kind, 'content': content, 'fields': fields,
                'event_ids': event_ids, 'source_id': prior_source_id,
                'source_version': source_input_fingerprint(prior_source),
                'provenance': provenance, 'conversation_id': conversation_id,
                'event_seq': event_seq}
            if command_fingerprint(prior_semantic) != prior_command['payload_fingerprint']:
                raise DomainIdempotencyConflict()
            receipt = dict(prior_command['receipt'])
            receipt['status'] = CommandStatus.REPLAYED.value
            return {**prior_command['result_snapshot'], 'receipt': receipt}
        # Validate the entire candidate before archiving the user message.
        captured = bind_dsh_write_workflow(self.application).submit({
            'user_id': self.user_id, 'store_id': self.store_id,
            'trigger': 'explicit_save', 'extract': False,
            'idempotency_key': 'dsh-manual-source:' + hashlib.sha256(
                f'{conversation_id}:{event_seq}'.encode()).hexdigest(),
            'conversation_id': conversation_id,
            'conversation_created_at': payload.get('conversation_created_at'),
            **({'occurred_at': payload['message_written_at']}
               if payload.get('message_written_at') else {}),
            'user_message_id': f'{conversation_id}:{event_seq}',
            'through_seq': event_seq, 'user_text': user_text,
            'title': 'DSH 用户原话',
        })
        source_id = captured['source']['id']
        source = self.repository.get_memory(source_id)
        if source is None or source.user_id != self.user_id:
            raise DomainStateConflict('原话归档失败')
        source_version = source_input_fingerprint(source)
        node = node.model_copy(update={'source_archive_versions': {source_id: source_version}})
        semantic = {'kind': kind, 'content': content, 'fields': fields, 'event_ids': event_ids,
                    'source_id': source_id, 'source_version': source_version, 'provenance': provenance,
                    'conversation_id': conversation_id, 'event_seq': event_seq}
        signature = command_fingerprint(semantic)
        with self.repository._connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            prior = connection.execute('''SELECT command_type, subject_id, payload_fingerprint,
                result_snapshot_json, receipt_json FROM domain_command_records
                WHERE user_id=? AND command_id=?''', (self.user_id, command_id)).fetchone()
            if prior:
                if (prior['command_type'] != 'dsh.manual_create' or prior['subject_id'] != identity
                        or prior['payload_fingerprint'] != signature):
                    raise DomainIdempotencyConflict()
                result = json.loads(prior['result_snapshot_json'])
                receipt = json.loads(prior['receipt_json'])
                receipt['status'] = CommandStatus.REPLAYED.value
                return {**result, 'receipt': receipt}
            if self.repository._get_memory_with_connection(connection, identity) is not None:
                raise DomainIdempotencyConflict()
            saved = self.repository._save_memory_with_connection(connection, node)
            now = utc_now().isoformat()
            connection.execute('''INSERT INTO dsh_memory_publications
                (user_id,store_id,task_id,memory_id,memory_version,source_id,source_revision,created_at)
                VALUES(?,?,?,?,?,?,?,?)''',
                (self.user_id, self.store_id, captured['task']['id'], saved.id,
                 fingerprint(saved), source_id, source_revision(source), now))
            receipt = CommandReceipt(command_id=command_id, status=CommandStatus.APPLIED,
                                     entity_revision=entity_revision(saved), store_id=self.store_id)
            result = {'id': saved.id, 'type': kind, 'source_archive_id': source_id,
                      'verification_status': str(saved.verification_status),
                      'evidence_status': 'missing_event_evidence' if not event_ids and kind in {'resource', 'answer', 'pattern', 'schema'} else 'current'}
            self.repository._save_memory_change_with_connection(connection,
                user_id=self.user_id, command_id=command_id, source_memory_id=saved.id,
                source_revision=entity_revision(saved), change_kind='dsh_manual_create',
                reason=provenance, affected=[{'kind': kind, 'entity_ids': [saved.id], 'action': 'created'}],
                created_at=now)
            self.repository._save_domain_command_with_connection(connection,
                user_id=self.user_id, store_id=self.store_id, command_id=command_id,
                command_type='dsh.manual_create', subject_id=identity,
                payload_fingerprint=signature, before_snapshot={}, result_snapshot=result,
                receipt=receipt.as_dict(), created_at=now)
            return {**result, 'receipt': receipt.as_dict()}

    def edit_person_card(self, payload: dict[str, Any]) -> dict[str, Any]:
        from .person_card import (_execute_card_command, normalize_person_card_payload,
                                  person_card_snapshot)

        person_id = _text(payload.get('person_id'), '人物编号', 160)
        person = self.repository.get_memory(person_id)
        if not isinstance(person, PersonMemory) or person.user_id != self.user_id:
            raise ValueError('人物不存在')
        patch = payload.get('patch')
        allowed = {'canonical_name', 'aliases', 'relationship_type', 'role_tags',
                   'custom_tags', 'closeness', 'impact_notes', 'emotional_tones',
                   'influence_domains', 'profile_effects'}
        if not isinstance(patch, dict) or not patch or set(patch) - allowed:
            raise ValueError('人物资料字段无效')
        command_id = _text(payload.get('command_id'), '命令标识', 160)
        quote = _text(payload.get('user_quote'), '原话片段', 2000)
        user_text = _text(payload.get('user_text'), '用户原话', 200_000)
        if quote not in user_text:
            raise ValueError('原话片段不在当前用户消息中')
        for field in ('canonical_name', 'aliases', 'custom_tags', 'impact_notes',
                      'emotional_tones', 'influence_domains'):
            value = patch.get(field)
            values = value if isinstance(value, list) else [value]
            if any(isinstance(item, str) and item.strip() and item.strip() not in quote
                   for item in values if item is not None):
                raise ValueError(f'{field} 的用户口述内容须逐字出现在原话中')
        for effect in patch.get('profile_effects') or []:
            if not isinstance(effect, dict) or any(
                    str(effect.get(field) or '').strip() not in quote
                    for field in ('effect', 'note')):
                raise ValueError('自我理解影响须逐字来自用户原话')
        source_tag = 'dsh_mcp:' + command_fingerprint({'patch': patch, 'quote': quote})[:32]
        expected = payload.get('expected_card_revision')
        if type(expected) is not int or expected < 0:
            raise ValueError('请提供已读取的人物资料卡版本')
        prior = self.repository.get_domain_command_record(self.user_id, command_id)
        if prior is not None:
            if prior['command_type'] != 'person_card.save.dsh' or prior['subject_id'] != person_id:
                raise DomainIdempotencyConflict()
            original = PersonMemory.model_validate(prior['before_snapshot'])
            if expected != original.card_revision:
                raise DomainIdempotencyConflict()
            original_merged = {**person_card_snapshot(original), **patch}
            original_normalized = normalize_person_card_payload(original_merged,
                preserve_role_sources='role_tags' not in patch, existing=original)
            original_payload = {
                'person_id': person_id, 'card': original_normalized,
                'expected_card_revision': expected,
                'expected_person_revision': entity_revision(original),
                'actor': 'user', 'source': source_tag, 'evidence': [quote],
            }
            if command_fingerprint(original_payload) != prior['payload_fingerprint']:
                raise DomainIdempotencyConflict()
            recorded = prior['result_snapshot']['person']
            receipt = dict(prior['receipt'])
            receipt['status'] = CommandStatus.REPLAYED.value
            return {'id': person_id, 'type': 'person',
                    'card_revision': recorded['card_revision'],
                    'card_saved_at': recorded.get('card_saved_at'),
                    'receipt': receipt, 'replayed': True}
        merged = {**person_card_snapshot(person), **patch}
        normalized = normalize_person_card_payload(merged,
            preserve_role_sources='role_tags' not in patch, existing=person)
        if expected != person.card_revision:
            raise DomainStateConflict('人物资料卡版本已变化，请重新读取')
        result = _execute_card_command(self.repository, person_id=person_id,
            user_id=self.user_id, store_id=self.store_id, command_id=command_id,
            expected_card_revision=expected,
            expected_person_revision=entity_revision(person),
            normalized=normalized, actor='user', source=source_tag, evidence=[quote],
            command_type='person_card.save.dsh')
        updated = self.repository.get_memory(person_id)
        return {'id': person_id, 'type': 'person', 'card_revision': updated.card_revision,
                'card_saved_at': updated.card_saved_at.isoformat() if updated.card_saved_at else None,
                'receipt': result['receipt'], 'replayed': result['replayed']}
