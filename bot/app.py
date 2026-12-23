"""Капсула времени: письмо себе, которое откроется в выбранный день."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import secrets
from datetime import date, datetime, time, timedelta
from pathlib import Path
from sqlite3 import Row

from aiogram import F
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, ChatMemberUpdated, InlineKeyboardMarkup, Message

from bot import dates, draw
from bot.clock import MONTHS, zone, zone_by_clock, zone_rows, zone_title
from bot.kit import HOME, About, App, Blocked, Tap, keys, reach, show, wipe
from bot.safe import Safe, WrongKey
from bot.words import count, plural

log = logging.getLogger("bot")

ABOUT = About(
    description="Капсула времени.\n\nНапишите письмо себе, приложите фото или голосовое и выберите дату: через месяц, год или десять лет. До этого дня письмо не прочитать, а потом я пришлю его сам.",
    short="Письмо себе в будущее: откроется в выбранный день",
    commands={"list": "Запечатанные письма", "hint": "О чём написать", "settings": "Часовой пояс", "help": "Как это устроено"},
)
STEPS = [
    """
    CREATE TABLE users(id INTEGER PRIMARY KEY, zone TEXT, blocked INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE letters(
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id),
        state TEXT NOT NULL DEFAULT 'draft' CHECK(state IN ('draft', 'sealed', 'opened')),
        written TEXT, open_day TEXT, open_at REAL, status INTEGER, touched REAL NOT NULL,
        tries INTEGER NOT NULL DEFAULT 0, greeted INTEGER NOT NULL DEFAULT 0  -- greeted: конверт с датой уже пришёл
    );
    CREATE UNIQUE INDEX one_draft ON letters(user_id) WHERE state = 'draft';
    CREATE INDEX letters_due ON letters(open_at) WHERE state = 'sealed';
    -- части письма в том порядке, в котором их прислали; sent: эта часть уже доставлена
    CREATE TABLE parts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, letter_id INTEGER NOT NULL REFERENCES letters(id) ON DELETE CASCADE, kind TEXT NOT NULL,
        text BLOB, file TEXT, name TEXT, size INTEGER NOT NULL DEFAULT 0, source INTEGER, sent INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX parts_of ON parts(letter_id);
    """
]
HOUR = time(10)  # во сколько приходит письмо
GATHER = 0.6  # альбом приходит отдельными сообщениями: столько секунд ждём остальные
MAX_FILE = 20 * 1024 * 1024  # файлы крупнее Telegram ботам не отдаёт
MAX_PARTS, MAX_LETTERS = 30, 100
MAX_SPACE = 300 * 1024 * 1024  # столько места на диске может занять один человек
KINDS = {
    "text": ("текст", "текста", "текстов"), "photo": ("фото", "фото", "фото"), "voice": ("голосовое", "голосовых", "голосовых"),
    "video": ("видео", "видео", "видео"), "video_note": ("видеосообщение", "видеосообщения", "видеосообщений"),
    "audio": ("аудио", "аудио", "аудио"), "document": ("файл", "файла", "файлов"), "animation": ("гифка", "гифки", "гифок"),
}
HINTS = (
    "Что вас сейчас радует больше всего?", "О чём вы мечтаете и что для этого уже сделали?", "Кто сейчас рядом и за что вы им благодарны?",
    "Чего вы боитесь? Через год будет интересно узнать, сбылось ли это.", "Какая песня сегодня в голове?", "Опишите обычный вторник: он забудется первым.",
    "Что вы хотите бросить и что начать?", "Сколько сейчас стоит кофе, проезд и ваша аренда?", "Какой совет вы дали бы себе год назад?",
    "Чем вы гордитесь за последний месяц?", "Какой вы видите свою жизнь в день, когда откроете письмо?", "Что смешного случилось на этой неделе?",
    "Какой вопрос вы хотите задать себе будущему?", "Что вы сейчас читаете, смотрите, во что играете?", "Сфотографируйте свой стол или вид из окна.",
    "Запишите голосом, что происходит вокруг прямо сейчас.",
)
HELP = f"""<b>Как написать письмо</b>
Присылайте текст, фото, голосовые, видео и файлы: всё сложится в одно письмо. Потом нажмите «Запечатать» и выберите дату.

