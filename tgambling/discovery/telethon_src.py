"""Telethon-based discovery source: глобальный поиск + чтение каналов.

Использует MTProto user-аккаунт (не bot-аккаунт — у бота нет глобального
поиска и нет возможности читать чужие каналы без явного добавления).

При первом запуске Telethon запросит код подтверждения с указанного
номера и сохранит сессию в `sessions/<session_name>.session`. Файл с
сессией содержит токен авторизации — в git его коммитить НЕЛЬЗЯ
(`.gitignore` уже это обеспечивает).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path

from telethon import TelegramClient
from telethon.errors import (
    ChannelPrivateError,
    FloodWaitError,
    UsernameInvalidError,
)
from telethon.tl.functions.contacts import SearchRequest
from telethon.tl.types import Channel, User

from tgambling.discovery.base import DiscoveredChannel, DiscoveredMessage

log = logging.getLogger(__name__)


class TelethonDiscovery:
    """Реализация `DiscoverySource` поверх Telethon."""

    name = "telethon"

    def __init__(
        self,
        *,
        api_id: int,
        api_hash: str,
        session_name: str,
        session_dir: Path,
        request_delay_sec: float = 2.0,
    ) -> None:
        session_dir.mkdir(parents=True, exist_ok=True)
        self._session_path = session_dir / session_name
        self._client = TelegramClient(str(self._session_path), api_id, api_hash)
        self._request_delay_sec = request_delay_sec

    async def start(self, phone: str | None) -> None:
        """Авторизоваться. При первом запуске запрашивает SMS-код интерактивно."""
        await self._client.start(phone=phone)
        me = await self._client.get_me()
        log.info("Telethon authorized as %s (id=%s)", getattr(me, "username", None), me.id)

    async def find_channels(self, query: str, limit: int) -> list[DiscoveredChannel]:
        """Глобальный поиск Telegram по `query`.

        SearchRequest возвращает смесь users/chats/channels. Фильтруем
        только публичные каналы (`Channel` и не `megagroup`).
        """
        try:
            res = await self._client(SearchRequest(q=query, limit=limit))
        except FloodWaitError as e:
            log.warning("FloodWait on search %r: %d seconds", query, e.seconds)
            await asyncio.sleep(e.seconds + 1)
            return []
        except Exception as e:
            log.error("Search failed for %r: %s", query, e)
            return []

        out: list[DiscoveredChannel] = []
        for entity in res.chats:
            if not isinstance(entity, Channel):
                continue
            if getattr(entity, "megagroup", False):
                # Это супергруппа (чат), не канал-вещание. Пропускаем —
                # сейчас цель именно вещательные каналы.
                continue
            out.append(
                DiscoveredChannel(
                    tg_id=int(entity.id),
                    username=getattr(entity, "username", None),
                    title=getattr(entity, "title", None),
                    about=None,  # full-info требует отдельный запрос; делаем лениво в fetch_messages
                    participants=getattr(entity, "participants_count", None),
                )
            )

        # Пользователи (типа @username) тоже могут шарить казино, но это
        # не каналы для блокировки — пропускаем.
        _ = [c for c in res.chats if isinstance(c, User)]

        await asyncio.sleep(self._request_delay_sec)
        return out

    async def fetch_messages(
        self, channel: DiscoveredChannel, limit: int
    ) -> AsyncIterator[DiscoveredMessage]:
        """Забрать последние `limit` сообщений канала. Yields лениво."""
        target = channel.username or channel.tg_id
        try:
            async for msg in self._client.iter_messages(target, limit=limit):
                fwd_from = None
                if msg.fwd_from is not None:
                    # `from_id` может быть PeerChannel/PeerUser; сохраняем
                    # как строку для последующего разбора графа форвардов.
                    fwd_from = str(msg.fwd_from.from_id) if msg.fwd_from.from_id else None
                yield DiscoveredMessage(
                    tg_msg_id=int(msg.id),
                    posted_at=msg.date,
                    text=msg.message,
                    fwd_from=fwd_from,
                )
        except FloodWaitError as e:
            log.warning("FloodWait reading %r: %d seconds", target, e.seconds)
            await asyncio.sleep(e.seconds + 1)
        except (ChannelPrivateError, UsernameInvalidError) as e:
            log.warning("Cannot read channel %r: %s", target, e)
        except Exception as e:
            log.error("Unexpected error reading %r: %s", target, e)
        finally:
            await asyncio.sleep(self._request_delay_sec)

    async def aclose(self) -> None:
        await self._client.disconnect()
