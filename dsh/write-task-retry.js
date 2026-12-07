import { createHash } from 'node:crypto'
import { authoritativeUserMessageText, userEventWrittenAt } from './conversation-capture.js'

const TASK_ID = /^[A-Za-z0-9._:-]{1,160}$/

function validateId(label, value) {
  if (typeof value !== 'string' || !TASK_ID.test(value)) {
    throw new TypeError(`PsyMemory ${label} id is invalid.`)
  }
  return value
}

function latestUserMessage(session) {
  if (!session || typeof session.id !== 'string' || typeof session.snapshotEvents !== 'function') {
    throw new TypeError('A live DSH Session is required.')
  }
  const event = session.snapshotEvents().toReversed()
    .find(item => authoritativeUserMessageText(item))
  return event ? { event, text: authoritativeUserMessageText(event) } : null
}

export class WriteTaskRetryCoordinator {
  constructor(runtime) {
    this.runtime = runtime
  }

  async status(session, taskId, storeId) {
    taskId = validateId('write task', taskId)
    storeId = validateId('store', storeId)
    const config = await this.runtime.getOrganizeConfig(session.id)
    if (config?.store_id !== storeId) {
      throw new Error('The write task is not in the active memory store.')
    }
    const value = await this.runtime.getWriteTask(taskId, storeId)
    if (value?.store_id !== storeId || value?.task?.id !== taskId) {
      throw new Error('PsyMemory returned a different write task or memory store.')
    }
    if (value.task.retryable !== true) return value
    return { ...value, retry_guidance: 'Resolve the reported cause, then retry this task with the retry tool. No fixed user phrase is required.' }
  }

  async retry(session, taskId, storeId) {
    taskId = validateId('write task', taskId)
    storeId = validateId('store', storeId)
    const latest = latestUserMessage(session)
    if (!latest) {
      throw new Error('Retry requires a live user turn without a memory opt-out.')
    }
    const current = await this.status(session, taskId, storeId)
    if (current.task.retryable !== true) {
      throw new Error('This PsyMemory write task is not retryable.')
    }
    const digest = createHash('sha256')
      .update(`${session.id}\0${latest.event.seq}\0${storeId}\0${taskId}`)
      .digest('hex')
    return this.runtime.retryWriteTask(taskId, storeId, {
      user_event_seq: latest.event.seq,
      idempotency_key: `dsh-retry:${digest}`,
    })
  }

  async retract(session, taskId, storeId, {source_archive_id, source_revision} = {}) {
    if (source_archive_id) return this.sourceCommand(session, source_archive_id, storeId, 'retract', {source_revision})
    const latest = latestUserMessage(session)
    if (!latest) throw new Error('Retraction requires a real user response.')
    const current = await this.status(session, taskId, storeId)
    const digest = createHash('sha256').update(`${session.id}\0${latest.event.seq}\0${storeId}\0${taskId}`).digest('hex')
    return this.runtime.retractWriteTask(taskId, storeId, {
      user_event_seq: latest.event.seq, idempotency_key: `dsh-retract:${digest}`,
    })
  }

  async source(session, taskId, storeId, {source_archive_id, source_revision} = {}) {
    if (source_archive_id) return this.sourceCommand(session, source_archive_id, storeId, 'read', {source_revision})
    await this.status(session, taskId, storeId)
    return this.runtime.getTaskSource(taskId, storeId)
  }

  async correct(session, taskId, storeId, { source_revision, content, source_archive_id }) {
    if (source_archive_id) return this.sourceCommand(session, source_archive_id, storeId, 'correct', {source_revision, content})
    const latest = latestUserMessage(session)
    if (!latest) throw new Error('Correction requires a real user turn.')
    await this.status(session, taskId, storeId)
    const digest = createHash('sha256').update(JSON.stringify([session.id, latest.event.seq, storeId, taskId, source_revision, content])).digest('hex')
    return this.runtime.correctTaskSource(taskId, storeId, {
      source_revision, content, idempotency_key: `dsh-correct:${digest}`,
    })
  }

  async sourceCommand(session, sourceId, storeId, action, payload) {
    const latest = latestUserMessage(session)
    if (!latest) throw new Error('A real user turn is required.')
    const config = await this.runtime.getOrganizeConfig(session.id)
    if (config.store_id !== storeId) throw new Error('The source is not in the active memory store.')
    const digest = createHash('sha256').update(JSON.stringify([session.id, latest.event.seq, sourceId, storeId, action, payload])).digest('hex')
    return this.runtime.sourceAction(sourceId, storeId, action, {...payload, idempotency_key: `dsh-source:${digest}`})
  }

  async recall(session, payload) {
    const config = await this.runtime.getOrganizeConfig(session.id)
    return this.runtime.recallMemory({...payload, store_id: config.store_id})
  }

  async pendingReviews(session, {limit = 30, cursor, scope = 'pending', connection_id} = {}) {
    const config = await this.runtime.getOrganizeConfig(session.id)
    return this.runtime.listPendingReviews(config.store_id, {limit, cursor, scope, connection_id})
  }

