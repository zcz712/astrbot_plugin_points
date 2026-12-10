/* 积分中心前端：收藏集抽卡管理（卡池 / 收藏品 / 用户），代理 gacha_admin_api。 */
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
  openDialog,
  renderPager,
  state,
  toast,
  upload,
} from "./core.js";

const gacha = {
  available: null,
  reason: "",
  message: "",
  counts: null,
  pools: [],
  view: "pools", // pools | items | users
  activePoolId: null,
  rarities: [],
  itemsPage: 1,
  itemsQuery: "",
  users: [],
  userDetail: null,
  userQuery: "",
};

const GACHA_REASONS = {
  not_installed: "未安装收藏集抽卡插件（astrbot_plugin_collection_gacha）。",
  not_managed: "收藏集抽卡插件作者不在「可管理作者」列表内。",
  inactive: "收藏集抽卡插件未启用，请先在插件管理里启用。",
  unsupported: "收藏集抽卡插件版本过旧，缺少管理接口（需要 v1.0.0 及以上）。",
  not_linked: "收藏集抽卡尚未链接到积分中心。",
};

function activePool() {
  return gacha.pools.find((pool) => pool.id === gacha.activePoolId) || null;
}

function rarityPercent(rarities, weight) {
  const total = rarities.reduce((sum, rarity) => sum + Number(rarity.weight || 0), 0);
  if (!total || !Number(weight)) return "0%";
  return ((Number(weight) / total) * 100).toFixed(1) + "%";
}

// ------------------------------------------------------------------
// 标签页入口
// ------------------------------------------------------------------
export async function loadGachaTab() {
  const root = $("#gacha-root");
  try {
    const status = await apiGet("gacha/status");
    gacha.available = Boolean(status.available);
    gacha.reason = status.reason || "";
    gacha.message = status.message || "";
    gacha.counts = status.counts || null;
    if (!status.available) {
      renderGachaUnavailable(root);
      return;
    }
    gacha.pools = (await apiGet("gacha/pools")).items || [];
    if (
      gacha.activePoolId &&
      !gacha.pools.some((pool) => pool.id === gacha.activePoolId)
    ) {
      gacha.activePoolId = null;
    }
    if (!gacha.activePoolId && gacha.pools.length) {
      gacha.activePoolId = gacha.pools[0].id;
    }
    renderGachaShell(root);
    await reloadView();
  } catch (error) {
    root.innerHTML =
      '<p class="empty">收藏集抽卡状态加载失败：' +
      escapeHtml(errorText(error)) +
      "</p>";
  }
}

function renderGachaUnavailable(root) {
  const linkable = gacha.reason === "not_linked";
  const plugin = state.plugins.find(
    (item) => item.name === "astrbot_plugin_collection_gacha"
  );
  const canLink = linkable && plugin && plugin.activated;
  root.innerHTML = `
    <div class="hint-box">
      <p>${escapeHtml(GACHA_REASONS[gacha.reason] || gacha.message || "收藏集抽卡暂不可管理。")}</p>
      ${
        linkable
          ? `<button class="btn btn-primary" type="button" id="gacha-link-btn"${
              canLink ? "" : " disabled"
            }>立即链接收藏集抽卡</button>`
          : ""
      }
    </div>`;
  const linkButton = $("#gacha-link-btn");
  if (linkButton) {
    linkButton.addEventListener("click", async () => {
      linkButton.disabled = true;
      try {
        await apiPost("plugins/link", {
          name: "astrbot_plugin_collection_gacha",
          linked: true,
        });
        toast("已链接收藏集抽卡", "ok");
        await loadGachaTab();
      } catch (error) {
        linkButton.disabled = false;
        toast("链接失败：" + errorText(error), "error");
      }
    });
  }
}

function renderGachaShell(root) {
  const counts = gacha.counts || {};
  const views = [
    ["pools", "卡池"],
    ["items", "收藏品"],
    ["users", "用户"],
  ];
  const tabs = views
    .map(
      ([value, label]) => `
      <button class="subtab${gacha.view === value ? " active" : ""}"
        type="button" data-gacha-view="${value}">${label}</button>`
    )
    .join("");
  const summary = counts.pools
    ? `<span class="muted">卡池 ${counts.pools}（开放 ${counts.open_pools}）· 藏品 ${counts.items}
       · 持有 ${counts.instances} · 抽卡 ${counts.draws} · 转赠 ${counts.gifts}
       · 禁抽 ${counts.blocked_users}</span>`
    : "";
  root.innerHTML = `
    <div class="panel-head">
      <div class="subtabs">${tabs}</div>
      <div class="toolbar" id="gacha-toolbar"></div>
    </div>
    <p class="muted">${summary}</p>
    <div id="gacha-view"><p class="empty">加载中…</p></div>`;
  $$("[data-gacha-view]").forEach((button) => {
    button.addEventListener("click", () => {
      gacha.view = button.dataset.gachaView;
      renderGachaShell(root);
      reloadView().catch((error) =>
        toast("加载失败：" + errorText(error), "error")
      );
    });
  });
}

