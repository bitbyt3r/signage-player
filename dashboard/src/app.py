"""HTTP API for the signage dashboard (API Gateway HTTP API, payload v2).

  /, /static/*, /sw.js     the dashboard web app
  /api/login               admin password -> session token
  /api/...                 admin API (Authorization: Bearer <token>)
  /device/enroll           device enrollment (shared enroll token)
  /device/checkin          device check-in (Authorization: Device <id>:<token>)
  /gateway/checkin         Pearl gateway check-in (pearls.py)
  /play, /web/...          software players in a browser (webdevices.py)
"""

import base64
import io
import json
import mimetypes
import os
import re
import time
import traceback
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Attr, Key

import common as c
import tomlw
import validate

STATIC = Path(os.path.abspath(os.path.dirname(__file__))) / "static"
WS_URL = os.environ.get("WS_URL", "")
ENROLL_TOKEN = os.environ.get("ENROLL_TOKEN", "")
GITHUB_REPO = os.environ.get("GITHUB_REPO", "")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
MIRROR_FUNCTION = os.environ.get("MIRROR_FUNCTION", "")
# Live view: WebRTC goes straight between the browser and the device. STUN
# finds a direct path through most NATs; a TURN relay (optional) covers the
# rest. ICE_SERVERS is a JSON list in RTCIceServer form; TURN_KEY_ID and
# TURN_KEY_TOKEN fetch short-lived Cloudflare TURN credentials per stream.
ICE_SERVERS = os.environ.get("ICE_SERVERS", "").strip()
TURN_KEY_ID = os.environ.get("TURN_KEY_ID", "").strip()
TURN_KEY_TOKEN = os.environ.get("TURN_KEY_TOKEN", "").strip()
DEFAULT_ICE = [{"urls": ["stun:stun.cloudflare.com:3478", "stun:stun.l.google.com:19302"]}]
STREAM_QUALITY = ("native", "1080", "720")

POLL = 15          # normal check-in interval, seconds (a control socket wakes it sooner)
POLL_FAST = 3      # while someone has the device open in the dashboard
ONLINE_GRACE = 60  # last check-in within this many seconds = online
SESSION_TTL = 12 * 3600
CMD_TTL = 7 * 86400
SHOT_TTL = 14 * 86400
PERF_TTL = 3 * 3600
COMMANDS = {"reboot", "restart-player", "screenshot", "os-update", "resync", "profile", "fetch-file",
            "bios-read", "bios-set"}
# BIOS setting names and values go into the BIOS's "name,value,password;" WMI
# strings, so no commas, semicolons or newlines.
BIOS_TEXT_RE = re.compile(r"^[^,;\r\n\0]{1,512}$")
SECRET_ARGS = ("upload_url", "token", "ice_servers", "password")
PROFILE_RE = re.compile(r"^profile-[A-Za-z0-9._-]{1,100}\.json\.gz$")


class HttpError(Exception):
    def __init__(self, status, message, extra=None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra or {}


def resp(status, body=None, headers=None, raw=None, b64=False):
    h = {"cache-control": "no-store"}
    if raw is None:
        h["content-type"] = "application/json"
        raw = json.dumps(body if body is not None else {})
    h.update(headers or {})
    return {"statusCode": status, "headers": h, "body": raw, "isBase64Encoded": b64}


# ------------------------------------------------------------------ routing

ROUTES = []


def route(method, pattern, auth="admin"):
    rx = re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", pattern) + "$")

    def deco(fn):
        ROUTES.append((method, rx, auth, fn))
        return fn
    return deco


class Req:
    def __init__(self, event):
        self.event = event
        http = event.get("requestContext", {}).get("http", {})
        self.method = http.get("method", "GET")
        self.path = event.get("rawPath", "/")
        self.ip = http.get("sourceIp", "")
        self.headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
        self.query = event.get("queryStringParameters") or {}
        body = event.get("body") or ""
        if event.get("isBase64Encoded"):
            body = base64.b64decode(body).decode()
        self.raw = body
        self.domain = event.get("requestContext", {}).get("domainName", "")
        self.device = None

    def json(self):
        if not self.raw:
            return {}
        try:
            return json.loads(self.raw)
        except ValueError:
            raise HttpError(400, "body is not valid JSON")

    @property
    def base_url(self):
        host = self.headers.get("x-forwarded-host") or self.headers.get("host") or self.domain
        proto = self.headers.get("x-forwarded-proto", "https")
        return f"{proto}://{host}"


def handler(event, context=None):
    req = Req(event)
    try:
        if req.method == "GET" and not req.path.startswith(("/api/", "/device/", "/gateway/", "/web/")):
            return static(req.path)
        for method, rx, auth, fn in ROUTES:
            m = rx.match(req.path)
            if m and method == req.method:
                if auth == "admin":
                    authz = req.headers.get("authorization", "")
                    if not authz.startswith("Bearer ") or not c.verify(authz[7:], "admin"):
                        raise HttpError(401, "log in again")
                elif auth == "packages":   # the dashboard, or an upload token (scripts)
                    authz = req.headers.get("authorization", "")
                    if not authz.startswith("Bearer ") or not (c.verify(authz[7:], "admin") or api_token(authz[7:])):
                        raise HttpError(401, "log in again, or check the upload token")
                elif auth == "device":
                    req.device = device_auth(req)
                return fn(req, **m.groupdict())
        raise HttpError(404, f"no route for {req.method} {req.path}")
    except HttpError as e:
        return resp(e.status, {"error": e.message, **e.extra})
    except Exception:
        traceback.print_exc()
        return resp(500, {"error": "internal error, see the function logs"})


def static(path):
    if path in ("", "/"):
        path = "/index.html"
    elif path in ("/play", "/play/"):
        path = "/play.html"   # a software player (webdevices.py)
    name = path.lstrip("/")
    if name.startswith("static/"):
        name = name[7:]
    # Normalise without resolving symlinks: static/player is a link to the
    # image's player (the files are real copies in the deployed function).
    f = Path(os.path.normpath(STATIC / name))
    if STATIC not in f.parents or not f.is_file():
        f = STATIC / "index.html"  # client-side routes
    ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
    if f.suffix in (".js", ".mjs"):
        ctype = "text/javascript"
    headers = {"content-type": ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""),
               "cache-control": "no-cache"}
    if f.name == "sw.js":
        headers["service-worker-allowed"] = "/"
    return resp(200, raw=f.read_text(), headers=headers)


# ------------------------------------------------------------------ admin auth

@route("POST", "/api/login", auth=None)
def login(req):
    body = req.json()
    if not c.check_password(body.get("password")):
        time.sleep(1)
        raise HttpError(401, "wrong password")
    return resp(200, {"token": c.sign({"k": "admin"}, SESSION_TTL), "expires_in": SESSION_TTL})


# Upload tokens let scripts (scripts/signage-upload) list, upload and activate
# packages, and nothing else. Only a hash is stored; the token is shown once.
TOKEN_PREFIX = "sgu_"


def api_token(tok):
    if not tok.startswith(TOKEN_PREFIX) or len(tok) > 100:
        return None
    h = c.sha256(tok)
    item = c.get(f"APITOKEN#{h}")
    if not item:
        return None
    if int(item.get("used", 0)) < c.now() - 300:   # last used, to the nearest few minutes
        c.update(item["pk"], "META", {"used": c.now()})
    return item


def token_view(item):
    d = c.loads(item["data"])
    return {"id": item["pk"].split("#", 1)[1][:12], "name": d["name"], "created": d["created"],
            "used": int(item.get("used", 0)) or None}


@route("GET", "/api/tokens")
def list_tokens(req):
    toks = sorted((token_view(i) for i in c.by_kind("apitoken")), key=lambda t: t["created"])
    return resp(200, {"tokens": toks})


