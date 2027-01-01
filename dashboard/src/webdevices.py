"""Software players: the signage player running in any web browser.

A software device is a row the admin adds by hand (an ID, typed or from a
CSV), not a machine that enrolls itself. The public page /play?id=<id>
(static/play.html) runs the real player (/static/player/) in a full-window
frame; the service worker (sw.js) answers the player's /content.json,
/packages/... and /status/... from what the page's check-ins return, and
keeps it, so a software player rides out network loss like a hardware one.
The page remembers its ID in a cookie, so /play alone opens the same device
after a browser restart.

/play with no ID (and no cookie) shows a QR code: scanning it opens
#/software/enroll/<code> in the dashboard, where the admin picks or creates
the device, and the page then moves itself to /play?id=<id>.

  admin:  /api/webdevices, /api/webdevices/{id}, .../reload, .../perf,
          /api/webdevices/bulk, /api/webpair, /api/webpair/{code}
  public: /web/checkin, /web/pair, /web/pair/{code}

Several browsers can open the same ID (a video wall, a TV in each room
showing one program): each page is a *session*, with its own ID that the
browser keeps in localStorage (or ?session=<name> in the URL), and checks in
as that session. Sessions (sk SESSION#<sid>) keep their own browser details,
clock, frame-rate graphs (sk SPERF#<sid>#...) and refresh number, so the
dashboard lists every browser on its own row. The device (program,
parameters, layout) is shared. A session not seen for SESSION_KEEP is
dropped (DynamoDB TTL).

  admin:  .../sessions/{sid} (PATCH name, DELETE), .../sessions/{sid}/reload

The ID is the device's only credential: anyone with it can show that
device's program and report as it. Software players can't run commands, so
that's all it gives away.

Imported at the bottom of app.py, so it can use app's route() and helpers.
"""

import hashlib
import re
import secrets
import time

import common as c
import validate
from app import (HttpError, ONLINE_GRACE, POLL, POLL_FAST, browser_urls, check_params, perf_response,
                 resolve_content, resp, route, store_perf)

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
NAME_MAX = 100
# Display settings a browser can do: the layout (and arch geometry), and
# how the page sits in the window: a fixed resolution scaled to fit, a
# rotation, a CSS zoom.
DISPLAY_KEYS = {"layout", "mode", "rotation", "scale", *(f"arch_{k}" for k in validate.ARCH_REGIONS)}
WATCH_SECS = 90
STATUS_MAX = 100_000
PAIR_TTL = 30 * 60
# Pairing codes: no 0/O, 1/I/L, so they can be read off a screen and typed.
PAIR_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
PAIR_RE = re.compile(rf"^[{PAIR_ALPHABET}]{{8}}$")
IMPORT_MAX = 2000
SESSION_RE = ID_RE
SESSION_KEEP = 7 * 86400
SESSIONS_MAX = 50   # per device; a new one past this replaces the longest unseen


def pk_of(wid):
    return f"WEBDEV#{wid}"


def check_id(wid):
    if not isinstance(wid, str) or not ID_RE.match(wid):
        raise HttpError(400, f"bad device ID {wid!r}: letters, digits, dot, dash and underscore, "
                             "starting with a letter or digit, up to 64 characters")
    return wid


def web_item(wid):
    item = c.get(pk_of(wid)) if isinstance(wid, str) and ID_RE.match(wid) else None
    if not item:
        raise HttpError(404, "no such software device")
    return item


def check_display(d):
    if not isinstance(d, dict):
        raise HttpError(400, "display must be an object")
    d = {k: v for k, v in d.items() if v is not None and v != ""}
    extra = set(d) - DISPLAY_KEYS
    if extra:
        raise HttpError(400, "invalid display settings", {"errors": [f"unknown setting display.{k}" for k in sorted(extra)]})
    clean, errs = validate.settings({"display": d})
    if isinstance(d.get("mode"), str) and "@" in d["mode"]:
        errs.append("display.mode: a browser can't pick a refresh rate; use WIDTHxHEIGHT")
    if errs:
        raise HttpError(400, "invalid display settings", {"errors": errs})
    return clean.get("display", {})


