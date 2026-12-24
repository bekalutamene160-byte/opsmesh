/* =========================================================================
   OPSMESH Charts — dependency-free SVG chart engine (OpsMesh 2.2)

   Animated, interactive, zero external libraries. Renders from REAL API
   data only — every function takes actual store-backed numbers.

   API (global OPSMESH.charts):
     area(el, series, opts)   — animated line/area chart (time series)
     bars(el, items, opts)    — horizontal bar chart (categorical counts)
     donut(el, items, opts)   — doughnut with center label (state split)
     funnel(el, items, opts)  — horizontal conversion funnel
   And helpers:
     countUp(el, value, opts) — animated number for KPI tiles
     sparkline(el, values)    — tiny inline trend line

   All charts animate on draw (CSS transitions + stroke-dashoffset), support
   <title> hover tooltips natively, and are responsive via viewBox.
   ========================================================================= */
(function (global) {
  "use strict";

  var COLORS = {
    primary: "#4f7cff",
    primary2: "#8fb0ff",
    success: "#2fbf71",
    warning: "#f5a623",
    danger: "#ef4d5a",
    info: "#38bdf8",
    neutral: "#8a94a6",
    purple: "#a78bfa",
  };
  var PALETTE = [COLORS.primary, COLORS.success, COLORS.warning, COLORS.info,
                 COLORS.purple, COLORS.danger, COLORS.primary2, COLORS.neutral];

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#039;");
  }
  function el(tag, attrs, children) {
    var node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (var k in (attrs || {})) node.setAttribute(k, attrs[k]);
    (children || []).forEach(function (c) { if (c) node.appendChild(c); });
    return node;
  }
  function fmt(n) {
    if (n == null) return "--";
    if (n >= 1000000) return (n / 1000000).toFixed(1) + "M";
    if (n >= 1000) return (n / 1000).toFixed(1) + "k";
    return String(n);
  }

  /* ------------------------------------------------------------------ */
  /* Animated line + area chart                                          */
  /* ------------------------------------------------------------------ */
  function area(container, series, opts) {
    opts = opts || {};
    container = typeof container === "string" ? document.querySelector(container) : container;
    if (!container) return;
    var points = (series || []).filter(function (p) { return p && p.value != null; });
    if (!points.length) { empty(container, opts.emptyText || "No data yet"); return; }

    var W = 600, H = 220, PADL = 38, PADR = 12, PADT = 14, PADB = 26;
    var iw = W - PADL - PADR, ih = H - PADT - PADB;
    var max = Math.max.apply(null, points.map(function (p) { return p.value; }));
    max = max <= 0 ? 4 : max * 1.15;
    var step = points.length > 1 ? iw / (points.length - 1) : iw;

    var xs = points.map(function (p, i) { return PADL + i * step; });
    var ys = points.map(function (p) { return PADT + ih - (p.value / max) * ih; });

    // smooth path (Catmull-Rom → bezier)
    var line = "M " + xs[0] + " " + ys[0];
    for (var i = 1; i < xs.length; i++) {
      var x0 = xs[i - 1], y0 = ys[i - 1], x1 = xs[i], y1 = ys[i];
      var cx = (x0 + x1) / 2;
      line += " C " + cx + " " + y0 + ", " + cx + " " + y1 + ", " + x1 + " " + y1;
    }
    var fill = line + " L " + xs[xs.length - 1] + " " + (PADT + ih) +
               " L " + xs[0] + " " + (PADT + ih) + " Z";

    var svg = el("svg", { viewBox: "0 0 " + W + " " + H, class: "chart-svg" });
    var gid = "grad" + Math.random().toString(36).slice(2, 8);
    svg.appendChild(el("defs", {}, [
      el("linearGradient", { id: gid, x1: "0", y1: "0", x2: "0", y2: "1" }, [
        el("stop", { offset: "0%", "stop-color": opts.color || COLORS.primary, "stop-opacity": "0.28" }),
        el("stop", { offset: "100%", "stop-color": opts.color || COLORS.primary, "stop-opacity": "0.02" }),
      ]),
    ]));

    // gridlines + y labels
    for (var g = 0; g <= 3; g++) {
      var gy = PADT + ih - (g / 3) * ih;
      svg.appendChild(el("line", { x1: PADL, y1: gy, x2: W - PADR, y2: gy,
                                   class: "chart-grid" }));
      svg.appendChild(el("text", { x: PADL - 8, y: gy + 4, class: "chart-ylabel",
                                   "text-anchor": "end" }, [document.createTextNode(fmt(Math.round(max * g / 3)))]));
    }

    var areaEl = el("path", { d: fill, fill: "url(#" + gid + ")", class: "chart-area" });
    var lineEl = el("path", { d: line, fill: "none", stroke: opts.color || COLORS.primary,
                              "stroke-width": "2.5", class: "chart-line", "stroke-linecap": "round" });
    svg.appendChild(areaEl);
    svg.appendChild(lineEl);

    // x labels (first, middle, last)
    var labelIdx = [0, Math.floor((points.length - 1) / 2), points.length - 1];
    labelIdx.forEach(function (idx, k) {
      svg.appendChild(el("text", { x: xs[idx], y: H - 8, class: "chart-xlabel",
                                   "text-anchor": k === 0 ? "start" : (k === 2 ? "end" : "middle") },
        [document.createTextNode(points[idx].label || "")]));
    });

    // hover dots + titles
    points.forEach(function (p, i) {
      var dot = el("circle", { cx: xs[i], cy: ys[i], r: "3.5", class: "chart-dot",
                              fill: opts.color || COLORS.primary });
      var title = el("title", {}, [document.createTextNode(
        (p.tooltip || (p.label + ": " + p.value)))]);
      dot.appendChild(title);
      svg.appendChild(dot);
    });

    container.innerHTML = "";
    container.appendChild(svg);
    animateDraw(lineEl);
    fade(areaEl);
  }

  /* ------------------------------------------------------------------ */
  /* Horizontal bars                                                     */
  /* ------------------------------------------------------------------ */
  function bars(container, items, opts) {
    opts = opts || {};
    container = typeof container === "string" ? document.querySelector(container) : container;
    if (!container) return;
    items = (items || []).filter(function (i) { return i && i.value > 0; });
    if (!items.length) { empty(container, opts.emptyText || "No data yet"); return; }

    var max = Math.max.apply(null, items.map(function (i) { return i.value; }));
    var wrap = document.createElement("div");
    wrap.className = "chart-bars";
    items.forEach(function (item, idx) {
      var pct = Math.max(3, Math.round((item.value / max) * 100));
      var row = document.createElement("div");
      row.className = "chart-row";
      row.title = item.tooltip || (item.label + ": " + item.value);
      row.innerHTML =
        '<div class="chart-label">' + esc(item.label) + "</div>" +
        '<div class="chart-track">' +
          '<div class="chart-bar" style="width:0%; background:' +
            (item.color || PALETTE[idx % PALETTE.length]) + ';" data-w="' + pct + '"></div>' +
        "</div>" +
        '<div class="chart-count">' + esc(item.value) + "</div>";
      wrap.appendChild(row);
    });
    container.innerHTML = "";
    container.appendChild(wrap);
    // animate widths after layout
    requestAnimationFrame(function () {
      wrap.querySelectorAll(".chart-bar").forEach(function (b) {
        requestAnimationFrame(function () { b.style.width = b.getAttribute("data-w") + "%"; });
      });
    });
  }

  /* ------------------------------------------------------------------ */
  /* Donut with a center label                                           */
  /* ------------------------------------------------------------------ */
  function donut(container, items, opts) {
    opts = opts || {};
    container = typeof container === "string" ? document.querySelector(container) : container;
    if (!container) return;
    items = (items || []).filter(function (i) { return i && i.value > 0; });
    if (!items.length) { empty(container, opts.emptyText || "No data yet"); return; }

    var total = items.reduce(function (s, i) { return s + i.value; }, 0);
    var R = 70, C = 2 * Math.PI * R;
    var svg = el("svg", { viewBox: "0 0 180 180", class: "chart-svg chart-donut" });

    // track
    svg.appendChild(el("circle", { cx: "90", cy: "90", r: String(R), class: "donut-track" }));

    var acc = 0;
    items.forEach(function (item, idx) {
      var frac = item.value / total;
      var dash = frac * C;
      var circle = el("circle", {
        cx: "90", cy: "90", r: String(R),
        "stroke-dasharray": "0 " + C,
        "stroke-dashoffset": String(-acc * C),
        stroke: item.color || PALETTE[idx % PALETTE.length],
        class: "donut-seg",
        transform: "rotate(-90 90 90)",
      });
      circle.setAttribute("data-dash", String(dash));
      circle.appendChild(el("title", {}, [document.createTextNode(
        item.tooltip || (item.label + ": " + item.value + " (" + Math.round(frac * 100) + "%)"))]));
      svg.appendChild(circle);
      acc += frac;
    });

    var centerLabel = el("text", { x: "90", y: "86", class: "donut-center-value",
                                   "text-anchor": "middle" }, [document.createTextNode(fmt(total))]);
    var centerSub = el("text", { x: "90", y: "106", class: "donut-center-sub",
                                 "text-anchor": "middle" },
      [document.createTextNode(opts.centerLabel || "total")]);
    svg.appendChild(centerLabel);
    svg.appendChild(centerSub);

    container.innerHTML = "";
    container.appendChild(svg);

    // legend
    if (opts.legend !== false) {
      var legend = document.createElement("div");
      legend.className = "chart-legend";
      items.forEach(function (item, idx) {
        var chip = document.createElement("span");
        chip.className = "legend-item";
        chip.innerHTML = '<i style="background:' + (item.color || PALETTE[idx % PALETTE.length]) + '"></i>' +
          esc(item.label) + ' <b>' + esc(item.value) + "</b>";
        legend.appendChild(chip);
      });
      container.appendChild(legend);
    }

    // animate segments in (0 → target dash)
    requestAnimationFrame(function () {
      svg.querySelectorAll(".donut-seg").forEach(function (seg) {
        var target = seg.getAttribute("data-dash") || "0";
        seg.style.transition = "stroke-dasharray .7s cubic-bezier(.22,1,.36,1)";
        requestAnimationFrame(function () {
          seg.setAttribute("stroke-dasharray", target + " " + C);
        });
      });
    });
  }

  /* ------------------------------------------------------------------ */
  /* Funnel                                                              */
  /* ------------------------------------------------------------------ */
  function funnel(container, items, opts) {
    opts = opts || {};
    container = typeof container === "string" ? document.querySelector(container) : container;
    if (!container) return;
    items = (items || []).filter(Boolean);
    if (!items.length) { empty(container, opts.emptyText || "No data yet"); return; }
    var max = Math.max.apply(null, items.map(function (i) { return i.value; })) || 1;

    var wrap = document.createElement("div");
    wrap.className = "chart-funnel";
    items.forEach(function (item, idx) {
      var pct = Math.max(2, (item.value / max) * 100);
      var row = document.createElement("div");
      row.className = "funnel-step";
      row.innerHTML =
        '<div class="funnel-bar" style="width:0%; background:' +
          (item.color || PALETTE[idx % PALETTE.length]) + ';" data-w="' + pct + '">' +
          '<span class="funnel-label">' + esc(item.label) + "</span>" +
        "</div>" +
        '<div class="funnel-value">' + esc(item.value) + "</div>";
      wrap.appendChild(row);
    });
    container.innerHTML = "";
    container.appendChild(wrap);
    requestAnimationFrame(function () {
      wrap.querySelectorAll(".funnel-bar").forEach(function (b) {
        requestAnimationFrame(function () { b.style.width = b.getAttribute("data-w") + "%"; });
      });
    });
  }

  /* ------------------------------------------------------------------ */
  /* Sparkline                                                           */
  /* ------------------------------------------------------------------ */
  function sparkline(container, values, color) {
    container = typeof container === "string" ? document.querySelector(container) : container;
    if (!container || !values || !values.length) return;
    var W = 90, H = 26;
    var max = Math.max.apply(null, values), min = Math.min.apply(null, values);
    var span = (max - min) || 1;
    var step = values.length > 1 ? W / (values.length - 1) : W;
    var d = values.map(function (v, i) {
      var x = i * step, y = H - 3 - ((v - min) / span) * (H - 6);
      return (i ? "L" : "M") + " " + x.toFixed(1) + " " + y.toFixed(1);
    }).join(" ");
    var svg = el("svg", { viewBox: "0 0 " + W + " " + H, class: "sparkline" });
    svg.appendChild(el("path", { d: d, fill: "none", stroke: color || COLORS.primary,
                                 "stroke-width": "1.8", "stroke-linecap": "round" }));
    container.innerHTML = "";
    container.appendChild(svg);
  }

  /* ------------------------------------------------------------------ */
  /* Animated KPI count-up                                               */
  /* ------------------------------------------------------------------ */
  function countUp(node, target, opts) {
    opts = opts || {};
    node = typeof node === "string" ? document.querySelector(node) : node;
    if (!node) return;
    var start = 0, duration = opts.duration || 900;
    var decimals = opts.decimals != null ? opts.decimals : (String(target).indexOf(".") >= 0 ? 1 : 0);
    var prefix = opts.prefix || "", suffix = opts.suffix || "";
    var t0 = null;
    function frame(t) {
      if (!t0) t0 = t;
      var p = Math.min(1, (t - t0) / duration);
      var eased = 1 - Math.pow(1 - p, 3);
      var val = start + (target - start) * eased;
      node.textContent = prefix + val.toFixed(decimals) + suffix;
      if (p < 1) requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
  }

  /* ------------------------------------------------------------------ */
  /* internals                                                           */
  /* ------------------------------------------------------------------ */
  function empty(container, text) {
    container.innerHTML = '<div class="chart-empty">' + esc(text) + "</div>";
  }
  function animateDraw(pathEl) {
    try {
      var len = pathEl.getTotalLength();
      pathEl.style.strokeDasharray = len + " " + len;
      pathEl.style.strokeDashoffset = len;
      requestAnimationFrame(function () {
        pathEl.style.transition = "stroke-dashoffset 1.1s cubic-bezier(.22,1,.36,1)";
        pathEl.style.strokeDashoffset = "0";
      });
    } catch (e) { /* older browsers: just show it */ }
  }
  function fade(node) {
    node.style.opacity = "0";
    requestAnimationFrame(function () {
      node.style.transition = "opacity .9s ease .15s";
      node.style.opacity = "1";
    });
  }

  global.OPSMESH = global.OPSMESH || {};
  global.OPSMESH.charts = {
    area: area, bars: bars, donut: donut, funnel: funnel,
    sparkline: sparkline, countUp: countUp, PALETTE: PALETTE, COLORS: COLORS,
  };
})(window);
