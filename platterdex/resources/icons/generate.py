"""Generate the bundled 32-bit default icons.

The originals were 1-bit line art. These are classic System 7-style colour
icons drawn at 4x and downsampled, so Qt gets a real 32-bit pixmap rather
than a black-and-white mask. Run with ``python3 generate.py`` to rebuild
the PNGs in this directory.
"""

from pathlib import Path

from PIL import Image, ImageDraw

SCALE = 4
SIZE = 32
P = SIZE * SCALE

OUTLINE = (26, 26, 26, 255)
WHITE = (255, 255, 255, 255)


def canvas():
    im = Image.new("RGBA", (P, P), (0, 0, 0, 0))
    return im, ImageDraw.Draw(im)


def box(d, xy, fill, outline=OUTLINE, width=1):
    d.rectangle([v * SCALE for v in xy], fill=fill,
                outline=outline, width=width * SCALE)


def poly(d, pts, fill, outline=OUTLINE):
    scaled = [(x * SCALE, y * SCALE) for x, y in pts]
    d.polygon(scaled, fill=fill)
    d.line(scaled + [scaled[0]], fill=outline, width=SCALE, joint="curve")


def ellipse(d, xy, fill, outline=OUTLINE, width=1):
    d.ellipse([v * SCALE for v in xy], fill=fill,
              outline=outline, width=width * SCALE)


def save(im, name):
    im.resize((SIZE, SIZE), Image.Resampling.LANCZOS).save(
        Path(__file__).parent / f"{name}.png")


def folder():
    im, d = canvas()
    blue = (74, 134, 200, 255)
    light = (111, 168, 220, 255)
    poly(d, [(3, 8), (12, 8), (15, 11), (29, 11), (29, 27), (3, 27)], blue)
    poly(d, [(3, 8), (12, 8), (15, 11), (29, 11), (29, 14), (3, 14)], light)
    save(im, "folder")


def hd():
    im, d = canvas()
    top = (214, 214, 214, 255)
    body = (166, 166, 166, 255)
    front = (104, 104, 104, 255)
    box(d, (3, 6, 29, 25), body)
    box(d, (3, 6, 29, 10), top)
    box(d, (3, 21, 29, 25), front)
    box(d, (6, 8, 26, 9), (120, 120, 120, 255))
    ellipse(d, (24, 22, 27, 25), (64, 200, 96, 255))
    save(im, "hd")


def cd():
    im, d = canvas()
    disc = (192, 200, 208, 255)
    shine = (224, 230, 236, 255)
    ellipse(d, (3, 3, 29, 29), disc)
    ellipse(d, (8, 8, 24, 24), shine, outline=(128, 136, 144, 255))
    ellipse(d, (13, 13, 19, 19), (80, 88, 96, 255))
    save(im, "cd")


def floppy():
    im, d = canvas()
    shell = (58, 74, 106, 255)
    label = (245, 245, 235, 255)
    shutter = (176, 180, 188, 255)
    box(d, (4, 3, 28, 29), shell)
    box(d, (10, 3, 23, 12), shutter)
    box(d, (7, 16, 25, 27), label)
    box(d, (9, 19, 23, 20), (120, 140, 180, 255))
    box(d, (9, 22, 20, 23), (120, 140, 180, 255))
    save(im, "floppy")


def app():
    im, d = canvas()
    face = (198, 198, 198, 255)
    poly(d, [(16, 2), (30, 16), (16, 30), (2, 16)], face)
    poly(d, [(16, 2), (30, 16), (16, 16)], (224, 224, 224, 255), outline=None)
    save(im, "app")


def document(name, stripe):
    im, d = canvas()
    poly(d, [(7, 2), (23, 2), (27, 6), (27, 30), (7, 30)], WHITE)
    poly(d, [(23, 2), (27, 6), (23, 6)], (210, 210, 210, 255))
    box(d, (7, 2, 27, 7), stripe, outline=None)
    for y in (12, 17, 22):
        d.line([(11 * SCALE, y * SCALE), (23 * SCALE, y * SCALE)],
               fill=(150, 150, 150, 255), width=SCALE)
    save(im, name)


if __name__ == "__main__":
    folder()
    hd()
    cd()
    floppy()
    app()
    document("dt1", (64, 150, 96, 255))
    document("dt2", (48, 110, 190, 255))
