"""Orchestration над shortlink-resolve: тащит URL'ы из БД, размотает,
сохраняет результат.

Не привязан к Telethon-пулу: использует прокси, переданные явно (или
вообще без прокси). Для casino-сокращалок UA-проверки геолокации редки;
для read-only сценария проксирование некритично.
"""

from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass
from pathlib import Path

import aiohttp

from tgambling.resolve.shortlink import (
    SHORTENER_DOMAINS,
    ResolveResult,
    resolve_url,
)
from tgambling.storage import (
    connect,
    init_db,
    pending_resolves,
    write_resolve_result,
)

log = logging.getLogger(__name__)


@dataclass
class ResolveStats:
    fetched: int = 0
    ok: int = 0
    err_timeout: int = 0
    err_status: int = 0
    err_loop: int = 0
    err_other: int = 0
    new_domains: set[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.new_domains is None:
            self.new_domains = set()

    def record(self, r: ResolveResult) -> None:
        attr = r.status
        if attr == "ok":
            self.ok += 1
            if r.final_domain:
                self.new_domains.add(r.final_domain)
        elif attr == "err_timeout":
            self.err_timeout += 1
        elif attr == "err_status":
            self.err_status += 1
        elif attr == "err_loop":
            self.err_loop += 1
        else:
            self.err_other += 1


async def run_resolve(
    *,
    db_path: Path,
    proxies: list[str] | None,
    limit: int = 200,
    concurrency: int = 5,
    timeout_sec: float = 10.0,
    max_hops: int = 5,
) -> ResolveStats:
    """Прогнать batch-размотку, не больше `limit` URL'ов.

    `proxies` — список proxy-URI; если несколько, выбираем по одному рандомно
    для каждого запроса (помогает не палить один IP). `None` или пустой
    список — без прокси.
    """
    init_db(db_path)
    stats = ResolveStats()

    with connect(db_path) as conn:
        rows = pending_resolves(
            conn, shortener_domains=SHORTENER_DOMAINS, limit=limit
        )
    stats.fetched = len(rows)
    if not rows:
        log.info("Нет pending shortlinks для размотки.")
        return stats

    log.info("Resolve: %d URL'ов в очереди (limit=%d)", len(rows), limit)

    sem = asyncio.Semaphore(concurrency)
    connector = aiohttp.TCPConnector(ssl=False, limit=concurrency * 2)
    async with aiohttp.ClientSession(connector=connector) as session:
        tasks = [
            _resolve_one(
                row=row,
                session=session,
                proxies=proxies or [],
                sem=sem,
                timeout_sec=timeout_sec,
                max_hops=max_hops,
                db_path=db_path,
                stats=stats,
            )
            for row in rows
        ]
        await asyncio.gather(*tasks)

    return stats


async def _resolve_one(
    *,
    row,
    session: aiohttp.ClientSession,
    proxies: list[str],
    sem: asyncio.Semaphore,
    timeout_sec: float,
    max_hops: int,
    db_path: Path,
    stats: ResolveStats,
) -> None:
    url = row["url"]
    proxy = random.choice(proxies) if proxies else None
    async with sem:
        try:
            result = await resolve_url(
                url,
                session=session,
                proxy=proxy,
                max_hops=max_hops,
                timeout_sec=timeout_sec,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("resolve_one(%s) crashed: %s", url, e)
            result = ResolveResult(
                final_url=url,
                final_host=None,
                final_domain=None,
                status="err_other",
            )

    stats.record(result)
    # Не пишем resolved_domain, если он == исходный домен сокращалки и
    # status != "ok" — это значит, что мы вообще не сдвинулись с места.
    is_unchanged = (
        result.status != "ok"
        and result.final_domain == row["domain"]
    )
    with connect(db_path) as conn:
        write_resolve_result(
            conn,
            url=url,
            status=result.status,
            resolved_url=result.final_url if result.status == "ok" else None,
            resolved_domain=(
                result.final_domain
                if result.status == "ok" and not is_unchanged
                else None
            ),
            resolved_host=(
                result.final_host
                if result.status == "ok" and not is_unchanged
                else None
            ),
        )
    log.info(
        "  %s [%s] -> %s",
        url[:60],
        result.status,
        (result.final_domain or "?") if result.status == "ok" else "",
    )
