// A software player's page (/play, play.html): the real player
// (/static/player/, the same files the signs run) in a frame that fills the
// window, with this page doing the dashboard agent's job: it checks in at
// /web/checkin with the browser's details and frame timings, gets the
// device's content and display settings back, and hands the content to the
// service worker (sw.js), which serves it to the player as signage-web does
// on a sign. The worker keeps the content and the packages, so the player
// carries on through network loss and starts again without a network.
//
// /play?id=<id> plays that device and remembers the ID in a cookie (and
// localStorage); /play alone uses the remembered ID, or with none shows a
// QR code that enrolls the screen from the dashboard.
//
// Several browsers can show one ID. Each page checks in as its own session
// (see session()), so the dashboard lists every browser separately.
import { qrcode } from "/static/qrcode.mjs";
import { outputSize } from "/static/player/layouts.mjs";
import { pageContext, probeHost, probeWebView, watchWebView } from "/static/host-probe.mjs";

const COOKIE = "signage_device";
const COOKIE_DAYS = 400;             // the longest browsers keep a cookie
const ENV_EVERY_MS = 5 * 60e3;       // browser details, besides when they change
const CONTENT_RENEW_MS = 30 * 60e3;  // fresh package links (they last an hour)
const PERF_KEEP = 720;               // samples kept while offline (an hour at 5 s)
const PAIR_POLL_MS = 3000;
const started = Date.now();
const loadedUrl = location.href;      // before any history.replaceState

const $ = (id) => document.getElementById(id);
const frame = $("player");
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  del(k) { try { localStorage.removeItem(k); } catch { /* private mode */ } },
};
const ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

// ---------------------------------------------------------------- the device ID

function cookieId() {
  const m = document.cookie.match(new RegExp(`(?:^|;\\s*)${COOKIE}=([^;]*)`));
  return m ? decodeURIComponent(m[1]) : "";
}

function remember(id) {
  const secure = location.protocol === "https:" ? "; Secure" : "";
  document.cookie = `${COOKIE}=${encodeURIComponent(id)}; Max-Age=${COOKIE_DAYS * 86400}; Path=/; SameSite=Lax${secure}`;
  store.set("signage.web.id", id);
}

// ?session=<name> names this browser on the dashboard (and keeps it the same
// in a browser that forgets its storage); it stays in the URL.
const urlSession = (() => {
  const s = (new URLSearchParams(location.search).get("session") || "").trim();
  return ID_RE.test(s) ? s : "";
})();

function playUrl(id) {
  return `/play?id=${encodeURIComponent(id)}${urlSession ? `&session=${encodeURIComponent(urlSession)}` : ""}`;
}

// This page's session ID: ?session= if given; otherwise one this browser
// keeps in localStorage. A second tab or window of the same browser finds
// that one taken (a Web Lock each page holds while open) and uses -2, -3...
function claim(name) {
  if (!navigator.locks?.request) return Promise.resolve(true);
  return new Promise((resolve) => {
    navigator.locks.request(`signage.session.${name}`, { ifAvailable: true }, (lock) => {
      resolve(!!lock);
      return lock ? new Promise(() => {}) : undefined;   // held until the page goes
    }).catch(() => resolve(true));
  });
}

async function session() {
  let base = urlSession || store.get("signage.web.session") || "";
  if (!ID_RE.test(base)) {
    const a = "abcdefghjkmnpqrstuvwxyz23456789", r = crypto.getRandomValues(new Uint8Array(8));
    base = `s-${[...r].map((n) => a[n % a.length]).join("")}`;
    store.set("signage.web.session", base);
  }
  for (let n = 1; n < 20; n++) {
    const sid = n === 1 ? base : `${base.slice(0, 60)}-${n}`;
    if (await claim(sid)) return sid;
  }
  return `${base.slice(0, 54)}-${Date.now().toString(36)}`;
}

function message(html) {
  const m = $("message");
  m.innerHTML = html;
  m.hidden = !html;
}

// ---------------------------------------------------------------- service worker

let swReg = null;
async function worker() {
  if (!("serviceWorker" in navigator)) throw new Error("This browser has no service workers (the page must be on https), so it can't run the player.");
  swReg ??= navigator.serviceWorker.register("/sw.js", { scope: "/" }).then(() => navigator.serviceWorker.ready);
  return (await swReg).active;
}

