"""DSH-only local wrapper; domain routes remain owned by local_http."""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import secrets
import sqlite3
import sys
from contextlib import closing
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def validate_origin(value: str) -> str:
    if value == 'dsh-desktop://harness':
        return value
    parsed = urlsplit(value)
    if (parsed.scheme != 'http' or parsed.hostname not in {'127.0.0.1', 'localhost'}
            or not parsed.port or parsed.username or parsed.password
            or parsed.path or parsed.query or parsed.fragment):
        raise ValueError('frame-origin must be an exact HTTP loopback origin with a port')
    return f'http://{parsed.hostname}:{parsed.port}'


def prepare_database(runtime: Path) -> Path:
    """Keep the backup immutable; only the independent working DB is migrated."""
    source = runtime / 'database' / 'candidate-clean-extraction.backup.db'
    target = runtime / 'database' / 'dsh-working.db'
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        if not source.is_file():
            # First use starts with an empty local library, without a developer's
            # private backup or fixture data.
            from src.local_database import SQLiteMemoryStore
            SQLiteMemoryStore(target)
            return target
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as origin:
            with closing(sqlite3.connect(target)) as destination:
                origin.backup(destination)
    return target


def read_review_queues(app, user_id: str, store_id: str) -> dict:
    """Read every stage with the same cursor generation; never silently truncate."""
    queues = {}
    generation = None
    for stage in ('event', 'resource', 'pattern'):
        cursor = None
        items = []
        seen = set()
        while True:
            page = app.review_queue(user_id, stage=stage, limit=100,
                                    cursor=cursor, generation=generation)
            if page['store_id'] != store_id:
                raise ValueError('Memory store changed; reload the workbench')
            generation = page['generation']
            items.extend(page['items'])
            cursor = page.get('next_cursor')
            if not cursor:
                queues[stage] = {**page, 'items': items, 'next_cursor': None}
                break
            if cursor in seen:
                raise ValueError('Review cursor did not advance')
            seen.add(cursor)
    return queues