@route("POST", "/api/tokens")
def create_token(req):
    name = str(req.json().get("name") or "").strip()[:60]
    if not name:
        raise HttpError(400, "give the token a name, such as who or what will use it")
    tok = TOKEN_PREFIX + c.secrets.token_urlsafe(32)
    item = {"pk": f"APITOKEN#{c.sha256(tok)}", "sk": "META", "kind": "apitoken",
            "data": c.dumps({"name": name, "created": c.now()})}
    c.put(item)
    return resp(200, {**token_view(item), "token": tok})


@route("DELETE", "/api/tokens/{tid}")
def delete_token(req, tid):
    for i in c.by_kind("apitoken"):
        if i["pk"].split("#", 1)[1][:12] == tid:
            c.delete(i["pk"])
            return resp(200, {"ok": True})
    raise HttpError(404, "no such token")


@route("GET", "/api/info")
def info(req):
    return resp(200, {
        "ws_url": WS_URL,
        "github_repo": GITHUB_REPO,
        "dashboard_url": req.base_url,
        "enroll_token_set": bool(ENROLL_TOKEN),
        "server_time": time.time(),
    })


# ------------------------------------------------------------------ devices (admin)

def device_item(did):
    item = c.get(f"DEVICE#{did}")
    if not item:
        raise HttpError(404, "no such device")
    return item


def device_view(item, full=False):
    status = c.loads(item.get("status"), {})
    settings = c.loads(item.get("settings"), {})
    last = int(item.get("last_seen", 0))
    v = {
        "id": item["id"],
        "name": settings.get("device", {}).get("name") or status.get("hostname") or item.get("hostname") or item["id"],
        "hostname": status.get("hostname") or item.get("hostname", ""),
        "mac": item.get("mac", ""),
        "program_id": item.get("program_id", ""),
        "notes": item.get("notes", ""),
        "last_seen": last,
        "online": c.now() - last <= ONLINE_GRACE,
        # Holding a control socket: commands and changes reach it at once.
        "instant": bool(item.get("ctl_conn")),
        "ip": item.get("ip", ""),
        "clock_offset": float(item.get("clock_offset", 0)),
        "os_version": status.get("os_version", ""),
        "settings": settings,
        "params": c.loads(item.get("params"), {}),
        "settings_rev": int(item.get("settings_rev", 0)),
        "applied_settings_rev": int(item.get("applied_settings_rev", 0)),
        "content_rev": item.get("content_rev", ""),
        "created": int(item.get("created", 0)),
        "summary": {
            "addresses": status.get("addresses", []),
            "network": status.get("network", {}),
            "ntp": status.get("ntp", {}),
            "player": status.get("player", ""),
            "display": status.get("display", {}),
            "uptime": status.get("uptime", 0),
            "content": status.get("content", {}),
            "errors": status.get("errors", []),
            "update": status.get("update"),
            "hardware": status.get("hardware") or {},
        },
    }
    if full:
        v["status"] = status
        bios = c.get(item["pk"], "BIOS")
        v["bios"] = c.loads(bios["data"]) if bios else None
    return v


@route("GET", "/api/devices")
def list_devices(req):
    items = c.by_kind("device")
    devices = [device_view(i) for i in items]
    devices.sort(key=lambda d: d["name"])
    return resp(200, {"devices": devices, "server_time": time.time()})


@route("GET", "/api/devices/{did}")
def get_device(req, did):
    item = device_item(did)
    # Someone is looking: have the device poll fast so commands land quickly.
    c.update(item["pk"], "META", {"watch_until": c.now() + 90})
    v = device_view(item, full=True)
    cmds = c.query(item["pk"], "CMD#", forward=False, limit=30)
    v["commands"] = [public_command(c.loads(x["data"])) for x in cmds]
    return resp(200, v)


@route("PATCH", "/api/devices/{did}")
def patch_device(req, did):
    item = device_item(did)
    body = req.json()
    changes = {}
    if "settings" in body:
        status = c.loads(item.get("status"), {})
        base_disp = ((status.get("config") or {}).get("base") or {}).get("display") or {}
        clean, errs = validate.settings(resolve_saved_wifi(body["settings"] or {}), base_disp)
        if errs:
            raise HttpError(400, "invalid settings", {"errors": errs})
        if clean != c.loads(item.get("settings"), {}):
            changes["settings"] = c.dumps(clean)
            changes["settings_rev"] = int(item.get("settings_rev", 0)) + 1
    if "program_id" in body:
        pid = body["program_id"] or ""
        if pid and not c.get(f"PROGRAM#{pid}"):
            raise HttpError(400, "no such program")
        changes["program_id"] = pid
    if "notes" in body:
        changes["notes"] = str(body["notes"])[:2000]
    if "params" in body:
        changes["params"] = c.dumps(check_params(body["params"]))
    if changes:
        item = c.update(item["pk"], "META", changes)
        if changes.keys() - {"notes"}:
            ring(item)
    return resp(200, device_view(item, full=True))


@route("POST", "/api/devices/bulk")
def bulk_devices(req):
    """Assign a program or queue a command on several devices at once."""
    body = req.json()
    ids = body.get("ids") or []
    out = []
    for did in ids:
        item = device_item(did)
        if "program_id" in body:
            pid = body["program_id"] or ""
            if pid and not c.get(f"PROGRAM#{pid}"):
                raise HttpError(400, "no such program")
            item = c.update(item["pk"], "META", {"program_id": pid})
        if body.get("command"):
            args = check_command(body["command"], body.get("args") or {})
            out.append(queue_command(did, body["command"], args, notify=False))
        ring(item)
    return resp(200, {"ok": True, "commands": out})


@route("DELETE", "/api/devices/{did}")
def delete_device(req, did):
    item = device_item(did)
    for x in c.query(item["pk"]):
        c.delete(x["pk"], x["sk"])
    return resp(200, {"ok": True})


def queue_command(did, ctype, args=None, ttl=3600, notify=True):
    if ctype not in COMMANDS and ctype not in ("terminal", "stream"):
        raise HttpError(400, f"unknown command {ctype}")
    cid = f"{c.now_ms()}-{c.new_id(3)}"
    cmd = {"id": cid, "type": ctype, "args": args or {}, "state": "pending",
           "created": c.now(), "expires": c.now() + ttl}
    c.put({"pk": f"DEVICE#{did}", "sk": f"CMD#{cid}", "data": c.dumps(cmd), "ttl": c.now() + CMD_TTL})
    if notify:
        ring(c.get(f"DEVICE#{did}"))
    return public_command(cmd)


def public_command(cmd):
    """A command as the browser sees it: no secrets (a BIOS password waiting
    for the device, say)."""
    return {**cmd, "args": {k: v for k, v in (cmd.get("args") or {}).items() if k not in SECRET_ARGS}}


# ------------------------------------------------------------------ control sockets
# A device holding a control socket (see ws.py) is told to check in now
# whenever something changes for it, instead of waiting for its next poll.
# Best effort: if the socket is gone the device still gets it by polling.

_ws_api = None


def ws_api():
    global _ws_api
    if _ws_api is None:
        from botocore.config import Config
        _ws_api = boto3.client("apigatewaymanagementapi", endpoint_url="https://" + WS_URL.split("://", 1)[-1],
                               config=Config(connect_timeout=2, read_timeout=2, retries={"max_attempts": 1}))
    return _ws_api


def ring(*items):
    """Wake these devices (DEVICE items) so they check in at once."""
    for item in items:
        conn = (item or {}).get("ctl_conn")
        if not conn or not WS_URL:
            continue
        try:
            ws_api().post_to_connection(ConnectionId=conn, Data=b'{"t":"wake"}')
        except Exception as e:
            if type(e).__name__ == "GoneException":
                c.forget_control(item["pk"], conn)
            else:
                print(f"waking {item['id']} failed: {type(e).__name__}: {e}")


def ring_where(pred):
    """Wake every connected device the predicate picks."""
    ring(*[i for i in c.by_kind("device") if i.get("ctl_conn") and pred(i)])


