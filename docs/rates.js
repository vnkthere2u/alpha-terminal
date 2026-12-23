/* AlphaTerminal — Rates & Funding desk. Static page reading data/rates.json (built daily). */
(function () {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const app = $("#app");
  const root = document.documentElement;
  let R = null;
  let ISS = null; // UAE deal log (data/issuance.json)
  const RGROUP = (r) => (!r ? "Other" : r.startsWith("AA") || r === "AAA" ? "AA" : r.startsWith("BBB") ? "BBB" : r.startsWith("A") ? "A" : "Other");
  const compsSpread = (rating, t) => { const g = RGROUP(rating), f = ISS && ISS.fits && ISS.fits[g]; return f ? { v: f.a + f.b * Math.log(Math.max(t, 0.5)), n: f.n, rmse: f.rmse_bp, g } : null; };

  // ── DOM helpers (all text via textContent) ──
  function el(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    if (attrs) for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === "class") n.className = v;
      else if (k === "style") n.setAttribute("style", v);
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat()) {
      if (kid == null || kid === false) continue;
      n.appendChild(typeof kid === "string" || typeof kid === "number" ? document.createTextNode(String(kid)) : kid);
    }
    return n;
  }
  const svgEl = (tag, attrs) => { const n = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v); return n; };
  const css = (n) => getComputedStyle(root).getPropertyValue(n).trim();
  const pct = (v, d = 2) => (v == null || isNaN(v) ? "—" : (v * 100).toFixed(d) + "%");
  const bp = (v, d = 0) => (v == null || isNaN(v) ? "—" : (v >= 0 ? "+" : "") + v.toFixed(d) + "bp");
  const money = (v) => (v == null || isNaN(v) ? "—" : "$" + Math.round(v).toLocaleString());
  const section = (title, sub, ...kids) => [el("h2", null, title), sub ? el("p", { class: "note", style: "margin:-4px 0 8px" }, sub) : null, ...kids];
  const store = { get(k, d) { try { const v = localStorage.getItem("rf-" + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem("rf-" + k, JSON.stringify(v)); } catch (e) { /* storage blocked */ } } };

  // ── Theme ──
  root.dataset.theme = "light"; // light by default; the toggle remembers a choice
  try { const t = localStorage.getItem("at-theme"); if (t) root.dataset.theme = t; } catch (e) { /* ignore */ }
  $("#themeBtn").addEventListener("click", () => {
    const dark = root.dataset.theme === "dark";
    root.dataset.theme = dark ? "light" : "dark";
    try { localStorage.setItem("at-theme", root.dataset.theme); } catch (e) { /* ignore */ }
    drawCharts();
  });

  // ── Maths ──
  function monotone(xs, ys) {
    const n = xs.length, h = [], d = [], m = new Array(n).fill(0);
    for (let i = 0; i < n - 1; i++) { h[i] = xs[i + 1] - xs[i]; d[i] = (ys[i + 1] - ys[i]) / h[i]; }
    m[0] = d[0]; m[n - 1] = d[n - 2];
    for (let i = 1; i < n - 1; i++) m[i] = d[i - 1] * d[i] <= 0 ? 0 : (d[i - 1] + d[i]) / 2;
    for (let i = 0; i < n - 1; i++) {
      if (d[i] === 0) { m[i] = m[i + 1] = 0; continue; }
      const a = m[i] / d[i], b = m[i + 1] / d[i], s = a * a + b * b;
      if (s > 9) { const t = 3 / Math.sqrt(s); m[i] = t * a * d[i]; m[i + 1] = t * b * d[i]; }
    }
    return (x) => {
      if (x <= xs[0]) return ys[0];
      if (x >= xs[n - 1]) return ys[n - 1];
      let i = 0; while (x > xs[i + 1]) i++;
      const t = (x - xs[i]) / h[i];
      return (2 * t ** 3 - 3 * t ** 2 + 1) * ys[i] + (t ** 3 - 2 * t ** 2 + t) * h[i] * m[i] + (-2 * t ** 3 + 3 * t ** 2) * ys[i + 1] + (t ** 3 - t ** 2) * h[i] * m[i + 1];
    };
  }
  const ACT360 = 365.25 / 360;
  function dfCurve(grid) { // [[t, df]] -> log-linear df(t), flat-forward extrapolation
    const ts = [0, ...grid.map((g) => g[0])], ln = [0, ...grid.map((g) => Math.log(g[1]))];
    return (t) => {
      if (t <= 0) return 1;
      const n = ts.length;
      if (t >= ts[n - 1]) { const s = (ln[n - 1] - ln[n - 2]) / (ts[n - 1] - ts[n - 2]); return Math.exp(ln[n - 1] + s * (t - ts[n - 1])); }
      let i = 1; while (t > ts[i]) i++;
      const w = (t - ts[i - 1]) / (ts[i] - ts[i - 1]);
      return Math.exp(ln[i - 1] + w * (ln[i] - ln[i - 1]));
    };
  }
  function parOIS(df, tenor, start = 0) {
    const n = Math.max(1, Math.round(tenor)); let prev = start, ann = 0, last = start;
    for (let k = 1; k <= n; k++) { const p = start + tenor * k / n; ann += (p - prev) * ACT360 * df(p); prev = p; last = p; }
    return { rate: (df(start) - df(last)) / ann, annuity: ann };
  }
  const npdf = (x) => Math.exp(-0.5 * x * x) / Math.sqrt(2 * Math.PI);
  const ncdf = (x) => { const t = 1 / (1 + 0.2316419 * Math.abs(x)); const d = 0.3989423 * Math.exp(-x * x / 2); const p = d * t * (0.3193815 + t * (-0.3565638 + t * (1.781478 + t * (-1.821256 + t * 1.330274)))); return x > 0 ? 1 - p : p; };
  function bachelier(F, K, vol, T, call) { if (T <= 0 || vol <= 0) return Math.max(0, call ? F - K : K - F); const s = vol * Math.sqrt(T), d = (F - K) / s; return call ? (F - K) * ncdf(d) + s * npdf(d) : (K - F) * ncdf(-d) + s * npdf(d); }
  function modDur(y, T) { // semi-annual par bond modified duration
    if (T <= 0) return 0; const n = Math.max(1, Math.round(T * 2)), c = y / 2; let pv = 0, w = 0;
    for (let k = 1; k <= n; k++) { const cf = c + (k === n ? 1 : 0), disc = Math.pow(1 + y / 2, -k); pv += cf * disc; w += (k / 2) * cf * disc; }
    return (w / pv) / (1 + y / 2);
  }

  // Curves built from the data file
  let U = null; // { par(t), df(t) }
  let S = null; // SOFR { df(t), par(t) }
  function buildCurves() {
    const pts = Object.entries(R.ust.points).map(([k, v]) => [parseFloat(k), v]).sort((a, b) => a[0] - b[0]);
    const f = monotone(pts.map((p) => p[0]), pts.map((p) => p[1]));
    U = { par: (t) => (t > 30 ? f(30) : f(t)), pts, df: dfCurve(R.ust.df_grid) };
    if (R.sofr_curve) {
      const df = dfCurve(R.sofr_curve.df_grid);
      S = { df, par: (t, start = 0) => parOIS(df, t, start).rate, ann: (t, start = 0) => parOIS(df, t, start).annuity,
        estFrom: R.sofr_curve.estimated_from, spreadEnd: R.sofr_curve.swap_spread_at_end_bp };
    }
  }
  const RATING_ORDER = ["AAA", "AA+", "AA", "AA-", "A+", "A", "A-", "BBB+", "BBB", "BBB-"];
  function ratingOAS(r) { // bp; notches interpolated between ICE BofA rating buckets
    const g = R.credit.ratings, v = (k) => (g[k] ? g[k].oas_bp : null);
    const base = { "AAA": v("AAA"), "AA": v("AA"), "A": v("A"), "BBB": v("BBB") };
    const third = (a, b) => (a != null && b != null ? (b - a) / 3 : 0);
    const map = { "AAA": base.AAA, "AA+": base.AA - third(base.AAA, base.AA), "AA": base.AA, "AA-": base.AA + third(base.AA, base.A),
      "A+": base.A - third(base.AA, base.A), "A": base.A, "A-": base.A + third(base.A, base.BBB),
      "BBB+": base.BBB - third(base.A, base.BBB), "BBB": base.BBB, "BBB-": base.BBB + third(base.A, base.BBB) };
    return map[r];
  }
  function tenorMult(t) { // maturity-bucket OAS / index OAS, interpolated by bucket midpoint
    const b = Object.values(R.credit.buckets).filter((x) => x.mult).sort((a, c) => a.mid - c.mid);
    if (!b.length) return 1;
    if (t <= b[0].mid) return b[0].mult * Math.max(0.6, t / b[0].mid) + b[0].mult * (1 - Math.max(0.6, t / b[0].mid)) * 0.8;
    return monotone(b.map((x) => x.mid), b.map((x) => x.mult))(t);
  }
  const creditSpread = (rating, t) => { const o = ratingOAS(rating); return o == null ? null : o * tenorMult(t); };

  // ── Charts: multi-series line chart (numeric or date x) with crosshair tooltip ──
  const charts = [];
  function lineChart(opts) {
    const wrap = el("div", { class: "chart" }), tip = el("div", { class: "tip", role: "status" });
    wrap.appendChild(tip);
    const series = (opts.series || []).filter((s) => s.pts && s.pts.length > 1);
    if (!series.length) { wrap.appendChild(el("p", { class: "muted small" }, "No data.")); return wrap; }
    if (series.length > 1) wrap.prepend(el("div", { class: "legend" }, series.map((s, i) => el("span", null, s.markersOnly ? el("i", { style: `width:9px;height:9px;border:0;border-radius:50%;background:var(${s.color || "--c" + (i + 1)})` }) : el("i", { class: s.dash ? "dash" : "", style: `border-top-color:var(${s.color || "--c" + (i + 1)})` }), s.name))));
    charts.push(() => draw(wrap, tip, series, opts));
    return wrap;
  }
  function draw(wrap, tip, series, opts) {
    const W = Math.max(260, wrap.clientWidth || 600), H = opts.height || 220, P = { l: 44, r: 12, t: 10, b: 24 };
    const isDate = opts.x === "date";
    const X0 = (v) => (isDate ? new Date(v).getTime() : v);
    const all = series.flatMap((s) => s.pts.map((p) => [X0(p[0]), p[1]]));
    let xmin = Math.min(...all.map((p) => p[0])), xmax = Math.max(...all.map((p) => p[0]));
    let ymin = Math.min(...all.map((p) => p[1]), ...(opts.refs || []).map((r) => r.y)), ymax = Math.max(...all.map((p) => p[1]), ...(opts.refs || []).map((r) => r.y));
    const pad = (ymax - ymin) * 0.08 || Math.abs(ymax) * 0.05 || 1; ymin -= pad; ymax += pad;
    const X = (x) => P.l + ((x - xmin) / (xmax - xmin || 1)) * (W - P.l - P.r);
    const Yp = (y) => P.t + (1 - (y - ymin) / (ymax - ymin)) * (H - P.t - P.b);
    const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": opts.label || "chart" });
    const yfmt = opts.yfmt || ((v) => v.toFixed(2));
    for (let i = 0; i <= 4; i++) {
      const v = ymin + ((ymax - ymin) * i) / 4, y = Yp(v);
      svg.appendChild(svgEl("line", { x1: P.l, x2: W - P.r, y1: y, y2: y, stroke: css("--grid") }));
      const t = svgEl("text", { x: P.l - 6, y: y + 4, "text-anchor": "end", "font-size": 10, fill: css("--muted") }); t.textContent = yfmt(v); svg.appendChild(t);
    }
    const xt = opts.xticks || (isDate ? null : [0, 1, 2, 5, 10, 20, 30].filter((v) => v >= xmin && v <= xmax));
    if (xt) xt.forEach((v) => { const t = svgEl("text", { x: X(v), y: H - 6, "text-anchor": "middle", "font-size": 10, fill: css("--muted") }); t.textContent = (opts.xfmt || ((x) => x + "y"))(v); svg.appendChild(t); });
    else [xmin, (xmin + xmax) / 2, xmax].forEach((v, k) => { const t = svgEl("text", { x: X(v), y: H - 6, "text-anchor": ["start", "middle", "end"][k], "font-size": 10, fill: css("--muted") }); t.textContent = new Date(v).toISOString().slice(0, 7); svg.appendChild(t); });
    (opts.refs || []).forEach((r) => {
      svg.appendChild(svgEl("line", { x1: P.l, x2: W - P.r, y1: Yp(r.y), y2: Yp(r.y), stroke: css("--axis"), "stroke-dasharray": "4 4" }));
      if (r.label) { const t = svgEl("text", { x: P.l + 4, y: Yp(r.y) - 4, "font-size": 10, fill: css("--muted") }); t.textContent = r.label; svg.appendChild(t); }
    });
    series.forEach((s, i) => {
      const col = css(s.color || "--c" + (i + 1));
      const pts = s.pts.map((p) => [X0(p[0]), p[1]]);
      const solid = s.dashFrom != null ? pts.filter((p) => p[0] <= s.dashFrom) : pts;
      const dashed = s.dashFrom != null ? pts.filter((p) => p[0] >= (solid.length ? solid[solid.length - 1][0] : xmin)) : [];
      const path = (arr) => arr.map((p, k) => (k ? "L" : "M") + X(p[0]).toFixed(1) + "," + Yp(p[1]).toFixed(1)).join("");
      if (s.markersOnly) {
        s.pts.forEach((p, k) => { const c = svgEl("circle", { cx: X(X0(p[0])), cy: Yp(p[1]), r: 5, fill: col, "fill-opacity": 0.85, stroke: css("--surface"), "stroke-width": 1.5 }); const tt = svgEl("title", {}); tt.textContent = (s.labels && s.labels[k]) || ""; c.appendChild(tt); svg.appendChild(c); });
        return;
      }
      if (solid.length > 1) svg.appendChild(svgEl("path", { d: path(solid), fill: "none", stroke: col, "stroke-width": 2, "stroke-linejoin": "round", "stroke-dasharray": s.dash ? "5 4" : "" }));
      if (dashed.length > 1) svg.appendChild(svgEl("path", { d: path(dashed), fill: "none", stroke: col, "stroke-width": 2, "stroke-dasharray": "5 4" }));
      (s.markers ? pts : []).forEach((p) => svg.appendChild(svgEl("circle", { cx: X(p[0]), cy: Yp(p[1]), r: 3.5, fill: col, stroke: css("--surface"), "stroke-width": 2 })));
    });
    const cross = svgEl("line", { y1: P.t, y2: H - P.b, stroke: css("--ink-2"), visibility: "hidden" });
    svg.appendChild(cross);
    const hit = svgEl("rect", { x: P.l, y: 0, width: W - P.l - P.r, height: H, fill: "transparent", tabindex: 0 });
    svg.appendChild(hit);
    const ref = series[0].pts.map((p) => X0(p[0]));
    const near = (arr, x) => { let b = 0, bd = Infinity; arr.forEach((p, i) => { const d = Math.abs(X0(p[0]) - x); if (d < bd) { bd = d; b = i; } }); return arr[b]; };
    const show = (x) => {
      cross.setAttribute("x1", X(x)); cross.setAttribute("x2", X(x)); cross.setAttribute("visibility", "visible");
      const head = isDate ? new Date(x).toISOString().slice(0, 10) : (opts.xfmt || ((v) => v + "y"))(Math.round(x * 100) / 100);
      tip.replaceChildren(el("div", { class: "muted" }, head), ...series.map((s, i) => { const p = near(s.pts, x); return el("div", null, el("span", { style: `display:inline-block;width:12px;border-top:2px solid var(${s.color || "--c" + (i + 1)});margin-right:6px;vertical-align:middle` }), el("b", null, (opts.tfmt || yfmt)(p[1])), series.length > 1 ? el("span", { class: "muted" }, "  " + s.name) : null); }));
      tip.style.display = "block";
      const rect = svg.getBoundingClientRect(), sc = rect.width / W;
      tip.style.left = Math.min(Math.max(X(x) * sc - tip.offsetWidth / 2, 0), rect.width - tip.offsetWidth) + "px"; tip.style.top = "0px";
    };
    let kI = ref.length - 1;
    hit.addEventListener("pointermove", (e) => { const r = svg.getBoundingClientRect(); const xv = xmin + ((e.clientX - r.left) / r.width * W - P.l) / (W - P.l - P.r) * (xmax - xmin); show(X0(near(series[0].pts, xv)[0])); });
    hit.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); tip.style.display = "none"; });
    hit.addEventListener("focus", () => show(ref[kI]));
    hit.addEventListener("keydown", (e) => { if (e.key === "ArrowLeft") kI = Math.max(0, kI - 1); else if (e.key === "ArrowRight") kI = Math.min(ref.length - 1, kI + 1); else return; e.preventDefault(); show(ref[kI]); });
    wrap.querySelectorAll("svg").forEach((n) => n.remove());
    wrap.appendChild(svg);
  }
  function drawCharts() { charts.forEach((f) => f()); }
  let rz; window.addEventListener("resize", () => { clearTimeout(rz); rz = setTimeout(drawCharts, 150); });

  // ── Sections ──
  function tiles() {
    const p = R.policy, t = (lab, v, s) => el("div", { class: "card tile" }, el("p", { class: "label" }, lab), el("div", { class: "v" }, v), s ? el("div", { class: "s" }, s) : null);
    const u = Object.fromEntries(R.ust.table.map((x) => [x.tenor, x]));
    const e = R.eibor;
    const e3 = e && e.rates["3M"];
    return el("div", { class: "grid g4" },
      t("Fed target range", p.fed_lower != null ? `${p.fed_lower.toFixed(2)}–${p.fed_upper.toFixed(2)}%` : "—", `IORB ${p.iorb != null ? p.iorb.toFixed(2) + "%" : "—"} · CBUAE base rate anchored to IORB`),
      t("SOFR (overnight)", p.sofr != null ? p.sofr.toFixed(2) + "%" : "—", `30d avg ${p.sofr30 ? p.sofr30.toFixed(3) : "—"}% · 90d ${p.sofr90 ? p.sofr90.toFixed(3) : "—"}%`),
      t("EIBOR 3M", e3 ? pct(e3, 3) : "n/a", e ? `fixing ${e.fixing_date}${R.eibor_stale_days > 3 ? " · " + R.eibor_stale_days + "d old" : ""}` : "not available today (source blocked; retried daily)"),
      t("UST 2Y / 10Y / 30Y", u["2Y"] ? `${pct(u["2Y"].yield)} · ${pct(u["10Y"].yield)} · ${pct(u["30Y"].yield)}` : "—", u["10Y"] ? `10Y 1d ${bp(u["10Y"].d1 * 1e4)} · 1m ${bp(u["10Y"].m1 * 1e4)}` : ""));
  }

  function deskNote() {
    const n = R.desk_note; if (!n) return [];
    return section("Desk note", "AI summary of today's data (Gemini); figures come only from the data on this page.",
      el("div", { class: "card" }, el("h3", null, n.headline), el("p", { class: "ink2", style: "margin:0 0 8px" }, n.summary),
        el("div", { class: "grid g2" }, el("div", null, el("p", { class: "label" }, "Issuance window"), el("p", { style: "margin:0" }, n.issuance_window)),
          el("div", null, el("p", { class: "label" }, "Hedging bias"), el("p", { style: "margin:0" }, n.hedging_bias))),
        el("div", { class: "grid g2", style: "margin-top:8px" }, el("div", null, el("p", { class: "label" }, "Watch"), el("ul", { class: "clean" }, (n.watch || []).map((w) => el("li", null, w)))),
          el("div", null, el("p", { class: "label" }, "Risks"), el("ul", { class: "clean" }, (n.risks || []).map((w) => el("li", null, w)))))));
  }

  function aedBasis() { // EIBOR 3M minus SOFR 3M forward-equivalent (decimal); user override wins
    const o = store.get("aedBasisBp", null); if (o != null && o !== "") return { v: Number(o) / 1e4, src: "your override" };
    if (R.eibor && R.eibor.rates["3M"] && S) { const s3 = (S.df(0) / S.df(0.25) - 1) / (0.25 * ACT360); return { v: R.eibor.rates["3M"] - s3, src: `EIBOR 3M − SOFR 3M (${R.eibor.fixing_date})` }; }
    return { v: null, src: "needs EIBOR fixing" };
  }

  function curvesSection() {
    const ust = [], sofr = [], aed = [], grid = [];
    for (let t = 0.25; t <= 30.001; t += 0.25) grid.push(+t.toFixed(2));
    grid.forEach((t) => ust.push([t, U.par(t) * 100]));
    const ab = aedBasis();
    if (S) [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 25, 30].forEach((t) => { const r = S.par(t); sofr.push([t, r * 100]); if (ab.v != null) aed.push([t, (r + ab.v) * 100]); });
    const series = [{ name: "UST par", pts: ust }, S ? { name: `SOFR OIS (futures to ${S.estFrom - 1}y, then est.)`, pts: sofr, dashFrom: S.estFrom - 1, markers: true } : null,
      aed.length ? { name: "AED IRS est. (SOFR + EIBOR basis)", pts: aed, dash: true } : null].filter(Boolean);
    const tenors = [["1M", 1 / 12], ["3M", 0.25], ["6M", 0.5], ["1Y", 1], ["2Y", 2], ["3Y", 3], ["5Y", 5], ["7Y", 7], ["10Y", 10], ["12Y", 12], ["15Y", 15], ["20Y", 20], ["25Y", 25], ["30Y", 30]];
    const tbl = Object.fromEntries(R.ust.table.map((x) => [x.tenor, x]));
    const eib = R.eibor ? R.eibor.rates : {};
    const eMap = { "1M": eib["1M"], "3M": eib["3M"], "6M": eib["6M"], "1Y": eib["12M"] };
    const rows = tenors.map(([lab, t]) => {
      const u = U.par(t), s = S && t >= 1 ? S.par(t) : null, row = tbl[lab];
      return el("tr", null, el("td", null, lab), el("td", { class: "num" }, pct(u, 3)),
        el("td", { class: "num" }, row ? bp(row.d1 * 1e4) : "—"), el("td", { class: "num" }, row ? bp(row.m1 * 1e4) : "—"), el("td", { class: "num" }, row ? bp(row.y1 * 1e4) : "—"),
        el("td", { class: "num" }, s != null ? pct(s, 3) + (t >= S.estFrom ? "*" : "") : "—"), el("td", { class: "num" }, s != null ? bp((s - u) * 1e4) : "—"),
        el("td", { class: "num" }, eMap[lab] ? pct(eMap[lab], 3) : (s != null && ab.v != null ? pct(s + ab.v, 3) + "*" : "—")));
    });
    return section("Curves — UST, SOFR OIS, AED", "Standard tenors 1M–30Y. Any non-standard tenor: use the pricing tool below (monotone-cubic interpolation; flat-forward extrapolation beyond 30Y).",
      el("div", { class: "card" }, lineChart({ series, height: 260, yfmt: (v) => v.toFixed(2) + "%", label: "Yield curves" }),
        el("p", { class: "note" }, S ? `SOFR OIS = annual-pay par swaps bootstrapped from 3M SOFR futures (CME, via Yahoo) to ${S.estFrom - 1}y; beyond that UST par + ${S.spreadEnd}bp (swap spread at the last futures tenor, held flat — an estimate; override in the pricer). No futures convexity adjustment (a few bp by year 5).` : "SOFR futures unavailable today.")),
      el("div", { class: "card scroll", style: "margin-top:12px" }, el("table", null,
        el("thead", null, el("tr", null, ["Tenor", "UST par", "1d", "1m", "1y", "SOFR OIS", "Swap − UST", "AED (EIBOR/IRS)"].map((h, i) => el("th", { class: i ? "num" : "" }, h)))),
        el("tbody", null, rows)), el("p", { class: "note" }, "* estimate. AED beyond 1Y = SOFR OIS + AED basis (" + ab.src + "); AED long-end swap quotes are not freely published.")));
  }

  function historySection() {
    const sn = R.ust.snapshots, toPts = (o) => Object.entries(o).map(([k, v]) => [parseFloat(k), v * 100]).sort((a, b) => a[0] - b[0]);
    const today = U.pts.map((p) => [p[0], p[1] * 100]);
    const cm = R.curve_metrics || {};
    const metricRows = Object.entries(cm).map(([k, v]) => el("tr", null, el("td", null, k), el("td", { class: "num" }, (v.bp >= 0 ? "+" : "") + v.bp + "bp"), el("td", { class: "num" }, bp(v.m1_bp)), el("td", { class: "num" }, v.y1_bp != null ? bp(v.y1_bp) : "—"), el("td", { class: "num" }, v.pct5y != null ? String(v.pct5y) : "—")));
    const h = R.ust.history || {};
    return section("Curve history & shape", "Today's UST curve against past snapshots; shape metrics with 5-year percentile.",
      el("div", { class: "grid g2" },
        el("div", { class: "card" }, el("p", { class: "label" }, "UST curve: today vs 1M and 1Y ago"),
          lineChart({ series: [{ name: "Today", pts: today, markers: true }, { name: "1M ago", pts: toPts(sn["1M"] || {}) }, { name: "1Y ago", pts: toPts(sn["1Y"] || {}) }], height: 230, yfmt: (v) => v.toFixed(2) + "%" })),
        el("div", { class: "card" }, el("p", { class: "label" }, "UST 2Y / 10Y / 30Y, 2 years"),
          lineChart({ x: "date", series: [{ name: "2Y", pts: h["2Y"] || [] }, { name: "10Y", pts: h["10Y"] || [] }, { name: "30Y", pts: h["30Y"] || [] }], height: 230, yfmt: (v) => v.toFixed(2) + "%" }))),
      el("div", { class: "card scroll", style: "margin-top:12px" }, el("table", null, el("thead", null, el("tr", null, ["Metric", "Now", "1m", "1y", "5y pctile"].map((x, i) => el("th", { class: i ? "num" : "" }, x)))), el("tbody", null, metricRows))));
  }

  function forwardsSection() {
    const pp = R.policy_path || [], ph = Object.fromEntries((R.policy_path_hist || []).map((x) => [x.month, x]));
    const toX = (m) => m + "-15";
    const path = pp.map((x) => [toX(x.month), x.rate * 100]);
    const w1 = pp.filter((x) => ph[x.month] && ph[x.month].w1 != null).map((x) => [toX(x.month), ph[x.month].w1 * 100]);
    const m1 = pp.filter((x) => ph[x.month] && ph[x.month].m1 != null).map((x) => [toX(x.month), ph[x.month].m1 * 100]);
    const strip = (R.sofr_curve ? R.sofr_curve.contracts : []).filter((c) => c.price && (c.volume || 0) >= 100).map((c) => [c.start, c.rate * 100]);
    const fw = R.forwards;
    const effr = R.policy.effr;
    const last = pp[pp.length - 1];
    const fwdTable = fw ? el("div", { class: "card scroll", style: "margin-top:12px" },
      el("p", { class: "label" }, "Forward-starting SOFR OIS par rates (start → tenor)"),
      el("table", null, el("thead", null, el("tr", null, el("th", { class: "sticky" }, "Start \\ Tenor"), fw.tenors.map((t) => el("th", { class: "num" }, t + "Y")))),
        el("tbody", null, fw.starts.map((s, i) => el("tr", null, el("td", { class: "sticky" }, s === 0 ? "Spot" : s < 1 ? s * 12 + "M fwd" : s + "Y fwd"), fw.rates[i].map((v, j) => el("td", { class: "num", title: i ? "vs spot " + bp((v - fw.rates[0][j]) * 1e4, 1) : "" }, pct(v, 3))))))),
      el("p", { class: "note" }, "Forward premium = forward minus spot for the same tenor: the carry cost of locking a rate today for a deal that prices later.")) : null;
    return section("Policy path & forward curve", "Market-implied: Fed funds futures (monthly average EFFR) and 3M SOFR futures. These are the market's priced forecast, not an opinion.",
      el("div", { class: "grid g2" },
        el("div", { class: "card" }, el("p", { class: "label" }, "Fed funds futures implied path" + (last ? ` · ${last.month}: ${pct(last.rate)} (${bp(last.chg_bp)} vs EFFR)` : "")),
          lineChart({ x: "date", series: [{ name: "Today", pts: path, markers: true }, { name: "1W ago", pts: w1 }, { name: "1M ago", pts: m1 }], height: 220, yfmt: (v) => v.toFixed(2) + "%", refs: effr != null ? [{ y: effr, label: "EFFR now" }] : [] })),
        el("div", { class: "card" }, el("p", { class: "label" }, "3M SOFR futures strip (implied 3M rate by start date)"),
          lineChart({ x: "date", series: [{ name: "SOFR 3M fwd", pts: strip, markers: true }], height: 220, yfmt: (v) => v.toFixed(2) + "%" }))), fwdTable);
  }

  function creditSection() {
    const c = R.credit, tenors = [1, 2, 3, 5, 7, 10, 15, 20, 30];
    const curves = ["AAA", "AA", "A", "BBB"].filter((r) => c.ratings[r]).map((r) => ({ name: r, pts: tenors.map((t) => [t, creditSpread(r, t)]) }));
    const em = c.em || {};
    const prem = c.em_hg_premium_bp;
    const greRows = c.gres.map((g) => el("tr", null, el("td", null, g.name), el("td", null, g.sector), el("td", null, g.bucket),
      ...[3, 5, 7, 10, 30].map((t) => { const s = creditSpread(g.bucket, t); return el("td", { class: "num" }, s == null ? "—" : Math.round(s + (prem || 0)) + "bp"); })));
    const emRows = Object.values(em).map((x) => el("tr", null, el("td", null, x.label), el("td", { class: "num" }, x.oas_bp + "bp"), el("td", { class: "num" }, bp(x.m1_bp)), el("td", { class: "num" }, String(x.pct5y))));
    const ratRows = Object.entries(c.ratings).map(([k, x]) => el("tr", null, el("td", null, "US corp " + k), el("td", { class: "num" }, x.oas_bp + "bp"), el("td", { class: "num" }, bp(x.m1_bp)), el("td", { class: "num" }, String(x.pct5y))));
    return section("Credit curves by rating & GRE indicative spreads", "ICE BofA option-adjusted spreads (FRED). Rating × tenor grid = rating OAS scaled by the maturity-bucket term structure. GRE spreads add the EM high-grade premium over US IG.",
      el("div", { class: "grid g2" },
        el("div", { class: "card" }, el("p", { class: "label" }, "Spread over UST by rating and tenor (bp)"), lineChart({ series: curves, height: 230, yfmt: (v) => v.toFixed(0) + "bp" })),
        el("div", { class: "card scroll" }, el("p", { class: "label" }, "Spread levels"), el("table", null, el("thead", null, el("tr", null, ["Index", "OAS", "1m", "5y pctile"].map((x, i) => el("th", { class: i ? "num" : "" }, x)))), el("tbody", null, ratRows, emRows)),
          prem != null ? el("p", { class: "note" }, `EM high-grade premium over US IG: ${prem}bp (used as the default GCC/GRE adjustment in the pricer).`) : null)),
      el("div", { class: "card scroll", style: "margin-top:12px" }, el("p", { class: "label" }, "UAE GRE indicative new-issue spread over UST (before new-issue concession)"),
        el("table", null, el("thead", null, el("tr", null, ["Issuer", "Sector", "Rating bucket*", "3Y", "5Y", "7Y", "10Y", "30Y"].map((x, i) => el("th", { class: i > 2 ? "num" : "" }, x)))), el("tbody", null, greRows)),
        el("p", { class: "note" }, "* Indicative rating bucket — verify current ratings. Model spreads from index data, not live quotes for these issuers' bonds (those need Bloomberg/Refinitiv). Calibrate in the pricer with an observed spread if you have one.")),
      el("div", { class: "card", style: "margin-top:12px" }, el("p", { class: "label" }, "EM high grade, EMEA and US IG OAS — 2 years"),
        lineChart({ x: "date", series: [em.EM_HG ? { name: "EM high grade", pts: em.EM_HG.history } : null, em.EM_EMEA ? { name: "EMEA corp", pts: em.EM_EMEA.history } : null, c.ratings.AA ? { name: "US AA", pts: c.ratings.AA.history } : null].filter(Boolean), height: 220, yfmt: (v) => v.toFixed(0) + "bp" })));
  }

  // ── Pricing & hedge solver ──
  const STD_SWAP = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 25, 30], UST_BENCH = [2, 3, 5, 7, 10, 20, 30];
  function solverSection() {
    const st = Object.assign({ tenor: 7, ccy: "USD", issuer: "ADNOC", rating: "AA", instr: "fixed", amount: 500, months: 0, nic: 10, adj: R.credit.em_hg_premium_bp != null ? R.credit.em_hg_premium_bp : 0, spreadOv: "", aedBasisBp: store.get("aedBasisBp", ""), certainty: "high", view: "neutral", obs: "", csrc: "model" }, store.get("solver", {}));
    const out = el("div");
    const inp = (lab, key, type, attrs, opts) => {
      const ctl = type === "select" ? el("select", { "aria-label": lab }, opts.map(([v, t]) => el("option", { value: v }, t))) : el("input", Object.assign({ type, "aria-label": lab }, attrs || {}));
      ctl.value = st[key];
      ctl.addEventListener("input", () => { st[key] = type === "number" ? (ctl.value === "" ? "" : Number(ctl.value)) : ctl.value; if (key === "issuer") { const g = R.credit.gres.find((x) => x.name === st.issuer); if (g) { st.rating = g.bucket; form.querySelector('[aria-label="Rating"]').value = g.bucket; } } if (key === "aedBasisBp") store.set("aedBasisBp", st.aedBasisBp); store.set("solver", st); compute(); });
      return el("label", null, lab, ctl);
    };
    const form = el("div", { class: "form" },
      inp("Tenor (years, any)", "tenor", "number", { min: 0.25, max: 40, step: 0.25 }),
      inp("Currency", "ccy", "select", null, [["USD", "USD"], ["AED", "AED"]]),
      inp("Issuer", "issuer", "select", null, [...R.credit.gres.map((g) => [g.name, g.name]), ["Custom", "Custom (use rating)"]]),
      inp("Rating", "rating", "select", null, RATING_ORDER.map((r) => [r, r])),
      inp("Instrument", "instr", "select", null, [["fixed", "Fixed-rate bond / sukuk"], ["frn", "FRN / floating loan"], ["fix2float", "Fixed bond, want floating"]]),
      inp("Amount (USD mn eq.)", "amount", "number", { min: 1, step: 50 }),
      inp("Months until pricing / drawdown", "months", "number", { min: 0, max: 36, step: 1 }),
      inp("New-issue concession (bp)", "nic", "number", { step: 1 }),
      inp("GCC/GRE adjustment (bp)", "adj", "number", { step: 1 }),
      inp("Credit spread basis", "csrc", "select", null, [["model", "Index model (rating grid)"], ["comps", "UAE issuance comps curve"]]),
      inp("Observed spread vs UST (bp, optional)", "obs", "number", { step: 1 }),
      inp("Swap spread beyond futures (bp, optional)", "spreadOv", "number", { step: 1 }),
      inp("AED basis over SOFR (bp, optional)", "aedBasisBp", "number", { step: 1 }),
      inp("Certainty of transaction", "certainty", "select", null, [["high", "High"], ["medium", "Medium"], ["low", "Low"]]),
      inp("Your rate view", "view", "select", null, [["neutral", "Neutral"], ["up", "Rates up"], ["down", "Rates down"]]));
    function compute() {
      const T = Math.max(0.25, Number(st.tenor) || 1), fs = Math.max(0, Number(st.months) || 0) / 12;
      const ust = T <= 30 ? U.par(T) : U.par(30) + (U.par(30) - U.par(25)) * 0; // flat beyond 30y
      let swap = S ? S.par(T) : null, swapFwd = S ? S.par(T, fs) : null, ann = S ? S.ann(T, fs) : null;
      if (S && st.spreadOv !== "" && T >= S.estFrom) { const adjS = Number(st.spreadOv) / 1e4 - S.spreadEnd / 1e4; swap += adjS; swapFwd += adjS; }
      const ab = aedBasis();
      const comps = compsSpread(st.rating, T);
      const useComps = st.csrc === "comps" && comps;
      const g = st.obs !== "" && st.obs != null ? Number(st.obs) : useComps ? comps.v : creditSpread(st.rating, T) + Number(st.adj || 0);
      const fwdPrem = swapFwd != null ? swapFwd - swap : 0;
      const ustFwd = ust + fwdPrem;
      const allIn = ustFwd + (g + Number(st.nic || 0)) / 1e4;
      const iSpread = swapFwd != null ? allIn - swapFwd : null;
      const aedSwap = swapFwd != null && ab.v != null ? swapFwd + ab.v : null;
      const aedAllIn = aedSwap != null ? aedSwap + iSpread : null;
      const dur = modDur(allIn, T), amt = Number(st.amount || 0) * 1e6, dv01 = amt * dur * 1e-4;
      const move = R.liquidity && R.liquidity.move ? R.liquidity.move : null;
      const vol = move ? move.value / 1e4 : 0.009; // MOVE (bp normal vol) as proxy
      const horizon = Math.max(fs, 1 / 52);
      const sig = vol * Math.sqrt(horizon);
      const stdSwap = STD_SWAP.includes(Math.round(T * 100) / 100), stdBench = UST_BENCH.includes(Math.round(T * 100) / 100);
      const lo = UST_BENCH.filter((b) => b <= T).pop(), hi = UST_BENCH.find((b) => b >= T);
      const cards = [
        ["UST yield (interp.)", pct(ust, 3), stdBench ? "on-the-run benchmark tenor" : `interpolated between ${lo || "—"}Y and ${hi || "—"}Y`],
        ["SOFR OIS swap" + (fs ? ` (${st.months}M fwd)` : ""), swapFwd != null ? pct(swapFwd, 3) : "—", S && T >= S.estFrom ? "estimate (beyond futures strip)" : "futures-implied"],
        ["Credit spread vs UST", Math.round(g) + "bp", st.obs !== "" && st.obs != null ? "your observed level" : useComps ? `UAE ${comps.g} comps curve (n=${comps.n}, ±${comps.rmse}bp)` : `model: ${st.rating} grid + ${st.adj}bp GCC adj.` + (st.csrc === "comps" && !comps ? " (no comps curve for this rating yet)" : "")],
        ["UAE comps-implied spread", comps ? Math.round(comps.v) + "bp" : "—", comps ? `fit to ${comps.n} UAE ${comps.g}-range deals; model gives ${Math.round(creditSpread(st.rating, T) + Number(st.adj || 0))}bp` : "not enough verified deals for this rating yet"],
        ["All-in fixed yield (USD)", pct(allIn, 3), `UST${fs ? " fwd" : ""} + spread + ${st.nic}bp NIC`],
        ["Floating equivalent", iSpread != null ? "SOFR + " + Math.round(iSpread * 1e4) + "bp" : "—", "spread over SOFR swaps (I-spread)"],
        ["AED fixed (est.)", aedAllIn != null ? pct(aedAllIn, 3) : "—", ab.v != null ? `AED IRS ${pct(aedSwap, 3)} + I-spread; basis ${Math.round(ab.v * 1e4)}bp (${ab.src})` : "needs EIBOR or a basis override"],
        ["Modified duration", dur.toFixed(2), "semi-annual par bond at all-in yield"],
        ["DV01 of the deal", money(dv01), `per bp on $${st.amount}mn`],
        ["1σ rate move to pricing", Math.round(sig * 1e4) + "bp ≈ " + money(sig * 1e4 * dv01), `MOVE ${move ? move.value : "—"} as normal vol over ${fs ? st.months + "M" : "1 week"}`],
        ["Tenor liquidity", stdSwap ? "Standard swap tenor" : "Non-standard", stdSwap ? "tightest bid/offer; quote directly" : `price/hedge off ${STD_SWAP.filter((b) => b <= T).pop() || 1}Y & ${STD_SWAP.find((b) => b >= T) || 30}Y`],
      ];
      out.replaceChildren(el("div", { class: "out" }, cards.map(([a, b, c]) => el("div", { class: "card" }, el("p", { class: "label" }, a), el("div", { class: "v" }, b), el("div", { class: "note", style: "margin:2px 0 0" }, c)))),
        hedgeAdvice({ T, fs, ust, swap, swapFwd, ann, allIn, iSpread, dv01, vol, sig, fwdPrem, lo, hi, stdSwap, amt, st }));
    }
    compute();
    return section("Pricing & hedge solver", "Pick any tenor (including broken dates). Your inputs are saved in this browser only.", el("div", { class: "card" }, form, out));
  }

  function hedgeAdvice(x) {
    const { T, fs, swap, swapFwd, ann, dv01, vol, sig, fwdPrem, st } = x;
    if (!S) return el("p", { class: "note" }, "Hedge analysis needs the SOFR curve (unavailable today).");
    const sofr = R.policy.sofr / 100;
    const ustRow = R.ust.table.reduce((b, r) => (Math.abs(r.t - T) < Math.abs(b.t - T) ? r : b), R.ust.table[0]);
    const lvl = ustRow.pct5y, movePct = R.liquidity && R.liquidity.move ? R.liquidity.move.pct2y : null;
    const pp = R.policy_path || [], path12 = pp.length ? pp[Math.min(11, pp.length - 1)].chg_bp : null;
    const futs = (R.tsy_futures || []).slice().sort((a, b) => Math.abs(a.tenor - T) - Math.abs(b.tenor - T));
    const fut = futs[0];
    const rows = [], why = [];
    const lockCost = fwdPrem * 1e4;
    // ATM payer/receiver swaption on the forward swap, expiring at pricing date (Bachelier)
    const Texp = Math.max(fs, 1 / 12);
    const swpUp = ann * vol * Math.sqrt(Texp) / Math.sqrt(2 * Math.PI); // fraction of notional
    const swpRun = swpUp / ann * 1e4; // bp running
    let pick = null;
    if (st.instr === "fixed") {
      rows.push(["Forward-starting payer swap / rate lock", `lock ${pct(swapFwd, 3)}`, `${lockCost >= 0 ? "costs" : "earns"} ${Math.abs(lockCost).toFixed(1)}bp forward drift vs spot`, "Obligation; hedges swap rate — leaves UST/swap-spread and credit spread open."]);
      if (fut) { const n = Math.round(dv01 / fut.dv01); rows.push([`Treasury futures short (${fut.code} ${fut.name})`, `≈ ${n.toLocaleString()} contracts`, `DV01 ≈ ${money(fut.dv01)}/contract (approx. CTD duration ${fut.ctd_dur})`, "Matches the UST benchmark the bond prices off; roll + CTD basis; daily margin."]); }
      rows.push(["Payer swaption (ATM fwd)", `${(swpUp * 1e4).toFixed(0)}bp upfront ≈ ${swpRun.toFixed(1)}bp p.a.`, `${money(swpUp * x.amt)}; breakeven: rates up > ${swpRun.toFixed(1)}bp`, "No obligation: right choice when the deal may not happen."]);
      rows.push(["No hedge", "—", `1σ risk ≈ ${Math.round(sig * 1e4)}bp = ${money(sig * 1e4 * dv01)}`, "Keeps upside if rates fall before pricing."]);
      if (st.certainty === "low") { pick = "Payer swaption"; why.push(`Deal certainty is low, so an obligation-free hedge fits: ${swpRun.toFixed(1)}bp p.a. premium vs ${Math.round(sig * 1e4)}bp 1σ move.`); }
      else if (fs < 0.05) { pick = "No pre-hedge needed"; why.push("Pricing is imminent: execution risk is intraday. Hedge with a T-lock or futures only if the book-build takes days."); }
      else if (st.view === "up" || (lvl != null && lvl < 40)) { pick = "Lock now (T-lock / futures, or forward-start swap if swapping to floating)"; why.push(`Rate level ${lvl != null ? "is at the " + lvl + "th pctile of 5y" : "is low"}${st.view === "up" ? " and your view is rates up" : ""}; locking costs ${lockCost.toFixed(1)}bp drift vs ${Math.round(sig * 1e4)}bp 1σ.`); }
      else if (st.view === "down" && lvl != null && lvl > 70) { pick = "Stay unhedged or hedge ≤25%"; why.push(`Rates are at the ${lvl}th pctile of 5y and your view is down; a full lock gives up that move.`); }
      else { pick = "Partial lock (≈50%) via T-lock/futures"; why.push(`Neutral view: halving exposure cuts the 1σ risk to ${money(sig * 1e4 * dv01 / 2)} at ${(lockCost / 2).toFixed(1)}bp drift.`); }
      why.push("A bond priced as UST + spread is best pre-hedged with Treasuries (T-lock/futures): a swap hedge adds swap-spread basis (UST − SOFR is " + Math.round((swap - x.ust) * 1e4) + "bp at this tenor).");
      if (movePct != null) why.push(`Option pricing: MOVE is at the ${movePct}th pctile of 2y — options are ${movePct < 35 ? "cheap" : movePct > 70 ? "expensive" : "fairly priced"} vs history.`);
    } else if (st.instr === "frn") {
      const carry = (swap - sofr) * 1e4;
      const K = swap + 0.005;
      let capPrem = 0, floorK = null;
      const n = Math.round(T * 4), qs = [];
      for (let i = 1; i <= n; i++) { const t0 = (i - 1) / 4 + fs, t1 = i / 4 + fs, F = (S.df(t0) / S.df(t1) - 1) / (0.25 * ACT360); qs.push({ t0, t1, F }); capPrem += 0.25 * ACT360 * S.df(t1) * bachelier(F, K, vol, Math.max(t0, 1 / 365), true); }
      let lo = 0, hi = swap; for (let it = 0; it < 50; it++) { const mid = (lo + hi) / 2; let fp = 0; qs.forEach((q) => { fp += 0.25 * ACT360 * S.df(q.t1) * bachelier(q.F, mid, vol, Math.max(q.t0, 1 / 365), false); }); if (fp > capPrem) hi = mid; else lo = mid; floorK = mid; }
      const annT = S.ann(T, fs), capRun = capPrem / annT * 1e4;
      rows.push(["Pay-fixed SOFR swap", `fix at ${pct(swapFwd, 3)}`, `carry vs SOFR today ${bp(carry, 1)} (${carry < 0 ? "positive carry: locks below current floating" : "costs carry now"})`, "Cheapest certainty; breakage cost if prepaid."]);
      rows.push([`Cap at ${pct(K, 2)} (swap + 50bp)`, `${capRun.toFixed(1)}bp p.a.`, `${money(capPrem * x.amt)} upfront`, "Pays only if SOFR rises; keeps benefit of cuts; no breakage."]);
      rows.push([`Zero-cost collar: cap ${pct(K, 2)} / floor ${pct(floorK, 2)}`, "≈0 premium", "floor sold funds the cap", "Rate band; gives up cuts below the floor."]);
      rows.push(["Stay floating", "—", `market-implied average = swap rate ${pct(swap, 3)}; 1σ band ±${Math.round(vol * Math.sqrt(T / 2) * 1e4)}bp`, "Benefits if cuts exceed what's priced."]);
      if (carry < 0 && st.view !== "down") { pick = "Pay-fixed swap"; why.push(`Curve is inverted at this tenor: fixing at ${pct(swapFwd, 3)} is below SOFR ${pct(sofr, 2)} — positive carry from day one.`); }
      else if (st.certainty === "low") { pick = "Cap"; why.push("Low certainty the debt stays outstanding: a cap has no breakage cost."); }
      else if (st.view === "down") { pick = "Collar or stay floating"; why.push(`Your view is lower rates; futures price ${path12 != null ? bp(path12) : "—"} over 12m. A collar keeps some benefit while capping risk.`); }
      else if (movePct != null && movePct < 35) { pick = "Cap"; why.push(`Vol is cheap (MOVE ${movePct}th pctile): ${capRun.toFixed(1)}bp p.a. buys protection while keeping upside.`); }
      else { pick = "Pay-fixed swap (or 50–75% hedge ratio)"; why.push(`Fixing costs ${bp(carry, 1)} carry vs SOFR today; removes ${Math.round(vol * Math.sqrt(T / 2) * 1e4)}bp 1σ uncertainty.`); }
    } else {
      const coupon = x.allIn, margin = (coupon - swapFwd) * 1e4;
      rows.push(["Receive-fixed SOFR swap", `SOFR + ${Math.round(margin)}bp`, `receive ${pct(swapFwd, 3)}, pay SOFR`, "Converts fixed coupon to floating; benefits if SOFR averages below the swap rate."]);
      rows.push(["Receiver swaption (ATM fwd)", `${swpRun.toFixed(1)}bp p.a.`, `${money(swpUp * x.amt)} upfront`, "Option to swap to floating later if rates fall."]);
      rows.push(["Keep fixed", "—", `coupon ${pct(coupon, 3)}`, "Certainty; no swap credit lines needed."]);
      if (st.view === "down" || (path12 != null && path12 > 0 && st.view !== "up")) { pick = "Receive-fixed swap"; why.push(`Futures price ${path12 != null ? bp(path12) : "—"} over 12m; swapping to SOFR + ${Math.round(margin)}bp wins if realised SOFR averages below ${pct(swapFwd, 3)}.`); }
      else { pick = "Keep fixed"; why.push("Without a view that rates fall faster than priced, floating only adds volatility."); }
    }
    if (!x.stdSwap) { const a = STD_SWAP.filter((b) => b <= T).pop() || 1, b = STD_SWAP.find((v) => v >= T) || 30, w = b === a ? 1 : (b - T) / (b - a); why.push(`Non-standard tenor: split the hedge by DV01 — ${Math.round(w * 100)}% in ${a}Y and ${Math.round((1 - w) * 100)}% in ${b}Y (liquid points), then roll or unwind at pricing.`); }
    if (st.ccy === "AED") why.push("AED: the peg makes USD hedges effective for the rate component; residual AED–USD basis (EIBOR vs SOFR) stays unhedged unless you transact AED IRS with a local bank (thinner beyond 10Y).");
    return el("div", { style: "margin-top:12px" },
      el("div", { class: "rec" }, el("b", null, "Suggested: " + pick), el("ul", { class: "clean" }, why.map((w) => el("li", null, w)))),
      el("div", { class: "scroll" }, el("table", null, el("thead", null, el("tr", null, ["Instrument", "Level / cost", "Maths", "Trade-off"].map((h) => el("th", null, h)))),
        el("tbody", null, rows.map((r) => el("tr", null, r.map((c, i) => el("td", { class: i === 1 ? "num" : "" }, c))))))),
      el("p", { class: "note" }, "Option values use the Bachelier (normal) model with MOVE as a flat normal-vol proxy, not dealer swaption/cap vols: treat as indicative and get dealer quotes before executing."));
  }

  function issuanceSection() {
    const deals = (ISS && ISS.deals) || [];
    const st = Object.assign({ lb: "24", ccy: "USD", grp: "All", sector: "All", qual: "checked" }, store.get("iss", {}));
    const holder = el("div");
    const sectors = ["All", ...Array.from(new Set(deals.map((d) => d.sector))).sort()];
    const sel = (lab, key, opts) => { const c = el("select", { "aria-label": lab }, opts.map(([v, t]) => el("option", { value: v }, t))); c.value = st[key]; c.addEventListener("input", () => { st[key] = c.value; store.set("iss", st); draw(); drawCharts(); }); return el("label", null, lab, c); };
    const filters = el("div", { class: "form" },
      sel("Look-back", "lb", [["12", "12 months"], ["24", "24 months"], ["all", "All"]]),
      sel("Currency", "ccy", [["USD", "USD"], ["all", "All currencies"]]),
      sel("Rating group", "grp", [["All", "All"], ["AA", "AA range"], ["A", "A range"], ["BBB", "BBB range"]]),
      sel("Sector", "sector", sectors.map((x) => [x, x])),
      sel("Data quality", "qual", [["checked", "Verified / derived only"], ["all", "Include unverified"]]));
    function draw() {
      const cutoff = st.lb === "all" ? "0000" : new Date(Date.now() - Number(st.lb) * 30.44 * 864e5).toISOString().slice(0, 10);
      const rows = deals.filter((d) => d.pricing_date >= cutoff && (st.ccy === "all" || d.currency === st.ccy) && (st.grp === "All" || RGROUP(d.rating) === st.grp)
        && (st.sector === "All" || d.sector === st.sector) && (st.qual === "all" ? d.check !== "inconsistent" : /verified|derived/.test(d.check || "")));
      const groups = ["AA", "A", "BBB", "Other"], col = { AA: "--c1", A: "--c2", BBB: "--c3", Other: "--c4" };
      const series = [];
      groups.forEach((g) => { const ds = rows.filter((d) => RGROUP(d.rating) === g && d.spread_bp_ust != null); if (ds.length) series.push({ name: `${g} deals (${ds.length})`, markersOnly: true, color: col[g], pts: ds.map((d) => [d.tenor_years, d.spread_bp_ust]), labels: ds.map((d) => `${d.issuer} · ${d.pricing_date} · ${d.tenor_years}y · ${d.currency} ${d.size_mn ? d.size_mn + "mn" : ""} · UST+${Math.round(d.spread_bp_ust)}bp${d.reoffer_yield_pct ? " · " + d.reoffer_yield_pct.toFixed(3) + "%" : ""}`) }); });
      const grid = [1, 2, 3, 5, 7, 10, 15, 20, 30];
      groups.slice(0, 3).forEach((g) => { const f = ISS && ISS.fits && ISS.fits[g]; if (f && (st.grp === "All" || st.grp === g)) series.push({ name: `${g} comps curve (n=${f.n}, ±${f.rmse_bp}bp)`, color: col[g], pts: grid.map((t) => [t, f.a + f.b * Math.log(t)]) }); });
      if (R.credit.ratings.AA && (st.grp === "All" || st.grp === "AA")) series.push({ name: "US AA index model (ref.)", color: "--axis", dash: true, pts: grid.map((t) => [t, creditSpread("AA", t)]) });
      const link = (u, t) => (/^https?:\/\//.test(u || "") ? el("a", { href: u, target: "_blank", rel: "noopener noreferrer" }, t || "link") : el("span", null, t || "—"));
      holder.replaceChildren(
        rows.length ? lineChart({ series, height: 280, yfmt: (v) => v.toFixed(0) + "bp", label: "UAE new-issue spreads by tenor" }) : el("p", { class: "muted" }, deals.length ? "No deals match these filters." : "The deal log is building: the daily run backfills UAE issuers a few at a time and adds new pricings as they're reported."),
        el("p", { class: "note" }, "Dots = individual tranches (hover for details): spread over US Treasuries at pricing, by tenor. Lines = curve fitted to verified UAE deals per rating group (recent deals weigh more). Dashed = US AA corporate index model for reference."),
        rows.length ? el("div", { class: "scroll", style: "margin-top:10px" }, el("table", null,
          el("thead", null, el("tr", null, ["Priced", "Issuer", "Sector", "Ccy", "Type", "Size (mn)", "Tenor", "Coupon", "Yield", "UST+ (bp)", "Rating", "Book (mn)", "Check", "Source"].map((h, i) => el("th", { class: i >= 5 && i <= 11 && i !== 10 ? "num" : "" }, h)))),
          el("tbody", null, rows.slice(0, 80).map((d) => el("tr", null, el("td", null, d.pricing_date), el("td", null, d.issuer), el("td", null, d.sector), el("td", null, d.currency), el("td", null, d.instrument),
            el("td", { class: "num" }, d.size_mn ? d.size_mn.toLocaleString() : "—"), el("td", { class: "num" }, d.tenor_years + "y"), el("td", { class: "num" }, d.coupon_pct != null ? d.coupon_pct.toFixed(3) + "%" : "—"),
            el("td", { class: "num" }, d.reoffer_yield_pct != null ? d.reoffer_yield_pct.toFixed(3) + "%" + (d.yield_from_coupon ? "†" : "") : "—"), el("td", { class: "num" }, d.spread_bp_ust != null ? String(Math.round(d.spread_bp_ust)) : "—"),
            el("td", null, (d.rating || "—") + (d.rating_source === "indicative" ? "*" : "")), el("td", { class: "num" }, d.orderbook_mn ? d.orderbook_mn.toLocaleString() : "—"),
            el("td", { class: "small" }, d.check), el("td", { class: "small" }, link(d.source_url, d.source))))))) : null,
        rows.length ? el("p", { class: "note" }, "verified = reported yield − UST on the pricing date matches the reported spread (±25bp). derived = the missing one of yield/spread computed from the UST curve that day. * indicative rating bucket (not stated in the source). † yield taken from coupon (priced near par). Extracted from public reporting by search — confirm with your syndicate desk before relying on a level.") : null);
    }
    draw();
    const info = ISS ? `${deals.length} tranches logged · ${ISS.progress && ISS.progress.backfill_done ? "backfill complete" : "backfill in progress"} · updated ${(ISS.updated || "").slice(0, 10)}` : "deal log not published yet";
    return section("UAE issuance comparables — where UAE issuers have priced", info, el("div", { class: "card" }, filters, holder));
  }

  function liquiditySection() {
    const lq = R.liquidity || {}, sd = lq.sofr_days || [];
    const fd = (lq.futures_depth || []).filter((x) => x.volume);
    const maxV = Math.max(1, ...fd.map((x) => x.volume));
    const auc = R.auctions || [];
    return section("Liquidity & market depth", "Funding-market depth (SOFR volume and dispersion), depth along the forward curve (futures volume), Treasury auction demand, system liquidity and rate volatility.",
      el("div", { class: "grid g4" },
        el("div", { class: "card tile" }, el("p", { class: "label" }, "SOFR volume"), el("div", { class: "v" }, lq.sofr_volume_bn ? "$" + lq.sofr_volume_bn.toLocaleString() + "bn" : "—"), el("div", { class: "s" }, `30d avg $${lq.sofr_volume_avg30_bn ? lq.sofr_volume_avg30_bn.toLocaleString() : "—"}bn`)),
        el("div", { class: "card tile" }, el("p", { class: "label" }, "SOFR 1st–99th pctile spread"), el("div", { class: "v" }, lq.sofr_dispersion_bp != null ? lq.sofr_dispersion_bp + "bp" : "—"), el("div", { class: "s" }, "wider = funding stress")),
        el("div", { class: "card tile" }, el("p", { class: "label" }, "MOVE (rates vol)"), el("div", { class: "v" }, lq.move ? String(lq.move.value) : "—"), el("div", { class: "s" }, lq.move ? `2y pctile ${lq.move.pct2y}` : "")),
        el("div", { class: "card tile" }, el("p", { class: "label" }, "Reserves / ON RRP"), el("div", { class: "v" }, lq.reserves ? "$" + Math.round(lq.reserves.value).toLocaleString() + "bn" : "—"), el("div", { class: "s" }, lq.rrp ? `ON RRP $${lq.rrp.value}bn · reserves as of ${lq.reserves ? lq.reserves.asof : "—"}` : ""))),
      el("div", { class: "grid g2", style: "margin-top:12px" },
        el("div", { class: "card" }, el("p", { class: "label" }, "SOFR futures volume by contract (depth of the forward curve)"),
          fd.map((x) => el("div", { class: "bar-row", title: `${x.code}: ${x.volume.toLocaleString()} contracts` }, el("span", null, x.code), el("div", { class: "bar-track" }, el("div", { class: "bar-fill", style: `width:${(x.volume / maxV * 100).toFixed(1)}%` })), el("span", { class: "num", style: "font-family:var(--mono);text-align:right" }, (x.volume / 1000).toFixed(1) + "k"))),
          el("p", { class: "note" }, "Liquidity thins sharply beyond ~4–5 years: that is where the curve on this page switches to estimates.")),
        el("div", { class: "card scroll" }, el("p", { class: "label" }, "Latest Treasury auctions"), el("table", null, el("thead", null, el("tr", null, ["Term", "Date", "High yield", "Bid/cover", "Indirect", "Dealers"].map((h, i) => el("th", { class: i > 1 ? "num" : "" }, h)))),
          el("tbody", null, auc.map((a) => el("tr", null, el("td", null, a.term), el("td", null, a.date || "—"), el("td", { class: "num" }, a.high_yield != null ? a.high_yield.toFixed(3) + "%" : "—"), el("td", { class: "num" }, a.btc != null ? a.btc.toFixed(2) : "—"), el("td", { class: "num" }, a.indirect_pct != null ? a.indirect_pct + "%" : "—"), el("td", { class: "num" }, a.dealer_pct != null ? a.dealer_pct + "%" : "—"))))),
          el("p", { class: "note" }, "Strong demand = high bid/cover and indirect (foreign/real-money) share; high dealer take-down = weak demand."))),
      lq.move ? el("div", { class: "card", style: "margin-top:12px" }, el("p", { class: "label" }, "MOVE index — 2 years"), lineChart({ x: "date", series: [{ name: "MOVE", pts: lq.move.history }], height: 180, yfmt: (v) => v.toFixed(0) })) : null);
  }

  function correlSection() {
    const co = R.correlations || [];
    if (!co.length) return [];
    return section("Correlations & regime", "60-day correlation of daily changes vs its 5-year median. Relevant for GCC issuers: oil, dollar and credit linkages to US rates.",
      el("div", { class: "grid g2" }, co.map((c) => el("div", { class: "card" }, el("div", { class: "kv" }, el("b", null, c.name), el("span", { style: "font-family:var(--mono)" }, `${c.corr_60d >= 0 ? "+" : ""}${c.corr_60d} · 5y med ${c.median_5y >= 0 ? "+" : ""}${c.median_5y}`)),
        lineChart({ x: "date", series: [{ name: c.name, pts: c.history }], height: 120, refs: [{ y: 0 }, { y: c.median_5y, label: "5y median" }], yfmt: (v) => v.toFixed(1) }),
        el("p", { class: "note" }, c.hint)))));
  }

  function newsSection() {
    const h = R.headlines || [];
    if (!h.length) return [];
    return section("Rates & GCC issuance headlines (7 days)", "Google News search across UAE/GCC issuance, GRE bonds, EIBOR/CBUAE, Fed and Treasury topics.",
      el("div", { class: "card scroll" }, el("table", null, el("tbody", null, h.slice(0, 25).map((n) => el("tr", null, el("td", { class: "num", style: "white-space:nowrap" }, n.date ? n.date.slice(5, 10) : ""), el("td", null, n.title), el("td", { class: "muted small" }, n.topic)))))));
  }

  function render() {
    charts.length = 0;
    buildCurves();
    $("#subtitle").textContent = `Rates & Funding · ${R.note_label} · market data to ${R.asof}`;
    app.replaceChildren(tiles(), ...deskNote(), ...curvesSection(), ...solverSection(), ...forwardsSection(), ...creditSection(), ...issuanceSection(), ...historySection(), ...liquiditySection(), ...correlSection(), ...newsSection());
    $("#foot").replaceChildren(
      (R.gaps || []).length ? el("p", null, "Missing today: " + R.gaps.join(", ")) : null,
      el("p", null, "Sources: FRED (UST par, SOFR, EFFR, IORB, ICE BofA OAS), US Treasury (par curve, auctions), NY Fed (SOFR volume/percentiles), CME futures via Yahoo (SOFR, Fed funds, Treasury), Google News; EIBOR via web search (validated against SOFR). For information only; not investment advice — confirm levels with dealers before transacting."));
    drawCharts();
  }

  const getJSON = (u) => fetch(u, { cache: "no-store" }).then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); });
  Promise.all([getJSON("data/rates.json"), getJSON("data/issuance.json").catch(() => null)])
    .then(([d, iss]) => { R = d; ISS = iss; render(); })
    .catch(() => app.replaceChildren(el("div", { class: "empty" }, "Rates data not published yet — it appears after the next daily run.")));
})();
