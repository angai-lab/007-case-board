// 台帳の画面。フレームワークを使わない(依存を足さず、配る物を3つのファイルに留めるため)。
// 文字はすべて textContent / value で入れる。値に < や " が入っていても、画面の部品として動かないように。
// 業務の言葉(項目や進み具合の名前)は、サーバーの /api/meta(設定 board.toml)から受け取り、ここには書かない。
// 権限はサーバーが判定する。ここで操作を隠すのは、押しても断られる操作を見せないための補助。
"use strict";

const RANK = { viewer: 0, staff: 1, lead: 2, admin: 3 };
const S = { me: null, csrf: "", meta: null, list: { q: "", sort: "", desc: false, open: true, page: 1, filters: {} } };

// ---- 部品 ----
function el(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "text") n.textContent = String(v);
    else if (k === "class") n.className = v;
    else if (k === "value") n.value = String(v);
    else if (k === "checked" || k === "disabled" || k === "hidden" || k === "readOnly" || k === "required") n[k] = true;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, String(v));
  }
  for (const c of kids.flat()) {
    if (c === null || c === undefined || c === false) continue;
    n.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
  }
  return n;
}
function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }
const $ = (id) => document.getElementById(id);
const can = (role) => S.me && RANK[S.me.role] >= RANK[role];

function flash(msg) {
  const f = $("flash");
  f.textContent = msg;
  f.hidden = !msg;
  if (msg) setTimeout(() => { if (f.textContent === msg) f.hidden = true; }, 6000);
}

// ---- サーバーとのやり取り ----
class ApiError extends Error {
  constructor(status, data) {
    super((data && data.error) || "思わぬ失敗が起きました。もう一度試してください。");
    this.status = status;
    this.data = data || {};
  }
}

async function api(method, path, body, raw) {
  const opt = { method, credentials: "same-origin", headers: {} };
  if (method !== "GET") {
    // 独自の見出しと CSRF の値。サーバーはこの2つが無い書き込みを断る
    opt.headers["X-Case-Board"] = "1";
    opt.headers["X-CSRF"] = S.csrf;
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body || {});
  }
  let res;
  try {
    res = await fetch(path, opt);
  } catch (e) {
    throw new ApiError(0, { error: "サーバーにつながりません。サーバー(case-board serve)が動いているか確かめて、もう一度試してください。" });
  }
  if (raw && res.ok) return res;
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (!res.ok) {
    // 開いた直後(/api/me)の 401 は、まだ入っていないだけ。「切れました」の文を出さない
    if (res.status === 401 && path !== "/api/login" && path !== "/api/me") {
      S.me = null;
      showLogin(data && data.error);
    }
    throw new ApiError(res.status, data);
  }
  return data;
}

// 待つ操作の共通の形: ボタンを止め、「…中」を出し、失敗したら文を出して入力は残す
async function busy(button, note, label, fn) {
  const errBox = note.errBox;
  button.disabled = true;
  note.textContent = label;
  note.hidden = false;
  if (errBox) { errBox.hidden = true; errBox.textContent = ""; }
  try {
    return await fn();
  } catch (e) {
    if (errBox && e.status !== 401) {
      errBox.textContent = e.message;
      errBox.hidden = false;
    }
    throw e;
  } finally {
    button.disabled = false;
    note.hidden = true;
  }
}
function statusLine() {
  const note = el("span", { class: "busy", hidden: true, role: "status" });
  note.errBox = el("div", { class: "err", hidden: true, role: "alert" });
  return note;
}

// ---- 設定から読む項目 ----
const F = {
  all: () => S.meta.fields,
  byKey: (k) => S.meta.fields.find((f) => f.key === k),
  type: (t) => S.meta.fields.find((f) => f.type === t),
  flag: (name) => S.meta.fields.find((f) => f[name]),
};
const label = (f, fallback) => (f ? f.label : fallback);
const ownerName = (login) => {
  const o = (S.meta.owners || []).find((x) => x.login === login);
  return o ? o.display_name : (login || "");
};
// ISO の日時を「2026-01-05 09:00」の形で見せる(秒と時差は画面では要らない)
const when = (s) => (s ? String(s).replace("T", " ").slice(0, 16) : "");
const yen = (n) => (n === null || n === undefined || n === "" ? "" : Number(n).toLocaleString("ja-JP") + "円");

function shown(f, v) {
  if (v === null || v === undefined) return "";
  if (f && f.type === "int_yen") return yen(v);
  if (f && f.type === "owner") return ownerName(v);
  return String(v);
}

// ---- 枠 ----
function setNav(active) {
  const nav = clear($("nav"));
  const items = [["#/", "台帳", "viewer"], ["#/new", "新しい案件", "staff"], ["#/morning", "今日の確認", "viewer"],
    ["#/summary", "集計", "viewer"], ["#/held", "保留", "viewer"], ["#/users", "利用者", "admin"]];
  for (const [href, text, role] of items) {
    if (!can(role)) continue;
    nav.appendChild(el("a", { href, text, class: active === href ? "on" : "" }));
  }
  nav.hidden = false;
  const who = clear($("who"));
  who.appendChild(el("span", { text: `${S.me.display_name}(${S.me.role_label})` }));
  who.appendChild(el("button", { type: "button", class: "link", text: "ログアウト", onclick: logout }));
  who.hidden = false;
}