def build_live_state(app, user_id: str, store_id: str) -> dict:
    """Build all workbench views from one request-local, read-only revision."""
    from src.models import DialogueInsight, EventMemory, PersonMemory
    from src.source_archive import event_source_archive_ids
    from src.dsh_publication import current_memory_state
    from src.schema_modes import recognized_modes, summarize_modes
    from src.domain_commands import entity_revision

    with app.repository.read_session(user_id) as snapshot:
        queues = read_review_queues(app, user_id, store_id)
        graph = app.graph(user_id, include_source_archives=True)
        archive = app.archive_records(user_id)
        event_nodes = [node for node in graph['nodes'] if node.get('layer') == 'event']
        event_ids = {node['id'] for node in event_nodes}
        events = [item for item in snapshot.list_memories(user_id)
                  if isinstance(item, EventMemory) and item.id in event_ids]
        source_ids = event_source_archive_ids(
            events, archive['source_archives'], snapshot.list_edges(user_id),
        )
        fields = app.repository.read_event_fields(user_id)
        state = {'events': []}
        for node in event_nodes:
            event_id = node['id']
            stable = dict(fields[event_id]) if fields is not None else {}
            state['events'].append({**stable, 'id': event_id,
                                    'source_archive_id': source_ids.get(event_id)})
            # Stable columns travel once. The adapter combines these with the
            # remaining rich detail; raw model evidence stays in canonical JSON.
            node['payload'] = {key: value for key, value in node['payload'].items()
                               if key not in stable}
        # Archive details already have their own lane; the graph client skips
        # these nodes. Preserve edges so source navigation remains available.
        graph['nodes'] = [node for node in graph['nodes'] if node.get('layer') != 'source_archive']
        graph.pop('source_archives', None)
        capabilities = {
            'source_import': {'enabled': True, 'endpoint': '/api/import', 'formats': ['txt']},
            'insight_review': {'enabled': True, 'endpoint_template': '/api/insights/{id}/review',
                               'payload_kinds': ['meaning'], 'actions': ['confirm', 'correct', 'reject']},
            'answer_review': {'enabled': True, 'actions': ['confirm', 'correct', 'reject']},
            'understanding_update': {'enabled': True},
        }
        for feature in ('source_edit', 'person_review', 'resource_review', 'field_review', 'restore_review'):
            capabilities[feature] = {'enabled': False, 'reason': '此操作尚未接入实时保存'}
        memory_state = current_memory_state(app.repository, user_id, store_id, snapshot=snapshot)
        with app.repository._connect() as connection:
            schema_modes = summarize_modes(memory_state['active_model_memories'],
                                           recognized_modes(connection, user_id, store_id))
        current_ids = set(memory_state['current_memory_ids'])
        reviewable_ids = set(memory_state['reviewable_memory_ids'])
        published_events = {item['id'] for item in memory_state['active_model_memories']
                            if item['type'] == 'event'}
        stale_events = {item['id']: item for item in memory_state['reviewable_model_memories']
                        if item['type'] == 'event' and item['state'] == 'source_changed'}
        current_event_ids = event_ids & current_ids
        all_person_mentions = app.repository.list_person_mentions(user_id)
        person_mentions = [
            {
                'id': mention.id,
                'event_id': mention.event_id,
                'mention_text': mention.mention_text,
                'evidence_text': mention.evidence_text,
                'entity_kind': mention.entity_kind.value,
                'resolution_status': mention.resolution_status.value,
                'resolved_person_id': mention.resolved_person_id,
                **({
                    'revision': entity_revision(mention),
                    'withdraw_only': mention.event_id in stale_events,
                    'source_archive_id': (stale_events[mention.event_id]['source_archive_id']
                                          if mention.event_id in stale_events else source_ids.get(mention.event_id)),
                } if mention.event_id in published_events or mention.event_id in stale_events else {}),
                'linked_event_changed': memory_state['event_edit_at'].get(mention.event_id, '') > mention.updated_at.isoformat(),
            }
            for mention in all_person_mentions
            if (mention.event_id in current_event_ids or mention.event_id in stale_events)
            and mention.resolution_status.value not in {'rejected', 'suppressed', 'retired'}
        ]
        confirmed_people = [{**item.model_dump(mode='json'),
                             'revision': entity_revision(item),
                             'linked_event_changed': any(
                                 memory_state['event_edit_at'].get(mention.event_id, '') > item.updated_at.isoformat()
                                 for mention in all_person_mentions if mention.resolved_person_id == item.id)}
                            for item in snapshot.list_memories(user_id)
                            if isinstance(item, PersonMemory) and item.status == 'active'
                            and item.verification_status in {'user_confirmed', 'user_corrected'}]
        visible_mention_ids = {item['id'] for item in person_mentions if not item.get('withdraw_only')}
        identity_candidates = [
            {
                'id': candidate.id,
                'display_name': candidate.display_name,
                'status': candidate.status.value,
                'mention_ids': [identity for identity in candidate.mention_ids
                                if identity in visible_mention_ids],
            }
            for candidate in app.repository.list_person_identity_candidates(user_id)
            if candidate.status.value in {'pending', 'deferred'}
            and any(identity in visible_mention_ids for identity in candidate.mention_ids)
        ]
        graph['nodes'] = [node for node in graph['nodes'] if node['id'] in reviewable_ids]
        graph_ids = {node['id'] for node in graph['nodes']}
        graph['edges'] = [edge for edge in graph['edges']
                          if edge['source_id'] in graph_ids and edge['target_id'] in graph_ids]
        state['events'] = [item for item in state['events'] if item['id'] in reviewable_ids]
        return {'schema': 'psy-memory-dsh-live/v1', 'dataset': 'live',
                'user_id': user_id, 'store_id': store_id,
                'capabilities': capabilities, 'dashboard': state,
                **memory_state,
                'schema_modes': schema_modes,
                'person_mentions': person_mentions,
                'confirmed_people': confirmed_people,
                'identity_candidates': identity_candidates,
                'confirmed_insights': [item.model_dump(mode='json')
                    for item in snapshot.list_memories(user_id)
                    if isinstance(item, DialogueInsight)
                    and item.id in reviewable_ids
                    and item.payload_kind in {'meaning', 'emotion_chain'}
                    and item.status in {'accepted', 'promoted'}
                    and item.verification_status in {'user_confirmed', 'user_corrected'}],
                'graph': graph,
                'review_queues': queues, 'warnings': [],
                'archive': archive}


