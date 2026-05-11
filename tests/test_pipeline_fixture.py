"""End-to-end: fixture-source → pipeline → SQLite → CLI-запросы."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tgambling.config import Config
from tgambling.discovery.fixtures import FixtureDiscovery
from tgambling.pipeline import run_crawl
from tgambling.storage import channels_overview, connect, top_domains


@pytest.fixture
def isolated_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Перенаправляем DB_PATH во временный каталог, чтобы не трогать data/runtime."""
    db_path = tmp_path / "tgambling.db"
    monkeypatch.setenv("DB_PATH", str(db_path))
    return db_path


def test_fixture_crawl_finds_channels_and_urls(isolated_runtime: Path):
    config = Config.load()
    fixture = Path(__file__).resolve().parent.parent / "data/fixtures/sample_messages.json"
    source = FixtureDiscovery(fixture)

    async def _go():
        return await run_crawl(source=source, config=config)

    stats = asyncio.run(_go())

    # В фикстуре 2 канала, оба матчатся на хотя бы один seed-query.
    assert stats.channels_found >= 2
    assert stats.channels_scraped == 2
    assert stats.messages_ingested >= 4  # минимум по 2 msg в каждом канале
    assert stats.urls_extracted >= 3  # минимум 3 уникальных casino-URL

    with connect(isolated_runtime) as conn:
        domains = top_domains(conn, limit=10)
        domain_names = {r["domain"] for r in domains}
        # Эти три домена прописаны в fixture'е:
        assert "1win-mirror-487.bet" in domain_names
        assert "vavada-online-12.top" in domain_names
        assert "mostbet-rb-71.xyz" in domain_names

        # Каналы должны быть видны в overview.
        ch_rows = channels_overview(conn)
        usernames = {r["username"] for r in ch_rows}
        assert "casino_promo_demo" in usernames
        assert "slots_freespin_demo" in usernames


def test_fixture_crawl_is_idempotent(isolated_runtime: Path):
    """Повторный запуск не должен дублировать сообщения и URL."""
    config = Config.load()
    fixture = Path(__file__).resolve().parent.parent / "data/fixtures/sample_messages.json"

    async def _go():
        source = FixtureDiscovery(fixture)
        s1 = await run_crawl(source=source, config=config)
        source = FixtureDiscovery(fixture)
        s2 = await run_crawl(source=source, config=config)
        return s1, s2

    s1, s2 = asyncio.run(_go())

    # Первый прогон что-то нашёл, второй — те же каналы, но никаких НОВЫХ
    # сообщений/URL: всё уже есть благодаря UNIQUE-индексам.
    assert s1.messages_ingested > 0
    assert s2.messages_ingested == 0
    assert s2.urls_extracted == 0
