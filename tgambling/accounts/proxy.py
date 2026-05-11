"""Поддержка прокси для Telethon + HTTP-recovery для мобильных провайдеров.

Telethon ожидает прокси в виде кортежа:
    (proxy_type, host, port, rdns, username, password)
где `proxy_type` — целое число из `python_socks.ProxyType` или строка
"socks5" / "http". Мы парсим URI-форму и приводим к этому формату.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

import aiohttp

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProxyConfig:
    """Разобранный proxy URI."""

    scheme: str  # "socks5" / "http" / "https"
    host: str
    port: int
    username: str | None
    password: str | None

    def telethon_tuple(self) -> tuple:
        """Кортеж в формате, который принимает Telethon `TelegramClient(proxy=...)`."""
        # python-socks принимает строковое имя протокола, Telethon его
        # маппит во внутренний enum. Нам этого достаточно.
        return (self.scheme, self.host, self.port, True, self.username, self.password)


def parse_proxy_uri(uri: str | None) -> ProxyConfig | None:
    """Парсинг строки `socks5://user:pass@host:port`. None/'' → None."""
    if not uri:
        return None
    parsed = urlparse(uri.strip())
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"socks5", "socks5h", "http", "https"}:
        raise ValueError(f"Unsupported proxy scheme {scheme!r} in {uri!r}")
    if not parsed.hostname or not parsed.port:
        raise ValueError(f"Proxy URI must include host and port: {uri!r}")
    # socks5h в Telethon явно не поддерживается — это socks5 + rdns=True,
    # что у нас и так включено в telethon_tuple().
    normalized_scheme = "socks5" if scheme.startswith("socks5") else scheme
    return ProxyConfig(
        scheme=normalized_scheme,
        host=parsed.hostname,
        port=parsed.port,
        username=unquote(parsed.username) if parsed.username else None,
        password=unquote(parsed.password) if parsed.password else None,
    )


async def force_rotate_ip(change_url: str, *, timeout_sec: float = 15.0) -> bool:
    """Дёрнуть HTTP-эндпоинт мобильного прокси-провайдера для смены IP.

    iproxy.online / mobileproxy.space / большинство аналогов выставляют
    one-shot URL вида `https://<provider>/api/changeIP?key=...&portId=...`,
    GET-запрос на который инициирует переподключение мобильного устройства
    и выдачу нового IP.

    Возвращает True на 2xx-ответ, False иначе. Сам факт «успешно» не
    гарантирует, что новый IP реально другой — на это ставим ~10 сек
    cooldown после вызова в `AccountManager`.
    """
    try:
        timeout = aiohttp.ClientTimeout(total=timeout_sec)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(change_url) as resp:
                ok = 200 <= resp.status < 300
                if not ok:
                    body_preview = (await resp.text())[:200]
                    log.warning(
                        "force_rotate_ip got HTTP %d: %s", resp.status, body_preview
                    )
                return ok
    except Exception as e:
        log.error("force_rotate_ip failed: %s", e)
        return False
