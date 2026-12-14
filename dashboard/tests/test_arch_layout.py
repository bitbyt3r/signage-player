"""Per-device arch geometry: [display] arch_header, arch_left and arch_right
([x, y, w, h, out_x, out_y]). The dashboard's validate.py and the device's
signage-config must agree on what's allowed, and both must start from the
player's built-in geometry (player/layouts.mjs)."""

import importlib.machinery
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
sys.path.insert(0, str(ROOT / "src"))
import validate  # noqa: E402


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


config = load("signage_config_arch", REPO / "mkosi.extra/usr/lib/signage/signage-config")
HEADER, LEFT, RIGHT = (validate.ARCH_REGIONS[k] for k in ("header", "left", "right"))


def test_defaults_match_the_player():
    src = (REPO / "mkosi.extra/usr/share/signage/player/layouts.mjs").read_text()
    js = {k: [int(n) for n in re.findall(r"-?\d+", rect + "," + out)]
          for k, rect, out in re.findall(r"(\w+): \{ rect: \[([^\]]*)\], out: \[([^\]]*)\] \}", src)}
    assert js == validate.ARCH_REGIONS == config.ARCH_REGIONS
    assert validate.MAX_CANVAS == config.MAX_CANVAS == int(re.search(r"MAX_CANVAS = (\d+)", src)[1])


CASES = [
    # (display table, number of problems)
    ({"layout": "arch"}, 0),
    ({"layout": "arch", "mode": "1920x1080"}, 0),  # built-in geometry: never checked against the mode
    ({"layout": "arch", "arch_header": HEADER}, 0),
    # Overlap on the canvas: fine. The header reaches 60 px into the legs.
    ({"layout": "arch", "arch_header": [0, 0, 2760, 1005, 0, 0]}, 0),
    ({"layout": "arch", "arch_left": [0, 900, 360, 1665, 2760, 0]}, 0),
    # Moved on the output, still inside it.
    ({"layout": "arch", "arch_left": [0, 945, 360, 1620, 3000, 300], "arch_right": [2280, 945, 480, 1620, 3360, 300]}, 0),
    # Off the bottom of the output.
    ({"layout": "arch", "arch_left": [0, 945, 360, 1620, 2760, 600]}, 1),
    # Doesn't fit a smaller mode.
    ({"layout": "arch", "mode": "1920x1080", "arch_header": HEADER}, 3),
    # A rotated 4K output is 2160 wide: the header doesn't fit, nor the legs.
    ({"layout": "arch", "mode": "3840x2160", "rotation": 90, "arch_header": HEADER}, 3),
    # Two regions on the same output pixels.
    ({"layout": "arch", "arch_right": [2280, 945, 480, 1620, 2760, 0]}, 1),
    ({"layout": "arch", "arch_left": [-10, 945, 360, 1620, 2760, 0]}, 1),
    ({"layout": "arch", "arch_left": [0, 945, 0, 1620, 2760, 0]}, 1),
    ({"layout": "arch", "arch_left": [0, 945, 360, 1620, 2760]}, 1),
    ({"layout": "arch", "arch_left": [0, 945, 360.5, 1620, 2760, 0]}, 1),
    ({"layout": "arch", "arch_left": [0, 945, True, 1620, 2760, 0]}, 1),
    # The screen layout ignores the geometry, but it still has to be numbers.
    ({"layout": "screen", "arch_left": [0, 945, 360, 1620, 9000, 0]}, 0),
    ({"layout": "screen", "arch_left": "0,945"}, 1),
]


@pytest.mark.parametrize("disp,n", CASES)
def test_dashboard_and_device_agree(disp, n):
    assert len(validate.arch_geometry(disp)) == n, validate.arch_geometry(disp)
    assert config.check_arch(disp) == validate.arch_geometry(disp)
    errs = config.validate({"display": disp})
    assert len([e for e in errs if "arch_" in e]) == n


def test_settings_check_against_the_stick():
    # The override is checked on top of the stick's display table.
    ok = {"display": {"arch_left": [0, 945, 360, 1620, 2760, 300]}}
    assert validate.settings(ok)[1] == []
    assert validate.settings(ok, {"layout": "arch"})[1] == []
    errs = validate.settings(ok, {"layout": "arch", "mode": "3840x1900"})[1]
    assert errs and "outside the 3840x1900 output" in errs[0]
    # The stick's own geometry is checked when the override changes the mode.
    stick = {"layout": "arch", "arch_header": HEADER}
    assert validate.settings({"display": {"mode": "1920x1080"}}, stick)[1]
    clean, errs = validate.settings({"display": {"arch_header": [0, 0, 2760, 1005, 0, 0]}})
    assert errs == [] and clean["display"]["arch_header"] == [0, 0, 2760, 1005, 0, 0]


def test_display_json_carries_geometry(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUN", tmp_path)
    monkeypatch.setattr(config, "apply_forced_outputs", lambda *a: None)
    monkeypatch.setattr(config, "apply_gpu_performance", lambda *a: None)
    config.apply_display({"display": {"layout": "arch", "arch_left": [0, 900, 360, 1665, 2760, 0]}})
    d = json.loads((tmp_path / "display.json").read_text())
    assert d["layout"] == "arch" and d["mode"] == "3840x2160"
    assert d["arch_left"] == [0, 900, 360, 1665, 2760, 0] and "arch_header" not in d
