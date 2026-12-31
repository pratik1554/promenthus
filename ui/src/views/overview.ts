import { api, type SeriesInfo } from "../api.js";
import { clear, h } from "../dom.js";
import { formatAge, formatCount, formatSeries, formatUptime, formatValue } from "../format.js";
import { icon } from "../icons.js";
import type { View } from "./view.js";

function kpiCard(iconName: string, accent: string, label: string, sub: string) {
  const value = h("div", { class: "kpi-value" }, "—");
  const card = h(
    "div",
    { class: "card kpi" },
    h("div", { class: `kpi-icon ${accent}` }, icon(iconName, 19)),
    h("div", { class: "kpi-body" }, h("div", { class: "kpi-label" }, label), value, h("div", { class: "kpi-sub" }, sub)),
  );
  return { card, value, caption: card.querySelector<HTMLElement>(".kpi-sub")! };
}

// A browser observation is a new (series, timestamp), never a timer estimate.
// The first poll establishes a baseline, including data restored from disk.
const hostNames = new Set([
  "host.cpu.usage", "host.mem.usage", "host.disk.usage", "host.disk.read.bps",
  "host.disk.write.bps", "host.disk.read.iops", "host.disk.write.iops",
  "host.net.rx.bps", "host.net.tx.bps",
]);

export function trackHostReadings() {
  const latest = new Map<string, number>();
  let observed = 0;
  let previousUptime = 0;
  return (rows: SeriesInfo[], uptime: number) => {
    if (uptime < previousUptime) {
      latest.clear();
      observed = 0;
    }
    previousUptime = uptime;
    for (const { name, ts } of rows) {
      if (!hostNames.has(name) || ts === undefined || !Number.isFinite(ts)) continue;
      const prior = latest.get(name);
      if (prior !== undefined && ts <= prior) continue;
      if (prior !== undefined) observed++;
      latest.set(name, ts);
    }
    return observed;
  };
}

export function createOverviewView(): View {
  let seriesVal!: HTMLDivElement;
  let samplesVal!: HTMLDivElement;
  let samplesCaption!: HTMLElement;
  const observedVal = h("span", {}, "—");
  const collector = h("span", {}, "—");
  const storage = h("span", {}, "—");
  const tickAge = h("span", {}, "—");
  const observe = trackHostReadings();
  let alertsVal!: HTMLDivElement;
  let uptimeVal!: HTMLDivElement;
  let coreEl!: HTMLElement;
  let apiEl!: HTMLElement;
  let healthBadge!: HTMLElement;
  let recentBody!: HTMLTableSectionElement;
  let recentEmpty!: HTMLElement;

  return {
    title: "Overview",
    subtitle: "System health, key counters, and the most recently active series",

    mount(container) {
      const series = kpiCard("series", "accent-blue", "Active series", "Time series in the C core");
      const samples = kpiCard("samples", "accent-cyan", "Samples ingested", "Host and API samples · cumulative");
      const alerts = kpiCard("routed", "accent-violet", "Alerts routed", "Cumulative total");
      const uptime = kpiCard("uptime", "accent-emerald", "API uptime", "Current process");
      seriesVal = series.value;
      samplesVal = samples.value;
      samplesCaption = samples.caption;
      alertsVal = alerts.value;
      uptimeVal = uptime.value;

      coreEl = h("code", {}, "—");
      apiEl = h("code", {}, "—");
      healthBadge = h("span", { class: "badge badge-neutral" }, "checking…");

      const statusCard = h(
        "section",
        { class: "card" },
        h("div", { class: "card-head" }, h("h2", {}, "System status")),
        h(
          "dl",
          { class: "status-list" },
          h("div", { class: "status-row" }, h("dt", {}, "API health"), h("dd", {}, healthBadge)),
          h("div", { class: "status-row" }, h("dt", {}, "Host collector"), h("dd", {}, collector)),
          h("div", { class: "status-row" }, h("dt", {}, "Last collection"), h("dd", {}, tickAge)),
          h("div", { class: "status-row" }, h("dt", {}, "Sample storage"), h("dd", {}, storage)),
          h("div", { class: "status-row", title: "New host readings seen since opening Overview. Refreshes may skip samples." },
            h("dt", {}, "Host readings seen on this page"), h("dd", {}, observedVal)),
          h("div", { class: "status-row" }, h("dt", {}, "Core version"), h("dd", {}, coreEl)),
          h("div", { class: "status-row" }, h("dt", {}, "API version"), h("dd", {}, apiEl)),
        ),
      );

      recentBody = h("tbody", {});
      recentEmpty = h(
        "div",
        { class: "empty", hidden: true },
        icon("inbox", 22),
        h("span", {}, "No series yet — ingest a sample from the Metrics page."),
      );
      const recentCard = h(
        "section",
        { class: "card recent" },
        h(
          "div",
          { class: "card-head" },
          h("h2", {}, "Recent series"),
          h("a", { class: "link", href: "#/metrics" }, "View all →"),
        ),
        h(
          "div",
          { class: "table-wrap" },
          h(
            "table",
            {},
            h(
              "thead",
              {},
              h("tr", {}, h("th", {}, "Series"), h("th", { class: "num" }, "Last value"), h("th", { class: "num" }, "Updated")),
            ),
            recentBody,
          ),
        ),
        recentEmpty,
      );

      container.append(
        h("div", { class: "kpi-grid" }, series.card, samples.card, alerts.card, uptime.card),
        h("div", { class: "grid-2" }, statusCard, recentCard),
      );
    },

    async refresh(_active, health) {
      if (!recentBody) return;
      try {
        const [stats, page] = await Promise.all([api.stats(), api.series(0, 8)]);
        seriesVal.textContent = formatCount(stats.series_count);
        samplesVal.textContent = formatValue(stats.samples_ingested);
        samplesCaption.textContent = stats.counts_host_samples
          ? "Host and API samples · cumulative"
          : "Host counting unconfirmed · restart backend";
        const hosts = page.total <= page.series.length ? page.series
          : (await api.series(0, 100, "host.").catch(() => page)).series;
        observedVal.textContent = formatValue(observe(hosts, stats.uptime_seconds));
        alertsVal.textContent = formatCount(stats.alerts_routed);
        uptimeVal.textContent = formatUptime(stats.uptime_seconds);
        coreEl.textContent = stats.core_version;
        apiEl.textContent = `promenthus ${stats.api_version}`;
        healthBadge.className = health?.status === "ok" ? "badge badge-ok" : "badge badge-warn";
        healthBadge.textContent = health?.status === "ok" ? "Operational" : "Degraded";
        collector.textContent = health?.collector_running ? "Running" : health?.collector_enabled ? "Stopped" : "Disabled";
        storage.textContent = health?.persistence_failed ? "Write failed" : "No errors reported";
        tickAge.textContent = health?.last_tick_age_seconds == null ? "—" : formatAge(Date.now() / 1000 - health.last_tick_age_seconds);
        clear(recentBody);
        recentEmpty.hidden = page.series.length > 0;
        for (const s of page.series) {
          recentBody.append(
            h(
              "tr",
              {},
              h("td", {}, h("span", { class: "series-name" }, s.name)),
              h("td", { class: "num" }, formatSeries(s.name, s.value)),
              h("td", { class: "num muted" }, s.ts === undefined ? "—" : formatAge(s.ts)),
            ),
          );
        }
      } catch {
        healthBadge.className = "badge badge-off";
        healthBadge.textContent = "unreachable";
      }
    },
  };
}
