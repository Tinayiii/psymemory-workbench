/* Reading projections share the same decisions as the review queue. */
(() => {
  const accepted=r=>['accepted','revised'].includes(r.decision);
  const categoryKeys=['insight','chain','meaning','person','resource','answer','pattern','schema'];
  const reviewKind=r=>r.field_kind==='meaning'?'meaning':r.kind==='schema'&&String(r.id||'').startsWith('schema-clue:')?'schema_clue':r.kind;
  const chainFields=[['trigger','触发'],['thought','想法'],['emotion','情绪'],['behavior','行为'],['outcome','结果']];
  const chainKeys=chainFields.map(([key])=>key);
  function chainValues(raw){
    const chain=raw?.metadata?.emotion_chain||raw?.emotion_chain||raw||{};
    const values={};
    for(const key of chainKeys){
      const value=chain[key];
      const text=Array.isArray(value)?value.filter(entry=>typeof entry==='string'&&entry.trim()).join('、'):value;
      if(typeof text==='string'&&text.trim())values[key]=text.trim();
    }
    return values;
  }
  function chainEntries(raw){
    const values=chainValues(raw);
    return chainFields.filter(([key])=>values[key]).map(([key,label])=>[label,values[key]]);
  }
  const chainText=raw=>chainEntries(raw).map(([label,value])=>`${label}：${value}`).join('\n');
  function prepareReviews(records,model){
    const result=records.filter(r=>categoryKeys.includes(reviewKind(r))||reviewKind(r)==='schema_clue').map(r=>({...r,kind:reviewKind(r)}));
    // Expose existing extracted fields for checking; never mark their parent event reviewed.
    for(const node of model.graphCatalog?.fullNodes||model.nodes){
      if(!node.parentId||!['meaning','chain','schema'].includes(node.kind))continue;
      const kind=node.kind;
      if(result.some(r=>r.graphNodeId===node.id||(kind==='meaning'&&r.kind==='meaning'&&r.eventId===node.parentId)))continue;
      const event=model.byId.get(node.parentId);
      const raw=structuredClone(node.raw||{meaning:node.value});
      result.push({id:`review-field-${node.id}`,kind,detailKind:node.kind,graphNodeId:node.id,eventId:node.parentId,
        title:event?.title||node.title,proposal:kind==='chain'?chainText(raw):kind==='meaning'?node.value:node.title,
        basis:raw.evidence_text||event?.text||'',raw,provenance:node.provenance,
        decision:node.status==='confirmed'?'accepted':undefined});
    }
    return result;
  }
  function build({reviews,model,people=[]}){
    const editAt=model.liveEnvelope?.event_edit_at||{};
    const linkedEdit=(eventId,raw)=>Boolean(eventId&&editAt[eventId]&&(!raw?.updated_at||editAt[eventId]>raw.updated_at));
    const items=reviews.filter(accepted).filter(r=>categoryKeys.includes(reviewKind(r))&&r.kind!=='person').map(r=>({
      id:r.id,kind:reviewKind(r),detailKind:r.detailKind,text:r.proposal||'',title:r.title,
      eventIds:[r.eventId].filter(Boolean),eventId:r.eventId,date:model.byId.get(r.eventId)?.date||'',
      decision:r.decision,review:r,raw:r.raw,layer:'event',basis:r.basis,
      evidenceChanged:['insight','chain','meaning','resource','answer'].includes(reviewKind(r))&&linkedEdit(r.eventId,r.raw),
      nodeId:r.graphNodeId||(r.kind==='event'?r.eventId:undefined)||(r.annotationId?(model.graphCatalog?.fullNodes||model.nodes).find(n=>n.raw?.review?.item_id===r.annotationId)?.id:undefined)
    }));
    model.memories.filter(m=>m.status==='confirmed'&&m.kind!=='person').forEach(m=>items.push({
      id:`memory-${m.id}`,kind:m.kind,title:m.title,text:m.description||m.raw?.answer_contents||m.title,
      eventIds:m.events||[],decision:'accepted',raw:m.raw,node:m,nodeId:m.id,layer:m.level==='l3'?'l3':m.level==='l1'?'l1':'l2'
    }));
    people.forEach(p=>{
      const node=model.byId.get(p.id);
      const related=reviews.filter(r=>accepted(r)&&r.kind==='person'&&p.events.includes(r.eventId));
      items.push({id:`person-${p.id}`,kind:'person',title:p.name,text:p.card?.impact||p.card?.tags||'',
        eventIds:p.events,decision:'accepted',nodeId:node?.id,node,layer:node?.level==='l2'?'l2':'identity',
        raw:{...node?.raw,canonical_name:p.name,aliases:p.card?.aliases?p.card.aliases.split(/[、,，]/).map(s=>s.trim()).filter(Boolean):p.aliases,...(p.card?{primary_role_label:p.card.tags,impact_notes:p.card.impact}:{})},
        basis:related.map(r=>r.basis).filter(Boolean).join('\n')});
    });
    if(model.liveEnvelope){
      const active=(model.liveEnvelope.active_model_memories||[]).filter(item=>item.state==='active');
      const reviewable=model.liveEnvelope.reviewable_model_memories||[];
      const activeIds=new Set([...active,...reviewable].map(item=>item.id));
      const conversationForSource=new Map((model.liveEnvelope.conversation_archives||[]).flatMap(chat=>(chat.projection_source_ids||[]).map(id=>[id,chat.id])));
      const currentIds=new Set(model.liveEnvelope.reviewable_memory_ids||model.liveEnvelope.current_memory_ids||[]);
      const confirmedPeople=(model.liveEnvelope.confirmed_people||[]).map(({revision,linked_event_changed,...person})=>({
        id:`person-${person.id}`,kind:'person',title:person.canonical_name||'未命名人物',
        text:person.impact_notes||'',eventIds:[...new Set([
          ...(model.byId.get(person.id)?.events||[]),
          ...(model.liveEnvelope.person_mentions||[]).filter(mention=>
            mention.resolved_person_id===person.id&&!mention.withdraw_only).map(mention=>mention.event_id),
        ])],
        decision:'accepted',raw:person,layer:'l2',nodeId:model.byId.get(person.id)?.id,
        statusLabel:'已确认人物',evidenceChanged:linked_event_changed,personIdentity:true,
        revision,withdrawTarget:person.id,
      }));
      const confirmedPersonIds=new Set(confirmedPeople.map(person=>person.withdrawTarget));
      const existing=items.filter(item=>{
        if(confirmedPeople.some(person=>person.id===item.id))return false;
        if(item.kind==='schema')return false;
        const id=item.nodeId||item.raw?.id||item.review?.id,node=model.byId.get(id);
        return !activeIds.has(id)&&(currentIds.has(id)||(node?.parentId&&currentIds.has(node.parentId)));
      });
      const schemaClues=reviews.filter(item=>reviewKind(item)==='schema_clue'&&item.schemaAction&&item.revision).map(item=>({
        id:item.id,kind:'schema_clue',detailKind:'schema',title:item.title,text:item.basis||item.proposal||'',
        eventId:item.eventId,eventIds:[item.eventId],decision:item.decision,raw:item.raw,
        basis:item.basis,sourceId:item.sourceId||model.byId.get(item.eventId)?.sourceId,
        withdrawOnly:item.withdrawOnly,
        layer:'l1',modelOrganized:true,schemaAction:true,revision:item.revision,
        nodeId:item.graphNodeIds?.[0],statusLabel:item.decision?'已确认线索':'图式线索 · 待确认',
      }));
      const schemaL2=reviews.filter(item=>item.kind==='schema'&&item.schemaAction&&item.revision&&reviewKind(item)!=='schema_clue').map(item=>({
        id:item.id,kind:'schema',detailKind:item.detailKind,title:item.title,text:item.proposal||item.basis||'',
        eventId:item.eventId,eventIds:[item.eventId],decision:item.decision,raw:item.raw,
        basis:item.basis,sourceId:item.sourceId||model.byId.get(item.eventId)?.sourceId,
        withdrawOnly:item.withdrawOnly,
        layer:'l2',modelOrganized:true,schemaAction:true,revision:item.revision,
        statusLabel:item.decision?'已确认':'图式 · 待确认',
      }));
      const eventChains=reviews.filter(item=>item.kind==='chain'&&item.chainAction&&item.revision).map(item=>({
        id:item.id,kind:'chain',detailKind:'chain',title:item.title,text:chainText(item.raw)||item.proposal||'',
        eventId:item.eventId,eventIds:[item.eventId],decision:item.decision,raw:item.raw,
        basis:item.basis,sourceId:item.sourceId,layer:'l1',modelOrganized:true,
        chainAction:true,revision:item.revision,nodeId:item.graphNodeIds?.[0],withdrawOnly:item.withdrawOnly,
        statusLabel:item.decision?'已确认':'单次反应链 · 待确认',
        evidenceChanged:linkedEdit(item.eventId),
      }));
      const eventMeanings=reviews.filter(item=>item.kind==='meaning'&&item.meaningAction&&item.revision).map(item=>({
        id:item.id,kind:'meaning',detailKind:'meaning',title:item.title,text:item.proposal||'',
        eventId:item.eventId,eventIds:[item.eventId],decision:item.decision,raw:item.raw,
        basis:item.basis,sourceId:item.sourceId,layer:'l1',modelOrganized:true,
        meaningAction:true,revision:item.revision,nodeId:item.graphNodeIds?.[0],withdrawOnly:item.withdrawOnly,
        statusLabel:item.decision?'已确认':'意义 · 待确认',
        evidenceChanged:linkedEdit(item.eventId),
      }));
      const published=[...active,...reviewable].filter(item=>!confirmedPersonIds.has(item.id)).map(item=>{
        const detail=item.details||{},payload=item.payload_kind||item.type;
        const kind=item.type==='basic_fact'?'basic_fact':payload==='resource'?'resource':payload==='pattern_belief'?'pattern':payload==='schema_mode_signal'?'schema':['profile','user_dynamics_profile'].includes(item.type)?'profile':item.type==='dialogue_insight'?'insight':item.type;
        const node=model.byId.get(item.id);
        const layer=node?.level==='l3'||['profile','user_dynamics_profile'].includes(item.type)?'l3':node?.level==='l2'||['person','resource','pattern_belief'].includes(item.type)
          ||item.type==='answer'&&detail.answer_scope!=='single_event'
          ||item.type==='dialogue_insight'&&payload==='schema_mode_signal'
          ||item.type==='dialogue_insight'&&payload==='pattern_belief'&&(detail.source_event_ids||[]).length>1?'l2':'l1';
        return {id:item.id,kind,title:item.title,text:item.content||'',eventIds:detail.source_event_ids||detail.evidence_event_ids||[],sourceId:conversationForSource.get(item.source_archive_id)||item.source_archive_id,
          decision:item.confirmed?'accepted':undefined,modelOrganized:true,raw:detail,layer,nodeId:node?.id,
          revision:item.revision,sourceArchiveId:item.source_archive_id,
          withdrawOnly:item.state==='source_changed',
          evidenceChanged:item.state==='evidence_changed'||item.linked_event_changed,
          schemaAction:payload==='schema_mode_signal',detailKind:payload==='schema_mode_signal'?'manual_schema':undefined,
          statusLabel:item.evidence_status==='missing_event_evidence'
            ?`${item.confirmed?'已确认用户陈述':'待确认'} · 缺少事件证据`:undefined};
      });
      const candidateByMention=new Map();
      for(const candidate of model.liveEnvelope.identity_candidates||[]){
        for(const id of candidate.mention_ids||[])candidateByMention.set(id,candidate);
      }
      const mentions=(model.liveEnvelope.person_mentions||[]).filter(mention=>
        (mention.withdraw_only||currentIds.has(mention.event_id))&&
        !['suppressed','rejected','retired'].includes(mention.resolution_status)&&
        (mention.withdraw_only||!['confirmed_link','confirmed_new'].includes(mention.resolution_status)));
      const personMentions=mentions.map(mention=>{
        const event=model.byId.get(mention.event_id),candidate=candidateByMention.get(mention.id);
        const statusLabel=candidate?.status==='deferred'?'人物提及 · 身份稍后判断'
          :candidate?'人物身份候选 · 待判断'
          :mention.resolution_status==='auto_linked'?'人物提及 · 已自动关联'
          :'人物提及 · 身份未确定';
        return {id:`person-mention-${mention.id}`,kind:'person',title:mention.mention_text,
          text:mention.evidence_text||mention.mention_text,basis:mention.evidence_text||'',
          eventIds:[mention.event_id],eventId:mention.event_id,date:event?.date||'',
          sourceId:event?.sourceId||conversationForSource.get(mention.source_archive_id)||mention.source_archive_id,
          layer:'mention',statusLabel,personMention:true,withdrawOnly:mention.withdraw_only,
          revision:mention.revision,withdrawTarget:`person-mention:${mention.id}`,
          mentionId:mention.id,candidateId:candidate?.id,candidateStatus:candidate?.status,
          entityKind:mention.entity_kind,resolutionStatus:mention.resolution_status,
          evidenceChanged:mention.linked_event_changed};
      });
      const schemaOverviews=(model.liveEnvelope.schema_modes||[]).filter(mode=>mode.featured).map(mode=>({
        id:mode.id,kind:'schema',detailKind:'schema_mode_overview',schemaMode:mode.mode,title:mode.title,
        text:mode.description,eventIds:mode.event_ids,layer:'l2',confidence:mode.confidence,revision:mode.revision,
        decision:mode.confirmed?'accepted':undefined,statusLabel:mode.confirmed?'已认可模式':'模式待认可',
      }));
      return [...schemaOverviews,...published,...existing,...confirmedPeople,...schemaClues,...schemaL2,...eventChains,...eventMeanings,...personMentions];
    }
    // Stable ordering within each layer keeps cards from jumping between checks.
    return items.sort((a,b)=>Number(b.layer==='l2')-Number(a.layer==='l2'));
  }
  function groupSchemaRows(rows,visibleRows,summaries=new Map()){
    const groups=new Map(),evaluations=new Map(),linked=new Set();
    const visible=new Set(visibleRows.map(({item})=>item.id));
    function branchFor(mode,style){
      if(!groups.has(mode))groups.set(mode,{key:mode,branches:new Map()});
      const group=groups.get(mode);
      if(!group.branches.has(style))group.branches.set(style,{key:style,signals:[],evaluations:new Map()});
      return [group,group.branches.get(style)];
    }
    for(const row of rows){
      if(row.item.detailKind!=='schema_candidate_evaluations'||row.item.withdrawOnly)continue;
      if(!evaluations.has(row.item.eventId))evaluations.set(row.item.eventId,[]);
      evaluations.get(row.item.eventId).push(row);
    }
    for(const row of rows){
      const {item}=row;
      const signal=item.raw?.mode?item.raw:item.raw?.metadata;
      const mode=signal?.mode;
      if(!mode)continue;
      const [,branch]=branchFor(mode,signal.coping_style||'');
      if(visible.has(item.id))branch.signals.push(row);
      if(item.withdrawOnly)continue;
      const eventIds=item.eventId?[item.eventId]:(item.eventIds||[]);
      for(const eventId of eventIds){
        for(const evaluation of evaluations.get(eventId)||[]){
          linked.add(evaluation.item.id);
          if(visible.has(evaluation.item.id))branch.evaluations.set(evaluation.item.id,evaluation);
        }
      }
    }
    for(const row of visibleRows){
      const {item}=row;
      if(item.raw?.mode||item.raw?.metadata?.mode||linked.has(item.id))continue;
      const [,branch]=branchFor('unclassified','');
      if(item.detailKind==='schema_candidate_evaluations')branch.evaluations.set(item.id,row);
      else branch.signals.push(row);
    }
    return [...groups.values()].map(({key,branches})=>({
      key,confidence:summaries.get(key)?.confidence==null?null:summaries.get(key).confidence*100,
      branches:[...branches.values()].filter(branch=>branch.signals.length||branch.evaluations.size).map(branch=>({
        ...branch,evaluations:[...branch.evaluations.values()],
      })),
    })).filter(group=>group.branches.length).sort((a,b)=>(b.confidence??-1)-(a.confidence??-1));
  }
  function reviewedRaw(item){
    if(!item.raw)return item.raw;
    if(item.modelOrganized)return item.raw;
    const raw={...item.raw};const key={insight:'proposal',resource:'name',answer:'answer_contents',meaning:'meaning',event:'summary'}[item.kind];
    if(key&&item.layer!=='l2')raw[key]=item.text;
    raw.verification_status=item.decision==='revised'?'user_corrected':'user_confirmed';
    return raw;
  }
  const percent=new Intl.NumberFormat('zh-CN',{style:'percent',maximumFractionDigits:2});
  function schemaConfidence(score){
    const label=percent.format(score);
    if(label==='60%'&&score!==.6)return score>.6?'略高于 60%':'略低于 60%';
    return label;
  }
  window.workbenchDiscovery={build,reviewedRaw,prepareReviews,categoryKeys,chainFields,chainKeys,chainValues,chainEntries,chainText,groupSchemaRows,schemaConfidence};
})();
