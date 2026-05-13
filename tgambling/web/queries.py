"""SQL-выборки для UI. Чисто read-only."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class DashboardStats:
    total_domains: int
    total_channels: int
    total_messages: int
    total_urls: int
    tg_only: int
    ct_only: int
    overlap: int
    rkn_blocked: int
    rkn_unchecked: int
    dns_alive: int
    dns_dead: int
    dns_unchecked: int
    threat: int
    # «За последние N дней» — новые домены и сколько из них в РКН.
    new_24h: int
    new_24h_blocked: int
    new_7d: int
    new_7d_blocked: int
    new_30d: int
    new_30d_blocked: int


def dashboard_stats(conn: sqlite3.Connection) -> DashboardStats:
    def _one(sql: str, *args: Any) -> int:
        return conn.execute(sql, args).fetchone()[0] or 0

    total_domains = _one("SELECT COUNT(*) FROM domains")
    total_channels = _one("SELECT COUNT(*) FROM channels")
    total_messages = _one("SELECT COUNT(*) FROM messages")
    total_urls = _one("SELECT COUNT(*) FROM extracted_urls")

    # tg/ct membership.
    tg_domains_q = (
        "SELECT DISTINCT domain FROM extracted_urls WHERE domain IS NOT NULL "
        "UNION SELECT DISTINCT resolved_domain FROM extracted_urls WHERE resolved_domain IS NOT NULL"
    )
    ct_domains_q = "SELECT DISTINCT domain FROM ct_domains"

    tg = {r[0] for r in conn.execute(tg_domains_q)}
    ct = {r[0] for r in conn.execute(ct_domains_q)}
    overlap = len(tg & ct)
    tg_only = len(tg - ct)
    ct_only = len(ct - tg)

    rkn_blocked = _one("SELECT COUNT(*) FROM domains WHERE rkn_blocked = 'yes'")
    rkn_unchecked = _one("SELECT COUNT(*) FROM domains WHERE rkn_blocked IS NULL")

    dns_alive = _one("SELECT COUNT(*) FROM domains WHERE dns_status = 'alive'")
    dns_dead = _one(
        "SELECT COUNT(*) FROM domains WHERE dns_status IN ('nxdomain','no_a_record')"
    )
    dns_unchecked = _one("SELECT COUNT(*) FROM domains WHERE dns_status IS NULL")

    threat = _one(
        "SELECT COUNT(*) FROM domains "
        "WHERE dns_status = 'alive' AND (rkn_blocked = 'no' OR rkn_blocked IS NULL)"
    )

    # Окна 24h / 7d / 30d по first_seen_at + статус РКН.
    def _new_window(days: float) -> tuple[int, int]:
        cutoff_sql = f"datetime('now', '-{days} days')"
        total_n = _one(
            f"SELECT COUNT(*) FROM domains WHERE first_seen_at >= {cutoff_sql}"
        )
        blocked_n = _one(
            f"SELECT COUNT(*) FROM domains "
            f"WHERE first_seen_at >= {cutoff_sql} AND rkn_blocked = 'yes'"
        )
        return total_n, blocked_n

    new_24h, new_24h_blocked = _new_window(1)
    new_7d, new_7d_blocked = _new_window(7)
    new_30d, new_30d_blocked = _new_window(30)

    return DashboardStats(
        total_domains=total_domains,
        total_channels=total_channels,
        total_messages=total_messages,
        total_urls=total_urls,
        tg_only=tg_only,
        ct_only=ct_only,
        overlap=overlap,
        rkn_blocked=rkn_blocked,
        rkn_unchecked=rkn_unchecked,
        dns_alive=dns_alive,
        dns_dead=dns_dead,
        dns_unchecked=dns_unchecked,
        threat=threat,
        new_24h=new_24h,
        new_24h_blocked=new_24h_blocked,
        new_7d=new_7d,
        new_7d_blocked=new_7d_blocked,
        new_30d=new_30d,
        new_30d_blocked=new_30d_blocked,
    )


def list_domains(
    conn: sqlite3.Connection,
    *,
    search: str | None = None,
    source: str | None = None,   # "tg" | "ct" | "both" | "orphan"
    rkn: str | None = None,      # "yes" | "no" | "unknown"
    dns: str | None = None,      # "alive" | "dead" | "unknown"
    brand: str | None = None,
    from_date: str | None = None,  # ISO-date, фильтр по first_seen_at >= ...
    to_date: str | None = None,    # ISO-date, фильтр по first_seen_at < ...
    limit: int = 100,
    offset: int = 0,
    sort: str = "mention_count_desc",
) -> tuple[list[sqlite3.Row], int]:
    """Возвращает (rows, total_matching).

    `source` определяет primary-источник:
      * ``tg``     — домен встречается в TG-сообщениях (в т.ч. tg+ct)
      * ``ct``     — домен только в CT-логах (если есть и tg, и ct, считается tg)
      * ``both``   — найден И там, и там (для аудита)
      * ``orphan`` — нет ни в tg, ни в ct (резолв-цепочки и пр.)

    Поля `primary_source` и `sources_all` появляются в каждой возвращённой
    строке — UI/экспорт должны брать primary_source как основной маркер.
    """
    tg_domains = {
        r[0] for r in conn.execute(
            "SELECT DISTINCT domain FROM extracted_urls WHERE domain IS NOT NULL "
            "UNION SELECT DISTINCT resolved_domain FROM extracted_urls "
            "WHERE resolved_domain IS NOT NULL"
        )
    }
    ct_domains = {r[0] for r in conn.execute("SELECT DISTINCT domain FROM ct_domains")}

    where: list[str] = []
    params: list[Any] = []

    if search:
        where.append("domain LIKE ?")
        params.append(f"%{search.lower()}%")

    # source-фильтр строим в SQL через IN-набор: иначе post-фильтр
    # сломает pagination и total.
    if source == "tg":
        eligible = tg_domains  # включая tg+ct (TG имеет приоритет)
    elif source == "ct":
        eligible = ct_domains - tg_domains  # только чистый CT
    elif source == "both":
        eligible = tg_domains & ct_domains
    elif source == "orphan":
        eligible = None  # построим ниже через NOT IN
    else:
        eligible = None  # без source-фильтра

    if eligible is not None:
        if not eligible:
            # Пустой набор → 0 результатов. SQLite не любит пустой IN ().
            return [], 0
        placeholders = ",".join("?" for _ in eligible)
        where.append(f"domain IN ({placeholders})")
        params.extend(sorted(eligible))
    elif source == "orphan":
        # NOT IN (tg ∪ ct)
        union = tg_domains | ct_domains
        if union:
            placeholders = ",".join("?" for _ in union)
            where.append(f"domain NOT IN ({placeholders})")
            params.extend(sorted(union))

    if rkn == "yes":
        where.append("rkn_blocked = 'yes'")
    elif rkn == "no":
        where.append("rkn_blocked = 'no'")
    elif rkn == "unknown":
        where.append("rkn_blocked IS NULL")

    if dns == "alive":
        where.append("dns_status = 'alive'")
    elif dns == "dead":
        where.append("dns_status IN ('nxdomain', 'no_a_record')")
    elif dns == "unknown":
        where.append("dns_status IS NULL")

    if from_date:
        where.append("first_seen_at >= ?")
        params.append(from_date)
    if to_date:
        where.append("first_seen_at < ?")
        params.append(to_date)

    sort_clause = {
        "mention_count_desc": "mention_count DESC, domain ASC",
        "mention_count_asc": "mention_count ASC, domain ASC",
        "domain_asc": "domain ASC",
        "first_seen_desc": "first_seen_at DESC",
        "last_seen_desc": "last_seen_at DESC",
    }.get(sort, "mention_count DESC, domain ASC")

    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    base = f"FROM domains {where_sql}"

    total = conn.execute(f"SELECT COUNT(*) {base}", params).fetchone()[0]

    rows = list(conn.execute(
        f"SELECT * {base} ORDER BY {sort_clause} LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ))

    # Аугментируем строки primary_source/sources_all/brand_hint.
    out = []
    for r in rows:
        d = r["domain"]
        in_tg = d in tg_domains
        in_ct = d in ct_domains
        if in_tg:
            primary = "tg"
        elif in_ct:
            primary = "ct"
        else:
            primary = "orphan"

        if brand:
            from tgambling.export import guess_brand
            if guess_brand(d) != brand:
                continue
        r_dict = dict(r)
        sources_all = []
        if in_tg:
            sources_all.append("tg")
        if in_ct:
            sources_all.append("ct")
        r_dict["primary_source"] = primary
        r_dict["sources_all"] = "+".join(sources_all) or "-"
        # Legacy-поле `source` — combined-строка (для обратной совместимости).
        r_dict["source"] = r_dict["sources_all"]
        from tgambling.export import guess_brand
        r_dict["brand_hint"] = guess_brand(d) or ""
        out.append(r_dict)

    return out, total


def list_channels(
    conn: sqlite3.Connection,
    *,
    limit: int = 100,
    offset: int = 0,
) -> list[sqlite3.Row]:
    return list(conn.execute(
        """
        SELECT c.id, c.tg_id, c.username, c.title, c.about, c.participants,
               c.first_seen_at, c.last_scraped_at,
               COALESCE(c.added_by, 'discovery') AS added_by,
               (SELECT COUNT(*) FROM messages m WHERE m.channel_id = c.id) AS message_count,
               (SELECT COUNT(*) FROM extracted_urls eu
                  JOIN messages m ON m.id = eu.message_id
                  WHERE m.channel_id = c.id) AS url_count,
               (SELECT GROUP_CONCAT(DISTINCT brand) FROM channel_brands cb
                  WHERE cb.channel_id = c.id) AS brands
          FROM channels c
         ORDER BY message_count DESC, c.id DESC
         LIMIT ? OFFSET ?
        """,
        (limit, offset),
    ))


def domain_detail(conn: sqlite3.Connection, domain: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM domains WHERE domain = ?", (domain,)).fetchone()
    if not row:
        return None

    mentions = list(conn.execute(
        """
        SELECT eu.url, eu.resolved_url, eu.resolved_status, m.posted_at,
               c.username AS channel_username, c.title AS channel_title
          FROM extracted_urls eu
          JOIN messages m ON m.id = eu.message_id
          JOIN channels c ON c.id = m.channel_id
         WHERE eu.domain = ? OR eu.resolved_domain = ?
         ORDER BY m.posted_at DESC NULLS LAST
         LIMIT 50
        """,
        (domain, domain),
    ))

    certs = list(conn.execute(
        """
        SELECT cc.id, cc.crt_sh_id, cc.keyword, cc.common_name, cc.issuer_name,
               cc.not_before, cc.not_after, cc.first_seen_at
          FROM ct_certificates cc
          JOIN ct_domains cd ON cd.cert_id = cc.id
         WHERE cd.domain = ?
         ORDER BY cc.not_before DESC
         LIMIT 20
        """,
        (domain,),
    ))

    from tgambling.export import guess_brand
    return {
        "row": dict(row),
        "brand_hint": guess_brand(domain) or "",
        "mentions": [dict(r) for r in mentions],
        "certs": [dict(r) for r in certs],
    }


def brand_breakdown(conn: sqlite3.Connection) -> list[tuple[str, int, int]]:
    """Возвращает [(brand, total, blocked), …] для дашборда."""
    from tgambling.export import guess_brand
    counts: dict[str, dict[str, int]] = {}
    for r in conn.execute("SELECT domain, rkn_blocked FROM domains"):
        b = guess_brand(r["domain"]) or "(unknown)"
        c = counts.setdefault(b, {"total": 0, "blocked": 0})
        c["total"] += 1
        if r["rkn_blocked"] == "yes":
            c["blocked"] += 1
    return sorted(
        ((b, c["total"], c["blocked"]) for b, c in counts.items()),
        key=lambda x: -x[1],
    )