def check_name(name):
    if not isinstance(name, str):
        raise HttpError(400, "name must be text")
    return name.strip()[:NAME_MAX]


def check_program(pid):
    pid = pid or ""
    if pid and not c.get(f"PROGRAM#{pid}"):
        raise HttpError(400, "no such program")
    return pid


def session_summary(st, fps):
    return {
        "browser": st.get("browser", ""),
        "os": st.get("os", ""),
        "screen": st.get("screen") or {},
        "viewport": st.get("viewport") or {},
        "render": st.get("render") or {},
        "fps": float(fps) if fps is not None else None,
        "visible": st.get("visible"),
        "started": st.get("started"),
    }


def session_view(s, item, full=False):
    """One browser showing the device. Its reload target is the device's
    refresh number plus its own (refreshing one session bumps only its own)."""
    st = c.loads(s.get("status"), {})
    last = int(s.get("last_seen", 0))
    target = int(item.get("reload_rev", 0)) + int(s.get("reload_rev", 0))
    v = {
        "id": s["session"],
        "name": s.get("name") or "",
        "named": bool(s.get("named")),
        "first_seen": int(s.get("first_seen", 0)),
        "last_seen": last,
        "online": c.now() - last <= ONLINE_GRACE,
        "ip": s.get("ip", ""),
        "clock_offset": float(s.get("clock_offset", 0)),
        "content_rev": s.get("content_rev", ""),
        "reload_rev": target,
        "reloaded_rev": int(s.get("reloaded_rev", 0)),
        "summary": session_summary(st, s.get("fps")),
    }
    v["refreshing"] = v["online"] and v["reloaded_rev"] < target
    if full:
        v["status"] = st
    return v


def sessions_of(wid):
    return live_sessions(c.query(pk_of(wid), "SESSION#"))


def live_sessions(items):
    # DynamoDB can take a day or two to delete what's past its ttl.
    return [s for s in items if int(s.get("ttl", 0)) > c.now()]


def web_view(item, full=False, sessions=None):
    """The device, with each browser showing it under "sessions" (most
    recently seen first). The device-level status fields are the most
    recently seen session's, so a one-browser device reads as before."""
    if sessions is None:
        sessions = sessions_of(item["id"])
    sess = sorted((session_view(s, item, full) for s in sessions), key=lambda x: (-x["last_seen"], x["id"]))
    top = sess[0] if sess else None
    st = c.loads(item.get("status"), {}) if not top else top.get("status", {})
    last = top["last_seen"] if top else int(item.get("last_seen", 0))
    rev = int(item.get("reload_rev", 0))
    online = [x for x in sess if x["online"]]
    v = {
        "id": item["id"],
        "name": item.get("name") or item["id"],
        "label": item.get("name") or "",
        "program_id": item.get("program_id", ""),
        "notes": item.get("notes", ""),
        "params": c.loads(item.get("params"), {}),
        "display": c.loads(item.get("display"), {}),
        "created": int(item.get("created", 0)),
        "last_seen": last,
        "online": bool(online) if sess else c.now() - last <= ONLINE_GRACE,
        "ip": top["ip"] if top else item.get("ip", ""),
        "clock_offset": top["clock_offset"] if top else float(item.get("clock_offset", 0)),
        "content_rev": top["content_rev"] if top else item.get("content_rev", ""),
        "reload_rev": rev,
        # The device's refresh has reached every browser showing it (online
        # ones; ones that come back reload then).
        "reloaded_rev": (min(x["reloaded_rev"] - (x["reload_rev"] - rev) for x in (online or sess))
                         if sess else int(item.get("reloaded_rev", 0))),
        "summary": top["summary"] if top else session_summary(st, item.get("fps")),
        "sessions": sess,
        "online_sessions": len(online),
    }
    v["refreshing"] = any(x["refreshing"] for x in sess)
    if full:
        v["status"] = st
    else:
        for x in sess:
            x.pop("status", None)
    return v


