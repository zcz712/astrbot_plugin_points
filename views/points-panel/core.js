/* 积分中心前端公共层：状态、Bridge 调用、DOM 工具、弹窗、分页与标签页注册。 */

const bridgeCandidates = () =>
  window.AstrBotPluginView || window.AstrBotPluginPage || null;
let bridge = bridgeCandidates();

export const state = {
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
  ledger: { query: "", kind: "", page: 1 },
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

// 跨模块运行时调用：由入口 app.js 注入实现，避免模块间循环 import
export const hooks = {
  loadPlugins: async () => {},
  loadEchoTab: async () => {},
};

export function getBridge() {
  return bridge;
}

export async function waitForBridge(timeoutMs = 4000) {
  const deadline = Date.now() + timeoutMs;
  while (!bridge && Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 50));
    bridge = bridgeCandidates();
  }
  return bridge;
}

export const $ = (selector) => document.querySelector(selector);
export const $$ = (selector) => Array.from(document.querySelectorAll(selector));

export function escapeHtml(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

let toastTimer = null;
export function toast(message, kind) {
  const node = $("#toast");
  node.textContent = message;
  node.className = "toast" + (kind ? " toast-" + kind : "");
  node.hidden = false;
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    node.hidden = true;
  }, 3600);
}

export function errorText(error) {
  if (!error) return "未知错误";
  return error.message || String(error);
}

export async function apiGet(path, params) {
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

export async function apiPost(path, body) {
  return bridge.apiPost(path, body);
}

// 面板上传：Bridge SDK 的 multipart 上传，一次一个文件，后端字段名固定为 file
export async function upload(path, file) {
  return bridge.upload(path, file);
}

export function fmtTime(value) {
  const text = String(value || "");
  if (!text) return "—";
  return text.replace("T", " ").slice(0, 16);
}

export function describeUmo(umo) {
  const parts = String(umo || "").split(":");
  if (parts.length !== 3) return String(umo || "") || "—";
  const label = parts[1].includes("Group") ? "群聊" : "私聊";
  return label + " " + parts[2];
}

export function openDialog(id) {
  const dialog = document.getElementById(id);
  if (dialog && typeof dialog.showModal === "function") dialog.showModal();
  return dialog;
}

export function closeDialog(id) {
  const dialog = document.getElementById(id);
  if (dialog && typeof dialog.close === "function") dialog.close();
}

// 页面内确认弹窗：插件页 iframe 的 sandbox 会拦截 window.confirm/alert，
// 所有二次确认必须使用 <dialog>。
let confirmState = null;

export function confirmDialog(options) {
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

export function renderPager(selector, page, totalPages, onPage) {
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

// ------------------------------------------------------------------
// 概览
// ------------------------------------------------------------------
export async function loadOverview() {
  const data = await apiGet("overview");
  $("#stat-users").textContent = data.users ?? 0;
  $("#stat-reserved").textContent = Number(data.reserved ?? 0).toLocaleString();
  $("#stat-held").textContent = data.held_reservations ?? 0;
  $("#stat-linked").textContent = data.linked_plugins ?? 0;
  $("#managed-authors").textContent =
    "可管理作者：" + (data.managed_authors || []).join("、");
}

// ------------------------------------------------------------------
// 标签页注册
// ------------------------------------------------------------------
const TAB_LOADERS = {};

export function registerTabLoader(tab, loader) {
  TAB_LOADERS[tab] = loader;
}

export function getActiveTabLoader() {
  const active = $$(".tab.active")[0];
  const tab = active && active.dataset ? active.dataset.tab : null;
  return tab ? TAB_LOADERS[tab] || null : null;
}

export function switchTab(tab) {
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

export function bindCommonEvents() {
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
