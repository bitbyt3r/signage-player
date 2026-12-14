"""API tests against moto's in-memory DynamoDB and S3.

  pip install boto3 "moto[dynamodb,s3]" pytest
  pytest tests/
"""

import io
import json
import os
import sys
import zipfile
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

os.environ.update({
    "AWS_DEFAULT_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test",
    "TABLE": "signage-test", "BUCKET": "signage-test", "ADMIN_PASSWORD": "correct horse battery",
    "ENROLL_TOKEN": "enroll-me-please-0123", "WS_URL": "wss://ws.example/prod",
})
os.environ.pop("AWS_ENDPOINT_URL", None)

import app  # noqa: E402
import common  # noqa: E402
import ws  # noqa: E402


def make_table():
    boto3.client("dynamodb").create_table(
        TableName="signage-test", BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("pk", "sk", "kind")],
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
        GlobalSecondaryIndexes=[{"IndexName": "kind-index", "Projection": {"ProjectionType": "ALL"},
                                 "KeySchema": [{"AttributeName": "kind", "KeyType": "HASH"},
                                               {"AttributeName": "pk", "KeyType": "RANGE"}]}])
    boto3.client("s3").create_bucket(Bucket="signage-test")


@pytest.fixture
def aws():
    with mock_aws():
        common.reset_clients()
        make_table()
        yield
        common.reset_clients()


