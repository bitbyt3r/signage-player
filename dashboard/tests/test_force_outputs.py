"""Forcing outputs on with no monitor: the pretend monitors' EDIDs
(scripts/make-edid.py), signage-config's [display] force against a fake
sysfs, and the agent's report of every output."""

import importlib.machinery
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


edid = load("make_edid", REPO / "scripts/make-edid.py")
config = load("signage_config_f", REPO / "mkosi.extra/usr/lib/signage/signage-config")
agent = load("signage_agent_f", ROOT / "agent/signage-agent")


@pytest.mark.parametrize("mode", list(edid.MODES))
def test_edid_block(mode):
    b = edid.edid(mode)
    assert len(b) == 128 and sum(b) % 256 == 0
    assert b[:8] == bytes([0, 255, 255, 255, 255, 255, 255, 0])
    assert b[18:20] == bytes([1, 4]) and b[20] & 0x80  # EDID 1.4, digital
    d = b[54:72]  # the preferred (first) detailed timing
    w, hh = (int(x) for x in mode.split("x"))
    assert d[2] | (d[4] >> 4) << 8 == w
    assert d[5] | (d[7] >> 4) << 8 == hh
    clk = (d[0] | d[1] << 8) * 10
    htot = w + (d[3] | (d[4] & 15) << 8)
    vtot = hh + (d[6] | (d[7] & 15) << 8)
    assert 59.9 < clk * 1000 / (htot * vtot) < 60.1
    assert f"Forced {hh}p".encode() in b


def test_edid_modes_match_config():
    assert tuple(edid.MODES) == config.FORCE_MODES
    import sys
    sys.path.insert(0, str(ROOT / "src"))
    import validate
    assert validate.settings({"display": {"force": ["DP-1", "DP-3"], "force_mode": "2560x1440"}})[1] == []
    assert validate.settings({"display": {"force": ["DP 1"]}})[1]
    assert validate.settings({"display": {"force_mode": "800x600"}})[1]
    assert validate.FORCE_MODES == config.FORCE_MODES


def test_validate():
    ok = {"display": {"force": ["DP-1", "DP-2", "DP-3"], "force_mode": "3840x2160"}}
    assert config.validate(ok) == []
    assert config.validate({"display": {"force": []}}) == []
    assert config.validate({"display": {"force": ["DP-1", "DP-1"]}})
    assert config.validate({"display": {"force": "DP-1"}})
    assert config.validate({"display": {"force_mode": "1024x768"}})


@pytest.fixture
def sysfs(tmp_path, monkeypatch):
    root = tmp_path / "sys"
    for n in ("card1-DP-1", "card1-DP-2", "card1-DP-3", "card1-Writeback-1"):
        p = root / "class/drm" / n
        p.mkdir(parents=True)
        (p / "status").write_text("disconnected\n")
        (p / "edid").write_bytes(b"")
    (root / "class/drm/card1-DP-1/status").write_text("connected\n")
    (root / "class/drm/card1-DP-1/edid").write_bytes(b"\0" * 128)
    param = root / "module/drm/parameters/edid_firmware"
    param.parent.mkdir(parents=True)
    param.write_text("\n")
    run = tmp_path / "run"
    run.mkdir()
    monkeypatch.setattr(config, "SYSFS", root)
    monkeypatch.setattr(config, "FORCED", run / "forced-outputs.json")
    monkeypatch.setattr(config, "write", lambda path, text, mode=0o644: Path(path).write_text(text))
    monkeypatch.setattr(agent, "SYSFS", root)
    monkeypatch.setattr(agent, "RUN", run)
    return root


def status(root, n):
    return (root / f"class/drm/card1-{n}/status").read_text()


def test_force_and_release(sysfs):
    fw = sysfs / "module/drm/parameters/edid_firmware"
    config.apply_forced_outputs(["DP-2", "DP-3", "HDMI-A-1"], "1920x1080")
    # The EDID goes in before the port is forced: amdgpu reads it then.
    assert fw.read_text() == "DP-2:edid/signage-1920x1080.bin,DP-3:edid/signage-1920x1080.bin,HDMI-A-1:edid/signage-1920x1080.bin"
    assert status(sysfs, "DP-2") == "on" and status(sysfs, "DP-3") == "on"
    assert status(sysfs, "DP-1") == "connected\n"  # untouched
    st = json.loads(config.FORCED.read_text())
    assert st["outputs"] == ["DP-2", "DP-3"] and st["missing"] == ["HDMI-A-1"]

    ports = {p["name"]: p for p in agent.ports()}
    assert list(ports) == ["DP-1", "DP-2", "DP-3", "HDMI-A-1"]  # no Writeback
    assert ports["DP-1"]["edid"] and not ports["DP-1"]["forced"]
    assert ports["DP-2"]["forced"] and ports["HDMI-A-1"]["status"] == "missing"

    config.apply_forced_outputs(["DP-2"], "1920x1080")
    assert status(sysfs, "DP-3") == "detect"
    assert fw.read_text() == "DP-2:edid/signage-1920x1080.bin"

    config.apply_forced_outputs([], "1920x1080")
    assert status(sysfs, "DP-2") == "detect"
    assert fw.read_text() == "none:none"
    assert json.loads(config.FORCED.read_text())["outputs"] == []

    # Nothing forced before or now: leave the kernel alone.
    config.FORCED.unlink()
    fw.write_text("untouched")
    config.apply_forced_outputs([], "1920x1080")
    assert fw.read_text() == "untouched" and not config.FORCED.exists()


def test_display_json_carries_force(sysfs, tmp_path, monkeypatch):
    out = tmp_path / "run2"
    out.mkdir()
    monkeypatch.setattr(config, "RUN", out)
    config.apply_display({"display": {"force": ["DP-3"], "force_mode": "1280x720"}})
    d = json.loads((out / "display.json").read_text())
    assert d["force"] == ["DP-3"] and d["force_mode"] == "1280x720"
    assert status(sysfs, "DP-3") == "on"
