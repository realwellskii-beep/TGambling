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
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id  INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    url         TEXT    NOT NULL,
    domain      TEXT    NOT NULL,
    host        TEXT    NOT NULL,
    UNIQUE (message_id, url)
);

CREATE INDEX IF NOT EXISTS idx_urls_domain ON extracted_urls(domain);
CREATE INDEX IF NOT EXISTS idx_urls_host   ON extracted_urls(host);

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
