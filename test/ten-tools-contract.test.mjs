import assert from 'node:assert/strict'
import test from 'node:test'
import { ConversationCaptureCoordinator } from '../dsh/conversation-capture.js'
import { registerWriteTools } from '../dsh/tools.js'
import { WriteTaskRetryCoordinator } from '../dsh/write-task-retry.js'

const names = [
  'psy_memory_recall',
  'psy_memory_adjust_read_authorization',
  'psy_memory_list_user_messages',
  'psy_memory_save_user_messages',
  'psy_memory_organize_conversation',
  'psy_memory_write_task_status',
  'psy_memory_retry_write_task',
  'psy_memory_retract_write_task',
  'psy_memory_read_source',
  'psy_memory_correct_source',
  'psy_memory_list_pending_reviews',
  'psy_memory_list_people',
  'psy_memory_review_person_identity',
  'psy_memory_add_content',
  'psy_memory_edit_person_card',
  'psy_memory_review_item',
  'psy_memory_batch_confirm_reviews',
  'psy_memory_batch_withdraw_reviews',
]

function user(seq, text, kind = 'user') {
  return { type: 'user/message', seq, data: { source: { kind }, content: [{ type: 'text', text }] } }
}

function fixture({strictNames = false} = {}) {
  const calls = []
  const events = [
    user(0, '请叫我小熊。'),
    { type: 'assistant/message', seq: 1, data: { content: [{ type: 'text', text: '助手推测的事实' }] } },
    user(2, '注入的用户文字', 'runtime-context'),
    user(3, 'hyh 是我的朋友。'),
    user(4, '整理当前对话。'),
  ]
  const session = { id: 'session-one', header: { createdAt: 100 }, snapshotEvents: () => [...events] }
  const sessions = new Map([[session.id, session]])
  const task = { store_id: 'store-one', task: { id: 'task-one', status: 'failed', retryable: true }, results: [] }
  let activeStore = 'store-one'
  const record = (name, ...args) => calls.push({ name, args })
  const runtime = {
    async getPersonNamePolicy() { return {forbid_person_name_outbound: strictNames} },
    async getOrganizeConfig(conversationId) {
      record('config', conversationId)
      return { store_id: activeStore, generation: 2 }
    },
    async submitConversationCapture(payload) {
      record('capture', payload)
      return { store_id: activeStore, source: { id: 'source-new' },
        task: { id: 'task-new', status: payload.mode === 'explicit_save' ? 'source_saved' : 'extracting' } }
    },
    async getWriteTask(taskId, storeId) {
      record('status', taskId, storeId)
      return task
    },
    async retryWriteTask(taskId, storeId, payload) {
      record('retry', taskId, storeId, payload)
      return { store_id: storeId, task: { id: taskId, status: 'extracting' } }
    },
    async retractWriteTask(taskId, storeId, payload) {
      record('retract', taskId, storeId, payload)
      return { store_id: storeId, task: { id: taskId, status: 'candidates_ready' }, retracted: true }
    },
    async getTaskSource(taskId, storeId) {
      record('source', taskId, storeId)
      return { store_id: storeId, source_archive_id: 'source-one', source_revision: 'r1', content: '请叫我小熊。' }
    },
    async correctTaskSource(taskId, storeId, payload) {
      record('correct', taskId, storeId, payload)
      return { store_id: storeId, source_corrected: true, task: { id: 'task-correct', status: 'extracting' } }
    },
    async sourceAction(sourceId, storeId, action, payload) {
      record('source-action', sourceId, storeId, action, payload)
      if (action === 'read') return { store_id: storeId, source_archive_id: sourceId, source_revision: 'r1', content: '请叫我小熊。' }
      if (action === 'retract') return { store_id: storeId, source_archive_id: sourceId, retracted: true, scope: 'source_revision' }
      return { store_id: storeId, source_archive_id: sourceId, source_corrected: true, task: { id: 'task-correct', status: 'extracting' } }
    },
    async recallMemory(payload) {
      record('recall', payload)
      return { store_id: payload.store_id, connection_id: 'connection-one', items: [] }
    },
    async adjustReadAuthorization(payload) {
      record('authorization', payload)
      return { connection_id: 'connection-one', status: payload.apply ? 'applied' : 'preview', grants: payload.grants }
    },
    async listPendingReviews(storeId, options) {
      record('pending', storeId, options)
      return {store_id: storeId, items: [{id: 'event-one', revision: 'r1'}], has_more: false}
    },
    async listPeopleCards(storeId, options) {
      record('people', storeId, options)
      return {store_id: storeId, items: [{id: 'person-one', card_revision: 2, card: {canonical_name: strictNames ? '[人物]' : 'hyh'}}]}
    },
    async reviewPersonIdentity(storeId, payload) {
      record('identity-review', storeId, payload)
      return {store_id: storeId, id: payload.id, status: 'applied'}
    },
    async batchReview(storeId, payload) {
      record('batch', storeId, payload)
      return {store_id: storeId, items: payload.items.map(item => ({id: item.id, status: 'applied'}))}
    },
    async reviewItem(storeId, payload) {
      record('item-review', storeId, payload)
      return {store_id: storeId, id: payload.id, receipt: {status: 'applied'}}
    },
    async createManualMemory(storeId, payload) {
      record('manual-memory', storeId, payload)
      return {store_id: storeId, id: 'memory-new', verification_status: 'user_confirmed'}
    },
    async editPersonCard(storeId, payload) {
      record('person-card', storeId, payload)
      return {store_id: storeId, id: payload.person_id, card_revision: 1}
    },
  }
  const capture = new ConversationCaptureCoordinator(runtime, { maxPolls: 0 })
  const retries = new WriteTaskRetryCoordinator(runtime)
  const definitions = new Map()
  const ctx = {
    sessions: { get: id => sessions.get(id) },
    tools: { register(definition) {
      definitions.set(definition.name, definition)
      return () => definitions.delete(definition.name)
    } },
  }
  const dispose = registerWriteTools(ctx, capture, null, retries)
  const invoke = (name, args = {}, sessionId = session.id) => {
    const definition = definitions.get(name)
    assert.ok(definition, `tool ${name} must be registered`)
    return definition.execute(args, { agent: { id: sessionId } })
  }
  return { calls, events, sessions, task, definitions, invoke, dispose,
    setActiveStore: value => { activeStore = value }, runtime }
}

