// Display layouts: how the player's logical canvas maps onto the video
// output. The only table of this geometry; the player (display.mjs), the
// dashboard (its arch editor and program preview) and
// scripts/ograf-preview.html all read it.
//
// A layout has
//   canvas   [w, h]           the logical surface graphics render into
//   output   [w, h]           the video mode the LED controller expects
//   regions  {name: {rect, out}}
//            rect [x, y, w, h] a visible part of the canvas
//            out  [x, y]       where that part goes on the output
//   hidden   {name: rect}     canvas areas no LED shows (for previews)
//
// "screen" (an ordinary monitor) isn't in here: the canvas is the viewport.
//
// A device can move the arch's regions: [display] arch_header, arch_left
// and arch_right, each [x, y, w, h, out_x, out_y] (resolveLayout). The
// device's signage-config and the dashboard's validate.py check them with
// the same rules (checkGeometry) and keep their own copy of the defaults.

export const LAYOUTS = {
    // The entrance arch: an 11.5 x 7 cabinet header over two legs, every
    // cabinet 240 x 135 px, so the pixel pitch is the same everywhere and
    // the legs sit directly under the header's outer ends. The controller
    // takes 3840x2160 with the header and the two leg strips side by side,
    // upright, the 360 px (left) leg first; the rest of the output is unused.
    arch: {
        canvas: [2760, 2565],
        output: [3840, 2160],
        regions: {
            header: { rect: [0, 0, 2760, 945], out: [0, 0] },
            left: { rect: [0, 945, 360, 1620], out: [2760, 0] },
            right: { rect: [2280, 945, 480, 1620], out: [3120, 0] },
        },
        hidden: { door: [360, 945, 1920, 1620] },
    },
};

export const LAYOUT_NAMES = ["screen", ...Object.keys(LAYOUTS)];

// The largest canvas coordinate a region may reach.
export const MAX_CANVAS = 8192;

/** The [display] key that overrides a region: arch_header and so on. */
export const regionKey = (layout, region) => `${layout}_${region}`;

/** A region as its [x, y, w, h, out_x, out_y] setting. */
export const regionValue = (r) => [...r.rect, ...r.out];

const MODE_RE = /^(\d+)x(\d+)/;

/**
 * The output size in CSS px for a display.json-like object ({mode,
 * rotation, scale}), or the layout's default when mode is empty.
 */
export function outputSize(layout, d = {}) {
    const m = MODE_RE.exec(String(d.mode || ""));
    let [w, h] = m ? [Number(m[1]), Number(m[2])] : LAYOUTS[layout].output;
    if (d.rotation === 90 || d.rotation === 270) [w, h] = [h, w];
    const s = Number(d.scale) || 1;
    return [Math.round(w / s), Math.round(h / s)];
}

const isGeom = (v) => Array.isArray(v) && v.length === 6 && v.every((n) => Number.isInteger(n));

/**
 * A layout with a device's overrides (display.json, or a [display]
 * table) applied, or null for "screen" and unknown names. The canvas is
 * the regions' bounding box; on the arch the door is what lies between
 * the legs under the header. Overrides that aren't six whole numbers are
 * ignored (signage-config never lets them through).
 */
export function resolveLayout(name, d = {}) {
    const base = Object.hasOwn(LAYOUTS, name) ? LAYOUTS[name] : null;
    if (!base) return null;
    d = d || {};
    const regions = {};
    let custom = false;
    for (const [k, r] of Object.entries(base.regions)) {
        const v = d[regionKey(name, k)];
        if (isGeom(v)) {
            regions[k] = { rect: v.slice(0, 4), out: v.slice(4, 6) };
            custom ||= String(v) !== String(regionValue(r));
        } else regions[k] = { rect: [...r.rect], out: [...r.out] };
    }
    const rs = Object.values(regions).map((r) => r.rect);
    const canvas = custom ? [Math.max(...rs.map((r) => r[0] + r[2])), Math.max(...rs.map((r) => r[1] + r[3]))] : [...base.canvas];
    let hidden = base.hidden;
    if (custom && name === "arch") {
        const { header: hd, left: l, right: r } = regions;
        const x = l.rect[0] + l.rect[2], y = hd.rect[1] + hd.rect[3];
        const w = r.rect[0] - x, h = Math.min(l.rect[1] + l.rect[3], r.rect[1] + r.rect[3]) - y;
        hidden = w > 0 && h > 0 ? { door: [x, y, w, h] } : {};
    }
    return { name, canvas, output: outputSize(name, d), regions, hidden: { ...hidden }, custom };
}

/** A string that changes whenever the resolved geometry does. */
export const layoutKey = (L) => (L?.regions ? JSON.stringify([L.name, L.canvas, L.output, L.regions]) : "screen");

const overlap = (a, b) => a[0] < b[0] + b[2] && b[0] < a[0] + a[2] && a[1] < b[1] + b[3] && b[1] < a[1] + a[3];

/**
 * Problems with a resolved layout, as strings (empty when it's fine):
 * every region must be on the canvas and inside the output, and no two
 * regions may land on the same output pixels. Regions may overlap on the
 * canvas: the overlap shows on both. Mirrors validate.py and signage-config.
 */
export function checkGeometry(L) {
    const errs = [];
    const [ow, oh] = L.output;
    const outs = [];
    for (const [k, r] of Object.entries(L.regions)) {
        const [x, y, w, h] = r.rect, [ox, oy] = r.out;
        if (x < 0 || y < 0 || w < 1 || h < 1 || x + w > MAX_CANVAS || y + h > MAX_CANVAS) {
            errs.push(`${k}: the canvas area must be at least 1x1, start at 0 or more and end by ${MAX_CANVAS}`);
            continue;
        }
        if (ox < 0 || oy < 0 || ox + w > ow || oy + h > oh) {
            errs.push(`${k}: on the output it covers ${ox}..${ox + w} x ${oy}..${oy + h}, outside the ${ow}x${oh} output`);
        }
        for (const [k2, o] of outs) if (overlap(o, [ox, oy, w, h])) errs.push(`${k}: overlaps ${k2} on the output`);
        outs.push([k, [ox, oy, w, h]]);
    }
    return errs;
}
