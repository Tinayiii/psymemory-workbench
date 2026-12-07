(function (root, factory) {
  "use strict";
  const exported = factory();
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (root) root.WorkbenchComponents = exported;
})(typeof globalThis === "undefined" ? this : globalThis, function () {
  "use strict";

  function asText(value) {
    return String(value == null ? "" : value);
  }

  function normalizeValue(value) {
    return asText(value).trim();
  }

  function normalizeOptions(values) {
    const seen = new Set();
    const options = [];
    (Array.isArray(values) ? values : []).forEach((value) => {
      if (!value || typeof value !== "object") return;
      const optionValue = normalizeValue(value.value);
      if (!optionValue || seen.has(optionValue)) return;
      seen.add(optionValue);
      const label = asText(value.label).trim() || optionValue;
      options.push(Object.freeze({
        value: optionValue,
        label,
        disabled: Boolean(value.disabled),
        searchText: asText(value.searchText).trim(),
      }));
    });
    return options;
  }

  function cloneOption(option, selected) {
    return {
      value: option.value,
      label: option.label,
      disabled: option.disabled,
      searchText: option.searchText,
      selected,
    };
  }

  function createChoiceFilter(values) {
    const options = normalizeOptions(values);
    const optionsByValue = new Map(options.map((option) => [option.value, option]));
    let query = "";
    let selected = new Set();

    function selectedValues() {
      return options
        .filter((option) => selected.has(option.value))
        .map((option) => option.value);
    }

    function summary(valuesToSummarize) {
      if (valuesToSummarize.length === 0) return "全部";
      const first = optionsByValue.get(valuesToSummarize[0]);
      if (valuesToSummarize.length === 1) return first.label;
      return first.label + " +" + (valuesToSummarize.length - 1);
    }

    function matchesQuery(option) {
      const normalizedQuery = query.trim().toLocaleLowerCase();
      if (!normalizedQuery) return true;
      return [option.label, option.searchText]
        .some((value) => value.toLocaleLowerCase().includes(normalizedQuery));
    }

    return {
      setQuery(value) {
        query = asText(value);
        return query;
      },
      toggle(value, checked) {
        const normalized = normalizeValue(value);
        const option = optionsByValue.get(normalized);
        if (!option || option.disabled) return false;
        const shouldSelect = typeof checked === "boolean" ? checked : !selected.has(normalized);
        if (shouldSelect) selected.add(normalized);
        else selected.delete(normalized);
        return true;
      },
      replaceSelected(valuesToSelect) {
        const replacement = new Set();
        (Array.isArray(valuesToSelect) ? valuesToSelect : []).forEach((value) => {
          const normalized = normalizeValue(value);
          const option = optionsByValue.get(normalized);
          if (option && !option.disabled) replacement.add(normalized);
        });
        selected = replacement;
        return selectedValues();
      },
      clear() {
        selected.clear();
      },
      getViewModel() {
        const valuesToReturn = selectedValues();
        const clonedOptions = options.map((option) => cloneOption(option, selected.has(option.value)));
        return {
          query,
          options: clonedOptions,
          visibleOptions: clonedOptions.filter((option) => matchesQuery(option)),
          selectedValues: [...valuesToReturn],
          selectedCount: valuesToReturn.length,
          summary: summary(valuesToReturn),
        };
      },
    };
  }

  return { createChoiceFilter };
});