def build_live_delta(app, user_id: str, store_id: str, focus_id: str) -> dict:
    """Return the edited memory and its event-linked owner projections."""
    if not focus_id or len(focus_id) > 200:
        raise ValueError('请指定刚修改的条目')
    full = build_live_state(app, user_id, store_id)
    event_ids = set()
    identity = focus_id
    for prefix in ('event-meaning:', 'emotion-chain:', 'schema-clue:',
                   'schema-mode:', 'schema-evaluation:'):
        if focus_id.startswith(prefix):
            identity = focus_id[len(prefix):].rsplit(':', 1)[0] if prefix != 'event-meaning:' else focus_id[len(prefix):]
            break
    node = app.repository.get_memory(identity)
    is_mode = any(mode['id'] == identity for mode in full['schema_modes'])
    if not is_mode and (node is None or node.user_id != user_id):
        raise ValueError('条目已不存在，请刷新工作台')
    if node and str(node.memory_type) == 'event':
        event_ids.add(identity)
    for field in ('source_event_ids', 'evidence_event_ids'):
        event_ids.update(str(value) for value in getattr(node, field, ()) if value)

    def linked(item):
        if not isinstance(item, dict):
            return False
        data = item.get('payload') or item.get('details') or item
        if not isinstance(data, dict):
            data = {}
        references = set()
        for field in ('source_event_ids', 'evidence_event_ids'):
            references.update(str(value) for value in data.get(field) or [] if value)
        return (str(item.get('id') or '') in event_ids
                or bool(references & event_ids))

    selected_nodes = [item for item in full['graph']['nodes']
                      if item['id'] == identity or linked(item)]
    selected_results = {
        key: [item for item in full[key] if item['id'] == identity or linked(item)]
        for key in ('active_model_memories', 'reviewable_model_memories', 'confirmed_insights')
    }
    affected = {focus_id, identity, *event_ids}
    affected.update(item['id'] for item in selected_nodes)
    for values in selected_results.values():
        affected.update(item['id'] for item in values)
    mentions = [item for item in full['person_mentions'] if item['event_id'] in event_ids]
    affected.update(item['id'] for item in mentions)
    person_ids = {item['resolved_person_id'] for item in mentions if item.get('resolved_person_id')}
    people = [item for item in full['confirmed_people'] if item['id'] in person_ids or item['id'] == identity]
    affected.update(item['id'] for item in people)
    candidates = [item for item in full['identity_candidates']
                  if set(item.get('mention_ids') or []) & {mention['id'] for mention in mentions}]
    affected.update(item['id'] for item in candidates)
    source_ids = {item.get('source_archive_id') for item in full['dashboard']['events']
                  if item['id'] in event_ids and item.get('source_archive_id')}
    source_ids.update(item.get('source_archive_id') for values in selected_results.values()
                      for item in values if item.get('source_archive_id'))
    selected_queues = {key: {**queue, 'items': [item for item in queue.get('items', [])
        if item.get('id') in affected or linked(item)]}
        for key, queue in full['review_queues'].items()}
    for queue in selected_queues.values():
        affected.update(item['id'] for item in queue['items'])
    return {'schema': 'psy-memory-dsh-delta/v1', 'store_id': store_id,
            'focus_id': focus_id, 'affected_ids': sorted(affected),
            'event_ids': sorted(event_ids), 'source_ids': sorted(source_ids),
            'patch': {
                **selected_results,
                'schema_modes': full['schema_modes'],
                'dashboard': {'events': [item for item in full['dashboard']['events']
                                         if item['id'] in event_ids]},
                'graph': {'nodes': selected_nodes,
                          'edges': [item for item in full['graph']['edges']
                                    if item['source_id'] in affected or item['target_id'] in affected]},
                'person_mentions': mentions, 'confirmed_people': people,
                'identity_candidates': candidates,
                'review_queues': selected_queues,
                'archive': {'source_archives': [item for item in full['archive']['source_archives']
                                                if item['id'] in source_ids]},
                'event_edit_at': {key: value for key, value in full['event_edit_at'].items()
                                  if key in event_ids},
                'current_memory_ids': [key for key in full['current_memory_ids'] if key in affected],
                'reviewable_memory_ids': [key for key in full['reviewable_memory_ids'] if key in affected],
            }}


