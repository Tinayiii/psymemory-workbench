/* Pure, source-preserving adapter. No model calls or implied identity merges. */
(() => {
  const arr=v=>v==null?[]:Array.isArray(v)?v:[v];
  const text=v=>typeof v==='string'?v:v==null?'':JSON.stringify(v);
  const present=v=>v!=null&&v!==''&&(!Array.isArray(v)||v.length>0);
  function build(fixture){
    if(!Array.isArray(fixture.events)||!fixture.events.length)throw Error('真实案例为空');
    const colors={event:'#f4f3ee',person:'#99ccee',resource:'#9acbb2',answer:'#e4ca94',pattern:'#bcb4e8',who:'#99ccee',fact:'#bbbfc7',emotion:'#d5a99d',body:'#a2c6c3',thought:'#b8b4d8',behavior:'#b5c398',meaning:'#e4ca94',insight:'#daa9ce',chain:'#a3bed8',schema:'#bcb4e8',attachment:'#bdc1c6'};
    const names={event:'事件',person:'人物',resource:'资源',answer:'人生价值阐述',pattern:'长期模式',who:'人物',fact:'事实',emotion:'情绪',body:'身体感受',thought:'想法',behavior:'行为',meaning:'意义',insight:'事件洞察',chain:'情绪-行为链',schema:'图式线索'};
    const nodes=[],edges=[],events=[],memories=[];
    const edge=(a,b,kind,pending=false)=>edges.push({id:`${a}|${b}`,a,b,kind,pending});
    fixture.events.forEach((record,i)=>{
      // The fixture supplies the displayed human-reviewed projection and preserves model raw separately.
      const projection=record.display||record.display_fields||record;
      const excluded=new Set(['raw','persisted','original_id','sampleId','annotationEventId','sourceId','sourceText','text','date','reviewed','provenance']);
      const raw=Object.fromEntries(Object.entries(projection).filter(([key])=>!excluded.has(key)));
      if(raw.person_mentions?.length)delete raw.person_mentions_payload;
      const angle=i*2.39996323,r=110+Math.sqrt(i)*78;
      const event={...record,raw,modelRaw:record.raw,id:record.id,title:record.title||raw.title||`事件 ${i+1}`,date:record.date||raw.occurred_at_raw||'时间待确认',
        source:'真实评测原文',text:record.sourceText||record.text||'',summary:raw.summary||'',x:600+Math.cos(angle)*r,y:330+Math.sin(angle)*r*.65,
        level:'event',kind:'event',status:record.reviewed===true?'confirmed':'pending',children:[],memoryIds:[],relatedIds:[],confirmedMemoryIds:[],who:[],facts:[],feelings:[],related:[]};
      events.push(event);nodes.push(event);
      function field(kind,title,value,opts={}){
        if(!present(value))return;
        const child={id:`${event.id}-${kind}-${event.children.length}`,parentId:event.id,level:'element',kind,title,value:text(value),status:event.status,radius:kind==='who'?3:2.5,raw:typeof value==='object'?value:null,provenance:record.provenance,...opts};
        event.children.push(child.id);nodes.push(child);edge(event.id,child.id,'element',child.status==='pending');return child;
      }
      Object.entries(raw.fact||{}).forEach(([key,value])=>{if(key==='who')return;field('fact',window.workbenchFieldLabels?.[`EventMemory.fact.${key}`]||key,value);if(present(value))event.facts.push(text(value));});
      const mentions=arr(raw.person_mentions||raw.person_mentions_payload);
      if(mentions.length)mentions.forEach(m=>{const name=m.mention_text||m.name;if(!name)return;event.who.push([name,null,'pending']);field('who',name,m,{raw:m,status:'pending'});});
      else field('fact','参与人物',raw.fact?.who);
      [['emotion_basic','emotion'],['emotion_actual','emotion'],['body_sense','body'],['thoughts','thought'],['behavior','behavior'],['meaning','meaning']].forEach(([key,kind])=>{
        const value=raw[key];field(kind,window.workbenchFieldLabels?.[`EventMemory.${key}`]||names[kind],value);
        if(['emotion_actual','body_sense'].includes(key))event.feelings.push(...arr(value).map(text));
      });
      arr(raw.emotion_chains||raw.emotion_chain).forEach(chain=>field('chain',names.chain,chain,{raw:chain}));
      [['pending_insights','insight'],['resource_candidates','resource'],['answers','answer'],['schema_signals','schema'],['schema_mode_signals','schema']].forEach(([key,kind])=>arr(raw[key]).forEach(item=>{
        field(kind,item.name||item.proposal||item.answer_contents||(item.schema?window.workbenchEnumLabels?.[`schema_signals[].schema.${item.schema}`]||item.schema:null)||(item.mode?window.workbenchEnumLabels?.[`schema_mode_signals[].mode.${item.mode}`]||item.mode:null)||names[kind],item,{raw:item,status: ['accepted','revised','confirmed','user_confirmed','user_corrected'].includes(item.verification_status||item.review_decision||item.human_decision)?'confirmed':'pending',basis:item.why_it_might_fit||item.evidence_text||''});
      }));
      const children=nodes.filter(n=>n.parentId===event.id);
      children.forEach((n,j)=>{const a=j/children.length*Math.PI*2+i;const d=38+(j%3)*16;n.x=event.x+Math.cos(a)*d;n.y=event.y+Math.sin(a)*d*.8;});
    });
    // Only explicitly supplied persisted L2 objects become long-term nodes.
    arr(fixture.memories).filter(m=>m.memory_layer==='L2'||m.level==='l2').forEach((m,i)=>{
      const ids=arr(m.events||m.evidence_event_ids).filter(id=>events.some(e=>e.id===id));if(!ids.length)return;
      const memory={...m,raw:m.raw||m,events:ids,level:'l2',kind:m.kind||'pattern',title:m.title||m.name||m.pattern_name||m.answer_contents,status:m.user_verified?'confirmed':'pending',tags:m.tags||[],radius:15,x:600+Math.cos(i)*170,y:330+Math.sin(i)*130};
      memories.push(memory);nodes.push(memory);ids.forEach(id=>{const event=events.find(e=>e.id===id);event.memoryIds.push(memory.id);if(memory.status==='confirmed')event.confirmedMemoryIds.push(memory.id);edge(id,memory.id,'memory',memory.status==='pending');});
    });
    events.forEach(e=>{e.connectionScore=e.memoryIds.length*2;e.radius=5+Math.min(5,e.connectionScore);});
    nodes.forEach(n=>{n.color=colors[n.kind]||colors.fact;n.typeName=names[n.kind]||'事件要素';});
    const byId=new Map(nodes.map(n=>[n.id,n]));
    const contextFor=n=>!n?null:new Set(n.level==='event'?[n.id,...n.children,...n.memoryIds]:n.level==='l2'?[n.id,...n.events]:[n.id,n.parentId]);
    return {width:1200,height:675,nodes,edges,events,memories,byId,colors,names,contextFor,allEventIdsFor:n=>n.level==='l2'?n.events:[n.level==='event'?n.id:n.parentId],fixture};
  }
  window.realEvalAdapter={build};
})();
