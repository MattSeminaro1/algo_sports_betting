"""Rasterize favicon.svg to PNGs and pack them into a favicon.ico.

Playwright (already a dependency here) does the rasterizing; the .ico is a
standard PNG-payload icon, which Windows and every current browser read.
"""
import pathlib
import struct
import sys

from playwright.sync_api import sync_playwright

static = pathlib.Path(sys.argv[1])
svg = (static / "favicon.svg").read_text(encoding="utf-8")
sizes = [16, 32, 48, 180]
pngs = {}

with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    for size in sizes:
        pg = b.new_page(viewport={"width": size, "height": size}, device_scale_factor=1)
        pg.set_content(
            f'<body style="margin:0;background:transparent">'
            f'<div style="width:{size}px;height:{size}px">{svg}</div></body>'
        )
        pngs[size] = pg.screenshot(omit_background=True)
        pg.close()
    b.close()

(static / "apple-touch-icon.png").write_bytes(pngs[180])

ico_sizes = [16, 32, 48]
entries, offset = [], 6 + 16 * len(ico_sizes)
for size in ico_sizes:
    data = pngs[size]
    entries.append((size, data, offset))
    offset += len(data)

out = bytearray(struct.pack("<HHH", 0, 1, len(ico_sizes)))
for size, data, off in entries:
    # width/height 0 means 256; ours are all < 256 so the byte is the size.
    out += struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(data), off)
for _, data, _ in entries:
    out += data
(static / "favicon.ico").write_bytes(bytes(out))
print("wrote favicon.ico", len(out), "bytes; apple-touch-icon.png", len(pngs[180]), "bytes")
