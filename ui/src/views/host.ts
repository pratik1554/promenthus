import { api, type ActiveAlerts, type HostStats, type ProcessInfo, type RuleState } from "../api.js";
import { clear, h, toast } from "../dom.js";
import { formatAge, formatBps, formatBytes, formatCount, formatEta, formatValue } from "../format.js";
import { icon } from "../icons.js";
import { sparkline } from "../sparkline.js";
import { openChart } from "./chart.js";
import type { View } from "./view.js";

const FORECAST_BANNER_SECONDS = 3600;

interface GaugeRefs {
  card: HTMLElement;
  titleTextEl: HTMLElement;
  valueEl: HTMLElement;
  subEl: HTMLElement;
  fillEl: HTMLElement;
  badgeEl: HTMLElement;
  trackEl: HTMLElement;
  series: string;
  markersAdded: boolean;
}

interface IoTileRefs {
  series: string;
  valueEl: HTMLElement;
  sparkEl: HTMLElement;
  format: (v: number) => string;
}

function buildGauge(title: string, iconName: string, accent: string, series: string): GaugeRefs {
  const titleTextEl = h("span", {}, title);
  const valueEl = h("div", { class: "gauge-value" }, "—");
  const subEl = h("div", { class: "gauge-sub muted" }, "waiting for first sample");
  const fillEl = h("div", { class: "gauge-fill" });
  const trackEl = h("div", { class: "gauge-track" }, fillEl);
  const badgeEl = h("span", { class: "badge badge-neutral" }, "waiting");
  const card = h(
    "section",
    { class: "card gauge-card", title: "Click to open chart" },
    h(
      "div",
      { class: "card-head" },
      h("h2", {}, h("span", { class: `gauge-icon ${accent}` }, icon(iconName, 14)), titleTextEl),
      badgeEl,
    ),
    valueEl,
    trackEl,
    subEl,
  );
  card.addEventListener("click", () => openChart(series));
  return { card, titleTextEl, valueEl, subEl, fillEl, badgeEl, trackEl, series, markersAdded: false };
}

function applyGauge(gauge: GaugeRefs, percent: number, rules: RuleState[]): void {
  const clamped = Math.max(0, Math.min(100, percent));
  gauge.valueEl.textContent = `${percent.toFixed(1)}%`;
  gauge.fillEl.style.width = `${clamped}%`;

  if (!gauge.markersAdded && rules.length > 0) {
    gauge.markersAdded = true;
    for (const rule of rules) {
      const marker = h("span", {
        class: `gauge-marker ${rule.severity}`,
        style: `left:${Math.max(0, Math.min(100, rule.threshold))}%`,
        title: `${rule.name}: ${rule.series} ${rule.op} ${rule.threshold}`,
      });
      gauge.trackEl.append(marker);
    }
  }

  const firing = rules.some((r) => r.state === "firing");
  const pending = rules.some((r) => r.state === "pending");
  gauge.fillEl.className = "gauge-fill" + (firing ? " fill-critical" : pending ? " fill-warning" : "");
  gauge.badgeEl.className = "badge " + (firing ? "badge-off" : pending ? "badge-warn" : "badge-ok");
  gauge.badgeEl.textContent = firing ? "Firing" : pending ? "Pending" : "Normal";
}

function buildIoTile(label: string, series: string, format: (v: number) => string): IoTileRefs {
  const valueEl = h("div", { class: "io-value" }, "—");
  const sparkEl = h("div", { class: "io-spark" });
  const tile = h("div", { class: "io-tile" }, h("div", { class: "io-label" }, label), valueEl, sparkEl);
  tile.dataset.series = series;
  return { series, valueEl, sparkEl, format };
}

