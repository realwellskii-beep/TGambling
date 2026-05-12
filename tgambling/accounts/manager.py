"""AccountManager — пул аккаунтов с ротацией, cooldown и суточными квотами.

Принципы работы:

1. Состояние пула живёт в SQLite (`accounts` + `account_runtime`), чтобы
   переживать рестарты. Без персистентности при рестарте сбрасывается
   FloodWait-cooldown и мы можем сразу влететь в hard-ban.

2. Аккаунт выбирается **round-robin по `last_used_at`**: тот, кто
   дольше всех молчал, идёт первым. Это естественно распределяет
   нагрузку и снижает риск, что один аккаунт «горит» а остальные
   простаивают.

3. Cooldown:
   - FloodWaitError, e.seconds < 60 → НЕ ставим в cooldown, спим
     внутри телетон-вызова, продолжаем (это нормальное rate-limiting).
   - FloodWaitError, e.seconds >= 60 → аккаунт в COOLDOWN до
     `now + e.seconds`. Берём следующий.
   - PeerFloodError → soft-ban за «спам-поведение». COOLDOWN на 1 час,
     если есть `proxy_change_url` — пробуем сменить IP, инкрементируем
     `soft_ban_count`. После 3-го soft-ban'а помечаем как BANNED.
   - AuthKeyError / UserDeactivatedError → BANNED навсегда.

4. Квоты сбрасываются на UTC-полночь автоматически при следующем
   acquire-вызове.

5. AccountManager **не управляет жизненным циклом TelegramClient'ов**
   сам — он только говорит «вот следующий доступный конфиг, грузи
   client'а». Caller (TelethonDiscovery) держит словарь
   `name -> TelegramClient`, чтобы не переподключаться на каждый
   acquire.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from tgambling.accounts.base import (
    AccountConfig,
    AccountFormat,
    AccountStatus,
    NoAccountsAvailable,
)
from tgambling.accounts.proxy import force_rotate_ip

log = logging.getLogger(__name__)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    name              TEXT PRIMARY KEY,
    format            TEXT NOT NULL,
    session_path      TEXT NOT NULL,
    proxy_uri         TEXT,
    proxy_change_url  TEXT,
    daily_searches    INTEGER NOT NULL DEFAULT 150,
    daily_channels    INTEGER NOT NULL DEFAULT 100,
    daily_messages    INTEGER NOT NULL DEFAULT 5000,

    status            TEXT NOT NULL DEFAULT 'active',
    cooldown_until    TEXT,
    searches_today    INTEGER NOT NULL DEFAULT 0,
    channels_today    INTEGER NOT NULL DEFAULT 0,
    messages_today    INTEGER NOT NULL DEFAULT 0,
    quotas_reset_day  TEXT NOT NULL,
    soft_ban_count    INTEGER NOT NULL DEFAULT 0,
    flood_wait_count  INTEGER NOT NULL DEFAULT 0,
    last_used_at      TEXT,
    last_error        TEXT,
    created_at        TEXT NOT NULL
);
"""


# Лимит soft-ban'ов, после которого аккаунт уходит в BANNED.
SOFT_BAN_LIMIT = 3
# Cooldown для PeerFloodError (soft-ban за «спам-поведение»).
#
# Дефолт — 6 часов. Рассчитан на сценарий static-residential прокси,
# где IP закреплён за аккаунтом и сменить его нельзя — поэтому надо
# дать TG время «забыть» инцидент. Если аккаунт сидит за мобильным
# прокси с `proxy_change_url`, реальный простой обычно короче, потому
# что мы дёргаем смену IP сразу и спим оставшийся cooldown «за компанию».
PEER_FLOOD_COOLDOWN_SEC = 6 * 3600
# Порог: FloodWaitError со временем больше этого → cooldown, иначе sleep-в-месте.
FLOOD_WAIT_TO_COOLDOWN_SEC = 60


