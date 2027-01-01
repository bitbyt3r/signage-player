"""Software players (webdevices.py): adding devices, CSV import, the public
check-in and QR enrollment."""

import time

from test_api import aws, call, login, make_zip, upload_package  # noqa: F401  (aws is a fixture)


def program(tok, pkg="magfest-lower-third", data=None):
    s, p = call("POST", "/api/programs", {"name": "Main", "layers": [
        {"name": "L", "layer": 10, "items": [{"package": pkg, "duration": 10, "data": data or {}}]}]}, token=tok)
    assert s == 200, p
    return p


def test_add_list_patch_delete(aws):
    tok = login()
    s, d = call("POST", "/api/webdevices", {"id": "lobby-1", "name": "Lobby left"}, token=tok)
    assert s == 200, d
    assert d["id"] == "lobby-1" and d["name"] == "Lobby left" and not d["online"]
    assert call("POST", "/api/webdevices", {"id": "lobby-1"}, token=tok)[0] == 409
    assert call("POST", "/api/webdevices", {"id": "bad id!"}, token=tok)[0] == 400
    assert call("POST", "/api/webdevices", {"id": "x"})[0] == 401   # admin only

    s, d = call("PATCH", "/api/webdevices/lobby-1", {"name": "  Lobby L  ", "notes": "by the door",
                                                     "display": {"rotation": 90, "mode": "1920x1080", "scale": 1.5}}, token=tok)
    assert s == 200, d
    assert d["name"] == "Lobby L" and d["display"] == {"rotation": 90, "mode": "1920x1080", "scale": 1.5}
    s, d = call("PATCH", "/api/webdevices/lobby-1", {"display": {"output": "DP-1"}}, token=tok)
    assert s == 400 and "display.output" in d["errors"][0]
    s, d = call("PATCH", "/api/webdevices/lobby-1", {"display": {"mode": "1920x1080@60"}}, token=tok)
    assert s == 400
    s, d = call("PATCH", "/api/webdevices/lobby-1", {"display": {"layout": "arch", "arch_left": [0, 945, 360, 1620, 3700, 0]}}, token=tok)
    assert s == 400 and "outside" in " ".join(d["errors"])
    # Blank name: shown by its ID.
    s, d = call("PATCH", "/api/webdevices/lobby-1", {"name": ""}, token=tok)
    assert d["name"] == "lobby-1" and d["label"] == ""

    s, d = call("GET", "/api/webdevices", token=tok)
    assert [x["id"] for x in d["devices"]] == ["lobby-1"]
    assert call("DELETE", "/api/webdevices/lobby-1", token=tok)[0] == 200
    assert call("GET", "/api/webdevices/lobby-1", token=tok)[0] == 404


def test_csv_import(aws):
    tok = login()
    p = program(tok)
    call("POST", "/api/webdevices", {"id": "a", "name": "Old"}, token=tok)
    rows = [{"row": 2, "id": "a", "name": "New A", "program": "main"},
            {"row": 3, "id": "b", "name": "", "program": p["id"], "notes": "hall"},
            {"row": 4, "id": "c"}]
    s, d = call("POST", "/api/webdevices", {"devices": rows}, token=tok)
    assert s == 200, d
    assert d == {"created": ["b", "c"], "updated": ["a"]}
    devs = {x["id"]: x for x in call("GET", "/api/webdevices", token=tok)[1]["devices"]}
    assert devs["a"]["name"] == "New A" and devs["a"]["program_id"] == p["id"]
    assert devs["b"]["program_id"] == p["id"] and devs["b"]["notes"] == "hall" and devs["b"]["name"] == "b"

    # Any bad row: nothing saved, every problem listed by row.
    rows = [{"row": 2, "id": "d"}, {"row": 3, "id": "bad id"}, {"row": 4, "id": "e", "program": "nope"}, {"row": 5, "id": "d"}]
    s, d = call("POST", "/api/webdevices", {"devices": rows}, token=tok)
    assert s == 400
    assert any("row 3" in e for e in d["errors"]) and any("row 4" in e and "nope" in e for e in d["errors"])
    assert any("row 5" in e and "twice" in e for e in d["errors"])
    assert "d" not in {x["id"] for x in call("GET", "/api/webdevices", token=tok)[1]["devices"]}

    # A program in use by a software device can't be deleted.
    assert call("DELETE", f"/api/programs/{p['id']}", token=tok)[0] == 409