async function reloadView() {
  const container = $("#gacha-view");
  if (!container) return;
  const toolbar = $("#gacha-toolbar");
  if (toolbar) {
    toolbar.innerHTML =
      gacha.view === "pools"
        ? '<button class="btn btn-primary btn-small" type="button" id="gacha-add-pool">+ 新建卡池</button>'
        : gacha.view === "items"
          ? `<button class="btn btn-ghost btn-small" type="button" id="gacha-rarity-btn">稀有度</button>
             <label class="btn btn-ghost btn-small" style="cursor:pointer">上传图片
               <input type="file" id="gacha-upload-input" accept="image/*" multiple hidden />
             </label>
             <button class="btn btn-ghost btn-small" type="button" id="gacha-packs-btn">待导入</button>
             <button class="btn btn-ghost btn-small" type="button" id="gacha-compress-btn" title="压缩库内全部藏品图片，加快抽卡发图">压缩图片</button>
             <button class="btn btn-primary btn-small" type="button" id="gacha-add-item">+ 新建藏品</button>`
          : "";
  }
  if (gacha.view === "pools") {
    await renderPoolsView(container);
    const addButton = $("#gacha-add-pool");
    if (addButton) addButton.addEventListener("click", () => openPoolDialog(null));
  } else if (gacha.view === "items") {
    if (!gacha.activePoolId && gacha.pools.length) {
      gacha.activePoolId = gacha.pools[0].id;
    }
    if (!gacha.activePoolId) {
      container.innerHTML =
        '<p class="empty">还没有卡池，请先在「卡池」里新建。</p>';
      return;
    }
    await renderItemsView(container);
    bindItemsToolbar();
  } else {
    await renderUsersView(container);
  }
}

// ------------------------------------------------------------------
// 卡池
// ------------------------------------------------------------------
async function renderPoolsView(container) {
  container.innerHTML = '<p class="empty">加载中…</p>';
  try {
    gacha.pools = (await apiGet("gacha/pools")).items || [];
  } catch (error) {
    container.innerHTML =
      '<p class="empty">加载卡池失败：' + escapeHtml(errorText(error)) + "</p>";
    return;
  }
  if (!gacha.pools.length) {
    container.innerHTML =
      '<p class="empty">还没有卡池。点击右上角「+ 新建卡池」，或把图片目录放到 packs/ 后用「待导入」。</p>';
    return;
  }
  container.innerHTML = gacha.pools
    .map(
      (pool) => `
      <article class="plugin-card${pool.status === "open" ? "" : " is-disabled"}">
        <div class="plugin-info">
          <h3>${escapeHtml(pool.name)} <code>${escapeHtml(pool.key)}</code></h3>
          <p class="muted">单抽 ${escapeHtml(pool.single_cost)} · 藏品 ${escapeHtml(
        pool.item_count ?? "?"
      )} · 排序 ${escapeHtml(pool.sort_order)}</p>
          <div class="plugin-tags">
            ${
              pool.status === "open"
                ? '<span class="badge badge-ok">开放中</span>'
                : '<span class="badge badge-off">已关闭</span>'
            }
            ${(pool.rarities || [])
              .map(
                (rarity) =>
                  `<span class="badge">${escapeHtml(rarity.key)}
                   ${rarityPercent(pool.rarities, rarity.weight)}</span>`
              )
              .join("")}
          </div>
        </div>
        <div class="plugin-actions">
          <label class="switch" title="开放开关">
            <input type="checkbox" data-gacha-toggle="${pool.id}"${
        pool.status === "open" ? " checked" : ""
      } />
            <span></span>
          </label>
          <button class="btn btn-ghost btn-small" type="button" data-gacha-edit="${
            pool.id
          }">编辑</button>
          <button class="btn btn-danger btn-small" type="button" data-gacha-del="${
            pool.id
          }">删除</button>
        </div>
      </article>`
    )
    .join("");
  $$("[data-gacha-toggle]").forEach((input) => {
    input.addEventListener("change", () => togglePoolOpen(input));
  });
  $$("[data-gacha-edit]").forEach((button) => {
    button.addEventListener("click", () => {
      openPoolDialog(
        gacha.pools.find((pool) => pool.id === Number(button.dataset.gachaEdit))
      );
    });
  });
  $$("[data-gacha-del]").forEach((button) => {
    button.addEventListener("click", () => deletePool(Number(button.dataset.gachaDel)));
  });
}