def call(method, path, body=None, token=None, device=None, raw=None):
    headers = {"host": "dash.example"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    if device:
        headers["authorization"] = f"Device {device[0]}:{device[1]}"
    path, _, qs = path.partition("?")
    from urllib.parse import parse_qsl
    ev = {"rawPath": path, "queryStringParameters": dict(parse_qsl(qs)) or None, "headers": headers, "requestContext": {"http": {"method": method, "sourceIp": "203.0.113.5"},
                                                                   "domainName": "dash.example"},
          "body": raw if raw is not None else (json.dumps(body) if body is not None else None)}
    r = app.handler(ev)
    data = json.loads(r["body"]) if r["headers"].get("content-type") == "application/json" else r["body"]
    return r["statusCode"], data


def login():
    s, d = call("POST", "/api/login", {"password": "correct horse battery"})
    assert s == 200
    return d["token"]


def enroll(mac="52:54:00:12:34:56"):
    s, d = call("POST", "/device/enroll", {"enroll_token": "enroll-me-please-0123", "mac": mac, "hostname": "signage-123456"})
    assert s == 200, d
    return d["device_id"], d["token"]


def make_zip(version="1.0.0", folder="lower-third/", main="graphic.mjs"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"{folder}lower-third.ograf.json", json.dumps({
            "$schema": "https://ograf.ebu.io/v1/specification/json-schemas/graphics/schema.json",
            "id": "magfest-lower-third", "version": version, "name": "Lower third", "main": main,
            "schema": {"type": "object", "properties": {"title": {"type": "string", "default": "Hello"}}}}))
        z.writestr(f"{folder}{main}", "export default class extends HTMLElement {}")
    return buf.getvalue()


def upload_package(token, data, activate=True):
    s, u = call("POST", "/api/packages/upload", {}, token)
    assert s == 200
    boto3.client("s3").put_object(Bucket="signage-test", Key=u["key"], Body=data)
    return call("POST", "/api/packages/import", {"key": u["key"], "activate": activate}, token)


def test_static_and_auth(aws):
    s, body = call("GET", "/")
    assert s == 200 and "<title>Signage Dashboard</title>" in body
    s, body = call("GET", "/static/app.js")
    assert s == 200 and "hashchange" in body
    assert call("GET", "/api/devices")[0] == 401
    assert call("GET", "/api/devices", token="nope.nope")[0] == 401
    assert call("POST", "/api/login", {"password": "wrong"})[0] == 401
    assert call("GET", "/api/devices", token=login())[0] == 200


def test_enroll_and_checkin(aws):
    assert call("POST", "/device/enroll", {"enroll_token": "bad", "mac": "x"})[0] == 403
    did, tok = enroll()
    assert did == "525400123456"
    assert call("POST", "/device/checkin", {}, device=(did, "wrong"))[0] == 401
    s, r = call("POST", "/device/checkin", {"status": {"hostname": "signage-123456", "os_version": "0.1.0"},
                                            "settings_rev": 0, "content_rev": "", "time": 0}, device=(did, tok))
    assert s == 200
    assert r["poll_interval"] == 15 and r["commands"] == [] and "settings" not in r
    assert r["content"]["layers"] == [] and r["content"]["rev"]
    # Unchanged content isn't resent.
    s, r2 = call("POST", "/device/checkin", {"settings_rev": 0, "content_rev": r["content_rev"]}, device=(did, tok))
    assert "content" not in r2
    token = login()
    s, d = call("GET", "/api/devices", token=token)
    dev = d["devices"][0]
    assert dev["online"] and dev["os_version"] == "0.1.0" and dev["ip"] == "203.0.113.5"
    assert dev["clock_offset"] < -1e9  # device sent time 0
    # Re-enrolling keeps the device (and invalidates the old token).
    did2, tok2 = enroll()
    assert did2 == did
    assert call("POST", "/device/checkin", {}, device=(did, tok))[0] == 401


def test_settings_validation_and_delivery(aws):
    did, tok = enroll()
    token = login()
    s, d = call("PATCH", f"/api/devices/{did}", {"settings": {"display": {"rotation": 45}}}, token)
    assert s == 400 and any("rotation" in e for e in d["errors"])
    s, d = call("PATCH", f"/api/devices/{did}", {"settings": {"network": {"wifi": [{"ssid": "x", "psk": "short"}]}}}, token)
    assert s == 400
    s, d = call("PATCH", f"/api/devices/{did}", {"settings": {"bogus": {}}}, token)
    assert s == 400
    good = {"device": {"name": "lobby-left", "timezone": "America/Chicago"},
            "display": {"rotation": 90, "mode": "1920x1080@60", "scale": 1,
                        "force": ["DP-2", "DP-3"], "force_mode": "1920x1080"},
            "network": {"wifi": [{"ssid": "MAGFest", "psk": "supersecret", "priority": 5}]},
            "ntp": {"servers": ["10.0.0.1"]}}
    s, d = call("PATCH", f"/api/devices/{did}", {"settings": good}, token)
    assert s == 200, d
    assert d["settings_rev"] == 1 and d["name"] == "lobby-left"
    s, r = call("POST", "/device/checkin", {"settings_rev": 0}, device=(did, tok))
    assert r["settings_rev"] == 1
    assert r["settings"]["display"]["scale"] == 1.0
    assert r["settings"]["network"]["wifi"][0] == {"ssid": "MAGFest", "psk": "supersecret", "priority": 5, "hidden": False}
    s, r = call("POST", "/device/checkin", {"settings_rev": 1}, device=(did, tok))
    assert "settings" not in r
    # Saving the same settings again doesn't bump the revision.
    s, d = call("PATCH", f"/api/devices/{did}", {"settings": good}, token)
    assert d["settings_rev"] == 1


def test_commands_and_screenshots(aws):
    did, tok = enroll()
    token = login()
    assert call("POST", f"/api/devices/{did}/commands", {"type": "format-disk"}, token)[0] == 400
    s, cmd = call("POST", f"/api/devices/{did}/commands", {"type": "screenshot"}, token)
    assert s == 200 and cmd["state"] == "pending"
    call("GET", f"/api/devices/{did}", token=token)  # watching -> fast polling
    s, r = call("POST", "/device/checkin", {}, device=(did, tok))
    assert r["poll_interval"] == 3
    [c] = r["commands"]
    assert c["type"] == "screenshot" and c["args"]["upload_url"].startswith("https://")
    boto3.client("s3").put_object(Bucket="signage-test", Key=c["args"]["key"], Body=b"\x89PNG")
    s, r = call("POST", "/device/checkin", {"results": [{"id": c["id"], "ok": True, "output": "4 bytes"}]}, device=(did, tok))
    assert r["commands"] == []
    s, d = call("GET", f"/api/devices/{did}", token=token)
    assert d["commands"][0]["state"] == "done"
    assert "upload_url" not in d["commands"][0]["args"]
    s, shots = call("GET", f"/api/devices/{did}/screenshots", token=token)
    assert len(shots["screenshots"]) == 1
    # Bulk reboot.
    s, b = call("POST", "/api/devices/bulk", {"ids": [did], "command": "reboot"}, token)
    assert s == 200 and b["commands"][0]["type"] == "reboot"


def test_packages_programs_content(aws):
    did, tok = enroll()
    token = login()
    s, r = upload_package(token, make_zip("1.0.0"))
    assert s == 200, r
    assert r == {"id": "magfest-lower-third", "version": "1.0.0", "active_version": "1.0.0"}
    s, r = upload_package(token, make_zip("1.0.0"))
    assert r.get("unchanged")
    s, r = upload_package(token, make_zip("1.0.0", main="other.mjs"))
    assert s == 409
    s, r = upload_package(token, make_zip("1.1.0"), activate=False)
    assert s == 200 and r["active_version"] == "1.0.0"
    bad = io.BytesIO()
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("x.txt", "hi")
    assert upload_package(token, bad.getvalue())[0] == 400

    prog = {"name": "Main hall", "layers": [
        {"name": "Lower thirds", "layer": 20, "items": [
            {"package": "magfest-lower-third", "duration": 15, "data": {"title": "Welcome"}},
            {"package": "magfest-lower-third", "version": "1.1.0", "duration": 10, "data": {},
             "days": [4, 5], "start": "09:00", "end": "18:00", "from": "2027-01-08T00:00"}]}]}
    assert call("POST", "/api/programs", {"name": "", "layers": [{"items": [{"package": "a b"}]}]}, token)[0] == 400
    s, p = call("POST", "/api/programs", prog, token)
    assert s == 200, p
    s, d = call("PATCH", f"/api/devices/{did}", {"program_id": p["id"]}, token)
    assert d["program_id"] == p["id"]

    s, r = call("POST", "/device/checkin", {}, device=(did, tok))
    c = r["content"]
    assert c["program"]["name"] == "Main hall" and not c["warnings"]
    items = c["layers"][0]["items"]
    assert [i["version"] for i in items] == ["1.0.0", "1.1.0"]
    assert items[0]["main"] == "graphic.mjs" and items[0]["manifest"] == "lower-third.ograf.json"
    assert items[1]["days"] == [4, 5] and items[1]["start"] == "09:00"
    assert {(p["version"], p["root"]) for p in c["packages"]} == {("1.0.0", "lower-third/"), ("1.1.0", "lower-third/")}
    assert all(p["url"].startswith("https://") for p in c["packages"])
    rev = r["content_rev"]

    # Activating a new version changes the content for unpinned items.
    call("PATCH", "/api/packages/magfest-lower-third", {"active_version": "1.1.0"}, token)
    s, r = call("POST", "/device/checkin", {"content_rev": rev}, device=(did, tok))
    assert r["content_rev"] != rev
    assert [i["version"] for i in r["content"]["layers"][0]["items"]] == ["1.1.0", "1.1.0"]
    assert len(r["content"]["packages"]) == 1

    # Can't delete what is in use.
    assert call("DELETE", "/api/packages/magfest-lower-third/versions/1.1.0", token=token)[0] == 409
    assert call("DELETE", "/api/packages/magfest-lower-third/versions/1.0.0", token=token)[0] == 200
    assert call("DELETE", f"/api/programs/{p['id']}", token=token)[0] == 409
    call("PATCH", f"/api/devices/{did}", {"program_id": ""}, token)
    assert call("DELETE", f"/api/programs/{p['id']}", token=token)[0] == 200
    assert call("DELETE", "/api/packages/magfest-lower-third", token=token)[0] == 200


def make_transition_zip(version="1.0.0"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("cube-menu.ograf.json", json.dumps({
            "id": "magfest-cube-menu", "version": version, "name": "Cube menu", "main": "cube-menu.mjs",
            "v_signage": {"kind": "transition"},
            "schema": {"type": "object", "properties": {"title": {"type": "string", "default": "Up Next"}}}}))
        z.writestr("cube-menu.mjs", "export default class {}")
    return buf.getvalue()


def test_layer_transition(aws):
    did, tok = enroll()
    token = login()
    assert upload_package(token, make_zip("1.0.0"))[0] == 200
    assert upload_package(token, make_transition_zip("1.0.0"))[0] == 200
    assert upload_package(token, make_transition_zip("1.1.0"))[0] == 200
    s, pk = call("GET", "/api/packages", token=token)
    cube = next(x for x in pk["packages"] if x["id"] == "magfest-cube-menu")
    assert cube["versions"][0]["manifest"]["v_signage"] == {"kind": "transition"}

    def prog(tr):
        return {"name": "Main hall", "layers": [{"name": "Main", "layer": 10, "transition": tr,
                                                "items": [{"package": "magfest-lower-third", "duration": 15}]}]}
    for bad in ("cube", {"package": "a b"}, {"package": "magfest-cube-menu", "data": []},
                {"package": "magfest-cube-menu", "version": "../x"}):
        assert call("POST", "/api/programs", prog(bad), token)[0] == 400, bad
    s, p = call("POST", "/api/programs", prog({"package": "magfest-cube-menu", "version": "1.0.0",
                                              "data": {"title": "Next"}}), token)
    assert s == 200, p
    assert p["layers"][0]["transition"] == {"kind": "package", "package": "magfest-cube-menu", "version": "1.0.0",
                                            "data": {"title": "Next"}}
    call("PATCH", f"/api/devices/{did}", {"program_id": p["id"]}, token)
    s, r = call("POST", "/device/checkin", {}, device=(did, tok))
    c = r["content"]
    assert not c["warnings"]
    assert c["layers"][0]["transition"] == {"kind": "package", "package": "magfest-cube-menu", "version": "1.0.0",
                                            "main": "cube-menu.mjs",
                                            "manifest": "cube-menu.ograf.json", "data": {"title": "Next"}}
    assert ("magfest-cube-menu", "1.0.0") in {(x["id"], x["version"]) for x in c["packages"]}
    # A pinned transition version is in use; the package is too.
    assert call("DELETE", "/api/packages/magfest-cube-menu/versions/1.0.0", token=token)[0] == 409
    assert call("DELETE", "/api/packages/magfest-cube-menu", token=token)[0] == 409
    # The preview gets a URL for it like the graphics.
    s, r = call("POST", "/api/preview", {"program": p}, token)
    assert s == 200, r
    assert r["content"]["layers"][0]["transition"]["url"] == "/packages/magfest-cube-menu/1.0.0/"
    # No transition: the layer has none, as before.
    s, p2 = call("PUT", f"/api/programs/{p['id']}", prog(None), token)
    assert s == 200 and "transition" not in p2["layers"][0]
    # A transition that isn't uploaded is left out with a warning.
    s, p3 = call("PUT", f"/api/programs/{p['id']}", prog({"package": "nope"}), token)
    s, r = call("POST", "/device/checkin", {}, device=(did, tok))
    assert "transition" not in r["content"]["layers"][0] and r["content"]["warnings"] == ["package nope is not uploaded"]


def test_transition_kinds(aws):
    """Crossfade, overlap and sequence transitions, per layer and per item."""
    did, tok = enroll()
    token = login()
    assert upload_package(token, make_zip("1.0.0"))[0] == 200
    assert upload_package(token, make_transition_zip("1.0.0"))[0] == 200

    def prog(layer_tr, item_trs):
        items = [{"package": "magfest-lower-third", "duration": 15, "label": f"g{n}",
                  **({"transition": tr} if tr is not None else {})} for n, tr in enumerate(item_trs)]
        return {"name": "Kinds", "layers": [{"name": "Main", "layer": 10, "transition": layer_tr, "items": items}]}
    for bad in ({"kind": "wipe"}, {"kind": "crossfade", "duration_ms": -1}, {"kind": "crossfade", "duration_ms": "x"},
                {"kind": "crossfade", "duration_ms": 20000}, {"kind": "package"}):
        assert call("POST", "/api/programs", prog(None, [bad]), token)[0] == 400, bad
        assert call("POST", "/api/programs", prog(bad, []), token)[0] == 400, bad
    s, p = call("POST", "/api/programs", prog(
        {"kind": "crossfade", "duration_ms": 600, "extra": 1},
        [None, {"kind": "overlap"}, {"kind": "package", "package": "magfest-cube-menu"},
         {"kind": "sequence"}, {"kind": "crossfade", "entry": True}]), token)
    assert s == 200, p
    layer = p["layers"][0]
    assert layer["transition"] == {"kind": "crossfade", "duration_ms": 600, "entry": False}
    assert [it.get("transition") for it in layer["items"]] == [
        None, {"kind": "overlap"}, {"kind": "package", "package": "magfest-cube-menu", "version": "", "data": {}},
        {"kind": "sequence"}, {"kind": "crossfade", "duration_ms": 800, "entry": True}]
    call("PATCH", f"/api/devices/{did}", {"program_id": p["id"]}, token)
    s, r = call("POST", "/device/checkin", {}, device=(did, tok))
    c = r["content"]
    assert not c["warnings"]
    cl = c["layers"][0]
    assert cl["transition"] == {"kind": "crossfade", "duration_ms": 600, "entry": False}
    assert cl["items"][1]["transition"] == {"kind": "overlap"}
    assert cl["items"][2]["transition"] == {"kind": "package", "package": "magfest-cube-menu", "version": "1.0.0",
                                            "main": "cube-menu.mjs", "manifest": "cube-menu.ograf.json", "data": {}}
    # An item's transition package is downloaded and in use.
    assert ("magfest-cube-menu", "1.0.0") in {(x["id"], x["version"]) for x in c["packages"]}
    assert call("DELETE", "/api/packages/magfest-cube-menu", token=token)[0] == 409
    s, r = call("POST", "/api/preview", {"program": p}, token)
    assert r["content"]["layers"][0]["items"][2]["transition"]["url"] == "/packages/magfest-cube-menu/1.0.0/"
    assert "url" not in r["content"]["layers"][0]["items"][1]["transition"]


def test_stick_config(aws):
    import tomllib
    token = login()
    s, r = call("POST", "/api/stick-config", {"device": {"timezone": "America/New_York"},
                                              "network": {"wifi": [{"ssid": "Venue \"5G\"", "psk": "p4ssw0rd!"}]},
                                              "display": {"rotation": 270}, "countdown": 5}, token)
    assert s == 200, r
    cfg = tomllib.loads(r["config"])
    assert cfg["dashboard"] == {"url": "https://dash.example", "enroll_token": "enroll-me-please-0123"}
    assert cfg["network"]["wifi"][0]["ssid"] == 'Venue "5G"'
    assert cfg["display"]["rotation"] == 270 and cfg["install"] == {"countdown": 5, "mok_password": "signage"}
    # The device's own validator accepts it.
    sc = ROOT.parent / "mkosi.extra/usr/lib/signage/signage-config"
    if sc.exists():
        import subprocess
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".toml") as f:
            f.write(r["config"])
            f.flush()
            out = subprocess.run([sys.executable, str(sc), "--check", f.name], capture_output=True, text=True)
            assert out.returncode == 0, out.stdout
    assert call("POST", "/api/stick-config", {"display": {"rotation": 1}}, token)[0] == 400


def test_saved_wifi_and_stick_defaults(aws):
    import tomllib
    token = login()
    assert call("POST", "/api/wifi", {"ssid": "Venue", "psk": "short"}, token)[0] == 400
    s, w = call("POST", "/api/wifi", {"ssid": "Venue", "psk": "venue-pass-1", "priority": 5}, token)
    assert s == 201 and w["has_psk"] and "psk" not in w
    s, o = call("POST", "/api/wifi", {"ssid": "Open"}, token)
    assert s == 201 and not o["has_psk"]
    s, r = call("GET", "/api/wifi", None, token)
    assert [n["ssid"] for n in r["networks"]] == ["Venue", "Open"] and "venue-pass-1" not in json.dumps(r)
    # Editing without a psk keeps the stored password.
    s, w2 = call("PUT", f"/api/wifi/{w['id']}", {"ssid": "Venue", "priority": 7}, token)
    assert s == 200 and w2["has_psk"] and w2["priority"] == 7

    s, r = call("PUT", "/api/stick-defaults", {"device": {"timezone": "America/Chicago", "name": "ignored"},
                                               "display": {"rotation": 90}, "ntp": {"servers": ["10.0.0.1"]},
                                               "countdown": 3, "mok_password": "enroll",
                                               "dashboard_url": "https://signs.example.org/", "wifi": [w["id"], o["id"]]}, token)
    assert s == 200, r
    s, r = call("GET", "/api/stick-defaults", None, token)
    d = r["defaults"]
    assert d["device"] == {"timezone": "America/Chicago"} and d["display"] == {"rotation": 90}
    assert d["dashboard_url"] == "https://signs.example.org" and d["wifi"] == [w["id"], o["id"]]
    assert "venue-pass-1" not in json.dumps(r)
    assert call("PUT", "/api/stick-defaults", {"wifi": ["deadbeef"]}, token)[0] == 400
    assert call("PUT", "/api/stick-defaults", {"dashboard_url": "ftp://x"}, token)[0] == 400

    # A stick built from saved networks gets their passwords.
    s, r = call("POST", "/api/stick-config", {"network": {"wifi": [{"saved": w["id"]}, {"saved": o["id"]}]},
                                              "dashboard_url": "https://signs.example.org"}, token)
    assert s == 200, r
    cfg = tomllib.loads(r["config"])
    assert cfg["dashboard"]["url"] == "https://signs.example.org"
    assert cfg["network"]["wifi"][0] == {"ssid": "Venue", "psk": "venue-pass-1", "priority": 7, "hidden": False}
    # Device settings can use them too.
    did, _ = enroll()
    s, r = call("PATCH", f"/api/devices/{did}", {"settings": {"network": {"wifi": [{"saved": w["id"]}]}}}, token)
    assert s == 200 and r["settings"]["network"]["wifi"][0]["psk"] == "venue-pass-1"

    # Deleted networks drop out of the defaults and can't be used.
    assert call("DELETE", f"/api/wifi/{o['id']}", None, token)[0] == 200
    assert call("GET", "/api/stick-defaults", None, token)[1]["defaults"]["wifi"] == [w["id"]]
    assert call("POST", "/api/stick-config", {"network": {"wifi": [{"saved": o["id"]}]}}, token)[0] == 400


def test_device_params_and_options(aws, monkeypatch):
    token = login()
    did0, _ = enroll("52:54:00:00:00:99")
    s, r = call("PATCH", f"/api/devices/{did0}", {"settings": {"display": {"layout": "arch", "mode": "3840x2160"}}}, token)
    assert s == 200 and r["settings"]["display"]["layout"] == "arch"
    assert call("PATCH", f"/api/devices/{did0}", {"settings": {"display": {"layout": "wall"}}}, token)[0] == 400
    schema = {"type": "object", "properties": {"rooms": {"type": "array", "items": {"type": "string"}, "default": []},
                                               "title": {"type": "string", "default": ""}}}
    data = make_zip()
    upload_package(token, data)
    pkg = call("GET", "/api/packages", None, token)[1]["packages"][0]
    s, prog = call("POST", "/api/programs", {"name": "Hall", "layers": [{"name": "Main", "layer": 10, "items": [
        {"package": pkg["id"], "duration": 0, "data": {"rooms": ["Panels 1"], "title": "Hi"}}]}]}, token)
    assert s in (200, 201), prog
    did, dtok = enroll()
    call("PATCH", f"/api/devices/{did}", {"program_id": prog["id"]}, token)
    first = call("POST", "/device/checkin", {}, device=(did, dtok))[1]
    assert first["content"]["layers"][0]["items"][0]["data"] == {"rooms": ["Panels 1"], "title": "Hi"}

    assert call("PATCH", f"/api/devices/{did}", {"params": {"bad id!": {}}}, token)[0] == 400
    s, r = call("PATCH", f"/api/devices/{did}", {"params": {pkg["id"]: {"rooms": ["Panels 2 (Baltimore 3,4,5)"]}, "other": {}}}, token)
    assert s == 200 and r["params"] == {pkg["id"]: {"rooms": ["Panels 2 (Baltimore 3,4,5)"]}}
    second = call("POST", "/device/checkin", {"content_rev": first["content_rev"]}, device=(did, dtok))[1]
    assert second["content_rev"] != first["content_rev"]
    assert second["content"]["layers"][0]["items"][0]["data"] == {"rooms": ["Panels 2 (Baltimore 3,4,5)"], "title": "Hi"}

    class Fake(io.BytesIO):
        pass
    seen = []

    def fake_urlopen(rq, timeout=None):
        seen.append(rq.full_url)
        return Fake(json.dumps([{"id": "2", "name": "Panels 2"}, {"id": "9", "name": "Booth 12"},
                                {"id": "1", "name": "Panels 1"}, {"id": "3"}]).encode())
    monkeypatch.setattr(app.urllib.request, "urlopen", fake_urlopen)
    app._options_cache.clear()
    s, r = call("GET", "/api/options?source=schedule&list=locations&base=https://sched.example/", None, token)
    assert s == 200 and [o["value"] for o in r["options"]] == ["Panels 1", "Panels 2", "Booth 12"]
    assert seen == ["https://sched.example/locations?limit=-1"]
    assert call("GET", "/api/options?source=schedule&list=nope", None, token)[0] == 400
    assert call("GET", "/api/options?source=schedule&list=tracks&base=http://10.0.0.1", None, token)[0] == 400


def test_perf_samples(aws):
    import time
    token = login()
    did, dtok = enroll("52:54:00:00:00:77")
    now = time.time()
    batch = [{"t": now - 20, "cpu": 12.5, "temp_cpu": 55.2, "fps": 60, "frame_p95": 18.1, "bogus": "x",
              "active": [{"layer": 20, "package": "magfest-schedule", "version": "1.4.1", "label": "Panels", "from": now - 30, "to": None, "evil": 1}]},
             {"t": now - 10, "cpu": "nope", "mem_used_mb": 1900, "mem_total_mb": 7800},
             {"t": now - 7200 * 2, "cpu": 1}, "junk"]
    s, r = call("POST", "/device/checkin", {"perf": batch}, device=(did, dtok))
    assert s == 200 and r["perf_ack"] == batch[1]["t"]
    call("POST", "/device/checkin", {"perf": [{"t": now - 5, "cpu": 30}]}, device=(did, dtok))
    s, r = call("GET", f"/api/devices/{did}/perf?minutes=60", None, token)
    assert s == 200
    ts = [x["t"] for x in r["samples"]]
    assert ts == sorted(ts) and len(ts) == 3   # the 4-hour-old sample is outside the hour
    first = r["samples"][0]
    assert "bogus" not in first and first["active"][0] == {"layer": 20, "package": "magfest-schedule", "version": "1.4.1", "label": "Panels", "from": now - 30}
    assert "cpu" not in r["samples"][1] and r["samples"][1]["mem_used_mb"] == 1900
    assert "perf_ack" not in call("POST", "/device/checkin", {}, device=(did, dtok))[1]


def test_profile_and_fetch_file(aws):
    token = login()
    did, dtok = enroll("52:54:00:00:00:66")
    assert call("POST", f"/api/devices/{did}/commands", {"type": "profile", "args": {"seconds": 500}}, token)[0] == 400
    assert call("POST", f"/api/devices/{did}/commands", {"type": "fetch-file", "args": {"name": "../../etc/shadow"}}, token)[0] == 400
    s, prof = call("POST", f"/api/devices/{did}/commands", {"type": "profile", "args": {"seconds": 20, "x": 1}}, token)
    assert s == 200 and prof["args"] == {"seconds": 20}
    s, fetch = call("POST", f"/api/devices/{did}/commands", {"type": "fetch-file", "args": {"name": "profile-sign-1.json.gz"}}, token)
    assert s == 200
    s, r = call("POST", "/device/checkin", {}, device=(did, dtok))
    sent = {c["type"]: c for c in r["commands"]}
    assert sent["profile"]["args"]["upload_url"].startswith("http") and sent["profile"]["args"]["key"].startswith(f"files/{did}/")
    assert sent["fetch-file"]["args"]["name"] == "profile-sign-1.json.gz"
    assert call("GET", f"/api/devices/{did}/commands/{prof['id']}/file", None, token)[0] == 404   # not done yet
    common.s3().put_object(Bucket=common.BUCKET, Key=sent["profile"]["args"]["key"], Body=b"gz")
    call("POST", "/device/checkin", {"results": [{"id": prof["id"], "ok": True, "output": "ok", "file": "profile-sign-2.json.gz"},
                                                 {"id": fetch["id"], "ok": True, "output": "ok", "file": "../evil"}]}, device=(did, dtok))
    s, r = call("GET", f"/api/devices/{did}/commands/{prof['id']}/file", None, token)
    assert s == 200 and r["name"] == "profile-sign-2.json.gz" and "response-content-disposition" in r["url"].lower()
    s, r = call("GET", f"/api/devices/{did}/commands/{fetch['id']}/file", None, token)
    assert s == 200 and r["name"] == "profile-sign-1.json.gz"
    dev = call("GET", f"/api/devices/{did}", None, token)[1]
    assert all("upload_url" not in c["args"] for c in dev["commands"])


def test_preview(aws):
    token = login()
    upload_package(token, make_zip("1.0.0"))
    upload_package(token, make_zip("1.1.0"), activate=False)
    draft = {"name": "", "layers": [{"name": "Main", "layer": 10, "items": [
        {"package": "magfest-lower-third", "duration": 15, "data": {"title": "Draft"}},
        {"package": "", "duration": 10}]}]}     # half-added graphic: left out
    assert call("POST", "/api/preview", {"program": draft})[0] == 401
    s, r = call("POST", "/api/preview", {"program": draft}, token)
    assert s == 200, r
    assert r["layout"] == "screen" and r["device"] is None
    c = r["content"]
    assert c["program"]["name"] == "Preview" and c["rev"]
    [it] = c["layers"][0]["items"]
    assert it["version"] == "1.0.0" and it["data"] == {"title": "Draft"}
    assert it["url"] == "/packages/magfest-lower-third/1.0.0/"
    [pkg] = c["packages"]
    assert pkg["url"].startswith("https://") and pkg["root"] == "lower-third/"
    # Activating another version shows in the next preview, like on a device.
    call("PATCH", "/api/packages/magfest-lower-third", {"active_version": "1.1.0"}, token)
    r2 = call("POST", "/api/preview", {"program": draft, "layout": "arch"}, token)[1]
    assert r2["layout"] == "arch" and r2["content"]["layers"][0]["items"][0]["version"] == "1.1.0"
    assert r2["content"]["rev"] != c["rev"]
    # As a device: its parameters and layout.
    did, _ = enroll("52:54:00:00:00:55")
    s, r = call("PATCH", f"/api/devices/{did}", {"settings": {"device": {"name": "arch-1"}, "display": {"layout": "arch"}},
                                                 "params": {"magfest-lower-third": {"title": "Device"}}}, token)
    assert s == 200, r
    r3 = call("POST", "/api/preview", {"program": draft, "device_id": did}, token)[1]
    assert r3["layout"] == "arch" and r3["device"]["name"] == "arch-1"
    assert r3["content"]["layers"][0]["items"][0]["data"]["title"] == "Device"
    assert call("POST", "/api/preview", {"program": draft, "device_id": did, "layout": "screen"}, token)[1]["layout"] == "screen"
    bad = {"layers": [{"name": "Main", "layer": 10, "items": [{"package": "a b"}]}]}
    s, r = call("POST", "/api/preview", {"program": bad}, token)
    assert s == 400 and r["errors"]
    # Nothing was saved and no device appeared.
    assert call("GET", "/api/programs", None, token)[1]["programs"] == []
    assert [d["id"] for d in call("GET", "/api/devices", None, token)[1]["devices"]] == [did]


def test_display_span(aws):
    token = login()
    did, dtok = enroll("52:54:00:00:00:44")
    for bad in (["DP-1"], ["DP-1", "DP-1"], ["DP-1", "bad name"], ["a", "b", "c", "d", "e"], "DP-1,DP-2"):
        assert call("PATCH", f"/api/devices/{did}", {"settings": {"display": {"span": bad}}}, token)[0] == 400, bad
    assert call("PATCH", f"/api/devices/{did}", {"settings": {"display": {"span": ["DP-1", "DP-2"], "layout": "arch"}}}, token)[0] == 400
    s, r = call("PATCH", f"/api/devices/{did}", {"settings": {"display": {"span": ["DP-2", "DP-1"], "rotation": 90}}}, token)
    assert s == 200 and r["settings"]["display"]["span"] == ["DP-2", "DP-1"]
    # The device reports its outputs; the preview lays the span out from their current modes.
    call("POST", "/device/checkin", {"status": {"display": {"outputs": [
        {"name": "DP-1", "current": "1920x1080@60", "enabled": True},
        {"name": "DP-2", "current": "2560x1440@60", "enabled": True}]}}}, device=(did, dtok))
    upload_package(token, make_zip("1.0.0"))
    draft = {"name": "x", "layers": [{"name": "Main", "layer": 10, "items": [{"package": "magfest-lower-third", "duration": 5}]}]}
    r = call("POST", "/api/preview", {"program": draft, "device_id": did}, token)[1]
    assert r["layout"] == "screen"
    assert r["outputs"] == [{"name": "DP-2", "x": 0, "y": 0, "width": 1440, "height": 2560},
                            {"name": "DP-1", "x": 1440, "y": 0, "width": 1080, "height": 1920}]
    assert call("POST", "/api/preview", {"program": draft, "device_id": did, "layout": "arch"}, token)[1]["outputs"] is None
    assert call("POST", "/api/preview", {"program": draft}, token)[1]["outputs"] is None


def test_arch_geometry_settings(aws):
    token = login()
    did, dtok = enroll("52:54:00:00:00:66")
    # The stick runs the arch at a mode the moved leg doesn't fit in.
    call("POST", "/device/checkin", {"status": {"config": {"base": {"display": {"layout": "arch", "mode": "3840x2000"}}}}},
         device=(did, dtok))
    left = [0, 900, 360, 1665, 2760, 400]
    s, r = call("PATCH", f"/api/devices/{did}", {"settings": {"display": {"arch_left": left}}}, token)
    assert s == 400 and any("outside the 3840x2000 output" in e for e in r["errors"]), r
    # With the controller's mode it fits; the header reaching into the legs is fine.
    header = [0, 0, 2760, 1005, 0, 0]
    left = [0, 900, 360, 1665, 2760, 0]
    s, r = call("PATCH", f"/api/devices/{did}", {"settings": {"display": {"mode": "3840x2160", "arch_header": header, "arch_left": left}}}, token)
    assert s == 200, r
    assert r["settings"]["display"]["arch_left"] == left
    # Two regions on the same output pixels.
    s, r = call("PATCH", f"/api/devices/{did}", {"settings": {"display": {"arch_right": [2280, 945, 480, 1620, 2800, 0]}}}, token)
    assert s == 400 and any("overlaps left" in e for e in r["errors"]), r
    # The preview gets the device's geometry for the player's display.json.
    upload_package(token, make_zip("1.0.0"))
    draft = {"name": "x", "layers": [{"name": "Main", "layer": 10, "items": [{"package": "magfest-lower-third", "duration": 5}]}]}
    r = call("POST", "/api/preview", {"program": draft, "device_id": did}, token)[1]
    assert r["layout"] == "arch"
    assert r["geometry"]["arch_header"] == header and r["geometry"]["arch_left"] == left and r["geometry"]["mode"] == "3840x2160"
    assert call("POST", "/api/preview", {"program": draft, "layout": "arch"}, token)[1]["geometry"] == {}
    # A stick built with geometry passes the device's own check.
    s, r = call("POST", "/api/stick-config", {"display": {"layout": "arch", "arch_header": header}}, token)
    assert s == 200, r
    import tomllib
    assert tomllib.loads(r["config"])["display"]["arch_header"] == header
    sc = ROOT.parent / "mkosi.extra/usr/lib/signage/signage-config"
    if sc.exists():
        import subprocess
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".toml") as f:
            f.write(r["config"])
            f.flush()
            out = subprocess.run([sys.executable, str(sc), "--check", f.name], capture_output=True, text=True)
            assert out.returncode == 0, out.stdout


