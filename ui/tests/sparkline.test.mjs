import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const code = readFileSync(new URL("../dist/sparkline.js", import.meta.url), "utf8");
const { sparkline } = await import("data:text/javascript;base64," + Buffer.from(code).toString("base64"));

class FakeSvgNode {
  constructor(tag) {
    this.tag = tag;
    this.attrs = {};
    this.children = [];
    this.classes = [];
    this.classList = {
      add: (c) => {
        if (!this.classes.includes(c)) this.classes.push(c);
      },
    };
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
  }
  appendChild(child) {
    this.children.push(child);
    return child;
  }
}

Object.defineProperty(globalThis, "document", {
  configurable: true,
  value: { createElementNS: (_ns, tag) => new FakeSvgNode(tag) },
});

test("empty series returns svg with no polyline children", () => {
  const svg = sparkline([], 100, 30);
  assert.equal(svg.tag, "svg");
  assert.equal(svg.attrs.viewBox, "0 0 100 30");
  assert.equal(svg.attrs.width, "100");
  assert.ok(svg.classes.includes("sparkline"));
  assert.equal(svg.children.length, 0);
});

test("single-point series returns empty plot without polyline", () => {
  const svg = sparkline([42], 100, 30);
  assert.equal(svg.children.length, 0);
});

test("multi-point series draws polyline and last-point circle", () => {
  const svg = sparkline([1, 5, 2, 8], 200, 50);
  assert.equal(svg.children.length, 2);
  assert.equal(svg.children[0].tag, "polyline");
  assert.equal(svg.children[1].tag, "circle");
  const coords = svg.children[0].attrs.points.split(" ").map((p) => p.split(",").map(Number));
  assert.equal(coords.length, 4);
  assert.equal(Number(svg.children[1].attrs.cx).toFixed(1), String(coords[3][0].toFixed(1)));
  assert.ok(Number(svg.children[1].attrs.cy).toFixed(1) === coords[3][1].toFixed(1));
});

test("flat line produces finite non-NaN coordinates", () => {
  const svg = sparkline([7, 7, 7, 7], 100, 30);
  const pts = svg.children[0].attrs.points;
  assert.ok(!pts.includes("NaN"));
  assert.ok(!pts.includes("Infinity"));
  const ys = pts.split(" ").map((p) => Number(p.split(",")[1]));
  assert.ok(ys.every((y) => y === ys[0]));
});

test("min value maps to bottom (larger y) and max to top (smaller y)", () => {
  const svg = sparkline([0, 10], 100, 28);
  const [first, second] = svg.children[0].attrs.points.split(" ").map((p) => p.split(",").map(Number));
  assert.equal(first[1], 25); // height 28 - pad 3
  assert.equal(second[1], 3); // pad 3
  assert.ok(first[0] < second[0]); // x increases monotonically left to right
});

test("custom small viewport keeps coordinates inside bounds", () => {
  const svg = sparkline([-5, 0, 5, 100, -20], 40, 16);
  for (const pair of svg.children[0].attrs.points.split(" ")) {
    const [x, y] = pair.split(",").map(Number);
    assert.ok(x >= 3 && x <= 37, `x ${x} within [3,37]`);
    assert.ok(y >= 3 && y <= 13, `y ${y} within [3,13]`);
  }
});
