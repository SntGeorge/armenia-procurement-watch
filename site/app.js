// Armenia Procurement Watch: no frameworks. Reads data/*.json and draws SVG charts. All numbers come from the JSON files.
(function () {
  "use strict";
  var FILES = ["summary", "by_year", "by_type", "price_drop", "completeness"];
  var COL = { single: "#b5472f", elim: "#e0a458", comp: "#2f6f8f" };
  var NS = "http://www.w3.org/2000/svg";

  var FMT = {
    int: function (v) { return Number(v).toLocaleString("en-US"); },
    pct1: function (v) { return Number(v).toFixed(1) + "%"; },
    pct2: function (v) { return Number(v).toFixed(2) + "%"; }
  };

  function el(name, attrs, text) {
    var e = document.createElementNS(NS, name);
    for (var k in attrs) { e.setAttribute(k, attrs[k]); }
    if (text !== undefined) { e.textContent = text; }
    return e;
  }
  function svg(w, h) { return el("svg", { viewBox: "0 0 " + w + " " + h, preserveAspectRatio: "xMidYMid meet" }); }
  function niceMax(v, step) { return Math.max(step, Math.ceil(v / step) * step); }

  function legend(root, items, x, y) {
    items.forEach(function (it, i) {
      root.appendChild(el("rect", { x: x + i * 190, y: y - 11, width: 14, height: 14, fill: it[1], rx: 2 }));
      root.appendChild(el("text", { x: x + i * 190 + 20, y: y, "font-size": 13 }, it[0]));
    });
  }

  function axisY(root, max, step, x0, x1, y0, h, unit) {
    for (var v = 0; v <= max; v += step) {
      var y = y0 + h - (v / max) * h;
      root.appendChild(el("line", { x1: x0, x2: x1, y1: y, y2: y, stroke: "#e4e4dc" }));
      root.appendChild(el("text", { x: x0 - 8, y: y + 4, "text-anchor": "end", "font-size": 12, "class": "muted" }, v + unit));
    }
  }

  // stacked columns by year
  function chartYear(d) {
    var rows = d.rows, W = 760, H = 360, L = 52, R = 10, T = 44, B = 56, ph = H - T - B, pw = W - L - R;
    var s = svg(W, H), max = niceMax(Math.max.apply(null, rows.map(function (r) { return r.one_valid_bid_pct; })), 10);
    legend(s, [["Single bid", COL.single], ["All but one rejected", COL.elim]], L, 20);
    axisY(s, max, 10, L, W - R, T, ph, "%");
    var slot = pw / rows.length, bw = Math.min(70, slot * 0.62);
    rows.forEach(function (r, i) {
      var x = L + i * slot + (slot - bw) / 2, h1 = r.single_bid_pct / max * ph, h2 = r.eliminated_to_one_pct / max * ph, yb = T + ph;
      s.appendChild(el("rect", { x: x, y: yb - h1, width: bw, height: h1, fill: COL.single }));
      s.appendChild(el("rect", { x: x, y: yb - h1 - h2, width: bw, height: h2, fill: COL.elim }));
      if (h1 > 18) { s.appendChild(el("text", { x: x + bw / 2, y: yb - h1 / 2 + 4, "text-anchor": "middle", "font-size": 12, fill: "#fff", style: "fill:#fff" }, r.single_bid_pct.toFixed(1))); }
      if (h2 > 18) { s.appendChild(el("text", { x: x + bw / 2, y: yb - h1 - h2 / 2 + 4, "text-anchor": "middle", "font-size": 12 }, r.eliminated_to_one_pct.toFixed(1))); }
      s.appendChild(el("text", { x: x + bw / 2, y: yb - h1 - h2 - 6, "text-anchor": "middle", "font-size": 13, "font-weight": 600 }, r.one_valid_bid_pct.toFixed(1) + "%"));
      s.appendChild(el("text", { x: x + bw / 2, y: yb + 18, "text-anchor": "middle", "font-size": 13 }, String(r.year)));
      s.appendChild(el("text", { x: x + bw / 2, y: yb + 35, "text-anchor": "middle", "font-size": 11, "class": "muted" }, FMT.int(r.lots) + " lots"));
    });
    document.getElementById("chart-year").appendChild(s);
    if (d.not_shown_too_few_lots.length) {
      var n = d.not_shown_too_few_lots.reduce(function (a, r) { return a + r.lots; }, 0);
      document.getElementById("note-year").textContent = "Not shown (fewer than " + FMT.int(d.min_lots_per_row) + " lots each): " +
        d.not_shown_too_few_lots.map(function (r) { return r.year; }).join(", ") + ", " + FMT.int(n) + " lots in total. For these years the saved pages hold almost no bids.";
    }
  }

  // horizontal stacked bars by type
  function chartType(d) {
    var rows = d.rows, W = 760, rowH = 62, T = 40, L = 110, R = 70, H = T + rows.length * rowH + 10, pw = W - L - R;
    var s = svg(W, H), max = niceMax(Math.max.apply(null, rows.map(function (r) { return r.one_valid_bid_pct; })), 10);
    legend(s, [["Single bid", COL.single], ["All but one rejected", COL.elim]], L, 20);
    rows.forEach(function (r, i) {
      var y = T + i * rowH, w1 = r.single_bid_pct / max * pw, w2 = r.eliminated_to_one_pct / max * pw;
      s.appendChild(el("text", { x: L - 10, y: y + 22, "text-anchor": "end", "font-size": 15, "font-weight": 600 }, r.type));
      s.appendChild(el("text", { x: L - 10, y: y + 40, "text-anchor": "end", "font-size": 11, "class": "muted" }, FMT.int(r.lots) + " lots"));
      s.appendChild(el("rect", { x: L, y: y + 6, width: w1, height: 34, fill: COL.single }));
      s.appendChild(el("rect", { x: L + w1, y: y + 6, width: w2, height: 34, fill: COL.elim }));
      s.appendChild(el("text", { x: L + 8, y: y + 28, "font-size": 13, style: "fill:#fff" }, r.single_bid_pct.toFixed(1)));
      if (w2 > 34) { s.appendChild(el("text", { x: L + w1 + 8, y: y + 28, "font-size": 13 }, r.eliminated_to_one_pct.toFixed(1))); }
      s.appendChild(el("text", { x: L + w1 + w2 + 8, y: y + 28, "font-size": 14, "font-weight": 600 }, r.one_valid_bid_pct.toFixed(1) + "%"));
    });
    document.getElementById("chart-type").appendChild(s);
  }

  // grouped columns: winner's price drop, single-bid vs competitive lots
  function chartDrop(d) {
    var W = 760, H = 380, L = 52, R = 10, T = 44, B = 56, ph = H - T - B, pw = W - L - R, n = d.bins.length;
    var s = svg(W, H), max = niceMax(Math.max.apply(null, d.single_bid.pct.concat(d.competitive.pct)), 10);
    legend(s, [["Lots with one valid bid", COL.single], ["Lots with 2+ valid bids", COL.comp]], L, 20);
    axisY(s, max, 10, L, W - R, T, ph, "%");
    var slot = pw / n, bw = Math.min(28, slot * 0.36), yb = T + ph;
    d.bins.forEach(function (label, i) {
      [["single_bid", COL.single, -bw - 1], ["competitive", COL.comp, 1]].forEach(function (g) {
        var v = d[g[0]].pct[i], h = v / max * ph, x = L + i * slot + slot / 2 + g[2];
        s.appendChild(el("rect", { x: x, y: yb - h, width: bw, height: h, fill: g[1] }));
        s.appendChild(el("text", { x: x + bw / 2, y: yb - h - 5, "text-anchor": "middle", "font-size": 11 }, v >= 0.5 ? v.toFixed(0) : (v > 0 ? "<1" : "")));
      });
      s.appendChild(el("text", { x: L + i * slot + slot / 2, y: yb + 18, "text-anchor": "middle", "font-size": 12 }, label));
    });
    s.appendChild(el("text", { x: L + pw / 2, y: H - 8, "text-anchor": "middle", "font-size": 12, "class": "muted" }, "Winning price below the estimate (share of lots in each group)"));
    document.getElementById("chart-drop").appendChild(s);
  }

  function completeness(c) {
    var body = document.querySelector("#tbl-comp tbody");
    [["Tenders", c.tenders], ["Lots", c.lots]].forEach(function (r) {
      var tr = document.createElement("tr"), d = r[1].difference;
      [r[0], FMT.int(r[1].ours), FMT.int(r[1].theirs), (d > 0 ? "+" : "") + FMT.int(d)].forEach(function (t) {
        var td = document.createElement("td"); td.textContent = t; tr.appendChild(td);
      });
      body.appendChild(tr);
    });
    var h = c.hypothesis, txt = "";
    if (h) {
      txt = "We hold more tenders than the portal reports. Our pages also include re-published versions, cancelled tenders, drafts and not-yet-open tenders (" +
        h.left_out_statuses.join(", ") + "; " + FMT.int(h.tenders_left_out) + " tenders). Without them we have " + FMT.int(h.ours_without_them) +
        ", " + Math.abs(h.difference_vs_site) + " " + (h.difference_vs_site < 0 ? "fewer" : "more") + " than the portal. We could not confirm how the portal counts. ";
    }
    txt += "Our lot count is " + c.lots.ours_pct_of_theirs.toFixed(1) + "% of the portal's: a tender page lists only lots that received bids, so lots nobody bid on are probably the missing part.";
    document.getElementById("note-comp").textContent = txt;
  }

  function fill(data) {
    document.querySelectorAll("[data-k]").forEach(function (n) {
      var path = n.getAttribute("data-k").split("."), v = data[path[0]];
      for (var i = 1; v != null && i < path.length; i++) { v = v[path[i]]; }
      if (v == null) { return; }
      var f = n.getAttribute("data-f");
      n.textContent = f ? FMT[f](v) : v;
    });
  }

  Promise.all(FILES.map(function (f) { return fetch("data/" + f + ".json").then(function (r) { if (!r.ok) { throw new Error(f); } return r.json(); }); }))
    .then(function (all) {
      var data = {}; FILES.forEach(function (f, i) { data[f] = all[i]; });
      fill(data); chartYear(data.by_year); chartType(data.by_type); chartDrop(data.price_drop); completeness(data.completeness);
    })
    .catch(function (e) {
      var p = document.createElement("p"); p.className = "warn";
      p.textContent = "Could not load the data files (" + e.message + "). Open the page through a web server, not as a local file.";
      document.querySelector("main").insertBefore(p, document.querySelector(".hero"));
    });
})();
