"""SQLite-хранилище для каналов, постов и извлечённых URL.

На v1 хватает SQLite: всё помещается в один файл, простой бэкап.
Когда станет тесно (1М+ сообщений / нужны конкурентные writer'ы) —
мигрируем на Postgres; схема уже спроектирована совместимо.

Таблицы:
  channels        — один канал TG, уникален по `tg_id`.
  channel_brands  — связь канал↔бренд (по какому seed-запросу найден).
  messages        — один пост канала, уникален по (channel_id, tg_msg_id).
  extracted_urls  — все URL из всех постов, уникален по (message_id, url).
  domains         — агрегированный реестр доменов (нормализованный host).

Все DDL идемпотентны (CREATE TABLE IF NOT EXISTS).
"""

from __future__ import annotations

import datetime as dt
import logging
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    tg_id           INTEGER NOT NULL UNIQUE,
    username        TEXT,
    title           TEXT,
    about           TEXT,
    participants    INTEGER,
    first_seen_at   TEXT NOT NULL,
    last_scraped_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_channels_username ON channels(username);

CREATE TABLE IF NOT EXISTS channel_brands (
    channel_id  INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    brand       TEXT    NOT NULL,
    query       TEXT    NOT NULL,
    found_at    TEXT    NOT NULL,
    PRIMARY KEY (channel_id, brand, query)
);

CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id  INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    tg_msg_id   INTEGER NOT NULL,
    posted_at   TEXT,
    text        TEXT,
    fwd_from    TEXT,
    UNIQUE (channel_id, tg_msg_id)
);

CREATE INDEX IF NOT EXISTS idx_messages_channel ON messages(channel_id);

CREATE TABLE IF NOT EXISTS extracted_urls (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id      INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    url             TEXT    NOT NULL,
    domain          TEXT    NOT NULL,
    host            TEXT    NOT NULL,
    -- v0.1.4: shortlink-resolve. Заполняется командой `tgambling resolve`.
    resolved_url      TEXT,
    resolved_domain   TEXT,
    resolved_host     TEXT,
    resolved_status   TEXT,    -- ok | err_timeout | err_status | err_loop | err_other
    resolved_at       TEXT,
    resolve_attempts  INTEGER NOT NULL DEFAULT 0,
    UNIQUE (message_id, url)
);

CREATE INDEX IF NOT EXISTS idx_urls_domain ON extracted_urls(domain);
CREATE INDEX IF NOT EXISTS idx_urls_host   ON extracted_urls(host);
-- Индекс на resolved_domain создаётся в _apply_migrations, потому что
-- на старых базах сама колонка появляется ALTER TABLE'ом.

