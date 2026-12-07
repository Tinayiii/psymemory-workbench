/* Local file previews and explicit imports; no model call during upload. */
(() => {
  'use strict';
  const live = window.dshLiveWorkbench;
  if (!live) return;
  const prefix = '/__dsh/conversation-import/';
  const el = (tag, text, cls) => { const n = document.createElement(tag); if (text) n.textContent = text; if (cls) n.className = cls; return n; };
  const pane = document.querySelector('#ai-import-pane');
  pane.classList.add('ai-import-pane');
  const tabs = el('div', '', 'ai-import-actions');
  const uploadTab = el('button', '导入对话', 'wb-button'), libraryTab = el('button', '已导入', 'wb-button');
  uploadTab.type='button';libraryTab.type='button';uploadTab.setAttribute('aria-pressed','true');libraryTab.setAttribute('aria-pressed','false');
  tabs.append(uploadTab, libraryTab); pane.append(tabs);
  const upload = el('section'), library = el('section'); library.hidden = true;
  const label = el('label', '选择文件（可多选）'), input = el('input');
  const picker = el('div', '', 'archive-file-picker');
  const browse = el('label', '选择文件', 'wb-button quiet');
  const selection = el('span', '未选择任何文件');
  input.id = label.htmlFor = browse.htmlFor = 'conversation-import-files';
  selection.id = 'conversation-file-selection';
  selection.setAttribute('aria-live', 'polite');
  input.setAttribute('aria-describedby', selection.id);
  input.type = 'file'; input.multiple = true; input.accept = '.json,.zip,.md,.txt';
  picker.append(input, browse, selection);
  upload.append(label, picker, el('p', 'ChatGPT / Claude 导出 JSON 或 ZIP；Markdown / TXT 需标注用户与助手。单文件不超过 32 MiB，每批最多 10 个。'), el('p', '先将对话保存在本地，再选择是否提取。提取以你的原话和明确确认为依据，相关 AI 回复用来理解对话。'));
  const formatHelp=el('details');formatHelp.append(el('summary','Markdown / TXT 格式示例'),el('pre','User:\n今天的经历……\nAssistant:\nAI 的回复……\nUser:\n我的进一步想法……'));upload.append(formatHelp);
  const previewRows = el('div', '', 'ai-import-list'), save = el('button', '导入所选对话', 'wb-button light'); save.disabled = true;
  upload.append(previewRows, save);
  const libraryRows = el('div', '', 'ai-import-list'), extract = el('button', '提取所选对话', 'wb-button light'); extract.disabled = true;
  library.append(el('p', '选择对话后，工作台会按原文外发授权，把你的原话和相关 AI 回复发给你配置的模型。只有你的表达和明确确认可以作为证据。'), libraryRows, extract);
  const status = el('p'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
  const detail = el('section', '', 'ai-import-detail'); detail.hidden = true;
  const taskStatus=el('p'), refreshTask=el('button','刷新提取状态','text-link'), refreshPage=el('button','查看最新结果','text-link'), openSettings=el('button','前往设置并修复','text-link');
  refreshTask.hidden=true;refreshPage.hidden=true;openSettings.hidden=true;refreshPage.onclick=()=>location.reload();openSettings.onclick=()=>{document.querySelector('#import-dialog').close();window.dispatchEvent(new CustomEvent('workbench:settings',{detail:{focus:'privacy'}}));};
  pane.append(upload, library, status, taskStatus, refreshTask, refreshPage, openSettings, detail);
  let busy = false, previews = [], saved = [];
  const taskKey='psy-ai-import-task:'+live.storeId;let operationId=null;
  try{operationId=sessionStorage.getItem(taskKey);refreshTask.hidden=!operationId;}catch{}
  refreshTask.onclick=async()=>{
    if(!operationId)return;refreshTask.disabled=true;
    try{const url=`/api/v1/extraction-operations/${encodeURIComponent(operationId)}?user_id=${encodeURIComponent(live.userId)}&store_id=${encodeURIComponent(live.storeId)}`;
      const response=await fetch(url,{cache:'no-store'}),data=await response.json();if(!response.ok)throw Error(data.error||'无法读取任务');
      const op=data.operation,labels={queued:'排队中',running:'提取中',succeeded:'提取完成',partially_succeeded:'部分完成',failed:'提取失败',interrupted:'提取已中断'};
      taskStatus.textContent=`提取任务：${labels[op.status]||op.status}${op.error?.message?' · '+op.error.message:''}`;
      openSettings.hidden=op.status!=='failed'||!/模型提取已阻断|外部模型隐私策略/.test(op.error?.message||'');
      refreshPage.hidden=!['succeeded','partially_succeeded'].includes(op.status);
    }catch(error){taskStatus.textContent=error.message;}finally{refreshTask.disabled=false;}
  };
  const picked = container => [...container.querySelectorAll('input[type=checkbox]:checked')];
  function lock(value) {
    busy = value; input.disabled = value; uploadTab.disabled = value; libraryTab.disabled = value;
    previewRows.querySelectorAll('input').forEach(n => { n.disabled = value; });
    libraryRows.querySelectorAll('input').forEach(n => { n.disabled = value || n.dataset.available === 'false'; });
    save.disabled = value || !picked(previewRows).length; extract.disabled = value || !picked(libraryRows).length;
  }
  async function request(action, body) {
    const url = new URL(prefix + action, location.origin); url.searchParams.set('store_id', live.storeId);
    const response = await fetch(url, {method: body ? 'POST' : 'GET', cache:'no-store',
      headers: body ? {'Content-Type':'application/json'} : {}, body: body ? JSON.stringify({...body, store_id:live.storeId}) : undefined});
    const data = await response.json(); if (!response.ok) throw Error(data.error || data.message || '请求失败'); return data;
  }
  const readFile = file => new Promise((resolve, reject) => {
    const reader = new FileReader(); reader.onload = () => resolve(String(reader.result).split(',')[1]); reader.onerror = () => reject(Error('无法读取文件')); reader.readAsDataURL(file);
  });
  async function showDetail(load) {
    detail.hidden = false; detail.replaceChildren(el('p', '读取对话…'));
    try {
      const data = await load(); detail.replaceChildren(el('h3', data.title || '未命名对话'));
      const roles = {user:'我',assistant:'AI',system:'系统',tool:'工具'};
      for (const message of data.messages || []) {
        const item = el('article'); item.append(el('strong', roles[message.role] || '未知角色'), el('p', message.text)); detail.append(item);
      }
    } catch (error) { detail.replaceChildren(el('p', error.message)); }
  }
  function row(container, id, text, view, available=true, checked=false) {
    const wrap = el('div', '', 'ai-import-row'), label = el('label'), check = el('input'); check.type = 'checkbox'; check.value = id; check.checked = checked && available; check.disabled = !available; check.dataset.available = String(available);
    check.onchange = () => lock(busy); label.append(check, document.createTextNode(text));
    const button = el('button', '阅读', 'text-link'); button.type='button'; button.onclick = () => showDetail(view); wrap.append(label, button); container.append(wrap);
  }
  function showUpload() { upload.hidden = false; library.hidden = true; detail.hidden = true; status.textContent = '';uploadTab.setAttribute('aria-pressed','true');libraryTab.setAttribute('aria-pressed','false'); }
  async function showLibrary() {
    upload.hidden = true; library.hidden = false; detail.hidden = true;uploadTab.setAttribute('aria-pressed','false');libraryTab.setAttribute('aria-pressed','true');lock(true); status.textContent='读取已导入对话…';
    try {
      saved = (await request('list')).conversations; libraryRows.replaceChildren();
      const reasons={no_user_messages:'没有用户表达',source_missing:'原文已移除',source_modified:'原文已修改',needs_review:'需要先校对',pending_reextract:'待重新提取',already_extracted:'已提取',unavailable:'暂不可提取'};
      for (const item of saved) row(libraryRows, item.id, `${item.title || '未命名对话'} · ${item.message_count} 条消息 · ${item.extractable_source_count ? '可提取' : reasons[item.blocked_reason] || '暂不可提取'}`, () => getDetail(item.id), item.extractable_source_count > 0);
      status.textContent = saved.length ? `共 ${saved.length} 条对话。` : '还没有导入 AI 对话。';
    } catch (error) { status.textContent=error.message; }
    finally { lock(false); }
  }
  // Use URL search parameters for details, never embed untrusted file names into HTML.
  const getDetail = id => fetch(`${prefix}detail?store_id=${encodeURIComponent(live.storeId)}&id=${encodeURIComponent(id)}`, {cache:'no-store'}).then(async r => {const d=await r.json();if(!r.ok)throw Error(d.error||'读取失败');return d;});
  uploadTab.onclick = showUpload; libraryTab.onclick = showLibrary;
  input.onchange = async () => {
    if (busy) return;
    const files = [...input.files]; previews=[]; previewRows.replaceChildren(); detail.hidden=true;
    selection.textContent = window.workbenchFileSelectionLabel(files);
    selection.title = files.map(file => file.name).join('\n');
    if (files.length > 10) {status.textContent='每批最多 10 个文件，请重新选择。';lock(false);return;}
    lock(true); const errors=[];
    for (const file of files) {
      status.textContent=`正在本地解析：${file.name}`;
      try {
        if (file.size > 32*1024*1024) throw Error('超过 32 MiB 限制');
        const batch = await request('preview', {filename:file.name,data_base64:await readFile(file)}); const group = previews.length; previews.push(batch);
        for (const item of batch.conversations) row(previewRows, `${group}:${item.index}`, `${item.title || file.name} · ${item.created_at?.slice(0,10) || '日期未知'} · ${item.message_count} 条消息（你的表达 ${item.user_message_count} 条）`, () => request('preview-detail',{token:batch.token,index:item.index}), true, true);
        for (const issue of batch.issues || []) errors.push(`${file.name}：${issue.message}`);
      } catch (error) {errors.push(`${file.name}：${error.message}`);}
    }
    status.textContent = [`识别 ${previewRows.children.length} 条对话，尚未保存。`,...errors].join('\n'); lock(false);
  };
  save.onclick = async () => {
    if (busy) return; const selection=picked(previewRows).map(n=>n.value.split(':').map(Number));lock(true); const counts={imported:0,duplicate:0,failed:0}, errors=[];
    for (let group=0; group<previews.length; group++) {
      const indices=selection.filter(v=>v[0]===group).map(v=>v[1]);if(!indices.length)continue;
      try {const data=await request('commit',{token:previews[group].token,selected_indices:indices}); for(const item of data.results){counts[item.status]=(counts[item.status]||0)+1;if(item.error)errors.push(item.error.message||String(item.error));}}
      catch(error){counts.failed+=indices.length;errors.push(error.message);}
    }
    status.textContent=`已导入 ${counts.imported} 条，重复 ${counts.duplicate} 条，失败 ${counts.failed} 条。可在「已导入」中选择对话提取。\n${errors.join('\n')}`;
    window.dispatchEvent(new CustomEvent('workbench:conversations-changed'));lock(false);
  };
  extract.onclick = async () => {
    if (busy) return; const ids=picked(libraryRows).map(n=>n.value);
    if(ids.length>20){status.textContent='每次最多提取 20 条对话。';return;}
    lock(true);status.textContent='正在提交提取任务…';
    try {const data=await request('extract',{conversation_ids:ids});const op=data.operation;operationId=op?.operation_id||op?.id;
      try{sessionStorage.setItem(taskKey,operationId);}catch{}
      refreshTask.hidden=false;status.textContent='已提交提取任务。可以关闭此窗口，稍后刷新提取状态。完成后到「记忆」复核。';await refreshTask.onclick();}
    catch(error){status.textContent=error.message;}finally{lock(false);}
  };
  window.aiConversationImport = {getDetail, list:()=>request('list'), showUpload, showLibrary};
})();
