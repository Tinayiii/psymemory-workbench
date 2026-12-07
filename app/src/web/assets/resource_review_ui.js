(function (root, factory) {
  "use strict";
  const exported = factory();
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (root) root.ResourceReviewUI = exported;
})(typeof globalThis === "undefined" ? this : globalThis, function () {
  "use strict";

  const CHOICE_LANGUAGE = /是否|是不是|还是|或者|或是|或|选择|二选一/;

  function buildResourceQuestion(name) {
    return `你在需要支持的时候，还愿意借助「${name || "这个资源"}」吗？`;
  }

  function questionHasChoiceLanguage(question) {
    const copy = String(question || "").replace(/「[^」]*」/g, "");
    return CHOICE_LANGUAGE.test(copy);
  }

  function createResourceSelectionState(items, initialId) {
    const ids = (items || []).map((item) => item?.id).filter(Boolean);
    let selectedId = ids.includes(initialId) ? initialId : (ids[0] || null);
    return {
      getSelectedId() {
        return selectedId;
      },
      select(id) {
        if (!ids.includes(id)) return false;
        selectedId = id;
        return true;
      },
    };
  }

  function createResourceReviewState() {
    const expandedEvidence = new Set();
    return {
      isEvidenceExpanded(key) {
        return expandedEvidence.has(String(key));
      },
      setEvidenceExpanded(key, expanded) {
        const normalized = String(key);
        if (expanded) expandedEvidence.add(normalized);
        else expandedEvidence.delete(normalized);
        return expandedEvidence.has(normalized);
      },
      clear() {
        expandedEvidence.clear();
      },
    };
  }

  function makeElement(document, tagName, className, text) {
    const element = document.createElement(tagName);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  function candidateEvidence(insight) {
    const metadata = insight?.metadata || {};
    if (Array.isArray(metadata.resource_evidence) && metadata.resource_evidence.length) {
      return metadata.resource_evidence.map((item, index) => ({
        id: item.source_event_id || insight.source_event_ids?.[index] || "",
        text: item.evidence_text || "",
      }));
    }
    return metadata.evidence_text ? [{
      id: metadata.source_event_id || insight.source_event_ids?.[0] || "",
      text: metadata.evidence_text,
    }] : [];
  }

  function safeDomId(value) {
    return String(value || "resource").replace(/[^a-zA-Z0-9_-]+/g, "-");
  }

  function createEvidenceDisclosure(document, insight, evidence, eventItem, index, options) {
    const wrapper = makeElement(document, "div", "resource-review-evidence");
    const key = `${insight.id}:${evidence.id || index}`;
    const baseId = `resource-evidence-${safeDomId(insight.id)}-${index}`;
    const button = makeElement(document, "button", "resource-review-evidence-summary");
    button.type = "button";
    button.id = `${baseId}-trigger`;
    button.setAttribute("aria-controls", `${baseId}-region`);
    const heading = makeElement(document, "span", "resource-review-evidence-heading");
    const title = makeElement(
      document,
      "strong",
      "",
      eventItem?.label || `经历 ${index + 1}`,
    );
    const date = makeElement(
      document,
      "small",
      "",
      eventItem?.event ? options.getEventDate(eventItem.event) : "展开查看原文",
    );
    heading.append(title, date);
    const marker = makeElement(document, "span", "resource-review-disclosure-marker material-icon");
    marker.setAttribute("aria-hidden", "true");
    button.append(heading, marker);

    const body = makeElement(document, "div", "resource-review-evidence-body");
    body.id = `${baseId}-region`;
    body.setAttribute("role", "region");
    body.setAttribute("aria-labelledby", button.id);
    const quote = makeElement(document, "blockquote", "", evidence.text || "暂无原文摘录");
    body.append(quote);
    const eventId = evidence.id || eventItem?.id;
    if (eventId && options.onOpenEvent) {
      const open = makeElement(document, "button", "secondary-button", "查看事件详情");
      open.type = "button";
      open.addEventListener("click", () => options.onOpenEvent(eventId));
      body.append(open);
    }
    const syncExpanded = (expanded) => {
      button.setAttribute("aria-expanded", String(expanded));
      body.hidden = !expanded;
    };
    syncExpanded(options.state.isEvidenceExpanded(key));
    button.addEventListener("click", () => {
      const expanded = options.state.setEvidenceExpanded(
        key,
        button.getAttribute("aria-expanded") !== "true",
      );
      syncExpanded(expanded);
    });
    wrapper.append(button, body);
    return wrapper;
  }

  function createReviewActions(document) {
    const actions = makeElement(document, "div", "decision-control resource-review-actions");
    actions.dataset.reviewMode = "browse";
    [
      ["confirm", "decision-button yes", "收录资源"],
      ["edit", "decision-button edit", "修正"],
      ["reject", "decision-button no", "暂不收录"],
      ["defer", "decision-button later", "稍后处理"],
    ].forEach(([action, className, label]) => {
      const button = makeElement(document, "button", className, label);
      button.type = "button";
      button.dataset.reviewAction = action;
      actions.append(button);
    });
    return actions;
  }

  function createEditor(document) {
    const editor = makeElement(document, "div", "feedback-box resource-structured-editor");
    editor.setAttribute("role", "dialog");
    editor.setAttribute("aria-label", "修正资源候选");
    const textarea = makeElement(document, "textarea");
    textarea.hidden = true;
    const actions = makeElement(document, "div", "feedback-actions");
    const save = makeElement(document, "button", "submit-decision", "保存修正并确认");
    save.type = "button";
    const cancel = makeElement(document, "button", "secondary-button cancel-insight-edit", "取消");
    cancel.type = "button";
    actions.append(save, cancel);
    editor.append(textarea, actions);
    return editor;
  }

  const RESOURCE_TYPE_VALUES = [
    "person",
    "activity",
    "place",
    "phrase",
    "object",
    "routine",
    "body_action",
    "value",
    "memory",
    "music",
    "sound",
    "video",
  ];

  function appendResourceReviewControls(document, container, insight, options) {
    if (!options.reviewModule.isEventResourceCandidate(insight)) return null;
    const metadata = insight.metadata || {};
    const effectProposal = options.reviewModule.normalizeResourceEffectProposal(metadata);
    const section = makeElement(document, "section", "resource-review-controls");
    const heading = makeElement(document, "div", "resource-review-heading");
    const title = makeElement(document, "strong", "", "确认资源对象");
    const hint = makeElement(document, "span");
    const missingLabels = {
      name: "名称",
      resource_type: "类型",
      source_event_id: "来源事件",
      source_event_id_active: "有效来源事件",
      evidence_text: "原文证据",
      effect_decision: "效果判断",
      effect_context: "效果情境",
    };
    const missing = (metadata.missing_fields || [])
      .map((field) => missingLabels[field] || field)
      .filter(Boolean);
    hint.textContent = missing.length
      ? `还缺少：${missing.join("、")}。补齐后再确认对象。`
      : "先补齐最小信息，再明确选择关联已有资源或新建。";
    heading.append(title, hint);

    const fields = makeElement(document, "div", "resource-review-fields");
    const rememberInitialValue = (control) => {
      control.dataset.resourceInitialValue = control.value || "";
      return control;
    };
    const makeLabel = (labelText, control) => {
      const label = document.createElement("label");
      label.append(document.createTextNode(labelText), control);
      return label;
    };
    const addField = (labelText, tagName, field, config = {}) => {
      const control = document.createElement(tagName);
      Object.assign(control, config);
      control.dataset.resourceField = field;
      rememberInitialValue(control);
      fields.append(makeLabel(labelText, control));
      return control;
    };

    addField("资源名称", "input", "name", {
      type: "text",
      maxLength: 200,
      value: metadata.name || "",
      placeholder: "例如：散步、给朋友发消息",
    });

    const type = document.createElement("select");
    type.dataset.resourceField = "resource_type";
    const emptyType = makeElement(document, "option", "", "请选择资源类型");
    emptyType.value = "";
    type.append(emptyType);
    RESOURCE_TYPE_VALUES.forEach((value) => {
      const option = makeElement(document, "option", "", options.typeLabel(value));
      option.value = value;
      option.selected = value === metadata.resource_type;
      type.append(option);
    });
    type.value = metadata.resource_type || "";
    rememberInitialValue(type);
    fields.append(makeLabel("资源类型", type));

    const sourceEventIds = options.getSourceEventIds(insight);
    const source = document.createElement(sourceEventIds.length ? "select" : "input");
    source.dataset.resourceField = "source_event_id";
    if (sourceEventIds.length) {
      const placeholder = makeElement(document, "option", "", "请选择证据事件");
      placeholder.value = "";
      source.append(placeholder);
      const eventMap = new Map((options.getEvents() || []).map((event) => [event.id, event]));
      sourceEventIds.forEach((eventId) => {
        const event = eventMap.get(eventId);
        const option = makeElement(document, "option", "", event?.title || event?.summary || eventId);
        option.value = eventId;
        option.selected = eventId === (
          metadata.source_event_id || (sourceEventIds.length === 1 ? sourceEventIds[0] : "")
        );
        source.append(option);
      });
      source.value = metadata.source_event_id || (sourceEventIds.length === 1 ? sourceEventIds[0] : "");
    } else {
      source.type = "text";
      source.maxLength = 120;
      source.placeholder = "候选暂时没有可用的证据事件";
      source.value = metadata.source_event_id || "";
    }
    rememberInitialValue(source);
    fields.append(makeLabel("来源事件", source));

    addField("原文证据", "textarea", "evidence_text", {
      maxLength: 800,
      value: metadata.evidence_text || "",
      placeholder: "摘录这次事件中明确提到资源的原文",
    });
    addField("使用情境（可选）", "input", "usage_condition_details", {
      type: "text",
      maxLength: 800,
      value: metadata.usage_condition_details || metadata.effect_context || "",
      placeholder: "可选：在什么情境下会使用",
    });
    addField("观察到的作用（可选）", "input", "effect", {
      type: "text",
      maxLength: 800,
      value: metadata.effect || metadata.observed_effect || "",
      placeholder: "可选：原文观察到的作用",
    });

    const effectDecision = document.createElement("select");
    effectDecision.dataset.resourceField = "effect_decision";
    [
      ["", "本次暂不记录效果"],
      ["effective", "本次有效"],
      ["ineffective", "本次无效或有副作用"],
    ].forEach(([value, labelText]) => {
      const option = makeElement(document, "option", "", labelText);
      option.value = value;
      option.selected = value === effectProposal.values.effect_decision;
      effectDecision.append(option);
    });
    effectDecision.value = effectProposal.values.effect_decision;
    rememberInitialValue(effectDecision);
    effectDecision.addEventListener("change", () => {
      effectDecision.dataset.resourceExplicitOptOut = (
        !effectDecision.value && Boolean(effectDecision.dataset.resourceInitialValue)
      ) ? "true" : "false";
    });
    fields.append(makeLabel("本次效果（可选）", effectDecision));
    addField("效果情境", "input", "effect_context", {
      type: "text",
      maxLength: 500,
      value: effectProposal.values.effect_context,
      placeholder: "记录效果时必填，例如工作汇报前、睡前",
    });
    addField("效果依据（选填）", "textarea", "effect_evidence_text", {
      maxLength: 2000,
      value: effectProposal.values.effect_evidence_text,
      placeholder: "选填：支持本次效果判断的原文或补充说明",
    });
    const effectHelper = makeElement(
      document,
      "p",
      "resource-effect-helper",
      options.reviewModule.resourceEffectHelperState(effectProposal.values).message,
    );
    const details = document.createElement("details");
    details.append(makeElement(document, "summary", "", "调整资源信息或补充本次效果"), heading, fields, effectHelper);
    section.append(details);

    const matches = Array.isArray(metadata.resource_matches) ? metadata.resource_matches : [];
    const choice = makeElement(document, "fieldset", "resource-selection");
    choice.append(makeElement(document, "legend", "", "保存到哪里"));
    const selectedAction = metadata.resource_action || "";
    const addChoice = (value, labelText, checked = false) => {
      const label = makeElement(document, "label", "resource-choice");
      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = `resource-action-${insight.id}`;
      radio.value = value;
      radio.dataset.resourceAction = value;
      radio.checked = checked;
      radio.dataset.resourceInitialChecked = checked ? "true" : "false";
      label.append(radio, document.createTextNode(labelText));
      choice.append(label);
      radio.addEventListener("change", () => choice.classList.remove("needs-choice"));
    };
    matches.forEach((match) => addChoice(
      `link_existing:${match.id}`,
      `关联已有：${match.name}（${match.match_kind === "exact" ? "名称一致" : "名称相近"}）`,
      selectedAction === "link_existing" && metadata.resource_id === match.id,
    ));
    addChoice("create_new", "存为新的资源", selectedAction === "create_new" || (
      metadata.resource_policy_version === 2 && !matches.length
    ));
    choice.hidden = metadata.resource_policy_version === 2 && !matches.length;
    choice.append(makeElement(
      document,
      "p",
      "resource-selection-hint",
      matches.length
        ? "名称相同或相近只用于提示，不会自动合并；请明确选择。"
        : "目前没有已收录的同类资源，可以存为新的资源。",
    ));
    section.append(choice);
    const anchor = container.querySelector(".decision-control")
      || container.querySelector(".graph-decision-actions");
    if (anchor) anchor.before(section);
    else container.append(section);
    return section;
  }

  function captureResourceReviewDraft(container) {
    const fields = {};
    container.querySelectorAll("[data-resource-field]").forEach((control) => {
      fields[control.dataset.resourceField] = control.value || "";
    });
    return {
      fields,
      action: container.querySelector("input[data-resource-action]:checked")?.value || "",
      explicitEffectOptOut: container.querySelector('[data-resource-field="effect_decision"]')
        ?.dataset.resourceExplicitOptOut === "true",
    };
  }

  function restoreResourceReviewDraft(container, draft) {
    if (!draft || typeof draft !== "object") return;
    Object.entries(draft.fields || {}).forEach(([field, value]) => {
      const control = container.querySelector(`[data-resource-field="${field}"]`);
      if (control) control.value = String(value ?? "");
    });
    container.querySelectorAll("input[data-resource-action]").forEach((control) => {
      control.checked = control.value === draft.action;
    });
    const effectDecision = container.querySelector('[data-resource-field="effect_decision"]');
    if (effectDecision) {
      effectDecision.dataset.resourceExplicitOptOut = draft.explicitEffectOptOut ? "true" : "false";
    }
  }

  function bindResourceReviewDraft(container, insight, reviewState) {
    restoreResourceReviewDraft(container, reviewState.resourceDraftsByInsight.get(insight.id));
    const persist = () => {
      reviewState.resourceDraftsByInsight.set(insight.id, captureResourceReviewDraft(container));
    };
    container.querySelectorAll("[data-resource-field], input[data-resource-action]").forEach((control) => {
      control.addEventListener("input", persist);
      control.addEventListener("change", persist);
    });
  }

  function resetResourceReviewControls(container) {
    container.querySelectorAll("[data-resource-field]").forEach((control) => {
      control.value = control.dataset.resourceInitialValue || "";
      if (control.dataset.resourceField === "effect_decision") {
        control.dataset.resourceExplicitOptOut = "false";
      }
    });
    container.querySelectorAll("input[data-resource-action]").forEach((control) => {
      control.checked = control.dataset.resourceInitialChecked === "true";
    });
    container.querySelector(".resource-selection")?.classList.remove("needs-choice");
  }

  function setResourceReviewEditing(container, editing) {
    const details = container.querySelector(".resource-review-controls details");
    if (details) details.open = editing;
    container.querySelectorAll("[data-resource-field]").forEach((control) => {
      control.disabled = !editing;
    });
  }

  function resourceReviewPayload(container, insight, action, reviewModule) {
    if (!reviewModule.isEventResourceCandidate(insight)) return {};
    const metadata = insight.metadata || {};
    const value = (field) => container.querySelector(`[data-resource-field="${field}"]`)?.value?.trim() || "";
    const selected = container.querySelector("input[data-resource-action]:checked")?.value || "";
    const payload = {
      resource_name: value("name"),
      resource_type: value("resource_type"),
      source_event_id: value("source_event_id"),
      evidence_text: value("evidence_text"),
    };
    if (selected.startsWith("link_existing:")) {
      payload.resource_action = "link_existing";
      payload.resource_id = selected.slice("link_existing:".length);
    } else if (selected === "create_new") {
      payload.resource_action = "create_new";
    }
    ["usage_condition_details", "effect"].forEach((field) => {
      const current = value(field);
      if (current) payload[field] = current;
    });
    const effectControls = Object.fromEntries(
      ["effect_decision", "effect_context", "effect_evidence_text"].map((field) => [
        field,
        container.querySelector(`[data-resource-field="${field}"]`),
      ]),
    );
    const values = Object.fromEntries(
      Object.entries(effectControls).map(([field, control]) => [field, control?.value?.trim() || ""]),
    );
    const initialValues = Object.fromEntries(
      Object.entries(effectControls).map(([field, control]) => [field, control?.dataset.resourceInitialValue || ""]),
    );
    const dirtyFields = Object.keys(values).filter((field) => values[field] !== initialValues[field]);
    if (metadata.resource_policy_version === 2 && action === "confirm") {
      payload.effect_review_requested = false;
      return payload;
    }
    Object.assign(payload, reviewModule.buildResourceCandidatePayload({
      action,
      values,
      initialValues,
      dirtyFields,
      explicitOptOut: effectControls.effect_decision?.dataset.resourceExplicitOptOut === "true",
      metadata,
    }));
    return payload;
  }

  function setReviewBusy(container, busy) {
    if (!container) return;
    container.dataset.reviewBusy = busy ? "true" : "false";
    container.setAttribute("aria-busy", busy ? "true" : "false");
    container.querySelectorAll("button, input, select, textarea").forEach((control) => {
      if (busy) {
        if (!("reviewDisabledBeforeBusy" in control.dataset)) {
          control.dataset.reviewDisabledBeforeBusy = control.disabled ? "true" : "false";
        }
        control.disabled = true;
      } else if ("reviewDisabledBeforeBusy" in control.dataset) {
        control.disabled = control.dataset.reviewDisabledBeforeBusy === "true";
        delete control.dataset.reviewDisabledBeforeBusy;
      }
    });
  }

  function createResourceReviewSubmission(options) {
    const config = options || {};
    let inFlight = null;

    function submit(action, context = {}) {
      if (inFlight) return inFlight;
      config.setBusy?.(true);
      const request = Promise.resolve()
        .then(() => config.request(action, context))
        .then(async (result) => {
          await config.onResult?.(result, action, context);
          return result;
        })
        .catch(async (error) => {
          await config.onError?.(error, action, context);
          return null;
        })
        .finally(() => {
          config.setBusy?.(false);
          if (inFlight === request) inFlight = null;
        });
      inFlight = request;
      return request;
    }

    return { submit };
  }

  function bindResourceReviewActions(container, handlers) {
    const config = handlers || {};
    const bind = (selector, listener) => {
      const control = container.querySelector(selector);
      control?.addEventListener("click", listener);
      return control;
    };
    bind('[data-review-action="confirm"]', () => config.submit?.("confirm"));
    bind('[data-review-action="reject"]', () => config.submit?.("reject"));
    bind('[data-review-action="defer"]', () => config.submit?.("defer"));
    bind('[data-review-action="edit"]', () => config.edit?.());
    bind(".submit-decision", () => config.submit?.("correct"));
    bind(".cancel-insight-edit", () => config.cancel?.());
  }

  function attachResourceGroupToken(payload, insight) {
    const token = insight?.metadata?.resource_group_token;
    if (token) payload.resource_group_token = token;
    return payload;
  }

  async function requestResourceReview(options) {
    const config = options || {};
    const resourcePayload = ["confirm", "correct"].includes(config.action) && config.container
      ? resourceReviewPayload(config.container, config.insight, config.action, config.reviewModule)
      : {};
    const payload = config.reviewModule.buildInsightReviewPayload({
      userId: config.userId,
      storeId: config.storeId,
      insight: config.insight,
      action: config.action,
      editedClaim: config.editedClaim || "",
      explicitPattern: Boolean(config.explicitPattern),
      resourcePayload,
      idempotencyKey: config.idempotencyKey,
      portEvidenceToken: config.portEvidenceToken || "",
    });
    attachResourceGroupToken(payload, config.insight);
    return config.api(`/api/insights/${encodeURIComponent(config.insight.id)}/review`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  function createResourceReviewWorkflow(options) {
    const config = options || {};
    const reviewState = config.reviewState || {};
    const insight = config.insight;
    const shouldRefresh = (result) => result?.outcome === "needs_input"
      || !(result?.outcome === "replayed" && result?.insight?.status === "editing");
    const submission = createResourceReviewSubmission({
      setBusy: (busy) => setReviewBusy(config.container, busy),
      request: config.request,
      onResult: async (result, action, context) => {
        const completed = ["confirm", "correct", "reject"].includes(action)
          && result?.outcome !== "needs_input"
          && !(result?.outcome === "replayed" && result?.insight?.status === "editing");
        if (completed) {
          reviewState.draftsByInsight?.delete(insight.id);
          reviewState.resourceDraftsByInsight?.delete(insight.id);
          reviewState.editingInsightIds?.delete(insight.id);
        }
        config.showToast?.(config.resultMessage?.(result, action) || "");
        if (action === "defer" || shouldRefresh(result)) {
          await config.refresh?.({ result, action, context });
        }
      },
      onError: async (error, action, context) => {
        if (["revision_conflict", "cursor_stale"].includes(error?.code)) {
          try {
            await config.refreshStale?.({ error, action, context });
            config.showToast?.("证据经历已变化，已重新读取；请重新核对");
          } catch (refreshError) {
            config.showError?.(refreshError);
          }
          return;
        }
        config.showError?.(error);
      },
    });
    return {
      submit: submission.submit,
      bind(handlers = {}) {
        bindResourceReviewActions(config.container, {
          submit: (action) => submission.submit(action, {
            editedClaim: action === "correct" ? handlers.editedClaim?.() || "" : "",
          }),
          edit: handlers.edit,
          cancel: handlers.cancel,
        });
      },
    };
  }

  function createResourceReviewEntry(options) {
    const config = options || {};
    return createResourceReviewWorkflow({
      ...config,
      request: async (action, context) => {
        const requestOptions = await config.prepareRequest?.(action, context) || {};
        const result = await requestResourceReview({
          ...requestOptions,
          api: config.api,
          reviewModule: config.reviewModule,
          insight: config.insight,
          container: config.container,
          action,
          editedClaim: context.editedClaim || "",
        });
        requestOptions.onSuccess?.(result);
        return result;
      },
    });
  }

  function createDetail(document, insight, options) {
    const metadata = insight.metadata || {};
    const article = makeElement(document, "article", "resource-review-sheet");
    article.dataset.insightId = insight.id;
    article.dataset.insightStage = "resource";
    const header = makeElement(document, "header", "resource-review-sheet-header");
    const meta = makeElement(document, "p", "resource-review-sheet-meta");
    meta.textContent = `${options.typeLabel(metadata.resource_type)} · ${metadata.usage_event_count || 1} 次经历`;
    const title = makeElement(document, "h2", "", metadata.name || "资源线索");
    const proposedQuestion = options.getQuestion(insight) || buildResourceQuestion(metadata.name);
    const question = makeElement(
      document,
      "p",
      "resource-review-question",
      questionHasChoiceLanguage(proposedQuestion)
        ? buildResourceQuestion(metadata.name)
        : proposedQuestion,
    );
    header.append(meta, title, question);
    article.append(header);

    const explanationText = options.getExplanation?.(insight);
    if (explanationText) {
      const explanation = makeElement(document, "section", "resource-review-explanation");
      explanation.append(
        makeElement(document, "h3", "", "为什么会出现在这里"),
        makeElement(document, "p", "", explanationText),
      );
      article.append(explanation);
    }

    const evidence = candidateEvidence(insight);
    const events = options.getEvents?.(insight) || [];
    const eventById = new Map(events.map((item) => [item.id, item]));
    const evidenceSection = makeElement(document, "section", "resource-review-evidence-section");
    evidenceSection.append(makeElement(document, "h3", "", "对应经历"));
    if (metadata.reconsideration_reason) {
      evidenceSection.append(makeElement(
        document,
        "p",
        "resource-review-reconsideration",
        `证据发生了变化：${metadata.reconsideration_reason}`,
      ));
    }
    if (evidence.length) {
      evidence.forEach((item, index) => {
        const eventItem = eventById.get(item.id) || events[index];
        evidenceSection.append(createEvidenceDisclosure(
          document,
          insight,
          item,
          eventItem,
          index,
          options,
        ));
      });
    } else {
      evidenceSection.append(makeElement(
        document,
        "p",
        "resource-review-evidence-empty",
        "这条候选暂时没有可展示的原文摘录，请先修正证据再收录。",
      ));
    }
    article.append(evidenceSection, createReviewActions(document), createEditor(document));
    options.mountControls?.(article, insight);
    return article;
  }

  function createResourceReviewSkeleton(document) {
    const workspace = makeElement(document, "div", "resource-review-workspace resource-review-skeleton");
    workspace.setAttribute("aria-busy", "true");
    workspace.setAttribute("aria-label", "正在读取资源候选");
    const list = makeElement(document, "div", "resource-review-list");
    const heading = makeElement(document, "div", "resource-review-list-heading");
    heading.append(
      makeElement(document, "span", "resource-review-skeleton-line resource-review-skeleton-line-short"),
      makeElement(document, "span", "resource-review-skeleton-line"),
    );
    list.append(heading);
    for (let index = 0; index < 3; index += 1) {
      list.append(makeElement(document, "div", "resource-review-skeleton-item"));
    }
    const panel = makeElement(document, "div", "resource-review-panel");
    const sheet = makeElement(document, "div", "resource-review-sheet");
    sheet.append(
      makeElement(document, "span", "resource-review-skeleton-line resource-review-skeleton-line-short"),
      makeElement(document, "span", "resource-review-skeleton-line resource-review-skeleton-line-title"),
      makeElement(document, "span", "resource-review-skeleton-line"),
      makeElement(document, "span", "resource-review-skeleton-line"),
      makeElement(document, "span", "resource-review-skeleton-block"),
    );
    panel.append(sheet);
    workspace.append(list, panel);
    return workspace;
  }

  function createResourceReviewUI(options) {
    const document = options.document;
    const items = Array.isArray(options.items) ? options.items : [];
    const selection = createResourceSelectionState(items, options.selectedId);
    const state = options.state || createResourceReviewState();
    const workspace = makeElement(document, "div", "resource-review-workspace");
    const list = makeElement(document, "nav", "resource-review-list");
    list.setAttribute("aria-label", "待核对的资源");
    const total = Number.isFinite(Number(options.total)) ? Number(options.total) : items.length;
    const listHeading = makeElement(document, "div", "resource-review-list-heading");
    listHeading.append(
      makeElement(document, "span", "resource-review-list-count", `${items.length} 条已加载 · 共 ${total} 条`),
      makeElement(document, "p", "resource-review-list-destination", options.destination || "收录后会进入关于我的理解。"),
    );
    list.append(listHeading);
    const panel = makeElement(document, "section", "resource-review-panel");
    panel.setAttribute("aria-label", "当前资源核对详情");
    const cards = new Map();
    const buttons = new Map();

    const select = (id, notify = true) => {
      if (!selection.select(id)) return;
      const selectedId = selection.getSelectedId();
      for (const [key, card] of cards) card.hidden = key !== selectedId;
      for (const [key, button] of buttons) {
        const active = key === selectedId;
        button.classList.toggle("active", active);
        button.setAttribute("aria-current", active ? "true" : "false");
      }
      if (notify) options.onSelect?.(selectedId);
    };

    items.forEach((insight) => {
      const metadata = insight.metadata || {};
      const button = makeElement(document, "button", "resource-review-list-item");
      button.type = "button";
      button.append(
        makeElement(document, "strong", "", metadata.name || "资源线索"),
        makeElement(
          document,
          "span",
          "",
          `${options.typeLabel(metadata.resource_type)} · ${metadata.usage_event_count || 1} 次经历`,
        ),
      );
      button.addEventListener("click", () => select(insight.id));
      list.append(button);
      buttons.set(insight.id, button);
      const card = createDetail(document, insight, { ...options, state });
      cards.set(insight.id, card);
      panel.append(card);
    });
    const selectedId = selection.getSelectedId();
    if (selectedId) select(selectedId, false);
    workspace.append(list, panel);
    options.onSelect?.(selectedId);
    return workspace;
  }

  return {
    appendResourceReviewControls,
    attachResourceGroupToken,
    bindResourceReviewActions,
    buildResourceQuestion,
    bindResourceReviewDraft,
    captureResourceReviewDraft,
    createResourceReviewSkeleton,
    createResourceReviewEntry,
    createResourceReviewSubmission,
    createResourceReviewState,
    createResourceReviewWorkflow,
    createResourceReviewUI,
    createResourceSelectionState,
    questionHasChoiceLanguage,
    requestResourceReview,
    resetResourceReviewControls,
    resourceReviewPayload,
    restoreResourceReviewDraft,
    setResourceReviewEditing,
    setReviewBusy,
  };
});
