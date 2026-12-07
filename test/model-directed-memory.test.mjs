import assert from 'node:assert/strict'
import test from 'node:test'
import { ConversationCaptureCoordinator, authoritativeUserSegments } from '../dsh/conversation-capture.js'

const user = (seq, text) => ({type: 'user/message', seq, data: {source: {kind: 'user'}, content: [{type: 'text', text}]}})
const events = [user(0, '我是小熊'), user(1, '整理成一条正式的记忆条目')]
const session = {id: 'chat-one', header: {createdAt: 200}, snapshotEvents: () => events}
function runtime() {
  return {
    captures: [],
    async getOrganizeConfig() {return {enabled: true, generation: 1, enabled_at_ms: 100, handled_through: 100}},
    async submitConversationCapture(payload) {
      this.captures.push(payload)
      return {store_id: 'store-one', source: {id: 'source-one'}, task: {id: 'task-one', status: 'candidates_ready'}}
    },
  }
}
test('whole-conversation organization ignores the old cursor and uses model-selected exclusions', async () => {
  const backend = runtime()
  const capture = new ConversationCaptureCoordinator(backend)
  await capture.organizeManually(session, {excludedEventSeqs: [1]})
  assert.deepEqual(backend.captures[0].source_segments, [{event_seq: 0, block_index: 0, text: '我是小熊'}])
})
test('turn end never saves behind the model', async () => {
  const backend = runtime()
  await new ConversationCaptureCoordinator(backend).handleSessionEvent(session, {type: 'turn/end', seq: 2})
  assert.equal(backend.captures.length, 0)
})
test('backend preserves exact selected text instead of guessing meaning from keywords', () => {
  assert.equal(authoritativeUserSegments([user(0, '我的座右铭是：不要记录别人的隐私')])[0].text, '我的座右铭是：不要记录别人的隐私')
})
test('save requires explicit model selection rather than defaulting to the instruction', async () => {
  await assert.rejects(new ConversationCaptureCoordinator(runtime()).saveExplicit(session), /select|selection|event/i)
})
test('cannot select injected or nonexistent messages', async () => {
  const capture = new ConversationCaptureCoordinator(runtime())
  await assert.rejects(capture.saveExplicit(session, {eventSeqs: [99]}))
  await assert.rejects(capture.organizeManually(session, {excludedEventSeqs: [99]}))
})
