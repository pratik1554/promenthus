const numberFmt = new Intl.NumberFormat("en-US");
const compactFmt = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
const valueFmt = new Intl.NumberFormat("en-US", { maximumFractionDigits: 3 });

export function formatCount(n: number): string {
  return n >= 10000 ? compactFmt.format(n) : numberFmt.format(n);
}

export function formatValue(v: number): string {
  return valueFmt.format(v);
}

export function formatAge(tsSeconds: number): string {
  const age = Math.max(0, Date.now() / 1000 - tsSeconds);
  if (age < 5) return "just now";
  if (age < 60) return `${Math.floor(age)}s ago`;
  if (age < 3600) return `${Math.floor(age / 60)}m ago`;
  if (age < 86400) return `${Math.floor(age / 3600)}h ago`;
  return `${Math.floor(age / 86400)}d ago`;
}

export function formatBytes(n: number): string {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = Math.max(0, n);
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(i === 0 || v >= 100 ? 0 : 1)} ${units[i]}`;
}

export function formatBps(n: number): string {
  return `${formatBytes(n)}/s`;
}

export function formatSeries(name: string, value?: number): string {
  if (value === undefined) return "—";
  if (/^host\.(cpu|mem|disk)\.usage$/.test(name)) return value.toFixed(1) + "%";
  if (/^host\.(disk\.(read|write)|net\.(rx|tx))\.bps$/.test(name)) return formatBps(value);
  if (/^host\.disk\.(read|write)\.iops$/.test(name)) return formatValue(value) + " IOPS";
  return formatValue(value);
}

export function formatEta(seconds: number): string {
  const s = Math.max(1, Math.round(seconds));
  if (s < 90) return `${s}s`;
  const m = Math.round(s / 60);
  if (m < 90) return `${m} min`;
  const h = s / 3600;
  if (h < 48) return `${h.toFixed(1)} h`;
  return `${Math.round(h / 24)} d`;
}

export function formatUptime(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ${m % 60}m`;
  const d = Math.floor(h / 24);
  return `${d}d ${h % 24}h`;
}