async function togglePoolOpen(input) {
  const poolId = Number(input.dataset.gachaToggle);
  const pool = gacha.pools.find((item) => item.id === poolId);
  const open = input.checked;
  input.disabled = true;
  try {
    await apiPost("gacha/pools/" + poolId, {
      status: open ? "open" : "closed",
    });
    if (pool) pool.status = open ? "open" : "closed";
    toast(`卡池「${pool ? pool.name : poolId}」已${open ? "开放" : "关闭"}`, "ok");
  } catch (error) {
    input.checked = !open;
    toast("操作失败：" + errorText(error), "error");
  } finally {
    input.disabled = false;
  }
}

function openPoolDialog(pool) {
  const editing = Boolean(pool);
  $("#dialog-gacha-pool-title").textContent = editing
    ? `编辑卡池：${pool.name}`
    : "新建卡池";
  $("#gacha-pool-id").value = editing ? pool.id : "";
  $("#gacha-pool-key").value = editing ? pool.key : "";
  $("#gacha-pool-key").disabled = editing;
  $("#gacha-pool-name").value = editing ? pool.name : "";
  $("#gacha-pool-desc").value = editing ? pool.description || "" : "";
  $("#gacha-pool-status").value = editing ? pool.status : "closed";
  $("#gacha-pool-single").value = editing ? pool.single_cost : 10;
  $("#gacha-pool-sort").value = editing ? pool.sort_order : 0;
  openDialog("dialog-gacha-pool");
}

async function submitPoolDialog(event) {
  event.preventDefault();
  const poolId = $("#gacha-pool-id").value;
  const values = {
    name: $("#gacha-pool-name").value.trim(),
    description: $("#gacha-pool-desc").value.trim(),
    status: $("#gacha-pool-status").value,
    single_cost: Number.parseInt($("#gacha-pool-single").value, 10) || 0,
    sort_order: Number.parseInt($("#gacha-pool-sort").value, 10) || 0,
  };
  try {
    if (poolId) {
      await apiPost("gacha/pools/" + poolId, values);
    } else {
      values.key = $("#gacha-pool-key").value.trim();
      await apiPost("gacha/pools", values);
    }
    toast("卡池已保存", "ok");
    closeDialog("dialog-gacha-pool");
    await loadGachaTab();
  } catch (error) {
    toast("保存失败：" + errorText(error), "error");
  }
}

async function deletePool(poolId) {
  const pool = gacha.pools.find((item) => item.id === poolId);
  const confirmed = await confirmDialog({
    title: "删除卡池",
    message: `确认删除卡池「${pool ? pool.name : poolId}」？只有从未发出过藏品的卡池才能删除。`,
    confirmText: "确认删除",
  });
  if (!confirmed) return;
  try {
    await apiPost("gacha/pools/" + poolId + "/delete", {});
    toast("卡池已删除", "ok");
    if (gacha.activePoolId === poolId) gacha.activePoolId = null;
    await loadGachaTab();
  } catch (error) {
    toast("删除失败：" + errorText(error), "error");
  }
}

// ------------------------------------------------------------------
// 收藏品（稀有度 + 藏品网格）
// ------------------------------------------------------------------
async function renderItemsView(container) {
  const pool = activePool();
  const poolBar = `
    <div class="panel-head">
      <div class="subtabs">
        ${gacha.pools
          .map(
            (item) => `
            <button class="subtab${item.id === gacha.activePoolId ? " active" : ""}"
              type="button" data-gacha-pool="${item.id}">${escapeHtml(item.name)}</button>`
          )
          .join("")}
      </div>
    </div>`;
  container.innerHTML = `${poolBar}<div id="gacha-rarity-box"></div>
    <div id="gacha-items-box"><p class="empty">加载中…</p></div>
    <div class="pager" id="gacha-items-pager"></div>`;
  $$("[data-gacha-pool]").forEach((button) => {
    button.addEventListener("click", () => {
      gacha.activePoolId = Number(button.dataset.gachaPool);
      gacha.itemsPage = 1;
      reloadView().catch((error) =>
        toast("加载失败：" + errorText(error), "error")
      );
    });
  });
  await Promise.all([renderRarityBox(), loadItemsPage()]);
}

