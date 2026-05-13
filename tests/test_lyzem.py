"""Тесты Lyzem-discovery: парсер + runner."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from aioresponses import aioresponses

from tgambling.discovery.lyzem import _parse, search
from tgambling.discovery.lyzem_runner import run_lyzem_discover
from tgambling.storage import connect, init_db, list_manual_channels

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_parse_real_fixture() -> None:
    """Парсер должен корректно извлечь @username'ы из реального HTML."""
    html = (FIXTURES_DIR / "lyzem_search_vavada.html").read_text()
    results = list(_parse(html))
    # Реальный snapshot выдал 10 результатов на page=1, per-page=10.
    assert len(results) >= 5, f"expected >=5 results, got {len(results)}"

    usernames = {r.username for r in results}
    # vavada_casino и cvavada — стабильные «казинные» каналы, должны быть.
    assert "vavada_casino" in usernames
    # У каждого результата есть осмысленный title.
    for r in results:
        assert r.username
        assert isinstance(r.title, str)
        assert r.kind in ("channel", "group")


def test_parse_synthetic_minimal() -> None:
    """Минимальный синтетический HTML — точный матч одной карточки."""
    html = """
    <li class="search-result">
      <div class="search-result-type-wrapper" title="channel">
        <div class="search-result-type-img">
          <div class="search-channel"><span>channel</span></div>
        </div>
      </div>
      <div class="search-result-info">
        <p class="search-result-title">
          <a href="https://t.me/test_chan_123">Test Channel &amp; Casino</a>
        </p>
        <p class="search-result-descr">
          <a href="https://t.me/test_chan_123">Описание про casino</a>
        </p>
      </div>
    </li>
    """
    results = list(_parse(html))
    assert len(results) == 1
    r = results[0]
    assert r.kind == "channel"
    assert r.username == "test_chan_123"
    assert r.title == "Test Channel & Casino"
    assert "casino" in r.description


def test_search_with_mocked_http() -> None:
    """`search()` — полный async-цикл, HTTP замокан."""
    html = (FIXTURES_DIR / "lyzem_search_vavada.html").read_text()
    with aioresponses() as m:
        m.get(
            "https://lyzem.com/search?q=vavada&f=all&p=1&per-page=25",
            status=200,
            body=html,
        )
        # На второй странице — пусто (нет совпадений в HTML), парсер вернёт [].
        m.get(
            "https://lyzem.com/search?q=vavada&f=all&p=2&per-page=25",
            status=200,
            body="<html><body>no results</body></html>",
        )

        async def run():
            return await search("vavada", limit=50, max_pages=2, delay_sec=0)
        results, stats = asyncio.run(run())

    assert stats.pages_fetched in (1, 2)
    assert stats.dedup_results > 0
    usernames = {r.username for r in results}
    assert "vavada_casino" in usernames


def test_search_filters_reserved_usernames() -> None:
    """`joinchat`, `lyzembot` и т.п. не должны попадать в результаты."""
    html = """
    <li class="search-result">
      <div class="search-channel"><span>channel</span></div>
      <p class="search-result-title">
        <a href="https://t.me/joinchat">Junk</a>
      </p>
      <p class="search-result-descr"><a>x</a></p>
    </li>
    <li class="search-result">
      <div class="search-channel"><span>channel</span></div>
      <p class="search-result-title">
        <a href="https://t.me/real_chan">Real</a>
      </p>
      <p class="search-result-descr"><a>real</a></p>
    </li>
    """
    with aioresponses() as m:
        m.get(
            "https://lyzem.com/search?q=test&f=all&p=1&per-page=25",
            status=200,
            body=html,
        )
        m.get(
            "https://lyzem.com/search?q=test&f=all&p=2&per-page=25",
            status=200,
            body="",
        )

        async def run():
            return await search("test", limit=10, max_pages=2, delay_sec=0)
        results, _stats = asyncio.run(run())

    usernames = {r.username for r in results}
    assert "joinchat" not in usernames
    assert "real_chan" in usernames


