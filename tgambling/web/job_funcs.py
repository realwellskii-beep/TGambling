"""Job-функции для UI: обёртки над тем, что уже умеют CLI-команды."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

log = logging.getLogger(__name__)

ProgressCallback = Callable[[str], None]


def build_job(name: str, db_path: Path) -> Callable[[ProgressCallback], Awaitable[dict]]:
    """Вернуть корутину-задачу по имени."""

    if name == "crawl":
        return _job_crawl(db_path)
    if name == "resolve":
        return _job_resolve(db_path)
    if name == "ct-poll":
        return _job_ct_poll(db_path)
    if name == "lyzem-discover":
        return _job_lyzem_discover(db_path)
    if name == "rkn-mine":
        return _job_rkn_mine(db_path)
    if name == "rkn-check":
        return _job_rkn_check(db_path)
    if name == "dns-check":
        return _job_dns_check(db_path)
    raise KeyError(name)


async def _auto_rkn_after(progress: ProgressCallback, db_path: Path) -> dict | None:
    """После inferred-доменных джоб (crawl/resolve/ct-poll) автоматически
    прогонять rkn-check, чтобы новые домены сразу получали статус. Тяжёлая
    часть (скачивание дампа РКН) кешируется на 6 часов — повторный прогон
    в этом окне практически бесплатный.

    Возвращает stats или None в случае ошибки (которая логируется, но не
    роняет основную джобу).
    """
    import asyncio

    from tgambling.discovery.rkn import run_rkn_check

    try:
        progress("auto-chain: rkn-check (использует кеш дампа РКН, если свежий)")
        loop = asyncio.get_event_loop()
        stats = await loop.run_in_executor(
            None,
            lambda: run_rkn_check(db_path=db_path, cache_dir=db_path.parent),
        )
        progress(
            f"auto-rkn: total={stats.total} blocked={stats.blocked} "
            f"updated={stats.updated}"
        )
        return {
            "total": stats.total,
            "blocked": stats.blocked,
            "updated": stats.updated,
        }
    except Exception as e:
        log.warning("auto-rkn-check after job failed: %s", e)
        progress(f"auto-rkn-check failed: {e}")
        return None


def _job_crawl(db_path: Path):
    async def run(progress: ProgressCallback) -> dict:
        import os

        from tgambling.config import Config
        from tgambling.pipeline import build_source, run_crawl

        cfg = Config.load()
        mode = os.environ.get("CRAWL_MODE", "fixture")
        progress(f"mode={mode}, db={db_path}")
        source = await build_source(cfg, mode=mode, fixture_path=None)
        try:
            stats = await run_crawl(source=source, config=cfg)
        finally:
            await source.aclose()
        progress(f"queries={stats.queries_run} channels={stats.channels_found}")
        progress(f"messages={stats.messages_ingested} urls={stats.urls_extracted}")

        auto = await _auto_rkn_after(progress, db_path)

        return {
            "queries_run": stats.queries_run,
            "channels_found": stats.channels_found,
            "channels_scraped": stats.channels_scraped,
            "manual_channels_scraped": stats.manual_channels_scraped,
            "manual_channels_unresolved": stats.manual_channels_unresolved,
            "messages_ingested": stats.messages_ingested,
            "urls_extracted": stats.urls_extracted,
            "auto_rkn": auto,
        }

    return run


def _job_resolve(db_path: Path):
    async def run(progress: ProgressCallback) -> dict:
        from tgambling.accounts.manager import AccountManager
        from tgambling.resolve.runner import run_resolve

        mgr = AccountManager(db_path)
        proxies = [a.proxy_uri for a in mgr.list_accounts() if a.proxy_uri]
        progress(f"proxies={len(proxies)}")
        stats = await run_resolve(
            db_path=db_path,
            proxies=proxies or None,
            limit=500,
            concurrency=5,
        )
        progress(
            f"fetched={stats.fetched} ok={stats.ok} "
            f"err_t={stats.err_timeout} err_s={stats.err_status} "
            f"err_l={stats.err_loop} err_o={stats.err_other}"
        )
        progress(f"new_domains={len(stats.new_domains)}")
        auto = await _auto_rkn_after(progress, db_path) if stats.new_domains else None
        return {
            "fetched": stats.fetched,
            "ok": stats.ok,
            "err_timeout": stats.err_timeout,
            "err_status": stats.err_status,
            "err_loop": stats.err_loop,
            "err_other": stats.err_other,
            "new_domains": sorted(stats.new_domains)[:50],
            "new_domains_count": len(stats.new_domains),
            "auto_rkn": auto,
        }

    return run


def _job_ct_poll(db_path: Path):
    async def run(progress: ProgressCallback) -> dict:
        from tgambling.discovery.ct_logs import DEFAULT_KEYWORDS
        from tgambling.discovery.ct_runner import run_ct_poll

        progress(f"keywords={len(DEFAULT_KEYWORDS)}")
        stats = await run_ct_poll(
            db_path=db_path,
            keywords=list(DEFAULT_KEYWORDS),
            delay_between_sec=2.0,
            timeout_sec=60.0,
        )
        progress(
            f"certs_fetched={stats.certs_fetched} "
            f"certs_new={stats.certs_new} "
            f"domains_new={stats.domains_new}"
        )
        auto = await _auto_rkn_after(progress, db_path) if stats.domains_new else None
        return {
            "certs_fetched": stats.certs_fetched,
            "certs_new": stats.certs_new,
            "domains_new": stats.domains_new,
            "failed_keywords": list(stats.failed_keywords),
            "auto_rkn": auto,
        }

    return run


def _job_lyzem_discover(db_path: Path):
    async def run(progress: ProgressCallback) -> dict:
        from tgambling.config import Config
        from tgambling.discovery.lyzem_runner import run_lyzem_discover

        cfg = Config.load()
        queries = list(cfg.seeds.all_queries())
        progress(f"queries={len(queries)} (Lyzem.com)")
        stats = await run_lyzem_discover(
            db_path=db_path,
            queries=queries,
            config=cfg,
            limit_per_query=50,
            max_pages=4,
            delay_sec=1.5,
        )
        progress(
            f"raw={stats.raw_results} unique={stats.unique_usernames} "
            f"inserted={stats.inserted} skipped={stats.skipped_existing}"
        )
        return {
            "queries_run": stats.queries_run,
            "raw_results": stats.raw_results,
            "unique_usernames": stats.unique_usernames,
            "inserted": stats.inserted,
            "skipped_existing": stats.skipped_existing,
            "failed_queries": stats.failed_queries[:10],
        }

    return run


def _job_rkn_mine(db_path: Path):
    async def run(progress: ProgressCallback) -> dict:
        import asyncio

        from tgambling.discovery.rkn_mine import propose_new_brand_keywords, run_rkn_mine

        out_dir = db_path.parent.parent / "exports" / "rkn_mine"
        seed = Path("data/seed_brands.yml")
        progress("downloading + mining RKN dump...")
        loop = asyncio.get_event_loop()
        stats, paths = await loop.run_in_executor(
            None,
            lambda: run_rkn_mine(
                cache_dir=db_path.parent,
                out_dir=out_dir,
                seed_brands_path=seed,
            ),
        )
        new_brands, hot = propose_new_brand_keywords(stats, seed)
        progress(
            f"scanned={stats.rkn_total} matched={stats.matched} "
            f"brands={len(stats.by_brand)} new={len(new_brands)}"
        )
        return {
            "rkn_total": stats.rkn_total,
            "matched": stats.matched,
            "unique_brands": len(stats.by_brand),
            "top_brands": stats.by_brand.most_common(10),
            "new_brands_count": len(new_brands),
            "new_brands_top": new_brands[:15],
            "hot_unknown_stems_top": [s for s, _ in hot[:10]],
            "csv": str(paths["csv"]),
            "keywords_yml": str(paths["keywords"]),
            "patterns_yml": str(paths["patterns"]),
        }

    return run


def _job_rkn_check(db_path: Path):
    async def run(progress: ProgressCallback) -> dict:
        import asyncio

        from tgambling.discovery.rkn import run_rkn_check

        progress("downloading RKN dump (cache ttl 6h)…")
        loop = asyncio.get_event_loop()
        stats = await loop.run_in_executor(
            None,
            lambda: run_rkn_check(db_path=db_path, cache_dir=db_path.parent),
        )
        progress(f"total={stats.total} blocked={stats.blocked} updated={stats.updated}")
        return {
            "total": stats.total,
            "blocked": stats.blocked,
            "updated": stats.updated,
        }

    return run


def _job_dns_check(db_path: Path):
    async def run(progress: ProgressCallback) -> dict:
        from tgambling.discovery.dns_check import run_dns_check

        progress("starting DNS resolve…")
        stats = await run_dns_check(db_path=db_path, concurrency=50)
        progress(
            f"total={stats.total} alive={stats.alive} nx={stats.nxdomain} "
            f"no_a={stats.no_a_record} timeout={stats.timeout} err={stats.err}"
        )
        return {
            "total": stats.total,
            "alive": stats.alive,
            "nxdomain": stats.nxdomain,
            "no_a_record": stats.no_a_record,
            "timeout": stats.timeout,
            "err": stats.err,
        }

    return run
