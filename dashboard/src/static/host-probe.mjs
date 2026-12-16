// What the page that hosts a software player can see that a plain browser
// tab wouldn't: objects a signage app (Four Winds/Poppulo Content Player,
// BrightSign, Tizen, webOS, an Android or Windows app with a web view…) or
// a browser extension puts into the page, standard functions it has
// wrapped, and elements it has added. play.js sends it with the browser's
// details; the device page on the dashboard shows it under "Host page".
//
// Poppulo doesn't document what its players put into hosted web pages, so
// this doesn't look for particular names. It compares the page against a
// fresh blank frame from the same browser (a clean set of globals), and
// flags anything at global scope that isn't a built-in: a function that
// isn't native code, or a bare object with no class (how CefSharp, Android
// addJavascriptInterface and most injected scripts look). Known bridges
// get a name; anything mentioning FWI/Poppulo is called out.
//
// It only reads data properties, never getters, so probing has no side
// effects. Everything is capped so the report stays small.

const MAX = 40;
const cut = (s, n = 120) => (String(s).length > n ? `${String(s).slice(0, n)}…` : String(s));
const VENDOR_RE = /fwi|four.?winds|poppulo|harmony|contentplayer|content.?player|signage(?!Display)/i;

// Globals our own pages make (play.js is a module and makes none).
const OURS = new Set(["signageDisplay"]);

// Bridges with a known shape. [label, test(win) → keys or true].
const BRIDGES = [
  ["CefSharp (Chromium in a .NET app)", (w) => w.CefSharp || w.cefSharp],
  ["WebView2 (Edge in a Windows app)", (w) => w.chrome?.webview],
  ["WKWebView message handlers (macOS/iOS app)", (w) => w.webkit?.messageHandlers],
  ["Electron / Node", (w) => w.process?.versions?.electron || w.require || w.electron || w.ipcRenderer],
  ["NW.js", (w) => w.nw],
  ["Tizen (Samsung)", (w) => w.tizen || w.webapis || w.b2bapis],
  ["webOS (LG)", (w) => w.PalmSystem || w.webOS || w.PalmServiceBridge],
  ["LG signage SCAP/hcap", (w) => w.hcap || w.scap],
  ["BrightSign", (w) => w.BSDeviceInfo || w.BSSyncManager || w.BSControlPort],
  ["Chrome app / extension messaging", (w) => w.chrome?.runtime?.id || w.chrome?.app?.window],
  ["Cordova / Capacitor", (w) => w.cordova || w.Capacitor],
  ["React Native web view", (w) => w.ReactNativeWebView],
  ["Flutter web view", (w) => w.flutter_inappwebview],
  ["Qt WebChannel", (w) => w.qt?.webChannelTransport],
];

function nativeCheck(ref) {
  const toString = ref?.Function?.prototype?.toString || Function.prototype.toString;
  return (fn) => {
    try { return /\{\s*\[native code\]\s*\}\s*$/.test(toString.call(fn)); } catch { return true; }
  };
}

function ownNames(o) {
  try { return Object.getOwnPropertyNames(o); } catch { return []; }
}

function dataValue(o, k) {
  try {
    const d = Object.getOwnPropertyDescriptor(o, k);
    return d && "value" in d ? { ok: true, v: d.value } : { ok: false };
  } catch { return { ok: false }; }
}

const FN_KEYS = new Set(["constructor", "length", "name", "prototype", "caller", "arguments"]);

function keysOf(v) {
  try {
    const out = [];
    for (let o = v, depth = 0; o && o !== Object.prototype && o !== Function.prototype && depth < 3; o = Object.getPrototypeOf(o), depth++) {
      for (const k of Object.getOwnPropertyNames(o)) if (!FN_KEYS.has(k) && !out.includes(k)) out.push(k);
    }
    return out.slice(0, 30);
  } catch { return []; }
}

function describe(v, isNative) {
  if (typeof v === "function") return isNative(v) ? "native function" : "function";
  if (v === null) return "null";
  if (typeof v !== "object") return typeof v;
  let tag = "";
  try { tag = Object.prototype.toString.call(v).slice(8, -1); } catch { /* cross-origin */ }
  return tag && tag !== "Object" ? `object ${tag}` : "object";
}

function isPlain(v) {
  if (!v || typeof v !== "object") return false;
  try {
    const p = Object.getPrototypeOf(v);
    const plainProto = p === null || Object.getPrototypeOf(p) === null; // Object.prototype of any realm
    return plainProto && Object.prototype.toString.call(v) === "[object Object]";
  } catch { return false; }
}

