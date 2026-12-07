(() => {
  const groups = [
    { title: '检索与授权', tools: [
      {
        name: 'recall', title: '检索记忆', access: '读取',
        description: '从已授权的记忆里查找相关经历、人物和资源，并沿结果提供的证据回看来源。',
        prompt: '我以前遇到类似的批评时，有什么反应？请标明来自哪篇记录。',
        response: '收到导师反馈后，先紧张，再把修改意见记下来。',
        source: '原文 ·《收到导师反馈》',
      },
      {
        name: 'adjust_read_authorization', title: '调整读取授权', access: '授权',
        description: '调整当前连接能读取哪些记忆类别，或在应用之前预览这次变更。',
        prompt: '只预览一下关闭资源读取会有什么变化。',
        response: '预览显示，应用后此连接将停止读取资源记忆。',
      },
    ] },
    { title: '对话入档', tools: [
      {
        name: 'list_user_messages', title: '列出本对话原话', access: '读取',
        description: '读取这次对话中由你发出的消息，可以按消息序号向前翻页。',
        prompt: '找出我刚才提到收到反馈的那段原话，给我核对一下。',
        response: '你刚才写的是「收到反馈后，我把要改的地方记了下来」。',
      },
      {
        name: 'save_user_messages', title: '保存选定原话', access: '写入',
        description: '把选中的用户原话放进档案，默认同时发起提取，也可以选择只归档。',
        prompt: '把我刚刚那段关于收到反馈的原话保存并提取。',
        response: '选中的原话已保存到档案，正在提取记忆。',
      },
      {
        name: 'organize_conversation', title: '整理当前对话', access: '写入',
        description: '整理整段当前对话中的用户原话，跳过操作指令和你要求略过的消息。',
        prompt: '整理这次对话里我讲过的经历，跳过我说不想保存的部分。',
        response: '已选出你分享的经历，提取完成后可以在记忆页核对。',
      },
      {
        name: 'add_content', title: '添加一条记忆', access: '写入',
        description: '按你的明确请求，从当前对话原话添加一条人物、资源、人生价值阐述、长期模式或图式。',
        prompt: '把「散步十分钟能让我缓下来」记为资源。',
        response: '已新增一条资源，原话保存在档案中。',
      },
    ] },
    { title: '原文与提取', tools: [
      {
        name: 'write_task_status', title: '查看提取状态', access: '读取',
        description: '用任务回执查看这次提取的真实进度和结果。',
        prompt: '刚才那份材料提取完成了吗？已经提取出了什么？',
        response: '提取完成。生成了一条事件和一条待确认的单次反应链。',
      },
      {
        name: 'retry_write_task', title: '重试提取', access: '提取',
        description: '处理失败原因后，重试状态中标为可重试的任务。使用同一份已保存原文。',
        prompt: '上次提取失败的原因我已处理，请重试刚才那份材料。',
        response: '已重新提交这份原文的提取任务。',
      },
      {
        name: 'read_source', title: '读取原文', access: '读取',
        description: '从已知的提取回执或记忆结果定位原文及其版本。',
        prompt: '打开刚才那条记忆的原文，让我核对一下。',
        response: '这条记忆出自《收到导师反馈》。原文写的是「我把修改意见一条条记下来」。',
      },
      {
        name: 'correct_source', title: '修正原文并重新提取', access: '修正',
        description: '先读取要修正的原文，按你指定的内容修改，再基于新版本提取。',
        prompt: '那份原文里的「周二」应改成「周三」，然后重新提取。',
        response: '已将原文里的「周二」改成「周三」，已开始重新提取。',
      },
      {
        name: 'retract_write_task', title: '撤回来源的提取结果', access: '撤回',
        description: '撤回该份原文对应版本的全部提取结果，原文留在档案。',
        prompt: '撤回这份原文生成的结果，原文留在档案。',
        response: '已撤回这份原文生成的提取结果。你还可以在档案中阅读原文。',
      },
    ] },
    { title: '记忆核对', tools: [
      {
        name: 'list_pending_reviews', title: '查看待确认内容', access: '读取',
        description: '列出当前连接有权审核的待确认记忆，以及每条支持的操作。',
        prompt: '列出我还需要核对的事件记忆。',
        response: '有一条待确认事件《收到导师反馈》。',
      },
      {
        name: 'review_item', title: '核对单条记忆', access: '核对',
        description: '按你的明确选择，对一条记忆执行确认、修正或撤回。',
        prompt: '确认我刚核对的那条事件。',
        response: '《收到导师反馈》已确认为一条事件记忆。',
      },
      {
        name: 'batch_confirm_reviews', title: '批量确认', access: '确认',
        description: '一次确认你已核对的事件或基础信息，最多 30 条。成功确认的事件可以参与 L2 整理。',
        prompt: '确认我刚选的这三条事件。',
        response: '你选择的三条事件均已确认。',
      },
      {
        name: 'batch_withdraw_reviews', title: '批量撤回', access: '撤回',
        description: '一次撤回你明确选择的提取结果，最多 30 条。撤回事件时也会移除它专属的 L1 内容，原文仍保留。',
        prompt: '撤回我刚选的这两条提取结果。',
        response: '你选择的两条提取结果已撤回，原文仍在档案中。',
      },
    ] },
    { title: '人物资料', tools: [
      {
        name: 'list_people', title: '查看已确认人物', access: '读取',
        description: '列出已确认并在当前连接授权范围内的人物。人物姓名的显示遵循本地隐私设置。',
        prompt: '列出我已确认并授权读取的人物。',
        response: '找到了两位已确认且可读取的人物。',
      },
      {
        name: 'review_person_identity', title: '核对人物身份', access: '核对',
        description: '按你的明确判断，把人物提及确认为新人、关联已有身份、暂缓或不再提示。',
        prompt: '列表中的「小岚」就是那位我已确认的「阿岚」，请关联这条提及。',
        response: '已将选中的「小岚」提及关联到「阿岚」的人物资料。',
      },
      {
        name: 'edit_person_card', title: '编辑人物资料', access: '修正',
        description: '按你的原话修改已确认人物的指定字段，例如别名、关系或角色。',
        prompt: '给我刚选中的人物加一个别名「小岚」。',
        response: '已把「小岚」写入选中人物的别名字段。',
      },
    ] },
  ]

  const byId = id => document.getElementById(id)
  const schemas = window.dshToolSchemas || {}
  const groupList = byId('mcp-tool-groups')
  const toolTitle = byId('mcp-tool-title')
  const tag = byId('mcp-tool-access')
  const copyStatus = byId('mcp-copy-status')
  const parameters = byId('mcp-tool-parameters')
  const source = byId('mcp-example-source')
  const buttons = new Map()
  let selected = null

  function showTool(tool) {
    selected = tool
    for (const [id, button] of buttons) button.setAttribute('aria-pressed', String(id === tool.id))
    toolTitle.textContent = tool.title
    tag.textContent = tool.access
    tag.dataset.kind = tool.access === '读取' ? 'read' : 'change'
    byId('mcp-tool-identifier').textContent = tool.id
    byId('mcp-tool-description').textContent = tool.description
    byId('mcp-example-prompt').textContent = tool.prompt
    byId('mcp-example-response').textContent = tool.response
    source.textContent = tool.source || ''
    source.hidden = !tool.source
    copyStatus.textContent = ''
    parameters.open = false
    byId('mcp-tool-schema').textContent = JSON.stringify(schemas[tool.id], null, 2)
  }

  let firstTool = null
  for (const group of groups) {
    const tools = group.tools.map(tool => ({ ...tool, id: 'psy_memory_' + tool.name }))
      .filter(tool => Object.hasOwn(schemas, tool.id))
    if (!tools.length) continue

    const details = document.createElement('details')
    details.className = 'mcp-tool-group'
    details.open = firstTool === null
    firstTool ||= tools[0]
    const summary = document.createElement('summary')
    const title = document.createElement('span')
    title.textContent = group.title
    const count = document.createElement('span')
    count.textContent = String(tools.length)
    summary.append(title, count)
    const list = document.createElement('ul')
    for (const tool of tools) {
      const item = document.createElement('li')
      const button = document.createElement('button')
      button.type = 'button'
      button.textContent = tool.title
      button.dataset.toolId = tool.id
      button.addEventListener('click', () => {
        showTool(tool)
        if (matchMedia('(max-width: 700px)').matches) toolTitle.focus()
      })
      buttons.set(tool.id, button)
      item.append(button)
      list.append(item)
    }
    details.append(summary, list)
    groupList.append(details)
  }

  if (!firstTool) {
    byId('mcp-tool-count').textContent = '工具目录暂时无法读取。刷新工作台后重试。'
    groupList.closest('.mcp-tool-layout').hidden = true
    return
  }
  byId('mcp-tool-count').textContent = `在 DSH 对话中使用 PsyMemory 的 ${buttons.size} 个工具。`
  showTool(firstTool)

  byId('mcp-copy-example').addEventListener('click', async () => {
    const tool = selected
    let status = '示例已复制'
    try {
      await window.workbenchCopy.writeClipboard(tool.prompt, byId('panel-mcp'))
    } catch {
      status = '复制失败，可以手动复制上面的示例。'
    }
    if (selected === tool) copyStatus.textContent = status
  })
})()
