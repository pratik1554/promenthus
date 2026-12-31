import { ApiError, api, getToken, setToken, type ActiveAlerts, type RuleState } from "./api.js";
import { createOverlay, h, toast } from "./dom.js";
import { formatValue } from "./format.js";
import { icon } from "./icons.js";
import { createAlertsView } from "./views/alerts.js";
import { createHostView } from "./views/host.js";
import { createMetricsView } from "./views/metrics.js";
import { createOverviewView } from "./views/overview.js";
import type { View } from "./views/view.js";

const routes: Record<string, () => View> = {
  host: createHostView,
  overview: createOverviewView,
  metrics: createMetricsView,
  alerts: createAlertsView,
};

const navItems = [
  { id: "host", label: "Host", icon: "monitor" },
  { id: "overview", label: "Overview", icon: "overview" },
  { id: "metrics", label: "Metrics", icon: "metrics" },
  { id: "alerts", label: "Alerts", icon: "alerts" },
];

let currentView: View | null = null;
let tickTimer: number | null = null;
let refreshMs = 2000;
let connected: boolean | null = null;
let degraded = false;
let notifiedFiring: Set<string> | null = null;
let ticking = false;
let requested = false;
let authWarned = false;

function openTokenModal(): void {
  const { overlay, close } = createOverlay("API token");

  const input = h("input", { type: "password", placeholder: "X-Promenthus-Token value", autocomplete: "off" });
  input.value = getToken();
  const saveBtn = h("button", { class: "btn btn-primary", type: "submit" }, "Save token");
  const clearBtn = h("button", { class: "btn btn-ghost", type: "button" }, "Clear");
  clearBtn.addEventListener("click", () => {
    setToken("");
    toast("API token cleared", "success");
    close();
    void tick();
  });
  const form = h(
    "form",
    { onsubmit: (e: Event) => {
        e.preventDefault();
        setToken(input.value.trim());
        toast(input.value.trim() ? "API token saved for this session" : "API token cleared", "success");
        close();
        void tick();
      } },
    h("label", { class: "field-label" }, "Token (stored in sessionStorage, sent as X-Promenthus-Token)", input),
    h("div", { class: "row-actions" }, clearBtn, saveBtn),
  );
  overlay.append(
    h("div", { class: "modal" }, h("div", { class: "modal-head" }, h("h3", {}, "API token"), h("button", { class: "icon-btn", type: "button", "aria-label": "Close", onclick: close }, "✕")), form),
  );
  document.body.append(overlay);
  input.focus();
}

function setConnected(ok: boolean): void {
  connected = ok;
  const pill = document.getElementById("conn-pill");
  if (!pill) return;
  const label = !ok ? "Offline" : degraded ? "Degraded" : refreshMs ? "Live" : "Paused";
  document.documentElement.classList.toggle("offline", !ok);
  if (pill.textContent === label) return;
  pill.className = "pill " + (!ok ? "pill-err" : degraded ? "pending" : refreshMs ? "pill-ok" : "");
  pill.replaceChildren(h("span", { class: "dot" }), label);
}

