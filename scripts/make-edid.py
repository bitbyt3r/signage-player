#!/usr/bin/env python3
"""Write EDIDs for pretend monitors, one per resolution.

    make-edid.py DIR      # DIR is usually /usr/lib/firmware/edid

Used by mkosi.postinst.chroot. A port forced on with [display] force (see
signage-outputs) has no monitor to read an EDID from, and amdgpu turns a
forced port back off unless it has one, so the kernel loads one of these
instead (drm.edid_firmware). Each is a plain EDID 1.4 block for a digital
DisplayPort monitor with one detailed timing, so the forced port comes up
at exactly that mode. The monitor name ("Forced 1080p") shows in wlr-randr
and on the dashboard, so a pretend monitor is easy to tell from a real one.
"""
import os
import sys

# name: (pixel clock kHz, h active, front porch, sync, back porch,
#        v active, front porch, sync, back porch, +hsync, +vsync)
# CTA-861 timings, except 1440p (CVT reduced blanking; there is no CTA one).
MODES = {
    "1280x720": (74250, 1280, 110, 40, 220, 720, 5, 5, 20, True, True),
    "1920x1080": (148500, 1920, 88, 44, 148, 1080, 4, 5, 36, True, True),
    "2560x1440": (241500, 2560, 48, 32, 80, 1440, 3, 5, 33, True, False),
    "3840x2160": (594000, 3840, 176, 88, 296, 2160, 8, 10, 72, True, True),
}

# A 24" 16:9 panel; only the aspect ratio matters.
WIDTH_MM, HEIGHT_MM = 531, 299


def filename(mode):
    return f"signage-{mode}.bin"


def dtd(mode):
    clk, ha, hfp, hs, hbp, va, vfp, vs, vbp, hpos, vpos = MODES[mode]
    hb, vb = hfp + hs + hbp, vfp + vs + vbp
    flags = 0x18 | (0x04 if vpos else 0) | (0x02 if hpos else 0)  # digital separate sync
    return bytes([
        (clk // 10) & 0xFF, (clk // 10) >> 8,
        ha & 0xFF, hb & 0xFF, ((ha >> 8) << 4) | (hb >> 8),
        va & 0xFF, vb & 0xFF, ((va >> 8) << 4) | (vb >> 8),
        hfp & 0xFF, hs & 0xFF, ((vfp & 0xF) << 4) | (vs & 0xF),
        ((hfp >> 8) << 6) | ((hs >> 8) << 4) | ((vfp >> 4) << 2) | (vs >> 4),
        WIDTH_MM & 0xFF, HEIGHT_MM & 0xFF, ((WIDTH_MM >> 8) << 4) | (HEIGHT_MM >> 8),
        0, 0, flags,
    ])


def text_descriptor(tag, text):
    body = text.encode("ascii")[:13]
    if len(body) < 13:
        body += b"\n" + b" " * (12 - len(body))
    return bytes([0, 0, 0, tag, 0]) + body


def edid(mode):
    clk, va = MODES[mode][0], MODES[mode][5]
    mfg = "SGN"
    packed = sum((ord(ch) - 64) << s for ch, s in zip(mfg, (10, 5, 0)))
    b = bytearray()
    b += bytes([0, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0])
    b += packed.to_bytes(2, "big")
    b += (va & 0xFFFF).to_bytes(2, "little")          # product code: the height
    b += (0).to_bytes(4, "little")                    # no serial number
    b += bytes([1, 2026 - 1990])                      # week 1, 2026
    b += bytes([1, 4])                                # EDID 1.4
    b += bytes([0xA5])                                # digital, 8 bpc, DisplayPort
    b += bytes([WIDTH_MM // 10, HEIGHT_MM // 10])     # size in cm
    b += bytes([120])                                 # gamma 2.2
    b += bytes([0x06])                                # sRGB, first timing is native
    b += bytes([0xEE, 0x91, 0xA3, 0x54, 0x4C, 0x99, 0x26, 0x0F, 0x50, 0x54])  # sRGB primaries
    b += bytes([0x20, 0, 0])                          # established: 640x480@60
    b += bytes([1, 1] * 8)                            # no standard timings
    b += dtd(mode)
    # Range limits: 24-75 Hz, 15-140 kHz, up to 600 MHz; no timing formula.
    max_clk = max(60, -(-clk // 10000))
    b += bytes([0, 0, 0, 0xFD, 0, 24, 75, 15, 140, max_clk, 0x01, 0x0A]) + b" " * 6
    b += text_descriptor(0xFC, f"Forced {va}p")
    b += bytes([0, 0, 0, 0x10, 0]) + bytes(13)       # dummy descriptor
    b += bytes([0])                                   # no extension blocks
    b += bytes([(-sum(b)) & 0xFF])
    assert len(b) == 128, len(b)
    return bytes(b)


def main(argv):
    if len(argv) != 2:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    os.makedirs(argv[1], exist_ok=True)
    for mode in MODES:
        path = os.path.join(argv[1], filename(mode))
        with open(path, "wb") as f:
            f.write(edid(mode))
        os.chmod(path, 0o644)
    print(f"make-edid: wrote {len(MODES)} EDIDs to {argv[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
