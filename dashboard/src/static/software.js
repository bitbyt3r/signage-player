// Software players: the Devices page's Software tab, a software device's
// page, and enrolling a screen by its QR code (#/software/enroll/<code>).
// A software device is the player in any browser at /play?id=<id>
// (play.html, play.js); see webdevices.py.
import { archEditor } from "./arch.js";
import { deviceParams } from "./params.js";
import { perfPanel } from "./perf.js";

let h, api, toast, setView, every, ago, errorList;
export function initSoftware(deps) { ({ h, api, toast, setView, every, ago, errorList } = deps); }

const ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const playUrl = (id) => `${location.origin}/play?id=${encodeURIComponent(id)}`;

/** The Hardware / Software tabs at the top of the Devices pages. */
export function devicesTabs(which) {
  return h("div", { class: "tabs", role: "tablist" },
    h("a", { href: "#/devices", role: "tab", class: which === "hardware" ? "active" : "", "aria-selected": String(which === "hardware") }, "Hardware"),
    h("a", { href: "#/software", role: "tab", class: which === "software" ? "active" : "", "aria-selected": String(which === "software") }, "Software"));
}

async function copy(text, what = "Link copied") {
  try {
    await navigator.clipboard.writeText(text);
    toast(what);
  } catch {
    prompt("Copy this:", text);
  }
}

function sizeText(d) {
  const r = d.summary?.render || {};
  const s = d.summary?.screen || {};
  if (r.width) return `${r.width}×${r.height}${r.rotation ? ` ↻${r.rotation}°` : ""}`;
  if (s.width) return `${s.width}×${s.height}`;
  return "";
}

const sessionHash = (id, sid) => `#/software/${encodeURIComponent(id)}/${encodeURIComponent(sid)}`;
const sessionName = (x) => x.name || (x.named ? x.id : `${x.summary.browser || "Browser"}${x.summary.os ? ` on ${x.summary.os}` : ""} · ${x.id}`);

/** Browser, Renders at and Frame rate cells for a device or one of its sessions. */
function browserCells(x, pending) {
  return [
    h("td", {}, x.summary.browser || h("span", { class: "muted" }, "never opened"),
      x.summary.os ? h("div", { class: "muted small" }, x.summary.os) : ""),
    h("td", { class: "mono" }, sizeText(x)),
    h("td", {}, x.online ? fpsText(x.summary.fps) : h("span", { class: "muted" }, "–"),
      x.online && x.summary.visible === false ? h("div", { class: "warn small" }, "page hidden") : "",
      pending ? h("div", { class: "muted small" }, "refreshing…") : ""),
  ];
}

function fpsText(fps) {
  if (fps == null) return h("span", { class: "muted" }, "–");
  return h("span", { class: fps < 24 ? "bad" : fps < 50 ? "warn" : "" }, `${Math.round(fps)} fps`);
}

// ------------------------------------------------------------ CSV

/** Rows of cells from CSV text: quoted fields, "" escapes, CRLF; the
 * delimiter (comma, semicolon or tab) is whichever the first line has most of. */
export function parseCsv(text) {
  text = text.replace(/^﻿/, "");
  const first = text.split(/\r?\n/, 1)[0] || "";
  const delim = [",", ";", "\t"].reduce((a, b) => (first.split(b).length > first.split(a).length ? b : a), ",");
  const rows = [];
  let row = [], cell = "", q = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (q) {
      if (ch === '"' && text[i + 1] === '"') { cell += '"'; i++; }
      else if (ch === '"') q = false;
      else cell += ch;
    } else if (ch === '"' && cell === "") q = true;
    else if (ch === delim) { row.push(cell); cell = ""; }
    else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      row.push(cell); rows.push(row); row = []; cell = "";
    } else cell += ch;
  }
  if (cell !== "" || row.length) { row.push(cell); rows.push(row); }
  return rows.map((r) => r.map((c) => c.trim())).filter((r) => r.some((c) => c));
}

const COLUMNS = { id: ["id", "device id", "device_id", "deviceid"], name: ["name", "device name", "label"],
  program: ["program", "program name", "program_id", "program id"], notes: ["notes", "note", "location", "description"] };

/** CSV rows as {row, id, name, program, notes}. A header row names the
 * columns (any order); without one they are id, name, program, notes. */
export function csvDevices(rows) {
  if (!rows.length) return [];
  const head = rows[0].map((c) => c.toLowerCase());
  const col = {};
  for (const [k, names] of Object.entries(COLUMNS)) {
    const i = head.findIndex((c) => names.includes(c));
    if (i >= 0) col[k] = i;
  }
  const hasHeader = "id" in col;
  const idx = hasHeader ? col : { id: 0, name: 1, program: 2, notes: 3 };
  return rows.slice(hasHeader ? 1 : 0).map((r, n) => ({
    row: n + (hasHeader ? 2 : 1),
    ...Object.fromEntries(Object.entries(idx).map(([k, i]) => [k, r[i] ?? ""])),
  }));
}

// ------------------------------------------------------------ the Software tab

