(function (root, factory) {
  "use strict";
  const exported = factory();
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (root) Object.assign(root, exported);
})(typeof globalThis === "undefined" ? this : globalThis, function () {
  "use strict";

  const STATUS_LABELS = Object.freeze({
    ready: "待运行",
    confirmation_required: "等待一次确认",
    processing: "处理中",
    completed: "已完成",
    partial: "部分完成",
    blocked: "已阻断",
    failed: "失败",
    not_needed: "无需处理",
    local: "仅本机",
  });

  const REASON_LABELS = [
    ["policy_confirmation_required", "外发策略尚未确认"],
    ["policy_blocked", "当前外发策略不允许这类内容"],
    ["outbound_gateway_required", "外发通道未配置，未调用模型"],
    ["model_blocked", "模型当前不可用，未发送内容"],
    ["model_call_failed", "外部模型调用失败"],
    ["model_unavailable", "外部模型当前不可用"],
    ["offline", "外部模型当前离线，未发送内容"],
    ["unavailable", "外部模型当前不可用"],
    ["request_failed", "本次请求未完成，可重试未完成内容"],
    ["stale_operation", "本次处理已过期，已完成内容会保留"],
    ["原始记录外发策略未开启", "原始记录外发策略未开启"],
    ["创伤", "创伤相关内容不会进入普通外部模型"],
    ["AI资格", "不具备 AI 资格的内容不会参与外发"],
    ["资格", "不具备 AI 资格的内容不会参与外发"],
    ["外部模型策略尚未确认", "外发策略尚未确认"],
    ["模型使用开关未开启", "模型使用未开启"],
    ["外部模型网络开关当前关闭", "外部网络未开启"],
    ["创伤内容", "创伤相关内容不会进入普通外部模型"],
    ["拒绝", "已拒绝的内容不会参与外发"],
    ["停用", "已停用的内容不会参与外发"],
    ["不可召回", "不具备 AI 资格的内容不会参与外发"],
    ["不具备 AI 资格", "不具备 AI 资格的内容不会参与外发"],
    ["ineligible", "不具备 AI 资格的内容不会参与外发"],
    ["rejected", "已拒绝的内容不会参与外发"],
    ["retired", "已停用的内容不会参与外发"],
    ["trauma", "创伤相关内容不会进入普通外部模型"],
  ];

  const REDACTION_LABELS = Object.freeze({
    email: "邮箱",
    phone: "手机号",
    id_card: "身份证号",
    bank_card: "银行卡号",
    person_name: "人物姓名",
    raw_source_requested: "原始内容请求",
    structured_signature_only: "结构化摘要",
    no_raw_text_logged: "不保存外发正文",
  });

  function asObject(value) {
    return value && typeof value === "object" && !Array.isArray(value) ? value : {};
  }

  function asList(value) {
    return Array.isArray(value) ? value.filter(Boolean).map((item) => String(item)) : [];
  }

  function asCount(value) {
    const number = Number(value);
    return Number.isFinite(number) && number >= 0 ? Math.floor(number) : null;
  }

  function firstCount(...values) {
    for (const value of values) {
      const count = asCount(value);
      if (count !== null) return count;
    }
    return null;
  }

  function arrayCount(value) {
    return Array.isArray(value) ? value.length : null;
  }

  function resolveCounts(summary, options) {
    const input = asObject(summary);
    const overrides = asObject(options.counts);
    let completed = firstCount(
      overrides.completed,
      input.completed_count,
      input.completed_batch_count,
      input.completed_batches_count,
      arrayCount(input.completed_batches),
    );
    let failed = firstCount(
      overrides.failed,
      input.failed_count,
      input.failed_batch_count,
      input.failed_batches_count,
      arrayCount(input.failed_batches),
    );
    let pending = firstCount(
      overrides.pending,
      input.pending_count,
      input.pending_batch_count,
      input.unprocessed_count,
      input.remaining_count,
      arrayCount(input.pending_batches),
      arrayCount(input.unprocessed_batches),
    );
    const total = firstCount(
      overrides.total,
      input.total_count,
      input.total_batches,
      input.batch_count,
    );

    completed = completed ?? 0;
    failed = failed ?? 0;
    pending = pending ?? 0;
    const resolvedTotal = total ?? completed + failed + pending;
    if (total !== null && !Object.prototype.hasOwnProperty.call(overrides, "pending")) {
      pending = Math.max(0, resolvedTotal - completed - failed);
    }
    return { completed, failed, pending, total: resolvedTotal };
  }

  function normalizeReason(reason) {
    const value = String(reason || "").trim();
    if (!value) return "";
    const match = REASON_LABELS.find(([key]) => value.includes(key));
    return match ? match[1] : value;
  }

  function normalizeReasons(summary, policy, options) {
    const input = asObject(summary);
    const fallback = asObject(policy);
    const explicit = [
      ...asList(input.blocked_reasons),
      ...asList(input.reasons),
      ...asList(input.blocked_reason),
      ...asList(options.blockedReasons),
      ...asList(fallback.blocked_reasons),
      ...(input.error_code ? [input.error_code] : []),
    ];
    return [...new Set(explicit.map(normalizeReason).filter(Boolean))];
  }

  function normalizeRedactions(summary, policy) {
    const input = asObject(summary);
    const fallback = asObject(policy);
    const explicitLocal = input.processing_mode === "local"
      || input.status === "local"
      || input.embedding_status === "local";
    const usesExternal = !explicitLocal && (
      input.processing_mode === "external"
      || fallback.processing_mode === "external"
      || fallback.external_enabled === true
    );
    const values = usesExternal
      ? (input.redactions?.length ? input.redactions : fallback.mandatory_redactions)
      : [];
    return [...new Set(asList(values).map((item) => REDACTION_LABELS[item] || item))];
  }

  function normalizeRawStatus(summary, policy, options) {
    const input = asObject(summary);
    const fallback = asObject(policy);
    return String(
      input.status
        || input.model_status
        || input.embedding_status
        || options.phase
        || (fallback.confirmation_required ? "confirmation_required" : "")
        || (fallback.external_enabled && fallback.acknowledged ? "ready" : "local"),
    ).toLowerCase();
  }

  function resolveStatus(summary, policy, options, counts, reasons) {
    const raw = normalizeRawStatus(summary, policy, options);
    if (["processing", "running", "prepared"].includes(raw)) return "processing";
    if (["partial", "partially_completed", "partial_success"].includes(raw)) return "partial";
    if (["failed", "error"].includes(raw)) {
      return counts.completed && (counts.failed || counts.pending) ? "partial" : "failed";
    }
    if (["blocked", "policy_blocked", "model_blocked", "offline", "unavailable"].includes(raw)) return "blocked";
    if (["not_needed", "not_started"].includes(raw)) return "not_needed";
    if (["local", "preview_only"].includes(raw)) return "local";
    if (["completed", "succeeded", "success"].includes(raw)) {
      return counts.failed || counts.pending ? "partial" : "completed";
    }
    if (raw === "confirmation_required" || policy.confirmation_required) return "confirmation_required";
    if (reasons.length) return "blocked";
    if (["ready", "external"].includes(raw)) return "ready";
    if (raw === "local" || !policy.external_enabled) return "local";
    return "ready";
  }

  function processingModeLabel(summary, policy, status) {
    const input = asObject(summary);
    const mode = input.processing_mode || policy.processing_mode;
    if (status === "confirmation_required") return "需要一次确认";
    if (mode === "local" || status === "local") return "本机处理 · 不外发";
    if (mode === "external" || (policy.external_enabled && status !== "local")) return "外部模型 · 默认脱敏";
    return "本机处理 · 不外发";
  }

  function createOutboundStatusViewModel(summary, fallbackPolicy, options = {}) {
    const input = asObject(summary);
    const policy = asObject(fallbackPolicy);
    const counts = resolveCounts(input, options);
    const reasons = normalizeReasons(input, policy, options);
    const status = resolveStatus(input, policy, options, counts, reasons);
    const provider = String(input.provider || policy.provider || "当前服务商");
    const model = String(input.model || policy.model || "当前模型");
    const redactions = normalizeRedactions(input, policy);
    const operationId = String(
      input.operation_id || input.embedding_operation_id || options.operationId || "",
    ).trim();
    return {
      status,
      statusLabel: STATUS_LABELS[status] || STATUS_LABELS.ready,
      provider,
      model,
      modeLabel: processingModeLabel(input, policy, status),
      redactions,
      reasons,
      counts,
      operationId,
      hasCounts: counts.total > 0 || counts.completed > 0 || counts.failed > 0 || counts.pending > 0,
    };
  }

  function formatOutboundStatusLine(viewModel) {
    const view = asObject(viewModel);
    const parts = [
      `${view.provider || "当前服务商"} / ${view.model || "当前模型"}`,
      view.modeLabel || "本机处理 · 不外发",
    ];
    return parts.join(" · ");
  }

  return {
    createOutboundStatusViewModel,
    formatOutboundStatusLine,
    normalizeReason,
  };
});
