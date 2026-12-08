/* Frontend-only workspace. All examples and review changes live in this page. */
(() => {
  'use strict';
  const $=s=>document.querySelector(s),model=window.networkReferenceModel;
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const copy=window.workbenchCopy,query=new URLSearchParams(location.search),live=window.dshLiveWorkbench||null;
  const workspaceTabs=$('.workspace-tabs');
  const views=Array.from(workspaceTabs.querySelectorAll('[data-workspace]'),tab=>tab.dataset.workspace);
  const stickerDirectory=new URL('./assets/workbench-stickers/',location.href).href;
  const resume=live&&history.state?.psyReviewResume?.storeId===live.storeId?history.state.psyReviewResume:null;
  if(resume)history.replaceState({...history.state,psyReviewResume:null},'',location.href);
  const state={view:views.includes(query.get('view'))?query.get('view'):'discovery',filter:query.get('filter')||'all',mode:query.get('view')==='review'||query.get('status')==='review'?'review':'all',sourceId:null,returnTo:null,archiveQuery:'',lastReview:null,discoveryPage:resume?.page||0,discoveryTotalCount:null};
  let selectedPersonItemId=resume?.personId||null;
  let selectedSchemaKey=null,selectedCopingStyle=null,schemaModesExpanded=false;
  let selectedPatternItemId=null;
  let refreshTail=Promise.resolve();
  function reloadPreservingView({refreshConversations=true,focusId=null,singleCard=false}={}){
    if(!live)return Promise.resolve();
    const scrollTop=$('#panel-discovery').scrollTop;
    const refresh=refreshTail.catch(()=>{}).then(async()=>{
      const fresh=await window.loadDshWorkbenchState({refreshConversations,focusId});
      if(fresh.storeId!==live.storeId)throw Error('记忆库已切换，请重新打开工作台');
      Object.assign(model,fresh.model);
      Object.assign(model.names,copy.kinds);
      model.nodes.forEach(node=>{node.typeName=node.kind==='schema'&&node.level==='l2'?'图式':node.raw?.mode?copy.field('schema_mode_signals[].mode','图式模式'):model.names[node.kind]||node.typeName;});
      window.projectGraphLocal?.();
      Object.assign(live,fresh,{model});
      window.networkReferenceModel=model;
      sources.splice(0,sources.length,...structuredClone(fresh.sources));
      reviews.splice(0,reviews.length,...structuredClone(fresh.reviews));
      liveDataChanged=false;
      personReviewPage=null;personReviewItem=null;
      if($('#discovery-dialog').open)$('#discovery-dialog').close();
      if($('#discovery-withdraw-dialog').open)$('#discovery-withdraw-dialog').close();
      renderReviews({updateCards:singleCard,updatedId:focusId});
      renderArchive();
      window.networkReferenceUI?.refresh?.();
      $('#panel-discovery').scrollTop=scrollTop;
    });
    refreshTail=refresh;
    return refresh;
  }
  if(live&&query.get('view')==='review')state.mode='review';
  let liveDataChanged=false,archiveSelected=false;
  window.addEventListener('workbench:memory-changed',()=>{liveDataChanged=true;});
  const sources=live ? structuredClone(live.sources) : window.realEvalFixture ? structuredClone(window.realEvalFixture.sources).map(s=>({...s,date:s.date||'时间待确认',text:s.text||s.content||''})) : model.events.map(e=>({id:e.id,title:e.title,date:e.date,text:e.text,raw_ref:`demo-diary-${e.date.replaceAll('.','')}.md#${e.id}`,verification_status:e.id==='e5'?'unreviewed':'user_confirmed',extraction_status:'extracted',eventId:e.id}));
  const archiveStorageKey=window.realEvalFixture ? `psy-real-eval-${window.realEvalFixture.dataset_id||'reviewed-v3'}-sources` : 'psy-demo-folder-archive-v1';
  if(!live)try { const saved=JSON.parse(localStorage.getItem(archiveStorageKey)||'null');if(Array.isArray(saved)&&saved.every(s=>s&&['id','title','text','date'].every(k=>typeof s[k]==='string'))){sources.splice(0,sources.length,...saved);} } catch {}
  const draftDate=(title,text)=>window.dshArchiveTimeline.display(window.dshArchiveTimeline.originalDates({title},text));
  if(!live)for(const source of sources){
    if(source.raw_ref?.startsWith('demo-import/'))Object.assign(source,draftDate(source.title,source.text));
  }
  const persistSources=()=>{if(live)return false;try{localStorage.setItem(archiveStorageKey,JSON.stringify(sources));return true;}catch{return false;}};
  const discovery=window.workbenchDiscovery;
  const categories=[['all','全部'],...(live?[['basic_fact','用户基础信息'],['event','事件']]:[]),...discovery.categoryKeys.map(key=>[key,key==='schema'?'图式':copy.kinds[key]])];
  const categoryGuide={
    all:{layer:'L1 / L2',emptyTitle:'暂无已提取的记忆内容。',description:'到「档案」页面完成「导入」或「提取」。'},
    basic_fact:{layer:'L1',emptyTitle:'暂无用户基础信息',description:'原文中明确说出的个人信息会显示在这里。'},
    event:{layer:'L1',emptyTitle:'暂无事件',description:'从档案提取记忆后，可以在这里回看具体经历。'},
    insight:{layer:'L1',emptyTitle:'暂无事件洞察',description:'回看模型提出的理解，并结合原文核对。'},
    chain:{layer:'L1',emptyTitle:'暂无单次反应链',description:'按顺序回看触发、想法、情绪、行动和结果。'},
    meaning:{layer:'L1',emptyTitle:'暂无意义记录',description:'回看你在原文中写下的理解。'},
    person:{layer:'L1 / L2',emptyTitle:'暂无人物记录',description:'在这里核对提及，确认人物身份。'},
    resource:{layer:'L1 / L2',emptyTitle:'暂无资源',description:'记录曾经给你支持的做法、关系与条件。'},
    answer:{layer:'L1 / L2',emptyTitle:'暂无人生价值阐述',description:'回看你对重要人生问题的回答，以及结合多次经历形成的整理。'},
    pattern:{layer:'L2',emptyTitle:'暂无长期模式',description:'查看多次经历中反复出现的反应，并回看对应的证据事件。'},
    schema:{layer:'L2',emptyTitle:'暂无图式线索',description:'结合事件线索，核对可能反复出现的应对方式。'},
  };
  if(!categories.some(([key])=>key===state.filter))state.filter='all';
  const records=live ? structuredClone(live.reviews) : window.realEvalFixture ? structuredClone(window.realEvalFixture.reviews||[]) : [
    {id:'rv-event',kind:'event',eventId:'e1',title:'作品面试后的那段对话',basis:'“面试时听到作品还不够成熟，我一下子紧张起来，胸口发紧。”',proposal:'听到作品评价后感到紧张，先沉默了一会儿，再把问题记下来。'},
    {id:'rv-person',kind:'person',eventId:'e1',title:'这处“林老师”指向谁？',basis:'“林老师让我先说自己最想保留什么。”',proposal:'这处人物提及指向你在创作交流中认识的林老师。'},
    {id:'rv-insight',kind:'insight',eventId:'e1',title:'面对评价时的自我怀疑',basis:'听到作品评价后紧张，并担心自己准备不足。原文没有直接说出作品评价与自我价值的关系。',proposal:'被评价作品时，你可能也在担心自己不够好。'},
    {id:'rv-resource',kind:'resource',eventId:'e2',title:'沿河散步',basis:'“走了一会儿，呼吸慢下来，脑子也没有那么乱了。”',proposal:'这一次沿河散步帮助你平静下来；这段经历本身不代表它每次都会有效。'},
    {id:'rv-answer',kind:'answer',eventId:'e3',title:'保留自己的创作节奏',basis:'“也许我更愿意慢慢打磨，而不是一味追赶别人。”',proposal:'我更愿意慢慢打磨自己的作品，而不是一味追赶别人。'},
    {id:'rv-pattern',kind:'pattern',eventId:'e7',title:'先停下来，再表达需要',basis:'晚饭时先停顿再提出休息；周末安排里也先停下来，再拒绝额外事情。',proposal:'感到负担时，你可能会先停一下，再表达自己的需要。'},
    {id:'rv-source',kind:'source',eventId:'e5',title:'核对原文：展览筹备的下午',basis:'当前原文来自一段示例日记，尚需核对字句。',proposal:'筹备展览时，我担心自己的作品还不成熟。'},
    {id:'rv-doctor',kind:'person',eventId:'e8',title:'“医生”的身份还没有确定',basis:'“复诊前，我有几件事想问医生。”',proposal:'当前只保留这次事件中的“医生”称呼，不关联到已有的人物资料。'}
  ];
  const reviews=live ? records : discovery.prepareReviews(records,model);
  if(window.realEvalFixture){
    model.events.forEach(event=>event.children.map(id=>model.byId.get(id)).filter(n=>n.kind==='who').forEach(n=>reviews.push({id:`review-${n.id}`,kind:'person',eventId:event.id,title:n.title,basis:n.raw?.evidence_text||event.text,proposal:n.title,raw:n.raw||{mention_text:n.title},provenance:event.provenance,graphNodeId:n.id})));
  }
  const statusText=copy.status;
  const peopleReview=window.createPeopleReview({model,reviews,redraw:renderReviews,commit:decide,invalidateUndo:()=>{state.lastReview=null;$('#workbench-toast').hidden=true;}});
  const discoveries=()=>window.workbenchDiscovery.build({reviews,model,people:peopleReview.getPeople()});
  function syncSummary(){
    const count=state.discoveryTotalCount??discoveries().length;
    const archiveCount=`${sources.length} 份原文`;
    const summaries={archive:archiveCount,discovery:`${count} 条内容`,graph:`${model.events.length} 个事件`};
    $('#workspace-summary').textContent=summaries[state.view]||'';
    $('#archive-count').textContent=archiveCount;
    $('#open-extract').hidden=sources.length===0;
    $('#discovery-count').textContent=`${count} 条内容`;
    $('#graph-count').textContent=`${model.events.length} 个事件`;
  }
  function setView(view,{focus=false}={}){
    if(!views.includes(view))return;state.view=view;document.body.dataset.workspaceView=view;
    for(const key of views)$(`#panel-${key}`).hidden=key!==view;
    for(const key of views){
      const tab=$(`#tab-${key}`);
      tab.setAttribute('aria-selected',String(key===view));
      tab.tabIndex=key===view?0:-1;
    }
    updateURL();
    if(focus)$(`#tab-${view}`).focus();
    if(live&&liveDataChanged&&(view==='discovery'||view==='graph')){void reloadPreservingView().catch(error=>{console.error(error);});return;}
    $('#graph-info').hidden=true;$('#about-control').setAttribute('aria-expanded','false');
    syncSummary();window.dispatchEvent(new CustomEvent('workbench:view',{detail:{view}}));
  }
  function updateURL(){const url=new URL(location.href);url.searchParams.set('view',state.view);if(state.view==='archive'&&state.sourceId)url.searchParams.set('source',state.sourceId);else url.searchParams.delete('source');if(state.mode==='review')url.searchParams.set('status','review');else url.searchParams.delete('status');if(state.filter!=='all')url.searchParams.set('filter',state.filter);else url.searchParams.delete('filter');url.searchParams.delete('layer');history.replaceState(history.state,'',url);}
  function openEvent(id){setView('graph');requestAnimationFrame(()=>window.networkReferenceUI.openNode(id));}
  function openSource(id,fromGraph=false){
    id=model.byId.get(id)?.sourceId||id;if(!sources.some(s=>s.id===id))return;
    state.archiveQuery='';state.sourceId=id;state.sourceRequest=(state.sourceRequest||0)+1;state.returnTo=fromGraph?'graph':state.view==='archive'?null:state.view;setView('archive');renderArchive();
    $('#archive-frame').focus();
  }
  function renderArchive(){
    $('#archive-frame').contentWindow?.postMessage({type:'archive:refresh'},location.origin);syncSummary();
  }
  function archiveEntries(){
    const examplePeople=live?[]:peopleReview.getPeople();
    const firstEventBySource=new Map();
    for(const event of model.events){
      if(event.sourceId&&!firstEventBySource.has(event.sourceId))firstEventBySource.set(event.sourceId,event);
    }
    return [...sources].sort((a,b)=>b.date.localeCompare(a.date)).map(source=>{
      const event=model.byId.get(source.eventId)||firstEventBySource.get(source.id);
      const confirmedPeople=live?source.confirmedPeople||[]:examplePeople
        .filter(person=>person.events.includes(event?.id)).map(({id,name})=>({id,name}));
      return {id:source.id,title:source.title,date:source.date.replaceAll('.','-'),dateBasis:source.dateBasis,body:source.text.split(/\n\n+/),
        person:event?.who?.map(person=>person[0]).join('、')||'未标注人物',confirmedPeople,
        emotion:event?.feelings?.[0]||'未标注情绪'};
    });
  }
  window.workbenchArchive={
    extractionSources:id=>{const item=sources.find(s=>s.id===id);return item?.conversation?{conversation:true,ids:item.raw?.projection_source_ids||[]}:{conversation:false,ids:[id]};},
    load:async id=>{const item=sources.find(s=>s.id===id);if(!item?.conversation)return null;
      const data=await window.aiConversationImport.getDetail(id),roles={user:'我',assistant:'AI',system:'系统',tool:'工具'};
      return data.messages.map(m=>`${roles[m.role]||'未知角色'}${m.created_at?' · '+m.created_at:''}\n${m.text}`);},
    read:()=>({entries:archiveEntries(),query:state.archiveQuery,sourceId:state.sourceId,sourceRequest:state.sourceRequest||0,returnTo:state.returnTo,editable:!live,stickerDirectory,
      needsModelSetup:window.dshLiveWorkbench?.state.model_setup_required===true}),
    openGuide:openMemoryGuide,
    openModelSetup:trigger=>window.dispatchEvent(new CustomEvent('workbench:settings',{detail:{trigger}})),
    setQuery:value=>{state.archiveQuery=String(value||'');},
    save:(id,title,text)=>{const item=sources.find(s=>s.id===id);if(!item||!title.trim()||!text.trim())return false;const before={...item};Object.assign(item,{title,text,verification_status:'unreviewed',extraction_status:'stale'});if(item.raw_ref?.startsWith('demo-import/'))Object.assign(item,draftDate(title,text));if(!persistSources()){Object.assign(item,before);return false;}renderArchive();return true;},
    returnToGraph:()=>{const back=state.returnTo||'graph';state.sourceId=null;state.returnTo=null;setView(back);}
  };
  function syncArchiveOverlayWidth(){
    const root=$('#archive-frame').contentDocument?.documentElement;
    root?.style.setProperty('--workbench-viewport-width',`${document.documentElement.clientWidth}px`);
  }
  $('#archive-frame').addEventListener('load',()=>{syncArchiveOverlayWidth();renderArchive();});
  window.addEventListener('workbench:model-setup-saved',event=>{
    if(!window.dshLiveWorkbench)return;
    window.dshLiveWorkbench.state.model_setup_required=!event.detail.hasApiKey;
    renderArchive();
  });
  window.addEventListener('resize',syncArchiveOverlayWidth);
  window.addEventListener('message',event=>{
    if(event.origin!==location.origin||event.source!==$('#archive-frame').contentWindow)return;
    if(event.data?.type==='archive:selection'){
      archiveSelected=event.data.selected===true;
      $('#open-extract').dataset.sourceSelected=String(archiveSelected);
    }
    if(event.data?.type==='archive:height'&&Number.isFinite(event.data.height))$('#archive-frame').style.height=`${Math.max(300,Math.ceil(event.data.height)+2)}px`;
    if(event.data?.type==='archive:modal-state'){
      const open=event.data.open===true;
      $('#panel-archive').classList.toggle('archive-modal-open',open);
      document.documentElement.classList.toggle('archive-modal-active',open);
      document.body.classList.toggle('archive-modal-active',open);
    }
    if(event.data?.type==='archive:source-updated'){
      const item=sources.find(source=>source.id===event.data.id);
      if(item&&typeof event.data.content==='string'){
        const changed=item.text!==event.data.content||(event.data.title&&item.title!==event.data.title);
        item.text=event.data.content;
        if(typeof event.data.title==='string'&&event.data.title.trim())item.title=event.data.title;
        if(live&&changed){
          liveDataChanged=true;
          const timeline=window.dshArchiveTimeline;
          Object.assign(item,timeline.display(timeline.originalDates({...item.raw,title:item.title},item.text)));
        }
        renderArchive();
      }
    }
  });
  window.addEventListener('workbench:conversations-changed',async()=>{
    try{await reloadPreservingView();}
    catch(error){$('#import-receipt').textContent=error.message;$('#import-receipt').hidden=false;}
  });
  function cardContent(item,text){
    if(item.kind==='chain'){
      const entries=discovery.chainEntries(item.raw);
      if(entries.length)return `<dl class="chain-preview">${entries.map(([label,value])=>`<dt>${esc(label)}</dt><dd>${esc(value)}</dd>`).join('')}</dl>`;
      text=item.text||item.proposal;
      if(!text||text==='单次反应链')text='尚未记录反应链细节';
    }
    return `<p class="discovery-text">${esc(text||'查看详情')}</p>`;
  }
  function reviewCard(item){
    const kind=categories.find(([key])=>key===item.kind)?.[1]||'理解';
    const layer=['l2','l3'].includes(item.layer)?item.layer:'l1';
    const status=item.decision?statusText[item.decision]:'待确认';
    const actions=live&&item.liveReview&&!item.decision?`<div class="discovery-icon-actions">${reviewIcon(item,'rejected','delete_outline','不采用这条候选')}${reviewIcon(item,'edit','edit_square','修正这条候选')}${reviewIcon(item,'accepted','check_circle_outline','确认这条候选')}</div>`:'';
    return `<article class="discovery-card" data-review-id="${esc(item.id)}" data-memory-layer="${layer}"><header><span class="discovery-kind">${esc(kind)} <span class="memory-layer-tag">${layer.toUpperCase()}</span></span><span class="review-status">${esc(sourceLabel(item))} · ${esc(status)}</span></header><h3>${esc(item.title||kind)}</h3>${evidenceChangeNote(item)}${cardContent(item,item.proposal||item.basis)}<p class="live-action-status" role="status"></p><footer class="discovery-card-foot"><button type="button" class="text-link" data-open-review="${esc(item.id)}">查看详情</button>${actions}</footer></article>`;
  }
  function reviewIcon(item,decision,icon,label){
    const action=decision==='edit'?`data-open-review-edit="${esc(item.id)}"`:`data-review-decision="${decision}" data-review-item="${esc(item.id)}"`;
    return `<button type="button" class="discovery-icon-button" ${action} title="${label}" aria-label="${label}"><img src="./material-icons/${icon}.png" alt=""></button>`;
  }
  function reviewDetail(item){
    const inferred=['insight','pattern'].includes(item.kind),name=categories.find(c=>c[0]===item.kind)?.[1]||'理解';
    const readonly=live&&!item.liveReview;
    return `<article class="review-sheet" data-review-id="${esc(item.id)}"><header class="review-sheet-head"><div><span class="review-type">${esc(name)}</span><h3>${esc(item.title)}</h3></div><span class="review-status">${esc(item.decision?statusText[item.decision]:'待确认')}</span></header><div class="review-columns"><div><span class="review-field-label">${inferred?'证据':'原文依据'}</span><p>${esc(item.basis||'')}</p></div><div><span class="review-field-label">${inferred?'需确认':'核对内容'}</span><p><strong>${esc(item.proposal||'')}</strong></p></div></div>${window.realEvalDetails?.renderReview(item)||''}${!item.decision&&!readonly?`<div class="review-editor" hidden>${reviewEditor(item)}<div class="review-actions"><button class="wb-button light" type="button" data-save-review="${esc(item.id)}">保存修正</button><button class="wb-button quiet" type="button" data-cancel-edit="${esc(item.id)}">取消</button></div></div>`:''}${live?'<p class="live-action-status" role="status"></p>':''}<footer class="review-footer">${item.eventId?`<button class="text-link" type="button" data-view-event="${esc(item.eventId)}">查看事件</button>`:'<span></span>'}<div class="review-actions">${item.decision||readonly?'<span class="review-readonly">查看记录</span>':`<button class="wb-button light" type="button" data-review-decision="accepted" data-review-item="${esc(item.id)}">${inferred?'贴近':'确认'}</button><button class="wb-button quiet" type="button" data-edit-review="${esc(item.id)}">修正</button><button class="wb-button quiet" type="button" data-review-decision="rejected" data-review-item="${esc(item.id)}">${inferred?'不贴近':'暂不采用'}</button>`}</div></footer></article>`;
  }
  function openReview(id){
    const item=reviews.find(entry=>entry.id===id);if(!item)return;
    $('#discovery-dialog').classList.remove('person-review-dialog');
    $('#discovery-dialog-kind').textContent=categories.find(([key])=>key===item.kind)?.[1]||'理解';
    $('#discovery-dialog-title').textContent=item.title||'待确认内容';
    $('#discovery-dialog-content').innerHTML=reviewDetail(item);
    if(live&&item.liveReview&&!item.decision){
      const actions=$('#discovery-dialog-content .review-footer .review-actions');
      actions.innerHTML=reviewIcon(item,'rejected','delete_outline','不采用这条候选')
        +`<button type="button" class="discovery-icon-button" data-edit-review="${esc(item.id)}" title="修正这条候选" aria-label="修正这条候选"><img src="./material-icons/edit_square.png" alt=""></button>`
        +reviewIcon(item,'accepted','check_circle_outline','确认这条候选');
    }
    $('#discovery-dialog-actions').innerHTML='';
    $('#discovery-dialog-status').textContent='';
    $('#discovery-dialog').showModal();
  }
  function showMemoryCategory({filter=state.filter,mode=state.mode}={}){
    state.filter=filter;
    state.mode=mode;
    state.discoveryPage=0;
    renderReviews();
    updateURL();
  }
  function categoryLayerTag(layer){
    const tone={'L1':'l1','L2':'l2'}[layer]||'mixed';
    return `<small class="category-layer" data-layer-tag="${tone}">${esc(layer)}</small>`;
  }
  function renderMemoryEmpty(rows){
    const guide=categoryGuide[state.filter];
    const longTerm=live?.capabilities?.understanding_update?.enabled
      &&['answer','pattern'].includes(state.filter);
    const sticker=`memory-${state.filter.replaceAll('_','-')}.png`;
    let body=guide.description;
    let next,label;
    if(state.filter==='all'){
      next='archive';label='前往档案';
    }else if(longTerm){
      const events=rows.map(({item})=>item).filter(item=>item.kind==='event'&&!item.withdrawOnly);
      next='archive';label='前往档案';
      body='先到「档案」提取 L1 记忆，确认事件后再通过「洞察」整理 L2 长期记忆。';
      if(events.some(event=>event.decision==='accepted'||event.decision==='revised')){
        next='insight';label='打开洞察';
        body='「洞察」会以已确认的事件为依据，整理 L2 长期记忆。';
      }else if(events.some(event=>discoveryActions(event).confirmable)){
        next='review';label='去确认事件';
        body='核对 L1 事件并点击「确认」，再通过「洞察」整理 L2 长期记忆。';
      }
    }
    return `<section class="memory-empty" aria-labelledby="memory-empty-title">
      <div class="memory-empty-media">
        <img class="memory-empty-art" data-sticker="${esc(state.filter)}" src="${esc(stickerDirectory+sticker)}" width="2172" height="724" alt="" decoding="async">
      </div>
      <h3 id="memory-empty-title">${esc(guide.emptyTitle)}</h3>
      <p>${esc(body)}</p>
      ${next?`<button class="wb-button light" type="button" data-memory-empty-action="${next}">${label}</button>`:''}
    </section>`;
  }
  function renderDiscoveryPager(pager,pageCount){
    const current=state.discoveryPage+1;
    pager.hidden=pageCount<2;
    if(pager.hidden){pager.replaceChildren();return;}
    const first=Math.max(1,Math.min(current-4,pageCount-9)),last=Math.min(first+9,pageCount);
    const pageButton=number=>`<button type="button" data-discovery-page="${number}" aria-label="第 ${number} 页"${number===current?' aria-current="page"':''}>${number}</button>`;
    const buttons=[];
    if(first>1)buttons.push(pageButton(1));
    if(first>2)buttons.push('<span aria-hidden="true">…</span>');
    for(let number=first;number<=last;number++)buttons.push(pageButton(number));
    if(last<pageCount-1)buttons.push('<span aria-hidden="true">…</span>');
    if(last<pageCount)buttons.push(pageButton(pageCount));
    pager.innerHTML=`<button type="button" data-discovery-page="prev" ${current===1?'disabled':''}>上一页</button>${buttons.join('')}<button type="button" data-discovery-page="next" ${current===pageCount?'disabled':''}>下一页</button>`;
  }
  function renderReviews({updateCards=false,updatedId=null}={}){
    const term=$('#discovery-search').value.trim().toLocaleLowerCase();
    const matches=item=>!term||[item.title,item.text,item.proposal,item.basis,item.date,item.kind,
      categories.find(([kind])=>kind===item.kind)?.[1],sources.find(source=>source.id===item.sourceId)?.title,
      JSON.stringify(customerFields(item.raw||{})),
      item.kind==='pattern'?patternEvidence(item).map(event=>JSON.stringify(customerFields(event.raw||{}))).join(' '):'',
      item.kind==='chain'?JSON.stringify(item.raw?.metadata?.emotion_chain||item.raw?.emotion_chain||{}):''].filter(Boolean).join(' ').toLocaleLowerCase().includes(term);
    const feed=discoveries(),publishedIds=new Set(feed.map(item=>item.id));
    const pendingReviews=reviews.filter(item=>!item.decision)
      .filter(item=>!publishedIds.has(item.id)&&!(item.kind==='event'&&publishedIds.has(item.eventId)));
    const allRows=[...feed.map(item=>({source:'current',item})),...pendingReviews.map(item=>({source:'review',item}))];
    const inCategory=(row,key)=>{
      const {kind,detailKind}=row.item;
      if(key==='all')return !live||!['schema','schema_clue'].includes(kind)||detailKind==='schema_mode_overview';
      if(key==='schema'&&detailKind==='schema_mode_overview')return false;
      return kind===key||key==='event'&&kind==='schema_clue';
    };
    state.discoveryTotalCount=allRows.filter(row=>inCategory(row,'all')).length;
    const rows=allRows.filter(row=>matches(row.item));
    const categoryRows=rows.filter(row=>inCategory(row,state.filter));
    const secondary=$('#discovery-states'),showSecondary=state.filter!=='chain'&&(live||state.filter!=='person');
    const needsConfirmation=({item})=>(!item.decision||item.detailKind==='schema_candidate_evaluations'
      &&schemaExcerpts(item).some(excerpt=>!excerpt.confirmed))&&!item.withdrawOnly&&
      (!item.personMention||item.candidateStatus==='pending'||
        (!item.candidateStatus&&['unresolved','suggested_merge'].includes(item.resolutionStatus)));
    secondary.hidden=!showSecondary;
    secondary.innerHTML=showSecondary?[['all','全部',categoryRows.length],['review','待确认',categoryRows.filter(needsConfirmation).length]].map(([key,label,count])=>`<button type="button" data-discovery-mode="${key}" aria-pressed="${state.mode===key}">${label}<span>${count}</span></button>`).join(''):'';
    const hasL3=rows.some(row=>row.item.layer==='l3');
    const categoryCount=key=>rows.filter(row=>inCategory(row,key)
      &&(state.mode!=='review'||key==='chain'||!live&&key==='person'||needsConfirmation(row))).length;
    $('#review-filters').innerHTML=categories.map(([key,label])=>{
      const layer=key==='all'&&hasL3?'L1 / L2 / L3':categoryGuide[key].layer;
      return `<button type="button" data-review-filter="${key}" aria-pressed="${state.filter===key}">${label}${categoryLayerTag(layer)}<span>${categoryCount(key)}</span></button>`;
    }).join('');
    const visible=showSecondary&&state.mode==='review'?categoryRows.filter(needsConfirmation):categoryRows;
    const layerRank={l1:0,l2:1,l3:2};
    visible.sort((a,b)=>(layerRank[b.item.layer]||0)-(layerRank[a.item.layer]||0));
    $('#discovery-search-count').hidden=!term;
    $('#discovery-search-count').textContent=term?`找到 ${visible.length} 条内容`:'';
    const personBoard=state.filter==='person',schemaBoard=live&&state.filter==='schema',patternBoard=state.filter==='pattern';
    $('#panel-discovery').classList.toggle('schema-layout-active',Boolean(schemaBoard));
    const paginated=!(schemaBoard||patternBoard||(personBoard&&!live));
    const pageSize=8,pageCount=paginated?Math.max(1,Math.ceil(visible.length/pageSize)):1;
    const previousPage=state.discoveryPage;
    state.discoveryPage=Math.min(state.discoveryPage,pageCount-1);
    if(previousPage>state.discoveryPage&&!term){
      $('#discovery-search-count').hidden=false;
      $('#discovery-search-count').textContent=`第 ${previousPage+1} 页已无内容，已返回第 ${state.discoveryPage+1} 页`;
    }
    const pageItems=paginated?visible.slice(state.discoveryPage*pageSize,(state.discoveryPage+1)*pageSize):visible;
    renderDiscoveryPager($('#discovery-pages'),live&&personBoard?1:pageCount);
    $('#workbench-review-list').classList.toggle('discovery-grid',!personBoard&&!schemaBoard&&!patternBoard);
    const rendered=personBoard?(live?renderLivePersonBoard(pageItems.map(row=>row.item)):peopleReview.render(reviews.filter(item=>item.kind==='person')))
      :schemaBoard?renderSchemaBoard(allRows.filter(row=>row.item.kind==='schema'),pageItems):patternBoard?renderPatternBoard(pageItems):pageItems.map(row=>row.source==='current'?readingCard(row.item):reviewCard(row.item)).join('');
    const noSearchResults=Boolean(term)&&(!visible.length||!rendered);
    const list=$('#workbench-review-list');
    let html=rendered;
    if(noSearchResults)html='<p class="empty-note">没有找到匹配的记忆。试试其他关键词，或切换分类。</p>';
    else if(!rendered){
      html=showSecondary&&state.mode==='review'&&categoryRows.length
        ?'<p class="empty-note">这一类暂无待确认内容。切回「全部」可查看已有记录。</p>'
        :renderMemoryEmpty(allRows);
    }
    if(updateCards&&!personBoard&&!schemaBoard&&!patternBoard){
      const next=document.createElement('template');next.innerHTML=html;
      const currentCards=[...list.children],nextCards=[...next.content.children];
      const cardId=element=>element.dataset.discoveryId||element.dataset.reviewId;
      if(currentCards.every(cardId)&&nextCards.every(cardId)){
        const nextIds=new Set(nextCards.map(cardId));
        const existing=new Map(currentCards.map(card=>[cardId(card),card]));
        currentCards.filter(card=>!nextIds.has(cardId(card))).forEach(card=>card.remove());
        nextCards.forEach((card,index)=>{
          const previous=existing.get(cardId(card));
          let node=card;
          if(previous&&cardId(card)!==updatedId){
            const comparable=previous.cloneNode(true);
            comparable.querySelectorAll('.live-action-status').forEach(status=>{status.textContent='';});
            comparable.querySelectorAll('button:disabled').forEach(button=>{button.disabled=false;});
            if(card.outerHTML===comparable.outerHTML)node=previous;
          }
          if(previous&&node!==previous)previous.replaceWith(node);
          if(list.children[index]!==node)list.insertBefore(node,list.children[index]||null);
        });
      }else list.innerHTML=html;
    }else list.innerHTML=html;
    if(live&&personBoard&&rendered&&!noSearchResults){
      renderDiscoveryPager($('#person-list-pages'),pageCount);
      showLivePersonDetail(pageItems.map(row=>row.item));
    }
    syncSummary();
  }
  function patternStructure(item){return item.raw?.pattern_structure||item.raw?.metadata?.pattern_structure||{};}
  function patternChain(item){
    const structure=patternStructure(item);
    if(structure.emotion_behavior_chain)return structure.emotion_behavior_chain;
    if(!['trigger_signature','self_relevant_appraisal','emotion_body_response','coping_behavior','outcome_or_aftereffect'].some(key=>structure[key]))return null;
    return {trigger:structure.trigger_signature,thought:structure.self_relevant_appraisal,
      emotion:structure.emotion_body_response,behavior:structure.coping_behavior,outcome:structure.outcome_or_aftereffect};
  }
  function patternEvidence(item){
    const raw=item.raw||{},meta=raw.metadata||{};
    const ids=[...new Set([...(item.eventIds||[]),...(raw.evidence_event_ids||[]),...(meta.positive_evidence_event_ids||[]),...(raw.source_event_ids||[])])];
    return ids.map(id=>model.byId.get(id)).filter(event=>event?.level==='event');
  }
  function renderPatternBoard(rows){
    if(!rows.length)return '';
    if(!rows.some(row=>row.item.id===selectedPatternItemId))selectedPatternItemId=rows[0].item.id;
    const row=rows.find(entry=>entry.item.id===selectedPatternItemId),item=row.item;
    const structure=patternStructure(item),chain=patternChain(item),raw=item.raw||{},meta=raw.metadata||{};
    const hypotheses=(raw.belief_hypotheses||structure.schema_keys||[]).map(value=>copy.value('schema_signals[].schema',value,value));
    const confidence=raw.confidence??meta.pattern_stability_score;
    const hasConfidence=confidence!==null&&confidence!==undefined&&Number.isFinite(Number(confidence));
    const status=item.withdrawOnly?'旧提取结果':raw.evidence_review_status==='needs_review'?'证据待核对':item.decision?'已确认':'待确认';
    const rowsHTML=chain?`<dl class="pattern-chain">${chainFields.map(([key,label])=>`<div><dt>${label}</dt><dd>${esc(chain[key]||'未记录')}</dd></div>`).join('')}</dl>`
      :`<dl class="pattern-chain legacy">${[['trigger_context','触发情境'],['internal_response','内在反应'],['external_behavior','外在行为'],['outcome','结果']].map(([key,label])=>`<div><dt>${label}</dt><dd>${esc(structure[key]||'未记录')}</dd></div>`).join('')}</dl>`;
    const events=patternEvidence(item).map(event=>{
      const evidence=Array.isArray(event.raw?.event_evidence_texts)&&event.raw.event_evidence_texts.length?event.raw.event_evidence_texts.join('\n\n'):event.text||event.raw?.summary||'';
      const chains=event.raw?.emotion_chains||[];
      return `<article class="pattern-evidence-event"><div class="pattern-evidence-head"><h5>${esc(event.title||'事件')}</h5><span>${esc(event.date||'时间待确认')}</span></div><p class="pattern-evidence-quote">${esc(evidence||'事件原文依据未记录')}</p>${chains.length?`<div class="pattern-event-chains"><strong>单次反应链</strong>${chains.map((part,index)=>`<dl><span>第 ${index+1} 条</span>${chainFields.filter(([key])=>part[key]).map(([key,label])=>`<div><dt>${label}</dt><dd>${esc(part[key])}</dd></div>`).join('')}</dl>`).join('')}</div>`:''}<button type="button" class="text-link" data-view-event="${esc(event.id)}">查看事件</button></article>`;
    }).join('');
    const actions=row.source==='current'?(()=>{const flags=discoveryActions(item);return `${flags.actionable?iconButton(item,'withdraw','delete_outline','撤回这条长期模式'):''}${flags.editable?iconButton(item,'correct','edit_square','修正这条长期模式'):''}${flags.confirmable?iconButton(item,'confirm','check_circle_outline','确认这条长期模式'):''}`;})():item.liveReview&&!item.decision?`${reviewIcon(item,'rejected','delete_outline','不采用这条模式候选')}${reviewIcon(item,'edit','edit_square','修正这条模式候选')}${reviewIcon(item,'accepted','check_circle_outline','确认这条模式候选')}`:'';
    return `<div class="pattern-inline-layout"><nav class="pattern-inline-list" aria-label="长期模式列表">${rows.map(entry=>{const candidate=entry.item,score=candidate.raw?.confidence??candidate.raw?.metadata?.pattern_stability_score,evidenceCount=patternEvidence(candidate).length;return `<button type="button" data-pattern-page-item="${esc(candidate.id)}" aria-pressed="${candidate.id===selectedPatternItemId}"><strong>${esc(candidate.title||'长期模式')}</strong><span>${esc(candidate.raw?.evidence_review_status==='needs_review'?'证据待核对':candidate.decision?'已确认':'待确认')}${score!==null&&score!==undefined&&Number.isFinite(Number(score))?` · 置信度 ${Math.round(Number(score)*100)}%`:''}</span><small>${esc(candidate.text||candidate.proposal||(evidenceCount?`${evidenceCount} 个证据事件`:'证据事件待补充'))}</small></button>`;}).join('')}</nav><section class="pattern-inline-detail" aria-live="polite"><div class="pattern-inline-head"><div><p>${esc(status)}${hasConfidence?` · 置信度 ${Math.round(Number(confidence)*100)}%`:''}</p><h3>${esc(item.title||'长期模式')}</h3></div><div class="discovery-icon-actions">${actions}</div></div>${evidenceChangeNote(item)}<p class="live-action-status" role="status"></p><section><h4>模式中的情绪－行为链</h4>${rowsHTML}</section>${hypotheses.length?`<section><h4>相关信念线索</h4><ul>${hypotheses.map(text=>`<li>${esc(text)}</li>`).join('')}</ul></section>`:''}<section><h4>证据事件</h4>${events||'<p class="empty-note">暂无可展示的证据事件。</p>'}</section><button type="button" class="text-link" ${row.source==='current'?`data-open-discovery="${esc(item.id)}"`:`data-open-review="${esc(item.id)}"`}>查看完整提取内容</button></section></div>`;
  }
  function openSchemaMode(key){
    state.filter='schema';state.mode='all';state.discoveryPage=0;
    selectedSchemaKey=key;selectedCopingStyle=null;$('#discovery-search').value='';
    setView('discovery');renderReviews();
    $('#workbench-review-list [data-schema-group="'+CSS.escape(key)+'"]')?.focus();
  }
  function schemaExcerpts(item){
    const raw=item.raw||{};
    return ['positive_evidence','not_belongs_evidence','reverse_or_adaptive_evidence'].flatMap(field=>
      (Array.isArray(raw[field])?raw[field]:[]).flatMap((text,index)=>typeof text==='string'&&text.trim()?[{
        field,index,text,positive:field==='positive_evidence',confirmed:raw.confirmed_evidence?.[field]?.[index]===text,
      }]:[]));
  }
  function renderSchemaBoard(rows,visible){
    const summaries=new Map((model.liveEnvelope.schema_modes||[]).map(summary=>[summary.mode,summary]));
    const groups=discovery.groupSchemaRows(rows.filter(row=>row.item.detailKind!=='schema_mode_overview'),visible,summaries);
    if(!groups.length)return '';
    const priorDetails=$('#workbench-review-list [data-folded-schema-modes]');
    if(priorDetails)schemaModesExpanded=priorDetails.open;
    const primary=groups.filter(group=>summaries.get(group.key)?.featured);
    const secondary=groups.filter(group=>!primary.includes(group));
    let selected=groups.find(group=>group.key===selectedSchemaKey);
    if(!selected||!schemaModesExpanded&&secondary.includes(selected)){
      selected=primary[0];selectedSchemaKey=selected?.key??null;selectedCopingStyle=null;
    }
    const modeLabel=key=>key==='unclassified'?'未归类评估或信号':copy.value('schema_mode_signals[].mode',key,key);
    const copingLabel=key=>key?copy.value('schema_mode_signals[].coping_style',key,key):'未记录应对方式';
    const modeButton=group=>`<button type="button" data-schema-group="${esc(group.key)}" aria-pressed="${group===selected}"><strong>${esc(modeLabel(group.key))}</strong><span>${group.confidence==null?'无聚合置信度':`聚合置信度 ${discovery.schemaConfidence(summaries.get(group.key).confidence)}`}</span></button>`;
    const branches=selected?.branches||[];
    if(!branches.some(branch=>branch.key===selectedCopingStyle))selectedCopingStyle=branches[0]?.key??null;
    const styles=branches.map(branch=>`<button type="button" data-schema-coping="${esc(branch.key)}" aria-pressed="${branch.key===selectedCopingStyle}"><strong>${esc(copingLabel(branch.key))}</strong><span>${branch.evaluations.length} 条评估</span></button>`).join('');
    const branch=branches.find(item=>item.key===selectedCopingStyle);
    const card=row=>row.source==='current'?readingCard(row.item):reviewCard(row.item);
    const sections=[
      {key:'positive',label:'正向证据',help:'原文中支持这条候选图式解释的具体内容。',cards:[]},
      {key:'counter',label:'反向证据',help:'原文中与候选图式不符的事实，以及当事人展现出的其他反应。',cards:[]},
      {key:'observations',label:'观察',help:'记录应对信号、判断理由和检查结果，供核对事件背景。',cards:[]},
    ];
    function relation(item){
      const event=model.byId.get(item.eventId);
      return event?`<p class="schema-relation">同一事件关联 · ${esc(event.title)}</p>`:'';
    }
    for(const row of branch?.evaluations||[]){
      const {item}=row;
      const schemaName=copy.value('schema_signals[].schema',item.raw?.schema_id,item.raw?.schema_id||'候选图式');
      for(const excerpt of schemaExcerpts(item)){
        if(state.mode==='review'&&excerpt.confirmed)continue;
        const confirm=!excerpt.confirmed&&!item.withdrawOnly?`<button type="button" class="discovery-icon-button" aria-label="确认这条证据"
          title="确认这条证据" data-discovery-id="${esc(item.id)}" data-schema-evidence-field="${esc(excerpt.field)}"
          data-schema-evidence-index="${excerpt.index}"><img src="./material-icons/check_circle_outline.png" alt=""></button>`:'';
        sections[excerpt.positive?0:1].cards.push(`<article class="discovery-card schema-evidence-card">
          ${relation(item)}<h4>${esc(schemaName)}</h4><p>${esc(excerpt.text)}</p><footer class="discovery-card-foot">
          <span>${excerpt.confirmed?'已确认':'待确认'}</span>${confirm}</footer><p class="live-action-status" role="status"></p></article>`);
      }
      if(state.mode!=='review'||!item.decision){
        const decision={keep:'保留为候选',downweight:'降低候选权重',block_promotion:'暂缓升级'}[item.raw?.decision];
        const checks=(Array.isArray(item.raw?.checks)?item.raw.checks:[]).map(check=>
          [check?.canonical_check,({yes:'符合',no:'不符合',uncertain:'尚难判断'})[check?.result],check?.evidence_text].filter(Boolean).join(' · ')).filter(Boolean);
        sections[2].cards.push(`<div class="schema-leaf">${relation(item)}${card(row)}
          ${decision?`<p class="schema-section-help">模型判断 · ${decision}</p>`:''}
          ${checks.length?`<ul aria-label="观察依据">${checks.map(check=>`<li>${esc(check)}</li>`).join('')}</ul>`:''}</div>`);
      }
    }
    for(const row of branch?.signals||[])sections[2].cards.push(`<div class="schema-leaf">${relation(row.item)}${card(row)}</div>`);
    const branchId=JSON.stringify([selected?.key,branch?.key]);
    const previous=$('#workbench-review-list [data-schema-branch]');
    const evidenceSections=sections.map(({key,label,help,cards})=>{
      const old=previous?.dataset.schemaBranch===branchId&&previous.querySelector(`[data-schema-section="${key}"]`);
      return `<details class="schema-signals" data-schema-section="${key}" ${(old?old.open:key==='positive')?'open':''}>
        <summary>${label}（${cards.length}）</summary><p class="schema-section-help">${help}</p>
        <div class="schema-leaf-cards">${cards.join('')||`<p class="empty-note">这条分支暂无${label}。</p>`}</div></details>`;
    }).join('');
    const reference=selected&&summaries.get(selected.key);
    return `<section class="schema-inline-layout" aria-label="图式模式与候选评估">
      <nav class="schema-inline-list" aria-label="图式模式"><h3>图式模式</h3>${primary.map(modeButton).join('')}
        ${secondary.length?`<details data-folded-schema-modes ${schemaModesExpanded?'open':''}><summary>其他模式（${secondary.length}）</summary><div class="schema-folded-list">${secondary.map(modeButton).join('')}</div></details>`:''}</nav>
      <nav class="schema-inline-list" aria-label="应对方式"><h3>应对方式</h3>${reference?`<p class="schema-mode-description">${esc(reference.description)}</p>`:''}${styles||'<p class="empty-note">选择一个图式模式。</p>'}</nav>
      <section class="schema-inline-detail" aria-label="图式候选评估" data-schema-branch="${esc(branchId)}"><h3>图式候选评估</h3>
        ${branch?evidenceSections:'<p class="empty-note">选择应对方式后查看对应的证据与观察。</p>'}
      </section>
    </section>`;
  }
  function renderLivePersonBoard(items){
    if(!items.length)return '';
    if(!items.some(item=>item.id===selectedPersonItemId))selectedPersonItemId=items[0].id;
    const choices=items.map(item=>`<button type="button" data-person-page-item="${esc(item.id)}" aria-pressed="${item.id===selectedPersonItemId}"><strong>${esc(item.title||'未命名人物')}</strong><span>${esc(item.statusLabel||(item.decision?'已确认人物':item.personMention?'待确认身份':'人物信息'))}${item.evidenceChanged?' · 关联原文已修改':''}</span><small>${esc(item.text||item.basis||'来自事件原文')}</small></button>`).join('');
    return `<section class="person-inline-layout" aria-label="人物"><div class="person-list-column">
      <nav class="person-inline-list" aria-label="人物列表">${choices}</nav>
      <nav id="person-list-pages" class="discovery-pages" aria-label="人物列表分页" hidden></nav></div>
      <section id="person-page-detail" class="person-inline-detail" aria-live="polite"></section></section>`;
  }
  function showLivePersonDetail(items){
    const item=items.find(entry=>entry.id===selectedPersonItemId);
    const target=$('#person-page-detail');if(!item||!target)return;
    if(item.personMention){
      if(item.withdrawOnly){
        target.innerHTML=`<div class="person-review-detail"><h3>${esc(item.title)}</h3>
          ${personCardActions(personMentionDelete(item))}${evidenceChangeNote(item)}<p>${esc(item.text)}</p></div>`;
        return;
      }
      if(personReviewItem?.id===item.id&&personReviewPage){personPageInline=true;renderPersonReview(item);}
      else{target.innerHTML='<p class="empty-note">正在读取人物身份…</p>';void loadPersonReview(item,true);}
      return;
    }
    personLoadSerial++;personPageInline=true;personReviewItem=null;
    const {identity_names,conflicts,card_revision_history,...raw}=customerFields(item.raw||{});
    const details=window.realEvalDetails?.renderNode({kind:'person',raw,level:item.layer==='l2'?'l2':undefined})||'';
    const origins=identity_names?.length?personEvidence('人物称呼及来源',{identity_names},'person'):'';
    const conflictsSection=conflicts?.length?personEvidence('人物冲突',{conflicts},'person'):'';
    const related=(item.eventIds||[]).map(id=>model.byId.get(id)).filter(Boolean);
    const mentions=(model.liveEnvelope?.person_mentions||[]).filter(mention=>
      mention.resolved_person_id===(item.raw?.id||item.nodeId)&&!mention.withdraw_only);
    const editable=item.personIdentity&&item.decision&&item.revision;
    const editButton='<button type="button" class="discovery-icon-button" data-edit-person-card aria-expanded="false" aria-controls="person-card-edit" aria-label="编辑人物资料" title="编辑人物资料"><img src="./material-icons/edit_square.png" alt=""></button>';
    target.innerHTML=`<div class="person-review-detail"><p class="person-review-hint">${esc(item.decision?'已确认人物':'人物信息')}</p><h3>${esc(item.title||'未命名人物')}</h3>
      ${item.personIdentity&&item.revision?personCardActions((editable?editButton:'')+iconButton(item,'withdraw','delete_outline','删除这个人物')):''}
      ${evidenceChangeNote(item)}<div data-person-card-read>${item.text?`<p class="person-match">${esc(item.text)}</p>`:''}${details}${personCardHistory(card_revision_history)}${origins}${conflictsSection}
      ${related.length?`<section><h4>关联事件</h4><ul>${related.map(event=>`<li>${esc(event.title)} · ${esc(event.date||'时间待确认')}</li>`).join('')}</ul></section>`:''}
      ${mentions.length?`<section><h4>事件中的人物提及</h4><ul>${mentions.map(mention=>`<li>${esc(model.byId.get(mention.event_id)?.title||'相关事件')} · ${esc(mention.mention_text)} ${mention.revision?`<button type="button" class="text-link" data-delete-listed-mention="${esc(mention.id)}">删除提及</button>`:''}</li>`).join('')}</ul></section>`:''}</div>
      ${editable?'<section class="person-card-editor" id="person-card-edit" aria-label="编辑人物资料" hidden></section>':''}</div>`;
    if(!editable)return;
    const edit=target.querySelector('[data-edit-person-card]'),editor=target.querySelector('#person-card-edit');
    function toggleEditor(){
      const open=editor.hidden;
      editor.hidden=!open;
      target.querySelector('[data-person-card-read]').hidden=open;
      edit.setAttribute('aria-expanded',String(open));
      if(!open){editor.replaceChildren();edit.focus();return;}
      editor.innerHTML=personIdentityEditor(item,mentions)+personCardEditor(item);
      const form=editor.querySelector('[data-person-card-form]');
      form.addEventListener('submit',event=>{event.preventDefault();void saveLivePersonCard(item,form);});
      form.querySelector('[data-person-card-cancel]').addEventListener('click',toggleEditor);
      bindPersonIdentityEditor(editor,item);
      form.elements.namedItem('canonical_name').focus({preventScroll:true});
    }
    edit.addEventListener('click',toggleEditor);
  }
  const personCardFieldNames={canonical_name:'人物名称',aliases:'其他称呼',relationship_type:'与我的关系',role_tags:'关系角色与时间',custom_tags:'自定义标签',closeness:'关系亲疏',impact_notes:'关系影响说明',emotional_tones:'关系中的感受',influence_domains:'影响领域',profile_effects:'对自我理解的影响'};
  function personCardHistory(history){
    if(!history?.length)return '';
    return `<details class="person-review-fields" data-person-card-history><summary>资料修改记录（${history.length}）</summary><ul class="person-card-history">${[...history].reverse().map(entry=>{
      const changes=Object.keys(personCardFieldNames).filter(field=>JSON.stringify(entry.before?.[field])!==JSON.stringify(entry.after?.[field]));
      const version=`第 ${esc(entry.revision)} 版 · ${esc(String(entry.saved_at||'').slice(0,10))}`;
      if(!changes.length)return `<li>${version}</li>`;
      const rows=changes.map(key=>`<dt>${personCardFieldNames[key]}</dt><dd>${esc(personCardFieldText(key,entry.before?.[key]))} → ${esc(personCardFieldText(key,entry.after?.[key]))}</dd>`).join('');
      return `<li><details><summary>${version} · ${changes.map(key=>personCardFieldNames[key]).join('、')}</summary><dl>${rows}</dl></details></li>`;
    }).join('')}</ul></details>`;
  }
  const commonPersonRoles=['friend','extended_family_other','parent_unspecified','sibling_unspecified','committed_partner','online_friend','mentor','colleague','therapist','pet','fictional_character','important_person_undefined','other_custom'];
  const personRoleName=key=>copy.value('PersonMemory.primary_role_label',key);
  function personRoleChoices(raw={}){
    const keys=new Set(commonPersonRoles);
    if(raw.primary_role_label)keys.add(raw.primary_role_label);
    for(const role of raw.role_tags||[]){
      if(role.source==='explicit_user'&&role.role_label)keys.add(role.role_label);
    }
    return Array.from(keys,key=>[key,personRoleName(key)]);
  }
  const personRoleStatuses=[['current','当前'],['former','过去'],['intermittent','间歇'],['historical','历史'],['unknown','未知']];
  const personProfileSections=[['emotion_dynamics','情绪'],['relationship_dynamics','关系'],['meaning_system','意义'],['regulation_system','调节'],['metacognition_system','自我觉察']];
  const personOption=(options,value)=>options.map(([key,label])=>`<option value="${esc(key)}" ${key===value?'selected':''}>${esc(label)}</option>`).join('');
  const personList=value=>Array.isArray(value)?value.join('、'):'';
  function personRoleEditor(role,choices){
    return `<div class="person-card-row" data-person-card-role><select data-role-label aria-label="关系角色">${personOption(choices,role.role_label)}</select><select data-role-status aria-label="角色时间状态">${personOption(personRoleStatuses,role.role_status||'current')}</select><input data-role-from data-original-date="${esc(role.valid_from||'')}" type="date" aria-label="角色开始日期" value="${esc(String(role.valid_from||'').slice(0,10))}"><input data-role-to data-original-date="${esc(role.valid_to||'')}" type="date" aria-label="角色结束日期" value="${esc(String(role.valid_to||'').slice(0,10))}"><input data-role-custom aria-label="自定义关系角色" placeholder="自定义角色" value="${esc(role.custom_label||'')}"><button type="button" class="wb-button quiet" data-person-card-remove>移除</button></div>`;
  }
  function personEffectEditor(effect={}){
    return `<div class="person-card-row" data-person-card-effect><select data-effect-section aria-label="影响类别">${personOption(personProfileSections,effect.section||'relationship_dynamics')}</select><input data-effect-text aria-label="对自我理解的影响" maxlength="500" placeholder="影响" value="${esc(effect.effect||'')}"><textarea data-effect-note aria-label="影响说明" maxlength="1200" placeholder="我如何理解这份影响">${esc(effect.note||'')}</textarea><button type="button" class="wb-button quiet" data-person-card-remove>移除</button></div>`;
  }
  function personIdentityEditor(item,mentions){
    const source=item.raw;
    const people=(model.liveEnvelope?.confirmed_people||[]).filter(person=>person.id!==source.id&&person.entity_kind===source.entity_kind);
    const options=people.map(person=>`<option value="${esc(person.id)}">${esc(personOptionName(person,people))}</option>`).join('');
    const scopes=mentions.map(mention=>`<option value="${esc(mention.id)}">${esc(model.byId.get(mention.event_id)?.title||'事件提及')} · ${esc(mention.evidence_text||mention.mention_text)}</option>`).join('');
    return `<details class="person-review-fields person-identity-editor"><summary>更改人物关联</summary>${!people.length?'<p>暂无可关联的其他已确认人物。</p>':`<fieldset data-person-identity-controls>
      <label>更改范围<select data-person-link-scope><option value="whole">整个人物及其提及</option>${scopes}</select></label>
      <label>关联到<select data-person-link-target><option value="">选择已有人物</option>${options}</select></label>
      <button type="button" class="wb-button quiet" data-person-link-preview disabled>查看关联影响</button>
      <div data-person-link-result></div></fieldset>`}<p role="status" data-person-link-status></p></details>`;
  }
  function personOptionName(person,people){
    const name=person.canonical_name||person.name||'未命名人物';
    const same=people.filter(other=>(other.canonical_name||other.name)===name);
    if(same.length<2)return name;
    const eventName=model.events.find(event=>person.related_event_ids?.includes(event.id))?.title;
    const hint=Array.isArray(person.aliases)&&person.aliases[0]||eventName;
    return `${name}（同名人物 ${same.findIndex(other=>other.id===person.id)+1}${hint?' · '+hint:''}）`;
  }
  function personCardFieldText(field,value){
    if(value==null||value===''||Array.isArray(value)&&!value.length)return '未填写';
    if(field==='role_tags')return value.map(role=>[role.custom_label||personRoleName(role.role_label),new Map(personRoleStatuses).get(role.role_status),String(role.valid_from||'').slice(0,10),String(role.valid_to||'').slice(0,10)].filter(Boolean).join(' · ')).join('、');
    if(field==='profile_effects')return value.map(entry=>[new Map(personProfileSections).get(entry.section),entry.effect,entry.note].filter(Boolean).join(' · ')).join('、');
    if(field==='relationship_type')return new Map(personRelationshipTypes).get(value)||value;
    return Array.isArray(value)?value.join('、'):String(value);
  }
  async function personIdentityRequest(path,payload){
    const options=payload?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...payload,user_id:live.userId,store_id:live.storeId})}:{};
    const response=await fetch(path,options);
    const data=await response.json();
    if(!response.ok){const error=Error(data.message||'读取人物关联失败，请重试');error.status=response.status;throw error;}
    return data;
  }
  function bindPersonIdentityEditor(editor,item){
    const controls=editor.querySelector('[data-person-identity-controls]');if(!controls)return;
    const scope=controls.querySelector('[data-person-link-scope]'),target=controls.querySelector('[data-person-link-target]');
    const previewButton=controls.querySelector('[data-person-link-preview]'),result=controls.querySelector('[data-person-link-result]');
    const status=editor.querySelector('[data-person-link-status]');
    let generation=0,command=null;
    function reset(){generation++;command=null;result.replaceChildren();status.textContent='';previewButton.disabled=!target.value;}
    scope.addEventListener('change',reset);target.addEventListener('change',reset);
    const form=editor.querySelector('[data-person-card-form]');
    function markDraft(){reset();controls.disabled=true;status.textContent='请先保存人物资料，再更改关联。';}
    form.addEventListener('input',markDraft);
    form.addEventListener('click',event=>{if(event.target.closest('[data-person-card-add],[data-person-card-remove]'))markDraft();});
    previewButton.addEventListener('click',async()=>{
      reset();const version=generation,destination=target.value,source=item.raw.id;
      if(!destination)return;
      previewButton.disabled=true;status.textContent='正在读取关联…';
      try{
        if(scope.value==='whole'){
          const preview=await personIdentityRequest('/api/people/merge-preview',{left_person_id:source,right_person_id:destination,survivor_person_id:destination});
          if(version!==generation||!controls.isConnected)return;
          const left=preview.people.left,right=preview.people.right,card=preview.card;
          const differences=card.mode==='absent'?[]:card.fields.flatMap(field=>{
            if(field.field==='canonical_name'&&left.canonical_name!==right.canonical_name)return [{...field,left:left.canonical_name,right:right.canonical_name}];
            return !field.same&&left.card_state!=='absent'&&right.card_state!=='absent'?[field]:[];
          });
          const matchFields=differences.map(field=>{
            const values=new Map();for(const key of ['default','right','left']){const text=personCardFieldText(field.field,field[key]);if(!values.has(text))values.set(text,key);}
            return `<label>${esc(personCardFieldNames[field.field])}<select data-person-merge-field="${esc(field.field)}">${Array.from(values,([label,key])=>`<option value="${key}">${esc(label)}</option>`).join('')}</select></label>`;
          }).join('');
          result.innerHTML=`<p>将「${esc(left.canonical_name)}」合并到「${esc(right.canonical_name)}」，${Number(preview.counts.mentions_to_move)} 处提及将转到所选人物。原始事件保留。</p>${matchFields?`<fieldset><legend>合并后的资料</legend>${matchFields}</fieldset>`:''}<button type="button" class="wb-button light" data-person-link-apply>确认合并人物</button>`;
          command={path:'/api/people/merge',target:destination,body:{survivor_person_id:destination,merged_person_id:source,expected_survivor_revision:right.revision,expected_merged_revision:left.revision,expected_survivor_card_revision:right.card_revision,expected_merged_card_revision:left.card_revision,card_mode:card.mode,card:card.default},fields:differences};
        }else{
          const mentionId=scope.value;
          const params=new URLSearchParams({user_id:live.userId,store_id:live.storeId});
          const management=await personIdentityRequest(`/api/people/${encodeURIComponent(source)}/management?${params}`);
          if(version!==generation||!controls.isConnected)return;
          const assignment=management.assignments.find(row=>row.mention.id===mentionId),other=management.available_people.find(person=>person.id===destination);
          if(!assignment||!other)throw Error('关联已经更新，请重新选择人物。');
          const {mention,event,current_person}=assignment;
          result.innerHTML=`<p>将《${esc(event.title)}》中的「${esc(mention.mention_text)}」从「${esc(current_person.canonical_name)}」改为「${esc(other.canonical_name)}」。</p><blockquote>${esc(mention.evidence_text||mention.mention_text)}</blockquote><button type="button" class="wb-button light" data-person-link-apply>确认更改这处提及</button>`;
          command={path:`/api/person-mentions/${encodeURIComponent(mention.id)}/reassign`,target:destination,body:{target_mode:'existing_person',target_person_id:destination,current_person_id:source,event_id:event.id,expected_target_person_revision:other.revision,expected_current_person_revision:current_person.revision,expected_event_revision:event.revision,expected_identity_event_version:mention.identity_event_version,expected_mention_revision:mention.revision}};
        }
        status.textContent='';
      }catch(error){if(generation===version)status.textContent=error.message;}
      finally{if(generation===version)previewButton.disabled=false;}
    });
    result.addEventListener('click',async event=>{
      if(!event.target.closest('[data-person-link-apply]')||!command||controls.disabled)return;
      const action=command,body={...action.body};
      if(body.card){body.card={...body.card};for(const field of action.fields){const select=result.querySelector(`[data-person-merge-field="${field.field}"]`);body.card[field.field]=field[select.value];}}
      const signature=JSON.stringify(body);if(signature!==action.signature){action.id=crypto.randomUUID();action.signature=signature;}
      controls.disabled=true;status.textContent='正在保存关联…';
      try{
        const saved=await personIdentityRequest(action.path,{...body,command_id:action.id});
        if(controls.isConnected&&selectedPersonItemId===item.id){
          selectedPersonItemId='person-'+action.target;
          const name=saved.survivor?.canonical_name||saved.correction?.new_person?.canonical_name||(model.liveEnvelope.confirmed_people||[]).find(person=>person.id===action.target)?.canonical_name;
          if(name)$('#discovery-search').value=name;
          state.discoveryPage=0;
        }
        await reloadPreservingView({refreshConversations:false});
      }catch(error){
        if(error.status===409){reset();status.textContent='人物资料或关联已经更新，请重新查看关联影响。';}
        else status.textContent=error.message;
      }finally{controls.disabled=false;}
    });
  }
  const personRelationshipTypes=[['','未设置'],['important_undefined','重要关系'],['friend','朋友'],['family','家人'],['partner','伴侣'],['online_friend','网友'],['colleague','同事'],['mentor','导师'],['therapist','咨询师'],['pet','宠物'],['fictional_character','虚构角色'],['other','其他']];
  function personCardEditor(item){
    const raw=item.raw||{},explicit=items=>Array.isArray(items)?items.filter(entry=>entry.provenance==='explicit_user'&&entry.lifecycle_state==='active'):[];
    const roles=(raw.role_tags||[]).filter(role=>role.source==='explicit_user');
    const tones=explicit(raw.emotional_tone_items).map(entry=>entry.value),domains=explicit(raw.influence_domain_items).map(entry=>entry.value);
    const effects=explicit(raw.profile_effect_items);
    const relations=[...personRelationshipTypes];
    const relationship=raw.relationship_type||'';
    if(relationship&&!relations.some(([key])=>key===relationship))relations.push([relationship,relationship]);
    const roleChoices=personRoleChoices(raw);
    return `<form data-person-card-form data-person-id="${esc(raw.id||item.nodeId||'')}" data-card-revision="${Number(raw.card_revision)||0}"><div class="person-card-fields"><label>人物名称<input name="canonical_name" required maxlength="120" value="${esc(raw.canonical_name||'')}"></label><label>其他称呼<input name="aliases" value="${esc(personList(raw.aliases))}"></label><label>与我的关系<select name="relationship_type">${personOption(relations,relationship)}</select></label><label>主要角色<select name="primary_role_label">${personOption([['','未设置'],...roleChoices],raw.primary_role_label||'')}</select></label><label>自定义标签<input name="custom_tags" value="${esc(personList(raw.custom_tags))}"></label><label>关系亲疏<select name="closeness">${personOption([['','未设置'],['1','1 很远'],['2','2 普通认识'],['3','3 有影响'],['4','4 亲近'],['5','5 核心人物']],String(raw.closeness||''))}</select></label><label>关系中的感受（你填写）<input name="emotional_tones" value="${esc(personList(tones))}"></label><label>影响领域（你填写）<input name="influence_domains" value="${esc(personList(domains))}"></label><label class="wide">关系影响说明<textarea name="impact_notes" maxlength="1200">${esc(raw.impact_notes||'')}</textarea></label></div><fieldset class="person-role-fields"><legend>为人物添加新的角色身份标签</legend><div data-person-roles>${roles.map(role=>personRoleEditor(role,roleChoices)).join('')}</div><button type="button" class="wb-button quiet" data-person-card-add="role">新增角色</button></fieldset><fieldset><legend>对自我理解的影响（你填写）</legend><div data-person-effects>${effects.map(personEffectEditor).join('')}</div><button type="button" class="wb-button quiet" data-person-card-add="effect">新增影响</button></fieldset><p class="person-card-saved">资料卡保存时间：${esc(raw.card_saved_at?new Date(raw.card_saved_at).toLocaleString('zh-CN'):'尚未保存')}</p><p data-person-card-status role="status"></p><button type="submit" class="wb-button light">保存人物资料</button><button class="wb-button quiet" type="button" data-person-card-cancel>取消编辑</button></form>`;
  }
  async function saveLivePersonCard(item,form){
    const status=form.querySelector('[data-person-card-status]'),button=form.querySelector('[type=submit]');
    const list=name=>String(form.elements.namedItem(name)?.value||'').split(/[、,，\n]/).map(value=>value.trim()).filter(Boolean);
    const roleDate=input=>{
      if(!input.value)return null;
      const original=input.dataset.originalDate||'';
      return original.slice(0,10)===input.value?original:`${input.value}T00:00:00+08:00`;
    };
    const roles=[...form.querySelectorAll('[data-person-card-role]')].map(row=>({role_label:row.querySelector('[data-role-label]').value,role_status:row.querySelector('[data-role-status]').value,valid_from:roleDate(row.querySelector('[data-role-from]')),valid_to:roleDate(row.querySelector('[data-role-to]')),custom_label:row.querySelector('[data-role-custom]').value.trim()||null}));
    const primary=form.elements.namedItem('primary_role_label').value;
    if(primary&&!roles.some(role=>role.role_label===primary))roles.unshift({role_label:primary,role_status:'current',valid_from:null,valid_to:null,custom_label:null});
    if(primary)roles.sort((a,b)=>Number(b.role_label===primary)-Number(a.role_label===primary));
    const profile_effects=[...form.querySelectorAll('[data-person-card-effect]')].filter(row=>row.querySelector('[data-effect-text]').value.trim()).map(row=>({section:row.querySelector('[data-effect-section]').value,effect:row.querySelector('[data-effect-text]').value.trim(),note:row.querySelector('[data-effect-note]').value.trim()}));
    const payload={user_id:live.userId,store_id:live.storeId,command_id:`workbench-person-card:${crypto.randomUUID()}`,expected_card_revision:Number(form.dataset.cardRevision),canonical_name:form.elements.namedItem('canonical_name').value.trim(),aliases:list('aliases'),relationship_type:form.elements.namedItem('relationship_type').value||null,role_tags:roles,custom_tags:list('custom_tags'),closeness:Number(form.elements.namedItem('closeness').value)||null,emotional_tones:list('emotional_tones'),influence_domains:list('influence_domains'),impact_notes:form.elements.namedItem('impact_notes').value.trim(),profile_effects};
    if(!payload.canonical_name||profile_effects.some(effect=>!effect.note)){status.textContent='请填写人物名称和每条自我理解影响的说明';return;}
    button.disabled=true;status.textContent='正在保存…';
    try{const response=await fetch(`/api/people/${encodeURIComponent(form.dataset.personId)}/card`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      const result=await response.json().catch(()=>({}));if(!response.ok)throw Error(result.message||result.error||'人物资料保存失败');
      await reloadPreservingView({refreshConversations:false});
    }catch(error){status.textContent=error.message||'人物资料保存失败';button.disabled=false;}
  }
  function reviewEditor(item){
    if(item.kind==='chain')return discovery.chainKeys.map(key=>`<label for="edit-${esc(item.id)}-${key}">${esc(copy.field(`EmotionChain.${key}`,key))}</label><textarea id="edit-${esc(item.id)}-${key}" data-chain-key="${key}">${esc(Array.isArray(item.raw?.[key])?item.raw[key].join('\n'):item.raw?.[key]||'')}</textarea>`).join('');
    if(item.detailKind==='schema')return (item.raw.mode?['mode','coping_style']:['schema']).map(key=>{const path=`${key==='schema'?'schema_signals':'schema_mode_signals'}[].${key}`;return `<label for="edit-${esc(item.id)}-${key}">${esc(copy.field(path,key))}</label><select id="edit-${esc(item.id)}-${key}" data-schema-key="${key}"><option value="">未填写</option>${Object.entries(window.workbenchEnumLabels).filter(([name])=>name.startsWith(path+'.')).map(([name,label])=>{const value=name.slice(path.length+1);return `<option value="${esc(value)}" ${value===item.raw[key]?'selected':''}>${esc(label)}</option>`;}).join('')}</select>`;}).join('');
    return `<label for="edit-${esc(item.id)}">修正这条内容</label><textarea id="edit-${esc(item.id)}">${esc(item.proposal)}</textarea>`;
  }
  function readingCard(item){
    if(item.detailKind==='schema_mode_overview'){
      const score=discovery.schemaConfidence(item.confidence);
      return `<article class="discovery-card" data-discovery-id="${esc(item.id)}" data-memory-layer="l2">
        <header><span class="discovery-kind">图式模式 <span class="memory-layer-tag">L2</span></span><span class="review-status">${esc(item.statusLabel)}</span></header>
        <h3>${esc(item.title)}</h3><p class="discovery-text">${esc(item.text)}</p><small>聚合置信度 ${score}</small>
        <p class="live-action-status" role="status"></p><footer class="discovery-card-foot">
        <button type="button" class="text-link" data-open-discovery="${esc(item.id)}">查看详情</button>
        <div class="discovery-icon-actions">${item.decision?'':iconButton(item,'confirm','check_circle_outline','认可这个图式模式')}</div></footer></article>`;
    }
    const kind=({basic_fact:'基础信息',event:'事件',schema_clue:'图式线索'})[item.kind]||copy.kinds[item.kind]||item.kind;
    const statusLabel=item.statusLabel||(item.decision?statusText[item.decision]:'待确认');
    const {actionable,confirmable,editable}=discoveryActions(item);
    const layer=item.layer==='l3'?'l3':item.layer==='l2'?'l2':'l1';
    return `<article class="discovery-card" data-discovery-id="${esc(item.id)}" data-memory-layer="${layer}"><header><span class="discovery-kind">${esc(kind)} <span class="memory-layer-tag">${layer.toUpperCase()}</span></span><span class="review-status">${esc(sourceLabel(item))} · ${esc(statusLabel)}</span></header><h3>${esc(item.title||kind)}</h3>${evidenceChangeNote(item)}${cardContent(item,item.text)}<p class="live-action-status" role="status"></p><footer class="discovery-card-foot"><button type="button" class="text-link" data-open-discovery="${esc(item.id)}">查看详情</button><div class="discovery-icon-actions">${actionable?iconButton(item,'withdraw','delete_outline','删除这条提取结果'):''}${editable?iconButton(item,'correct','edit_square','修正这条内容'):''}${confirmable?iconButton(item,'confirm','check_circle_outline','确认这条内容'):''}</div></footer></article>`;
  }
  function evidenceChangeNote(item){
    const label=item.withdrawOnly?'原始档案已修改 · 旧提取结果':item.evidenceChanged?'关联原文已修改':'';
    return label?`<p class="memory-evidence-note">${label}</p>`:'';
  }
  function sourceLabel(item){
    const raw=item.raw||{};
    return raw.origin==='explicit_user'||raw.source==='manual'||raw.source==='mcp'||raw.metadata?.source==='manual'?'手动添加':'模型整理';
  }
  function iconButton(item,action,icon,label){return `<button type="button" class="discovery-icon-button" data-discovery-action="${action}" data-discovery-id="${esc(item.id)}" title="${label}" aria-label="${label}"><img src="./material-icons/${icon}.png" alt=""></button>`;}
  const personCardActions=content=>content?`<div class="person-card-actions">${content}</div>`:'';
  const personEvidence=(label,raw,kind)=>`<details class="person-review-fields"><summary>${label}</summary>
    ${window.realEvalDetails?.renderNode({kind,raw})||''}</details>`;
  const reviewPersonLater='<button type="button" class="wb-button quiet" data-person-candidate-action="defer">稍后处理</button>';
  function personMentionDelete(item){
    return item.revision?iconButton(item,'withdraw','delete_outline','删除这处人物提及'):'';
  }
  function discoveryActions(item){
    if(item.detailKind==='schema_mode_overview')return {actionable:false,editable:false,confirmable:live&&!item.decision};
    if(item.personMention)return {actionable:Boolean(live&&item.revision),confirmable:false,editable:false};
    const actionable=Boolean(live&&item.modelOrganized&&item.revision&&item.kind!=='person'&&
      item.kind!=='profile'&&(!['schema','schema_clue'].includes(item.kind)||item.schemaAction));
    const pending=actionable&&!item.decision;
    const evidenceCurrent=!item.withdrawOnly&&
      (item.kind!=='pattern'||item.raw?.evidence_review_status!=='needs_review');
    const confirmedEditable=item.decision&&(
      ['schema','schema_clue'].includes(item.kind)&&item.schemaAction||item.kind==='chain'&&item.chainAction||item.kind==='meaning'&&item.meaningAction||
      item.kind==='insight'&&['meaning','emotion_chain'].includes(item.raw?.payload_kind)||
      ['event','basic_fact','answer','pattern','resource'].includes(item.kind)
        &&item.raw?.memory_type!=='dialogue_insight');
    return {actionable,confirmable:pending&&evidenceCurrent&&(item.kind!=='chain'||item.chainAction),
      editable:actionable&&evidenceCurrent&&(pending||confirmedEditable)};
  }
  const hiddenDetailKeys=new Set(['id','user_id','raw_ref','source_archive_id','source_revision','source_archive_versions','created_at','updated_at','revision_history','metadata','identity_event_version','model_version','extraction_operation_id','origin','status','verification_status','user_verified','memory_type','emotion_chain_reviews']);
  let personReviewPage=null,personReviewItem=null,selectedPersonCandidateId=null,personReviewBusy=false,personPageInline=false,personLoadSerial=0;
  const personReviewCommandKeys=new Map();
  function customerFields(value){
    if(Array.isArray(value))return value.filter(item=>item?.review_status!=='withdrawn').map(customerFields);
    if(!value||typeof value!=='object')return value;
    return Object.fromEntries(Object.entries(value).filter(([key])=>key!=='confirmed_evidence'&&!hiddenDetailKeys.has(key)&&!key.endsWith('_id')&&!key.endsWith('_ids')&&!key.endsWith('_sha256')).map(([key,val])=>[key,customerFields(val)]));
  }
  const chainFields=discovery.chainFields;
  function chainBody(item,editing=false){
    const values=discovery.chainValues(item.raw);
    return `<section class="chain-review"><h3>单次反应链${editing?' · 修正':''}</h3><div class="chain-review-rows">${chainFields.map(([key,label])=>`<label><span>${label}</span>${editing?`<textarea data-chain-field="${key}" rows="2">${esc(values[key]||'')}</textarea>`:`<p>${esc(values[key]||'未记录')}</p>`}</label>`).join('')}</div>${editing?`<div class="chain-review-actions"><button type="button" class="wb-button light" data-save-chain-correction="${esc(item.id)}">保存修正</button><button type="button" class="wb-button quiet" data-cancel-chain-correction="${esc(item.id)}">取消</button></div>`:''}</section>`;
  }
  function openDiscovery(id){
    const item=discoveries().find(entry=>entry.id===id);if(!item)return;
    if(item.detailKind==='schema_mode_overview'){openSchemaMode(item.schemaMode);return;}
    personPageInline=false;
    $('#discovery-dialog').classList.toggle('person-review-dialog',Boolean(live&&item.personMention));
    const kind=({basic_fact:'基础信息',event:'事件'})[item.kind]||copy.kinds[item.kind]||item.kind;
    const raw=window.workbenchDiscovery.reviewedRaw(item),safeRaw=raw?customerFields(raw):null;
    $('#discovery-dialog-kind').textContent=kind;
    $('#discovery-dialog-title').textContent=item.title||kind;
    const detail=item.kind==='chain'?chainBody(item):safeRaw?window.realEvalDetails.renderNode({...item,kind:item.detailKind||item.kind,raw:safeRaw,level:['l2','l3'].includes(item.layer)?item.layer:undefined}):'';
    const basis=item.basis?`<section class="discovery-evidence"><h3>原文依据</h3><p>${esc(item.basis)}</p></section>`:'';
    const body=item.kind==='chain'&&discovery.chainEntries(item.raw).length?detail+basis
      :`<p class="discovery-full-text">${esc(item.text||'')}</p>${basis}${detail}`;
    $('#discovery-dialog-content').innerHTML=evidenceChangeNote(item)+body;
    const {actionable,confirmable,editable}=discoveryActions(item);
    $('#discovery-dialog-actions').innerHTML=`${item.sourceId?`<button type="button" class="text-link" data-view-source="${esc(item.sourceId)}">查看原文</button>`:''}<div class="discovery-icon-actions">${actionable?iconButton(item,'withdraw','delete_outline','删除这条提取结果'):''}${editable?iconButton(item,'correct','edit_square','修正这条内容'):''}${confirmable?iconButton(item,'confirm','check_circle_outline','确认这条内容'):''}</div>`;
    $('#discovery-dialog-status').textContent='';$('#discovery-dialog').showModal();
    if(live&&item.personMention&&!item.withdrawOnly)void loadPersonReview(item,false);
  }
  async function loadPersonReview(item,inline=false){
    const serial=++personLoadSerial;personPageInline=inline;
    personReviewPage=null;personReviewItem=item;
    const target=$(inline?'#person-page-detail':'#discovery-dialog-content');
    if(target)target.innerHTML='<p class="empty-note">正在读取人物身份…</p>';
    try{
      let cursor=null,generation=null,data,match=null;
      const seen=new Set();
      do{
        const params=new URLSearchParams({user_id:live.userId,event_id:item.eventId,limit:'30'});
        if(cursor){params.set('cursor',cursor);params.set('generation',generation);}
        const response=await fetch(`/api/person-review?${params}`);
        data=await response.json();if(!response.ok)throw Error(data.message||data.error||'人物身份读取失败');
        if(serial!==personLoadSerial)return;
        if(data.cursor_reset)throw Error('人物身份列表已更新，请重新打开这一条');
        match=data.candidates?.find(candidate=>candidate.mention_ids?.includes(item.mentionId));
        if(match||!data.next_cursor)break;
        if(seen.has(data.next_cursor))throw Error('人物身份列表未能继续读取，请重试');
        seen.add(data.next_cursor);cursor=data.next_cursor;generation=data.generation;
      }while(true);
      personReviewPage=data;
      selectedPersonCandidateId=match?.id||null;
      renderPersonReview(item);
    }catch(error){if(serial===personLoadSerial){const current=$(inline?'#person-page-detail':'#discovery-dialog-content');if(current)current.innerHTML=`<p class="empty-note">${esc(error.message||'人物身份读取失败，请重试')}</p>`;}}
  }
  function personDecisionControls(name,people,suggested){
    return `<div class="person-review-decisions"><label>关联已有身份<select id="person-existing-target"><option value="">${people.length?'选择已有人物':'暂无已确认人物'}</option>${people.map(person=>`<option value="${esc(person.id)}" ${person.id===suggested?'selected':''}>${esc(personOptionName(person,people))}</option>`).join('')}</select></label><button type="button" class="wb-button light" data-person-candidate-action="link_existing" ${people.length?'':'disabled'}>关联已有身份</button><label>新建人物<input id="person-new-name" maxlength="80" value="${esc(name||'')}"></label><button type="button" class="wb-button light" data-person-candidate-action="create_person">新建人物</button></div>`;
  }
  function renderPersonReview(item){
    const candidates=personReviewPage?.candidates||[];
    const candidate=candidates.find(entry=>entry.id===selectedPersonCandidateId&&entry.mention_ids?.includes(item.mentionId));
    const target=$(personPageInline?'#person-page-detail':'#discovery-dialog-content');if(!target)return;
    const entityKind=candidate?.entity_kind||item.entityKind;
    const people=(personReviewPage?.people||[]).filter(person=>person.status==='active'&&['user_confirmed','user_corrected'].includes(person.verification_status)
      &&(!entityKind||entityKind==='unknown'||person.entity_kind===entityKind));
    if(!candidate&&item.resolutionStatus==='auto_linked'){
      target.innerHTML=`<section class="person-review-detail person-review-standalone"><p class="person-review-hint">已自动关联，尚未由你确认</p><h3>${esc(item.title)}</h3>${personCardActions(personMentionDelete(item))}<section><h4>原文依据</h4><blockquote>${esc(item.basis||item.text)}</blockquote></section><p class="person-review-guidance">这处提及按已确认称呼关联了人物；如需更换对应人物，请在人物档案中纠正。</p></section>`;
      if(!personPageInline)$('#discovery-dialog-actions').innerHTML='';
      return;
    }
    if(!candidate){target.innerHTML=`<section class="person-review-detail person-review-standalone"><p class="person-review-hint">已识别人物提及，尚未建立身份</p><h3>${esc(item.title)}</h3>${personCardActions(personMentionDelete(item)+reviewPersonLater)}<section><h4>原文依据</h4><blockquote>${esc(item.basis||item.text)}</blockquote></section><p class="person-review-guidance">你可以现在判断这处提及指向谁；不会自动确认同名的其他提及。</p>${personDecisionControls(item.title,people,null)}<p class="person-inline-status" role="status"></p></section>`;if(!personPageInline)$('#discovery-dialog-actions').innerHTML='';return;}
    const related=(candidate.source_events||[]).map(event=>`<li>${esc(event.title||event.summary||'相关事件')}${event.occurred_at?` · ${esc(String(event.occurred_at).slice(0,10))}`:''}</li>`).join('');
    const evidence=candidate.mentions?.find(mention=>mention.id===item.mentionId)?.evidence_text||item.basis||item.text;
    const suggested=candidate.suggested_person_id;
    const detailKeys=['entity_kind','candidate_kind','role_label_candidates','evidence',
      'first_related_at'];
    const fullDetails=Object.fromEntries(detailKeys.filter(key=>candidate[key]!=null).map(key=>[key,customerFields(candidate[key])]));
    if(fullDetails.first_related_at)fullDetails.first_related_at=String(fullDetails.first_related_at).slice(0,10);
    const publicFields=(record,keys)=>Object.fromEntries(keys.filter(key=>record?.[key]!=null).map(key=>[key,record[key]]));
    fullDetails.evidence_highlights=(candidate.evidence_highlights||[]).map(entry=>publicFields(entry,['mention_text','text']));
    fullDetails.mentions=(candidate.mentions||[]).map(entry=>publicFields(entry,[
      'mention_text','mention_type','entity_kind','appearance_context','reference_resolution',
      'raw_role_text','role_domain','role_label_candidates','relationship_hint',
      'identity_clues','evidence_text','confidence','is_dream_or_fictional']));
    fullDetails.source_events=(candidate.source_events||[]).map(entry=>publicFields(entry,[
      'title','summary','occurred_at']));
    const alternatives=(candidate.possible_person_ids||[]).map(id=>(personReviewPage.people||[]).find(person=>person.id===id)?.canonical_name).filter(Boolean);
    const conflictDetails={conflicts:customerFields(candidate.conflicts||[]),possible_people:alternatives};
    const conflicts=conflictDetails.conflicts.length||alternatives.length
      ?personEvidence('人物冲突',conflictDetails,'identity_candidate'):'';
    const extra=window.realEvalDetails?.renderNode({kind:'identity_candidate',raw:fullDetails})||'';
    if(!personPageInline)$('#discovery-dialog-title').textContent=candidate.display_name||item.title;
    const detail=`<div class="person-review-detail"><p class="person-review-hint">${suggested?'建议关联已有身份':'待确认身份'}</p><h3>${esc(item.title)}</h3>${personCardActions(personMentionDelete(item)+reviewPersonLater)}<section><h4>这处提及的原文</h4><blockquote>${esc(evidence)}</blockquote></section>${related?`<section><h4>${(candidate.source_events||[]).length>1?'这个候选涉及的事件':'关联事件'}</h4><ul>${related}</ul></section>`:''}${conflicts}<details class="person-review-fields"><summary>来源与提取详情</summary>${extra}</details>${personDecisionControls(item.title,people,suggested)}<p class="person-inline-status" role="status"></p></div>`;
    target.innerHTML=detail;
    if(!personPageInline)$('#discovery-dialog-actions').innerHTML=item.sourceId?`<button type="button" class="text-link" data-view-source="${esc(item.sourceId)}">查看原文</button>`:'';
  }
  async function submitPersonReview(action){
    if(!live||!personReviewPage||!personReviewItem||personReviewBusy)return;
    const item=personReviewItem;
    let candidate=personReviewPage.candidates.find(entry=>entry.id===selectedPersonCandidateId&&entry.mention_ids?.includes(item.mentionId));
    const root=$(personPageInline?'#person-page-detail':'#discovery-dialog');
    const status=root?.querySelector(personPageInline?'.person-inline-status':'#discovery-dialog-status');
    const payload={user_id:live.userId,action,selected_mention_ids:[item.mentionId],review_event_id:item.eventId,review_generation:personReviewPage.generation};
    if(action==='link_existing'){payload.person_id=root?.querySelector('#person-existing-target')?.value;if(!payload.person_id){if(status)status.textContent='请选择已有人物';return;}}
    if(action==='create_person'){payload.canonical_name=root?.querySelector('#person-new-name')?.value.trim();if(!payload.canonical_name){if(status)status.textContent='请填写人物名称';return;}}
    personReviewBusy=true;if(status)status.textContent='正在保存…';
    try{
      if(!candidate){
        const prepared=await fetch(`/api/person-mentions/${encodeURIComponent(item.mentionId)}/candidate`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({user_id:live.userId})});
        const preparedResult=await prepared.json().catch(()=>({}));if(!prepared.ok)throw Error(preparedResult.message||preparedResult.error||'人物身份准备失败，请刷新后重试');
        candidate=preparedResult.candidate;if(!candidate?.id)throw Error('人物身份准备失败，请刷新后重试');
        const params=new URLSearchParams({user_id:live.userId,event_id:item.eventId,limit:'1'});
        const refreshed=await fetch(`/api/person-review?${params}`);
        const page=await refreshed.json().catch(()=>({}));if(!refreshed.ok||!page.generation)throw Error(page.message||page.error||'人物身份列表读取失败，请刷新后重试');
        payload.review_generation=page.generation;
      }
      const key=JSON.stringify([candidate.id,item.mentionId,payload.review_generation,action,
        payload.person_id||payload.canonical_name||'']);
      if(!personReviewCommandKeys.has(key))personReviewCommandKeys.set(key,`workbench-person:${crypto.randomUUID()}`);
      payload.idempotency_key=personReviewCommandKeys.get(key);
      const response=await fetch(`/api/person-review/${encodeURIComponent(candidate.id)}/resolve`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      const result=await response.json().catch(()=>({}));if(!response.ok)throw Error(result.message||result.error||'保存失败，请重试');
      if(result.candidate?.status!==(action==='defer'?'deferred':'accepted'))throw Error(result.message||'身份状态未按预期保存，请刷新后核对');
      await reloadPreservingView({refreshConversations:false});
    }catch(error){if(status)status.textContent=error.message||'保存失败，请重试';}
    finally{personReviewBusy=false;}
  }
  async function submitDiscoveryAction(item,action,value,origin){
    const withdrawing=action==='withdraw'&&$('#discovery-withdraw-dialog').open;
    const status=withdrawing?$('#discovery-withdraw-status'):
      $('#discovery-dialog').open?$('#discovery-dialog-status'):
      origin?.closest('.discovery-card,.pattern-inline-detail')?.querySelector('.live-action-status')
        ||document.querySelector(`.discovery-card[data-discovery-id="${CSS.escape(item.id)}"] .live-action-status`);
    if(action==='correct'&&value===undefined&&item.kind==='schema'&&item.schemaAction){
      if(!$('#discovery-dialog').open)openDiscovery(item.id);
      $('#discovery-dialog-content .discovery-correction')?.remove();
      const editor=document.createElement('div');editor.className='discovery-correction';
      if(item.detailKind==='manual_schema'){
        editor.innerHTML=`<h3>修正用户图式陈述</h3><label>内容<textarea data-schema-content maxlength="2000" rows="3">${esc(item.raw?.content||item.text||'')}</textarea></label><label>图式模式<input data-schema-mode value="${esc(item.raw?.metadata?.mode||'')}"></label><label>应对方式<input data-schema-coping value="${esc(item.raw?.metadata?.coping_style||'')}"></label><button type="button" class="wb-button light" data-save-schema-l2="${esc(item.id)}">保存图式</button>`;
      }else if(item.detailKind==='schema_mode_signals'){
        const options=path=>Object.entries(window.workbenchEnumLabels||{}).filter(([key])=>key.startsWith(path+'.')).map(([key,label])=>`<option value="${esc(key.slice(path.length+1))}" ${key.slice(path.length+1)===item.raw?.[path.endsWith('.mode')?'mode':'coping_style']?'selected':''}>${esc(label)}</option>`).join('');
        editor.innerHTML=`<h3>修正图式模式</h3><label>模式<select data-schema-mode>${options('schema_mode_signals[].mode')}</select></label><label>应对方式<select data-schema-coping>${options('schema_mode_signals[].coping_style')}</select></label><button type="button" class="wb-button light" data-save-schema-l2="${esc(item.id)}">保存图式</button>`;
      }else{
        editor.innerHTML=`<h3>修正图式候选评估</h3><label>评估结论<select data-schema-decision><option value="keep" ${item.raw?.decision==='keep'?'selected':''}>保留</option><option value="downweight" ${item.raw?.decision==='downweight'?'selected':''}>降低权重</option><option value="block_promotion" ${item.raw?.decision==='block_promotion'?'selected':''}>不升级</option></select></label><label>理由<textarea data-schema-reason maxlength="500" rows="4">${esc(item.raw?.reason||'')}</textarea></label><button type="button" class="wb-button light" data-save-schema-l2="${esc(item.id)}">保存评估</button>`;
      }
      $('#discovery-dialog-content').append(editor);editor.querySelector('select')?.focus();return;
    }
    if(action==='correct'&&value===undefined&&item.kind==='schema_clue'&&item.schemaAction){
      if(!$('#discovery-dialog').open)openDiscovery(item.id);
      $('#discovery-dialog-content .discovery-correction')?.remove();
      const path='schema_signals[].schema.';
      const options=Object.entries(window.workbenchEnumLabels||{}).filter(([key])=>key.startsWith(path));
      const editor=document.createElement('div');editor.className='discovery-correction';
      editor.innerHTML=`<h3>调整图式线索</h3><label>图式类别<select data-schema-category>${options.map(([key,label])=>`<option value="${esc(key.slice(path.length))}" ${key.slice(path.length)===item.raw?.schema?'selected':''}>${esc(label)}</option>`).join('')}</select></label><label>原文依据<textarea data-schema-evidence rows="4">${esc(item.raw?.evidence_text||item.text||'')}</textarea></label><button type="button" class="wb-button light" data-save-schema-review="${esc(item.id)}">保存线索</button>`;
      $('#discovery-dialog-content').append(editor);editor.querySelector('select')?.focus();return;
    }
    if(action==='confirm'&&value===undefined&&item.kind==='resource'&&item.raw?.memory_type==='dialogue_insight'&&!$('#discovery-dialog').open){
      const metadata=item.raw.metadata||{};
      if(!metadata.name||!metadata.resource_type||!metadata.source_event_id||!metadata.evidence_text){
        if(status)status.textContent='资源信息尚未补齐，请通过“查看详情”核对后确认';return;
      }
      const savedChoice=metadata.resource_action==='create_new'||metadata.resource_action==='link_existing'&&metadata.resource_id;
      const existing=model.memories.filter(node=>node.kind==='resource'&&node.status==='confirmed'&&
        node.title?.trim().toLocaleLowerCase()===metadata.name.trim().toLocaleLowerCase()&&
        node.raw?.resource_type===metadata.resource_type);
      if(!savedChoice&&(metadata.resource_matches?.length||existing.length)){
        if(status)status.textContent='发现相似资源，请通过“查看详情”选择关联或新建';return;
      }
      value={resource_action:savedChoice?metadata.resource_action:'create_new'};
      if(metadata.resource_action==='link_existing')value.resource_id=metadata.resource_id;
    }
    if(['confirm','correct'].includes(action)&&value===undefined&&item.kind==='resource'&&item.raw?.memory_type==='dialogue_insight'){
      if(!$('#discovery-dialog').open)openDiscovery(item.id);
      const metadata=item.raw.metadata||{},existing=model.memories.filter(node=>node.kind==='resource'&&node.status==='confirmed');
      const types={person:'人物',activity:'活动',place:'地点',phrase:'话语',object:'物品',routine:'日常做法',body_action:'身体行动',value:'价值',memory:'回忆',music:'音乐',sound:'声音',video:'视频'};
      $('#discovery-dialog-content .discovery-correction')?.remove();
      const editor=document.createElement('div');editor.className='discovery-correction';
      editor.innerHTML=`<h3>${action==='confirm'?'确认资源':'修正资源'}</h3><label>名称<input data-resource-name maxlength="200" value="${esc(metadata.name||item.title||'')}"></label><label>类别<select data-resource-type><option value="">请选择类别</option>${Object.entries(types).map(([key,label])=>`<option value="${key}" ${metadata.resource_type===key?'selected':''}>${label}</option>`).join('')}</select></label><label>原文依据<textarea data-resource-evidence rows="3">${esc(metadata.evidence_text||item.raw.evidence_text||'')}</textarea></label><label>保存方式<select data-resource-action><option value="">请选择</option><option value="create_new" ${existing.length?'':'selected'}>确认新资源</option>${existing.length?'<option value="link_existing">关联已有资源</option>':''}</select></label>${existing.length?`<label>已有人物或资源<select data-resource-existing><option value="">请选择已有资源</option>${existing.map(node=>`<option value="${esc(node.id)}">${esc(node.title)}</option>`).join('')}</select></label>`:''}<button type="button" class="wb-button light" data-save-resource-review="${esc(item.id)}" data-resource-review-action="${action}">保存</button>`;
      $('#discovery-dialog-content').append(editor);editor.querySelector('input')?.focus();return;
    }
    if(action==='correct'&&value===undefined){
      if(!$('#discovery-dialog').open)openDiscovery(item.id);
      if(item.kind==='chain'){$('#discovery-dialog-content .chain-review')?.remove();$('#discovery-dialog-content').insertAdjacentHTML('beforeend',chainBody(item,true));$('#discovery-dialog-content [data-chain-field]')?.focus();return;}
      if(item.kind==='pattern'){
        $('#discovery-dialog-content .discovery-correction')?.remove();
        const chain=patternChain(item)||{},editor=document.createElement('div');editor.className='discovery-correction';
        editor.innerHTML=`<h3>修正长期模式</h3><label>模式名称<input data-pattern-name maxlength="120" value="${esc(item.raw?.pattern_name||item.raw?.metadata?.display_title||item.title||'')}"></label>${chainFields.map(([key,label])=>`<label>${label}<textarea data-pattern-chain="${key}" maxlength="500" rows="2">${esc(chain[key]||'')}</textarea></label>`).join('')}<button class="wb-button light" type="button" data-save-pattern-correction="${esc(item.id)}">保存修正</button>`;
        $('#discovery-dialog-content').append(editor);editor.querySelector('input')?.focus();return;
      }
      const editor=document.createElement('div');editor.className='discovery-correction';
      const editableText=item.kind==='basic_fact'?item.raw?.value||item.text
        :item.kind==='pattern'?item.raw?.pattern_name||item.text||item.title:item.text;
      editor.innerHTML=`<label for="discovery-correction-text">修正内容</label><textarea id="discovery-correction-text" rows="5">${esc(editableText)}</textarea><button class="wb-button light" type="button" data-save-discovery-correction="${esc(item.id)}">保存修正</button>`;
      $('#discovery-dialog-content').append(editor);editor.querySelector('textarea').focus();return;
    }
    if(!live){if(status)status.textContent='演示内容暂不保存';return;}
    const targetId=item.withdrawTarget||item.id;
    const buttons=[...document.querySelectorAll(`[data-discovery-id="${CSS.escape(item.id)}"]:is([data-discovery-action],[data-schema-evidence-field])`)];
    buttons.forEach(button=>button.disabled=true);
    if(withdrawing)$('#confirm-discovery-withdraw').disabled=true;
    if(status)status.textContent='正在保存…';
    try{
      const response=await fetch('/api/dsh/review/act',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({user_id:live.userId,store_id:live.storeId,id:targetId,revision:item.revision,action,value,command_id:`workbench:${crypto.randomUUID()}`})});
      const result=await response.json().catch(()=>({}));if(!response.ok)throw Error(result.message||result.error||'保存失败，请重试');
      if(result.outcome==='needs_input')throw Error('资源信息尚未补齐，请通过“查看详情”核对名称、类别、原文依据和保存方式');
      await reloadPreservingView({refreshConversations:false,focusId:item.personMention||item.personIdentity?null:item.id,
        singleCard:withdrawing||!$('#discovery-dialog').open});
    }catch(error){if(status)status.textContent=error.message||'保存失败，请重试';buttons.forEach(button=>button.disabled=false);if(withdrawing)$('#confirm-discovery-withdraw').disabled=false;}
  }
  let withdrawalItem=null,withdrawalOrigin=null,withdrawalKind=null;
  function requestWithdrawal(item,origin,kind='published'){
    withdrawalItem=item;withdrawalOrigin=origin;withdrawalKind=kind;
    const candidate=kind==='candidate';
    const event=!candidate&&item.kind==='event';
    $('#discovery-withdraw-title').textContent=candidate?'不采用候选内容':event?'删除事件':item.personIdentity?'删除人物':'删除提取结果';
    $('#discovery-withdraw-description').textContent=candidate?'将这条候选标为不采用。原文仍保留。':
      event?'将从「记忆」页和召回结果中移除这件事及其专属的 L1 内容。原始档案会保留。':
        item.personIdentity?'将移除人物资料和身份关联。相关人物提及回到待确认，事件和原始档案会保留。':
        item.personMention?'将移除这件事里选中的人物提及。原始档案会保留。':
          '将从「记忆」页和召回结果中移除选中的内容。原始档案会保留。';
    $('#confirm-discovery-withdraw').textContent=candidate?'不采用这条候选':event?'删除事件':item.personIdentity?'删除人物':'删除这条内容';
    $('#discovery-withdraw-item').textContent=item.title||item.text||'这条内容';
    $('#discovery-withdraw-status').textContent='';
    $('#confirm-discovery-withdraw').disabled=false;
    $('#discovery-withdraw-dialog').showModal();
    $('#cancel-discovery-withdraw').focus();
  }
  const liveCommandKeys=new Map();
  async function submitLiveReview(item,decision,proposal,sheet){
    if(!item.liveReview||item.decision)return;
    const action=decision==='accepted'?'confirm':decision==='revised'?'correct':'reject';
    const confirming=$('#discovery-withdraw-dialog').open&&decision==='rejected';
    const status=confirming?$('#discovery-withdraw-status'):sheet?.querySelector('.live-action-status'),buttons=sheet?.querySelectorAll('button');
    const commandKey=`${item.id}:${action}:${proposal||''}`;
    if(!liveCommandKeys.has(commandKey))liveCommandKeys.set(commandKey,`dsh-demo:${crypto.randomUUID()}`);
    const payload={user_id:live.userId,store_id:live.storeId,action,idempotency_key:liveCommandKeys.get(commandKey),expected_updated_at:item.expectedUpdatedAt||item.raw?.updated_at};
    if(action==='correct')payload[item.reviewTarget==='answer'?'answer_contents':'edited_claim']=proposal;
    buttons?.forEach(button=>button.disabled=true);if(confirming)$('#confirm-discovery-withdraw').disabled=true;if(status)status.textContent='正在保存…';
    try{
      const endpoint=item.reviewTarget==='answer'?`/api/answers/${encodeURIComponent(item.id)}/review`:`/api/insights/${encodeURIComponent(item.id)}/review`;
      const response=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      const result=await response.json().catch(()=>({}));if(!response.ok)throw Error(result.message||result.error||'保存失败，请重试');
      await reloadPreservingView({refreshConversations:false,focusId:item.id,singleCard:sheet?.classList.contains('discovery-card')});
    }catch(error){if(status)status.textContent=error.message||'保存失败，请重试';buttons?.forEach(button=>button.disabled=false);if(confirming)$('#confirm-discovery-withdraw').disabled=false;}
  }
  function decide(id,decision,proposal,peopleBefore,raw,sheet){const item=reviews.find(r=>r.id===id);if(!item)return;if(live){void submitLiveReview(item,decision,proposal,sheet);return;}state.lastReview={id,decision:item.decision,proposal:item.proposal,raw:item.raw,peopleBefore};item.decision=decision;if(proposal!==undefined)item.proposal=proposal;if(raw!==undefined)item.raw=raw;if($('#discovery-dialog').open)$('#discovery-dialog').close();renderReviews();$('#workbench-toast span').textContent='已更新本页演示结果，刷新后还原。';$('#workbench-toast').hidden=false;}
  workspaceTabs.addEventListener('click',event=>{
    const tab=event.target.closest('[data-workspace]');
    if(tab)setView(tab.dataset.workspace);
  });
  workspaceTabs.addEventListener('keydown',event=>{
    const tab=event.target.closest('[data-workspace]');
    if(!tab||!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;
    event.preventDefault();
    const index=views.indexOf(tab.dataset.workspace),last=views.length-1;
    const step=event.key==='ArrowRight'?1:-1;
    const next=event.key==='Home'?0:event.key==='End'?last:(index+step+views.length)%views.length;
    setView(views[next],{focus:true});
  });
  $('#project-intro-to-archive').addEventListener('click',()=>setView('archive',{focus:true}));
  const practiceDialog=$('#project-practice-dialog');
  const practiceTitle=$('#project-practice-dialog-title');
  let practiceTrigger=null;
  for(const button of document.querySelectorAll('.project-practice-trigger')){
    button.addEventListener('click',()=>{
      const card=button.closest('.project-practice-card');
      practiceTrigger=button;
      practiceTitle.textContent=card.querySelector('h4').textContent;
      $('#project-practice-dialog-content').replaceChildren(card.querySelector('template').content.cloneNode(true));
      practiceDialog.showModal();
      practiceDialog.scrollTop=0;
      practiceTitle.focus({preventScroll:true});
    });
  }
  practiceDialog.addEventListener('close',()=>{
    practiceTrigger?.focus({preventScroll:true});
    practiceTrigger=null;
  });
  document.addEventListener('click',e=>{
    const b=e.target.closest('button');if(!b)return;
    if(b.dataset.memoryEmptyAction==='archive'){setView('archive',{focus:true});return;}
    if(b.dataset.memoryEmptyAction==='review'){
      showMemoryCategory({filter:'event',mode:'review'});
      $('#discovery-states [data-discovery-mode="review"]')?.focus();return;
    }
    if(b.dataset.memoryEmptyAction==='insight'){$('#open-understanding-update')?.click();return;}
    if(b.dataset.openSchemaMode){openSchemaMode(b.dataset.openSchemaMode);return;}
    if(b.dataset.schemaEvidenceField){
      const item=discoveries().find(entry=>entry.id===b.dataset.discoveryId);
      if(item)void submitDiscoveryAction(item,'confirm',{evidence_field:b.dataset.schemaEvidenceField,
        evidence_index:Number(b.dataset.schemaEvidenceIndex)},b);
      return;
    }
    if(b.dataset.personCardAdd){
      const addingRole=b.dataset.personCardAdd==='role';
      const list=b.closest('fieldset').querySelector(addingRole?'[data-person-roles]':'[data-person-effects]');
      const raw=model.liveEnvelope?.confirmed_people?.find(person=>person.id===b.form.dataset.personId);
      list.insertAdjacentHTML('beforeend',addingRole?personRoleEditor({},personRoleChoices(raw)):personEffectEditor());
      list.lastElementChild?.querySelector('select')?.focus();return;
    }
    if(b.dataset.personCardRemove!==undefined){b.closest('[data-person-card-role],[data-person-card-effect]')?.remove();return;}
    if(b.dataset.schemaGroup){selectedSchemaKey=b.dataset.schemaGroup;renderReviews();$('#workbench-review-list [data-schema-group="'+CSS.escape(selectedSchemaKey)+'"]')?.focus();return;}
    if(b.dataset.schemaCoping!==undefined){selectedCopingStyle=b.dataset.schemaCoping;renderReviews();$('#workbench-review-list [data-schema-coping="'+CSS.escape(selectedCopingStyle)+'"]')?.focus();return;}
    if(b.dataset.patternPageItem){selectedPatternItemId=b.dataset.patternPageItem;renderReviews();$('#workbench-review-list [data-pattern-page-item="'+CSS.escape(selectedPatternItemId)+'"]')?.focus();return;}
    if(b.dataset.personPageItem){selectedPersonItemId=b.dataset.personPageItem;renderReviews();$('#workbench-review-list [data-person-page-item="'+CSS.escape(selectedPersonItemId)+'"]')?.focus();return;}
    if(b.dataset.personCandidateAction){void submitPersonReview(b.dataset.personCandidateAction);return;}
    if(b.dataset.discoveryPage){
      const target=b.dataset.discoveryPage;
      if(target==='prev')state.discoveryPage--;
      else if(target==='next')state.discoveryPage++;
      else state.discoveryPage=Number(target)-1;
      renderReviews();
      const pager=state.filter==='person'?$('#person-list-pages'):$('#discovery-pages');
      const active=pager.querySelector(`[data-discovery-page="${target}"]:enabled`)||pager.querySelector('[aria-current="page"]');
      active?.focus({preventScroll:true});
      $('#panel-discovery').scrollTo({top:0,behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth'});
      return;
    }
    if(b.dataset.openReview){openReview(b.dataset.openReview);return;}
    if(b.dataset.openReviewEdit){openReview(b.dataset.openReviewEdit);const editor=$('#discovery-dialog-content .review-editor');if(editor){editor.hidden=false;editor.querySelector('textarea,select')?.focus();}return;}
    if(b.dataset.openDiscovery){openDiscovery(b.dataset.openDiscovery);return;}
    if(b.dataset.deleteListedMention){
      const mention=(model.liveEnvelope?.person_mentions||[]).find(entry=>entry.id===b.dataset.deleteListedMention);
      if(mention?.revision)requestWithdrawal({
        id:`person-mention-${mention.id}`,kind:'person',personMention:true,
        withdrawTarget:`person-mention:${mention.id}`,title:mention.mention_text,revision:mention.revision,
      },b);
      return;
    }
    if(b.dataset.discoveryAction){const item=discoveries().find(entry=>entry.id===b.dataset.discoveryId);if(item){if(b.dataset.discoveryAction==='withdraw')requestWithdrawal(item,b);else void submitDiscoveryAction(item,b.dataset.discoveryAction,undefined,b);}return;}
    if(b.dataset.saveDiscoveryCorrection){const item=discoveries().find(entry=>entry.id===b.dataset.saveDiscoveryCorrection),value=$('#discovery-correction-text')?.value.trim();if(item&&value)void submitDiscoveryAction(item,'correct',value);return;}
    if(b.dataset.savePatternCorrection){
      const item=discoveries().find(entry=>entry.id===b.dataset.savePatternCorrection),editor=b.closest('.discovery-correction');if(!item||!editor)return;
      const value={pattern_name:editor.querySelector('[data-pattern-name]')?.value.trim(),emotion_behavior_chain:Object.fromEntries(chainFields.map(([key])=>[key,editor.querySelector(`[data-pattern-chain="${key}"]`)?.value.trim()||'']))};
      if(!value.pattern_name||!Object.values(value.emotion_behavior_chain).some(Boolean)){$('#discovery-dialog-status').textContent='请填写模式名称和至少一段反应链';return;}
      void submitDiscoveryAction(item,'correct',value);return;
    }
    if(b.dataset.saveResourceReview){
      const item=discoveries().find(entry=>entry.id===b.dataset.saveResourceReview),editor=b.closest('.discovery-correction');if(!item||!editor)return;
      const resource_action=editor.querySelector('[data-resource-action]')?.value;
      const value={resource_name:editor.querySelector('[data-resource-name]')?.value.trim(),resource_type:editor.querySelector('[data-resource-type]')?.value,
        evidence_text:editor.querySelector('[data-resource-evidence]')?.value.trim(),resource_action,
        resource_id:editor.querySelector('[data-resource-existing]')?.value||'',source_event_id:item.raw?.metadata?.source_event_id||item.raw?.source_event_ids?.[0]||''};
      if(!value.resource_name||!value.resource_type||!value.evidence_text||!resource_action||resource_action==='link_existing'&&!value.resource_id){$('#discovery-dialog-status').textContent='请补齐资源名称、类别、原文依据和保存方式';return;}
      if(b.dataset.resourceReviewAction==='correct')value.edited_claim=value.resource_name;
      void submitDiscoveryAction(item,b.dataset.resourceReviewAction,value);return;
    }
    if(b.dataset.saveSchemaReview){
      const item=discoveries().find(entry=>entry.id===b.dataset.saveSchemaReview),editor=b.closest('.discovery-correction');if(!item||!editor)return;
      const value={schema:editor.querySelector('[data-schema-category]')?.value,
        evidence_text:editor.querySelector('[data-schema-evidence]')?.value.trim()};
      if(!value.schema||!value.evidence_text){$('#discovery-dialog-status').textContent='请选择图式类别并填写原文依据';return;}
      void submitDiscoveryAction(item,'correct',value);return;
    }
    if(b.dataset.saveSchemaL2){
      const item=discoveries().find(entry=>entry.id===b.dataset.saveSchemaL2),editor=b.closest('.discovery-correction');if(!item||!editor)return;
      const value=item.detailKind==='manual_schema'
        ?{content:editor.querySelector('[data-schema-content]')?.value.trim(),mode:editor.querySelector('[data-schema-mode]')?.value.trim(),coping_style:editor.querySelector('[data-schema-coping]')?.value.trim()}
        :item.detailKind==='schema_mode_signals'
        ?{mode:editor.querySelector('[data-schema-mode]')?.value,coping_style:editor.querySelector('[data-schema-coping]')?.value}
        :{decision:editor.querySelector('[data-schema-decision]')?.value,reason:editor.querySelector('[data-schema-reason]')?.value.trim()||''};
      if(['schema_mode_signals','manual_schema'].includes(item.detailKind)&&(!value.mode||!value.coping_style||item.detailKind==='manual_schema'&&!value.content)){$('#discovery-dialog-status').textContent='请填写内容、模式和应对方式';return;}
      void submitDiscoveryAction(item,'correct',value);return;
    }
    if(b.dataset.saveChainCorrection){
      const item=discoveries().find(entry=>entry.id===b.dataset.saveChainCorrection);
      if(!item)return;
      const value=Object.fromEntries(chainFields.map(([key])=>[key,$(`#discovery-dialog-content [data-chain-field="${key}"]`).value.trim()]));
      if(Object.values(value).some(Boolean))void submitDiscoveryAction(item,'correct',value);
      else $('#discovery-dialog-status').textContent='请填写至少一项';
      return;
    }
    if(b.dataset.cancelChainCorrection){$('#discovery-dialog').close();openDiscovery(b.dataset.cancelChainCorrection);return;}
    if(b.dataset.viewEvent)openEvent(b.dataset.viewEvent);
    if(b.dataset.viewSource){if($('#discovery-dialog').open)$('#discovery-dialog').close();openSource(b.dataset.viewSource);}
    if(b.hasAttribute('data-return-source')){state.sourceId=null;state.returnTo=null;setView('graph');}
    if(b.dataset.reviewFilter)showMemoryCategory({filter:b.dataset.reviewFilter});
    if(b.dataset.discoveryMode)showMemoryCategory({mode:b.dataset.discoveryMode});
    if(b.dataset.reviewDecision){const item=reviews.find(entry=>entry.id===b.dataset.reviewItem);if(live&&item&&b.dataset.reviewDecision==='rejected')requestWithdrawal(item,b,'candidate');else decide(b.dataset.reviewItem,b.dataset.reviewDecision,undefined,undefined,undefined,b.closest('.review-sheet,.discovery-card'));}
    if(b.dataset.editReview){const editor=b.closest('.review-sheet').querySelector('.review-editor');editor.hidden=false;editor.querySelector('textarea,select').focus();}
    if(b.dataset.cancelEdit)b.closest('.review-editor').hidden=true;
    if(b.dataset.saveReview){
      const editor=b.closest('.review-editor'),item=reviews.find(r=>r.id===b.dataset.saveReview),input=editor.querySelector('textarea,select');
      if(item.kind==='chain'){
        const raw={...item.raw};editor.querySelectorAll('[data-chain-key]').forEach(field=>{const key=field.dataset.chainKey;raw[key]=Array.isArray(item.raw?.[key])?field.value.split('\n').map(s=>s.trim()).filter(Boolean):field.value.trim();});
        const text=discovery.chainText(raw);if(text)decide(item.id,'revised',text,undefined,raw,b.closest('.review-sheet'));else input.focus();
      }else if(item.detailKind==='schema'){
        const raw={...item.raw};editor.querySelectorAll('[data-schema-key]').forEach(field=>{raw[field.dataset.schemaKey]=field.value;});
        const key=item.raw.mode?'mode':'schema',path=`${key==='schema'?'schema_signals':'schema_mode_signals'}[].${key}`;
        if(raw[key])decide(item.id,'revised',copy.value(path,raw[key]),undefined,raw,b.closest('.review-sheet'));else input.focus();
      }else{const text=input.value.trim();if(text)decide(item.id,'revised',text,undefined,undefined,b.closest('.review-sheet'));else input.focus();}
    }
    if(b.dataset.restoreReview)decide(b.dataset.restoreReview,undefined);
  });
  $('#discovery-search').addEventListener('input',()=>{state.discoveryPage=0;selectedSchemaKey=null;renderReviews();});
  const graphSearch=$('#graph-search'),graphResults=$('#graph-search-results');
  const graphCorpus=node=>[node.title,node.text,node.summary,node.description,node.value,node.basis,node.typeName,
    ...(node.tags||[]),JSON.stringify(customerFields(node.raw||{}))].filter(Boolean).join(' ').toLocaleLowerCase();
  const graphIndex=()=> (model.graphCatalog?.fullNodes||model.nodes).map(node=>({node,text:graphCorpus(node)}));
  const catalog=model.graphCatalog;
  const graphGroupPages={l1:0,l2:0,l3:0,schema:0,year:0,person:0,theme:0};
  let graphSearchPage=0;
  const graphGroupSize=12,graphSearchSize=30;
  const graphNavigate=changes=>{const url=new URL(location.href);url.searchParams.set('view','graph');
    for(const [key,value] of Object.entries(changes))value==null?url.searchParams.delete(key):url.searchParams.set(key,String(value));
    location.assign(url);};
  if(catalog){
    const groupPane=$('#graph-groups'),localNav=$('#graph-local-nav');
    if(!catalog.active&&!catalog.focusedNodeId){
      $('#stage').classList.add('graph-group-mode');groupPane.hidden=false;
      const sections=[...(catalog.groups.some(group=>group.kind==='l1')?[['l1','L1 基础信息']]:[]),['l2','长期记忆'],...(catalog.groups.some(group=>group.kind==='l3')?[['l3','已有画像']]:[]),['schema','按图式'],['year','按年份'],['person','按人物'],['theme','按主题']];
      let groupsCollapsed=sessionStorage.getItem('psy-memory-graph-groups-collapsed')!=='false';
      let renderedCatalog;
      const setGroupsCollapsed=collapsed=>{
        groupsCollapsed=collapsed;groupPane.classList.toggle('is-collapsed',collapsed);
        $('#stage').classList.toggle('graph-groups-collapsed',collapsed);
        const toggle=groupPane.querySelector('[data-graph-groups-toggle]');
        if(toggle){toggle.setAttribute('aria-expanded',String(!collapsed));toggle.setAttribute('aria-label',collapsed?'展开记忆分组':'收起记忆分组');toggle.title=collapsed?'展开记忆分组':'收起记忆分组';}
        sessionStorage.setItem('psy-memory-graph-groups-collapsed',String(collapsed));
        window.networkReferenceUI.reflow();
      };
      const updateVisibleCounts=()=>{
        const current=model.graphCatalog;
        if(!current.visibleL2Counts)return;
        for(const group of current.groups.filter(group=>group.kind==='l2')){
          const button=groupPane.querySelector(`[data-graph-group="${group.key}"]`);
          if(!button||!group.count)continue;
          const shown=current.visibleL2Counts.get(group.memoryKind)||0;
          button.querySelector('span').textContent=shown<group.count
            ?`${group.count} 条 · 首页 ${shown} 条`:`${group.count} 条长期记忆`;
        }
      };
      const renderGroups=()=>{renderedCatalog=model.graphCatalog;groupPane.innerHTML=`<div class="graph-groups-head"><h3>记忆分组</h3><button type="button" data-graph-groups-toggle aria-controls="graph-groups-body"><span>记忆分组</span><img src="./material-icons/chevron_right.png" alt=""></button></div><div id="graph-groups-body" class="graph-groups-body">${sections.map(([kind,title])=>{
        const groups=renderedCatalog.groups.filter(group=>group.kind===kind),pages=Math.ceil(groups.length/graphGroupSize);
        const page=Math.min(graphGroupPages[kind],Math.max(0,pages-1));
        return `<section><h4>${title}</h4><div class="graph-group-grid">${groups.slice(page*graphGroupSize,(page+1)*graphGroupSize).map(group=>`<button type="button" data-graph-group="${esc(group.key)}" ${group.count?'':'disabled'}><strong>${esc(group.label)}</strong><span>${group.count?`${group.count} ${kind==='l1'?'条基础信息':kind==='l2'?'条长期记忆':kind==='l3'?'份画像':kind==='schema'?'条线索':'个事件'}`:'暂无内容'}</span></button>`).join('')||'<p>暂无内容</p>'}</div>${pages>1?`<div class="graph-group-pages"><button type="button" data-graph-group-page="${kind}:prev" ${page===0?'disabled':''}>上一页</button><span>${page+1} / ${pages}</span><button type="button" data-graph-group-page="${kind}:next" ${page===pages-1?'disabled':''}>下一页</button></div>`:''}</section>`;
      }).join('')}</div>`;setGroupsCollapsed(groupsCollapsed);updateVisibleCounts();};
      window.addEventListener('workbench:graph-overview',()=>{
        if(renderedCatalog!==model.graphCatalog)renderGroups();
        else updateVisibleCounts();
      });
      renderGroups();
      groupPane.addEventListener('click',event=>{if(event.target.closest('[data-graph-groups-toggle]')){setGroupsCollapsed(!groupsCollapsed);return;}
        const button=event.target.closest('[data-graph-group]');if(button){graphNavigate({graph_group:button.dataset.graphGroup,graph_node:null,graph_page:null});return;}
        const pager=event.target.closest('[data-graph-group-page]');if(pager){const [kind,direction]=pager.dataset.graphGroupPage.split(':');graphGroupPages[kind]+=direction==='next'?1:-1;renderGroups();}});
    }else{
      localNav.hidden=false;
      const title=catalog.active?.label||model.byId.get(catalog.focusedNodeId)?.title||'局部记忆';
      const count=catalog.active?.kind==='l2'?`${catalog.active.count} 条长期记忆`:catalog.active?.kind==='l3'?`${catalog.active.count} 份画像`:catalog.active?.kind==='schema'?`${catalog.active.count} 条线索 · ${catalog.visibleEventCount} 个关联事件`:catalog.active?`${catalog.visibleEventCount} / ${catalog.active.count} 个事件`:`${catalog.visibleEventCount} 个关联事件`;
      localNav.innerHTML=`<button type="button" data-graph-back>返回分组</button><span>${esc(title)} · ${count}</span>${catalog.active&&catalog.page>0?'<button type="button" data-graph-prev>上一批</button>':''}${catalog.hasMore?`<button type="button" data-graph-next>${catalog.active?.kind==='schema'?'更多线索':catalog.active?.kind==='l3'?'更多画像':'更多事件'}</button>`:''}`;
      localNav.addEventListener('click',event=>{if(event.target.closest('[data-graph-back]'))graphNavigate({graph_group:null,graph_node:null,graph_page:null});
        if(event.target.closest('[data-graph-prev]'))graphNavigate({graph_page:catalog.page-1});
        if(event.target.closest('[data-graph-next]'))graphNavigate({graph_page:catalog.page+1});});
      if(catalog.focusedNodeId)requestAnimationFrame(()=>window.networkReferenceUI.openNode(catalog.focusedNodeId,{center:true}));
    }
  }
  function renderGraphSearch(){
    const term=graphSearch.value.trim().toLocaleLowerCase();
    if(!term){graphResults.hidden=true;graphResults.innerHTML='';return;}
    const hits=graphIndex().filter(entry=>entry.text.includes(term));
    graphResults.hidden=false;
    const pages=Math.max(1,Math.ceil(hits.length/graphSearchSize));graphSearchPage=Math.min(graphSearchPage,pages-1);
    graphResults.innerHTML=`<p>${hits.length?`找到 ${hits.length} 条内容`:'没有相符内容'}</p>${hits.slice(graphSearchPage*graphSearchSize,(graphSearchPage+1)*graphSearchSize).map(({node})=>`<button type="button" role="option" data-graph-result="${esc(node.id)}"><strong>${esc(node.title)}</strong><small>${esc(node.typeName||'内容')}${node.date?` · ${esc(node.date)}`:''}</small></button>`).join('')}${pages>1?`<div class="graph-search-pages"><button type="button" data-graph-search-page="prev" ${graphSearchPage===0?'disabled':''}>上一页</button><span>${graphSearchPage+1} / ${pages}</span><button type="button" data-graph-search-page="next" ${graphSearchPage===pages-1?'disabled':''}>下一页</button></div>`:''}`;
  }
  graphSearch.addEventListener('input',()=>{graphSearchPage=0;renderGraphSearch();});
  graphSearch.addEventListener('focus',renderGraphSearch);
  graphSearch.addEventListener('keydown',event=>{if(event.key==='Escape'){graphSearch.value='';renderGraphSearch();graphSearch.blur();}});
  graphResults.addEventListener('click',event=>{const pager=event.target.closest('[data-graph-search-page]');if(pager){graphSearchPage+=pager.dataset.graphSearchPage==='next'?1:-1;renderGraphSearch();return;}
    const button=event.target.closest('[data-graph-result]');if(!button)return;
    if(catalog)graphNavigate({graph_group:null,graph_node:button.dataset.graphResult,graph_page:null});
    else window.networkReferenceUI.openNode(button.dataset.graphResult,{center:true});graphResults.hidden=true;});
  $('#discovery-dialog').addEventListener('click',event=>{
    const dialog=$('#discovery-dialog');
    if(event.target!==dialog)return;
    const bounds=dialog.getBoundingClientRect();
    if(event.clientX<bounds.left||event.clientX>bounds.right||event.clientY<bounds.top||event.clientY>bounds.bottom)dialog.close();
  });
  $('#cancel-discovery-withdraw').addEventListener('click',()=>$('#discovery-withdraw-dialog').close());
  $('#confirm-discovery-withdraw').addEventListener('click',()=>{
    if(!withdrawalItem)return;
    if(withdrawalKind==='candidate'){
      decide(withdrawalItem.id,'rejected',undefined,undefined,undefined,withdrawalOrigin?.closest('.review-sheet,.discovery-card'));
    }else void submitDiscoveryAction(withdrawalItem,'withdraw');
  });
  $('#discovery-withdraw-dialog').addEventListener('close',()=>{
    withdrawalItem=null;withdrawalKind=null;withdrawalOrigin?.focus();withdrawalOrigin=null;
  });
  const helpCategories=categories.filter(([key])=>key!=='all');
  const helpColumns=[
    helpCategories.filter(([key])=>categoryGuide[key].layer==='L1'),
    helpCategories.filter(([key])=>categoryGuide[key].layer!=='L1'),
  ];
  $('#memory-category-help').innerHTML=helpColumns.map(column=>`<dl>${column.map(([key,label])=>{
    const {layer,description}=categoryGuide[key];
    return `<div class="memory-category-help-item"><dt><span>${esc(label)}</span>${categoryLayerTag(layer)}</dt><dd>${esc(description)}</dd></div>`;
  }).join('')}</dl>`).join('');
  const memoryGuide=$('#discovery-help-dialog');
  let memoryGuideOrigin=null;
  function openMemoryGuide(origin){
    if(memoryGuide.open)return;
    memoryGuideOrigin=origin;
    $('#memory-categories-details').open=false;
    memoryGuide.showModal();
    memoryGuide.scrollTop=0;
  }
  for(const id of ['#open-archive-help','#open-discovery-help']){
    $(id).addEventListener('click',event=>openMemoryGuide(event.currentTarget));
  }
  memoryGuide.addEventListener('close',()=>{
    const origin=memoryGuideOrigin;
    memoryGuideOrigin=null;
    if(origin?.isConnected)origin.focus({preventScroll:true});
    else if(state.view==='archive')$('#open-archive-help').focus({preventScroll:true});
  });
  $('#undo-review').addEventListener('click',()=>{const back=state.lastReview;if(!back)return;if(back.peopleBefore)peopleReview.restore(back.peopleBefore);Object.assign(reviews.find(r=>r.id===back.id),{decision:back.decision,proposal:back.proposal,raw:back.raw});state.lastReview=null;$('#workbench-toast').hidden=true;renderReviews();});
  function setImportType(type){
    const conversation=type==='conversation';
    $('#import-form').hidden=conversation;$('#ai-import-pane').hidden=!conversation;
    $('#import-text-pane').hidden=type!=='text';$('#import-file-pane').hidden=type!=='file';
    $('#import-form button[type="submit"]').textContent=type==='file'?'上传到工作台':'保存到档案';
    document.querySelectorAll('[data-import-type]').forEach(button=>{
      const active=button.dataset.importType===type;
      button.setAttribute('aria-selected',String(active));button.tabIndex=active?0:-1;
    });
    $('#import-status').textContent='';
    if(conversation)window.aiConversationImport?.showUpload();
  }
  if(!live)document.querySelector('[data-import-type="conversation"]').hidden=true;
  const batchDialog=$('#batch-extract-dialog');
  let batchPlan=null,batchPlanRequest=0,pendingBatchId=null,globalProgressTimer=null,globalProgressRequest=0,globalWasActive=false,globalProgressError='';
  const batchClient=()=>window.dshArchiveTasks;
  const monthLabel=key=>key==='undated'?'时间待确认':`${Number(key.slice(5))} 月`;
  function selectedBatchSources(){
    const selected=new Set([...batchDialog.querySelectorAll('[data-batch-month]:checked')].map(input=>input.dataset.batchMonth));
    return (batchPlan?.months||[]).filter(month=>selected.has(month.key)).flatMap(month=>month.sources);
  }
  function updateBatchSelection(){
    const count=selectedBatchSources().length;
    $('#batch-extract-status').textContent=count?`本次选择 ${count} 篇原文；最多同时提取 2 篇，其余等待处理。`:'请选择至少一个月份。';
    $('#start-batch-extract').disabled=!count||count>5000;
    if(count>5000)$('#batch-extract-status').textContent='本次超过 5000 篇，请分次选择月份。';
  }
  async function openBatchDialog(){
    if(!live||!batchClient()){
      $('#import-receipt').textContent='批量提取需要在 DSH 实时工作台中使用。';$('#import-receipt').hidden=false;return;
    }
    const request=++batchPlanRequest;
    pendingBatchId=null;batchPlan=null;
    $('#batch-extract-tree').innerHTML='<p class="empty-note">正在统计待提取原文…</p>';
    $('#batch-extract-status').textContent='';$('#start-batch-extract').disabled=true;
    batchDialog.showModal();
    try{
      const plan=await batchClient().batchPlan();
      if(!batchDialog.open||request!==batchPlanRequest)return;
      batchPlan=plan;
      const years=new Map();
      for(const month of batchPlan.months||[]){const year=month.key==='undated'?'时间待确认':month.key.slice(0,4)+' 年';if(!years.has(year))years.set(year,[]);years.get(year).push(month);}
      $('#batch-extract-tree').innerHTML=years.size?[...years].map(([year,months])=>`<details class="batch-extract-year" open><summary>${esc(year)} · ${months.reduce((total,month)=>total+month.count,0)} 篇</summary><div class="batch-extract-months">${months.map(month=>`<label><input type="checkbox" data-batch-month="${esc(month.key)}"><span>${esc(monthLabel(month.key))} · ${month.count} 篇待提取</span></label>`).join('')}</div></details>`).join(''):'<p class="empty-note">当前没有待提取的原文。</p>';
      updateBatchSelection();
    }catch(error){if(batchDialog.open&&request===batchPlanRequest)$('#batch-extract-tree').innerHTML=`<p class="empty-note" role="alert">${esc(error.message||'无法读取待提取原文')}</p>`;}
  }
  const progressTarget=$('#archive-global-progress'),progressDetails=$('#archive-progress-dialog');
  let globalSummary=null,retryingProgress=false,acknowledgingProgress=false,detailsKey='';
  const progressActive=summary=>Boolean(summary?.extracting||summary?.waiting);
  const selectedFailures=summary=>(summary?.documents||[]).filter(item=>item.retryable)
    .map(({task_id,revision})=>({task_id,revision}));

  function renderProgressDetails(){
    if(!progressDetails.open||!globalSummary)return;
    const {notice,documents=[]}=globalSummary,active=progressActive(globalSummary);
    const key=notice+':'+active+':'+documents.map(item=>item.status).join(',');
    if(key===detailsKey)return;
    detailsKey=key;
    const titles=new Map((model.liveEnvelope?.archive?.source_archives||[]).map(source=>[source.id,source.title]));
    sources.forEach(source=>titles.set(source.id,source.title));
    const titlesFor=items=>items.length?`<ul>${items.map(item=>`<li>${esc(titles.get(item.source_id)||'未命名原文')}</li>`).join('')}</ul>`:'<p class="empty-note">无</p>';
    const body=$('#archive-progress-documents');
    body.innerHTML=active?titlesFor(documents):[
      ['已完成','completed'],['失败','failed'],
    ].map(([label,status])=>`<section><h3>${label}</h3>${titlesFor(documents.filter(item=>item.status===status))}</section>`).join('');
  }
  function renderGlobalProgress(summary){
    const {total=0,completed=0,extracting=0,waiting=0,failed=0}=summary||{};
    const active=progressActive(summary);
    const visible=Boolean(total&&(active||!summary.acknowledged));
    progressTarget.hidden=!visible&&!globalProgressError;
    $('#archive-progress-summary').hidden=!visible;
    if(visible){
      $('#archive-progress-heading').textContent=`本库提取进度 · 当前共 ${total} 篇`;
      const bar=$('#archive-progress-bar');
      bar.value=Math.round(completed/total*100);
      bar.setAttribute('aria-label',`已完成 ${completed} 篇，共 ${total} 篇`);
      $('#archive-progress-counts').innerHTML=[['已完成',completed],['提取中',extracting],
        ['等待提取',waiting],['失败',failed]].map(([label,count])=>`<span>${label} ${count}</span>`).join('');
      const errors=new Map();
      for(const item of summary.failures||[])errors.set(item.message,(errors.get(item.message)||0)+1);
      $('#archive-progress-failures').innerHTML=[...errors].map(([message,count])=>`<p>${count} 篇：${esc(message)}</p>`).join('')
        +(summary.more_failures?`<p>另有 ${summary.more_failures} 篇失败，可在详情查看标题。</p>`:'');
      const retry=$('#retry-archive-progress');
      retry.hidden=!selectedFailures(summary).length;
      retry.disabled=retryingProgress||acknowledgingProgress;
      const acknowledge=$('#acknowledge-archive-progress');
      acknowledge.hidden=active||retryingProgress;acknowledge.disabled=acknowledgingProgress;
      renderProgressDetails();
    }
    const error=$('#archive-progress-error');
    error.textContent=globalProgressError;error.hidden=!globalProgressError;
  }
  async function refreshGlobalProgress({preserveError=false}={}){
    if(!live||!batchClient())return;
    const request=++globalProgressRequest;
    clearTimeout(globalProgressTimer);
    try{
      const summary=await batchClient().overview();
      if(request!==globalProgressRequest)return;
      if(!preserveError&&!retryingProgress)globalProgressError='';
      const active=progressActive(summary),finished=globalWasActive&&!active;
      globalSummary=summary;globalWasActive=active;
      renderGlobalProgress(summary);
      if(finished)void reloadPreservingView({refreshConversations:false}).catch(console.error);
      if(active&&state.view==='archive')globalProgressTimer=setTimeout(refreshGlobalProgress,1500);
    }catch(error){
      if(request!==globalProgressRequest)return;
      globalProgressError=error.message||'无法读取提取进度';
      renderGlobalProgress(globalSummary);
      if(state.view==='archive')globalProgressTimer=setTimeout(refreshGlobalProgress,3000);
    }
  }
  $('#open-extract').addEventListener('click',()=>void openBatchDialog());
  batchDialog.addEventListener('close',()=>{batchPlanRequest++;$('#open-extract').focus();});
  $('#batch-extract-tree').addEventListener('change',()=>{pendingBatchId=null;updateBatchSelection();});
  $('#start-batch-extract').addEventListener('click',async()=>{
    const sources=selectedBatchSources();if(!sources.length||sources.length>5000)return;
    if(!pendingBatchId)pendingBatchId=crypto.randomUUID();
    const request=batchPlanRequest,batchId=pendingBatchId;
    const button=$('#start-batch-extract');button.disabled=true;$('#batch-extract-status').textContent='正在加入提取队列…';
    try{
      await batchClient().startBatch(batchId,sources);
      if(request===batchPlanRequest&&batchDialog.open)batchDialog.close();
      globalProgressError='';globalWasActive=true;void refreshGlobalProgress();
    }
    catch(error){if(request===batchPlanRequest&&batchDialog.open){$('#batch-extract-status').textContent=error.message||'加入队列失败，请重试';button.disabled=false;}}
  });
  $('#show-archive-progress').addEventListener('click',()=>{
    detailsKey='';progressDetails.showModal();renderProgressDetails();
  });
  $('#acknowledge-archive-progress').addEventListener('click',async()=>{
    if(!globalSummary||progressActive(globalSummary)||acknowledgingProgress)return;
    acknowledgingProgress=true;globalProgressError='';renderGlobalProgress(globalSummary);
    try{
      const result=await batchClient().acknowledgeProgress(globalSummary.notice);
      if(globalSummary.notice===result.notice)globalSummary={...globalSummary,acknowledged:true};
      $('#open-extract').focus();
    }catch(error){
      globalProgressError=error.message||'无法收起进度提示';
      await refreshGlobalProgress({preserveError:true});
    }finally{acknowledgingProgress=false;renderGlobalProgress(globalSummary);}
  });
  $('#retry-archive-progress').addEventListener('click',async()=>{
    const failures=selectedFailures(globalSummary);
    if(retryingProgress||acknowledgingProgress||!failures.length)return;
    retryingProgress=true;globalProgressError='';renderGlobalProgress(globalSummary);
    try{
      const {requeued}=await batchClient().retryProgress(failures);
      if(requeued)globalWasActive=true;
    }catch(error){globalProgressError=error.message||'重新提取失败';}
    finally{retryingProgress=false;await refreshGlobalProgress({preserveError:true});}
  });
  window.addEventListener('workbench:memory-changed',()=>{
    if(state.view!=='archive')return;
    void refreshGlobalProgress();
    void reloadPreservingView({refreshConversations:false}).catch(console.error);
  });
  window.addEventListener('workbench:view',event=>{if(event.detail?.view==='archive')void refreshGlobalProgress();else clearTimeout(globalProgressTimer);});
  if(state.view==='archive')void refreshGlobalProgress();
  $('#open-import').addEventListener('click',()=>{setImportType('text');$('#import-dialog').showModal();$('#import-text').focus();});
  $('#import-dialog').addEventListener('close',()=>$('#open-import').focus());
  const importTabs=document.querySelector('.import-type-tabs');
  importTabs.addEventListener('click',event=>{const button=event.target.closest('[data-import-type]');if(button)setImportType(button.dataset.importType);});
  importTabs.addEventListener('keydown',event=>{
    if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;
    const tabs=[...importTabs.querySelectorAll('[data-import-type]')].filter(tab=>!tab.hidden);
    const index=tabs.indexOf(document.activeElement);
    if(index<0)return;
    const next=event.key==='Home'?0:event.key==='End'?tabs.length-1:(index+(event.key==='ArrowRight'?1:-1)+tabs.length)%tabs.length;
    event.preventDefault();setImportType(tabs[next].dataset.importType);tabs[next].focus();
  });
  const importFileInput=$('#import-source-file');
  const importFileSelection=$('#import-file-selection');
  let pendingImportFiles=[],importingSource=false,copyStatusTimer;
  window.workbenchFileSelectionLabel=files=>{
    if(!files.length)return '未选择任何文件';
    return files.length===1?files[0].name:files[0].name+' 等 '+files.length+' 个文件';
  };
  function setPendingImportFiles(files){
    pendingImportFiles=files;
    importFileSelection.textContent=files.length?window.workbenchFileSelectionLabel(files):'未选择';
    importFileSelection.title=files.map(file=>file.name).join('\n');
  }
  importFileInput.addEventListener('change',()=>{
    setPendingImportFiles([...importFileInput.files]);
    $('#import-status').textContent='';
  });
  const importPrompt=[
    '请把我接下来提供的原文整理成可导入 PsyMemory 的档案。按原文顺序整理，每个自然独立的日期条目、事件或主题一份。保留有意义的上下文，连续叙述不要按段落硬拆。',
    '默认输出 Markdown。Markdown 和 TXT 都用「## 日期 - 标题」分篇；日期不明时用「## 档案标题」。篇内小标题可以用三级标题。请直接输出文件内容。',
    '日记开头明确写出的署期写在标题开头，例如「## 2024-06-15 - 河边散步」。日记回顾往事时，往事日期留在原来的语境。如果没有署期，可以使用原文明示的事件时间。只知道到年或月时保留原精度，日期不明时不补写。',
    '保留原文的用词、人称、引语和不确定性。不要把推测改写成事实，也不要补造人物关系、日期、细节或心理判断。若原文包含 AI 对话，清楚区分用户和助手，不把助手观点改写成用户的经历。',
    '如果我明确要求 JSON，则只输出有效 JSON，例如 {"events":[{"title":"档案标题","content":"原文内容","date":"2026-11-29"}]}。每份档案是 events 的一项，标题和正文必填，未知日期省略 date。',
    '无分篇标记的 Markdown 或 TXT 会按 10,000 字为单位切分。尽量沿用原文已有的分组，保留段落、引语和不确定措辞。',
    '原样导入带说话人的完整对话时，保留 User: 和 Assistant: 标记，并使用 PsyMemory 的「AI 对话」入口。',
    '以下是我的原文：',
  ].join('\n\n');
  const textImportTemplate='## 2024-06-15 - 河边散步\n\n下午沿河走了一会儿。\n\n## 2024-06 - 整理书桌\n\n这个月把旧笔记收进了盒子。\n';
  const jsonImportTemplate=JSON.stringify({events:[{title:'河边散步',date:'2024-06-15',content:'下午沿河走了一会儿。'}]},null,2)+'\n';
  $('#import-file-pane').addEventListener('click',event=>{
    const format=event.target.closest('[data-import-template]')?.dataset.importTemplate;
    if(!format)return;
    const template=format==='json'?jsonImportTemplate:textImportTemplate;
    const url=URL.createObjectURL(new Blob([template],{type:format==='json'?'application/json':'text/plain;charset=utf-8'}));
    const link=document.createElement('a');
    link.href=url;link.download='PsyMemory-导入模板.'+format;
    $('#import-dialog').append(link);link.click();link.remove();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  });
  async function copyImportPrompt(){
    await copy.writeClipboard(importPrompt,$('#import-dialog'));
  }
  $('#copy-import-prompt').addEventListener('click',async()=>{
    const status=$('#import-copy-status');
    clearTimeout(copyStatusTimer);
    try{await copyImportPrompt();status.textContent='✅复制成功';}
    catch{status.textContent='复制失败，请重试';}
    status.hidden=false;
    copyStatusTimer=setTimeout(()=>{status.hidden=true;},3500);
  });
  async function readImportFile(file){
    const format=file.name.split('.').pop()?.toLowerCase();
    if(!['md','json','txt'].includes(format))throw Error('请选择 Markdown、JSON 或 TXT 文件。');
    const content=(await file.text()).replace(/^\uFEFF/,'');
    if(!content.trim())throw Error('文件内容为空。');
    if(content.length>10_000_000)throw Error('单份原文超过 1000 万字，请拆分后导入。');
    if(format==='json'){
      let parsed;
      try{parsed=JSON.parse(content);}catch{throw Error('JSON 格式有误，请检查括号和引号后重试。');}
      const isConversation=item=>item?.conversations||item?.chat_messages||item?.mapping;
      if(isConversation(parsed)||(Array.isArray(parsed)&&parsed.some(isConversation))){
        throw Error('这是 AI 对话导出文件，请切换到「AI 对话」。');
      }
    }
    return {filename:file.name,format,content,uploadedFile:true};
  }
  async function saveArchiveImport({filename,format,content,uploadedFile=false}){
    const response=await fetch('/api/import',{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({user_id:live.userId,store_id:live.storeId,filename,format,content,sensitivity:'normal',uploaded_file:uploadedFile}),
    });
    const result=await response.json().catch(()=>({}));
    if(!response.ok)throw Error(result.message||result.error||'导入失败，请重试');
    return result;
  }
  async function queueImportedArchives(ids){
    const client=batchClient();
    const plan=await client.batchPlan();
    const sources=(plan.months||[]).flatMap(month=>month.sources).filter(source=>ids.has(source.id));
    for(let offset=0;offset<sources.length;offset+=5000){
      await client.startBatch(crypto.randomUUID(),sources.slice(offset,offset+5000),{retryPrevious:false});
    }
  }
  function openImportedArchive(id){
    const url=new URL(location.href);
    url.searchParams.set('view','archive');
    if(id)url.searchParams.set('source',id);
    location.assign(url);
  }
  function saveDemoImports(documents){
    const added=documents.map(({filename,content})=>{
      const id='draft-'+crypto.randomUUID();
      const title=filename||'新记录';
      return {id,title,...draftDate(title,content),text:content,raw_ref:'demo-import/'+id,verification_status:'unreviewed',extraction_status:'unextracted'};
    });
    sources.push(...added);
    if(!persistSources()){
      sources.splice(-added.length);
      throw Error('本机保存失败，请保留原文后重试。');
    }
    state.archiveQuery='';state.sourceId=added[0].id;state.sourceRequest=(state.sourceRequest||0)+1;state.returnTo=null;
    $('#import-receipt').textContent='已保存 '+added.length+' 份原文，可在档案中阅读并提取。';
    $('#import-receipt').hidden=false;
    renderArchive();
  }
  async function importSelectedFiles(files,status){
    const ids=new Set(),errors=[],failedFiles=[],demoDocuments=[];
    let duplicates=0;
    for(const file of files){
      status.textContent='正在导入 '+file.name+'…';
      try{
        const document=await readImportFile(file);
        if(!live){demoDocuments.push(document);continue;}
        const result=await saveArchiveImport(document);
        if(!result.imported_count)duplicates++;
        for(const id of result.source_ids||result.events?.map(event=>event.id)||[])ids.add(id);
      }catch(error){
        failedFiles.push(file);
        errors.push(file.name+'：'+error.message);
      }
    }
    if(demoDocuments.length)saveDemoImports(demoDocuments);
    const importedCount=live?ids.size:demoDocuments.length;
    if(live&&ids.size){
      status.textContent='正在提交提取任务…';
      try{await queueImportedArchives(ids);}
      catch(error){errors.push('自动提取提交失败，可以从档案中重新提取。'+(error.message?' '+error.message:''));}
    }
    if(errors.length||!importedCount){
      if(failedFiles.length!==files.length)importFileInput.value='';
      setPendingImportFiles(failedFiles);
      status.textContent=[
        importedCount?'已保存 '+importedCount+' 份档案。':'',
        duplicates?duplicates+' 个文件的原文已在档案中。':'',
        ...errors,
      ].filter(Boolean).join('\n');
      if(live&&ids.size){
        await reloadPreservingView({refreshConversations:false}).catch(console.error);
        void refreshGlobalProgress();
      }
      return false;
    }
    if(live){openImportedArchive(ids.values().next().value);return true;}
    importFileInput.value='';setPendingImportFiles([]);$('#import-dialog').close();
    return false;
  }
  $('#import-form').addEventListener('submit',async e=>{
    e.preventDefault();if(importingSource)return;
    importingSource=true;
    const status=$('#import-status'),button=$('#import-form button[type="submit"]');
    const mode=importTabs.querySelector('[aria-selected="true"]')?.dataset.importType;
    button.disabled=true;importFileInput.disabled=true;status.textContent='正在读取原文…';
    let leaving=false;
    try{
      if(mode==='file'){
        if(!pendingImportFiles.length)throw Error('请选择 Markdown、JSON 或 TXT 文件。');
        leaving=await importSelectedFiles(pendingImportFiles,status);
        return;
      }
      const content=$('#import-text').value.trim();
      if(!content)throw Error('请先输入原文。');
      if(content.length>10_000_000)throw Error('单份原文超过 1000 万字，请拆分后导入。');
      if(live){
        status.textContent='正在导入…';
        const firstLine=content.split(/\r?\n/).map(line=>line.trim()).find(Boolean);
        const title=firstLine.replace(/[<>:"/\\|?*\x00-\x1f]/g,' ').trim().slice(0,48)||'手写原文';
        const result=await saveArchiveImport({filename:title+'.txt',format:'txt',content});
        if(!result.imported_count){status.textContent=result.message||'这些原文已在档案中，无需重复导入。';return;}
        openImportedArchive(result.source_ids?.[0]||result.events?.[0]?.id);leaving=true;
      }else{
        saveDemoImports([{filename:'新记录',content}]);
        $('#import-dialog').close();$('#import-text').value='';
      }
    }catch(error){status.textContent=error.message||'导入失败，请重试';}
    finally{if(!leaving){importingSource=false;button.disabled=false;importFileInput.disabled=false;}}
  });
  window.addEventListener('workbench:source',e=>openSource(e.detail.eventId,true));
  for(let i=0;i<95;i++){const star=document.createElement('i');const fraction=n=>{const v=Math.sin(n*19.17+3.1)*43758.5453;return v-Math.floor(v);};star.style.cssText=`left:${fraction(i)*100}%;top:${fraction(i+117)*100}%;--alpha:${.1+fraction(i+29)*.32};--period:${6+fraction(i+77)*8}s;--delay:-${fraction(i+41)*9}s`;$('#ambient-stars').append(star);}
  if(resume)$('#discovery-search').value=resume.search||'';
  renderArchive();renderReviews();setView(state.view);if(query.get('source'))openSource(query.get('source'));
  if(resume)requestAnimationFrame(()=>{$('#panel-discovery').scrollTop=resume.scrollTop||0;});
})();