function post(msg) {
  return worker().then((sw) => new Promise((resolve) => {
    const chan = new MessageChannel();
    const t = setTimeout(resolve, 5000);
    chan.port1.onmessage = () => { clearTimeout(t); resolve(); };
    sw.postMessage(msg, [chan.port2]);
  }));
}

// ---------------------------------------------------------------- browser details

const VIDEO = [
  ["H.264 Baseline", 'video/mp4; codecs="avc1.42E01E"'],
  ["H.264 Main", 'video/mp4; codecs="avc1.4D401F"'],
  ["H.264 High", 'video/mp4; codecs="avc1.640028"'],
  ["HEVC (H.265)", 'video/mp4; codecs="hvc1.1.6.L120.90"'],
  ["VP8", 'video/webm; codecs="vp8"'],
  ["VP9", 'video/webm; codecs="vp09.00.10.08"'],
  ["AV1", 'video/mp4; codecs="av01.0.08M.08"'],
];
const AUDIO = [
  ["AAC", 'audio/mp4; codecs="mp4a.40.2"'],
  ["MP3", "audio/mpeg"],
  ["Opus", 'audio/webm; codecs="opus"'],
  ["Vorbis", 'audio/ogg; codecs="vorbis"'],
  ["FLAC", "audio/flac"],
];

// What each codec can do: MSE and <video> support, and whether the browser
// says it decodes 1080p30 and 2160p60 smoothly and power-efficiently
// (hardware decode, usually). Only worked out once: it doesn't change.
let codecsOnce = null;
function codecs() {
  codecsOnce ??= (async () => {
    const v = document.createElement("video");
    const mse = (t) => { try { return !!globalThis.MediaSource?.isTypeSupported(t); } catch { return false; } };
    const decode = async (t, w, hgt, fps) => {
      try {
        const r = await navigator.mediaCapabilities.decodingInfo({ type: "media-source",
          video: { contentType: t, width: w, height: hgt, framerate: fps, bitrate: w * hgt * fps * 0.1 } });
        return { supported: r.supported, smooth: r.smooth, power_efficient: r.powerEfficient };
      } catch { return null; }
    };
    const video = await Promise.all(VIDEO.map(async ([name, type]) => ({
      name, type, play: v.canPlayType(type) || "no", mse: mse(type),
      hd: await decode(type, 1920, 1080, 30), uhd: await decode(type, 3840, 2160, 60),
    })));
    const audio = AUDIO.map(([name, type]) => ({ name, type, play: v.canPlayType(type) || "no", mse: mse(type) }));
    return { video, audio };
  })();
  return codecsOnce;
}

let gpuOnce = null;
function gpu() {
  if (gpuOnce) return gpuOnce;
  const out = { webgl: false, webgl2: false, webgpu: "gpu" in navigator };
  try {
    const c = document.createElement("canvas");
    out.webgl2 = !!c.getContext("webgl2");
    const gl = document.createElement("canvas").getContext("webgl");
    if (gl) {
      out.webgl = true;
      const ext = gl.getExtension("WEBGL_debug_renderer_info");
      out.renderer = String(gl.getParameter(ext ? ext.UNMASKED_RENDERER_WEBGL : gl.RENDERER) || "");
      out.vendor = String(gl.getParameter(ext ? ext.UNMASKED_VENDOR_WEBGL : gl.VENDOR) || "");
      out.max_texture = gl.getParameter(gl.MAX_TEXTURE_SIZE);
      gl.getExtension("WEBGL_lose_context")?.loseContext();
    }
  } catch { /* leave it out */ }
  out.software = /llvmpipe|softpipe|swiftshader|swrast|software|basic render/i.test(out.renderer || "");
  gpuOnce = out;
  return out;
}

function browserName() {
  const ua = navigator.userAgent;
  const brands = navigator.userAgentData?.brands?.filter((b) => !/not.?a.?brand/i.test(b.brand)) || [];
  const pick = brands.find((b) => !/chromium/i.test(b.brand)) || brands[0];
  if (pick) return `${pick.brand} ${pick.version}`;
  for (const [re, name] of [[/Edg\/([\d.]+)/, "Edge"], [/Firefox\/([\d.]+)/, "Firefox"], [/Chrome\/([\d.]+)/, "Chrome"],
    [/Version\/([\d.]+).*Safari/, "Safari"]]) {
    const m = re.exec(ua);
    if (m) return `${name} ${m[1]}`;
  }
  return ua.slice(0, 60);
}

