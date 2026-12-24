// AI-FLOATING-001 — pure rules of the floating Trợ lý AI launcher.
// Run: node --test scripts/tests/test_ai_launcher_geometry.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const source = readFileSync(
    resolve(here, "../../custom_addons/tp_enterprise_ops/static/src/ai/ai_launcher_geometry.js"),
    "utf8"
);
const geo = await import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);

test("small pointer travel is a click, beyond the threshold is a drag", () => {
    assert.equal(geo.DRAG_THRESHOLD_PX >= 6 && geo.DRAG_THRESHOLD_PX <= 8, true);
    assert.equal(geo.exceedsDragThreshold(0, 0), false);
    assert.equal(geo.exceedsDragThreshold(3, 4), false); // 5px jitter while clicking
    assert.equal(geo.exceedsDragThreshold(5, 5), true); // ~7.07px
    assert.equal(geo.exceedsDragThreshold(-12, 0), true);
    assert.equal(geo.exceedsDragThreshold("x", undefined), false);
});

test("the icon is always clamped inside the visible viewport", () => {
    const vp = { left: 0, top: 0, width: 1440, height: 900 };
    assert.deepEqual(geo.clampPosition(-500, -500, vp, 58), { x: 8, y: 8 });
    assert.deepEqual(geo.clampPosition(5000, 5000, vp, 58), { x: 1440 - 58 - 8, y: 900 - 58 - 8 });
    assert.deepEqual(geo.clampPosition(700.4, 400.6, vp, 58), { x: 700, y: 401 });
    // visualViewport shrunk by a mobile keyboard: bottom limit follows the visible area
    const kb = { left: 0, top: 0, width: 390, height: 500 };
    assert.deepEqual(geo.clampPosition(200, 800, kb, 50), { x: 200, y: 500 - 50 - 8 });
    // garbage input falls back to the bottom-right corner, never NaN
    const bad = geo.clampPosition(NaN, "abc", vp, 58);
    assert.ok(Number.isFinite(bad.x) && Number.isFinite(bad.y));
});

test("rotation / resize re-clamps an old position", () => {
    const portrait = { left: 0, top: 0, width: 390, height: 844 };
    const landscape = { left: 0, top: 0, width: 844, height: 390 };
    const p = geo.clampPosition(300, 700, portrait, 50);
    const q = geo.clampPosition(p.x, p.y, landscape, 50);
    assert.ok(q.y <= 390 - 50 - 8 && q.x <= 844 - 50 - 8);
});

test("stored position is validated and only layout data is accepted", () => {
    assert.deepEqual(geo.parseStoredPosition(null), { docked: true, x: null, y: null });
    assert.deepEqual(geo.parseStoredPosition("{bad json"), { docked: true, x: null, y: null });
    assert.deepEqual(geo.parseStoredPosition('{"docked":true}'), { docked: true, x: null, y: null });
    assert.deepEqual(geo.parseStoredPosition('{"docked":false,"x":"NaN","y":3}'), { docked: true, x: null, y: null });
    assert.deepEqual(geo.parseStoredPosition('{"docked":false,"x":1e9,"y":3}'), { docked: true, x: null, y: null });
    assert.deepEqual(geo.parseStoredPosition('{"docked":false,"x":120.6,"y":44}'), { docked: false, x: 121, y: 44 });
    assert.deepEqual(geo.parseStoredPosition({ docked: false, x: 10, y: 20 }), { docked: false, x: 10, y: 20 });
});

test("sizes follow the desktop / mobile spec", () => {
    assert.equal(geo.fabSize(1440), 58);
    assert.equal(geo.fabSize(390), 48);
    assert.equal(geo.dockGap(1280), 24);
    assert.equal(geo.dockGap(360), 12);
    assert.equal(geo.tipSide(20, 1440), "right");
    assert.equal(geo.tipSide(1300, 1440), "left");
});
