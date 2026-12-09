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
    usersQuery: "",
    usersPage: 1,
    usersMaxPoints: 1000000,
    // 裸 QQ 号建档时使用的默认平台前缀（QQ 适配器实例 ID，随部署而异）
    defaultPlatform: "aiocqhttp",
    userAdjustTarget: null,
    echo: {
      available: null,
      reason: "",
      message: "",
      linked: false,
      limits: {},
      status: "pending",
      mode: "",
      query: "",
      page: 1,
      counts: null,
    },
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

  async function apiGet(path, params) {
    const query = {};
    if (params) {
      for (const [key, value] of Object.entries(params)) {
        if (value !== undefined && value !== null && value !== "") {
          query[key] = value;
        }
      }
    }
    if (Object.keys(query).length) return bridge.apiGet(path, query);
    return bridge.apiGet(path);
  }

  async function apiPost(path, body) {
    return bridge.apiPost(path, body);
  }

  function fmtTime(value) {
    const text = String(value || "");
    if (!text) return "—";
    return text.replace("T", " ").slice(0, 16);
  }

  function describeUmo(umo) {
    const parts = String(umo || "").split(":");
    if (parts.length !== 3) return String(umo || "") || "—";
    const label = parts[1].includes("Group") ? "群聊" : "私聊";
    return label + " " + parts[2];
  }

  function openDialog(id) {
    const dialog = document.getElementById(id);
    if (dialog && typeof dialog.showModal === "function") dialog.showModal();
    return dialog;
  }

  function closeDialog(id) {
    const dialog = document.getElementById(id);
    if (dialog && typeof dialog.close === "function") dialog.close();
  }

  // 页面内确认弹窗：插件页 iframe 的 sandbox 会拦截 window.confirm/alert，
  // 所有二次确认必须使用 <dialog>。
  let confirmState = null;

  function confirmDialog(options) {
    const {
      title = "确认操作",
      message = "",
      confirmText = "确认",
      danger = true,
    } = options || {};
    return new Promise((resolve) => {
      confirmState = { resolve };
      $("#dialog-confirm-title").textContent = title;
      $("#dialog-confirm-message").textContent = message;
      const ok = $("#dialog-confirm-ok");
      ok.textContent = confirmText;
      ok.className = "btn " + (danger ? "btn-danger" : "btn-primary");
      openDialog("dialog-confirm");
    });
  }

  function settleConfirm(result) {
    if (!confirmState) return;
    const { resolve } = confirmState;
    confirmState = null;
    closeDialog("dialog-confirm");
    resolve(result);
  }

  // ------------------------------------------------------------------
  // 概览
  // ------------------------------------------------------------------
  async function loadOverview() {
    const data = await apiGet("overview");
    $("#stat-users").textContent = data.users ?? 0;
    $("#stat-reserved").textContent = Number(data.reserved ?? 0).toLocaleString();
    $("#stat-held").textContent = data.held_reservations ?? 0;
    $("#stat-linked").textContent = data.linked_plugins ?? 0;
    $("#managed-authors").textContent =
      "可管理作者：" + (data.managed_authors || []).join("、");
  }

  // ------------------------------------------------------------------
  // 用户积分
  // ------------------------------------------------------------------
  async function loadUsers() {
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

  function renderPager(selector, page, totalPages, onPage) {
    const container = $(selector);
    if (!container) return;
    totalPages = Math.max(1, totalPages || 1);
    page = Math.min(Math.max(1, page || 1), totalPages);
    if (totalPages <= 1) {
      container.innerHTML = "";
      return;
    }
    const parts = [];
    parts.push(
      `<button class="btn btn-ghost btn-small" type="button" data-page="${page - 1}"${
        page <= 1 ? " disabled" : ""
      }>上一页</button>`
    );
    parts.push(`<span class="muted pager-label">第 ${page} / ${totalPages} 页</span>`);
    parts.push(
      `<button class="btn btn-ghost btn-small" type="button" data-page="${page + 1}"${
        page >= totalPages ? " disabled" : ""
      }>下一页</button>`
    );
    container.innerHTML = parts.join("");
    $$(selector + " [data-page]").forEach((button) => {
      button.addEventListener("click", () => onPage(Number(button.dataset.page)));
    });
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

  // ------------------------------------------------------------------
  // 回声洞管理
  // ------------------------------------------------------------------
  const ECHO_STATUS_TABS = [
    ["pending", "待审核"],
    ["approved", "已通过"],
    ["rejected", "已拒绝"],
    ["", "全部"],
  ];

  const ECHO_REASONS = {
    not_installed: "未安装回声洞插件（astrbot_plugin_echo_chamber）。",
    not_managed: "回声洞插件作者不在「可管理作者」列表内。",
    inactive: "回声洞插件未启用，请先在插件管理里启用。",
    unsupported: "回声洞插件版本过旧，缺少管理接口（需要 v2.2.0 及以上）。",
    not_linked: "回声洞尚未链接到积分中心。",
  };

  async function loadEchoTab() {
    const root = $("#echo-root");
    try {
      const status = await apiGet("echo/status");
      state.echo.available = Boolean(status.available);
      state.echo.reason = status.reason || "";
      state.echo.message = status.message || "";
      state.echo.linked = Boolean(status.linked);
      state.echo.limits = status.limits || {};
      state.echo.counts = status.counts || null;
      if (!status.available) {
        renderEchoUnavailable(root);
        return;
      }
      renderEchoShell(root);
      await loadEchoList();
    } catch (error) {
      root.innerHTML =
        '<p class="empty">回声洞状态加载失败：' + escapeHtml(errorText(error)) + "</p>";
    }
  }

  function renderEchoUnavailable(root) {
    const reason = state.echo.reason;
    const linkable = reason === "not_linked";
    const plugin = state.plugins.find((item) => item.name === "astrbot_plugin_echo_chamber");
    const canLink =
      linkable && plugin && plugin.activated && plugin.name && state.reason_can_link !== false;
    root.innerHTML = `
      <div class="hint-box">
        <p>${escapeHtml(ECHO_REASONS[reason] || state.echo.message || "回声洞暂不可管理。")}</p>
        ${
          linkable
            ? `<p class="field-hint">注意：链接后，若回声洞配置里开启了「require_points」，
               用户投稿将开始按积分收费（默认开启，30 积分/条）。
               可用聊天指令「回声积分开关 关」保持免费。</p>
               <button class="btn btn-primary" type="button" id="echo-link-btn"${
                 canLink ? "" : " disabled"
               }>立即链接回声洞</button>`
            : ""
        }
      </div>`;
    const linkButton = $("#echo-link-btn");
    if (linkButton) {
      linkButton.addEventListener("click", async () => {
        linkButton.disabled = true;
        try {
          await apiPost("plugins/link", {
            name: "astrbot_plugin_echo_chamber",
            linked: true,
          });
          toast("已链接回声洞", "ok");
          await Promise.all([loadOverview(), loadPlugins(), loadEchoTab()]);
        } catch (error) {
          linkButton.disabled = false;
          toast("链接失败：" + errorText(error), "error");
        }
      });
    }
  }

  function renderEchoShell(root) {
    const limits = state.echo.limits || {};
    const counts = state.echo.counts || {};
    const tabsHtml = ECHO_STATUS_TABS.map(([value, label]) => {
      const count = value === "" ? counts.all : counts[value];
      return `
        <button class="subtab${state.echo.status === value ? " active" : ""}"
          type="button" data-echo-tab="${escapeHtml(value)}">
          ${escapeHtml(label)}<span class="count-badge">${escapeHtml(
        count == null ? "-" : count
      )}</span>
        </button>`;
    }).join("");
    root.innerHTML = `
      <div class="panel-head">
        <div class="subtabs">${tabsHtml}</div>
        <div class="toolbar">
          <input id="echo-search" class="input input-inline" type="search"
            placeholder="编号 / 内容 / 投稿人…" value="${escapeHtml(state.echo.query)}" />
          <select id="echo-mode" class="input input-inline">
            <option value="">全部方式</option>
            <option value="anonymous"${state.echo.mode === "anonymous" ? " selected" : ""}>匿名</option>
            <option value="public"${state.echo.mode === "public" ? " selected" : ""}>公开</option>
          </select>
          <button class="btn btn-primary btn-small" type="button" id="echo-add-btn">+ 添加回声</button>
        </div>
      </div>
      <div id="echo-list" class="echo-list">
        <p class="empty">加载中…</p>
      </div>
      <div class="pager" id="echo-pager"></div>
      <p class="field-hint">
        字数限制 ${escapeHtml(limits.min_length ?? "?")}-${escapeHtml(
      limits.max_length ?? "?"
    )} 字；昵称最多 ${escapeHtml(limits.max_nickname_length ?? "?")} 字。
      </p>`;
    $$("[data-echo-tab]").forEach((button) => {
      button.addEventListener("click", () => {
        state.echo.status = button.dataset.echoTab;
        state.echo.page = 1;
        renderEchoShell(root);
        loadEchoList().catch((error) => toast("加载失败：" + errorText(error), "error"));
      });
    });
    $("#echo-add-btn").addEventListener("click", openEchoAddDialog);
    const modeSelect = $("#echo-mode");
    modeSelect.addEventListener("change", () => {
      state.echo.mode = modeSelect.value;
      state.echo.page = 1;
      loadEchoList().catch((error) => toast("加载失败：" + errorText(error), "error"));
    });
    const search = $("#echo-search");
    search.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        state.echo.query = search.value.trim();
        state.echo.page = 1;
        loadEchoList().catch((error) => toast("加载失败：" + errorText(error), "error"));
      }
    });
  }

  async function loadEchoList() {
    if (!state.echo.available) return;
    const container = $("#echo-list");
    if (!container) return;
    try {
      const data = await apiGet("echo/list", {
        status: state.echo.status,
        mode: state.echo.mode,
        q: state.echo.query,
        page: state.echo.page,
        page_size: 10,
      });
      if (!data.items || !data.items.length) {
        container.innerHTML = '<p class="empty">没有符合条件的回声。</p>';
        renderPager("#echo-pager", 1, 1, () => {});
        return;
      }
      container.innerHTML = data.items.map(renderEchoCard).join("");
      bindEchoActions(container);
      renderPager("#echo-pager", data.page, data.total_pages, (page) => {
        state.echo.page = page;
        loadEchoList().catch((error) => toast("加载失败：" + errorText(error), "error"));
      });
    } catch (error) {
      container.innerHTML =
        '<p class="empty">加载回声列表失败：' + escapeHtml(errorText(error)) + "</p>";
    }
  }

  function renderEchoCard(item) {
    const payment = item.payment || {};
    const paymentLabel =
      payment.mode === "points"
        ? `积分（${escapeHtml(payment.amount ?? 0)}）`
        : escapeHtml(payment.mode_label || "免费");
    const actions = [];
    if (item.status === "pending") {
      actions.push(
        `<button class="btn btn-primary btn-small" type="button" data-echo-approve="${escapeHtml(
          item.id
        )}">通过</button>`
      );
      actions.push(
        `<button class="btn btn-danger btn-small" type="button" data-echo-reject="${escapeHtml(
          item.id
        )}">拒绝</button>`
      );
    } else if (item.status === "approved") {
      actions.push(
        `<button class="btn btn-danger btn-small" type="button" data-echo-reject="${escapeHtml(
          item.id
        )}" data-echo-takedown="1">下架</button>`
      );
    } else if (item.status === "rejected") {
      actions.push(
        `<button class="btn btn-primary btn-small" type="button" data-echo-approve="${escapeHtml(
          item.id
        )}">重新通过</button>`
      );
    }
    actions.push(
      `<button class="btn btn-ghost btn-small" type="button" data-echo-edit="${escapeHtml(
        item.id
      )}">编辑</button>`
    );
    actions.push(
      `<button class="btn btn-danger btn-small" type="button" data-echo-delete="${escapeHtml(
        item.id
      )}">移除</button>`
    );
    const rejectLine =
      item.status === "rejected" && item.reject_reason
        ? `<p class="echo-reject-reason">理由：${escapeHtml(item.reject_reason)}</p>`
        : "";
    const meta = [];
    meta.push(`投稿人：${escapeHtml(item.author_name || "未知")}`);
    if (item.author_id) meta.push(`（${escapeHtml(item.author_id)}）`);
    if (item.source_umo) meta.push("来源：" + escapeHtml(describeUmo(item.source_umo)));
    meta.push("投稿时间：" + escapeHtml(fmtTime(item.created_at)));
    if (item.reviewed_by) {
      meta.push(
        "审核：" + escapeHtml(item.reviewed_by) + " " + escapeHtml(fmtTime(item.reviewed_at))
      );
    }
    if (item.updated_by) {
      meta.push("最后编辑：" + escapeHtml(item.updated_by) + " " + escapeHtml(fmtTime(item.updated_at)));
    }
    return `
      <article class="echo-card" data-echo-id="${escapeHtml(item.id)}"
        data-echo-mode="${escapeHtml(item.mode)}"
        data-echo-status="${escapeHtml(item.status)}"
        data-echo-nickname="${escapeHtml(item.nickname)}"
        data-echo-reason="${escapeHtml(item.reject_reason)}">
        <div class="echo-card-head">
          <span class="echo-id">#${escapeHtml(item.id)}</span>
          <span class="badge badge-${escapeHtml(item.status)}">${escapeHtml(
      item.status_label || item.status
    )}</span>
          <span class="badge">${escapeHtml(item.mode_label || item.mode)}</span>
          <span class="badge">${paymentLabel}</span>
          <span class="muted echo-length">${escapeHtml(item.length ?? "")} 字</span>
        </div>
        <p class="echo-content">${escapeHtml(item.content)}</p>
        ${rejectLine}
        <p class="muted echo-meta">${meta.map(escapeHtml).join(" · ")}</p>
        <div class="echo-actions">${actions.join("")}</div>
      </article>`;
  }

  function bindEchoActions(container) {
    $$("[data-echo-approve]", container).forEach((button) => {
      button.addEventListener("click", () =>
        reviewEcho(button.dataset.echoApprove, true, "", null, button)
      );
    });
    $$("[data-echo-reject]", container).forEach((button) => {
      button.addEventListener("click", () => openEchoRejectDialog(button));
    });
    $$("[data-echo-edit]", container).forEach((button) => {
      button.addEventListener("click", () => openEchoEditDialog(button));
    });
    $$("[data-echo-delete]", container).forEach((button) => {
      button.addEventListener("click", () => deleteEcho(button.dataset.echoDelete));
    });
  }

  function findEchoItem(id) {
    const cards = $$("#echo-list .echo-card");
    for (const card of cards) {
      if (String(card.dataset.echoId) === String(id)) {
        return {
          content: (card.querySelector(".echo-content") || {}).textContent || "",
        };
      }
    }
    return { content: "" };
  }

  async function reviewEcho(id, approve, reason, notify, button) {
    if (button) button.disabled = true;
    const body = { approve };
    if (reason !== null && reason !== undefined) body.reason = reason;
    if (notify !== null && notify !== undefined) body.notify = notify;
    try {
      const result = await apiPost(
        "echo/" + encodeURIComponent(id) + "/review",
        body
      );
      toast(
        approve
          ? `已通过 #${id}，进入回声洞`
          : `已${result.echo && result.echo.status === "rejected" ? "拒绝/下架" : "处理"} #${id}`,
        "ok"
      );
      await loadEchoTab();
      await loadOverview();
    } catch (error) {
      if (button) button.disabled = false;
      toast("操作失败：" + errorText(error), "error");
    }
  }

  function openEchoRejectDialog(button) {
    const id = button.dataset.echoReject;
    const takedown = button.dataset.echoTakedown === "1";
    $("#echo-reject-id").value = id;
    $("#echo-reject-approve").value = "false";
    $("#dialog-echo-reject-title").textContent = takedown
      ? `下架回声 #${id}`
      : `拒绝回声 #${id}`;
    $("#echo-reject-submit").textContent = takedown ? "确认下架" : "确认拒绝";
    $("#echo-reject-preview").textContent = findEchoItem(id).content.slice(0, 120);
    $("#echo-reject-reason").value = "";
    $("#echo-reject-notify").checked = true;
    openDialog("dialog-echo-reject");
  }

  async function submitEchoReject(event) {
    event.preventDefault();
    const id = $("#echo-reject-id").value;
    const reason = $("#echo-reject-reason").value.trim();
    const notify = $("#echo-reject-notify").checked;
    await reviewEcho(id, false, reason, notify);
    closeDialog("dialog-echo-reject");
  }

  function openEchoEditDialog(button) {
    const id = button.dataset.echoEdit;
    const card = button.closest(".echo-card");
    const content = (card.querySelector(".echo-content") || {}).textContent || "";
    const isPublic = card.dataset.echoMode === "public";
    const isRejected = card.dataset.echoStatus === "rejected";
    $("#echo-edit-id").value = id;
    $("#echo-edit-content").value = content;
    $("#echo-edit-count").textContent = content.length + " 字";
    $("#echo-edit-mode").value = isPublic ? "public" : "anonymous";
    $("#echo-edit-nickname").value = isPublic ? card.dataset.echoNickname || "" : "";
    $("#echo-edit-nickname-field").hidden = !isPublic;
    $("#echo-edit-reject-field").hidden = !isRejected;
    $("#echo-edit-reject").value = isRejected ? card.dataset.echoReason || "" : "";
    const limits = state.echo.limits || {};
    $("#echo-edit-limits").textContent = `字数限制 ${
      limits.min_length ?? "?"
    }-${limits.max_length ?? "?"} 字，昵称最多 ${limits.max_nickname_length ?? "?"} 字。`;
    openDialog("dialog-echo-edit");
  }

  async function submitEchoEdit(event) {
    event.preventDefault();
    const id = $("#echo-edit-id").value;
    const body = {
      content: $("#echo-edit-content").value,
      mode: $("#echo-edit-mode").value,
    };
    if (body.mode === "public") body.nickname = $("#echo-edit-nickname").value;
    if (!$("#echo-edit-reject-field").hidden) {
      body.reject_reason = $("#echo-edit-reject").value;
    }
    try {
      await apiPost("echo/" + encodeURIComponent(id) + "/update", body);
      toast("已保存 #" + id, "ok");
      closeDialog("dialog-echo-edit");
      await loadEchoList();
    } catch (error) {
      toast("保存失败：" + errorText(error), "error");
    }
  }

  async function deleteEcho(id) {
    const confirmed = await confirmDialog({
      title: "移除回声 #" + id,
      message: "确认移除回声 #" + id + "？该操作不可恢复，且积分不退还。",
      confirmText: "确认移除",
    });
    if (!confirmed) return;
    try {
      await apiPost("echo/" + encodeURIComponent(id) + "/delete", {});
      toast("已移除 #" + id, "ok");
      await loadEchoTab();
      await loadOverview();
    } catch (error) {
      toast("移除失败：" + errorText(error), "error");
    }
  }

  function openEchoAddDialog() {
    $("#echo-add-content").value = "";
    $("#echo-add-count").textContent = "0 字";
    $("#echo-add-batch").checked = false;
    $("#echo-add-mode").value = "anonymous";
    $("#echo-add-nickname").value = "";
    $("#echo-add-nickname-field").hidden = true;
    $("#echo-add-continue").checked = false;
    const limits = state.echo.limits || {};
    $("#echo-add-limits").textContent = `字数限制 ${
      limits.min_length ?? "?"
    }-${limits.max_length ?? "?"} 字，昵称最多 ${limits.max_nickname_length ?? "?"} 字。`;
    openDialog("dialog-echo-add");
  }

  async function submitEchoAdd(event) {
    event.preventDefault();
    const content = $("#echo-add-content").value;
    const batch = $("#echo-add-batch").checked;
    if (!content.trim()) {
      toast("正文不能为空", "error");
      return;
    }
    const body = {
      content,
      batch,
      mode: $("#echo-add-mode").value,
    };
    if (body.mode === "public") body.nickname = $("#echo-add-nickname").value;
    try {
      const result = await apiPost("echo/create", body);
      const created = (result.created || []).length;
      toast(`已添加 ${created} 条回声（无需审核，直接可抽到）`, "ok");
      if ($("#echo-add-continue").checked) {
        $("#echo-add-content").value = "";
        $("#echo-add-count").textContent = "0 字";
        await loadEchoTab();
      } else {
        closeDialog("dialog-echo-add");
        await loadEchoTab();
      }
      await loadOverview();
    } catch (error) {
      toast("添加失败：" + errorText(error), "error");
    }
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
        await loadEchoTab();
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
    if (risky) {
      const confirmed = await confirmDialog({
        title: "保存配置",
        message: "将要保存的配置包含 secret 或 JSON 字段，确认继续？",
        confirmText: "继续保存",
        danger: false,
      });
      if (!confirmed) return;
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

  // ------------------------------------------------------------------
  // 页面交互
  // ------------------------------------------------------------------
  const TAB_LOADERS = {
    users: () => loadUsers(),
    echo: () => loadEchoTab(),
    links: () => {},
    config: () => renderConfigSidebar(),
    maintenance: () => loadReservations(),
  };

  function switchTab(tab) {
    $$(".tab").forEach((button) => {
      button.classList.toggle("active", button.dataset.tab === tab);
    });
    $$(".panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === "panel-" + tab);
    });
    const loader = TAB_LOADERS[tab];
    if (loader) {
      Promise.resolve(loader()).catch((error) =>
        toast("加载失败：" + errorText(error), "error")
      );
    }
  }

  async function refreshAll() {
    try {
      await Promise.all([loadOverview(), loadPlugins()]);
      const activeTab = ($$(".tab.active")[0] || {}).dataset
        ? $$(".tab.active")[0].dataset.tab
        : null;
      const loader = activeTab ? TAB_LOADERS[activeTab] : null;
      if (loader) await Promise.resolve(loader());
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

    // 用户积分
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

    // 回声洞管理
    $("#dialog-echo-add-form").addEventListener("submit", submitEchoAdd);
    $("#dialog-echo-edit-form").addEventListener("submit", submitEchoEdit);
    $("#dialog-echo-reject-form").addEventListener("submit", submitEchoReject);
    $("#echo-add-content").addEventListener("input", () => {
      $("#echo-add-count").textContent =
        $("#echo-add-content").value.length + " 字";
    });
    $("#echo-edit-content").addEventListener("input", () => {
      $("#echo-edit-count").textContent =
        $("#echo-edit-content").value.length + " 字";
    });
    $("#echo-add-mode").addEventListener("change", () => {
      $("#echo-add-nickname-field").hidden = $("#echo-add-mode").value !== "public";
    });
    $("#echo-edit-mode").addEventListener("change", () => {
      $("#echo-edit-nickname-field").hidden = $("#echo-edit-mode").value !== "public";
    });

    // 弹窗关闭按钮
    $$("[data-close]").forEach((button) => {
      button.addEventListener("click", () => closeDialog(button.dataset.close));
    });

    // 确认弹窗（sandbox iframe 会拦截 window.confirm）
    $("#dialog-confirm-ok").addEventListener("click", () => settleConfirm(true));
    $("#dialog-confirm-cancel").addEventListener("click", () => settleConfirm(false));
    $("#dialog-confirm").addEventListener("cancel", (event) => {
      event.preventDefault();
      settleConfirm(false);
    });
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
      const banner = $("#bridge-error");
      banner.textContent =
        "未检测到 AstrBot 插件页面 Bridge，无法读取积分数据。" +
        "请确认 AstrBot >= 4.30，并从 WebUI 的插件页打开本页；" +
        "如果已经是从插件页打开，请重载插件后刷新页面。";
      banner.hidden = false;
      $("#plugin-list").innerHTML =
        '<p class="empty">未检测到 Bridge，无法读取数据。</p>';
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
