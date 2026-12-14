// node --test tests/player/layouts.test.mjs
// The arch's geometry with a device's overrides (resolveLayout) and the
// checks the dashboard editor shows (checkGeometry; validate.py and
// signage-config run the same rules, see dashboard/tests/test_arch_layout.py).
import test from "node:test";
import assert from "node:assert/strict";
import { LAYOUTS, checkGeometry, layoutKey, outputSize, regionValue, resolveLayout } from "../../mkosi.extra/usr/share/signage/player/layouts.mjs";

const B = LAYOUTS.arch;

test("no overrides: the built-in arch", () => {
    const L = resolveLayout("arch", {});
    assert.deepEqual(L.canvas, B.canvas);
    assert.deepEqual(L.output, B.output);
    assert.deepEqual(L.regions, B.regions);
    assert.deepEqual(L.hidden, B.hidden);
    assert.equal(L.custom, false);
    assert.deepEqual(checkGeometry(L), []);
    assert.equal(resolveLayout("screen", {}), null);
    assert.equal(resolveLayout("nope"), null);
    assert.equal(resolveLayout("arch", null).name, "arch");
});

test("the built-in values as overrides change nothing", () => {
    const d = Object.fromEntries(Object.entries(B.regions).map(([k, r]) => [`arch_${k}`, regionValue(r)]));
    assert.equal(layoutKey(resolveLayout("arch", d)), layoutKey(resolveLayout("arch", {})));
});

test("overlapping on the canvas: the door shrinks, nothing else", () => {
    const L = resolveLayout("arch", { arch_header: [0, 0, 2760, 1005, 0, 0] });
    assert.deepEqual(L.regions.header.rect, [0, 0, 2760, 1005]);
    assert.deepEqual(L.canvas, [2760, 2565]);
    assert.deepEqual(L.hidden.door, [360, 1005, 1920, 1560]);
    assert.deepEqual(checkGeometry(L), []);
    assert.notEqual(layoutKey(L), layoutKey(resolveLayout("arch")));
});

test("the canvas is the regions' bounding box", () => {
    const L = resolveLayout("arch", { arch_left: [0, 945, 360, 1700, 2760, 0], arch_right: [2300, 945, 480, 1620, 3120, 0] });
    assert.deepEqual(L.canvas, [2780, 2645]);
    assert.deepEqual(L.hidden.door, [360, 945, 1940, 1620]);
});

test("output size: mode, rotation and scale", () => {
    assert.deepEqual(outputSize("arch", {}), [3840, 2160]);
    assert.deepEqual(outputSize("arch", { mode: "1920x1080@60" }), [1920, 1080]);
    assert.deepEqual(outputSize("arch", { mode: "3840x2160", rotation: 90 }), [2160, 3840]);
    assert.deepEqual(outputSize("arch", { mode: "3840x2160", scale: 2 }), [1920, 1080]);
});

test("checks: inside the output, no overlap there, sane rects", () => {
    const errs = (d) => checkGeometry(resolveLayout("arch", d));
    assert.equal(errs({ arch_left: [0, 945, 360, 1620, 2760, 600] }).length, 1);
    assert.match(errs({ arch_left: [0, 945, 360, 1620, 2760, 600] })[0], /outside the 3840x2160 output/);
    assert.match(errs({ arch_right: [2280, 945, 480, 1620, 2800, 0] })[0], /overlaps left on the output/);
    assert.equal(errs({ mode: "1920x1080", arch_header: regionValue(B.regions.header) }).length, 3);
    assert.equal(errs({ arch_left: [0, 945, 0, 1620, 2760, 0] }).length, 1);
    assert.deepEqual(errs({ arch_left: [0, 945, 360, 1620, 3000, 300], arch_right: [2280, 945, 480, 1620, 3360, 300] }), []);
});

test("malformed overrides are ignored", () => {
    for (const v of ["0,0", [0, 0, 1, 1], [0, 0, 1.5, 1, 0, 0], null]) {
        assert.deepEqual(resolveLayout("arch", { arch_left: v }).regions.left, B.regions.left);
    }
});