async function renderRarityBox() {
  const box = $("#gacha-rarity-box");
  if (!box) return;
  const pool = activePool();
  try {
    gacha.rarities = (await apiGet(`gacha/pools/${pool.id}/rarities`)).items || [];
  } catch (error) {
    box.innerHTML =
      '<p class="empty">稀有度加载失败：' + escapeHtml(errorText(error)) + "</p>";
    return;
  }
  const rows = gacha.rarities
    .map(
      (rarity, index) => `
      <tr data-rarity-row="${index}">
        <td><input class="input input-inline" data-rarity="key" value="${escapeHtml(
          rarity.key
        )}" style="width:90px" /></td>
        <td><input class="input input-inline" data-rarity="name" value="${escapeHtml(
          rarity.name
        )}" style="width:120px" /></td>
        <td><input class="input input-inline" data-rarity="level" type="number" value="${escapeHtml(
          rarity.level
        )}" style="width:70px" /></td>
        <td><input class="input input-inline" data-rarity="weight" type="number" value="${escapeHtml(
          rarity.weight
        )}" style="width:90px" /></td>
        <td><span class="badge" data-rarity-pct>${rarityPercent(
          gacha.rarities,
          rarity.weight
        )}</span></td>
        <td><button class="btn btn-danger btn-small" type="button" data-rarity-remove="${index}">移除</button></td>
      </tr>`
    )
    .join("");
  box.innerHTML = `
    <details>
      <summary class="muted">稀有度与权重（${gacha.rarities.length} 档）</summary>
      <div class="table-wrap">
        <table>
          <thead><tr><th>标识</th><th>名称</th><th>等级</th><th>权重</th><th>占比</th><th></th></tr></thead>
          <tbody id="gacha-rarity-rows">${rows}</tbody>
        </table>
      </div>
      <div class="form-actions">
        <button class="btn btn-ghost btn-small" type="button" id="gacha-rarity-add">+ 加一档</button>
        <button class="btn btn-primary btn-small" type="button" id="gacha-rarity-save">保存稀有度</button>
      </div>
    </details>`;
  bindRarityEvents();
}

function bindRarityEvents() {
  const recalc = () => {
    const rows = $$("#gacha-rarity-rows [data-rarity-row]");
    const values = rows.map((row) =>
      Number(row.querySelector('[data-rarity="weight"]').value || 0)
    );
    rows.forEach((row, index) => {
      row.querySelector("[data-rarity-pct]").textContent = rarityPercent(
        values.map((weight) => ({ weight })),
        values[index]
      );
    });
  };
  $$("#gacha-rarity-rows [data-rarity='weight']").forEach((input) => {
    input.addEventListener("input", recalc);
  });
  const addButton = $("#gacha-rarity-add");
  if (addButton) {
    addButton.addEventListener("click", () => {
      const rows = $("#gacha-rarity-rows");
      const index = $$("[data-rarity-row]").length;
      const tr = document.createElement("tr");
      tr.dataset.rarityRow = String(index);
      tr.innerHTML = `
        <td><input class="input input-inline" data-rarity="key" value="" style="width:90px" /></td>
        <td><input class="input input-inline" data-rarity="name" value="" style="width:120px" /></td>
        <td><input class="input input-inline" data-rarity="level" type="number" value="${
          index + 1
        }" style="width:70px" /></td>
        <td><input class="input input-inline" data-rarity="weight" type="number" value="10" style="width:90px" /></td>
        <td><span class="badge" data-rarity-pct>—</span></td>
        <td><button class="btn btn-danger btn-small" type="button" data-rarity-remove="${index}">移除</button></td>`;
      rows.appendChild(tr);
      tr.querySelector("[data-rarity-remove]").addEventListener("click", () => {
        tr.remove();
        recalc();
      });
      tr.querySelector("[data-rarity='weight']").addEventListener("input", recalc);
    });
  }
  $$("[data-rarity-remove]").forEach((button) => {
    button.addEventListener("click", (event) => {
      event.target.closest("tr").remove();
      recalc();
    });
  });
  const saveButton = $("#gacha-rarity-save");
  if (saveButton) {
    saveButton.addEventListener("click", async () => {
      const rarities = $$("#gacha-rarity-rows [data-rarity-row]").map((row) => ({
        key: row.querySelector('[data-rarity="key"]').value.trim(),
        name: row.querySelector('[data-rarity="name"]').value.trim(),
        level: Number.parseInt(
          row.querySelector('[data-rarity="level"]').value,
          10
        ),
        weight: Number.parseInt(
          row.querySelector('[data-rarity="weight"]').value,
          10
        ),
      }));
      try {
        const result = await apiPost(
          `gacha/pools/${gacha.activePoolId}/rarities`,
          { rarities }
        );
        gacha.rarities = result.items || rarities;
        toast("稀有度已保存", "ok");
        await loadGachaTab();
      } catch (error) {
        toast("保存失败：" + errorText(error), "error");
      }
    });
  }
}