async function logout() {
  try { await api("POST", "/api/logout", {}); } catch (e) { /* 切れていても画面はログインに戻す */ }
  S.me = null;
  S.csrf = "";
  showLogin("ログアウトしました。");
}

function showLogin(message) {
  $("nav").hidden = true;
  $("who").hidden = true;
  const main = clear($("main"));
  const login = el("input", { type: "text", id: "login", autocomplete: "username", autocapitalize: "off" });
  const pw = el("input", { type: "password", id: "password", autocomplete: "current-password" });
  const btn = el("button", { type: "submit", class: "primary", text: "ログイン" });
  const note = statusLine();
  const form = el("form", { class: "panel login" },
    el("h1", { text: "ログイン" }),
    message ? el("p", { class: "muted", text: message }) : null,
    el("label", { class: "field" }, el("span", { text: "ログイン名" }), login),
    el("label", { class: "field" }, el("span", { text: "パスワード" }), pw),
    el("div", { class: "actions" }, btn, note), note.errBox);
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      const r = await busy(btn, note, "確かめ中…", () => api("POST", "/api/login", { login: login.value, password: pw.value }));
      pw.value = "";
      S.me = r.user;
      S.csrf = r.csrf;
      await loadMeta();
      route();
    } catch (e) { pw.select(); }
  });
  main.appendChild(form);
  login.focus();
}

async function loadMeta() {
  S.meta = await api("GET", "/api/meta");
  $("board-name").textContent = S.meta.name;
  document.title = S.meta.name;
}

// ---- 振り分け ----
async function route() {
  if (!S.me) return;
  const h = location.hash || "#/";
  const main = clear($("main"));
  try {
    if (h === "#/" || h === "") { setNav("#/"); await viewList(main); }
    else if (h === "#/new") { setNav("#/new"); viewNew(main); }
    else if (h === "#/morning") { setNav("#/morning"); await viewMorning(main); }
    else if (h === "#/summary") { setNav("#/summary"); await viewSummary(main); }
    else if (h === "#/held") { setNav("#/held"); await viewHeld(main); }
    else if (h === "#/users") { setNav("#/users"); await viewUsers(main); }
    else if (h.startsWith("#/case/")) { setNav(""); await viewCase(main, decodeURIComponent(h.slice(7))); }
    else { setNav(""); main.appendChild(el("p", { text: "その画面はありません。上の案内から選んでください。" })); }
  } catch (e) {
    if (e.status === 401) return;
    main.appendChild(el("div", { class: "err", role: "alert", text: e.message }));
    main.appendChild(el("button", { type: "button", text: "もう一度読み込む", onclick: route }));
  }
}

