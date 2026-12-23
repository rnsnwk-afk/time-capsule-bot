import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from bot.dates import add_months, distance, problem, read_date

TODAY = date(2026, 12, 23)


class Dates(unittest.TestCase):
    def test_words(self):
        for text, expected in {
            "25.12.2027": date(2027, 12, 25), "1.2.27": date(2027, 2, 1), "2030-05-09": date(2030, 5, 9), "5/6/2028": date(2028, 6, 5),
            "5 мая": date(2027, 5, 5), "31 декабря": date(2026, 12, 31), "23 декабря": date(2027, 12, 23), "5 мая 2030": date(2030, 5, 5),
            "1 января 2027 года": date(2027, 1, 1), "8-го марта": date(2027, 3, 8), "29 февраля": date(2028, 2, 29), "14.02": date(2027, 2, 14),
            "через год": date(2027, 12, 23), "Через 3 года": date(2029, 12, 23), "через пять лет": date(2031, 12, 23), "через полгода": date(2027, 6, 23),
            "через полтора года": date(2028, 6, 23), "через месяц": date(2027, 1, 23), "через 10 дней": date(2027, 1, 2), "через две недели": date(2027, 1, 6),
            "через неделю": date(2026, 12, 30), "на Новый год": date(2027, 1, 1), "через 100 месяцев": date(2035, 4, 23),
            "31.02.2027": None, "99.99.2027": None, "привет": None, "": None, "через": None, "через 9999 лет": None, "2027": None,
        }.items():
            with self.subTest(text):
                self.assertEqual(read_date(text, TODAY), expected)

    def test_month_ends(self):
        self.assertEqual(add_months(date(2027, 1, 31), 1), date(2027, 2, 28))
        self.assertEqual(add_months(date(2028, 2, 29), 12), date(2029, 2, 28))
        self.assertEqual(add_months(date(2026, 12, 23), 1), date(2027, 1, 23))

    def test_limits(self):
        self.assertIsNone(problem(date(2026, 12, 24), TODAY))
        self.assertIn("уже наступила", problem(TODAY, TODAY))
        self.assertIn("30 лет", problem(date(2060, 1, 1), TODAY))
        self.assertIn("Не понял", problem(None, TODAY))

    def test_distance(self):
        for days, expected in (
            ((date(2026, 12, 23), date(2027, 12, 23)), "1 год"), ((date(2026, 12, 23), date(2029, 2, 23)), "2 года и 2 месяца"),
            ((date(2026, 12, 23), date(2027, 1, 22)), "30 дней"), ((date(2027, 1, 31), date(2027, 2, 28)), "1 месяц"), ((date(2026, 12, 23), date(2027, 6, 23)), "6 месяцев"),
            ((date(2026, 12, 23), date(2026, 12, 24)), "1 день"),
        ):
            with self.subTest(expected):
                self.assertEqual(distance(*days), expected)


if __name__ == "__main__":
    unittest.main()
