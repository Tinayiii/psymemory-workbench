(function (root, factory) {
  "use strict";
  const exported = factory();
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (root) root.EventEditor = exported;
})(typeof globalThis === "undefined" ? this : globalThis, function () {
  "use strict";

  const IMPORTANCE_LABELS = Object.freeze({
    normal: "一般经历",
    impact: "对我有影响",
    milestone: "重要转折",
    decision: "重要决定",
    trauma_related: "创伤相关",
  });
  const SENSITIVITY_LABELS = Object.freeze({
    normal: "普通",
    sensitive: "敏感",
    trauma: "创伤相关",
  });
  const SCHEMA_CATEGORY_LABELS = Object.freeze({
    candidate_schema: "可能存在图式线索",
    no_schema_signal: "没有明显图式线索",
    objective_stressor: "更像现实压力",
    adaptive_response: "适应性回应",
    positive_or_resource_event: "积极或资源事件",
    insufficient_evidence: "证据不足",
    isolated_reaction: "一次性反应",
  });
  const SCHEMA_LABELS = Object.freeze({
    abandonment_instability: "被抛下 / 关系不稳定感",
    mistrust_abuse: "不信任 / 受伤警觉",
    emotional_deprivation: "情感匮乏感",
    defectiveness_shame: "不够好 / 羞耻感",
    social_isolation_alienation: "孤立感 / 与人不同",
    dependence_incompetence: "依赖 / 无能感",
    vulnerability_harm_illness: "对危险、疾病或失控的担忧",
    enmeshment_undeveloped_self: "过度卷入 / 自我边界不足",
    failure: "失败 / 能力不足感",
    entitlement_grandiosity: "特殊权利 / 优越感",
    insufficient_self_control: "自我控制 / 自律不足",
    subjugation: "压抑自己 / 顺从",
    self_sacrifice: "过度照顾他人",
    approval_seeking: "寻求认可",
    negativity_pessimism: "负面预期 / 悲观",
    emotional_inhibition: "情感压抑",
    unrelenting_standards: "高标准 / 自我苛责",
    punitiveness: "惩罚性要求",
  });
  const MODE_LABELS = Object.freeze({
    vulnerable_child: "脆弱儿童模式",
    angry_child: "愤怒儿童模式",
    impulsive_child: "冲动儿童模式",
    compliant_surrenderer: "顺从投降模式",
    detached_protector: "疏离保护模式",
    overcontroller: "过度控制模式",
    overcompensator: "过度补偿模式",
    demanding_critic: "苛求批评模式",
    punitive_critic: "惩罚批评模式",
    healthy_adult: "健康成人模式",
    happy_child: "快乐儿童模式",
    unknown: "尚不确定",
  });
  const COPING_LABELS = Object.freeze({
    surrender: "顺从",
    avoidance: "回避",
    overcompensation: "过度补偿",
    unknown: "尚不确定",
  });

  function clone(value) {
    if (value == null) return value;
    if (typeof structuredClone === "function") return structuredClone(value);
    return JSON.parse(JSON.stringify(value));
  }

  function asText(value) {
    return String(value == null ? "" : value);
  }

  function optionalText(value) {
    const normalized = asText(value).trim();
    return normalized || null;
  }

  function labelsFromText(value) {
    const rawValues = Array.isArray(value)
      ? value
      : asText(value).split(/[、,，;；\n]+/);
    const labels = [];
    rawValues.forEach((raw) => {
      const label = asText(raw).trim();
      if (label && !labels.includes(label)) labels.push(label);
    });
    return labels;
  }

  function labelText(values) {
    return labelsFromText(values).join("、");
  }

  function normalizeModeCopingPairs(value) {
    if (!Array.isArray(value)) return [];
    return value.map((item) => ({
      mode: asText(item?.mode || "unknown").trim() || "unknown",
      copingStyle: asText(item?.copingStyle || item?.coping_style || "unknown").trim() || "unknown",
    }));
  }

  function editableEmotionChains(item) {
    const rawChains = Array.isArray(item?.emotion_chains)
      ? item.emotion_chains
      : item?.emotion_chain
        ? [item.emotion_chain]
        : [];
    return rawChains.map((chain) => ({
      trigger: asText(chain?.trigger),
      thought: asText(chain?.thought),
      emotion: asText(chain?.emotion),
      behavior: asText(chain?.behavior),
      outcome: asText(chain?.outcome),
    }));
  }

  function dateInputValue(value) {
    const text = asText(value).trim();
    return /^\d{4}-\d{2}-\d{2}/.test(text) ? text.slice(0, 10) : "";
  }

  function createEventSnapshot(event) {
    const item = event || {};
    const fact = item.fact || {};
    const schemaSignals = Array.isArray(item.schema_signals) ? item.schema_signals : [];
    const modeSignals = Array.isArray(item.schema_mode_signals) ? item.schema_mode_signals : [];
    const hasConfirmedDate = Boolean(item.occurred_at)
      && (!item.occurred_at_status || item.occurred_at_status === "valid");
    return {
      eventId: asText(item.id),
      revision: asText(item.revision),
      title: asText(item.title),
      summary: asText(item.summary),
      dateIntent: hasConfirmedDate ? "set" : "keep",
      occurredAt: hasConfirmedDate ? dateInputValue(item.occurred_at) : "",
      fact: {
        what: asText(fact.what),
        result: asText(fact.result),
        context: asText(fact.context),
        trigger: asText(fact.trigger),
      },
      emotionBasic: labelsFromText(item.emotion_basic || []),
      emotionActual: labelsFromText(item.emotion_actual || []),
      emotionIntensity: item.emotion_intensity == null ? "" : String(item.emotion_intensity),
      bodySense: asText(item.body_sense),
      thoughts: asText(item.thoughts),
      behavior: asText(item.behavior),
      meaning: asText(item.meaning),
      emotionChains: editableEmotionChains(item),
      importance: asText(item.importance || "normal"),
      sensitivity: asText(item.sensitivity || "normal"),
      patternTags: labelsFromText(item.pattern_tags || []),
      schemaCategory: asText(item.schema_applicability?.category || "insufficient_evidence"),
      schemaLabels: labelsFromText(schemaSignals.map((signal) => signal?.schema)),
      modeCopingPairs: normalizeModeCopingPairs(modeSignals),
    };
  }

  function normalizeEmotionChain(value) {
    const chain = value || {};
    const normalized = {
      trigger: optionalText(chain.trigger),
      thought: optionalText(chain.thought),
      emotion: optionalText(chain.emotion),
      behavior: optionalText(chain.behavior),
      outcome: optionalText(chain.outcome),
    };
    return Object.values(normalized).some(Boolean) ? normalized : null;
  }

  function normalizeEmotionChains(value) {
    const normalized = [];
    const seen = new Set();
    (Array.isArray(value) ? value : []).forEach((item) => {
      const chain = normalizeEmotionChain(item);
      if (!chain) return;
      const signature = JSON.stringify(chain);
      if (seen.has(signature)) return;
      seen.add(signature);
      normalized.push(chain);
    });
    return normalized;
  }

  function buildEventPayload(snapshot) {
    const value = snapshot || {};
    const fact = value.fact || {};
    const dateIntent = ["keep", "set", "unknown"].includes(value.dateIntent)
      ? value.dateIntent
      : "keep";
    const intensityText = asText(value.emotionIntensity).trim();
    const modeCopingPairs = normalizeModeCopingPairs(value.modeCopingPairs);
    const payload = {
      title: optionalText(value.title),
      summary: asText(value.summary).trim(),
      occurred_at_action: dateIntent,
      fact: {
        what: optionalText(fact.what) || "",
        result: optionalText(fact.result),
        context: optionalText(fact.context),
        trigger: optionalText(fact.trigger),
      },
      emotion_basic: labelsFromText(value.emotionBasic),
      emotion_actual: labelsFromText(value.emotionActual),
      emotion_intensity: intensityText ? Number(intensityText) : null,
      body_sense: optionalText(value.bodySense),
      thoughts: optionalText(value.thoughts),
      behavior: optionalText(value.behavior),
      meaning: optionalText(value.meaning),
      emotion_chains: normalizeEmotionChains(
        Array.isArray(value.emotionChains)
          ? value.emotionChains
          : value.emotionChain
            ? [value.emotionChain]
            : [],
      ),
      importance: asText(value.importance || "normal"),
      sensitivity: asText(value.sensitivity || "normal"),
      pattern_tags: labelsFromText(value.patternTags),
      schema_summary: {
        category: asText(value.schemaCategory || "insufficient_evidence"),
        schema_labels: labelsFromText(value.schemaLabels),
        mode_labels: modeCopingPairs.map((item) => item.mode),
        coping_labels: modeCopingPairs.map((item) => item.copingStyle),
      },
    };
    if (dateIntent === "set") payload.occurred_at = asText(value.occurredAt).trim();
    return payload;
  }

  function comparableSnapshot(snapshot) {
    return JSON.stringify(buildEventPayload(snapshot));
  }

  function createEventEditor(options) {
    let storeId = options?.storeId ? String(options.storeId) : null;
    let generation = 0;
    let selectionGeneration = 0;
    let requestGeneration = 0;
    let selectedArchiveId = null;
    let selectedEventId = null;
    let focus = null;
    const drafts = new Map();
    const personDrafts = new Map();
    const conflicts = new Map();
    const management = new Map();
    const submitting = new Set();

    function key(archiveId, eventId) {
      return `${storeId || ""}:${String(archiveId)}:${String(eventId)}`;
    }

    function personKey(archiveId, eventId, action, mentionId) {
      return `${key(archiveId, eventId)}:${String(action)}:${String(mentionId || "new")}`;
    }

    function clear() {
      drafts.clear();
      personDrafts.clear();
      conflicts.clear();
      management.clear();
      submitting.clear();
      selectedArchiveId = null;
      selectedEventId = null;
      focus = null;
      selectionGeneration += 1;
      requestGeneration += 1;
    }

    return {
      get storeId() {
        return storeId;
      },
      get selectedArchiveId() {
        return selectedArchiveId;
      },
      get selectedEventId() {
        return selectedEventId;
      },
      setStoreId(nextStoreId) {
        const normalized = nextStoreId ? String(nextStoreId) : null;
        if (normalized === storeId) return;
        storeId = normalized;
        generation += 1;
        clear();
      },
      select(archiveId, eventId) {
        const nextArchiveId = archiveId ? String(archiveId) : null;
        const nextEventId = eventId ? String(eventId) : null;
        if (focus && (focus.archiveId !== nextArchiveId || focus.eventId !== nextEventId)) {
          focus = null;
        }
        if (nextArchiveId === selectedArchiveId && nextEventId === selectedEventId) return;
        selectedArchiveId = nextArchiveId;
        selectedEventId = nextEventId;
        selectionGeneration += 1;
      },
      setFocus(archiveId, eventId) {
        this.select(archiveId, eventId);
        focus = {
          storeId,
          archiveId: String(archiveId),
          eventId: String(eventId),
        };
      },
      consumeFocus() {
        const current = focus;
        focus = null;
        return current;
      },
      peekFocus() {
        return focus ? { ...focus } : null;
      },
      beginManagementRequest(archiveId) {
        requestGeneration += 1;
        return {
          storeId,
          archiveId: String(archiveId),
          generation,
          selectionGeneration,
          requestGeneration,
        };
      },
      isCurrentManagementRequest(token) {
        return Boolean(
          token
          && token.storeId === storeId
          && token.archiveId === selectedArchiveId
          && token.generation === generation
          && token.selectionGeneration === selectionGeneration
          && token.requestGeneration === requestGeneration
        );
      },
      publishManagement(token, value) {
        if (!this.isCurrentManagementRequest(token)) return false;
        management.set(token.archiveId, clone(value));
        return true;
      },
      setManagement(archiveId, value) {
        management.set(String(archiveId), clone(value));
      },
      getManagement(archiveId) {
        const value = management.get(String(archiveId));
        return value ? clone(value) : null;
      },
      startDraft(archiveId, event) {
        const draftKey = key(archiveId, event.id);
        const current = drafts.get(draftKey);
        if (current && current.revision === asText(event.revision)) return clone(current);
        const snapshot = createEventSnapshot(event);
        if (current && comparableSnapshot(current.snapshot) !== comparableSnapshot(current.original)) {
          current.latestEvent = clone(event);
          conflicts.set(draftKey, { latest: { event: clone(event) }, reason: "newer_revision" });
          return clone(current);
        }
        const draft = {
          archiveId: String(archiveId),
          eventId: String(event.id),
          revision: asText(event.revision),
          original: snapshot,
          snapshot: clone(snapshot),
        };
        drafts.set(draftKey, draft);
        conflicts.delete(draftKey);
        return clone(draft);
      },
      updateDraft(archiveId, eventId, patch) {
        const draftKey = key(archiveId, eventId);
        const draft = drafts.get(draftKey);
        if (!draft) return null;
        draft.snapshot = { ...draft.snapshot, ...clone(patch) };
        return clone(draft);
      },
      setDraftSnapshot(archiveId, eventId, snapshot) {
        const draftKey = key(archiveId, eventId);
        const draft = drafts.get(draftKey);
        if (!draft) return null;
        draft.snapshot = clone(snapshot);
        return clone(draft);
      },
      getDraft(archiveId, eventId) {
        const draft = drafts.get(key(archiveId, eventId));
        return draft ? clone(draft) : null;
      },
      clearDraft(archiveId, eventId) {
        const draftKey = key(archiveId, eventId);
        drafts.delete(draftKey);
        conflicts.delete(draftKey);
      },
      rebaseDraft(archiveId, event) {
        const draftKey = key(archiveId, event.id);
        const draft = drafts.get(draftKey);
        if (!draft) return this.startDraft(archiveId, event);
        draft.revision = asText(event.revision);
        draft.original = createEventSnapshot(event);
        draft.latestEvent = clone(event);
        conflicts.delete(draftKey);
        return clone(draft);
      },
      isDirty(archiveId, eventId) {
        const draft = drafts.get(key(archiveId, eventId));
        return Boolean(
          draft
          && comparableSnapshot(draft.snapshot) !== comparableSnapshot(draft.original)
        );
      },
      setConflict(archiveId, eventId, value) {
        conflicts.set(key(archiveId, eventId), clone(value));
      },
      getConflict(archiveId, eventId) {
        const value = conflicts.get(key(archiveId, eventId));
        return value ? clone(value) : null;
      },
      clearConflict(archiveId, eventId) {
        conflicts.delete(key(archiveId, eventId));
      },
      setPersonDraft(archiveId, eventId, action, mentionId, value) {
        personDrafts.set(personKey(archiveId, eventId, action, mentionId), clone(value));
      },
      getPersonDraft(archiveId, eventId, action, mentionId) {
        const value = personDrafts.get(personKey(archiveId, eventId, action, mentionId));
        return value ? clone(value) : null;
      },
      clearPersonDraft(archiveId, eventId, action, mentionId) {
        personDrafts.delete(personKey(archiveId, eventId, action, mentionId));
      },
      beginSubmit(actionKey) {
        const value = String(actionKey);
        if (submitting.has(value)) return false;
        submitting.add(value);
        return true;
      },
      isSubmitting(actionKey) {
        return submitting.has(String(actionKey));
      },
      finishSubmit(actionKey) {
        submitting.delete(String(actionKey));
      },
      reset() {
        generation += 1;
        clear();
      },
    };
  }

  return {
    COPING_LABELS,
    IMPORTANCE_LABELS,
    MODE_LABELS,
    SCHEMA_CATEGORY_LABELS,
    SCHEMA_LABELS,
    SENSITIVITY_LABELS,
    buildEventPayload,
    createEventEditor,
    createEventSnapshot,
    labelText,
    labelsFromText,
  };
});
