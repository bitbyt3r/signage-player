// The signage player. Polls /content.json, keeps one runner per program
// layer and shows the status screen when nothing is eligible to play.
// See docs/player.md for the behaviour and the content.json contract.
import { isEligible, problems } from "./eligibility.mjs";
import { esc, getJson, dashboardState, startUpdateBar } from "./status.mjs";
import { SCREEN, setupDisplay, spanOutputs, wantedLayout } from "./display.mjs";
import { layoutKey } from "./layouts.mjs";
import { startPerf, markVisible, markHidden } from "./perf.mjs";
import { openTransition, transitionFor } from "./transitions.mjs";

const params = new URLSearchParams(location.search);
const DEMO = params.get("demo") === "1";
const NO_STATUS = params.get("status") === "0";
const POLL_MS = 2000;
const TICK_MS = 1000;
const FAIL_SKIP_MS = 60000;
const T_STOP = 5000, T_DISPOSE = 3000, T_LOAD = 15000, T_PLAY = 10000;
const T_COVER = 5000; // a transition's cover, hold or reveal

const DEMO_CONTENT = {
    rev: "demo", program: { id: "demo", name: "Demo" },
    layers: [{ name: "Demo", layer: 0, items: [{
        package: "magfest-demo-lower-third", version: "baked", url: "/packages/demo-lower-third/",
        manifest: "demo-lower-third.ograf.json", main: "graphic.mjs", duration: 0, data: {},
    }] }],
};

const log = (...a) => console.log("[player]", ...a);
const warn = (...a) => console.warn("[player]", ...a);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Seconds the current item plays for. A graphic can ask for its own length
// (one pass through a list, say) with signageDuration(); that replaces a
// timed item's duration. 0 (stay until replaced) is kept as it is.
function itemDuration(cur) {
    const dur = Number(cur.item.duration) || 0;
    if (dur <= 0) return dur;
    let want = 0;
    for (const el of cur.els) {
        try {
            const s = Number(el.signageDuration?.());
            if (Number.isFinite(s) && s > want) want = s;
        } catch (e) { /* a broken hook falls back to the item's duration */ }
    }
    return want > 0 ? want : dur;
}

function withTimeout(promise, ms, what) {
    let t;
    return Promise.race([
        Promise.resolve(promise).finally(() => clearTimeout(t)),
        new Promise((_, rej) => { t = setTimeout(() => rej(new Error(`${what} timed out after ${ms / 1000} s`)), ms); }),
    ]);
}

// An OGraf action may report failure in its return value instead of throwing.
function checkResult(res, what) {
    if (res && typeof res === "object" && Number(res.statusCode) >= 300) {
        throw new Error(`${what}: ${res.statusCode} ${res.statusMessage || ""}`.trim());
    }
    return res;
}

const sameData = (a, b) => JSON.stringify(a ?? {}) === JSON.stringify(b ?? {});
const samePkg = (a, b) => a && b && a.package === b.package && a.version === b.version && a.url === b.url;
const sameItem = (a, b) => samePkg(a, b) && sameData(a.data, b.data);
const itemKey = (it) => `${it.package}@${it.version}|${JSON.stringify(it.data ?? {})}`;
const itemName = (it) => `${it.label || it.package} (${it.package} ${it.version})`;
const joinUrl = (base, rel) => new URL(rel, new URL(base.endsWith("/") ? base : base + "/", location.href)).href;

// ---------------------------------------------------------------- graphics

// One custom element name per package@version, defined once: the element
// registry can't redefine a name, and new code always comes with a new
// version (and URL).
const definedTags = new Map(); // tag -> module URL

function tagFor(item, moduleUrl) {
    const base = `ograf-${item.package}-${item.version}`.toLowerCase().replace(/[^a-z0-9-]+/g, "-");
    let tag = base, n = 1;
    while (definedTags.has(tag) && definedTags.get(tag) !== moduleUrl) tag = `${base}-${++n}`;
    return tag;
}

