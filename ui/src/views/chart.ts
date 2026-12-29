import { api, type Point, type RuleState } from "../api.js";
import { h, clear } from "../dom.js";
import { formatValue } from "../format.js";

const SVG_NS = "http://www.w3.org/2000/svg";

function svgEl(tag: string, attrs: Record<string, string | number>): SVGElement {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
  return el;
}

function buildSvg(
  primary: Point[],
  compare: Point[] | null,
  ruleLines: RuleState[],
  width = 660,
  height = 280,
): SVGSVGElement {
  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, class: "chart-svg", role: "img" });
  const pad = { l: 50, r: 14, t: 16, b: 26 };
  const plotW = width - pad.l - pad.r;
  const plotH = height - pad.t - pad.b;
  const times = primary.concat(compare ?? []).map((p) => p.ts);
  const start = Math.min(...times);
  const end = Math.max(...times);
  const xs = (ts: number) => pad.l + plotW * (end === start ? 0.5 : (ts - start) / (end - start));

  let lo: number;
  let hi: number;
  if (compare) {
    lo = 0;
    hi = 1;
  } else {
    const vals = primary.map((p) => p.value);
    lo = Math.min(...vals);
    hi = Math.max(...vals);
    for (const p of primary) {
      if (p.min !== undefined) lo = Math.min(lo, p.min);
      if (p.max !== undefined) hi = Math.max(hi, p.max);
    }
    for (const r of ruleLines) {
      lo = Math.min(lo, r.threshold);
      hi = Math.max(hi, r.threshold);
    }
    if (hi - lo < 1e-9) {
      lo -= 1;
      hi += 1;
    }
    const margin = (hi - lo) * 0.06;
    lo -= margin;
    hi += margin;
  }
  const ys = (v: number) => pad.t + plotH - ((v - lo) / (hi - lo)) * plotH;

  for (let i = 0; i <= 4; i++) {
    const v = lo + ((hi - lo) * i) / 4;
    const y = ys(v);
    svg.append(svgEl("line", { x1: pad.l, x2: width - pad.r, y1: y, y2: y, class: "chart-grid" }));
    const label = svgEl("text", { x: pad.l - 6, y: y + 3.5, class: "chart-axis", "text-anchor": "end" });
    label.textContent = compare ? `${Math.round(v * 100)}%` : formatValue(v);
    svg.append(label);
  }

  const addSeries = (points: Point[], cls: "primary" | "compare") => {
    if (points.length === 0) return;
    let mapper: (v: number) => number;
    if (compare) {
      const vals = points.map((p) => p.value);
      const mn = Math.min(...vals);
      const mx = Math.max(...vals);
      mapper = (v) => ys(mx - mn < 1e-9 ? 0.5 : (v - mn) / (mx - mn));
    } else {
      mapper = ys;
    }
    const coords = points
      .map((p) => `${xs(p.ts).toFixed(1)},${mapper(p.value).toFixed(1)}`)
      .join(" ");
    svg.append(svgEl("polyline", { points: coords, class: `chart-line ${cls}` }));
    const last = points[points.length - 1];
    svg.append(svgEl("circle", { cx: xs(last.ts), cy: mapper(last.value), r: 3, class: `chart-dot ${cls}` }));
  };

  if (!compare) {
    const hasBand = primary.some(
      (p) => p.min !== undefined && p.max !== undefined && Math.abs(p.max - p.min) > 1e-9,
    );
    if (hasBand) {
      const topPts = primary.map((p) => `${xs(p.ts).toFixed(1)},${ys(p.max ?? p.value).toFixed(1)}`);
      const botPts = primary
        .slice()
        .reverse()
        .map((p) => `${xs(p.ts).toFixed(1)},${ys(p.min ?? p.value).toFixed(1)}`);
      svg.append(svgEl("polygon", { points: [...topPts, ...botPts].join(" "), class: "chart-band" }));
    }
  }

  addSeries(primary, "primary");
  if (compare) addSeries(compare, "compare");

  if (!compare) {
    for (const r of ruleLines) {
      const y = ys(r.threshold);
      svg.append(svgEl("line", { x1: pad.l, x2: width - pad.r, y1: y, y2: y, class: `chart-threshold ${r.severity}` }));
      const t = svgEl("text", { x: width - pad.r - 2, y: y - 4, class: `chart-threshold-label ${r.severity}`, "text-anchor": "end" });
      t.textContent = `${r.name} ${r.op} ${r.threshold}`;
      svg.append(t);
    }
  }

  const fmt = (ts: number) => {
    const date = new Date(ts * 1000);
    return end - start >= 86400 ? date.toLocaleString() : date.toLocaleTimeString();
  };
  const left = svgEl("text", { x: pad.l, y: height - 8, class: "chart-axis" });
  left.textContent = fmt(start);
  svg.append(left);
  const right = svgEl("text", { x: width - pad.r, y: height - 8, class: "chart-axis", "text-anchor": "end" });
  right.textContent = fmt(end);
  svg.append(right);
  return svg as SVGSVGElement;
}

function legendItem(swatch: string, text: string): HTMLElement {
  return h("span", {}, h("span", { class: `swatch ${swatch}` }), text);
}

