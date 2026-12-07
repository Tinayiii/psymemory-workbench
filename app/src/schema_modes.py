"""Definitions and owner-visible aggregates for momentary schema modes."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from .domain_commands import command_fingerprint


MODE_REFERENCE = {
    'vulnerable_child': ('脆弱儿童模式', '遇到伤害、分离或压力时，感到孤单、害怕或无助，希望有人理解和保护自己。'),
    'angry_child': ('愤怒儿童模式', '需要被忽视或边界被侵犯时，愤怒很快涌上来，想要抗议或让对方听见。'),
    'impulsive_child': ('冲动儿童模式', '当下的愿望或情绪很强，容易先行动，过后才想到后果。'),
    'compliant_surrenderer': ('顺从投降模式', '为了避免冲突、拒绝或失去关系，先顺应他人的要求，把自己的需要放在一边。'),
    'detached_protector': ('疏离保护模式', '情绪难以承受时，通过抽离感受、回避亲近或分散注意力来保护自己。'),
    'overcontroller': ('过度控制模式', '为了获得安全感，反复检查、计划或掌控细节，很难容许事情偏离预期。'),
    'overcompensator': ('过度补偿模式', '感到脆弱或不足时，用格外强势、竞争或证明自己的方式应对。'),
    'demanding_critic': ('苛求批评模式', '内心不断提出很高的要求，即使已经付出很多，仍觉得自己应该做得更好。'),
    'punitive_critic': ('惩罚批评模式', '觉得自己做错事或暴露弱点时，用严厉责备、羞辱或惩罚来对待自己。'),
    'healthy_adult': ('健康成人模式', '能够觉察情绪和需要，兼顾现实、照顾自己，并为关系设定合适的边界。'),
    'happy_child': ('快乐儿童模式', '感到安全、被接纳时，自然地表达好奇、亲近、玩心和快乐。'),
    'unknown': ('尚不确定', '现有材料还不足以辨认具体的反应模式。'),
}
MODE_PREFIX = 'l2-schema-mode:'
RECOGNIZE_MODE = 'dsh.schema_mode.recognize'
EVIDENCE_FIELDS = ('positive_evidence', 'not_belongs_evidence', 'reverse_or_adaptive_evidence')


def recognized_modes(connection, user_id, store_id):
    return {row[0] for row in connection.execute(
        '''SELECT DISTINCT subject_id FROM domain_command_records
           WHERE user_id=? AND store_id=? AND command_type=?''', (user_id, store_id, RECOGNIZE_MODE))}


def summarize_modes(published, recognized):
    groups = defaultdict(list)
    for item in published:
        if item.get('state') != 'active':
            continue
        raw = item.get('details') or {}
        if item['type'] == 'event':
            signals = raw.get('schema_mode_signals') or []
            event_ids = [item['id']]
        elif raw.get('payload_kind') == 'schema_mode_signal':
            signals = [raw.get('metadata') or {}]
            event_ids = raw.get('source_event_ids') or []
        else:
            continue
        for signal in signals:
            if not isinstance(signal, dict) or signal.get('review_status') == 'withdrawn':
                continue
            mode = signal.get('mode')
            if not isinstance(mode, str) or mode not in MODE_REFERENCE:
                continue
            try:
                score = Decimal(str(signal.get('confidence')))
                if not score.is_finite() or not 0 <= score <= 1:
                    score = None
            except InvalidOperation:
                score = None
            groups[mode].append((item['id'], str(signal.get('coping_style') or ''),
                                 str(score) if score is not None else '', tuple(event_ids)))
    result = []
    for mode, entries in sorted(groups.items()):
        identity = MODE_PREFIX + mode
        scores = [Decimal(score) for _, _, score, _ in entries if score]
        total = sum(scores)
        confidence = float(total / len(scores)) if scores else None
        result.append({'id': identity, 'mode': mode, 'title': MODE_REFERENCE[mode][0],
                       'description': MODE_REFERENCE[mode][1], 'confidence': confidence,
                       'featured': mode != 'unknown' and bool(scores) and total > Decimal('0.6') * len(scores),
                       'confirmed': identity in recognized,
                       'revision': command_fingerprint({'mode': mode, 'entries': sorted(entries)}),
                       'event_ids': sorted({event for _, _, _, ids in entries for event in ids})})
    return result