function osName() {
  const p = navigator.userAgentData?.platform;
  if (p) return p;
  const ua = navigator.userAgent;
  return /Android/.test(ua) ? "Android" : /iPhone|iPad|iPod/.test(ua) ? "iOS" : /Mac OS X/.test(ua) ? "macOS"
    : /Windows/.test(ua) ? "Windows" : /CrOS/.test(ua) ? "ChromeOS" : /Linux/.test(ua) ? "Linux" : navigator.platform || "";
}

const mq = (q) => matchMedia(q).matches;

// A WebView2 app's bridge (chrome.webview): which host objects it answers
// for. Asked once a page load (it takes a few seconds), again after a while.
watchWebView();
let webviewAt = 0, webviewOnce = null;
function webview() {
  if (!globalThis.chrome?.webview) return null;
  if (!webviewOnce || Date.now() - webviewAt > 30 * 60e3) {
    webviewAt = Date.now();
    const names = (new URLSearchParams(location.search).get("host_objects") || "").split(",").map((s) => s.trim()).filter(Boolean);
    webviewOnce = probeWebView({ names }).catch((e) => ({ error: e.message }));
  }
  return webviewOnce;
}

async function environment() {
  const s = screen, dpr = devicePixelRatio || 1;
  const conn = navigator.connection;
  let storage = null;
  try {
    const e = await navigator.storage?.estimate();
    if (e) storage = { usage: e.usage, quota: e.quota, persisted: await navigator.storage.persisted?.() };
  } catch { /* leave it out */ }
  let hints = null;
  try {
    hints = await navigator.userAgentData?.getHighEntropyValues(["platformVersion", "model", "architecture", "fullVersionList"]);
  } catch { /* leave it out */ }
  let battery = null;
  try {
    const b = await navigator.getBattery?.();
    if (b) battery = { level: b.level, charging: b.charging };
  } catch { /* leave it out */ }
  return {
    browser: browserName(),
    os: [osName(), hints?.platformVersion].filter(Boolean).join(" "),
    ua: navigator.userAgent,
    model: hints?.model || "",
    arch: hints?.architecture || "",
    language: navigator.language,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    screen: {
      width: s.width, height: s.height, avail_width: s.availWidth, avail_height: s.availHeight,
      pixel_ratio: dpr, physical_width: Math.round(s.width * dpr), physical_height: Math.round(s.height * dpr),
      color_depth: s.colorDepth, orientation: s.orientation?.type || "", angle: s.orientation?.angle ?? null,
      extended: s.isExtended ?? null,
      gamut: mq("(color-gamut: rec2020)") ? "rec2020" : mq("(color-gamut: p3)") ? "p3" : "srgb",
      hdr: mq("(dynamic-range: high)"),
    },
    viewport: {
      width: innerWidth, height: innerHeight, outer_width: outerWidth, outer_height: outerHeight,
      zoom: visualViewport?.scale ?? 1, fullscreen: !!document.fullscreenElement || mq("(display-mode: fullscreen)"),
    },
    render: { ...placed },
    hardware: { cores: navigator.hardwareConcurrency || null, memory_gb: navigator.deviceMemory ?? null,
      touch_points: navigator.maxTouchPoints || 0 },
    gpu: gpu(),
    network: { online: navigator.onLine, type: conn?.type || "", effective_type: conn?.effectiveType || "",
      downlink_mbps: conn?.downlink ?? null, rtt_ms: conn?.rtt ?? null, save_data: conn?.saveData ?? null },
    codecs: await codecs(),
    features: { wake_lock: "wakeLock" in navigator, wake_lock_held: !!wakeLock && !wakeLock.released,
      web_codecs: "VideoDecoder" in globalThis, offscreen_canvas: "OffscreenCanvas" in globalThis,
      service_worker: !!navigator.serviceWorker?.controller },
    storage, battery,
    host: (() => { try { return probeHost({ frame }); } catch (e) { return { error: e.message }; } })(),
    webview: await webview(),
    page: (() => { try { return pageContext({ frame, loaded: loadedUrl }); } catch (e) { return { url: location.href, error: e.message }; } })(),
    visible: document.visibilityState === "visible",
    started: started / 1000,
    url: location.href,
  };
}

// ---------------------------------------------------------------- layout