CREATE TABLE IF NOT EXISTS ct_certificates (
    -- v0.2.0: Certificate Transparency logs (crt.sh).
    -- Один сертификат — одна строка. SANs (name_value) хранятся как-есть
    -- многострочно, разворачиваются в ct_domains отдельно.
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    crt_sh_id       INTEGER NOT NULL UNIQUE,
    keyword         TEXT NOT NULL,
    common_name     TEXT,
    name_value      TEXT NOT NULL,
    issuer_name     TEXT,
    not_before      TEXT,
    not_after       TEXT,
    first_seen_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ct_keyword ON ct_certificates(keyword);

CREATE TABLE IF NOT EXISTS ct_domains (
    -- Развёрнутый плоский индекс: один (domain, cert_id) на строку.
    -- Один и тот же домен может попасть в несколько сертификатов; UNIQUE
    -- гарантирует, что мы не дублируем при повторных пуллах.
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    domain          TEXT NOT NULL,
    cert_id         INTEGER NOT NULL REFERENCES ct_certificates(id) ON DELETE CASCADE,
    first_seen_at   TEXT NOT NULL,
    UNIQUE(domain, cert_id)
);
CREATE INDEX IF NOT EXISTS idx_ct_domain ON ct_domains(domain);

CREATE TABLE IF NOT EXISTS domains (
    domain          TEXT PRIMARY KEY,
    first_seen_at   TEXT NOT NULL,
    last_seen_at    TEXT NOT NULL,
    mention_count   INTEGER NOT NULL DEFAULT 0
);
"""


@dataclass(frozen=True)
class ChannelRow:
    id: int
    tg_id: int
    username: str | None
    title: str | None
    about: str | None
    participants: int | None


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.executescript(_SCHEMA)
        _apply_migrations(conn)


# Список (table, column, ddl-tail) для лёгких миграций без alembic.
# CREATE TABLE IF NOT EXISTS уже не добавляет колонки, поэтому ALTER'имся
# идемпотентно через PRAGMA table_info.
_COLUMN_MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    ("extracted_urls", "resolved_url",     "TEXT"),
    ("extracted_urls", "resolved_domain",  "TEXT"),
    ("extracted_urls", "resolved_host",    "TEXT"),
    ("extracted_urls", "resolved_status",  "TEXT"),
    ("extracted_urls", "resolved_at",      "TEXT"),
    ("extracted_urls", "resolve_attempts", "INTEGER NOT NULL DEFAULT 0"),
    # v0.3.0: rkn + dns статус прямо в `domains`-таблице, чтобы UI мог
    # делать сортировки/фильтры без JOIN'ов и подзапросов.
    ("domains", "rkn_blocked",    "TEXT"),
    ("domains", "rkn_reason",     "TEXT"),
    ("domains", "rkn_checked_at", "TEXT"),
    ("domains", "dns_status",     "TEXT"),
    ("domains", "dns_ips",        "TEXT"),
    ("domains", "dns_checked_at", "TEXT"),
    # v0.3.2: разметка происхождения канала.
    # discovery = найден через global-search по бренду.
    # manual    = добавлен вручную через CLI/UI.
    # fwd_graph = добавлен из fwd_from/mention/joinlink в сообщении.
    # ct_reverse= добавлен из reverse-search по домену из CT-логов.
    ("channels", "added_by",      "TEXT NOT NULL DEFAULT 'discovery'"),
    ("channels", "added_at",      "TEXT"),
)


def _apply_migrations(conn: sqlite3.Connection) -> None:
    """Добавить недостающие колонки в существующие таблицы (без alembic)."""
    for table, column, ddl in _COLUMN_MIGRATIONS:
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            log.info("Migrating %s: add column %s %s", table, column, ddl)
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_urls_resolved_domain "
        "ON extracted_urls(resolved_domain)"
    )


@contextmanager
def connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Контекст-менеджер: открывает соединение и гарантирует commit/close."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def upsert_channel(
    conn: sqlite3.Connection,
    *,
    tg_id: int,
    username: str | None,
    title: str | None,
    about: str | None,
    participants: int | None,
) -> int:
    """Вставить или обновить канал. Возвращает локальный `channels.id`."""
    now = _now_iso()
    cur = conn.execute(
        """
        INSERT INTO channels (tg_id, username, title, about, participants, first_seen_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(tg_id) DO UPDATE SET
            username = excluded.username,
            title    = excluded.title,
            about    = excluded.about,
            participants = excluded.participants
        RETURNING id
        """,
        (tg_id, username, title, about, participants, now),
    )
    row = cur.fetchone()
    return int(row[0])


def mark_brand_match(
    conn: sqlite3.Connection,
    *,
    channel_id: int,
    brand: str,
    query: str,
) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO channel_brands (channel_id, brand, query, found_at)
        VALUES (?, ?, ?, ?)
        """,
        (channel_id, brand, query, _now_iso()),
    )


def mark_channel_scraped(conn: sqlite3.Connection, *, channel_id: int) -> None:
    conn.execute(
        "UPDATE channels SET last_scraped_at = ? WHERE id = ?",
        (_now_iso(), channel_id),
    )


def insert_message(
    conn: sqlite3.Connection,
    *,
    channel_id: int,
    tg_msg_id: int,
    posted_at: dt.datetime | None,
    text: str | None,
    fwd_from: str | None,
) -> int | None:
    """Вставить пост; вернёт `messages.id` или None если такой пост уже есть."""
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO messages (channel_id, tg_msg_id, posted_at, text, fwd_from)
        VALUES (?, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            channel_id,
            tg_msg_id,
            posted_at.isoformat(timespec="seconds") if posted_at else None,
            text,
            fwd_from,
        ),
    )
    row = cur.fetchone()
    return int(row[0]) if row else None


