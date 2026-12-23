"""Telegram понарошку: хранит чаты в памяти и отказывает там же, где отказал бы настоящий.

    anna = self.person("Аня")
    await anna.says("/start")
    await anna.taps("Готово")
    self.assertIn("Сделано", anna.screen)

Токен и интернет для тестов не нужны.
"""
from __future__ import annotations

import asyncio
import html
import io
import itertools
import re
import unittest
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from aiogram.client.default import Default
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import File, Message, Poll, StickerSet, Update, User, UserProfilePhotos
from aiogram.types import BotDescription, BotShortDescription, ChatMemberAdministrator, ChatMemberMember, MessageId

from bot.app import ABOUT, STEPS, build
from bot.kit import App, Calm, Database, make_bot

TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "code", "pre", "a", "blockquote", "tg-spoiler", "span", "tg-emoji", "tg-time"}


def read_markup(text: str) -> str:
    """Текст без разметки. Незакрытый или неизвестный тег — ошибка, как в Telegram."""
    out, opened, pos = [], [], 0
    for m in re.finditer(r"<(/?)([a-zA-Z0-9-]+)(?:\s+[^<>]*)?>|<", text):
        out.append(text[pos : m.start()])
        pos, tag = m.end(), (m[2] or "").lower()
        if tag not in TAGS:
            raise ValueError(f"Unsupported start tag at offset {m.start()}: {text[m.start() : m.start() + 20]!r}")
        if not m[1]:
            opened.append(tag)
        elif not opened or opened.pop() != tag:
            raise ValueError(f"Unmatched end tag {tag!r}")
    if opened:
        raise ValueError(f"Can't find end tag corresponding to start tag {opened[-1]!r}")
    return html.unescape("".join(out) + text[pos:])


def size(text: str) -> int:
    """Telegram считает длину в UTF-16: эмодзи занимает два места."""
    return len(text.encode("utf-16-le")) // 2


@dataclass
class Note:
    """Сообщение в чате."""

    id: int
    chat: int
    author: dict[str, Any]
    at: datetime
    kind: str = "text"
    html: str = ""
    text: str = ""
    keyboard: Any = None
    file: bytes = b""
    reply: int | None = None
    silent: bool = False
    edited: bool = False
    fields: dict[str, Any] = field(default_factory=dict)

    @property
    def buttons(self) -> list[Any]:
        return [b for row in getattr(self.keyboard, "inline_keyboard", None) or [] for b in row]

    def __str__(self) -> str:
        rows = getattr(self.keyboard, "inline_keyboard", None) or []
        body = self.text if self.kind == "text" else f"<{self.kind}> {self.text}".rstrip()
        return "\n".join([body, *(" ".join(f"[{b.text}]" for b in row) for row in rows)])


