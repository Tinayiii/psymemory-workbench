/* Read-only field presentation for local evaluation snapshots. No inference or writes. */
(function (global) {
  'use strict';
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const present = value => value !== null && value !== undefined && value !== '' && (!Array.isArray(value) || value.length > 0) && (typeof value !== 'object' || Array.isArray(value) || Object.keys(value).length > 0);
  const plain = value => value && typeof value === 'object' && !Array.isArray(value);
  const fallback = {
    fact:'事实', is_stable_resource:'稳定资源', evidence_scope:'证据范围',
    item_id:'标注条目', display_content:'人工确认内容', overlay_file:'人工修订文件', provider:'模型服务', enable_thinking:'开启思考', max_tokens:'输出长度上限', temperature:'生成温度', top_p:'采样范围', thinking_budget:'思考长度上限', raw_event_index:'原始事件序号', annotation_event_id:'人工标注事件编号', reviewed_scope:'已复核范围', candidate_file:'提取结果文件', prompt_template_sha256:'Prompt 指纹', user_id:'用户标识', experience_mode:'体验方式', event_evidence_texts:'事件原文依据', identity_event_version:'人物提及所属事件版本', review_state:'复核状态', memory_layer:'记忆层级', memory_role:'记忆角色', schema_evaluation_review:'图式线索复核', revision:'版本', chunk_raw_ref:'原文片段引用', importance_candidate:'重要程度建议', sensitivity_candidate:'敏感度建议', extraction_confidence:'提取置信度', correction:'人工修订', quoted_material:'引用材料', source_kind:'材料类型', speaker:'说话人', trigger_signature:'触发情境', self_relevant_appraisal:'与自我有关的理解', emotion_body_response:'情绪与身体反应', coping_behavior:'应对行为', outcome_or_aftereffect:'结果与后续影响', counterevidence:'反向证据', counterevidence_strength:'反向证据强度', kind:'类别', schema_id:'图式标识', check_id:'核对项标识', candidates:'候选项', checks:'核对记录', canonical_check:'标准核对项', catalog_version:'图式目录版本', catalog_digest:'图式目录指纹', stale:'结果已过期', anomalies:'待核对项', positive_evidence:'支持证据', not_belongs_evidence:'不属于该图式的证据', reverse_or_adaptive_evidence:'反向或适应性证据', meaning_review:'意义的人工复核',
    title:'事件标题', summary:'事件摘要', occurred_at:'发生时间', occurred_at_raw:'原文中的时间', occurred_at_status:'时间确认状态', occurred_at_reason:'时间待确认原因',
    who:'参与人物', what:'事件', context:'情境', trigger:'触发点', result:'事件结果', emotion_basic:'情绪类别', emotion_actual:'情绪', emotion_intensity:'情绪强度', body_sense:'身体感受', thoughts:'想法', thought:'想法', behavior:'行为', meaning:'意义', emotion_chain:'单次反应链', emotion_chains:'单次反应链', emotion_behavior_chain:'情绪－行为链', emotion:'感受', outcome:'结果',
    person_mentions:'人物提及列表', person_mentions_payload:'人物提及列表', mention_text:'原文人物提及', mention_type:'原文人物提及类型', raw_role_text:'原文提及的人物角色称呼', role_domain:'人际域', relationship_hint:'人物关系类型线索', identity_clues:'人物身份线索', evidence_text:'原文依据', is_user_self:'用户本人', is_dream_or_fictional:'梦境或虚构标记', reference_resolution:'称呼指向状态', resolution_status:'身份关联状态', resolved_person_id:'关联人物id', event_id:'所属事件', suppression_reason:'停止人物提及原因', local_entity_key:'事件内人物归组标识', source_forms:'同一事件中的原文称呼',
    pending_insights:'事件洞察', proposal:'需确认', why_it_might_fit:'证据', payload_kind:'洞察类型', content:'洞察内容', confirmation_question:'确认问句-旧字段', display_summary:'摘要-旧字段', user_feedback:'用户判定与反馈', risk_level:'洞察的风险级别',
    resource_candidates:'资源候选', name:'资源名称', resource_type:'资源类型', support_evidence_text:'资源类别推测依据', effect_evidence_text:'资源效果推测依据', reliance_evidence_text:'资源复用意图推测依据', effect_decision:'本次效果', effect_context:'效果发生的情境', observed_effect:'资源效果', effect:'资源效果', helps_with_emotion:'资源效果-对情绪', helps_with_condition:'资源效果-对处境', usage_condition_details:'使用情境/条件', effective_when:'有效情境', ineffective_when:'不适用情境', perceived_effectiveness:'资源效果评级', resource_matches:'关联的已有资源',
    answers:'人生价值阐述', answer_contents:'人生价值阐述', answer_scope:'针对领域', answer_type:'类别', applies_when:'适用情境', not_applies_when:'不适用情境', framework_used:'使用的心理学框架', answer_status:'价值阐述的状态', source_answer_ids:'关联的价值阐述条目', related_pattern_ids:'关联的长期模式',
    schema_applicability:'图式适用性', category:'图式适用性类别', objective_stressor_strength:'现实压力线索强度', adaptive_response_strength:'适应性回应线索强度', schema_signals:'图式类别', schema:'图式类别', schema_mode_signals:'图式模式', mode:'图式模式', coping_style:'图式应对模式', schema_candidate_evaluations:'图式推测证据（候选）', schema_evaluation_anomalies:'图式推测结果（待复核项）', pattern_tags:'模式标签',
    pattern_name:'模式名称', pattern_structure:'模式结构', trigger_context:'触发情境', internal_response:'内在反应', external_behavior:'外在行为', belief_hypotheses:'相关信念线索', pattern_type:'模式类型', evidence_review_status:'模式证据复核状态', evidence_review_reason:'模式证据待复核原因',
    canonical_name:'人物名称', aliases:'人物别名', identity_names:'人物称呼及来源', relationship_type:'关系分类', primary_role_label:'人物标签', role_tags:'人物关系标签', role_assignments:'人物关系标签', role_label:'关系角色', role_status:'人物关系影响的时间', valid_from:'关系角色开始时间', valid_to:'关系角色结束时间', custom_role_label:'自定义关系角色标签', custom_tags:'其余自定义标签', closeness:'关系亲疏', emotional_tones:'人际交往感受', emotional_tone_items:'人际交往感受', influence_domains:'关系影响的领域', influence_domain_items:'关系影响的领域', impact_notes:'关系对用户的影响', profile_effects:'关系对用户自我理解的影响', profile_effect_items:'关系对用户自我理解的影响', card_state:'是否存在已有人物资料', card_revision:'人物资料卡修订版本', card_saved_at:'人物资料卡保存时间', archive_reason:'人物归档原因', archived_at:'人物归档时间',
    display_name:'人物名称（候选）', candidate_kind:'身份类型（候选）', mention_ids:'人物提及条目id', suggested_person_id:'关联人物', possible_person_ids:'人物身份备选', possible_people:'可能关联的人物', conflicts:'证据冲突', role_label_candidates:'关系角色线索', evidence_highlights:'原文提及', mentions:'人物提及详情', source_events:'关联事件', first_related_at:'首次出现时间', distinct_event_count:'关联事件数', review_action:'身份复核操作', review_note:'身份复核备注',
    entity_kind:'对象类型', appearance_context:'出现情境',
    id:'记录标识', source:'内容来源材料类型', origin:'内容归属', source_event_id:'事件id', source_event_ids:'来源事件', evidence_event_ids:'证据事件', raw_ref:'来源引用', confidence:'置信度', importance:'事件重要程度', verification_status:'复核状态', user_verified:'用户已确认', review_status:'复核状态', review_reasons:'事件复核原因', status:'处理状态', created_at:'记忆创建时间', updated_at:'记忆更新时间', temporal_scope:'事实适用时间', sensitivity:'记忆的敏感度', revision_history:'修订历史', metadata:'补充记录',
    sample_id:'样本编号', case_id:'案例编号', run_id:'评测批次', model:'提取模型', model_name:'提取模型', source_file:'原文文件', source_path:'原文文件', raw_output_file:'模型输出文件', raw_output_path:'模型输出文件', annotation_file:'人工标注表', annotation_path:'人工标注表', annotation_sheet:'标注工作表', annotation_row:'标注行号', row:'行号', sheet:'工作表', workbook:'人工标注表', human_decision:'人工结论', human_note:'人工备注', human_revision:'人工修订', extraction_file:'提取结果文件', prompt_sha256:'Prompt 指纹', source_sha256:'原文指纹', annotation_status:'人工标注状态', field_review:'字段复核记录', field_reviews:'字段复核记录', labels:'人工标注', provenance:'来源记录',
    text:'内容', value:'内容', reason:'原因', evidence:'依据', decision:'判定', note:'备注', notes:'备注', description:'内容说明', score:'评分', matched:'匹配结果', matched_dimensions:'配对事件的匹配维度', structural_dimensions:'配对事件的逐维比较详情', embedding_similarity:'配对事件的语义相似度', emotion_similarity:'配对事件的情绪相似度', display_reasons:'配对事件关联原因', source_forms_evidence:'称呼依据', alias:'别名', trust:'确认程度', decision_basis:'判定依据', raw:'模型原始内容', modelRaw:'模型原始内容', review:'人工复核记录', lifecycle:'审核流转记录'
  };
  const auditKeys=new Set(['id','raw','modelRaw','review','provenance','lifecycle','field_review','field_reviews','labels','source_event_ids','evidence_event_ids','created_at','updated_at','revision_history','raw_ref']);
  const isAudit=key=>auditKeys.has(key)||/(?:_file|_path|_sha256|_hash)$/.test(key);
  const enums = {
    temporal_scope:{current:'现在适用',past:'过去适用',unspecified:'时间未明确'},
    evidence_scope:{event_local:'本次事件'}, review_reasons:{invalid_occurred_at:'原文日期无法确认'},
    answer_scope:{single_event:'针对这件具体事件',relationship:'关系',career:'职业',self_worth:'自我价值',body_regulation:'身体照顾',repeated_pattern:'重复模式'},
    answer_type:{reframe:'重新理解',action_plan:'行动方向',acceptance:'接纳',boundary:'边界',value_anchor:'价值锚点',soothing:'自我安抚'},
    origin:{explicit_user:'人工原文',system_extracted:'系统提取',system_inferred:'系统推断',legacy:'历史数据'},
    verification_status:{unverified:'未复核',unreviewed:'未复核',user_confirmed:'用户已确认',user_corrected:'用户已修正',system_inferred:'系统推测'},
    status:{pending:'待复核',confirmed:'已确认',accepted:'已接受',rejected:'未采用',revised:'已修订',active:'启用',retired:'停用',archived:'已归档',merged:'已合并',ignored:'已忽略',promoted:'已转为正式记录',needs_review:'待复核',unreviewed:'未复核',dormant:'暂未启用'},
    effect_decision:{effective:'有效',ineffective:'无效'},
    resource_type:{person:'人物',activity:'活动',place:'地点',phrase:'话语',object:'物品',routine:'习惯',body_action:'身体行动',value:'价值',memory:'记忆',music:'音乐',sound:'声音',video:'视频'},
    payload_kind:{meaning:'事件理解',emotion_chain:'单次反应链',resource:'资源',answer:'人生价值阐述',pattern:'长期模式候选',belief:'信念',person_alias:'人物身份',edge:'关联',schema_signal:'图式类别',schema_mode_signal:'图式模式'},
    reference_resolution:{explicit:'原文明示',inferred:'根据上下文判断',unresolved:'指向未明确'}, resolution_status:{unresolved:'待关联',resolved:'已关联',suppressed:'已停止提示',ambiguous:'身份有歧义'},
    mention_type:{name:'姓名',nickname:'昵称',pronoun:'代词',role:'角色称呼',role_label:'角色称呼',group:'群体',uncertain:'不确定'},
    entity_kind:{real_person:'现实人物',pet:'宠物',dream_character:'梦境人物',fictional_character:'虚构人物',unknown:'对象类型待确认'},
    appearance_context:{reality:'现实',dream:'梦境',fictional:'虚构',quoted:'引用',unknown:'出现情境待确认'},
    role_domain:{family:'家庭',intimate:'亲密关系',social:'社交',education:'学习',work:'工作',care_support:'照护与支持',service_institution:'服务与机构',public_symbolic:'公众与象征人物',other:'其他',unknown:'领域待确认'},
    relationship_hint:{important_undefined:'重要但关系未明确',therapist:'咨询师',friend:'朋友',family:'家人',partner:'伴侣',online_friend:'网友',pet:'宠物',fictional_character:'虚构角色',mentor:'导师',colleague:'同事',other:'其他'},
    source:{diary:'日记',voice:'语音',chat:'聊天',therapy_review:'咨询回顾',manual:'手动输入'},
    risk_level:{low:'低',medium:'中',high:'高'}, role_status:{current:'当前',former:'过去',intermittent:'间歇',historical:'历史',unknown:'未明确'},
    card_state:{absent:'尚无资料卡',present:'已有资料卡'}, answer_status:{hypothesis:'正在形成',confirmed:'已确认',revised:'已修订'}, framework_used:{none:'未明确提及',CBT:'认知行为疗法',ACT:'接纳承诺疗法',DBT:'辩证行为疗法'},
    candidate_kind:{exact_alias:'名称或别名匹配',likely_same:'可能是同一人物',ambiguous:'存在多个可能人物',likely_new:'可能是新人物',insufficient_information:'信息不足'},
    role_label_candidates:{
      mother:'妈妈',father:'爸爸',parent_unspecified:'家长',stepmother:'继母',stepfather:'继父',stepparent_unspecified:'继家长',adoptive_mother:'养母',adoptive_father:'养父',adoptive_parent_unspecified:'养育者',guardian:'监护人',
      older_sister:'姐姐',younger_sister:'妹妹',sister_unspecified:'姐妹',older_brother:'哥哥',younger_brother:'弟弟',brother_unspecified:'兄弟',sibling_unspecified:'手足',daughter:'女儿',son:'儿子',child_unspecified:'孩子',
      grandmother:'奶奶或外婆',grandfather:'爷爷或外公',grandparent_unspecified:'祖辈',granddaughter:'孙女或外孙女',grandson:'孙子或外孙',grandchild_unspecified:'孙辈',aunt:'阿姨或姑姑',uncle:'叔叔或舅舅',cousin:'堂表亲',niece:'侄女或外甥女',nephew:'侄子或外甥',parent_in_law:'配偶的家长',sibling_in_law:'配偶的手足',child_in_law:'子女的配偶',extended_family_other:'其他亲属',
      spouse:'配偶',committed_partner:'稳定伴侣',dating_partner:'交往对象',romantic_interest:'有好感的人',ambiguous_intimate_connection:'关系未明确的亲密对象',close_friend:'亲密朋友',friend:'朋友',online_friend:'网友',acquaintance:'熟人',roommate:'室友',neighbor:'邻居',community_peer:'社区伙伴',
      teacher:'老师',academic_advisor:'学业导师',mentor:'导师',tutor:'辅导老师',classmate:'同班同学',schoolmate:'校友或同校同学',student:'学生',mentee:'受指导者',direct_manager:'直属上级',skip_level_manager:'上级的上级',colleague:'同事',direct_report:'直属下属',collaborator:'合作者',business_partner:'业务伙伴',client:'委托方',customer:'客户',recruiter:'招聘人员',interviewer:'面试官',investor:'投资人',vendor_or_contractor:'供应商或承包方',
      therapist:'心理治疗师',counselor:'咨询师',psychiatrist:'精神科医生',medical_doctor:'医生',nurse:'护士',coach:'教练',social_worker:'社工',caregiver:'照护者',peer_support_member:'互助伙伴',support_group_facilitator:'支持小组带领者',
      landlord:'房东',tenant:'租客',legal_professional:'法律从业者',government_staff:'政府工作人员',police_officer:'警察',driver:'司机',delivery_worker:'配送人员',domestic_worker:'家政人员',service_provider:'服务人员',
      public_figure:'公众人物',author_or_creator:'作者或创作者',influencer:'内容创作者',religious_or_spiritual_figure:'宗教或灵性人物',fictional_character:'虚构角色',dream_character:'梦境角色',pet:'宠物',important_person_undefined:'重要但身份未明确的人',other_custom:'其他自定义角色'
    }
  };
  function label(path,key) {
    const labels=global.workbenchFieldLabels || {};
    const alternatives=[path,key,`MemoryNode.${key}`];
    if(path.startsWith('EventMemory.fact.'))alternatives.push(path.slice('EventMemory.'.length));
    if(path.startsWith('ResourceMemory.'))alternatives.push(`resource_candidates[].${key}`,`metadata.${key}`);
    if(path.startsWith('DialogueInsight.metadata.'))alternatives.push(`pending_insights[].${key}`,`metadata.${key}`);
    if(key==='user_verified' && global.workbenchFieldNames?.F017) return global.workbenchFieldNames.F017;
    const hidden=global.workbenchHiddenFields || [];
    if(hidden.some(item=>alternatives.includes(item)))return null;
    let result;
    for(const candidate of alternatives)if(Object.prototype.hasOwnProperty.call(labels,candidate)){result=labels[candidate];break;}
    if(result===undefined){
      for(const [compound,name] of Object.entries(labels)){
        if(!compound.includes(' / ') || compound.includes('（'))continue;
        const parts=compound.split(' / '),prefix=parts[0].slice(0,parts[0].lastIndexOf('.')+1);
        if(parts.some(part=>alternatives.includes(part.includes('.')?part:prefix+part))){result=name;break;}
      }
    }
    return result === 'skip' || result === null ? null : typeof result === 'string' ? result : fallback[key] || `补充字段 · ${key}`;
  }
  function scalar(value,key,path) {
    if(typeof value==='boolean') return value?'是':'否';
    if(key==='confidence'&&typeof value==='number')return `${Math.round(value*100)}%`;
    const map=global.workbenchEnumLabels || {};
    return map[`${path}.${value}`] || map[`${key}.${value}`] || map[`MemoryNode.${key}.${value}`] || enums[key]?.[value] || value;
  }
  function valueHTML(value,path,key,depth=0) {
    if(depth>8) return '<span class="real-field-muted">内容层级过深</span>';
    if(Array.isArray(value)) {
      if(value.every(item=>!plain(item)&&!Array.isArray(item))) return `<ul class="real-value-list">${value.map(v=>`<li>${esc(scalar(v,key,path))}</li>`).join('')}</ul>`;
      return `<div class="real-value-stack">${value.map((item,i)=>`<div class="real-value-item"><span class="real-item-index">${i+1}</span>${plain(item)?fields(item,`${path}[]`,null,depth+1):valueHTML(item,path,key,depth+1)}</div>`).join('')}</div>`;
    }
    if(plain(value))return fields(value,path,null,depth+1);
    const text=esc(scalar(value,key,path));
    return /evidence_text$|why_it_might_fit/.test(key)?`<blockquote class="real-evidence">${text}</blockquote>`:`<span class="real-value">${text}</span>`;
  }
  function canonical(path,key) {
    if(/emotion_chains?(?:\[\])?$/.test(path))return `EmotionChain.${key}`;
    if(/pattern_structure\.emotion_behavior_chain$/.test(path))return `EmotionChain.${key}`;
    if(/pattern_structure$/.test(path))return `PatternStructure.${key}`;
    if(/person_mentions(?:_payload)?\[\]$/.test(path))return ['local_entity_key','source_forms'].includes(key)?`person_mentions[].${key}`:`PersonMention.${key}`;
    if(/pending_insights\[\]$/.test(path))return `pending_insights[].${key}`;
    if(/resource_candidates\[\]$/.test(path))return `resource_candidates[].${key}`;
    if(/answers\[\]$/.test(path))return `AnswerMemory.${key}`;
    if(/schema_applicability$/.test(path))return `schema_applicability.${key}`;
    if(/schema_signals\[\]$/.test(path))return `schema_signals[].${key}`;
    if(/schema_mode_signals\[\]$/.test(path))return `schema_mode_signals[].${key}`;
    return `${path}.${key}`;
  }
  function fields(object,path,keys=null,depth=0) {
    if(!plain(object))return '';
    const audit=keys===null?Object.keys(object).filter(isAudit):[];
    const rows=(keys||Object.keys(object).filter(key=>!isAudit(key))).filter(key=>present(object[key])).map(key=>{
      const full=canonical(path,key), name=label(full,key);
      if(name===null)return '';
      return `<div class="real-field" data-field="${esc(full)}"><dt>${esc(name)}</dt><dd>${valueHTML(object[key],full,key,depth)}</dd></div>`;
    }).join('');
    return (rows?`<dl class="real-fields">${rows}</dl>`:'')+(audit.length?section('来源与复核记录',fields(object,path,audit,depth+1),true):'');
  }
  function section(title,body,folded=false) {
    if(!body)return '';
    return folded?`<details class="real-section real-fold"><summary>${esc(title)}</summary>${body}</details>`:`<section class="real-section"><h3>${esc(title)}</h3>${body}</section>`;
  }
  function subset(raw,keys){return Object.fromEntries(keys.filter(k=>present(raw[k])).map(k=>[k,raw[k]]));}
  function metadata(node,raw,prefix) {
    const keys=['occurred_at','occurred_at_raw','occurred_at_status','occurred_at_reason','source','origin','verification_status','user_verified','review_status','review_reasons','status'];
    const known=fields(raw,prefix,keys);
    const reviewKnown=['verification_status','user_verified','review_status'].some(k=>present(raw[k]));
    const provenance=fields(raw,prefix,['raw_ref'])+(plain(node.provenance)?fields(node.provenance,'provenance'): '');
    return section('来源与复核',known+(!reviewKnown?'<p class="real-field-muted">复核状态：未记录</p>':'')+section('来源记录',provenance,true));
  }
  function renderEvent(node) {
    const raw=node?.raw;
    if(!plain(raw))return '';
    const groups=[
      ['事件摘要',['summary']],
      ['事实',['fact']],
      ['体验',['emotion_basic','emotion_actual','emotion_intensity','body_sense','thoughts','behavior',present(raw.emotion_chains)?'emotion_chains':'emotion_chain']],
      ['意义',['meaning']],
      ['人物提及',[present(raw.person_mentions)?'person_mentions':'person_mentions_payload']],
      ['事件洞察',['pending_insights']],
      ['资源',['resource_candidates']],
      ['人生价值阐述',['answers']],
      ['图式线索',['schema_applicability','schema_signals','schema_mode_signals','schema_candidate_evaluations','schema_evaluation_anomalies','pattern_tags']]
    ];
    const used=new Set(['title','emotion_chain','emotion_chains','person_mentions','person_mentions_payload','occurred_at','occurred_at_raw','occurred_at_status','occurred_at_reason','source','origin','raw_ref','verification_status','user_verified','review_status','review_reasons','status']);
    let html=groups.map(([title,keys])=>{
      keys.forEach(k=>used.add(k));
      if(keys[0]==='summary'){
        const name=label('EventMemory.summary','summary');
        return present(raw.summary)&&name!==null?`<section class="real-section real-event-summary" data-field="EventMemory.summary"><h3>${esc(name)}</h3><p>${esc(raw.summary)}</p></section>`:'';
      }
      return section(title,title==='事实'?fields(raw.fact,'EventMemory.fact'):fields(raw,'EventMemory',keys),title==='图式线索');
    }).join('');
    html+=metadata(node,raw,'EventMemory');
    const rest=Object.keys(raw).filter(k=>!used.has(k));
    html+=section('其他提取字段',fields(raw,'EventMemory',rest),true);
    if(plain(node.modelRaw)) {
      const changed=Object.keys(node.modelRaw).filter(key=>JSON.stringify(node.modelRaw[key])!==JSON.stringify(raw[key]));
      if(changed.length)html+=section('人工修订前的模型输出',fields(node.modelRaw,'EventMemory',changed),true);
    }
    return `<div class="real-eval-details">${html}</div>`;
  }
  function renderNode(node) {
    if(node?.kind==='event'||node?.level==='event')return renderEvent(node);
    const raw=node?.raw;
    if(!plain(raw)) {
      const value=present(node?.value)?node.value:raw;
      if(!present(value))return node?.title?`<div class="real-eval-details"><p class="real-value">${esc(node.title)}</p></div>`:'';
      const key={thought:'thoughts',body:'body_sense',fact:'what',emotion:'emotion_actual'}[node.kind]||node.kind||'value';
      return `<div class="real-eval-details">${section(node.title||fallback[key]||'内容',valueHTML(value,`EventMemory.${key}`,key))}</div>`;
    }
    const prefix=node.kind==='schema'&&raw.mode?'schema_mode_signals[]':{person:'PersonMemory',who:'PersonMention',identity_candidate:'PersonIdentityCandidate',resource:'ResourceMemory',answer:'AnswerMemory',pattern:'PatternBeliefMemory',insight:'DialogueInsight',chain:'EmotionChain',schema:'schema_signals[]'}[node.kind]||'MemoryNode';
    const technical=new Set(['metadata',...Object.keys(raw).filter(isAudit)]);
    let html=fields(raw,prefix,Object.keys(raw).filter(k=>!technical.has(k)));
    // Structured metadata includes the proposal and supporting evidence in persisted insights.
    if(plain(raw.metadata))html+=section('补充记录',fields(raw.metadata,node.kind==='insight'?'DialogueInsight.metadata':'metadata'));
    html+=section('来源记录',fields(raw,prefix,[...technical].filter(k=>k!=='metadata'))+(plain(node.provenance)&&node.provenance!==raw.provenance?fields(node.provenance,'provenance'):''),true);
    return `<div class="real-eval-details">${html}</div>`;
  }
  function renderReview(item) {
    if(!plain(item?.raw))return '';
    const html=item.kind==='event'?renderEvent(item):renderNode({...item,kind:item.kind==='person'?'who':item.detailKind||item.kind});
    return `<details class="real-review-fields"><summary>查看提取字段</summary>${html}</details>`;
  }
  global.realEvalDetails={renderEvent,renderNode,renderReview};
})(typeof window!=='undefined'?window:globalThis);
