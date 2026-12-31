export type Child = Node | string | number | null | undefined | false | Child[];

type Attrs = Record<string, string | boolean | ((ev: Event) => void)>;

export function h<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  attrs: Attrs = {},
  ...children: Child[]
): HTMLElementTagNameMap[K] {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === false || value === null || value === undefined) continue;
    if (typeof value === "function") {
      el.addEventListener(key.replace(/^on/, "").toLowerCase(), value);
    } else if (value === true) {
      el.setAttribute(key, "");
    } else {
      el.setAttribute(key, value);
    }
  }
  append(el, children);
  return el;
}

export function append(el: Element, children: Child[]): void {
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    if (Array.isArray(child)) {
      append(el, child);
      continue;
    }
    el.append(child instanceof Node ? child : String(child));
  }
}

export function clear(el: Element): void {
  el.replaceChildren();
}

export function toast(message: string, kind: "success" | "error" | "info" = "info"): void {
  const container = document.getElementById("toasts");
  if (!container) return;
  const el = h("div", { class: `toast toast-${kind}`, role: "status" }, message);
  container.append(el);
  window.setTimeout(() => {
    el.classList.add("toast-out");
    window.setTimeout(() => el.remove(), 250);
  }, 3200);
}

/** Keep keyboard navigation inside the active dialog and return focus on dismissal. */
export function createOverlay(label: string) {
  const previous = document.activeElement;
  const overlay = h("div", { class: "modal-overlay", role: "dialog", "aria-modal": "true", "aria-label": label });
  const app = document.querySelector<HTMLElement>(".app")!;
  const close = () => {
    window.removeEventListener("hashchange", close);
    overlay.remove();
    app.inert = false;
    if (previous instanceof HTMLElement && previous.isConnected) previous.focus({ preventScroll: true });
  };
  overlay.onclick = e => { if (e.target === overlay) close(); };
  overlay.onkeydown = e => {
    if (e.key === "Escape") close();
    if (e.key !== "Tab") return;
    const controls = overlay.querySelectorAll<HTMLElement>("button:enabled, input:enabled, select:enabled, textarea:enabled");
    const first = controls[0], last = controls[controls.length - 1];
    if (e.target === (e.shiftKey ? first : last)) {
      e.preventDefault();
      (e.shiftKey ? last : first).focus();
    }
  };
  window.addEventListener("hashchange", close);
  app.inert = true;
  return { overlay, close };
}
