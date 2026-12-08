"""Version-bound model-organized recall, separate from human review state."""

import hashlib
import json
import sqlite3
from contextlib import nullcontext

from .models import (AnswerMemory, BasicFactMemory, DialogueInsight, EventMemory,
                     PatternBeliefMemory, ResourceMemory, utc_now)
from .source_archive import is_source_archive, is_reviewed_source_archive
from .extraction_operations import source_revision
from .source_extraction_versions import source_input_fingerprint
from .domain_commands import entity_revision


def fingerprint(node):
    payload = node.model_dump(mode='json')
    # Adding optional provenance must not invalidate pre-upgrade publications.
    if not payload.get('source_archive_versions'):
        payload.pop('source_archive_versions', None)
    if isinstance(node, PatternBeliefMemory):
        structure = payload.get('pattern_structure') or {}
        if not structure.get('emotion_behavior_chain'):
            structure.pop('emotion_behavior_chain', None)
    if isinstance(node, EventMemory):
        if not payload.get('meaning_review_status'):
            payload.pop('meaning_review_status', None)
        if not payload.get('emotion_chain_reviews'):
            payload.pop('emotion_chain_reviews', None)
        for revision in payload.get('revision_history') or []:
            if not revision.get('meaning_review_status'):
                revision.pop('meaning_review_status', None)
            if not revision.get('emotion_chain_reviews'):
                revision.pop('emotion_chain_reviews', None)
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False,
                                     sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def compatible_fingerprints(node):
    """Accept both persisted formats of the default basic-fact time scope."""
    current = fingerprint(node)
    if not isinstance(node, BasicFactMemory) or node.temporal_scope != 'unspecified':
        return {current}
    legacy = node.model_dump(mode='json')
    legacy.pop('temporal_scope', None)
    old = hashlib.sha256(json.dumps(legacy, ensure_ascii=False,
                                  sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return {current, old}


def _trusted_partial_revision(connection, node, publication, current_version):
    """Follow user-reviewed event-field changes back to one published extraction."""
    try:
        revisions = connection.execute('''SELECT before_version, after_version
            FROM dsh_partial_review_versions
            WHERE user_id=? AND store_id=? AND memory_id=? AND source_id=? AND source_revision=?
            ORDER BY created_at, command_id''',
            (node.user_id, publication['store_id'], node.id,
             publication['source_id'], publication['source_revision'])).fetchall()
    except sqlite3.OperationalError:
        return False
    trusted = {publication['memory_version']}
    remaining = list(revisions)
    while remaining:
        connected = [revision for revision in remaining if revision['before_version'] in trusted]
        if not connected:
            break
        trusted.update(revision['after_version'] for revision in connected)
        remaining = [revision for revision in remaining if revision not in connected]
    return current_version in trusted


def _bound_source_version(node, source_id):
    bound = getattr(node, 'source_archive_versions', {}).get(source_id)
    if bound is None and isinstance(node, BasicFactMemory) and node.source_archive_id == source_id:
        bound = node.source_revision
    return bound


def publication_for(repository, node):
    """Read through the caller's transaction; missing older schema is not eligible."""
    connection = getattr(repository, 'connection', None)
    if connection is None:
        return None
    try:
        rows = connection.execute(
            '''SELECT p.* FROM dsh_memory_publications p
               LEFT JOIN dsh_task_retractions r ON r.user_id=p.user_id AND r.store_id=p.store_id AND r.task_id=p.task_id
               WHERE p.user_id=? AND p.store_id=? AND p.memory_id=? AND r.task_id IS NULL
               ORDER BY p.created_at DESC''',
            (node.user_id, repository.store_version_id, node.id),
        ).fetchall()
    except sqlite3.OperationalError:
        return None
    if node.verification_status == 'rejected' or str(getattr(node, 'status', '')) in {
        'retired', 'discarded', 'archived', 'rejected', 'ignored', 'merged',
    }:
        return None
    if any(not isinstance(bound := repository.get_memory(identity), EventMemory)
           or source_input_fingerprint(bound) != version
           for identity, version in getattr(node, 'source_archive_versions', {}).items()):
        return None
    current_version = fingerprint(node)
    current_versions = compatible_fingerprints(node)
    reviewed = node.verification_status in {'user_confirmed', 'user_corrected'}
    for row in rows:
        partial_reviewed = (row['memory_version'] not in current_versions and not reviewed
            and _trusted_partial_revision(connection, node, row, current_version))
        if row['memory_version'] not in current_versions and not reviewed and not partial_reviewed:
            continue
        source = repository.get_memory(row['source_id'])
        source_bound = _bound_source_version(node, row['source_id'])
        if (isinstance(source, EventMemory) and source.user_id == node.user_id
                and source_revision(source) == row['source_revision']
                and (source_bound == source_input_fingerprint(source)
                     if (reviewed or partial_reviewed) and row['memory_version'] not in current_versions else
                     source_bound in {None, source_input_fingerprint(source)})):
            return dict(row)
    return None


def owner_review_publication_for(repository, node):
    """Keep a derived item reviewable after a linked event is edited.

    This never qualifies the item for model recall. Its original source archive
    must still be current and its publication must not have been retracted.
    """
    current = publication_for(repository, node)
    if current is not None:
        return current
    connection = getattr(repository, 'connection', None)
    if connection is None or not isinstance(node, (DialogueInsight, ResourceMemory, AnswerMemory)):
        return None
    if node.verification_status == 'rejected' or str(getattr(node, 'status', '')) in {
        'retired', 'discarded', 'archived', 'rejected', 'ignored', 'merged'}:
        return None
    linked = set(getattr(node, 'source_event_ids', ())) | set(getattr(node, 'evidence_event_ids', ()))
    if not linked:
        return None
    edits = connection.execute('''SELECT source_memory_id, MAX(created_at) AS changed_at
        FROM memory_change_records WHERE user_id=? AND change_kind='event_revision'
        GROUP BY source_memory_id''', (node.user_id,)).fetchall()
    edited_at = {row['source_memory_id']: row['changed_at'] for row in edits}
    if not any(edited_at.get(identity, '') > node.created_at.isoformat() for identity in linked):
        return None
    versions = getattr(node, 'source_archive_versions', {})
    if not versions:
        return None
    if any(not isinstance(source := repository.get_memory(identity), EventMemory)
           or source.user_id != node.user_id or source_input_fingerprint(source) != version
           for identity, version in versions.items()):
        return None
    rows = connection.execute('''SELECT p.* FROM dsh_memory_publications p
        LEFT JOIN dsh_task_retractions r ON r.user_id=p.user_id AND r.store_id=p.store_id AND r.task_id=p.task_id
        WHERE p.user_id=? AND p.store_id=? AND p.memory_id=? AND r.task_id IS NULL
        ORDER BY p.created_at DESC''',
        (node.user_id, repository.store_version_id, node.id)).fetchall()
    for row in rows:
        source = repository.get_memory(row['source_id'])
        if (isinstance(source, EventMemory) and source.user_id == node.user_id
                and source_revision(source) == row['source_revision']
                and versions.get(source.id) == source_input_fingerprint(source)):
            return dict(row)
    return None


_WITHDRAWABLE = (EventMemory, BasicFactMemory, DialogueInsight, AnswerMemory,
                 ResourceMemory, PatternBeliefMemory)


def _live_memory(repository, node, user_id):
    return (node is not None and node.user_id == user_id
            and node.verification_status != 'rejected'
            and str(getattr(node, 'status', '')) not in {
                'retired', 'discarded', 'archived', 'rejected', 'ignored', 'merged'}
            and not repository.is_lifecycle_retired(user_id, str(node.memory_type), node.id))


def source_changed_publication_for(repository, node):
    """Find a retained extraction after its archive changes, for deletion only."""
    if not isinstance(node, _WITHDRAWABLE) or is_source_archive(node):
        return None
    if not _live_memory(repository, node, node.user_id):
        return None
    event_ids = set(getattr(node, 'source_event_ids', ())) | set(getattr(node, 'evidence_event_ids', ()))
    if isinstance(node, EventMemory):
        event_ids.add(node.id)
    for event_id in event_ids:
        event = repository.get_memory(event_id)
        if (not isinstance(event, EventMemory) or is_source_archive(event)
                or not _live_memory(repository, event, node.user_id)
                or repository.event_source_currency(node.user_id, event_id) in {'superseded', 'ambiguous_history'}):
            return None
    def retained_archive(source_id):
        source = repository.get_memory(source_id)
        if (is_source_archive(source) and source.user_id == node.user_id
                and source.status not in {'retired', 'discarded'} and source.verification_status != 'rejected'):
            return source
        return None

    binding_changed = False
    for source_id, version in node.source_archive_versions.items():
        source = retained_archive(source_id)
        if source is None:
            return None
        binding_changed |= source_input_fingerprint(source) != version

    rows = repository.connection.execute('''SELECT p.*, r.task_id AS retracted
        FROM dsh_memory_publications p
        LEFT JOIN dsh_task_retractions r ON r.user_id=p.user_id AND r.store_id=p.store_id AND r.task_id=p.task_id
        WHERE p.user_id=? AND p.store_id=? AND p.memory_id=?
        ORDER BY p.created_at DESC''', (node.user_id, repository.store_version_id, node.id)).fetchall()
    retracted = {(row['source_id'], row['source_revision']) for row in rows if row['retracted']}
    retained = None
    for row in rows:
        source = retained_archive(row['source_id'])
        if source is None:
            continue
        # A current publication, including a withdrawn one, takes precedence
        # over the older publications of the same result.
        if source_revision(source) == row['source_revision'] and not binding_changed:
            return None
        if retained is None and (source.id, row['source_revision']) not in retracted:
            retained = dict(row)
    return retained


def withdrawal_publication_for(repository, node):
    """Resolve a deletion target without making it current evidence."""
    if not isinstance(node, _WITHDRAWABLE) or is_source_archive(node):
        return None
    if not _live_memory(repository, node, node.user_id):
        return None
    current = owner_review_publication_for(repository, node)
    if current is not None and not publication_retracted(repository, node):
        return current
    return source_changed_publication_for(repository, node)


def event_field_publication_for(repository, event, action):
    return (withdrawal_publication_for(repository, event) if action == 'withdraw'
            else publication_for(repository, event))


def record_event_field_review(repository, event, saved, publication, command_id):
    repository.connection.execute('''INSERT INTO dsh_partial_review_versions
        (user_id, store_id, memory_id, source_id, source_revision,
         before_version, after_version, command_id, created_at)
        VALUES(?,?,?,?,?,?,?,?,?)''',
        (event.user_id, repository.store_version_id, event.id,
         publication['source_id'], publication['source_revision'],
         fingerprint(event), fingerprint(saved), command_id, utc_now().isoformat()))


def publication_retracted(repository, node):
    connection = getattr(repository, 'connection', None)
    if connection is None:
        return False
    try:
        rows = connection.execute('''SELECT p.*, r.task_id AS retracted FROM dsh_memory_publications p
            LEFT JOIN dsh_task_retractions r ON r.user_id=p.user_id AND r.store_id=p.store_id AND r.task_id=p.task_id
            WHERE p.user_id=? AND p.store_id=? AND p.memory_id=?''',
            (node.user_id, repository.store_version_id, node.id)).fetchall()
        current = [row for row in rows
                   if isinstance(source := repository.get_memory(row['source_id']), EventMemory)
                   and source.user_id == node.user_id and source_revision(source) == row['source_revision']]
        versions = compatible_fingerprints(node)
        exact = [row for row in current if row['memory_version'] in versions]
        if exact:
            # The same version remains withdrawn even if another task tries
            # to republish it. A newly extracted version has its own decision.
            return any(row['retracted'] for row in exact)
        if any(row['retracted'] for row in current):
            return True
        # Human review of an old output does not make its superseded source current.
        return bool(rows) and not current
    except sqlite3.DatabaseError as error:
        # Pre-publication stores had neither table. Only that exact, verified
        # legacy shape is compatible; interruptions, corruption and partial
        # upgrades must fail closed.
        if isinstance(error, sqlite3.OperationalError) and str(error) in {
            'no such table: dsh_memory_publications', 'no such table: dsh_task_retractions',
        }:
            try:
                return bool(connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('dsh_memory_publications','dsh_task_retractions')").fetchall())
            except sqlite3.DatabaseError:
                return True
        return True


def memory_action(repository, node):
    """An actionable source identity, never a path or a synthetic ledger task."""
    publication = publication_for(repository, node)
    if publication is None or publication_retracted(repository, node):
        return None
    result = {
        'source_archive_id': publication['source_id'],
        'source_revision': publication['source_revision'],
        'store_id': publication['store_id'],
        'scope': 'source_revision',
    }
    row = repository.connection.execute('''SELECT id FROM dsh_write_tasks
        WHERE id=? AND user_id=? AND store_id=? AND source_archive_id=? AND source_revision=?''',
        (publication['task_id'], node.user_id, repository.store_version_id,
         publication['source_id'], publication['source_revision'])).fetchone()
    if row is not None:
        result['task_id'] = row['id']
    return result


def published_source(repository, node):
    """A DSH draft archive can establish provenance, never become sendable text."""
    connection = getattr(repository, 'connection', None)
    if connection is None or not is_source_archive(node) or not is_reviewed_source_archive(node):
        return False
    if node.status in {'retired', 'discarded'} or node.verification_status == 'rejected':
        return False
    try:
        return connection.execute('''SELECT 1 FROM dsh_memory_publications p
            LEFT JOIN dsh_task_retractions r ON r.user_id=p.user_id AND r.store_id=p.store_id AND r.task_id=p.task_id
            WHERE p.user_id=? AND p.store_id=? AND p.source_id=? AND p.source_revision=?
            AND r.task_id IS NULL LIMIT 1''',
            (node.user_id, repository.store_version_id, node.id, source_revision(node))).fetchone() is not None
    except sqlite3.OperationalError:
        return False


def publish_task_results(repository, task, source, now):
    # Freeze membership once, including empty results, within one transaction.
    # A later status read must never attach a newly generated candidate to an old task.
    if not hasattr(repository, 'connection'):
        from .promotion import PromotionRepository
        with repository._connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            return publish_task_results(PromotionRepository(repository, connection), task, source, now)
    connection = repository.connection
    if connection.execute('SELECT 1 FROM dsh_task_retractions WHERE user_id=? AND store_id=? AND task_id=?',
                          (task['user_id'], task['store_id'], task['id'])).fetchone():
        return
    current_source = repository.get_memory(source.id)
    if not isinstance(current_source, EventMemory) or source_revision(current_source) != source_revision(source):
        return
    inserted = connection.execute('INSERT OR IGNORE INTO dsh_task_publications VALUES(?,?,?,?)',
        (task['user_id'], task['store_id'], task['id'], now))
    if not inserted.rowcount:
        return
    from .enums import EdgeType
    event_ids = {edge.source_id for edge in repository.list_edges(
        task['user_id'], target_id=source.id, edge_type=EdgeType.DERIVED_FROM)}
    nodes = repository.list_memories(task['user_id'])
    event_ids = {node.id for node in nodes if isinstance(node, EventMemory)
                 and node.id in event_ids and node.status not in {'retired', 'discarded'}
                 and repository.event_source_currency(task['user_id'], node.id) == 'current'}
    selected = []
    for node in nodes:
        bound_sources = getattr(node, 'source_archive_versions', {})
        # Every newly published result must prove its source content version.
        # IDs, timestamps and status polling cannot prove a legacy candidate
        # was generated from the current source.
        if bound_sources.get(source.id) != source_input_fingerprint(source):
            continue
        if isinstance(node, EventMemory):
            matches = node.id in event_ids and not is_source_archive(node)
        elif isinstance(node, BasicFactMemory):
            matches = node.source_archive_id == source.id and node.source_revision == source_input_fingerprint(source)
        elif isinstance(node, (DialogueInsight, AnswerMemory, ResourceMemory, PatternBeliefMemory)):
            ids = set(getattr(node, 'source_event_ids', ())) | set(getattr(node, 'evidence_event_ids', ()))
            matches = bool(ids) and ids <= event_ids
        else:
            matches = False
        if matches and node.verification_status != 'rejected' and str(getattr(node, 'status', '')) not in {'retired','discarded','archived','rejected'}:
            selected.append(node)
    for node in selected:
        connection.execute('INSERT OR IGNORE INTO dsh_memory_publications VALUES(?,?,?,?,?,?,?,?)',
            (task['user_id'], task['store_id'], task['id'], node.id, fingerprint(node),
             source.id, source_revision(source), now))


def publish_completed_operation(store, connection, operation, now):
    """Publish inside the extraction completion transaction, even without a polling UI."""
    if operation['status'] not in {'succeeded', 'partially_succeeded'}:
        return
    from .promotion import PromotionRepository
    repository = PromotionRepository(store, connection)
    snapshots = operation.get('input', {}).get('source_revisions', [])
    if isinstance(snapshots, dict):
        snapshots = [{'source_id': key, 'revision': value} for key, value in snapshots.items()]
    for snapshot in snapshots:
        if operation['status'] == 'partially_succeeded' and operation.get('progress', {}).get('source_outcomes', {}).get(snapshot['source_id'], {}).get('status') != 'succeeded':
            continue
        source = repository.get_memory(snapshot['source_id'])
        if not isinstance(source, EventMemory):
            continue
        current = operation.get('progress', {}).get('source_revisions', {}).get(source.id)
        if source_revision(source) != (current or snapshot['revision']):
            continue
        rows = connection.execute('''SELECT * FROM dsh_write_tasks
            WHERE user_id=? AND store_id=? AND source_archive_id=? AND source_revision=?
              AND extract_requested=1''',
            (operation['user_id'], operation['store_id'], source.id, snapshot['revision'])).fetchall()
        for row in rows:
            task = store._dsh_write_task_from_row(row)
            task['extraction_started_at'] = operation.get('created_at')
            if task.get('extraction_operation_id') not in {None, operation['operation_id']}:
                continue
            publish_task_results(repository, task, source, now)
        if not rows:
            publish_task_results(repository, {
                'user_id': operation['user_id'], 'store_id': operation['store_id'],
                'id': f"source-extraction:{operation['operation_id']}:{source.id}",
                'extraction_started_at': operation.get('created_at'),
            }, source, now)


def _result_item(node, row, state):
    title = (getattr(node, 'title', None) or getattr(node, 'name', None)
             or getattr(node, 'field', None) or getattr(node, 'pattern_name', None)
             or '提取内容')
    missing_event_evidence = (node.origin == 'explicit_user'
        and isinstance(node, (AnswerMemory, ResourceMemory, PatternBeliefMemory))
        and not getattr(node, 'evidence_event_ids', []))
    return {'id': node.id, 'type': str(node.memory_type),
        'title': title,
        'content': getattr(node, 'content', None) or getattr(node, 'summary', None) or getattr(node, 'answer_contents', None) or getattr(node, 'value', None) or getattr(node, 'name', None) or getattr(node, 'pattern_name', ''),
        'payload_kind': str(getattr(node, 'payload_kind', node.memory_type)),
        'source_archive_id': row['source_id'], 'source_revision': row['source_revision'],
        'details': {key: value for key, value in node.model_dump(mode='json').items()
                    if key not in {'raw_ref', 'user_id'}},
        'source': 'model_organized',
        'revision': entity_revision(node),
        'confirmed': node.verification_status in {'user_confirmed', 'user_corrected'},
        'evidence_status': ('missing_event_evidence' if missing_event_evidence
                            or isinstance(node, DialogueInsight)
                            and node.metadata.get('evidence_status') == 'missing_event_evidence'
                            else 'current'),
        'state': state}


def current_memory_state(repository, user_id, store_id, *, snapshot=None, connection=None):
    """Current owner-visible records; human review cannot revive withdrawn evidence."""
    from .promotion import PromotionRepository
    from .pattern_workflow import stale_insight_event_ids
    from .eligibility import independent_resource_source_ids, required_memory_dependencies

    class PublicationView(PromotionRepository):
        def __init__(self, store, connection):
            super().__init__(store, connection)
            self.memories = {}
            self.currencies = {}

        def get_memory(self, identity):
            if snapshot is not None:
                return snapshot.get_memory(identity)
            if identity not in self.memories:
                self.memories[identity] = super().get_memory(identity)
            return self.memories[identity]

        def event_source_currency(self, owner, identity):
            key = (owner, identity)
            if key not in self.currencies:
                self.currencies[key] = super().event_source_currency(owner, identity)
            return self.currencies[key]

    with (repository._connect() if connection is None else nullcontext(connection)) as connection:
        view = PublicationView(repository, connection)
        if view.store_version_id != store_id:
            raise ValueError('Memory store changed; reload the workbench')
        rows = connection.execute('''SELECT DISTINCT memory_id FROM dsh_memory_publications
            WHERE user_id=? AND store_id=? ORDER BY memory_id''', (user_id, store_id)).fetchall()
        retired = {identity for _, identity in view.list_lifecycle_retired(user_id)}

        def current_evidence(node, visiting=frozenset()):
            if node is None or node.user_id != user_id or node.id in retired or node.id in visiting or len(visiting) > 128:
                return False
            if node.verification_status == 'rejected' or str(getattr(node, 'status', '')) in {'retired', 'discarded', 'archived', 'rejected', 'ignored', 'merged'}:
                return False
            if publication_retracted(view, node):
                return False
            if any(not isinstance(bound := view.get_memory(identity), EventMemory)
                   or bound.user_id != user_id or source_input_fingerprint(bound) != version
                   or bound.id in retired or bound.status in {'retired', 'discarded'}
                   for identity, version in getattr(node, 'source_archive_versions', {}).items()):
                return False
            if isinstance(node, EventMemory) and not is_source_archive(node) and view.event_source_currency(user_id, node.id) != 'current':
                return False
            dependencies = required_memory_dependencies(node, view.get_memory)
            if not all(current_evidence(view.get_memory(identity), visiting | {node.id}) for identity in dependencies):
                return False
            if isinstance(node, DialogueInsight) and stale_insight_event_ids(node, [view.get_memory(identity) for identity in node.source_event_ids]):
                return False
            return True

        result = []
        for row in rows:
            node = view.get_memory(row['memory_id'])
            if not current_evidence(node):
                continue
            publication = publication_for(view, node)
            if publication is None or publication['source_id'] in retired or publication_retracted(view, node):
                continue
            result.append(_result_item(node, publication, 'active'))
        memories = (snapshot or view).list_memories(user_id)
        event_edit_at = {row['source_memory_id']: row['changed_at'] for row in connection.execute('''
            SELECT source_memory_id, MAX(created_at) AS changed_at
            FROM memory_change_records
            WHERE user_id=? AND change_kind='event_revision'
            GROUP BY source_memory_id''', (user_id,)).fetchall()}

        def linked_event_changed(node):
            if not isinstance(node, (DialogueInsight, ResourceMemory, AnswerMemory)):
                return False
            linked = set(getattr(node, 'source_event_ids', ())) | set(getattr(node, 'evidence_event_ids', ()))
            reviewed_at = node.created_at.isoformat()
            return any(event_edit_at.get(identity, '') > reviewed_at for identity in linked)

        by_id = {node.id: node for node in memories}
        for item in result:
            item['linked_event_changed'] = linked_event_changed(by_id.get(item['id']))
        current_ids = [node.id for node in memories if current_evidence(node)]
        current_set = set(current_ids)
        for item in result:
            node = by_id[item['id']]
            if independent_resource_source_ids(node, view.get_memory):
                current_events = set(node.evidence_event_ids) & current_set
                item['evidence_current'] = bool(current_events) and len(current_events) == len(node.evidence_event_ids)
                if not current_events:
                    item['evidence_status'] = 'missing_event_evidence'
                elif len(current_events) < len(node.evidence_event_ids):
                    item['evidence_status'] = 'partial_event_evidence'
        active_set = {item['id'] for item in result}
        # Owner review is intentionally wider than model recall. Editing an
        # extracted event changes an insight's evidence signature, but must not
        # erase the user's previous review decision or hide its editor.
        reviewable = []
        for node in memories:
            if node.id in active_set or node.id in retired or not isinstance(node, (DialogueInsight, ResourceMemory, AnswerMemory)):
                continue
            linked = set(getattr(node, 'source_event_ids', ())) | set(getattr(node, 'evidence_event_ids', ()))
            if not linked or not linked <= current_set:
                continue
            if not linked_event_changed(node) and not (isinstance(node, DialogueInsight)
                    and stale_insight_event_ids(node, [view.get_memory(identity) for identity in node.source_event_ids])):
                continue
            publication = owner_review_publication_for(view, node)
            if publication is None or publication_retracted(view, node):
                continue
            reviewable.append({**_result_item(node, publication, 'evidence_changed'),
                               'linked_event_changed': True})
        reviewable_ids = list(dict.fromkeys(current_ids + [item['id'] for item in reviewable]))
        reviewable_set = set(reviewable_ids)
        for row in rows:
            identity = row['memory_id']
            if identity in reviewable_set or identity in retired:
                continue
            node = by_id.get(identity)
            publication = source_changed_publication_for(view, node)
            if publication is not None:
                reviewable.append(_result_item(node, publication, 'source_changed'))
        return {'active_model_memories': result, 'current_memory_ids': current_ids,
                'reviewable_model_memories': reviewable,
                'reviewable_memory_ids': reviewable_ids,
                'event_edit_at': event_edit_at}


def active_model_results(repository, user_id, store_id, *, snapshot=None):
    return current_memory_state(repository, user_id, store_id, snapshot=snapshot)['active_model_memories']


def task_results(repository, task):
    with repository._connect() as connection:
        rows = connection.execute('''SELECT p.*, r.task_id AS retracted FROM dsh_memory_publications p
            LEFT JOIN dsh_task_retractions r ON r.user_id=p.user_id AND r.store_id=p.store_id AND r.task_id=p.task_id
            WHERE p.user_id=? AND p.store_id=? AND p.task_id=? ORDER BY p.memory_id''',
            (task['user_id'],task['store_id'],task['id'])).fetchall()
        withdrawn = {tuple(row) for row in connection.execute('''SELECT p.memory_id,p.memory_version,p.source_id,p.source_revision
            FROM dsh_memory_publications p JOIN dsh_task_retractions r
            ON r.user_id=p.user_id AND r.store_id=p.store_id AND r.task_id=p.task_id
            WHERE p.user_id=? AND p.store_id=?''', (task['user_id'], task['store_id'])).fetchall()}
    result = []
    for row in rows:
        node = repository.get_memory(row['memory_id'])
        if node is None or node.user_id != task['user_id']:
            continue
        source = repository.get_memory(row['source_id'])
        reviewed = node.verification_status in {'user_confirmed', 'user_corrected'}
        exact = row['memory_version'] in compatible_fingerprints(node)
        source_bound = _bound_source_version(node, row['source_id'])
        partial_reviewed = False
        if not exact and not reviewed:
            with repository._connect() as connection:
                partial_reviewed = _trusted_partial_revision(connection, node, row, fingerprint(node))
        current = (
            (exact or reviewed or partial_reviewed)
            and isinstance(source, EventMemory)
            and source_revision(source) == row['source_revision']
            and (source_bound == source_input_fingerprint(source)
                 if (reviewed or partial_reviewed) and not exact else source_bound in {None, source_input_fingerprint(source)})
        )
        state = 'retracted' if (row['memory_id'], row['memory_version'], row['source_id'], row['source_revision']) in withdrawn or node.verification_status == 'rejected' or str(getattr(node, 'status', '')) in {'retired', 'discarded', 'rejected'} else 'active' if current else 'superseded'
        result.append(_result_item(node, row, state))
    return result
