// Explorer: search, filters, sorting and paging over data/explore/tenders.json; lots and bids load per year on demand.
// Everything from the data files is untrusted text: it is only ever put into the page with textContent.
(function () {
  "use strict";
  var A = window.APW, state = A.state, t = A.t;
  var PAGE = 50, MASKED = "[individual entrepreneur]", MASKED_UNNAMED = "[participant without a legal form]";   // apw.privacy
  var STATUS_ORDER = ["Published", "End bid", "Live", "Accept rating", "Before accept correction", "Accept correction rating", "Award", "Finished", "Failed", "Canceled"];   // the portal's own order
  var DONE = "__done", DONE_STATUSES = { "Finished": 1, "Award": 1 };   // the default view: completed tenders only
  var COLS = ["code", "title", "buyer", "type", "status", "published", "n_lots", "sum_estimate", "n_lots_one_valid_bid"];
  var TEXT = { code: true, title: true, buyer: true, type: true, status: true };
  var C = null, N = 0, hay = [], years = [], loading = false, index = null, shards = {};
  var view = { q: "", year: "", type: "", status: DONE, sort: "published", dir: -1, page: 0, idx: [] };
  var collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
  var $ = function (id) { return document.getElementById(id); };
  window.__explore = { fetchMs: null, readyMs: null };

  function num(v, digits) { return Number(v).toLocaleString(A.LOCALE[state.lang], { maximumFractionDigits: digits }); }
  function h(tag, cls, text) { var e = document.createElement(tag); if (cls) { e.className = cls; } if (text != null) { e.textContent = text; } return e; }
  function clear(n) { while (n.firstChild) { n.removeChild(n.firstChild); } }
  function typeLabel(v) { return v == null ? "" : (state.strings["x.type." + v] || v); }
  function statusLabel(v) { return v == null ? "" : (state.strings["x.status." + v] || v); }   // a status without a portal word stays as published

  // ---------- data
  function decode(doc) {
    var d = doc.data, dict = { buyer: doc.buyers, title: doc.titles, type: doc.types, status: doc.statuses, currency: doc.currencies };
    C = {};
    doc.columns.forEach(function (c) { C[c] = dict[c] ? d[c].map(function (i) { return i == null ? null : dict[c][i]; }) : d[c]; });
    N = doc.n;
    hay = new Array(N);
    var ys = {};
    for (var i = 0; i < N; i++) {
      hay[i] = ((C.code[i] || "") + " " + (C.title[i] || "") + " " + (C.buyer[i] || "")).toLowerCase();
      if (C.published[i]) { ys[C.published[i].slice(0, 4)] = 1; }
    }
    years = Object.keys(ys).sort().reverse();
  }

  function cmpFor(col, dir) {
    var arr = C[col], text = !!TEXT[col];
    return function (a, b) {
      var x = arr[a], y = arr[b];
      if (x == null || y == null) { return x == y ? a - b : (x == null ? 1 : -1); }   // empty values last, whatever the direction
      var r = text ? collator.compare(x, y) : (x < y ? -1 : x > y ? 1 : 0);
      return r ? r * dir : a - b;
    };
  }
  function compute() {
    var terms = view.q.toLowerCase().split(/\s+/).filter(Boolean), idx = [];
    for (var i = 0; i < N; i++) {
      if (view.year && !(C.published[i] && C.published[i].slice(0, 4) === view.year)) { continue; }
      if (view.type && C.type[i] !== view.type) { continue; }
      if (view.status === DONE) { if (!DONE_STATUSES[C.status[i]]) { continue; } }
      else if (view.status && C.status[i] !== view.status) { continue; }
      var ok = true;
      for (var k = 0; k < terms.length; k++) { if (hay[i].indexOf(terms[k]) < 0) { ok = false; break; } }
      if (ok) { idx.push(i); }
    }
    idx.sort(cmpFor(view.sort, view.dir));
    view.idx = idx;
    var pages = Math.max(1, Math.ceil(idx.length / PAGE));
    if (view.page >= pages) { view.page = pages - 1; }
  }

  // ---------- controls
  function fillSelect(sel, values, label, current, first) {
    clear(sel);
    (first || [["", t("x.all")]]).forEach(function (f) { var o = h("option", null, f[1]); o.value = f[0]; sel.appendChild(o); });
    values.forEach(function (v) { var o = h("option", null, label(v)); o.value = v; sel.appendChild(o); });
    sel.value = current;
  }
  function rank(v) { var k = STATUS_ORDER.indexOf(v); return k < 0 ? 99 : k; }
  function controls() {
    fillSelect($("f-year"), years, String, view.year);
    var uniq = function (col) { var s = {}; C[col].forEach(function (v) { if (v != null) { s[v] = 1; } }); return Object.keys(s).sort(); };
    fillSelect($("f-type"), uniq("type"), typeLabel, view.type);
    fillSelect($("f-status"), uniq("status").sort(function (a, b) { return rank(a) - rank(b) || collator.compare(a, b); }), statusLabel, view.status, [[DONE, t("x.status.done")], ["", t("x.status.all")]]);
    $("status-note").hidden = view.status !== DONE;
    var s = $("f-sort"); clear(s);
    COLS.forEach(function (c) { var o = h("option", null, t("x.th." + c)); o.value = c; s.appendChild(o); });
    s.value = view.sort;
    $("f-dir").textContent = view.dir < 0 ? "↓" : "↑";
    Array.prototype.forEach.call(document.querySelectorAll("#ex thead th"), function (th) {
      var on = th.getAttribute("data-col") === view.sort;
      if (on) { th.setAttribute("aria-sort", view.dir < 0 ? "descending" : "ascending"); } else { th.removeAttribute("aria-sort"); }
    });
  }

  // ---------- table
  function cell(row, col, text, cls) {
    var td = h("td", cls, text); td.setAttribute("data-label", t("x.th." + col)); row.appendChild(td); return td;
  }
  function estimate(i) {
    if (C.sum_estimate[i] != null) { return num(C.sum_estimate[i], 2) + (C.currency[i] ? " " + C.currency[i] : ""); }
    return C.currency[i] === "mixed" ? t("x.mixed") : "—";
  }
  function draw() {
    var body = document.querySelector("#ex tbody"), from = view.page * PAGE, pages = Math.max(1, Math.ceil(view.idx.length / PAGE));
    clear(body);
    view.idx.slice(from, from + PAGE).forEach(function (i) {
      var tr = h("tr", "row"); tr.setAttribute("data-i", i);
      var td = cell(tr, "code", null), b = h("button", "toggle", C.code[i] || "—");
      b.type = "button"; b.setAttribute("aria-expanded", "false"); b.setAttribute("title", t("x.open")); td.appendChild(b);
      cell(tr, "title", C.title[i] || "—"); cell(tr, "buyer", C.buyer[i] || "—"); cell(tr, "type", typeLabel(C.type[i]) || "—");
      cell(tr, "status", statusLabel(C.status[i]) || "—"); cell(tr, "published", C.published[i] || "—");
      cell(tr, "n_lots", num(C.n_lots[i], 0), "nr"); cell(tr, "sum_estimate", estimate(i), "nr"); cell(tr, "n_lots_one_valid_bid", num(C.n_lots_one_valid_bid[i], 0), "nr");
      body.appendChild(tr);
    });
    if (!view.idx.length) {
      var tr = h("tr"), td = h("td", "empty", t("x.empty")); td.colSpan = 9; tr.appendChild(td); body.appendChild(tr);
    }
    $("count").textContent = t("x.count", { n: view.idx.length });
    $("pageinfo").textContent = t("x.page", { p: view.page + 1, total: pages });
    $("prev").disabled = view.page === 0; $("next").disabled = view.page >= pages - 1;
  }
  function refresh(resetPage) { if (resetPage) { view.page = 0; } compute(); controls(); draw(); }

  // ---------- details: lots and bids of one tender, from the year shard
  // shards.json lists [first tid, last tid, file] ascending; a tender is in the file whose range holds its tid (none: it has no lots)
  function shardFile(tid) {
    var lo = 0, hi = index.length - 1;
    while (lo <= hi) {
      var mid = (lo + hi) >> 1, r = index[mid];
      if (tid < r[0]) { hi = mid - 1; } else if (tid > r[1]) { lo = mid + 1; } else { return r[2]; }
    }
    return null;
  }
  function loadShard(tid) {
    if (!index) { return Promise.reject(new Error("shards.json")); }
    var file = shardFile(tid);
    if (!file) { return Promise.resolve({ tenders: {}, names: [], currencies: [] }); }
    if (!shards[file]) {
      shards[file] = A.loadJSON("data/explore/" + file).catch(function (e) { delete shards[file]; throw e; });
    }
    return shards[file];
  }
  function bidsTable(lot, shard) {
    var wrap = h("div", "tablewrap-in"), tb = h("table", "bids"), head = h("tr");
    ["place", "participant", "value", "vat", "price", "status"].forEach(function (c, k) { head.appendChild(h("th", k >= 2 && k <= 4 ? "nr" : "", t("x.d." + c))); });
    var th = h("thead"); th.appendChild(head); tb.appendChild(th);
    var body = h("tbody");
    lot[5].forEach(function (b) {   // [name index, place, value, vat %, price, rejected]
      var tr = h("tr"), name = b[0] == null ? "—" : shard.names[b[0]];
      [["place", "", b[1] == null ? "—" : String(b[1])],
       ["participant", "", name === MASKED ? t("x.d.ie") : name === MASKED_UNNAMED ? t("x.d.no_form") : name],
       ["value", "nr", b[2] == null ? "—" : num(b[2], 2)],
       ["vat", "nr", b[3] == null ? "—" : num(b[3], 2) + "%"],
       ["price", "nr", b[4] == null ? "—" : num(b[4], 2)],
       ["status", b[5] ? "rej" : "", b[5] ? t("x.d.rejected") : t("x.d.accepted")]].forEach(function (c) {
        var td = h("td", c[1], c[2]); td.setAttribute("data-label", t("x.d." + c[0])); tr.appendChild(td);   // the label shows on narrow screens
      });
      body.appendChild(tr);
    });
    tb.appendChild(body); wrap.appendChild(tb); return wrap;
  }
  function detail(cellNode, i, shard) {
    clear(cellNode);
    var lots = shard.tenders[String(C.tid[i])] || [];
    if (!lots.length) { cellNode.appendChild(h("p", "note", t("x.d.no_lots"))); }
    lots.forEach(function (lot) {   // [lot no, title, cpv, estimate, currency index, bids]
      var box = h("div", "lot"), cur = lot[4] == null ? "" : shard.currencies[lot[4]];
      box.appendChild(h("h4", "", t("x.d.lot", { n: lot[0] }) + (lot[1] ? ": " + lot[1] : "")));
      if (lot[3] != null) { box.appendChild(h("p", "est", t("x.d.estimate", { v: num(lot[3], 2), cur: cur }))); }
      box.appendChild(lot[5].length ? bidsTable(lot, shard) : h("p", "note", t("x.d.no_bids")));
      cellNode.appendChild(box);
    });
    var a = h("a", "portal", t("x.d.portal"));
    a.href = "https://eauction.armeps.am/" + state.lang + "/public/tender_details/by_title/1/tid/" + encodeURIComponent(C.tid[i]) + "/";
    a.target = "_blank"; a.rel = "noopener noreferrer"; cellNode.appendChild(a);
  }
  function toggle(tr) {
    var i = Number(tr.getAttribute("data-i")), next = tr.nextSibling, btn = tr.querySelector(".toggle");
    if (next && next.className === "detail") {
      next.parentNode.removeChild(next); tr.classList.remove("open"); btn.setAttribute("aria-expanded", "false"); btn.setAttribute("title", t("x.open")); return;
    }
    var d = h("tr", "detail"), td = h("td", "", t("x.loading")); td.colSpan = 9; d.appendChild(td);
    tr.parentNode.insertBefore(d, tr.nextSibling); tr.classList.add("open"); btn.setAttribute("aria-expanded", "true"); btn.setAttribute("title", t("x.close"));
    loadShard(C.tid[i]).then(function (shard) { detail(td, i, shard); })
      .catch(function (e) { td.textContent = t("x.shard_error", { error: e.message }); });
  }

  // ---------- wiring
  var timer = null;
  function wire() {
    $("q").addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(function () { view.q = $("q").value; refresh(true); }, 150); });
    [["f-year", "year"], ["f-type", "type"], ["f-status", "status"]].forEach(function (p) {
      $(p[0]).addEventListener("change", function () { view[p[1]] = this.value; refresh(true); });
    });
    $("f-sort").addEventListener("change", function () { view.sort = this.value; refresh(true); });
    $("f-dir").addEventListener("click", function () { view.dir = -view.dir; refresh(true); });
    Array.prototype.forEach.call(document.querySelectorAll("#ex thead button"), function (b) {
      b.addEventListener("click", function () {
        var c = b.getAttribute("data-sort");
        if (view.sort === c) { view.dir = -view.dir; } else { view.sort = c; view.dir = TEXT[c] ? 1 : -1; }
        refresh(true);
      });
    });
    $("prev").addEventListener("click", function () { view.page = Math.max(0, view.page - 1); refresh(false); $("count").scrollIntoView(); });
    $("next").addEventListener("click", function () { view.page += 1; refresh(false); $("count").scrollIntoView(); });
    document.querySelector("#ex tbody").addEventListener("click", function (e) {
      if (e.target.closest("a")) { return; }
      var tr = e.target.closest("tr.row"); if (tr) { toggle(tr); }
    });
  }
  function noData() {
    $("no-data").hidden = false;
    Array.prototype.forEach.call(document.querySelectorAll(".controls, #ex, .pager, #count"), function (n) { n.hidden = true; });
  }
  var wired = false;
  function render() {
    if (C) { controls(); draw(); return; }
    if (loading) { return; }
    loading = true;
    $("count").textContent = t("x.loading");
    var t0 = performance.now();
    A.loadJSON("data/explore/shards.json").then(function (doc) { index = doc.shards; }, function () { index = null; });
    A.loadJSON("data/explore/tenders.json").then(function (doc) {
      window.__explore.fetchMs = Math.round(performance.now() - t0);
      decode(doc); if (!wired) { wire(); wired = true; }
      refresh(true);
      window.__explore.readyMs = Math.round(performance.now() - t0);
    }).catch(noData);
  }
  A.start({ data: ["summary"], render: render });
})();
