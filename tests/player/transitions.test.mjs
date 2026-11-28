import { test } from "node:test";
import assert from "node:assert/strict";
import { normalize, transitionFor, CROSSFADE_MS } from "../../mkosi.extra/usr/share/signage/player/transitions.mjs";

const cube = { kind: "package", package: "magfest-cube-menu", version: "1.3.0", url: "/packages/magfest-cube-menu/1.3.0/" };

test("normalize: kinds, defaults and the first version's shape", () => {
    assert.equal(normalize(null), null);
    assert.equal(normalize("crossfade"), null);
    assert.equal(normalize({ kind: "wipe" }), null);
    assert.deepEqual(normalize({ kind: "overlap" }), { kind: "overlap" });
    assert.deepEqual(normalize({ kind: "crossfade" }), { kind: "crossfade", duration_ms: CROSSFADE_MS, entry: false });
    assert.deepEqual(normalize({ kind: "crossfade", duration_ms: 300, entry: 1 }), { kind: "crossfade", duration_ms: 300, entry: true });
    assert.equal(normalize({ kind: "crossfade", duration_ms: 99999 }).duration_ms, 10000);
    assert.equal(normalize({ kind: "crossfade", duration_ms: -5 }).duration_ms, CROSSFADE_MS);
    // A package with no kind (content from before kinds existed).
    const { kind, ...old } = cube;
    assert.equal(normalize(old).kind, "package");
    // A package the agent gave no URL (an older agent) isn't usable.
    assert.equal(normalize({ kind: "package", package: "x" }), null);
});

test("transitionFor: the item's, then the layer's, then sequence", () => {
    assert.deepEqual(transitionFor({}, {}), { kind: "sequence" });
    assert.equal(transitionFor({ transition: cube }, {}).kind, "package");
    assert.equal(transitionFor({ transition: cube }, { transition: { kind: "crossfade" } }).kind, "crossfade");
    // An item can ask for the plain swap on a layer with a transition.
    assert.equal(transitionFor({ transition: cube }, { transition: { kind: "sequence" } }).kind, "sequence");
    // An item's transition that isn't usable falls back to the layer's.
    assert.equal(transitionFor({ transition: { kind: "overlap" } }, { transition: { kind: "package", package: "x" } }).kind, "overlap");
});
