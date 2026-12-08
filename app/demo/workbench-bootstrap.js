/* Load the private evaluation snapshot only through the local demo server. */
(async()=>{
  document.addEventListener('click',event=>{
    const button=event.target.closest('button[data-overlay-close]');
    button?.closest('dialog')?.close();
  });
  const load=src=>new Promise((resolve,reject)=>{const s=document.createElement('script');s.src=src;s.onload=resolve;s.onerror=()=>reject(Error(`无法加载 ${src}`));document.body.append(s);});
  try{
    await load('./workbench-field-labels.js');
    await load('./workbench-copy.js?v=onboarding-1');
    await load('./archive-timeline.js');
    const dataset=new URLSearchParams(location.search).get('dataset');
    const real=dataset==='real',live=dataset==='live';
    async function loadLiveEnvelope(conversationArchives){
      const response=await fetch('/__dsh/state',{cache:'no-store'});if(!response.ok)throw Error('无法读取实时记忆，请从 DSH 重新打开');
      const envelope=await response.json();
      if(conversationArchives){envelope.conversation_archives=conversationArchives;return envelope;}
      try{
        const chats=await fetch('/__dsh/conversation-import/list?store_id='+encodeURIComponent(envelope.store_id),{cache:'no-store'});
        if(!chats.ok)throw Error('无法读取 AI 对话档案');
        envelope.conversation_archives=(await chats.json()).conversations;
      }catch{envelope.conversation_archives=[];envelope.warnings=[...(envelope.warnings||[]),'AI 对话档案暂时无法读取，请稍后刷新'];}
      return envelope;
    }
    function mergeLiveDelta(previous,delta){
      if(delta.schema!=='psy-memory-dsh-delta/v1'||delta.store_id!==previous.store_id)throw Error('记忆库已切换，请重新打开工作台');
      const patch=delta.patch,events=new Set(delta.event_ids||[]),sources=new Set(delta.source_ids||[]);
      const related=item=>{
        const raw=item?.payload||item?.details||item||{};
        return events.has(String(item?.id||''))||['source_event_ids','evidence_event_ids'].some(key=>(raw[key]||[]).some(id=>events.has(String(id))));
      };
      const affected=new Set(delta.affected_ids||[]);
      for(const key of ['active_model_memories','reviewable_model_memories','confirmed_insights'])
        (previous[key]||[]).filter(related).forEach(item=>affected.add(item.id));
      (previous.graph?.nodes||[]).filter(related).forEach(item=>affected.add(item.id));
      const replace=(before,after,remove)=>{
        const fresh=new Map((after||[]).map(item=>[item.id,item]));
        const kept=(before||[]).flatMap(item=>{
          if(!remove(item))return [item];
          const next=fresh.get(item.id);fresh.delete(item.id);return next?[next]:[];
        });
        return [...kept,...fresh.values()];
      };
      const merged={...previous};
      if(Array.isArray(patch.schema_modes))merged.schema_modes=patch.schema_modes;
      for(const key of ['active_model_memories','reviewable_model_memories','confirmed_insights','confirmed_people','identity_candidates'])
        merged[key]=replace(previous[key],patch[key],item=>affected.has(item.id));
      merged.person_mentions=replace(previous.person_mentions,patch.person_mentions,
        item=>affected.has(item.id)||events.has(item.event_id));
      merged.dashboard={...previous.dashboard,events:replace(previous.dashboard.events,patch.dashboard.events,
        item=>affected.has(item.id)||events.has(item.id))};
      merged.graph={...previous.graph,nodes:replace(previous.graph.nodes,patch.graph.nodes,
        item=>affected.has(item.id)),edges:replace(previous.graph.edges,patch.graph.edges,
        item=>affected.has(item.source_id)||affected.has(item.target_id))};
      merged.archive={...previous.archive,source_archives:replace(previous.archive.source_archives,
        patch.archive.source_archives,item=>sources.has(item.id))};
      merged.review_queues={...previous.review_queues};
      for(const [key,queue] of Object.entries(patch.review_queues)){
        const prior=previous.review_queues[key]||{items:[]};
        merged.review_queues[key]={...prior,...queue,items:replace(prior.items,queue.items,
          item=>affected.has(item.id)||related(item))};
      }
      for(const key of ['current_memory_ids','reviewable_memory_ids'])
        merged[key]=[...(previous[key]||[]).filter(id=>!affected.has(id)),...(patch[key]||[])];
      merged.event_edit_at={...previous.event_edit_at};
      for(const id of events)delete merged.event_edit_at[id];
      Object.assign(merged.event_edit_at,patch.event_edit_at);
      return merged;
    }
    if(live){
      document.querySelectorAll('.header-links a').forEach(link=>link.remove());
      document.querySelector('#discovery-states').setAttribute('aria-label','记忆视图');
      const legend=document.querySelector('.legend .pending')?.parentElement;if(legend?.lastChild)legend.lastChild.textContent='历史未发布更暗';
      const envelope=await loadLiveEnvelope();
      await load('./dsh-live-adapter.js');
      window.dshLiveWorkbench=window.dshLiveAdapter.build(envelope);
      window.loadDshWorkbenchState=async({refreshConversations=true,focusId=null}={})=>{
        if(focusId){
          const response=await fetch('/__dsh/state-delta?focus_id='+encodeURIComponent(focusId),{cache:'no-store'});
          if(!response.ok)throw Error('无法读取更新的记忆，请重试');
          return window.dshLiveAdapter.build(mergeLiveDelta(
            window.dshLiveWorkbench.model.liveEnvelope,await response.json()));
        }
        return window.dshLiveAdapter.build(await loadLiveEnvelope(
          refreshConversations?null:window.dshLiveWorkbench.model.liveEnvelope.conversation_archives));
      };
      window.networkReferenceContent={source:'',photos:[]};
      window.networkReferenceModel=window.dshLiveWorkbench.model;
    }else if(real){
      const response=await fetch('/__demo/fixture.json',{cache:'no-store'});if(!response.ok)throw Error('请通过真实案例演示服务打开此页');
      window.realEvalFixture=await response.json();
      await load('./real-eval-adapter.js');
      window.networkReferenceContent={source:'',photos:[]};
      window.networkReferenceModel=window.realEvalAdapter.build(window.realEvalFixture);
    }else{await load('./network-reference-content.js');await load('./network-reference-model.js');}
    const model=window.networkReferenceModel,copy=window.workbenchCopy;
    Object.assign(model.names,copy.kinds);
    model.nodes.forEach(node=>{node.typeName=node.kind==='schema'&&node.level==='l2'?'图式':node.raw?.mode?copy.field('schema_mode_signals[].mode','图式模式'):model.names[node.kind]||node.typeName;});
    await load('./real-eval-details.js');
    await load('./workbench-discovery.js');
    if(live){
      await load('./graph-local-projection.js');
      await load('./graph-viewport-layout.js?v=graph-constellation-3');
    }
    if(live)await load('./dsh-task-history.js');
    for(const file of ['network-reference-motion.js','network-reference-interactive.js?v=graph-constellation-3','memory-people-review.js','memory-workbench.js?v=project-intro-1'])await load('./'+file);
    const names=window.workbenchFieldNames;
    if(names?.F003)document.querySelector('#tab-graph').textContent=names.F003;
    document.querySelector('.wordmark').href=live?'?dataset=live&view=discovery':real?'?dataset=real&view=discovery':'?view=discovery';
    if(live){
      await load('./dsh-model-setup.js?v=3');
      await load('./dsh-connection-settings.js?v=project-mcp-guide-1');
      await load('/assets/understanding_update.js');
      await load('./dsh-understanding-update.js?v=graph-glow-2');
      const importStyle=document.createElement('link');importStyle.rel='stylesheet';importStyle.href='./ai-conversation-import.css';document.head.append(importStyle);
      await load('./ai-conversation-import.js?v=2');
      document.querySelector('#about-info').textContent='拖动移动图谱，滚轮缩放，点击光点查看内容。';
      document.querySelector('#show-original').hidden=true;
      if(window.dshLiveWorkbench.warnings.length){const note=document.createElement('p');note.className='live-scope-note';note.setAttribute('role','status');note.textContent=window.dshLiveWorkbench.warnings.join('；');document.querySelector('.discovery-heading').after(note);}
    }
    if(real){document.querySelector('#about-info').textContent='点击一个事件，查看它与人物和长期记忆的关系。';document.querySelector('#show-original').hidden=true;}
  }catch(error){
    const message=document.createElement('p');message.className='empty-note';message.setAttribute('role','alert');message.textContent=error.message;document.querySelector('main').prepend(message);
    console.error(error);
  }
})();