def test_runner_inserts_lyzem_channels(tmp_path: Path) -> None:
    """run_lyzem_discover вставляет каналы в БД как `added_by='lyzem'`."""
    db = tmp_path / "test.db"
    init_db(db)

    html = (FIXTURES_DIR / "lyzem_search_vavada.html").read_text()

    with aioresponses() as m:
        # Только одна query → одна страница.
        m.get(
            "https://lyzem.com/search?q=vavada&f=all&p=1&per-page=25",
            status=200,
            body=html,
        )
        # Остальные страницы — пустые, чтобы пагинация быстро остановилась.
        for p in range(2, 5):
            m.get(
                f"https://lyzem.com/search?q=vavada&f=all&p={p}&per-page=25",
                status=200,
                body="",
            )

        async def run():
            return await run_lyzem_discover(
                db_path=db,
                queries=[("vavada", "vavada")],
                limit_per_query=25,
                max_pages=2,
                delay_sec=0,
            )
        stats = asyncio.run(run())

    assert stats.queries_run == 1
    assert stats.inserted > 0
    assert stats.unique_usernames > 0

    with connect(db) as conn:
        manual = list_manual_channels(conn)
    # Все должны быть added_by='lyzem' (но list_manual возвращает и lyzem-каналы).
    usernames = {r["username"] for r in manual}
    assert "vavada_casino" in usernames


def test_runner_skips_existing_discovery_channel(tmp_path: Path) -> None:
    """Если канал уже добавлен через discovery, lyzem не должен его перетереть."""
    db = tmp_path / "test.db"
    init_db(db)

    # Pre-seed: vavada_casino уже есть как discovery-канал.
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO channels (tg_id, username, title, first_seen_at, added_by) "
            "VALUES (12345, 'vavada_casino', 'Original', '2026-01-01', 'discovery')"
        )

    html = (FIXTURES_DIR / "lyzem_search_vavada.html").read_text()

    with aioresponses() as m:
        m.get(
            "https://lyzem.com/search?q=vavada&f=all&p=1&per-page=25",
            status=200,
            body=html,
        )
        for p in range(2, 5):
            m.get(
                f"https://lyzem.com/search?q=vavada&f=all&p={p}&per-page=25",
                status=200,
                body="",
            )

        async def run():
            return await run_lyzem_discover(
                db_path=db,
                queries=[("vavada", "vavada")],
                limit_per_query=25,
                max_pages=1,
                delay_sec=0,
            )
        stats = asyncio.run(run())

    assert stats.skipped_existing >= 1

    with connect(db) as conn:
        row = conn.execute(
            "SELECT title, added_by FROM channels WHERE username = 'vavada_casino'"
        ).fetchone()
    assert row["added_by"] == "discovery"
    assert row["title"] == "Original"


def test_runner_handles_http_failure_gracefully(tmp_path: Path) -> None:
    """HTTP 500 → query помечается failed, остальные обрабатываются."""
    db = tmp_path / "test.db"
    init_db(db)

    with aioresponses() as m:
        m.get(
            "https://lyzem.com/search?q=fail&f=all&p=1&per-page=25",
            status=500,
        )
        # Второй query успешен.
        html = """
        <li class="search-result">
          <div class="search-channel"><span>channel</span></div>
          <p class="search-result-title">
            <a href="https://t.me/good_chan">Good</a>
          </p>
          <p class="search-result-descr"><a>desc</a></p>
        </li>
        """
        m.get(
            "https://lyzem.com/search?q=ok&f=all&p=1&per-page=25",
            status=200,
            body=html,
        )
        for p in range(2, 5):
            m.get(
                f"https://lyzem.com/search?q=ok&f=all&p={p}&per-page=25",
                status=200,
                body="",
            )

        async def run():
            return await run_lyzem_discover(
                db_path=db,
                queries=[("brand_a", "fail"), ("brand_b", "ok")],
                limit_per_query=25,
                max_pages=1,
                delay_sec=0,
            )
        stats = asyncio.run(run())

    # Один query упал, второй прошёл.
    assert stats.inserted == 1
    assert stats.queries_run == 2


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
