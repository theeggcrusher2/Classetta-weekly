"""Generate Platterdex launch and document icons.

Pure Pillow, 1-bit pixel art in the classic Macintosh System 6/7 idiom.
Run from anywhere; writes PNGs and .icns bundles beside this file.
"""

import struct
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
LOGICAL = 32
SCALE = 16
SIZE = LOGICAL * SCALE

BLACK = 0
WHITE = 1

FONT = {
    "D": ("110", "101", "101", "101", "110"),
    "T": ("111", "010", "010", "010", "010"),
    "1": ("010", "110", "010", "010", "111"),
    "2": ("111", "001", "111", "100", "111"),
}


def _scaled(box):
    return tuple(v * SCALE for v in box)


def _ring(draw, cx, cy, radius):
    """A black disk ring with a white centre and a black spindle hole."""
    box = (cx - radius, cy - radius, cx + radius, cy + radius)
    draw.ellipse(_scaled(box), fill=BLACK)
    inner = radius - 2
    draw.ellipse(_scaled((cx - inner, cy - inner, cx + inner, cy + inner)),
                 fill=WHITE)
    draw.ellipse(_scaled((cx - 1, cy - 1, cx + 1, cy + 1)), fill=BLACK)


def _text(draw, word, x, y):
    for char in word:
        for row, pattern in enumerate(FONT[char]):
            for col, bit in enumerate(pattern):
                if bit == "1":
                    draw.rectangle(_scaled((x + col, y + row,
                                            x + col + 1, y + row + 1)),
                                   fill=BLACK)
        x += 4


def floppy_icon():
    im = Image.new("1", (LOGICAL, LOGICAL), WHITE)
    d = ImageDraw.Draw(im)
    d.rectangle((3, 2, 28, 29), fill=WHITE, outline=BLACK)
    d.rectangle((8, 2, 25, 11), fill=BLACK)
    d.rectangle((10, 3, 20, 9), fill=WHITE)
    d.rectangle((7, 14, 25, 26), fill=WHITE, outline=BLACK)
    d.line((9, 18, 23, 18), fill=BLACK)
    d.line((9, 21, 20, 21), fill=BLACK)
    return im


def cd_icon():
    im = Image.new("1", (LOGICAL, LOGICAL), WHITE)
    d = ImageDraw.Draw(im)
    d.ellipse((2, 2, 29, 29), fill=WHITE, outline=BLACK)
    d.ellipse((6, 6, 25, 25), outline=BLACK)
    d.ellipse((13, 13, 18, 18), fill=BLACK)
    d.arc((4, 4, 27, 27), 200, 300, fill=BLACK)
    return im


def hd_icon():
    im = Image.new("1", (LOGICAL, LOGICAL), WHITE)
    d = ImageDraw.Draw(im)
    d.rectangle((2, 7, 29, 25), fill=WHITE, outline=BLACK)
    d.rectangle((4, 9, 27, 14), outline=BLACK)
    d.line((4, 17, 27, 17), fill=BLACK)
    d.line((4, 20, 22, 20), fill=BLACK)
    d.ellipse((24, 21, 27, 24), fill=BLACK)
    return im


def folder_icon():
    im = Image.new("1", (LOGICAL, LOGICAL), WHITE)
    d = ImageDraw.Draw(im)
    d.polygon([(2, 8), (12, 8), (15, 11), (29, 11), (29, 27), (2, 27)],
              fill=WHITE, outline=BLACK)
    d.line((2, 15, 29, 15), fill=BLACK)
    return im


def app_icon():
    image = Image.new("1", (SIZE, SIZE), WHITE)
    draw = ImageDraw.Draw(image)
    # Two thinner platters behind one large front platter: a stack, not
    # three equal rings. The front hub carries the spindle hole.
    _ring(draw, 10, 21, 6)
    _ring(draw, 23, 21, 6)
    _ring(draw, 16, 13, 10)
    # Rolodex-style index tab over the upper right of the stack.
    draw.rectangle(_scaled((20, 3, 29, 8)), outline=BLACK, fill=WHITE,
                   width=SCALE)
    draw.rectangle(_scaled((23, 4, 27, 5)), fill=BLACK)
    draw.rectangle(_scaled((23, 6, 26, 7)), fill=BLACK)
    return image


def document_icon(number):
    image = Image.new("1", (SIZE, SIZE), WHITE)
    draw = ImageDraw.Draw(image)
    # Folded-corner page.
    draw.polygon([_scaled(p) for p in
                  ((7, 3), (21, 3), (25, 7), (25, 29), (7, 29))],
                 outline=BLACK, fill=WHITE)
    draw.line([_scaled(p) for p in ((21, 3), (21, 7), (25, 7))],
              fill=BLACK, width=SCALE)
    # One platter in front of two thinner ones, with an index tab.
    _ring(draw, 11, 12, 4)
    _ring(draw, 21, 12, 4)
    _ring(draw, 16, 11, 7)
    draw.rectangle(_scaled((18, 4, 23, 6)), outline=BLACK, fill=WHITE,
                   width=SCALE)
    _text(draw, f"DT{number}", 9, 23)
    return image


def png(image, name):
    path = HERE / f"{name}.png"
    image.resize((SIZE, SIZE), Image.Resampling.NEAREST).save(path)
    return path


def icns(images, name):
    """Minimal .icns with PNG entries at 32/128/256/512 px."""
    payload = bytearray()
    for size, code in ((32, b"ic11"), (128, b"ic07"),
                       (256, b"ic08"), (512, b"ic09")):
        resized = images.resize((size, size), Image.Resampling.NEAREST)
        blob = HERE / f"_{name}_{size}.png"
        resized.save(blob)
        data = blob.read_bytes()
        blob.unlink()
        payload += code + struct.pack(">I", len(data) + 8) + data
    header = b"icns" + struct.pack(">I", len(payload) + 8)
    path = HERE / f"{name}.icns"
    path.write_bytes(header + bytes(payload))
    return path


def main():
    art = {"app": app_icon(), "dt1": document_icon(1),
           "dt2": document_icon(2), "floppy": floppy_icon(),
           "cd": cd_icon(), "hd": hd_icon(), "folder": folder_icon()}
    for name, image in art.items():
        print(png(image, name))
        print(icns(image, name))


if __name__ == "__main__":
    main()