def init_account_schema(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.executescript(_SCHEMA)


@contextmanager
def _connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _today() -> dt.date:
    return _now().date()


class AccountManager:
    """Пул аккаунтов с round-robin выбором, cooldown и квотами."""

    def __init__(self, db_path: Path):
        self._db_path = db_path
        init_account_schema(db_path)
        # Lock сериализует acquire/release: гарантирует, что два crawler'а
        # из одного процесса не возьмут один и тот же аккаунт.
        self._lock = asyncio.Lock()

    # ---------------- Регистрация аккаунтов ----------------

    def register(self, config: AccountConfig) -> None:
        """Добавить или обновить аккаунт в пуле."""
        now = _now().isoformat(timespec="seconds")
        today = _today().isoformat()
        with _connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT INTO accounts (
                    name, format, session_path, proxy_uri, proxy_change_url,
                    daily_searches, daily_channels, daily_messages,
                    status, quotas_reset_day, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    format            = excluded.format,
                    session_path      = excluded.session_path,
                    proxy_uri         = excluded.proxy_uri,
                    proxy_change_url  = excluded.proxy_change_url,
                    daily_searches    = excluded.daily_searches,
                    daily_channels    = excluded.daily_channels,
                    daily_messages    = excluded.daily_messages
                """,
                (
                    config.name,
                    config.format.value,
                    str(config.session_path),
                    config.proxy_uri,
                    config.proxy_change_url,
                    config.daily_searches,
                    config.daily_channels_joined,
                    config.daily_messages_read,
                    today,
                    now,
                ),
            )

    def list_accounts(self) -> list[sqlite3.Row]:
        with _connect(self._db_path) as conn:
            return list(conn.execute("SELECT * FROM accounts ORDER BY name"))

    # ---------------- Выбор аккаунта ----------------

    async def acquire(self, op: str = "search") -> AccountConfig:
        """Вернуть следующий доступный аккаунт.

        `op` ∈ {"search", "join", "read"} — соответствующая квота
        декрементируется при `mark_used`. Если все аккаунты заняты —
        поднимает `NoAccountsAvailable`.
        """
        async with self._lock:
            self._reset_daily_quotas_if_needed()
            self._wake_cooldowns_if_due()

            with _connect(self._db_path) as conn:
                row = conn.execute(
                    """
                    SELECT * FROM accounts
                     WHERE status = 'active'
                       AND (
                            (? = 'search' AND searches_today < daily_searches)
                         OR (? = 'join'   AND channels_today < daily_channels)
                         OR (? = 'read'   AND messages_today < daily_messages)
                       )
                     ORDER BY COALESCE(last_used_at, '1970-01-01') ASC
                     LIMIT 1
                    """,
                    (op, op, op),
                ).fetchone()

                if row is None:
                    raise NoAccountsAvailable(
                        f"No active accounts available for op={op!r}. "
                        f"Check `tgambling accounts list` — все либо в cooldown, "
                        f"либо выработали суточную квоту, либо banned."
                    )
                return _row_to_config(row)

    async def release(self, account_name: str) -> None:
        """Освобождение — на v1 ничего не делает (round-robin сам распределит).
        Метод оставлен для совместимости и будущих метрик."""

    # ---------------- Обработка ошибок ----------------

    async def mark_used(self, account_name: str, op: str) -> None:
        col = {
            "search": "searches_today",
            "join": "channels_today",
            "read": "messages_today",
        }.get(op)
        if not col:
            raise ValueError(f"Unknown op {op!r}")
        with _connect(self._db_path) as conn:
            conn.execute(
                f"UPDATE accounts SET {col} = {col} + 1, last_used_at = ? WHERE name = ?",
                (_now().isoformat(timespec="seconds"), account_name),
            )

    async def mark_flood_wait(self, account_name: str, seconds: int) -> None:
        """FloodWait — короткий ⇒ sleep в caller'е; длинный ⇒ cooldown."""
        if seconds < FLOOD_WAIT_TO_COOLDOWN_SEC:
            with _connect(self._db_path) as conn:
                conn.execute(
                    "UPDATE accounts SET flood_wait_count = flood_wait_count + 1 WHERE name = ?",
                    (account_name,),
                )
            return

        cooldown_until = _now() + dt.timedelta(seconds=seconds)
        with _connect(self._db_path) as conn:
            conn.execute(
                """
                UPDATE accounts
                   SET status           = 'cooldown',
                       cooldown_until   = ?,
                       flood_wait_count = flood_wait_count + 1,
                       last_error       = ?
                 WHERE name = ?
                """,
                (cooldown_until.isoformat(timespec="seconds"),
                 f"FloodWait {seconds}s", account_name),
            )
        log.warning(
            "Account %r FloodWait %ds → cooldown until %s",
            account_name, seconds, cooldown_until.isoformat(timespec="seconds"),
        )

    async def mark_peer_flood(self, account_name: str, *, rotate_ip: bool = True) -> None:
        """PeerFloodError = soft-ban за «спам-поведение».

        Действия:
        - инкрементируем soft_ban_count;
        - если ЕСТЬ proxy_change_url и rotate_ip=True — дёргаем смену IP
          (релевантно для мобильных прокси; для static residential поле
          обычно None и шаг пропускается);
        - cooldown на PEER_FLOOD_COOLDOWN_SEC (6 часов по умолчанию);
        - на SOFT_BAN_LIMIT'ом soft-ban'е → BANNED.
        """
        with _connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT proxy_change_url, soft_ban_count FROM accounts WHERE name = ?",
                (account_name,),
            ).fetchone()
            if row is None:
                return
            new_count = row["soft_ban_count"] + 1

        log.warning("Account %r PeerFloodError (soft-ban #%d)", account_name, new_count)

        if rotate_ip and row["proxy_change_url"]:
            ok = await force_rotate_ip(row["proxy_change_url"])
            log.info("Account %r force-rotate IP: %s", account_name, "ok" if ok else "FAILED")

        if new_count >= SOFT_BAN_LIMIT:
            with _connect(self._db_path) as conn:
                conn.execute(
                    """
                    UPDATE accounts
                       SET status         = 'banned',
                           soft_ban_count = ?,
                           last_error     = 'PeerFlood soft-ban limit exceeded'
                     WHERE name = ?
                    """,
                    (new_count, account_name),
                )
            log.error(
                "Account %r BANNED after %d soft-bans — needs manual review",
                account_name, new_count,
            )
            return

        cooldown_until = _now() + dt.timedelta(seconds=PEER_FLOOD_COOLDOWN_SEC)
        with _connect(self._db_path) as conn:
            conn.execute(
                """
                UPDATE accounts
                   SET status         = 'cooldown',
                       cooldown_until = ?,
                       soft_ban_count = ?,
                       last_error     = 'PeerFloodError'
                 WHERE name = ?
                """,
                (cooldown_until.isoformat(timespec="seconds"), new_count, account_name),
            )

    async def mark_banned(self, account_name: str, reason: str) -> None:
        with _connect(self._db_path) as conn:
            conn.execute(
                "UPDATE accounts SET status = 'banned', last_error = ? WHERE name = ?",
                (reason, account_name),
            )
        log.error("Account %r BANNED: %s", account_name, reason)

    # ---------------- Внутренние хелперы ----------------

    def _reset_daily_quotas_if_needed(self) -> None:
        today = _today().isoformat()
        with _connect(self._db_path) as conn:
            conn.execute(
                """
                UPDATE accounts
                   SET searches_today   = 0,
                       channels_today   = 0,
                       messages_today   = 0,
                       quotas_reset_day = ?,
                       status = CASE WHEN status = 'quota_exhausted' THEN 'active' ELSE status END
                 WHERE quotas_reset_day != ?
                """,
                (today, today),
            )

    def _wake_cooldowns_if_due(self) -> None:
        now_iso = _now().isoformat(timespec="seconds")
        with _connect(self._db_path) as conn:
            conn.execute(
                """
                UPDATE accounts
                   SET status         = 'active',
                       cooldown_until = NULL
                 WHERE status = 'cooldown'
                   AND cooldown_until IS NOT NULL
                   AND cooldown_until <= ?
                """,
                (now_iso,),
            )


def _row_to_config(row: sqlite3.Row) -> AccountConfig:
    return AccountConfig(
        name=row["name"],
        format=AccountFormat(row["format"]),
        session_path=Path(row["session_path"]),
        proxy_uri=row["proxy_uri"],
        proxy_change_url=row["proxy_change_url"],
        daily_searches=row["daily_searches"],
        daily_channels_joined=row["daily_channels"],
        daily_messages_read=row["daily_messages"],
    )
