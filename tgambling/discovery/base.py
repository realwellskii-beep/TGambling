"""Контракт discovery-источника.

Источник умеет две вещи:
1. `find_channels(query)` — по поисковой строке вернуть найденные каналы.
2. `fetch_messages(channel, limit)` — забрать последние N сообщений канала.

Мы намеренно делаем оба метода `async` (иначе Telethon не работает),
а офлайн-фикстура просто `await asyncio.sleep(0)` внутри.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class DiscoveredChannel:
    """Минимальная карточка канала, общая для всех источников.

    `access_hash` нужен для каналов без username — без него Telethon не
    может resolve'ить entity между разными аккаунтами (каждый клиент
    держит свой entity-кеш). Для fixture-источника поле остаётся None.
    """

    tg_id: int
    username: str | None
    title: str | None
    about: str | None = None
    participants: int | None = None
    access_hash: int | None = None


@dataclass(frozen=True)
class DiscoveredMessage:
    """Один пост из канала.

    `extra_urls` — URL'ы, которых нет в `text`, но которые мы достаём из
    структурированных полей сообщения: forwarded link previews
    (`message.media.webpage.url`), кликабельные тексты-ссылки
    (`MessageEntityTextUrl`), inline-keyboard URL-кнопки. На казино-каналах
    это самый частый источник зеркальных доменов: бот пишет «играть тут»
    с URL-кнопкой и без живого URL в тексте.
    """

    tg_msg_id: int
    posted_at: dt.datetime | None
    text: str | None
    fwd_from: str | None = None
    extra_urls: tuple[str, ...] = ()


@runtime_checkable
class DiscoverySource(Protocol):
    """Источник каналов и их сообщений."""

    name: str

    async def find_channels(self, query: str, limit: int) -> list[DiscoveredChannel]:
        ...

    async def fetch_messages(
        self, channel: DiscoveredChannel, limit: int
    ) -> AsyncIterator[DiscoveredMessage]:
        ...

    async def aclose(self) -> None:
        """Освободить ресурсы (закрыть Telethon-клиент и т.д.)."""
        ...