async function loadItemsPage() {
  const box = $("#gacha-items-box");
  if (!box) return;
  const pool = activePool();
  try {
    const data = await apiGet(`gacha/pools/${pool.id}/items`, {
      page: gacha.itemsPage,
      page_size: 24,
    });
    if (!data.items.length) {
      box.innerHTML =
        '<p class="empty">该卡池还没有藏品。用「上传图片」或「+ 新建藏品」添加。</p>';
      renderPager("#gacha-items-pager", 1, 1, () => {});
      return;
    }
    box.innerHTML = `<div class="gacha-grid">${data.items.map(renderItemCard).join("")}</div>`;
    bindItemEvents();
    renderPager("#gacha-items-pager", data.page, data.total_pages, (page) => {
      gacha.itemsPage = page;
      loadItemsPage().catch((error) =>
        toast("加载失败：" + errorText(error), "error")
      );
    });
    loadThumbnails(data.items);
  } catch (error) {
    box.innerHTML =
      '<p class="empty">加载藏品失败：' + escapeHtml(errorText(error)) + "</p>";
  }
}

function renderItemCard(item) {
  const disabled = !item.enabled;
  return `
    <article class="gacha-card${disabled ? " is-disabled" : ""}" data-item-id="${item.id}">
      <div class="gacha-thumb" data-thumb="${item.id}"><span class="badge badge-${escapeHtml(
    (item.rarity_key || "R").toLowerCase()
  )}">${escapeHtml(item.rarity_key)}</span></div>
      <div class="gacha-card-body">
        <strong>${escapeHtml(item.name)}</strong>
        <p class="muted">${escapeHtml(item.key)} · 已发出 ${escapeHtml(item.issued ?? 0)}</p>
        <div class="plugin-tags">
          ${
            item.enabled
              ? '<span class="badge badge-ok">入池</span>'
              : '<span class="badge badge-off">已下架</span>'
          }
          ${
            item.weight != null
              ? `<span class="badge">权重 ${escapeHtml(item.weight)}</span>`
              : '<span class="badge">均分</span>'
          }
        </div>
      </div>
      <div class="plugin-actions">
        <button class="btn btn-ghost btn-small" type="button" data-item-edit="${item.id}">编辑</button>
        <button class="btn btn-danger btn-small" type="button" data-item-del="${item.id}">删除</button>
      </div>
    </article>`;
}

async function loadThumbnails(items) {
  for (const item of items) {
    const slot = document.querySelector(`[data-thumb="${item.id}"]`);
    if (!slot) continue;
    try {
      const result = await apiGet(`gacha/items/${item.id}/image`, {
        as: "base64",
      });
      if (result && result.data_url && slot.isConnected) {
        const img = document.createElement("img");
        img.src = result.data_url;
        img.alt = item.name;
        slot.prepend(img);
      }
    } catch {
      // 没有本地图片就保持稀有度占位块
    }
  }
}

function bindItemEvents() {
  $$("[data-item-edit]").forEach((button) => {
    button.addEventListener("click", async () => {
      const itemId = Number(button.dataset.itemEdit);
      const pool = activePool();
      try {
        const data = await apiGet(`gacha/pools/${pool.id}/items`, { page_size: 100 });
        const item = (data.items || []).find((entry) => entry.id === itemId);
        if (item) openItemDialog(item);
      } catch (error) {
        toast("加载藏品失败：" + errorText(error), "error");
      }
    });
  });
  $$("[data-item-del]").forEach((button) => {
    button.addEventListener("click", () =>
      deleteItem(Number(button.dataset.itemDel))
    );
  });
}

function openItemDialog(item) {
  const editing = Boolean(item);
  $("#dialog-gacha-item-title").textContent = editing
    ? `编辑藏品：${item.name}`
    : "新建藏品";
  $("#gacha-item-id").value = editing ? item.id : "";
  $("#gacha-item-key").value = editing ? item.key : "";
  $("#gacha-item-name").value = editing ? item.name : "";
  const raritySelect = $("#gacha-item-rarity");
  raritySelect.innerHTML = (gacha.rarities || [])
    .map(
      (rarity) =>
        `<option value="${rarity.id}"${
          editing && item.rarity_id === rarity.id ? " selected" : ""
        }>${escapeHtml(rarity.name)}（${escapeHtml(rarity.key)}）</option>`
    )
    .join("");
  $("#gacha-item-image").value = editing ? item.image || "" : "";
  $("#gacha-item-desc").value = editing ? item.description || "" : "";
  $("#gacha-item-weight").value = editing && item.weight != null ? item.weight : "";
  $("#gacha-item-enabled").checked = editing ? item.enabled : true;
  openDialog("dialog-gacha-item");
}

async function submitItemDialog(event) {
  event.preventDefault();
  const itemId = $("#gacha-item-id").value;
  const values = {
    name: $("#gacha-item-name").value.trim(),
    rarity_id: Number.parseInt($("#gacha-item-rarity").value, 10),
    image: $("#gacha-item-image").value.trim(),
    description: $("#gacha-item-desc").value.trim(),
    weight: $("#gacha-item-weight").value.trim(),
    enabled: $("#gacha-item-enabled").checked,
  };
  try {
    if (itemId) {
      await apiPost("gacha/items/" + itemId, values);
    } else {
      values.key = $("#gacha-item-key").value.trim();
      await apiPost(`gacha/pools/${gacha.activePoolId}/items`, values);
    }
    toast("藏品已保存", "ok");
    closeDialog("dialog-gacha-item");
    await reloadView();
  } catch (error) {
    toast("保存失败：" + errorText(error), "error");
  }
}

