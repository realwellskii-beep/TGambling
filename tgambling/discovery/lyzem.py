"""Lyzem.com — публичный TG-search-индексатор.

Используем как ВТОРОЙ источник discovery (бесплатная альтернатива TGStat).
Lyzem индексирует TG-каналы и группы по содержанию — мы дёргаем его HTML-поиском
по нашим brand-keyword'ам и складываем найденные @username'ы в БД с пометкой
`added_by='lyzem'`. Дальше pipeline (через Telethon) скрейпит их историю как
обычные manual-каналы.

Lyzem НЕ читает full-history каналов — он индексирует только заглавия,
описания и часть постов. Поэтому он годится только для discovery (нахождение
самих каналов), а контент мы по-прежнему тащим через Telethon из пула
аккаунтов.

Контракт URL'а (стабилен с 2019):

    https://lyzem.com/search?q=<query>&f=<type>&p=<page>&per-page=<n>

где ``f`` — фильтр типа (`all` / `channel` / `group`), ``p`` — номер страницы
(1-индексируемая), ``per-page`` — размер страницы (10, 25, 50, 100).
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Final

import aiohttp

log = logging.getLogger(__name__)

BASE_URL: Final[str] = "https://lyzem.com/search"

# Резервные TG-«username'ы», которые на самом деле системные (join-link,
# bot deeplinks и т.д.) — фильтруем их из результатов.
_RESERVED: Final[frozenset[str]] = frozenset({
    "joinchat", "addstickers", "addemoji", "share", "iv", "login",
    "proxy", "socks", "addtheme", "setlanguage", "confirmphone",
    "telegram", "telegramdesktop", "tdesktop", "lyzem", "lyzembot",
    "lyzemcom", "mlyzembot", "editorpost_bot",
})

# Парсер DOM (без BeautifulSoup — слишком тяжёлая зависимость для одного
# модуля). Lyzem рендерит результаты server-side, разметка стабильная.
# Каждый результат — это блок:
#
#   <li class="search-result">
#     ...
#     <div class="search-{channel|group}"><span>{channel|group}</span></div>
#     ...
#     <p class="search-result-title">
#       <a href="https://t.me/USERNAME">TITLE</a>
#     </p>
#     <p class="search-result-descr">
#       <a ...>DESCRIPTION</a>
#     </p>
#   </li>
_RESULT_RE: Final = re.compile(
    r'<li class="search-result">\s*'
    r'.*?<div class="search-(channel|group)">.*?'
    r'<p class="search-result-title">\s*'
    r'<a href="https://t\.me/([A-Za-z0-9_]{3,32})">\s*'
    r'([^<]*?)\s*</a>\s*</p>\s*'
    r'<p class="search-result-descr">\s*'
    r'<a[^>]*>\s*([^<]*?)\s*</a>',
    re.DOTALL,
)

USER_AGENT: Final[str] = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class LyzemResult:
    """Один результат поиска из Lyzem."""

    kind: str  # 'channel' | 'group'
    username: str
    title: str
    description: str


@dataclass
class LyzemSearchStats:
    """Сводка одного `search`-вызова. Полезно для CLI/UI."""

    pages_fetched: int = 0
    raw_results: int = 0
    kept_results: int = 0
    dedup_results: int = 0


async def search(
    query: str,
    *,
    session: aiohttp.ClientSession | None = None,
    limit: int = 50,
    per_page: int = 25,
    max_pages: int = 4,
    delay_sec: float = 1.5,
    timeout_sec: float = 20.0,
    types: tuple[str, ...] = ("channel", "group"),
) -> tuple[list[LyzemResult], LyzemSearchStats]:
    """Запросить Lyzem по `query`, вернуть до `limit` уникальных @username'ов.

    Делает несколько страниц подряд (по `per_page`), останавливается раньше,
    если результаты кончились или превышен `max_pages`.

    Если `session` не передан — создаётся одноразовый client. В CLI/pipeline
    лучше передавать общий, чтобы переиспользовать TCP-коннект и не тратить
    время на TLS handshake.
    """
    stats = LyzemSearchStats()
    seen: dict[str, LyzemResult] = {}

    own_session = False
    if session is None:
        timeout = aiohttp.ClientTimeout(total=timeout_sec)
        session = aiohttp.ClientSession(
            timeout=timeout,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en,ru;q=0.9"},
        )
        own_session = True

    try:
        for page in range(1, max_pages + 1):
            params = {
                "q": query,
                "f": "all",  # Lyzem-фильтр ненадёжен, парсим тип сами из DOM.
                "p": str(page),
                "per-page": str(per_page),
            }
            try:
                async with session.get(BASE_URL, params=params) as resp:
                    if resp.status != 200:
                        log.warning(
                            "lyzem: query=%r page=%d → HTTP %d, остановка",
                            query, page, resp.status,
                        )
                        break
                    html = await resp.text()
            except (TimeoutError, aiohttp.ClientError) as e:
                log.warning("lyzem: query=%r page=%d failed: %s", query, page, e)
                break

            stats.pages_fetched += 1
            page_results = list(_parse(html))
            stats.raw_results += len(page_results)

            new_this_page = 0
            for r in page_results:
                if r.kind not in types:
                    continue
                if r.username.lower() in _RESERVED:
                    continue
                if r.username in seen:
                    continue
                stats.kept_results += 1
                seen[r.username] = r
                new_this_page += 1
                if len(seen) >= limit:
                    break

            if len(seen) >= limit:
                break
            if not page_results or new_this_page == 0:
                # Страницы кончились или ничего нового.
                break
            if page < max_pages:
                await asyncio.sleep(delay_sec)
    finally:
        if own_session:
            await session.close()

    stats.dedup_results = len(seen)
    return list(seen.values()), stats


def _parse(html: str):
    """Yield `LyzemResult` из HTML результатов Lyzem."""
    for m in _RESULT_RE.finditer(html):
        kind = m.group(1).strip()
        username = m.group(2).strip()
        title = _unescape(m.group(3))
        descr = _unescape(m.group(4))
        yield LyzemResult(
            kind=kind,
            username=username,
            title=title[:200],
            description=descr[:500],
        )


def _unescape(s: str) -> str:
    """Минимальный HTML-unescape (не тащим html.unescape — у Lyzem чистый текст)."""
    return (
        s.replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&#039;", "'")
        .replace("&nbsp;", " ")
        .strip()
    )