def new_fields(wid, name="", program_id="", notes=""):
    return {"pk": pk_of(wid), "sk": "META", "kind": "webdevice", "id": wid, "name": name,
            "program_id": program_id, "notes": notes, "params": "{}", "display": "{}",
            "created": c.now(), "reload_rev": 0}


# ------------------------------------------------------------------ admin

@route("GET", "/api/webdevices")
def list_web(req):
    sess = {}
    for s in live_sessions(c.by_kind("websession")):
        sess.setdefault(s.get("device_id"), []).append(s)
    devs = sorted((web_view(i, sessions=sess.get(i["id"], [])) for i in c.by_kind("webdevice")),
                  key=lambda d: (d["name"].lower(), d["id"]))
    return resp(200, {"devices": devs, "server_time": time.time()})


@route("POST", "/api/webdevices")
def create_web(req):
    """One device ({id, name, program_id, notes}), or many ({devices: [...]},
    from a CSV): rows whose ID exists update that device's name, program
    and notes where the row gives them. Nothing is saved if any row is bad."""
    body = req.json()
    if isinstance(body.get("devices"), list):
        return import_web(body["devices"])
    wid = check_id(body.get("id"))
    if c.get(pk_of(wid)):
        raise HttpError(409, f"a software device with ID {wid} already exists")
    item = new_fields(wid, check_name(body.get("name") or ""), check_program(body.get("program_id")),
                      str(body.get("notes") or "")[:2000])
    c.put(item)
    return resp(200, web_view(item, full=True))


def import_web(rows):
    if not 1 <= len(rows) <= IMPORT_MAX:
        raise HttpError(400, f"import 1 to {IMPORT_MAX} devices at a time")
    progs = [c.loads(i["data"]) for i in c.by_kind("program")]
    by_id = {p["id"]: p["id"] for p in progs}
    by_name = {p["name"].strip().lower(): p["id"] for p in progs}
    errs, plan, seen = [], [], set()
    for n, r in enumerate(rows, 1):
        where = f"row {r.get('row', n)}" if isinstance(r, dict) else f"row {n}"
        if not isinstance(r, dict):
            errs.append(f"{where}: must be an object")
            continue
        wid = str(r.get("id") or "").strip()
        if not ID_RE.match(wid):
            errs.append(f"{where}: bad ID {wid!r} (letters, digits, . - _, up to 64)")
            continue
        if wid in seen:
            errs.append(f"{where}: ID {wid} is in the file twice")
            continue
        seen.add(wid)
        fields = {}
        if str(r.get("name") or "").strip():
            fields["name"] = check_name(str(r["name"]))
        prog = str(r.get("program") or r.get("program_id") or "").strip()
        if prog:
            pid = by_id.get(prog) or by_name.get(prog.lower())
            if not pid:
                errs.append(f"{where}: no program named {prog!r}")
                continue
            fields["program_id"] = pid
        if str(r.get("notes") or "").strip():
            fields["notes"] = str(r["notes"]).strip()[:2000]
        plan.append((wid, fields))
    if errs:
        raise HttpError(400, "nothing was imported", {"errors": errs[:50]})
    created, updated = [], []
    for wid, fields in plan:
        if c.get(pk_of(wid)):
            if fields:
                c.update(pk_of(wid), "META", fields)
            updated.append(wid)
        else:
            c.put({**new_fields(wid), **fields})
            created.append(wid)
    return resp(200, {"created": created, "updated": updated})


@route("GET", "/api/webdevices/{wid}")
def get_web(req, wid):
    item = web_item(wid)
    # Someone is looking: have the page check in more often.
    item = c.update(item["pk"], "META", {"watch_until": c.now() + WATCH_SECS})
    return resp(200, web_view(item, full=True))


