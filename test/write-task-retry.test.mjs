import assert from 'node:assert/strict'
import test from 'node:test'
import { WriteTaskRetryCoordinator } from '../dsh/write-task-retry.js'

function user(seq, text, source = 'user') {
  return {
    type: 'user/message', seq,
    data: { source: { kind: source }, content: [{ type: 'text', text }] },
  }
}

function session(events) {
  return { id: 'session-one', snapshotEvents: () => events }
}

function runtime({ storeId = 'store-one', retryable = true, taskId = 'task-one' } = {}) {
  const retries = []
  return {
    retries,
    async getOrganizeConfig() { return { store_id: storeId } },
    async getWriteTask() {
      return { store_id: storeId, task: { id: taskId, status: 'failed', retryable } }
    },
    async retryWriteTask(id, store, payload) {
      retries.push([id, store, payload])
      return { store_id: store, task: { id, status: 'extracting', retryable: false } }
    },
  }
}

test('status provides actionable guidance only for a fresh retryable task', async () => {
  const adapter = runtime()
  const coordinator = new WriteTaskRetryCoordinator(adapter)
  const value = await coordinator.status(session([]), 'task-one', 'store-one')
  assert.match(value.retry_guidance, /No fixed user phrase/)
  assert.equal('retry_command' in value, false)

  const settled = await new WriteTaskRetryCoordinator(runtime({ retryable: false }))
    .status(session([]), 'task-one', 'store-one')
  assert.equal('retry_guidance' in settled, false)
})

test('retry accepts natural conversation while checking task identity and direct user context', async () => {
  const adapter = runtime()
  const coordinator = new WriteTaskRetryCoordinator(adapter)
  await assert.rejects(
    coordinator.retry(session([user(1, '重试任务 task-one'), user(2, '好的', 'runtime-context')]), 'task-two', 'store-one'),
    /different write task/,
  )
  const result = await coordinator.retry(
    session([user(1, '模型配置好了，继续吧')]), 'task-one', 'store-one',
  )
  assert.equal(result.task.status, 'extracting')
  assert.equal(adapter.retries.length, 1)
  assert.equal(adapter.retries[0][2].user_event_seq, 1)
  assert.match(adapter.retries[0][2].idempotency_key, /^dsh-retry:[a-f0-9]{64}$/)
  await assert.rejects(coordinator.retry(session([]), 'task-one', 'store-one'), /live user/)
})

test('retry rechecks active store, task identity, and current retryability', async () => {
  await assert.rejects(
    new WriteTaskRetryCoordinator(runtime({ storeId: 'store-two' }))
      .retry(session([user(1, '重试任务 task-one')]), 'task-one', 'store-one'),
    /active memory store/,
  )
  await assert.rejects(
    new WriteTaskRetryCoordinator(runtime({ taskId: 'task-two' }))
      .retry(session([user(1, '重试任务 task-one')]), 'task-one', 'store-one'),
    /different write task/,
  )
  await assert.rejects(
    new WriteTaskRetryCoordinator(runtime({ retryable: false }))
      .retry(session([user(1, '重试任务 task-one')]), 'task-one', 'store-one'),
    /not retryable/,
  )
})

test('natural retraction accepts a different conversation in the same authorized store', async () => {
  const adapter = runtime()
  const retractions = []
  adapter.getWriteTask = async () => ({ store_id: 'store-one', task: {
    id: 'task-one', conversation_id: 'session-one', through_seq: 3, retryable: false,
  } })
  adapter.retractWriteTask = async (id, store, payload) => {
    retractions.push([id, store, payload])
    return { retracted: true }
  }
  const coordinator = new WriteTaskRetryCoordinator(adapter)
  await assert.rejects(coordinator.retract(session([]), 'task-one', 'store-one'), /real user/)
  await coordinator.retract({ id: 'other', snapshotEvents: () => [user(0, '删掉')] }, 'task-one', 'store-one')
  assert.equal((await coordinator.retract(session([user(4, '这个理解不对，清掉吧')]), 'task-one', 'store-one')).retracted, true)
  assert.equal(retractions.length, 2)
  assert.match(retractions[0][2].idempotency_key, /^dsh-retract:[a-f0-9]{64}$/)
})
