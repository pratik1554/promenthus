import { api, type SeriesInfo } from "../api.js";
import { clear, h, toast } from "../dom.js";
import { formatAge, formatCount, formatSeries, formatValue } from "../format.js";
import { icon } from "../icons.js";
import { sparkline } from "../sparkline.js";
import { openChart } from "./chart.js";
import type { View } from "./view.js";

const PAGE_SIZE = 12;
type SortKey = "name" | "value" | "ts";

export function createMetricsView(): View {
  let query = "";
  let offset = 0;
  let total = 0;
  let sortKey: SortKey = "name";
  let sortDir: 1 | -1 = 1;
  let rows: SeriesInfo[] = [];
  let loadSeq = 0;
  let searchTimer: number | null = null;

  let tbody!: HTMLTableSectionElement;
  let countEl!: HTMLElement;
  let infoEl!: HTMLElement;
  let pageEl!: HTMLElement;
  let prevBtn!: HTMLButtonElement;
  let nextBtn!: HTMLButtonElement;
  let emptyEl!: HTMLElement;
  let nameInput!: HTMLInputElement;
  let valueInput!: HTMLInputElement;
  const sortHeaders: { key: SortKey; arrow: HTMLElement }[] = [];

  function sortHeader(label: string, key: SortKey, cls = ""): HTMLElement {
    const arrow = h("span", { class: "sort-arrow" }, "");
    const btn = h("button", { type: "button" }, label, arrow);
    btn.addEventListener("click", () => {
      if (sortKey === key) sortDir = sortDir === 1 ? -1 : 1;
      else {
        sortKey = key;
        sortDir = 1;
      }
      renderRows();
    });
    sortHeaders.push({ key, arrow });
    return h("th", { class: `sortable ${cls}`.trim() }, btn);
  }

  async function load(): Promise<void> {
    const seq = ++loadSeq;
    try {
      const page = await api.series(offset, PAGE_SIZE, query);
      if (seq !== loadSeq) return;
      if (page.total > 0 && offset >= page.total) {
        offset = Math.floor((page.total - 1) / PAGE_SIZE) * PAGE_SIZE;
        await load();
        return;
      }
      rows = page.series;
      total = page.total;
      renderRows();
    } catch {
      if (seq === loadSeq) countEl.textContent = "Failed to load series";
    }
  }

  async function loadSparkline(name: string, cell: HTMLElement, placeholder: HTMLElement): Promise<void> {
    try {
      const data = await api.query(name, 32);
      if (!cell.isConnected || data.points.length < 2) return;
      placeholder.replaceWith(sparkline(data.points.map((p) => p.value)));
    } catch {
      /* keep placeholder */
    }
  }

  function renderRows(): void {
    const sorted = [...rows].sort((a, b) => {
      if (sortKey === "name") return a.name.localeCompare(b.name) * sortDir;
      const av = (sortKey === "value" ? a.value : a.ts) ?? -Infinity;
      const bv = (sortKey === "value" ? b.value : b.ts) ?? -Infinity;
      return (av - bv) * sortDir;
    });
    for (const hd of sortHeaders) {
      hd.arrow.textContent = hd.key === sortKey ? (sortDir === 1 ? "▲" : "▼") : "";
    }
    const focused = document.activeElement instanceof HTMLButtonElement && tbody.contains(document.activeElement)
      ? document.activeElement.dataset.name : undefined;
    clear(tbody);
    emptyEl.hidden = sorted.length > 0;
    for (const s of sorted) {
      const placeholder = h("span", { class: "muted" }, "·");
      const trend = h("button", { class: "trend", type: "button", "data-name": s.name,
        "aria-label": "Explore " + s.name, title: "Explore " + s.name, onclick: () => openChart(s.name) }, placeholder);
      const sparkCell = h("td", {}, trend);
      tbody.append(
        h(
          "tr",
          {},
          h("td", {}, h("span", { class: "series-name" }, s.name)),
          sparkCell,
          h("td", { class: "num", title: String(s.value ?? "") }, formatSeries(s.name, s.value)),
          h("td", { class: "num muted" }, s.ts === undefined ? "—" : formatAge(s.ts)),
        ),
      );
      if (focused === s.name) trend.focus({ preventScroll: true });
      void loadSparkline(s.name, sparkCell, placeholder);
    }
    countEl.textContent = formatCount(total) + " series";
    const from = total === 0 ? 0 : offset + 1;
    const to = Math.min(offset + PAGE_SIZE, total);
    infoEl.textContent = `Showing ${from}–${to} of ${formatCount(total)}`;
    const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
    pageEl.textContent = `Page ${Math.floor(offset / PAGE_SIZE) + 1} of ${pages}`;
    prevBtn.disabled = offset <= 0;
    nextBtn.disabled = offset + PAGE_SIZE >= total;
  }

  async function onIngest(event: Event): Promise<void> {
    event.preventDefault();
    const name = nameInput.value.trim();
    const raw = valueInput.value.trim();
    const value = Number(raw);
    if (!name) {
      toast("Series name is required.", "error");
      nameInput.focus();
      return;
    }
    if (raw === "" || !Number.isFinite(value)) {
      toast("Value must be a number.", "error");
      valueInput.focus();
      return;
    }
    try {
      await api.ingest([{ name, value }]);
      toast(`Ingested ${name} = ${formatValue(value)}`, "success");
      nameInput.value = "";
      valueInput.value = "";
      await load();
    } catch (err) {
      toast(`Ingest failed: ${err instanceof Error ? err.message : String(err)}`, "error");
    }
  }

  return {
    title: "Metrics",
    subtitle: "Browse, search, and ingest time-series samples",

    mount(container) {
      const searchInput = h("input", {
        type: "search",
        placeholder: "Search series…",
        "aria-label": "Search series",
        spellcheck: "false",
      });
      searchInput.addEventListener("input", () => {
        if (searchTimer !== null) window.clearTimeout(searchTimer);
        searchTimer = window.setTimeout(() => {
          query = searchInput.value.trim();
          offset = 0;
          void load();
        }, 250);
      });
      const searchBox = h("div", { class: "search-box" }, icon("search", 15), searchInput);
      countEl = h("span", { class: "muted" }, "");

      nameInput = h("input", {
        type: "text",
        placeholder: "Series name (e.g. cpu.usage)",
        "aria-label": "Series name",
        spellcheck: "false",
      });
      valueInput = h("input", { type: "number", step: "any", placeholder: "Value", "aria-label": "Sample value" });
      const ingestForm = h(
        "form",
        { class: "form-row", onsubmit: onIngest },
        nameInput,
        valueInput,
        h("button", { class: "btn btn-primary", type: "submit" }, icon("plus", 15), "Ingest sample"),
      );

      tbody = h("tbody", {});
      emptyEl = h("div", { class: "empty", hidden: true }, icon("inbox", 22), h("span", {}, "No series match your search."));
      prevBtn = h(
        "button",
        { class: "icon-btn", type: "button", "aria-label": "Previous page" },
        icon("chevronLeft", 16),
      );
      prevBtn.addEventListener("click", () => {
        offset = Math.max(0, offset - PAGE_SIZE);
        void load();
      });
      nextBtn = h("button", { class: "icon-btn", type: "button", "aria-label": "Next page" }, icon("chevronRight", 16));
      nextBtn.addEventListener("click", () => {
        offset += PAGE_SIZE;
        void load();
      });
      infoEl = h("span", { class: "pagination-info" }, "");
      pageEl = h("span", { class: "pagination-info" }, "");

      container.append(
        h(
          "section",
          { class: "card metrics-list" },
          h("div", { class: "toolbar" }, searchBox, countEl),
          h(
            "div",
            { class: "table-wrap" },
            h(
              "table",
              {},
              h(
                "thead",
                {},
                h(
                  "tr",
                  {},
                  sortHeader("Series", "name"),
                  h("th", {}, "Trend"),
                  sortHeader("Last value", "value", "num"),
                  sortHeader("Updated", "ts", "num"),
                ),
              ),
              tbody,
            ),
          ),
          emptyEl,
          h("div", { class: "pagination" }, infoEl, h("div", { class: "pager" }, prevBtn, pageEl, nextBtn)),
        ),
        h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Ingest sample")), ingestForm),
      );
    },

    async refresh() {
      if (!tbody) return;
      await load();
    },
  };
}
