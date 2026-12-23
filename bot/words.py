"""Слова и числа по-русски."""
from __future__ import annotations

import html


def esc(text: object) -> str:
    """Чужой текст внутри HTML-разметки."""
    return html.escape(str(text), quote=False)


def plural(n: int, one: str, few: str, many: str) -> str:
    """1 день, 2 дня, 5 дней"""
    n = abs(n) % 100
    if 10 < n < 20:
        return many
    return one if n % 10 == 1 else few if 1 < n % 10 < 5 else many


def count(n: int, one: str, few: str, many: str) -> str:
    return f"{n} {plural(n, one, few, many)}"


def short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def upper_first(text: str) -> str:
    return text[:1].upper() + text[1:]