async function deleteItem(itemId) {
  const confirmed = await confirmDialog({
    title: "删除藏品",
    message: "确认删除该藏品？只有从未发出过的藏品才能删除；已发出过的可以先下架。",
    confirmText: "确认删除",
  });
  if (!confirmed) return;
  try {
    await apiPost(`gacha/items/${itemId}/delete`, {});
    toast("藏品已删除", "ok");
    await reloadView();
  } catch (error) {
    toast("删除失败：" + errorText(error), "error");
  }
}

function bindItemsToolbar() {
  const rarityButton = $("#gacha-rarity-btn");
  if (rarityButton) {
    rarityButton.addEventListener("click", () => {
      const details = $("#gacha-rarity-box details");
      if (details) details.open = !details.open;
    });
  }
  const addItem = $("#gacha-add-item");
  if (addItem) {
    addItem.addEventListener("click", () => openItemDialog(null));
  }
  const uploadInput = $("#gacha-upload-input");
  if (uploadInput) {
    uploadInput.addEventListener("change", async () => {
      const files = Array.from(uploadInput.files || []);
      if (!files.length) return;
      let ok = 0;
      for (const file of files) {
        try {
          await upload(`gacha/pools/${gacha.activePoolId}/upload`, file);
          ok += 1;
        } catch (error) {
          toast(`上传 ${file.name} 失败：` + errorText(error), "error");
        }
      }
      if (ok) {
        toast(`已上传 ${ok} 张图片`, "ok");
        await loadGachaTab();
      }
      uploadInput.value = "";
    });
  }
  const packsButton = $("#gacha-packs-btn");
  if (packsButton) packsButton.addEventListener("click", openPacksDialog);
  const compressButton = $("#gacha-compress-btn");
  if (compressButton) {
    compressButton.addEventListener("click", async () => {
      compressButton.disabled = true;
      compressButton.textContent = "压缩中…";
      try {
        const result = await apiPost("gacha/images/compress", {});
        toast(result.message || "压缩完成", "ok");
        await loadGachaTab();
      } catch (error) {
        toast("压缩失败：" + errorText(error), "error");
        compressButton.disabled = false;
        compressButton.textContent = "压缩图片";
      }
    });
  }
  const zipInput = $("#gacha-zip-input");
  if (zipInput) {
    zipInput.addEventListener("change", async () => {
      const file = (zipInput.files || [])[0];
      zipInput.value = "";
      if (file) await uploadPackZip(file);
    });
  }
}

async function uploadPackZip(file) {
  try {
    const result = await upload("gacha/import-zip", file);
    toast(result.message || "zip 已解压到待导入", "ok");
    if (result.skipped_total > 0) {
      toast(`另有 ${result.skipped_total} 个非图片/不安全条目被跳过`, "error");
    }
    await openPacksDialog();
  } catch (error) {
    toast("zip 解压失败：" + errorText(error), "error");
  }
}

async function openPacksDialog() {
  try {
    const data = await apiGet("gacha/packs");
    const packs = data.items || [];
    const list = $("#gacha-packs-list");
    list.innerHTML = packs.length
      ? packs
          .map(
            (pack) => `
            <div class="field-row">
              <strong>${escapeHtml(pack.name)}</strong>
              <span class="muted">${pack.images} 张图${
                pack.has_manifest ? ` · 清单：${pack.manifest_name || "未命名"}` : " · 无清单（每图一藏品，默认最低稀有度）"
              }</span>
              <button class="btn btn-primary btn-small" type="button" data-pack-import="${escapeHtml(
                pack.name
              )}">导入为卡池</button>
            </div>`
          )
          .join("")
      : '<p class="empty">没有待导入目录。上传上方 zip，或把图片目录放到插件数据目录的 packs/ 下即可。</p>';
    $$("[data-pack-import]").forEach((button) => {
      button.addEventListener("click", () =>
        importPack(button.dataset.packImport)
      );
    });
    openDialog("dialog-gacha-packs");
  } catch (error) {
    toast("读取待导入目录失败：" + errorText(error), "error");
  }
}

async function importPack(name) {
  try {
    const result = await apiPost("gacha/import", { pack: name });
    toast(
      result.message ||
        `已导入「${result.pool.name}」：${result.created} 个藏品（卡池默认关闭）`,
      "ok"
    );
    closeDialog("dialog-gacha-packs");
    await loadGachaTab();
  } catch (error) {
    toast("导入失败：" + errorText(error), "error");
  }
}