// ---- 台帳(一覧) ----
async function viewList(main) {
  const L = S.list;
  const stF = F.type("status"), owF = F.type("owner"), keyF = F.type("key");
  main.appendChild(el("h1", { text: "台帳" }));
  const q = el("input", { type: "search", value: L.q, placeholder: "ことばで探す", "aria-label": "ことばで探す" });
  const fSt = el("select", { "aria-label": label(stF) }, el("option", { value: "", text: `${label(stF)}: すべて` }),
    S.meta.statuses.order.map((s) => el("option", { value: s, text: s })));
  fSt.value = L.filters[stF.key] || "";
  const fOw = el("select", { "aria-label": label(owF) }, el("option", { value: "", text: `${label(owF)}: すべて` }),
    S.meta.owners.map((o) => el("option", { value: o.login, text: o.display_name })));
  fOw.value = L.filters[owF.key] || "";
  const sort = el("select", { "aria-label": "並べ替え" },
    S.meta.fields.map((f) => el("option", { value: f.key, text: `並び: ${f.label}` })),
    el("option", { value: "updated_at", text: "並び: 最後に直した日時" }));
  sort.value = L.sort || keyF.key;
  const desc = el("input", { type: "checkbox", checked: L.desc });
  const open = el("input", { type: "checkbox", checked: L.open });
  const form = el("form", { class: "row panel sub" },
    el("label", {}, "探す", q), el("label", {}, label(stF), fSt), el("label", {}, label(owF), fOw),
    el("label", {}, "並べ替え", sort),
    el("label", { class: "check" }, desc, "逆の順"), el("label", { class: "check" }, open, "終わったものを除く"),
    el("button", { type: "submit", class: "primary", text: "表示" }));
  const apply = (ev) => {
    if (ev) ev.preventDefault();
    Object.assign(L, { q: q.value, sort: sort.value, desc: desc.checked, open: open.checked, page: 1 });
    L.filters = { [stF.key]: fSt.value, [owF.key]: fOw.value };
    route();
  };
  form.addEventListener("submit", apply);
  for (const c of [fSt, fOw, sort, desc, open]) c.addEventListener("change", apply);
  main.appendChild(form);

  const p = new URLSearchParams();
  if (L.q) p.set("q", L.q);
  if (L.sort) p.set("sort", L.sort);
  if (L.desc) p.set("desc", "1");
  if (L.open) p.set("open", "1");
  p.set("page", String(L.page));
  for (const [k, v] of Object.entries(L.filters)) if (v) p.set("f." + k, v);
  const r = await api("GET", "/api/cases?" + p.toString());

  const cols = S.meta.fields.filter((f) => f.type !== "longtext");
  const table = el("table", {},
    el("thead", {}, el("tr", {}, cols.map((f) => el("th", { class: f.type === "int_yen" ? "num" : "", text: f.label })))),
    el("tbody", {}, r.items.map((c) => el("tr", {}, cols.map((f) => {
      const v = c.values[f.key];
      if (f.type === "key") return el("td", { class: "nowrap" }, el("a", { href: "#/case/" + encodeURIComponent(c.case_no), text: c.case_no }));
      const cls = f.type === "int_yen" ? "num" : (["date", "month", "owner", "status", "choice"].includes(f.type) ? "nowrap" : "wide");
      return el("td", { class: cls, text: shown(f, v) });
    })))));
  main.appendChild(el("p", { class: "muted", text: `${r.total}件` }));
  main.appendChild(r.items.length ? el("div", { class: "scroll" }, table) : el("p", { text: "当てはまる案件はありません。条件をゆるめてください。" }));
  const go = (n) => { L.page = n; route(); };
  main.appendChild(el("div", { class: "pager" },
    el("button", { type: "button", text: "前へ", disabled: r.page <= 1, onclick: () => go(r.page - 1) }),
    el("span", { text: `${r.page} / ${r.pages} ページ` }),
    el("button", { type: "button", text: "次へ", disabled: r.page >= r.pages, onclick: () => go(r.page + 1) })));
}

// ---- 入力の部品 ----
function input(f, value, opts) {
  const o = opts || {};
  const v = value === null || value === undefined ? "" : String(value);
  let n;
  if (f.type === "longtext") n = el("textarea", { value: v, maxlength: f.max_len || undefined });
  else if (f.type === "date") n = el("input", { type: "date", value: v });
  else if (f.type === "month") n = el("input", { type: "month", value: v, placeholder: "YYYY-MM" });
  else if (f.type === "choice" || f.type === "status") {
    n = el("select", {}, f.required ? null : el("option", { value: "", text: "(なし)" }),
      f.choices.map((c) => el("option", { value: c, text: c })));
    if (v && !f.choices.includes(v)) n.appendChild(el("option", { value: v, text: v }));
    n.value = v;
  } else if (f.type === "owner") {
    n = el("select", {}, el("option", { value: "", text: "(なし)" }),
      S.meta.owners.map((x) => el("option", { value: x.login, text: `${x.display_name}(${x.login})` })));
    if (v && !S.meta.owners.some((x) => x.login === v)) n.appendChild(el("option", { value: v, text: v }));
    n.value = v;
  } else {
    n = el("input", { type: "text", value: v, maxlength: f.max_len || undefined,
      inputmode: f.type === "int_yen" ? "numeric" : undefined });
  }
  if (o.readOnly) { n.readOnly = true; if (n.tagName === "SELECT") n.disabled = true; }
  const err = el("div", { class: "err field-err", hidden: true, role: "alert" });
  const wrap = el("label", { class: "field" }, el("span", { class: f.required ? "req" : "", text: f.label }), n,
    f.type === "int_yen" ? el("span", { class: "muted small", text: "円。「1,200,000」「120万」も読めます" }) : null, err);
  return { f, node: n, wrap, err };
}
function showProblems(inputs, e) {
  for (const i of inputs) { i.err.hidden = true; i.err.textContent = ""; }
  for (const p of (e.data && e.data.problems) || []) {
    const i = inputs.find((x) => x.f.key === p.field);
    if (i) { i.err.textContent = p.message; i.err.hidden = false; }
  }
}