def test_checkin(aws):
    tok = login()
    upload_package(tok, make_zip("1.0.0"))
    p = program(tok, data={"title": "Hi"})
    call("POST", "/api/webdevices", {"id": "tv-1", "name": "TV", "program_id": p["id"]}, token=tok)
    call("PATCH", "/api/webdevices/tv-1", {"params": {"magfest-lower-third": {"title": "Room 1"}}, "display": {"rotation": 270}}, token=tok)

    # Unknown IDs: a 404 the page recognises (it then shows the enroll code).
    s, d = call("POST", "/web/checkin", {"id": "nope"})
    assert s == 404 and d["unknown"] is True

    env = {"browser": "Chrome 131", "os": "Linux", "screen": {"width": 1920, "height": 1080},
           "render": {"width": 1080, "height": 1920, "rotation": 270}, "visible": True}
    perf = [{"t": time.time() - 10, "fps": 59.8, "frame_p50": 16.7, "frame_p95": 18.1, "js_heap_mb": 42,
             "long_task_pct": 1.5, "long_tasks": 2, "active": [{"layer": 10, "package": "magfest-lower-third", "version": "1.0.0"}]},
            {"t": time.time() - 5, "fps": 60.1, "bogus": 1}]
    s, d = call("POST", "/web/checkin", {"id": "tv-1", "time": time.time(), "env": env, "perf": perf, "content_rev": ""})
    assert s == 200, d
    assert d["name"] == "TV" and d["display"] == {"rotation": 270} and d["reload_rev"] == 0
    assert d["perf_ack"] == perf[1]["t"]
    c = d["content"]
    item = c["layers"][0]["items"][0]
    assert item["url"] == "/packages/magfest-lower-third/1.0.0/" and item["data"] == {"title": "Room 1"}
    assert c["packages"][0]["url"].startswith("https://") and c["rev"] == d["content_rev"]

    # Same rev: no content.
    s, d2 = call("POST", "/web/checkin", {"id": "tv-1", "content_rev": d["content_rev"]})
    assert "content" not in d2 and d2["content_rev"] == d["content_rev"]

    s, v = call("GET", "/api/webdevices/tv-1", token=tok)
    assert v["online"] and v["summary"]["browser"] == "Chrome 131" and v["summary"]["fps"] == 60.1
    assert v["status"]["render"]["rotation"] == 270
    s, pf = call("GET", "/api/webdevices/tv-1/perf", token=tok)
    assert [x.get("fps") for x in pf["samples"]] == [59.8, 60.1]
    assert pf["samples"][0]["js_heap_mb"] == 42 and pf["samples"][0]["long_task_pct"] == 1.5
    assert "bogus" not in pf["samples"][1]

    # Watching the device page makes it check in faster.
    s, d3 = call("POST", "/web/checkin", {"id": "tv-1"})
    assert d3["poll_interval"] == 3

    # Refresh: the number goes up; the page reports it back once reloaded.
    s, v = call("POST", "/api/webdevices/tv-1/reload", token=tok)
    assert v["reload_rev"] == 1 and v["reloaded_rev"] == 0
    s, d = call("POST", "/web/checkin", {"id": "tv-1", "reload_rev": 0})
    assert d["reload_rev"] == 1
    call("POST", "/web/checkin", {"id": "tv-1", "reload_rev": 1})
    assert call("GET", "/api/webdevices/tv-1", token=tok)[1]["reloaded_rev"] == 1

    # Bulk: assign, refresh, remove.
    call("POST", "/api/webdevices", {"id": "tv-2"}, token=tok)
    s, d = call("POST", "/api/webdevices/bulk", {"ids": ["tv-1", "tv-2"], "program_id": "", "reload": True}, token=tok)
    assert s == 200
    devs = {x["id"]: x for x in call("GET", "/api/webdevices", token=tok)[1]["devices"]}
    assert devs["tv-1"]["program_id"] == "" and devs["tv-1"]["reload_rev"] == 2 and devs["tv-2"]["reload_rev"] == 1
    call("POST", "/api/webdevices/bulk", {"ids": ["tv-1", "tv-2"], "delete": True}, token=tok)
    assert call("GET", "/api/webdevices", token=tok)[1]["devices"] == []
    assert call("GET", "/api/webdevices/tv-1/perf", token=tok)[0] == 404


