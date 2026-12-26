"""Generate custom SKYTV HD RED application icon (assets/app.png & multi-res assets/app.ico)."""
import os
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "assets")


def generate() -> None:
    os.makedirs(ASSETS, exist_ok=True)
    sz = 512
    img = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # Outer dark slate card (#202226) with subtle crimson-steel border
    d.rounded_rectangle([16, 16, 496, 496], radius=104, fill=(32, 34, 38, 255), outline=(88, 96, 110, 255), width=8)
    # Inner red-accent glow frame
    d.rounded_rectangle([38, 38, 474, 474], radius=86, fill=(29, 32, 37, 255), outline=(200, 42, 54, 220), width=6)

    # TV screen bezel
    d.rounded_rectangle([76, 128, 436, 362], radius=32, fill=(20, 23, 28, 255), outline=(228, 56, 68, 255), width=12)
    # Screen inner gradient-like bars / broadcast wave
    d.rounded_rectangle([96, 148, 416, 342], radius=18, fill=(28, 35, 46, 255))

    # Broadcast RF signal arcs at top
    d.arc([196, 54, 316, 154], start=205, end=335, fill=(242, 72, 84, 255), width=12)
    d.arc([164, 28, 348, 166], start=210, end=330, fill=(143, 193, 255, 235), width=10)
    d.ellipse([244, 102, 268, 126], fill=(242, 72, 84, 255))

    # Crimson REC dot + "HD" & "RED" emblem inside screen
    d.ellipse([118, 170, 148, 200], fill=(235, 52, 64, 255))
    try:
        font_hd = ImageFont.truetype("C:/Windows/Fonts/segoeuib.ttf", 104)
        font_sub = ImageFont.truetype("C:/Windows/Fonts/segoeuib.ttf", 44)
    except OSError:
        font_hd = ImageFont.load_default()
        font_sub = font_hd

    d.text((262, 226), "HD", fill=(236, 238, 241, 255), font=font_hd, anchor="mm")
    d.rounded_rectangle([156, 386, 356, 444], radius=18, fill=(214, 45, 58, 255))
    d.text((256, 414), "SKY RED", fill=(255, 255, 255, 255), font=font_sub, anchor="mm")

    png_path = os.path.join(ASSETS, "app.png")
    ico_path = os.path.join(ASSETS, "app.ico")
    img.save(png_path, "PNG")
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    img.save(ico_path, format="ICO", sizes=sizes)
    print(f"Generated {png_path} and {ico_path}")


if __name__ == "__main__":
    generate()