function currentRoute(): string {
  const id = window.location.hash.replace(/^#\/?/, "");
  return Object.prototype.hasOwnProperty.call(routes, id) ? id : "host";
}

function buildNav(): void {
  const nav = document.getElementById("nav");
  if (!nav) return;
  for (const item of navItems) {
    const link = h(
      "a",
      { class: "nav-item", href: `#/${item.id}`, "data-route": item.id },
      icon(item.icon),
      h("span", {}, item.label),
    );
    if (item.id === "alerts") link.append(h("span", { class: "nav-badge", hidden: true }, ""));
    nav.append(link);
  }
}

function syncNav(route: string): void {
  document.querySelectorAll<HTMLAnchorElement>(".nav-item").forEach((el) => {
    const active = el.dataset.route === route;
    el.classList.toggle("active", active);
    if (active) el.setAttribute("aria-current", "page");
    else el.removeAttribute("aria-current");
  });
}

function updateAlertIndicator(rules: RuleState[]): void {
  const firing = rules.filter((r) => r.state === "firing" && !r.silenced);
  const badge = document.querySelector<HTMLElement>('.nav-item[data-route="alerts"] .nav-badge');
  if (badge) {
    badge.hidden = firing.length === 0;
    badge.textContent = String(firing.length);
  }
  const names = new Set(firing.map((r) => r.name));
  if (notifiedFiring === null) {
    notifiedFiring = names;
    return;
  }
  for (const rule of firing) {
    if (!notifiedFiring.has(rule.name)) {
      const unit = /^host\.(cpu|mem|disk)\.usage$/.test(rule.series) ? "%" : "";
      const detail = rule.value === null ? "" : ` (${formatValue(rule.value)}${unit} ${rule.op} ${rule.threshold}${unit})`;
      toast(`Alert firing: ${rule.summary || rule.name}${detail}`, "error");
    }
  }
  notifiedFiring = names;
}

function renderRoute(): void {
  const route = currentRoute();
  const view = routes[route]();
  currentView = view;
  syncNav(route);
  const title = document.getElementById("page-title");
  const subtitle = document.getElementById("page-subtitle");
  if (title) title.textContent = view.title;
  if (subtitle) subtitle.textContent = view.subtitle;
  document.title = view.title + " · Promenthus";
  document.getElementById("page-actions")?.replaceChildren();
  document.getElementById("page-status")?.replaceChildren();
  const container = document.getElementById("view");
  if (!container) return;
  container.replaceChildren();
  view.mount(container);
  void tick();
}

async function tick(): Promise<void> {
  if (ticking) {
    requested = true;
    return;
  }
  ticking = true;
  try {
    let health;
    try {
      health = await api.health();
      degraded = health.status !== "ok";
      setConnected(true);
      authWarned = false;
    } catch (err) {
      setConnected(false);
      if (err instanceof ApiError && err.status === 401 && !authWarned) {
        authWarned = true;
        toast("API token required — click the key icon and enter it.", "error");
      }
      return;
    }
    let active: ActiveAlerts | undefined;
    try {
      active = await api.activeAlerts();
      updateAlertIndicator(active.rules);
    } catch {
      /* ignore */
    }
    try {
      await currentView?.refresh(active, health);
    } catch {
      /* view-level errors are handled inside each view */
    }
  } finally {
    ticking = false;
    if (requested) {
      requested = false;
      void tick();
    }
  }
}

function schedule(): void {
  if (tickTimer !== null) window.clearInterval(tickTimer);
  tickTimer = refreshMs > 0 && !document.hidden ? window.setInterval(() => { if (!ticking) void tick(); }, refreshMs) : null;
}

function init(): void {
  buildNav();
  const theme = document.getElementById("theme")!;
  const setTheme = (light: boolean) => {
    document.documentElement.dataset.theme = light ? "light" : "dark";
    theme.replaceChildren(icon(light ? "moon" : "sun"));
    theme.title = light ? "Switch to dark mode" : "Switch to light mode";
    theme.setAttribute("aria-label", theme.title);
  };
  setTheme(false);
  try { setTheme(localStorage.getItem("promenthus.theme") === "light"); } catch { /* private browsing */ }
  theme.addEventListener("click", () => {
    setTheme(document.documentElement.dataset.theme !== "light");
    try { localStorage.setItem("promenthus.theme", document.documentElement.dataset.theme!); } catch { /* optional */ }
  });

  const refreshNow = document.getElementById("refresh-now");
  if (refreshNow) {
    refreshNow.append(icon("refresh", 15));
    refreshNow.addEventListener("click", () => {
      refreshNow.querySelector("svg")?.animate([{ transform: "rotate(0)" }, { transform: "rotate(360deg)" }], 450);
      void tick();
    });
  }

  const tokenBtn = document.getElementById("token-btn");
  if (tokenBtn) {
    tokenBtn.append(icon("key", 15));
    tokenBtn.addEventListener("click", () => openTokenModal());
  }

  const select = document.getElementById("refresh-interval") as HTMLSelectElement | null;
  if (select) {
    try {
      const saved = localStorage.getItem("promenthus.interval");
      if (saved && Array.from(select.options).some(o => o.value === saved)) select.value = saved;
    } catch { /* optional */ }
    refreshMs = Number(select.value);
    select.addEventListener("change", () => {
      refreshMs = Number(select.value);
      try { localStorage.setItem("promenthus.interval", select.value); } catch { /* optional */ }
      if (connected !== null) setConnected(connected);
      schedule();
      if (refreshMs) void tick();
    });
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) schedule();
    else {
      schedule();
      void tick();
    }
  });

  window.addEventListener("hashchange", renderRoute);
  renderRoute();
  schedule();

  void api
    .version()
    .then((v) => {
      const footer = document.getElementById("version");
      if (footer) footer.textContent = `${v.core} · API v${v.api.replace(/^promenthus\s*/, "")}`;
    })
    .catch(() => {});
}

init();
