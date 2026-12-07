/* Field-language audit. Suggestions are review proposals, not backend migrations. */
(() => {
  const fields=[],values=[];
  function add(group,location,source,text,kind='业务字段'){
    for(const line of text.trim().split('\n')){const [path,current,suggested,meaning,note='']=line.split('|');fields.push({id:`F${String(fields.length+1).padStart(3,'0')}`,group,current,suggested,path,meaning,location,kind,note,source,approved:'',comment:''});}
  }
  function opts(field,source,text){for(const line of text.trim().split('\n')){const [value,current,meaning,suggested=current]=line.split('|');values.push({field,value,current,suggested,meaning,source,approved:'',comment:''});}}
  add('入口与视图','工作台题头／页签','demo/memory-workbench.js; src/web/assets/workbench_session.js',`
state.view = archive|档案；旧版记录|档案|放原始档案与事件时间线的工作区，不是一种新的记忆类型。|新版仅前端路由；旧版 record 不等于数据库字段。
state.view = review|待复核；需要我复核；审核|待复核|集中等待用户判断或修正的内容。|导航统一用待复核，动作仍区分确认事实和判断推测。
state.view = graph|成长图谱|成长图谱|从事件和长期记忆之间的关系浏览内容。|
state.archiveMode = timeline|时间线|时间线|按时间排列经历的展示方式。|视图，不是独立记忆。
state.archiveMode = source|原始档案|原始档案|以原始材料为中心阅读和校对。|
state.filter|全部／原始档案／事件／人物／洞察／资源／人生回答／模式|复核类型|筛选当前要判断的内容。|原型筛选状态，不改变后台审核合同。
pending-total|待复核旁的数字|待复核数量|当前还未处理的演示条目数量。|由集合计算，不是每个事件都应有候选洞察。
workspace-summary|事件数／长期记忆数／档案数|当前内容数量|当前工作区的汇总数。|派生展示。
returnTo|返回刚才的图谱|返回刚才的图谱|查看来源后回到原节点与原相机位置。|前端导航状态。
`, '导航／派生视图');
  add('通用','卡片／图谱／详情展开','src/models.py:65; src/web/assets/app.js:5103',`
MemoryNode.id|事件 id／档案 id／节点 id|记录标识|在系统中唯一定位一条记录的标识。|建议放更多信息，不作为主标题。
MemoryNode.memory_type|记忆类型／类型|内容类型|区分事件、人物、资源、回答、模式、洞察等对象。|不能与层级或审核状态混用。
MemoryNode.origin|来源／系统整理／用户输入|内容来源方式|说明内容来自用户直接输入、系统提取或系统推断。|与文件来源 source、raw_ref 不同。
MemoryNode.verification_status|审核状态／你确认过／你修正过／尚未复核|确认状态|用户是否确认或修正过内容。|不是生命周期 status。
MemoryNode.created_at|保存时间／创建时间|保存时间|这条记录写入系统的时间。|不得冒充事件发生时间。
MemoryNode.updated_at|更新时间|更新时间|内容最近修改的时间。|
MemoryNode.sensitivity|敏感度／敏感级别|敏感级别|内容的隐私敏感程度。|不等于重要程度或情绪强度。
user_verified（EventMemory / PersonMemory / AnswerMemory 等）|用户确认／已确认|用户已确认|具体记忆对象中的兼容确认标记，不是 MemoryNode 基类字段。|同 verification_status 可能并存，不能任意选一个显示。
confidence|置信度／提取置信度|系统置信度|系统对该提取或判断给出的分数。|不是准确率，也不是用户认同程度。
revision_history|修订记录／修订历史|修订历史|内容历次修改的留痕。|对象不同，内部快照格式不同。
`);
  add('原始档案','档案列表／原文详情／导入回执','src/web/assets/source_archive.js:8; src/web/assets/app.js:3971',`
source_archive_entries[].title|标题／原始档案|档案标题|用于识别一份原始材料的名字。|不等于事件标题。
source_archive_entries[].content|原文／内容|原文|用户导入或校对后的原始文本。|旧数据可能回退读取 summary 或 fact.what；原型用 sources[].text。
source_archive_entries[].summary|内容预览／摘要|原文预览|列表中展示的简短原文预览或旧结构存储文本。|不要直接等同 EventMemory.summary。
source_archive_entries[].raw_ref|原始引用／查看来源／原文位置|来源位置|用于追溯文件或原始片段的引用。|一个引用并不等于已经验证所有下游内容。
source_archive_entries[].source|来源|来源类型|材料的入口类型，如手动输入或日记。|具体文件位置用 raw_ref。
source_archive_entries[].archive_kind|档案类型|档案类型|原始片段或手动记录等档案入口分类。|
source_archive_entries[].archive_identity|原始档案身份|档案标识|用于识别同一原文档案、去重和选择。|建议仅在详情展开显示。
source_archive_entries[].verification_status|校对状态／已校对／待校对／你修正过|校对状态|原文是否已经由用户确认或修改。|在档案语境中称校对；不能替代提取状态。
source_archive_entries[].extraction_status|未提取／已提取／待重新提取|提取状态|这份原文被整理成事件的进度。|原文修改后可能待重新提取，不是从未提取。
archive_extraction_status|正在提取／提取状态|提取状态|前端结合实际状态和当前任务计算的显示值。|视图字段，可出现 processing。
source_archive_entries[].review_reasons|review_reasons／待复核原因|需要校对的原因|解释原文为空、乱码、过长或敏感等问题。|旧图谱仍可能露出英文字段名。
source_archive_entries[].created_at|保存时间／导入时间|导入时间|材料进入系统的时间。|未知发生时间不能直接拿它当真实发生时间。
progress.source_outcomes|导入回执／提取结果|逐份处理结果|每份材料成功、部分成功或失败的结果。|本轮原型只有静态演示回执。
progress.completed_batches|已完成批次|已完成数量|当前提取任务完成的分组。|不是事件数量。
progress.failed_batches / unprocessed_batches|失败／尚未处理|未完成内容|可以定位重试的原始批次。|不接入本轮视觉页。
`);
  add('事件','时间线／事件抽屉／事件编辑','src/models.py:171; src/web/assets/app.js:5871; src/web/assets/app.js:6258',`
EventMemory.title|事件标题／未命名事件|事件标题|一次经历的简短名称。|原型 title。
EventMemory.summary|摘要／事件摘要|事件摘要|忠实概括当前事件的主要内容。|与原文、人生回答不同。
EventMemory.occurred_at|发生时间／发生日期／时间或阶段|发生时间|事件实际发生的日期或时间。|原型 date 仅是展示字符串。
EventMemory.occurred_at_raw|日期待确认／原始时间|原文中的时间|保留原文对时间的原始表达。|不能强行解析为确定日期。
EventMemory.occurred_at_status|发生时间状态／日期待确认|时间确认状态|说明日期有效、缺失、无效或未来待确认。|
EventMemory.occurred_at_reason|日期待确认原因|时间待确认原因|解释为什么日期暂不能确认为发生时间。|
EventMemory.fact.who|人物／参与人物|参与人物|事件中被提到的参与者称呼。|称呼不等于已确认人物身份；人物提及另有载荷。
EventMemory.fact.what|发生了什么／事件内容|发生了什么|事件里的主要事实。|
EventMemory.fact.context|场景／情境|情境|发生时的背景、环境和情境。|目前没有单独 fact.location；地点可能包含在情境文本中。
EventMemory.fact.trigger|事实触发／情境与触发|触发事件|原文中直接引发本次经历的事实。|与 emotion_chain.trigger 的抽象触发不同；新版星图示例暂仍合并情境与触发。
EventMemory.fact.result|结果／经过与结果|事件结果|原文交代的事实结果。|不能根据后续情绪补写因果。
EventMemory.emotion_basic|基础情绪／情绪类别／情绪|情绪类别|较规范的情绪分类。|不与细致的实际感受合并为同一个字段。
EventMemory.emotion_actual|实际感受／当时感受／感受|当时感受|更贴近用户原话的具体情绪体验。|
EventMemory.emotion_intensity|情绪强度|情绪强度|1 到 5 的强度等级。|不是提取置信度。
EventMemory.body_sense|身体感受|身体感受|胸口发紧、肩膀放松等身体体验。|
EventMemory.thoughts|想法／当时想法|当时想法|这次事件当下的念头。|不自动当作稳定信念或人生回答。
EventMemory.behavior|行为／采取的行动／当时的行为|当时行为|这次事件里实际发生的回应或行动。|不是未来行动计划。
EventMemory.meaning|这件事的意义／当时的理解／事件理解|事件理解|原文已有或用户确认后补入的对本事件的理解。|不是所有内容都要进待复核；也不是 AnswerMemory。
EventMemory.emotion_chain|心理链／行为链条／情绪链|体验链条|从事件中抽出的触发、想法、情绪、行为和后果的联系。|名称是建议；已有多种文案需你裁定。
EventMemory.pattern_tags|模式标签／事件标签／关键词|事件标签|为事件提供可检索的结构化标签。|标签本身不代表已经形成长期模式。
EventMemory.importance|重要程度|事件重要程度|一般经历、影响、转折、决定等意义分类。|不是图谱连接数决定的节点大小。
EventMemory.status|事件复核／状态／停用|事件使用状态|事件是否仍用于时间线和后续理解。|needs_review 还表示需复核；不能统一翻成已确认。
EventMemory.review_reasons|需要复核的原因|事件复核原因|为什么这条事件需要进一步检查。|
EventMemory.person_mentions_payload|人物提及载荷|人物提及|保留模型提取的人物称呼、证据和解析信息。|不把载荷这个技术词放在主界面。
EventMemory.raw_ref|查看来源／来源链|来源位置|连接回原始档案及对应片段。|返回路径由前端保存，不是 raw_ref 的一部分。
`);
  add('体验链条','事件体验区／链条编辑','src/models.py:113; src/web/assets/app.js:6323',`
EmotionChain.trigger|触发／情境|链条触发|链条里的触发情境或事件原型。|区别于本次直接发生的 fact.trigger。
EmotionChain.thought|想法|链条中的想法|触发后出现的理解或判断。|不是第三方心理事实。
EmotionChain.emotion|情绪／感受|链条中的感受|链条对应的情绪体验。|目前后端为一个文本字段，未拆出 body_sense 子字段。
EmotionChain.behavior|行为|链条中的行为|链条中接续出现的回应方式。|
EmotionChain.outcome|结果|链条后果|这套反应带来的结果或后果。|与事件事实结果相关但非同一字段。
demo.chain.prototype|事件原型／行为链原型|链条情境|旧三维原型里对链条类型的示意名称。|当前 EmotionChain 没有 prototype 字段，仅演示。
`);
  add('图式与应对','事件编辑展开／图谱技术详情','src/models.py:154; src/web/assets/event_editor.js:19; src/web/assets/app.js:6349',`
schema_applicability.category|图式判断／图式适用性|图式线索判断|说明当前事件更像图式线索、现实压力或证据不足等。|不是对用户作诊断。
schema_applicability.objective_stressor_strength|客观压力源强度|现实压力线索强度|当前事件中现实危险、损失等解释的系统评分。|主要为载荷与技术详情。
schema_applicability.adaptive_response_strength|适应性回应强度|适应性回应线索强度|事件中灵活、有效回应的系统评分。|不是用户的人格评分。
schema_applicability.confidence|图式判断置信度|判断置信度|对本次分类的系统确信程度。|
schema_signals[].schema|图式线索／schema_signals|图式线索|可能涉及的图式分类。|候选不代表已确认图式。
schema_mode_signals[].mode|模式状态／模式与应对|当时的心理模式|事件里某种心理状态的候选标签。|schema mode 与长期重复模式不是同一概念。
schema_mode_signals[].coping_style|对应的应对方式|应对方式|顺从、回避、过度补偿等回应分类。|
schema_candidate_evaluations|候选图式评估|图式候选评估|针对候选图式的证据与反例评估。|不直接在主图显示原始 JSON。
schema_evaluation_anomalies|图式评估异常|评估需核对项|评估缺项或不一致的提示。|
`);
  add('人物提及','人物复核／事件人物来源；部分仅展开载荷','src/models.py:789; src/web/assets/app.js:9364',`
PersonMention.mention_text|人物提及／称呼|原文称呼|这次事件中实际出现的名字或称呼。|不因代词单独建立人物卡。
PersonMention.mention_type|提及类型|称呼类型|区分姓名、角色、代词、群体等提及形式。|枚举见枚举表。
PersonMention.raw_role_text|原始角色称呼|原文角色|原文里直接出现的医生、妈妈等角色称呼。|
PersonMention.role_domain|关系领域|角色领域|家庭、工作等角色所属语境。|领域不等于已确认关系。
PersonMention.relationship_hint|关系线索|关系线索|原文提示的关系类型，仍可能待确认。|
PersonMention.identity_clues|身份线索|身份线索|能区分所指对象的线索。|是证据中抽出的线索，不等于完整原文。
PersonMention.evidence_text|原文证据／证据|原文依据|支持本次人物提及的原文。|与 identity_clues 保留不同职责。
PersonMention.is_dream_or_fictional|梦境或虚构|梦境或虚构标记|这次出现发生在梦境或虚构语境中。|现实人物出现在梦里仍保留人物，但标记本次语境。
PersonMention.confidence|置信度|提及置信度|系统对本次提取的分数。|不是身份合并结论。
PersonMention.resolution_status|待判断／建议关联／已确认关联|身份关联状态|这处称呼是否已有明确指向。|
PersonMention.resolved_person_id|关联人物|所指人物|已经解析或确认的目标人物标识。|不按同名自动推定。
PersonMention.event_id|来源事件|来源事件|这次提及发生在哪个事件。|
PersonMention.suppression_reason|停止提示原因|停止提示原因|用户要求停止身份候选提示的理由。|不删除原文人物提及。
person_mentions[].local_entity_key / source_forms|同一事件对象／原文称呼形式|同一事件中的称呼|提取阶段的局部归组及原文称呼形式。|这是提取载荷约定；不是跨事件人物身份 ID，不在 PersonMention 中独立声明。
`);
  add('人物身份候选','人物复核','src/models.py:816; src/web/assets/app.js:9234',`
PersonIdentityCandidate.display_name|人物身份候选／候选名称|候选人物名称|待确认的一组提及所使用的显示名。|
PersonIdentityCandidate.candidate_kind|名称或别名匹配／可能是同一人物|身份候选类型|为什么需要用户核对身份。|
PersonIdentityCandidate.mention_ids|人物提及|涉及的称呼|候选包含哪些具体事件提及。|
PersonIdentityCandidate.suggested_person_id|建议关联人物|建议关联的人物|系统建议对应的已有人物。|仍需用户确认。
PersonIdentityCandidate.possible_person_ids|可能人物|其他可能人物|存在多种身份解释时的备选对象。|
PersonIdentityCandidate.evidence|证据／身份依据|身份依据|支持身份合并或区分的理由。|
PersonIdentityCandidate.conflicts|冲突／待确认信息|冲突信息|与某种身份解释不一致的证据。|
PersonIdentityCandidate.source_event_ids|来源事件|来源事件|支持候选的事件集合。|
PersonIdentityCandidate.status / review_action / review_note|审核状态／审核动作／备注|身份处理结果|记录关联、新建、延后、停止提示等判断。|不同于人物整张资料卡的确认。
`);
  add('人物资料','人物详情／图谱人物抽屉','src/models.py:320; src/web/assets/app.js:9889',`
PersonMemory.canonical_name|人物名称／名字|人物名称|用户选择的主要称呼。|原型 title。
PersonMemory.aliases|别名／其他称呼|其他称呼|同一人物已知的别名、昵称等。|
PersonMemory.identity_names|身份名称|称呼及来源|带来源、确认程度、提及引用的称呼记录。|不是任意相似名字都可合并。
PersonMemory.relationship_type|关系／与我的关系|与我的关系|这个人与用户的关系分类。|原型 relationship 是展示文字。
PersonMemory.primary_role_label|主要角色|主要角色|当前主要的关系角色标签。|
PersonMemory.role_tags / role_assignments|角色标签／关系角色|关系角色|可含当前、过去等时效信息的角色记录。|两个历史字段并存，不能当两套不同人物。
PersonRoleAssignment.role_status|当前／过去／间歇／历史／未知|角色时间状态|这段角色关系在时间上的状态。|
PersonRoleAssignment.valid_from / valid_to|开始／结束时间|角色有效时间|一段角色成立的起止时间。|
PersonMemory.custom_role_label|自定义关系|自定义角色|标准列表之外的用户角色称呼。|
PersonMemory.custom_tags|自定义标签／标签|人物标签|用户为人物添加的自由标签。|原型 tags 可能同时混有角色，不应直接回写。
PersonMemory.closeness|亲疏程度／关系亲疏|关系亲疏|用户对关系远近和重要性的标注。|无标注应显示未标注；旧 closenessLabel 空值可能回退为 3 有影响。
PersonMemory.emotional_tones / emotional_tone_items|情绪基调／情绪影响|关系中的感受|与此人相处时的体验线索或经确认条目。|旧列表与带证据条目并存。
PersonMemory.influence_domains / influence_domain_items|影响领域|影响领域|这段关系影响到生活的哪些方面。|
PersonMemory.impact_notes|影响说明|关系影响说明|用户填写的这段关系对自己的影响。|
PersonMemory.profile_effects / profile_effect_items|对理解的影响|对自我理解的影响|人物相关理解如何补充用户动态理解。|需要依据和审核，不推断第三方内心为事实。
PersonMemory.card_state|人物卡存在情况／资料卡|人物资料状态|是否已有一份保存的资料卡。|身份确认不等于资料卡全部已核实。
PersonMemory.card_revision / card_saved_at|资料版本／保存时间|资料修订记录|人物资料的版本与最近保存时间。|
PersonMemory.status|已确认／已合并／已归档／不重要|人物使用状态|人物对象的生命周期。|active 当前被旧界面译作已确认，会与内容审核混淆。
PersonMemory.archive_reason / archived_at|归档原因／归档时间|归档信息|人物归档的缘由和时间。|
`);
  add('候选洞察','待复核／事件洞察／人物洞察','src/models.py:440; src/web/assets/app.js:8237; prompts/event_memory_extraction_v2.md',`
pending_insights|候选洞察／需要你判断|候选洞察|待用户判断的推测集合。|不是每个事件都必须提取一条。
pending_insights[].proposal / DialogueInsight.metadata.proposal|需判断／需要你判断|需判断|本次希望用户认可、修正或否定的唯一具体假设。|旧代码仍优先读 confirmation_question；本轮原型统一显示 proposal 的演示值。
pending_insights[].why_it_might_fit / metadata.why_it_might_fit|系统注意到／推断依据|推断依据|为什么当前事件可能支持这个假设。|证据不等于假设已经成立。
metadata.confirmation_question|确认问题／需要你判断|兼容的旧确认问句|旧提取结果中用来询问用户的文案。|不应再与 proposal 同时制造两个判断对象；保留兼容需开发另行处理。
metadata.display_summary|系统注意到／显示摘要|显示摘要|旧 UI 优先用于展示背景的概括。|目前优先级高于 why_it_might_fit，与用户期望有差异。
DialogueInsight.content|内容／洞察|洞察内容|保存后的候选洞察主体文本。|与 metadata.proposal 的转换关系需按实际审核代码处理。
DialogueInsight.payload_kind|洞察类型|洞察类型|候选要补充的是理解、链条、关系、模式等哪种对象。|不是确认状态。
DialogueInsight.source_event_ids|来源事件／依据事件|来源事件|本次推测引用的事件。|
DialogueInsight.status|待确认／已确认／编辑中／已拒绝|洞察处理状态|用户如何处理当前候选。|拒绝洞察不等于停用来源事件。
DialogueInsight.user_feedback|反馈／修正内容|我的修正|用户补充或改写的理解。|
DialogueInsight.risk_level|风险等级|内容风险提示|系统标注的处理风险等级。|一般放更多信息，非诊断。
`);
  add('资源候选与效果','资源复核／资源详情／效果历史','src/models.py:723; src/web/assets/resource_review_ui.js:273; src/web/assets/app.js:2194',`
resource_candidates[].name / ResourceMemory.name|资源名称|资源名称|具体可调用的支持或做法的名称。|
resource_candidates[].resource_type / ResourceMemory.resource_type|资源类型|资源类型|人物、活动、地点、话语等资源类别。|同样的人物类型在这里表达资源用途，而非新增人物身份。
resource_candidates[].evidence_text / metadata.evidence_text|原文证据|原文依据|原文中支持资源候选的材料。|仅出现某个人或活动不足以证明其有支持作用。
resource_candidates[].support_evidence_text|支持证据；当前表单未单独展示|支持依据|为什么这次经历可视为借助该资源获得支持。|v2 提取证据项；不要伪装成 ResourceMemory 的直接属性。
resource_candidates[].effect_evidence_text|效果依据／效果证据|效果依据|支撑本次有效或无效判断的材料。|与一般使用依据分开；现有表单有选填显示。
resource_candidates[].reliance_evidence_text|再次使用意图；当前表单未单独展示|继续使用的依据|原文中表达未来愿意继续借助的证据。|继续意图不等于多次使用有效。
metadata.source_event_id|来源事件|来源事件|本次资源候选或效果判断来自哪个事件。|
metadata.effect_decision / effects[].effect_decision|本次效果／效果判断|本次效果|对特定情境下有效、无效或有副作用的判断。|不是一劳永逸的资源评级。
metadata.effect_context / effects[].effect_context|效果情境／情境|效果发生的情境|本次效果针对什么条件或场景。|记录效果时需要具体情境。
metadata.observed_effect / ResourceMemory.effect|观察到的作用／记录的作用／效果|观察到的作用|原文或用户确认的实际变化。|提取与存储字段名不相同；表单存在 fallback。
ResourceMemory.helps_with_emotion|适用情绪|帮助应对的情绪|已有证据支持资源可帮助应对的感受。|
ResourceMemory.helps_with_condition|适用情境|适用情境|哪些情况下可能调用这个资源。|
ResourceMemory.usage_condition_details|使用条件／使用情境|使用条件|更具体的调用条件和限制。|
ResourceMemory.effective_when|有效时机／何时有效|有效情境|经确认哪些情境下有帮助。|
ResourceMemory.ineffective_when|无效或副作用／何时不适合|不适用情境|无效或有不良影响的情境记录。|无效与副作用不是同一回事，明细应保留原文区别。
ResourceMemory.perceived_effectiveness|感知有效性|我的效果评价|用户对效果的 1 到 5 等级评价。|不同于模型置信度。
ResourceMemory.evidence_event_ids|证据事件|证据事件|支持资源理解的事件引用。|
resource.usage_events|出现／使用过的事件|使用记录|资源与具体事件的关联清单。|接口展开的视图，不是 ResourceMemory 顶层持久化字段。
resource.effects|效果判断与改判历史|效果判断历史|每次效果确认、变更及历史记录。|属于关联与审核视图。
ResourceMemory.status|已保存／状态／已停用|资源使用状态|资源是否仍在默认使用范围内。|active 不保证在任何场景有效。
metadata.resource_matches|保存到哪里／已有资源|关联到已有资源|候选可以归入哪些已有资源对象。|保存目标选择不等于确认效果。
`);
  add('人生回答','人生回答卡／复核／长期记忆','src/models.py:581; src/web/assets/app.js:1810; src/web/assets/app.js:3039',`
AnswerMemory.answer_contents|人生回答／回答内容|人生回答|由经历思考产生、受内在价值观牵引的立场或看法。|不是临时情绪、普通应对方式或模型给的建议；原型 title/description 为展示别名。
AnswerMemory.answer_scope|范围／单次事件／关系／职业|回答针对的范围|这个回答针对具体事件、关系、职业等什么范围。|single_event 指针对具体事件，不是从一个事件提取。
AnswerMemory.answer_type|回答类型|回答类型|重新理解、行动计划、接纳、边界、价值锚点等形式。|soothing 仍是兼容存储枚举，不意味着继续把普通安抚抽作人生回答。
AnswerMemory.evidence_text|原文证据／原文依据|原文依据|直接支持人生回答的用户表达。|
AnswerMemory.applies_when|适用情境|适用情境|原文明确说出的适用范围。|不让模型凭空补写。
AnswerMemory.not_applies_when|不适用情境|不适用情境|原文明确说出的不适用范围。|
AnswerMemory.framework_used|原文提及框架|原文提及的心理学框架|原文明确出现 CBT、ACT、DBT 等。|未提及是 none，不能仅因系统使用某框架而填入。
AnswerMemory.source_event_ids / evidence_event_ids|关联事件索引／证据事件|来源与证据事件|回答来自哪些事件及由哪些事件支持。|两个集合语义可不同，不应总当作完全一致。
AnswerMemory.source_answer_ids|归纳来源回答|归纳来源回答|跨回答归纳使用了哪些已有回答。|回答形成来源与 answer_scope 是两个维度。
AnswerMemory.related_pattern_ids|关联模式|关联模式|这条回答联系到的长期模式。|
AnswerMemory.answer_status|假设／尝试中／已验证／已修订|回答发展状态|这条回答在生活中的尝试与变化阶段。|不是审核状态；变化不意味着过去的表达错误。
AnswerMemory.status|已写入待复核／待确认／需要复核／已停用|回答使用状态|对象当前生命周期。|旧 answerStatusLabel 会把 active 译为待复核，需和 verification_status 联看。
AnswerMemory.revision_history|修订历史|回答修订历史|保存以往的回答内容、依据和修改时间。|半年时间组尚未实现，不声称存在 year_half 字段。
`);
  add('长期模式','模式详情／模式复核／图谱','src/models.py:673; src/web/assets/app.js:3659',`
PatternBeliefMemory.pattern_name|长期模式／模式名称|模式名称|跨事件反复结构的名字。|不同于 schema_mode_signals 的当时心理模式。
PatternBeliefMemory.pattern_structure|模式结构|模式结构|触发情境、内在反应、外在行为及结果的组合。|
PatternStructure.trigger_context|触发情境|触发情境|哪些类型的事件容易启动这套反应。|
PatternStructure.internal_response|内部反应|内在反应|反复出现的感受、想法、自我评价等。|
PatternStructure.external_behavior|外部行为|外在行为|反复出现的实际应对方式。|
PatternStructure.outcome|结果|常见后果|这套反应通常带来什么后果。|
PatternBeliefMemory.belief_hypotheses|信念假设|可能的信念|与模式相关、尚需核对的信念解释。|不能作为用户固定本质。
PatternBeliefMemory.pattern_type|模式类型|模式倾向|支持性、有害或中性等方向分类。|具体枚举见源代码；不是道德评价。
PatternBeliefMemory.evidence_event_ids|证据事件|证据事件|支持模式的多条事件。|
PatternBeliefMemory.evidence_review_status / evidence_review_reason|证据需复核／重新核对原因|证据有效状态|来源改变后，模式证据是否需要重新核对。|
PatternBeliefMemory.status|status／原始状态值|模式状态|模式处于稳定、固着、松动、休眠或停用状态。|当前枚举为 stable、stuck、loosening、dormant、retired；不要与确认状态混用。
PairEvidence.matched_dimensions / structural_dimensions|匹配维度／结构维度|共同结构|两件事件在哪些结构方面被认为接近。|是比较证据，不是单个事件字段。
PairEvidence.embedding_similarity / emotion_similarity|语义相似度／情绪相似度|相似度分数|某种比较方法下的分数。|不是心理结构已相同的充分证据；建议仅更多信息。
PairEvidence.display_reasons|相似说明|关联依据|系统展示为何认为两件事有关。|
`);
  add('用户动态理解','现有关于我的理解／新工作台暂未加入星图','src/models.py:936; src/web/assets/app.js:12050; src/web/assets/app.js:12798',`
UserDynamicsProfile.emotion_dynamics|情绪动力|情绪动力|多次经历中情绪、触发、身体与反应的联系。|当前生产层级是 L3，不与 L2 人生回答混成一种对象。
UserDynamicsProfile.relationship_dynamics|关系动力|关系动力|安全感、威胁感及互动回应的长期理解。|本轮只进字段表，不添加 L3 星图节点。
UserDynamicsProfile.meaning_system|意义建构|意义建构|个人如何理解意义与价值的长期概览。|旧界面提示暂不自动生成；不同于单次 meaning 或 AnswerMemory。
UserDynamicsProfile.regulation_system|自我调节|自我调节|哪些支持和方法适合自己、何时不适合。|
UserDynamicsProfile.metacognition_system|互动偏好|互动偏好|希望系统如何提问、开始和回应。|英文字段较宽，现有中文有意收窄为交互偏好。
ProfileClaim.claim|关于我的理解／理解内容|理解内容|一个可修订的长期理解条目。|
ProfileClaim.field|领域／分区字段|理解主题|条目在分区中对应的更细主题。|可见主题列表另列枚举。
ProfileClaim.evidence_event_ids|支持证据／依据事件|支持事件|支持这条理解的经历。|
ProfileClaim.counter_evidence_event_ids|反例事件／反证|不同表现的事件|与当前概括不一致的经历。|不应隐藏，只保留支持例子。
ProfileClaim.objective_stressor_event_ids|现实压力事件|现实压力证据|可能由客观困难解释的经历。|
ProfileClaim.adaptive_event_ids|适应性事件|灵活应对的事件|呈现较灵活或有效应对的例子。|
ProfileClaim.source_memory_ids|来源记忆|来源长期记忆|支持理解的人物、资源、模式、回答等对象。|
ProfileClaim.scope_type|一般性／条件性|理解的适用范围|是较一般的概括还是有条件才成立。|
ProfileClaim.pattern_valence|适应性／不适应性／混合|表现倾向|条目描述的反应有帮助、带来困难或两者兼有。|
ProfileClaim.applicability_scope / non_applicability_scope|适用范围／不适用范围|适用与例外情境|这条概括适合和不适合哪些场景。|
ProfileClaim.source_completeness|来源完整性|来源完整程度|支持材料是否足够且可追溯。|不是内容真假的评分。
ProfileClaim.evidence_review_status|需要复核／当前证据|证据复核状态|来源变化后是否需重新确认。|
ProfileClaim.support_weight / counter_weight|支持权重／反证权重|支持与反例权重|系统聚合证据时的内部权重。|适合放更多信息，不作为用户评分。
ProfileClaim.revision / review_history|修订版本／审核历史|理解变化记录|长期理解如何被确认、修正和更新。|
`);
  add('图谱与关系','节点／关系详情／图谱筛选','src/models.py:995; src/web/assets/app.js:4150; src/web/assets/app.js:4321',`
graph.nodes[].memory_layer|记忆层级／L1／L2／L3|记忆层级|图谱对事件、长期记忆及动态理解的分层。|演示中的 element 是事件槽位层，不是后端新增 L1. 枚举。
graph.nodes[].label|节点名称|节点名称|图谱显示的对象名字。|根据对象类型取 title、canonical_name、pattern_name 等。
graph.nodes[].review_state|待审核／已确认／已拒绝|确认状态|图谱统一呈现的审核视图状态。|并非所有类型都直接使用同一个后端 status。
graph.nodes[].source_complete / source_incomplete_reasons|来源链／不完整|来源可追溯情况|说明节点能否完整回到证据。|
Edge.edge_type|类型／模式共鸣边／图谱关系|关系类型|人物参与、资源支持、同模式等连接含义。|边表示实际关系；位置近不自动等于关系成立。
Edge.source_id / target_id|起点到终点|关系两端|这条关系连接哪两个对象及其方向。|
Edge.status|候选／已确认／已拒绝／已停用|关系确认状态|这条连接是否被认可或停用。|
Edge.properties|关系属性／技术字段|关系细节|与某类边有关的证据、情境和审核信息。|不同边的属性合同不同。
graph.edges[].similarity_note|相似说明|关联说明|这条关联为何成立的简短说明。|接口展示字段。
graph.edges[].evidence_labels / evidence|中文证据／证据|关联依据|结构标签及文字依据。|
graph.edges[].created_from|来源洞察|来源洞察|哪条候选形成了这条关系。|
pattern_resource.relationship_evidence|关系证据|模式与资源的关联依据|为何认为某资源适合某模式。|共同出现不自动建立关系。
pattern_resource.applicability_conditions|适用条件|关联适用条件|资源对该模式适用的具体条件。|
pattern_resource.review_history / revisions|审核历史／修订记录|关系修订历史|关联被确认、改判和修订的记录。|
demo.connectionScore|关联数／重要事件光点|关联程度|原型按去重事件数和已确认 L2 数计算节点大小。|不是 EventMemory.importance，也不是已校准的心理重要性。
demo.node.status = pending|待确认更暗|待确认|原型用低亮度与虚线呈现未确认内容。|数据适配后需由各对象真实审核状态计算。
demo.node.radius / camera.k|光点大小／缩放比例|节点大小／缩放比例|图谱视觉呈现和当前视角。|前端派生值，不写入心理记忆。
`);
  add('演示映射与缺口','当前原型；需要接入时再适配','demo/network-reference-content.js; demo/network-reference-model.js; src/models.py:102',`
demo.event.text|事件文字|事件原文|演示中直接放在事件对象的完整文本。|生产需经 raw_ref 回读原始档案，不存在 EventMemory.text 持久化字段。
demo.event.facts[]|发生了什么／情境与触发／经过与结果|事件事实|按数组序号表示事实的示例数据。|尚未逐项等同 fact.what/context/trigger/result。
demo.event.feelings[]|感受／身体感受|体验|演示用一个数组混装情绪和身体感受。|生产有 emotion_basic、emotion_actual、body_sense 等独立字段。
demo.event.thought|当时的想法|当时想法|演示的想法字符串。|真实字段为 thoughts（复数）。
demo.node.entityId|同一人物|人物身份关联|演示人物提及指向预先写明的人物。|生产关联由 resolved_person_id 与正式关系边承担。
demo.memory.title / description|人生回答标题／描述|名称与内容|演示各类长期记忆共用的简化结构。|生产各对象字段不同，不能统一写成 title/description。
demo.photoIndex / crop / source|事件图片／图片位置|关联图片|截图缩略像素及裁剪位置，用来展示未来附件入口。|目前未接入正式附件数据合同，不是用户真实照片。
fact.location / fact.where|地点（用户举例）|地点|如果以后拆分，表达事件发生地点。|当前 EventFact 没有独立字段；不能假称已接入。
fact.how|经过（旧设计提及）|经过|事件如何发生的过程描述。|当前 EventFact 没有 how 字段，需在事实正文中保留。
fact.cause|原因（用户举例）|原因|有证据支持的发生原因。|当前没有独立 cause 字段；不能将猜测原因当 fact.trigger。
answer_themes|意义／爱／连接等价值主题|价值主题|用户希望讨论的价值主题。|当前 AnswerMemory 尚无 answer_themes 字段；主题不能伪造为已存储枚举。
year_half / time_group|半年时间组|人生回答时间组|按事件发生时间划分的 H1/H2 历史浏览思路。|尚未实现独立字段；当前只是产品讨论。
`, '原型别名／未落地');
  add('既有预演工具','旧产品预演页面；未搬入新工作台','src/web/assets/app.js:12825; src/web/assets/app.js:13226',`
state_estimate.state.cognition_dominance|认知主导 C|认知主导|预演模型的一项状态坐标。|这是预演状态，不是对用户的临床测量。
state_estimate.state.affect_intensity|情绪强度 A|情绪强度|预演模型的情绪激活坐标。|与事件 emotion_intensity 的 1 到 5 等级不同。
state_estimate.state.system_stability|系统稳定 S|状态稳定|预演模型对当前稳定程度的估计。|
state_estimate.state.relational_safety|关系安全 R|关系安全感|预演模型的关系安全状态坐标。|
state_estimate.state.meaning_coherence|意义连贯 M|意义连贯感|预演中对理解连贯程度的估计。|不是人生回答的价值评分。
state_estimate.state.body_access|身体接触 B|身体觉察|预演中对能否感知身体体验的估计。|旧文案容易被理解为人与人的身体接触，建议复核。
state_estimate.state.defense_activation|防御激活 D|防御激活程度|预演中对防御反应激活程度的估计。|不是对用户贴人格标签。
state_estimate.confidence / evidence|置信度／状态证据|状态估计依据|支撑当前预演估计的说明。|不能叫真实准确率。
decision.selected.phase_region|状态区域|当前预演区域|预演状态被分到哪个区域。|
decision.selected_strategy / candidates[].strategy|策略／候选策略|候选回应方式|预演对话下一步可能采用的方法。|
decision.candidates[].score / reason|得分／理由|策略比较依据|模型选择某方法的内部理由与分数。|
`, '旧页面字段');
  opts('AnswerMemory.answer_scope','src/enums.py:118; src/web/assets/app.js:3039',`
single_event|单次事件|针对这件具体事件的回答，不表示提取来源层级。|这件具体事件
repeated_pattern|反复规律|针对反复出现的模式或规律。|反复出现的模式
relationship|关系|针对关系或相处。|关系
career|职业|针对学习、职业或成就方向。|职业与学习
self_worth|自我价值|针对自身价值、能力、被爱的理解。|自我价值
body_regulation|身体调节|针对身体、休息与照顾自己。|身体照顾
`);
  opts('AnswerMemory.answer_type','src/enums.py:129; src/web/assets/app.js:3050',`
reframe|重新理解|重新理解经历或自己。
action_plan|行动计划|由价值立场牵引的行动方向，不是普通待办。|行动方向
acceptance|接纳|对现实或体验的接纳。
boundary|边界|对距离、责任、拒绝与保护的立场。
value_anchor|价值锚点|用户坚定重视的东西。|重视的价值
soothing|安抚|旧存储枚举；不据此继续把普通安抚抽作人生回答。|安抚（历史兼容）
`);
  opts('ResourceMemory.resource_type','src/web/assets/app.js:8091',`
person|人物|作为支持来源的人物。
activity|活动|具体活动。
place|地点|可获得支持的地点。
phrase|话语|有帮助的具体话语。
object|物品|可调用的具体物品。
routine|做法 / 习惯|重复的做法或习惯。|做法与习惯
body_action|身体行动|通过身体实施的动作。
value|价值 / 原则|可作为支撑的价值和原则。|价值与原则
memory|记忆|可回想调用的具体记忆。
music|音乐|具体音乐。
sound|声音|具体声音。
video|视频|具体视频。
`);
  opts('效果判断 effect_decision','src/web/assets/resource_review_ui.js:295; src/web/assets/app.js:8108',`
effective|本次有效／原文表示有效|本次特定情境中有帮助。|本次有效
ineffective|本次无效或有副作用|当前枚举合并无效和副作用，说明需保留差异。|本次无效或有副作用
空值|本次暂不记录效果|没有本次效果结论。|效果未判断
`);
  opts('PersonMemory.relationship_type','src/web/assets/app.js:14294',`
important_undefined|无法定义但是很重要的人|用户觉得重要但不使用固定关系名。|重要但难以定义
other|其他|其他关系。
friend|朋友|朋友关系。
family|家人|家人关系。
partner|伴侣|伴侣关系。
online_friend|网友|网络结识的朋友。
therapist|咨询师|咨询关系。
mentor|导师|指导关系。
colleague|同事|共事关系。
pet|宠物|宠物对象。
fictional_character|虚构角色|明确虚构的角色。
`);
  opts('PersonMention.resolution_status','src/web/assets/app.js:9244',`
unresolved|待判断|尚未确定这个称呼指向谁。|身份待确认
suggested_merge|建议关联|系统提出了关联建议。
auto_linked|系统暂时关联|自动的暂定关联，不是用户已确认。|暂定关联
confirmed_link|已确认关联|用户确认了这处提及的身份。
confirmed_new|confirmed_new（未单独翻译）|用户确认这是新人物。|已确认新人物
rejected|已否定|这条身份关联被否定。
suppressed|已停止提示|不再提示这类身份候选。
retired|已停用|这条提及的处理对象已停用。
`);
  opts('PersonIdentityCandidate.candidate_kind','src/web/assets/app.js:9234',`
exact_alias|名称或别名匹配|称呼与已有称呼匹配。
likely_same|可能是同一人物|需要判断是否指向同一人。
ambiguous|存在多个可能人物|有多个可能身份。
likely_new|可能是新人物|可能需要新增人物。
insufficient_information|信息不足|当前无法判断身份。
`);
  opts('EventMemory.occurred_at_status','src/models.py:177; src/web/assets/app.js:14342',`
valid|有效日期|日期已经可以用于发生时间。|时间已确定
missing|未记录时间|原文没有可以确认的发生时间。|时间未记录
invalid|日期待确认|原始日期格式或内容不能成立。|时间待确认
future_pending|日期待确认|出现未来时间，需要核对是否为经历或计划。|未来时间待确认
`);
  opts('source_archive_entries[].extraction_status','src/web/assets/source_archive.js:151',`
unextracted|未提取|尚未提取事件。
processing|正在提取|当前前端任务正在处理。
extracted|已提取|已有提取结果，不保证所有内容已确认。
pending_reextract|待重新提取|原文变化后需要更新旧结果。
`);
  opts('MemoryNode.verification_status','src/web/assets/app.js:14276',`
unreviewed|尚未复核|用户尚未判断内容。|待复核
user_confirmed|你确认过|用户已经确认内容。|已确认
user_corrected|你修正过|用户修改后确认。|已修正
rejected|未单独翻译；旧函数可能回退尚未复核|用户否定了内容，不能再显示为等待复核。|未采用
`);
  opts('EventMemory.importance','src/web/assets/event_editor.js:8',`
normal|一般经历|普通经历。
impact|对我有影响|对自己有明确影响。
milestone|重要转折|人生中的明显转折。
decision|重要决定|一次重要选择。
trauma_related|创伤相关|用户标记的创伤相关经历，不代表诊断。
`);
  opts('MemoryNode.sensitivity','src/web/assets/event_editor.js:15',`
normal|普通|普通敏感程度。
sensitive|敏感|需要更谨慎处理的私人内容。
trauma|创伤相关|创伤相关敏感内容。
`);
  opts('ProfileClaim.field','src/web/assets/app.js:12798',`
emotion_chains|情绪变化路径|反复出现的情绪链条。
automatic_thoughts|自动出现的想法|常见自动想法。
action_tendencies|行动倾向|常见行动模式。
body_signals|身体信号|常见身体体验。
sensitive_triggers|关系敏感点|关系中容易触发反应的线索。
safety_cues|安全感线索|让用户感到安全的线索。
threat_cues|威胁感线索|让用户感到威胁的线索。
typical_responses|常见回应方式|关系里惯常的反应。
response_to_care|面对关心时|对关心的常见回应。
response_to_evaluation|面对评价时|对评价的常见回应。
person_specific_effect|特定关系中的表现|某一人物关系对自己的影响。
resources|可用资源|可调用的支持。
emotion_fit|更适合的调节方式|与体验相适配的调节方法。
effective_when|何时有效|何种情境下有效。
ineffective_when|何时不适合|何种情境下不适合。
preferred_intervention_sequence|希望如何开始|用户希望先做什么。
slow_down_signals|需要放慢的信号|用户希望放缓的提示。
helpful_question_styles|有帮助的提问方式|用户认可的问法。
unsuitable_interventions|不适合的回应方式|用户不希望采用的方法。
`);
  opts('PersonMention.mention_type','src/enums.py:256; src/web/assets/app.js:9364',`
specific_person|specific_person（载荷值）|明确指向某个具体人的称呼。|具体人物
pronoun|pronoun（载荷值）|他、她等需要解析指向的代词。|代词
role|role（载荷值）|妈妈、医生等角色称呼。|角色称呼
group|group（载荷值）|未单独展开成员的群体称呼。|群体
self|self（载荷值）|用户自己。|自己
dream|dream（载荷值）|梦境语境中的人物提及。|梦境人物
fictional|fictional（载荷值）|虚构角色的提及。|虚构人物
non_person|non_person（载荷值）|不属于人物的对象。|非人物
uncertain|uncertain（载荷值）|尚不能确定提及属于哪种类型。|类型待确认
`);
  opts('PersonMention.role_domain','src/enums.py:324',`
family|family（载荷值）|家庭角色所属范围。|家庭
intimate|intimate（载荷值）|亲密关系角色所属范围。|亲密关系
social|social（载荷值）|朋友及社交关系范围。|社交
education|education（载荷值）|教育和学习关系范围。|学习
work|work（载荷值）|工作关系范围。|工作
care_support|care_support（载荷值）|照护、咨询等支持关系范围。|照护与支持
service_institution|service_institution（载荷值）|服务和机构关系范围。|服务与机构
public_symbolic|public_symbolic（载荷值）|公众或象征性人物范围。|公众与象征人物
other|other（载荷值）|其他角色领域。|其他
unknown|unknown（载荷值）|领域尚不明确。|领域待确认
`);
  opts('EventMemory.status','src/enums.py:60; src/web/assets/app.js:5103',`
pending|待确认|事件尚未确认。|待确认
needs_review|需要复核|存在需要用户核对的问题。|待复核
draft|draft（未单独翻译）|事件仍是草稿。|草稿
enriching|enriching（未单独翻译）|事件正在补充。|补充中
active|已保存|事件处于使用状态；不自动表示所有字段已确认。|使用中
revised|已修订|事件已经修改。|已修订
retired|已停用|不再作为当前使用内容。|已停用
archived|已归档|事件已归档。|已归档
discarded|已拒绝|事件被舍弃。|未采用
`);
  opts('AnswerMemory.answer_status','src/enums.py:166; src/web/assets/app.js:3061',`
hypothesis|假设|尚在形成或验证的回答。|尚在探索
trying|尝试中|正在生活中尝试这个回答。|尝试中
validated|已验证|曾得到经历支持，不意味着永远适用。|得到经历支持
revised|已修订|原来的回答已经调整。|已修订
retired|已停用|当前不再使用这个回答。|已停用
`);
  opts('AnswerMemory.status','src/enums.py:176; src/web/assets/app.js:3061',`
active|已写入·待复核|旧界面在使用状态上附加了待复核文案。|使用中
pending|待确认|对象尚待确认。|待确认
revised|已修订|对象已被修改。|已修订
needs_review|需要复核|对象需用户再核对。|待复核
retired|已停用|对象不再使用。|已停用
`);
  opts('PatternBeliefMemory.pattern_type','src/enums.py:584',`
positive|positive（载荷值）|倾向于带来帮助的模式。|有帮助的模式
negative|negative（载荷值）|倾向于带来困难的模式。|带来困难的模式
neutral|neutral（载荷值）|当前未归为有帮助或有害。|中性模式
`);
  opts('PatternBeliefMemory.status','src/enums.py:593',`
stable|stable（载荷值）|相对稳定地出现。|相对稳定
stuck|stuck（载荷值）|反复卡在同一结构中。|反复受困
loosening|loosening（载荷值）|原有模式开始变化。|开始松动
dormant|dormant（载荷值）|当前未活跃出现。|暂未显现
retired|已停用|该模式对象已停用。|已停用
`);
  opts('PersonMemory.closeness','src/web/assets/app.js:14323',`
1|1 很远|用户标注关系较远。|很远
2|2 普通认识|用户标注普通认识。|普通认识
3|3 有影响|用户标注这个人对自己有影响。|有影响
4|4 亲近 / 重要|用户标注亲近或重要。|亲近或重要
5|5 核心人物|用户标注为核心人物。|核心人物
空值|3 有影响（旧函数回退）|没有用户标注，应该与明确的 3 区分。|未标注
`);
  opts('graph.nodes[].memory_layer','src/web/assets/app.js:5133',`
L1|L1 事件层|具体事件。|事件
L2|L2 长期记忆|人物、资源、人生回答与长期模式。|长期记忆
L3|L3 用户画像|用户动态理解；本次星图暂未加入。|关于我的理解
source_archive|原始档案|导入的原始记录。|原始档案
edge|关系边|连接对象的关系。|关联
`);
  opts("schema_applicability.category",'src/web/assets/event_editor.js:19',`
candidate_schema|可能存在图式线索|用于描述当前事件的图式线索适用性。
no_schema_signal|没有明显图式线索|用于描述当前事件的图式线索适用性。
objective_stressor|更像现实压力|用于描述当前事件的图式线索适用性。
adaptive_response|适应性回应|用于描述当前事件的图式线索适用性。
positive_or_resource_event|积极或资源事件|用于描述当前事件的图式线索适用性。
insufficient_evidence|证据不足|用于描述当前事件的图式线索适用性。
isolated_reaction|一次性反应|用于描述当前事件的图式线索适用性。
`);
  opts("schema_signals[].schema",'src/web/assets/event_editor.js:19',`
abandonment_instability|被抛下 / 关系不稳定感|图式候选线索名称；不等于用户具有这一图式的结论。
mistrust_abuse|不信任 / 受伤警觉|图式候选线索名称；不等于用户具有这一图式的结论。
emotional_deprivation|情感匮乏感|图式候选线索名称；不等于用户具有这一图式的结论。
defectiveness_shame|不够好 / 羞耻感|图式候选线索名称；不等于用户具有这一图式的结论。
social_isolation_alienation|孤立感 / 与人不同|图式候选线索名称；不等于用户具有这一图式的结论。
dependence_incompetence|依赖 / 无能感|图式候选线索名称；不等于用户具有这一图式的结论。
vulnerability_harm_illness|对危险、疾病或失控的担忧|图式候选线索名称；不等于用户具有这一图式的结论。
enmeshment_undeveloped_self|过度卷入 / 自我边界不足|图式候选线索名称；不等于用户具有这一图式的结论。
failure|失败 / 能力不足感|图式候选线索名称；不等于用户具有这一图式的结论。
entitlement_grandiosity|特殊权利 / 优越感|图式候选线索名称；不等于用户具有这一图式的结论。
insufficient_self_control|自我控制 / 自律不足|图式候选线索名称；不等于用户具有这一图式的结论。
subjugation|压抑自己 / 顺从|图式候选线索名称；不等于用户具有这一图式的结论。
self_sacrifice|过度照顾他人|图式候选线索名称；不等于用户具有这一图式的结论。
approval_seeking|寻求认可|图式候选线索名称；不等于用户具有这一图式的结论。
negativity_pessimism|负面预期 / 悲观|图式候选线索名称；不等于用户具有这一图式的结论。
emotional_inhibition|情感压抑|图式候选线索名称；不等于用户具有这一图式的结论。
unrelenting_standards|高标准 / 自我苛责|图式候选线索名称；不等于用户具有这一图式的结论。
punitiveness|惩罚性要求|图式候选线索名称；不等于用户具有这一图式的结论。
`);
  opts("schema_mode_signals[].mode",'src/web/assets/event_editor.js:19',`
vulnerable_child|脆弱儿童模式|事件中出现的候选心理模式；不等于长期重复模式。
angry_child|愤怒儿童模式|事件中出现的候选心理模式；不等于长期重复模式。
impulsive_child|冲动儿童模式|事件中出现的候选心理模式；不等于长期重复模式。
compliant_surrenderer|顺从投降模式|事件中出现的候选心理模式；不等于长期重复模式。
detached_protector|疏离保护模式|事件中出现的候选心理模式；不等于长期重复模式。
overcontroller|过度控制模式|事件中出现的候选心理模式；不等于长期重复模式。
overcompensator|过度补偿模式|事件中出现的候选心理模式；不等于长期重复模式。
demanding_critic|苛求批评模式|事件中出现的候选心理模式；不等于长期重复模式。
punitive_critic|惩罚批评模式|事件中出现的候选心理模式；不等于长期重复模式。
healthy_adult|健康成人模式|事件中出现的候选心理模式；不等于长期重复模式。
happy_child|快乐儿童模式|事件中出现的候选心理模式；不等于长期重复模式。
unknown|尚不确定|事件中出现的候选心理模式；不等于长期重复模式。
`);
  opts("schema_mode_signals[].coping_style",'src/web/assets/event_editor.js:19',`
surrender|顺从|候选应对分类；需结合具体事件理解。
avoidance|回避|候选应对分类；需结合具体事件理解。
overcompensation|过度补偿|候选应对分类；需结合具体事件理解。
unknown|尚不确定|候选应对分类；需结合具体事件理解。
`);
  const decisions=[
    ['命名不是迁移','总表的建议统一中文是待你审阅的文案；本轮只改视觉原型，未修改生产模型、数据库、Prompt 或枚举。'],
    ['事件理解与洞察','meaning 记录事件理解；proposal 是尚待确认的假设；why_it_might_fit 是推断依据。三个名字不可合并。'],
    ['原文、事实与链条','原文保存在原始档案；fact 是本次事实；emotion_chain 是体验联系。fact.trigger 与 emotion_chain.trigger 含义不同。'],
    ['人物与人物提及','原型悬停按你的要求都简写人物；详细审核中仍需区分一次称呼、身份候选和已确认人物。'],
    ['人生回答范围','single_event 是针对具体事件；source_answer_ids 等说明形成来源，两者互不替代。'],
    ['各种动力的层级','emotion_dynamics 等现有分区属于 UserDynamicsProfile（现有生产图谱 L3）。本次不把它们改称 L2，也不新增 L3 星图。'],
    ['地点、原因和经过','目前 EventFact 只有 who、what、result、context、trigger。location、cause、how 不是已经存在的独立字段。'],
    ['使用、有效与继续使用','资源的使用支持、这次效果、继续使用意图需要不同证据；都不自动表示多次有效或稳定可用。'],
    ['审核与生命周期','active 不能到处译成已确认；对象在用、已核对、已校对、已提取是不同状态。'],
    ['关系亲疏','旧 closenessLabel 对空值回退成 3 有影响；新原型用未标注，后续需统一，不能凭事件数量推断。'],
    ['普通应对与人生回答','action_plan 可指价值驱动的行动方向；soothing 仍在存储枚举中，但普通安抚不能因此自动被提取为人生回答。'],
    ['此次范围','覆盖三工作区及既有产品的业务详情、相关理解分区和可见技术展开；不收录每个内部任务 ID、日志键、模型配置项。模型配置不是本轮用户记忆字段。']
  ];
  window.workbenchFieldGlossary={date:'2026-11-05',fields,values,decisions};
})();