def insert_urls(
    conn: sqlite3.Connection,
    *,
    message_id: int,
    urls: Iterable[tuple[str, str, str]],
) -> int:
    """Сохранить извлечённые URL для сообщения.

    `urls` — итератор кортежей `(url, domain, host)`. Возвращает кол-во
    реально вставленных строк (дубликаты по UNIQUE игнорируются).
    """
    inserted = 0
    now = _now_iso()
    for url, domain, host in urls:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO extracted_urls (message_id, url, domain, host)
            VALUES (?, ?, ?, ?)
            """,
            (message_id, url, domain, host),
        )
        if cur.rowcount > 0:
            inserted += 1
            conn.execute(
                """
                INSERT INTO domains (domain, first_seen_at, last_seen_at, mention_count)
                VALUES (?, ?, ?, 1)
                ON CONFLICT(domain) DO UPDATE SET
                    last_seen_at  = excluded.last_seen_at,
                    mention_count = domains.mention_count + 1
                """,
                (domain, now, now),
            )
    return inserted


def pending_resolves(
    conn: sqlite3.Connection,
    *,
    shortener_domains: Iterable[str],
    limit: int,
) -> list[sqlite3.Row]:
    """Найти URL'ы, чей домен — сокращалка, и которые ещё не resolve'нуты.

    Не блокируем по resolve_attempts здесь — это делает вызывающая сторона,
    выбирая попытать снова или нет. Возвращаем уникальные URL (через DISTINCT
    по url), потому что один и тот же bit.ly-линк может быть в N сообщений,
    а размотать его надо один раз.
    """
    domains_list = list(shortener_domains)
    if not domains_list:
        return []
    placeholders = ",".join(["?"] * len(domains_list))
    return list(
        conn.execute(
            f"""
            SELECT MIN(id) AS id, url, domain, MIN(resolve_attempts) AS attempts
              FROM extracted_urls
             WHERE domain IN ({placeholders})
               AND resolved_url IS NULL
             GROUP BY url
             ORDER BY attempts ASC, id ASC
             LIMIT ?
            """,
            (*domains_list, limit),
        )
    )


def record_domain_seen(
    conn: sqlite3.Connection,
    *,
    domain: str,
    increment: int = 1,
) -> None:
    """Зарегистрировать упоминание домена в `domains` (idempotent).

    Используется для casino-mirror'ов, открытых в hops при resolve'е
    (промежуточные редиректы — каждый из них кандидат на mirror-домен).
    """
    if not domain:
        return
    now = _now_iso()
    conn.execute(
        """
        INSERT INTO domains (domain, first_seen_at, last_seen_at, mention_count)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(domain) DO UPDATE SET
            last_seen_at  = excluded.last_seen_at,
            mention_count = domains.mention_count + excluded.mention_count
        """,
        (domain, now, now, increment),
    )


def write_resolve_result(
    conn: sqlite3.Connection,
    *,
    url: str,
    status: str,
    resolved_url: str | None,
    resolved_domain: str | None,
    resolved_host: str | None,
) -> int:
    """Записать результат resolve по всем строкам с этим URL.

    Возвращает количество обновлённых строк (= число extracted_urls с этим
    URL, обычно ≥1, если один shortlink упоминался в N сообщениях).

    Обновление таблицы `domains` происходит отдельно через
    record_domain_seen (вызывающий учитывает и промежуточные hops).
    """
    now = _now_iso()
    cur = conn.execute(
        """
        UPDATE extracted_urls
           SET resolved_url    = ?,
               resolved_domain = ?,
               resolved_host   = ?,
               resolved_status = ?,
               resolved_at     = ?,
               resolve_attempts = resolve_attempts + 1
         WHERE url = ?
        """,
        (resolved_url, resolved_domain, resolved_host, status, now, url),
    )
    return cur.rowcount


def upsert_ct_certificate(
    conn: sqlite3.Connection,
    *,
    crt_sh_id: int,
    keyword: str,
    common_name: str | None,
    name_value: str,
    issuer_name: str | None,
    not_before: str | None,
    not_after: str | None,
) -> int | None:
    """Сохранить сертификат, если ещё не видели.

    Возвращает локальный `id` для свежей записи или None, если такой
    crt_sh_id уже есть в БД (значит мы уже расширяли его SAN'ы прошлый раз).
    """
    now = _now_iso()
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO ct_certificates
            (crt_sh_id, keyword, common_name, name_value,
             issuer_name, not_before, not_after, first_seen_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (crt_sh_id, keyword, common_name, name_value,
         issuer_name, not_before, not_after, now),
    )
    if cur.rowcount == 0:
        return None
    return cur.lastrowid


def insert_ct_domain(
    conn: sqlite3.Connection,
    *,
    domain: str,
    cert_id: int,
) -> bool:
    """Зарегистрировать домен в ct_domains. True если строка свежая."""
    now = _now_iso()
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO ct_domains (domain, cert_id, first_seen_at)
        VALUES (?, ?, ?)
        """,
        (domain, cert_id, now),
    )
    return cur.rowcount > 0