  async batchReviews(session, {store_id, action, items, connection_id}) {
    const latest = latestUserMessage(session)
    if (!latest) throw new Error('批量操作需要当前用户的明确请求。')
    const config = await this.runtime.getOrganizeConfig(session.id)
    if (config.store_id !== store_id) throw new Error('记忆库已切换，请重新查询待确认内容。')
    if (!['confirm', 'withdraw'].includes(action) || !Array.isArray(items) || items.length < 1 || items.length > 30) {
      throw new TypeError('批量操作须指定 1 至 30 条内容和确认或撤回动作。')
    }
    const command_id = `dsh-batch:${createHash('sha256')
      .update(JSON.stringify([session.id, latest.event.seq, store_id, action, items])).digest('hex')}`
    return this.runtime.batchReview(store_id, {action, items, command_id,
      ...(connection_id ? {connection_id} : {}),
    })
  }

  async reviewItem(session, {store_id, id, revision, action, value, connection_id}) {
    const latest = latestUserMessage(session)
    if (!latest) throw new Error('逐条审核需要当前用户的明确请求。')
    const config = await this.runtime.getOrganizeConfig(session.id)
    if (config.store_id !== store_id) throw new Error('记忆库已切换，请重新查询条目。')
    validateId('store', store_id)
    validateId('review item', id)
    if (typeof revision !== 'string' || !revision || !['confirm', 'correct', 'withdraw'].includes(action)) {
      throw new TypeError('请提供条目版本和确认、修正或撤回动作。')
    }
    const command_id = `dsh-item:${createHash('sha256')
      .update(JSON.stringify([session.id, latest.event.seq, store_id, id, revision, action, value]))
      .digest('hex')}`
    return this.runtime.reviewItem(store_id, {id, revision, action, value, command_id,
      ...(connection_id ? {connection_id} : {}),
    })
  }

  async addContent(session, {kind, content, source_event_seq, source_quote, provenance,
                            fields = {}, evidence_event_ids = []}) {
    const latest = latestUserMessage(session)
    if (!latest) throw new Error('新增记忆需要当前用户的明确请求。')
    if (!Number.isInteger(source_event_seq) || source_event_seq < 0 || source_event_seq > latest.event.seq) {
      throw new TypeError('请指定当前会话中真实的用户消息序号。')
    }
    const selected = session.snapshotEvents().find(event => event.seq === source_event_seq && authoritativeUserMessageText(event))
    const user_text = selected && authoritativeUserMessageText(selected)
    if (!user_text || typeof source_quote !== 'string' || !source_quote.trim() || !user_text.includes(source_quote)) {
      throw new TypeError('原话片段必须逐字存在于选中的用户消息中。')
    }
    if (provenance === 'user_statement' && !source_quote.includes(content)) {
      throw new TypeError('只有逐字口述内容可自动确认为用户陈述。')
    }
    const config = await this.runtime.getOrganizeConfig(session.id)
    const command_id = `dsh-manual:${createHash('sha256')
      .update(JSON.stringify([session.id, latest.event.seq, source_event_seq, kind, content, provenance, fields, evidence_event_ids]))
      .digest('hex')}`
    const messageWrittenAt = userEventWrittenAt(selected)
    return this.runtime.createManualMemory(config.store_id, {
      kind, content, provenance, fields, evidence_event_ids,
      user_text, user_quote: source_quote, event_seq: source_event_seq,
      conversation_id: session.id,
      conversation_created_at: new Date(session.header?.createdAt ?? Date.now()).toISOString(),
      ...(messageWrittenAt ? {message_written_at: messageWrittenAt} : {}),
      command_id,
    })
  }

  async editPersonCard(session, {person_id, patch, source_event_seq, source_quote, expected_card_revision}) {
    const latest = latestUserMessage(session)
    if (!latest) throw new Error('编辑人物资料需要当前用户的明确请求。')
    const selected = session.snapshotEvents().find(event => event.seq === source_event_seq && authoritativeUserMessageText(event))
    const user_text = selected && authoritativeUserMessageText(selected)
    if (!user_text || typeof source_quote !== 'string' || !source_quote.trim() || !user_text.includes(source_quote)) {
      throw new TypeError('原话片段必须逐字存在于选中的用户消息中。')
    }
    if (!patch || typeof patch !== 'object' || Array.isArray(patch) || !Object.keys(patch).length) {
      throw new TypeError('请指定要修改的人物资料字段。')
    }
    const config = await this.runtime.getOrganizeConfig(session.id)
    const command_id = `dsh-card:${createHash('sha256')
      .update(JSON.stringify([session.id, latest.event.seq, person_id, patch, source_event_seq, source_quote]))
      .digest('hex')}`
    return this.runtime.editPersonCard(config.store_id, {person_id, patch,
      source_event_seq, user_text, user_quote: source_quote, expected_card_revision, command_id})
  }

  async listPeople(session, {limit = 30, offset = 0, connection_id} = {}) {
    const config = await this.runtime.getOrganizeConfig(session.id)
    return this.runtime.listPeopleCards(config.store_id, {limit, offset, connection_id})
  }

  async reviewPersonIdentity(session, {store_id, id, revision, action, person_id, connection_id}) {
    const config = await this.runtime.getOrganizeConfig(session.id)
    if (store_id !== config.store_id) throw new Error('记忆库已切换，请重新查询人物身份候选。')
    const latest = latestUserMessage(session)
    if (!latest) throw new Error('人物身份确认需要当前用户的明确请求。')
    const command_id = `dsh-identity:${createHash('sha256')
      .update(JSON.stringify([session.id, latest.event.seq, store_id, id, revision, action, person_id]))
      .digest('hex')}`
    return this.runtime.reviewPersonIdentity(store_id,
      {id, revision, action, person_id, connection_id, command_id})
  }
}