def test_sessions(aws):
    """Several browsers on one ID: each is its own row, with its own details,
    graphs and refresh."""
    tok = login()
    call("POST", "/api/webdevices", {"id": "wall"}, token=tok)
    now = time.time()
    for sid, br, fps in (("s-aaaa", "Chrome 131", 60.0), ("s-bbbb", "Firefox 128", 30.0)):
        s, d = call("POST", "/web/checkin", {"id": "wall", "session": sid, "env": {"browser": br},
                                             "perf": [{"t": now - 5, "fps": fps}]})
        assert s == 200 and d["session"] == sid and d["reload_rev"] == 0
    assert call("POST", "/web/checkin", {"id": "wall", "session": "bad id"})[0] == 400

    s, v = call("GET", "/api/webdevices/wall", token=tok)
    sess = {x["id"]: x for x in v["sessions"]}
    assert set(sess) == {"s-aaaa", "s-bbbb"} and v["online_sessions"] == 2
    assert sess["s-aaaa"]["summary"]["browser"] == "Chrome 131" and sess["s-bbbb"]["summary"]["fps"] == 30.0
    assert sess["s-bbbb"]["status"] == {"browser": "Firefox 128"}
    lst = call("GET", "/api/webdevices", token=tok)[1]["devices"]
    assert len(lst[0]["sessions"]) == 2 and "status" not in lst[0]["sessions"][0]

    # Graphs per browser, not mixed.
    assert [x["fps"] for x in call("GET", "/api/webdevices/wall/perf?session=s-aaaa", token=tok)[1]["samples"]] == [60.0]
    assert [x["fps"] for x in call("GET", "/api/webdevices/wall/perf?session=s-bbbb", token=tok)[1]["samples"]] == [30.0]
    assert call("GET", "/api/webdevices/wall/perf?session=nope", token=tok)[0] == 404

    # Refresh one browser: only it reloads. Refresh the device: both do.
    s, x = call("POST", "/api/webdevices/wall/sessions/s-bbbb/reload", token=tok)
    assert s == 200 and x["reload_rev"] == 1 and x["refreshing"]
    assert call("POST", "/web/checkin", {"id": "wall", "session": "s-aaaa", "reload_rev": 0})[1]["reload_rev"] == 0
    assert call("POST", "/web/checkin", {"id": "wall", "session": "s-bbbb", "reload_rev": 0})[1]["reload_rev"] == 1
    call("POST", "/web/checkin", {"id": "wall", "session": "s-bbbb", "reload_rev": 1})
    call("POST", "/api/webdevices/wall/reload", token=tok)
    v = call("GET", "/api/webdevices/wall", token=tok)[1]
    assert v["refreshing"] and v["reload_rev"] == 1 and v["reloaded_rev"] == 0
    assert call("POST", "/web/checkin", {"id": "wall", "session": "s-aaaa", "reload_rev": 0})[1]["reload_rev"] == 1
    assert call("POST", "/web/checkin", {"id": "wall", "session": "s-bbbb", "reload_rev": 1})[1]["reload_rev"] == 2
    call("POST", "/web/checkin", {"id": "wall", "session": "s-aaaa", "reload_rev": 1})
    call("POST", "/web/checkin", {"id": "wall", "session": "s-bbbb", "reload_rev": 2})
    v = call("GET", "/api/webdevices/wall", token=tok)[1]
    assert not v["refreshing"] and v["reloaded_rev"] == 1

    # Name one; forget the other.
    s, x = call("PATCH", "/api/webdevices/wall/sessions/s-aaaa", {"name": "Stage left"}, token=tok)
    assert s == 200 and x["name"] == "Stage left"
    assert call("DELETE", "/api/webdevices/wall/sessions/s-bbbb", token=tok)[0] == 200
    v = call("GET", "/api/webdevices/wall", token=tok)[1]
    assert [x["id"] for x in v["sessions"]] == ["s-aaaa"] and v["sessions"][0]["name"] == "Stage left"

    # A page from before sessions gets one per address and browser; a
    # probe (the enroll page asking if its ID exists) records nothing.
    s, d = call("POST", "/web/checkin", {"id": "wall"})
    assert d["session"].startswith("legacy-")
    call("POST", "/web/checkin", {"id": "wall", "probe": True})
    assert len(call("GET", "/api/webdevices/wall", token=tok)[1]["sessions"]) == 2

    call("DELETE", "/api/webdevices/wall", token=tok)
    assert call("GET", "/api/webdevices", token=tok)[1]["devices"] == []


