// The arch geometry editor on the device page: which part of the canvas
// each LED region shows (header, left and right leg) and where that part
// goes in the video output the LED controller takes. Saved as the device
// settings display.arch_header, arch_left and arch_right, each
// [x, y, w, h, out_x, out_y]; the player reads them through
// player/layouts.mjs resolveLayout, and the same checks run here
// (checkGeometry), on the dashboard (validate.py) and on the device
// (signage-config).

import { LAYOUTS, checkGeometry, regionKey, regionValue, resolveLayout } from "./player/layouts.mjs";

let h;
export function initArch(deps) { ({ h } = deps); }

const NS = "http://www.w3.org/2000/svg";
function svg(tag, attrs = {}, ...kids) {
  const el = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) if (kid !== null && kid !== undefined && kid !== false) el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  return el;
}

const NAMES = Object.keys(LAYOUTS.arch.regions);
const LABELS = { header: "Header", left: "Left leg", right: "Right leg" };
const COLORS = { header: "#4c8dff", left: "#2fb37a", right: "#e0962a" };
const BUILT_IN = Object.fromEntries(NAMES.map((k) => [k, regionValue(LAYOUTS.arch.regions[k])]));
// Drag steps: a pixel, a few LED modules, or a whole cabinet (240 x 135).
const SNAPS = { 1: [1, 1], 15: [15, 15], cabinet: [240, 135] };
const FIELDS = [["x", "Canvas x"], ["y", "Canvas y"], ["w", "Width"], ["h", "Height"], ["ox", "Output x"], ["oy", "Output y"]];

const same = (a, b) => NAMES.every((k) => String(a[k]) === String(b[k]));
const clone = (g) => Object.fromEntries(NAMES.map((k) => [k, [...g[k]]]));
const inter = (a, b) => {
  const x = Math.max(a[0], b[0]), y = Math.max(a[1], b[1]);
  const w = Math.min(a[0] + a[2], b[0] + b[2]) - x, hh = Math.min(a[1] + a[3], b[1] + b[3]) - y;
  return w > 0 && hh > 0 ? [x, y, w, hh] : null;
};

/**
 * base: the stick's [display] table; current: the device's display
 * overrides; display(): the {mode, rotation, scale} the form would save
 * now (the output size depends on them). Returns {el, value(), refresh()}:
 * value() is the display.arch_* keys to save ({} when the geometry is the
 * stick's).
 */
