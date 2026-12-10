/* 积分中心前端：用户积分、插件链接、配置编辑与预留维护。 */
import {
  $,
  $$,
  apiGet,
  apiPost,
  closeDialog,
  confirmDialog,
  errorText,
  escapeHtml,
  fmtTime,
  hooks,
  loadOverview,
  openDialog,
  renderPager,
  state,
  switchTab,
  toast,
} from "./core.js";

// ------------------------------------------------------------------
// 用户积分
// ------------------------------------------------------------------
export async function loadUsers() {
  const body = $("#user-table-body");
  try {
    const data = await apiGet("users", {
      q: state.usersQuery,
      page: state.usersPage,
      page_size: 20,
    });
    state.usersMaxPoints = data.max_points ?? state.usersMaxPoints;
    if (data.default_platform) state.defaultPlatform = data.default_platform;
    if (!data.items || !data.items.length) {
      const keyword = state.usersQuery.trim();
      const numeric = /^\d+$/.test(keyword);
      body.innerHTML = `<tr><td colspan="8" class="empty">
        没有匹配「${escapeHtml(keyword || "全部")}」的用户记录。
        ${
          numeric
            ? `<button class="btn btn-ghost btn-small" type="button" id="users-empty-adjust">为 QQ ${escapeHtml(
                keyword
              )} 调整积分</button>`
            : ""
        }
      </td></tr>`;
      const emptyAdjust = $("#users-empty-adjust");
      if (emptyAdjust) {
        emptyAdjust.addEventListener("click", () => {
          // 输入模式并预填该 QQ 号：仍走后端默认平台建档
          openUserDialog("", "add", keyword);
        });
      }
      renderPager("#users-pager", 1, 1, () => {});
      return;
    }
    body.innerHTML = data.items
      .map(
        (user) => `
      <tr>
        <td><code>${escapeHtml(user.user_id)}</code></td>
        <td>${escapeHtml(user.platform)}</td>
        <td>${escapeHtml(user.points)}</td>
        <td>${escapeHtml(user.available)}</td>
        <td>${escapeHtml(user.reserved)}</td>
        <td>${
          user.checked_in_today
            ? '<span class="badge badge-ok">已签到</span>'
            : '<span class="badge">未签到</span>'
        }</td>
        <td>${escapeHtml(user.streak)} / ${escapeHtml(user.total_checkin)}</td>
        <td class="row-actions">
          <button class="btn btn-ghost btn-small" type="button" data-user-add="${escapeHtml(
            user.key
          )}">加分</button>
          <button class="btn btn-ghost btn-small" type="button" data-user-reduce="${escapeHtml(
            user.key
          )}">扣分</button>
          <button class="btn btn-ghost btn-small" type="button" data-user-set="${escapeHtml(
            user.key
          )}">设值</button>
        </td>
      </tr>`
      )
      .join("");
    $$("[data-user-add]").forEach((button) => {
      button.addEventListener("click", () =>
        openUserDialog(button.dataset.userAdd, "add")
      );
    });
    $$("[data-user-reduce]").forEach((button) => {
      button.addEventListener("click", () =>
        openUserDialog(button.dataset.userReduce, "reduce")
      );
    });
    $$("[data-user-set]").forEach((button) => {
      button.addEventListener("click", () =>
        openUserDialog(button.dataset.userSet, "set")
      );
    });
    renderPager("#users-pager", data.page, data.total_pages, (page) => {
      state.usersPage = page;
      loadUsers().catch((error) => toast("加载失败：" + errorText(error), "error"));
    });
  } catch (error) {
    body.innerHTML =
      '<tr><td colspan="8" class="empty">加载用户积分失败。</td></tr>';
    toast("加载用户积分失败：" + errorText(error), "error");
  }
}

const USER_ACTION_LABELS = { add: "增加", reduce: "减少", set: "设置" };

