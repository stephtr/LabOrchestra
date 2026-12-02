"""Makes the pictures of the Windows installer (wizard-large.bmp, wizard-small.bmp) in the look of laborchestra.com: the brand green, the name
with "Lab" in mint, the headline in Instrument Sans (fonts/, SIL Open Font License) with tight letter spacing, white then gold. They are
committed, so a build needs no Pillow; run this when the icon or the look changes:  python packaging/installer/make_images.py  (pip install pillow)"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
ICON = HERE.parent.parent / "desktop" / "LabOrchestra.Tray" / "Assets" / "icon-256.png"  # the plain logo: the installer is LabOrchestra's, only the shortcuts carry the server icon
FONT = HERE / "fonts" / "InstrumentSans-Variable.ttf"
# as on the website (and client/src/styles.css): brand green, gold, mint, white
GREEN, GOLD, MINT, WHITE, MUTED = (14, 77, 58), (227, 178, 60), (94, 234, 212), (255, 255, 255), (163, 181, 173)
SCALE = 2  # drawn at twice the wizard's 100 % size; Inno Setup scales it down where needed


def font(size: int, weight: int = 600) -> ImageFont.FreeTypeFont:
    f = ImageFont.truetype(str(FONT), size * SCALE)
    f.set_variation_by_axes([100, weight])
    return f


def text(draw: ImageDraw.ImageDraw, x: float, y: float, parts, f: ImageFont.FreeTypeFont, tracking: float) -> float:
    """Draws parts [(text, colour)] from x with the website's letter spacing (em); returns the width. Kerning stays: each letter is placed
    where the text before it ends."""
    whole = "".join(t for t, _ in parts)
    em = f.size
    at = 0
    for piece, colour in parts:
        for ch in piece:
            left = f.getlength(whole[:at]) + at * tracking * em
            draw.text((x + left, y), ch, font=f, fill=colour)
            at += 1
    return f.getlength(whole) + (len(whole) - 1) * tracking * em


def width(parts, f, tracking) -> float:
    whole = "".join(t for t, _ in parts)
    return f.getlength(whole) + (len(whole) - 1) * tracking * f.size


icon = Image.open(ICON).convert("RGBA")
W, H, MARGIN = 164 * SCALE, 314 * SCALE, 20 * SCALE

# the large picture: on the left of the welcome and the last page
large = Image.new("RGB", (W, H), GREEN)
draw = ImageDraw.Draw(large)

# the name as in the website's header: "Lab" in mint, "Orchestra" in white
brand = [("Lab", MINT), ("Orchestra", WHITE)]
size = 22
while width(brand, font(size), -0.02) > W - 2 * MARGIN:
    size -= 1
text(draw, MARGIN, MARGIN, brand, font(size), -0.02)

# the icon's pattern, large, in the free middle: it stands on its own green
mark = icon.resize((120 * SCALE, 120 * SCALE), Image.LANCZOS)
large.paste(mark, ((W - mark.width) // 2, 62 * SCALE), mark)

# the headline, as large as the column allows, set like the website's h1 (weight 600, -0.045 em, line height 0.98)
lines = [[("Orchestrate", WHITE)], [("your lab,", WHITE)], [("without", GOLD)], [("the tangle.", GOLD)]]
size = 40
while size > 10 and max(width(line, font(size), -0.045) for line in lines) > W - 2 * MARGIN:
    size -= 1
headline = font(size)
step = size * SCALE * 0.98 * 1.06
y = H - MARGIN - 6 * SCALE - step * len(lines)
for line in lines:
    text(draw, MARGIN, y, line, headline, -0.045)
    y += step
large.save(HERE / "wizard-large.bmp")

# the small one, top right of the other pages: the icon alone, on white as the page is
small = Image.new("RGB", (55 * SCALE, 55 * SCALE), WHITE)
logo = icon.resize((48 * SCALE, 48 * SCALE), Image.LANCZOS)
small.paste(logo, ((small.width - logo.width) // 2, (small.height - logo.height) // 2), logo)
small.save(HERE / "wizard-small.bmp")
print(f"wizard-large.bmp (headline {size} px), wizard-small.bmp")
