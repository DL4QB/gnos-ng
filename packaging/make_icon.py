#!/usr/bin/env python3
# Erzeugt das Symbol der Windows-Verknuepfung (windows/gnos-ng.ico).
#
# Aufruf: python3 packaging/make_icon.py <ziel.ico>
#
# Design: dunkles Terminalfenster, rote Titelleiste mit drei Punkten (passend
# zur roten gnos-Statuszeile), gruener Prompt ">_".  Das Symbol wird beim
# Paketbau erzeugt und liegt nicht im Repository.
#
# Voraussetzung: Pillow (python3 -c "import PIL").
from PIL import Image, ImageDraw, ImageFont
import sys
def draw(n):
    s = 4
    N = n * s
    im = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    r = N * 0.14
    # Gehaeuse
    d.rounded_rectangle([N*0.04, N*0.08, N*0.96, N*0.92], r, fill=(28, 32, 38, 255), outline=(90, 98, 110, 255), width=max(1, int(N*0.025)))
    # Titelleiste
    d.rounded_rectangle([N*0.04, N*0.08, N*0.96, N*0.27], r, fill=(200, 40, 40, 255))
    d.rectangle([N*0.04, N*0.20, N*0.96, N*0.27], fill=(200, 40, 40, 255))
    for i, c in enumerate([(255, 210, 80), (120, 220, 120), (240, 240, 240)]):
        cx = N*(0.15 + i*0.11); cy = N*0.175; rr = N*0.035
        d.ellipse([cx-rr, cy-rr, cx+rr, cy+rr], fill=c)
    # Prompt ">_"
    g = (80, 230, 120, 255)
    w = max(2, int(N*0.07))
    d.line([(N*0.20, N*0.42), (N*0.38, N*0.57), (N*0.20, N*0.72)], fill=g, width=w, joint="curve")
    d.rectangle([N*0.45, N*0.68, N*0.72, N*0.68 + w], fill=g)
    return im.resize((n, n), Image.LANCZOS)
sizes = [16, 24, 32, 48, 64, 128, 256]
imgs = [draw(n) for n in sizes]
if sys.argv[1].lower().endswith(".png"):
    draw(256).save(sys.argv[1], format="PNG")          # Linux-Desktopsymbol
else:
    imgs[-1].save(sys.argv[1], format="ICO", sizes=[(n, n) for n in sizes],
                  append_images=imgs[:-1])
