/* Native HTML controls; independent of recall grants and disabled by default. */
(() => {
  'use strict';
  const live = window.dshLiveWorkbench;
  if (!live) return;
  const open = document.createElement('button');
  open.type = 'button';
  open.className = 'text-link';
  open.textContent = '对话整理设置';
  document.querySelector('.header-links').append(open);
  const dialog = document.createElement('dialog');
  dialog.className = 'wb-dialog';
  dialog.setAttribute('aria-labelledby', 'dsh-organization-title');
  dialog.innerHTML = `<form>
    <div class="dialog-top"><h2 id="dsh-organization-title">对话整理设置</h2><button type="button" data-overlay-close aria-label="关闭" title="关闭"></button></div>
    <label><input type="checkbox" disabled> 自动整理新的 DSH 对话</label>
    <p>默认关闭。开启后，仅整理此后新建对话中的用户原话，历史聊天仍需手动导入。明确要求不记录的片段会跳过。</p>
    <p>原文保存在本地；提取需要使用已配置的模型，并遵循现有外发授权。推测进入待复核，长期记忆仍需手动整理。</p>
    <p role="status" aria-live="polite"></p>
    <button type="submit" class="wb-button light" disabled>保存设置</button>
  </form>`;
  document.body.append(dialog);
  const check = dialog.querySelector('input');
  const save = dialog.querySelector('[type=submit]');
  const status = dialog.querySelector('[role=status]');
  let settings = null;
  let busy = false;
  async function request(body) {
    const url = new URL('/__dsh/organization-settings', location.origin);
    url.searchParams.set('store_id', live.storeId);
    const response = await fetch(url, {
      method: body ? 'POST' : 'GET', cache: 'no-store',
      headers: body ? { 'Content-Type': 'application/json' } : {},
      body: body ? JSON.stringify({ ...body, store_id: live.storeId }) : undefined,
    });
    const data = await response.json();
    if (!response.ok) throw Error(data.message || data.error || '无法保存，请重新打开设置后重试。');
    return data;
  }
  function lock() { check.disabled = busy || !settings; save.disabled = busy || !settings; }
  open.onclick = async () => {
    if (dialog.open) return;
    dialog.showModal(); settings = null; busy = true; lock(); status.textContent = '读取设置…';
    try {
      settings = await request(); check.checked = settings.auto_organize.enabled;
      status.textContent = '';
    } catch (error) { status.textContent = error.message; }
    finally { busy = false; lock(); }
  };
  dialog.querySelector('form').onsubmit = async event => {
    event.preventDefault();
    if (busy || !settings) return;
    busy = true; lock(); status.textContent = '保存中…';
    try {
      settings = await request({ enabled: check.checked, expected_revision: settings.auto_organize.revision,
        command_id: 'dsh-organize-' + crypto.randomUUID() });
      check.checked = settings.auto_organize.enabled;
      status.textContent = check.checked ? '已开启，仅处理此后新建的对话。' : '已关闭自动整理，已有内容仍保留。';
    } catch (error) { settings = null; status.textContent = error.message; }
    finally { busy = false; lock(); }
  };
})();