const callsOf = (value, name) => value.calls.filter(call => call.name === name)

test('the public registry exposes eighteen distinct, renderable tools', () => {
  const value = fixture()
  assert.deepEqual([...value.definitions.keys()], names)
  for (const name of names) {
    const definition = value.definitions.get(name)
    assert.ok(definition.description.length > 30, `${name} needs model-facing guidance`)
    assert.equal(definition.parameters.type, 'object')
    assert.deepEqual(definition.output.render({}, { status: 'fixture' }), [
      { type: 'text', text: JSON.stringify({ status: 'fixture' }, null, 2) },
    ])
  }
  value.dispose()
  assert.equal(value.definitions.size, 0)
})

test('the published tool schemas expose selectable retrieval and review limits', async () => {
  const value = fixture()
  const recall = value.definitions.get('psy_memory_recall').parameters.properties
  assert.deepEqual(recall.retrieval_mode.enum, ['auto', 'direct', 'related'])
  assert.deepEqual(recall.max_hops.enum, [1, 2, 3, 4])
  assert.deepEqual(recall.limit.enum, [1, 2, 3, 4, 5])
  const messages = value.definitions.get('psy_memory_list_user_messages').parameters.properties
  assert.deepEqual(messages.limit.enum, [...Array.from({length: 10}, (_, index) => index + 1), 20, 30, 50, 100, 200, 500, 1000])
  const authorization = value.definitions.get('psy_memory_adjust_read_authorization')
  assert.ok(!('sensitive' in authorization.parameters.properties.grants.properties))
  assert.equal(authorization.parameters.properties.sensitive.type, 'boolean')
  assert.match(authorization.description, /top-level sensitive/)
  assert.deepEqual(value.definitions.get('psy_memory_list_pending_reviews').parameters.properties.limit.enum,
    Array.from({length: 30}, (_, index) => index + 1))
  await assert.rejects(value.invoke('psy_memory_recall', {retrieval_mode: 'all'}), /invalid arguments/)
  await assert.rejects(value.invoke('psy_memory_list_pending_reviews', {limit: 31}), /invalid arguments/)
  await assert.rejects(value.invoke('psy_memory_list_user_messages', {limit: 11}), /invalid arguments/)
  await assert.rejects(value.invoke('psy_memory_save_user_messages', {event_seqs: []}), {name: 'ToolArgsError'})
  await assert.rejects(value.invoke('psy_memory_batch_confirm_reviews', {store_id: 'store-one', items: Array.from({length: 31}, (_, index) => ({id: `item-${index}`, revision: 'r1'}))}), {name: 'ToolArgsError'})
  value.dispose()
})

