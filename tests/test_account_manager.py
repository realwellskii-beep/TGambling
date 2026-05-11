"""Тесты AccountManager: round-robin, cooldown, квоты, soft-ban escalation.

Не требует реальных аккаунтов / Telegram-сети — оперируем только метаданными
пула в SQLite.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from pathlib import Path

import pytest

from tgambling.accounts.base import (
    AccountConfig,
    AccountFormat,
    AccountStatus,
    NoAccountsAvailable,
)
from tgambling.accounts.manager import (
    SOFT_BAN_LIMIT,
    AccountManager,
)


@pytest.fixture
def mgr(tmp_path: Path) -> AccountManager:
    return AccountManager(tmp_path / "pool.db")


def _make_cfg(name: str, **overrides) -> AccountConfig:
    defaults = dict(
        name=name,
        format=AccountFormat.TDATA,
        session_path=Path(f"/fake/{name}/tdata"),
        proxy_uri="socks5://u:p@127.0.0.1:1080",
        daily_searches=5,
        daily_channels_joined=5,
        daily_messages_read=5,
    )
    defaults.update(overrides)
    return AccountConfig(**defaults)


def test_register_and_list(mgr: AccountManager):
    mgr.register(_make_cfg("acc1"))
    mgr.register(_make_cfg("acc2"))
    rows = mgr.list_accounts()
    names = sorted(r["name"] for r in rows)
    assert names == ["acc1", "acc2"]


def test_acquire_empty_pool_raises(mgr: AccountManager):
    async def _go():
        with pytest.raises(NoAccountsAvailable):
            await mgr.acquire()

    asyncio.run(_go())


def test_acquire_round_robin_by_last_used(mgr: AccountManager):
    """Чем дольше аккаунт не использовался, тем выше приоритет."""
    mgr.register(_make_cfg("a"))
    mgr.register(_make_cfg("b"))

    async def _go():
        first = await mgr.acquire(op="search")
        await mgr.mark_used(first.name, "search")
        second = await mgr.acquire(op="search")
        await mgr.mark_used(second.name, "search")
        third = await mgr.acquire(op="search")
        return first.name, second.name, third.name

    first, second, third = asyncio.run(_go())
    # После использования "a" → следующий должен быть "b" (его last_used_at старше).
    # Третий — снова "a" (теперь "b" последний использованный).
    assert {first, second} == {"a", "b"}
    assert first != second
    assert third == first


def test_quota_exhaustion_excludes_from_pool(mgr: AccountManager):
    mgr.register(_make_cfg("a", daily_searches=2))
    mgr.register(_make_cfg("b", daily_searches=2))

    async def _go():
        used: list[str] = []
        # Каждый аккаунт может сделать 2 search; всего 4.
        for _ in range(4):
            acc = await mgr.acquire(op="search")
            await mgr.mark_used(acc.name, "search")
            used.append(acc.name)
        # 5-й acquire должен бросить — оба превысили квоту.
        with pytest.raises(NoAccountsAvailable):
            await mgr.acquire(op="search")
        return used

    used = asyncio.run(_go())
    assert used.count("a") == 2
    assert used.count("b") == 2


def test_long_flood_wait_moves_to_cooldown(mgr: AccountManager):
    mgr.register(_make_cfg("a"))
    mgr.register(_make_cfg("b"))

    async def _go():
        first = await mgr.acquire(op="search")
        # 5 минут — выше порога FLOOD_WAIT_TO_COOLDOWN_SEC=60.
        await mgr.mark_flood_wait(first.name, seconds=300)
        # Следующий acquire должен отдать другой аккаунт.
        second = await mgr.acquire(op="search")
        return first.name, second.name

    a, b = asyncio.run(_go())
    assert a != b
    rows = {r["name"]: r for r in mgr.list_accounts()}
    assert rows[a]["status"] == AccountStatus.COOLDOWN.value
    assert rows[b]["status"] == AccountStatus.ACTIVE.value


def test_short_flood_wait_does_not_cooldown(mgr: AccountManager):
    """Короткий FloodWait (<60с) — это норма rate-limiting, аккаунт остаётся ACTIVE."""
    mgr.register(_make_cfg("a"))

    async def _go():
        first = await mgr.acquire(op="search")
        await mgr.mark_flood_wait(first.name, seconds=15)
        # Тот же аккаунт должен снова выбраться.
        second = await mgr.acquire(op="search")
        return first.name, second.name

    a, b = asyncio.run(_go())
    assert a == b
    rows = {r["name"]: r for r in mgr.list_accounts()}
    assert rows[a]["status"] == AccountStatus.ACTIVE.value
    assert rows[a]["flood_wait_count"] == 1


def test_peer_flood_escalates_to_banned_after_limit(mgr: AccountManager):
    mgr.register(_make_cfg("a"))

    async def _go():
        for _ in range(SOFT_BAN_LIMIT):
            await mgr.mark_peer_flood("a", rotate_ip=False)
        return None

    asyncio.run(_go())
    row = mgr.list_accounts()[0]
    assert row["status"] == AccountStatus.BANNED.value
    assert row["soft_ban_count"] == SOFT_BAN_LIMIT


def test_banned_account_never_returned(mgr: AccountManager):
    mgr.register(_make_cfg("a"))
    mgr.register(_make_cfg("b"))

    async def _go():
        await mgr.mark_banned("a", "manual test")
        out = await mgr.acquire(op="search")
        # 5 раз acquire — всегда должен быть "b", "a" забанен.
        for _ in range(5):
            another = await mgr.acquire(op="search")
            await mgr.mark_used(another.name, "search")
            assert another.name == "b"
        return out.name

    n = asyncio.run(_go())
    assert n == "b"


def test_cooldown_wakes_up_when_due(mgr: AccountManager, monkeypatch: pytest.MonkeyPatch):
    """После истечения cooldown_until аккаунт должен вернуться в active."""
    mgr.register(_make_cfg("a"))

    async def _go():
        await mgr.mark_flood_wait("a", seconds=300)
        # Подменяем _now() так, чтобы внутреннее «сейчас» было через 10 минут.
        future = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=10)
        monkeypatch.setattr("tgambling.accounts.manager._now", lambda: future)
        # acquire должен снова вернуть "a".
        acc = await mgr.acquire(op="search")
        return acc.name

    n = asyncio.run(_go())
    assert n == "a"


def test_quota_resets_on_new_utc_day(mgr: AccountManager, monkeypatch: pytest.MonkeyPatch):
    mgr.register(_make_cfg("a", daily_searches=1))

    async def _go():
        # Сегодня — выработали квоту.
        acc = await mgr.acquire(op="search")
        await mgr.mark_used(acc.name, "search")
        with pytest.raises(NoAccountsAvailable):
            await mgr.acquire(op="search")

        # Перематываем «сегодня» на завтра.
        tomorrow = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)
        monkeypatch.setattr("tgambling.accounts.manager._now", lambda: tomorrow)
        monkeypatch.setattr("tgambling.accounts.manager._today", lambda: tomorrow.date())

        # Квота должна сброситься, аккаунт снова доступен.
        acc2 = await mgr.acquire(op="search")
        return acc2.name

    n = asyncio.run(_go())
    assert n == "a"


def test_proxy_uri_parsing_invalid_scheme_rejected():
    """parse_proxy_uri должен бросать на неподдерживаемых схемах."""
    from tgambling.accounts.proxy import parse_proxy_uri

    assert parse_proxy_uri(None) is None
    assert parse_proxy_uri("") is None

    cfg = parse_proxy_uri("socks5://user:pass@1.2.3.4:1080")
    assert cfg is not None
    assert cfg.scheme == "socks5"
    assert cfg.host == "1.2.3.4"
    assert cfg.port == 1080
    assert cfg.username == "user"
    assert cfg.password == "pass"
    # Telethon-tuple корректного формата.
    t = cfg.telethon_tuple()
    assert t[0] == "socks5"
    assert t[3] is True  # rdns

    with pytest.raises(ValueError):
        parse_proxy_uri("ftp://bad@host:21")

    with pytest.raises(ValueError):
        parse_proxy_uri("socks5://no-port-host")
