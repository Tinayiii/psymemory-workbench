(function (global) {
  "use strict";

  function asText(value) {
    return String(value == null ? "" : value);
  }

  function archiveText(entry) {
    return [
      entry.content,
      entry.summary,
      entry.fact?.what,
      entry.fact?.context,
    ]
      .map(asText)
      .find((value) => value.trim())
      ?.trim() || "";
  }

  function archiveIdentity(entry) {
    return asText(entry.archive_identity || entry.id);
  }

  function extractionOutcomeValues(sourceOutcomes) {
    if (Array.isArray(sourceOutcomes)) return sourceOutcomes.filter(Boolean);
    if (!sourceOutcomes || typeof sourceOutcomes !== "object") return [];
    return Object.values(sourceOutcomes).filter((item) => item && typeof item === "object");
  }

  function retrySourceIdsFromProgress(progress = {}, fallbackIds = []) {
    const outcomes = extractionOutcomeValues(progress.source_outcomes);
    const applied = new Set(
      outcomes
        .filter((item) => ["succeeded", "partial"].includes(item.status))
        .map((item) => item.source_id),
    );
    const failed = outcomes
      .filter((item) => item.status === "failed")
      .map((item) => item.source_id);
    const unprocessed = (progress.unprocessed_batches || [])
      .flatMap((value) => asText(value).split(","))
      .map((value) => value.trim())
      .filter(Boolean);
    return [...new Set([
      ...failed,
      ...unprocessed,
      ...fallbackIds.filter((id) => !applied.has(id)),
    ])];
  }

  function reextractionResultFromRunError(payload = {}, options = {}) {
    if (options.mode !== "reextract") return null;
    const progress = payload.progress && typeof payload.progress === "object"
      ? payload.progress
      : {};
    const sourceOutcomes = progress.source_outcomes && typeof progress.source_outcomes === "object"
      ? progress.source_outcomes
      : {};
    const reconciliationSummary = progress.reconciliation_summary
      && typeof progress.reconciliation_summary === "object"
      ? progress.reconciliation_summary
      : {};
    const hasProgress = extractionOutcomeValues(sourceOutcomes).length > 0
      || (progress.completed_batches || []).length > 0
      || (progress.failed_batches || []).length > 0
      || (progress.unprocessed_batches || []).length > 0
      || Object.values(reconciliationSummary).some((value) => Number(value || 0) > 0);
    if (!hasProgress) return null;
    const operationStatus = payload.operation_status || "failed";
    return {
      mode: "reextract",
      operation_id: payload.operation_id || null,
      operation_status: operationStatus,
      progress,
      source_outcomes: sourceOutcomes,
      reconciliation_summary: reconciliationSummary,
      results: [],
      events: [],
      insights: [],
      answers: [],
      outbound_summary: {
        ...(options.outboundSummary || {}),
        ...(payload.outbound_summary || {}),
        status: operationStatus === "partially_succeeded" ? "partial" : "failed",
      },
    };
  }

  function sourceArchiveEntries(dashboard) {
    if (Array.isArray(dashboard?.source_archive_entries)) {
      return dashboard.source_archive_entries.map((entry) => ({ ...entry }));
    }
    return [
      ...(dashboard?.source_chunks || []).map((entry) => ({ ...entry, archive_kind: "source_chunk" })),
      ...(dashboard?.events || [])
        .filter((entry) => entry.origin === "explicit_user" && entry.source === "manual" && !entry.raw_ref)
        .map((entry) => ({ ...entry, archive_kind: "manual_event" })),
    ];
  }

  function searchableValues(entry) {
    const fact = entry.fact || {};
    return [
      entry.title,
      entry.raw_ref,
      entry.source,
      entry.sensitivity,
      entry.review_status,
      entry.verification_status,
      entry.origin,
      entry.created_at,
      entry.occurred_at,
      entry.content,
      entry.summary,
      fact.what,
      fact.context,
      fact.result,
      ...(fact.who || []),
      ...(entry.emotion_basic || []),
      ...(entry.emotion_actual || []),
      entry.body_sense,
      entry.thoughts,
      entry.behavior,
      entry.meaning,
      ...(entry.pattern_tags || []),
    ];
  }

  function normalizeSearchText(value) {
    return asText(value).trim().toLowerCase().replace(/\s+/g, " ");
  }

  function createSourceArchive() {
    let dashboard = { source_archive_entries: [], source_chunks: [], events: [] };
    let extractionChunks = [];
    let searchQuery = "";
    let reviewFilter = "all";
    let extractionFilter = "all";
    let selectionMode = false;
    let selectedIds = new Set();
    let activeExtractionIds = new Set();
    let processingIds = new Set();

    function buildEntries() {
      const extractableIds = new Set(extractionChunks.map((entry) => entry.id));
      const entries = sourceArchiveEntries(dashboard);
      return entries.map((entry) => {
        const identity = archiveIdentity(entry);
        const extractableId = extractableIds.has(entry.id) ? entry.id : null;
        const processing = processingIds.has(entry.id);
        const active = activeExtractionIds.has(entry.id);
        const extractionStatus = processing
          ? "processing"
          : entry.extraction_status || (extractableId ? "unextracted" : "extracted");
        const isExtracted = extractionStatus === "extracted";
        const isPendingReextract = extractionStatus === "pending_reextract";
        const extractionMode = isPendingReextract ? "reextract" : "initial";
        const isSelectable = Boolean(
          extractableId &&
          ["unextracted", "pending_reextract"].includes(extractionStatus) &&
          entry.eligible &&
          !processing &&
          !active,
        );
        return {
          ...entry,
          archive_identity: identity,
          archive_extractable_id: extractableId,
          archive_extraction_status: extractionStatus,
          archive_extraction_mode: extractionMode,
          isManualEvent: entry.archive_kind === "manual_event",
          isModified: entry.verification_status === "user_corrected",
          isExtracted,
          isPendingReextract,
          hasAppliedExtraction: isExtracted || isPendingReextract,
          isProcessing: processing,
          isSelectable,
          isSelected: isSelectable && selectedIds.has(extractableId),
          preview: archiveText(entry),
        };
      });
    }

    function matches(entry) {
      if (reviewFilter === "unmodified" && entry.isModified) return false;
      if (reviewFilter === "modified" && !entry.isModified) return false;
      if (extractionFilter === "unextracted" && entry.archive_extraction_status !== "unextracted") return false;
      if (extractionFilter === "extracted" && entry.archive_extraction_status !== "extracted") return false;
      if (extractionFilter === "pending_reextract" && entry.archive_extraction_status !== "pending_reextract") return false;
      const query = normalizeSearchText(searchQuery);
      if (!query) return true;
      return searchableValues(entry).some((value) => normalizeSearchText(value).includes(query));
    }

    function allEntries() {
      return buildEntries();
    }

    function visibleEntries() {
      return allEntries().filter(matches);
    }

    return {
      setSnapshot(snapshot = {}) {
        dashboard = snapshot.dashboard || dashboard;
        extractionChunks = Array.isArray(snapshot.extractionChunks) ? snapshot.extractionChunks : [];
        if (Array.isArray(snapshot.processingIds)) {
          processingIds = new Set(snapshot.processingIds.filter(Boolean));
        }
        const validIds = new Set(extractionChunks.map((entry) => entry.id));
        selectedIds = new Set([...selectedIds].filter((id) => validIds.has(id)));
      },
      setSearch(value) {
        searchQuery = asText(value);
      },
      setFilter(filters = {}) {
        if (Object.prototype.hasOwnProperty.call(filters, "review")) {
          reviewFilter = filters.review || "all";
        }
        if (Object.prototype.hasOwnProperty.call(filters, "extraction")) {
          extractionFilter = filters.extraction || "all";
        }
      },
      clearFilters() {
        searchQuery = "";
        reviewFilter = "all";
        extractionFilter = "all";
      },
      enterSelectionMode() {
        selectionMode = true;
      },
      cancelSelection() {
        selectionMode = false;
        selectedIds.clear();
      },
      isSelectionMode() {
        return selectionMode;
      },
      toggleSelection(id, checked) {
        const entry = allEntries().find((item) => item.archive_extractable_id === id);
        if (!entry || !entry.isSelectable) return;
        if (checked) selectedIds.add(id);
        else selectedIds.delete(id);
      },
      toggleSelectAll() {
        const selectable = visibleEntries()
          .filter((entry) => entry.isSelectable)
          .map((entry) => entry.archive_extractable_id);
        const allSelected = selectable.length > 0 && selectable.every((id) => selectedIds.has(id));
        selectable.forEach((id) => {
          if (allSelected) selectedIds.delete(id);
          else selectedIds.add(id);
        });
      },
      getSelectedIds() {
        const valid = new Set(allEntries().filter((entry) => entry.isSelectable).map((entry) => entry.archive_extractable_id));
        return [...selectedIds].filter((id) => valid.has(id));
      },
      getSelectedGroups() {
        const groups = { initial: [], reextract: [] };
        allEntries().forEach((entry) => {
          if (!entry.isSelectable || !selectedIds.has(entry.archive_extractable_id)) return;
          groups[entry.archive_extraction_mode].push(entry.archive_extractable_id);
        });
        return groups;
      },
      getSelectedMode() {
        const groups = this.getSelectedGroups();
        const modes = Object.entries(groups)
          .filter(([, ids]) => ids.length)
          .map(([mode]) => mode);
        return modes.length === 1 ? modes[0] : null;
      },
      setActiveExtractionIds(ids = []) {
        activeExtractionIds = new Set(ids.filter(Boolean));
      },
      getActiveExtractionIds() {
        return [...activeExtractionIds];
      },
      getProcessingIds() {
        return [...processingIds];
      },
      setProcessingIds(ids = []) {
        processingIds = new Set(ids.filter(Boolean));
        ids.forEach((id) => selectedIds.delete(id));
      },
      clearProcessing() {
        processingIds.clear();
      },
      removeCompleted(ids = []) {
        const completed = new Set(ids.filter(Boolean));
        activeExtractionIds = new Set([...activeExtractionIds].filter((id) => !completed.has(id)));
        processingIds = new Set([...processingIds].filter((id) => !completed.has(id)));
        selectedIds = new Set([...selectedIds].filter((id) => !completed.has(id)));
        extractionChunks = extractionChunks.filter((entry) => !completed.has(entry.id));
      },
      resetExtraction() {
        activeExtractionIds.clear();
        processingIds.clear();
        selectedIds.clear();
        selectionMode = false;
      },
      getViewModel() {
        const entries = visibleEntries();
        const all = allEntries();
        const selectable = all.filter((entry) => entry.isSelectable);
        const selectedCount = selectable.filter((entry) => entry.isSelected).length;
        const visibleSelectable = entries.filter((entry) => entry.isSelectable);
        return {
          entries,
          allEntries: all,
          searchQuery,
          reviewFilter,
          extractionFilter,
          selectionMode,
          selectedCount,
          totalSelectableCount: selectable.length,
          visibleSelectableCount: visibleSelectable.length,
          visibleSelectedCount: visibleSelectable.filter((entry) => entry.isSelected).length,
          allVisibleSelectableSelected: visibleSelectable.length > 0 && visibleSelectable.every((entry) => entry.isSelected),
          hasArchive: all.length > 0,
          isFiltered: Boolean(searchQuery.trim()) || reviewFilter !== "all" || extractionFilter !== "all",
        };
      },
    };
  }

  global.SourceArchive = {
    archiveText,
    archiveIdentity,
    extractionOutcomeValues,
    retrySourceIdsFromProgress,
    reextractionResultFromRunError,
    createSourceArchive,
  };
})(window);
