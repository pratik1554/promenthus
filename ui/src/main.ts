import { ApiError, api, getToken, setToken, type ActiveAlerts, type RuleState } from "./api.js";
import { h, toast } from "./dom.js";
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
  { id: "host", label: "Host", icon: "cpu" },
  { id: "overview", label: "Overview", icon: "overview" },
  { id: "metrics", label: "Metrics", icon: "metrics" },
  { id: "alerts", label: "Alerts", icon: "alerts" },
];

let currentView: View | null = null;
let tickTimer: number | null = null;
let refreshMs = 2000;
let connected: boolean | null = null;
let notifiedFiring: Set<string> | null = null;
let ticking = false;
let authWarned = false;

function openTokenModal(): void {
  const overlay = h("div", { class: "modal-overlay", role: "dialog", "aria-modal": "true", "aria-label": "API token" });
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
  if (connected === ok) return;
  connected = ok;
  const pill = document.getElementById("conn-pill");
  if (!pill) return;
  pill.className = `pill ${ok ? "pill-ok" : "pill-err"}`;
  pill.replaceChildren(h("span", { class: "dot" }), document.createTextNode(ok ? "Live" : "Offline"));
}

function currentRoute(): string {
  const id = window.location.hash.replace(/^#\/?/, "");
  return id in routes ? id : "host";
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
      const detail = rule.value === null ? "" : ` (${formatValue(rule.value)}% ${rule.op} ${rule.threshold}%)`;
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
  const container = document.getElementById("view");
  if (!container) return;
  container.replaceChildren();
  view.mount(container);
  void tick();
}

async function tick(): Promise<void> {
  if (ticking) return;
  ticking = true;
  try {
    try {
      await api.health();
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
      await currentView?.refresh(active);
    } catch {
      /* view-level errors are handled inside each view */
    }
  } finally {
    ticking = false;
  }
}

function schedule(): void {
  if (tickTimer !== null) window.clearInterval(tickTimer);
  tickTimer = refreshMs > 0 && !document.hidden ? window.setInterval(() => void tick(), refreshMs) : null;
}

function init(): void {
  buildNav();

  const refreshNow = document.getElementById("refresh-now");
  if (refreshNow) {
    refreshNow.append(icon("refresh", 15));
    refreshNow.addEventListener("click", () => void tick());
  }

  const tokenBtn = document.getElementById("token-btn");
  if (tokenBtn) {
    tokenBtn.append(icon("key", 15));
    tokenBtn.addEventListener("click", () => openTokenModal());
  }

  const select = document.getElementById("refresh-interval") as HTMLSelectElement | null;
  if (select) {
    refreshMs = Number(select.value) || 2000;
    select.addEventListener("change", () => {
      refreshMs = Number(select.value);
      schedule();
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
      const footer = document.getElementById("sidebar-footer");
      if (footer) footer.textContent = `${v.core} · API v${v.api.replace(/^promenthus\s*/, "")}`;
    })
    .catch(() => {});
}

init();
