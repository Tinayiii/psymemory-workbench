import assert from 'node:assert/strict'
import test from 'node:test'
import { CandidateReviewCoordinator, parseReviewCommand } from '../dsh/candidate-review.js'

function user(seq, text) {
  return {
    type: 'user/message', seq, time: seq,
    data: { role: 'user', source: { kind: 'user' }, content: [{ type: 'text', text }] },
  }
}

function session(events) {
  return { id: 'session-one', snapshotEvents: () => [...events] }
}

function runtime() {
  const reviews = []
  let activeStore = 'store-one'
  const value = {
    store_id: 'store-one',
    candidate_id: 'candidate-one',
    expected_updated_at: '2026-11-14T00:00:00+00:00',
    proposal: '我在冲突中会先压下自己的需要。',
  }
  return {
    value,
    reviews,
    get activeStore() { return activeStore },
    set activeStore(value) { activeStore = value },
    async getOrganizeConfig() { return { store_id: activeStore } },
    async getReviewCandidate() { return { ...value } },
    async reviewCandidate(candidateId, payload) {
      reviews.push([candidateId, payload])
      return { status: 'reviewed', candidate_id: candidateId, store_id: payload.store_id }
    },
  }
}

test('parses only exact candidate-bound review commands', () => {
  assert.deepEqual(parseReviewCommand('确认 PM-ABCD1234', 'PM-ABCD1234'), { action: 'confirm' })
  assert.deepEqual(parseReviewCommand('拒绝 PM-ABCD1234', 'PM-ABCD1234'), { action: 'reject' })
  assert.deepEqual(parseReviewCommand('修正 PM-ABCD1234 为：新的完整表述', 'PM-ABCD1234'), {
    action: 'correct', editedClaim: '新的完整表述',
  })
  assert.equal(parseReviewCommand('是的', 'PM-ABCD1234'), null)
  assert.equal(parseReviewCommand('确认 PM-ABCD1234\n拒绝 PM-ABCD1234', 'PM-ABCD1234'), null)
  assert.equal(parseReviewCommand('修正 PM-ABCD1234 为：', 'PM-ABCD1234'), null)
})

test('binds review to a new latest authoritative user command and the presented store/version', async () => {
  const events = [user(0, '请给我看候选')]
  const adapter = runtime()
  const coordinator = new CandidateReviewCoordinator(adapter, {
    createCode: () => 'PM-ABCD1234', clock: () => 1000,
  })
  const presented = await coordinator.present(session(events), 'candidate-one')
  assert.equal(presented.review_code, 'PM-ABCD1234')
  assert.equal(presented.candidate_version, adapter.value.expected_updated_at)

  events.push(user(1, '是的'))
  await assert.rejects(coordinator.apply(session(events), 'PM-ABCD1234'), /Interpret the user correction/)
  events.push(user(2, '确认 PM-ABCD1234'))
  await coordinator.apply(session(events), 'PM-ABCD1234')
  assert.equal(adapter.reviews.length, 1)
  assert.equal(adapter.reviews[0][0], 'candidate-one')
  assert.equal(adapter.reviews[0][1].store_id, 'store-one')
  assert.equal(adapter.reviews[0][1].action, 'confirm')
  assert.equal(adapter.reviews[0][1].expected_updated_at, adapter.value.expected_updated_at)
  await assert.rejects(coordinator.apply(session(events), 'PM-ABCD1234'), /missing, expired/)
})

test('rejects expired and stale candidate challenges before write', async () => {
  const events = [user(0, '查看候选')]
  const adapter = runtime()
  let now = 0
  const coordinator = new CandidateReviewCoordinator(adapter, {
    createCode: () => 'PM-STALE123', clock: () => now, ttlMs: 100,
  })
  await coordinator.present(session(events), 'candidate-one')
  events.push(user(1, '确认 PM-STALE123'))
  adapter.value.expected_updated_at = '2026-11-14T00:01:00+00:00'
  await assert.rejects(coordinator.apply(session(events), 'PM-STALE123'), /changed after presentation/)
  assert.equal(adapter.reviews.length, 0)

  const fresh = new CandidateReviewCoordinator(adapter, {
    createCode: () => 'PM-EXPIRE12', clock: () => now, ttlMs: 100,
  })
  await fresh.present(session(events), 'candidate-one')
  now = 101
  events.push(user(2, '确认 PM-EXPIRE12'))
  await assert.rejects(fresh.apply(session(events), 'PM-EXPIRE12'), /missing, expired/)
  assert.equal(adapter.reviews.length, 0)
})

test('derives correction text from the user event rather than tool arguments', async () => {
  const events = [user(0, '查看候选')]
  const adapter = runtime()
  const coordinator = new CandidateReviewCoordinator(adapter, {
    createCode: () => 'PM-CORRECT1', clock: () => 1000,
  })
  await coordinator.present(session(events), 'candidate-one')
  events.push(user(1, '修正 PM-CORRECT1 为：我会先停下来确认自己的需要。'))
  await coordinator.apply(session(events), 'PM-CORRECT1')
  assert.equal(adapter.reviews[0][1].action, 'correct')
  assert.equal(adapter.reviews[0][1].edited_claim, '我会先停下来确认自己的需要。')
})

test('rejects review when the active store changes after presentation', async () => {
  const events = [user(0, '查看候选')]
  const adapter = runtime()
  const coordinator = new CandidateReviewCoordinator(adapter, {
    createCode: () => 'PM-STORESW1', clock: () => 1000,
  })
  await coordinator.present(session(events), 'candidate-one')
  adapter.activeStore = 'store-two'
  events.push(user(1, '确认 PM-STORESW1'))
  await assert.rejects(coordinator.apply(session(events), 'PM-STORESW1'), /store changed/)
  assert.equal(adapter.reviews.length, 0)
})

test('natural correction and rejection stay bound to a new user event and exact presented candidate', async () => {
  for (const action of ['correct', 'reject']) {
    const events = [user(0, '这是原来的对话')]
    const adapter = runtime()
    const coordinator = new CandidateReviewCoordinator(adapter, { createCode: () => 'PM-NATURAL1' })
    await coordinator.present(session(events), 'candidate-one')
    await assert.rejects(coordinator.apply(session(events), 'PM-NATURAL1', { action }), /new direct user message/)
    events.push(user(1, action === 'correct' ? '不对，我会先说明自己的需要。' : '这条不对，删掉吧'))
    await coordinator.apply(session(events), 'PM-NATURAL1', { action, editedClaim: '我会先说明自己的需要。' })
    assert.equal(adapter.reviews[0][1].action, action)
    assert.equal(adapter.reviews[0][1].expected_updated_at, adapter.value.expected_updated_at)
  }
})
