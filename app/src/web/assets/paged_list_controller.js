(function (root, factory) {
  "use strict";
  const exported = factory();
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (root) {
    root.createPagedListController = exported.createPagedListController;
    root.createPagedListRegistry = exported.createPagedListRegistry;
    root.getPagedListPresentation = exported.getPagedListPresentation;
    root.bindPagedListEntry = exported.bindPagedListEntry;
    root.restorePagedListEntry = exported.restorePagedListEntry;
  }
})(typeof globalThis === "undefined" ? this : globalThis, function () {
  "use strict";

  function createPagedListController(options) {
    const config = options || {};
    const getItemId = config.getItemId || ((item) => item && item.id);
    const state = {
      items: [], cursor: null, generation: null, queryKey: "", requestGeneration: 0,
      status: "idle", error: null, total: null, selectableTotal: null, anchor: null,
      pageMeta: null,
    };
    let observer = null;
    let inFlight = null;
    let inFlightGeneration = null;

    function publish() {
      if (typeof config.onChange === "function") config.onChange(state);
    }

    function disconnect() {
      if (observer) observer.disconnect();
      observer = null;
    }

    async function loadNext() {
      const requestGeneration = state.requestGeneration;
      if (inFlight && inFlightGeneration === requestGeneration) return inFlight;
      if (state.status === "complete") return false;
      let append = state.items.length > 0;
      state.status = append ? "appending" : "loading";
      state.error = null;
      publish();
      const requestPromise = Promise.resolve(config.loadPage({
        cursor: state.cursor,
        generation: state.generation,
        queryKey: state.queryKey,
        append,
      })).catch((error) => {
        if (error?.code !== "cursor_stale" || !append || requestGeneration !== state.requestGeneration) throw error;
        append = false;
        state.items = [];
        state.cursor = null;
        state.generation = null;
        state.status = "loading";
        if (typeof config.onStale === "function") config.onStale(error);
        publish();
        return config.loadPage({ cursor: null, generation: null, queryKey: state.queryKey, append: false });
      }).then((page) => {
        if (requestGeneration !== state.requestGeneration) return false;
        const seen = new Set(state.items.map(getItemId));
        const incoming = (page.items || []).filter((item) => {
          const id = getItemId(item);
          if (!id || seen.has(id)) return false;
          seen.add(id);
          return true;
        });
        state.items = append ? state.items.concat(incoming) : incoming;
        state.cursor = page.next_cursor || null;
        state.generation = page.generation || null;
        state.total = Number.isFinite(page.total) ? page.total : null;
        state.selectableTotal = Number.isFinite(page.selectable_total) ? page.selectable_total : state.selectableTotal;
        state.pageMeta = page;
        state.status = state.cursor ? "idle" : "complete";
        publish();
        return true;
      }).catch((error) => {
        if (requestGeneration !== state.requestGeneration) return false;
        state.status = "error";
        state.error = error;
        publish();
        return false;
      }).finally(() => {
        if (inFlight === requestPromise) {
          inFlight = null;
          inFlightGeneration = null;
        }
      });
      inFlight = requestPromise;
      inFlightGeneration = requestGeneration;
      return inFlight;
    }

    function reset(queryKey) {
      disconnect();
      const normalizedQueryKey = String(queryKey || "");
      if (normalizedQueryKey !== state.queryKey) state.anchor = null;
      state.requestGeneration += 1;
      state.items = [];
      state.cursor = null;
      state.generation = null;
      state.queryKey = normalizedQueryKey;
      state.status = "idle";
      state.error = null;
      state.total = null;
      state.selectableTotal = null;
      state.pageMeta = null;
      publish();
    }

    function observe(sentinel) {
      disconnect();
      const Observer = config.IntersectionObserver || globalThis.IntersectionObserver;
      if (!sentinel || typeof Observer !== "function") return false;
      observer = new Observer((entries) => {
        if (entries.some((entry) => entry.isIntersecting) && state.cursor && state.status === "idle") {
          void loadNext();
        }
      }, { root: config.getScrollRoot ? config.getScrollRoot() : null, rootMargin: "240px 0px" });
      observer.observe(sentinel);
      return true;
    }

    function captureAnchor(elements) {
      const root = config.getScrollRoot ? config.getScrollRoot() : null;
      if (!root) return null;
      const rootTop = root.getBoundingClientRect ? root.getBoundingClientRect().top : 0;
      const visible = Array.from(elements || []).find((element) => (
        element && element.getBoundingClientRect && element.getBoundingClientRect().bottom >= rootTop
      ));
      state.anchor = {
        id: visible && visible.dataset ? visible.dataset.itemId || null : null,
        offset: visible ? visible.getBoundingClientRect().top - rootTop : 0,
        scrollTop: root.scrollTop || 0,
      };
      return state.anchor;
    }

    function restoreAnchor(findElement) {
      const root = config.getScrollRoot ? config.getScrollRoot() : null;
      if (!root || !state.anchor) return false;
      const element = state.anchor.id && typeof findElement === "function" ? findElement(state.anchor.id) : null;
      if (element && element.getBoundingClientRect) {
        const rootTop = root.getBoundingClientRect ? root.getBoundingClientRect().top : 0;
        root.scrollTop += element.getBoundingClientRect().top - rootTop - state.anchor.offset;
      } else {
        root.scrollTop = state.anchor.scrollTop;
      }
      return true;
    }

    async function restoreAcrossPages(findElement, options) {
      const settings = options || {};
      const isCurrent = settings.isCurrent || (() => true);
      const maxPages = Number.isFinite(settings.maxPages) ? settings.maxPages : 10;
      const anchor = state.anchor;
      if (!anchor || !isCurrent()) return false;
      for (let page = 0; page <= maxPages; page += 1) {
        if (!isCurrent()) return false;
        if (!anchor.id || (typeof findElement === "function" && findElement(anchor.id))) {
          return restoreAnchor(findElement);
        }
        if (!state.cursor || state.status === "error") break;
        await loadNext();
      }
      return isCurrent() ? restoreAnchor(findElement) : false;
    }

    return {
      state, loadNext, reset, observe, disconnect, captureAnchor, restoreAnchor,
      restoreAcrossPages, destroy: disconnect,
    };
  }

  function createPagedListRegistry(definitions) {
    const entries = definitions instanceof Map
      ? definitions.entries()
      : Object.entries(definitions || {});
    return new Map(Array.from(entries, ([key, options]) => [
      key,
      createPagedListController(options),
    ]));
  }

  function getPagedListPresentation(state, label) {
    const loaded = state.items.length;
    if (state.status === "loading") {
      return { message: `正在读取${label}…`, buttonHidden: false, buttonDisabled: true, buttonText: "正在读取…" };
    }
    if (state.status === "appending") {
      return { message: `正在读取更多，已载入 ${loaded} 条`, buttonHidden: false, buttonDisabled: true, buttonText: "正在读取…" };
    }
    if (state.status === "error") {
      return { message: `读取失败：${state.error?.message || "请重试"}`, buttonHidden: false, buttonDisabled: false, buttonText: "重试读取" };
    }
    return {
      message: state.total == null ? "" : `已载入 ${loaded} / 共 ${state.total} 条`,
      buttonHidden: !state.cursor,
      buttonDisabled: false,
      buttonText: "继续加载",
    };
  }

  function bindPagedListEntry(options) {
    const config = options || {};
    config.button?.addEventListener("click", () => config.controller.loadNext());
    if (config.active !== false && config.sentinel) {
      config.controller.observe(config.sentinel);
    }
  }

  async function restorePagedListEntry(options) {
    const config = options || {};
    const isCurrent = config.isCurrent || (() => true);
    const restored = await config.controller.restoreAcrossPages(config.findElement, {
      maxPages: config.maxPages,
      isCurrent,
    });
    if (!isCurrent()) return false;
    if (!restored) config.onMissing?.();
    if (config.sentinel) config.controller.observe(config.sentinel);
    return restored;
  }

  return {
    bindPagedListEntry,
    createPagedListController,
    createPagedListRegistry,
    getPagedListPresentation,
    restorePagedListEntry,
  };
});
