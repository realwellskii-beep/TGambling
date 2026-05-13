"""DNS-чекер: жив ли домен (резолвится ли A-запись).

Гоняется параллельно через dnspython.AsyncResolver. По умолчанию через
Google DNS (8.8.8.8) и Cloudflare (1.1.1.1) — нейтральные публичные
резолверы, не зависят от РФ-фильтрации.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path

import dns.asyncresolver
import dns.resolver

log = logging.getLogger(__name__)

DEFAULT_NAMESERVERS = ("8.8.8.8", "1.1.1.1", "9.9.9.9")
DEFAULT_TIMEOUT_SEC = 3.0
DEFAULT_LIFETIME_SEC = 6.0


@dataclass(frozen=True)
class DnsResult:
    domain: str
    status: str  # "alive" | "nxdomain" | "no_a_record" | "timeout" | "err"
    ips: tuple[str, ...] = ()


def _make_resolver(
    nameservers: tuple[str, ...] = DEFAULT_NAMESERVERS,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    lifetime_sec: float = DEFAULT_LIFETIME_SEC,
) -> dns.asyncresolver.Resolver:
    r = dns.asyncresolver.Resolver()
    r.nameservers = list(nameservers)
    r.timeout = timeout_sec
    r.lifetime = lifetime_sec
    return r


async def resolve_one(
    domain: str,
    *,
    resolver: dns.asyncresolver.Resolver,
    semaphore: asyncio.Semaphore,
) -> DnsResult:
    async with semaphore:
        try:
            r = await resolver.resolve(domain, "A")
            ips = tuple(sorted({rdata.address for rdata in r})[:3])
            return DnsResult(domain=domain, status="alive", ips=ips)
        except dns.resolver.NXDOMAIN:
            return DnsResult(domain=domain, status="nxdomain")
        except dns.resolver.NoAnswer:
            return DnsResult(domain=domain, status="no_a_record")
        except dns.resolver.LifetimeTimeout:
            return DnsResult(domain=domain, status="timeout")
        except Exception as e:
            log.debug("DNS resolve %s failed: %s", domain, e)
            return DnsResult(domain=domain, status="err")


async def resolve_batch(
    domains: list[str],
    *,
    concurrency: int = 50,
    nameservers: tuple[str, ...] = DEFAULT_NAMESERVERS,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
) -> list[DnsResult]:
    resolver = _make_resolver(nameservers=nameservers, timeout_sec=timeout_sec)
    sem = asyncio.Semaphore(concurrency)
    return await asyncio.gather(
        *(resolve_one(d, resolver=resolver, semaphore=sem) for d in domains)
    )


@dataclass
class DnsStats:
    total: int = 0
    alive: int = 0
    nxdomain: int = 0
    no_a_record: int = 0
    timeout: int = 0
    err: int = 0
    new_ips_per_domain: dict[str, tuple[str, ...]] = field(default_factory=dict)


async def run_dns_check(
    *,
    db_path: Path,
    concurrency: int = 50,
    limit: int | None = None,
) -> DnsStats:
    """Прогнать DNS-чек по всем доменам в `domains`-таблице."""
    from tgambling.storage import connect, init_db

    init_db(db_path)
    stats = DnsStats()
    with connect(db_path) as conn:
        rows = conn.execute("SELECT domain FROM domains ORDER BY mention_count DESC")
        domains = [r["domain"] for r in rows]
    if limit is not None:
        domains = domains[:limit]
    if not domains:
        return stats

    results = await resolve_batch(domains, concurrency=concurrency)
    stats.total = len(results)
    with connect(db_path) as conn:
        for r in results:
            setattr(stats, r.status, getattr(stats, r.status, 0) + 1)
            conn.execute(
                "UPDATE domains SET dns_status = ?, dns_ips = ?, "
                "dns_checked_at = strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now') "
                "WHERE domain = ?",
                (r.status, "|".join(r.ips), r.domain),
            )
            if r.ips:
                stats.new_ips_per_domain[r.domain] = r.ips
    log.info(
        "dns-check: %d total, %d alive, %d nxdomain, %d no_a, %d timeout, %d err",
        stats.total,
        stats.alive,
        stats.nxdomain,
        stats.no_a_record,
        stats.timeout,
        stats.err,
    )
    return stats
