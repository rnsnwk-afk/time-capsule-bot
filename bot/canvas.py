"""Рисование картинок: сглаженные фигуры и текст, который всегда помещается."""
from __future__ import annotations

import io
import re
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONTS = Path(__file__).with_name("assets")
Color = str | tuple[int, ...]


@lru_cache(maxsize=128)
def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONTS / f"{name}.ttf", size)


class Canvas:
    """Координаты в пикселях готовой картинки. Внутри всё рисуется вдвое крупнее, поэтому края гладкие."""

    ZOOM = 2

    def __init__(self, width: int, height: int, background: Color) -> None:
        self.width, self.height = width, height
        self.image = Image.new("RGB", (width * self.ZOOM, height * self.ZOOM), background)
        self.draw = ImageDraw.Draw(self.image)

    def rect(self, x: float, y: float, w: float, h: float, fill: Color | None, radius: float = 0, line: Color | None = None, thick: float = 0) -> None:
        z = self.ZOOM
        if w > 0 and h > 0:
            box = (round(x * z), round(y * z), round((x + w) * z) - 1, round((y + h) * z) - 1)
            self.draw.rounded_rectangle(box, round(min(radius, w / 2, h / 2) * z), fill, line, round(thick * z))

    def circle(self, x: float, y: float, radius: float, fill: Color | None, line: Color | None = None, thick: float = 0) -> None:
        z = self.ZOOM
        self.draw.ellipse(tuple(round(v * z) for v in (x - radius, y - radius, x + radius, y + radius)), fill, line, round(thick * z))

    def polygon(self, points: list[tuple[float, float]], fill: Color) -> None:
        self.draw.polygon([(x * self.ZOOM, y * self.ZOOM) for x, y in points], fill)

    def line(self, points: list[tuple[float, float]], fill: Color, thick: float) -> None:
        self.draw.line([(x * self.ZOOM, y * self.ZOOM) for x, y in points], fill, round(thick * self.ZOOM), joint="curve")

    def text(self, x: float, y: float, text: str, size: int, fill: Color, name: str = "Onest-Regular", anchor: str = "ls", limit: float = 0) -> float:
        """Пишет строку и возвращает её ширину. limit — сколько места есть: лишнее уйдёт в многоточие."""
        if limit:
            text = self.fit(text, size, name, limit)
        self.draw.text((x * self.ZOOM, y * self.ZOOM), text, fill, font(name, size * self.ZOOM), anchor=anchor)
        return self.measure(text, size, name)

    @staticmethod
    def measure(text: str, size: int, name: str = "Onest-Regular") -> float:
        return font(name, size * 2).getlength(text) / 2

    @classmethod
    def fit(cls, text: str, size: int, name: str, limit: float) -> str:
        if cls.measure(text, size, name) <= limit:
            return text
        while text and cls.measure(text + "…", size, name) > limit:
            text = text[:-1]
        return text.rstrip() + "…"

    @classmethod
    def wrap(cls, text: str, size: int, name: str, limit: float) -> list[str]:
        """Перенос по словам. Слово длиннее строки режется."""
        lines: list[str] = []
        for paragraph in text.splitlines() or [""]:
            line = ""
            for word in re.findall(r"\S+", paragraph):
                while cls.measure(word, size, name) > limit:
                    cut = next(n for n in range(len(word) - 1, 0, -1) if n == 1 or cls.measure(word[:n], size, name) <= limit)
                    if line:
                        lines.append(line)
                        line = ""
                    lines.append(word[:cut])
                    word = word[cut:]
                if line and cls.measure(f"{line} {word}", size, name) > limit:
                    lines.append(line)
                    line = word
                else:
                    line = f"{line} {word}".strip()
            lines.append(line)
        return lines

    def png(self) -> bytes:
        small = self.image.resize((self.width, self.height), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        small.save(out, "PNG", optimize=True)
        return out.getvalue()