export async function viewSoftware() {
  const [d, p, pr] = await Promise.all([api("GET", "/api/webdevices"), api("GET", "/api/programs"), api("GET", "/api/webpair")]);
  const programs = Object.fromEntries(p.programs.map((x) => [x.id, x]));
  const progOptions = () => [h("option", { value: "" }, "No program"), p.programs.map((x) => h("option", { value: x.id }, x.name))];
  let devices = d.devices;
  const selected = new Set();
  const tbody = h("tbody");
  const count = h("span", { class: "muted" });
  const online = h("span", { class: "muted small" });
  const bulkProgram = h("select", {}, progOptions());
  const bulkBar = h("div", { class: "row", hidden: true }, count, bulkProgram,
    h("button", { onclick: () => bulk({ program_id: bulkProgram.value }, "Program assigned") }, "Assign program"),
    h("button", { title: "Reload the player page in each browser", onclick: () => bulk({ reload: true }, "Refresh requested") }, "Refresh pages"),
    h("button", { class: "danger", onclick: () => confirm(`Remove ${selected.size} software device(s)? Their pages show the enroll code next time they check in.`)
      && bulk({ delete: true }, "Removed", true) }, "Remove"));

  async function bulk(body, msg, clear = false) {
    try {
      await api("POST", "/api/webdevices/bulk", { ids: [...selected], ...body });
      toast(msg);
      if (clear) { selected.clear(); bulkBar.hidden = true; }
      await refresh();
    } catch (e) { toast(e.message); }
  }

  function render() {
    const screens = devices.reduce((n, x) => n + Math.max(1, x.sessions.length), 0);
    const live = devices.reduce((n, x) => n + x.online_sessions, 0);
    online.textContent = `${live} of ${screens} screens online`;
    tbody.replaceChildren(...devices.flatMap((dev) => {
      const cb = h("input", { type: "checkbox", checked: selected.has(dev.id), "aria-label": `Select ${dev.name}`, onchange: (e) => {
        e.target.checked ? selected.add(dev.id) : selected.delete(dev.id);
        bulkBar.hidden = !selected.size;
        count.textContent = `${selected.size} selected`;
      } });
      const multi = dev.sessions.length > 1;
      const pending = dev.refreshing;
      const row = h("tr", {},
        h("td", {}, cb),
        h("td", {}, h("span", { class: `dot ${dev.online ? "on" : "off"}` }), h("a", { href: `#/software/${encodeURIComponent(dev.id)}` }, dev.name),
          dev.label ? h("div", { class: "muted small mono" }, dev.id) : ""),
        h("td", {}, programs[dev.program_id]?.name || h("span", { class: "muted" }, "none")),
        ...(multi
          ? [h("td", { colspan: 3 }, h("strong", {}, `${dev.sessions.length} browsers`), h("span", { class: "muted" }, ` · ${dev.online_sessions} online`),
            pending ? h("div", { class: "muted small" }, "refreshing…") : "")]
          : browserCells(dev, pending)),
        h("td", { title: dev.last_seen ? new Date(dev.last_seen * 1000).toLocaleString() : "" }, ago(dev.last_seen)),
        h("td", {}, h("button", { class: "small ghost", title: playUrl(dev.id), onclick: () => copy(playUrl(dev.id), "Player link copied") }, "Copy link")));
      if (!multi) return [row];
      // Each browser on its own row under the device.
      return [row, ...dev.sessions.map((x) => h("tr", { class: "session-row" },
        h("td", {}),
        h("td", { colspan: 2, style: "padding-left:24px" }, h("span", { class: `dot ${x.online ? "on" : "off"}` }),
          h("a", { href: sessionHash(dev.id, x.id) }, sessionName(x)),
          h("div", { class: "muted small" }, [x.name || x.named ? x.id : "", x.ip].filter(Boolean).join(" · "))),
        ...browserCells(x, x.refreshing),
        h("td", { title: x.last_seen ? new Date(x.last_seen * 1000).toLocaleString() : "" }, ago(x.last_seen)),
        h("td", {})))];
    }));
    if (!devices.length) {
      tbody.replaceChildren(h("tr", {}, h("td", { colspan: 8, class: "empty" },
        "No software devices yet. Add IDs above, import a CSV, or open /play in a browser and scan its code.")));
    }
  }

  async function refresh() {
    const [r, w] = await Promise.all([api("GET", "/api/webdevices"), api("GET", "/api/webpair")]);
    devices = r.devices;
    render();
    drawPairs(w.pairs);
  }

  // Add one.
  const newId = h("input", { placeholder: "lobby-left", required: true, autocomplete: "off", spellcheck: "false" });
  const newName = h("input", { placeholder: "Lobby, left screen" });
  const newProg = h("select", {}, progOptions());
  const addErr = h("div", { class: "small" });
  const addForm = h("form", { onsubmit: async (e) => {
    e.preventDefault();
    addErr.replaceChildren();
    const id = newId.value.trim();
    if (!ID_RE.test(id)) return addErr.replaceChildren(h("span", { class: "bad" }, "IDs are letters, digits, dot, dash and underscore, up to 64, starting with a letter or digit."));
    try {
      await api("POST", "/api/webdevices", { id, name: newName.value.trim(), program_id: newProg.value });
      toast(`Added ${id}`);
      newId.value = ""; newName.value = "";
      await refresh();
      newId.focus();
    } catch (x) { addErr.replaceChildren(h("span", { class: "bad" }, x.message)); }
  } },
  h("div", { class: "fields" },
    h("label", { class: "field" }, h("span", {}, "Device ID (in the player's URL)"), newId),
    h("label", { class: "field" }, h("span", {}, "Name (optional)"), newName),
    h("label", { class: "field" }, h("span", {}, "Program"), newProg)),
  addErr, h("button", { class: "primary", type: "submit" }, "Add device"));

  // Import a CSV.
  const csvOut = h("div", { class: "small" });
  const csvFile = h("input", { type: "file", accept: ".csv,.tsv,.txt,text/csv", hidden: true, onchange: async () => {
    const f = csvFile.files[0];
    csvFile.value = "";
    if (!f) return;
    csvOut.replaceChildren();
    const rows = csvDevices(parseCsv(await f.text()));
    if (!rows.length) return csvOut.replaceChildren(h("span", { class: "bad" }, `${f.name} has no rows.`));
    try {
      const r = await api("POST", "/api/webdevices", { devices: rows });
      csvOut.replaceChildren(h("span", { class: "ok" }, `${f.name}: ${r.created.length} added, ${r.updated.length} updated.`));
      await refresh();
    } catch (x) { csvOut.replaceChildren(h("div", { class: "bad" }, `${f.name}: ${x.message}`), errorList(x)); }
  } });

  // Enroll a screen by its code.
  const code = h("input", { placeholder: "K7QF M2XP", autocomplete: "off", spellcheck: "false", style: "text-transform:uppercase;max-width:140px" });
  const pairsBox = h("div");
  function drawPairs(pairs) {
    pairsBox.replaceChildren(...(pairs.length ? [h("p", { class: "muted small", style: "margin:12px 0 4px" }, "Screens showing a code now:"),
      ...pairs.map((x) => h("div", { class: "row small", style: "margin:4px 0" },
        h("strong", { class: "mono" }, `${x.code.slice(0, 4)} ${x.code.slice(4)}`),
        h("span", { class: "muted" }, [x.env.browser, x.env.os, x.env.screen?.width ? `${x.env.screen.width}×${x.env.screen.height}` : "",
          x.asked_id ? `asked for ${x.asked_id}` : "", x.ip, ago(x.created)].filter(Boolean).join(" · ")),
        h("a", { class: "button small", href: `#/software/enroll/${x.code}` }, "Enroll")))] : []));
  }
  drawPairs(pr.pairs);

  render();
  setView(
    h("div", { class: "row spread" }, h("h1", {}, "Devices"), online),
    devicesTabs("software"),
    h("div", { class: "grid2" },
      h("div", { class: "panel" }, h("h2", {}, "Add a software device"),
        h("p", { class: "muted small" }, "A software device is the player in any web browser: a smart TV, a kiosk PC, a laptop on a projector. Open its link (",
          h("code", {}, `${location.origin}/play?id=…`), ") on the screen. The browser remembers the ID, so after a restart ", h("code", {}, "/play"), " alone opens it again."),
        addForm),
      h("div", { class: "panel" }, h("h2", {}, "Import or enroll"),
        h("div", { class: "row" }, h("button", { type: "button", onclick: () => csvFile.click() }, "Import CSV…"), csvFile),
        h("p", { class: "muted small" }, "Columns ", h("code", {}, "id, name, program, notes"),
          " (a header row may name them in any order; program by name or ID). IDs that already exist get the row's name, program and notes. Nothing is saved if any row has a problem."),
        csvOut,
        h("h3", {}, "Enroll a screen"),
        h("p", { class: "muted small" }, "Open ", h("code", {}, `${location.origin}/play`), " on the screen: it shows a QR code. Scan it, or type its code here."),
        h("form", { class: "row", onsubmit: (e) => {
          e.preventDefault();
          const c = code.value.toUpperCase().replace(/[^A-Z0-9]/g, "");
          if (c) location.hash = `#/software/enroll/${c}`;
        } }, code, h("button", { type: "submit" }, "Enroll")),
        pairsBox)),
    h("div", { class: "panel" }, bulkBar,
      h("div", { class: "table-wrap" }, h("table", {},
        h("thead", {}, h("tr", {}, h("th", {}, ""), h("th", {}, "Name"), h("th", {}, "Program"), h("th", {}, "Browser"),
          h("th", {}, "Renders at"), h("th", {}, "Frame rate"), h("th", {}, "Last check-in"), h("th", {}, ""))), tbody))));
  every(10000, refresh);
}