function openUserDialog(userId, action, prefill) {
  state.userAdjustTarget = { userId, action };
  $("#dialog-user-target").textContent = userId
    ? "目标用户：" + userId
    : "目标用户：尚未填写 QQ 号";
  const amountInput = $("#dialog-user-amount");
  amountInput.value = "0";
  $$('#dialog-user-actions input[name="user-action"]').forEach((radio) => {
    radio.checked = radio.value === action;
    radio.disabled = Boolean(userId);
  });
  updateUserInfoLine();
  openDialog("dialog-user");
  if (!userId) {
    $("#dialog-user-target").innerHTML =
      '目标 QQ 号：<input id="dialog-user-id" class="input input-inline" type="text" placeholder="纯数字 QQ 号" />';
    const input = $("#dialog-user-id");
    if (input) {
      if (prefill) input.value = prefill;
      input.focus();
    }
  }
}

async function updateUserInfoLine() {
  const target = state.userAdjustTarget || {};
  const info = $("#dialog-user-info");
  const hint = $("#dialog-user-hint");
  hint.textContent = "";
  if (!target.userId) {
    info.textContent =
      "新 QQ 号用「增加」会自动建档（平台前缀：" +
      (state.defaultPlatform || "aiocqhttp") +
      "）。";
    return;
  }
  try {
    const data = await apiGet("users", { q: target.userId, page_size: 1 });
    const items = data.items || [];
    // 完整键按 key 精确匹配；裸 QQ 号按平台 + user_id 匹配
    const user = target.userId.includes(":")
      ? items.find((item) => item.key === target.userId)
      : items.find(
          (item) =>
            item.user_id === target.userId &&
            (!data.default_platform ||
              item.platform === data.default_platform)
        );
    if (!user) {
      info.textContent = "该用户暂无积分记录（用「增加」会自动建档）。";
      return;
    }
    info.textContent =
      "当前积分 " +
      user.points +
      "，可用 " +
      user.available +
      "，冻结 " +
      user.reserved;
  } catch {
    info.textContent = "";
  }
}

async function submitUserAdjust(event) {
  event.preventDefault();
  const actionRadio = document.querySelector(
    '#dialog-user-actions input[name="user-action"]:checked'
  );
  const action = actionRadio ? actionRadio.value : "add";
  let userId = state.userAdjustTarget ? state.userAdjustTarget.userId : "";
  if (!userId) {
    const input = $("#dialog-user-id");
    userId = input ? input.value.trim() : "";
  }
  const amount = Number.parseInt($("#dialog-user-amount").value, 10);
  if (!userId) {
    toast("请填写 QQ 号", "error");
    return;
  }
  if (!Number.isFinite(amount) || amount < 0) {
    toast("数量必须是不小于 0 的整数", "error");
    return;
  }
  try {
    const result = await apiPost("users/adjust", { user_id: userId, action, amount });
    toast(
      `已${USER_ACTION_LABELS[action]}积分：${result.change.before} → ${result.change.after}` +
        (result.message ? "（" + result.message + "）" : ""),
      "ok"
    );
    closeDialog("dialog-user");
    await Promise.all([loadUsers(), loadOverview()]);
  } catch (error) {
    toast("调整失败：" + errorText(error), "error");
  }
}

export function bindUsersEvents() {
  const runUserSearch = () => {
    state.usersQuery = $("#user-search").value.trim();
    state.usersPage = 1;
    loadUsers().catch((error) => toast("加载失败：" + errorText(error), "error"));
  };
  $("#user-search").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      runUserSearch();
    }
  });
  $("#user-search-btn").addEventListener("click", runUserSearch);
  $("#user-reset-btn").addEventListener("click", () => {
    $("#user-search").value = "";
    state.usersQuery = "";
    state.usersPage = 1;
    loadUsers().catch((error) => toast("加载失败：" + errorText(error), "error"));
  });
  $("#user-adjust-new").addEventListener("click", () => openUserDialog("", "add"));
  $("#dialog-user-form").addEventListener("submit", submitUserAdjust);
  $("#dialog-user-actions").addEventListener("change", updateUserInfoLine);
}

