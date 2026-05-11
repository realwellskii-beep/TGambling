"""Базовые типы account-пула."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class AccountStatus(str, Enum):
    """Жизненный цикл аккаунта."""

    # Готов к работе, не превысил суточные лимиты.
    ACTIVE = "active"
    # Временно недоступен: пришёл FloodWait > N минут или PeerFloodError.
    # Пересмотрим, когда `cooldown_until` истечёт.
    COOLDOWN = "cooldown"
    # Превысил суточный лимит запросов/чтений. Откроется в следующий
    # UTC-день.
    QUOTA_EXHAUSTED = "quota_exhausted"
    # Терминальное состояние: получили AuthKeyError/UserDeactivatedError,
    # либо ручная пометка оператора. Никогда не выбирается из пула.
    BANNED = "banned"


class AccountFormat(str, Enum):
    """Формат хранения авторизации."""

    TDATA = "tdata"  # папка Telegram Desktop
    SESSION = "session"  # Telethon-style .session-файл
    SESSION_JSON = "session_json"  # Pyrogram/прочие JSON-сессии


@dataclass(frozen=True)
class AccountConfig:
    """Конфигурация одного аккаунта.

    `proxy_uri` ожидается в форме `socks5://user:pass@host:port` или
    `http://user:pass@host:port`. Пустое значение → без прокси (только
    для локальной разработки; в проде НЕ ходим в Telegram с дефолтного
    IP машины — все аккаунты сразу сгорят).

    `proxy_change_url` — HTTP-эндпоинт мобильного прокси-провайдера для
    принудительной смены IP (например, `https://api.iproxy.online/v1/changeIP?...`).
    Дёргается при PeerFloodError для recovery. Может быть None — тогда
    просто ждём timeout-cooldown без смены IP.
    """

    name: str
    format: AccountFormat
    session_path: Path
    proxy_uri: str | None = None
    proxy_change_url: str | None = None

    # Суточные лимиты. Берём с запасом ниже официальных, чтобы не нащупать
    # потолок. Подробнее — см. docs/architecture.md, раздел anti-ban.
    daily_searches: int = 150  # ~20/min*60min = 1200 теоретический потолок, берём 150/day
    daily_channels_joined: int = 100  # официальный лимит ~200, берём половину
    daily_messages_read: int = 5000  # мягкий

    # tdata-специфическое: оставляем None для session/session_json.
    # Заполнится при первом запуске loader'ом.
    tdata_api_id: int | None = None
    tdata_api_hash: str | None = None


@dataclass
class AccountRuntime:
    """Состояние аккаунта в БД. Меняется между запусками."""

    config: AccountConfig
    status: AccountStatus = AccountStatus.ACTIVE
    cooldown_until: dt.datetime | None = None
    # Счётчики на текущие UTC-сутки. Сбрасываются автоматически в
    # `AccountManager._reset_daily_quotas_if_needed`.
    searches_today: int = 0
    channels_joined_today: int = 0
    messages_read_today: int = 0
    quotas_reset_at: dt.date = field(default_factory=lambda: dt.datetime.now(dt.timezone.utc).date())
    # История проблем — диагностика и решение «банить или нет».
    soft_ban_count: int = 0
    flood_wait_count: int = 0
    last_used_at: dt.datetime | None = None
    last_error: str | None = None


class NoAccountsAvailable(RuntimeError):
    """Пул пуст / все в cooldown / все выработали суточный лимит."""
