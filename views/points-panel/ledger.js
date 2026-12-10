/* 积分中心前端：积分流水（按 QQ / 类型筛选，分页浏览）。 */
import {
  $,
  apiGet,
  errorText,
  escapeHtml,
  fmtTime,
  renderPager,
  state,
  toast,
} from "./core.js";

export async function loadLedger() {
  const body = $("#ledger-table-body");
  try {
    const data = await apiGet("ledger", {
      q: state.ledger.query,
      kind: state.ledger.kind,
      page: state.ledger.page,
      page_size: 10,
    });
    renderLedgerKindFilter(data.kinds || []);
    if (!data.items || !data.items.length) {
      const keyword = state.ledger.query.trim();
      body.innerHTML = `<tr><td colspan="8" class="empty">
        没有匹配「${escapeHtml(keyword || "全部")}」的流水记录。
      </td></tr>`;
      renderPager("#ledger-pager", 1, 1, () => {});
      return;
    }
    body.innerHTML = data.items.map(renderLedgerRow).join("");
    renderPager("#ledger-pager", data.page, data.total_pages, (page) => {
      state.ledger.page = page;
      loadLedger().catch((error) => toast("加载失败：" + errorText(error), "error"));
    });
  } catch (error) {
    body.innerHTML =
      '<tr><td colspan="8" class="empty">加载积分流水失败。</td></tr>';
    toast("加载积分流水失败：" + errorText(error), "error");
  }
}

function renderLedgerKindFilter(kinds) {
  const select = $("#ledger-kind");
  const current = state.ledger.kind;
  select.innerHTML =
    '<option value="">全部类型</option>' +
    kinds
      .map(
        (kind) =>
          `<option value="${escapeHtml(kind.value)}"${
            kind.value === current ? " selected" : ""
          }>${escapeHtml(kind.label)}</option>`
      )
      .join("");
}

function formatDelta(value) {
  const number = Number(value || 0);
  if (!number) return "";
  return number > 0 ? "+" + number : String(number);
}

function renderLedgerRow(item) {
  const delta = formatDelta(item.delta);
  const reserved = formatDelta(item.reserved_delta);
  const deltaCell = delta
    ? `<span class="badge ${
        item.delta > 0 ? "badge-ok" : "badge-off"
      }">${escapeHtml(delta)}</span>`
    : '<span class="muted">—</span>';
  const reservedCell = reserved
    ? `<span class="badge">${escapeHtml(reserved)}</span>`
    : '<span class="muted">—</span>';
  return `
    <tr>
      <td>${escapeHtml(fmtTime(item.created_at))}</td>
      <td><code>${escapeHtml(item.user_key)}</code></td>
      <td><span class="badge">${escapeHtml(item.kind_label || item.kind)}</span></td>
      <td>${deltaCell}</td>
      <td>${reservedCell}</td>
      <td>${escapeHtml(item.points_after)} / ${escapeHtml(item.available_after)}</td>
      <td>${escapeHtml(item.reason_label || "—")}</td>
      <td>${escapeHtml(item.actor || "—")}</td>
    </tr>`;
}

export function bindLedgerEvents() {
  const runSearch = () => {
    state.ledger.query = $("#ledger-search").value.trim();
    state.ledger.page = 1;
    loadLedger().catch((error) => toast("加载失败：" + errorText(error), "error"));
  };
  $("#ledger-search").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      runSearch();
    }
  });
  $("#ledger-kind").addEventListener("change", () => {
    state.ledger.kind = $("#ledger-kind").value;
    state.ledger.page = 1;
    loadLedger().catch((error) => toast("加载失败：" + errorText(error), "error"));
  });
  $("#ledger-reset-btn").addEventListener("click", () => {
    $("#ledger-search").value = "";
    state.ledger.query = "";
    state.ledger.kind = "";
    state.ledger.page = 1;
    loadLedger().catch((error) => toast("加载失败：" + errorText(error), "error"));
  });
}
