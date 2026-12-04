// Shared by every page: language (config, i18n/<lang>.json, switcher, ?lang= + localStorage), {path|format} templates, plural forms.
// Pages call APW.start({ data: [names under data/], render: fn }); render runs after every language change.
(function () {
  "use strict";
  var LANGS = ["en", "hy", "ru"];
  var LOCALE = { en: "en-US", hy: "hy-AM", ru: "ru-RU" };
  var state = { data: {}, strings: {}, lang: "en", cache: {}, config: { default_language: "en", hy_machine_translation_note: true } };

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
  function each(sel, fn) { Array.prototype.forEach.call(document.querySelectorAll(sel), fn); }
  function loadJSON(url) { return fetch(url).then(function (r) { if (!r.ok) { throw new Error(url + " (" + r.status + ")"); } return r.json(); }); }

  function applyTexts() {
    document.documentElement.lang = state.lang;
    var root = document.documentElement;
    document.title = t(root.getAttribute("data-title") || "meta.title");
    var meta = document.querySelector('meta[name="description"]'); if (meta) { meta.setAttribute("content", t(root.getAttribute("data-description") || "meta.description")); }
    var langs = document.getElementById("langs"); if (langs) { langs.setAttribute("aria-label", t("ui.language")); }
    each("#langs button", function (b) { b.setAttribute("aria-pressed", String(b.getAttribute("data-lang") === state.lang)); });
    each("[data-i18n]", function (n) {
      var soon = n.getAttribute("data-i18n-soon"), rel = state.data.release;   // release not published yet: "coming soon" instead of a dead link
      n.innerHTML = t(soon && !(rel && rel.published) ? soon : n.getAttribute("data-i18n"));
    });
    each("[data-i18n-aria]", function (n) { n.setAttribute("aria-label", t(n.getAttribute("data-i18n-aria"))); });
    each("[data-i18n-placeholder]", function (n) { n.setAttribute("placeholder", t(n.getAttribute("data-i18n-placeholder"))); });
    each("[data-t]", function (n) { n.textContent = fill(n.getAttribute("data-t")); });
    each("a[data-keeplang]", function (a) {   // links between our own pages carry the chosen language
      if (!a.getAttribute("data-base")) { a.setAttribute("data-base", a.getAttribute("href")); }
      a.setAttribute("href", a.getAttribute("data-base") + "?lang=" + state.lang);
    });
    var mt = document.getElementById("mt-note"); if (mt) { mt.hidden = !(state.lang === "hy" && state.config.hy_machine_translation_note); }
  }
  function loadStrings(lang) {
    if (state.cache[lang]) { return Promise.resolve(state.cache[lang]); }
    return loadJSON("i18n/" + lang + ".json").then(function (s) { state.cache[lang] = s; return s; });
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

  function start(opts) {
    var render = opts.render || function () {}, ready = false;
    function setLang(lang, remember) {
      if (LANGS.indexOf(lang) < 0) { lang = "en"; }
      return loadStrings(lang).then(function (s) {
        state.lang = lang; state.strings = s;
        if (remember) {
          store("set", "apw_lang", lang);
          try { var u = new URL(window.location.href); u.searchParams.set("lang", lang); window.history.replaceState(null, "", u.toString()); } catch (e) { /* ignore */ }
        }
        if (ready) { applyTexts(); render(); }
      });
    }
    each("#langs button", function (b) { b.addEventListener("click", function () { setLang(b.getAttribute("data-lang"), true); }); });
    var files = opts.data || [];
    return loadJSON("config.json").catch(function () { return state.config; }).then(function (c) { state.config = c; })
      .then(function () { return Promise.all(files.map(function (f) { return loadJSON("data/" + f + ".json"); })); })
      .then(function (all) { files.forEach(function (f, i) { state.data[f] = all[i]; }); return setLang(initialLang(), false); })
      .then(function () { ready = true; applyTexts(); render(); })
      .catch(function (e) {
        var p = document.createElement("p"); p.className = "warn";
        p.textContent = (state.strings["ui.load_error"] || "Could not load the data files ({error}). Open the page through a web server, not as a local file.").replace("{error}", e.message);
        var host = document.querySelector("main"); host.insertBefore(p, host.firstChild);
      });
  }
  window.APW = { state: state, nf: nf, t: t, fill: fill, loadJSON: loadJSON, start: start, each: each, LOCALE: LOCALE };
})();