def test_player_served_for_preview(aws):
    s, body = call("GET", "/static/player/index.html")
    assert s == 200 and "player" in body
    assert call("GET", "/static/player/player.mjs")[0] == 200
    s, body = call("GET", "/sw.js")
    assert s == 200 and "preview" in body
    s, body = call("GET", "/static/player/../../app.py")   # outside static: the app page, not the file
    assert "<title>Signage Dashboard</title>" in body and "def " not in body


def test_upload_tokens(aws):
    token = login()
    assert call("POST", "/api/tokens", {"name": ""}, token)[0] == 400
    s, t = call("POST", "/api/tokens", {"name": "graphic threads"}, token)
    assert s == 200 and t["token"].startswith("sgu_") and t["name"] == "graphic threads"
    up = t["token"]
    # The token can list, upload, import and activate packages...
    assert call("GET", "/api/packages", None, up)[0] == 200
    s, r = upload_package(up, make_zip("1.0.0"))
    assert s == 200 and r["active_version"] == "1.0.0"
    s, r = upload_package(up, make_zip("1.1.0"), activate=False)
    assert r["active_version"] == "1.0.0"
    assert call("PATCH", "/api/packages/magfest-lower-third", {"active_version": "1.1.0"}, up)[0] == 200
    # ...and nothing else.
    for method, path in (("GET", "/api/devices"), ("GET", "/api/tokens"), ("POST", "/api/tokens"),
                         ("DELETE", "/api/packages/magfest-lower-third"), ("GET", "/api/programs")):
        assert call(method, path, {}, up)[0] == 401, path
    assert call("GET", "/api/packages", None, "sgu_wrong")[0] == 401
    s, lst = call("GET", "/api/tokens", None, token)
    assert [x["name"] for x in lst["tokens"]] == ["graphic threads"] and lst["tokens"][0]["used"]
    assert "token" not in lst["tokens"][0]
    assert call("DELETE", f"/api/tokens/{lst['tokens'][0]['id']}", None, token)[0] == 200
    assert call("GET", "/api/packages", None, up)[0] == 401