// ---- 案件の詳細・直す ----
async function viewCase(main, no) {
  const c = await api("GET", "/api/cases/" + encodeURIComponent(no));
  const keyF = F.type("key"), stF = F.type("status"), owF = F.type("owner"), tF = F.flag("title");
  const mine = S.me && c.owner === S.me.login;
  const canEdit = can("lead") || (can("staff") && mine);
  main.appendChild(el("p", {}, el("a", { href: "#/", text: "← 台帳へ" })));
  main.appendChild(el("h1", { text: `${c.case_no}${tF && c.values[tF.key] ? " " + c.values[tF.key] : ""}` }));
  main.appendChild(el("p", { class: "muted small",
    text: `${label(stF)}: ${c.status} / 版 ${c.version} / 最後に直した: ${when(c.updated_at)}(${ownerName(c.updated_by)})` }));

  // 開いたときの値。保存はこの値からの差だけを、開いたときの版と一緒に送る
  const opened = { version: c.version, values: Object.assign({}, c.values) };

  if (!canEdit) {
    const dl = el("dl", { class: "kv panel" });
    for (const f of S.meta.fields) dl.append(el("dt", { text: f.label }), el("dd", { text: shown(f, c.values[f.key]) }));
    main.appendChild(dl);
    main.appendChild(el("p", { class: "muted small", text: can("staff")
      ? "自分が受け持つ案件ではないため、見るだけです。直すときはまとめ役に頼んでください。"
      : "今の役割では見るだけです。" }));
  } else {
    const fields = S.meta.fields.filter((f) => f.type !== "status");
    const inputs = fields.map((f) => input(f, c.values[f.key],
      { readOnly: f.type === "key" || (f.type === "owner" && !can("lead")) }));
    const btn = el("button", { type: "submit", class: "primary", text: "保存する" });
    const note = statusLine();
    const conflictBox = el("div", {});
    const form = el("form", { class: "panel" }, el("h2", { text: "直す" }), inputs.map((i) => i.wrap),
      el("div", { class: "actions" }, btn, note), note.errBox, conflictBox);
    const changes = () => {
      const out = {};
      for (const i of inputs) {
        if (i.node.readOnly || i.node.disabled) continue;
        const before = opened.values[i.f.key];
        if (i.node.value !== (before === null || before === undefined ? "" : String(before))) out[i.f.key] = i.node.value;
      }
      return out;
    };
    const save = async (version) => {
      const ch = changes();
      if (!Object.keys(ch).length) { flash("変えた項目がありません。"); return; }
      clear(conflictBox);
      try {
        const r = await busy(btn, note, "保存中…", () =>
          api("PATCH", "/api/cases/" + encodeURIComponent(c.case_no), { version, changes: ch }));
        flash(`保存しました(版 ${r.version})。`);
        route();
      } catch (e) {
        showProblems(inputs, e);
        if (e.status === 409) {
          note.errBox.hidden = true;
          showConflict(conflictBox, e, inputs, ch, btn, note, save);
        }
      }
    };
    form.addEventListener("submit", (ev) => { ev.preventDefault(); save(opened.version); });
    main.appendChild(form);
  }

  main.appendChild(statusPanel(c, mine));
  await auditSection(main, c.case_no);
}

// 競合: 相手の値と自分の入力を並べる。自分の入力は消さない。上書きは、押されたときだけ新しい版で送りなおす
function showConflict(box, e, inputs, mineChanges, btn, note, save) {
  clear(box);
  const d = e.data.detail || {};
  const changes = d.changes || [];
  const who = [...new Set(changes.map((x) => x.by_name || x.by))].join("・") || "ほかの人";
  const rows = changes.map((x) => {
    const f = F.byKey(x.field);
    const i = inputs.find((y) => y.f.key === x.field);
    const yours = i ? (x.field in mineChanges ? shown(f, i.node.value) || "(空)" : "(この画面では変えていません)") : "(この画面では変えていません)";
    return el("tr", {}, el("td", { text: x.label }), el("td", { text: `${shown(f, x.value) || "(空)"}\n${x.by_name || x.by} ${when(x.at)}` }),
      el("td", { text: yours }));
  });
  const reload = el("button", { type: "button", text: "相手の保存した値を読み込みなおす", onclick: () => route() });
  const over = el("button", { type: "button", class: "primary", text: "自分の入力で上書きして保存" });
  over.addEventListener("click", () => save(d.current_version));
  box.appendChild(el("div", { class: "panel alert", role: "alert" },
    el("p", { class: "alert-title", text: `先に${who}さんが直しました` }),
    el("p", { class: "small", text: e.message }),
    el("div", { class: "scroll" }, el("table", { class: "compare" },
      el("thead", {}, el("tr", {}, el("th", { text: "項目" }), el("th", { text: "相手の値" }), el("th", { text: "あなたの入力" }))),
      el("tbody", {}, rows))),
    el("p", { class: "small muted", text: "あなたの入力は残しています。上書きすると、あなたが変えた項目だけを今の版に保存します。" }),
    el("div", { class: "actions" }, reload, over)));
}