// A blank same-origin frame: the browser's own globals, untouched by this
// page (an app that injects into every frame shows up in it too, which is
// what the shape checks are for).
function blankFrame() {
  try {
    const f = document.createElement("iframe");
    f.setAttribute("aria-hidden", "true");
    f.dataset.hostProbe = "";
    f.style.cssText = "position:absolute;width:0;height:0;border:0;visibility:hidden";
    document.body.appendChild(f);
    const w = f.contentWindow;
    const base = {
      win: new Set(ownNames(w)), nav: new Set(ownNames(w.navigator)), doc: new Set(ownNames(w.document)),
      external: new Set(keysOf(w.external)), chrome: new Set(keysOf(w.chrome)), isNative: nativeCheck(w),
    };
    f.remove();
    return base;
  } catch {
    return null;
  }
}

// Globals on `win` that a plain page wouldn't have.
function globalsOf(win, base, isNative, allow = OURS) {
  const out = [];
  for (const k of ownNames(win)) {
    if (allow.has(k) || /^\d+$/.test(k)) continue; // frames by index
    const d = dataValue(win, k);
    const missing = base && !base.win.has(k);
    let why = "";
    if (d.ok && typeof d.v === "function" && !isNative(d.v)) why = missing ? "script function" : "wrapped built-in";
    else if (d.ok && k !== "chrome" && isPlain(d.v)) why = "plain object";
    else if (missing) why = "not in a blank page";
    if (VENDOR_RE.test(k)) why = why || "name";
    if (!why) continue;
    const e = { name: k, why, type: d.ok ? describe(d.v, isNative) : "accessor" };
    if (d.ok && d.v && (typeof d.v === "object" || typeof d.v === "function")) {
      const keys = keysOf(d.v);
      if (keys.length) e.keys = keys;
    }
    out.push(e);
    if (out.length >= MAX) break;
  }
  return out;
}

const PATCHABLE = [
  ["fetch", (w) => w.fetch], ["XMLHttpRequest.open", (w) => w.XMLHttpRequest?.prototype.open],
  ["XMLHttpRequest.send", (w) => w.XMLHttpRequest?.prototype.send], ["WebSocket", (w) => w.WebSocket],
  ["EventSource", (w) => w.EventSource], ["postMessage", (w) => w.postMessage], ["open", (w) => w.open],
  ["alert", (w) => w.alert], ["addEventListener", (w) => w.EventTarget?.prototype.addEventListener],
  ["setTimeout", (w) => w.setTimeout], ["setInterval", (w) => w.setInterval],
  ["requestAnimationFrame", (w) => w.requestAnimationFrame],
  ["console.log", (w) => w.console?.log], ["console.error", (w) => w.console?.error],
  ["history.pushState", (w) => w.History?.prototype.pushState],
  ["requestFullscreen", (w) => w.Element?.prototype.requestFullscreen],
  ["exitFullscreen", (w) => w.Document?.prototype.exitFullscreen],
  ["wakeLock.request", (w) => w.WakeLock?.prototype.request],
  ["getUserMedia", (w) => w.MediaDevices?.prototype.getUserMedia],
  ["getDisplayMedia", (w) => w.MediaDevices?.prototype.getDisplayMedia],
  ["Function.toString", (w) => w.Function.prototype.toString],
  ["Date.now", (w) => w.Date.now], ["performance.now", (w) => w.Performance?.prototype.now],
];

function patchedIn(win, isNative) {
  const out = [];
  for (const [name, get] of PATCHABLE) {
    let fn;
    try { fn = get(win); } catch { continue; }
    if (typeof fn === "function" && !isNative(fn)) out.push(name);
  }
  return out;
}

// Elements in play.html besides ours (see play.html).
const ours = (el) => ["iframe#player", "div#pair", "div#message"].includes(`${el.localName}#${el.id}`)
  || (el.localName === "script" && el.getAttribute("src") === "/static/play.js");

function tagOf(el) {
  let s = el.localName;
  if (el.id) s += `#${el.id}`;
  const src = el.getAttribute?.("src") || (el.localName === "link" ? el.getAttribute("href") : "");
  if (src) s += `[src=${cut(src, 80)}]`;
  else if (el.classList?.length) s += `.${[...el.classList].slice(0, 3).join(".")}`;
  return s;
}

