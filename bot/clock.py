"""Часовые пояса и даты словами."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ZONES = (
    ("Алматы, Астана", "Asia/Almaty"), ("Москва", "Europe/Moscow"),
    ("Ташкент", "Asia/Tashkent"), ("Бишкек", "Asia/Bishkek"),
    ("Минск", "Europe/Minsk"), ("Киев", "Europe/Kyiv"),
    ("Екатеринбург", "Asia/Yekaterinburg"), ("Новосибирск", "Asia/Novosibirsk"),
    ("Владивосток", "Asia/Vladivostok"), ("Баку", "Asia/Baku"),
    ("Тбилиси", "Asia/Tbilisi"), ("Стамбул", "Europe/Istanbul"),
    ("Берлин", "Europe/Berlin"), ("Дубай", "Asia/Dubai"),
)
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
MONTH_NAMES = "январь февраль март апрель май июнь июль август сентябрь октябрь ноябрь декабрь".split()
WEEKDAYS = "понедельник вторник среда четверг пятница суббота воскресенье".split()
ON_WEEKDAY = "в понедельник|во вторник|в среду|в четверг|в пятницу|в субботу|в воскресенье".split("|")


def zone(name: str | None) -> tzinfo:
    """«Asia/Almaty» или сдвиг вида «+05:30»"""
    if m := re.fullmatch(r"([+-])(\d\d):(\d\d)", name or ""):
        shift = timedelta(hours=int(m[2]), minutes=int(m[3]))
        return timezone(-shift if m[1] == "-" else shift)
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def zone_title(name: str | None) -> str:
    return next((title for title, key in ZONES if key == name), f"UTC{name}" if name and name[0] in "+-" else name or "UTC")


def zone_by_clock(text: str, now: datetime) -> str | None:
    """Человек пишет, который у него час, а мы узнаём его часовой пояс."""
    m = re.fullmatch(r"\s*([01]?\d|2[0-3])[:.\- ]([0-5]\d)\s*", text)
    if not m:
        return None
    utc = now.astimezone(timezone.utc)
    shift = (int(m[1]) * 60 + int(m[2])) - (utc.hour * 60 + utc.minute)
    shift = round(shift / 15) * 15  # пояса кратны 15 минутам, остальное — неточность часов
    if shift > 14 * 60:
        shift -= 24 * 60
    elif shift < -12 * 60:
        shift += 24 * 60
    if not -12 * 60 <= shift <= 14 * 60:
        return None
    return f"{'-' if shift < 0 else '+'}{abs(shift) // 60:02d}:{abs(shift) % 60:02d}"


def zone_rows(now: datetime, action: str) -> list[list[tuple[str, str]]]:
    """Кнопки «Город 14:30» по две в ряд."""
    buttons = [(f"{title} {now.astimezone(zone(key)):%H:%M}", f"{action}:{key}") for title, key in ZONES]
    return [buttons[i : i + 2] for i in range(0, len(buttons), 2)]


def say_date(day: date, today: date) -> str:
    """24 декабря, а для другого года 24 декабря 2027"""
    return f"{day.day} {MONTHS[day.month - 1]}" + (f" {day.year}" if day.year != today.year else "")


def say_day(day: date, today: date) -> str:
    """сегодня; завтра, 24 декабря; в пятницу, 25 декабря; 14 января 2027"""
    near = {0: "сегодня", 1: "завтра", 2: "послезавтра", -1: "вчера"}.get((day - today).days)
    if near in ("сегодня", "вчера"):
        return near
    if near is None and 0 < (day - today).days < 7:
        near = ON_WEEKDAY[day.weekday()]
    return f"{near}, {say_date(day, today)}" if near else say_date(day, today)


def say_moment(moment: datetime, now: datetime) -> str:
    """завтра, 24 декабря, в 09:00"""
    day = say_day(moment.date(), now.date())
    return f"{day}{',' if ',' in day else ''} в {moment:%H:%M}"