function statusPanel(c, mine) {
  const stF = F.type("status");
  const panel = el("div", { class: "panel" }, el("h2", { text: `${stF.label}を変える` }),
    el("p", { text: `今: ${c.status}` }));
  const fwd = S.meta.transitions.filter((t) => t[0] === c.status).map((t) => t[1]);
  const back = S.meta.back_transitions.filter((t) => t[0] === c.status).map((t) => t[1]);
  const canFwd = can("lead") || (can("staff") && mine);
  const opts = [];
  if (canFwd) for (const t of fwd) opts.push({ to: t, back: false });
  if (can("lead")) for (const t of back) opts.push({ to: t, back: true });
  // 進める先を先に(はじめに選ばれているのが「戻す」だと、押し間違えで戻しかねない)。中は設定の並び
  const idx = (t) => S.meta.statuses.order.indexOf(t);
  opts.sort((a, b) => (a.back - b.back) || (idx(a.to) - idx(b.to)));
  if (!opts.length) {
    panel.appendChild(el("p", { class: "muted small", text: !can("staff") ? "今の役割では変えられません。"
      : (!canFwd ? "自分が受け持つ案件ではないため、変えられません。" : "設定に、ここから変えられる先がありません。") }));
    return panel;
  }
  const sel = el("select", { "aria-label": `${stF.label}の変え先` },
    opts.map((o, i) => el("option", { value: String(i), text: o.back ? `${o.to}(戻す・理由が要る)` : `${o.to}(進める)` })));
  const reason = el("textarea", { maxlength: 200, placeholder: "戻す理由(1〜200字)" });
  const reasonWrap = el("label", { class: "field" }, el("span", { class: "req", text: "戻す理由" }), reason);
  const btn = el("button", { type: "submit", class: "primary", text: "変える" });
  const note = statusLine();
  const sync = () => { reasonWrap.hidden = !opts[Number(sel.value)].back; };
  sel.addEventListener("change", sync);
  sync();
  const form = el("form", {}, el("div", { class: "row" }, sel), reasonWrap, el("div", { class: "actions" }, btn, note), note.errBox);
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const o = opts[Number(sel.value)];
    if (o.back && !reason.value.trim()) {
      note.errBox.textContent = "戻すときは理由を書いてください(1〜200字)。";
      note.errBox.hidden = false;
      reason.focus();
      return;
    }
    try {
      await busy(btn, note, "保存中…", () => api("POST", "/api/cases/" + encodeURIComponent(c.case_no) + "/status",
        { version: c.version, to: o.to, reason: o.back ? reason.value : null }));
      flash(`${stF.label}を「${o.to}」にしました。`);
      route();
    } catch (e) {
      if (e.status === 409) {
        note.errBox.appendChild(el("div", { class: "actions" },
          el("button", { type: "button", text: "読み込みなおす", onclick: () => route() })));
      }
    }
  });
  panel.appendChild(form);
  return panel;
}

const ACTION_LABELS = () => ({
  create: "作成", update: "変更", status: `${F.type("status").label}の変更`, import: "Excel から取り込み",
  held_resolve: "保留から台帳へ",
});

async function auditSection(main, no) {
  const r = await api("GET", "/api/cases/" + encodeURIComponent(no) + "/audit");
  const A = ACTION_LABELS();
  main.appendChild(el("h2", { text: "記録" }));
  main.appendChild(el("p", { class: "muted small", text: "この案件にだれが・いつ・何をしたか。記録は直したり消したりできません。" }));
  if (!r.items.length) { main.appendChild(el("p", { text: "記録はまだありません。" })); return; }
  main.appendChild(el("div", { class: "scroll" }, el("table", {},
    el("thead", {}, el("tr", {}, ["日時", "だれが", "操作", "項目", "前", "後", "理由など"].map((t) => el("th", { text: t })))),
    el("tbody", {}, r.items.slice().reverse().map((a) => {
      const f = a.field ? F.byKey(a.field) : null;
      return el("tr", {}, el("td", { class: "nowrap", text: when(a.at) }),
        el("td", { class: "nowrap", text: a.actor_name || a.actor }), el("td", { class: "nowrap", text: A[a.action] || a.action }),
        el("td", { text: a.label || "" }), el("td", { text: shown(f, a.before) }), el("td", { text: shown(f, a.after) }),
        el("td", { text: a.note || "" }));
    })))));
}

// ---- 新しい案件 ----
function viewNew(main) {
  if (!can("staff")) { main.appendChild(el("p", { text: "今の役割では案件を作れません。" })); return; }
  main.appendChild(el("h1", { text: "新しい案件" }));
  const stF = F.type("status"), owF = F.type("owner");
  const inputs = S.meta.fields.map((f) => {
    if (f.type === "status") return input(f, S.meta.statuses.order[0], { readOnly: !can("lead") });
    if (f.type === "owner") return input(f, can("lead") ? "" : S.me.login, { readOnly: !can("lead") });
    return input(f, "");
  });
  const btn = el("button", { type: "submit", class: "primary", text: "作る" });
  const note = statusLine();
  const form = el("form", { class: "panel" }, inputs.map((i) => i.wrap),
    !can("lead") ? el("p", { class: "muted small", text: `${owF.label}は自分、${stF.label}は「${S.meta.statuses.order[0]}」で作ります。` }) : null,
    el("div", { class: "actions" }, btn, note), note.errBox);
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const values = {};
    for (const i of inputs) if (i.node.value !== "") values[i.f.key] = i.node.value;
    try {
      const r = await busy(btn, note, "保存中…", () => api("POST", "/api/cases", { values }));
      flash("作りました。");
      location.hash = "#/case/" + encodeURIComponent(r.case_no);
    } catch (e) { showProblems(inputs, e); }
  });
  main.appendChild(form);
}