function addedElements(doc, origin) {
  const out = [];
  const add = (s) => { if (out.length < MAX && !out.includes(s)) out.push(s); };
  for (const el of doc.body?.children || []) {
    if ("hostProbe" in (el.dataset || {}) || ours(el)) continue;
    add(tagOf(el));
  }
  for (const el of doc.head?.children || []) {
    if (!["meta", "link", "title", "style"].includes(el.localName)) add(`head > ${tagOf(el)}`);
  }
  for (const el of doc.documentElement?.children || []) {
    if (el.localName !== "head" && el.localName !== "body") add(`html > ${tagOf(el)}`);
  }
  // Scripts and frames from anywhere else, in any part of the page.
  for (const el of doc.querySelectorAll("script[src], iframe[src], link[rel=stylesheet][href]")) {
    try {
      const u = new URL(el.src || el.href, doc.baseURI);
      if (u.origin !== origin && u.protocol !== "about:") add(`${el.localName} from ${cut(u.origin + u.pathname, 100)}`);
    } catch { /* bad URL */ }
  }
  // An element with a shadow root nobody here made (an overlay's usual shape).
  for (const el of doc.querySelectorAll("*")) {
    if (el.shadowRoot && !el.localName.includes("-")) add(`${tagOf(el)} with a shadow root`);
  }
  return out;
}

// User agent tokens beyond the usual browser ones (an app often adds its
// name and version).
const UA_STANDARD = /^(Mozilla|AppleWebKit|KHTML|like|Gecko|Chrome|Chromium|HeadlessChrome|Safari|Version|Mobile|Edg|EdgA|EdgiOS|Firefox|FxiOS|CriOS|OPR|SamsungBrowser|Linux|Android|Windows|NT|Win64|x64|X11|Macintosh|Intel|Mac|OS|X|CrOS|iPhone|iPad|CPU|U|wv|rv|Build|K|aarch64|x86_64|armv7l|arm64|Ubuntu|Fedora)$/i;

export function uaTokens(ua) {
  const out = [];
  const outside = String(ua).replace(/\([^)]*\)/g, " ");
  for (const tok of outside.split(/\s+/).filter(Boolean)) {
    const name = tok.split("/")[0];
    if (!UA_STANDARD.test(name) && !/^[\d._]+$/.test(name)) out.push(tok);
  }
  for (const group of String(ua).match(/\(([^)]*)\)/g) || []) {
    for (const part of group.slice(1, -1).split(/;\s*/)) if (VENDOR_RE.test(part)) out.push(part.trim());
  }
  return out.slice(0, 20).map((t) => cut(t, 80));
}

let baseOnce = null;

/**
 * Probe the window (and the player's frame, if same-origin) for anything a
 * plain browser tab wouldn't have. Returns a small JSON-able report.
 */
export function probeHost({ win = globalThis, frame = null } = {}) {
  baseOnce ??= blankFrame();
  const base = baseOnce;
  const isNative = base?.isNative || nativeCheck(win);
  const report = { baseline: !!base };

  const bridges = [];
  for (const [label, test] of BRIDGES) {
    let hit;
    try { hit = test(win); } catch { hit = null; }
    if (hit) bridges.push({ name: label, keys: typeof hit === "object" || typeof hit === "function" ? keysOf(hit) : [] });
  }
  report.bridges = bridges;
  report.globals = globalsOf(win, base, isNative);

  // window.external, navigator, document: extra members beyond a blank page's.
  const extra = (o, baseSet) => {
    if (!baseSet) return [];
    return keysOf(o).filter((k) => !baseSet.has(k)).slice(0, MAX);
  };
  report.external = extra(win.external, base?.external);
  report.navigator = base ? ownNames(win.navigator).filter((k) => !base.nav.has(k)).slice(0, MAX) : [];
  report.document = base ? ownNames(win.document).filter((k) => !base.doc.has(k)).slice(0, MAX) : [];
  report.chrome = extra(win.chrome, base?.chrome);
  report.patched = patchedIn(win, isNative);
  report.elements = addedElements(win.document, win.location.origin);
  report.ua_tokens = uaTokens(win.navigator.userAgent);

  // The player's own frame: something injecting into every frame lands
  // here as well, and a frame is where an app reaching for "the content"
  // would look.
  try {
    const fw = frame?.contentWindow;
    if (fw && fw.document) {
      report.frame = {
        globals: globalsOf(fw, base, isNative),
        patched: patchedIn(fw, isNative),
      };
    }
  } catch { /* cross-origin or not loaded */ }

  const vendor = [...report.globals, ...(report.frame?.globals || [])].some((g) => VENDOR_RE.test(g.name) || (g.keys || []).some((k) => VENDOR_RE.test(k)))
    || report.ua_tokens.some((t) => VENDOR_RE.test(t)) || report.elements.some((e) => VENDOR_RE.test(e));
  const msgs = webviewMessagesSeen();
  if (msgs.length) report.webview_messages = msgs;
  report.vendor_hint = vendor;
  report.clean = !bridges.length && !report.globals.length && !report.external.length && !report.navigator.length
    && !report.document.length && !report.chrome.length && !report.patched.length && !report.elements.length
    && !report.ua_tokens.length && !(report.frame?.globals.length || report.frame?.patched.length) && !msgs.length;
  return report;
}

