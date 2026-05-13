"""Тесты на ручное добавление каналов и pipeline-интеграцию."""

from __future__ import annotations

from pathlib import Path

import pytest

from tgambling.storage import (
    connect,
    init_db,
    insert_manual_channel,
    list_manual_channels,
)


def test_insert_manual_channel_by_username(tmp_path: Path) -> None:
    db = tmp_path / "test.db"
    init_db(db)
    with connect(db) as conn:
        local_id = insert_manual_channel(
            conn,
            tg_id=None,
            username="vavada_official",
            title="VAVADA Official",
            added_by="manual",
        )
        assert local_id > 0
        rows = list_manual_channels(conn)
        assert len(rows) == 1
        assert rows[0]["username"] == "vavada_official"


def test_insert_manual_channel_idempotent(tmp_path: Path) -> None:
    """Повторный insert по тому же username не дублирует строку."""
    db = tmp_path / "test.db"
    init_db(db)
    with connect(db) as conn:
        id1 = insert_manual_channel(conn, tg_id=None, username="foo_chan")
        id2 = insert_manual_channel(conn, tg_id=None, username="foo_chan")
        assert id1 == id2
        # Регистр не должен порождать дубль (синтетический tg_id берётся от lower).
        id3 = insert_manual_channel(conn, tg_id=None, username="FOO_CHAN")
        assert id3 == id1
        # При этом sha-id для разных usernames — разные.
        id4 = insert_manual_channel(conn, tg_id=None, username="bar_chan")
        assert id4 != id1


def test_insert_manual_channel_requires_username_when_no_tgid(tmp_path: Path) -> None:
    db = tmp_path / "test.db"
    init_db(db)
    with connect(db) as conn:
        with pytest.raises(ValueError):
            insert_manual_channel(conn, tg_id=None, username=None)


def test_list_manual_filters_by_added_by(tmp_path: Path) -> None:
    """list_manual_channels возвращает только manual/fwd_graph/ct_reverse."""
    db = tmp_path / "test.db"
    init_db(db)
    with connect(db) as conn:
        # discovery-канал (через прямой insert) — НЕ должен попадать.
        conn.execute(
            "INSERT INTO channels (tg_id, username, title, first_seen_at, added_by) "
            "VALUES (999, 'discovered_chan', 't', '2026-01-01', 'discovery')"
        )
        insert_manual_channel(conn, tg_id=None, username="manual_chan", added_by="manual")
        insert_manual_channel(conn, tg_id=None, username="fwd_chan", added_by="fwd_graph")

        rows = list_manual_channels(conn)
        usernames = {r["username"] for r in rows}
        assert usernames == {"manual_chan", "fwd_chan"}


def test_pipeline_includes_manual_channels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """run_crawl должен после discovery-цикла также скрейпить manual-каналы."""
    import asyncio
    import datetime as dt

    from tgambling.config import Config
    from tgambling.discovery.base import DiscoveredChannel, DiscoveredMessage
    from tgambling.pipeline import run_crawl

    db = tmp_path / "test.db"
    init_db(db)
    with connect(db) as conn:
        insert_manual_channel(conn, tg_id=None, username="manual_target", added_by="manual")

    # Минимальный fake-source: возвращает manual_target при поиске «manual_target».
    class FakeSource:
        name = "fake"

        def __init__(self) -> None:
            self.calls: list[str] = []

        async def find_channels(self, query: str, limit: int) -> list[DiscoveredChannel]:
            self.calls.append(query)
            if query == "manual_target":
                return [DiscoveredChannel(
                    tg_id=42,
                    username="manual_target",
                    title="Manual Target",
                )]
            return []  # никаких discovery-результатов

        async def fetch_messages(self, channel: DiscoveredChannel, limit: int):
            yield DiscoveredMessage(
                tg_msg_id=1,
                posted_at=dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc),
                text="check this http://test-mirror.bet",
            )

        async def aclose(self) -> None:
            return None

    # Минимальная конфигурация с пустым seed.
    monkeypatch.setattr(Config, "load", classmethod(
        lambda cls, *a, **kw: _make_cfg(db, tmp_path)
    ))
    cfg = Config.load()

    source = FakeSource()
    stats = asyncio.run(run_crawl(source=source, config=cfg))

    assert stats.manual_channels_scraped == 1
    assert stats.manual_channels_unresolved == 0
    # Канал из БД был использован → find_channels('manual_target') был вызван.
    assert "manual_target" in source.calls


def _make_cfg(db_path: Path, seeds_dir: Path):
    """Хелпер: собрать минимальную Config с пустым seeds."""
    import yaml

    from tgambling.config import Config, Seeds

    seeds_path = seeds_dir / "seed.yml"
    seeds_path.write_text(yaml.safe_dump({"brands": {}}))
    return Config(
        tg_api_id=None,
        tg_api_hash=None,
        tg_phone=None,
        tg_session_name="t",
        accounts_root=Path("accounts"),
        messages_per_channel=10,
        channels_per_query=5,
        request_delay_sec=0.0,
        db_path=db_path,
        seeds_path=seeds_path,
        log_level="WARNING",
        seeds=Seeds(brands={}),
    )