def test_reupload_same_files(aws):
    token = login()
    upload_package(token, make_zip("1.0.0"))
    upload_package(token, make_zip("1.1.0"))
    # The same files zipped again (other timestamps and compression) are the same upload,
    # and asking to activate it makes it active.
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(make_zip("1.0.0"))) as src, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n in reversed(src.namelist()):
            z.writestr(zipfile.ZipInfo(n, (2001, 2, 3, 4, 5, 6)), src.read(n))
    s, r = upload_package(token, buf.getvalue())
    assert s == 200 and r["unchanged"] and r["active_version"] == "1.0.0"
    assert upload_package(token, make_zip("1.0.0", main="other.mjs"))[0] == 409


def test_terminal_ws_auth(aws):
    did, tok = enroll()
    token = login()
    s, t = call("POST", f"/api/devices/{did}/terminal", {}, token)
    assert s == 200
    s, r = call("POST", "/device/checkin", {}, device=(did, tok))
    [c] = r["commands"]
    assert c["type"] == "terminal" and c["args"]["session"] == t["session"]

    def connect(role, tkn, conn):
        return ws.handler({"requestContext": {"routeKey": "$connect", "connectionId": conn,
                                              "domainName": "ws.example", "stage": "prod"},
                           "queryStringParameters": {"session": t["session"], "role": role, "token": tkn}})
    assert connect("admin", "bad", "c0")["statusCode"] == 403
    assert connect("device", "bad", "c0")["statusCode"] == 403
    assert connect("admin", t["token"], "c1")["statusCode"] == 200
    sent = []
    ws._send = lambda api, conn, msg: sent.append((conn, msg)) or True
    assert connect("device", c["args"]["token"], "c2")["statusCode"] == 200
    assert sent == [("c1", {"t": "ready"})]
    ws.handler({"requestContext": {"routeKey": "$default", "connectionId": "c1", "domainName": "ws.example", "stage": "prod"},
                "body": '{"t":"i","d":"ls\\r"}'})
    assert sent[-1] == ("c2", '{"t":"i","d":"ls\\r"}')
    # The command record doesn't keep the device's terminal secret.
    s, d = call("GET", f"/api/devices/{did}", token=token)
    assert "token" not in d["commands"][0]["args"]