@route("PATCH", "/api/webdevices/{wid}")
def patch_web(req, wid):
    item = web_item(wid)
    body = req.json()
    ch = {}
    if "name" in body:
        ch["name"] = check_name(body["name"] or "")
    if "program_id" in body:
        ch["program_id"] = check_program(body["program_id"])
    if "notes" in body:
        ch["notes"] = str(body["notes"] or "")[:2000]
    if "params" in body:
        ch["params"] = c.dumps(check_params(body["params"]))
    if "display" in body:
        ch["display"] = c.dumps(check_display(body["display"]))
    if ch:
        item = c.update(item["pk"], "META", ch)
    return resp(200, web_view(item, full=True))


def wipe(item):
    for x in c.query(item["pk"]):
        c.delete(x["pk"], x["sk"])


@route("DELETE", "/api/webdevices/{wid}")
def delete_web(req, wid):
    wipe(web_item(wid))
    return resp(200, {"ok": True})


@route("POST", "/api/webdevices/{wid}/reload")
def reload_web(req, wid):
    """Reload the page at its next check-in (within 3 s while its page is open here)."""
    item = web_item(wid)
    item = c.update(item["pk"], "META", {"reload_rev": int(item.get("reload_rev", 0)) + 1,
                                         "watch_until": c.now() + WATCH_SECS})
    return resp(200, web_view(item, full=True))


@route("POST", "/api/webdevices/bulk")
def bulk_web(req):
    body = req.json()
    ids = body.get("ids") or []
    if not isinstance(ids, list):
        raise HttpError(400, "ids must be a list")
    items = [web_item(w) for w in ids]
    pid = check_program(body["program_id"]) if "program_id" in body else None
    for item in items:
        if body.get("delete"):
            wipe(item)
            continue
        ch = {}
        if pid is not None:
            ch["program_id"] = pid
        if body.get("reload"):
            ch["reload_rev"] = int(item.get("reload_rev", 0)) + 1
        if ch:
            c.update(item["pk"], "META", ch)
    return resp(200, {"ok": True, "count": len(items)})


@route("GET", "/api/webdevices/{wid}/perf")
def web_perf(req, wid):
    """?session=<sid>: that browser's samples; without it the most recently
    seen session's (or, for a page from before sessions, the device's)."""
    item = web_item(wid)
    sid = req.query.get("session") or ""
    if not sid:
        sess = sorted(sessions_of(wid), key=lambda s: -int(s.get("last_seen", 0)))
        if not sess:
            return perf_response(item["pk"], req)
        sid = sess[0]["session"]
    return perf_response(item["pk"], req, prefix=sperf_prefix(session_item(wid, sid)["session"]))


def sperf_prefix(sid):
    return f"SPERF#{sid}#"


def session_item(wid, sid):
    s = c.get(pk_of(wid), f"SESSION#{sid}") if isinstance(sid, str) and SESSION_RE.match(sid) else None
    if not s or int(s.get("ttl", 0)) <= c.now():
        raise HttpError(404, "no such session")
    return s


@route("PATCH", "/api/webdevices/{wid}/sessions/{sid}")
def patch_session(req, wid, sid):
    """Name one browser ("left of the stage"), so it's told apart in the list."""
    item = web_item(wid)
    s = session_item(wid, sid)
    body = req.json()
    if "name" in body:
        s = c.update(s["pk"], s["sk"], {"name": check_name(body["name"] or "")})
    return resp(200, session_view(s, item, full=True))


@route("DELETE", "/api/webdevices/{wid}/sessions/{sid}")
def delete_session(req, wid, sid):
    """Forget a browser (one that's gone for good). If it's still open it
    comes back as a new row at its next check-in."""
    web_item(wid)
    s = session_item(wid, sid)
    for x in c.query(s["pk"], sperf_prefix(sid)):
        c.delete(x["pk"], x["sk"])
    c.delete(s["pk"], s["sk"])
    return resp(200, {"ok": True})


@route("POST", "/api/webdevices/{wid}/sessions/{sid}/reload")
def reload_session(req, wid, sid):
    """Reload just this browser's page at its next check-in."""
    item = web_item(wid)
    s = session_item(wid, sid)
    s = c.update(s["pk"], s["sk"], {"reload_rev": int(s.get("reload_rev", 0)) + 1})
    item = c.update(item["pk"], "META", {"watch_until": c.now() + WATCH_SECS})
    return resp(200, session_view(s, item, full=True))


