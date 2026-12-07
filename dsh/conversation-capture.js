const SUCCESS_STATUSES = new Set(['completed', 'succeeded', 'source_saved', 'candidates_ready'])
const FAILURE_STATUSES = new Set(['failed', 'cancelled', 'superseded', 'partial_failure'])

function isNonNegativeInteger(value) {
  return Number.isSafeInteger(value) && value >= 0
}

export function authoritativeUserMessageText(event) {
  if (event?.type !== 'user/message' || event.data?.source?.kind !== 'user') return null
  const blocks = Array.isArray(event.data.content) ? event.data.content : []
  const text = blocks
    .filter(block => block?.type === 'text' && typeof block.text === 'string')
    .map(block => block.text)
    .join('\n')
    .trim()
  return text || null
}

export function userEventWrittenAt(event) {
  if (!authoritativeUserMessageText(event)) return null
  const raw = event.time ?? event.createdAt
  if (raw === undefined || raw === null) return null
  const date = new Date(raw)
  return Number.isNaN(date.getTime()) ? null : date.toISOString()
}

export function authoritativeUserSegments(events, { afterSeq = -1, throughSeq = Number.MAX_SAFE_INTEGER } = {}) {
  const segments = []
  for (const event of events) {
    if (!isNonNegativeInteger(event?.seq) || event.seq <= afterSeq || event.seq > throughSeq) continue
    const wholeText = authoritativeUserMessageText(event)
    if (!wholeText) continue
    const blocks = event.data.content
    for (let blockIndex = 0; blockIndex < blocks.length; blockIndex += 1) {
      const block = blocks[blockIndex]
      if (block?.type !== 'text' || typeof block.text !== 'string' || !block.text.trim()) continue
      segments.push({ event_seq: event.seq, block_index: blockIndex, text: block.text })
    }
  }
  return segments
}

function directUserEvent(events, seq) {
  const event = events.find(item => item?.seq === seq)
  return authoritativeUserMessageText(event) ? event : null
}

function wait(delayMs) {
  return new Promise(resolve => setTimeout(resolve, delayMs))
}

export class ConversationCaptureCoordinator {
  constructor(runtime, options = {}) {
    this.runtime = runtime
    this.logger = options.logger
    this.pollDelayMs = options.pollDelayMs ?? 250
    this.maxPolls = options.maxPolls ?? 600
    this.wait = options.wait ?? wait
    this.chains = new Map()
  }

  // The host model decides when to call tools. Turn-end is never a write trigger.
  handleSessionEvent() { return Promise.resolve({ status: 'ignored', reason: 'model_directed' }) }

  listUserMessages(session, { limit = 100, beforeSeq } = {}) {
    if (!Number.isSafeInteger(limit) || limit < 1 || limit > 1000) throw new TypeError('User message limit must be 1..1000.')
    if (beforeSeq !== undefined && !isNonNegativeInteger(beforeSeq)) throw new TypeError('Invalid before sequence.')
    return session.snapshotEvents()
      .filter(event => authoritativeUserMessageText(event) && (beforeSeq === undefined || event.seq < beforeSeq))
      .slice(-limit)
      .map(event => ({ event_seq: event.seq, text: authoritativeUserMessageText(event) }))
  }

