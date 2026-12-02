"""Makes the pictures of the Windows installer (wizard-large.bmp, wizard-small.bmp) from the app icon. They are committed, so a build needs no
Pillow; run this when the icon changes:  python packaging/installer/make_images.py   (needs `pip install pillow`)"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
ICON = HERE.parent.parent / "desktop" / "LabOrchestra.Tray" / "Assets" / "icon-256.png"
# the colours of the client (client/src/styles.css: brand, gold) and of the website's headline: white, then gold
GREEN, GOLD, WHITE = (14, 77, 58), (227, 178, 60), (255, 255, 255)
FONTS = [("/System/Library/Fonts/Helvetica.ttc", 1), ("C:/Windows/Fonts/segoeuib.ttf", 0), ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0)]  # bold


def font(size: int):
    for candidate, index in FONTS:
        try:
            return ImageFont.truetype(candidate, size, index=index)
        except OSError:
            continue
    return ImageFont.load_default(size)


icon = Image.open(ICON).convert("RGBA")

# 164 x 314 at 100 % (the wizard scales it for other sizes: made at twice the size for sharpness, 328 x 628 is accepted by Inno Setup 6)
large = Image.new("RGB", (164 * 2, 314 * 2), GREEN)
draw = ImageDraw.Draw(large)
logo = icon.resize((200, 200), Image.LANCZOS)
large.paste(logo, ((large.width - 200) // 2, 100), logo)
lines = [("LabOrchestra", 44, 322, WHITE), ("Orchestrate", 36, 402, WHITE), ("your lab,", 36, 444, WHITE), ("without", 36, 498, GOLD), ("the tangle.", 36, 540, GOLD)]
for text, size, y, colour in lines:
    f = font(size)
    width = draw.textlength(text, font=f)
    draw.text(((large.width - width) / 2, y), text, font=f, fill=colour)
large.save(HERE / "wizard-large.bmp")

small = Image.new("RGB", (55 * 2, 55 * 2), (255, 255, 255))
logo = icon.resize((96, 96), Image.LANCZOS)
small.paste(logo, ((small.width - 96) // 2, (small.height - 96) // 2), logo)
small.save(HERE / "wizard-small.bmp")
print("wizard-large.bmp, wizard-small.bmp")
