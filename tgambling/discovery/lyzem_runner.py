"""Runner для Lyzem-discovery: проход по seed-брендам и заливка в БД."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp

from tgambling.config import Config
from tgambling.discovery.lyzem import LyzemResult, search
from tgambling.storage import connect, init_db, insert_manual_channel

log = logging.getLogger(__name__)


@dataclass
class LyzemRunStats:
    """Сводка одного `run_lyzem_discover` вызова."""

    queries_run: int = 0
    raw_results: int = 0
    unique_usernames: int = 0
    inserted: int = 0
    skipped_existing: int = 0
    failed_queries: list[str] = field(default_factory=list)


async def run_lyzem_discover(
    *,
    db_path: Path,
    queries: list[tuple[str, str]] | None = None,
    config: Config | None = None,
    limit_per_query: int = 50,
    max_pages: int = 4,
    delay_sec: float = 1.5,
    types: tuple[str, ...] = ("channel", "group"),
) -> LyzemRunStats:
    """Прогнать Lyzem-discovery по seed-брендам.

    Если `queries` не передан — берём все brand-query из `config.seeds`.
    Каждый результат записывается в `channels` как `added_by='lyzem'`. При
    следующем `tgambling crawl` pipeline автоматически их подхватит и
    проскрейпит через Telethon (см. `_scrape_manual_channels`).
    """
    if config is None:
        config = Config.load()
    if queries is None:
        queries = list(config.seeds.all_queries())

    init_db(db_path)
    stats = LyzemRunStats()
    seen: dict[str, tuple[str, LyzemResult]] = {}

    timeout = aiohttp.ClientTimeout(total=25.0)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en,ru;q=0.9",
    }
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        for brand_name, query in queries:
            stats.queries_run += 1
            log.info("lyzem: %s ← %r", brand_name, query)
            try:
                results, q_stats = await search(
                    query,
                    session=session,
                    limit=limit_per_query,
                    max_pages=max_pages,
                    delay_sec=delay_sec,
                    types=types,
                )
            except Exception as e:
                log.error("lyzem: query=%r failed: %s", query, e)
                stats.failed_queries.append(query)
                continue

            stats.raw_results += q_stats.dedup_results
            for r in results:
                if r.username not in seen:
                    seen[r.username] = (brand_name, r)

            # Пауза между разными query-вызовами тоже нужна.
            if delay_sec > 0:
                await asyncio.sleep(delay_sec)

    stats.unique_usernames = len(seen)

    # Записываем в БД.
    with connect(db_path) as conn:
        for username, (brand, r) in seen.items():
            existing = conn.execute(
                "SELECT id, added_by FROM channels WHERE username = ?",
                (username,),
            ).fetchone()
            if existing is not None and existing["added_by"] in ("discovery", "manual"):
                # Уже знаем этот канал через более надёжный источник — не
                # перезаписываем (особенно не понижаем discovery → lyzem).
                stats.skipped_existing += 1
                continue

            insert_manual_channel(
                conn,
                tg_id=None,
                username=username,
                title=r.title or None,
                about=r.description or None,
                added_by="lyzem",
            )
            stats.inserted += 1
            log.debug("  + @%s (brand=%s, type=%s)", username, brand, r.kind)

    return stats
