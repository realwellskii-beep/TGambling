"""Поллер crt.sh: записать новые сертификаты + домены в БД."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp

from tgambling.discovery.ct_logs import (
    DEFAULT_KEYWORDS,
    expand_domains,
    poll_keywords,
)
from tgambling.storage import (
    connect,
    init_db,
    insert_ct_domain,
    record_domain_seen,
    upsert_ct_certificate,
)

log = logging.getLogger(__name__)


@dataclass
class CTStats:
    """Сводка по одному запуску ct-poll."""

    keywords: int = 0
    certs_total: int = 0
    certs_new: int = 0
    domains_new: int = 0
    new_domains: set[str] = field(default_factory=set)


async def run_ct_poll(
    *,
    db_path: Path,
    keywords: list[str] | None = None,
    delay_between_sec: float = 2.0,
    timeout_sec: float = 60.0,
) -> CTStats:
    init_db(db_path)
    kws = keywords or list(DEFAULT_KEYWORDS)
    stats = CTStats(keywords=len(kws))

    connector = aiohttp.TCPConnector(ssl=False)
    async with aiohttp.ClientSession(connector=connector) as session:
        results = await poll_keywords(
            kws,
            session=session,
            delay_between_sec=delay_between_sec,
            timeout_sec=timeout_sec,
        )

    with connect(db_path) as conn:
        for keyword, certs in results.items():
            stats.certs_total += len(certs)
            for cert in certs:
                cid = upsert_ct_certificate(
                    conn,
                    crt_sh_id=cert.crt_sh_id,
                    keyword=keyword,
                    common_name=cert.common_name,
                    name_value=cert.name_value,
                    issuer_name=cert.issuer_name,
                    not_before=cert.not_before,
                    not_after=cert.not_after,
                )
                if cid is None:
                    # Уже видели — domains всё равно дублировать не будем.
                    continue
                stats.certs_new += 1
                # keyword-фильтр в expand_domains: режем «случайные» SAN'ы
                # которые не содержат brand-keyword (вроде admin.foo.com
                # рядом с 1xbet--apk.com в том же сертификате).
                for dom in expand_domains(cert, keyword=keyword):
                    fresh = insert_ct_domain(conn, domain=dom, cert_id=cid)
                    if fresh:
                        stats.new_domains.add(dom)
                        stats.domains_new += 1
                        # Зарегистрируем как mention=1 в общем domains-репо,
                        # чтобы `tgambling domains` показывал в общем топе.
                        record_domain_seen(conn, domain=dom)
    log.info(
        "ct-poll done: kw=%d, certs=%d (new=%d), domains_new=%d",
        stats.keywords, stats.certs_total, stats.certs_new, stats.domains_new,
    )
    return stats