// ------------------------------------------------------------ a software device

const yes = (v) => (v == null ? "?" : v ? "yes" : "no");

function codecTable(c) {
  if (!c?.video?.length) return h("p", { class: "muted small" }, "Not reported yet.");
  const cap = (x) => {
    if (!x) return h("span", { class: "muted" }, "?");
    if (!x.supported) return h("span", { class: "muted" }, "no");
    const bits = [x.smooth ? "smooth" : "not smooth", x.power_efficient ? "efficient" : ""].filter(Boolean).join(", ");
    return h("span", { class: x.smooth ? (x.power_efficient ? "ok" : "") : "warn", title: "MediaCapabilities.decodingInfo" }, `yes, ${bits}`);
  };
  const play = (v) => h("span", { class: v === "probably" ? "ok" : v === "maybe" ? "" : "muted" }, v);
  return h("div", { class: "table-wrap" }, h("table", { class: "small" },
    h("thead", {}, h("tr", {}, h("th", {}, "Video"), h("th", { title: "HTMLMediaElement.canPlayType" }, "<video>"),
      h("th", { title: "MediaSource.isTypeSupported" }, "MSE"), h("th", {}, "1080p30"), h("th", {}, "2160p60"))),
    h("tbody", {}, c.video.map((v) => h("tr", { title: v.type }, h("td", {}, v.name), h("td", {}, play(v.play)), h("td", {}, yes(v.mse)),
      h("td", {}, cap(v.hd)), h("td", {}, cap(v.uhd))))),
    h("thead", {}, h("tr", {}, h("th", {}, "Audio"), h("th", {}, "<audio>"), h("th", {}, "MSE"), h("th", {}, ""), h("th", {}, ""))),
    h("tbody", {}, (c.audio || []).map((v) => h("tr", { title: v.type }, h("td", {}, v.name), h("td", {}, play(v.play)), h("td", {}, yes(v.mse)),
      h("td", {}), h("td", {}))))));
}

