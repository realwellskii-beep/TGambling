"""Оффлайн-источник на основе JSON-фикстуры.

Используется чтобы:
- тестировать pipeline без TG-сессии (CI, локальная разработка),
- демонстрировать структуру данных, ожидаемую от любого источника.

Формат фикстуры — см. `data/fixtures/sample_messages.json`.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import AsyncIterator
from pathlib import Path

from tgambling.discovery.base import DiscoveredChannel, DiscoveredMessage


class FixtureDiscovery:
    """Возвращает каналы/сообщения, заранее записанные в JSON."""

    name = "fixture"

    def __init__(self, fixture_path: Path) -> None:
        with fixture_path.open("r", encoding="utf-8") as f:
            self._data: dict = json.load(f)

    async def find_channels(self, query: str, limit: int) -> list[DiscoveredChannel]:
        """Вернуть каналы, у которых хотя бы один `match_queries` встречается в `query`.

        Семантика: фикстура декларирует «эти ключевые слова описывают канал»;
        матч происходит если поисковый запрос содержит хотя бы одно из этих
        ключевых слов (case-insensitive substring). Симметричное сравнение
        мы НЕ используем, чтобы избежать ложных совпадений типа
        `"casino" in "lex casino"` для канала с keyword=`"casino"`.
        """
        q = query.lower().strip()
        out: list[DiscoveredChannel] = []
        for ch in self._data.get("channels", []):
            match_queries = [s.lower() for s in ch.get("match_queries", [])]
            if any(mq in q for mq in match_queries):
                out.append(
                    DiscoveredChannel(
                        tg_id=int(ch["tg_id"]),
                        username=ch.get("username"),
                        title=ch.get("title"),
                        about=ch.get("about"),
                        participants=ch.get("participants"),
                    )
                )
                if len(out) >= limit:
                    break
        return out

    async def fetch_messages(
        self, channel: DiscoveredChannel, limit: int
    ) -> AsyncIterator[DiscoveredMessage]:
        for ch in self._data.get("channels", []):
            if int(ch["tg_id"]) != channel.tg_id:
                continue
            for i, m in enumerate(ch.get("messages", [])[:limit]):
                posted_at = (
                    dt.datetime.fromisoformat(m["posted_at"]) if m.get("posted_at") else None
                )
                yield DiscoveredMessage(
                    tg_msg_id=int(m.get("tg_msg_id", i + 1)),
                    posted_at=posted_at,
                    text=m.get("text"),
                    fwd_from=m.get("fwd_from"),
                )
            return

    async def aclose(self) -> None:
        return None
