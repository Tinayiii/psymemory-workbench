(function (root, factory) {
  "use strict";
  const exported = factory();
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (root) root.MemoryPortWorkbench = exported;
})(typeof globalThis === "undefined" ? this : globalThis, function () {
  "use strict";

  function createMemoryPortState() {
    let selectedConnectionId = null;
    let sequence = 0;
    const latest = new Map();
    return {
      get selectedConnectionId() { return selectedConnectionId; },
      selectConnection(connectionId) {
        selectedConnectionId = connectionId ? String(connectionId) : null;
        sequence += 1;
        latest.clear();
        return selectedConnectionId;
      },
      begin(kind, connectionId = selectedConnectionId) {
        const key = `${String(kind)}:${String(connectionId || "global")}`;
        const token = { key, sequence, request: (latest.get(key) || 0) + 1 };
        latest.set(key, token.request);
        return token;
      },
      isCurrent(token) {
        return Boolean(token && token.sequence === sequence && latest.get(token.key) === token.request);
      },
    };
  }

  function commandId(prefix) {
    const random = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`;
    return `${prefix}:${random}`;
  }

  function createController(options) {
    const config = options || {};
    const state = createMemoryPortState();
    let csrfToken = "";
    let snapshot = null;
    let activePage = "archive";
    let activeTab = "permissions";
    let logs = [];
    let nextLogCursor = null;
    let diagnosticByConnection = new Map();
    const busy = new Set();

    const $ = (selector) => document.querySelector(selector);
    const selected = () => snapshot?.connections?.find((item) => item.id === state.selectedConnectionId) || null;
    const storeId = () => String(config.getStoreId?.() || "");

    function syncDiagnosticHistory() {
      (snapshot?.connections || []).forEach((connection) => {
        if (!diagnosticByConnection.has(connection.id) && connection.last_diagnostic) {
          diagnosticByConnection.set(connection.id, connection.last_diagnostic);
        }
      });
    }

    async function request(path, options = {}) {
      const sessionToken = config.session?.beginRequest?.();
      const url = new URL(path, window.location.origin);
      url.searchParams.set("user_id", config.userId || "local-user");
      url.searchParams.set("store_id", storeId());
      const headers = { ...(options.headers || {}) };
      if (csrfToken) headers["X-PsyMemory-CSRF"] = csrfToken;
      let body = options.body;
      if (body && typeof body !== "string") {
        headers["Content-Type"] = "application/json";
        body = JSON.stringify({ user_id: config.userId || "local-user", store_id: storeId(), ...body });
      }
      const response = await fetch(url.pathname + url.search, { ...options, headers, body });
      const data = await response.json();
      if (sessionToken && !config.session.isCurrent(sessionToken)) {
        const stale = new Error("工作台页面已切换，已忽略旧请求结果");
        stale.stale = true;
        throw stale;
      }
      if (!response.ok) {
        const error = new Error(data.message || "Memory Port 请求失败");
        error.code = data.error_code || "request_failed";
        throw error;
      }
      return data;
    }

    async function bootstrap() {
      await config.ensureStore?.();
      const data = await request("/api/port/session");
      csrfToken = data.csrf_token;
      snapshot = data.port;
      syncDiagnosticHistory();
      const current = selected();
      if (!current) state.selectConnection(snapshot.connections?.[0]?.id || null);
      render();
      return snapshot;
    }

    async function ensureSession() {
      if (!csrfToken) await bootstrap();
    }

    async function reviewSnapshot(insightId) {
      await config.ensureStore?.();
      await ensureSession();
      return request(`/api/port/reviews/${encodeURIComponent(insightId)}/snapshot`);
    }

    async function refresh() {
      const token = state.begin("connections", "global");
      const data = await request("/api/port/connections");
      if (!state.isCurrent(token)) return false;
      snapshot = data;
      syncDiagnosticHistory();
      if (!selected()) state.selectConnection(snapshot.connections?.[0]?.id || null);
      render();
      return true;
    }

    function setPage(page) {
      activePage = page === "port" ? "port" : "archive";
      $("#settings-archive-page").hidden = activePage !== "archive";
      $("#settings-port-page").hidden = activePage !== "port";
      document.querySelectorAll("[data-settings-page]").forEach((button) => {
        const active = button.dataset.settingsPage === activePage;
        button.classList.toggle("active", active);
        button.setAttribute("aria-current", active ? "page" : "false");
      });
      if (activePage === "port") bootstrap().catch(showError);
    }

    function showError(error) {
      if (error?.stale) return;
      config.showError?.(error);
      const status = $("#port-status-message");
      if (status) status.textContent = error?.message || "Memory Port 请求失败";
    }

    function platformLabel(platform) {
      return { chatgpt: "ChatGPT", deepseek_harness: "DeepSeek Harness", codex: "Codex", custom: "其他平台" }[platform] || "其他平台";
    }

    function statusLabel(status) {
      return { active: "已授权", paused: "已暂停", revoked: "已撤销" }[status] || status;
    }

    function formatTime(value) {
      if (!value) return "尚无";
      return new Date(Number(value) * 1000).toLocaleString("zh-CN", { hour12: false });
    }

    function renderOverview() {
      $("#port-overview-service").textContent = snapshot?.service_status === "running" ? "运行中" : "不可用";
      $("#port-overview-store").textContent = storeId() || "未绑定";
      $("#port-overview-access").textContent = snapshot?.global_paused ? "全部暂停" : "允许已授权连接";
      $("#port-overview-count").textContent = `${snapshot?.active_connection_count || 0} / ${snapshot?.connection_count || 0}`;
      const pause = $("#port-global-pause");
      pause.textContent = snapshot?.global_paused ? "恢复全部连接" : "暂停全部连接";
      pause.disabled = !snapshot || busy.has("global");
      $("#port-new-connection").disabled = busy.has("create");
      const createSubmit = $("#port-create-form button[type='submit']");
      if (createSubmit) createSubmit.disabled = busy.has("create");
    }

    function renderConnections() {
      const list = $("#port-connection-list");
      list.replaceChildren();
      (snapshot?.connections || []).forEach((connection) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "port-connection-item";
        button.classList.toggle("active", connection.id === state.selectedConnectionId);
        button.innerHTML = `<strong></strong><span></span><i aria-hidden="true"></i>`;
        button.querySelector("strong").textContent = connection.name;
        button.querySelector("span").textContent = `${platformLabel(connection.platform)} · ${statusLabel(connection.status)}`;
        button.querySelector("i").className = `port-status-dot ${connection.status}`;
        button.addEventListener("click", () => {
          state.selectConnection(connection.id);
          logs = [];
          nextLogCursor = null;
          render();
          if (activeTab === "logs") loadLogs().catch(showError);
        });
        list.append(button);
      });
      $("#port-empty").hidden = Boolean(snapshot?.connections?.length);
    }

    function renderPermissionForm(connection) {
      ["events", "people", "answers", "resources", "insights"].forEach((name) => {
        $(`#port-grant-${name}`).checked = Boolean(connection?.grants?.[name]);
      });
      $("#port-grant-patterns").value = connection?.grants?.patterns || "off";
      $("#port-save-grants").disabled = !connection || connection.status === "revoked" || busy.has(`permissions:${connection?.id || ""}`);
    }

    function renderDiagnostic(connection) {
      const result = connection ? diagnosticByConnection.get(connection.id) : null;
      const button = $("#port-diagnostic-button");
      button.disabled = !connection || connection.status === "revoked" || Boolean(result?.loading) || busy.has(`diagnostic:${connection?.id || ""}`);
      button.setAttribute("aria-label", result ? "重新测试" : "测试连接");
      button.title = result ? "重新测试" : "测试连接";
      const copy = $("#port-diagnostic-result");
      if (!connection) copy.textContent = "选择连接后可运行本机检测";
      else if (!result) copy.textContent = "尚未检测";
      else if (result.loading) copy.textContent = "正在检测…";
      else if (connection.status === "paused" && result.status === "passed") copy.textContent = `当前已暂停 · 上次本机检测通过 · ${result.duration_ms} ms · ${formatTime(result.tested_at)}`;
      else copy.textContent = `${result.status === "passed" ? "本机检测通过" : `检测失败：${result.reason || "连接不可用"}`} · ${result.duration_ms} ms · ${formatTime(result.tested_at)}`;
    }

    function renderLogs() {
      const target = $("#port-log-list");
      target.replaceChildren();
      if (snapshot?.logs_incomplete) {
        const warning = document.createElement("p");
        warning.className = "port-log-warning";
        warning.textContent = "部分时段的运行记录不完整；权限、暂停和撤销仍按当前状态执行。";
        target.append(warning);
      }
      if (!logs.length) {
        const empty = document.createElement("p");
        empty.className = "port-log-empty";
        empty.textContent = "当前连接还没有运行记录。";
        target.append(empty);
      }
      logs.forEach((item) => {
        const details = document.createElement("details");
        details.className = "port-log-row";
        const summary = document.createElement("summary");
        summary.textContent = `${formatTime(item.time)} · ${item.action === "connection_test" ? "本机检测" : item.action} · ${item.status === "completed" ? "通过" : "失败"}`;
        const body = document.createElement("dl");
        [["耗时", `${item.duration_ms} ms`], ["返回数量", String(item.returned_count)], ["阻断原因", item.reason], ["请求编号", item.request_id]].forEach(([term, value]) => {
          const dt = document.createElement("dt"); dt.textContent = term;
          const dd = document.createElement("dd"); dd.textContent = value;
          body.append(dt, dd);
        });
        details.append(summary, body);
        target.append(details);
      });
      const loadMore = $("#port-load-more-logs");
      loadMore.hidden = !nextLogCursor;
      loadMore.disabled = busy.has(`logs:${selected()?.id || ""}`);
      loadMore.textContent = loadMore.disabled ? "加载中…" : "加载更早记录";
    }

    function renderDetail() {
      const connection = selected();
      $("#port-detail").hidden = !connection;
      if (!connection) return;
      $("#port-connection-name").textContent = connection.name;
      $("#port-connection-subtitle").textContent = `本机安全通道 · ${statusLabel(connection.status)}`;
      $("#port-connection-state").textContent = statusLabel(connection.status);
      const toggle = $("#port-connection-toggle");
      toggle.textContent = connection.status === "paused" ? "恢复" : "暂停";
      toggle.disabled = connection.status === "revoked" || busy.has(`state:${connection.id}`);
      $("#port-revoke-connection").textContent = `撤销“${connection.name}”`;
      $("#port-revoke-connection").disabled = connection.status === "revoked" || busy.has(`state:${connection.id}`);
      $("#port-technical-store").textContent = connection.store_id;
      $("#port-technical-transport").textContent = connection.technical_transport;
      $("#port-technical-generation").textContent = String(connection.generation);
      document.querySelectorAll("[data-port-tab]").forEach((button) => {
        const active = button.dataset.portTab === activeTab;
        button.classList.toggle("active", active);
        button.setAttribute("aria-selected", active ? "true" : "false");
        button.tabIndex = active ? 0 : -1;
      });
      $("#port-permissions-panel").hidden = activeTab !== "permissions";
      $("#port-logs-panel").hidden = activeTab !== "logs";
      renderPermissionForm(connection);
      renderDiagnostic(connection);
      renderLogs();
    }

    function render() {
      if (!snapshot) return;
      $("#port-status-message").textContent = "连接授权固定到创建时的记忆库；以后新增且符合条件的同类记忆会自动纳入。";
      renderOverview();
      renderConnections();
      renderDetail();
    }

    function formGrants(prefix = "port-grant") {
      return {
        events: $(`#${prefix}-events`).checked,
        people: $(`#${prefix}-people`).checked,
        answers: $(`#${prefix}-answers`).checked,
        resources: $(`#${prefix}-resources`).checked,
        insights: $(`#${prefix}-insights`).checked,
        patterns: $(`#${prefix}-patterns`).value,
      };
    }

    function expands(previous, next) {
      if (["events", "people", "answers", "resources", "insights"].some((key) => next[key] && !previous[key])) return true;
      return ["off", "summary", "with_related_events"].indexOf(next.patterns) > ["off", "summary", "with_related_events"].indexOf(previous.patterns);
    }

    async function previewAndCommit(payload, token) {
      const preview = await request("/api/port/grants/preview", { method: "POST", body: payload });
      if (!state.isCurrent(token)) return false;
      const confirmed = window.confirm("获准的记忆片段会发送给所连接的平台处理；数据库仍保留在本机。确认继续吗？");
      if (!confirmed || !state.isCurrent(token)) return false;
      await request("/api/port/grants/commit", { method: "POST", body: { token: preview.token, command_id: commandId("port-grant") } });
      if (!state.isCurrent(token)) return false;
      await refresh();
      return true;
    }

    async function saveGrants() {
      const connection = selected();
      if (!connection) return;
      const key = `permissions:${connection.id}`;
      if (busy.has(key)) return;
      const grants = formGrants();
      const token = state.begin("permissions", connection.id);
      busy.add(key);
      render();
      try {
        if (expands(connection.grants, grants)) {
          await previewAndCommit({ connection_id: connection.id, expected_generation: connection.generation, grants }, token);
        } else {
          await request(`/api/port/connections/${encodeURIComponent(connection.id)}/restrict`, {
            method: "POST",
            body: { grants, expected_generation: connection.generation, command_id: commandId("port-restrict") },
          });
          if (state.isCurrent(token)) await refresh();
        }
      } finally {
        busy.delete(key);
        render();
      }
    }

    async function createConnection(event) {
      event.preventDefault();
      if (busy.has("create")) return;
      const form = event.currentTarget;
      const name = form.elements.name.value.trim();
      const platform = form.elements.platform.value;
      const token = state.begin("create", "global");
      busy.add("create");
      render();
      try {
        const created = await previewAndCommit({ name, platform, grants: formGrants("port-create-grant") }, token);
        if (created) {
          form.reset();
          $("#port-create-dialog").close();
          state.selectConnection(snapshot.connections.at(-1)?.id || null);
        }
      } finally {
        busy.delete("create");
        render();
      }
    }

    async function changeConnectionState(status) {
      const connection = selected();
      if (!connection) return;
      const key = `state:${connection.id}`;
      if (busy.has(key)) return;
      const token = state.begin("state", connection.id);
      busy.add(key);
      render();
      try {
        await request(`/api/port/connections/${encodeURIComponent(connection.id)}/state`, {
          method: "POST",
          body: { status, expected_generation: connection.generation, command_id: commandId(`port-${status}`) },
        });
        if (state.isCurrent(token)) await refresh();
      } finally {
        busy.delete(key);
        render();
      }
    }

    async function diagnose() {
      const connection = selected();
      if (!connection) return;
      const key = `diagnostic:${connection.id}`;
      if (busy.has(key) || diagnosticByConnection.get(connection.id)?.loading) return;
      const token = state.begin("diagnostic", connection.id);
      busy.add(key);
      diagnosticByConnection.set(connection.id, { loading: true });
      renderDiagnostic(connection);
      try {
        const result = await request(`/api/port/connections/${encodeURIComponent(connection.id)}/diagnose`, { method: "POST", body: {} });
        if (!state.isCurrent(token)) return;
        diagnosticByConnection.set(connection.id, result);
        renderDiagnostic(connection);
        if (activeTab === "logs") await loadLogs();
      } catch (error) {
        if (error?.stale) return;
        if (!state.isCurrent(token)) return;
        diagnosticByConnection.set(connection.id, { status: "failed", reason: error.message, duration_ms: 0, tested_at: Date.now() / 1000 });
        renderDiagnostic(connection);
      } finally {
        busy.delete(key);
        const current = selected();
        if (current?.id === connection.id) renderDiagnostic(current);
      }
    }

    async function loadLogs(append = false) {
      const connection = selected();
      if (!connection) return;
      const key = `logs:${connection.id}`;
      if (busy.has(key)) return;
      const token = state.begin("logs", connection.id);
      const params = new URLSearchParams({ limit: "30" });
      if (append && nextLogCursor) params.set("cursor", nextLogCursor.join(":"));
      busy.add(key);
      renderLogs();
      try {
        const result = await request(`/api/port/connections/${encodeURIComponent(connection.id)}/logs?${params}`);
        if (!state.isCurrent(token)) return;
        logs = append ? [...logs, ...(result.items || [])] : (result.items || []);
        nextLogCursor = result.next_cursor || null;
        if (result.incomplete) snapshot.logs_incomplete = true;
      } finally {
        busy.delete(key);
        if (selected()?.id === connection.id) renderLogs();
      }
    }

    function bind() {
      document.querySelectorAll("[data-settings-page]").forEach((button) => button.addEventListener("click", () => setPage(button.dataset.settingsPage)));
      const tabs = [...document.querySelectorAll("[data-port-tab]")];
      tabs.forEach((button) => {
        button.addEventListener("click", () => {
          activeTab = button.dataset.portTab;
          renderDetail();
          if (activeTab === "logs") loadLogs().catch(showError);
        });
        button.addEventListener("keydown", (event) => {
          const current = tabs.indexOf(button);
          const next = event.key === "Home"
            ? 0
            : event.key === "End"
              ? tabs.length - 1
              : event.key === "ArrowRight"
                ? (current + 1) % tabs.length
                : event.key === "ArrowLeft"
                  ? (current - 1 + tabs.length) % tabs.length
                  : -1;
          if (next < 0) return;
          event.preventDefault();
          tabs[next].focus();
          tabs[next].click();
        });
      });
      $("#port-new-connection").addEventListener("click", () => $("#port-create-dialog").showModal());
      $("#port-create-cancel").addEventListener("click", () => $("#port-create-dialog").close());
      $("#port-create-form").addEventListener("submit", (event) => createConnection(event).catch(showError));
      $("#port-save-grants").addEventListener("click", () => saveGrants().catch(showError));
      $("#port-diagnostic-button").addEventListener("click", () => diagnose().catch(showError));
      $("#port-load-more-logs").addEventListener("click", () => loadLogs(true).catch(showError));
      $("#port-connection-toggle").addEventListener("click", () => {
        const connection = selected();
        if (connection) changeConnectionState(connection.status === "paused" ? "active" : "paused").catch(showError);
      });
      $("#port-revoke-connection").addEventListener("click", () => {
        const connection = selected();
        if (connection && window.confirm(`撤销“${connection.name}”后不可恢复，确认继续吗？`)) changeConnectionState("revoked").catch(showError);
      });
      $("#port-global-pause").addEventListener("click", async () => {
        if (busy.has("global")) return;
        busy.add("global");
        render();
        try {
          await request("/api/port/global-pause", { method: "POST", body: { paused: !snapshot.global_paused, expected_generation: snapshot.global_generation, command_id: commandId("port-global") } });
          await refresh();
        } catch (error) { showError(error); }
        finally {
          busy.delete("global");
          render();
        }
      });
    }

    bind();
    return { bootstrap, refresh, reviewSnapshot, setPage, state };
  }

  return { createController, createMemoryPortState };
});
