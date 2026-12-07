const USER_ID = window.psyWorkbenchHost?.userId || "local-user";
const workbenchSession = window.createWorkbenchSession({ storeId: null });
if (!window.createPersonCardController) {
  throw new Error("人物卡状态模块加载失败");
}
const bindGuardedPersonNavigation = window.bindGuardedPersonNavigation;
const bindApplicationNavigation = window.bindApplicationNavigation;
if (
  typeof bindGuardedPersonNavigation !== "function"
  || typeof bindApplicationNavigation !== "function"
) {
  throw new Error("人物卡导航模块加载失败");
}
const personCardController = window.createPersonCardController({
  valuesFromPerson: personCardPayloadFromPerson,
  requestLeaveDecision: askPersonCardLeave,
  saveCard: savePersonCardFromController,
  onChange: syncPersonCardControllerView,
});
const understandingUpdate = window.UnderstandingUpdate;
if (!understandingUpdate?.createUnderstandingUpdateView) {
  throw new Error("理解更新状态模块加载失败");
}
const UNDERSTANDING_UPDATE_POLL_INTERVAL_MS = 750;
const UNDERSTANDING_UPDATE_POLL_FAILURE_LIMIT = 3;
const workbenchReview = window.WorkbenchReview;
if (!workbenchReview?.buildInsightReviewPayload) {
  throw new Error("审核队列行为模块加载失败");
}
const resourceReviewWorkbench = window.ResourceReviewUI;
if (
  !resourceReviewWorkbench?.createResourceReviewUI
  || !resourceReviewWorkbench?.createResourceReviewSkeleton
  || !resourceReviewWorkbench?.createResourceReviewState
  || !resourceReviewWorkbench?.createResourceReviewEntry
  || !resourceReviewWorkbench?.appendResourceReviewControls
  || !resourceReviewWorkbench?.createResourceReviewWorkflow
  || !resourceReviewWorkbench?.requestResourceReview
  || !resourceReviewWorkbench?.resourceReviewPayload
  || !resourceReviewWorkbench?.setReviewBusy
) {
  throw new Error("资源核对界面模块加载失败");
}
const resourceReviewUiState = resourceReviewWorkbench.createResourceReviewState();
let dashboard = null;
let memoryStoreBusy = false;
let answersData = { answers: [] };
let resourcesData = { resources: [] };
let profileData = { profile: null, sections: {}, pending_candidates: [] };
let selectedProfileSection = workbenchSession.getUnderstandingState().profileSection;
let graphData = { nodes: [], edges: [] };
let graphFilter = "all";
let graphSourceFilter = "all";
let graphSourceFilters = new Set(["all"]);
let graphSourceSearch = "";
let graphLayerFilters = new Set(["all"]);
let graphReviewFilters = new Set(["all"]);
let graphExpansion = null;
let graphExpansionNodeId = null;
let graphExpansionLoading = false;
let graphPatternPanelCollapsed = window.matchMedia("(max-width: 1280px)").matches;
let graphPatternPanelUserToggled = false;
let selectedGraphNodeId = null;
let eventJourneyOrigin = null;
let eventJourneyStack = [];
let selectedGraphEdgeId = null;
let selectedPatternClusterId = null;
let selectedClusterEventId = null;
let selectedClusterPairId = null;
let hoveredGraphNodeId = null;
let graphManualPositions = {};
let graphDragState = null;
let graphPanState = null;
let graphRenderFrame = null;
let graphViewport = { scale: 1, x: 0, y: 0 };
let selectedImportFile = null;
let extractionStreamState = null;
let extractionDraftId = null;
let timelineSearchQuery = "";
let timelineSearchTimer = null;
let archiveSearchTimer = null;
let personSearchQuery = "";
let insightQueueStage = workbenchSession.state.review.stage;
let reviewEntryPending = false;
let personDraft = null;
let personDraftDirty = false;
let peopleDirectory = null;
let showIgnoredPeople = false;
let selectedPersonId = null;
let selectedPersonDraftId = null;
let personReviewTab = "people";
let personSurface = "list";
let personMobileDetailOpen = false;
let identityMobileDetailOpen = false;
let personReviewBucket = "all";
let personReviewSearch = "";
let identityEventContextId = null;
let identityReviewData = null;
let selectedIdentityCandidateId = null;
let selectedIdentityCandidateIds = new Set();
let identityReviewRequestSerial = 0;
let identityReviewLoadedPages = 1;
let identityActionBusy = false;
let identityUndoState = null;
let personManagementData = null;
let personManagementLoadingId = null;
let personManagementError = null;
let personManagementErrorPersonId = null;
let personReassignmentBusyMentionId = null;
let personMergeDraft = null;
let personMergePreviewBusy = false;
let personMergeCommitBusy = false;
let personMergeConflict = null;
let peopleArchiveData = null;
let rejectedReviewArchiveData = [];
let stoppedUnderstandingArchiveData = [];
let peopleArchiveLoading = false;
let peopleArchiveError = null;
let archiveRestoreBusyCandidateId = null;
const archiveRestoreCommandIds = new Map();
const archiveReviewRestoreBusyKeys = new Set();
const archiveReviewRestoreCommandIds = workbenchSession.state.review.restoreCommandIds;
const stoppedUnderstandingRestoreBusyKeys = new Set();
const stoppedUnderstandingRestoreCommandIds = new Map();
let simulationRules = null;
let simulationLastResult = null;
let simulationHistory = [];
let simulationTurns = [];
let simulationTraceTab = "memory";
let simulationRuleTimer = null;
let simulationResultDigest = null;
let simulationResultStale = false;
let simulationEventQuery = "";
let lastProfileFocus = null;
let lastAnswerAggregationSummary = null;
let lastProfileOutboundSummary = null;
let lastExtractionOutboundSummary = null;
let lastEmbeddingOutboundSummary = null;
let lastSimulationOutboundSummary = null;
let profileEditing = false;
let profileEditingSnapshot = null;
let answerEditingState = null;
let lastGraphFocus = null;

const sourceArchive = window.SourceArchive.createSourceArchive();
const eventEditor = window.EventEditor?.createEventEditor({ storeId: null });
if (!eventEditor) {
  throw new Error("事件编辑状态模块加载失败");
}
const memoryPortWorkbench = window.MemoryPortWorkbench?.createController({
  userId: USER_ID,
  session: workbenchSession,
  getStoreId: () => workbenchSession.storeId,
  ensureStore: ensureWorkbenchStore,
  showError: (error) => showApiError(error, "Memory Port 请求失败"),
});
if (!memoryPortWorkbench) {
  throw new Error("Memory Port 工作台模块加载失败");
}
const sourceArchiveKnownPeople = new Map();
const createChoiceFilter = window.WorkbenchComponents?.createChoiceFilter;
if (typeof createChoiceFilter !== "function") {
  throw new Error("图谱筛选组件加载失败");
}
const createGraphFilterState = window.GraphFilterState?.createGraphFilterState;
const buildGraphProjectionRequest = window.GraphFilterState?.buildGraphProjectionRequest;
if (typeof createGraphFilterState !== "function" || typeof buildGraphProjectionRequest !== "function") {
  throw new Error("图谱筛选状态模块加载失败");
}
const createGraphFilterUI = window.GraphFilterUI?.createGraphFilterUI;
if (typeof createGraphFilterUI !== "function") {
  throw new Error("图谱筛选交互模块加载失败");
}

const GRAPH_FILTER_OPTIONS = Object.freeze({
  layer: [
    { value: "all", label: "全部层级" },
    { value: "source_archive", label: "原始档案" },
    { value: "L1", label: "L1 事件 / 候选" },
    { value: "L2", label: "L2 长期记忆" },
    { value: "L3", label: "L3 用户画像" },
  ],
  review: [
    { value: "all", label: "全部状态" },
    { value: "pending", label: "待审核" },
    { value: "confirmed", label: "已确认" },
    { value: "rejected", label: "已拒绝" },
    { value: "retired", label: "已停用" },
  ],
});

const graphFilterControls = {
  source: {
    label: "来源",
    control: '[data-graph-filter-control="source"]',
    trigger: "#graph-source-filter-trigger",
    popover: "#graph-source-filter-popover",
    search: "#graph-source-search",
    options: "#graph-source-filter-options",
  },
  layer: {
    label: "层级",
    control: '[data-graph-filter-control="layer"]',
    trigger: "#graph-layer-filter-trigger",
    popover: "#graph-layer-filter-popover",
    search: "#graph-layer-filter-search",
    options: "#graph-layer-filter-options",
  },
  review: {
    label: "审核",
    control: '[data-graph-filter-control="review"]',
    trigger: "#graph-review-filter-trigger",
    popover: "#graph-review-filter-popover",
    search: "#graph-review-filter-search",
    options: "#graph-review-filter-options",
  },
};

const graphFilterState = createGraphFilterState({
  createChoiceFilter,
  layerOptions: GRAPH_FILTER_OPTIONS.layer.slice(1),
  reviewOptions: GRAPH_FILTER_OPTIONS.review.slice(1),
});

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const createPagedListController = window.createPagedListController;
const createPagedListRegistry = window.createPagedListRegistry;
const getPagedListPresentation = window.getPagedListPresentation;
const bindPagedListEntry = window.bindPagedListEntry;
const restorePagedListEntry = window.restorePagedListEntry;
const timelineView = window.TimelineView;
if (
  typeof createPagedListController !== "function"
  || typeof createPagedListRegistry !== "function"
  || typeof getPagedListPresentation !== "function"
  || typeof bindPagedListEntry !== "function"
  || typeof restorePagedListEntry !== "function"
  || typeof timelineView?.groupTimelineEvents !== "function"
) throw new Error("分页列表控制器加载失败");

function pagedScrollRoot() {
  return $(".workspace");
}

const fixedPagedListControllers = createPagedListRegistry({
  timeline: {
    getScrollRoot: pagedScrollRoot,
    loadPage: async ({ cursor, generation }) => {
      const params = new URLSearchParams({
        user_id: USER_ID, store_id: workbenchSession.storeId, limit: "30", q: timelineSearchQuery.trim(),
      });
      if (cursor) params.set("cursor", cursor);
      if (generation) params.set("generation", generation);
      return api(`/api/timeline?${params.toString()}`);
    },
    onChange: (state) => {
      workbenchSession.state.timeline = state;
      renderTimeline();
    },
    onStale: () => showToast("时间线已更新，已从最新内容重新读取"),
  },

  sourceArchive: {
    getScrollRoot: pagedScrollRoot,
    loadPage: async ({ cursor, generation }) => {
      const view = sourceArchive.getViewModel();
      const params = new URLSearchParams({
        user_id: USER_ID, store_id: workbenchSession.storeId, limit: "24",
        q: view.searchQuery.trim(), review_filter: view.reviewFilter,
        extraction_filter: view.extractionFilter,
      });
      if (cursor) params.set("cursor", cursor);
      if (generation) params.set("generation", generation);
      return api(`/api/source-archive?${params.toString()}`);
    },
    onChange: (state) => {
      workbenchSession.state.sourceArchive = state;
      syncSourceArchiveSnapshot();
    },
    onStale: () => showToast("原始档案已更新，已从最新内容重新读取"),
  },
});
const timelineController = fixedPagedListControllers.get("timeline");
const sourceArchiveController = fixedPagedListControllers.get("sourceArchive");

function syncReviewQueueController(stage, state) {
  const reviewState = workbenchSession.state.review;
  reviewState.itemsByStage.set(stage, state.items);
  reviewState.cursorByStage.set(stage, state.cursor);
  reviewState.generation = state.generation;
  const counts = state.pageMeta?.stage_counts;
  if (counts) {
    reviewState.stageCounts = {
      event: Number(counts.event || 0),
      resource: Number(counts.resource || 0),
      pattern: Number(counts.pattern || 0),
    };
  }
  if (["loading", "appending"].includes(state.status)) {
    reviewState.status = "loading";
    reviewState.loadingStages.add(stage);
    reviewState.errorByStage.delete(stage);
  } else {
    reviewState.loadingStages.delete(stage);
    if (state.status === "error") {
      reviewState.status = "error";
      reviewState.error = state.error;
      reviewState.errorByStage.set(stage, state.error?.message || "审核队列读取失败");
    } else if (["idle", "complete"].includes(state.status)) {
      reviewState.status = "ready";
      reviewState.error = null;
      reviewState.errorByStage.delete(stage);
    }
  }
  if (stage === insightQueueStage) renderInsights();
}

const reviewQueueControllers = createPagedListRegistry(new Map(["event", "resource", "pattern"].map((stage) => [
  stage,
  {
    getScrollRoot: pagedScrollRoot,
    loadPage: async ({ cursor, generation }) => {
      const params = new URLSearchParams({ user_id: USER_ID, stage, limit: "20" });
      if (cursor) params.set("cursor", cursor);
      if (generation) params.set("generation", generation);
      return api(`/api/review-queue?${params.toString()}`);
    },
    onChange: (state) => syncReviewQueueController(stage, state),
    onStale: () => showToast("审核队列已更新，已从第一页重新读取"),
  },
])));
function createMaterialIcon(codepoint) {
  const icon = document.createElement("span");
  icon.className = "material-icon";
  icon.setAttribute("aria-hidden", "true");
  icon.textContent = String.fromCodePoint(codepoint);
  return icon;
}

function createMaterialSymbol(codepoint) {
  const icon = document.createElement("span");
  icon.className = "material-symbol";
  icon.setAttribute("aria-hidden", "true");
  icon.textContent = String.fromCodePoint(codepoint);
  return icon;
}

function wrapSearchInput(input) {
  const wrapper = document.createElement("span");
  wrapper.className = "search-field";
  const icon = createMaterialIcon(0xe8b6);
  icon.classList.add("search-leading-icon");
  wrapper.append(icon, input);
  return wrapper;
}

const UNDERSTANDING_TYPES = ["profile", "answers", "resources"];
const UNDERSTANDING_TYPE_LABELS = {
  profile: "理解画像",
  answers: "回答",
  resources: "资源",
};

function normalizeUnderstandingType(type) {
  const normalized = String(type || "").trim();
  return UNDERSTANDING_TYPES.includes(normalized) ? normalized : "profile";
}

function understandingPanel(type) {
  return document.querySelector(`[data-understanding-panel="${normalizeUnderstandingType(type)}"]`);
}

function mountUnderstandingPanels() {
  const container = $("#understanding-type-panels");
  if (!container) return;
  ["answers", "resources"].forEach((type) => {
    const panel = document.getElementById(`view-${type}`);
    if (!panel) return;
    panel.classList.remove("view");
    panel.classList.add("understanding-type-panel");
    panel.dataset.understandingPanel = type;
    panel.hidden = true;
    container.append(panel);
  });
  renderUnderstandingTypeTabs();
}

function renderUnderstandingTypeTabs() {
  const currentType = normalizeUnderstandingType(workbenchSession.getUnderstandingState().type);
  $$('[data-understanding-type]').forEach((button) => {
    const active = button.dataset.understandingType === currentType;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", String(active));
    button.tabIndex = active ? 0 : -1;
  });
  UNDERSTANDING_TYPES.forEach((type) => {
    const panel = understandingPanel(type);
    if (panel) panel.hidden = type !== currentType;
  });
}

function renderUnderstandingQueryStatus(type) {
  const panel = understandingPanel(type);
  const record = workbenchSession.getUnderstandingQueryState(type);
  if (!panel || !record) return;
  let status = $("[data-understanding-query-status]", panel);
  if (!status) {
    status = document.createElement("div");
    status.dataset.understandingQueryStatus = normalizeUnderstandingType(type);
    status.className = "understanding-query-status";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    panel.prepend(status);
  }
  status.replaceChildren();
  status.classList.toggle("error", record.status === "error");
  if (record.status === "loading") {
    status.hidden = false;
    status.textContent = `正在读取${UNDERSTANDING_TYPE_LABELS[normalizeUnderstandingType(type)]}…`;
    return;
  }
  if (record.status === "stale") {
    status.hidden = false;
    const message = document.createElement("span");
    message.textContent = "内容已有变化，当前仍显示上次结果。";
    const refresh = document.createElement("button");
    refresh.type = "button";
    refresh.className = "text-button";
    refresh.textContent = "刷新";
    refresh.addEventListener("click", () => loadUnderstandingType(type, { force: true }));
    status.append(message, refresh);
    return;
  }
  if (record.status === "error") {
    status.hidden = false;
    const message = document.createElement("span");
    message.textContent = record.error?.message || "这一类内容读取失败";
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "text-button";
    retry.textContent = "重试读取";
    retry.addEventListener("click", () => loadUnderstandingType(type, { force: true }));
    status.append(message, retry);
    return;
  }
  status.hidden = true;
}

function applyUnderstandingQueryData(type, data) {
  const normalized = normalizeUnderstandingType(type);
  if (normalized === "profile") profileData = data || { profile: null, sections: {}, pending_candidates: [] };
  if (normalized === "answers") answersData = data || { answers: [] };
  if (normalized === "resources") resourcesData = data || { resources: [] };
  if (dashboard && normalized === "resources") dashboard.resources = resourcesData.resources || [];
}

function renderUnderstandingType(type) {
  const normalized = normalizeUnderstandingType(type);
  renderUnderstandingQueryStatus(normalized);
  if (normalized === "profile") renderProfile();
  if (normalized === "answers") renderAnswers();
  if (normalized === "resources") renderResources();
}

async function loadUnderstandingType(type, options = {}) {
  const normalized = normalizeUnderstandingType(type);
  const force = Boolean(options.force);
  const queryState = workbenchSession.getUnderstandingQueryState(normalized);
  if (!queryState) return false;
  if (!force && !workbenchSession.understandingQueryNeedsLoad(normalized)) {
    applyUnderstandingQueryData(normalized, queryState.data);
    renderUnderstandingType(normalized);
    return true;
  }
  const requestToken = workbenchSession.beginUnderstandingQuery(normalized);
  if (!requestToken) return false;
  renderUnderstandingQueryStatus(normalized);
  const endpoint = {
    profile: `/api/profile?user_id=${encodeURIComponent(USER_ID)}`,
    answers: `/api/answers?user_id=${encodeURIComponent(USER_ID)}`,
    resources: `/api/resources?user_id=${encodeURIComponent(USER_ID)}`,
  }[normalized];
  try {
    const data = await api(endpoint);
    if (!workbenchSession.isCurrentUnderstandingQuery(requestToken, normalized)) return false;
    if (!workbenchSession.publishUnderstandingQuery(normalized, requestToken, data)) return false;
    applyUnderstandingQueryData(normalized, data);
    renderUnderstandingType(normalized);
    return true;
  } catch (error) {
    if (!workbenchSession.isCurrentUnderstandingQuery(requestToken, normalized) || error?.stale) return false;
    workbenchSession.failUnderstandingQuery(normalized, requestToken, error);
    renderUnderstandingQueryStatus(normalized);
    return false;
  }
}

function currentUnderstandingUpdateView() {
  const state = workbenchSession.getUnderstandingUpdateState();
  return understandingUpdate.createUnderstandingUpdateView({
    status: state.status,
    operation: state.operation,
    error: state.error,
    actionKind: state.actionKind,
    confirming: state.confirming,
  });
}

function renderGraphUnderstandingUpdate(view = currentUnderstandingUpdateView()) {
  const container = $("#graph-understanding-update");
  const status = $("#graph-understanding-update-status");
  if (!container || !status) return;
  const visible = ["pending", "running", "partial", "failed"].includes(view.overall)
    && graphFilter !== "people";
  container.hidden = !visible;
  status.textContent = view.overall === "running"
    ? "受影响的理解正在更新"
    : view.overall === "pending"
      ? "有受影响的理解待更新"
      : view.summary;
}

function renderUnderstandingUpdate() {
  const state = workbenchSession.getUnderstandingUpdateState();
  const view = currentUnderstandingUpdateView();
  const panel = $("#understanding-update-panel");
  const summary = $("#understanding-update-summary");
  const button = $("#understanding-update-button");
  const cancelButton = $("#understanding-update-cancel");
  const actionHelper = $("#understanding-update-action-helper");
  const list = $("#understanding-update-steps");
  const unaffectedDetails = $("#understanding-update-unaffected");
  const unaffectedList = $("#understanding-update-unaffected-steps");
  const error = $("#understanding-update-error");
  const reviewLink = $("#understanding-update-review-link");
  if (!panel || !summary || !button || !cancelButton || !actionHelper || !list || !error || !reviewLink) {
    return view;
  }

  panel.dataset.updateState = state.statusLoading && !state.status ? "loading" : view.overall;
  panel.setAttribute("aria-busy", String(
    view.primaryAction.busy || view.cancelAction.busy || state.statusLoading,
  ));
  summary.textContent = state.statusLoading && !state.status ? "正在读取更新状态" : view.summary;
  const confirmationRequired = Boolean(view.primaryAction.action) && outboundConfirmationRequired();
  button.dataset.updateAction = view.primaryAction.action || "";
  button.textContent = view.primaryAction.label;
  button.disabled = view.primaryAction.disabled || confirmationRequired || !workbenchSession.storeId;
  button.setAttribute("aria-busy", String(view.primaryAction.busy));
  button.setAttribute("aria-disabled", String(button.disabled));
  button.title = confirmationRequired ? outboundConfirmationMessage() : "只更新当前记忆库中受影响的理解";

  cancelButton.hidden = !view.cancelAction.visible;
  cancelButton.textContent = view.cancelAction.label;
  cancelButton.disabled = view.cancelAction.disabled || !workbenchSession.storeId;
  cancelButton.setAttribute("aria-busy", String(view.cancelAction.busy));
  cancelButton.setAttribute("aria-disabled", String(cancelButton.disabled));
  cancelButton.title = "停止未完成的更新；已经完成的内容会保留";
  actionHelper.hidden = !view.actionHelper;
  actionHelper.textContent = view.actionHelper;

  list.replaceChildren();
  unaffectedList?.replaceChildren();
  let unaffectedCount = 0;
  view.steps.forEach((step) => {
    const row = document.createElement("li");
    row.className = `understanding-update-step understanding-update-step--${step.state}`;
    row.dataset.taskKind = step.taskKind;
    const label = document.createElement("span");
    label.textContent = step.label;
    const result = document.createElement("strong");
    result.textContent = step.statusLabel;
    row.append(label, result);
    if (step.errorMessage) {
      const detail = document.createElement("small");
      detail.textContent = step.errorMessage;
      row.append(detail);
    }
    if (step.state === "unaffected" && unaffectedList) {
      unaffectedList.append(row);
      unaffectedCount += 1;
    } else {
      list.append(row);
    }
  });
  if (unaffectedDetails) {
    unaffectedDetails.hidden = unaffectedCount === 0;
    $("summary", unaffectedDetails).textContent = `查看未受影响的步骤（${unaffectedCount}）`;
  }

  error.hidden = !state.error;
  error.textContent = state.error?.message || "";
  reviewLink.hidden = !view.hasReviewResults;
  renderGraphUnderstandingUpdate(view);
  return view;
}

function focusUnderstandingUpdatePanel() {
  const panel = $("#understanding-update-panel");
  if (!panel) return;
  panel.tabIndex = -1;
  panel.focus({ preventScroll: true });
  panel.scrollIntoView({ behavior: "smooth", block: "start" });
  panel.classList.add("understanding-focus-target");
  window.setTimeout(() => panel.classList.remove("understanding-focus-target"), 1800);
}

function waitForUnderstandingUpdatePoll() {
  return new Promise((resolve) => window.setTimeout(resolve, UNDERSTANDING_UPDATE_POLL_INTERVAL_MS));
}

function notifyUnderstandingUpdateResult(view) {
  showToast(view.overall === "partial"
    ? "部分内容已更新，其余内容仍待处理"
    : view.hasReviewResults
      ? "更新完成，新内容已进入待判断"
      : view.summary);
}

async function finishTrackedUnderstandingUpdate(requestToken, operation, options = {}) {
  if (!workbenchSession.finishUnderstandingUpdateOperation(requestToken, operation)) return null;
  renderUnderstandingUpdate();
  await refreshUnderstandingUpdateProjections(operation);
  await loadUnderstandingUpdateStatus({ force: true });
  const view = renderUnderstandingUpdate();
  if (options.notify) notifyUnderstandingUpdateResult(view);
  return operation;
}

async function followUnderstandingUpdateOperation(requestToken, operationId, options = {}) {
  let operation = options.initialOperation || null;
  let trackedOperationId = operationId;
  let failedReads = 0;
  while (workbenchSession.isCurrentUnderstandingUpdateOperation(requestToken)) {
    if (operation?.status === "superseded" && operation.superseded_by_operation_id) {
      const replacementId = String(operation.superseded_by_operation_id);
      try {
        const result = await api(`/api/v1/understanding-update-operations/${encodeURIComponent(replacementId)}?user_id=${encodeURIComponent(USER_ID)}`);
        const replacement = result.operation;
        if (!workbenchSession.publishUnderstandingUpdateOperation(requestToken, replacement)) {
          if (!workbenchSession.isCurrentUnderstandingUpdateOperation(requestToken)) return null;
          operation = workbenchSession.getUnderstandingUpdateState().operation;
          trackedOperationId = operation?.id || trackedOperationId;
          continue;
        }
        operation = replacement;
        trackedOperationId = replacement.id;
        renderUnderstandingUpdate();
        continue;
      } catch (error) {
        if (error?.stale) return null;
        failedReads += 1;
        if (failedReads < UNDERSTANDING_UPDATE_POLL_FAILURE_LIMIT) {
          await waitForUnderstandingUpdatePoll();
          continue;
        }
        throw error;
      }
    }
    if (operation && !understandingUpdate.isOperationTrackable(operation)) {
      return finishTrackedUnderstandingUpdate(requestToken, operation, options);
    }
    if (!trackedOperationId) throw new Error("更新任务缺少可读取的任务编号");
    await waitForUnderstandingUpdatePoll();
    if (!workbenchSession.isCurrentUnderstandingUpdateOperation(requestToken)) return null;
    try {
      const result = await api(`/api/v1/understanding-update-operations/${encodeURIComponent(trackedOperationId)}?user_id=${encodeURIComponent(USER_ID)}`);
      operation = result.operation;
      failedReads = 0;
    } catch (error) {
      if (error?.stale) return null;
      failedReads += 1;
      if (failedReads < UNDERSTANDING_UPDATE_POLL_FAILURE_LIMIT) continue;
      throw error;
    }
    if (!workbenchSession.publishUnderstandingUpdateOperation(requestToken, operation)) {
      if (!workbenchSession.isCurrentUnderstandingUpdateOperation(requestToken)) return null;
      operation = workbenchSession.getUnderstandingUpdateState().operation;
      trackedOperationId = operation?.id || trackedOperationId;
      continue;
    }
    renderUnderstandingUpdate();
  }
  return null;
}

function trackUnderstandingUpdateOperation(operation, options = {}) {
  if (!understandingUpdate.isOperationTrackable(operation) || !operation?.id) return false;
  const state = workbenchSession.getUnderstandingUpdateState();
  if (!options.force
      && state.running
      && String(state.operation?.id || "") === String(operation.id)) return true;
  const confirming = Boolean(options.confirming && understandingUpdate.isOperationActive(operation));
  const requestToken = workbenchSession.beginUnderstandingUpdateOperation({ confirming });
  if (!workbenchSession.publishUnderstandingUpdateOperation(requestToken, operation, { confirming })) {
    workbenchSession.stopUnderstandingUpdateTracking(requestToken);
    return false;
  }
  renderUnderstandingUpdate();
  followUnderstandingUpdateOperation(requestToken, operation.id, { initialOperation: operation })
    .catch((error) => {
      if (error?.stale || !workbenchSession.failUnderstandingUpdateOperation(requestToken, error)) return;
      renderUnderstandingUpdate();
      showApiError(error, "更新进度读取失败");
    });
  return true;
}

async function loadUnderstandingUpdateStatus(options = {}) {
  if (!workbenchSession.storeId) return false;
  const state = workbenchSession.getUnderstandingUpdateState();
  if (!options.force && !state.statusDirty && state.status) {
    renderUnderstandingUpdate();
    return true;
  }
  const requestToken = workbenchSession.beginUnderstandingUpdateStatus();
  renderUnderstandingUpdate();
  try {
    const result = await api(`/api/understanding-update/status?user_id=${encodeURIComponent(USER_ID)}`);
    if (!workbenchSession.publishUnderstandingUpdateStatus(requestToken, result)) return false;
    const persistedOperation = result.active_operation || result.recoverable_operation;
    if (persistedOperation) {
      trackUnderstandingUpdateOperation(persistedOperation, {
        confirming: Boolean(result.active_operation),
        force: Boolean(options.retrack),
      });
    }
    renderUnderstandingUpdate();
    return true;
  } catch (error) {
    if (error?.stale || !workbenchSession.failUnderstandingUpdateStatus(requestToken, error)) return false;
    renderUnderstandingUpdate();
    return false;
  }
}

async function refreshUnderstandingUpdateProjections(operation) {
  const keys = understandingUpdate.affectedProjectionKeys(operation);
  const queryKeys = keys.filter((key) => ["profile", "answers", "resources", "graph"].includes(key));
  if (queryKeys.length) workbenchSession.markUnderstandingQueriesDirty(queryKeys);
  const tasks = [];
  queryKeys.forEach((key) => {
    if (key === "graph") {
      if ($("#view-graph")?.classList.contains("active")) {
        tasks.push(reloadGraphProjection());
      }
      return;
    }
    tasks.push(loadUnderstandingType(key, { force: true }));
  });
  if (keys.includes("review")) tasks.push(loadReviewQueue(insightQueueStage));
  await Promise.allSettled(tasks);
  return keys;
}

function updateOperationFromStream(requestToken, eventName, payload) {
  if (!workbenchSession.isCurrentUnderstandingUpdateOperation(requestToken)) return null;
  const current = workbenchSession.getUnderstandingUpdateState().operation;
  const operation = understandingUpdate.applyUnderstandingUpdateEvent(current, eventName, payload);
  if (!workbenchSession.publishUnderstandingUpdateOperation(requestToken, operation)) return null;
  renderUnderstandingUpdate();
  return operation;
}

function ensureUnderstandingUpdateCanRun() {
  if (understandingEditorHasChanges()) {
    showToast("请先保存或取消当前修改，再更新受影响的理解");
    $(".profile-claim-editor, .answer-inline-editor, #answer-create-form:not([hidden])")?.focus?.();
    return false;
  }
  if (guardOutboundAction()) return false;
  return true;
}

function createUnderstandingUpdateStreamHandlers(requestToken, onTerminal) {
  return {
    session: workbenchSession,
    requestToken,
    operation_planned: (payload) => {
      const operation = updateOperationFromStream(requestToken, "operation_planned", payload);
      if (operation?.status === "noop") onTerminal(operation);
    },
    step_started: (payload) => {
      updateOperationFromStream(requestToken, "step_started", payload);
    },
    step_completed: async (payload) => {
      const operation = updateOperationFromStream(requestToken, "step_completed", payload);
      if (operation && payload.status === "succeeded") {
        await refreshUnderstandingUpdateProjections({ subtasks: [payload] });
      }
    },
    operation_completed: (payload) => {
      if (!workbenchSession.isCurrentUnderstandingUpdateOperation(requestToken)) return;
      const terminalOperation = understandingUpdate.applyUnderstandingUpdateEvent(
        workbenchSession.getUnderstandingUpdateState().operation,
        "operation_completed",
        payload,
      );
      if (!workbenchSession.finishUnderstandingUpdateOperation(requestToken, terminalOperation)) return;
      onTerminal(terminalOperation);
      renderUnderstandingUpdate();
    },
    run_error: (payload) => {
      const error = new Error(payload.message || payload.error || "理解更新失败");
      error.code = payload.error_code || "update_failed";
      error.payload = payload;
      error.streamReported = true;
      throw error;
    },
  };
}

function understandingUpdateOperationAdvanced(operation, baseline) {
  if (!operation || !baseline) return Boolean(operation);
  if (String(operation.id || "") !== String(baseline.id || "")) return true;
  return Number(operation.revision || 0) > Number(baseline.revision || 0)
    || String(operation.status || "") !== String(baseline.status || "");
}

async function retryUnderstandingUpdate() {
  const view = currentUnderstandingUpdateView();
  const operation = view.operation;
  if (view.primaryAction.action !== "continue" || !operation?.id) return;
  if (!ensureUnderstandingUpdateCanRun()) return;

  const actionToken = workbenchSession.beginUnderstandingUpdateAction("retry", operation.id);
  const requestToken = workbenchSession.beginUnderstandingUpdateOperation();
  if (!workbenchSession.publishUnderstandingUpdateOperation(requestToken, operation)) {
    workbenchSession.finishUnderstandingUpdateAction(actionToken);
    workbenchSession.stopUnderstandingUpdateTracking(requestToken);
    return;
  }
  const commandId = workbenchSession.getUnderstandingUpdateCommandId(
    "retry",
    operation.id,
    () => newClientCommandId("understanding-update-retry"),
  );
  let terminalOperation = null;
  renderUnderstandingUpdate();

  try {
    await streamApi(`/api/v1/understanding-update-operations/${encodeURIComponent(operation.id)}/retry-stream`, {
      user_id: USER_ID,
      command_id: commandId,
    }, createUnderstandingUpdateStreamHandlers(
      requestToken,
      (terminal) => { terminalOperation = terminal; },
    ));

    if (!workbenchSession.isCurrentUnderstandingUpdateAction(actionToken)) return;
    workbenchSession.finishUnderstandingUpdateAction(actionToken);
    workbenchSession.clearUnderstandingUpdateCommandId("retry", operation.id);
    if (!workbenchSession.isCurrentUnderstandingUpdateOperation(requestToken)) return;
    const current = terminalOperation || workbenchSession.getUnderstandingUpdateState().operation;
    if (understandingUpdate.isOperationActive(current)) {
      await followUnderstandingUpdateOperation(requestToken, current.id, {
        initialOperation: current,
        notify: true,
      });
      return;
    }
    renderUnderstandingUpdate();
    await loadUnderstandingUpdateStatus({ force: true, retrack: true });
    notifyUnderstandingUpdateResult(renderUnderstandingUpdate());
  } catch (error) {
    if (error?.stale || !workbenchSession.isCurrentUnderstandingUpdateAction(actionToken)) return;
    await loadUnderstandingUpdateStatus({ force: true, retrack: true });
    const recovered = workbenchSession.getUnderstandingUpdateState().operation;
    if (understandingUpdateOperationAdvanced(recovered, operation)) {
      workbenchSession.finishUnderstandingUpdateAction(actionToken);
      workbenchSession.clearUnderstandingUpdateCommandId("retry", operation.id);
      renderUnderstandingUpdate();
      if (!error?.streamReported && understandingUpdate.isOperationActive(recovered)) {
        showToast("进度连接中断，正在继续读取更新结果");
      } else {
        showApiError(error, "继续更新未全部完成");
      }
      return;
    }
    workbenchSession.failUnderstandingUpdateAction(actionToken, error);
    workbenchSession.stopUnderstandingUpdateTracking(requestToken);
    renderUnderstandingUpdate();
    showApiError(error, "继续更新失败");
  }
}

async function cancelUnderstandingUpdate() {
  const view = currentUnderstandingUpdateView();
  const operation = view.operation;
  if (!view.cancelAction.visible || view.cancelAction.disabled || !operation?.id) return;

  const actionToken = workbenchSession.beginUnderstandingUpdateAction("cancel", operation.id);
  const requestToken = workbenchSession.beginUnderstandingUpdateOperation();
  if (!workbenchSession.publishUnderstandingUpdateOperation(requestToken, operation)) {
    workbenchSession.finishUnderstandingUpdateAction(actionToken);
    workbenchSession.stopUnderstandingUpdateTracking(requestToken);
    return;
  }
  const commandId = workbenchSession.getUnderstandingUpdateCommandId(
    "cancel",
    operation.id,
    () => newClientCommandId("understanding-update-cancel"),
  );
  renderUnderstandingUpdate();

  try {
    const result = await api(`/api/v1/understanding-update-operations/${encodeURIComponent(operation.id)}/cancel`, {
      method: "POST",
      body: JSON.stringify({
        user_id: USER_ID,
        command_id: commandId,
      }),
    });
    if (!workbenchSession.isCurrentUnderstandingUpdateAction(actionToken)
        || !workbenchSession.isCurrentUnderstandingUpdateOperation(requestToken)) return;
    if (!workbenchSession.publishUnderstandingUpdateOperation(requestToken, result.operation)) return;
    workbenchSession.finishUnderstandingUpdateAction(actionToken);
    workbenchSession.clearUnderstandingUpdateCommandId("cancel", operation.id);
    renderUnderstandingUpdate();
    if (understandingUpdate.isOperationTrackable(result.operation)) {
      await followUnderstandingUpdateOperation(requestToken, result.operation.id, {
        initialOperation: result.operation,
        notify: true,
      });
      return;
    }
    await finishTrackedUnderstandingUpdate(requestToken, result.operation, { notify: true });
  } catch (error) {
    if (error?.stale || !workbenchSession.isCurrentUnderstandingUpdateAction(actionToken)) return;
    await loadUnderstandingUpdateStatus({ force: true, retrack: true });
    const recovered = workbenchSession.getUnderstandingUpdateState().operation;
    if (understandingUpdateOperationAdvanced(recovered, operation)) {
      workbenchSession.finishUnderstandingUpdateAction(actionToken);
      workbenchSession.clearUnderstandingUpdateCommandId("cancel", operation.id);
      renderUnderstandingUpdate();
      return;
    }
    workbenchSession.failUnderstandingUpdateAction(actionToken, error);
    workbenchSession.stopUnderstandingUpdateTracking(requestToken);
    renderUnderstandingUpdate();
    showApiError(error, "停止更新失败");
  }
}

async function runUnderstandingUpdate() {
  const button = $("#understanding-update-button");
  if (!button || button.disabled) return;
  if (!ensureUnderstandingUpdateCanRun()) return;

  const requestToken = workbenchSession.beginUnderstandingUpdateOperation();
  const statusSteps = workbenchSession.getUnderstandingUpdateState().status?.steps || [];
  workbenchSession.publishUnderstandingUpdateOperation(requestToken, {
    status: "running",
    subtasks: statusSteps.map((step) => ({
      task_kind: step.task_kind,
      status: step.status === "pending" ? "pending" : "skipped",
      requirement_ids: step.status === "pending" ? [`pending:${step.task_kind}`] : [],
      output_summary: {},
    })),
  });
  renderUnderstandingUpdate();

  let terminalOperation = null;
  try {
    await streamApi("/api/understanding-update/run-stream", {
      user_id: USER_ID,
      command_id: newClientCommandId("understanding-update"),
    }, createUnderstandingUpdateStreamHandlers(
      requestToken,
      (terminal) => { terminalOperation = terminal; },
    ));

    if (!workbenchSession.isCurrentUnderstandingUpdateOperation(requestToken)) return;
    const current = terminalOperation || workbenchSession.getUnderstandingUpdateState().operation;
    if (current?.status === "noop") {
      workbenchSession.finishUnderstandingUpdateOperation(requestToken, current);
    } else if (understandingUpdate.isOperationActive(current)) {
      await followUnderstandingUpdateOperation(requestToken, current.id, {
        initialOperation: current,
        notify: true,
      });
      return;
    }
    renderUnderstandingUpdate();
    await loadUnderstandingUpdateStatus({ force: true });
    const view = renderUnderstandingUpdate();
    notifyUnderstandingUpdateResult(view);
  } catch (error) {
    if (error?.stale) return;
    const current = workbenchSession.getUnderstandingUpdateState().operation;
    if (!error?.streamReported && current && !understandingUpdate.isOperationActive(current)) {
      await loadUnderstandingUpdateStatus({ force: true });
      notifyUnderstandingUpdateResult(renderUnderstandingUpdate());
      return;
    }
    if (!error?.streamReported && current?.id && understandingUpdate.isOperationActive(current)) {
      showToast("进度连接中断，正在继续读取更新结果");
      try {
        await followUnderstandingUpdateOperation(requestToken, current.id, {
          initialOperation: current,
          notify: true,
        });
        return;
      } catch (recoveryError) {
        error = recoveryError;
      }
    } else if (!error?.streamReported) {
      const loaded = await loadUnderstandingUpdateStatus({ force: true });
      const recoveredState = workbenchSession.getUnderstandingUpdateState();
      if (!workbenchSession.isCurrentUnderstandingUpdateOperation(requestToken)
          || loaded && recoveredState.running) {
        showToast("进度连接中断，已改为读取保存的更新任务");
        return;
      }
    }
    if (!workbenchSession.failUnderstandingUpdateOperation(requestToken, error)) return;
    renderUnderstandingUpdate();
    showApiError(error, "理解更新失败");
  }
}

async function refreshUnderstandingAfterWrite(type, dirtyTypes = []) {
  const focus = workbenchSession.getUnderstandingState().focus;
  workbenchSession.markUnderstandingQueriesDirty(dirtyTypes);
  workbenchSession.markUnderstandingUpdateStatusDirty();
  const [loaded] = await Promise.all([
    loadUnderstandingType(type, { force: true }),
    loadUnderstandingUpdateStatus({ force: true }),
  ]);
  const focusType = focus?.type === "answer"
    ? "answers"
    : focus?.type === "resource"
      ? "resources"
      : null;
  if (loaded && focusType === normalizeUnderstandingType(type)) {
    focusUnderstandingTarget(type, focus.id);
  }
  return loaded;
}

async function refreshResourceReviewAfterAction(insight) {
  workbenchSession.markUnderstandingQueriesDirty(["resources", "graph", "profile"]);
  return loadReviewQueue(insightDecisionStage(insight));
}

function understandingEditorHasChanges() {
  const profileEditor = $(".profile-claim-editor");
  if (profileEditor && profileEditingSnapshot) {
    const currentClaim = $("textarea", profileEditor)?.value || "";
    const currentSources = [...profileEditor.querySelectorAll("input[type=checkbox]:checked")]
      .map((input) => input.value)
      .sort();
    const initialSources = [...(profileEditingSnapshot.sourceIds || [])].sort();
    if (currentClaim !== profileEditingSnapshot.claim || currentSources.join("\n") !== initialSources.join("\n")) {
      return true;
    }
  }
  const createForm = $("#answer-create-form");
  if (createForm && !createForm.hidden) {
    const content = $("#answer-create-content", createForm)?.value?.trim() || "";
    const evidence = $("#answer-create-evidence", createForm)?.value?.trim() || "";
    const events = [...$("#answer-create-evidence-events", createForm)?.selectedOptions || []]
      .map((option) => option.value)
      .join("\n");
    if (content || evidence || events) return true;
  }
  const answerEditor = $(".answer-inline-editor");
  if (answerEditor && answerEditingState) {
    const content = $("textarea", answerEditor)?.value || "";
    const fields = [...answerEditor.querySelectorAll("textarea")];
    const evidence = fields[1]?.value || "";
    const events = [...answerEditor.querySelectorAll("select option:checked")]
      .map((option) => option.value)
      .sort()
      .join("\n");
    if (content !== answerEditingState.content
      || evidence !== answerEditingState.evidence
      || events !== answerEditingState.events) return true;
  }
  return false;
}

function discardUnderstandingEditors() {
  $(".profile-claim-editor")?.closest(".profile-claim-body")?.replaceChildren();
  $$(".answer-inline-editor").forEach((editor) => editor.remove());
  const createForm = $("#answer-create-form");
  if (createForm && !createForm.hidden) {
    createForm.reset();
    createForm.hidden = true;
  }
  profileEditing = false;
  profileEditingSnapshot = null;
  answerEditingState = null;
}

function guardUnderstandingNavigation() {
  if (!understandingEditorHasChanges()) {
    discardUnderstandingEditors();
    return true;
  }
  if (!window.confirm("当前理解内容还有未保存的修改，仍要离开吗？")) return false;
  discardUnderstandingEditors();
  return true;
}

function peopleWorkbenchHasUnsavedChanges() {
  return personDraftDirty
    || personCardController.getSnapshot().dirty
    || Boolean(personMergeDraft?.dirty)
    || personReassignmentDrafts().size > 0;
}

function discardPeopleWorkbenchEdits() {
  personCardController.discard();
  personDraftDirty = false;
  personReassignmentDrafts().clear();
  resetPersonMergeState();
}

function guardWorkbenchNavigation() {
  const understandingDirty = understandingEditorHasChanges();
  const peopleDirty = peopleWorkbenchHasUnsavedChanges();
  if (!understandingDirty && !peopleDirty) {
    discardUnderstandingEditors();
    if (personMergeDraft) resetPersonMergeState();
    return true;
  }
  const message = understandingDirty && peopleDirty
    ? "理解内容和人物工作台都有未保存的修改，仍要离开吗？"
    : understandingDirty
    ? "当前理解内容还有未保存的修改，仍要离开吗？"
    : "人物工作台还有未保存的修改，仍要离开吗？";
  if (!window.confirm(message)) return false;
  discardUnderstandingEditors();
  if (peopleDirty) discardPeopleWorkbenchEdits();
  return true;
}

function focusUnderstandingTarget(type, id) {
  if (!id) return;
  const selector = type === "answers"
    ? `[data-answer-id="${CSS.escape(String(id))}"]`
    : type === "resources"
      ? `[data-resource-id="${CSS.escape(String(id))}"]`
      : "";
  if (!selector) return;
  const target = $(selector, understandingPanel(type));
  if (!target) return;
  target.classList.add("understanding-focus-target");
  target.tabIndex = -1;
  target.focus({ preventScroll: true });
  target.scrollIntoView({ behavior: "smooth", block: "center" });
  window.setTimeout(() => target.classList.remove("understanding-focus-target"), 1800);
}

function openUnderstandingSource(sourceType, sourceId) {
  const normalizedType = sourceType === "answer" || sourceType === "resource"
    ? `${sourceType}s`
    : null;
  if (!normalizedType || !sourceId) return false;
  workbenchSession.setUnderstandingFocus?.({ type: sourceType, id: sourceId });
  return showView("profile", {
    understandingType: normalizedType,
    focus: { type: sourceType, id: sourceId },
  });
}

const graphFilterUI = createGraphFilterUI({
  document,
  controls: graphFilterControls,
  state: graphFilterState,
  onFilterChanged: (kind) => {
    syncGraphFilterState();
    resetGraphSelection();
    if (kind === "layer") {
      loadGraphProjection({ includeSourceArchives: graphLayerFilters.has("source_archive") });
    } else {
      renderGraph();
    }
  },
  onQueryChanged: (kind, query) => {
    if (kind === "source") graphSourceSearch = query;
  },
});

async function loadIconSprite() {
  const response = await fetch("/assets/icons/space-ui-icons.svg");
  if (!response.ok) throw new Error("天体图标资源加载失败");
  const template = document.createElement("template");
  template.innerHTML = (await response.text()).trim();
  const sprite = template.content.querySelector("svg");
  if (!sprite) throw new Error("天体图标资源格式无效");
  sprite.classList.add("space-icon-sprite");
  document.body.prepend(sprite);
  $$('use[href^="/assets/icons/space-ui-icons.svg#"]').forEach((use) => {
    use.setAttribute("href", `#${use.getAttribute("href").split("#")[1]}`);
  });
}

function requestWithStore(path, options = {}) {
  const storeId = workbenchSession.storeId;
  let requestPath = path;
  if (storeId) {
    const url = new URL(path, window.location.origin);
    if (!url.searchParams.has("store_id")) url.searchParams.set("store_id", storeId);
    requestPath = url.pathname + url.search + url.hash;
  }
  const nextOptions = { ...options };
  if (typeof nextOptions.body === "string") {
    try {
      const body = JSON.parse(nextOptions.body);
      if (body && typeof body === "object" && !Array.isArray(body) && storeId && !body.store_id) {
        body.store_id = storeId;
        nextOptions.body = JSON.stringify(body);
      }
    } catch {}
  }
  return {
    path: requestPath,
    options: {
      headers: { "Content-Type": "application/json", ...(nextOptions.headers || {}) },
      ...nextOptions,
    },
  };
}

function staleWorkbenchRequestError() {
  const error = new Error("工作台页面已切换，已忽略旧请求结果");
  error.code = "stale_session";
  error.stale = true;
  return error;
}

function staleWorkbenchScopeError() {
  const error = new Error("工作台响应所属记忆库与当前页面不一致");
  error.code = "store_scope_mismatch";
  error.stale = true;
  return error;
}

function responseStoreId(response, data) {
  const headerStoreId = String(
    response.headers.get("X-PsyMemory-Store-Id") || "",
  ).trim();
  const bodyStoreId = data && typeof data === "object" && !Array.isArray(data)
    ? String(data.store_id || "").trim()
    : "";
  if (headerStoreId && bodyStoreId && headerStoreId !== bodyStoreId) {
    throw staleWorkbenchScopeError();
  }
  return headerStoreId || bodyStoreId;
}

function validateResponseStore(expectedStoreId, response, data) {
  const actualStoreId = responseStoreId(response, data);
  if (expectedStoreId && actualStoreId !== expectedStoreId) {
    throw staleWorkbenchScopeError();
  }
  return actualStoreId;
}

async function api(path, options = {}) {
  const requestToken = workbenchSession.beginRequest();
  const {
    expectedResponseStoreId = workbenchSession.storeId,
    ...requestOptions
  } = options;
  const expectedStoreId = String(expectedResponseStoreId || "").trim() || null;
  const request = requestWithStore(path, requestOptions);
  const response = await fetch(request.path, request.options);
  const data = await response.json();
  if (!workbenchSession.isCurrent(requestToken)) throw staleWorkbenchRequestError();
  if (response.ok) validateResponseStore(expectedStoreId, response, data);
  if (!response.ok) {
    const error = new Error(data.message || data.error || "本地请求失败");
    error.code = data.error_code || "request_failed";
    error.field = data.field || null;
    error.payload = data;
    throw error;
  }
  const method = String(request.options.method || "GET").toUpperCase();
  if (method !== "GET" && !request.path.startsWith("/api/understanding-update/")) {
    workbenchSession.markUnderstandingUpdateStatusDirty();
  }
  return data;
}

function ensureWorkbenchStore() {
  return workbenchSession.ensureStoreId(async () => {
    const versions = await api(`/api/memory-store/versions?user_id=${encodeURIComponent(USER_ID)}`);
    const activeStoreId = String(versions?.active_version_id || "").trim();
    if (!activeStoreId) throw new Error("没有找到可用的记忆库版本");
    return activeStoreId;
  });
}

function showApiError(error, fallback = "本地请求失败") {
  if (error?.stale) return;
  const message = error?.message || fallback;
  if (error?.field) setFieldError(error.field, message);
  showToast(message);
}

function setFieldError(field, message) {
  const map = {
    content: "event-content-error",
    event_content: "event-content-error",
    privacy_content: "privacy-content-error",
    message: "simulation-message-error",
  };
  const node = document.getElementById(map[field] || `${field}-error`);
  const inputId = field === "content" || field === "event_content"
    ? "event-content"
    : field === "privacy_content"
      ? "privacy-content"
      : field === "message"
        ? "simulation-message"
        : field;
  const input = document.getElementById(inputId);
  if (!node) return;
  node.textContent = message;
  node.hidden = !message;
  input?.setAttribute("aria-invalid", message ? "true" : "false");
  if (message) input?.focus();
}

function clearFieldError(field) {
  setFieldError(field, "");
}

async function streamApi(path, payload, handlers = {}) {
  const expectedStoreId = workbenchSession.storeId;
  const request = requestWithStore(path, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  const response = await fetch(request.path, request.options);
  if (!response.ok || !response.body) {
    let error = "本地请求失败";
    let payload = {};
    try {
      payload = await response.json();
      error = payload.message || payload.error || error;
    } catch {}
    const failure = new Error(error);
    failure.code = payload.error_code || "request_failed";
    failure.field = payload.field || null;
    failure.payload = payload;
    throw failure;
  }
  if (expectedStoreId) validateResponseStore(expectedStoreId, response, null);

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  const session = handlers.session || null;
  const requestToken = handlers.requestToken || null;
  const eventHandlers = { ...handlers, expectedStoreId };
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let boundary = buffer.indexOf("\n\n");
    while (boundary !== -1) {
      const rawEvent = buffer.slice(0, boundary).trim();
      buffer = buffer.slice(boundary + 2);
      if (rawEvent) {
        if (session && !session.isCurrent(requestToken)) continue;
        const shouldContinue = await handleSseEvent(rawEvent, eventHandlers);
        if (shouldContinue === false) {
          try {
            await reader.cancel();
          } catch {}
          return;
        }
      }
      boundary = buffer.indexOf("\n\n");
    }
  }
}

async function handleSseEvent(rawEvent, handlers) {
  const lines = rawEvent.split("\n");
  let eventName = "message";
  const dataLines = [];
  lines.forEach((line) => {
    if (line.startsWith("event:")) eventName = line.slice(6).trim();
    if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
  });
  let payload = {};
  const dataText = dataLines.join("\n");
  if (dataText) {
    try {
      payload = JSON.parse(dataText);
    } catch {
      payload = { raw: dataText };
    }
  }
  if (handlers.expectedStoreId) {
    const eventStoreId = String(payload?.store_id || "").trim();
    if (eventStoreId !== handlers.expectedStoreId) {
      throw staleWorkbenchScopeError();
    }
  }
  const handler = handlers[eventName];
  if (handler) return await handler(payload);
  return undefined;
}

function renderDashboardQueryStatus() {
  const state = workbenchSession.getQueryState("dashboard");
  const label = $("#db-state");
  if (!state || !label) return;
  const status = $("#dashboard-query-status");
  if (status) {
    const activeViewId = $(".view.active")?.id || "";
    const viewUsesDashboard = new Set([
      "view-today",
      "view-archive",
      "view-timeline",
    ]).has(activeViewId);
    status.replaceChildren();
    status.classList.toggle("error", state.status === "error");
    if (!viewUsesDashboard) {
      status.hidden = true;
    } else if (state.status === "loading" && !state.data) {
      status.hidden = false;
      status.textContent = "正在读取工作台内容…";
    } else if (state.status === "stale") {
      status.hidden = false;
      const message = document.createElement("span");
      message.textContent = "工作台内容已有变化，当前仍显示上次结果。";
      const contentRefresh = document.createElement("button");
      contentRefresh.type = "button";
      contentRefresh.className = "text-button";
      contentRefresh.textContent = "刷新";
      contentRefresh.addEventListener("click", loadDashboardProjection);
      status.append(message, contentRefresh);
    } else if (state.status === "error") {
      status.hidden = false;
      const message = document.createElement("span");
      message.textContent = state.data
        ? "工作台刷新失败，继续显示上次内容。"
        : (state.error?.message || "工作台内容读取失败");
      const contentRetry = document.createElement("button");
      contentRetry.type = "button";
      contentRetry.className = "text-button";
      contentRetry.textContent = "重试读取";
      contentRetry.addEventListener("click", loadDashboardProjection);
      status.append(message, contentRetry);
    } else {
      status.hidden = true;
    }
  }
  label.textContent = state.status === "loading"
    ? "读取中"
    : state.status === "error"
      ? "读取失败"
      : state.status === "stale"
        ? "待刷新"
        : state.status === "ready"
          ? "已连接"
          : "等待连接";
  label.title = state.status === "error" ? (state.error?.message || "工作台读取失败") : "";
}

function renderArchiveQueryStatus() {
  const list = $("#source-archive-list");
  const state = workbenchSession.getQueryState("chunks");
  if (!list || !state) return;
  let status = $("#source-archive-query-status");
  if (!status) {
    status = document.createElement("div");
    status.id = "source-archive-query-status";
    status.className = "understanding-query-status archive-query-status";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    list.before(status);
  }
  status.replaceChildren();
  status.classList.toggle("error", state.status === "error");
  if (state.status === "loading") {
    status.hidden = false;
    status.textContent = state.data ? "正在刷新档案处理状态…" : "正在读取档案处理状态…";
    return;
  }
  if (state.status === "stale") {
    status.hidden = false;
    const message = document.createElement("span");
    message.textContent = "档案处理状态已有变化，当前仍显示上次结果。";
    const refresh = document.createElement("button");
    refresh.type = "button";
    refresh.className = "text-button";
    refresh.textContent = "刷新";
    refresh.addEventListener("click", loadExtractionChunks);
    status.append(message, refresh);
    return;
  }
  if (state.status === "error") {
    status.hidden = false;
    const message = document.createElement("span");
    message.textContent = state.error?.message || "档案处理状态读取失败";
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "text-button";
    retry.textContent = "重试读取";
    retry.addEventListener("click", loadExtractionChunks);
    status.append(message, retry);
    return;
  }
  status.hidden = true;
}

function syncSourceArchiveSnapshot() {
  const chunkState = workbenchSession.getQueryState("chunks");
  const chunks = Array.isArray(chunkState?.data?.chunks) ? chunkState.data.chunks : [];
  const dashboardSnapshot = {
    source_archive_entries: sourceArchiveController.state.items,
    source_chunks: [],
    events: [],
  };
  sourceArchive.setSnapshot({
    dashboard: dashboardSnapshot,
    extractionChunks: chunks,
    processingIds: [
      ...sourceArchive.getProcessingIds(),
      ...chunks
        .filter((item) => item.extraction_status === "processing")
        .map((item) => item.id),
    ],
  });
  renderSourceArchive();
  renderArchiveQueryStatus();
}

function sourceArchiveQueryKey() {
  const view = sourceArchive.getViewModel();
  return JSON.stringify([workbenchSession.storeId, view.searchQuery.trim().toLowerCase(), view.reviewFilter, view.extractionFilter]);
}

async function reloadSourceArchivePage(options = {}) {
  if (options.queryChanged && $("#view-archive")?.classList.contains("active")) pagedScrollRoot().scrollTop = 0;
  sourceArchiveController.reset(sourceArchiveQueryKey());
  const loaded = await sourceArchiveController.loadNext();
  if ($("#view-archive")?.classList.contains("active")) {
    sourceArchiveController.observe($("#source-archive-sentinel"));
  }
  return loaded;
}

async function reloadTimelinePage(options = {}) {
  if (options.queryChanged && $("#view-timeline")?.classList.contains("active")) pagedScrollRoot().scrollTop = 0;
  timelineController.reset(JSON.stringify([workbenchSession.storeId, timelineSearchQuery.trim().toLowerCase()]));
  const loaded = await timelineController.loadNext();
  if ($("#view-timeline")?.classList.contains("active")) {
    timelineController.observe($("#timeline-sentinel"));
  }
  return loaded;
}

async function loadDashboardProjection() {
  const requestToken = workbenchSession.beginQueryRequest("dashboard");
  renderDashboardQueryStatus();
  try {
    const nextDashboard = await api(`/api/dashboard?user_id=${encodeURIComponent(USER_ID)}&compact=1`);
    if (!workbenchSession.publishQuery("dashboard", requestToken, nextDashboard)) return false;
    dashboard = nextDashboard;
    eventEditor.setStoreId(workbenchSession.storeId);
    sourceArchiveKnownPeople.clear();
    (dashboard.people || []).forEach((person) => sourceArchiveKnownPeople.set(person.id, person));
    syncSourceArchiveSnapshot();
    if (!showIgnoredPeople) peopleDirectory = null;
    renderDashboard();
    renderDashboardQueryStatus();
    return true;
  } catch (error) {
    if (error?.stale || !workbenchSession.failQuery("dashboard", requestToken, error)) return false;
    renderDashboardQueryStatus();
    return false;
  }
}

async function loadExtractionChunks() {
  const requestToken = workbenchSession.beginQueryRequest("chunks");
  renderArchiveQueryStatus();
  try {
    const chunkData = await api(`/api/extraction/chunks?user_id=${encodeURIComponent(USER_ID)}`);
    if (!workbenchSession.publishQuery("chunks", requestToken, chunkData)) return false;
    syncSourceArchiveSnapshot();
    return true;
  } catch (error) {
    if (error?.stale || !workbenchSession.failQuery("chunks", requestToken, error)) return false;
    renderArchiveQueryStatus();
    return false;
  }
}

async function loadDashboard(options = {}) {
  graphExpansion = null;
  graphExpansionNodeId = null;
  graphExpansionLoading = false;
  if (!workbenchSession.storeId) await ensureWorkbenchStore();
  if (personCardController.getSnapshot().scopeToken !== workbenchSession.storeId) {
    personCardController.reset(workbenchSession.storeId);
  }
  const requestToken = workbenchSession.beginRequest();
  eventEditor.setStoreId(workbenchSession.storeId);
  const tasks = [
    ...(options.includeReview === false ? [] : [loadReviewQueue(insightQueueStage)]),
    loadDashboardProjection(),
    reloadTimelinePage(),
    reloadSourceArchivePage(),
    loadExtractionChunks(),
    loadGraphProjection({
      includeSourceArchives: graphLayerFilters.has("source_archive"),
      reason: "dashboard",
    }),
    loadUnderstandingType("profile", { force: true }),
    loadUnderstandingType("answers", { force: true }),
    loadUnderstandingType("resources", { force: true }),
    loadUnderstandingUpdateStatus({ force: true }),
  ];
  void Promise.allSettled(tasks);
  return workbenchSession.isCurrent(requestToken);
}

async function loadReviewQueue(stage = insightQueueStage, options = {}) {
  const normalizedStage = activateReviewStage(stage);
  const controller = reviewQueueControllers.get(normalizedStage);
  if (!controller) return false;
  if (!options.append) {
    controller.reset(JSON.stringify([workbenchSession.storeId, normalizedStage]));
  }
  return controller.loadNext();
}

function activateReviewStage(stage) {
  const previousStage = insightQueueStage;
  const normalizedStage = workbenchSession.setReviewStage(stage);
  if (previousStage !== normalizedStage) reviewQueueControllers.get(previousStage)?.disconnect();
  insightQueueStage = normalizedStage;
  return normalizedStage;
}

function renderDashboard() {
  if (!dashboard) {
    renderReviewCounts();
    renderDashboardQueryStatus();
    return;
  }
  renderReviewCounts();
  renderModelStatus();
  renderPrivacyStatus();
  updateSimulationOutboundState();
  renderExtractionOutboundStatus();
  renderEmbeddingOutboundStatus();
  renderMemoryStore();
  renderAnswers();
  renderResources();
  renderAnswerEvidenceOptions($("#answer-create-evidence-events"));
  renderEvents($("#recent-events"), dashboard.events.slice(0, 4));
  renderSourceArchive();
  renderTimeline();
  renderInsights();
  renderHappyMemoryNote();
  renderGraphSourceOptions();
  graphFilterUI.render("layer");
  graphFilterUI.render("review");
  renderGraph();
  renderProfile();
  renderUnderstandingTypeTabs();
  renderUnderstandingUpdate();
  UNDERSTANDING_TYPES.forEach((type) => renderUnderstandingQueryStatus(type));
  renderSimulationEventOptions();
}

function renderModelStatus() {
  const model = dashboard.runtime_capabilities?.model || dashboard.model || {};
  const actions = dashboard.runtime_capabilities?.actions || {};
  const policy = dashboard.runtime_capabilities?.policy || {};
  const modelName = model.model || "未配置模型";
  const provider = model.provider || "local";
  const configured = Boolean(model.configured);
  const network = Boolean(dashboard.runtime_capabilities?.policy?.network_enabled);
  const ready = Boolean(actions.model_chat_allowed && !policy.confirmation_required);
  $("#model-state-label").textContent = configured
    ? (policy.confirmation_required
      ? `${provider} 已配置·等待策略确认`
      : network ? `${provider} 已配置·网络已开启` : `${provider} 已配置·网络未启用`)
    : "模型尚未配置";
  const modelChip = $("#model-chip");
  modelChip.textContent = configured
    ? `${modelName}${ready ? " · 可调用" : " · 仅本地仿真"}`
    : "仅本地仿真";
  modelChip.dataset.variant = ready ? "success" : policy.confirmation_required ? "warning" : "secondary";
  const toggle = $("#model-thinking-toggle");
  if (toggle) toggle.checked = Boolean((dashboard.model || {}).enable_thinking);
}

function renderPrivacyStatus() {
  const runtime = dashboard?.runtime_capabilities || {};
  const policy = runtime.policy || {};
  const model = runtime.model || {};
  const actions = runtime.actions || {};
  const diagnosticsSummary = $("#privacy-diagnostics-summary");
  if (diagnosticsSummary) {
    const alerts = [
      policy.confirmation_required ? "外部模型权限待确认" : "",
      model.last_probe_status === "unavailable" ? "模型服务不可达" : "",
    ].filter(Boolean);
    diagnosticsSummary.textContent = [
      ...alerts,
      `原始记录外发${policy.raw_source_allowed ? "按策略允许" : "禁止"}`,
      "创伤内容阻断",
      "查看策略详情",
    ].join(" · ");
  }
  const status = $("#privacy-status");
  if (status) {
    const values = [
      ["模型配置", model.configured ? "已配置" : "未配置"],
      ["处理服务", `${policy.provider || model.provider || "local"} / ${policy.model || model.model || "未配置"}`],
      ["网络策略", policy.network_enabled ? "已开启" : "未开启"],
      ["原始记录外发", policy.raw_source_allowed ? "按策略允许" : "禁止"],
      ["创伤内容外发", "阻断"],
      ["策略确认", policy.confirmation_required ? "需要确认一次" : policy.acknowledged ? "已确认" : "未启用"],
      ["最近检测", { available: "服务可达", unavailable: "服务不可达", unknown: "尚未检测" }[model.last_probe_status] || "尚未检测"],
      ["服务监听", "127.0.0.1"],
    ];
    status.replaceChildren(...values.map(([label, value]) => {
      const row = document.createElement("div");
      const name = document.createElement("span");
      name.textContent = label;
      const text = document.createElement("strong");
      text.textContent = value;
      row.append(name, text);
      return row;
    }));
  }
  const badge = $("#privacy-mode-badge");
  if (badge) {
    const enabled = actions.model_chat_allowed && !policy.confirmation_required;
    badge.textContent = enabled ? "模型通道已开启" : "本地仿真";
    badge.dataset.variant = enabled ? "success" : policy.confirmation_required ? "warning" : "secondary";
  }
  const privacy = dashboard.privacy || {};
  [
    ["#privacy-model-enabled", privacy.model_enabled],
    ["#privacy-network-enabled", privacy.network_enabled],
    ["#privacy-raw-source", privacy.allow_raw_source],
    ["#privacy-forbid-person-name", privacy.forbid_person_name_outbound],
  ].forEach(([selector, value]) => {
    const input = $(selector);
    if (input) input.checked = Boolean(value);
  });
  const acknowledgement = $("#privacy-policy-acknowledgement");
  if (acknowledgement) acknowledgement.checked = Boolean(policy.acknowledged);
  const policySummary = $("#privacy-policy-summary");
  if (policySummary) {
    policySummary.textContent = policy.confirmation_required
      ? `当前将由 ${policy.provider || "外部服务商"} 的 ${policy.model || "当前模型"} 处理；请确认一次后，日常仿真无需重复确认。`
      : `当前将由 ${policy.provider || "本地设置"} 的 ${policy.model || "当前模型"} 处理；使用默认脱敏规则，日常操作不重复确认。`;
  }
  const redactionSummary = $("#privacy-redaction-summary");
  if (redactionSummary) {
    const fields = window.createOutboundStatusViewModel?.({ processing_mode: "external" }, policy)?.redactions || [];
    redactionSummary.textContent = fields.length ? `外发前脱敏：${fields.join("、")}` : "当前没有可列出的脱敏字段；外发仍受上方策略约束。";
  }
}

function renderMemoryStore() {
  const data = dashboard?.memory_store || { active_version_id: "", versions: [] };
  const versions = Array.isArray(data.versions) ? data.versions : [];
  const active = versions.find((version) => version.id === data.active_version_id);
  const badge = $("#memory-store-active-badge");
  if (badge) badge.textContent = active ? `当前：${active.name}` : "未选择";
  const list = $("#memory-store-version-list");
  if (!list) return;
  list.replaceChildren();
  if (!versions.length) {
    const empty = document.createElement("p");
    empty.className = "settings-hint";
    empty.textContent = "还没有可用的记忆库版本。";
    list.append(empty);
    return;
  }
  versions.forEach((version) => {
    const row = document.createElement("div");
    row.className = `memory-store-version${version.active ? " active" : ""}`;
    const copy = document.createElement("div");
    copy.className = "memory-store-version-copy";
    const name = document.createElement("strong");
    name.textContent = version.name || version.id;
    const counts = document.createElement("span");
    counts.textContent = `${version.memory_count || 0} 条记忆 · ${version.edge_count || 0} 条关系`;
    copy.append(name, counts);
    row.append(copy);
    const button = document.createElement("button");
    button.type = "button";
    button.className = version.active ? "text-button" : "secondary-button";
    button.textContent = version.active ? "当前版本" : "切换";
    button.disabled = Boolean(version.active || memoryStoreBusy);
    button.addEventListener("click", () => switchMemoryStore(version.id));
    row.append(button);
    list.append(row);
  });
}

function renderAnswers() {
  const list = $("#answer-list");
  const empty = $("#answer-empty");
  if (!list) return;
  if (answerEditingState && $(".answer-inline-editor", list)) {
    renderAnswerOutboundStatus();
    return;
  }
  renderAnswerOutboundStatus();
  const answers = Array.isArray(answersData?.answers) ? answersData.answers : [];
  list.replaceChildren();
  if (empty) empty.hidden = answers.length > 0;
  answers.forEach((answer) => {
    const card = document.createElement("article");
    card.className = "answer-card";
    card.dataset.answerId = answer.id || "";
    const isAggregationCandidate = Boolean(
      answer.status === "pending" && answer.origin === "system_inferred" && answer.aggregation_key,
    );
    const isSingleAnswerPending = Boolean(
      !isAggregationCandidate
      && answer.review_state === "pending"
      && answer.memory_role === "answer_candidate",
    );

    const heading = document.createElement("div");
    heading.className = "answer-card-heading";
    const title = document.createElement("h2");
    title.textContent = answer.answer_contents || "未命名回答";
    const status = document.createElement("span");
    status.className = `answer-status ${answer.review_state || answer.status || "active"}`;
    status.textContent = answerStatusLabel(answer.review_state || answer.status, answer.answer_status);
    heading.append(title, status);

    const meta = document.createElement("p");
    meta.className = "answer-meta";
    meta.textContent = [
      answerScopeLabel(answer.answer_scope),
      answerTypeLabel(answer.answer_type),
      verificationLabel(answer),
    ].filter(Boolean).join(" · ");

    const quoteLabel = document.createElement("span");
    quoteLabel.className = "answer-section-label";
    quoteLabel.textContent = "原文证据";
    const quote = document.createElement("blockquote");
    quote.textContent = answer.evidence_text || "未记录原文证据";

    const details = document.createElement("div");
    details.className = "answer-details";
    appendAnswerDetail(details, "适用情境", answer.applies_when);
    appendAnswerDetail(details, "不适用情境", answer.not_applies_when);
    if (Array.isArray(answer.source_answer_ids) && answer.source_answer_ids.length) {
      appendAnswerDetail(details, "归纳来源回答", answer.source_answer_ids);
    }
    const frameworks = (answer.framework_used || []).filter((item) => item !== "none");
    if (frameworks.length) appendAnswerDetail(details, "原文提及框架", frameworks);

    const evidence = document.createElement("section");
    evidence.className = "answer-evidence";
    const evidenceHeading = document.createElement("span");
    evidenceHeading.className = "answer-section-label";
    evidenceHeading.textContent = "关联事件索引";
    evidence.append(evidenceHeading);
    const eventList = document.createElement("div");
    eventList.className = "answer-event-index";
    const evidenceEvents = Array.isArray(answer.evidence_events) ? answer.evidence_events : [];
    if (evidenceEvents.length) {
      evidenceEvents.forEach((event) => {
        const row = document.createElement("div");
        row.className = "answer-event-index-row";
        const eventTitle = document.createElement("button");
        eventTitle.type = "button";
        eventTitle.className = "answer-event-index-link";
        eventTitle.textContent = event.title || event.summary || event.id || "关联事件";
        eventTitle.addEventListener("click", () => openGraphEvent(event.id));
        const eventMeta = document.createElement("span");
        eventMeta.textContent = [event.occurred_at || event.created_at, event.raw_ref].filter(Boolean).join(" · ");
        row.append(eventTitle, eventMeta);
        eventList.append(row);
      });
    } else {
      const ids = answer.evidence_event_ids || answer.source_event_ids || [];
      const fallback = document.createElement("span");
      fallback.textContent = ids.length ? ids.join("、") : "暂无事件索引";
      eventList.append(fallback);
    }
    evidence.append(eventList);
    const actions = document.createElement("div");
    actions.className = "answer-card-actions";
    if (isAggregationCandidate) {
      const confirmButton = document.createElement("button");
      confirmButton.type = "button";
      confirmButton.className = "primary-button";
      confirmButton.textContent = "确认归纳";
      confirmButton.addEventListener("click", () => reviewAggregatedAnswer(answer, "yes"));
      actions.append(confirmButton);
      const rejectButton = document.createElement("button");
      rejectButton.type = "button";
      rejectButton.className = "text-button";
      rejectButton.textContent = "暂不采用";
      rejectButton.addEventListener("click", () => reviewAggregatedAnswer(answer, "no"));
      actions.append(rejectButton);
    } else if (isSingleAnswerPending) {
      const confirmButton = document.createElement("button");
      confirmButton.type = "button";
      confirmButton.className = "primary-button";
      confirmButton.textContent = "确认回答";
      confirmButton.addEventListener("click", () => reviewAnswer(answer, "confirm"));
      actions.append(confirmButton);
      const correctButton = document.createElement("button");
      correctButton.type = "button";
      correctButton.className = "secondary-button";
      correctButton.textContent = "修正并确认";
      correctButton.addEventListener("click", () => openAnswerEditor(card, answer, { reviewMode: true }));
      actions.append(correctButton);
      const rejectButton = document.createElement("button");
      rejectButton.type = "button";
      rejectButton.className = "text-button";
      rejectButton.textContent = "拒绝回答";
      rejectButton.addEventListener("click", () => reviewAnswer(answer, "reject"));
      actions.append(rejectButton);
      const retireButton = document.createElement("button");
      retireButton.type = "button";
      retireButton.className = "text-button";
      retireButton.textContent = "停用回答";
      retireButton.addEventListener("click", () => reviewAnswer(answer, "retire"));
      actions.append(retireButton);
    } else if (answer.status !== "retired") {
      const editButton = document.createElement("button");
      editButton.type = "button";
      editButton.className = "secondary-button";
      editButton.textContent = "编辑回答";
      editButton.addEventListener("click", () => openAnswerEditor(card, answer));
      actions.append(editButton);
      const retireButton = document.createElement("button");
      retireButton.type = "button";
      retireButton.className = "text-button";
      retireButton.textContent = "停用回答";
      retireButton.addEventListener("click", () => retireAnswer(answer));
      actions.append(retireButton);
    }
    card.append(heading, meta, quoteLabel, quote, details, evidence, actions);
    list.append(card);
  });
}

function outboundStatusText(summary, fallbackPolicy) {
  const createViewModel = window.createOutboundStatusViewModel;
  const formatLine = window.formatOutboundStatusLine;
  if (typeof createViewModel !== "function" || typeof formatLine !== "function") {
    return "外发状态：当前页面还无法读取策略状态";
  }
  const view = createViewModel(summary, fallbackPolicy);
  return `${view.statusLabel}：${formatLine(view)}`;
}

const OUTBOUND_POLICY_ERROR_CODES = new Set([
  "policy_confirmation_required",
  "policy_blocked",
  "outbound_gateway_required",
  "model_blocked",
]);

function outboundConfirmationRequired() {
  return Boolean(dashboard?.runtime_capabilities?.policy?.confirmation_required);
}

function outboundConfirmationMessage() {
  return "请先到“隐私边界”确认当前外发策略";
}

function openOutboundPolicySettings() {
  showView("privacy");
  window.setTimeout(() => {
    $("#privacy-policy-acknowledgement")?.focus({ preventScroll: true });
  }, 0);
}

function guardOutboundAction() {
  if (!outboundConfirmationRequired()) return false;
  showToast(outboundConfirmationMessage());
  openOutboundPolicySettings();
  return true;
}

function setOutboundActionAvailability(button, available, defaultTitle = "") {
  if (!button) return;
  const confirmationRequired = outboundConfirmationRequired();
  const busy = button.dataset.outboundBusy === "true";
  const disabled = confirmationRequired || !available || busy;
  button.disabled = disabled;
  button.setAttribute("aria-disabled", String(disabled));
  button.title = confirmationRequired ? outboundConfirmationMessage() : defaultTitle;
}

function outboundPolicyBlocked(error) {
  const payload = error?.payload && typeof error.payload === "object" ? error.payload : {};
  const code = String(error?.code || payload.error_code || "").trim();
  const message = String(payload.message || error?.message || "").trim();
  return OUTBOUND_POLICY_ERROR_CODES.has(code)
    || /策略|阻断|外发|创伤|拒绝|停用|资格/.test(message);
}

function outboundErrorReasons(error) {
  const payload = error?.payload && typeof error.payload === "object" ? error.payload : {};
  const code = String(error?.code || payload.error_code || "").trim();
  const reasons = Array.isArray(payload.blocked_reasons)
    ? payload.blocked_reasons.filter(Boolean).map((item) => String(item))
    : [];
  const message = String(payload.message || error?.message || "").trim();
  const looksLikePolicyReason = outboundPolicyBlocked(error)
    || /模型/.test(message);
  if (looksLikePolicyReason && message && !reasons.includes(message)) reasons.push(message);
  if (!reasons.length && code) reasons.push(code);
  return reasons;
}

function outboundErrorSummary(error, { status = "failed", processingMode = "local", extra = {} } = {}) {
  const payload = error?.payload && typeof error.payload === "object" ? error.payload : {};
  const policy = payload.policy && typeof payload.policy === "object" ? payload.policy : {};
  const runtimePolicy = dashboard?.runtime_capabilities?.policy || {};
  return {
    ...runtimePolicy,
    ...policy,
    ...extra,
    status,
    processing_mode: payload.processing_mode || (status === "blocked" ? "local" : processingMode),
    provider: payload.provider || policy.provider || runtimePolicy.provider,
    model: payload.model || policy.model || runtimePolicy.model,
    blocked_reasons: outboundErrorReasons(error),
  };
}

function renderOutboundStatus(elementId, summary, fallbackPolicy, options = {}) {
  const status = $(elementId);
  if (!status) return null;
  const createViewModel = window.createOutboundStatusViewModel;
  const formatLine = window.formatOutboundStatusLine;
  if (typeof createViewModel !== "function" || typeof formatLine !== "function") {
    status.textContent = outboundStatusText(summary, fallbackPolicy);
    return null;
  }

  const view = createViewModel(summary, fallbackPolicy, options);
  const baseClass = options.className
    || status.dataset.baseClass
    || status.className.replace(/\s+outbound-status--\S+/g, "").trim()
    || "outbound-status";
  status.dataset.baseClass = baseClass;
  status.className = `${baseClass} outbound-status--${view.status}`;
  status.dataset.status = view.status;
  if (view.operationId) status.dataset.operationId = view.operationId;
  else delete status.dataset.operationId;
  status.setAttribute("aria-busy", String(view.status === "processing"));
  status.replaceChildren();

  const heading = document.createElement("div");
  heading.className = "outbound-status-heading";
  const title = document.createElement("strong");
  title.textContent = "外发状态";
  const badge = document.createElement("span");
  badge.className = "outbound-status-badge ui-badge ui-badge--outline";
  badge.dataset.variant = ["failed", "blocked"].includes(view.status) ? "danger"
    : ["confirmation_required", "partial"].includes(view.status) ? "warning"
    : view.status === "processing" ? "info" : "secondary";
  badge.textContent = view.statusLabel;
  heading.append(title, badge);

  const details = document.createElement("p");
  details.className = "outbound-status-details";
  details.textContent = formatLine(view);
  status.append(heading, details);

  if (view.hasCounts) {
    const counts = document.createElement("p");
    counts.className = "outbound-status-counts";
    const countParts = [];
    if (view.counts.total) countParts.push(`共 ${view.counts.total}`);
    if (view.counts.completed) countParts.push(`已完成 ${view.counts.completed}`);
    if (view.counts.failed) countParts.push(`失败 ${view.counts.failed}`);
    if (view.counts.pending) countParts.push(`待处理 ${view.counts.pending}`);
    counts.textContent = countParts.join(" · ");
    status.append(counts);
  }

  if (view.reasons.length) {
    const reasons = document.createElement("p");
    reasons.className = "outbound-status-reasons";
    reasons.textContent = `未外发原因：${view.reasons.join("；")}`;
    status.append(reasons);
  }
  if (view.status === "confirmation_required") {
    const action = document.createElement("button");
    action.type = "button";
    action.className = "text-button outbound-status-action";
    action.textContent = "去隐私边界确认";
    action.addEventListener("click", openOutboundPolicySettings);
    status.append(action);
  }
  return view;
}

function renderAnswerOutboundStatus() {
  return renderOutboundStatus(
    "#answer-aggregate-policy-status",
    lastAnswerAggregationSummary,
    dashboard?.runtime_capabilities?.policy,
  );
}

function renderProfileOutboundStatus() {
  const profilePolicy = profileData?.outbound_policy || {};
  const dashboardPolicy = dashboard?.runtime_capabilities?.policy || {};
  return renderOutboundStatus(
    "#profile-outbound-policy-status",
    lastProfileOutboundSummary,
    { ...profilePolicy, ...dashboardPolicy },
  );
}

function renderExtractionOutboundStatus(summary = lastExtractionOutboundSummary, phase = "") {
  renderOutboundStatus(
    "#extraction-outbound-status",
    summary,
    dashboard?.runtime_capabilities?.policy,
    {
      phase,
      counts: extractionStreamState
        ? {
          completed: extractionStreamState.completedChunks,
          failed: extractionStreamState.failedChunks,
          pending: Math.max(
            0,
            (extractionStreamState.totalChunks || 0)
              - extractionStreamState.completedChunks
              - extractionStreamState.failedChunks,
          ),
          total: extractionStreamState.totalChunks,
        }
        : undefined,
    },
  );
}

function renderEmbeddingOutboundStatus(summary = lastEmbeddingOutboundSummary, phase = "") {
  return renderOutboundStatus(
    "#graph-outbound-status",
    summary,
    dashboard?.runtime_capabilities?.policy,
    { phase },
  );
}

function renderResources() {
  const list = $("#resource-list");
  const empty = $("#resource-empty");
  if (!list) return;
  const resources = Array.isArray(resourcesData?.resources) ? resourcesData.resources : [];
  list.replaceChildren();
  if (empty) empty.hidden = resources.length > 0;
  resources.forEach((resource) => {
    const card = document.createElement("article");
    card.className = "resource-card";
    card.dataset.resourceId = resource.id || "";
    const heading = document.createElement("div");
    heading.className = "resource-card-heading";
    const title = document.createElement("h2");
    title.textContent = resource.name || "未命名资源";
    const badge = document.createElement("span");
    badge.className = "resource-status-badge ui-badge";
    badge.dataset.variant = "success";
    badge.textContent = resource.verification_status === "user_corrected" ? "你修正过" : "你确认过";
    heading.append(title, badge);

    const meta = document.createElement("p");
    meta.className = "resource-meta";
    meta.textContent = [
      resourceTypeLabel(resource.resource_type),
      resource.status === "active" ? "仍可使用" : "已停用",
      `${(resource.evidence_event_ids || []).length} 条事件证据`,
    ].join(" · ");

    const effect = document.createElement("p");
    effect.className = "resource-effect-note";
    effect.textContent = resource.effect
      ? `记录的作用：${resource.effect}`
      : "尚未判断实际效果。";

    const details = document.createElement("div");
    details.className = "resource-card-details";
    [
      ["适用情绪", resource.helps_with_emotion],
      ["适用情境", resource.helps_with_condition],
      ["使用条件", resource.usage_condition_details],
      ["有效时机", resource.effective_when],
      ["无效或副作用", resource.ineffective_when],
      ["感知有效性", resource.perceived_effectiveness ? `${resource.perceived_effectiveness}/5` : ""],
    ].forEach(([label, value]) => {
      const values = Array.isArray(value) ? value.filter(Boolean).join("、") : String(value || "").trim();
      if (!values) return;
      const row = document.createElement("div");
      row.className = "resource-detail-row";
      const key = document.createElement("span");
      key.textContent = label;
      const text = document.createElement("p");
      text.textContent = values;
      row.append(key, text);
      details.append(row);
    });

    const patternRelations = renderResourcePatternRelations(resource);
    const patternReview = renderPatternResourceReview(resource);

    const usageSection = document.createElement("section");
    usageSection.className = "resource-usage-events";
    const usageHeading = document.createElement("strong");
    usageHeading.textContent = "出现 / 使用过的事件";
    usageSection.append(usageHeading);
    const usageList = document.createElement("div");
    usageList.className = "resource-usage-list";
    const usages = Array.isArray(resource.usage_events) ? resource.usage_events : [];
    if (!usages.length) {
      const note = document.createElement("span");
      note.className = "resource-usage-empty";
      note.textContent = "暂时没有可回看的事件证据";
      usageList.append(note);
    } else {
      usages.forEach(({ event, edge }) => {
        if (!event) return;
        const usage = document.createElement("div");
        usage.className = "resource-usage-row";
        const eventButton = document.createElement("button");
        eventButton.type = "button";
        eventButton.className = "resource-event-link";
        eventButton.textContent = event.title || event.summary || event.id || "关联事件";
        eventButton.addEventListener("click", () => openGraphEvent(event.id));
        const evidence = document.createElement("span");
        evidence.textContent = edge?.properties?.evidence_text || event.summary || "已记录使用证据";
        usage.append(eventButton, evidence);
        usageList.append(usage);
      });
    }
    usageSection.append(usageList);
    const effectSection = document.createElement("section");
    effectSection.className = "resource-effect-history";
    const effectHeading = document.createElement("strong");
    effectHeading.textContent = "效果判断与改判历史";
    effectSection.append(effectHeading);
    const effects = Array.isArray(resource.effects) ? resource.effects : [];
    if (effects.length) {
      const history = document.createElement("div");
      history.className = "resource-effect-history-list";
      effects.forEach((entry) => {
        const row = document.createElement("article");
        row.className = `resource-effect-row ${entry.status === "active" ? "active" : "retired"}`;
        const label = document.createElement("strong");
        label.textContent = entry.effect_decision === "effective" ? "有效" : "无效 / 有副作用";
        const context = document.createElement("span");
        context.textContent = `情境：${formatResourceEffectContext(entry.effect_context)}`;
        const evidenceText = document.createElement("p");
        evidenceText.textContent = entry.evidence_text || "未填写补充依据";
        const status = document.createElement("small");
        status.textContent = entry.status === "active" ? "当前判断" : "历史判断（已改判）";
        const actions = document.createElement("div");
        actions.className = "resource-effect-row-actions";
        const rejudge = document.createElement("button");
        rejudge.type = "button";
        rejudge.className = "text-button";
        rejudge.textContent = "用这条情境重新判断";
        rejudge.addEventListener("click", () => {
          const form = $(".resource-effect-form", card);
          if (!form) return;
          $("select[data-effect-field=event_id]", form).value = entry.event?.id || "";
          $("input[data-effect-field=effect_context]", form).value = formatResourceEffectContext(entry.effect_context);
          $("textarea[data-effect-field=evidence_text]", form).value = entry.evidence_text || "";
          form.dataset.effectContextKey = entry.effect_context_key || "";
          form.dataset.effectContextValue = JSON.stringify(entry.effect_context ?? "");
          form.dataset.effectContextDisplay = formatResourceEffectContext(entry.effect_context);
          form.scrollIntoView({ behavior: "smooth", block: "center" });
          $("textarea[data-effect-field=evidence_text]", form).focus();
        });
        actions.append(rejudge);
        row.append(label, status, context, evidenceText, actions);
        const revisions = Array.isArray(entry.revisions) ? entry.revisions : [];
        if (revisions.length) {
          const revisionList = document.createElement("div");
          revisionList.className = "resource-effect-revisions";
          const revisionHeading = document.createElement("small");
          revisionHeading.textContent = "证据修订记录";
          revisionList.append(revisionHeading);
          revisions.forEach((revision, index) => {
            const revisionItem = document.createElement("p");
            const time = revision.changed_at ? new Date(revision.changed_at).toLocaleString() : "";
            const decisionLabel = revision.effect_decision === "effective" ? "有效" : revision.effect_decision === "ineffective" ? "无效 / 有副作用" : "";
            const actionLabel = revision.action === "rejudge" ? "改判" : revision.action === "correct" ? "修正文案" : revision.action === "confirm" ? "确认" : "";
            const details = [time, actionLabel, decisionLabel].filter(Boolean).join(" · ");
            const evidenceLabel = revision.evidence_text || "未填写补充依据";
            revisionItem.textContent = `${index + 1}. ${details}${details ? "：" : ""}${evidenceLabel}`;
            revisionList.append(revisionItem);
          });
          row.append(revisionList);
        }
        history.append(row);
      });
      effectSection.append(history);
    }
    const form = document.createElement("form");
    form.className = "resource-effect-form";
    form.dataset.resourceId = resource.id || "";
    form.setAttribute("aria-label", "记录资源情境效果");
    const formTitle = document.createElement("span");
    formTitle.textContent = "记录这项资源在某次事件中的效果";
    const makeEffectFieldLabel = (labelText, control) => {
      const label = document.createElement("label");
      label.append(document.createTextNode(labelText), control);
      return label;
    };
    const eventSelect = document.createElement("select");
    eventSelect.dataset.effectField = "event_id";
    const eventPlaceholder = document.createElement("option");
    eventPlaceholder.value = "";
    eventPlaceholder.textContent = "选择使用事件";
    eventSelect.append(eventPlaceholder);
    usages.forEach(({ event }) => {
      if (!event?.id) return;
      const option = document.createElement("option");
      option.value = event.id;
      option.textContent = event.title || event.summary || event.id;
      eventSelect.append(option);
    });
    const contextInput = document.createElement("input");
    contextInput.type = "text";
    contextInput.maxLength = 500;
    contextInput.dataset.effectField = "effect_context";
    contextInput.placeholder = "效果情境（必填，例如：睡前焦虑时）";
    const evidenceInput = document.createElement("textarea");
    evidenceInput.maxLength = 2_000;
    evidenceInput.dataset.effectField = "evidence_text";
    evidenceInput.placeholder = "依据（选填，可记录这次实际发生了什么）";
    const effectActions = document.createElement("div");
    effectActions.className = "resource-effect-form-actions";
    [
      ["effective", "确认有效", "primary-button"],
      ["ineffective", "确认无效 / 有副作用", "secondary-button"],
    ].forEach(([decision, labelText, className]) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = className;
      button.textContent = labelText;
      button.addEventListener("click", () => submitResourceEffectReview(form, resource, decision));
      effectActions.append(button);
    });
    form.append(
      formTitle,
      makeEffectFieldLabel("使用事件", eventSelect),
      makeEffectFieldLabel("效果情境", contextInput),
      makeEffectFieldLabel("补充依据（选填）", evidenceInput),
      effectActions,
    );
    contextInput.addEventListener("input", () => {
      if (form.dataset.effectContextDisplay !== contextInput.value) {
        form.dataset.effectContextKey = "";
        form.dataset.effectContextValue = "";
        form.dataset.effectContextDisplay = "";
      }
    });
    effectSection.append(form);
    card.append(heading, meta, effect);
    if (details.childElementCount) {
      const extra = document.createElement("details");
      extra.className = "resource-extra-details";
      const summary = document.createElement("summary");
      summary.textContent = "查看适用条件与细节";
      extra.append(summary, details);
      card.append(extra);
    }
    if (patternRelations) card.append(patternRelations);
    if (patternReview) card.append(patternReview);
    card.append(usageSection, effectSection);
    list.append(card);
  });
}

function patternResourceRelationEdges(nodeId) {
  if (!nodeId) return [];
  return (Array.isArray(graphData?.edges) ? graphData.edges : [])
    .filter((edge) => (
      edge?.edge_type === "pattern_resource"
      && (edge.source_id === nodeId || edge.target_id === nodeId)
    ));
}

function patternResourceRelationFields(relation, fallbackEdge = null) {
  const raw = relation && typeof relation === "object" ? relation : {};
  const edge = raw.edge && typeof raw.edge === "object"
    ? raw.edge
    : (raw.edge_type ? raw : fallbackEdge || {});
  const properties = raw.properties && typeof raw.properties === "object"
    ? raw.properties
    : (edge.properties && typeof edge.properties === "object" ? edge.properties : {});
  const evidenceItems = Array.isArray(raw.evidence_items)
    ? raw.evidence_items
    : (Array.isArray(properties.evidence_items) ? properties.evidence_items : []);
  const currentItems = evidenceItems.filter((item) => item && item.status !== "retired" && item.status !== "rejected");
  const current = currentItems.at(-1) || evidenceItems.at(-1) || {};
  const pattern = raw.pattern || raw.pattern_node || null;
  const resource = raw.resource || raw.resource_node || null;
  const reviewState = raw.review_state || edge.review_state || raw.status || edge.status || current.status || "";
  return {
    ...raw,
    edge,
    properties,
    pattern,
    resource,
    pattern_id: raw.pattern_id || pattern?.id || edge.source_id || "",
    resource_id: raw.resource_id || resource?.id || edge.target_id || "",
    relation_id: raw.relation_id || current.relation_id || properties.relation_id || edge.id || "",
    status: reviewState,
    review_state: reviewState,
    review_anomaly: [
      ...(Array.isArray(raw.review_anomaly) ? raw.review_anomaly : []),
      ...(Array.isArray(edge.review_anomaly) ? edge.review_anomaly : []),
      ...(Array.isArray(properties.edge_contract_anomalies) ? properties.edge_contract_anomalies : []),
    ].filter((item, index, values) => String(item || "").trim() && values.indexOf(item) === index),
    historical_review_state: raw.historical_review_state || edge.historical_review_state || "",
    relationship_evidence: raw.relationship_evidence ?? current.relationship_evidence ?? properties.relationship_evidence,
    applicability_conditions: raw.applicability_conditions ?? current.applicability_conditions ?? properties.applicability_conditions,
    review_record_id: raw.review_record_id || current.review_record_id || properties.review_record_id,
    review_action: raw.review_action || current.review_action || properties.review_action,
    evidence_event_ids: raw.evidence_event_ids || current.evidence_event_ids || properties.evidence_event_ids || [],
    pattern_version: raw.pattern_version || current.pattern_version || properties.pattern_version,
    resource_version: raw.resource_version || current.resource_version || properties.resource_version,
  };
}

function graphPatternResourceRelationsForNode(node) {
  const nodeId = typeof node === "string" ? node : node?.id;
  const currentNode = typeof node === "string"
    ? graphData.nodes.find((item) => item.id === node)
    : node;
  return patternResourceRelationEdges(nodeId).map((edge) => {
    const patternNode = graphData.nodes.find((item) => item.id === edge.source_id) || (currentNode?.type === "pattern_belief" ? currentNode : null);
    const resourceNode = graphData.nodes.find((item) => item.id === edge.target_id) || (currentNode?.type === "resource" ? currentNode : null);
    return patternResourceRelationFields({ edge, pattern: patternNode, resource: resourceNode });
  });
}

function resourcePatternRelations(resource) {
  const direct = [
    ...(Array.isArray(resource?.pattern_relations) ? resource.pattern_relations : []),
    ...(Array.isArray(resource?.pattern_resources) ? resource.pattern_resources : []),
    ...(Array.isArray(resource?.pattern_resource_relations) ? resource.pattern_resource_relations : []),
  ];
  const graph = graphPatternResourceRelationsForNode(resource?.id);
  const seen = new Set();
  return [...direct, ...graph]
    .map((relation) => patternResourceRelationFields(relation))
    .filter((relation) => {
      if (resource?.id && relation.resource_id && relation.resource_id !== resource.id) return false;
      const key = relation.relation_id || `${relation.pattern_id}:${relation.resource_id}`;
      if (!key || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
}

function formatPatternResourceValue(value) {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value.trim();
  if (Array.isArray(value)) {
    return value.map((item) => formatPatternResourceValue(item)).filter(Boolean).join("、");
  }
  if (typeof value === "object") {
    try { return JSON.stringify(value); } catch { return String(value); }
  }
  return String(value);
}

function patternResourceStatusLabel(value) {
  return {
    confirmed: "已确认",
    pending: "待审核",
    rejected: "已拒绝",
    retired: "已停用",
    proposed: "候选",
  }[value] || statusLabel(value) || "未标注状态";
}

function patternResourceNodeLabel(node, fallback) {
  return node?.label
    || node?.pattern_name
    || node?.name
    || node?.payload?.pattern_name
    || node?.payload?.name
    || fallback
    || "未命名对象";
}

function createPatternResourceRelationRow(relation, currentNodeId = "") {
  const row = document.createElement("div");
  row.className = "pattern-resource-relation-row";
  const patternId = relation.pattern_id || relation.pattern?.id || "";
  const resourceId = relation.resource_id || relation.resource?.id || "";
  const currentNode = graphData.nodes.find((node) => node.id === currentNodeId);
  const isPattern = currentNode?.type === "pattern_belief" || (currentNodeId && currentNodeId === patternId);
  const counterpart = isPattern
    ? (graphData.nodes.find((node) => node.id === resourceId) || relation.resource)
    : (graphData.nodes.find((node) => node.id === patternId) || relation.pattern);
  const counterpartId = counterpart?.id || (isPattern ? resourceId : patternId);
  const titleText = patternResourceNodeLabel(
    counterpart,
    isPattern ? relation.resource?.name : relation.pattern?.pattern_name,
  );
  const title = counterpartId ? document.createElement("button") : document.createElement("span");
  if (counterpartId) {
    title.type = "button";
    title.className = "pattern-resource-link";
    title.addEventListener("click", () => openGraphNode(counterpartId));
  } else {
    title.className = "pattern-resource-link-label";
  }
  title.textContent = titleText;
  const status = document.createElement("small");
  status.className = "pattern-resource-relation-status";
  status.textContent = patternResourceStatusLabel(relation.status);
  const evidence = document.createElement("p");
  evidence.className = "pattern-resource-relation-evidence";
  const evidenceText = formatPatternResourceValue(relation.relationship_evidence);
  evidence.textContent = evidenceText ? `关系证据：${evidenceText}` : "关系证据：暂未补充";
  const applicability = document.createElement("p");
  applicability.className = "pattern-resource-relation-applicability";
  const applicabilityText = formatPatternResourceValue(relation.applicability_conditions);
  applicability.textContent = applicabilityText ? `适用条件：${applicabilityText}` : "适用条件：暂未补充";
  const heading = document.createElement("div");
  heading.className = "pattern-resource-relation-heading";
  heading.append(title, status);
  row.append(heading, evidence, applicability);
  return row;
}

function renderResourcePatternRelations(resource) {
  const section = document.createElement("section");
  section.className = "resource-pattern-relations";
  const heading = document.createElement("strong");
  heading.textContent = "关联的长期模式";
  section.append(heading);
  const list = document.createElement("div");
  list.className = "resource-pattern-relation-list";
  const relations = resourcePatternRelations(resource);
  if (!relations.length) {
    const empty = document.createElement("p");
    empty.className = "resource-pattern-relations-empty";
    empty.textContent = "尚未确认与长期模式的关系。";
    list.append(empty);
  } else {
    relations.forEach((relation) => list.append(createPatternResourceRelationRow(relation, resource?.id)));
  }
  section.append(list);
  return section;
}

function renderPatternResourceRelations(detail, node) {
  const relations = graphPatternResourceRelationsForNode(node);
  if (!relations.length) return;
  const section = document.createElement("div");
  section.className = "node-field-group pattern-resource-relations";
  const heading = document.createElement("strong");
  heading.textContent = node.type === "pattern_belief" ? "关联资源" : "关联的长期模式";
  section.append(heading);
  relations.forEach((relation) => section.append(createPatternResourceRelationRow(relation, node.id)));
  detail.append(section);
}

function confirmedPatternOptions() {
  const candidates = [
    ...(Array.isArray(dashboard?.patterns) ? dashboard.patterns : []),
    ...(Array.isArray(graphData?.nodes) ? graphData.nodes.filter((node) => node.type === "pattern_belief") : []),
  ];
  const byId = new Map();
  candidates.forEach((pattern) => {
    if (!pattern?.id || byId.has(pattern.id)) return;
    const payload = pattern.payload || {};
    const verification = pattern.verification_status || payload.verification_status;
    const reviewState = pattern.review_state || payload.review_state;
    const userVerified = pattern.user_verified === true || payload.user_verified === true;
    const confirmed = userVerified
      || ["user_confirmed", "user_corrected"].includes(verification)
      || reviewState === "confirmed";
    const status = pattern.status || payload.status;
    if (confirmed && status !== "retired" && status !== "rejected") byId.set(pattern.id, pattern);
  });
  return [...byId.values()].sort((left, right) => patternResourceNodeLabel(left, "").localeCompare(
    patternResourceNodeLabel(right, ""),
    "zh-CN",
  ));
}

function patternResourceRelationForPattern(resource, patternId) {
  return resourcePatternRelations(resource).find((relation) => relation.pattern_id === patternId) || null;
}

function patternResourceReviewActionLabel(action) {
  return {
    confirm: "确认关系",
    correct: "修正关系",
    reject: "拒绝关系",
    retire: "停用关系",
    reopen: "重新确认",
  }[action] || action;
}

function renderPatternResourceReview(resource) {
  const patterns = confirmedPatternOptions();
  const section = document.createElement("section");
  section.className = "resource-pattern-review";
  const heading = document.createElement("strong");
  heading.textContent = "确认与长期模式的关系";
  const hint = document.createElement("span");
  hint.className = "resource-pattern-review-hint";
  hint.textContent = "只有你明确确认后才会建立关系；同一事件中同时出现，不会自动建边。";
  section.append(heading, hint);
  if (!patterns.length) {
    const empty = document.createElement("p");
    empty.className = "resource-pattern-review-empty";
    empty.textContent = "暂无可关联的已确认长期模式。先确认一条长期模式，再回来建立关系。";
    section.append(empty);
    return section;
  }

  const form = document.createElement("form");
  form.className = "resource-pattern-review-form";
  form.dataset.resourceId = resource?.id || "";

  const patternField = document.createElement("label");
  patternField.textContent = "长期模式";
  const patternSelect = document.createElement("select");
  patternSelect.dataset.patternResourceField = "pattern_id";
  patternSelect.required = true;
  patterns.forEach((pattern) => {
    const option = document.createElement("option");
    option.value = pattern.id;
    option.textContent = patternResourceNodeLabel(pattern, pattern.id);
    patternSelect.append(option);
  });
  patternField.append(patternSelect);

  const evidenceField = document.createElement("label");
  evidenceField.textContent = "关系证据";
  const evidenceInput = document.createElement("textarea");
  evidenceInput.dataset.patternResourceField = "relationship_evidence";
  evidenceInput.maxLength = 2_000;
  evidenceInput.required = true;
  evidenceInput.placeholder = "为什么这项资源与这个长期模式有关？（必填）";
  evidenceField.append(evidenceInput);

  const conditionsField = document.createElement("label");
  conditionsField.textContent = "适用条件";
  const conditionsInput = document.createElement("textarea");
  conditionsInput.dataset.patternResourceField = "applicability_conditions";
  conditionsInput.maxLength = 1_000;
  conditionsInput.required = true;
  conditionsInput.placeholder = "在什么情境下适用？（必填）";
  conditionsField.append(conditionsInput);

  const actionField = document.createElement("label");
  actionField.textContent = "审核动作";
  const actionSelect = document.createElement("select");
  actionSelect.dataset.patternResourceField = "action";
  ["confirm", "correct", "reject", "retire", "reopen"].forEach((action) => {
    const option = document.createElement("option");
    option.value = action;
    option.textContent = patternResourceReviewActionLabel(action);
    actionSelect.append(option);
  });
  actionField.append(actionSelect);

  const clearEvidenceField = document.createElement("label");
  clearEvidenceField.className = "resource-pattern-review-clear";
  const clearEvidenceInput = document.createElement("input");
  clearEvidenceInput.type = "checkbox";
  clearEvidenceInput.dataset.patternResourceField = "clear_evidence";
  const clearEvidenceText = document.createElement("span");
  clearEvidenceText.textContent = "清除已失效的事件证据，改用当前用户断言重新确认";
  clearEvidenceField.append(clearEvidenceInput, clearEvidenceText);

  const formHint = document.createElement("small");
  formHint.className = "resource-pattern-review-status";
  const actions = document.createElement("div");
  actions.className = "resource-pattern-review-actions";
  const submit = document.createElement("button");
  submit.type = "submit";
  submit.className = "primary-button";
  submit.textContent = "保存关系审核";
  actions.append(submit);
  form.append(patternField, evidenceField, conditionsField, actionField, clearEvidenceField, formHint, actions);

  const sync = () => {
    const relation = patternResourceRelationForPattern(resource, patternSelect.value);
    form.dataset.relationId = relation?.relation_id || "";
    evidenceInput.value = formatPatternResourceValue(relation?.relationship_evidence);
    conditionsInput.value = formatPatternResourceValue(relation?.applicability_conditions);
    const evidenceNeedsReview = relation?.evidence_review_status === "needs_review";
    const endpointVersionChanged = ["pattern_version_changed", "resource_version_changed"]
      .includes(relation?.evidence_review_reason);
    const evidenceNeedsReset = evidenceNeedsReview && !endpointVersionChanged;
    clearEvidenceField.hidden = !evidenceNeedsReset;
    if (!evidenceNeedsReset) clearEvidenceInput.checked = false;
    if (relation) {
      const existingAction = ["rejected", "retired"].includes(relation.status) ? "reopen" : "correct";
      actionSelect.value = existingAction;
      formHint.textContent = evidenceNeedsReset
        ? `当前关系：${patternResourceStatusLabel(relation.status)}；事件证据已失效，请清除旧证据后重新确认，或直接拒绝/停用。`
        : endpointVersionChanged
          ? `当前关系：${patternResourceStatusLabel(relation.status)}；端点版本已更新，重新确认时会保留有效事件证据。`
          : `当前关系：${patternResourceStatusLabel(relation.status)}；可修正、拒绝、停用或重新确认。`;
    } else {
      actionSelect.value = "confirm";
      formHint.textContent = "还没有关系记录；保存后才会写入模式—资源边。";
    }
  };
  patternSelect.addEventListener("change", sync);
  form.addEventListener("submit", (event) => submitPatternResourceReview(event, form, resource, patterns));
  section.append(form);
  sync();
  return section;
}

async function submitPatternResourceReview(event, form, resource, patterns) {
  event.preventDefault();
  const patternId = $("[data-pattern-resource-field=pattern_id]", form)?.value || "";
  const action = $("[data-pattern-resource-field=action]", form)?.value || "confirm";
  const evidence = $("[data-pattern-resource-field=relationship_evidence]", form)?.value?.trim() || "";
  const conditions = $("[data-pattern-resource-field=applicability_conditions]", form)?.value?.trim() || "";
  const clearEvidence = $("[data-pattern-resource-field=clear_evidence]", form)?.checked === true;
  const relation = patternResourceRelationForPattern(resource, patternId);
  if (!patternId || !resource?.id) {
    showToast("请先选择长期模式和资源");
    return;
  }
  if ((!evidence || !conditions) && !relation) {
    showToast("请填写关系证据和适用条件");
    return;
  }
  if (["confirm", "correct", "reopen"].includes(action) && (!evidence || !conditions)) {
    showToast("确认、修正和重新确认都需要关系证据与适用条件");
    return;
  }
  const endpointVersionChanged = ["pattern_version_changed", "resource_version_changed"]
    .includes(relation?.evidence_review_reason);
  if (relation?.evidence_review_status === "needs_review"
    && !endpointVersionChanged
    && ["confirm", "correct", "reopen"].includes(action)
    && !clearEvidence) {
    showToast("关系证据已失效，请勾选清除旧事件证据后重新确认");
    return;
  }
  const pattern = patterns.find((item) => item.id === patternId) || {};
  const payload = {
    user_id: USER_ID,
    pattern_id: patternId,
    resource_id: resource.id,
    action,
    relationship_evidence: evidence,
    applicability_conditions: conditions,
    evidence_event_ids: relation?.evidence_event_ids || [],
    clear_evidence: clearEvidence,
  };
  const patternVersion = pattern.updated_at || relation?.pattern_version;
  const resourceVersion = resource.updated_at || relation?.resource_version;
  if (patternVersion) payload.expected_pattern_version = patternVersion;
  if (resourceVersion) payload.expected_resource_version = resourceVersion;
  workbenchSession.setUnderstandingFocus?.({ type: "resource", id: resource.id });
  const submit = $("button[type=submit]", form);
  if (submit) {
    submit.disabled = true;
    submit.setAttribute("aria-busy", "true");
  }
  try {
    await api(`/api/patterns/${encodeURIComponent(patternId)}/resources/${encodeURIComponent(resource.id)}`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    showToast(`${patternResourceReviewActionLabel(action)}已保存`);
    await refreshUnderstandingAfterWrite("resources", ["graph", "profile"]);
  } catch (error) {
    showApiError(error);
    if (submit) {
      submit.disabled = false;
      submit.removeAttribute("aria-busy");
    }
  }
}

function formatResourceEffectContext(value) {
  if (value == null) return "";
  if (typeof value === "string") return value;
  try { return JSON.stringify(value); } catch { return String(value); }
}

async function submitResourceEffectReview(form, resource, decision) {
  if (form.dataset.reviewBusy === "true") return;
  const eventId = $("[data-effect-field=event_id]", form)?.value || "";
  const context = $("[data-effect-field=effect_context]", form)?.value?.trim() || "";
  const evidence = $("[data-effect-field=evidence_text]", form)?.value?.trim() || "";
  if (!eventId || !context) {
    showToast("请先选择事件并填写效果情境");
    return;
  }
  let contextValue = context;
  if (form.dataset.effectContextValue) {
    try { contextValue = JSON.parse(form.dataset.effectContextValue); } catch { /* keep text input */ }
  }
  const payload = {
    user_id: USER_ID,
    event_id: eventId,
    effect_decision: decision,
    effect_context: contextValue,
    evidence_text: evidence,
    action: form.dataset.effectContextKey ? "rejudge" : "confirm",
  };
  if (form.dataset.effectContextKey) payload.effect_context_key = form.dataset.effectContextKey;
  workbenchSession.setUnderstandingFocus?.({ type: "resource", id: resource.id });
  setInsightReviewBusy(form, true);
  try {
    await api(`/api/resources/${encodeURIComponent(resource.id)}/effects/review`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    showToast(decision === "effective" ? "已记录这次情境下有效" : "已记录这次情境下无效");
    form.dataset.effectContextKey = "";
    form.dataset.effectContextValue = "";
    await refreshUnderstandingAfterWrite("resources", ["graph", "profile"]);
  } catch (error) {
    showApiError(error);
  } finally {
    setInsightReviewBusy(form, false);
  }
}

function renderAnswerEvidenceOptions(select, selectedIds = [], extraEvents = []) {
  if (!select) return;
  const selected = new Set(selectedIds || []);
  const events = new Map();
  (Array.isArray(dashboard?.events) ? dashboard.events : []).forEach((event) => events.set(event.id, event));
  (Array.isArray(extraEvents) ? extraEvents : []).forEach((event) => {
    if (event?.id && !events.has(event.id)) events.set(event.id, event);
  });
  select.replaceChildren();
  if (!events.size) {
    const empty = document.createElement("option");
    empty.disabled = true;
    empty.textContent = "暂无可关联事件";
    select.append(empty);
    return;
  }
  events.forEach((event) => {
    const option = document.createElement("option");
    option.value = event.id;
    option.textContent = event.title || event.summary || event.id;
    option.selected = selected.has(event.id);
    select.append(option);
  });
}

function openAnswerEditor(card, answer, options = {}) {
  const activeEditor = $(".answer-inline-editor");
  if (activeEditor && !card.contains(activeEditor) && !guardUnderstandingNavigation()) return;
  const createForm = $("#answer-create-form");
  if (createForm && !createForm.hidden && !card.contains(createForm) && !guardUnderstandingNavigation()) return;
  const existing = $(".answer-inline-editor", card);
  if (existing) {
    existing.querySelector("textarea")?.focus();
    return;
  }
  workbenchSession.setUnderstandingFocus?.({ type: "answer", id: answer.id });
  const editor = document.createElement("form");
  editor.className = "answer-editor answer-inline-editor";
  const contentLabel = document.createElement("label");
  contentLabel.textContent = "回答内容";
  const content = document.createElement("textarea");
  content.maxLength = 2000;
  content.required = true;
  content.value = answer.answer_contents || "";
  contentLabel.append(content);
  const evidenceLabel = document.createElement("label");
  evidenceLabel.textContent = "证据说明";
  const evidenceText = document.createElement("textarea");
  evidenceText.maxLength = 2000;
  evidenceText.required = true;
  evidenceText.value = answer.evidence_text || "";
  evidenceLabel.append(evidenceText);
  const eventLabel = document.createElement("label");
  eventLabel.textContent = "补充关联事件（可多选）";
  const eventSelect = document.createElement("select");
  eventSelect.multiple = true;
  eventSelect.size = 4;
  renderAnswerEvidenceOptions(
    eventSelect,
    answer.evidence_event_ids || answer.source_event_ids || [],
    answer.evidence_events || [],
  );
  eventLabel.append(eventSelect);
  const actions = document.createElement("div");
  actions.className = "answer-editor-actions";
  const save = document.createElement("button");
  save.type = "submit";
  save.className = "primary-button";
  save.textContent = "保存修订";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "secondary-button";
  cancel.textContent = "取消";
  actions.append(save, cancel);
  editor.append(contentLabel, evidenceLabel, eventLabel, actions);
  answerEditingState = {
    content: answer.answer_contents || "",
    evidence: answer.evidence_text || "",
    events: [...(answer.evidence_event_ids || answer.source_event_ids || [])].sort().join("\n"),
  };
  cancel.addEventListener("click", () => {
    editor.remove();
    answerEditingState = null;
  });
  editor.addEventListener("submit", async (event) => {
    event.preventDefault();
    save.disabled = true;
    try {
      const reviewMode = Boolean(options.reviewMode);
      await api(
        reviewMode
          ? `/api/answers/${encodeURIComponent(answer.id)}/confirm`
          : `/api/answers/${encodeURIComponent(answer.id)}/update`,
        {
          method: "POST",
          body: JSON.stringify({
            user_id: USER_ID,
            answer_contents: content.value,
            evidence_text: evidenceText.value,
            evidence_event_ids: [...eventSelect.selectedOptions].map((option) => option.value),
            ...(reviewMode ? { action: "correct", expected_updated_at: answer.updated_at } : {}),
          }),
        },
      );
      showToast(reviewMode ? "回答已修正并确认" : "回答记忆已修订");
      answerEditingState = null;
      await refreshUnderstandingAfterWrite("answers", ["graph", "profile"]);
    } catch (error) {
      showApiError(error);
      save.disabled = false;
      content.focus();
    }
  });
  card.append(editor);
  content.focus();
}

async function retireAnswer(answer) {
  if (!window.confirm("确认停用这条回答？历史来源和修订记录会保留。")) return;
  workbenchSession.setUnderstandingFocus?.({ type: "answer", id: answer.id });
  try {
    await api(`/api/answers/${encodeURIComponent(answer.id)}/retire`, {
      method: "POST",
      body: JSON.stringify({ user_id: USER_ID }),
    });
    showToast("回答记忆已停用");
    await refreshUnderstandingAfterWrite("answers", ["graph", "profile"]);
  } catch (error) {
    showApiError(error);
  }
}

async function reviewAggregatedAnswer(answer, decision) {
  const prompt = decision === "yes"
    ? "确认把这条跨事件归纳写入回答记忆吗？"
    : "暂不采用这条跨事件归纳吗？历史证据仍会保留。";
  if (!window.confirm(prompt)) return;
  workbenchSession.setUnderstandingFocus?.({ type: "answer", id: answer.id });
  try {
    await api(`/api/answers/${encodeURIComponent(answer.id)}/confirm`, {
      method: "POST",
      body: JSON.stringify({ user_id: USER_ID, decision }),
    });
    showToast(decision === "yes" ? "整体归纳已确认" : "整体归纳已暂不采用");
    await refreshUnderstandingAfterWrite("answers", ["graph", "profile"]);
  } catch (error) {
    showApiError(error);
  }
}

async function reviewAnswer(answer, action) {
  const copy = {
    confirm: "确认把这条事件回答纳入后续归纳吗？",
    reject: "拒绝这条事件回答吗？历史来源仍会保留。",
    retire: "停用这条事件回答吗？历史来源仍会保留。",
  }[action] || "确认执行这项回答审核吗？";
  if (!window.confirm(copy)) return;
  workbenchSession.setUnderstandingFocus?.({ type: "answer", id: answer.id });
  try {
    await api(`/api/answers/${encodeURIComponent(answer.id)}/confirm`, {
      method: "POST",
      body: JSON.stringify({
        user_id: USER_ID,
        action,
        expected_updated_at: answer.updated_at,
      }),
    });
    showToast(
      action === "confirm" ? "回答已确认" : action === "retire" ? "回答已停用" : "回答已拒绝",
    );
    await refreshUnderstandingAfterWrite("answers", ["graph", "profile"]);
  } catch (error) {
    showApiError(error);
  }
}

function appendAnswerDetail(container, label, values) {
  const items = Array.isArray(values) ? values.filter(Boolean) : [];
  if (!items.length) return;
  const row = document.createElement("div");
  row.className = "answer-detail-row";
  const title = document.createElement("span");
  title.textContent = label;
  const content = document.createElement("span");
  content.textContent = items.join("、");
  row.append(title, content);
  container.append(row);
}

function answerScopeLabel(value) {
  return {
    single_event: "单次事件",
    repeated_pattern: "反复规律",
    relationship: "关系",
    career: "职业",
    self_worth: "自我价值",
    body_regulation: "身体调节",
  }[value] || value || "未分类";
}

function answerTypeLabel(value) {
  return {
    reframe: "重新理解",
    action_plan: "行动计划",
    acceptance: "接纳",
    boundary: "边界",
    value_anchor: "价值锚点",
    soothing: "安抚",
  }[value] || value || "回答";
}

function answerStatusLabel(status, answerStatus) {
  return {
    active: "已写入·待复核",
    pending: "待确认",
    revised: "已修订",
    needs_review: "需要复核",
    retired: "已停用",
  }[status] || {
    hypothesis: "假设",
    trying: "尝试中",
    validated: "已验证",
    revised: "已修订",
    retired: "已停用",
  }[answerStatus] || "已写入";
}

async function runMemoryStoreMutation(operation, fallbackMessage) {
  if (memoryStoreBusy) return;
  memoryStoreBusy = true;
  renderMemoryStore();
  try {
    const result = await operation();
    showToast(result.message || fallbackMessage);
    await loadDashboard();
  } catch (error) {
    showApiError(error);
  } finally {
    memoryStoreBusy = false;
    renderMemoryStore();
  }
}

function resetWorkbenchState() {
  graphPatternPanelUserToggled = false;
  eventJourneyOrigin = null;
  eventJourneyStack = [];
  $(".simulation-flow").hidden = true;
  $(".simulation-state-pane").hidden = true;
  dashboard = null;
  insightQueueStage = workbenchSession.state.review.stage;
  selectedResourceCandidateId = null;
  resourceReviewUiState.clear();
  answersData = { answers: [] };
  resourcesData = { resources: [] };
  profileData = { profile: null, sections: {}, pending_candidates: [] };
  selectedProfileSection = workbenchSession.getUnderstandingState().profileSection;
  graphData = { nodes: [], edges: [] };
  graphExpansion = null;
  graphExpansionNodeId = null;
  graphExpansionLoading = false;
  selectedGraphNodeId = null;
  selectedGraphEdgeId = null;
  selectedPatternClusterId = null;
  selectedClusterEventId = null;
  selectedClusterPairId = null;
  selectedPersonId = null;
  selectedPersonDraftId = null;
  personSurface = "list";
  personMobileDetailOpen = false;
  identityMobileDetailOpen = false;
  personDraft = null;
  personDraftDirty = false;
  peopleDirectory = null;
  identityReviewData = null;
  personSearchQuery = "";
  showIgnoredPeople = false;
  personReviewBucket = "all";
  personReviewSearch = "";
  identityEventContextId = null;
  selectedIdentityCandidateId = null;
  selectedIdentityCandidateIds = new Set();
  identityReviewRequestSerial += 1;
  identityReviewLoadedPages = 1;
  identityActionBusy = false;
  workbenchSession.state.identity.selectedMentionIds.clear();
  workbenchSession.state.identity.reassignDrafts.clear();
  workbenchSession.state.identity.managementRequestGeneration += 1;
  workbenchSession.state.identity.mergeRequestGeneration += 1;
  workbenchSession.state.identity.cursor = null;
  workbenchSession.state.identity.generation = null;
  identityUndoState = null;
  personCardController.reset(workbenchSession.storeId);
  personManagementData = null;
  personManagementLoadingId = null;
  personManagementError = null;
  personManagementErrorPersonId = null;
  personReassignmentBusyMentionId = null;
  personMergeDraft = null;
  personMergePreviewBusy = false;
  personMergeCommitBusy = false;
  personMergeConflict = null;
  peopleArchiveData = null;
  rejectedReviewArchiveData = [];
  stoppedUnderstandingArchiveData = [];
  peopleArchiveLoading = false;
  peopleArchiveError = null;
  archiveRestoreBusyCandidateId = null;
  archiveRestoreCommandIds.clear();
  archiveReviewRestoreBusyKeys.clear();
  archiveReviewRestoreCommandIds.clear();
  stoppedUnderstandingRestoreBusyKeys.clear();
  stoppedUnderstandingRestoreCommandIds.clear();
  workbenchSession.invalidateArchiveRequests();
  simulationRules = null;
  simulationLastResult = null;
  simulationHistory = [];
  simulationTurns = [];
  simulationResultDigest = null;
  simulationResultStale = false;
  extractionDraftId = null;
  extractionStreamState = null;
  lastAnswerAggregationSummary = null;
  lastProfileOutboundSummary = null;
  lastExtractionOutboundSummary = null;
  lastEmbeddingOutboundSummary = null;
  lastSimulationOutboundSummary = null;
  profileEditing = false;
  profileEditingSnapshot = null;
  answerEditingState = null;
  sourceArchive.resetExtraction();
  sourceArchive.clearFilters();
  sourceArchive.setSnapshot({
    dashboard: { source_archive_entries: [], source_chunks: [], events: [] },
    extractionChunks: [],
    processingIds: [],
  });
  eventEditor.setStoreId(workbenchSession.storeId);
  sourceArchiveKnownPeople.clear();
}

async function switchMemoryStore(versionId) {
  if (memoryStoreBusy) return;
  if (!guardWorkbenchNavigation()) return;
  memoryStoreBusy = true;
  workbenchSession.invalidate();
  renderMemoryStore();
  try {
    const result = await api("/api/memory-store/switch", {
      method: "POST",
      body: JSON.stringify({ user_id: USER_ID, version_id: versionId }),
      expectedResponseStoreId: versionId,
    });
    workbenchSession.switchStore(versionId);
    resetWorkbenchState();
    showToast(result.message || "记忆库版本已切换");
    await loadDashboard();
  } catch (error) {
    if (error?.stale) return;
    showApiError(error);
    workbenchSession.reset();
  } finally {
    memoryStoreBusy = false;
    renderMemoryStore();
  }
}

function renderGraph() {
  const canvas = $("#graph-canvas");
  const graphWorkbench = canvas?.closest(".graph-workbench");
  const peopleWorkbench = $("#people-workbench");
  if (!canvas || !graphWorkbench || !peopleWorkbench) return;
  const isPeopleMode = graphFilter === "people";
  graphWorkbench.hidden = isPeopleMode;
  peopleWorkbench.hidden = !isPeopleMode;
  $$('[data-graph-event-control]').forEach((control) => {
    control.hidden = isPeopleMode;
  });
  if (isPeopleMode) {
    canvas.replaceChildren();
    renderGraphPatternPanel([], []);
    applyGraphPatternPanelState();
    renderPeopleWorkbench(peopleWorkbench);
    return;
  }
  const nodes = graphNodesForView().filter((node) => {
    if (!matchesGraphSource(node)) return false;
    if (!matchesGraphLayer(node)) return false;
    if (!matchesGraphReview(node)) return false;
    if (graphFilter === "all") return true;
    if (graphFilter === "event") return node.type === "event" && node.memory_layer !== "source_archive";
    return true;
  });

  const nodeIds = new Set(nodes.map((node) => node.id));
  const edges = graphData.edges.filter(
    (edge) => nodeIds.has(edge.source_id) && nodeIds.has(edge.target_id)
  );
  const selectedCluster = selectedPatternClusterId
    ? filteredPatternClusters().find((cluster) => cluster.id === selectedPatternClusterId)
    : null;
  const clusterEventIds = new Set(selectedCluster?.event_ids || (selectedCluster?.events || []).map((event) => event.id));

  $("#graph-summary").textContent =
    `${nodes.length} 个节点 · ${edges.length} 条关系 · 数据仅保存在本地`;
  if (["loading", "error", "stale"].includes(workbenchSession.getQueryState("graph")?.status)) {
    renderGraphQueryStatus();
  }
  renderGraphPatternPanel(nodes, edges);
  applyGraphPatternPanelState();
  canvas.replaceChildren();
  if (!nodes.length) {
    canvas.innerHTML = '<div class="graph-empty">当前筛选下还没有可展示的节点</div>';
    renderGraphOverview([], []);
    return;
  }

  const width = Math.max(canvas.clientWidth || 720, 620);
  const height = Math.max(canvas.clientHeight || 520, 480);
  const positions = layoutGraph(nodes, width, height);
  applyManualGraphPositions(positions, width, height);
  const activeNodeId = hoveredGraphNodeId || selectedGraphNodeId;
  const neighborIds = activeNodeId ? graphNeighbors(activeNodeId, edges) : new Set();
  const scale = graphDensityScale(nodes.length);
  const showLabels = nodes.length <= 18;
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "个人成长记忆节点图谱");
  svg.addEventListener("pointerdown", startGraphPan);
  const viewport = document.createElementNS(svg.namespaceURI, "g");
  viewport.classList.add("graph-viewport");
  viewport.setAttribute("transform", `translate(${graphViewport.x} ${graphViewport.y}) scale(${graphViewport.scale})`);
  viewport.append(graphLayerLine(svg, graphLayerY(height, "L3"), width, "L3 用户画像"));
  viewport.append(graphLayerLine(svg, graphLayerY(height, "L2"), width, "L2 长期记忆"));
  viewport.append(graphLayerLine(svg, graphLayerY(height, "L1"), width, "L1 事件 / 候选"));
  if (nodes.some((node) => node.memory_layer === "source_archive")) {
    viewport.append(graphLayerLine(svg, graphLayerY(height, "source_archive"), width, "原始档案"));
  }

  edges.forEach((edge) => {
    const source = positions.get(edge.source_id);
    const target = positions.get(edge.target_id);
    if (!source || !target) return;
    const line = document.createElementNS(svg.namespaceURI, "line");
    line.setAttribute("x1", source.x);
    line.setAttribute("y1", source.y);
    line.setAttribute("x2", target.x);
    line.setAttribute("y2", target.y);
    line.classList.add("graph-edge", ...edgeClass(edge).split(" "));
    const edgeInSelectedCluster = selectedCluster && graphEdgeMatchesCluster(edge, clusterEventIds);
    if (selectedCluster && !edgeInSelectedCluster) line.classList.add("dimmed");
    if (edgeInSelectedCluster) line.classList.add("highlight");
    if (activeNodeId && edge.source_id !== activeNodeId && edge.target_id !== activeNodeId) line.classList.add("dimmed");
    if (activeNodeId && (edge.source_id === activeNodeId || edge.target_id === activeNodeId)) line.classList.add("highlight");
    if (selectedGraphEdgeId === edge.id) line.classList.add("selected");
    line.addEventListener("click", () => {
      selectedGraphEdgeId = edge.id;
      selectedGraphNodeId = null;
      selectGraphEdge(edge);
      renderGraph();
    });
    viewport.append(line);
  });

  nodes.forEach((node) => {
    const position = positions.get(node.id);
    const group = document.createElementNS(svg.namespaceURI, "g");
    group.classList.add(
      "graph-node",
      `node-${node.type}`,
      `layer-${node.layer || node.type}`,
      `memory-layer-${node.memory_layer || node.payload?.memory_layer || "unknown"}`,
    );
    const nodeInSelectedCluster = selectedCluster && clusterEventIds.has(node.id);
    if (selectedCluster && node.type === "event" && !nodeInSelectedCluster) group.classList.add("dimmed");
    if (nodeInSelectedCluster) group.classList.add("highlight");
    if (activeNodeId && activeNodeId !== node.id && !neighborIds.has(node.id)) group.classList.add("dimmed");
    if (activeNodeId && (activeNodeId === node.id || neighborIds.has(node.id))) group.classList.add("highlight");
    if (selectedGraphNodeId === node.id) group.classList.add("selected");
    group.setAttribute("transform", `translate(${position.x} ${position.y})`);
    group.setAttribute("tabindex", "0");
    group.setAttribute("role", "button");
    group.setAttribute("aria-label", node.label);
    const circle = document.createElementNS(svg.namespaceURI, "circle");
    circle.setAttribute("r", graphNodeRadius(node, scale));
    const label = document.createElementNS(svg.namespaceURI, "text");
    label.setAttribute("text-anchor", "middle");
    label.setAttribute("dy", graphLabelY(node, scale, "title"));
    if (!showLabels) label.classList.add("hidden-label");
    label.textContent = truncate(node.label, 12);
    const status = document.createElementNS(svg.namespaceURI, "text");
    status.setAttribute("text-anchor", "middle");
    status.setAttribute("dy", graphLabelY(node, scale, "status"));
    status.classList.add("graph-node-status");
    if (!showLabels) status.classList.add("hidden-label");
    status.textContent = node.status_label || statusLabel(node.status);
    group.append(circle, label, status);
    group.addEventListener("mouseenter", () => {
      if (graphDragState) return;
      if (hoveredGraphNodeId === node.id) return;
      hoveredGraphNodeId = node.id;
      renderGraph();
    });
    group.addEventListener("mouseleave", () => {
      if (graphDragState) return;
      if (hoveredGraphNodeId !== node.id) return;
      hoveredGraphNodeId = null;
      renderGraph();
    });
    group.addEventListener("pointerdown", (event) => {
      startGraphNodeDrag(event, node.id, position, width, height);
    });
    group.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        selectGraphNode(node, group);
        renderGraph();
      }
    });
    viewport.append(group);
  });

  svg.append(viewport);
  canvas.append(svg);
  renderGraphViewportControls(canvas);
  if (selectedCluster && !selectedGraphNodeId && !selectedGraphEdgeId) {
    renderPatternClusterDetail(selectedCluster);
  } else if (!selectedGraphNodeId && !selectedGraphEdgeId && !selectedPatternClusterId) {
    renderGraphOverview(nodes, edges);
  }
}

function graphNodesForView() {
  const nodes = Array.isArray(graphData?.nodes) ? [...graphData.nodes] : [];
  const archives = Array.isArray(graphData?.source_archives) ? graphData.source_archives : [];
  const selectedArchive = archives.some((node) => graphSourceFilters.has(inferNodeSource(node)));
  const wantsArchives = graphLayerFilters.has("source_archive")
    || selectedArchive
    || graphLayerFilters.has("all") && graphExpansion?.source_archives?.length;
  if (!wantsArchives) return nodes;
  const existing = new Set(nodes.map((node) => node.id));
  archives.forEach((node) => {
    if (!existing.has(node.id)) nodes.push(node);
  });
  return nodes;
}

function matchesGraphLayer(node) {
  if (graphLayerFilters.has("all") || graphLayerFilters.size === 0) return true;
  return graphLayerFilters.has(node.memory_layer || node.payload?.memory_layer || "");
}

function matchesGraphReview(node) {
  if (graphReviewFilters.has("all") || graphReviewFilters.size === 0) return true;
  // Source archives intentionally have no review_state; selecting their
  // layer should not make them disappear because proofreading is a separate
  // contract.
  if (!node.review_state && node.memory_layer === "source_archive") return true;
  return graphReviewFilters.has(node.review_state || node.status || "");
}

function renderGraphPatternPanel(nodes, edges) {
  const panel = $("#graph-pattern-panel");
  if (!panel) return;
  const toggle = $("#graph-pattern-toggle");
  panel.replaceChildren();
  if (graphFilter === "people") {
    if (toggle) panel.append(toggle);
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  const eventNodeIds = new Set(nodes.filter((node) => node.type === "event" && node.memory_layer !== "source_archive").map((node) => node.id));
  const selectedEventId = graphData.nodes.some((node) => node.id === selectedGraphNodeId && node.type === "event")
    ? selectedGraphNodeId
    : null;
  const clusters = filteredPatternClusters().filter((cluster) => {
    if (selectedEventId) return patternClusterHasEvent(cluster, selectedEventId);
    return (cluster.event_ids || []).some((id) => eventNodeIds.has(id));
  });
  if (!graphPatternPanelUserToggled) {
    graphPatternPanelCollapsed = !clusters.length || window.matchMedia("(max-width: 1280px)").matches;
  }
  const header = document.createElement("div");
  header.className = "pattern-pane-title";
  header.innerHTML = `<span>${clusters.length} 类</span>`;
  if (toggle) header.append(toggle);
  panel.append(header);
  if (selectedEventId) {
    const reset = document.createElement("button");
    reset.type = "button";
    reset.className = "pattern-event-filter-reset";
    reset.textContent = "查看全部模式";
    reset.addEventListener("click", () => {
      selectedGraphNodeId = null;
      selectedPatternClusterId = null;
      selectedClusterEventId = null;
      renderGraph();
    });
    panel.append(reset);
  }
  if (!clusters.length) {
    const empty = document.createElement("p");
    empty.className = "pattern-list-empty";
    empty.textContent = selectedEventId ? "这个事件暂时没有关联模式。" : "当前网络还没有模式类。";
    panel.append(empty);
    return;
  }
  clusters.forEach((cluster) => panel.append(patternClusterCard(cluster)));
}

function applyGraphPatternPanelState() {
  const panel = $("#graph-pattern-panel");
  const workbench = panel?.closest(".graph-workbench");
  const toggle = $("#graph-pattern-toggle");
  const isPeopleMode = graphFilter === "people";
  const isCollapsed = graphPatternPanelCollapsed && !isPeopleMode;

  workbench?.classList.toggle("patterns-collapsed", isCollapsed);
  if (panel) {
    panel.hidden = isPeopleMode;
    panel.classList.toggle("is-collapsed", isCollapsed);
  }
  if (!toggle) return;
  toggle.hidden = isPeopleMode;
  toggle.setAttribute("aria-expanded", String(!isCollapsed));
  toggle.querySelector(".graph-panel-toggle-icon").style.transform = isCollapsed ? "rotate(180deg)" : "";
  toggle.setAttribute("aria-label", isCollapsed ? "展开模式列表" : "收起模式列表");
}

function graphEdgeMatchesCluster(edge, clusterEventIds) {
  if (!clusterEventIds.size) return false;
  const evidenceIds = edge.evidence_event_ids || edge.properties?.evidence_event_ids || [];
  if (Array.isArray(evidenceIds) && evidenceIds.some((id) => clusterEventIds.has(id))) return true;
  return clusterEventIds.has(edge.source_id) && clusterEventIds.has(edge.target_id);
}

function renderGraphOverview(nodes, edges) {
  const detail = $("#node-detail");
  if (!detail) return;
  detail.replaceChildren();
  addGraphDetailControls(detail, "图谱概览");
  const eventCount = nodes.filter((node) => node.memory_layer === "L1" && node.type === "event").length;
  const patternCount = filteredPatternClusters().length;
  const pendingCount = dashboard ? (dashboard.pending_insights || []).length : "…";
  const incomplete = Array.isArray(graphData.incomplete_nodes) ? graphData.incomplete_nodes : [];
  const layerCounts = graphData.layer_counts || {};
  detail.innerHTML = `
    <p class="eyebrow">当前图谱</p>
    <h2>选择事件、人物或模式</h2>
    <p>右侧会显示完整证据、相关模式、人物关系和待确认理解。</p>`;
  renderFieldGroup(detail, "概览", [
    ["事件", eventCount],
    ["关系", edges.length],
    ["模式类", patternCount],
    ["待确认理解", pendingCount],
    ["来源待复核", incomplete.length],
  ]);
  const layerSection = document.createElement("div");
  layerSection.className = "node-field-group graph-layer-overview";
  const layerHeading = document.createElement("strong");
  layerHeading.textContent = "层级分布";
  const layerText = document.createElement("p");
  layerText.textContent = ["source_archive", "L1", "L2", "L3"]
    .filter((layer) => layerCounts[layer] !== undefined)
    .map((layer) => `${graphLayerLabel(layer)} ${layerCounts[layer]}`)
    .join(" · ") || "暂无层级数据";
  layerSection.append(layerHeading, layerText);
  detail.append(layerSection);
  if (incomplete.length) {
    const warning = document.createElement("div");
    warning.className = "graph-source-completeness incomplete graph-overview-warning";
    warning.innerHTML = `<strong>有 ${incomplete.length} 个节点的来源需要复核</strong><p>系统保留这些节点；点击节点可查看缺失的来源或关系。</p>`;
    detail.append(warning);
  }
  const clusters = filteredPatternClusters();
  if (clusters.length) {
    const section = document.createElement("div");
    section.className = "node-field-group graph-overview-patterns";
    const heading = document.createElement("strong");
    heading.textContent = "已发现的事件关联";
    section.append(heading);
    clusters.slice(0, 4).forEach((cluster) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "node-related-pattern";
      button.innerHTML = `
        <span>${escapeHtml(patternClusterTitle(cluster))}</span>
        <small>${escapeHtml(cluster.event_count || 0)} 个事件 · ${escapeHtml(cluster.pair_edges?.length || 0)} 条关系</small>
        <em>${escapeHtml(patternClusterSummary(cluster))}</em>`;
      button.addEventListener("click", () => {
        selectedPatternClusterId = cluster.id;
        selectedClusterEventId = null;
        selectedClusterPairId = null;
        selectedGraphNodeId = null;
        selectedGraphEdgeId = null;
        renderGraph();
      });
      section.append(button);
    });
    detail.append(section);
  }
  const pending = (dashboard?.pending_insights || []).slice(0, 4);
  if (pending.length) {
    const section = document.createElement("div");
    section.className = "node-field-group";
    const heading = document.createElement("strong");
    heading.textContent = "待确认理解";
    section.append(heading);
    pending.forEach((insight) => section.append(createRelatedInsightButton(insight)));
    detail.append(section);
  }
}

function filteredPatternClusters() {
  const clusters = graphData.pattern_clusters || [];
  if (graphSourceFilter === "all") return clusters;
  return clusters.filter((cluster) =>
    (cluster.events || []).some((event) => inferNodeSource({ payload: event.payload }) === graphSourceFilter)
  );
}

function patternClusterCard(cluster) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "pattern-cluster-card";
  if (cluster.id === selectedPatternClusterId) button.classList.add("active");
  const title = document.createElement("strong");
  title.textContent = patternClusterTitle(cluster);
  const meta = document.createElement("span");
  meta.textContent = `${cluster.event_count || 0} 个事件 · ${cluster.review_status_label || cluster.status_label || statusLabel(cluster.status)} · score ${cluster.score ?? "?"}`;
  const summary = document.createElement("span");
  summary.textContent = patternClusterSummary(cluster);
  const eventPreview = document.createElement("span");
  eventPreview.className = "pattern-cluster-event-preview";
  const eventLabels = (cluster.events || [])
    .slice(0, 2)
    .map((event) => event.label || event.payload?.title || "未命名事件");
  eventPreview.textContent = eventLabels.length
    ? `关联事件：${eventLabels.join(" · ")}${(cluster.event_count || 0) > eventLabels.length ? " …" : ""}`
    : "关联事件暂未载入";
  button.append(title, meta, eventPreview, summary);
  button.addEventListener("click", () => {
    selectedPatternClusterId = cluster.id;
    selectedClusterEventId = null;
    selectedClusterPairId = null;
    selectedGraphNodeId = null;
    selectedGraphEdgeId = null;
    renderGraph();
  });
  return button;
}

function patternClusterHasEvent(cluster, eventId) {
  return (cluster.event_ids || []).includes(eventId)
    || (cluster.events || []).some((event) => event.id === eventId);
}

function patternClusterReviewState(cluster) {
  return cluster?.review_state || (cluster?.status === "proposed" ? "pending" : cluster?.status || "");
}

function patternClusterCanReview(cluster) {
  return patternClusterReviewState(cluster) === "pending"
    && cluster?.status === "proposed"
    && !((cluster?.review_anomaly || []).length)
    && Boolean(cluster?.created_from);
}

function createClusterEventButton(cluster, event) {
  const payload = event.payload || {};
  const button = document.createElement("button");
  button.type = "button";
  button.className = "insight-event-card";
  const meta = [
    eventDateLabel(payload),
    (payload.fact?.who || []).slice(0, 3).join("、"),
    graphSourceLabel(payload.raw_ref || payload.source || "手动输入", event),
  ].filter(Boolean).join(" · ");
  button.innerHTML = `
    <strong>${escapeHtml(event.label || payload.title || "未命名事件")}</strong>
    <small>${escapeHtml(meta || event.id)}</small>
    <p>${escapeHtml(truncate(payload.summary || event.summary || payload.fact?.what || "暂无摘要", 180))}</p>`;
  button.addEventListener("click", () => {
    selectedPatternClusterId = null;
    selectedClusterEventId = null;
    selectedGraphNodeId = event.id;
    selectedGraphEdgeId = null;
    renderGraph();
    const node = graphData.nodes.find((item) => item.id === event.id);
    if (node) selectGraphNode(node, null);
    else renderClusterEventDetail(cluster, event);
  });
  return button;
}

function renderPatternEmptyDetail() {
  const detail = $("#node-detail");
  detail.replaceChildren();
  const eyebrow = document.createElement("p");
  eyebrow.className = "eyebrow";
  eyebrow.textContent = "模式类";
  const title = document.createElement("h2");
  title.textContent = "暂无模式类";
  const text = document.createElement("p");
  text.textContent = "生成洞察关联后，这里会显示每个模式类的证据、事件和确认入口。";
  detail.append(eyebrow, title, text);
}

function renderPatternClusterDetail(cluster) {
  const detail = $("#node-detail");
  detail.replaceChildren();
  addGraphDetailControls(detail, patternClusterReviewState(cluster) === "pending" ? "待确认模式类" : "模式类");
  if (!cluster) {
    renderPatternEmptyDetail();
    return;
  }
  const eyebrow = document.createElement("p");
  eyebrow.className = "eyebrow";
  eyebrow.textContent = patternClusterReviewState(cluster) === "pending" ? "待确认模式类" : "模式类";
  const title = document.createElement("h2");
  title.textContent = patternClusterTitle(cluster);
  const text = document.createElement("p");
  text.textContent = patternClusterSummary(cluster);
  detail.append(eyebrow, title, text);
  appendPatternReconsiderationNotice(detail, cluster);
  renderFieldGroup(detail, "触发线索", patternEvidenceRows(cluster));
  if ((cluster.events || []).length) {
    const section = document.createElement("div");
    section.className = "node-field-group";
    const heading = document.createElement("strong");
    heading.textContent = "相关事件";
    section.append(heading);
    (cluster.events || []).slice(0, 8).forEach((event) => section.append(createClusterEventButton(cluster, event)));
    detail.append(section);
  }
  renderFieldGroup(detail, "最强事件关系", (cluster.pair_edges || []).slice(0, 5).map((pair) => [
    `${pair.source_label} ↔ ${pair.target_label}`,
    `score ${pair.score} · ${(pair.dimensions || []).map(dimensionLabel).join(" / ")}`,
  ]));
  renderCollapsibleFieldGroup(detail, "技术信息 / 系统字段", [
    ["状态", cluster.review_status_label || cluster.status_label || statusLabel(cluster.status)],
    ["事件数", cluster.event_count],
    ["最高分", cluster.score],
    ["平均分", cluster.avg_score],
    ["置信度", cluster.confidence],
    ["created_from_ids", (cluster.created_from_ids || []).join("；")],
    ["pattern_key", cluster.pattern_key],
    ["merged_pattern_keys", (cluster.merged_pattern_keys || []).join("；")],
    ["weighted_score", cluster.weighted_score],
    ["avg_weighted_score", cluster.avg_weighted_score],
    ["reasons", (cluster.reasons || []).join("；")],
    ["pattern_structure", cluster.pattern_structure ? JSON.stringify(cluster.pattern_structure, null, 2) : ""],
  ]);
  if (patternClusterCanReview(cluster)) {
    appendInsightDecisionActions(detail, cluster.created_from_ids?.length ? cluster.created_from_ids : cluster.created_from);
  }
}

function eventEmotionChains(payload) {
  if (Array.isArray(payload?.emotion_chains)) return payload.emotion_chains;
  return payload?.emotion_chain ? [payload.emotion_chain] : [];
}

function eventEmotionChainsText(payload) {
  const chains = eventEmotionChains(payload);
  return chains.length ? JSON.stringify(chains, null, 2) : "";
}

function renderClusterEventDetail(cluster, event) {
  const detail = $("#node-detail");
  detail.replaceChildren();
  addGraphDetailControls(detail, "事件证据");
  const payload = event.payload || {};
  const eyebrow = document.createElement("p");
  eyebrow.className = "eyebrow";
  eyebrow.textContent = "事件证据";
  const title = document.createElement("h2");
  title.textContent = event.label || payload.title || "事件";
  const text = document.createElement("p");
  text.textContent = payload.summary || event.summary || "这个事件暂无摘要。";
  detail.append(eyebrow, title, text);
  renderFieldGroup(detail, "基础信息", [
    ["所在模式类", patternClusterTitle(cluster)],
    ["发生时间", eventDateLabel(payload)],
    ["来源", payload.raw_ref || payload.source],
    ["状态", payload.status || event.status],
    ["敏感度", payload.sensitivity],
    ["置信度", payload.confidence],
  ]);
  renderFieldGroup(detail, "事实", [
    ["人物", (payload.fact?.who || []).join("、")],
    ["发生了什么", payload.fact?.what],
    ["场景 / 背景", payload.fact?.context],
    ["结果", payload.fact?.result],
  ]);
  renderFieldGroup(detail, "情绪", [
    ["基础情绪", (payload.emotion_basic || []).join("、")],
    ["具体情绪", (payload.emotion_actual || []).join("、")],
    ["强度", payload.emotion_intensity],
    ["身体感受", payload.body_sense],
  ]);
  renderFieldGroup(detail, "想法与行为", [
    ["想法", payload.thoughts],
    ["行为", payload.behavior],
    ["当时赋予的意义", payload.meaning],
  ]);
  renderCollapsibleFieldGroup(detail, "情绪链", [
    ["emotion_chains", eventEmotionChainsText(payload)],
  ]);
  renderFieldGroup(detail, "图式 / 模式线索", [
    ["图式线索", (payload.schema_signals || []).map(signalSummary).join("；")],
    ["模式状态线索", (payload.schema_mode_signals || []).map(signalSummary).join("；")],
  ]);
  renderCollapsibleFieldGroup(detail, "技术信息 / 原始提取字段", [
    ["schema_signals", (payload.schema_signals || []).map((signal) => JSON.stringify(signal, null, 2)).join("\n\n")],
    ["schema_mode_signals", (payload.schema_mode_signals || []).map((signal) => JSON.stringify(signal, null, 2)).join("\n\n")],
  ]);
}

function patternClusterTitle(cluster) {
  if (cluster.display_title) return cluster.display_title;
  const chips = patternClusterChips(cluster);
  if (chips.length) return chips.slice(0, 3).join(" / ");
  return cluster.pattern_key || "候选模式类";
}

function patternClusterSummary(cluster) {
  if (cluster.display_summary) return cluster.display_summary;
  const chips = patternClusterChips(cluster);
  if (chips.length) return `这些事件共同出现了${chips.slice(0, 4).join("、")}等线索。`;
  return "这是一组由结构化线索聚合出的候选模式。点击中间的事件或连线，可以回到具体字段和相似依据。";
}

function patternClusterChips(cluster) {
  return [
    ...(cluster.schema_keys || []),
    ...(cluster.mode_keys || []),
    ...(cluster.coping_styles || []),
  ].filter(Boolean).map(psychKeyLabel);
}

function patternEvidenceRows(cluster) {
  const evidenceLabels = Array.isArray(cluster.evidence_labels) ? cluster.evidence_labels : [];
  if (evidenceLabels.length) {
    return evidenceLabels.map((item) => [
      evidenceKindLabel(item.kind),
      item.label || psychKeyLabel(item.key),
    ]);
  }
  return [
    ["图式线索", (cluster.schema_keys || []).map(psychKeyLabel).join("、")],
    ["模式状态", (cluster.mode_keys || []).map(psychKeyLabel).join("、")],
    ["应对方式", (cluster.coping_styles || []).map(psychKeyLabel).join("、")],
  ];
}

function evidenceKindLabel(kind) {
  return {
    schema: "图式线索",
    mode: "模式状态",
    coping: "应对方式",
  }[kind] || kind || "evidence";
}

function dimensionLabel(value) {
  return {
    trigger_context: "情境",
    schema: "图式线索",
    mode: "模式状态",
    coping_style: "应对方式",
    behavior: "行为",
    thoughts: "想法",
    emotion: "情绪",
    outcome: "结果",
    mixed: "混合",
  }[value] || value;
}

function psychKeyLabel(value) {
  const key = String(value || "").trim();
  if (!key) return "";
  const labels = {
    "defectiveness/shame": "不够好/羞耻感",
    defectiveness_shame: "不够好/羞耻感",
    unrelenting_standards: "高标准",
    unrelenting_punitive_standards: "严苛高标准",
    unrelenting_standards_hypercriticalness: "高标准和自我苛责",
    failure: "失败/能力不足感",
    approval_seeking: "寻求认可",
    "approval-seeking": "寻求认可",
    emotional_deprivation: "情感匮乏感",
    abandonment_instability: "被抛下/关系不稳定感",
    mistrust_abuse: "不信任/受伤警觉",
    social_isolation: "孤立感",
    dependence_incompetence: "依赖/无能感",
    vulnerability_to_harm: "对危险的担忧",
    insufficient_self_control_self_discipline: "自我控制/自律不足",
    insufficient_self_control: "自我控制/自律不足",
    "insufficient_self-control": "自我控制/自律不足",
    subjugation: "压抑自己/顺从",
    self_sacrifice: "过度照顾他人",
    emotional_inhibition: "情感压抑",
    vulnerable_child: "脆弱受伤状态",
    inner_critic: "内在批评者",
    demanding_critic: "高要求内在批评",
    punitive_critic: "惩罚性内在批评",
    punitive_parent: "惩罚性内在声音",
    demanding_parent: "高要求内在声音",
    detached_protector: "情感切断保护",
    compliant_surrenderer: "顺从退让",
    angry_child: "愤怒受伤状态",
    healthy_adult: "健康成人状态",
    happy_child: "自在快乐状态",
    surrender: "顺从",
    avoidance: "回避",
    overcompensation: "过度补偿",
    overcompensator: "证明/控制",
    unknown: "尚不明确的应对",
    sadness: "难过",
    anger: "愤怒",
    relief: "释怀",
    confusion: "困惑",
    coping: "应对方式",
  };
  return labels[key] || key.replaceAll("_", " ").replaceAll("-", " ");
}

function layoutGraph(nodes, width, height) {
  const positions = new Map();
  const groups = new Map();
  const fallbackLayer = (node) => node.memory_layer || node.payload?.memory_layer || "L2";
  const order = ["L3", "L2", "L1", "source_archive"];
  nodes.forEach((node) => {
    const layer = fallbackLayer(node);
    if (!groups.has(layer)) groups.set(layer, []);
    groups.get(layer).push(node);
  });
  order.forEach((layer) => {
    const group = groups.get(layer) || [];
    group.forEach((node, index) => {
      const sourcePositions = (node.payload?.source_event_ids || [])
        .map((id) => positions.get(id))
        .filter(Boolean);
      const x = sourcePositions.length
        ? sourcePositions.reduce((sum, item) => sum + item.x, 0) / sourcePositions.length
        : group.length === 1
          ? width * 0.5
          : 86 + index * ((width - 172) / Math.max(group.length - 1, 1));
      positions.set(node.id, {
        x,
        y: graphLayerY(height, layer) + graphJitter(node.id, layer === "L1" ? 24 : 18),
      });
    });
  });
  // Unknown future layers remain readable in the middle of the canvas.
  const unknown = nodes.filter((node) => !positions.has(node.id));
  unknown.forEach((node, index) => {
    const x = unknown.length === 1 ? width * 0.5 : 86 + index * ((width - 172) / Math.max(unknown.length - 1, 1));
    positions.set(node.id, { x, y: height * 0.5 + graphJitter(node.id, 20) });
  });
  return positions;
}

function selectGraphNode(node, group) {
  lastGraphFocus = group || document.activeElement;
  selectedGraphNodeId = node.id;
  selectedGraphEdgeId = null;
  selectedPatternClusterId = null;
  selectedClusterEventId = null;
  selectedClusterPairId = null;
  $$(".graph-node").forEach((item) => item.classList.toggle("selected", item === group));
  const detail = $("#node-detail");
  const typeLabels = {
    event: "事件记忆",
    dialogue_insight: "候选洞察",
    answer: "回答记忆",
    person: "人物关系",
    pattern_belief: "模式与信念",
    resource: "资源",
    user_dynamics_profile: "用户动力",
  };

  if (node.type === "event" && node.memory_layer === "source_archive") {
    renderSourceArchiveNodeDetail(detail, node);
    loadGraphExpansion(node);
    return;
  }
  if (node.type === "event") {
    renderEventNodeDetail(detail, node);
    loadGraphExpansion(node);
    return;
  }

  detail.replaceChildren();
  const eyebrow = document.createElement("p");
  eyebrow.className = "eyebrow";
  eyebrow.textContent = typeLabels[node.type] || node.type;

  const title = document.createElement("h2");
  title.textContent = node.label;

  const text = document.createElement("p");
  text.textContent = node.detail || "这个节点暂时还没有补充说明。";

  detail.append(eyebrow, title, text);

  appendNodePrimaryField(detail, node);

  const meta = document.createElement("div");
  meta.className = "node-meta";
  meta.innerHTML = [
    "<span>状态</span>",
    `<strong>${statusLabel(node.status)}</strong>`,
    "<span>审核</span>",
    `<strong>${escapeHtml(reviewStateLabel(node))}</strong>`,
    "<span>层级</span>",
    `<strong>${escapeHtml(memoryLayerLabel(node))}</strong>`,
    "<span>保存时间</span>",
    `<strong>${formatDate(node.created_at)}</strong>`,
    "<span>来源</span>",
    `<strong>${escapeHtml(graphSourceLabel(inferNodeSource(node), node))}</strong>`,
    "<span>来源链</span>",
    `<strong>${node.source_complete === false ? "不完整，需要复核" : "可追溯"}</strong>`,
  ].join("");
  detail.append(meta);
  renderGraphNodeFields(detail, node);
  if (node.type === "event") renderEventPatternSummary(detail, node.id);
  loadGraphExpansion(node);
}

function renderSourceArchiveNodeDetail(detail, node) {
  const payload = node.payload || {};
  detail.replaceChildren();
  addGraphDetailControls(detail, "原始档案");
  const eyebrow = document.createElement("p");
  eyebrow.className = "eyebrow";
  eyebrow.textContent = "原始档案";
  const title = document.createElement("h2");
  title.textContent = node.label || "原始档案";
  const summary = document.createElement("p");
  summary.textContent = payload.summary || payload.fact?.what || "这份原始档案暂时没有可预览内容。";
  detail.append(eyebrow, title, summary);
  renderFieldGroup(detail, "档案信息", [
    ["来源", graphSourceLabel(payload.raw_ref || payload.source || "手动输入", node)],
    ["档案类型", payload.archive_kind || "source_archive"],
    ["校对状态", reviewStateLabel(node)],
    ["提取状态", payload.extraction_status],
    ["原始引用", payload.raw_ref],
  ]);
  renderCollapsibleFieldGroup(detail, "原始内容 / 技术字段", [
    ["档案 id", node.id],
    ["内容", payload.summary || payload.fact?.what],
    ["review_reasons", (payload.review_reasons || []).join("、")],
  ]);
}

async function loadGraphExpansion(node) {
  if (!node?.id) return;
  graphExpansionNodeId = node.id;
  graphExpansion = null;
  graphExpansionLoading = true;
  renderGraphExpansion(detailForGraph(), node);
  try {
    const result = await api(
      `/api/graph/expand?user_id=${encodeURIComponent(USER_ID)}&node_id=${encodeURIComponent(node.id)}`,
    );
    if (graphExpansionNodeId !== node.id || selectedGraphNodeId !== node.id) return;
    graphExpansion = result;
    graphExpansionLoading = false;
    renderGraphExpansion(detailForGraph(), node);
  } catch (error) {
    if (graphExpansionNodeId !== node.id) return;
    graphExpansionLoading = false;
    const detail = detailForGraph();
    if (!detail) return;
    const existing = detail.querySelector(".graph-expansion-section");
    existing?.remove();
    const message = document.createElement("p");
    message.className = "graph-expansion-error";
    message.textContent = `来源展开暂时失败：${error.message || "请稍后重试"}`;
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "secondary-button graph-expansion-retry";
    retry.textContent = "重试来源展开";
    retry.addEventListener("click", () => loadGraphExpansion(node));
    detail.append(message, retry);
  }
}

function detailForGraph() {
  return $("#node-detail");
}

function renderGraphExpansion(detail, node) {
  if (!detail || !node || selectedGraphNodeId !== node.id) return;
  detail.querySelector(".graph-expansion-section")?.remove();
  const section = document.createElement("section");
  section.className = "graph-expansion-section";
  const heading = document.createElement("strong");
  heading.textContent = "来源与反向关系";
  section.append(heading);
  if (graphExpansionLoading) {
    const loading = document.createElement("p");
    loading.className = "graph-expansion-loading";
    loading.textContent = "正在读取规范关系与来源…";
    section.append(loading);
    detail.append(section);
    return;
  }
  const completeness = graphExpansion?.source_completeness || node.source_completeness || {};
  const notice = document.createElement("div");
  notice.className = `graph-source-completeness ${completeness.complete ? "complete" : "incomplete"}`;
  const noticeTitle = document.createElement("strong");
  noticeTitle.textContent = completeness.complete ? "来源链路完整" : "来源链路不完整，需要复核";
  const noticeText = document.createElement("p");
  const reasons = (completeness.reasons || []).map(graphCompletenessReasonLabel);
  noticeText.textContent = reasons.length
    ? reasons.join("；")
    : "当前节点的来源节点和规范关系都能在本地记忆库中找到。";
  notice.append(noticeTitle, noticeText);
  section.append(notice);

  const relations = [
    ["向下展开", graphExpansion?.downstream || graphExpansion?.outgoing || [], "downstream"],
    ["反向查看", graphExpansion?.upstream || graphExpansion?.incoming || [], "upstream"],
  ];
  relations.forEach(([title, edges, direction]) => {
    if (!Array.isArray(edges) || !edges.length) return;
    const group = document.createElement("div");
    group.className = "graph-relation-group";
    const label = document.createElement("span");
    label.className = "graph-relation-heading";
    label.textContent = title;
    group.append(label);
    edges.forEach((edge) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "graph-relation-link";
      const neighborId = direction === "downstream" ? edge.target_id : edge.source_id;
      const neighbor = (graphExpansion?.nodes || []).find((item) => item.id === neighborId)
        || (graphData.nodes || []).find((item) => item.id === neighborId)
        || (graphData.source_archives || []).find((item) => item.id === neighborId);
      const labelText = neighbor?.label || neighbor?.payload?.title || neighborId;
      const edgeDirection = Array.isArray(edge.direction) ? edge.direction.join(" / ") : edge.direction;
      button.innerHTML = `<span>${escapeHtml(labelText || "未命名节点")}</span><small>${escapeHtml(edgeDirection || edge.edge_type || "关系")} · ${escapeHtml(edge.status_label || statusLabel(edge.status))}</small>`;
      if (edge.reserved_write || edge.writable === false) {
        button.classList.add("read-only");
        button.title = "保留禁写边，仅可读取和审计";
      }
      button.addEventListener("click", () => {
        const target = neighbor || {
          id: neighborId,
          type: edge.canonical_target_type || "event",
          memory_layer: "L1",
          label: labelText || "未命名节点",
          detail: "这个来源节点暂未载入主图谱。",
          status: edge.status,
          status_label: edge.status_label,
          payload: {},
        };
        openExpandedGraphNode(target);
      });
      group.append(button);
    });
    section.append(group);
  });
  if (!relations.some(([, edges]) => Array.isArray(edges) && edges.length)) {
    const empty = document.createElement("p");
    empty.className = "graph-expansion-empty";
    empty.textContent = "当前没有可展开的规范关系。若节点仍有来源字段，系统会在上方标记来源完整性。";
    section.append(empty);
  }
  detail.append(section);
}

function graphCompletenessReasonLabel(reason) {
  return {
    missing_raw_ref: "缺少原始引用",
    missing_source_archive: "找不到对应的原始档案",
    missing_source_events: "缺少来源事件",
    missing_source_nodes: "来源节点不存在",
    missing_source_edges: "来源字段与规范关系边不一致",
    missing_answer_sources: "回答没有可核验的来源",
    missing_pattern_evidence: "模式没有证据事件",
    missing_resource_evidence: "资源没有使用证据",
    profile_claim_source_incomplete: "画像条目没有有效来源",
  }[reason] || reason;
}

function openExpandedGraphNode(node) {
  if (!node?.id) return;
  selectedGraphNodeId = node.id;
  selectedGraphEdgeId = null;
  selectedPatternClusterId = null;
  selectedClusterEventId = null;
  selectedClusterPairId = null;
  graphExpansion = null;
  graphExpansionNodeId = null;
  if (node.memory_layer === "source_archive") {
    renderSourceArchiveNodeDetail(detailForGraph(), node);
    loadGraphExpansion(node);
    return;
  }
  selectGraphNode(node, null);
}

function renderEventNodeDetail(detail, node) {
  const payload = node.payload || {};
  detail.replaceChildren();
  addGraphDetailControls(detail, "事件详情");
  const eyebrow = document.createElement("p");
  eyebrow.className = "eyebrow";
  eyebrow.textContent = "事件详情";
  const title = document.createElement("h2");
  title.textContent = payload.title || node.label || "未命名事件";
  const summary = document.createElement("p");
  summary.textContent = payload.summary || node.detail || payload.fact?.what || "这个事件暂时没有摘要。";
  detail.append(eyebrow, title, summary);

  renderFieldGroup(detail, "可检索信息", [
    ["时间 / 阶段", eventDateLabel(payload)],
    ["场景", payload.fact?.context || payload.context],
    ["人物", (payload.fact?.who || []).join("、")],
    ["关键词", eventKeywords(payload).join("、")],
    ["来源", graphSourceLabel(payload.raw_ref || payload.source || "手动输入", node)],
  ]);
  renderFieldGroup(detail, "事件内容", [
    ["发生了什么", payload.fact?.what],
    ["结果", payload.fact?.result],
    ["想法", payload.thoughts],
    ["行为", payload.behavior],
    ["身体感受", payload.body_sense],
  ]);
  renderEventPatternSummary(detail, node.id);
  renderEventPeopleSummary(detail, node.id, payload);
  renderEventInsightSummary(detail, node.id);
  renderCollapsibleFieldGroup(detail, "技术信息 / 原始提取字段", [
    ["事件 id", node.id],
    ["状态", statusLabel(node.status)],
    ["审核状态", reviewStateLabel(node)],
    ["记忆层级", memoryLayerLabel(node)],
    ["来源链", node.source_complete === false ? `不完整：${(node.source_incomplete_reasons || []).join("、")}` : "可追溯"],
    ["历史异常", (node.review_anomaly || []).join("、")],
    ["保存时间", formatDate(node.created_at)],
    ["schema_signals", (payload.schema_signals || []).map((signal) => JSON.stringify(signal, null, 2)).join("\n\n")],
    ["schema_mode_signals", (payload.schema_mode_signals || []).map((signal) => JSON.stringify(signal, null, 2)).join("\n\n")],
  ]);
}

function eventKeywords(payload = {}) {
  const schemaLabels = (payload.schema_signals || []).map((signal) => psychKeyLabel(signal.schema));
  const modeLabels = (payload.schema_mode_signals || []).flatMap((signal) => [
    psychKeyLabel(signal.mode),
    psychKeyLabel(signal.coping_style),
  ]);
  return uniqueText([
    ...(payload.emotion_basic || []),
    ...(payload.emotion_actual || []),
    ...schemaLabels,
    ...modeLabels,
  ]).filter(Boolean).slice(0, 12);
}

function uniqueText(items) {
  const seen = new Set();
  return items.map((item) => String(item || "").trim()).filter((item) => {
    if (!item || seen.has(item)) return false;
    seen.add(item);
    return true;
  });
}

function renderEventPeopleSummary(detail, eventId, payload = {}) {
  const names = uniqueText(payload.fact?.who || []);
  const linkedPeople = graphData.edges
    .filter((edge) => edge.edge_type === "participant" && (edge.source_id === eventId || edge.target_id === eventId))
    .map((edge) => {
      const personId = edge.source_id === eventId ? edge.target_id : edge.source_id;
      return graphData.nodes.find((node) => node.id === personId && node.type === "person");
    })
    .filter(Boolean);
  if (!names.length && !linkedPeople.length) return;
  const section = document.createElement("div");
  section.className = "node-field-group";
  const heading = document.createElement("strong");
  heading.textContent = "人物关系";
  section.append(heading);
  linkedPeople.forEach((person) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "node-related-pattern";
    button.innerHTML = `
      <span>${escapeHtml(person.label || "未命名人物")}</span>
      <small>${escapeHtml(person.status_label || statusLabel(person.status))}</small>
      <em>${escapeHtml(person.detail || person.payload?.impact_notes || "点击查看人物关系。")}</em>`;
    button.addEventListener("click", () => {
      graphFilter = "people";
      personSurface = "list";
      personMobileDetailOpen = true;
      selectedPersonId = person.id;
      selectedPersonDraftId = null;
      updateGraphFilterTabs();
      renderGraph();
    });
    section.append(button);
  });
  const unlinked = names.filter((name) => !linkedPeople.some((person) => person.label === name));
  if (unlinked.length) {
    const row = document.createElement("div");
    row.className = "node-field";
    row.innerHTML = `<span>提到的人</span><p>${escapeHtml(unlinked.join("、"))}</p>`;
    section.append(row);
    const review = document.createElement("button");
    review.type = "button";
    review.className = "secondary-button compact-action";
    review.textContent = "去关系草稿";
    review.addEventListener("click", async () => {
      graphFilter = "people";
      personSurface = "list";
      personMobileDetailOpen = false;
      personReviewTab = "identity";
      personReviewBucket = "all";
      identityEventContextId = eventId;
      personReviewSearch = "";
      selectedIdentityCandidateId = null;
      updateGraphFilterTabs();
      try {
        await Promise.all([loadPeopleWorkspace(), loadIdentityReview({ render: false, preservePages: false })]);
        selectedIdentityCandidateId = identityReviewData?.candidates?.[0]?.id || null;
      } catch (error) {
        showToast(error.message);
      }
      renderGraph();
    });
    section.append(review);
  }
  detail.append(section);
}

function renderEventInsightSummary(detail, eventId) {
  const insights = graphData.nodes
    .filter((node) => node.type === "dialogue_insight")
    .filter((node) => (node.payload?.source_event_ids || []).includes(eventId));
  const pending = (dashboard?.pending_insights || [])
    .filter((insight) => ((insight.source_event_ids || insight.metadata?.evidence_event_ids || [])).includes(eventId));
  const all = [...pending, ...insights.map((node) => node.payload || node)]
    .filter((item, index, array) => item?.id && array.findIndex((other) => other?.id === item.id) === index);
  if (!all.length) return;
  const section = document.createElement("div");
  section.className = "node-field-group";
  const heading = document.createElement("strong");
  heading.textContent = "候选洞察 / 理解";
  section.append(heading);
  all.slice(0, 6).forEach((insight) => section.append(createRelatedInsightButton(insight)));
  detail.append(section);
}

function appendNodePrimaryField(detail, node) {
  const payload = node.payload || {};
  const sourceBlock = document.createElement("div");
  sourceBlock.className = "node-source";
  const sourceTitle = document.createElement("strong");
  const sourceText = document.createElement("p");
  if (node.type === "event") {
    sourceTitle.textContent = "事实字段 Fact.what";
    sourceText.textContent = truncate(payload.fact?.what || payload.summary || node.detail || "", 260);
  } else if (node.type === "dialogue_insight") {
    sourceTitle.textContent = "需要确认";
    sourceText.textContent = truncate(
      insightDecisionTarget(payload, payload.content || node.detail || ""),
      260,
    );
  } else if (node.type === "answer") {
    sourceTitle.textContent = "原文证据";
    sourceText.textContent = truncate(payload.evidence_text || node.detail || "", 260);
  } else {
    sourceTitle.textContent = "节点内容";
    sourceText.textContent = truncate(payload.summary || payload.content || node.detail || "", 260);
  }
  sourceBlock.append(sourceTitle, sourceText);
  detail.append(sourceBlock);
}

function selectGraphEdge(edge) {
  const detail = $("#node-detail");
  lastGraphFocus = document.activeElement;
  detail.replaceChildren();
  addGraphDetailControls(detail, "关系详情");
  if (edge.edge_type === "pattern_resource") {
    renderPatternResourceEdgeDetail(detail, edge);
    return;
  }
  const eyebrow = document.createElement("p");
  eyebrow.className = "eyebrow";
  eyebrow.textContent = edge.edge_type === "same_pattern" ? "模式共鸣边" : "图谱关系";
  const title = document.createElement("h2");
  title.textContent = edge.similarity_note || edge.properties?.label || edge.edge_type || "关系";
  const text = document.createElement("p");
  const contractAnomalies = [
    ...(Array.isArray(edge.review_anomaly) ? edge.review_anomaly : []),
    ...(Array.isArray(edge.properties?.edge_contract_anomalies)
      ? edge.properties.edge_contract_anomalies
      : []),
  ].filter((item, index, values) => String(item || "").trim() && values.indexOf(item) === index);
  const hasContractAnomaly = contractAnomalies.length > 0;
  const reviewState = edge.review_state || edge.status;
  text.textContent = hasContractAnomaly
    ? "这条历史关系缺少当前审计属性或不符合当前边合同，仅供读取和复核。"
    : ["pending", "proposed"].includes(reviewState)
    ? "这是一条候选关系，需要用户确认后才会成为可靠模式共鸣。"
    : "这条关系已写入图谱。";
  detail.append(eyebrow, title, text);
  const meta = document.createElement("div");
  meta.className = "node-meta";
  meta.innerHTML = [
    "<span>状态</span>",
    `<strong>${escapeHtml(edge.status_label || statusLabel(edge.status))}</strong>`,
    "<span>类型</span>",
    `<strong>${escapeHtml(edge.edge_type || edge.edge_type)}</strong>`,
    "<span>置信度</span>",
    `<strong>${escapeHtml(edge.confidence ?? "未填")}</strong>`,
    "<span>来源洞察</span>",
    `<strong>${escapeHtml(edge.created_from || "系统候选")}</strong>`,
  ].join("");
  detail.append(meta);
  renderFieldGroup(detail, "规范方向", [
    ["方向", Array.isArray(edge.direction) ? edge.direction.join(" / ") : edge.direction],
    ["起点 → 终点", `${edge.source_id || ""} → ${edge.target_id || ""}`],
  ]);
  if (edge.reserved_write || edge.writable === false) {
    const notice = document.createElement("div");
    notice.className = "graph-read-only-notice";
    notice.textContent = edge.reserved_write_reason || "这条保留禁写边仅支持读取和审计，当前没有创建或管理入口。";
    detail.append(notice);
  }
  renderFieldGroup(detail, "证据与结构", [
    ["相似说明", edge.similarity_note],
    ["中文证据", (edge.evidence_labels || []).map((item) => item.label || psychKeyLabel(item.key)).join("、")],
    ["证据", (edge.evidence || []).join("；")],
  ]);
  renderCollapsibleFieldGroup(detail, "技术信息 / 系统字段", [
    ["模式结构", edge.pattern_structure ? JSON.stringify(edge.pattern_structure, null, 2) : ""],
    ["证据事件", (edge.evidence_event_ids || []).join("、")],
    ["历史审计异常", contractAnomalies.join("、")],
  ]);
  if (["pattern_instance", "pattern_evidence"].includes(edge.edge_type)) {
    renderPatternEvidenceLinks(detail, {
      id: edge.source_id,
      type: edge.edge_type === "pattern_evidence" ? "pattern_belief" : "event",
      payload: { evidence_event_ids: edge.evidence_event_ids || [] },
    }, "从这条双投影关系查看证据事件");
  }
  if (edge.status === "proposed" && edge.created_from && !hasContractAnomaly && !edge.reserved_write && edge.writable !== false) {
    appendInsightDecisionActions(detail, edge.created_from);
  }
}

function renderPatternResourceEdgeDetail(detail, edge) {
  const relation = patternResourceRelationFields(edge);
  const patternNode = graphData.nodes.find((node) => node.id === relation.pattern_id) || relation.pattern;
  const resourceNode = graphData.nodes.find((node) => node.id === relation.resource_id) || relation.resource;
  const contractAnomalies = Array.isArray(relation.review_anomaly) ? relation.review_anomaly : [];
  const hasContractAnomaly = contractAnomalies.length > 0;
  const reviewState = relation.review_state || relation.status;
  const eyebrow = document.createElement("p");
  eyebrow.className = "eyebrow";
  eyebrow.textContent = "模式—资源关系";
  const title = document.createElement("h2");
  title.textContent = `${patternResourceNodeLabel(patternNode, "未命名模式")} × ${patternResourceNodeLabel(resourceNode, "未命名资源")}`;
  const text = document.createElement("p");
  text.textContent = hasContractAnomaly
    ? "这条历史关系缺少当前审计属性或不符合当前边合同，仅供读取和复核。"
    : ["rejected", "retired"].includes(reviewState)
    ? "这条关系已结束，但关系证据和审核轨迹仍会保留。"
    : reviewState === "pending"
    ? "这条关系仍待审核；在完成当前关系合同复核前，不视为新的已确认事实。"
    : "这条关系由你单独确认；同一事件中同时出现模式和资源，不会自动建立关系。";
  detail.append(eyebrow, title, text);
  const meta = document.createElement("div");
  meta.className = "node-meta";
  meta.innerHTML = [
    "<span>状态</span>",
    `<strong>${escapeHtml(patternResourceStatusLabel(reviewState))}</strong>`,
    "<span>模式版本</span>",
    `<strong>${escapeHtml(relation.pattern_version || "未填")}</strong>`,
    "<span>资源版本</span>",
    `<strong>${escapeHtml(relation.resource_version || "未填")}</strong>`,
    "<span>审核动作</span>",
    `<strong>${escapeHtml(relation.review_action || "未填")}</strong>`,
  ].join("");
  detail.append(meta);
  renderFieldGroup(detail, "关系证据与适用范围", [
    ["关系证据", formatPatternResourceValue(relation.relationship_evidence)],
    ["适用条件", formatPatternResourceValue(relation.applicability_conditions)],
    ["证据事件", (Array.isArray(relation.evidence_event_ids) ? relation.evidence_event_ids : []).join("、")],
  ]);
  renderCollapsibleFieldGroup(detail, "技术信息 / 审核轨迹", [
    ["relation_id", relation.relation_id],
    ["review_record_id", relation.review_record_id],
    ["事件版本", relation.event_versions ? JSON.stringify(relation.event_versions, null, 2) : ""],
    ["修订记录", Array.isArray(relation.revisions) ? JSON.stringify(relation.revisions, null, 2) : ""],
    ["审核历史", Array.isArray(relation.review_history) ? JSON.stringify(relation.review_history, null, 2) : ""],
    ["历史审计异常", contractAnomalies.join("、")],
  ]);
}

function graphLayerLine(svg, y, width, labelText) {
  const group = document.createElementNS(svg.namespaceURI, "g");
  const line = document.createElementNS(svg.namespaceURI, "line");
  line.classList.add("graph-layer-line");
  line.setAttribute("x1", "22");
  line.setAttribute("y1", y);
  line.setAttribute("x2", width - 22);
  line.setAttribute("y2", y);
  const label = document.createElementNS(svg.namespaceURI, "text");
  label.classList.add("graph-layer-label");
  label.setAttribute("x", "28");
  label.setAttribute("y", y - 8);
  label.textContent = labelText;
  group.append(line, label);
  return group;
}

function edgeClass(edge) {
  const reviewState = edge.review_state || edge.status;
  const proposed = ["pending", "proposed"].includes(reviewState);
  const stateClass = proposed ? "proposed" : reviewState === "confirmed" ? "confirmed" : "";
  if (edge.edge_type === "same_pattern") return `${stateClass} same-pattern`.trim();
  if (edge.edge_type === "participant") return `${stateClass} participant`.trim();
  if (edge.edge_type === "same_person_as") return `${stateClass} same-person`.trim();
  if (edge.edge_type === "pattern_resource") return `${stateClass} pattern-resource`.trim();
  return stateClass || "confirmed";
}

function graphNeighbors(nodeId, edges) {
  const ids = new Set();
  edges.forEach((edge) => {
    if (edge.source_id === nodeId) ids.add(edge.target_id);
    if (edge.target_id === nodeId) ids.add(edge.source_id);
  });
  return ids;
}

function graphDensityScale(count) {
  if (count <= 8) return 0.82;
  if (count <= 18) return 0.66;
  if (count <= 35) return 0.5;
  return 0.36;
}

function graphNodeRadius(node, scale) {
  const base = node.type === "dialogue_insight" ? 24 : 28;
  return Math.max(8, Math.round(base * scale));
}

function graphLabelY(node, scale, kind) {
  const radius = graphNodeRadius(node, scale);
  if (node.type === "event") return kind === "title" ? radius + 18 : radius + 34;
  return kind === "title" ? -(radius + 12) : -(radius - 2);
}

function graphJitter(id, amount) {
  let hash = 0;
  for (let index = 0; index < id.length; index += 1) hash = (hash * 31 + id.charCodeAt(index)) % 997;
  return ((hash % 7) - 3) * (amount / 6);
}

function graphLayerY(height, layer) {
  const ratios = {
    L3: 0.14,
    L2: 0.36,
    L1: 0.62,
    source_archive: 0.84,
  };
  return Math.max(48, Math.min(height - 44, height * (ratios[layer] || 0.5)));
}

function applyManualGraphPositions(positions, width, height) {
  Object.entries(graphManualPositions).forEach(([id, position]) => {
    if (!positions.has(id)) return;
    positions.set(id, {
      x: clamp(position.x, 26, width - 26),
      y: clamp(position.y, 26, height - 26),
    });
  });
}

function startGraphNodeDrag(event, nodeId, position, width, height) {
  event.preventDefault();
  event.stopPropagation();
  graphDragState = {
    nodeId,
    startPointerX: event.clientX,
    startPointerY: event.clientY,
    startX: position.x,
    startY: position.y,
    width,
    height,
    moved: false,
  };
  hoveredGraphNodeId = nodeId;
}

function handleGraphPointerMove(event) {
  if (graphPanState) {
    graphViewport = {
      ...graphViewport,
      x: graphPanState.startX + event.clientX - graphPanState.startPointerX,
      y: graphPanState.startY + event.clientY - graphPanState.startPointerY,
    };
    graphPanState.moved = true;
    scheduleGraphRender();
    return;
  }
  if (!graphDragState) return;
  const dx = (event.clientX - graphDragState.startPointerX) / graphViewport.scale;
  const dy = (event.clientY - graphDragState.startPointerY) / graphViewport.scale;
  if (Math.abs(dx) + Math.abs(dy) > 3) graphDragState.moved = true;
  graphManualPositions[graphDragState.nodeId] = {
    x: clamp(graphDragState.startX + dx, 26, graphDragState.width - 26),
    y: clamp(graphDragState.startY + dy, 26, graphDragState.height - 26),
  };
  scheduleGraphRender();
}

function handleGraphPointerUp() {
  if (graphPanState) {
    graphPanState = null;
    $("#graph-canvas")?.classList.remove("panning");
    return;
  }
  if (!graphDragState) return;
  const state = graphDragState;
  graphDragState = null;
  hoveredGraphNodeId = null;
  if (!state.moved) {
    const node = graphNodesForView().find((item) => item.id === state.nodeId);
    if (node) {
      selectedGraphNodeId = node.id;
      selectedGraphEdgeId = null;
      selectGraphNode(node, null);
    }
  }
  renderGraph();
}

function startGraphPan(event) {
  if (event.button !== 0) return;
  if (event.target.closest?.(".graph-node, .graph-edge, .graph-view-controls")) return;
  event.preventDefault();
  graphPanState = {
    startPointerX: event.clientX,
    startPointerY: event.clientY,
    startX: graphViewport.x,
    startY: graphViewport.y,
    moved: false,
  };
  $("#graph-canvas")?.classList.add("panning");
}

function scheduleGraphRender() {
  if (graphRenderFrame) return;
  graphRenderFrame = window.requestAnimationFrame(() => {
    graphRenderFrame = null;
    renderGraph();
  });
}

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function handleGraphWheel(event) {
  const canvas = $("#graph-canvas");
  if (!canvas || !canvas.contains(event.target)) return;
  event.preventDefault();
  const rect = canvas.getBoundingClientRect();
  const pointerX = event.clientX - rect.left;
  const pointerY = event.clientY - rect.top;
  const beforeX = (pointerX - graphViewport.x) / graphViewport.scale;
  const beforeY = (pointerY - graphViewport.y) / graphViewport.scale;
  const zoomFactor = event.deltaY < 0 ? 1.12 : 0.89;
  const nextScale = clamp(graphViewport.scale * zoomFactor, 0.55, 2.4);
  graphViewport = {
    scale: nextScale,
    x: pointerX - beforeX * nextScale,
    y: pointerY - beforeY * nextScale,
  };
  scheduleGraphRender();
}

function resetGraphViewport() {
  graphViewport = { scale: 1, x: 0, y: 0 };
  scheduleGraphRender();
}

function zoomGraphViewport(factor) {
  const canvas = $("#graph-canvas");
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  const pointerX = rect.width / 2;
  const pointerY = rect.height / 2;
  const beforeX = (pointerX - graphViewport.x) / graphViewport.scale;
  const beforeY = (pointerY - graphViewport.y) / graphViewport.scale;
  const nextScale = clamp(graphViewport.scale * factor, 0.55, 2.4);
  graphViewport = {
    scale: nextScale,
    x: pointerX - beforeX * nextScale,
    y: pointerY - beforeY * nextScale,
  };
  scheduleGraphRender();
}

function renderGraphViewportControls(canvas) {
  const controls = document.createElement("div");
  controls.className = "graph-view-controls";
  [
    ["放大", 0xe8ff, () => zoomGraphViewport(1.16)],
    ["缩小", 0xe900, () => zoomGraphViewport(0.86)],
    ["重置视图", 0xea10, resetGraphViewport],
  ].forEach(([label, codepoint, handler]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.title = label;
    button.setAttribute("aria-label", label);
    button.append(createMaterialIcon(codepoint));
    button.addEventListener("click", handler);
    controls.append(button);
  });
  canvas.append(controls);
}

function renderGraphNodeFields(detail, node) {
  const payload = node.payload || {};
  if (node.type === "event") {
    renderFieldGroup(detail, "事件字段", [
      ["Fact.what", payload.fact?.what],
      ["Fact.context", payload.fact?.context],
      ["Fact.result", payload.fact?.result],
      ["情绪", (payload.emotion_basic || []).join("、")],
      ["具体情绪", (payload.emotion_actual || []).join("、")],
      ["想法", payload.thoughts],
      ["行为", payload.behavior],
      ["身体感受", payload.body_sense],
      ["情绪链", eventEmotionChainsText(payload)],
    ]);
    renderFieldGroup(detail, "证据线索，不是长期诊断", [
      ["schema_signals", (payload.schema_signals || []).map(signalSummary).join("；")],
      ["schema_mode_signals", (payload.schema_mode_signals || []).map(signalSummary).join("；")],
      ["raw_ref", payload.raw_ref],
    ]);
    return;
  }
  if (node.type === "dialogue_insight") {
    renderFieldGroup(detail, "候选理解字段", [
      ["payload_kind", payload.payload_kind],
      ["source_event_ids", (payload.source_event_ids || []).join("、")],
      ["metadata", payload.metadata ? JSON.stringify(payload.metadata, null, 2) : ""],
      ["用户反馈", payload.user_feedback],
    ]);
    if (payload.status === "pending" || payload.status === "editing") {
      appendInsightDecisionActions(detail, node.id);
    }
    return;
  }
  if (node.type === "pattern_belief") {
    renderFieldGroup(detail, "模式与信念字段", [
      ["pattern_key", payload.pattern_key],
      ["pattern_type", payload.pattern_type],
      ["pattern_structure", payload.pattern_structure ? JSON.stringify(payload.pattern_structure, null, 2) : ""],
      ["belief_hypotheses", (payload.belief_hypotheses || []).join("、")],
      ["证据审核", payload.evidence_review_status === "needs_review"
        ? `${payload.evidence_review_reason || "证据需要复核"}（${(payload.evidence_review_event_ids || []).join("、")}）`
        : "当前证据有效"],
    ]);
    renderPatternEvidenceLinks(detail, node);
    renderPatternResourceRelations(detail, node);
    return;
  }
  if (node.type === "resource") {
    renderFieldGroup(detail, "资源字段", [
      ["资源类型", resourceTypeLabel(payload.resource_type)],
      ["适用情绪", formatPatternResourceValue(payload.helps_with_emotion)],
      ["适用情境", formatPatternResourceValue(payload.helps_with_condition)],
      ["有效时机", formatPatternResourceValue(payload.effective_when)],
      ["无效或副作用", formatPatternResourceValue(payload.ineffective_when)],
    ]);
    renderPatternResourceRelations(detail, node);
  }
}

function renderPatternEvidenceLinks(detail, node, headingText = "证据事件（双投影）") {
  const evidenceIds = uniqueText(node.payload?.evidence_event_ids || []);
  if (!evidenceIds.length) return;
  const section = document.createElement("div");
  section.className = "node-field-group pattern-evidence-links";
  const heading = document.createElement("strong");
  heading.textContent = headingText;
  section.append(heading);
  evidenceIds.forEach((eventId) => {
    const eventNode = graphData.nodes.find((candidate) => candidate.id === eventId && candidate.type === "event");
    const eventPayload = eventNode?.payload || {};
    const instanceEdge = graphData.edges.find((edge) => (
      edge.edge_type === "pattern_instance"
      && edge.source_id === eventId
      && edge.target_id === (node.type === "pattern_belief" ? node.id : edge.target_id)
    ));
    const evidenceEdge = graphData.edges.find((edge) => (
      edge.edge_type === "pattern_evidence"
      && edge.target_id === eventId
      && (node.type !== "pattern_belief" || edge.source_id === node.id)
    ));
    const status = evidenceEdge?.status_label || instanceEdge?.status_label
      || statusLabel(evidenceEdge?.status || instanceEdge?.status);
    const button = document.createElement("button");
    button.type = "button";
    button.className = "node-related-pattern";
    const title = document.createElement("span");
    title.textContent = eventNode?.label || eventPayload.title || "未命名证据事件";
    const meta = document.createElement("small");
    meta.textContent = `${status || "证据关系"} · ${eventPayload.occurred_at || eventPayload.created_at || eventId}`;
    const summary = document.createElement("em");
    summary.textContent = truncate(eventNode?.detail || eventPayload.summary || eventPayload.fact?.what || eventId, 180);
    button.append(title, meta, summary);
    button.addEventListener("click", () => openGraphEvent(eventId));
    section.append(button);
  });
  detail.append(section);
}

function renderEventPatternSummary(detail, eventId) {
  const clusters = (graphData.pattern_clusters || []).filter((cluster) => patternClusterHasEvent(cluster, eventId));
  if (!clusters.length) return;
  const section = document.createElement("div");
  section.className = "node-field-group event-pattern-links";
  const heading = document.createElement("strong");
  heading.textContent = "这个事件涉及的模式类";
  section.append(heading);
  clusters.slice(0, 5).forEach((cluster) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "node-related-pattern";
    button.innerHTML = `
      <span>${escapeHtml(patternClusterTitle(cluster))}</span>
      <small>${escapeHtml(cluster.event_count || 0)} 个事件 · ${escapeHtml(cluster.review_status_label || cluster.status_label || statusLabel(cluster.status))}</small>
      <em>${escapeHtml(patternClusterSummary(cluster))}</em>`;
    button.addEventListener("click", () => {
      graphFilter = "all";
      selectedPatternClusterId = cluster.id;
      selectedClusterEventId = null;
      selectedClusterPairId = null;
      selectedGraphNodeId = null;
      selectedGraphEdgeId = null;
      updateGraphFilterTabs();
      renderGraph();
    });
    section.append(button);
  });
  detail.append(section);
}

function createProfileCandidateRegenerateButton(insight, container) {
  const regenerate = document.createElement("button");
  regenerate.type = "button";
  regenerate.className = "secondary-button";
  regenerate.setAttribute("data-profile-regenerate", insight.id);
  regenerate.textContent = "重新生成";
  regenerate.addEventListener("click", () => regenerateProfileCandidate(insight, container));
  return regenerate;
}

function setProfileCandidateDecisionAvailability(candidateState, controls) {
  if (!candidateState.sourceChanged) return;
  controls.filter(Boolean).forEach((control) => {
    control.disabled = true;
  });
}

function appendInsightDecisionActions(container, insightIds) {
  const actions = document.createElement("div");
  actions.className = "graph-decision-actions";
  const ids = Array.isArray(insightIds) ? insightIds.filter(Boolean) : [insightIds].filter(Boolean);
  const insight = ids.map(findPendingInsight).find(Boolean)
    || (graphData.nodes || []).map((item) => item.payload).find((item) => item && ids.includes(item.id));
  const actionConfig = insightActionConfig(insight || { payload_kind: "meaning", metadata: {} });
  const candidateState = workbenchReview.profileCandidateReviewState(insight);
  const isResourceReview = isEventResourceCandidate(insight);
  actions.classList.toggle("resource-review-actions", isResourceReview);
  const reviewState = workbenchSession.state.review;
  const draftKey = insight?.id || ids.join(":");
  const submitDecision = (action, feedbackText = "") => submitGraphInsightDecision(
    ids,
    action,
    feedbackText,
    Boolean($(".explicit-pattern-confirm input", actions)?.checked),
  );
  const helper = document.createElement("p");
  helper.className = "insight-action-helper";
  helper.textContent = candidateState.sourceChanged ? candidateState.message : actionConfig.helper;
  const browse = document.createElement("div");
  browse.className = "graph-review-browse";
  const yes = document.createElement("button");
  yes.type = "button";
  yes.className = "decision-button yes";
  yes.textContent = actionConfig.primary;
  const edit = document.createElement("button");
  edit.type = "button";
  edit.className = "decision-button edit";
  edit.textContent = "修正";
  const editor = document.createElement("div");
  editor.className = "graph-feedback-box";
  const textarea = document.createElement("textarea");
  textarea.maxLength = 4000;
  textarea.placeholder = "把这条理解改成更贴近你的说法";
  textarea.value = workbenchReview.insightCorrectionDraft(
    insight,
    reviewState.draftsByInsight.get(draftKey),
    reviewState.draftsByInsight.has(draftKey),
  );
  textarea.hidden = isResourceReview;
  editor.classList.toggle("resource-structured-editor", isResourceReview);
  const submit = document.createElement("button");
  submit.type = "button";
  submit.className = "primary-button";
  submit.textContent = "保存修正并确认";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "secondary-button";
  cancel.textContent = "取消";
  const reject = document.createElement("button");
  reject.type = "button";
  reject.className = "decision-button no";
  reject.textContent = "不贴近";
  browse.append(helper);
  if (candidateState.sourceChanged) {
    browse.append(createProfileCandidateRegenerateButton(insight, container));
  }
  if (actionConfig.explicit) {
    const explicit = document.createElement("label");
    explicit.className = "explicit-pattern-confirm";
    explicit.innerHTML = '<input type="checkbox"> 我明确确认这确实是我反复出现的模式';
    browse.append(explicit);
  }
  const later = document.createElement("button");
  later.type = "button";
  later.className = "decision-button later";
  later.textContent = "稍后处理";
  const editorActions = document.createElement("div");
  editorActions.className = "feedback-actions";
  editorActions.append(submit, cancel);
  editor.append(textarea, editorActions);
  browse.append(yes, edit, reject, later);
  const syncMode = () => {
    const editing = reviewState.editingInsightIds.has(draftKey);
    browse.hidden = editing;
    editor.hidden = !editing;
    if (isResourceReview) resourceReviewWorkbench.setResourceReviewEditing(container, editing);
  };
  yes.addEventListener("click", () => submitDecision("confirm"));
  edit.addEventListener("click", () => {
    reviewState.editingInsightIds.add(draftKey);
    syncMode();
    if (isResourceReview) {
      $('[data-resource-field="name"]', container)?.focus();
    } else {
      textarea.focus();
    }
  });
  reject.addEventListener("click", () => submitDecision("reject"));
  later.addEventListener("click", () => submitDecision("defer"));
  textarea.addEventListener("input", () => {
    reviewState.draftsByInsight.set(draftKey, textarea.value);
  });
  submit.addEventListener("click", () => {
    const feedback = textarea.value.trim();
    if (!feedback && !isResourceReview) {
      showToast("先写下更贴近的表述");
      return;
    }
    submitDecision("correct", feedback);
  });
  cancel.addEventListener("click", () => {
    reviewState.editingInsightIds.delete(draftKey);
    reviewState.draftsByInsight.delete(draftKey);
    textarea.value = workbenchReview.insightCorrectionDraft(insight);
    if (isResourceReview) resourceReviewWorkbench.resetResourceReviewControls(container);
    syncMode();
    edit.focus();
  });
  if (
    isResourceReview
    && insight?.status === "editing"
    && insight?.metadata?.effect_review_requested === true
  ) {
    reviewState.editingInsightIds.add(draftKey);
  }
  actions.append(browse, editor);
  container.append(actions);
  appendResourceReviewControls(container, insight);
  ensurePortEvidenceSnapshot(container, insight, actions);
  syncMode();
  setProfileCandidateDecisionAvailability(candidateState, [yes, edit, submit]);
}

async function submitGraphInsightDecision(insightIds, action, feedbackText = "", explicitPattern = false) {
  const ids = Array.isArray(insightIds) ? insightIds.filter(Boolean) : [insightIds].filter(Boolean);
  if (!ids.length) return;
  const sourceInsight = ids.map(findPendingInsight).find(Boolean)
    || (graphData.nodes || []).map((item) => item.payload).find((item) => item && ids.includes(item.id));
  const resourceReview = isEventResourceCandidate(sourceInsight);
  const detail = $("#node-detail");
  if (detail?.dataset.reviewBusy === "true") return;
  setInsightReviewBusy(detail, true);
  try {
    const responses = [];
    for (const insightId of ids) {
      const candidate = findPendingInsight(insightId);
      if (!candidate) throw new Error("待判断理解已变化，请刷新后重试");
      responses.push(await requestInsightReview(candidate, action, detail, {
        editedClaim: feedbackText,
        explicitPattern,
      }));
    }
    const incomplete = responses.find((item) => item?.outcome === "needs_input");
    const replayed = responses.find((item) => item?.outcome === "replayed");
    const outcomeMessage = insightReviewOutcomeMessage(incomplete || replayed);
    if (outcomeMessage) showToast(outcomeMessage);
    if (incomplete) {
      if (resourceReview) await refreshResourceReviewAfterAction(sourceInsight);
      else await loadDashboard();
      return;
    }
    if (replayed && !shouldRefreshAfterInsightReview(replayed)) {
      if (sourceInsight) await loadReviewQueue(insightDecisionStage(sourceInsight));
      return;
    }
    if (action === "defer") {
      if (sourceInsight) await loadReviewQueue(insightDecisionStage(sourceInsight));
      return;
    }
    const createdPattern = responses.some((item) => item.promoted?.pattern);
    let message = action === "reject"
      ? `已标记 ${ids.length} 条理解为不贴近`
      : action === "defer"
        ? `已将 ${ids.length} 条理解移到队列末尾`
        : `已更新 ${ids.length} 条候选理解`;
    if (["confirm", "correct"].includes(action) && sourceInsight) {
      if (createdPattern) {
        message = "已确认这是反复出现的模式，并更新长期理解";
      } else if (
        sourceInsight.payload_kind !== "user_profile_field"
        && insightDecisionStage(sourceInsight) === "pattern"
      ) {
        message = "已确认这些经历有关联，尚未创建长期模式记忆";
      } else {
        message = insightConfirmationToast(sourceInsight, "yes");
      }
    }
    if (!outcomeMessage) showToast(message);
    if (["confirm", "correct", "reject"].includes(action)) {
      ids.forEach((id) => {
        workbenchSession.state.review.draftsByInsight.delete(id);
        workbenchSession.state.review.editingInsightIds.delete(id);
      });
    }
    selectedGraphEdgeId = null;
    selectedGraphNodeId = null;
    selectedPatternClusterId = null;
    selectedClusterEventId = null;
    selectedClusterPairId = null;
    if (resourceReview) await refreshResourceReviewAfterAction(sourceInsight);
    else await loadDashboard();
  } catch (error) {
    if (workbenchReview.shouldRefreshProfileCandidate(error)) {
      showToast("来源经历刚刚发生变化，已保留旧候选；请重新生成后再判断");
      await loadDashboard();
      await loadReviewQueue("pattern");
    } else {
      showApiError(error);
    }
  } finally {
    setInsightReviewBusy(detail, false);
  }
}

function renderFieldGroup(container, title, rows) {
  const section = document.createElement("div");
  section.className = "node-field-group";
  const heading = document.createElement("strong");
  heading.textContent = title;
  section.append(heading);
  rows.forEach(([label, value]) => {
    if (value === null || value === undefined || value === "") return;
    const row = document.createElement("div");
    row.className = "node-field";
    const key = document.createElement("span");
    key.textContent = label;
    const val = document.createElement("p");
    val.textContent = String(value);
    row.append(key, val);
    section.append(row);
  });
  if (section.children.length > 1) container.append(section);
}

function renderCollapsibleFieldGroup(container, title, rows) {
  const visibleRows = rows.filter(([, value]) => value !== null && value !== undefined && value !== "");
  if (!visibleRows.length) return;
  const section = document.createElement("details");
  section.className = "node-field-group";
  const heading = document.createElement("summary");
  const strong = document.createElement("strong");
  strong.textContent = title;
  heading.append(strong);
  section.append(heading);
  visibleRows.forEach(([label, value]) => {
    const row = document.createElement("div");
    row.className = "node-field";
    const key = document.createElement("span");
    key.textContent = label;
    const val = document.createElement("p");
    val.textContent = String(value);
    row.append(key, val);
    section.append(row);
  });
  container.append(section);
}

function signalSummary(signal) {
  if (!signal || typeof signal !== "object") return "";
  const key = psychKeyLabel(signal.schema || signal.mode || signal.coping_style || signal.activated_schema || "signal");
  const evidence = signal.evidence ? `：${signal.evidence}` : "";
  return `${key}${evidence}`;
}

function truncate(value, maximum) {
  return value.length > maximum ? `${value.slice(0, maximum)}...` : value;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function statusLabel(value) {
  return {
    active: "已保存",
    revised: "已修订",
    pending: "待确认",
    needs_review: "需要复核",
    retired: "已停用",
    archived: "已归档",
    discarded: "已拒绝",
    promoted: "已确认",
    proposed: "候选",
  }[value] || value;
}

function reviewStateLabel(item) {
  const state = item?.review_state;
  if (state) {
    return {
      pending: "待审核",
      confirmed: "已确认",
      rejected: "已拒绝",
      retired: "已停用",
    }[state] || state;
  }
  if (item?.memory_layer === "source_archive") {
    return item.review_status === "needs_review" ? "需校对" : "原始档案";
  }
  return statusLabel(item?.status || "");
}

function memoryLayerLabel(item) {
  return {
    L1: "L1 事件层",
    L2: "L2 长期记忆",
    L3: "L3 用户画像",
    source_archive: "原始档案",
    edge: "关系边",
  }[item?.memory_layer] || item?.memory_layer || "未标注层级";
}

function graphLayerLabel(layer) {
  return {
    source_archive: "原始档案",
    L1: "L1",
    L2: "L2",
    L3: "L3",
  }[layer] || layer || "未标注";
}

function schemaEvaluationStatusLabel(status) {
  return {
    assessed: "已评估",
    partially_assessed: "部分评估",
    unassessed: "未评估",
    stale: "版本过期",
    yes: "是",
    no: "否",
    uncertain: "不确定",
  }[status] || status || "未评估";
}

function schemaEvaluationStatusClass(status) {
  return ["assessed", "partially_assessed", "unassessed", "stale", "yes", "no", "uncertain"].includes(status)
    ? status
    : "unassessed";
}

function renderSchemaEvaluationReview(event) {
  const review = event?.schema_evaluation_review;
  const candidates = Array.isArray(review?.candidates) ? review.candidates : [];
  const anomalies = Array.isArray(review?.anomalies) ? review.anomalies : [];
  if (!candidates.length && !anomalies.length) return null;

  const section = document.createElement("section");
  section.className = "schema-evaluation-review";
  const heading = document.createElement("div");
  heading.className = "schema-evaluation-heading";
  const title = document.createElement("strong");
  title.textContent = "客观压力源评估（辅助证据）";
  const note = document.createElement("small");
  note.textContent = "只针对本次事件输出的候选图式；未评估项不会借用其他图式结论，也不会单独阻断候选。";
  heading.append(title, note);
  section.append(heading);

  candidates.forEach((candidate) => {
    const card = document.createElement("article");
    card.className = "schema-evaluation-card";
    const cardHeader = document.createElement("div");
    cardHeader.className = "schema-evaluation-card-header";
    const schema = document.createElement("strong");
    schema.textContent = psychKeyLabel(candidate.schema_id) || candidate.schema_id || "未命名图式";
    schema.title = candidate.schema_id || "";
    const status = document.createElement("span");
    const candidateStatus = schemaEvaluationStatusClass(candidate.status);
    status.className = `schema-evaluation-status ui-badge schema-evaluation-status--${candidateStatus}`;
    status.dataset.variant = candidateStatus === "assessed" ? "success" : ["partially_assessed", "stale"].includes(candidateStatus) ? "warning" : "secondary";
    status.textContent = schemaEvaluationStatusLabel(candidate.status);
    cardHeader.append(schema, status);
    card.append(cardHeader);

    const checks = document.createElement("div");
    checks.className = "schema-evaluation-checks";
    (Array.isArray(candidate.checks) ? candidate.checks : []).forEach((check) => {
      const row = document.createElement("div");
      row.className = "schema-evaluation-check";
      const question = document.createElement("p");
      question.className = "schema-evaluation-question";
      question.textContent = check.canonical_check || check.check_id || "未命名检查";
      const result = document.createElement("span");
      const checkStatus = schemaEvaluationStatusClass(check.status || check.result);
      result.className = `schema-evaluation-result ui-badge schema-evaluation-result--${checkStatus}`;
      result.dataset.variant = checkStatus === "yes" ? "success" : checkStatus === "uncertain" ? "warning" : "secondary";
      result.textContent = schemaEvaluationStatusLabel(check.status || check.result);
      const evidence = document.createElement("small");
      evidence.className = "schema-evaluation-evidence";
      evidence.textContent = check.status === "unassessed"
        ? "尚未评估；不借用其他图式的结论。"
        : `事件证据：${check.evidence_text || "未提供"}`;
      row.append(question, result, evidence);
      checks.append(row);
    });
    card.append(checks);
    if (candidate.reason) {
      const reason = document.createElement("small");
      reason.className = "schema-evaluation-reason";
      reason.textContent = `说明：${candidate.reason}`;
      card.append(reason);
    }
    section.append(card);
  });

  if (anomalies.length) {
    const audit = document.createElement("small");
    audit.className = "schema-evaluation-anomaly";
    audit.textContent = `已记录 ${anomalies.length} 条格式/校验异常，未纳入评估结论。`;
    section.append(audit);
  }
  return section;
}

function renderEvents(container, events) {
  container.replaceChildren();
  if (!events.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state inline-empty";
    empty.innerHTML = "<strong>暂无正式事件</strong><span>导入原文并提取后，事件会自动写入这里。</span>";
    container.append(empty);
    return;
  }
  events.forEach((event) => {
    const row = document.createElement("article");
    row.className = "event-row";

    const title = document.createElement("strong");
    title.textContent = event.title || "未命名记录";

    const summary = document.createElement("p");
    summary.textContent = event.summary;

    const badge = document.createElement("span");
    badge.className = `sensitivity ui-badge ${event.sensitivity}`;
    badge.dataset.variant = event.sensitivity === "trauma" ? "danger" : event.sensitivity === "sensitive" ? "warning" : "secondary";
    badge.textContent = sensitivityLabel(event.sensitivity);

    const source = document.createElement("span");
    source.className = "event-source";
    source.textContent = `${event.raw_ref || "手动输入"} · ${verificationLabel(event)} · ${reviewStateLabel(event)} · ${memoryLayerLabel(event)}`;

    row.append(title, summary, badge, source);
    container.append(row);
  });
}

function renderHappyMemoryNote() {
  const note = $("#happy-memory-note");
  if (!note || !dashboard) return;
  const positiveEvents = (dashboard.events || []).filter(isPositiveMemoryEvent);
  if (!positiveEvents.length) {
    note.hidden = true;
    note.replaceChildren();
    return;
  }
  const todayKey = new Date().toISOString().slice(0, 10);
  const index = stableIndex(todayKey, positiveEvents.length);
  const event = positiveEvents[index];
  note.hidden = false;
  note.innerHTML = `
    <p class="eyebrow">幸福回顾便签</p>
    <h2>${escapeHtml(event.title || "有一点亮的过往")}</h2>
    <p>${escapeHtml(truncate(event.summary || "", 180))}</p>
    <small>${escapeHtml(event.occurred_at ? formatDate(event.occurred_at, { dateOnly: true }) : formatDate(event.created_at, { dateOnly: true }))}</small>`;
}

function isPositiveMemoryEvent(event) {
  const text = [
    event.summary,
    event.title,
    ...(event.emotion_basic || []),
    ...(event.emotion_actual || []),
  ].join(" ");
  return /开心|快乐|幸福|满足|安心|放松|温暖|感动|希望|自豪|被爱|喜欢|愉快|轻松|平静|安全|欣慰|成就|兴奋|joy|happy|safe|warm|proud|relaxed/i.test(text);
}

function stableIndex(seed, length) {
  let hash = 0;
  for (const char of seed) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return hash % Math.max(length, 1);
}

function renderSourceArchive() {
  const list = $("#source-archive-list");
  const empty = $("#source-archive-empty");
  const noMatch = $("#source-archive-no-match");
  if (!list || !empty) return;
  const view = sourceArchive.getViewModel();
  const pageState = sourceArchiveController.state;
  const chunks = view.entries;
  list.replaceChildren();
  const firstPageLoading = pageState.status === "loading" && !chunks.length;
  empty.hidden = firstPageLoading || view.hasArchive || view.isFiltered;
  if (noMatch) {
    noMatch.hidden = firstPageLoading || !view.isFiltered || chunks.length > 0 || pageState.total !== 0;
    const copy = $("#source-archive-no-match-copy");
    if (copy) copy.textContent = "没有找到匹配当前条件的档案。";
  }
  if (firstPageLoading) {
    for (let index = 0; index < 3; index += 1) {
      const skeleton = document.createElement("div");
      skeleton.className = "archive-card paged-list-skeleton";
      skeleton.setAttribute("aria-hidden", "true");
      list.append(skeleton);
    }
  }
  const toggle = $("#archive-extract-toggle");
  const confirm = $("#archive-extract-confirm");
  if (toggle) {
    toggle.textContent = view.selectionMode ? "取消" : "提取 / 重新提取";
    toggle.classList.toggle("is-cancel", view.selectionMode);
    toggle.setAttribute("aria-pressed", String(view.selectionMode));
    if (confirm) {
      confirm.hidden = !view.selectionMode;
      setOutboundActionAvailability(
        confirm,
        view.selectedCount > 0,
        "确认后按当前策略开始处理",
      );
      const selectedMode = sourceArchive.getSelectedMode();
      const actionLabel = selectedMode === "reextract" ? "确认重新提取" : "确认提取";
      confirm.textContent = `${actionLabel}${view.selectedCount ? `（${view.selectedCount}）` : ""}`;
    }
  }
  $$("#archive-review-tabs button").forEach((button) => {
    button.classList.toggle("active", button.dataset.archiveReviewFilter === view.reviewFilter);
  });
  $$("#archive-extraction-tabs button").forEach((button) => {
    button.classList.toggle("active", button.dataset.archiveExtractionFilter === view.extractionFilter);
  });
  const selectionSummary = $("#archive-selection-summary");
  if (selectionSummary) selectionSummary.hidden = !view.selectionMode;
  const selectionCount = $("#archive-selection-count");
  if (selectionCount) selectionCount.textContent = `已选 ${view.selectedCount} / 已加载 ${view.allEntries.length} / 共 ${pageState.total ?? view.allEntries.length}`;
  const selectAll = $("#archive-select-all");
  if (selectAll) {
    selectAll.hidden = !view.selectionMode;
    selectAll.disabled = view.visibleSelectableCount === 0;
    selectAll.textContent = view.allVisibleSelectableSelected ? "取消选择已加载项" : "选择已加载的可处理档案";
  }
  chunks.forEach((chunk) => {
    const item = document.createElement("article");
    item.className = "archive-card";
    item.dataset.archiveCardId = chunk.id;
    item.dataset.itemId = chunk.id;
    const needsReview = chunk.review_status === "needs_review";
    if (needsReview) item.classList.add("needs-review");
    const isManualEvent = chunk.archive_kind === "manual_event";
    const extractableId = chunk.archive_extractable_id;
    const isExtractable = chunk.isSelectable;
    const isExtracted = chunk.isExtracted;
    const isPendingReextract = chunk.isPendingReextract;
    const cachedManagement = eventEditor.getManagement(chunk.id);
    const extractedEvents = cachedManagement?.events || [];
    if (isExtracted) item.classList.add("is-extracted");
    if (isPendingReextract) item.classList.add("is-pending-reextract");
    if (chunk.isProcessing) item.classList.add("is-processing");

    if (view.selectionMode) {
      item.classList.add("is-selecting");
      const check = document.createElement("label");
      check.className = `archive-select${isExtractable ? "" : " disabled"}`;
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.value = extractableId || chunk.id;
      checkbox.disabled = !isExtractable;
      checkbox.checked = isExtractable && chunk.isSelected;
      const selectionLabel = isExtractable
        ? `选择 ${chunk.title || chunk.raw_ref || "此片段"}`
        : archiveDisabledExtractReason(chunk);
      checkbox.setAttribute("aria-label", selectionLabel);
      check.title = selectionLabel;
      check.append(checkbox);
      item.append(check);
    }

    const button = document.createElement("button");
    button.className = "archive-card-head";
    button.type = "button";
    const closedLabel = needsReview ? "校对原文" : isManualEvent ? "修改记录" : "查看原文";
    button.dataset.archiveClosedLabel = closedLabel;
    const statusText = isManualEvent
      ? (chunk.isProcessing ? "提取中" : isPendingReextract ? "待重新提取" : isExtracted ? "已提取" : chunk.isModified ? "已修改" : "手动输入")
      : chunk.isProcessing
        ? "提取中"
        : isPendingReextract
        ? "原文已修改 · 待重新提取"
        : isExtracted
        ? cachedManagement
          ? `已提取 · ${extractedEvents.length} 个关联事件`
          : "已提取 · 展开查看关联事件"
        : chunk.isModified ? "已修改" : needsReview ? "需校对" : "未修改 · 未提取";
    const preview = archiveChunkText(chunk);
    const eventPreview = extractedEvents
      .slice(0, 3)
      .map((item) => item.event?.title || item.event?.summary || "未命名事件")
      .join(" · ");
    button.innerHTML = `
      <span>
        <strong>${escapeHtml(chunk.title || chunk.raw_ref || "未命名片段")}</strong>
        <small><span data-archive-card-event-status>${escapeHtml(statusText)}</span>${isExtractable ? " · 可提取" : ""}</small>
        <b class="archive-linked-events" data-archive-linked-events${eventPreview ? "" : " hidden"}>${eventPreview ? `关联事件：${escapeHtml(eventPreview)}${extractedEvents.length > 3 ? ` 等 ${extractedEvents.length} 个` : ""}` : ""}</b>
        <em>${escapeHtml(truncate(preview, 200))}</em>
      </span>
      <i><span class="material-icon" aria-hidden="true">&#xe5c5;</span><span class="archive-card-action-label">${closedLabel}</span></i>`;
    const body = document.createElement("div");
    body.className = "archive-card-body";
    body.dataset.archiveBodyId = chunk.id;
    const focus = eventEditor.peekFocus();
    const shouldOpen = eventEditor.selectedArchiveId === chunk.id || focus?.archiveId === chunk.id;
    body.hidden = !shouldOpen;
    body.append(createArchiveSourceSection(chunk), createArchiveEventManagementShell(chunk));
    button.setAttribute("aria-expanded", String(shouldOpen));
    if (shouldOpen) {
      $(".archive-card-action-label", button).textContent = "收起";
      $(".material-icon", button).style.transform = "rotate(180deg)";
    }
    button.addEventListener("click", () => {
      const opening = body.hidden;
      $$(".archive-card-body", list).forEach((other) => {
        if (other === body) return;
        other.hidden = true;
        const otherButton = other.previousElementSibling;
        otherButton?.setAttribute("aria-expanded", "false");
        const otherLabel = $(".archive-card-action-label", otherButton);
        if (otherLabel) otherLabel.textContent = otherButton?.dataset.archiveClosedLabel || "查看原文";
        const otherIcon = $(".material-icon", otherButton);
        if (otherIcon) otherIcon.style.transform = "";
      });
      body.hidden = !opening;
      button.setAttribute("aria-expanded", String(opening));
      $(".archive-card-action-label", button).textContent = opening
        ? "收起"
        : closedLabel;
      $(".material-icon", button).style.transform = opening ? "rotate(180deg)" : "";
      if (opening) {
        eventEditor.select(chunk.id, null);
        loadSourceArchiveManagement(chunk.id).catch((error) => showApiError(error));
      } else if (eventEditor.selectedArchiveId === chunk.id) {
        eventEditor.select(null, null);
      }
    });
    item.append(button, body);
    list.append(item);
    if (shouldOpen) {
      window.queueMicrotask(() => {
        loadSourceArchiveManagement(chunk.id, { focusEventId: focus?.eventId || null })
          .catch((error) => showApiError(error));
      });
    }
  });
  renderPagedListFooter(pageState, "source-archive", "原始档案");
}

function renderPagedListFooter(state, prefix, label) {
  const status = $(`#${prefix}-page-status`);
  const button = $(`#${prefix}-load-more`);
  if (!status || !button) return;
  const presentation = getPagedListPresentation(state, label);
  status.textContent = presentation.message;
  button.hidden = presentation.buttonHidden;
  button.disabled = presentation.buttonDisabled;
  button.textContent = presentation.buttonText;
}

function archiveChunkText(chunk) {
  return window.SourceArchive.archiveText(chunk);
}

function archiveDisabledExtractReason(chunk) {
  if (chunk.archive_extraction_status === "processing") return "提取中";
  if (chunk.isExtracted) return "已提取";
  if (chunk.review_status === "needs_review") return "需先校对";
  if (chunk.isManualEvent && !chunk.archive_extractable_id) return "这条手动记录暂不可提取";
  if (!chunk.eligible) return "暂不可提取";
  return "不可提取";
}

function createArchiveSourceSection(chunk) {
  const section = document.createElement("section");
  section.className = "archive-source-section";
  const heading = document.createElement("div");
  heading.className = "archive-subsection-heading";
  const copy = document.createElement("div");
  const title = document.createElement("h3");
  title.textContent = "原文";
  const description = document.createElement("p");
  description.textContent = chunk.isPendingReextract
    ? "原文已修改；旧事件仍可查看，但在重新提取前不会用于新的 AI 理解。"
    : chunk.isExtracted
    ? "这里修改的是原始材料。保存后旧事件仍可查看，但会退出新的 AI 理解。"
    : "这里修改的是原始材料，不会与提取事件共用表单。";
  copy.append(title, description);
  const badge = document.createElement("span");
  badge.className = "archive-subsection-badge ui-badge";
  badge.dataset.variant = chunk.isModified ? "warning" : "secondary";
  badge.textContent = chunk.isModified ? "已修改" : "原始材料";
  heading.append(copy, badge);
  section.append(heading, createSourceReviewForm(chunk));
  if (chunk.raw_ref && chunk.raw_ref !== chunk.title) {
    const source = document.createElement("details");
    source.className = "archive-source-reference";
    const summary = document.createElement("summary");
    summary.textContent = "查看原始来源标识";
    const value = document.createElement("p");
    value.textContent = chunk.raw_ref;
    source.append(summary, value);
    section.append(source);
  }
  return section;
}

function createArchiveEventManagementShell(chunk) {
  const section = document.createElement("section");
  section.className = "archive-event-section";
  section.dataset.archiveManagementId = chunk.id;
  const heading = document.createElement("div");
  heading.className = "archive-subsection-heading";
  const copy = document.createElement("div");
  const title = document.createElement("h3");
  title.textContent = "提取事件";
  const description = document.createElement("p");
  description.textContent = "每条事件都有独立内容、人物和操作；修改一条不会覆盖同源的其他事件。";
  copy.append(title, description);
  const count = document.createElement("span");
  count.className = "archive-subsection-badge ui-badge";
  count.dataset.variant = "secondary";
  count.dataset.archiveEventCount = "";
  count.textContent = "读取中";
  heading.append(copy, count);
  const content = document.createElement("div");
  content.className = "archive-management-content";
  content.dataset.archiveManagementContent = "";
  const cached = eventEditor.getManagement(chunk.id);
  if (cached) {
    renderArchiveManagementContent(content, chunk.id, cached);
  } else {
    content.append(createArchiveManagementMessage("正在读取关联事件…"));
  }
  section.append(heading, content);
  return section;
}

function archiveManagementSection(archiveId) {
  return $(`[data-archive-management-id="${CSS.escape(String(archiveId))}"]`);
}

function updateArchiveCardManagementSummary(archiveId, management) {
  const card = $(`[data-archive-card-id="${CSS.escape(String(archiveId))}"]`);
  if (!card) return;
  const events = management?.events || [];
  const status = card.querySelector("[data-archive-card-event-status]");
  const extractionStatus = management?.archive?.extraction_status
    || management?.archive?.archive_extraction_status;
  const hasAppliedExtraction = ["extracted", "pending_reextract"].includes(extractionStatus)
    || card.classList.contains("is-extracted")
    || card.classList.contains("is-pending-reextract");
  if (status && hasAppliedExtraction) {
    status.textContent = extractionStatus === "pending_reextract"
      ? `待重新提取 · ${events.length} 个历史事件`
      : `已提取 · ${events.length} 个关联事件`;
  }
  const preview = card.querySelector("[data-archive-linked-events]");
  if (!preview) return;
  const eventNames = events
    .slice(0, 3)
    .map((item) => item.event?.title || item.event?.summary || "未命名事件")
    .join(" · ");
  preview.hidden = !eventNames;
  preview.textContent = eventNames
    ? `关联事件：${eventNames}${events.length > 3 ? ` 等 ${events.length} 个` : ""}`
    : "";
}

function createArchiveManagementMessage(message, options = {}) {
  const state = document.createElement("div");
  state.className = `archive-management-state${options.error ? " is-error" : ""}`;
  const copy = document.createElement("span");
  copy.textContent = message;
  state.append(copy);
  if (options.retry) {
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "secondary-button compact-action";
    retry.textContent = "重新读取";
    retry.addEventListener("click", options.retry);
    state.append(retry);
  }
  return state;
}

async function loadSourceArchiveManagement(archiveId, options = {}) {
  eventEditor.setStoreId(workbenchSession.storeId);
  const normalizedArchiveId = String(archiveId);
  const hasFocusOption = Object.prototype.hasOwnProperty.call(options, "focusEventId");
  const pendingFocus = eventEditor.peekFocus();
  const focusEventId = hasFocusOption
    ? options.focusEventId
    : eventEditor.selectedArchiveId === normalizedArchiveId
      ? eventEditor.selectedEventId || null
      : pendingFocus?.archiveId === normalizedArchiveId
        ? pendingFocus.eventId
        : null;
  eventEditor.select(archiveId, focusEventId);
  const requestToken = eventEditor.beginManagementRequest(archiveId);
  const previousManagement = eventEditor.getManagement(archiveId);
  const section = archiveManagementSection(archiveId);
  const content = section?.querySelector("[data-archive-management-content]");
  if (content && !eventEditor.getManagement(archiveId)) {
    content.replaceChildren(createArchiveManagementMessage("正在读取关联事件…"));
  }
  try {
    const result = await api(
      `/api/source-archive/${encodeURIComponent(archiveId)}/management?user_id=${encodeURIComponent(USER_ID)}`,
    );
    if (!eventEditor.publishManagement(requestToken, result)) return false;
    syncDashboardFromArchiveManagement(result, previousManagement);
    const currentSection = archiveManagementSection(archiveId);
    const currentContent = currentSection?.querySelector("[data-archive-management-content]");
    if (currentContent) renderArchiveManagementContent(currentContent, archiveId, result);
    updateArchiveCardManagementSummary(archiveId, result);
    renderTimeline();
    const focus = eventEditor.peekFocus();
    const targetEventId = hasFocusOption
      ? options.focusEventId
      : focus?.archiveId === normalizedArchiveId
        ? focus.eventId
        : null;
    if (targetEventId) focusArchiveEventElement(archiveId, targetEventId);
    return true;
  } catch (error) {
    if (!eventEditor.isCurrentManagementRequest(requestToken) || error?.stale) return false;
    const currentContent = archiveManagementSection(archiveId)
      ?.querySelector("[data-archive-management-content]");
    if (currentContent) {
      currentContent.replaceChildren(createArchiveManagementMessage(
        error.message || "关联事件读取失败",
        {
          error: true,
          retry: () => loadSourceArchiveManagement(archiveId, options),
        },
      ));
    }
    return false;
  }
}

function syncDashboardFromArchiveManagement(management, previousManagement = null) {
  if (!dashboard || !management) return;
  const archiveId = String(management.archive?.id || "");
  const relatedIds = new Set((previousManagement?.events || []).map((item) => item.event?.id).filter(Boolean));
  const updates = new Map((management.events || []).map((item) => [item.event.id, item.event]));
  const visibleStatuses = new Set(["pending", "needs_review", "active", "revised"]);
  const retained = (dashboard.events || []).filter((event) => {
    const belongsToArchive = archiveId && String(event.source_archive_id || "") === archiveId;
    if (!belongsToArchive && !relatedIds.has(event.id) && !updates.has(event.id)) return true;
    const replacement = updates.get(event.id);
    return Boolean(replacement && visibleStatuses.has(replacement.status));
  });
  updates.forEach((event) => {
    if (!visibleStatuses.has(event.status)) return;
    retained.push({ ...event, source_archive_id: management.archive?.id || event.source_archive_id || null });
  });
  dashboard.events = [...new Map(retained.map((event) => [event.id, event])).values()];
}

function syncDashboardEventWrite(archiveId, eventId, result) {
  if (!dashboard || !eventId) return;
  const updatedEvent = result?.event || null;
  const targetId = String(eventId);
  const visibleStatuses = new Set(["pending", "needs_review", "active", "revised"]);
  const shouldDisplay = Boolean(
    updatedEvent
    && visibleStatuses.has(updatedEvent.status)
    && updatedEvent.verification_status !== "rejected",
  );
  let replaced = false;
  const events = [];
  (dashboard.events || []).forEach((event) => {
    if (String(event.id) !== targetId) {
      events.push(event);
      return;
    }
    replaced = true;
    if (shouldDisplay) {
      events.push({ ...updatedEvent, source_archive_id: String(archiveId) });
    }
  });
  if (!replaced && shouldDisplay) {
    events.push({ ...updatedEvent, source_archive_id: String(archiveId) });
  }
  dashboard.events = events;
  renderTimeline();
}

function focusArchiveEventElement(archiveId, eventId) {
  const section = archiveManagementSection(archiveId);
  const target = section?.querySelector(`[data-archive-event-id="${CSS.escape(String(eventId))}"]`);
  if (!target) {
    showToast("来源档案已打开，但这条事件当前不可用");
    eventEditor.consumeFocus();
    return false;
  }
  const details = target.matches("details") ? target : target.querySelector("details");
  if (details) details.open = true;
  target.classList.add("archive-event-focus");
  target.tabIndex = -1;
  target.focus({ preventScroll: true });
  target.scrollIntoView({ behavior: "smooth", block: "center" });
  window.setTimeout(() => target.classList.remove("archive-event-focus"), 1600);
  eventEditor.consumeFocus();
  return true;
}

function renderArchiveManagementContent(content, archiveId, management) {
  const section = content.closest("[data-archive-management-id]");
  const count = section?.querySelector("[data-archive-event-count]");
  const events = management?.events || [];
  if (count) count.textContent = `${events.length} 条`;
  content.replaceChildren();
  if (!events.length) {
    const extractionStatus = management?.archive?.extraction_status
      || management?.archive?.archive_extraction_status;
    const hasAppliedExtraction = ["extracted", "pending_reextract"].includes(extractionStatus);
    content.append(createArchiveManagementMessage(
      hasAppliedExtraction
        ? "当前没有可管理的事件。被拒绝的事件可在“其他设置 > 归档”查看。"
        : "这份原文还没有提取事件。",
    ));
    return;
  }
  const list = document.createElement("div");
  list.className = "archive-event-list";
  events.forEach((item) => list.append(createArchiveEventItem(archiveId, item)));
  content.append(list);
}

function rerenderArchiveManagement(archiveId) {
  const management = eventEditor.getManagement(archiveId);
  const section = archiveManagementSection(archiveId);
  const content = section?.querySelector("[data-archive-management-content]");
  if (management && content) renderArchiveManagementContent(content, archiveId, management);
}

function archiveManagementShowsError(archiveId) {
  return Boolean(
    archiveManagementSection(archiveId)
      ?.querySelector("[data-archive-management-content] .archive-management-state.is-error"),
  );
}

function finishArchiveSubmit(actionKey, archiveId) {
  eventEditor.finishSubmit(actionKey);
  if (!archiveManagementShowsError(archiveId)) rerenderArchiveManagement(archiveId);
}

async function refreshArchiveAfterWrite(archiveId, eventId, options = {}) {
  if (eventEditor.selectedArchiveId !== String(archiveId)) return false;
  const selectedEventId = eventEditor.selectedEventId;
  const focusEventId = selectedEventId === String(eventId)
    ? (options.hideTarget ? null : eventId)
    : selectedEventId;
  return loadSourceArchiveManagement(archiveId, { focusEventId });
}

function setArchiveFormBusy(form, busy) {
  const controls = $$('input, textarea, select, button', form);
  if (busy) {
    form.setAttribute("aria-busy", "true");
    controls.forEach((control) => {
      if (!("archiveWasDisabled" in control.dataset)) {
        control.dataset.archiveWasDisabled = control.disabled ? "true" : "false";
      }
      control.disabled = true;
    });
    return;
  }
  form.removeAttribute("aria-busy");
  controls.forEach((control) => {
    if (!("archiveWasDisabled" in control.dataset)) return;
    control.disabled = control.dataset.archiveWasDisabled === "true";
    delete control.dataset.archiveWasDisabled;
  });
}

function createArchiveEventItem(archiveId, item) {
  const event = item.event;
  const article = document.createElement("article");
  article.className = `archive-event-item archive-event-item--${event.status || "unknown"}`;
  article.dataset.archiveEventId = event.id;
  const details = document.createElement("details");
  details.className = "archive-event-details";
  details.open = eventEditor.selectedEventId === event.id
    || Boolean(eventEditor.getDraft(archiveId, event.id));
  const heading = document.createElement("summary");
  heading.className = "archive-event-summary-row";
  const headingCopy = document.createElement("span");
  const title = document.createElement("strong");
  title.textContent = event.title || "未命名事件";
  const excerpt = document.createElement("small");
  excerpt.textContent = event.summary || "暂无摘要";
  headingCopy.append(title, excerpt);
  const meta = document.createElement("span");
  meta.className = "archive-event-summary-meta";
  meta.innerHTML = `<b>${escapeHtml(eventDateLabel(event))}</b><em>${escapeHtml(statusLabel(event.status))} · ${escapeHtml(verificationLabel(event))}</em>`;
  heading.append(headingCopy, meta);
  const body = document.createElement("div");
  body.className = "archive-event-body";
  body.append(createArchiveEventOverview(event));
  const viewEvent = document.createElement("button");
  viewEvent.type = "button";
  viewEvent.className = "text-button";
  viewEvent.textContent = "查看完整事件";
  viewEvent.addEventListener("click", () => openGraphEvent(event.id));
  body.append(viewEvent);
  const schemaReview = renderSchemaEvaluationReview(event);
  if (schemaReview) body.append(schemaReview);
  const conflict = createArchiveEventConflict(archiveId, item);
  if (conflict) body.append(conflict);
  const draft = eventEditor.getDraft(archiveId, event.id);
  if (draft) body.append(createArchiveEventEditor(archiveId, item, draft));
  else body.append(createArchiveEventActions(archiveId, item));
  body.append(createArchivePersonSection(archiveId, item));
  details.append(heading, body);
  details.addEventListener("toggle", () => {
    if (details.open) eventEditor.select(archiveId, event.id);
    else if (eventEditor.selectedEventId === event.id) eventEditor.select(archiveId, null);
  });
  article.append(details);
  return article;
}

function createArchiveEventOverview(event) {
  const section = document.createElement("section");
  section.className = "archive-event-overview";
  const list = document.createElement("dl");
  const chains = event.emotion_chains || (event.emotion_chain ? [event.emotion_chain] : []);
  const schemaLabels = (event.schema_signals || []).map((item) => psychKeyLabel(item.schema)).filter(Boolean);
  const modes = (event.schema_mode_signals || []).map((item) => [
    window.EventEditor.MODE_LABELS[item.mode] || psychKeyLabel(item.mode),
    window.EventEditor.COPING_LABELS[item.coping_style] || psychKeyLabel(item.coping_style),
  ].filter(Boolean).join(" / ")).filter(Boolean);
  const overviewRows = [
    ["摘要", event.summary],
    ["发生时间", eventDateLabel(event)],
    ["发生了什么", event.fact?.what],
    ["结果", event.fact?.result],
    ["情境", event.fact?.context],
    ["事实触发", event.fact?.trigger],
    ["情绪", [...(event.emotion_basic || []), ...(event.emotion_actual || [])].join("、")],
    ["情绪强度", event.emotion_intensity ? `${event.emotion_intensity}/5` : ""],
    ["身体感受", event.body_sense],
    ["当时想法", event.thoughts],
    ["采取的行动", event.behavior],
    ["这件事的意义", event.meaning],
    ["重要程度", window.EventEditor.IMPORTANCE_LABELS[event.importance] || event.importance],
    ["敏感度", window.EventEditor.SENSITIVITY_LABELS[event.sensitivity] || event.sensitivity],
    ["事件标签", (event.pattern_tags || []).join("、")],
    ["图式判断", window.EventEditor.SCHEMA_CATEGORY_LABELS[event.schema_applicability?.category] || event.schema_applicability?.category],
    ["图式线索", schemaLabels.join("、")],
    ["模式与应对", modes.join("、")],
  ];
  chains.forEach((chain, index) => {
    overviewRows.splice(12 + index, 0, [
      `心理链 ${index + 1}`,
      [chain?.trigger, chain?.thought, chain?.emotion, chain?.behavior, chain?.outcome]
        .filter(Boolean)
        .join(" → "),
    ]);
  });
  overviewRows.forEach(([label, rawValue]) => {
    const value = String(rawValue || "").trim();
    if (!value) return;
    const term = document.createElement("dt");
    term.textContent = label;
    const description = document.createElement("dd");
    description.textContent = value;
    list.append(term, description);
  });
  section.append(list);
  return section;
}

function createArchiveEventActions(archiveId, item) {
  const event = item.event;
  const capabilities = item.capabilities || {};
  const actions = document.createElement("div");
  actions.className = "archive-event-actions";
  const eventBusy = ["confirm", "reject", "retire", "restore", "undo", "update"]
    .some((action) => eventEditor.isSubmitting(`event:${action}:${event.id}`));
  const addAction = (label, action, className = "secondary-button") => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = className;
    button.dataset.archiveEventAction = action;
    const actionKey = `event:${action}:${event.id}`;
    const busy = eventEditor.isSubmitting(actionKey);
    button.disabled = eventBusy;
    button.textContent = busy ? "处理中…" : label;
    button.addEventListener("click", () => submitArchiveEventAction(archiveId, item, action));
    actions.append(button);
  };
  if (capabilities.confirm) addAction("确认事件", "confirm", "primary-button");
  if (capabilities.edit) {
    const edit = document.createElement("button");
    edit.type = "button";
    edit.className = capabilities.confirm ? "secondary-button" : "primary-button";
    edit.dataset.archiveEventAction = "edit";
    edit.disabled = eventBusy;
    edit.textContent = capabilities.confirm ? "编辑并确认" : "编辑事件";
    edit.prepend(createMaterialIcon(0xe3c9));
    edit.addEventListener("click", () => {
      eventEditor.startDraft(archiveId, event);
      eventEditor.select(archiveId, event.id);
      rerenderArchiveManagement(archiveId);
      window.queueMicrotask(() => {
        const form = archiveManagementSection(archiveId)
          ?.querySelector(`[data-event-editor-id="${CSS.escape(event.id)}"]`);
        form?.querySelector("textarea[name='summary']")?.focus();
      });
    });
    actions.append(edit);
  }
  if (capabilities.reject) addAction("这条事件不成立", "reject", "danger-button");
  if (capabilities.retire) addAction("停用事件", "retire", "danger-button");
  if (capabilities.restore) addAction("恢复使用", "restore", "primary-button");
  if (capabilities.undo) addAction("撤销上次修改", "undo", "secondary-button");
  return actions;
}

async function submitArchiveEventAction(archiveId, item, action) {
  const event = item.event;
  const confirmations = {
    reject: "这会把事件标记为不成立，并从日常页面与 AI 使用中移出。继续吗？",
    retire: "停用后仍可在原始档案查看，但会立即退出 AI 使用。继续吗？",
    restore: "恢复后事件会重新进入正常使用；相关理解仍需你手动更新。继续吗？",
    undo: "将完整恢复上一次事件修改前的内容。人物新增、更换或移除不会一起撤销。继续吗？",
  };
  if (confirmations[action] && !window.confirm(confirmations[action])) return;
  const actionKey = `event:${action}:${event.id}`;
  if (!eventEditor.beginSubmit(actionKey)) return;
  rerenderArchiveManagement(archiveId);
  const route = {
    confirm: "confirm",
    reject: "confirm",
    retire: "retire",
    restore: "restore",
    undo: "undo",
  }[action];
  const body = {
    user_id: USER_ID,
    store_id: workbenchSession.storeId,
    command_id: newClientCommandId(`source01-event-${action}`),
    expected_revision: event.revision,
  };
  if (action === "confirm" || action === "reject") body.decision = action === "confirm" ? "yes" : "no";
  try {
    const result = await api(`/api/events/${encodeURIComponent(event.id)}/${route}`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    syncDashboardEventWrite(archiveId, event.id, result);
    if (action === "reject") eventEditor.clearDraft(archiveId, event.id);
    showToast(result.message || ({
      confirm: "事件已确认",
      reject: "已记录这条事件不成立",
      retire: "事件已停用，历史仍保留",
      restore: "事件已恢复使用",
      undo: "已撤销上一次事件修改",
    }[action]));
    await refreshArchiveAfterWrite(archiveId, event.id, { hideTarget: action === "reject" });
  } catch (error) {
    if (error.code === "revision_conflict") {
      eventEditor.setConflict(archiveId, event.id, error.payload?.details || {});
      await refreshArchiveAfterWrite(archiveId, event.id);
      showToast("这条事件刚刚发生变化，请核对最新内容后重试");
    } else {
      showApiError(error);
    }
  } finally {
    finishArchiveSubmit(actionKey, archiveId);
  }
}

function createArchiveEventConflict(archiveId, item) {
  const event = item.event;
  const conflict = eventEditor.getConflict(archiveId, event.id);
  if (!conflict) return null;
  const draft = eventEditor.getDraft(archiveId, event.id);
  const panel = document.createElement("section");
  panel.className = "archive-event-conflict";
  panel.setAttribute("role", "alert");
  const title = document.createElement("strong");
  title.textContent = "这条事件已在其他页面更新";
  const copy = document.createElement("p");
  copy.textContent = draft
    ? "你的草稿仍然保留。请先选择采用最新内容，或以最新版本为基线继续保留草稿。"
    : "刚才的操作基于旧版本，没有写入。请按最新内容重新执行需要的操作。";
  const actions = document.createElement("div");
  if (!draft) {
    const acknowledge = document.createElement("button");
    acknowledge.type = "button";
    acknowledge.className = "primary-button";
    acknowledge.textContent = "按最新内容继续";
    acknowledge.addEventListener("click", () => {
      eventEditor.clearConflict(archiveId, event.id);
      rerenderArchiveManagement(archiveId);
      window.queueMicrotask(() => {
        archiveManagementSection(archiveId)
          ?.querySelector(`[data-archive-event-id="${CSS.escape(event.id)}"] summary`)
          ?.focus();
      });
    });
    actions.append(acknowledge);
    panel.append(title, copy, actions);
    return panel;
  }
  const latest = conflict.latest?.event || event;
  const useLatest = document.createElement("button");
  useLatest.type = "button";
  useLatest.className = "secondary-button";
  useLatest.textContent = "采用最新内容";
  useLatest.addEventListener("click", () => {
    eventEditor.clearDraft(archiveId, event.id);
    eventEditor.clearConflict(archiveId, event.id);
    rerenderArchiveManagement(archiveId);
  });
  const keep = document.createElement("button");
  keep.type = "button";
  keep.className = "primary-button";
  keep.textContent = "保留草稿并重新核对";
  keep.addEventListener("click", () => {
    eventEditor.rebaseDraft(archiveId, latest);
    rerenderArchiveManagement(archiveId);
    showToast("草稿已保留，并改用最新版本作为保存基线");
  });
  actions.append(useLatest, keep);
  panel.append(title, copy, actions);
  return panel;
}

function createArchiveField(labelTextValue, control, hint = "") {
  const label = document.createElement("label");
  const text = document.createElement("span");
  text.textContent = labelTextValue;
  label.append(text, control);
  if (hint) {
    const help = document.createElement("small");
    help.textContent = hint;
    label.append(help);
  }
  return label;
}

function createArchiveSelect(name, options, value, allowEmpty = false) {
  const select = document.createElement("select");
  select.name = name;
  if (allowEmpty) {
    const empty = document.createElement("option");
    empty.value = "";
    empty.textContent = "未设置";
    select.append(empty);
  }
  Object.entries(options).forEach(([optionValue, label]) => {
    const option = document.createElement("option");
    option.value = optionValue;
    option.textContent = label;
    option.selected = String(value ?? "") === optionValue;
    select.append(option);
  });
  return select;
}

function createArchiveCheckboxGroup(name, options, selectedValues, accessibleLabel) {
  const fieldset = document.createElement("fieldset");
  fieldset.className = "archive-event-checkbox-group";
  fieldset.dataset.checkboxGroup = name;
  fieldset.setAttribute("aria-label", accessibleLabel || name);
  const selected = new Set(selectedValues || []);
  Object.entries(options).forEach(([value, label]) => {
    const item = document.createElement("label");
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.name = name;
    checkbox.value = value;
    checkbox.checked = selected.has(value);
    const roleName=document.createElement("span");roleName.textContent=label;
    const roleControls=document.createElement("span");roleControls.className="person-role-controls";
    item.append(checkbox, roleName, roleControls);
    fieldset.append(item);
  });
  return fieldset;
}

function archiveTextControl(name, value, options = {}) {
  const control = options.multiline ? document.createElement("textarea") : document.createElement("input");
  control.name = name;
  control.value = value || "";
  if (options.maxLength) control.maxLength = options.maxLength;
  if (options.placeholder) control.placeholder = options.placeholder;
  if (options.required) control.required = true;
  return control;
}

function checkedArchiveValues(form, name) {
  return $$(`input[name="${name}"]:checked`, form).map((input) => input.value);
}

function archiveModeCopingPairs(form) {
  return $$('[data-mode-coping-row]', form).map((row) => ({
    mode: row.querySelector('select[name="mode_pair_mode"]')?.value || "unknown",
    copingStyle: row.querySelector('select[name="mode_pair_coping"]')?.value || "unknown",
  }));
}

function archiveEmotionChains(form) {
  return $$('[data-emotion-chain-row]', form).map((row) => ({
    trigger: row.querySelector('[name="chain_trigger"]')?.value || "",
    thought: row.querySelector('[name="chain_thought"]')?.value || "",
    emotion: row.querySelector('[name="chain_emotion"]')?.value || "",
    behavior: row.querySelector('[name="chain_behavior"]')?.value || "",
    outcome: row.querySelector('[name="chain_outcome"]')?.value || "",
  }));
}

function createArchiveEmotionChainsEditor(chains) {
  const fieldset = document.createElement("fieldset");
  fieldset.className = "archive-event-form-section archive-emotion-chains-editor";
  const legend = document.createElement("legend");
  legend.textContent = "心理链（可选）";
  const heading = document.createElement("div");
  heading.className = "archive-emotion-chains-heading";
  const hint = document.createElement("small");
  hint.textContent = "同一事件可以有多条心理反应路径；按原文出现顺序排列。";
  const add = document.createElement("button");
  add.type = "button";
  add.className = "secondary-button compact-action";
  add.textContent = "添加一条心理链";
  heading.append(hint, add);
  const list = document.createElement("div");
  list.className = "archive-emotion-chains-list";
  const empty = document.createElement("p");
  empty.className = "archive-event-mode-empty";
  empty.textContent = "当前没有心理链。";

  const syncRows = () => {
    const rows = $$('[data-emotion-chain-row]', list);
    rows.forEach((row, index) => {
      row.querySelector("[data-emotion-chain-title]").textContent = `心理链 ${index + 1}`;
      row.querySelector('[data-emotion-chain-action="up"]').disabled = index === 0;
      row.querySelector('[data-emotion-chain-action="down"]').disabled = index === rows.length - 1;
    });
    empty.hidden = rows.length > 0;
  };

  const notifyChange = () => {
    syncRows();
    fieldset.dispatchEvent(new Event("change", { bubbles: true }));
  };

  const appendChain = (chain = {}) => {
    const row = document.createElement("section");
    row.className = "archive-emotion-chain-row";
    row.dataset.emotionChainRow = "";
    const rowHeading = document.createElement("div");
    rowHeading.className = "archive-emotion-chain-row-heading";
    const title = document.createElement("strong");
    title.dataset.emotionChainTitle = "";
    const actions = document.createElement("div");
    const moveButton = (label, action) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "text-button";
      button.textContent = label;
      button.dataset.emotionChainAction = action;
      button.addEventListener("click", () => {
        const sibling = action === "up" ? row.previousElementSibling : row.nextElementSibling;
        if (!sibling) return;
        if (action === "up") list.insertBefore(row, sibling);
        else list.insertBefore(sibling, row);
        notifyChange();
        button.focus();
      });
      return button;
    };
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "text-button danger-text";
    remove.textContent = "移除";
    remove.dataset.emotionChainAction = "remove";
    remove.addEventListener("click", () => {
      row.remove();
      notifyChange();
      add.focus();
    });
    actions.append(moveButton("上移", "up"), moveButton("下移", "down"), remove);
    rowHeading.append(title, actions);
    const grid = document.createElement("div");
    grid.className = "archive-event-form-grid chain";
    [
      ["chain_trigger", "触发", chain.trigger],
      ["chain_thought", "想法", chain.thought],
      ["chain_emotion", "情绪", chain.emotion],
      ["chain_behavior", "行为", chain.behavior],
      ["chain_outcome", "结果", chain.outcome],
    ].forEach(([name, label, value]) => grid.append(
      createArchiveField(label, archiveTextControl(name, value, { maxLength: 1000 })),
    ));
    row.append(rowHeading, grid);
    list.append(row);
    syncRows();
    return row.querySelector('[name="chain_trigger"]');
  };

  (Array.isArray(chains) ? chains : []).forEach((chain) => appendChain(chain));
  add.addEventListener("click", () => {
    const firstControl = appendChain();
    notifyChange();
    firstControl?.focus();
  });
  syncRows();
  fieldset.append(legend, heading, list, empty);
  return fieldset;
}

function createArchiveModeCopingEditor(pairs) {
  const section = document.createElement("section");
  section.className = "archive-event-mode-editor";
  const heading = document.createElement("div");
  heading.className = "archive-event-mode-heading";
  const copy = document.createElement("div");
  const title = document.createElement("strong");
  title.textContent = "模式与应对";
  const hint = document.createElement("small");
  hint.textContent = "每一行是一组对应关系；调整其他字段不会改变原有配对。";
  copy.append(title, hint);
  const add = document.createElement("button");
  add.type = "button";
  add.className = "secondary-button compact-action";
  add.textContent = "添加一组";
  heading.append(copy, add);
  const list = document.createElement("div");
  list.className = "archive-event-mode-list";
  const empty = document.createElement("p");
  empty.className = "archive-event-mode-empty";
  empty.textContent = "当前没有模式与应对记录。";
  const syncEmpty = () => {
    empty.hidden = Boolean(list.querySelector("[data-mode-coping-row]"));
  };
  const appendPair = (pair = {}) => {
    const row = document.createElement("div");
    row.className = "archive-event-mode-row";
    row.dataset.modeCopingRow = "";
    const mode = createArchiveSelect(
      "mode_pair_mode",
      window.EventEditor.MODE_LABELS,
      pair.mode || "unknown",
    );
    const coping = createArchiveSelect(
      "mode_pair_coping",
      window.EventEditor.COPING_LABELS,
      pair.copingStyle || pair.coping_style || "unknown",
    );
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "text-button danger-text";
    remove.textContent = "移除这组";
    remove.addEventListener("click", () => {
      row.remove();
      syncEmpty();
      section.dispatchEvent(new Event("change", { bubbles: true }));
      add.focus();
    });
    row.append(
      createArchiveField("模式状态", mode),
      createArchiveField("对应的应对方式", coping),
      remove,
    );
    list.append(row);
    syncEmpty();
    return mode;
  };
  (Array.isArray(pairs) ? pairs : []).forEach((pair) => appendPair(pair));
  add.addEventListener("click", () => {
    const mode = appendPair({ mode: "unknown", copingStyle: "unknown" });
    section.dispatchEvent(new Event("change", { bubbles: true }));
    mode.focus();
  });
  syncEmpty();
  section.append(heading, list, empty);
  return section;
}

function archiveEventSnapshotFromForm(form, draft) {
  const value = (name) => form.elements.namedItem(name)?.value || "";
  return {
    ...draft.snapshot,
    title: value("title"),
    summary: value("summary"),
    dateIntent: value("date_intent"),
    occurredAt: value("occurred_at"),
    fact: {
      what: value("fact_what"),
      result: value("fact_result"),
      context: value("fact_context"),
      trigger: value("fact_trigger"),
    },
    emotionBasic: value("emotion_basic"),
    emotionActual: value("emotion_actual"),
    emotionIntensity: value("emotion_intensity"),
    bodySense: value("body_sense"),
    thoughts: value("thoughts"),
    behavior: value("behavior"),
    meaning: value("meaning"),
    emotionChains: archiveEmotionChains(form),
    importance: value("importance"),
    sensitivity: value("sensitivity"),
    patternTags: value("pattern_tags"),
    schemaCategory: value("schema_category"),
    schemaLabels: checkedArchiveValues(form, "schema_labels"),
    modeCopingPairs: archiveModeCopingPairs(form),
  };
}

function createArchiveEventEditor(archiveId, item, draft) {
  const event = item.event;
  const snapshot = draft.snapshot;
  const form = document.createElement("form");
  form.className = "archive-event-editor";
  form.dataset.eventEditorId = event.id;
  const heading = document.createElement("div");
  heading.className = "archive-event-editor-heading";
  const title = document.createElement("strong");
  title.textContent = item.capabilities?.confirm ? "编辑并确认这条事件" : "编辑事件";
  const note = document.createElement("span");
  note.textContent = "保存后直接采用你的当前版本，不会再次要求确认同一次修改。";
  heading.append(title, note);
  form.append(heading);

  const basics = document.createElement("div");
  basics.className = "archive-event-form-grid";
  basics.append(
    createArchiveField("事件标题", archiveTextControl("title", snapshot.title, { maxLength: 120 })),
    createArchiveField("事件摘要", archiveTextControl("summary", snapshot.summary, { multiline: true, maxLength: 4000, required: true })),
  );
  form.append(basics);

  const dateRow = document.createElement("div");
  dateRow.className = "archive-event-form-grid compact";
  const dateIntent = createArchiveSelect("date_intent", {
    keep: "保持当前时间状态",
    set: "设置明确日期",
    unknown: "标记为未知时间",
  }, snapshot.dateIntent);
  const dateInput = document.createElement("input");
  dateInput.type = "date";
  dateInput.name = "occurred_at";
  dateInput.value = snapshot.occurredAt || "";
  dateInput.disabled = snapshot.dateIntent !== "set";
  dateIntent.addEventListener("change", () => {
    dateInput.disabled = dateIntent.value !== "set";
    if (!dateInput.disabled) dateInput.focus();
  });
  dateRow.append(
    createArchiveField("时间处理", dateIntent, "日期待确认时可以保持原状态，或明确设置/标记未知。"),
    createArchiveField("发生日期", dateInput),
  );
  form.append(dateRow);

  const facts = document.createElement("fieldset");
  facts.className = "archive-event-form-section";
  facts.innerHTML = "<legend>事实信息</legend>";
  const factGrid = document.createElement("div");
  factGrid.className = "archive-event-form-grid";
  factGrid.append(
    createArchiveField("发生了什么", archiveTextControl("fact_what", snapshot.fact.what, { multiline: true, maxLength: 4000 })),
    createArchiveField("结果", archiveTextControl("fact_result", snapshot.fact.result, { multiline: true, maxLength: 1000 })),
    createArchiveField("情境", archiveTextControl("fact_context", snapshot.fact.context, { multiline: true, maxLength: 1000 })),
    createArchiveField("事实触发", archiveTextControl("fact_trigger", snapshot.fact.trigger, { multiline: true, maxLength: 1000 })),
  );
  facts.append(factGrid);
  form.append(facts);

  const experience = document.createElement("fieldset");
  experience.className = "archive-event-form-section";
  experience.innerHTML = "<legend>感受与回应</legend>";
  const experienceGrid = document.createElement("div");
  experienceGrid.className = "archive-event-form-grid";
  const intensity = createArchiveSelect("emotion_intensity", {
    1: "1 很轻",
    2: "2 较轻",
    3: "3 中等",
    4: "4 较强",
    5: "5 很强",
  }, snapshot.emotionIntensity, true);
  experienceGrid.append(
    createArchiveField("基础情绪", archiveTextControl("emotion_basic", window.EventEditor.labelText(snapshot.emotionBasic), { maxLength: 240, placeholder: "用顿号分隔" })),
    createArchiveField("实际感受", archiveTextControl("emotion_actual", window.EventEditor.labelText(snapshot.emotionActual), { maxLength: 240, placeholder: "用顿号分隔" })),
    createArchiveField("情绪强度", intensity),
    createArchiveField("身体感受", archiveTextControl("body_sense", snapshot.bodySense, { multiline: true, maxLength: 2000 })),
    createArchiveField("当时想法", archiveTextControl("thoughts", snapshot.thoughts, { multiline: true, maxLength: 2000 })),
    createArchiveField("采取的行动", archiveTextControl("behavior", snapshot.behavior, { multiline: true, maxLength: 2000 })),
    createArchiveField("这件事的意义", archiveTextControl("meaning", snapshot.meaning, { multiline: true, maxLength: 2000 })),
  );
  experience.append(experienceGrid);
  form.append(experience);

  form.append(createArchiveEmotionChainsEditor(snapshot.emotionChains));

  const classifications = document.createElement("fieldset");
  classifications.className = "archive-event-form-section";
  classifications.innerHTML = "<legend>重要程度与结构化标签</legend>";
  const classificationGrid = document.createElement("div");
  classificationGrid.className = "archive-event-form-grid compact";
  classificationGrid.append(
    createArchiveField("重要程度", createArchiveSelect("importance", window.EventEditor.IMPORTANCE_LABELS, snapshot.importance)),
    createArchiveField("敏感度", createArchiveSelect("sensitivity", window.EventEditor.SENSITIVITY_LABELS, snapshot.sensitivity)),
    createArchiveField("事件标签", archiveTextControl("pattern_tags", window.EventEditor.labelText(snapshot.patternTags), { maxLength: 800, placeholder: "用顿号分隔" })),
    createArchiveField("图式判断", createArchiveSelect("schema_category", window.EventEditor.SCHEMA_CATEGORY_LABELS, snapshot.schemaCategory)),
  );
  classifications.append(classificationGrid);
  const structured = document.createElement("div");
  structured.className = "archive-event-structured-fields";
  const schemaGroup = document.createElement("section");
  const schemaTitle = document.createElement("strong");
  schemaTitle.textContent = "图式线索";
  schemaGroup.append(
    schemaTitle,
    createArchiveCheckboxGroup(
      "schema_labels",
      window.EventEditor.SCHEMA_LABELS,
      snapshot.schemaLabels,
      "图式线索",
    ),
  );
  structured.append(schemaGroup, createArchiveModeCopingEditor(snapshot.modeCopingPairs));
  classifications.append(structured);
  form.append(classifications);

  const error = document.createElement("div");
  error.className = "archive-event-form-error";
  error.setAttribute("role", "alert");
  const actions = document.createElement("div");
  actions.className = "archive-event-editor-actions";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "secondary-button";
  cancel.textContent = "取消";
  cancel.addEventListener("click", () => {
    if (eventEditor.isDirty(archiveId, event.id) && !window.confirm("放弃这条事件尚未保存的修改吗？")) return;
    eventEditor.clearDraft(archiveId, event.id);
    rerenderArchiveManagement(archiveId);
    window.queueMicrotask(() => {
      archiveManagementSection(archiveId)
        ?.querySelector(`[data-archive-event-id="${CSS.escape(event.id)}"] [data-archive-event-action="edit"]`)
        ?.focus();
    });
  });
  const save = document.createElement("button");
  save.type = "submit";
  save.className = "primary-button";
  const actionKey = `event:update:${event.id}`;
  const busy = eventEditor.isSubmitting(actionKey);
  save.disabled = busy;
  save.textContent = busy ? "保存中…" : item.capabilities?.confirm ? "保存修正并确认" : "保存修正";
  actions.append(cancel, save);
  form.append(error, actions);

  const persist = () => {
    eventEditor.setDraftSnapshot(archiveId, event.id, archiveEventSnapshotFromForm(form, draft));
  };
  form.addEventListener("input", persist);
  form.addEventListener("change", persist);
  form.addEventListener("submit", async (submitEvent) => {
    submitEvent.preventDefault();
    persist();
    const currentDraft = eventEditor.getDraft(archiveId, event.id);
    if (!currentDraft) return;
    const payload = window.EventEditor.buildEventPayload(currentDraft.snapshot);
    if (!payload.summary) {
      error.textContent = "事件摘要不能为空";
      form.elements.namedItem("summary")?.focus();
      return;
    }
    if (payload.occurred_at_action === "set" && !payload.occurred_at) {
      error.textContent = "请选择明确的发生日期，或改为保持/未知时间";
      dateInput.focus();
      return;
    }
    if (!eventEditor.beginSubmit(actionKey)) return;
    rerenderArchiveManagement(archiveId);
    try {
      const result = await api(`/api/events/${encodeURIComponent(event.id)}/update`, {
        method: "POST",
        body: JSON.stringify({
          user_id: USER_ID,
          store_id: workbenchSession.storeId,
          command_id: newClientCommandId("source01-event-update"),
          expected_revision: currentDraft.revision,
          event: payload,
        }),
      });
      syncDashboardEventWrite(archiveId, event.id, result);
      eventEditor.clearDraft(archiveId, event.id);
      showToast(result.message || "事件已修正，以后会优先采用你的版本");
      await refreshArchiveAfterWrite(archiveId, event.id);
    } catch (requestError) {
      if (requestError.code === "revision_conflict") {
        eventEditor.setConflict(archiveId, event.id, requestError.payload?.details || {});
        await refreshArchiveAfterWrite(archiveId, event.id);
        showToast("事件已在其他页面更新；你的草稿仍然保留");
      } else {
        showApiError(requestError);
      }
    } finally {
      finishArchiveSubmit(actionKey, archiveId);
    }
  });
  setArchiveFormBusy(form, busy);
  return form;
}

function rememberArchivePerson(person) {
  if (person?.id) sourceArchiveKnownPeople.set(person.id, person);
}

function archivePerson(personId) {
  if (!personId) return null;
  return sourceArchiveKnownPeople.get(personId)
    || (dashboard?.people || []).find((person) => person.id === personId)
    || null;
}

function archiveConfirmedPeople(excludedIds = []) {
  const excluded = new Set(excludedIds.filter(Boolean));
  const people = [...new Map([
    ...(dashboard?.people || []),
    ...sourceArchiveKnownPeople.values(),
  ].map((person) => [person.id, person])).values()];
  return people
    .filter((person) => (
      !excluded.has(person.id)
      && person.status === "active"
      && ["user_confirmed", "user_corrected"].includes(person.verification_status)
    ))
    .sort((left, right) => (
      String(left.canonical_name || "").localeCompare(String(right.canonical_name || ""), "zh-CN")
      || String(left.id).localeCompare(String(right.id))
    ));
}

function archivePersonOptionLabel(person) {
  const aliases = (person.aliases || []).filter((name) => name && name !== person.canonical_name);
  const details = [
    relationshipLabel(person.relationship_type),
    aliases.length ? `别名 ${aliases.slice(0, 2).join("、")}` : null,
    person.card_state === "absent" ? "暂无资料卡" : null,
    `ID ${String(person.id || "").slice(0, 8)}`,
  ].filter(Boolean).join(" · ");
  return `${person.canonical_name || aliases[0] || "未命名人物"} · ${details}`;
}

function createArchivePersonSection(archiveId, item) {
  const event = item.event;
  const mentions = item.person_mentions || [];
  const editable = Boolean(item.capabilities?.add_person);
  const section = document.createElement("section");
  section.className = "archive-event-people";
  const heading = document.createElement("div");
  heading.className = "archive-event-people-heading";
  const copy = document.createElement("div");
  const title = document.createElement("strong");
  title.textContent = `事件中的人物 ${mentions.length}`;
  const note = document.createElement("span");
  note.textContent = "新增、更换或移除只影响这条事件中的具体人物提及；原文、人物资料和历史不会被删除。";
  copy.append(title, note);
  heading.append(copy);
  if (editable) {
    const add = document.createElement("button");
    add.type = "button";
    add.className = "secondary-button compact-action";
    add.dataset.archivePersonAction = "add";
    add.textContent = "新增人物";
    add.addEventListener("click", () => {
      const existing = eventEditor.getPersonDraft(archiveId, event.id, "add", null);
      if (existing) eventEditor.clearPersonDraft(archiveId, event.id, "add", null);
      else {
        const people = archiveConfirmedPeople();
        eventEditor.setPersonDraft(archiveId, event.id, "add", null, {
          commandId: newClientCommandId("source01-person-add"),
          mentionText: "",
          mode: people.length ? "existing_person" : "new_person",
          targetPersonId: people[0]?.id || "",
          canonicalName: "",
          reason: "用户补充了事件中的人物",
        });
      }
      rerenderArchiveManagement(archiveId);
    });
    heading.append(add);
  }
  section.append(heading);

  const addDraft = eventEditor.getPersonDraft(archiveId, event.id, "add", null);
  if (addDraft) section.append(createArchivePersonEditor(archiveId, item, "add", null, addDraft));

  if (!mentions.length) {
    const empty = document.createElement("p");
    empty.className = "archive-event-people-empty";
    empty.textContent = editable ? "当前没有人物提及，可以按原文补充一个具体人物。" : "当前没有人物提及。";
    section.append(empty);
    return section;
  }
  const list = document.createElement("div");
  list.className = "archive-event-person-list";
  mentions.forEach((mention) => {
    const row = document.createElement("article");
    row.className = "archive-event-person-row";
    const summary = document.createElement("div");
    const name = document.createElement("strong");
    name.textContent = mention.mention_text || "未命名称呼";
    const current = archivePerson(mention.resolved_person_id);
    const meta = document.createElement("span");
    meta.textContent = current
      ? `当前人物：${archivePersonOptionLabel(current)}`
      : `当前状态：${identityMentionStatusLabel(mention.resolution_status)}`;
    summary.append(name, meta);
    row.append(summary);
    if (editable) {
      const actions = document.createElement("div");
      actions.className = "archive-event-person-actions";
      if (mention.resolved_person_id) {
        const change = document.createElement("button");
        change.type = "button";
        change.className = "text-button";
        change.dataset.archivePersonAction = "reassign";
        change.dataset.archivePersonMentionId = mention.id;
        change.textContent = "更换人物";
        change.addEventListener("click", () => {
          const existing = eventEditor.getPersonDraft(archiveId, event.id, "reassign", mention.id);
          if (existing) eventEditor.clearPersonDraft(archiveId, event.id, "reassign", mention.id);
          else {
            const people = archiveConfirmedPeople([mention.resolved_person_id]);
            eventEditor.setPersonDraft(archiveId, event.id, "reassign", mention.id, {
              commandId: newClientCommandId("source01-person-reassign"),
              mode: people.length ? "existing_person" : "new_person",
              targetPersonId: people[0]?.id || "",
              canonicalName: "",
              reason: "这条事件中的人物对应错误",
            });
          }
          rerenderArchiveManagement(archiveId);
        });
        actions.append(change);
      }
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "text-button danger-text";
      const actionKey = `person:retire:${mention.id}`;
      remove.disabled = eventEditor.isSubmitting(actionKey);
      remove.textContent = remove.disabled ? "移除中…" : "移除";
      remove.addEventListener("click", () => submitArchivePersonRetire(archiveId, item, mention));
      actions.append(remove);
      row.append(actions);
    }
    const reassignDraft = eventEditor.getPersonDraft(archiveId, event.id, "reassign", mention.id);
    if (reassignDraft) row.append(createArchivePersonEditor(archiveId, item, "reassign", mention, reassignDraft));
    list.append(row);
  });
  section.append(list);
  return section;
}

function focusArchivePersonAction(archiveId, eventId, action, mentionId = null) {
  window.queueMicrotask(() => {
    const eventItem = archiveManagementSection(archiveId)
      ?.querySelector(`[data-archive-event-id="${CSS.escape(String(eventId))}"]`);
    const selector = action === "add"
      ? '[data-archive-person-action="add"]'
      : `[data-archive-person-action="reassign"][data-archive-person-mention-id="${CSS.escape(String(mentionId))}"]`;
    eventItem?.querySelector(selector)?.focus();
  });
}

function createArchivePersonEditor(archiveId, item, action, mention, draft) {
  const event = item.event;
  const form = document.createElement("form");
  form.className = "archive-person-editor";
  form.dataset.archivePersonEditor = `${action}:${mention?.id || "new"}`;
  const people = archiveConfirmedPeople(action === "reassign" ? [mention?.resolved_person_id] : []);
  const persist = () => {
    eventEditor.setPersonDraft(archiveId, event.id, action, mention?.id || null, {
      ...draft,
      mentionText: form.elements.namedItem("mention_text")?.value || draft.mentionText || "",
      mode: form.elements.namedItem("target_mode")?.value || draft.mode,
      targetPersonId: form.elements.namedItem("target_person_id")?.value || "",
      canonicalName: form.elements.namedItem("canonical_name")?.value || "",
      reason: form.elements.namedItem("reason")?.value || draft.reason || "",
    });
  };
  if (action === "add") {
    form.append(createArchiveField(
      "事件中的称呼",
      archiveTextControl("mention_text", draft.mentionText, {
        maxLength: 160,
        required: true,
        placeholder: "例如：小周、主管、阿林",
      }),
      "保留事件里实际出现的称呼，不会改写原文。",
    ));
  }
  const mode = createArchiveSelect("target_mode", {
    existing_person: "选择已确认人物",
    new_person: "建立一个新人物身份",
  }, draft.mode);
  form.append(createArchiveField("人物处理", mode));
  const existing = createArchiveSelect(
    "target_person_id",
    Object.fromEntries(people.map((person) => [person.id, archivePersonOptionLabel(person)])),
    draft.targetPersonId,
    true,
  );
  const existingField = createArchiveField(
    "选择人物",
    existing,
    "同名人物会显示关系、别名和 ID，避免误选。",
  );
  const newName = archiveTextControl("canonical_name", draft.canonicalName, {
    maxLength: 120,
    placeholder: "只确认身份；不会自动建立资料卡",
  });
  const newField = createArchiveField("新人物名称", newName);
  form.append(existingField, newField);
  if (action === "reassign") {
    form.append(createArchiveField("更换原因", archiveTextControl("reason", draft.reason, { maxLength: 500 })));
  }
  const error = document.createElement("div");
  error.className = "archive-person-editor-error";
  error.setAttribute("role", "alert");
  form.append(error);
  const actions = document.createElement("div");
  actions.className = "archive-person-editor-actions";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "secondary-button";
  cancel.textContent = "取消";
  cancel.addEventListener("click", () => {
    eventEditor.clearPersonDraft(archiveId, event.id, action, mention?.id || null);
    rerenderArchiveManagement(archiveId);
    focusArchivePersonAction(archiveId, event.id, action, mention?.id || null);
  });
  const submit = document.createElement("button");
  submit.type = "submit";
  submit.className = "primary-button";
  const actionKey = `person:${action}:${mention?.id || event.id}`;
  const busy = eventEditor.isSubmitting(actionKey);
  submit.disabled = busy;
  submit.textContent = busy ? "保存中…" : action === "add" ? "确认新增" : "确认更换";
  actions.append(cancel, submit);
  form.append(actions);
  const syncMode = () => {
    existingField.hidden = mode.value !== "existing_person";
    newField.hidden = mode.value !== "new_person";
    persist();
  };
  mode.addEventListener("change", syncMode);
  form.addEventListener("input", persist);
  form.addEventListener("change", persist);
  syncMode();
  form.addEventListener("submit", async (submitEvent) => {
    submitEvent.preventDefault();
    persist();
    const currentDraft = eventEditor.getPersonDraft(archiveId, event.id, action, mention?.id || null);
    if (!currentDraft) return;
    if (action === "add" && !String(currentDraft.mentionText || "").trim()) {
      error.textContent = "请填写事件中的称呼";
      form.elements.namedItem("mention_text")?.focus();
      return;
    }
    if (currentDraft.mode === "existing_person" && !currentDraft.targetPersonId) {
      error.textContent = "请选择正确人物";
      existing.focus();
      return;
    }
    if (currentDraft.mode === "new_person" && !String(currentDraft.canonicalName || "").trim()) {
      error.textContent = "请填写新人物名称";
      newName.focus();
      return;
    }
    await submitArchivePersonEditor(archiveId, item, action, mention, currentDraft);
  });
  setArchiveFormBusy(form, busy);
  return form;
}

async function loadArchivePersonRevision(personId) {
  if (!personId) return null;
  const result = await api(`/api/people/${encodeURIComponent(personId)}/management?user_id=${encodeURIComponent(USER_ID)}`);
  rememberArchivePerson(result.person);
  return result.person;
}

async function submitArchivePersonEditor(archiveId, item, action, mention, draft) {
  const event = item.event;
  const actionKey = `person:${action}:${mention?.id || event.id}`;
  if (!eventEditor.beginSubmit(actionKey)) return;
  rerenderArchiveManagement(archiveId);
  try {
    const target = draft.mode === "existing_person"
      ? await loadArchivePersonRevision(draft.targetPersonId)
      : null;
    const body = {
      user_id: USER_ID,
      store_id: workbenchSession.storeId,
      command_id: draft.commandId,
      expected_revision: event.revision,
      target_mode: draft.mode,
    };
    if (draft.mode === "existing_person") {
      body.target_person_id = target.id;
      body.expected_target_person_revision = target.revision;
    } else {
      body.canonical_name = String(draft.canonicalName || "").trim();
    }
    let result;
    if (action === "add") {
      body.mention_text = String(draft.mentionText || "").trim();
      body.reason = draft.reason || "用户补充了事件中的人物";
      result = await api(`/api/events/${encodeURIComponent(event.id)}/person-mentions`, {
        method: "POST",
        body: JSON.stringify(body),
      });
      rememberArchivePerson(result.person);
    } else {
      const current = await loadArchivePersonRevision(mention.resolved_person_id);
      Object.assign(body, {
        event_id: event.id,
        current_person_id: current.id,
        expected_mention_revision: mention.revision,
        expected_identity_event_version: mention.identity_event_version,
        expected_event_revision: event.revision,
        expected_current_person_revision: current.revision,
        reason: String(draft.reason || "").trim() || "这条事件中的人物对应错误",
      });
      result = await api(`/api/person-mentions/${encodeURIComponent(mention.id)}/reassign`, {
        method: "POST",
        body: JSON.stringify(body),
      });
      rememberArchivePerson(result.old_person);
      rememberArchivePerson(result.new_person);
    }
    eventEditor.clearPersonDraft(archiveId, event.id, action, mention?.id || null);
    showToast(result.message || (action === "add" ? "已补充事件人物" : "已更换事件对应人物"));
    await refreshArchiveAfterWrite(archiveId, event.id);
  } catch (error) {
    if (error.code === "revision_conflict") {
      await refreshArchiveAfterWrite(archiveId, event.id);
      showToast("人物信息刚刚变化；你的输入仍然保留，请核对后重试");
    } else {
      showApiError(error);
    }
  } finally {
    finishArchiveSubmit(actionKey, archiveId);
  }
}

async function submitArchivePersonRetire(archiveId, item, mention) {
  if (!window.confirm("只移除这条事件中的人物关联；原文、人物资料和历史都不会被删除。继续吗？")) return;
  const event = item.event;
  const actionKey = `person:retire:${mention.id}`;
  if (!eventEditor.beginSubmit(actionKey)) return;
  rerenderArchiveManagement(archiveId);
  try {
    const current = mention.resolved_person_id
      ? await loadArchivePersonRevision(mention.resolved_person_id)
      : null;
    const body = {
      user_id: USER_ID,
      store_id: workbenchSession.storeId,
      command_id: newClientCommandId("source01-person-retire"),
      event_id: event.id,
      expected_revision: event.revision,
      expected_mention_revision: mention.revision,
      expected_identity_event_version: mention.identity_event_version,
      current_person_id: current?.id || null,
      reason: "用户移除了事件中的人物关联",
    };
    if (current) body.expected_current_person_revision = current.revision;
    const result = await api(`/api/person-mentions/${encodeURIComponent(mention.id)}/retire`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    rememberArchivePerson(result.old_person);
    eventEditor.clearPersonDraft(archiveId, event.id, "reassign", mention.id);
    showToast(result.message || "已移除这条事件中的人物关联；原文和历史仍保留");
    await refreshArchiveAfterWrite(archiveId, event.id);
  } catch (error) {
    if (error.code === "revision_conflict") {
      const refreshed = await refreshArchiveAfterWrite(archiveId, event.id);
      showToast(refreshed
        ? "人物关联刚刚变化，已读取最新状态"
        : "人物关联刚刚变化；请重新打开档案核对最新状态");
    } else {
      showApiError(error);
    }
  } finally {
    finishArchiveSubmit(actionKey, archiveId);
  }
}

function createSourceReviewForm(chunk) {
  const form = document.createElement("form");
  form.className = "source-review-form";
  const isManualEvent = chunk.archive_kind === "manual_event";
  const title = document.createElement("input");
  title.maxLength = 120;
  title.value = chunk.title || "";
  title.placeholder = "片段标题";
  const content = document.createElement("textarea");
  content.maxLength = 12000;
  content.required = true;
  content.value = archiveChunkText(chunk);
  const controls = document.createElement("div");
  controls.className = "source-review-actions";
  const sensitivity = document.createElement("select");
  ["normal", "sensitive", "trauma"].forEach((value) => {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = sensitivityLabel(value);
    option.selected = chunk.sensitivity === value;
    sensitivity.append(option);
  });
  sensitivity.disabled = isManualEvent;
  const status = document.createElement("span");
  status.className = "source-review-status";
  const needsReview = chunk.review_status === "needs_review";
  status.textContent = needsReview
    ? `需要校对：${reviewReasonLabels(chunk.review_reasons).join("、") || "内容异常"}`
    : isManualEvent
      ? "这是你手动写入的记录，在这里修改后会同步到时间线"
      : "原文可直接提取，也可以在这里修正";
  const submit = document.createElement("button");
  submit.type = "submit";
  submit.className = "primary-button";
  submit.textContent = needsReview ? "完成校对" : "保存修改";
  const deleteButton = document.createElement("button");
  deleteButton.type = "button";
  deleteButton.className = "danger-button";
  deleteButton.textContent = "删除";
  deleteButton.prepend(createMaterialIcon(0xe872));
  deleteButton.disabled = chunk.archive_extraction_status === "processing";
  deleteButton.addEventListener("click", async () => {
    if (deleteButton.disabled) return;
    const hasDerivedContent = ["extracted", "pending_reextract"].includes(chunk.archive_extraction_status);
    const warning = hasDerivedContent
      ? "这条原始档案已经提取。删除后会同时删除它产生的关联事件和候选洞察，确定继续吗？"
      : "删除后这条原始档案将从数据库中移除，确定继续吗？";
    if (!window.confirm(warning)) return;
    setArchiveFormBusy(form, true);
    try {
      const result = await api(`/api/source-archive/${encodeURIComponent(chunk.id)}/delete`, {
        method: "POST",
        body: JSON.stringify({
          user_id: USER_ID,
          confirm: true,
          delete_derived: hasDerivedContent,
        }),
      });
      showToast(result.message || "原始档案已删除");
      await loadDashboard();
    } catch (error) {
      showApiError(error);
    } finally {
      if (form.isConnected) setArchiveFormBusy(form, false);
    }
  });
  controls.append(sensitivity, status, submit, deleteButton);
  form.append(title, content, controls);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (
      chunk.hasAppliedExtraction
      && !isManualEvent
      && !window.confirm("保存后，旧事件仍可查看，但在重新提取前不会用于新的 AI 理解。仍要保存这次原文修改吗？")
    ) return;
    setArchiveFormBusy(form, true);
    try {
      const result = await api(`/api/source-archive/${encodeURIComponent(chunk.id)}/correct`, {
        method: "POST",
        body: JSON.stringify({
          user_id: USER_ID,
          store_id: workbenchSession.storeId,
          command_id: newClientCommandId("source02-source-correct"),
          expected_revision: chunk.revision,
          title: title.value,
          content: content.value,
          sensitivity: sensitivity.value,
        }),
      });
      showToast(result.message || "原始档案已保存");
      await loadDashboard();
    } catch (error) {
      showApiError(error);
    } finally {
      if (form.isConnected) setArchiveFormBusy(form, false);
    }
  });
  return form;
}

function focusArchiveEvent(archiveId, eventId) {
  if (!archiveId || !eventId) return false;
  eventEditor.setFocus(archiveId, eventId);
  sourceArchive.clearFilters();
  const search = $("#archive-search");
  if (search) search.value = "";
  showView("archive");
  renderSourceArchive();
  return true;
}

function renderTimeline() {
  const container = $("#timeline-events");
  const summary = $("#timeline-result-summary");
  container.replaceChildren();
  const query = timelineSearchQuery.trim().toLowerCase();
  const events = timelineController.state.items;
  const clearSearch = $("#timeline-search-clear");
  if (clearSearch) clearSearch.hidden = !query;
  if (summary) {
    summary.replaceChildren();
    const count = document.createElement("strong");
    count.textContent = `${events.length}${timelineController.state.total == null ? "" : ` / ${timelineController.state.total}`} 条记录`;
    const note = document.createElement("span");
    note.textContent = query
      ? `正在查看“${timelineSearchQuery.trim()}”的匹配结果`
      : "按发生月份归档，可搜索或跳转到一个月份。";
    summary.append(count, note);
  }
  if (!events.length) {
    if (timelineController.state.status === "loading") {
      for (let index = 0; index < 3; index += 1) {
        const skeleton = document.createElement("div");
        skeleton.className = "timeline-item paged-list-skeleton";
        skeleton.setAttribute("aria-hidden", "true");
        container.append(skeleton);
      }
      renderPagedListFooter(timelineController.state, "timeline", "时间线");
      return;
    }
    const empty = document.createElement("div");
    empty.className = "empty-state inline-empty";
    empty.innerHTML = query
      ? "<strong>没有匹配的事件</strong><span>换个关键词试试。</span>"
      : "<strong>暂无时间线事件</strong><span>提取出的事件会自动进入时间线，候选理解仍需确认。</span>";
    container.append(empty);
    renderPagedListFooter(timelineController.state, "timeline", "时间线");
    return;
  }
  timelineView.groupTimelineEvents(events, { eventTimeValue, eventHasConfirmedDate }).forEach(({ items: monthEvents, key: monthKey }) => {
    const section = document.createElement("section");
    section.className = "timeline-month-group";
    section.dataset.month = monthKey;
    const groupDate = eventHasConfirmedDate(monthEvents[0]) ? new Date(monthEvents[0].occurred_at) : null;
    const label = monthKey === "date-pending"
      ? "日期待确认"
      : monthKey === "undated"
        ? "未标注时间"
      : `${groupDate.getFullYear()} 年 ${groupDate.getMonth() + 1} 月`;
    const header = document.createElement("header");
    header.className = "timeline-month-header";
    header.innerHTML = `<span>${escapeHtml(label)}</span><small>${monthEvents.length} 条</small>`;
    section.append(header);
    const items = document.createElement("div");
    items.className = "timeline-month-items";
    monthEvents.forEach((event) => {
    const item = document.createElement("article");
    item.className = "timeline-item";
    item.id = `timeline-${monthKey}-${event.id}`;
    item.dataset.itemId = event.id;

    const time = document.createElement("time");
    time.className = "timeline-event-date";
    time.textContent = eventDateLabel(event);

    const title = document.createElement("h3");
    const eventLink = document.createElement("button");
    eventLink.type = "button";
    eventLink.className = "text-link-button";
    eventLink.textContent = event.title || "未命名记录";
    eventLink.addEventListener("click", () => openGraphEvent(event.id));
    title.append(eventLink);

    const summary = document.createElement("p");
    summary.className = "timeline-event-summary";
    summary.textContent = event.summary;

    const tags = document.createElement("div");
    tags.className = "timeline-event-tags";
    [...(event.fact?.who || []).slice(0, 2).map((value) => ({ value, kind: "person" })),
      ...(event.emotion_basic || []).slice(0, 2).map((value) => ({ value, kind: "emotion" }))].forEach(({ value, kind }) => {
      const tag = document.createElement("span");
      tag.className = `ui-badge timeline-${kind}-badge`;
      tag.textContent = value;
      tags.append(tag);
    });

    const source = document.createElement("small");
    source.className = "timeline-source";
    source.textContent =
      `来源：${event.raw_ref || "手动输入"}` +
      (eventHasConfirmedDate(event) ? ` · 保存：${formatDate(event.created_at)}` : "") +
      (event.occurred_at_reason ? ` · ${event.occurred_at_reason}` : "") +
      ` · ${statusLabel(event.status)} · ${verificationLabel(event)}`;

    const details = document.createElement("details");
    details.className = "timeline-event-details";
    const detailsSummary = document.createElement("summary");
    detailsSummary.textContent = "事件详情";
    const detailsBody = document.createElement("div");
    detailsBody.className = "timeline-event-details-body";
    const actions = document.createElement("div");
    actions.className = "timeline-event-actions";
    const sourceButton = document.createElement("button");
    sourceButton.type = "button";
    sourceButton.className = "text-button";
    if (event.source_archive_id) {
      sourceButton.textContent = "查看来源";
      sourceButton.addEventListener("click", () => focusArchiveEvent(event.source_archive_id, event.id));
    } else {
      sourceButton.textContent = "来源暂不可定位";
      sourceButton.disabled = true;
      sourceButton.classList.add("is-unavailable");
    }
    actions.append(sourceButton);

    const schemaReview = renderSchemaEvaluationReview(event);
    detailsBody.append(source);
    if (schemaReview) detailsBody.append(schemaReview);
    detailsBody.append(actions);
    details.append(detailsSummary, detailsBody);
    item.append(time, title, tags, summary, details);
    items.append(item);
  });
    section.append(items);
    container.append(section);
  });
  renderPagedListFooter(timelineController.state, "timeline", "时间线");
}

let selectedResourceCandidateId = null;

function currentReviewStageCounts() {
  const reviewState = workbenchSession.state.review;
  if (reviewState.stageCounts && typeof reviewState.stageCounts === "object") {
    return reviewState.stageCounts;
  }
  if (!dashboard) return null;
  return (dashboard.pending_insights || []).reduce((counts, insight) => {
    counts[insightDecisionStage(insight)] += 1;
    return counts;
  }, { event: 0, resource: 0, pattern: 0 });
}

async function refreshAfterInsightReview(insight) {
  const refreshed = await loadReviewQueue(insightDecisionStage(insight));
  loadDashboard({ includeReview: false }).catch((error) => {
    if (!error?.stale) showApiError(error, "工作台刷新失败");
  });
  return refreshed;
}

function renderReviewCounts(stageCounts = currentReviewStageCounts()) {
  const pending = $("#pending-count");
  if (pending) {
    pending.textContent = stageCounts
      ? Object.values(stageCounts).reduce((sum, value) => sum + Number(value || 0), 0)
      : "…";
  }
  $$('[data-insight-stage]').forEach((button) => {
    const count = $("span", button);
    if (count) count.textContent = stageCounts ? Number(stageCounts[button.dataset.insightStage] || 0) : "…";
  });
}

function renderInsights() {
  const container = $("#insight-list");
  const empty = $("#insight-empty");
  if (!container || !empty) return;
  if (reviewEntryPending) {
    reviewEntryPending = false;
    const preferred = chooseReviewEntryStage();
    if (preferred !== insightQueueStage) {
      insightQueueStage = activateReviewStage(preferred);
      loadReviewQueue(preferred).catch((error) => showApiError(error));
      return;
    }
  }
  const reviewState = workbenchSession.state.review;
  const visibleInsights = reviewState.itemsByStage.get(insightQueueStage) || [];
  const loaded = reviewState.itemsByStage.has(insightQueueStage);
  const loading = reviewState.loadingStages.has(insightQueueStage);
  const stale = reviewState.status === "stale";
  const error = reviewState.errorByStage.get(insightQueueStage) || "";
  const stageCounts = currentReviewStageCounts();
  renderReviewCounts(stageCounts);
  $$('[data-insight-stage]').forEach((button) => {
    const stage = button.dataset.insightStage;
    const active = stage === insightQueueStage;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", String(active));
  });
  const note = $("#insight-stage-note");
  if (note) {
    note.textContent = insightQueueStage === "pattern"
      ? "只判断跨事件重复出现的结构；确认后仍受证据数量、反向证据和稳定性门槛约束。"
      : insightQueueStage === "resource"
        ? "这里核对值得留下的支持线索；收录后可在「关于我的理解 → 资源」找到。"
        : "只确认原文没有直接说出、但可能帮助理解这次经历的部分。";
  }
  container.replaceChildren();
  empty.hidden = loading || Boolean(error) || !loaded || visibleInsights.length > 0;
  if (loading && !loaded) {
    container.append(insightQueueStage === "resource"
      ? resourceReviewWorkbench.createResourceReviewSkeleton(document)
      : createInsightQueueStatus("正在读取审核队列…"));
    return;
  }
  if (error && !loaded) {
    container.append(createInsightQueueStatus(error, true));
    return;
  }
  if ((loading || stale) && loaded) {
    container.append(createInsightQueueStatus(
      stale ? "审核队列已有更新，正在从第一页重新读取…" : "正在刷新审核队列…",
    ));
  }
  if (loaded && !visibleInsights.length) {
    const title = $("strong", empty);
    const description = $("span", empty);
    if (title) title.textContent = insightQueueStage === "pattern"
      ? "暂时没有反复规律需要判断"
      : insightQueueStage === "resource"
        ? "暂时没有资源候选需要判断"
        : "本次事件暂无待确认理解";
    if (description) {
      description.textContent = insightQueueStage === "pattern"
        ? "生成洞察关联后，有足够证据的跨事件候选会来到这里。"
        : insightQueueStage === "resource"
          ? "首次明确有帮助，或在不同经历中多次使用的线索，会来到这里。单次求助且效果未知的线索先积累。"
          : "明确事实已经直接整理到时间线；只有新增推断才会来到这里。";
    }
  }
  if (visibleInsights.length) {
    const stageTotal = Number(stageCounts[insightQueueStage] || visibleInsights.length);
    if (insightQueueStage === "resource") {
      container.append(createResourceReviewWorkspace(visibleInsights, stageTotal));
    } else {
      container.append(createInsightQueueSummary(visibleInsights, insightQueueStage, stageTotal));
      visibleInsights.forEach((insight) => container.append(createInsightCard(insight)));
    }
  }
  if (error && loaded) container.append(createInsightQueueStatus(error, true));
  appendReviewQueueContinuation(container, insightQueueStage);
}

function appendReviewQueueContinuation(container, stage) {
  const controller = reviewQueueControllers.get(stage);
  controller?.disconnect();
  const reviewState = workbenchSession.state.review;
  const cursor = reviewState.cursorByStage.get(stage);
  if (!cursor || !controller) return;
  const footer = document.createElement("div");
  footer.className = "paged-list-status insight-page-status";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "secondary-button insight-load-more";
  button.disabled = reviewState.loadingStages.has(stage);
  button.textContent = button.disabled ? "正在读取…" : "继续加载";
  const sentinel = document.createElement("span");
  sentinel.className = "paged-list-sentinel";
  sentinel.setAttribute("aria-hidden", "true");
  footer.append(button, sentinel);
  container.append(footer);
  bindPagedListEntry({
    controller,
    button,
    sentinel,
    active: $("#view-insights")?.classList.contains("active") && stage === insightQueueStage,
  });
}

function createResourceReviewWorkspace(insights, total = insights.length) {
  return resourceReviewWorkbench.createResourceReviewUI({
    document,
    items: insights,
    total,
    destination: insightStageDestination("resource", insights),
    state: resourceReviewUiState,
    selectedId: selectedResourceCandidateId,
    typeLabel: resourceTypeLabel,
    getQuestion: (insight) => insightDecisionTarget(
      insight,
      insight.metadata?.name || insight.content || "这个资源",
    ),
    getExplanation: (insight) => insight.metadata?.why_it_might_fit
      || insight.metadata?.display_summary
      || insight.metadata?.proposal
      || "它在你的经历里被明确提到，因此来到这里等待核对。",
    getEvents: insightEvidenceEvents,
    getEventDate: eventDateLabel,
    onOpenEvent: openGraphEvent,
    onSelect: (id) => {
      selectedResourceCandidateId = id;
    },
    mountControls: (card, insight) => {
      wireInsightReviewCard(card, insight);
    },
  });
}

function createInsightQueueStatus(message, retry = false) {
  const status = document.createElement("div");
  status.className = "insight-queue-status";
  const text = document.createElement("p");
  text.textContent = message;
  status.append(text);
  if (retry) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "secondary-button";
    button.textContent = "重新读取";
    button.addEventListener("click", () => loadReviewQueue(insightQueueStage));
    status.append(button);
  }
  return status;
}

function createInsightQueueSummary(insights, stage, total) {
  const patternCount = insights.filter(isPatternInsight).length;
  const summary = document.createElement("div");
  summary.className = "insight-queue-summary";
  const stageLabel = stage === "pattern" ? "反复规律候选" : stage === "resource" ? "资源候选" : "本次事件理解";
  const text = document.createElement("p");
  text.innerHTML = [
    `<strong>${total}</strong> 条${stageLabel}`,
    total > insights.length ? `已读取 <strong>${insights.length}</strong> 条` : "已读取全部",
  ].filter(Boolean).join(" · ");
  const copy = document.createElement("div");
  copy.className = "insight-queue-copy";
  const destination = document.createElement("p");
  destination.className = "insight-stage-destination";
  destination.textContent = insightStageDestination(stage, insights);
  copy.append(text, destination);
  const actions = document.createElement("div");
  actions.className = "insight-queue-actions";
  if (stage === "pattern" && patternCount) {
    const clearPatterns = document.createElement("button");
    clearPatterns.type = "button";
    clearPatterns.className = "secondary-button";
    clearPatterns.textContent = "清空模式候选";
    clearPatterns.addEventListener("click", discardPatternInsightCandidates);
    actions.append(clearPatterns);
  }
  summary.append(copy, actions);
  return summary;
}

function insightStageDestination(stage, insights) {
  if (stage === "resource") {
    return "收录到「关于我的理解 → 资源」。收录不代表每次使用都有效。";
  }
  if (stage === "pattern") {
    const profileNote = insights.some((insight) => insight.payload_kind === "user_profile_field")
      ? "画像候选确认后进入“关于我的理解”。"
      : "";
    return `保存去向示例：确认关联会更新成长图谱；达到稳定性门槛的模式才进入长期理解。${profileNote}`;
  }
  return "保存去向示例：确认事件理解后，会补充到对应事件记忆，不会自动形成长期画像。";
}

function isPatternInsight(insight) {
  return ["pattern", "edge"].includes(insight.payload_kind);
}

function isEventResourceCandidate(insight) {
  return workbenchReview.isEventResourceCandidate(insight);
}

function insightSourceEventIds(insight) {
  return workbenchReview.insightSourceEventIds(insight);
}

function insightDecisionStage(insight) {
  return workbenchReview.insightDecisionStage(insight);
}

function isEventInsightCandidate(insight) {
  return workbenchReview.isEventInsightCandidate(insight);
}

function insightStageLabel(insight) {
  return {
    pattern: "反复规律",
    resource: "资源候选",
    event: "本次事件",
  }[insightDecisionStage(insight)] || "本次事件";
}

function insightConfirmationToast(insight, decision) {
  if (decision === "no") return "这条理解已跳过";
  if (isEventResourceCandidate(insight)) return "已确认资源候选，等待关联或新建资源对象";
  if (insight.payload_kind === "user_profile_field") return "已保存到“关于我的理解”";
  if (insightDecisionStage(insight) === "pattern") {
    return insight.metadata?.eligible_for_pattern_memory
      ? "已确认这条反复出现的模式，并更新长期理解"
      : "已确认这些经历有关联，尚未创建长期模式记忆";
  }
  if (isEventInsightCandidate(insight)) return "已补充到对应事件";
  return "这条理解已保存";
}

function insightActionConfig(insight) {
  return workbenchReview.insightActionConfig(insight);
}

function profileCandidateEventIds(insight) {
  return [...new Set([
    ...(insight?.source_event_ids || []),
    ...(insight?.metadata?.evidence_event_ids || []),
    ...(insight?.metadata?.counter_evidence_event_ids || []),
    ...(insight?.metadata?.objective_stressor_event_ids || []),
    ...(insight?.metadata?.adaptive_event_ids || []),
  ].map((value) => String(value || "").trim()).filter(Boolean))];
}

function profileCandidatePersonId(insight) {
  const metadata = insight?.metadata || {};
  const isPersonCandidate = metadata.profile_candidate_origin === "person_insight"
    || metadata.field === "person_specific_effect";
  if (!isPersonCandidate) return "";
  const personEffect = Array.isArray(metadata.person_effects)
    ? metadata.person_effects.find((effect) => effect?.person_id)
    : null;
  return String(metadata.person_id || personEffect?.person_id || "").trim();
}

async function regenerateProfileCandidate(insight, container) {
  if (guardOutboundAction()) return false;
  const eventIds = profileCandidateEventIds(insight);
  if (!eventIds.length) {
    showToast("这条历史候选缺少可重新整理的来源经历");
    return false;
  }
  setInsightReviewBusy(container, true);
  try {
    const personId = profileCandidatePersonId(insight);
    const endpoint = personId
      ? `/api/people/${encodeURIComponent(personId)}/insight-draft`
      : "/api/profile/draft";
    const requestBody = personId
      ? {
          user_id: USER_ID,
          store_id: workbenchSession.storeId,
        }
      : {
          user_id: USER_ID,
          store_id: workbenchSession.storeId,
          event_ids: eventIds,
          sections: insight?.metadata?.section ? [insight.metadata.section] : undefined,
        };
    const result = await api(endpoint, {
      method: "POST",
      body: JSON.stringify(requestBody),
    });
    showToast(personId && result.candidate
      ? "已按当前关系经历重新生成候选，请继续核对"
      : result.created_count
      ? `已按当前经历重新生成 ${result.created_count} 条候选，请继续核对`
      : (result.message || "当前经历没有形成新的候选"));
    workbenchSession.markUnderstandingQueriesDirty(["profile"]);
    await loadDashboard();
    await loadReviewQueue("pattern");
    return true;
  } catch (error) {
    showApiError(error, "重新生成画像候选失败");
    return false;
  } finally {
    if (container?.isConnected) setInsightReviewBusy(container, false);
  }
}

function resourceReviewUiOptions() {
  return {
    reviewModule: workbenchReview,
    typeLabel: resourceTypeLabel,
    getSourceEventIds: insightSourceEventIds,
    getEvents: () => dashboard?.events || [],
  };
}

function appendResourceReviewControls(container, insight) {
  return resourceReviewWorkbench.appendResourceReviewControls(
    document,
    container,
    insight,
    resourceReviewUiOptions(),
  );
}

function resourceReviewPayload(container, insight, action) {
  return resourceReviewWorkbench.resourceReviewPayload(container, insight, action, workbenchReview);
}

function insightReviewOutcomeMessage(result) {
  const outcome = result?.outcome;
  if (outcome === "applied" && result?.promoted?.resource) {
    return result.promoted.effect
      ? "已保存资源对象、使用关系和本次情境效果。"
      : "已保存资源对象和使用关系。";
  }
  if (outcome === "needs_input") {
    const missing = result?.insight?.metadata?.missing_fields || [];
    const labels = {
      name: "资源名称",
      resource_type: "资源类型",
      source_event_id: "来源事件",
      source_event_id_active: "有效来源事件",
      evidence_text: "原文证据",
      effect_decision: "效果判断",
      effect_context: "效果情境",
    };
    const text = missing.map((field) => labels[field] || field).filter(Boolean);
    return text.length
      ? `还缺少：${text.join("、")}。已保留当前填写内容。`
      : "还需要补充信息，已保留当前填写内容。";
  }
  if (outcome === "replayed") return "这条候选已经处理过，本次没有重复写入。";
  return "";
}

function shouldRefreshAfterInsightReview(result) {
  if (result?.outcome === "needs_input") return false;
  return !(result?.outcome === "replayed" && result?.insight?.status === "editing");
}

function setInsightReviewBusy(container, busy) {
  resourceReviewWorkbench.setReviewBusy(container, busy);
}

function findPendingInsight(insightId) {
  const dashboardInsight = (dashboard?.pending_insights || []).find(
    (item) => item.id === insightId,
  );
  if (dashboardInsight) return dashboardInsight;
  for (const items of workbenchSession.state.review.itemsByStage.values()) {
    const queued = items.find((item) => item.id === insightId);
    if (queued) return queued;
  }
  return (graphData.nodes || []).map((item) => item.payload).find((item) => item?.id === insightId)
    || null;
}

function insightReviewCommandKey(insight, action, rawOptions) {
  const options = rawOptions || {};
  const payloadKey = JSON.stringify({
    editedClaim: options.editedClaim || "",
    explicitPattern: Boolean(options.explicitPattern),
    resourcePayload: options.resourcePayload || {},
  });
  return `${action}:${insight.id}:${insight.updated_at || "unknown"}:${payloadKey}`;
}

function insightReviewCommandId(insight, action, rawOptions) {
  const options = rawOptions || {};
  const reviewState = workbenchSession.state.review;
  const commands = action === "defer"
    ? reviewState.deferCommandIds
    : reviewState.reviewCommandIds;
  const key = insightReviewCommandKey(insight, action, options);
  const commandId = commands.get(key) || newClientCommandId(`insight-${action}`);
  commands.set(key, commandId);
  return { commands, key, commandId };
}

async function requestInsightReview(insight, action, container, rawOptions) {
  const options = rawOptions || {};
  const resourcePayload = ["confirm", "correct"].includes(action) && container
    ? resourceReviewPayload(container, insight, action)
    : {};
  const command = insightReviewCommandId(insight, action, {
    ...options,
    resourcePayload,
  });
  const portEvidence = workbenchSession.state.review.portEvidenceByInsight.get(insight.id);
  if (
    requiresPortEvidenceSnapshot(insight)
    && ["confirm", "correct"].includes(action)
    && !portEvidence?.token
  ) {
    throw new Error("证据清单尚未就绪，请等待加载后再确认");
  }
  if (isEventResourceCandidate(insight)) {
    const result = await resourceReviewWorkbench.requestResourceReview({
      api,
      reviewModule: workbenchReview,
      userId: USER_ID,
      storeId: workbenchSession.storeId,
      insight,
      action,
      container,
      editedClaim: options.editedClaim || "",
      explicitPattern: Boolean(options.explicitPattern),
      idempotencyKey: command.commandId,
      portEvidenceToken: portEvidence?.token || "",
    });
    command.commands.delete(command.key);
    return result;
  }
  const payload = workbenchReview.buildInsightReviewPayload({
    userId: USER_ID,
    storeId: workbenchSession.storeId,
    insight,
    action,
    editedClaim: options.editedClaim || "",
    explicitPattern: Boolean(options.explicitPattern),
    resourcePayload,
    idempotencyKey: command.commandId,
    portEvidenceToken: portEvidence?.token || "",
  });
  const result = await api(`/api/insights/${encodeURIComponent(insight.id)}/review`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  command.commands.delete(command.key);
  return result;
}

function requiresPortEvidenceSnapshot(insight) {
  return ["pattern", "edge"].includes(insight?.payload_kind)
    && Boolean(insight?.metadata?.eligible_for_pattern_memory);
}

function setPortEvidenceActions(container, ready) {
  if (!container) return;
  [
    '[data-review-action="confirm"]',
    '[data-review-action="edit"]',
    ".submit-decision",
    ".graph-review-browse .yes",
    ".graph-review-browse .edit",
    ".graph-feedback-box .primary-button",
  ].forEach((selector) => {
    container.querySelectorAll(selector).forEach((control) => {
      control.disabled = !ready;
    });
  });
}

function renderPortEvidenceSnapshot(panel, snapshot, error = null) {
  panel.replaceChildren();
  const heading = document.createElement("strong");
  heading.textContent = "本次确认包含的证据经历";
  const note = document.createElement("p");
  if (error) {
    note.textContent = `证据清单读取失败：${error.message || "本地请求失败"}。为避免错误继承确认，当前不能确认这条长期模式。`;
    panel.append(heading, note);
    return;
  }
  note.textContent = "只有下面明确展示的经历会获得这次关联确认；以后新增的关联不会自动继承。";
  const list = document.createElement("div");
  list.className = "port-pattern-evidence-list";
  (snapshot?.events || []).forEach((event) => {
    const row = document.createElement("article");
    const title = document.createElement("b");
    title.textContent = event.title || "未命名经历";
    const summary = document.createElement("p");
    summary.textContent = event.summary || "没有可显示的摘要";
    row.append(title, summary);
    list.append(row);
  });
  panel.append(heading, note, list);
}

function ensurePortEvidenceSnapshot(container, insight, beforeNode = null) {
  if (!requiresPortEvidenceSnapshot(insight) || !container) return;
  let panel = container.querySelector(`[data-port-evidence-for="${CSS.escape(insight.id)}"]`);
  if (!panel) {
    panel = document.createElement("section");
    panel.className = "port-pattern-evidence";
    panel.dataset.portEvidenceFor = insight.id;
    const loading = document.createElement("p");
    loading.textContent = "正在读取本次确认的证据清单…";
    panel.append(loading);
    container.insertBefore(panel, beforeNode);
  }
  const reviewState = workbenchSession.state.review;
  const saved = reviewState.portEvidenceByInsight.get(insight.id);
  if (saved?.token) {
    renderPortEvidenceSnapshot(panel, saved);
    setPortEvidenceActions(container, true);
    return;
  }
  setPortEvidenceActions(container, false);
  const generation = Number(reviewState.portEvidenceRequestGeneration.get(insight.id) || 0) + 1;
  reviewState.portEvidenceRequestGeneration.set(insight.id, generation);
  memoryPortWorkbench.reviewSnapshot(insight.id).then((snapshot) => {
    if (reviewState.portEvidenceRequestGeneration.get(insight.id) !== generation) return;
    reviewState.portEvidenceByInsight.set(insight.id, snapshot);
    renderPortEvidenceSnapshot(panel, snapshot);
    setPortEvidenceActions(container, true);
  }).catch((error) => {
    if (error?.stale || reviewState.portEvidenceRequestGeneration.get(insight.id) !== generation) return;
    renderPortEvidenceSnapshot(panel, null, error);
    setPortEvidenceActions(container, false);
  });
}

function createInsightCard(insight) {
  const card = document.createElement("article");
  const candidateState = workbenchReview.profileCandidateReviewState(insight);
  card.className = "insight-card";
  card.classList.toggle("profile-candidate-source-changed", candidateState.sourceChanged);
  card.dataset.insightId = insight.id;
  card.dataset.insightStage = insightDecisionStage(insight);
  card.innerHTML = `
    <div class="insight-meta"><span class="ui-badge" data-variant="warning">${insightStageLabel(insight)}</span></div>
    <div class="insight-content"></div>
    <div class="decision-control" data-review-mode="browse">
      <button class="decision-button yes" type="button" data-review-action="confirm"></button>
      <button class="decision-button edit" type="button" data-review-action="edit">修正</button>
      <button class="decision-button no" type="button" data-review-action="reject">不贴近</button>
      <button class="decision-button later" type="button" data-review-action="defer">稍后处理</button>
      <label class="explicit-pattern-confirm"><input type="checkbox"> 我明确确认这确实是我反复出现的模式</label>
    </div>
    <div class="feedback-box" role="dialog" aria-label="修正这条洞察">
      <label>把它改成更贴近你的表述</label>
      <textarea maxlength="4000"></textarea>
      <div class="feedback-actions">
        <button class="submit-decision" type="button">保存修正并确认</button>
        <button class="secondary-button cancel-insight-edit" type="button">取消</button>
      </div>
    </div>`;
  renderInsightContent($(".insight-content", card), insight);
  wireInsightReviewCard(card, insight, candidateState);
  return card;
}

function wireInsightReviewCard(card, insight, candidateState = workbenchReview.profileCandidateReviewState(insight)) {
  if (candidateState.sourceChanged) {
    const status = document.createElement("span");
    status.className = "ui-badge profile-candidate-status";
    status.dataset.variant = "warning";
    status.textContent = candidateState.statusLabel;
    $(".insight-meta", card).append(status);

    const notice = document.createElement("section");
    notice.className = "profile-candidate-change-notice";
    notice.setAttribute("role", "alert");
    const copy = document.createElement("div");
    const title = document.createElement("strong");
    title.textContent = "这条候选暂时不能确认";
    const message = document.createElement("p");
    message.textContent = candidateState.message;
    copy.append(title, message);
    notice.append(copy, createProfileCandidateRegenerateButton(insight, card));
    card.insertBefore(notice, $(".decision-control", card));
  }
  const actionConfig = insightActionConfig(insight);
  const isResourceReview = isEventResourceCandidate(insight);
  $('[data-review-action="confirm"]', card).textContent = isResourceReview
    ? "收录资源"
    : actionConfig.primary;
  if (isResourceReview) {
    $('[data-review-action="reject"]', card).textContent = "暂不收录";
  }
  const explicitControl = $(".explicit-pattern-confirm", card);
  if (explicitControl) explicitControl.hidden = !actionConfig.explicit;
  appendResourceReviewControls(card, insight);
  ensurePortEvidenceSnapshot(card, insight, $('[data-review-mode="browse"]', card));
  const reviewState = workbenchSession.state.review;
  if (isResourceReview) resourceReviewWorkbench.bindResourceReviewDraft(card, insight, reviewState);
  const textarea = $(".feedback-box textarea", card);
  textarea.value = workbenchReview.insightCorrectionDraft(
    insight,
    reviewState.draftsByInsight.get(insight.id),
    reviewState.draftsByInsight.has(insight.id),
  );
  textarea.hidden = isResourceReview;
  const feedbackLabel = $(".feedback-box label", card);
  if (feedbackLabel) feedbackLabel.hidden = isResourceReview;
  $(".feedback-box", card).classList.toggle("resource-structured-editor", isResourceReview);
  if (isResourceReview) {
    $(".feedback-box", card).setAttribute("aria-label", "修正资源候选");
  }

  const syncMode = () => {
    const editing = reviewState.editingInsightIds.has(insight.id);
    $('[data-review-mode="browse"]', card).hidden = editing;
    $(".feedback-box", card).classList.toggle("visible", editing);
    if (isResourceReview) resourceReviewWorkbench.setResourceReviewEditing(card, editing);
  };
  const performReview = async (action, editedClaim = "") => {
    try {
      const confirmationResult = await requestInsightReview(insight, action, card, {
        editedClaim,
        explicitPattern: Boolean($(".explicit-pattern-confirm input", card)?.checked),
      });
      const createdPattern = Boolean(confirmationResult?.promoted?.pattern);
      const toast = action === "reject"
        ? insightConfirmationToast(insight, "no")
        : action === "defer"
          ? confirmationResult?.message || "已移到当前审核队列末尾"
          : createdPattern
            ? "已确认这是反复出现的模式，并更新长期理解"
            : insight.payload_kind !== "user_profile_field"
              && insightDecisionStage(insight) === "pattern"
              ? "已确认这些经历有关联，尚未创建长期模式记忆"
              : insightConfirmationToast(insight, "yes");
      const outcomeMessage = insightReviewOutcomeMessage(confirmationResult);
      showToast(outcomeMessage || toast);
      const completed = ["confirm", "correct", "reject"].includes(action)
        && confirmationResult?.outcome !== "needs_input"
        && !(confirmationResult?.outcome === "replayed" && confirmationResult?.insight?.status === "editing");
      if (completed) {
        reviewState.draftsByInsight.delete(insight.id);
        reviewState.editingInsightIds.delete(insight.id);
      }
      if (action === "defer") {
        await loadReviewQueue(insightDecisionStage(insight));
      } else if (confirmationResult?.outcome === "needs_input") {
        await refreshAfterInsightReview(insight);
      } else if (shouldRefreshAfterInsightReview(confirmationResult)) {
        await refreshAfterInsightReview(insight);
      }
    } catch (error) {
      if (workbenchReview.shouldRefreshProfileCandidate(error)) {
        insight.candidate_status = "source_changed";
        insight.changed_event_ids = error?.payload?.details?.changed_event_ids || [];
        showToast("来源经历刚刚发生变化，已保留旧候选；请重新生成后再判断");
        await loadReviewQueue("pattern");
      } else if (workbenchReview.shouldRefreshPortEvidence(error)) {
        reviewState.portEvidenceByInsight.delete(insight.id);
        const generation = Number(reviewState.portEvidenceRequestGeneration.get(insight.id) || 0) + 1;
        reviewState.portEvidenceRequestGeneration.set(insight.id, generation);
        ensurePortEvidenceSnapshot(card, insight, $('[data-review-mode="browse"]', card));
        showToast("证据经历已变化，已重新读取；请核对清单后再次确认");
      } else {
        showApiError(error);
      }
    }
  };

  const resourceWorkflow = isResourceReview
    ? resourceReviewWorkbench.createResourceReviewEntry({
      container: card,
      insight,
      reviewState,
      api,
      reviewModule: workbenchReview,
      prepareRequest: (action, context) => {
        const resourcePayload = ["confirm", "correct"].includes(action)
          ? resourceReviewPayload(card, insight, action)
          : {};
        const command = insightReviewCommandId(insight, action, {
          editedClaim: context.editedClaim || "",
          resourcePayload,
        });
        return {
          userId: USER_ID,
          storeId: workbenchSession.storeId,
          idempotencyKey: command.commandId,
          explicitPattern: Boolean($(".explicit-pattern-confirm input", card)?.checked),
          onSuccess: () => command.commands.delete(command.key),
        };
      },
      resultMessage: (result, action) => insightReviewOutcomeMessage(result) || (
        action === "reject"
          ? insightConfirmationToast(insight, "no")
          : action === "defer"
            ? result?.message || "已移到当前审核队列末尾"
            : insightConfirmationToast(insight, "yes")
      ),
      showToast,
      showError: (error) => showApiError(error),
      refresh: ({ action }) => action === "defer"
        ? loadReviewQueue(insightDecisionStage(insight))
        : refreshResourceReviewAfterAction(insight),
      refreshStale: () => loadReviewQueue("resource"),
    })
    : null;
  const submitReview = (action, editedClaim = "") => {
    if (resourceWorkflow) return resourceWorkflow.submit(action, { editedClaim });
    if (card.dataset.reviewBusy === "true") return Promise.resolve(null);
    setInsightReviewBusy(card, true);
    return performReview(action, editedClaim).finally(() => setInsightReviewBusy(card, false));
  };

  const enterEdit = () => {
    reviewState.editingInsightIds.add(insight.id);
    syncMode();
    if (isResourceReview) {
      $('[data-resource-field="name"]', card)?.focus();
    } else {
      textarea.placeholder = "例如：这条更像是在某些关系里我会先退让，但不是所有情境。";
      textarea.focus();
    }
  };
  textarea.addEventListener("input", () => {
    reviewState.draftsByInsight.set(insight.id, textarea.value);
  });
  const submitCorrection = () => {
    const feedbackText = textarea.value.trim();
    if (!feedbackText && !isResourceReview) {
      showToast("请先写下修正后的表述");
      return;
    }
    submitReview("correct", feedbackText);
  };
  const cancelEdit = () => {
    reviewState.editingInsightIds.delete(insight.id);
    reviewState.draftsByInsight.delete(insight.id);
    reviewState.resourceDraftsByInsight.delete(insight.id);
    textarea.value = workbenchReview.insightCorrectionDraft(insight);
    if (isResourceReview) resourceReviewWorkbench.resetResourceReviewControls(card);
    syncMode();
    $('[data-review-action="edit"]', card).focus();
  };
  if (resourceWorkflow) {
    resourceWorkflow.bind({
      editedClaim: () => textarea.value.trim(),
      edit: enterEdit,
      cancel: cancelEdit,
    });
  } else {
    $('[data-review-action="confirm"]', card).addEventListener("click", () => submitReview("confirm"));
    $('[data-review-action="edit"]', card).addEventListener("click", enterEdit);
    $('[data-review-action="reject"]', card).addEventListener("click", () => submitReview("reject"));
    $('[data-review-action="defer"]', card).addEventListener("click", () => submitReview("defer"));
    $(".submit-decision", card).addEventListener("click", submitCorrection);
    $(".cancel-insight-edit", card).addEventListener("click", cancelEdit);
  }

  if (
    isResourceReview
    && insight.status === "editing"
    && insight.metadata?.effect_review_requested === true
  ) {
    reviewState.editingInsightIds.add(insight.id);
  }

  syncMode();
  setProfileCandidateDecisionAvailability(candidateState, [
    $('[data-review-action="confirm"]', card),
    $('[data-review-action="edit"]', card),
    $(".submit-decision", card),
  ]);
}

function createRelatedInsightButton(insight) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "node-related-pattern";
  const title = insightDecisionTarget(insight, insight.content || "候选理解");
  const context = insightSystemObservation(insight, "");
  button.innerHTML = `
    <span>${escapeHtml(truncate(title, 86))}</span>
    <small>${escapeHtml(reviewStateLabel(insight))} · ${escapeHtml(memoryLayerLabel(insight))} · ${escapeHtml(insight.payload_kind || "候选理解")}</small>
    <em>${escapeHtml(truncate(context || "点击查看这条理解的证据。", 140))}</em>`;
  button.addEventListener("click", () => renderInsightDetail(insight));
  return button;
}

function renderInsightDetail(insight) {
  const detail = $("#node-detail");
  if (!detail || !insight) return;
  detail.replaceChildren();
  const eyebrow = document.createElement("p");
  eyebrow.className = "eyebrow";
  eyebrow.textContent = insight.status === "promoted" ? "已确认理解" : "待确认理解";
  const title = document.createElement("h2");
  title.textContent = insightDecisionTarget(insight, insight.content || "");
  const context = document.createElement("p");
  context.textContent = insightSystemObservation(insight, "")
    || "系统把相关事件放在一起，等待你判断这是否贴近。";
  detail.append(eyebrow, title, context);
  appendPatternReconsiderationNotice(detail, insight);
  appendResourceCandidateEvidence(detail, insight);

  const events = insightEvidenceEvents(insight);
  if (events.length) {
    const section = document.createElement("div");
    section.className = "node-field-group";
    const heading = document.createElement("strong");
    heading.textContent = "涉及事件";
    section.append(heading);
    events.forEach((item) => section.append(createInsightEventCard(item)));
    detail.append(section);
  }
  renderFieldGroup(detail, "中文线索", [
    ["系统注意到", insightSystemObservation(insight, "")],
    ["需要你判断", insightDecisionTarget(insight, insight.content)],
  ]);
  renderCollapsibleFieldGroup(detail, "技术信息 / 系统字段", [
    ["insight_id", insight.id],
    ["payload_kind", insight.payload_kind],
    ["审核状态", reviewStateLabel(insight)],
    ["记忆层级", memoryLayerLabel(insight)],
    ["历史异常", (insight.review_anomaly || []).join("、")],
    ["pattern_key", insight.metadata?.pattern_key],
    ["source_event_ids", (insight.source_event_ids || []).join("、")],
    ["metadata", insight.metadata ? JSON.stringify(insight.metadata, null, 2) : ""],
  ]);
  if (insight.status === "pending" || insight.status === "editing" || !insight.status) {
    appendInsightDecisionActions(detail, insight.id);
  }
}

function renderInsightContent(container, insight) {
  const content = insight.content || "";
  const isEventInsight = isEventInsightCandidate(insight);
  container.replaceChildren();
  appendPatternReconsiderationNotice(container, insight);

  const observation = document.createElement("div");
  observation.className = "insight-observation";
  const observationLabel = document.createElement("span");
  observationLabel.textContent = "系统注意到";
  const observationText = document.createElement("p");
  observationText.textContent = insightSystemObservation(insight, "");
  observation.append(observationLabel, observationText);

  const target = document.createElement("div");
  target.className = "insight-target";
  const targetLabel = document.createElement("span");
  targetLabel.textContent = "需要你判断";
  const targetText = document.createElement("p");
  targetText.textContent = insightDecisionTarget(insight, content);
  target.append(targetLabel, targetText);
  if (isEventInsight) container.append(observation);
  container.append(target);

  const proposal = insight.metadata?.proposal
    || insight.metadata?.display_title
    || localizeSystemText(content);
  const contextText = insightSystemObservation(insight, "");
  const hasExplicitScope = insight.metadata?.scope_type === "conditional"
    || insight.metadata?.scope_type === "general";
  const scopeReason = insight.payload_kind === "user_profile_field"
    ? (hasExplicitScope
      ? (insight.metadata.scope_type === "conditional"
        ? "这条候选目前只适用于特定人物或场景。"
        : "这条候选目前可能跨场景出现。")
      : "这条旧版候选尚未经过范围与反向证据检查。")
    : "";
  const reasonParts = [
    proposal && proposal !== targetText.textContent ? proposal : "",
    contextText && contextText !== proposal && contextText !== targetText.textContent ? contextText : "",
    scopeReason,
  ].filter(Boolean);
  if (reasonParts.length && !isEventInsight && !isEventResourceCandidate(insight)) {
    const reason = document.createElement("div");
    reason.className = "insight-reason";
    const heading = document.createElement("span");
    heading.textContent = "候选解释与依据";
    reason.append(heading);
    reasonParts.forEach((part, index) => {
      const line = document.createElement("p");
      line.className = index === 0 && proposal === part
        ? "insight-reason-proposal"
        : "insight-reason-evidence";
      line.textContent = part;
      reason.append(line);
    });
    container.append(reason);
  }
  appendResourceCandidateEvidence(container, insight);

  const events = insightEvidenceEvents(insight);
  if (events.length) {
    const eventGroup = document.createElement("div");
    eventGroup.className = "insight-events";
    const label = document.createElement("span");
    label.textContent = "对应事件";
    const list = document.createElement("div");
    list.className = "insight-event-cards";
    events.forEach((item) => list.append(createInsightEventDisclosure(item)));
    eventGroup.append(label, list);
    container.append(eventGroup);
  }
  appendInsightEvidenceGroup(
    container,
    "反向证据",
    insight.metadata?.counter_evidence_event_ids,
    "counter",
  );
  appendInsightEvidenceGroup(
    container,
    "可能主要是客观压力",
    insight.metadata?.objective_stressor_event_ids,
    "objective",
  );
  appendInsightEvidenceGroup(
    container,
    "可能体现适应性反应",
    insight.metadata?.adaptive_event_ids,
    "adaptive",
  );
  if (["pattern", "edge"].includes(insight.payload_kind)) {
    const gate = document.createElement("div");
    gate.className = "insight-gate-summary";
    const positive = Number(insight.metadata?.positive_evidence_count || 0);
    const counter = Number(insight.metadata?.counterevidence_count || 0);
    gate.textContent = insight.metadata?.eligible_for_pattern_memory
      ? "当前证据已达到长期模式候选门槛，确认后才会写入长期模式记忆。"
      : "当前只达到事件关联候选门槛，确认不会创建长期模式记忆。"
        + " 支持证据 " + positive + " 条，反向证据 " + counter + " 条。";
    container.append(gate);
  }

  const techRows = [
    ["payload_kind", insight.payload_kind],
    ["pattern_key", insight.metadata?.pattern_key],
    ["source_event_ids", (insight.source_event_ids || []).join("、")],
    ["支持/反向权重", insight.payload_kind === "user_profile_field" && insight.metadata?.support_weight
      ? `${Number(insight.metadata.support_weight).toFixed(2)} / ${Number(insight.metadata.counter_weight || 0).toFixed(2)}`
      : ""],
  ];
  if (techRows.some(([, value]) => value)) renderCollapsibleFieldGroup(container, "技术信息 / 系统字段", techRows);
}

function appendResourceCandidateEvidence(container, insight) {
  if (!container || !isEventResourceCandidate(insight)) return;
  const metadata = insight.metadata || {};
  const section = document.createElement("section");
  section.className = "resource-candidate-evidence";
  const heading = document.createElement("strong");
  heading.textContent = "资源候选原文证据";
  section.append(heading);
  if (metadata.resource_evidence?.length) {
    heading.textContent = "你曾这样用到它";
    if (metadata.reconsideration_reason) {
      const reason = document.createElement("p");
      reason.textContent = `再次提示：${metadata.reconsideration_reason}`;
      section.append(reason);
    }
    metadata.resource_evidence.forEach((evidence, index) => {
      const quote = document.createElement("blockquote");
      quote.textContent = `经历 ${index + 1}：${evidence.evidence_text}`;
      section.append(quote);
    });
    container.append(section);
    return;
  }
  const rows = [
    ["资源名称", metadata.name],
    ["资源类型", resourceTypeLabel(metadata.resource_type)],
    ["原文证据", metadata.evidence_text],
    ["原文明确效果", resourceEffectLabel(metadata.effect_decision)],
    ["适用情境", metadata.effect_context || metadata.usage_condition_details],
    ["观察到的作用", metadata.observed_effect],
  ];
  rows.forEach(([label, value]) => {
    if (value === null || value === undefined || value === "") return;
    const row = document.createElement("div");
    row.className = "resource-candidate-evidence-row";
    const key = document.createElement("span");
    key.textContent = label;
    const text = document.createElement("p");
    text.textContent = String(value);
    row.append(key, text);
    section.append(row);
  });
  container.append(section);
}

function resourceTypeLabel(value) {
  return {
    person: "人物",
    activity: "活动",
    place: "地点",
    phrase: "话语",
    object: "物品",
    routine: "做法 / 习惯",
    body_action: "身体行动",
    value: "价值 / 原则",
    memory: "记忆",
    music: "音乐",
    sound: "声音",
    video: "视频",
  }[value] || value || "未标注";
}

function resourceEffectLabel(value) {
  return {
    effective: "原文表示有效",
    ineffective: "原文表示无效或有副作用",
  }[value] || "未在原文中判断";
}

function patternReconsiderationReasonLabel(reason) {
  return {
    event_revision: "支持事件中影响召回的事实或体验字段发生了修订",
    analysis_version_changed: "模式分析规则版本发生了变化",
    new_evidence_event: "出现了新的活动事件，并与旧 cluster 中至少两条事件分别通过硬门槛证据",
  }[reason] || "支持证据发生了变化，需要重新判断";
}

function appendPatternReconsiderationNotice(container, item) {
  const review = item?.metadata && typeof item.metadata === "object" ? item.metadata : item;
  if (!container || !review?.previously_rejected) return;
  const notice = document.createElement("section");
  notice.className = "pattern-reconsideration-notice";
  const title = document.createElement("strong");
  title.textContent = "此前拒绝过的模式候选，现因证据变化重新提议";
  const reason = document.createElement("p");
  reason.textContent = patternReconsiderationReasonLabel(review.reconsideration_reason);
  const eventIds = [...new Set((review.reconsideration_event_ids || []).filter(Boolean))];
  if (eventIds.length) {
    const events = document.createElement("small");
    const eventMap = new Map((dashboard?.events || []).map((event) => [event.id, event]));
    const labels = eventIds.map((id) => {
      const event = eventMap.get(id);
      return event?.title || event?.summary || id;
    });
    events.textContent = `本次变化涉及：${labels.join("、")}`;
    notice.append(title, reason, events);
  } else {
    notice.append(title, reason);
  }
  container.append(notice);
}

function insightEventLabels(insight) {
  const metadataLabels = insight.metadata?.evidence_event_labels;
  if (Array.isArray(metadataLabels) && metadataLabels.length) {
    return metadataLabels.map((item) => String(item)).filter(Boolean);
  }
  const eventIds = insight.source_event_ids || [];
  if (!eventIds.length) return [];
  const eventsById = new Map((dashboard?.events || []).map((event) => [event.id, event]));
  return eventIds.map((id) => {
    const event = eventsById.get(id);
    return event?.title || event?.summary || id;
  }).filter(Boolean);
}

function insightEvidenceEvents(insight) {
  const eventIds = insightSourceEventIds(insight);
  return insightEventsByIds(eventIds, insightEventLabels(insight));
}

function insightEventsByIds(eventIds, metadataLabels = []) {
  const eventsById = new Map((dashboard?.events || []).map((event) => [event.id, event]));
  return (eventIds || []).map((id, index) => {
    const event = eventsById.get(id);
    if (event) return { id, event, label: event.title || event.summary || metadataLabels[index] || id };
    return { id, event: null, label: metadataLabels[index] || id };
  }).filter((item) => item.id || item.label);
}

function appendInsightEvidenceGroup(container, labelText, eventIds, tone) {
  const items = insightEventsByIds([...new Set((eventIds || []).filter(Boolean))]);
  if (!items.length) return;
  const group = document.createElement("div");
  group.className = `insight-events insight-evidence-${tone}`;
  const label = document.createElement("span");
  label.textContent = labelText;
  const list = document.createElement("div");
  list.className = "insight-event-cards";
  items.forEach((item) => list.append(createInsightEventDisclosure(item)));
  group.append(label, list);
  container.append(group);
}

function createInsightEventDisclosure(item) {
  const event = item.event || {};
  const details = document.createElement("details");
  details.className = "insight-event-details";
  const summary = document.createElement("summary");
  summary.className = "insight-event-summary";
  const heading = document.createElement("span");
  const title = document.createElement("strong");
  title.textContent = item.label || "未命名事件";
  const date = document.createElement("small");
  date.textContent = event.id ? eventDateLabel(event) : "事件记录未载入";
  heading.append(title, date);
  summary.append(heading, createMaterialIcon(0xe5c5));
  const body = document.createElement("div");
  body.className = "insight-event-body";
  const synopsis = document.createElement("p");
  synopsis.textContent = event.summary || event.fact?.what || "暂无事件摘要，可打开详情核对。";
  const open = document.createElement("button");
  open.type = "button";
  open.className = "secondary-button";
  open.textContent = "查看事件详情";
  open.addEventListener("click", () => openGraphEvent(item.id));
  body.append(synopsis, open);
  details.append(summary, body);
  return details;
}

function createInsightEventCard(item) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "insight-event-card";
  const event = item.event || {};
  const title = item.label || "未命名事件";
  const meta = [
    event.id ? eventDateLabel(event) : "事件记录未载入",
    event.id ? graphSourceLabel(event.raw_ref || event.source || "手动输入", event) : "",
    (event.fact?.who || []).slice(0, 3).join("、"),
  ].filter(Boolean).join(" · ");
  const summary = event.summary || event.fact?.what || "点击后可在成长图谱里查看这个事件的完整字段。";
  button.innerHTML = `
    <strong>${escapeHtml(title)}</strong>
    <small>${escapeHtml(meta || item.id)}</small>
    <p>${escapeHtml(truncate(summary, 180))}</p>`;
  button.addEventListener("click", () => openGraphEvent(item.id));
  return button;
}

function insightSystemObservation(insight, fallback) {
  return localizeSystemText(
    workbenchReview.insightPresentation(insight, "", fallback).observation,
  );
}

function insightDecisionTarget(insight, fallback) {
  if (isEventResourceCandidate(insight)) {
    return `你遇到类似困难时，会愿意再借助「${insight.metadata?.name || "这个资源"}」吗？`;
  }
  return localizeSystemText(
    workbenchReview.insightPresentation(insight, fallback).decisionTarget,
  );
}

function localizeSystemText(value) {
  let text = String(value || "").trim();
  if (!text) return "";
  Object.entries({
    unrelenting_punitive_standards: psychKeyLabel("unrelenting_punitive_standards"),
    unrelenting_standards: psychKeyLabel("unrelenting_standards"),
    insufficient_self_control_self_discipline: psychKeyLabel("insufficient_self_control_self_discipline"),
    insufficient_self_control: psychKeyLabel("insufficient_self_control"),
    "insufficient_self-control": psychKeyLabel("insufficient_self-control"),
    inner_critic: psychKeyLabel("inner_critic"),
    vulnerable_child: psychKeyLabel("vulnerable_child"),
    demanding_critic: psychKeyLabel("demanding_critic"),
    punitive_critic: psychKeyLabel("punitive_critic"),
    overcompensator: psychKeyLabel("overcompensator"),
    overcompensation: psychKeyLabel("overcompensation"),
    defectiveness_shame: psychKeyLabel("defectiveness_shame"),
    "defectiveness/shame": psychKeyLabel("defectiveness/shame"),
    sadness: psychKeyLabel("sadness"),
    unknown: psychKeyLabel("unknown"),
    coping_style: "应对方式",
    schema_mode: "模式状态",
    schema: "图式线索",
  }).forEach(([key, label]) => {
    text = text.replaceAll(key, label);
  });
  return text;
}

function openGraphNode(nodeId) {
  if (!nodeId) return;
  const node = [
    ...graphNodesForView(),
    ...(graphData.source_archives || []),
  ].find((item) => item.id === nodeId);
  if (!node) {
    showToast("暂时找不到这个图谱节点");
    return;
  }
  graphFilter = "all";
  selectedGraphNodeId = nodeId;
  selectedGraphEdgeId = null;
  selectedPatternClusterId = null;
  selectedClusterEventId = null;
  selectedClusterPairId = null;
  updateGraphFilterTabs();
  showView("graph");
  renderGraph();
  selectGraphNode(node, null);
}

function openGraphEvent(eventId, options = {}) {
  if (!eventId) return;
  const node = graphData.nodes.find((item) => item.id === eventId);
  const event = (dashboard?.events || []).find((item) => item.id === eventId);
  if (!node && !event) {
    showToast("暂时找不到这个事件的图谱节点");
    return;
  }
  if (!options.preserveOrigin) {
    if (eventJourneyOrigin) eventJourneyStack.push(eventJourneyOrigin);
    eventJourneyOrigin = {
      view: document.querySelector(".view.active")?.id?.replace(/^view-/, "") || "graph",
      workspaceScrollTop: $(".workspace")?.scrollTop || 0,
      windowScrollY: window.scrollY,
      detailScrollTop: $("#node-detail")?.scrollTop || 0,
      focus: document.activeElement,
      openedEventId: eventId,
      archiveId: document.activeElement?.closest?.("[data-archive-card-id]")?.dataset.archiveCardId || null,
      graphFilter,
      personReviewTab,
      selectedIdentityCandidateId,
      selectedGraphNodeId,
    };
  }
  if (node) {
    openGraphNode(eventId);
    return;
  }
  graphFilter = "all";
  selectedGraphNodeId = eventId;
  selectedGraphEdgeId = null;
  selectedPatternClusterId = null;
  selectedClusterEventId = null;
  selectedClusterPairId = null;
  updateGraphFilterTabs();
  showView("graph");
  renderGraph();
  if (node) selectGraphNode(node, null);
  else renderEventNodeDetail($("#node-detail"), {
    id: event.id,
    type: "event",
    label: event.title || "未命名事件",
    detail: event.summary || "",
    status: event.status,
    created_at: event.created_at,
    time: event.occurred_at || event.created_at,
    payload: event,
  });
}

async function discardPatternInsightCandidates() {
  if (!window.confirm("确认清空所有待确认的模式候选？事件记忆不会删除，只会把这些自动候选标记为不贴近。")) {
    return;
  }
  try {
    const result = await api("/api/graph/insight-links/discard-pending", {
      method: "POST",
      body: JSON.stringify({ user_id: USER_ID }),
    });
    showToast(result.message || "模式候选已清空");
    await loadDashboard();
  } catch (error) {
    showToast(error.message);
  }
}

function peopleData() {
  return peopleDirectory || {
    // 切换到人物关系时，首屏数据请求可能尚未完成；此时先展示空壳，
    // 而不是抛错打断“整理人际关系”的调用链。
    people: dashboard?.people || [],
    events: dashboard?.events || [],
    edges: dashboard?.person_edges || [],
  };
}

function createPeopleQueryError(queryState, retry) {
  const notice = document.createElement("div");
  notice.className = "people-query-error";
  notice.setAttribute("role", "alert");
  const copy = document.createElement("p");
  copy.textContent = queryState?.error?.message || "读取失败，请重试。";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "secondary-button compact-action";
  button.textContent = "重试读取";
  button.addEventListener("click", async () => {
    button.disabled = true;
    button.textContent = "读取中…";
    try {
      await retry();
    } catch (error) {
      showApiError(error);
      renderGraph();
    } finally {
      if (button.isConnected) {
        button.disabled = false;
        button.textContent = "重试读取";
      }
    }
  });
  notice.append(copy, button);
  return notice;
}

async function loadPeopleWorkspace(includeIgnored = showIgnoredPeople, options = {}) {
  if (
    options.force !== true
    && peopleDirectory
    && showIgnoredPeople === includeIgnored
    && !workbenchSession.queryNeedsLoad("people")
  ) {
    if (options.render !== false) renderGraph();
    return peopleDirectory;
  }
  const queryToken = workbenchSession.beginQueryRequest("people");
  const suffix = includeIgnored ? "&include_ignored=true" : "";
  try {
    const next = await api(`/api/people?user_id=${encodeURIComponent(USER_ID)}${suffix}`);
    if (!workbenchSession.isCurrentQueryRequest(queryToken, "people")) return peopleDirectory;
    if (!workbenchSession.publishQuery("people", queryToken, next)) return peopleDirectory;
    peopleDirectory = next;
    showIgnoredPeople = includeIgnored;
    if (options.render !== false) renderGraph();
    return next;
  } catch (error) {
    if (!workbenchSession.isCurrentQueryRequest(queryToken, "people") || error?.stale) return peopleDirectory;
    workbenchSession.failQuery("people", queryToken, error);
    if (options.render !== false && graphFilter === "people" && personReviewTab === "people") renderGraph();
    throw error;
  }
}

function personReassignmentDrafts() {
  return workbenchSession.state.identity.reassignDrafts;
}

async function loadPersonManagement(personId, options = {}) {
  if (!personId) return null;
  const queryKey = `person-management:${personId}`;
  if (
    options.force !== true
    && personManagementData?.person?.id === personId
    && !workbenchSession.queryNeedsLoad(queryKey)
  ) {
    return personManagementData;
  }
  const requestToken = workbenchSession.beginIdentityManagementRequest(personId);
  const queryToken = workbenchSession.beginQueryRequest(queryKey);
  if (personManagementData?.person?.id === personId) personManagementData = null;
  personManagementLoadingId = personId;
  personManagementError = null;
  personManagementErrorPersonId = personId;
  if (options.render !== false && selectedPersonId === personId) {
    renderSelectedPersonDetail();
  }
  try {
    const result = await api(
      `/api/people/${encodeURIComponent(personId)}/management?user_id=${encodeURIComponent(USER_ID)}`,
    );
    if (!workbenchSession.isCurrentIdentityManagementRequest(requestToken, selectedPersonId)
      || !workbenchSession.isCurrentQueryRequest(queryToken, queryKey)) {
      return null;
    }
    if (!workbenchSession.publishQuery(queryKey, queryToken, result)) return null;
    personManagementData = result;
    personManagementErrorPersonId = null;
    return result;
  } catch (error) {
    const isCurrent = workbenchSession.isCurrentIdentityManagementRequest(requestToken, selectedPersonId)
      && workbenchSession.isCurrentQueryRequest(queryToken, queryKey);
    if (isCurrent) {
      workbenchSession.failQuery(queryKey, queryToken, error);
      personManagementError = error;
      throw error;
    }
    return null;
  } finally {
    if (workbenchSession.isCurrentIdentityManagementRequest(requestToken, selectedPersonId)
      && workbenchSession.isCurrentQueryRequest(queryToken, queryKey)) {
      personManagementLoadingId = null;
      if (options.render !== false) renderSelectedPersonDetail();
    }
  }
}

function identityMentionSelectionMap() {
  return workbenchSession.state.identity.selectedMentionIds;
}

function identityMentionIdsFor(candidate) {
  const selection = identityMentionSelectionMap();
  const knownIds = new Set(identityMentionsFor(candidate).map((mention) => mention.id));
  const existing = selection.get(candidate.id);
  if (existing) {
    const filtered = new Set([...existing].filter((id) => knownIds.has(id)));
    selection.set(candidate.id, filtered);
    return filtered;
  }
  const initial = new Set(identityMentionsFor(candidate).map((mention) => mention.id));
  selection.set(candidate.id, initial);
  return initial;
}

function identityMentionsFor(candidate) {
  return (candidate.mentions || candidate.evidence_highlights || [])
    .map((mention) => ({
      ...mention,
      id: mention.id || mention.mention_id,
      evidence_text: mention.evidence_text || mention.text || "",
    }))
    .filter((mention) => mention.id);
}

function identitySourceFormGroups(mentions) {
  const groups = new Map();
  mentions.forEach((mention) => {
    const localKey = String(mention.local_entity_key || "").trim();
    const groupKey = localKey
      ? `${mention.event_id || "unknown-event"}:${localKey}`
      : `mention:${mention.id}`;
    if (!groups.has(groupKey)) {
      groups.set(groupKey, {
        key: groupKey,
        event_id: mention.event_id,
        local_entity_key: localKey || null,
        mentions: [],
        sourceForms: [],
      });
    }
    const group = groups.get(groupKey);
    group.mentions.push(mention);
    const sourceForm = String(mention.mention_text || "").trim();
    if (sourceForm && !group.sourceForms.includes(sourceForm)) group.sourceForms.push(sourceForm);
  });
  return [...groups.values()];
}

function setIdentityMentionSelection(candidate, mentionId, selected) {
  const ids = identityMentionIdsFor(candidate);
  if (selected) ids.add(mentionId);
  else ids.delete(mentionId);
  identityMentionSelectionMap().set(candidate.id, ids);
}

function setIdentityMentionGroupSelection(candidate, mentions, selected) {
  mentions.forEach((mention) => setIdentityMentionSelection(candidate, mention.id, selected));
}

function mergeIdentityReviewPage(previous, next) {
  if (!previous || next.cursor_reset || previous.generation !== next.generation) return next;
  const candidates = new Map((previous.candidates || []).map((item) => [item.id, item]));
  (next.candidates || []).forEach((item) => candidates.set(item.id, item));
  const events = new Map((previous.events || []).map((item) => [item.id, item]));
  (next.events || []).forEach((item) => events.set(item.id, item));
  return {
    ...next,
    candidates: [...candidates.values()],
    events: [...events.values()],
  };
}

async function loadIdentityReview({ render = true, append = false, preservePages = !append } = {}) {
  const requestSerial = ++identityReviewRequestSerial;
  const queryToken = workbenchSession.beginQueryRequest("person-review");
  const previous = identityReviewData;
  const pagesToLoad = append ? 1 : preservePages ? Math.max(identityReviewLoadedPages, 1) : 1;
  let merged = append && previous?.next_cursor ? previous : null;
  let cursor = append && previous?.next_cursor ? previous.next_cursor : null;
  let generation = append && previous?.next_cursor ? previous.generation || "" : "";
  let pagesLoaded = append && previous?.next_cursor ? identityReviewLoadedPages : 0;
  let cursorReset = false;
  try {
    for (let pageIndex = 0; pageIndex < pagesToLoad; pageIndex += 1) {
      const params = new URLSearchParams({
        user_id: USER_ID,
        bucket: personReviewBucket,
        search: personReviewSearch,
        limit: "20",
      });
      if (identityEventContextId) params.set("event_id", identityEventContextId);
      if (cursor) {
        params.set("cursor", cursor);
        params.set("generation", generation);
      }
      const next = await api(`/api/person-review?${params.toString()}`);
      if (
        requestSerial !== identityReviewRequestSerial
        || !workbenchSession.isCurrentQueryRequest(queryToken, "person-review")
      ) return identityReviewData;
      if (next.cursor_reset) {
        cursorReset = true;
        merged = next;
        pagesLoaded = 1;
        break;
      }
      merged = merged ? mergeIdentityReviewPage(merged, next) : next;
      pagesLoaded += 1;
      cursor = next.next_cursor || null;
      generation = next.generation || "";
      if (!cursor) break;
    }
    if (!merged) return identityReviewData;
    if (!workbenchSession.publishQuery("person-review", queryToken, merged)) return identityReviewData;
    identityReviewData = merged;
    identityReviewLoadedPages = Math.max(pagesLoaded, 1);
    workbenchSession.state.identity.cursor = identityReviewData.next_cursor || null;
    workbenchSession.state.identity.generation = identityReviewData.generation || null;
    const visibleIds = new Set((identityReviewData.candidates || []).map((item) => item.id));
    if (cursorReset) {
      selectedIdentityCandidateIds = new Set();
      identityMentionSelectionMap().clear();
      showToast("身份候选发生变化，已重新读取最新列表");
    } else {
      selectedIdentityCandidateIds = new Set(
        [...selectedIdentityCandidateIds].filter((id) => visibleIds.has(id)),
      );
    }
    if (!visibleIds.has(selectedIdentityCandidateId)) {
      selectedIdentityCandidateId = identityReviewData.candidates?.[0]?.id || null;
    }
    if (render && graphFilter === "people" && personReviewTab === "identity") renderGraph();
    return identityReviewData;
  } catch (error) {
    if (error?.stale || !workbenchSession.isCurrentQueryRequest(queryToken, "person-review")) {
      return identityReviewData;
    }
    workbenchSession.failQuery("person-review", queryToken, error);
    if (render && graphFilter === "people" && personReviewTab === "identity") renderGraph();
    throw error;
  }
}

async function refreshPeopleAfterWrite({
  review = false,
  personId = selectedPersonId,
  people = true,
} = {}) {
  const shouldRefreshPeople = people !== false;
  if (shouldRefreshPeople) workbenchSession.markPeopleWriteDirty({ review, personId });
  else workbenchSession.markQueriesDirty(review ? ["person-review"] : []);
  const loads = [];
  if (shouldRefreshPeople) loads.push({
    key: "people",
    promise: loadPeopleWorkspace(showIgnoredPeople, { force: true, render: false }),
  });
  if (review) loads.push({
    key: "person-review",
    promise: loadIdentityReview({ render: false, preservePages: true }),
  });
  if (personId) {
    loads.push({
      key: `person-management:${personId}`,
      promise: loadPersonManagement(personId, { force: true, render: false }),
    });
  }
  if (graphFilter === "people") renderGraph();
  const results = await Promise.allSettled(loads.map((load) => load.promise));
  const failures = results.flatMap((result, index) => result.status === "rejected"
    ? [{ key: loads[index].key, reason: result.reason }]
    : []);
  renderGraph();
  return { ok: failures.length === 0, failures };
}

function peopleRefreshWarning(result) {
  if (!result || result.ok) return "";
  const keys = new Set((result.failures || []).map((failure) => failure.key));
  const labels = [];
  if (keys.has("people")) labels.push("人物列表");
  if (keys.has("person-review")) labels.push("关系草稿");
  if ([...keys].some((key) => key.startsWith("person-management:"))) labels.push("人物详情");
  return `；${labels.length ? labels.join("、") : "人物工作台"}更新失败，请点击重试`;
}

function renderPeopleWorkbench(container) {
  if (!container) return;
  container.replaceChildren();
  const shell = document.createElement("div");
  shell.className = "people-workspace";
  shell.dataset.peopleTab = personReviewTab;
  renderPersonReviewTabs(shell);
  const panel = document.createElement("div");
  panel.id = personReviewTab === "identity" ? "identity-review-panel" : "people-directory-panel";
  panel.setAttribute("role", "tabpanel");
  panel.setAttribute("aria-labelledby", `people-tab-${personReviewTab}`);
  panel.tabIndex = 0;
  shell.append(panel);
  if (personReviewTab === "identity") {
    renderIdentityReviewWorkbench(panel);
    container.append(shell);
    return;
  }
  renderPeopleDirectoryWorkbench(panel);
  container.append(shell);
}

function renderPeopleDirectoryWorkbench(container) {
  const data = peopleData();
  const people = data.people || [];
  const drafts = personDraft?.people || [];
  const peopleQuery = workbenchSession.getQueryState("people");
  const loading = peopleQuery?.status === "loading";
  container.setAttribute("aria-busy", String(loading));
  const queryError = peopleQuery?.status === "error"
    ? createPeopleQueryError(
      peopleQuery,
      () => loadPeopleWorkspace(showIgnoredPeople, { force: true }),
    )
    : null;
  if (loading && !people.length && !drafts.length) {
    container.append(createPeopleLoadingState("正在读取人物…"));
    return;
  }
  if (!selectedPersonId && !selectedPersonDraftId) {
    selectedPersonId = people.find((person) => person.status !== "ignored" && person.status !== "merged")?.id || null;
    selectedPersonDraftId = selectedPersonId ? null : drafts[0]?.draft_id || null;
  }
  $("#graph-summary").textContent =
    `共 ${people.filter((person) => person.status !== "ignored").length} 位人物${drafts.length ? ` · ${drafts.length} 条整理建议` : ""}`;

  const surface = document.createElement("div");
  surface.className = `people-people-surface people-surface-${personSurface}`;
  surface.dataset.mobileDetail = personMobileDetailOpen ? "open" : "closed";
  renderPeopleSurfaceTabs(surface);

  if (personSurface === "map") {
    if (loading) container.append(createPeopleLoadingState("正在更新人物列表…"));
    if (queryError) container.append(queryError);
    surface.append(createPersonRelationMap(people, drafts));
    container.append(surface);
    return;
  }

  const list = createPersonWorkbenchList(people, drafts);
  const detail = document.createElement("aside");
  detail.id = "people-detail";
  detail.className = "people-detail-panel";
  detail.setAttribute("aria-live", "polite");
  surface.append(list, detail);
  if (loading) container.append(createPeopleLoadingState("正在更新人物列表…"));
  if (queryError) container.append(queryError);
  container.append(surface);
  renderSelectedPersonDetail(detail);
}

function createPeopleLoadingState(message) {
  const loading = document.createElement("p");
  loading.className = "people-loading-state";
  loading.setAttribute("role", "status");
  loading.setAttribute("aria-live", "polite");
  loading.textContent = message || "正在读取…";
  return loading;
}

function renderPeopleSurfaceTabs(container) {
  const tabs = document.createElement("div");
  tabs.className = "people-surface-tabs";
  tabs.setAttribute("role", "tablist");
  tabs.setAttribute("aria-label", "人物工作台视图");
  [
    ["list", "人物列表"],
    ["map", "关系图"],
  ].forEach(([value, label]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "people-surface-tab";
    button.textContent = label;
    button.setAttribute("role", "tab");
    button.setAttribute("aria-selected", String(personSurface === value));
    button.id = `people-surface-tab-${value}`;
    button.setAttribute("aria-controls", "people-directory-panel");
    button.classList.toggle("active", personSurface === value);
    bindGuardedPersonNavigation(button, {
      guard: guardPersonCardNavigation,
      navigate: async () => {
        personSurface = value;
        personMobileDetailOpen = false;
        renderGraph();
      },
    });
    tabs.append(button);
  });
  container.append(tabs);
  bindWorkbenchTabKeyboard(tabs);
  container.setAttribute("role", "region");
  container.setAttribute("aria-labelledby", `people-surface-tab-${personSurface}`);
}

function bindWorkbenchTabKeyboard(tablist) {
  const tabs = [...tablist.querySelectorAll('[role="tab"]')];
  tabs.forEach((tab, index) => {
    tab.tabIndex = tab.getAttribute("aria-selected") === "true" ? 0 : -1;
    tab.addEventListener("keydown", (event) => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const nextIndex = event.key === "Home"
        ? 0
        : event.key === "End"
          ? tabs.length - 1
          : (index + (event.key === "ArrowLeft" ? -1 : 1) + tabs.length) % tabs.length;
      const nextId = tabs[nextIndex].id;
      tabs[nextIndex].click();
      window.queueMicrotask(() => {
        const nextTab = document.getElementById(nextId);
        if (nextTab?.getAttribute("aria-selected") === "true") {
          nextTab.focus();
          return;
        }
        const prefix = nextId.startsWith("people-surface-tab-")
          ? "people-surface-tab-"
          : "people-tab-";
        document
          .querySelector(`[id^="${prefix}"][role="tab"][aria-selected="true"]`)
          ?.focus();
      });
    });
  });
}

function renderPersonReviewTabs(container) {
  const tabs = document.createElement("div");
  tabs.className = "person-review-tabs";
  tabs.setAttribute("role", "tablist");
  tabs.setAttribute("aria-label", "人物工作台类型");
  const counts = identityReviewData?.counts || dashboard?.person_review?.counts || {};
  [
    ["people", "人物档案", null],
    ["identity", "关系草稿", counts.all || 0],
  ].forEach(([value, label, count]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "person-review-tab";
    button.classList.toggle("active", personReviewTab === value);
    button.id = `people-tab-${value}`;
    button.setAttribute("role", "tab");
    button.setAttribute("aria-selected", String(personReviewTab === value));
    button.setAttribute("aria-controls", value === "identity" ? "identity-review-panel" : "people-directory-panel");
    button.textContent = count == null ? label : `${label} ${count}`;
    button.addEventListener("click", async () => {
      if (!await guardPersonCardNavigation()) return;
      personReviewTab = value;
      personSurface = "list";
      personMobileDetailOpen = false;
      identityMobileDetailOpen = false;
      selectedIdentityCandidateIds = new Set();
      if (value === "identity" && !identityReviewData) {
        const load = loadIdentityReview({ render: false });
        renderGraph();
        try {
          await load;
        } catch (error) {
          showToast(error.message);
        }
      }
      renderGraph();
    });
    tabs.append(button);
  });
  container.append(tabs);
  bindWorkbenchTabKeyboard(tabs);
}

function renderIdentityReviewWorkbench(canvas) {
  const data = identityReviewData;
  const reviewQuery = workbenchSession.getQueryState("person-review");
  const peopleQuery = workbenchSession.getQueryState("people");
  const counts = data?.counts || dashboard?.person_review?.counts || {};
  $("#graph-summary").textContent = data
    ? `${counts.all || 0} 条身份候选待处理 · 选择一条查看证据`
    : "正在读取身份候选…";
  const workbench = document.createElement("div");
  workbench.className = "identity-review-workbench";
  workbench.dataset.mobileDetail = identityMobileDetailOpen ? "open" : "closed";
  workbench.setAttribute(
    "aria-busy",
    String(reviewQuery?.status === "loading" || peopleQuery?.status === "loading"),
  );
  if (identityEventContextId && data) {
    const event = (dashboard?.events || []).find((item) => item.id === identityEventContextId);
    const context = document.createElement("div");
    context.className = "identity-event-context";
    const copy = document.createElement("p");
    copy.textContent = `正在查看事件“${event?.title || "未命名事件"}”的身份候选：当前 ${data.total || 0} 条，共 ${counts.all || 0} 条待整理。`;
    const back = document.createElement("button");
    back.type = "button";
    back.className = "text-button";
    back.textContent = "返回这条事件";
    back.addEventListener("click", () => {
      const eventId = identityEventContextId;
      identityEventContextId = null;
      openGraphEvent(eventId, { preserveOrigin: true });
    });
    const clear = document.createElement("button");
    clear.type = "button";
    clear.className = "text-button";
    clear.textContent = "查看全部身份候选";
    clear.addEventListener("click", () => {
      identityEventContextId = null;
      identityReviewData = null;
      selectedIdentityCandidateId = null;
      renderGraph();
      loadIdentityReview({ preservePages: false }).catch((error) => showToast(error.message));
    });
    context.append(copy, back, clear);
    workbench.append(context);
  }
  const queryError = reviewQuery?.status === "error"
    ? createPeopleQueryError(
      reviewQuery,
      () => loadIdentityReview({ preservePages: true }),
    )
    : null;
  const peopleQueryError = peopleQuery?.status === "error"
    ? createPeopleQueryError(
      peopleQuery,
      () => loadPeopleWorkspace(showIgnoredPeople, { force: true }),
    )
    : null;
  if (queryError && !data) {
    if (peopleQueryError) workbench.append(peopleQueryError);
    workbench.append(queryError);
    canvas.append(workbench);
    return;
  }
  if (!data) {
    workbench.append(createPeopleLoadingState("正在读取身份候选…"));
    const detail = document.createElement("aside");
    detail.id = "people-detail";
    detail.className = "people-detail-panel identity-review-detail";
    detail.setAttribute("aria-live", "polite");
    workbench.append(detail);
    canvas.append(workbench);
    renderIdentityCandidateDetail(null, detail);
    if (!reviewQuery || reviewQuery.status === "idle") {
      loadIdentityReview().catch(() => null);
    }
    return;
  }

  const listSurface = document.createElement("section");
  listSurface.className = "identity-review-list-surface";
  if (peopleQueryError) listSurface.append(peopleQueryError);
  if (reviewQuery?.status === "loading") {
    listSurface.append(createPeopleLoadingState("正在更新身份候选…"));
  }
  if (queryError) listSurface.append(queryError);
  const header = document.createElement("header");
  header.className = "identity-review-header";
  const heading = document.createElement("h2");
  heading.textContent = "人物关系草稿";
  const toolbar = document.createElement("div");
  toolbar.className = "identity-review-toolbar";
  const search = document.createElement("input");
  search.type = "search";
  search.placeholder = "搜索称呼或证据";
  search.value = personReviewSearch;
  search.addEventListener("change", async () => {
    personReviewSearch = search.value;
    try {
      await loadIdentityReview({ preservePages: false });
    } catch (error) {
      showToast(error.message);
    }
  });
  toolbar.append(wrapSearchInput(search));
  [
    ["suggested_merge", "建议合并", data.counts?.suggested_merge || 0],
    ["likely_new", "可能新人物", data.counts?.likely_new || 0],
    ["insufficient_information", "信息不足", data.counts?.insufficient_information || 0],
  ].forEach(([bucket, label, count]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "identity-bucket-button";
    button.classList.toggle("active", personReviewBucket === bucket);
    button.textContent = `${label} ${count}`;
    button.addEventListener("click", async () => {
      personReviewBucket = bucket;
      selectedIdentityCandidateIds = new Set();
      try {
        await loadIdentityReview({ preservePages: false });
      } catch (error) {
        showToast(error.message);
      }
    });
    toolbar.append(button);
  });
  const backfill = document.createElement("button");
  backfill.type = "button";
  backfill.className = "icon-button identity-backfill-button";
  backfill.setAttribute("aria-label", "检查历史事件");
  backfill.title = "从旧事件的 fact.who 回填人物称呼，不调用模型";
  backfill.append(createMaterialIcon(0xf053));
  backfill.addEventListener("click", async () => {
    backfill.disabled = true;
    try {
      const result = await api("/api/person-review/backfill", {
        method: "POST",
        body: JSON.stringify({ user_id: USER_ID }),
      });
      const refreshResult = await refreshPeopleAfterWrite({ review: true, personId: null, people: false });
      showToast(
        `${result.event_count ? `已检查 ${result.event_count} 条历史事件` : "历史事件已经检查过"}${peopleRefreshWarning(refreshResult)}`,
      );
    } catch (error) {
      showToast(error.message);
    } finally {
      backfill.disabled = false;
    }
  });
  toolbar.append(backfill);
  header.append(heading, toolbar);

  const jobPanel = renderIdentityPostprocessJobs(data.jobs || data.identity_postprocess_jobs || []);
  if (jobPanel) listSurface.append(jobPanel);

  const undoNotice = renderIdentityUndoNotice();
  if (undoNotice) listSurface.append(undoNotice);

  const batch = document.createElement("div");
  batch.className = "identity-review-batch";
  const selectedCount = selectedIdentityCandidateIds.size;
  const batchLabel = document.createElement("span");
  batchLabel.textContent = selectedCount
    ? `已选择 ${selectedCount} 条`
    : `共 ${data.total || 0} 条候选 · 选择后批量处理`;
  const defer = identityBatchButton("稍后处理", "defer", selectedCount > 0);
  const suppress = identityBatchButton("不再提示", "suppress", selectedCount > 0);
  const batchActions = document.createElement("div");
  batchActions.className = "identity-batch-actions";
  batchActions.append(defer, suppress);
  batch.append(batchLabel, batchActions);
  listSurface.append(batch);

  const list = document.createElement("div");
  list.className = "identity-review-list";
  const candidates = data.candidates || [];
  if (!candidates.length) {
    const empty = document.createElement("p");
    empty.className = "identity-review-empty";
    empty.textContent = identityEventContextId
      ? "这条事件目前没有待处理的身份候选。可以返回事件或查看全部候选。"
      : personReviewSearch ? "没有匹配的身份候选。" : "当前分组没有待处理身份候选。";
    list.append(empty);
  }
  candidates.forEach((candidate) => list.append(createIdentityCandidateRow(candidate)));
  if (data.next_cursor) {
    const more = document.createElement("button");
    more.type = "button";
    more.className = "secondary-button compact-action identity-load-more";
    more.textContent = "加载更多候选";
    more.addEventListener("click", async () => {
      more.disabled = true;
      try {
        await loadIdentityReview({ append: true });
      } catch (error) {
        showApiError(error);
        more.disabled = false;
      }
    });
    list.append(more);
  }
  listSurface.append(list);
  const detail = document.createElement("aside");
  detail.id = "people-detail";
  detail.className = "people-detail-panel identity-review-detail";
  detail.setAttribute("aria-live", "polite");
  workbench.append(header, listSurface, detail);
  canvas.append(workbench);
  renderIdentityCandidateDetail(
    candidates.find((candidate) => candidate.id === selectedIdentityCandidateId) || null,
    detail,
  );
}

function renderIdentityUndoNotice() {
  if (!identityUndoState || !workbenchSession.activeUndo) return null;
  const notice = document.createElement("section");
  notice.className = "identity-undo-notice";
  const copy = document.createElement("span");
  copy.textContent = identityUndoState.count > 1
    ? `已停止提示 ${identityUndoState.count} 组身份候选，10 秒内可以撤销。`
    : "已停止提示这组身份候选，10 秒内可以撤销。";
  const undo = document.createElement("button");
  undo.type = "button";
  undo.className = "text-button";
  undo.textContent = "撤销";
  undo.addEventListener("click", () => {
    const current = identityUndoState;
    if (!current || !workbenchSession.undo(current.key)) {
      showToast("撤销时间已过");
      identityUndoState = null;
      renderGraph();
    }
  });
  notice.append(copy, undo);
  return notice;
}

function renderIdentityPostprocessJobs(jobs) {
  const actionable = jobs.filter((job) => ["pending", "running", "failed"].includes(job.status));
  if (!actionable.length) return null;
  const panel = document.createElement("section");
  panel.className = "identity-postprocess-jobs";
  const summary = document.createElement("p");
  summary.className = "identity-job-summary";
  const failed = actionable.filter((job) => job.status === "failed").length;
  const pending = actionable.length - failed;
  summary.textContent = [failed ? `${failed} 项处理失败` : "", pending ? `${pending} 项仍在处理` : ""].filter(Boolean).join(" · ");
  panel.append(summary);
  actionable.forEach((job) => {
    const row = document.createElement("article");
    row.className = `identity-postprocess-job status-${job.status || "unknown"}`;
    const text = document.createElement("span");
    const statusLabels = {
      pending: "等待处理",
      running: "处理中",
      succeeded: "已完成",
      failed: "失败，可重试",
      superseded: "已过期",
    };
    text.textContent = statusLabels[job.status] || "需要处理";
    row.append(text);
    if (job.last_error) {
      const error = document.createElement("small");
      error.textContent = job.last_error;
      row.append(error);
    }
    if (job.status === "failed") {
      const retry = document.createElement("button");
      retry.type = "button";
      retry.className = "secondary-button compact-action";
      retry.textContent = "重试";
      retry.addEventListener("click", async () => {
        retry.disabled = true;
        try {
          const result = await api(`/api/person-review/jobs/${encodeURIComponent(job.id)}/retry`, {
            method: "POST",
            body: JSON.stringify({ user_id: USER_ID }),
          });
          const refreshResult = await refreshPeopleAfterWrite({ review: true, personId: null, people: false });
          showToast(
            `${result.job?.status === "succeeded" ? "人物后处理已重试成功" : "已提交人物后处理重试"}${peopleRefreshWarning(refreshResult)}`,
          );
        } catch (error) {
          showApiError(error);
        } finally {
          retry.disabled = false;
        }
      });
      row.append(retry);
    }
    panel.append(row);
  });
  return panel;
}

function identityBatchButton(label, action, enabled) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "secondary-button compact-action";
  button.textContent = label;
  button.disabled = !enabled;
  button.addEventListener("click", async () => {
    const ids = [...selectedIdentityCandidateIds];
    if (!ids.length) return;
    if (identityActionBusy) {
      showToast("正在处理上一项身份操作");
      return;
    }
    if (action === "suppress" && !window.confirm(
      "确认不再提示这些身份候选？这不会删除相关事件，也不会禁止其他记忆继续使用这些事件。"
    )) return;
    button.disabled = true;
    identityActionBusy = true;
    const idempotencyKey = newClientCommandId(`identity-${action}`);
    try {
      const result = await api("/api/person-review/batch-resolve", {
        method: "POST",
        body: JSON.stringify({
          user_id: USER_ID,
          action,
          candidate_ids: ids,
          idempotency_key: idempotencyKey,
          review_generation: identityReviewData?.generation || null,
          review_bucket: personReviewBucket,
          review_search: personReviewSearch,
        }),
      });
      selectedIdentityCandidateIds = new Set();
      identityMentionSelectionMap().clear();
      const refreshResult = await refreshPeopleAfterWrite({ review: true, personId: null, people: false });
      const refreshWarning = peopleRefreshWarning(refreshResult);
      if (action === "suppress") {
        scheduleIdentityUndo(ids, idempotencyKey, refreshWarning);
      } else {
        showToast(`${result.message || `已处理 ${ids.length} 条身份候选`}${refreshWarning}`);
      }
    } catch (error) {
      if (error.code === "revision_conflict") {
        await loadIdentityReview().catch(() => null);
        showToast(error.message || "身份候选列表已经更新，请重新选择");
      } else {
        showApiError(error);
      }
    } finally {
      identityActionBusy = false;
      button.disabled = false;
    }
  });
  return button;
}

function createIdentityCandidateRow(candidate) {
  const row = document.createElement("div");
  row.className = "identity-candidate-row";
  row.dataset.identityCandidateId = candidate.id;
  if (candidate.id === selectedIdentityCandidateId) row.classList.add("active");
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.setAttribute("aria-label", `选择${candidate.display_name || "未命名身份候选"}`);
  checkbox.checked = selectedIdentityCandidateIds.has(candidate.id);
  checkbox.addEventListener("click", (event) => event.stopPropagation());
  checkbox.addEventListener("change", () => {
    if (checkbox.checked) selectedIdentityCandidateIds.add(candidate.id);
    else selectedIdentityCandidateIds.delete(candidate.id);
    renderGraph();
  });
  const body = document.createElement("button");
  body.type = "button";
  body.className = "identity-candidate-row-body";
  const name = document.createElement("strong");
  name.textContent = candidate.display_name || "未命名称呼";
  const target = candidate.suggested_person_id
    ? (identityReviewData.people || []).find((person) => person.id === candidate.suggested_person_id)
    : null;
  const meta = document.createElement("small");
  const activeEvents = candidate.active_event_count ?? candidate.distinct_event_count ?? 0;
  const inactiveEvents = candidate.inactive_event_count ?? 0;
  const relation = target
    ? `建议关联：${target.canonical_name || target.aliases?.[0] || "已有人物"}`
    : identityCandidateKindLabel(candidate.candidate_kind);
  meta.textContent = `${personEntityKindLabel(candidate.entity_kind)} · ${relation} · ${activeEvents} 条有效事件${inactiveEvents ? ` · ${inactiveEvents} 条已停用来源` : ""}`;
  const reason = document.createElement("em");
  reason.textContent = identityCandidatePrimaryEvidence(candidate);
  body.append(name, meta, reason);
  const openDetail = () => {
    selectedIdentityCandidateId = selectedIdentityCandidateId === candidate.id ? null : candidate.id;
    identityMobileDetailOpen = true;
    renderGraph();
    window.queueMicrotask(() => $("#people-detail .people-detail-back")?.focus({ preventScroll: true }));
  };
  body.addEventListener("click", openDetail);
  body.setAttribute("aria-pressed", String(candidate.id === selectedIdentityCandidateId));
  body.setAttribute("aria-label", `查看${candidate.display_name || "未命名身份候选"}详情`);
  row.append(checkbox, body);
  return row;
}

function identityCandidateKindLabel(kind) {
  return {
    exact_alias: "名称或别名匹配",
    likely_same: "可能是同一人物",
    ambiguous: "存在多个可能人物",
    likely_new: "可能是新人物",
    insufficient_information: "信息不足",
  }[kind] || "身份候选";
}

function personEntityKindLabel(kind) {
  return {
    real_person: "现实人物",
    pet: "宠物",
    dream_character: "梦境人物",
    fictional_character: "虚构人物",
    unknown: "对象类型待确认",
  }[kind] || "对象类型待确认";
}

function personAppearanceContextLabel(context) {
  return {
    reality: "现实中出现",
    dream: "梦境中出现",
    fictional: "虚构内容中出现",
    quoted: "引用中出现",
    unknown: "出现语境待确认",
  }[context] || "出现语境待确认";
}

function identityEntityKindsAreCompatible(candidateKind, personKind) {
  if (!candidateKind || candidateKind === "unknown") return true;
  return candidateKind === (personKind || "real_person");
}

function identityCandidatePrimaryEvidence(candidate) {
  const evidence = (candidate.evidence || []).filter(Boolean);
  return evidence.find((item) => item.includes("候选别名关系") || item.includes("派生别名"))
    || evidence[0]
    || "等待更多身份线索";
}

function identityMentionStatusLabel(status) {
  return {
    unresolved: "待判断",
    suggested_merge: "建议关联",
    auto_linked: "系统暂时关联",
    confirmed_link: "已确认关联",
    rejected: "已否定",
    suppressed: "已停止提示",
    retired: "已停用",
  }[status] || status || "待判断";
}

function newClientCommandId(prefix) {
  const random = window.crypto?.randomUUID?.()
    || `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return `${prefix}:${random}`;
}

function scheduleIdentityUndo(candidateIds, sourceKey, initialRefreshWarning = "") {
  const ids = [...new Set(candidateIds)];
  const key = `${sourceKey}:undo`;
  identityUndoState = { key, count: ids.length };
  workbenchSession.startUndo(key, async () => {
    identityUndoState = null;
    renderGraph();
    try {
      for (const candidateId of ids) {
        await api(`/api/person-review/${encodeURIComponent(candidateId)}/resolve`, {
          method: "POST",
          body: JSON.stringify({
            user_id: USER_ID,
            action: "reopen",
            idempotency_key: `${key}:${candidateId}`,
          }),
        });
      }
      const refreshResult = await refreshPeopleAfterWrite({ review: true, personId: null, people: false });
      showToast(
        `${ids.length > 1 ? `已撤销 ${ids.length} 条不再提示` : "已恢复为待判断"}${peopleRefreshWarning(refreshResult)}`,
      );
    } catch (error) {
      showApiError(error);
    }
  }, 10000);
  window.setTimeout(() => {
    if (identityUndoState?.key !== key) return;
    identityUndoState = null;
    renderGraph();
  }, 10100);
  renderGraph();
  showToast(`已停止提示，10 秒内可以撤销${initialRefreshWarning}`);
}

function addPeopleDetailControls(detail, label, onBack, backLabel) {
  const nav = document.createElement("div");
  nav.className = "people-detail-nav";
  const back = document.createElement("button");
  back.type = "button";
  back.className = "text-button people-detail-back";
  back.textContent = backLabel || "返回人物列表";
  back.addEventListener("click", onBack);
  const breadcrumb = document.createElement("span");
  breadcrumb.textContent = `人物关系 / ${label}`;
  nav.append(back, breadcrumb);
  detail.append(nav);
}

function renderIdentityCandidateDetail(candidate, detail = $("#people-detail")) {
  if (!detail) return;
  detail.replaceChildren();
  addPeopleDetailControls(
    detail,
    "关系草稿",
    () => {
      identityMobileDetailOpen = false;
      renderGraph();
    },
    "返回候选列表",
  );
  if (!candidate) {
    const eyebrow = document.createElement("p");
    eyebrow.className = "eyebrow";
    eyebrow.textContent = "关系草稿";
    const title = document.createElement("h2");
    title.textContent = "选择一条候选";
    const copy = document.createElement("p");
    copy.textContent = "这里会显示原始称呼、事件证据和建议动作。";
    detail.append(eyebrow, title, copy);
    return;
  }
  const eyebrow = document.createElement("p");
  eyebrow.className = "eyebrow";
  eyebrow.textContent = identityCandidateKindLabel(candidate.candidate_kind);
  const title = document.createElement("h2");
  title.textContent = candidate.display_name || "未命名称呼";
  const mentions = identityMentionsFor(candidate);
  const sourceFormGroups = identitySourceFormGroups(mentions);
  const classifications = document.createElement("div");
  classifications.className = "identity-classification-list";
  const entityKind = document.createElement("span");
  entityKind.textContent = personEntityKindLabel(candidate.entity_kind);
  classifications.append(entityKind);
  [...new Set(mentions.map((mention) => mention.appearance_context).filter(Boolean))].forEach((context) => {
    const contextLabel = document.createElement("span");
    contextLabel.textContent = personAppearanceContextLabel(context);
    classifications.append(contextLabel);
  });
  detail.append(eyebrow, title, classifications);

  const summary = document.createElement("p");
  const activeEvents = candidate.active_event_count ?? candidate.distinct_event_count ?? 0;
  const inactiveEvents = candidate.inactive_event_count ?? 0;
  summary.textContent = candidate.suggested_person_id
    ? "系统只提供建议，不会仅凭称呼自动关联人物；需要你确认涉及哪些提及。"
    : "当前没有足够可靠的既有人物目标；可以稍后处理，或确认它是一个重要的新人物。";
  detail.append(summary);

  const eventSummary = document.createElement("p");
  eventSummary.className = "identity-detail-metrics";
  eventSummary.textContent = `${activeEvents} 条有效事件${inactiveEvents ? `，${inactiveEvents} 条来源已停用` : ""}`;
  detail.append(eventSummary);

  const activeTargetPeople = (identityReviewData?.people || []).filter((person) => person.status === "active");
  const targetPeople = activeTargetPeople.filter((person) => (
    identityEntityKindsAreCompatible(candidate.entity_kind, person.entity_kind)
  ));
  if (candidate.suggested_person_id) {
    const suggested = targetPeople.find((person) => person.id === candidate.suggested_person_id);
    if (suggested) {
      const explanation = document.createElement("p");
      explanation.className = "identity-match-explanation";
      explanation.textContent = `匹配依据：称呼与已确认人物“${suggested.canonical_name || suggested.aliases?.[0] || "未命名人物"}”的规范名称或别名相符；仍需你确认。`;
      detail.append(explanation);
    }
  }

  const evidence = document.createElement("section");
  evidence.className = "identity-detail-section";
  const evidenceTitle = document.createElement("strong");
  evidenceTitle.textContent = "建议依据";
  evidence.append(evidenceTitle);
  [...(candidate.evidence || []), ...(candidate.conflicts || []).map((item) => `冲突：${item}`)]
    .filter(Boolean)
    .forEach((item) => {
      const line = document.createElement("p");
      line.textContent = item;
      evidence.append(line);
  });
  detail.append(evidence);

  const eventMap = new Map((identityReviewData?.events || []).map((event) => [event.id, event]));
  const selectedMentionIds = identityMentionIdsFor(candidate);
  const source = document.createElement("section");
  source.className = "identity-detail-section";
  const sourceTitle = document.createElement("strong");
  sourceTitle.textContent = "事件证据（选择要一起处理的提及）";
  const selectionSummary = document.createElement("p");
  selectionSummary.className = "identity-selection-summary";
  const updateSelectionSummary = () => {
    selectionSummary.textContent = `已选择 ${selectedMentionIds.size} / ${mentions.length} 条提及`;
  };
  updateSelectionSummary();
  source.append(sourceTitle, selectionSummary);
  if (!mentions.length) {
    const empty = document.createElement("p");
    empty.textContent = "当前没有可展示的提及证据。";
    source.append(empty);
  }
  sourceFormGroups.forEach((group) => {
    const event = eventMap.get(group.event_id);
    const groupMentionIds = group.mentions.map((mention) => mention.id);
    const selectedCount = groupMentionIds.filter((mentionId) => selectedMentionIds.has(mentionId)).length;
    const item = document.createElement("article");
    item.className = "identity-evidence-event";
    if (group.local_entity_key) item.dataset.localEntityKey = group.local_entity_key;
    const checkLabel = document.createElement("label");
    checkLabel.className = "identity-mention-choice";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.checked = selectedCount === groupMentionIds.length;
    checkbox.indeterminate = selectedCount > 0 && selectedCount < groupMentionIds.length;
    checkbox.addEventListener("change", () => {
      setIdentityMentionGroupSelection(candidate, group.mentions, checkbox.checked);
      checkbox.indeterminate = false;
      updateSelectionSummary();
    });
    const choiceText = document.createElement("span");
    choiceText.textContent = `原文称呼：${group.sourceForms.join("、") || "未命名提及"}`;
    checkLabel.append(checkbox, choiceText);
    const classification = document.createElement("small");
    classification.className = "identity-mention-classification";
    const entityKinds = [...new Set(group.mentions.map((mention) => mention.entity_kind).filter(Boolean))]
      .map(personEntityKindLabel);
    const contexts = [...new Set(group.mentions.map((mention) => mention.appearance_context).filter(Boolean))]
      .map(personAppearanceContextLabel);
    classification.textContent = [
      ...entityKinds,
      ...contexts,
      group.local_entity_key && groupMentionIds.length > 1 ? "同一材料中的指代已合并展示" : null,
    ].filter(Boolean).join(" · ");
    const eventTitle = document.createElement("button");
    eventTitle.type = "button";
    eventTitle.className = "text-link-button";
    eventTitle.textContent = event?.title || "未命名事件";
    eventTitle.addEventListener("click", () => openGraphEvent(group.event_id));
    const evidenceTexts = [...new Set(group.mentions
      .map((mention) => mention.evidence_text || mention.text || "")
      .filter(Boolean))];
    const text = document.createElement("p");
    text.textContent = evidenceTexts.join("；") || event?.summary || "暂无短证据";
    const status = document.createElement("small");
    status.className = "identity-mention-status";
    const statuses = [...new Set(group.mentions.map((mention) => identityMentionStatusLabel(mention.resolution_status)))];
    status.textContent = `${statuses.join("、")}${group.mentions.some((mention) => mention.context_signature) ? " · 保留上下文" : ""}`;
    item.append(checkLabel, classification, eventTitle, text, status);
    source.append(item);
  });
  detail.append(source);

  const people = targetPeople;
  const possibleIds = new Set(candidate.possible_person_ids || []);
  const suggested = candidate.suggested_person_id && people.some((person) => person.id === candidate.suggested_person_id)
    ? candidate.suggested_person_id
    : "";
  const targetOptions = people.filter((person) => !possibleIds.size || possibleIds.has(person.id));
  const actions = document.createElement("section");
  actions.className = "identity-detail-actions";
  if (targetOptions.length) {
    const targetLabel = document.createElement("label");
    targetLabel.textContent = "关联到已有人物";
    const targetSelect = document.createElement("select");
    targetSelect.className = "identity-target-select";
    targetSelect.innerHTML = '<option value="">选择人物…</option>';
    targetOptions.forEach((person) => {
      const option = document.createElement("option");
      option.value = person.id;
      option.textContent = `${person.canonical_name || person.aliases?.[0] || "未命名人物"} · ${personEntityKindLabel(person.entity_kind)}`;
      option.selected = option.value === suggested;
      targetSelect.append(option);
    });
    targetLabel.append(targetSelect);
    const link = document.createElement("button");
    link.type = "button";
    link.className = "primary-button";
    link.textContent = suggested ? "确认关联建议" : "关联已有人物";
    link.addEventListener("click", () => {
      if (!targetSelect.value) {
        showToast("请先选择一个人物");
        return;
      }
      resolveIdentityCandidate(candidate, "link_existing", { person_id: targetSelect.value }, link);
    });
    actions.append(targetLabel, link);
  } else if (activeTargetPeople.length) {
    const unavailable = document.createElement("p");
    unavailable.className = "identity-compatible-target-note";
    unavailable.textContent = `已有档案中没有可关联的${personEntityKindLabel(candidate.entity_kind)}；不同对象类型不会混在一起。`;
    actions.append(unavailable);
  }

  const newName = document.createElement("input");
  newName.type = "text";
  newName.maxLength = 120;
  newName.value = candidate.display_name || "";
  newName.placeholder = "新人物的规范名称";
  const relationship = relationshipSelect("other");
  relationship.setAttribute("aria-label", "新人物关系类型");
  const create = document.createElement("button");
  create.type = "button";
  create.className = "primary-button";
  create.textContent = "确认并新建人物";
  create.addEventListener("click", () => {
    if (!newName.value.trim()) {
      showToast("请填写新人物名称");
      return;
    }
    resolveIdentityCandidate(candidate, "create_person", {
      canonical_name: newName.value.trim(),
      relationship_type: relationship.value,
      role_label_candidates: candidate.role_label_candidates || [],
    }, create);
  });
  const createLabel = document.createElement("label");
  createLabel.textContent = "确认是重要新人物";
  createLabel.append(newName, relationship, create);
  actions.append(createLabel);

  const secondary = document.createElement("div");
  secondary.className = "identity-secondary-actions";
  [
    ["稍后处理", "defer", "identity-quiet-action"],
    ["不再提示", "suppress", "identity-quiet-action"],
  ].forEach(([label, action, className]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = className;
    button.textContent = label;
    if (action === "defer") button.title = "排到当前待处理列表末尾，仍可继续处理";
    button.addEventListener("click", () => resolveIdentityCandidate(candidate, action, {}, button));
    secondary.append(button);
  });
  actions.append(secondary);
  detail.append(actions);
}

async function resolveIdentityCandidate(candidate, action, extra = {}, trigger = null) {
  if (identityActionBusy) {
    showToast("正在处理上一项身份操作");
    return null;
  }
  if (action === "suppress" && !window.confirm(
    "确认不再提示这个身份候选？相关事件仍会保留，也不会禁止其他记忆继续使用这些事件。"
  )) return null;
  const selectedMentionIds = [...identityMentionIdsFor(candidate)];
  if (action !== "reopen" && action !== "reopen_identity" && !selectedMentionIds.length) {
    showToast("请至少选择一条人物提及");
    return null;
  }
  const idempotencyKey = extra.idempotency_key || newClientCommandId(`identity-${action}`);
  identityActionBusy = true;
  if (trigger) trigger.disabled = true;
  try {
    const result = await api(`/api/person-review/${encodeURIComponent(candidate.id)}/resolve`, {
      method: "POST",
      body: JSON.stringify({
        user_id: USER_ID,
        action,
        idempotency_key: idempotencyKey,
        selected_mention_ids: selectedMentionIds,
        review_generation: identityReviewData?.generation || null,
        review_bucket: personReviewBucket,
        review_search: personReviewSearch,
        ...extra,
      }),
    });
    selectedIdentityCandidateId = null;
    selectedIdentityCandidateIds.delete(candidate.id);
    identityMentionSelectionMap().delete(candidate.id);
    const affectedPersonId = extra.person_id
      || result.person_id
      || result.person?.id
      || result.new_person?.id
      || null;
    const refreshResult = await refreshPeopleAfterWrite({
      review: true,
      personId: affectedPersonId,
      people: Boolean(affectedPersonId),
    });
    const refreshWarning = peopleRefreshWarning(refreshResult);
    if (action === "suppress") {
      scheduleIdentityUndo([candidate.id], idempotencyKey, refreshWarning);
    } else {
      showToast(`${result.message || (
          action === "defer" ? "已稍后处理" :
          action === "reopen" ? "已恢复为待判断" :
          "身份已确认"
        )}${refreshWarning}`);
    }
    return result;
  } catch (error) {
    if (error.code === "revision_conflict") {
      await loadIdentityReview().catch(() => null);
      showToast(error.message || "身份候选列表已经更新，请重新选择");
    } else {
      showApiError(error);
    }
    return null;
  } finally {
    identityActionBusy = false;
    if (trigger) trigger.disabled = false;
  }
}

function addGraphDetailControls(detail, label) {
  const nav = document.createElement("div");
  nav.className = "graph-detail-nav";
  nav.setAttribute("aria-label", "详情导航");
  const breadcrumb = document.createElement("span");
  breadcrumb.textContent = (eventJourneyOrigin?.view === "timeline" ? "时间线" : eventJourneyOrigin?.view === "archive" ? "原始档案" : eventJourneyOrigin?.view === "insights" ? "需要你判断" : eventJourneyOrigin?.personReviewTab === "identity" ? "关系草稿" : "成长图谱") + " / " + label;
  const actions = document.createElement("div");
  const back = document.createElement("button");
  back.type = "button";
  back.className = "text-button";
  back.textContent = eventJourneyOrigin ? "返回刚才的位置" : "返回图谱";
  const clear = document.createElement("button");
  clear.type = "button";
  clear.className = "text-button";
  clear.textContent = "清除选择";
  const close = document.createElement("button");
  close.type = "button";
  close.className = "icon-button";
  close.setAttribute("aria-label", "关闭详情");
  close.title = "关闭详情";
  close.append(createMaterialIcon(0xe5cd));
  const reset = () => {
    eventJourneyOrigin = null;
    eventJourneyStack = [];
    selectedGraphNodeId = null;
    selectedGraphEdgeId = null;
    selectedPatternClusterId = null;
    selectedClusterEventId = null;
    selectedClusterPairId = null;
    renderGraph();
    lastGraphFocus?.focus?.();
  };
  back.addEventListener("click", () => {
    if (!eventJourneyOrigin) return reset();
    const origin = eventJourneyOrigin;
    eventJourneyOrigin = eventJourneyStack.pop() || null;
    graphFilter = origin.graphFilter;
    personReviewTab = origin.personReviewTab;
    selectedIdentityCandidateId = origin.selectedIdentityCandidateId;
    selectedGraphNodeId = origin.selectedGraphNodeId;
    updateGraphFilterTabs();
    if (!showView(origin.view)) return;
    if (origin.view === "graph") renderGraph();
    if (origin.view === "timeline") renderTimeline();
    if (origin.view === "archive") renderSourceArchive();
    requestAnimationFrame(() => {
      const workspace = $(".workspace");
      if (workspace) workspace.scrollTop = origin.workspaceScrollTop;
      window.scrollTo({ top: origin.windowScrollY, behavior: "instant" });
      if (origin.view === "graph") $("#node-detail").scrollTop = origin.detailScrollTop;
      let focus = origin.focus?.isConnected ? origin.focus : null;
      if (!focus && origin.view === "timeline") {
        focus = $$(".timeline-item").find((item) => item.id.endsWith(`-${origin.openedEventId}`))
          ?.querySelector(".text-link-button");
      }
      if (!focus && origin.view === "archive") {
        focus = $$("[data-archive-event-id]").find((item) => item.dataset.archiveEventId === origin.openedEventId)
          ?.querySelector(".archive-event-summary-row");
        if (!focus && origin.archiveId) {
          focus = $$("[data-archive-card-id]").find((item) => item.dataset.archiveCardId === origin.archiveId)
            ?.querySelector(".archive-card-head");
        }
      }
      if (!focus && origin.view === "graph" && origin.personReviewTab === "identity") {
        focus = $$(".identity-candidate-row").find((item) => item.dataset.identityCandidateId === origin.selectedIdentityCandidateId)
          ?.querySelector(".identity-candidate-row-body");
      }
      if (!focus) {
        focus = $(".view.active h1");
        if (focus) focus.tabIndex = -1;
      }
      focus?.focus({ preventScroll: true });
    });
  });
  clear.addEventListener("click", reset);
  close.addEventListener("click", reset);
  actions.append(back, clear, close);
  nav.append(breadcrumb, actions);
  detail.append(nav);
}

function createPersonWorkbenchList(people, drafts) {
  const panel = document.createElement("aside");
  panel.className = "people-list-surface";
  const header = document.createElement("div");
  header.className = "person-workbench-header";
  const title = document.createElement("strong");
  title.textContent = "人物";
  header.append(title);
  panel.append(header);

  const search = document.createElement("input");
  search.type = "search";
  search.className = "person-list-search";
  search.placeholder = "搜索人物或别名";
  search.value = personSearchQuery;
  search.addEventListener("input", async () => {
    if (peopleWorkbenchHasUnsavedChanges() && !await guardPersonCardNavigation()) {
      search.value = personSearchQuery;
      return;
    }
    personSearchQuery = search.value;
    renderGraph();
  });
  panel.append(wrapSearchInput(search));

  if (personDraft) {
    const disclosure = document.createElement("details");
    disclosure.className = "person-organization-disclosure";
    const summary = document.createElement("summary");
    summary.textContent = "本轮整理结果";
    disclosure.append(summary, createPersonOrganizationSummary(personDraft));
    panel.append(disclosure);
  }

  const matchesQuery = (person) => {
    const needle = personSearchQuery.trim().toLowerCase();
    if (!needle) return true;
    return [person.canonical_name, ...(person.aliases || [])]
      .some((name) => String(name || "").toLowerCase().includes(needle));
  };

  const visiblePeople = people.filter((person) => (showIgnoredPeople || person.status !== "ignored") && matchesQuery(person));
  visiblePeople.forEach((person) => panel.append(createPersonListButton(person)));
  const visibleDrafts = drafts.filter(matchesQuery);
  visibleDrafts.forEach((draft) => panel.append(createPersonListButton(draft, { draft: true })));
  if (!visiblePeople.length && !visibleDrafts.length) {
    const empty = document.createElement("p");
    empty.className = "person-list-empty";
    empty.textContent = personSearchQuery ? "没有匹配的人物或关系草稿。" : "还没有人物记录。可先整理历史事件中的人物称呼。";
    panel.append(empty);
  }
  return panel;
}

function createPersonOrganizationSummary(result) {
  const summary = document.createElement("section");
  summary.className = "person-organization-summary";
  const heading = document.createElement("strong");
  heading.textContent = "本轮整理结果";
  const metrics = document.createElement("div");
  metrics.className = "person-organization-metrics";
  [
    ["规范称呼", result.normalized_event_name_count || 0],
    ["合并人物", result.merged_people_count || 0],
    ["自动挂载", result.auto_linked_count || 0],
  ].forEach(([label, value]) => {
    const metric = document.createElement("span");
    metric.innerHTML = `<b>${escapeHtml(String(value))}</b>${escapeHtml(label)}`;
    metrics.append(metric);
  });
  const note = document.createElement("p");
  note.textContent = draftsRemainingMessage((result.people || []).length);
  summary.append(heading, metrics, note);
  return summary;
}

function draftsRemainingMessage(count) {
  return count ? `已生成 ${count} 位待确认人物，请逐项核对事件归属。` : "没有新的待确认人物；已保存人物关系保持不变。";
}

function createPersonListButton(person, options = {}) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "person-list-button";
  const isDraft = Boolean(options.draft);
  const id = isDraft ? person.draft_id : person.id;
  if ((isDraft && selectedPersonDraftId === id) || (!isDraft && selectedPersonId === id)) button.classList.add("active");
  if (person.status === "ignored") button.classList.add("ignored");
  const title = document.createElement("strong");
  const displayName = person.canonical_name || (person.aliases || [])[0] || "未命名人物";
  title.textContent = displayName;
  title.title = displayName;
  const meta = document.createElement("span");
  meta.textContent = isDraft
    ? `${person.draft_kind === "incremental" ? "增量候选" : "新人物"} · ${(person.event_ids || []).length} 条事件`
    : relationshipLabel(person.relationship_type);
  button.append(title, meta);
  button.addEventListener("click", async () => {
    if (!await guardPersonCardNavigation()) return;
    selectedPersonId = isDraft ? null : id;
    selectedPersonDraftId = isDraft ? id : null;
    personSurface = "list";
    personMobileDetailOpen = true;
    renderGraph();
  });
  return button;
}

function createPersonRelationMap(people, drafts) {
  const panel = document.createElement("section");
  panel.className = "people-map-panel";
  const width = 720;
  const height = 520;
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "人物亲疏关系图");
  const center = { x: width / 2, y: height / 2 };
  svg.append(personMapNode(svg, center.x, center.y, "我", "self", true));
  const activePeople = people.filter((person) => person.status !== "ignored" && person.status !== "merged");
  const selected = selectedPersonDraftId
    ? drafts.find((person) => person.draft_id === selectedPersonDraftId)
    : activePeople.find((person) => person.id === selectedPersonId);
  const selectedId = selected?.draft_id || selected?.id;
  const surrounding = activePeople
    .filter((person) => person.id !== selectedId)
    .sort((left, right) => Number(right.closeness || 0) - Number(left.closeness || 0))
    .slice(0, 9)
    .map((person) => ({ ...person, draft: false }));
  const nodes = [
    ...(selected ? [{ ...selected, draft: Boolean(selected.draft_id) }] : []),
    ...surrounding,
  ];
  nodes.forEach((person, index) => {
    const isSelected = (person.draft_id || person.id) === selectedId;
    const closeness = Number(person.closeness || 3);
    const radius = isSelected ? 108 : 278 - closeness * 24;
    const angle = isSelected
      ? -Math.PI / 2
      : (Math.PI * 2 * (index - (selected ? 1 : 0))) / Math.max(nodes.length - (selected ? 1 : 0), 1) - Math.PI / 2;
    const x = center.x + Math.cos(angle) * radius;
    const y = center.y + Math.sin(angle) * radius;
    const line = document.createElementNS(svg.namespaceURI, "line");
    line.setAttribute("x1", center.x);
    line.setAttribute("y1", center.y);
    line.setAttribute("x2", x);
    line.setAttribute("y2", y);
    line.classList.add("person-map-edge");
    if (person.draft) line.classList.add("draft");
    svg.insertBefore(line, svg.firstChild);
    const node = personMapNode(
      svg,
      x,
      y,
      person.canonical_name || (person.aliases || [])[0] || "候选人物",
      person.draft_id || person.id,
      false,
      person.draft,
    );
    node.addEventListener("click", async () => {
      if (!await guardPersonCardNavigation()) return;
      selectedPersonId = person.draft ? null : person.id;
      selectedPersonDraftId = person.draft ? person.draft_id : null;
      personSurface = "list";
      personMobileDetailOpen = true;
      renderGraph();
    });
    svg.append(node);
  });
  const hint = document.createElement("p");
  hint.className = "person-map-hint";
  hint.textContent = selected
    ? "当前聚焦所选人物；外圈仅展示最多 9 位已保存人物，避免候选名称遮挡关系。"
    : "从左侧选择人物后，会聚焦展示其与“我”的心理距离。";
  panel.append(svg, hint);
  return panel;
}

function personMapNode(svg, x, y, label, id, self = false, draft = false) {
  const group = document.createElementNS(svg.namespaceURI, "g");
  group.classList.add("person-map-node");
  if (self) group.classList.add("self");
  if (draft) group.classList.add("draft");
  if (selectedPersonId === id || selectedPersonDraftId === id) group.classList.add("selected");
  group.setAttribute("transform", `translate(${x} ${y})`);
  const circle = document.createElementNS(svg.namespaceURI, "circle");
  circle.setAttribute("r", self ? 28 : 24);
  const text = document.createElementNS(svg.namespaceURI, "text");
  text.setAttribute("text-anchor", "middle");
  text.setAttribute("dy", "4");
  text.textContent = truncate(label, 5);
  group.append(circle, text);
  return group;
}

function renderSelectedPersonDetail(detail = $("#people-detail")) {
  if (!detail) return;
  const data = peopleData();
  detail.replaceChildren();
  addPeopleDetailControls(
    detail,
    "人物档案",
    async () => {
      if (!await guardPersonCardNavigation()) return;
      personMobileDetailOpen = false;
      renderGraph();
    },
  );
  if (selectedPersonDraftId) {
    const draft = (personDraft?.people || []).find((item) => item.draft_id === selectedPersonDraftId);
    if (draft) {
      renderDraftPersonDetail(detail, draft);
      return;
    }
  }
  const person = (data.people || []).find((item) => item.id === selectedPersonId);
  if (!person) {
    const eyebrow = document.createElement("p");
    eyebrow.className = "eyebrow";
    eyebrow.textContent = "人物关系";
    const title = document.createElement("h2");
    title.textContent = "选择一个人物";
    const copy = document.createElement("p");
    copy.textContent = "先整理人际关系，或从人物列表中选择一位查看详情。";
    detail.append(eyebrow, title, copy);
    return;
  }
  renderSavedPersonDetail(detail, person, data);
}

function renderSavedPersonDetail(detail, person, data) {
  personCardController.load(person, personCardPayloadFromPerson(person));
  const cardState = personCardController.getSnapshot();
  const editingDraft = cardState.dirty
    && cardState.personId === person.id
    && cardState.draftValues;
  const formPerson = { ...person, ...(editingDraft ? cardState.draftValues : cardState.snapshotValues) };
  const eyebrow = document.createElement("p");
  eyebrow.className = "eyebrow";
  eyebrow.textContent = "人物卡";
  const title = document.createElement("h2");
  title.textContent = person.canonical_name || (person.aliases || [])[0] || "未命名人物";
  const form = document.createElement("form");
  form.className = "person-detail-form";
  form.dataset.expectedCardRevision = String(person.card_revision || 0);
  const name = textInput("canonical_name", formPerson.canonical_name || "", "人物名称");
  const aliases = textInput("aliases", (formPerson.aliases || []).join("、"), "昵称、简称、OCR 识别成的名字");
  const relationship = relationshipSelect(formPerson.relationship_type, { allowEmpty: true });
  const roles = createPersonRoleTagCheckboxes(formPerson.role_tags || []);
  const primaryRole=document.createElement("select");primaryRole.name="primary_role_label";
  const noPrimary=document.createElement("option");noPrimary.value="";noPrimary.textContent="未设置";primaryRole.append(noPrimary);
  personRoleOptions().forEach(([value,label])=>{const option=document.createElement("option");option.value=value;option.textContent=label;option.selected=value===formPerson.primary_role_label;primaryRole.append(option);});
  primaryRole.addEventListener("change",()=>{const role=[...roles.querySelectorAll("[name='role_tags']")].find(input=>input.value===primaryRole.value);if(role){role.checked=true;role.dispatchEvent(new Event("change",{bubbles:true}));}});
  const customTags = textInput("custom_tags", (formPerson.custom_tags || []).join("、"), "重要关系、同事圈…");
  const emotionalTones = textInput("emotional_tones", (formPerson.emotional_tones || []).join("、"), "例如：安心、紧张");
  const influenceDomains = textInput("influence_domains", (formPerson.influence_domains || []).join("、"), "例如：创作、关系");
  const profileEffects = createPersonProfileEffectEditor(formPerson.profile_effects || []);
  const closeness = createPersonClosenessSelect(formPerson.closeness);
  const impact = document.createElement("textarea");
  impact.name = "impact_notes";
  impact.maxLength = 1200;
  impact.placeholder = "这个人如何影响你的情绪、关系或自我理解";
  impact.value = formPerson.impact_notes || "";
  impact.id = `person-impact-${person.id}`;
  const impactField = document.createElement("div");
  impactField.className = "person-draft-field person-impact-field";
  const impactHeading = document.createElement("div");
  impactHeading.className = "person-impact-heading";
  const impactLabel = document.createElement("label");
  impactLabel.htmlFor = impact.id;
  impactLabel.textContent = "影响说明";
  const insight = document.createElement("button");
  insight.type = "button";
  insight.className = "icon-button person-impact-wand";
  insight.setAttribute("aria-label", "生成影响说明草稿");
  insight.title = "根据关联经历生成草稿，检查后再保存";
  insight.append(createMaterialSymbol(0xf31e));
  impactHeading.append(impactLabel, insight);
  impactField.append(impactHeading, impact);
  form.append(
    createDraftField("人物名称", name),
    createDraftField("别名 / 其他称呼", aliases),
    createDraftField("与我的关系", relationship),
    roles,
    createDraftField("主要角色", primaryRole),
    createDraftField("自定义标签", customTags),
    createDraftField("亲疏程度", closeness),
    createDraftField("关系中的感受（你填写的内容）", emotionalTones),
    createDraftField("影响领域（你填写的内容）", influenceDomains),
    impactField,
    profileEffects,
  );
  const inferred = [
    ["关系中的感受", person.emotional_tone_items],
    ["影响领域", person.influence_domain_items],
    ["对自我理解的影响", person.profile_effect_items],
  ].flatMap(([label, items]) => (items || []).filter((item) => item.provenance !== "explicit_user" && item.lifecycle_state === "active")
    .map((item) => `${label}：${item.value || item.effect || ""}（模型整理 · ${item.review_state === "confirmed" ? "已确认" : "待确认"}）`));
  if (inferred.length) {
    const note = document.createElement("p");
    note.className = "settings-hint";
    note.textContent = inferred.join("；");
    form.append(note);
  }
  if (person.card_saved_at) {
    const savedAt = document.createElement("p");
    savedAt.className = "settings-hint";
    savedAt.textContent = `人物资料卡保存时间：${new Date(person.card_saved_at).toLocaleString("zh-CN")}`;
    form.append(savedAt);
  }
  const management = personManagementData?.person?.id === person.id
    ? personManagementData
    : null;
  form.append(
    createPersonMentionAssignments(person, management),
    createPersonCorrectionHistory(management),
    createPersonMergeHistory(management),
  );
  if (!management && personManagementLoadingId !== person.id) {
    const managementError = personManagementErrorPersonId === person.id
      ? personManagementError
      : null;
    if (!managementError) {
      window.queueMicrotask(() => loadPersonManagement(person.id).catch(() => null));
    }
  }
  const actions = document.createElement("div");
  actions.className = "person-detail-actions";
  insight.addEventListener("click", async () => {
    if (impact.value.trim() && !window.confirm("生成的草稿会替换当前影响说明。继续吗？")) return;
    insight.disabled = true;
    insight.setAttribute("aria-busy", "true");
    try {
      const result = await api(`/api/people/${encodeURIComponent(person.id)}/insight-draft`, {
        method: "POST",
        body: JSON.stringify({ user_id: USER_ID, preview_only: true }),
      });
      const draftText = String(result.draft?.impact_notes || "").trim();
      if (draftText) {
        impact.value = draftText;
        updateDirty();
        impact.focus();
      }
      showToast(result.message || (draftText ? "影响说明草稿已生成" : "暂时没有足够线索生成草稿"));
    } catch (error) {
      showToast(error.message);
    } finally {
      insight.disabled = false;
      insight.removeAttribute("aria-busy");
    }
  });
  const save = document.createElement("button");
  save.type = "submit";
  save.className = "primary-button";
  save.textContent = "保存人物卡";
  save.hidden = !cardState.dirty;
  actions.append(save);
  actions.hidden = !cardState.dirty;
  form.append(actions);
  const mergeActive = personMergeDraft?.personId === person.id;
  if (mergeActive) {
    form.classList.add("is-merge-locked");
    [...form.elements].forEach((control) => { control.disabled = true; });
  }
  const updateDirty = () => {
    personCardController.updateDraft(personPayloadFromForm(form));
  };
  form.addEventListener("input", updateDirty);
  form.addEventListener("change", updateDirty);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    personCardController.save();
  });
  detail.append(eyebrow, title, form, createPersonMergePanel(person, management));
  if (cardState.conflict) renderPersonCardConflict(detail, form, cardState.conflict);
}

function personCardPayloadFromPerson(person) {
  return {
    canonical_name: person.canonical_name || "",
    aliases: [...(person.aliases || [])],
    relationship_type: person.relationship_type || null,
    role_tags: (person.role_tags || []).filter((item) => item.source === "explicit_user").map((item) => ({
      role_label: item.role_label || item,
      role_status: item.role_status || "current",
      valid_from: item.valid_from || null,
      valid_to: item.valid_to || null,
      custom_label: item.custom_label || null,
    })),
    custom_tags: [...(person.custom_tags || [])],
    closeness: person.closeness == null ? null : Number(person.closeness),
    emotional_tones: (person.emotional_tone_items || []).filter((item) => item.provenance === "explicit_user" && item.lifecycle_state === "active").map((item) => item.value),
    influence_domains: (person.influence_domain_items || []).filter((item) => item.provenance === "explicit_user" && item.lifecycle_state === "active").map((item) => item.value),
    profile_effects: (person.profile_effect_items || []).filter((item) => item.provenance === "explicit_user" && item.lifecycle_state === "active").map((item) => ({section:item.section,effect:item.effect,note:item.note})),
    impact_notes: person.impact_notes || "",
  };
}

async function savePersonCardFromController({ personId, person, draftValues }) {
  const body = {
    user_id: USER_ID,
    command_id: newClientCommandId("person-card-save"),
    expected_card_revision: Number(person?.card_revision || 0),
    ...draftValues,
  };
  if (person?.revision) body.expected_person_revision = person.revision;
  try {
    const result = await api(`/api/people/${encodeURIComponent(personId)}/card`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    showToast(result.message || "人物卡已保存");
    await refreshPeopleAfterWrite({ personId });
    return result;
  } catch (error) {
    if (error.code !== "revision_conflict") showApiError(error);
    throw error;
  }
}

function syncPersonCardControllerView(state) {
  const form = $("#people-detail .person-detail-form");
  if (!form || state.personId !== selectedPersonId) return;
  const save = $("button[type='submit']", form);
  const actions = $(".person-detail-actions", form);
  form.classList.toggle("is-dirty", state.dirty);
  if (save) {
    save.hidden = !state.dirty;
    save.disabled = state.saveBusy;
    save.setAttribute("aria-busy", String(state.saveBusy));
  }
  if (actions) actions.hidden = !state.dirty;
  if (state.conflict && !$(".person-card-conflict", $("#people-detail"))) {
    renderPersonCardConflict($("#people-detail"), form, state.conflict);
    showToast("人物卡已被其他操作更新，请选择如何处理");
  }
}

function createPersonClosenessSelect(value) {
  const select = document.createElement("select");
  select.name = "closeness";
  [["", "未设置"], ["1", "1 很远"], ["2", "2 普通认识"], ["3", "3 有影响"], ["4", "4 亲近 / 重要"], ["5", "5 核心人物"]]
    .forEach(([optionValue, label]) => {
      const option = document.createElement("option");
      option.value = optionValue;
      option.textContent = label;
      option.selected = value == null ? optionValue === "" : optionValue === String(value);
      select.append(option);
    });
  return select;
}

function personRoleOptions() {
  return [
    ["friend", "朋友"],
    ["extended_family_other", "家人"],
    ["parent_unspecified", "父母 / 监护人"],
    ["sibling_unspecified", "兄弟姐妹"],
    ["committed_partner", "伴侣"],
    ["online_friend", "网友"],
    ["mentor", "导师"],
    ["colleague", "同事"],
    ["therapist", "咨询师"],
    ["pet", "宠物"],
    ["fictional_character", "虚构角色"],
    ["important_person_undefined", "重要但暂时无法定义"],
    ["other_custom", "其他"],
  ];
}

function personRoleLabel(value) {
  return new Map(personRoleOptions()).get(value) || value || "角色标签";
}

function createPersonRoleTagCheckboxes(selected = []) {
  const selectedGroups = new Map();
  selected.filter((raw) => typeof raw === "string" || raw.source === "explicit_user" || !raw.source).forEach((raw) => {
    const item = typeof raw === "string"
      ? { role_label: raw, role_status: "current" }
      : { ...raw };
    const value = item.role_label;
    if (!value) return;
    if (!selectedGroups.has(value)) selectedGroups.set(value, []);
    selectedGroups.get(value).push(item);
  });
  const values = new Map(personRoleOptions());
  selectedGroups.forEach((items, value) => {
    if (!values.has(value)) values.set(value, personRoleLabel(value));
  });
  const section = document.createElement("fieldset");
  section.className = "person-role-field";
  const legend = document.createElement("legend");
  legend.textContent = "角色标签";
  section.append(legend);
  values.forEach((label, value) => {
    const item = document.createElement("label");
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.name = "role_tags";
    checkbox.value = value;
    const assignments = selectedGroups.get(value) || [];
    checkbox.checked = assignments.length > 0;
    checkbox.dataset.roleStatus = assignments[0]?.role_status || "current";
    checkbox.dataset.roleAssignments = JSON.stringify(assignments);
    item.append(checkbox, document.createTextNode(label));
    const status = document.createElement("select");
    status.dataset.roleStatus = value;
    status.setAttribute("aria-label", `${label}的时间状态`);
    [["current","当前"],["former","过去"],["intermittent","间歇"],["historical","历史"],["unknown","未知"]]
      .forEach(([key, text]) => { const option = document.createElement("option"); option.value=key; option.textContent=text; option.selected=key===(assignments[0]?.role_status||"current"); status.append(option); });
    const start = document.createElement("input"); start.type="date"; start.dataset.roleFrom=value; start.value=String(assignments[0]?.valid_from||"").slice(0,10); start.setAttribute("aria-label", `${label}的开始日期`);
    const end = document.createElement("input"); end.type="date"; end.dataset.roleTo=value; end.value=String(assignments[0]?.valid_to||"").slice(0,10); end.setAttribute("aria-label", `${label}的结束日期`);
    roleControls.append(status, start, end);
    if(value==="other_custom"){
      const custom=document.createElement("input");custom.type="text";custom.maxLength=120;custom.dataset.roleCustom=value;custom.value=assignments[0]?.custom_label||"";custom.placeholder="自定义关系角色";custom.setAttribute("aria-label","自定义关系角色");roleControls.append(custom);
    }
    section.append(item);
  });
  return section;
}

function createPersonProfileEffectEditor(effects = []) {
  const fieldset=document.createElement("fieldset");fieldset.className="person-role-field person-profile-effects";
  const legend=document.createElement("legend");legend.textContent="对自我理解的影响（你填写的内容）";fieldset.append(legend);
  const rows=document.createElement("div");rows.className="person-profile-effect-rows";fieldset.append(rows);
  const sections=[["emotion_dynamics","情绪"],["relationship_dynamics","关系"],["meaning_system","意义"],["regulation_system","调节"],["metacognition_system","自我觉察"]];
  const add=(effect={})=>{
    const row=document.createElement("div");row.className="person-profile-effect-row";
    const select=document.createElement("select");select.dataset.profileSection="";select.setAttribute("aria-label","影响类别");
    sections.forEach(([key,label])=>{const option=document.createElement("option");option.value=key;option.textContent=label;option.selected=key===(effect.section||"relationship_dynamics");select.append(option);});
    const description=document.createElement("input");description.type="text";description.maxLength=500;description.dataset.profileEffect="";description.value=effect.effect||"";description.placeholder="影响";description.setAttribute("aria-label","对自我理解的影响");
    const note=document.createElement("textarea");note.maxLength=1200;note.dataset.profileNote="";note.value=effect.note||"";note.placeholder="说明";note.setAttribute("aria-label","影响说明");
    const remove=document.createElement("button");remove.type="button";remove.className="secondary-button";remove.textContent="移除";remove.addEventListener("click",()=>{row.remove();fieldset.dispatchEvent(new Event("change",{bubbles:true}));});
    row.append(select,description,note,remove);rows.append(row);
  };
  effects.forEach(add);
  const addButton=document.createElement("button");addButton.type="button";addButton.className="secondary-button";addButton.textContent="新增一条影响";addButton.addEventListener("click",()=>{add();fieldset.dispatchEvent(new Event("change",{bubbles:true}));});fieldset.append(addButton);
  return fieldset;
}

function renderPersonCardConflict(detail, form, conflict) {
  $(".person-card-conflict", detail)?.remove();
  const panel = document.createElement("section");
  panel.className = "person-card-conflict";
  const title = document.createElement("strong");
  title.textContent = "这张人物卡刚刚被其他操作更新";
  const help = document.createElement("p");
  help.textContent = "系统没有覆盖你的草稿。请比较下面两份内容，再决定采用哪一份。";
  panel.append(title, help);
  const comparison = document.createElement("div");
  comparison.className = "person-card-conflict-grid";
  [
    ["服务器最新版本", conflict.latest?.person || conflict.latest || {}],
    ["你的当前草稿", conflict.draft || personPayloadFromForm(form)],
  ].forEach(([label, value]) => {
    const column = document.createElement("article");
    const heading = document.createElement("strong");
    heading.textContent = label;
    const list = document.createElement("dl");
    personCardConflictLines(value).forEach(([field, text]) => {
      const term = document.createElement("dt");
      term.textContent = field;
      const description = document.createElement("dd");
      description.textContent = text;
      list.append(term, description);
    });
    column.append(heading, list);
    comparison.append(column);
  });
  panel.append(comparison);
  const actions = document.createElement("div");
  actions.className = "person-card-conflict-actions";
  const useLatest = document.createElement("button");
  useLatest.type = "button";
  useLatest.className = "secondary-button";
  useLatest.textContent = "采用服务器最新版本";
  useLatest.addEventListener("click", () => {
    applyPersonCardPayloadToForm(form, conflict.latest?.person || conflict.latest || {});
    form.dataset.expectedCardRevision = String(
      conflict.latest?.person?.card_revision ?? conflict.latest?.card_revision ?? 0,
    );
    personCardController.resolveConflict("use-latest");
    panel.remove();
    showToast("已载入服务器最新版本");
  });
  const keepDraft = document.createElement("button");
  keepDraft.type = "button";
  keepDraft.className = "primary-button";
  keepDraft.textContent = "保留我的草稿并重新保存";
  keepDraft.addEventListener("click", () => {
    form.dataset.expectedCardRevision = String(
      conflict.latest?.person?.card_revision ?? conflict.latest?.card_revision ?? 0,
    );
    personCardController.resolveConflict("keep-draft");
    panel.remove();
    showToast("已确认保留草稿，请再次点击保存人物卡");
  });
  actions.append(useLatest, keepDraft);
  panel.append(actions);
  detail.append(panel);
}

function personCardConflictLines(value) {
  const roles = (value.role_tags || []).map((item) => personRoleLabel(item.role_label || item)).join("、") || "未设置";
  return [
    ["人物名称", value.canonical_name || "未设置"],
    ["别名", (value.aliases || []).join("、") || "未设置"],
    ["关系", relationshipLabel(value.relationship_type)],
    ["角色", roles],
    ["自定义标签", (value.custom_tags || []).join("、") || "未设置"],
    ["亲疏程度", value.closeness == null ? "未设置" : closenessLabel(value.closeness)],
    ["影响说明", value.impact_notes || "未设置"],
  ];
}

function applyPersonCardPayloadToForm(form, value) {
  $("[name='canonical_name']", form).value = value.canonical_name || "";
  $("[name='aliases']", form).value = (value.aliases || []).join("、");
  $("[name='relationship_type']", form).value = value.relationship_type || "";
  $("[name='custom_tags']", form).value = (value.custom_tags || []).join("、");
  $("[name='closeness']", form).value = value.closeness == null ? "" : String(value.closeness);
  $("[name='impact_notes']", form).value = value.impact_notes || "";
  const roleValues = new Set((value.role_tags || []).map((item) => item.role_label || item));
  $$('[name="role_tags"]', form).forEach((checkbox) => {
    checkbox.checked = roleValues.has(checkbox.value);
  });
}

function askPersonCardLeave() {
  const dialog = $("#person-card-leave-dialog");
  dialog.returnValue = "";
  return new Promise((resolve) => {
    const onClick = (event) => {
      const button = event.target.closest("[data-person-card-choice]");
      if (button) dialog.close(button.dataset.personCardChoice);
    };
    dialog.addEventListener("click", onClick);
    dialog.addEventListener("close", () => {
      dialog.removeEventListener("click", onClick);
      resolve(dialog.returnValue || "cancel");
    }, { once: true });
    dialog.showModal();
  });
}

async function guardPersonCardNavigation() {
  if (!await personCardController.guardNavigation()) return false;
  const draftDirty = personDraftDirty;
  const mergeDirty = Boolean(personMergeDraft?.dirty);
  const reassignmentDirty = personReassignmentDrafts().size > 0;
  if (!draftDirty && !mergeDirty && !reassignmentDirty) {
    if (personMergeDraft) resetPersonMergeState();
    return true;
  }
  const dirtyParts = [];
  if (draftDirty) dirtyParts.push("人物候选草稿");
  if (reassignmentDirty) dirtyParts.push("人物归属");
  if (mergeDirty) dirtyParts.push("人物合并");
  const message = `${dirtyParts.join("、")}有未保存的修改，确认放弃并继续吗？`;
  if (!window.confirm(message)) return false;
  discardPeopleWorkbenchEdits();
  return true;
}

function renderDraftPersonDetail(detail, draft) {
  const eyebrow = document.createElement("p");
  eyebrow.className = "eyebrow";
  eyebrow.textContent = {
    incremental: "人物增量候选",
    ambiguous: "需要确认是哪一个人",
    new: "新人物候选",
  }[draft.draft_kind] || "人物候选";
  const title = document.createElement("h2");
  title.textContent = draft.canonical_name || "未命名候选";
  const form = document.createElement("form");
  form.className = "person-detail-form";
  const row = createPersonDraftRow(draft);
  form.append(row);
  const actions = document.createElement("div");
  actions.className = "person-detail-actions person-draft-actions";
  const ignore = document.createElement("button");
  ignore.type = "button";
  ignore.className = "identity-quiet-action";
  ignore.textContent = draft.draft_kind === "new"
    ? "以后不再提示这个人"
    : draft.draft_kind === "ambiguous"
    ? "以后再处理"
    : "不关联这些事件";
  ignore.addEventListener("click", async () => commitDraftIgnore(row));
  const save = document.createElement("button");
  save.type = "submit";
  save.className = "primary-button";
  save.textContent = "确认人物";
  actions.append(ignore, save);
  form.append(actions);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    await commitDraftRows([row]);
  });
  detail.append(eyebrow, title, form);
}

function textInput(name, value, placeholder = "") {
  const input = document.createElement("input");
  input.name = name;
  input.maxLength = name === "aliases" ? 800 : 160;
  input.value = value || "";
  input.placeholder = placeholder;
  return input;
}

function labelText(value) {
  const span = document.createElement("span");
  span.textContent = value;
  return span;
}

function relationshipSelect(value, options = {}) {
  const select = document.createElement("select");
  select.name = "relationship_type";
  if (options.allowEmpty) {
    const empty = document.createElement("option");
    empty.value = "";
    empty.textContent = "未设置";
    empty.selected = !value;
    select.append(empty);
  }
  relationshipOptions().forEach(([optionValue, label]) => {
    const option = document.createElement("option");
    option.value = optionValue;
    option.textContent = label;
    option.selected = value === optionValue;
    select.append(option);
  });
  return select;
}

function createPersonMentionAssignments(person, management) {
  const section = document.createElement("section");
  section.className = "person-associated-events";
  const title = document.createElement("strong");
  const assignments = management?.assignments || [];
  title.textContent = `关联经历 ${assignments.length}`;
  section.append(title);
  if (!management && personManagementLoadingId === person.id) {
    const empty = document.createElement("p");
    empty.className = "person-management-state";
    empty.textContent = "正在读取具体人物提及…";
    section.append(empty);
    return section;
  }
  const managementError = personManagementErrorPersonId === person.id
    ? personManagementError
    : null;
  if (!management && managementError) {
    const error = document.createElement("div");
    error.className = "person-management-state is-error";
    const copy = document.createElement("span");
    copy.textContent = managementError.message || "关联经历读取失败";
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "secondary-button compact-action";
    retry.textContent = "重新读取";
    retry.addEventListener("click", () => {
      loadPersonManagement(person.id, { force: true }).catch(() => null);
    });
    error.append(copy, retry);
    section.append(error);
    return section;
  }
  if (!assignments.length) {
    const empty = document.createElement("p");
    empty.textContent = "暂无可更换的人物提及。";
    section.append(empty);
    return section;
  }
  assignments.forEach((assignment) => {
    const row = document.createElement("article");
    row.className = "person-associated-event";
    const summary = document.createElement("div");
    summary.className = "person-associated-event-summary";
    const heading = document.createElement("span");
    heading.textContent = `${assignment.event.title || assignment.event.summary || "未命名事件"} · ${assignment.event.occurred_at ? formatDate(assignment.event.occurred_at) : "未知时间"}`;
    const mention = document.createElement("small");
    mention.textContent = `原文称呼：${assignment.mention.mention_text}`;
    summary.append(heading, mention);
    if ((assignment.other_people || []).length) {
      const others = document.createElement("small");
      others.textContent = `同场人物：${assignment.other_people.map((item) => item.canonical_name || "未命名人物").join("、")}`;
      summary.append(others);
    }
    const change = document.createElement("button");
    change.type = "button";
    change.className = "secondary-button compact-action";
    change.textContent = "更换人物";
    change.disabled = personReassignmentBusyMentionId !== null;
    change.addEventListener("click", async () => {
      if (!await guardPersonCardNavigation()) return;
      const drafts = personReassignmentDrafts();
      if (drafts.has(assignment.mention.id)) drafts.delete(assignment.mention.id);
      else {
        drafts.set(assignment.mention.id, {
          mode: "existing_person",
          targetPersonId: management.available_people?.[0]?.id || "",
          canonicalName: "",
          reason: "这条经历中的人物对应错误",
        });
      }
      renderSelectedPersonDetail();
    });
    row.append(summary, change);
    const draft = personReassignmentDrafts().get(assignment.mention.id);
    if (draft) {
      row.classList.add("is-editing");
      row.append(createPersonReassignmentEditor(person, assignment, management, draft));
    }
    section.append(row);
  });
  return section;
}

function createPersonReassignmentEditor(person, assignment, management, draft) {
  const editor = document.createElement("div");
  editor.className = "person-reassignment-editor";
  editor.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && event.target?.tagName === "INPUT") {
      event.preventDefault();
    }
  });
  const isBusy = personReassignmentBusyMentionId !== null;
  let confirmButton = null;
  const syncSubmitState = () => {
    if (!confirmButton) return;
    confirmButton.disabled = isBusy
      || (draft.mode === "existing_person" && !draft.targetPersonId)
      || (draft.mode === "new_person" && !String(draft.canonicalName || "").trim());
  };
  const mode = document.createElement("div");
  mode.className = "person-reassignment-mode";
  mode.setAttribute("role", "group");
  mode.setAttribute("aria-label", "更换人物方式");
  [["existing_person", "已有人物"], ["new_person", "新建人物"]].forEach(([value, label]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "person-reassignment-mode-button";
    button.classList.toggle("active", draft.mode === value);
    button.setAttribute("aria-pressed", String(draft.mode === value));
    button.textContent = label;
    button.disabled = isBusy;
    button.addEventListener("click", () => {
      draft.mode = value;
      renderSelectedPersonDetail();
    });
    mode.append(button);
  });
  editor.append(mode);

  if (draft.mode === "existing_person") {
    const label = document.createElement("label");
    label.textContent = "改为";
    const select = document.createElement("select");
    select.className = "person-reassignment-target";
    select.disabled = isBusy;
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "选择正确人物";
    select.append(placeholder);
    (management.available_people || []).forEach((candidate) => {
      const option = document.createElement("option");
      option.value = candidate.id;
      const aliases = (candidate.aliases || []).filter((item) => item !== candidate.canonical_name);
      const context = [
        relationshipLabel(candidate.relationship_type),
        aliases.length ? `别名 ${aliases.slice(0, 2).join("、")}` : null,
        `${candidate.event_count || 0} 条经历`,
      ].filter(Boolean).join(" · ");
      option.textContent = `${candidate.canonical_name || "未命名人物"} · ${context}`;
      option.selected = draft.targetPersonId === candidate.id;
      select.append(option);
    });
    select.addEventListener("change", () => {
      draft.targetPersonId = select.value;
      syncSubmitState();
    });
    label.append(select);
    editor.append(label);
  } else {
    const label = document.createElement("label");
    label.textContent = "新人物名称";
    const input = document.createElement("input");
    input.type = "text";
    input.maxLength = 120;
    input.placeholder = "只确认身份，之后再决定是否创建资料卡";
    input.value = draft.canonicalName || "";
    input.disabled = isBusy;
    input.addEventListener("input", () => {
      draft.canonicalName = input.value;
      syncSubmitState();
    });
    label.append(input);
    editor.append(label);
  }

  const reasonLabel = document.createElement("label");
  reasonLabel.textContent = "更换原因";
  const reason = document.createElement("input");
  reason.type = "text";
  reason.maxLength = 500;
  reason.value = draft.reason || "";
  reason.disabled = isBusy;
  reason.addEventListener("input", () => { draft.reason = reason.value; });
  reasonLabel.append(reason);
  editor.append(reasonLabel);

  const actions = document.createElement("div");
  actions.className = "person-reassignment-actions";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "secondary-button";
  cancel.textContent = "取消";
  cancel.disabled = isBusy;
  cancel.addEventListener("click", () => {
    personReassignmentDrafts().delete(assignment.mention.id);
    renderSelectedPersonDetail();
  });
  confirmButton = document.createElement("button");
  confirmButton.type = "button";
  confirmButton.className = "primary-button";
  confirmButton.textContent = personReassignmentBusyMentionId === assignment.mention.id
    ? "更换中…"
    : "确认更换";
  syncSubmitState();
  confirmButton.addEventListener("click", () => submitPersonReassignment(person, assignment, management, draft));
  actions.append(cancel, confirmButton);
  editor.append(actions);
  return editor;
}

async function submitPersonReassignment(person, assignment, management, draft) {
  if (personReassignmentBusyMentionId !== null) return;
  const target = (management.available_people || []).find(
    (item) => item.id === draft.targetPersonId,
  );
  if (draft.mode === "existing_person" && !target) {
    showToast("请选择正确人物");
    return;
  }
  const canonicalName = String(draft.canonicalName || "").trim();
  if (draft.mode === "new_person" && !canonicalName) {
    showToast("请填写新人物名称");
    return;
  }
  personReassignmentBusyMentionId = assignment.mention.id;
  renderSelectedPersonDetail();
  const body = {
    user_id: USER_ID,
    store_id: workbenchSession.storeId,
    command_id: newClientCommandId("person-mention-reassign"),
    event_id: assignment.event.id,
    current_person_id: person.id,
    expected_mention_revision: assignment.mention.revision,
    expected_identity_event_version: assignment.mention.identity_event_version,
    expected_event_revision: assignment.event.revision,
    expected_current_person_revision: assignment.current_person.revision,
    target_mode: draft.mode,
    reason: String(draft.reason || "").trim() || "这条经历中的人物对应错误",
  };
  if (draft.mode === "existing_person") {
    body.target_person_id = target.id;
    body.expected_target_person_revision = target.revision;
  } else {
    body.canonical_name = canonicalName;
  }
  try {
    let result;
    try {
      result = await api(
        `/api/person-mentions/${encodeURIComponent(assignment.mention.id)}/reassign`,
        { method: "POST", body: JSON.stringify(body) },
      );
    } catch (error) {
      if (error.code === "revision_conflict") {
        let latest = null;
        try {
          latest = await loadPersonManagement(person.id, { force: true, render: false });
        } catch {
          // The detail renderer already exposes the retryable management error.
        }
        showToast(latest
          ? "这条人物归属刚刚发生变化，已保留你的选择并读取最新状态"
          : "这条人物归属刚刚发生变化，已保留你的选择，但最新状态读取失败，请重试");
        renderSelectedPersonDetail();
      } else {
        showApiError(error);
      }
      return;
    }

    personReassignmentDrafts().delete(assignment.mention.id);
    selectedPersonId = result.new_person.id;
    selectedPersonDraftId = null;
    personManagementData = null;
    const refreshResult = await refreshPeopleAfterWrite({ personId: selectedPersonId });
    const refreshFailed = !refreshResult.ok;
    showToast(refreshFailed
      ? `${result.message || "已更换这条经历对应的人物"}；更换已保存，但最新列表读取失败，请稍后重试`
      : result.message || "已更换这条经历对应的人物");
    renderGraph();
  } finally {
    personReassignmentBusyMentionId = null;
    if (graphFilter === "people" && personReviewTab === "people" && selectedPersonId) {
      renderSelectedPersonDetail();
    }
  }
}

function createPersonCorrectionHistory(management) {
  const section = document.createElement("section");
  section.className = "person-correction-history";
  const title = document.createElement("strong");
  const history = management?.history || [];
  title.textContent = `人物更换历史 ${history.length}`;
  section.append(title);
  if (!history.length) {
    const empty = document.createElement("p");
    empty.textContent = "还没有人物更换记录。";
    section.append(empty);
    return section;
  }
  history.forEach((item) => {
    const row = document.createElement("div");
    row.className = "person-correction-history-row";
    const change = document.createElement("span");
    change.textContent = `${item.old_person?.canonical_name || "未命名人物"} → ${item.new_person?.canonical_name || "未命名人物"}`;
    const meta = document.createElement("small");
    meta.textContent = `${item.event?.title || "未命名事件"} · ${formatDate(item.created_at)} · ${item.reason || "用户纠正"}`;
    row.append(change, meta);
    section.append(row);
  });
  return section;
}

function personRoleAssignmentsFromCheckbox(checkbox) {
  let preserved = [];
  try {
    const parsed = JSON.parse(checkbox.dataset.roleAssignments || "[]");
    if (Array.isArray(parsed)) preserved = parsed;
  } catch (error) {
    preserved = [];
  }
  if (preserved.length) {
    return preserved.map((item) => ({ ...item, role_label: checkbox.value }));
  }
  return [{
    role_label: checkbox.value,
    role_status: checkbox.dataset.roleStatus || "current",
  }];
}

function createPersonMergeHistory(management) {
  const section = document.createElement("section");
  section.className = "person-merge-history";
  const title = document.createElement("strong");
  const history = management?.merge_history || [];
  title.textContent = `人物合并历史 ${history.length}`;
  section.append(title);
  if (!history.length) {
    const empty = document.createElement("p");
    empty.textContent = "还没有人物合并记录。";
    section.append(empty);
    return section;
  }
  history.forEach((item) => {
    const row = document.createElement("div");
    row.className = "person-merge-history-row";
    const change = document.createElement("span");
    change.textContent = `${item.merged_person?.canonical_name || "未命名人物"} → ${item.survivor?.canonical_name || "未命名人物"}`;
    const meta = document.createElement("small");
    const eventCount = item.affected?.event_ids?.length || 0;
    meta.textContent = `${formatDate(item.created_at)} · ${eventCount} 条相关经历 · ${item.reason || "用户确认合并"}`;
    row.append(change, meta);
    section.append(row);
  });
  return section;
}

function resetPersonMergeState() {
  workbenchSession.invalidateIdentityMergeRequests();
  personMergeDraft = null;
  personMergePreviewBusy = false;
  personMergeCommitBusy = false;
  personMergeConflict = null;
}

function createPersonMergePanel(person, management) {
  const section = document.createElement("section");
  section.className = "person-merge-panel";
  const details = document.createElement("details");
  details.open = personMergeDraft?.personId === person.id;
  const summary = document.createElement("summary");
  summary.textContent = "更多操作";
  details.append(summary);
  const body = document.createElement("div");
  body.className = "person-merge-panel-body";
  details.append(body);
  section.append(details);

  const managementError = personManagementErrorPersonId === person.id
    ? personManagementError
    : null;
  if (!management) {
    const state = document.createElement("p");
    state.className = "person-management-state";
    state.textContent = managementError
      ? "人物管理信息读取失败，暂时不能合并。"
      : "正在读取可合并人物…";
    body.append(state);
    return section;
  }

  const available = management.available_people || [];
  const draft = personMergeDraft?.personId === person.id ? personMergeDraft : null;
  if (!draft) {
    const copy = document.createElement("p");
    copy.textContent = available.length
      ? "确认两个记录属于同一个人时，可先查看身份、经历和资料卡差异，再一次保存。"
      : "当前没有其他可合并的活跃人物。";
    const start = document.createElement("button");
    start.type = "button";
    start.className = "secondary-button";
    start.textContent = "与另一个人物合并";
    start.disabled = !available.length;
    start.addEventListener("click", async () => {
      if (!await guardPersonCardNavigation()) return;
      const target = available[0];
      personMergeDraft = {
        personId: person.id,
        targetPersonId: target?.id || "",
        survivorPersonId: person.id,
        reason: "用户确认这两个记录是同一个人",
        step: "select",
        preview: null,
        card: null,
        commandId: newClientCommandId("person-merge"),
        dirty: false,
        error: null,
      };
      personMergeConflict = null;
      renderSelectedPersonDetail();
    });
    body.append(copy, start);
    return section;
  }

  if (draft.step === "review" && draft.preview) {
    body.append(createPersonMergeReview(person, management, draft));
  } else {
    body.append(createPersonMergeSelection(person, management, draft));
  }
  return section;
}

function createPersonMergeSelection(person, management, draft) {
  const editor = document.createElement("div");
  editor.className = "person-merge-selection";
  const heading = document.createElement("strong");
  heading.textContent = "选择另一个人物和保留身份";
  const help = document.createElement("p");
  help.textContent = "首版一次合并两个人物。保留身份决定合并后继续使用哪个人物记录，不会自动删除另一边的历史。";
  editor.append(heading, help);

  const targetLabel = document.createElement("label");
  targetLabel.textContent = "另一个人物";
  const targetSelect = document.createElement("select");
  targetSelect.className = "person-merge-target";
  (management.available_people || []).forEach((candidate) => {
    const option = document.createElement("option");
    option.value = candidate.id;
    option.selected = draft.targetPersonId === candidate.id;
    option.textContent = `${candidate.canonical_name || "未命名人物"} · ${relationshipLabel(candidate.relationship_type)} · ${candidate.event_count || 0} 条经历`;
    targetSelect.append(option);
  });
  targetSelect.disabled = personMergePreviewBusy || personMergeCommitBusy;
  targetSelect.addEventListener("change", () => {
    draft.targetPersonId = targetSelect.value;
    draft.survivorPersonId = person.id;
    draft.preview = null;
    draft.card = null;
    draft.commandId = newClientCommandId("person-merge");
    draft.dirty = true;
    draft.error = null;
    personMergeConflict = null;
    renderSelectedPersonDetail();
  });
  targetLabel.append(targetSelect);
  editor.append(targetLabel);

  const target = (management.available_people || []).find(
    (item) => item.id === draft.targetPersonId,
  );
  const survivorGroup = document.createElement("div");
  survivorGroup.className = "person-merge-survivor-group";
  const survivorLabel = document.createElement("span");
  survivorLabel.textContent = "合并后保留";
  const survivorChoice = document.createElement("div");
  survivorChoice.className = "person-merge-survivor-choice";
  survivorChoice.setAttribute("role", "group");
  survivorChoice.setAttribute("aria-label", "选择合并后保留的人物");
  [
    [person.id, person.canonical_name || "当前人物"],
    [target?.id || "", target?.canonical_name || "另一个人物"],
  ].forEach(([id, label]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.className = "person-merge-survivor-button";
    button.classList.toggle("active", draft.survivorPersonId === id);
    button.setAttribute("aria-pressed", String(draft.survivorPersonId === id));
    button.disabled = !id || personMergePreviewBusy || personMergeCommitBusy;
    button.addEventListener("click", () => {
      draft.survivorPersonId = id;
      draft.preview = null;
      draft.card = null;
      draft.commandId = newClientCommandId("person-merge");
      draft.dirty = true;
      draft.error = null;
      personMergeConflict = null;
      renderSelectedPersonDetail();
    });
    survivorChoice.append(button);
  });
  survivorGroup.append(survivorLabel, survivorChoice);
  editor.append(survivorGroup);

  const reasonLabel = document.createElement("label");
  reasonLabel.textContent = "合并原因";
  const reason = document.createElement("input");
  reason.type = "text";
  reason.maxLength = 500;
  reason.value = draft.reason || "";
  reason.disabled = personMergePreviewBusy || personMergeCommitBusy;
  reason.addEventListener("input", () => {
    draft.reason = reason.value;
    draft.dirty = true;
    draft.error = null;
  });
  reasonLabel.append(reason);
  editor.append(reasonLabel);
  if (draft.error) {
    const error = document.createElement("p");
    error.className = "person-merge-error";
    error.textContent = draft.error;
    editor.append(error);
  }

  const actions = document.createElement("div");
  actions.className = "person-merge-actions";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "text-button";
  cancel.textContent = "取消";
  cancel.disabled = personMergePreviewBusy || personMergeCommitBusy;
  cancel.addEventListener("click", () => {
    resetPersonMergeState();
    renderSelectedPersonDetail();
  });
  const preview = document.createElement("button");
  preview.type = "button";
  preview.className = "primary-button";
  preview.textContent = personMergePreviewBusy ? "读取差异中…" : "查看合并差异";
  preview.disabled = !target || personMergePreviewBusy || personMergeCommitBusy;
  preview.addEventListener("click", () => requestPersonMergePreview(person, management, draft));
  actions.append(cancel, preview);
  editor.append(actions);
  return editor;
}

async function requestPersonMergePreview(person, management, draft) {
  if (personMergePreviewBusy || personMergeCommitBusy) return;
  const target = (management.available_people || []).find(
    (item) => item.id === draft.targetPersonId,
  );
  if (!target) {
    draft.error = "请选择另一个人物";
    renderSelectedPersonDetail();
    return;
  }
  const requestToken = workbenchSession.beginIdentityMergeRequest(person.id, target.id);
  personMergePreviewBusy = true;
  draft.error = null;
  renderSelectedPersonDetail();
  try {
    const result = await api("/api/people/merge-preview", {
      method: "POST",
      body: JSON.stringify({
        user_id: USER_ID,
        store_id: workbenchSession.storeId,
        left_person_id: person.id,
        right_person_id: target.id,
        survivor_person_id: draft.survivorPersonId,
      }),
    });
    if (!workbenchSession.isCurrentIdentityMergeRequest(
      requestToken,
      selectedPersonId,
      draft.targetPersonId,
    )) return;
    draft.preview = result;
    draft.card = result.card?.default
      ? JSON.parse(JSON.stringify(result.card.default))
      : null;
    draft.step = "review";
    draft.commandId = newClientCommandId("person-merge");
    draft.dirty = true;
    personMergeConflict = null;
  } catch (error) {
    if (workbenchSession.isCurrentIdentityMergeRequest(
      requestToken,
      selectedPersonId,
      draft.targetPersonId,
    )) {
      draft.error = error.message || "合并差异读取失败";
      showApiError(error);
    }
  } finally {
    if (workbenchSession.isCurrentIdentityMergeRequest(
      requestToken,
      selectedPersonId,
      draft.targetPersonId,
    )) {
      personMergePreviewBusy = false;
      renderSelectedPersonDetail();
    }
  }
}

function createPersonMergeReview(person, management, draft) {
  const review = document.createElement("div");
  review.className = "person-merge-review";
  const preview = draft.preview;
  const heading = document.createElement("strong");
  heading.textContent = "核对合并差异";
  const help = document.createElement("p");
  help.textContent = "身份、经历和候选投影会一起迁移；资料卡以你下面最终提交的内容为准。";
  review.append(heading, help);

  const identityGrid = document.createElement("div");
  identityGrid.className = "person-merge-identity-grid";
  [
    ["左侧记录", preview.people.left, preview.counts.left_event_count],
    ["右侧记录", preview.people.right, preview.counts.right_event_count],
  ].forEach(([label, value, eventCount]) => {
    const column = document.createElement("section");
    const labelNode = document.createElement("small");
    labelNode.textContent = label;
    const name = document.createElement("strong");
    name.textContent = value.canonical_name || "未命名人物";
    const meta = document.createElement("span");
    const aliases = (value.aliases || []).join("、") || "无资料卡别名";
    meta.textContent = `${personCardStateShortLabel(value.card_state)} · ${eventCount || 0} 条经历 · ${aliases}`;
    const retained = document.createElement("em");
    retained.textContent = value.id === preview.survivor_person_id ? "合并后保留" : "并入保留人物";
    column.append(labelNode, name, meta, retained);
    identityGrid.append(column);
  });
  review.append(identityGrid);

  const counts = document.createElement("p");
  counts.className = "person-merge-counts";
  counts.textContent = `共同经历 ${preview.counts.shared_event_count || 0} 条 · 迁移人物提及 ${preview.counts.mentions_to_move || 0} 条 · 更新待处理候选 ${preview.counts.candidates_to_redirect || 0} 条`;
  review.append(counts);
  review.append(createPersonMergeEventOverview(preview));

  const diffTitle = document.createElement("strong");
  diffTitle.textContent = "资料卡逐字段差异";
  const diffGrid = document.createElement("div");
  diffGrid.className = "person-merge-diff-grid";
  (preview.card?.fields || []).forEach((field) => {
    const row = document.createElement("div");
    row.className = "person-merge-diff-row";
    row.classList.toggle("is-same", field.same);
    const label = document.createElement("strong");
    label.textContent = personMergeFieldLabel(field.field);
    const left = document.createElement("span");
    left.dataset.side = "left";
    left.textContent = personMergeFieldValue(field.field, field.left);
    const right = document.createElement("span");
    right.dataset.side = "right";
    right.textContent = personMergeFieldValue(field.field, field.right);
    const selected = document.createElement("span");
    selected.dataset.side = "default";
    selected.textContent = `默认：${personMergeFieldValue(field.field, field.default)}`;
    row.append(label, left, right, selected);
    diffGrid.append(row);
  });
  review.append(diffTitle, diffGrid);

  if (preview.card?.mode === "present") {
    const cardTitle = document.createElement("strong");
    cardTitle.textContent = "合并后的最终资料卡";
    const editor = createPersonMergeCardEditor(draft);
    review.append(cardTitle, editor);
  } else {
    const noCard = document.createElement("p");
    noCard.className = "person-merge-no-card";
    noCard.textContent = "两边都没有用户保存的资料卡。本次只合并身份和关联记录，不会自动创建资料卡。";
    review.append(noCard);
  }

  if (personMergeConflict) {
    const conflict = document.createElement("section");
    conflict.className = "person-merge-conflict";
    const title = document.createElement("strong");
    title.textContent = "人物记录刚刚被其他操作更新";
    const copy = document.createElement("p");
    copy.textContent = "系统保留了你的最终资料卡草稿，并已载入最新身份与经历差异。请重新核对后再次确认。";
    conflict.append(title, copy);
    review.append(conflict);
  }
  if (draft.error) {
    const error = document.createElement("p");
    error.className = "person-merge-error";
    error.textContent = draft.error;
    review.append(error);
  }

  const actions = document.createElement("div");
  actions.className = "person-merge-actions";
  const back = document.createElement("button");
  back.type = "button";
  back.className = "secondary-button";
  back.textContent = "返回选择";
  back.disabled = personMergeCommitBusy;
  back.addEventListener("click", () => {
    draft.step = "select";
    draft.preview = null;
    draft.card = null;
    draft.commandId = newClientCommandId("person-merge");
    draft.dirty = true;
    draft.error = null;
    personMergeConflict = null;
    renderSelectedPersonDetail();
  });
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "text-button";
  cancel.textContent = "取消";
  cancel.disabled = personMergeCommitBusy;
  cancel.addEventListener("click", () => {
    resetPersonMergeState();
    renderSelectedPersonDetail();
  });
  const confirm = document.createElement("button");
  confirm.type = "button";
  confirm.className = "primary-button";
  confirm.textContent = personMergeCommitBusy ? "合并中…" : "确认合并并保存";
  confirm.disabled = personMergeCommitBusy;
  confirm.addEventListener("click", () => submitPersonMerge(person, management, draft));
  actions.append(back, cancel, confirm);
  review.append(actions);
  if (personMergeCommitBusy) {
    review.querySelectorAll("input, select, textarea, button").forEach((control) => {
      control.disabled = true;
    });
  }
  return review;
}

function createPersonMergeEventOverview(preview) {
  const overview = document.createElement("div");
  overview.className = "person-merge-event-overview";
  [
    ["左侧关联经历", preview.events?.left || []],
    ["右侧关联经历", preview.events?.right || []],
    ["共同经历", preview.events?.shared || []],
  ].forEach(([label, events]) => {
    const group = document.createElement("section");
    const heading = document.createElement("strong");
    heading.textContent = `${label} ${events.length}`;
    group.append(heading);
    if (!events.length) {
      const empty = document.createElement("p");
      empty.textContent = "暂无";
      group.append(empty);
    } else {
      const list = document.createElement("ul");
      events.forEach((event) => {
        const item = document.createElement("li");
        const title = document.createElement("span");
        title.textContent = event.title || "未命名事件";
        const meta = document.createElement("small");
        meta.textContent = event.occurred_at ? formatDate(event.occurred_at) : "时间未记录";
        item.append(title, meta);
        list.append(item);
      });
      group.append(list);
    }
    overview.append(group);
  });
  return overview;
}

function createPersonMergeCardEditor(draft) {
  const editor = document.createElement("div");
  editor.className = "person-merge-card-editor";
  const card = draft.card || {};
  const name = textInput("canonical_name", card.canonical_name || "", "人物名称");
  const aliases = textInput("aliases", (card.aliases || []).join("、"), "别名 / 其他称呼");
  const relationship = relationshipSelect(card.relationship_type, { allowEmpty: true });
  const roles = createPersonRoleTagCheckboxes(card.role_tags || []);
  const customTags = textInput("custom_tags", (card.custom_tags || []).join("、"), "自定义标签");
  const closeness = createPersonClosenessSelect(card.closeness);
  const impact = document.createElement("textarea");
  impact.name = "impact_notes";
  impact.maxLength = 1200;
  impact.value = card.impact_notes || "";
  editor.append(
    createDraftField("人物名称", name),
    createDraftField("别名 / 其他称呼", aliases),
    createDraftField("关系", relationship),
    roles,
    createDraftField("自定义标签", customTags),
    createDraftField("亲疏程度", closeness),
    createDraftField("影响说明", impact),
  );
  const update = () => {
    personMergeDraft.card = personCardPayloadFromMergeEditor(editor);
    personMergeDraft.dirty = true;
    personMergeDraft.error = null;
    personMergeConflict = null;
  };
  editor.addEventListener("input", update);
  editor.addEventListener("change", update);
  return editor;
}

function personCardPayloadFromMergeEditor(editor) {
  const closeness = $("[name='closeness']", editor)?.value || "";
  return {
    canonical_name: $("[name='canonical_name']", editor)?.value || "",
    aliases: splitAliases($("[name='aliases']", editor)?.value || ""),
    relationship_type: $("[name='relationship_type']", editor)?.value || null,
    role_tags: $$(`[name='role_tags']:checked`, editor)
      .flatMap(personRoleAssignmentsFromCheckbox),
    custom_tags: splitAliases($("[name='custom_tags']", editor)?.value || ""),
    closeness: closeness ? Number(closeness) : null,
    impact_notes: $("[name='impact_notes']", editor)?.value || "",
  };
}

function personCardStateShortLabel(state) {
  return {
    present: "已有资料卡",
    absent: "没有资料卡",
    legacy_unknown: "历史资料待整理",
  }[state] || "资料卡状态未知";
}

function personMergeFieldLabel(field) {
  return {
    canonical_name: "人物名称",
    aliases: "别名",
    relationship_type: "关系",
    role_tags: "角色标签",
    custom_tags: "自定义标签",
    closeness: "亲疏程度",
    impact_notes: "影响说明",
  }[field] || field;
}

function personMergeFieldValue(field, value) {
  if (value == null || value === "") return "未设置";
  if (field === "relationship_type") return relationshipLabel(value);
  if (field === "closeness") return closenessLabel(value);
  if (field === "role_tags") {
    return value.length
      ? value.map(personMergeRoleValue).join("；")
      : "未设置";
  }
  if (Array.isArray(value)) return value.join("、") || "未设置";
  return String(value);
}

function personMergeRoleValue(raw) {
  if (typeof raw === "string") return personRoleLabel(raw);
  const item = raw || {};
  const parts = [personRoleLabel(item.role_label)];
  if (item.custom_label) parts.push(`说明：${item.custom_label}`);
  if (item.role_status && item.role_status !== "current") {
    parts.push(`状态：${{
      former: "曾经",
      intermittent: "间歇",
      historical: "历史",
      unknown: "未知",
    }[item.role_status] || item.role_status}`);
  }
  if (item.valid_from || item.valid_to) {
    const start = item.valid_from
      ? formatDate(item.valid_from, { dateOnly: true })
      : "未记录";
    parts.push(item.valid_to
      ? `时间：${start} 至 ${formatDate(item.valid_to, { dateOnly: true })}`
      : `时间：${start} 起`);
  }
  return parts.join(" · ");
}

async function submitPersonMerge(person, management, draft) {
  if (personMergeCommitBusy || !draft.preview) return;
  if (draft.preview.card?.mode === "present") {
    const name = String(draft.card?.canonical_name || "").trim();
    if (!name) {
      draft.error = "请填写合并后的最终人物名称";
      renderSelectedPersonDetail();
      return;
    }
  }
  const preview = draft.preview;
  const survivor = preview.people.left.id === preview.survivor_person_id
    ? preview.people.left
    : preview.people.right;
  const merged = preview.people.left.id === preview.merged_person_id
    ? preview.people.left
    : preview.people.right;
  const body = {
    user_id: USER_ID,
    store_id: workbenchSession.storeId,
    command_id: draft.commandId,
    survivor_person_id: preview.survivor_person_id,
    merged_person_id: preview.merged_person_id,
    expected_survivor_revision: survivor.revision,
    expected_merged_revision: merged.revision,
    expected_survivor_card_revision: Number(survivor.card_revision || 0),
    expected_merged_card_revision: Number(merged.card_revision || 0),
    card_mode: preview.card.mode,
    card: preview.card.mode === "present" ? personMergeDraft.card : null,
    reason: String(draft.reason || "").trim() || "用户确认这两个记录是同一个人",
  };
  personMergeCommitBusy = true;
  draft.error = null;
  renderSelectedPersonDetail();
  try {
    const result = await api("/api/people/merge", {
      method: "POST",
      body: JSON.stringify(body),
    });
    const survivorId = result.survivor.id;
    resetPersonMergeState();
    selectedPersonId = survivorId;
    selectedPersonDraftId = null;
    personManagementData = null;
    const refreshResult = await refreshPeopleAfterWrite({ personId: survivorId });
    const refreshFailed = !refreshResult.ok;
    showToast(refreshFailed
      ? "人物已合并，相关理解需要用户主动更新；最新列表读取失败，请稍后重试"
      : result.message || "人物已合并，相关理解需要用户主动更新");
    renderGraph();
  } catch (error) {
    if (error.code === "revision_conflict" && error.payload?.details?.latest) {
      draft.preview = error.payload.details.latest;
      draft.step = "review";
      draft.dirty = true;
      personMergeConflict = error.payload.details;
      showToast("人物记录已更新，已保留你的资料卡草稿并载入最新差异");
    } else {
      draft.error = error.message || "人物合并失败";
      showApiError(error);
    }
  } finally {
    if (personMergeCommitBusy) {
      personMergeCommitBusy = false;
      if (selectedPersonId === person.id || selectedPersonId === draft.targetPersonId) {
        renderSelectedPersonDetail();
      }
    }
  }
}

function personPayloadFromForm(form) {
  const closenessValue = $("[name='closeness']", form)?.value || "";
  const roleDate=value=>value?`${value}T00:00:00+08:00`:null;
  const preferredRole=$("[name='primary_role_label']",form)?.value;
  const roles=$$(`[name='role_tags']:checked`, form).map((item) => ({
    role_label: item.value,
    role_status: form.querySelector(`[data-role-status="${CSS.escape(item.value)}"]`)?.value || "current",
    valid_from: roleDate(form.querySelector(`[data-role-from="${CSS.escape(item.value)}"]`)?.value),
    valid_to: roleDate(form.querySelector(`[data-role-to="${CSS.escape(item.value)}"]`)?.value),
    custom_label: form.querySelector(`[data-role-custom="${CSS.escape(item.value)}"]`)?.value.trim() || null,
  }));
  if(preferredRole&&!roles.some(role=>role.role_label===preferredRole))roles.unshift({role_label:preferredRole,role_status:"current",valid_from:null,valid_to:null,custom_label:null});
  if(preferredRole)roles.sort((a,b)=>Number(b.role_label===preferredRole)-Number(a.role_label===preferredRole));
  return {
    canonical_name: $("[name='canonical_name']", form)?.value || "",
    aliases: splitAliases($("[name='aliases']", form).value),
    relationship_type: $("[name='relationship_type']", form)?.value || null,
    role_tags: roles,
    custom_tags: splitAliases($("[name='custom_tags']", form)?.value || ""),
    closeness: closenessValue ? Number(closenessValue) : null,
    emotional_tones: splitAliases($("[name='emotional_tones']", form)?.value || ""),
    influence_domains: splitAliases($("[name='influence_domains']", form)?.value || ""),
    profile_effects: $$(".person-profile-effect-row", form).filter(row=>$("[data-profile-effect]",row)?.value.trim()).map(row=>({
      section: $("[data-profile-section]",row).value,
      effect: $("[data-profile-effect]",row).value.trim(),
      note: $("[data-profile-note]",row).value.trim(),
    })),
    impact_notes: $("[name='impact_notes']", form)?.value || "",
  };
}

function createPersonDraftRow(person) {
  const row = document.createElement("article");
  row.className = "person-draft-row";
  row.dataset.draftId = person.draft_id;
  row.dataset.draftKind = person.draft_kind || "new";
  row.dataset.candidateEventIds = JSON.stringify(person.candidate_event_ids || person.event_ids || []);

  const header = document.createElement("header");
  header.className = "person-draft-card-header";
  const mark = document.createElement("span");
  mark.className = "person-initial";
  mark.textContent = (person.canonical_name || "?").trim().slice(0, 1).toUpperCase();
  const headerCopy = document.createElement("div");
  const title = document.createElement("strong");
  title.textContent = person.canonical_name || "人物候选";
  const eventCount = (person.event_ids || []).length;
  const subtitle = document.createElement("span");
  subtitle.textContent = `${eventCount} 条事件线索`;
  headerCopy.append(title, subtitle);
  const relationBadge = document.createElement("span");
  relationBadge.className = "relationship-badge ui-badge";
  relationBadge.dataset.variant = "info";
  relationBadge.textContent = relationshipLabel(person.relationship_type);
  header.append(mark, headerCopy, relationBadge);

  const name = document.createElement("input");
  name.name = "canonical_name";
  name.maxLength = 120;
  name.value = person.canonical_name || "";
  name.placeholder = "姓名";
  const aliases = document.createElement("input");
  aliases.name = "aliases";
  aliases.maxLength = 800;
  aliases.value = (person.aliases || []).join("、");
  aliases.placeholder = "昵称、简称、OCR 识别成的名字";
  const relationship = document.createElement("select");
  relationship.name = "relationship_type";
  relationshipOptions().forEach(([value, label]) => {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    option.selected = person.relationship_type === value;
    relationship.append(option);
  });
  const mergeTarget = document.createElement("select");
  mergeTarget.name = "merge_target_id";
  const blank = document.createElement("option");
  blank.value = "";
  blank.textContent = person.draft_kind === "ambiguous" ? "明确保存为同名新人物" : "保存为新人物";
  mergeTarget.append(blank);
  const allowedTargets = new Set(person.possible_person_ids || []);
  (dashboard.people || []).forEach((existing) => {
    if (person.draft_kind === "ambiguous" && allowedTargets.size && !allowedTargets.has(existing.id)) return;
    const option = document.createElement("option");
    option.value = existing.id;
    option.textContent = existing.canonical_name || (existing.aliases || [])[0] || existing.id;
    option.selected = person.merge_target_id === existing.id;
    mergeTarget.append(option);
  });
  const fields = document.createElement("div");
  fields.className = "person-draft-fields";
  fields.append(
    createDraftField("人物名称", name),
    createDraftField("别名 / 其他称呼", aliases, "wide"),
    createDraftField("关系", relationship),
    createDraftField("保存方式", mergeTarget),
  );

  const eventSection = document.createElement("section");
  eventSection.className = "person-event-section";
  const eventHeading = document.createElement("div");
  eventHeading.className = "person-event-heading";
  const eventTitle = document.createElement("strong");
  eventTitle.textContent = "参与事件";
  const eventMeta = document.createElement("span");
  eventMeta.textContent = eventCount ? `已选 ${eventCount} 条` : "未选择";
  eventHeading.append(eventTitle, eventMeta);
  const events = document.createElement("div");
  events.className = "person-event-list";
  const candidateEventIds = new Set(person.candidate_event_ids || person.event_ids || []);
  const candidateEvents = (personDraft.events || []).filter((event) => candidateEventIds.has(event.id));
  const updateSelectedEventCount = () => {
    const selectedCount = $$('[name="event_ids"]:checked', events).length;
    eventMeta.textContent = selectedCount ? `已选 ${selectedCount} 条` : "未选择";
  };
  candidateEvents.forEach((event) => {
    const label = document.createElement("label");
    label.className = "person-event-option";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.name = "event_ids";
    checkbox.value = event.id;
    checkbox.checked = (person.event_ids || []).includes(event.id);
    const copy = document.createElement("span");
    copy.className = "person-event-copy";
    const eventName = document.createElement("strong");
    eventName.textContent = event.title || event.summary || "未命名事件";
    const eventDate = document.createElement("span");
    eventDate.textContent = event.occurred_at ? formatDate(event.occurred_at) : "未标注时间";
    copy.append(eventName, eventDate);
    label.append(checkbox, copy);
    events.append(label);
  });
  events.addEventListener("change", updateSelectedEventCount);
  updateSelectedEventCount();
  eventSection.append(eventHeading, events);
  row.append(header, fields, eventSection);
  const markDraftDirty = () => { personDraftDirty = true; };
  row.addEventListener("input", markDraftDirty);
  row.addEventListener("change", markDraftDirty);
  return row;
}

function createDraftField(labelText, control, modifier = "") {
  const label = document.createElement("label");
  label.className = `person-draft-field ${modifier}`.trim();
  const text = document.createElement("span");
  text.textContent = labelText;
  label.append(text, control);
  return label;
}

function draftPayloadFromRow(row) {
  const targetPersonId = $("[name='merge_target_id']", row).value || null;
  const acceptedEventIds = $$("[name='event_ids']:checked", row).map((item) => item.value);
  const candidateEventIds = JSON.parse(row.dataset.candidateEventIds || "[]");
  return {
    canonical_name: $("[name='canonical_name']", row).value,
    aliases: splitAliases($("[name='aliases']", row).value),
    relationship_type: $("[name='relationship_type']", row).value,
    action: targetPersonId ? "link" : "create",
    target_person_id: targetPersonId,
    accepted_event_ids: acceptedEventIds,
    rejected_event_ids: candidateEventIds.filter((id) => !acceptedEventIds.includes(id)),
  };
}

async function commitDraftRows(rows) {
  const people = rows.map(draftPayloadFromRow);
  const committedDraftIds = new Set(rows.map((row) => row.dataset.draftId));
  try {
    const result = await api("/api/people/commit", {
      method: "POST",
      body: JSON.stringify({ user_id: USER_ID, people }),
    });
    if (personDraft) {
      personDraft.people = (personDraft.people || [])
        .filter((item) => !committedDraftIds.has(item.draft_id));
      if (!personDraft.people.length) personDraft = null;
    }
    personDraftDirty = false;
    selectedPersonDraftId = personDraft?.people?.[0]?.draft_id || null;
    showToast(result.message || "人物网络已保存");
    await refreshPeopleAfterWrite({ personId: selectedPersonId });
  } catch (error) {
    showToast(error.message);
  }
}

async function commitDraftIgnore(row) {
  try {
    const draftKind = row.dataset.draftKind || "new";
    if (draftKind === "ambiguous" && !$("[name='merge_target_id']", row).value) {
      if (personDraft) {
        personDraft.people = (personDraft.people || []).filter((item) => item.draft_id !== row.dataset.draftId);
      }
      personDraftDirty = false;
      selectedPersonDraftId = null;
      showToast("这条身份问题留到以后处理");
      renderGraph();
      return;
    }
    const base = draftPayloadFromRow(row);
    const payload = draftKind === "new"
      ? { ...base, action: "dismiss_person", target_person_id: null }
      : {
          ...base,
          action: "reject_links",
          accepted_event_ids: [],
          rejected_event_ids: JSON.parse(row.dataset.candidateEventIds || "[]"),
        };
    await api("/api/people/commit", {
      method: "POST",
      body: JSON.stringify({ user_id: USER_ID, people: [payload] }),
    });
    if (personDraft) {
      personDraft.people = (personDraft.people || []).filter((item) => item.draft_id !== row.dataset.draftId);
    }
    personDraftDirty = false;
    selectedPersonDraftId = null;
    showToast(draftKind === "new" ? "以后不再提示这个人" : "这些事件不会关联给该人物");
    await refreshPeopleAfterWrite({ personId: selectedPersonId });
  } catch (error) {
    showToast(error.message);
  }
}

function splitAliases(value) {
  return String(value || "")
    .split(/[、,，\n]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function renderImportResult(result) {
  const panel = $("#import-result");
  panel.hidden = false;
  panel.replaceChildren();
  const title = document.createElement("strong");
  title.textContent = `已导入 ${result.imported_count || 0} 条原始档案`;
  const detail = document.createElement("p");
  const duplicateCopy = result.duplicate_count
    ? `已删除 ${result.duplicate_count} 条重复档案，只保留最早记录。`
    : "没有发现重复档案。";
  const reviewCopy = result.review_required_count
    ? `${result.ready_count || 0} 条可直接提取，${result.review_required_count} 条发现异常，需要先校对。`
    : `${result.ready_count || result.imported_count || 0} 条均可直接进入事件整理，不需要逐条确认原文。`;
  detail.textContent = `${reviewCopy} ${duplicateCopy}`;
  const action = document.createElement("button");
  action.type = "button";
  action.className = "secondary-button";
  action.textContent = "查看原始档案";
  action.addEventListener("click", () => showView("archive"));
  panel.append(title, detail, action);
  renderImportPreview(result.events || []);
}

function renderImportPreview(events) {
  const wrapper = $("#import-preview");
  const list = $("#import-preview-list");
  const count = $("#import-preview-count");
  list.replaceChildren();
  if (!events.length) {
    wrapper.hidden = true;
    return;
  }
  wrapper.hidden = false;
  count.textContent = `${events.length} 条`;
  events.slice(0, 6).forEach((event) => {
    const card = document.createElement("article");
    card.className = "import-preview-card";
    const title = document.createElement("strong");
    title.textContent = event.title || "未命名记录";
    const meta = document.createElement("span");
    meta.className = "import-preview-meta";
    meta.textContent = event.raw_ref || "手动输入";
    const text = document.createElement("p");
    text.textContent = truncate(event.summary || "", 160);
    card.append(title, meta, text);
    list.append(card);
  });
}

function removeExtractionChunksByIds(chunkIds) {
  if (!chunkIds.length) return;
  sourceArchive.removeCompleted(chunkIds);
  renderSourceArchive();
}

function extractionOutcomeValues(sourceOutcomes) {
  return window.SourceArchive.extractionOutcomeValues(sourceOutcomes);
}

function reconciliationSummaryText(summary = {}) {
  const labels = [
    ["unchanged", "保持不变"],
    ["updated", "已更新"],
    ["new", "新增"],
    ["pending_review", "待判断"],
    ["superseded", "被取代"],
    ["ambiguous", "歧义"],
    ["empty", "空结果"],
    ["failed", "失败"],
    ["unprocessed", "未处理"],
  ];
  return labels
    .filter(([key]) => Number(summary[key] || 0) > 0)
    .map(([key, label]) => `${label} ${Number(summary[key] || 0)}`)
    .join(" · ") || "没有需要更新的内容";
}

function retrySourceIdsFromProgress(progress = {}, fallbackIds = []) {
  return window.SourceArchive.retrySourceIdsFromProgress(progress, fallbackIds);
}

function reextractionResultFromRunError(payload = {}, mode = "initial", outboundSummary = null) {
  return window.SourceArchive.reextractionResultFromRunError(payload, {
    mode,
    outboundSummary,
  });
}

function renderReextractionOutcomeList(sourceOutcomes) {
  const list = document.createElement("div");
  list.className = "extraction-detail-list reextraction-outcome-list";
  extractionOutcomeValues(sourceOutcomes).forEach((outcome, index) => {
    const failed = outcome.status === "failed";
    const partial = outcome.status === "partial";
    const details = document.createElement("details");
    details.className = `extraction-detail source-outcome ${failed || partial ? "is-error" : ""}`;
    details.open = index === 0 || failed || partial;
    const summary = document.createElement("summary");
    const title = document.createElement("strong");
    title.textContent = failed
      ? "该档案处理失败"
      : partial
        ? "档案已更新，人物处理待重试"
        : reconciliationSummaryText(outcome.summary || {});
    const meta = document.createElement("small");
    meta.textContent = outcome.error || outcome.message || `档案 ${outcome.source_id || ""}`;
    summary.append(title, meta);
    const body = document.createElement("div");
    body.className = "extraction-detail-body source-outcome-body";
    const copy = document.createElement("p");
    copy.textContent = failed
      ? "已成功档案不受影响；修复冲突后可以只重试这份档案。"
      : partial
        ? "事件更新已经保留，不需要重跑档案；失败的人物任务可在成长图谱的人物页单独重试。"
      : "变化已登记到待更新清单，不会自动重写画像、回答、资源或仿真。";
    const action = document.createElement("button");
    action.type = "button";
    action.className = "secondary-button compact-action";
    action.textContent = "查看档案";
    action.addEventListener("click", () => {
      const archiveId = outcome.navigation?.archive_id || outcome.source_id;
      const eventId = outcome.navigation?.event_ids?.[0] || outcome.event_ids?.[0] || null;
      if (archiveId && eventId) focusArchiveEvent(archiveId, eventId);
      else showView("archive");
    });
    body.append(copy, action);
    details.append(summary, body);
    list.append(details);
  });
  return list;
}

function renderExtractionResult(result) {
  const panel = $("#extraction-result");
  panel.hidden = false;
  panel.replaceChildren();
  lastExtractionOutboundSummary = result.outbound_summary || null;
  renderExtractionOutboundStatus(lastExtractionOutboundSummary, "");

  const results = result.results || [];
  const isReextract = result.mode === "reextract";
  const reconciliationSummary = result.reconciliation_summary || {};
  const eventCount = result.created_event_count || result.created_count || 0;
  const insightCount = result.created_insight_count || 0;
  const answerCount = result.created_answer_count || 0;
  const partial = result.outbound_summary?.status === "partial"
    || result.outbound_summary?.status === "failed"
    || result.operation_status === "partially_succeeded"
    || result.operation_status === "failed"
    || result.progress?.failed_batches?.length
    || result.progress?.unprocessed_batches?.length
    || extractionOutcomeValues(result.source_outcomes).some(
      (item) => item.status && item.status !== "succeeded",
    );
  const personCount = new Set(
    (result.events || []).flatMap((event) => event.fact?.who || []).filter(Boolean),
  ).size;

  const title = document.createElement("strong");
  title.textContent = isReextract
    ? `${partial ? "重新提取未全部完成" : "重新提取完成"}：${reconciliationSummaryText(reconciliationSummary)}`
    : partial
      ? `已完成 ${eventCount} 件事、保存 ${answerCount} 条回答、识别到 ${personCount} 个人物线索、发现 ${insightCount} 个需要判断的问题；部分批次未完成`
      : `整理了 ${eventCount} 件事、保存 ${answerCount} 条回答、识别到 ${personCount} 个人物线索、发现 ${insightCount} 个需要判断的问题`;

  const content = document.createElement("p");
  content.textContent = isReextract
    ? partial
      ? "已成功档案已经保留，失败或未处理档案可单独重试；本次只登记下游影响，不会自动重写其他理解。"
      : "可靠匹配继续沿用原事件身份；不确定结果已进入待判断。本次只登记下游影响，不会自动重写其他理解。"
    : partial
      ? "已完成的批次已经保留，未完成的片段可以单独重试；本次没有把失败批次显示成全部成功。"
      : `本次提取已通过 ${result.provider || "SiliconFlow"} / ${result.model || "configured model"} 完成。事件已进入时间线和图谱，原文支持的回答已保存到“回答记忆”，长期解释会留在“需要你判断”。`;

  panel.append(title, content);

  if (isReextract && extractionOutcomeValues(result.source_outcomes).length) {
    panel.append(renderReextractionOutcomeList(result.source_outcomes));
  } else if (results.length) {
    panel.append(renderExtractionDetailList(results));
  }

  const actions = document.createElement("div");
  actions.className = "extraction-actions";
  const reviewButton = document.createElement("button");
  reviewButton.type = "button";
  reviewButton.className = "primary-button";
  reviewButton.textContent = "去判断候选理解";
  reviewButton.addEventListener("click", () => showView("insights"));
  const archiveButton = document.createElement("button");
  archiveButton.type = "button";
  archiveButton.className = "secondary-button";
  archiveButton.textContent = "查看原始档案";
  archiveButton.addEventListener("click", () => showView("archive"));
  if (!isReextract || Number(reconciliationSummary.pending_review || 0) > 0 || Number(reconciliationSummary.ambiguous || 0) > 0) {
    actions.append(reviewButton);
  }
  actions.append(archiveButton);
  panel.append(actions);
}

function resetExtractionStream(mode = "initial") {
  extractionStreamState = {
    mode,
    status: "running",
    currentChunk: null,
    totalChunks: 0,
    totalSourceChunks: 0,
    completedChunks: 0,
    failedChunks: 0,
    currentChars: 0,
    items: [],
    remainingChunkIds: sourceArchive.getActiveExtractionIds(),
    retryChunkIds: [],
  };
  lastExtractionOutboundSummary = {
    status: "processing",
    processing_mode: dashboard?.runtime_capabilities?.policy?.processing_mode,
    provider: dashboard?.runtime_capabilities?.policy?.provider,
    model: dashboard?.runtime_capabilities?.policy?.model,
  };
  renderExtractionStream();
}

function renderExtractionStream() {
  const panel = $("#extraction-stream");
  if (!panel) return;
  if (!extractionStreamState) {
    panel.hidden = true;
    panel.replaceChildren();
    renderExtractionOutboundStatus();
    return;
  }

  panel.hidden = false;
  panel.replaceChildren();

  const title = document.createElement("strong");
  const actionName = extractionStreamState.mode === "reextract" ? "重新提取" : "提取";
  title.textContent = extractionStreamState.status === "completed"
    ? `${actionName}完成`
    : extractionStreamState.status === "error"
      ? `${actionName}未全部完成`
      : `正在${actionName}`;
  const status = document.createElement("div");
  status.className = "extraction-stream-status";
  const current = extractionStreamState.currentChunk;
  if (extractionStreamState.status === "completed") {
    status.textContent = extractionStreamState.mode === "reextract"
      ? "所有档案已处理，可靠匹配已更新，不确定结果已进入待判断。"
      : "模型已返回完整结果，事件已写入，候选理解已进入需要你判断。";
  } else if (extractionStreamState.status === "error") {
    status.textContent = extractionStreamState.error || "提取过程中发生错误。";
  } else {
    status.textContent = current
      ? `当前片段：${current.chunk_title || current.chunk_raw_ref || "未命名片段"}`
      : "等待模型开始返回";
  }

  const progress = document.createElement("div");
  progress.className = "extraction-stream-progress";
  progress.textContent =
    `已完成 ${extractionStreamState.completedChunks}/${extractionStreamState.totalChunks || 0} 个请求批次` +
    (extractionStreamState.totalSourceChunks ? ` · 共 ${extractionStreamState.totalSourceChunks} 个原始片段` : "") +
    (current ? ` · 当前已接收 ${extractionStreamState.currentChars} 字符` : "");

  panel.append(title, status, progress);
  renderExtractionOutboundStatus(
    lastExtractionOutboundSummary,
    extractionStreamState.status === "running" ? "processing" : "",
  );

  if (extractionStreamState.status === "error" && extractionStreamState.retryChunkIds?.length) {
    const actions = document.createElement("div");
    actions.className = "extraction-actions";
    const retryButton = document.createElement("button");
    retryButton.type = "button";
    retryButton.className = "primary-button";
    retryButton.textContent = `重新发起剩余 ${extractionStreamState.retryChunkIds.length} 个片段`;
    retryButton.addEventListener("click", () => {
      runChunkExtraction(extractionStreamState.retryChunkIds, extractionStreamState.mode);
    });
    actions.append(retryButton);
    panel.append(actions);
  }

  if (extractionStreamState.items.length) {
    const list = document.createElement("div");
    list.className = "extraction-stream-list";
    extractionStreamState.items.slice(-8).forEach((item) => {
      const row = document.createElement("details");
      row.className = "extraction-stream-item";
      row.open = extractionStreamState.status === "completed";
      const summary = document.createElement("summary");
      const rowTitle = document.createElement("strong");
      rowTitle.textContent = item.summaryText || (
        `${item.chunkTitle}${item.batchChunkCount > 1 ? ` · ${item.batchChunkCount} 个片段` : ""}` +
        ` · ${item.eventCount} 条事件 / ${item.answerCount} 条回答 / ${item.insightCount} 条洞察`
      );
      const rowMeta = document.createElement("small");
      rowMeta.textContent = item.labels.length
        ? item.labels.join("；")
        : item.rawRef || "已完成";
      summary.append(rowTitle, rowMeta);
      row.append(summary, renderExtractionDetailBody(item.events || [], item.insights || [], item.answers || []));
      list.append(row);
    });
    panel.append(list);
  }
}

function renderExtractionDetailList(results) {
  const list = document.createElement("div");
  list.className = "extraction-detail-list";
  results.forEach((item, index) => {
    const events = item.events || [];
    const insights = item.insights || [];
    const answers = item.answers || [];
    const details = document.createElement("details");
    details.className = "extraction-detail";
    details.open = index === 0;

    const summary = document.createElement("summary");
    const title = document.createElement("strong");
    title.textContent =
      `${item.chunk_title || item.chunk_raw_ref || `片段 ${index + 1}`} · ` +
      `${events.length} 条事件 / ${answers.length} 条回答 / ${insights.length} 条洞察`;
    const meta = document.createElement("small");
    meta.textContent = item.chunk_raw_ref || "本次提取结果";
    summary.append(title, meta);
    details.append(summary, renderExtractionDetailBody(events, insights, answers));
    list.append(details);
  });
  return list;
}

function renderExtractionDetailBody(events, insights, answers = []) {
  const body = document.createElement("div");
  body.className = "extraction-detail-body";

  if (events.length) {
    const section = document.createElement("div");
    section.className = "extraction-detail-section";
    const heading = document.createElement("strong");
    heading.textContent = "已写入事件";
    section.append(heading);
    events.forEach((event) => {
      const item = document.createElement("article");
      const title = document.createElement("b");
      title.textContent = event.title || "未命名事件";
      const summary = document.createElement("p");
      summary.textContent = event.summary || event.fact?.what || "暂无摘要";
      const meta = document.createElement("small");
      const emotion = (event.emotion_basic || []).join("、") || "未标注情绪";
      const tags = (event.pattern_tags || []).join("、") || "暂无模式标签";
      meta.textContent = `情绪：${emotion} · 标签：${tags} · 置信度：${event.confidence ?? "未填"}`;
      item.append(title, summary, meta);
      section.append(item);
    });
    body.append(section);
  }

  if (insights.length) {
    const section = document.createElement("div");
    section.className = "extraction-detail-section";
    const heading = document.createElement("strong");
    heading.textContent = "候选洞察";
    section.append(heading);
    insights.forEach((insight) => {
      const item = document.createElement("article");
      const kind = document.createElement("b");
      kind.textContent = insight.payload_kind || "meaning";
      const content = document.createElement("p");
      content.textContent = insight.content || "暂无内容";
      item.append(kind, content);
      section.append(item);
    });
    body.append(section);
  }

  if (answers.length) {
    const section = document.createElement("div");
    section.className = "extraction-detail-section";
    const heading = document.createElement("strong");
    heading.textContent = "回答记忆";
    section.append(heading);
    answers.forEach((answer) => {
      const item = document.createElement("article");
      const title = document.createElement("b");
      title.textContent = answer.answer_contents || "未命名回答";
      const evidence = document.createElement("p");
      evidence.textContent = `原文证据：${answer.evidence_text || "未记录"}`;
      item.append(title, evidence);
      section.append(item);
    });
    body.append(section);
  }

  if (!events.length && !insights.length && !answers.length) {
    const empty = document.createElement("p");
    empty.textContent = "该片段没有生成事件或洞察。";
    body.append(empty);
  }
  return body;
}

function graphFilterValues(kind) {
  const selectedValues = graphFilterState.getViewModel(kind).selectedValues || [];
  return selectedValues.length ? selectedValues : ["all"];
}

function syncGraphFilterState() {
  graphSourceFilters = new Set(graphFilterValues("source"));
  graphSourceFilter = graphSourceFilters.size === 1 ? [...graphSourceFilters][0] : "multi";
  graphLayerFilters = new Set(graphFilterValues("layer"));
  graphReviewFilters = new Set(graphFilterValues("review"));
  graphSourceSearch = graphFilterState.getViewModel("source").query;
}

function resetGraphSelection() {
  hoveredGraphNodeId = null;
  selectedGraphEdgeId = null;
  selectedGraphNodeId = null;
  selectedPatternClusterId = null;
  selectedClusterEventId = null;
  selectedClusterPairId = null;
}

function renderGraphSourceOptions() {
  const sourceOptions = new Map();
  [...(graphData.nodes || []), ...(graphData.source_archives || [])].forEach((node) => {
    const source = inferNodeSource(node);
    if (source && !sourceOptions.has(source)) sourceOptions.set(source, graphSourceLabel(source, node));
  });
  graphFilterState.replaceSourceOptions(
    [...sourceOptions.entries()].map(([value, label]) => ({ value, label })),
  );
  graphFilterState.setQuery("source", graphSourceSearch);
  syncGraphFilterState();
  graphFilterUI.render("source");
}

function renderGraphQueryStatus() {
  const state = workbenchSession.getQueryState("graph");
  const summary = $("#graph-summary");
  if (!state || !summary) return;
  let retry = $("#graph-query-retry");
  if (!retry) {
    retry = document.createElement("button");
    retry.id = "graph-query-retry";
    retry.type = "button";
    retry.className = "text-button";
    retry.textContent = "重试";
    retry.addEventListener("click", () => loadGraphProjection());
    summary.after(retry);
  }
  retry.hidden = !["error", "stale"].includes(state.status);
  retry.textContent = state.status === "stale" ? "刷新" : "重试";
  if (state.status === "loading") {
    summary.dataset.graphStatus = "loading";
    summary.textContent = "正在更新图谱…";
    return;
  }
  if (state.status === "error") {
    summary.dataset.graphStatus = "error";
    summary.textContent = state.data
      ? "图谱更新失败，请重试（已保留上次结果）"
      : "图谱读取失败，请重试";
    return;
  }
  if (state.status === "stale") {
    summary.dataset.graphStatus = "stale";
    summary.textContent = "图谱内容已有变化，当前仍显示上次结果";
    return;
  }
  delete summary.dataset.graphStatus;
}

function graphProjectionSnapshotIsCurrent(snapshot) {
  return Boolean(snapshot?.includeSourceArchives)
    === graphLayerFilters.has("source_archive");
}

async function loadGraphProjection(options = {}) {
  const includeSourceArchives = options.includeSourceArchives === undefined
    ? graphLayerFilters.has("source_archive")
    : Boolean(options.includeSourceArchives);
  const request = buildGraphProjectionRequest({
    userId: USER_ID,
    includeSourceArchives,
  });
  const graphQueryToken = workbenchSession.beginQueryRequest("graph");
  renderGraphQueryStatus();
  try {
    const nextGraphData = await api(request.url);
    if (!workbenchSession.isCurrentQueryRequest(graphQueryToken, "graph")
      || !graphProjectionSnapshotIsCurrent(request.snapshot)) return false;
    if (!workbenchSession.publishQuery("graph", graphQueryToken, nextGraphData)) return false;
    graphData = nextGraphData;
    renderGraphSourceOptions();
    renderGraph();
    renderGraphQueryStatus();
    return true;
  } catch (error) {
    if (error?.stale || !workbenchSession.isCurrentQueryRequest(graphQueryToken, "graph")) return false;
    workbenchSession.failQuery("graph", graphQueryToken, error);
    renderGraphQueryStatus();
    return false;
  }
}

function reloadGraphProjection(options = {}) {
  return loadGraphProjection(options);
}

function updateGraphFilterTabs() {
  $$("[data-graph-filter]").forEach((item) => item.classList.toggle("active", item.dataset.graphFilter === graphFilter));
  const peopleAction = $("#generate-person-draft");
  if (peopleAction) peopleAction.hidden = graphFilter !== "people";
  document.querySelectorAll("[data-graph-event-control]").forEach((control) => {
    control.hidden = graphFilter === "people";
  });
  renderGraphUnderstandingUpdate();
}

function matchesGraphSource(node) {
  if (graphSourceFilters.has("all") || graphSourceFilters.size === 0) return true;
  return graphSourceFilters.has(inferNodeSource(node));
}

function inferNodeSource(node) {
  return node.payload?.raw_ref || node.payload?.source || "手动输入";
}

function graphSourceLabel(source, node = null) {
  if (!source || ["手动输入", "manual", "manual_event", "explicit_user"].includes(source)) {
    return source === "explicit_user" ? "用户直接记录" : "手动输入";
  }
  const text = String(source);
  const file = text.split("#")[0].split(/[\\/]/).pop() || text;
  const chunk = text.match(/#chunk-(\d+)/)?.[1];
  const event = text.match(/::event-(\d+)/)?.[1];
  const date = node?.payload?.occurred_at_raw || node?.payload?.occurred_at;
  const parts = [file];
  if (chunk) parts.push("片段 " + chunk);
  if (event) parts.push("事件 " + event);
  if (date) parts.push(String(date).slice(0, 10));
  return parts.join(" · ");
}

const PROFILE_SECTION_META = {
  emotion_dynamics: { label: "情绪动力", note: "触发、情绪链与身体信号" },
  relationship_dynamics: { label: "关系动力", note: "安全感、威胁感与互动回应" },
  meaning_system: { label: "意义建构", note: "暂不自动生成" },
  regulation_system: { label: "自我调节", note: "什么有帮助，什么不适合" },
  metacognition_system: { label: "互动偏好", note: "由你直接告诉系统" },
};

function renderProfile() {
  const nav = $("#profile-sections");
  const list = $("#profile-claim-list");
  const empty = $("#profile-empty");
  if (!nav || !list || !empty) return;
  if (profileEditing && $(".profile-claim-editor", list)) {
    renderProfileOutboundStatus();
    return;
  }
  selectedProfileSection = workbenchSession.getUnderstandingState().profileSection || selectedProfileSection;
  renderProfileOutboundStatus();
  nav.replaceChildren();
  Object.entries(PROFILE_SECTION_META).forEach(([section, meta]) => {
    const claims = profileData.sections?.[section] || [];
    const button = document.createElement("button");
    button.type = "button";
    button.className = "profile-section-button";
    button.classList.toggle("active", selectedProfileSection === section);
    button.innerHTML = `<span>${escapeHtml(meta.label)}</span><small>${escapeHtml(meta.note)}</small><b>${claims.length}</b>`;
    button.addEventListener("click", () => {
      if (!guardUnderstandingNavigation()) return;
      selectedProfileSection = section;
      workbenchSession.setUnderstandingProfileSection(section);
      renderProfile();
    });
    nav.append(button);
  });

  const meta = PROFILE_SECTION_META[selectedProfileSection];
  const heading = $("#profile-section-heading");
  heading.innerHTML = `<div><p class="eyebrow">当前分区</p><h2>${escapeHtml(meta.label)}</h2></div><span class="format-note">${escapeHtml(meta.note)}</span>`;
  const claims = profileData.sections?.[selectedProfileSection] || [];
  const retiredClaims = profileData.retired_sections?.[selectedProfileSection] || [];
  list.replaceChildren();
  empty.hidden = claims.length > 0 || retiredClaims.length > 0;
  claims.forEach((claim) => list.append(createProfileClaimCard(claim)));
  if (retiredClaims.length) {
    const retiredHeading = document.createElement("p");
    retiredHeading.className = "profile-retired-heading";
    retiredHeading.textContent = "已停用的理解（历史仍可查看）";
    list.append(retiredHeading);
    retiredClaims.forEach((claim) => list.append(createProfileClaimCard(claim)));
  }

  const readiness = $("#profile-readiness");
  const pendingCandidates = profileData.pending_candidates || [];
  const staleCandidateCount = pendingCandidates.filter(
    (candidate) => workbenchReview.profileCandidateReviewState(candidate).sourceChanged,
  ).length;
  const pendingCount = pendingCandidates.length - staleCandidateCount;
  const pendingCopy = [
    pendingCount ? `${pendingCount} 条理解等你判断` : "",
    staleCandidateCount ? `${staleCandidateCount} 条理解的来源已变化，需要重新生成` : "",
  ].filter(Boolean).join("，另有 ");
  readiness.replaceChildren();
  const copy = document.createElement("p");
  if ((profileData.eligible_event_count || 0) < 3) {
    copy.textContent = `已有 ${profileData.eligible_event_count || 0} 条有效经历，积累到 3 条后可以整理长期规律。`;
  } else if (profileData.can_generate) {
    copy.textContent = `${profileData.new_event_count} 条新增或修改的经历可以整理${pendingCopy ? `，另有 ${pendingCopy}` : ""}。`;
  } else {
    copy.textContent = `${profileData.eligible_event_count} 条经历已整理到最新${pendingCopy ? `，另有 ${pendingCopy}` : ""}。`;
  }
  readiness.append(copy);
  if (pendingCandidates.length) {
    const action = document.createElement("button");
    action.type = "button";
    action.className = "text-button";
    action.textContent = pendingCount ? "去处理" : "去重新生成";
    action.addEventListener("click", () => showView("insights"));
    readiness.append(action);
  }
}

function createProfileClaimCard(claim) {
  const card = document.createElement("article");
  card.className = `profile-claim-card${claim.status === "retired" ? " profile-claim-retired" : ""}`;
  const rail = document.createElement("div");
  rail.className = "profile-evidence-rail";
  const eventById = new Map((dashboard?.events || []).map((event) => [event.id, event]));
  (claim.evidence_event_ids || []).slice(0, 5).forEach((eventId) => {
    const mark = document.createElement("span");
    mark.title = eventById.get(eventId)?.title || "证据事件";
    rail.append(mark);
  });
  const body = document.createElement("div");
  body.className = "profile-claim-body";
  const meta = document.createElement("div");
  meta.className = "profile-claim-meta";
  meta.innerHTML = `<span>${escapeHtml(profileFieldLabel(claim.field))}</span><span>${escapeHtml(
    claim.status === "retired" ? "已停用（历史保留）" : confidenceBand(claim),
  )}</span>`;
  const text = document.createElement("p");
  text.className = "profile-claim-text";
  text.textContent = claim.claim;
  const scope = document.createElement("small");
  const hasAnalysisMetadata = Boolean(claim.support_weight || claim.counter_weight
    || (claim.counter_evidence_event_ids || []).length
    || (claim.objective_stressor_event_ids || []).length
    || (claim.adaptive_event_ids || []).length);
  const scopeLabel = hasAnalysisMetadata
    ? (claim.scope_type === "conditional" ? "条件性规律" : "广泛规律")
    : "既有理解";
  scope.textContent = (claim.applicability_scope || []).length
    ? `${scopeLabel} · 更可能适用于：${claim.applicability_scope.join("、")}`
    : `${scopeLabel} · ${(claim.evidence_event_ids || []).length} 条经历支持 · ${formatDate(claim.updated_at)}`;
  const traceability = createProfileClaimTraceability(claim);
  const details = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = "查看依据与修订";
  const evidence = document.createElement("div");
  evidence.className = "profile-evidence-list";
  (claim.evidence_event_ids || []).forEach((eventId) => {
    const event = eventById.get(eventId);
    const row = document.createElement("span");
    row.textContent = `支持：${event?.title || event?.summary || eventId}`;
    evidence.append(row);
  });
  (claim.counter_evidence_event_ids || []).forEach((eventId) => {
    const event = eventById.get(eventId);
    const row = document.createElement("span");
    row.textContent = `反向：${event?.title || event?.summary || eventId}`;
    evidence.append(row);
  });
  (claim.objective_stressor_event_ids || []).forEach((eventId) => {
    const event = eventById.get(eventId);
    const row = document.createElement("span");
    row.textContent = `客观压力：${event?.title || event?.summary || eventId}`;
    evidence.append(row);
  });
  (claim.adaptive_event_ids || []).forEach((eventId) => {
    const event = eventById.get(eventId);
    const row = document.createElement("span");
    row.textContent = `适应性反应：${event?.title || event?.summary || eventId}`;
    evidence.append(row);
  });
  if (claim.support_weight || claim.counter_weight) {
    const weight = document.createElement("span");
    weight.textContent = `支持权重 ${Number(claim.support_weight || 0).toFixed(2)} · 反向权重 ${Number(claim.counter_weight || 0).toFixed(2)}`;
    evidence.append(weight);
  }
  (claim.revision_history || []).forEach((revision) => {
    const row = document.createElement("span");
    row.textContent = `曾经的表述：${revision.claim}`;
    evidence.append(row);
  });
  details.append(summary, evidence);
  const actions = document.createElement("div");
  actions.className = "profile-claim-actions";
  if (claim.status === "retired") {
    const restore = document.createElement("button");
    restore.type = "button";
    restore.className = "text-button";
    restore.textContent = "恢复使用";
    restore.addEventListener("click", () => undoProfileClaim(claim));
    actions.append(restore);
  } else {
    const edit = document.createElement("button");
    edit.type = "button";
    edit.className = "text-button";
    edit.textContent = "修改";
    edit.addEventListener("click", () => openProfileClaimEditor(card, claim));
    const retire = document.createElement("button");
    retire.type = "button";
    retire.className = "text-button danger-text";
    retire.textContent = "不再使用";
    retire.addEventListener("click", () => retireProfileClaim(claim));
    actions.append(edit);
    if ((claim.revision_history || []).length) {
      const undo = document.createElement("button");
      undo.type = "button";
      undo.className = "text-button";
      undo.textContent = "撤销上次修改";
      undo.addEventListener("click", () => undoProfileClaim(claim));
      actions.append(undo);
    }
    actions.append(retire);
  }
  body.append(meta, text, scope, traceability, details, actions);
  card.append(rail, body);
  return card;
}

const PROFILE_L2_SOURCE_TYPES = new Set(["answer", "person", "pattern", "pattern_belief", "resource"]);

function profileL2SourceType(value) {
  const normalized = String(value || "").trim().toLowerCase().replaceAll("-", "_");
  return {
    answermemory: "answer",
    personmemory: "person",
    patternbeliefmemory: "pattern_belief",
    resourcememory: "resource",
  }[normalized] || normalized;
}

function profileClaimRelationValues(value, output = [], inheritedType = "") {
  if (Array.isArray(value)) {
    value.forEach((item) => profileClaimRelationValues(item, output, inheritedType));
    return output;
  }
  if (typeof value === "string") {
    if (value.trim()) output.push({ source_id: value.trim(), source_type: inheritedType });
    return output;
  }
  if (!value || typeof value !== "object") return output;
  const relationKeys = [
    "source_id", "source_type", "l2_id", "l2_type", "memory_id", "memory_type",
    "relation_id", "claim_id", "claim_ids", "profile_claim_id", "target_id", "id", "type",
  ];
  if (relationKeys.some((key) => Object.prototype.hasOwnProperty.call(value, key))) {
    output.push({
      ...value,
      source_id: value.source_id || value.l2_id || value.memory_id || value.target_id || value.id,
      source_type: profileL2SourceType(
        value.source_type || value.l2_type || value.memory_type || value.type || inheritedType,
      ),
    });
    return output;
  }
  Object.entries(value).forEach(([key, item]) => profileClaimRelationValues(item, output, key));
  return output;
}

function profileClaimProfileNodeId() {
  return profileData?.profile?.id
    || graphData.nodes.find((node) => node.type === "user_dynamics_profile")?.id;
}

function profileClaimSourceRelationCandidates(claim) {
  const candidates = [];
  [
    "l2_source_relations",
    "source_relations",
    "profile_source_relations",
    "confirmed_l2_sources",
    "l2_sources",
    "source_memories",
    "source_edges",
  ].forEach((key) => profileClaimRelationValues(claim?.[key], candidates));
  ["l2_source_ids", "source_memory_ids", "confirmed_l2_source_ids"].forEach((key) => {
    profileClaimRelationValues(claim?.[key], candidates);
  });

  const profileRelations = [
    profileData?.source_relations,
    profileData?.l2_source_relations,
    profileData?.profile?.source_relations,
    profileData?.profile?.l2_source_relations,
  ];
  profileRelations.forEach((value) => profileClaimRelationValues(value, candidates));

  const profileNodeId = profileClaimProfileNodeId();
  (Array.isArray(graphData?.edges) ? graphData.edges : [])
    .filter((edge) => edge?.edge_type === "derived_from" && (!profileNodeId || edge.source_id === profileNodeId))
    .forEach((edge) => {
      const source = graphData.nodes.find((node) => node.id === edge.target_id);
      const sourceType = profileL2SourceType(source?.type || edge.target_type || "");
      if (!PROFILE_L2_SOURCE_TYPES.has(sourceType)) return;
      const properties = edge.properties && typeof edge.properties === "object" ? edge.properties : {};
      const claimIds = properties.profile_claim_ids || properties.claim_ids || [];
      const normalizedClaimIds = Array.isArray(claimIds) ? claimIds : [claimIds];
      if (!normalizedClaimIds.length || !normalizedClaimIds.includes(claim.id)) return;
      const evidenceItems = Array.isArray(properties.evidence_items) ? properties.evidence_items : [];
      const matchingItems = evidenceItems.filter((item) => {
        if (!item || typeof item !== "object") return false;
        const itemClaimIds = item.claim_ids || item.profile_claim_ids || item.claim_id;
        if (!itemClaimIds) return true;
        return (Array.isArray(itemClaimIds) ? itemClaimIds : [itemClaimIds]).includes(claim.id);
      });
      if (matchingItems.length) {
        matchingItems.forEach((item) => candidates.push({
          ...edge,
          ...properties,
          ...item,
          edge,
          source,
          source_type: sourceType,
          source_id: source?.id || edge.target_id,
        }));
      } else {
        candidates.push({ ...edge, ...properties, edge, source, source_type: sourceType, source_id: edge.target_id });
      }
    });
  return candidates;
}

function profileClaimSourceFields(relation) {
  const raw = relation && typeof relation === "object" ? relation : {};
  const edge = raw.edge && typeof raw.edge === "object"
    ? raw.edge
    : (raw.edge_type ? raw : {});
  const properties = raw.properties && typeof raw.properties === "object"
    ? raw.properties
    : (edge.properties && typeof edge.properties === "object" ? edge.properties : {});
  const source = raw.source || raw.memory || raw.l2_source || raw.target || null;
  const sourceType = String(
    raw.source_type
      || raw.l2_type
      || raw.memory_type
      || raw.type
      || source?.type
      || source?.memory_type
      || edge.target_type
      || "",
  );
  const sourceId = raw.source_id || raw.l2_id || raw.memory_id || raw.target_id
    || raw.id || source?.id || edge.target_id || "";
  const evidenceIds = raw.evidence_event_ids || raw.event_ids || raw.source_event_ids
    || properties.evidence_event_ids || properties.event_ids || [];
  const normalizedEvidenceIds = Array.isArray(evidenceIds) ? evidenceIds : [evidenceIds];
  const relatedVersions = properties.related_object_versions;
  return {
    ...raw,
    edge,
    properties,
    source,
    source_type: sourceType,
    source_id: sourceId,
    relation_id: raw.relation_id || raw.relationship_id || raw.id || edge.id || "",
    status: raw.status || edge.status || properties.status || "confirmed",
    claim_id: raw.claim_id || raw.profile_claim_id || properties.claim_id,
    claim_revision: raw.claim_revision || raw.profile_claim_revision || raw.revision
      || properties.claim_revision || properties.profile_claim_revision || "",
    review_record_id: raw.review_record_id || raw.audit_record_id || raw.review?.id
      || properties.review_record_id || properties.audit_record_id || "",
    source_version: raw.source_version || raw.l2_version || raw.target_version
      || properties.source_version || properties.l2_version
      || relatedVersions?.target?.version || "",
    evidence_event_ids: uniqueText(normalizedEvidenceIds),
    evidence_versions: raw.evidence_versions || properties.evidence_versions || {},
    event_versions: raw.event_versions || properties.event_versions || {},
    review_history: raw.review_history || raw.audit_history || properties.review_history || [],
  };
}

function profileClaimIdList(value) {
  if (Array.isArray(value)) return uniqueText(value);
  if (value === undefined || value === null || value === "") return [];
  return [String(value).trim()].filter(Boolean);
}

function profileClaimRelationIsConfirmed(relation) {
  return ["active", "confirmed", "promoted", "user_confirmed", "user_corrected"].includes(
    String(relation.status || "").toLowerCase(),
  );
}

function profileClaimSourceRelations(claim) {
  const seen = new Set();
  // Prefer the graph relation over the bare source ID.  The ID fallback keeps
  // old profiles renderable, while the persisted edge carries the claim
  // revision, review record, and evidence-version audit fields.
  const relations = profileClaimSourceRelationCandidates(claim)
    .sort((left, right) => Number(Boolean(right.edge || right.edge_type))
      - Number(Boolean(left.edge || left.edge_type)))
    .map((relation) => {
      const fields = profileClaimSourceFields(relation);
      const sourceNode = graphData.nodes.find((node) => node.id === fields.source_id);
      fields.source_type = profileL2SourceType(fields.source_type || sourceNode?.type || "");
      fields.claim_id ||= claim?.id;
      fields.claim_revision ||= claim?.revision || "";
      fields.review_record_id ||= claim?.review_history?.at(-1)?.id || "";
      if (!fields.review_history.length && Array.isArray(claim?.review_history)) {
        fields.review_history = claim.review_history;
      }
      if (!fields.status || fields.status === "confirmed") {
        const sourceStatus = sourceNode?.status;
        if (sourceStatus && !relation.edge_type && !relation.edge) {
          fields.status = ["retired", "archived", "merged", "ignored"].includes(String(sourceStatus))
            ? sourceStatus
            : "confirmed";
        }
      }
      if (!relation.edge && fields.status === "active"
        && (claim?.source_completeness !== "complete" || claim?.evidence_review_status === "needs_review")) {
        fields.status = "proposed";
      }
      const eventVersions = fields.event_versions && typeof fields.event_versions === "object"
        ? fields.event_versions
        : {};
      if (!Object.keys(eventVersions).length && claim?.evidence_versions) {
        fields.event_versions = Object.fromEntries(
          profileClaimIdList(claim.evidence_event_ids)
            .map((eventId) => [eventId, claim.evidence_versions[eventId]])
            .filter(([, version]) => version),
        );
      }
      if (!fields.evidence_event_ids.length && fields.event_versions) {
        fields.evidence_event_ids = uniqueText(Object.keys(fields.event_versions));
      }
      return fields;
    })
    .filter((relation) => {
      if (!PROFILE_L2_SOURCE_TYPES.has(relation.source_type)) return false;
      const claimIds = relation.claim_ids || relation.profile_claim_ids;
      if (claimIds) {
        const ids = Array.isArray(claimIds) ? claimIds : [claimIds];
        if (ids.length && !ids.includes(claim.id)) return false;
      }
      if (relation.claim_id && relation.claim_id !== claim.id) return false;
      const key = `${relation.source_type}:${relation.source_id}:${relation.claim_id || claim?.id || ""}`;
      if (!relation.source_id || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  return relations;
}

function profileL2SourceTypeLabel(type) {
  return {
    answer: "回答记忆",
    person: "人物关系",
    pattern: "长期模式",
    pattern_belief: "长期模式",
    resource: "资源记忆",
  }[type] || "长期记忆";
}

function profileL2SourceLabel(relation) {
  const source = relation.source || {};
  const node = graphData.nodes.find((item) => item.id === relation.source_id);
  return source.label
    || source.pattern_name
    || source.canonical_name
    || source.name
    || node?.label
    || source.answer_contents
    || source.claim
    || relation.source_label
    || relation.source_id;
}

function profileL2SourceStatusLabel(value) {
  return {
    confirmed: "已确认",
    active: "当前有效",
    user_confirmed: "已确认",
    user_corrected: "已修正",
    retired: "已停用",
    rejected: "已拒绝",
    proposed: "待复核",
  }[value] || statusLabel(value) || "未标注状态";
}

function profileClaimEvidenceEventIds(claim, relations) {
  const profileNodeId = profileClaimProfileNodeId();
  const profileEvidenceEventIds = (Array.isArray(graphData?.edges) ? graphData.edges : [])
    .filter((edge) => edge?.edge_type === "profile_evidence"
      && (!profileNodeId || edge.source_id === profileNodeId))
    .filter((edge) => {
      const claimIds = edge.properties?.profile_claim_ids || edge.profile_claim_ids || [];
      const ids = Array.isArray(claimIds) ? claimIds : [claimIds];
      return ids.includes(claim.id);
    })
    .flatMap((edge) => [
      edge.target_id,
      ...(edge.evidence_event_ids || []),
      ...(edge.properties?.evidence_event_ids || []),
      ...Object.keys(edge.event_versions || edge.properties?.event_versions || {}),
    ]);
  return uniqueText([
    ...profileClaimIdList(claim?.evidence_event_ids),
    ...profileClaimIdList(claim?.counter_evidence_event_ids),
    ...profileClaimIdList(claim?.objective_stressor_event_ids),
    ...profileClaimIdList(claim?.adaptive_event_ids),
    ...relations.flatMap((relation) => relation.evidence_event_ids || []),
    ...profileEvidenceEventIds,
  ]);
}

function profileClaimEvidenceEvent(eventId, relation = null) {
  const dashboardEvent = (dashboard?.events || []).find((event) => event.id === eventId);
  if (dashboardEvent) return dashboardEvent;
  const relationEvent = (relation?.evidence_events || []).find((event) => event?.id === eventId);
  return relationEvent || graphData.nodes.find((node) => node.id === eventId && node.type === "event") || null;
}

function createProfileClaimSourceRow(relation, claim) {
  const row = document.createElement("div");
  row.className = "profile-l2-source-row";
  const sourceNode = graphData.nodes.find((node) => node.id === relation.source_id);
  const sourceTitle = profileL2SourceLabel(relation);
  const understandingType = relation.source_type === "answer" || relation.source_type === "resource"
    ? relation.source_type
    : null;
  const title = sourceNode || understandingType
    ? document.createElement("button")
    : document.createElement("span");
  if (sourceNode || understandingType) {
    title.type = "button";
    title.className = "profile-l2-source-link";
    title.addEventListener("click", () => understandingType
      ? openUnderstandingSource(understandingType, relation.source_id)
      : openGraphNode(sourceNode.id));
  } else {
    title.className = "profile-l2-source-label";
  }
  title.textContent = sourceTitle;
  const sourceType = document.createElement("small");
  sourceType.className = "profile-l2-source-type";
  sourceType.textContent = `${profileL2SourceTypeLabel(relation.source_type)} · ${profileL2SourceStatusLabel(relation.status)}`;
  const meta = document.createElement("p");
  meta.className = "profile-l2-source-meta";
  const eventVersionText = Object.entries(relation.event_versions || relation.evidence_versions || {})
    .filter(([, version]) => version)
    .map(([eventId, version]) => `${eventId}=${version}`)
    .join("、");
  const reviewHistoryCount = Array.isArray(relation.review_history) ? relation.review_history.length : 0;
  meta.textContent = [
    relation.claim_revision ? `claim 修订 ${relation.claim_revision}` : "",
    relation.source_version ? `来源版本 ${relation.source_version}` : "",
    eventVersionText ? `证据版本 ${eventVersionText}` : "",
    relation.review_record_id ? `审核记录 ${relation.review_record_id}` : "",
    reviewHistoryCount ? `审核历史 ${reviewHistoryCount} 条` : "",
  ].filter(Boolean).join(" · ") || `关系 ${relation.relation_id || "未标注"}`;
  const description = document.createElement("p");
  description.className = "profile-l2-source-description";
  const sourcePayload = relation.source?.payload || relation.source || sourceNode?.payload || {};
  description.textContent = relation.description
    || relation.source_detail
    || sourceNode?.detail
    || sourcePayload.evidence_text
    || sourcePayload.summary
    || "点击来源可查看其当前字段和审核状态。";
  row.append(title, sourceType, meta, description);
  if (claim && relation.claim_id && relation.claim_id !== claim.id) row.dataset.claimMismatch = "true";
  return row;
}

function createProfileClaimEventRow(eventId, relation = null, index = 0) {
  const event = profileClaimEvidenceEvent(eventId, relation);
  const row = document.createElement("div");
  row.className = "profile-trace-event-row";
  const title = event && (graphData.nodes.some((node) => node.id === eventId) || dashboard?.events?.some((item) => item.id === eventId))
    ? document.createElement("button")
    : document.createElement("span");
  if (title.tagName === "BUTTON") {
    title.type = "button";
    title.className = "profile-trace-event-link";
    title.addEventListener("click", () => openGraphEvent(eventId));
  } else {
    title.className = "profile-trace-event-label";
  }
  title.textContent = event?.title || event?.summary || eventId || `证据事件 ${index + 1}`;
  const meta = document.createElement("small");
  meta.textContent = [event?.occurred_at || event?.created_at, event?.raw_ref].filter(Boolean).join(" · ") || "事件索引仍保留";
  row.append(title, meta);
  return row;
}

function createProfileClaimTraceability(claim) {
  const details = document.createElement("details");
  details.className = "profile-traceability";
  details.open = true;
  const summary = document.createElement("summary");
  summary.textContent = "下钻到 L2 来源与证据事件";
  details.append(summary);
  const relations = profileClaimSourceRelations(claim);
  const confirmedRelations = relations.filter(profileClaimRelationIsConfirmed);
  const sourceGroup = document.createElement("div");
  sourceGroup.className = "profile-l2-source-group";
  const sourceHeading = document.createElement("strong");
  sourceHeading.textContent = confirmedRelations.length ? "已确认 L2 来源" : "L2 来源状态";
  sourceGroup.append(sourceHeading);
  if (confirmedRelations.length) {
    confirmedRelations.forEach((relation) => sourceGroup.append(createProfileClaimSourceRow(relation, claim)));
    relations.filter((relation) => !profileClaimRelationIsConfirmed(relation)).forEach((relation) => {
      sourceGroup.append(createProfileClaimSourceRow(relation, claim));
    });
  } else {
    const incomplete = document.createElement("p");
    incomplete.className = "profile-traceability-incomplete";
    incomplete.textContent = relations.length
      ? "当前没有仍然有效的已确认来源；保留来源关系历史与事件审计路径，来源层级不完整。"
      : "当前没有已确认的回答、人物、模式或资源来源；保留事件审计路径，来源层级不完整。";
    sourceGroup.append(incomplete);
    relations.forEach((relation) => sourceGroup.append(createProfileClaimSourceRow(relation, claim)));
  }
  details.append(sourceGroup);

  const eventIds = profileClaimEvidenceEventIds(claim, relations);
  const eventGroup = document.createElement("div");
  eventGroup.className = "profile-trace-events";
  const eventHeading = document.createElement("strong");
  eventHeading.textContent = "证据事件审计路径";
  eventGroup.append(eventHeading);
  if (eventIds.length) {
    const eventList = document.createElement("div");
    eventList.className = "profile-trace-event-list";
    eventIds.forEach((eventId, index) => eventList.append(
      createProfileClaimEventRow(eventId, relations.find((relation) => relation.evidence_event_ids.includes(eventId)), index),
    ));
    eventGroup.append(eventList);
  } else {
    const oldData = document.createElement("p");
    oldData.className = "profile-traceability-incomplete";
    oldData.textContent = "这条旧画像没有可用的事件索引，暂时无法继续下钻。";
    eventGroup.append(oldData);
  }
  details.append(eventGroup);
  return details;
}

function profileActionKey(action, claim, extra = "") {
  const value = `${action}:${claim?.id || ""}:${claim?.revision || 0}:${extra}`;
  let hash = 2166136261;
  for (let index = 0; index < value.length; index += 1) {
    hash ^= value.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return `profile-${action}:${claim?.id || "unknown"}:${(hash >>> 0).toString(16)}`;
}

function openProfileClaimEditor(card, claim) {
  const body = $(".profile-claim-body", card);
  lastProfileFocus = document.activeElement;
  profileEditing = true;
  const editor = document.createElement("form");
  editor.className = "profile-claim-editor";
  const textarea = document.createElement("textarea");
  textarea.maxLength = 1200;
  textarea.required = true;
  textarea.value = claim.claim;
  const sourceFieldset = document.createElement("fieldset");
  sourceFieldset.className = "profile-claim-source-editor";
  const sourceLegend = document.createElement("legend");
  sourceLegend.textContent = "已确认的 L2 来源（可选）";
  sourceFieldset.append(sourceLegend);
  const selectedSourceIds = new Set(claim.source_memory_ids || []);
  profileEditingSnapshot = {
    claim: claim.claim || "",
    sourceIds: [...selectedSourceIds],
  };
  const sourceNodes = (graphData.nodes || []).filter((node) => {
    const type = profileL2SourceType(node.type || node.payload?.memory_type);
    const verification = node.payload?.verification_status || node.verification_status;
    return PROFILE_L2_SOURCE_TYPES.has(type)
      && !["retired", "archived", "merged", "ignored"].includes(String(node.status || ""))
      && ["user_confirmed", "user_corrected"].includes(String(verification || ""));
  });
  if (sourceNodes.length) {
    sourceNodes.forEach((node) => {
      const type = profileL2SourceType(node.type || node.payload?.memory_type);
      const label = document.createElement("label");
      label.className = "profile-source-option";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.value = node.id;
      checkbox.checked = selectedSourceIds.has(node.id);
      const title = node.label || node.payload?.pattern_name || node.payload?.canonical_name
        || node.payload?.name || node.payload?.answer_contents || node.id;
      label.append(checkbox, document.createTextNode(`${profileL2SourceTypeLabel(type)}：${title}`));
      sourceFieldset.append(label);
    });
  } else {
    const emptySources = document.createElement("small");
    emptySources.textContent = "当前没有可选的已确认 L2 记忆；仍会保留事件审计路径。";
    sourceFieldset.append(emptySources);
  }
  const save = document.createElement("button");
  save.type = "submit";
  save.className = "primary-button";
  save.textContent = "保存修改";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "secondary-button";
  cancel.textContent = "取消";
  const actions = document.createElement("div");
  actions.className = "profile-claim-editor-actions";
  actions.append(save, cancel);
  editor.append(textarea, sourceFieldset, actions);
  cancel.addEventListener("click", () => {
    if (understandingEditorHasChanges() && !window.confirm("放弃尚未保存的修改？")) return;
    profileEditing = false;
    profileEditingSnapshot = null;
    renderProfile();
    lastProfileFocus?.focus?.();
  });
  editor.addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await api(`/api/profile/claims/${encodeURIComponent(claim.id)}/update`, {
        method: "POST",
        body: JSON.stringify({
          user_id: USER_ID,
          claim: textarea.value,
          source_memory_ids: [...sourceFieldset.querySelectorAll("input[type=checkbox]:checked")]
            .map((input) => input.value),
          idempotency_key: profileActionKey("correct", claim, textarea.value),
        }),
      });
      showToast("这条理解已修订");
      profileEditing = false;
      profileEditingSnapshot = null;
      await refreshUnderstandingAfterWrite("profile", ["graph"]);
    } catch (error) {
      showToast(error.message);
      save.disabled = false;
      textarea.focus();
    }
  });
  body.replaceChildren(editor);
  textarea.focus();
}

async function undoProfileClaim(claim) {
  const key = profileActionKey("undo", claim);
  try {
    await api("/api/profile/claims/" + encodeURIComponent(claim.id) + "/undo", {
      method: "POST",
      body: JSON.stringify({ user_id: USER_ID, idempotency_key: key }),
    });
    showToast("已撤销上一次长期理解修改");
    await refreshUnderstandingAfterWrite("profile", ["graph"]);
  } catch (error) {
    showApiError(error);
  }
}

async function retireProfileClaim(claim) {
  if (!window.confirm("确认不再让这条理解参与后续回应？历史记录会保留。")) return;
  const key = profileActionKey("retire", claim);
  try {
    await api(`/api/profile/claims/${encodeURIComponent(claim.id)}/retire`, {
      method: "POST",
      body: JSON.stringify({ user_id: USER_ID, idempotency_key: key }),
    });
    showToast("这条理解已停止使用");
    await refreshUnderstandingAfterWrite("profile", ["graph"]);
  } catch (error) {
    showToast(error.message);
  }
}

function confidenceBand(claim) {
  const count = (claim.evidence_event_ids || []).length;
  if (count >= 5) return "多次出现";
  if (count >= 3) return "有一些重复";
  return "证据较少";
}

function profileFieldLabel(field) {
  const labels = {
    typical_triggers: "常见触发",
    emotion_chains: "情绪变化路径",
    automatic_thoughts: "自动出现的想法",
    action_tendencies: "行动倾向",
    body_signals: "身体信号",
    sensitive_triggers: "关系敏感点",
    safety_cues: "安全感线索",
    threat_cues: "威胁感线索",
    typical_responses: "常见回应方式",
    response_to_care: "面对关心时",
    response_to_evaluation: "面对评价时",
    person_specific_effect: "特定关系中的表现",
    resources: "可用资源",
    emotion_fit: "更适合的调节方式",
    effective_when: "何时有效",
    ineffective_when: "何时不适合",
    preferred_intervention_sequence: "希望如何开始",
    slow_down_signals: "需要放慢的信号",
    helpful_question_styles: "有帮助的提问方式",
    unsuitable_interventions: "不适合的回应方式",
  };
  return labels[field] || String(field || "可能的规律").replaceAll("_", " · ");
}

const SIMULATION_STATE_META = {
  cognition_dominance: ["认知主导 C", "#307ba6"],
  affect_intensity: ["情绪强度 A", "#bd554b"],
  system_stability: ["系统稳定 S", "#2b8265"],
  relational_safety: ["关系安全 R", "#b47722"],
  meaning_coherence: ["意义连贯 M", "#6d5a9b"],
  body_access: ["身体接触 B", "#568878"],
  defense_activation: ["防御激活 D", "#8c6260"],
};

const SIMULATION_STRATEGY_LABELS = {
  humanistic_reflection: "人本反映",
  CBT_reframe: "CBT 重构",
  ACT_values: "ACT 价值澄清",
  DBT_grounding: "DBT 落地",
  pattern_reflection: "模式反映",
  resource_activation: "资源激活",
  integrative_support: "整合支持",
};

const SIMULATION_PHASE_LABELS = {
  integrated_stable: "整合稳定区",
  emotional_flooding: "情绪淹没区",
  cognitive_freeze: "认知冻结区",
  chaotic_overload: "混乱过载区",
  exploration_window: "探索窗口",
  low_engagement: "低参与区",
};

function renderSimulationEventOptions() {
  const select = $("#simulation-current-event");
  if (!select || !dashboard) return;
  const previous = select.value;
  const query = simulationEventQuery.trim().toLowerCase();
  select.replaceChildren();
  const empty = document.createElement("option");
  empty.value = "";
  empty.textContent = "只使用本轮输入";
  select.append(empty);
  const events = dashboard?.events || [];
  const selectedEvent = events.find((event) => event.id === previous);
  const matchesQuery = (event) => {
    if (!query) return true;
    return [
      event.title,
      event.summary,
      eventDateLabel(event),
      event.occurred_at,
      event.occurred_at_raw,
      event.raw_ref,
      event.source,
      event.sensitivity,
      ...(event.fact?.who || []),
    ].some((value) => String(value || "").toLowerCase().includes(query));
  };
  const sorted = [...events].sort((left, right) => eventTimeValue(right) - eventTimeValue(left));
  const recentIds = new Set(sorted.slice(0, 8).map((event) => event.id));
  const groups = [
    ["最近事件", sorted.filter((event) => recentIds.has(event.id))],
    ["已确认事件", sorted.filter((event) => !recentIds.has(event.id)
      && ["user_confirmed", "user_corrected"].includes(event.verification_status))],
    ["其他事件", sorted.filter((event) => !recentIds.has(event.id)
      && !["user_confirmed", "user_corrected"].includes(event.verification_status))],
  ];
  groups.forEach(([label, groupEvents]) => {
    const visibleEvents = groupEvents.filter((event) => matchesQuery(event) || event.id === previous);
    if (!visibleEvents.length) return;
    const group = document.createElement("optgroup");
    group.label = label;
    visibleEvents.forEach((event) => {
      const option = document.createElement("option");
      option.value = event.id;
      option.textContent = [
        event.title || truncate(event.summary || "未命名事件", 28),
        eventDateLabel(event),
        sensitivityLabel(event.sensitivity),
        graphSourceLabel(event.raw_ref || event.source || "手动输入", event),
      ].filter(Boolean).join(" · ");
      option.selected = event.id === previous;
      group.append(option);
    });
    select.append(group);
  });
  if ([...select.options].some((option) => option.value === previous)) select.value = previous;
  const selected = (dashboard?.events || []).find((event) => event.id === select.value);
  const summary = $("#simulation-event-selection-summary");
  const clear = $("#simulation-event-clear");
  if (summary) {
    summary.textContent = selected
      ? "已选：" + [
        selected.title || "未命名事件",
        eventDateLabel(selected),
        sensitivityLabel(selected.sensitivity),
        graphSourceLabel(selected.raw_ref || selected.source || "手动输入", selected),
      ].filter(Boolean).join(" · ")
      : "只使用本轮输入";
  }
  if (clear) clear.hidden = !selected;
}

async function loadSimulationRules() {
  const data = await api("/api/simulation/rules");
  simulationRules = data.rules;
  applySimulationRuleControls(simulationRules);
}

function applySimulationRuleControls(rules) {
  if (!rules) return;
  const multipliers = rules.action_multipliers || {};
  const thresholds = rules.thresholds || {};
  const values = {
    "#rule-empathy": multipliers.empathy ?? 1,
    "#rule-interpretation": multipliers.interpretation ?? 1,
    "#rule-challenge": multipliers.challenge ?? 1,
    "#rule-grounding": multipliers.grounding ?? 1,
    "#rule-safety": thresholds.low_relational_safety ?? 40,
  };
  Object.entries(values).forEach(([selector, value]) => {
    const input = $(selector);
    if (input) input.value = value;
  });
  updateSimulationRuleOutputs();
}

function updateSimulationRuleOutputs() {
  ["empathy", "interpretation", "challenge", "grounding"].forEach((key) => {
    const value = Number($(`#rule-${key}`).value);
    $(`#rule-${key}-value`).textContent = `${value.toFixed(2)}×`;
  });
  $("#rule-safety-value").textContent = $("#rule-safety").value;
}

function simulationRuleOverrides() {
  return {
    action_multipliers: {
      empathy: Number($("#rule-empathy").value),
      interpretation: Number($("#rule-interpretation").value),
      challenge: Number($("#rule-challenge").value),
      grounding: Number($("#rule-grounding").value),
    },
    thresholds: { low_relational_safety: Number($("#rule-safety").value) },
  };
}

function simulationRequestPayload() {
  const previous = simulationHistory.length ? simulationHistory[simulationHistory.length - 1] : null;
  return {
    user_id: USER_ID,
    message: $("#simulation-message").value.trim(),
    current_event_id: $("#simulation-current-event").value || null,
    include_trauma: $("#simulation-trauma-consent").checked,
    previous_state: previous,
    manual_rule_overrides: simulationRuleOverrides(),
    debug: true,
  };
}

async function runSimulation(callModel, options = {}) {
  const payload = simulationRequestPayload();
  if (!payload.message) {
    if (!options.silent) showToast("请先写下本轮输入");
    return;
  }
  if (callModel && guardOutboundAction()) return;
  const endpoint = callModel ? "/api/simulation/chat" : "/api/simulation/preview";
  $(".simulation-flow").hidden = false;
  $(".simulation-state-pane").hidden = true;
  setSimulationStatus("running", callModel ? "模型回应中" : "正在仿真");
  setSimulationStage("input");
  const previewButton = $("#simulation-preview-button");
  const sendButton = $("#simulation-send-button");
  previewButton.disabled = true;
  sendButton.disabled = true;
  const runtimePolicy = dashboard?.runtime_capabilities?.policy || {};
  lastSimulationOutboundSummary = {
    ...runtimePolicy,
    status: "processing",
    processing_mode: callModel && runtimePolicy.external_enabled !== false ? "external" : "local",
  };
  updateSimulationOutboundState(null, "processing");
  try {
    setSimulationStage("retrieval");
    const result = await api(endpoint, { method: "POST", body: JSON.stringify(payload) });
    setSimulationStage("model", true);
    simulationLastResult = result;
    lastSimulationOutboundSummary = resolveSimulationOutboundSummary(result, callModel);
    simulationResultDigest = result.input_digest || null;
    simulationResultStale = false;
    if (callModel) {
      simulationTurns.push({ role: "user", content: payload.message });
      if (result.assistant_message) {
        simulationTurns.push({ role: "assistant", content: result.assistant_message });
      } else {
        simulationTurns.push({ role: "system", content: result.model_error || "本轮只完成了策略仿真。" });
      }
      simulationHistory.push(result.simulation_decision.selected.after);
      $("#simulation-turn-count").textContent = `${Math.ceil(simulationTurns.length / 2)} 轮`;
      renderSimulationChat();
    }
    renderSimulationResult(result, { appendHistory: callModel });
    setSimulationStatus(result.model_status === "error" ? "error" : "ready", callModel ? simulationModelStatusLabel(result) : "仿真完成");
  } catch (error) {
    const rejectedResult = error?.payload;
    if (rejectedResult?.simulation_decision) {
      setSimulationStage("model", true);
      simulationLastResult = rejectedResult;
      simulationResultDigest = rejectedResult.input_digest || null;
      simulationResultStale = false;
      if (callModel) {
        simulationTurns.push({ role: "user", content: payload.message });
        simulationTurns.push({
          role: "system",
          content: rejectedResult.model_error || "本轮外发被阻断。",
        });
        $("#simulation-turn-count").textContent = `${Math.ceil(simulationTurns.length / 2)} 轮`;
        renderSimulationChat();
      }
      lastSimulationOutboundSummary = resolveSimulationOutboundSummary(rejectedResult, callModel);
      renderSimulationResult(rejectedResult);
      setSimulationStatus("error", simulationModelStatusLabel(rejectedResult));
    } else {
      lastSimulationOutboundSummary = {
        ...runtimePolicy,
        status: "failed",
        processing_mode: callModel ? "external" : "local",
        blocked_reasons: error?.code ? [error.code] : [],
      };
      setSimulationStatus("error", error.code === "required" ? "请补充输入" : "运行失败");
    }
    showApiError(error);
  } finally {
    $(".simulation-flow").hidden = true;
    previewButton.disabled = false;
    updateSimulationOutboundState();
  }
}

function invalidateSimulationResult() {
  if (!simulationLastResult) return;
  simulationResultStale = true;
  $(".simulation-state-pane").hidden = true;
  const status = $("#simulation-status-label");
  if (status) status.textContent = "输入已变更，请重新仿真";
  renderSimulationTrace();
}

function simulationModelStatusLabel(result) {
  return {
    completed: "模型已回应",
    offline: "模型离线",
    blocked: "模型调用已阻断",
    unavailable: "调用器不可用",
    error: "模型调用失败",
  }[result.model_status] || "本轮完成";
}

function resolveSimulationOutboundSummary(result, callModel = true) {
  const runtimePolicy = result?.runtime_capabilities?.policy
    || dashboard?.runtime_capabilities?.policy
    || {};
  const summary = result?.outbound_summary || {};
  const modelStatus = String(result?.model_status || "").toLowerCase();
  const fallbackStatus = !callModel || modelStatus === "preview_only"
    ? "local"
    : modelStatus === "completed"
      ? "completed"
      : ["blocked", "offline"].includes(modelStatus)
        ? "blocked"
        : ["error", "unavailable"].includes(modelStatus)
          ? "failed"
          : "processing";
  const fallbackProcessingMode = !callModel || modelStatus === "preview_only"
    || ["blocked", "offline", "unavailable"].includes(modelStatus)
    ? "local"
    : "external";
  const blockedReasons = Array.isArray(summary.blocked_reasons) && summary.blocked_reasons.length
    ? summary.blocked_reasons
    : result?.error_code
      ? [result.error_code]
      : result?.model_error
        ? [result.model_error]
        : [];
  return {
    ...runtimePolicy,
    ...summary,
    provider: summary.provider || result?.provider || runtimePolicy.provider,
    model: summary.model || result?.model || runtimePolicy.model,
    status: summary.status || fallbackStatus,
    processing_mode: summary.processing_mode || fallbackProcessingMode,
    blocked_reasons: blockedReasons,
  };
}

function updateSimulationOutboundState(result = simulationLastResult, phase = "") {
  const sendButton = $("#simulation-send-button");
  const status = $("#simulation-outbound-status");
  if (!sendButton || !status) return;
  const runtime = result?.runtime_capabilities || dashboard?.runtime_capabilities || {};
  const runtimePolicy = runtime.policy || {};
  const summary = lastSimulationOutboundSummary || (result
    ? resolveSimulationOutboundSummary(result, result.input_summary?.execution_mode !== "preview")
    : phase
      ? {
        status: phase,
        provider: runtimePolicy.provider,
        model: runtimePolicy.model,
        processing_mode: phase === "local" ? "local" : runtimePolicy.processing_mode,
      }
      : null);
  const policy = { ...runtimePolicy, ...(summary || {}) };
  const previewOnly = result?.input_summary?.execution_mode === "preview"
    || (result?.model_status === "preview_only" && summary?.processing_mode === "local");
  const confirmationRequired = Boolean(policy.confirmation_required);
  const processing = summary?.status === "processing";
  sendButton.disabled = confirmationRequired || processing;
  sendButton.setAttribute("aria-disabled", String(confirmationRequired || processing));
  sendButton.title = processing
    ? "正在处理本轮输入"
    : confirmationRequired
    ? "请先在隐私边界确认当前外发策略"
    : "点击后按当前策略处理本轮输入";
  renderOutboundStatus(
    "#simulation-outbound-status",
    previewOnly
      ? { ...summary, status: "local", processing_mode: "local" }
      : summary,
    runtimePolicy,
    { phase: previewOnly ? "local" : phase },
  );
}

function setSimulationStatus(kind, label) {
  const dot = $("#simulation-model-state");
  dot.className = `simulation-status-dot ${kind}`;
  $("#simulation-status-label").textContent = label;
}

function setSimulationStage(stage, completeAll = false) {
  const order = ["input", "retrieval", "estimate", "simulate", "select", "model"];
  const activeIndex = order.indexOf(stage);
  order.forEach((name, index) => {
    const node = $(`[data-stage="${name}"]`);
    node.classList.toggle("active", !completeAll && index === activeIndex);
    node.classList.toggle("complete", completeAll || index < activeIndex);
  });
}

function renderSimulationResult(result) {
  $(".simulation-state-pane").hidden = false;
  const decision = result.simulation_decision;
  renderSimulationState(decision);
  renderSimulationCandidates(decision);
  renderSimulationEvidence(decision.state_estimate);
  renderSimulationChart(decision);
  renderSimulationTrace();
  updateSimulationOutboundState(result);
}

function renderSimulationState(decision) {
  const before = decision.state_estimate.state;
  const after = decision.selected.after;
  const container = $("#simulation-state-metrics");
  container.replaceChildren();
  Object.entries(SIMULATION_STATE_META).forEach(([key, meta]) => {
    const delta = Number(after[key]) - Number(before[key]);
    const item = document.createElement("div");
    item.className = "state-metric";
    item.style.borderLeftColor = meta[1];
    const header = document.createElement("header");
    const label = document.createElement("span");
    label.textContent = meta[0];
    const origin = document.createElement("span");
    origin.textContent = decision.state_estimate.manual_override_dimensions.includes(key) ? "手动覆盖" : "系统估计";
    header.append(label, origin);
    const value = document.createElement("strong");
    value.textContent = Number(after[key]).toFixed(1);
    const deltaNode = document.createElement("span");
    deltaNode.className = `state-delta ${delta >= 0 ? "up" : "down"}`;
    deltaNode.textContent = `${delta >= 0 ? "+" : ""}${delta.toFixed(1)}`;
    value.append(deltaNode);
    const meter = document.createElement("div");
    meter.className = "state-meter";
    const fill = document.createElement("i");
    fill.style.width = `${after[key]}%`;
    fill.style.background = meta[1];
    meter.append(fill);
    item.append(header, value, meter);
    container.append(item);
  });
  const phase = $("#simulation-phase");
  phase.className = `phase-chip ui-badge ${decision.selected.phase_region}`;
  phase.dataset.variant = {
    integrated_stable: "success",
    cognitive_freeze: "info",
    emotional_flooding: "danger",
    chaotic_overload: "danger",
    exploration_window: "warning",
  }[decision.selected.phase_region] || "secondary";
  phase.textContent = SIMULATION_PHASE_LABELS[decision.selected.phase_region] || decision.selected.phase_region;
}

function renderSimulationEvidence(estimate) {
  $("#simulation-confidence").textContent = `置信度 ${Math.round(estimate.confidence * 100)}%`;
  const container = $("#simulation-evidence");
  container.replaceChildren();
  if (!(estimate.evidence || []).length) {
    const empty = document.createElement("p");
    empty.className = "simulation-placeholder";
    empty.textContent = "本轮没有足够证据，状态主要沿用基线。";
    container.append(empty);
    return;
  }
  estimate.evidence.forEach((evidence) => {
    const row = document.createElement("div");
    row.className = "evidence-row";
    const dimension = document.createElement("strong");
    dimension.textContent = SIMULATION_STATE_META[evidence.dimension]?.[0] || evidence.dimension;
    const description = document.createElement("span");
    description.textContent = evidence.description;
    const effect = document.createElement("em");
    effect.textContent = evidence.effect ? `${evidence.effect > 0 ? "+" : ""}${evidence.effect}` : evidence.source_type;
    row.append(dimension, description, effect);
    container.append(row);
  });
}

function renderSimulationCandidates(decision) {
  const container = $("#simulation-candidates");
  container.replaceChildren();
  decision.candidates.forEach((candidate) => {
    const item = document.createElement("article");
    item.className = `strategy-candidate${candidate.strategy === decision.selected_strategy ? " selected" : ""}${candidate.eligible ? "" : " ineligible"}`;
    const header = document.createElement("header");
    const name = document.createElement("strong");
    name.textContent = SIMULATION_STRATEGY_LABELS[candidate.strategy] || candidate.strategy;
    const score = document.createElement("span");
    score.textContent = Number(candidate.score).toFixed(2);
    header.append(name, score);
    const reason = document.createElement("p");
    reason.textContent = candidate.reason;
    const strip = document.createElement("div");
    strip.className = "strategy-action-strip";
    Object.values(candidate.action).forEach((value) => {
      const bar = document.createElement("i");
      bar.style.width = `${Math.max(2, Number(value) * 22)}px`;
      bar.title = String(value);
      strip.append(bar);
    });
    item.append(header, reason, strip);
    container.append(item);
  });
}

function renderSimulationChart(decision) {
  const svg = $("#simulation-chart");
  const fallback = [decision.state_estimate.state, decision.selected.after];
  const series = simulationHistory.length ? simulationHistory : fallback;
  const width = 560;
  const height = 210;
  const padding = 18;
  const x = (index) => series.length === 1 ? width / 2 : padding + index * ((width - padding * 2) / (series.length - 1));
  const y = (value) => height - padding - (Number(value) / 100) * (height - padding * 2);
  const lines = [25, 50, 75].map((value) => `<line x1="${padding}" y1="${y(value)}" x2="${width - padding}" y2="${y(value)}" stroke="#dfe6e2" stroke-dasharray="3 5"/>`).join("");
  const specs = [
    ["cognition_dominance", "#307ba6"],
    ["system_stability", "#2b8265"],
    ["relational_safety", "#b47722"],
    ["affect_intensity", "#bd554b"],
  ];
  const paths = specs.map(([key, color]) => {
    const points = series.map((state, index) => `${x(index)},${y(state[key])}`).join(" ");
    const dots = series.map((state, index) => `<circle cx="${x(index)}" cy="${y(state[key])}" r="3" fill="#fff" stroke="${color}" stroke-width="2"/>`).join("");
    return `<polyline points="${points}" fill="none" stroke="${color}" stroke-width="2.4" vector-effect="non-scaling-stroke"/>${dots}`;
  }).join("");
  svg.innerHTML = `${lines}${paths}`;
}

function renderSimulationChat() {
  const container = $("#simulation-chat-thread");
  container.replaceChildren();
  simulationTurns.forEach((turn) => {
    const message = document.createElement("div");
    message.className = `simulation-message ${turn.role}`;
    const role = document.createElement("small");
    role.textContent = turn.role === "user" ? "YOU" : turn.role === "assistant" ? "MODEL OUTPUT" : "SYSTEM";
    const content = document.createElement("span");
    content.textContent = turn.content;
    message.append(role, content);
    container.append(message);
  });
  container.scrollTop = container.scrollHeight;
}

function renderSimulationTrace() {
  const container = $("#simulation-trace-content");
  container.replaceChildren();
  if (!simulationLastResult) {
    const empty = document.createElement("p");
    empty.className = "simulation-placeholder";
    empty.textContent = "运行一次仿真后，这里会显示完整的数据链。";
    container.append(empty);
    return;
  }
  if (simulationResultStale) {
    const stale = document.createElement("p");
    stale.className = "simulation-placeholder stale-result";
    stale.textContent = "本轮输入、事件或规则已变化；旧载荷和安全日志已隐藏，请重新运行仿真。";
    container.append(stale);
    return;
  }
  if (simulationTraceTab === "payload") {
    renderSimulationPayloadSummary(container, simulationLastResult.llm_payload_preview || {});
    return;
  }
  if (simulationTraceTab === "safety") {
    const list = document.createElement("div");
    list.className = "trace-rule-list";
    (simulationLastResult.safety_notes || []).forEach((note, index) => {
      const row = document.createElement("div");
      row.className = "trace-rule-row";
      const code = document.createElement("code");
      code.textContent = `safety.${index + 1}`;
      const text = document.createElement("span");
      text.textContent = note;
      row.append(code, text);
      list.append(row);
    });
    container.append(list);
    return;
  }
  if (simulationTraceTab === "rules") {
    const list = document.createElement("div");
    list.className = "trace-rule-list";
    const decision = simulationLastResult.simulation_decision;
    const rows = [
      ["selected", `${SIMULATION_STRATEGY_LABELS[decision.selected_strategy] || decision.selected_strategy} · ${decision.selection_reason}`],
      ["estimate.rules", (decision.state_estimate.matched_rules || []).join("；") || "未命中特殊估计规则"],
      ["strategy.guards", (decision.selected.matched_rules || []).join("；") || "未触发状态守卫"],
      ["strategy.risks", (decision.selected.risk_flags || []).join("；") || "无风险标记"],
      ["profile.direct", `${decision.state_estimate.direct_profile_claim_ids.length} 条画像直接参与控制`],
      ["profile.ignored", `${decision.state_estimate.ignored_profile_claim_ids.length} 条画像因状态或置信度被排除`],
    ];
    rows.forEach(([key, value]) => {
      const row = document.createElement("div");
      row.className = "trace-rule-row";
      const code = document.createElement("code");
      code.textContent = key;
      const text = document.createElement("span");
      text.textContent = value;
      row.append(code, text);
      list.append(row);
    });
    container.append(list);
    return;
  }
  renderSimulationMemoryTrace(container, simulationLastResult.retrieved_context);
}

function renderSimulationPayloadSummary(container, payload) {
  const messages = Array.isArray(payload.messages) ? payload.messages : [];
  const result = simulationLastResult || {};
  const countMessages = (role) => messages.filter((item) => item.role === role);
  const messageSummary = (role) => {
    const selected = countMessages(role);
    return {
      count: selected.length,
      characters: selected.reduce((total, item) => total + String(item.content || "").length, 0),
      content: "正文默认隐藏",
    };
  };
  const retrieved = result.retrieved_context || {};
  const groups = [
    ["执行概览", {
      execution_mode: result.input_summary?.execution_mode || "unknown",
      processing_mode: result.outbound_summary?.processing_mode
        || (result.model_status === "preview_only" ? "local" : payload.execution_mode || "unknown"),
      model_status: result.model_status || "unknown",
      provider: payload.provider,
      model: payload.model,
      input_digest: result.input_digest || "未返回",
      model_call_attempted: Boolean(payload.model_call_attempted),
      model_connection_used: Boolean(payload.connected && payload.model_call_attempted),
    }],
    ["system", messageSummary("system")],
    ["context", {
      events: (retrieved.events || []).length,
      recent_events: (retrieved.recent_events || []).length,
      patterns: (retrieved.patterns || []).length,
      resources: (retrieved.resources || []).length,
      profile_claims: (retrieved.profile?.confirmed_claims || []).length,
      content: "召回正文默认隐藏",
    }],
    ["user", messageSummary("user")],
    ["strategy", {
      selected_strategy: result.simulation_decision?.selected_strategy || "未生成",
      candidate_count: (result.simulation_decision?.candidates || []).length,
      rule_override_keys: result.input_summary?.rule_override_keys || [],
    }],
    ["safety", {
      model_error: result.model_error || null,
      safety: result.safety || null,
      runtime_capabilities: payload.runtime_capabilities || null,
      raw_source: "默认不展示原始正文",
    }],
  ];
  const search = document.createElement("input");
  search.type = "search";
  search.className = "trace-payload-search";
  search.placeholder = "筛选载荷字段或值";
  search.setAttribute("aria-label", "筛选载荷字段或值");
  const groupList = document.createElement("div");
  const renderGroups = (query = "") => {
    groupList.replaceChildren();
    const normalized = query.trim().toLowerCase();
    groups.forEach(([title, value]) => {
      const serialized = JSON.stringify(value, null, 2);
      if (normalized && !(`${title}\n${serialized}`).toLowerCase().includes(normalized)) return;
      const details = document.createElement("details");
      details.className = "trace-payload-group";
      const summary = document.createElement("summary");
      summary.textContent = title;
      const body = document.createElement("pre");
      body.className = "trace-code";
      body.textContent = serialized;
      const copy = document.createElement("button");
      copy.type = "button";
      copy.className = "text-button";
      copy.textContent = "复制摘要";
      copy.addEventListener("click", async () => {
        await navigator.clipboard?.writeText(body.textContent);
        showToast("已复制载荷摘要");
      });
      details.append(summary, copy, body);
      groupList.append(details);
    });
    if (!groupList.children.length) {
      const empty = document.createElement("p");
      empty.className = "simulation-placeholder";
      empty.textContent = "没有匹配的载荷字段。";
      groupList.append(empty);
    }
  };
  search.addEventListener("input", () => renderGroups(search.value));
  container.append(wrapSearchInput(search), groupList);
  renderGroups();
  /*
   * The payload groups intentionally contain counts and redacted metadata.
   * Raw message bodies stay out of the ordinary LAB view even when a group is
   * expanded, so the trace remains useful without becoming a second export UI.
   */
}

function renderSimulationMemoryTrace(container, context) {
  const grid = document.createElement("div");
  grid.className = "trace-memory-grid";
  const items = [
    ...(context.events || []).map((item) => ({ type: "A · EVENT", title: item.title || "历史事件", text: item.content_hidden ? "正文因安全策略隐藏" : item.summary, reasons: item.similarity_reasons })),
    ...(context.recent_events || []).map((item) => ({ type: "A · RECENT", title: item.title || "近期事件", text: item.content_hidden ? "正文因安全策略隐藏" : item.summary, reasons: item.similarity_reasons })),
    ...(context.patterns || []).map((item) => ({ type: "E · PATTERN", title: item.pattern_name, text: item.hypothesis_notice, reasons: [`confidence ${item.confidence ?? "—"}`] })),
    ...(context.resources || []).map((item) => ({ type: "F · RESOURCE", title: item.name, text: item.effect || "已确认资源", reasons: [`match ${item.match_score}`] })),
    ...((context.profile || {}).confirmed_claims || []).slice(0, 5).map((item) => ({ type: "C · PROFILE", title: profileFieldLabel(item.field), text: item.claim, reasons: [`confidence ${item.confidence ?? "—"}`] })),
  ];
  if (!items.length) {
    const empty = document.createElement("p");
    empty.className = "simulation-placeholder";
    empty.textContent = "本轮没有召回可用于对话的长期记忆。";
    container.append(empty);
    return;
  }
  items.forEach((item) => {
    const node = document.createElement("article");
    node.className = "trace-memory-item";
    const type = document.createElement("small");
    type.textContent = item.type;
    const title = document.createElement("strong");
    title.textContent = item.title;
    const text = document.createElement("p");
    text.textContent = item.text ? truncate(item.text, 260) : "无正文";
    node.append(type, title, text);
    if ((item.reasons || []).length) {
      const list = document.createElement("ul");
      item.reasons.forEach((reason) => {
        const row = document.createElement("li");
        row.textContent = reason;
        list.append(row);
      });
      node.append(list);
    }
    grid.append(node);
  });
  container.append(grid);
}

async function loadPeopleArchive() {
  let requestToken = null;
  const isCurrent = () => requestToken && (
    typeof workbenchSession.isCurrentArchiveRequest === "function"
      ? workbenchSession.isCurrentArchiveRequest(requestToken)
      : workbenchSession.isCurrentPeopleArchiveRequest(requestToken)
  );
  peopleArchiveLoading = true;
  peopleArchiveError = null;
  renderPeopleArchive();
  try {
    await ensureWorkbenchStore();
    requestToken = typeof workbenchSession.beginArchiveRequest === "function"
      ? workbenchSession.beginArchiveRequest()
      : workbenchSession.beginPeopleArchiveRequest();
    const result = await api(`/api/archive?user_id=${encodeURIComponent(USER_ID)}`);
    if (!isCurrent()) return false;
    peopleArchiveData = result.person_archive || emptyPeopleArchiveData();
    rejectedReviewArchiveData = Array.isArray(result.rejected_reviews)
      ? result.rejected_reviews
      : [];
    stoppedUnderstandingArchiveData = (Array.isArray(result.records) ? result.records : [])
      .filter((item) => item.archive_reason === "user_retired"
        && item.can_restore_use
        && Boolean(stoppedUnderstandingKind(item)));
    return true;
  } catch (error) {
    if (error?.stale || (requestToken && !isCurrent())) return false;
    peopleArchiveError = error;
    return false;
  } finally {
    if (!requestToken || isCurrent()) {
      peopleArchiveLoading = false;
      renderPeopleArchive();
    }
  }
}

function emptyPeopleArchiveData() {
  return {
    active_suppressions: [],
    merge_history: [],
    archived_people: [],
    legacy_ignored_people: [],
    counts: {},
  };
}

function peopleArchiveName(person, fallback = "未命名人物") {
  return person?.canonical_name || person?.aliases?.[0] || fallback;
}

function personArchiveReasonLabel(reason) {
  return {
    identity_reassigned_without_evidence: "更换人物后已无其他身份依据",
    identity_reopened_without_evidence: "身份重开后已无其他身份依据",
    user_retired: "用户归档",
  }[reason] || "保留为历史记录";
}

function createPeopleArchiveEmpty(message) {
  const empty = document.createElement("p");
  empty.className = "people-archive-empty";
  empty.textContent = message;
  return empty;
}

function createPeopleArchiveRow({ title, status, meta, detail, action }) {
  const row = document.createElement("article");
  row.className = "people-archive-row";
  const copy = document.createElement("div");
  copy.className = "people-archive-row-copy";
  const heading = document.createElement("div");
  heading.className = "people-archive-row-heading";
  const name = document.createElement("strong");
  name.textContent = title;
  const tag = document.createElement("span");
  tag.className = "people-archive-tag ui-badge";
  tag.dataset.variant = "secondary";
  tag.textContent = status;
  heading.append(name, tag);
  const metaText = document.createElement("p");
  metaText.textContent = meta;
  copy.append(heading, metaText);
  if (detail) {
    const detailText = document.createElement("small");
    detailText.textContent = detail;
    copy.append(detailText);
  }
  row.append(copy);
  if (action) row.append(action);
  return row;
}

function renderPeopleArchiveList(target, items, emptyMessage, rowBuilder) {
  target.replaceChildren();
  if (!items.length) {
    target.append(createPeopleArchiveEmpty(emptyMessage));
    return;
  }
  items.forEach((item) => target.append(rowBuilder(item)));
}

function renderPeopleArchive() {
  const status = $("#people-archive-status");
  if (!status) return;
  status.replaceChildren();
  if (peopleArchiveLoading) {
    status.textContent = peopleArchiveData || rejectedReviewArchiveData.length
      ? "正在刷新当前记忆库的归档记录…"
      : "正在读取当前记忆库的归档记录…";
  } else if (peopleArchiveError) {
    const message = document.createElement("span");
    message.textContent = `读取失败：${peopleArchiveError.message || "本地请求失败"}。`;
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "secondary-button people-archive-retry";
    retry.textContent = "重试读取";
    retry.addEventListener("click", () => loadPeopleArchive());
    status.append(message, retry);
  } else {
    status.textContent = "归档只在本地读取；打开页面不会恢复记录、修改数据或调用模型。";
  }
  renderStoppedUnderstandingArchive();
  renderRejectedReviewArchive();
  const data = peopleArchiveData || emptyPeopleArchiveData();
  const counts = data.counts || {};
  $("#people-archive-suppression-count").textContent = String(counts.active_suppressions || 0);
  $("#people-archive-merge-count").textContent = String(counts.merge_history || 0);
  $("#people-archive-person-count").textContent = String(counts.archived_people || 0);
  $("#people-archive-legacy-count").textContent = String(counts.legacy_ignored_people || 0);

  renderPeopleArchiveList(
    $("#people-archive-suppressions"),
    data.active_suppressions || [],
    "当前没有停止提示的人物候选，无需处理。",
    (item) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "secondary-button people-archive-action";
      const isBusy = archiveRestoreBusyCandidateId === String(item.candidate_id);
      button.textContent = isBusy
        ? "正在恢复…"
        : item.can_restore ? "恢复到待判断" : "暂不可恢复";
      button.disabled = !item.can_restore || archiveRestoreBusyCandidateId !== null;
      button.setAttribute("aria-busy", isBusy ? "true" : "false");
      button.addEventListener("click", () => restoreArchivedIdentitySuppression(item));
      const eventTitles = (item.events || []).map((event) => event.title).filter(Boolean);
      return createPeopleArchiveRow({
        title: item.display_name || "未命名称呼",
        status: item.status_label || "不再提示",
        meta: `${item.event_count || 0} 条相关事件 · ${formatDate(item.created_at)}`,
        detail: eventTitles.length ? `相关经历：${eventTitles.slice(0, 3).join("、")}${eventTitles.length > 3 ? " 等" : ""}` : "原事件仍保留在记忆库中",
        action: button,
      });
    },
  );
  renderPeopleArchiveList(
    $("#people-archive-merges"),
    data.merge_history || [],
    "当前没有人物合并历史；完成合并后会在这里保留记录。",
    (item) => createPeopleArchiveRow({
      title: `${peopleArchiveName(item.merged_person)} → ${peopleArchiveName(item.survivor, "未知保留人物")}`,
      status: item.status_label || "已合并",
      meta: `${formatDate(item.created_at)} · 只读历史`,
      detail: item.reason || "两个记录经用户确认后合并",
    }),
  );
  renderPeopleArchiveList(
    $("#people-archive-people"),
    data.archived_people || [],
    "当前没有历史归档人物；人物被归档后会在这里保留原因。",
    (item) => createPeopleArchiveRow({
      title: peopleArchiveName(item),
      status: item.status_label || "已归档",
      meta: `${formatDate(item.archived_at || item.updated_at)} · 只读历史`,
      detail: personArchiveReasonLabel(item.archive_reason),
    }),
  );
  renderPeopleArchiveList(
    $("#people-archive-legacy"),
    data.legacy_ignored_people || [],
    "当前没有旧版不重要人物记录，无需处理。",
    (item) => createPeopleArchiveRow({
      title: peopleArchiveName(item),
      status: item.status_label || "旧版不重要",
      meta: `${formatDate(item.updated_at)} · 兼容数据，只读`,
      detail: "不会自动转换为当前人物候选的“不再提示”状态",
    }),
  );
  const archiveCounts = [
    stoppedUnderstandingArchiveData.length,
    rejectedReviewArchiveData.length,
    counts.active_suppressions || 0,
    counts.merge_history || 0,
    counts.archived_people || 0,
    counts.legacy_ignored_people || 0,
  ];
  const ready = !peopleArchiveLoading && !peopleArchiveError;
  const firstLoad = peopleArchiveLoading && !peopleArchiveData
    && !stoppedUnderstandingArchiveData.length && !rejectedReviewArchiveData.length;
  const allEmpty = $("#people-archive-all-empty");
  if (allEmpty) allEmpty.hidden = !ready || archiveCounts.some(Boolean);
  $$("#settings-archive-page .people-archive-section").forEach((section, index) => {
    section.hidden = firstLoad || (ready && archiveCounts[index] === 0);
  });
}

function stoppedUnderstandingKind(item) {
  if (item?.record_kind === "profile_claim") return "profile_claim";
  const memoryType = String(item?.memory_type || item?.type || "");
  if (["resource", "pattern_belief", "answer"].includes(memoryType)) return memoryType;
  return null;
}

function stoppedUnderstandingTypeLabel(kind) {
  return {
    resource: "资源",
    pattern_belief: "规律",
    answer: "回答",
    profile_claim: "画像",
  }[kind] || "理解";
}

function stoppedUnderstandingTitle(item, kind) {
  if (kind === "resource") return item.name || "未命名资源";
  if (kind === "pattern_belief") return item.pattern_name || item.summary || "未命名规律";
  if (kind === "answer") return item.answer_contents || "未命名回答";
  if (kind === "profile_claim") return item.claim || "未命名画像条目";
  return "未命名理解";
}

function stoppedUnderstandingRestoreCycleKey(item) {
  return [
    stoppedUnderstandingKind(item) || "understanding",
    String(item?.id || "unknown"),
    String(item?.lifecycle?.revision || item?.expected_revision || item?.expected_updated_at || "unknown"),
  ].join(":");
}

function renderStoppedUnderstandingArchive() {
  const target = $("#stopped-understanding-archive");
  const count = $("#stopped-understanding-count");
  if (!target || !count) return;
  const items = Array.isArray(stoppedUnderstandingArchiveData)
    ? stoppedUnderstandingArchiveData
    : [];
  count.textContent = String(items.length);
  target.replaceChildren();
  if (!items.length) {
    target.append(createPeopleArchiveEmpty("当前没有由你停用的理解，无需处理。"));
    return;
  }
  items.forEach((item) => {
    const kind = stoppedUnderstandingKind(item);
    if (!kind) return;
    const cycleKey = stoppedUnderstandingRestoreCycleKey(item);
    const button = document.createElement("button");
    button.type = "button";
    button.className = "secondary-button people-archive-action";
    const isBusy = stoppedUnderstandingRestoreBusyKeys.has(cycleKey);
    button.textContent = isBusy ? "正在恢复…" : "恢复使用";
    button.disabled = isBusy;
    button.setAttribute("aria-busy", String(isBusy));
    button.addEventListener("click", () => restoreStoppedUnderstanding(item));
    target.append(createPeopleArchiveRow({
      title: stoppedUnderstandingTitle(item, kind),
      status: stoppedUnderstandingTypeLabel(kind),
      meta: `${formatDate(item.lifecycle?.updated_at || item.updated_at)} · 已停用，历史仍保留`,
      detail: "恢复后只恢复这一条的使用资格，并登记相关理解待更新。",
      action: button,
    }));
  });
}

async function restoreStoppedUnderstanding(item) {
  const kind = stoppedUnderstandingKind(item);
  if (!kind || !item?.id || !item.can_restore_use) return;
  const cycleKey = stoppedUnderstandingRestoreCycleKey(item);
  if (stoppedUnderstandingRestoreBusyKeys.has(cycleKey)) return;
  const commandId = stoppedUnderstandingRestoreCommandIds.get(cycleKey)
    || newClientCommandId("understanding-restore-use");
  stoppedUnderstandingRestoreCommandIds.set(cycleKey, commandId);
  stoppedUnderstandingRestoreBusyKeys.add(cycleKey);
  renderStoppedUnderstandingArchive();
  const pathPrefix = {
    resource: "resources",
    pattern_belief: "patterns",
    answer: "answers",
    profile_claim: "profile/claims",
  }[kind];
  const revision = item.expected_revision
    ? { expected_revision: item.expected_revision }
    : { expected_updated_at: item.expected_updated_at };
  try {
    const result = await api(`/api/${pathPrefix}/${encodeURIComponent(item.id)}/lifecycle`, {
      method: "POST",
      body: JSON.stringify({
        user_id: USER_ID,
        action: "restore",
        command_id: commandId,
        ...revision,
      }),
    });
    const queryKey = {
      resource: "resources",
      pattern_belief: "graph",
      answer: "answers",
      profile_claim: "profile",
    }[kind];
    workbenchSession.markUnderstandingQueriesDirty([queryKey]);
    const refreshes = [loadPeopleArchive(), loadUnderstandingUpdateStatus({ force: true })];
    if (queryKey === "graph") {
      if ($("#view-graph")?.classList.contains("active")) refreshes.push(reloadGraphProjection());
    } else {
      refreshes.push(loadUnderstandingType(queryKey, { force: true }));
    }
    const [archiveRefreshed] = await Promise.all(refreshes);
    if (!archiveRefreshed) {
      showToast("已恢复使用，但归档刷新失败，请重试读取");
      return;
    }
    stoppedUnderstandingRestoreCommandIds.delete(cycleKey);
    showToast(result.message || "已恢复使用，相关理解等待你主动更新");
  } catch (error) {
    showApiError(error);
  } finally {
    stoppedUnderstandingRestoreBusyKeys.delete(cycleKey);
    renderStoppedUnderstandingArchive();
  }
}

function rejectedReviewTypeLabel(reviewType) {
  return {
    event_insight: "本次事件理解",
    resource_candidate: "资源候选",
    pattern_candidate: "反复规律",
    profile_candidate: "画像候选",
    single_event_answer: "回答",
    aggregate_answer: "跨事件回答",
  }[reviewType] || "候选理解";
}

function rejectedReviewActionLabel(action) {
  return {
    confirm: "确认",
    correct: "修正并确认",
    reject: "拒绝",
    retire: "停用",
    reopen: "重新打开",
    restore_to_pending: "恢复到待判断",
  }[action] || action || "历史操作";
}

function rejectedReviewHistory(item) {
  const details = document.createElement("details");
  details.className = "rejected-review-history";
  const summary = document.createElement("summary");
  summary.textContent = "查看历史";
  details.append(summary);
  const records = Array.isArray(item?.history?.review_records)
    ? item.history.review_records
    : [];
  if (!records.length) {
    const empty = document.createElement("p");
    empty.textContent = "这条兼容记录没有可显示的审核历史。";
    details.append(empty);
    return details;
  }
  const list = document.createElement("ol");
  records.forEach((record) => {
    const row = document.createElement("li");
    row.textContent = `${rejectedReviewActionLabel(record.action)} · ${formatDate(record.created_at)}`;
    list.append(row);
  });
  details.append(list);
  return details;
}

function rejectedReviewRestoreCycleKey(item) {
  return `${String(item?.record_kind || "record")}:${String(item?.id || "unknown")}:${String(item?.updated_at || "unknown-version")}`;
}

function renderRejectedReviewArchive() {
  const target = $("#rejected-review-archive");
  const count = $("#rejected-review-count");
  if (!target || !count) return;
  const items = Array.isArray(rejectedReviewArchiveData)
    ? rejectedReviewArchiveData
    : [];
  count.textContent = String(items.length);
  target.replaceChildren();
  if (!items.length) {
    target.append(createPeopleArchiveEmpty("当前没有被拒绝的理解或回答，无需处理。"));
    return;
  }
  items.forEach((item) => {
    const cycleKey = rejectedReviewRestoreCycleKey(item);
    const canRestore = Boolean(
      item.can_restore
      && Array.isArray(item.available_actions)
      && item.available_actions.includes("restore_to_pending"),
    );
    let action = null;
    if (canRestore) {
      action = document.createElement("div");
      action.className = "rejected-review-actions";
      const button = document.createElement("button");
      button.type = "button";
      button.className = "secondary-button people-archive-action";
      const isBusy = archiveReviewRestoreBusyKeys.has(cycleKey);
      button.textContent = isBusy ? "正在恢复…" : "恢复到待判断";
      button.disabled = isBusy;
      button.setAttribute("aria-busy", isBusy ? "true" : "false");
      button.addEventListener("click", () => restoreRejectedReview(item));
      action.append(button);
    }
    const row = createPeopleArchiveRow({
      title: item.title || item.content || "未命名记录",
      status: rejectedReviewTypeLabel(item.review_type),
      meta: `${formatDate(item.rejected_at || item.updated_at)} · ${Number(item.source_count || 0)} 条来源`,
      action,
    });
    row.classList.add("rejected-review-row");
    const copy = $(".people-archive-row-copy", row);
    const content = document.createElement("small");
    content.className = "rejected-review-content";
    content.textContent = item.content || "没有可显示的正文";
    copy.append(content, rejectedReviewHistory(item));
    target.append(row);
  });
}

async function restoreRejectedReview(item) {
  if (!item?.id || !item.can_restore) return;
  const cycleKey = rejectedReviewRestoreCycleKey(item);
  if (archiveReviewRestoreBusyKeys.has(cycleKey)) return;
  const commandId = archiveReviewRestoreCommandIds.get(cycleKey)
    || newClientCommandId("rejected-review-restore");
  archiveReviewRestoreCommandIds.set(cycleKey, commandId);
  archiveReviewRestoreBusyKeys.add(cycleKey);
  renderRejectedReviewArchive();
  const path = item.record_kind === "answer"
    ? `/api/answers/${encodeURIComponent(item.id)}/review`
    : `/api/insights/${encodeURIComponent(item.id)}/review`;
  try {
    const result = await api(path, {
      method: "POST",
      body: JSON.stringify({
        user_id: USER_ID,
        store_id: workbenchSession.storeId,
        action: "restore_to_pending",
        idempotency_key: commandId,
        expected_updated_at: item.updated_at,
      }),
    });
    const archiveRefreshed = await loadPeopleArchive();
    loadDashboard().catch(() => null);
    if (!archiveRefreshed) {
      showToast("已恢复到待判断，但归档刷新失败，请重试读取");
      return;
    }
    archiveReviewRestoreCommandIds.delete(cycleKey);
    showToast(result.message || "已恢复到待判断");
  } catch (error) {
    showApiError(error);
  } finally {
    archiveReviewRestoreBusyKeys.delete(cycleKey);
    renderRejectedReviewArchive();
  }
}

function peopleArchiveRestoreCycleKey(item) {
  const suppressionIds = (item?.suppression_ids || [])
    .map((value) => String(value || ""))
    .filter(Boolean)
    .sort();
  const cycleMarker = suppressionIds.length
    ? suppressionIds.join(":")
    : String(item?.created_at || "unknown-cycle");
  return `${String(item?.candidate_id || "unknown-candidate")}:${cycleMarker}`;
}

async function restoreArchivedIdentitySuppression(item) {
  if (!item?.candidate_id || !item.can_restore || archiveRestoreBusyCandidateId !== null) return;
  const candidateId = String(item.candidate_id);
  const cycleKey = peopleArchiveRestoreCycleKey(item);
  const commandId = archiveRestoreCommandIds.get(cycleKey)
    || newClientCommandId("identity-archive-restore");
  archiveRestoreCommandIds.set(cycleKey, commandId);
  archiveRestoreBusyCandidateId = candidateId;
  renderPeopleArchive();
  try {
    const result = await api(`/api/person-review/${encodeURIComponent(candidateId)}/resolve`, {
      method: "POST",
      body: JSON.stringify({
        user_id: USER_ID,
        action: "reopen",
        idempotency_key: commandId,
      }),
    });
    identityReviewData = null;
    const archiveRefreshed = await loadPeopleArchive();
    loadIdentityReview({ render: false }).catch(() => null);
    if (!archiveRefreshed) {
      showToast("已恢复到待判断，但归档刷新失败，请重试读取");
      return;
    }
    archiveRestoreCommandIds.delete(cycleKey);
    showToast(result.message || "已恢复到待判断");
  } catch (error) {
    showApiError(error);
  } finally {
    archiveRestoreBusyCandidateId = null;
    renderPeopleArchive();
  }
}

function showView(name) {
  const options = arguments[1] || {};
  if (!options.skipGuard && !guardUnderstandingNavigation()) return false;
  const legacyType = name === "answers" || name === "resources" ? name : null;
  const normalizedName = legacyType ? "profile" : name;
  const previousView = $(".view.active")?.id?.replace(/^view-/, "");
  if (previousView === "timeline") timelineController.captureAnchor($$("#timeline-events [data-item-id]"));
  if (previousView === "archive") sourceArchiveController.captureAnchor($$("#source-archive-list [data-item-id]"));
  if (previousView === "insights") captureReviewQueueAnchor(insightQueueStage);
  if (previousView === "timeline" && normalizedName !== "timeline") timelineController.disconnect();
  if (previousView === "archive" && normalizedName !== "archive") sourceArchiveController.disconnect();
  if (previousView === "insights" && normalizedName !== "insights") {
    reviewQueueControllers.get(insightQueueStage)?.disconnect();
  }
  if (normalizedName !== "graph" && $("#view-graph")?.classList.contains("active")) {
    eventJourneyOrigin = null;
    eventJourneyStack = [];
  }
  graphFilterUI?.closeAll?.();
  $$(".view").forEach((view) => view.classList.toggle("active", view.id === `view-${normalizedName}`));
  renderDashboardQueryStatus();
  let activeNavButton = null;
  $$(".nav-item").forEach((button) => {
    const active = button.dataset.view === normalizedName;
    button.classList.toggle("active", active);
    if (active) activeNavButton = button;
  });
  if (window.matchMedia("(max-width: 760px)").matches) {
    activeNavButton?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
  if (normalizedName === "profile") {
    const nextType = normalizeUnderstandingType(options.understandingType || legacyType || workbenchSession.getUnderstandingState().type);
    workbenchSession.setUnderstandingType(nextType);
    renderUnderstandingTypeTabs();
    loadUnderstandingType(nextType).then(() => {
      if (options.focus) focusUnderstandingTarget(nextType, options.focus.id);
    }).catch((error) => showApiError(error));
    loadUnderstandingUpdateStatus().then(() => {
      if (options.focusUpdate) focusUnderstandingUpdatePanel();
    }).catch((error) => showApiError(error, "更新状态读取失败"));
  }
  if (normalizedName === "graph" && workbenchSession.understandingQueryNeedsLoad("graph")) {
    reloadGraphProjection().catch((error) => showApiError(error, "图谱读取失败"));
  }
  if (normalizedName === "graph") {
    loadUnderstandingUpdateStatus().catch((error) => showApiError(error, "更新状态读取失败"));
  }
  if (normalizedName === "settings") {
    renderPeopleArchive();
    loadPeopleArchive().catch((error) => showApiError(error));
  }
  if (normalizedName === "reviewed") window.reviewedPreview?.render();
  const scrollRoot = pagedScrollRoot();
  if (normalizedName === "timeline") {
    if (!timelineController.state.items.length && timelineController.state.status === "idle") void reloadTimelinePage();
    window.queueMicrotask(() => {
      const isCurrent = () => $("#view-timeline")?.classList.contains("active");
      void restorePagedViewAnchor(
        timelineController,
        "#timeline-events",
        10,
        isCurrent,
        $("#timeline-sentinel"),
      );
    });
  } else if (normalizedName === "archive") {
    if (!sourceArchiveController.state.items.length && sourceArchiveController.state.status === "idle") void reloadSourceArchivePage();
    window.queueMicrotask(() => {
      const isCurrent = () => $("#view-archive")?.classList.contains("active");
      void restorePagedViewAnchor(
        sourceArchiveController,
        "#source-archive-list",
        10,
        isCurrent,
        $("#source-archive-sentinel"),
      );
    });
  } else if (normalizedName === "insights") {
    const restoreStage = insightQueueStage;
    window.queueMicrotask(() => {
      const isCurrent = () => $("#view-insights")?.classList.contains("active")
        && restoreStage === insightQueueStage;
      void restoreReviewQueueAnchorWithPaging(restoreStage, 10, isCurrent);
    });
  } else if (scrollRoot) {
    scrollRoot.scrollTop = 0;
  }
  return true;
}

async function restorePagedViewAnchor(
  controller,
  containerSelector,
  maxPages = 10,
  isCurrent = () => true,
  sentinel = null,
) {
  const findElement = (id) => $(`${containerSelector} [data-item-id="${CSS.escape(id)}"]`);
  return restorePagedListEntry({
    controller,
    findElement,
    maxPages,
    isCurrent,
    sentinel,
    onMissing: () => { pagedScrollRoot().scrollTop = 0; },
  });
}

function captureReviewQueueAnchor(stage) {
  const root = pagedScrollRoot();
  if (!root) return;
  const rootTop = root.getBoundingClientRect().top;
  const visible = $$("#insight-list [data-insight-id]").find((element) => element.getBoundingClientRect().bottom >= rootTop);
  const anchor = {
    id: visible?.dataset.insightId || null,
    offset: visible ? visible.getBoundingClientRect().top - rootTop : 0,
    scrollTop: root.scrollTop,
  };
  workbenchSession.state.review.anchorByStage.set(stage, anchor);
  const controller = reviewQueueControllers.get(stage);
  if (controller) controller.state.anchor = anchor;
}

async function restoreReviewQueueAnchorWithPaging(stage, maxPages = 10, isCurrent = () => true) {
  const anchor = workbenchSession.state.review.anchorByStage.get(stage);
  if (!anchor || !isCurrent()) return false;
  const controller = reviewQueueControllers.get(stage);
  if (!controller) return false;
  controller.state.anchor = anchor;
  const findElement = (id) => id
    ? $(`#insight-list [data-insight-id="${CSS.escape(id)}"]`)
    : null;
  return restorePagedListEntry({
    controller,
    findElement,
    maxPages,
    isCurrent,
    sentinel: $("#insight-list .paged-list-sentinel"),
    onMissing: () => { pagedScrollRoot().scrollTop = 0; },
  });
}

function chooseReviewEntryStage() {
  const counts = currentReviewStageCounts();
  if (!counts) return insightQueueStage;
  if (Number(counts[insightQueueStage] || 0) > 0) return insightQueueStage;
  return ["event", "resource", "pattern"].find((stage) => Number(counts[stage] || 0) > 0)
    || insightQueueStage;
}

function showArchiveGuide(title, message) {
  const existing = $("#archive-guide-modal");
  if (existing) existing.remove();
  const overlay = document.createElement("div");
  overlay.id = "archive-guide-modal";
  overlay.className = "modal-backdrop";
  overlay.innerHTML = `
    <div class="guide-modal" role="dialog" aria-modal="true" aria-labelledby="archive-guide-title">
      <p class="eyebrow">已写入本地</p>
      <h2 id="archive-guide-title">${escapeHtml(title)}</h2>
      <p>${escapeHtml(message)}</p>
      <div class="guide-actions">
        <button class="secondary-button" type="button" data-close>留在当前页</button>
        <button class="primary-button" type="button" data-go>去原始档案</button>
      </div>
    </div>`;
  document.body.append(overlay);
  $("[data-close]", overlay).addEventListener("click", () => overlay.remove());
  $("[data-go]", overlay).addEventListener("click", () => {
    overlay.remove();
    showView("archive");
  });
  overlay.addEventListener("click", (event) => {
    if (event.target === overlay) overlay.remove();
  });
  $("[data-go]", overlay).focus();
}

function showExtractionDraftReview(draft) {
  return new Promise((resolve) => {
    const existing = $("#extraction-draft-modal");
    if (existing) existing.remove();
    const overlay = document.createElement("div");
    overlay.id = "extraction-draft-modal";
    overlay.className = "modal-backdrop";
    const items = draft.input_summary?.items || [];
    const runtime = draft.input_summary?.runtime_capabilities || {};
    const runtimeActions = runtime.actions || {};
    const blockedReasons = [...new Set(runtimeActions.model_chat_blocked_reasons || [])];
    const extractionAllowed = runtimeActions.extraction_allowed !== false;
    const isReextract = draft.mode === "reextract";
    const actionName = isReextract ? "重新提取" : "提取";
    overlay.innerHTML = `
      <div class="guide-modal extraction-draft-modal" role="dialog" aria-modal="true" aria-labelledby="extraction-draft-title">
        <p class="eyebrow">写入前检查</p>
        <h2 id="extraction-draft-title">确认${actionName}这 ${Number(draft.input_summary?.count || items.length)} 条片段</h2>
        <p>${isReextract ? "系统会对照当前事件保留可靠身份，把不确定变化集中放入待判断；不会自动更新画像、回答、资源或仿真。" : "下面只是提取草稿。确认后才会创建事件、候选理解、人物关联和后处理结果。"}</p>
        <p class="inline-status ${extractionAllowed ? "success" : "error"}" data-draft-policy>
          ${extractionAllowed ? `当前策略允许提交${actionName}` : `当前不能写入：${escapeHtml(blockedReasons.join("；") || "运行策略未满足")}`}
        </p>
        <div class="draft-review-list"></div>
        <div class="guide-actions">
          <button class="secondary-button" type="button" data-draft-cancel>暂不写入</button>
          <button class="primary-button" type="button" data-draft-confirm ${extractionAllowed ? "" : "disabled"}>确认${actionName}</button>
        </div>
      </div>`;
    document.body.append(overlay);
    const list = $(".draft-review-list", overlay);
    items.forEach((item) => {
      const row = document.createElement("div");
      row.className = "draft-review-item";
      const title = document.createElement("strong");
      title.textContent = item.title || "未命名片段";
      const meta = document.createElement("span");
      meta.textContent = `${item.raw_ref || "本地片段"} · ${sensitivityLabel(item.sensitivity)} · ${item.content_length || 0} 字`;
      row.append(title, meta);
      list.append(row);
    });
    const close = (confirmed) => {
      overlay.remove();
      resolve(confirmed);
    };
    $("[data-draft-cancel]", overlay).addEventListener("click", () => close(false));
    $("[data-draft-confirm]", overlay).addEventListener("click", () => close(true));
    overlay.addEventListener("click", (event) => {
      if (event.target === overlay) close(false);
    });
    $("[data-draft-cancel]", overlay).focus();
  });
}

function showToast(message) {
  const toast = $("#toast");
  toast.textContent = message;
  toast.classList.add("visible");
  window.setTimeout(() => toast.classList.remove("visible"), 2400);
}

function sensitivityLabel(value) {
  return { normal: "普通", sensitive: "敏感", trauma: "创伤相关" }[value] || value;
}

function verificationLabel(memory) {
  if (memory.verification_status === "user_corrected") return "你修正过";
  if (memory.verification_status === "user_confirmed") return "你确认过";
  if (memory.origin === "system_extracted") return "系统整理，尚未复核";
  return "尚未复核";
}

function reviewReasonLabels(reasons = []) {
  const labels = {
    empty_content: "内容为空",
    encoding_anomaly: "可能有乱码",
    chunk_too_long: "片段过长",
    control_characters: "包含异常字符",
    sensitivity_review: "敏感内容",
  };
  return reasons.map((reason) => labels[reason] || reason);
}

function relationshipOptions() {
  return [
    ["important_undefined", "无法定义但是很重要的人"],
    ["other", "其他"],
    ["friend", "朋友"],
    ["family", "家人"],
    ["partner", "伴侣"],
    ["online_friend", "网友"],
    ["therapist", "咨询师"],
    ["mentor", "导师"],
    ["colleague", "同事"],
    ["pet", "宠物"],
    ["fictional_character", "虚构角色"],
  ];
}

function relationshipLabel(value) {
  return new Map(relationshipOptions()).get(value) || value || "其他";
}

function personStatusLabel(value) {
  return {
    active: "已确认",
    merged: "已合并",
    archived: "已归档",
    ignored: "不重要",
  }[value] || value || "已确认";
}

function closenessLabel(value) {
  return {
    1: "1 很远",
    2: "2 普通认识",
    3: "3 有影响",
    4: "4 亲近 / 重要",
    5: "5 核心人物",
  }[Number(value)] || "3 有影响";
}

function eventTimeValue(event) {
  return new Date(eventHasConfirmedDate(event) ? event.occurred_at : event.created_at || 0).getTime();
}

function eventHasConfirmedDate(event) {
  return Boolean(event?.occurred_at)
    && (!event.occurred_at_status || event.occurred_at_status === "valid");
}

function eventDateLabel(event) {
  if (eventHasConfirmedDate(event)) return formatDate(event.occurred_at, { dateOnly: true });
  if (["invalid", "future_pending"].includes(event?.occurred_at_status)) {
    return `日期待确认${event.occurred_at_raw ? `：${event.occurred_at_raw}` : ""}`;
  }
  return "未标注时间";
}

function formatDate(value, options = {}) {
  if (!value) return "未知时间";
  if (options.dateOnly) {
    return new Intl.DateTimeFormat("zh-CN", {
      year: "numeric",
      month: "short",
      day: "numeric",
    }).format(new Date(value));
  }
  return new Intl.DateTimeFormat("zh-CN", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(value));
}

$("#event-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/events", {
      method: "POST",
      body: JSON.stringify({
        user_id: USER_ID,
        title: $("#event-title").value,
        content: $("#event-content").value,
        sensitivity: $("#event-sensitivity").value,
      }),
    });
    event.target.reset();
    showToast("记录已保存到本地 SQLite");
    await loadDashboard();
    showArchiveGuide("记录已保存", "你可以到“原始档案”查看刚刚写入的内容，也可以在那里修改原文或继续提取整理。");
  } catch (error) {
    showApiError(error);
  }
});
$("#event-content")?.addEventListener("invalid", (event) => {
  event.preventDefault();
  setFieldError("content", "请填写记录内容");
});
$("#event-content")?.addEventListener("input", () => clearFieldError("content"));
$("#privacy-content")?.addEventListener("input", () => clearFieldError("privacy_content"));

$("#import-file").addEventListener("change", (event) => {
  selectedImportFile = event.target.files[0] || null;
  $("#import-file-name").textContent = selectedImportFile ? selectedImportFile.name : "选择文件";
});

$("#import-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!selectedImportFile) {
    showToast("请先选择一个 md、txt 或 json 文件");
    return;
  }
  const extension = selectedImportFile.name.split(".").pop()?.toLowerCase() || "";
  if (!["md", "txt", "json"].includes(extension)) {
    showToast("当前仅支持 md、txt、json");
    return;
  }

  try {
    const content = await selectedImportFile.text();
    const result = await api("/api/import", {
      method: "POST",
      body: JSON.stringify({
        user_id: USER_ID,
        filename: selectedImportFile.name,
        format: extension,
        content,
        sensitivity: $("#import-sensitivity").value,
      }),
    });
    renderImportResult(result);
    $("#import-form").reset();
    selectedImportFile = null;
    $("#import-file-name").textContent = "选择文件";
    showToast(`已导入 ${result.imported_count || 0} 条原始档案`);
    await loadDashboard();
    showArchiveGuide("原始档案已导入", "文件内容已经保存到本地。去“原始档案”可以搜索、修改，并选择需要提取的片段。");
  } catch (error) {
    showToast(error.message);
  }
});

$("#archive-review-tabs")?.addEventListener("click", (event) => {
  const button = event.target.closest("[data-archive-review-filter]");
  if (!button) return;
  sourceArchive.setFilter({ review: button.dataset.archiveReviewFilter });
  reloadSourceArchivePage({ queryChanged: true }).catch((error) => showApiError(error));
});

$("#archive-extraction-tabs")?.addEventListener("click", (event) => {
  const button = event.target.closest("[data-archive-extraction-filter]");
  if (!button) return;
  sourceArchive.setFilter({ extraction: button.dataset.archiveExtractionFilter });
  reloadSourceArchivePage({ queryChanged: true }).catch((error) => showApiError(error));
});

$("#archive-search")?.addEventListener("input", (event) => {
  sourceArchive.setSearch(event.target.value);
  window.clearTimeout(archiveSearchTimer);
  archiveSearchTimer = window.setTimeout(() => {
    reloadSourceArchivePage({ queryChanged: true }).catch((error) => showApiError(error));
  }, 180);
});

$("#source-archive-clear-search")?.addEventListener("click", () => {
  window.clearTimeout(archiveSearchTimer);
  sourceArchive.clearFilters();
  const input = $("#archive-search");
  if (input) {
    input.value = "";
    input.focus();
  }
  reloadSourceArchivePage({ queryChanged: true }).catch((error) => showApiError(error));
});

$("#source-archive-list")?.addEventListener("change", (event) => {
  if (!event.target.matches(".archive-select input")) return;
  sourceArchive.toggleSelection(event.target.value, event.target.checked);
  renderSourceArchive();
});

$("#archive-select-all")?.addEventListener("click", () => {
  sourceArchive.toggleSelectAll();
  renderSourceArchive();
});

$("#archive-extract-toggle")?.addEventListener("click", async () => {
  if (!sourceArchive.isSelectionMode()) {
    sourceArchive.enterSelectionMode();
    renderSourceArchive();
    return;
  }
  sourceArchive.cancelSelection();
  renderSourceArchive();
});

$("#archive-extract-confirm")?.addEventListener("click", async () => {
  const groups = sourceArchive.getSelectedGroups();
  const selectedModes = Object.entries(groups).filter(([, ids]) => ids.length);
  if (selectedModes.length > 1) {
    showToast("未提取档案和待重新提取档案需要分两次处理，请先只选择一种状态");
    return;
  }
  const [mode, ids] = selectedModes[0] || [];
  await runChunkExtraction(ids || [], mode || "initial");
});

$("#timeline-jump")?.addEventListener("submit", (event) => {
  event.preventDefault();
  const month = $("#timeline-jump-month").value;
  if (!month) return;
  const target = $(`.timeline-month-group[data-month="${CSS.escape(month)}"]`);
  if (!target) {
    showToast("这个月份暂时没有事件");
    return;
  }
  target.scrollIntoView({ behavior: "smooth", block: "center" });
  target.classList.add("jump-highlight");
  window.setTimeout(() => target.classList.remove("jump-highlight"), 1400);
});

$("#timeline-search")?.addEventListener("input", (event) => {
  timelineSearchQuery = event.target.value;
  window.clearTimeout(timelineSearchTimer);
  timelineSearchTimer = window.setTimeout(() => {
    reloadTimelinePage({ queryChanged: true }).catch((error) => showApiError(error));
  }, 180);
});

$("#timeline-search-clear")?.addEventListener("click", () => {
  window.clearTimeout(timelineSearchTimer);
  timelineSearchQuery = "";
  const search = $("#timeline-search");
  if (search) {
    search.value = "";
    search.focus();
  }
  reloadTimelinePage({ queryChanged: true }).catch((error) => showApiError(error));
});

bindPagedListEntry({ controller: timelineController, button: $("#timeline-load-more"), active: false });
bindPagedListEntry({ controller: sourceArchiveController, button: $("#source-archive-load-more"), active: false });

$("#generate-person-draft").addEventListener("click", async () => {
  if (!await guardPersonCardNavigation()) return;
  const button = $("#generate-person-draft");
  button.disabled = true;
  button.textContent = "整理中…";
  try {
    const organizedDraft = await api("/api/people/organize", {
      method: "POST",
      body: JSON.stringify({ user_id: USER_ID }),
    });
    // 先保存接口结果：即使 dashboard 刷新暂时失败，也不能丢掉待确认人物。
    personDraft = organizedDraft;
    personDraftDirty = Boolean((organizedDraft.people || []).length);
    let refreshError = null;
    try {
      const refreshResult = await refreshPeopleAfterWrite({ review: true, personId: null });
      if (!refreshResult.ok) refreshError = refreshResult.failures[0]?.reason || new Error("人物目录刷新失败");
    } catch (error) {
      refreshError = error;
    }
    // 刷新会重绘整页；重新写回本轮的权威结果，避免旧渲染覆盖待确认名单。
    personDraft = organizedDraft;
    graphFilter = "people";
    selectedPersonId = null;
    selectedPersonDraftId = (personDraft.people || [])[0]?.draft_id || null;
    updateGraphFilterTabs();
    showToast(personDraft.message || "人际关系已整理");
    renderGraph();
    if (refreshError) {
      showToast(`人物已整理，但概览刷新失败：${refreshError.message}`);
    }
  } catch (error) {
    showToast(error.message);
  } finally {
    button.disabled = false;
    button.textContent = "整理人际关系";
  }
});

async function runChunkExtraction(eventIds, mode = "initial") {
  const session = workbenchSession;
  const requestToken = session.beginRequest();
  const actionName = mode === "reextract" ? "重新提取" : "提取";
  if (!eventIds.length) {
    showToast("请先选择至少一个可提取片段");
    return;
  }
  if (guardOutboundAction()) return;
  sourceArchive.setActiveExtractionIds(eventIds);
  const button = $("#archive-extract-toggle");
  if (button) {
    button.disabled = true;
    button.textContent = "准备草稿…";
  }
  let extractionCommitted = false;
  try {
    const draftResult = await api("/api/extraction/draft", {
      method: "POST",
      body: JSON.stringify({ user_id: USER_ID, event_ids: eventIds, mode }),
    });
    extractionDraftId = draftResult.draft?.id || null;
    const draftStatus = $("#extraction-draft-status");
    if (draftStatus) {
      draftStatus.hidden = false;
      draftStatus.textContent = mode === "reextract"
        ? `已生成重新提取草稿：${eventIds.length} 条片段。确认后才会更新事件并登记影响。`
        : `已生成草稿：${eventIds.length} 条片段。确认提交后才会写入事件、洞察和人物。`;
    }
    const confirmed = await showExtractionDraftReview(draftResult.draft || {});
    if (!confirmed) {
      sourceArchive.setActiveExtractionIds([]);
      if (draftStatus) draftStatus.textContent = `草稿已保留，尚未改变正式记忆。再次点击“确认${actionName}”可重新检查。`;
      showToast("已暂不写入，草稿没有改变正式记忆");
      return;
    }
    if (!session.isCurrent(requestToken)) return;
    if (button) button.textContent = `正在${actionName}…`;
    sourceArchive.setProcessingIds(eventIds);
    resetExtractionStream(mode);
    let finalResult = null;
    await streamApi("/api/extraction/commit-stream", {
      user_id: USER_ID,
      draft_id: extractionDraftId,
      mode,
    }, {
      session,
      requestToken,
      run_started() {
        lastExtractionOutboundSummary = {
          ...lastExtractionOutboundSummary,
          status: "processing",
          batch_count: eventIds.length,
        };
        extractionStreamState.totalChunks = eventIds.length;
        extractionStreamState.totalSourceChunks = eventIds.length;
        renderExtractionStream();
      },
      chunk_started(payload) {
        extractionStreamState.currentChunk = payload;
        extractionStreamState.totalChunks = payload.total_chunks || eventIds.length;
        extractionStreamState.totalSourceChunks = payload.total_source_chunks || eventIds.length;
        extractionStreamState.remainingChunkIds = sourceArchive.getActiveExtractionIds();
        extractionStreamState.currentChars = 0;
        renderExtractionStream();
      },
      model_progress(payload) {
        extractionStreamState.currentChunk = payload;
        extractionStreamState.currentChars = payload.char_count || 0;
        renderExtractionStream();
      },
      async chunk_completed(payload) {
        if (payload.outbound_summary) {
          lastExtractionOutboundSummary = payload.outbound_summary;
        }
        extractionStreamState.currentChunk = payload;
        extractionStreamState.currentChars = 0;
        extractionStreamState.completedChunks = payload.chunk_index || extractionStreamState.completedChunks + 1;
        const outcomeValues = extractionOutcomeValues(payload.source_outcomes);
        const completedIds = outcomeValues.length
          ? outcomeValues
            .filter((item) => ["succeeded", "partial"].includes(item.status))
            .map((item) => item.source_id)
          : String(payload.chunk_id || "")
            .split(",")
            .map((item) => item.trim())
            .filter(Boolean);
        removeExtractionChunksByIds(completedIds);
        extractionStreamState.remainingChunkIds = sourceArchive.getActiveExtractionIds();
        extractionStreamState.items.push({
          chunkTitle: payload.chunk_title || "未命名片段",
          rawRef: payload.chunk_raw_ref || "",
          batchChunkCount: payload.batch_chunk_count || 1,
          eventCount: payload.created_event_count || 0,
          answerCount: payload.created_answer_count || 0,
          insightCount: payload.created_insight_count || 0,
          summaryText: mode === "reextract"
            ? reconciliationSummaryText(payload.reconciliation_summary || {})
            : "",
          events: payload.events || [],
          answers: payload.answers || [],
          insights: payload.insights || [],
          labels: [
            ...outcomeValues.map((item) => item.status === "failed"
              ? `失败：${item.error || item.error_code || item.source_id}`
              : `${item.source_id}：${reconciliationSummaryText(item.summary || {})}`),
            ...(payload.events || []).map((item) => `事件：${item.title || item.summary || "未命名事件"}`),
            ...(payload.answers || []).map((item) => `回答：${truncate(item.answer_contents || "", 52)}`),
            ...(payload.insights || []).map((item) => `洞察：${truncate(item.content || "", 52)}`),
          ],
        });
        renderExtractionStream();
        await loadDashboard();
      },
      run_completed(payload) {
        const progress = payload.progress && typeof payload.progress === "object" ? payload.progress : {};
        const completedBatches = Array.isArray(progress.completed_batches)
          ? progress.completed_batches.length
          : extractionStreamState.completedChunks;
        const failedBatches = Array.isArray(progress.failed_batches)
          ? progress.failed_batches.length
          : extractionStreamState.failedChunks;
        const pendingBatches = Array.isArray(progress.unprocessed_batches)
          ? progress.unprocessed_batches.length
          : 0;
        const totalBatches = Number(
          progress.total_batches || extractionStreamState.totalChunks || 0,
        );
        const outcomeValues = extractionOutcomeValues(
          progress.source_outcomes || payload.source_outcomes,
        );
        const incompleteSources = outcomeValues.filter(
          (item) => item.status && item.status !== "succeeded",
        ).length;
        const retryIds = retrySourceIdsFromProgress(
          progress,
          sourceArchive.getActiveExtractionIds(),
        );
        const partial = failedBatches > 0 || pendingBatches > 0 || incompleteSources > 0 || retryIds.length > 0;
        finalResult = {
          ...payload,
          outbound_summary: {
            ...(payload.outbound_summary || lastExtractionOutboundSummary || {}),
            status: partial ? "partial" : "completed",
            total_batches: totalBatches,
            completed_batch_count: completedBatches,
            failed_batch_count: failedBatches,
            pending_batch_count: pendingBatches,
          },
        };
        lastExtractionOutboundSummary = finalResult.outbound_summary;
        extractionStreamState.status = partial ? "error" : "completed";
        extractionStreamState.currentChunk = null;
        extractionStreamState.currentChars = 0;
        extractionStreamState.totalChunks = totalBatches || extractionStreamState.totalChunks;
        extractionStreamState.failedChunks = failedBatches;
        extractionStreamState.completedChunks = completedBatches;
        extractionStreamState.remainingChunkIds = partial
          ? retryIds
          : [];
        extractionStreamState.retryChunkIds = partial
          ? [...retryIds]
          : [];
        extractionStreamState.error = partial
          ? "部分批次未完成，已完成内容已经保留。"
          : "";
        renderExtractionStream();
        if (partial) {
          const failure = new Error(extractionStreamState.error);
          failure.code = "partial_success";
          failure.payload = finalResult;
          throw failure;
        }
        return false;
      },
      run_error(payload) {
        const failure = new Error(payload.error || payload.message || "流式提取失败");
        failure.code = payload.error_code || "request_failed";
        failure.field = payload.field || null;
        failure.payload = payload;
        throw failure;
      },
    });
    if (!session.isCurrent(requestToken)) return;
    const result = finalResult;
    if (!result) throw new Error("流式提取未返回最终结果");
    extractionCommitted = true;
    renderExtractionResult(result);
    await loadDashboard();
    showToast(mode === "reextract"
      ? `重新提取完成：${reconciliationSummaryText(result.reconciliation_summary || {})}`
      : `已整理 ${result.created_event_count || result.created_count || 0} 条事件、保存 ${result.created_answer_count || 0} 条回答，需要判断的理解已单独收好`);
  } catch (error) {
    if (!session.isCurrent(requestToken)) return;
    const progress = error?.payload?.progress && typeof error.payload.progress === "object"
      ? error.payload.progress
      : {};
    const retryChunkIds = retrySourceIdsFromProgress(
      progress,
      extractionStreamState?.remainingChunkIds || sourceArchive.getActiveExtractionIds(),
    );
    const completedBatches = Array.isArray(progress.completed_batches)
      ? progress.completed_batches.length
      : extractionStreamState?.completedChunks || 0;
    const failedBatchList = Array.isArray(progress.failed_batches)
      ? progress.failed_batches
      : [];
    const pendingBatchList = Array.isArray(progress.unprocessed_batches)
      ? progress.unprocessed_batches
      : [];
    const totalBatches = Number(
      progress.total_batches || extractionStreamState?.totalChunks || 0,
    );
    if (extractionStreamState) {
      extractionStreamState.totalChunks = totalBatches || extractionStreamState.totalChunks;
      extractionStreamState.completedChunks = completedBatches;
      extractionStreamState.failedChunks = failedBatchList.length
        ? failedBatchList.length
        : Math.min(
          1,
          Math.max(
            0,
            (extractionStreamState.totalChunks || 0) - extractionStreamState.completedChunks,
          ),
        );
    }
    const completedCount = extractionStreamState?.completedChunks || completedBatches;
    const failedCount = extractionStreamState?.failedChunks || failedBatchList.length;
    const pendingCount = pendingBatchList.length
      || Math.max(0, (totalBatches || 0) - completedCount - failedCount);
    const partial = completedCount > 0 && (failedCount > 0 || pendingCount > 0);
    const status = partial ? "partial" : outboundPolicyBlocked(error) ? "blocked" : "failed";
    const countSummary = {
      total_batches: totalBatches,
      completed_batch_count: completedCount,
      failed_batch_count: failedCount,
      pending_batch_count: pendingCount,
      operation_id: error?.payload?.operation_id,
    };
    sourceArchive.clearProcessing();
    sourceArchive.setActiveExtractionIds([]);
    lastExtractionOutboundSummary = {
      ...outboundErrorSummary(error, {
        status,
        processingMode: "external",
        extra: countSummary,
      }),
      ...(error?.payload?.outbound_summary || {}),
      ...countSummary,
      status,
    };
    if (extractionStreamState) {
      extractionStreamState.status = "error";
      extractionStreamState.error = error.message;
      extractionStreamState.retryChunkIds = retryChunkIds;
      extractionStreamState.currentChunk = null;
      renderExtractionStream();
    } else {
      renderExtractionStream();
    }
    const errorResult = error?.code === "partial_success" && error?.payload
      ? error.payload
      : reextractionResultFromRunError(
        error?.payload,
        mode,
        lastExtractionOutboundSummary,
      );
    if (errorResult) {
      extractionDraftId = null;
      renderExtractionResult(errorResult);
      loadDashboard().catch(() => null);
    }
    showApiError(error);
  } finally {
    if (!session.isCurrent(requestToken)) return;
    if (button) {
      button.disabled = false;
      button.textContent = "提取 / 重新提取";
    }
    if (extractionCommitted) {
      sourceArchive.resetExtraction();
      extractionDraftId = null;
    }
    renderSourceArchive();
  }
}

async function loadModelSettings() {
  const settings = await api("/api/model/settings");
  $("#model-provider").value = settings.model.provider;
  $("#model-base-url").value = settings.model.base_url;
  $("#model-name").value = settings.model.model;
  $("#model-extraction-name").value = settings.extraction_model.model;
  $("#model-enabled").checked = settings.model.enabled;
  $("#model-network-enabled").checked = settings.model.network_enabled;
  $("#model-thinking-toggle").checked = settings.model.enable_thinking;
  $("#model-extraction-thinking").checked = settings.extraction_model.enable_thinking;
  $("#model-key-status").textContent = settings.has_api_key ? "已保存密钥；无需重复填写。" : "尚未配置密钥，请填写后保存。";
}

$("#model-settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/model/settings", {
      method: "POST",
      body: JSON.stringify({
        enable_thinking: $("#model-thinking-toggle").checked,
        provider: $("#model-provider").value,
        base_url: $("#model-base-url").value,
        model: $("#model-name").value,
        extraction_model: $("#model-extraction-name").value,
        api_key: $("#model-api-key").value,
        enabled: $("#model-enabled").checked,
        network_enabled: $("#model-network-enabled").checked,
        extraction_enable_thinking: $("#model-extraction-thinking").checked,
      }),
    });
    $("#model-api-key").value = "";
    showToast("模型配置已保存；可以继续配置外发权限或开始提取");
    await loadModelSettings();
    await loadDashboard();
  } catch (error) {
    showToast(error.message);
  }
});

$("#memory-store-create-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = $("#memory-store-name");
  await runMemoryStoreMutation(
    async () => {
      const result = await api("/api/memory-store/versions", {
        method: "POST",
        body: JSON.stringify({ user_id: USER_ID, name: input?.value || "" }),
      });
      if (input) input.value = "";
      return result;
    },
    "新的空记忆库版本已创建",
  );
});

$("#answer-create-button")?.addEventListener("click", () => {
  const form = $("#answer-create-form");
  if (!form) return;
  form.hidden = false;
  renderAnswerEvidenceOptions($("#answer-create-evidence-events"));
  $("#answer-create-content")?.focus();
});

$("#answer-create-cancel")?.addEventListener("click", () => {
  const form = $("#answer-create-form");
  if (!form) return;
  form.reset();
  form.hidden = true;
});

$("#answer-create-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const save = $("button[type=submit]", form);
  save.disabled = true;
  try {
    await api("/api/answers", {
      method: "POST",
      body: JSON.stringify({
        user_id: USER_ID,
        answer_contents: $("#answer-create-content", form).value,
        evidence_text: $("#answer-create-evidence", form).value,
        answer_scope: $("#answer-create-scope", form).value,
        answer_type: $("#answer-create-type", form).value,
        evidence_event_ids: [...$("#answer-create-evidence-events", form).selectedOptions].map((option) => option.value),
      }),
    });
    form.reset();
    form.hidden = true;
    answerEditingState = null;
    showToast("回答记忆已保存");
    await refreshUnderstandingAfterWrite("answers", ["graph", "profile"]);
  } catch (error) {
    showApiError(error);
    $("#answer-create-content", form)?.focus();
  } finally {
    save.disabled = false;
  }
});

$("#metacognition-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/profile/claims/manual", {
      method: "POST",
      body: JSON.stringify({
        user_id: USER_ID,
        section: "metacognition_system",
        field: $("#metacognition-field").value,
        claim: $("#metacognition-claim").value,
      }),
    });
    event.target.reset();
    selectedProfileSection = "metacognition_system";
    workbenchSession.setUnderstandingProfileSection(selectedProfileSection);
    showToast("这条互动偏好已保存");
    await refreshUnderstandingAfterWrite("profile", ["graph"]);
  } catch (error) {
    showToast(error.message);
  }
});

$("#privacy-settings-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/privacy/settings", {
      method: "POST",
      body: JSON.stringify({
        user_id: USER_ID,
        model_enabled: $("#privacy-model-enabled").checked,
        network_enabled: $("#privacy-network-enabled").checked,
        allow_raw_source: $("#privacy-raw-source").checked,
        forbid_person_name_outbound: $("#privacy-forbid-person-name").checked,
        acknowledge_policy: $("#privacy-policy-acknowledgement").checked,
      }),
    });
    showToast("外发策略已保存到本地");
    await loadDashboard();
  } catch (error) {
    showApiError(error);
  }
});

$("#privacy-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const result = await api("/api/privacy/preview", {
      method: "POST",
      body: JSON.stringify({
        user_id: USER_ID,
        content: $("#privacy-content").value,
        sensitivity: $("#privacy-sensitivity").value,
        explicit_consent: $("#privacy-consent").checked,
      }),
    });
    const panel = $("#privacy-result");
    panel.hidden = false;
    panel.className = `privacy-result ${result.allowed ? "allowed" : "blocked"}`;
    panel.replaceChildren();
    const status = document.createElement("strong");
    status.textContent = result.allowed ? "允许进入模型网关" : "当前已阻断";
    const preview = document.createElement("pre");
    preview.textContent = result.redacted_text;
    const reason = document.createElement("small");
    reason.textContent = result.blocked_reasons.length
      ? result.blocked_reasons.join("；")
      : `已脱敏字段：${result.redactions.join("、") || "无"}`;
    panel.append(status, preview, reason);
  } catch (error) {
    if (error.field === "content") setFieldError("privacy_content", error.message);
    else showApiError(error);
  }
});

$("#simulation-chat-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  await runSimulation(true);
});

$("#simulation-preview-button").addEventListener("click", async () => {
  await runSimulation(false);
});

$("#simulation-message")?.addEventListener("input", () => {
  clearFieldError("message");
  invalidateSimulationResult();
});
$("#simulation-current-event")?.addEventListener("change", () => {
  invalidateSimulationResult();
  renderSimulationEventOptions();
});
$("#simulation-event-clear")?.addEventListener("click", () => {
  const select = $("#simulation-current-event");
  if (!select) return;
  select.value = "";
  invalidateSimulationResult();
  renderSimulationEventOptions();
  select.focus();
});
$("#simulation-event-search")?.addEventListener("input", (event) => {
  simulationEventQuery = event.target.value;
  renderSimulationEventOptions();
});
$("#simulation-trauma-consent")?.addEventListener("change", invalidateSimulationResult);

$("#simulation-reset-rules").addEventListener("click", () => {
  applySimulationRuleControls(simulationRules);
  if (simulationLastResult && $("#simulation-message").value.trim()) runSimulation(false, { silent: true });
});

$$('.simulation-rule-pane input[type="range"]').forEach((input) => {
  input.addEventListener("input", () => {
    updateSimulationRuleOutputs();
    window.clearTimeout(simulationRuleTimer);
    if (!simulationLastResult || !$("#simulation-message").value.trim()) return;
    simulationRuleTimer = window.setTimeout(() => runSimulation(false, { silent: true }), 260);
  });
});

$$('[data-simulation-tab]').forEach((button) => {
  button.addEventListener("click", () => {
    simulationTraceTab = button.dataset.simulationTab;
    $$('[data-simulation-tab]').forEach((item) => item.classList.toggle("active", item === button));
    renderSimulationTrace();
  });
});

mountUnderstandingPanels();
renderUnderstandingTypeTabs();
$$('[data-understanding-type]').forEach((button) => {
  button.addEventListener("click", () => {
    showView("profile", { understandingType: button.dataset.understandingType });
  });
  button.addEventListener("keydown", (event) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const tabs = $$('[data-understanding-type]');
    const currentIndex = tabs.indexOf(button);
    const nextIndex = event.key === "Home"
      ? 0
      : event.key === "End"
        ? tabs.length - 1
        : (currentIndex + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
    tabs[nextIndex]?.focus();
    tabs[nextIndex]?.click();
  });
});

updateSimulationOutboundState();

$("#understanding-update-button")?.addEventListener("click", () => {
  const action = currentUnderstandingUpdateView().primaryAction.action;
  if (action === "continue") {
    retryUnderstandingUpdate();
    return;
  }
  if (action === "start") runUnderstandingUpdate();
});
$("#understanding-update-cancel")?.addEventListener("click", cancelUnderstandingUpdate);
$("#understanding-update-review-link")?.addEventListener("click", () => showView("insights"));
$("#graph-understanding-update-link")?.addEventListener("click", () => {
  showView("profile", { focusUpdate: true });
});

$("#insight-stage-tabs")?.addEventListener("click", (event) => {
  const button = event.target.closest("[data-insight-stage]");
  if (!button) return;
  captureReviewQueueAnchor(insightQueueStage);
  insightQueueStage = activateReviewStage(button.dataset.insightStage);
  renderInsights();
  if (!workbenchSession.state.review.anchorByStage.has(insightQueueStage)) pagedScrollRoot().scrollTop = 0;
  const restoreStage = insightQueueStage;
  const restoreCurrentStage = () => restoreStage === insightQueueStage
    && $("#view-insights")?.classList.contains("active");
  if (workbenchSession.state.review.itemsByStage.has(insightQueueStage)) {
    void restoreReviewQueueAnchorWithPaging(restoreStage, 10, restoreCurrentStage);
  } else {
    loadReviewQueue(insightQueueStage)
      .then(() => restoreReviewQueueAnchorWithPaging(restoreStage, 10, restoreCurrentStage))
      .catch((error) => showApiError(error));
  }
});

bindApplicationNavigation($$("[data-view]"), {
  guard: guardPersonCardNavigation,
  beforeNavigate: async (button) => {
    if (button.dataset.view === "insights") {
      reviewEntryPending = !dashboard;
      const stage = chooseReviewEntryStage();
      if (stage !== insightQueueStage) {
        captureReviewQueueAnchor(insightQueueStage);
        insightQueueStage = activateReviewStage(stage);
        renderInsights();
        if (!workbenchSession.state.review.itemsByStage.has(stage)) {
          loadReviewQueue(stage).catch((error) => showApiError(error));
        }
      }
    }
  },
  navigate: (view) => showView(view),
  getTarget: (id) => document.getElementById(id),
  schedule: requestAnimationFrame,
});
$$(".empty-state-actions [data-scroll-target]:not([data-view])").forEach((button) =>
  button.addEventListener("click", () => {
    document.getElementById(button.dataset.scrollTarget)?.scrollIntoView({ block: "start", behavior: "smooth" });
  })
);
window.addEventListener("beforeunload", (event) => {
  const understandingDirty = understandingEditorHasChanges();
  const peopleDirty = peopleWorkbenchHasUnsavedChanges();
  if (!understandingDirty && !peopleDirty) return;
  event.preventDefault();
  event.returnValue = understandingDirty && peopleDirty
    ? "理解内容和人物工作台还有未保存的修改"
    : understandingDirty
    ? "理解内容还有未保存的修改"
    : "人物工作台还有未保存的修改";
});
$("#sidebar-toggle")?.addEventListener("click", () => {
  const shell = $(".app-shell");
  const toggle = $("#sidebar-toggle");
  const collapsed = shell.classList.toggle("sidebar-collapsed");
  toggle.setAttribute("aria-expanded", String(!collapsed));
  toggle.setAttribute("aria-label", collapsed ? "展开侧边栏" : "收起侧边栏");
  $(".sidebar-toggle-glyph", toggle).style.transform = collapsed ? "rotate(180deg)" : "";
});
graphFilterUI.bind();
$$("[data-graph-filter]").forEach((button) =>
  button.addEventListener("click", async () => {
    if (!await guardPersonCardNavigation()) return;
    graphFilterUI.closeAll();
    graphFilter = button.dataset.graphFilter;
    if (graphFilter === "people") {
      personReviewTab = "people";
      personSurface = "list";
      personMobileDetailOpen = false;
      identityMobileDetailOpen = false;
      selectedIdentityCandidateId = null;
      loadPeopleWorkspace().catch((error) => showToast(error.message));
      loadIdentityReview({ render: false }).catch((error) => showToast(error.message));
    }
    resetGraphSelection();
    updateGraphFilterTabs();
    renderGraph();
  })
);
$("#graph-pattern-toggle")?.addEventListener("click", () => {
  graphPatternPanelUserToggled = true;
  graphPatternPanelCollapsed = !graphPatternPanelCollapsed;
  renderGraph();
});

window.addEventListener("resize", () => {
  if ($("#view-graph").classList.contains("active")) renderGraph();
});
window.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || !$("#node-detail")?.querySelector(".graph-detail-nav")) return;
  $("#node-detail .graph-detail-nav button")?.click();
});
window.addEventListener("pointermove", handleGraphPointerMove);
window.addEventListener("pointerup", handleGraphPointerUp);
window.addEventListener("pointercancel", handleGraphPointerUp);
$("#graph-canvas").addEventListener("wheel", handleGraphWheel, { passive: false });
$("#graph-canvas").addEventListener("dblclick", resetGraphViewport);

loadIconSprite().catch((error) => showToast(error.message));
loadModelSettings().catch((error) => { $("#model-key-status").textContent = error.message; });
if (window.psyWorkbenchHost) {
  const back = document.createElement("a");
  back.href = "/demo/network-reference-replica.html?dataset=live&view=discovery";
  back.textContent = "返回 DSH 记忆概览";
  document.querySelector(".sidebar-footer").before(back);
  const view = new URLSearchParams(location.search).get("view");
  if (["privacy", "archive", "insights", "settings", "today"].includes(view)) showView(view);
}

loadDashboard().catch((error) => {
  $("#db-state").textContent = "连接失败";
  showToast(error.message);
});

loadSimulationRules().catch((error) => {
  setSimulationStatus("error", "规则读取失败");
  showToast(error.message);
});