async function createGraphic(item) {
    const manifestUrl = joinUrl(item.url, item.manifest || "");
    const r = await fetch(manifestUrl, { cache: "no-store" });
    if (!r.ok) throw new Error(`manifest ${manifestUrl}: HTTP ${r.status}`);
    const manifest = await r.json();
    const main = item.main || manifest.main;
    if (!main) throw new Error(`${manifestUrl} names no main module`);
    const moduleUrl = joinUrl(item.url, main);
    const tag = tagFor(item, moduleUrl);
    if (!customElements.get(tag)) {
        const mod = await import(moduleUrl);
        if (typeof mod.default !== "function") throw new Error(`${moduleUrl} has no default export class`);
        customElements.define(tag, class extends mod.default {});
        definedTags.set(tag, moduleUrl);
    }
    const defaults = {};
    for (const [k, v] of Object.entries(manifest.schema?.properties || {})) {
        if (v && "default" in v) defaults[k] = v.default;
    }
    // One element per canvas root (display.mjs): one on a screen, a copy
    // per view on a sliced layout.
    return { els: ROOTS.map(() => document.createElement(tag)), manifest, defaults };
}

const FADE_FROM = 0.01;
const nextFrames = (n) => new Promise((resolve) => {
    const step = () => (--n <= 0 ? resolve() : requestAnimationFrame(step));
    requestAnimationFrame(step);
});

// Run an action on every copy of a graphic at once (called in the same
// task, so animations they start share a start time) and wait for all.
const all = (els, fn) => Promise.all(els.map((el) => fn(el)));

// ---------------------------------------------------------------- layers

class LayerRunner {
    constructor(def) {
        // One container per canvas root; the graphic's copies go in them.
        this.containers = ROOTS.map(() => {
            const c = document.createElement("div");
            c.className = "layer";
            return c;
        });
        this.current = null;   // {item, els, defaults, started}
        this.index = -1;       // position of the current item in this.items
        this.busy = false;     // a transition is running
        this.failed = new Map(); // itemKey -> skip until (ms)
        this.closed = false;
        this.apply(def);
    }

    apply(def) {
        this.def = def;
        this.name = def.name || `layer ${def.layer}`;
        this.perfKey ??= `layer:${Math.random()}`; // perf.mjs's on-screen list
        this.items = Array.isArray(def.items) ? def.items : [];
        for (const c of this.containers) {
            c.style.zIndex = String(Number(def.layer) || 0);
            c.dataset.layer = this.name;
        }
        for (const it of this.items) {
            for (const p of problems(it)) warn(`${this.name}: ${itemName(it)}: ${p}`);
        }
        if (this.current) this.adoptCurrent();
    }

    // After a content change: keep the running graphic if the new list still
    // has it (same package, version and data), or if it is the only eligible
    // item and only its data changed (then updateAction).
    adoptCurrent() {
        const cur = this.current;
        const i = this.items.findIndex((it) => sameItem(it, cur.item));
        if (i >= 0) {
            cur.item = this.items[i];
            this.index = i;
            return;
        }
        const now = new Date();
        const eligible = this.items.filter((it) => this.playable(it, now));
        if (eligible.length === 1 && samePkg(eligible[0], cur.item)) {
            const next = eligible[0];
            this.index = this.items.indexOf(next);
            const prev = cur.item;
            cur.item = next;
            if (!sameData(prev.data, next.data)) this.update(cur, next);
            return;
        }
        cur.stale = true; // tick() transitions away from it
    }

    async update(cur, item) {
        if (typeof cur.els[0].updateAction !== "function") return;
        try {
            const data = { ...cur.defaults, ...(item.data || {}) };
            const res = await withTimeout(all(cur.els, (el) => el.updateAction({ data: structuredClone(data) })), T_PLAY, "updateAction");
            for (const r of res) checkResult(r, "updateAction");
            log(`${this.name}: updated ${itemName(item)}`);
        } catch (e) {
            this.fail(item, e);
            cur.stale = true;
        }
    }

    playable(it, now) {
        const until = this.failed.get(itemKey(it));
        if (until && until > Date.now()) return false;
        return isEligible(it, now);
    }

    hasEligible(now = new Date()) {
        return this.items.some((it) => this.playable(it, now)) || !!(this.current && !this.current.stale && isEligible(this.current.item, now));
    }

    // The next eligible item after position `from`, wrapping; null if none.
    nextEligible(from, now) {
        const n = this.items.length;
        for (let k = 1; k <= n; k++) {
            const i = (from + k + n) % n;
            if (this.playable(this.items[i], now)) return i;
        }
        return -1;
    }

    tick() {
        if (this.busy || this.closed) return;
        const now = new Date();
        // Content changed while this graphic was still loading.
        if (this.current && !this.items.includes(this.current.item)) this.adoptCurrent();
        const cur = this.current;
        if (cur) {
            const gone = cur.stale || !isEligible(cur.item, now);
            const dur = itemDuration(cur);
            const expired = dur > 0 && Date.now() - cur.started >= dur * 1000;
            if (!gone && !expired) return;
            const i = this.nextEligible(this.index, now);
            if (!gone && i === this.index) {
                cur.started = Date.now(); // the only eligible item: keep it running
                return;
            }
            this.transition(i);
        } else {
            const i = this.nextEligible(this.index, now);
            if (i >= 0) this.transition(i);
        }
    }