def check_command(ctype, args):
    """Validate and clean a command's arguments (single device or bulk)."""
    if not isinstance(args, dict):
        raise HttpError(400, "args must be an object")
    if ctype == "os-update":
        if args.get("version") and validate.slug(args["version"], "version"):
            raise HttpError(400, "bad version")
        return {"version": args["version"]} if args.get("version") else {}
    if ctype == "profile":
        secs = args.get("seconds", 20)
        if not validate.is_int(secs) or not 5 <= secs <= 120:
            raise HttpError(400, "profile length must be 5 to 120 seconds")
        return {"seconds": secs}
    if ctype == "fetch-file":
        if not isinstance(args.get("name"), str) or not PROFILE_RE.match(args["name"]):
            raise HttpError(400, "only profiles (profile-*.json.gz) can be downloaded")
        return {"name": args["name"]}
    if ctype == "bios-set":
        changes = args.get("changes")
        if not isinstance(changes, dict) or not 1 <= len(changes) <= 100:
            raise HttpError(400, "changes must map 1 to 100 BIOS setting names to values")
        for k, v in changes.items():
            if not BIOS_TEXT_RE.match(k) or k.startswith(".") or "/" in k or len(k) > 128:
                raise HttpError(400, f"bad BIOS setting name {k!r}")
            if not isinstance(v, str) or not BIOS_TEXT_RE.match(v):
                raise HttpError(400, f"{k}: values can't be empty or contain , ; or newlines")
        out = {"changes": changes, "reboot": bool(args.get("reboot"))}
        pw = args.get("password") or ""
        if pw:
            if not isinstance(pw, str) or len(pw) > 64 or not BIOS_TEXT_RE.match(pw):
                raise HttpError(400, "the BIOS password can't contain , ; or newlines (64 characters at most)")
            out["password"] = pw
        return out
    if ctype in COMMANDS:
        return {}
    return args


@route("POST", "/api/devices/{did}/commands")
def post_command(req, did):
    device_item(did)
    body = req.json()
    ctype = body.get("type")
    return resp(200, queue_command(did, ctype, check_command(ctype, body.get("args") or {})))


def cid_of(item):
    return item["sk"][4:]


@route("GET", "/api/devices/{did}/commands/{cid}/file")
def command_file(req, did, cid):
    """A short-lived link to a file a profile or fetch-file command uploaded."""
    item = device_item(did)
    x = c.get(item["pk"], f"CMD#{cid}")
    cmd = c.loads(x["data"]) if x else None
    if not cmd or cmd["type"] not in ("profile", "fetch-file") or cmd["state"] != "done" or not cmd["args"].get("key"):
        raise HttpError(404, "no file for that command")
    name = cmd.get("file") or cmd["args"].get("name") or f"profile-{did}-{cid}.json.gz"
    url = c.s3().generate_presigned_url("get_object", Params={
        "Bucket": c.BUCKET, "Key": cmd["args"]["key"],
        "ResponseContentDisposition": f'attachment; filename="{name}"'}, ExpiresIn=600)
    return resp(200, {"url": url, "name": name})


@route("POST", "/api/devices/{did}/terminal")
def open_terminal(req, did):
    item = device_item(did)
    if not WS_URL:
        raise HttpError(500, "WS_URL is not configured")
    sid = c.new_id(12)
    secret = c.new_id(24)
    c.put({"pk": f"TERM#{sid}", "sk": "META", "device_id": did, "device_secret": c.sha256(secret),
           "created": c.now(), "ttl": c.now() + 86400})
    queue_command(did, "terminal", {"session": sid, "token": secret, "ws_url": WS_URL}, ttl=180)
    c.update(item["pk"], "META", {"watch_until": c.now() + 180})
    token = c.sign({"k": "term", "sid": sid}, 600)
    return resp(200, {"session": sid, "ws_url": WS_URL, "token": token})


