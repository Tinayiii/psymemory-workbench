(function (root, factory) {
  "use strict";
  const exported = factory();
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (root) root.UnderstandingUpdate = exported;
})(typeof globalThis === "undefined" ? this : globalThis, function () {
  "use strict";

  const STEP_DEFINITIONS = Object.freeze([
    { taskKind: "pattern_discovery", label: "关联与候选", shortLabel: "关联" },
    { taskKind: "pattern_reconciliation", label: "规律", shortLabel: "规律" },
    { taskKind: "answer_aggregation", label: "回答", shortLabel: "回答" },
    { taskKind: "profile_synthesis", label: "画像", shortLabel: "画像" },
  ]);
  const L2_STEP_DEFINITIONS = Object.freeze([
    { taskKind: "pattern_discovery", label: "跨事件关联与候选", shortLabel: "关联" },
    { taskKind: "pattern_reconciliation", label: "跨事件模式与信念", shortLabel: "模式与信念" },
    { taskKind: "answer_aggregation", label: "跨事件人生回答", shortLabel: "人生回答" },
  ]);

  const PROJECTION_ORDER = Object.freeze(["graph", "answers", "profile", "resources", "review"]);
  const ACTIVE_OPERATION_STATUSES = Object.freeze(["queued", "running", "cancel_requested"]);
  const PROJECTIONS_BY_STEP = Object.freeze({
    pattern_discovery: ["graph", "review"],
    pattern_reconciliation: ["graph", "review"],
    answer_aggregation: ["answers", "review"],
    profile_synthesis: ["profile", "review"],
  });

  function positiveCount(summary, keys) {
    return keys.reduce((total, key) => total + Math.max(0, Number(summary?.[key] || 0)), 0);
  }

  function reviewCount(taskKind, summary) {
    const explicitReviewCount = Math.max(0, Number(summary?.review_count || 0));
    if (taskKind === "pattern_discovery") return explicitReviewCount;
    return Math.max(
      explicitReviewCount,
      Math.max(0, Number(summary?.created_count || 0)),
      Math.max(0, Number(summary?.material_change_count || 0)),
    );
  }

  function completedLabel(taskKind, summary) {
    const refreshed = positiveCount(summary, ["evidence_refreshed_count"]);
    const insufficient = positiveCount(summary, ["insufficient_evidence_count"]);
    const updated = positiveCount(summary, ["updated_count"]);
    if (taskKind === "pattern_reconciliation" && refreshed) return `保留确认 ${refreshed} 条`;
    if (insufficient) return `证据不足 ${insufficient} 条`;
    if (["answer_aggregation", "profile_synthesis"].includes(taskKind) && (refreshed || updated)) {
      return `已刷新 ${Math.max(refreshed, updated)} 条`;
    }
    return "已完成";
  }

  function normalizeStep(definition, source, fromOperation) {
    const summary = source?.output_summary || {};
    const rawStatus = String(source?.status || "unaffected");
    const requirementIds = Array.isArray(source?.requirement_ids) ? source.requirement_ids : [];
    let state = "unaffected";
    let statusLabel = "未受影响";

    if (["pending", "queued", "interrupted"].includes(rawStatus)) {
      state = "pending";
      statusLabel = fromOperation ? "仍待更新" : "待更新";
    } else if (rawStatus === "running") {
      state = "running";
      statusLabel = "运行中";
    } else if (rawStatus === "cancel_requested") {
      state = "running";
      statusLabel = "正在停止";
    } else if (rawStatus === "cancelled") {
      state = "cancelled";
      statusLabel = "已停止";
    } else if (["failed", "stale"].includes(rawStatus)) {
      state = "failed";
      statusLabel = "失败";
    } else if (rawStatus === "skipped") {
      state = requirementIds.length ? "pending" : "unaffected";
      statusLabel = requirementIds.length ? "仍待更新" : "未受影响";
    } else if (rawStatus === "succeeded") {
      const pendingReview = reviewCount(definition.taskKind, summary);
      if (pendingReview) {
        state = "review";
        statusLabel = definition.taskKind === "pattern_discovery"
          ? `新候选 ${pendingReview} 条待判断`
          : `待判断 ${pendingReview} 条`;
      } else if (summary.outcome === "no_change" || summary.reason === "insufficient_input") {
        state = "no_update";
        statusLabel = summary.reason === "insufficient_input"
          && ["answer_aggregation", "profile_synthesis"].includes(definition.taskKind)
          ? "无足够输入"
          : "无需更新";
      } else {
        state = "completed";
        statusLabel = completedLabel(definition.taskKind, summary);
      }
    }

    return {
      ...definition,
      state,
      statusLabel,
      pendingCount: Number(source?.pending_count || 0),
      outputSummary: summary,
      errorCode: source?.error_code || null,
      errorMessage: source?.error_message || null,
    };
  }

  function operationOverall(operation, status, error, confirming, actionKind) {
    if (error) return "failed";
    const operationStatus = String(operation?.status || "");
    if (actionKind === "cancel" || operationStatus === "cancel_requested") return "stopping";
    if (confirming && ACTIVE_OPERATION_STATUSES.includes(operationStatus)) return "confirming";
    if (["queued", "running"].includes(operationStatus)) return "running";
    if (operationStatus === "cancelled") return "cancelled";
    if (operationStatus === "superseded") return "superseded";
    if (operationStatus === "noop" || (!operation && status?.up_to_date)) return "up_to_date";
    if (operationStatus === "partially_succeeded") return "partial";
    if (operationStatus === "interrupted") return "interrupted";
    if (operationStatus === "failed") return "failed";
    if (operationStatus === "succeeded") return "succeeded";
    if (status && !status.up_to_date) return "pending";
    return "idle";
  }

  function isOperationActive(operation) {
    return ACTIVE_OPERATION_STATUSES.includes(String(operation?.status || ""));
  }

  function operationActions(operation) {
    const actions = operation?.available_actions;
    return actions && typeof actions === "object" ? actions : {};
  }

  function isOperationTrackable(operation) {
    if (!operation || typeof operation !== "object") return false;
    if (isOperationActive(operation)) return true;
    const actions = operationActions(operation);
    return Boolean(actions.continue || actions.cancel || operation.superseded_by_operation_id);
  }

  function effectiveOperation(operation, status) {
    const persisted = status?.active_operation || status?.recoverable_operation || null;
    if (!operation) return persisted;
    if (persisted && String(persisted.id || "") !== String(operation.id || "")) {
      const replacesPersisted = String(operation.replaces_operation_id || "") === String(persisted.id || "");
      if (replacesPersisted) return operation;
      const linkedReplacement = String(persisted.replaces_operation_id || "") === String(operation.id || "");
      if (linkedReplacement || !isOperationTrackable(operation)) return persisted;
    }
    const operationStatus = String(operation?.status || "");
    const supersededByPendingStatus = Boolean(
      status
      && !status.up_to_date
      && ["noop", "succeeded"].includes(operationStatus),
    );
    return supersededByPendingStatus ? null : operation;
  }

  function pendingSummary(steps) {
    const labels = steps.filter((step) => step.state === "pending").map((step) => step.shortLabel);
    if (!labels.length) return "有受影响的理解待更新";
    const joined = labels.length === 1
      ? labels[0]
      : `${labels.slice(0, -1).join("、")}和${labels.at(-1)}`;
    return `${joined}待更新`;
  }

  function terminalSummary(overall, steps, operation) {
    if (operation?.replaces_operation_id && ["running", "confirming", "succeeded"].includes(overall)) {
      return "内容已变化，已按最新内容继续更新";
    }
    if (overall === "up_to_date") return "理解已是最新";
    if (overall === "confirming") return "正在确认上次更新状态";
    if (overall === "running") return "正在更新受影响的理解";
    if (overall === "stopping") return "正在停止更新";
    if (overall === "cancelled") return "已停止，已完成内容已保留";
    if (overall === "interrupted") return "上次更新中断，已完成内容已保留";
    if (overall === "superseded") {
      return operation?.superseded_by_operation_id
        ? "内容已变化，正在读取最新更新范围"
        : "内容已变化，可按当前内容更新";
    }
    if (overall === "pending") return pendingSummary(steps);
    if (overall === "succeeded") {
      return steps.some((step) => step.state === "review")
        ? "更新完成，有新内容待判断"
        : "受影响的理解已更新";
    }
    if (overall === "partial") return "部分内容已完成，其余内容可继续";
    if (overall === "failed") {
      if (operationActions(operation).continue) return "上次更新中断，已完成内容已保留";
      const parts = steps.flatMap((step) => {
        if (["completed", "no_update", "review"].includes(step.state)) return [`${step.shortLabel}已完成`];
        if (step.state === "failed") return [`${step.shortLabel}失败`];
        if (step.state === "pending") return [`${step.shortLabel}仍待更新`];
        return [];
      });
      return parts.length ? parts.join("，") : "更新未全部完成，成功结果已保留";
    }
    return "正在读取更新状态";
  }

  function primaryActionFor(overall, operation, status, actionKind) {
    const actions = operationActions(operation);
    const actionBusy = Boolean(actionKind);
    if (actions.continue) {
      return {
        action: "continue",
        label: actionKind === "retry" ? "正在继续…" : "继续更新",
        disabled: actionBusy,
        busy: actionKind === "retry",
      };
    }

    const canStartCurrent = Boolean(status && !status.up_to_date)
      && !isOperationActive(operation)
      && !actions.cancel;
    if (canStartCurrent) {
      return {
        action: "start",
        label: overall === "superseded" ? "按当前内容更新" : "更新受影响的理解",
        disabled: actionBusy,
        busy: false,
      };
    }

    if (["running", "confirming", "stopping"].includes(overall)) {
      return { action: null, label: "正在更新…", disabled: true, busy: true };
    }
    if (overall === "up_to_date") {
      return { action: null, label: "理解已是最新", disabled: true, busy: false };
    }
    if (overall === "succeeded") {
      return { action: null, label: "更新完成", disabled: true, busy: false };
    }
    return { action: null, label: "更新受影响的理解", disabled: true, busy: false };
  }

  function cancelActionFor(operation, actionKind) {
    const actions = operationActions(operation);
    const stopping = actionKind === "cancel" || String(operation?.status || "") === "cancel_requested";
    return {
      visible: Boolean(actions.cancel || stopping),
      label: stopping ? "正在停止…" : "停止更新",
      disabled: stopping || Boolean(actionKind),
      busy: stopping,
    };
  }

  function createUnderstandingUpdateView(input) {
    const source = input || {};
    const operation = effectiveOperation(source.operation || null, source.status || null);
    const status = source.status || null;
    const actionKind = source.actionKind || null;
    const operationSteps = new Map(
      (operation?.subtasks || []).map((step) => [String(step.task_kind || ""), step]),
    );
    const statusSteps = new Map(
      (status?.steps || []).map((step) => [String(step.task_kind || ""), step]),
    );
    const definitions = source.scope === "l2" ? L2_STEP_DEFINITIONS : STEP_DEFINITIONS;
    const steps = definitions.map((definition) => normalizeStep(
      definition,
      operationSteps.get(definition.taskKind) || statusSteps.get(definition.taskKind),
      operationSteps.size > 0,
    ));
    const overall = operationOverall(
      operation,
      status,
      source.error,
      Boolean(source.confirming),
      actionKind,
    );
    const primaryAction = primaryActionFor(overall, operation, status, actionKind);
    const cancelAction = cancelActionFor(operation, actionKind);
    return {
      overall,
      summary: terminalSummary(overall, steps, operation),
      pendingCount: Number(status?.pending_requirement_count || 0),
      steps,
      hasReviewResults: steps.some((step) => step.state === "review"),
      primaryAction,
      cancelAction,
      actionHelper: cancelAction.visible ? "停止后，已完成内容会保留" : "",
      button: {
        label: primaryAction.label,
        disabled: primaryAction.disabled,
        busy: primaryAction.busy,
      },
      error: source.error || null,
      operation,
    };
  }

  function mergeSubtask(operation, payload) {
    const current = Array.isArray(operation?.subtasks) ? operation.subtasks : [];
    const matches = (item) => Boolean(
      payload?.id && item?.id && String(item.id) === String(payload.id)
      || payload?.task_kind && item?.task_kind && String(item.task_kind) === String(payload.task_kind),
    );
    const found = current.some(matches);
    const subtasks = found
      ? current.map((item) => matches(item) ? { ...item, ...payload } : item)
      : [...current, payload];
    return { ...operation, subtasks };
  }

  function applyUnderstandingUpdateEvent(currentOperation, eventName, payload) {
    const current = currentOperation && typeof currentOperation === "object"
      ? currentOperation
      : { subtasks: [] };
    if (["operation_planned", "operation_completed"].includes(eventName)) {
      return { ...current, ...(payload || {}) };
    }
    if (["step_started", "step_completed"].includes(eventName)) {
      return {
        ...mergeSubtask(current, payload || {}),
        status: eventName === "step_started" ? "running" : current.status,
      };
    }
    return current;
  }

  function affectedProjectionKeys(operation) {
    const affected = new Set();
    (operation?.subtasks || []).forEach((step) => {
      if (step?.status !== "succeeded" || !(step.requirement_ids || []).length) return;
      (PROJECTIONS_BY_STEP[step.task_kind] || []).forEach((key) => affected.add(key));
    });
    return PROJECTION_ORDER.filter((key) => affected.has(key));
  }

  return {
    STEP_DEFINITIONS,
    L2_STEP_DEFINITIONS,
    affectedProjectionKeys,
    applyUnderstandingUpdateEvent,
    createUnderstandingUpdateView,
    isOperationActive,
    isOperationTrackable,
  };
});
