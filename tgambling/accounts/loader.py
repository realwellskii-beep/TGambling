"""Загрузка аккаунта в работающий `TelegramClient`.

Поддерживает два формата:

1. **tdata** — нативная папка Telegram Desktop (`tdata/`, содержит
   `key_datas`, `D877F783D5D3EF8C/`, etc.). Конвертируется через
   `opentele.td.TDesktop` → `opentele.tl.TelegramClient` с флагом
   `UseCurrentSession`, что **сохраняет**:
     - auth_key (тот же сеанс, не создаём новый device),
     - официальный TelegramDesktop API ID + hash (важно для anti-fraud),
     - device-fingerprint (model/version/app, как у живого десктопа).

   Без `UseCurrentSession` opentele создаст новый сеанс с нашим api_id —
   это видно в "Active sessions" аккаунта как отдельный девайс, и
   anti-fraud сразу настораживается.

2. **session** — обычный Telethon `.session`-файл (SQLite). Берётся как
   есть; api_id/api_hash должны быть переданы извне (из `.env` или
   per-account config). **Обязательно** выставляем правдоподобный
   device_model/system_version, иначе клиент выглядит как «Telethon Python»
   и быстро ловит soft-ban.

3. **session_json** (Pyrogram-формат) — пока не реализовано, добавим
   при появлении таких аккаунтов в пуле. Конвертация делается через
   `tgcrypto`-совместимый ридер.
"""

from __future__ import annotations

import logging
from pathlib import Path

from telethon import TelegramClient

from tgambling.accounts.base import AccountConfig, AccountFormat
from tgambling.accounts.proxy import ProxyConfig, parse_proxy_uri

log = logging.getLogger(__name__)

# Подмена device-info для session-формата. Подбираем под живой клиент.
# Менять можно, главное — не «Telethon Python».
_DEFAULT_DEVICE = {
    "device_model": "iPhone 14 Pro",
    "system_version": "iOS 17.5",
    "app_version": "10.13.5",
    "lang_code": "ru",
    "system_lang_code": "ru",
}


async def load_account_client(
    account: AccountConfig,
    *,
    fallback_api_id: int | None = None,
    fallback_api_hash: str | None = None,
) -> TelegramClient:
    """Поднять `TelegramClient` для конкретного аккаунта.

    Применяет proxy_uri из конфига, если задан. После вызова клиент
    подключён (`await client.connect()` уже сделан) и авторизован.

    `fallback_api_id`/`fallback_api_hash` используются ТОЛЬКО для формата
    `session`/`session_json`, когда per-account api-кредов нет. Для
    `tdata` они игнорируются — opentele возьмёт официальный TelegramDesktop
    API из самого tdata.
    """
    proxy = parse_proxy_uri(account.proxy_uri)

    if account.format == AccountFormat.TDATA:
        return await _load_tdata(account, proxy=proxy)
    if account.format == AccountFormat.SESSION:
        if not (fallback_api_id and fallback_api_hash):
            raise ValueError(
                f"Account {account.name!r}: session-format needs api_id/api_hash "
                f"(no fallbacks provided)"
            )
        return await _load_session(
            account, proxy=proxy, api_id=fallback_api_id, api_hash=fallback_api_hash
        )
    if account.format == AccountFormat.SESSION_JSON:
        raise NotImplementedError("session_json loader не реализован (см. docs/roadmap.md)")

    raise ValueError(f"Unknown account format: {account.format!r}")


async def _load_tdata(account: AccountConfig, *, proxy: ProxyConfig | None) -> TelegramClient:
    """Конвертация tdata → Telethon-session с сохранением device-fingerprint."""
    from opentele.api import UseCurrentSession
    from opentele.td import TDesktop

    tdata_path = account.session_path
    if not tdata_path.is_dir():
        raise FileNotFoundError(
            f"Account {account.name!r}: tdata path {tdata_path} is not a directory"
        )

    log.info("Loading tdata account %r from %s", account.name, tdata_path)
    tdesk = TDesktop(str(tdata_path))
    if not tdesk.isLoaded():
        raise RuntimeError(f"Account {account.name!r}: failed to load tdata at {tdata_path}")

    # Куда сохранить сконвертированный .session-файл рядом с tdata.
    session_file = tdata_path.parent / f"{account.name}.session"

    # `UseCurrentSession` — критично для anti-fraud (см. docstring модуля).
    # Возвращает opentele.tl.TelegramClient — это сабкласс штатного
    # telethon.TelegramClient, всё API совпадает.
    client = await tdesk.ToTelethon(
        session=str(session_file),
        flag=UseCurrentSession,
        proxy=proxy.telethon_tuple() if proxy else None,
    )
    await client.connect()
    if not await client.is_user_authorized():
        raise RuntimeError(
            f"Account {account.name!r}: tdata loaded but client is not authorized "
            f"(возможно tdata повреждён или аккаунт разлогинен)"
        )
    me = await client.get_me()
    log.info("tdata account %r authorized as %s (id=%s)", account.name, getattr(me, "username", None), me.id)
    return client


async def _load_session(
    account: AccountConfig,
    *,
    proxy: ProxyConfig | None,
    api_id: int,
    api_hash: str,
) -> TelegramClient:
    """Открыть существующий `.session`-файл с подменой device-info."""
    session_file = account.session_path
    if not session_file.exists():
        raise FileNotFoundError(
            f"Account {account.name!r}: session file {session_file} not found"
        )
    client = TelegramClient(
        str(session_file),
        api_id,
        api_hash,
        proxy=proxy.telethon_tuple() if proxy else None,
        **_DEFAULT_DEVICE,
    )
    await client.connect()
    if not await client.is_user_authorized():
        raise RuntimeError(
            f"Account {account.name!r}: session не авторизован "
            f"(возможно logged out удалённо)"
        )
    return client


def discover_tdata_dirs(accounts_root: Path) -> list[Path]:
    """Найти все папки `tdata/` под общим корнем.

    Удобно для `tgambling accounts add --all` — оператор кидает в
    `accounts/<name>/tdata/...` свои папки, мы их подтягиваем.
    """
    if not accounts_root.is_dir():
        return []
    results: list[Path] = []
    for child in sorted(accounts_root.iterdir()):
        if not child.is_dir():
            continue
        # Папка tdata лежит либо прямо в <name>/, либо в <name>/tdata/.
        if (child / "key_datas").exists() or (child / "key_data").exists():
            results.append(child)
        elif (child / "tdata").is_dir():
            results.append(child / "tdata")
    return results
