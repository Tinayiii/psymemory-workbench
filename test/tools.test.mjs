import assert from 'node:assert/strict'
import test from 'node:test'
import { registerWriteTools } from '../dsh/tools.js'

function harness() {
  const definitions = new Map()
  const session = { id: 'session-one' }
  const ctx = {
    sessions: { get: id => id === session.id ? session : undefined },
    tools: {
      register(definition) {
        definitions.set(definition.name, definition)
        return () => definitions.delete(definition.name)
      },
    },
  }
  const calls = []
  const runtime = {
    async getPersonNamePolicy() { return {forbid_person_name_outbound: false} },
    async adjustReadAuthorization(payload) {
      calls.push(['authorization', payload])
      return { status: 'applied', grants: payload.grants }
    },
  }
  const coordinator = {
    listUserMessages(selected, input) {
      calls.push(['list', selected, input])
      return [{ event_seq: 4, text: 'message' }]
    },
    async saveExplicit(selected, input) {
      calls.push(['save', selected, input])
      return { status: 'completed' }
    },
    async organizeManually(selected, input) {
      calls.push(['organize', selected, input])
      return { status: 'completed' }
    },
  }
  const coordinatorWithRuntime = Object.assign({runtime}, coordinator)
  const retryCoordinator = {
    async status(selected, taskId, storeId) {
      calls.push(['status', selected, taskId, storeId])
      return { status: 'completed', task_id: taskId, store_id: storeId }
    },
    async retry(selected, taskId, storeId) {
      calls.push(['retry', selected, taskId, storeId])
      return { status: 'extracting', task_id: taskId, store_id: storeId }
    },
  }
  const reviewCoordinator = {
    async present(selected, candidateId) {
      calls.push(['present', selected, candidateId])
      return { review_code: 'PM-ABCD1234' }
    },
    async apply(selected, reviewCode) {
      calls.push(['review', selected, reviewCode])
      return { status: 'reviewed' }
    },
  }
  const dispose = registerWriteTools(ctx, coordinatorWithRuntime, reviewCoordinator, retryCoordinator)
  return { calls, definitions, dispose, session }
}

test('registers native DSH write tools without adding write methods to the Port MCP', async () => {
  const value = harness()
  assert.deepEqual([...value.definitions.keys()], [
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
  ])
  await value.definitions.get('psy_memory_list_user_messages').execute({}, { agent: { id: 'session-one' } })
  await value.definitions.get('psy_memory_adjust_read_authorization').execute({
    instruction: '允许读取事件记忆和人物记忆', store_id: 'store-one',
    grants: {events: true, people: true, basic_facts: false, answers: false, resources: false, insights: true, patterns: 'off'},
  }, { agent: { id: 'session-one' } })
  await value.definitions.get('psy_memory_save_user_messages').execute({
    event_seqs: [2, 4], consent_event_seq: 4,
  }, { agent: { id: 'session-one' } })
  await value.definitions.get('psy_memory_organize_conversation').execute({
    request_event_seq: 6, excluded_event_seqs: [],
  }, { agent: { id: 'session-one' } })
  await value.definitions.get('psy_memory_write_task_status').execute({
    task_id: 'task-one', store_id: 'store-one',
  }, { agent: { id: 'session-one' } })
  await value.definitions.get('psy_memory_retry_write_task').execute({
    task_id: 'task-one', store_id: 'store-one',
  }, { agent: { id: 'session-one' } })
  assert.deepEqual(value.calls, [
    ['list', value.session, { limit: 100, beforeSeq: undefined }],
    ['authorization', {
      instruction: '允许读取事件记忆和人物记忆', store_id: 'store-one', connection_id: undefined,
      grants: {events: true, people: true, basic_facts: false, answers: false, resources: false, insights: true, patterns: 'off'},
      sensitive: undefined, apply: true,
    }],
    ['save', value.session, { eventSeqs: [2, 4], consentEventSeq: 4, sourceOnly: false, occurredAt: undefined }],
    ['organize', value.session, { requestEventSeq: 6, excludedEventSeqs: [] }],
    ['status', value.session, 'task-one', 'store-one'],
    ['retry', value.session, 'task-one', 'store-one'],
  ])
  value.dispose()
  assert.equal(value.definitions.size, 0)
})

test('write tools refuse calls without a live authoritative DSH session', async () => {
  const value = harness()
  await assert.rejects(value.definitions.get('psy_memory_save_user_messages').execute({
    event_seqs: [1], consent_event_seq: 1,
  }, { agent: { id: 'missing' } }), /live DSH conversation/)
  await assert.rejects(value.definitions.get('psy_memory_organize_conversation').execute({
    request_event_seq: 1, excluded_event_seqs: [],
  }, {}), /live DSH conversation/)
  await assert.rejects(value.definitions.get('psy_memory_write_task_status').execute({
    task_id: 'task-one', store_id: 'store-one',
  }, {}), /live DSH conversation/)
  await assert.rejects(value.definitions.get('psy_memory_retry_write_task').execute({
    task_id: 'task-one', store_id: 'store-one',
  }, {}), /live DSH conversation/)
})

test('correction is original-source based and no review code tool is registered', () => {
  const {definitions} = harness()
  assert.equal(definitions.has('psy_memory_present_candidate'), false)
  assert.equal(definitions.has('psy_memory_apply_candidate_review'), false)
  assert.ok(definitions.has('psy_memory_read_source'))
  assert.ok(definitions.has('psy_memory_correct_source'))
})
