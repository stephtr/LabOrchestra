"""Makes the icon of the server app (the tray app with its server) from the product icon: the same logo with a badge, a small rack of two
units on a gold disc, so that it cannot be mistaken for the dashboard (web app) next to it in a taskbar or Dock. The tray icon itself keeps the
plain logo (icon-32/64.png, icon.ico). Writes server-icon-256.png, server-icon-64.png and server.ico (16 to 256 px: the small sizes get a
bolder badge, since the rack would be lost).    python desktop/LabOrchestra.Tray/Assets/make_server_icon.py   (pip install pillow)"""

from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
GREEN, GOLD, MINT = (14, 77, 58), (227, 178, 60), (94, 234, 212)
SS = 4  # supersampling


def draw(size: int) -> Image.Image:
    """The icon at ``size`` px, drawn large and scaled down."""
    big = size * SS if size >= 64 else 256 * SS
    base = Image.open(HERE / "icon-256.png").convert("RGBA").resize((big, big), Image.LANCZOS)
    d = ImageDraw.Draw(base)
    u = big / 256
    small = size < 48
    r = (66 if small else 56) * u  # radius of the disc
    cx = cy = big - (r + (8 if small else 14) * u)
    d.ellipse([cx - r - 8 * u, cy - r - 8 * u, cx + r + 8 * u, cy + r + 8 * u], fill=GREEN)  # a ring of the icon's green cuts it out
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=GOLD)
    w, h, gap = (0.62 * r, 0.30 * r, 0.12 * r) if not small else (0.66 * r, 0.34 * r, 0.14 * r)
    for k in (-1, 1):  # two units
        top = cy + (k * (h + gap) / 2) - h / 2
        d.rounded_rectangle([cx - w, top, cx + w, top + h], radius=0.14 * r, fill=GREEN)
        light = 0.15 * h
        d.ellipse([cx + w - 0.2 * r - 2 * light, top + h / 2 - light, cx + w - 0.2 * r, top + h / 2 + light], fill=MINT)
        if not small:
            d.rectangle([cx - w + 0.16 * r, top + h / 2 - 0.09 * h, cx - 0.1 * r, top + h / 2 + 0.09 * h], fill=GOLD)
    return base.resize((size, size), Image.LANCZOS)


draw(256).save(HERE / "server-icon-256.png")
draw(64).save(HERE / "server-icon-64.png")
sizes = [16, 24, 32, 48, 64, 128, 256]
frames = [draw(s) for s in sizes]
frames[-1].save(HERE / "server.ico", format="ICO", sizes=[(s, s) for s in sizes], append_images=frames[:-1])
print("server-icon-256.png, server-icon-64.png, server.ico")
