"""Certificate Transparency-логи как источник доменов казино.

crt.sh — публичный CT-aggregator с JSON API. Запрос `?q=%KEYWORD%&output=json`
выдаёт список сертификатов, чьё `name_value` (SAN-list) содержит KEYWORD.
Каждый сертификат содержит:
  - id (crt.sh-локальный)
  - common_name (CN)
  - name_value (\\n-separated SAN-list, может содержать wildcard'ы)
  - issuer_name, not_before, not_after, entry_timestamp

Преимущество CT-логов:
- Домены попадают в логи **в момент выпуска SSL-сертификата** — т.е. до того,
  как они появятся в первом TG-канале. Это «зеркала на завтра».
- Бесплатно и без лимитов (rate-limit реализуем на нашей стороне).
- Покрытие — 99%+ публичных Let's Encrypt / Google / Cloudflare сертификатов.

Слабости:
- Очень популярные keyword'ы («casino») возвращают тысячи мусорных записей
  (любой сайт с casino в названии). Используем точечные брендовые
  keyword'ы и регулярки на пост-фильтре.
- crt.sh бывает медленным; иногда отдаёт пустой ответ при перегрузке.
- Domain может быть очевидным фишингом, который никогда не выйдет в TG.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

import aiohttp
import tldextract

log = logging.getLogger(__name__)


CRTSH_URL = "https://crt.sh/"

# Дефолтные keyword'ы. Используется LIKE-pattern `%KEYWORD%`, поэтому
# подойдут вариации вроде `1xbet--apk.com`, `1xbet-aff.live` и т.п.
# Не включаем generic «casino» — слишком много мусора. Бренды надёжнее.
DEFAULT_KEYWORDS: tuple[str, ...] = (
    "1xbet",
    "1xstavka",
    "1xlite",
    "1win",
    "1winaff",
    "mostbet",
    "vavada",
    "pinup",
    "pin-up",
    "melbet",
    "leonbet",
    "parimatch",
    "fonbet",
    "betboom",
    "marathonbet",
    # Casino-affiliate-домены тоже часто упоминают аффы:
    "refpa",     # 1xpartners
    "lkbb",      # 1win short
    "lkhq",      # 1win short
)


@dataclass(frozen=True)
class CertRecord:
    """Минимум данных, который мы вытаскиваем из crt.sh JSON."""

    crt_sh_id: int
    common_name: str | None
    name_value: str
    issuer_name: str | None
    not_before: str | None
    not_after: str | None


async def fetch_crtsh(
    keyword: str,
    *,
    session: aiohttp.ClientSession,
    timeout_sec: float = 60.0,
    max_retries: int = 3,
    retry_delay_sec: float = 8.0,
) -> list[CertRecord]:
    """Запросить crt.sh для одного keyword.

    crt.sh бывает перегружен (502/504) — делаем ретраи с задержкой.
    На таймаут / 4xx без шансов на retry возвращаем пустой список и идём
    дальше; runner не падает целиком.
    """
    params = {
        # `%KEYWORD%` — LIKE-pattern. Без % будет точное равенство.
        "q": f"%{keyword}%",
        "output": "json",
    }
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Linux; tgambling/0.2 +https://github.com/wellskii/TGambling)"
        ),
        "Accept": "application/json",
    }
    timeout = aiohttp.ClientTimeout(total=timeout_sec)

    text: str | None = None
    for attempt in range(1, max_retries + 1):
        try:
            async with session.get(
                CRTSH_URL, params=params, headers=headers, timeout=timeout
            ) as resp:
                if resp.status == 200:
                    text = await resp.text()
                    break
                # 502/503/504 — perfectly retryable, crt.sh регулярно overload'ится
                if resp.status in (502, 503, 504) and attempt < max_retries:
                    log.info(
                        "crt.sh %s: HTTP %d (retry %d/%d after %.0fs)",
                        keyword, resp.status, attempt, max_retries, retry_delay_sec,
                    )
                    await asyncio.sleep(retry_delay_sec * attempt)
                    continue
                log.warning("crt.sh %s: HTTP %d", keyword, resp.status)
                return []
        except (TimeoutError, aiohttp.ClientError) as e:
            if attempt < max_retries:
                log.info(
                    "crt.sh %s: %s (retry %d/%d after %.0fs)",
                    keyword, e, attempt, max_retries, retry_delay_sec,
                )
                await asyncio.sleep(retry_delay_sec * attempt)
                continue
            log.warning("crt.sh %s: %s", keyword, e)
            return []
    if text is None:
        return []

    if not text or text.strip() in ("", "[]"):
        return []
    try:
        import json
        data = json.loads(text)
    except Exception as e:  # noqa: BLE001
        log.warning("crt.sh %s: invalid JSON: %s", keyword, e)
        return []

    out: list[CertRecord] = []
    for row in data:
        try:
            out.append(
                CertRecord(
                    crt_sh_id=int(row["id"]),
                    common_name=row.get("common_name"),
                    name_value=row.get("name_value") or "",
                    issuer_name=row.get("issuer_name"),
                    not_before=row.get("not_before"),
                    not_after=row.get("not_after"),
                )
            )
        except (KeyError, ValueError, TypeError) as e:
            log.debug("Skipping malformed crt.sh row: %s", e)
            continue
    return out


# Email-в-CN'е изредка встречается — отбрасываем.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+$")


def expand_domains(cert: CertRecord, *, keyword: str | None = None) -> set[str]:
    """Достать registrable домены из CN + SAN'ов сертификата.

    - Wildcard `*.example.com` → registrable домен `example.com`.
    - Email'ы в CN отбрасываются.
    - Не registrable (без TLD) — отбрасываются.
    - Если задан `keyword`, доп. фильтр: оставить только домены, в которых
      этот keyword встречается. На «1xbet--apk.com» это пройдёт, на
      «something-else.com» — нет. Защита от case'а когда крт.sh выдал
      сертификат-зайцем, не относящийся к нашему keyword'у.
    """
    out: set[str] = set()
    names: list[str] = []
    if cert.common_name:
        names.append(cert.common_name)
    if cert.name_value:
        # SAN-list — \n-separated.
        names.extend(n.strip() for n in cert.name_value.split("\n") if n.strip())

    for raw in names:
        # Wildcard → отрезаем *. в начале.
        if raw.startswith("*."):
            raw = raw[2:]
        if "/" in raw or " " in raw or _EMAIL_RE.match(raw):
            continue
        try:
            ext = tldextract.extract(raw)
        except Exception:  # noqa: BLE001
            continue
        if not ext.domain or not ext.suffix:
            continue
        registrable = f"{ext.domain}.{ext.suffix}".lower()
        if keyword and keyword.lower() not in registrable:
            continue
        out.add(registrable)
    return out


async def poll_keywords(
    keywords: list[str],
    *,
    session: aiohttp.ClientSession,
    delay_between_sec: float = 2.0,
    timeout_sec: float = 60.0,
) -> dict[str, list[CertRecord]]:
    """Прогнать список keyword'ов последовательно с задержкой.

    crt.sh не любит одновременных запросов от одного IP; делаем sequential
    с задержкой. На batch'е из 15 keywords это 15-30 секунд + время самих
    запросов.
    """
    results: dict[str, list[CertRecord]] = {}
    for i, kw in enumerate(keywords):
        if i > 0:
            await asyncio.sleep(delay_between_sec)
        log.info("crt.sh: querying %r", kw)
        certs = await fetch_crtsh(kw, session=session, timeout_sec=timeout_sec)
        log.info("crt.sh: %r → %d certs", kw, len(certs))
        results[kw] = certs
    return results
