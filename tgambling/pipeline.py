"""Orchestration: source → URL-extract → SQLite.

Шаги для одного запуска `crawl`:
  1. Для каждой пары `(brand, query)` из seed-файла вызвать `source.find_channels`.
  2. Для каждого найденного канала — upsert в БД, отметить brand-match.
  3. Если канал новый или не парсился — вытащить последние N сообщений.
  4. Из каждого сообщения извлечь URL → сохранить.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

from tgambling.config import Config
from tgambling.discovery.base import DiscoveredChannel, DiscoverySource
from tgambling.storage import (
    connect,
    init_db,
    insert_message,
    insert_urls,
    mark_brand_match,
    mark_channel_scraped,
    upsert_channel,
)
from tgambling.url_extractor import extract_urls

log = logging.getLogger(__name__)


@dataclass
class CrawlStats:
    """Итоги одного прохода. Не критично, нужно для логов/CLI-вывода."""

    queries_run: int = 0
    channels_found: int = 0
    channels_scraped: int = 0
    messages_ingested: int = 0
    urls_extracted: int = 0


async def run_crawl(*, source: DiscoverySource, config: Config) -> CrawlStats:
    """Один полный проход по seed-списку."""
    init_db(config.db_path)
    stats = CrawlStats()

    seen_channels: dict[int, int] = {}  # tg_id -> local channels.id

    for brand_name, query in config.seeds.all_queries():
        log.info("query brand=%s q=%r", brand_name, query)
        stats.queries_run += 1
        try:
            found = await source.find_channels(query, limit=config.channels_per_query)
        except Exception as e:
            log.error("source.find_channels failed for %r: %s", query, e)
            continue

        log.info("  -> %d channel(s)", len(found))
        stats.channels_found += len(found)

        for ch in found:
            channel_id = await _process_channel(
                source=source,
                config=config,
                channel=ch,
                brand=brand_name,
                query=query,
                seen=seen_channels,
                stats=stats,
            )
            if channel_id is None:
                continue

    return stats


async def _process_channel(
    *,
    source: DiscoverySource,
    config: Config,
    channel: DiscoveredChannel,
    brand: str,
    query: str,
    seen: dict[int, int],
    stats: CrawlStats,
) -> int | None:
    """Upsert канала, разметить brand-match, при первом виде — выкачать сообщения."""
    with connect(config.db_path) as conn:
        channel_id = upsert_channel(
            conn,
            tg_id=channel.tg_id,
            username=channel.username,
            title=channel.title,
            about=channel.about,
            participants=channel.participants,
        )
        mark_brand_match(conn, channel_id=channel_id, brand=brand, query=query)

    is_new_this_run = channel.tg_id not in seen
    seen[channel.tg_id] = channel_id

    if not is_new_this_run:
        # В рамках одного прохода уже скрапили — повторно не дёргаем.
        return channel_id

    try:
        await _scrape_channel(source=source, config=config, channel=channel, channel_id=channel_id, stats=stats)
        stats.channels_scraped += 1
    except Exception as e:
        log.error("Scrape of %r failed: %s", channel.username or channel.tg_id, e)

    return channel_id


async def _scrape_channel(
    *,
    source: DiscoverySource,
    config: Config,
    channel: DiscoveredChannel,
    channel_id: int,
    stats: CrawlStats,
) -> None:
    """Вытащить N сообщений и записать всё в БД."""
    log.info("  scrape ch=%s (id=%s)", channel.username or channel.title, channel.tg_id)
    n_messages = 0
    n_urls = 0
    async for msg in source.fetch_messages(channel, limit=config.messages_per_channel):
        # Объединяем плоский текст и структурированные URL (кнопки, веб-превью,
        # MessageEntityTextUrl). На казино-каналах последние — основной источник.
        combined = msg.text or ""
        if msg.extra_urls:
            combined = combined + " " + " ".join(msg.extra_urls)
        urls = extract_urls(combined)
        with connect(config.db_path) as conn:
            local_msg_id = insert_message(
                conn,
                channel_id=channel_id,
                tg_msg_id=msg.tg_msg_id,
                posted_at=msg.posted_at,
                text=msg.text,
                fwd_from=msg.fwd_from,
            )
            if local_msg_id is None:
                # Дубликат — UNIQUE сработал, ничего не делаем.
                continue
            n_messages += 1
            if urls:
                n_urls += insert_urls(
                    conn,
                    message_id=local_msg_id,
                    urls=[(u.url, u.domain, u.host) for u in urls],
                )

    with connect(config.db_path) as conn:
        mark_channel_scraped(conn, channel_id=channel_id)

    stats.messages_ingested += n_messages
    stats.urls_extracted += n_urls
    log.info("    +%d messages, +%d urls", n_messages, n_urls)


async def build_source(config: Config, *, mode: str, fixture_path: Path | None) -> DiscoverySource:
    """Фабрика discovery-источника. `mode` ∈ {"telethon", "fixture"}."""
    if mode == "fixture":
        from tgambling.discovery.fixtures import FixtureDiscovery

        if fixture_path is None:
            fixture_path = Path(__file__).resolve().parent.parent / "data/fixtures/sample_messages.json"
        return FixtureDiscovery(fixture_path)

    if mode == "telethon":
        from tgambling.accounts.manager import AccountManager
        from tgambling.discovery.telethon_src import build_telethon_source

        mgr = AccountManager(config.db_path)
        if not mgr.list_accounts():
            raise RuntimeError(
                "Account pool is empty. Add accounts via "
                "`tgambling accounts add --name N --tdata path/to/tdata --proxy socks5://...`. "
                "Или используйте `--mode fixture` для оффлайн-тестов."
            )
        return await build_telethon_source(
            account_manager=mgr,
            request_delay_sec=config.request_delay_sec,
            fallback_api_id=config.tg_api_id,
            fallback_api_hash=config.tg_api_hash,
        )

    raise ValueError(f"Unknown discovery mode: {mode!r}")


def run_crawl_sync(*, mode: str, fixture_path: Path | None = None) -> CrawlStats:
    """Удобная синхронная обёртка для CLI/тестов."""
    config = Config.load()
    logging.basicConfig(
        level=config.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    async def _main() -> CrawlStats:
        source = await build_source(config, mode=mode, fixture_path=fixture_path)
        try:
            return await run_crawl(source=source, config=config)
        finally:
            await source.aclose()

    return asyncio.run(_main())
