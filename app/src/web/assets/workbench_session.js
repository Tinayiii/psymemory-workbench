(function (root, factory) {
  "use strict";
  const exported = factory();
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (root) {
    root.createWorkbenchSession = exported.createWorkbenchSession;
    root.createUndoWindow = exported.createUndoWindow;
  }
})(typeof globalThis === "undefined" ? this : globalThis, function () {
  "use strict";

  function createUndoWindow(options) {
    const config = options || {};
    const schedule = config.setTimeout || setTimeout;
    const cancel = config.clearTimeout || clearTimeout;
    let active = null;
    let timer = null;

    function clearActive() {
      if (timer !== null) cancel(timer);
      timer = null;
      active = null;
    }

    return {
      get active() {
        return active;
      },
      start(key, callback, durationMs) {
        clearActive();
        const duration = Number.isFinite(durationMs) ? Math.max(0, durationMs) : 10000;
        const item = {
          key: String(key),
          expiresAt: Date.now() + duration,
          callback,
        };
        active = item;
        timer = schedule(() => {
          if (active === item) clearActive();
        }, duration);
        return { key: item.key, expiresAt: item.expiresAt };
      },
      undo(key) {
        if (!active || active.key !== String(key)) return false;
        const callback = active.callback;
        clearActive();
        if (typeof callback === "function") callback();
        return true;
      },
      cancel(key) {
        if (key !== undefined && (!active || active.key !== String(key))) return false;
        clearActive();
        return true;
      },
      reset() {
        clearActive();
      },
    };
  }

  function createWorkbenchSession(options) {
    const initialStoreId = options && options.storeId ? String(options.storeId) : null;
    let storeId = initialStoreId;
    let generation = 0;
    let storeInitializationPromise = null;
    const understandingQueryKeys = ["profile", "answers", "resources", "graph"];
    const workbenchQueryKeys = ["dashboard", "chunks"];
    const peopleQueryKeys = ["people", "person-review"];
    const queryKeys = [...understandingQueryKeys, ...workbenchQueryKeys, ...peopleQueryKeys];
    const undoWindow = createUndoWindow(options);
    const createPagedCollectionState = () => ({
      items: [], cursor: null, generation: null, queryKey: "", requestGeneration: 0,
      status: "idle", error: null, total: null, selectableTotal: null, anchor: null,
    });
    const reviewState = {
      stage: "event",
      status: "idle",
      error: null,
      requestGeneration: 0,
      archiveRequestGeneration: 0,
      generation: null,
      cursorByStage: new Map(),
      itemsByStage: new Map(),
      stageCounts: null,
      restoreCommandIds: new Map(),
      deferCommandIds: new Map(),
      reviewCommandIds: new Map(),
      draftsByInsight: new Map(),
      resourceDraftsByInsight: new Map(),
      editingInsightIds: new Set(),
      loadingStages: new Set(),
      errorByStage: new Map(),
      portEvidenceByInsight: new Map(),
      portEvidenceRequestGeneration: new Map(),
      anchorByStage: new Map(),
    };

    const state = {
      cache: new Map(),
      draft: null,
      selected: new Set(),
      identity: {
        selectedPersonId: null,
        selectedCandidateIds: new Set(),
        selectedMentionIds: new Map(),
        reassignDrafts: new Map(),
        managementRequestGeneration: 0,
        mergeRequestGeneration: 0,
        cursor: null,
        generation: null,
      },
      review: reviewState,
      timeline: createPagedCollectionState(),
      sourceArchive: createPagedCollectionState(),
      peopleArchive: { requestGeneration: 0 },
      simulation: { history: [], turns: [], lastResult: null },
      query: { timeline: "", people: "", graph: "", archive: "" },
      understanding: {
        type: "profile",
        profileSection: "emotion_dynamics",
        focus: null,
      },
      understandingUpdate: {
        status: null,
        operation: null,
        error: null,
        statusRequestGeneration: 0,
        operationGeneration: 0,
        actionGeneration: 0,
        actionKind: null,
        actionOperationId: null,
        confirming: false,
        operationRevisions: new Map(),
        commandIds: new Map(),
        statusDirty: true,
        statusLoading: false,
        running: false,
      },
      queries: new Map(
        queryKeys.map((key) => [key, {
          data: null,
          status: "idle",
          dirty: true,
          error: null,
          requestGeneration: 0,
        }]),
      ),
    };

    function token() {
      return { storeId, generation };
    }

    function clearState() {
      state.cache.clear();
      state.draft = null;
      state.selected.clear();
      state.identity = {
        selectedPersonId: null,
        selectedCandidateIds: new Set(),
        selectedMentionIds: new Map(),
        reassignDrafts: new Map(),
        managementRequestGeneration: 0,
        mergeRequestGeneration: 0,
        cursor: null,
        generation: null,
      };
      state.peopleArchive = { requestGeneration: 0 };
      state.timeline = createPagedCollectionState();
      state.sourceArchive = createPagedCollectionState();
      reviewState.stage = "event";
      reviewState.status = "idle";
      reviewState.error = null;
      reviewState.requestGeneration = 0;
      reviewState.archiveRequestGeneration = 0;
      reviewState.generation = null;
      reviewState.cursorByStage.clear();
      reviewState.itemsByStage.clear();
      reviewState.stageCounts = null;
      reviewState.restoreCommandIds.clear();
      reviewState.deferCommandIds.clear();
      reviewState.reviewCommandIds.clear();
      reviewState.draftsByInsight.clear();
      reviewState.resourceDraftsByInsight.clear();
      reviewState.editingInsightIds.clear();
      reviewState.loadingStages.clear();
      reviewState.errorByStage.clear();
      reviewState.portEvidenceByInsight.clear();
      reviewState.portEvidenceRequestGeneration.clear();
      reviewState.anchorByStage.clear();
      state.simulation = { history: [], turns: [], lastResult: null };
      state.query = { timeline: "", people: "", graph: "", archive: "" };
      state.understanding = {
        type: "profile",
        profileSection: "emotion_dynamics",
        focus: null,
      };
      state.understandingUpdate = {
        status: null,
        operation: null,
        error: null,
        statusRequestGeneration: 0,
        operationGeneration: 0,
        actionGeneration: 0,
        actionKind: null,
        actionOperationId: null,
        confirming: false,
        operationRevisions: new Map(),
        commandIds: new Map(),
        statusDirty: true,
        statusLoading: false,
        running: false,
      };
      [...state.queries.keys()]
        .filter((key) => !queryKeys.includes(key))
        .forEach((key) => state.queries.delete(key));
      queryKeys.forEach((key) => {
        state.queries.set(key, {
          data: null,
          status: "idle",
          dirty: true,
          error: null,
          requestGeneration: 0,
        });
      });
      undoWindow.reset();
    }

    function normalizeUnderstandingType(type) {
      const normalized = String(type || "").trim();
      return understandingQueryKeys.includes(normalized) && normalized !== "graph"
        ? normalized
        : "profile";
    }

    function queryRecord(key) {
      const normalized = String(key || "").trim();
      if (normalized.startsWith("person-management:") && !state.queries.has(normalized)) {
        state.queries.set(normalized, {
          data: null,
          status: "idle",
          dirty: true,
          error: null,
          requestGeneration: 0,
        });
      }
      return state.queries.get(normalized) || null;
    }

    function operationIsTrackable(operation) {
      const status = String(operation?.status || "");
      const actions = operation?.available_actions || {};
      return ["queued", "running", "cancel_requested"].includes(status)
        || Boolean(actions.continue || actions.cancel || operation?.superseded_by_operation_id);
    }

    function operationRevision(operation) {
      const revision = Number(operation?.revision || 0);
      return Number.isFinite(revision) && revision > 0 ? revision : 0;
    }

    function shouldAcceptUnderstandingUpdateOperation(current, next, update) {
      if (!next || typeof next !== "object") return true;
      const nextId = String(next.id || next.operation_id || "");
      const currentId = String(current?.id || current?.operation_id || "");
      const nextRevision = operationRevision(next);
      if (nextId && nextRevision) {
        const knownRevision = Number(update.operationRevisions.get(nextId) || 0);
        if (knownRevision > nextRevision) return false;
      }
      if (!current) return true;
      if (!nextId || !currentId) {
        return !currentId || !operationIsTrackable(current);
      }
      if (nextId === currentId) {
        const currentRevision = operationRevision(current);
        return !currentRevision || !nextRevision || nextRevision >= currentRevision;
      }
      if (String(next.replaces_operation_id || "") === currentId) return true;
      if (String(current?.replaces_operation_id || "") === nextId) return false;
      return !operationIsTrackable(current) && operationIsTrackable(next);
    }

    function updateCommandKey(action, operationId) {
      return `${String(action || "").trim()}:${String(operationId || "current").trim() || "current"}`;
    }

    function bindStoreId(nextStoreId, forceReset = false) {
      const normalized = nextStoreId ? String(nextStoreId) : null;
      if (!forceReset && normalized === storeId) return token();
      generation += 1;
      storeId = normalized;
      clearState();
      return token();
    }

    return {
      get storeId() {
        return storeId;
      },
      get generation() {
        return generation;
      },
      ensureStoreId(loadStoreId) {
        if (storeId) return Promise.resolve(storeId);
        if (typeof loadStoreId !== "function") {
          return Promise.reject(new TypeError("loadStoreId must be a function"));
        }
        if (!storeInitializationPromise) {
          storeInitializationPromise = Promise.resolve()
            .then(() => loadStoreId())
            .then((nextStoreId) => {
              const normalized = nextStoreId ? String(nextStoreId) : null;
              if (!normalized) throw new Error("No active memory store is available");
              if (!storeId) bindStoreId(normalized);
              return storeId;
            })
            .catch((error) => {
              if (storeId) return storeId;
              throw error;
            })
            .finally(() => {
              storeInitializationPromise = null;
            });
        }
        return storeInitializationPromise;
      },
      state,
      beginRequest() {
        return token();
      },
      isCurrent(requestToken) {
        return Boolean(
          requestToken
          && requestToken.generation === generation
          && requestToken.storeId === storeId,
        );
      },
      publishIfCurrent(requestToken, callback) {
        if (!this.isCurrent(requestToken)) return false;
        callback();
        return true;
      },
      getUnderstandingState() {
        return state.understanding;
      },
      setUnderstandingType(type) {
        state.understanding.type = normalizeUnderstandingType(type);
        return state.understanding.type;
      },
      setUnderstandingProfileSection(section) {
        state.understanding.profileSection = String(section || "emotion_dynamics");
        return state.understanding.profileSection;
      },
      setUnderstandingFocus(focus) {
        state.understanding.focus = focus && typeof focus === "object"
          ? { ...focus }
          : null;
        return state.understanding.focus;
      },
      getUnderstandingUpdateState() {
        return state.understandingUpdate;
      },
      beginUnderstandingUpdateStatus() {
        const update = state.understandingUpdate;
        update.statusRequestGeneration += 1;
        update.statusLoading = true;
        update.error = null;
        return {
          ...token(),
          requestGeneration: update.statusRequestGeneration,
        };
      },
      isCurrentUnderstandingUpdateStatus(requestToken) {
        return Boolean(
          this.isCurrent(requestToken)
          && requestToken.requestGeneration === state.understandingUpdate.statusRequestGeneration,
        );
      },
      publishUnderstandingUpdateStatus(requestToken, status) {
        if (!this.isCurrentUnderstandingUpdateStatus(requestToken)) return false;
        const update = state.understandingUpdate;
        update.status = status || null;
        update.statusDirty = false;
        update.statusLoading = false;
        update.error = null;
        return true;
      },
      failUnderstandingUpdateStatus(requestToken, error) {
        if (!this.isCurrentUnderstandingUpdateStatus(requestToken)) return false;
        const update = state.understandingUpdate;
        update.statusLoading = false;
        update.statusDirty = true;
        update.error = error || new Error("更新状态读取失败");
        return true;
      },
      markUnderstandingUpdateStatusDirty() {
        const update = state.understandingUpdate;
        update.statusDirty = true;
        update.statusRequestGeneration += 1;
        if (update.operation && !operationIsTrackable(update.operation)) {
          update.operation = null;
          update.operationGeneration += 1;
          update.confirming = false;
          update.running = false;
        }
      },
      beginUnderstandingUpdateOperation(options = {}) {
        const update = state.understandingUpdate;
        update.operationGeneration += 1;
        update.statusRequestGeneration += 1;
        update.statusLoading = false;
        update.running = true;
        update.confirming = Boolean(options.confirming);
        update.error = null;
        return {
          ...token(),
          operationGeneration: update.operationGeneration,
        };
      },
      isCurrentUnderstandingUpdateOperation(requestToken) {
        return Boolean(
          this.isCurrent(requestToken)
          && requestToken.operationGeneration === state.understandingUpdate.operationGeneration,
        );
      },
      publishUnderstandingUpdateOperation(requestToken, operation, options = {}) {
        if (!this.isCurrentUnderstandingUpdateOperation(requestToken)) return false;
        const update = state.understandingUpdate;
        if (!shouldAcceptUnderstandingUpdateOperation(update.operation, operation, update)) return false;
        update.operation = operation || null;
        update.error = null;
        update.confirming = Boolean(options.confirming);
        const operationId = String(operation?.id || operation?.operation_id || "");
        const revision = operationRevision(operation);
        if (operationId && revision) update.operationRevisions.set(operationId, revision);
        return true;
      },
      finishUnderstandingUpdateOperation(requestToken, operation) {
        if (!this.publishUnderstandingUpdateOperation(requestToken, operation)) return false;
        state.understandingUpdate.running = false;
        state.understandingUpdate.confirming = false;
        state.understandingUpdate.statusDirty = true;
        return true;
      },
      failUnderstandingUpdateOperation(requestToken, error) {
        if (!this.isCurrentUnderstandingUpdateOperation(requestToken)) return false;
        state.understandingUpdate.running = false;
        state.understandingUpdate.confirming = false;
        state.understandingUpdate.statusDirty = true;
        state.understandingUpdate.error = error || new Error("更新失败");
        return true;
      },
      stopUnderstandingUpdateTracking(requestToken) {
        if (!this.isCurrentUnderstandingUpdateOperation(requestToken)) return false;
        state.understandingUpdate.running = false;
        state.understandingUpdate.confirming = false;
        return true;
      },
      beginUnderstandingUpdateAction(action, operationId) {
        const normalized = String(action || "").trim();
        if (!["retry", "cancel"].includes(normalized)) {
          throw new Error("理解更新动作必须是 retry 或 cancel");
        }
        const update = state.understandingUpdate;
        update.actionGeneration += 1;
        update.actionKind = normalized;
        update.actionOperationId = operationId ? String(operationId) : null;
        update.statusRequestGeneration += 1;
        update.statusLoading = false;
        update.error = null;
        return {
          ...token(),
          actionGeneration: update.actionGeneration,
          actionKind: normalized,
          operationId: update.actionOperationId,
        };
      },
      isCurrentUnderstandingUpdateAction(requestToken) {
        const update = state.understandingUpdate;
        return Boolean(
          this.isCurrent(requestToken)
          && requestToken.actionGeneration === update.actionGeneration
          && requestToken.actionKind === update.actionKind
          && requestToken.operationId === update.actionOperationId,
        );
      },
      finishUnderstandingUpdateAction(requestToken) {
        if (!this.isCurrentUnderstandingUpdateAction(requestToken)) return false;
        const update = state.understandingUpdate;
        update.actionKind = null;
        update.actionOperationId = null;
        return true;
      },
      failUnderstandingUpdateAction(requestToken, error) {
        if (!this.isCurrentUnderstandingUpdateAction(requestToken)) return false;
        const update = state.understandingUpdate;
        update.actionKind = null;
        update.actionOperationId = null;
        update.error = error || new Error("理解更新动作失败");
        return true;
      },
      getUnderstandingUpdateCommandId(action, operationId, createCommandId) {
        const update = state.understandingUpdate;
        const key = updateCommandKey(action, operationId);
        if (!update.commandIds.has(key)) {
          const commandId = typeof createCommandId === "function"
            ? createCommandId()
            : null;
          if (!commandId) throw new Error("理解更新动作缺少命令标识");
          update.commandIds.set(key, String(commandId));
        }
        return update.commandIds.get(key);
      },
      clearUnderstandingUpdateCommandId(action, operationId) {
        return state.understandingUpdate.commandIds.delete(updateCommandKey(action, operationId));
      },
      getQueryState(key) {
        return queryRecord(key);
      },
      getUnderstandingQueryState(key) {
        return this.getQueryState(key);
      },
      beginUnderstandingQuery(key) {
        const normalized = String(key || "").trim();
        const record = queryRecord(normalized);
        if (!record) return null;
        record.requestGeneration += 1;
        record.status = "loading";
        record.error = null;
        return {
          ...token(),
          queryKey: normalized,
          requestGeneration: record.requestGeneration,
        };
      },
      isCurrentUnderstandingQuery(requestToken, key) {
        const normalized = String(key || requestToken?.queryKey || "").trim();
        const record = queryRecord(normalized);
        return Boolean(
          record
          && this.isCurrent(requestToken)
          && requestToken.queryKey === normalized
          && requestToken.requestGeneration === record.requestGeneration,
        );
      },
      publishUnderstandingQuery(key, requestToken, data) {
        const normalized = String(key || requestToken?.queryKey || "").trim();
        const record = queryRecord(normalized);
        if (!record || !this.isCurrentUnderstandingQuery(requestToken, normalized)) return false;
        record.data = data;
        record.status = "ready";
        record.dirty = false;
        record.error = null;
        return true;
      },
      failUnderstandingQuery(key, requestToken, error) {
        const normalized = String(key || requestToken?.queryKey || "").trim();
        const record = queryRecord(normalized);
        if (!record || !this.isCurrentUnderstandingQuery(requestToken, normalized)) return false;
        record.status = "error";
        record.dirty = true;
        record.error = error || new Error("查询失败");
        return true;
      },
      markUnderstandingQueriesDirty(keys) {
        const requested = Array.isArray(keys) ? keys : [keys];
        requested.forEach((key) => {
          const record = queryRecord(key);
          if (record) {
            record.dirty = true;
            record.requestGeneration += 1;
            record.status = record.data === null ? "idle" : "stale";
          }
        });
      },
      understandingQueryNeedsLoad(key) {
        const record = queryRecord(key);
        return !record || record.dirty || record.data === null;
      },
      // Keep the shorter names from the FE02 plan as the public query seam.
      beginQueryRequest(key) {
        return this.beginUnderstandingQuery(key);
      },
      isCurrentQueryRequest(requestToken, key) {
        return this.isCurrentUnderstandingQuery(requestToken, key);
      },
      publishQuery(key, requestToken, data) {
        return this.publishUnderstandingQuery(key, requestToken, data);
      },
      failQuery(key, requestToken, error) {
        return this.failUnderstandingQuery(key, requestToken, error);
      },
      markQueriesDirty(keys) {
        return this.markUnderstandingQueriesDirty(keys);
      },
      markPeopleWriteDirty({ review = false, personId = null } = {}) {
        const keys = ["people", "graph", "profile"];
        if (review) keys.push("person-review");
        if (personId) keys.push(`person-management:${personId}`);
        this.markQueriesDirty(keys);
        return keys;
      },
      queryNeedsLoad(key) {
        return this.understandingQueryNeedsLoad(key);
      },
      beginIdentityManagementRequest(personId) {
        state.identity.managementRequestGeneration += 1;
        return {
          ...token(),
          personId: personId ? String(personId) : null,
          requestGeneration: state.identity.managementRequestGeneration,
        };
      },
      isCurrentIdentityManagementRequest(requestToken, personId) {
        return Boolean(
          this.isCurrent(requestToken)
          && requestToken.personId === (personId ? String(personId) : null)
          && requestToken.requestGeneration === state.identity.managementRequestGeneration,
        );
      },
      beginIdentityMergeRequest(personId, targetPersonId) {
        state.identity.mergeRequestGeneration += 1;
        return {
          ...token(),
          personId: personId ? String(personId) : null,
          targetPersonId: targetPersonId ? String(targetPersonId) : null,
          requestGeneration: state.identity.mergeRequestGeneration,
        };
      },
      isCurrentIdentityMergeRequest(requestToken, personId, targetPersonId) {
        return Boolean(
          this.isCurrent(requestToken)
          && requestToken.personId === (personId ? String(personId) : null)
          && requestToken.targetPersonId === (targetPersonId ? String(targetPersonId) : null)
          && requestToken.requestGeneration === state.identity.mergeRequestGeneration,
        );
      },
      invalidateIdentityMergeRequests() {
        state.identity.mergeRequestGeneration += 1;
      },
      beginArchiveRequest() {
        reviewState.archiveRequestGeneration += 1;
        return {
          ...token(),
          requestGeneration: reviewState.archiveRequestGeneration,
        };
      },
      isCurrentArchiveRequest(requestToken) {
        return Boolean(
          this.isCurrent(requestToken)
          && requestToken.requestGeneration === reviewState.archiveRequestGeneration,
        );
      },
      invalidateArchiveRequests() {
        reviewState.archiveRequestGeneration += 1;
      },
      setReviewStage(stage) {
        const normalized = ["event", "resource", "pattern"].includes(String(stage))
          ? String(stage)
          : "event";
        if (normalized !== reviewState.stage) {
          reviewState.loadingStages.delete(reviewState.stage);
          reviewState.stage = normalized;
          reviewState.requestGeneration += 1;
        }
        return normalized;
      },
      beginReviewQueueRequest(stage, append) {
        const normalized = this.setReviewStage(stage);
        reviewState.requestGeneration += 1;
        reviewState.status = "loading";
        reviewState.error = null;
        reviewState.loadingStages.add(normalized);
        reviewState.errorByStage.delete(normalized);
        return {
          ...token(),
          stage: normalized,
          append: Boolean(append),
          requestGeneration: reviewState.requestGeneration,
        };
      },
      isCurrentReviewQueueRequest(requestToken, stage) {
        const normalized = stage ? String(stage) : reviewState.stage;
        return Boolean(
          this.isCurrent(requestToken)
          && requestToken.stage === normalized
          && reviewState.stage === normalized
          && requestToken.requestGeneration === reviewState.requestGeneration,
        );
      },
      publishReviewQueue(requestToken, result) {
        if (!this.isCurrentReviewQueueRequest(requestToken, requestToken?.stage)) return false;
        const stage = requestToken.stage;
        const prior = requestToken.append ? (reviewState.itemsByStage.get(stage) || []) : [];
        const merged = new Map(prior.map((item) => [item.id, item]));
        (result?.items || []).forEach((item) => merged.set(item.id, item));
        reviewState.itemsByStage.set(stage, [...merged.values()]);
        reviewState.cursorByStage.set(stage, result?.next_cursor || null);
        reviewState.generation = result?.generation || null;
        reviewState.stageCounts = {
          event: Number(result?.stage_counts?.event || 0),
          resource: Number(result?.stage_counts?.resource || 0),
          pattern: Number(result?.stage_counts?.pattern || 0),
        };
        reviewState.status = "ready";
        reviewState.error = null;
        reviewState.loadingStages.delete(stage);
        reviewState.errorByStage.delete(stage);
        return true;
      },
      failReviewQueue(requestToken, error) {
        if (!this.isCurrentReviewQueueRequest(requestToken, requestToken?.stage)) return false;
        const failure = error || new Error("审核队列读取失败");
        reviewState.status = "error";
        reviewState.error = failure;
        reviewState.loadingStages.delete(requestToken.stage);
        reviewState.errorByStage.set(requestToken.stage, failure.message || "审核队列读取失败");
        return true;
      },
      markReviewQueueStale(requestToken) {
        if (!this.isCurrentReviewQueueRequest(requestToken, requestToken?.stage)) return false;
        const stage = requestToken.stage;
        reviewState.status = "stale";
        reviewState.error = null;
        reviewState.loadingStages.delete(stage);
        reviewState.errorByStage.delete(stage);
        reviewState.cursorByStage.delete(stage);
        reviewState.generation = null;
        return true;
      },
      invalidateReviewQueueRequests() {
        reviewState.requestGeneration += 1;
      },
      beginPeopleArchiveRequest() {
        const requestToken = this.beginArchiveRequest();
        state.peopleArchive.requestGeneration = requestToken.requestGeneration;
        return requestToken;
      },
      isCurrentPeopleArchiveRequest(requestToken) {
        return this.isCurrentArchiveRequest(requestToken);
      },
      startUndo(key, callback, durationMs) {
        return undoWindow.start(key, callback, durationMs);
      },
      undo(key) {
        return undoWindow.undo(key);
      },
      cancelUndo(key) {
        return undoWindow.cancel(key);
      },
      get activeUndo() {
        return undoWindow.active;
      },
      invalidate() {
        generation += 1;
        return token();
      },
      setStoreId(nextStoreId) {
        return bindStoreId(nextStoreId);
      },
      switchStore(nextStoreId) {
        return bindStoreId(nextStoreId, true);
      },
      reset() {
        generation += 1;
        clearState();
        return token();
      },
    };
  }

  return { createWorkbenchSession, createUndoWindow };
});