function webStatus(dev) {
  const st = dev.status || {};
  const sc = st.screen || {}, vp = st.viewport || {}, r = st.render || {}, g = st.gpu || {}, hw = st.hardware || {};
  const net = st.network || {}, f = st.features || {};
  const gb = (n) => (n == null ? "?" : n > 1e9 ? `${(n / 1e9).toFixed(1)} GB` : `${Math.round(n / 1e6)} MB`);
  const off = dev.clock_offset || 0;
  const row = (k, ...v) => [h("dt", {}, k), h("dd", {}, ...v)];
  if (!dev.last_seen) {
    return h("div", {}, h("p", { class: "muted" }, "This device's page hasn't been opened yet. Open its link on the screen:"),
      h("p", {}, h("a", { href: playUrl(dev.id), target: "_blank", rel: "noopener", class: "mono" }, playUrl(dev.id))));
  }
  return h("dl", { class: "kv" },
    row("Status", h("span", { class: `dot ${dev.online ? "on" : "off"}` }), dev.online ? "online" : "offline", ` · checked in ${ago(dev.last_seen)}`,
      dev.online && st.visible === false ? h("span", { class: "warn" }, " · page hidden (minimised or another tab)") : "",
      dev.reload_rev > dev.reloaded_rev ? h("div", { class: "muted small" }, "Refresh requested; it reloads at its next check-in.") : ""),
    row("Browser", st.browser || "?", st.os ? h("span", { class: "muted" }, ` on ${st.os}`) : "", st.model ? h("span", { class: "muted" }, ` · ${st.model}`) : "",
      st.ua ? h("div", { class: "muted small mono" }, st.ua) : ""),
    row("Screen", sc.physical_width ? `${sc.physical_width}×${sc.physical_height} pixels` : "?",
      sc.pixel_ratio ? h("span", { class: "muted" }, ` (${sc.width}×${sc.height} CSS px at ${Math.round(sc.pixel_ratio * 100) / 100}× scaling)`) : "",
      h("div", { class: "muted small" }, [sc.orientation && `${sc.orientation}${sc.angle ? `, ${sc.angle}°` : ""}`, sc.color_depth && `${sc.color_depth}-bit colour`,
        sc.gamut, sc.hdr ? "HDR" : "", sc.extended ? "several screens" : ""].filter(Boolean).join(" · "))),
    row("Window", vp.width ? `${vp.width}×${vp.height}` : "?", vp.fullscreen ? h("span", { class: "ok" }, " · full screen")
      : h("span", { class: "warn", title: "Click or press a key on the screen, or start the browser in kiosk mode" }, " · not full screen"),
      vp.zoom && vp.zoom !== 1 ? h("span", { class: "muted" }, ` · pinch zoom ${vp.zoom}×`) : ""),
    row("Player", r.width ? `${r.width}×${r.height}` : "?", h("span", { class: "muted" },
      ` ${r.layout === "arch" ? "LED arch output" : "page"}${r.rotation ? `, rotated ${r.rotation}°` : ""}${r.fit && r.fit !== 1 ? `, scaled ${r.fit}× to fit` : ""}`)),
    row("Frame rate", dev.summary.fps != null ? fpsText(dev.summary.fps) : h("span", { class: "muted" }, "no samples yet")),
    row("GPU", g.software ? h("span", { class: "warn" }, "Software rendering: ") : "", g.renderer || (g.webgl === false ? "no WebGL" : "?"),
      h("div", { class: "muted small" }, [`WebGL 2 ${yes(g.webgl2)}`, `WebGPU ${yes(g.webgpu)}`, g.max_texture && `max texture ${g.max_texture}`].filter(Boolean).join(" · "))),
    row("Hardware", [hw.cores && `${hw.cores} cores`, hw.memory_gb != null && `${hw.memory_gb} GB memory or more`, hw.touch_points ? `touch (${hw.touch_points} points)` : "",
      st.arch].filter(Boolean).join(" · ") || "?"),
    row("Network", net.online === false ? h("span", { class: "bad" }, "offline · ") : "", [net.type, net.effective_type && `${net.effective_type}`,
      net.downlink_mbps != null && `${net.downlink_mbps} Mb/s`, net.rtt_ms != null && `${net.rtt_ms} ms round trip`].filter(Boolean).join(" · ") || "not reported",
      dev.ip ? h("div", { class: "muted small" }, `public ${dev.ip}`) : ""),
    row("Clock", h("span", { class: Math.abs(off) > 2 ? "bad" : Math.abs(off) > 0.5 ? "warn" : "ok" }, `${off >= 0 ? "+" : ""}${(off * 1000).toFixed(0)} ms`),
      h("span", { class: "muted" }, ` · ${st.timezone || "?"} · ${st.language || ""}`)),
    row("Keeps awake", f.wake_lock_held ? h("span", { class: "ok" }, "yes (screen wake lock)")
      : f.wake_lock ? h("span", { class: "warn" }, "not now (the page must be visible)") : h("span", { class: "muted" }, "this browser can't")),
    row("Offline", f.service_worker ? "content and packages are kept in the browser"
      : h("span", { class: "warn" }, "not yet; it plays offline from its next load")),
    st.storage ? row("Storage", `${gb(st.storage.usage)} of ${gb(st.storage.quota)}`, st.storage.persisted ? "" : h("span", { class: "muted" }, " · the browser may clear it")) : null,
    st.battery ? row("Battery", `${Math.round(st.battery.level * 100)}%${st.battery.charging ? ", charging" : ""}`) : null,
    row("Page", st.started ? `loaded ${ago(st.started)}` : "?", dev.content_rev ? h("span", { class: "muted mono" }, ` · content ${dev.content_rev}`) : ""),
    row("Address", pageReport(st.page, st.url)),
    row("Host page", hostReport(st.host)),
    st.webview ? row("WebView2 app", webviewReport(st.webview, st.host?.webview_messages)) : null);
}