<b>Когда оно откроется</b>
В выбранный день в {HOUR:%H:%M} по вашему времени. Самый дальний срок {dates.MAX_YEARS} лет.

<b>Где оно хранится</b>
У бота, а не в Telegram: удалите этот чат, и письмо всё равно придёт. До открытия я не показываю его даже вам. После доставки копия стирается."""


class Ask(StatesGroup):
    day = State()
    clock = State()


class User:
    def __init__(self, row: Row, app: App) -> None:
        self.id, self.zone_name, self.zone = row["id"], row["zone"], zone(row["zone"])
        self.now = app.now().astimezone(self.zone)
        self.today = self.now.date()


def full_day(day: date) -> str:
    return f"{day.day} {MONTHS[day.month - 1]} {day.year} года"


def build(app: App) -> None:
    r, db, bot = app.router, app.db, app.bot
    r.message.filter(F.chat.type == "private")
    data = Path(app.env.get("DB_PATH") or HOME / "data" / "bot.db").parent
    safe = Safe(Path(app.env.get("FILES_PATH") or data / "letters"), app.env.get("SECRET", ""))
    updates: dict[int, asyncio.Task] = {}

    async def get_user(number: int) -> User:
        row = await db.one("SELECT * FROM users WHERE id = ?", number)
        if not row:
            await db.run("INSERT OR IGNORE INTO users(id, zone) VALUES(?, ?)", number, app.env.get("TIMEZONE") or None)
            row = await db.one("SELECT * FROM users WHERE id = ?", number)
        return User(row, app)

    async def draft(owner: int) -> Row | None:
        return await db.one("SELECT * FROM letters WHERE user_id = ? AND state = 'draft'", owner)

    async def inside(letter: int) -> str:
        """«текст, 2 фото и голосовое» — что лежит в письме, без содержания."""
        rows = await db.all("SELECT kind, count(*) AS n FROM parts WHERE letter_id = ? GROUP BY kind ORDER BY min(id)", letter)
        words = [plural(x["n"], *KINDS[x["kind"]]) if x["n"] == 1 else count(x["n"], *KINDS[x["kind"]]) for x in rows]
        return " и ".join([", ".join(words[:-1]), words[-1]]) if len(words) > 1 else "".join(words)

    async def forget(letter: int) -> None:
        """Стирает письмо вместе с файлами."""
        files = [x["file"] for x in await db.all("SELECT file FROM parts WHERE letter_id = ? AND file IS NOT NULL", letter)]
        await db.run("DELETE FROM letters WHERE id = ?", letter)
        for name in files:
            await asyncio.to_thread(safe.drop, name)

    # --- письмо
    async def status(owner: int) -> None:
        """Одно сообщение внизу чата: что уже в письме. Альбом из десяти фото обновит его один раз."""
        await asyncio.sleep(GATHER)
        updates.pop(owner, None)
        letter = await draft(owner)
        if not letter:
            return
        text = f"✉️ В письме: {await inside(letter['id'])}.\nДобавьте ещё что-нибудь или запечатайте."
        with contextlib.suppress(TelegramAPIError):
            sent = await bot.send_message(owner, text, reply_markup=keys([("Запечатать", "seal", "primary")], [("Начать заново", "reset"), ("О чём ещё написать", "hint")]))
            old = await db.value("SELECT status FROM letters WHERE id = ?", letter["id"])
            await db.run("UPDATE letters SET status = ? WHERE id = ?", sent.message_id, letter["id"])
            await wipe(bot, owner, old)

    @r.message(F.content_type.in_(set(KINDS)) & ~F.text.startswith("/"), ~F.media_group_id.is_(False))
    async def collect(message: Message, state: FSMContext) -> None:
        if await state.get_state() == Ask.day.state and message.text:
            return await typed_day(message, state)
        if await state.get_state() == Ask.clock.state and message.text:
            return await typed_clock(message, state)
        await state.clear()  # вместо даты прислали фото: значит, письмо ещё пишут
        user, kind = await get_user(message.from_user.id), message.content_type
        item = getattr(message, kind)
        item = item[-1] if kind == "photo" else item
        if kind != "text" and (item.file_size or 0) > MAX_FILE:
            await message.answer("Файл больше 20 МБ сохранить на годы не получится. Пришлите поменьше.")
            return
        letter = await draft(user.id)
        if letter and await db.value("SELECT count(*) FROM parts WHERE letter_id = ?", letter["id"]) >= MAX_PARTS:
            await message.answer(f"В письме уже {MAX_PARTS} частей. Запечатайте его и начните следующее.")
            return
        name, size = None, item.file_size or 0 if kind != "text" else 0
        if size and size + await db.value("SELECT coalesce(sum(size), 0) FROM parts WHERE letter_id IN (SELECT id FROM letters WHERE user_id = ?)", user.id) > MAX_SPACE:
            await message.answer(f"Ваши письма уже занимают почти {MAX_SPACE // 1024 ** 2} МБ, этот файл не поместится. Пришлите поменьше.")
            return
        if kind != "text":
            await bot.send_chat_action(user.id, "upload_document")
            name = f"{secrets.token_hex(12)}.bin"
            content = (await bot.download(item)).read()
            await asyncio.to_thread(safe.put, name, content)
        words = message.html_text if message.text or message.caption else ""
        title = getattr(item, "file_name", None) if kind != "text" else None
        async with db.together():
            letter = await draft(user.id)
            number = letter["id"] if letter else await db.add("INSERT INTO letters(user_id, touched) VALUES(?, ?)", user.id, app.now().timestamp())
            await db.run("UPDATE letters SET touched = ? WHERE id = ?", app.now().timestamp(), number)
            await db.run(
                "INSERT INTO parts(letter_id, kind, text, file, name, size, source) VALUES(?, ?, ?, ?, ?, ?, ?)",
                number, kind, safe.lock(words.encode()), name, title, size, message.message_id,
            )
        if user.id not in updates:
            updates[user.id] = app.later(status(user.id))

    @r.callback_query(Tap("reset"))
    async def reset(call: CallbackQuery, args: list[str], state: FSMContext) -> None:
        await state.clear()
        letter = await draft(call.from_user.id)
        if letter and not args:
            await show(call, f"Стереть начатое письмо? В нём {await inside(letter['id'])}.", keys([("Стереть", "reset:yes", "danger"), ("Оставить", "keep")]))
            return
        if letter:
            await forget(letter["id"])
        await show(call, "Письмо стёрто. Напишите новое, когда захотите.")

    @r.callback_query(Tap("keep"))
    async def keep(call: CallbackQuery, state: FSMContext) -> str | None:
        await state.clear()
        letter = await draft(call.from_user.id)
        if not letter:
            await show(call, "Сейчас начатых писем нет. Напишите новое.")
            return None
        text = f"✉️ В письме: {await inside(letter['id'])}.\nДобавьте ещё что-нибудь или запечатайте."
        await show(call, text, keys([("Запечатать", "seal", "primary")], [("Начать заново", "reset"), ("О чём ещё написать", "hint")]))
        return None

    # --- дата
    @r.callback_query(Tap("seal"))
    async def choose_day(call: CallbackQuery, state: FSMContext) -> str | None:
        user, letter = await get_user(call.from_user.id), await draft(call.from_user.id)
        if not letter:
            return "Письмо пустое. Сначала напишите что-нибудь"
        if await db.value("SELECT count(*) FROM letters WHERE user_id = ? AND state = 'sealed'", user.id) >= MAX_LETTERS:
            return f"Запечатано уже {MAX_LETTERS} писем, это предел"
        await state.set_state(Ask.day)
        tap = lambda title, day: (title, f"day:{day:%Y%m%d}")  # noqa: E731
        await show(call, "Когда открыть? Выберите или напишите дату: 25.12.2027, 5 мая, через 3 года.", keys(
            [tap("Через месяц", dates.add_months(user.today, 1)), tap("Через полгода", dates.add_months(user.today, 6))],
            [tap("Через год", dates.add_months(user.today, 12)), tap("Через 5 лет", dates.add_months(user.today, 60))],
            [tap(f"В Новый {user.today.year + 1} год", date(user.today.year + 1, 1, 1))] if (date(user.today.year + 1, 1, 1) - user.today).days > 1 else None,
            [("‹ Назад", "keep")],
        ))
        return None

    async def seal(event: Message | CallbackQuery, state: FSMContext, day: date | None) -> str | None:
        """Запечатывает письмо. Возвращает причину, если дата не подходит."""
        user, letter = await get_user(event.from_user.id), await draft(event.from_user.id)
        if reason := dates.problem(day, user.today):
            return reason
        if not letter:
            await state.clear()
            return "Письмо уже запечатано"
        moment = datetime.combine(day, HOUR, tzinfo=user.zone)
        if not await db.run(
            "UPDATE letters SET state = 'sealed', written = ?, open_day = ?, open_at = ? WHERE id = ? AND state = 'draft'",
            user.today.isoformat(), day.isoformat(), moment.timestamp(), letter["id"],
        ):
            return "Письмо уже запечатано"
        await state.clear()
        picture = await asyncio.to_thread(draw.sealed, day)
        left = (day - user.today).days
        text = f"🔒 <b>Запечатано до {full_day(day)}</b>\nОткрою через {count(left, 'день', 'дня', 'дней')} в {HOUR:%H:%M}. До этого письмо не прочитать даже здесь."
        await bot.send_photo(user.id, BufferedInputFile(picture, "letter.png"), caption=text, reply_markup=keys([("Убрать письмо из чата", f"hide:{letter['id']}")], [("Мои письма", "list")]))
        await wipe(bot, user.id, letter["status"])
        if isinstance(event, CallbackQuery) and event.message and event.message.message_id != letter["status"]:
            await wipe(bot, user.id, event.message.message_id)
        return None

    @r.callback_query(Tap("day"))
    async def picked_day(call: CallbackQuery, args: list[str], state: FSMContext) -> str | None:
        return await seal(call, state, datetime.strptime(args[0], "%Y%m%d").date())

    async def typed_day(message: Message, state: FSMContext) -> None:
        user = await get_user(message.from_user.id)
        if reason := await seal(message, state, dates.read_date(message.text, user.today)):
            await message.answer(f"{reason}.")

    @r.callback_query(Tap("hide"))
    async def hide(call: CallbackQuery, args: list[str]) -> str:
        """Убирает из чата исходные сообщения, чтобы письмо стало сюрпризом."""
        letter = await sealed_letter(call.from_user.id, args[0])
        rows = await db.all("SELECT source FROM parts WHERE letter_id = ? AND source IS NOT NULL", letter["id"]) if letter else []
        gone = [await wipe(bot, call.from_user.id, x["source"]) for x in rows]
        if letter:
            await db.run("UPDATE parts SET source = NULL WHERE letter_id = ?", letter["id"])
        if call.message:
            with contextlib.suppress(TelegramAPIError):
                await call.message.edit_reply_markup(reply_markup=keys([("Мои письма", "list")]))
        if not rows:
            return "Уже убрано"
        return "Убрал. Теперь письмо только у меня" if all(gone) else "Часть сообщений убрать не вышло: удалите их вручную"

    # --- список
    async def letter_list(user: User) -> tuple[str, InlineKeyboardMarkup]:
        rows = await db.all("SELECT * FROM letters WHERE user_id = ? AND state = 'sealed' ORDER BY open_at LIMIT 20", user.id)
        started = await draft(user.id)
        tail = f"\n\nНачатое письмо: {await inside(started['id'])}." if started else ""
        if not rows:
            return f"Запечатанных писем нет.{tail}" + ("" if started else " Напишите первое прямо сейчас."), keys([("Продолжить", "keep")] if started else None)
        lines = [f"{n}. {full_day(date.fromisoformat(x['open_day']))}\n    <i>написано {full_day(date.fromisoformat(x['written']))}</i>" for n, x in enumerate(rows, 1)]
        buttons = [(str(n), f"letter:{x['id']}") for n, x in enumerate(rows, 1)]
        return "🔒 <b>Откроются:</b>\n" + "\n".join(lines) + tail, keys(*(buttons[i : i + 5] for i in range(0, len(buttons), 5)), [("Продолжить начатое", "keep")] if started else None)

    @r.message(Command("list"))
    async def listing(message: Message, state: FSMContext) -> None:
        await state.clear()
        await show(message, *await letter_list(await get_user(message.from_user.id)))

    @r.callback_query(Tap("list"))
    async def list_button(call: CallbackQuery) -> None:
        text, kb = await letter_list(await get_user(call.from_user.id))
        await show(call, text, kb)

    async def sealed_letter(owner: int, number: str) -> Row | None:
        return await db.one("SELECT * FROM letters WHERE id = ? AND user_id = ? AND state = 'sealed'", int(number), owner)

    @r.callback_query(Tap("letter"))
    async def letter_card(call: CallbackQuery, args: list[str]) -> str | None:
        user, letter = await get_user(call.from_user.id), await sealed_letter(call.from_user.id, args[0])
        if not letter:
            await show(call, *await letter_list(user))
            return "Этого письма уже нет"
        day = date.fromisoformat(letter["open_day"])
        text = (
            f"🔒 <b>Письмо от {full_day(date.fromisoformat(letter['written']))}</b>\nОткроется {full_day(day)}, через {count((day - user.today).days, 'день', 'дня', 'дней')}.\n"
            f"Внутри: {await inside(letter['id'])}. Содержание до этого дня не показываю."
        )
        await show(call, text, keys([("Удалить навсегда", f"burn:{letter['id']}:ask", "danger"), ("‹ Назад", "list")]))
        return None

    @r.callback_query(Tap("burn"))
    async def burn(call: CallbackQuery, args: list[str]) -> str | None:
        user, letter = await get_user(call.from_user.id), await sealed_letter(call.from_user.id, args[0])
        if not letter:
            return "Этого письма уже нет"
        if args[1] == "ask":
            await show(call, "Удалить письмо, не открывая? Восстановить его будет нельзя.", keys([("Удалить", f"burn:{letter['id']}:yes", "danger"), ("Оставить", f"letter:{letter['id']}")]))
            return None
        await forget(letter["id"])
        await show(call, *await letter_list(user))
        return "Удалил"

    # --- прочее
    @r.my_chat_member()
    async def stopped_or_back(event: ChatMemberUpdated) -> None:
        await db.run("UPDATE users SET blocked = ? WHERE id = ?", event.new_chat_member.status == "kicked", event.from_user.id)

    @r.message(CommandStart())
    async def start(message: Message, state: FSMContext) -> None:
        await state.clear()
        user = await get_user(message.from_user.id)
        await db.run("UPDATE users SET blocked = 0 WHERE id = ?", user.id)
        zone_note = f"\n\n<i>Время: {zone_title(user.zone_name)}, сейчас {user.now:%H:%M}. Изменить: /settings</i>" if user.zone_name else ""
        await message.answer(
            "Напишите письмо себе в будущее. Можно текст, фото, голосовые, видео: всё сложится в один конверт. Потом выберете, когда его открыть.\n\n"
            f"Начните с простого: {random.choice(HINTS)[0].lower() + random.choice(HINTS)[1:] if False else random.choice(HINTS)}{zone_note}",
            reply_markup=keys([("Другая подсказка", "hint")]),
        )

    @r.message(Command("help"))
    async def helps(message: Message) -> None:
        await message.answer(HELP)

    @r.message(Command("hint"))
    async def hint(message: Message) -> None:
        await message.answer(random.choice(HINTS), reply_markup=keys([("Ещё", "hint")]))

    @r.callback_query(Tap("hint"))
    async def another_hint(call: CallbackQuery) -> None:
        current = call.message.text if call.message else ""
        text = random.choice([x for x in HINTS if x != current])
        if current in HINTS:
            await show(call, text, keys([("Ещё", "hint")]))
        else:
            await bot.send_message(call.from_user.id, text, reply_markup=keys([("Ещё", "hint")]))

    async def ask_zone(event: Message | CallbackQuery, user: User, state: FSMContext) -> None:
        await state.set_state(Ask.clock)
        text = f"<b>Часовой пояс:</b> {zone_title(user.zone_name)}, сейчас {user.now:%H:%M}\n\nВыберите город, где часы идут так же, как у вас. Или напишите, который у вас час, например {app.now():%H:%M}."
        await show(event, text, keys(*zone_rows(app.now(), "zone")))

    @r.message(Command("settings"))
    async def settings(message: Message, state: FSMContext) -> None:
        await ask_zone(message, await get_user(message.from_user.id), state)

    async def set_zone(owner: int, name: str) -> str:
        """Письма открываются в десять утра по новому времени."""
        await get_user(owner)
        async with db.together():
            await db.run("UPDATE users SET zone = ? WHERE id = ?", name, owner)
            for x in await db.all("SELECT id, open_day FROM letters WHERE user_id = ? AND state = 'sealed'", owner):
                at = datetime.combine(date.fromisoformat(x["open_day"]), HOUR, tzinfo=zone(name))
                await db.run("UPDATE letters SET open_at = ? WHERE id = ?", at.timestamp(), x["id"])
        user = await get_user(owner)
        return f"Часы сверили: {zone_title(name)}, сейчас {user.now:%H:%M}. Письма будут приходить в {HOUR:%H:%M}."

    @r.callback_query(Tap("zone"))
    async def zone_button(call: CallbackQuery, args: list[str], state: FSMContext) -> None:
        await state.clear()
        await show(call, await set_zone(call.from_user.id, ":".join(args)))

    async def typed_clock(message: Message, state: FSMContext) -> None:
        if not (name := zone_by_clock(message.text, app.now())):
            await message.answer(f"Напишите время цифрами, например {app.now():%H:%M}, или выберите город выше.")
            return
        await state.clear()
        await message.answer(await set_zone(message.from_user.id, name))

    @r.message(F.text)
    async def unknown(message: Message) -> None:
        await message.answer("Такой команды нет. Мои письма: /list")

    @r.message()
    async def unsupported(message: Message) -> None:
        await message.answer("Это в письмо не положить. Подойдут текст, фото, видео, голосовые и файлы.")

    # --- доставка
    async def open_letters(app: App) -> None:
        now = app.now().timestamp()
        due = "SELECT l.* FROM letters l JOIN users u ON u.id = l.user_id WHERE l.state = 'sealed' AND l.open_at <= ? AND NOT u.blocked ORDER BY l.open_at LIMIT 50"
        for letter in await db.all(due, now):
            # следующая попытка назначается заранее: через 5, 10, 20… минут, но не реже раза в сутки.
            # Если бот упадёт посреди доставки, письмо не потеряется и не придёт дважды
            pause = min(86400, 300 * 2 ** min(letter["tries"], 9))
            if not await db.run("UPDATE letters SET open_at = ?, tries = tries + 1 WHERE id = ? AND tries = ? AND state = 'sealed'", now + pause, letter["id"], letter["tries"]):
                continue
            try:
                await deliver(letter)
            except Blocked:  # придёт, как только человек вернётся
                await db.run("UPDATE users SET blocked = 1 WHERE id = ?", letter["user_id"])
                await db.run("UPDATE letters SET open_at = ?, tries = 0 WHERE id = ?", letter["open_at"], letter["id"])
            except (TelegramAPIError, OSError, WrongKey) as e:
                log.error("Письмо %s пока не доставлено, повторю через %s мин: %s", letter["id"], pause // 60, e)

    async def deliver(letter: Row) -> None:
        """Каждая часть отмечается сразу после отправки: после сбоя доставка продолжится с места остановки."""
        owner = letter["user_id"]
        parts = await db.all("SELECT * FROM parts WHERE letter_id = ? AND NOT sent ORDER BY id", letter["id"])
        texts = [safe.unlock(x["text"] or b"").decode() for x in parts]  # проверяем ключ до того, как что-то отправить
        if not letter["greeted"]:
            written, promised = date.fromisoformat(letter["written"]), date.fromisoformat(letter["open_day"])
            today = app.now().astimezone(zone(await db.value("SELECT zone FROM users WHERE id = ?", owner))).date()
            picture = await asyncio.to_thread(draw.opened, written, dates.distance(written, today))
            late = f"\nОно должно было прийти {full_day(promised)}, но доставка задержалась." if today > promised else ""
            await reach(bot.send_photo(owner, BufferedInputFile(picture, "letter.png"), caption=f"📬 <b>Письмо из прошлого</b>\nВы написали его {full_day(written)}.{late}"))
            await db.run("UPDATE letters SET greeted = 1 WHERE id = ?", letter["id"])
        for part, text in zip(parts, texts, strict=True):
            content = await asyncio.to_thread(safe.get, part["file"]) if part["file"] else None
            await reach(send_part(owner, part, text, content))
            await db.run("UPDATE parts SET sent = 1 WHERE id = ?", part["id"])
            await asyncio.sleep(0.3 if len(parts) > 5 else 0)
        await db.run("UPDATE letters SET state = 'opened' WHERE id = ?", letter["id"])
        await forget(letter["id"])
        with contextlib.suppress(TelegramAPIError):
            await bot.send_message(owner, "Вот и всё письмо. Хотите ответить себе в будущее? Просто напишите сюда.")

    async def check_key(app: App) -> None:
        """Если SECRET потеряли или поменяли, об этом лучше узнать сейчас, а не через год."""
        if not safe.box:
            log.warning("SECRET в .env не задан: письма хранятся на диске без шифрования")
        for x in await db.all("SELECT text FROM parts WHERE text IS NOT NULL LIMIT 1") + await db.all("SELECT text FROM parts WHERE text IS NOT NULL ORDER BY id DESC LIMIT 1"):
            try:
                safe.unlock(x["text"])
            except WrongKey as e:
                log.error("%s. Верните прежний SECRET, иначе сохранённые письма не открыть", e)
                return

    def send_part(owner: int, part: Row, text: str, content: bytes | None):
        if part["kind"] == "text":
            return bot.send_message(owner, text)
        names = {"photo": "photo.jpg", "voice": "voice.ogg", "video": "video.mp4", "video_note": "video.mp4", "audio": "audio.mp3", "animation": "animation.mp4"}
        file = BufferedInputFile(content, part["name"] or names.get(part["kind"], "file"))
        if part["kind"] == "video_note":
            return bot.send_video_note(owner, file)
        return getattr(bot, f"send_{part['kind']}")(owner, file, caption=text or None)

    async def clean(app: App) -> None:
        """Брошенные черновики стираются через 90 дней."""
        for x in await db.all("SELECT id FROM letters WHERE state = 'draft' AND touched < ?", (app.now() - timedelta(days=90)).timestamp()):
            await forget(x["id"])

    app.every(0, check_key)
    app.every(20, open_letters)
    app.every(3600, clean)


__all__ = ["ABOUT", "STEPS", "build"]
