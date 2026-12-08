/* Native HTML adaptation: local settings use the existing Port grant contract. */
(()=>{
  'use strict';
  const live=window.dshLiveWorkbench;
  if(!live)return;
  const open=document.createElement('button');
  open.type='button';open.className='header-settings';open.setAttribute('aria-label','设置');open.title='设置';
  open.innerHTML='<img src="./material-icons/outline_settings_black_24.png" alt="">';
  document.querySelector('.workspace-utilities').append(open);
  const dialog=document.createElement('dialog');
  dialog.setAttribute('data-dsh-no-drag','');
  dialog.className='wb-dialog dsh-setup-dialog';dialog.setAttribute('aria-labelledby','dsh-settings-title');
  dialog.innerHTML=`<div class="dialog-top"><div>
    <div class="dsh-settings-breadcrumb" data-settings-breadcrumb><button type="button" data-settings-home>设置</button><span data-settings-crumb></span></div>
    <h2 id="dsh-settings-title" tabindex="-1">连接提取模型</h2>
    </div><div class="dsh-setup-header-actions">
      <img class="dsh-setup-stars" src="./assets/workbench-stickers/help-constellation.png" alt="">
      <button type="button" data-overlay-close aria-label="关闭" title="关闭"></button></div></div>
  <nav class="dsh-settings-menu" data-settings-section="menu" aria-label="设置" hidden>
    <button type="button" class="wb-button quiet" data-settings-open="model">模型配置</button>
    <button type="button" class="wb-button quiet" data-settings-open="privacy">外部模型授权</button>
    <button type="button" class="wb-button quiet" data-settings-open="grants">记忆读取权限</button>
  </nav>
  <section data-settings-section="model"></section>
  <section data-settings-section="privacy" hidden></section>
  <form id="dsh-settings-form" data-settings-section="grants" hidden>
    <label>连接 <select id="dsh-connection" aria-label="连接"></select></label>
    <div id="dsh-new-connection"><label>连接名称<input id="dsh-connection-name" maxlength="80" value="DSH Desktop" required></label><p>平台：DSH Desktop</p></div>
    <p id="dsh-grant-scope"></p>
    <fieldset id="dsh-grants"><legend>允许 DSH 读取的记忆类型</legend>
      <label><input data-grant="events" type="checkbox"> 事件</label>
      <label><input data-grant="people" type="checkbox"> 人物</label>
      <label><input data-grant="basic_facts" type="checkbox"> 基础信息</label>
      <label><input data-grant="answers" type="checkbox"> 人生回答</label>
      <label><input data-grant="resources" type="checkbox"> 资源</label>
      <label><input data-grant="insights" type="checkbox"> 洞察</label>
      <label>个人模式 <select id="dsh-grant-patterns"><option value="off">不读取</option><option value="summary">仅个人模式</option><option value="with_related_events">个人模式及相关事件</option></select></label>
      <label><input id="dsh-sensitive" type="checkbox"> 允许读取敏感内容</label>
    </fieldset>
    <p>按当前连接已授权的类型读取。模型整理的记忆提取后即可使用；你可以修改原文重新提取，或撤回结果。敏感内容仍遵循这里的读取权限。</p>
    <p>保存后应用于后续查询。关闭不会撤回已经发送给 DSH 的内容。</p>
    <details id="dsh-mcp-connection-parameters" class="workbench-disclosure" hidden>
      <summary>STDIO MCP 连接参数</summary>
      <dl>
        <dt>控制目录（--control-root）</dt>
        <dd><code id="dsh-mcp-control-root"></code></dd>
        <dt>连接 ID（--connection-id）</dt>
        <dd><code id="dsh-mcp-connection-id"></code></dd>
      </dl>
    </details>
    <p id="dsh-settings-status" role="status" aria-live="polite"></p>
    <button type="submit" class="wb-button light">保存权限</button></form>`;
  document.body.append(dialog);
  const grantForm=dialog.querySelector('#dsh-settings-form');
  const select=grantForm.querySelector('#dsh-connection'),check=grantForm.querySelector('#dsh-sensitive'),save=grantForm.querySelector('[type=submit]'),status=grantForm.querySelector('[role=status]');
  const name=grantForm.querySelector('#dsh-connection-name'),newConnection=grantForm.querySelector('#dsh-new-connection'),grantFields=[...grantForm.querySelectorAll('[data-grant]')],patterns=grantForm.querySelector('#dsh-grant-patterns');
  const mcpParameters=grantForm.querySelector('#dsh-mcp-connection-parameters');
  let csrf='',connections=[],busy=false,loaded=false,pendingGrant=null;
  const NEW_CONNECTION='__new__';
  const selected=()=>connections.find(c=>c.id===select.value);
  async function request(path,body){
    const {userId,storeId}=window.dshLiveWorkbench;
    const url=new URL(path,location.origin);url.searchParams.set('user_id',userId);url.searchParams.set('store_id',storeId);
    const headers={};if(csrf)headers['X-PsyMemory-CSRF']=csrf;
    if(body)headers['Content-Type']='application/json';
    const response=await fetch(url,{method:body?'POST':'GET',headers,cache:'no-store',body:body?JSON.stringify({...body,user_id:userId,store_id:storeId}):undefined});
    const data=await response.json();if(!response.ok)throw Error(data.message||'保存失败，请重新打开设置后重试。');return data;
  }
  function render(){
    const c=selected(),creating=select.value===NEW_CONNECTION;
    save.disabled=busy||!loaded;select.disabled=busy||!loaded;grantForm.querySelector('#dsh-grants').disabled=busy||!loaded;
    newConnection.hidden=!creating;name.disabled=!creating||busy||!loaded;name.required=creating;
    save.textContent=creating?'创建连接':'保存权限';
    const labels={events:'事件',people:'人物',basic_facts:'基础信息',answers:'人生回答',resources:'资源',insights:'洞察',patterns:'个人模式'};
    const granted=c?Object.entries(c.grants).filter(([,v])=>v===true||(typeof v==='string'&&v!=='off')).map(([k])=>labels[k]||k):[];
    dialog.querySelector('#dsh-grant-scope').textContent=c?'当前已授权：'+(granted.join('、')||'尚未授权任何记忆类型'):'勾选你允许 DSH 读取的记忆类型，再创建连接。未勾选的类型不会被授权。';
    const runtimeDirectory=window.dshLiveWorkbench.state.runtime_directory;
    mcpParameters.hidden=!loaded||!c||!runtimeDirectory;
    mcpParameters.querySelector('#dsh-mcp-control-root').textContent=mcpParameters.hidden?'':runtimeDirectory.replace(/[\\/]+$/,'')+'/port';
    mcpParameters.querySelector('#dsh-mcp-connection-id').textContent=mcpParameters.hidden?'':c.id;
  }
  function populate(){
    const c=selected();check.checked=!!c?.sensitive;
    grantFields.forEach(field=>{field.checked=c?.grants?.[field.dataset.grant]===true;});
    patterns.value=c?.grants?.patterns||'off';render();
  }
  async function refresh(preferred=select.value){
    const data=await request('/api/port/session');csrf=data.csrf_token;
    connections=data.port.connections.filter(c=>c.status==='active');loaded=true;
    select.replaceChildren(...connections.map((c,i)=>new Option(`${c.name} · ${i+1}`,c.id)),new Option('新建 DSH 连接',NEW_CONNECTION));
    select.value=preferred===NEW_CONNECTION||connections.some(c=>c.id===preferred)?preferred:connections[0]?.id||NEW_CONNECTION;
    populate();
  }
  const setup=window.installDshModelSetup({dialog,request,showSection});
  const heading=dialog.querySelector('#dsh-settings-title');
  let settingsFocus, settingsTrigger;
  async function showSection(section, options){
    const titles={menu:'设置',model:'连接提取模型',privacy:'确认原文授权',grants:'记忆读取权限'};
    const crumbs={model:'模型配置',privacy:'原文授权',grants:'记忆读取权限'};
    dialog.querySelectorAll('[data-settings-section]').forEach(panel=>{
      panel.hidden=panel.dataset.settingsSection!==section;
    });
    dialog.querySelector('[data-settings-breadcrumb]').hidden=section==='menu';
    dialog.querySelector('[data-settings-crumb]').textContent=crumbs[section]?' / '+crumbs[section]:'';
    heading.textContent=titles[section];
    if(dialog.open)heading.focus();
    dialog.scrollTop=0;
    if(section==='model')return setup.openModel(options);
    if(section==='privacy')return setup.openPrivacy();
    if(section!=='grants'||busy)return;
    status.textContent='读取设置…';busy=true;loaded=false;render();
    try{await refresh();status.textContent='';}
    catch(error){status.textContent=error.message;}
    finally{busy=false;render();}
  }
  function openSettings(focus, trigger){
    settingsFocus=focus;
    settingsTrigger=trigger;
    void showSection(focus==='privacy'?'privacy':'model',{embedding:focus==='embedding'});
    if(!dialog.open){dialog.showModal();heading.focus();}
  }
  dialog.querySelector('[data-settings-home]').onclick=()=>void showSection('menu');
  dialog.querySelectorAll('[data-settings-open]').forEach(button=>{
    button.onclick=()=>void showSection(button.dataset.settingsOpen);
  });
  open.onclick=()=>openSettings();
  window.addEventListener('workbench:settings',event=>openSettings(event.detail?.focus,event.detail?.trigger));
  dialog.addEventListener('close',()=>{
    if(settingsTrigger){
      (settingsTrigger.isConnected?settingsTrigger:open).focus({preventScroll:true});
      settingsTrigger=undefined;
    }
    window.dispatchEvent(new CustomEvent('workbench:settings-closed',{detail:{focus:settingsFocus}}));
    settingsFocus=undefined;
  });
  select.onchange=()=>{status.textContent='';pendingGrant=null;populate();};
  grantForm.onsubmit=async event=>{
    event.preventDefault();if(busy||!loaded)return;
    const c=selected(),grants=Object.fromEntries(grantFields.map(field=>[field.dataset.grant,field.checked]));grants.patterns=patterns.value;
    const body={grants,sensitive:check.checked,...(c?{connection_id:c.id,expected_generation:c.generation}:{name:name.value.trim(),platform:'deepseek_harness',expected_generation:0})};
    const fingerprint=JSON.stringify(body);busy=true;render();status.textContent=c?'保存权限中…':'创建连接中…';
    try{
      if(!pendingGrant||pendingGrant.fingerprint!==fingerprint){const preview=await request('/api/port/grants/preview',body);pendingGrant={fingerprint,token:preview.token,command_id:'dsh-grants-'+crypto.randomUUID()};}
      const result=await request('/api/port/grants/commit',{token:pendingGrant.token,command_id:pendingGrant.command_id});pendingGrant=null;
      // Keep the committed identity even if the following snapshot read fails.
      // Retrying must update this connection, rather than create a duplicate.
      connections=connections.filter(item=>item.id!==result.id).concat({...c,...result,name:c?.name||body.name,platform:c?.platform||'deepseek_harness'});
      if(![...select.options].some(option=>option.value===result.id))select.add(new Option(body.name,result.id),select.options.length-1);
      select.value=result.id;
      await refresh(result.id);status.textContent=c?'权限已保存，后续查询按此设置读取。':'连接已创建，后续查询按所选类型读取。';
    }catch(e){status.textContent=e.message;}finally{busy=false;render();}
  };
})();