// ------------------------------------------------------------------
// 用户
// ------------------------------------------------------------------
async function renderUsersView(container) {
  container.innerHTML = `
    <div class="panel-head">
      <h2>按 QQ 管理</h2>
      <div class="toolbar">
        <input id="gacha-user-search" class="input input-inline" type="search"
          placeholder="QQ 号 / 用户键…" value="${escapeHtml(gacha.userQuery)}" />
        <button class="btn btn-primary btn-small" type="button" id="gacha-user-btn">查询</button>
      </div>
    </div>
    <div id="gacha-user-list"><p class="empty">输入 QQ 号查询，或留空查看全部。</p></div>
    <div id="gacha-user-detail"></div>`;
  const runSearch = async () => {
    gacha.userQuery = $("#gacha-user-search").value.trim();
    try {
      gacha.users = (await apiGet("gacha/users", { q: gacha.userQuery })).items || [];
      const list = $("#gacha-user-list");
      list.innerHTML = gacha.users.length
        ? `<div class="table-wrap"><table>
            <thead><tr><th>用户</th><th>藏品数</th><th>状态</th><th></th></tr></thead>
            <tbody>${gacha.users
              .map(
                (user) => `
                <tr>
                  <td><code>${escapeHtml(user.owner_key)}</code></td>
                  <td>${escapeHtml(user.cards)}</td>
                  <td>${
                    user.blocked
                      ? '<span class="badge badge-off">已禁抽</span>'
                      : '<span class="badge badge-ok">正常</span>'
                  }</td>
                  <td><button class="btn btn-ghost btn-small" type="button" data-user-open="${escapeHtml(
                    user.owner_key
                  )}">详情</button></td>
                </tr>`
              )
              .join("")}</tbody></table></div>`
        : '<p class="empty">没有匹配的用户记录。</p>';
      $$("[data-user-open]").forEach((button) => {
        button.addEventListener("click", () =>
          openUserDetail(button.dataset.userOpen)
        );
      });
    } catch (error) {
      toast("查询失败：" + errorText(error), "error");
    }
  };
  $("#gacha-user-btn").addEventListener("click", runSearch);
  $("#gacha-user-search").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      runSearch();
    }
  });
  await runSearch();
}

async function openUserDetail(ownerKey) {
  const box = $("#gacha-user-detail");
  box.innerHTML = '<p class="empty">加载中…</p>';
  try {
    gacha.userDetail = await apiGet("gacha/user", { key: ownerKey });
  } catch (error) {
    box.innerHTML =
      '<p class="empty">加载用户详情失败：' + escapeHtml(errorText(error)) + "</p>";
    return;
  }
  const user = gacha.userDetail;
  const stats = user.stats || {};
  const inv = user.inventory || {};
  const block = user.block;
  const poolsOptions = gacha.pools
    .map((pool) => `<option value="${pool.id}">${escapeHtml(pool.name)}</option>`)
    .join("");
  box.innerHTML = `
    <article class="plugin-card">
      <div class="plugin-info">
        <h3><code>${escapeHtml(user.owner_key)}</code>
          ${block ? '<span class="badge badge-off">已禁抽</span>' : ""}</h3>
        <p class="muted">藏品 ${escapeHtml(user.cards)} 件 · 抽卡 ${escapeHtml(
    user.draws
  )} 次 · 累计消耗 ${escapeHtml(stats.spent ?? 0)} · 送出 ${escapeHtml(
    stats.gifts_sent ?? 0
  )} / 收到 ${escapeHtml(stats.gifts_received ?? 0)}</p>
      </div>
      <div class="plugin-actions">
        <button class="btn btn-ghost btn-small" type="button" id="gacha-block-toggle">${
          block ? "解除禁抽" : "禁止抽卡"
        }</button>
        <button class="btn btn-danger btn-small" type="button" id="gacha-clear-btn">清空藏品</button>
      </div>
    </article>
    <div class="panel-head"><h2>发放藏品</h2></div>
    <div class="field-row">
      <select id="gacha-grant-pool" class="input input-inline">${poolsOptions}</select>
      <select id="gacha-grant-item" class="input input-inline"></select>
      <input id="gacha-grant-count" class="input input-inline" type="number" value="1" min="1" style="width:80px" />
      <button class="btn btn-primary btn-small" type="button" id="gacha-grant-btn">发放</button>
    </div>
    <div class="panel-head"><h2>背包（${inv.total ?? 0}）</h2></div>
    <div class="table-wrap"><table>
      <thead><tr><th>编号</th><th>藏品</th><th>稀有度</th><th>来源</th><th>时间</th><th></th></tr></thead>
      <tbody>${(inv.items || [])
        .map(
          (item) => `
          <tr>
            <td><code>#${item.id}</code></td>
            <td>${escapeHtml(item.name)}</td>
            <td>${escapeHtml(item.rarity_key)}</td>
            <td>${item.source === "draw" ? "抽卡" : "发放"}</td>
            <td>${escapeHtml(fmtTime(item.obtained_at))}</td>
            <td><button class="btn btn-danger btn-small" type="button" data-revoke="${item.id}">回收</button></td>
          </tr>`
        )
        .join("")}</tbody>
    </table></div>
    <div class="panel-head"><h2>最近抽卡</h2></div>
    ${(user.recent_draws || [])
      .map(
        (draw) => `
        <p class="muted">#${draw.id} · ${draw.count} 抽 · ${draw.cost} 分 ·
          ${draw.payment_status === "settled" ? "已结算" : draw.payment_status}
          · ${escapeHtml(fmtTime(draw.created_at))}</p>`
      )
      .join("") || '<p class="muted">暂无抽卡记录。</p>'}
    <div class="panel-head"><h2>转赠记录</h2></div>
    ${(user.gifts || [])
      .map(
        (gift) => `
        <p class="muted">${escapeHtml(gift.item_name)}：${escapeHtml(
          gift.from_key
        )} → ${escapeHtml(gift.to_key)} · ${escapeHtml(fmtTime(gift.created_at))}</p>`
      )
      .join("") || '<p class="muted">暂无转赠记录。</p>'}`;
  bindUserDetailEvents(ownerKey);
  await fillGrantItems($("#gacha-grant-pool").value);
}

