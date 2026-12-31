import type { ActiveAlerts, Health } from "../api.js";

export interface View {
  title: string;
  subtitle: string;
  mount(container: HTMLElement): void;
  refresh(preloadedAlerts?: ActiveAlerts, health?: Health): Promise<void>;
}