test('all eighteen tools reject a missing live DSH conversation before touching the runtime', async () => {
  const value = fixture()
  const args = [
    {},
    { instruction: '开放事件记忆', store_id: 'store-one', grants: { events: true } },
    {},
    { event_seqs: [0] },
    { excluded_event_seqs: [] },
    { task_id: 'task-one', store_id: 'store-one' },
    { task_id: 'task-one', store_id: 'store-one' },
    { task_id: 'task-one', store_id: 'store-one' },
    { task_id: 'task-one', store_id: 'store-one' },
    { task_id: 'task-one', store_id: 'store-one', source_revision: 'r1', content: '请叫我小熊。' },
    {},
    {},
    {store_id: 'store-one', id: 'candidate-one', revision: 'r1', action: 'create_person'},
    {kind: 'person', content: '小熊', source_event_seq: 0, source_quote: '小熊', provenance: 'user_statement'},
    {person_id: 'person-one', patch: {canonical_name: '小熊'}, source_event_seq: 0, source_quote: '小熊', expected_card_revision: 0},
    {store_id: 'store-one', id: 'event-one', revision: 'r1', action: 'confirm'},
    {store_id: 'store-one', items: [{id: 'event-one', revision: 'r1'}]},
    {store_id: 'store-one', items: [{id: 'event-one', revision: 'r1'}]},
  ]
  for (let index = 0; index < names.length; index += 1) {
    await assert.rejects(value.invoke(names[index], args[index], 'missing'), /live DSH conversation/, names[index])
  }
  assert.equal(value.calls.length, 0)
})

test('tool parameter schemas reject malformed calls before any runtime action', async () => {
  const value = fixture()
  const invalid = [
    ['psy_memory_recall', { focus: 7 }],
    ['psy_memory_adjust_read_authorization', { instruction: '开放事件', store_id: 'store-one' }],
    ['psy_memory_list_user_messages', { limit: '100' }],
    ['psy_memory_save_user_messages', { event_seqs: '0' }],
    ['psy_memory_organize_conversation', {}],
    ['psy_memory_write_task_status', { task_id: 'task-one' }],
    ['psy_memory_retry_write_task', { store_id: 'store-one' }],
    ['psy_memory_retract_write_task', { task_id: 'task-one' }],
    ['psy_memory_read_source', { task_id: 'task-one' }],
    ['psy_memory_correct_source', { task_id: 'task-one', store_id: 'store-one', source_revision: 'r1' }],
    ['psy_memory_list_pending_reviews', {limit: 'thirty'}],
    ['psy_memory_list_people', {offset: -1}],
    ['psy_memory_review_person_identity', {store_id: 'store-one', id: 'candidate-one', revision: 'r1'}],
    ['psy_memory_add_content', {kind: 'person', source_event_seq: 0}],
    ['psy_memory_edit_person_card', {person_id: 'person-one', source_event_seq: 0}],
    ['psy_memory_review_item', {store_id: 'store-one', id: 'event-one', revision: 'r1'}],
    ['psy_memory_batch_confirm_reviews', {store_id: 'store-one'}],
    ['psy_memory_batch_withdraw_reviews', {items: []}],
  ]
  for (const [name, args] of invalid) await assert.rejects(value.invoke(name, args), { name: 'ToolArgsError' }, name)
  assert.equal(value.calls.length, 0)
})

