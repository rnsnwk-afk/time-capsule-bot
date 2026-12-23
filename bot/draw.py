"""Конверт: запечатанный с датой открытия и открытый с письмом внутри."""
from __future__ import annotations

from datetime import date

from bot.canvas import Canvas
from bot.clock import MONTHS

W, H = 1080, 1080
NIGHT, STAR, PAPER, FOLD, EDGE = "#1b1a4b", "#f7d774", "#f3e6cf", "#e6d2b0", "#cbb185"
WAX, WAX_DARK, INK = "#d3323b", "#a81f2a", "#2b2440"
STARS = ((120, 150, 5), (930, 120, 7), (1036, 250, 4), (46, 300, 4), (985, 390, 5), (70, 480, 4), (540, 90, 5), (770, 130, 3), (330, 170, 4), (300, 70, 3), (1010, 700, 4), (60, 860, 5))


def day_words(day: date) -> str:
    return f"{day.day} {MONTHS[day.month - 1]}"


def sky() -> Canvas:
    c = Canvas(W, H, NIGHT)
    for x, y, r in STARS:
        c.circle(x, y, r, STAR)
    return c


def sealed(open_day: date) -> bytes:
    c = sky()
    c.text(W / 2, 214, "Открыть", 44, "#c9c6f2", "Onest-Bold", "ms")
    c.text(W / 2, 306, day_words(open_day), 76, "white", "Unbounded-Bold", "ms", 980)
    c.text(W / 2, 372, f"{open_day.year} года", 46, STAR, "Onest-Bold", "ms")
    x, y, w, h = 150, 440, 780, 500
    c.rect(x + 10, y + 18, w, h, "#12113a", 34)
    c.rect(x, y, w, h, FOLD, 34)
    middle = (W / 2, y + 285)
    c.polygon([(x, y + 26), middle, (x + w, y + 26), (x + w, y + h - 34), (x, y + h - 34)], PAPER)
    c.rect(x, y + h - 80, w, 80, PAPER, 34)
    c.line([(x + 20, y + h - 24), (W / 2 - 70, y + 235)], EDGE, 5)
    c.line([(x + w - 20, y + h - 24), (W / 2 + 70, y + 235)], EDGE, 5)
    c.line([(x + 4, y + 29), middle, (x + w - 4, y + 29)], EDGE, 6)
    _wax(c, W / 2, y + 268)
    return c.png()


def _wax(c: Canvas, x: float, y: float) -> None:
    for dx, dy, r in ((-46, 26, 44), (50, 22, 42), (6, 50, 46), (-20, -44, 40), (38, -36, 40), (0, 0, 74)):
        c.circle(x + dx, y + dy, r, WAX)
    c.circle(x, y, 58, WAX_DARK)
    c.circle(x, y, 50, WAX)
    # песочные часы на печати
    c.polygon([(x - 24, y - 32), (x + 24, y - 32), (x, y)], "#ffd9d2")
    c.polygon([(x - 24, y + 32), (x + 24, y + 32), (x, y)], "#ffd9d2")
    for end in (-34, 34):
        c.line([(x - 30, y + end), (x + 30, y + end)], "#ffd9d2", 7)


def opened(written: date, passed: str) -> bytes:
    c = sky()
    x, y, w, h = 150, 520, 780, 430
    c.polygon([(x + 14, y + 26), (x + w - 14, y + 26), (W / 2, y - 220)], "#d9c49d")
    c.rect(x, y, w, h, "#d9c49d", 34)
    c.rect(230, 250, 620, 590, "#fffdf7", 22)
    c.text(W / 2, 346, "Письмо из прошлого", 48, INK, "Onest-Bold", "ms")
    c.text(W / 2, 452, day_words(written), 64, WAX, "Unbounded-Bold", "ms", 560)
    c.text(W / 2, 512, f"{written.year} года", 40, INK, anchor="ms")
    c.text(W / 2, 580, f"прошло {passed}", 36, "#7a7192", anchor="ms", limit=560)
    c.polygon([(x, y + 90), (W / 2, y + 300), (x + w, y + 90), (x + w, y + h - 34), (x, y + h - 34)], PAPER)
    c.rect(x, y + h - 80, w, 80, PAPER, 34)
    c.line([(x + 6, y + 96), (W / 2, y + 300), (x + w - 6, y + 96)], EDGE, 6)
    return c.png()