// How the player sits in the window. Like the device's [display] settings:
// mode is the page's resolution (blank: the window's), rotation turns it
// (the page is then the window's height wide), scale zooms it (the page is
// the window divided by it). The arch's page is its output map. The page is
// then scaled to fit the window, centred.
let display = {}, placed = {};

function layout() {
  const d = display || {};
  const rot = Number(d.rotation) || 0, side = rot === 90 || rot === 270;
  const scale = Number(d.scale) || 1;
  const W = innerWidth, H = innerHeight;
  let w, hgt;
  if ((d.layout || "screen") !== "screen") [w, hgt] = outputSize(d.layout, d);
  else {
    const m = /^(\d+)x(\d+)/.exec(d.mode || "");
    // A mode is the monitor's, landscape for a monitor on its side, as on a sign.
    [w, hgt] = m ? [Number(m[1]), Number(m[2])] : [W, H];
    if (side) [w, hgt] = [hgt, w];
    w = Math.round(w / scale);
    hgt = Math.round(hgt / scale);
  }
  const [bw, bh] = side ? [hgt, w] : [w, hgt];
  const k = Math.min(W / bw, H / bh);
  Object.assign(frame.style, { width: `${w}px`, height: `${hgt}px`, left: `${(W - w) / 2}px`, top: `${(H - hgt) / 2}px`,
    // Counter-clockwise, like the device's rotation (wlroots' output transform),
    // so a screen mounted the same way takes the same setting.
    transform: `rotate(${-rot}deg) scale(${k})` });
  placed = { layout: d.layout || "screen", width: w, height: hgt, rotation: rot, fit: Math.round(k * 1000) / 1000 };
}
addEventListener("resize", layout);

// ---------------------------------------------------------------- frame timings

// The player's perf.mjs reports every 5 s; sw.js passes the reports here.
// Each becomes a sample with what the page itself can see: the JS heap
// (Chromium) and time lost to long tasks on the player's main thread.
let perfQueue = [];
let longTasks = { n: 0, ms: 0, since: performance.now() };

function watchLongTasks() {
  const w = frame.contentWindow;
  try {
    const Obs = w?.PerformanceObserver;
    if (!Obs?.supportedEntryTypes?.includes("longtask")) return;
    new Obs((list) => {
      for (const e of list.getEntries()) { longTasks.n++; longTasks.ms += e.duration; }
    }).observe({ type: "longtask", buffered: false });
  } catch { /* not supported */ }
}

function onPerf(id, data) {
  if (!data || typeof data.t !== "number") return;
  const s = { t: data.t, layout: data.layout };
  if (typeof data.fps === "number") s.fps = data.fps;
  for (const [k, v] of Object.entries(data.frame_ms || {})) if (typeof v === "number") s[`frame_${k}`] = v;
  if (typeof data.long_frames === "number") s.long_frames = data.long_frames;
  if (Array.isArray(data.active)) s.active = data.active;
  const mem = frame.contentWindow?.performance?.memory || performance.memory;
  if (mem?.usedJSHeapSize) {
    s.js_heap_mb = Math.round(mem.usedJSHeapSize / 1048576);
    s.js_heap_limit_mb = Math.round(mem.jsHeapSizeLimit / 1048576);
  }
  const now = performance.now();
  if (frame.contentWindow?.PerformanceObserver?.supportedEntryTypes?.includes("longtask")) {
    s.long_tasks = longTasks.n;
    s.long_task_pct = Math.round((longTasks.ms / Math.max(1, now - longTasks.since)) * 1000) / 10;
  }
  longTasks = { n: 0, ms: 0, since: now };
  perfQueue.push(s);
  if (perfQueue.length > PERF_KEEP) perfQueue = perfQueue.slice(-PERF_KEEP);
}

// ---------------------------------------------------------------- keep the screen on

let wakeLock = null;
async function keepAwake() {
  if (!("wakeLock" in navigator) || document.visibilityState !== "visible") return;
  try { wakeLock = await navigator.wakeLock.request("screen"); } catch { /* not allowed now */ }
}
document.addEventListener("visibilitychange", keepAwake);

// A click or tap (a keyboard or remote on a TV) makes the page full screen.
const fullscreen = () => { if (!document.fullscreenElement) document.documentElement.requestFullscreen?.().catch(() => {}); };
addEventListener("click", fullscreen);
addEventListener("keydown", fullscreen);

// ---------------------------------------------------------------- playing