test('recall binds the active store and preserves query, focus, evidence and connection', async () => {
  const value = fixture()
  const result = await value.invoke('psy_memory_recall', {
    query: 'hyh', focus: 'person', evidence_ref: 'evidence-one', connection_id: 'connection-one',
  })
  assert.equal(result.connection_id, 'connection-one')
  assert.deepEqual(callsOf(value, 'recall')[0].args[0], {
    query: 'hyh', focus: 'person', evidence_ref: 'evidence-one', connection_id: 'connection-one', store_id: 'store-one',
  })
})

test('person list uses the active store and selected read connection', async () => {
  const value = fixture()
  const result = await value.invoke('psy_memory_list_people', {limit: 5, offset: 10, connection_id: 'connection-one'})
  assert.equal(result.items[0].card_revision, 2)
  assert.deepEqual(callsOf(value, 'people')[0].args, ['store-one',
    {limit: 5, offset: 10, connection_id: 'connection-one'}])
})

test('identity review binds candidate version and current user turn', async () => {
  const value = fixture()
  const input = {store_id: 'store-one', id: 'candidate-one', revision: 'r1', action: 'create_person'}
  assert.equal((await value.invoke('psy_memory_review_person_identity', input)).status, 'applied')
  const sent = callsOf(value, 'identity-review')[0]
  assert.equal(sent.args[0], 'store-one')
  assert.deepEqual(Object.fromEntries(Object.entries(sent.args[1]).filter(([key]) => key !== 'command_id')),
    {id: input.id, revision: input.revision, action: input.action,
      person_id: undefined, connection_id: undefined})
  assert.match(sent.args[1].command_id, /^dsh-identity:[a-f0-9]{64}$/)
  await assert.rejects(value.invoke('psy_memory_review_person_identity',
    {...input, action: 'link_existing'}), {name: 'ToolArgsError'})
})

test('authorization previews without applying and applies explicit sensitive access', async () => {
  const value = fixture()
  const args = { instruction: '只开放事件记忆', store_id: 'store-one', connection_id: 'connection-one',
    grants: { events: true, people: false, patterns: 'off' }, apply: false }
  assert.equal((await value.invoke('psy_memory_adjust_read_authorization', args)).status, 'preview')
  assert.deepEqual(callsOf(value, 'authorization')[0].args[0], { ...args, sensitive: undefined })
  assert.equal((await value.invoke('psy_memory_adjust_read_authorization', { ...args, apply: true, sensitive: true })).status, 'applied')
  assert.equal(callsOf(value, 'authorization')[1].args[0].sensitive, true)
  assert.equal((await value.invoke('psy_memory_adjust_read_authorization', {
    instruction: '允许读取敏感内容', store_id: 'store-one', sensitive: true,
  })).status, 'applied')
})

test('listing returns exact user messages with exclusive pagination', async () => {
  const value = fixture()
  assert.deepEqual((await value.invoke('psy_memory_list_user_messages')).items, [
    { event_seq: 0, text: '请叫我小熊。' },
    { event_seq: 3, text: 'hyh 是我的朋友。' },
    { event_seq: 4, text: '整理当前对话。' },
  ])
  assert.deepEqual((await value.invoke('psy_memory_list_user_messages', { limit: 1, before_seq: 4 })).items,
    [{ event_seq: 3, text: 'hyh 是我的朋友。' }])
  await assert.rejects(value.invoke('psy_memory_list_user_messages', { limit: 1001 }), /must be one of/)
  await assert.rejects(value.invoke('psy_memory_list_user_messages', { before_seq: -1 }), /nonnegative event sequence/)
})

test('strict person-name policy keeps exact user message text inside the host', async () => {
  const value = fixture({strictNames: true})
  const result = await value.invoke('psy_memory_list_user_messages')
  assert.deepEqual(result.items.map(item => item.event_seq), [0, 3, 4])
  assert.ok(result.items.every(item => !item.text.includes('小熊') && !item.text.includes('hyh')))
})

test('manual addition archives the selected user message at its write time', async () => {
  const value = fixture()
  value.events[3].time = Date.parse('2026-11-30T09:10:11Z')
  await value.invoke('psy_memory_add_content', {
    kind: 'person', content: 'hyh', source_event_seq: 3,
    source_quote: 'hyh 是我的朋友。', provenance: 'user_statement',
  })
  const payload = callsOf(value, 'manual-memory')[0].args[1]
  assert.equal(payload.message_written_at, '2026-11-30T09:10:11.000Z')
  assert.equal(payload.conversation_created_at, '1970-01-01T00:00:00.100Z')
})

