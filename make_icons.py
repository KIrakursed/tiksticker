# -*- coding: utf-8 -*-
"""Генерация иконок TikSticker (PWA + apple-touch). Запуск: python make_icons.py"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

STATIC = Path(__file__).resolve().parent / "static"
ICONS = STATIC / "icons"
ICONS.mkdir(parents=True, exist_ok=True)

CYAN, PINK = (37, 244, 238), (254, 44, 85)


def gradient_base(size: int, pad: float = 0.0) -> Image.Image:
    """Вертикальный градиент циан→розовый с закруглёнными углами."""
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = Image.new("RGB", (1, size))
    for y in range(size):
        t = y / max(size - 1, 1)
        grad.putpixel((0, y), tuple(round(c + (p - c) * t) for c, p in zip(CYAN, PINK)))
    grad = grad.resize((size, size))
    mask = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(mask)
    inset = round(size * pad)
    d.rounded_rectangle([inset, inset, size - 1 - inset, size - 1 - inset],
                        radius=round((size - 2 * inset) * 0.22), fill=255)
    im.paste(grad, (0, 0), mask)
    return im


def draw_logo(im: Image.Image, icon_ratio: float = 0.52) -> Image.Image:
    size = im.size[0]
    d = ImageDraw.Draw(im)
    font = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", round(size * icon_ratio))
    text = "TS"
    bbox = d.textbbox((0, 0), text, font=font)
    w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x, y = (size - w) / 2 - bbox[0], (size - h) / 2 - bbox[1]
    # лёгкая тень для читаемости на градиенте
    shadow = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", round(size * icon_ratio))
    d.text((x + size * 0.012, y + size * 0.012), text, font=shadow, fill=(10, 10, 14, 120))
    d.text((x, y), text, font=font, fill=(255, 255, 255, 255))
    return im


for size, name in ((512, "icon-512.png"), (192, "icon-192.png"), (180, "apple-touch-icon.png")):
    draw_logo(gradient_base(size)).save(ICONS / name)

# maskable: контент в безопасной зоне (80%), фон — квадрат без скругления
im = Image.new("RGBA", (512, 512), (17, 17, 31, 255))
grad = gradient_base(int(512 * 0.8))
im.paste(grad, (51, 51), grad)
draw_logo(im, 0.42).save(ICONS / "icon-maskable-512.png")

print("иконки готовы:", sorted(p.name for p in ICONS.iterdir()))