def test_stream_session(aws, monkeypatch):
    did, tok = enroll()
    token = login()
    assert call("POST", f"/api/devices/{did}/stream", {"quality": "4k"}, token)[0] == 400
    assert call("POST", f"/api/devices/{did}/stream", {"output": "DP-1; rm"}, token)[0] == 400
    assert call("POST", f"/api/devices/{did}/stream", {"bitrate": 10}, token)[0] == 400
    s, t = call("POST", f"/api/devices/{did}/stream", {"quality": "1080", "output": "DP-2", "control": False}, token)
    assert s == 200 and t["ice_servers"] == app.DEFAULT_ICE and t["session"]
    s, r = call("POST", "/device/checkin", {}, device=(did, tok))
    [c] = r["commands"]
    assert c["type"] == "stream" and c["args"]["session"] == t["session"]
    assert c["args"]["quality"] == "1080" and c["args"]["output"] == "DP-2" and c["args"]["control"] is False
    assert c["args"]["ice_servers"] == app.DEFAULT_ICE
    # The relay accepts both ends, as for a terminal.
    conn = {"routeKey": "$connect", "domainName": "ws.example", "stage": "prod"}
    assert ws.handler({"requestContext": {**conn, "connectionId": "a1"},
                       "queryStringParameters": {"session": t["session"], "role": "admin", "token": t["token"]}})["statusCode"] == 200
    ws._send = lambda api, conn, msg: True
    assert ws.handler({"requestContext": {**conn, "connectionId": "d1"},
                       "queryStringParameters": {"session": t["session"], "role": "device", "token": c["args"]["token"]}})["statusCode"] == 200
    # Secrets and TURN credentials aren't kept in the command history.
    s, d = call("GET", f"/api/devices/{did}", token=token)
    assert "token" not in d["commands"][0]["args"] and "ice_servers" not in d["commands"][0]["args"]

    # Configured servers replace the default; bad JSON falls back to it.
    monkeypatch.setattr(app, "ICE_SERVERS", '[{"urls": "turn:turn.example:3478", "username": "u", "credential": "p"}]')
    assert call("POST", f"/api/devices/{did}/stream", {}, token)[1]["ice_servers"][0]["urls"] == "turn:turn.example:3478"
    monkeypatch.setattr(app, "ICE_SERVERS", "not json")
    assert call("POST", f"/api/devices/{did}/stream", {}, token)[1]["ice_servers"] == app.DEFAULT_ICE