class Telegram(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.me = {"id": 7000000001, "is_bot": True, "first_name": "Бот", "username": "demo_bot"}
        self.chats: dict[int, dict[int, Note]] = defaultdict(dict)
        self.info: dict[int, dict[str, Any]] = {}
        self.calls: list[Any] = []
        self.toasts: list[tuple[str | None, bool]] = []
        self.files: dict[str, bytes] = {}
        self.polls: dict[str, Note] = {}
        self.sets: dict[str, dict[str, Any]] = {}
        self.profile: dict[str, Any] = {}
        self.blocked: set[int] = set()
        self.admins: set[tuple[int, int]] = set()
        self.trouble: list[Any] = []  # ошибки, которые вернутся на ближайшие запросы
        self.now = lambda: datetime.now(timezone.utc)
        self.ids, self.updates = itertools.count(1), itertools.count(1)

    # --- то, чего ждёт aiogram
    async def close(self) -> None: ...

    async def stream_content(self, url: str, *args: Any, **kwargs: Any) -> Any:
        yield self.files[url.rsplit("/", 1)[1]]

    async def make_request(self, bot: Any, method: Any, timeout: int | None = None) -> Any:
        self.calls.append(method)
        if self.trouble:
            raise self.trouble.pop(0)(method)
        action = getattr(self, f"do_{type(method).__name__}", None)
        if not action:
            raise NotImplementedError(f"Понарошку этого запроса нет: {type(method).__name__}")
        self.bot, self.method = bot, method
        return action(method)

    def of(self, kind: str) -> list[Any]:
        """Все запросы одного вида: tg.of("SendMessage")"""
        return [c for c in self.calls if type(c).__name__ == kind]

    # --- проверки
    def bad(self, text: str) -> TelegramBadRequest:
        return TelegramBadRequest(method=self.method, message=f"Bad Request: {text}")

    def open(self, chat: int) -> int:
        if chat in self.blocked:
            raise TelegramForbiddenError(method=self.method, message="Forbidden: bot was blocked by the user")
        if chat not in self.info:
            raise TelegramForbiddenError(method=self.method, message="Forbidden: bot can't initiate conversation with a user")
        return chat

    def words(self, text: str | None, limit: int, mode: Any = None, empty: bool = True) -> str:
        mode = self.bot.default[mode.name] if isinstance(mode, Default) else mode
        try:
            plain = read_markup(text or "") if mode == "HTML" else text or ""
        except ValueError as e:
            raise self.bad(f"can't parse entities: {e}") from None
        if not empty and not plain.strip():
            raise self.bad("message text is empty")
        if size(plain) > limit:
            raise self.bad(f"text is too long: {size(plain)} > {limit}")
        return plain

    def markup(self, keyboard: Any) -> Any:
        rows = getattr(keyboard, "inline_keyboard", None) or []
        if sum(map(len, rows)) > 100 or any(len(r) > 8 for r in rows):
            raise self.bad("reply markup is too long")
        for b in itertools.chain(*rows):
            if not b.text.strip():
                raise self.bad("button text is empty")
            if b.callback_data is not None and not 1 <= len(b.callback_data.encode()) <= 64:
                raise self.bad("BUTTON_DATA_INVALID")
            if b.copy_text and not 1 <= size(b.copy_text.text) <= 256:
                raise self.bad("copy text is invalid")
            if b.style not in (None, "primary", "success", "danger"):
                raise self.bad("button style is invalid")
        return keyboard if rows or not hasattr(keyboard, "inline_keyboard") else None

    def picture(self, data: bytes) -> tuple[int, int, str]:
        from PIL import Image

        try:
            with Image.open(io.BytesIO(data)) as image:
                image.load()
                return *image.size, image.format or ""
        except OSError:
            raise self.bad("IMAGE_PROCESS_FAILED") from None

    def find(self, chat: int, message: int, what: str) -> Note:
        if message not in self.chats[chat]:
            raise self.bad(f"message to {what} not found")
        return self.chats[chat][message]

    # --- хранение
    def upload(self, source: Any) -> tuple[str, bytes]:
        if isinstance(source, str):
            if source not in self.files:
                raise self.bad("wrong file identifier/HTTP URL specified")
            return source, self.files[source]
        data = source.data if hasattr(source, "data") else Path(source.path).read_bytes()
        name = f"file{len(self.files) + 1}"
        self.files[name] = data
        return name, data

    def put(self, chat: int, author: dict[str, Any], **values: Any) -> Note:
        note = Note(next(self.ids), chat, author, self.now(), **values)
        self.chats[chat][note.id] = note
        return note

    def payload(self, note: Note, deep: bool = True) -> dict[str, Any]:
        result: dict[str, Any] = {"message_id": note.id, "date": note.at, "chat": self.info[note.chat], "from": note.author, **note.fields}
        if note.kind == "text":
            result["text"] = note.text
        elif note.text:
            result["caption"] = note.text
        if hasattr(note.keyboard, "inline_keyboard"):
            result["reply_markup"] = note.keyboard.model_dump(exclude_none=True)
        if deep and note.reply in self.chats[note.chat]:
            result["reply_to_message"] = self.payload(self.chats[note.chat][note.reply], deep=False)
        return result

    def message(self, note: Note) -> Message:
        return Message.model_validate(self.payload(note), context={"bot": self.bot})

    def reply_of(self, m: Any) -> int | None:
        target = m.reply_parameters.message_id if m.reply_parameters else None
        if target and target not in self.chats[m.chat_id]:
            if not m.reply_parameters.allow_sending_without_reply:
                raise self.bad("message to be replied not found")
            return None
        return target

    # --- запросы
    def do_SendMessage(self, m: Any) -> Message:
        text = self.words(m.text, 4096, m.parse_mode, empty=False)
        return self.message(self.put(
            self.open(m.chat_id), self.me, html=m.text, text=text, keyboard=self.markup(m.reply_markup),
            reply=self.reply_of(m), silent=bool(m.disable_notification),
        ))

    def _send_file(self, m: Any, kind: str, fields: dict[str, Any] | None = None) -> Message:
        name, data = self.upload(getattr(m, kind))
        caption = getattr(m, "caption", None)
        text = self.words(caption, 1024, getattr(m, "parse_mode", None))
        body: Any = {"file_id": name, "file_unique_id": f"u{name}", **(fields or {})}
        if kind == "photo":
            w, h, _ = self.picture(data)
            if w + h > 10000 or max(w, h) > 20 * min(w, h):
                raise self.bad("PHOTO_INVALID_DIMENSIONS")
            body = [{**body, "width": w, "height": h}]
        return self.message(self.put(
            self.open(m.chat_id), self.me, kind=kind, html=caption or "", text=text, file=data, keyboard=self.markup(m.reply_markup),
            reply=self.reply_of(m), silent=bool(m.disable_notification), fields={kind: body},
        ))

    def do_SendPhoto(self, m: Any) -> Message:
        return self._send_file(m, "photo")

    def do_SendDocument(self, m: Any) -> Message:
        return self._send_file(m, "document", {"file_name": getattr(m.document, "filename", None)})

    def do_SendVoice(self, m: Any) -> Message:
        return self._send_file(m, "voice", {"duration": 5})

    def do_SendVideo(self, m: Any) -> Message:
        return self._send_file(m, "video", {"duration": 5, "width": 640, "height": 360})

    def do_SendAudio(self, m: Any) -> Message:
        return self._send_file(m, "audio", {"duration": 5})

    def do_SendAnimation(self, m: Any) -> Message:
        return self._send_file(m, "animation", {"duration": 5, "width": 320, "height": 240})

    def do_SendVideoNote(self, m: Any) -> Message:
        return self._send_file(m, "video_note", {"duration": 5, "length": 240})

    def do_SendSticker(self, m: Any) -> Message:
        if not isinstance(m.sticker, str):
            self._check_sticker(m.sticker.data)
        return self._send_file(m, "sticker", {"type": "regular", "width": 512, "height": 512, "is_animated": False, "is_video": False})

    def _check_sticker(self, data: bytes) -> None:
        w, h, kind = self.picture(data)
        if max(w, h) != 512 or kind not in ("WEBP", "PNG"):
            raise self.bad(f"STICKER_PNG_DIMENSIONS: {w}×{h} {kind}")
        if len(data) > 512 * 1024:
            raise self.bad("STICKER_FILE_TOO_BIG")

    def do_EditMessageText(self, m: Any) -> Message:
        note = self.find(self.open(m.chat_id), m.message_id, "edit")
        if note.kind != "text":
            raise self.bad("there is no text in the message to edit")
        text, keyboard = self.words(m.text, 4096, m.parse_mode, empty=False), self.markup(m.reply_markup)
        return self._change(note, html=m.text, text=text, keyboard=keyboard)

    def do_EditMessageCaption(self, m: Any) -> Message:
        note = self.find(self.open(m.chat_id), m.message_id, "edit")
        text = self.words(m.caption, 1024, m.parse_mode)
        return self._change(note, html=m.caption or "", text=text, keyboard=self.markup(m.reply_markup))

    def do_EditMessageReplyMarkup(self, m: Any) -> Message:
        note = self.find(self.open(m.chat_id), m.message_id, "edit")
        return self._change(note, keyboard=self.markup(m.reply_markup))

    def do_EditMessageMedia(self, m: Any) -> Message:
        note = self.find(self.open(m.chat_id), m.message_id, "edit")
        if note.kind in ("text", "sticker", "poll"):
            raise self.bad("message can't be edited")
        name, data = self.upload(m.media.media)
        w, h, _ = self.picture(data)
        text = self.words(m.media.caption, 1024, m.media.parse_mode)
        fields = {"photo": [{"file_id": name, "file_unique_id": f"u{name}", "width": w, "height": h}]}
        return self._change(note, html=m.media.caption or "", text=text, file=data, fields=fields, keyboard=self.markup(m.reply_markup))

    def _change(self, note: Note, **values: Any) -> Message:
        look = lambda k: k.model_dump(exclude_none=True) if hasattr(k, "model_dump") else k  # noqa: E731
        if all(look(getattr(note, k)) == look(v) for k, v in values.items()):
            raise self.bad("message is not modified: specified new message content and reply markup are exactly the same")
        for key, value in values.items():
            setattr(note, key, value)
        note.edited = True
        return self.message(note)

    def do_DeleteMessage(self, m: Any) -> bool:
        note = self.find(self.open(m.chat_id), m.message_id, "delete")
        if self.now() - note.at > timedelta(hours=48):
            raise self.bad("message can't be deleted for everyone")
        del self.chats[m.chat_id][m.message_id]
        return True

    def do_DeleteMessages(self, m: Any) -> bool:
        for number in m.message_ids:
            self.chats[self.open(m.chat_id)].pop(number, None)
        return True

    def do_CopyMessage(self, m: Any) -> MessageId:
        note = self.find(m.from_chat_id, m.message_id, "copy")
        copy = self.put(
            self.open(m.chat_id), self.me, kind=note.kind, html=note.html, text=note.text, file=note.file, fields=note.fields,
            keyboard=self.markup(m.reply_markup), reply=self.reply_of(m), silent=bool(m.disable_notification),
        )
        return MessageId(message_id=copy.id)

    def do_SendPoll(self, m: Any) -> Message:
        question = self.words(m.question, 300, m.question_parse_mode, empty=False)
        options = [self.words(o if isinstance(o, str) else o.text, 100, empty=False) for o in m.options]
        if not 1 <= len(options) <= 12:
            raise self.bad("poll must have 1-12 answer options")
        if m.type == "quiz" and (not m.correct_option_ids or not all(0 <= i < len(options) for i in m.correct_option_ids)):
            raise self.bad("wrong correct option ID specified")
        if self.words(m.explanation, 200, m.explanation_parse_mode).count("\n") > 2:
            raise self.bad("too many line feeds in the explanation")
        if m.open_period and not 5 <= m.open_period <= 2628000:
            raise self.bad("invalid poll close time specified")
        note = self.put(self.open(m.chat_id), self.me, kind="poll", html=html.escape(question), text=question, keyboard=self.markup(m.reply_markup))
        note.fields["poll"] = {
            "id": f"poll{note.id}", "question": question, "total_voter_count": 0, "is_closed": False, "is_anonymous": m.is_anonymous is not False,
            "options": [{"text": o, "voter_count": 0, "persistent_id": str(i)} for i, o in enumerate(options)], "type": m.type or "regular",
            "allows_multiple_answers": False, "allows_revoting": False, "members_only": False,
            "correct_option_ids": m.correct_option_ids, "explanation": m.explanation, "open_period": m.open_period,
        }
        self.polls[f"poll{note.id}"] = note
        return self.message(note)

    def do_StopPoll(self, m: Any) -> Poll:
        poll = self.find(self.open(m.chat_id), m.message_id, "stop").fields["poll"]
        if poll["is_closed"]:
            raise self.bad("poll has already been closed")
        poll["is_closed"] = True
        return Poll.model_validate(poll)

    def do_AnswerCallbackQuery(self, m: Any) -> bool:
        self.words(m.text, 200)
        self.toasts.append((m.text, bool(m.show_alert)))
        return True

    def _yes(self, m: Any) -> bool:
        return True

    do_SendChatAction = do_SetMessageReaction = do_PinChatMessage = _yes

    def do_GetMe(self, m: Any) -> User:
        kind = type(m).__returning__  # в разных версиях aiogram это разные типы
        return kind.model_validate({**{k: False for k, v in kind.model_fields.items() if v.is_required()}, **self.me})

    def do_GetFile(self, m: Any) -> File:
        name, data = self.upload(m.file_id)
        return File(file_id=name, file_unique_id=f"u{name}", file_size=len(data), file_path=f"files/{name}")

    # --- как бот представляется
    def do_SetMyCommands(self, m: Any) -> bool:
        for c in m.commands:
            if not re.fullmatch(r"[a-z0-9_]{1,32}", c.command) or not 1 <= size(c.description) <= 256:
                raise self.bad("BOT_COMMAND_INVALID")
        self.profile.setdefault("commands", {})[m.scope.type] = [c.command for c in m.commands]
        return True

    def do_SetMyDescription(self, m: Any) -> bool:
        self.profile["description"] = self.words(m.description, 512)
        return True

    def do_SetMyShortDescription(self, m: Any) -> bool:
        self.profile["short"] = self.words(m.short_description, 120)
        return True

    def do_GetMyDescription(self, m: Any) -> BotDescription:
        return BotDescription(description=self.profile.get("description", ""))

    def do_GetMyShortDescription(self, m: Any) -> BotShortDescription:
        return BotShortDescription(short_description=self.profile.get("short", ""))

    def do_GetUserProfilePhotos(self, m: Any) -> UserProfilePhotos:
        return UserProfilePhotos(total_count=int("photo" in self.profile), photos=[])

    def do_SetMyProfilePhoto(self, m: Any) -> bool:
        w, h, kind = self.picture(Path(m.photo.photo.path).read_bytes())
        if kind != "JPEG" or w != h:
            raise self.bad("PHOTO_CROP_SIZE_SMALL")
        self.profile["photo"] = (w, h)
        return True

    def do_GetChatMember(self, m: Any) -> ChatMemberMember | ChatMemberAdministrator:
        user = {"id": m.user_id, "is_bot": False, "first_name": "Кто-то"}
        if (m.chat_id, m.user_id) not in self.admins:
            return ChatMemberMember(user=user)
        rights = {k: True for k, v in ChatMemberAdministrator.model_fields.items() if v.is_required() and k not in ("status", "user")}
        return ChatMemberAdministrator(user=user, **rights)

    # --- наборы стикеров
    def do_CreateNewStickerSet(self, m: Any) -> bool:
        if not re.fullmatch(rf"(?i)[a-z](?:_?[a-z0-9])*_by_{self.me['username']}", m.name) or len(m.name) > 64:
            raise self.bad("invalid sticker set name is specified")
        if m.name in self.sets:
            raise self.bad("sticker set name is already occupied")
        if not 1 <= size(m.title) <= 64:
            raise self.bad("invalid sticker set title is specified")
        self.sets[m.name] = {"title": m.title, "owner": m.user_id, "stickers": []}
        for sticker in m.stickers:
            self._add_to_set(m.name, sticker)
        return True

    def do_AddStickerToSet(self, m: Any) -> bool:
        if m.name not in self.sets:
            raise self.bad("STICKERSET_INVALID")
        if len(self.sets[m.name]["stickers"]) >= 120:
            raise self.bad("STICKERS_TOO_MUCH")
        self._add_to_set(m.name, m.sticker)
        return True

    def _add_to_set(self, name: str, sticker: Any) -> None:
        file, data = self.upload(sticker.sticker)
        self._check_sticker(data)
        if not 1 <= len(sticker.emoji_list) <= 20:
            raise self.bad("can't parse sticker emoji")
        self.sets[name]["stickers"].append((file, sticker.emoji_list))

    def do_GetStickerSet(self, m: Any) -> StickerSet:
        if m.name not in self.sets:
            raise self.bad("STICKERSET_INVALID")
        one = {"type": "regular", "width": 512, "height": 512, "is_animated": False, "is_video": False}
        stickers = [{"file_id": f, "file_unique_id": f"u{f}", "emoji": e[0], **one} for f, e in self.sets[m.name]["stickers"]]
        return StickerSet.model_validate({"name": m.name, "title": self.sets[m.name]["title"], "sticker_type": "regular", "stickers": stickers})

    def do_DeleteStickerFromSet(self, m: Any) -> bool:
        for content in self.sets.values():
            if any(s[0] == m.sticker for s in content["stickers"]):
                content["stickers"] = [s for s in content["stickers"] if s[0] != m.sticker]
                return True
        raise self.bad("STICKER_INVALID")

    def do_SetStickerSetTitle(self, m: Any) -> bool:
        if m.name not in self.sets:
            raise self.bad("STICKERSET_INVALID")
        self.sets[m.name]["title"] = m.title
        return True

    # --- чаты
    def group(self, title: str) -> int:
        chat = -1000000000000 - len(self.info) - 1
        self.info[chat] = {"id": chat, "type": "supergroup", "title": title}
        return chat


class Person:
    """Человек, который пишет боту."""

    def __init__(self, case: BotCase, number: int, name: str, username: str | None) -> None:
        self.case, self.tg, self.app, self.id = case, case.tg, case.app, number
        self.user = {"id": number, "is_bot": False, "first_name": name, "username": username, "language_code": "ru"}

    async def _update(self, **values: Any) -> None:
        update = Update.model_validate({"update_id": next(self.tg.updates), **values}, context={"bot": self.app.bot})
        self.tg.bot = self.app.bot
        await self.app.dp.feed_update(self.app.bot, update)

    def _enter(self, chat: int | None) -> int:
        if chat is None:
            self.tg.info.setdefault(self.id, {"id": self.id, "type": "private", "first_name": self.user["first_name"]})
        return chat or self.id

    async def says(self, text: str, chat: int | None = None, reply: Note | None = None, **fields: Any) -> Note:
        note = self.tg.put(self._enter(chat), self.user, html=html.escape(text, quote=False), text=text, reply=reply.id if reply else None, fields=fields)
        await self._update(message=self.tg.payload(note))
        return note

    async def sends(self, kind: str, data: bytes = b"file", caption: str = "", chat: int | None = None, reply: Note | None = None, **fields: Any) -> Note:
        name = f"file{len(self.tg.files) + 1}"
        self.tg.files[name] = data
        extra = {
            "photo": {"width": 800, "height": 600}, "voice": {"duration": 3}, "video": {"duration": 3, "width": 640, "height": 360},
            "video_note": {"duration": 3, "length": 240}, "audio": {"duration": 3}, "animation": {"duration": 3, "width": 320, "height": 240},
            "sticker": {"type": "regular", "width": 512, "height": 512, "is_animated": False, "is_video": False, "emoji": "🙂"},
        }.get(kind, {})
        body: Any = {"file_id": name, "file_unique_id": f"u{name}", "file_size": len(data), **extra, **fields}
        note = self.tg.put(
            self._enter(chat), self.user, kind=kind, html=html.escape(caption), text=caption, file=data,
            reply=reply.id if reply else None, fields={kind: [body] if kind == "photo" else body},
        )
        await self._update(message=self.tg.payload(note))
        return note

    async def edits(self, note: Note, text: str) -> None:
        note.text, note.html, note.edited = text, html.escape(text, quote=False), True
        await self._update(edited_message={**self.tg.payload(note), "edit_date": int(self.tg.now().timestamp())})

    async def leaves(self, back: bool = False) -> None:
        """Останавливает бота. back=True — возвращается."""
        (self.tg.blocked.discard if back else self.tg.blocked.add)(self.id)
        member, kicked = {"status": "member", "user": self.tg.me}, {"status": "kicked", "user": self.tg.me, "until_date": 0}
        await self._update(my_chat_member={
            "chat": self.tg.info[self.id], "from": self.user, "date": int(self.tg.now().timestamp()),
            "old_chat_member": kicked if back else member, "new_chat_member": member if back else kicked,
        })

    async def taps(self, label: str, chat: int | None = None, note: Note | None = None) -> str | None:
        """Нажимает кнопку, в которой есть label, в самом нижнем подходящем сообщении. Возвращает всплывший ответ."""
        notes = [note] if note else reversed(self.tg.chats[chat or self.id].values())
        found = next(((n, b) for n in notes for b in n.buttons if label in b.text), None)
        if not found:
            raise AssertionError(f"Кнопки «{label}» нет на экране:\n{self.screen if chat is None else self.case.screen(chat)}")
        note, button = found
        if button.url or button.copy_text:
            return button.url or button.copy_text.text
        self.tg.toasts.clear()
        query = {"id": str(next(self.tg.updates)), "from": self.user, "chat_instance": "1", "data": button.callback_data}
        await self._update(callback_query={**query, "message": self.tg.payload(note)})
        if not self.tg.toasts:
            raise AssertionError(f"На нажатие «{label}» бот не ответил: у человека останутся крутиться часики")
        return self.tg.toasts[-1][0]

    async def votes(self, option: str | int, chat: int) -> None:
        note = next(n for n in reversed(self.tg.chats[chat].values()) if n.kind == "poll")
        poll = note.fields["poll"]
        number = option if isinstance(option, int) else next(i for i, o in enumerate(poll["options"]) if o["text"] == option)
        poll["options"][number]["voter_count"] += 1
        await self._update(poll_answer={"poll_id": poll["id"], "user": self.user, "option_ids": [number], "option_persistent_ids": [str(number)]})

    @property
    def notes(self) -> list[Note]:
        return list(self.tg.chats[self.id].values())

    @property
    def last(self) -> Note:
        """Последнее сообщение бота."""
        return next(n for n in reversed(self.notes) if n.author["is_bot"])

    @property
    def screen(self) -> str:
        return self.case.screen(self.id)


class BotCase(unittest.IsolatedAsyncioTestCase):
    """Каждый тест получает чистого бота с пустой базой и часами, которые можно переводить."""

    env: dict[str, str] = {"TIMEZONE": "Asia/Almaty"}

    async def asyncSetUp(self) -> None:
        asyncio.get_running_loop().set_debug(False)  # с отладкой asyncio тесты идут втрое дольше
        self.tg = Telegram()
        self.db = await Database(":memory:", STEPS).open()
        self.app = App(make_bot("1:" + "x" * 35, self.tg), self.db, dict(self.env), calm=Calm(limit=10**6), strict=True)
        self.clock = datetime(2026, 12, 23, 14, 0, tzinfo=timezone(timedelta(hours=5)))  # среда
        self.app.now = lambda: self.clock.astimezone(timezone.utc)
        self.tg.now, self.tg.bot = self.app.now, self.app.bot
        build(self.app)
        self.count = itertools.count(101)

    async def asyncTearDown(self) -> None:
        await self.app.stop_jobs()
        await self.db.close()

    def person(self, name: str, username: str | None = None) -> Person:
        return Person(self, next(self.count), name, username)

    async def until(self, ready: Callable[[], Any], seconds: float = 5) -> None:
        """Ждёт, пока фоновая работа дойдёт до нужного места."""
        stop = asyncio.get_running_loop().time() + seconds
        while not ready():
            if asyncio.get_running_loop().time() > stop:
                raise AssertionError("Не дождались")
            await asyncio.sleep(0.005)

    async def forward(self, **delta: float) -> None:
        """Переводит часы вперёд и один раз запускает фоновые задачи."""
        self.clock += timedelta(**delta)
        for _, job in self.app.jobs:
            await job(self.app)

    def screen(self, chat: int) -> str:
        return "\n\n".join(("— " if not n.author["is_bot"] else "") + str(n) for n in self.tg.chats[chat].values())


__all__ = ["ABOUT", "BotCase", "Note", "Person", "Telegram", "read_markup"]
