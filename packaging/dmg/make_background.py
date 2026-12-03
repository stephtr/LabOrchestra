"""Makes the picture behind the icons of the macOS disk image (background.png, and background@2x.png for Retina screens) in the look of
laborchestra.com: brand green and gold, Instrument Sans (../installer/fonts, SIL Open Font License). The window is 640 x 400 points; the app
icon sits at (170, 190) and the Applications folder at (470, 190) (see build.py), the arrow is drawn between them. Finder draws the icon names
in black over a custom background, so the picture is light. Both files are committed, so a build needs no Pillow; run this when the look
changes:  python packaging/dmg/make_background.py  (pip install pillow)"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
FONT = HERE.parent / "installer" / "fonts" / "InstrumentSans-Variable.ttf"
GREEN, GOLD, MINT, WHITE = (14, 77, 58), (227, 178, 60), (94, 234, 212), (255, 255, 255)
W, H = 640, 400
APP, FOLDER, ICON_Y = (170, 190), (470, 190), 190


def font(size: float, weight: int, scale: int) -> ImageFont.FreeTypeFont:
    f = ImageFont.truetype(str(FONT), round(size * scale))
    f.set_variation_by_axes([100, weight])
    return f


def draw_at(scale: int) -> Image.Image:
    s = scale
    image = Image.new("RGB", (W * s, H * s), (244, 249, 246))
    # a soft green wash from the top, like the website's hero
    top = Image.new("RGB", (W * s, H * s), (226, 241, 234))
    mask = Image.linear_gradient("L").resize((W * s, H * s)).point(lambda v: 255 - v)
    image.paste(top, (0, 0), mask)
    draw = ImageDraw.Draw(image)

    # header band in the brand green with the name ("Lab" mint, "Orchestra" white)
    band = 84 * s
    draw.rectangle((0, 0, W * s, band), fill=GREEN)
    draw.rectangle((0, band, W * s, band + 3 * s), fill=GOLD)
    brand, size = font(30, 600, s), 30
    lab, orch = "Lab", "Orchestra"
    total = brand.getlength(lab + orch)
    x, y = (W * s - total) / 2, band / 2 - 21 * s
    draw.text((x, y), lab, font=brand, fill=MINT)
    draw.text((x + brand.getlength(lab), y), orch, font=brand, fill=WHITE)

    # the instruction, above the icons' row
    hint = font(17, 500, s)
    line = "Drag LabOrchestra to the Applications folder"
    draw.text(((W * s - hint.getlength(line)) / 2, 112 * s), line, font=hint, fill=GREEN)

    # an arrow between the two icons (their centres are 300 points apart; the icons are 112 wide)
    ax0, ax1, ay = (APP[0] + 78) * s, (FOLDER[0] - 78) * s, ICON_Y * s
    draw.line((ax0, ay, ax1 - 10 * s, ay), fill=GOLD, width=6 * s)
    draw.polygon([(ax1, ay), (ax1 - 24 * s, ay - 16 * s), (ax1 - 24 * s, ay + 16 * s)], fill=GOLD)

    # a footer: what the app is, and that it starts in the menu bar
    foot = font(12.5, 500, s)
    note = "LabOrchestra Server lives in the menu bar. Open the dashboard from there."
    draw.text(((W * s - foot.getlength(note)) / 2, 352 * s), note, font=foot, fill=(86, 118, 105))
    return image


draw_at(1).save(HERE / "background.png")
draw_at(2).save(HERE / "background@2x.png")
print("background.png, background@2x.png")
