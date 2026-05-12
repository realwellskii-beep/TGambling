"""Telethon-based discovery source с поддержкой пула аккаунтов.

Изменения от single-account версии:
- TelegramClient'ы поднимаются лениво, по одному на аккаунт, и кешируются
  в `self._clients: dict[name, TelegramClient]`.
- Перед каждым запросом — `account_mgr.acquire(op)`, после — `mark_used`.
- Расширенная обработка ошибок:
  · FloodWaitError       → account_mgr.mark_flood_wait + sleep in-place
                            или skip-and-cooldown (зависит от длительности).
  · PeerFloodError       → account_mgr.mark_peer_flood (soft-ban handling).
  · AuthKeyError /
    UserDeactivatedError → account_mgr.mark_banned (терминально).
  · ChannelPrivateError /
    UsernameInvalidError → log + skip конкретного канала.

Backwards-compatible: если AccountManager не передан, поднимаемся через
один env-based аккаунт (как было в v0.1).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path

from telethon import TelegramClient
from telethon.errors import (
    AuthKeyError,
    ChannelPrivateError,
    FloodWaitError,
    PeerFloodError,
    SessionPasswordNeededError,
    SlowModeWaitError,
    UserDeactivatedError,
    UsernameInvalidError,
)
from telethon.tl.functions.contacts import SearchRequest
from telethon.tl.types import (
    Channel,
    InputPeerChannel,
    KeyboardButtonUrl,
    MessageEntityTextUrl,
    MessageEntityUrl,
    MessageMediaWebPage,
)

# Эти типы появились в новых версиях телеграма (frozen / deactivated-ban).
# Импортируем мягко — если в установленной версии Telethon нет — будет
# просто меньше специализированных кейсов, общий `except Exception` ловит.
try:
    from telethon.errors import (  # type: ignore[attr-defined]
        FrozenMethodInvalidError,
    )
except ImportError:  # pragma: no cover
    FrozenMethodInvalidError = None  # type: ignore[assignment]

try:
    from telethon.errors import (  # type: ignore[attr-defined]
        UserDeactivatedBanError,
    )
except ImportError:  # pragma: no cover
    UserDeactivatedBanError = None  # type: ignore[assignment]

from tgambling.accounts.base import AccountConfig, NoAccountsAvailable
from tgambling.accounts.loader import load_account_client
from tgambling.accounts.manager import AccountManager
from tgambling.discovery.base import DiscoveredChannel, DiscoveredMessage

log = logging.getLogger(__name__)


def _collect_extra_urls(msg) -> list[str]:
    """Достать URL'ы из структурированных полей сообщения.

    Самый ценный источник для казино-каналов — inline-кнопки и веб-превью,
    потому что бот часто пишет «Играть» в текстовой кнопке без URL в самом
    тексте сообщения. Также вытаскиваем `MessageEntityTextUrl` — это
    кликабельные ссылки с alias-текстом (т.е. URL "под" словом).
    """
    urls: list[str] = []

    entities = getattr(msg, "entities", None) or []
    text = msg.message or ""
    for ent in entities:
        if isinstance(ent, MessageEntityTextUrl):
            if ent.url:
                urls.append(ent.url)
        elif isinstance(ent, MessageEntityUrl):
            # URL уже в тексте — extract_urls(text) его и так найдёт,
            # но повторим явно: вдруг текст содержит markdown-обфускацию.
            try:
                urls.append(text[ent.offset : ent.offset + ent.length])
            except Exception:  # noqa: BLE001 — graceful если сместилось
                pass

    media = getattr(msg, "media", None)
    if isinstance(media, MessageMediaWebPage):
        wp = getattr(media, "webpage", None)
        wp_url = getattr(wp, "url", None) if wp else None
        if wp_url:
            urls.append(wp_url)

    # `msg.buttons` — 2D-список InlineKeyboardButton'ов (или None).
    buttons = getattr(msg, "buttons", None)
    if buttons:
        for row in buttons:
            for btn in row:
                # Telethon оборачивает в MessageButton — внутри есть .button
                # с реальным TL-типом. Достаём url атрибутом мягко.
                inner = getattr(btn, "button", None)
                if isinstance(inner, KeyboardButtonUrl) and inner.url:
                    urls.append(inner.url)
                else:
                    url_attr = getattr(btn, "url", None)
                    if url_attr:
                        urls.append(url_attr)

    return urls


class TelethonDiscovery:
    """Discovery через пул tdata/session аккаунтов."""

    name = "telethon"

    def __init__(
        self,
        *,
        account_manager: AccountManager,
        request_delay_sec: float = 2.0,
        fallback_api_id: int | None = None,
        fallback_api_hash: str | None = None,
    ) -> None:
        self._account_mgr = account_manager
        self._request_delay_sec = request_delay_sec
        self._fallback_api_id = fallback_api_id
        self._fallback_api_hash = fallback_api_hash
        # name -> TelegramClient; ленивая инициализация по запросу.
        self._clients: dict[str, TelegramClient] = {}

    async def _client_for(self, account: AccountConfig) -> TelegramClient:
        if account.name in self._clients:
            return self._clients[account.name]
        try:
            client = await load_account_client(
                account,
                fallback_api_id=self._fallback_api_id,
                fallback_api_hash=self._fallback_api_hash,
            )
        except (AuthKeyError, UserDeactivatedError) as e:
            await self._account_mgr.mark_banned(account.name, f"load failed: {e}")
            raise
        except SessionPasswordNeededError:
            await self._account_mgr.mark_banned(
                account.name, "2FA password required (not configured)"
            )
            raise
        self._clients[account.name] = client
        return client

    async def find_channels(self, query: str, limit: int) -> list[DiscoveredChannel]:
        """Глобальный поиск Telegram. Берёт следующий доступный аккаунт."""
        try:
            account = await self._account_mgr.acquire(op="search")
        except NoAccountsAvailable as e:
            log.error("Cannot search %r: %s", query, e)
            return []

        try:
            client = await self._client_for(account)
        except Exception as e:
            log.error("Failed to load account %r: %s", account.name, e)
            return []

        try:
            res = await client(SearchRequest(q=query, limit=limit))
        except FloodWaitError as e:
            await self._account_mgr.mark_flood_wait(account.name, e.seconds)
            if e.seconds < 30:
                await asyncio.sleep(e.seconds + 1)
            return []
        except PeerFloodError:
            await self._account_mgr.mark_peer_flood(account.name)
            return []
        except (AuthKeyError, UserDeactivatedError) as e:
            await self._account_mgr.mark_banned(account.name, str(e))
            return []
        except Exception as e:
            # FrozenMethodInvalidError / UserDeactivatedBanError на старых
            # версиях Telethon приходят без отдельного класса — ловим по имени.
            ename = type(e).__name__
            if ename in {"FrozenMethodInvalidError", "UserFrozenError"}:
                # Аккаунт «заморожен» — конкретные методы (Search) недоступны.
                # На read-only пуле это эквивалент soft-ban'а: cooldown + счётчик.
                log.warning("Account %r frozen on search: %s", account.name, e)
                await self._account_mgr.mark_peer_flood(account.name)
                return []
            if ename in {"UserDeactivatedBanError", "SessionRevokedError"}:
                await self._account_mgr.mark_banned(account.name, ename)
                return []
            log.error("Search failed for %r via %s: %s", query, account.name, e)
            return []

        await self._account_mgr.mark_used(account.name, "search")

        out: list[DiscoveredChannel] = []
        for entity in res.chats:
            if not isinstance(entity, Channel):
                continue
            if getattr(entity, "megagroup", False):
                # Это супергруппа (чат), не канал-вещание. Пропускаем —
                # цель MVP — вещательные каналы.
                continue
            out.append(
                DiscoveredChannel(
                    tg_id=int(entity.id),
                    username=getattr(entity, "username", None),
                    title=getattr(entity, "title", None),
                    about=None,  # full-info — отдельный запрос, делается лениво
                    participants=getattr(entity, "participants_count", None),
                    access_hash=getattr(entity, "access_hash", None),
                )
            )

        await asyncio.sleep(self._request_delay_sec)
        return out

    async def fetch_messages(
        self, channel: DiscoveredChannel, limit: int
    ) -> AsyncIterator[DiscoveredMessage]:
        """Прочитать последние `limit` сообщений канала."""
        try:
            account = await self._account_mgr.acquire(op="read")
        except NoAccountsAvailable as e:
            log.error("Cannot read channel %r: %s", channel.username or channel.tg_id, e)
            return

        try:
            client = await self._client_for(account)
        except Exception as e:
            log.error("Failed to load account %r: %s", account.name, e)
            return

        # Для каналов с username — резолвится строкой. Для безымянных нужен
        # InputPeerChannel(id, access_hash), иначе у клиента, который не делал
        # search этого канала, нет entity-кеша → "Could not find input entity".
        if channel.username:
            target = channel.username
        elif channel.access_hash is not None:
            target = InputPeerChannel(channel.tg_id, channel.access_hash)
        else:
            log.warning(
                "Skipping channel id=%s without username and access_hash "
                "(не можем resolve через другой аккаунт)",
                channel.tg_id,
            )
            return
        n_read = 0
        try:
            async for msg in client.iter_messages(target, limit=limit):
                fwd_from = None
                if msg.fwd_from is not None:
                    fwd_from = (
                        str(msg.fwd_from.from_id) if msg.fwd_from.from_id else None
                    )
                extra_urls = _collect_extra_urls(msg)
                yield DiscoveredMessage(
                    tg_msg_id=int(msg.id),
                    posted_at=msg.date,
                    text=msg.message,
                    fwd_from=fwd_from,
                    extra_urls=tuple(extra_urls),
                )
                n_read += 1
        except FloodWaitError as e:
            await self._account_mgr.mark_flood_wait(account.name, e.seconds)
            if e.seconds < 30:
                await asyncio.sleep(e.seconds + 1)
        except SlowModeWaitError as e:
            # SlowMode — мягкий rate-limit на канал, нам нечего там делать.
            log.info("SlowModeWait on %r: %ds (skipping)", target, e.seconds)
        except PeerFloodError:
            await self._account_mgr.mark_peer_flood(account.name)
        except (AuthKeyError, UserDeactivatedError) as e:
            await self._account_mgr.mark_banned(account.name, str(e))
        except (ChannelPrivateError, UsernameInvalidError) as e:
            log.warning("Cannot read channel %r: %s", target, e)
        except Exception as e:
            ename = type(e).__name__
            if ename in {"FrozenMethodInvalidError", "UserFrozenError"}:
                log.warning("Account %r frozen on read %r: %s", account.name, target, e)
                await self._account_mgr.mark_peer_flood(account.name)
            elif ename in {"UserDeactivatedBanError", "SessionRevokedError"}:
                await self._account_mgr.mark_banned(account.name, ename)
            else:
                log.error("Unexpected error reading %r: %s", target, e)
        finally:
            if n_read > 0:
                # Считаем как 1 операцию «чтения канала», не за каждое сообщение
                # (квота `messages_today` так и спроектирована, см. AccountConfig).
                await self._account_mgr.mark_used(account.name, "read")
            await asyncio.sleep(self._request_delay_sec)

    async def aclose(self) -> None:
        for name, client in list(self._clients.items()):
            try:
                await client.disconnect()
            except Exception as e:
                log.warning("Disconnecting %r failed: %s", name, e)
        self._clients.clear()


async def build_telethon_source(
    *,
    account_manager: AccountManager,
    request_delay_sec: float,
    fallback_api_id: int | None = None,
    fallback_api_hash: str | None = None,
) -> TelethonDiscovery:
    """Фабрика. Не делает eager-connect — клиенты грузятся лениво в `acquire`."""
    return TelethonDiscovery(
        account_manager=account_manager,
        request_delay_sec=request_delay_sec,
        fallback_api_id=fallback_api_id,
        fallback_api_hash=fallback_api_hash,
    )


# Backwards-compat shim для старых вызовов: если кто-то ещё ждёт
# конструктор с api_id/api_hash напрямую, поднимаем понятную ошибку.
def _deprecated_direct_init(*args, **kwargs) -> Path:
    raise NotImplementedError(
        "Direct TelethonDiscovery(api_id=..., api_hash=...) больше не поддерживается. "
        "Используйте AccountManager + build_telethon_source(). "
        "См. docs/architecture.md раздел Anti-ban."
    )
