// The display layout: an ordinary screen, or a logical canvas cut into
// pieces for an LED controller (layouts.mjs). See docs/player.md. A sliced
// layout here is layouts.mjs's resolveLayout(): the built-in geometry with
// the device's display.json overrides (arch_header, ...) applied.
//
// For a sliced layout the canvas (#layers) is laid out at the canvas size
// from the top-left corner of the output, so a region whose output position
// equals its canvas position (the arch header) is shown in place. Each
// other region is a "view": a div at its output position, clipped to the
// region's size, holding its own canvas-sized root shifted so the region
// lands in the view. The player runs one copy of every graphic per root,
// started together.
//
// Why copies and not -moz-element(#layers): painting the canvas into an
// image makes Firefox repaint and re-upload the whole 2760x2565 canvas on
// the main thread every frame anything moves, and takes transform and
// opacity animations off the compositor. Measured on the arch with
// magfest-logo 1.3.2: about 30 fps, 41 ms of content paint per frame. With
// copies every root animates on the compositor like an ordinary screen.
// The cost: each graphic runs once per root, and anything random in a
// graphic (positions, timings) can differ between the copies.
import { LAYOUTS, resolveLayout } from "./layouts.mjs";
import { getJson } from "./status.mjs";

const params = new URLSearchParams(location.search);
const OVERRIDE = params.get("layout");
const DEBUG = params.get("debug") === "1";
// ?view=canvas: show a sliced layout's canvas as people see it (the
// dashboard's preview) instead of the controller's output map: no copies,
// the canvas scaled to fit the window, hidden areas hatched. Graphics get
// the same signageDisplay either way.
const CANVAS_VIEW = params.get("view") === "canvas";

export const layoutName = (v) => (v && Object.hasOwn(LAYOUTS, v) ? v : "screen");

/**
 * The screens one page spans ([display] span): [{name, x, y, width, height}]
 * in CSS px, left to right, from /status/outputs.json (the kiosk writes it
 * after placing the outputs). null when the page is on one screen.
 */
export async function spanOutputs() {
    const o = await getJson("/status/outputs.json");
    return Array.isArray(o) && o.length > 1 ? o : null;
}

export const SCREEN = Object.freeze({ name: "screen" });

/**
 * The layout the device is set to, resolved: SCREEN, or a sliced layout
 * from resolveLayout() with display.json's geometry. ?layout= overrides the
 * name (display.json's geometry still applies when it names the same
 * layout, as in the dashboard's preview of a device). null when there's no
 * ?layout= and display.json can't be read right now.
 */
export async function wantedLayout() {
    const d = await getJson("/status/display.json");
    if (!OVERRIDE && !d) return null;
    const name = layoutName(OVERRIDE || d.layout);
    if (name === "screen") return SCREEN;
    return resolveLayout(name, d && layoutName(d.layout) === name ? d : {});
}

const px = (n) => `${n}px`;

function box(rect, cls) {
    const [x, y, w, h] = rect;
    const el = document.createElement("div");
    el.className = cls;
    Object.assign(el.style, { left: px(x), top: px(y), width: px(w), height: px(h) });
    return el;
}

function debugOverlay(root, d, L) {
    const ov = document.createElement("div");
    ov.id = "debug";
    const add = (name, rect, cls) => {
        const b = box(rect, cls);
        b.textContent = `${name} [${rect.join(", ")}]`;
        ov.append(b);
    };
    if (L) {
        for (const [name, r] of Object.entries(L.regions)) add(`${name} → out ${r.out.join(",")}`, r.rect, "region");
        for (const [name, rect] of Object.entries(L.hidden || {})) add(`${name} (not shown)`, rect, "region hidden");
    } else {
        add("screen", d.visible[0], "region");
    }
    root.append(ov);
}

function setCanvasVars(root, L) {
    const [cw, ch] = L.canvas;
    root.dataset.layout = L.name;
    Object.assign(root.style, { width: px(cw), height: px(ch) });
    root.style.setProperty("--canvas-w", px(cw));
    root.style.setProperty("--canvas-h", px(ch));
    for (const [k, r] of Object.entries(L.regions)) {
        root.style.setProperty(`--${k}-w`, px(r.rect[2]));
        root.style.setProperty(`--${k}-h`, px(r.rect[3]));
    }
}

// ?view=canvas: one copy of the canvas, hidden areas hatched over it, the
// status screen in the first region, everything scaled to fit the window.
function canvasView(L, layersEl, frameEl) {
    const [cw, ch] = L.canvas;
    setCanvasVars(layersEl, L);
    const stage = document.createElement("div");
    stage.id = "stage";
    Object.assign(stage.style, { position: "absolute", left: 0, top: 0, width: px(cw), height: px(ch), transformOrigin: "0 0" });
    layersEl.before(stage);
    stage.append(layersEl);
    for (const rect of Object.values(L.hidden || {})) stage.append(box(rect, "hatch"));
    const home = Object.values(L.regions)[0].rect;
    Object.assign(frameEl.style, { left: px(home[0]), top: px(home[1]), width: px(home[2]), height: px(home[3]) });
    frameEl.style.setProperty("--u", px(home[3] * 16 / 9 / 100));
    stage.append(frameEl);
    const fit = () => {
        const k = Math.min(innerWidth / cw, innerHeight / ch);
        stage.style.transform = `translate(${px((innerWidth - cw * k) / 2)}, ${px((innerHeight - ch * k) / 2)}) scale(${k})`;
    };
    fit();
    addEventListener("resize", fit);
}