def create_demo_server(runtime: Path, frame_origin: str, port: int = 0):
    from src.local_http import create_server
    from src.models import DialogueInsight
    from src.local_database import SQLiteMemoryStore
    from src.memory_store_versions import MemoryStoreVersionCatalog
    from src.safe01_migration import Safe01Migrator, Safe01ServiceGate

    frame_origin = validate_origin(frame_origin)
    database = prepare_database(runtime)
    # A DB-only backup can be unfenced, or it can retain complete fences while
    # omitting the catalog readiness/backup sidecars from its source install.
    # Both paths create a new verified backup for this isolated working copy.
    catalog = MemoryStoreVersionCatalog(SQLiteMemoryStore(database, initialize=False))
    gate = Safe01ServiceGate(catalog.manifest_path)
    if not gate.is_ready():
        migrator = Safe01Migrator(database, manifest_path=catalog.manifest_path)
        repair_known_schema = migrator.can_repair_known_dsh_schema()
        report = migrator.dry_run(allow_pending_manifest=True)
        if not repair_known_schema:
            report.require_valid()
        if any(not Path(store.database_path).resolve().is_relative_to(runtime.resolve())
               for store in report.stores):
            raise ValueError('DSH migration must stay inside the isolated runtime')
        with migrator.freeze_writes():
            if repair_known_schema:
                migrator.apply(backup_root=runtime / ('migration-repair-' + secrets.token_hex(8)),
                               repair_known_dsh_schema=True)
            elif report.stores and all(store.fence_status == 'installed'
                                     for store in report.stores):
                migrator.adopt_detached_copy(backup_root=runtime / 'migration-backup')
            else:
                migrator.apply(backup_root=runtime / 'migration-backup')
    server = create_server(database, host='127.0.0.1', port=port,
                           port_control_root=runtime / 'port')
    base_handler = server.RequestHandlerClass
    launch_token = secrets.token_urlsafe(32)
    session = secrets.token_urlsafe(32)
    ingest_token = secrets.token_urlsafe(32)
    from scripts.conversation_import_routes import PreviewCache, dispatch as import_dispatch
    import_previews = PreviewCache()
    cookie_name = f'PsyDSH{server.server_port}'
    user_id = 'prompt-eval-20261011-candidate'

    class Handler(base_handler):
        def send_header(self, keyword, value):
            # Keep the Port's separate session and CSRF check inside the native iframe.
            if (keyword.lower() == 'set-cookie'
                    and value.startswith('PsyMemoryPortSession=')
                    and frame_origin == 'dsh-desktop://harness'):
                value = value.replace('SameSite=Strict', 'SameSite=None; Secure; Partitioned')
            super().send_header(keyword, value)

        def log_message(self, format, *args):
            # Request paths can contain launch tokens or private query text.
            return

        def _allowed_host(self):
            return self.headers.get('Host', '') in {
                f'127.0.0.1:{server.server_port}', f'localhost:{server.server_port}'}

        def _authenticated(self):
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get('Cookie', ''))
            except Exception:
                return False
            item = cookie.get(cookie_name)
            return bool(item and secrets.compare_digest(item.value, session))

        def _host_authenticated(self):
            expected = 'Bearer ' + ingest_token
            return secrets.compare_digest(self.headers.get('Authorization', ''), expected)

        def _security_headers(self):
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            # Existing prototype uses inline style/scripts, including the bundled archive.
            self.send_header('Content-Security-Policy',
                "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                "connect-src 'self'; frame-src 'self'; font-src 'self' data:; "
                f"base-uri 'none'; object-src 'none'; frame-ancestors 'self' {frame_origin}")

        def do_GET(self):
            self._response_store_id = None
            if not self._allowed_host():
                self._json(403, {'error': 'Invalid local host'})
                return
            parsed = urlsplit(self.path)
            from scripts.dsh_write_routes import host_route, dispatch
            if host_route(parsed.path):
                if not self._host_authenticated():
                    self._json(401, {'error': 'Host authentication required'})
                else:
                    dispatch(self, user_id, post=False)
                return
            if parsed.path == '/healthz':
                self._json(200, {'status': 'ok'})
                return
            if parsed.path == '/dsh/start':
                token = parse_qs(parsed.query).get('token', [''])[0]
                if not secrets.compare_digest(token, launch_token):
                    self._json(403, {'error': 'Invalid launch token'})
                    return
                self.send_response(303)
                cookie_policy = ('SameSite=None; Secure; Partitioned'
                                 if frame_origin == 'dsh-desktop://harness'
                                 else 'SameSite=Lax')
                self.send_header('Set-Cookie', f'{cookie_name}={session}; HttpOnly; {cookie_policy}; Path=/')
                self.send_header('Location', '/demo/network-reference-replica.html?dataset=live&view=discovery')
                self._security_headers()
                self.end_headers()
                return
            if not self._authenticated():
                self._json(401, {'error': 'Open this workbench from DSH'})
                return
            if parsed.path == '/':
                # The black-star workbench is the single DSH entry.  Do not
                # expose the legacy full page as a second settings/extraction
                # implementation with a different authorization surface.
                self.send_response(303)
                self.send_header('Location', '/demo/network-reference-replica.html?dataset=live&view=discovery')
                self._security_headers()
                self.end_headers()
                return
            if dispatch(self, user_id, post=False):
                return
            if import_dispatch(self, user_id, import_previews, post=False):
                return
            if parsed.path == '/__dsh/extraction-provenance':
                path = runtime / 'previews' / 'extraction-provenance.html'
                if not path.is_file():
                    self._json(404, {'error': '尚未生成提取结果对照快照'})
                    return
                body = path.read_bytes()
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self._security_headers()
                self.end_headers()
                self.wfile.write(body)
                return
            if parsed.path == '/__dsh/state-delta':
                try:
                    resolved = self._resolve_request(user_id, None)
                    if resolved is None:
                        return
                    focus_id = parse_qs(parsed.query).get('focus_id', [''])[0]
                    self._json(200, build_live_delta(
                        resolved.application, user_id, resolved.scope.store_id, focus_id))
                except ValueError as exc:
                    self._json(400, {'error': str(exc)})
                except Exception as exc:
                    self._json(500, {'error': str(exc)})
                return
            if parsed.path == '/__dsh/state':
                try:
                    resolved = self._resolve_request(user_id, None)
                    if resolved is None:
                        return
                    envelope = build_live_state(
                        resolved.application, user_id, resolved.scope.store_id,
                    )
                    envelope['extraction_provenance_available'] = (
                        runtime / 'previews' / 'extraction-provenance.html').is_file()
                    envelope['runtime_directory'] = str(runtime)
                    envelope['model_setup_required'] = (
                        not resolved.application.get_model_settings()['has_api_key'])
                    self._json(200, envelope)
                except Exception as exc:
                    self._json(500, {'error': str(exc)})
                return
            if parsed.path.startswith('/demo/'):
                path = (ROOT / unquote(parsed.path).lstrip('/')).resolve()
                stickers = ROOT / 'demo' / 'assets' / 'workbench-stickers'
                if path.suffix == '.png' and path.is_relative_to(stickers) and not path.is_file():
                    # Compact release archives may carry lossless WebP at the same asset stem.
                    compact = path.with_suffix('.webp').resolve()
                    if compact.is_relative_to(stickers):
                        path = compact
                if (not path.is_relative_to(ROOT / 'demo') or not path.is_file()
                        or any(p.startswith('.') for p in path.relative_to(ROOT).parts)):
                    self._json(404, {'error': 'Not found'})
                    return
                body = path.read_bytes()
                self.send_response(200)
                self.send_header('Content-Type', (mimetypes.guess_type(path.name)[0] or 'application/octet-stream'))
                self.send_header('Content-Length', str(len(body)))
                self._security_headers()
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()

        def do_POST(self):
            self._response_store_id = None
            from scripts.dsh_write_routes import host_route, dispatch
            path = urlsplit(self.path).path
            if host_route(path):
                if not self._allowed_host() or not self._host_authenticated():
                    self._json(403, {'error': 'Host authentication required'})
                else:
                    dispatch(self, user_id, post=True)
                return
            expected = f'http://{self.headers.get("Host", "")}'
            if (not self._allowed_host() or not self._authenticated()
                    or self.headers.get('Origin') != expected):
                self._json(403, {'error': 'Same-origin authenticated request required'})
                return
            if path == '/__dsh/test-model-connection':
                try:
                    payload = self._read_json()
                    resolved = self._resolve_request(user_id, payload.get('store_id'))
                    if resolved is not None:
                        self._json(200, resolved.application.test_model_connection(payload))
                except ValueError as exc:
                    self._json(400, {'message': str(exc)})
                return
            if dispatch(self, user_id, post=True):
                return
            if import_dispatch(self, user_id, import_previews, post=True):
                return
            super().do_POST()

    server.RequestHandlerClass = Handler
    from scripts.dsh_extraction_queue import DshExtractionQueue
    queue = DshExtractionQueue(server, user_id, gate)
    server.dsh_queue = queue
    previous_close = server.server_close

    def close_with_queue():
        queue.close()
        previous_close()

    server.server_close = close_with_queue
    origin = f'http://127.0.0.1:{server.server_port}'
    return server, {'origin': origin, 'url': f'{origin}/dsh/start?token={launch_token}',
                    'ingest_token': ingest_token}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--runtime-dir', type=Path, required=True)
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--frame-origin', required=True)
    args = parser.parse_args()
    runtime = args.runtime_dir.resolve()
    runtime.mkdir(parents=True, exist_ok=True)
    settings_pointer = runtime / 'model-settings.json'
    if settings_pointer.is_file():
        setting = json.loads(settings_pointer.read_text(encoding='utf-8'))
        env_file = Path(setting['env_file'])
        if not env_file.is_absolute() or not env_file.parent.is_dir():
            raise ValueError('模型配置文件路径必须是存在目录中的绝对路径')
    else:
        env_file = ROOT / '.env' if (ROOT / '.env').is_file() else runtime / 'model.env'
    os.environ['PSY_MODEL_CONFIG_FILE'] = str(env_file)
    server, ready = create_demo_server(args.runtime_dir.resolve(), args.frame_origin, args.port)
    print('PSYMEMORY_DSH_READY ' + json.dumps(ready), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
