"""Каркас бота: настройки, база, отправка сообщений, запуск.

Файл общий для нескольких небольших ботов. Всё, что относится к конкретному боту, лежит рядом, в app.py.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite
from aiogram import BaseMiddleware, Bot, Dispatcher, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.filters import Filter
from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StorageKey
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.methods import GetUpdates
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
    CallbackQuery,
    CopyTextButton,
    ErrorEvent,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputProfilePhotoStatic,
    Message,
    ReplyParameters,
)

log = logging.getLogger("bot")
HOME = Path(__file__).resolve().parent.parent


# ---------- кнопки ----------
def keys(*rows: list[tuple] | None) -> InlineKeyboardMarkup:
    """Клавиатура под сообщением: keys([("Готово", "done:5", "success"), ("Сайт", "https://…")], …)

    Третий элемент задаёт цвет: success, danger или primary. Адрес вида copy:текст копирует текст.
    """
    result = []
    for row in rows:
        line = []
        for text, action, *style in row or []:
            button: dict[str, Any] = {"text": text, "style": style[0] if style else None}
            if action.startswith(("https://", "http://", "tg://")):
                button["url"] = action
            elif action.startswith("copy:"):
                button["copy_text"] = CopyTextButton(text=action[5:])
            else:
                button["callback_data"] = action
            line.append(InlineKeyboardButton(**button))
        if line:
            result.append(line)
    return InlineKeyboardMarkup(inline_keyboard=result)


class Tap(Filter):
    """Нажатие кнопки. Tap("done") поймает «done:5» и передаст обработчику args == ["5"]."""

    def __init__(self, name: str) -> None:
        self.name = name

    async def __call__(self, call: CallbackQuery) -> bool | dict[str, Any]:
        name, *args = (call.data or "").split(":")
        return {"args": args} if name == self.name else False


@dataclass(frozen=True)
class Alert:
    """Ответ на нажатие кнопки, который нужно закрыть вручную."""

    text: str


# ---------- база ----------
class Database:
    """SQLite для асинхронного кода.

    steps — история схемы. Чтобы изменить таблицы, допишите шаг в конец списка: старая база обновится сама.
    """

    BASE = """CREATE TABLE IF NOT EXISTS states(key TEXT PRIMARY KEY, state TEXT, data TEXT NOT NULL DEFAULT '{}', at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);"""

    def __init__(self, path: Path | str, steps: list[str]) -> None:
        self.path, self.steps = path, steps
        self.lock = asyncio.Lock()
        self.inside: ContextVar[bool] = ContextVar("inside", default=False)

    async def open(self) -> Database:
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = await aiosqlite.connect(self.path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        for setting in ("journal_mode = WAL", "foreign_keys = ON", "busy_timeout = 5000", "synchronous = NORMAL"):
            await self.db.execute(f"PRAGMA {setting}")
        await self.db.executescript(self.BASE)
        done = await self.value("PRAGMA user_version")
        for n, step in enumerate(self.steps[done:], done + 1):
            await self.db.executescript(f"BEGIN; {step}; PRAGMA user_version = {n}; COMMIT;")
        return self

    async def close(self) -> None:
        await self.db.close()

    async def _execute(self, sql: str, args: tuple) -> aiosqlite.Cursor:
        if self.inside.get():
            return await self.db.execute(sql, args)
        async with self.lock:
            return await self.db.execute(sql, args)

    async def all(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        return list(await (await self._execute(sql, args)).fetchall())

    async def one(self, sql: str, *args: Any) -> sqlite3.Row | None:
        return await (await self._execute(sql, args)).fetchone()

    async def value(self, sql: str, *args: Any) -> Any:
        row = await self.one(sql, *args)
        return row[0] if row else None

    async def run(self, sql: str, *args: Any) -> int:
        """Возвращает число изменённых строк: 0 значит, что менять было нечего."""
        return (await self._execute(sql, args)).rowcount

    async def add(self, sql: str, *args: Any) -> int:
        """Возвращает номер новой строки."""
        return (await self._execute(sql, args)).lastrowid or 0

    @contextlib.asynccontextmanager
    async def together(self) -> AsyncIterator[None]:
        """Всё внутри блока применится целиком или не применится совсем."""
        async with self.lock:
            token = self.inside.set(True)
            try:
                await self.db.execute("BEGIN IMMEDIATE")
                try:
                    yield
                except BaseException:
                    await self.db.execute("ROLLBACK")
                    raise
                await self.db.execute("COMMIT")
            finally:
                self.inside.reset(token)


class States(BaseStorage):
    """Диалоги хранятся в базе, поэтому перезапуск бота их не обрывает. Через сутки забываются."""

    LIFE = 24 * 3600

    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def name(key: StorageKey) -> str:
        return f"{key.chat_id}:{key.user_id}:{key.thread_id or 0}:{key.destiny}"

    async def set_state(self, key: StorageKey, state: str | State | None = None) -> None:
        value = state.state if isinstance(state, State) else state
        await self.db.run(
            "INSERT INTO states(key, state, at) VALUES(?, ?, ?) ON CONFLICT(key) DO UPDATE SET state = excluded.state, at = excluded.at",
            self.name(key), value, time.time(),
        )

    async def get_state(self, key: StorageKey) -> str | None:
        return await self.db.value("SELECT state FROM states WHERE key = ? AND at > ?", self.name(key), time.time() - self.LIFE)

    async def set_data(self, key: StorageKey, data: Any) -> None:
        await self.db.run(
            "INSERT INTO states(key, data, at) VALUES(?, ?, ?) ON CONFLICT(key) DO UPDATE SET data = excluded.data, at = excluded.at",
            self.name(key), json.dumps(dict(data), ensure_ascii=False), time.time(),
        )

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        data = await self.db.value("SELECT data FROM states WHERE key = ? AND at > ?", self.name(key), time.time() - self.LIFE)
        return json.loads(data) if data else {}

    async def close(self) -> None:
        """База закрывается отдельно."""


# ---------- отправка ----------
class Blocked(Exception):
    """Писать некому: человек остановил бота или удалил аккаунт."""


async def reach(request: Awaitable[Any]) -> Any:
    """Сообщение из фоновой задачи. Если человек недоступен, вместо десятка ошибок будет одна: Blocked."""
    try:
        return await request
    except TelegramForbiddenError as e:
        raise Blocked from e
    except TelegramBadRequest as e:
        if "chat not found" in e.message or "user not found" in e.message:
            raise Blocked from e
        raise


async def answer_to(message: Message, text: str, kb: InlineKeyboardMarkup | None = None) -> Message:
    """Ответ на сообщение человека. Если он успел его удалить, ответ всё равно придёт."""
    return await message.answer(text, reply_markup=kb, reply_parameters=quote(message.message_id))


def quote(message: int | None) -> ReplyParameters | None:
    return ReplyParameters(message_id=message, allow_sending_without_reply=True) if message else None


async def show(event: Message | CallbackQuery, text: str, kb: InlineKeyboardMarkup | None = None) -> Message | None:
    """Меняет сообщение под нажатой кнопкой. Если его уже не изменить, присылает новое."""
    if isinstance(event, Message):
        return await event.answer(text, reply_markup=kb)
    message = event.message
    if isinstance(message, Message) and message.text:
        try:
            result = await message.edit_text(text, reply_markup=kb)
            return result if isinstance(result, Message) else message
        except TelegramBadRequest as e:
            if "not modified" in e.message:
                return message
    return await event.bot.send_message(event.from_user.id if not message else message.chat.id, text, reply_markup=kb)


async def wipe(bot: Bot, chat: int, message: int | None) -> bool:
    """Удаляет сообщение. Старше двух суток Telegram удалять не даёт, это не ошибка."""
    if not message:
        return False
    try:
        return bool(await bot.delete_message(chat, message))
    except TelegramAPIError:
        return False


class Patience(BaseRequestMiddleware):
    """Если Telegram просит подождать или связь мигнула, запрос повторяется."""

    async def __call__(self, make_request: Any, bot: Bot, method: Any) -> Any:
        for attempt in range(3):
            try:
                return await make_request(bot, method)
            except TelegramRetryAfter as e:
                if e.retry_after > 90:
                    raise
                await asyncio.sleep(e.retry_after + 0.5)
            except (TelegramNetworkError, TelegramServerError):
                if isinstance(method, GetUpdates):
                    raise
                await asyncio.sleep(1 + 2 * attempt)
        return await make_request(bot, method)


# ---------- вокруг обработчиков ----------
class Calm(BaseMiddleware):
    """Защита от частых нажатий: не больше limit действий за window секунд от одного человека."""

    def __init__(self, limit: int = 25, window: float = 10) -> None:
        self.limit, self.window = limit, window
        self.seen: dict[int, deque[float]] = defaultdict(deque)

    async def __call__(self, handler: Any, event: Message | CallbackQuery, data: dict[str, Any]) -> Any:
        if not event.from_user:
            return await handler(event, data)
        now, times = time.monotonic(), self.seen[event.from_user.id]
        while times and now - times[0] > self.window:
            times.popleft()
        times.append(now)
        if len(self.seen) > 10_000:
            self.seen = defaultdict(deque, {k: v for k, v in self.seen.items() if v and now - v[-1] < self.window})
        if len(times) <= self.limit:
            return await handler(event, data)
        if len(times) == self.limit + 1 or isinstance(event, CallbackQuery):
            with contextlib.suppress(TelegramAPIError):
                await event.answer("Слишком быстро. Подождите несколько секунд")
        return None


class Toast(BaseMiddleware):
    """Отвечает на каждое нажатие кнопки. Обработчику достаточно вернуть строку или Alert."""

    async def __call__(self, handler: Any, call: CallbackQuery, data: dict[str, Any]) -> Any:
        result = await handler(call, data)
        text = result.text if isinstance(result, Alert) else result if isinstance(result, str) else None
        with contextlib.suppress(TelegramBadRequest):  # кнопку нажали, пока бот был выключен
            await call.answer(text, show_alert=isinstance(result, Alert))
        return result


async def on_error(event: ErrorEvent, app: App) -> bool:
    if app.strict:
        raise event.exception
    if isinstance(event.exception, TelegramForbiddenError):
        return True  # человек остановил бота посреди разговора
    log.error("Сбой в обработчике", exc_info=event.exception)
    with contextlib.suppress(TelegramAPIError):
        if call := event.update.callback_query:
            await call.answer("Не получилось. Попробуйте ещё раз", show_alert=True)
        elif message := event.update.message:
            await message.answer("Не получилось. Попробуйте ещё раз чуть позже.")
    return True


async def old_button(call: CallbackQuery) -> Alert:
    return Alert("Эта кнопка устарела. Откройте меню заново командой /start")


# ---------- приложение ----------
@dataclass(frozen=True)
class About:
    """Как бот представляется. Попадает в Telegram при первом запуске."""

    description: str  # видно в пустом чате до кнопки «Начать», до 512 знаков
    short: str  # видно в профиле бота, до 120 знаков
    commands: dict[str, str]
    group_commands: dict[str, str] = field(default_factory=dict)


class App:
    """Собранный бот: запросы к Telegram, база, настройки, фоновые задачи."""

    def __init__(self, bot: Bot, db: Database, env: dict[str, str], calm: Calm | None = None, strict: bool = False) -> None:
        self.bot, self.db, self.env, self.strict = bot, db, env, strict
        self.dp = Dispatcher(storage=States(db), events_isolation=SimpleEventIsolation(), app=self)
        self.router = Router()
        self.jobs: list[tuple[float, Callable[[App], Coroutine[Any, Any, Any]]]] = []
        self.tasks: set[asyncio.Task] = set()
        calm = calm or Calm()
        for observer in (self.dp.message, self.dp.callback_query):
            observer.outer_middleware(calm)
        self.dp.callback_query.middleware(Toast())
        self.dp.errors.register(on_error)
        self.dp.include_router(self.router)
        leftovers = Router()
        leftovers.callback_query.register(old_button)
        self.dp.include_router(leftovers)

    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def every(self, seconds: float, job: Callable[[App], Coroutine[Any, Any, Any]]) -> None:
        """Фоновая задача: запускается вместе с ботом и повторяется. seconds=0 — только один раз при запуске."""
        self.jobs.append((seconds, job))

    def later(self, work: Coroutine[Any, Any, Any]) -> asyncio.Task:
        """Запускает работу, которую не нужно ждать. Ошибка попадёт в журнал."""
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self._finished)
        return task

    def _finished(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and (error := task.exception()):
            log.error("Сбой в фоновой работе", exc_info=error)

    async def _repeat(self, seconds: float, job: Callable[[App], Coroutine[Any, Any, Any]]) -> None:
        while True:
            try:
                await job(self)
            except Exception:
                log.exception("Сбой в фоновой задаче %s", job.__name__)
            if not seconds:
                return
            await asyncio.sleep(seconds)

    async def start_jobs(self) -> None:
        for seconds, job in self.jobs:
            self.later(self._repeat(seconds, job))

    async def stop_jobs(self) -> None:
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)


# ---------- запуск ----------
class SetupError(Exception):
    """Бот не запустится, пока человек не поправит настройки."""


def read_env(path: Path = HOME / ".env") -> dict[str, str]:
    """Настройки из файла .env. Переменные окружения важнее файла."""
    values = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name, sign, value = line.partition("=")
            if sign and not name.lstrip().startswith("#"):
                values[name.strip()] = re.sub(r"\s+#.*$", "", value).strip().strip("\"'")
    return {**values, **os.environ}


class HideToken(logging.Filter):
    """Токен не должен попасть в журнал, даже внутри чужой ошибки."""

    def __init__(self, token: str) -> None:
        super().__init__()
        self.token = token

    def filter(self, record: logging.LogRecord) -> bool:
        if self.token in (text := record.getMessage()):
            record.msg, record.args = text.replace(self.token, "***"), ()
        if record.exc_info and self.token in (trace := logging.Formatter().formatException(record.exc_info)):
            record.exc_text = trace.replace(self.token, "***")
        return True


async def introduce(app: App, about: About, avatar: Path | None = None) -> None:
    """Команды, описание и аватар. Описание и аватар, которые вы поставили сами, остаются как есть."""
    picture = avatar.read_bytes() if avatar and avatar.is_file() else b""
    mark = hashlib.sha256(repr(about).encode() + picture).hexdigest()
    if await app.db.value("SELECT value FROM meta WHERE key = 'about'") == mark:
        return
    bot = app.bot
    menu = [BotCommand(command=k, description=v) for k, v in about.commands.items()]
    await bot.set_my_commands(menu, scope=BotCommandScopeAllPrivateChats())
    if about.group_commands:
        menu = [BotCommand(command=k, description=v) for k, v in about.group_commands.items()]
        await bot.set_my_commands(menu, scope=BotCommandScopeAllGroupChats())
    if not (await bot.get_my_description()).description:
        await bot.set_my_description(about.description)
    if not (await bot.get_my_short_description()).short_description:
        await bot.set_my_short_description(about.short)
    if picture and not (await bot.get_user_profile_photos(bot.id, limit=1)).total_count:
        await bot.set_my_profile_photo(InputProfilePhotoStatic(photo=FSInputFile(avatar)))
    await app.db.run("INSERT OR REPLACE INTO meta VALUES('about', ?)", mark)


def make_bot(token: str, session: Any = None) -> Bot:
    bot = Bot(token, session=session, default=DefaultBotProperties(parse_mode="HTML", link_preview_is_disabled=True))
    bot.session.middleware(Patience())
    return bot


async def serve(about: About, steps: list[str], build: Callable[[App], Any], env: dict[str, str]) -> None:
    token = env.get("BOT_TOKEN", "")
    if not re.fullmatch(r"\d+:[\w-]{30,}", token):
        raise SetupError("Нет токена. Создайте бота у @BotFather и впишите токен в файл .env:\nBOT_TOKEN=123456:ABC…")
    for handler in logging.getLogger().handlers:
        handler.addFilter(HideToken(token))
    db = await Database(Path(env.get("DB_PATH") or HOME / "data" / "bot.db"), steps).open()
    bot = make_bot(token)
    app = App(bot, db, env)
    try:
        await db.run("DELETE FROM states WHERE at < ?", time.time() - States.LIFE)
        me = await bot.get_me()
        build(app)
        try:
            await introduce(app, about, Path(__file__).with_name("assets") / "avatar.jpg")
        except TelegramAPIError as e:
            log.warning("Описание бота не обновилось: %s", e)
        log.info("Бот запущен: https://t.me/%s", me.username)
        await app.start_jobs()
        await app.dp.start_polling(bot, allowed_updates=app.dp.resolve_used_update_types(), close_bot_session=False)
    except TelegramUnauthorizedError:
        raise SetupError("Telegram не принял токен. Проверьте BOT_TOKEN в файле .env") from None
    except TelegramNetworkError as e:
        raise SetupError(f"Нет связи с Telegram: {e.message}") from None
    finally:
        await app.stop_jobs()
        await bot.session.close()
        await db.close()


def main(about: About, steps: list[str], build: Callable[[App], Any]) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%d.%m %H:%M:%S")
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    try:
        asyncio.run(serve(about, steps, build, read_env()))
    except SetupError as e:
        print(e, file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        pass
