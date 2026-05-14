"""Глубокий пробник через Playwright.

В отличие от `http_probe`, видит:
- все network-запросы, инициированные JS на странице (важно: PerimeterX/DataDome
  загружают свой sensor именно так);
- cookies, которые ставятся JS после полной загрузки (`_pxhd` иногда так);
- DOM после рендера (inline-маркеры Geetest и т.п.).

Тяжелее и медленнее, поэтому `detector.detect()` запускает его только когда
fast-probe не дал уверенного ответа или явно запрошен флагом.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from urllib.parse import urlparse

logger = logging.getLogger(__name__)


@dataclass
class BrowserProbeResult:
    url: str
    final_url: str = ""
    status: int | None = None
    error: str | None = None
    network_urls: list[str] = field(default_factory=list)
    cookies: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)  # lower-cased
    dom_excerpt: str = ""


def _parse_proxy(proxy: str) -> dict:
    """Преобразовать proxy URI в dict для Playwright `proxy`-параметра."""
    p = urlparse(proxy)
    out: dict = {"server": f"{p.scheme}://{p.hostname}:{p.port}"}
    if p.username:
        out["username"] = p.username
    if p.password:
        out["password"] = p.password
    return out


async def browser_probe_async(
    url: str,
    *,
    timeout: float = 30.0,
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36"
    ),
    proxy: str | None = None,
    headless: bool = True,
    settle_seconds: float = 4.0,
    max_dom_bytes: int = 250_000,
) -> BrowserProbeResult:
    if not urlparse(url).scheme:
        url = "https://" + url

    # Импорт внутри функции, чтобы модуль импортировался без playwright (для tests).
    from playwright.async_api import async_playwright

    res = BrowserProbeResult(url=url, final_url=url)
    network_urls: list[str] = []
    headers: dict[str, str] = {}
    main_status: int | None = None

    launch_kwargs: dict = {"headless": headless}
    if proxy:
        launch_kwargs["proxy"] = _parse_proxy(proxy)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(**launch_kwargs)
        try:
            context = await browser.new_context(
                user_agent=user_agent,
                viewport={"width": 1366, "height": 768},
                locale="en-US",
            )
            page = await context.new_page()

            def on_request(req) -> None:
                network_urls.append(req.url)

            def on_response(resp) -> None:
                nonlocal main_status
                if resp.url == url or resp.url == res.url:
                    main_status = resp.status
                    try:
                        for k, v in resp.headers.items():
                            headers[k.lower()] = v
                    except Exception:  # noqa: BLE001
                        pass

            page.on("request", on_request)
            page.on("response", on_response)

            try:
                response = await page.goto(
                    url, wait_until="domcontentloaded", timeout=int(timeout * 1000)
                )
                if response is not None:
                    main_status = response.status
                    try:
                        for k, v in response.headers.items():
                            headers[k.lower()] = v
                    except Exception:  # noqa: BLE001
                        pass
                # Дать JS-bot-protection отработать.
                await asyncio.sleep(settle_seconds)
            except Exception as e:  # noqa: BLE001
                res.error = f"goto_error: {type(e).__name__}: {e}"

            try:
                res.final_url = page.url
                cookies_list = await context.cookies()
                res.cookies = {c["name"]: c.get("value", "") for c in cookies_list}
                content = await page.content()
                res.dom_excerpt = content[:max_dom_bytes]
            except Exception as e:  # noqa: BLE001
                logger.warning("browser_probe: collect failed: %s", e)
        finally:
            await browser.close()

    res.network_urls = network_urls
    res.headers = headers
    res.status = main_status
    return res


def browser_probe(url: str, **kwargs) -> BrowserProbeResult:
    """Sync-обёртка для удобства."""
    return asyncio.run(browser_probe_async(url, **kwargs))
