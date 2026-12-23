"""Дата открытия, написанная словами: «25.12.2027», «5 мая», «через 3 года»."""
from __future__ import annotations

import calendar
import re
from datetime import date, timedelta

from bot.words import count

MONTH = {"янв": 1, "фев": 2, "мар": 3, "апр": 4, "мая": 5, "май": 5, "июн": 6, "июл": 7, "авг": 8, "сен": 9, "окт": 10, "ноя": 11, "дек": 12}
WORDS = {"один": 1, "одну": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "пару": 2}
MAX_YEARS = 30


def add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    year, month = index // 12, index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def make(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def soonest(month: int, day: int, today: date) -> date | None:
    """Ближайший такой день впереди. 29 февраля подождёт високосного года."""
    return next((d for y in range(today.year, today.year + 9) if (d := make(y, month, day)) and d > today), None)


def read_date(text: str, today: date) -> date | None:
    low = " ".join(text.lower().replace("ё", "е").split()).strip(" .!")
    if m := re.search(r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](\d{4}|\d{2})(?!\d)", low):
        return make(int(m[3]) + (2000 if len(m[3]) == 2 else 0), int(m[2]), int(m[1]))
    if m := re.search(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)", low):
        return make(int(m[1]), int(m[2]), int(m[3]))
    if m := re.search(rf"(?<!\d)(\d{{1,2}})(?:-?го)?\s+({'|'.join(MONTH)})[а-я]*(?:\s+(\d{{4}}))?", low):
        month, day = MONTH[m[2]], int(m[1])
        return make(int(m[3]), month, day) if m[3] else soonest(month, day, today)
    if m := re.search(rf"через\s+(полгода|полтора\s+года|(?:(\d{{1,4}}|{'|'.join(WORDS)})\s+)?(ден[ья]|дн[яей]+|недел[юиь]|месяц[аев]*|год[а]?|лет))", low):
        if m[1].startswith("пол"):
            return add_months(today, 6 if m[1] == "полгода" else 18)
        n = 1 if not m[2] else int(m[2]) if m[2].isdigit() else WORDS[m[2]]
        if n > 11000:
            return None
        unit = m[3]
        if unit.startswith(("ден", "дн")):
            return today + timedelta(days=n)
        if unit.startswith("нед"):
            return today + timedelta(weeks=n)
        return add_months(today, n * (1 if unit.startswith("мес") else 12)) if n <= 1200 else None
    if m := re.search(r"(?<!\d)(\d{1,2})\.(\d{2})(?![.\d])", low):
        return soonest(int(m[2]), int(m[1]), today)
    if re.search(r"нов\w+\s+год", low):
        return date(today.year + 1, 1, 1)
    return None


def problem(day: date | None, today: date) -> str | None:
    """Почему эту дату нельзя выбрать."""
    if not day:
        return "Не понял дату. Напишите, например: 25.12.2027, 5 мая или через 3 года"
    if day <= today:
        return "Эта дата уже наступила. Выберите день в будущем"
    if day > add_months(today, 12 * MAX_YEARS):
        return f"Дальше чем на {MAX_YEARS} лет не загадываю"
    return None


def distance(start: date, end: date) -> str:
    """Сколько прошло: «1 год», «3 месяца», «12 дней»"""
    months = (end.year - start.year) * 12 + end.month - start.month
    if add_months(start, months) > end:
        months -= 1
    if months >= 12:
        years, rest = divmod(months, 12)
        text = count(years, "год", "года", "лет")
        return f"{text} и {count(rest, 'месяц', 'месяца', 'месяцев')}" if rest else text
    if months:
        return count(months, "месяц", "месяца", "месяцев")
    return count((end - start).days, "день", "дня", "дней")
