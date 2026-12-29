import { api } from "../api.js";
import { clear, h } from "../dom.js";
import { formatAge, formatCount, formatUptime, formatValue } from "../format.js";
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
  return { card, value };
}

export function createOverviewView(): View {
  let seriesVal!: HTMLDivElement;
  let samplesVal!: HTMLDivElement;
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
      const samples = kpiCard("samples", "accent-cyan", "Samples ingested", "Since API start");
      const alerts = kpiCard("routed", "accent-violet", "Alerts routed", "Since API start");
      const uptime = kpiCard("uptime", "accent-emerald", "API uptime", "Current process");
      seriesVal = series.value;
      samplesVal = samples.value;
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
        { class: "card" },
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

    async refresh() {
      if (!recentBody) return;
      try {
        const [stats, page] = await Promise.all([api.stats(), api.series(0, 8)]);
        seriesVal.textContent = formatCount(stats.series_count);
        samplesVal.textContent = formatCount(stats.samples_ingested);
        alertsVal.textContent = formatCount(stats.alerts_routed);
        uptimeVal.textContent = formatUptime(stats.uptime_seconds);
        coreEl.textContent = stats.core_version;
        apiEl.textContent = `promenthus ${stats.api_version}`;
        healthBadge.className = "badge badge-ok";
        healthBadge.textContent = "operational";
        clear(recentBody);
        recentEmpty.hidden = page.series.length > 0;
        for (const s of page.series) {
          recentBody.append(
            h(
              "tr",
              {},
              h("td", {}, h("span", { class: "series-name" }, s.name)),
              h("td", { class: "num" }, s.value === undefined ? "—" : formatValue(s.value)),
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
