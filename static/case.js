/* 资金分析：案件 / 涉案账户 / 流水导入 / 明细。
   独立模块，只用 /api/cases 下的接口，不碰账本的 state 和渲染逻辑。 */
(function () {
  "use strict";

  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  const esc = (s) =>
    String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const yuan = (cents) =>
    (Number(cents || 0) / 100).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  const money = (cents) => "¥" + yuan(cents);

  const moneyShort = (cents) => {
    const v = Number(cents || 0) / 100;
    if (v >= 100000000) return "¥" + (v / 100000000).toFixed(2) + "亿";
    if (v >= 10000) return "¥" + (v / 10000).toFixed(2) + "万";
    return "¥" + v.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  };

  const shortTime = (text) => {
    const s = String(text || "");
    return s.length >= 16 ? s.slice(5, 16) : s;
  };

  function toast(msg) {
    const el = $("#toast");
    if (!el) return;
    el.textContent = msg;
    el.classList.add("is-on");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.remove("is-on"), 2400);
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

  const ROLE_LABEL = { suspect: "嫌疑人", associate: "关联人", victim: "受害人", witness: "证人", unknown: "未标注" };
  const KIND_LABEL = { bank: "银行卡", wechat: "微信", alipay: "支付宝", other: "其他" };
  const DIR_LABEL = { income: "收入", expense: "支出", other: "其他" };

  const state = {
    caseId: null,
    tab: "overview",
    detail: null,
    summary: null,
    subjects: [],
    accounts: [],
    flows: { items: [], total: 0, page: 1, pageSize: 50, sum: {} },
    filters: { account_id: "", direction: "", keyword: "", date_from: "", date_to: "" },
    imports: [],
    preview: null,
    insights: null,
    windowMin: 60,
    loaded: false,
  };

  // ---------------------------------------------------------------- 工具
  const roleBadge = (role) =>
    `<span class="role-badge role-${esc(role || "unknown")}">${esc(ROLE_LABEL[role] || "未标注")}</span>`;

  const accountLabel = (a) => {
    const tail = (a.account_no || "").slice(-4);
    const name = a.holder || a.bank || "";
    return tail ? `${esc(name)} · ${esc(tail)}` : esc(name || "未命名");
  };

  function drawer(title, html) {
    $("#case-drawer-title").textContent = title;
    $("#case-drawer-body").innerHTML = html;
    $("#drawer-case").classList.add("is-open");
  }

  function closeDrawer() {
    $("#drawer-case").classList.remove("is-open");
  }

  function field(label, inner) {
    return `<div class="field"><label>${esc(label)}</label>${inner}</div>`;
  }

  // ---------------------------------------------------------------- 列表
  async function renderList() {
    state.caseId = null;
    state.detail = null;
    syncUrl();
    const app = $("#case-app");
    app.innerHTML = `
      <div class="case-toolbar">
        <div>
          <h2>资金分析</h2>
          <p class="hint">按案件导入流水，看资金往来、对手方与可疑账户</p>
        </div>
        <button class="btn btn-primary" data-act="new-case">新建案件</button>
      </div>
      <div id="case-grid" class="case-grid"><div class="case-empty">读取中…</div></div>`;

    let cases = [];
    try {
      cases = (await api("/api/cases")).items;
    } catch (e) {
      $("#case-grid").innerHTML = `<div class="case-empty"><strong>读取失败</strong>${esc(e.message)}</div>`;
      return;
    }

    if (!cases.length) {
      $("#case-grid").innerHTML = `
        <div class="case-empty">
          <strong>还没有案件</strong>
          一个案件对应一批涉案账户和它们的流水。新建案件后，先加卡，再导入流水。
          <div style="margin-top:14px"><button class="btn btn-primary" data-act="new-case">新建第一个案件</button></div>
        </div>`;
      $("#case-grid").style.gridTemplateColumns = "1fr";
      return;
    }

    $("#case-grid").innerHTML = cases.map((c) => `
      <div class="case-card" data-act="open-case" data-id="${c.id}">
        <h3>${esc(c.name)}</h3>
        <div class="meta">${esc([c.case_no, c.agency].filter(Boolean).join(" · ") || "未填编号")}</div>
        <div class="nums">
          <div><b>${c.flow_count}</b><span>流水</span></div>
          <div><b>${c.account_count}</b><span>账户</span></div>
          <div><b>${moneyShort(c.income_cents + c.expense_cents)}</b><span>进出合计</span></div>
        </div>
        <div class="case-sub" style="margin-top:10px">
          ${c.date_from ? esc(c.date_from + " ~ " + c.date_to) : "还没有流水"}
        </div>
      </div>`).join("");
  }

  // ---------------------------------------------------------------- 案件工作区
  async function openCase(id) {
    state.caseId = id;
    state.tab = "overview";
    state.filters = { account_id: "", direction: "", keyword: "", date_from: "", date_to: "" };
    await loadCase();
    renderWork();
    syncUrl();
  }

  async function loadCase() {
    const id = state.caseId;
    const [detail, summary, subjects, accounts] = await Promise.all([
      api(`/api/cases/${id}`),
      api(`/api/cases/${id}/summary`),
      api(`/api/cases/${id}/subjects`),
      api(`/api/cases/${id}/accounts`),
    ]);
    state.detail = detail;
    state.summary = summary;
    state.subjects = subjects.items;
    state.accounts = accounts.items;
  }

  function renderWork() {
    const c = state.detail;
    if (!c) return;
    $("#case-app").innerHTML = `
      <div class="case-head">
        <button class="btn btn-sm" data-act="back">← 案件列表</button>
        <div class="case-title">
          <h2>${esc(c.name)}</h2>
          <div class="meta">${esc([c.case_no, c.agency].filter(Boolean).join(" · ") || "未填编号")}</div>
        </div>
        <div class="case-actions">
          <button class="btn btn-sm" data-act="edit-case">案件信息</button>
          <button class="btn btn-sm" data-act="new-subject">加人员</button>
          <button class="btn btn-sm" data-act="new-account">加账户</button>
          <button class="btn btn-primary btn-sm" data-act="import">导入流水</button>
        </div>
      </div>
      <nav class="case-tabs">
        ${[["overview", "总览"], ["insights", "线索"], ["flows", "流水"], ["accounts", "人员与账户"], ["imports", "导入记录"]]
          .map(([key, label]) =>
            `<button data-act="tab" data-tab="${key}" class="${state.tab === key ? "is-active" : ""}">${label}</button>`)
          .join("")}
      </nav>
      <div id="case-panel"></div>`;
    renderPanel();
  }

  function renderPanel() {
    if (state.tab === "overview") renderOverview();
    else if (state.tab === "insights") renderInsights();
    else if (state.tab === "flows") renderFlows();
    else if (state.tab === "accounts") renderAccounts();
    else renderImports();
  }

  // ---------------------------------------------------------------- 总览
  function renderOverview() {
    const s = state.summary || {};
    const hasData = (s.flow_count || 0) > 0;
    const guide = state.accounts.length
      ? ""
      : `<div class="case-note" style="margin-bottom:14px">
           <b>还没加账户。</b>这个模块按「案件 → 人员 → 账户 → 流水」组织数据。
           先点右上角<b>加账户</b>登记要分析的卡，再导入它的流水。
         </div>`;

    $("#case-panel").innerHTML = `
      ${guide}
      <div class="case-kpi">
        <div class="kpi"><label>流水笔数</label><b>${s.flow_count || 0}</b><small>${hasData ? esc(s.date_from + " ~ " + s.date_to) : "待导入"}</small></div>
        <div class="kpi"><label>支出合计</label><b class="out">${moneyShort(s.expense_cents)}</b><small>不含退款</small></div>
        <div class="kpi"><label>收入合计</label><b class="in">${moneyShort(s.income_cents)}</b><small>不含退款</small></div>
        <div class="kpi"><label>涉案账户</label><b>${s.account_count || 0}</b><small>${s.subject_count || 0} 名人员</small></div>
        <div class="kpi"><label>对手方</label><b>${s.counterparty_count || 0}</b><small>去重后</small></div>
        <div class="kpi"><label>退款回流</label><b>${moneyShort(s.refund_cents)}</b><small>单独计，不抵支出</small></div>
      </div>
      <div class="case-note">
        <b>本模块的统计口径和账本不同，这是故意的。</b><br>
        收支按资金实际流动方向算，不看商户分类；退款单独列，不从支出里扣——<br>
        账本关心「这个月花了多少」，案件关心「钱真的流到哪儿去了」。<br>
        带星号的脱敏对方账号只能做弱匹配，想要可靠的关系分析，得向银行调未脱敏流水。
      </div>
      ${hasData ? `<div class="case-note" style="margin-top:12px;display:flex;align-items:center;gap:12px;flex-wrap:wrap">
        <span style="flex:1"><b>流水已经够了，可以出线索了。</b>可疑账户排名、共同对手方、同步归集都在「线索」页。</span>
        <button class="btn btn-primary btn-sm" data-act="tab" data-tab="insights">看待分析的线索</button>
      </div>` : ""}`;
  }

  // ---------------------------------------------------------------- 流水
  async function renderFlows() {
    const accounts = state.accounts;
    $("#case-panel").innerHTML = `
      <div class="card filters">
        <div class="filter-row">
          <select id="cf-account">
            <option value="">全部账户</option>
            ${accounts.map((a) => `<option value="${a.id}">${accountLabel(a)}</option>`).join("")}
          </select>
          <select id="cf-direction">
            <option value="">全部方向</option>
            <option value="expense">支出</option>
            <option value="income">收入</option>
            <option value="other">其他</option>
          </select>
          <input type="date" id="cf-from">
          <span style="color:var(--faint)">—</span>
          <input type="date" id="cf-to">
        </div>
        <div class="filter-row">
          <input type="search" id="cf-keyword" placeholder="搜索对方户名、账号或摘要…">
          <button class="btn btn-sm" data-act="cf-reset">重置</button>
        </div>
      </div>
      <div class="card">
        <div class="sum-line" id="cf-sum"></div>
        <div class="table-wrap">
          <table>
            <thead><tr>
              <th>时间</th><th>账户</th><th>方向</th><th class="num">金额</th>
              <th>对方</th><th>摘要</th><th>状态</th>
            </tr></thead>
            <tbody id="cf-body"><tr><td colspan="7" style="color:var(--muted)">读取中…</td></tr></tbody>
          </table>
        </div>
        <div class="pager" id="cf-pager"></div>
      </div>`;

    $("#cf-account").value = state.filters.account_id || "";
    $("#cf-direction").value = state.filters.direction || "";
    $("#cf-from").value = state.filters.date_from || "";
    $("#cf-to").value = state.filters.date_to || "";
    $("#cf-keyword").value = state.filters.keyword || "";

    const apply = (patch) => {
      Object.assign(state.filters, patch);
      state.flows.page = 1;
      loadFlows();
    };
    $("#cf-account").addEventListener("change", (e) => apply({ account_id: e.target.value }));
    $("#cf-direction").addEventListener("change", (e) => apply({ direction: e.target.value }));
    $("#cf-from").addEventListener("change", (e) => apply({ date_from: e.target.value }));
    $("#cf-to").addEventListener("change", (e) => apply({ date_to: e.target.value }));
    let timer = null;
    $("#cf-keyword").addEventListener("input", (e) => {
      clearTimeout(timer);
      const value = e.target.value;
      timer = setTimeout(() => apply({ keyword: value }), 300);
    });

    await loadFlows();
  }

  async function loadFlows() {
    const q = new URLSearchParams();
    Object.entries(state.filters).forEach(([k, v]) => { if (v) q.set(k, v); });
    q.set("page", state.flows.page);
    q.set("page_size", state.flows.pageSize);
    let data;
    try {
      data = await api(`/api/cases/${state.caseId}/flows?${q.toString()}`);
    } catch (e) {
      $("#cf-body").innerHTML = `<tr><td colspan="7">${esc(e.message)}</td></tr>`;
      return;
    }
    state.flows = { ...state.flows, ...data };

    const body = $("#cf-body");
    if (!body) return;
    if (!data.items.length) {
      body.innerHTML = `<tr><td colspan="7" style="color:var(--muted);padding:24px 0;text-align:center">没有匹配的流水</td></tr>`;
    } else {
      body.innerHTML = data.items.map((f) => {
        const dir = f.direction === "income" ? "in" : (f.direction === "expense" ? "out" : "other");
        const sign = f.direction === "income" ? "+" : (f.direction === "expense" ? "−" : "");
        return `<tr>
          <td style="white-space:nowrap">${esc(shortTime(f.occurred_at))}</td>
          <td><span class="case-sub">${esc(f.holder || f.bank || "")}</span><br><span class="case-account-no">${esc((f.account_no || "").slice(-8))}</span></td>
          <td><span class="dir-tag ${dir}">${DIR_LABEL[f.direction] || f.direction}${f.is_refund ? "·退款" : ""}</span></td>
          <td class="num" style="color:var(--${dir === "in" ? "income" : (dir === "out" ? "expense" : "muted")})">${sign}${yuan(f.amount_cents)}</td>
          <td>${esc(f.counterparty || "—")}${(f.counterparty_account || f.counterparty_masked) ? `<div class="case-sub case-account-no">${esc(f.counterparty_account || f.counterparty_masked)}</div>` : ""}</td>
          <td style="max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(f.summary)}">${esc(f.summary || "—")}</td>
          <td class="case-sub">${esc(f.status || "")}</td>
        </tr>`;
      }).join("");
    }

    $("#cf-sum").innerHTML = `共 <b>${data.total}</b> 笔 · 收入 ${money(data.sum.income)} · 支出 ${money(data.sum.expense)}`;
    const pages = Math.max(1, Math.ceil(data.total / state.flows.pageSize));
    $("#cf-pager").innerHTML = `
      <button class="btn btn-sm" data-act="cf-page" data-page="${state.flows.page - 1}" ${state.flows.page <= 1 ? "disabled" : ""}>上一页</button>
      <span class="case-sub">第 ${state.flows.page} / ${pages} 页</span>
      <button class="btn btn-sm" data-act="cf-page" data-page="${state.flows.page + 1}" ${state.flows.page >= pages ? "disabled" : ""}>下一页</button>`;
  }

  // ---------------------------------------------------------------- 线索
  const GRADE_LABEL = { high: "高", mid: "中", low: "低" };

  function componentTable(components) {
    return `<div class="table-wrap"><table>
      <thead><tr><th>维度</th><th class="num">取值</th><th class="num">得分</th><th>依据</th></tr></thead>
      <tbody>
        ${components.map((c) => `<tr>
          <td style="white-space:nowrap">${esc(c.label)}</td>
          <td class="num">${c.value == null ? "—" : esc(c.value) + esc(c.unit || "")}</td>
          <td class="num" style="color:${c.points > 0 ? "var(--text)" : "var(--faint)"}">${c.points}</td>
          <td class="evidence">${esc(c.note || "")}</td>
        </tr>`).join("")}
      </tbody>
    </table></div>`;
  }

  function scoreRow(s, index) {
    const grade = s.grade;
    return `<details class="ins-row">
      <summary>
        <span class="ins-rank">${index + 1}</span>
        <span class="ins-name">${esc(s.label)}<small>${esc([s.bank, ROLE_LABEL[s.role] || ""].filter(Boolean).join(" · "))}</small></span>
        <span class="ins-score">${s.score}<small> 分</small></span>
        <span class="score-bar"><i class="score-${grade}" style="width:${Math.min(100, s.score)}%"></i></span>
        <span class="grade grade-${grade}">${GRADE_LABEL[grade]}</span>
        <span class="ins-flags">${(s.top || []).map((t) => `<span class="flag hot">${esc(t)}</span>`).join("")}</span>
      </summary>
      <div class="ins-detail">
        <div class="case-sub" style="margin-bottom:8px">
          ${s.flow_count} 笔流水 · 收入 ${money(s.in_cents)} · 支出 ${money(s.out_cents)} · ${s.cp_count} 个对手方
        </div>
        ${componentTable(s.components)}
      </div>
    </details>`;
  }

  function pairRow(p, index) {
    return `<details class="ins-row">
      <summary>
        <span class="ins-rank">${index + 1}</span>
        <span class="ins-name" style="min-width:190px">${esc(p.a_label)} ↔ ${esc(p.b_label)}
          <small>共同私人对手方 ${p.private_count} 个${p.public_count ? ` · 另有 ${p.public_count} 个平台节点已降权` : ""}</small>
        </span>
        <span class="ins-score">${p.score}<small> 分</small></span>
        <span class="score-bar"><i class="score-${p.score >= 55 ? "high" : (p.score >= 30 ? "mid" : "low")}" style="width:${Math.min(100, p.score)}%"></i></span>
        <span class="flag">共同金额 ${moneyShort(p.private_amount)}</span>
        <span class="flag">重合度 ${p.overlap}%</span>
      </summary>
      <div class="ins-detail">
        <div class="case-sub" style="margin-bottom:8px">
          这两个账户都和下列对手方发生过交易。共同的非平台对手方越多，越值得查这个对手方是谁。
        </div>
        ${componentTable(p.components)}
        <div class="table-wrap" style="margin-top:10px"><table>
          <thead><tr><th>共同对手方</th><th>身份依据</th><th class="num">笔数</th><th class="num">金额</th></tr></thead>
          <tbody>
            ${p.shared.map((s) => `<tr>
              <td>${esc(s.name || s.key)}${s.is_public ? ' <span class="flag">平台</span>' : ""}</td>
              <td class="case-sub">${s.level === "account" ? "卡号匹配" : (s.level === "masked" ? "脱敏账号 + 户名" : "仅户名")}</td>
              <td class="num">${s.count}</td>
              <td class="num">${money(s.amount)}</td>
            </tr>`).join("")}
          </tbody>
        </table></div>
      </div>
    </details>`;
  }

  function syncRow(g, index) {
    const names = (ids) => ids.map((id) => {
      const a = state.accounts.find((x) => x.id === id);
      return a ? accountLabel(a) : `账户 ${id}`;
    }).join("、");
    const top = g.windows[0];
    return `<details class="ins-row">
      <summary>
        <span class="ins-rank">${index + 1}</span>
        <span class="ins-name">${esc(g.cp_name || g.cp)}
          <small>${g.count} 笔汇入 · ${g.windows.length} 个时间窗</small>
        </span>
        <span class="ins-flags">
          <span class="flag hot">${g.accounts.length} 张卡</span>
          <span class="flag">${esc(g.mode)}</span>
          ${g.is_public ? '<span class="flag">平台节点</span>' : ""}
        </span>
        <span class="flag" style="margin-left:auto">合计 ${moneyShort(g.amount)}</span>
      </summary>
      <div class="ins-detail">
        <div class="case-sub" style="margin-bottom:8px">
          ${esc(top.start)} 起，${names(top.accounts)} 在同一个时间窗内把钱汇入同一个账户。
        </div>
        <div class="table-wrap"><table>
          <thead><tr><th>时间窗</th><th class="num">笔数</th><th class="num">金额</th><th>涉及账户</th></tr></thead>
          <tbody>
            ${g.windows.map((w) => `<tr>
              <td style="white-space:nowrap">${esc(shortTime(w.start))} ~ ${esc(shortTime(w.end).slice(6) || shortTime(w.end))}</td>
              <td class="num">${w.count}</td>
              <td class="num">${money(w.amount)}</td>
              <td class="case-sub">${esc(names(w.accounts))}</td>
            </tr>`).join("")}
          </tbody>
        </table></div>
      </div>
    </details>`;
  }

  async function renderInsights() {
    $("#case-panel").innerHTML = `<div class="card"><div class="case-sub">分析中，流水多时需要几秒…</div></div>`;
    let r;
    try {
      r = await api(`/api/cases/${state.caseId}/analysis?window=${state.windowMin}`);
    } catch (e) {
      $("#case-panel").innerHTML = `<div class="card"><div class="case-warn">分析失败：${esc(e.message)}</div></div>`;
      return;
    }
    state.insights = r;

    if (!r.flow_count) {
      $("#case-panel").innerHTML = `<div class="card"><div class="ins-empty">
        <b>还没有流水可分析。</b><br>导入涉案账户的流水后，这里会给出可疑账户排名、共同对手方、时间同步和内部资金链。
      </div></div>`;
      return;
    }

    const highCount = r.scores.filter((s) => s.grade === "high").length;
    const syncCards = new Set(r.sync.flatMap((g) => g.accounts)).size;
    const granularityNote = r.granularity === "day"
      ? "本案流水只有日期没有具体时刻，时间同步按「同一天」判断，精度受限。"
      : `时间同步按 ${r.window_min} 分钟窗口计算。`;

    $("#case-panel").innerHTML = `
      <div class="case-note" style="margin-bottom:14px">
        <b>这些是线索，不是结论。</b>所有分值由流水统计得出，只表示关联强度与异常程度，
        不构成对任何人的定性。判断之前请回到原始流水核对具体笔数——每条依据后面都标了笔数和金额。
        平台类对手方（外卖、银行、支付通道）已统一降权，它们出现在任何两个人的账单里都不奇怪。
      </div>

      <div class="case-kpi">
        <div class="kpi"><label>可疑度偏高</label><b class="out">${highCount}</b><small>共 ${r.scores.length} 张卡</small></div>
        <div class="kpi"><label>共同对手方</label><b>${r.pairs.length}</b><small>账户两两组合</small></div>
        <div class="kpi"><label>同步归集</label><b>${r.sync.length}</b><small>涉及 ${syncCards} 张卡</small></div>
        <div class="kpi"><label>内部转账</label><b>${r.internal.length}</b><small>案件内账户之间</small></div>
        <div class="kpi"><label>对手方总数</label><b>${r.counterparty_count}</b><small>平台节点 ${r.public_nodes.length} 个</small></div>
      </div>

      <div class="ins-block">
        <h3>① 可疑账户排名 <span class="count">按异常程度排序，点开看每个分值怎么来的</span></h3>
        <p class="why">过账强度、即时转出、对手方广度、夜间交易、整数金额、小额高频、敏感备注七个维度相加，满分 100。
          流入不足 10 笔的账户会按比例打折——3 笔全过账，不足以说明什么。</p>
        ${r.scores.map(scoreRow).join("")}
      </div>

      <div class="ins-block">
        <h3>② 共同对手方 <span class="count">两个账户都和谁交易</span></h3>
        <p class="why">两个互不相干的人，钱都打给同一个私人账户，这个账户就值得查是谁的。
          打分由「共同私人对手方数量 + 共同金额 + 重合度」构成，数量权重最高：一个共同账户可能是巧合，三个不是。</p>
        ${r.pairs.length
          ? r.pairs.slice(0, 12).map(pairRow).join("")
          : `<div class="ins-empty">本案的账户之间没有共同的非平台对手方。<br>要么这些卡确实各干各的，要么需要补调更多账户的流水。</div>`}
      </div>

      <div class="ins-block">
        <h3>③ 时间同步 <span class="count">多张卡在同一时间窗汇入同一账户</span></h3>
        <p class="why">同一时刻、同一去向、不同来源——水房和跑分最典型的形态。${esc(granularityNote)}</p>
        ${r.sync.length
          ? r.sync.map(syncRow).join("")
          : `<div class="ins-empty">没有发现多张卡在同一时间窗汇入同一账户。<br>${r.granularity === "day" ? "本案只有日期精度，同日发生不算强信号。" : "也可以把窗口放宽到 180 分钟再试一次。"}</div>`}
      </div>

      <div class="ins-block">
        <h3>④ 内部资金链 <span class="count">案件账户之间的直接转账</span></h3>
        <p class="why">这一项最硬：流水上明确写着从这张卡到了那张卡，不需要推断。它通常决定谁是上游、谁是过桥。</p>
        ${r.internal.length ? `<div class="table-wrap"><table>
          <thead><tr><th>从</th><th>到</th><th class="num">笔数</th><th class="num">金额</th><th>首次</th><th>最近</th></tr></thead>
          <tbody>
            ${r.internal.map((e) => `<tr>
              <td>${esc(e.from_label)}</td>
              <td>${esc(e.to_label)}</td>
              <td class="num">${e.count}</td>
              <td class="num">${money(e.amount)}</td>
              <td class="case-sub">${esc(shortTime(e.first))}</td>
              <td class="case-sub">${esc(shortTime(e.last))}</td>
            </tr>`).join("")}
          </tbody>
        </table></div>` : `<div class="ins-empty">没有发现案件账户之间的直接转账记录。<br>如果确有内部调动，可能是对方账号被脱敏，无法匹配到具体卡号。</div>`}
      </div>

      ${r.public_nodes.length ? `<div class="ins-block">
        <h3>⑤ 已降权的公共节点 <span class="count">这些不是线索，是噪音源</span></h3>
        <p class="why">它们和多个账户发生交易是常态，不能作为关联证据。列出来是为了让你知道哪些「共同对手方」被排除了。</p>
        <div class="ins-flags">
          ${r.public_nodes.map((n) => `<span class="flag">${esc(n.name || n.key)} · ${n.degree} 卡</span>`).join("")}
        </div>
      </div>` : ""}
    `;
  }

  // ---------------------------------------------------------------- 人员与账户
  function renderAccounts() {
    const subs = state.subjects;
    const accts = state.accounts;
    $("#case-panel").innerHTML = `
      <div class="card" style="margin-bottom:14px">
        <div class="card-head">
          <h3>人员</h3>
          <button class="btn btn-sm" data-act="new-subject">加人员</button>
        </div>
        ${subs.length ? `<div class="table-wrap"><table>
          <thead><tr><th>姓名</th><th>角色</th><th>证件号</th><th>电话</th><th>关联账户</th><th></th></tr></thead>
          <tbody>
            ${subs.map((s) => `<tr>
              <td><b>${esc(s.name)}</b></td>
              <td>${roleBadge(s.role)}</td>
              <td class="case-account-no">${esc(s.id_no || "—")}</td>
              <td class="case-sub">${esc(s.phones || "—")}</td>
              <td>${s.account_count} 张</td>
              <td style="text-align:right"><button class="btn btn-sm" data-act="del-subject" data-id="${s.id}">删除</button></td>
            </tr>`).join("")}
          </tbody>
        </table></div>` : `<div class="case-sub" style="padding:6px 0">还没有人员。人员和账户不是必须绑定的，先加卡也能分析。</div>`}
      </div>

      <div class="card">
        <div class="card-head">
          <h3>账户</h3>
          <button class="btn btn-sm" data-act="new-account">加账户</button>
        </div>
        ${accts.length ? `<div class="table-wrap"><table>
          <thead><tr><th>账号</th><th>类型</th><th>银行 / 户名</th><th>归属</th><th>角色</th><th class="num">流水</th><th>时间跨度</th><th></th></tr></thead>
          <tbody>
            ${accts.map((a) => `<tr>
              <td class="case-account-no">${esc(a.account_no || "（无账号）")}</td>
              <td class="case-sub">${KIND_LABEL[a.kind] || a.kind}</td>
              <td>${esc(a.bank || "—")}<div class="case-sub">${esc(a.holder || "")}</div></td>
              <td>${a.subject_name ? esc(a.subject_name) : '<span class="case-sub">未绑定</span>'}</td>
              <td>${roleBadge(a.case_role)}</td>
              <td class="num">${a.flow_count}</td>
              <td class="case-sub">${a.date_from ? esc(a.date_from + " ~ " + a.date_to) : "—"}</td>
              <td style="text-align:right;white-space:nowrap">
                <button class="btn btn-sm" data-act="del-account" data-id="${a.id}">移除</button>
              </td>
            </tr>`).join("")}
          </tbody>
        </table></div>` : `<div class="case-sub" style="padding:6px 0">还没有账户。导入流水前必须先登记这张卡。</div>`}
      </div>`;
  }

  // ---------------------------------------------------------------- 导入记录
  async function renderImports() {
    $("#case-panel").innerHTML = `<div class="card"><div class="case-sub">读取中…</div></div>`;
    let items = [];
    try {
      items = (await api(`/api/cases/${state.caseId}/imports`)).items;
    } catch (e) {
      $("#case-panel").innerHTML = `<div class="card">${esc(e.message)}</div>`;
      return;
    }
    state.imports = items;
    $("#case-panel").innerHTML = `
      <div class="card">
        <div class="card-head"><h3>导入记录</h3><span class="hint">同一份文件重复导入不会重复入库</span></div>
        ${items.length ? `<div class="table-wrap"><table>
          <thead><tr><th>时间</th><th>文件</th><th>账户</th><th class="num">解析</th><th class="num">新增</th><th class="num">重复</th><th class="num">未识别</th></tr></thead>
          <tbody>
            ${items.map((i) => `<tr>
              <td class="case-sub" style="white-space:nowrap">${esc(i.created_at)}</td>
              <td style="max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(i.filename)}">${esc(i.filename)}</td>
              <td class="case-account-no">${esc(i.account_no || "")}</td>
              <td class="num">${i.total_rows - i.skipped_rows}</td>
              <td class="num">${i.inserted_rows}</td>
              <td class="num">${i.duplicate_rows}</td>
              <td class="num">${i.skipped_rows}</td>
            </tr>`).join("")}
          </tbody>
        </table></div>` : `<div class="case-sub" style="padding:6px 0">还没有导入过文件。</div>`}
      </div>`;
  }

  // ---------------------------------------------------------------- 抽屉表单
  function formNewCase(c) {
    const isEdit = !!c;
    drawer(isEdit ? "案件信息" : "新建案件", `
      ${field("案件名称", `<input id="fc-name" value="${esc(c ? c.name : "")}" placeholder="如：2026-XX 电诈案">`)}
      ${field("案件编号", `<input id="fc-no" value="${esc(c ? c.case_no : "")}" placeholder="可留空">`)}
      ${field("办案单位", `<input id="fc-agency" value="${esc(c ? c.agency : "")}" placeholder="可留空">`)}
      ${field("备注", `<input id="fc-note" value="${esc(c ? c.note : "")}" placeholder="可留空">`)}
      <button class="btn btn-primary" id="fc-save" style="width:100%">${isEdit ? "保存" : "建案"}</button>
      ${isEdit ? `<button class="btn" id="fc-del" style="width:100%;margin-top:8px;color:var(--expense)">删除整个案件</button>` : ""}
    `);

    $("#fc-save").addEventListener("click", async () => {
      const payload = {
        name: $("#fc-name").value.trim(),
        case_no: $("#fc-no").value.trim(),
        agency: $("#fc-agency").value.trim(),
        note: $("#fc-note").value.trim(),
      };
      if (!payload.name) return toast("案件名不能为空");
      try {
        if (isEdit) {
          await api(`/api/cases/${state.caseId}`, {
            method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
          });
          closeDrawer();
          await loadCase();
          renderWork();
          toast("已保存");
        } else {
          const created = await api("/api/cases", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
          });
          closeDrawer();
          await openCase(created.id);
        }
      } catch (e) { toast("保存失败：" + e.message); }
    });

    if (isEdit) {
      $("#fc-del").addEventListener("click", async () => {
        if (!confirm(`删除「${c.name}」？该案的人员、账户关联和流水会一起删掉，不可撤销。`)) return;
        try {
          await api(`/api/cases/${state.caseId}`, { method: "DELETE" });
          closeDrawer();
          renderList();
          toast("案件已删除");
        } catch (e) { toast("删除失败：" + e.message); }
      });
    }
  }

  function formNewSubject() {
    drawer("加人员", `
      ${field("姓名", `<input id="fs-name" placeholder="必填">`)}
      ${field("角色", `<select id="fs-role">
        <option value="suspect">嫌疑人</option>
        <option value="associate">关联人</option>
        <option value="victim">受害人</option>
        <option value="witness">证人</option>
        <option value="unknown" selected>未标注</option>
      </select>`)}
      ${field("证件号", `<input id="fs-idno" placeholder="可留空">`)}
      ${field("电话", `<input id="fs-phones" placeholder="多个用逗号分隔">`)}
      <button class="btn btn-primary" id="fs-save" style="width:100%">保存</button>
    `);
    $("#fs-save").addEventListener("click", async () => {
      const payload = {
        name: $("#fs-name").value.trim(),
        role: $("#fs-role").value,
        id_no: $("#fs-idno").value.trim(),
        phones: $("#fs-phones").value.trim(),
      };
      if (!payload.name) return toast("姓名不能为空");
      try {
        await api(`/api/cases/${state.caseId}/subjects`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
        });
        closeDrawer();
        await loadCase();
        state.tab = "accounts";
        renderWork();
        toast("已添加");
      } catch (e) { toast("添加失败：" + e.message); }
    });
  }

  function formNewAccount() {
    drawer("加账户", `
      ${field("账号 / 卡号", `<input id="fa-no" placeholder="卡号、微信号或支付宝账号">`)}
      ${field("类型", `<select id="fa-kind">
        <option value="bank">银行卡</option>
        <option value="wechat">微信</option>
        <option value="alipay">支付宝</option>
        <option value="other">其他</option>
      </select>`)}
      ${field("银行 / 机构", `<input id="fa-bank" placeholder="如 建设银行">`)}
      ${field("户名", `<input id="fa-holder" placeholder="开户人姓名">`)}
      ${field("归属人员", `<select id="fa-subject">
        <option value="">不绑定</option>
        ${state.subjects.map((s) => `<option value="${s.id}">${esc(s.name)}（${ROLE_LABEL[s.role] || "未标注"}）</option>`).join("")}
      </select>`)}
      ${field("账户角色", `<select id="fa-role">
        <option value="suspect">嫌疑人账户</option>
        <option value="associate">关联人账户</option>
        <option value="victim">受害人账户</option>
        <option value="unknown" selected>未标注</option>
      </select>`)}
      <p class="case-sub" style="margin-top:-4px">同卡号重复添加不会产生第二张卡，只会关联到当前案件。</p>
      <button class="btn btn-primary" id="fa-save" style="width:100%">保存</button>
    `);
    $("#fa-save").addEventListener("click", async () => {
      const subjectId = $("#fa-subject").value;
      const payload = {
        account_no: $("#fa-no").value.trim(),
        kind: $("#fa-kind").value,
        bank: $("#fa-bank").value.trim(),
        holder: $("#fa-holder").value.trim(),
        subject_id: subjectId ? Number(subjectId) : null,
        role: $("#fa-role").value,
      };
      if (!payload.account_no && !payload.holder) return toast("至少填账号或户名");
      try {
        await api(`/api/cases/${state.caseId}/accounts`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
        });
        closeDrawer();
        await loadCase();
        state.tab = "accounts";
        renderWork();
        toast("已添加");
      } catch (e) { toast("添加失败：" + e.message); }
    });
  }

  // ---------------------------------------------------------------- 导入
  function formImport() {
    if (!state.accounts.length) {
      toast("先添加涉案账户，再导入流水");
      return formNewAccount();
    }
    drawer("导入流水", `
      <div class="case-steps"><span class="on">1 选账户</span><span>2 选文件</span><span>3 核对</span><span>4 入库</span></div>
      ${field("这笔流水属于哪张卡", `<select id="fi-account">
        ${state.accounts.map((a) => `<option value="${a.id}">${accountLabel(a)} · ${KIND_LABEL[a.kind] || ""}</option>`).join("")}
      </select>`)}
      <div class="case-drop" id="fi-drop">
        <strong>选文件或拖进来</strong>
        微信 / 支付宝 / 银行的 .xlsx、.xls、.csv
      </div>
      <input type="file" id="fi-file" accept=".xlsx,.xls,.csv" hidden>
      <div id="fi-result"></div>
    `);

    const drop = $("#fi-drop");
    const input = $("#fi-file");
    drop.addEventListener("click", () => input.click());
    drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("is-over"); });
    drop.addEventListener("dragleave", () => drop.classList.remove("is-over"));
    drop.addEventListener("drop", (e) => {
      e.preventDefault();
      drop.classList.remove("is-over");
      if (e.dataTransfer.files[0]) upload(e.dataTransfer.files[0]);
    });
    input.addEventListener("change", () => { if (input.files[0]) upload(input.files[0]); });

    async function upload(file) {
      const accountId = $("#fi-account").value;
      const box = $("#fi-result");
      box.innerHTML = `<div class="case-sub" style="margin-top:14px">解析中…</div>`;
      const form = new FormData();
      form.append("file", file);
      form.append("account_id", accountId);
      let data;
      try {
        data = await api(`/api/cases/${state.caseId}/import/preview`, { method: "POST", body: form });
      } catch (e) {
        box.innerHTML = `<div class="case-warn">解析失败：${esc(e.message)}</div>`;
        return;
      }
      state.preview = data;
      const r = data.reconcile;
      box.innerHTML = `
        <div class="case-ok">
          <b>${esc(data.filename)}</b><br>
          识别为 ${esc(data.channel)} · 表头在第 ${data.header_row_no + 1} 行 · 共 ${data.count} 条
        </div>
        ${data.imported_before ? `<div class="case-warn">这份文件 ${esc(data.imported_at)} 已经导过一次，重复的部分会自动跳过。</div>` : ""}
        <div class="sum-line" style="margin-top:12px">
          收入 ${money(r.income_cents)} · 支出 ${money(r.expense_cents)} · 退款 ${r.refund_count} 笔 ${money(r.refund_cents)}
          ${r.closed_count ? ` · 交易关闭 ${r.closed_count} 笔` : ""}
          ${r.unparsed_rows ? ` · <span style="color:var(--warn)">未识别 ${r.unparsed_rows} 行</span>` : ""}
        </div>
        <div class="table-wrap case-preview-table" style="max-height:260px;overflow:auto;margin-top:8px">
          <table>
            <thead><tr><th>时间</th><th>方向</th><th class="num">金额</th><th>对方</th><th>摘要</th></tr></thead>
            <tbody>
              ${data.preview_items.slice(0, 50).map((i) => `<tr>
                <td style="white-space:nowrap">${esc(shortTime(i.occurred_at))}</td>
                <td class="dir-tag ${i.direction === "income" ? "in" : (i.direction === "expense" ? "out" : "other")}">${DIR_LABEL[i.direction] || i.direction}</td>
                <td class="num">${yuan(i.amount_cents)}</td>
                <td>${esc(i.counterparty || "—")}</td>
                <td style="max-width:180px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(i.summary || "")}</td>
              </tr>`).join("")}
            </tbody>
          </table>
        </div>
        ${data.preview_items.length > 50 ? `<div class="case-sub">只显示前 50 条，入库时会全部导入。</div>` : ""}
        ${!data.count ? `<div class="case-warn">没有解析出任何流水，换一份文件或检查列名。</div>` : ""}
        <button class="btn btn-primary" id="fi-commit" style="width:100%;margin-top:12px" ${data.count ? "" : "disabled"}>确认导入 ${data.count} 条</button>
      `;
      const commit = $("#fi-commit");
      if (commit) {
        commit.addEventListener("click", async () => {
          commit.disabled = true;
          commit.textContent = "写入中…";
          try {
            const res = await api(`/api/cases/${state.caseId}/import/commit`, {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ token: state.preview.token }),
            });
            closeDrawer();
            await loadCase();
            state.tab = "flows";
            renderWork();
            toast(`导入完成：新增 ${res.inserted} 条${res.duplicate ? `，跳过重复 ${res.duplicate} 条` : ""}`);
          } catch (e) {
            commit.disabled = false;
            commit.textContent = "重试";
            toast("导入失败：" + e.message);
          }
        });
      }
    }
  }

  // ---------------------------------------------------------------- 事件
  function syncUrl() {
    // 地址栏跟着走，办案时可以把「某个案子的线索页」直接发给同事
    const q = new URLSearchParams();
    q.set("view", "case");
    if (state.caseId) q.set("case", state.caseId);
    if (state.caseId && state.tab !== "overview") q.set("tab", state.tab);
    try { history.replaceState(null, "", location.pathname + "?" + q.toString()); } catch (_) {}
  }

  function deepLink() {
    const p = new URLSearchParams(location.search);
    const cid = Number(p.get("case") || 0);
    const tab = p.get("tab") || "";
    return { cid: Number.isFinite(cid) && cid > 0 ? cid : 0, tab };
  }

  function bind() {
    document.addEventListener("viewchange", (e) => {
      const isCase = e.detail && e.detail.view === "case";
      document.body.classList.toggle("case-mode", isCase);
      if (!isCase) return;
      if (!state.loaded) {
        state.loaded = true;
        const link = deepLink();
        if (link.cid) {
          openCase(link.cid).then(() => {
            if (link.tab && link.tab !== state.tab) {
              state.tab = link.tab;
              renderWork();
            }
          }).catch(() => renderList());
          return;
        }
      }
      if (state.caseId) renderWork();
      else renderList();
    });

    $("#case-app").addEventListener("click", async (e) => {
      const target = e.target.closest("[data-act]");
      if (!target) return;
      const act = target.dataset.act;

      if (act === "new-case") return formNewCase(null);
      if (act === "open-case") return openCase(Number(target.dataset.id));
      if (act === "back") return renderList();
      if (act === "edit-case") return formNewCase(state.detail);
      if (act === "new-subject") return formNewSubject();
      if (act === "new-account") return formNewAccount();
      if (act === "import") return formImport();

      if (act === "tab") {
        state.tab = target.dataset.tab;
        $$(".case-tabs button").forEach((b) => b.classList.toggle("is-active", b === target));
        syncUrl();
        return renderPanel();
      }

      if (act === "cf-reset") {
        state.filters = { account_id: "", direction: "", keyword: "", date_from: "", date_to: "" };
        state.flows.page = 1;
        return renderFlows();
      }
      if (act === "cf-page") {
        const page = Number(target.dataset.page);
        if (page < 1) return;
        state.flows.page = page;
        return loadFlows();
      }

      if (act === "del-subject") {
        if (!confirm("删除这个人员？他名下的账户会变成未绑定，账户本身不会删。")) return;
        try {
          await api(`/api/cases/${state.caseId}/subjects/${target.dataset.id}`, { method: "DELETE" });
          await loadCase();
          renderWork();
        } catch (err) { toast("删除失败：" + err.message); }
        return;
      }

      if (act === "del-account") {
        const id = target.dataset.id;
        try {
          await api(`/api/cases/${state.caseId}/accounts/${id}`, { method: "DELETE" });
          await loadCase();
          renderWork();
          toast("已从案件中移除");
        } catch (err) { toast(err.message); }
        return;
      }
    });
  }

  bind();
})();