def test_control_socket_wakes_device(aws, monkeypatch):
    did, tok = enroll()
    token = login()
    ctx = {"domainName": "ws.example", "stage": "prod"}

    def ev(route, conn, headers=None, body=None, role="control"):
        e = {"requestContext": {**ctx, "routeKey": route, "connectionId": conn}}
        if route == "$connect":
            e["queryStringParameters"] = {"role": role}
            e["headers"] = headers or {}
        if body is not None:
            e["body"] = body
        return ws.handler(e)

    # Only the device's own check-in credentials open a control socket.
    assert ev("$connect", "x0")["statusCode"] == 403
    assert ev("$connect", "x0", {"Authorization": f"Device {did}:wrong"})["statusCode"] == 403
    assert ev("$connect", "x0", {"authorization": f"Device nosuch:{tok}"})["statusCode"] == 403
    assert ev("$connect", "k1", {"Authorization": f"Device {did}:{tok}"})["statusCode"] == 200
    s, d = call("GET", f"/api/devices/{did}", token=token)
    assert d["instant"] is True

    # Pings are answered so the device knows the connection is alive.
    sent = []
    monkeypatch.setattr(ws, "_send", lambda api, conn, msg: sent.append((conn, msg)) or True)
    ev("$default", "k1", body='{"t":"ping"}')
    assert sent == [("k1", {"t": "pong"})]

    class GoneException(Exception):
        pass

    posts, gone = [], set()

    class FakeApi:
        def post_to_connection(self, ConnectionId, Data):
            if ConnectionId in gone:
                raise GoneException()
            posts.append((ConnectionId, Data))

    monkeypatch.setattr(app, "_ws_api", FakeApi())

    # A command rings the device; the check-in it triggers carries it.
    s, cmd = call("POST", f"/api/devices/{did}/commands", {"type": "reboot"}, token)
    assert s == 200 and posts == [("k1", b'{"t":"wake"}')]
    s, r = call("POST", "/device/checkin", {}, device=(did, tok))
    assert [x["id"] for x in r["commands"]] == [cmd["id"]] and r["ws_url"] == "wss://ws.example/prod"
    # Changes that alter what the device does ring it; notes don't.
    call("PATCH", f"/api/devices/{did}", {"notes": "lobby"}, token)
    assert len(posts) == 1
    call("PATCH", f"/api/devices/{did}", {"program_id": ""}, token)
    assert len(posts) == 2
    call("POST", "/api/devices/bulk", {"ids": [did], "program_id": "", "command": "resync"}, token)
    assert len(posts) == 3  # once per device, not once per change

    # A reconnect replaces the connection; the old one's late $disconnect
    # must not clear the new one.
    assert ev("$connect", "k2", {"Authorization": f"Device {did}:{tok}"})["statusCode"] == 200
    ev("$disconnect", "k1")
    assert common.get(f"DEVICE#{did}")["ctl_conn"] == "k2"
    # A connection API Gateway already dropped is forgotten when rung.
    gone.add("k2")
    call("POST", f"/api/devices/{did}/commands", {"type": "screenshot"}, token)
    assert "ctl_conn" not in common.get(f"DEVICE#{did}")
    s, d = call("GET", f"/api/devices/{did}", token=token)
    assert d["instant"] is False
    # And ringing a device without a socket does nothing.
    call("POST", f"/api/devices/{did}/commands", {"type": "screenshot"}, token)
    assert len(posts) == 3

    # A disconnect after removal doesn't bring the device back.
    assert ev("$connect", "k3", {"Authorization": f"Device {did}:{tok}"})["statusCode"] == 200
    call("DELETE", f"/api/devices/{did}", token=token)
    ev("$disconnect", "k3")
    assert common.get(f"DEVICE#{did}") is None