export function openChart(series: string): void {
  const overlay = h("div", {
    class: "modal-overlay",
    role: "dialog",
    "aria-modal": "true",
    "aria-label": `Chart for ${series}`,
  });
  const close = () => {
    window.removeEventListener("keydown", onKey);
    overlay.remove();
  };
  const onKey = (e: KeyboardEvent) => {
    if (e.key === "Escape") close();
  };
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay) close();
  });
  window.addEventListener("keydown", onKey);

  const chartArea = h("div", { class: "chart-area" }, h("div", { class: "empty" }, "Loading chart…"));
  const legendEl = h("div", { class: "chart-legend" });
  const infoEl = h("span", { class: "muted" }, "");
  const rangeSel = h("select", { "aria-label": "Chart time range" });
  const ranges: { value: string; label: string }[] = [
    { value: "0.083333", label: "Last 5 min" },
    { value: "0.5", label: "Last 30 min" },
    { value: "1", label: "Last 1 hour" },
    { value: "4", label: "Last 4 hours" },
    { value: "24", label: "Last 24 hours" },
    { value: "168", label: "Last 7 days" },
  ];
  for (const r of ranges) rangeSel.append(h("option", { value: r.value }, r.label));
  rangeSel.value = "0.5";

  const compareSel = h("select", { "aria-label": "Compare with series" }, h("option", { value: "" }, "Compare: none"));

  const modal = h(
    "div",
    { class: "modal chart-modal" },
    h(
      "div",
      { class: "modal-head" },
      h("h3", {}, h("span", { class: "series-name" }, series)),
      h(
        "div",
        { class: "modal-actions" },
        rangeSel,
        compareSel,
        h("button", { class: "icon-btn", type: "button", "aria-label": "Close chart", onclick: close }, iconX()),
      ),
    ),
    infoEl,
    legendEl,
    chartArea,
  );
  overlay.append(modal);
  document.body.append(overlay);

  let primary: Point[] = [];
  let compare: Point[] | null = null;
  let rules: RuleState[] = [];

  function render(): void {
    clear(chartArea);
    clear(legendEl);
    if (primary.length === 0) {
      chartArea.append(h("div", { class: "empty" }, "No data points for this series."));
      return;
    }
    chartArea.append(buildSvg(primary, compare, rules));
    const last = primary[primary.length - 1];
    legendEl.append(
      legendItem("primary", `${series} — last ${formatValue(last.value)} · ${primary.length} points`),
    );
    if (compare) {
      const lastC = compare[compare.length - 1];
      legendEl.append(
        legendItem("compare", `${compareSel.value} — last ${formatValue(lastC.value)} (normalized)`),
      );
    } else {
      if (compareSel.value) {
        legendEl.append(h("span", {}, `${compareSel.value} — no comparison data available`));
      }
      const hasBand = primary.some(
        (p) => p.min !== undefined && p.max !== undefined && Math.abs(p.max - p.min) > 1e-9,
      );
      if (hasBand) legendEl.append(h("span", {}, h("span", { class: "swatch band" }), "min–max band"));
      for (const r of rules) {
        legendEl.append(legendItem(r.severity, `${r.name}: ${r.op} ${r.threshold}`));
      }
    }
  }

  let sourceLabel = "raw samples";

  function updateInfo(): void {
    const label = ranges.find((r) => r.value === rangeSel.value)?.label ?? "window";
    const span = primary.length > 0 ? primary[primary.length - 1].ts - primary[0].ts : 0;
    infoEl.textContent = `${label} · span ${span}s · ${sourceLabel} · ${rules.length} threshold rule${
      rules.length === 1 ? "" : "s"
    }`;
  }

  let requestId = 0;
  async function loadWindow(): Promise<void> {
    const id = ++requestId;
    const hours = Number(rangeSel.value);
    const other = compareSel.value;
    const fetchPoints = async (name: string) => {
      try {
        return await api.queryRange(name, hours, 240);
      } catch {
        const data = await api.query(name, 256);
        const cutoff = Date.now() / 1000 - hours * 3600;
        return { points: data.points.filter((p) => p.ts >= cutoff), source: "memory" };
      }
    };
    try {
      const [data, second] = await Promise.all([
        fetchPoints(series),
        other ? fetchPoints(other).catch(() => null) : null,
      ]);
      if (id !== requestId) return;
      primary = data.points;
      compare = second?.points.length ? second.points : null;
      sourceLabel = data.source === "rollups" ? "1-min rollups"
        : data.source === "memory" ? "memory ring" : "raw samples";
      updateInfo();
      render();
    } catch {
      if (id !== requestId) return;
      clear(chartArea);
      clear(legendEl);
      infoEl.textContent = "";
      chartArea.append(h("div", { class: "empty" }, "Failed to load chart data."));
    }
  }

  rangeSel.addEventListener("change", () => void loadWindow());
  compareSel.addEventListener("change", () => void loadWindow());

  void (async () => {
    try {
      const [active, page] = await Promise.all([api.activeAlerts(), api.series(0, 100)]);
      rules = active.rules.filter((r) => r.series === series);
      for (const s of page.series) {
        if (s.name !== series) compareSel.append(h("option", { value: s.name }, s.name));
      }
    } catch {
      /* rules and compare list are optional */
    }
    await loadWindow();
  })();
}

function iconX(): SVGSVGElement {
  const svg = svgEl("svg", { viewBox: "0 0 24 24", width: 14, height: 14, fill: "none", stroke: "currentColor", "stroke-width": 1.8, "stroke-linecap": "round" });
  svg.innerHTML = '<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>';
  return svg as SVGSVGElement;
}
