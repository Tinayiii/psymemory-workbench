(function (root, factory) {
  "use strict";
  const exported = factory();
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (root) root.GraphFilterUI = exported;
})(typeof globalThis === "undefined" ? this : globalThis, function () {
  "use strict";

  function createGraphFilterUI({ document, controls, state, onFilterChanged, onQueryChanged }) {
    if (!document || !controls || !state) throw new TypeError("图谱筛选UI参数不完整");
    const notifyFilterChanged = typeof onFilterChanged === "function" ? onFilterChanged : () => {};
    const notifyQueryChanged = typeof onQueryChanged === "function" ? onQueryChanged : () => {};

    function query(selector, root = document) {
      if (!root || typeof root.querySelector !== "function") return null;
      return root.querySelector(selector);
    }

    function closeAll() {
      Object.values(controls).forEach((config) => {
        const popover = query(config.popover);
        const trigger = query(config.trigger);
        if (popover) popover.hidden = true;
        if (trigger) trigger.setAttribute("aria-expanded", "false");
      });
    }

    function open(kind) {
      const config = controls[kind];
      if (!config) return;
      const popover = query(config.popover);
      const trigger = query(config.trigger);
      if (!popover || !trigger) return;
      const wasOpen = !popover.hidden;
      closeAll();
      if (wasOpen) return;
      popover.hidden = false;
      trigger.setAttribute("aria-expanded", "true");
      query(config.search)?.focus();
    }

    function render(kind) {
      const config = controls[kind];
      if (!config) return;
      const trigger = query(config.trigger);
      const optionHost = query(config.options);
      if (!trigger || !optionHost) return;
      const view = state.getViewModel(kind);
      const displaySummary = kind === "source" && !view.options.length ? "暂无来源" : view.summary;
      const summary = query(".ui-filter__summary", trigger);
      if (summary) summary.textContent = displaySummary;
      trigger.setAttribute("aria-label", `${config.label}筛选，当前：${displaySummary}`);
      optionHost.replaceChildren();
      if (!view.visibleOptions.length) {
        const empty = document.createElement("div");
        empty.className = "ui-filter__empty";
        empty.textContent = kind === "source" && !view.options.length
          ? "当前图谱暂无可用来源"
          : "没有匹配的筛选项";
        optionHost.append(empty);
        return;
      }
      view.visibleOptions.forEach((option) => {
        const item = document.createElement("label");
        item.className = "ui-filter__option";
        if (option.disabled) item.classList.add("is-disabled");
        item.setAttribute("aria-disabled", String(option.disabled));
        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.value = option.value;
        checkbox.checked = option.selected;
        checkbox.disabled = option.disabled;
        checkbox.addEventListener("change", () => {
          const shouldRestoreFocus = document.activeElement === checkbox;
          state.toggle(kind, option.value, checkbox.checked);
          notifyFilterChanged(kind);
          render(kind);
          if (shouldRestoreFocus) {
            const nextCheckbox = [...optionHost.querySelectorAll("input[type=checkbox]")]
              .find((candidate) => candidate.value === option.value);
            nextCheckbox?.focus();
          }
        });
        const label = document.createElement("span");
        label.className = "ui-filter__option-label";
        label.textContent = option.label;
        item.append(checkbox, label);
        optionHost.append(item);
      });
    }

    function clear(kind) {
      state.clear(kind);
      notifyFilterChanged(kind);
      render(kind);
    }

    function bind() {
      Object.entries(controls).forEach(([kind, config]) => {
        const control = query(config.control);
        query(config.trigger, control)?.addEventListener("click", () => open(kind));
        query(config.search, control)?.addEventListener("input", (event) => {
          state.setQuery(kind, event.target.value);
          notifyQueryChanged(kind, event.target.value);
          render(kind);
        });
        query(".ui-filter__clear", control)?.addEventListener("click", () => clear(kind));
      });
      document.addEventListener("click", (event) => {
        if (!event.target.closest(".graph-filter-control")) closeAll();
      });
      document.addEventListener("keydown", (event) => {
        if (event.key !== "Escape") return;
        const openPopover = query(".graph-filter-control .ui-filter__popover:not([hidden])");
        if (!openPopover) return;
        const control = openPopover.closest("[data-graph-filter-control]");
        closeAll();
        query(".ui-filter__trigger", control)?.focus();
      });
    }

    return { bind, clear, closeAll, open, render, renderAll: () => Object.keys(controls).forEach(render) };
  }

  return { createGraphFilterUI };
});
