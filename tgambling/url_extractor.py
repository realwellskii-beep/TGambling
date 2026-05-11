"""Извлечение URL/доменов из текста сообщений Telegram.

На MVP делаем минимум:
- регулярка по `http(s)://...` и голым доменам `something.tld[/path]`,
- нормализация (lowercase host, drop trailing punctuation, drop www),
- извлечение домена/субдомена через `tldextract` для устойчивости к
  необычным TLD (`.bet`, `.casino`, `.top`, `.xyz`).

Сознательно НЕ делаем сейчас (см. `docs/roadmap.md`):
- разворачивание shortlinks (bit.ly, cutt.ly, vk.cc) — отдельный модуль `resolve`,
- декодирование base64/zero-width-обфускации,
- OCR изображений и стикеров.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import tldextract

# Жадный URL с http/https.
_URL_RE = re.compile(
    r"""
    \b
    (?:https?://)
    [^\s<>"'`)]+
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Голый домен без схемы: что-то.tld(/путь)?.
# Требуем минимум одну точку и валидный набор TLD-символов длиной 2+.
_BARE_DOMAIN_RE = re.compile(
    r"""
    (?<![@\w.])
    (
      (?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+
      [a-z]{2,24}
    )
    (?:/[^\s<>"'`)]*)?
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Хвостовая пунктуация, которую регулярка иногда захватывает.
_TRAILING_PUNCT = ".,;:!?)]}»\"'`"

# Игнор-лист — домены сервисов TG, мессенджеров, аналитики; в кандидаты
# казино они попадать не должны.
IGNORED_DOMAINS = frozenset(
    {
        "t.me",
        "telegram.org",
        "telegram.me",
        "telegram.dog",
        "telesco.pe",
        "telegra.ph",
        "graph.org",
        "youtu.be",
        "youtube.com",
        "instagram.com",
        "facebook.com",
        "twitter.com",
        "x.com",
        "vk.com",
        "ok.ru",
        "google.com",
        "yandex.ru",
    }
)


@dataclass(frozen=True)
class ExtractedUrl:
    """Один извлечённый URL: что нашли + нормализованный домен."""

    raw: str  # исходная строка как в тексте
    url: str  # с гарантированной схемой (https://) для последующих запросов
    domain: str  # registrable domain (e.g. 1win-mirror.bet)
    host: str  # полный host (e.g. promo.1win-mirror.bet)


def extract_urls(text: str | None) -> list[ExtractedUrl]:
    """Извлечь все URL из произвольного текста сообщения.

    Возвращает дедуплицированный список (по полному URL после нормализации).
    Пропускает домены из `IGNORED_DOMAINS`.
    """
    if not text:
        return []

    found: dict[str, ExtractedUrl] = {}

    for raw in _iter_raw_matches(text):
        item = _normalize(raw)
        if item is None:
            continue
        if item.domain in IGNORED_DOMAINS:
            continue
        found.setdefault(item.url, item)

    return list(found.values())


def _iter_raw_matches(text: str):
    yield from (m.group(0) for m in _URL_RE.finditer(text))
    yield from (m.group(0) for m in _BARE_DOMAIN_RE.finditer(text))


def _normalize(raw: str) -> ExtractedUrl | None:
    # Срезаем хвостовую пунктуацию, которую регулярка прихватила.
    raw_clean = raw.rstrip(_TRAILING_PUNCT)
    if not raw_clean:
        return None

    # Балансируем скобки: если в URL осталось ')' но нет соответствующей '('
    # — это явно захвачено из markdown/обычного текста.
    if raw_clean.endswith(")") and "(" not in raw_clean:
        raw_clean = raw_clean[:-1]

    # Гарантируем схему.
    url_with_scheme = raw_clean if raw_clean.lower().startswith(("http://", "https://")) else f"https://{raw_clean}"

    # Достаём host через tldextract: устойчиво к новомодным TLD.
    ext = tldextract.extract(url_with_scheme)
    if not ext.domain or not ext.suffix:
        return None

    host_parts = [p for p in (ext.subdomain, ext.domain, ext.suffix) if p]
    host = ".".join(host_parts).lower()
    domain = f"{ext.domain}.{ext.suffix}".lower()

    return ExtractedUrl(raw=raw, url=url_with_scheme, domain=domain, host=host)