test('saving selects only exact user text, while source_only does not start extraction', async () => {
  const value = fixture()
  const extracted = await value.invoke('psy_memory_save_user_messages', { event_seqs: [0, 3], consent_event_seq: 4 })
  assert.equal(extracted.submitted, true)
  assert.equal(extracted.pending, true)
  assert.deepEqual(callsOf(value, 'capture')[0].args[0].source_segments.map(segment => segment.text),
    ['请叫我小熊。', 'hyh 是我的朋友。'])
  assert.equal(callsOf(value, 'capture')[0].args[0].mode, 'save_and_extract')
  const archive = await value.invoke('psy_memory_save_user_messages', { event_seqs: [0], source_only: true })
  assert.equal(archive.task.status, 'source_saved')
  assert.equal(callsOf(value, 'capture')[1].args[0].mode, 'explicit_save')
  await assert.rejects(value.invoke('psy_memory_save_user_messages', { event_seqs: [1] }), /user-authored/)
  await assert.rejects(value.invoke('psy_memory_save_user_messages', { event_seqs: [2] }), /user-authored/)
  await assert.rejects(value.invoke('psy_memory_save_user_messages', { event_seqs: [0, 0] }), /invalid/)
  await assert.rejects(value.invoke('psy_memory_save_user_messages', { event_seqs: [0], consent_event_seq: 3 }), /latest direct user turn/)
  assert.equal(callsOf(value, 'capture').length, 2)
})

test('whole-conversation organization includes old facts and excludes selected control messages', async () => {
  const value = fixture()
  await value.invoke('psy_memory_organize_conversation', { excluded_event_seqs: [4] })
  assert.deepEqual(callsOf(value, 'capture')[0].args[0].source_segments.map(segment => segment.event_seq), [0, 3])
  await assert.rejects(value.invoke('psy_memory_organize_conversation', { excluded_event_seqs: [1] }), /exact user messages/)
  await assert.rejects(value.invoke('psy_memory_organize_conversation', { excluded_event_seqs: [4, 4] }), /exact user messages/)
  await assert.rejects(value.invoke('psy_memory_organize_conversation', { excluded_event_seqs: [], request_event_seq: 3 }), /latest user turn/)
  assert.equal(callsOf(value, 'capture').length, 1)
})

test('task status returns current results and blocks a different task or store', async () => {
  const value = fixture()
  value.task.results.push({ id: 'memory-one', type: 'basic_fact', content: '小熊', state: 'active' })
  const result = await value.invoke('psy_memory_write_task_status', { task_id: 'task-one', store_id: 'store-one' })
  assert.equal(result.results[0].id, 'memory-one')
  assert.match(result.retry_guidance, /retry/)
  await assert.rejects(value.invoke('psy_memory_write_task_status', { task_id: 'task-other', store_id: 'store-one' }), /different write task/)
  await assert.rejects(value.invoke('psy_memory_write_task_status', { task_id: 'task-one', store_id: 'store-other' }), /active memory store/)
  assert.equal(callsOf(value, 'status').length, 2)
})

test('retry checks fresh retryability and binds an idempotent user turn', async () => {
  const value = fixture()
  const args = { task_id: 'task-one', store_id: 'store-one' }
  assert.equal((await value.invoke('psy_memory_retry_write_task', args)).task.status, 'extracting')
  await value.invoke('psy_memory_retry_write_task', args)
  const attempts = callsOf(value, 'retry')
  assert.equal(attempts[0].args[2].user_event_seq, 4)
  assert.equal(attempts[0].args[2].idempotency_key, attempts[1].args[2].idempotency_key)
  value.task.task.retryable = false
  await assert.rejects(value.invoke('psy_memory_retry_write_task', args), /not retryable/)
  assert.equal(callsOf(value, 'retry').length, 2)
})

