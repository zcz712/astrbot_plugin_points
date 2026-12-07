/* 积分中心前端：通过 AstrBot 独立插件页面 Bridge 调用后端 Web API。 */
(function () {
  "use strict";

  const bridgeCandidates = () =>
    window.AstrBotPluginView || window.AstrBotPluginPage || null;
  let bridge = bridgeCandidates();
  const state = {
    plugins: [],
    selected: null,
    schema: {},
    secrets: {},
    readonly: true,
  };

  const $ = (selector) => document.querySelector(selector);
  const $$ = (selector) => Array.from(document.querySelectorAll(selector));

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  let toastTimer = null;
  function toast(message, kind) {
    const node = $("#toast");
    node.textContent = message;
    node.className = "toast" + (kind ? " toast-" + kind : "");
    node.hidden = false;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      node.hidden = true;
    }, 3600);
  }

  function errorText(error) {
    if (!error) return "未知错误";
    return error.message || String(error);
  }

  async function apiGet(path) {
    return bridge.apiGet(path);
  }

  async function apiPost(path, body) {
    return bridge.apiPost(path, body);
  }

  // ------------------------------------------------------------------
  // 概览
  // ------------------------------------------------------------------
  async function loadOverview() {
    const data = await apiGet("overview");
    $("#stat-users").textContent = data.users ?? 0;
    $("#stat-points").textContent = Number(data.total_points ?? 0).toLocaleString();
    $("#stat-reserved").textContent = Number(data.reserved ?? 0).toLocaleString();
    $("#stat-held").textContent = data.held_reservations ?? 0;
    $("#stat-linked").textContent = data.linked_plugins ?? 0;
    $("#managed-authors").textContent =
      "可管理作者：" + (data.managed_authors || []).join("、");
  }

  // ------------------------------------------------------------------
  // 插件链接
  // ------------------------------------------------------------------
  async function loadPlugins() {
    state.plugins = await apiGet("plugins");
    renderPlugins();
    renderConfigSidebar();
  }

  function renderPlugins() {
    const container = $("#plugin-list");
    if (!state.plugins.length) {
      container.innerHTML =
        '<p class="empty">没有找到作者为 zcz712 的插件。请确认插件已安装，然后点击右上角「刷新」。</p>';
      return;
    }
    container.innerHTML = state.plugins
      .map((plugin) => {
        const disabled = !plugin.activated ? " disabled" : "";
        const tag = plugin.activated
          ? '<span class="badge badge-ok">已启用</span>'
          : '<span class="badge badge-off">未启用</span>';
        return `
          <article class="plugin-card${plugin.activated ? "" : " is-disabled"}">
            <div class="plugin-info">
              <h3>${escapeHtml(plugin.display_name || plugin.name)}</h3>
              <p class="muted">${escapeHtml(plugin.name)} · ${escapeHtml(
                plugin.author
              )} · v${escapeHtml(plugin.version || "?")}</p>
              <div class="plugin-tags">
                ${tag}
                ${
                  plugin.has_config
                    ? '<span class="badge">可编辑配置</span>'
                    : '<span class="badge">无配置</span>'
                }
              </div>
            </div>
            <div class="plugin-actions">
              <label class="switch" title="${plugin.activated ? "链接开关" : "插件未启用"}">
                <input type="checkbox" data-toggle="${escapeHtml(
                  plugin.name
                )}" ${plugin.linked ? "checked" : ""}${disabled} />
                <span></span>
              </label>
              <button class="btn btn-ghost btn-small" type="button" data-edit="${escapeHtml(
                plugin.name
              )}"${plugin.has_config ? "" : " disabled"}>编辑配置</button>
            </div>
          </article>`;
      })
      .join("");

    $$("[data-toggle]").forEach((input) => {
      input.addEventListener("change", () => toggleLink(input));
    });
    $$("[data-edit]").forEach((button) => {
      button.addEventListener("click", () => {
        switchTab("config");
        loadConfig(button.dataset.edit);
      });
    });
  }

  async function toggleLink(input) {
    const name = input.dataset.toggle;
    const linked = input.checked;
    input.disabled = true;
    try {
      await apiPost("plugins/link", { name, linked });
      const plugin = state.plugins.find((item) => item.name === name);
      if (plugin) plugin.linked = linked;
      toast(linked ? "已链接 " + name : "已取消链接 " + name, "ok");
      await Promise.all([loadOverview(), loadPlugins()]);
      if (state.selected === name) {
        await loadConfig(name);
      }
    } catch (error) {
      input.checked = !linked;
      toast("操作失败：" + errorText(error), "error");
    } finally {
      input.disabled = false;
    }
  }

  // ------------------------------------------------------------------
  // 配置
  // ------------------------------------------------------------------
  function renderConfigSidebar() {
    const linked = state.plugins.filter((plugin) => plugin.linked);
    const container = $("#config-plugin-list");
    if (!linked.length) {
      container.innerHTML = '<p class="empty">暂无已链接插件</p>';
      return;
    }
    container.innerHTML = linked
      .map(
        (plugin) => `
        <button class="config-plugin${state.selected === plugin.name ? " active" : ""}"
          type="button" data-config="${escapeHtml(plugin.name)}">
          <strong>${escapeHtml(plugin.display_name || plugin.name)}</strong>
          <span class="muted">${escapeHtml(plugin.name)}</span>
        </button>`
      )
      .join("");
    $$("[data-config]").forEach((button) => {
      button.addEventListener("click", () => loadConfig(button.dataset.config));
    });
  }

  function fieldRow(key, field, value) {
    const type = field.type || "string";
    const label = field.description || key;
    const hint = field.hint ? `<p class="field-hint">${escapeHtml(field.hint)}</p>` : "";
    let control = "";
    if (field.secret) {
      const setText = state.secrets[key] ? "已设置（留空表示不修改）" : "未设置";
      control = `<input class="input" type="password" autocomplete="new-password"
        data-key="${escapeHtml(key)}" data-secret="1" placeholder="${escapeHtml(
        setText
      )}" />`;
    } else if (type === "bool") {
      control = `<label class="switch switch-inline"><input type="checkbox" data-key="${escapeHtml(
        key
      )}"${value ? " checked" : ""} /><span></span></label>`;
    } else if (type === "int" || type === "float") {
      const step = type === "int" ? "1" : "any";
      control = `<input class="input" type="number" step="${step}" data-key="${escapeHtml(
        key
      )}" value="${escapeHtml(value ?? "")}" />`;
    } else if (type === "text" || type === "list" || type === "object" || type === "dict" || type === "template_list") {
      const text =
        type === "text"
          ? value ?? ""
          : JSON.stringify(value ?? (type === "list" ? [] : {}), null, 2);
      control = `<textarea class="input textarea" rows="${
        type === "text" ? 3 : 6
      }" data-key="${escapeHtml(key)}" data-kind="${escapeHtml(type)}">${escapeHtml(
        text
      )}</textarea>`;
    } else {
      control = `<input class="input" type="text" data-key="${escapeHtml(
        key
      )}" value="${escapeHtml(value ?? "")}" />`;
    }
    return `<div class="field" data-field="${escapeHtml(key)}">
      <label class="field-label">${escapeHtml(label)}
        <code>${escapeHtml(key)}</code>${field.secret ? ' <span class="badge">secret</span>' : ""}
      </label>
      ${control}${hint}
    </div>`;
  }

  async function loadConfig(name) {
    state.selected = name;
    renderConfigSidebar();
    $("#config-form").innerHTML = '<p class="empty">加载中…</p>';
    $("#config-actions").hidden = true;
    $("#config-message").textContent = "";
    try {
      const data = await apiGet("plugins/" + encodeURIComponent(name) + "/config");
      state.schema = data.schema || {};
      state.secrets = data.secrets || {};
      state.readonly = Boolean(data.readonly);
      const plugin = state.plugins.find((item) => item.name === name);
      $("#config-title").textContent = plugin
        ? plugin.display_name || plugin.name
        : name;
      $("#config-message").textContent = data.message || "";
      const keys = Object.keys(state.schema);
      if (!keys.length) {
        $("#config-form").innerHTML = '<p class="empty">该插件没有可编辑配置。</p>';
        return;
      }
      $("#config-form").innerHTML = keys
        .map((key) => fieldRow(key, state.schema[key] || {}, data.values?.[key]))
        .join("");
      $$("#config-form input, #config-form textarea").forEach((input) => {
        input.disabled = state.readonly;
      });
      $("#config-actions").hidden = state.readonly;
      $("#config-search").value = "";
      applySearch();
    } catch (error) {
      $("#config-form").innerHTML = '<p class="empty">加载配置失败。</p>';
      toast("加载配置失败：" + errorText(error), "error");
    }
  }

  function collectValues() {
    const values = {};
    $$("#config-form [data-key]").forEach((input) => {
      const key = input.dataset.key;
      const field = state.schema[key] || {};
      const type = field.type || "string";
      if (input.dataset.secret) {
        if (input.value !== "") values[key] = input.value;
        return;
      }
      if (type === "bool") {
        values[key] = Boolean(input.checked);
      } else if (type === "int") {
        values[key] = Number.parseInt(input.value, 10);
      } else if (type === "float") {
        values[key] = Number.parseFloat(input.value);
      } else if (type === "list") {
        const text = input.value.trim();
        if (!text) values[key] = [];
        else {
          try {
            values[key] = JSON.parse(text);
          } catch {
            values[key] = text
              .split(",")
              .map((item) => item.trim())
              .filter(Boolean);
          }
        }
      } else if (["object", "dict", "template_list"].includes(type)) {
        try {
          values[key] = JSON.parse(input.value || "{}");
        } catch {
          throw new Error(key + " 不是合法 JSON");
        }
      } else {
        values[key] = input.value;
      }
    });
    return values;
  }

  async function saveConfig(event) {
    event.preventDefault();
    if (!state.selected || state.readonly) return;
    let values;
    try {
      values = collectValues();
    } catch (error) {
      toast(errorText(error), "error");
      return;
    }
    const risky =
      Object.keys(state.secrets).length > 0 ||
      Object.values(state.schema).some((field) =>
        ["list", "object", "dict", "template_list"].includes(field.type)
      );
    if (risky && !window.confirm("将要保存配置，其中包含 secret 或 JSON 字段，确认继续？")) {
      return;
    }
    try {
      const result = await apiPost(
        "plugins/" + encodeURIComponent(state.selected) + "/config",
        { values }
      );
      toast(result.message || "配置已保存", "ok");
    } catch (error) {
      toast("保存失败：" + errorText(error), "error");
    }
  }

  function applySearch() {
    const keyword = ($("#config-search").value || "").trim().toLowerCase();
    $$("#config-form .field").forEach((field) => {
      const text = field.textContent.toLowerCase();
      field.hidden = Boolean(keyword) && !text.includes(keyword);
    });
  }

  // ------------------------------------------------------------------
  // 预留维护
  // ------------------------------------------------------------------
  const STATUS_LABELS = {
    held: "冻结中",
    committed: "已结算",
    released: "已释放",
    expired: "已过期",
  };

  async function loadReservations() {
    const records = await apiGet("reservations");
    const body = $("#reservation-body");
    if (!records.length) {
      body.innerHTML = '<tr><td colspan="7" class="empty">暂无预留记录</td></tr>';
      return;
    }
    body.innerHTML = records
      .map((record) => {
        const canRelease = record.status === "held";
        return `<tr>
          <td><code>${escapeHtml(record.id)}</code></td>
          <td>${escapeHtml(record.user_key)}</td>
          <td>${escapeHtml(record.amount)}</td>
          <td><span class="badge badge-${escapeHtml(record.status)}">${escapeHtml(
          STATUS_LABELS[record.status] || record.status
        )}</span></td>
          <td>${escapeHtml(record.created_at)}</td>
          <td>${escapeHtml(record.expires_at)}</td>
          <td>${
            canRelease
              ? `<button class="btn btn-danger btn-small" type="button" data-release="${escapeHtml(
                  record.id
                )}">释放</button>`
              : ""
          }</td>
        </tr>`;
      })
      .join("");
    $$("[data-release]").forEach((button) => {
      button.addEventListener("click", () => releaseReservation(button.dataset.release));
    });
  }

  async function releaseReservation(id) {
    if (!window.confirm("确认手动释放预留 " + id + "？此操作会归还冻结积分。")) return;
    try {
      await apiPost("reservations/" + encodeURIComponent(id) + "/release", {});
      toast("已释放预留 " + id, "ok");
      await Promise.all([loadReservations(), loadOverview()]);
    } catch (error) {
      toast("释放失败：" + errorText(error), "error");
    }
  }

  async function cleanupReservations() {
    try {
      const result = await apiPost("reservations/cleanup", {});
      toast("已清理 " + (result.expired || 0) + " 条过期预留", "ok");
      await Promise.all([loadReservations(), loadOverview()]);
    } catch (error) {
      toast("清理失败：" + errorText(error), "error");
    }
  }

  // ------------------------------------------------------------------
  // 页面交互
  // ------------------------------------------------------------------
  function switchTab(tab) {
    $$(".tab").forEach((button) => {
      button.classList.toggle("active", button.dataset.tab === tab);
    });
    $$(".panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === "panel-" + tab);
    });
    if (tab === "maintenance") {
      loadReservations().catch((error) =>
        toast("加载预留失败：" + errorText(error), "error")
      );
    }
    if (tab === "config") {
      renderConfigSidebar();
    }
  }

  async function refreshAll() {
    try {
      await Promise.all([loadOverview(), loadPlugins()]);
      if ($("#panel-maintenance").classList.contains("active")) {
        await loadReservations();
      }
    } catch (error) {
      toast("加载失败：" + errorText(error), "error");
    }
  }

  function bindEvents() {
    $$(".tab").forEach((button) => {
      button.addEventListener("click", () => switchTab(button.dataset.tab));
    });
    $("#refresh-btn").addEventListener("click", refreshAll);
    $("#cleanup-btn").addEventListener("click", cleanupReservations);
    $("#config-form").addEventListener("submit", saveConfig);
    $("#config-cancel").addEventListener("click", () => {
      if (state.selected) loadConfig(state.selected);
    });
    $("#config-search").addEventListener("input", applySearch);
  }

  async function waitForBridge(timeoutMs = 4000) {
    const deadline = Date.now() + timeoutMs;
    while (!bridge && Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 50));
      bridge = bridgeCandidates();
    }
    return bridge;
  }

  async function boot() {
    if (!(await waitForBridge())) {
      $("#plugin-list").innerHTML =
        '<p class="empty">未检测到 AstrBot 插件页面 Bridge，无法读取积分数据。<br>' +
        "请确认 AstrBot >= 4.30，并从 WebUI 的插件页打开本页；" +
        "如果已经是从插件页打开，请重载插件后刷新页面。</p>";
      return;
    }
    try {
      const ctx = await bridge.ready();
      document.documentElement.dataset.theme = ctx && ctx.isDark ? "dark" : "light";
    } catch (error) {
      toast("页面初始化失败：" + errorText(error), "error");
    }
    bindEvents();
    await refreshAll();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
