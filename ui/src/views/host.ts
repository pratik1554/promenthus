import { api, type ActiveAlerts, type ProcessInfo, type RuleState } from "../api.js";
import { clear, h, toast } from "../dom.js";
import { formatBps, formatBytes, formatCount, formatEta, formatValue } from "../format.js";
import { icon } from "../icons.js";
import { sparkline } from "../sparkline.js";
import { openChart } from "./chart.js";
import { createHistory } from "./history.js";
import type { View } from "./view.js";

function gauge(label: string, color: string, symbol: string, key: string) {
  const title = h("span", { class: "gauge-label" }, label);
  const value = h("strong", {}, "—");
  const sub = h("span", { class: "gauge-sub" }, "Waiting for samples…");
  const level = h("span", { class: "gauge-state" });
  const dial = h("span", { class: "dial", "aria-hidden": "true" }, icon(symbol, 27));
  const ns = "http://www.w3.org/2000/svg";
  const ring = document.createElementNS(ns, "svg");
  ring.setAttribute("viewBox", "0 0 100 100");
  const arc = document.createElementNS(ns, "circle");
  for (const attr of ["cx", "cy"]) arc.setAttribute(attr, "50");
  arc.setAttribute("r", "41");
  arc.setAttribute("pathLength", "100");
  arc.setAttribute("transform", "rotate(135 50 50)");
  arc.setAttribute("stroke-dasharray", "75 100");
  ring.append(arc.cloneNode());
  arc.setAttribute("class", "reading");
  arc.setAttribute("stroke-dasharray", "0 100");
  const marks = document.createElementNS(ns, "g");
  ring.append(arc, marks);
  dial.append(ring);
  const card = h("button", { class: "card gauge-card " + color, type: "button", title: "Explore " + key,
    onclick: () => openChart(key) },
    h("span", { class: "gauge-body" }, title, h("span", { class: "gauge-value" }, value, h("small", {}, "%")), sub), dial, level);
  function update(n: number, caption: string, rules: RuleState[]) {
    const matched = rules.filter(r => r.series === key);
    const active = matched.find(r => r.state === "firing") ?? matched.find(r => r.state === "pending");
    value.textContent = n.toFixed(1);
    sub.textContent = caption;
    level.textContent = active?.state ?? "";
    level.className = "gauge-state " + (active?.state ?? "");
    arc.setAttribute("stroke-dasharray", Math.min(75, Math.max(0, n * .75)) + " 100");
    marks.replaceChildren();
    for (const rule of matched) {
      if (rule.threshold < 0 || rule.threshold > 100) continue;
      const mark = document.createElementNS(ns, "path");
      mark.setAttribute("d", "M97 50h2");
      mark.setAttribute("transform", `rotate(${135 + rule.threshold * 2.7} 50 50)`);
      mark.setAttribute("class", rule.severity);
      marks.append(mark);
    }
    card.title = ["Explore " + key, ...matched.map(r => r.name + " " + r.op + " " + r.threshold + "%")].join("\n");
  }
  return { card, title, update };
}

function ioRow(label: string, key: string, direction: "down" | "up", format = formatBps) {
  const value = h("strong", {}, "—");
  const spark = h("span", { class: "io-spark" });
  const row = h("button", { class: "io-row " + direction, type: "button", title: "Explore " + key, onclick: () => openChart(key) },
    h("span", { class: "io-label" }, icon(direction, 15), label), value, spark);
  async function update(n?: number) {
    value.textContent = n == null ? "—" : format(n);
    try {
      const { points } = await api.query(key, 48);
      if (row.isConnected && points.length > 1) spark.replaceChildren(sparkline(points.map(p => p.value), 112, 30));
    } catch { spark.replaceChildren(); }
  }
  return { row, update };
}