async function fillGrantItems(poolId) {
  const select = $("#gacha-grant-item");
  if (!select) return;
  try {
    const data = await apiGet(`gacha/pools/${poolId}/items`, { page_size: 100 });
    select.innerHTML = (data.items || [])
      .map(
        (item) =>
          `<option value="${item.id}">${escapeHtml(item.name)}（${escapeHtml(item.key)}）</option>`
      )
      .join("");
  } catch (error) {
    select.innerHTML = "";
  }
}

function bindUserDetailEvents(ownerKey) {
  $("#gacha-grant-pool").addEventListener("change", (event) => {
    fillGrantItems(event.target.value);
  });
  $("#gacha-grant-btn").addEventListener("click", async () => {
    const itemId = $("#gacha-grant-item").value;
    if (!itemId) {
      toast("该卡池没有可发放的藏品", "error");
      return;
    }
    const count = Number.parseInt($("#gacha-grant-count").value, 10) || 1;
    try {
      await apiPost("gacha/user/grant", {
        user_key: ownerKey,
        item_id: Number.parseInt(itemId, 10),
        count,
      });
      toast("已发放", "ok");
      await openUserDetail(ownerKey);
    } catch (error) {
      toast("发放失败：" + errorText(error), "error");
    }
  });
  $$("[data-revoke]").forEach((button) => {
    button.addEventListener("click", async () => {
      const confirmed = await confirmDialog({
        title: "回收藏品",
        message: "确认回收该份藏品？该操作不可恢复。",
        confirmText: "确认回收",
      });
      if (!confirmed) return;
      try {
        await apiPost("gacha/user/revoke", {
          instance_id: Number.parseInt(button.dataset.revoke, 10),
        });
        toast("已回收", "ok");
        await openUserDetail(ownerKey);
      } catch (error) {
        toast("回收失败：" + errorText(error), "error");
      }
    });
  });
  $("#gacha-block-toggle").addEventListener("click", async () => {
    const blocked = Boolean(gacha.userDetail && gacha.userDetail.block);
    try {
      const result = await apiPost("gacha/user/block", {
        user_key: ownerKey,
        blocked: !blocked,
        reason: blocked ? "" : "面板禁抽",
      });
      toast(result.message || "已更新", "ok");
      await openUserDetail(ownerKey);
    } catch (error) {
      toast("操作失败：" + errorText(error), "error");
    }
  });
  $("#gacha-clear-btn").addEventListener("click", async () => {
    const confirmed = await confirmDialog({
      title: "清空全部藏品",
      message: `确认清空 ${ownerKey} 的全部藏品？该操作不可恢复，请谨慎操作。`,
      confirmText: "确认清空",
    });
    if (!confirmed) return;
    try {
      const result = await apiPost("gacha/user/clear", { user_key: ownerKey });
      toast(result.message || "已清空", "ok");
      await openUserDetail(ownerKey);
    } catch (error) {
      toast("清空失败：" + errorText(error), "error");
    }
  });
}

export function bindGachaEvents() {
  $("#dialog-gacha-pool-form").addEventListener("submit", submitPoolDialog);
  $("#dialog-gacha-item-form").addEventListener("submit", submitItemDialog);
}
