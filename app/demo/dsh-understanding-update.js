/* DSH entry for the existing scoped understanding-update workflow. */
(() => {
  'use strict';
  const live = window.dshLiveWorkbench, ui = window.UnderstandingUpdate;
  if (!live?.capabilities.understanding_update?.enabled || !ui) return;
  const open = document.createElement('button');
  open.type = 'button'; open.className = 'wb-button light';
  open.id = 'open-understanding-update'; open.textContent = '洞察';
  document.querySelector('#discovery-actions').append(open);
  const dialog = document.createElement('dialog');
  dialog.setAttribute('data-dsh-no-drag','');
  dialog.className = 'wb-dialog dsh-insight-dialog'; dialog.id = 'understanding-update-dialog';
  dialog.setAttribute('aria-labelledby', 'understanding-update-title');
  dialog.innerHTML = `<div class="dialog-top"><h2 id="understanding-update-title">洞察 · L2 长期记忆</h2>
    <div class="dsh-setup-header-actions"><img class="dsh-setup-stars" src="./assets/workbench-stickers/help-constellation.png" alt="">
    <button type="button" data-overlay-close aria-label="关闭" title="关闭"></button></div></div>
    <p class="dsh-insight-description">用已确认的记忆整理长期模式。</p>
    <section class="dsh-insight-embedding" data-embedding-notice aria-labelledby="insight-embedding-title" hidden>
      <h3 id="insight-embedding-title" data-embedding-heading>向量匹配未启用</h3>
      <p data-embedding-hint></p>
      <button type="button" data-configure-embedding>配置向量模型</button>
    </section>
    <p data-status role="status" aria-live="polite"></p><ul data-steps></ul>
    <p data-error role="alert" hidden></p>
    <div class="review-actions"><button class="wb-button quiet" type="button" data-check>刷新状态</button><button class="wb-button quiet" type="button" data-results hidden>查看整理结果</button><button class="wb-button quiet" type="button" data-stop hidden>停止整理</button><button class="wb-button light" type="button" data-run disabled>开始整理</button></div>`;
  document.body.append(dialog);
  const $ = selector => dialog.querySelector(selector);
  let status = null, operation = null, busy = false, cancelling = false, reading = false, error = '', timer;
  let returnFromSettings = false;
  const commands = new Map();
  const view = () => ui.createUnderstandingUpdateView({status, operation, scope:'l2', actionKind:cancelling?'cancel':null});
  const legacyOperation = () => operation?.subtasks?.some(step => step.task_kind === 'profile_synthesis')
    && (ui.isOperationActive(operation) || ['failed','partially_succeeded','interrupted'].includes(operation.status));
  function publish(next) {
    if (!next) return;
    if (operation?.id === next.id && Number(operation.revision || 0) > Number(next.revision || 0)) return;
    operation = next;
  }
  function render() {
    const current = view();
    const needsConfirmation=status&&!operation&&status.confirmed_event_count===0;
    const vector = status?.embedding;
    const needsPermission = vector?.enabled && vector.configured && !vector.available;
    $('[data-embedding-notice]').hidden = !vector || vector.available || busy || ui.isOperationActive(operation);
    $('[data-embedding-heading]').textContent = needsPermission ? '向量匹配待授权' : '向量匹配未启用';
    $('[data-embedding-hint]').textContent = needsConfirmation
      ? '确认事件后，向量匹配能帮你找到说法不同、意思相近的经历。'
      : '可以继续整理。开启后，更容易找到说法不同、意思相近的经历。';
    $('[data-configure-embedding]').textContent = needsPermission ? '确认外发授权' : '配置向量模型';
    $('[data-status]').textContent = legacyOperation()?'旧版任务包含画像步骤。请停止旧任务，再开始 L2 整理。':needsConfirmation?'请先在「记忆」页确认事件，再开始整理。':busy && !operation ? '正在开始整理…' : current.summary;
    $('[data-run]').textContent = current.primaryAction.action === 'continue' ? '继续整理' : '开始整理';
    $('[data-run]').disabled = busy || reading || Boolean(error) || needsConfirmation || legacyOperation() || current.primaryAction.disabled;
    $('[data-stop]').hidden = !current.cancelAction.visible;
    $('[data-stop]').disabled = current.cancelAction.disabled;
    $('[data-check]').disabled = reading;
    $('[data-results]').hidden = !operation || ui.isOperationActive(operation);
    $('[data-error]').textContent = error; $('[data-error]').hidden = !error;
    $('[data-steps]').replaceChildren(...current.steps.map(step => {
      const li = document.createElement('li');
      li.textContent = `${step.shortLabel}：${step.statusLabel}${step.errorMessage ? ' · ' + step.errorMessage : ''}`;
      return li;
    }));
  }
  async function request(path, body) {
    const url = new URL(path, location.origin);
    url.searchParams.set('user_id', live.userId); url.searchParams.set('store_id', live.storeId);
    const response = await fetch(url, {cache:'no-store', ...(body ? {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({...body,user_id:live.userId,store_id:live.storeId}),
    } : {})});
    const data = await response.json();
    if (!response.ok) throw Error(data.message || data.error || '读取或整理失败，请刷新状态后重试');
    return data;
  }
  function schedule() {
    clearTimeout(timer);
    if (dialog.open && !error && (busy || ui.isOperationActive(operation))) timer = setTimeout(check, 1500);
  }
  async function check() {
    if (reading) return;
    reading = true; error = ''; render();
    try {
      status = await request('/api/understanding-update/status');
      const persisted = status.active_operation || status.recoverable_operation;
      if (persisted) publish(persisted);
      else if (operation?.id) publish((await request('/api/v1/understanding-update-operations/' + encodeURIComponent(operation.id))).operation);
    } catch (failure) { error = failure.message; }
    finally { reading = false; render(); schedule(); }
  }
  async function command(action) {
    if (action !== 'cancel' && (busy || $('[data-run]').disabled)) return;
    const current = view();
    if (action === 'cancel' && (cancelling || current.cancelAction.disabled || !current.cancelAction.visible)) return;
    const target = current.operation;
    const key = `${action}:${target?.id || 'new'}`;
    if (!commands.has(key)) commands.set(key, 'dsh-update:' + crypto.randomUUID());
    const path = action === 'start' ? '/api/understanding-update/run' : `/api/v1/understanding-update-operations/${encodeURIComponent(target.id)}/${action === 'continue' ? 'retry' : 'cancel'}`;
    if (action === 'cancel') cancelling = true;
    else busy = true;
    error = ''; render(); schedule();
    try {
      publish((await request(path, {command_id:commands.get(key),...(action==='continue'?{task_scope:'l2'}:{})})).operation);
      commands.delete(key);
      status = await request('/api/understanding-update/status');
    } catch (failure) { error = failure.message; }
    finally { if (action === 'cancel') cancelling = false; else busy = false; render(); schedule(); }
  }
  open.onclick = () => { dialog.showModal(); void check(); };
  dialog.addEventListener('close', () => clearTimeout(timer));
  $('[data-configure-embedding]').onclick = () => {
    const vector = status?.embedding;
    const focus = vector?.enabled && vector.configured ? 'privacy' : 'embedding';
    returnFromSettings = true;
    dialog.close();
    window.dispatchEvent(new CustomEvent('workbench:settings', {detail:{focus}}));
  };
  window.addEventListener('workbench:settings-closed', () => {
    if (!returnFromSettings) return;
    returnFromSettings = false;
    dialog.showModal();
    $('[data-configure-embedding]').focus();
    void check();
  });
  $('[data-check]').onclick = () => void check();
  $('[data-run]').onclick = () => void command(view().primaryAction.action);
  $('[data-stop]').onclick = () => void command('cancel');
  $('[data-results]').onclick = () => {
    const url = new URL(location.href);
    url.searchParams.set('view','discovery'); url.searchParams.set('status','review'); url.searchParams.delete('filter');
    location.assign(url);
  };
})();