// ---- 今日の確認 ----
async function viewMorning(main) {
  const dueF = F.flag("due"), stF = F.type("status"), owF = F.type("owner");
  const dueL = label(dueF, "日付");
  main.appendChild(el("h1", { text: "今日の確認" }));
  const day = el("input", { type: "date", value: S.morningDay || "" });
  const form = el("form", { class: "row panel sub" }, el("label", {}, "基準日(空なら今日)", day),
    el("button", { type: "submit", class: "primary", text: "表示" }));
  form.addEventListener("submit", (ev) => { ev.preventDefault(); S.morningDay = day.value; route(); });
  main.appendChild(form);
  const m = await api("GET", "/api/morning" + (S.morningDay ? "?today=" + encodeURIComponent(S.morningDay) : ""));
  main.appendChild(el("p", {}, el("strong", { text: `基準日: ${m.today}` }), `(${m.today_given ? "指定した日" : "今日の日付"}で計算)`));
  main.appendChild(el("p", { class: "muted", text:
    `${dueL}を過ぎた ${m.counts.overdue}件 / ${dueL}まで${m.approach_days}日以内 ${m.counts.approaching}件 / ${stF.label}が${m.stale_days}日以上そのまま ${m.counts.stale}件` }));
  const kindText = (i, k) => k === "overdue" ? `${dueL}を${i.days_over}日過ぎ`
    : k === "approaching" ? (i.days_left === 0 ? `${dueL}が今日` : `${dueL}まであと${i.days_left}日`)
      : `${stF.label}が${i.stale_for}日そのまま`;
  if (!m.groups.length) main.appendChild(el("p", { text: "今日、気にかける案件はありません。" }));
  for (const g of m.groups) {
    main.appendChild(el("h2", { text: g.owner ? `${g.display_name}(${g.owner})` : `${owF.label}なし` }));
    main.appendChild(el("div", { class: "scroll" }, el("table", {},
      el("thead", {}, el("tr", {}, ["", dueL, stF.label, "知らせ"].map((t) => el("th", { text: t })))),
      el("tbody", {}, g.items.map((i) => el("tr", {},
        el("td", {}, el("a", { href: "#/case/" + encodeURIComponent(i.case_no), text: i.case_no }), i.title ? " " + i.title : ""),
        el("td", { class: "nowrap", text: i.due || "" }), el("td", { text: i.status }),
        el("td", {}, i.kinds.map((k) => el("span", { class: "tag", text: kindText(i, k) }))))))))) ;
  }
  const btn = el("button", { type: "button", class: "primary", text: "知らせる文の下書きを書く" });
  const note = statusLine();
  const out = el("div", {});
  btn.addEventListener("click", async () => {
    clear(out);
    try {
      const r = await busy(btn, note, "書き出し中…", () => api("POST", "/api/outbox", { today: m.today }));
      out.appendChild(el("div", { class: "panel sub" },
        el("p", {}, el("strong", { text: `下書きを ${r.paths.length}件 書きました(基準日 ${r.today})。` })),
        el("p", { text: "送っていません。このツールはメールやチャットに送りません。読んで、送るのは人です。" }),
        el("ul", { class: "plain" }, r.paths.map((p) => el("li", {}, el("code", { text: p })))),
        r.paths.length ? null : el("p", { class: "muted", text: "載せる案件が無いので、下書きはありません。" })));
    } catch (e) { /* 文は note.errBox に出ている */ }
  });
  main.appendChild(el("div", { class: "panel" },
    el("h2", { text: "知らせる文の下書き" }),
    el("p", { class: "small", text: "上の一覧を、人ごとの文の下書きにしてデータのフォルダ(outbox)に書きます。同じ基準日で書きなおすと、同じ名前に上書きします。" }),
    el("div", { class: "actions" }, btn, note), note.errBox, out));
}

