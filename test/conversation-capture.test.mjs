import assert from 'node:assert/strict'
import test from 'node:test'
import {
  ConversationCaptureCoordinator,
  authoritativeUserSegments,
} from '../dsh/conversation-capture.js'

function user(seq, text, source = 'user') {
  return {
    type: 'user/message', seq, time: seq,
    data: { role: 'user', source: { kind: source }, content: [{ type: 'text', text }] },
  }
}

function boundary(type, seq, turn) {
  return { type, seq, time: seq, data: { turn, ...(type === 'turn/end' ? { reason: { kind: 'completed' } } : {}) } }
}

function fakeSession(events, createdAt = 200) {
  return {
    id: 'session-one',
    header: { id: 'session-one', createdAt, isSeeded: false },
    snapshotEvents(from = 0, to = events.length) { return events.slice(from, to) },
  }
}

function fakeRuntime(config = { enabled: true, generation: 3, enabled_at_ms: 100 }) {
  const captures = []
  const statusCalls = []
  return {
    captures,
    statusCalls,
    async getOrganizeConfig() { return config },
    async submitConversationCapture(payload) {
      captures.push(payload)
      const id = `task-${captures.length}`
      return payload.mode === 'explicit_save'
        ? { store_id: 'store-one', source: { id: `source-${id}` }, task: { id, status: 'source_saved', extract: false } }
        : { store_id: 'store-one', source: { id: `source-${id}` }, task: { id, status: 'extracting', extract: true } }
    },
    async getWriteTask(taskId, storeId) {
      statusCalls.push([taskId, storeId])
      return { store_id: storeId, task: { id: taskId, status: 'candidates_ready', extract: true } }
    },
  }
}

test('exact selection excludes non-user and injected messages without keyword heuristics', async () => {
  const events = [user(0, '不要记录是我常说的一句话'), user(1, 'injected', 'runtime-context'),
    {type: 'assistant/message', seq: 2, data: {content: [{type: 'text', text: 'invented'}]}}]
  assert.deepEqual(authoritativeUserSegments(events), [{event_seq: 0, block_index: 0, text: '不要记录是我常说的一句话'}])
  const coordinator = new ConversationCaptureCoordinator(fakeRuntime())
  await assert.rejects(coordinator.saveExplicit(fakeSession(events), {eventSeqs: [1]}))
})

test('source is saved verbatim and extraction success is polled before returning', async () => {
  const backend = fakeRuntime()
  const coordinator = new ConversationCaptureCoordinator(backend, {wait: async () => {}})
  const result = await coordinator.saveExplicit(fakeSession([user(0, '  我喜欢陶艺  ')]), {eventSeqs: [0]})
  assert.equal(result.task.status, 'candidates_ready')
  assert.equal(backend.captures[0].source_segments[0].text, '  我喜欢陶艺  ')
  assert.equal(backend.statusCalls.length, 1)
})

test('one saved event carries its stated occurrence date', async () => {
  const backend = fakeRuntime()
  const coordinator = new ConversationCaptureCoordinator(backend, {maxPolls: 0})
  await coordinator.saveExplicit(fakeSession([user(0, '2020年5月17日见了欣妍')]),
    {eventSeqs: [0], occurredAt: '2020-05-17'})
  assert.equal(backend.captures[0].occurred_at, '2020-05-17')
  await assert.rejects(coordinator.saveExplicit(fakeSession([user(0, '事件一'), user(1, '事件二')]),
    {eventSeqs: [0, 1], occurredAt: '2020-05-17'}), /only when saving one user message/)
})

test('a saved message falls back to its own write time', async () => {
  const backend = fakeRuntime()
  const coordinator = new ConversationCaptureCoordinator(backend, {maxPolls: 0})
  const event = user(0, '那天见了朋友')
  event.time = Date.parse('2026-11-30T09:10:11Z')
  await coordinator.saveExplicit(fakeSession([event], Date.parse('2026-01-01T00:00:00Z')),
    {eventSeqs: [0]})
  assert.equal(backend.captures[0].source_written_at, '2026-11-30T09:10:11.000Z')
  assert.equal(backend.captures[0].occurred_at, undefined)
})

test('pending extraction explicitly tells the model to poll and report actual results', async () => {
  const backend = fakeRuntime()
  backend.getWriteTask = async () => ({store_id: 'store-one', task: {id: 'task-one', status: 'extracting'}})
  const coordinator = new ConversationCaptureCoordinator(backend, {maxPolls: 0})
  const result = await coordinator.saveExplicit(fakeSession([user(0, '我是小熊')]), {eventSeqs: [0]})
  assert.equal(result.pending, true)
  assert.match(result.next_action, /status/)
})

test('pagination reaches early messages in a long conversation', () => {
  const events = Array.from({length: 150}, (_, i) => user(i, `message-${i}`))
  const capture = new ConversationCaptureCoordinator(fakeRuntime())
  assert.equal(capture.listUserMessages(fakeSession(events), {limit: 100})[0].event_seq, 50)
  assert.equal(capture.listUserMessages(fakeSession(events), {limit: 100, beforeSeq: 50})[0].event_seq, 0)
})