async function play(id) {
  const sid = `web-${id}`;
  const session_ = await session();
  const lastKey = `signage.web.last.${id}`;
  let name = id, content = null, contentRev = "", contentAt = 0, envAt = 0, envKey = "", reloadRev = null, sentLayout = "";
  let agent = { state: "connecting" }, lastOk = 0, failures = 0;

  await worker();
  // This page itself loaded before the worker could see it: keep a copy for
  // starting without a network (sw.js serves it from here then).
  caches.open("signage-web-shell").then((c) => c.addAll(["/play", "/static/play.js", "/static/qrcode.mjs", "/static/host-probe.mjs"])).catch(() => {});
  navigator.serviceWorker.addEventListener("message", (e) => {
    if (e.data?.type === "web-perf" && e.data.id === sid) onPerf(id, e.data.data);
  });
  navigator.serviceWorker.startMessages?.();

  const status = () => ({
    hostname: name, version: `software player · ${browserName()}`, addresses: `device ID ${id} · session ${session_}`,
    config: `${location.origin}${playUrl(id)}`,
    display: `${placed.width}x${placed.height}${placed.rotation ? ` rotated ${placed.rotation}°` : ""} in a ${innerWidth}x${innerHeight} window`,
  });
  const geometry = () => Object.fromEntries(Object.entries(display).filter(([k]) => k.startsWith("arch_") || ["mode", "rotation", "scale"].includes(k)));
  const send = () => post({ type: "preview", id: sid, web: true, content, layout: display.layout || "screen",
    geometry: geometry(), status: status(), agent });
  const start = () => {
    const url = `/static/player/index.html?preview=${encodeURIComponent(sid)}&layout=${display.layout || "screen"}`;
    if (frame.dataset.src !== url) {
      frame.dataset.src = url;
      frame.src = url;
    }
    frame.hidden = false;
  };
  frame.addEventListener("load", watchLongTasks);

  // Last time's settings, so the player starts at once, network or not.
  try {
    const last = JSON.parse(store.get(lastKey) || "null");
    if (last) { display = last.display || {}; name = last.name || id; }
  } catch { /* start fresh */ }
  layout();
  if (store.get(lastKey)) start();
  keepAwake();

  for (;;) {
    let wait = 15;
    try {
      const body = { id, session: session_, session_named: !!urlSession, time: Date.now() / 1000, content_rev: Date.now() - contentAt > CONTENT_RENEW_MS ? "" : contentRev,
        perf: perfQueue.slice(0, 200) };
      if (reloadRev !== null) body.reload_rev = reloadRev;
      const env = await environment();
      const key = JSON.stringify({ ...env, network: null, storage: null, battery: null, visible: null });
      if (key !== envKey || Date.now() - envAt > ENV_EVERY_MS) { body.env = env; envKey = key; envAt = Date.now(); }
      const r = await fetch("/web/checkin", { method: "POST", cache: "no-store",
        headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
      const data = await r.json().catch(() => ({}));
      if (r.status === 404 && data.unknown) {
        frame.hidden = true;
        frame.removeAttribute("src");
        delete frame.dataset.src;
        return pair(id);
      }
      if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
      failures = 0;
      lastOk = Date.now();
      agent = { state: "connected", last_ok: lastOk, last_attempt: lastOk };
      if (data.perf_ack != null) perfQueue = perfQueue.filter((s) => s.t > data.perf_ack);
      // Refresh from the dashboard: adopt the number on the first check-in,
      // reload when it goes up.
      if (reloadRev === null) reloadRev = data.reload_rev;
      else if (data.reload_rev > reloadRev) { location.reload(); return; }
      name = data.name || id;
      document.title = `${name} · Signage`;
      display = data.display || {};
      layout();
      if (data.content) { content = data.content; contentRev = data.content_rev; contentAt = Date.now(); }
      store.set(lastKey, JSON.stringify({ display, name }));
      const layoutNow = JSON.stringify([display.layout, geometry()]);
      if (data.content || layoutNow !== sentLayout) {
        // The worker keeps it; the player reads it on its next poll (and
        // reloads itself if the layout changed).
        await send();
        sentLayout = layoutNow;
      } else {
        await post({ type: "web-agent", id: sid, agent });
      }
      start();
      wait = data.poll_interval || 15;
    } catch (e) {
      failures++;
      agent = { state: "offline", last_ok: lastOk || undefined, last_attempt: Date.now(), error: e.message };
      await post({ type: "web-agent", id: sid, agent }).catch(() => {});
      if (!content && !store.get(lastKey)) {
        message(`<div><h1>Can't reach the dashboard</h1><p class="dim">${esc(e.message)}</p><p class="dim">Trying again…</p></div>`);
      } else message("");
      if (frame.dataset.src) frame.hidden = false;
      wait = Math.min(60, 5 * 2 ** Math.min(failures, 4));
    }
    if (content) message("");
    await sleep(wait * 1000);
  }
}

// ---------------------------------------------------------------- enrolling

function qrSvg(text) {
  const qr = qrcode(0, "M");
  qr.addData(text);
  qr.make();
  const n = qr.getModuleCount();
  let d = "";
  for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) if (qr.isDark(y, x)) d += `M${x},${y}h1v1h-1z`;
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="-2 -2 ${n + 4} ${n + 4}" shape-rendering="crispEdges"><path fill="#000" d="${d}"/></svg>`;
}

// No ID (or one the dashboard doesn't know): show a code to enroll with.
// The dashboard's enroll page sends this screen to a device; then it moves
// itself to /play?id=<that device>.
async function pair(askedId = "") {
  message("");
  const box = $("pair");
  let env = {};
  try {
    env = { browser: browserName(), os: osName(), screen: { width: screen.width, height: screen.height,
      pixel_ratio: devicePixelRatio, orientation: screen.orientation?.type || "" },
      viewport: { width: innerWidth, height: innerHeight } };
  } catch { /* leave it out */ }
  for (;;) {
    let code;
    try {
      const r = await fetch("/web/pair", { method: "POST", cache: "no-store", headers: { "content-type": "application/json" },
        body: JSON.stringify({ env, id: askedId }) });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      ({ code } = await r.json());
    } catch (e) {
      box.hidden = true;
      message(`<div><h1>Can't reach the dashboard</h1><p class="dim">${esc(e.message)}. Trying again…</p></div>`);
      await sleep(10000);
      continue;
    }
    message("");
    const url = `${location.origin}/#/software/enroll/${code}`;
    box.innerHTML = `<div>
      <h1>Set up this screen</h1>
      ${askedId ? `<p class="warn">Device ID <strong>${esc(askedId)}</strong> isn't set up on the dashboard yet.</p>` : ""}
      <p class="dim">Scan with a phone that's logged in to the dashboard,<br>or enter the code under Devices → Software → Enroll a screen.</p>
      <div class="qr">${qrSvg(url)}</div>
      <div class="code">${code.slice(0, 4)} ${code.slice(4)}</div>
      <p class="dim"><code>${esc(location.origin)}</code></p></div>`;
    box.hidden = false;
    const until = Date.now() + 25 * 60e3;   // codes last 30 minutes
    let tries = 0;
    while (Date.now() < until) {
      await sleep(PAIR_POLL_MS);
      try {
        const r = await fetch(`/web/pair/${code}`, { cache: "no-store" });
        if (r.status === 404) break;   // expired: get a new one
        const d = await r.json();
        if (d.device_id) {
          remember(d.device_id);
          location.replace(playUrl(d.device_id));
          return;
        }
        // The ID this page was opened with may have been added meanwhile.
        if (askedId && ++tries % 5 === 0) {
          const c = await fetch("/web/checkin", { method: "POST", cache: "no-store",
            headers: { "content-type": "application/json" }, body: JSON.stringify({ id: askedId, probe: true }) });
          if (c.ok) { location.replace(playUrl(askedId)); return; }
        }
      } catch { /* offline for a moment */ }
    }
  }
}

// ---------------------------------------------------------------- start

async function main() {
  const params = new URLSearchParams(location.search);
  let id = (params.get("id") || "").trim();
  if (id) remember(id);   // an ID in the URL always wins, and is remembered
  else {
    id = cookieId() || store.get("signage.web.id") || "";
    if (id) history.replaceState(null, "", playUrl(id));
  }
  if (!id) return pair();
  if (!ID_RE.test(id)) {
    message(`<div><h1>That isn't a device ID</h1><p class="dim"><code>${esc(id)}</code></p></div>`);
    return;
  }
  await play(id);
}

main().catch((e) => message(`<div><h1>The player couldn't start</h1><p class="dim">${esc(e.message)}</p></div>`));
