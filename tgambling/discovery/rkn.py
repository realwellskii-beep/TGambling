"""RKN-чекер: проверка наших доменов против реестра zapret-info/z-i.

Зачем: реестр заблокированных доменов РФ — открытый, лежит на GitHub в виде
CSV. Скачиваем дамп, парсим, для каждого нашего домена смотрим:

  1. exact match (`example.com` в дампе),
  2. wildcard match (`*.example.com` в дампе → блокирует все сабдомены),
  3. parent match (если родительский домен `example.com` в дампе → его сабдомен
     тоже эффективно заблокирован).

Дамп — несколько мегабайт, разово скачать и закешировать в `data/runtime/`.
"""

from __future__ import annotations

import csv
import gzip
import logging
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.request import urlopen

log = logging.getLogger(__name__)

# Свежий мастер-дамп ~26MB gzipped. URL стабильный — github-raw на ветку master.
RKN_DUMP_URL = "https://raw.githubusercontent.com/zapret-info/z-i/master/dump.csv.gz"

# По умолчанию: каждые 6 часов рескачиваем дамп. РКН обновляется ~5 раз/сутки.
RKN_CACHE_TTL_SEC = 6 * 3600


@dataclass(frozen=True)
class RknIndex:
    """Парсенный RKN-реестр в памяти."""

    exact: frozenset[str]
    wildcard: frozenset[str]

    def is_blocked(self, domain: str) -> tuple[bool, str]:
        """Вернуть `(blocked, reason)`.

        reason: ``""`` если не заблокирован; иначе:
          - ``"exact"`` — точное совпадение,
          - ``"wildcard-self"`` — наш домен сам в реестре как ``*.X``,
          - ``"wildcard:*.X"`` — родительский ``X`` заблокирован wildcard'ом,
          - ``"parent:X"`` — родительский ``X`` заблокирован exact-записью.
        """
        d = domain.lower().strip()
        if d in self.exact:
            return True, "exact"
        if d in self.wildcard:
            return True, "wildcard-self"
        parts = d.split(".")
        for i in range(1, len(parts)):
            parent = ".".join(parts[i:])
            if parent in self.wildcard:
                return True, f"wildcard:*.{parent}"
            if parent in self.exact:
                return True, f"parent:{parent}"
        return False, ""


def download_rkn_dump(dst_path: Path, *, ttl_sec: int = RKN_CACHE_TTL_SEC) -> Path:
    """Скачать `dump.csv.gz` если его нет или он старее TTL. Вернуть path к gz."""
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    if dst_path.exists():
        age = time.time() - dst_path.stat().st_mtime
        if age < ttl_sec:
            log.info("RKN dump cached (age %d sec, ttl %d)", int(age), ttl_sec)
            return dst_path
    log.info("downloading RKN dump → %s", dst_path)
    with urlopen(RKN_DUMP_URL, timeout=60) as r, dst_path.open("wb") as f:
        f.write(r.read())
    return dst_path


def load_rkn_index(dump_gz_path: Path) -> RknIndex:
    """Разобрать gzip-CSV и собрать индексы exact/wildcard."""
    csv.field_size_limit(sys.maxsize)
    exact: set[str] = set()
    wildcard: set[str] = set()
    with gzip.open(dump_gz_path, "rt", encoding="utf-8", errors="replace") as f:
        f.readline()  # "Updated: ..."
        for line in f:
            parts = line.split(";", 3)
            if len(parts) < 2 or not parts[1]:
                continue
            for raw in parts[1].split("|"):
                d = raw.strip().lower()
                if not d:
                    continue
                if d.startswith("*."):
                    wildcard.add(d[2:])
                else:
                    exact.add(d)
    log.info("RKN index loaded: %d exact, %d wildcard", len(exact), len(wildcard))
    return RknIndex(exact=frozenset(exact), wildcard=frozenset(wildcard))


@dataclass
class RknStats:
    total: int = 0
    blocked: int = 0
    updated: int = 0


def run_rkn_check(
    *,
    db_path: Path,
    cache_dir: Path,
    ttl_sec: int = RKN_CACHE_TTL_SEC,
) -> RknStats:
    """Прогнать RKN-чек по всем доменам в `domains`-таблице."""
    from tgambling.storage import connect, init_db

    init_db(db_path)
    dump_path = cache_dir / "rkn_dump.csv.gz"
    download_rkn_dump(dump_path, ttl_sec=ttl_sec)
    index = load_rkn_index(dump_path)

    stats = RknStats()
    with connect(db_path) as conn:
        # Колонки rkn_* должны существовать — миграция ниже в storage.
        rows = list(conn.execute("SELECT domain, rkn_blocked FROM domains"))
        stats.total = len(rows)
        for row in rows:
            d: str = row["domain"]
            blocked, reason = index.is_blocked(d)
            new_flag = "yes" if blocked else "no"
            if new_flag != row["rkn_blocked"]:
                stats.updated += 1
            if blocked:
                stats.blocked += 1
            conn.execute(
                "UPDATE domains SET rkn_blocked = ?, rkn_reason = ?, rkn_checked_at = "
                "strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now') WHERE domain = ?",
                (new_flag, reason, d),
            )
    log.info(
        "rkn-check: %d total, %d blocked, %d updated",
        stats.total,
        stats.blocked,
        stats.updated,
    )
    return stats


def check_domains_batch(domains: list[str], index: RknIndex) -> list[dict[str, str]]:
    """Чистая функция: вернуть список dict'ов с domain/blocked/reason."""
    out = []
    for d in domains:
        blocked, reason = index.is_blocked(d)
        out.append({"domain": d, "rkn_blocked": "yes" if blocked else "no", "rkn_reason": reason})
    return out


def cleanup_test_only(conn: sqlite3.Connection) -> None:
    """Очистить rkn_* колонки. Используется только в тестах."""
    conn.execute("UPDATE domains SET rkn_blocked = NULL, rkn_reason = NULL, rkn_checked_at = NULL")