    async transition(i) {
        this.busy = true;
        try {
            // Going from one graphic to the next uses the item's or the
            // layer's transition. The first graphic, and going to nothing,
            // always animate in or out on their own.
            const spec = this.current && i >= 0 ? transitionFor(this.def, this.items[i]) : { kind: "sequence" };
            if (spec.kind === "package") {
                const t = await openTransition(spec, {
                    containers: this.containers, display: DISPLAY, next: this.items[i], layer: this.name });
                if (t) return await this.coveredSwap(t, i);
            } else if (spec.kind === "overlap" || spec.kind === "crossfade") {
                return await this.blendSwap(spec, i);
            }
            await this.takeDown();
            if (this.closed || i < 0) return;
            const item = this.items[i];
            this.index = i;
            await this.mount(item);
        } finally {
            this.busy = false;
        }
    }

    // With a transition: cover the layer, swap graphics underneath (the old
    // one hidden and stopped, the new one loaded, out of sight), then start
    // the new graphic and reveal it in the same task, so its in-animation
    // plays as the cover leaves.
    async coveredSwap(t, i) {
        const item = this.items[i];
        const tKey = `${this.perfKey}:transition`;
        markVisible(tKey, { layer: Number(this.def.layer) || 0, layer_name: this.name,
            package: t.package, version: t.version, label: "transition" });
        const step = async (what, fn) => {
            try { await withTimeout(fn(), T_COVER, `transition ${what}`); } catch (e) { warn(`${this.name}: ${t.package}: ${e.message}`); }
        };
        let down = null, gone = false;
        const finish = () => {
            if (gone) return;
            gone = true;
            try { t.destroy?.(); } catch (e) { warn(`${this.name}: ${t.package}: destroy: ${e.message}`); }
            markHidden(tKey);
        };
        try {
            await step("cover", () => t.cover());
            const held = step("hold", () => t.hold?.());
            this.index = i;
            // The old graphic is out of sight now: hide it so its stopAction
            // and dispose can finish in the background, and the cover only
            // has to wait for the cursor tour and the new graphic's load.
            const old = this.current;
            for (const el of old?.els || []) el.style.visibility = "hidden";
            down = this.takeDown(old, { skipAnimation: true });
            const g = this.closed ? null : await this.prepare(item);
            await held;
            if (this.closed) {
                if (g) await this.dispose(g);
                return;
            }
            const played = g ? this.start(g) : null;
            await step("reveal", () => t.reveal());
            finish();
            await played;
        } finally {
            finish();
            await down;
        }
    }

    // Both graphics on screen at once: load the new one out of sight, then in
    // one task either start the old one's out-animation and the new one's
    // in-animation (overlap), or start the new one and fade it in over the
    // old one (crossfade). Opacity is animated on the graphic elements, so
    // the fade stays on the compositor.
    async blendSwap(spec, i) {
        const item = this.items[i];
        const old = this.current;
        this.index = i;
        const g = this.closed ? null : await this.prepare(item);
        if (!g || this.closed) {
            if (g) await this.dispose(g);
            await this.takeDown();
            return;
        }
        const tKey = `${this.perfKey}:transition`;
        markVisible(tKey, { layer: Number(this.def.layer) || 0, layer_name: this.name,
            package: spec.kind, version: "", label: "transition" });
        try {
            if (spec.kind === "overlap") {
                const down = this.takeDown(old);
                const played = this.start(g);
                await Promise.all([down, played]);
                return;
            }
            const ms = spec.duration_ms;
            const opts = { duration: ms, easing: "ease-in-out", fill: "forwards" };
            // Start the new graphic all but transparent (not 0, which may not
            // be painted), so its first frames, with their layout, image
            // decodes and rasterising, are done before the fade begins.
            for (const el of g.els) el.style.opacity = String(FADE_FROM);
            const played = this.start(g, spec.entry ? {} : { skipAnimation: true });
            await nextFrames(3);
            const fades = [
                ...g.els.map((el) => el.animate([{ opacity: FADE_FROM }, { opacity: 1 }], opts)),
                ...(old?.els || []).map((el) => el.animate([{ opacity: 1 }, { opacity: 0 }], opts)),
            ];
            try {
                await withTimeout(Promise.all(fades.map((a) => a.finished)), ms + 2000, "crossfade");
            } catch (e) { warn(`${this.name}: ${e.message}`); }
            // Drop the animations' fill so nothing stays promoted for opacity.
            for (const el of old?.els || []) el.style.visibility = "hidden";
            for (const el of g.els) el.style.opacity = "";
            for (const a of fades) a.cancel();
            await Promise.all([played, this.takeDown(old, { skipAnimation: true })]);
        } finally {
            markHidden(tKey);
        }
    }