export function createHostView(): View {
  const cpu = gauge("CPU usage", "cpu", "cpu", "host.cpu.usage");
  const memory = gauge("Memory", "memory", "memory", "host.mem.usage");
  const disk = gauge("Disk usage", "disk", "disk", "host.disk.usage");
  const history = createHistory();
  const ops = (n: number) => formatCount(Math.round(n));
  const io = [
    ioRow("Read", "host.disk.read.bps", "down"), ioRow("Write", "host.disk.write.bps", "up"),
    ioRow("Read", "host.disk.read.iops", "down", ops), ioRow("Write", "host.disk.write.iops", "up", ops),
    ioRow("Received", "host.net.rx.bps", "down"), ioRow("Sent", "host.net.tx.bps", "up"),
  ];
  function ioCard(label: string, symbol: string, i: number) {
    return h("section", { class: "card io-card" },
      h("div", { class: "card-head" }, h("h2", {}, icon(symbol, 17), label)),
      io[i].row, io[i + 1].row);
  }
  const alertStrip = h("div", { class: "alert-strip" });
  const forecastList = h("div", { class: "alert-strip" });
  const forecastSummary = h("summary");
  const forecasts = h("details", { class: "card forecasts", hidden: true }, forecastSummary, forecastList);
  const status = h("a", { class: "host-status", href: "#/alerts" });
  const procBody = h("tbody");
  const procEmpty = h("div", { class: "empty" }, "Waiting for processes…");
  const sort = h("select", { "aria-label": "Sort processes by" },
    h("option", { value: "cpu" }, "By CPU"), h("option", { value: "memory" }, "By memory"));
  let processRequest = 0;

  async function loadProcesses() {
    const id = ++processRequest;
    try {
      const { processes } = await api.processes(8, sort.value === "memory" ? "memory" : "cpu");
      if (id !== processRequest) return;
      procEmpty.hidden = processes.length > 0;
      procEmpty.textContent = "No process data";
      procBody.replaceChildren(...processes.map((p: ProcessInfo) =>
        h("tr", {},
          h("td", {}, h("div", { class: "process-name", title: p.name }, icon("terminal", 15), h("span", {}, p.name))),
          h("td", { class: "num muted" }, p.pid),
          h("td", { class: "num" }, p.cpu_percent.toFixed(1) + "%"),
          h("td", { class: "num" }, formatBytes(p.mem_bytes)))));
    } catch {
      if (id !== processRequest) return;
      clear(procBody);
      procEmpty.hidden = false;
      procEmpty.textContent = "Processes unavailable";
    }
  }
  sort.onchange = () => void loadProcesses();

  function renderAlerts(rules: RuleState[]) {
    clear(alertStrip);
    const items = rules.filter(r => r.state !== "ok");
    const upcoming = rules.filter(r => r.state === "ok" && r.eta_seconds != null && r.eta_seconds <= 3600)
      .sort((a, b) => a.eta_seconds! - b.eta_seconds!);
    clear(forecastList);
    forecasts.hidden = upcoming.length === 0;
    if (upcoming.length) {
      const next = upcoming[0];
      forecastSummary.textContent = "Threshold forecasts (" + upcoming.length + ") · " +
        next.series + " may reach " + next.threshold + (/^host\.(cpu|mem|disk)\.usage$/.test(next.series) ? "%" : "") + " in ~" + formatEta(next.eta_seconds!);
    }
    for (const r of upcoming) {
      forecastList.append(h("div", { class: "alert-banner forecast" }, icon("uptime", 16),
        h("div", { class: "alert-banner-text" }, h("strong", {}, r.name),
          h("div", { class: "alert-banner-value" }, r.series + " " + r.op + " " + r.threshold)),
        h("a", { class: "link", href: "#/alerts" }, "In ~" + formatEta(r.eta_seconds!))));
    }
    const firing = rules.filter(r => r.state === "firing").length;
    const pending = rules.filter(r => r.state === "pending").length;
    const label = firing ? firing + " firing" : pending ? pending + " pending" : "No active alerts";
    status.className = "host-status " + (firing ? "firing" : pending ? "pending" : "healthy");
    status.replaceChildren(icon(firing || pending ? "alerts" : "check", 15), label);
    for (const r of items) {
      const unit = /^host\.(cpu|mem|disk)\.usage$/.test(r.series) ? "%" : "";
      const detail = (r.value == null ? "—" : formatValue(r.value) + unit) + " " + r.op + " " + r.threshold + unit;
      alertStrip.append(h("div", { class: "alert-banner " + r.severity },
        icon("alerts", 16),
        h("div", { class: "alert-banner-text" }, h("strong", {}, r.summary || r.name),
          h("div", { class: "alert-banner-value" }, r.series + " · " + detail),
          r.state === "firing" && r.runbook ? h("div", { class: "alert-runbook" }, r.runbook) : null),
        h("a", { class: "link", href: "#/alerts" }, r.state + (r.silenced ? " · muted" : ""))));
    }
  }

  async function runSimulate(kind: "cpu" | "io"): Promise<void> {
    const seconds = kind === "cpu" ? 30 : 10;
    try {
      const res = await api.simulate(kind, seconds);
      toast(
        kind === "cpu"
          ? `CPU load started for ${res.seconds}s (${res.workers ?? 1} workers)`
          : `Disk I/O burst started for ${res.seconds}s`,
        "info",
      );
    } catch (err) {
      toast(`Simulation failed: ${err instanceof Error ? err.message : String(err)}`, "error");
    }
  }


  const simulation = h("dialog", { class: "modal simulate", "aria-label": "Simulate load" });
  const simulate = (kind: "cpu" | "io") => {
    simulation.close();
    void runSimulate(kind);
  };
  simulation.append(
    h("div", { class: "modal-head" }, h("h3", {}, "Simulate load"),
      h("button", { class: "icon-btn", "aria-label": "Close", onclick: () => simulation.close() }, icon("x"))),
    h("p", { class: "muted" }, "Choose a temporary load on this machine. This can trigger real alert notifications."),
    h("div", { class: "tools-row" },
      h("button", { class: "btn btn-ghost", onclick: () => simulate("cpu") }, icon("cpu"), "CPU load · 30s"),
      h("button", { class: "btn btn-ghost", onclick: () => simulate("io") }, icon("disk"), "Disk I/O · 10s")));

  return {
    title: "Host monitor",
    subtitle: "Waiting for host data…",
    mount(container) {
      document.getElementById("page-actions")?.append(
        h("button", { type: "button", class: "btn btn-primary", onclick: () => simulation.showModal() }, icon("bolt", 16), "Simulate load"));
      document.getElementById("page-status")?.append(status);
      container.append(simulation,
        h("div", { class: "grid-3" }, cpu.card, memory.card, disk.card),
        alertStrip,
        h("div", { class: "host-main" }, history.card,
          h("section", { class: "card processes" },
            h("div", { class: "card-head" }, h("h2", {}, "Top processes"), sort),
            h("div", { class: "table-wrap" },
              h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Process"),
                ...["PID", "CPU", "Memory"].map(s => h("th", { class: "num" }, s)))), procBody)), procEmpty)),
        h("div", { class: "grid-3" }, ioCard("Disk throughput", "disk", 0), ioCard("Disk IOPS", "samples", 2),
          ioCard("Network traffic", "network", 4)), forecasts);
    },

    async refresh(active?: ActiveAlerts) {
      const subtitle = document.getElementById("page-subtitle")!;
      if (active) renderAlerts(active.rules);
      else {
        status.className = "host-status pending";
        status.textContent = "Alerts unavailable";
        forecasts.hidden = true;
        clear(alertStrip);
      }
      const refreshPanels = Promise.all([history.refresh(), loadProcesses()]);
      try {
        const { stats, disk_path, interval_seconds, collector_running } = await api.host();
        if (!cpu.card.isConnected) return;
        if (!stats) {
          subtitle.textContent = collector_running ? "Waiting for host data…" : "Host collection is off";
          return;
        }
        const rules = active?.rules ?? [];
        const time = new Date((stats.collected_at ?? stats.sampled_at) * 1000).toLocaleTimeString();
        subtitle.textContent = (collector_running ? "Last sample at " : "Collector stopped · Last sample at ") + time;
        const warning = rules.filter(r => r.series === "host.cpu.usage" && r.op.startsWith(">"))
          .sort((a,b) => a.threshold - b.threshold)[0];
        cpu.update(stats.cpu_percent, warning ? "Threshold at " + warning.threshold + "%" : "Sample interval · " + interval_seconds + "s", rules);
        const used = (value: number, total: number) => formatBytes(value) + " of " + formatBytes(total);
        memory.update(stats.mem_percent, used(stats.mem_used_bytes, stats.mem_total_bytes), rules);
        disk.title.textContent = disk_path ? "Disk usage (" + disk_path + ")" : "Disk usage";
        disk.update(stats.disk_percent, used(stats.disk_used_bytes, stats.disk_total_bytes), rules);
        const readings = [stats.disk_read_bps, stats.disk_write_bps, stats.disk_read_iops,
          stats.disk_write_iops, stats.net_rx_bps, stats.net_tx_bps];
        await Promise.all(io.map((row, i) => row.update(readings[i])));
      } catch {
        if (cpu.card.isConnected) subtitle.textContent = "Host data unavailable";
      } finally { await refreshPanels; }
    },
  };
}