# ------------------------------------------------------------------ pairing (QR enrollment)

def pair_item(code):
    item = c.get(f"WEBPAIR#{code}") if isinstance(code, str) and PAIR_RE.match(code) else None
    if not item or int(item.get("created", 0)) < c.now() - PAIR_TTL:
        raise HttpError(404, "that code has expired; the screen shows a new one")
    return item


def pair_view(item):
    return {"code": item["code"], "created": int(item["created"]), "expires": int(item["created"]) + PAIR_TTL,
            "env": c.loads(item.get("env"), {}), "asked_id": item.get("asked_id", ""),
            "device_id": item.get("device_id", ""), "ip": item.get("ip", "")}


@route("POST", "/web/pair", auth=None)
def start_pair(req):
    """A screen with no ID asks for a code to show as a QR code."""
    body = req.json()
    code = "".join(secrets.choice(PAIR_ALPHABET) for _ in range(8))
    env = body.get("env") if isinstance(body.get("env"), dict) else {}
    asked = body.get("id") if isinstance(body.get("id"), str) and ID_RE.match(body.get("id") or "") else ""
    sid = body.get("session") if isinstance(body.get("session"), str) and SESSION_RE.match(body["session"]) else ""
    item = {"pk": f"WEBPAIR#{code}", "sk": "META", "kind": "webpair", "code": code, "created": c.now(),
            "created_at": str(time.time()), "session": sid,
            "env": c.dumps(env)[:20000], "asked_id": asked, "ip": req.ip, "ttl": c.now() + PAIR_TTL + 3600}
    c.put(item)
    return resp(200, {"code": code, "expires": item["created"] + PAIR_TTL, "poll": 3})


@route("GET", "/web/pair/{code}", auth=None)
def poll_pair(req, code):
    item = pair_item(code)
    return resp(200, {"device_id": item.get("device_id", "")})


def screen_keys(item):
    """What tells one waiting screen from another. Its browser session; and,
    for a screen that asked for an ID, that ID with its address and browser,
    since some players forget their storage (so their session) at each reload."""
    keys = []
    if item.get("session"):
        keys.append(("session", item["session"]))
    if item.get("asked_id"):
        env = c.loads(item.get("env"), {})
        keys.append(("asked", item["asked_id"], item.get("ip", ""), env.get("browser"), env.get("os"),
                     c.dumps(env.get("screen"))))
    return keys


@route("GET", "/api/webpair")
def list_pairs(req):
    """Screens waiting to be enrolled, newest first: each screen's latest code
    only (a page gets a new one whenever it reloads). A screen whose ID has
    been added since isn't listed: it opens that device by itself. Codes left
    out of the list still work until they expire."""
    live = [i for i in c.by_kind("webpair") if int(i.get("created", 0)) >= c.now() - PAIR_TTL]
    live.sort(key=lambda i: -float(i.get("created_at") or i["created"]))
    added = {i["id"] for i in c.by_kind("webdevice")}
    seen, out = set(), []
    for i in live:
        keys = screen_keys(i)
        old = any(k in seen for k in keys)
        seen.update(keys)
        if not old and not i.get("device_id") and i.get("asked_id") not in added:
            out.append(pair_view(i))
    return resp(200, {"pairs": out})


@route("GET", "/api/webpair/{code}")
def get_pair(req, code):
    return resp(200, pair_view(pair_item(code.upper())))


@route("POST", "/api/webpair/{code}")
def finish_pair(req, code):
    """Send the waiting screen to a device: an existing one ({device_id}) or a
    new one ({device_id, create: true, name, program_id})."""
    item = pair_item(code.upper())
    body = req.json()
    wid = check_id(body.get("device_id"))
    if body.get("create"):
        if c.get(pk_of(wid)):
            raise HttpError(409, f"a software device with ID {wid} already exists; pick it from the list instead")
        c.put(new_fields(wid, check_name(body.get("name") or ""), check_program(body.get("program_id"))))
    else:
        web_item(wid)
    c.update(item["pk"], "META", {"device_id": wid})
    return resp(200, {"device_id": wid})