/**
 * Lay out the page for `L` (wantedLayout()). layersEl is the canvas the graphics render
 * into; frameEl holds the status screen and the update bar and is put where
 * a person can see it. Returns {display, roots}: display is the description
 * graphics get as globalThis.signageDisplay, roots the canvas roots a copy
 * of every layer goes into (layersEl first; one more per view).
 */
export function setupDisplay(want, layersEl, frameEl, outputs = null) {
    const L = want?.regions ? want : null;
    const layout = L ? L.name : "screen";
    const roots = [layersEl];
    let d;
    if (!L) {
        const w = innerWidth, h = innerHeight;
        d = { layout: "screen", width: w, height: h, regions: { screen: [0, 0, w, h] }, visible: [[0, 0, w, h]] };
        if (outputs) {
            // One page across several screens: graphics still get one
            // screen-layout page, plus where each screen is, so they can
            // keep text off the bezels.
            d.outputs = outputs.map((o) => ({ name: String(o.name), rect: [o.x, o.y, o.width, o.height] }));
            document.documentElement.dataset.span = String(outputs.length);
            // The status screen and update bar go on the first screen.
            const [x, y, w1, h1] = d.outputs[0].rect;
            Object.assign(frameEl.style, { left: px(x), top: px(y), width: px(w1), height: px(h1) });
            frameEl.style.setProperty("--u", px(w1 / 100));
        }
    } else {
        const [cw, ch] = L.canvas;
        const regions = Object.fromEntries(Object.entries(L.regions).map(([k, r]) => [k, [...r.rect]]));
        d = { layout, width: cw, height: ch, regions, visible: Object.values(regions) };
        document.documentElement.dataset.layout = layout;
        if (CANVAS_VIEW) {
            canvasView(L, layersEl, frameEl);
            if (DEBUG) debugOverlay(layersEl, d, L);
            globalThis.signageDisplay = Object.freeze(d);
            return { display: d, roots };
        }

        // The output, front to back: views, then a black mask over the
        // canvas outside the regions that are shown in place.
        const out = document.createElement("div");
        out.id = "output";
        // At most one region is shown in place (the mask below is one
        // rect's complement); any other is a view, even if it could be.
        const inPlace = [];
        for (const [name, r] of Object.entries(L.regions)) {
            const [x, y, w, h] = r.rect;
            const [ox, oy] = r.out;
            if (x === ox && y === oy && !inPlace.length) { inPlace.push(r.rect); continue; }
            const view = box([ox, oy, w, h], "view");
            view.dataset.region = name;
            const root = document.createElement("div");
            root.className = "layers";
            Object.assign(root.style, { left: px(-x), top: px(-y) });
            view.append(root);
            out.append(view);
            roots.push(root);
        }
        for (const root of roots) setCanvasVars(root, L);
        // Mask: the output outside the in-place region, one strip per edge
        // of it; with no region in place, the whole output (the canvas
        // under it would show otherwise).
        const [ow, oh] = L.output;
        const masks = inPlace.length ? [] : [[0, 0, Math.max(ow, cw), Math.max(oh, ch)]];
        for (const [x, y, w, h] of inPlace) {
            const W = Math.max(ow, cw), H = Math.max(oh, ch);
            masks.push([0, 0, W, y], [0, y + h, W, H - y - h], [0, y, x, h], [x + w, y, W - x - w, h]);
        }
        for (const m of masks) if (m[2] > 0 && m[3] > 0) out.prepend(box(m, "mask"));
        document.body.append(out);

        // Status screen and update bar: in the first region (the header),
        // at its output position, so they're on the LEDs.
        const first = Object.values(L.regions)[0];
        const home = [...first.out, first.rect[2], first.rect[3]];
        Object.assign(frameEl.style, { left: px(home[0]), top: px(home[1]), width: px(home[2]), height: px(home[3]) });
        // The status screen is sized in --u (1vw on a screen): treat the
        // region like a 16:9 screen of its height.
        frameEl.style.setProperty("--u", px(home[3] * 16 / 9 / 100));
    }
    if (DEBUG && d.outputs) {
        const ov = document.createElement("div");
        ov.id = "debug";
        for (const o of d.outputs) {
            const b = box(o.rect, "region");
            b.textContent = `${o.name} [${o.rect.join(", ")}]`;
            ov.append(b);
        }
        layersEl.append(ov);
    } else if (DEBUG) for (const root of roots) debugOverlay(root, d, L);
    globalThis.signageDisplay = Object.freeze(d);
    return { display: d, roots };
}