    // stopAction and dispose a graphic (the current one by default). Its
    // stopAction calls are made before the first await, so a caller can
    // start other animations in the same task.
    async takeDown(cur = this.current, { skipAnimation = false } = {}) {
        if (!cur) return;
        if (this.current === cur) {
            this.current = null;
            markHidden(this.perfKey);
        }
        try {
            const res = await withTimeout(all(cur.els, (el) => el.stopAction?.(skipAnimation ? { skipAnimation: true } : {})), T_STOP, "stopAction");
            for (const r of res) checkResult(r, "stopAction");
        } catch (e) { warn(`${this.name}: ${itemName(cur.item)}: ${e.message}`); }
        await this.dispose(cur);
    }

    async dispose(cur) {
        try { await withTimeout(all(cur.els, (el) => el.dispose?.({})), T_DISPOSE, "dispose"); } catch (e) { warn(`${this.name}: ${itemName(cur.item)}: ${e.message}`); }
        for (const el of cur.els) el.remove();
    }

    async mount(item) {
        const g = await this.prepare(item);
        if (g) await this.start(g);
    }

    // Create and load the graphic (not yet playing). null if it failed.
    async prepare(item) {
        let g;
        try {
            g = await createGraphic(item);
            // Out of sight until playAction (start()).
            g.els.forEach((el, i) => { el.style.visibility = "hidden"; this.containers[i].append(el); });
            const data = { ...g.defaults, ...(item.data || {}) };
            const loaded = await withTimeout(all(g.els, (el) => el.load({
                data: structuredClone(data),
                renderType: "realtime",
                renderCharacteristics: { resolution: { width: DISPLAY.width, height: DISPLAY.height } },
            })), T_LOAD, "load");
            for (const r of loaded) checkResult(r, "load");
            return { item, els: g.els, defaults: g.defaults };
        } catch (e) {
            this.fail(item, e);
            if (g) await this.dispose({ item, els: g.els });
            return null;
        }
    }

    // playAction on a prepared graphic. Its playAction calls are made before
    // the first await, so a caller can start other animations in the same task.
    async start(g, params = {}) {
        const { item } = g;
        const cur = { item, els: g.els, defaults: g.defaults, started: Date.now() };
        this.current = cur;
        try {
            for (const el of g.els) el.style.visibility = "";
            const played = await withTimeout(all(g.els, (el) => el.playAction({ ...params })), T_PLAY, "playAction");
            for (const r of played) checkResult(r, "playAction");
            cur.started = Date.now();
            markVisible(this.perfKey, { layer: Number(this.def.layer) || 0, layer_name: this.name,
                package: item.package, version: item.version, label: item.label });
            log(`${this.name}: playing ${itemName(item)}`);
        } catch (e) {
            this.fail(item, e);
            if (this.current === cur) this.current = null;
            await this.dispose(cur);
        }
    }

    fail(item, e) {
        console.error(`[player] ${this.name}: ${itemName(item)} failed, skipping it for 60 s:`, e);
        this.failed.set(itemKey(item), Date.now() + FAIL_SKIP_MS);
    }

    async close() {
        this.closed = true;
        while (this.busy) await sleep(100);
        await this.takeDown();
        markHidden(this.perfKey);
        for (const c of this.containers) c.remove();
    }
}

// ---------------------------------------------------------------- content

const layersEl = document.getElementById("layers");
// The display layout (display.mjs): an ordinary screen, or the arch's one
// logical canvas sliced to the LED controller. Fixed for the page's life;
// a change in display.json reloads the page.
// On a sliced layout every graphic runs once per canvas root (ROOTS).
const LAYOUT = (await wantedLayout()) || SCREEN;
const LAYOUT_KEY = layoutKey(LAYOUT);
const { display: DISPLAY, roots: ROOTS } = setupDisplay(LAYOUT, layersEl, document.getElementById("frame"),
    LAYOUT === SCREEN ? await spanOutputs() : null);