  async saveExplicit(session, { eventSeqs, consentEventSeq, sourceOnly = false, occurredAt } = {}) {
    if (typeof sourceOnly !== 'boolean') throw new TypeError('sourceOnly must be a boolean.')
    const allEvents = session.snapshotEvents()
    const latestUser = allEvents.toReversed().find(item => authoritativeUserMessageText(item))
    consentEventSeq ??= latestUser?.seq
    if (!Array.isArray(eventSeqs) || eventSeqs.length === 0 || eventSeqs.length > 1000) {
      throw new TypeError('Explicit save requires an explicit selection of one to 1000 user message event sequences.')
    }
    const unique = [...new Set(eventSeqs)]
    if (occurredAt !== undefined && unique.length !== 1) {
      throw new TypeError('An event date can be attached only when saving one user message.')
    }
    if (unique.length !== eventSeqs.length || unique.some(seq => !isNonNegativeInteger(seq)) || !isNonNegativeInteger(consentEventSeq)) {
      throw new TypeError('Explicit save event sequences are invalid.')
    }
    const throughSeq = Math.max(consentEventSeq, ...unique)
    const events = allEvents
    const consent = directUserEvent(events, consentEventSeq)
    if (!consent || latestUser?.seq !== consentEventSeq) {
      throw new Error('Memory organization must bind to the latest direct user turn.')
    }
    const selected = events.filter(event => unique.includes(event.seq))
    if (selected.length !== unique.length || selected.some(event => !directUserEvent(events, event.seq))) {
      throw new Error('Explicit save can reference only exact user-authored DSH messages.')
    }
    const sourceSegments = authoritativeUserSegments(selected)
    if (sourceSegments.length === 0) return { status: 'excluded', submitted: false }
    const config = await this.runtime.getOrganizeConfig(session.id)
    return this.#submit({
      mode: sourceOnly ? 'explicit_save' : 'save_and_extract',
      session,
      generation: config.generation,
      throughSeq,
      turnEndSeq: null,
      sourceSegments,
      occurredAt,
      idempotencyKey: `dsh:${session.id}:${sourceOnly ? 'explicit_save' : 'save_and_extract'}:${consentEventSeq}:${unique.join('.')}`,
    })
  }

  async organizeManually(session, { requestEventSeq, excludedEventSeqs = [] } = {}) {
    const events = session.snapshotEvents()
    const latest = events.toReversed().find(event => authoritativeUserMessageText(event))
    requestEventSeq ??= latest?.seq
    if (!latest || requestEventSeq !== latest.seq) throw new Error('Organization must bind to the latest user turn.')
    if (!Array.isArray(excludedEventSeqs) || new Set(excludedEventSeqs).size !== excludedEventSeqs.length ||
        excludedEventSeqs.some(seq => !isNonNegativeInteger(seq) || !directUserEvent(events, seq))) {
      throw new TypeError('Excluded events must be exact user messages in this conversation.')
    }
    // Whole-conversation selection never depends on an archival/extraction cursor.
    const eventSeqs = events.filter(event => authoritativeUserMessageText(event) && !excludedEventSeqs.includes(event.seq)).map(event => event.seq)
    if (!eventSeqs.length) return {status: 'excluded', submitted: false}
    return this.#enqueue(session.id, () => this.saveExplicit(session, {eventSeqs, consentEventSeq: requestEventSeq}))
  }

  async #submit({ mode, session, generation, throughSeq, turnEndSeq, sourceSegments, idempotencyKey, occurredAt }) {
    const lastSourceSeq = sourceSegments.at(-1)?.event_seq
    const sourceEvent = session.snapshotEvents().find(event => event.seq === lastSourceSeq)
    const sourceWrittenAt = userEventWrittenAt(sourceEvent)
    const submitted = await this.runtime.submitConversationCapture({
      schema: 'psy-memory-dsh-capture/v1',
      mode,
      session: { id: session.id, created_at: session.header.createdAt },
      through_seq: throughSeq,
      turn_end_seq: turnEndSeq,
      generation,
      idempotency_key: idempotencyKey,
      source_segments: sourceSegments,
      ...(sourceWrittenAt ? {source_written_at: sourceWrittenAt} : {}),
      ...(occurredAt === undefined ? {} : {occurred_at: occurredAt}),
    })
    this.#assertPersistedSourceReceipt(submitted)
    const settled = await this.#settleTask(submitted)
    return { ...settled, submitted: true }
  }

  #assertPersistedSourceReceipt(value) {
    const taskId = value?.task_id ?? value?.task?.id
    if (
      typeof taskId !== 'string' || typeof value?.store_id !== 'string' ||
      typeof value?.source?.id !== 'string'
    ) {
      throw new Error('PsyMemory did not return a persisted source receipt.')
    }
  }

  async #settleTask(initial) {
    let task = initial
    for (let attempt = 0; attempt <= this.maxPolls; attempt += 1) {
      const status = task.status ?? task.task?.status
      if (SUCCESS_STATUSES.has(status) || FAILURE_STATUSES.has(status)) return task
      const taskId = task.task_id ?? task.task?.id
      if (typeof taskId !== 'string' || typeof task.store_id !== 'string') {
        throw new Error('PsyMemory write task response is incomplete.')
      }
      if (attempt === this.maxPolls) return { ...task, pending: true, next_action: "Call psy_memory_write_task_status until terminal; then tell the user the actual results. Do not report extraction complete yet." }
      await this.wait(this.pollDelayMs)
      try {
        task = await this.runtime.getWriteTask(taskId, task.store_id)
      } catch {
        return { ...task, pending: true, status_unavailable: true }
      }
    }
    return { ...task, pending: true, next_action: "Call psy_memory_write_task_status until terminal; then tell the user the actual results. Do not report extraction complete yet." }
  }

  #enqueue(sessionId, operation) {
    const key = typeof sessionId === 'string' ? sessionId : 'invalid-session'
    const previous = this.chains.get(key) ?? Promise.resolve()
    const current = previous.catch(() => undefined).then(operation)
    this.chains.set(key, current)
    current.finally(() => {
      if (this.chains.get(key) === current) this.chains.delete(key)
    }).catch(() => undefined)
    return current
  }
}
