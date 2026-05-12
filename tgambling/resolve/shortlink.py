"""Размотка коротких ссылок → конечный URL → нормализованный домен.

На казино-каналах большая часть «play here»-ссылок прячется за сокращалками:
  bit.ly/clck.ru/lkhq.cc → редирект на mirror-домен.

Подход:
- HEAD-запрос с `allow_redirects=False`, читаем Location.
- Поддерживаем до `max_hops` (по умолчанию 5) последовательных редиректов
  (некоторые сокращалки сами редиректят через свой же домен 2 раза).
- На 405 (Method Not Allowed) фолбэк на GET с `stream=True` без чтения
  тела — нам нужны только заголовки.
- На превышении лимита редиректов или цикле → `err_loop`.
- На таймаут → `err_timeout`.
- На 4xx (не 405) / 5xx без Location → `err_status`.
- На прочие сетевые ошибки → `err_other`.

Запрос можно делать через прокси (тогда передаём proxy URI в aiohttp).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import aiohttp
import tldextract
from yarl import URL

log = logging.getLogger(__name__)


# Промежуточные домены, которые часто встречаются в цепочках редиректа
# (трекинг / safe-browsing / редирект-прокси), но сами не являются казино-
# зеркалом. Если они попадаются среди hops, не учитываем их как «открытие».
INTERMEDIATE_DOMAINS: frozenset[str] = frozenset(
    {
        "yandex.ru",      # sba.yandex.ru / safebrowsing
        "google.com",
        "googleusercontent.com",
        "facebook.com",
        "doubleclick.net",
        "googleadservices.com",
        "appsflyer.com",
        "branch.io",
        "onelink.me",     # AppsFlyer
        "bnc.lt",         # Branch
        "go.link",        # Google Dynamic Links / Branch
        "deeplink.me",
    }
)


SHORTENER_DOMAINS: frozenset[str] = frozenset(
    {
        # Generic
        "bit.ly",
        "tinyurl.com",
        "cutt.ly",
        "t.co",
        "ow.ly",
        "is.gd",
        "buff.ly",
        "goo.gl",
        "rebrand.ly",
        "rb.gy",
        "shorturl.at",
        "shrturi.com",
        "s.id",
        "short.gy",
        "shorten.world",
        "sft.url",
        "tiny.cc",
        # RU/CIS
        "clck.ru",       # Yandex
        "vk.cc",
        "to.click",
        "qps.ru",
        # Видены в нашем первом крауле (расширим по факту)
        "lkhq.cc",
        "gra.ph",        # Telegram graph; редко полезный, но всё же
        # Casino-aff обычно используют свои сокращалки на 2nd-level
        # домене с короткими именами — добавим, когда увидим.
    }
)


@dataclass(frozen=True)
class ResolveResult:
    """Итог одной размотки.

    `status`:
      - "ok"          — дошли до финального URL без редиректа.
      - "err_timeout" — клиент-таймаут на одном из хопов.
      - "err_status"  — последний ответ 4xx/5xx без Location.
      - "err_loop"    — превышен max_hops или зациклилось.
      - "err_other"   — прочая сетевая ошибка / DNS.
    """

    final_url: str | None
    final_host: str | None
    final_domain: str | None
    status: str
    hops: list[str] = field(default_factory=list)


_DEFAULT_HEADERS = {
    # «Реальный» юзер-агент. Без него bit.ly и некоторые другие
    # сокращалки отвечают 403.
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
}


async def resolve_url(
    url: str,
    *,
    session: aiohttp.ClientSession,
    proxy: str | None = None,
    max_hops: int = 5,
    timeout_sec: float = 10.0,
) -> ResolveResult:
    """Размотать редиректы. Не читает тело — только заголовки."""
    hops: list[str] = []
    current = url

    timeout = aiohttp.ClientTimeout(total=timeout_sec)

    for _ in range(max_hops):
        hops.append(current)
        try:
            # HEAD сначала — большинство сокращалок отвечают на него Location'ом.
            method = "HEAD"
            try:
                resp = await session.request(
                    method,
                    current,
                    headers=_DEFAULT_HEADERS,
                    allow_redirects=False,
                    proxy=proxy,
                    timeout=timeout,
                )
            except aiohttp.ClientResponseError as e:
                # Серверы, которые ругаются именно на HEAD — пробуем GET.
                if e.status == 405:
                    method = "GET"
                    resp = await session.request(
                        method,
                        current,
                        headers=_DEFAULT_HEADERS,
                        allow_redirects=False,
                        proxy=proxy,
                        timeout=timeout,
                    )
                else:
                    raise

            async with resp:
                if 300 <= resp.status < 400:
                    loc = resp.headers.get("Location")
                    if not loc:
                        return _err(current, "err_status", hops)
                    # Location может быть относительной — собираем абсолютную.
                    current = str(URL(current).join(URL(loc)))
                    if current in hops:
                        return _err(current, "err_loop", hops)
                    continue
                if resp.status == 405 and method == "HEAD":
                    # Двойная защита: уже сменили на GET в except'е выше,
                    # но если сервер сначала отдал 405 без exception —
                    # пробуем GET тут же.
                    continue
                if 200 <= resp.status < 300:
                    return _ok(current, hops)
                return _err(current, "err_status", hops)
        except (aiohttp.ServerTimeoutError, TimeoutError):
            return _err(current, "err_timeout", hops)
        except aiohttp.ClientError as e:
            log.debug("resolve_url(%s): %s", current, e)
            return _err(current, "err_other", hops)

    # Превышен max_hops — относим к loop.
    return _err(current, "err_loop", hops)


def _ok(url: str, hops: list[str]) -> ResolveResult:
    host, domain = _split_host_domain(url)
    return ResolveResult(
        final_url=url,
        final_host=host,
        final_domain=domain,
        status="ok",
        hops=hops,
    )


def _err(url: str, status: str, hops: list[str]) -> ResolveResult:
    host, domain = _split_host_domain(url)
    return ResolveResult(
        final_url=url,
        final_host=host,
        final_domain=domain,
        status=status,
        hops=hops,
    )


def _split_host_domain(url: str) -> tuple[str | None, str | None]:
    """Достать host и registrable domain из произвольного URL."""
    try:
        parsed = URL(url)
    except Exception:  # noqa: BLE001
        return None, None
    host = parsed.host
    if not host:
        return None, None
    ext = tldextract.extract(url)
    if not ext.domain or not ext.suffix:
        return host.lower(), None
    return host.lower(), f"{ext.domain}.{ext.suffix}".lower()
