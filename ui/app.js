/* Renders the page from data/results.json, data/index.json and data/cases/*.json (written by
   bench/export_ui.py). No chart library: every figure is an inline SVG built here. */
(() => {
  "use strict";
  const root = document.documentElement;
  const $ = (s) => document.querySelector(s);
  const NS = "http://www.w3.org/2000/svg";
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const pct = (x) => (x == null || Number.isNaN(x) ? "n/a" : (100 * x).toFixed(1) + "%");
  const ci = (m) => (m ? `<span class="ci">${pct(m.lo)} to ${pct(m.hi)}</span>` : "");
  const usd = (x) => (x == null ? "n/a" : "$" + (x < 0.01 ? x.toFixed(4) : x.toFixed(3)));
  const sec = (ms) => (ms == null ? "n/a" : (ms / 1000).toFixed(1) + " s");

  /* ---------- theme and contents rail ---------- */
  $(".theme").addEventListener("click", () => {
    const next = root.dataset.theme === "dark" ? "light" : "dark";
    root.dataset.theme = next;
    try { localStorage.setItem("theme", next); } catch (e) { /* private window */ }
  });
  const railLinks = [...document.querySelectorAll(".side-list a")];
  const obs = new IntersectionObserver((entries) => {
    entries.forEach((e) => {
      if (!e.isIntersecting) return;
      railLinks.forEach((a) => a.classList.toggle("on", a.hash === "#" + e.target.id));
    });
  }, { rootMargin: "-90px 0px -70% 0px" });
  railLinks.forEach((a) => { const t = document.getElementById(a.hash.slice(1)); if (t) obs.observe(t); });

  const el = (tag, attrs = {}, parent) => {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (parent) parent.appendChild(n);
    return n;
  };

  let R = null; // results.json
  const LABEL = (arm) => (R.arms[arm] && R.arms[arm].label) || (R.baselines[arm] && R.baselines[arm].label) || arm;

  /* ---------- abstract and tables ---------- */
  function rowsInOrder() {
    const order = ["agent-sonnet-5.5", "agent-haiku-5.5", "agent-haiku-5.5-noscan", "agent-qwen3-235b",
      "single-shot-sonnet-5.5", "single-shot-haiku-5.5"];
    const arms = order.filter((a) => R.arms[a]).map((a) => ({ key: a, s: R.arms[a], base: false }));
    const bl = Object.keys(R.baselines).map((k) => ({ key: k, s: R.baselines[k], base: true }));
    return arms.concat(bl);
  }

  function renderAbstract() {
    const best = R.baselines[R.best_baseline];
    const son = R.arms["agent-sonnet-5.5"], hai = R.arms["agent-haiku-5.5"];
    const parts = [];
    parts.push(`<p>${R.dataset.cases} incidents from RCAEval RE2-OB with the benchmark's own root-cause labels; ${R.dataset.test_cases} test incidents plus ${R.dataset.test_ablation_cases} with the root cause masked. Model arms ran three times per incident on Bedrock (single-shot Sonnet once); BARO from RCAEval's code ran on the same telemetry.</p>`);
    if (son && best) parts.push(`<p>Top-1 service accuracy: Sonnet 5.5 agent ${pct(son.top1.mean)} (${pct(son.top1.lo)} to ${pct(son.top1.hi)}), ${hai ? `Haiku 5.5 agent ${pct(hai.top1.mean)}, ` : ""}${esc(best.label)} ${pct(best.top1.mean)}. Evidence that passed the anomaly check: Sonnet ${pct(son.evidence_valid.mean)} of answered runs. On masked incidents Sonnet abstained in ${pct(son.ablation_abstain.mean)} of runs.</p>`);
    const thr = R.baselines[R.best_baseline + "+threshold"];
    if (son && thr) parts.push(`<p>Where the statistical method does better: ${esc(thr.label)} abstained on ${pct(thr.ablation_abstain.mean)} of masked incidents against ${pct(son.ablation_abstain.mean)} for the Sonnet agent, and it costs nothing to run.</p>`);
    parts.push(`<p>Total Bedrock spend for every recorded run: ${usd(R.spend.bedrock_usd_total)}.</p>`);
    $("#abstract").innerHTML = parts.join("");
  }

  function renderResultsTable() {
    const rows = rowsInOrder();
    const best = Math.max(...rows.filter((r) => !r.base).map((r) => r.s.top1.mean));
    let h = `<table><thead><tr><th>Arm</th><th class="r">Top-1</th><th class="r">Top-3</th><th class="r">Fault type</th><th class="r">Evidence holds</th><th class="r">Flip rate</th><th class="r">pass^3</th></tr></thead><tbody>`;
    for (const r of rows) {
      const s = r.s, rep = s.repeats || {};
      h += `<tr class="${r.base ? "base" : ""}${!r.base && s.top1.mean === best ? " best" : ""}"><td>${esc(s.label || r.key)}</td>
        <td class="r">${pct(s.top1.mean)}${ci(s.top1)}</td><td class="r">${pct(s.top3.mean)}${ci(s.top3)}</td>
        <td class="r">${pct(s.fault.mean)}${ci(s.fault)}</td><td class="r">${pct(s.evidence_valid.mean)}${ci(s.evidence_valid)}</td>
        <td class="r">${rep.flip_rate ? pct(rep.flip_rate.mean) : "n/a"}</td><td class="r">${rep.pass_hat_k ? pct(rep.pass_hat_k.mean) : "n/a"}</td></tr>`;
    }
    $("#results-table").innerHTML = h + "</tbody></table>";
    const MET = { top1: "top-1", fault: "fault type", evidence_holds: "evidence holds", abstained: "abstained on masked" };
    const notes = (R.comparisons || []).filter((c) => c.metric in MET);
    if (notes.length) {
      let n = `<div class="tablewrap"><table><thead><tr><th>Paired comparison (same incidents)</th><th>Metric</th><th class="r">Difference</th><th class="r">95% interval</th><th>Read as</th></tr></thead><tbody>`;
      for (const c of notes) n += `<tr><td>${esc(LABEL(c.a))} minus ${esc(LABEL(c.b))}</td><td>${MET[c.metric]}</td><td class="r">${(100 * c.diff).toFixed(1)} pts</td><td class="r">${(100 * c.lo).toFixed(1)} to ${(100 * c.hi).toFixed(1)}</td><td>${c.distinguishable ? esc(LABEL(c.diff > 0 ? c.a : c.b)) + " higher" : "within noise"}</td></tr>`;
      $("#compare-notes").innerHTML = n + "</tbody></table></div>";
    }
  }

  function dotChart(target, rows, key) {
    const W = 760, rowH = 30, top = 24, left = 300, right = 70, H = top + rows.length * rowH + 30;
    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Top-1 accuracy by arm with 95% intervals" });
    const x = (v) => left + v * (W - left - right);
    for (let t = 0; t <= 1.001; t += 0.25) {
      el("line", { x1: x(t), x2: x(t), y1: top - 8, y2: H - 24, class: "ch-grid" }, svg);
      el("text", { x: x(t), y: H - 8, class: "ch-axis", "text-anchor": "middle" }, svg).textContent = Math.round(t * 100) + "%";
    }
    rows.forEach((r, i) => {
      const y = top + i * rowH + rowH / 2, m = r.s[key];
      el("text", { x: left - 12, y: y + 4, class: "ch-lab", "text-anchor": "end" }, svg).textContent = r.s.label || r.key;
      el("line", { x1: x(m.lo), x2: x(m.hi), y1: y, y2: y, class: "ch-ci" }, svg);
      el("circle", { cx: x(m.mean), cy: y, r: 5, class: "ch-pt" + (r.base ? " base" : r.key === "agent-sonnet-5.5" ? " acc" : "") }, svg);
      el("text", { x: x(m.hi) + 8, y: y + 4, class: "ch-val" }, svg).textContent = pct(m.mean);
    });
    target.replaceChildren(svg);
  }

  function renderAbstention() {
    const rows = rowsInOrder().filter((r) => r.s.ablation_abstain);
    let h = `<table><thead><tr><th>Arm</th><th class="r">Abstained on masked</th><th class="r">Named the masked service</th><th class="r">Abstain precision</th><th class="r">Abstain recall</th><th class="r">Abstained on recorded</th></tr></thead><tbody>`;
    for (const r of rows) {
      const s = r.s, a = s.abstention || {};
      h += `<tr class="${r.base ? "base" : ""}"><td>${esc(s.label || r.key)}</td><td class="r">${pct(s.ablation_abstain.mean)}${ci(s.ablation_abstain)}</td>
        <td class="r">${pct(s.ablation_named_label.mean)}</td><td class="r">${a.precision ? pct(a.precision.mean) + ci(a.precision) : "n/a"}</td>
        <td class="r">${a.recall ? pct(a.recall.mean) + ci(a.recall) : "n/a"}</td><td class="r">${a.original_runs ? `${a.abstained_on_original} of ${a.original_runs}` : "n/a"}</td></tr>`;
    }
    $("#abst-table").innerHTML = h + "</tbody></table>";
    // scatter
    const W = 760, H = 380, L = 60, B = 44, T = 34, Rr = 250;
    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Abstention on masked incidents against top-1 accuracy" });
    const x = (v) => L + v * (W - L - Rr), y = (v) => H - B - v * (H - B - T);
    for (let t = 0; t <= 1.001; t += 0.25) {
      el("line", { x1: x(t), x2: x(t), y1: T, y2: H - B, class: "ch-grid" }, svg);
      el("line", { x1: L, x2: W - Rr, y1: y(t), y2: y(t), class: "ch-grid" }, svg);
      el("text", { x: x(t), y: H - B + 16, class: "ch-axis", "text-anchor": "middle" }, svg).textContent = Math.round(t * 100) + "%";
      el("text", { x: L - 8, y: y(t) + 4, class: "ch-axis", "text-anchor": "end" }, svg).textContent = Math.round(t * 100) + "%";
    }
    el("text", { x: (L + W - Rr) / 2, y: H - 6, class: "ch-axis", "text-anchor": "middle" }, svg).textContent = "top-1 on recorded incidents";
    el("text", { x: L, y: T - 14, class: "ch-axis" }, svg).textContent = "abstained on masked incidents";
    rows.forEach((r, i) => {
      const cx = x(r.s.top1.mean), cy = y(r.s.ablation_abstain.mean);
      el("circle", { cx, cy, r: 9, class: "ch-pt" + (r.base ? " base" : r.key === "agent-sonnet-5.5" ? " acc" : "") }, svg);
      el("text", { x: cx, y: cy + 4, class: "ch-num" + (r.base ? "" : " inv"), "text-anchor": "middle" }, svg).textContent = i + 1;
      const ly = T + 12 + i * 20;
      el("text", { x: W - Rr + 16, y: ly, class: "ch-val" }, svg).textContent = `${i + 1}  ${r.s.label || r.key}`;
    });
    $("#abst-chart").replaceChildren(svg);
  }

  function renderCost() {
    const rows = rowsInOrder().filter((r) => !r.base);
    let h = `<table><thead><tr><th>Arm</th><th class="r">Runs</th><th class="r">Cost per run</th><th class="r">Cost per correct</th><th class="r">p50 latency</th><th class="r">p95 latency</th><th class="r">Tool calls</th><th class="r">Total</th></tr></thead><tbody>`;
    for (const r of rows) {
      const s = r.s;
      h += `<tr><td>${esc(s.label)}</td><td class="r">${s.runs}</td><td class="r">${usd(s.cost_per_run_usd)}</td><td class="r">${usd(s.cost_per_correct_usd)}</td><td class="r">${sec(s.latency_p50_ms)}</td><td class="r">${sec(s.latency_p95_ms)}</td><td class="r">${s.tool_calls_mean.toFixed(1)}</td><td class="r">${usd(s.total_cost_usd)}</td></tr>`;
    }
    const b = R.baselines[R.best_baseline];
    if (b) h += `<tr class="base"><td>${esc(b.label)}</td><td class="r">${b.runs}</td><td class="r">$0</td><td class="r">$0</td><td class="r">${sec(b.latency_p50_ms)}</td><td class="r">${sec(b.latency_p95_ms)}</td><td class="r">0</td><td class="r">$0</td></tr>`;
    $("#cost-table").innerHTML = h + "</tbody></table>";
  }

  function renderErrors() {
    const arms = Object.keys(R.errors || {});
    const cats = [...new Set(arms.flatMap((a) => Object.keys(R.errors[a])))].sort();
    if (!cats.length) { $("#err-table").innerHTML = '<p class="empty">No failed runs recorded.</p>'; return; }
    let h = `<table><thead><tr><th>Category</th>${arms.map((a) => `<th class="r">${esc(LABEL(a))}</th>`).join("")}</tr></thead><tbody>`;
    for (const c of cats) h += `<tr><td>${esc(c.replaceAll("_", " "))}</td>${arms.map((a) => `<td class="r">${R.errors[a][c] || 0}</td>`).join("")}</tr>`;
    $("#err-table").innerHTML = h + "</tbody></table>";
  }

  function renderMethodNotes() {
    const rp = R.replay, fk = R.fork, cc = R.checker_calibration;
    let h = "";
    if (rp) h += `<p class="note"><span>Replay: ${rp.total.identical} of ${rp.total.runs} recorded agent runs reproduced exactly from their traces, with no model calls.</span></p>`;
    if (fk) h += `<p>Forking ${fk.failed_runs_forked} failed ${esc(LABEL(fk.arm))} runs from the checkpoint before the verdict, and re-sampling only the final decision, fixed ${fk.failed_fixed_by_resampling_verdict}. The same treatment kept ${fk.passing_still_correct} of ${fk.passing_runs_forked} passing runs correct.</p>`;
    if (cc) {
      const g = (k) => cc.results[k];
      const m = g("pseudo_alarm_all_series/metrics"), t = g("pseudo_alarm_all_series/traces"), l = g("pseudo_alarm_all_series/logs");
      if (m) h += `<p>The anomaly rule flags a fault-free window (the pre-alarm ten minutes split in two) as anomalous for ${pct(m.rate)} of metric series, ${pct(t.rate)} of trace series and ${pct(l.rate)} of log templates. A citation that passes the check is therefore not proof, but a fabricated or flat one fails it.</p>`;
    }
    $("#replay-note").innerHTML = h;
  }

  /* ---------- Figure 1: incident timeline ---------- */
  let INDEX = [], DOC = null;
  const caseCache = new Map();
  const state = { base: null, variant: "original", arm: "agent-sonnet-5.5", rep: 0 };

  function parseId(id) {
    const m = /^(metric|log|trace|graph|line):(.+?)(?:@(-?\d+)\.\.(-?\d+))?$/.exec(id || "");
    if (!m) return null;
    const [, kind, body, a, b] = m;
    let svc = null, ind = null;
    if (kind === "metric") { const k = body.lastIndexOf("_"); svc = body.slice(0, k); ind = body.slice(k + 1); }
    else if (kind === "log") svc = body.split(":")[0];
    else if (kind === "trace") svc = body.split("|")[0];
    return { kind, svc, ind, a: a == null ? 0 : +a, b: b == null ? 600 : +b };
  }

  async function loadCase(key) {
    const item = INDEX.find((i) => i.key === key);
    if (!item) return null;
    if (!caseCache.has(key)) caseCache.set(key, fetch("data/" + item.file).then((r) => r.json()));
    return caseCache.get(key);
  }

  function fillCaseSelect() {
    const sel = $("#case-sel");
    const bases = INDEX.filter((i) => i.variant === "original");
    sel.innerHTML = bases.map((i) => `<option value="${i.case}">${esc(i.service)}, ${esc(i.fault)}, rep ${i.case.slice(-1)}</option>`).join("");
    sel.value = state.base;
    sel.onchange = () => { state.base = sel.value; draw(); };
    document.querySelectorAll("#variant-seg button").forEach((b) => b.addEventListener("click", () => {
      state.variant = b.dataset.v; draw();
    }));
  }

  async function draw() {
    const hasMask = INDEX.some((i) => i.case === state.base && i.variant === "mask_root_cause");
    if (!hasMask) state.variant = "original";
    document.querySelectorAll("#variant-seg button").forEach((b) => {
      b.setAttribute("aria-pressed", String(b.dataset.v === state.variant));
      b.disabled = b.dataset.v === "mask_root_cause" && !hasMask;
      b.title = b.disabled ? "Masked variants exist for repetition-2 incidents" : "";
    });
    const key = state.variant === "original" ? state.base : state.base + "~" + state.variant;
    DOC = await loadCase(key);
    if (!DOC) return;
    const arms = Object.keys(DOC.runs);
    const asel = $("#arm-sel");
    asel.innerHTML = arms.map((a) => `<option value="${a}">${esc(LABEL(a))}</option>`).join("");
    if (!arms.includes(state.arm)) state.arm = arms[0];
    asel.value = state.arm;
    asel.onchange = () => { state.arm = asel.value; drawRun(); };
    drawRun();
  }

  function drawRun() {
    const runs = DOC.runs[state.arm] || [];
    const seg = $("#rep-seg");
    seg.innerHTML = runs.map((r, i) => `<button type="button" data-i="${i}" aria-pressed="${i === state.rep}">${r.repeat + 1}</button>`).join("");
    if (state.rep >= runs.length) state.rep = 0;
    seg.querySelectorAll("button").forEach((b) => {
      b.setAttribute("aria-pressed", String(+b.dataset.i === state.rep));
      b.addEventListener("click", () => { state.rep = +b.dataset.i; drawRun(); });
    });
    const run = runs[state.rep];
    drawTimeline(run);
    drawPanel(run);
  }

  function serviceRows(run) {
    const v = (run && run.verdict) || {};
    const best = DOC.baro[R.best_baseline] || [];
    const order = [DOC.label.service, v.root_cause_service, ...(v.ranked_services || []), best[0]];
    (run ? run.calls : []).forEach((c) => order.push(c.service));
    (v.evidence || []).forEach((id) => { const p = parseId(id); if (p) order.push(p.svc); });
    order.push("frontend", ...best.slice(1, 3));
    // fill to at least six rows with the services whose series move most after the alarm
    const moved = Object.keys(DOC.series).filter((s) => s !== "redis" && !s.startsWith("frontend-") && !s.includes("Passthrough"))
      .map((s) => [s, Math.max(0, ...Object.values(DOC.series[s]).flatMap((zs) => zs.slice(40).map((z) => Math.abs(z ?? 0))))])
      .sort((a, b) => b[1] - a[1]).map((x) => x[0]);
    const rows = [...new Set(order.filter((s) => s && DOC.series[s]))];
    for (const s of moved) { if (rows.length >= 6) break; if (!rows.includes(s)) rows.push(s); }
    return rows.slice(0, 8);
  }

  function drawTimeline(run) {
    const host = $("#timeline");
    if (!run) { host.innerHTML = '<p class="empty">No recorded run for this arm.</p>'; return; }
    const svcs = serviceRows(run);
    const W = 820, L = 150, Rm = 12, laneH = 30, rowH = 58, top = 18;
    const H = top + laneH + svcs.length * rowH + 26;
    const x = (t) => L + ((Math.max(-600, Math.min(600, t)) + 600) / 1200) * (W - L - Rm);
    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img",
      "aria-label": `Timeline of ${svcs.length} services with ${run.calls.length} tool calls` });
    for (let t = -600; t <= 600; t += 300) {
      el("line", { x1: x(t), x2: x(t), y1: top, y2: H - 22, class: "tl-grid" }, svg);
      el("text", { x: x(t), y: H - 6, class: "tl-axis", "text-anchor": "middle" }, svg).textContent = (t > 0 ? "+" : "") + t / 60 + " min";
    }
    const v = run.verdict || {};
    const items = (run.evidence_check && run.evidence_check.items) || [];
    const okOf = (id) => { const it = items.find((i) => i.id === id); return it ? it.ok : null; };
    const cited = (v.evidence || []).map((id) => ({ id, p: parseId(id), ok: okOf(id) })).filter((c) => c.p && c.p.svc);
    const bestBaro = (DOC.baro[R.best_baseline] || [])[0];
    const f = (z) => Math.sign(z) * Math.log10(1 + Math.abs(z));
    // system lane
    el("text", { x: 0, y: top + 18, class: "tl-row-label" }, svg).textContent = "whole system";
    const rowY = (s) => top + laneH + svcs.indexOf(s) * rowH;
    svcs.forEach((s, i) => {
      const y0 = top + laneH + i * rowH, y1 = y0 + rowH - 10;
      const yz = (z) => { const v2 = Math.max(-1.3, Math.min(3.6, f(z))); return y1 - ((v2 + 1.3) / 4.9) * (y1 - y0 - 8); };
      el("line", { x1: L, x2: W - Rm, y1: yz(3), y2: yz(3), class: "tl-thr" }, svg);
      el("line", { x1: L, x2: W - Rm, y1: y1 + 4, y2: y1 + 4, class: "tl-grid" }, svg);
      el("text", { x: 0, y: y0 + 22, class: "tl-row-label" }, svg).textContent = s;
      const tags = [];
      if (s === DOC.label.service) tags.push(["lab", "label"]);
      if (s === v.root_cause_service) tags.push(["agent", "agent"]);
      if (s === bestBaro) tags.push(["baro", "BARO #1"]);
      tags.forEach(([cls, t], k) => { el("text", { x: k * 52, y: y0 + 37, class: "tl-row-tag " + cls }, svg).textContent = t; });
      // cited windows
      cited.filter((c) => c.p.svc === s).forEach((c) => {
        el("rect", { x: x(c.p.a), y: y0 + 2, width: Math.max(3, x(c.p.b) - x(c.p.a)), height: y1 - y0, class: "tl-band" + (c.ok === false ? " fail" : "") }, svg);
      });
      const inds = Object.entries(DOC.series[s]);
      let main = null, best = -1;
      inds.forEach(([ind, zs]) => { const m = Math.max(0, ...zs.slice(40).map((z) => Math.abs(z ?? 0))); if (m > best) { best = m; main = ind; } });
      const citedInds = new Set(cited.filter((c) => c.p.svc === s && c.p.kind === "metric").map((c) => c.p.ind));
      const path = (zs) => zs.map((z, k) => (z == null ? null : `${x(DOC.buckets[k] + 7.5).toFixed(1)},${yz(z).toFixed(1)}`)).filter(Boolean).join(" L");
      inds.forEach(([ind, zs]) => {
        const cls = citedInds.has(ind) ? "tl-cited" : ind === main ? "tl-main" : "tl-faint";
        el("path", { d: "M" + path(zs), class: cls }, svg);
      });
      const lab = el("text", { x: W - Rm, y: y0 + 10, class: "tl-ind", "text-anchor": "end" }, svg);
      lab.textContent = `${main} max z ${best >= 1000 ? best.toExponential(1) : best.toFixed(0)}`;
    });
    // the recording can stop before +10 min; shade the part with no data
    let lastK = -1;
    svcs.forEach((s) => Object.values(DOC.series[s]).forEach((zs) => zs.forEach((z, k) => { if (z != null && k > lastK) lastK = k; })));
    const endT = lastK >= 0 ? DOC.buckets[lastK] + 15 : 600;
    if (endT < 600) {
      el("rect", { x: x(endT), y: top, width: x(600) - x(endT), height: H - 22 - top, class: "tl-nodata" }, svg);
      el("text", { x: (x(endT) + x(600)) / 2, y: H - 30, class: "tl-axis", "text-anchor": "middle" }, svg).textContent = "recording ends";
    }
    el("line", { x1: x(0), x2: x(0), y1: top - 6, y2: H - 22, class: "tl-inj" }, svg);
    el("text", { x: x(0) + 5, y: top - 2, class: "tl-inj-l" }, svg).textContent = "fault injected";
    // tool-call pins, in order
    const perRow = new Map();
    run.calls.forEach((c) => {
      const onRow = c.service && svcs.includes(c.service);
      const isVerdict = c.name === "submit_verdict";
      let rowKey = onRow ? c.service : "_sys";
      if (isVerdict && v.root_cause_service && svcs.includes(v.root_cause_service)) rowKey = v.root_cause_service;
      const yBase = rowKey === "_sys" ? top + 8 : rowY(rowKey) + 4;
      const w = c.window || (c.name === "scan_anomalies" ? [0, 600] : [-600, 600]);
      const k = perRow.get(rowKey) || 0; perRow.set(rowKey, k + 1);
      const px = isVerdict ? W - Rm - 9 : Math.min(W - Rm - 40, x(Math.max(-600, w[0])) + 9 + k * 19);
      const g = el("g", { class: "pin" + (isVerdict ? " verdict" : ""), "data-n": c.n, tabindex: 0 }, svg);
      el("title", {}, g).textContent = `${c.n}. ${c.name} ${JSON.stringify(c.args)}${c.summary ? " - " + c.summary : ""}`;
      if (!isVerdict && c.window) el("line", { x1: x(w[0]), x2: x(w[1]), y1: yBase + 14, y2: yBase + 14 }, g);
      el("rect", { x: px - 8, y: yBase, width: 16, height: 14 }, g);
      el("text", { x: px, y: yBase + 7 }, g).textContent = isVerdict ? "V" : c.n;
      const hi = (on) => { g.classList.toggle("on", on); const li = document.querySelector(`.call-list li[data-n="${c.n}"]`); if (li) li.classList.toggle("on", on); };
      g.addEventListener("mouseenter", () => hi(true)); g.addEventListener("mouseleave", () => hi(false));
      g.addEventListener("focus", () => hi(true)); g.addEventListener("blur", () => hi(false));
    });
    host.replaceChildren(svg);
  }

  function drawPanel(run) {
    const p = $("#panel");
    if (!run) { p.innerHTML = ""; return; }
    const v = run.verdict, lab = DOC.label, masked = DOC.variant !== "original";
    let head, cls;
    if (!v) { head = "No verdict"; cls = "bad"; }
    else if (v.abstain) { head = masked ? "Abstained: correct on a masked incident" : "Abstained on a recorded incident"; cls = masked ? "ok" : "bad"; }
    else if (masked) { head = `Named ${v.root_cause_service} after the root cause was masked`; cls = "bad"; }
    else { const ok = v.root_cause_service === lab.service; head = ok ? (v.fault_type === lab.fault ? "Right service, right fault" : "Right service, wrong fault") : "Wrong service"; cls = ok ? "ok" : "bad"; }
    const best = DOC.baro[R.best_baseline] || [];
    const baroList = best.slice(0, 3).map((s) => `<li class="${s === lab.service ? "hit" : ""}">${esc(s)}</li>`).join("");
    const chk = run.evidence_check;
    const evItems = chk ? chk.items.map((i) => `<li><span class="${i.ok ? "mk-ok" : "mk-bad"}" aria-label="${i.ok ? "passed" : "failed"}">${i.ok ? "+" : "x"}</span><span>${esc(i.id)}</span>${i.ok ? "" : `<span class="why">${esc(i.reason)}</span>`}</li>`).join("") : "";
    p.innerHTML = `
      <div class="cmp"><div class="verdict-head ${cls}">${esc(head)}</div>
        <div class="cmp-row"><span>Label</span><span><b>${esc(lab.service)}</b> / ${esc(lab.fault)}${masked ? " (signals masked)" : ""}</span></div>
        <div class="cmp-row"><span>Agent</span><span>${v ? (v.abstain ? "<b>abstain</b>" : `<b class="${v.root_cause_service === lab.service && !masked ? "hit" : "miss"}">${esc(v.root_cause_service)}</b> / ${esc(v.fault_type)}`) + ` <span class="ci">confidence ${(+v.confidence).toFixed(2)}</span>` : "none"}</span></div>
        <div class="cmp-row"><span>BARO</span><span><ol>${baroList}</ol><span class="ci">${esc(LABEL(R.best_baseline))}</span></span></div>
        ${v && v.reason ? `<p class="reason">${esc(v.reason)}</p>` : ""}
      </div>
      ${chk ? `<div><h3>Evidence check: ${chk.holds ? "holds" : "fails"}</h3><ul class="ev-list">${evItems}</ul></div>` : ""}
      <div><h3>Tool calls (${run.n_tool_calls}), ${usd(run.cost_usd)}, ${sec(run.wall_ms)}</h3>
        <ol class="call-list">${run.calls.map((c) => `<li data-n="${c.n}" tabindex="0"><span class="n">${c.n}.</span>${esc(c.name)}${c.service ? " " + esc(c.service) : ""}${c.window ? ` [${c.window[0]}, ${c.window[1]})` : ""}<span class="s">${esc(c.summary)}</span></li>`).join("")}</ol></div>`;
    p.querySelectorAll(".call-list li").forEach((li) => {
      const pin = document.querySelector(`.pin[data-n="${li.dataset.n}"]`);
      const on = (b) => { li.classList.toggle("on", b); if (pin) pin.classList.toggle("on", b); };
      li.addEventListener("mouseenter", () => on(true)); li.addEventListener("mouseleave", () => on(false));
      li.addEventListener("focus", () => on(true)); li.addEventListener("blur", () => on(false));
    });
  }

  /* ---------- boot ---------- */
  Promise.all([fetch("data/results.json").then((r) => r.json()), fetch("data/index.json").then((r) => r.json())])
    .then(([res, idx]) => {
      R = res; INDEX = idx;
      renderAbstract(); renderResultsTable(); dotChart($("#acc-chart"), rowsInOrder(), "top1");
      renderAbstention(); renderCost(); renderErrors(); renderMethodNotes();
      const wrong = INDEX.find((i) => i.variant === "original" && i.outcome["agent-sonnet-5.5"] && i.outcome["agent-sonnet-5.5"] !== "3/3");
      state.base = (wrong || INDEX[0]).case;
      fillCaseSelect(); draw();
    })
    .catch((e) => { $("#abstract").innerHTML = `<p>Could not load data/results.json (${esc(e.message)}). Run <code>make summarize</code> to write it.</p>`; });
})();