// ---- 集計 ----
async function viewSummary(main) {
  const s = await api("GET", "/api/summary");
  const stF = F.type("status"), owF = F.type("owner"), amF = F.flag("amount");
  const mF = S.meta.fields.find((f) => f.key === (S.meta.month_field || "")) || null;
  const amL = label(amF, "合計");
  main.appendChild(el("h1", { text: "集計" }));
  main.appendChild(el("p", {}, el("strong", { text: `合計: ${s.total.count}件 ${yen(s.total.amount)}` })));
  main.appendChild(el("p", { class: "muted small", text: `${amL}が空の案件は、件数にだけ数えます。` }));
  const block = (title, rows, nameOf) => {
    main.appendChild(el("h2", { text: `${title}別` }));
    main.appendChild(el("div", { class: "scroll" }, el("table", { class: "narrow" },
      el("thead", {}, el("tr", {}, el("th", { text: title }), el("th", { class: "num", text: "件数" }), el("th", { class: "num", text: `${amL}の合計` }))),
      el("tbody", {}, rows.map((e) => el("tr", {}, el("td", { text: nameOf(e) }),
        el("td", { class: "num", text: String(e.count) }), el("td", { class: "num", text: yen(e.amount) })))))));
  };
  block(stF.label, s.by_status, (e) => e.key);
  block(owF.label, s.by_owner, (e) => e.display_name || e.key || `${owF.label}なし`);
  if (s.by_month && s.by_month.length) block(mF ? mF.label : "月", s.by_month, (e) => e.key);

  const btn = el("button", { type: "button", class: "primary", text: "Excel に書き出す" });
  const note = statusLine();
  btn.addEventListener("click", async () => {
    try {
      const res = await busy(btn, note, "書き出し中…", () => api("POST", "/api/export", {}, true));
      const blob = await res.blob();
      const m = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "");
      const a = el("a", { href: URL.createObjectURL(blob), download: m ? m[1] : "case-board.xlsx" });
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
      flash("書き出しました。ブラウザのダウンロードを見てください(データのフォルダの exports にも残ります)。");
    } catch (e) { /* 文は note.errBox に出ている */ }
  });
  main.appendChild(el("div", { class: "panel" }, el("h2", { text: "Excel に書き出す" }),
    el("p", { class: "small", text: "一覧・集計・出力の情報の3つのシートを作ります。" }),
    el("div", { class: "actions" }, btn, note), note.errBox));
}

// ---- 保留 ----
const KIND_LABELS = { invalid: "読めない値がある", duplicate_in_file: "ファイルの中で同じものが重なっている", differs: "台帳にあるものと食い違う" };

async function viewHeld(main) {
  main.appendChild(el("h1", { text: "保留" }));
  main.appendChild(el("div", { class: "panel sub" },
    el("p", { text: "Excel の取り込みで台帳に入れなかった行です。読めない値・ファイルの中での重なり・台帳との食い違いがあると、古い Excel で台帳を上書きしないよう、ここに回します。" }),
    el("p", { text: "取り込みは画面からはできません。端末で case-board import を使います(まとめ役以上)。" }),
    el("p", { class: "small", text: can("lead") ? "直して台帳に入れるか、捨てます。どちらも記録に残ります。台帳と食い違う行は、台帳の案件を画面で直してから捨ててください。"
      : "直す・捨てるのはまとめ役以上です。" })));
  const r = await api("GET", "/api/held");
  if (!r.items.length) { main.appendChild(el("p", { text: "片づいていない保留はありません。" })); return; }
  main.appendChild(el("p", { class: "muted", text: `${r.items.length}件` }));
  for (const h of r.items) {
    const panel = el("div", { class: "panel" },
      el("h2", { text: `取り込み import-${String(h.import_id).padStart(5, "0")} の ${h.row_no}行目` }),
      el("p", {}, el("span", { class: "tag", text: KIND_LABELS[h.kind] || h.kind })),
      el("ul", { class: "plain" }, h.reasons.map((t) => el("li", { text: t }))));
    if (!can("lead")) {
      const dl = el("dl", { class: "kv" });
      for (const f of S.meta.fields) if (h.values[f.key]) dl.append(el("dt", { text: f.label }), el("dd", { text: h.values[f.key] }));
      panel.appendChild(dl);
      main.appendChild(panel);
      continue;
    }
    // h.values は項目の key ごとの、Excel に書かれていたままの文字
    const vals = h.values || {};
    const inputs = S.meta.fields.map((f) => input(f, vals[f.key] || ""));
    const btn = el("button", { type: "submit", class: "primary", text: "直して台帳に入れる" });
    const note = statusLine();
    const form = el("form", {}, el("h3", { text: "直して台帳に入れる" }), inputs.map((i) => i.wrap),
      el("div", { class: "actions" }, btn, note), note.errBox);
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const values = {};
      for (const i of inputs) if (i.node.value !== "") values[i.f.key] = i.node.value;
      try {
        const c = await busy(btn, note, "保存中…", () => api("POST", `/api/held/${h.id}/resolve`, { values }));
        flash(`台帳に入れました(${c.case_no})。`);
        route();
      } catch (e) { showProblems(inputs, e); }
    });
    const reason = el("input", { type: "text", maxlength: 200, placeholder: "捨てる理由(任意)" });
    const dBtn = el("button", { type: "button", text: "捨てる" });
    const dNote = statusLine();
    dBtn.addEventListener("click", async () => {
      if (!window.confirm(`${h.row_no}行目の保留を捨てます。台帳には入りません(記録には残ります)。よいですか。`)) return;
      try {
        await busy(dBtn, dNote, "保存中…", () => api("POST", `/api/held/${h.id}/discard`, { reason: reason.value }));
        flash("捨てました。");
        route();
      } catch (e) { /* 文は dNote.errBox に出ている */ }
    });
    const details = el("details", {}, el("summary", { text: "直す・捨てる" }), form,
      el("h3", { text: "捨てる" }), el("div", { class: "row" }, el("label", {}, "理由", reason), dBtn, dNote), dNote.errBox);
    panel.appendChild(details);
    main.appendChild(panel);
  }
}

