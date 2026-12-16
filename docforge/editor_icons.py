"""Small, resolution-independent ribbon glyphs for Tk on Linux and Windows."""

from __future__ import annotations

from PIL import Image, ImageDraw, ImageTk


# Lines in a 24 x 24 grid. A second color distinguishes the active part of a tool.
_INK = '#34465b'
_BLUE = '#2466be'
_RED = '#c23e49'
_GREEN = '#16835e'
_GOLD = '#d79c16'
_PATHS = {
    'edit': [
        (_INK, (3, 5, 3, 3, 15, 3, 15, 5)),
        (_INK, (9, 3, 9, 18, 5, 18)),
        (_BLUE, (12, 21, 13, 17, 19, 11, 22, 14, 16, 20, 12, 21)),
    ],
    'read': [
        (_BLUE, (3, 5, 8, 5, 12, 7, 16, 5, 21, 5, 21, 18, 16, 18, 12, 20, 8, 18, 3, 18, 3, 5)),
        (_INK, (12, 7, 12, 19)),
    ],
    'highlight': [
        (_INK, (6, 14, 16, 4, 21, 9, 11, 19, 6, 14)),
        (_GOLD, (5, 15, 3, 19, 8, 19, 9, 18)),
        (_GOLD, (3, 22, 19, 22)),
    ],
    'redact': [
        (_INK, (11, 19, 7, 19, 2, 14, 13, 3, 21, 11, 13, 19)),
        (_RED, (7, 9, 15, 17)),
        (_RED, (4, 21, 21, 21)),
    ],
    'undo': [(_BLUE, (9, 4, 3, 10, 9, 16)), (_BLUE, (4, 10, 14, 10, 18, 11, 20, 14, 20, 19))],
    'redo': [(_BLUE, (15, 4, 21, 10, 15, 16)), (_BLUE, (20, 10, 10, 10, 6, 11, 4, 14, 4, 19))],
    'document': [
        (_BLUE, (5, 21, 5, 3, 14, 3, 19, 8, 19, 21, 5, 21)),
        (_BLUE, (14, 3, 14, 8, 19, 8)),
        (_INK, (8, 12, 16, 12)),
        (_INK, (8, 16, 14, 16)),
    ],
    'text': [
        (_INK, (3, 4, 21, 4, 21, 20, 3, 20, 3, 4)),
        (_BLUE, (8, 8, 16, 8)),
        (_BLUE, (12, 8, 12, 16)),
        (_BLUE, (9, 16, 15, 16)),
    ],
    'image': [
        (_BLUE, (3, 4, 21, 4, 21, 20, 3, 20, 3, 4)),
        (_GREEN, (3, 17, 9, 11, 13, 15, 16, 12, 21, 17)),
        (_GOLD, (15, 8, 17, 8)),
    ],
    'line': [(_BLUE, (4, 20, 20, 4)), (_INK, (2, 17, 6, 21)), (_INK, (17, 2, 21, 6))],
    'blank': [
        (_INK, (10, 21, 4, 21, 4, 3, 14, 3, 19, 8, 19, 11)),
        (_GREEN, (16, 13, 16, 21)),
        (_GREEN, (12, 17, 20, 17)),
    ],
    'folder': [
        (_GOLD, (2, 18, 2, 5, 9, 5, 11, 8, 20, 8, 20, 11)),
        (_INK, (2, 19, 5, 11, 22, 11, 19, 19, 2, 19)),
    ],
    'save': [
        ('white', (4, 21, 4, 3, 16, 3, 21, 8, 21, 21, 4, 21)),
        ('white', (8, 3, 8, 9, 16, 9, 16, 3)),
        ('white', (8, 21, 8, 14, 17, 14, 17, 21)),
    ],
    'search': [(_BLUE, (15, 15, 21, 21))],
}


def ribbon_icon(master, name, size):
    factor = 4
    image = Image.new('RGBA', (24 * factor, 24 * factor))
    draw = ImageDraw.Draw(image)
    if name == 'search':
        draw.ellipse((12, 12, 66, 66), outline=_INK, width=7)
    for color, coords in _PATHS[name]:
        draw.line(tuple(value * factor for value in coords), fill=color, width=7, joint='curve')
    return ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS), master=master)
