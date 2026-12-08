/* 流水账前端：概览 / 明细 / 对话 / 导入。纯原生 JS，无构建步骤。 */
(function () {
  "use strict";

  // ------------------------------------------------------------ 工具
  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  const yuan = (cents) =>
    (cents / 100).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  const signed = (cents) => "¥" + yuan(Math.abs(cents));

  const todayMonth = () => {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
  };

  const shiftMonth = (label, delta) => {
    const [y, m] = label.split("-").map(Number);
    const d = new Date(y, m - 1 + delta, 1);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
  };

  const esc = (s) =>
    String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function toast(msg) {
    const el = $("#toast");
    el.textContent = msg;
    el.classList.add("is-on");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.remove("is-on"), 2200);
  }

  async function api(path, options) {
    const res = await fetch(path, options);
    if (!res.ok) {
      let detail = res.statusText;
      try { detail = (await res.json()).detail || detail; } catch (_) {}
      throw new Error(detail);
    }
    return res.json();
  }

  // ------------------------------------------------------------ 状态
  const state = {
    month: todayMonth(),
    meta: { accounts: [], categories: [] },
    dashboard: null,
    assets: { total_cents: 0, accounts: [] },
    assetsHistory: null,
    charts: {},
    detail: { page: 1, pageSize: 50, filters: {} },
    currentView: "overview",
  };

  const DIR_LABEL = { expense: "支出", income: "收入", transfer: "转账" };

  const CLOSED = ["交易关闭", "已撤销", "已取消", "交易失败", "失败", "已关闭", "支付失败"];

  // ------------------------------------------------------------ 初始化
  async function boot() {
    bindEvents();
    try {
      state.meta = await api("/api/meta");
      // 默认落在「有数据的最近一个月」，否则新导入后打开会看到空页面
      if (state.meta.latest_month) state.month = state.meta.latest_month;
    } catch (e) {
      toast("读取账户失败：" + e.message);
    }
    // 支持 ?month=2026-11 直接定位，方便分享和回看
    const params = new URLSearchParams(location.search);
    const fromUrl = params.get("month");
    if (fromUrl && /^\d{4}-\d{2}$/.test(fromUrl)) state.month = fromUrl;

    setMonthInputs();
    fillSelects();
    await Promise.all([loadDashboard(), loadAssets()]);
    await loadDetail();

    const wantView = params.get("view");
    if (["overview", "detail", "chat", "case"].includes(wantView)) switchView(wantView);
  }

  function fillSelects() {
    const accounts = state.meta.accounts || [];
    const cats = state.meta.categories || [];

    const opts = accounts.map((a) => `<option value="${a.id}">${esc(a.name)}</option>`).join("");
    $("#import-account").innerHTML = opts;
    $("#tx-account").innerHTML = opts;

    $("#f-account").innerHTML = '<option value="">全部账户</option>' +
      accounts.map((a) => `<option value="${a.id}">${esc(a.name)}</option>`).join("");

    $("#f-category").innerHTML = '<option value="">全部类别</option>' +
      '<option value="uncategorized">未分类</option>' +
      cats.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");

    renderTxCategories();
  }

  function renderTxCategories() {
    const dir = $("#tx-direction").value;
    const cats = (state.meta.categories || []).filter(
      (c) => dir === "transfer" || c.direction_hint === dir || c.direction_hint === "any"
    );
    $("#tx-category").innerHTML = '<option value="">未分类</option>' +
      cats.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
    $("#tx-cat-field").style.display = dir === "transfer" ? "none" : "";
  }

  // ------------------------------------------------------------ 事件
  function bindEvents() {
    $$(".tab").forEach((tab) => {
      tab.addEventListener("click", () => switchView(tab.dataset.view));
    });

    // 总资产卡片：点一下展开/收起账户明细
    $("#kpi-grid").addEventListener("click", (e) => {
      if (!e.target.closest(".kpi-assets")) return;
      const panel = $("#assets-panel");
      panel.hidden = !panel.hidden;
      if (!panel.hidden) renderAssets();
    });

    $("#assets-list").addEventListener("click", (e) => {
      const el = e.target.closest("[data-balance-id]");
      if (el) startEditBalance(el);
    });

    $("#month-prev").addEventListener("click", () => {
      state.month = shiftMonth(state.month, -1);
      refreshAll();
    });
    $("#month-next").addEventListener("click", () => {
      state.month = shiftMonth(state.month, 1);
      refreshAll();
    });

    $("#btn-import").addEventListener("click", () => openDrawer("drawer-import"));
    $("#btn-add").addEventListener("click", () => openTxDrawer());
    $$("[data-close]").forEach((btn) => {
      btn.addEventListener("click", () => closeDrawer(btn.dataset.close));
    });
    $$(".drawer").forEach((d) => {
      d.addEventListener("click", (e) => { if (e.target === d) closeDrawer(d.id); });
    });

    // 导入
    $("#drop").addEventListener("click", () => $("#file-input").click());
    $("#file-input").addEventListener("change", (e) => {
      if (e.target.files[0]) uploadFile(e.target.files[0]);
    });
    ["dragenter", "dragover"].forEach((ev) =>
      $("#drop").addEventListener(ev, (e) => {
        e.preventDefault();
        $("#drop").classList.add("is-over");
      })
    );
    ["dragleave", "drop"].forEach((ev) =>
      $("#drop").addEventListener(ev, (e) => {
        e.preventDefault();
        $("#drop").classList.remove("is-over");
      })
    );
    $("#drop").addEventListener("drop", (e) => {
      const f = e.dataTransfer.files[0];
      if (f) uploadFile(f);
    });

    // 明细节流
    let timer = null;
    const redo = () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        state.detail.page = 1;
        loadDetail();
      }, 220);
    };
    ["#f-account", "#f-category", "#f-direction", "#f-from", "#f-to", "#f-merged"].forEach((sel) =>
      $(sel).addEventListener("change", redo)
    );
    $("#f-keyword").addEventListener("input", redo);
    $("#f-reset").addEventListener("click", () => {
      $("#f-account").value = "";
      $("#f-category").value = "";
      $("#f-direction").value = "";
      $("#f-from").value = "";
      $("#f-to").value = "";
      $("#f-keyword").value = "";
      $("#f-merged").checked = false;
      state.detail.page = 1;
      loadDetail();
    });

    // 记账
    $("#tx-direction").addEventListener("change", renderTxCategories);
    $("#tx-save").addEventListener("click", saveTx);

    // 对话
    $("#chat-form").addEventListener("submit", (e) => {
      e.preventDefault();
      sendChat($("#chat-input").value);
      $("#chat-input").value = "";
    });
    $("#chat-chips").addEventListener("click", (e) => {
      if (e.target.classList.contains("chip")) sendChat(e.target.textContent);
    });
  }

  function switchView(name) {
    state.currentView = name;
    $$(".tab").forEach((t) => t.classList.toggle("is-active", t.dataset.view === name));
    $$(".view").forEach((v) => v.classList.toggle("is-active", v.id === "view-" + name));
    if (name === "overview" && state.dashboard) {
      renderCharts(state.dashboard);
      renderAssetsChart();
    }
    if (name === "chat" && !$("#chat-scroll").dataset.inited) {
      $("#chat-scroll").dataset.inited = "1";
      botSay("我可以帮你记一笔，也能查账。\n比如「午饭 35 微信」，或者「上个月支付宝花了多少」。");
    }
    // 资金分析是独立模块，自己管自己的渲染，这里只通知一声
    document.dispatchEvent(new CustomEvent("viewchange", { detail: { view: name } }));
  }

  function openDrawer(id) { $("#" + id).classList.add("is-open"); }
  function closeDrawer(id) { $("#" + id).classList.remove("is-open"); }

  // ------------------------------------------------------------ 概览
  function setMonthInputs() {
    const [y, m] = state.month.split("-").map(Number);
    const first = `${state.month}-01`;
    const last = new Date(y, m, 0).getDate();
    const lastStr = `${state.month}-${String(last).padStart(2, "0")}`;
    $("#f-from").value = first;
    $("#f-to").value = lastStr;
    $("#month-label").textContent = state.month.replace("-", " 年 ") + " 月";
    $("#daily-hint").textContent = `${m} 月`;
  }

  async function refreshAll() {
    setMonthInputs();
    await loadDashboard();
    await loadDetail();
  }

  async function loadDashboard() {
    try {
      state.dashboard = await api("/api/dashboard?month=" + state.month);
    } catch (e) {
      toast("读取汇总失败：" + e.message);
      return;
    }
    renderSummary(state.dashboard);
    renderKpis(state.dashboard);
    renderAccountList(state.dashboard);
    if (state.currentView === "overview") renderCharts(state.dashboard);
  }

  async function loadAssets() {
    try {
      const [snap, hist] = await Promise.all([
        api("/api/assets"),
        api("/api/assets/history"),
      ]);
      state.assets = snap;
      state.assetsHistory = hist;
    } catch (e) {
      state.assets = { total_cents: 0, accounts: [] };
      state.assetsHistory = null;
    }
    // 资产可能比 dashboard 后到，到了要补画一次 KPI
    if (state.dashboard) renderKpis(state.dashboard);
    if (state.currentView === "overview") renderAssetsChart();
    if (!$("#assets-panel").hidden) renderAssets();
  }

  function renderAssetsChart() {
    if (typeof Chart === "undefined") return;
    const el = $("#chart-assets");
    if (!el) return;
    const box = el.parentElement;
    const old = box.querySelector(".empty");
    if (old) old.remove();
    destroyChart("assets");

    const h = state.assetsHistory;
    if (!h || !h.points || h.points.length < 2) {
      el.style.display = "none";
      const div = document.createElement("div");
      div.className = "empty";
      div.textContent = "还没有可画的余额，先导入账单或校准一次余额";
      box.appendChild(div);
      return;
    }
    el.style.display = "";
    const anchorDates = new Set((h.anchors || []).map((a) => a.date));
    const lastFlow = (state.assets.accounts || [])
      .map((a) => a.last_flow_date).filter(Boolean).sort().pop();
    $("#assets-hint").textContent = lastFlow
      ? `实线=流水推出来的，虚线=账单没覆盖到`
      : "按流水推算";

    // 账单最后一天之后的那段，余额只能靠校准值倒推，画虚线提示别当真
    let dashFrom = -1;
    if (lastFlow) {
      const i = h.points.findIndex((p) => p.date > lastFlow);
      if (i > 0) dashFrom = i - 1;
    }

    const note = $("#assets-note");
    if (note) {
      if (dashFrom >= 0 && dashFrom < h.points.length - 1) {
        const lastPt = h.points[h.points.length - 1];
        const diff = lastPt.total_cents - h.points[dashFrom].total_cents;
        if (Math.abs(diff) < 100) {
          // 尾部差额不到 1 元：说明这段没有没记账的变动，只是等新账单
          note.textContent = `${lastFlow} 是最后一笔流水，之后按 ${lastPt.date} 的校准值平推，等 12 月账单导进来再补明细。`;
        } else {
          const dir = diff >= 0 ? "净增加" : "净减少";
          note.textContent = `${lastFlow} 之后账单没导进来，这段只能靠 ${lastPt.date} 的余额倒推：`
            + `中间${dir} ¥${yuan(Math.abs(diff))}，没有明细。`;
        }
      } else {
        note.textContent = "";
      }
    }

    state.charts.assets = new Chart(el, {
      type: "line",
      data: {
        labels: h.points.map((p) => p.date.slice(5)),
        datasets: [{
          label: "总资产",
          data: h.points.map((p) => p.total_cents / 100),
          borderColor: "#2f6fed",
          backgroundColor: "rgba(47,111,237,.10)",
          borderWidth: 2, pointRadius: 0, pointHoverRadius: 4, tension: .25, fill: true,
          segment: {
            borderDash: (ctx) => (dashFrom >= 0 && ctx.p0DataIndex >= dashFrom ? [6, 4] : undefined),
          },
        }],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              label: (c) => `总资产 ¥${c.parsed.y.toLocaleString("zh-CN", { minimumFractionDigits: 2 })}`,
              afterLabel: (c) => anchorDates.has(h.points[c.dataIndex].date) ? "（这天是校准的余额）" : "",
            },
          },
        },
        scales: {
          x: { grid: { display: false }, ticks: { maxTicksLimit: 8 } },
          y: {
            grid: { color: "#eef1f4" },
            ticks: { callback: (v) => v >= 1000 ? (v / 1000) + "k" : v },
          },
        },
      },
    });
  }

  function renderSummary(d) {
    const c = d.current;
    const p = d.prev;
    const delta = c.expense_cents - p.expense_cents;
    const deltaTxt = p.expense_cents
      ? `较上月 ${delta >= 0 ? "多" : "少"} ${signed(delta)}`
      : "上月无数据";
    $("#summary").innerHTML = `
      <span>本月支出 <b class="neg">${signed(c.expense_cents)}</b></span>
      <span class="sub">${deltaTxt}</span>
      <span>共 <b>${c.count}</b> 笔</span>
    `;
  }

  function renderKpis(d) {
    const c = d.current;
    const assets = state.assets || { total_cents: 0, accounts: [] };
    const lastFlow = (assets.accounts || [])
      .map((a) => a.last_flow_date).filter(Boolean).sort().pop();
    const cards = [
      { cls: "is-income", label: "收入", value: c.income_cents,
        foot: c.refund_cents ? `含退款 ${signed(c.refund_cents)}` : "真实进账" },
      { cls: "is-expense", label: "支出", value: c.expense_cents, foot: "实际花出去的钱" },
      { cls: "", label: "结余", value: c.balance_cents, foot: "收入 − 支出" },
      { cls: "kpi-assets", label: "总资产", value: assets.total_cents,
        foot: `${(assets.accounts || []).length} 个账户 · ${lastFlow ? "账至 " + lastFlow.slice(5) : "未导入账单"}`,
        click: true },
    ];
    $("#kpi-grid").innerHTML = cards.map((k) => `
      <div class="kpi ${k.cls}${k.click ? " is-clickable" : ""}">
        <div class="label">${k.label}${k.click ? '<span class="chev"></span>' : ""}</div>
        <div class="value">${k.label === "结余" && k.value < 0 ? "−" : ""}${signed(k.value)}</div>
        <div class="foot">${k.foot}</div>
      </div>`).join("");
  }

  function renderAssets() {
    const data = state.assets || { total_cents: 0, accounts: [] };
    if (!data.accounts.length) {
      $("#assets-list").innerHTML = '<div class="empty">还没有账户</div>';
      return;
    }
    const total = data.total_cents || 1;
    const rows = data.accounts.map((a) => {
      const pct = total ? (a.balance_cents / total) * 100 : 0;
      const at = a.anchor_date ? `锚点 ${a.anchor_date.slice(5, 10)}` : "未设锚点";
      const tip = a.last_flow_date
        ? `余额 = ${a.anchor_date.slice(0, 10)} 校准的 ${signed(a.anchor_cents || 0)} + 之后流水；账单记到 ${a.last_flow_date}`
        : "点一下填这个账户现在的真实余额";
      return `<div class="cat-row">
        <span>${esc(a.name)} <span class="pct">${at}</span></span>
        <span class="amt balance-edit" data-balance-id="${a.id}" data-cents="${a.balance_cents}" title="${tip}">${signed(a.balance_cents)}</span>
        <span class="pct">${pct.toFixed(1)}%</span>
        <span class="bar"><i style="width:${pct}%"></i></span>
      </div>`;
    }).join("");
    $("#assets-list").innerHTML = rows + `<div class="cat-row is-total">
        <span>合计</span>
        <span class="amt">${signed(data.total_cents)}</span>
        <span class="pct">100%</span>
        <span class="bar"></span>
      </div>`;
  }

  function startEditBalance(el) {
    const id = el.dataset.balanceId;
    const raw = (Number(el.dataset.cents) / 100).toFixed(2);
    const input = document.createElement("input");
    input.type = "text";
    input.className = "balance-input";
    input.value = raw;
    el.replaceWith(input);
    input.focus();
    input.select();

    let done = false;
    const finish = async () => {
      if (done) return;
      done = true;
      const val = input.value.trim();
      if (!val || val === raw) { renderAssets(); return; }
      try {
        await api(`/api/accounts/${id}/balance`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ amount: val }),
        });
        await loadAssets();
        renderAssets();
        renderKpis(state.dashboard);
        toast("余额已更新");
      } catch (e) {
        toast("保存失败：" + e.message);
        renderAssets();
      }
    };
    input.addEventListener("blur", finish);
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); input.blur(); }
      if (e.key === "Escape") { e.preventDefault(); input.value = raw; input.blur(); }
    });
  }

  function renderAccountList(d) {
    const rows = d.by_account || [];
    const total = rows.reduce((s, r) => s + r.amount_cents, 0);
    if (!rows.length) {
      $("#account-list").innerHTML = '<div class="empty">本月还没有支出</div>';
      return;
    }
    $("#account-list").innerHTML = rows.map((r) => {
      const pct = total ? (r.amount_cents / total) * 100 : 0;
      return `<div class="cat-row">
        <span>${esc(r.name)} <span class="pct">${r.count} 笔</span></span>
        <span class="amt">${signed(r.amount_cents)}</span>
        <span class="pct">${pct.toFixed(1)}%</span>
        <span class="bar"><i style="width:${pct}%"></i></span>
      </div>`;
    }).join("");
  }

  // ------------------------------------------------------------ 图表
  const PALETTE = [
    "#2f6fed", "#d2453f", "#1f8a5b", "#b0700e", "#7b5cf0", "#0f9b9b",
    "#c2569b", "#5c7a1f", "#a15c2a", "#4a6fa5", "#8a8f98", "#d4763f",
  ];

  function destroyChart(key) {
    if (state.charts[key]) { state.charts[key].destroy(); delete state.charts[key]; }
  }

  function renderCharts(d) {
    if (typeof Chart === "undefined") return;
    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
    Chart.defaults.font.size = 12;
    Chart.defaults.color = "#6a7481";

    renderMonthly(d.monthly || []);
    renderDaily(d.daily || []);
    renderPie("chart-category", "cat", d.by_category || [], "本月没有支出");
    renderPie("chart-income", "inc", d.by_category_income || [], "本月没有收入");
  }

  function renderMonthly(rows) {
    destroyChart("monthly");
    const ctx = $("#chart-monthly");
    state.charts.monthly = new Chart(ctx, {
      type: "bar",
      data: {
        labels: rows.map((r) => r.month.slice(5) + "月"),
        datasets: [
          { label: "收入", data: rows.map((r) => r.income_cents / 100), backgroundColor: "#1f8a5b", borderRadius: 3, maxBarThickness: 18 },
          { label: "支出", data: rows.map((r) => r.expense_cents / 100), backgroundColor: "#d2453f", borderRadius: 3, maxBarThickness: 18 },
          {
            label: "结余", type: "line", data: rows.map((r) => r.balance_cents / 100),
            borderColor: "#2f6fed", backgroundColor: "#2f6fed", borderWidth: 2,
            pointRadius: 2.5, pointHoverRadius: 4, tension: .3, fill: false,
          },
        ],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { position: "bottom", labels: { boxWidth: 10, boxHeight: 10, usePointStyle: true } },
          tooltip: { callbacks: { label: (c) => `${c.dataset.label} ¥${c.parsed.y.toLocaleString("zh-CN", { minimumFractionDigits: 2 })}` } },
        },
        scales: {
          x: { grid: { display: false } },
          y: { beginAtZero: true, grid: { color: "#eef1f4" }, ticks: { callback: (v) => v >= 1000 ? v / 1000 + "k" : v } },
        },
      },
    });
  }

  function renderDaily(rows) {
    destroyChart("daily");
    const el = $("#chart-daily");
    const box = el.parentElement;
    const old = box.querySelector(".empty");
    if (old) old.remove();

    if (!rows.some((r) => r.expense_cents > 0)) {
      el.style.display = "none";
      const div = document.createElement("div");
      div.className = "empty";
      div.textContent = "本月没有支出";
      box.appendChild(div);
      return;
    }
    el.style.display = "";

    state.charts.daily = new Chart(el, {
      type: "line",
      data: {
        labels: rows.map((r) => r.date.slice(5)),
        datasets: [{
          label: "支出",
          data: rows.map((r) => r.expense_cents / 100),
          borderColor: "#d2453f",
          backgroundColor: "rgba(210,69,63,.12)",
          borderWidth: 2, pointRadius: 2, pointHoverRadius: 4, tension: .3, fill: true,
        }],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: { label: (c) => `支出 ¥${c.parsed.y.toLocaleString("zh-CN", { minimumFractionDigits: 2 })}` } },
        },
        scales: {
          x: { grid: { display: false }, ticks: { maxTicksLimit: 8 } },
          y: { beginAtZero: true, grid: { color: "#eef1f4" }, ticks: { precision: 0 } },
        },
      },
    });
  }

  function renderPie(canvasId, key, rows, emptyText) {
    destroyChart(key);
    const el = document.getElementById(canvasId);
    const box = el.parentElement;
    const old = box.querySelector(".empty");
    if (old) old.remove();

    if (!rows.length) {
      el.style.display = "none";
      const div = document.createElement("div");
      div.className = "empty";
      div.textContent = emptyText;
      box.appendChild(div);
      return;
    }
    el.style.display = "";

    state.charts[key] = new Chart(el, {
      type: "doughnut",
      data: {
        labels: rows.map((r) => r.name),
        datasets: [{
          data: rows.map((r) => r.amount_cents / 100),
          backgroundColor: rows.map((_, i) => PALETTE[i % PALETTE.length]),
          borderWidth: 2,
          borderColor: "#fff",
        }],
      },
      options: {
        responsive: true, maintainAspectRatio: false, cutout: "58%",
        plugins: {
          legend: { position: "right", labels: { boxWidth: 9, boxHeight: 9, usePointStyle: true, padding: 8 } },
          tooltip: {
            callbacks: {
              label: (c) => {
                const total = c.dataset.data.reduce((a, b) => a + b, 0);
                const pct = total ? (c.parsed / total) * 100 : 0;
                return `${c.label} ¥${c.parsed.toLocaleString("zh-CN", { minimumFractionDigits: 2 })}（${pct.toFixed(1)}%）`;
              },
            },
          },
        },
      },
    });
  }

  // ------------------------------------------------------------ 明细
  function collectFilters() {
    return {
      account_id: $("#f-account").value,
      category_id: $("#f-category").value,
      direction: $("#f-direction").value,
      date_from: $("#f-from").value,
      date_to: $("#f-to").value,
      keyword: $("#f-keyword").value.trim(),
      include_merged: $("#f-merged").checked ? 1 : 0,
    };
  }

  async function loadDetail() {
    const f = collectFilters();
    const params = new URLSearchParams();
    Object.entries(f).forEach(([k, v]) => { if (v) params.set(k, v); });
    params.set("page", state.detail.page);
    params.set("page_size", state.detail.pageSize);

    let data;
    try {
      data = await api("/api/transactions?" + params.toString());
    } catch (e) {
      toast("读取明细失败：" + e.message);
      return;
    }
    renderDetail(data);
  }

  function renderDetail(data) {
    const items = data.items || [];
    const body = $("#tx-body");

    $("#detail-sum").innerHTML = `
      <span>筛选结果 <b>${data.total}</b> 笔</span>
      <span>支出 <b class="neg">${signed(data.expense_cents)}</b></span>
      <span>收入 <b class="pos">${signed(data.income_cents)}</b></span>
      ${data.refund_cents ? `<span class="sub">其中退款 ${signed(data.refund_cents)}</span>` : ""}
    `;

    if (!items.length) {
      body.innerHTML = '<tr><td colspan="9" class="empty">没有符合条件的记录</td></tr>';
      $("#pager").innerHTML = "";
      return;
    }

    body.innerHTML = items.map((t) => {
      const isClosed = CLOSED.includes(t.status);
      const cls = [
        t.merged_into_id ? "row-merged" : "",
        isClosed ? "row-closed" : "",
      ].filter(Boolean).join(" ");

      let amtCls = "amount-transfer", amtTxt = signed(t.amount_cents);
      if (t.is_refund) { amtCls = "amount-transfer"; amtTxt = "−" + signed(t.amount_cents); }
      else if (t.direction === "expense") { amtCls = "amount-expense"; amtTxt = "−" + signed(t.amount_cents); }
      else if (t.direction === "income") { amtCls = "amount-income"; amtTxt = "+" + signed(t.amount_cents); }

      let tag = "";
      if (t.merged_into_id) tag = '<span class="tag tag-merged">已合并</span>';
      else if (t.is_refund) tag = '<span class="tag tag-refund">退款</span>';
      else if (isClosed) tag = '<span class="tag tag-closed">已关闭</span>';

      const name = [t.payee, t.item].filter(Boolean).join(" · ") || "—";

      return `<tr class="${cls}">
        <td>${esc((t.occurred_at || "").slice(0, 16))}</td>
        <td>${tag || DIR_LABEL[t.direction] || t.direction}</td>
        <td>${esc(t.category_name || "—")}</td>
        <td class="name" title="${esc(name)}">${esc(name)}</td>
        <td class="num ${amtCls}">${amtTxt}</td>
        <td>${esc(t.account_name || "")}</td>
        <td><span class="tag">${esc(t.source)}</span></td>
        <td class="note">${esc(t.note || "")}</td>
        <td><button class="btn btn-sm btn-danger" data-del="${t.id}">删</button></td>
      </tr>`;
    }).join("");

    body.querySelectorAll("[data-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm("删除这笔记录？")) return;
        try {
          await api("/api/transactions/" + btn.dataset.del, { method: "DELETE" });
          toast("已删除");
          await loadDetail();
          await loadDashboard();
        } catch (e) { toast("删除失败：" + e.message); }
      });
    });

    renderPager(data);
  }

  function renderPager(data) {
    const pages = Math.max(1, Math.ceil(data.total / data.page_size));
    const cur = data.page;
    $("#pager").innerHTML = `
      <button class="btn btn-sm" ${cur <= 1 ? "disabled" : ""} data-page="${cur - 1}">上一页</button>
      <span>${cur} / ${pages}</span>
      <button class="btn btn-sm" ${cur >= pages ? "disabled" : ""} data-page="${cur + 1}">下一页</button>
    `;
    $$("#pager [data-page]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.detail.page = Number(btn.dataset.page);
        loadDetail();
        window.scrollTo({ top: 0, behavior: "smooth" });
      });
    });
  }

  // ------------------------------------------------------------ 导入
  let importToken = null;

  async function uploadFile(file) {
    const form = new FormData();
    form.append("file", file);
    form.append("account_id", $("#import-account").value || "0");
    $("#import-result").innerHTML = '<div class="line">正在解析…</div>';

    let data;
    try {
      data = await api("/api/import/preview", { method: "POST", body: form });
    } catch (e) {
      $("#import-result").innerHTML = `<div class="line bad">解析失败：${esc(e.message)}</div>`;
      return;
    }

    importToken = data.token;
    const rec = data.reconcile || {};
    const checks = rec.checks || [];
    const allOk = checks.length > 0 && checks.every((c) => c.ok);

    const fmt = (cents) => "¥" + yuan(cents || 0);
    const rows = checks.map((c) => {
      const mark = c.ok ? '<span class="ok">一致</span>' : `<span class="bad">差 ${fmt(Math.abs(c.diff))}</span>`;
      return `<div class="line"><span>${esc(c.label)}</span><span>声明 ${fmt(c.declared)} / 解析 ${fmt(c.parsed)} ${mark}</span></div>`;
    }).join("");

    $("#import-result").innerHTML = `
      <div class="line"><strong>${esc(data.filename)}</strong><span class="tag">${esc(data.source)}</span></div>
      <div class="line"><span>识别到</span><span><b>${data.count}</b> 条记录（表头第 ${data.header_row_no} 行）</span></div>
      <div class="line"><span>毛支出</span><span>${fmt(rec.parsed_expense_cents)}</span></div>
      <div class="line"><span>收入</span><span>${fmt(rec.parsed_income_cents)}</span></div>
      ${rec.parsed_refund_count ? `<div class="line"><span>退款</span><span>${rec.parsed_refund_count} 笔 ${fmt(rec.parsed_refund_cents)}</span></div>` : ""}
      ${rows}
      ${allOk ? '<div class="line ok">与文件自报的汇总完全一致</div>' : ""}
      ${rec.note ? `<div class="line warn">${esc(rec.note)}</div>` : ""}
      ${data.errors && data.errors.length ? `<div class="line bad">${data.errors.length} 行有问题，已跳过</div>` : ""}
      <button class="btn btn-primary" id="btn-commit" style="width:100%;margin-top:12px">
        确认导入 ${data.count} 条
      </button>
    `;

    $("#btn-commit").addEventListener("click", commitImport);
  }

  async function commitImport() {
    if (!importToken) return;
    const btn = $("#btn-commit");
    btn.disabled = true;
    btn.textContent = "正在写入…";
    try {
      const res = await api("/api/import/commit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: importToken }),
      });
      const tags = [`新增 ${res.inserted_rows} 条`, `重复 ${res.duplicate_rows} 条`];
      if (res.merged_rows) tags.push(`跨源合并 ${res.merged_rows}`);
      if (res.group_rows) tags.push(`合并支付 ${res.group_rows}`);
      toast(`导入完成：${tags.join("，")}`);
      closeDrawer("drawer-import");
      $("#import-result").innerHTML = "";
      $("#file-input").value = "";
      importToken = null;
      await refreshAll();
    } catch (e) {
      btn.disabled = false;
      btn.textContent = "重试";
      toast("导入失败：" + e.message);
    }
  }

  // ------------------------------------------------------------ 记账
  function openTxDrawer() {
    $("#tx-title").textContent = "记一笔";
    $("#tx-direction").value = "expense";
    $("#tx-amount").value = "";
    $("#tx-payee").value = "";
    $("#tx-note").value = "";
    const now = new Date();
    now.setMinutes(now.getMinutes() - now.getTimezoneOffset());
    $("#tx-time").value = now.toISOString().slice(0, 16);
    renderTxCategories();
    openDrawer("drawer-tx");
  }

  async function saveTx() {
    const amount = parseFloat($("#tx-amount").value);
    if (!amount || amount <= 0) { toast("请填写金额"); return; }

    const payload = {
      occurred_at: $("#tx-time").value,
      direction: $("#tx-direction").value,
      amount: amount,
      account_id: Number($("#tx-account").value),
      category_id: $("#tx-category").value ? Number($("#tx-category").value) : null,
      payee: $("#tx-payee").value,
      note: $("#tx-note").value,
    };

    try {
      await api("/api/transactions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      toast("已保存");
      closeDrawer("drawer-tx");
      await refreshAll();
    } catch (e) {
      toast("保存失败：" + e.message);
    }
  }

  // ------------------------------------------------------------ 对话
  function bubble(text, who) {
    const div = document.createElement("div");
    div.className = "msg " + who;
    div.textContent = text;
    $("#chat-scroll").appendChild(div);
    scrollChat();
  }
  const botSay = (t) => bubble(t, "bot");
  const meSay = (t) => bubble(t, "me");

  function scrollChat() {
    const box = $("#chat-scroll");
    box.scrollTop = box.scrollHeight;
  }

  async function sendChat(text) {
    text = (text || "").trim();
    if (!text) return;
    meSay(text);

    let res;
    try {
      res = await api("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text }),
      });
    } catch (e) {
      botSay("出错了：" + e.message);
      return;
    }

    if (res.intent === "query" && typeof res.total_cents === "number") {
      renderQueryCard(res);
    } else {
      botSay(res.reply || "…");
    }

    if (res.intent === "record") {
      setTimeout(() => loadDashboard(), 300);
    }
  }

  function renderQueryCard(res) {
    const q = res.query || {};
    const scope = [q.label, q.account_name, q.category_name].filter(Boolean).join(" · ");
    const div = document.createElement("div");
    div.className = "msg-card";

    const rows = (res.breakdown || []).slice(0, 5).map(
      (r) => `<div class="row"><span>${esc(r.name)}</span><span>¥${yuan(r.amount_cents)}</span></div>`
    ).join("");

    div.innerHTML = `
      <div class="meta">${esc(scope || "全部时间")} · ${q.direction === "income" ? "收入" : "支出"}</div>
      <div class="big">¥${yuan(res.total_cents)}</div>
      <div class="meta">${res.count} 笔</div>
      ${rows ? `<div class="rows">${rows}</div>` : ""}
      <div style="margin-top:10px"><button class="btn btn-sm" id="jump">查看明细</button></div>
    `;
    $("#chat-scroll").appendChild(div);
    scrollChat();

    const btn = div.querySelector("#jump");
    if (btn) {
      btn.addEventListener("click", () => {
        const j = res.jump || {};
        switchView("detail");
        $("#f-account").value = j.account_id || "";
        $("#f-category").value = j.category_id || "";
        $("#f-direction").value = j.direction || "";
        $("#f-from").value = j.date_from || "";
        $("#f-to").value = j.date_to || "";
        $("#f-keyword").value = "";
        state.detail.page = 1;
        loadDetail();
      });
    }
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
