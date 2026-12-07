"""Ground and version basic facts using the ordinary extraction response."""

from .source_extraction_versions import source_input_fingerprint
from .models import BasicFactMemory
from .source_archive import source_archive_text


def normalize_basic_facts(value):
    if not isinstance(value, list):
        return []
    result = []
    for raw in value:
        if not isinstance(raw, dict):
            continue
        item = {key: str(raw.get(key) or '').strip() for key in
                ('chunk_raw_ref', 'subject', 'field', 'value', 'evidence_text')}
        scope = str(raw.get('temporal_scope') or 'unspecified').strip()
        item['temporal_scope'] = scope if scope in {'current', 'past', 'unspecified'} else 'unspecified'
        if item['subject'] not in {'user', 'assistant', 'other'}:
            continue
        if not all(item[key] for key in ('chunk_raw_ref', 'field', 'value', 'evidence_text')):
            continue
        if len(item['field']) > 100 or len(item['value']) > 1000 or len(item['evidence_text']) > 2000:
            continue
        if item not in result:
            result.append(item)
    return result


def basic_facts_from_extraction(payload, sources):
    """Only real source quotations may support facts; model-supplied IDs are ignored."""
    by_ref = {source.raw_ref or source.id: source for source in sources}
    result = []
    for item in normalize_basic_facts(payload.get('user_facts')):
        source = by_ref.get(item['chunk_raw_ref'])
        if source is None or item['evidence_text'] not in source_archive_text(source):
            continue
        result.append(BasicFactMemory(
            user_id=source.user_id, subject=item['subject'], field=item['field'],
            value=item['value'], evidence_text=item['evidence_text'],
            temporal_scope=item['temporal_scope'],
            source_archive_id=source.id, source_revision=source_input_fingerprint(source),
            sensitivity=source.sensitivity,
        ))
    return result
