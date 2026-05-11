"""Account pool: загрузка tdata/session аккаунтов, ротация, cooldown.

Контракт верхнего уровня: `AccountManager` отдаёт `await mgr.acquire()`
готовый к работе `TelegramClient` с подвязанным SOCKS5-прокси, либо
поднимает `NoAccountsAvailable` если все в cooldown / выработали суточный
лимит / забанены.
"""

from tgambling.accounts.base import (
    AccountConfig,
    AccountStatus,
    NoAccountsAvailable,
)
from tgambling.accounts.manager import AccountManager

__all__ = [
    "AccountConfig",
    "AccountManager",
    "AccountStatus",
    "NoAccountsAvailable",
]
