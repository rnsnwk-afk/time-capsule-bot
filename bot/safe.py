"""Сейф для писем. Если в .env задан SECRET, тексты и файлы лежат на диске зашифрованными."""
from __future__ import annotations

import base64
import hashlib
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

MARK = b"\x01sealed:"


class WrongKey(Exception):
    pass


class Safe:
    def __init__(self, folder: Path, secret: str = "") -> None:
        self.folder = folder
        # из фразы любой длины получаем ключ; медленная функция мешает подобрать короткую фразу
        self.box = Fernet(base64.urlsafe_b64encode(hashlib.scrypt(secret.encode(), salt=b"time-capsule-bot", n=2**14, r=8, p=1, dklen=32))) if secret else None

    def lock(self, data: bytes) -> bytes:
        return MARK + self.box.encrypt(data) if self.box else data

    def unlock(self, data: bytes) -> bytes:
        if not data.startswith(MARK):
            return data  # записано до того, как включили шифрование
        if not self.box:
            raise WrongKey("Письмо зашифровано, а SECRET в .env не задан")
        try:
            return self.box.decrypt(data[len(MARK) :])
        except InvalidToken:
            raise WrongKey("SECRET в .env не подходит к сохранённым письмам") from None

    def put(self, name: str, data: bytes) -> None:
        """Сначала во временный файл: если питание пропадёт посередине, половины письма не останется."""
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / name
        fresh = path.with_suffix(".new")
        fresh.write_bytes(self.lock(data))
        fresh.replace(path)

    def get(self, name: str) -> bytes:
        return self.unlock((self.folder / name).read_bytes())

    def drop(self, name: str) -> None:
        (self.folder / name).unlink(missing_ok=True)
