/* 积分中心前端入口：装配各功能模块，等待 Bridge 并启动页面。 */
import {
  $,
  $$,
  bindCommonEvents,
  errorText,
  getActiveTabLoader,
  getBridge,
  hooks,
  loadOverview,
  registerTabLoader,
  switchTab,
  toast,
  waitForBridge,
} from "./core.js";
import {
  bindConfigEvents,
  bindMaintenanceEvents,
  bindUsersEvents,
  loadPlugins,
  loadReservations,
  loadUsers,
  renderConfigSidebar,
} from "./plugins.js";
import { bindEchoEvents, loadEchoTab } from "./echo.js";
import { bindLedgerEvents, loadLedger } from "./ledger.js";
import { bindGachaEvents, loadGachaTab } from "./gacha.js";

// 注入跨模块调用，解除 echo.js 与 plugins.js 的循环依赖
hooks.loadPlugins = loadPlugins;
hooks.loadEchoTab = loadEchoTab;

registerTabLoader("users", () => loadUsers());
registerTabLoader("ledger", () => loadLedger());
registerTabLoader("echo", () => loadEchoTab());
registerTabLoader("gacha", () => loadGachaTab());
registerTabLoader("links", () => {});
registerTabLoader("config", () => renderConfigSidebar());
registerTabLoader("maintenance", () => loadReservations());

function bindEvents() {
  $$(".tab").forEach((button) => {
    button.addEventListener("click", () => switchTab(button.dataset.tab));
  });
  $("#refresh-btn").addEventListener("click", refreshAll);
  bindUsersEvents();
  bindLedgerEvents();
  bindConfigEvents();
  bindMaintenanceEvents();
  bindEchoEvents();
  bindGachaEvents();
  bindCommonEvents();
}

async function refreshAll() {
  try {
    await Promise.all([loadOverview(), loadPlugins()]);
    const loader = getActiveTabLoader();
    if (loader) await Promise.resolve(loader());
  } catch (error) {
    toast("加载失败：" + errorText(error), "error");
  }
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
    const ctx = await getBridge().ready();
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
