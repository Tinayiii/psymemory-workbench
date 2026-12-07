(function (root, factory) {
  "use strict";
  const exported = factory();
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (root) root.WorkbenchReview = exported;
})(typeof globalThis === "undefined" ? this : globalThis, function () {
  "use strict";

  function isEventResourceCandidate(insight) {
    return insight?.payload_kind === "resource"
      && insight?.metadata?.candidate_source === "event_resource_candidates";
  }

  function insightSourceEventIds(insight) {
    return [...new Set([
      ...(insight?.source_event_ids || []),
      ...(insight?.metadata?.evidence_event_ids || []),
    ].filter(Boolean))];
  }

  function insightDecisionStage(insight) {
    if (isEventResourceCandidate(insight)) return "resource";
    if (["pattern", "edge", "user_profile_field"].includes(insight?.payload_kind)) {
      return "pattern";
    }
    return insightSourceEventIds(insight).length >= 2 ? "pattern" : "event";
  }

  function isEventInsightCandidate(insight) {
    return ["meaning", "emotion_chain"].includes(insight?.payload_kind)
      && insightDecisionStage(insight) === "event";
  }

  function textValue(value) {
    return String(value || "").trim();
  }

  function splitLegacyInsightContent(content) {
    const text = textValue(content);
    const targetMarkers = [
      "想请你确认：",
      "想请你确认:",
      "请你确认：",
      "请你确认:",
      "需要你确认：",
      "需要你确认:",
      "这更像是一条待你确认的理解：",
      "这更像是一条待你确认的理解:",
    ];
    let beforeTarget = text;
    let context = "";
    let target = text;
    for (const marker of targetMarkers) {
      const index = text.lastIndexOf(marker);
      if (index === -1) continue;
      beforeTarget = text.slice(0, index).trim();
      target = text.slice(index + marker.length).trim() || text;
      break;
    }
    for (const marker of ["依据：", "依据:"]) {
      const index = beforeTarget.lastIndexOf(marker);
      if (index === -1) continue;
      context = beforeTarget.slice(index + marker.length).trim();
      break;
    }
    return { context, target };
  }

  function insightPresentation(insight, fallbackTarget = "", fallbackObservation = "") {
    const metadata = insight?.metadata || {};
    const legacy = splitLegacyInsightContent(insight?.content);
    return {
      observation: textValue(metadata.why_it_might_fit)
        || textValue(metadata.display_summary)
        || textValue(legacy.context)
        || textValue(fallbackObservation)
        || "系统根据这次事件提出了一条待核对的理解。",
      decisionTarget: textValue(metadata.proposal)
        || textValue(metadata.confirmation_question)
        || textValue(legacy.target)
        || textValue(fallbackTarget)
        || "这条候选理解需要你的判断。",
    };
  }

  function insightCorrectionDraft(insight, savedDraft = "", hasSavedDraft = false) {
    if (hasSavedDraft) return String(savedDraft || "");
    return isEventInsightCandidate(insight)
      ? insightPresentation(insight).decisionTarget
      : "";
  }

  function insightActionConfig(insight) {
    if (isEventResourceCandidate(insight)) {
      return {
        primary: "确认这项资源候选",
        helper: "确认后进入资源对象确认流程；不会自动表示资源有效。",
        explicit: false,
      };
    }
    if (insight?.payload_kind === "user_profile_field") {
      return {
        primary: "保存到关于我的理解",
        helper: "保存后仍可修改或撤回。",
        explicit: false,
      };
    }
    const isPattern = insightDecisionStage(insight) === "pattern";
    const eligible = Boolean(insight?.metadata?.eligible_for_pattern_memory);
    if (isPattern && eligible) {
      return {
        primary: "确认这是反复出现的模式",
        helper: "确认后会创建长期模式记忆，并保留支持与反向证据。",
        explicit: false,
      };
    }
    if (isPattern) {
      const positive = Number(insight?.metadata?.positive_evidence_count || 0);
      const counter = Number(insight?.metadata?.counterevidence_count || 0);
      return {
        primary: "确认这些经历有关联",
        helper: "当前只会确认事件关联，不会创建长期模式记忆。",
        explicit: positive >= 2 && counter < positive,
      };
    }
    if (isEventInsightCandidate(insight)) {
      return {
        primary: "贴近",
        helper: "只补充到对应事件，不会变成长期结论。",
        explicit: false,
      };
    }
    return {
      primary: "确认这次理解",
      helper: "这条内容会保留为可复核的候选理解。",
      explicit: false,
    };
  }

  function profileCandidateReviewState(insight) {
    const sourceChanged = insight?.payload_kind === "user_profile_field"
      && insight?.candidate_status === "source_changed";
    return {
      sourceChanged,
      changedEventIds: [...new Set(
        (Array.isArray(insight?.changed_event_ids) ? insight.changed_event_ids : [])
          .map((value) => String(value || "").trim())
          .filter(Boolean),
      )],
      statusLabel: sourceChanged ? "来源已变化" : "",
      message: sourceChanged
        ? "形成这条候选时使用的经历已经变化。请按当前内容重新生成，再继续判断。"
        : "",
    };
  }

  const RESOURCE_EFFECT_FIELDS = [
    "effect_decision",
    "effect_context",
    "effect_evidence_text",
  ];

  function normalizeResourceEffectDecision(value) {
    const normalized = String(value || "").trim().toLowerCase();
    if (["effective", "ineffective"].includes(normalized)) return normalized;
    if (normalized === "有效") return "effective";
    if (["无效", "副作用"].includes(normalized)) return "ineffective";
    return "";
  }

  function normalizeResourceEffectContext(value) {
    if (value == null) return "";
    if (typeof value === "string") return value.trim();
    try { return JSON.stringify(value); } catch { return String(value).trim(); }
  }

  function normalizeResourceEffectValues(values) {
    const current = values || {};
    return {
      effect_decision: normalizeResourceEffectDecision(current.effect_decision),
      effect_context: normalizeResourceEffectContext(current.effect_context),
      effect_evidence_text: String(current.effect_evidence_text || "").trim(),
    };
  }

  function normalizeResourceEffectProposal(metadata) {
    const source = metadata || {};
    const explicitlyCleared = source.effect_review_requested === false;
    const values = normalizeResourceEffectValues(explicitlyCleared ? {} : source);
    const complete = Boolean(values.effect_decision && values.effect_context);
    return {
      values,
      complete,
      hasAny: RESOURCE_EFFECT_FIELDS.some((field) => Boolean(values[field])),
      savedDraft: source.effect_review_requested === true,
    };
  }

  function resourceEffectHelperState(values) {
    const current = normalizeResourceEffectValues(values);
    const hasAny = RESOURCE_EFFECT_FIELDS.some((field) => Boolean(current[field]));
    const missingFields = [];
    if (hasAny && !current.effect_decision) missingFields.push("effect_decision");
    if (hasAny && !current.effect_context) missingFields.push("effect_context");
    return {
      complete: Boolean(current.effect_decision && current.effect_context),
      hasAny,
      missingFields,
      message: "依据可以不填。普通确认时，判断或情境不完整的效果不会保存，也不会影响资源使用；你主动编辑的内容会保留。",
    };
  }

  function buildResourceCandidatePayload(options) {
    const config = options || {};
    const action = String(config.action || "").trim();
    const metadata = config.metadata || {};
    const values = normalizeResourceEffectValues(config.values);
    const initialValues = normalizeResourceEffectValues(config.initialValues);
    const declaredDirtyFields = Array.isArray(config.dirtyFields)
      ? new Set(config.dirtyFields)
      : null;
    const dirtyFields = new Set(
      RESOURCE_EFFECT_FIELDS.filter((field) => (
        values[field] !== initialValues[field]
        && (!declaredDirtyFields || declaredDirtyFields.has(field))
      )),
    );
    const hasAny = RESOURCE_EFFECT_FIELDS.some((field) => Boolean(values[field]));
    const complete = Boolean(values.effect_decision && values.effect_context);
    const explicitOptOut = config.explicitOptOut === true || (
      dirtyFields.has("effect_decision")
      && Boolean(initialValues.effect_decision)
      && !values.effect_decision
    ) || (
      !hasAny
      && dirtyFields.size > 0
      && metadata.effect_review_requested === true
    );
    if (explicitOptOut) return { effect_review_requested: false };
    if (complete) return { ...values };
    if (
      action === "correct"
      && hasAny
      && (dirtyFields.size > 0 || metadata.effect_review_requested === true)
    ) {
      return {
        effect_review_requested: true,
        ...values,
      };
    }
    return {};
  }

  function buildInsightReviewPayload(options) {
    const config = options || {};
    const insight = config.insight || {};
    const action = String(config.action || "").trim();
    const payload = {
      user_id: String(config.userId || ""),
      store_id: String(config.storeId || ""),
      action,
      idempotency_key: String(config.idempotencyKey || ""),
      expected_updated_at: String(insight.updated_at || ""),
    };
    if (["confirm", "correct"].includes(action)) {
      payload.user_explicit_repeated_pattern = Boolean(config.explicitPattern);
      const portEvidenceToken = String(config.portEvidenceToken || "").trim();
      if (portEvidenceToken) payload.port_evidence_token = portEvidenceToken;
      Object.assign(payload, config.resourcePayload || {});
      if (insight.payload_kind === "user_profile_field") {
        const sourceIds = insight.metadata?.source_memory_ids;
        const evidenceIds = insight.metadata?.evidence_event_ids;
        if (Array.isArray(sourceIds)) payload.source_memory_ids = [...sourceIds];
        if (Array.isArray(evidenceIds)) payload.evidence_event_ids = [...evidenceIds];
      }
    }
    if (action === "correct") {
      const editedClaim = String(config.editedClaim || "").trim();
      if (editedClaim || !isEventResourceCandidate(insight)) {
        payload.feedback_text = editedClaim;
        payload.edited_claim = editedClaim;
      }
    }
    return payload;
  }

  function shouldRefreshPortEvidence(error) {
    return ["evidence_snapshot_expired", "no_longer_available"].includes(
      String(error?.code || "")
    );
  }

  function shouldRefreshProfileCandidate(error) {
    return String(error?.code || "") === "profile_evidence_stale";
  }

  return {
    buildResourceCandidatePayload,
    buildInsightReviewPayload,
    insightActionConfig,
    insightCorrectionDraft,
    insightDecisionStage,
    insightPresentation,
    insightSourceEventIds,
    isEventResourceCandidate,
    isEventInsightCandidate,
    normalizeResourceEffectProposal,
    profileCandidateReviewState,
    resourceEffectHelperState,
    shouldRefreshProfileCandidate,
    shouldRefreshPortEvidence,
  };
});
