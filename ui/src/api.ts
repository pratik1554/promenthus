export interface Health {
  status: string;
  time: number;
  collector_running?: boolean;
  collector_enabled?: boolean;
  persistence_failed?: boolean;
  last_tick_age_seconds?: number | null;
}

export interface VersionInfo {
  core: string;
  api: string;
}

export interface Receiver {
  name: string;
  matchers: Record<string, string>;
  webhook?: string;
}

export interface SeriesInfo {
  name: string;
  value?: number;
  ts?: number;
}

export interface SeriesPage {
  series: SeriesInfo[];
  total: number;
  offset: number;
  limit: number;
}

export interface Point {
  value: number;
  ts: number;
  min?: number;
  max?: number;
}

export interface Stats {
  series_count: number;
  samples_ingested: number;
  counts_host_samples?: boolean;
  alerts_routed: number;
  uptime_seconds: number;
  core_version: string;
  api_version: string;
}

export interface AlertPayload {
  labels: Record<string, string>;
  annotation?: string;
}

export interface RouteResult {
  alert: AlertPayload;
  receivers: string[];
  routed: boolean;
}

export interface SampleInput {
  name: string;
  value: number;
  ts?: number;
}

export interface HostStats {
  cpu_percent: number;
  mem_total_bytes: number;
  mem_used_bytes: number;
  mem_percent: number;
  disk_read_bps: number;
  disk_write_bps: number;
  disk_read_iops: number;
  disk_write_iops: number;
  disk_total_bytes: number;
  disk_used_bytes: number;
  disk_percent: number;
  sampled_at: number;
  net_rx_bps?: number;
  net_tx_bps?: number;
  collected_at?: number;
}

export interface HostSnapshot {
  interval_seconds: number | null;
  collector_running: boolean;
  stats: HostStats | null;
  disk_path?: string;
}

export interface RuleState {
  name: string;
  series: string;
  op: string;
  threshold: number;
  for_seconds: number;
  severity: string;
  summary: string;
  runbook?: string;
  state: "ok" | "pending" | "firing";
  value: number | null;
  since: number | null;
  pending_since: number | null;
  eta_seconds?: number | null;
  silenced?: boolean;
  silenced_until?: number | null;
}

export interface RuleInput {
  name: string;
  series: string;
  op: string;
  threshold: number;
  for_seconds: number;
  severity: string;
  summary: string;
  runbook: string;
}

export interface AlertEvent {
  type: "firing" | "resolved";
  rule: string;
  series: string;
  severity: string;
  summary: string;
  runbook?: string;
  value: number | null;
  threshold: number;
  op: string;
  ts: number;
  receivers: string[];
  silenced?: boolean;
}

export interface Delivery {
  ts: number;
  rule: string;
  url: string;
  status: number | null;
  error: string | null;
}

export interface Anomaly {
  series: string;
  value: number;
  mean: number;
  stddev: number;
  zscore: number;
}

export interface ActiveAlerts {
  rules: RuleState[];
  events: AlertEvent[];
  deliveries: Delivery[];
  anomalies: Anomaly[];
  silences: { rule: string; until: number }[];
}

export interface ProcessInfo {
  name: string;
  pid: number;
  cpu_percent: number;
  mem_bytes: number;
}

export interface Suggestion {
  series: string;
  percentile: number;
  value: number;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

const TOKEN_KEY = "promenthus.token";

export function getToken(): string {
  try {
    return sessionStorage.getItem(TOKEN_KEY) ?? "";
  } catch {
    return "";
  }
}

export function setToken(token: string): void {
  try {
    if (token) sessionStorage.setItem(TOKEN_KEY, token);
    else sessionStorage.removeItem(TOKEN_KEY);
  } catch {
    /* storage unavailable */
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  const token = getToken();
  if (token) headers.set("X-Promenthus-Token", token);
  const res = await fetch(path, { ...init, headers });
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    const message =
      data !== null && typeof data === "object" && "error" in data
        ? String((data as { error: unknown }).error)
        : `${path} returned ${res.status}`;
    throw new ApiError(res.status, message);
  }
  return data as T;
}

function jsonInit(method: string, body: unknown): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

export const api = {
  health: () => request<Health>("/api/health"),
  version: () => request<VersionInfo>("/api/version"),
  stats: () => request<Stats>("/api/stats"),
  host: () => request<HostSnapshot>("/api/host"),
  activeAlerts: () => request<ActiveAlerts>("/api/alerts/active"),
  processes: (limit = 10, sort: "cpu" | "memory" = "cpu") =>
    request<{ processes: ProcessInfo[]; sort: string }>(
      `/api/processes?limit=${limit}&sort=${sort}`,
    ),
  suggest: (series: string, percentile = 95) =>
    request<Suggestion>(
      `/api/suggest?series=${encodeURIComponent(series)}&percentile=${percentile}`,
    ),
  series: (offset: number, limit: number, q = "") => {
    const params = new URLSearchParams({ offset: String(offset), limit: String(limit) });
    if (q) params.set("q", q);
    return request<SeriesPage>(`/api/series?${params.toString()}`);
  },
  query: (name: string, limit = 32) =>
    request<{ name: string; points: Point[] }>(
      `/api/query?name=${encodeURIComponent(name)}&limit=${limit}`,
    ),
  queryRange: (name: string, hours: number, maxPoints = 240) =>
    request<{ name: string; points: Point[]; source: string; count: number }>(
      `/api/query?name=${encodeURIComponent(name)}&hours=${hours}&max_points=${maxPoints}`,
    ),
  receivers: () => request<{ receivers: Receiver[] }>("/api/receivers"),
  ingest: (samples: SampleInput[]) =>
    request<{ ingested: number }>("/api/samples", jsonInit("POST", samples)),
  route: (alerts: AlertPayload[]) =>
    request<{ results: RouteResult[] }>("/api/alerts", jsonInit("POST", alerts)),
  createRule: (rule: RuleInput) => request<{ rule: RuleState }>("/api/rules", jsonInit("POST", rule)),
  updateRule: (name: string, rule: RuleInput) =>
    request<{ rule: RuleState }>(`/api/rules/${encodeURIComponent(name)}`, jsonInit("PUT", rule)),
  deleteRule: (name: string) =>
    request<{ deleted: string }>(`/api/rules/${encodeURIComponent(name)}`, { method: "DELETE" }),
  silence: (rule: string, minutes = 15) =>
    request<{ rule: string; until: number }>("/api/silences", jsonInit("POST", { rule, minutes })),
  unsilence: (rule: string) =>
    request<{ cleared: string }>(`/api/silences/${encodeURIComponent(rule)}`, { method: "DELETE" }),
  simulate: (kind: "cpu" | "io", seconds: number) =>
    request<{ started: string; seconds: number; workers?: number }>(
      "/api/simulate",
      jsonInit("POST", { kind, seconds }),
    ),
};
