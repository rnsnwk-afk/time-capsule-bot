"""Проверки каркаса: они одинаковы для всех ботов."""
import asyncio
import logging
import sqlite3
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramRetryAfter
from aiogram.fsm.storage.base import StorageKey

from bot import kit
from bot.words import count
from tests.fake import ABOUT, BotCase, read_markup


class Framework(BotCase):
    @unittest.skipUnless(find_spec("PIL"), "чтобы проверить аватар, нужен pillow")
    async def test_introduces_itself_once(self):
        avatar = Path(kit.__file__).with_name("assets") / "avatar.jpg"
        await kit.introduce(self.app, ABOUT, avatar)
        self.assertEqual(self.tg.profile["description"], ABOUT.description)
        self.assertEqual(self.tg.profile["commands"]["all_private_chats"], list(ABOUT.commands))
        self.assertIn("photo", self.tg.profile)
        calls = len(self.tg.calls)
        await kit.introduce(self.app, ABOUT, avatar)
        self.assertEqual(len(self.tg.calls), calls)

    async def test_keeps_description_written_by_owner(self):
        self.tg.profile["description"] = "Моё описание"
        await kit.introduce(self.app, ABOUT)
        self.assertEqual(self.tg.profile["description"], "Моё описание")

    async def test_start_and_unknown_button(self):
        anna = self.person("Аня <b>")
        await anna.says("/start")
        self.assertTrue(anna.last.text)
        kb = kit.keys([("Старая", "no_such_button:1")])
        await self.app.bot.send_message(anna.id, "x", reply_markup=kb)
        self.assertIn("устарела", await anna.taps("Старая"))

    async def test_waits_when_telegram_asks(self):
        anna = self.person("Аня")
        await anna.says("/start")
        self.tg.trouble = [lambda m: TelegramRetryAfter(method=m, message="Too Many Requests", retry_after=3)]
        with patch.object(kit.asyncio, "sleep", AsyncMock()) as sleep:
            await self.app.bot.send_message(anna.id, "дошло")
        sleep.assert_awaited_once_with(3.5)
        self.assertEqual(anna.last.text, "дошло")

    async def test_blocked_person(self):
        anna = self.person("Аня")
        await anna.says("/start")
        self.tg.blocked.add(anna.id)
        with self.assertRaises(kit.Blocked):
            await kit.reach(self.app.bot.send_message(anna.id, "x"))

    async def test_calm(self):
        calm, passed = kit.Calm(limit=3), []
        anna = self.person("Аня")
        note = await anna.says("/start")
        message = self.tg.message(note)

        async def handler(event, data):
            passed.append(event)

        before = len(anna.notes)
        for _ in range(10):
            await calm(handler, message, {})
        self.assertEqual((len(passed), len(anna.notes) - before), (3, 1))

    async def test_transaction_is_all_or_nothing(self):
        with self.assertRaises(sqlite3.IntegrityError):
            async with self.db.together():
                await self.db.run("INSERT INTO meta VALUES('a', '1')")
                await self.db.run("INSERT INTO meta VALUES('a', '2')")
        self.assertIsNone(await self.db.value("SELECT value FROM meta WHERE key = 'a'"))

        async def add(n):
            async with self.db.together():
                old = int(await self.db.value("SELECT value FROM meta WHERE key = 'n'") or 0)
                await asyncio.sleep(0)
                await self.db.run("INSERT OR REPLACE INTO meta VALUES('n', ?)", str(old + n))

        await asyncio.gather(*(add(1) for _ in range(30)))
        self.assertEqual(await self.db.value("SELECT value FROM meta WHERE key = 'n'"), "30")


class Restart(unittest.IsolatedAsyncioTestCase):
    async def test_dialogue_survives_restart(self):
        key = StorageKey(bot_id=1, chat_id=2, user_id=3)
        with tempfile.TemporaryDirectory() as folder:
            db = await kit.Database(Path(folder) / "sub" / "bot.db", []).open()
            await kit.States(db).set_state(key, "form:name")
            await kit.States(db).set_data(key, {"имя": "Аня"})
            await db.close()
            db = await kit.Database(Path(folder) / "sub" / "bot.db", ["CREATE TABLE added(x)"]).open()
            states = kit.States(db)
            self.assertEqual((await states.get_state(key), await states.get_data(key)), ("form:name", {"имя": "Аня"}))
            await db.run("INSERT INTO added VALUES(1)")
            await db.run("UPDATE states SET at = at - 90000")
            self.assertEqual((await states.get_state(key), await states.get_data(key)), (None, {}))
            await db.close()


class Small(unittest.TestCase):
    def test_plural(self):
        self.assertEqual([count(n, "день", "дня", "дней") for n in (1, 3, 5, 11, 21, 112)], ["1 день", "3 дня", "5 дней", "11 дней", "21 день", "112 дней"])

    def test_env(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict("os.environ", {"FROM_SYSTEM": "да", "BOTH": "система"}):
            path = Path(folder) / ".env"
            path.write_text("\ufeffBOT_TOKEN = 1:abc  # от BotFather\n#OLD=1\nNAME=\"Два слова\"\nBOTH=файл\nCOLOR=#fff\n", encoding="utf-8")
            env = kit.read_env(path)
        self.assertEqual([env[k] for k in ("BOT_TOKEN", "NAME", "BOTH", "FROM_SYSTEM", "COLOR")], ["1:abc", "Два слова", "система", "да", "#fff"])
        self.assertNotIn("#OLD", env)

    def test_token_never_logged(self):
        rule = kit.HideToken("1:secret")
        try:
            raise ValueError("https://api.telegram.org/bot1:secret/getMe")
        except ValueError as e:
            record = logging.LogRecord("x", 40, "", 1, "сбой %s", ("bot1:secret",), (type(e), e, e.__traceback__))
        rule.filter(record)
        text = logging.Formatter().format(record)
        self.assertIn("***", text)
        self.assertNotIn("secret", text)

    def test_missing_token(self):
        with self.assertRaisesRegex(kit.SetupError, "BotFather"):
            asyncio.run(kit.serve(ABOUT, [], lambda app: None, {}))

    def test_fake_is_strict(self):
        self.assertEqual(read_markup("<b>1 &lt; 2</b>"), "1 < 2")
        for text in ("<b>нет конца", "1 < 2", "<div>x</div>", "<b><i>x</b></i>"):
            with self.assertRaises(ValueError):
                read_markup(text)


if __name__ == "__main__":
    unittest.main()