log(`layout ${DISPLAY.layout}${DISPLAY.outputs ? ` across ${DISPLAY.outputs.map((o) => o.name).join(" + ")}` : ""}, canvas ${DISPLAY.width}x${DISPLAY.height}, ${ROOTS.length} cop${ROOTS.length === 1 ? "y" : "ies"}`);
const runners = new Map(); // layer key -> LayerRunner
let content = null, rev = null, contentError = "";

const layerKey = (l) => `${Number(l.layer) || 0}|${l.name || ""}`;

function reconcile(next) {
    content = next;
    const wanted = new Map((next?.layers || []).map((l) => [layerKey(l), l]));
    for (const [k, r] of runners) {
        if (!wanted.has(k)) { runners.delete(k); r.close(); log(`layer removed: ${r.name}`); }
    }
    for (const [k, l] of wanted) {
        const r = runners.get(k);
        if (r) r.apply(l);
        else {
            const nr = new LayerRunner(l);
            runners.set(k, nr);
            nr.containers.forEach((c, i) => ROOTS[i].append(c));
            log(`layer added: ${nr.name}`);
        }
    }
    tick();
}

async function poll() {
    const layout = await wantedLayout();
    if (layout && layoutKey(layout) !== LAYOUT_KEY) {
        log(`layout changed to ${layout.name}${layout.name === DISPLAY.layout ? " (geometry)" : ""}; reloading`);
        location.reload();
        return;
    }
    let next = null;
    try {
        const r = await fetch("/content.json", { cache: "no-store" });
        if (r.ok) { next = await r.json(); contentError = ""; }
        else if (r.status !== 404) contentError = `content.json: HTTP ${r.status}`;
    } catch (e) {
        contentError = `content.json: ${e.message}`;
    }
    const noProgram = !next || !next.program;
    if (noProgram && DEMO) next = DEMO_CONTENT;
    const nextRev = next ? String(next.rev ?? next.generation ?? JSON.stringify(next)) : null;
    if (nextRev !== rev) {
        rev = nextRev;
        log(`content rev ${rev ?? "(none)"}${next?.program ? `: program ${next.program.name || next.program.id}` : ""}`);
        for (const w of next?.warnings || []) warn(`content warning: ${typeof w === "string" ? w : JSON.stringify(w)}`);
        reconcile(next && next.program ? next : null);
    }
}

// ---------------------------------------------------------------- status screen

const statusEl = document.getElementById("status");
let statusShown = null, statusTimer = null;

function setStatusShown(show) {
    if (NO_STATUS) show = false;
    if (show === statusShown) return;
    statusShown = show;
    statusEl.hidden = !show;
    if (show) markVisible("status", { layer: -1, layer_name: "status", package: "status-screen" });
    else markHidden("status");
    clearInterval(statusTimer);
    if (show) { renderStatus(); statusTimer = setInterval(renderStatus, 5000); }
}

async function renderStatus() {
    const [s, a] = await Promise.all([getJson("/status/status.json"), getJson("/status/agent.json")]);
    const st = s || {};
    const d = dashboardState(a);
    const why = !content ? (contentError || "No program assigned to this player.")
        : `${esc(content.program?.name || "The program")}: nothing scheduled to show right now.`;
    statusEl.innerHTML = `<div><h1>${esc(st.hostname || "signage")}</h1><dl>
        <dt>Version</dt><dd>${esc(st.version || "?")}</dd>
        <dt>Addresses</dt><dd>${esc(st.addresses || "none")}</dd>
        <dt>Clock</dt><dd>${esc(st.clock || new Date().toLocaleString())}${st.ntp ? ` (${esc(st.ntp)})` : ""}</dd>
        <dt>Config</dt><dd><code>${esc(st.config || "?")}</code></dd>
        <dt>Display</dt><dd><code>${esc(st.display || "")}</code></dd>
        <dt>Dashboard</dt><dd class="${d.cls}">${esc(d.text)}</dd>
        </dl><div class="note">${esc(why)}</div></div>`;
}

// ---------------------------------------------------------------- main loop

function tick() {
    for (const r of runners.values()) r.tick();
    const now = new Date();
    const playing = [...runners.values()].some((r) => r.current || r.busy || r.hasEligible(now));
    setStatusShown(!content || !playing);
}

startUpdateBar(document.getElementById("update"));
startPerf();
setStatusShown(true);
await poll();
setInterval(poll, POLL_MS);
setInterval(tick, TICK_MS);