def test_sessions_capped(aws, monkeypatch):
    import webdevices
    monkeypatch.setattr(webdevices, "SESSIONS_MAX", 3)
    tok = login()
    call("POST", "/api/webdevices", {"id": "kiosk"}, token=tok)
    for n in range(5):
        call("POST", "/web/checkin", {"id": "kiosk", "session": f"s{n}"})
    ids = {x["id"] for x in call("GET", "/api/webdevices/kiosk", token=tok)[1]["sessions"]}
    assert len(ids) == 3 and "s4" in ids


def test_pairing(aws):
    tok = login()
    s, d = call("POST", "/web/pair", {"env": {"browser": "Firefox 128"}, "id": "kiosk-9"})
    assert s == 200
    code = d["code"]
    assert len(code) == 8
    assert call("GET", f"/web/pair/{code}")[1] == {"device_id": ""}
    assert call("GET", "/web/pair/AAAAAAAA")[0] == 404

    s, lst = call("GET", "/api/webpair", token=tok)
    assert [x["code"] for x in lst["pairs"]] == [code] and lst["pairs"][0]["asked_id"] == "kiosk-9"
    s, v = call("GET", f"/api/webpair/{code.lower()}", token=tok)
    assert v["env"]["browser"] == "Firefox 128"

    # Pick a device that doesn't exist: refused. Create it instead.
    assert call("POST", f"/api/webpair/{code}", {"device_id": "kiosk-9"}, token=tok)[0] == 404
    s, r = call("POST", f"/api/webpair/{code}", {"device_id": "kiosk-9", "create": True, "name": "Kiosk"}, token=tok)
    assert s == 200, r
    assert call("GET", f"/web/pair/{code}")[1] == {"device_id": "kiosk-9"}
    assert call("GET", "/api/webdevices/kiosk-9", token=tok)[1]["name"] == "Kiosk"
    assert call("GET", "/api/webpair", token=tok)[1]["pairs"] == []   # done ones aren't listed

    # A second screen onto the existing device; creating it again is refused.
    code2 = call("POST", "/web/pair", {})[1]["code"]
    assert call("POST", f"/api/webpair/{code2}", {"device_id": "kiosk-9", "create": True}, token=tok)[0] == 409
    assert call("POST", f"/api/webpair/{code2}", {"device_id": "kiosk-9"}, token=tok)[0] == 200


def test_pairing_lists_each_screens_latest_code(aws):
    tok = login()
    env = {"browser": "Edge 159", "os": "Windows", "screen": {"width": 1080, "height": 1920}}

    def ask(**body):
        return call("POST", "/web/pair", {"env": env, **body})[1]["code"]

    def listed():
        return [p["code"] for p in call("GET", "/api/webpair", token=tok)[1]["pairs"]]

    # The same browser reloading, with and without an ID.
    old = ask(session="s-aaaa")
    blank = ask(session="s-aaaa")
    assert listed() == [blank]
    # A player that loses its storage has a new session each time; its ID tells.
    ask(id="room-1", session="s-bbbb")
    room1 = ask(id="room-1", session="s-cccc")
    assert listed() == [room1, blank]
    # Other screens keep their own entries: another ID, another browser with no ID,
    # and pages from before sessions were sent, which can't be told apart.
    room2 = ask(id="room-2")
    other = ask(session="s-dddd")
    legacy = [ask(), ask()]
    assert listed() == [*legacy[::-1], other, room2, room1, blank]
    # A code that's no longer listed still works.
    assert call("GET", f"/api/webpair/{old}", token=tok)[0] == 200
    # Adding the ID takes the screen off the list.
    assert call("POST", "/api/webdevices", {"id": "room-1"}, token=tok)[0] == 200
    assert room1 not in listed()
    # Enrolling a screen doesn't bring its older codes back.
    assert call("POST", f"/api/webpair/{blank}", {"device_id": "room-1"}, token=tok)[0] == 200
    assert listed() == [*legacy[::-1], other, room2]


def test_play_page_is_served(aws):
    s, body = call("GET", "/play")
    assert s == 200 and "/static/play.js" in body
    s, body = call("GET", "/static/play.js")
    assert s == 200 and "web/checkin" in body