def ice_servers():
    servers = DEFAULT_ICE
    if ICE_SERVERS:
        try:
            servers = json.loads(ICE_SERVERS)
            assert isinstance(servers, list)
        except (ValueError, AssertionError):
            print("ICE_SERVERS isn't a JSON list; using the default STUN servers")
            servers = DEFAULT_ICE
    if TURN_KEY_ID and TURN_KEY_TOKEN:
        try:
            req = urllib.request.Request(
                f"https://rtc.live.cloudflare.com/v1/turn/keys/{urllib.parse.quote(TURN_KEY_ID)}/credentials/generate-ice-servers",
                data=json.dumps({"ttl": 86400}).encode(), method="POST",
                headers={"Authorization": f"Bearer {TURN_KEY_TOKEN}", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as r:
                got = json.loads(r.read()).get("iceServers") or []
            servers = list(servers) + (got if isinstance(got, list) else [got])
        except Exception as e:
            print(f"Cloudflare TURN credentials failed: {type(e).__name__}: {e}")
    return servers


@route("POST", "/api/devices/{did}/stream")
def open_stream(req, did):
    """Live view: like the terminal, a relay session the device joins when
    it gets the command; the relay then only carries the WebRTC offer and
    answer, and the video goes directly from the device to the browser."""
    item = device_item(did)
    if not WS_URL:
        raise HttpError(500, "WS_URL is not configured")
    body = req.json()
    quality = body.get("quality") or "native"
    if quality not in STREAM_QUALITY:
        raise HttpError(400, f"quality must be one of {', '.join(STREAM_QUALITY)}")
    output = str(body.get("output") or "")
    if output and not re.match(r"^[A-Za-z0-9._-]{1,32}$", output):
        raise HttpError(400, "bad output name")
    bitrate = body.get("bitrate") or 0
    if not validate.is_int(bitrate) or not (bitrate == 0 or 500_000 <= bitrate <= 50_000_000):
        raise HttpError(400, "bitrate must be 0 (automatic) or 0.5 to 50 Mb/s")
    servers = ice_servers()
    sid = c.new_id(12)
    secret = c.new_id(24)
    c.put({"pk": f"TERM#{sid}", "sk": "META", "device_id": did, "device_secret": c.sha256(secret),
           "created": c.now(), "ttl": c.now() + 86400})
    queue_command(did, "stream", {"session": sid, "token": secret, "ws_url": WS_URL, "ice_servers": servers,
                                  "quality": quality, "output": output, "bitrate": bitrate,
                                  "control": bool(body.get("control", True))}, ttl=180)
    c.update(item["pk"], "META", {"watch_until": c.now() + 180})
    token = c.sign({"k": "term", "sid": sid}, 600)
    return resp(200, {"session": sid, "ws_url": WS_URL, "token": token, "ice_servers": servers})


@route("GET", "/api/devices/{did}/screenshots")
def list_screenshots(req, did):
    device_item(did)
    shots = c.query(f"DEVICE#{did}", "SHOT#", forward=False, limit=24)
    out = []
    for s in shots:
        out.append({
            "taken": int(s["taken"]),
            "url": c.s3().generate_presigned_url(
                "get_object", Params={"Bucket": c.BUCKET, "Key": s["key"]}, ExpiresIn=3600),
        })
    return resp(200, {"screenshots": out})


# ------------------------------------------------------------------ devices (device side)

def device_auth(req):
    authz = req.headers.get("authorization", "")
    if not authz.startswith("Device "):
        raise HttpError(401, "missing device credentials")
    try:
        did, token = authz[7:].split(":", 1)
    except ValueError:
        raise HttpError(401, "bad device credentials")
    item = c.get(f"DEVICE#{did}")
    if not item or not c.verify_equal(item.get("token_hash", ""), c.sha256(token)):
        raise HttpError(401, "unknown device, enroll again")
    return item


@route("POST", "/device/enroll", auth=None)
def enroll(req):
    body = req.json()
    if not ENROLL_TOKEN or not c.verify_equal(c.sha256(body.get("enroll_token") or ""), c.sha256(ENROLL_TOKEN)):
        time.sleep(1)
        raise HttpError(403, "wrong enroll token")
    mac = re.sub(r"[^0-9a-f]", "", str(body.get("mac", "")).lower())
    did = mac if len(mac) == 12 else c.new_id(6)
    token = c.new_id(32)
    pk = f"DEVICE#{did}"
    fields = {
        "kind": "device", "id": did, "token_hash": c.sha256(token),
        "hostname": str(body.get("hostname", ""))[:64], "mac": str(body.get("mac", ""))[:32],
        "machine_id": str(body.get("machine_id", ""))[:64], "enrolled": c.now(), "ip": req.ip,
    }
    if not c.get(pk):
        fields.update({"created": c.now(), "settings": "{}", "settings_rev": 0, "program_id": ""})
    # Re-enrolling (e.g. after a reinstall) keeps the settings and program.
    c.update(pk, "META", fields)
    return resp(200, {"device_id": did, "token": token})


def package_refs(layer):
    """A layer's graphics and the transition packages it uses (the layer's
    and its items'), each a dict with package and version."""
    trs = [layer.get("transition")] + [it.get("transition") for it in layer["items"]]
    return layer["items"] + [t for t in trs if t and t.get("package") and t.get("kind", "package") == "package"]


def resolve_content(item, program=None):
    """What a device plays. program: an unsaved program to use instead of the
    device's assigned one (the program editor's preview)."""
    pid = item.get("program_id") or ""
    content = {"program": None, "layers": [], "packages": [], "warnings": []}
    if program is not None:
        p = program
    else:
        if not pid:
            return content
        prog = c.get(f"PROGRAM#{pid}")
        if not prog:
            content["warnings"].append("assigned program no longer exists")
            return content
        p = c.loads(prog["data"])
    content["program"] = {"id": pid, "name": p["name"]}
    params = c.loads(item.get("params"), {})   # per-device graphic parameters, by package
    pkgs, vers, need = {}, {}, {}

    def find(pkg_id, pinned):
        """(version, its record) of a package, or None with a warning."""
        if pkg_id not in pkgs:
            meta = c.get(f"PKG#{pkg_id}")
            pkgs[pkg_id] = c.loads(meta["data"]) if meta else None
        meta = pkgs[pkg_id]
        if not meta:
            content["warnings"].append(f"package {pkg_id} is not uploaded")
            return None
        version = pinned or meta.get("active_version")
        key = (pkg_id, version)
        if key not in vers:
            v = c.get(f"PKG#{pkg_id}", f"VER#{version}")
            vers[key] = c.loads(v["data"]) if v else None
        ver = vers[key]
        if not ver:
            content["warnings"].append(f"{pkg_id} {version} is not uploaded")
            return None
        need[key] = ver
        return version, ver

    def resolve_transition(tr):
        """A transition for content.json: a package one gets its version, main
        and manifest; None if its package isn't uploaded (with a warning)."""
        if not tr:
            return None
        if tr.get("kind", "package") != "package":
            return dict(tr)
        found = find(tr["package"], tr.get("version"))
        if not found:
            return None
        version, ver = found
        return {"kind": "package", "package": tr["package"], "version": version, "main": ver.get("main", ""),
                "manifest": ver.get("manifest_file", ""), "data": tr.get("data") or {}}

    for layer in p["layers"]:
        items = []
        for it in layer["items"]:
            pkg_id = it["package"]
            found = find(pkg_id, it.get("version"))
            if not found:
                continue
            version, ver = found
            out = {k: v for k, v in it.items() if k != "version"}
            if params.get(pkg_id):
                out["data"] = {**(it.get("data") or {}), **params[pkg_id]}
            out.update({"package": pkg_id, "version": version, "main": ver.get("main", ""),
                        "manifest": ver.get("manifest_file", "")})
            out.pop("transition", None)
            tr = resolve_transition(it.get("transition"))
            if tr:
                out["transition"] = tr
            items.append(out)
        out_layer = {"name": layer["name"], "layer": layer["layer"], "items": items}
        tr = resolve_transition(layer.get("transition"))
        if tr:
            out_layer["transition"] = tr
        content["layers"].append(out_layer)
    for (pkg_id, version), ver in sorted(need.items()):
        content["packages"].append({"id": pkg_id, "version": version, "sha256": ver["sha256"],
                                    "size": ver["size"], "root": ver.get("root", "")})
    return content


@route("POST", "/device/checkin", auth="device")
def checkin(req):
    item = req.device
    did = item["id"]
    pk = item["pk"]
    body = req.json()
    status = body.get("status") or {}
    now = time.time()
    changes = {"last_seen": int(now), "ip": req.ip}
    if status:
        changes["status"] = c.dumps(status)[:300000]
    if isinstance(body.get("time"), (int, float)):
        changes["clock_offset"] = str(round(body["time"] - now, 3))
    if "settings_rev" in body:
        changes["applied_settings_rev"] = int(body.get("settings_rev") or 0)
    if body.get("content_rev"):
        changes["content_rev"] = str(body["content_rev"])[:64]

    # Results of commands the device ran since the last check-in.
    for r in body.get("results") or []:
        cid = str(r.get("id", ""))
        x = c.get(pk, f"CMD#{cid}")
        if not x:
            continue
        cmd = c.loads(x["data"])
        cmd.update(state="done" if r.get("ok") else "failed", done=c.now(),
                   output=str(r.get("output", ""))[-8000:])
        if cmd["type"] in ("profile", "fetch-file") and r.get("ok") and isinstance(r.get("file"), str) \
                and PROFILE_RE.match(r["file"]):
            cmd["file"] = r["file"]
        c.update(pk, f"CMD#{cid}", {"data": c.dumps(cmd)})
        if cmd["type"] == "screenshot" and r.get("ok") and cmd["args"].get("key"):
            c.put({"pk": pk, "sk": f"SHOT#{c.now_ms()}", "key": cmd["args"]["key"],
                   "taken": c.now(), "ttl": c.now() + SHOT_TTL})

    # Commands waiting for the device.
    commands = []
    for x in c.query(pk, "CMD#"):
        cmd = c.loads(x["data"])
        if cmd["state"] != "pending":
            continue
        if cmd["expires"] < c.now():
            cmd["state"] = "expired"
            cmd["args"] = {k: v for k, v in cmd["args"].items() if k not in SECRET_ARGS}
        else:
            if cmd["type"] == "screenshot":
                key = f"screenshots/{did}/{c.now_ms()}.png"
                cmd["args"]["key"] = key
                cmd["args"]["upload_url"] = c.s3().generate_presigned_url(
                    "put_object", Params={"Bucket": c.BUCKET, "Key": key, "ContentType": "image/png"},
                    ExpiresIn=900)
            if cmd["type"] in ("profile", "fetch-file"):
                key = f"files/{did}/{cid_of(x)}.json.gz"
                cmd["args"]["key"] = key
                cmd["args"]["upload_url"] = c.s3().generate_presigned_url(
                    "put_object", Params={"Bucket": c.BUCKET, "Key": key, "ContentType": "application/gzip"},
                    ExpiresIn=3600)
            cmd["state"] = "sent"
            cmd["sent"] = c.now()
            commands.append({k: cmd[k] for k in ("id", "type", "args")})
            cmd["args"] = {k: v for k, v in cmd["args"].items() if k not in SECRET_ARGS}
        c.update(pk, x["sk"], {"data": c.dumps(cmd)})

    perf_ack = store_perf(pk, body.get("perf"))

    # The device's BIOS settings, sent when they change (see the agent's
    # bios_read). Kept in their own item: with the status they could pass
    # DynamoDB's 400 KB item limit.
    bios = body.get("bios")
    if isinstance(bios, dict) and isinstance(bios.get("hash"), str) and len(bios["hash"]) <= 64:
        data = c.dumps(bios)
        if len(data) <= 300000:
            c.put({"pk": pk, "sk": "BIOS", "data": data, "at": c.now()})
            changes["bios_hash"] = bios["hash"]

    item = c.update(pk, "META", changes)
    out = {
        "server_time": time.time(),
        "poll_interval": POLL_FAST if int(item.get("watch_until", 0)) > now else POLL,
        "commands": commands,
        "ws_url": WS_URL,
        "settings_rev": int(item.get("settings_rev", 0)),
        "bios_hash": item.get("bios_hash", ""),
    }
    if perf_ack:
        out["perf_ack"] = perf_ack
    if int(body.get("settings_rev", -1)) != out["settings_rev"]:
        out["settings"] = c.loads(item.get("settings"), {})

    content = resolve_content(item)
    rev = c.sha256(c.dumps(content))[:16]
    out["content_rev"] = rev
    if body.get("content_rev") != rev:
        content["rev"] = rev
        for p in content["packages"]:
            p["url"] = c.s3().generate_presigned_url(
                "get_object", Params={"Bucket": c.BUCKET, "Key": f"packages/{p['id']}/{p['version']}.zip"},
                ExpiresIn=3600)
        out["content"] = content
    return resp(200, out)


def check_params(params):
    """Per-device graphic parameters: {package id: {parameter: value}}. They
    replace the program's values for every item of that package."""
    if not isinstance(params, dict):
        raise HttpError(400, "params must be an object")
    out = {}
    for pkg, vals in params.items():
        if not isinstance(pkg, str) or not validate.SLUG_RE.match(pkg):
            raise HttpError(400, f"params: bad package id {pkg!r}")
        if not isinstance(vals, dict):
            raise HttpError(400, f"params.{pkg} must be an object")
        if vals:
            out[pkg] = vals
    if len(c.dumps(out)) > 64000:
        raise HttpError(400, "params are too large")
    return out


# ------------------------------------------------------------------ performance samples
# The agent sends 10-second samples (CPU, memory, temperatures, frame timings
# and the graphics on screen) with its check-ins; each batch is one item that
# expires after PERF_TTL. The device page graphs the last hour.

PERF_NUM = {"cpu", "cpu_max_core", "load1", "mem_used_mb", "mem_total_mb", "ff_rss_mb", "temp_cpu", "temp_gpu",
            "gpu_busy", "fps", "frame_p50", "frame_p95", "frame_p99", "frame_max", "long_frames",
            # Software players (webdevices.py): what a browser can measure about itself.
            "js_heap_mb", "js_heap_limit_mb", "long_task_pct", "long_tasks"}
ACTIVE_KEYS = {"layer", "layer_name", "package", "version", "label", "from", "to"}


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e12 else None


def clean_sample(x):
    if not isinstance(x, dict) or _num(x.get("t")) is None:
        return None
    out = {"t": float(x["t"])}
    for k in PERF_NUM:
        if _num(x.get(k)) is not None:
            out[k] = x[k]
    if isinstance(x.get("layout"), str):
        out["layout"] = x["layout"][:16]
    act = []
    for a in (x.get("active") or [])[:32] if isinstance(x.get("active"), list) else []:
        if isinstance(a, dict):
            act.append({k: (v if _num(v) is not None else str(v)[:80]) for k, v in a.items()
                        if k in ACTIVE_KEYS and v is not None})
    if act:
        out["active"] = act
    return out


def store_perf(pk, perf, prefix="PERF#"):
    """Store a batch of samples (items sk=<prefix><ms>); returns the newest t
    to acknowledge (or None)."""
    if not isinstance(perf, list) or not perf:
        return None
    samples = sorted((s for s in (clean_sample(x) for x in perf[:200]) if s), key=lambda s: s["t"])
    if not samples:
        return None
    keep = [x for x in samples if x["t"] > time.time() - PERF_TTL]   # older ones would expire at once
    if keep:
        c.put({"pk": pk, "sk": f"{prefix}{int(keep[0]['t'] * 1000):014d}", "data": c.dumps(keep),
               "ttl": c.now() + PERF_TTL})
    return samples[-1]["t"]


@route("GET", "/api/devices/{did}/perf")
def device_perf(req, did):
    return perf_response(device_item(did)["pk"], req)


def perf_response(pk, req, prefix="PERF#"):
    """The last ?minutes= (default 60, at most 180) of a device's samples."""
    try:
        minutes = max(1, min(180, int(req.query.get("minutes", 60))))
    except ValueError:
        minutes = 60
    since = time.time() - minutes * 60
    # A batch can start up to its own length before `since`; look back a little further.
    lo = f"{prefix}{int((since - 1800) * 1000):014d}"
    kw = {"KeyConditionExpression": Key("pk").eq(pk) & Key("sk").between(lo, f"{prefix}~"), "ConsistentRead": True}
    samples = []
    while True:
        r = c.table().query(**kw)
        for it in r["Items"]:
            samples += [x for x in c.loads(it["data"]) if x["t"] >= since]
        if "LastEvaluatedKey" not in r:
            break
        kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]
    samples.sort(key=lambda x: x["t"])
    return resp(200, {"samples": samples, "since": since, "now": time.time()})


# ------------------------------------------------------------------ program preview
# The program editor plays its unsaved program in the real player (served at
# /static/player/) inside an iframe. The browser's service worker answers the
# player's /content.json, /packages/... and /status/... requests, the way
# signage-web does on a device; this resolves the content exactly as a device
# check-in would (optionally with a real device's parameters and layout).

def span_outputs(disp, connected):
    """[display] span as the player's /status/outputs.json: the outputs side
    by side, left to right, each at its current mode (1920x1080 if unknown),
    rotated and scaled like the device does."""
    modes = {o.get("name"): o.get("current") or "" for o in connected}
    rot = disp.get("rotation") or 0
    scale = float(disp.get("scale") or 1) or 1
    out, x = [], 0
    for name in disp["span"]:
        m = re.match(r"^(\d+)x(\d+)", modes.get(name) or disp.get("mode") or "")
        w, hgt = (int(m[1]), int(m[2])) if m else (1920, 1080)
        if rot in (90, 270):
            w, hgt = hgt, w
        w, hgt = round(w / scale), round(hgt / scale)
        out.append({"name": name, "x": x, "y": 0, "width": w, "height": hgt})
        x += w
    return out


def browser_urls(content):
    """Content for the player in a browser (the preview, software players):
    graphics load from /packages/<id>/<version>/, which the service worker
    (sw.js) serves out of each package's zip, fetched from these links."""
    for layer in content["layers"]:
        for it in package_refs(layer):
            it["url"] = f"/packages/{urllib.parse.quote(it['package'])}/{urllib.parse.quote(it['version'])}/"
    for p in content["packages"]:
        p["url"] = c.s3().generate_presigned_url(
            "get_object", Params={"Bucket": c.BUCKET, "Key": f"packages/{p['id']}/{p['version']}.zip"}, ExpiresIn=3600)
    return content


@route("POST", "/api/preview")
def preview_content(req):
    body = req.json()
    draft = body.get("program") if isinstance(body.get("program"), dict) else {}
    # Drafts are often half filled in: leave out items that don't name a package yet.
    layers = [{**l, "items": [it for it in (l.get("items") or []) if isinstance(it, dict) and it.get("package")]}
              for l in (draft.get("layers") or []) if isinstance(l, dict)]
    clean, errs = validate.program({**draft, "name": (draft.get("name") or "").strip() or "Preview", "layers": layers})
    if errs:
        raise HttpError(400, "the program has problems", {"errors": errs})
    layout, params, device, outputs, geometry = "screen", {}, None, None, {}
    if body.get("device_id"):
        dev = device_item(str(body["device_id"]))
        params = c.loads(dev.get("params"), {})
        device = device_view(dev, full=True)
        base = (device["status"].get("config") or {}).get("base") or {}
        disp = {**(base.get("display") or {}), **device["settings"].get("display", {})}
        layout = disp.get("layout") or "screen"
        # The device's arch geometry (player/layouts.mjs resolveLayout).
        geometry = {k: v for k, v in disp.items() if k.startswith("arch_") or k in ("mode", "rotation", "scale")}
        if layout == "screen" and isinstance(disp.get("span"), list):
            outputs = span_outputs(disp, device["summary"]["display"].get("outputs") or [])
    if body.get("layout") in ("screen", "arch"):
        if body["layout"] != layout:
            outputs = None
        layout = body["layout"]
    content = resolve_content({"program_id": "preview", "params": c.dumps(params)},
                              program={**clean, "id": draft.get("id") or "preview"})
    content["rev"] = c.sha256(c.dumps(content))[:16]
    browser_urls(content)
    disp = (device or {}).get("summary", {}).get("display", {}) if device else {}
    return resp(200, {"content": content, "layout": layout, "outputs": outputs, "geometry": geometry,
                      "device": {"name": device["name"], "display": disp} if device else None})


# ------------------------------------------------------------------ programs

@route("GET", "/api/programs")
def list_programs(req):
    progs = []
    for i in c.by_kind("program"):
        progs.append(c.loads(i["data"]))
    progs.sort(key=lambda p: p["name"].lower())
    return resp(200, {"programs": progs})


@route("POST", "/api/programs")
def create_program(req):
    clean, errs = validate.program(req.json())
    if errs:
        raise HttpError(400, "invalid program", {"errors": errs})
    clean["id"] = c.new_id(5)
    clean["updated"] = c.now()
    c.put({"pk": f"PROGRAM#{clean['id']}", "sk": "META", "kind": "program", "data": c.dumps(clean)})
    return resp(200, clean)


@route("GET", "/api/programs/{pid}")
def get_program(req, pid):
    x = c.get(f"PROGRAM#{pid}")
    if not x:
        raise HttpError(404, "no such program")
    return resp(200, c.loads(x["data"]))


@route("PUT", "/api/programs/{pid}")
def put_program(req, pid):
    if not c.get(f"PROGRAM#{pid}"):
        raise HttpError(404, "no such program")
    clean, errs = validate.program(req.json())
    if errs:
        raise HttpError(400, "invalid program", {"errors": errs})
    clean["id"] = pid
    clean["updated"] = c.now()
    c.put({"pk": f"PROGRAM#{pid}", "sk": "META", "kind": "program", "data": c.dumps(clean)})
    ring_where(lambda i: i.get("program_id") == pid)
    return resp(200, clean)


@route("DELETE", "/api/programs/{pid}")
def delete_program(req, pid):
    users = [i["id"] for i in c.by_kind("device") + c.by_kind("webdevice") if i.get("program_id") == pid]
    if users:
        raise HttpError(409, f"still assigned to {len(users)} device(s)", {"devices": users})
    c.delete(f"PROGRAM#{pid}")
    return resp(200, {"ok": True})


# ------------------------------------------------------------------ OGraf packages

def package_views():
    out = []
    for i in c.by_kind("package"):
        meta = c.get(i["pk"])
        if not meta:
            continue
        p = c.loads(meta["data"])
        p["versions"] = sorted((c.loads(v["data"]) for v in c.query(i["pk"], "VER#")),
                               key=lambda v: v["uploaded"], reverse=True)
        out.append(p)
    out.sort(key=lambda p: p["id"])
    return out


@route("GET", "/api/packages", auth="packages")
def list_packages(req):
    return resp(200, {"packages": package_views()})


@route("POST", "/api/packages/upload", auth="packages")
def package_upload_url(req):
    key = f"uploads/{c.new_id(10)}.zip"
    url = c.s3().generate_presigned_url(
        "put_object", Params={"Bucket": c.BUCKET, "Key": key, "ContentType": "application/zip"},
        ExpiresIn=900)
    return resp(200, {"key": key, "url": url})


def read_package_zip(data):
    """Find the OGraf manifest in a zip; returns (manifest, manifest path, root prefix)."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise HttpError(400, "not a zip file")
    names = [n for n in z.namelist() if not n.endswith("/")]
    for n in names:
        if n.startswith("/") or ".." in n.split("/"):
            raise HttpError(400, f"unsafe path in zip: {n}")
    manifests = sorted((n for n in names if n.endswith(".ograf.json") and "__MACOSX" not in n),
                       key=lambda n: (n.count("/"), n))
    if not manifests:
        raise HttpError(400, "no *.ograf.json manifest in the zip")
    mpath = manifests[0]
    root = mpath.rsplit("/", 1)[0] + "/" if "/" in mpath else ""
    try:
        manifest = json.loads(z.read(mpath))
    except ValueError:
        raise HttpError(400, f"{mpath} is not valid JSON")
    if not isinstance(manifest, dict):
        raise HttpError(400, f"{mpath} must be a JSON object")
    main = manifest.get("main")
    if not isinstance(main, str) or root + main.lstrip("./") not in names:
        raise HttpError(400, f"manifest main {main!r} is not in the zip")
    return manifest, mpath[len(root):], root


def content_digest(data):
    """A hash of the files in a zip, so zipping the same files again (other
    timestamps, order or compression) counts as the same upload."""
    z = zipfile.ZipFile(io.BytesIO(data))
    files = sorted((i.filename, c.sha256(z.read(i))) for i in z.infolist()
                   if not i.is_dir() and "__MACOSX/" not in i.filename and not i.filename.rsplit("/", 1)[-1].startswith("._"))
    return c.sha256(c.dumps(files))


@route("POST", "/api/packages/import", auth="packages")
def package_import(req):
    body = req.json()
    key = body.get("key", "")
    if not re.fullmatch(r"uploads/[0-9a-f]{20}\.zip", key):
        raise HttpError(400, "bad upload key")
    try:
        data = c.s3().get_object(Bucket=c.BUCKET, Key=key)["Body"].read()
    except Exception:
        raise HttpError(400, "upload not found; try again")
    manifest, mfile, root = read_package_zip(data)
    pkg_id = str(body.get("id") or manifest.get("id") or "").strip()
    version = str(body.get("version") or manifest.get("version") or time.strftime("%Y%m%d.%H%M%S")).strip()
    for v, what in ((pkg_id, "package id"), (version, "version")):
        e = validate.slug(v, what)
        if e:
            raise HttpError(400, e + f" (got {v!r}); set it in the manifest or the upload form")
    digest = c.sha256(data)
    content = content_digest(data)
    existing = c.get(f"PKG#{pkg_id}", f"VER#{version}")
    if existing:
        old = c.loads(existing["data"])
        if old.get("content_sha256", old["sha256"]) == content or old["sha256"] == digest:
            c.s3().delete_object(Bucket=c.BUCKET, Key=key)
            meta = c.get(f"PKG#{pkg_id}")
            p = c.loads(meta["data"])
            if body.get("activate") and p.get("active_version") != version:
                p["active_version"] = version
                c.put({**meta, "data": c.dumps(p)})
                ring_where(lambda i: True)
            return resp(200, {"id": pkg_id, "version": version, "unchanged": True, "active_version": p["active_version"]})
        raise HttpError(409, f"{pkg_id} {version} already exists with different contents; bump the version")
    c.s3().copy_object(Bucket=c.BUCKET, Key=f"packages/{pkg_id}/{version}.zip",
                       CopySource={"Bucket": c.BUCKET, "Key": key})
    c.s3().delete_object(Bucket=c.BUCKET, Key=key)
    ver = {"version": version, "sha256": digest, "content_sha256": content, "size": len(data), "uploaded": c.now(),
           "main": manifest["main"].lstrip("./"), "manifest_file": mfile, "root": root,
           "name": manifest.get("name", ""), "description": manifest.get("description", ""),
           "schema": manifest.get("schema") if isinstance(manifest.get("schema"), dict) else None,
           # Items are stored as sorted JSON, so keep the manifest's parameter order for forms.
           # The schema as written (a string, so nested property order survives too).
           "schema_json": json.dumps(manifest["schema"]) if isinstance(manifest.get("schema"), dict) else "",
           "schema_order": list((manifest.get("schema") or {}).get("properties") or {})
           if isinstance(manifest.get("schema"), dict) and isinstance(manifest["schema"].get("properties"), dict) else [],
           "manifest": manifest}
    c.put({"pk": f"PKG#{pkg_id}", "sk": f"VER#{version}", "data": c.dumps(ver)})
    meta = c.get(f"PKG#{pkg_id}")
    p = c.loads(meta["data"]) if meta else {"id": pkg_id, "active_version": version, "created": c.now()}
    p["name"] = manifest.get("name") or p.get("name") or pkg_id
    p["description"] = manifest.get("description") or p.get("description", "")
    if body.get("activate"):
        p["active_version"] = version
    c.put({"pk": f"PKG#{pkg_id}", "sk": "META", "kind": "package", "data": c.dumps(p)})
    if body.get("activate"):
        ring_where(lambda i: True)
    return resp(200, {"id": pkg_id, "version": version, "active_version": p["active_version"]})


@route("PATCH", "/api/packages/{pkg}", auth="packages")
def package_patch(req, pkg):
    meta = c.get(f"PKG#{pkg}")
    if not meta:
        raise HttpError(404, "no such package")
    body = req.json()
    p = c.loads(meta["data"])
    if "active_version" in body:
        if not c.get(f"PKG#{pkg}", f"VER#{body['active_version']}"):
            raise HttpError(400, "no such version")
        p["active_version"] = body["active_version"]
    c.put({"pk": f"PKG#{pkg}", "sk": "META", "kind": "package", "data": c.dumps(p)})
    if "active_version" in body:
        ring_where(lambda i: True)  # any program may use it
    return resp(200, p)


def programs_using(pkg, version=None):
    used = []
    for i in c.by_kind("program"):
        p = c.loads(i["data"])
        for layer in p["layers"]:
            for it in package_refs(layer):
                if it["package"] == pkg and (version is None or it.get("version") == version):
                    used.append(p["name"])
    return sorted(set(used))


@route("DELETE", "/api/packages/{pkg}/versions/{version}")
def package_delete_version(req, pkg, version):
    meta = c.get(f"PKG#{pkg}")
    if not meta or not c.get(f"PKG#{pkg}", f"VER#{version}"):
        raise HttpError(404, "no such version")
    if c.loads(meta["data"]).get("active_version") == version:
        raise HttpError(409, "this is the active version; activate another one first")
    used = programs_using(pkg, version)
    if used:
        raise HttpError(409, "pinned by programs: " + ", ".join(used))
    c.delete(f"PKG#{pkg}", f"VER#{version}")
    c.s3().delete_object(Bucket=c.BUCKET, Key=f"packages/{pkg}/{version}.zip")
    return resp(200, {"ok": True})


@route("DELETE", "/api/packages/{pkg}")
def package_delete(req, pkg):
    if not c.get(f"PKG#{pkg}"):
        raise HttpError(404, "no such package")
    used = programs_using(pkg)
    if used:
        raise HttpError(409, "used by programs: " + ", ".join(used))
    for x in c.query(f"PKG#{pkg}"):
        if x["sk"].startswith("VER#"):
            c.s3().delete_object(Bucket=c.BUCKET, Key=f"packages/{pkg}/{x['sk'][4:]}.zip")
        c.delete(x["pk"], x["sk"])
    return resp(200, {"ok": True})


# ------------------------------------------------------------------ OS images and stick export

def github(path):
    req = urllib.request.Request(f"https://api.github.com{path}", headers={
        "Accept": "application/vnd.github+json", "User-Agent": "signage-dashboard",
        **({"Authorization": f"Bearer {GITHUB_TOKEN}"} if GITHUB_TOKEN else {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise HttpError(502, f"GitHub said {e.code} for {path}"
                        + ("; is GitHubToken set and allowed to read the repo?" if e.code in (401, 403, 404) else ""))


def stick_asset(release):
    for a in release.get("assets", []):
        if re.fullmatch(r"signage_[^/]+\.raw\.xz", a["name"]) and ".usr" not in a["name"]:
            return a
    return None


@route("GET", "/api/releases")
def list_releases(req):
    mirrored = {i["pk"][8:]: i for i in c.by_kind("release")}
    out = []
    if GITHUB_REPO:
        for r in github(f"/repos/{GITHUB_REPO}/releases?per_page=20"):
            a = stick_asset(r)
            m = mirrored.pop(r["tag_name"], None)
            out.append({"tag": r["tag_name"], "name": r.get("name") or r["tag_name"],
                        "published": r.get("published_at"), "prerelease": r.get("prerelease", False),
                        "asset": a and {"name": a["name"], "size": a["size"]},
                        "mirror": c.loads(m["data"]) if m else None})
    for tag, m in mirrored.items():
        out.append({"tag": tag, "name": tag, "published": None, "asset": None, "mirror": c.loads(m["data"])})
    return resp(200, {"releases": out, "repo": GITHUB_REPO})


@route("POST", "/api/releases/{tag}/mirror")
def mirror_release(req, tag):
    if validate.slug(tag, "tag"):
        raise HttpError(400, "bad tag")
    if not GITHUB_REPO or not MIRROR_FUNCTION:
        raise HttpError(400, "GitHubRepo is not configured for this deployment")
    state = {"state": "queued", "tag": tag, "updated": c.now()}
    c.put({"pk": f"RELEASE#{tag}", "sk": "META", "kind": "release", "data": c.dumps(state)})
    boto3.client("lambda").invoke(FunctionName=MIRROR_FUNCTION, InvocationType="Event",
                                  Payload=json.dumps({"tag": tag}).encode())
    return resp(200, state)


@route("GET", "/api/releases/{tag}/image")
def release_image(req, tag):
    m = c.get(f"RELEASE#{tag}")
    st = c.loads(m["data"]) if m else {}
    if st.get("state") != "ready":
        raise HttpError(409, "this release isn't copied to the dashboard yet")
    sign = lambda key: c.s3().generate_presigned_url(  # noqa: E731
        "get_object", Params={"Bucket": c.BUCKET, "Key": key}, ExpiresIn=6 * 3600)
    st["url"] = sign(st["key"])
    if st.get("gz_head_key"):
        st["gz_head_url"] = sign(st["gz_head_key"])
        st["gz_tail_url"] = sign(st["gz_tail_key"])
    return resp(200, st)


# ------------------------------------------------------------------ saved WiFi and stick defaults
# Saved networks keep their password on the server. The API never sends a
# saved password back to the browser; it is only written into a generated
# config.toml or a device's settings, which need it. Settings anywhere can
# name a saved network as {"saved": "<id>"} instead of spelling it out.

def wifi_view(item):
    w = c.loads(item["data"])
    return {"id": w["id"], "ssid": w["ssid"], "priority": w.get("priority", 0), "hidden": w.get("hidden", False),
            "has_psk": bool(w.get("psk")), "updated": w.get("updated")}


def saved_wifi(wid):
    item = c.get(f"WIFI#{wid}") if isinstance(wid, str) and re.fullmatch(r"[0-9a-f]{4,32}", wid) else None
    return c.loads(item["data"]) if item else None


def resolve_saved_wifi(settings):
    """Replace {"saved": id} entries in network.wifi with the stored network."""
    wifi = settings.get("network", {}).get("wifi") if isinstance(settings, dict) and isinstance(settings.get("network"), dict) else None
    if not isinstance(wifi, list) or not any(isinstance(w, dict) and "saved" in w for w in wifi):
        return settings
    out, errs = [], []
    for i, w in enumerate(wifi):
        if isinstance(w, dict) and "saved" in w:
            sw = saved_wifi(w["saved"])
            if not sw:
                errs.append(f"network.wifi[{i}]: that saved network was deleted")
                continue
            out.append({k: sw[k] for k in ("ssid", "psk", "priority", "hidden") if k in sw})
        else:
            out.append(w)
    if errs:
        raise HttpError(400, "invalid settings", {"errors": errs})
    return {**settings, "network": {**settings["network"], "wifi": out}}


def check_wifi(w, keep_psk=None):
    if not isinstance(w, dict):
        raise HttpError(400, "network must be an object")
    net = {"ssid": w.get("ssid"), "priority": w.get("priority", 0), "hidden": w.get("hidden", False),
           "psk": keep_psk if w.get("psk") is None and keep_psk is not None else (w.get("psk") or "")}
    clean, errs = validate.settings({"network": {"wifi": [net]}})
    if errs:
        raise HttpError(400, "invalid network", {"errors": [e.replace("network.wifi[0].", "") for e in errs]})
    return clean["network"]["wifi"][0]


@route("GET", "/api/wifi")
def list_wifi(req):
    nets = sorted((wifi_view(i) for i in c.by_kind("wifi")), key=lambda w: (-w["priority"], w["ssid"].lower()))
    return resp(200, {"networks": nets})


@route("POST", "/api/wifi")
def create_wifi(req):
    net = check_wifi(req.json())
    net.update(id=c.new_id(), updated=c.now())
    c.put({"pk": f"WIFI#{net['id']}", "sk": "META", "kind": "wifi", "data": c.dumps(net)})
    return resp(201, wifi_view({"data": c.dumps(net)}))


@route("PUT", "/api/wifi/{wid}")
def put_wifi(req, wid):
    """Update a saved network. Leave psk out (or null) to keep the stored password."""
    old = saved_wifi(wid)
    if not old:
        raise HttpError(404, "no such saved network")
    net = check_wifi(req.json(), keep_psk=old.get("psk", ""))
    net.update(id=wid, updated=c.now())
    c.put({"pk": f"WIFI#{wid}", "sk": "META", "kind": "wifi", "data": c.dumps(net)})
    return resp(200, wifi_view({"data": c.dumps(net)}))


@route("DELETE", "/api/wifi/{wid}")
def delete_wifi(req, wid):
    if not saved_wifi(wid):
        raise HttpError(404, "no such saved network")
    c.delete(f"WIFI#{wid}")
    return resp(200, {"ok": True})


URL_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(:\d{1,5})?(/[^\s]*)?$")


def stick_options(body, errs):
    """Validate the stick settings shared by defaults and stick-config."""
    settings = {k: body[k] for k in ("device", "network", "ntp", "display") if k in body}
    clean, e = validate.settings(settings)
    errs += e
    countdown = body.get("countdown", 15)
    if not validate.is_int(countdown) or not 0 <= countdown <= 600:
        errs.append("install countdown must be 0 to 600 seconds")
    mok = body.get("mok_password") or "signage"
    if not isinstance(mok, str) or not 1 <= len(mok) <= 256:
        errs.append("Secure Boot enrollment password must be 1 to 256 characters")
    url = (body.get("dashboard_url") or "").strip().rstrip("/")
    if url and not URL_RE.match(url):
        errs.append("dashboard address must look like https://signs.example.org")
    return clean, countdown, mok, url


@route("GET", "/api/stick-defaults")
def get_stick_defaults(req):
    item = c.get("CONFIG", "STICK")
    d = c.loads(item["data"]) if item else {}
    known = {i["pk"][5:] for i in c.by_kind("wifi")}
    d["wifi"] = [w for w in d.get("wifi", []) if w in known]
    return resp(200, {"defaults": d, "enroll_token_set": bool(ENROLL_TOKEN), "dashboard_url": req.base_url})


@route("PUT", "/api/stick-defaults")
def put_stick_defaults(req):
    """Saved defaults for the Install images form. WiFi is a list of saved
    network ids; the device name is per stick and isn't kept."""
    body = req.json()
    if not isinstance(body, dict):
        raise HttpError(400, "body must be an object")
    errs = []
    wifi = body.get("wifi", [])
    if not isinstance(wifi, list) or not all(isinstance(w, str) for w in wifi):
        errs.append("wifi must be a list of saved network ids")
        wifi = []
    missing = [w for w in wifi if not saved_wifi(w)]
    if missing:
        errs.append("a selected WiFi network was deleted; reload the page")
    body = {k: v for k, v in body.items() if k != "wifi"}
    if isinstance(body.get("device"), dict):
        body["device"] = {k: v for k, v in body["device"].items() if k != "name"}
    clean, countdown, mok, url = stick_options(body, errs)
    if errs:
        raise HttpError(400, "invalid settings", {"errors": errs})
    d = {"device": clean.get("device", {}), "display": clean.get("display", {}),
         "ntp": clean.get("ntp", {}), "countdown": countdown, "mok_password": mok,
         "dashboard_url": url, "wifi": wifi, "updated": c.now()}
    c.put({"pk": "CONFIG", "sk": "STICK", "data": c.dumps(d)})
    return resp(200, {"defaults": d})


@route("POST", "/api/stick-config")
def stick_config(req):
    """Render a config.toml for a new install stick, enrolled in this dashboard."""
    body = req.json()
    if not isinstance(body, dict):
        raise HttpError(400, "body must be an object")
    body = resolve_saved_wifi(body)
    errs = []
    clean, countdown, mok, url = stick_options(body, errs)
    if errs:
        raise HttpError(400, "invalid settings", {"errors": errs})
    cfg = {
        "device": {"timezone": "America/New_York", **clean.get("device", {})},
        "dashboard": {"url": url or req.base_url, "enroll_token": ENROLL_TOKEN},
        "network": {"wifi": clean.get("network", {}).get("wifi", [])},
        "ntp": {"servers": clean.get("ntp", {}).get("servers", [])},
        "display": {"rotation": 0, **clean.get("display", {})},
        "install": {"countdown": countdown, "mok_password": mok},
    }
    if not cfg["network"]["wifi"]:
        del cfg["network"]["wifi"]
    header = ("# Signage player configuration, generated by the dashboard.\n"
              "# Edit on any computer. Settings changed later from the dashboard\n"
              "# override what is here.\n")
    return resp(200, {"config": tomlw.dumps(cfg, header)})


# ------------------------------------------------------------------ parameter options
# Lists offered by searchable inputs for graphic parameters marked in the
# manifest schema with "x-signage-options". Fetched here rather than in the
# browser so the source's CORS settings don't matter.

OPTION_SOURCES = {"schedule": {"locations": "/locations?limit=-1", "tracks": "/tracks?limit=-1"}}
_options_cache = {}


@route("GET", "/api/options")
def param_options(req):
    source, lst = req.query.get("source", ""), req.query.get("list", "")
    base = (req.query.get("base") or "https://schedule.magfest.net").strip().rstrip("/")
    path = OPTION_SOURCES.get(source, {}).get(lst)
    if not path:
        raise HttpError(400, "unknown option list")
    if not URL_RE.match(base) or not base.startswith("https://"):
        raise HttpError(400, "the server address must be an https:// URL")
    key = (base, path)
    hit = _options_cache.get(key)
    if hit and time.time() - hit[0] < 300:
        return resp(200, hit[1])
    try:
        r = urllib.request.urlopen(urllib.request.Request(base + path, headers={
            "Accept": "application/json", "User-Agent": "signage-dashboard"}), timeout=10)
        data = json.loads(r.read(5_000_000))
    except Exception as e:
        raise HttpError(502, f"couldn't load {lst} from {base}: {e}")
    if isinstance(data, dict):
        data = next((v for v in data.values() if isinstance(v, list)), [])
    opts, seen = [], set()
    for x in data if isinstance(data, list) else []:
        if not isinstance(x, dict) or x.get("name") in (None, ""):
            continue
        name = str(x["name"])
        if name in seen:
            continue
        seen.add(name)
        opts.append({"value": name, "id": str(x.get("id", "")), "hint": str(x.get("description") or "")[:120]})
    # Booths are numerous and rarely what a sign shows; list them last.
    opts.sort(key=lambda o: ("booth" in o["value"].lower(), o["value"].lower()))
    body = {"options": opts, "source": base + path}
    _options_cache[key] = (time.time(), body)
    return resp(200, body)


# Epiphan Pearls and their gateways. Imported last: it registers routes with route().
import pearls  # noqa: E402,F401
# Software players (the player in any browser). Also registers routes.
import webdevices  # noqa: E402,F401