# ------------------------------------------------------------------ the page's check-in

@route("POST", "/web/checkin", auth=None)
def web_checkin(req):
    body = req.json()
    wid = body.get("id")
    item = c.get(pk_of(wid)) if isinstance(wid, str) and ID_RE.match(wid) else None
    if not item:
        raise HttpError(404, "this device ID isn't set up on the dashboard", {"unknown": True})
    if body.get("probe"):
        return resp(200, {"ok": True})   # an enrolling page asking whether its ID exists yet
    pk = item["pk"]
    now = time.time()
    sid = body.get("session")
    named = bool(body.get("session_named"))
    if sid is None or sid == "":
        # A page from before sessions: one per address and browser.
        ua = req.headers.get("user-agent", "")
        sid = "legacy-" + hashlib.sha256(f"{req.ip}|{ua}".encode()).hexdigest()[:10]
        named = False
    elif not isinstance(sid, str) or not SESSION_RE.match(sid):
        raise HttpError(400, "bad session ID: letters, digits, dot, dash and underscore, up to 64 characters")
    sk = f"SESSION#{sid}"
    sess = c.get(pk, sk)
    ch = {"last_seen": int(now), "ip": req.ip, "ttl": int(now) + SESSION_KEEP}
    if not sess or int(sess.get("ttl", 0)) <= int(now):
        sess = {"pk": pk, "sk": sk, "kind": "websession", "device_id": item["id"], "session": sid,
                "first_seen": int(now), "named": named, "reload_rev": 0, "ttl": int(now) + SESSION_KEEP}
        others = [x for x in sessions_of(item["id"]) if x["sk"] != sk]
        for old in sorted(others, key=lambda x: int(x.get("last_seen", 0)))[:max(0, len(others) - SESSIONS_MAX + 1)]:
            c.delete(old["pk"], old["sk"])
        # Its reload number starts where the page is (a page that was told to
        # reload before this session existed doesn't reload again).
        if validate.is_int(body.get("reload_rev")):
            sess["reload_rev"] = max(0, body["reload_rev"] - int(item.get("reload_rev", 0)))
        c.put(sess)
    env = body.get("env")
    if isinstance(env, dict):
        data = c.dumps(env)
        if len(data) <= STATUS_MAX:
            ch["status"] = data
    if isinstance(body.get("time"), (int, float)) and not isinstance(body.get("time"), bool):
        ch["clock_offset"] = str(round(body["time"] - now, 3))
    if isinstance(body.get("content_rev"), str):
        ch["content_rev"] = body["content_rev"][:64]
    if validate.is_int(body.get("reload_rev")):
        ch["reloaded_rev"] = body["reload_rev"]
    perf = body.get("perf")
    ack = store_perf(pk, perf, prefix=sperf_prefix(sid))
    if ack is not None and isinstance(perf, list):
        last = max((p for p in perf if isinstance(p, dict) and isinstance(p.get("fps"), (int, float))),
                   key=lambda p: p.get("t", 0), default=None)
        if last:
            ch["fps"] = str(round(float(last["fps"]), 1))
    sess = c.update(pk, sk, ch)
    out = {
        "server_time": time.time(),
        "id": item["id"],
        "name": item.get("name") or item["id"],
        "display": c.loads(item.get("display"), {}),
        "session": sid,
        "reload_rev": int(item.get("reload_rev", 0)) + int(sess.get("reload_rev", 0)),
        "poll_interval": POLL_FAST if int(item.get("watch_until", 0)) > now else POLL,
    }
    if ack is not None:
        out["perf_ack"] = ack
    content = resolve_content(item)
    rev = c.sha256(c.dumps(content))[:16]
    out["content_rev"] = rev
    if body.get("content_rev") != rev:
        content["rev"] = rev
        out["content"] = browser_urls(content)
    return resp(200, out)
