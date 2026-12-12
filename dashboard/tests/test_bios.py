"""BIOS settings: the agent against a fake firmware-attributes tree shaped
like think-lmi's, and the dashboard's handling of reports and commands."""

import importlib.machinery
import importlib.util
import sys
from pathlib import Path

import pytest

from test_api import aws, call, enroll, login  # noqa: F401  (aws is a fixture)

ROOT = Path(__file__).resolve().parents[1]


def write(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text + "\n")


def fake_thinklmi(root, admin_password=False):
    d = root / "fw/thinklmi"
    attrs = d / "attributes"
    for name, value, possible in (
        ("AfterPowerLoss", "Power Off", "Power On;Power Off;Last State"),
        ("WakeOnLAN", "Automatic", "Primary;Automatic;Disabled"),
        ("BootOrder", "USB HDD:NVMe0", "USB FDD:ATAPI CD0:USB HDD:NVMe0:PCI LAN"),
        ("BootUpNumLockStatus", "On", "Off;On"),
    ):
        write(attrs / name / "current_value", value)
        write(attrs / name / "display_name", name)
        write(attrs / name / "possible_values", possible)
        write(attrs / name / "type", "enumeration" if ";" in possible else "string")
    write(attrs / "pending_reboot", "0")
    write(attrs / "save_settings", "single")
    admin = d / "authentication/Admin"
    write(admin / "is_enabled", "1" if admin_password else "0")
    write(admin / "role", "bios-admin")
    write(admin / "current_password", "")
    write(root / "dmi/sys_vendor", "LENOVO")
    write(root / "dmi/product_name", "10VGS0A100")
    write(root / "dmi/product_version", "ThinkCentre M715q")
    write(root / "dmi/product_serial", "MJ0ABCDE")
    write(root / "dmi/bios_version", "M1MKT4AA")
    return d


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setenv("SIGNAGE_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("SIGNAGE_RUN", str(tmp_path / "run"))
    monkeypatch.setenv("SIGNAGE_AGENT_DRY_RUN", "1")
    monkeypatch.setenv("SIGNAGE_FW_ATTRS", str(tmp_path / "fw"))
    monkeypatch.setenv("SIGNAGE_DMI", str(tmp_path / "dmi"))
    loader = importlib.machinery.SourceFileLoader("signage_agent_bios", str(ROOT / "agent/signage-agent"))
    spec = importlib.util.spec_from_loader("signage_agent_bios", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_read(tmp_path, agent):
    fake_thinklmi(tmp_path)
    info = agent.bios_read()
    assert info["available"] and info["driver"] == "thinklmi"
    assert info["hardware"]["model"] == "ThinkCentre M715q"
    assert info["hardware"]["serial"] == "MJ0ABCDE"
    by = {a["name"]: a for a in info["attributes"]}
    assert set(by) == {"AfterPowerLoss", "WakeOnLAN", "BootOrder", "BootUpNumLockStatus"}  # files skipped
    assert by["AfterPowerLoss"]["options"] == ["Power On", "Power Off", "Last State"]
    assert by["BootOrder"]["type"] == "boot-order"
    assert by["BootOrder"]["choices"] == ["USB HDD", "NVMe0", "USB FDD", "ATAPI CD0", "PCI LAN"]
    assert info["auth"]["Admin"]["enabled"] is False and info["pending_reboot"] is False


def test_serial_placeholder_dropped(tmp_path, agent):
    fake_thinklmi(tmp_path)
    (tmp_path / "dmi/product_serial").write_text("System Serial Number\n")
    assert "serial" not in agent.hardware()


def test_unavailable(tmp_path, agent):
    write(tmp_path / "dmi/sys_vendor", "LENOVO")
    info = agent.bios_read()
    assert info["available"] is False and "think-lmi" in info["reason"]


def test_set(tmp_path, agent):
    d = fake_thinklmi(tmp_path)
    ok, out = agent.bios_set({"AfterPowerLoss": "Power On", "BootOrder": "NVMe0:PCI LAN", "WakeOnLAN": "Automatic"})
    assert ok, out
    assert (d / "attributes/AfterPowerLoss/current_value").read_text() == "Power On"
    assert (d / "attributes/BootOrder/current_value").read_text() == "NVMe0:PCI LAN"
    assert "AfterPowerLoss: Power Off -> Power On" in out and "WakeOnLAN" not in out  # unchanged skipped
    assert "next reboot" in out

    # Validation happens before anything is written.
    for bad in ({"AfterPowerLoss": "Sometimes"}, {"BootOrder": "NVMe0:NVMe0"}, {"BootOrder": "Floppy"},
                {"Nope": "x"}, {"WakeOnLAN": "Primary,x"}):
        ok, out = agent.bios_set({**bad, "BootUpNumLockStatus": "Off"})
        assert not ok and out.startswith("nothing changed"), bad
    assert (d / "attributes/BootUpNumLockStatus/current_value").read_text().strip() == "On"


def test_set_with_supervisor_password(tmp_path, agent, monkeypatch):
    d = fake_thinklmi(tmp_path, admin_password=True)
    ok, out = agent.bios_set({"AfterPowerLoss": "Power On"})
    assert not ok and "supervisor password" in out
    assert (d / "attributes/AfterPowerLoss/current_value").read_text().strip() == "Power Off"

    seen = []
    real = Path.write_text

    def spy(self, text, *a, **kw):
        if self.name == "current_password":
            seen.append(text)
        return real(self, text, *a, **kw)
    monkeypatch.setattr(Path, "write_text", spy)
    ok, out = agent.bios_set({"AfterPowerLoss": "Power On"}, "s3cret")
    assert ok, out
    assert seen == ["s3cret", ""]  # given to the driver, then cleared

    # A wrong password (the driver answers EACCES) stops at the first setting.
    def denied(self, text, *a, **kw):
        if self.name == "current_value":
            raise PermissionError(13, "Permission denied")
        return real(self, text, *a, **kw)
    monkeypatch.setattr(Path, "write_text", denied)
    ok, out = agent.bios_set({"WakeOnLAN": "Disabled", "BootUpNumLockStatus": "Off"}, "wrong")
    assert not ok and "wrong BIOS supervisor password" in out and "BootUpNumLockStatus" not in out


def test_dashboard_bios(aws):  # noqa: F811
    did, tok = enroll()
    token = login()
    report = {"available": True, "driver": "thinklmi", "hash": "abc123", "hardware": {"model": "ThinkCentre M715q"},
              "attributes": [{"name": "AfterPowerLoss", "type": "enumeration", "value": "Power Off",
                              "options": ["Power On", "Power Off"]}]}
    s, r = call("POST", "/device/checkin", {"status": {"hardware": {"model": "ThinkCentre M715q", "serial": "MJ0ABCDE"}},
                                            "bios": report},
                device=(did, tok))
    assert s == 200 and r["bios_hash"] == "abc123"
    s, d = call("GET", f"/api/devices/{did}", token=token)
    assert d["bios"]["attributes"][0]["name"] == "AfterPowerLoss"
    assert d["summary"]["hardware"]["model"] == "ThinkCentre M715q"
    assert d["summary"]["hardware"]["serial"] == "MJ0ABCDE"

    # Bad names, values and passwords are refused, on one device or in bulk.
    for args in ({"changes": {}}, {"changes": {"A,B": "x"}}, {"changes": {"A": "x;y"}}, {"changes": {"A": ""}},
                 {"changes": {"A": "x"}, "password": "a\nb"}, {"changes": {"../x": "y"}}):
        assert call("POST", f"/api/devices/{did}/commands", {"type": "bios-set", "args": args}, token)[0] == 400, args
        assert call("POST", "/api/devices/bulk", {"ids": [did], "command": "bios-set", "args": args}, token)[0] == 400

    # The password reaches the device once and is never shown to the browser.
    s, cmd = call("POST", f"/api/devices/{did}/commands", {"type": "bios-set", "args": {
        "changes": {"AfterPowerLoss": "Power On"}, "password": "s3cret", "reboot": True, "extra": 1}}, token)
    assert s == 200 and "password" not in cmd["args"] and "extra" not in cmd["args"]
    s, d = call("GET", f"/api/devices/{did}", token=token)
    assert "password" not in d["commands"][0]["args"]
    s, r = call("POST", "/device/checkin", {}, device=(did, tok))
    [c] = r["commands"]
    assert c["args"] == {"changes": {"AfterPowerLoss": "Power On"}, "password": "s3cret", "reboot": True}
    import common
    stored = common.loads(common.get(f"DEVICE#{did}", f"CMD#{c['id']}")["data"])
    assert "password" not in stored["args"]

    # Bulk to several devices.
    did2, _ = enroll("52:54:00:00:00:02")
    s, b = call("POST", "/api/devices/bulk", {"ids": [did, did2], "command": "bios-set",
                                               "args": {"changes": {"AfterPowerLoss": "Last State"}, "password": "pw"}}, token)
    assert s == 200 and len(b["commands"]) == 2 and all("password" not in x["args"] for x in b["commands"])


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))


