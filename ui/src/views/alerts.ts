import {
  api,
  type ActiveAlerts,
  type AlertEvent,
  type AlertPayload,
  type Delivery,
  type Receiver,
  type RouteResult,
  type RuleInput,
  type RuleState,
} from "../api.js";
import { clear, h, toast } from "../dom.js";
import { formatAge, formatValue } from "../format.js";
import { icon } from "../icons.js";
import type { View } from "./view.js";

interface HistoryEntry {
  time: number;
  labels: Record<string, string>;
  receivers: string[];
  routed: boolean;
}

function stateBadge(state: RuleState["state"]): HTMLElement {
  if (state === "firing") return h("span", { class: "badge badge-off" }, "Firing");
  if (state === "pending") return h("span", { class: "badge badge-warn" }, "Pending");
  return h("span", { class: "badge badge-ok" }, "OK");
}

export function createAlertsView(): View {
  let receiversList!: HTMLElement;
  let receiversCount!: HTMLElement;
  let labelRows!: HTMLElement;
  let annotationInput!: HTMLInputElement;
  let resultPanel!: HTMLElement;
  let historyEl!: HTMLElement;
  let limitsBody!: HTMLTableSectionElement;
  let eventsEl!: HTMLElement;
  let deliveriesEl!: HTMLElement;
  let lastRules: RuleState[] = [];
  const history: HistoryEntry[] = [];

  function labelRow(key = "", value = ""): HTMLElement {
    const keyInput = h("input", { type: "text", placeholder: "label", "aria-label": "Label name", spellcheck: "false" });
    keyInput.value = key;
    const valueInput = h("input", { type: "text", placeholder: "value", "aria-label": "Label value", spellcheck: "false" });
    valueInput.value = value;
    const row = h(
      "div",
      { class: "label-row" },
      keyInput,
      valueInput,
      h("button", { class: "icon-btn", type: "button", "aria-label": "Remove label" }, icon("x", 14)),
    );
    row.querySelector("button")?.addEventListener("click", () => row.remove());
    return row;
  }

  function labelChips(labels: Record<string, string>): HTMLElement {
    return h(
      "span",
      { class: "chips" },
      Object.entries(labels).map(([k, v]) => h("span", { class: "chip" }, h("span", { class: "chip-key" }, k), "=", v)),
    );
  }

  function receiverBadges(receivers: string[]): HTMLElement {
    if (receivers.length === 0) return h("span", { class: "badge badge-off" }, "no match");
    return h("span", { class: "chips" }, receivers.map((r) => h("span", { class: "badge badge-accent" }, r)));
  }

  function metricValue(series: string, value: number | null): string {
    if (value === null) return "—";
    return series.endsWith(".usage") ? `${formatValue(value)}%` : formatValue(value);
  }

  // ---------- rules modal ----------

  function openRuleModal(existing?: RuleState): void {
    const overlay = h("div", { class: "modal-overlay", role: "dialog", "aria-modal": "true", "aria-label": existing ? `Edit ${existing.name}` : "Add rule" });
    const close = () => {
      window.removeEventListener("keydown", onKey);
      overlay.remove();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    window.addEventListener("keydown", onKey);
    overlay.addEventListener("click", (e) => {
      if (e.target === overlay) close();
    });

    const nameIn = h("input", { type: "text", placeholder: "HostCpuHigh", spellcheck: "false" });
    if (existing) {
      nameIn.value = existing.name;
      nameIn.setAttribute("readonly", "");
    }
    const seriesIn = h("input", { type: "text", placeholder: "host.cpu.usage", spellcheck: "false" });
    seriesIn.value = existing?.series ?? "host.cpu.usage";
    const opSel = h("select", {});
    for (const op of [">=", ">", "<=", "<", "=="]) opSel.append(h("option", { value: op }, op));
    opSel.value = existing?.op ?? ">=";
    const thresholdIn = h("input", { type: "number", step: "any", placeholder: "85" });
    thresholdIn.value = existing ? String(existing.threshold) : "";
    const forIn = h("input", { type: "number", step: "any", placeholder: "5" });
    forIn.value = existing ? String(existing.for_seconds) : "5";
    const sevSel = h("select", {});
    for (const sev of ["warning", "critical", "info"]) sevSel.append(h("option", { value: sev }, sev));
    sevSel.value = existing?.severity ?? "warning";
    const summaryIn = h("input", { type: "text", placeholder: "CPU utilization is high" });
    summaryIn.value = existing?.summary ?? "";
    const runbookIn = h("textarea", { rows: "3", placeholder: "What to do when this fires…" });
    runbookIn.value = existing?.runbook ?? "";

    const suggestBtn = h("button", { class: "btn btn-ghost btn-sm", type: "button" }, "Suggest p95");
    suggestBtn.addEventListener("click", async () => {
      const series = seriesIn.value.trim();
      if (!series) {
        toast("Enter a series name first.", "error");
        return;
      }
      try {
        const res = await api.suggest(series, 95);
        thresholdIn.value = String(Math.round(res.value * 100) / 100);
        toast(`p95 of ${series} = ${formatValue(res.value)}`, "success");
      } catch (err) {
        toast(`Suggestion failed: ${err instanceof Error ? err.message : String(err)}`, "error");
      }
    });

    const saveBtn = h("button", { class: "btn btn-primary", type: "submit" }, existing ? "Save changes" : "Create rule");
    const form = h(
      "form",
      { onsubmit: onSubmit },
      h("div", { class: "field-row" },
        h("label", { class: "field-label" }, "Name", nameIn),
        h("label", { class: "field-label" }, "Series", seriesIn),
      ),
      h("div", { class: "field-row" },
        h("label", { class: "field-label" }, "Condition", opSel),
        h("label", { class: "field-label" }, "Threshold", thresholdIn),
      ),
      h("div", { class: "field-row" },
        h("label", { class: "field-label" }, "For (seconds)", forIn),
        h("label", { class: "field-label" }, "Severity", sevSel),
      ),
      h("label", { class: "field-label" }, "Summary", summaryIn),
      h("label", { class: "field-label" }, "Runbook", runbookIn),
      h("div", { class: "row-actions" }, suggestBtn, h("button", { class: "btn btn-ghost", type: "button", onclick: close }, "Cancel"), saveBtn),
    );

    async function onSubmit(e: Event): Promise<void> {
      e.preventDefault();
      const payload: RuleInput = {
        name: nameIn.value.trim(),
        series: seriesIn.value.trim(),
        op: opSel.value,
        threshold: Number(thresholdIn.value),
        for_seconds: Number(forIn.value || "0"),
        severity: sevSel.value,
        summary: summaryIn.value.trim(),
        runbook: runbookIn.value.trim(),
      };
      if (thresholdIn.value.trim() === "" || !Number.isFinite(payload.threshold)) {
        toast("Threshold must be a number.", "error");
        thresholdIn.focus();
        return;
      }
      if (!Number.isFinite(payload.for_seconds) || payload.for_seconds < 0) {
        toast("For (seconds) must be a non-negative number.", "error");
        forIn.focus();
        return;
      }
      try {
        if (existing) await api.updateRule(existing.name, payload);
        else await api.createRule(payload);
        toast(existing ? `Rule ${payload.name} saved` : `Rule ${payload.name} created`, "success");
        close();
        void refresh();
      } catch (err) {
        toast(`Save failed: ${err instanceof Error ? err.message : String(err)}`, "error");
      }
    }

    const modal = h(
      "div",
      { class: "modal" },
      h("div", { class: "modal-head" }, h("h3", {}, existing ? `Edit rule — ${existing.name}` : "Add alert rule"), h("button", { class: "icon-btn", type: "button", "aria-label": "Close", onclick: close }, icon("x", 14))),
      form,
    );
    overlay.append(modal);
    document.body.append(overlay);
    (existing ? summaryIn : nameIn).focus();
  }

  // ---------- renderers ----------

  function renderReceivers(list: Receiver[]): void {
    clear(receiversList);
    receiversCount.textContent = `${list.length} configured`;
    if (list.length === 0) {
      receiversList.append(h("div", { class: "empty" }, icon("inbox", 22), h("span", {}, "No receivers configured.")));
      return;
    }
    for (const r of list) {
      const matchers = Object.entries(r.matchers);
      receiversList.append(
        h(
          "div",
          { class: "receiver" },
          h("span", { class: "receiver-name" }, r.name),
          matchers.length === 0
            ? h("span", { class: "muted" }, r.webhook ? `matches all · webhook` : "matches all alerts")
            : h(
                "span",
                { class: "receiver-matchers" },
                matchers.map(([k, v]) => h("span", { class: "chip" }, h("span", { class: "chip-key" }, k), "=", v)),
              ),
        ),
      );
    }
  }

  function onMute(rule: RuleState): void {
    if (rule.silenced) {
      void api.unsilence(rule.name).then(() => {
        toast(`Unmuted ${rule.name}`, "success");
        void refresh();
      }).catch(() => toast(`Unmute failed`, "error"));
      return;
    }
    void api.silence(rule.name, 15).then(() => {
      toast(`Muted ${rule.name} for 15 minutes`, "success");
      void refresh();
    }).catch((err) => toast(`Mute failed: ${err instanceof Error ? err.message : String(err)}`, "error"));
  }

  function onDelete(rule: RuleState): void {
    void api.deleteRule(rule.name).then(() => {
      toast(`Deleted ${rule.name}`, "success");
      void refresh();
    }).catch((err) => toast(`Delete failed: ${err instanceof Error ? err.message : String(err)}`, "error"));
  }

  function renderLimits(rules: RuleState[]): void {
    lastRules = rules;
    clear(limitsBody);
    for (const rule of rules) {
      const name = rule.name;
      const editBtn = h("button", { class: "icon-btn", type: "button", title: "Edit rule", "aria-label": `Edit ${name}` }, icon("metrics", 13));
      editBtn.addEventListener("click", () => openRuleModal(rule));
      const muteBtn = h("button", { class: "btn btn-ghost btn-sm", type: "button" }, rule.silenced ? "Unmute" : "Mute");
      muteBtn.addEventListener("click", () => onMute(rule));
      const delBtn = h("button", { class: "icon-btn", type: "button", title: "Delete rule", "aria-label": `Delete ${name}` }, icon("x", 13));
      delBtn.addEventListener("click", () => onDelete(rule));

      limitsBody.append(
        h(
          "tr",
          {},
          h("td", {}, h("strong", {}, name), rule.runbook ? h("div", { class: "muted runbook-hint" }, rule.runbook.slice(0, 70) + (rule.runbook.length > 70 ? "…" : "")) : null),
          h("td", {}, h("span", { class: "chip" }, h("span", { class: "chip-key" }, rule.series), ` ${rule.op} ${rule.threshold}`)),
          h("td", { class: "num" }, metricValue(rule.series, rule.value)),
          h("td", {}, h("span", { class: `badge ${rule.severity === "critical" ? "badge-off" : "badge-warn"}` }, rule.severity)),
          h("td", {}, stateBadge(rule.state), rule.silenced ? h("span", { class: "badge badge-neutral silenced-badge" }, "muted") : null),
          h("td", {}, h("div", { class: "row-actions" }, muteBtn, editBtn, delBtn)),
        ),
      );
    }
  }

  function renderEvents(events: AlertEvent[]): void {
    clear(eventsEl);
    if (events.length === 0) {
      eventsEl.append(
        h("div", { class: "empty" }, icon("inbox", 22), h("span", {}, "No alert events yet — thresholds are evaluated on every collector tick.")),
      );
      return;
    }
    for (const ev of events) {
      eventsEl.append(
        h(
          "div",
          { class: "history-item" },
          h(
            "div",
            { class: "history-main" },
            h("span", { class: ev.type === "firing" ? "badge badge-off" : "badge badge-ok" }, ev.type === "firing" ? "FIRING" : "RESOLVED"),
            ev.silenced ? h("span", { class: "badge badge-neutral" }, "SILENCED") : null,
            h("strong", {}, ev.rule),
            h("span", { class: "muted alert-banner-value" }, `${metricValue(ev.series, ev.value)} ${ev.op} ${ev.threshold}`),
          ),
          h(
            "div",
            { class: "history-main" },
            ev.receivers.length > 0 ? receiverBadges(ev.receivers) : null,
            h("span", { class: "muted history-time" }, new Date(ev.ts * 1000).toLocaleTimeString()),
          ),
        ),
      );
    }
  }

  function renderDeliveries(deliveries: Delivery[]): void {
    clear(deliveriesEl);
    if (deliveries.length === 0) {
      deliveriesEl.append(
        h("div", { class: "empty" }, icon("inbox", 22), h("span", {}, "No webhook deliveries yet — add a \"webhook\" URL to a receiver in receivers.json.")),
      );
      return;
    }
    for (const d of deliveries) {
      let host = d.url;
      try {
        host = new URL(d.url).host;
      } catch {
        /* keep raw */
      }
      const ok = d.status !== null && d.status >= 200 && d.status < 300;
      deliveriesEl.append(
        h(
          "div",
          { class: "history-item" },
          h("div", { class: "history-main" },
            h("strong", {}, d.rule),
            h("span", { class: "chip" }, host),
          ),
          h("div", { class: "history-main" },
            h("span", { class: `badge ${ok ? "badge-ok" : "badge-off"}` }, ok ? `HTTP ${d.status}` : "failed"),
            h("span", { class: "muted history-time", title: d.error ?? "" }, formatAge(d.ts)),
          ),
        ),
      );
    }
  }

  function showResult(result: RouteResult): void {
    resultPanel.hidden = false;
    clear(resultPanel);
    resultPanel.append(
      h("div", { class: "result-title" }, "Routing result"),
      labelChips(result.alert.labels),
      h(
        "div",
        { class: "result-out" },
        h("span", { class: "muted" }, result.routed ? "Routed to" : "No receivers matched"),
        " ",
        receiverBadges(result.receivers),
      ),
    );
  }

  function renderHistory(): void {
    clear(historyEl);
    if (history.length === 0) {
      historyEl.append(
        h("div", { class: "empty" }, icon("inbox", 22), h("span", {}, "No alerts routed yet — compose a test alert.")),
      );
      return;
    }
    for (const entry of history) {
      historyEl.append(
        h(
          "div",
          { class: "history-item" },
          h(
            "div",
            { class: "history-main" },
            labelChips(entry.labels),
            h("span", { class: "muted history-time" }, new Date(entry.time * 1000).toLocaleTimeString()),
          ),
          receiverBadges(entry.receivers),
        ),
      );
    }
  }

  async function onSubmit(event: Event): Promise<void> {
    event.preventDefault();
    const labels: Record<string, string> = {};
    for (const row of Array.from(labelRows.querySelectorAll<HTMLDivElement>(".label-row"))) {
      const inputs = Array.from(row.querySelectorAll<HTMLInputElement>("input"));
      const key = inputs[0].value.trim();
      const value = inputs[1].value.trim();
      if (key) labels[key] = value;
    }
    if (Object.keys(labels).length === 0) {
      toast("Add at least one label.", "error");
      return;
    }
    const payload: AlertPayload = { labels };
    const annotation = annotationInput.value.trim();
    if (annotation) payload.annotation = annotation;
    try {
      const data = await api.route([payload]);
      const result = data.results[0];
      showResult(result);
      history.unshift({ time: Date.now() / 1000, labels, receivers: result.receivers, routed: result.routed });
      history.splice(10);
      renderHistory();
      toast(
        result.routed
          ? `Routed to ${result.receivers.length} receiver${result.receivers.length === 1 ? "" : "s"}`
          : "Alert did not match any receiver",
        result.routed ? "success" : "error",
      );
    } catch (err) {
      toast(`Routing failed: ${err instanceof Error ? err.message : String(err)}`, "error");
    }
  }

  async function refresh(preloadedAlerts?: ActiveAlerts): Promise<void> {
    if (!receiversList) return;
    try {
      const [receivers, active]: [{ receivers: Receiver[] }, ActiveAlerts] = await Promise.all([
        api.receivers(),
        preloadedAlerts ? Promise.resolve(preloadedAlerts) : api.activeAlerts(),
      ]);
      renderReceivers(receivers.receivers);
      renderLimits(active.rules);
      renderEvents(active.events);
      renderDeliveries(active.deliveries);
    } catch {
      /* connectivity handled globally */
    }
  }

  return {
    title: "Alerts",
    subtitle: "Resource thresholds, alert events, and alert routing",

    mount(container) {
      receiversList = h("div", { class: "receiver-list" });
      receiversCount = h("span", { class: "muted" }, "");
      labelRows = h("div", {}, labelRow("severity", "critical"), labelRow("service", "promenthus-demo"));
      annotationInput = h("input", { type: "text", placeholder: "Optional note", "aria-label": "Annotation" });
      resultPanel = h("div", { class: "result-panel", hidden: true });
      historyEl = h("div", {});
      limitsBody = h("tbody", {});
      eventsEl = h("div", {});
      deliveriesEl = h("div", {});

      const addLabelBtn = h("button", { class: "btn btn-ghost btn-sm", type: "button" }, icon("plus", 14), "Add label");
      addLabelBtn.addEventListener("click", () => labelRows.append(labelRow()));

      const addRuleBtn = h("button", { class: "btn btn-primary btn-sm", type: "button" }, icon("plus", 14), "Add rule");
      addRuleBtn.addEventListener("click", () => openRuleModal());

      const form = h(
        "form",
        { onsubmit: onSubmit },
        labelRows,
        addLabelBtn,
        h("label", { class: "field" }, h("span", {}, "Annotation"), annotationInput),
        h("button", { class: "btn btn-primary", type: "submit" }, icon("routed", 15), "Route alert"),
        resultPanel,
      );

      const limitsCard = h(
        "section",
        { class: "card" },
        h("div", { class: "card-head" }, h("h2", {}, "Resource limits"), h("div", { class: "row-actions" }, h("span", { class: "muted" }, "evaluated every tick"), addRuleBtn)),
        h(
          "div",
          { class: "table-wrap" },
          h(
            "table",
            {},
            h(
              "thead",
              {},
              h("tr", {}, h("th", {}, "Rule"), h("th", {}, "Condition"), h("th", { class: "num" }, "Current"), h("th", {}, "Severity"), h("th", {}, "State"), h("th", { class: "num" }, "Actions")),
            ),
            limitsBody,
          ),
        ),
      );

      const eventsCard = h(
        "section",
        { class: "card" },
        h("div", { class: "card-head" }, h("h2", {}, "Alert events"), h("span", { class: "muted" }, "latest threshold transitions")),
        eventsEl,
      );

      const deliveriesCard = h(
        "section",
        { class: "card" },
        h("div", { class: "card-head" }, h("h2", {}, "Webhook deliveries"), h("span", { class: "muted" }, "outbound notifications")),
        deliveriesEl,
      );

      const historyCard = h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Routing history")), historyEl);

      container.append(
        h(
          "div",
          { class: "grid-2" },
          h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Receivers"), receiversCount), receiversList),
          h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Compose test alert")), form),
        ),
        limitsCard,
        h("div", { class: "grid-2" }, eventsCard, historyCard),
        deliveriesCard,
      );
      renderHistory();
      void refresh();
    },

    refresh,
  };
}
