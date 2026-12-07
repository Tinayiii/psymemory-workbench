(function (root, factory) {
  "use strict";
  const exported = factory();
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (root) root.GraphFilterState = exported;
})(typeof globalThis === "undefined" ? this : globalThis, function () {
  "use strict";

  function normalizeOption(value) {
    if (!value || typeof value !== "object") return null;
    const optionValue = String(value.value == null ? "" : value.value).trim();
    if (!optionValue || optionValue === "all") return null;
    return {
      value: optionValue,
      label: String(value.label == null ? optionValue : value.label).trim() || optionValue,
      disabled: Boolean(value.disabled),
      searchText: String(value.searchText == null ? optionValue : value.searchText).trim(),
    };
  }

  function normalizeOptions(values) {
    const seen = new Set();
    return (Array.isArray(values) ? values : []).reduce((options, value) => {
      const option = normalizeOption(value);
      if (!option || seen.has(option.value)) return options;
      seen.add(option.value);
      options.push(option);
      return options;
    }, []);
  }

  function buildGraphProjectionRequest({ userId, includeSourceArchives = false }) {
    const params = new URLSearchParams({
      user_id: String(userId || ""),
      include_source_archives: includeSourceArchives ? "true" : "false",
    });
    return {
      url: `/api/graph?${params.toString()}`,
      snapshot: { includeSourceArchives: Boolean(includeSourceArchives) },
    };
  }

  function createGraphFilterState({ createChoiceFilter, layerOptions, reviewOptions }) {
    if (typeof createChoiceFilter !== "function") throw new TypeError("createChoiceFilter is required");
    const filters = {
      source: createChoiceFilter([]),
      layer: createChoiceFilter([{ value: "all", label: "全部层级" }, ...normalizeOptions(layerOptions)]),
      review: createChoiceFilter([{ value: "all", label: "全部状态" }, ...normalizeOptions(reviewOptions)]),
    };
    filters.layer.replaceSelected(["all"]);
    filters.review.replaceSelected(["all"]);

    function getFilter(kind) {
      const filter = filters[kind];
      if (!filter) throw new Error(`未知图谱筛选器：${kind}`);
      return filter;
    }

    function getViewModel(kind) {
      const view = getFilter(kind).getViewModel();
      if (kind === "source" && !view.options.length) return { ...view, summary: "暂无来源" };
      return view;
    }

    function normalizeSelection(kind, values) {
      const filter = getFilter(kind);
      const view = filter.getViewModel();
      const enabledValues = new Set(view.options.filter((option) => !option.disabled).map((option) => option.value));
      const requested = [...new Set(Array.isArray(values) ? values.map((value) => String(value).trim()) : [])]
        .filter(Boolean);
      const hasAll = enabledValues.has("all");
      const selected = hasAll && (!requested.length || requested.includes("all"))
        ? ["all"]
        : requested.filter((value) => value !== "all" && enabledValues.has(value));
      return filter.replaceSelected(selected);
    }

    function toggle(kind, value, checked) {
      const filter = getFilter(kind);
      const option = filter.getViewModel().options.find((item) => item.value === String(value).trim());
      if (!option || option.disabled) return false;
      if (option.value === "all") {
        normalizeSelection(kind, ["all"]);
        return true;
      }
      const selected = new Set(filter.getViewModel().selectedValues.filter((item) => item !== "all"));
      if (checked) selected.add(option.value);
      else selected.delete(option.value);
      normalizeSelection(kind, [...selected]);
      return true;
    }

    function clear(kind) {
      normalizeSelection(kind, ["all"]);
      return getViewModel(kind);
    }

    function setQuery(kind, query) {
      getFilter(kind).setQuery(query);
      return getViewModel(kind);
    }

    function replaceSourceOptions(values) {
      const previous = getViewModel("source");
      const options = normalizeOptions(values);
      const next = createChoiceFilter(options.length
        ? [{ value: "all", label: "全部来源" }, ...options]
        : []);
      const validValues = new Set(options.map((option) => option.value));
      const preserved = previous.selectedValues.filter((value) => validValues.has(value));
      if (options.length) next.replaceSelected(previous.selectedValues.includes("all") || !preserved.length ? ["all"] : preserved);
      next.setQuery(previous.query);
      filters.source = next;
      return getViewModel("source");
    }

    return {
      filters,
      getFilter,
      getViewModel,
      toggle,
      clear,
      setQuery,
      replaceSourceOptions,
    };
  }

  return { buildGraphProjectionRequest, createGraphFilterState };
});
