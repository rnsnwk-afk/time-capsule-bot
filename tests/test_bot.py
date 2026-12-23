"""Письмо от первой строки до открытия через год."""
import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from aiogram.exceptions import TelegramServerError

from tests.fake import BotCase


class Capsule(BotCase):
    secret = "фраза для тестов"

    async def asyncSetUp(self):
        folder, faster = tempfile.TemporaryDirectory(), patch("bot.app.GATHER", 0.02)
        faster.start()
        self.addCleanup(faster.stop)
        self.addCleanup(folder.cleanup)
        self.files = Path(folder.name) / "letters"
        self.env = {"TIMEZONE": "Asia/Almaty", "FILES_PATH": str(self.files), "SECRET": self.secret}
        await super().asyncSetUp()
        self.anna = self.person("Аня")
        await self.anna.says("/start")

    async def write(self, *texts, who=None):
        who = who or self.anna
        for text in texts:
            await who.says(text)
        await self.until(lambda: "В письме" in who.last.text)

    async def seal(self, *texts, day="Через год"):
        await self.write(*texts)
        await self.anna.taps("Запечатать")
        await self.anna.taps(day)

    async def test_year_later(self):
        anna = self.anna
        await self.seal("Привет, я из будущего!", "Не забудь про <маму>")
        self.assertIn("Запечатано до 23 декабря 2027 года\nОткрою через 365 дней в 10:00", anna.last.text)
        self.assertEqual(anna.last.kind, "photo")
        self.assertEqual(await anna.taps("Убрать письмо из чата"), "Убрал. Теперь письмо только у меня")
        self.assertNotIn("из будущего", anna.screen)
        await self.forward(days=364)
        self.assertNotIn("Письмо из прошлого", anna.screen, "ещё не время")
        self.clock = datetime(2027, 12, 23, 9, 59, tzinfo=timezone(timedelta(hours=5)))
        await self.forward()
        self.assertNotIn("Письмо из прошлого", anna.screen, "ровно в десять, не раньше")
        await self.forward(minutes=1)
        texts = [n.text for n in anna.notes[-4:]]
        self.assertEqual(texts[0], "📬 Письмо из прошлого\nВы написали его 23 декабря 2026 года.")
        self.assertEqual(texts[1:3], ["Привет, я из будущего!", "Не забудь про <маму>"])
        self.assertEqual(await self.db.value("SELECT count(*) FROM letters"), 0, "после доставки копия стёрта")
        count = len(anna.notes)
        await self.forward(days=1)
        self.assertEqual(len(anna.notes), count, "второй раз не приходит")

    async def test_everything_fits_in_one_letter(self):
        anna = self.anna
        await anna.says("Смотри")
        await anna.sends("photo", self.picture(), caption="Наш двор")
        await anna.sends("photo", self.picture())
        await anna.sends("voice", b"voice")
        await anna.sends("document", b"%PDF-1", file_name="план.pdf")
        await anna.sends("video_note", b"circle")
        await self.until(lambda: "видеосообщение" in anna.last.text and sum("В письме" in n.text for n in anna.notes) == 1)
        self.assertIn("В письме: текст, 2 фото, голосовое, файл и видеосообщение.", anna.last.text)
        self.assertEqual(len(list(self.files.iterdir())), 5)
        await anna.taps("Запечатать")
        await anna.taps("Через месяц")
        await self.forward(days=31)
        new = [n for n in anna.notes if n.author["is_bot"]][-7:-1]
        self.assertEqual([n.kind for n in new], ["text", "photo", "photo", "voice", "document", "video_note"])
        self.assertEqual((new[1].text, new[3].file, new[4].fields["document"]["file_name"]), ("Наш двор", b"voice", "план.pdf"))
        self.assertEqual(list(self.files.iterdir()), [], "файлы после доставки стёрты")

    def picture(self):
        from io import BytesIO

        from PIL import Image

        out = BytesIO()
        Image.new("RGB", (80, 60), "red").save(out, "JPEG")
        return out.getvalue()

    async def test_formatting_survives(self):
        await self.anna.says("жирно", entities=[{"type": "bold", "offset": 0, "length": 5}])
        await self.until(lambda: "В письме" in self.anna.last.text)
        await self.anna.taps("Запечатать")
        await self.anna.taps("Через месяц")
        await self.forward(days=31)
        self.assertIn("<b>жирно</b>", [n.html for n in self.anna.notes])

    async def test_secret_on_disk(self):
        await self.write("секретный текст")
        stored = await self.db.value("SELECT text FROM parts")
        self.assertNotIn("секретный".encode(), stored)

    async def test_dates_by_words(self):
        anna = self.anna
        await self.write("Привет")
        await anna.taps("Запечатать")
        for text, answer in (("вчера", "Не понял дату"), ("23.12.2026", "уже наступила"), ("через 40 лет", "Дальше чем на 30 лет")):
            await anna.says(text)
            self.assertIn(answer, anna.last.text)
        await anna.says("5 мая")
        self.assertIn("Запечатано до 5 мая 2027 года", anna.last.text)
        self.assertEqual(await self.db.value("SELECT count(*) FROM parts"), 1, "даты в письмо не попали")

    async def test_photo_instead_of_date(self):
        """Нажали «Запечатать», а потом вспомнили про фотографию."""
        await self.write("Привет")
        await self.anna.taps("Запечатать")
        await self.anna.sends("photo", self.picture())
        await self.until(lambda: "текст и фото" in self.anna.last.text)
        await self.anna.says("5 мая будет весело")
        await self.until(lambda: "2 текста и фото" in self.anna.last.text)

    async def test_new_year(self):
        await self.seal("С Новым годом!", day="В Новый 2027 год")
        self.assertIn("Запечатано до 1 января 2027 года\nОткрою через 9 дней", self.anna.last.text)

    async def test_list_does_not_reveal(self):
        anna = self.anna
        await self.seal("тайна")
        await self.write("вторая тайна")
        await anna.says("/list")
        self.assertIn("1. 23 декабря 2027 года\n    написано 23 декабря 2026 года\n\nНачатое письмо: текст.", anna.last.text)
        await anna.taps("1")
        self.assertIn("Внутри: текст. Содержание до этого дня не показываю.", anna.last.text)
        self.assertNotIn("тайна", anna.last.text)
        await anna.taps("Удалить навсегда")
        await anna.taps("Оставить")
        await anna.taps("Удалить навсегда")
        self.assertEqual(await anna.taps("Удалить"), "Удалил")
        self.assertEqual(await self.db.value("SELECT count(*) FROM letters WHERE state = 'sealed'"), 0)

    async def test_start_over(self):
        await self.write("неудачное письмо")
        await self.anna.taps("Начать заново")
        await self.anna.taps("Оставить")
        self.assertIn("В письме: текст", self.anna.last.text)
        await self.anna.taps("Начать заново")
        await self.anna.taps("Стереть")
        self.assertEqual(await self.db.value("SELECT count(*) FROM parts"), 0)

    async def test_failure_in_the_middle(self):
        """Связь пропала после первой части: продолжаем со второй, ничего не повторяя и не теряя."""
        await self.seal("раз", "два", "три")
        self.clock = datetime(2027, 12, 23, 10, 0, tzinfo=timezone(timedelta(hours=5)))
        normal, sent = self.tg.do_SendMessage, []

        def broken(m):
            if sent:
                raise TelegramServerError(method=m, message="Bad Gateway")
            sent.append(m)
            return normal(m)

        async def no_wait(*_):
            pass

        self.tg.do_SendMessage = broken
        with self.assertLogs("bot", "ERROR") as logs, patch("bot.kit.asyncio.sleep", no_wait):
            await self.forward()
        self.assertIn("пока не доставлено", logs.output[0])
        self.tg.do_SendMessage = normal
        await self.forward(minutes=1)
        self.assertNotIn("два", [n.text for n in self.anna.notes if n.author["is_bot"]], "повтор через пять минут")
        await self.forward(minutes=5)
        texts = [n.text for n in self.anna.notes if n.author["is_bot"]]
        self.assertEqual(sum("Письмо из прошлого" in t for t in texts), 1)
        self.assertEqual([t for t in texts if t in ("раз", "два", "три")], ["раз", "два", "три"])

    async def test_five_ticks_deliver_once(self):
        await self.seal("раз")
        self.clock += timedelta(days=366)
        jobs = [job for _, job in self.app.jobs]
        await asyncio.gather(*(job(self.app) for job in jobs * 5))
        self.assertEqual(sum("Письмо из прошлого" in n.text for n in self.anna.notes), 1)

    async def test_late(self):
        await self.seal("раз")
        await self.forward(days=370)
        self.assertIn("должно было прийти 23 декабря 2027 года, но доставка задержалась", self.anna.screen)

    async def test_blocked_then_back(self):
        await self.seal("дождись меня")
        await self.anna.leaves()
        await self.forward(days=366)
        await self.anna.leaves(back=True)
        await self.forward(minutes=1)
        self.assertIn("дождись меня", self.anna.notes[-2].text)

    async def test_timezone(self):
        await self.seal("раз", day="Через месяц")
        await self.anna.says("/settings")
        await self.anna.taps("Москва")
        self.clock = datetime(2027, 1, 23, 11, 59, tzinfo=timezone(timedelta(hours=5)))
        await self.forward()
        self.assertNotIn("Письмо из прошлого", self.anna.screen)
        await self.forward(minutes=1)  # в Москве ровно десять
        self.assertIn("Письмо из прошлого", self.anna.screen)

    async def test_limits_and_strange_messages(self):
        anna = self.anna
        await anna.sends("sticker")
        self.assertIn("в письмо не положить", anna.last.text)
        await anna.sends("video", file_size=30 * 1024 * 1024)
        self.assertIn("больше 20 МБ", anna.last.text)
        await anna.says("/nope")
        self.assertIn("/list", anna.last.text)
        await anna.says("/list")
        self.assertIn("Запечатанных писем нет", anna.last.text)
        for _ in range(31):
            await anna.says("ещё")
        self.assertIn("уже 30 частей", anna.screen)

    async def test_disk_space(self):
        with patch("bot.app.MAX_SPACE", 10):
            await self.anna.sends("document", b"12345678")
            await self.anna.sends("document", b"12345678")
        self.assertIn("этот файл не поместится", self.anna.screen)
        self.assertEqual(await self.db.value("SELECT count(*) FROM parts"), 1)

    async def test_strangers_cannot_touch(self):
        await self.seal("тайна")
        card, oleg = self.anna.last, self.person("Олег")
        await oleg.says("/start")
        await oleg.taps("Убрать письмо", note=card)
        self.assertIn("тайна", self.anna.screen)
        await self.anna.says("/list")
        await oleg.taps("1", note=self.anna.last)
        self.assertIn("Запечатанных писем нет", oleg.screen + self.anna.screen)

    async def test_lost_key(self):
        await self.write("тайна")
        self.app.jobs.clear()
        self.env["SECRET"] = ""
        from bot.app import build

        self.app.env = {**self.env}
        with self.assertLogs("bot", "WARNING") as logs:
            build(type("Again", (), {"router": self.app.router, "db": self.db, "bot": self.app.bot, "env": self.app.env, "every": self.app.every, "now": self.app.now, "later": self.app.later})())
            await self.forward()
        self.assertIn("Верните прежний SECRET", "\n".join(logs.output))

    async def test_forgotten_draft(self):
        await self.write("не дописал")
        await self.forward(days=91)
        self.assertEqual(await self.db.value("SELECT count(*) FROM letters"), 0)


if __name__ == "__main__":
    unittest.main()
