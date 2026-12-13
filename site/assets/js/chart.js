/* ==========================================================================
   Model Edge — chart.js
   Two hand-rolled SVG visuals, built to the dataviz method:
     1. renderCumulative()  cumulative units over the graded-bet sequence.
        Single series -> no legend box (the title names it); 2px line; area
        wash split at the zero baseline (accent above, critical below);
        hairline solid gridlines; selective direct labels (endpoint + extreme);
        crosshair + tooltip on hover AND keyboard; table-view twin lives in
        the card footer.
     2. renderEdgeRail()    per-bet diverging bar off the market baseline,
        with the 3.0-point gate drawn as a threshold tick.
   No dependencies. Re-renders on container resize, holding the old frame.
   ========================================================================== */
(function () {
  "use strict";
  var NS = "http://www.w3.org/2000/svg";

  function el(name, attrs, parent) {
    var n = document.createElementNS(NS, name);
    if (attrs) for (var k in attrs) if (attrs[k] !== null && attrs[k] !== undefined) n.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(n);
    return n;
  }
  function txt(parent, s) { parent.appendChild(document.createTextNode(String(s))); return parent; }
  function cssVar(node, name) {
    return getComputedStyle(node).getPropertyValue(name).trim() || "#888";
  }
  function fmtUnits(u, digits) {
    var d = digits === undefined ? 2 : digits;
    return (u > 0 ? "+" : u < 0 ? "−" : "") + Math.abs(u).toFixed(d);
  }
  function niceTicks(lo, hi, target) {
    if (hi === lo) { hi = lo + 1; }
    var span = hi - lo;
    var raw = span / Math.max(2, target);
    var mag = Math.pow(10, Math.floor(Math.log10(raw)));
    var norm = raw / mag;
    var step = (norm >= 5 ? 10 : norm >= 2.5 ? 5 : norm >= 1.2 ? 2 : 1) * mag;
    var start = Math.floor(lo / step) * step;
    var out = [];
    for (var v = start; v <= hi + step * 0.5; v += step) out.push(Math.round(v / step) * step);
    return out;
  }

  /* ----------------------------------------------------- cumulative units */
  /* points: [{date, label, result, units, cum}] in chronological order. */
  function renderCumulative(frame, points, opts) {
    opts = opts || {};
    var tip = frame.querySelector(".tip");
    var host = frame.querySelector(".chart-svg-host") || frame;
    var width = Math.max(260, Math.floor(frame.clientWidth || 640));
    var plotH = Math.round(Math.min(360, Math.max(190, width * 0.42)));
    var M = { t: 18, r: width < 420 ? 20 : 72, b: 30, l: width < 420 ? 36 : 46 };
    var height = plotH + M.t + M.b;
    var iw = width - M.l - M.r, ih = plotH;

    var ink = cssVar(frame, "--ink"), ink2 = cssVar(frame, "--ink-2"),
        muted = cssVar(frame, "--muted"), grid = cssVar(frame, "--grid"),
        axis = cssVar(frame, "--axis"), accent = cssVar(frame, "--accent"),
        crit = cssVar(frame, "--critical"), surface = cssVar(frame, "--chart-surface");

    var old = host.querySelector("svg");
    var svg = el("svg", {
      viewBox: "0 0 " + width + " " + height,
      width: width, height: height,
      role: "img", "aria-label": opts.ariaLabel || "Cumulative units over time"
    });
    var ttl = el("title", null, svg); txt(ttl, opts.ariaLabel || "Cumulative units over time");

    // series: start at 0 units before the first graded bet
    var series = [{ cum: 0, date: points.length ? points[0].date : null, start: true }].concat(points);
    var cums = series.map(function (p) { return p.cum; });
    var lo = Math.min.apply(null, cums), hi = Math.max.apply(null, cums);
    var pad = Math.max(0.6, (hi - lo) * 0.14);
    var yLo = Math.min(lo - pad, -0.4), yHi = Math.max(hi + pad, 0.4);
    var ticks = niceTicks(yLo, yHi, width < 480 ? 3 : 5);
    yLo = Math.min(yLo, ticks[0]); yHi = Math.max(yHi, ticks[ticks.length - 1]);

    var n = series.length;
    function X(i) { return M.l + (n === 1 ? iw / 2 : (i / (n - 1)) * iw); }
    function Y(v) { return M.t + ih - ((v - yLo) / (yHi - yLo)) * ih; }
    var y0 = Y(0);

    var defs = el("defs", null, svg);
    var cAbove = el("clipPath", { id: "me-clip-above" }, defs);
    el("rect", { x: M.l - 2, y: M.t - 2, width: iw + 4, height: Math.max(0, y0 - M.t + 2) }, cAbove);
    var cBelow = el("clipPath", { id: "me-clip-below" }, defs);
    el("rect", { x: M.l - 2, y: y0, width: iw + 4, height: Math.max(0, M.t + ih - y0 + 2) }, cBelow);

    // gridlines (hairline, solid) + y ticks
    var gGrid = el("g", null, svg);
    ticks.forEach(function (t) {
      var isZero = Math.abs(t) < 1e-9;
      el("line", {
        x1: M.l, x2: M.l + iw, y1: Y(t), y2: Y(t),
        stroke: isZero ? axis : grid, "stroke-width": 1, "shape-rendering": "crispEdges"
      }, gGrid);
      var lab = el("text", {
        x: M.l - 8, y: Y(t) + 4, "text-anchor": "end",
        "font-size": 11, fill: muted, "font-variant-numeric": "tabular-nums"
      }, gGrid);
      txt(lab, Math.abs(t) < 1e-9 ? "0" : (t > 0 ? "+" : "−") + Math.abs(t));
    });

    // x-axis date ticks — label first bet of a handful of evenly spaced days
    var gX = el("g", null, svg);
    var want = width < 420 ? 2 : width < 700 ? 3 : 5;
    var seen = {}, dayFirst = [];
    series.forEach(function (p, i) {
      if (!p.date || p.start) return;
      if (!seen[p.date]) { seen[p.date] = 1; dayFirst.push(i); }
    });
    var picks = [];
    if (dayFirst.length) {
      for (var q = 0; q < want; q++) {
        var idx = dayFirst[Math.round(q * (dayFirst.length - 1) / Math.max(1, want - 1))];
        if (picks.indexOf(idx) === -1) picks.push(idx);
      }
    }
    picks.forEach(function (i) {
      var t = el("text", {
        x: Math.min(M.l + iw, Math.max(M.l, X(i))), y: M.t + ih + 20,
        "text-anchor": i === picks[0] ? "start" : i === picks[picks.length - 1] ? "end" : "middle",
        "font-size": 11, fill: muted
      }, gX);
      txt(t, opts.formatTick ? opts.formatTick(series[i].date) : series[i].date);
    });

    // area wash, split at zero
    var linePts = series.map(function (p, i) { return X(i) + "," + Y(p.cum); });
    var areaD = "M" + X(0) + "," + y0 + " L" + linePts.join(" L") + " L" + X(n - 1) + "," + y0 + " Z";
    el("path", { d: areaD, fill: accent, "fill-opacity": .10, "clip-path": "url(#me-clip-above)" }, svg);
    el("path", { d: areaD, fill: crit, "fill-opacity": .10, "clip-path": "url(#me-clip-below)" }, svg);

    // the line
    el("path", {
      d: "M" + linePts.join(" L"), fill: "none", stroke: accent,
      "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round"
    }, svg);

    // selective direct labels: the endpoint, plus the extreme if it isn't the endpoint
    var gLab = el("g", null, svg);
    var last = series[n - 1];
    var extremeI = 0, extremeAbs = 0;
    series.forEach(function (p, i) { if (Math.abs(p.cum) > extremeAbs) { extremeAbs = Math.abs(p.cum); extremeI = i; } });

    function endDot(i, v, place) {
      el("circle", { cx: X(i), cy: Y(v), r: 6.5, fill: surface }, gLab);         // 2px surface ring
      el("circle", { cx: X(i), cy: Y(v), r: 4.5, fill: accent }, gLab);
      var t = el("text", {
        x: place === "right" ? X(i) + 10 : X(i),
        y: place === "right" ? Y(v) + 4 : Math.max(M.t + 12, Y(v) - 12),
        "text-anchor": place === "right" ? "start" : "end",
        "font-size": 13, "font-weight": 700, fill: ink, "font-variant-numeric": "tabular-nums"
      }, gLab);
      txt(t, fmtUnits(v) + " u");
    }
    if (n > 1) {
      if (extremeI !== n - 1 && extremeI !== 0 && Math.abs(extremeAbs - Math.abs(last.cum)) > (yHi - yLo) * 0.12) {
        var anchorEnd = X(extremeI) > M.l + iw * 0.72;
        var ty = el("text", {
          x: anchorEnd ? X(extremeI) - 9 : X(extremeI) + 9, y: Y(series[extremeI].cum) + (series[extremeI].cum >= 0 ? -9 : 16),
          "text-anchor": anchorEnd ? "end" : "start", "font-size": 11, fill: muted,
          "font-variant-numeric": "tabular-nums"
        }, gLab);
        txt(ty, (series[extremeI].cum >= 0 ? "peak " : "low ") + fmtUnits(series[extremeI].cum, 1));
        el("circle", { cx: X(extremeI), cy: Y(series[extremeI].cum), r: 5, fill: surface }, gLab);
        el("circle", { cx: X(extremeI), cy: Y(series[extremeI].cum), r: 3, fill: accent }, gLab);
      }
      endDot(n - 1, last.cum, width >= 420 ? "right" : "above");
    }

    // hover layer: crosshair snapped to the nearest bet
    var gHover = el("g", { visibility: "hidden" }, svg);
    var cross = el("line", { y1: M.t, y2: M.t + ih, stroke: axis, "stroke-width": 1, "shape-rendering": "crispEdges" }, gHover);
    var hRing = el("circle", { r: 7, fill: surface }, gHover);
    var hDot = el("circle", { r: 4.5, fill: accent }, gHover);

    var hit = el("rect", {
      x: M.l, y: M.t, width: iw, height: ih, fill: "transparent", style: "cursor:crosshair"
    }, svg);

    var activeI = -1;
    function show(i) {
      if (i < 0 || i >= n) return;
      activeI = i;
      var p = series[i];
      gHover.setAttribute("visibility", "visible");
      cross.setAttribute("x1", X(i)); cross.setAttribute("x2", X(i));
      hRing.setAttribute("cx", X(i)); hRing.setAttribute("cy", Y(p.cum));
      hDot.setAttribute("cx", X(i)); hDot.setAttribute("cy", Y(p.cum));
      if (!tip) return;
      tip.textContent = "";
      var d = document.createElement("div"); d.className = "t-date";
      d.textContent = p.start ? "Before the first bet" : (opts.formatDate ? opts.formatDate(p.date) : p.date);
      tip.appendChild(d);
      var row = document.createElement("div"); row.className = "t-row";
      var key = document.createElement("span"); key.className = "t-key"; row.appendChild(key);
      var val = document.createElement("span"); val.className = "t-val";
      val.textContent = fmtUnits(p.cum) + " u";
      row.appendChild(val);
      var nm = document.createElement("span"); nm.className = "t-name"; nm.textContent = "cumulative";
      row.appendChild(nm);
      tip.appendChild(row);
      if (!p.start) {
        var m = document.createElement("div"); m.className = "t-meta";
        m.textContent = p.label + " — " + p.result + " " + fmtUnits(p.units, 3) + " u";
        tip.appendChild(m);
      }
      tip.hidden = false;
      var fx = X(i) / width * frame.clientWidth;
      var fy = Y(p.cum) / height * (frame.clientHeight || height);
      tip.style.left = Math.max(84, Math.min(frame.clientWidth - 84, fx)) + "px";
      tip.style.top = Math.max(54, fy) + "px";
    }
    function hide() {
      activeI = -1; gHover.setAttribute("visibility", "hidden");
      if (tip) tip.hidden = true;
    }
    function nearest(clientX) {
      var r = svg.getBoundingClientRect();
      var px = (clientX - r.left) * (width / r.width);
      var i = Math.round(((px - M.l) / (iw || 1)) * (n - 1));
      return Math.max(0, Math.min(n - 1, i));
    }
    hit.addEventListener("pointermove", function (e) { show(nearest(e.clientX)); });
    hit.addEventListener("pointerdown", function (e) { show(nearest(e.clientX)); });
    hit.addEventListener("pointerleave", hide);

    frame.tabIndex = 0;
    frame.setAttribute("role", "application");
    frame.setAttribute("aria-label", (opts.ariaLabel || "Cumulative units") + " — use arrow keys to step through bets");
    frame.onkeydown = function (e) {
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        e.preventDefault();
        show(Math.max(0, Math.min(n - 1, (activeI < 0 ? n - 1 : activeI) + (e.key === "ArrowRight" ? 1 : -1))));
      } else if (e.key === "Home") { e.preventDefault(); show(0); }
      else if (e.key === "End") { e.preventDefault(); show(n - 1); }
      else if (e.key === "Escape") { hide(); }
    };
    frame.onblur = hide;

    if (old) old.remove();
    host.appendChild(svg);
    frame.classList.remove("is-stale");
    return svg;
  }

  /* --------------------------------------------------------- the edge rail */
  /* A diverging bar off the market baseline: how far the model's number sits
     from the book's, with the 3.0-point gate drawn as a threshold tick. There
     is no numeric axis on purpose (the direction of a spread number inverts
     against the direction of advantage) — the three annotations are words and
     the card prints both numbers right above the rail, so the bar length is
     the only quantity the geometry claims.                                  */
  function renderEdgeRail(svg, cfg) {
    var edge = Math.abs(cfg.edge || 0);     // points of edge, always >= 0
    var gate = cfg.gate === undefined ? 3 : cfg.gate;
    var short = !!cfg.short;                // near-miss: edge fell short of the gate

    var W = Math.max(230, Math.round(cfg.width || 420)), H = 72;
    var M = { l: 12, r: 12 };
    var iw = W - M.l - M.r;
    var axisY = 34;

    var ink = cssVar(svg, "--ink"), ink2 = cssVar(svg, "--ink-2"), muted = cssVar(svg, "--muted"),
        grid = cssVar(svg, "--grid"), axis = cssVar(svg, "--axis"), accent = cssVar(svg, "--accent"),
        surface = cssVar(svg, "--surface-1"), crit = cssVar(svg, "--critical");

    while (svg.firstChild) svg.removeChild(svg.firstChild);
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    svg.setAttribute("width", W);
    svg.setAttribute("height", H);
    svg.setAttribute("role", "img");

    var span = Math.max(edge, gate) * 1.34 + 0.4;   // headroom past the longer of the two
    var x0 = M.l + 4;                               // the market baseline
    var scale = (iw - 12) / span;                   // px per point
    function X(pts) { return x0 + pts * scale; }
    var xEdge = X(edge), xGate = X(gate);

    var label = cfg.ariaLabel || (edge.toFixed(1) + " points of edge; gate is " + gate.toFixed(1));
    txt(el("title", null, svg), label);
    svg.setAttribute("aria-label", label);

    // the gate band — the stretch of edge that does not qualify as a bet
    var zone = el("rect", { x: X(0), y: axisY - 7, width: Math.max(0, xGate - X(0)), height: 14, rx: 3, fill: grid }, svg);
    txt(el("title", null, zone), "Inside the " + gate.toFixed(1) + "-point gate — no bet in this band");

    // the edge bar: grows from the market baseline, 4px rounded data-end
    var bw = Math.max(3, xEdge - X(0));
    var r = Math.min(4, bw / 2);
    var barFill = short ? crit : accent;
    var bar = el("path", {
      d: "M" + X(0) + "," + (axisY - 5) +
         " H" + (X(0) + bw - r) + " a" + r + "," + r + " 0 0 1 " + r + "," + r +
         " v" + (10 - 2 * r) + " a" + r + "," + r + " 0 0 1 " + (-r) + "," + r +
         " H" + X(0) + " Z",
      fill: barFill
    }, svg);
    txt(el("title", null, bar), edge.toFixed(1) + " points between the market number and the model number");

    // gate threshold tick
    el("line", { x1: xGate, x2: xGate, y1: axisY - 14, y2: axisY + 14, stroke: axis, "stroke-width": 1.5, "shape-rendering": "crispEdges" }, svg);
    // market baseline tick (the bar's square end)
    el("line", { x1: X(0), x2: X(0), y1: axisY - 14, y2: axisY + 14, stroke: ink2, "stroke-width": 2, "shape-rendering": "crispEdges" }, svg);
    // model marker: >= 8px dot with a 2px surface ring
    el("circle", { cx: xEdge, cy: axisY, r: 6.5, fill: surface }, svg);
    el("circle", { cx: xEdge, cy: axisY, r: 4.5, fill: barFill }, svg);

    // the edge value, directly labelled above the bar (its own row)
    var vt = el("text", {
      x: Math.min(W - M.r, Math.max(M.l, (X(0) + xEdge) / 2)), y: 16, "text-anchor": "middle",
      "font-size": 12, "font-weight": 700, "font-variant-numeric": "tabular-nums",
      fill: short ? cssVar(svg, "--critical-text") : cssVar(svg, "--accent-ink")
    }, svg);
    txt(vt, edge.toFixed(1) + " pts of edge");

    // word labels on the bottom row; the gate word is dropped when it would collide
    txt(el("text", { x: X(0) - 1, y: axisY + 26, "text-anchor": "start", "font-size": 10.5, fill: muted }, svg), "market");
    var modelAnchor = xEdge > W - 48 ? "end" : "middle";
    txt(el("text", { x: xEdge, y: axisY + 26, "text-anchor": modelAnchor, "font-size": 10.5, fill: ink2, "font-weight": 600 }, svg), "model");
    if (xGate - X(0) > 58 && Math.abs(xGate - xEdge) > 52) {
      txt(el("text", { x: xGate, y: axisY + 26, "text-anchor": "middle", "font-size": 10.5, fill: muted }, svg), gate.toFixed(1) + " gate");
    }
    return svg;
  }


  window.MEChart = { renderCumulative: renderCumulative, renderEdgeRail: renderEdgeRail, fmtUnits: fmtUnits };
})();