// ------------------------------------------------------------------
// 插件链接
// ------------------------------------------------------------------
export async function loadPlugins() {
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
      const manageButton =
        plugin.has_echo_admin && plugin.linked
          ? `<button class="btn btn-primary btn-small" type="button" data-manage="${escapeHtml(
              plugin.name
            )}">管理回声</button>`
          : "";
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
            ${manageButton}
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
  $$("[data-manage]").forEach((button) => {
    button.addEventListener("click", () => switchTab("echo"));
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
    if (name === "astrbot_plugin_echo_chamber") {
      await hooks.loadEchoTab();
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
// 配置侧栏顶部的「积分中心设置」是本插件自身，提交走 settings 接口
const SETTINGS_TARGET = "__points_settings__";

export function renderConfigSidebar() {
  const linked = state.plugins.filter((plugin) => plugin.linked);
  const container = $("#config-plugin-list");
  const settingsEntry = `
    <button class="config-plugin${
      state.selected === SETTINGS_TARGET ? " active" : ""
    }" type="button" data-settings-entry>
      <strong>积分中心设置</strong>
      <span class="muted">签到奖励 · 上限 · 时区</span>
    </button>`;
  const pluginEntries = linked
    .map(
      (plugin) => `
      <button class="config-plugin${state.selected === plugin.name ? " active" : ""}"
        type="button" data-config="${escapeHtml(plugin.name)}">
        <strong>${escapeHtml(plugin.display_name || plugin.name)}</strong>
        <span class="muted">${escapeHtml(plugin.name)}</span>
      </button>`
    )
    .join("");
  container.innerHTML =
    settingsEntry +
    pluginEntries +
    (linked.length ? "" : '<p class="empty">暂无已链接插件</p>');
  $$("[data-config]").forEach((button) => {
    button.addEventListener("click", () => loadConfig(button.dataset.config));
  });
  const entry = $("[data-settings-entry]");
  if (entry) {
    entry.addEventListener("click", () => loadSettings());
  }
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

async function loadFormInto(selected, endpoint, fallbackTitle) {
  state.selected = selected;
  renderConfigSidebar();
  $("#config-form").innerHTML = '<p class="empty">加载中…</p>';
  $("#config-actions").hidden = true;
  $("#config-message").textContent = "";
  try {
    const data = await apiGet(endpoint);
    state.schema = data.schema || {};
    state.secrets = data.secrets || {};
    state.readonly = Boolean(data.readonly);
    const plugin = state.plugins.find((item) => item.name === selected);
    $("#config-title").textContent = plugin
      ? plugin.display_name || plugin.name
      : fallbackTitle || selected;
    $("#config-message").textContent = data.message || "";
    const keys = Object.keys(state.schema);
    if (!keys.length) {
      $("#config-form").innerHTML = '<p class="empty">没有可编辑配置。</p>';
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

export async function loadConfig(name) {
  return loadFormInto(name, "plugins/" + encodeURIComponent(name) + "/config");
}

// 积分中心自身设置：复用配置表单，提交到 settings 接口
export async function loadSettings() {
  return loadFormInto(SETTINGS_TARGET, "settings", "积分中心设置");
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
  if (risky) {
    const confirmed = await confirmDialog({
      title: "保存配置",
      message: "将要保存的配置包含 secret 或 JSON 字段，确认继续？",
      confirmText: "继续保存",
      danger: false,
    });
    if (!confirmed) return;
  }
  const endpoint =
    state.selected === SETTINGS_TARGET
      ? "settings"
      : "plugins/" + encodeURIComponent(state.selected) + "/config";
  try {
    const result = await apiPost(endpoint, { values });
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

export function bindConfigEvents() {
  $("#config-form").addEventListener("submit", saveConfig);
  $("#config-cancel").addEventListener("click", () => {
    if (state.selected) loadConfig(state.selected);
  });
  $("#config-search").addEventListener("input", applySearch);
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

export async function loadReservations() {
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
        <td>${escapeHtml(fmtTime(record.created_at))}</td>
        <td>${escapeHtml(fmtTime(record.expires_at))}</td>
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
  const confirmed = await confirmDialog({
    title: "释放预留",
    message: "确认手动释放预留 " + id + "？此操作会归还冻结积分。",
    confirmText: "确认释放",
  });
  if (!confirmed) return;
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

export function bindMaintenanceEvents() {
  $("#cleanup-btn").addEventListener("click", cleanupReservations);
}