export function createHostView(): View {
  let gauges: GaugeRefs[] = [];
  let ioRefs: IoTileRefs[] = [];
  let alertStrip!: HTMLElement;
  let alertCount!: HTMLElement;
  let intervalNote!: HTMLElement;
  let procBody!: HTMLTableSectionElement;
  let procEmpty!: HTMLElement;
  let procSort: "cpu" | "memory" = "cpu";
  let procButtons: { cpu: HTMLButtonElement; memory: HTMLButtonElement } | undefined;

  function renderAlertStrip(rules: RuleState[]): void {
    clear(alertStrip);
    const firing = rules
      .filter((r) => r.state === "firing")
      .sort((a, b) => (a.severity === b.severity ? a.name.localeCompare(b.name) : a.severity === "critical" ? -1 : 1));
    const pending = rules.filter((r) => r.state === "pending");
    const forecasts = rules
      .filter((r) => r.state !== "firing" && r.eta_seconds != null && r.eta_seconds <= FORECAST_BANNER_SECONDS)
      .sort((a, b) => (a.eta_seconds ?? 0) - (b.eta_seconds ?? 0));

    const total = firing.length + pending.length;
    alertCount.textContent =
      total === 0 && forecasts.length === 0
        ? "all clear"
        : `${firing.length} firing · ${pending.length} pending${forecasts.length ? ` · ${forecasts.length} forecast` : ""}`;

    if (total === 0 && forecasts.length === 0) {
      alertStrip.append(
        h("div", { class: "alert-ok" }, h("span", { class: "badge badge-ok" }, "All systems normal"),
          h("span", {}, "No resource thresholds are being approached.")),
      );
      return;
    }

    for (const rule of [...firing, ...pending]) {
      const label = rule.state === "firing" ? "Firing" : "Pending";
      const badgeClass = rule.silenced ? "badge badge-neutral" : rule.state === "firing" ? "badge badge-off" : "badge badge-warn";
      alertStrip.append(
        h(
          "div",
          { class: `alert-banner ${rule.severity}` },
          icon("alerts", 16),
          h(
            "div",
            { class: "alert-banner-text" },
            h("strong", {}, rule.summary || rule.name),
            h(
              "div",
              { class: "alert-banner-value" },
              `${rule.name} · ${rule.value === null ? "—" : formatValue(rule.value)}% ${rule.op} ${rule.threshold}%` +
                (rule.state === "firing" && rule.since ? ` · since ${formatAge(rule.since)}` : "") +
                (rule.silenced ? " · muted" : ""),
            ),
            rule.state === "firing" && rule.runbook ? h("div", { class: "alert-runbook" }, rule.runbook) : null,
          ),
          h("span", { class: badgeClass }, rule.silenced ? "Silenced" : label),
        ),
      );
    }
    for (const rule of forecasts) {
      const eta = rule.eta_seconds ?? 0;
      alertStrip.append(
        h(
          "div",
          { class: "alert-banner forecast" },
          icon("uptime", 16),
          h(
            "div",
            { class: "alert-banner-text" },
            h("strong", {}, `Forecast: ${rule.summary || rule.name}`),
            h(
              "div",
              { class: "alert-banner-value" },
              `${rule.name} · ${rule.value === null ? "—" : formatValue(rule.value)}% → ${rule.op === "<" || rule.op === "<=" ? "" : ""}${rule.threshold}% in ~${formatEta(eta)}`,
            ),
          ),
          h("span", { class: "badge badge-info" }, "Forecast"),
        ),
      );
    }
  }

  function renderProcesses(procs: ProcessInfo[]): void {
    clear(procBody);
    procEmpty.hidden = procs.length > 0;
    for (const p of procs) {
      procBody.append(
        h(
          "tr",
          {},
          h("td", {}, h("span", { class: "series-name" }, p.name)),
          h("td", { class: "num muted" }, String(p.pid)),
          h("td", { class: "num" }, `${p.cpu_percent.toFixed(1)}%`),
          h("td", { class: "num" }, formatBytes(p.mem_bytes)),
        ),
      );
    }
  }

  async function loadProcesses(): Promise<void> {
    try {
      const data = await api.processes(8, procSort);
      if (procButtons) {
        procButtons.cpu.classList.toggle("btn-active", procSort === "cpu");
        procButtons.memory.classList.toggle("btn-active", procSort === "memory");
      }
      renderProcesses(data.processes);
    } catch {
      /* keep previous table */
    }
  }

  async function refreshSparks(): Promise<void> {
    await Promise.all(
      ioRefs.map(async (ref) => {
        try {
          const data = await api.query(ref.series, 60);
          if (data.points.length < 2 || !ref.sparkEl.isConnected) return;
          ref.sparkEl.replaceChildren(sparkline(data.points.map((p) => p.value), 180, 28));
        } catch {
          /* keep previous sparkline */
        }
      }),
    );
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

  return {
    title: "Host",
    subtitle: "Live resource utilization of this machine, with alert thresholds",

    mount(container) {
      gauges = [
        buildGauge("CPU Utilization", "cpu", "accent-blue", "host.cpu.usage"),
        buildGauge("Memory Utilization", "memory", "accent-violet", "host.mem.usage"),
        buildGauge("Disk Space (C:)", "disk", "accent-cyan", "host.disk.usage"),
      ];

      ioRefs = [
        buildIoTile("Read throughput", "host.disk.read.bps", formatBps),
        buildIoTile("Write throughput", "host.disk.write.bps", formatBps),
        buildIoTile("Read IOPS", "host.disk.read.iops", (v) => formatCount(Math.round(v))),
        buildIoTile("Write IOPS", "host.disk.write.iops", (v) => formatCount(Math.round(v))),
        buildIoTile("Network RX", "host.net.rx.bps", formatBps),
        buildIoTile("Network TX", "host.net.tx.bps", formatBps),
      ];

      alertStrip = h("div", { class: "alert-strip", "aria-live": "polite" });
      alertCount = h("span", { class: "muted" }, "");
      intervalNote = h("span", { class: "muted" }, "");
      procBody = h("tbody", {});
      procEmpty = h("div", { class: "empty", hidden: true }, icon("inbox", 22), h("span", {}, "No process data."));

      const cpuBtn = h("button", { class: "btn btn-ghost btn-sm", type: "button" }, "By CPU");
      const memBtn = h("button", { class: "btn btn-ghost btn-sm", type: "button" }, "By Memory");
      procButtons = { cpu: cpuBtn, memory: memBtn };
      cpuBtn.addEventListener("click", () => {
        procSort = "cpu";
        void loadProcesses();
      });
      memBtn.addEventListener("click", () => {
        procSort = "memory";
        void loadProcesses();
      });

      const simCpu = h("button", { class: "btn btn-ghost btn-sm", type: "button" }, icon("cpu", 14), "CPU load · 30s");
      simCpu.addEventListener("click", () => void runSimulate("cpu"));
      const simIo = h("button", { class: "btn btn-ghost btn-sm", type: "button" }, icon("disk", 14), "Disk I/O burst · 10s");
      simIo.addEventListener("click", () => void runSimulate("io"));

      container.append(
        h("div", { class: "grid-3" }, gauges.map((g) => g.card)),
        h(
          "section",
          { class: "card" },
          h("div", { class: "card-head" }, h("h2", {}, "Resource alerts"), alertCount),
          alertStrip,
        ),
        h(
          "section",
          { class: "card" },
          h("div", { class: "card-head" }, h("h2", {}, "Disk I/O & Network"), intervalNote),
          h("div", { class: "io-grid" }, ioRefs.map((r) => r.sparkEl.parentElement as HTMLElement)),
        ),
        h(
          "div",
          { class: "grid-2" },
          h(
            "section",
            { class: "card" },
            h("div", { class: "card-head" }, h("h2", {}, "Top processes"), h("div", { class: "row-actions" }, cpuBtn, memBtn)),
            h(
              "div",
              { class: "table-wrap" },
              h(
                "table",
                {},
                h(
                  "thead",
                  {},
                  h("tr", {}, h("th", {}, "Process"), h("th", { class: "num" }, "PID"), h("th", { class: "num" }, "CPU"), h("th", { class: "num" }, "Memory")),
                ),
                procBody,
              ),
            ),
            procEmpty,
          ),
          h(
            "section",
            { class: "card" },
            h("div", { class: "card-head" }, h("h2", {}, "Simulate load"), h("span", { class: "muted" }, "bounded demo bursts")),
            h(
              "p",
              { class: "muted" },
              "Push this machine past its thresholds to watch gauges, forecasts, and alerts react live.",
            ),
            h("div", { class: "tools-row" }, simCpu, simIo),
          ),
        ),
      );
    },

    async refresh(preloadedAlerts?: ActiveAlerts) {
      if (gauges.length === 0) return;
      try {
        const [snap, alerts] = await Promise.all([
          api.host(),
          preloadedAlerts ? Promise.resolve(preloadedAlerts) : api.activeAlerts(),
        ]);
        const stats: HostStats | null = snap.stats;
        const rules = alerts.rules;

        const mountLabel = snap.disk_path || "C:";
        gauges[2].titleTextEl.textContent = `Disk Space (${mountLabel})`;

        if (snap.interval_seconds !== null) {
          intervalNote.textContent = `Disk (all physical) + non-loopback NICs · mount ${mountLabel} · every ${snap.interval_seconds}s`;
        }
        renderAlertStrip(rules);
        void loadProcesses();

        if (!stats) {
          for (const g of gauges) {
            g.valueEl.textContent = "—";
            g.fillEl.style.width = "0%";
            g.badgeEl.className = "badge badge-neutral";
            g.badgeEl.textContent = "waiting";
            g.subEl.textContent = "waiting for first sample";
          }
          return;
        }

        const rulesFor = (series: string) => rules.filter((r) => r.series === series);
        const etaFor = (series: string): string => {
          const etas = rulesFor(series)
            .filter((r) => r.state !== "firing" && r.eta_seconds != null)
            .map((r) => ({ thr: r.threshold, eta: r.eta_seconds as number }))
            .sort((a, b) => a.eta - b.eta);
          return etas.length ? ` · → ${etas[0].thr}% in ~${formatEta(etas[0].eta)}` : "";
        };

        applyGauge(gauges[0], stats.cpu_percent, rulesFor(gauges[0].series));
        gauges[0].subEl.textContent = `sampled ${formatAge(stats.sampled_at)}${etaFor(gauges[0].series)}`;

        applyGauge(gauges[1], stats.mem_percent, rulesFor(gauges[1].series));
        gauges[1].subEl.textContent = `${formatBytes(stats.mem_used_bytes)} of ${formatBytes(
          stats.mem_total_bytes,
        )} used${etaFor(gauges[1].series)}`;

        applyGauge(gauges[2], stats.disk_percent, rulesFor(gauges[2].series));
        gauges[2].subEl.textContent = `${formatBytes(stats.disk_used_bytes)} of ${formatBytes(
          stats.disk_total_bytes,
        )} used${etaFor(gauges[2].series)}`;

        const ioValues: Record<string, number> = {
          "host.disk.read.bps": stats.disk_read_bps,
          "host.disk.write.bps": stats.disk_write_bps,
          "host.disk.read.iops": stats.disk_read_iops,
          "host.disk.write.iops": stats.disk_write_iops,
          "host.net.rx.bps": stats.net_rx_bps ?? 0,
          "host.net.tx.bps": stats.net_tx_bps ?? 0,
        };
        for (const ref of ioRefs) {
          ref.valueEl.textContent = ref.format(ioValues[ref.series] ?? 0);
        }

        await refreshSparks();
      } catch {
        /* connectivity handled globally */
      }
    },
  };
}
