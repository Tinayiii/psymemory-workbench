import { defineTool, ToolArgsError } from '@deepseek-ai/dsh-tools'

function currentSession(ctx, exec) {
  const id = exec.agent?.id
  const session = id === undefined ? undefined : ctx.sessions.get(id)
  if (!session) throw new Error('This PsyMemory action requires a live DSH conversation.')
  return session
}

const jsonOutput = {
  schema: { type: 'json' },
  render: (_args, value) => [{ type: 'text', text: JSON.stringify(value, null, 2) }],
}

const messagePageSizes = [...Array.from({length: 10}, (_, index) => index + 1), 20, 30, 50, 100, 200, 500, 1000]

function requireArrayCount(value, field, minimum, maximum) {
  if (!Array.isArray(value) || value.length < minimum || value.length > maximum) {
    throw new ToolArgsError([`${field} must contain ${minimum}..${maximum} entries`])
  }
}

function requireNonnegativeSequence(value, field) {
  if (value !== undefined && (!Number.isInteger(value) || value < 0)) {
    throw new ToolArgsError([`${field} must be a nonnegative event sequence`])
  }
}

export function registerWriteTools(ctx, coordinator, reviewCoordinator, retryCoordinator) {
  const disposers = []
  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_recall',
    description: '在用户询问以往经历、人物、基础信息、资源或关联时检索当前连接已授权的记忆。retrieval_mode=auto 自动选择；direct 直接匹配；related 查关联路径，常规最多两跳，明确的跨事件复杂问题才设置 max_hops=4。每条结果的 created_at 是记忆创建时间，事件发生时间另见详情中的 occurred_at；基础信息的 temporal_scope=current/past/unspecified 表示现在、过去或时间未明确。若同一属性有互相排斥的用户陈述，结合适用时间、创建时间与内容采用较新的当前事实；可并存的爱好和偏好一起保留。返回的 source=model_organized 表示模型整理，confirmed=false 表示尚未由用户确认；paths 逐段说明关联依据。error 非空表示调用失败。要修正或撤回返回内容，使用 memory_action 指向的原文操作工具。无连接或权限时引导到工作台设置。',
    parameters: {
      query: {type: 'string', description: 'Relevant words to search.'},
      focus: {type: 'string', enum: ['auto', 'event', 'person', 'basic_fact', 'answer', 'resource', 'pattern', 'insight'], description: 'auto 自动；event 事件；person 人物；basic_fact 基础信息；answer 人生回答；resource 资源；pattern 长期模式；insight 洞察。'},
      retrieval_mode: {type: 'string', enum: ['auto', 'direct', 'related'], description: '检索方式：auto 自动；direct 直接匹配；related 关联检索。'},
      max_hops: {type: 'integer', enum: [1, 2, 3, 4], description: '最大关联跳数：1–4；常规为 2，仅复杂跨事件问题用 4。'},
      time_from: {type: 'string', description: '事件发生日期起点，YYYY-MM-DD。'},
      time_to: {type: 'string', description: '事件发生日期终点，YYYY-MM-DD。'},
      limit: {type: 'integer', enum: [1, 2, 3, 4, 5], description: '返回条数，1–5，默认 5。'},
      evidence_ref: {type: 'string', description: 'Optional evidence reference previously returned by this connection, instead of a new query.'},
      connection_id: {type: 'string', description: 'Exact authorized connection ID, only needed when more than one is available.'},
    }, output: jsonOutput,
    execute(args, exec) { return retryCoordinator.recall(currentSession(ctx, exec), args) },
  })))
  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_adjust_read_authorization',
    description: (
      'Adjust the active PsyMemory read connection from the user’s natural-language authorization. '
      + 'Use when the user asks to open, close, or change memory categories or sensitive-content access. '
      + 'Put only changed memory categories in grants: events, people, basic_facts, answers, resources, insights (boolean), or patterns (off, summary, with_related_events). '
      + 'Put sensitive-content access in the top-level sensitive boolean. Omitted fields keep their current values. Return changed_grants and the final grants. '
      + 'This changes read authorization only and does not create or extract memories.'
    ),
    parameters: {
      instruction: { type: 'string', required: true, description: 'The user’s natural-language authorization request.' },
      store_id: { type: 'string', required: true, description: 'Exact active memory-store ID.' },
      connection_id: { type: 'string', description: 'Exact connection ID; omit when there is only one active connection.' },
      grants: {
        type: 'object',
        description: '本次要调整的记忆类别字段；未填写的类别保持当前授权。events、people、basic_facts、answers、resources、insights 为布尔值；patterns 为 off、summary 或 with_related_events。敏感内容使用顶层 sensitive。',
        additionalProperties: false,
        properties: {
          events: { type: 'boolean', description: '事件记忆：true 开启，false 关闭。' },
          people: { type: 'boolean', description: '人物记忆：true 开启，false 关闭。' },
          basic_facts: { type: 'boolean', description: '基础信息：true 开启，false 关闭。' },
          answers: { type: 'boolean', description: '人生回答：true 开启，false 关闭。' },
          resources: { type: 'boolean', description: '资源记忆：true 开启，false 关闭。' },
          insights: { type: 'boolean', description: '洞察：true 开启，false 关闭。' },
          patterns: { type: 'string', enum: ['off', 'summary', 'with_related_events'], description: 'off 关闭；summary 只读模式概述；with_related_events 包含关联事件。' },
        },
      },
      sensitive: { type: 'boolean', description: '顶层敏感内容读取开关：true 允许读取 sensitive 内容，false 关闭；省略时保持当前值。' },
      apply: { type: 'boolean', description: 'true 立即应用（默认）；false 只预览，不修改授权。' },
    },
    output: jsonOutput,
    execute(args, exec) {
      currentSession(ctx, exec)
      if ((!args.grants || Object.keys(args.grants).length === 0) && args.sensitive === undefined) {
        throw new ToolArgsError(['specify at least one changed grant or sensitive'])
      }
      return coordinator.runtime.adjustReadAuthorization({
        instruction: args.instruction,
        store_id: args.store_id,
        connection_id: args.connection_id,
        grants: args.grants,
        sensitive: args.sensitive,
        apply: args.apply ?? true,
      })
    },
  })))
  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_list_user_messages',
    description: (
      'List recent exact user-authored messages and their committed event sequence numbers in this DSH conversation. '
      + 'Use to select relevant real user messages for memory organization; never turn assistant text into user facts.'
    ),
    parameters: {
      limit: { type: 'integer', enum: messagePageSizes, description: '本次返回的用户消息数：1–10、20、30、50、100、200、500 或 1000；默认 100，可用 before_seq 继续向前翻页。' },
      before_seq: { type: 'integer', description: '上一页最早的非负消息序号，作为继续查询的独占边界。' },
    },
    output: jsonOutput,
    async execute(args, exec) {
      requireNonnegativeSequence(args.before_seq, 'before_seq')
      const session = currentSession(ctx, exec)
      const items = coordinator.listUserMessages(session, { limit: args.limit ?? 100, beforeSeq: args.before_seq })
      const policy = await coordinator.runtime.getPersonNamePolicy()
      return { items: policy.forbid_person_name_outbound
        ? items.map(item => ({ event_seq: item.event_seq, text: '[原文留在本机，人物姓名禁止经工具读取]' }))
        : items }
    },
  })))

  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_save_user_messages',
    description: (
      'Save and extract useful memories from exact user-authored messages in this DSH conversation. '
      + 'Decide when organization is useful from the conversation; no magic user phrase is required. Respect any user opt-out. '
      + 'Select substantive source messages explicitly. Exclude control-only instructions, corrections, and anything the user opted out of saving. '
      + 'First list user messages and pass exact event sequences. Never pass paraphrased text. Mixed fact-plus-instruction messages can be included; extraction must use only substantive facts. '
      + 'Extraction runs by default. Report saved source, extraction status, and each machine-organized result to the user; '
      + 'these results can be recalled immediately but are not human-confirmed. Explain how to correct or retract them. '
      + 'Use source_only only when the user wants an archive without extraction. Never claim recall availability for a failed task.'
    ),
    parameters: {
      source_only: { type: 'boolean', description: 'Default false: save and extract. True archives without extraction.' },
      event_seqs: {
        type: 'array', required: true,
        items: { type: 'integer' },
        description: 'One to 1000 exact committed user message sequences chosen by you from the source list.',
      },
      consent_event_seq: {
        type: 'integer',
        description: 'Optional latest direct user event sequence binding this invocation; no fixed save phrase is required.',
      },
      occurred_at: {type: 'string', description: '仅保存一条事件原话时附上的事件发生日期（YYYY-MM-DD）或带时区的时间；不填则采用对话写入时间。'},
    },
    output: jsonOutput,
    async execute(args, exec) {
      const session = currentSession(ctx, exec)
      requireArrayCount(args.event_seqs, 'event_seqs', 1, 1000)
      args.event_seqs.forEach(seq => requireNonnegativeSequence(seq, 'event_seqs'))
      requireNonnegativeSequence(args.consent_event_seq, 'consent_event_seq')
      return coordinator.saveExplicit(session, {
        eventSeqs: args.event_seqs,
        consentEventSeq: args.consent_event_seq,
        sourceOnly: args.source_only ?? false,
        occurredAt: args.occurred_at,
      })
    },
  })))

  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_organize_conversation',
    description: (
      'Organize ALL user-authored messages across the WHOLE current conversation, including previously saved or failed extraction inputs. '
      + 'Decide whether organization is useful from the user conversation; no fixed request phrase is required. '
      + 'First inspect the user messages and pass excluded_event_seqs for control-only instructions or messages the user does not want saved. No keyword filter is applied by the backend. Do not exclude earlier substantive messages just because they were saved before. Report results and failures; correction edits original material and re-extracts. '
      + 'Successful results are recallable as model-organized, not human-confirmed; L2 is never started by this tool.'
    ),
    parameters: {
      excluded_event_seqs: { type: 'array', items: { type: 'integer' }, required: true, description: 'Exact control-only or opted-out user message IDs excluded by your semantic judgment; [] if none.' },
      request_event_seq: {
        type: 'integer',
        description: 'Optional organization-request event sequence; defaults to the latest direct user message.',
      },
    },
    output: jsonOutput,
    async execute(args, exec) {
      const session = currentSession(ctx, exec)
      requireArrayCount(args.excluded_event_seqs, 'excluded_event_seqs', 0, 1000)
      args.excluded_event_seqs.forEach(seq => requireNonnegativeSequence(seq, 'excluded_event_seqs'))
      requireNonnegativeSequence(args.request_event_seq, 'request_event_seq')
      return coordinator.organizeManually(session, {
        requestEventSeq: args.request_event_seq,
        excludedEventSeqs: args.excluded_event_seqs,
      })
    },
  })))

  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_write_task_status',
    description: 'Read actual extraction status and all results. For pending/extracting tasks keep checking until terminal and notify the user of the actual results; never equate saved source with successful extraction.',
    parameters: {
      task_id: { type: 'string', required: true, description: 'Exact task id returned by PsyMemory.' },
      store_id: { type: 'string', required: true, description: 'Exact store id returned with the task.' },
    },
    output: jsonOutput,
    async execute(args, exec) {
      const session = currentSession(ctx, exec)
      return retryCoordinator.status(session, args.task_id, args.store_id)
    },
  })))

  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_retry_write_task',
    description: (
      'Retry extraction for the same persisted PsyMemory source revision. Use only after reading a fresh task status '
      + 'with retryable=true. Retry after the cause is resolved, without requiring a fixed user phrase. '
      + 'This never creates another source. Report the actual result; avoid repeated retries while configuration is still missing.'
    ),
    parameters: {
      task_id: { type: 'string', required: true, description: 'Exact task id returned by the failed task receipt.' },
      store_id: { type: 'string', required: true, description: 'Exact active store id returned with the task.' },
    },
    output: jsonOutput,
    async execute(args, exec) {
      const session = currentSession(ctx, exec)
      return retryCoordinator.retry(session, args.task_id, args.store_id)
    },
  })))

  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_retract_write_task',
    description: 'Stop using results when the user asks to clear/forget them. Use a previous task receipt OR the memory_action returned by recall in any conversation. For a memory_action, pass source_archive_id and source_revision; withdrawal covers all results of that original source revision, so explain the scope. When the user chooses individual results, use psy_memory_review_item or psy_memory_batch_withdraw_reviews. No magic phrase. The original archive is retained. Report the actual result.',
    parameters: {
      task_id: { type: 'string', description: 'Exact task ID from a previous write receipt, when not using memory_action.' },
      source_archive_id: {type: 'string', description: 'Exact source ID from a recalled memory_action.'},
      source_revision: {type: 'string', description: 'Exact source revision from that memory_action.'},
      store_id: { type: 'string', required: true, description: 'Exact store id returned with that task.' },
    },
    output: jsonOutput,
    execute(args, exec) { return retryCoordinator.retract(currentSession(ctx, exec), args.task_id, args.store_id, args) },
  })))

  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_read_source',
    description: 'Read the original material behind an identified memory task before correcting it. Works across conversations in the same authorized store. Never guess a source or its version.',
    parameters: {
      task_id: {type: 'string', description: 'Task ID from an earlier receipt, or use source_archive_id from recall.'}, store_id: {type: 'string', required: true},
      source_archive_id: {type: 'string', description: 'Exact source ID from recall memory_action.'},
      source_revision: {type: 'string', description: 'Exact source revision from recall memory_action.'},
    }, output: jsonOutput,
    execute(args, exec) { return retryCoordinator.source(currentSession(ctx, exec), args.task_id, args.store_id, args) },
  })))
  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_correct_source',
    description: 'When the user corrects a memory, edit its original source and re-extract all result types. First read the source. Preserve unaffected material, change only what the user corrected. If target or meaning is ambiguous, ask. No review code or repeated user instruction is needed. Report new results, or actual failure; old source-version results are invalidated.',
    parameters: {
      task_id: {type: 'string', description: 'Task ID from an earlier receipt, or use source_archive_id from recall.'}, store_id: {type: 'string', required: true},
      source_archive_id: {type: 'string', description: 'Exact source ID from recall memory_action.'},
      source_revision: {type: 'string', required: true, description: 'Exact revision returned by read_source.'},
      content: {type: 'string', required: true, description: 'Complete corrected original material grounded in the user correction.'},
    }, output: jsonOutput,
    execute(args, exec) { return retryCoordinator.correct(currentSession(ctx, exec), args.task_id, args.store_id, args) },
  })))

  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_list_pending_reviews',
    description: '查询当前连接有权审核的记忆。默认 scope=pending，返回待确认内容。'
      + '删除时用 scope=current，查询仍保留的结果，包括已确认结果和原始档案修改后的旧结果。'
      + '旧结果状态为 source_changed，只返回定位信息，actions 只有 withdraw。请让用户在工作台核对旧内容。'
      + '使用返回的 id、revision、actions、store_id 和 connection_id 操作。每页最多 30 条，有 next_cursor 时可继续查询。'
      + '人物身份候选用专用工具。图式线索在授权下返回 schema 和 schema_label。证据待核对的长期模式只允许删除。',
    parameters: {
      limit: {type: 'integer', enum: Array.from({length: 30}, (_, index) => index + 1), description: '本页数量，1 至 30，默认 30。'},
      cursor: {type: 'string', description: '上一页 next_cursor；待确认内容变化时从第一页重新查询。'},
      connection_id: {type: 'string', description: '当前读取连接 ID；存在多个有效连接时必填。'},
      scope: {type: 'string', enum: ['pending', 'current'], description: 'pending 为待确认（默认）。current 包括已确认和原文修改后的旧结果，供删除时选择。'},
    }, output: jsonOutput,
    execute(args, exec) { return retryCoordinator.pendingReviews(currentSession(ctx, exec), args) },
  })))
  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_list_people',
    description: '列出当前已授权读取的已确认人物及资料卡版本，供用户指定要修改的人物。无人物读取权限时先调整授权。开启“严禁人物真实名字外发”后，只返回匿名人物编号和资料卡版本；不能通过此工具读取姓名或资料字段。每页最多 30 人。',
    parameters: {
      limit: {type: 'integer', enum: Array.from({length: 30}, (_, index) => index + 1), description: '本页人数，1 至 30，默认 30。'},
      offset: {type: 'integer', description: '从第几人开始，默认 0。'},
      connection_id: {type: 'string', description: '当前人物读取连接 ID；多连接时必填。'},
    }, output: jsonOutput,
    execute(args, exec) {
      if (args.offset !== undefined && (!Number.isInteger(args.offset) || args.offset < 0)) {
        throw new ToolArgsError(['offset must be a nonnegative integer'])
      }
      return retryCoordinator.listPeople(currentSession(ctx, exec), args)
    },
  })))
  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_review_person_identity',
    description: '按用户明确指令审核一个人物身份候选。先用 psy_memory_list_pending_reviews 找到 person_identity 的 id 与 revision；create_person 确认为新人物，link_existing 关联到已确认的人物 ID，defer 暂缓，suppress 不再提示。身份合并只在本机身份流程判断；没有用户明确判断时不得替用户确认。开启“严禁人物真实名字外发”后仍不会通过工具返回人物姓名。',
    parameters: {
      store_id: {type: 'string', required: true, description: '候选所在的当前记忆库 ID。'},
      id: {type: 'string', required: true, description: 'person_identity 候选 ID。'},
      revision: {type: 'string', required: true, description: '查询返回的身份候选版本。'},
      action: {type: 'string', required: true, enum: ['create_person', 'link_existing', 'defer', 'suppress'], description: '用户选择的身份动作。'},
      person_id: {type: 'string', description: 'link_existing 时目标已确认人物 ID。'},
      connection_id: {type: 'string', description: '当前已授权人物读取连接 ID。'},
    }, output: jsonOutput,
    execute(args, exec) {
      if (args.action === 'link_existing' && !args.person_id) throw new ToolArgsError(['person_id is required for link_existing'])
      return retryCoordinator.reviewPersonIdentity(currentSession(ctx, exec), args)
    },
  })))
  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_add_content',
    description: '按用户明确请求将当前 DSH 会话中的真实用户原话归档，并添加人物、资源、人生价值阐述、长期模式或图式。source_event_seq 指向 psy_memory_list_user_messages 返回的真实用户消息；source_quote 必须是其逐字片段。provenance=user_statement 仅用于 content 本身逐字出现在原话中的用户陈述，自动标为用户确认；补充字段也须在原话里有明确词句依据，不能把模型推断的分类一起确认。模型总结或推断用 model_inference，保持待确认。L2 模型推断必须附已确认事件 ID；L2 用户口述可无事件证据，但会标明证据缺失。fields 中可指定资源类型、人生阐述类型与范围、长期模式结构及图式模式与应对方式；没有口述依据的字段应省略。新增内容和原话分开保存到当前本地记忆库。',
    parameters: {
      kind: {type: 'string', required: true, enum: ['person', 'resource', 'answer', 'pattern', 'schema'], description: '添加的记忆类型。'},
      content: {type: 'string', required: true, description: '新增内容；用户陈述必须与原话逐字相同。'},
      source_event_seq: {type: 'integer', required: true, description: '选中的真实用户消息序号。'},
      source_quote: {type: 'string', required: true, description: '选中消息里的逐字原话片段。'},
      provenance: {type: 'string', required: true, enum: ['user_statement', 'model_inference'], description: '逐字用户陈述或模型推断。'},
      fields: {type: 'object', additionalProperties: true, description: '该类型的补充结构化字段。'},
      evidence_event_ids: {type: 'array', items: {type: 'string'}, description: '关联的已确认 L1 事件 ID。'},
    }, output: jsonOutput,
    execute(args, exec) { return retryCoordinator.addContent(currentSession(ctx, exec), args) },
  })))
  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_edit_person_card',
    description: '按用户明确请求修改已确认人物的资料卡字段，支持姓名、别名、关系、角色及时间、标签、亲疏、感受、影响领域、影响说明和对自我理解的影响。patch 只传需要改的字段；自由文本值必须逐字出现在 source_quote，source_quote 必须来自真实用户消息。模型推断的资料不能借此自动确认。返回人物资料卡版本和保存时间，不返回完整个人信息。',
    parameters: {
      person_id: {type: 'string', required: true, description: '已确认的人物 ID。'},
      patch: {type: 'object', additionalProperties: true, required: true, description: '需要修改的资料字段；仅允许人物资料卡字段。'},
      source_event_seq: {type: 'integer', required: true, description: '用户口述这次修改的真实消息序号。'},
      source_quote: {type: 'string', required: true, description: '消息中的逐字原话片段。'},
      expected_card_revision: {type: 'integer', required: true, description: 'psy_memory_list_people 返回的人物资料卡版本；用于冲突保护。'},
    }, output: jsonOutput,
    execute(args, exec) { return retryCoordinator.editPersonCard(currentSession(ctx, exec), args) },
  })))
  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_review_item',
    description: '按用户明确指令逐条确认、修正或删除。先查询 psy_memory_list_pending_reviews，按结果的 actions 选择动作。'
      + '删除用 withdraw。删除事件会移除它专属的 L1 内容。删除其他条目仅作用于选中的内容。原始档案保留。'
      + '原文修改后的旧结果只能删除。correct 和 confirm 继续按条目本身的确认与证据规则处理。'
      + '反应链、图式、资源和模式的结构化修正用 value_object，其余文本修正用 value。返回操作回执和最新版本。',
    parameters: {
      store_id: {type: 'string', required: true, description: '查询返回的当前记忆库 ID。'},
      connection_id: {type: 'string', description: '查询返回的读取连接 ID。有多个有效连接时必填。'},
      id: {type: 'string', required: true, description: '查询返回的条目 ID。'},
      revision: {type: 'string', required: true, description: '查询返回的当前版本。'},
      action: {type: 'string', required: true, enum: ['confirm', 'correct', 'withdraw'], description: '仅执行条目 actions 中允许的操作。'},
      value: {type: 'string', description: '修正后的文本；对象字段修正请使用 value_object。'},
      value_object: {type: 'object', additionalProperties: true, description: '反应链、图式线索、资源或模式的结构化修正值。'},
    }, output: jsonOutput,
    execute(args, exec) {
      if (args.value !== undefined && args.value_object !== undefined) throw new ToolArgsError(['value and value_object cannot both be set'])
      return retryCoordinator.reviewItem(currentSession(ctx, exec), {...args, value: args.value_object ?? args.value})
    },
  })))
  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_batch_confirm_reviews',
    description: '按用户明确指令批量确认已核对的事件或基础信息。先查询待确认清单，取得当前连接、条目 ID 和版本。'
      + '每次最多 30 条。逐条返回 applied、replayed 或 failed。成功确认的事件可参与 L2 整理。',
    parameters: {
      store_id: {type: 'string', required: true, description: '查询工具返回的当前记忆库 ID。'},
      connection_id: {type: 'string', description: '查询返回的读取连接 ID。有多个有效连接时必填。'},
      items: {type: 'array', required: true, description: '用户明确选择的 1 至 30 条事件或基础信息；只传选中的条目。', items: {type: 'object', additionalProperties: false, properties: {
        id: {type: 'string', required: true, description: '查询返回的条目 ID。'},
        revision: {type: 'string', required: true, description: '查询返回的当前版本。'},
      }}},
    }, output: jsonOutput,
    execute(args, exec) { requireArrayCount(args.items, 'items', 1, 30); return retryCoordinator.batchReviews(currentSession(ctx, exec), {...args, action: 'confirm'}) },
  })))
  disposers.push(ctx.tools.register(defineTool({
    name: 'psy_memory_batch_withdraw_reviews',
    description: '按用户明确指令批量删除选中的提取结果。先用 scope=current 查询条目的 ID、revision 和当前 connection_id。'
      + '选择的事件会连同其专属 L1 内容一起移除。其他条目按选中范围删除。原始档案保留。'
      + '每次最多 30 条。逐条返回 applied、replayed 或 failed。',
    parameters: {
      store_id: {type: 'string', required: true, description: '查询工具返回的当前记忆库 ID。'},
      connection_id: {type: 'string', description: '查询返回的读取连接 ID。有多个有效连接时必填。'},
      items: {type: 'array', required: true, description: '用户明确选择的 1 至 30 条提取结果。', items: {type: 'object', additionalProperties: false, properties: {
        id: {type: 'string', required: true, description: '条目 ID。'},
        revision: {type: 'string', required: true, description: '条目当前版本。'},
      }}},
    }, output: jsonOutput,
    execute(args, exec) { requireArrayCount(args.items, 'items', 1, 30); return retryCoordinator.batchReviews(currentSession(ctx, exec), {...args, action: 'withdraw'}) },
  })))

  return () => {
    for (const dispose of disposers.reverse()) dispose()
  }
}
