/* 积分中心前端：回声洞管理（状态、审核、编辑、添加）。 */
import {
  $,
  $$,
  apiGet,
  apiPost,
  closeDialog,
  confirmDialog,
  describeUmo,
  errorText,
  escapeHtml,
  fmtTime,
  hooks,
  loadOverview,
  openDialog,
  renderPager,
  state,
  toast,
} from "./core.js";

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

export async function loadEchoTab() {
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
        await Promise.all([loadOverview(), hooks.loadPlugins(), loadEchoTab()]);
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

export function bindEchoEvents() {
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
}