// Where the page is (static/host-probe.mjs pageContext): its full URL, how
// it was reached, and the pages around it when it's in a frame.
export function pageReport(p, url) {
  if (!p) return url ? h("span", { class: "mono small" }, url) : h("span", { class: "muted" }, "not reported yet");
  const line = (k, v) => (v ? h("div", { class: "small" }, h("span", { class: "muted" }, `${k}: `), h("span", { class: "mono" }, v)) : null);
  return h("div", {},
    h("div", { class: "mono small", style: "overflow-wrap:anywhere" }, p.url),
    line("Loaded as", p.loaded_url),
    line("Referrer", p.referrer),
    p.framed ? h("div", { class: "small warn" }, "Inside another page's frame") : null,
    line("Parent page", p.parent_url),
    p.top_url !== p.parent_url ? line("Top page", p.top_url) : null,
    line("Ancestor origins", p.ancestor_origins?.join(" → ")),
    line("Player frame", p.player_url),
    h("div", { class: "muted small" }, [p.navigation && `navigation: ${p.navigation}`, p.history_length != null && `history ${p.history_length}`,
      p.opener ? "opened by another window" : ""].filter(Boolean).join(" · ")));
}

// What a WebView2 app's bridge offers (static/host-probe.mjs probeWebView).
export function webviewReport(w, messages) {
  if (w.error) return h("span", { class: "warn" }, `probe failed: ${w.error}`);
  const line = (k, v) => (v ? h("div", { class: "small" }, h("span", { class: "muted" }, `${k}: `), h("span", { class: "mono" }, v)) : null);
  const opts = w.options ? Object.entries(w.options).filter(([, v]) => v != null && !(Array.isArray(v) && !v.length))
    .map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : v}`).join(", ") : "";
  return h("div", {},
    w.objects?.length
      ? h("div", {}, h("span", { class: "warn" }, `Host objects the app answers for: `),
        w.objects.map((o) => h("div", { class: "small" }, h("b", { class: "mono" }, `chrome.webview.hostObjects.${o.name}`),
          Object.keys(o.props || {}).length ? h("span", { class: "mono muted" }, ` { ${Object.entries(o.props).map(([k, v]) => `${k}: ${v}`).join(", ")} }`) : "")))
      : h("span", { class: "muted" }, `None of ${w.tried || 0} likely host object names answered. Add more with ?host_objects=a,b on the player URL.`),
    line("Not-found answer", w.not_found_error),
    line("Other answers", w.other_errors?.join("; ")),
    line("chrome.webview", w.members?.join(", ")),
    line("Host object options", opts),
    messages?.length ? h("div", { class: "small" }, h("span", { class: "muted" }, "Messages from the app: "),
      messages.map((m) => h("div", { class: "mono small" }, `${ago(m.t)}: ${JSON.stringify(m.data)}${m.source ? ` (from ${m.source})` : ""}`))) : null);
}

// What the page hosting the player has that a plain browser tab wouldn't
// (static/host-probe.mjs): an app's bridge objects, injected globals,
// wrapped functions, added elements.
export function hostReport(x) {
  if (!x) return h("span", { class: "muted" }, "not reported yet");
  if (x.error) return h("span", { class: "warn" }, `probe failed: ${x.error}`);
  if (x.clean) return h("span", { class: "ok" }, "a plain browser page: nothing injected that it can see");
  const list = (title, items) => (items?.length
    ? h("div", { class: "small" }, h("span", { class: "muted" }, `${title}: `), h("span", { class: "mono" }, items.join(", "))) : null);
  const g = (e) => `${e.name} (${e.why === "not in a blank page" ? e.type : e.why})${e.keys?.length ? ` { ${e.keys.slice(0, 12).join(", ")}${e.keys.length > 12 ? ", …" : ""} }` : ""}`;
  return h("div", {},
    h("span", { class: "warn" }, x.vendor_hint ? "Injected by the host (names mention FWI/Poppulo or signage)" : "The host has added to the page"),
    (x.bridges || []).map((b) => h("div", { class: "small" }, h("b", {}, b.name), b.keys?.length ? h("span", { class: "mono muted" }, ` { ${b.keys.slice(0, 12).join(", ")} }`) : "")),
    list("Globals", (x.globals || []).map(g)),
    list("window.external", x.external),
    list("navigator", x.navigator),
    list("document", x.document),
    list("chrome", x.chrome),
    list("Wrapped functions", x.patched),
    list("Added elements", x.elements),
    list("User agent extras", x.ua_tokens),
    list("Player frame globals", (x.frame?.globals || []).map(g)),
    list("Player frame wrapped", x.frame?.patched),
    x.baseline === false ? h("div", { class: "muted small" }, "No blank-page baseline (frames blocked); only shape checks ran.") : null);
}

function displayForm(dev, onSave) {
  const d = dev.display || {};
  const layout = h("select", {}, h("option", { value: "screen" }, "Screen"), h("option", { value: "arch" }, "LED arch"));
  layout.value = d.layout || "screen";
  const mode = h("input", { value: d.mode || "", placeholder: "the window's size", list: `webmodes-${dev.id}` });
  const modes = h("datalist", { id: `webmodes-${dev.id}` }, ["1280x720", "1920x1080", "2560x1440", "3840x2160"].map((m) => h("option", { value: m })));
  const rot = h("select", {}, [0, 90, 180, 270].map((r) => h("option", { value: r }, `${r}°`)));
  rot.value = String(d.rotation || 0);
  const scale = h("input", { type: "number", step: "0.05", min: "0.25", max: "4", value: d.scale ?? "", placeholder: "1.0" });
  const hint = h("p", { class: "muted small" });
  const arch = archEditor({ base: {}, current: d, display: () => ({
    mode: mode.value.trim(), rotation: Number(rot.value) || 0, scale: scale.value !== "" ? Number(scale.value) : 1 }) });
  const archBox = h("div", {}, h("h3", {}, "Arch layout"), arch.el);
  const sync = () => {
    const isArch = layout.value === "arch";
    archBox.hidden = !isArch;
    if (isArch) arch.refresh();
    hint.textContent = isArch
      ? "The page is the LED controller's output map (Resolution, 3840×2160 if blank), scaled to fit the window: make the browser full screen on the output that feeds the controller."
      : "Resolution blank: the page is the window's size. Set one to render at that size and scale it to fit the window (letterboxed). Rotation turns the page for a screen on its side; Scale zooms it (2 = everything twice as big).";
  };
  layout.addEventListener("change", sync);
  for (const x of [mode, rot, scale]) x.addEventListener("change", () => archBox.hidden || arch.refresh());
  sync();
  const err = h("div");
  return h("form", { onsubmit: async (e) => {
    e.preventDefault();
    err.replaceChildren();
    const out = {};
    if (layout.value !== "screen") out.layout = layout.value;
    if (mode.value.trim()) out.mode = mode.value.trim();
    if (Number(rot.value)) out.rotation = Number(rot.value);
    if (scale.value !== "") out.scale = Number(scale.value);
    if (layout.value === "arch") Object.assign(out, arch.value());
    try { await onSave(out); } catch (x) { err.replaceChildren(h("div", { class: "bad" }, x.message), errorList(x)); }
  } },
  h("div", { class: "fields" },
    h("label", { class: "field" }, h("span", {}, "Layout"), layout),
    h("label", { class: "field" }, h("span", {}, "Resolution"), mode, modes),
    h("label", { class: "field" }, h("span", {}, "Rotation"), rot),
    h("label", { class: "field" }, h("span", {}, "Scale"), scale)),
  hint, archBox, err,
  h("button", { class: "primary", type: "submit" }, "Save layout"));
}

/** The browsers showing a device, one row each; picking one shows its
 * details and graphs below. */
function sessionsList(dev, current, { onPick, onReload, onForget, onRename }) {
  if (!dev.sessions.length) return h("p", { class: "muted small" }, "No browser has opened it yet.");
  return h("div", { class: "table-wrap" }, h("table", { class: "small" },
    h("thead", {}, h("tr", {}, h("th", {}, "Browser"), h("th", {}, "Renders at"), h("th", {}, "Frame rate"), h("th", {}, "Address"),
      h("th", {}, "Last check-in"), h("th", {}, ""))),
    h("tbody", {}, dev.sessions.map((x) => h("tr", { class: x.id === current ? "selected" : "", style: x.id === current ? "background:var(--hover, rgba(127,127,127,.12))" : "" },
      h("td", {}, h("span", { class: `dot ${x.online ? "on" : "off"}` }),
        h("a", { href: sessionHash(dev.id, x.id), onclick: (e) => { e.preventDefault(); onPick(x.id); } }, sessionName(x)),
        h("div", { class: "muted small" }, [x.name || x.named ? x.id : "", x.summary.os, `since ${ago(x.first_seen)}`].filter(Boolean).join(" · "))),
      h("td", { class: "mono" }, sizeText(x)),
      h("td", {}, x.online ? fpsText(x.summary.fps) : h("span", { class: "muted" }, "–"),
        x.online && x.summary.visible === false ? h("div", { class: "warn small" }, "page hidden") : "",
        x.refreshing ? h("div", { class: "muted small" }, "refreshing…") : ""),
      h("td", { class: "mono" }, x.ip),
      h("td", { title: new Date(x.last_seen * 1000).toLocaleString() }, ago(x.last_seen)),
      h("td", {}, h("div", { class: "row", style: "flex-wrap:nowrap" },
        h("button", { class: "small ghost", title: "Name this browser", onclick: () => onRename(x) }, "Name"),
        h("button", { class: "small ghost", title: "Reload only this browser's page", onclick: () => onReload(x) }, "Refresh"),
        h("button", { class: "small ghost danger", title: "Drop this row (a browser that's gone). If it's still open it comes back at its next check-in.",
          onclick: () => onForget(x) }, "Forget"))))))));
}

export async function viewSoftwareDevice(id, sessionId = "") {
  let dev = await api("GET", `/api/webdevices/${encodeURIComponent(id)}`);
  const programs = (await api("GET", "/api/programs")).programs;
  const base = `/api/webdevices/${encodeURIComponent(id)}`;
  const title = h("h1");
  const statusBox = h("div");
  const codecBox = h("div");
  const sessionsBox = h("div");
  const sessionsCount = h("span", { class: "muted small" });
  const browserTitle = h("h2", {}, "Browser");
  // The session shown in Browser, Media codecs and Performance: the one in
  // the URL, else the most recently seen.
  let sid = sessionId;
  const current = () => dev.sessions.find((x) => x.id === sid) || dev.sessions[0];
  const shown = () => {
    const x = current();
    return x ? { ...x, id: dev.id } : dev;
  };
  const save = async (body, msg) => {
    dev = await api("PATCH", base, body);
    toast(msg);
    draw();
  };
  const draw = () => {
    title.replaceChildren(h("span", { class: `dot ${dev.online ? "on" : "off"}` }), dev.name);
    const x = current();
    const many = dev.sessions.length > 1;
    browserTitle.textContent = many && x ? `Browser: ${sessionName(x)}` : "Browser";
    sessionsCount.textContent = dev.sessions.length ? `${dev.online_sessions} of ${dev.sessions.length} online` : "";
    sessionsBox.replaceChildren(sessionsList(dev, x?.id, { onPick: pick, onReload: reloadOne, onForget: forget, onRename: rename }));
    statusBox.replaceChildren(webStatus(shown()));
    codecBox.replaceChildren(codecTable(shown().status?.codecs));
  };
  const pick = (s) => {
    sid = s;
    history.replaceState(null, "", sessionHash(id, s));
    draw();
    perf.setUrl(perfUrl());
  };
  const reloadOne = async (x) => {
    try {
      await api("POST", `${base}/sessions/${encodeURIComponent(x.id)}/reload`);
      toast(x.online ? "Refreshing that browser within a few seconds" : "That browser reloads when it next checks in");
      await refresh();
    } catch (e) { toast(e.message); }
  };
  const forget = async (x) => {
    if (!confirm(`Forget ${sessionName(x)}? If it's still open it shows up again at its next check-in.`)) return;
    try {
      await api("DELETE", `${base}/sessions/${encodeURIComponent(x.id)}`);
      if (sid === x.id) sid = "";
      await refresh();
    } catch (e) { toast(e.message); }
  };
  const rename = async (x) => {
    const n = prompt("Name this browser (blank: by its browser and session ID)", x.name || "");
    if (n == null) return;
    try {
      await api("PATCH", `${base}/sessions/${encodeURIComponent(x.id)}`, { name: n });
      await refresh();
    } catch (e) { toast(e.message); }
  };

  const program = h("select", { onchange: async (e) => {
    try {
      await save({ program_id: e.target.value }, "Program assigned; the page picks it up at its next check-in");
      drawParams();
    } catch (x) { toast(x.message); }
  } }, h("option", { value: "" }, "No program"), programs.map((p) => h("option", { value: p.id }, p.name)));
  program.value = dev.program_id;

  const paramsBox = h("div");
  const drawParams = () => deviceParams(paramsBox, { programId: dev.program_id, params: dev.params,
    save: (params) => save({ params }, "Saved; the page picks it up at its next check-in") });
  drawParams();

  const name = h("input", { value: dev.label || "", placeholder: dev.id });
  const notes = h("textarea", { style: "min-height:60px", placeholder: "Location, owner, anything useful" });
  notes.value = dev.notes || "";
  const aboutErr = h("div");
  const about = h("form", { onsubmit: async (e) => {
    e.preventDefault();
    aboutErr.replaceChildren();
    try { await save({ name: name.value, notes: notes.value }, "Saved"); } catch (x) { aboutErr.replaceChildren(h("div", { class: "bad" }, x.message)); }
  } },
  h("label", { class: "field" }, h("span", {}, "Name (the ID stays the same)"), name),
  h("label", { class: "field" }, h("span", {}, "Device ID"), h("div", { class: "row" }, h("code", {}, dev.id),
    h("button", { type: "button", class: "small ghost", onclick: () => copy(playUrl(dev.id), "Player link copied") }, "Copy player link"))),
  h("label", { class: "field" }, h("span", {}, "Notes"), notes),
  aboutErr, h("button", { type: "submit" }, "Save"));

  const reload = async () => {
    try {
      dev = await api("POST", `${base}/reload`);
      toast(dev.online ? "Refreshing; the page reloads within a few seconds" : "The page reloads when it next checks in");
      draw();
    } catch (x) { toast(x.message); }
  };

  const perfUrl = () => (current() ? `${base}/perf?session=${encodeURIComponent(current().id)}` : `${base}/perf`);
  const perf = perfPanel(id, { url: perfUrl(), web: true });
  let perfAt = Date.now();
  const refresh = async () => {
    dev = await api("GET", base);
    const before = perf.url;
    draw();
    if (perfUrl() !== before) perf.setUrl(perfUrl());
    if (Date.now() - perfAt > 15000 && perf.querySelector(".perf-tip")?.hidden !== false) {
      perfAt = Date.now();
      perf.load();
    }
  };

  draw();
  setView(
    h("div", { class: "row spread" },
      h("div", {}, h("a", { href: "#/software", class: "small" }, "← Software devices"), title,
        h("div", { class: "muted small" }, "Software player · ", h("code", {}, dev.id))),
      h("div", { class: "row" },
        h("button", { title: "Reload the player page in every browser showing it", onclick: reload }, "Refresh page"),
        h("a", { class: "button", href: playUrl(dev.id), target: "_blank", rel: "noopener" }, "Open player"))),
    h("div", { class: "panel" }, h("div", { class: "row spread" }, h("h2", {}, "Browsers showing it"), sessionsCount),
      h("p", { class: "muted small" }, "Each browser that opens this device's link is listed on its own. Add ",
        h("code", {}, "&session=<name>"), " to a screen's link to name it there (and keep it the same if the browser forgets its storage)."),
      sessionsBox),
    h("div", { class: "panel" }, h("h2", {}, "Performance, last hour"), perf),
    h("div", { class: "grid2" },
      h("div", {},
        h("div", { class: "panel" }, h("h2", {}, "Content"),
          h("label", { class: "field" }, h("span", {}, "Program"), program),
          h("p", { class: "muted small" }, "Programs set which OGraf graphics play on which layer and how they rotate. ", h("a", { href: "#/programs" }, "Edit programs"))),
        h("div", { class: "panel" }, h("h2", {}, "Graphic parameters"), paramsBox),
        h("div", { class: "panel" }, h("h2", {}, "Layout"), displayForm(dev, (display) => save({ display }, "Saved; the page applies it at its next check-in"))),
        h("div", { class: "panel" }, h("h2", {}, "Device"), about)),
      h("div", {},
        h("div", { class: "panel" }, browserTitle, statusBox),
        h("div", { class: "panel" }, h("h2", {}, "Media codecs"), codecBox),
        h("div", { class: "panel" }, h("h2", {}, "Remove"),
          h("p", { class: "muted small" }, "Removes the device. Its page shows an enroll code at its next check-in."),
          h("button", { class: "danger", onclick: async () => {
            if (!confirm(`Remove ${dev.name}?`)) return;
            await api("DELETE", base);
            location.hash = "#/software";
          } }, "Remove device")))));
  every(4000, refresh);
}

