// The Photos window on the Packages page, for graphics that carry their own
// photos (such as blender-photos). Such a graphic says so in its manifest:
//   "v_signage": {"photos": {"index": "photos.json", "dir": "photos", "maxSize": 2560}}
// and reads the list {"photos": ["photos/001-name.jpg", ...]} from the index.
//
// Saving makes a new version of the package here in the browser: the same
// files with the new photos, uploaded and made active like any other package.
// So players download and cache the photos with it and keep them offline.
import { listZip, readEntry, writeZip } from "./zip.js";

let h, api, toast;
export function initPhotos(deps) { ({ h, api, toast } = deps); }

const SUFFIX = /-photos\.(\d+)$/;
const DEFAULT_MAX = 2560;

export const photoConfig = (ver) => {
  const p = ver?.manifest?.v_signage?.photos;
  return p && typeof p.index === "string" && typeof p.dir === "string" ? p : null;
};

// 1.0.0 -> 1.0.0-photos.1 -> 1.0.0-photos.2, skipping versions already there.
export function nextVersion(version, taken) {
  const base = version.replace(SUFFIX, "");
  let n = 0;
  for (const v of taken) if (v.replace(SUFFIX, "") === base) n = Math.max(n, Number(v.match(SUFFIX)?.[1] || 0));
  return `${base}-photos.${n + 1}`;
}

// The newest other version saved from the Photos window (upload times are whole
// seconds, so the number settles ties).
export function lastPhotos(versions, current) {
  const num = (v) => Number(v.version.match(SUFFIX)[1]);
  return versions.filter((v) => v.version !== current && SUFFIX.test(v.version) && photoConfig(v))
    .sort((a, b) => b.uploaded - a.uploaded || num(b) - num(a))[0] || null;
}

