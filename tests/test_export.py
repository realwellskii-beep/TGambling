"""Тесты экспорта корпуса в CSV."""

from __future__ import annotations

import csv
from pathlib import Path

from tgambling.export import (
    collect_export_rows,
    guess_brand,
    summary_stats,
    write_csv,
)
from tgambling.storage import (
    connect,
    init_db,
    insert_ct_domain,
    record_domain_seen,
    upsert_ct_certificate,
)


def test_guess_brand_basic() -> None:
    assert guess_brand("1xbet--apk.com") == "1xbet"
    assert guess_brand("vavada--zerkalo.xyz") == "vavada"
    assert guess_brand("pin-up--kazino.online") == "pinup"
    assert guess_brand("1wfqtr.life") == "1win"
    assert guess_brand("refpa47977.com") == "refpa"
    # Когда совпадение нечеткое — None.
    assert guess_brand("some-unrelated-site.com") is None


def _seed_db(db_path: Path) -> None:
    init_db(db_path)
    with connect(db_path) as conn:
        # Один домен только из TG (raw): добавляем через extracted_urls flow.
        # Здесь упрощённо — вставим вручную через таблицу messages.
        conn.execute(
            "INSERT INTO channels (tg_id, username, title, first_seen_at) "
            "VALUES (1, 'test', 'Test', '2026-01-01')"
        )
        conn.execute(
            "INSERT INTO messages (channel_id, tg_msg_id, posted_at, text) "
            "VALUES (1, 1, '2026-01-01', 'http://refpa47977.com')"
        )
        conn.execute(
            "INSERT INTO extracted_urls (message_id, url, domain, host) "
            "VALUES (1, 'http://refpa47977.com', 'refpa47977.com', 'refpa47977.com')"
        )
        # Домен из TG resolved.
        conn.execute(
            "INSERT INTO messages (channel_id, tg_msg_id, posted_at, text) "
            "VALUES (1, 2, '2026-01-01', 'https://clck.ru/abc')"
        )
        conn.execute(
            "INSERT INTO extracted_urls "
            "(message_id, url, domain, host, "
            " resolved_url, resolved_domain, resolved_host, resolved_status, resolved_at) "
            "VALUES (2, 'https://clck.ru/abc', 'clck.ru', 'clck.ru', "
            "        'https://1wfqtr.life/foo', '1wfqtr.life', '1wfqtr.life', 'ok', '2026-01-01')"
        )
        # Поднимем mention_count в domains:
        record_domain_seen(conn, domain="refpa47977.com", increment=5)
        record_domain_seen(conn, domain="1wfqtr.life", increment=3)
        # CT-cert + домен:
        cid = upsert_ct_certificate(
            conn,
            crt_sh_id=100,
            keyword="vavada",
            common_name="vavada--casino.ru",
            name_value="vavada--casino.ru\n*.vavada--casino.ru",
            issuer_name="LetsEncrypt",
            not_before="2026-01-01",
            not_after="2026-04-01",
        )
        assert cid is not None
        insert_ct_domain(conn, domain="vavada--casino.ru", cert_id=cid)
        record_domain_seen(conn, domain="vavada--casino.ru", increment=1)


def test_collect_export_rows_combines_sources(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    _seed_db(db)

    with connect(db) as conn:
        rows = collect_export_rows(conn)

    # У нас 4 уникальных домена в `domains`-репо:
    # refpa47977.com (TG), clck.ru (TG, не казино но всё равно есть),
    # 1wfqtr.life (TG-resolved), vavada--casino.ru (CT).
    by_domain = {r["domain"]: r for r in rows}
    assert "refpa47977.com" in by_domain
    assert by_domain["refpa47977.com"]["sources"] == "tg"
    assert by_domain["refpa47977.com"]["brand_hint"] == "refpa"

    assert "1wfqtr.life" in by_domain
    # 1wfqtr.life не появляется в extracted_urls.domain (там clck.ru),
    # но появляется в extracted_urls.resolved_domain.
    assert by_domain["1wfqtr.life"]["sources"] == "tg_resolved"
    assert by_domain["1wfqtr.life"]["brand_hint"] == "1win"
    assert by_domain["1wfqtr.life"]["first_resolved_url"] == "https://1wfqtr.life/foo"

    assert "vavada--casino.ru" in by_domain
    assert by_domain["vavada--casino.ru"]["sources"] == "ct"
    assert by_domain["vavada--casino.ru"]["brand_hint"] == "vavada"
    assert by_domain["vavada--casino.ru"]["ct_keyword"] == "vavada"


def test_write_csv_writes_utf8_bom(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    _seed_db(db)
    csv_path = tmp_path / "out" / "casino.csv"
    with connect(db) as conn:
        rows = collect_export_rows(conn)
    write_csv(rows, csv_path)

    # Файл создан и читается корректно csv-парсером.
    assert csv_path.exists()
    raw = csv_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "Expected UTF-8 BOM for Excel"
    with csv_path.open(encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        got = list(reader)
    domains_in_csv = {r["domain"] for r in got}
    assert "1wfqtr.life" in domains_in_csv
    assert "vavada--casino.ru" in domains_in_csv


def test_summary_stats_breakdown(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    _seed_db(db)
    with connect(db) as conn:
        rows = collect_export_rows(conn)
    stats = summary_stats(rows)
    assert stats["total"] == len(rows)
    assert "tg" in stats["by_source"]  # type: ignore[operator]
    assert "ct" in stats["by_source"]  # type: ignore[operator]
    assert "tg_resolved" in stats["by_source"]  # type: ignore[operator]