test('task-based read, correction and retraction preserve source revision and user binding', async () => {
  const value = fixture()
  const base = { task_id: 'task-one', store_id: 'store-one' }
  assert.equal((await value.invoke('psy_memory_read_source', base)).source_revision, 'r1')
  const corrected = await value.invoke('psy_memory_correct_source', { ...base, source_revision: 'r1', content: '请叫我小白熊。' })
  assert.equal(corrected.source_corrected, true)
  assert.equal(callsOf(value, 'correct')[0].args[2].content, '请叫我小白熊。')
  assert.match(callsOf(value, 'correct')[0].args[2].idempotency_key, /^dsh-correct:[a-f0-9]{64}$/)
  assert.equal((await value.invoke('psy_memory_retract_write_task', base)).retracted, true)
  assert.equal(callsOf(value, 'retract')[0].args[2].user_event_seq, 4)
  assert.match(callsOf(value, 'retract')[0].args[2].idempotency_key, /^dsh-retract:[a-f0-9]{64}$/)
})

test('source-based read, correction and retraction work in another conversation of the active store', async () => {
  const value = fixture()
  value.sessions.set('session-two', { id: 'session-two', snapshotEvents: () => [user(0, '把那条记忆改为小白熊。')] })
  const source = { source_archive_id: 'source-one', source_revision: 'r1', store_id: 'store-one' }
  assert.equal((await value.invoke('psy_memory_read_source', source, 'session-two')).content, '请叫我小熊。')
  assert.equal((await value.invoke('psy_memory_correct_source', { ...source, content: '请叫我小白熊。' }, 'session-two')).source_corrected, true)
  assert.equal((await value.invoke('psy_memory_retract_write_task', source, 'session-two')).scope, 'source_revision')
  const actions = callsOf(value, 'source-action')
  assert.deepEqual(actions.map(call => call.args[2]), ['read', 'correct', 'retract'])
  assert.equal(actions[1].args[3].source_revision, 'r1')
  assert.match(actions[2].args[3].idempotency_key, /^dsh-source:[a-f0-9]{64}$/)
  value.setActiveStore('store-two')
  await assert.rejects(value.invoke('psy_memory_read_source', source, 'session-two'), /active memory store/)
  assert.equal(callsOf(value, 'source-action').length, 3)
})

test('backend failure remains an error instead of becoming an empty recall result', async () => {
  const value = fixture()
  value.runtime.recallMemory = async () => { throw Object.assign(new Error('Memory Port denied'), { status: 403 }) }
  await assert.rejects(value.invoke('psy_memory_recall', { query: '小熊' }), error =>
    error.status === 403 && error.message === 'Memory Port denied')
})

test('pending pages and batch operations use the active store and stable user turn', async () => {
  const value = fixture()
  const page = await value.invoke('psy_memory_list_pending_reviews', {limit: 30})
  assert.equal(page.items[0].id, 'event-one')
  assert.equal(callsOf(value, 'pending')[0].args[0], 'store-one')
  const input = {store_id: 'store-one', connection_id: 'review-connection',
    items: [{id: 'event-one', revision: 'r1'}]}
  await value.invoke('psy_memory_batch_confirm_reviews', input)
  await value.invoke('psy_memory_batch_confirm_reviews', input)
  const batches = callsOf(value, 'batch')
  assert.equal(batches[0].args[1].action, 'confirm')
  assert.equal(batches[0].args[1].command_id, batches[1].args[1].command_id)
  await value.invoke('psy_memory_batch_withdraw_reviews', input)
  assert.equal(callsOf(value, 'batch')[2].args[1].action, 'withdraw')
  assert.equal(callsOf(value, 'batch')[2].args[1].connection_id, 'review-connection')
  const target = {store_id: 'store-one', connection_id: 'review-connection',
    id: 'emotion-chain:event-one:0', revision: 'r1', action: 'withdraw'}
  await value.invoke('psy_memory_review_item', target)
  assert.equal(callsOf(value, 'item-review')[0].args[1].connection_id, 'review-connection')
  assert.equal(callsOf(value, 'item-review')[0].args[1].id, target.id)
  value.setActiveStore('store-two')
  await assert.rejects(value.invoke('psy_memory_batch_confirm_reviews', input), /重新查询/)
})
