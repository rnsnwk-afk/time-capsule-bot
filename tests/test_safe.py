import sys
import tempfile
import unittest
from datetime import date
from io import BytesIO
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).parents[1]))
from bot import draw
from bot.safe import Safe, WrongKey


class Storage(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "letters"

    def test_encrypted_on_disk(self):
        safe = Safe(self.folder, "очень длинная фраза")
        safe.put("a.bin", "Люблю тебя".encode())
        raw = (self.folder / "a.bin").read_bytes()
        self.assertNotIn("Люблю".encode(), raw)
        self.assertEqual(Safe(self.folder, "очень длинная фраза").get("a.bin").decode(), "Люблю тебя")
        with self.assertRaisesRegex(WrongKey, "не подходит"):
            Safe(self.folder, "другая фраза").get("a.bin")
        with self.assertRaisesRegex(WrongKey, "не задан"):
            Safe(self.folder).get("a.bin")

    def test_encryption_can_be_turned_on_later(self):
        Safe(self.folder).put("old.bin", b"old")
        self.assertEqual(Safe(self.folder, "фраза").get("old.bin"), b"old")

    def test_no_leftovers(self):
        safe = Safe(self.folder)
        safe.put("a.bin", b"1")
        safe.put("a.bin", b"2")
        self.assertEqual([p.name for p in self.folder.iterdir()], ["a.bin"])
        safe.drop("a.bin")
        safe.drop("a.bin")
        self.assertEqual(list(self.folder.iterdir()), [])


class Envelopes(unittest.TestCase):
    def test_pictures(self):
        for data in (draw.sealed(date(2027, 9, 23)), draw.opened(date(2026, 12, 23), "29 лет и 11 месяцев")):
            self.assertEqual(Image.open(BytesIO(data)).size, (1080, 1080))


if __name__ == "__main__":
    unittest.main()