def top_domains(conn: sqlite3.Connection, *, limit: int = 50) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            """
            SELECT domain, mention_count, first_seen_at, last_seen_at
              FROM domains
             ORDER BY mention_count DESC
             LIMIT ?
            """,
            (limit,),
        )
    )


def insert_manual_channel(
    conn: sqlite3.Connection,
    *,
    tg_id: int | None,
    username: str | None,
    title: str | None = None,
    about: str | None = None,
    participants: int | None = None,
    added_by: str = "manual",
) -> int:
    """Зарегистрировать канал, добавленный вручную / из fwd-графа.

    Если `tg_id` неизвестен (нет реального TG-id, только @username), используем
    отрицательный синтетический id (sha1(username) → int < 0). При первом
    реальном `crawl`-проходе он будет заменён настоящим через ``upsert_channel``,
    matching by `username`.
    """
    now = _now_iso()
    if tg_id is None:
        if not username:
            raise ValueError("Either tg_id or username must be provided")
        # Синтетический отрицательный id, стабильный по username.
        import hashlib
        h = hashlib.sha1(username.lower().encode("utf-8")).hexdigest()
        tg_id = -(int(h[:14], 16) & 0x7FFFFFFFFFFFFFFF)

    cur = conn.execute(
        """
        INSERT INTO channels (tg_id, username, title, about, participants,
                              first_seen_at, added_by, added_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(tg_id) DO UPDATE SET
            username = COALESCE(excluded.username, channels.username),
            title    = COALESCE(excluded.title, channels.title),
            added_by = excluded.added_by,
            added_at = COALESCE(channels.added_at, excluded.added_at)
        RETURNING id
        """,
        (tg_id, username, title, about, participants, now, added_by, now),
    )
    row = cur.fetchone()
    return int(row[0])


def list_manual_channels(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Каналы, добавленные НЕ через TG-discovery-search.

    Включает: `manual` (вручную из CLI/UI), `lyzem` (через скрейп
    Lyzem.com), `fwd_graph` (из forward'ов сообщений), `ct_reverse`
    (reverse-search по доменам CT-логов). Pipeline должен скрейпить
    их при каждом `tgambling crawl`-проходе, даже если по brand-query
    в TG-search они не вернулись.
    """
    return list(conn.execute(
        "SELECT id, tg_id, username, title FROM channels "
        "WHERE added_by IN ('manual', 'lyzem', 'fwd_graph', 'ct_reverse') "
        "ORDER BY added_at DESC NULLS LAST"
    ))


def channels_overview(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            """
            SELECT c.id, c.tg_id, c.username, c.title, c.participants,
                   c.last_scraped_at,
                   (SELECT COUNT(*) FROM messages m WHERE m.channel_id = c.id) AS n_messages,
                   (SELECT COUNT(DISTINCT eu.domain)
                      FROM messages m
                      JOIN extracted_urls eu ON eu.message_id = m.id
                     WHERE m.channel_id = c.id) AS n_domains,
                   (SELECT GROUP_CONCAT(DISTINCT cb.brand)
                      FROM channel_brands cb WHERE cb.channel_id = c.id) AS brands
              FROM channels c
             ORDER BY n_domains DESC, c.participants DESC
            """
        )
    )