def test_agent_round_trip(tmp_path, monkeypatch):
    """The agent reports its BIOS once, the dashboard queues a change, the agent applies it."""
    from test_agent_e2e import free_port, http  # noqa: E402
    import os
    import subprocess
    import time
    import urllib.request
    port, moto_port = free_port(), free_port()
    env = dict(os.environ, DEV_QUIET="1")
    for k in ("AWS_ENDPOINT_URL", "ADMIN_PASSWORD", "ENROLL_TOKEN", "TABLE", "BUCKET", "WS_URL"):
        env.pop(k, None)
    p = subprocess.Popen([sys.executable, str(ROOT / "scripts/dev_server.py"), "--port", str(port),
                          "--moto-port", str(moto_port)], env=env)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/", timeout=1)
                break
            except OSError:
                time.sleep(0.2)
        state = tmp_path / "state"
        (state / "agent").mkdir(parents=True)
        (tmp_path / "run").mkdir()
        (state / "config.toml").write_text(f'[dashboard]\nurl = "{base}"\nenroll_token = "dev-enroll-token-0000"\n')
        for k, v in {"SIGNAGE_STATE": state, "SIGNAGE_RUN": tmp_path / "run", "SIGNAGE_AGENT_DRY_RUN": "1",
                     "SIGNAGE_FW_ATTRS": tmp_path / "fw", "SIGNAGE_DMI": tmp_path / "dmi"}.items():
            monkeypatch.setenv(k, str(v))
        d = fake_thinklmi(tmp_path)
        loader = importlib.machinery.SourceFileLoader("signage_agent_rt", str(ROOT / "agent/signage-agent"))
        spec = importlib.util.spec_from_loader("signage_agent_rt", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        agent = mod.Agent()
        agent.refresh_bios()

        def cycle():
            url, token = agent.dashboard()
            ident = agent.identity(url, token)
            body = {}
            real = mod.http_json

            def spy(u, b, **kw):
                body.update(b)
                return real(u, b, **kw)
            mod.http_json = spy
            try:
                agent.handle(agent.checkin(url, ident), ident)
            finally:
                mod.http_json = real
            return ident, body

        ident, body = cycle()
        assert "bios" in body
        assert cycle()[1].get("bios") is None  # acknowledged: not resent
        tok = http("POST", f"{base}/api/login", {"password": "dev-password-123"})["token"]
        did = ident["device_id"]
        dev = http("GET", f"{base}/api/devices/{did}", token=tok)
        assert dev["bios"]["driver"] == "thinklmi"
        http("POST", f"{base}/api/devices/{did}/commands",
             {"type": "bios-set", "args": {"changes": {"AfterPowerLoss": "Last State"}}}, tok)
        cycle()
        deadline = time.time() + 10
        while not agent.results and time.time() < deadline:
            time.sleep(0.05)
        assert (d / "attributes/AfterPowerLoss/current_value").read_text() == "Last State"
        _, body = cycle()
        assert body["bios"]  # the new values are reported
        dev = http("GET", f"{base}/api/devices/{did}", token=tok)
        cmd = next(c for c in dev["commands"] if c["type"] == "bios-set")
        assert cmd["state"] == "done", cmd
        assert next(a for a in dev["bios"]["attributes"] if a["name"] == "AfterPowerLoss")["value"] == "Last State"
    finally:
        p.terminate()
        p.wait()
