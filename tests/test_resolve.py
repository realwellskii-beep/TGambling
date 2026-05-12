"""Тесты shortlink-resolver и DB-миграции."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import aiohttp
import pytest
from aioresponses import aioresponses

from tgambling.resolve.runner import run_resolve
from tgambling.resolve.shortlink import (
    SHORTENER_DOMAINS,
    ResolveResult,
    _split_host_domain,
    resolve_url,
)
from tgambling.storage import (
    connect,
    init_db,
    insert_message,
    insert_urls,
    upsert_channel,
)


def test_shortener_list_has_common_ones() -> None:
    for d in ("bit.ly", "clck.ru", "tinyurl.com", "vk.cc"):
        assert d in SHORTENER_DOMAINS


def test_split_host_domain() -> None:
    assert _split_host_domain("https://www.example.com/x") == (
        "www.example.com",
        "example.com",
    )
    assert _split_host_domain("https://promo.1win-mirror.bet/play?a=1") == (
        "promo.1win-mirror.bet",
        "1win-mirror.bet",
    )
    assert _split_host_domain("not a url") == (None, None)


@pytest.mark.asyncio
async def test_resolve_single_redirect() -> None:
    with aioresponses() as m:
        m.head(
            "https://bit.ly/abc123",
            status=301,
            headers={"Location": "https://promo.1win-mirror.bet/play"},
        )
        m.head("https://promo.1win-mirror.bet/play", status=200)
        async with aiohttp.ClientSession() as s:
            r = await resolve_url("https://bit.ly/abc123", session=s)
    assert isinstance(r, ResolveResult)
    assert r.status == "ok"
    assert r.final_domain == "1win-mirror.bet"
    assert r.final_host == "promo.1win-mirror.bet"
    assert r.hops[0] == "https://bit.ly/abc123"
    assert r.hops[-1] == "https://promo.1win-mirror.bet/play"


@pytest.mark.asyncio
async def test_resolve_chain_two_hops() -> None:
    with aioresponses() as m:
        m.head(
            "https://bit.ly/abc",
            status=302,
            headers={"Location": "https://clck.ru/xyz"},
        )
        m.head(
            "https://clck.ru/xyz",
            status=302,
            headers={"Location": "https://1xbet-real.casino/?promo=1"},
        )
        m.head("https://1xbet-real.casino/?promo=1", status=200)
        async with aiohttp.ClientSession() as s:
            r = await resolve_url("https://bit.ly/abc", session=s)
    assert r.status == "ok"
    assert r.final_domain == "1xbet-real.casino"
    assert len(r.hops) == 3


@pytest.mark.asyncio
async def test_resolve_loop_protection() -> None:
    with aioresponses() as m:
        m.head(
            "https://a.ly/x",
            status=302,
            headers={"Location": "https://b.ly/y"},
        )
        m.head(
            "https://b.ly/y",
            status=302,
            headers={"Location": "https://a.ly/x"},
        )
        async with aiohttp.ClientSession() as s:
            r = await resolve_url("https://a.ly/x", session=s, max_hops=10)
    assert r.status == "err_loop"


@pytest.mark.asyncio
async def test_resolve_4xx() -> None:
    with aioresponses() as m:
        m.head("https://bit.ly/dead", status=404)
        async with aiohttp.ClientSession() as s:
            r = await resolve_url("https://bit.ly/dead", session=s)
    assert r.status == "err_status"


def test_schema_migration_idempotent(tmp_path: Path) -> None:
    """На старой БД без resolved_* колонок миграция мягко добавляет их."""
    db = tmp_path / "old.db"
    # Сначала создаём «старую» схему без resolved_*.
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE channels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tg_id INTEGER NOT NULL UNIQUE,
            username TEXT, title TEXT, about TEXT, participants INTEGER,
            first_seen_at TEXT NOT NULL, last_scraped_at TEXT
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_id INTEGER NOT NULL,
            tg_msg_id INTEGER NOT NULL,
            posted_at TEXT, text TEXT, fwd_from TEXT,
            UNIQUE(channel_id, tg_msg_id)
        );
        CREATE TABLE extracted_urls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id INTEGER NOT NULL,
            url TEXT NOT NULL,
            domain TEXT NOT NULL,
            host TEXT NOT NULL,
            UNIQUE(message_id, url)
        );
        """
    )
    conn.close()

    # Теперь применяем init_db — должен ALTER'нуть существующие таблицы.
    init_db(db)
    init_db(db)  # дважды — должно остаться идемпотентным
    with connect(db) as c:
        cols = {row[1] for row in c.execute("PRAGMA table_info(extracted_urls)")}
    assert "resolved_url" in cols
    assert "resolved_domain" in cols
    assert "resolved_host" in cols
    assert "resolve_attempts" in cols


@pytest.mark.asyncio
async def test_run_resolve_writes_back_and_updates_domains(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    init_db(db)
    with connect(db) as conn:
        cid = upsert_channel(
            conn,
            tg_id=42,
            username="test_ch",
            title="t",
            about=None,
            participants=10,
        )
        mid = insert_message(
            conn,
            channel_id=cid,
            tg_msg_id=1,
            posted_at=None,
            text="play here https://bit.ly/win",
            fwd_from=None,
        )
        assert mid is not None
        insert_urls(
            conn,
            message_id=mid,
            urls=[("https://bit.ly/win", "bit.ly", "bit.ly")],
        )

    with aioresponses() as m:
        m.head(
            "https://bit.ly/win",
            status=301,
            headers={"Location": "https://1win-mirror.bet/?aff=X"},
        )
        m.head("https://1win-mirror.bet/?aff=X", status=200)
        stats = await run_resolve(
            db_path=db,
            proxies=None,
            limit=10,
            concurrency=2,
        )

    assert stats.fetched == 1
    assert stats.ok == 1
    assert stats.new_domains == {"1win-mirror.bet"}

    with connect(db) as conn:
        row = conn.execute(
            "SELECT resolved_url, resolved_domain, resolved_host, resolved_status "
            "FROM extracted_urls WHERE url = ?",
            ("https://bit.ly/win",),
        ).fetchone()
        assert row["resolved_status"] == "ok"
        assert row["resolved_domain"] == "1win-mirror.bet"

        dom_row = conn.execute(
            "SELECT mention_count FROM domains WHERE domain = ?",
            ("1win-mirror.bet",),
        ).fetchone()
        assert dom_row is not None
        assert dom_row["mention_count"] == 1


if __name__ == "__main__":  # pragma: no cover
    asyncio.run(test_resolve_single_redirect())
