import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

// Load compiled ESM from dist via data URL (package is CJS by default; zero npm dependencies).
const code = readFileSync(new URL("../dist/format.js", import.meta.url), "utf8");
const fmt = await import("data:text/javascript;base64," + Buffer.from(code).toString("base64"));

test("formatBytes formats units and handles small/zero/negative inputs", () => {
  assert.equal(fmt.formatBytes(0), "0 B");
  assert.equal(fmt.formatBytes(512), "512 B");
  assert.equal(fmt.formatBytes(1024), "1.0 KB");
  assert.equal(fmt.formatBytes(1024 * 1024), "1.0 MB");
  assert.equal(fmt.formatBytes(10 * 1024 ** 3), "10.0 GB");
  assert.equal(fmt.formatBytes(500 * 1024 ** 3), "500 GB");
  assert.equal(fmt.formatBytes(-100), "0 B");
});

test("formatBps appends /s", () => {
  assert.equal(fmt.formatBps(2048), "2.0 KB/s");
  assert.equal(fmt.formatSeries("host.net.tx.bps", 2048), "2.0 KB/s");
  assert.equal(fmt.formatSeries("host.disk.read.iops", 45), "45 IOPS");
  assert.equal(fmt.formatSeries("host.cpu.usage", 42.347), "42.3%");
  assert.equal(fmt.formatSeries("custom.usage", 42.347), "42.347");
  assert.equal(fmt.formatSeries("host.mem.usage"), "—");
});

test("formatEta picks sensible units", () => {
  assert.equal(fmt.formatEta(5), "5s");
  assert.equal(fmt.formatEta(120), "2 min");
  assert.equal(fmt.formatEta(7200), "2.0 h");
  assert.equal(fmt.formatEta(0), "1s"); // clamped to at least 1s
});

test("formatUptime formats durations", () => {
  assert.equal(fmt.formatUptime(30), "30s");
  assert.equal(fmt.formatUptime(125), "2m 5s");
  assert.equal(fmt.formatUptime(3700), "1h 1m");
  assert.equal(fmt.formatUptime(90000), "1d 1h");
});

test("formatAge relative descriptions", () => {
  const nowSec = Date.now() / 1000;
  assert.equal(fmt.formatAge(nowSec), "just now");
  assert.equal(fmt.formatAge(nowSec - 30), "30s ago");
  assert.equal(fmt.formatAge(nowSec - 300), "5m ago");
  assert.equal(fmt.formatAge(nowSec - 7200), "2h ago");
});

test("formatCount and formatValue produce readable numbers", () => {
  assert.equal(fmt.formatCount(1234), "1,234");
  assert.equal(fmt.formatCount(1234567), "1.2M");
  assert.equal(fmt.formatValue(12.34567), "12.346");
  assert.equal(fmt.formatValue(100), "100");
});
