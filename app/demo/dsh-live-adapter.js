/* Pure projection from the local DSH read envelope into the existing black workbench. */
(() => {
  'use strict';
  const arr=value=>value==null?[]:Array.isArray(value)?value:[value];
  const text=value=>typeof value==='string'?value:value==null?'':JSON.stringify(value);
  const present=value=>value!=null&&value!==''&&(!Array.isArray(value)||value.length>0);
  const colors={event:'#f4f3ee',person:'#99ccee',basic_fact:'#a8d1c5',resource:'#9acbb2',answer:'#e4ca94',pattern:'#bcb4e8',profile:'#d6a7c7',who:'#99ccee',fact:'#bbbfc7',emotion:'#d5a99d',body:'#a2c6c3',thought:'#b8b4d8',behavior:'#b5c398',meaning:'#e4ca94',insight:'#daa9ce',chain:'#a3bed8',schema:'#bcb4e8',schema_group:'#a699d4'};
  const names={event:'事件',person:'人物',basic_fact:'基础信息',resource:'资源',answer:'人生价值阐述',pattern:'长期模式',profile:'用户动态画像',who:'人物',fact:'事实',emotion:'情绪',body:'身体感受',thought:'想法',behavior:'行为',meaning:'意义',insight:'事件洞察',chain:'单次反应链',schema:'图式线索',schema_group:'图式'};
  const confirmed=value=>['confirmed','user_confirmed','user_corrected','accepted','revised','promoted','current'].includes(String(value||'').toLowerCase());
  const chainFields=['trigger','thought','emotion','behavior','outcome'];
  const schemaLabel=(field,value)=>window.workbenchCopy?.value(field,value,value)||value||'';
  const dateOf=item=>String(item?.occurred_at||item?.occurred_at_raw||'时间待确认').slice(0,10).replaceAll('-','.');
  const nodeKind=item=>{
    const value=String(item?.type||item?.memory_type||item?.layer||'').toLowerCase();
    if(value==='basic_fact')return 'basic_fact';
    if(value==='pattern_belief'||value==='pattern')return 'pattern';
    if(value==='user_dynamics_profile'||value==='profile')return 'profile';
    if(value==='dialogue_insight'||value.startsWith('insight_')){
      const payloadKind=String(item?.payload?.payload_kind||item?.payload_kind||'').toLowerCase();
      return {resource:'resource',pattern_belief:'pattern',schema_mode_signal:'schema'}[payloadKind]||'insight';
    }
    return ['event','person','resource','answer'].includes(value)?value:'fact';
  };
  const sourceText=item=>text(item?.text||item?.content||item?.summary||item?.fact?.what||item?.summary_preview||'');
  function assertEnvelope(envelope){
    if(!envelope||envelope.schema!=='psy-memory-dsh-live/v1'||envelope.dataset!=='live')throw Error('实时工作台数据格式不受支持');
    if(!envelope.user_id||!envelope.store_id||!envelope.dashboard||!envelope.graph||!envelope.review_queues?.event||!envelope.archive)throw Error('实时工作台数据不完整');
  }
  function buildSources(envelope,entries){
    const chats=arr(envelope.conversation_archives),hidden=new Set(chats.flatMap(c=>c.projection_source_ids||[]));
    const originals=entries.filter(item=>!hidden.has(item.id)).map((item,index)=>({
      id:String(item.id||`source-${index+1}`),
      title:item.title||item.summary_preview||`原文 ${index+1}`,
      text:sourceText(item),
      raw_ref:item.raw_ref||'',
      verification_status:item.verification_status||item.review_status||'unreviewed',
      extraction_status:item.extraction_status||'unavailable',
      eventId:null,
      raw:item
    }));
    return originals.concat(chats.map(c=>({id:c.id,title:c.title||'AI 对话',text:`${c.provider} · ${c.message_count} 条消息`,raw_ref:`ai-conversation:${c.id}`,conversation:true,verification_status:'unreviewed',extraction_status:'unavailable',raw:c})));
  }
  function buildModel(envelope,sources,entries){
    const graphNodes=arr(envelope.graph.nodes).filter(item=>String(item.layer||'')!=='source_archive');
    const dashboardEvents=new Map(arr(envelope.dashboard.events).map(item=>[String(item.id),item]));
    const nodes=[],edges=[],events=[],memories=[],byId=new Map(),schemaGroups=new Map(),edgeIds=new Set();
    const establishedPeople=new Set(arr(envelope.confirmed_people).map(person=>String(person.id)));
    const needsSourceReview=new Set(arr(envelope.reviewable_model_memories)
      .filter(item=>item.state==='source_changed').map(item=>String(item.id)));
    const add=node=>{if(!node?.id||byId.has(node.id))return null;nodes.push(node);byId.set(node.id,node);return node;};
    const addEdge=(a,b,kind='relation',pending=false,id=`${a}|${b}`,reviewStatus='current',statusLabel='')=>{
      if(a===b||!byId.has(a)||!byId.has(b)||edgeIds.has(id))return;
      const edge={id,a,b,kind,pending,reviewStatus,statusLabel};
      edgeIds.add(id);edges.push(edge);return edge;
    };
    const eventItems=graphNodes.filter(item=>nodeKind(item)==='event'&&String(item.layer||'event')==='event');
    eventItems.forEach((item,index)=>{
      const raw={...(item.payload||{}),...(dashboardEvents.get(String(item.id))||{})};
      const angle=index*2.39996323,r=95+Math.sqrt(index)*72;
      const event={id:String(item.id),title:item.label||raw.title||`事件 ${index+1}`,date:dateOf(raw),source:'本地记忆库',text:arr(raw.event_evidence_texts).join('\n\n')||raw.summary||raw.fact?.what||item.detail||'',summary:raw.summary||item.detail||'',sourceId:raw.source_archive_id||null,
        x:600+Math.cos(angle)*r,y:330+Math.sin(angle)*r*.64,level:'event',kind:'event',status:confirmed(item.review_state||raw.verification_status)?'confirmed':'pending',children:[],memoryIds:[],relatedIds:[],reviewRelatedIds:[],confirmedMemoryIds:[],who:[],facts:[],feelings:[],related:[],raw};
      events.push(event);add(event);
      const field=(kind,title,value,extra={})=>{
        if(!present(value))return null;
        const child={id:`${event.id}-${kind}-${event.children.length}`,parentId:event.id,level:'element',kind,title,value:text(value),status:event.status,radius:kind==='who'?3:2.5,raw:typeof value==='object'?value:null,...extra};
        event.children.push(child.id);add(child);addEdge(event.id,child.id,'element',false);return child;
      };
      arr(raw.fact?.who).forEach(name=>{if(!name)return;event.who.push([text(name),null,'pending']);field('who',text(name),text(name),{status:'pending'});});
      [['what','发生了什么'],['context','情境'],['trigger','触发'],['result','结果']].forEach(([key,label])=>{const value=raw.fact?.[key];if(present(value)){event.facts.push(text(value));field('fact',label,value);}});
      arr(raw.emotion_basic).forEach(value=>{event.feelings.push(text(value));field('emotion','情绪',value);});
      arr(raw.emotion_actual).forEach(value=>{event.feelings.push(text(value));field('emotion','实际感受',value);});
      field('body','身体感受',raw.body_sense);field('thought','想法',raw.thoughts);field('behavior','行为',raw.behavior);
      field('meaning','意义',raw.meaning,{status:raw.meaning_review_status==='confirmed'?'confirmed':'pending'});
      arr(raw.emotion_chains).forEach(chain=>{
        const key=JSON.stringify(chainFields.map(field=>chain?.[field]??null));
        const status=raw.emotion_chain_reviews?.[key]==='confirmed'?'confirmed':'pending';
        field('chain','单次反应链',chain,{raw:chain,status});
      });
      arr(raw.schema_signals).forEach((signal,index)=>{
        if(signal?.review_status==='withdrawn')return;
        const key=String(signal?.schema||'').trim();if(!key)return;
        const label=window.workbenchCopy?.value('schema_signals[].schema',key,key)||key;
        const evidence=signal?.evidence_text||signal?.evidence?.text||signal?.evidence?.quote||label;
        const clue=field('schema',label,evidence,{raw:signal,schemaKey:key,schemaIndex:index,
          status:signal?.review_status==='confirmed'?'confirmed':'pending'});
        if(!clue)return;
        if(!schemaGroups.has(key))schemaGroups.set(key,{key,label,events:new Set(),clues:[],confidences:[]});
        const group=schemaGroups.get(key);group.events.add(event.id);group.clues.push(clue.id);
        if(Number.isFinite(Number(signal.confidence)))group.confidences.push(Number(signal.confidence));
      });
    });
    for(const [index,group] of [...schemaGroups.values()].entries()){
      const schema={id:`schema:${group.key}`,kind:'schema_group',level:'schema',title:group.label,
        description:'来自事件中的图式线索',status:'reference',events:[...group.events],clues:group.clues,
        confidence:group.confidences.length?group.confidences.reduce((sum,value)=>sum+value,0)/group.confidences.length:null,
        tags:[group.label],raw:{schema_id:group.key,reference_group:true},radius:12,
        x:600+Math.cos(index*2.1)*185,y:330+Math.sin(index*2.1)*135};
      add(schema);
      group.clues.forEach(id=>addEdge(schema.id,id,'schema_signal',true));
    }
    graphNodes.filter(item=>nodeKind(item)!=='event').forEach((item,index)=>{
      const kind=nodeKind(item),raw=item.payload||item;
      if(kind==='schema')return;
      const eventIds=[...new Set([...arr(raw.source_event_ids),...arr(raw.evidence_event_ids)].map(String))].filter(id=>byId.get(id)?.level==='event');
      if(kind==='basic_fact'){
        const basicTitle=raw.field&&raw.value?`${raw.field}：${raw.value}`:null;
        const memory={id:String(item.id),kind,level:'l1',title:item.label&&item.label!=='basic_fact'?item.label:basicTitle?basicTitle.slice(0,60):'基础信息',
          description:item.detail||raw.value||'',status:confirmed(item.review_state||raw.verification_status)?'confirmed':'pending',
          events:eventIds,tags:[],raw,radius:9,x:600+Math.cos(index*2.1)*185,y:330+Math.sin(index*2.1)*135};
        memories.push(memory);add(memory);return;
      }
      const memoryLayer=String(item.memory_layer||raw.memory_layer||raw.metadata?.memory_layer||'').toUpperCase();
      if(memoryLayer==='L1'||kind==='insight'&&!memoryLayer){
        const parent=byId.get(eventIds[0]);
        const status=confirmed(item.review_state||raw.verification_status)?'confirmed':'pending';
        const node={id:String(item.id),kind,level:'element',parentId:parent?.id||null,
          title:kind==='insight'?'事件洞察':names[kind]||'提取内容',
          value:(status==='pending'?raw.metadata?.proposal:raw.metadata?.corrected_content)||raw.content||raw.metadata?.proposal||raw.answer_contents||item.detail||'',
          basis:raw.metadata?.why_it_might_fit||'',raw,status,
          radius:3,x:parent?.x||600+Math.cos(index*2.1)*185,
          y:parent?.y||330+Math.sin(index*2.1)*135};
        add(node);if(parent){parent.children.push(node.id);addEdge(parent.id,node.id,'insight',node.status!=='confirmed');}
        return;
      }
      const level=memoryLayer==='L3'?'l3':'l2';
      const identityConfirmed=kind==='person'&&(establishedPeople.has(String(item.id))||(
        !Array.isArray(envelope.confirmed_people)&&confirmed(raw.verification_status||item.review_state)
        &&(!raw.status||raw.status==='active')));
      const title=item.label||raw.canonical_name||raw.pattern_name||raw.name||raw.answer_contents||names[kind];
      const memory={id:String(item.id),kind,level,title,description:item.detail||'',identityConfirmed,
        status:identityConfirmed||confirmed(item.review_state||raw.verification_status)?'confirmed':'pending',
        evidenceReviewStatus:item.evidence_review_status||raw.evidence_review_status||'current',
        events:kind==='person'?[]:eventIds,tags:arr(raw.tags||raw.pattern_tags),raw,radius:15,
        x:600+Math.cos(index*2.1)*185,y:330+Math.sin(index*2.1)*135};
      memories.push(memory);add(memory);
    });
    const recordPairs=new Set(),participantEdges=new Map();
    const linkMemory=(event,memory)=>{
      if(!event.memoryIds.includes(memory.id))event.memoryIds.push(memory.id);
      if(!memory.events.includes(event.id))memory.events.push(event.id);
    };
    const usableEvidence=(memory,event)=>{
      if(needsSourceReview.has(event.id)||needsSourceReview.has(memory.id))return false;
      if(memory.kind==='person'&&!memory.identityConfirmed)return false;
      if(memory.evidenceReviewStatus!=='needs_review')return true;
      const changed=arr(memory.raw?.evidence_review_event_ids);
      return changed.length>0&&!changed.includes(event.id);
    };
    arr(envelope.graph.edges).forEach((item,index)=>{
      const a=String(item.source_id||item.a||''),b=String(item.target_id||item.b||'');
      const kind=item.edge_type||item.kind||'relation';
      const left=byId.get(a),right=byId.get(b);
      const event=left?.level==='event'?left:right?.level==='event'?right:null;
      const memory=['l2','l3'].includes(left?.level)?left:['l2','l3'].includes(right?.level)?right:null;
      if(event&&memory?.kind==='person'&&!memory.identityConfirmed)return;
      const needsReview=item.evidence_review_status==='needs_review'||item.effective_state==='needs_review'
        ||Boolean(event&&memory&&!usableEvidence(memory,event));
      const relationConfirmed=confirmed(item.review_state||item.status)&&item.effective_state!=='stale'&&!needsReview;
      const edge=addEdge(a,b,kind,!relationConfirmed,String(item.id||`${a}|${b}|${index}`),
        needsReview?'needs_review':item.effective_state||'current',needsReview?'证据待核对':item.status_label||'');
      if(edge&&event&&memory){
        recordPairs.add(`${memory.id}|${event.id}`);
        if(kind==='participant'&&memory.kind==='person'){
          participantEdges.set(`${memory.id}|${event.id}`,edge);
        }
        edge.evidence=relationConfirmed&&memory.level==='l2';
        if(relationConfirmed){
          linkMemory(event,memory);
          if(memory.status==='confirmed'&&!event.confirmedMemoryIds.includes(memory.id))event.confirmedMemoryIds.push(memory.id);
        }else if(memory.kind!=='person'&&!event.memoryIds.includes(memory.id))event.memoryIds.push(memory.id);
      }
      if(relationConfirmed&&left?.level==='event'&&right?.level==='event'){left.relatedIds.push(right.id);right.relatedIds.push(left.id);}
      if(needsReview&&left?.level==='event'&&right?.level==='event'){
        if(!left.reviewRelatedIds.includes(right.id))left.reviewRelatedIds.push(right.id);
        if(!right.reviewRelatedIds.includes(left.id))right.reviewRelatedIds.push(left.id);
      }
    });
    // Identity can be confirmed while the containing event is still pending.
    for(const mention of arr(envelope.person_mentions)){
      if(mention.withdraw_only||mention.linked_event_changed||
        !['confirmed_link','confirmed_new'].includes(mention.resolution_status))continue;
      const event=byId.get(String(mention.event_id)),person=byId.get(String(mention.resolved_person_id));
      if(event?.level!=='event'||person?.kind!=='person'||person?.level!=='l2'||
        !usableEvidence(person,event)||person.events.includes(event.id))continue;
      const pair=`${person.id}|${event.id}`;
      let edge=participantEdges.get(pair);
      if(edge&&edge.reviewStatus!=='current')continue;
      edge ||= addEdge(event.id,person.id,'participant',false,`confirmed-mention:${pair}`);
      if(!edge)continue;
      edge.pending=false;
      edge.evidence=true;
      linkMemory(event,person);
      if(!event.confirmedMemoryIds.includes(person.id))event.confirmedMemoryIds.push(person.id);
    }
    for(const memory of memories){
      if(memory.level!=='l2'||memory.kind==='person')continue;
      for(const id of memory.events){
        const event=byId.get(id);
        if(recordPairs.has(`${memory.id}|${id}`))continue;
        const current=usableEvidence(memory,event);
        const edge=addEdge(memory.id,id,'memory',!current,`evidence:${memory.id}|${id}`,
          current?'current':'needs_review',current?'':'证据待核对');
        if(edge)edge.evidence=current;
        linkMemory(event,memory);
      }
    }

    for(const mode of arr(envelope.schema_modes)){
      if(!mode.featured)continue;
      const eventIds=arr(mode.event_ids).filter(id=>byId.get(id)?.level==='event'&&!needsSourceReview.has(id));
      const memory=add({id:mode.id,title:mode.title,level:'l2',kind:'schema',schemaMode:mode.mode,
        status:mode.confirmed?'confirmed':'pending',description:mode.description,confidence:mode.confidence,
        events:eventIds,tags:[],raw:{},x:600,y:330,radius:15});
      if(!memory)continue;
      for(const eventId of eventIds){
        linkMemory(byId.get(eventId),memory);
        const edge=addEdge(mode.id,eventId,'memory',false,`evidence:${mode.id}|${eventId}`);
        if(edge)edge.evidence=true;
      }
    }
    const previousInsights=arr(envelope.archive?.rejected_reviews);
    const sourcedInsights=new Map(events.map(event=>[event.id,new Set(event.children
      .map(id=>byId.get(id)).filter(node=>node?.kind==='insight')
      .flatMap(node=>[node.value,node.raw?.content,node.raw?.metadata?.proposal]).filter(Boolean))]));
    for(const insight of previousInsights){
      for(const id of arr(insight.source_event_ids)){
        if(insight.content)sourcedInsights.get(String(id))?.add(insight.content);
      }
    }
    for(const event of events){
      for(const [index,insight] of arr(event.raw.pending_insights).entries()){
        const value=insight?.proposal;
        const seen=sourcedInsights.get(event.id);
        if(!present(value)||seen.has(value)||['rejected','withdrawn','retired'].includes(insight.review_status||insight.status))continue;
        const node=add({id:`${event.id}-pending-insight-${index}`,level:'element',kind:'insight',parentId:event.id,
          title:'事件洞察',value,basis:insight.why_it_might_fit||'',raw:insight,
          status:confirmed(insight.review_status)?'confirmed':'pending',radius:3});
        if(!node)continue;
        seen.add(value);event.children.push(node.id);
        addEdge(event.id,node.id,'insight',node.status==='pending');
      }
    }
    memories.forEach((memory,index)=>{
      const parents=memory.events.map(id=>byId.get(id)).filter(Boolean);
      if(parents.length){memory.x=parents.reduce((sum,item)=>sum+item.x,0)/parents.length+Math.cos(index*2.4)*75;memory.y=parents.reduce((sum,item)=>sum+item.y,0)/parents.length+Math.sin(index*2.4)*65;}
    });
    events.forEach((event,eventIndex)=>{
      event.connectionScore=event.relatedIds.length+event.confirmedMemoryIds.length*2;event.radius=5+Math.min(6,Math.sqrt(event.connectionScore)*1.5);
      event.children.map(id=>byId.get(id)).filter(Boolean).forEach((child,index)=>{const angle=index/Math.max(1,event.children.length)*Math.PI*2+eventIndex;const distance=38+(index%3)*16;child.x=event.x+Math.cos(angle)*distance;child.y=event.y+Math.sin(angle)*distance*.8;});
    });
    nodes.forEach(node=>{node.color=colors[node.kind]||colors.fact;node.typeName=node.kind==='schema'&&node.level==='l2'?'图式':names[node.kind]||'记忆';});
    const contextFor=node=>!node?null:new Set(node.level==='event'?[node.id,...node.children,...node.memoryIds,...node.relatedIds,...node.reviewRelatedIds]:node.level==='schema'?[node.id,...node.events,...node.clues]:['l1','l2','l3'].includes(node.level)?[node.id,...node.events]:[node.id,node.parentId]);
    const chatForProjection=new Map();
    arr(envelope.conversation_archives).forEach(c=>arr(c.projection_source_ids).forEach(id=>{if(!chatForProjection.has(id))chatForProjection.set(id,c.id);}));
    const sourceById=new Map(sources.map(source=>[source.id,source]));
    const eventSources=new Map(),peopleBySource=new Map(),eventsByOriginal=new Map();
    function registerSource(eventId,sourceId){
      const id=chatForProjection.get(sourceId)||sourceId;
      if(!sourceById.has(id))return;
      if(!eventsByOriginal.has(sourceId))eventsByOriginal.set(sourceId,new Set());
      eventsByOriginal.get(sourceId).add(eventId);
      if(!eventSources.has(eventId))eventSources.set(eventId,new Set());
      eventSources.get(eventId).add(id);
    }
    for(const event of events)registerSource(event.id,event.sourceId);
    for(const edge of arr(envelope.graph.edges)){
      if((edge.edge_type||edge.kind)!=='derived_from'||['rejected','retired','stale'].includes(edge.effective_state||edge.status))continue;
      registerSource(edge.source_id||edge.source,edge.target_id||edge.target);
    }
    for(const event of events){
      const ids=eventSources.get(event.id);
      if(!ids)continue;
      event.sourceId=ids.values().next().value;
      for(const id of ids)sourceById.get(id).eventId??=event.id;
    }
    const personNames=new Map(arr(envelope.confirmed_people).map(person=>[person.id,person.canonical_name]));
    for(const person of memories){
      if(person.identityConfirmed&&!personNames.has(person.id))personNames.set(person.id,person.title);
    }
    function addArchivePerson(eventId,personId){
      const name=personNames.get(personId);
      if(!name||needsSourceReview.has(eventId))return;
      for(const sourceId of eventSources.get(eventId)||[]){
        if(!peopleBySource.has(sourceId))peopleBySource.set(sourceId,new Map());
        peopleBySource.get(sourceId).set(personId,{id:personId,name});
      }
    }
    for(const mention of arr(envelope.person_mentions)){
      if(!mention.withdraw_only&&['confirmed_link','confirmed_new'].includes(mention.resolution_status)){
        addArchivePerson(mention.event_id,mention.resolved_person_id);
      }
    }
    for(const edge of edges){
      if(edge.kind==='participant'&&edge.evidence){
        if(eventSources.has(edge.a))addArchivePerson(edge.a,edge.b);
        else addArchivePerson(edge.b,edge.a);
      }
    }
    const timeline=window.dshArchiveTimeline;
    const currentIds=Array.isArray(envelope.current_memory_ids)?new Set(envelope.current_memory_ids):null;
    const datesByOriginal=new Map(entries.map(item=>[item.id,timeline.sourceDates(
      item,sourceText(item),byId,eventsByOriginal.get(item.id),currentIds,needsSourceReview)]));
    for(const source of sources){
      source.confirmedPeople=[...(peopleBySource.get(source.id)?.values()||[])];
      const dates=source.conversation?timeline.conversationDates(source.raw,
        arr(source.raw.source_ids?.length?source.raw.source_ids:source.raw.projection_source_ids).map(id=>datesByOriginal.get(id))):datesByOriginal.get(source.id);
      Object.assign(source,timeline.display(dates||{}));
    }
    return {width:1200,height:675,nodes,edges,events,memories,byId,colors,names,contextFor,allEventIdsFor:node=>['l1','l2','l3','schema'].includes(node.level)?node.events:[node.level==='event'?node.id:node.parentId],liveEnvelope:envelope};
  }
  function buildReviews(envelope,model){
    const linkedEdit=(eventId,item)=>Boolean(eventId&&envelope.event_edit_at?.[eventId]
      &&(!item?.updated_at||envelope.event_edit_at[eventId]>item.updated_at));
    const staleEvents=arr(envelope.reviewable_model_memories)
      .filter(item=>item.type==='event'&&item.state==='source_changed');
    const publishedEvents=new Map([...arr(envelope.active_model_memories),...staleEvents]
      .filter(item=>item.type==='event').map(item=>[item.id,item]));
    const archiveIds=new Map(arr(envelope.conversation_archives)
      .flatMap(chat=>arr(chat.projection_source_ids).map(id=>[id,chat.id])));
    const reviewEvents=[...model.events,...staleEvents.map(item=>({
      id:item.id,title:item.title,text:item.content,raw:item.details,children:[],
      sourceId:archiveIds.get(item.source_archive_id)||item.source_archive_id,withdrawOnly:true,
    }))];
    const allowed=new Set(arr(envelope.capabilities?.insight_review?.payload_kinds));
    const visibleKinds=new Set(['meaning','emotion_chain']);
    const payloadKindOf=item=>item.payload_kind||item.metadata?.original_payload_kind||arr(item.history?.review_records).map(record=>record.insight_snapshot?.payload_kind||record.result_snapshot?.insight?.payload_kind||record.result_snapshot?.confirmation?.insight_snapshot?.payload_kind).find(Boolean)||'';
    const eventFor=item=>{
      const eventId=arr(item.source_event_ids||item.metadata?.evidence_event_ids).map(String).find(id=>model.byId.get(id)?.level==='event');
      return {eventId,event:model.byId.get(eventId)};
    };
    const kindFor=item=>item.payload_kind==='schema_mode_signal'?'schema':String(item.payload_kind||'').includes('resource')?'resource':String(item.payload_kind||'').includes('pattern')?'pattern':String(item.payload_kind||'').includes('answer')?'answer':'insight';
    const layerFor=(item,kind)=>{
      const explicit=String(item.memory_layer||item.metadata?.memory_layer||'').toLowerCase();
      if(['l1','l2','l3'].includes(explicit))return explicit;
      const node=model.byId.get(String(item.id));
      if(['l1','l2','l3'].includes(node?.level))return node.level;
      if(kind==='profile')return 'l3';
      if(kind==='pattern'||kind==='resource'||kind==='answer'&&(item.answer_scope||item.metadata?.answer_scope)!=='single_event')return 'l2';
      return 'l1';
    };
    const pending=Object.values(envelope.review_queues).flatMap(queue=>arr(queue.items)).map(item=>{
      const {eventId,event}=eventFor(item);
      const writable=envelope.capabilities?.insight_review?.enabled&&allowed.has(String(item.payload_kind));
      const kind=kindFor(item);
      return {id:String(item.id),kind,layer:layerFor(item,kind),eventId,title:event?.title||'待复核的理解',basis:item.metadata?.why_it_might_fit||item.metadata?.evidence_text||'',proposal:item.metadata?.proposal||item.content||'',raw:item,expectedUpdatedAt:item.updated_at,liveReview:Boolean(writable),reviewTarget:'insight',readOnlyReason:writable?'':'此类候选尚未接入工作台复核保存。',evidenceChanged:linkedEdit(eventId,item)};
    });
    // Group ordinary graph fields with their event. Schema clues and response
    // chains have their own event-scoped review commands.
    for(const event of reviewEvents){
      const elements=event.children.map(id=>model.byId.get(id)).filter(node=>node.status==='pending');
      if(!event.withdrawOnly&&(event.status==='pending'||elements.length))pending.push({id:`graph:${event.id}`,kind:'event',layer:'l1',eventId:event.id,title:event.title,basis:event.text,
        proposal:elements.length?elements.map(node=>`${node.typeName}：${node.value}`).join('\n'):event.summary,
        graphNodeIds:[...(event.status==='pending'?[event.id]:[]),...elements.map(node=>node.id)],
        liveReview:false,readOnlyReason:'事件及其要素在此集中展示。'});
      const publishedEvent=publishedEvents.get(event.id);
      if(!publishedEvent?.revision)continue;
      if(typeof event.raw?.meaning==='string'&&event.raw.meaning.trim())pending.push({
        id:`event-meaning:${event.id}`,kind:'meaning',layer:'l1',detailKind:'meaning',eventId:event.id,
        title:event.title,proposal:event.raw.meaning,basis:arr(event.raw?.event_evidence_texts).join('\n\n')||event.text||'',
        raw:{meaning:event.raw.meaning},graphNodeIds:event.children.filter(id=>model.byId.get(id)?.kind==='meaning'),
        decision:event.raw.meaning_review_status==='confirmed'?'accepted':undefined,
        revision:publishedEvent.revision,meaningAction:true,liveReview:false,sourceId:event.sourceId,
        evidenceChanged:linkedEdit(event.id),withdrawOnly:event.withdrawOnly,
      });
      const clues=event.withdrawOnly?arr(event.raw?.schema_signals).flatMap((signal,index)=>{
        if(!signal?.schema||signal.review_status==='withdrawn')return [];
        const title=window.workbenchCopy?.value('schema_signals[].schema',signal.schema,signal.schema)||signal.schema;
        return [{schemaIndex:index,title,value:signal.evidence_text,raw:signal,
          status:signal.review_status==='confirmed'?'confirmed':'pending'}];
      }):event.children.map(id=>model.byId.get(id)).filter(node=>node?.kind==='schema');
      for(const clue of clues)pending.push({
        id:`schema-clue:${event.id}:${clue.schemaIndex}`,kind:'schema',layer:'l1',detailKind:'schema',eventId:event.id,
        title:clue.title,proposal:clue.title,basis:clue.value,raw:clue.raw,
        graphNodeIds:clue.id?[clue.id]:[],decision:clue.status==='confirmed'?'accepted':undefined,
        revision:publishedEvent.revision,schemaAction:true,liveReview:false,
        sourceId:event.sourceId,withdrawOnly:event.withdrawOnly,
      });
      for(const [field,prefix,title] of [['schema_mode_signals','schema-mode','图式模式'],['schema_candidate_evaluations','schema-evaluation','图式候选评估']]){
        arr(event.raw?.[field]).forEach((signal,index)=>{
          if(signal?.review_status==='withdrawn')return;
          const label=field==='schema_mode_signals'
            ?[window.workbenchCopy?.value('schema_mode_signals[].mode',signal.mode,signal.mode),window.workbenchCopy?.value('schema_mode_signals[].coping_style',signal.coping_style,signal.coping_style)].filter(Boolean).join(' · ')
            :`${window.workbenchCopy?.value('schema_signals[].schema',signal.schema_id,signal.schema_id)||'图式评估'} · ${signal.reason||signal.decision||'待核对'}`;
          pending.push({id:`${prefix}:${event.id}:${index}`,kind:'schema',layer:'l2',detailKind:field,eventId:event.id,
            title,proposal:label,basis:arr(event.raw?.event_evidence_texts).join('\n\n')||event.text||'',raw:signal,
            decision:signal.review_status==='confirmed'?'accepted':undefined,
            revision:publishedEvent.revision,schemaAction:true,liveReview:false,
            sourceId:event.sourceId,withdrawOnly:event.withdrawOnly});
        });
      }
      arr(event.raw?.emotion_chains).forEach((chain,index)=>{
        const key=JSON.stringify(chainFields.map(field=>chain?.[field]??null));
        const nodeId=event.children.find(id=>model.byId.get(id)?.kind==='chain'&&model.byId.get(id).raw===chain);
        pending.push({id:`emotion-chain:${event.id}:${index}`,kind:'chain',layer:'l1',eventId:event.id,
          title:event.title,
          basis:arr(event.raw?.event_evidence_texts).join('\n\n')||event.text||'',raw:chain,
          graphNodeIds:nodeId?[nodeId]:[],
          decision:event.raw?.emotion_chain_reviews?.[key]==='confirmed'?'accepted':undefined,
          revision:publishedEvent.revision,chainAction:true,liveReview:false,
          sourceId:event.sourceId,evidenceChanged:linkedEdit(event.id),withdrawOnly:event.withdrawOnly});
      });
    }
    for(const memory of model.memories.filter(node=>node.status==='pending')){
      const writable=memory.kind==='answer'&&envelope.capabilities?.answer_review?.enabled;
      pending.push({id:memory.id,kind:memory.kind,layer:memory.level,eventId:memory.events[0],title:memory.title,
        basis:memory.raw.evidence_text||memory.description||'',proposal:memory.raw.answer_contents||memory.title,
        raw:memory.raw,expectedUpdatedAt:memory.raw.updated_at,graphNodeIds:[memory.id],
        liveReview:Boolean(writable),reviewTarget:memory.kind,readOnlyReason:writable?'':'此类记忆尚未接入工作台复核保存。',
        evidenceChanged:linkedEdit(memory.events[0],memory.raw)});
    }
    const confirmedReviews=arr(envelope.confirmed_insights).filter(item=>visibleKinds.has(String(item.payload_kind))).map(item=>{
      const {eventId,event}=eventFor(item),corrected=item.verification_status==='user_corrected'||Boolean(item.metadata?.corrected_content);
      const kind=kindFor(item);
      return {id:String(item.id),kind,layer:layerFor(item,kind),eventId,title:event?.title||'事件洞察',basis:item.metadata?.why_it_might_fit||item.metadata?.evidence_text||'',proposal:item.content||item.metadata?.corrected_content||item.metadata?.proposal||'',raw:item,decision:corrected?'revised':'accepted',expectedUpdatedAt:item.updated_at,liveReview:true};
    });
    const rejected=arr(envelope.archive?.rejected_reviews).filter(item=>visibleKinds.has(String(payloadKindOf(item)))).map(item=>{
      const {eventId,event}=eventFor(item);
      const payloadKind=payloadKindOf(item);
      const kind=kindFor({...item,payload_kind:payloadKind});
      return {id:String(item.id),kind,layer:layerFor(item,kind),eventId,title:item.title||event?.title||'事件洞察',basis:'',proposal:item.content||'',raw:item,decision:'rejected',expectedUpdatedAt:item.updated_at,liveReview:true};
    });
    const unique=new Map();
    for(const item of [...pending,...confirmedReviews,...rejected])unique.set(item.id,item);
    return [...unique.values()];
  }
  function build(envelope){
    assertEnvelope(envelope);
    const entries=arr(envelope.archive.source_archives).length?arr(envelope.archive.source_archives):arr(envelope.dashboard.source_archive_entries);
    const sources=buildSources(envelope,entries),model=buildModel(envelope,sources,entries),reviews=buildReviews(envelope,model);
    const activeIds=new Set(arr(envelope.active_model_memories).filter(item=>item.state==='active').map(item=>item.id));
    model.nodes.forEach(node=>{if(activeIds.has(node.id)||activeIds.has(node.parentId))node.status='model_organized';});
    const history=reviews.filter(item=>item.kind==='schema'||item.chainAction||item.meaningAction||item.decision||(!activeIds.has(item.id)&&!(item.graphNodeIds?.length&&item.graphNodeIds.every(id=>model.byId.get(id)?.status==='model_organized'))));
    return {model,sources,reviews:history,capabilities:envelope.capabilities||{},warnings:arr(envelope.warnings),userId:envelope.user_id,storeId:envelope.store_id,state:envelope};
  }
  window.dshLiveAdapter={build};
})();