export function archEditor({ base, current, display }) {
  const stick = Object.fromEntries(NAMES.map((k) => [k, base[regionKey("arch", k)] || BUILT_IN[k]]));
  const stickCustom = !same(stick, BUILT_IN);
  let geom = clone(Object.fromEntries(NAMES.map((k) => [k, current[regionKey("arch", k)] || stick[k]])));
  let drag = null;

  const snapSel = h("select", { "aria-label": "Drag step" },
    h("option", { value: "1" }, "Drag in 1 px steps"),
    h("option", { value: "15" }, "Drag in 15 px steps"),
    h("option", { value: "cabinet" }, "Drag by whole cabinets (240×135)"));
  snapSel.value = "15";
  const inputs = {};
  const table = h("table", { class: "arch-table" },
    h("thead", {}, h("tr", {}, h("th", {}, "Region"), FIELDS.map(([, l]) => h("th", {}, l)))),
    h("tbody", {}, NAMES.map((k) => h("tr", {},
      h("td", {}, h("span", { class: "arch-swatch", style: `background:${COLORS[k]}` }), LABELS[k]),
      FIELDS.map(([f, l], i) => {
        const inp = h("input", { type: "number", step: "1", "aria-label": `${LABELS[k]} ${l}`, value: geom[k][i],
          oninput: () => {
            const n = Number(inp.value);
            if (inp.value === "" || !Number.isInteger(n)) return;
            geom[k][i] = n;
            draw();
          } });
        (inputs[k] ||= []).push(inp);
        return h("td", {}, inp);
      })))));
  const canvasBox = h("div", { class: "arch-diagram" });
  const outputBox = h("div", { class: "arch-diagram" });
  const info = h("div", { class: "muted small" });
  const problems = h("div", { class: "small" });
  const resetBuiltIn = h("button", { type: "button", class: "small ghost", onclick: () => set(BUILT_IN) }, "Built-in arch");
  const resetStick = stickCustom ? h("button", { type: "button", class: "small ghost", onclick: () => set(stick) }, "Stick's arch") : "";

  function set(g) {
    geom = clone(g);
    for (const k of NAMES) inputs[k].forEach((inp, i) => { inp.value = geom[k][i]; });
    draw();
  }

  const layout = () => resolveLayout("arch", { ...display(), ...Object.fromEntries(NAMES.map((k) => [regionKey("arch", k), geom[k]])) });

  // Dragging: the whole region, or a corner of it on the canvas. Positions
  // snap to the step; the drag's own coordinates are fixed at its start so
  // the drawing can grow under the pointer.
  function startDrag(e, k, where, corner) {
    e.preventDefault();
    const m = e.currentTarget.ownerSVGElement.getScreenCTM().inverse();
    const at = (ev) => new DOMPoint(ev.clientX, ev.clientY).matrixTransform(m);
    drag = { k, where, corner, m, p0: at(e), g0: [...geom[k]], at };
    const move = (ev) => {
      const p = drag.at(ev);
      const [sx, sy] = SNAPS[snapSel.value] || [1, 1];
      const snap = (v, s) => Math.round(v / s) * s;
      const dx = p.x - drag.p0.x, dy = p.y - drag.p0.y;
      const g = [...drag.g0];
      if (where === "out") {
        g[4] = Math.max(0, snap(g[4] + dx, sx));
        g[5] = Math.max(0, snap(g[5] + dy, sy));
      } else if (!corner) {
        g[0] = Math.max(0, snap(g[0] + dx, sx));
        g[1] = Math.max(0, snap(g[1] + dy, sy));
      } else {
        // corner: [moves left edge, moves top edge]
        let [x0, y0, x1, y1] = [g[0], g[1], g[0] + g[2], g[1] + g[3]];
        if (corner[0]) x0 = Math.max(0, Math.min(x1 - 1, snap(x0 + dx, sx))); else x1 = Math.max(x0 + 1, snap(x1 + dx, sx));
        if (corner[1]) y0 = Math.max(0, Math.min(y1 - 1, snap(y0 + dy, sy))); else y1 = Math.max(y0 + 1, snap(y1 + dy, sy));
        [g[0], g[1], g[2], g[3]] = [x0, y0, x1 - x0, y1 - y0];
      }
      geom[k] = g;
      inputs[k].forEach((inp, i) => { inp.value = g[i]; });
      draw();
    };
    const up = () => {
      drag = null;
      removeEventListener("pointermove", move);
      removeEventListener("pointerup", up);
      draw();
    };
    addEventListener("pointermove", move);
    addEventListener("pointerup", up);
  }

  function region(k, rect, where, label, scale) {
    const [x, y, w, hh] = rect;
    const g = svg("g", { class: `arch-region${drag?.k === k && drag.where === where ? " dragging" : ""}` },
      svg("rect", { x, y, width: w, height: hh, fill: COLORS[k], "fill-opacity": 0.35, stroke: COLORS[k], "stroke-width": 3 * scale,
        style: "cursor:move", onpointerdown: (e) => startDrag(e, k, where, null) }),
      svg("text", { x: x + w / 2, y: y + hh / 2, "font-size": 15 * scale, "text-anchor": "middle", "dominant-baseline": "middle", class: "arch-label" }, label));
    if (where === "rect") {
      const s = 10 * scale;
      for (const c of [[1, 1], [0, 1], [1, 0], [0, 0]]) {
        const cx = c[0] ? x : x + w, cy = c[1] ? y : y + hh;
        g.append(svg("rect", { x: cx - s / 2, y: cy - s / 2, width: s, height: s, fill: "#fff", stroke: COLORS[k], "stroke-width": 2 * scale,
          style: `cursor:${c[0] === c[1] ? "nwse" : "nesw"}-resize`, onpointerdown: (e) => startDrag(e, k, where, c) }));
      }
    }
    return g;
  }

  function diagram(box, [vw, vh], body) {
    const width = box.clientWidth || 360;
    const scale = Math.max(vw / width, vh / (width * 0.75));
    const pad = 12 * scale;
    box.replaceChildren(svg("svg", { viewBox: `${-pad} ${-pad} ${vw + 2 * pad} ${vh + 2 * pad}`, preserveAspectRatio: "xMidYMin meet" },
      svg("defs", {}, svg("pattern", { id: "arch-hatch", width: 24 * scale, height: 24 * scale, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" },
        svg("rect", { width: 12 * scale, height: 24 * scale, fill: "currentColor", "fill-opacity": 0.12 }))),
      body(scale)));
  }

  function draw() {
    const L = layout();
    const errs = checkGeometry(L);
    const [cw, ch] = L.canvas, [ow, oh] = L.output;
    const rects = NAMES.map((k) => [k, L.regions[k].rect]);
    diagram(canvasBox, [cw, ch], (s) => [
      svg("rect", { x: 0, y: 0, width: cw, height: ch, class: "arch-bg", "stroke-width": 2 * s }),
      Object.entries(L.hidden || {}).map(([n, [x, y, w, hh]]) => svg("g", {},
        svg("rect", { x, y, width: w, height: hh, fill: "url(#arch-hatch)" }),
        svg("text", { x: x + w / 2, y: y + hh / 2, "font-size": 15 * s, "text-anchor": "middle", class: "arch-label muted" }, `${n} (not shown)`))),
      rects.map(([k, r]) => region(k, r, "rect", `${LABELS[k]} ${r[2]}×${r[3]}`, s)),
      // Where regions overlap, the overlap shows on both.
      rects.flatMap(([a, ra], i) => rects.slice(i + 1).map(([b, rb]) => {
        const o = inter(ra, rb);
        return o && svg("rect", { x: o[0], y: o[1], width: o[2], height: o[3], fill: "none", stroke: "currentColor", "stroke-width": 2 * s,
          "stroke-dasharray": `${6 * s} ${4 * s}`, "pointer-events": "none" }, svg("title", {}, `${LABELS[a]} and ${LABELS[b]} overlap ${o[2]}×${o[3]}: shown on both`));
      })),
    ]);
    const outs = NAMES.map((k) => [k, [...L.regions[k].out, L.regions[k].rect[2], L.regions[k].rect[3]]]);
    const vw = Math.max(ow, ...outs.map(([, r]) => r[0] + r[2])), vh = Math.max(oh, ...outs.map(([, r]) => r[1] + r[3]));
    diagram(outputBox, [vw, vh], (s) => [
      svg("rect", { x: 0, y: 0, width: ow, height: oh, class: "arch-bg", "stroke-width": 2 * s }),
      outs.map(([k, r]) => region(k, r, "out", LABELS[k], s)),
    ]);
    const overlaps = rects.flatMap(([a, ra], i) => rects.slice(i + 1).map(([b, rb]) => (inter(ra, rb) ? `${LABELS[a]} / ${LABELS[b]}` : null))).filter(Boolean);
    info.textContent = `Canvas ${cw}×${ch} (what graphics draw on) · output ${ow}×${oh}`
      + (overlaps.length ? ` · overlapping on the canvas: ${overlaps.join(", ")}` : "")
      + (same(geom, BUILT_IN) ? " · built-in arch" : same(geom, stick) ? " · the stick's arch" : " · edited");
    problems.replaceChildren(...(errs.length ? [h("ul", { class: "errors bad" }, errs.map((x) => h("li", {}, x)))] : []));
  }

  const el = h("div", { class: "arch-editor" },
    h("p", { class: "muted small" }, "Drag a region, or its corners, on the canvas to change what it shows; regions may overlap there, and the overlap shows on both. Drag it on the output to move where the LED controller gets it. Every region has to fit inside the output, without overlapping another there."),
    h("div", { class: "arch-diagrams" },
      h("div", {}, h("div", { class: "small muted" }, "Canvas"), canvasBox),
      h("div", {}, h("div", { class: "small muted" }, "Output to the LED controller"), outputBox)),
    info,
    h("div", { class: "row arch-tools" }, snapSel, resetBuiltIn, resetStick),
    h("div", { class: "table-wrap" }, table),
    problems);
  new ResizeObserver(() => { if (!drag) draw(); }).observe(canvasBox);
  draw();

  return {
    el,
    refresh: draw,
    value: () => (same(geom, stick) ? {} : Object.fromEntries(NAMES.map((k) => [regionKey("arch", k), [...geom[k]]]))),
  };
}
