#!/usr/bin/env python3
"""Write a cursor theme whose cursors are all one transparent pixel.

    blank-cursor.py DIR     # DIR is <theme>/cursors

Used by mkosi.postinst.chroot so the sign never shows a mouse pointer. The
Xcursor format: a file header, a table of contents, then one image chunk
(little endian throughout).
"""
import os
import struct
import sys

# Names cage asks for ("default", or "left_ptr" in older versions) plus the
# CSS cursor names Firefox and GTK look up, so nothing falls back to a
# visible built-in arrow.
NAMES = """default left_ptr arrow top_left_arrow pointer hand1 hand2 text xterm
ibeam wait watch progress left_ptr_watch crosshair cross move fleur grab
grabbing not-allowed no-drop help question_arrow context-menu cell copy alias
all-scroll col-resize row-resize n-resize s-resize e-resize w-resize ne-resize
nw-resize se-resize sw-resize ew-resize ns-resize nesw-resize nwse-resize
sb_h_double_arrow sb_v_double_arrow vertical-text zoom-in zoom-out""".split()

IMAGE, SIZE = 0xFFFD0002, 24


def blank():
    toc_pos = 16 + 12
    header = struct.pack("<4sIII", b"Xcur", 16, 0x10000, 1)
    toc = struct.pack("<III", IMAGE, SIZE, toc_pos)
    # chunk header size, type, nominal size, version, width, height,
    # hotspot x, y, delay; then width*height ARGB pixels (0 = transparent).
    chunk = struct.pack("<IIIIIIIII", 36, IMAGE, SIZE, 1, 1, 1, 0, 0, 0) + struct.pack("<I", 0)
    return header + toc + chunk


def main(d):
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "default"), "wb") as f:
        f.write(blank())
    for n in NAMES[1:]:
        p = os.path.join(d, n)
        if os.path.lexists(p):
            os.remove(p)
        os.symlink("default", p)
    with open(os.path.join(os.path.dirname(d.rstrip("/")), "index.theme"), "w") as f:
        f.write("[Icon Theme]\nName=Signage blank\nComment=Every cursor is invisible\n")


if __name__ == "__main__":
    main(sys.argv[1])
