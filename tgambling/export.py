"""Экспорт собранного корпуса доменов в CSV.

Объединяет три источника в одну плоскую таблицу:
1. TG-каналы напрямую (extracted_urls.domain).
2. TG resolved через сокращалки (extracted_urls.resolved_domain).
3. CT-логи (ct_domains.domain).

Для каждого домена выводим:
- mention_count (суммарно в `domains`-агрегате),
- sources — список через `+`, в порядке `tg|tg_resolved|ct`,
- brand_hint — bool-набор брендов (1xbet/1win/mostbet/vavada/pinup/melbet/…)
  на основе регулярки по самому домену + keyword'а сертификата.
- first_seen_at / last_seen_at.
"""

from __future__ import annotations

import csv
import logging
import re
import sqlite3
from pathlib import Path

log = logging.getLogger(__name__)


# Регулярки для эвристического тэга бренда по самому домену.
# Порядок важен: первая сматчившаяся отдаёт label. Wildcard'ы из CT-keyword'ов
# тоже бьются здесь.
_BRAND_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("1xbet",     re.compile(r"\b1xbet|1xstavka|1xlite\b")),
    ("1win",      re.compile(r"\b1win|1wfqtr|1wilib|1wlmhc|1wnurc|1wyfyc|1wwmtv|1wzpdo|lkbb|lkhq|one-vv\d+\b")),
    ("mostbet",   re.compile(r"\bmostbet|mostbet[-_]\b")),
    ("vavada",    re.compile(r"\bvavada\b")),
    ("pinup",     re.compile(r"\bpin[-_]?up|pinup\b")),
    ("melbet",    re.compile(r"\bmelbet|mlbt\b")),
    ("leonbet",   re.compile(r"\bleon[-_]?bet|leonbet\b")),
    ("parimatch", re.compile(r"\bparimatch\b")),
    ("fonbet",    re.compile(r"\bfonbet\b")),
    ("betboom",   re.compile(r"\bbetboom\b")),
    ("marathon",  re.compile(r"\bmarathonbet\b")),
    ("refpa",     re.compile(r"\brefpa")),
]


def guess_brand(domain: str) -> str | None:
    """Эвристика: вернуть label бренда, если что-то узнали; иначе None."""
    d = domain.lower()
    for label, pat in _BRAND_PATTERNS:
        if pat.search(d):
            return label
    return None


def collect_export_rows(conn: sqlite3.Connection) -> list[dict[str, str]]:
    """Собрать плоскую таблицу со всеми доменами и их sources."""
    rows: dict[str, dict[str, str]] = {}

    # 1. Базовый агрегат: domains.mention_count.
    for r in conn.execute(
        "SELECT domain, mention_count, first_seen_at, last_seen_at FROM domains"
    ):
        rows[r["domain"]] = {
            "domain": r["domain"],
            "mention_count": str(r["mention_count"]),
            "first_seen_at": r["first_seen_at"] or "",
            "last_seen_at": r["last_seen_at"] or "",
            "sources": "",
            "brand_hint": guess_brand(r["domain"]) or "",
            "ct_keyword": "",
            "first_resolved_url": "",
        }

    # 2. Источник TG-raw (URL прямо из сообщения).
    for r in conn.execute(
        "SELECT DISTINCT domain FROM extracted_urls WHERE domain IS NOT NULL"
    ):
        d = r["domain"]
        if d in rows:
            _add_source(rows[d], "tg")

    # 3. Источник TG-resolved (URL из shortlink resolve).
    for r in conn.execute(
        """
        SELECT DISTINCT resolved_domain FROM extracted_urls
         WHERE resolved_domain IS NOT NULL
        """
    ):
        d = r["resolved_domain"]
        if d in rows:
            _add_source(rows[d], "tg_resolved")

    # 4. Источник CT-logs.
    for r in conn.execute(
        """
        SELECT cd.domain AS domain, GROUP_CONCAT(DISTINCT cc.keyword) AS kws
          FROM ct_domains cd
          JOIN ct_certificates cc ON cc.id = cd.cert_id
         GROUP BY cd.domain
        """
    ):
        d = r["domain"]
        if d in rows:
            _add_source(rows[d], "ct")
            rows[d]["ct_keyword"] = r["kws"] or ""

    # 5. Первая resolved_url для тех, у кого она есть.
    for r in conn.execute(
        """
        SELECT resolved_domain, MIN(resolved_url) AS u FROM extracted_urls
         WHERE resolved_url IS NOT NULL AND resolved_domain IS NOT NULL
         GROUP BY resolved_domain
        """
    ):
        d = r["resolved_domain"]
        if d in rows:
            rows[d]["first_resolved_url"] = r["u"] or ""

    out = list(rows.values())
    # Сортируем по mention_count убывающе, потом по domain для стабильности.
    out.sort(key=lambda x: (-int(x["mention_count"]), x["domain"]))
    return out


def _add_source(row: dict[str, str], source: str) -> None:
    existing = row["sources"].split("+") if row["sources"] else []
    if source not in existing:
        existing.append(source)
    row["sources"] = "+".join(existing)


CSV_FIELDS = (
    "domain",
    "brand_hint",
    "sources",
    "mention_count",
    "ct_keyword",
    "first_resolved_url",
    "first_seen_at",
    "last_seen_at",
)


def write_csv(rows: list[dict[str, str]], dst: Path) -> None:
    """Записать строки в CSV (UTF-8 + BOM, чтобы Excel понимал)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in CSV_FIELDS})


def summary_stats(rows: list[dict[str, str]]) -> dict[str, int]:
    """Сводка по экспорту: счётчики по источникам и брендам."""
    by_source: dict[str, int] = {}
    by_brand: dict[str, int] = {}
    for r in rows:
        src = r["sources"] or "(none)"
        by_source[src] = by_source.get(src, 0) + 1
        b = r["brand_hint"] or "(unknown)"
        by_brand[b] = by_brand.get(b, 0) + 1
    return {
        "total": len(rows),
        "by_source": by_source,  # type: ignore[dict-item]
        "by_brand": by_brand,  # type: ignore[dict-item]
    }
