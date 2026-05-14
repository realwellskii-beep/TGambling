"""Быстрый HTTP-пробник: один GET без браузера.

Видит:
- response status / final URL после редиректов;
- response headers (включая `set-cookie`, `server`, `x-*-bot`-вендорные);
- cookies из HTTP-ответа;
- HTML body (script-src, inline-маркеры);
- размер ответа.

Не видит:
- cookies, которые ставятся JS-кодом (часть `_px*`, `_abck`, Kasada);
- network requests, которые делает JS после load.

Для этих случаев — `browser_probe.py`.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

# Capture src="..." и src='...' (с пробелами вокруг =).
SCRIPT_SRC_RE = re.compile(r"""<script\b[^>]*?\bsrc\s*=\s*['"]([^'"]+)['"]""", re.I)


def _http2_available() -> bool:
    """h2 package — опциональная зависимость httpx[http2]. Проверяем lazily."""
    try:
        import h2  # noqa: F401
    except ImportError:
        return False
    return True


_HTTP2_OK = _http2_available()


@dataclass
class ProbeResult:
    url: str
    final_url: str
    status: int | None = None
    elapsed_ms: int = 0
    error: str | None = None
    headers: dict[str, str] = field(default_factory=dict)  # lower-cased keys
    cookies: dict[str, str] = field(default_factory=dict)  # name -> value
    body_excerpt: str = ""
    script_srcs: list[str] = field(default_factory=list)
    body_size: int = 0


def http_probe(
    url: str,
    *,
    timeout: float = 15.0,
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36"
    ),
    proxy: str | None = None,
    follow_redirects: bool = True,
    max_body_bytes: int = 250_000,
    accept_language: str = "en-US,en;q=0.9",
) -> ProbeResult:
    """Сделать GET по URL, вернуть собранные сигналы.

    `proxy` — `http://user:pass@host:port` или `socks5://...`.
    Многие WAF на HEAD отвечают иначе, чем на GET, поэтому делаем сразу GET.
    """
    if not urlparse(url).scheme:
        url = "https://" + url
    result = ProbeResult(url=url, final_url=url)
    headers = {
        "User-Agent": user_agent,
        "Accept": (
            "text/html,application/xhtml+xml,application/xml;q=0.9,"
            "image/avif,image/webp,image/apng,*/*;q=0.8"
        ),
        "Accept-Language": accept_language,
        "Accept-Encoding": "gzip, deflate, br",
        "Upgrade-Insecure-Requests": "1",
        "Cache-Control": "no-cache",
    }
    client_kwargs: dict = {
        "timeout": timeout,
        "follow_redirects": follow_redirects,
        "verify": False,
        "http2": _HTTP2_OK,
        "headers": headers,
    }
    if proxy:
        client_kwargs["proxy"] = proxy

    t0 = time.time()
    try:
        with httpx.Client(**client_kwargs) as client:
            resp = client.get(url)
        result.elapsed_ms = int((time.time() - t0) * 1000)
        result.status = resp.status_code
        result.final_url = str(resp.url)
        result.headers = {k.lower(): v for k, v in resp.headers.items()}
        for name, value in resp.cookies.items():
            result.cookies[name] = value
        content = resp.content[:max_body_bytes]
        try:
            body_text = content.decode(resp.encoding or "utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            body_text = content.decode("utf-8", errors="replace")
        result.body_size = len(resp.content)
        result.body_excerpt = body_text
        result.script_srcs = [m.group(1) for m in SCRIPT_SRC_RE.finditer(body_text)]
    except httpx.HTTPError as e:
        result.elapsed_ms = int((time.time() - t0) * 1000)
        result.error = f"http_error: {type(e).__name__}: {e}"
    except Exception as e:  # noqa: BLE001
        result.elapsed_ms = int((time.time() - t0) * 1000)
        result.error = f"unexpected: {type(e).__name__}: {e}"
    return result
