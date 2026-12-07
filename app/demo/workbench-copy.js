/* Presentation vocabulary: approved Feishu names; navigation change approved in chat. */
(() => {
  const labels={...(window.workbenchFieldLabels||{})};
  for(const [compound,value] of Object.entries(labels)){
    if(!compound.includes(' / ')||compound.includes('（'))continue;
    const parts=compound.split(' / '),prefix=parts[0].slice(0,parts[0].lastIndexOf('.')+1);
    parts.forEach(part=>{labels[part.includes('.')?part:prefix+part]=value;});
  }
  Object.assign(labels,{
    'PatternBeliefMemory.pattern_name':'模式名称',
    'PatternBeliefMemory.pattern_structure':'模式结构',
    'PatternBeliefMemory.status':'模式状态',
    'PatternStructure.trigger_context':'触发模式的情境',
    'AnswerMemory.related_pattern_ids':'关联的长期模式',
  });
  const field=(path,fallback)=>labels[path]??fallback;
  const value=(path,key,fallback=key)=>window.workbenchEnumLabels?.[`${path}.${key}`]??fallback;
  const confirmed=value('MemoryNode.verification_status','user_confirmed','已确认');
  const pending=value('MemoryNode.verification_status','unreviewed','待复核');
  const revised=value('MemoryNode.verification_status','user_corrected','已修正');
  const rejected=value('MemoryNode.verification_status','rejected','未采用');
  const kinds={source:field('state.archiveMode = source','原文'),event:'事件',person:'人物',who:'人物',
    insight:field('pending_insights','事件洞察'),resource:'资源',answer:field('AnswerMemory.answer_contents','人生价值阐述'),
    pattern:'长期模式',profile:'用户动态画像',meaning:field('EventMemory.meaning','意义'),chain:'单次反应链',
    emotion:field('EventMemory.emotion_actual','情绪'),body:field('EventMemory.body_sense','身体感受'),thought:field('EventMemory.thoughts','想法'),behavior:field('EventMemory.behavior','行为'),schema:'图式',fact:'事实'};
  async function writeClipboard(text,container){
    const origin=document.activeElement;
    try{
      await navigator.clipboard.writeText(text);
    }catch{
      const field=document.createElement('textarea');
      field.className='workbench-copy-buffer';
      field.value=text;
      field.readOnly=true;
      container.append(field);
      try{
        field.select();
        if(!document.execCommand('copy'))throw Error('复制失败');
      }finally{
        const restoreFocus=document.activeElement===field;
        field.remove();
        if(restoreFocus&&origin?.isConnected)origin.focus({preventScroll:true});
      }
    }
  }
  window.workbenchCopy={field,value,kinds,writeClipboard,status:{accepted:confirmed,revised,rejected},confirmed,pending,revised,rejected,
    archive:field('state.view = archive','档案'),discovery:'发现',graph:field('state.view = graph','记忆图谱'),
    back:field('returnTo','返回'),evidence:field('pending_insights[].why_it_might_fit','证据'),proposal:field('pending_insights[].proposal','需确认')};
})();