// A safe, numbered file name: "IMG 12 (1).HEIC" at 3 -> "003-img-12-1.jpg".
export function photoName(i, name, ext) {
  const stem = name.replace(/\.[^.]*$/, "").replace(/^\d{3}-/, "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40);
  return `${String(i).padStart(3, "0")}-${stem || "photo"}.${ext}`;
}

const isJunk = (n) => n.includes("__MACOSX/") || n.split("/").pop().startsWith("._");

/** The files for the new version: everything but the old photos, then the new ones. */
export function rebuild({ files, root, manifestFile, cfg, version, photos }) {
  const dir = `${root}${cfg.dir}/`, index = root + cfg.index, mpath = root + manifestFile, enc = new TextEncoder();
  const out = files.filter((f) => !f.name.startsWith(dir) && f.name !== index && f.name !== mpath);
  const manifest = JSON.parse(new TextDecoder().decode(files.find((f) => f.name === mpath).data));
  const names = photos.map((p, i) => `${cfg.dir}/${photoName(i + 1, p.name, p.ext)}`);
  return [{ name: mpath, data: enc.encode(JSON.stringify({ ...manifest, version }, null, 2) + "\n") }, ...out,
    { name: index, data: enc.encode(JSON.stringify({ photos: names }, null, 2) + "\n") },
    ...photos.map((p, i) => ({ name: root + names[i], data: p.data }))];
}

// Download and open one version. The preview call hands out a link to its zip.
async function openVersion(pkg, version) {
  const r = await api("POST", "/api/preview", { program: { name: "Photos", layers: [{ name: "Photos", layer: 0, items: [{ package: pkg, version }] }] } });
  const p = r.content.packages.find((x) => x.id === pkg && x.version === version);
  if (!p?.url) throw new Error(`${pkg} ${version} can't be downloaded`);
  const got = await fetch(p.url);
  if (!got.ok) throw new Error(`download failed (${got.status})`);
  const buf = await got.arrayBuffer(), files = [];
  for (const e of listZip(buf)) if (!e.name.endsWith("/") && !isJunk(e.name)) files.push({ name: e.name, data: await readEntry(buf, e) });
  return files;
}

function photosIn(files, root, cfg) {
  const f = files.find((x) => x.name === root + cfg.index);
  let names = [];
  try { names = JSON.parse(new TextDecoder().decode(f.data)).photos || []; } catch { /* no list yet */ }
  return names.map((n) => files.find((x) => x.name === root + n)).filter(Boolean)
    .map((x) => { const name = x.name.split("/").pop(); return photo(name, name.split(".").pop().toLowerCase(), x.data); });
}
const TYPES = { jpg: "image/jpeg", jpeg: "image/jpeg", png: "image/png", webp: "image/webp" };
const photo = (name, ext, data) => ({ name, ext, data, url: URL.createObjectURL(new Blob([data], { type: TYPES[ext] || "" })) });

// Turned the right way up, shrunk to fit `max` and saved as JPEG.
async function prepare(file, max) {
  let bmp;
  try { bmp = await createImageBitmap(file, { imageOrientation: "from-image" }); } catch {
    throw new Error(/\.hei[cf]$/i.test(file.name) ? "this browser can't open HEIC photos; use Safari, or save them as JPEG" : "not a photo this browser can open");
  }
  const k = Math.min(1, max / Math.max(bmp.width, bmp.height)), c = document.createElement("canvas");
  c.width = Math.max(1, Math.round(bmp.width * k)); c.height = Math.max(1, Math.round(bmp.height * k));
  const g = c.getContext("2d"); g.fillStyle = "#000"; g.fillRect(0, 0, c.width, c.height);
  g.imageSmoothingQuality = "high"; g.drawImage(bmp, 0, 0, c.width, c.height); bmp.close();
  const blob = await new Promise((r) => c.toBlob(r, "image/jpeg", 0.85));
  return photo(file.name, "jpg", new Uint8Array(await blob.arrayBuffer()));
}

/** The Photos button for a package's panel, or null if the graphic doesn't take photos. */
export function photosButton(p, onSaved) {
  const ver = p.versions.find((v) => v.version === p.active_version);
  return photoConfig(ver) ? h("button", { class: "small primary", onclick: () => openPhotos(p, ver, onSaved) }, "Photos") : null;
}

async function openPhotos(p, ver, onSaved) {
  const cfg = photoConfig(ver), max = Number(cfg.maxSize) || DEFAULT_MAX;
  let files = null, list = [], dirty = false, busy = false, dragged = null;
  const grid = h("div", { class: "photo-grid" }), msg = h("div", { class: "small muted" }, "Loading…"), extra = h("div");
  const input = h("input", { type: "file", accept: "image/*,.heic,.heif", multiple: true, onchange: () => { add([...input.files]); input.value = ""; } });
  const save = h("button", { class: "primary", disabled: true, onclick: () => store() }, "Save");
  const say = (t, bad) => { msg.className = `small ${bad ? "bad" : "muted"}`; msg.textContent = t; };
  const close = () => {
    if (busy || (dirty && !confirm("Close without saving the photos?"))) return;
    for (const x of list) URL.revokeObjectURL(x.url);
    m.remove();
  };
  const m = h("div", { class: "modal", onclick: (e) => e.target === m && close() },
    h("div", { class: "panel modal-box" },
      h("div", { class: "row spread" }, h("h2", { style: "margin:0" }, `Photos: ${p.name || p.id}`), h("button", { class: "ghost small", onclick: close }, "Close")),
      h("p", { class: "muted small" }, "Choose photos or drop them here. They show in this order: drag them, or use the arrows. Saving sends them to every sign that plays this graphic."),
      h("div", { class: "row" }, input), extra, msg, grid, h("div", { class: "row" }, save)));
  const counted = () => say(list.length ? `${list.length} photo${list.length === 1 ? "" : "s"}, ${(list.reduce((n, x) => n + x.data.length, 0) / 1e6).toFixed(1)} MB${dirty ? ", not saved yet" : ""}` : `No photos${dirty ? ", not saved yet" : " yet"}`);
  const lock = (on) => { busy = on; input.disabled = on || !files; save.disabled = on || !files || !dirty; };
  const changed = () => { dirty = true; draw(); lock(false); counted(); };
  const move = (from, to) => { if (busy || to < 0 || to >= list.length || from === to) return; list.splice(to, 0, ...list.splice(from, 1)); changed(); };
  const draw = () => grid.replaceChildren(...list.map((x, i) => h("figure", {
    draggable: "true", title: x.name,
    ondragstart: (e) => { dragged = i; e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", x.name); },
    ondragend: () => { dragged = null; },
    ondragover: (e) => { if (dragged !== null) e.preventDefault(); },
    ondrop: (e) => { if (dragged !== null) { e.preventDefault(); e.stopPropagation(); move(dragged, i); dragged = null; } },
  }, h("img", { src: x.url, alt: x.name, draggable: "false" }),
  h("figcaption", {}, h("span", {}, String(i + 1)),
    h("button", { class: "small", "aria-label": `Move photo ${i + 1} earlier`, disabled: i === 0, onclick: () => move(i, i - 1) }, "←"),
    h("button", { class: "small", "aria-label": `Move photo ${i + 1} later`, disabled: i === list.length - 1, onclick: () => move(i, i + 1) }, "→"),
    h("button", { class: "small danger", "aria-label": `Remove photo ${i + 1}`, onclick: () => { if (busy) return; URL.revokeObjectURL(x.url); list.splice(i, 1); changed(); } }, "Remove")))));
  const add = async (picked) => {
    if (!files || busy || !picked.length) return;
    lock(true);
    const bad = [];
    for (const [i, f] of picked.entries()) {
      say(`Preparing photo ${i + 1} of ${picked.length}…`);
      try { list.push(await prepare(f, max)); dirty = true; } catch (e) { bad.push(`${f.name}: ${e.message}`); }
    }
    draw(); lock(false); counted();
    extra.replaceChildren(...bad.map((t) => h("div", { class: "small bad" }, t)));
  };
  const store = async () => {
    lock(true);
    try {
      say("Saving…");
      const now = (await api("GET", "/api/packages")).packages.find((x) => x.id === p.id);
      if (!now) throw new Error("this package has been deleted");
      if (now.active_version !== ver.version) throw new Error(`the active version is now ${now.active_version}; close this window and open Photos again`);
      const version = nextVersion(ver.version, now.versions.map((v) => v.version));
      const zip = new Blob(writeZip(rebuild({ files, root: ver.root, manifestFile: ver.manifest_file, cfg, version, photos: list })), { type: "application/zip" });
      say(`Uploading ${(zip.size / 1e6).toFixed(1)} MB…`);
      const u = await api("POST", "/api/packages/upload");
      const put = await fetch(u.url, { method: "PUT", body: zip, headers: { "content-type": "application/zip" } });
      if (!put.ok) throw new Error(`upload failed (${put.status})`);
      await api("POST", "/api/packages/import", { key: u.key, version, activate: true });
      dirty = busy = false; close();
      toast(`Saved ${list.length} photo${list.length === 1 ? "" : "s"}; signs pick them up at their next check-in`);
      onSaved?.();
    } catch (e) { lock(false); say(e.message, true); }
  };
  m.addEventListener("dragover", (e) => { if (dragged === null) e.preventDefault(); });
  m.addEventListener("drop", (e) => { if (dragged === null) { e.preventDefault(); add([...e.dataTransfer.files]); } });
  document.body.append(m);
  lock(true);
  try {
    files = await openVersion(p.id, ver.version); list = photosIn(files, ver.root, cfg);
    draw(); lock(false); counted();
    // A newly uploaded version of the graphic has no photos: offer the last ones.
    const last = list.length ? null : lastPhotos(p.versions, ver.version);
    if (last) extra.replaceChildren(h("button", { class: "small", onclick: async () => {
      lock(true); say(`Loading the photos from ${last.version}…`);
      try { list.push(...photosIn(await openVersion(p.id, last.version), last.root, photoConfig(last))); extra.replaceChildren(); changed(); } catch (e) { lock(false); say(e.message, true); }
    } }, `Bring back the photos from ${last.version}`));
  } catch (e) { say(e.message, true); }
}
