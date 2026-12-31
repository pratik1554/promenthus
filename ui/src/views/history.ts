import { api, type Point } from "../api.js";
import { h } from "../dom.js";

const series = [
  { name: "CPU", key: "host.cpu.usage", color: "cpu" },
  { name: "Memory", key: "host.mem.usage", color: "memory" },
  { name: "Disk", key: "host.disk.usage", color: "disk" },
];
const windows = [5, 15, 60, 360, 1440];

function nearestPoint(points: Point[], ts: number): Point | undefined {
  let lo = 0, hi = points.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (points[mid].ts < ts) lo = mid + 1;
    else hi = mid;
  }
  if (!lo) return points[0];
  if (lo === points.length || ts - points[lo - 1].ts <= points[lo].ts - ts) return points[lo - 1];
  return points[lo];
}

function svg(tag: string, attrs: Record<string, string | number>) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
  return el;
}

const timeLabel = (ts: number, seconds = false) => {
  const date = new Date(ts * 1000);
  return date.toTimeString().slice(0, seconds ? 8 : 5);
};

export function createHistory() {
  let minutes = 5;
  let seq = 0;
  let start = 0, end = 0;
  let cursor: number | null = null;
  let data: Point[][] = [[], [], []];
  const visible = new Set(series.map(s => s.key));
  const ranges = h("div", { class: "segmented", role: "group", "aria-label": "History time range" });
  const legend = h("div", { class: "legend" });
  const drawing = svg("svg", { viewBox: "0 0 1000 200", preserveAspectRatio: "none", "aria-hidden": "true" });
  const ticks = h("div", { class: "time-ticks" });
  const guide = h("div", { class: "guide", hidden: true });
  const tip = h("div", { class: "readout", hidden: true });
  const message = h("div", { class: "plot-message" }, "Waiting for samples…");
  const plot = h("div", { class: "plot", tabindex: "0", role: "group",
    "aria-label": "Resource history. Use left and right arrows to inspect values." },
    [100, 75, 50, 25, 0].map((n, i) => {
      const line = h("div", { class: "gridline" }, h("span", {}, n + "%"));
      line.style.top = i * 25 + "%";
      return line;
    }), drawing, ticks, message, guide, tip);
  const card = h("section", { class: "card history" },
    h("div", { class: "card-head" }, h("h2", {}, "Resource history"), ranges), legend, plot);

  function inspect(x: number | null) {
    cursor = x;
    if (x === null) plot.setAttribute("aria-label", "Resource history. Use left and right arrows to inspect values.");
    tip.hidden = guide.hidden = x === null || !end;
    if (x === null || !end) return;
    const ts = start + x * (end - start);
    guide.style.left = x * 100 + "%";
    tip.style.left = `clamp(0px, calc(${x * 100}% ${x > .5 ? "- 165px" : "+ 10px"}), 100% - 155px)`;
    tip.replaceChildren(h("strong", {}, timeLabel(ts, true)));
    series.forEach((s, i) => {
      if (!visible.has(s.key)) return;
      const p = nearestPoint(data[i], ts);
      const value = p && Math.abs(p.ts - ts) <= maxGap() ? p.value.toFixed(1) + "%" : "—";
      tip.append(h("div", { class: s.color }, h("i"), s.name, h("b", {}, value)));
    });
    plot.setAttribute("aria-label", "Resource history, " + tip.innerText.replace(/\n/g, " "));
  }

  function maxGap() {
    return Math.max(10, minutes * 60 / 60);
  }

  function draw() {
    drawing.replaceChildren();
    ticks.replaceChildren();
    const all = data.flat();
    end = 0;
    if (!all.length) {
      inspect(null);
      message.hidden = false;
      message.textContent = "Waiting for samples…";
      return;
    }
    message.hidden = true;
    start = Math.min(...all.map(p => p.ts));
    end = Math.max(...all.map(p => p.ts));
    start = Math.min(start, end - 10);
    const span = end - start;
    for (let j = 0; j <= 6; j++) {
      const label = h("span", {}, timeLabel(start + span * j / 6, span < 360));
      label.style.left = j / 6 * 100 + "%";
      ticks.append(label);
    }
    series.forEach((s, i) => {
      if (!visible.has(s.key) || !data[i].length) return;
      const layer = svg("g", { class: s.color });
      const fill = svg("linearGradient", { id: "area-" + i, x2: 0, y2: 1 });
      fill.append(svg("stop", { offset: 0, "stop-color": "currentColor", "stop-opacity": .18 }),
        svg("stop", { offset: 1, "stop-color": "currentColor", "stop-opacity": 0 }));
      layer.append(fill);
      let path = "", first = 0, last = 0, lastTime = 0, lastY = 0;
      function segment() {
        if (!path) return;
        if (first === last) {
          layer.append(svg("circle", { cx: last, cy: lastY, r: 3, fill: "currentColor" }));
          path = "";
          return;
        }
        layer.append(svg("path", { d: path + `L${last},200H${first}Z`, fill: `url(#area-${i})` }),
          svg("path", { d: path, stroke: "currentColor", "stroke-width": 2,
            "stroke-linecap": "round", "stroke-linejoin": "round", "vector-effect": "non-scaling-stroke", fill: "none" }));
        path = "";
      }
      for (const p of data[i]) {
        if (p.ts - lastTime > maxGap()) segment();
        lastTime = p.ts;
        last = Math.round((p.ts - start) / span * 1000);
        if (!path) first = last;
        lastY = 200 - Math.min(100, Math.max(0, p.value)) * 2;
        path += `${path ? "L" : "M"}${last},${lastY.toFixed(2)}`;
      }
      segment();
      drawing.append(layer);
    });
    inspect(cursor);
  }

  async function refresh() {
    const request = ++seq;
    try {
      const result = await Promise.all(series.map(s => api.queryRange(s.key, minutes / 60, 240)));
      if (request !== seq) return;
      data = result.map(r => r.points);
      draw();
    } catch {
      if (request !== seq) return;
      data = [[], [], []];
      draw();
      message.textContent = "History unavailable";
    }
  }

  for (const m of windows) {
    const btn = h("button", { type: "button", "aria-pressed": String(m === minutes) }, m < 60 ? m + "m" : m / 60 + "h");
    btn.onclick = () => {
      if (minutes === m) return;
      minutes = m;
      for (const child of Array.from(ranges.children)) child.setAttribute("aria-pressed", String(child === btn));
      void refresh();
    };
    ranges.append(btn);
  }
  for (const s of series) {
    const btn = h("button", { class: s.color, type: "button", "aria-pressed": "true", title: "Toggle " + s.name }, h("i"), s.name);
    btn.onclick = () => {
      if (visible.has(s.key)) {
        if (visible.size === 1) return;
        visible.delete(s.key);
      } else visible.add(s.key);
      btn.setAttribute("aria-pressed", String(visible.has(s.key)));
      draw();
    };
    legend.append(btn);
  }
  plot.onpointermove = e => {
    const rect = plot.getBoundingClientRect();
    inspect(Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width)));
  };
  plot.onpointerleave = plot.onblur = () => inspect(null);
  plot.onkeydown = e => {
    if (e.key === "Escape") inspect(null);
    if (!["ArrowLeft", "ArrowRight"].includes(e.key)) return;
    e.preventDefault();
    inspect(Math.max(0, Math.min(1, (cursor ?? 1) + (e.key === "ArrowLeft" ? -.02 : .02))));
  };
  return { card, refresh };
}