// ------------------------------------------------------------ enrolling a screen

export async function viewEnroll(code) {
  code = String(code || "").toUpperCase();
  let pair;
  try {
    pair = await api("GET", `/api/webpair/${encodeURIComponent(code)}`);
  } catch (e) {
    setView(devicesTabs("software"), h("div", { class: "panel" }, h("h1", {}, "Enroll a screen"),
      h("p", { class: "bad" }, e.message), h("a", { href: "#/software" }, "← Software devices")));
    return;
  }
  const [d, p] = await Promise.all([api("GET", "/api/webdevices"), api("GET", "/api/programs")]);
  const env = pair.env || {};
  const done = (id) => {
    toast(`The screen is loading ${id}`);
    location.hash = `#/software/${encodeURIComponent(id)}`;
  };
  const err = h("div");
  const fail = (x) => err.replaceChildren(h("div", { class: "bad" }, x.message), errorList(x));

  const pick = h("select", {}, h("option", { value: "" }, "Pick a device…"),
    d.devices.map((x) => h("option", { value: x.id }, `${x.name}${x.label ? ` (${x.id})` : ""}${x.online ? " · online now" : ""}`)));
  if (pair.asked_id && d.devices.some((x) => x.id === pair.asked_id)) pick.value = pair.asked_id;
  const existing = h("form", { onsubmit: async (e) => {
    e.preventDefault();
    if (!pick.value) return;
    try { await api("POST", `/api/webpair/${code}`, { device_id: pick.value }); done(pick.value); } catch (x) { fail(x); }
  } }, h("label", { class: "field" }, h("span", {}, "Software device"), pick), h("button", { class: "primary", type: "submit", disabled: !d.devices.length }, "Use this device"));

  const taken = new Set(d.devices.map((x) => x.id));
  let suggest = pair.asked_id && !taken.has(pair.asked_id) ? pair.asked_id : "";
  for (let n = d.devices.length + 1; !suggest; n++) if (!taken.has(`screen-${n}`)) suggest = `screen-${n}`;
  const newId = h("input", { value: suggest, required: true, autocomplete: "off", spellcheck: "false" });
  const newName = h("input", { placeholder: "Lobby, left screen" });
  const newProg = h("select", {}, h("option", { value: "" }, "No program"), p.programs.map((x) => h("option", { value: x.id }, x.name)));
  const create = h("form", { onsubmit: async (e) => {
    e.preventDefault();
    const id = newId.value.trim();
    try {
      await api("POST", `/api/webpair/${code}`, { device_id: id, create: true, name: newName.value.trim(), program_id: newProg.value });
      done(id);
    } catch (x) { fail(x); }
  } },
  h("div", { class: "fields" },
    h("label", { class: "field" }, h("span", {}, "Device ID"), newId),
    h("label", { class: "field" }, h("span", {}, "Name (optional)"), newName),
    h("label", { class: "field" }, h("span", {}, "Program"), newProg)),
  h("button", { class: "primary", type: "submit" }, "Create and use it"));

  setView(
    h("div", { class: "row spread" }, h("h1", {}, "Devices"), h("span", {})),
    devicesTabs("software"),
    h("div", { class: "panel" }, h("h2", {}, `Enroll screen ${code.slice(0, 4)} ${code.slice(4)}`),
      h("p", { class: "muted" }, [env.browser, env.os, env.screen?.width ? `${env.screen.width}×${env.screen.height} screen` : "",
        env.screen?.orientation, pair.ip ? `from ${pair.ip}` : "", `code shown ${ago(pair.created)}`].filter(Boolean).join(" · ")),
      pair.device_id ? h("p", { class: "warn" }, `This screen was already sent to ${pair.device_id}; choosing again moves it.`) : "",
      err),
    h("div", { class: "grid2" },
      h("div", { class: "panel" }, h("h2", {}, "An existing device"), existing),
      h("div", { class: "panel" }, h("h2", {}, "A new device"), create)));
}
