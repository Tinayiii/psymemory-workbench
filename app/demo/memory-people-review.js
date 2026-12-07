/* A-series identity workflow adapted to the native-JS B demo. No backend writes. */
window.createPeopleReview = ({model, reviews, redraw, commit, invalidateUndo}) => {
  const copy=window.workbenchCopy,field=(key,fallback)=>copy?.field(`PersonMemory.${key}`,fallback)||fallback;
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let people=model.memories.filter(m=>m.kind==='person'&&m.status==='confirmed').map(m=>({id:m.id,name:m.title,aliases:m.raw?.aliases||[],events:[...m.events],card:{name:m.title,aliases:(m.raw?.aliases||[]).join('、'),tags:(m.tags||[]).join('、'),impact:m.raw?.impact_notes||m.relationship||''},history:[]}));
  let links={},queue=reviews.filter(r=>r.kind==='person').map(r=>r.id),selected=queue[0],view='candidates',personId=people[0]?.id,form=null,mobileDetail=false,feedback='';
  const meta=Object.fromEntries(reviews.filter(r=>r.kind==='person').map(r=>[r.id,{name:r.raw?.mention_text||r.mention_text||r.title,suggested:r.raw?.suggested_person_id}]));
  if(!window.realEvalFixture)Object.assign(meta,{'rv-person':{name:'林老师',suggested:'p-lin'},'rv-doctor':{name:'医生'}});
  const button=(action,text,extra='',light=false)=>`<button type="button" class="wb-button ${light?'light':'quiet'}" data-person-action="${action}" ${extra}>${esc(text)}</button>`;
  const current=()=>reviews.find(r=>r.id===selected);
  const person=()=>people.find(p=>p.id===personId);
  const snapshot=()=>structuredClone({people,links,queue,selected,view,personId});
  function evidence(r){const event=model.byId.get(r.eventId),name=meta[r.id].name;return `<section class="person-evidence"><div class="person-meta">${esc(event.date)} · ${esc(event.title)}</div><blockquote>${esc(r.basis).split(esc(name)).join(`<mark>${esc(name)}</mark>`)}</blockquote><details><summary>完整原文</summary><p>${esc(event.text)}</p></details><button class="text-link" data-view-source="${esc(event.id)}">查看来源</button></section>`;}
  function candidateDetail(r){
    if(!r)return '<p class="empty-note">暂无待复核人物</p>';
    const c=meta[r.id],target=people.find(p=>p.id===(links[r.id]||c.suggested));
    let actions='';
    if(r.decision)actions=`<p class="person-result">${esc(r.proposal)}</p>${target?button('profile','查看人物',`data-id="${target.id}"`):''}`;
    else if(form==='existing')actions=`<form data-person-form="link"><label>已有人物<select name="target" required><option value="">选择人物</option>${people.map(p=>`<option value="${p.id}" ${p.id===c.suggested?'selected':''}>${esc(p.name)}</option>`).join('')}</select></label><div class="person-actions"><button class="wb-button light" type="submit">确认关联</button>${button('cancel','取消')}</div></form>`;
    else if(form==='new')actions=`<form data-person-form="new"><label>人物名称<input name="name" value="${esc(c.name)}" maxlength="80" required></label><div class="person-actions"><button class="wb-button light" type="submit">确认新人物</button>${button('cancel','取消')}</div></form>`;
    else actions=`${target?`<p class="person-match">建议关联：${esc(target.name)}</p><div class="person-actions">${button('accept-link',`关联到${target.name}`,`data-id="${target.id}"`,true)}${button('later','稍后处理')}</div><div class="person-alternatives">${button('new','不是同一个人')}${button('existing','选择其他人物')}</div>`:`<div class="person-actions">${button('new','确认新人物','',true)}${button('later','稍后处理')}</div><div class="person-alternatives">${button('existing','其实是已有人物')}</div>`}`;
    return `<div class="person-detail-head"><div><span class="review-type">${r.decision?'已确认':target?'建议关联已有身份':'新人物候选'}</span><h3 tabindex="-1" id="person-detail-title">${esc(c.name)}</h3></div><span class="review-status">${r.decision?'已确认':'待复核'}</span></div>${evidence(r)}${window.realEvalDetails?.renderReview(r)||''}${actions}`;
  }
  function profileDetail(){const p=person();if(!p)return '<p class="empty-note">选择人物</p>';const card=p.card;
    const fields=[['name',field('canonical_name','人物名称')],['aliases',field('aliases','人物别名')],['tags',field('primary_role_label','人物标签')],['impact',field('impact_notes','关系对用户的影响')]];
    const contents=form==='card'?`<form data-person-form="card">${fields.map(([key,label])=>`<label>${label}${key==='impact'?`<textarea name="${key}" rows="4" maxlength="2000">${esc(card?.[key]||'')}</textarea>`:`<input name="${key}" value="${esc(card?.[key]||(key==='name'?p.name:''))}" ${key==='name'?'required':''} maxlength="160">`}</label>`).join('')}<div class="person-actions"><button class="wb-button light" type="submit">保存资料卡</button>${button('cancel','取消')}</div></form>`:card?`<dl class="person-facts">${fields.map(([key,label])=>`<dt>${label}</dt><dd>${esc(card[key])||'未填写'}</dd>`).join('')}</dl>${button('edit-card','编辑资料卡')}`:`<div class="person-empty-card"><p>尚未创建资料卡</p>${button('edit-card','创建资料卡','',true)}</div>`;
    return `<div class="person-detail-head"><div><span class="review-type">已确认人物</span><h3 id="person-detail-title" tabindex="-1">${esc(p.name)}</h3></div><span class="review-status">${card?'已有资料卡':'未建资料卡'}</span></div>${contents}${form!=='card'?`<section class="person-related"><h4>关联事件 · ${p.events.length}</h4>${p.events.map(id=>{const e=model.byId.get(id);return `<button class="person-event text-link" data-view-event="${id}"><time>${esc(e.date)}</time>${esc(e.title)}</button>`}).join('')}</section>${p.history.length?`<details class="person-history"><summary>修改记录 · ${p.history.length}</summary>${p.history.map(h=>`<p>${h.before?'修改':'创建'}资料卡 · ${esc(h.after.name)}</p>`).join('')}</details>`:''}`:''}`;
  }
  function render(items){
    const candidates=queue.map(id=>items.find(r=>r.id===id)).filter(Boolean);
    if(view==='candidates'&&!candidates.some(r=>r.id===selected)){selected=candidates[0]?.id;form=null;}
    const listing=view==='candidates'?candidates.map(r=>`<button class="person-list-item" type="button" data-person-action="select" data-id="${r.id}" aria-pressed="${selected===r.id}"><strong>${esc(meta[r.id].name)}</strong><span>${esc(model.byId.get(r.eventId).date)} · ${esc(model.byId.get(r.eventId).title)}</span></button>`).join('')||'<p class="person-list-empty">暂无待复核人物</p>':people.map(p=>`<button class="person-list-item" type="button" data-person-action="profile" data-id="${p.id}" aria-pressed="${personId===p.id}"><strong>${esc(p.name)}</strong><span>${p.card?'已有资料卡':'未建资料卡'} · ${p.events.length} 条事件</span></button>`).join('');
    return `<section class="person-board ${mobileDetail?'detail-open':''}"><nav class="person-board-tabs" aria-label="人物工作台">${button('candidates','身份候选',`aria-pressed="${view==='candidates'}"`)}${button('people','已确认人物',`aria-pressed="${view==='people'}"`)}</nav><div class="person-board-layout"><aside class="person-list" aria-label="${view==='candidates'?'身份候选列表':'已确认人物列表'}">${listing}</aside><section class="person-detail">${button('back','返回列表')} ${view==='candidates'?candidateDetail(candidates.find(r=>r.id===selected)):profileDetail()}</section></div><p class="person-feedback" role="status">${esc(feedback)}</p></section>`;
  }
  function compact(r){return `<article class="review-sheet person-compact"><span class="review-type">人物身份</span><h3>${esc(meta[r.id].name)}</h3><p>${esc(r.decision?r.proposal:r.basis)}</p>${button('open-candidate',r.decision?'查看处理结果':'核对身份',`data-id="${r.id}"`,true)}</article>`;}
  function finish(target,newName){const r=current();if(!r||r.decision)return;const before=snapshot();let p=people.find(p=>p.id===target);
    if(newName){p={id:`demo-person-${r.id}`,name:newName,aliases:[],events:[],card:null,history:[]};people.push(p);}
    if(!p)return;links[r.id]=p.id;p.events=[...new Set([...p.events,r.eventId])];if(meta[r.id].name!==p.name)p.aliases=[...new Set([...p.aliases,meta[r.id].name])];
    personId=p.id;form=null;view='people';mobileDetail=true;feedback=newName?'身份已确认，资料卡尚未创建。':`已关联到${p.name}。`;
    commit(r.id,'accepted',newName?`已确认新人物：${p.name}`:`已关联到${p.name}`,before);
  }
  const host=document.querySelector('#workbench-review-list');
  host.addEventListener('click',e=>{const b=e.target.closest('[data-person-action]');if(!b)return;const action=b.dataset.personAction;
    if(action==='open-candidate'){selected=b.dataset.id;view='candidates';form=null;mobileDetail=true;document.querySelector('[data-review-filter="person"]').click();return;}
    if(action==='select'){selected=b.dataset.id;view='candidates';form=null;mobileDetail=true;}
    if(action==='profile'){personId=b.dataset.id;view='people';form=null;mobileDetail=true;}
    if(action==='people'||action==='candidates'){view=action;form=null;mobileDetail=false;}
    if(action==='back'){mobileDetail=false;form=null;}
    if(action==='existing'||action==='new')form=action;
    if(action==='cancel')form=null;
    if(action==='edit-card')form='card';
    if(action==='accept-link'){finish(b.dataset.id);return;}
    if(action==='later'){const id=selected;queue=queue.filter(v=>v!==id).concat(id);selected=queue.find(v=>!reviews.find(r=>r.id===v).decision);form=null;feedback='已移到队尾。';invalidateUndo();}
    redraw();if(mobileDetail)host.querySelector('#person-detail-title')?.focus({preventScroll:true});
  });
  host.addEventListener('submit',e=>{const f=e.target.closest('[data-person-form]');if(!f)return;e.preventDefault();const data=new FormData(f);
    if(f.dataset.personForm==='link')finish(data.get('target'));
    if(f.dataset.personForm==='new'){const name=data.get('name').trim();if(name)finish(null,name);}
    if(f.dataset.personForm==='card'){const p=person(),name=data.get('name').trim();if(!p||!name)return;const card=Object.fromEntries(['name','aliases','tags','impact'].map(k=>[k,String(data.get(k)).trim()]));p.history.push({before:p.card?{...p.card}:null,after:{...card}});p.card=card;p.name=name;form=null;feedback='资料卡已保存。';invalidateUndo();redraw();}
  });
  return {render,compact,getPeople:()=>structuredClone(people),restore(data){({people,links,queue,selected,view,personId}=structuredClone(data));form=null;feedback='已撤销身份确认。';}};
};
