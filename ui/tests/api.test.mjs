import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const code = readFileSync(new URL("../dist/api.js", import.meta.url), "utf8");
const mod = await import("data:text/javascript;base64," + Buffer.from(code).toString("base64"));
const { api, ApiError, setToken, getToken } = mod;

// In-memory sessionStorage + controllable fetch mock (zero npm deps).
let store = new Map();
Object.defineProperty(globalThis, "sessionStorage", {
  configurable: true,
  value: {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  },
});

let calls = [];
let responder = () => ({ ok: true, status: 200, json: async () => ({ status: "ok" }) });
globalThis.fetch = async (url, init = {}) => {
  calls.push({ url, init });
  return responder(url, init);
};

test("setToken/getToken store and clear token in sessionStorage", () => {
  store.clear();
  setToken("tok-123");
  assert.equal(getToken(), "tok-123");
  setToken("");
  assert.equal(getToken(), "");
});

test("X-Promenthus-Token header injected when token present and omitted when absent", async () => {
  store.clear();
  calls = [];
  await api.health();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].init.headers.get("X-Promenthus-Token"), null);

  setToken("my-secret");
  await api.health();
  assert.equal(calls[1].init.headers.get("X-Promenthus-Token"), "my-secret");

  setToken("");
  await api.health();
  assert.equal(calls[2].init.headers.get("X-Promenthus-Token"), null);
});

test("ApiError thrown with server error message and status on JSON error", async () => {
  responder = () => ({ ok: false, status: 403, json: async () => ({ error: "forbidden zone" }) });
  await assert.rejects(api.query("cpu"), (err) => {
    assert.ok(err instanceof ApiError);
    assert.equal(err.name, "ApiError");
    assert.equal(err.status, 403);
    assert.equal(err.message, "forbidden zone");
    return true;
  });
});

test("ApiError fallback message when body is not JSON", async () => {
  responder = () => ({
    ok: false,
    status: 502,
    json: async () => {
      throw new Error("not json");
    },
  });
  await assert.rejects(api.stats(), (err) => {
    assert.ok(err instanceof ApiError);
    assert.equal(err.status, 502);
    assert.equal(err.message, "/api/stats returned 502");
    return true;
  });
});

test("query and suggest URLs encode series names safely", async () => {
  responder = () => ({ ok: true, status: 200, json: async () => ({ points: [] }) });
  await api.query("disk.io{name='C: D'}", 25);
  const u = new URL(calls.at(-1).url, "http://127.0.0.1");
  assert.equal(u.pathname, "/api/query");
  assert.equal(u.searchParams.get("name"), "disk.io{name='C: D'}");
  assert.equal(u.searchParams.get("limit"), "25");
  assert.ok(calls.at(-1).url.includes("encodeURIComponent") || calls.at(-1).url.includes("%7B"));

  responder = () => ({ ok: true, status: 200, json: async () => ({ series: [], total: 0 }) });
  await api.series(10, 20, "host cpu");
  const s = new URL(calls.at(-1).url, "http://127.0.0.1");
  assert.equal(s.searchParams.get("offset"), "10");
  assert.equal(s.searchParams.get("q"), "host cpu");
});

test("rule CRUD uses proper HTTP methods, encoded paths and JSON body", async () => {
  responder = () => ({ ok: true, status: 200, json: async () => ({ rule: {} }) });
  await api.updateRule("High CPU/Alert", { series: "host.cpu", op: ">", threshold: 80 });
  const put = calls.at(-1);
  assert.equal(put.init.method, "PUT");
  assert.equal(put.url, `/api/rules/${encodeURIComponent("High CPU/Alert")}`);
  assert.equal(put.init.headers.get("Content-Type"), "application/json");
  assert.equal(JSON.parse(put.init.body).threshold, 80);

  responder = () => ({ ok: true, status: 200, json: async () => ({ deleted: "High CPU/Alert" }) });
  await api.deleteRule("High CPU/Alert");
  assert.equal(calls.at(-1).init.method, "DELETE");
  assert.equal(calls.at(-1).url, `/api/rules/${encodeURIComponent("High CPU/Alert")}`);
});
