// Layer transitions: how a layer goes from one graphic to the next
// (docs/player.md, "Transitions"). A layer in content.json may name a
// default `transition`, and an item its own (used when the layer moves to
// that item). One is {kind, ...}:
//   sequence   the old graphic animates out, then the new one in (default)
//   overlap    both graphics' own animations run at the same time
//   crossfade  the new graphic fades in over the old one ({duration_ms, entry})
//   package    a transition package covers the swap ({package, version,
//              url, manifest, main, data}); a spec with a package and no
//              kind is one of these
// If a package fails, the layer swaps graphics as in `sequence`.

export const KINDS = ["sequence", "overlap", "crossfade", "package"];
export const CROSSFADE_MS = 800;

/** One transition spec, normalised; null if it isn't one we know. */
export function normalize(spec) {
    if (!spec || typeof spec !== "object") return null;
    const kind = spec.kind || (spec.package ? "package" : "");
    if (!KINDS.includes(kind)) return null;
    if (kind === "package" && !spec.url) return null;
    if (kind === "crossfade") {
        const ms = Number(spec.duration_ms);
        return { ...spec, kind, duration_ms: Number.isFinite(ms) && ms >= 0 ? Math.min(ms, 10000) : CROSSFADE_MS, entry: !!spec.entry };
    }
    return { ...spec, kind };
}

/**
 * The transition for moving to `item` on a layer: the item's own, else the
 * layer's, else sequence. One that isn't usable falls through to the next.
 */
export function transitionFor(layer, item) {
    return normalize(item?.transition) || normalize(layer?.transition) || { kind: "sequence" };
}

const T_OPEN = 10000;
const FAIL_SKIP_MS = 60000;
const modules = new Map(); // module URL -> Promise<module>
const failed = new Map();  // package@version -> skip until (ms)

const warn = (...a) => console.warn("[player]", ...a);
const joinUrl = (base, rel) => new URL(rel, new URL(base.endsWith("/") ? base : base + "/", location.href)).href;

function timeout(promise, ms, what) {
    let t;
    return Promise.race([
        Promise.resolve(promise).finally(() => clearTimeout(t)),
        new Promise((_, rej) => { t = setTimeout(() => rej(new Error(`${what} timed out after ${ms / 1000} s`)), ms); }),
    ]);
}

async function load(def) {
    const manifestUrl = joinUrl(def.url, def.manifest || "");
    const r = await fetch(manifestUrl, { cache: "no-store" });
    if (!r.ok) throw new Error(`manifest ${manifestUrl}: HTTP ${r.status}`);
    const manifest = await r.json();
    const main = def.main || manifest.main;
    if (!main) throw new Error(`${manifestUrl} names no main module`);
    const moduleUrl = joinUrl(def.url, main);
    if (!modules.has(moduleUrl)) {
        const p = import(moduleUrl);
        modules.set(moduleUrl, p);
        p.catch(() => modules.delete(moduleUrl));
    }
    const mod = await modules.get(moduleUrl);
    if (typeof mod.default !== "function") throw new Error(`${moduleUrl} has no default export class`);
    const defaults = {};
    for (const [k, v] of Object.entries(manifest.schema?.properties || {})) {
        if (v && "default" in v) defaults[k] = v.default;
    }
    return { Cls: mod.default, defaults };
}

/**
 * An instance of the layer's transition, ready to cover(), or null (no
 * transition, or it failed: then it is skipped for 60 s and logged).
 * ctx: {containers, display, next, layer}.
 */
export async function openTransition(def, ctx) {
    if (!def || !def.url) return null;
    const key = `${def.package}@${def.version}`;
    if ((failed.get(key) || 0) > Date.now()) return null;
    let t = null;
    try {
        const { Cls, defaults } = await timeout(load(def), T_OPEN, "transition load");
        t = new Cls({ ...ctx, data: { ...defaults, ...(def.data || {}) }, url: def.url });
        if (t.ready) await timeout(t.ready, T_OPEN, "transition ready");
        if (typeof t.cover !== "function" || typeof t.reveal !== "function") throw new Error("no cover() or reveal()");
        t.package = def.package;
        t.version = def.version;
        return t;
    } catch (e) {
        console.error(`[player] ${ctx.layer}: transition ${key} failed, skipping it for 60 s:`, e);
        failed.set(key, Date.now() + FAIL_SKIP_MS);
        try { t?.destroy?.(); } catch (e2) { warn(e2); }
        return null;
    }
}