// ---------------------------------------------------------------- WebView2

// In a Windows app built on WebView2, chrome.webview is the bridge to the
// app: postMessage to it, "message" events from it, and hostObjects, the
// objects the app shared with AddHostObjectToScript. WebView2 has no way to
// list those, so we ask for likely names (and any given in the page URL as
// ?host_objects=a,b) and see which ones the app answers for. Each ask is
// async and given up after a few seconds; nothing is called on the objects
// besides reading a few identity properties, and never through the sync
// proxies (they block the page). We never post to the app.

const HOST_OBJECT_NAMES = [
  "fwi", "FWI", "Fwi", "fwiPlayer", "FwiPlayer", "FWIPlayer", "fwiHost", "FWIHost", "fwiBridge", "FwiBridge",
  "fourWinds", "FourWinds", "poppulo", "Poppulo", "harmony", "Harmony", "interactive", "Interactive",
  "player", "Player", "playerApi", "PlayerApi", "PlayerHost", "PlayerBridge", "contentPlayer", "ContentPlayer",
  "ContentPlayerHost", "signage", "Signage", "display", "Display", "screen", "Screen", "device", "Device",
  "host", "Host", "hostObject", "HostObject", "bridge", "Bridge", "jsBridge", "JsBridge", "webBridge", "WebBridge",
  "app", "App", "application", "Application", "api", "Api", "API", "native", "Native", "interop", "Interop",
  "external", "External", "scriptInterface", "ScriptInterface", "dotnet", "DotNet", "shell", "Shell",
  "kiosk", "Kiosk", "channel", "Channel", "bound", "boundObject", "sample", "Sample",
  "settings", "Settings", "config", "Config", "storage", "Storage", "variables", "Variables",
  "events", "Events", "analytics", "Analytics", "data", "Data", "media", "Media", "log", "Log", "logger", "Logger",
];
// Properties read from an object the app answers for, to put a name on it.
const IDENTITY_PROPS = ["Name", "name", "Version", "version", "ProductName", "productName", "AppName",
  "DeviceId", "deviceId", "PlayerId", "playerId", "SerialNumber", "serialNumber", "MachineName"];

const NAME_RE = /^[A-Za-z_$][\w$]{0,63}$/;
const webviewMessages = [];
let webviewWatched = false;

function summarize(v, depth = 0) {
  if (v == null || typeof v === "number" || typeof v === "boolean") return v;
  if (typeof v === "string") return cut(v, 300);
  if (typeof v !== "object" || depth > 2) return `(${typeof v})`;
  if (Array.isArray(v)) return v.slice(0, 10).map((x) => summarize(x, depth + 1));
  const out = {};
  for (const k of Object.keys(v).slice(0, 20)) out[k] = summarize(v[k], depth + 1);
  return out;
}

/** Keep the first messages the app sends the page (they often name it). */
export function watchWebView(win = globalThis) {
  const wv = win.chrome?.webview;
  if (!wv || webviewWatched) return;
  webviewWatched = true;
  try {
    wv.addEventListener("message", (e) => {
      if (webviewMessages.length >= 10) return;
      let data;
      try { data = summarize(e.data); } catch { data = "(unreadable)"; }
      webviewMessages.push({ t: Date.now() / 1000, data, source: cut(e.source ?? "", 200),
        buffers: e.additionalObjects?.length || 0 });
    });
  } catch { /* not allowed */ }
}

function withTimeout(p, ms, cancel) {
  let timer;
  return Promise.race([p, new Promise((_, no) => { timer = setTimeout(() => { cancel?.(); no(new Error("timeout")); }, ms); })])
    .finally(() => clearTimeout(timer));
}

function errText(e) {
  return cut(e?.message || String(e), 160);
}

