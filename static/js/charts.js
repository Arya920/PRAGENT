// Small charts. Colours come from CSS classes (c-ok, c-bad, c-critical, ...); sizes are set through CSSOM
// (el.style.x = ...), which the CSP allows, never through style attributes.
import { h, svg } from "./dom.js";

const sum = (parts) => parts.reduce((s, p) => s + (Number(p.value) || 0), 0);
const describe = (parts) => parts.filter((p) => p.value).map((p) => `${p.label}: ${p.text || p.value}`).join(", ");

// After two frames, so a CSS transition runs from the initial state.
function nextFrame(fn) { requestAnimationFrame(() => requestAnimationFrame(fn)); }

// Ring chart. parts: [{ value, cls, label }]; center: [big text, small text].
export function donut(parts, { size = 128, stroke = 12, center = null, label = "" } = {}) {
  const r = (size - stroke) / 2;
  const mid = size / 2;
  const circ = 2 * Math.PI * r;
  const total = sum(parts);
  const shown = parts.filter((p) => p.value);
  const gap = shown.length > 1 ? Math.min(3, circ / 80) : 0;
  const root = svg("svg", { class: "donut", viewBox: `0 0 ${size} ${size}`, width: size, height: size, role: "img",
    "aria-label": label || describe(parts) },
  svg("circle", { class: "donut-track", cx: mid, cy: mid, r, fill: "none", "stroke-width": stroke }));
  let offset = 0;
  shown.forEach((p) => {
    const len = (p.value / total) * circ;
    const seg = svg("circle", { class: `donut-seg ${p.cls || ""}`, cx: mid, cy: mid, r, fill: "none", "stroke-width": stroke,
      transform: `rotate(-90 ${mid} ${mid})` }, svg("title", { text: `${p.label}: ${p.text || p.value}` }));
    seg.style.strokeDasharray = `0 ${circ}`;
    seg.style.strokeDashoffset = String(-offset);
    const dash = `${Math.max(0.5, len - gap)} ${circ}`;
    nextFrame(() => { seg.style.strokeDasharray = dash; });
    offset += len;
    root.append(seg);
  });
  return h("div", { class: "donut-wrap" }, root,
    center ? h("div", { class: "donut-center", "aria-hidden": "true" }, h("strong", {}, center[0]), center[1] ? h("span", {}, center[1]) : null) : null);
}

// One horizontal bar split into coloured parts.
export function stackBar(parts, { label = "", size = "" } = {}) {
  const total = sum(parts) || 1;
  const bar = h("div", { class: `stack-bar ${size}`.trim(), role: "img", "aria-label": label || describe(parts) });
  parts.filter((p) => p.value).forEach((p) => {
    const seg = h("span", { class: `sb-seg ${p.cls || ""}`, title: `${p.label}: ${p.text || p.value}` });
    seg.style.width = "0%";
    bar.append(seg);
    nextFrame(() => { seg.style.width = `${(p.value / total) * 100}%`; });
  });
  return bar;
}

// Colour key; value text defaults to the number.
export function legend(parts, { showZero = false } = {}) {
  return h("ul", { class: "chart-legend" }, parts.filter((p) => showZero || p.value).map((p) => h("li", { class: p.cls || "" },
    h("span", { class: "lg-dot", "aria-hidden": "true" }), h("span", { class: "lg-label" }, p.label),
    h("span", { class: "lg-value" }, p.text != null ? p.text : String(p.value)))));
}

// Thin progress-style bar, value out of max.
export function meter(value, max, cls = "", label = "") {
  const pct = Math.max(0, Math.min(100, ((Number(value) || 0) / (Number(max) || 1)) * 100));
  const fill = h("span", { class: "meter-fill" });
  fill.style.width = "0%";
  nextFrame(() => { fill.style.width = `${pct}%`; });
  return h("span", { class: `meter ${cls}`.trim(), role: "img", "aria-label": label || `${Math.round(pct)}%` }, fill);
}

// Labelled horizontal bars. rows: [{ label, sub, value, text, cls }]
export function barList(rows, { max } = {}) {
  const top = max || Math.max(1, ...rows.map((r) => Number(r.value) || 0));
  return h("ul", { class: "bar-list" }, rows.map((r) => h("li", {},
    h("div", { class: "bl-head" }, h("span", { class: "bl-label", title: r.label }, r.label), h("span", { class: "bl-value" }, r.text != null ? r.text : String(r.value))),
    meter(r.value, top, r.cls || "", `${r.label}: ${r.text != null ? r.text : r.value}`),
    r.sub ? h("div", { class: "bl-sub" }, r.sub) : null)));
}

// GitHub-style five blocks: green for added lines, red for removed ones.
export function diffBlocks(add, del, n = 5) {
  const total = add + del;
  let a = total ? Math.round((add / total) * n) : 0;
  let d = total ? Math.round((del / total) * n) : 0;
  if (add && !a) a = 1;
  if (del && !d) d = 1;
  while (a + d > n) { if (a >= d) a -= 1; else d -= 1; }
  return h("span", { class: "diff-blocks", "aria-hidden": "true" },
    Array.from({ length: n }, (_, i) => h("span", { class: i < a ? "add" : i < a + d ? "del" : "" })));
}