// ---- 利用者(管理者) ----
async function viewUsers(main) {
  main.appendChild(el("h1", { text: "利用者" }));
  if (!can("admin")) { main.appendChild(el("p", { text: "利用者の管理は管理者だけです。" })); return; }
  const r = await api("GET", "/api/users");
  const roleSel = (v) => {
    const s = el("select", { "aria-label": "役割" }, S.meta.roles.map((x) => el("option", { value: x.key, text: x.label })));
    s.value = v;
    return s;
  };
  const rows = r.items.map((u) => {
    const sel = roleSel(u.role);
    const note = statusLine();
    const roleBtn = el("button", { type: "button", text: "役割を変える" });
    roleBtn.addEventListener("click", async () => {
      try {
        await busy(roleBtn, note, "保存中…", () => api("POST", `/api/users/${encodeURIComponent(u.login)}/role`, { role: sel.value }));
        flash(`${u.login} の役割を変えました。`);
        route();
      } catch (e) { /* 文は note.errBox */ }
    });
    const offBtn = el("button", { type: "button", text: "止める", disabled: !u.active });
    offBtn.addEventListener("click", async () => {
      if (!window.confirm(`${u.display_name}(${u.login})を止めます。ログイン中の画面も切れます。よいですか。`)) return;
      try {
        await busy(offBtn, note, "保存中…", () => api("POST", `/api/users/${encodeURIComponent(u.login)}/disable`, {}));
        flash(`${u.login} を止めました。`);
        route();
      } catch (e) { /* 文は note.errBox */ }
    });
    const pw = el("input", { type: "password", autocomplete: "new-password", placeholder: "新しいパスワード(12文字以上)", "aria-label": "新しいパスワード" });
    const pwBtn = el("button", { type: "button", text: "パスワードを再設定" });
    pwBtn.addEventListener("click", async () => {
      try {
        await busy(pwBtn, note, "保存中…", () => api("POST", `/api/users/${encodeURIComponent(u.login)}/reset`, { password: pw.value }));
        pw.value = "";
        flash(`${u.login} のパスワードを再設定しました。本人に別の手段で伝えてください。`);
      } catch (e) { /* 文は note.errBox */ }
    });
    return el("tr", {}, el("td", { text: u.login }), el("td", { text: u.display_name }),
      el("td", { text: u.active ? (u.locked_until ? `使える(${u.locked_until} まで締め出し)` : "使える") : "止めた" }),
      el("td", {}, el("div", { class: "row" }, sel, roleBtn, offBtn), el("div", { class: "row" }, pw, pwBtn), note, note.errBox));
  });
  main.appendChild(el("div", { class: "scroll" }, el("table", {},
    el("thead", {}, el("tr", {}, ["ログイン名", "表示名", "使えるか", "操作"].map((t) => el("th", { text: t })))),
    el("tbody", {}, rows))));

  const login = el("input", { type: "text", autocapitalize: "off", placeholder: "例: sato" });
  const name = el("input", { type: "text", maxlength: 40 });
  const role = roleSel("staff");
  const pw = el("input", { type: "password", autocomplete: "new-password" });
  const btn = el("button", { type: "submit", class: "primary", text: "足す" });
  const note = statusLine();
  const form = el("form", { class: "panel" }, el("h2", { text: "利用者を足す" }),
    el("label", { class: "field" }, el("span", { class: "req", text: "ログイン名(英小文字・数字・. _ -)" }), login),
    el("label", { class: "field" }, el("span", { class: "req", text: "表示名" }), name),
    el("label", { class: "field" }, el("span", { class: "req", text: "役割" }), role),
    el("label", { class: "field" }, el("span", { class: "req", text: "最初のパスワード(12文字以上)" }), pw),
    el("div", { class: "actions" }, btn, note), note.errBox);
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      await busy(btn, note, "保存中…", () => api("POST", "/api/users", { login: login.value, display_name: name.value, role: role.value, password: pw.value }));
      flash(`${login.value} を足しました。`);
      route();
    } catch (e) { /* 文は note.errBox。入力は残す */ }
  });
  main.appendChild(form);
}

// ---- 始まり ----
async function start() {
  window.addEventListener("hashchange", route);
  try {
    const r = await api("GET", "/api/me");
    S.me = r.user;
    S.csrf = r.csrf;
    await loadMeta();
    route();
  } catch (e) {
    if (e.status === 401) showLogin();
    else {
      clear($("main")).appendChild(el("div", { class: "err", role: "alert", text: e.message }));
    }
  }
}
document.addEventListener("DOMContentLoaded", start);