/**
 * What chrome.webview offers: its members, the host object options, which of
 * the likely host object names the app answers for, and the messages it has
 * sent. Resolves within about timeoutMs * 2.
 */
export async function probeWebView({ win = globalThis, names = [], timeoutMs = 3000 } = {}) {
  const wv = win.chrome?.webview;
  if (!wv) return null;
  watchWebView(win);
  const out = { members: [], options: null, objects: [], tried: 0, not_found_error: "" };
  try {
    for (const k of keysOf(wv)) {
      let type = "?";
      try { const d = Object.getOwnPropertyDescriptor(wv, k) || Object.getOwnPropertyDescriptor(Object.getPrototypeOf(wv), k); type = d && "value" in d ? typeof d.value : "accessor"; } catch { /* skip */ }
      out.members.push(`${k}: ${type}`);
    }
  } catch { /* skip */ }
  const ho = wv.hostObjects;
  if (!ho) return out;
  try {
    const opts = ho.options;
    if (opts) {
      out.options = {};
      for (const k of ["forceLocalProperties", "log", "shouldSerializeDates", "defaultSyncProxy", "forceAsyncMethodMatches",
        "ignoreMemberNotFoundError", "shouldPassTypedArraysAsArrays"]) {
        try {
          const v = opts[k];
          out.options[k] = typeof v === "function" ? "(function)" : Array.isArray(v) ? v.map((x) => cut(String(x), 60)).slice(0, 30)
            : v instanceof RegExp ? String(v) : summarize(v);
        } catch { /* skip */ }
      }
    }
  } catch { /* skip */ }

  const all = [...new Set([...names.filter((n) => NAME_RE.test(n)), ...HOST_OBJECT_NAMES])].slice(0, 160);
  out.tried = all.length;
  const cancel = (p) => () => { try { ho.cancelPromise?.(p); } catch { /* best effort */ } };
  const errors = new Map();
  await Promise.all(all.map(async (name) => {
    let p;
    try {
      p = Promise.resolve(ho[name]);
      const obj = await withTimeout(p, timeoutMs, cancel(p));
      if (obj == null) return;
      const found = { name, props: {} };
      await Promise.all(IDENTITY_PROPS.map(async (prop) => {
        let q;
        try {
          q = obj.getHostProperty ? obj.getHostProperty(prop) : obj[prop];
          const v = await withTimeout(Promise.resolve(q), timeoutMs, cancel(q));
          if (v != null && typeof v !== "object" && typeof v !== "function") found.props[prop] = cut(String(v), 120);
        } catch { /* no such member */ }
      }));
      out.objects.push(found);
    } catch (e) {
      const t = errText(e);
      errors.set(t, (errors.get(t) || 0) + 1);
    }
  }));
  // The usual "not found" answer (the most common error), and any others:
  // an odd error for one name can mean the object is there but refused.
  const sorted = [...errors.entries()].sort((a, b) => b[1] - a[1]);
  out.not_found_error = sorted[0]?.[0] || "";
  if (sorted.length > 1) out.other_errors = sorted.slice(1, 10).map(([e, n]) => `${e} (${n})`);
  out.objects.sort((a, b) => a.name.localeCompare(b.name));
  return out;
}

export function webviewMessagesSeen() {
  return webviewMessages.slice();
}

// ---------------------------------------------------------------- where the page is

/** The page's full address, how it was reached and what it sits inside. */
export function pageContext({ win = globalThis, frame = null, loaded = "" } = {}) {
  const loc = win.location;
  const out = {
    url: loc.href,
    loaded_url: loaded && loaded !== loc.href ? loaded : undefined,
    referrer: win.document.referrer || "",
    framed: false,
    history_length: win.history?.length ?? null,
    opener: false,
  };
  try { out.framed = win.top !== win; } catch { out.framed = true; }
  try { out.opener = !!win.opener; } catch { out.opener = true; }
  if (loc.ancestorOrigins?.length) out.ancestor_origins = [...loc.ancestorOrigins];
  if (out.framed) {
    for (const [k, w] of [["parent_url", win.parent], ["top_url", win.top]]) {
      try { out[k] = w.location.href; } catch { out[k] = "(another origin, not readable)"; }
    }
  }
  try { if (frame?.contentWindow) out.player_url = frame.contentWindow.location.href; } catch { /* cross-origin */ }
  try {
    const nav = win.performance?.getEntriesByType?.("navigation")?.[0];
    if (nav) out.navigation = nav.type;
  } catch { /* skip */ }
  return out;
}
