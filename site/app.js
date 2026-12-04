// Armenia Procurement Watch: no frameworks, no build. Texts live in i18n/<lang>.json, numbers in data/*.json; charts are drawn as SVG.
(function () {
  "use strict";
  var FILES = ["summary", "by_year", "by_type", "price_drop", "implausible", "completeness", "release"];
  var LANGS = ["en", "hy", "ru"];
  var LOCALE = { en: "en-US", hy: "hy-AM", ru: "ru-RU" };
  var COL = { single: "#b5472f", elim: "#e0a458", comp: "#2f6f8f" };
  var NS = "http://www.w3.org/2000/svg";
  var BIN_LABELS = ["0–1%", "1–5%", "5–10%", "10–20%", "20–30%", "30–50%", "50%+"];
  var state = { data: null, strings: {}, lang: "en", config: { default_language: "en", hy_machine_translation_note: true } };

  // ---------- helpers
  function store(op, key, val) { try { return op === "get" ? window.localStorage.getItem(key) : window.localStorage.setItem(key, val); } catch (e) { return null; } }
  function nf(v, d) { return Number(v).toLocaleString(LOCALE[state.lang], { minimumFractionDigits: d, maximumFractionDigits: d }); }
  var FMT = {
    int: function (v) { return nf(v, 0); },
    pct1: function (v) { return nf(v, 1) + "%"; },
    date: function (v) {
      var d = new Date(v + "T00:00:00Z");
      return isNaN(d) ? v : d.toLocaleDateString(LOCALE[state.lang], { year: "numeric", month: "long", day: "numeric", timeZone: "UTC" });
    }
  };
  function lookup(path, params) {
    if (params && Object.prototype.hasOwnProperty.call(params, path)) { return params[path]; }
    var p = path.split("."), v = state.data[p[0]];
    for (var i = 1; v != null && i < p.length; i++) { v = v[p[i]]; }
    return v;
  }
  // plural word for a number: strings "plural.<base>.<category>", category from Intl.PluralRules (ru: one/few/many, hy and en: one/other)
  function plural(base, n) {
    var cat = new Intl.PluralRules(LOCALE[state.lang]).select(Number(n)), s = state.strings;
    var w = s["plural." + base + "." + cat];
    return w != null ? w : (s["plural." + base + ".other"] || "");
  }
  function fill(str, params) {
    return str.replace(/\{([^}|]+)(?:\|([\w:]+))?\}/g, function (m, path, f) {
      var v = lookup(path, params);
      if (v == null) { return m; }
      if (!f) { return String(v); }
      return f.indexOf("plural:") === 0 ? plural(f.slice(7), v) : FMT[f](v);
    });
  }
  function t(key, params) { var s = state.strings[key]; return s == null ? key : fill(s, params); }
  function el(name, attrs, text) {
    var e = document.createElementNS(NS, name);
    for (var k in attrs) { e.setAttribute(k, attrs[k]); }
    if (text !== undefined) { e.textContent = text; }
    return e;
  }
  function niceMax(v, step) { return Math.max(step, Math.ceil(v / step) * step); }
  function clear(id) { var n = document.getElementById(id); while (n.firstChild) { n.removeChild(n.firstChild); } return n; }
  function width(node) { return Math.max(300, Math.floor(node.clientWidth - 20)); }

  // legend that wraps to several lines; returns the y below it
  function legend(root, items, W, x0, y0) {
    var x = x0, y = y0;
    items.forEach(function (it) {
      var w = it[0].length * 7.6 + 34;
      if (x + w > W && x > x0) { x = x0; y += 20; }
      root.appendChild(el("rect", { x: x, y: y - 11, width: 13, height: 13, fill: it[1], rx: 2 }));
      root.appendChild(el("text", { x: x + 19, y: y, "font-size": 13 }, it[0]));
      x += w;
    });
    return y + 14;
  }
  function axisY(root, max, step, x0, x1, y0, h) {
    for (var v = 0; v <= max; v += step) {
      var y = y0 + h - (v / max) * h;
      root.appendChild(el("line", { x1: x0, x2: x1, y1: y, y2: y, stroke: "#e4e4dc" }));
      root.appendChild(el("text", { x: x0 - 6, y: y + 4, "text-anchor": "end", "font-size": 11, "class": "muted" }, v + "%"));
    }
  }
  function svg(W, H) { return el("svg", { viewBox: "0 0 " + W + " " + H, width: W, height: H }); }

  // ---------- charts
  function chartYear() {
    var d = state.data.by_year, rows = d.rows, box = clear("chart-year"), W = width(box), L = 38, R = 6;
    var s = svg(W, 100), max = niceMax(Math.max.apply(null, rows.map(function (r) { return r.one_valid_bid_pct; })), 10);
    var T = legend(s, [[t("chart.single"), COL.single], [t("chart.elim"), COL.elim]], W, L, 16) + 20, ph = 220, B = 46, H = T + ph + B;
    s.setAttribute("viewBox", "0 0 " + W + " " + H); s.setAttribute("height", H);
    axisY(s, max, 10, L, W - R, T, ph);
    var slot = (W - L - R) / rows.length, bw = Math.min(70, slot * 0.7), yb = T + ph, narrow = slot < 90;
    rows.forEach(function (r, i) {
      var x = L + i * slot + (slot - bw) / 2, h1 = r.single_bid_pct / max * ph, h2 = r.eliminated_to_one_pct / max * ph;
      s.appendChild(el("rect", { x: x, y: yb - h1, width: bw, height: h1, fill: COL.single }));
      s.appendChild(el("rect", { x: x, y: yb - h1 - h2, width: bw, height: h2, fill: COL.elim }));
      if (h1 > 16) { s.appendChild(el("text", { x: x + bw / 2, y: yb - h1 / 2 + 4, "text-anchor": "middle", "font-size": 11, style: "fill:#fff" }, nf(r.single_bid_pct, 1))); }
      if (h2 > 16) { s.appendChild(el("text", { x: x + bw / 2, y: yb - h1 - h2 / 2 + 4, "text-anchor": "middle", "font-size": 11 }, nf(r.eliminated_to_one_pct, 1))); }
      s.appendChild(el("text", { x: x + bw / 2, y: yb - h1 - h2 - 5, "text-anchor": "middle", "font-size": 12, "font-weight": 600 }, nf(r.one_valid_bid_pct, 1) + "%"));
      var star = d.possibly_incomplete_years.indexOf(r.year) >= 0 ? "*" : "";
      s.appendChild(el("text", { x: x + bw / 2, y: yb + 17, "text-anchor": "middle", "font-size": 13 }, r.year + star));
      s.appendChild(el("text", { x: x + bw / 2, y: yb + 33, "text-anchor": "middle", "font-size": 10.5, "class": "muted" }, narrow ? nf(r.lots, 0) : t("chart.lots", { n: r.lots })));
    });
    box.appendChild(s);
    var inc = d.possibly_incomplete_years;
    document.getElementById("note-year-incomplete").textContent = inc.length ? t("s1.incomplete", { years: inc.join(", ") }) : "";
    var hid = d.not_shown_too_few_lots;
    document.getElementById("note-year").textContent = hid.length ? t("s1.hidden", {
      min: d.min_lots_per_row, years: hid.map(function (r) { return r.year; }).join(", "),
      lots: hid.reduce(function (a, r) { return a + r.lots; }, 0) }) : "";
  }

  // horizontal stacked bars by type: label above the bar, so long names never collide
  function chartType() {
    var rows = state.data.by_type.rows, box = clear("chart-type"), W = width(box), L = 6, R = 58, rowH = 64;
    var s = svg(W, 100), max = niceMax(Math.max.apply(null, rows.map(function (r) { return r.one_valid_bid_pct; })), 10);
    var T = legend(s, [[t("chart.single"), COL.single], [t("chart.elim"), COL.elim]], W, L, 16) + 8, H = T + rows.length * rowH + 4, pw = W - L - R;
    s.setAttribute("viewBox", "0 0 " + W + " " + H); s.setAttribute("height", H);
    rows.forEach(function (r, i) {
      var y = T + i * rowH, w1 = r.single_bid_pct / max * pw, w2 = r.eliminated_to_one_pct / max * pw;
      s.appendChild(el("text", { x: L, y: y + 14, "font-size": 14, "font-weight": 600 }, t("type." + r.type)));
      s.appendChild(el("text", { x: W - 4, y: y + 14, "text-anchor": "end", "font-size": 11, "class": "muted" }, t("chart.lots", { n: r.lots })));
      s.appendChild(el("rect", { x: L, y: y + 22, width: w1, height: 30, fill: COL.single }));
      s.appendChild(el("rect", { x: L + w1, y: y + 22, width: w2, height: 30, fill: COL.elim }));
      s.appendChild(el("text", { x: L + 6, y: y + 42, "font-size": 12, style: "fill:#fff" }, nf(r.single_bid_pct, 1)));
      if (w2 > 34) { s.appendChild(el("text", { x: L + w1 + 6, y: y + 42, "font-size": 12 }, nf(r.eliminated_to_one_pct, 1))); }
      s.appendChild(el("text", { x: L + w1 + w2 + 6, y: y + 42, "font-size": 13, "font-weight": 600 }, nf(r.one_valid_bid_pct, 1) + "%"));
    });
    box.appendChild(s);
  }

  function chartDrop() {
    var d = state.data.price_drop, box = clear("chart-drop"), W = width(box), L = 38, R = 6, n = d.bins.length, ph = 220, B = 50;
    var s = svg(W, 100), max = niceMax(Math.max.apply(null, d.single_bid.pct.concat(d.competitive.pct)), 10);
    var T = legend(s, [[t("chart.one_bid"), COL.single], [t("chart.competitive"), COL.comp]], W, L, 16) + 14, H = T + ph + B;
    s.setAttribute("viewBox", "0 0 " + W + " " + H); s.setAttribute("height", H);
    axisY(s, max, 10, L, W - R, T, ph);
    var slot = (W - L - R) / n, bw = Math.min(28, slot * 0.4), yb = T + ph;
    BIN_LABELS.forEach(function (label, i) {
      [["single_bid", COL.single, -bw - 1], ["competitive", COL.comp, 1]].forEach(function (g) {
        var v = d[g[0]].pct[i], h = v / max * ph, x = L + i * slot + slot / 2 + g[2];
        s.appendChild(el("rect", { x: x, y: yb - h, width: bw, height: h, fill: g[1] }));
        s.appendChild(el("text", { x: x + bw / 2, y: yb - h - 4, "text-anchor": "middle", "font-size": 10.5 }, v >= 0.5 ? nf(v, 0) : (v > 0 ? "<1" : "")));
      });
      s.appendChild(el("text", { x: L + i * slot + slot / 2, y: yb + 16, "text-anchor": "middle", "font-size": slot < 46 ? 10 : 12 }, label));
    });
    s.appendChild(el("text", { x: W / 2, y: H - 6, "text-anchor": "middle", "font-size": 11, "class": "muted" }, t("s3.axis")));
    box.appendChild(s);
  }

  function chartImpl() {
    var d = state.data.implausible.by_year, rows = d.rows, box = clear("chart-impl"), W = width(box), L = 38, R = 6, ph = 200, B = 46;
    var s = svg(W, 100), max = niceMax(Math.max.apply(null, rows.map(function (r) { return r.pct; })), 10);
    var T = legend(s, [[t("chart.tenders_with"), COL.single]], W, L, 16) + 18, H = T + ph + B;
    s.setAttribute("viewBox", "0 0 " + W + " " + H); s.setAttribute("height", H);
    axisY(s, max, 10, L, W - R, T, ph);
    var slot = (W - L - R) / rows.length, bw = Math.min(60, slot * 0.7), yb = T + ph, narrow = slot < 90, inc = state.data.by_year.possibly_incomplete_years;
    rows.forEach(function (r, i) {
      var x = L + i * slot + (slot - bw) / 2, h = r.pct / max * ph;
      s.appendChild(el("rect", { x: x, y: yb - h, width: bw, height: h, fill: COL.single }));
      s.appendChild(el("text", { x: x + bw / 2, y: yb - h - 5, "text-anchor": "middle", "font-size": 12, "font-weight": 600 }, nf(r.pct, 1) + "%"));
      s.appendChild(el("text", { x: x + bw / 2, y: yb + 17, "text-anchor": "middle", "font-size": 13 }, r.year + (inc.indexOf(r.year) >= 0 ? "*" : "")));
      s.appendChild(el("text", { x: x + bw / 2, y: yb + 33, "text-anchor": "middle", "font-size": 10.5, "class": "muted" }, narrow ? nf(r.tenders, 0) : nf(r.tenders, 0)));
    });
    box.appendChild(s);
  }

  function completeness() {
    var c = state.data.completeness, body = document.querySelector("#tbl-comp tbody");
    while (body.firstChild) { body.removeChild(body.firstChild); }
    [["m.tenders", c.tenders], ["m.lots", c.lots]].forEach(function (r) {
      var tr = document.createElement("tr"), d = r[1].difference;
      [t(r[0]), nf(r[1].ours, 0), nf(r[1].theirs, 0), (d > 0 ? "+" : "") + nf(d, 0)].forEach(function (x) {
        var td = document.createElement("td"); td.textContent = x; tr.appendChild(td);
      });
      body.appendChild(tr);
    });
    var h = c.hypothesis, txt = "";
    if (h) {
      txt = t("m.comp_note1", { statuses: h.left_out_statuses.join(", "), left_out: h.tenders_left_out, without: h.ours_without_them,
        diff: Math.abs(h.difference_vs_site), fewer_more: t(h.difference_vs_site < 0 ? "m.fewer" : "m.more") }) + " ";
    }
    document.getElementById("note-comp").textContent = txt + t("m.comp_note2", { lots_pct: c.lots.ours_pct_of_theirs });
  }

  // ---------- texts
  function applyTexts() {
    document.documentElement.lang = state.lang;
    document.title = t("meta.title");
    var meta = document.querySelector('meta[name="description"]'); if (meta) { meta.setAttribute("content", t("meta.description")); }
    document.getElementById("langs").setAttribute("aria-label", t("ui.language"));
    Array.prototype.forEach.call(document.querySelectorAll("#langs button"), function (b) { b.setAttribute("aria-pressed", String(b.getAttribute("data-lang") === state.lang)); });
    Array.prototype.forEach.call(document.querySelectorAll("[data-i18n]"), function (n) { 
      var soon = n.getAttribute("data-i18n-soon"), rel = state.data.release;   // release not published yet: "coming soon" instead of a dead link
      n.innerHTML = t(soon && !(rel && rel.published) ? soon : n.getAttribute("data-i18n"));
    });
    Array.prototype.forEach.call(document.querySelectorAll("[data-i18n-aria]"), function (n) { n.setAttribute("aria-label", t(n.getAttribute("data-i18n-aria"))); });
    Array.prototype.forEach.call(document.querySelectorAll("[data-t]"), function (n) { n.textContent = fill(n.getAttribute("data-t")); });
    document.getElementById("mt-note").hidden = !(state.lang === "hy" && state.config.hy_machine_translation_note);
  }
  function render() { applyTexts(); chartYear(); chartType(); chartDrop(); chartImpl(); completeness(); }

  function loadJSON(url) { return fetch(url).then(function (r) { if (!r.ok) { throw new Error(url); } return r.json(); }); }
  function loadStrings(lang) {
    if (state.cache && state.cache[lang]) { return Promise.resolve(state.cache[lang]); }
    return loadJSON("i18n/" + lang + ".json").then(function (s) { state.cache = state.cache || {}; state.cache[lang] = s; return s; });
  }
  function setLang(lang, remember) {
    if (LANGS.indexOf(lang) < 0) { lang = "en"; }
    return loadStrings(lang).then(function (s) {
      state.lang = lang; state.strings = s;
      if (remember) {
        store("set", "apw_lang", lang);
        try { var u = new URL(window.location.href); u.searchParams.set("lang", lang); window.history.replaceState(null, "", u.toString()); } catch (e) { /* ignore */ }
      }
      if (state.data) { render(); }
    });
  }
  function initialLang() {
    var q = null;
    try { q = new URLSearchParams(window.location.search).get("lang"); } catch (e) { q = null; }
    if (LANGS.indexOf(q) >= 0) { return q; }
    var saved = store("get", "apw_lang");
    if (LANGS.indexOf(saved) >= 0) { return saved; }
    var nav = ((navigator.language || "en") + "").slice(0, 2).toLowerCase();
    return LANGS.indexOf(nav) >= 0 ? nav : (LANGS.indexOf(state.config.default_language) >= 0 ? state.config.default_language : "en");
  }

  Array.prototype.forEach.call(document.querySelectorAll("#langs button"), function (b) {
    b.addEventListener("click", function () { setLang(b.getAttribute("data-lang"), true); });
  });
  var resizeTimer = null, lastW = 0;
  window.addEventListener("resize", function () {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(function () { var w = document.getElementById("chart-year").clientWidth; if (state.data && w !== lastW) { lastW = w; render(); } }, 200);
  });

  loadJSON("config.json").catch(function () { return state.config; }).then(function (c) { state.config = c; })
    .then(function () { return Promise.all(FILES.map(function (f) { return loadJSON("data/" + f + ".json"); })); })
    .then(function (all) { state.data = {}; FILES.forEach(function (f, i) { state.data[f] = all[i]; }); return setLang(initialLang(), false); })
    .then(function () { lastW = document.getElementById("chart-year").clientWidth; })
    .catch(function (e) {
      var p = document.createElement("p"); p.className = "warn";
      p.textContent = (state.strings["ui.load_error"] || "Could not load the data files ({error}). Open the page through a web server, not as a local file.").replace("{error}", e.message);
      document.querySelector("main").insertBefore(p, document.querySelector(".hero"));
    });
})();
